"""Read and apply the selected driver's own connection and imaging parameters."""

from copy import deepcopy
from math import isfinite

from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import QCheckBox, QDoubleSpinBox, QLineEdit, QWidget

from .connections import server_address
from .indi import IndiClient
from .ui import ACCENT, MUTED, ComboBox, button, column, label, row

MANAGED = {"CONNECTION", "CCD_EXPOSURE", "CCD_ABORT_EXPOSURE", "EQUATORIAL_EOD_COORD",
           "TELESCOPE_PARK", "ABS_FOCUS_POSITION", "ABS_ROTATOR_ANGLE", "FILTER_SLOT", "CAP_PARK", "CAP_ABORT",
           "FLAT_LIGHT_CONTROL",
           "TELESCOPE_MOTION_NS", "TELESCOPE_MOTION_WE", "TELESCOPE_ABORT_MOTION"}


class HardwareProperties(QWidget):
    def __init__(self, device, model):
        super().__init__()
        self.device, self.model = device, model
        self.vectors = {}
        self.controls = {}
        self.loaded_name = ""
        layout = column(self, (3, 8, 3, 5), 8)
        toolbar = row(spacing=7)
        self.refresh = button("读取驱动参数")
        self.refresh.clicked.connect(self.read)
        toolbar.addWidget(self.refresh)
        self.properties = ComboBox()
        self.properties.setAccessibleName("驱动参数分组")
        self.properties.currentIndexChanged.connect(self.render)
        toolbar.addWidget(self.properties, 1)
        layout.addLayout(toolbar)
        self.hint = label("读取已选驱动提供的参数。连接前可设置串口、波特率或网络地址，连接后可读取相机 ROI、增益、偏置与读出选项。", 11, MUTED)
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.editor = QWidget()
        self.fields = column(self.editor, spacing=6)
        layout.addWidget(self.editor)
        self.apply = button("应用到硬件", kind="primary")
        self.apply.clicked.connect(self.write)
        layout.addWidget(self.apply)
        self.status = label("", 12, ACCENT)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch()
        self.running = False
        model.changed.connect(self.update_actions)
        model.session.finished.connect(self.report)
        self.update_actions()

    def update_actions(self):
        idle = self.model.session.operation is None
        selected = self.model.selections[self.device.key]
        self.refresh.setEnabled(idle and bool(selected))
        self.apply.setEnabled(idle and bool(self.controls) and selected == self.loaded_name)
        self.properties.setEnabled(idle)
        self.editor.setEnabled(idle)
        if self.loaded_name and selected != self.loaded_name:
            self.status.setText("设备已切换，请重新读取参数")
        if idle:
            self.running = False

    def report(self, message):
        if self.running:
            self.status.setText(message)

    def read(self):
        host, port = server_address(self.model.settings)
        name = self.model.selections[self.device.key]
        if not name:
            return
        def task(cancel, _progress, _image):
            with IndiClient(host, port, cancel) as client:
                client.discover_equipment()
                return {key: deepcopy(vector) for (owner, key), vector in client.vectors.items()
                        if owner == name and key not in MANAGED and vector.kind in ("Text", "Number", "Switch")}
        if self.model.session.start(task, lambda vectors: self.populate(name, vectors)):
            self.running = True
            self.status.setText("正在读取驱动参数…")

    def populate(self, name, vectors):
        self.loaded_name, self.vectors = name, vectors
        previous = self.properties.currentData()
        with QSignalBlocker(self.properties):
            self.properties.clear()
            for key, vector in sorted(vectors.items(), key=lambda item: (item[1].group, item[1].label)):
                self.properties.addItem(f"{vector.group} · {vector.label}", key)
            self.properties.setCurrentIndex(max(0, self.properties.findData(previous)))
        self.render()
        self.status.setText(f"{name} · {len(vectors)} 组参数")

    def render(self):
        while self.fields.count():
            item = self.fields.takeAt(0)
            item.widget().deleteLater()
        self.controls.clear()
        vector = self.vectors.get(self.properties.currentData())
        if vector is None:
            self.update_actions()
            return
        readonly = vector.permission == "ro"
        for key, value in vector.values.items():
            self.fields.addWidget(label(vector.labels.get(key, key), 12))
            if readonly:
                control = label(value, 12, MUTED)
            elif vector.kind == "Number":
                control = QDoubleSpinBox()
                control.setDecimals(6)
                low, high = vector.bounds.get(key, (-1e12, 1e12))
                control.setRange(max(-1e12, low), min(1e12, high))
                try:
                    control.setValue(float(value))
                except ValueError:
                    control.setValue(0)
                control.setToolTip(f"{key} · {low:g} … {high:g}")
            elif vector.kind == "Switch":
                control = QCheckBox("开启")
                control.setChecked(value == "On")
                if vector.rule in ("OneOfMany", "AtMostOne"):
                    control.clicked.connect(lambda checked, current=key: self.exclusive(current, checked))
            else:
                control = QLineEdit(value)
                control.setMaxLength(512)
            control.setAccessibleName(vector.labels.get(key, key))
            self.fields.addWidget(control)
            if not readonly:
                self.controls[key] = control
        self.update_actions()

    def exclusive(self, current, checked):
        if checked:
            for key, control in self.controls.items():
                if key != current:
                    control.setChecked(False)

    def write(self):
        name, property_name = self.loaded_name, self.properties.currentData()
        vector = self.vectors.get(property_name)
        if not vector or self.model.selections[self.device.key] != name:
            return
        values = {}
        for key, control in self.controls.items():
            if vector.kind == "Number":
                values[key] = control.value()
                if not isfinite(values[key]):
                    return
            elif vector.kind == "Switch":
                values[key] = "On" if control.isChecked() else "Off"
            else:
                values[key] = control.text().strip()
        if vector.rule == "OneOfMany" and sum(value == "On" for value in values.values()) != 1:
            self.status.setText("请选择一个选项")
            return
        host, port = server_address(self.model.settings)
        def task(cancel, progress, _image):
            with IndiClient(host, port, cancel) as client:
                client.discover_equipment()
                client.command(name, property_name, values, seconds=30)
                progress("驱动已接受参数")
                return {key: deepcopy(item) for (owner, key), item in client.vectors.items()
                        if owner == name and key not in MANAGED and item.kind in ("Text", "Number", "Switch")}
        if self.model.session.start(task, lambda vectors: self.populate(name, vectors)):
            self.running = True
            self.status.setText("等待驱动应用参数…")
