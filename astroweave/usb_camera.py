"""Nikon still imaging through Windows WPD alongside optional network INDI devices."""
from contextlib import contextmanager, ExitStack
import json
from math import isclose
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryFile
from time import monotonic
from xml.etree.ElementTree import ParseError

from .indi import Cancelled, Equipment, EquipmentError, MAX_BLOB, Vector, check_cancel
from .wpd import USB_SUFFIX

USB_SETTING = "connection/windows_usb"
USB_HINT = "Windows USB 直连试用 · 机身选 M 档、单张拍摄并插入存储卡。ISO 在机身设置，暂不支持 B 门和视频"


def available():
    return os.name == "nt"


def is_usb(name):
    return bool(name and name.startswith("Nikon ") and USB_SUFFIX.search(name))


def missing_camera(products):
    if products:
        labels = ["Nikon Z 6II (04B0:044C)" if code == "044C" else f"04B0:{code}" for code in products]
        return ("Windows USB 已发现 " + "、".join(labels) +
                "，便携设备服务未列出相机。请检查设备管理器的「便携设备」和系统媒体组件")
    if products == []:
        return "Windows USB 未发现尼康设备。请打开机身电源，用支持数据传输的线直接连接电脑，尝试其他 USB 接口"
    return "未发现尼康 USB 相机。请确认机身开机、数据线直连，并检查 Windows 设备管理器的便携设备"


def request(action, cancel, *, name="", exposure=0., timeout=0.):
    if not available():
        raise EquipmentError("此相机需要 Windows USB 连接，请重新探测设备")
    check_cancel(cancel)
    runtime = Path(__file__).resolve().parents[2] / "runtime" / "python.exe"
    python = str(runtime) if runtime.is_file() else sys.executable
    command = [python, "-X", "utf8", "-m", "astroweave.wpd"]
    message = dict(action=action, name=name, exposure=exposure, timeout=timeout)
    deadline = monotonic() + (8 if action == "scan" else 15 + exposure + timeout)
    uncertain = "。快门可能已触发，请查看机身和存储卡" if action == "capture" else ""
    # WPD calls can block inside the Windows driver. Keep the operation bounded
    # even when Windows stops servicing COM requests or the camera disappears.
    with TemporaryFile() as output, subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=output, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        try:
            process.stdin.write(json.dumps(message).encode("ascii") + b"\n")
            process.stdin.close()
            while process.poll() is None:
                if cancel.wait(.06):
                    raise Cancelled("已停止 USB 操作" + uncertain)
                if monotonic() >= deadline:
                    raise EquipmentError("Windows USB 相机响应超时" + uncertain)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if process.returncode:
            raise EquipmentError(f"Windows USB 组件退出 · {process.returncode}" + uncertain)
        output.seek(0)
        try:
            result = json.loads(output.readline(65536))
        except ValueError as error:
            raise EquipmentError("Windows USB 组件没有返回有效结果" + uncertain) from error
        if not isinstance(result, dict):
            raise EquipmentError("Windows USB 组件返回格式错误" + uncertain)
        if "error" in result:
            detail = result["error"]
            if action == "scan" and result.get("products"):
                detail = missing_camera(result["products"]) + "。" + detail
            if result.get("photo_received"):
                uncertain = "。已触发快门，未自动重拍"
            elif result.get("shutter_attempted") is False:
                uncertain = ""
            raise EquipmentError(detail + uncertain)
        if action == "capture":
            data = output.read(MAX_BLOB + 1)
            if (result.get("format") != "FITS" or not data or len(data) > MAX_BLOB
                    or len(data) != result.get("size")):
                raise EquipmentError("USB 照片不完整，请查看机身存储卡")
            return data
        return result


