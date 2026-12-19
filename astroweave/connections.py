"""Device selection and connections shared across the equipment workspace."""

from dataclasses import dataclass, field
from os import getpid
from shutil import which
from socket import create_connection

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, QSettings, QSignalBlocker, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QWidget

from .indi import Cancelled, EquipmentError, IndiClient
from .phd2 import ensure_server, guide_snapshot, launch_options, request
from .guiding import GuideMonitor
from .manual_guiding import ManualGuideTuner
from .components import INDI_ROOT, SIMULATORS, enabled_drivers, program
from .ui import ACCENT, MUTED, ComboBox, button, column, label, panel, row

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def server_address(settings):
    return (settings.value("connection/host", "localhost", type=str).strip() or "localhost",
            settings.value("connection/port", 7624, type=int))


def guide_address(settings):
    return (settings.value("devices/guide/host", "localhost", type=str).strip() or "localhost",
            settings.value("devices/guide/port", 4400, type=int))


@dataclass
class ConnectionResult:
    equipment: dict
    guide: tuple | None
    accepted: dict
    messages: list
    camera_limits: dict = field(default_factory=dict)


class ConnectionModel(QObject):
    changed = pyqtSignal()
    status = pyqtSignal(str)
    saved = pyqtSignal()

    def __init__(self, settings, session):
        super().__init__(session)
        self.settings, self.session = settings, session
        self.selections = {key: settings.value(f"connection/{key}", "", type=str)
                           for key in ("mount", "camera", "focus", "filter", "frame", "flat")}
        self.selections["guide"] = "PHD2"
        self.equipment = {}
        self.camera_limits = {}
        self.guide = None
        self.guide_monitor = GuideMonitor(settings, self)
        self.guide_tuner = ManualGuideTuner(self)
        self.active = False
        self.simulator = QProcess(self)
        self.simulator.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.simulator.readyReadStandardOutput.connect(self.read_simulator_output)
        self.simulator.started.connect(self.simulator_ready)
        self.simulator.finished.connect(self.simulator_stopped)
        self.simulator.errorOccurred.connect(self.simulator_error)
        self.last_simulator_output = ""
        self.local_mode = "simulator"
        self.pending_connection = None
        session.busy_changed.connect(self.end_operation)
        session.finished.connect(self.report_error)

    def select(self, role, name):
        self.selections[role] = name
        self.settings.setValue(f"connection/{role}", name)
        self.settings.sync()
        self.saved.emit()
        self.changed.emit()

    def in_use(self, role):
        if role == "guide":
            return self.settings.value("connection/guide_enabled", False, type=bool)
        return bool(self.selections[role]) and self.settings.value(
            f"connection/{role}", "", type=str) == self.selections[role]

    def names(self, role):
        if role == "guide":
            return ["PHD2"]
        names = sorted(name for name, device in self.equipment.items()
                       if role in device.roles or not device.classified and not device.roles)
        selected = self.selections[role]
        if selected and selected not in names:
            names.insert(0, selected)
        return names

    def current(self, role):
        if role == "guide":
            return self.guide or (False, ())
        device = self.equipment.get(self.selections[role])
        return (device.connected, device.details) if device else (False, ())

    def scan(self):
        self.operate({}, True)

    def connect_selected(self):
        choices = {role: name for role, name in self.selections.items() if name and role != "guide"}
        # PHD2 may run on a separate machine and is only part of batch connection when selected.
        if self.settings.value("connection/guide_enabled", False, type=bool):
            choices["guide"] = "PHD2"
        if choices:
            self.operate(choices, True)
        else:
            self.scan()

    def change_connection(self, role, connect):
        name = self.selections[role]
        if name:
            self.operate({role: name}, connect)
        elif connect:
            self.operate({role: ""}, True)

    def operate(self, choices, connect):
        if self.session.operation is not None:
            return
        host, port = server_address(self.settings)
        guide_host, guide_port = guide_address(self.settings)
        guide_profile = self.settings.value("devices/guide/profile", "", type=str).strip()
        scan_indi = not choices or set(choices) != {"guide"}
        drivers = enabled_drivers(self.settings)
        if (scan_indi and connect and host in LOCAL_HOSTS and drivers
                and self.session.operation is None and self.simulator.state() == QProcess.ProcessState.NotRunning):
            try:
                with create_connection((host, port), timeout=.2):
                    pass
            except ConnectionRefusedError:
                self.pending_connection = choices.copy()
                self.start_local([driver.executable for driver in drivers], "equipment")
                return
            except OSError:
                pass
        check_guide = "guide" in choices or (not choices and self.in_use("guide"))
        launch = launch_options(self.settings)

        def task(cancel, progress, _image):
            result = ConnectionResult({}, None, {}, [])
            if scan_indi:
                progress(f"扫描 INDI · {host}:{port}")
                try:
                    with IndiClient(host, port, cancel) as client:
                        result.equipment = client.discover_equipment()
                        if not choices:
                            result.messages.append(f"发现 {len(result.equipment)} 台 INDI 设备")
                        handled = {}
                        for role, name in choices.items():
                            if role == "guide":
                                continue
                            if not name:
                                compatible = [device.name for device in result.equipment.values() if role in device.roles]
                                if len(compatible) != 1:
                                    result.messages.append("请从下拉框选择设备，再点击连接")
                                    continue
                                name = compatible[0]
                            device = result.equipment.get(name)
                            if device is None:
                                result.messages.append(f"{name} · 服务器未列出此设备")
                                continue
                            if device.classified and role not in device.roles:
                                result.messages.append(f"{name} · 驱动类型与选定类别不匹配")
                                continue
                            if name not in handled:
                                try:
                                    if connect:
                                        client.connect_device(name)
                                    else:
                                        client.disconnect_device(name)
                                except Cancelled:
                                    raise
                                except (EquipmentError, OSError) as error:
                                    handled[name] = False
                                    result.messages.append(f"{name} · {error}")
                                else:
                                    handled[name] = True
                                    result.messages.append(f"{name} · {'已连接' if connect else '已断开'}")
                            if handled[name]:
                                result.accepted[role] = name
                        if handled:
                            result.equipment = client.discover_equipment(.4)
                        for name, device in result.equipment.items():
                            if "camera" in device.roles and device.connected:
                                exposure = client.vectors.get((name, "CCD_EXPOSURE"))
                                streaming = client.vectors.get((name, "STREAMING_EXPOSURE"))
                                gain = client.camera_control(name, "GAIN")
                                result.camera_limits[name] = (
                                    exposure.bounds.get("CCD_EXPOSURE_VALUE") if exposure else None,
                                    gain[2] if gain else None,
                                    streaming.bounds.get("STREAMING_EXPOSURE_VALUE") if streaming else None)
                except Cancelled:
                    raise
                except (EquipmentError, OSError) as error:
                    result.messages.append(f"INDI {host}:{port} · {error}。检查服务器是否运行及端口是否正确")
            if check_guide:
                progress(f"检查 PHD2 · {guide_host}:{guide_port}")
                try:
                    def call(method, params=None, seconds=8):
                        return request(guide_host, guide_port, method, params or {}, cancel, seconds)

                    if "guide" in choices and connect:
                        ensure_server(launch, cancel, progress)
                    connected = bool(call("get_connected"))
                    change_guide = "guide" in choices
                    if change_guide and connect and guide_profile:
                        current = call("get_profile")
                        if current["name"] != guide_profile:
                            if connected:
                                raise EquipmentError(f"PHD2 正在使用配置 {current['name']}，请在 PHD2 切换到 {guide_profile}")
                            profiles = call("get_profiles")
                            profile = next((entry for entry in profiles if entry["name"] == guide_profile), None)
                            if profile is None:
                                raise EquipmentError(f"找不到 PHD2 配置 {guide_profile}")
                            call("set_profile", {"id": profile["id"]})
                    if change_guide and (not connect or not connected):
                        call("set_connected", {"connected": connect}, 25)
                        connected = bool(call("get_connected"))
                    state = call("get_app_state")
                    result.guide = (connected, (f"PHD2 · {state}",))
                    if change_guide and connected == connect:
                        result.accepted["guide"] = "PHD2"
                        result.messages.append(f"PHD2 · {'设备已连接' if connect else '设备已断开'}")
                    elif change_guide:
                        result.messages.append("PHD2 未切换连接状态，请检查设备配置")
                except Cancelled:
                    raise
                except (EquipmentError, OSError, ValueError) as error:
                    result.guide = (False, ())
                    result.messages.append(f"PHD2 · {error}。检查 PHD2 配置和服务器开关")
            return result

        if "guide" in choices or ("mount" in choices and not connect):
            task = self.guide_tuner.handoff(task, allow_restore_failure=not connect)
        if self.session.start(task, lambda result: self.apply(result, scan_indi, connect)):
            self.active = True
            self.status.emit("正在读取设备状态…")
            self.changed.emit()

    def apply(self, result, scan_indi, connect):
        if scan_indi:
            self.equipment = result.equipment
            self.camera_limits = result.camera_limits
        if result.guide is not None:
            self.guide = result.guide
            self.guide_monitor.start()
        for role, name in result.accepted.items():
            if role == "guide":
                self.settings.setValue("connection/guide_enabled", connect)
            else:
                self.selections[role] = name
                self.settings.setValue(f"connection/{role}", name)
        for role, selection in self.selections.items():
            if not selection:
                names = [device.name for device in self.equipment.values() if role in device.roles]
                if len(names) == 1:
                    self.selections[role] = names[0]
        if result.accepted:
            self.settings.sync()
            if self.settings.status() != QSettings.Status.NoError:
                result.messages.append("连接结果无法保存到本机")
            self.saved.emit()
        self.status.emit("  |  ".join(result.messages))
        self.changed.emit()

    def reset_endpoint(self):
        self.equipment.clear()
        self.camera_limits.clear()
        self.guide = None
        self.changed.emit()

    def set_server(self):
        self.reset_endpoint()
        self.status.emit("服务器地址已更新，扫描以读取设备")

    def start_phd2(self):
        config = launch_options(self.settings)
        def task(cancel, progress, _image):
            ensure_server(config, cancel, progress, launch=True)
            return guide_snapshot(config, cancel)
        self.start_guide_task(task)

    def inspect_guide(self):
        config = launch_options(self.settings)
        self.start_guide_task(lambda cancel, _progress, _image: guide_snapshot(config, cancel))

    def start_guide_task(self, task):
        if self.session.start(task, self.update_guide):
            self.active = True
            self.status.emit("正在访问 PHD2…")

    def update_guide(self, result):
        monitor = self.guide_monitor
        monitor.profiles = result["profiles"]
        monitor.profile = result["profile"]["name"]
        monitor.set_state(result["state"])
        monitor.devices_connected = result["connected"]
        self.guide = result["connected"], (f"PHD2 · {result['state']}",)
        monitor.start()
        monitor.changed.emit()
        self.changed.emit()
        self.status.emit(f"PHD2 已就绪 · 当前配置 {result['profile']['name']}")

    def report_error(self, message):
        if self.active:
            self.status.emit(message)

    def end_operation(self, busy):
        if not busy:
            self.active = False
        self.changed.emit()

    def start_simulator(self):
        self.start_local(SIMULATORS, "simulator")

    def start_drivers(self):
        drivers = enabled_drivers(self.settings)
        if not drivers:
            self.status.emit("请先勾选需要使用的设备驱动")
            return
        self.start_local([driver.executable for driver in drivers], "equipment")

    def start_local(self, names, mode):
        host, port = server_address(self.settings)
        programs = [program(name) for name in ("indiserver", *names)]
        if host not in LOCAL_HOSTS:
            self.status.emit("本机服务需要 localhost，请在设置中修改 INDI 地址")
        elif not all(programs):
            missing = [name for name, path in zip(("indiserver", *names), programs) if not path]
            self.pending_connection = None
            self.status.emit("尚未安装驱动 " + "、".join(missing) + "，请运行完整安装包")
        elif self.simulator.state() == QProcess.ProcessState.NotRunning:
            self.last_simulator_output = ""
            self.local_mode = mode
            environment = QProcessEnvironment.systemEnvironment()
            previous = environment.value("LD_LIBRARY_PATH")
            environment.insert("LD_LIBRARY_PATH", str(INDI_ROOT / "lib") + (":" + previous if previous else ""))
            self.simulator.setProcessEnvironment(environment)
            self.simulator.start(programs[0], ["-p", str(port), "-u", f"/tmp/astroweave-indi-{getpid()}", *programs[1:]])
            self.changed.emit()
        else:
            self.status.emit("本机服务正在运行，请先在设备连接页停止本机服务")

    def simulator_ready(self):
        self.changed.emit()
        QTimer.singleShot(800, self.scan_simulator)

    def scan_simulator(self):
        if self.simulator.state() == QProcess.ProcessState.Running and self.session.operation is None:
            choices, self.pending_connection = self.pending_connection, None
            self.operate(choices or {}, True)

    def stop_simulator(self, *, wait=False):
        if self.simulator.state() != QProcess.ProcessState.NotRunning:
            self.simulator.terminate()
            if wait:
                if not self.simulator.waitForFinished(800):
                    self.kill_simulator()
                    self.simulator.waitForFinished(800)
            else:
                pid = self.simulator.processId()
                QTimer.singleShot(800, lambda: self.kill_simulator() if self.simulator.processId() == pid else None)

    def kill_simulator(self):
        if self.simulator.state() != QProcess.ProcessState.NotRunning:
            self.simulator.kill()

    def simulator_stopped(self, exit_code, _status):
        self.pending_connection = None
        self.reset_endpoint()
        message = self.last_simulator_output if exit_code and self.last_simulator_output else "本机服务已停止"
        self.status.emit(message)

    def simulator_error(self, _error):
        self.pending_connection = None
        self.status.emit(f"无法运行本机服务 · {self.simulator.errorString()}")
        self.changed.emit()

    def read_simulator_output(self):
        output = bytes(self.simulator.readAllStandardOutput()).decode(errors="replace").strip()
        if output:
            self.last_simulator_output = output.splitlines()[-1]


