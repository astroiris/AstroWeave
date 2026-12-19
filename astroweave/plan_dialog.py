"""Preview a catalogue-based observing plan before putting it in the execution queue."""

from time import time

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QCheckBox, QDialog, QPlainTextEdit, QSpinBox

from .observing import rig_settings
from .planning import REFOCUS_MINUTES, make_plan
from .session import Session
from .site import site_settings
from .ui import MUTED, button, column, label, row


class PlanDialog(QDialog):
    def __init__(self, sequence):
        super().__init__(sequence)
        self.setWindowTitle("按目标生成拍摄计划")
        self.resize(590, 540)
        self.settings = sequence.settings
        self.snapshot = sequence.snapshot.values()
        self.session = Session(self)
        self.steps = []
        self.closing = False
        layout = column(self, (14, 14, 14, 12), 8)
        self.names = QPlainTextEdit()
        self.names.setPlaceholderText("输入星表名称，每行一个，例如 M31、M42 或 NGC 7000")
        self.names.setAccessibleName("拍摄目标名称，每行一个")
        self.names.setPlainText(self.settings.value("planner/targets", self.snapshot["target"], type=str))
        layout.addWidget(label("拍摄目标"))
        layout.addWidget(self.names, 1)
        self.count, self.altitude = QSpinBox(), QSpinBox()
        self.count.setRange(1, 10000)
        self.altitude.setRange(5, 85)
        self.altitude.setSuffix(" °")
        self.count.setValue(self.settings.value("planner/count", 10, type=int))
        self.altitude.setValue(self.settings.value("planner/altitude", 30, type=int))
        self.refocus = QSpinBox()
        self.refocus.setRange(0, 1440)
        self.refocus.setSuffix(" 分钟")
        self.refocus.setSpecialValueText("关闭")
        self.refocus.setValue(self.settings.value("planner/refocus_minutes", REFOCUS_MINUTES, type=int))
        fields = row(spacing=8)
        for title, control in (("每个目标帧数", self.count), ("最低高度", self.altitude), ("累计曝光对焦", self.refocus)):
            control.setAccessibleName(title)
            fields.addWidget(label(title))
            fields.addWidget(control)
        fields.addStretch()
        layout.addLayout(fields)
        self.guide = QCheckBox("PHD2 导星")
        self.adaptive = QCheckBox("按反馈调节曝光与 RA / Dec 修正强度")
        self.park = QCheckBox("自动解除停泊，较长空档和计划结束时停泊")
        for control, key in ((self.guide, "guide"), (self.adaptive, "adaptive"), (self.park, "park")):
            control.setChecked(self.settings.value("planner/" + key, True, type=bool))
            layout.addWidget(control)
        self.guide.toggled.connect(self.adaptive.setEnabled)
        self.adaptive.setEnabled(self.guide.isChecked())
        self.site = site_settings(self.settings)
        info = label(f"观测地点 {self.site['latitude']:g}°, {self.site['longitude']:g}° · 未来 24 小时"
                     f" · 太阳低于 −12° · 中天两侧各留约 10 分钟\n沿用单张预览参数"
                     f" · LIGHT · {self.snapshot['exposure']:g} s · {self.snapshot['binning']}", 12, MUTED)
        info.setWordWrap(True)
        layout.addWidget(info)
        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        self.result.setAccessibleName("目标排序和预计本地时间")
        layout.addWidget(self.result, 1)
        actions = row(spacing=8)
        self.generate = button("计算观测窗口")
        self.generate.clicked.connect(self.calculate)
        self.use = button("替换当前序列" if sequence.steps else "采用此计划", kind="primary")
        self.use.setEnabled(False)
        self.use.clicked.connect(self.accept)
        cancel = button("取消")
        cancel.clicked.connect(self.reject)
        for action in (self.generate, self.use, cancel):
            actions.addWidget(action)
        layout.addLayout(actions)
        self.fields = (self.names, self.count, self.altitude, self.refocus, self.guide, self.adaptive, self.park)
        for signal in (self.names.textChanged, self.count.valueChanged, self.altitude.valueChanged,
                       self.refocus.valueChanged, self.guide.toggled, self.adaptive.toggled, self.park.toggled):
            signal.connect(self.invalidate)
        self.session.busy_changed.connect(self.busy)
        self.session.finished.connect(self.result.setPlainText)

    def invalidate(self):
        self.steps = []
        self.use.setEnabled(False)
        self.result.clear()

    def calculate(self):
        self.invalidate()
        names, count, altitude = self.names.toPlainText(), self.count.value(), self.altitude.value()
        refocus_minutes = self.refocus.value()
        options = self.guide.isChecked(), self.adaptive.isChecked(), self.park.isChecked()
        rig = rig_settings(self.settings)
        self.result.setPlainText("正在计算本地观测窗口…")
        self.session.start(lambda cancel, _progress, _image: make_plan(
            names, self.site, altitude, self.snapshot, count, *options, rig, int(time()), cancel,
            refocus_minutes=refocus_minutes), self.preview)

    def preview(self, result):
        self.steps, description = result
        self.result.setPlainText(description)

    def busy(self, busy):
        for control in (*self.fields, self.generate):
            control.setDisabled(busy)
        self.adaptive.setEnabled(not busy and self.guide.isChecked())
        self.use.setEnabled(not busy and bool(self.steps))
        if not busy and self.closing:
            QTimer.singleShot(0, self.reject)

    def reject(self):
        if self.session.operation is not None:
            self.closing = True
            self.session.stop()
            return
        super().reject()

    def accept(self):
        if not self.steps or self.session.operation is not None:
            return
        for key, value in (("targets", self.names.toPlainText()), ("count", self.count.value()),
                           ("altitude", self.altitude.value()), ("guide", self.guide.isChecked()),
                           ("adaptive", self.adaptive.isChecked()), ("park", self.park.isChecked()),
                           ("refocus_minutes", self.refocus.value())):
            self.settings.setValue("planner/" + key, value)
        super().accept()
