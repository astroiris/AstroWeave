"""Snapshot and ordered sequence workspaces."""

import json
from pathlib import Path

import numpy as np
from PyQt6.QtCore import QSettings, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QListWidget, QMessageBox, QPlainTextEdit,
                             QTabWidget, QWidget)

from .capture_tools import PlatePage, PolarPage, VideoPage
from .connections import server_address
from .image_view import ImageCanvas
from .presets import CAMERA_DEFAULTS, device_key, filter_presets
from .exposure import PREFIX
from .observing import STEP_NAMES, rig_settings, run_steps, sync_mount
from .options import output_settings
from .parameters import field_value, form_layout, make_control, set_value
from .plan_dialog import PlanDialog
from .sequence import CAMERA_CONTROLS, EXPOSURE, FILTER_FIELD, STEP_FIELDS, check_order, describe_step, parse_json_plan
from .site import site_settings
from .targets import merge_targets
from .ui import ACCENT, MUTED, ComboBox, button, column, label, panel, row, scrollable

class Histogram(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(76)
        self.setMaximumHeight(110)
        self.bins = ()
        self.counts = ()
        self.logarithmic = True
        self.setAccessibleName("图像直方图")

    def show_frame(self, frame):
        self.counts = frame.histogram
        self.set_logarithmic(self.logarithmic)

    def set_logarithmic(self, logarithmic):
        self.logarithmic = logarithmic
        if len(self.counts):
            values = np.log1p(self.counts) if logarithmic else self.counts
            self.bins = values / max(1., values.max())
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#1b2026"))
        bottom = self.height() - 10
        painter.setPen(QColor("#52616d"))
        painter.drawLine(8, bottom, self.width() - 8, bottom)
        if len(self.bins):
            bar_width = (self.width() - 16)/len(self.bins)
            painter.setPen(QPen(QColor(ACCENT), max(1., bar_width - .35)))
            for index, value in enumerate(self.bins):
                x = round(8 + bar_width*(index+.5))
                painter.drawLine(x, bottom-1, x, bottom-1-round(value*(bottom-6)))


class Snapshot(QWidget):
    solve_requested = pyqtSignal()
    batch_requested = pyqtSignal()
    new_exposure = pyqtSignal()

    def __init__(self, settings, session):
        super().__init__()
        self.settings, self.session = settings, session
        self.solved_frame = None
        self.solved_mount = None
        layout = row(self, (10, 10, 10, 10), 12)
        config = panel()
        config.setMinimumWidth(250)
        controls = column(config, (12, 10, 12, 12), 9)
        controls.addWidget(label("单张曝光", 15, weight=QFont.Weight.DemiBold))
        form = form_layout()
        self.controls = {}
        self.capture_limits = (None, None)
        self.camera = settings.value("connection/camera", "", type=str)
        self.driver_slots = ()
        default_keys = {parameter.key for parameter in CAMERA_DEFAULTS}
        for parameter in EXPOSURE:
            default = parameter.default
            if parameter.key in default_keys:
                default = settings.value(device_key("camera") + parameter.key, default, type=type(default))
            value = default if parameter.key in CAMERA_CONTROLS else settings.value(
                PREFIX + parameter.key, default, type=type(default))
            control = make_control(parameter, value, with_slider=parameter.key in ("exposure", "gain"))
            self.controls[parameter.key] = control
            form.addRow(label(parameter.name), control)
        self.filter = ComboBox()
        self.filter.setAccessibleName("拍摄滤镜")
        form.addRow(label("滤镜"), self.filter)
        controls.addLayout(form)
        actions = row(spacing=7)
        self.capture = button("拍摄", "camera", "primary")
        self.capture.clicked.connect(self.run)
        actions.addWidget(self.capture)
        self.stop = button("停止")
        self.stop.clicked.connect(session.stop)
        self.stop.setEnabled(False)
        actions.addWidget(self.stop)
        controls.addLayout(actions)
        self.enqueue = button("加入拍摄计划…")
        self.enqueue.setToolTip("使用当前试拍参数创建一个曝光批次")
        self.enqueue.clicked.connect(self.batch_requested)
        controls.addWidget(self.enqueue)
        self.plan = button("按目标自动编排…")
        self.plan.setToolTip("沿用当前试拍参数，计算整夜的观测列表")
        session.busy_changed.connect(self.plan.setDisabled)
        controls.addWidget(self.plan)
        self.solve = button("解算当前图像")
        self.solve.setEnabled(False)
        self.solve.clicked.connect(self.solve_requested)
        controls.addWidget(self.solve)
        self.sync = button("同步赤道仪坐标")
        self.sync.clicked.connect(self.sync_mount)
        self.refresh_sync()
        controls.addWidget(self.sync)
        self.status = label("", 12, ACCENT)
        self.status.setWordWrap(True)
        controls.addWidget(self.status)
        controls.addStretch()
        layout.addWidget(config, 2)

        output = panel()
        right = column(output, (11, 10, 11, 10), 8)
        self.canvas = ImageCanvas()
        right.addWidget(self.canvas, 1)
        self.histogram_label = label("", 12, MUTED)
        right.addWidget(self.histogram_label)
        self.histogram = Histogram()
        self.preview_preferences()
        right.addWidget(self.histogram)
        self.preview_notice = label("", 13, "#f3bc77")
        self.preview_notice.setWordWrap(True)
        self.preview_notice.hide()
        right.addWidget(self.preview_notice)
        self.stats = label("", 12)
        self.stats.setWordWrap(True)
        right.addWidget(self.stats)
        layout.addWidget(output, 5)
        self.reload_filters(settings.value(PREFIX + "filter_slot", 0, type=int))
        self.own_job = False
        session.frame_ready.connect(self.show_frame)
        session.busy_changed.connect(self.busy)
        session.progress.connect(self.update_status)
        session.finished.connect(self.update_status)

    def preview_preferences(self):
        logarithmic = self.settings.value("preview/log_histogram", True, type=bool)
        self.histogram_label.setText("直方图 · 对数计数" if logarithmic else "直方图 · 线性计数")
        self.histogram.set_logarithmic(logarithmic)

    def set_camera_limits(self, exposure, gain, times=()):
        self.capture_limits = (exposure, gain)
        self.controls["exposure"].set_driver_range(exposure, times)
        self.controls["gain"].set_driver_range(gain)
        for parameter in EXPOSURE:
            if parameter.key in CAMERA_CONTROLS or parameter.key == "frame":
                control = self.controls[parameter.key]
                if times:
                    set_value(control, parameter.default)
                control.setEnabled(not times)
                control.setToolTip("USB 直连仅支持亮场，请在机身选择 ISO" if times else "")

    def use_camera(self, name):
        if name == self.camera:
            return False
        self.camera = name
        for parameter in EXPOSURE:
            if parameter.key in CAMERA_CONTROLS:
                set_value(self.controls[parameter.key], parameter.default)
        return True

    def busy(self, busy):
        self.capture.setDisabled(busy)
        self.enqueue.setDisabled(busy)
        self.solve.setEnabled(not busy and self.canvas.frame is not None)
        self.stop.setEnabled(busy and self.own_job)
        self.refresh_sync()
        if not busy:
            self.own_job = False

    def update_status(self, text):
        if self.own_job:
            self.status.setText(text)

    def mount_address(self):
        return (*server_address(self.settings),
                self.settings.value("connection/mount", "", type=str).strip())

    def refresh_sync(self):
        mount = self.mount_address()
        if not mount[2]:
            hint = "请先在「设备」选择并连接赤道仪"
        elif self.solved_frame is None or (self.solved_mount and self.solved_mount != mount):
            hint = "请先解算当前图像"
        else:
            hint = ""
        self.sync.setEnabled(not hint and self.session.operation is None)
        self.sync.setToolTip(hint or "将当前图像的解算中心写入赤道仪，等待驱动回报坐标")

    def set_solved_frame(self, frame):
        if frame is not None:
            self.canvas.show_frame(frame)
            self.status.setText("当前图像已解算")
        self.solved_frame = frame
        mount = self.mount_address()
        self.solved_mount = mount if frame is not None and mount[2] else None
        self.refresh_sync()

    def sync_mount(self):
        frame = self.solved_frame
        if not self.sync.isEnabled() or frame is not self.canvas.frame:
            return
        host, port, mount = self.mount_address()

        def task(cancel, progress, _image):
            return sync_mount(frame, host, port, mount, cancel, progress)

        self.own_job = self.session.start(task)
        if self.own_job:
            self.stop.setEnabled(True)

    def reload_filters(self, preferred=None):
        preferred = self.filter.currentData() if preferred is None else preferred
        self.filter.clear()
        self.filter.addItem("保持当前滤镜", 0)
        presets = filter_presets(self.settings, self.driver_slots)
        if not presets and self.settings.value("connection/filter", "", type=str).strip():
            presets = [(slot, f"槽位 {slot}") for slot in range(1, 17)]
        for slot, name in presets:
            self.filter.addItem(f"{slot} · {name}", slot)
        self.filter.setCurrentIndex(max(0, self.filter.findData(preferred)))

    def values(self):
        return {**{key: field_value(control) for key, control in self.controls.items()},
                "filter_slot": self.filter.currentData() or 0}

    def run(self):
        values = self.values()
        rig, files = rig_settings(self.settings), output_settings(self.settings)
        step = {"kind": "expose", "count": 1, "delay": 0, "dither_every": 0, **values}
        self.own_job = True
        if self.session.start(lambda cancel, progress, image: run_steps(
                [step], rig, files, files["save_preview"], cancel, progress, image)):
            for key, value in values.items():
                if key not in CAMERA_CONTROLS:
                    self.settings.setValue(PREFIX + key, value)
        else:
            self.own_job = False

    def show_frame(self, frame, path):
        if isinstance(frame, QImage):
            return
        self.canvas.show_frame(frame)
        self.set_solved_frame(None)
        self.new_exposure.emit()
        self.solve.setEnabled(self.session.operation is None)
        self.histogram.show_frame(frame)
        self.preview_notice.setText(frame.notice)
        self.preview_notice.setVisible(bool(frame.notice))
        size, depth, mean, median, stdev, mad, low, high = frame.statistics
        sampled = " · 像素采样" if max(frame.pixels.shape[-2:]) > 1400 else ""
        color = f" · Bayer {frame.bayer} / RGB 预览" if frame.bayer else ""
        self.stats.setText(f"{size} · {depth} 位{color}{sampled} · 平均 {mean} · 中位数 {median} · 标准差 {stdev}\n"
                           f"MAD {mad} · 最小 {low} · 最大 {high}" + (f"\n{path}" if path else ""))


class StepEditor(QDialog):
    def __init__(self, kind, defaults, parent, capture_limits=(None, None)):
        super().__init__(parent)
        self.setWindowTitle(STEP_NAMES[kind])
        self.setMinimumWidth(410)
        layout = column(self, (13, 13, 13, 13), 10)
        fields = form_layout()
        self.controls = {}
        for parameter in STEP_FIELDS.get(kind, ()):
            value = defaults.get(parameter.key, parameter.default)
            control = make_control(parameter, value,
                                   with_slider=parameter.key in ("exposure", "gain"))
            if parameter.key in ("exposure", "gain"):
                limits = capture_limits[0 if parameter.key == "exposure" else 1]
                if limits is None and value > parameter.maximum:
                    limits = (max(0, parameter.minimum), value)
                control.set_driver_range(limits)
                control.setValue(value)
            fields.addRow(label(parameter.name), control)
            self.controls[parameter.key] = control
        layout.addLayout(fields)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        layout.addWidget(actions)

    def values(self):
        return {key: field_value(control) for key, control in self.controls.items()}


class SequencePage(QWidget):
    mount_motion_requested = pyqtSignal()
    site_requested = pyqtSignal(str)
    step_started = pyqtSignal(int)
    activity_changed = pyqtSignal(str)
    draft_changed = pyqtSignal(int)

    def __init__(self, settings, session, snapshot):
        super().__init__()
        self.settings, self.session, self.snapshot = settings, session, snapshot
        self.guide_tuner = None
        self.target = None
        self.draft_targets = []
        self.checking = False
        self.running = False
        self.completed_frames = 0
        self.active_index = None
        layout = column(self, (12, 11, 12, 12), 8)
        toolbar = row(spacing=7)
        self.kind = ComboBox()
        self.kind.setAccessibleName("添加的序列步骤类型")
        for key, name in STEP_NAMES.items():
            if key != "timed_target":
                self.kind.addItem(name, key)
        toolbar.addWidget(self.kind)
        self.actions = {}
        for key, caption, callback in (
                ("add", "添加", self.add), ("edit", "编辑", self.edit), ("duplicate", "复制", self.duplicate),
                ("delete", "删除", self.delete), ("up", "↑", lambda: self.shift(-1)),
                ("down", "↓", lambda: self.shift(1)), ("save", "保存计划", self.save)):
            control = button(caption)
            if key in ("up", "down"):
                control.setAccessibleName("上移步骤" if key == "up" else "下移步骤")
                control.setToolTip(control.accessibleName())
            control.clicked.connect(callback)
            toolbar.addWidget(control)
            self.actions[key] = control
        toolbar.addStretch()
        layout.addLayout(toolbar)
        self.summary = label("", 12, MUTED)
        layout.addWidget(self.summary)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setAccessibleName("按顺序执行的拍摄计划")
        self.list.itemDoubleClicked.connect(self.edit)
        layout.addWidget(self.list, 3)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.document().setMaximumBlockCount(500)
        self.log.setAccessibleName("序列执行日志")
        layout.addWidget(self.log, 2)
        footer = row(spacing=7)
        self.import_button = button("导入计划…")
        self.import_button.clicked.connect(self.import_plan)
        footer.addWidget(self.import_button)
        self.plan = button("自动编排…")
        self.plan.clicked.connect(self.plan_targets)
        footer.addWidget(self.plan)
        self.check_button = button("检查设备")
        self.check_button.setToolTip("只读检查拍摄配置、窗口和设备，不转向、不拍摄")
        self.check_button.clicked.connect(self.check)
        footer.addWidget(self.check_button)
        self.run_button = button("执行计划", kind="primary")
        self.run_button.clicked.connect(self.run)
        footer.addWidget(self.run_button)
        self.stop_button = button("停止")
        self.stop_button.clicked.connect(session.stop)
        self.stop_button.setEnabled(False)
        footer.addWidget(self.stop_button)
        footer.addStretch()
        self.clear_button = button("清空序列")
        self.clear_button.clicked.connect(self.clear_steps)
        footer.addWidget(self.clear_button)
        layout.addLayout(footer)
        self.steps = self.load()
        self.draft_changed.connect(lambda n: self.plan.setText(f"自动编排（{n}）…" if n else "自动编排…"))
        self.list.currentRowChanged.connect(self.update_actions)
        self.redraw(0)
        self.step_started.connect(self.show_step)
        session.frame_ready.connect(self.frame_received)
        session.busy_changed.connect(self.busy)
        session.progress.connect(self.status)
        session.finished.connect(self.status)

    def load(self):
        try:
            return parse_json_plan(self.settings.value("sequence/steps", "[]", type=str))
        except (ValueError, TypeError) as error:
            self.log.appendPlainText(f"本地计划无法读取 · {error}")
            return []

    def import_plan(self):
        from .cli import read_sequence

        if self.session.operation is not None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "导入拍摄计划", "",
                                              "拍摄计划 (*.txt *.docx *.json);;所有文件 (*)")
        if not path:
            return
        try:
            imported = read_sequence(self.settings, Path(path))
            check_order(self.steps + imported)
        except (OSError, ValueError) as error:
            self.log.appendPlainText(f"导入失败 · {error}")
            return
        first = len(self.steps)
        self.steps.extend(imported)
        self.redraw(first)
        self.log.appendPlainText(f"已追加 {len(imported)} 个步骤 · 核对后可保存或执行")

    def redraw(self, selected):
        self.list.clear()
        for index, step in enumerate(self.steps, 1):
            name = describe_step(step)
            self.list.addItem(f"{index:02d}  {name}")
            self.list.item(index - 1).setToolTip(name)
        if self.steps:
            self.list.setCurrentRow(min(selected, len(self.steps)-1))
        self.completed_frames = 0
        batches = [step for step in self.steps if step["kind"] in ("expose", "timed_target")]
        self.total_frames = sum(step["count"] for step in batches)
        self.integration = sum(step["count"] * step["exposure"] for step in batches)
        self.update_summary()
        self.update_actions()

    def update_summary(self):
        self.summary.setText(f"{len(self.steps)} 个步骤   ·   已取 {self.completed_frames}/{self.total_frames} 张"
                             f"   ·   计划总曝光 {self.integration:g} s")
        if self.running:
            stage = "正在检查" if self.active_index is None else f"步骤 {self.active_index + 1}/{len(self.steps)}"
            self.activity_changed.emit(f"拍摄计划 · {stage} · {self.completed_frames}/{self.total_frames} 张")

    def show_step(self, index):
        self.active_index = index
        self.list.setCurrentRow(index)
        self.update_summary()

    def frame_received(self, _frame, _path):
        if self.running:
            self.completed_frames += 1
            self.update_summary()

    def defaults(self, kind):
        if kind == "goto" and self.target:
            name, ra, dec = self.target
            return {"target": name, "ra": ra, "dec": dec}
        if kind == "expose":
            return {**{parameter.key: self.settings.value(PREFIX + parameter.key, parameter.default,
                      type=type(parameter.default)) for parameter in STEP_FIELDS[kind]}, **self.snapshot.values()}
        values = {"focus": ("position", "position"), "frame": ("angle", "position_angle"),
                  "filter": ("slot", "slot"), "cool": ("temperature", "temperature")}
        if kind in values:
            key, preset = values[kind]
            parameter = STEP_FIELDS[kind][0]
            return {key: self.settings.value(device_key("camera" if kind == "cool" else kind) + preset,
                                             parameter.default, type=type(parameter.default))}
        return {}

    def add(self):
        self.append_step(self.kind.currentData())

    def append_step(self, kind):
        if self.session.operation is not None:
            return False
        step = {"kind": kind}
        if kind in STEP_FIELDS:
            dialog = StepEditor(kind, self.defaults(kind), self, self.snapshot.capture_limits)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return False
            step.update(dialog.values())
        self.steps.append(step)
        self.redraw(len(self.steps)-1)
        return True

    def duplicate(self):
        index = self.list.currentRow()
        if index >= 0 and self.session.operation is None and not self.scheduled(index):
            self.steps.insert(index + 1, self.steps[index].copy())
            self.redraw(index + 1)

    def add_target(self, target):
        self.draft_targets, duplicates = merge_targets(self.draft_targets, [target])
        self.draft_changed.emit(len(self.draft_targets))
        return not duplicates

    def scheduled(self, index):
        if not 0 <= index < len(self.steps):
            return False
        if self.steps[index]["kind"] == "park" and index:
            index -= 1
        return "planned_seconds" in self.steps[index]

    def plan_targets(self):
        if self.session.operation is not None:
            return
        try:
            site = site_settings(self.settings)
        except ValueError as error:
            self.log.appendPlainText(str(error))
            self.site_requested.emit(str(error))
            return
        dialog = PlanDialog(self, site)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.steps = dialog.steps
            self.draft_targets = dialog.targets
            self.draft_changed.emit(len(self.draft_targets))
            self.redraw(0)
            self.log.appendPlainText(dialog.plan.report())
            self.log.appendPlainText("已放入待执行序列 · 可先检查设备，再保存或执行计划")
        dialog.deleteLater()

    def edit(self, *_):
        index = self.list.currentRow()
        if index < 0 or self.session.operation is not None:
            return
        step = self.steps[index]
        if self.scheduled(index):
            self.plan_targets()
            return
        if step["kind"] not in STEP_FIELDS:
            return
        dialog = StepEditor(step["kind"], step, self, self.snapshot.capture_limits)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            step.update(dialog.values())
            self.redraw(index)

    def delete(self):
        index = self.list.currentRow()
        if index >= 0 and self.session.operation is None:
            if self.scheduled(index):
                return
            self.steps.pop(index)
            self.redraw(index)

    def shift(self, direction):
        source = self.list.currentRow()
        target = source + direction
        if (self.session.operation is None and source >= 0 and 0 <= target < len(self.steps)
                and not self.scheduled(source) and not self.scheduled(target)):
            self.steps[source], self.steps[target] = self.steps[target], self.steps[source]
            self.redraw(target)

    def clear_steps(self):
        if self.session.operation is not None or not self.steps:
            return
        if QMessageBox.question(self, "清空序列", "清空当前序列和待编排目标？点击保存计划后才会更改本地存档。",
                                defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.steps.clear()
        self.draft_targets.clear()
        self.draft_changed.emit(0)
        self.redraw(0)

    def save(self):
        if self.session.operation is not None:
            return
        try:
            check_order(self.steps)
        except ValueError as error:
            self.log.appendPlainText(str(error))
            return
        self.settings.setValue("sequence/steps", json.dumps(self.steps, ensure_ascii=False))
        self.settings.sync()
        success = self.settings.status() == QSettings.Status.NoError
        self.log.appendPlainText("拍摄计划已保存" if success else "无法保存拍摄计划")

    def check(self):
        from .observation_report import preview

        if not self.steps or self.session.operation is not None:
            return
        steps = [step.copy() for step in self.steps]
        rig, files = rig_settings(self.settings), output_settings(self.settings)
        self.checking = True
        self.log.appendPlainText("正在只读检查计划、设备和保存设置…")

        def task(cancel, progress, image):
            result = preview(steps, rig, files, files["save_images"], cancel, live=True)
            devices = "、".join(result["live"]["devices"].values())
            storage = files["directory"] if files["save_images"] else "未启用序列保存"
            return f"检查通过 · {result['frames']} 张 · 对焦 {result['refocus_count']} 次 · {devices} · {storage}"

        self.session.start(task)

    def run(self):
        if not self.steps or self.session.operation is not None:
            return
        steps = [step.copy() for step in self.steps]
        rig, files = rig_settings(self.settings), output_settings(self.settings)
        scheduled = [s for s in steps if "planned_seconds" in s]
        if scheduled:
            from .planning import local_time
            first, last = scheduled[0], scheduled[-1]
            saving = f"保存到 {files['directory'] or '尚未设置的目录'}" if files["save_images"] else "未启用保存，图像仅供预览"
            prompt = (f"{len(scheduled)} 个定时目标 · {self.total_frames} 张 · {self.integration:g} s\n"
                      f"{local_time(first['start'])} – {local_time(last['start'] + last['planned_seconds'])}（本机时间）\n"
                      f"纬度 {first['latitude']:g}°，经度 {first['longitude']:g}°\n{saving}\n\n"
                      "计划将控制赤道仪和相机。请确认现场、限位和天气适合观测。现在执行吗？")
            if QMessageBox.question(self, "执行拍摄计划", prompt,
                                    defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        self.running = True
        self.active_index = None
        self.completed_frames = 0
        self.list.setCurrentRow(-1)
        self.update_summary()
        def task(cancel, progress, image):
            return run_steps(steps, rig, files, files["save_images"], cancel, progress, image,
                             step_started=self.step_started.emit)
        if self.guide_tuner and any(s.get("guided") or s["kind"] in
                                   ("timed_target", "guide", "stop_capture", "guide_loop", "goto", "park", "unpark")
                                   for s in steps):
            task = self.guide_tuner.handoff(task, allow_restore_failure=steps[0]["kind"] == "stop_capture")
        if self.session.start(task):
            if any(step["kind"] in ("goto", "park", "unpark", "timed_target") for step in steps):
                self.mount_motion_requested.emit()
        else:
            self.running = False

    def busy(self, busy):
        self.stop_button.setEnabled(busy and (self.running or self.checking))
        if not busy:
            self.checking = False
        if not busy and self.running:
            self.running = False
            self.activity_changed.emit("")
        self.update_actions()

    def update_actions(self):
        idle = self.session.operation is None
        index = self.list.currentRow()
        selected = 0 <= index < len(self.steps)
        self.kind.setEnabled(idle)
        self.import_button.setEnabled(idle)
        self.plan.setEnabled(idle)
        self.clear_button.setEnabled(idle and bool(self.steps))
        self.check_button.setEnabled(idle and bool(self.steps))
        self.run_button.setEnabled(idle and bool(self.steps))
        fixed = self.scheduled(index)
        self.actions["edit"].setText("重新编排" if fixed else "编辑")
        for key, allowed in (("add", True), ("save", True), ("delete", selected and not fixed),
                             ("duplicate", selected and not fixed),
                             ("edit", fixed or selected and self.steps[index]["kind"] in STEP_FIELDS),
                             ("up", index > 0 and not fixed and not self.scheduled(index - 1)),
                             ("down", selected and not fixed and index + 1 < len(self.steps) and not self.scheduled(index + 1))):
            self.actions[key].setEnabled(idle and allowed)

    def status(self, text):
        if self.running or self.checking:
            self.log.appendPlainText(text)


class ImagingPage(QWidget):
    snapshot_solved = pyqtSignal(object)
    def __init__(self, settings, session):
        super().__init__()
        layout = column(self, (16, 13, 16, 12), 8)
        layout.addWidget(label("拍摄", 25, weight=QFont.Weight.Bold))
        self.tabs = QTabWidget()
        self.snapshot = Snapshot(settings, session)
        self.sequence = SequencePage(settings, session, self.snapshot)
        self.tabs.addTab(scrollable(self.snapshot), "单张预览")
        self.tabs.addTab(self.sequence, "拍摄计划序列")
        self.plates = PlatePage(settings, session, lambda: self.snapshot.canvas.frame)
        self.polar = PolarPage(settings, session, self.snapshot.values, lambda: self.plates.index_folder.text().strip())
        self.video = VideoPage(settings, session)
        self.tabs.addTab(self.plates, "图像解算")
        self.tabs.addTab(scrollable(self.polar), "极轴校准")
        self.video_tab = scrollable(self.video)
        self.tabs.addTab(self.video_tab, "视频拍摄")
        self.snapshot.solve_requested.connect(self.solve_snapshot)
        self.snapshot.batch_requested.connect(self.enqueue_snapshot)
        self.snapshot.plan.clicked.connect(self.open_plan)
        self.plates.solved.connect(self.update_snapshot_solution)
        layout.addWidget(self.tabs, 1)

    def enqueue_snapshot(self):
        if self.sequence.append_step("expose"):
            self.tabs.setCurrentWidget(self.sequence)

    def open_plan(self):
        self.tabs.setCurrentWidget(self.sequence)
        self.sequence.plan_targets()

    def solve_snapshot(self):
        self.tabs.setCurrentWidget(self.plates)
        self.plates.load_recent()
        self.plates.solve_current()

    def update_snapshot_solution(self, original, solved):
        if self.snapshot.canvas.frame is original:
            self.snapshot.set_solved_frame(solved)
            self.snapshot_solved.emit(solved)

    def use_target(self, target):
        self.snapshot.controls["target"].setText(target[0])
        self.sequence.target = target
        self.plates.target = target[1:]
