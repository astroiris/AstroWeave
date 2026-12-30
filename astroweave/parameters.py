"""Shared fields for device and capture presets."""

from dataclasses import dataclass
from math import ceil, exp, floor, isfinite, log

from PyQt6.QtCore import QLocale, QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractSpinBox, QCheckBox, QDoubleSpinBox, QFormLayout, QLineEdit, QSlider, QSpinBox,
    QStyle, QStyleOptionSlider, QWidget,
)

from .ui import ComboBox, label, row

BINNING = ("1×1", "2×2", "3×3", "4×4")


@dataclass(frozen=True)
class Parameter:
    key: str
    name: str
    default: bool | int | float | str
    minimum: int | float = 0
    maximum: int | float = 0
    unit: str = ""
    choices: tuple[str, ...] = ()
    zero_text: str = ""


class CompactNumber(QDoubleSpinBox):
    def textFromValue(self, value):
        locale = self.locale()
        locale.setNumberOptions(locale.numberOptions() | QLocale.NumberOption.OmitGroupSeparator)
        text = locale.toString(value, "f", self.decimals())
        if self.decimals():
            text = text.rstrip(locale.zeroDigit()).rstrip(locale.decimalPoint())
        return text

    def wheelEvent(self, event):
        event.ignore()


class CaptureSlider(QSlider):
    def __init__(self):
        super().__init__(Qt.Orientation.Horizontal)
        self.setObjectName("captureSlider")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            option = QStyleOptionSlider()
            self.initStyleOption(option)
            control = QStyle.ComplexControl.CC_Slider
            groove = self.style().subControlRect(control, option, QStyle.SubControl.SC_SliderGroove, self)
            handle = self.style().subControlRect(control, option, QStyle.SubControl.SC_SliderHandle, self)
            point = event.position().toPoint()
            if not handle.contains(point):
                position = point.x() - groove.x() - handle.width() // 2
                span = max(1, groove.width() - handle.width())
                self.setValue(QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), position,
                                                            span, option.upsideDown))
        super().mousePressEvent(event)

    def wheelEvent(self, event):
        event.ignore()


class ExposureControl(QWidget):
    valueChanged = pyqtSignal(float)

    # Scale to seconds, then the nominal slider band in seconds.
    UNITS = (("µs", .000001, .000001, .001, 0), ("ms", .001, .001, 1., 3), ("s", 1., 1., float("inf"), 6))

    def __init__(self, parameter, value, with_slider=False):
        super().__init__()
        self.minimum, self.maximum = parameter.minimum, parameter.maximum
        self.fallback = (self.minimum, self.maximum)
        self.seconds = min(self.maximum, max(self.minimum, value))
        self.number = CompactNumber()
        self.number.setKeyboardTracking(False)
        self.number.setStepType(QAbstractSpinBox.StepType.AdaptiveDecimalStepType)
        self.number.setAccessibleName(parameter.name)
        self.units = ComboBox()
        self.units.setAccessibleName("曝光时间单位")
        self.units.addItems([item[0] for item in self.UNITS])
        self.times = ()
        self.shutter = ComboBox()
        self.shutter.setAccessibleName("机身快门时间")
        self.shutter.hide()
        self.shutter.currentIndexChanged.connect(self.select_shutter)
        self.slider = CaptureSlider() if with_slider else None
        layout = row(self, spacing=6)
        if self.slider is not None:
            self.slider.setRange(0, 300)
            self.slider.setPageStep(15)
            self.slider.setMinimumWidth(64)
            self.slider.setAccessibleName(parameter.name + "滑块")
            self.slider.setToolTip("按所选时间单位调节曝光。左右方向键可细调。")
            layout.addWidget(self.slider, 1)
            self.slider.valueChanged.connect(self.move_slider)
        layout.addWidget(self.number)
        layout.addWidget(self.units)
        layout.addWidget(self.shutter)
        self.units.currentIndexChanged.connect(self.update_display)
        self.number.valueChanged.connect(self.change_number)
        self.setValue(value)

    def value(self):
        return self.seconds

    def setValue(self, value):
        value = min(self.maximum, max(self.minimum, value))
        if self.times:
            value = min(self.times, key=lambda t: abs(t - value))
        self.change_seconds(value)
        with QSignalBlocker(self.units):
            self.units.setCurrentIndex(0 if value < .001 else 1 if value < 1 else 2)
        self.update_display()

    def set_driver_range(self, limits, times=()):
        if limits and all(isfinite(value) for value in limits) and limits[1] >= max(.000001, limits[0]):
            self.minimum, self.maximum = max(.000001, limits[0]), limits[1]
        else:
            self.minimum, self.maximum = self.fallback
        if self.times != times:
            self.times = times
            with QSignalBlocker(self.shutter):
                self.shutter.clear()
                for seconds in times:
                    self.shutter.addItem(f"{seconds:.8g} s", seconds)
            self.shutter.setVisible(bool(times))
            self.units.setVisible(not times)
            self.number.setVisible(not times)
            if self.slider is not None:
                with QSignalBlocker(self.slider):
                    self.slider.setMaximum(len(times) - 1 if times else 300)
                    self.slider.setPageStep(1 if times else 15)
        if times:
            self.setValue(self.seconds)
            return
        # Keep the displayed value and unit when rescanning the same camera.
        self.change_seconds(min(self.maximum, max(self.minimum, self.seconds)))
        self.update_display()

    def change_seconds(self, value):
        if value != self.seconds:
            self.seconds = value
            self.valueChanged.emit(value)

    def change_number(self, value):
        self.change_seconds(round(value * self.UNITS[self.units.currentIndex()][1], 6))
        self.update_slider()

    def select_shutter(self, index):
        if 0 <= index < len(self.times):
            self.setValue(self.times[index])

    def update_display(self):
        if self.times:
            index = self.times.index(self.seconds)
            with QSignalBlocker(self.shutter):
                self.shutter.setCurrentIndex(index)
            if self.slider is not None:
                with QSignalBlocker(self.slider):
                    self.slider.setValue(index)
                    self.slider.setEnabled(len(self.times) > 1)
            return
        _, scale, _, _, decimals = self.UNITS[self.units.currentIndex()]
        with QSignalBlocker(self.number):
            self.number.setDecimals(decimals)
            self.number.setRange(self.minimum / scale, self.maximum / scale)
            self.number.setValue(self.seconds / scale)
        self.update_slider()

    def slider_band(self):
        _, _, low, high, _ = self.UNITS[self.units.currentIndex()]
        low, high = max(low, self.minimum), min(high, self.maximum)
        return (low, high) if low < high else (self.minimum, self.maximum)

    def move_slider(self, position):
        if self.times:
            self.select_shutter(position)
            return
        low, high = self.slider_band()
        exposure = exp(log(low) + (log(high) - log(low)) * position / self.slider.maximum())
        self.change_seconds(min(high, max(low, round(float(f"{exposure:.3g}"), 6))))
        self.update_display()

    def update_slider(self):
        if self.slider is None:
            return
        low, high = self.slider_band()
        value = min(high, max(low, self.seconds))
        position = round(self.slider.maximum() * log(value / low) / log(high / low)) if high > low else 0
        with QSignalBlocker(self.slider):
            self.slider.setValue(position)
        self.slider.setEnabled(high > low)


