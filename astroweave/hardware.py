"""Read and apply the selected driver's own connection and imaging parameters."""

from copy import deepcopy
from math import isfinite

from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import QCheckBox, QDoubleSpinBox, QLineEdit, QWidget

from .connections import server_address
from .indi import IndiClient, Vector, gphoto_info, pixel_values
from .usb_camera import is_usb, request as usb_request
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
        self.gphoto = False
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
            if is_usb(name):
                times = usb_request("connect", cancel, name=name)["times"]
                values = {f"档位 {i+1}": f"{t:.8g} s" for i, t in enumerate(times)}
                return {"CCD_EXPOSURE": Vector("Text", values=values, label="机身快门时间",
                                               group="Windows USB", permission="ro")}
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
        sensor = vectors.get("CCD_INFO")
        self.gphoto = gphoto_info(sensor, vectors.get("CCD_FORCE_BLOB"))
        if self.gphoto and not pixel_values(sensor):
            previous = "CCD_INFO"
        with QSignalBlocker(self.properties):
            self.properties.clear()
            for key, vector in sorted(vectors.items(), key=lambda item: (item[1].group, item[1].label)):
                title = "像元尺寸 · CCD_INFO" if self.gphoto and key == "CCD_INFO" else f"{vector.group} · {vector.label}"
                self.properties.addItem(title, key)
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
        if self.gphoto and self.properties.currentData() == "CCD_INFO":
            self.render_pixels(vector)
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

    def render_pixels(self, vector):
        hint = label("请按机身规格填写像元尺寸。驱动会从首张照片读取分辨率和位深。", 12, MUTED)
        hint.setWordWrap(True)
        self.fields.addWidget(hint)
        values = pixel_values(vector)
        square = QCheckBox("方形像元，X 与 Y 相同")
        square.setChecked(values.get("CCD_PIXEL_SIZE_X") == values.get("CCD_PIXEL_SIZE_Y"))
        self.fields.addWidget(square)
        for axis in ("X", "Y"):
            key = "CCD_PIXEL_SIZE_" + axis
            field = QDoubleSpinBox()
            field.setDecimals(6)
            field.setRange(0, vector.bounds.get(key, (0, 1e6))[1])
            field.setPrefix(f"{axis}  ")
            field.setSuffix(" μm")
            field.setSpecialValueText("请输入像元尺寸")
            field.setAccessibleName(f"{axis} 方向像元尺寸（μm）")
            field.setValue(values.get(key, 0))
            self.fields.addWidget(field)
            self.controls[key] = field
        self.square_pixels = square
        self.controls["CCD_PIXEL_SIZE_Y"].setHidden(square.isChecked())
        square.toggled.connect(self.controls["CCD_PIXEL_SIZE_Y"].setHidden)

    def exclusive(self, current, checked):
        if checked:
            for key, control in self.controls.items():
                if key != current:
                    control.setChecked(False)

    def write(self):
        name, property_name = self.loaded_name, self.properties.currentData()
        vector = self.vectors.get(property_name)
        if not vector or vector.permission == "ro" or self.model.selections[self.device.key] != name:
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
        pixels = self.gphoto and property_name == "CCD_INFO"
        if pixels:
            if self.square_pixels.isChecked():
                values["CCD_PIXEL_SIZE_Y"] = values["CCD_PIXEL_SIZE_X"]
            values["CCD_PIXEL_SIZE"] = values["CCD_PIXEL_SIZE_X"]
            if not pixel_values(vector, values):
                self.status.setText("请填写驱动范围内的实际像元尺寸（μm）")
                return
        host, port = server_address(self.model.settings)
        def task(cancel, progress, _image):
            with IndiClient(host, port, cancel) as client:
                client.discover_equipment()
                if pixels:
                    client.set_gphoto_pixels(name, values)
                else:
                    client.command(name, property_name, values, seconds=30)
                progress("驱动已接受参数")
                return {key: deepcopy(item) for (owner, key), item in client.vectors.items()
                        if owner == name and key not in MANAGED and item.kind in ("Text", "Number", "Switch")}
        if self.model.session.start(task, lambda vectors: self.populate(name, vectors)):
            self.running = True
            self.status.setText("等待驱动应用参数…")
