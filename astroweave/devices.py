"""Live equipment commands and connection status."""

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QButtonGroup, QFrame, QGridLayout, QStackedWidget, QTabWidget, QWidget

from .connections import ConnectionRow, EquipmentOverview
from .focus_panel import FocusPanel
from .guiding import GuidePanel
from .hardware import HardwareProperties
from .mount import MountPanel
from .parameters import field_value, make_control, set_value
from .presets import DEVICES, device_key, filter_presets
from .usb_camera import is_usb
from .ui import ACCENT, button, column, label, navigation_button, panel, row, scrollable


ACTIONS = {
    "flat": (("开盖", "flat_open"), ("合盖", "flat_close"), ("开灯", "light_on"), ("关灯", "light_off")),
    "camera": (("设定制冷温度", "cool"), ("关闭制冷", "cooler_off")),
    "mount": (("解除停泊", "unpark"), ("停泊", "park")),
    "guide": (("开始导星", "guide"), ("停止导星", "stop_capture")),
    "frame": (("转到目标角度", "frame"),),
    "focus": (("移动到目标位置", "focus"),),
    "filter": (),
}
TARGETS = {"cool": "temperature", "frame": "position_angle", "focus": "position"}


class DeviceControl(QWidget):
    command = pyqtSignal(str, object)
    defaults_requested = pyqtSignal(str)
    preview_requested = pyqtSignal()

    def __init__(self, settings, device, model):
        super().__init__()
        self.settings, self.device, self.model = settings, device, model
        self.running = False
        self.actions = {}
        self.targets = {}
        self.target_defaults = {}
        self.slots = {}
        self.slot_labels = ()
        layout = column(self, (22, 17, 22, 16), 12)
        heading = row(spacing=7)
        heading.addWidget(label(device.name, 25, weight=QFont.Weight.Bold))
        heading.addStretch()
        defaults = button("设备默认值", "settings")
        defaults.clicked.connect(lambda: self.defaults_requested.emit(device.key))
        heading.addWidget(defaults)
        layout.addLayout(heading)
        layout.addWidget(ConnectionRow(device, model))

        controls = panel()
        body = column(controls, (14, 12, 14, 12), 10)
        self.tabs = QTabWidget()
        operating = QWidget()
        main = column(operating, (8, 10, 8, 6), 9)
        self.tabs.addTab(operating, "设备操控")
        actions = row(spacing=7)
        self.target_labels = {}
        parameters = {p.key: p for _, group in device.sections for p in group}
        for caption, kind in ACTIONS[device.key]:
            key = TARGETS.get(kind)
            if key:
                parameter = parameters[key]
                control = make_control(parameter, parameter.default)
                self.targets[key] = control
                self.target_labels[key] = label(parameter.name)
                actions.addWidget(self.target_labels[key])
                actions.addWidget(control)
            action = button(caption)
            action.clicked.connect(lambda checked=False, k=kind: self.send_action(k))
            actions.addWidget(action)
            self.actions[kind] = action
        if device.key == "camera":
            preview = button("单张预览")
            preview.clicked.connect(self.preview_requested)
            actions.addWidget(preview)
        if device.key == "filter":
            self.grid = QGridLayout()
            self.grid.setSpacing(7)
            main.addWidget(label("切换滤镜", 16, weight=QFont.Weight.DemiBold))
            main.addLayout(self.grid)
        self.stop = button("取消操作")
        self.stop.clicked.connect(model.session.stop)
        actions.addWidget(self.stop)
        actions.addStretch()
        main.addLayout(actions)
        self.activity = label("", 13, ACCENT)
        self.activity.setWordWrap(True)
        self.activity.hide()
        main.addWidget(self.activity)

        if device.key == "guide":
            self.guide_panel = GuidePanel(settings, model)
            self.guide_panel.command.connect(self.send)
            main.addWidget(self.guide_panel)
        elif device.key == "mount":
            self.mount_panel = MountPanel(settings, model)
            self.mount_panel.jog_requested.connect(lambda direction: self.send("mount_jog", direction))
            main.addWidget(self.mount_panel)
        elif device.key == "focus":
            self.tabs.setTabText(0, "手动调焦")
            self.autofocus = FocusPanel(model)
            self.tabs.addTab(self.autofocus, "自动对焦")
            self.tabs.setCurrentWidget(self.autofocus)
        main.addStretch()
        if device.key != "guide":
            self.hardware = HardwareProperties(device, model)
            self.tabs.addTab(self.hardware, "驱动参数")
        body.addWidget(self.tabs)
        layout.addWidget(controls)
        layout.addStretch()
        model.changed.connect(self.refresh)
        model.session.progress.connect(self.report)
        model.session.finished.connect(self.report)
        self.refresh()

    def load_targets(self):
        for key, control in self.targets.items():
            parameter = next(p for _, group in self.device.sections for p in group if p.key == key)
            value = self.settings.value(device_key(self.device.key) + key, parameter.default,
                                        type=type(parameter.default))
            if key not in self.target_defaults or field_value(control) == self.target_defaults[key]:
                set_value(control, value)
            self.target_defaults[key] = value
        self.refresh()

    def refresh_slots(self, equipment, ready):
        slots = filter_presets(self.settings, equipment.filter_slots if equipment else ())
        if not slots:
            slots = [(i, f"槽位 {i}") for i in range(1, 6)]
        if tuple(slots) != self.slot_labels:
            while self.grid.count():
                widget = self.grid.takeAt(0).widget()
                widget.hide()
                widget.deleteLater()
            self.slots.clear()
            for index, (slot, name) in enumerate(slots):
                action = button("")
                action.setAccessibleName(f"切换至槽位 {slot} · {name}")
                action.clicked.connect(lambda checked=False, i=slot: self.send("filter", i))
                self.grid.addWidget(action, index // 4, index % 4)
                self.slots[slot] = action
            self.slot_labels = tuple(slots)
        for slot, name in slots:
            current = equipment and equipment.connected and slot == equipment.current_slot
            caption = name if name == f"槽位 {slot}" else f"{slot} · {name}"
            self.slots[slot].setText(("当前 · " if current else "") + caption)
            self.slots[slot].setEnabled(ready)

    def refresh(self):
        idle = self.model.session.operation is None
        role = self.device.key
        connected = self.model.current(role)[0]
        ready = idle and connected and self.model.in_use(role)
        equipment = self.model.equipment.get(self.model.selections[role])
        direct_camera = role == "camera" and is_usb(self.model.selections[role])
        for kind, action in self.actions.items():
            supported = role != "flat" or not connected or bool(equipment and kind in equipment.flat_actions)
            supported = supported and not direct_camera
            action.setVisible(supported)
            action.setEnabled(ready and supported)
        for key, control in self.targets.items():
            self.target_labels[key].setVisible(not direct_camera)
            control.setVisible(not direct_camera)
            control.setEnabled(idle and not direct_camera)
        if role == "filter":
            self.refresh_slots(equipment, ready)
        self.stop.setEnabled(self.running and not idle)
        if idle:
            self.running = False

    def send_action(self, kind):
        key = TARGETS.get(kind)
        self.send(kind, field_value(self.targets[key]) if key else None)

    def send(self, kind, value):
        if self.model.session.operation is not None:
            return
        self.running = True
        self.command.emit(kind, value)
        if self.model.session.operation is None:
            self.running = False

    def report(self, text):
        if self.running:
            self.activity.setText(text)
            self.activity.show()


class DeviceWorkspace(QWidget):
    defaults_requested = pyqtSignal(str)
    preview_requested = pyqtSignal()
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
        self.forms.setAccessibleName("设备操控")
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
            form = DeviceControl(settings, device, model)
            self.device_forms[device.key] = form
            form.command.connect(self.command)
            self.forms.addWidget(scrollable(form))
            item = navigation_button(device.name, device.glyph, "deviceNav")
            self.group.addButton(item, index)
            navigation.addWidget(item)
            form.defaults_requested.connect(self.defaults_requested)
            form.preview_requested.connect(self.preview_requested)
            self.refresh_defaults(device.key)
        navigation.addStretch()
        self.group.idToggled.connect(self.select)
        self.group.button(0).setChecked(True)

    def select(self, index, checked):
        if checked:
            self.forms.setCurrentIndex(index)

    def refresh_defaults(self, key):
        form = self.device_forms[key]
        form.load_targets()
        index = next(i for i, device in enumerate(DEVICES, 1) if device.key == key)
        alias = form.settings.value(device_key(key) + "alias", "", type=str)
        name = form.device.name
        self.group.button(index).setToolTip(f"{name} · {alias}" if alias else name)
