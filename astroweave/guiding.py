"""PHD2 event monitoring and integrated guiding controls."""

from collections import deque
from math import hypot, isfinite, sqrt
import json
from time import monotonic

from PyQt6.QtCore import QObject, QPointF, QSignalBlocker, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen, QPolygonF
from PyQt6.QtNetwork import QAbstractSocket, QTcpSocket
from PyQt6.QtWidgets import QPlainTextEdit, QWidget

from .phd2 import launch_options
from .ui import ACCENT, MUTED, ComboBox, button, column, label, row

STATE_NAMES = {"Stopped": "已停止", "Selected": "已选择导星星", "Calibrating": "正在校准",
               "Guiding": "正在导星", "LostLock": "导星星丢失", "Paused": "已暂停",
               "Looping": "循环曝光", "Settling": "等待导星稳定"}


class GuideMonitor(QObject):
    changed = pyqtSignal()
    notice = pyqtSignal(str)

    def __init__(self, settings, model):
        super().__init__(model)
        self.settings, self.model = settings, model
        self.socket = QTcpSocket(self)
        self.socket.connected.connect(self.connected)
        self.socket.disconnected.connect(self.disconnected)
        self.socket.errorOccurred.connect(self.network_error)
        self.socket.readyRead.connect(self.receive)
        self.timer = QTimer(self)
        self.timer.setInterval(2500)
        self.timer.timeout.connect(self.poll)
        self.socket.setReadBufferSize(1024 * 1024)
        self.endpoint = None
        self.buffer = b""
        self.pending = {}
        self.identifier = 0
        self.state = "Stopped"
        self.version = ""
        self.devices_connected = False
        self.pixel_scale = None
        self.samples = deque(maxlen=120)
        self.profiles = []
        self.profile = ""
        self.exposure = None
        self.equipment = {}
        self.transport = False
        self.enabled = False

    def start(self):
        self.enabled = True
        self.timer.start()
        self.poll()

    def stop(self):
        self.enabled = False
        self.timer.stop()
        self.socket.abort()

    def reset(self):
        self.socket.abort()
        self.samples.clear()
        self.pixel_scale = None
        self.version = ""
        self.profile = ""
        self.profiles = []
        self.exposure = None
        self.equipment = {}
        self.changed.emit()
        if self.enabled:
            self.poll()

    def poll(self):
        if not self.enabled:
            return
        config = launch_options(self.settings)
        endpoint = config["host"], config["port"]
        if endpoint != self.endpoint:
            self.endpoint = endpoint
            self.socket.abort()
        state = self.socket.state()
        if state == QAbstractSocket.SocketState.UnconnectedState:
            self.socket.connectToHost(*endpoint)
        elif state == QAbstractSocket.SocketState.ConnectedState:
            if any(monotonic() - started > 10 for _, started in self.pending.values()):
                self.socket.abort()
                return
            for method in ("get_app_state", "get_connected", "get_profile", "get_exposure",
                           "get_pixel_scale", "get_current_equipment"):
                self.send(method)

    def send(self, method):
        if any(name == method for name, _ in self.pending.values()):
            return
        self.identifier += 1
        self.pending[self.identifier] = method, monotonic()
        message = {"jsonrpc": "2.0", "method": method, "params": {}, "id": self.identifier}
        self.socket.write(json.dumps(message).encode() + b"\r\n")

    def connected(self):
        self.transport = True
        self.buffer = b""
        self.pending.clear()
        self.samples.clear()
        for method in ("get_profiles", "get_profile", "get_connected", "get_app_state", "get_pixel_scale",
                       "get_exposure", "get_current_equipment"):
            self.send(method)
        self.notice.emit("PHD2 事件服务器已连接")
        self.changed.emit()

    def disconnected(self):
        self.transport = False
        self.devices_connected = False
        self.pending.clear()
        self.buffer = b""
        self.model.guide = (False, ())
        self.model.changed.emit()
        self.changed.emit()

    def network_error(self, _error):
        if self.transport:
            self.notice.emit("PHD2 连接中断，正在重试")
        self.disconnected()

    def receive(self):
        self.buffer += bytes(self.socket.readAll())
        if len(self.buffer) > 1024 * 1024:
            self.socket.abort()
            return
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            if not line.strip():
                continue
            try:
                message = json.loads(line)
                if isinstance(message, dict):
                    self.message(message)
            except (ValueError, TypeError, KeyError):
                continue
        self.changed.emit()

    def message(self, message):
        if "id" in message:
            pending = self.pending.pop(message["id"], None)
            if pending is None:
                return
            method = pending[0]
            if "error" in message:
                return
            result = message.get("result")
            if method == "get_profiles" and isinstance(result, list):
                self.profiles = [profile for profile in result if isinstance(profile, dict)
                                 and isinstance(profile.get("name"), str) and isinstance(profile.get("id"), int)]
            elif method == "get_profile" and isinstance(result, dict):
                self.profile = result.get("name", "")
            elif method == "get_connected":
                self.devices_connected = bool(result)
                details = (f"PHD2 · {STATE_NAMES.get(self.state, self.state)}",)
                new = self.devices_connected, details
                if self.model.guide != new:
                    self.model.guide = new
                    self.model.changed.emit()
            elif method == "get_app_state" and isinstance(result, str):
                self.state = result
            elif method == "get_pixel_scale" and isinstance(result, (int, float)) and isfinite(result) and result > 0:
                self.pixel_scale = float(result)
            elif method == "get_exposure" and isinstance(result, (int, float)):
                self.exposure = result / 1000
            elif method == "get_current_equipment" and isinstance(result, dict):
                self.equipment = result
            return

        kind = message.get("Event")
        if kind == "Version":
            self.version = message.get("PHDVersion", "")
        elif kind == "AppState":
            self.state = message.get("State", "Stopped")
        elif kind == "StartGuiding":
            self.samples.clear()
            self.state = "Guiding"
            self.send("get_pixel_scale")
            self.notice.emit("开始导星")
        elif kind == "GuideStep":
            # PHD2 reports the driver's display name in Mount. AO samples carry Pos.
            if "Pos" in message:
                return
            ra, dec = float(message["RADistanceRaw"]), float(message["DECDistanceRaw"])
            snr = float(message.get("SNR", 0))
            if isfinite(ra) and isfinite(dec) and not message.get("ErrorCode"):
                self.samples.append((ra, dec, snr))
        elif kind in ("StarLost", "LockPositionLost"):
            self.state = "LostLock"
            self.notice.emit(f"导星星丢失 · {message.get('Status', '请检查云量、曝光与星点信噪比')}")
        elif kind == "Settling":
            self.state = "Settling"
        elif kind == "SettleDone":
            if message.get("Status") == 0:
                self.state = "Guiding"
                self.notice.emit("导星已稳定")
            else:
                self.notice.emit(f"稳定失败 · {message.get('Error', '请检查导星误差')}")
        elif kind == "GuidingStopped":
            self.state = "Stopped"
            self.notice.emit("导星已停止")
        elif kind == "Paused":
            self.state = "Paused"
        elif kind == "Resumed":
            self.state = "Guiding"
        elif kind == "Alert":
            self.notice.emit(f"PHD2 · {message.get('Msg', '')}")
        elif kind in ("CalibrationComplete", "CalibrationFailed"):
            self.notice.emit("导星校准完成" if kind == "CalibrationComplete" else
                            f"导星校准失败 · {message.get('Reason', '')}")
        elif kind == "ConfigurationChange":
            for method in ("get_profile", "get_profiles", "get_pixel_scale", "get_exposure"):
                self.send(method)


