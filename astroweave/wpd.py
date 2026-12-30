"""Private Windows Portable Devices worker. Each invocation owns one COM apartment.

The desktop and CLI run this out of process so a blocked vendor driver cannot
take the event loop down. Discovery never opens any portable device.
"""
from contextlib import contextmanager
import ctypes as ct
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
import re
from struct import pack, unpack_from
import sys
from time import monotonic, sleep

MAX_IMAGE = 160 * 1024**2
MAX_INFO = 1024 * 1024
MAX_HANDLES = 8 * 1024**2
USB_SUFFIX = re.compile(r" \[USB ([0-9a-f]{12})\]$")
PTP_ERRORS = {
    0x2005: "机身不支持此操作", 0x2007: "传输未完成，请检查 USB 数据线",
    0x2009: "文件句柄无效", 0x200A: "相机未提供此参数", 0x200C: "存储卡空间不足",
    0x200E: "存储卡写保护", 0x200F: "相机拒绝访问，请退出其他控机程序",
    0x2013: "没有可用的存储卡", 0x2015: "文件信息尚未就绪",
    0x2019: "相机忙，请关闭其他控机或导入程序，等待相机完成写卡",
    0x201C: "机身不接受此参数，请使用 M 档并检查快门时间",
    0xA002: "相机未合焦，请检查对焦模式", 0xA003: "切换机身模式失败",
    0xA004: "机身状态不允许拍摄，请退出回放和实时取景",
    0xA008: "当前为 B 门，请切换为定时快门",
}


class CameraError(RuntimeError):
    pass


class ResponseError(CameraError):
    def __init__(self, opcode, code):
        self.code = code
        super().__init__(f"PTP 0x{opcode:04X} 返回 0x{code:04X} · " + PTP_ERRORS.get(code, "请查看机身状态"))


def camera_name(identifier, name, description, manufacturer):
    """Use the Windows device interface for identity, never a remembered model."""
    if "usb" not in identifier.casefold():
        return None
    vendor = re.search(r"vid_([0-9a-f]{4})", identifier, re.I)
    if vendor and vendor[1].casefold() != "04b0":
        return None
    if not vendor and "nikon" not in (manufacturer + " " + name + " " + description).casefold():
        return None
    # The Z 6II is enumerated as Z6_2 by PTP. Its USB ID also distinguishes
    # it when Windows exposes only the generic 'Digital Camera' label.
    label = " ".join((name or description or "Nikon").split())[:96]
    if re.search(r"vid_04b0&pid_044c\b", identifier, re.I) or re.fullmatch(
            r"(?:Nikon\s*)?Z\s*6(?:_2|\s*II)", label, re.I):
        label = "Nikon Z 6II"
    label = "Nikon " + re.sub(r"^Nikon\s*", "", label, flags=re.I).strip()
    if label == "Nikon ":
        label += "相机"
    token = sha256(identifier.casefold().encode("utf-8")).hexdigest()[:12]
    return f"{label} [USB {token}]"


def nikon_products(instance_ids):
    """Report only USB product IDs, never device paths or serial numbers."""
    matches = {match[1].upper() for value in instance_ids
               if (match := re.match(r"USB\\VID_04B0&PID_([0-9A-F]{4})(?:&|\\|$)", value, re.I))}
    return sorted(matches)


def usb_products():
    """Read present USB devnodes independently of the Windows WPD service."""
    cfg = ct.WinDLL("cfgmgr32.dll")
    dword = ct.c_uint32
    size = dword()
    length = cfg.CM_Get_Device_ID_List_SizeW
    length.argtypes = (ct.POINTER(dword), ct.c_wchar_p, dword)
    read = cfg.CM_Get_Device_ID_ListW
    read.argtypes = (ct.c_wchar_p, ct.c_wchar_p, dword, dword)
    flags = 0x101  # CM_GETIDLIST_FILTER_ENUMERATOR | CM_GETIDLIST_FILTER_PRESENT
    for _ in range(3):
        if length(ct.byref(size), "USB", flags) or not 0 < size.value <= 2**20:
            break
        buffer = ct.create_unicode_buffer(size.value)
        code = read("USB", buffer, size, flags)
        if code == 0:
            return nikon_products(buffer[:].split("\0"))
        if code != 0x1A:  # CR_BUFFER_SMALL after a hotplug
            break
    return None


