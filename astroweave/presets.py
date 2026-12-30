"""Local equipment presets for the capture workspace."""

from dataclasses import dataclass
import re

from PyQt6.QtCore import QSettings, QSignalBlocker, pyqtSignal
from PyQt6.QtWidgets import QHeaderView, QLineEdit, QStackedWidget, QTableWidget, QTabWidget, QWidget

from .parameters import Parameter as P, field_value, form_layout, make_control, set_value, watch
from .ui import ACCENT, MUTED, ComboBox, button, column, label, row, scrollable
from .wpd import USB_SUFFIX


@dataclass(frozen=True)
class Device:
    key: str
    name: str
    glyph: str
    sections: tuple[tuple[str, tuple[P, ...]], ...]


CAMERA_DEFAULTS = (
    P("exposure", "默认曝光", 60.0, .000001, 86400, " s"),
)
FILTER_COLUMNS = (
    P("name", "滤镜名称", ""),
    P("focus_offset", "焦点偏移", 0, -100000, 100000, " 步"),
    P("af_exposure", "对焦曝光", 0.0, 0, 600, " s", zero_text="跟随电调焦"),
)
MAX_FILTERS = 16


def camera_display_name(name):
    # libgphoto2 reports Nikon Z 6II and Z 7II with an underscore. Keep
    # instance suffixes, and always send the original INDI name on the wire.
    nikon = re.fullmatch(r"Nikon(?: DSLR)?[ :]+Z\s*([67])_2(.*)", name, re.IGNORECASE)
    if nikon:
        return f"Nikon Z {nikon[1]}II{nikon[2]}"
    if name == "GPhoto CCD":
        return "GPhoto CCD（通用单反与微单）"
    for prefix, brand in (("ZWO CCD ", "ZWO "), ("ToupCam ", "图谱天文 ")):
        if name.startswith(prefix):
            return brand + name[len(prefix):]
    return name


def matching_cameras(devices, query):
    """Match a complete model or label. Never guess between multiple bodies."""
    if query in devices:
        return [query]

    def compact(value):
        text = re.sub(r"[\s_:]+", "", value.casefold())
        model = re.fullmatch(r"(?:nikon(?:dslr)?)?z([67])(?:ii|2)", text)
        return f"z{model[1]}ii" if model else text

    wanted = compact(query)
    if not wanted:
        return []
    matches = []
    for device in devices.values():
        if "camera" not in device.roles:
            continue
        labels = (device.name, camera_display_name(device.name))
        aliases = {compact(label) for label in labels}
        for label in labels:
            # Strip only complete leading words, not arbitrary characters
            # from the model (e.g. Z6 must not select a Z6 II).
            model = re.sub(r"\s+#\d+$", "", USB_SUFFIX.sub("", label))
            model = re.sub(r"^(Nikon(?: DSLR)?[ :]+Z\s*\d+(?:_2|II|III)?)\s+\d+$",
                           r"\1", model, flags=re.IGNORECASE)
            aliases.add(compact(model))
            # Remove known brand/driver prefixes only, never a partial model.
            aliases.add(compact(re.sub(r"^(?:Nikon(?: DSLR)?|ZWO(?: CCD)?|ToupCam|图谱天文)[ :]+",
                                       "", model, flags=re.IGNORECASE)))
        if wanted in aliases:
            matches.append(device.name)
    return sorted(matches)


