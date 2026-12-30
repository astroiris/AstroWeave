"""Build a single-night observing list without moving any equipment."""

from datetime import datetime
from time import time

from PyQt6.QtCore import QSignalBlocker, QTimer, Qt
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QDialog, QFileDialog,
                             QHeaderView, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
                             QSizePolicy, QSpinBox, QTableWidget, QTableWidgetItem, QWidget)

from .altitude_plot import AltitudePlot
from .catalogues import GROUPS, SIZE_OPTIONS
from .observing import ROLE_NAMES, compile_steps, required_roles, rig_settings
from .parameters import CompactNumber, field_value, form_layout, make_control, watch
from .plan_files import read_document
from .planning import (REFOCUS_MINUTES, build_plan, focus_batches, local_span, local_time,
                       pick_suggestions, recommendation_pool, slot_budget)
from .sequence import EXPOSURE
from .session import Session
from .site import site_settings
from .sky import catalogue
from .targets import MAX_TARGETS, COORDINATES, coordinate_target, merge_targets, parse_targets, resolve_targets
from .ui import ACCENT, MUTED, ComboBox, button, column, label, panel, row, scrollable, theme_color
from .visibility import sky_for


def make_table(headers, widths):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(30)
    table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.setShowGrid(False)
    for index, width in enumerate(widths):
        if width:
            table.setColumnWidth(index, width)
        else:
            table.horizontalHeader().setSectionResizeMode(index, QHeaderView.ResizeMode.Stretch)
    table.horizontalHeader().setMinimumSectionSize(74)
    return table


class PlanNumber(QSpinBox):
    def wheelEvent(self, event):
        event.ignore()


class RecommendationDialog(QDialog):
    def __init__(self, parent, choices):
        super().__init__(parent)
        self.setWindowTitle("可拍推荐")
        self.resize(850, 510)
        self.pool = choices
        self.choices = []
        self.limit = MAX_TARGETS - len(parent.targets)
        layout = column(self, (14, 14, 14, 12), 9)
        heading = row(spacing=8)
        heading.addWidget(label("可拍推荐", 18, weight=QFont.Weight.DemiBold))
        heading.addStretch()
        self.group = ComboBox()
        self.group.setAccessibleName("推荐天体类型")
        self.group.addItem("全部类型", "")
        for group in GROUPS:
            self.group.addItem(group, group)
        self.size_limit = ComboBox()
        self.size_limit.setAccessibleName("推荐目标最小角尺寸")
        for name, size in SIZE_OPTIONS:
            self.size_limit.addItem(name, size)
        for field in (self.group, self.size_limit):
            field.setMinimumWidth(118)
            field.currentIndexChanged.connect(self.refresh)
            heading.addWidget(field)
        layout.addLayout(heading)
        self.hint = label("", 12, MUTED)
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.table = make_table(("目标", "类型 / 角尺寸", "当前高度 / 方位", "首个可用窗口", "最高高度"),
                                (0, 128, 148, 190, 85))
        self.table.setAccessibleName("推荐目标，勾选加入观测列表")
        layout.addWidget(self.table, 1)
        actions = row(spacing=8)
        actions.addStretch()
        self.use = button("勾选要加入的目标", kind="primary")
        self.use.clicked.connect(self.accept)
        actions.addWidget(self.use)
        cancel = button("取消")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        layout.addLayout(actions)
        self.table.itemChanged.connect(self.update_count)
        self.refresh()

    def refresh(self):
        # Keep selections visible when browsing multiple categories.
        selected = self.selected()
        choices = pick_suggestions(self.pool, limit=20, group=self.group.currentData(),
                                   minimum=self.size_limit.currentData())
        self.hint.setText(
            "从常用目标和角尺寸 ≥ 20′ 的天体中，筛选可拍完一组的不同天区。切换条件会保留已勾选项，加入后再编排。"
            if choices else "没有更多符合条件的目标。可放宽筛选，或在星图下载星云与星团、IC 星表。")
        pinned = [choice for choice in self.choices if choice[0].target in selected]
        self.choices = pinned + [choice for choice in choices if choice[0].target not in selected]
        library = catalogue()
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(self.choices))
            for index, (track, a, b, peak) in enumerate(self.choices):
                values = (track.target[0], library.description(track.target) or "—", track.direction,
                          f"{datetime.fromtimestamp(a):%m-%d}  {local_span(a, b)}", f"{peak:.1f}°")
                for col, text in enumerate(values):
                    item = QTableWidgetItem(text)
                    item.setToolTip(text)
                    if not col:
                        checked = track.target in selected
                        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                    self.table.setItem(index, col, item)
            self.table.scrollToTop()
        self.update_count()

    def selected(self):
        return [choice[0].target for i, choice in enumerate(self.choices)
                if self.table.item(i, 0).checkState() == Qt.CheckState.Checked]

    def update_count(self):
        count = len(self.selected())
        self.use.setEnabled(0 < count <= self.limit)
        self.use.setText(f"最多再加 {self.limit} 个" if count > self.limit else
                         f"加入 {count} 个目标" if count else "勾选要加入的目标")


