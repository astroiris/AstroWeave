"""Single-operation INDI session and standard astronomical equipment commands."""

from base64 import b64decode
from dataclasses import dataclass, field
from math import isclose, isfinite
from socket import create_connection, timeout
from threading import Event
from time import monotonic
from xml.etree.ElementTree import Element, SubElement, XMLPullParser, tostring
import zlib

from astropy import units as u
from astropy.coordinates import FK5, SkyCoord
from astropy.time import Time

MAX_BLOB = 160 * 1024**2
ROLE_INTERFACES = {"mount": 1, "camera": 2, "focus": 8, "filter": 16, "frame": 4096, "flat": 512}
ROLE_PROPERTIES = {"mount": "EQUATORIAL_EOD_COORD", "camera": "CCD_EXPOSURE",
                   "focus": "ABS_FOCUS_POSITION", "filter": "FILTER_SLOT", "frame": "ABS_ROTATOR_ANGLE",
                   "flat": "CAP_PARK"}


@dataclass(frozen=True)
class Equipment:
    name: str
    roles: frozenset
    classified: bool
    connected: bool
    details: tuple


class EquipmentError(RuntimeError):
    pass


class Cancelled(EquipmentError):
    pass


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


class IndiClient:
    def __init__(self, host, port, cancel):
        self.host, self.port, self.cancel = host, port, cancel
        self.vectors = {}
        self.images = {}
        self.driver_errors = {}
        self.revision = 0
        self.pending_bytes = 0
        self.parser = XMLPullParser(("start", "end"))
        self.parser.feed(b"<indi>")
        self.root = next(self.parser.read_events())[1]

    def __enter__(self):
        check_cancel(self.cancel)
        self.socket = create_connection((self.host, self.port), timeout=5)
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

    def feed(self, data):
        self.pending_bytes += len(data)
        if self.pending_bytes > MAX_BLOB * 2:
            raise EquipmentError("INDI 单条消息超过支持的传输大小")
        self.parser.feed(data)
        for event, root in self.parser.read_events():
            if event == "end" and (root.tag in ("message", "delProperty") or root.tag.endswith("Vector")):
                self.receive(root)
                self.root.remove(root)
                self.pending_bytes = 0

    def receive(self, element):
        device, name = element.get("device"), element.get("name")
        if element.tag == "message":
            detail = element.get("message", "")
            if device and detail.startswith("[ERROR]"):
                self.driver_errors[device] = detail.removeprefix("[ERROR]").strip()
            return
        if element.tag == "delProperty":
            for key in tuple(self.vectors):
                if key[0] == device and (not name or key[1] == name):
                    del self.vectors[key]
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
        vector = self.vectors.setdefault(key, Vector(tag[3:-6]))
        vector.state = element.get("state", vector.state)
        vector.permission = element.get("perm", vector.permission)
        vector.message = element.get("message", "")
        vector.label = element.get("label", vector.label or name)
        vector.group = element.get("group", vector.group)
        vector.rule = element.get("rule", vector.rule)
        vector.revision = self.revision
        for item in element:
            field_name = item.get("name")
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

    def discover_equipment(self, seconds=1.2):
        deadline = monotonic() + seconds
        while monotonic() < deadline:
            check_cancel(self.cancel)
            self.pump()
        return {device: self.equipment(device) for device, name in tuple(self.vectors) if name == "CONNECTION"}

    def equipment(self, device):
        connection = self.property(device, "CONNECTION")
        info = self.vectors.get((device, "DRIVER_INFO"))
        try:
            interface = int(info.values.get("DRIVER_INTERFACE", "")) if info else 0
        except ValueError:
            interface = 0
        roles = frozenset(role for role, bit in ROLE_INTERFACES.items()
                          if interface & bit or (device, ROLE_PROPERTIES[role]) in self.vectors)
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
        return Equipment(device, roles, bool(interface), connected, tuple(details))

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

    def connect_device(self, device):
        self.select(device, "CONNECTION", "CONNECT", seconds=20)

    def disconnect_device(self, device):
        self.select(device, "CONNECTION", "DISCONNECT", seconds=20)

    def write(self, device, name, values):
        vector = self.vectors.get((device, name))
        if vector is None:
            raise EquipmentError(f"{device} 缺少属性 {name}")
        if vector.permission == "ro" or any(key not in vector.values for key in values):
            raise EquipmentError(f"{device} 的 {name} 不支持此控制")
        command = Element(f"new{vector.kind}Vector", device=device, name=name)
        for key, value in values.items():
            if vector.kind == "Number":
                number = float(value)
                lower, upper = vector.bounds.get(key, (-float("inf"), float("inf")))
                if not isfinite(number) or not lower <= number <= upper:
                    raise EquipmentError(f"{device} 的 {key} 超出驱动允许范围（{lower:g}–{upper:g}）")
            SubElement(command, f"one{vector.kind}", name=key).text = str(value)
        self.send(command)
        return self.revision

    def command(self, device, name, values, *, seconds=12, force=False, confirm=None):
        vector = self.property(device, name)
        if vector.state == "Busy" and not force:
            raise EquipmentError(f"{device} 的 {name} 正忙")
        if not force and vector.state != "Alert" and all(self.matches(vector, key, value) for key, value in values.items()):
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
            if current.state in ("Ok", "Idle") and (confirm is None or confirm(current)):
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

    def position(self, device, name, key, value, tolerance=1e-3, seconds=90):
        self.command(device, name, {key: value}, seconds=seconds,
                     confirm=lambda current: abs(float(current.values[key]) - value) <= tolerance)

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
            current_ra = float(vector.values["RA"])
            current_dec = float(vector.values["DEC"])
            ra_error = (current_ra - hours + 12) % 24 - 12
            return abs(ra_error)*15 < .12 and abs(current_dec - degrees) < .12

        try:
            self.command(device, "EQUATORIAL_EOD_COORD", {"RA": hours, "DEC": degrees},
                         seconds=240, force=True, confirm=arrived)
            if self.cancel.wait(settle):
                check_cancel(self.cancel)
        except (EquipmentError, OSError) as error:
            if not self.abort(device, "TELESCOPE_ABORT_MOTION"):
                raise EquipmentError(f"{error}。无法发送停止转向的指令，请检查赤道仪") from error
            raise

    def take_exposure(self, device, duration, timeout_seconds):
        prop = self.property(device, "CCD_EXPOSURE")
        if prop.state == "Busy":
            raise EquipmentError("相机正在曝光")
        check_cancel(self.cancel)
        self.driver_errors.pop(device, None)
        self.enable_camera_images(device)
        marker = self.write(device, "CCD_EXPOSURE", {"CCD_EXPOSURE_VALUE": duration})

        def image_ready():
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
        payload = b64decode(data)
        if extension.endswith(".z"):
            decompressor = zlib.decompressobj()
            payload = decompressor.decompress(payload, MAX_BLOB + 1)
            if not decompressor.eof or len(payload) > MAX_BLOB:
                raise EquipmentError("相机 FITS 图像解压失败或尺寸过大")
        elif len(payload) > MAX_BLOB:
            raise EquipmentError("相机 FITS 图像超过支持的传输大小")
        if not extension.startswith((".fit", ".fts")):
            raise EquipmentError(f"相机返回 {extension}，请将驱动传输格式设为 FITS")
        return payload

    def enable_camera_images(self, device):
        self.send(_blob_request(device))


def _blob_request(device):
    request = Element("enableBLOB", device=device, name="CCD1")
    request.text = "Also"
    return request
