from PyQt6.QtCore import QByteArray, QTimer
from PyQt6.QtGui import QFontDatabase, QKeySequence, QShortcut
from PyQt6.QtWidgets import QDialog, QMainWindow

from . import VERSION, portable_settings
from .capture import CapturePage
from .catalogue_dialog import CatalogueDialog
from .plan_dialog import PlanDialog
from .presets import DEVICES, camera_display_name
from .connections import server_address
from .ui import MUTED, apply_theme, button, icon, label


class MainWindow(QMainWindow):
    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.closing_after_stop = False
        self.closing_dialog = None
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

        self.capture = CapturePage(settings)
        self.setCentralWidget(self.capture)
        quit_shortcut = QShortcut(QKeySequence.StandardKey.Quit, self)
        quit_shortcut.activated.connect(self.close)
        status = self.statusBar()
        invalid = getattr(settings, "invalid", ())
        if invalid:
            status.showMessage("配置值无效，请在设置中重新保存 · " + "、".join(sorted(invalid)))
        status.setSizeGripEnabled(False)
        build = " · 便携版" if portable_settings() else ""
        version = label(f"AstroWeave {VERSION}{build}", 11, MUTED)
        version.setContentsMargins(0, 0, 8, 0)
        self.sequence_status = button("", kind="chartTool")
        self.sequence_status.setToolTip("查看正在执行的拍摄计划")
        self.sequence_status.clicked.connect(self.open_sequence)
        status.addPermanentWidget(self.sequence_status)
        self.sequence_status.hide()
        self.capture.imaging.sequence.activity_changed.connect(self.show_sequence_status)
        self.equipment_status = button("", "equipment", "chartTool")
        self.equipment_status.setAccessibleName("查看设备连接状态")
        self.equipment_status.clicked.connect(self.open_connections)
        status.addPermanentWidget(self.equipment_status)
        self.exit_button = button("退出", kind="chartTool")
        self.exit_button.setToolTip("退出 AstroWeave（Ctrl+Q）")
        self.exit_button.clicked.connect(self.close)
        status.addPermanentWidget(self.exit_button)
        self.capture.connections.changed.connect(self.refresh_connections)
        self.refresh_connections()
        status.addPermanentWidget(version)
        self.capture.session.progress.connect(status.showMessage)
        self.capture.session.finished.connect(status.showMessage)
        self.capture.connections.status.connect(status.showMessage)
        self.capture.session.busy_changed.connect(self.close_when_stopped)
        self.capture.connections.guide_tuner.session.busy_changed.connect(self.close_when_stopped)
        self.capture.atlas_page.survey.session.busy_changed.connect(self.close_when_stopped)
        self.capture.options.theme_changed.connect(lambda theme: apply_theme(self, theme))
        apply_theme(self, self.capture.options.theme.currentData())
        geometry = settings.value("control/window/geometry", QByteArray(), type=QByteArray)
        if geometry:
            self.restoreGeometry(geometry)

    def refresh_connections(self):
        model = self.capture.connections
        host, port = server_address(self.settings)
        configured = [device for device in DEVICES if model.in_use(device.key)]
        connected = [device for device in configured if model.current(device.key)[0]]
        self.equipment_status.setText(f"设备 {len(connected)}/{len(configured)} 已连接" if configured else "选择设备")
        details = [f"INDI {host}:{port} · 最近读取的连接状态"]
        for device in configured:
            name = model.selections[device.key]
            if device.key == "camera":
                name = camera_display_name(name)
            state = "已连接" if device in connected else "未确认连接"
            details.append(f"{device.name} · {name} · {state}")
        self.equipment_status.setToolTip("\n".join(details))

    def open_connections(self):
        self.capture.devices.group.button(0).setChecked(True)
        self.capture.navigation.button(0).setChecked(True)

    def show_sequence_status(self, text):
        self.sequence_status.setText(text)
        self.sequence_status.setVisible(bool(text))

    def open_sequence(self):
        self.capture.imaging.tabs.setCurrentWidget(self.capture.imaging.sequence)
        self.capture.navigation.button(2).setChecked(True)

    def closeEvent(self, event):
        catalog = self.capture.options.drivers.catalog
        if catalog.installing:
            event.ignore()
            self.statusBar().showMessage("组件正在安装，请等待安装结束")
            catalog.raise_()
            return
        # A desktop can close the owner directly, bypassing the modal window's
        # close event. Keep its event loop alive until its worker has stopped.
        if self.closing_dialog is not None:
            event.ignore()
            return
        for dialog in self.findChildren(QDialog):
            if not isinstance(dialog, (PlanDialog, CatalogueDialog)):
                continue
            if not dialog.isVisible() and dialog.session.operation is None:
                continue
            event.ignore()
            if any(child.isVisible() for child in dialog.findChildren(QDialog)):
                self.statusBar().showMessage("请先关闭当前对话框")
                return
            self.closing_dialog = dialog
            dialog.finished.connect(self.close_after_dialog)
            self.statusBar().showMessage("正在关闭" + dialog.windowTitle() + "…")
            dialog.reject()
            return
        survey = self.capture.atlas_page.survey
        tuner = self.capture.connections.guide_tuner
        if any(session.operation is not None for session in (self.capture.session, survey.session, tuner.session)):
            event.ignore()
            self.closing_after_stop = True
            self.capture.session.stop()
            tuner.release()
            survey.close_resources()
            self.statusBar().showMessage("正在停止任务，完成后退出")
            return
        self.settings.setValue("control/window/geometry", self.saveGeometry())
        self.settings.sync()
        survey.close_resources()
        self.capture.connections.guide_monitor.stop()
        self.capture.connections.stop_simulator(wait=True)
        super().closeEvent(event)

    def close_after_dialog(self, _result):
        self.closing_dialog = None
        QTimer.singleShot(0, self.close)

    def close_when_stopped(self, busy):
        if not busy and self.closing_after_stop:
            QTimer.singleShot(0, self.close)
