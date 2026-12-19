"""Local equipment presets for the capture workspace."""

from dataclasses import dataclass

from PyQt6.QtCore import QSettings, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QFont
from PyQt6.QtWidgets import QButtonGroup, QFrame, QHeaderView, QLineEdit, QStackedWidget, QTableWidget, QTabWidget, QWidget

from .connections import ConnectionRow, EquipmentOverview
from .guiding import GuidePanel
from .hardware import HardwareProperties
from .mount import MountPanel
from .parameters import BINNING, Parameter as P, add_fields, field_value, form_layout, make_control, set_value, watch
from .ui import ACCENT, MUTED, ComboBox, button, column, label, navigation_button, panel, row, scrollable


@dataclass(frozen=True)
class Device:
    key: str
    name: str
    glyph: str
    sections: tuple[tuple[str, tuple[P, ...]], ...]


CAMERA_DEFAULTS = (
    P("exposure", "默认曝光", 60.0, .000001, 3600, " s"),
    P("gain", "默认增益", -1, -1, 2000, zero_text="跟随驱动"),
    P("offset", "默认偏置", -1, -1, 1024, zero_text="跟随驱动"),
    P("binning", "像素合并", "1×1", choices=BINNING),
)
FILTER_COLUMNS = (
    P("name", "滤镜名称", ""),
    P("focus_offset", "焦点偏移", 0, -100000, 100000, " 步"),
    P("af_exposure", "对焦曝光", 0.0, 0, 600, " s", zero_text="跟随电调焦"),
)
MAX_FILTERS = 16
CAMERA_MODELS = {
    "ToupTek Astro ATR2600C": (
        {"sensor_type": "彩色", "sensor_width": 6224, "sensor_height": 4168,
         "pixel_size": 3.76, "bit_depth": "16 位", "cooler": True},
        "Sony IMX571 · 6224 × 4168 · 3.76 μm · 16-bit ADC · 支持制冷。增益、HCG/LCG、低噪声和 USB 参数以驱动回报为准。",
        "https://www.touptekastro.com/en-eu/collections/cooled-camera/products/atr2600c"),
    "ZWO ASI715MC": (
        {"sensor_type": "彩色", "sensor_width": 3864, "sensor_height": 2192,
         "pixel_size": 1.45, "bit_depth": "12 位", "cooler": False},
        "Sony IMX715 · 3864 × 2192 · 1.45 μm · 12-bit ADC · 无制冷。官方曝光范围为 32 μs 至 2000 s，传输位深以驱动回报为准。",
        "https://www.zwoastro.com/product/asi715mc/"),
}
MANUAL_ACTIONS = {
    "flat": (("打开平场板", "flat_open", ""), ("关闭平场板", "flat_close", "")),
    "camera": (("应用制冷目标", "cool", "temperature"), ("关闭制冷", "cooler_off", "")),
    "mount": (("解除停泊", "unpark", ""), ("停泊", "park", "")),
    "guide": (("开始导星", "guide", ""), ("停止导星", "stop_capture", "")),
    "frame": (("移动到此角度", "frame", "position_angle"),),
    "focus": (("移动到此位置", "focus", "position"),),
    "filter": (("切换到此槽位", "filter", "slot"),),
}