class GainControl(QWidget):
    valueChanged = pyqtSignal(int)

    def __init__(self, parameter, value):
        super().__init__()
        self.minimum = 0
        self.maximum = parameter.maximum
        self.number = make_control(parameter, value)
        self.number.setKeyboardTracking(False)
        self.slider = CaptureSlider()
        self.slider.setMinimumWidth(64)
        self.slider.setAccessibleName("增益滑块")
        layout = row(self, spacing=6)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.number)
        self.slider.valueChanged.connect(self.setValue)
        self.number.valueChanged.connect(self.update_value)
        self.set_driver_range(None)

    def value(self):
        return self.number.value()

    def setValue(self, value):
        self.number.setValue(max(self.minimum, value) if value >= 0 else -1)

    def set_driver_range(self, limits):
        low, high = limits or (0, self.maximum)
        if not (isfinite(low) and isfinite(high) and 0 <= ceil(low) <= floor(high) <= 100000):
            low, high = 0, self.maximum
        self.minimum = ceil(low)
        with QSignalBlocker(self.slider):
            self.slider.setRange(-1, floor(high))
        self.number.setMaximum(floor(high))
        self.setValue(self.value())
        self.update_value(self.value())

    def update_value(self, value):
        if 0 <= value < self.minimum:
            self.setValue(self.minimum)
            return
        with QSignalBlocker(self.slider):
            self.slider.setValue(value)
        self.valueChanged.emit(value)


def make_control(parameter, value, *, with_slider=False):
    default = parameter.default
    if parameter.unit == " s" and parameter.key in ("exposure", "video_exposure"):
        control = ExposureControl(parameter, value, with_slider)
    elif with_slider and parameter.key == "gain":
        control = GainControl(parameter, value)
    elif parameter.choices:
        control = ComboBox()
        control.addItems(parameter.choices)
        value = value if value in parameter.choices else default
    elif isinstance(default, bool):
        control = QCheckBox()
    elif isinstance(default, str):
        control = QLineEdit()
        control.setMaxLength(220)
    else:
        control = QDoubleSpinBox() if isinstance(default, float) else QSpinBox()
        if isinstance(control, QDoubleSpinBox):
            control.setDecimals(6 if 0 < parameter.minimum < .001 else 3)
        control.setRange(parameter.minimum, parameter.maximum)
        control.setSuffix(parameter.unit)
        if parameter.zero_text:
            control.setSpecialValueText(parameter.zero_text)
    control.setAccessibleName(parameter.name)
    if not isinstance(control, (ExposureControl, GainControl)):
        set_value(control, value)
    return control


def field_value(control):
    if isinstance(control, ComboBox):
        return control.currentText()
    if isinstance(control, QCheckBox):
        return control.isChecked()
    if isinstance(control, QLineEdit):
        return control.text().strip()
    return control.value()


def set_value(control, value):
    if isinstance(control, ComboBox):
        control.setCurrentText(value)
    elif isinstance(control, QCheckBox):
        control.setChecked(value)
    elif isinstance(control, QLineEdit):
        control.setText(value)
    else:
        control.setValue(value)


def watch(control, slot):
    if isinstance(control, ComboBox):
        control.currentIndexChanged.connect(slot)
    elif isinstance(control, QCheckBox):
        control.toggled.connect(slot)
    elif isinstance(control, QLineEdit):
        control.textChanged.connect(slot)
    else:
        control.valueChanged.connect(slot)


def form_layout():
    fields = QFormLayout()
    fields.setHorizontalSpacing(12)
    fields.setVerticalSpacing(7)
    fields.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    return fields


def add_fields(form, parameters, settings, prefix):
    controls = {}
    for parameter in parameters:
        value = settings.value(prefix + parameter.key, parameter.default, type=type(parameter.default))
        control = make_control(parameter, value)
        form.addRow(label(parameter.name), control)
        controls[parameter.key] = control
    return controls
