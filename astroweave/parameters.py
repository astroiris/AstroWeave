"""Shared fields for device and capture presets."""

from dataclasses import dataclass

from PyQt6.QtWidgets import QCheckBox, QDoubleSpinBox, QFormLayout, QLineEdit, QSpinBox

from .ui import ComboBox, label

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


def make_control(parameter, value):
    default = parameter.default
    if parameter.choices:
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