def check_hr(result, stage):
    if result >= 0:
        return
    code = result & 0xffffffff
    hint = {
        0x80040154: "系统未提供 Windows 便携设备服务，请检查 Windows 媒体组件和设备管理器",
        0x80070005: "访问被拒绝，请关闭照片导入、NX Tether 等占用相机的程序并检查访问权限",
        0x80070020: "相机正被其他软件占用，请关闭其他控机程序",
        0x8007000D: "设备返回的数据不完整，请检查 USB 连接",
        0x80070032: "当前 Windows 驱动不支持这条相机指令，可改用网络 INDI 主机",
        0x800700DF: "照片超过可读取的大小，请保留存储卡原件",
        0x8007048F: "相机已断开，请检查 USB 数据线及机身电源",
    }.get(code, "请检查 USB 连接、相机模式和便携设备驱动")
    raise CameraError(f"{stage} · Windows WPD 0x{code:08X} · {hint}")


class Transport:
    def __init__(self):
        lib = ct.WinDLL(str(Path(__file__).with_name("_wpd.dll")))
        pointer, number, text = ct.c_void_p, ct.c_uint32, ct.c_wchar_p
        self.visitor = ct.WINFUNCTYPE(None, text, text, text, text)
        lib.aw_devices.argtypes = [self.visitor]
        lib.aw_open.argtypes = [text, ct.POINTER(pointer)]
        lib.aw_close.argtypes = [pointer]
        lib.aw_command.argtypes = [pointer, number, ct.POINTER(number), number, pointer, number, number,
                                   ct.POINTER(pointer), ct.POINTER(number), ct.POINTER(number)]
        for method in (lib.aw_devices, lib.aw_open, lib.aw_close, lib.aw_command):
            method.restype = ct.c_int32
        self.lib = lib
        self.ptr = pointer()
        self.free = ct.windll.ole32.CoTaskMemFree
        self.free.argtypes = [pointer]
        self.free.restype = None

    def devices(self):
        found = {}

        @self.visitor
        def visit(identifier, name, description, maker):
            label = camera_name(identifier, name, description, maker)
            if label:
                found[label] = identifier

        check_hr(self.lib.aw_devices(visit), "列出便携设备失败")
        return found

    @contextmanager
    def open(self, identifier):
        check_hr(self.lib.aw_open(identifier, ct.byref(self.ptr)), "打开机身失败")
        try:
            yield self
        finally:
            self.lib.aw_close(self.ptr)
            self.ptr = ct.c_void_p()

    def command(self, opcode, *parameters, limit=0, payload=b""):
        args = (ct.c_uint32 * len(parameters))(*parameters)
        data, length, response = ct.c_void_p(), ct.c_uint32(), ct.c_uint32()
        try:
            result = self.lib.aw_command(self.ptr, opcode, args, len(args), payload or None, len(payload),
                                         limit, ct.byref(data), ct.byref(length), ct.byref(response))
            check_hr(result, f"传输 PTP 指令 0x{opcode:04X} 失败")
            if response.value != 0x2001:
                raise ResponseError(opcode, response.value)
            return ct.string_at(data, length.value) if data.value else b""
        finally:
            if data.value:
                self.free(data)


class Packet:
    def __init__(self, data):
        self.data = data
        self.i = 0

    def take(self, n):
        if n > len(self.data) - self.i:
            raise CameraError("相机返回的 PTP 数据不完整")
        self.i += n
        return self.data[self.i-n:self.i]

    def number(self, n):
        return int.from_bytes(self.take(n), "little")

    def text(self):
        return self.take(2 * self.number(1)).decode("utf-16-le").rstrip("\0")

    def codes(self):
        size = self.number(4)
        if size > 65536:
            raise CameraError("相机回报的功能列表无效")
        return {self.number(2) for _ in range(size)}


def shutter_seconds(code, raw):
    if not raw or raw >= 0xfffffffd:
        return None  # Never initiate an unbounded Bulb, Time or flash setting.
    if code == 0xD100:
        denominator = raw & 65535
        return (raw >> 16) / denominator if denominator else None
    return raw / 10000


def shutter_options(data, code):
    packet = Packet(data)
    if packet.number(2) != code or packet.number(2) != 6:
        raise CameraError("快门属性格式无效")
    writable = packet.number(1)
    packet.take(4)  # factory default
    current = packet.number(4)
    form = packet.number(1)
    values = [current]
    if writable and form == 2:
        values += [packet.number(4) for _ in range(packet.number(2))]
    allowed = {value: seconds for value in values if (seconds := shutter_seconds(code, value))
               and 0 < seconds <= 86400}
    return current, allowed


def object_handles(wire):
    data = wire.command(0x1007, 0xffffffff, 0, 0, limit=MAX_HANDLES)
    if len(data) < 4 or len(data) != 4 + 4 * unpack_from("<I", data)[0]:
        raise CameraError("存储卡文件列表不完整")
    count = len(data) // 4 - 1
    handles = set(unpack_from(f"<{count}I", data, 4))
    if len(handles) != count or 0 in handles or 0xffffffff in handles:
        raise CameraError("存储卡文件列表包含无效或重复的标识，请检查机身和存储卡")
    return handles