DEVICES = (
    Device("camera", "相机", "camera", (
        ("曝光默认", CAMERA_DEFAULTS + (
            P("timeout", "下载超时", 30, 1, 1200, " s"),
            P("readout_mode", "读出模式", ""),
        )),
        ("制冷", (
            P("cooler", "启用制冷", False),
            P("temperature", "制冷目标温度", -10.0, -50, 40, " °C"),
            P("cooldown", "降温时间", 5.0, 0, 180, " min"),
            P("warmup", "回温时间", 5.0, 0, 180, " min"),
        )),
    )),
    Device("mount", "赤道仪", "mount", (
        ("跟踪", (
            P("tracking", "跟踪速率", "恒星时", choices=("恒星时", "月球时", "太阳时")),
            P("guide_rate", "导星倍率（设备记录）", .5, .1, 1, " × 恒星时"),
            P("settle", "转向后稳定", 5.0, 0, 300, " s"),
        )),
        ("GoTo 自动居中", (
            P("goto_center", "星图和序列 GoTo 后自动居中", False),
            P("coordinate_center", "按坐标 GoTo 后拍照复核并居中", True),
            P("center_exposure", "居中测试曝光", 3.0, .1, 120, " s"),
            P("center_tolerance", "允许中心偏差", 1.0, .05, 30, " ′"),
            P("center_retries", "最多修正次数", 3, 1, 8),
            P("no_sync", "居中时禁用坐标同步", True),
        )),
        ("光学", (
            P("telescope", "望远镜名称", ""),
            P("focal_length", "焦距", 0.0, 0, 50000, " mm", zero_text="未设置"),
            P("aperture", "口径", 0.0, 0, 10000, " mm", zero_text="未设置"),
        )),
        ("子午线", (
            P("flip_earliest", "过线后最早翻转", 5, 0, 120, " min"),
            P("flip_latest", "过线后最晚翻转", 10, 0, 120, " min"),
            P("flip_pause", "过线前提前暂停", 0, 0, 120, " min"),
            P("use_pier_side", "读取支架侧", True),
            P("recenter", "翻转后重新居中", True),
            P("focus_after_flip", "翻转后自动对焦", False),
        )),
    )),
    Device("guide", "导星", "guide", (
        ("PHD2", (
            P("host", "服务器地址", "localhost"),
            P("port", "服务器端口", 4400, 1, 65535),
            P("profile", "PHD2 配置名称", ""),
            P("start_timeout", "启动超时", 60, 1, 1200, " s"),
            P("autostart", "连接时自动启动本机 PHD2", True),
            P("executable", "PHD2 程序路径（留空自动检测）", ""),
        )),
        ("抖动", (
            P("dither", "抖动距离", 1.5, .1, 100, " px"),
            P("dither_ra_only", "仅赤经抖动", False),
            P("settle_px", "稳定误差阈值", 1.5, .05, 50, " px"),
            P("settle_min", "最短稳定时间", 12, 0, 600, " s"),
            P("settle_timeout", "稳定超时", 40, 1, 1200, " s"),
        )),
        ("导星参数", (
            P("exposure", "导星曝光", 2.0, .01, 60, " s"),
            P("calibration_step", "校准脉冲时长（参考记录）", 500, 1, 10000, " ms"),
            P("ra_aggression", "赤经修正强度（参考记录）", 70, 0, 100, " %"),
            P("dec_aggression", "赤纬修正强度（参考记录）", 70, 0, 100, " %"),
        )),
    )),
    Device("frame", "场旋器", "rotate", (
        ("角度", (
            P("position_angle", "目标位置角", 0.0, 0, 359.999, " °"),
            P("zero_offset", "零位偏移", 0.0, -180, 180, " °"),
            P("direction", "旋转方向", "正常", choices=("正常", "反向")),
            P("tolerance", "位置角容差", 1.0, .01, 30, " °"),
            P("settle", "旋转后稳定", 1.0, 0, 60, " s"),
        )),
    )),
    Device("focus", "电调焦", "focus", (
        ("位置", (
            P("position", "目标位置", 0, 0, 1000000, " 步"),
            P("backlash", "回差补偿", 0, 0, 10000, " 步"),
            P("backlash_direction", "回差补偿方向", "向内", choices=("向内", "向外")),
            P("settle", "移动后稳定", 1.0, 0, 60, " s"),
        )),
        ("自动对焦", (
            P("autofocus_step", "初始步长", 50, 1, 10000, " 步"),
            P("autofocus_exposure", "对焦曝光", 2.0, .000001, 600, " s"),
        )),
    )),
    Device("filter", "滤镜轮", "filter", (
        ("基本", (
            P("slot_count", "槽位数量", 5, 1, MAX_FILTERS),
            P("slot", "默认槽位", 1, 1, MAX_FILTERS),
            P("settle", "切换后稳定", 1.0, 0, 60, " s"),
        )),
    )),
    Device("flat", "平场板", "equipment", ()),
)


