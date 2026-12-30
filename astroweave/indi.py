"""Single-operation INDI session and standard astronomical equipment commands."""

from base64 import b64decode
from dataclasses import dataclass, field
from math import isclose, isfinite
import re
from select import select
from socket import create_connection, timeout
from threading import Event
from time import monotonic
from xml.etree.ElementTree import Element, ParseError, SubElement, XMLPullParser, tostring
import zlib

from astropy import units as u
from astropy.coordinates import FK5, SkyCoord, angular_separation
from astropy.time import Time

MAX_BLOB = 160 * 1024**2
_TAG_MARKERS = re.compile(br"""["'>]""")
ROLE_INTERFACES = {"mount": 1, "camera": 2, "focus": 8, "filter": 16, "frame": 4096, "flat": 512 | 1024}
ROLE_PROPERTIES = {"mount": "EQUATORIAL_EOD_COORD", "camera": "CCD_EXPOSURE",
                   "focus": "ABS_FOCUS_POSITION", "filter": "FILTER_SLOT", "frame": "ABS_ROTATOR_ANGLE",
                   "flat": "CAP_PARK"}
PIXEL_FIELDS = ("CCD_PIXEL_SIZE", "CCD_PIXEL_SIZE_X", "CCD_PIXEL_SIZE_Y")
PIXEL_HINT = ("相机驱动需要像元尺寸。请在「设备 → 相机 → 驱动参数 → 像元尺寸」填写实际值（μm），"
              "或用 astrow connect camera --pixel-size 微米数")


@dataclass(frozen=True)
class Equipment:
    name: str
    roles: frozenset
    classified: bool
    connected: bool
    details: tuple
    filter_slots: tuple = ()
    current_slot: int | None = None
    flat_actions: frozenset = frozenset()
    camera_ready: bool = True
    exposure_times: tuple = ()


class EquipmentError(RuntimeError):
    pass


class Cancelled(EquipmentError):
    pass


class ImageTransferError(EquipmentError):
    """A completed exposure delivered damaged bytes. Only this frame can be retried."""


def check_cancel(cancel):
    if cancel.is_set():
        raise Cancelled("操作已停止")


@dataclass
class Vector:
    kind: str
    values: dict = field(default_factory=dict)
    bounds: dict = field(default_factory=dict)
    state: str = "Idle"
    permission: str = "rw"
    revision: int = 0
    message: str = ""
    label: str = ""
    group: str = ""
    rule: str = ""
    labels: dict = field(default_factory=dict)


def gphoto_info(sensor, bulb):
    """Identify a writable indi-gphoto sensor by its controls, not its model."""
    return bool(bulb and bulb.kind == "Switch" and sensor and sensor.kind == "Number"
                and sensor.permission == "rw" and all(k in sensor.values for k in PIXEL_FIELDS))


def pixel_values(sensor, requested=None):
    source = sensor.values if requested is None else requested
    try:
        values = {k: float(source[k]) for k in PIXEL_FIELDS}
    except (ValueError, KeyError, TypeError):
        return {}
    for key, value in values.items():
        low, high = sensor.bounds.get(key, (0, float("inf")))
        if not isfinite(value) or value <= 0 or not low <= value <= high:
            return {}
    return values