class Nikon:
    def __init__(self, wire):
        self.wire = wire
        packet = Packet(wire.command(0x1001, limit=MAX_INFO))
        packet.take(8)
        packet.text()
        packet.take(2)
        self.operations = packet.codes()
        packet.codes()
        properties = packet.codes()
        if not (self.operations & {0x9207, 0x100E}) or not {0x1004, 0x1007, 0x1008, 0x1009} <= self.operations:
            raise CameraError("机身未公布可用的拍摄及文件读取功能，请检查 USB 模式或改用 INDI 主机")
        self.shutter = None
        self.options = {}
        for code in (0x500D, 0xD100):
            if code not in properties:
                continue
            try:
                current, choices = shutter_options(wire.command(0x1014, code, limit=MAX_INFO), code)
            except ResponseError as error:
                if error.code in (0x2005, 0x200A):
                    continue
                raise
            # A shutter setting is only usable when we can verify the write.
            # With a read-only interface keep the camera's current timed value.
            if not {0x1015, 0x1016} <= self.operations:
                choices = {current: choices[current]} if current in choices else {}
            if len(choices) > len(self.options):
                self.shutter, self.current, self.options = code, current, choices
        if not self.shutter:
            raise CameraError("已识别相机，但未读到可用的定时快门。请在机身设置 M 档及普通快门，再重新连接")

    def capture(self, seconds, timeout):
        choice = next((key for key, value in self.options.items() if isclose(value, seconds, abs_tol=5e-7)), None)
        if choice is None:
            raise CameraError("机身不支持该曝光时间，请先确认 M 档及可用的快门档位")
        wire = self.wire
        storage = Packet(wire.command(0x1004, limit=MAX_INFO))
        count = storage.number(4)
        if len(storage.data) != 4 + 4 * count:
            raise CameraError("相机返回的存储卡列表不完整，请检查存储卡并重新连接")
        if not count or not any(storage.number(4) & 0xffff for _ in range(count)):
            raise CameraError("没有可用的存储卡，请在机身插卡")
        before = object_handles(wire)
        if choice != self.current:
            wire.command(0x1016, self.shutter, payload=pack("<I", choice))
            if wire.command(0x1015, self.shutter, limit=32) != pack("<I", choice):
                raise CameraError("未确认机身快门时间，已停止拍摄。请检查 M 档")
        # Card capture, no autofocus and no delete operation. Never reissue
        # the shutter command on errors, even if no new object is returned.
        self.started = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="milliseconds")
        if 0x9207 in self.operations:
            wire.command(0x9207, 0xffffffff, 0)
        else:
            wire.command(0x100E, 0, 0)
        deadline = monotonic() + seconds + timeout
        sleep(seconds)
        while monotonic() < deadline:
            try:
                added = object_handles(wire) - before
                if len(added) > 16:
                    raise CameraError("存储卡同时出现过多新文件，请检查机身连拍及写卡设置")
                candidates = {}
                for handle in added:
                    info = Packet(wire.command(0x1008, handle, limit=MAX_INFO))
                    info.take(8)
                    size = info.number(4)
                    info.take(40)
                    name = info.text()
                    suffix = Path(name).suffix.lower()
                    if suffix in (".nef", ".jpg", ".jpeg") and size:
                        candidates[handle] = (name, size)
                if candidates:
                    if len({Path(n).stem.casefold() for n, _ in candidates.values()}) != 1:
                        raise CameraError("无法唯一识别本次曝光，请检查连拍设置及存储卡")
                    handle = min(candidates, key=lambda h: not candidates[h][0].lower().endswith(".nef"))
                    name, size = candidates[handle]
                    if size > MAX_IMAGE:
                        raise CameraError("相机文件过大，请检查存储卡原件")
                    image = wire.command(0x1009, handle, limit=MAX_IMAGE)
                    if len(image) != size:
                        raise CameraError("照片下载不完整，原件保留在相机存储卡")
                    return name, image
            except ResponseError as error:
                if error.code not in (0x2019, 0x2009, 0x2015):
                    raise
            sleep(.3)
        raise CameraError("未收到新照片。请查看存储卡、机身拍摄模式及 USB 连接，未重复触发快门")