class GuideGraph(QWidget):
    def __init__(self, monitor):
        super().__init__()
        self.monitor = monitor
        self.setMinimumHeight(145)
        self.setAccessibleName("PHD2 赤经赤纬导星误差曲线")
        monitor.changed.connect(self.update)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#171b20"))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        samples = list(self.monitor.samples)
        factor = self.monitor.pixel_scale or 1
        limit = max([2, *(abs(value * factor) * 1.15 for sample in samples for value in sample[:2])])
        bottom, top = self.height() - 22, 16
        middle = (bottom + top) / 2
        painter.setPen(QPen(QColor("#3b4651"), 1))
        painter.drawLine(45, int(middle), self.width()-10, int(middle))
        painter.setPen(QColor(MUTED))
        unit = "″" if self.monitor.pixel_scale else "px"
        painter.drawText(5, 18, f"+{limit:.1f}")
        painter.drawText(5, int(middle)+5, "0")
        painter.drawText(5, bottom, f"−{limit:.1f}")
        painter.drawText(8, self.height()-4, unit)
        painter.drawText(54, self.height()-4, "赤经")
        painter.setPen(QColor("#e6a28c"))
        painter.drawText(98, self.height()-4, "赤纬")
        for channel, color in ((0, ACCENT), (1, "#e6a28c")):
            painter.setPen(QPen(QColor(color), 1.4))
            points = [QPointF(45 + i * (self.width()-55) / 119,
                              middle - sample[channel] * factor * (bottom-top) / (2*limit))
                      for i, sample in enumerate(samples)]
            if len(points) >= 2:
                painter.drawPolyline(QPolygonF(points))
        if not samples:
            painter.setPen(QColor(MUTED))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "等待导星数据")


