"""Live autofocus controls and the most recent full-field stellar measurement."""

from math import isfinite

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QPlainTextEdit, QWidget

from .image_view import ImageCanvas
from .parameters import BINNING, Parameter, field_value, form_layout, make_control
from .presets import device_key
from .ui import ACCENT, MUTED, button, column, label, row


class FocusPanel(QWidget):
    requested = pyqtSignal(dict)
    measured = pyqtSignal(object, int, float, int)
    backlash = pyqtSignal(str)

    def __init__(self, model):
        super().__init__()
        self.model = model
        self.running = False
        layout = column(self, (5, 9, 5, 4), 8)
        self.fields = {}
        form = form_layout()
        for parameter in (Parameter("step", "初始步长", 50, 1, 10000, " 步"),
                          Parameter("exposure", "对焦曝光", 2., .000001, 600., " s"),
                          Parameter("binning", "像素合并", "1×1", choices=BINNING),
                          Parameter("settle", "移动后稳定", 1., 0., 60., " s")):
            setting = {"step": "autofocus_step", "exposure": "autofocus_exposure", "settle": "settle"}.get(parameter.key)
            value = (model.settings.value(device_key("focus") + setting, parameter.default, type=type(parameter.default))
                     if setting else parameter.default)
            control = make_control(parameter, value)
            self.fields[parameter.key] = control
            form.addRow(label(parameter.name), control)
        layout.addLayout(form)
        actions = row(spacing=7)
        self.start = button("自动对焦", kind="primary")
        self.start.clicked.connect(self.begin)
        self.stop = button("停止对焦")
        self.stop.clicked.connect(model.session.stop)
        actions.addWidget(self.start)
        actions.addWidget(self.stop)
        actions.addStretch()
        layout.addLayout(actions)
        display = row(spacing=12)
        self.canvas = ImageCanvas()
        self.canvas.setMinimumHeight(165)
        self.canvas.setAccessibleName("最近一次对焦曝光")
        display.addWidget(self.canvas, 3)
        metrics = column(None, spacing=6)
        metrics.addWidget(label("全场 FWHM 中值", 13, MUTED))
        self.width_label = label("— px", 22, ACCENT)
        metrics.addWidget(self.width_label)
        self.count = label("等待采样", 13)
        metrics.addWidget(self.count)
        self.position = label("", 13)
        metrics.addWidget(self.position)
        self.compensation = label("", 12, MUTED)
        self.compensation.setWordWrap(True)
        metrics.addWidget(self.compensation)
        metrics.addStretch()
        display.addLayout(metrics, 1)
        layout.addLayout(display)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(180)
        self.log.setMaximumHeight(98)
        self.log.setAccessibleName("对焦过程与空程反馈")
        layout.addWidget(self.log)
        self.measured.connect(self.show_measurement)
        self.backlash.connect(self.compensation.setText)
        self.backlash.connect(self.report)
        model.changed.connect(self.refresh)
        model.session.progress.connect(self.report)
        model.session.finished.connect(self.report)
        model.session.busy_changed.connect(self.busy)
        self.refresh()

    def refresh(self):
        idle = self.model.session.operation is None
        ready = all(self.model.in_use(key) and self.model.current(key)[0] for key in ("camera", "focus"))
        self.start.setEnabled(idle and ready)
        self.start.setToolTip("开始测量当前星场" if ready else "请先在设备页连接拍摄相机和电调焦")
        self.stop.setEnabled(not idle and self.running)
        for field in self.fields.values():
            field.setEnabled(not self.running)
        camera = self.model.selections["camera"]
        limits = self.model.camera_limits.get(camera, (None, None, None))[0]
        device = self.model.equipment.get(camera)
        self.fields["exposure"].set_driver_range(limits, device.exposure_times if device and device.connected else ())

    def busy(self, busy):
        if not busy:
            self.running = False
        self.refresh()

    def begin(self):
        if not self.start.isEnabled():
            return
        self.running = True
        self.log.clear()
        self.width_label.setText("— px")
        self.count.setText("等待采样")
        self.position.clear()
        self.compensation.clear()
        self.canvas.show_image(QImage())
        self.requested.emit({key: field_value(control) for key, control in self.fields.items()})

    def report(self, text):
        if self.running:
            self.log.appendPlainText(text)

    def show_measurement(self, frame, position, width, count):
        self.canvas.show_frame(frame)
        self.width_label.setText(f"{width:.2f} px" if isfinite(width) else "— px")
        self.count.setText(f"{count} 颗有效星")
        self.position.setText(f"位置 {position} 步")
