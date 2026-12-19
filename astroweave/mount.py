"""Manual INDI mount controls and live pointing readout."""

from math import isfinite
from xml.etree.ElementTree import Element, ParseError, tostring

from astropy import units as u
from astropy.coordinates import Angle
from astropy.time import Time
from astropy.utils import iers
from PyQt6.QtCore import QTimer, pyqtSignal
from PyQt6.QtNetwork import QAbstractSocket, QTcpSocket
from PyQt6.QtWidgets import QGridLayout, QWidget

from .connections import server_address
from .indi import EquipmentError, IndiClient
from .plates import center_and_scale
from .ui import ACCENT, MUTED, button, column, label, panel, row


def hms(hours):
    minutes, seconds = divmod(round(hours * 3600) % 86400, 60)
    hour, minute = divmod(minutes, 60)
    return f"{hour:02d}:{minute:02d}:{seconds:02d}"


class MountPanel(QWidget):
    jog_requested = pyqtSignal(str)

    def __init__(self, settings, model):
        super().__init__()
        self.settings, self.model = settings, model
        self.endpoint = None
        self.reader = None
        self.solution = None
        self.reference = None
        self.socket = QTcpSocket(self)
        self.socket.setReadBufferSize(128 * 1024)
        self.socket.connected.connect(self.subscribe)
        self.socket.disconnected.connect(self.clear_reading)
        self.socket.readyRead.connect(self.read)

        layout = column(self, spacing=6)
        layout.addWidget(label("手动控制", 15))
        workspace = row(spacing=20)
        pad = QGridLayout()
        pad.setSpacing(4)
        self.directions = {}
        for direction, caption, y, x in (
                ("NORTH", "↑ 北", 0, 1), ("WEST", "← 西", 1, 0),
                ("EAST", "东 →", 1, 2), ("SOUTH", "↓ 南", 2, 1)):
            action = button(caption)
            action.setToolTip("点按移动约 0.5 秒，优先使用驱动的微调速率")
            action.clicked.connect(lambda checked=False, key=direction: self.jog_requested.emit(key))
            pad.addWidget(action, y, x)
            self.directions[direction] = action
        workspace.addLayout(pad)
        readings = panel()
        information = column(readings, (10, 6, 10, 6), 4)
        self.sidereal = label("", 12)
        self.solar = label("", 12)
        self.coords = label("", 13, ACCENT)
        self.source = label("", 11, MUTED)
        for widget in (self.sidereal, self.solar, self.coords, self.source):
            information.addWidget(widget)
        workspace.addWidget(readings, 1)
        layout.addLayout(workspace)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.poll)
        model.changed.connect(self.poll)
        model.guide_monitor.changed.connect(self.refresh)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()
        self.poll()

    def hideEvent(self, event):
        self.timer.stop()
        self.socket.abort()
        self.clear_reading()
        super().hideEvent(event)

    def clear_reading(self):
        self.reader = None
        self.refresh()

    def poll(self):
        if not self.isVisible():
            return
        selected = self.model.selections["mount"]
        endpoint = (*server_address(self.settings), selected)
        if endpoint != self.endpoint:
            if self.endpoint is not None and self.endpoint[2] != selected:
                self.set_solution(None)
            self.endpoint = endpoint
            self.socket.abort()
            self.reader = None
        if selected and self.socket.state() == QAbstractSocket.SocketState.UnconnectedState:
            self.socket.connectToHost(*endpoint[:2])
        self.refresh()

    def subscribe(self):
        host, port, device = self.endpoint
        self.reader = IndiClient(host, port, None)
        self.socket.write(tostring(Element("getProperties", version="1.7", device=device)))

    def read(self):
        if self.reader is None:
            self.socket.readAll()
            return
        try:
            self.reader.feed(bytes(self.socket.readAll()))
            if self.reader.pending_bytes > 128 * 1024:
                self.socket.abort()
        except (ParseError, EquipmentError):
            self.socket.abort()
        self.refresh(update_clock=False)

    def vector(self, name):
        return self.reader.vectors.get((self.endpoint[2], name)) if self.reader else None

    def pointing(self):
        connection = self.vector("CONNECTION")
        if connection is None or connection.state == "Alert" or connection.values.get("CONNECT") != "On":
            return None
        for prop, epoch in (("EQUATORIAL_EOD_COORD", "JNow"), ("EQUATORIAL_COORD", "J2000")):
            vector = self.vector(prop)
            if vector:
                try:
                    ra = float(vector.values["RA"])
                    dec = float(vector.values["DEC"])
                except (KeyError, ValueError):
                    continue
                if isfinite(ra) and -90 <= dec <= 90:
                    return ra % 24, dec, epoch
        return None

    def longitude(self):
        if self.settings.contains("site/longitude"):
            return self.settings.value("site/longitude", 0.0, type=float)
        location = self.vector("GEOGRAPHIC_COORD")
        if location and location.state == "Ok":
            try:
                longitude = float(location.values["LONG"])
            except (KeyError, ValueError):
                return None
            if -180 <= longitude <= 360:
                return (longitude + 180) % 360 - 180
        return None

    def set_solution(self, frame):
        self.solution = None
        self.reference = self.pointing() if frame is not None else None
        if frame is not None and frame.wcs is not None:
            try:
                center, _, _ = center_and_scale(frame)
                if isfinite(center.ra.hour) and isfinite(center.dec.deg):
                    self.solution = (center.ra.hour, center.dec.deg, "ICRS")
            except (ValueError, TypeError, AttributeError):
                pass
        self.refresh()

    def refresh(self, update_clock=True):
        pointing = self.pointing()
        if self.solution and self.reference is None:
            self.reference = pointing
        if self.reference and pointing:
            ra, dec, epoch = self.reference
            if epoch != pointing[2] or abs((pointing[0] - ra + 12) % 24 - 12) * 15 > .05 or abs(pointing[1] - dec) > .05:
                self.solution = self.reference = None
        displayed = self.solution or pointing
        if displayed:
            ra, dec, epoch = displayed
            dec_label = Angle(dec, u.deg).to_string(sep=":", precision=0, pad=True, alwayssign=True)
            self.coords.setText(f"RA {hms(ra)}   Dec {dec_label}")
            self.source.setText(f"{'单张图像解算' if self.solution else '赤道仪回报'} · {epoch}")
        else:
            self.coords.setText("RA —   Dec —")
            self.source.setText("等待赤道仪坐标或单张图像解算")

        park = self.vector("TELESCOPE_PARK")
        parked = park and (park.state == "Busy" or park.values.get("PARK") == "On")
        mount_coords = self.vector("EQUATORIAL_EOD_COORD")
        guiding = self.model.guide_monitor.state in ("Guiding", "Calibrating", "LostLock", "Settling")
        idle = self.model.session.operation is None and not parked and not guiding and (
            mount_coords is None or mount_coords.state != "Busy")
        for direction, action in self.directions.items():
            axis = "NS" if direction in ("NORTH", "SOUTH") else "WE"
            motion = self.vector(f"TELESCOPE_MOTION_{axis}")
            action.setEnabled(bool(pointing and idle and self.model.in_use("mount") and motion and motion.permission != "ro"
                                   and f"MOTION_{direction}" in motion.values))

        if update_clock:
            longitude = self.longitude()
            if longitude is None or not isfinite(longitude):
                self.sidereal.setText("当地恒星时 —")
                self.solar.setText("当地平太阳时 —（请设置观测经度）")
            else:
                now = Time.now()
                utc = now.to_datetime()
                hours = utc.hour + utc.minute / 60 + utc.second / 3600
                with iers.conf.set_temp("auto_download", False):
                    try:
                        sidereal = now.sidereal_time("mean", longitude="greenwich")
                    except iers.IERSRangeError:
                        now.delta_ut1_utc = 0
                        sidereal = now.sidereal_time("mean", longitude="greenwich")
                self.sidereal.setText(f"当地恒星时 {hms(sidereal.hour + longitude / 15)}")
                self.solar.setText(f"当地平太阳时 {hms(hours + longitude / 15)}")
