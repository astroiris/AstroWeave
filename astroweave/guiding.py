"""PHD2 event monitoring and integrated guiding controls."""

from collections import deque
from math import hypot, isfinite, sqrt
import json
from time import monotonic

from PyQt6.QtCore import QObject, QPointF, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen, QPolygonF
from PyQt6.QtNetwork import QAbstractSocket, QTcpSocket
from PyQt6.QtWidgets import QCheckBox, QMessageBox, QPlainTextEdit, QWidget

from .guide_camera import CAMERA_HELP, CAMERA_METHODS, GuideCameraReadout, active_ao_name, primary_guide_axes
from .observing import rig_settings
from .phd2 import calibration_error, error_message, launch_options
from .ui import ACCENT, MUTED, button, column, label, row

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
        self.settling = False
        self.version = ""
        self.devices_connected = False
        self.camera = GuideCameraReadout()
        self.unavailable_methods = set()
        self.samples = deque(maxlen=120)
        self.saturated = False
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

    def clear_samples(self):
        self.samples.clear()
        self.saturated = False

    def reset(self):
        self.socket.abort()
        self.clear_samples()
        self.camera = GuideCameraReadout()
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
            if not 1 <= endpoint[1] <= 65535:
                self.notice.emit("PHD2 端口无效，请在设备默认值中重新保存导星服务器设置")
        if not 1 <= endpoint[1] <= 65535:
            return
        state = self.socket.state()
        if state == QAbstractSocket.SocketState.UnconnectedState:
            self.socket.connectToHost(*endpoint)
        elif state == QAbstractSocket.SocketState.ConnectedState:
            if any(monotonic() - started > 10 for _, started in self.pending.values()):
                self.socket.abort()
                return
            for method in ("get_app_state", "get_connected", "get_profile", "get_exposure",
                           "get_current_equipment"):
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
        self.unavailable_methods.clear()
        self.clear_samples()
        for method in ("get_profiles", "get_profile", "get_connected", "get_app_state",
                       "get_exposure", "get_current_equipment"):
            self.send(method)
        self.notice.emit("PHD2 事件服务器已连接")
        self.changed.emit()

    def disconnected(self):
        self.transport = False
        self.devices_connected = False
        self.state = "Stopped"
        self.settling = False
        self.camera = GuideCameraReadout()
        self.equipment = {}
        self.profile = self.version = ""
        self.profiles = []
        self.exposure = None
        self.clear_samples()
        self.pending.clear()
        self.buffer = b""
        self.model.guide = (False, ())
        self.model.changed.emit()
        self.changed.emit()

    @property
    def pixel_scale(self):
        return self.camera.pixel_scale

    def camera_connected(self):
        device = self.equipment.get("camera")
        return isinstance(device, dict) and device.get("connected") is True

    def clear_camera(self):
        self.camera = GuideCameraReadout()
        self.clear_samples()
        # Pending readbacks belong to the former camera or equipment profile.
        self.pending = {key: request for key, request in self.pending.items() if request[0] not in CAMERA_METHODS}

    def set_state(self, state):
        if not isinstance(state, str):
            return
        if self.settling and state in ("Guiding", "LostLock"):
            state = "Settling"
        elif state != "Settling":
            self.settling = False
        if state != self.state:
            self.camera.reset_cadence()
            self.saturated = False
        self.state = state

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
            except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
                continue
        self.changed.emit()

    def message(self, message):
        if "id" in message:
            pending = self.pending.pop(message["id"], None)
            if pending is None:
                return
            method = pending[0]
            if method in CAMERA_METHODS:
                error = message.get("error")
                if isinstance(error, dict) and error.get("code") == -32601:
                    self.unavailable_methods.add(method)
                if self.camera_connected():
                    previous_binning = self.camera.binning
                    previous_scale = self.camera.pixel_scale
                    self.camera.reply(method, message.get("result") if error is None else None)
                    if ((previous_binning is not None and previous_binning != self.camera.binning) or
                            (previous_scale is not None and previous_scale != self.camera.pixel_scale)):
                        self.clear_samples()
                        self.camera.reset_cadence()
                return
            if "error" in message:
                return
            result = message.get("result")
            if method == "get_profiles" and isinstance(result, list):
                self.profiles = [profile for profile in result if isinstance(profile, dict)
                                 and isinstance(profile.get("name"), str) and isinstance(profile.get("id"), int)]
            elif method == "get_profile" and isinstance(result, dict) and isinstance(result.get("name"), str):
                name = result.get("name", "")
                if self.profile and self.profile != name:
                    self.clear_camera()
                self.profile = name
            elif method == "get_connected":
                self.devices_connected = result is True
                details = (f"PHD2 · {STATE_NAMES.get(self.state, self.state)}",)
                new = self.devices_connected, details
                if self.model.guide != new:
                    self.model.guide = new
                    self.model.changed.emit()
            elif method == "get_app_state" and isinstance(result, str):
                self.set_state(result)
            elif method == "get_exposure" and type(result) in (int, float) and isfinite(result) and result > 0:
                self.exposure = result / 1000
            elif method == "get_current_equipment" and isinstance(result, dict):
                if (self.equipment.get("camera") != result.get("camera")
                        or active_ao_name(self.equipment) != active_ao_name(result)):
                    self.clear_camera()
                self.equipment = result
                if self.camera_connected():
                    for name in CAMERA_METHODS:
                        if name not in self.unavailable_methods:
                            self.send(name)
            return

        kind = message.get("Event")
        if kind == "Version":
            self.version = message.get("PHDVersion", "")
        elif kind == "AppState":
            self.set_state(message.get("State", "Stopped"))
        elif kind == "StartGuiding":
            self.clear_samples()
            self.camera.reset_cadence()
            self.settling = False
            self.set_state("Guiding")
            self.send("get_current_equipment")
            self.notice.emit("开始导星")
        elif kind == "GuideStep":
            axes = primary_guide_axes(message, active_ao_name(self.equipment))
            if axes is None:
                return
            ra, dec = (float(message[key]) for key in axes)
            snr = float(message.get("SNR", 0))
            code = message.get("ErrorCode", 0)
            if type(code) is int and code in (0, 1) and all(isfinite(v) for v in (ra, dec, snr)) and snr > 0:
                if self.state == "LostLock":
                    self.set_state("Guiding")
                if self.state == "Guiding":
                    # PHD2 can still measure a clipped star. Its centroid should
                    # not be mixed into the RMS of the subsequent clean frames.
                    self.saturated = code == 1
                    if self.saturated:
                        self.samples.clear()
                        self.camera.reset_cadence()
                    else:
                        self.samples.append((ra, dec, snr))
                        self.camera.observe_step(message)
            else:
                self.saturated = False
                self.camera.reset_cadence()
        elif kind in ("StarLost", "LockPositionLost"):
            self.set_state("LostLock")
            self.notice.emit(f"导星星丢失 · {message.get('Status', '请检查云量、曝光与星点信噪比')}")
        elif kind in ("SettleBegin", "Settling"):
            self.settling = True
            self.set_state("Settling")
        elif kind == "SettleDone":
            self.settling = False
            if message.get("Status") == 0:
                self.set_state("Guiding")
                self.notice.emit("导星已稳定")
            else:
                self.set_state("LostLock")
                self.notice.emit("稳定失败 · " + error_message(str(message.get("Error") or "请检查导星误差")))
        elif kind == "GuidingStopped":
            self.set_state("Stopped")
            self.notice.emit("导星已停止")
        elif kind == "Paused":
            self.set_state("Paused")
        elif kind == "Resumed":
            self.set_state("Guiding")
        elif kind == "Alert":
            self.notice.emit(f"PHD2 · {message.get('Msg', '')}")
        elif kind == "CalibrationComplete":
            self.notice.emit("导星校准完成")
        elif kind == "CalibrationFailed":
            self.settling = False
            self.set_state("LostLock")
            self.notice.emit(calibration_error(message.get("Reason")))
            self.send("get_app_state")
        elif kind == "ConfigurationChange":
            for method in ("get_profile", "get_profiles", "get_current_equipment", "get_exposure"):
                self.send(method)