def device_key(device):
    return f"devices/{device}/"


def filter_presets(settings, driver_slots=()):
    prefix = device_key("filter")
    slots = settings.value(prefix + "filters", [], type=list)
    if not driver_slots:
        if not settings.contains(prefix + "alias"):
            return []
        count = settings.value(prefix + "slot_count", 5, type=int)
        driver_slots = [(i, "") for i in range(1, min(MAX_FILTERS, max(1, count)) + 1)]
    result = []
    for i, driver_name in driver_slots:
        saved = slots[i-1] if 0 < i <= len(slots) else None
        name = saved.get("name", "") if isinstance(saved, dict) else ""
        result.append((i, name or driver_name or f"槽位 {i}"))
    return result


class FilterSlots(QTableWidget):
    updated = pyqtSignal()

    def __init__(self, values):
        super().__init__(MAX_FILTERS, len(FILTER_COLUMNS))
        self.setAccessibleName("滤镜槽位配置")
        self.setHorizontalHeaderLabels([parameter.name for parameter in FILTER_COLUMNS])
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.verticalHeader().setDefaultSectionSize(34)
        self.setMinimumHeight(228)
        self.setMaximumHeight(344)
        self.rows = []
        for index in range(MAX_FILTERS):
            saved = values[index] if index < len(values) and isinstance(values[index], dict) else {}
            fields = {}
            for column_index, parameter in enumerate(FILTER_COLUMNS):
                control = make_control(parameter, saved.get(parameter.key, parameter.default))
                control.setAccessibleName(f"槽位 {index + 1} {parameter.name}")
                watch(control, lambda: self.updated.emit())
                self.setCellWidget(index, column_index, control)
                fields[parameter.key] = control
            self.rows.append(fields)

    def show_slots(self, count):
        for index in range(MAX_FILTERS):
            self.setRowHidden(index, index >= count)

    def values(self):
        return [{key: field_value(control) for key, control in fields.items()} for fields in self.rows]

    def load(self, values):
        for fields, saved in zip(self.rows, values):
            for key, value in saved.items():
                set_value(fields[key], value)


