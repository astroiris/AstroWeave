// Windows Portable Devices transport. No filter driver, elevation or USB rebinding.
// The caller initializes COM and uses one thread per session. Keep the native
// boundary limited to discovery, open/close and WpdMtpExtensions transfers.
#define NOMINMAX
#include <windows.h>
#include <initguid.h>
#include <portabledevicetypes.h>
#include <wrl/client.h>
#include <algorithm>
#include <memory>
#include <vector>

using Microsoft::WRL::ComPtr;
using Values = IPortableDeviceValues;
using Collection = IPortableDevicePropVariantCollection;
using Properties = ComPtr<Values>;
#define EXPORT extern "C" __declspec(dllexport) HRESULT WINAPI

namespace aw_wpd {
// MinGW provides PortableDeviceTypes.h but not PortableDeviceApi.h. These are
// the leading methods of the corresponding Windows SDK COM interfaces.
struct Manager : IUnknown {
    virtual HRESULT STDMETHODCALLTYPE GetDevices(LPWSTR *, DWORD *) = 0;
    virtual HRESULT STDMETHODCALLTYPE RefreshDeviceList() = 0;
    virtual HRESULT STDMETHODCALLTYPE GetDeviceFriendlyName(LPCWSTR, LPWSTR, DWORD *) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetDeviceDescription(LPCWSTR, LPWSTR, DWORD *) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetDeviceManufacturer(LPCWSTR, LPWSTR, DWORD *) = 0;
};
struct Camera : IUnknown {
    virtual HRESULT STDMETHODCALLTYPE Open(LPCWSTR, Values *) = 0;
    virtual HRESULT STDMETHODCALLTYPE SendCommand(DWORD, Values *, Values **) = 0;
    virtual HRESULT STDMETHODCALLTYPE Content(void **) = 0;
    virtual HRESULT STDMETHODCALLTYPE Capabilities(void **) = 0;
    virtual HRESULT STDMETHODCALLTYPE Cancel() = 0;
    virtual HRESULT STDMETHODCALLTYPE Close() = 0;
};
constexpr GUID manager_class{0x0af10cec,0x2ecd,0x4b92,{0x95,0x81,0x34,0xf6,0xae,0x06,0x37,0xf3}};
constexpr GUID manager_iid{0xa1567595,0x4c2f,0x4574,{0xa6,0xfa,0xec,0xef,0x91,0x7b,0x9a,0x40}};
constexpr GUID camera_class{0xf7c0039a,0x4762,0x488a,{0xb4,0xb3,0x76,0x0e,0xf9,0xa1,0xba,0x9b}};
constexpr GUID camera_iid{0x625e2df8,0x6392,0x4cf0,{0x9a,0xd1,0x3c,0xfa,0x5f,0x17,0x77,0x5c}};
constexpr GUID collection_class{0x08a99e2f,0x6d6d,0x4b80,{0xaf,0x5a,0xba,0xf2,0xbc,0xbe,0x4c,0xb9}};
constexpr GUID client{0x204d9f0c,0x2292,0x4080,{0x9f,0x42,0x40,0x66,0x4e,0x70,0xf8,0x59}};
constexpr GUID common{0xf0422a9c,0x5dc8,0x4440,{0xb5,0xbd,0x5d,0xf2,0x88,0x35,0x65,0x8a}};
constexpr GUID mtp{0x4d545058,0x1a2e,0x4106,{0xa3,0x57,0x77,0x1e,0x08,0x19,0xfc,0x56}};
constexpr PROPERTYKEY op{mtp,1001}, args{mtp,1002}, response{mtp,1003}, context{mtp,1006},
    total_size{mtp,1007}, want_read{mtp,1008}, did_read{mtp,1009}, want_write{mtp,1010},
    did_write{mtp,1011}, data{mtp,1012}, optimal{mtp,1013};
enum Command : DWORD { Execute=12, FromCamera=13, ToCamera=14, Read=15, Write=16, Finish=17 };

void check(HRESULT hr) { if (FAILED(hr)) throw hr; }

template<class T> ComPtr<T> create(REFCLSID cls, REFIID iid) {
    ComPtr<T> result;
    check(CoCreateInstance(cls, nullptr, CLSCTX_INPROC_SERVER, iid,
                           reinterpret_cast<void **>(result.GetAddressOf())));
    return result;
}

Properties properties() { return create<Values>(CLSID_PortableDeviceValues, IID_IPortableDeviceValues); }

Properties send(Camera *camera, Command command, Properties params) {
    check(params->SetGuidValue({common,1001}, mtp));
    check(params->SetUnsignedIntegerValue({common,1002}, command));
    Properties result;
    check(camera->SendCommand(0, params.Get(), result.GetAddressOf()));
    if (!result) throw E_UNEXPECTED;
    HRESULT status;
    check(result->GetErrorValue({common,1003}, &status));
    check(status);
    return result;
}

template<class T> struct TaskMemory {
    T *ptr = nullptr;
    ~TaskMemory() { CoTaskMemFree(ptr); }
};
struct DeviceIds {
    std::vector<LPWSTR> entries;
    ~DeviceIds() { for (auto id : entries) CoTaskMemFree(id); }
};

DWORD transfer(Camera *camera, const wchar_t *token, BYTE *buffer, DWORD amount, DWORD chunk,
               bool writing, bool until_short = false) {
    DWORD done = 0;
    while (done < amount) {
        DWORD size = std::min(chunk, amount - done);
        auto request = properties();
        check(request->SetStringValue(context, token));
        check(request->SetUnsignedIntegerValue(writing ? want_write : want_read, size));
        check(request->SetBufferValue(data, buffer + done, size));
        auto result = send(camera, writing ? Write : Read, request);
        DWORD count = 0;
        check(result->GetUnsignedIntegerValue(writing ? did_write : did_read, &count));
        if (until_short && !count) break;
        if (!count || count > size) throw HRESULT_FROM_WIN32(ERROR_INVALID_DATA);
        if (!writing) {
            TaskMemory<BYTE> block;
            DWORD length = 0;
            check(result->GetBufferValue(data, &block.ptr, &length));
            if (!block.ptr || length < count) throw HRESULT_FROM_WIN32(ERROR_INVALID_DATA);
            CopyMemory(buffer + done, block.ptr, count);
        }
        done += count;
        if (until_short && count < size) break;
    }
    return done;
}

// WPD defines 0xFFFFFFFF as an unknown total. Only in this mode is a short
// block the end of the transfer. Do not allocate the image limit up front.
DWORD read_unknown(Camera *camera, const wchar_t *token, TaskMemory<BYTE> &buffer,
                   DWORD limit, DWORD chunk) {
    DWORD done = 0, capacity = 0;
    while (done < limit) {
        DWORD size = std::min(chunk, limit - done);
        if (capacity < done + size) {
            capacity = std::max(done + size, capacity + std::min(capacity, limit - capacity));
            void *next = CoTaskMemRealloc(buffer.ptr, capacity);
            if (!next) throw E_OUTOFMEMORY;
            buffer.ptr = static_cast<BYTE *>(next);
        }
        ZeroMemory(buffer.ptr + done, size);
        DWORD count = transfer(camera, token, buffer.ptr + done, size, size, false, true);
        done += count;
        if (count < size) return done;
    }
    // A frame exactly at the limit is valid only if the next read is empty.
    BYTE extra = 0;
    if (transfer(camera, token, &extra, 1, 1, false, true))
        throw HRESULT_FROM_WIN32(ERROR_FILE_TOO_LARGE);
    return done;
}

Properties finish(Camera *camera, const wchar_t *token) {
    auto p = properties();
    check(p->SetStringValue(context, token));
    return send(camera, Finish, p);
}
} // namespace aw_wpd