class PlanDialog(QDialog):
    def __init__(self, sequence, site):
        super().__init__(sequence)
        self.setWindowTitle("观测列表 · 自动编排")
        area = self.screen().availableGeometry()
        self.resize(min(1130, area.width() - 28), min(728, area.height() - 44))
        self.setMinimumSize(746, 490)
        self.settings, self.site = sequence.settings, site
        self.sequence = sequence
        self.snapshot = sequence.snapshot.values()
        self.previous = next((step for step in sequence.steps if "planned_seconds" in step), None)
        self.session = Session(self)
        self.steps = []
        self.plan = self.sky = None
        self.targets = list(sequence.draft_targets)
        self.rows = []
        self.entries = {}
        self.closing = False
        self.mode = self.pending = ""
        self.generation = 0
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.timeout.connect(lambda: self.request("sky"))
        self.clock_timer = QTimer(self)
        self.clock_timer.timeout.connect(self.tick)
        self.clock_timer.start(1000)
        self.live = QTimer(self)
        self.live.timeout.connect(self.refresh_live)
        self.live.start(30000)
        self.restore_targets()
        layout = column(self, (14, 12, 14, 12), 9)
        heading = row(spacing=10)
        heading.addWidget(label("观测列表", 21, weight=QFont.Weight.Bold))
        self.location = label(f"{site.get('name') or '观测地点'}   {site['latitude']:.4f}°, "
                              f"{site['longitude']:.4f}°   {site['elevation']:g} m", 12, MUTED)
        self.location.setWordWrap(True)
        heading.addWidget(self.location, 1)
        self.clock = label("", 12, ACCENT)
        heading.addWidget(self.clock)
        layout.addLayout(heading)
        content = row(spacing=11)
        self.controls = panel()
        left = column(self.controls, (11, 9, 11, 10), 7)
        self.input_fields(left)
        self.capture_fields(left)
        self.restore_recipe()
        left.addStretch()
        self.sidebar = scrollable(self.controls)
        self.sidebar.setFixedWidth(288)
        self.sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content.addWidget(self.sidebar)
        right = column(None, spacing=7)
        self.results(right)
        content.addLayout(right, 1)
        layout.addLayout(content, 1)
        self.actions(layout)
        self.watch_fields()
        self.tick()
        self.session.busy_changed.connect(self.busy)
        self.session.finished.connect(self.failed)
        for control in self.findChildren(QPushButton):
            control.setAutoDefault(False)
        self.invalidate(refresh=True)

    def restore_targets(self):
        if self.targets:
            return
        if any(step["kind"] == "timed_target" for step in self.sequence.steps):
            self.targets = [(s["target"], s["ra"], s["dec"]) for s in self.sequence.steps if s["kind"] == "timed_target"]
            return
        if self.sequence.target and self.snapshot["target"] == self.sequence.target[0]:
            self.targets = [tuple(self.sequence.target)]
            return
        names = self.snapshot["target"] or self.settings.value("planner/targets", "", type=str)
        if names.strip():
            try:
                self.targets = resolve_targets(names)
            except ValueError:
                pass

    def restore_recipe(self):
        step = self.previous
        if not step:
            return
        self.count.setValue(step["count"])
        self.altitude.setValue(step["min_altitude"])
        self.twilight.setCurrentIndex(self.twilight.findData(step["sun_limit"]))
        self.refocus.setValue(step["refocus_interval"] // 60)
        self.guide.setChecked(step["guided"])
        self.adaptive.setChecked(step["adaptive"])
        self.park.setChecked(step["unpark"])
        self.center.setChecked(step["center"])
        self.exposure.setValue(step["exposure"])
        if self.gain.isEnabled():
            self.gain.setValue(step["gain"])
        slot = self.filter.findData(step["filter_slot"])
        if slot != -1:
            self.filter.setCurrentIndex(slot)
        if (slot == -1 or abs(self.exposure.value() - step["exposure"]) > 1e-6 or self.gain.value() != step["gain"]
                or any(self.snapshot[k] != step[k] for k in ("binning", "offset"))):
            self.inherited.setText("当前相机或滤镜参数与原计划不同，请先核对试拍设置。")

    def input_fields(self, layout):
        line = row(spacing=7)
        line.addWidget(label("添加目标", 14, weight=QFont.Weight.DemiBold))
        self.system = ComboBox()
        self.system.setAccessibleName("输入方式")
        self.system.addItem("星表编号 / 名称", "name")
        for key, data in COORDINATES.items():
            self.system.addItem(data[0], key)
        line.addWidget(self.system, 1)
        layout.addLayout(line)
        self.names = QPlainTextEdit()
        self.names.setAccessibleName("目标编号或名称")
        self.names.setPlaceholderText("M31、M42、NGC 7000\n支持多行粘贴")
        self.names.setFixedHeight(64)
        layout.addWidget(self.names)
        self.coordinate_box = QWidget()
        form = form_layout()
        self.first_label, self.second_label = label(""), label("")
        self.first, self.second, self.name = QLineEdit(), QLineEdit(), QLineEdit()
        for edit in (self.first, self.second, self.name):
            edit.setMaxLength(100)
            edit.returnPressed.connect(self.add_input)
        self.name.setAccessibleName("自定义名称")
        self.name.setPlaceholderText("可选")
        form.addRow(self.first_label, self.first)
        form.addRow(self.second_label, self.second)
        form.addRow(label("名称"), self.name)
        self.coordinate_box.setLayout(form)
        form.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.coordinate_box)
        self.input_hint = label("", 11, MUTED)
        self.input_hint.setWordWrap(True)
        layout.addWidget(self.input_hint)
        self.system.currentIndexChanged.connect(self.change_system)
        self.change_system()
        for edit in (self.first, self.second, self.name, self.names):
            edit.textChanged.connect(self.input_changed)
        buttons = row(spacing=7)
        self.add = button("加入列表")
        self.add.clicked.connect(self.add_input)
        buttons.addWidget(self.add, 1)
        self.load = button("导入清单…")
        self.load.clicked.connect(self.load_file)
        buttons.addWidget(self.load, 1)
        layout.addLayout(buttons)

    def capture_fields(self, layout):
        def spin(key, title, low, high, default, unit):
            field = CompactNumber() if isinstance(default, float) else PlanNumber()
            if isinstance(field, CompactNumber):
                field.setDecimals(6)
            field.setAccessibleName(title)
            field.setRange(low, high)
            field.setValue(self.settings.value("planner/" + key, default, type=type(default)))
            field.setSuffix(unit)
            field.setKeyboardTracking(False)
            return field

        def combo(key, title, pairs, default):
            field = ComboBox()
            field.setAccessibleName(title)
            for text, data in pairs:
                field.addItem(text, data)
            choice = self.settings.value("planner/" + key, default, type=int)
            field.setCurrentIndex(max(0, field.findData(choice)))
            return field

        layout.addSpacing(2)
        layout.addWidget(label("拍摄参数 · LIGHT", 14, weight=QFont.Weight.DemiBold))
        form = form_layout()
        self.count = spin("count", "每个目标帧数", 1, 10000, 10, " 张")
        self.exposure = make_control(EXPOSURE[2], self.snapshot["exposure"])
        self.gain = make_control(EXPOSURE[3], self.snapshot["gain"], with_slider=True)
        times = self.sequence.snapshot.controls["exposure"].times
        exposure, gain = self.sequence.snapshot.capture_limits
        self.exposure.set_driver_range(exposure, times)
        self.gain.set_driver_range(gain)
        self.gain.setDisabled(bool(times))
        self.gain.setToolTip("按相机支持的范围选择增益，USB 直连请在机身设置 ISO")
        form.addRow(label("单帧曝光"), self.exposure)
        form.addRow(label("每个目标"), self.count)
        form.addRow(label("增益"), self.gain)
        self.filter = ComboBox()
        self.filter.setAccessibleName("计划滤镜")
        wheel = self.sequence.snapshot.filter
        for i in range(wheel.count()):
            self.filter.addItem(wheel.itemText(i), wheel.itemData(i))
        self.filter.setCurrentIndex(wheel.currentIndex())
        self.filter.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        form.addRow(label("滤镜"), self.filter)
        layout.addLayout(form)
        offset = self.snapshot["offset"]
        self.inherited = label(f"沿用试拍设置 · {self.snapshot['binning']} · 偏置 {offset if offset >= 0 else '跟随驱动'}",
                               11, MUTED)
        self.inherited.setWordWrap(True)
        layout.addWidget(self.inherited)
        layout.addSpacing(2)
        layout.addWidget(label("观测条件", 14, weight=QFont.Weight.DemiBold))
        form = form_layout()
        self.altitude = spin("altitude", "最低高度", 5, 85, 30., " °")
        self.twilight = combo("sun_limit", "太阳高度上限",
                              (("−12°  航海暮光", -12), ("−18°  天文暮光", -18), ("−6°  民用暮光", -6)), -12)
        self.hours = combo("hours", "观测时段", (("本夜至晨光", 0), ("未来 6 小时", 6),
                                                  ("未来 12 小时", 12), ("未来 24 小时", 24)), 0)
        self.refocus = spin("refocus_minutes", "累计曝光自动对焦", 0, 1440, REFOCUS_MINUTES, " 分钟")
        self.refocus.setSpecialValueText("关闭")
        self.refocus.setToolTip("跨目标累计曝光时长，长曝光结束后、下一张开始前调焦。设为 0 关闭。")
        form.addRow(label("最低高度"), self.altitude)
        form.addRow(label("太阳上限"), self.twilight)
        form.addRow(label("时段"), self.hours)
        form.addRow(label("累计对焦"), self.refocus)
        layout.addLayout(form)
        self.guide = QCheckBox("PHD2 导星")
        self.adaptive = QCheckBox("自适应调节")
        self.park = QCheckBox("自动解除停泊，空档和结束时停泊")
        self.park.setToolTip("执行时按需解除停泊，目标间预计空档不少于 3 分钟及计划正常结束时停泊")
        self.center = QCheckBox("GoTo 后拍照解算并居中")
        self.center.setChecked(self.settings.value("devices/mount/goto_center", False, type=bool))
        for field, key, default in ((self.guide, "guide", self.settings.value("connection/guide_enabled", False, type=bool)),
                                    (self.adaptive, "adaptive", False), (self.park, "park", False)):
            field.setChecked(self.settings.value("planner/" + key, default, type=bool))
        self.adaptive.setEnabled(self.guide.isChecked())
        self.guide.toggled.connect(self.adaptive.setEnabled)
        guides = row(spacing=6)
        guides.addWidget(self.guide)
        guides.addWidget(self.adaptive)
        layout.addLayout(guides)
        layout.addWidget(self.center)
        layout.addWidget(self.park)

    def watch_fields(self):
        for control in (self.altitude, self.hours, self.twilight):
            watch(control, lambda *_: self.invalidate(refresh=True))
        for control in (self.count, self.exposure, self.gain, self.filter, self.refocus,
                        self.guide, self.adaptive, self.park, self.center):
            watch(control, lambda *_: self.invalidate())

    def results(self, layout):
        toolbar = row(spacing=7)
        self.summary = label("", 14, weight=QFont.Weight.DemiBold)
        self.summary.setWordWrap(True)
        toolbar.addWidget(self.summary, 1)
        self.recommend = button("可拍推荐…")
        self.recommend.clicked.connect(lambda: self.request("suggest"))
        self.remove = button("移除")
        self.remove.clicked.connect(self.remove_target)
        self.clear = button("清空")
        self.clear.clicked.connect(self.clear_targets)
        for b in (self.recommend, self.remove, self.clear):
            toolbar.addWidget(b)
        layout.addLayout(toolbar)
        self.table = make_table(("目标", "高度 / 方位", "可拍窗口", "预计时段", "状态"), (0, 134, 135, 135, 88))
        self.table.horizontalHeader().setMinimumSectionSize(60)
        self.table.setAccessibleName("目标、当前高度和方位、可用窗口、预计拍摄时段和状态")
        self.table.currentCellChanged.connect(self.show_selection)
        layout.addWidget(self.table, 3)
        self.target_info = label("", 12, ACCENT)
        self.target_info.setWordWrap(True)
        layout.addWidget(self.target_info)
        self.plot = AltitudePlot()
        layout.addWidget(self.plot, 2)
        self.legend = label("底色为可拍窗口，虚线为高度下限，粗线为预计拍摄段。中天前后各留约 10 分钟，+1 表示次日。", 11, MUTED)
        self.legend.setWordWrap(True)
        layout.addWidget(self.legend)
        self.details = label("", 12)
        self.details.setWordWrap(True)
        self.details.setMinimumHeight(32)
        layout.addWidget(self.details)

    def actions(self, layout):
        footer = row(spacing=8)
        self.status = label("", 12, ACCENT)
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        self.generate = button("自动编排", kind="primary")
        self.generate.clicked.connect(self.calculate)
        self.use = button("替换现有序列…" if self.sequence.steps else "采用此计划")
        self.use.setEnabled(False)
        self.use.clicked.connect(self.accept)
        close = button("取消")
        close.clicked.connect(self.reject)
        for b in (self.generate, self.use, close):
            footer.addWidget(b)
        layout.addLayout(footer)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "table"):
            return
        compact = self.width() < 920
        self.table.setColumnHidden(2, compact)
        for column, width in enumerate((0, 108, 106, 105, 65) if compact else (0, 134, 135, 135, 88)):
            if width:
                self.table.setColumnWidth(column, width)

    def change_system(self):
        key = self.system.currentData()
        entry = COORDINATES.get(key)
        self.names.setVisible(not entry)
        self.coordinate_box.setVisible(bool(entry))
        if entry:
            _, a, b, eg_a, eg_b = entry
            for text, edit, title, sample in ((self.first_label, self.first, a, eg_a),
                                              (self.second_label, self.second, b, eg_b)):
                text.setText(title)
                edit.setAccessibleName(title)
                edit.setPlaceholderText(sample)
                edit.clear()
            self.name.clear()
        self.input_hint.setText({
            "name": "编号可混合输入，也可导入 TXT / DOCX。",
            "altaz": "正北 0°，正东 90°。加入时按地点和时刻锁定天区，之后跟踪星空。",
            "hms": "ICRS · 赤经按小时，赤纬按度。",
            "radec": "ICRS · 赤经和赤纬均为十进制度。",
            "galactic": "IAU 银道 · 银经 0–360°，银纬 ±90°。",
            "ecliptic": "J2000 平黄道 · 黄经 0–360°，黄纬 ±90°。",
        }[key])
        if hasattr(self, "status"):
            self.invalidate()

    def input_changed(self):
        self.invalidate()

    def has_input(self):
        if self.system.currentData() == "name":
            return bool(self.names.toPlainText().strip())
        return any(field.text().strip() for field in (self.first, self.second, self.name))

    def add_input(self):
        try:
            now = time()
            key = self.system.currentData()
            if key == "name":
                targets = parse_targets(self.names.toPlainText(), self.site, now)
            else:
                targets = [coordinate_target(key, self.first.text(), self.second.text(),
                                             self.site, now, self.name.text())]
            self.add_targets(targets)
        except ValueError as error:
            self.status.setText(str(error))
            return False
        for widget in (self.names, self.first, self.second, self.name):
            with QSignalBlocker(widget):
                widget.clear()
        if key == "altaz":
            self.status.setText(f"已按 {datetime.fromtimestamp(now):%H:%M:%S} 的地平位置锁定天区")
        return True

    def load_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入目标清单", "", "目标清单 (*.txt *.docx)")
        if path:
            try:
                self.add_targets(parse_targets(read_document(path), self.site, time()))
            except (OSError, ValueError) as error:
                self.status.setText(str(error))

    def add_targets(self, new):
        count = len(self.targets)
        self.targets, repeated = merge_targets(self.targets, new)
        self.invalidate(refresh=True)
        self.table.selectRow(max(0, len(self.targets) - 1))
        self.status.setText(f"已加入 {len(self.targets) - count} 个目标"
                            + (f" · 合并 {len(repeated)} 个重复位置" if repeated else ""))

    def remove_target(self):
        index = self.table.currentRow()
        if 0 <= index < len(self.rows):
            self.targets.remove(self.rows[index])
            self.invalidate(refresh=True)
            self.table.selectRow(min(index, len(self.targets) - 1))

    def clear_targets(self):
        if QMessageBox.question(self, "清空列表", "清空待编排的目标？已保存的拍摄序列不受影响。",
                                defaultButton=QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.targets = []
            self.invalidate(refresh=True)

    def invalidate(self, *, refresh=False):
        self.plan = None
        self.steps = []
        self.entries = {}
        self.use.setEnabled(False)
        if refresh:
            self.generation += 1
            self.sky = None
            self.refresh_timer.stop()
            if self.targets:
                self.refresh_timer.start(160)
        self.status.setText("自动编排只生成预览，不会控制设备。" if self.targets else "添加目标，或点击「可拍推荐」。")
        self.redraw()

    def calculate(self):
        if self.has_input() and not self.add_input():
            return
        if not self.targets:
            self.status.setText("请先输入编号或坐标，也可点击「可拍推荐」")
            return
        self.request("plan")

    def tick(self):
        now = time()
        self.clock.setText(f"本机时间 {datetime.fromtimestamp(now):%m-%d %H:%M:%S}"
                           + (f"  ·  太阳 {self.sky.sun[0]:.1f}°" if self.sky else ""))
        if self.plan and self.steps:
            cursor = now
            for step in self.steps:
                if step["kind"] == "timed_target":
                    cursor = max(step["start"], cursor) + step["planned_seconds"]
                    if cursor >= step["deadline"]:
                        self.invalidate(refresh=True)
                        self.status.setText("可用时长已变化，请重新自动编排")
                        return

    def refresh_live(self):
        if self.isVisible() and self.targets and self.session.operation is None and not self.pending:
            self.request("sky")

    def request(self, mode):
        self.refresh_timer.stop()
        if self.closing or (mode == "sky" and not self.targets):
            return
        if self.session.operation is not None:
            if self.mode == "sky" and mode != "sky":
                self.pending = mode
                self.session.stop()
            elif mode == "sky":
                self.refresh_timer.start(300)
            return
        self.mode = mode
        self.pending = ""
        generation = self.generation
        site, targets = self.site.copy(), self.targets.copy()
        now = int(time())
        altitude, count = self.altitude.value(), self.count.value()
        minutes = self.refocus.value()
        guide, park = self.guide.isChecked(), self.park.isChecked()
        adaptive = guide and self.adaptive.isChecked()
        options = dict(sun_limit=self.twilight.currentData(), hours=self.hours.currentData())
        rig = rig_settings(self.settings)
        rig["goto_center"] = self.center.isChecked()
        snapshot = dict(self.snapshot, exposure=field_value(self.exposure), gain=field_value(self.gain),
                        filter_slot=self.filter.currentData() or 0)
        if mode == "plan":
            self.steps = []
            self.plan = None
            self.use.setEnabled(False)
            self.status.setText("正在计算观测窗口与拍摄顺序…")
        elif mode == "suggest":
            self.status.setText("正在筛选能完成一组曝光的目标…")

        def task(cancel, _progress, _image):
            if mode == "sky":
                return sky_for(targets, site, altitude, now, cancel, **options)
            if mode == "suggest":
                batches, _ = focus_batches(count, snapshot["exposure"], minutes * 60, 0)
                duration = slot_budget(snapshot, count, guide, park, rig, sum(due for _, due in batches))
                return recommendation_pool(site, altitude, now, cancel, duration=duration, exclude=targets, **options)
            return build_plan(targets, site, altitude, snapshot, count, guide, adaptive, park, rig, now,
                              cancel, refocus_minutes=minutes, **options)

        def ready(result):
            if self.closing or self.pending or generation != self.generation:
                return
            if mode == "suggest":
                QTimer.singleShot(0, lambda: self.choose_suggestions(result))
                return
            if mode == "plan":
                self.plan, self.sky, self.steps = result, result.sky, result.steps
                self.entries = {entry.track.target: entry for entry in result.entries}
                self.status.setText("核对时间与设备后采用，执行需另行点击。" if self.steps else
                                    "没有满足条件的目标，请查看未排入的原因。")
                needed = required_roles([s for _, s in compile_steps(self.steps, rig)])
                missing = [ROLE_NAMES[role] for role in sorted(needed) if not rig["names"][role]]
                if missing:
                    self.status.setText("可先采用计划 · 执行前还需选择 " + "、".join(missing))
            else:
                self.sky = result
            self.tick()
            self.redraw()
            if mode == "plan":
                self.table.setCurrentCell(0, 0)
                self.table.scrollToTop()

        self.session.start(task, ready)

    def choose_suggestions(self, choices):
        if self.closing:
            return
        if not choices:
            self.status.setText("没有符合条件的推荐目标，可减少帧数或调整时段")
            return
        self.status.setText("推荐仅作参考，加入后请点击自动编排")
        dialog = RecommendationDialog(self, choices)
        if dialog.exec() and dialog.selected():
            try:
                self.add_targets(dialog.selected())
            except ValueError as error:
                self.status.setText(str(error))
        dialog.deleteLater()

    def selected(self):
        index = self.table.currentRow()
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def redraw(self):
        selected = self.selected()
        self.summary.setText(self.plan.summary if self.plan else f"待编排 · {len(self.targets)} 个目标")
        self.rows = [e.track.target for e in self.plan.entries] if self.plan else self.targets.copy()
        self.clear.setEnabled(bool(self.rows))
        theme = QApplication.instance().property("interfaceTheme")
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(self.rows))
            for index, target in enumerate(self.rows):
                track = self.sky.tracks.get(target) if self.sky else None
                current, window, planned, state = "…", "…", "—", "正在计算"
                tip = f"{target[0]}\nICRS  {target[1]:.6f}°, {target[2]:+.6f}°"
                color = MUTED
                entry = self.entries.get(target)
                if track:
                    current = track.direction
                    state = track.state if track.windows else "不可拍"
                    window = "—"
                    if track.windows:
                        a, b = next(((a, b) for a, b in track.windows if entry and a <= entry.end <= b),
                                    track.windows[0])
                        window = local_span(a, b, self.sky.times[0])
                        tip += "\n" + "\n".join(f"{local_time(a)} – {local_time(b)}" for a, b in track.windows)
                    if track.reason:
                        tip += "\n" + track.reason
                    if track.state == "现在可拍" and track.windows:
                        color = ACCENT
                if entry:
                    tip += "\n" + entry.note
                    if entry.scheduled:
                        planned = local_span(entry.begin, entry.end, self.plan.sky.times[0])
                        state = "可开始" if entry.begin <= time() else "已排入"
                        color = "#74d8b1"
                    else:
                        state, color = "未排入", "#ecb373"
                for c, value in enumerate((target[0], current, window, planned, state)):
                    item = QTableWidgetItem(value)
                    item.setToolTip(tip)
                    if c:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if c == 4:
                        item.setForeground(QColor(theme_color(color, theme)))
                    self.table.setItem(index, c, item)
            if self.rows:
                self.table.setCurrentCell(self.rows.index(selected) if selected in self.rows else 0, 0)
        self.show_selection()

    def show_selection(self):
        target = self.selected()
        self.remove.setEnabled(bool(target) and self.mode in ("", "sky"))
        track = self.sky.tracks.get(target) if target and self.sky else None
        entry = self.entries.get(target)
        self.plot.display(self.sky, track, self.altitude.value(), self.twilight.currentData(), entry)
        if not target:
            self.target_info.setText("输入编号、赤经赤纬、银道坐标或高度方位，创建观测列表。")
            self.details.setText("单击表格行查看目标详情。时刻按本机时区显示，地平坐标按观测地点计算。")
            return
        self.target_info.setText(f"{target[0]}  ·  ICRS  {target[1]:.5f}°, {target[2]:+.5f}°")
        if entry and entry.scheduled:
            focus = f" · 对焦 {entry.refocus} 次" if entry.refocus else ""
            self.details.setText(f"{local_time(entry.begin)} – {local_time(entry.end)}  ·  {entry.note}{focus}"
                                 f"\n等候 → 转向跟踪{' → 解算居中' if self.center.isChecked() else ''}"
                                 f"{' → 导星' if self.guide.isChecked() else ''}"
                                 f" → 拍摄 {self.count.value()} × {self.exposure.value():g} s")
        elif entry:
            self.details.setText("未排入 · " + entry.note)
        elif track:
            windows = "  /  ".join(f"{local_time(a)} – {local_time(b)}" for a, b in track.windows)
            self.details.setText(track.reason or f"{track.state} · {windows}")
        else:
            self.details.setText("正在计算本地观测窗口…")

    def failed(self, message):
        if not self.closing and not self.pending:
            self.status.setText(message)

    def busy(self, busy):
        blocked = busy and self.mode != "sky"
        if not busy:
            self.mode = ""
        self.controls.setDisabled(blocked)
        self.recommend.setDisabled(blocked or len(self.targets) >= MAX_TARGETS)
        self.remove.setEnabled(not blocked and bool(self.selected()))
        self.clear.setEnabled(not blocked and bool(self.rows))
        self.generate.setDisabled(blocked)
        self.use.setEnabled(not busy and bool(self.steps) and not self.has_input())
        if not busy:
            if self.closing:
                QTimer.singleShot(0, self.reject)
            elif self.pending:
                request, self.pending = self.pending, ""
                QTimer.singleShot(0, lambda: self.request(request))

    def reject(self):
        self.closing = True
        self.live.stop()
        self.refresh_timer.stop()
        self.clock_timer.stop()
        if self.session.operation is not None:
            self.session.stop()
            return
        super().reject()

    def accept(self):
        if not self.steps or self.has_input() or self.session.operation is not None:
            return
        try:
            site = site_settings(self.settings)
        except ValueError as error:
            self.status.setText(str(error))
            return
        if any(site[k] != self.site[k] for k in ("latitude", "longitude", "elevation")):
            self.status.setText("观测地点已变更，请关闭并重新打开自动编排")
            return
        if self.sequence.steps:
            text = f"要将当前 {len(self.sequence.steps)} 个步骤替换为新计划吗？尚未保存的编辑将丢失。"
            if QMessageBox.question(self, "替换当前序列", text,
                                    defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        self.tick()
        if not self.steps or self.session.operation is not None:
            return
        for key, value in (("count", self.count.value()), ("altitude", self.altitude.value()),
                           ("guide", self.guide.isChecked()), ("adaptive", self.adaptive.isChecked()),
                           ("park", self.park.isChecked()), ("refocus_minutes", self.refocus.value()),
                           ("hours", self.hours.currentData()), ("sun_limit", self.twilight.currentData())):
            self.settings.setValue("planner/" + key, value)
        self.closing = True
        self.live.stop()
        self.refresh_timer.stop()
        self.clock_timer.stop()
        super().accept()
