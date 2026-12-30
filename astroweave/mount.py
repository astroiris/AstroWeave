"""Manual INDI mount controls and live pointing readout."""

from math import isfinite
from xml.etree.ElementTree import Element, ParseError, tostring

from astropy import units as u
from astropy.coordinates import Angle
from astropy.time import Time
from astropy.utils import iers
from PyQt6.QtCore import QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtNetwork import QAbstractSocket, QTcpSocket
from PyQt6.QtWidgets import QFrame, QGridLayout, QWidget

from .connections import server_address
from .earth_orientation import offline_iers
from .indi import EquipmentError, IndiClient
from .plates import center_and_scale
from .site import site_number
from .ui import ACCENT, MUTED, button, column, label, panel, row


def hms(hours):
    minutes, seconds = divmod(round(hours * 3600) % 86400, 60)
    hour, minute = divmod(minutes, 60)
    return f"{hour:02d}:{minute:02d}:{seconds:02d}"


class MountPanel(QFrame):
    jog_requested = pyqtSignal(str)

    def __init__(self, settings, model):
        super().__init__()
        self.setObjectName("panel")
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

        layout = column(self, (14, 12, 14, 14), 10)
        layout.addWidget(label("手动控制", 23, weight=QFont.Weight.DemiBold))
        workspace = row(spacing=20)
        pad = QGridLayout()
        pad.setSpacing(8)
        self.directions = {}
        for direction, caption, y, x in (
                ("NORTH", "↑ 北", 0, 1), ("WEST", "← 西", 1, 0),
                ("EAST", "东 →", 1, 2), ("SOUTH", "↓ 南", 2, 1)):
            action = button(caption)
            font = action.font()
            font.setPixelSize(24)
            font.setWeight(QFont.Weight.DemiBold)
            action.setFont(font)
            action.setMinimumSize(86, 58)
            action.setToolTip("点按移动约 0.5 秒，优先使用驱动的微调速率")
            action.clicked.connect(lambda checked=False, key=direction: self.jog_requested.emit(key))
            pad.addWidget(action, y, x)
            self.directions[direction] = action
        keypad = QWidget()
        keypad_layout = column(keypad)
        keypad_layout.addLayout(pad)
        keypad_layout.setAlignment(pad, Qt.AlignmentFlag.AlignCenter)
        workspace.addWidget(keypad, 1)
        readings = panel()
        information = column(readings, (12, 8, 12, 8), 5)
        self.sidereal = label("", 19)
        self.solar = label("", 19)
        for clock in (self.sidereal, self.solar):
            clock.setToolTip("使用「设置 → 观测地点」中保存的经度，或赤道仪回报的经度")
        self.coords = label("", 24, ACCENT, QFont.Weight.DemiBold)
        self.source = label("", 15, MUTED)
        self.source.setWordWrap(True)
        self.guide_rates = label("", 15)
        self.guide_rates.setWordWrap(True)
        self.guide_rates.setAccessibleName("赤道仪脉冲导星倍率")
        self.guide_rates.setToolTip("倍率以恒星时速率为单位。更改赤道仪导星倍率后，请在 PHD2 中重新校准。")
        for widget in (self.sidereal, self.solar, self.coords, self.source, self.guide_rates):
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
        if selected and 1 <= endpoint[1] <= 65535 and self.socket.state() == QAbstractSocket.SocketState.UnconnectedState:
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

    def guide_rate_text(self):
        connection = self.vector("CONNECTION")
        if (not connection or connection.state not in ("Ok", "Idle")
                or connection.values.get("CONNECT") != "On"):
            return "导星倍率 · 等待赤道仪连接"
        rates = self.vector("GUIDE_RATE")
        if rates is None or rates.kind != "Number" or rates.permission == "wo":
            return "导星倍率 · 驱动未报告"
        if rates.state == "Alert":
            return "导星倍率 · 驱动报告异常"
        if rates.state == "Busy":
            return "导星倍率 · 等待驱动确认"
        axes = []
        for axis, key in (("RA", "GUIDE_RATE_WE"), ("Dec", "GUIDE_RATE_NS")):
            try:
                value = float(rates.values.get(key, ""))
            except (TypeError, ValueError):
                value = float("nan")
            shown = f"{value:.4g}×" if isfinite(value) and value >= 0 else "—"
            axes.append(f"{axis} {shown}")
        access = "（只读）" if rates.permission == "ro" else ""
        return f"导星倍率{access} · " + "   ".join(axes)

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
            try:
                return site_number(self.settings, "longitude")
            except ValueError:
                return None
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
        self.guide_rates.setText(self.guide_rate_text())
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
            self.coords.setText(f"赤经  {hms(ra)}\n赤纬  {dec_label}")
            self.source.setText(f"{'单张图像解算' if self.solution else '赤道仪回报'} · {epoch}")
        else:
            self.coords.setText("赤经  —\n赤纬  —")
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
                self.solar.setText("当地平太阳时 —")
            else:
                now = Time.now()
                utc = now.to_datetime()
                hours = utc.hour + utc.minute / 60 + utc.second / 3600
                with offline_iers():
                    try:
                        sidereal = now.sidereal_time("mean", longitude="greenwich")
                    except (iers.IERSRangeError, OSError, ValueError):
                        # Keep the clock and desktop usable if the local table cannot be read.
                        now.delta_ut1_utc = 0
                        sidereal = now.sidereal_time("mean", longitude="greenwich")
                self.sidereal.setText(f"当地恒星时 {hms(sidereal.hour + longitude / 15)}")
                self.solar.setText(f"当地平太阳时 {hms(hours + longitude / 15)}")