using namespace aw_wpd;

using Visitor = void (WINAPI *)(LPCWSTR, LPCWSTR, LPCWSTR, LPCWSTR);

EXPORT aw_devices(Visitor visit) try {
    auto manager = create<Manager>(manager_class, manager_iid);
    check(manager->RefreshDeviceList());
    DWORD count = 0;
    check(manager->GetDevices(nullptr, &count));
    if (!count) return S_OK;
    if (count > 4096) return E_UNEXPECTED;
    DeviceIds ids;
    ids.entries.resize(count, nullptr);
    check(manager->GetDevices(ids.entries.data(), &count));
    for (auto id : ids.entries) {
        if (!id) continue;
        WCHAR name[512]{}, model[512]{}, vendor[512]{};
        DWORD n = 511;
        manager->GetDeviceFriendlyName(id, name, &n);
        n = 511;
        manager->GetDeviceDescription(id, model, &n);
        n = 511;
        manager->GetDeviceManufacturer(id, vendor, &n);
        visit(id, name, model, vendor);
    }
    return S_OK;
} catch (HRESULT hr) { return hr; } catch (...) { return E_OUTOFMEMORY; }

EXPORT aw_open(LPCWSTR id, Camera **result) try {
    auto camera = create<Camera>(camera_class, camera_iid);
    auto p = properties();
    check(p->SetStringValue({client,2}, L"AstroWeave"));
    check(p->SetUnsignedIntegerValue({client,8}, SECURITY_IMPERSONATION));
    check(p->SetUnsignedIntegerValue({client,9}, GENERIC_READ | GENERIC_WRITE));
    check(camera->Open(id, p.Get()));
    *result = camera.Detach();
    return S_OK;
} catch (HRESULT hr) { return hr; } catch (...) { return E_OUTOFMEMORY; }

