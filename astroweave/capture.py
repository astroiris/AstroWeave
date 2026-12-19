import re

from PyQt6.QtCore import QSignalBlocker, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QButtonGroup, QFrame, QLineEdit, QListWidget, QListWidgetItem, QStackedWidget, QTabWidget, QWidget,
)

from .connections import ConnectionModel
from .devices import DeviceWorkspace
from .imaging import ImagingPage
from .observing import rig_settings, run_steps
from .options import OptionsPage
from .session import Session
from .site import horizontal, site_settings
from .survey import SurveyPage
from .sky import STAR_NAMES, SkyAtlas, coordinates
from .ui import ACCENT, MUTED, button, column, icon, label, navigation_button, panel, row


class CapturePage(QWidget):
    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        layout = row(self)
        rail = QFrame()
        rail.setObjectName("workspaceRail")
        rail.setFixedWidth(78)
        nav = column(rail, (6, 12, 6, 8), 5)
        mark = label("")
        mark.setPixmap(icon("brand").pixmap(32, 32))
        mark.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        mark.setToolTip("AstroWeave")
        nav.addWidget(mark)
        nav.addSpacing(9)
        self.navigation = QButtonGroup(self)
        self.pages = QStackedWidget()
        self.pages.setAccessibleName("天文设备控制工作区")

        self.session = Session(self)
        self.connections = ConnectionModel(settings, self.session)
        self.devices = DeviceWorkspace(settings, self.connections)
        self.atlas_page = SkyPage(settings, self.session, self.connections)
        self.imaging = ImagingPage(settings, self.session)
        self.mount = self.devices.device_forms["mount"].mount_panel
        self.imaging.snapshot.new_exposure.connect(lambda: self.mount.set_solution(None))
        self.imaging.snapshot_solved.connect(self.mount.set_solution)
        self.options = OptionsPage(settings, self.session, self.imaging.snapshot.values,
                                   self.atlas_page.apply_settings, self.connections.set_server,
                                   self.imaging.snapshot.preview_preferences, self.connections)
        self.connections.saved.connect(self.imaging.snapshot.reload_filters)
        self.connections.changed.connect(self.update_camera_limits)
        self.devices.settings_requested.connect(self.open_server_settings)
        self.devices.overview.drivers_requested.connect(self.open_driver_settings)
        self.devices.command.connect(self.run_device_command)
        self.devices.preset_saved.connect(self.device_saved)
        self.atlas_page.target_chosen.connect(self.use_target)
        self.atlas_page.goto_started.connect(lambda: self.mount.set_solution(None))
        for index, (title, glyph, page) in enumerate((
            ("设备", "equipment", self.devices),
            ("星图", "atlas", self.atlas_page),
            ("拍摄", "imaging", self.imaging),
            ("设置", "settings", self.options),
        )):
            action = navigation_button(title, glyph, "workspaceNav")
            self.navigation.addButton(action, index)
            self.pages.addWidget(page)
            nav.addWidget(action)
        self.navigation.idToggled.connect(self.select_page)
        self.navigation.button(0).setChecked(True)
        nav.addStretch()
        layout.addWidget(rail)
        layout.addWidget(self.pages, 1)

    def select_page(self, index, checked):
        if checked:
            self.pages.setCurrentIndex(index)
            if index == 0 and self.settings.value("connection/startup_scan", True, type=bool):
                QTimer.singleShot(150, self.scan_if_visible)

    def scan_if_visible(self):
        if self.pages.currentIndex() == 0 and self.session.operation is None and self.isVisible():
            self.connections.scan()

    def open_server_settings(self):
        self.options.tabs.setCurrentIndex(0)
        self.navigation.button(3).setChecked(True)

    def open_driver_settings(self):
        self.options.tabs.setCurrentWidget(self.options.tabs.widget(5))
        self.navigation.button(3).setChecked(True)

    def run_device_command(self, kind, value):
        fields = {"cool": "temperature", "frame": "angle", "focus": "position", "filter": "slot", "mount_jog": "direction"}
        step = {"kind": kind}
        if kind in fields:
            step[fields[kind]] = value
        rig = rig_settings(self.settings)
        refresh = None if kind in ("guide", "stop_capture", "dither", "guide_loop") else self.refresh_device_status
        if self.session.start(lambda cancel, progress, image: run_steps(
                [step], rig, {}, False, cancel, progress, image), refresh):
            if kind in ("mount_jog", "park", "unpark"):
                self.mount.set_solution(None)

    def update_camera_limits(self):
        camera = self.connections.selections["camera"]
        limits = self.connections.camera_limits.get(camera, (None, None))
        if limits != self.imaging.snapshot.capture_limits:
            self.imaging.snapshot.set_camera_limits(*limits)

    def refresh_device_status(self, _message):
        QTimer.singleShot(120, self.scan_if_visible)

    def device_saved(self, device):
        if device == "filter":
            self.imaging.snapshot.reload_filters()
            self.options.files.refresh()
        if device == "guide":
            self.connections.guide = None
            self.connections.guide_monitor.reset()
            self.connections.changed.emit()

    def use_target(self, target):
        self.imaging.use_target(target)
        self.navigation.button(2).setChecked(True)