class CameraLink:
    """Route the selected USB camera separately from any INDI peripherals."""
    def __init__(self, indi, names, cancel, *, allow_usb_only=False):
        self.indi, self.cancel = indi, cancel
        self.allow_usb_only = allow_usb_only
        self.vectors = indi.vectors if indi else {}
        self.cameras = {name: Equipment(name, frozenset({"camera"}), True, False, (USB_HINT,)) for name in names}
        self.times = {}
        self.warnings = []

    def network(self):
        if self.indi is None:
            raise EquipmentError("此操作还需要 INDI 设备，请检查连接设置")
        return self.indi

    def __getattr__(self, name):
        return getattr(self.network(), name)

    def discover_equipment(self, seconds=1.2, **kwargs):
        devices = {}
        if self.indi:
            try:
                devices = self.indi.discover_equipment(seconds, **kwargs)
            except Cancelled:
                raise
            except (EquipmentError, OSError, ParseError) as error:
                # Discovery may fall back to the local camera. During a plan,
                # the network client exists only if a peripheral is required.
                if not self.allow_usb_only or not self.cameras:
                    raise
                self.warnings.append(f"INDI 设备列表不可用 · {error}")
                self.indi = None
                self.vectors = {key: value for key, value in self.vectors.items() if key[0] in self.cameras}
        return {**devices, **self.cameras}

    def equipment(self, name):
        if is_usb(name):
            if name not in self.cameras:
                raise EquipmentError("USB 相机已移除，请重新探测")
            return self.cameras[name]
        return self.network().equipment(name)

    def connect_device(self, name, *, camera=False):
        if is_usb(name) and name not in self.cameras:
            raise EquipmentError("USB 相机已移除，请重新探测")
        if name not in self.cameras:
            return self.network().connect_device(name, camera=camera)
        times = request("connect", self.cancel, name=name)["times"]
        if (not times or len(times) > 2048
                or not all(type(t) in (float, int) and .000001 <= t <= 86400 for t in times)):
            raise EquipmentError("机身未报告有效快门时间")
        times = sorted(set(times))
        self.times[name] = times
        limits = (min(times), max(times))
        self.vectors[name, "CCD_EXPOSURE"] = Vector("Number", bounds={"CCD_EXPOSURE_VALUE": limits}, permission="ro")
        self.cameras[name] = Equipment(name, frozenset({"camera"}), True, True,
                                       (USB_HINT, f"快门 {limits[0]:g}–{limits[1]:g} s · {len(times)} 个档位"),
                                       exposure_times=tuple(times))

    def disconnect_device(self, name):
        if is_usb(name) and name not in self.cameras:
            raise EquipmentError("USB 相机已移除，请重新探测")
        if name not in self.cameras:
            return self.network().disconnect_device(name)
        # The worker releases the WPD session after each operation.
        self.times.pop(name, None)
        self.vectors.pop((name, "CCD_EXPOSURE"), None)
        self.cameras[name] = Equipment(name, frozenset({"camera"}), True, False, (USB_HINT,))

    def camera_control(self, name, control):
        return None if name in self.cameras else self.network().camera_control(name, control)

    def property(self, name, key):
        if name in self.cameras:
            if (name, key) not in self.vectors:
                raise EquipmentError(f"USB 相机不支持 {key}")
            return self.vectors[name, key]
        return self.network().property(name, key)

    def check_capture(self, name, seconds, step):
        if step.get("frame", "LIGHT") != "LIGHT":
            raise EquipmentError("Windows USB 直连目前仅支持亮场拍摄")
        if step.get("gain", -1) != -1 or step.get("offset", -1) != -1 or step.get("binning", "1×1") != "1×1":
            raise EquipmentError("USB 机身请将增益、偏置设为跟随驱动，使用 1×1，在相机上调整 ISO")
        choices = self.times.get(name)
        if not choices:
            raise EquipmentError("请先连接 USB 相机")
        nearest = min(choices, key=lambda t: abs(t - seconds))
        if not isclose(nearest, seconds, abs_tol=5e-7):
            raise EquipmentError(f"机身没有 {seconds:g} s 快门档位，可选较近的 {nearest:g} s，或在机身设置 M 档")

    def take_exposure(self, name, duration, timeout):
        self.check_capture(name, duration, {})
        return request("capture", self.cancel, name=name, exposure=duration, timeout=timeout)


@contextmanager
def discover_link(network, cancel, *, search, active="", connecting=False):
    """Scan USB and INDI independently. One unavailable backend must not hide the other."""
    if not search or not available():
        with network as client:
            yield client
        return
    warning = ""
    scan = {}
    try:
        scan = request("scan", cancel)
        names = scan["names"]
        if not names and scan.get("products"):
            warning = missing_camera(scan["products"])
    except Cancelled:
        raise
    except (EquipmentError, OSError) as error:
        names, warning = [], str(error) or "Windows USB 探测失败"
    if network is None:
        if warning:
            raise EquipmentError(warning)
        yield CameraLink(None, names, cancel)
        return
    with ExitStack() as stack:
        try:
            client = stack.enter_context(network)
        except Cancelled:
            raise
        except (EquipmentError, OSError, ParseError) as error:
            if not names:
                detail = warning or missing_camera(scan.get("products"))
                if isinstance(error, ConnectionRefusedError):
                    raise EquipmentError(detail) from error
                raise EquipmentError(f"{detail}。{error}") from error
            client = None
        link = CameraLink(client, names, cancel, allow_usb_only=True)
        if warning:
            link.warnings.append(warning)
        if active in names and not connecting:
            try:
                link.connect_device(active, camera=True)
            except Cancelled:
                raise
            except (EquipmentError, OSError) as error:
                link.warnings.append(str(error))
        yield link


@contextmanager
def observing_link(rig, roles, cancel, factory):
    name = rig.get("names", {}).get("camera")
    local = "camera" in roles and is_usb(name)
    with ExitStack() as stack:
        client = None
        if roles - ({"camera"} if local else set()):
            client = stack.enter_context(factory(rig["host"], rig["port"], cancel))
        if local:
            if rig.get("usb_active") != name:
                raise EquipmentError("请先连接所选 Windows USB 相机")
            client = CameraLink(client, [name], cancel)
            client.connect_device(name, camera=True)
        yield client
