from PyQt6.QtCore import QSignalBlocker, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QButtonGroup, QCheckBox, QFrame, QLineEdit, QListWidget, QListWidgetItem, QStackedWidget, QTabWidget, QWidget,
)

from .autofocus import autofocus
from .catalogues import GROUPS, SIZE_OPTIONS, apparent_size
from .connections import ConnectionModel
from .usb_camera import is_usb
from .coordinate_target import CoordinateDialog
from .devices import DeviceWorkspace
from .imaging import ImagingPage
from .observing import rig_settings, run_steps
from .options import OptionsPage
from .session import Session
from .site import horizontal, site_settings
from .survey import SurveyPage
from .sky import REFERENCE_PLANES, STAR_NAMES, SkyAtlas, catalogue, coordinates, object_key
from .ui import ACCENT, MUTED, ComboBox, button, column, icon, label, navigation_button, panel, row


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

        self.session = Session(self, exclusive=True)
        self.connections = ConnectionModel(settings, self.session)
        self.devices = DeviceWorkspace(settings, self.connections)
        self.devices.device_forms["focus"].autofocus.requested.connect(self.run_autofocus)
        self.atlas_page = SkyPage(settings, self.session, self.connections)
        self.imaging = ImagingPage(settings, self.session)
        self.imaging.sequence.guide_tuner = self.connections.guide_tuner
        self.mount = self.devices.device_forms["mount"].mount_panel
        self.imaging.snapshot.new_exposure.connect(lambda: self.mount.set_solution(None))
        self.imaging.snapshot_solved.connect(self.mount.set_solution)
        self.options = OptionsPage(settings, self.session, self.imaging.snapshot.values,
                                   self.atlas_page.apply_settings, self.connections.set_server,
                                   self.imaging.snapshot.preview_preferences, self.connections)
        self.connections.saved.connect(self.imaging.snapshot.reload_filters)
        self.connections.changed.connect(self.update_capture_controls)
        self.connections.changed.connect(self.imaging.snapshot.refresh_sync)
        self.devices.settings_requested.connect(self.open_server_settings)
        self.devices.overview.drivers_requested.connect(self.open_driver_settings)
        self.devices.command.connect(self.run_device_command)
        self.devices.defaults_requested.connect(self.open_defaults)
        self.devices.preview_requested.connect(self.open_snapshot)
        self.options.presets.saved.connect(self.device_saved)
        self.atlas_page.target_chosen.connect(self.use_target)
        self.atlas_page.add_plan.clicked.connect(self.collect_target)
        self.atlas_page.view_plan.clicked.connect(self.open_plan)
        self.atlas_page.manage_catalogues.clicked.connect(self.options.open_catalogues)
        self.imaging.sequence.draft_changed.connect(self.atlas_page.plan_count)
        self.atlas_page.goto_started.connect(self.invalidate_pointing)
        self.imaging.sequence.mount_motion_requested.connect(self.invalidate_pointing)
        self.imaging.sequence.site_requested.connect(self.open_site_settings)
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

    def open_site_settings(self, message):
        self.options.tabs.setCurrentIndex(2)
        self.navigation.button(3).setChecked(True)
        self.options.site.status.setText(message)

    def open_driver_settings(self):
        self.options.tabs.setCurrentWidget(self.options.tabs.widget(5))
        self.navigation.button(3).setChecked(True)

    def open_defaults(self, device):
        self.options.presets.select_device(device)
        self.options.tabs.setCurrentWidget(self.options.presets)
        self.navigation.button(3).setChecked(True)

    def open_snapshot(self):
        self.imaging.tabs.setCurrentIndex(0)
        self.navigation.button(2).setChecked(True)

    def run_autofocus(self, options):
        panel = self.devices.device_forms["focus"].autofocus
        rig = rig_settings(self.settings)
        self.session.start(lambda cancel, progress, _image: autofocus(
            rig, options, cancel, progress, panel.measured.emit, panel.backlash.emit))

    def run_device_command(self, kind, value):
        if self.session.operation is not None:
            return
        fields = {"cool": "temperature", "frame": "angle", "focus": "position", "filter": "slot", "mount_jog": "direction"}
        step = {"kind": kind}
        if kind in fields:
            step[fields[kind]] = value
        rig = rig_settings(self.settings)
        refresh = None if kind in ("guide", "stop_capture", "dither", "guide_loop") else self.refresh_device_status
        def task(cancel, progress, image):
            return run_steps([step], rig, {}, False, cancel, progress, image)
        if kind in ("guide", "stop_capture", "guide_loop", "park", "unpark", "mount_jog"):
            task = self.connections.guide_tuner.handoff(task, allow_restore_failure=kind == "stop_capture")
        if self.session.start(task, refresh):
            if kind in ("mount_jog", "park", "unpark"):
                self.invalidate_pointing()

    def invalidate_pointing(self):
        self.mount.set_solution(None)
        self.imaging.snapshot.set_solved_frame(None)

    def update_capture_controls(self):
        camera = self.connections.selections["camera"]
        if self.imaging.snapshot.use_camera(camera):
            self.imaging.video.gain.setValue(-1)
        exposure, gain, streaming = self.connections.camera_limits.get(camera, (None, None, None))
        device = self.connections.equipment.get(camera)
        times = device.exposure_times if device and device.connected else ()
        snapshot = self.imaging.snapshot
        if (exposure, gain) != snapshot.capture_limits or times != snapshot.controls["exposure"].times:
            snapshot.set_camera_limits(exposure, gain, times)
        self.imaging.video.set_camera_limits(streaming, gain)
        tabs = self.imaging.tabs
        video_tab = tabs.indexOf(self.imaging.video_tab)
        direct = is_usb(camera)
        if direct and tabs.currentIndex() == video_tab:
            tabs.setCurrentIndex(0)
        tabs.setTabEnabled(video_tab, not direct)
        tabs.setTabToolTip(video_tab, "Windows USB 直连暂不支持视频" if direct else "")
        wheel = self.connections.equipment.get(self.connections.selections["filter"])
        slots = wheel.filter_slots if wheel and wheel.connected and self.connections.in_use("filter") else ()
        if slots != self.imaging.snapshot.driver_slots:
            self.imaging.snapshot.driver_slots = slots
            self.imaging.snapshot.reload_filters()

    def refresh_device_status(self, _message):
        QTimer.singleShot(120, self.scan_if_visible)

    def device_saved(self, device):
        self.devices.refresh_defaults(device)
        if device == "mount":
            self.atlas_page.load_center_default()
        if device == "filter":
            self.imaging.snapshot.reload_filters()
            self.options.files.refresh()
        if device == "guide":
            self.connections.guide_tuner.release()
            self.connections.guide = None
            self.connections.guide_monitor.reset()
            self.connections.changed.emit()

    def use_target(self, target):
        self.imaging.use_target(target)
        self.imaging.tabs.setCurrentIndex(0)
        self.navigation.button(2).setChecked(True)

    def collect_target(self):
        page = self.atlas_page
        if not page.selected_target:
            return
        try:
            added = self.imaging.sequence.add_target(page.selected_target)
        except ValueError as error:
            page.goto_status.setText(str(error))
            return
        page.goto_status.setText("已加入观测列表，可以继续选目标" if added else "该位置已在观测列表中")

    def open_plan(self):
        self.navigation.button(2).setChecked(True)
        self.imaging.open_plan()


