"""Loopback INDI and PHD2 instruments for deterministic signal injection.

Only test processes use these ports. The camera writes an independent frame
counter to each FITS, so the receiver can check for stale or repeated images.
"""
from base64 import encodebytes
from contextlib import contextmanager
from io import BytesIO
import json
from math import hypot
from select import select
from socket import IPPROTO_TCP, TCP_NODELAY
from socketserver import StreamRequestHandler, ThreadingTCPServer
from threading import Event, Thread
from time import monotonic, sleep
from xml.etree.ElementTree import Element, SubElement, tostring, XMLPullParser
import zlib

import numpy as np
from astropy.io import fits


@contextmanager
def endpoint(handle):
    class Handler(StreamRequestHandler):
        def handle(self):
            self.connection.setsockopt(IPPROTO_TCP, TCP_NODELAY, 1)
            try:
                handle(self)
            except (ConnectionResetError, BrokenPipeError):
                # A test may deliberately cancel a command during a reply.
                pass

    with ThreadingTCPServer(("127.0.0.1", 0), Handler) as server:
        server.daemon_threads = True
        thread = Thread(target=server.serve_forever, args=(.02,))
        thread.start()
        try:
            yield server.server_address
        finally:
            server.shutdown()
            thread.join()


def star_field(index, position, optimum, exposure, gain, *, blank=False, bayer=False, camera_filter=""):
    """Synthesise a reproducible star field with a known focus minimum and read noise."""
    data = np.random.default_rng(index).normal(1000, 4, (128, 160))
    if not blank:
        width = hypot(2.7, (position - optimum) / 15)
        y, x = np.mgrid[-10:11, -10:11]
        star = 25000 * np.exp(-((x-.25)**2 + (y+.12)**2) / (2 * (width / 2.35482)**2))
        for row in range(16, 121, 32):
            for col in range(16, 153, 32):
                data[row-10:row+11, col-10:col+11] += star
    hdu = fits.PrimaryHDU(data.astype(np.uint16))
    hdu.header.update(FRAMEID=index, FOCUSPOS=position, EXPTIME=exposure, GAIN=gain)
    if bayer:
        hdu.header['BAYERPAT'] = 'RGGB'
    if camera_filter:
        hdu.header["FILTER"] = camera_filter
    out = BytesIO()
    hdu.writeto(out, checksum=True)
    return out.getvalue()


def vector(device, name, kind, values, *, state="Ok", define=False, bounds=None):
    prefix = "def" if define else "set"
    root = Element(prefix + kind + "Vector", device=device, name=name, state=state)
    for key, value in values.items():
        child = SubElement(root, ("def" if define else "one") + kind, name=key)
        if bounds is not None:
            child.attrib.update(min=str(bounds[0]), max=str(bounds[1]))
        child.text = str(value)
    return tostring(root) + b'\n'


def blob(payload, extension=".fits"):
    root = Element("setBLOBVector", device="CCD", name="CCD1", state="Ok")
    size = len(payload)
    if extension == ".fits.z":
        payload = zlib.compress(payload)
    item = SubElement(root, "oneBLOB", name="CCD1", format=extension, size=str(size))
    item.text = encodebytes(payload).decode()
    return tostring(root) + b'\n'