class GuidePanel(QWidget):
    command = pyqtSignal(str, object)
    def __init__(self, settings, model, controls):
        super().__init__()
        self.settings, self.model, self.controls = settings, model, controls
        self.monitor = model.guide_monitor
        layout = column(self, spacing=9)
        management = row(spacing=7)
        self.launch = button("启动 PHD2")
        self.launch.clicked.connect(model.start_phd2)
        management.addWidget(self.launch)
        self.refresh = button("刷新配置")
        self.refresh.clicked.connect(model.inspect_guide)
        management.addWidget(self.refresh)
        self.loop = button("循环曝光")
        self.loop.clicked.connect(lambda: self.command.emit("guide_loop", None))
        management.addWidget(self.loop)
        self.dither = button("抖动")
        self.dither.clicked.connect(lambda: self.command.emit("dither", None))
        management.addWidget(self.dither)
        layout.addLayout(management)
        configuration = row(spacing=7)
        configuration.addWidget(label("PHD2 配置", 12, MUTED))
        self.profiles = ComboBox()
        self.profiles.setAccessibleName("PHD2 设备配置")
        self.profiles.setEditable(True)
        self.profiles.lineEdit().setPlaceholderText("跟随 PHD2 当前配置")
        self.profiles.setCurrentText(controls["profile"].text())
        self.profiles.currentTextChanged.connect(controls["profile"].setText)
        controls["profile"].textChanged.connect(self.profiles.setCurrentText)
        configuration.addWidget(self.profiles, 1)
        layout.addLayout(configuration)
        self.summary = label("", 12, ACCENT)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.equipment = label("", 11, MUTED)
        self.equipment.setWordWrap(True)
        layout.addWidget(self.equipment)
        self.metrics = label("", 12)
        self.metrics.setWordWrap(True)
        layout.addWidget(self.metrics)
        layout.addWidget(GuideGraph(self.monitor))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(100)
        self.log.document().setMaximumBlockCount(200)
        self.log.setAccessibleName("PHD2 运行日志")
        layout.addWidget(self.log)
        self.monitor.changed.connect(self.update_status)
        self.monitor.notice.connect(self.log.appendPlainText)
        model.status.connect(self.report)
        model.changed.connect(self.update_actions)
        self.update_status()
        self.update_actions()

    def showEvent(self, event):
        super().showEvent(event)
        self.monitor.start()

    def report(self, message):
        if "PHD2" in message:
            self.log.appendPlainText(message)

    def update_actions(self):
        idle = self.model.session.operation is None
        self.launch.setEnabled(idle)
        self.refresh.setEnabled(idle)
        self.profiles.setEnabled(idle)
        self.loop.setEnabled(idle and self.monitor.devices_connected)
        self.dither.setEnabled(idle and self.monitor.devices_connected and self.monitor.state == "Guiding")
        names = [entry["name"] for entry in self.monitor.profiles]
        if [self.profiles.itemText(i) for i in range(self.profiles.count())] != names:
            previous = self.profiles.currentText()
            with QSignalBlocker(self.profiles):
                self.profiles.clear()
                self.profiles.addItems(names)
                self.profiles.setCurrentText(previous)

    def update_status(self):
        monitor = self.monitor
        config = launch_options(self.settings)
        if not monitor.transport:
            self.summary.setText(f"PHD2 · {config['host']}:{config['port']} · 等待事件服务器")
            self.metrics.clear()
            self.equipment.clear()
        else:
            state = STATE_NAMES.get(monitor.state, monitor.state)
            device = "设备已连接" if monitor.devices_connected else "设备未连接"
            self.summary.setText(f"PHD2 {monitor.version} · {device} · {state}" +
                                 (f" · {monitor.profile}" if monitor.profile else ""))
            devices = []
            for role, name in (("camera", "相机"), ("mount", "赤道仪")):
                equipment = monitor.equipment.get(role, {})
                if isinstance(equipment, dict) and equipment.get("name"):
                    devices.append(f"{name} · {equipment['name']}")
            self.equipment.setText("  |  ".join(devices))
            if monitor.samples:
                factor = monitor.pixel_scale or 1
                ra = sqrt(sum(sample[0]**2 for sample in monitor.samples)/len(monitor.samples))*factor
                dec = sqrt(sum(sample[1]**2 for sample in monitor.samples)/len(monitor.samples))*factor
                unit = "″" if monitor.pixel_scale else " px"
                self.metrics.setText(f"最近 {len(monitor.samples)} 帧 RMS · RA {ra:.2f}{unit} · "
                                     f"Dec {dec:.2f}{unit} · 总计 {hypot(ra,dec):.2f}{unit} · "
                                     f"SNR {monitor.samples[-1][2]:.1f}")
            else:
                exposure = f" · 曝光 {monitor.exposure:g} s" if monitor.exposure is not None else ""
                self.metrics.setText("等待导星星点与误差数据" + exposure)
        self.update_actions()