class SkyPage(QWidget):
    target_chosen = pyqtSignal(object)
    goto_started = pyqtSignal()

    def __init__(self, settings, session, connections):
        super().__init__()
        self.settings, self.session, self.connections = settings, session, connections
        self.atlas = SkyAtlas()
        self.selected_target = None
        self.coordinate_mode = False
        self.coordinate_dialog = None
        self.goto_running = False

        layout = column(self, (18, 16, 18, 16), 12)
        heading = row(spacing=8)
        heading.addWidget(label("星图", 25, weight=QFont.Weight.Bold))
        heading.addStretch()
        self.credit = label("", 11, MUTED)
        heading.addWidget(self.credit)
        self.manage_catalogues = button("扩展星表…")
        heading.addWidget(self.manage_catalogues)
        self.view_plan = button("观测列表…")
        heading.addWidget(self.view_plan)
        layout.addLayout(heading)

        workspace = row(spacing=10)
        search = panel()
        search.setFixedWidth(233)
        search_layout = column(search, (11, 11, 11, 11), 8)
        search_layout.addWidget(label("目标搜索", 15, weight=QFont.Weight.DemiBold))
        self.query = QLineEdit()
        self.query.setAccessibleName("搜索星图")
        self.query.setPlaceholderText("M / NGC / IC / Sh2 / Gaia")
        self.query.setClearButtonEnabled(True)
        self.query.returnPressed.connect(self.find_target)
        self.query.textEdited.connect(self.query_edited)
        search_layout.addWidget(self.query)
        filters = row(spacing=5)
        self.group = ComboBox()
        self.group.setAccessibleName("深空天体类型")
        self.group.addItem("全部类型", "")
        for group in GROUPS:
            self.group.addItem(group, group)
        self.size_limit = ComboBox()
        self.size_limit.setAccessibleName("最小角尺寸")
        self.size_limit.setToolTip("按星表记录的角尺寸筛选。尺寸缺失时只在「不限大小」中列出，1° = 60′")
        for name, size in SIZE_OPTIONS:
            self.size_limit.addItem(name, size)
        for combo in (self.group, self.size_limit):
            combo.currentIndexChanged.connect(self.find_target)
            filters.addWidget(combo, 1)
        search_layout.addLayout(filters)
        submit = button("搜索", "search", "primary")
        submit.clicked.connect(self.find_target)
        search_layout.addWidget(submit)
        self.by_coordinate = button("按坐标 GoTo…")
        self.by_coordinate.clicked.connect(self.choose_coordinates)
        search_layout.addWidget(self.by_coordinate)
        self.hint = label("", 11, MUTED)
        self.hint.setWordWrap(True)
        search_layout.addWidget(self.hint)
        self.results = QListWidget()
        self.results.setObjectName("atlasResults")
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.results.setAccessibleName("星图搜索结果")
        self.results.currentItemChanged.connect(self.show_target)
        search_layout.addWidget(self.results, 1)
        self.use_target = button("用于拍摄")
        self.use_target.clicked.connect(self.send_target)
        add = row(spacing=6)
        add.addWidget(self.use_target)
        self.add_plan = button("加入观测列表")
        add.addWidget(self.add_plan)
        search_layout.addLayout(add)
        self.center_after_goto = QCheckBox("GoTo 后自动居中")
        self.center_after_goto.setChecked(settings.value("devices/mount/goto_center", False, type=bool))
        self.center_after_goto.setToolTip("用主相机拍摄并解算星点，复拍确认目标位于画面中心。")
        search_layout.addWidget(self.center_after_goto)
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
        self.center_after_goto.toggled.connect(self.update_actions)
        self.apply_settings()
        self.reset()
        site_refresh = QTimer(self)
        site_refresh.setInterval(30000)
        site_refresh.timeout.connect(self.update_horizontal)
        site_refresh.start()

    def apply_settings(self):
        if self.atlas.library is not catalogue():
            self.atlas.reload_catalogue()
            self.find_target()
        self.credit.setText("Stellarium · OpenNGC" + (" · Gaia DR3" if self.atlas.library.gaia else ""))
        self.atlas.reference_planes = tuple(key for key, _, _ in REFERENCE_PLANES
                                            if self.settings.value("atlas/" + key, False, type=bool))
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

    def query_edited(self, text):
        # A stale GoTo must not stay enabled while entering a different name.
        if not text.strip():
            self.find_target()
            return
        self.populate_results([])
        self.hint.setText("按回车或点击搜索")

    def find_target(self):
        name = self.query.text().strip()
        library = self.atlas.library
        group, size = self.group.currentData(), self.size_limit.currentData()
        matches = library.browse(group, size) if group or size else None
        self.atlas.filter_deep(matches)
        if not name and matches is None:
            self.show_default_targets()
            return
        unique = library.search(name) if name else matches
        exact = library.exact(name) if name else None
        has_match = bool(unique)
        if name and matches is not None:
            unique = [target for target in unique if target in self.atlas.filtered]
        # A size or category filter can match thousands of objects. Allow
        # browsing the entire list without sending the mount to its first row.
        self.populate_results(unique if matches is not None else unique[:100])
        self.hint.setText(f"{len(unique)} 个结果" + (" · 按角尺寸排序" if not name else
                           " · 显示前 100 个" if matches is None and len(unique) > 100 else ""))
        if name and (not has_match or object_key(name) in library.ambiguous):
            self.hint.setText(library.missing(name))
        elif not unique or exact and exact not in unique:
            self.hint.setText("未匹配筛选条件。可放宽限制，或下载星云与星团、IC 星表。")
        elif exact and exact == unique[0]:
            self.results.setCurrentRow(0)

    def load_center_default(self):
        key = "coordinate_center" if self.coordinate_mode else "goto_center"
        self.center_after_goto.setChecked(self.settings.value(f"devices/mount/{key}", self.coordinate_mode, type=bool))

    def choose_coordinates(self):
        if self.coordinate_dialog is None:
            self.coordinate_dialog = CoordinateDialog(self)
        dialog = self.coordinate_dialog
        dialog.preview()
        if dialog.exec() and dialog.target:
            self.query.clear()
            self.populate_results([dialog.target], coordinate=True)
            self.results.setCurrentRow(0)
            self.hint.setText(f"ICRS · {dialog.target[1]:.6f}°, {dialog.target[2]:+.6f}°")

    def populate_results(self, targets, *, coordinate=False):
        if self.coordinate_mode != coordinate:
            self.coordinate_mode = coordinate
            self.load_center_default()
        with QSignalBlocker(self.results):
            self.results.clear()
            for target in targets:
                name, ra, dec = target
                size = apparent_size(self.atlas.library.properties.get(target, ("", 0))[1])
                item = QListWidgetItem(f"{size}   {name}" if size else name)
                item.setData(Qt.ItemDataRole.UserRole, target)
                info = self.atlas.library.description(target)
                item.setToolTip("\n".join(filter(None, (name, info, coordinates(ra, dec)))))
                self.results.addItem(item)
        self.atlas.highlight(None)
        self.selected_target = None
        if not self.goto_running:
            self.goto_status.clear()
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

    def plan_count(self, count):
        self.view_plan.setText(f"观测列表（{count}）…" if count else "观测列表…")

    def select_from_map(self, target):
        self.query.clear()
        self.populate_results([target])
        with QSignalBlocker(self.results):
            self.results.setCurrentRow(0)
        self.hint.setText(self.atlas.library.description(target) or "星图选中目标")
        self.selected_target = target
        self.atlas.highlight(target)
        self.update_actions()
        self.update_horizontal()

    def update_actions(self):
        busy = self.session.operation is not None
        mount = self.connections.in_use("mount") and self.connections.current("mount")[0]
        camera = self.connections.in_use("camera") and self.connections.current("camera")[0]
        self.use_target.setEnabled(self.selected_target is not None)
        self.add_plan.setEnabled(self.selected_target is not None and not busy)
        self.view_plan.setDisabled(busy)
        self.center_after_goto.setEnabled(not busy)
        center = self.center_after_goto.isChecked()
        self.goto.setText("GoTo 并居中" if center else "GoTo 赤道仪")
        self.goto.setEnabled(self.selected_target is not None and bool(mount) and (not center or bool(camera)) and not busy)
        tip = "连接主相机后可自动居中" if center and not camera else "朝选中目标转向"
        self.goto.setToolTip(tip if mount else "在「设备 → 连接」选择并连接赤道仪")
        self.stop.setEnabled(busy and self.goto_running)
        self.survey.select_target(self.selected_target)
        if not busy:
            self.goto_running = False

    def update_horizontal(self):
        if not self.selected_target or not self.settings.value("site/enabled", False, type=bool):
            self.horizontal.clear()
            self.horizontal.hide()
            return
        try:
            site = site_settings(self.settings)
        except ValueError as error:
            self.horizontal.setText(str(error))
            self.horizontal.show()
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
        if not self.selected_target or self.session.operation is not None:
            return
        name, ra, dec = self.selected_target
        rig = rig_settings(self.settings)
        self.goto_running = True
        step = {"kind": "goto", "target": name, "ra": ra, "dec": dec, "center": self.center_after_goto.isChecked()}
        def task(cancel, progress, image):
            return run_steps([step], rig, {}, False, cancel, progress, image)
        if self.session.start(self.connections.guide_tuner.handoff(task)):
            self.goto_started.emit()
        else:
            self.goto_running = False

    def show_default_targets(self):
        common = ("m 42", "m 31", "m 45", "ngc 7000", "ngc 2237", "b 33", *STAR_NAMES.values())
        self.populate_results(target for name in common if (target := self.atlas.library.exact(name)))
        self.hint.setText("常用目标")

    def reset(self):
        self.atlas.reset()
        with QSignalBlocker(self.size_limit), QSignalBlocker(self.group):
            self.size_limit.setCurrentIndex(0)
            self.group.setCurrentIndex(0)
        self.query.clear()
        self.find_target()
