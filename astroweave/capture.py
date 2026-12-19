from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QCompleter, QLineEdit, QTabWidget, QWidget,
)

from .devices import DeviceWorkspace
from .sky import SkyAtlas
from .ui import MUTED, button, column, label, panel, row

class CapturePage(QWidget):
    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        layout = column(self, (32, 22, 32, 22), 15)
        heading = row()
        title = column(None, spacing=4)
        title.addWidget(label("天文设备控制", 28, weight=QFont.Weight.Bold))
        heading.addLayout(title)
        heading.addStretch()
        layout.addLayout(heading)

        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("设备控制工作区")
        self.devices = DeviceWorkspace(settings)
        self.tabs.addTab(self.devices, "设备")
        self.tabs.addTab(self.build_atlas(), "星图")
        layout.addWidget(self.tabs, 1)

    def build_atlas(self):
        frame = panel()
        layout = column(frame, (1, 1, 1, 1))
        toolbar = row(margins=(13, 10, 13, 10), spacing=7)
        toolbar.addWidget(label("星图", 15, weight=QFont.Weight.Bold))
        self.atlas = SkyAtlas()
        self.query = QLineEdit()
        self.query.setPlaceholderText("恒星 / 星座 / HIP 编号")
        self.query.setAccessibleName("搜索星图")
        self.query.setMinimumWidth(155)
        self.query.setMaximumWidth(290)
        completer = QCompleter(list(self.atlas.targets), self.query)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setMaxVisibleItems(8)
        self.query.setCompleter(completer)
        completer.activated.connect(self.find_target)
        self.query.returnPressed.connect(self.find_target)
        self.target_lookup = {key.casefold(): value for key, value in self.atlas.targets.items()}
        locate = button("定位")
        locate.clicked.connect(self.find_target)
        toolbar.addSpacing(8)
        toolbar.addWidget(self.query)
        toolbar.addWidget(locate)
        toolbar.addStretch()
        for text, name, action in (
            ("−", "缩小", lambda: self.atlas.zoom(1.2)),
            ("+", "放大", lambda: self.atlas.zoom(1 / 1.2)),
            ("复位", "重置星图视场", self.reset),
        ):
            control = button(text)
            control.setAccessibleName(name)
            control.setToolTip(name)
            control.clicked.connect(action)
            toolbar.addWidget(control)
        layout.addLayout(toolbar)
        layout.addWidget(self.atlas, 1)
        status = row(margins=(13, 9, 13, 9), spacing=10)
        self.position = label("", 12, MUTED)
        self.field = label("", 12, MUTED)
        self.hint = label("拖动平移 · 滚轮缩放", 11, MUTED)
        status.addWidget(self.position)
        status.addWidget(self.field)
        status.addStretch()
        status.addWidget(self.hint)
        layout.addLayout(status)
        self.atlas.view_changed.connect(self.update_view)
        self.atlas.refresh()
        self.apply_settings()
        return frame

    def apply_settings(self):
        self.atlas.show_grid = self.settings.value("atlas/grid", True, type=bool)
        self.atlas.show_lines = self.settings.value("atlas/lines", True, type=bool)
        self.atlas.update()

    def update_view(self, position, field):
        self.position.setText(position)
        self.field.setText(field)

    def find_target(self, text=None):
        raw = text if isinstance(text, str) else self.query.text()
        name = " ".join(raw.strip().casefold().split())
        if name.startswith("hip"):
            name = f"hip {name[3:].strip()}"
        elif name.isdecimal():
            name = f"hip {name}"
        target = self.target_lookup.get(name)
        if target:
            self.atlas.center_on(target)
            self.hint.setText(f"已定位 {target[0]}")
        elif name:
            self.hint.setText("未找到目标")

    def reset(self):
        self.atlas.reset()
        self.query.clear()
        self.hint.setText("拖动平移 · 滚轮缩放")

