from PyQt6.QtCore import QByteArray
from PyQt6.QtGui import QFontDatabase, QKeySequence
from PyQt6.QtWidgets import QMainWindow

from . import VERSION
from .capture import CapturePage
from .ui import MUTED, STYLE, icon, label


class MainWindow(QMainWindow):
    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.setWindowTitle("AstroWeave · 天文设备控制")
        self.setWindowIcon(icon("brand"))
        self.setMinimumSize(800, 560)
        area = self.screen().availableGeometry()
        self.resize(min(1120, area.width() - 32), min(740, area.height() - 46))
        installed_fonts = set(QFontDatabase.families())
        font = self.font()
        font.setFamilies([name for name in ("Inter", "Noto Sans CJK SC", "Microsoft YaHei UI")
                          if name in installed_fonts] or font.families())
        font.setPixelSize(13)
        self.setFont(font)
        self.setStyleSheet(STYLE)

        self.capture = CapturePage(settings)
        self.setCentralWidget(self.capture)
        self.build_menu()
        status = self.statusBar()
        status.setSizeGripEnabled(False)
        status.addPermanentWidget(label(f"AstroWeave {VERSION}", 11, MUTED))
        geometry = settings.value("control/window/geometry", QByteArray(), type=QByteArray)
        if geometry:
            self.restoreGeometry(geometry)

    def build_menu(self):
        menu = self.menuBar()
        menu.setNativeMenuBar(False)
        file_menu = menu.addMenu("文件")
        quit_action = file_menu.addAction("退出")
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self.close)
        viewing = menu.addMenu("视图")
        for index in range(self.capture.tabs.count()):
            action = viewing.addAction(self.capture.tabs.tabText(index))
            action.triggered.connect(lambda _, i=index: self.capture.tabs.setCurrentIndex(i))
        viewing.addSeparator()
        for title, key in (("显示赤道网格", "atlas/grid"), ("显示星座连线", "atlas/lines")):
            action = viewing.addAction(title)
            action.setCheckable(True)
            action.setChecked(self.settings.value(key, True, type=bool))
            action.toggled.connect(lambda checked, option=key: self.set_atlas_option(option, checked))

    def set_atlas_option(self, key, enabled):
        self.settings.setValue(key, enabled)
        self.capture.apply_settings()

    def closeEvent(self, event):
        self.settings.setValue("control/window/geometry", self.saveGeometry())
        self.settings.sync()
        super().closeEvent(event)
