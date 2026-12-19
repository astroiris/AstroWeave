from PyQt6.QtCore import QByteArray, QTimer
from PyQt6.QtGui import QFontDatabase, QKeySequence, QShortcut
from PyQt6.QtWidgets import QMainWindow

from . import VERSION
from .capture import CapturePage
from .ui import MUTED, STYLE, icon, label


class MainWindow(QMainWindow):
    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.closing_after_stop = False
        self.setWindowTitle("AstroWeave · 天文设备控制")
        self.setWindowIcon(icon("brand"))
        self.setMinimumSize(800, 560)
        area = self.screen().availableGeometry()
        self.resize(min(1220, area.width() - 32), min(758, area.height() - 46))
        installed_fonts = set(QFontDatabase.families())
        font = self.font()
        font.setFamilies([name for name in ("Inter", "Noto Sans CJK SC", "Microsoft YaHei UI")
                          if name in installed_fonts] or font.families())
        font.setPixelSize(13)
        self.setFont(font)
        self.setStyleSheet(STYLE)

        self.capture = CapturePage(settings)
        self.setCentralWidget(self.capture)
        quit_shortcut = QShortcut(QKeySequence.StandardKey.Quit, self)
        quit_shortcut.activated.connect(self.close)
        status = self.statusBar()
        status.setSizeGripEnabled(False)
        version = label(f"AstroWeave {VERSION}", 11, MUTED)
        version.setContentsMargins(0, 0, 8, 0)
        status.addPermanentWidget(version)
        self.capture.session.progress.connect(status.showMessage)
        self.capture.session.finished.connect(status.showMessage)
        self.capture.session.busy_changed.connect(self.close_when_stopped)
        self.capture.atlas_page.survey.session.busy_changed.connect(self.close_when_stopped)
        geometry = settings.value("control/window/geometry", QByteArray(), type=QByteArray)
        if geometry:
            self.restoreGeometry(geometry)

    def closeEvent(self, event):
        survey = self.capture.atlas_page.survey
        if self.capture.session.operation is not None or survey.session.operation is not None:
            event.ignore()
            self.closing_after_stop = True
            self.capture.session.stop()
            survey.close_resources()
            return
        self.settings.setValue("control/window/geometry", self.saveGeometry())
        self.settings.sync()
        survey.close_resources()
        self.capture.connections.guide_monitor.stop()
        self.capture.connections.stop_simulator(wait=True)
        super().closeEvent(event)

    def close_when_stopped(self, busy):
        if not busy and self.closing_after_stop:
            QTimer.singleShot(0, self.close)
