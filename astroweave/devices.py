"""Local equipment presets for the capture workspace."""

from dataclasses import dataclass

from PyQt6.QtCore import QSettings, Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QDoubleSpinBox, QFormLayout, QLineEdit, QSpinBox, QStackedWidget, QWidget,
)

from .ui import ACCENT, MUTED, ComboBox, button, column, label, panel, row


@dataclass(frozen=True)
class Parameter:
    key: str
    name: str
    default: int | float | str
    minimum: int | float = 0
    maximum: int | float = 0
    unit: str = ""
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class Device:
    key: str
    name: str
    glyph: str
    purpose: str
    parameters: tuple[Parameter, ...]


DEVICES = (
    Device("camera", "相机", "camera", "曝光、增益与制冷", (
        Parameter("exposure", "曝光时间", 60.0, 0.001, 3600.0, " s"),
        Parameter("gain", "增益", 100, 0, 2000),
        Parameter("offset", "偏置", 0, 0, 1024),
        Parameter("temperature", "制冷目标温度", -10.0, -50.0, 40.0, " °C"),
        Parameter("binning", "像素合并", "1×1", choices=("1×1", "2×2", "3×3", "4×4")),
    )),
    Device("mount", "赤道仪", "mount", "跟踪速率与导星脉冲", (
        Parameter("tracking", "跟踪速率", "恒星时", choices=("恒星时", "月球时", "太阳时")),
        Parameter("guide_rate", "导星速率", 0.5, 0.1, 1.0, " × 恒星时"),
        Parameter("settle", "转向后稳定时间", 5.0, 0.0, 300.0, " s"),
    )),
    Device("guide", "导星", "guide", "曝光、校准与修正强度", (
        Parameter("exposure", "导星曝光时间", 2.0, 0.01, 60.0, " s"),
        Parameter("calibration_step", "校准脉冲时长", 500, 1, 10000, " ms"),
        Parameter("ra_aggression", "赤经修正强度", 70, 0, 100, " %"),
        Parameter("dec_aggression", "赤纬修正强度", 70, 0, 100, " %"),
    )),
    Device("frame", "场旋器", "rotate", "视场角度与旋转方向", (
        Parameter("position_angle", "目标位置角", 0.0, 0.0, 359.999, " °"),
        Parameter("zero_offset", "零位偏移", 0.0, -180.0, 180.0, " °"),
        Parameter("direction", "旋转方向", "正常", choices=("正常", "反向")),
    )),
    Device("focus", "电调焦", "focus", "位置、步距与回差", (
        Parameter("position", "目标位置", 0, 0, 1000000, " 步"),
        Parameter("step", "自动对焦步距", 50, 1, 10000, " 步"),
        Parameter("backlash", "回差补偿", 0, 0, 10000, " 步"),
        Parameter("settle", "移动后稳定时间", 1.0, 0.0, 60.0, " s"),
    )),
    Device("filter", "滤镜轮", "filter", "槽位数量与拍摄滤镜", (
        Parameter("slot_count", "槽位数量", 5, 1, 16),
        Parameter("slot", "默认槽位", 1, 1, 16),
        Parameter("settle", "切换后稳定时间", 1.0, 0.0, 60.0, " s"),
    )),
)


class DeviceForm(QWidget):
    saved = pyqtSignal()

    def __init__(self, settings, device):
        super().__init__()
        self.setObjectName("deviceForm")
        self.settings = settings
        self.prefix = f"devices/{device.key}/"
        self.device = device
        self.controls = {}
        layout = column(self, (20, 15, 20, 14), 9)
        layout.addWidget(label(f"{device.name}参数", 23, weight=QFont.Weight.Bold))
        layout.addWidget(label(device.purpose, 13, MUTED))

        fields = QFormLayout()
        fields.setHorizontalSpacing(14)
        fields.setVerticalSpacing(6)
        self.alias = QLineEdit(settings.value(self.prefix + "alias", "", type=str))
        self.alias.setPlaceholderText(device.name)
        self.alias.setAccessibleName("设备别名")
        self.alias.setMaxLength(32)
        self.alias.setMaximumWidth(260)
        fields.addRow(label("设备别名"), self.alias)
        for parameter in device.parameters:
            control = self.make_control(parameter)
            control.setAccessibleName(parameter.name)
            control.setMaximumWidth(260)
            self.controls[parameter.key] = control
            fields.addRow(label(parameter.name), control)
        layout.addLayout(fields)
        if device.key == "filter":
            capacity, slot = self.controls["slot_count"], self.controls["slot"]
            slot.setMaximum(capacity.value())
            capacity.valueChanged.connect(slot.setMaximum)

        layout.addStretch()
        actions = row(spacing=10)
        save = button("保存预设", kind="primary")
        save.clicked.connect(self.save)
        actions.addWidget(save)
        self.message = label("本地预设 · 设备驱动待接入", 12, MUTED)
        actions.addWidget(self.message)
        actions.addStretch()
        layout.addLayout(actions)

    def make_control(self, parameter):
        value = self.settings.value(self.prefix + parameter.key, parameter.default, type=type(parameter.default))
        if parameter.choices:
            control = ComboBox()
            control.addItems(parameter.choices)
            control.setCurrentText(value if value in parameter.choices else parameter.default)
            return control
        if isinstance(parameter.default, float):
            control = QDoubleSpinBox()
            control.setDecimals(3)
        else:
            control = QSpinBox()
        control.setRange(parameter.minimum, parameter.maximum)
        control.setSuffix(parameter.unit)
        control.setValue(value)
        return control

    def save(self):
        self.settings.setValue(self.prefix + "alias", self.alias.text().strip())
        for key, control in self.controls.items():
            value = control.currentText() if isinstance(control, ComboBox) else control.value()
            self.settings.setValue(self.prefix + key, value)
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            self.message.setText("无法保存预设")
            return
        self.message.setText("本地预设已保存")
        self.saved.emit()


class DeviceWorkspace(QWidget):
    def __init__(self, settings):
        super().__init__()
        layout = row(self, spacing=14)
        sidebar = panel()
        sidebar.setFixedWidth(228)
        navigation = column(sidebar, (12, 13, 12, 13), 7)
        navigation.addWidget(label("设备", 16, weight=QFont.Weight.Bold))
        navigation.addSpacing(3)
        frame = panel()
        forms = column(frame, (1, 1, 1, 1))
        self.forms = QStackedWidget()
        self.forms.setObjectName("deviceForms")
        forms.addWidget(self.forms)
        layout.addWidget(sidebar)
        layout.addWidget(frame, 1)
        self.controls = {}
        self.group = []
        for index, device in enumerate(DEVICES):
            form = DeviceForm(settings, device)
            self.forms.addWidget(form)
            item = button("", device.glyph, "device")
            item.setCheckable(True)
            item.setAccessibleName(device.name)
            item.setMinimumHeight(39)
            item.clicked.connect(lambda checked, page=index: self.select(page))
            navigation.addWidget(item)
            self.group.append(item)
            self.controls[device.key] = item
            form.saved.connect(lambda d=device, f=form: self.update_label(d, f.alias.text().strip()))
            self.update_label(device, form.alias.text().strip())
        navigation.addStretch()
        self.select(0)

    def select(self, index):
        self.forms.setCurrentIndex(index)
        for page, item in enumerate(self.group):
            item.setChecked(page == index)

    def update_label(self, device, alias):
        control = self.controls[device.key]
        text = f"{device.name} · {alias}" if alias else device.name
        control.setText(control.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, 147))
        control.setToolTip(f"{text}\n{device.purpose}")