class IndiClient:
    def __init__(self, host, port, cancel, *, connect_timeout=5):
        self.host, self.port, self.cancel = host, port, cancel
        self.connect_timeout = connect_timeout
        self.vectors = {}
        self.images = {}
        self.driver_errors = {}
        self.revision = 0
        self.pending_bytes = 0
        self._tag_tail = bytearray()
        self._tag_quote = None
        self.parser = XMLPullParser(("start", "end"))
        self.parser.feed(b"<indi>")
        self.root = next(self.parser.read_events())[1]
        self.depth = 0

    def __enter__(self):
        check_cancel(self.cancel)
        if not 1 <= self.port <= 65535:
            raise EquipmentError("INDI 端口无效，请设置 1–65535 范围内的端口")
        self.socket = create_connection((self.host, self.port), timeout=self.connect_timeout)
        self.socket.settimeout(.25)
        try:
            self.send(Element("getProperties", version="1.7"))
        except OSError:
            self.socket.close()
            raise
        return self

    def __exit__(self, *_):
        self.socket.close()

    def send(self, element):
        self.socket.sendall(tostring(element, encoding="utf-8") + b"\n")

    def pump(self):
        try:
            data = self.socket.recv(262144)
        except timeout:
            return
        if not data:
            raise EquipmentError("INDI 服务器已断开")
        self.feed(data)

    def read_pending(self):
        # Consume updates queued during a guide wait or image processing. A
        # continuous telemetry stream must not prevent subsequent commands.
        for _ in range(32):
            check_cancel(self.cancel)
            if not select([self.socket], [], [], 0)[0]:
                return
            self.pump()
        raise EquipmentError("INDI 状态更新积压，无法确认设备当前状态")

    def _xml_chunk(self, data):
        # Expat may defer a tag split across reads until another packet
        # arrives. INDI can stay silent after that final reply. Hold just
        # the unfinished markup, without disabling Expat's reparse limits
        # or buffering the (potentially large) base64 image between tags.
        start = data.rfind(b"<")
        tail = self._tag_tail
        if start < 0 and not tail:
            return data
        if start >= 0:
            self._tag_quote = None
        # Only the last tag can be unfinished. A '>' inside a quoted
        # attribute is ordinary text, including in driver error messages.
        for match in _TAG_MARKERS.finditer(data, max(0, start)):
            marker = match.group()
            if self._tag_quote is not None:
                if marker == self._tag_quote:
                    self._tag_quote = None
            elif marker == b">":
                if not tail:
                    return data
                tail.extend(data)
                self._tag_tail = bytearray()
                return tail
            else:
                self._tag_quote = marker
        if start <= 0:
            tail.extend(data)
            return b""
        self._tag_tail = bytearray(data[start:])
        if not tail:
            return data[:start]
        tail.extend(memoryview(data)[:start])
        return tail

    def feed(self, data):
        self.pending_bytes += len(data)
        if self.pending_bytes > MAX_BLOB * 2:
            raise EquipmentError("INDI 单条消息超过支持的传输大小")
        data = self._xml_chunk(data)
        if not data:
            return
        try:
            self.parser.feed(data)
            for event, item in self.parser.read_events():
                if event == "start":
                    self.depth += 1
                    continue
                self.depth -= 1
                if self.depth < 0:
                    raise EquipmentError("INDI 消息意外结束，请检查驱动和端口")
                if self.depth == 0:
                    self.receive(item)
                    self.root.remove(item)
                    self.pending_bytes = len(self._tag_tail)
        except ParseError as error:
            raise EquipmentError(f"INDI 消息格式错误，请检查驱动和端口 · {error}") from error

    def receive(self, element):
        device, name = element.get("device"), element.get("name")
        if element.tag == "message":
            detail = element.get("message", "")
            if device and detail.startswith("[ERROR]"):
                self.driver_errors[device] = detail.removeprefix("[ERROR]").strip()
            return
        if element.tag == "delProperty":
            for key in self.vectors.keys() | self.images.keys():
                if key[0] == device and (not name or key[1] == name):
                    self.vectors.pop(key, None)
                    self.images.pop(key, None)
            return
        if not device or not name:
            return
        key = device, name
        self.revision += 1
        if element.tag == "setBLOBVector":
            for item in element:
                if item.text:
                    self.images[key] = (self.revision, item.get("format", ".fits").casefold(), item.text)
            return
        tag = element.tag
        if not tag.startswith(("def", "set")):
            return
        vector = self.vectors.get(key)
        if (name == "CCD_EXPOSURE" and element.get("state") == "Busy"
                and (vector is None or vector.state != "Busy")):
            # Drop a stale frame only upon entering Busy. A concurrent scan
            # can re-define this property as Busy between the new frame and
            # Ok. Check the previous state before replacing the definition.
            self.images.pop((device, "CCD1"), None)
        # INDI protocol, p. 3: def*Vector describes the complete property.
        # A driver reconnect may remove switches, bounds or writable controls.
        # Only set*Vector can be a partial update of the existing definition.
        if vector is None or tag.startswith("def") or vector.kind != tag[3:-6]:
            vector = self.vectors[key] = Vector(tag[3:-6])
        vector.state = element.get("state", vector.state)
        vector.permission = element.get("perm", vector.permission)
        vector.message = element.get("message", "")
        vector.label = element.get("label", vector.label or name)
        vector.group = element.get("group", vector.group)
        vector.rule = element.get("rule", vector.rule)
        vector.revision = self.revision
        for item in element:
            field_name = item.get("name")
            if not field_name:
                continue
            vector.values[field_name] = (item.text or "").strip()
            vector.labels[field_name] = item.get("label", vector.labels.get(field_name, field_name))
            if item.tag == "defNumber":
                try:
                    vector.bounds[field_name] = (float(item.get("min")), float(item.get("max")))
                except (ValueError, TypeError):
                    pass

    def wait(self, predicate, seconds, description):
        deadline = monotonic() + seconds
        while True:
            check_cancel(self.cancel)
            result = predicate()
            if result is not None:
                return result
            if monotonic() >= deadline:
                raise EquipmentError(f"{description}超时")
            self.pump()

    def discover(self):
        return sorted(self.discover_equipment())

    def discover_equipment(self, seconds=1.2, *, wait_for_camera=False):
        deadline = monotonic() + seconds
        while monotonic() < deadline:
            check_cancel(self.cancel)
            self.pump()

        def snapshot():
            return {device: self.equipment(device) for device, name in tuple(self.vectors) if name == "CONNECTION"}

        devices = snapshot()
        # libgphoto2 enumerates USB devices before announcing its first INDI
        # property. Give cold drivers more time without slowing an ordinary scan.
        if wait_for_camera and not any("camera" in d.roles for d in devices.values()):
            end = deadline + 3
            while monotonic() < end:
                check_cancel(self.cancel)
                self.pump()
                devices = snapshot()
                if any("camera" in d.roles for d in devices.values()):
                    # Collect additional bodies before deciding a device is unique.
                    return self.discover_equipment(.35)
        return devices

    def equipment(self, device):
        connection = self.property(device, "CONNECTION")
        info = self.vectors.get((device, "DRIVER_INFO"))
        try:
            interface = int(info.values.get("DRIVER_INTERFACE", "")) if info else 0
        except ValueError:
            interface = 0
        roles = frozenset(role for role, bit in ROLE_INTERFACES.items()
                          if interface & bit or (device, ROLE_PROPERTIES[role]) in self.vectors
                          or role == "flat" and (device, "FLAT_LIGHT_CONTROL") in self.vectors)
        connected = connection.values.get("CONNECT") == "On" and connection.state in ("Ok", "Idle")
        fields = (
            ("CCD_TEMPERATURE", "CCD_TEMPERATURE_VALUE", "温度", " °C"),
            ("ABS_FOCUS_POSITION", "FOCUS_ABSOLUTE_POSITION", "位置", " 步"),
            ("ABS_ROTATOR_ANGLE", "ANGLE", "角度", "°"),
            ("FILTER_SLOT", "FILTER_SLOT_VALUE", "槽位", ""),
            ("EQUATORIAL_EOD_COORD", "RA", "赤经", " h"),
            ("EQUATORIAL_EOD_COORD", "DEC", "赤纬", "°"),
        )
        details = []
        sensor = self.vectors.get((device, "CCD_INFO")) if connected and "camera" in roles else None
        if sensor:
            if gphoto_info(sensor, self.vectors.get((device, "CCD_FORCE_BLOB"))) and not pixel_values(sensor):
                details.append("拍摄前请在驱动参数中填写像元尺寸（μm）")
            for keys, units in ((("CCD_MAX_X", "CCD_MAX_Y"), " px"),
                                (("CCD_PIXEL_SIZE",), " μm"), (("CCD_BITSPERPIXEL",), " bit")):
                try:
                    values = [float(sensor.values[key]) for key in keys]
                except (KeyError, ValueError):
                    continue
                if all(isfinite(value) and value > 0 for value in values):
                    details.append(" × ".join(f"{value:g}" for value in values) + units)
        for vector_name, field, caption, unit in fields:
            vector = self.vectors.get((device, vector_name))
            if connected and vector and field in vector.values:
                try:
                    details.append(f"{caption} {float(vector.values[field]):.2f}{unit}")
                except ValueError:
                    continue
        park = self.vectors.get((device, "TELESCOPE_PARK"))
        if connected and park and park.values.get("PARK") == "On":
            details.append("已停泊")
        cap = self.vectors.get((device, "CAP_PARK"))
        if connected and cap:
            if cap.state == "Busy":
                details.append("平场板移动中")
            elif cap.state == "Alert":
                details.append("平场板状态异常")
            elif cap.values.get("PARK") == "On":
                details.append("平场板已关闭")
            elif cap.values.get("UNPARK") == "On":
                details.append("平场板已打开")
        flat_actions = set()
        lamp = self.vectors.get((device, "FLAT_LIGHT_CONTROL"))
        if connected and lamp:
            if lamp.state == "Alert":
                details.append("光源状态异常")
            elif lamp.values.get("FLAT_LIGHT_ON") == "On":
                details.append("光源已开启")
            elif lamp.values.get("FLAT_LIGHT_OFF") == "On":
                details.append("光源已关闭")
        for vector, key, action in ((cap, "PARK", "flat_close"), (cap, "UNPARK", "flat_open"),
                                    (lamp, "FLAT_LIGHT_ON", "light_on"), (lamp, "FLAT_LIGHT_OFF", "light_off")):
            if connected and vector and vector.permission != "ro" and key in vector.values:
                flat_actions.add(action)
        slots, current = (), None
        wheel = self.vectors.get((device, "FILTER_SLOT"))
        if connected and wheel:
            key = "FILTER_SLOT_VALUE"
            names = self.vectors.get((device, "FILTER_NAME"))
            low, high = wheel.bounds.get(key, (0, 0))
            if 1 <= low <= high <= 256:
                slots = tuple((i, names.values.get(f"FILTER_SLOT_NAME_{i}", "") if names else "")
                              for i in range(int(low), int(high) + 1))
            if wheel.state in ("Ok", "Idle"):
                try:
                    current = int(float(wheel.values[key]))
                except (ValueError, KeyError, OverflowError):
                    pass
        ready = not connected or "camera" not in roles or self.camera_controls_ready(device)
        if not ready:
            details.append("驱动尚未提供曝光或视频控制，请重新探测")
        return Equipment(device, roles, bool(interface), connected, tuple(details), slots, current,
                         frozenset(flat_actions), ready)

    def property(self, device, name):
        return self.wait(lambda: self.vectors.get((device, name)), 6, f"{device} · 等待 {name}")

    def camera_control(self, device, name):
        for prop in ("CCD_" + name, "CCD_CONTROLS"):
            vector = self.vectors.get((device, prop))
            if vector and vector.permission != "ro":
                for key in vector.values:
                    if key.upper() == name or key.upper() == "CCD_" + name + "_VALUE":
                        return prop, key, vector.bounds.get(key)
        return None

    def check_camera_connection(self, device):
        connection = self.vectors.get((device, "CONNECTION"))
        if (not connection or connection.state not in ("Ok", "Idle")
                or connection.values.get("CONNECT") != "On"):
            raise EquipmentError(f"相机 {device} 连接中断，请检查设备和驱动")

    def check_camera_idle(self, device):
        self.check_camera_connection(device)
        exposure = self.vectors.get((device, "CCD_EXPOSURE"))
        if exposure and exposure.state == "Busy":
            raise EquipmentError("相机正在曝光")
        record = self.vectors.get((device, "RECORD_STREAM"))
        if record and (record.state == "Busy" or any(
                key != "RECORD_OFF" and value == "On" for key, value in record.values.items())):
            raise EquipmentError("相机正在录制，请先停止已有录制")
        stream = self.vectors.get((device, "CCD_VIDEO_STREAM"))
        if stream and stream.values.get("STREAM_ON") == "On":
            raise EquipmentError("相机的视频流已开启，请先停止已有预览")

    def check_capture(self, device, seconds, step):
        """Check advertised controls without issuing any camera commands."""
        exposure = self.property(device, "CCD_EXPOSURE")
        self.check_camera_idle(device)
        sensor = self.vectors.get((device, "CCD_INFO"))
        if gphoto_info(sensor, self.vectors.get((device, "CCD_FORCE_BLOB"))) and not pixel_values(sensor):
            raise EquipmentError(PIXEL_HINT)
        bounds = exposure.bounds.get("CCD_EXPOSURE_VALUE")
        if bounds and not bounds[0] <= seconds <= bounds[1]:
            raise EquipmentError(f"{device} 的曝光 {seconds:g} s 超出驱动范围 {bounds[0]:g}–{bounds[1]:g} s")
        frame_type = self.vectors.get((device, "CCD_FRAME_TYPE"))
        frame = step.get("frame", "LIGHT")
        if frame_type and f"FRAME_{frame}" not in frame_type.values:
            raise EquipmentError(f"{device} 不支持 {frame} 帧")
        for control in ("gain", "offset"):
            value = step.get(control, -1)
            if value < 0:
                continue
            info = self.camera_control(device, control.upper())
            if not info:
                raise EquipmentError(f"{device} 未报告可写的 {control}，可选择跟随驱动")
            limits = info[2]
            if limits and not limits[0] <= value <= limits[1]:
                raise EquipmentError(f"{device} 的 {control} {value} 超出驱动范围 {limits[0]:g}–{limits[1]:g}")
        if "binning" not in step:
            return
        binning = int(step["binning"].split("×")[0])
        axes = self.vectors.get((device, "CCD_BINNING"))
        if not axes:
            if binning != 1:
                raise EquipmentError(f"{device} 未报告像素合并控制，无法使用 BIN{binning}")
            return
        for axis in ("HOR_BIN", "VER_BIN"):
            limits = axes.bounds.get(axis)
            if (axis not in axes.values or limits and not limits[0] <= binning <= limits[1]
                    or axes.permission == "ro" and not self.matches(axes, axis, binning)):
                raise EquipmentError(f"{device} 的 {axis} 不支持 BIN{binning}")

    def set_gphoto_pixels(self, device, values):
        self.check_camera_idle(device)
        sensor = self.property(device, "CCD_INFO")
        if not gphoto_info(sensor, self.vectors.get((device, "CCD_FORCE_BLOB"))):
            raise EquipmentError("此驱动不支持手动设置 gPhoto 像元尺寸")
        values = pixel_values(sensor, values)
        if sensor.state == "Busy" or not values:
            raise EquipmentError("像元尺寸未就绪或超出驱动范围，请检查实际尺寸（μm）")

        def confirmed(current):
            readback = pixel_values(current)
            return bool(readback) and all(isclose(readback[k], values[k], rel_tol=1e-6) for k in PIXEL_FIELDS)

        # Only send the pixel pitch. The driver learns resolution and bit depth
        # on first capture and may report them as zero outside its own bounds.
        self.command(device, "CCD_INFO", values, force=True, confirm=confirmed)

    def prepare_gphoto(self, device):
        # Older indi-gphoto versions show the stored pixel pitch and Force
        # BULB value in their idle properties before applying either internally.
        bulb = self.vectors.get((device, "CCD_FORCE_BLOB"))
        sensor = self.vectors.get((device, "CCD_INFO"))
        if gphoto_info(sensor, bulb):
            values = pixel_values(sensor)
            if not values:
                raise EquipmentError(PIXEL_HINT)
            if sensor.state == "Idle":
                self.set_gphoto_pixels(device, values)
        if (bulb and bulb.kind == "Switch" and bulb.permission == "rw" and bulb.state == "Idle"
                and bulb.values == {"On": "Off", "Off": "On"}):
            self.select(device, "CCD_FORCE_BLOB", "Off", force=True)

    def set_camera_control(self, device, name, value):
        control = self.wait(lambda: self.camera_control(device, name), 3,
                            f"等待驱动公布 {name} 控制（也可选择「跟随驱动」）")
        prop, key, _ = control
        self.position(device, prop, key, value, tolerance=.01, seconds=12)

    def camera_controls_ready(self, device):
        for name, key in (("CCD_EXPOSURE", "CCD_EXPOSURE_VALUE"), ("CCD_VIDEO_STREAM", "STREAM_ON")):
            vector = self.vectors.get((device, name))
            if vector and vector.permission != "ro" and key in vector.values:
                return True
        return False

    def connect_device(self, device, *, camera=False):
        self.driver_errors.pop(device, None)
        try:
            if self.property(device, "CONNECTION").state == "Busy":
                def settled():
                    current = self.vectors.get((device, "CONNECTION"))
                    if not current:
                        raise EquipmentError("连接时设备已移除")
                    return current if current.state != "Busy" else None

                result = self.wait(settled, 20, f"{device} · 等待正在进行的连接")
                if result.state == "Alert" or result.values.get("CONNECT") != "On":
                    raise EquipmentError(result.message or "未能确认设备连接")
            else:
                self.select(device, "CONNECTION", "CONNECT", seconds=20)
            if camera:
                def ready():
                    self.check_camera_connection(device)
                    return True if self.camera_controls_ready(device) else None

                self.wait(ready, 6, "驱动已响应，但等待相机公布曝光或视频控制")
        except Cancelled:
            raise
        except EquipmentError as error:
            detail = self.driver_errors.get(device) or str(error)
            if not camera:
                raise EquipmentError(detail) from error
            lower = detail.casefold()
            if any(word in lower for word in ("access", "permission", "denied")):
                hint = "请检查 INDI 主机上的 USB 访问权限和相机驱动规则，重新插拔后再探测"
            elif any(word in lower for word in ("busy", "claim", "in use", "占用", "正忙")):
                hint = "相机可能正被占用，请退出照片导入或其他控机程序，确认没有重复启动驱动"
            else:
                hint = "请检查供电、USB 数据线及驱动，确认相机未被其他程序占用后重新探测"
            raise EquipmentError(f"{detail}。{hint}") from error

    def disconnect_device(self, device):
        self.select(device, "CONNECTION", "DISCONNECT", seconds=20)

    @staticmethod
    def _check_number(device, vector, key, value):
        number = float(value)
        lower, upper = vector.bounds.get(key, (-float("inf"), float("inf")))
        if not isfinite(number) or not lower <= number <= upper:
            raise EquipmentError(f"{device} 的 {key} 超出驱动允许范围（{lower:g}–{upper:g}）")

    def check_cooling(self, device, temperature):
        """Check the entire request before enabling a cooler."""
        switch = self.vectors.get((device, "CCD_COOLER"))
        if temperature is None:
            if (not switch or switch.kind != "Switch" or switch.permission == "ro"
                    or "COOLER_OFF" not in switch.values):
                raise EquipmentError(f"{device} 未提供关闭制冷开关（CCD_COOLER）")
            return
        sensor = self.vectors.get((device, "CCD_TEMPERATURE"))
        key = "CCD_TEMPERATURE_VALUE"
        if not sensor or sensor.kind != "Number" or sensor.permission == "ro" or key not in sensor.values:
            raise EquipmentError(f"{device} 未提供可设定的相机温度（CCD_TEMPERATURE）")
        self._check_number(device, sensor, key, temperature)
        if switch and switch.permission != "ro" and (switch.kind != "Switch" or "COOLER_ON" not in switch.values):
            raise EquipmentError(f"{device} 未提供开启制冷开关（CCD_COOLER）")

    def set_cooling(self, device, temperature):
        self.check_camera_connection(device)
        self.check_cooling(device, temperature)
        if temperature is None:
            self.select(device, "CCD_COOLER", "COOLER_OFF")
            return
        if self.vectors[device, "CCD_TEMPERATURE"].state == "Busy":
            raise EquipmentError(f"{device} 的温度正在调节，请稍后重试或关闭制冷")
        switch = self.vectors.get((device, "CCD_COOLER"))
        try:
            if switch and switch.permission != "ro":
                self.select(device, "CCD_COOLER", "COOLER_ON")
            self.position(device, "CCD_TEMPERATURE", "CCD_TEMPERATURE_VALUE", temperature, tolerance=.6, seconds=1200)
        except Cancelled as error:
            raise Cancelled("已停止等待温度调节，制冷可能仍在运行。请检查相机，必要时关闭制冷") from error

    @staticmethod
    def _running_cooler(name, vector):
        # Some INDI drivers keep this switch Busy for the entire time the
        # TEC is powered. Only the temperature vector signals convergence.
        return (name == "CCD_COOLER" and vector.kind == "Switch" and vector.state == "Busy"
                and vector.values.get("COOLER_ON") == "On" and vector.values.get("COOLER_OFF", "Off") == "Off")

    def write(self, device, name, values):
        vector = self.vectors.get((device, name))
        if vector is None:
            raise EquipmentError(f"{device} 缺少属性 {name}")
        if vector.permission == "ro" or any(key not in vector.values for key in values):
            raise EquipmentError(f"{device} 的 {name} 不支持此控制")
        command = Element(f"new{vector.kind}Vector", device=device, name=name)
        for key, value in values.items():
            if vector.kind == "Number":
                self._check_number(device, vector, key, value)
            SubElement(command, f"one{vector.kind}", name=key).text = str(value)
        self.send(command)
        return self.revision

    def command(self, device, name, values, *, seconds=12, force=False, confirm=None):
        vector = self.property(device, name)
        if vector.state == "Busy" and not force and not self._running_cooler(name, vector):
            raise EquipmentError(f"{device} 的 {name} 正忙")
        # A temperature reading equal to the requested target does not imply
        # that the driver has been asked to maintain it.
        if (not force and name != "CCD_TEMPERATURE" and vector.state != "Alert"
                and all(self.matches(vector, key, value) for key, value in values.items())):
            return
        check_cancel(self.cancel)
        marker = self.write(device, name, values)

        def completed():
            current = self.vectors.get((device, name))
            if current is None:
                raise EquipmentError(f"{device} 已移除属性 {name}")
            if current.revision <= marker:
                return None
            if current.state == "Alert":
                raise EquipmentError(f"{device} · {name} · {current.message or '驱动报告失败'}")
            powered = values.get("COOLER_ON") == "On" and self._running_cooler(name, current)
            if (current.state in ("Ok", "Idle") or powered) and (confirm is None or confirm(current)):
                return True
            return None

        self.wait(completed, seconds, f"{device} · {name}")

    @staticmethod
    def matches(vector, name, value):
        current = vector.values.get(name)
        try:
            return (isclose(float(current), float(value), rel_tol=1e-9, abs_tol=1e-9)
                    if vector.kind == "Number" else current == str(value))
        except (TypeError, ValueError):
            return False

    def select(self, device, name, choice, **kwargs):
        vector = self.property(device, name)
        if choice not in vector.values:
            raise EquipmentError(f"{device} 不支持 {name} / {choice}")
        values = {key: "On" if key == choice else "Off" for key in vector.values}
        options = {"confirm": lambda current: current.values.get(choice) == "On", **kwargs}
        self.command(device, name, values, **options)

    @staticmethod
    def read_number(vector, key):
        try:
            result = float(vector.values[key])
            if not isfinite(result):
                raise ValueError
        except (KeyError, ValueError, TypeError) as error:
            raise EquipmentError(f"驱动返回的 {key} 数值无效，请检查设备状态") from error
        return result

    def position(self, device, name, key, value, tolerance=1e-3, seconds=90):
        self.command(device, name, {key: value}, seconds=seconds,
                     confirm=lambda current: abs(self.read_number(current, key) - value) <= tolerance)

    def abort(self, device, property_name):
        vector = self.vectors.get((device, property_name))
        if vector and "ABORT" in vector.values:
            try:
                self.write(device, property_name, {"ABORT": "On"})
            except (EquipmentError, OSError):
                return False
            return True
        return False

    def park(self, device, park):
        self.property(device, "TELESCOPE_PARK")
        try:
            self.select(device, "TELESCOPE_PARK", "PARK" if park else "UNPARK", seconds=240)
        except Cancelled as error:
            if not self.abort(device, "TELESCOPE_ABORT_MOTION"):
                raise EquipmentError(f"{error}。无法发送停止停泊的指令，请检查赤道仪") from error
            raise

    def jog(self, device, direction):
        axis = "NS" if direction in ("NORTH", "SOUTH") else "WE"
        name = f"TELESCOPE_MOTION_{axis}"
        motion = self.property(device, name)
        coordinates = self.vectors.get((device, "EQUATORIAL_EOD_COORD"))
        park = self.vectors.get((device, "TELESCOPE_PARK"))
        if park and (park.state == "Busy" or park.values.get("PARK") == "On"):
            raise EquipmentError("赤道仪已停泊或正在停泊，请先解除停泊")
        motion_vectors = [self.vectors.get((device, f"TELESCOPE_MOTION_{axis}")) for axis in ("NS", "WE")]
        if (coordinates and coordinates.state == "Busy") or any(
                vector and (vector.state == "Busy" or "On" in vector.values.values()) for vector in motion_vectors):
            raise EquipmentError("赤道仪正在移动")
        values = {key: "Off" for key in motion.values}
        choice = f"MOTION_{direction}"
        if choice not in values:
            raise EquipmentError("赤道仪驱动不支持此方向")
        rate = self.vectors.get((device, "TELESCOPE_SLEW_RATE"))
        previous_rate = next((key for key, value in rate.values.items() if value == "On"), None) if rate else None
        fine_rate = None
        if rate and previous_rate and rate.permission != "ro":
            for preferred in ("CENTERING", "GUIDE"):
                fine_rate = next((key for key in rate.values if key.upper() == f"SLEW_{preferred}"
                                  or rate.labels.get(key, "").upper() == preferred), None)
                if fine_rate:
                    break
        rate_changed = fine_rate and fine_rate != previous_rate
        cancel = self.cancel
        motion_sent = False
        try:
            if rate_changed:
                self.select(device, "TELESCOPE_SLEW_RATE", fine_rate, seconds=3)
            check_cancel(cancel)
            motion_sent = True
            marker = self.write(device, name, {**values, choice: "On"})

            def started():
                current = self.vectors.get((device, name))
                if current is None or (current.revision > marker and current.state == "Alert"):
                    raise EquipmentError("驱动拒绝了手动移动")
                return (True if current.revision > marker and current.values.get(choice) == "On" else None)

            self.wait(started, 1, "等待赤道仪确认手动移动")
            cancel.wait(.5)
        finally:
            self.cancel = Event()
            try:
                if motion_sent:
                    try:
                        self.command(device, name, values, force=True, seconds=3,
                                     confirm=lambda current: all(current.values.get(key) == "Off" for key in values))
                    except (EquipmentError, OSError) as error:
                        if not self.abort(device, "TELESCOPE_ABORT_MOTION"):
                            raise EquipmentError("未确认赤道仪停止，请检查现场") from error
                        raise EquipmentError("未确认赤道仪停止，已发送紧急停止指令") from error
                if rate_changed:
                    self.select(device, "TELESCOPE_SLEW_RATE", previous_rate, seconds=3)
            finally:
                self.cancel = cancel
        check_cancel(cancel)

    def slew(self, device, ra, dec, settle=0):
        mount = self.property(device, "EQUATORIAL_EOD_COORD")
        if mount.state == "Busy":
            raise EquipmentError("赤道仪正在转向")
        park = self.vectors.get((device, "TELESCOPE_PARK"))
        if park and (park.values.get("PARK") == "On" or park.state == "Busy"):
            raise EquipmentError("赤道仪已停泊或正在停泊，请先确认现场并解除停泊")
        coords = SkyCoord(ra=ra*u.deg, dec=dec*u.deg, frame="icrs").transform_to(FK5(equinox=Time.now()))
        hours, degrees = coords.ra.hour, coords.dec.deg
        self.select(device, "ON_COORD_SET", "TRACK")
        check_cancel(self.cancel)

        def arrived(vector):
            current_ra = self.read_number(vector, "RA")
            current_dec = self.read_number(vector, "DEC")
            if not (0 <= current_ra <= 24 and -90 <= current_dec <= 90):
                raise EquipmentError("赤道仪回传的 RA / DEC 超出坐标范围")
            # Right ascension converges at the poles. Compare the actual
            # distance on the sky, including when RA crosses 0 h.
            distance = angular_separation(hours * u.hourangle, degrees * u.deg,
                                          current_ra * u.hourangle, current_dec * u.deg)
            return distance < .12 * u.deg

        try:
            self.command(device, "EQUATORIAL_EOD_COORD", {"RA": hours, "DEC": degrees},
                         seconds=240, force=True, confirm=arrived)
            if self.cancel.wait(settle):
                check_cancel(self.cancel)
        except (EquipmentError, OSError) as error:
            if not self.abort(device, "TELESCOPE_ABORT_MOTION"):
                raise EquipmentError(f"{error}。无法发送停止转向的指令，请检查赤道仪") from error
            raise

    def sync_coordinates(self, device, center):
        mount = self.property(device, "EQUATORIAL_EOD_COORD")
        action = self.property(device, "ON_COORD_SET")
        previous = next((key for key, value in action.values.items() if value == "On"), None)
        if "SYNC" not in action.values or action.permission == "ro" or mount.permission == "ro":
            raise EquipmentError("赤道仪驱动不支持写入坐标同步")
        if previous is None:
            raise EquipmentError("赤道仪未报告当前坐标模式，请重新连接")
        park = self.vectors.get((device, "TELESCOPE_PARK"))
        if park and (park.state == "Busy" or park.values.get("PARK") == "On"):
            raise EquipmentError("赤道仪已停泊或正在停泊，请先解除停泊")
        motion = (self.vectors.get((device, f"TELESCOPE_MOTION_{axis}")) for axis in ("NS", "WE"))
        if mount.state == "Busy" or any(
                vector and (vector.state == "Busy" or "On" in vector.values.values()) for vector in motion):
            raise EquipmentError("赤道仪正在移动，请等待停止后再同步")

        frame = FK5(equinox=Time.now())
        target = center.transform_to(frame)
        confirmed = None

        def matches_readback(vector):
            nonlocal confirmed
            try:
                ra, dec = float(vector.values["RA"]), float(vector.values["DEC"])
                if not isfinite(ra) or not isfinite(dec):
                    return False
                reported = SkyCoord(ra=ra * u.hourangle, dec=dec * u.deg, frame=frame)
            except (KeyError, ValueError):
                return False
            if reported.separation(target) > 1 * u.arcmin:
                return False
            confirmed = reported
            return True

        try:
            self.select(device, "ON_COORD_SET", "SYNC")
            self.command(device, "EQUATORIAL_EOD_COORD", {"RA": target.ra.hour, "DEC": target.dec.deg},
                         seconds=10, force=True, confirm=matches_readback)
        except (EquipmentError, OSError) as error:
            raise EquipmentError(f"未确认坐标同步 · {error}") from error
        finally:
            if previous != "SYNC":
                cancel, self.cancel = self.cancel, Event()
                try:
                    self.select(device, "ON_COORD_SET", previous, seconds=4)
                except (EquipmentError, OSError) as error:
                    raise EquipmentError(f"未能恢复赤道仪原坐标模式，请检查驱动状态 · {error}") from error
                finally:
                    self.cancel = cancel
        return confirmed

    def check_tracking(self, mount):
        """Guard scheduled science exposures using the mount's actual readbacks."""
        self.read_pending()
        connection = self.vectors.get((mount, "CONNECTION"))
        park = self.vectors.get((mount, "TELESCOPE_PARK"))
        tracking = self.vectors.get((mount, "TELESCOPE_TRACK_STATE"))
        if (not connection or connection.state not in ("Ok", "Idle")
                or connection.values.get("CONNECT") != "On"):
            raise EquipmentError("赤道仪连接中断，无法确认跟踪状态")
        if park and (park.values.get("PARK") == "On" or park.state in ("Busy", "Alert")):
            raise EquipmentError("赤道仪停泊状态异常，已停止计划曝光")
        if tracking and (tracking.state == "Alert" or tracking.values.get("TRACK_ON") != "On"):
            raise EquipmentError("赤道仪已停止跟踪或跟踪异常，已停止计划曝光")
        mode = self.vectors.get((mount, "TELESCOPE_TRACK_MODE"))
        if mode and (mode.state == "Alert" or mode.values.get("TRACK_SIDEREAL") != "On"):
            raise EquipmentError("赤道仪不在恒星时跟踪模式，已停止计划曝光")

    def check_filter(self, wheel, expected):
        """Use the selected wheel, including when the camera has a different internal wheel."""
        self.read_pending()
        connection = self.vectors.get((wheel, "CONNECTION"))
        slot = self.vectors.get((wheel, "FILTER_SLOT"))
        if (not connection or connection.state not in ("Ok", "Idle")
                or connection.values.get("CONNECT") != "On" or not slot or slot.state not in ("Ok", "Idle")):
            raise EquipmentError("无法确认滤镜轮槽位，请检查连接及转动状态")
        actual = self.read_number(slot, "FILTER_SLOT_VALUE")
        if actual != expected:
            raise EquipmentError(f"滤镜轮槽位已改变，计划为 {expected}，实际为 {actual:g}")
        names = self.vectors.get((wheel, "FILTER_NAME"))
        label = names.values.get(f"FILTER_SLOT_NAME_{expected}", "") if names else ""
        return int(actual), label.strip()

    def take_exposure(self, device, duration, timeout_seconds):
        self.read_pending()
        self.property(device, "CCD_EXPOSURE")
        self.check_camera_idle(device)
        check_cancel(self.cancel)
        self.driver_errors.pop(device, None)
        self.enable_camera_images(device)
        marker = self.write(device, "CCD_EXPOSURE", {"CCD_EXPOSURE_VALUE": duration})

        def image_ready():
            self.check_camera_connection(device)
            current = self.vectors.get((device, "CCD_EXPOSURE"))
            if current is None or current.revision > marker and current.state == "Alert":
                detail = (current.message or self.driver_errors.get(device)) if current else "曝光属性已移除"
                raise EquipmentError(f"相机曝光失败 · {detail or '驱动未返回图像。如果刚拔插过相机，请断开后重新连接'}")
            image = self.images.get((device, "CCD1"))
            if image and image[0] > marker and current.revision > marker and current.state in ("Ok", "Idle"):
                return self.images.pop((device, "CCD1"))
            return None

        try:
            _, extension, data = self.wait(image_ready, duration + timeout_seconds, "相机下载图像")
        except (EquipmentError, OSError) as error:
            if not self.abort(device, "CCD_ABORT_EXPOSURE"):
                raise EquipmentError(f"{error}。无法发送停止曝光的指令，请检查相机") from error
            raise
        if len(data) > MAX_BLOB * 2:
            raise EquipmentError("相机图像超过支持的传输大小")
        if not extension.startswith((".fit", ".fts")):
            raise EquipmentError(f"相机返回 {extension}，请将驱动传输格式设为 FITS")
        try:
            # INDI wraps base64 in lines. Reject any other invalid characters.
            payload = b64decode(data.encode("ascii").translate(None, b" \t\r\n"), validate=True)
        except ValueError as error:
            raise ImageTransferError("相机图像的 Base64 数据损坏") from error
        if extension.endswith(".z"):
            decompressor = zlib.decompressobj()
            try:
                payload = decompressor.decompress(payload, MAX_BLOB + 1)
            except zlib.error as error:
                raise ImageTransferError("相机 FITS 压缩数据损坏") from error
            if len(payload) <= MAX_BLOB and not decompressor.eof:
                raise ImageTransferError("相机 FITS 压缩数据不完整")
        if len(payload) > MAX_BLOB:
            raise EquipmentError("相机 FITS 图像超过支持的传输大小")
        return payload

    def enable_camera_images(self, device):
        self.send(_blob_request(device))


def _blob_request(device):
    request = Element("enableBLOB", device=device, name="CCD1")
    request.text = "Also"
    return request