DEVICES = (
    Device("camera", "相机", "camera", (
        ("曝光默认", CAMERA_DEFAULTS + (
            P("timeout", "下载超时", 30, 1, 1200, " s"),
            P("readout_mode", "读出模式", ""),
        )),
        ("传感器", (
            P("sensor_type", "传感器类型", "自动", choices=("自动", "单色", "彩色")),
            P("sensor_width", "传感器宽度", 0, 0, 65535, " px", zero_text="未设置"),
            P("sensor_height", "传感器高度", 0, 0, 65535, " px", zero_text="未设置"),
            P("pixel_size", "像元尺寸", 0.0, 0, 100, " μm", zero_text="未设置"),
            P("bit_depth", "位深", "自动", choices=("自动", "8 位", "10 位", "12 位", "14 位", "16 位")),
            P("bayer", "拜耳阵列", "自动", choices=("自动", "RGGB", "BGGR", "GRBG", "GBRG")),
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
            P("guide_rate", "导星速率", .5, .1, 1, " × 恒星时"),
            P("settle", "转向后稳定", 5.0, 0, 300, " s"),
            P("no_sync", "居中时禁用坐标同步", False),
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
            P("calibration_step", "校准脉冲时长", 500, 1, 10000, " ms"),
            P("ra_aggression", "赤经修正强度", 70, 0, 100, " %"),
            P("dec_aggression", "赤纬修正强度", 70, 0, 100, " %"),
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
            P("step", "对焦步距", 50, 1, 10000, " 步"),
            P("af_exposure", "默认对焦曝光", 5.0, .01, 600, " s"),
            P("af_binning", "对焦像素合并", "1×1", choices=BINNING),
            P("initial_offset_steps", "初始偏移步数", 4, 2, 20),
            P("frames_per_point", "每个采样点帧数", 1, 1, 20),
            P("use_filter_offsets", "应用滤镜焦点偏移", False),
            P("pause_guiding", "对焦期间暂停导星", False),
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


def filter_presets(settings):
    if not settings.contains(device_key("filter") + "alias"):
        return []
    count = settings.value(device_key("filter") + "slot_count", 5, type=int)
    slots = settings.value(device_key("filter") + "filters", [], type=list)
    labels = [slot.get("name", "") if isinstance(slot, dict) else "" for slot in slots]
    labels.extend([""] * MAX_FILTERS)
    return [(index + 1, labels[index] or f"槽位 {index + 1}") for index in range(min(MAX_FILTERS, max(1, count)))]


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


class DeviceForm(QWidget):
    saved = pyqtSignal()
    command = pyqtSignal(str, object)

    def __init__(self, settings, device, model):
        super().__init__()
        self.settings = settings
        self.prefix = device_key(device.key)
        self.device = device
        self.controls = {}
        self.filter_slots = None
        layout = column(self, (22, 17, 22, 16), 12)
        layout.addWidget(label(device.name, 25, weight=QFont.Weight.Bold))
        hardware = panel()
        connection = column(hardware, (13, 11, 13, 11), 8)
        connection.addWidget(ConnectionRow(device, model))
        direct = row(spacing=6)
        self.manual = []
        self.running = False
        for caption, kind, key in MANUAL_ACTIONS[device.key]:
            action = button(caption)
            action.clicked.connect(lambda _, command=kind, field=key: self.send(command, field))
            direct.addWidget(action)
            self.manual.append(action)
        self.stop = button("取消操作")
        self.stop.clicked.connect(model.session.stop)
        direct.addWidget(self.stop)
        direct.addStretch()
        connection.addLayout(direct)
        self.activity = label("", 12, ACCENT)
        self.activity.setWordWrap(True)
        self.activity.hide()
        connection.addWidget(self.activity)
        if device.key == "mount":
            self.mount_panel = MountPanel(settings, model)
            self.mount_panel.jog_requested.connect(lambda direction: self.send_mount_jog(direction))
            connection.addWidget(self.mount_panel)
        layout.addWidget(hardware)

        sections = row(spacing=12)
        parameters = panel()
        editor = column(parameters, (14, 12, 14, 14), 11)
        self.alias = QLineEdit(settings.value(self.prefix + "alias", "", type=str))
        self.alias.setPlaceholderText(device.name)
        self.alias.setAccessibleName("设备别名")
        self.alias.setMaxLength(32)
        identity = form_layout()
        identity.addRow(label("设备别名"), self.alias)
        editor.addLayout(identity)
        if device.key == "camera":
            model_row = row(spacing=7)
            self.camera_model = ComboBox()
            self.camera_model.setAccessibleName("相机参考型号")
            self.camera_model.addItems(CAMERA_MODELS)
            model_row.addWidget(self.camera_model, 1)
            apply_model = button("套用型号参数")
            apply_model.clicked.connect(self.apply_camera_model)
            model_row.addWidget(apply_model)
            source = button("官方说明")
            source.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(CAMERA_MODELS[self.camera_model.currentText()][2])))
            model_row.addWidget(source)
            editor.addLayout(model_row)
            self.model_description = label("", 11, MUTED)
            self.model_description.setWordWrap(True)
            editor.addWidget(self.model_description)
            self.camera_model.currentTextChanged.connect(self.describe_model)
            self.describe_model()
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("设备参数分类")
        for title, group in device.sections:
            page = QWidget()
            page_layout = column(page, (2, 8, 2, 3), 0)
            fields = form_layout()
            self.controls.update(add_fields(fields, group, settings, self.prefix))
            page_layout.addLayout(fields)
            page_layout.addStretch()
            self.tabs.addTab(page, title)
        editor.addWidget(self.tabs)
        if device.key != "guide":
            self.hardware = HardwareProperties(device, model)
            self.tabs.addTab(self.hardware, "驱动参数")
        if device.key == "guide":
            self.guide_panel = GuidePanel(settings, model, self.controls)
            self.guide_panel.command.connect(self.send_guide)
            connection.addWidget(self.guide_panel)
        if device.key == "filter":
            self.add_filter_slots()

        actions = row(spacing=7)
        save = button("保存预设", kind="primary")
        save.clicked.connect(self.save)
        actions.addWidget(save)
        self.revert_button = button("恢复上次保存")
        self.revert_button.clicked.connect(self.revert)
        actions.addWidget(self.revert_button)
        actions.addStretch()
        editor.addLayout(actions)
        sections.addWidget(parameters, 3, Qt.AlignmentFlag.AlignTop)

        self.message = label("", 12, ACCENT)
        self.message.setWordWrap(True)
        editor.addWidget(self.message)
        layout.addLayout(sections)
        layout.addStretch()

        self.saved_values = self.values()
        self.has_preset = settings.contains(self.prefix + "alias")
        self.alias.textChanged.connect(self.update_status)
        for control in self.controls.values():
            watch(control, self.update_status)
        self.update_status()
        self.model = model
        model.changed.connect(self.update_actions)
        model.session.finished.connect(self.report)
        model.session.progress.connect(self.report)
        self.update_actions()

    def send(self, kind, field):
        value = field_value(self.controls[field]) if field else None
        self.running = True
        self.command.emit(kind, value)
        if self.model.session.operation is None:
            self.running = False

    def send_mount_jog(self, direction):
        self.running = True
        self.command.emit("mount_jog", direction)
        if self.model.session.operation is None:
            self.running = False

    def send_guide(self, kind, _value):
        self.send(kind, "")

    def describe_model(self):
        self.model_description.setText(CAMERA_MODELS[self.camera_model.currentText()][1])

    def apply_camera_model(self):
        values = CAMERA_MODELS[self.camera_model.currentText()][0]
        for key, value in values.items():
            set_value(self.controls[key], value)

    def report(self, message):
        if self.running:
            self.activity.setText(message)
            self.activity.show()

    def update_actions(self):
        idle = self.model.session.operation is None
        connected, _ = self.model.current(self.device.key)
        for action in self.manual:
            action.setEnabled(idle and connected and self.model.in_use(self.device.key))
        self.stop.setEnabled(self.running and not idle)
        if idle:
            self.running = False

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


class DeviceWorkspace(QWidget):
    preset_saved = pyqtSignal(str)
    settings_requested = pyqtSignal()
    command = pyqtSignal(str, object)

    def __init__(self, settings, model):
        super().__init__()
        layout = row(self)
        sidebar = QFrame()
        sidebar.setObjectName("deviceRail")
        sidebar.setFixedWidth(85)
        navigation = column(sidebar, (5, 11, 5, 8), 4)
        self.forms = QStackedWidget()
        self.forms.setAccessibleName("设备参数")
        layout.addWidget(sidebar)
        layout.addWidget(self.forms, 1)
        self.group = QButtonGroup(self)
        self.overview = EquipmentOverview(DEVICES, model)
        self.overview.settings_requested.connect(self.settings_requested)
        self.forms.addWidget(scrollable(self.overview))
        overview = navigation_button("连接", "equipment", "deviceNav")
        self.group.addButton(overview, 0)
        navigation.addWidget(overview)
        self.device_forms = {}
        for index, device in enumerate(DEVICES, 1):
            form = DeviceForm(settings, device, model)
            self.device_forms[device.key] = form
            form.command.connect(self.command)
            self.forms.addWidget(scrollable(form))
            item = navigation_button(device.name, device.glyph, "deviceNav")
            self.group.addButton(item, index)
            navigation.addWidget(item)
            self.update_tooltip(item, form)
            form.saved.connect(lambda b=item, f=form: self.on_save(b, f))
        navigation.addStretch()
        self.group.idToggled.connect(self.select)
        self.group.button(0).setChecked(True)

    def select(self, index, checked):
        if checked:
            self.forms.setCurrentIndex(index)

    def on_save(self, control, form):
        self.update_tooltip(control, form)
        self.preset_saved.emit(form.device.key)

    def update_tooltip(self, control, form):
        alias = form.saved_values["alias"]
        control.setToolTip(f"{form.device.name} · {alias}" if alias else form.device.name)