class SkyPage(QWidget):
    target_chosen = pyqtSignal(object)
    goto_started = pyqtSignal()

    def __init__(self, settings, session, connections):
        super().__init__()
        self.settings, self.session, self.connections = settings, session, connections
        self.atlas = SkyAtlas()
        self.selected_target = None
        self.goto_running = False
        self.targets = {alias.casefold(): target for alias, target in self.atlas.targets.items()}

        layout = column(self, (18, 16, 18, 16), 12)
        heading = row(spacing=8)
        heading.addWidget(label("星图", 25, weight=QFont.Weight.Bold))
        heading.addStretch()
        catalogue = label("Stellarium · OpenNGC", 11, MUTED)
        heading.addWidget(catalogue)
        layout.addLayout(heading)

        workspace = row(spacing=10)
        search = panel()
        search.setFixedWidth(233)
        search_layout = column(search, (11, 11, 11, 11), 8)
        search_layout.addWidget(label("目标搜索", 15, weight=QFont.Weight.DemiBold))
        self.query = QLineEdit()
        self.query.setAccessibleName("搜索星图")
        self.query.setPlaceholderText("目标名称、M / NGC / HIP 编号")
        self.query.setClearButtonEnabled(True)
        self.query.returnPressed.connect(self.find_target)
        search_layout.addWidget(self.query)
        submit = button("搜索", "search", "primary")
        submit.clicked.connect(self.find_target)
        search_layout.addWidget(submit)
        self.hint = label("", 11, MUTED)
        search_layout.addWidget(self.hint)
        self.results = QListWidget()
        self.results.setObjectName("atlasResults")
        self.results.setAccessibleName("星图搜索结果")
        self.results.currentItemChanged.connect(self.show_target)
        search_layout.addWidget(self.results, 1)
        self.use_target = button("用于拍摄")
        self.use_target.clicked.connect(self.send_target)
        search_layout.addWidget(self.use_target)
        actions = row(spacing=6)
        self.goto = button("GoTo 赤道仪", kind="primary")
        self.goto.clicked.connect(self.goto_target)
        actions.addWidget(self.goto, 1)
        self.stop = button("停止")
        self.stop.clicked.connect(session.stop)
        actions.addWidget(self.stop)
        search_layout.addLayout(actions)
        self.goto_status = label("", 11, ACCENT)
        self.goto_status.setWordWrap(True)
        search_layout.addWidget(self.goto_status)
        self.horizontal = label("", 11, MUTED)
        self.horizontal.setWordWrap(True)
        search_layout.addWidget(self.horizontal)
        workspace.addWidget(search)

        chart = panel()
        chart_layout = column(chart, (1, 1, 1, 1))
        chart_bar = row(margins=(10, 5, 8, 5), spacing=5)
        self.position = label("", 12)
        self.field = label("", 11, MUTED)
        chart_bar.addWidget(self.position)
        chart_bar.addWidget(self.field)
        chart_bar.addStretch()
        self.atlas_tools = [self.position, self.field]
        for text, name, action in (
            ("−", "缩小星图", lambda: self.atlas.zoom(1.2)),
            ("+", "放大星图", lambda: self.atlas.zoom(1 / 1.2)),
            ("复位", "重置星图与搜索", self.reset),
        ):
            control = button(text, kind="chartTool")
            control.setAccessibleName(name)
            control.setToolTip(name)
            control.clicked.connect(action)
            chart_bar.addWidget(control)
            self.atlas_tools.append(control)
        chart_layout.addLayout(chart_bar)
        self.survey = SurveyPage()
        self.survey.target_picked.connect(self.select_from_map)
        self.chart_tabs = QTabWidget()
        self.chart_tabs.addTab(self.atlas, "星表")
        self.chart_tabs.addTab(self.survey, "真实巡天")
        self.chart_tabs.currentChanged.connect(self.update_chart_tools)
        chart_layout.addWidget(self.chart_tabs, 1)
        workspace.addWidget(chart, 1)
        layout.addLayout(workspace, 1)

        self.atlas.view_changed.connect(self.update_view)
        self.atlas.target_picked.connect(self.select_from_map)
        connections.changed.connect(self.update_actions)
        session.progress.connect(self.report_goto)
        session.finished.connect(self.report_goto)
        self.apply_settings()
        self.reset()
        site_refresh = QTimer(self)
        site_refresh.setInterval(30000)
        site_refresh.timeout.connect(self.update_horizontal)
        site_refresh.start()

    def apply_settings(self):
        self.atlas.show_grid = self.settings.value("atlas/grid", True, type=bool)
        self.atlas.show_lines = self.settings.value("atlas/lines", True, type=bool)
        self.atlas.show_deep_objects = self.settings.value("atlas/deep_objects", True, type=bool)
        self.atlas.show_deep_labels = self.settings.value("atlas/deep_labels", True, type=bool)
        self.atlas.update()
        self.update_horizontal()

    def update_view(self, position, field):
        self.position.setText(position)
        self.field.setText(field)

    def update_chart_tools(self, index):
        for control in self.atlas_tools:
            control.setVisible(index == 0)

    def find_target(self):
        name = " ".join(self.query.text().strip().casefold().split())
        catalogue = re.fullmatch(r"(ngc|ic|m)\s*(\d+)([a-z]?)", name)
        if catalogue:
            prefix, number, component = catalogue.groups()
            name = f"{prefix} {int(number)}{component}"
        elif name.startswith("hip"):
            name = f"hip {name[3:].strip()}"
        elif name.isdecimal():
            name = f"hip {name}"
        if not name:
            self.show_default_targets()
            return

        aliases = ((alias, target) for alias, target in self.targets.items() if name in alias)
        matches = sorted(aliases, key=lambda pair: (pair[0] != name, not pair[0].startswith(name), len(pair[0]), pair[0]))
        unique = list(dict.fromkeys(target for _, target in matches))
        self.populate_results(unique[:100])
        self.hint.setText("前 100 个结果" if len(unique) > 100 else f"{len(unique)} 个结果")
        if unique:
            self.results.setCurrentRow(0)

    def populate_results(self, targets):
        with QSignalBlocker(self.results):
            self.results.clear()
            for target in targets:
                name, ra, dec = target
                item = QListWidgetItem(name)
                item.setData(Qt.ItemDataRole.UserRole, target)
                item.setToolTip(coordinates(ra, dec))
                self.results.addItem(item)
        self.atlas.highlight(None)
        self.selected_target = None
        self.update_actions()
        self.update_horizontal()

    def show_target(self, item, _previous):
        self.selected_target = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if self.selected_target:
            self.atlas.center_on(self.selected_target)
        else:
            self.atlas.highlight(None)
        self.update_actions()
        self.update_horizontal()

    def send_target(self):
        if self.selected_target:
            self.target_chosen.emit(self.selected_target)

    def select_from_map(self, target):
        self.populate_results([target])
        with QSignalBlocker(self.results):
            self.results.setCurrentRow(0)
        self.hint.setText("星图选中目标")
        self.selected_target = target
        self.atlas.highlight(target)
        self.update_actions()
        self.update_horizontal()

    def update_actions(self):
        busy = self.session.operation is not None
        mount = self.connections.in_use("mount") and self.connections.current("mount")[0]
        self.use_target.setEnabled(self.selected_target is not None)
        self.goto.setEnabled(self.selected_target is not None and bool(mount) and not busy)
        self.goto.setToolTip("朝选中目标转向" if mount else "在「设备 → 连接」选择并连接赤道仪")
        self.stop.setEnabled(busy and self.goto_running)
        self.survey.select_target(self.selected_target)
        if not busy:
            self.goto_running = False

    def update_horizontal(self):
        site = site_settings(self.settings)
        if not self.selected_target or not site["enabled"]:
            self.horizontal.clear()
            self.horizontal.hide()
            return
        try:
            altitude, azimuth = horizontal(self.selected_target, site)
        except ValueError:
            self.horizontal.setText("无法计算地平坐标")
        else:
            name = site["name"] or "观测地点"
            self.horizontal.setText(f"{name} · 高度 {altitude:+.1f}° · 方位 {azimuth:.1f}°")
        self.horizontal.show()

    def report_goto(self, message):
        if self.goto_running:
            self.goto_status.setText(message)

    def goto_target(self):
        if not self.selected_target:
            return
        name, ra, dec = self.selected_target
        rig = rig_settings(self.settings)
        self.goto_running = True
        step = {"kind": "goto", "target": name, "ra": ra, "dec": dec}
        if self.session.start(lambda cancel, progress, image: run_steps(
                [step], rig, {}, False, cancel, progress, image)):
            self.goto_started.emit()
        else:
            self.goto_running = False

    def show_default_targets(self):
        common = ("m 42", "m 31", "m 45", "ngc 7000", "ngc 2237", "b 33", *STAR_NAMES.values())
        self.populate_results(self.targets[name] for name in common if name in self.targets)
        self.hint.setText("常用目标")

    def reset(self):
        self.atlas.reset()
        self.query.clear()
        self.show_default_targets()