class ConnectionRow(QWidget):
    def __init__(self, device, model, *, overview=False):
        super().__init__()
        self.role, self.model = device.key, model
        layout = column(self, (0, 0, 0, 0), 5)
        top = row(spacing=7)
        if overview:
            heading = label(device.name)
            heading.setMinimumWidth(56)
            top.addWidget(heading)
        self.combo = ComboBox()
        self.combo.setAccessibleName(f"{device.name}驱动")
        self.combo.currentIndexChanged.connect(self.select)
        top.addWidget(self.combo, 2)
        self.state = label("", 12)
        self.state.setMinimumWidth(57)
        top.addWidget(self.state)
        self.action = button("连接")
        self.action.clicked.connect(self.act)
        top.addWidget(self.action)
        layout.addLayout(top)
        self.details = label("", 11, MUTED)
        self.details.setWordWrap(True)
        layout.addWidget(self.details)
        model.changed.connect(self.refresh)
        self.refresh()

    def select(self):
        self.model.select(self.role, self.combo.currentData() or "")

    def act(self):
        connected, _ = self.model.current(self.role)
        self.model.change_connection(self.role, not connected or not self.model.in_use(self.role))

    def refresh(self):
        names = self.model.names(self.role)
        selected = self.model.selections[self.role]
        with QSignalBlocker(self.combo):
            if [self.combo.itemData(i) for i in range(self.combo.count())] != ["", *names]:
                self.combo.clear()
                self.combo.addItem("选择驱动", "")
                for name in names:
                    title = name
                    if self.role == "camera" and name.startswith("ZWO CCD ASI"):
                        title = name.replace("ZWO CCD ", "ZWO ", 1)
                    elif self.role == "camera" and "26000KPA" in name.upper():
                        title = "ToupTek Astro ATR2600C"
                    self.combo.addItem(title, name)
                    self.combo.setItemData(self.combo.count() - 1, name, Qt.ItemDataRole.ToolTipRole)
            self.combo.setCurrentIndex(max(0, self.combo.findData(selected)))
        connected, details = self.model.current(self.role)
        self.state.setText("已连接" if connected else "未连接")
        self.state.setStyleSheet("color: #9cd7ac" if connected else f"color: {MUTED}")
        self.action.setText(("断开" if self.model.in_use(self.role) else "使用") if connected else "连接")
        idle = self.model.session.operation is None
        self.combo.setEnabled(idle and self.role != "guide")
        self.action.setEnabled(idle)
        self.details.setText("  ·  ".join(details))
        self.details.setVisible(bool(details))