EXPORT aw_close(Camera *camera) {
    HRESULT hr = camera->Close();
    camera->Release();
    return hr;
}

// The caller supplies an upper bound for every read. All buffers are freed by
// CoTaskMemFree, including on rejected, short or failed transfers.
EXPORT aw_command(Camera *camera, DWORD opcode, DWORD *params, DWORD count, BYTE *input,
                  DWORD length, DWORD limit, BYTE **output, DWORD *received, DWORD *status) try {
    if (count > 5 || (length && limit) || !camera) return E_INVALIDARG;
    auto p = properties();
    check(p->SetUnsignedIntegerValue(op, opcode));
    auto list = create<Collection>(collection_class, IID_IPortableDevicePropVariantCollection);
    for (DWORD i = 0; i < count; ++i) {
        PROPVARIANT entry{};
        entry.vt = VT_UI4;
        entry.ulVal = params[i];
        check(list->Add(&entry));
    }
    check(p->SetIPortableDevicePropVariantCollectionValue(args, list.Get()));
    if (length) check(p->SetUnsignedLargeIntegerValue(total_size, length));
    auto result = send(camera, limit ? FromCamera : length ? ToCamera : Execute, p);
    TaskMemory<BYTE> buffer;
    if (limit || length) {
        TaskMemory<WCHAR> token;
        HRESULT hr = result->GetStringValue(context, &token.ptr);
        if (FAILED(hr) || !token.ptr) {
            // A device may decline the operation before the data phase.
            check(result->GetUnsignedIntegerValue(response, status));
            return *status == 0x2001 ? E_UNEXPECTED : S_OK;
        }
        try {
            DWORD chunk = 0;
            if (FAILED(result->GetUnsignedIntegerValue(optimal, &chunk)) || !chunk) chunk = 65536;
            chunk = std::min<DWORD>(chunk, 1024 * 1024);
            if (limit) {
                ULONGLONG amount = 0;
                check(result->GetUnsignedLargeIntegerValue(total_size, &amount));
                if (amount == 0xffffffffULL) {
                    *received = read_unknown(camera, token.ptr, buffer, limit, chunk);
                } else if (amount > limit) {
                    throw HRESULT_FROM_WIN32(ERROR_FILE_TOO_LARGE);
                } else if (amount) {
                    buffer.ptr = static_cast<BYTE *>(CoTaskMemAlloc(static_cast<SIZE_T>(amount)));
                    if (!buffer.ptr) throw E_OUTOFMEMORY;
                    ZeroMemory(buffer.ptr, static_cast<SIZE_T>(amount));
                    *received = transfer(camera, token.ptr, buffer.ptr, static_cast<DWORD>(amount), chunk, false);
                }
            } else {
                transfer(camera, token.ptr, input, length, chunk, true);
            }
        } catch (...) {
            try { finish(camera, token.ptr); } catch (...) {}
            throw;
        }
        result = finish(camera, token.ptr);
    }
    check(result->GetUnsignedIntegerValue(response, status));
    *output = buffer.ptr;
    buffer.ptr = nullptr;
    return S_OK;
} catch (HRESULT hr) { return hr; } catch (...) { return E_OUTOFMEMORY; }