class GuideGraph(QWidget):
    def __init__(self, monitor):
        super().__init__()
        self.monitor = monitor
        self.setMinimumHeight(145)
        self.setAccessibleName("PHD2 导星误差曲线")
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
        names = ("X", "Y") if active_ao_name(self.monitor.equipment) else ("赤经", "赤纬")
        painter.drawText(54, self.height()-4, names[0])
        painter.setPen(QColor("#e6a28c"))
        painter.drawText(98, self.height()-4, names[1])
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
    def __init__(self, settings, model):
        super().__init__()
        self.settings, self.model = settings, model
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
        self.tune = button("开启实时调参")
        self.tune.setToolTip("导星稳定后，按星点信噪比和两轴校正脉冲试调。结束时恢复本次改动。")
        self.tune.clicked.connect(self.toggle_tuning)
        management.addWidget(self.tune)
        layout.addLayout(management)
        self.tune_exposure = QCheckBox("同时试调导星相机的固定曝光")
        self.tune_exposure.setToolTip("仅在 PHD2 已选固定曝光时启用。使用 PHD2 自动曝光时请保持关闭。")
        layout.addWidget(self.tune_exposure)
        self.summary = label("", 12, ACCENT)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.equipment = label("", 11, MUTED)
        self.equipment.setWordWrap(True)
        layout.addWidget(self.equipment)
        readout = row(spacing=8)
        self.camera_info = label("", 12)
        self.camera_info.setWordWrap(True)
        self.camera_info.setAccessibleName("导星相机读出")
        self.camera_info.setToolTip("实测周期取最近连续有效导星帧的间隔中值，包含曝光与下载时间。")
        readout.addWidget(self.camera_info, 1)
        camera_help = button("BIN 与读出设置说明")
        camera_help.clicked.connect(lambda: QMessageBox.information(self, "PHD2 导星相机", CAMERA_HELP))
        readout.addWidget(camera_help)
        layout.addLayout(readout)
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
        model.guide_tuner.session.progress.connect(self.log.appendPlainText)
        model.guide_tuner.session.finished.connect(self.log.appendPlainText)
        model.guide_tuner.session.busy_changed.connect(self.update_actions)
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
        self.loop.setEnabled(idle and self.monitor.devices_connected)
        self.dither.setEnabled(idle and self.monitor.devices_connected and self.monitor.state == "Guiding")
        active = self.model.guide_tuner.session.operation is not None
        self.tune.setText("结束实时调参" if active else "开启实时调参")
        self.tune.setEnabled(active or (idle and self.monitor.devices_connected and self.monitor.state == "Guiding"))
        self.tune_exposure.setEnabled(idle and not active)

    def toggle_tuning(self):
        tuner = self.model.guide_tuner
        if tuner.session.operation is not None:
            tuner.release()
        elif self.model.session.operation is None:
            tuner.start(rig_settings(self.settings), fixed_exposure=self.tune_exposure.isChecked())

    def update_status(self):
        monitor = self.monitor
        config = launch_options(self.settings)
        if not monitor.transport:
            self.summary.setText(f"PHD2 · {config['host']}:{config['port']} · 等待事件服务器")
            self.metrics.clear()
            self.equipment.clear()
            self.camera_info.clear()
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
            self.camera_info.setText(monitor.camera.description(monitor.exposure) if monitor.camera_connected()
                                     else "等待导星相机连接")
            if monitor.saturated:
                self.metrics.setText("导星星点饱和 · 此帧不参与统计和自动调参。请缩短曝光、降低增益或改选较暗星点")
            elif monitor.samples:
                factor = monitor.pixel_scale or 1
                ra = hypot(*(v[0] for v in monitor.samples)) / sqrt(len(monitor.samples)) * factor
                dec = hypot(*(v[1] for v in monitor.samples)) / sqrt(len(monitor.samples)) * factor
                unit = "″" if monitor.pixel_scale else " px"
                first, second = ("相机 X", "相机 Y") if active_ao_name(monitor.equipment) else ("RA", "Dec")
                self.metrics.setText(f"最近 {len(monitor.samples)} 帧 RMS · {first} {ra:.2f}{unit} · "
                                     f"{second} {dec:.2f}{unit} · 总计 {hypot(ra,dec):.2f}{unit} · "
                                     f"SNR {monitor.samples[-1][2]:.1f}")
            else:
                self.metrics.setText("等待导星星点与误差数据")
        self.update_actions()