class EquipmentOverview(QWidget):
    settings_requested = pyqtSignal()
    drivers_requested = pyqtSignal()

    def __init__(self, devices, model):
        super().__init__()
        self.model = model
        layout = column(self, (22, 17, 22, 16), 11)
        heading = row(spacing=8)
        heading.addWidget(label("设备连接", 25, weight=QFont.Weight.Bold))
        heading.addStretch()
        configure = button("服务器设置", "settings")
        configure.clicked.connect(self.settings_requested)
        heading.addWidget(configure)
        layout.addLayout(heading)

        controls = row(spacing=7)
        self.types = ComboBox()
        self.types.setAccessibleName("设备种类")
        self.types.addItem("全部设备", "")
        for device in devices:
            self.types.addItem(device.name, device.key)
        controls.addWidget(self.types)
        self.scan = button("自动探测")
        self.scan.clicked.connect(model.scan)
        controls.addWidget(self.scan)
        self.connect_all = button("连接已选设备", kind="primary")
        self.connect_all.clicked.connect(model.connect_selected)
        controls.addWidget(self.connect_all)
        controls.addStretch()
        layout.addLayout(controls)

        self.endpoint = label("", 12, MUTED)
        layout.addWidget(self.endpoint)
        block = panel()
        items = column(block, (13, 12, 13, 12), 10)
        self.rows = {}
        for device in devices:
            current = ConnectionRow(device, model, overview=True)
            self.rows[device.key] = current
            items.addWidget(current)
        layout.addWidget(block)

        self.simulator = button("启动本机模拟器")
        self.simulator.clicked.connect(self.toggle_simulator)
        simulator_actions = row(spacing=7)
        simulator_actions.addWidget(self.simulator)
        drivers = button("选择设备驱动")
        drivers.clicked.connect(self.drivers_requested)
        simulator_actions.addWidget(drivers)
        simulator_actions.addStretch()
        layout.addLayout(simulator_actions)
        self.status = label("", 12, ACCENT)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch()
        self.types.currentIndexChanged.connect(self.filter_rows)
        model.changed.connect(self.refresh)
        model.status.connect(self.status.setText)
        self.refresh()

    def filter_rows(self):
        current = self.types.currentData()
        for role, widget in self.rows.items():
            widget.setVisible(not current or current == role)

    def refresh(self):
        host, port = server_address(self.model.settings)
        count = sum(device.connected for device in self.model.equipment.values())
        self.endpoint.setText(f"INDI {host}:{port}  ·  {len(self.model.equipment)} 台已探测  ·  {count} 台已连接")
        idle = self.model.session.operation is None
        self.scan.setEnabled(idle)
        self.connect_all.setEnabled(idle)
        self.simulator.setEnabled(idle)
        running = self.model.simulator.state() != QProcess.ProcessState.NotRunning
        self.simulator.setText("停止本机服务" if running else "启动本机模拟器")

    def toggle_simulator(self):
        if self.model.simulator.state() != QProcess.ProcessState.NotRunning:
            self.model.stop_simulator()
        else:
            self.model.start_simulator()