class PresetForm(QWidget):
    saved = pyqtSignal()

    def __init__(self, settings, device, model):
        super().__init__()
        self.settings, self.device, self.model = settings, device, model
        self.prefix = device_key(device.key)
        self.controls = {}
        self.filter_slots = None
        editor = column(self, (10, 10, 10, 10), 9)
        self.alias = QLineEdit(settings.value(self.prefix + "alias", "", type=str))
        self.alias.setPlaceholderText(device.name)
        self.alias.setAccessibleName("设备别名")
        self.alias.setMaxLength(32)
        identity = form_layout()
        identity.addRow(label("设备别名"), self.alias)
        editor.addLayout(identity)
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("设备参数分类")
        for title, group in device.sections:
            page = QWidget()
            page_layout = column(page, (2, 8, 2, 3), 0)
            fields = form_layout()
            for parameter in group:
                value = settings.value(self.prefix + parameter.key, parameter.default, type=type(parameter.default))
                if device.key == "guide" and parameter.key == "profile":
                    control = ComboBox()
                    control.setEditable(True)
                    control.lineEdit().setPlaceholderText("跟随 PHD2 当前配置")
                    control.setCurrentText(value)
                    control.setAccessibleName(parameter.name)
                else:
                    control = make_control(parameter, value)
                fields.addRow(label(parameter.name), control)
                self.controls[parameter.key] = control
            page_layout.addLayout(fields)
            page_layout.addStretch()
            self.tabs.addTab(page, title)
        if device.key == "filter":
            self.add_filter_slots()
        if self.tabs.count():
            editor.addWidget(self.tabs)
        else:
            self.tabs.hide()
        if device.key == "guide":
            refresh = button("从 PHD2 读取配置列表")
            refresh.clicked.connect(model.inspect_guide)
            model.session.busy_changed.connect(refresh.setDisabled)
            editor.addWidget(refresh)
            model.guide_monitor.changed.connect(self.refresh_profiles)
            self.refresh_profiles()
        self.message = label("", 12, ACCENT)
        self.message.setWordWrap(True)
        actions = row(spacing=7)
        save = button("保存预设", kind="primary")
        save.clicked.connect(self.save)
        actions.addWidget(save)
        self.revert_button = button("恢复上次保存")
        self.revert_button.clicked.connect(self.revert)
        actions.addWidget(self.revert_button)
        actions.addStretch()
        editor.addLayout(actions)
        editor.addWidget(self.message)
        editor.addStretch()
        self.saved_values = self.values()
        self.has_preset = settings.contains(self.prefix + "alias")
        self.alias.textChanged.connect(self.update_status)
        for control in self.controls.values():
            watch(control, self.update_status)
        self.update_status()
        if device.key == "guide":
            self.controls["profile"].currentTextChanged.connect(self.update_status)

    def refresh_profiles(self):
        profiles = self.controls["profile"]
        names = [entry["name"] for entry in self.model.guide_monitor.profiles]
        if names != [profiles.itemText(i) for i in range(profiles.count())]:
            value = profiles.currentText()
            with QSignalBlocker(profiles):
                profiles.clear()
                profiles.addItems(names)
                profiles.setCurrentText(value)

    def add_filter_slots(self):
        self.filter_slots = FilterSlots(self.settings.value(self.prefix + "filters", [], type=list))
        self.tabs.addTab(self.filter_slots, "滤镜槽位")
        capacity, slot = self.controls["slot_count"], self.controls["slot"]
        slot.setMaximum(capacity.value())
        self.filter_slots.show_slots(capacity.value())
        capacity.valueChanged.connect(slot.setMaximum)
        capacity.valueChanged.connect(self.filter_slots.show_slots)
        self.filter_slots.updated.connect(self.update_status)

    def values(self):
        values = {"alias": self.alias.text().strip(), **{key: field_value(control)
                  for key, control in self.controls.items()}}
        if self.filter_slots is not None:
            values["filters"] = self.filter_slots.values()
        return values

    def update_status(self):
        dirty = self.values() != self.saved_values
        self.revert_button.setEnabled(dirty)
        if dirty:
            message = "有未保存的修改"
        else:
            message = "已保存到本机" if self.has_preset else "默认参数"
        self.message.setText(message)

    def revert(self):
        self.alias.setText(self.saved_values["alias"])
        for key, control in self.controls.items():
            set_value(control, self.saved_values[key])
        if self.filter_slots is not None:
            self.filter_slots.load(self.saved_values["filters"])

    def save(self):
        values = self.values()
        if self.device.key == "mount" and values["flip_earliest"] > values["flip_latest"]:
            self.message.setText("最早翻转时间应小于或等于最晚时间")
            return
        if self.device.key == "guide" and values["settle_min"] > values["settle_timeout"]:
            self.message.setText("最短稳定时间应小于或等于稳定超时")
            return
        for key, value in values.items():
            self.settings.setValue(self.prefix + key, value)
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            self.message.setText("无法保存预设")
            return
        self.saved_values = values
        self.has_preset = True
        self.update_status()
        self.saved.emit()



class DevicePresets(QWidget):
    saved = pyqtSignal(str)

    def __init__(self, settings, model):
        super().__init__()
        layout = column(self, (12, 12, 12, 12), 8)
        bar = row(spacing=8)
        bar.addWidget(label("设备"))
        self.selector = ComboBox()
        self.selector.setAccessibleName("选择要设置默认值的设备")
        bar.addWidget(self.selector, 1)
        layout.addLayout(bar)
        self.pages = QStackedWidget()
        self.forms = {}
        for device in DEVICES:
            self.selector.addItem(device.name, device.key)
            form = PresetForm(settings, device, model)
            self.forms[device.key] = form
            form.saved.connect(lambda key=device.key: self.saved.emit(key))
            self.pages.addWidget(scrollable(form))
        self.selector.currentIndexChanged.connect(self.pages.setCurrentIndex)
        layout.addWidget(self.pages, 1)

    def select_device(self, key):
        self.selector.setCurrentIndex(self.selector.findData(key))