def image_fits(data, result, name, exposure):
    """Convert inside the isolated worker, after releasing the Windows camera session."""
    from io import BytesIO
    import numpy as np
    from astropy.io import fits

    suffix = Path(result["filename"]).suffix.lower()
    header = fits.Header()
    header["INSTRUME"] = USB_SUFFIX.sub("", name).encode("ascii", "replace").decode()
    header["EXPTIME"] = exposure
    header["SRCFMT"] = suffix[1:].upper()
    header["DATE-OBS"] = result["started"]
    errors = (ValueError, ImportError, RuntimeError, OSError, IndexError, AttributeError, TypeError, OverflowError)
    try:
        if suffix == ".nef":
            import rawpy
            errors += (rawpy.LibRawError,)

            with rawpy.imread(BytesIO(data)) as raw:
                pixels = raw.raw_image_visible
                if pixels.ndim != 2 or pixels.nbytes > MAX_IMAGE or min(pixels.shape) < 2:
                    raise ValueError("不支持此 NEF 像素格式")
                pixels = pixels[::-1].copy()
                colors = raw.color_desc.decode("ascii")
                pattern = "".join(colors[raw.raw_color(raw.sizes.top_margin + y, raw.sizes.left_margin + x)]
                                  for y in (pixels.shape[0]-1, pixels.shape[0]-2) for x in (0, 1))
                if sorted(pattern) == sorted("RGGB"):
                    header["BAYERPAT"] = pattern
                header["WHITELEV"] = int(raw.white_level)
        elif suffix in (".jpg", ".jpeg"):
            from PyQt6.QtGui import QImage

            # libjpeg can synthesize an end marker and return partial pixels.
            # Firmware may pad the object after the real EOI with zero bytes.
            if not data.startswith(b"\xff\xd8") or not data.rstrip(b"\0").endswith(b"\xff\xd9"):
                raise ValueError("无法解码 JPEG，文件缺少起始或结束标记")
            photo = QImage.fromData(data, "JPEG")
            if photo.isNull() or photo.width() * photo.height() * 3 > MAX_IMAGE:
                raise ValueError("无法解码 JPEG 或图像过大")
            rgb = photo.convertToFormat(QImage.Format.Format_RGB888)
            buffer = rgb.constBits().asarray(rgb.sizeInBytes())
            rows = np.frombuffer(buffer, np.uint8).reshape(rgb.height(), rgb.bytesPerLine())
            pixels = rows[::-1, :rgb.width()*3].reshape(rgb.height(), rgb.width(), 3).transpose(2, 0, 1).copy()
        else:
            raise ValueError("仅支持 NEF 或 JPEG")
        stream = BytesIO()
        fits.PrimaryHDU(pixels, header=header).writeto(stream, checksum=True)
        return stream.getvalue()
    except errors as error:
        detail = str(error)
        if suffix == ".nef":
            detail = ("NEF 解码器不可用，请完整解压软件" if isinstance(error, ImportError)
                      else "NEF 数据不完整或机身格式不受支持")
        raise CameraError(f"无法读取 USB 照片 · {detail}。请保留存储卡原件") from error


def work(request, transport):
    devices = transport.devices()
    if request["action"] == "scan":
        return {"names": sorted(devices)}, b""
    name = request["name"]
    if name not in devices:
        raise CameraError("相机已移除或 USB 端口已变化，请重新探测并选择机身")
    with transport.open(devices[name]) as wire:
        camera = Nikon(wire)
        if request["action"] == "connect":
            return {"times": sorted(camera.options.values())}, b""
        if request["action"] != "capture":
            raise CameraError("未知的相机请求")
        try:
            filename, image = camera.capture(request["exposure"], request["timeout"])
        except CameraError as error:
            error.shutter_attempted = hasattr(camera, "started")
            raise
    metadata = {"filename": filename, "started": camera.started}
    try:
        frame = image_fits(image, metadata, name, request["exposure"])
    except CameraError as error:
        error.shutter_attempted = True
        error.photo_received = True
        raise
    return {"size": len(frame), "format": "FITS"}, frame


def main():
    products = None
    try:
        request = json.loads(sys.stdin.buffer.readline(8192))
        if request["action"] == "scan":
            try:
                products = usb_products()
            except (AttributeError, OSError, ValueError):
                pass  # USB diagnostics are optional, WPD remains usable.
        ole = ct.windll.ole32
        check_hr(ole.CoInitializeEx(None, 0), "初始化便携设备服务失败")
        try:
            result, data = work(request, Transport())
        finally:
            ole.CoUninitialize()
    except CameraError as error:
        result, data = {"error": str(error), "shutter_attempted": getattr(error, "shutter_attempted", False),
                        "photo_received": getattr(error, "photo_received", False)}, b""
    except OSError as error:
        result, data = {"error": f"Windows USB 组件无法加载（{getattr(error, 'winerror', 0)}），请完整解压软件"}, b""
    except Exception as error:
        result, data = {"error": str(error) or type(error).__name__}, b""
    if products is not None:
        result["products"] = products
    sys.stdout.buffer.write(json.dumps(result).encode("ascii") + b"\n")
    sys.stdout.buffer.write(data)


if __name__ == "__main__":
    main()