class Observatory:
    names = dict(camera="CCD", mount="Mount", filter="Wheel", focus="Focuser")

    def __init__(self, faults=None):
        self.faults = faults or {}
        self.count = self.guide_opens = self.guide_frames = 0
        self.started = Event()
        self.aborted = Event()
        self.motion_aborted = Event()
        self.guide_lost = Event()
        self.guiding = False
        self.parked = True
        self.tracking = True
        self.focus = 1000
        self.optimum = 1060
        self.slot = 1
        self.gain = 0
        self.moves = []
        self.commands = []
        self.initial_updates = []
        self.bad_readbacks = {}
        self.rpc = []
        self.guide_fault = None
        self.guide_interval = .035
        self.time_scale = 0.0
        self.last = b""

    @contextmanager
    def open(self):
        with endpoint(self.indi) as indi, endpoint(self.phd) as phd:
            self.indi_address, self.phd_address = indi, phd
            yield self

    def settings(self, path):
        from PyQt6.QtCore import QSettings
        cfg = QSettings(str(path), QSettings.Format.IniFormat)
        # Synthetic timed plans use an explicitly configured 0°, 0° site.
        cfg.setValue("site/latitude", 0.)
        cfg.setValue("site/longitude", 0.)
        for prefix, (host, port) in (("connection", self.indi_address), ("devices/guide", self.phd_address)):
            cfg.setValue(f"{prefix}/host", host)
            cfg.setValue(f"{prefix}/port", port)
        for role, name in self.names.items():
            cfg.setValue("connection/" + role, name)
        for role in ("mount", "filter", "focus"):
            cfg.setValue(f"devices/{role}/settle", 0.0)
        cfg.setValue("devices/camera/timeout", 1)
        cfg.setValue("devices/guide/settle_timeout", 2)
        cfg.setValue("devices/guide/settle_min", 0)
        cfg.setValue("devices/focus/autofocus_exposure", .05)
        cfg.sync()
        return cfg

    def definitions(self):
        def switch(device, prop, active, *choices):
            return vector(device, prop, "Switch", {key: "On" if key == active else "Off" for key in choices},
                          define=True)

        def number(device, prop, low, high, **values):
            return vector(device, prop, "Number", values, define=True, bounds=(low, high))

        for name in self.names.values():
            yield switch(name, "CONNECTION", "CONNECT", "CONNECT", "DISCONNECT")
        yield switch("CCD", "CCD_FRAME_TYPE", "FRAME_LIGHT", "FRAME_LIGHT", "FRAME_DARK")
        yield switch("CCD", "CCD_ABORT_EXPOSURE", None, "ABORT")
        yield number("CCD", "CCD_GAIN", 0, 400, GAIN=self.gain)
        yield number("CCD", "CCD_BINNING", 1, 2, HOR_BIN=1, VER_BIN=1)
        yield number("CCD", "CCD_EXPOSURE", .001, 5400, CCD_EXPOSURE_VALUE=0)
        yield number("Wheel", "FILTER_SLOT", 1, 5, FILTER_SLOT_VALUE=self.slot)
        yield number("Focuser", "ABS_FOCUS_POSITION", 0, 10000, FOCUS_ABSOLUTE_POSITION=self.focus)
        yield switch("Focuser", "FOCUS_ABORT_MOTION", None, "ABORT")
        yield switch("Mount", "TELESCOPE_PARK", "PARK" if self.parked else "UNPARK", "PARK", "UNPARK")
        yield switch("Mount", "ON_COORD_SET", "TRACK", "TRACK", "SYNC")
        yield switch("Mount", "TELESCOPE_TRACK_MODE", "TRACK_SIDEREAL", "TRACK_SIDEREAL")
        yield switch("Mount", "TELESCOPE_TRACK_STATE", "TRACK_ON" if self.tracking else "TRACK_OFF",
                     "TRACK_ON", "TRACK_OFF")
        yield switch("Mount", "TELESCOPE_ABORT_MOTION", None, "ABORT")
        yield number("Mount", "EQUATORIAL_EOD_COORD", -90, 90, RA=1, DEC=1)
        yield from self.initial_updates

    def indi(self, channel):
        write = channel.wfile.write
        parser = XMLPullParser(("end",))
        parser.feed(b"<indi>")
        while data := channel.rfile.read1(4096):
            parser.feed(data)
            for _, message in parser.read_events():
                if message.tag in ("getProperties", "enableBLOB") or message.tag.startswith("new"):
                    if not self.command(message, write):
                        return
                    message.clear()

    def command(self, message, write):
        if message.tag == "getProperties":
            write(b"".join(self.definitions()))
            return True
        if not message.tag.startswith("new"):
            return True
        device, name = message.get("device"), message.get("name")
        self.commands.append(name)
        values = {item.get("name"): item.text for item in message}
        if name == "CCD_EXPOSURE":
            return self.expose(write, float(values["CCD_EXPOSURE_VALUE"]))
        if name == "CCD_ABORT_EXPOSURE":
            self.aborted.set()
        if name == "TELESCOPE_ABORT_MOTION":
            self.motion_aborted.set()
        if name == "CCD_GAIN":
            self.gain = float(values["GAIN"])
        if name == "FILTER_SLOT":
            self.slot = int(values["FILTER_SLOT_VALUE"])
        if name == "ABS_FOCUS_POSITION":
            self.focus = int(values["FOCUS_ABSOLUTE_POSITION"])
            self.moves.append(self.focus)
        if name == "TELESCOPE_PARK":
            self.parked = values["PARK"] == "On"
        if name == "TELESCOPE_TRACK_STATE":
            self.tracking = values["TRACK_ON"] == "On"
        write(vector(device, name, message.tag[3:-6], self.bad_readbacks.get(name, values)))
        return True

    def expose(self, write, exposure):
        self.count += 1
        index = self.count
        fault = self.faults.get(index)
        self.started.set()
        prop = ("CCD", "CCD_EXPOSURE", "Number")
        if fault == "late":
            write(self.last)
        write(vector(*prop, {"CCD_EXPOSURE_VALUE": exposure}, state="Busy"))
        if fault == "disconnect":
            return False
        if fault == "silent":
            return True
        if fault == "xml":
            write(b"<setNumberVector></bad>\n")
            return True
        if fault == "alert":
            write(vector(*prop, {}, state="Alert"))
            return True
        if fault == "offline":
            write(vector("CCD", "CONNECTION", "Switch", {"CONNECT": "Off", "DISCONNECT": "On"}))
            return True
        if self.time_scale:
            sleep(exposure * self.time_scale)
        if fault == "tracking":
            self.tracking = False
            write(vector("Mount", "TELESCOPE_TRACK_STATE", "Switch", {"TRACK_ON": "Off", "TRACK_OFF": "On"}))
        if fault == "wheel_moved":
            self.slot = 3
            write(vector("Wheel", "FILTER_SLOT", "Number", {"FILTER_SLOT_VALUE": self.slot}))
        data = star_field(index, self.focus, self.optimum, exposure, self.gain, blank=fault == "cloud",
                          bayer=fault == "bayer", camera_filter="Red" if fault == "filter_header" else "")
        if fault == "checksum":
            data = data[:4096] + bytes([data[4096] ^ 1]) + data[4097:]
        if fault == "truncated":
            data = data[:-2880]
        if fault == "bitpix":
            data = data.replace(b"BITPIX  =                   16", b"BITPIX  =                   12", 1)
        packet = blob(data, ".fits.z" if fault in ("compressed", "zlib") else ".fits")
        if fault in ("zlib", "base64"):
            start = packet.index(b">", packet.index(b"<oneBLOB")) + 1
            packet = packet[:start] + (b"AA" if fault == "zlib" else b"?") + packet[start+1:]
        done = vector(*prop, {"CCD_EXPOSURE_VALUE": 0})
        if fault == "late":
            write(done)
            sleep(.05)
            write(packet)
        elif fault == "first":
            write(packet + done)
        elif fault == "fragment":
            for start in range(0, len(packet), 317):
                write(packet[start:start+317])
            write(done)
        else:
            write(done + packet)
        self.last = packet
        return True

    def phd(self, channel):
        def send(message):
            channel.wfile.write(json.dumps(message).encode() + b"\r\n")

        def state():
            return "Guiding" if self.guiding else "Stopped"

        send({"Event": "AppState", "State": state()})
        watching = False
        frame = 0
        while True:
            if select([channel.connection], [], [], self.guide_interval)[0]:
                line = channel.rfile.readline()
                if not line:
                    return
                message = json.loads(line)
                method = message["method"]
                self.rpc.append(method)
                if method in ("guide", "stop_capture"):
                    self.guiding = method == "guide"
                result = {"get_current_equipment": {}, "get_app_state": state(), "get_connected": True,
                          "get_exposure": 2000, "get_exposure_durations": [1000, 2000],
                          "get_profile": {"id": 1, "name": "Test"}, "get_algo_param_names": []}.get(method, 0)
                send({"jsonrpc": "2.0", "id": message["id"], "result": result})
                if method == "guide" and self.guide_fault == "calibration":
                    send({"Event": "StartCalibration"})
                    send({"Event": "CalibrationFailed", "Reason": "RA Calibration Failed: star did not move enough"})
                    # No SettleDone until the client stops the camera.
                elif method in ("guide", "dither"):
                    send({"Event": "SettleDone", "Status": 0})
            elif self.guiding:
                if not watching:
                    self.guide_opens += 1
                    watching = True
                self.guide_frames += 1
                frame += 1
                if self.guide_fault == "drop" and self.guide_opens == 1 and self.started.is_set():
                    self.guide_lost.set()
                    return
                if self.guide_fault == "lost" or (self.guide_fault == "intermittent" and
                                                   self.started.is_set() and frame % 8 == 0):
                    self.guide_lost.set()
                    send({"Event": "StarLost"})
                    continue
                send({"Event": "GuideStep", "Frame": frame, "Time": monotonic(),
                      "RADistanceRaw": .2, "DECDistanceRaw": .15, "SNR": 15})
