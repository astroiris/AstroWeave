from collections import Counter

from PyQt6.QtCore import QByteArray, QSize, Qt
from PyQt6.QtGui import QFontDatabase, QKeySequence
from PyQt6.QtWidgets import QDockWidget, QMainWindow, QMessageBox, QToolBar, QWidget

from . import VERSION
from .iris import IrisPage, TOOLS
from .settings import SettingsDialog
from .ui import MUTED, STYLE, button, column, icon, label, row

LEFT = Qt.DockWidgetArea.LeftDockWidgetArea
RIGHT = Qt.DockWidgetArea.RightDockWidgetArea
TOP = Qt.DockWidgetArea.TopDockWidgetArea
BOTTOM = Qt.DockWidgetArea.BottomDockWidgetArea


class MainWindow(QMainWindow):
    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.setWindowTitle("AstroWeave — I.R.I.S.")
        self.setWindowIcon(icon("brand"))
        self.setMinimumSize(840, 560)
        available = self.screen().availableGeometry()
        self.resize(min(1330, available.width() - 32), min(840, available.height() - 46))
        installed_fonts = set(QFontDatabase.families())
        font = self.font()
        font.setFamilies([name for name in ("Inter", "Noto Sans CJK SC", "Microsoft YaHei UI")
                          if name in installed_fonts] or font.families())
        font.setPixelSize(13)
        self.setFont(font)
        self.setStyleSheet(STYLE)
        self.setDockOptions(QMainWindow.DockOption(0))

        self.iris = IrisPage(settings)
        self.setCentralWidget(self.iris)
        self.library_dock = self.add_panel("materials", "素材", self.iris.library_panel, LEFT)
        self.tools_dock = self.add_panel("processes", "处理工具", self.iris.process_panel, RIGHT)
        self.console_dock = self.add_panel("console", "处理日志", self.iris.console_panel, BOTTOM)
        self.panels = ((self.library_dock, LEFT, 213), (self.tools_dock, RIGHT, 321), (self.console_dock, BOTTOM, 140))
        self.console_dock.toggleViewAction().setShortcut(QKeySequence("F12"))
        self.iris.show_console.connect(self.reveal_console)
        self.setCorner(Qt.Corner.BottomLeftCorner, LEFT)
        self.setCorner(Qt.Corner.BottomRightCorner, RIGHT)

        self.build_menus()
        self.build_toolbar()
        status = self.statusBar()
        status.setSizeGripEnabled(False)
        self.iris.status.setContentsMargins(6, 0, 0, 0)
        status.addWidget(self.iris.status, 1)
        status.addPermanentWidget(self.iris.work_label)
        version = label(f"I.R.I.S.  /  {VERSION}", 11, MUTED)
        version.setContentsMargins(4, 0, 5, 0)
        status.addPermanentWidget(version)
        self.restoreGeometry(settings.value("window/geometry", QByteArray(), type=QByteArray))
        self.apply_layout(restore=True)

    def add_panel(self, name, title, content, area):
        dock = QDockWidget(title, self)
        dock.setObjectName(name)
        body = QWidget()
        layout = column(body)
        floating_bar = QWidget()
        controls = row(floating_bar, (6, 5, 6, 4))
        attach = button("停靠回主窗口", kind="primary")
        attach.clicked.connect(lambda: self.redock_panel(dock, area))
        controls.addWidget(attach)
        controls.addStretch()
        layout.addWidget(floating_bar)
        layout.addWidget(content, 1)
        floating_bar.hide()
        dock.topLevelChanged.connect(floating_bar.setVisible)
        dock.toggleViewAction().triggered.connect(
            lambda shown: self.redock_panel(dock, area) if shown and dock.isFloating() else None)
        dock.setWidget(body)
        self.addDockWidget(area, dock)
        return dock

    def build_menus(self):
        workspace = self.iris
        menu = self.menuBar()
        menu.setNativeMenuBar(False)
        file = menu.addMenu("文件(&F)")
        for action in (workspace.open_action, workspace.files_action, workspace.folder_action):
            file.addAction(action)
        file.addSeparator()
        file.addAction(workspace.work_action)
        file.addAction(workspace.output_action)
        file.addSeparator()
        preferences = file.addAction("设置…", self.show_settings)
        preferences.setShortcut(QKeySequence("Ctrl+,"))
        self.settings_action = preferences
        close_app = file.addAction("退出", self.close)
        close_app.setShortcut(QKeySequence.StandardKey.Quit)

        view = menu.addMenu("视图(&V)")
        for dock, _, _ in self.panels:
            view.addAction(dock.toggleViewAction())
        view.addSeparator()
        self.redock_action = view.addAction("停靠所有浮动面板", self.redock_floating_panels)
        self.redock_action.setEnabled(False)
        for dock, _, _ in self.panels:
            dock.topLevelChanged.connect(self.update_redock_action)
        view.addAction("恢复默认布局", self.reset_layout)

        process = menu.addMenu("处理(&P)")
        for index, title in enumerate(TOOLS):
            process.addAction(title, lambda _checked=False, key=index: self.show_tool(key))
        process.addSeparator()
        process.addAction(workspace.stop_action)

        self.window_menu = menu.addMenu("窗口(&W)")
        self.window_menu.aboutToShow.connect(self.refresh_window_menu)
        self.close_image_action = self.window_menu.addAction("关闭当前图像", self.close_current_image)
        self.close_image_action.setShortcuts([QKeySequence("Ctrl+W"), QKeySequence("Ctrl+F4")])
        self.addAction(self.close_image_action)
        self.next_image_action = self.window_menu.addAction("下一张图像", lambda: self.cycle_images(1))
        self.next_image_action.setShortcut(QKeySequence("Ctrl+Tab"))
        self.addAction(self.next_image_action)
        self.previous_image_action = self.window_menu.addAction("上一张图像", lambda: self.cycle_images(-1))
        self.previous_image_action.setShortcut(QKeySequence("Ctrl+Shift+Tab"))
        self.addAction(self.previous_image_action)
        self.image_separator = self.window_menu.addSeparator()
        workspace.image_count_changed.connect(self.update_image_actions)
        self.update_image_actions(workspace.images.count())

        help_menu = menu.addMenu("帮助(&H)")
        help_menu.addAction("素材目录结构", workspace.show_import_guide)
        help_menu.addAction("关于 AstroWeave", self.show_about)

    def build_toolbar(self):
        workspace = self.iris
        tools = QToolBar("主工具栏", self)
        tools.setObjectName("mainToolbar")
        tools.setMovable(False)
        tools.setFloatable(False)
        tools.setIconSize(QSize(16, 16))
        tools.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(tools)
        tools.addAction(workspace.open_action)
        tools.addSeparator()
        tools.addAction(workspace.files_action)
        tools.addAction(workspace.folder_action)
        tools.addWidget(workspace.kind)
        tools.addSeparator()
        tools.addAction(workspace.work_action)
        tools.addSeparator()
        tools.addAction(workspace.stop_action)
        tools.addAction(self.settings_action)
        self.settings_action.setIcon(icon("settings"))

    def show_tool(self, index):
        self.reveal_panel(self.tools_dock, RIGHT)
        self.iris.show_process(index)

    def reveal_console(self):
        self.reveal_panel(self.console_dock, BOTTOM)

    def reveal_panel(self, dock, default_area):
        if dock.isHidden() and dock.isFloating():
            self.redock_panel(dock, default_area)
        else:
            dock.show()
            dock.raise_()

    def redock_panel(self, dock, default_area):
        last_area = self.dockWidgetArea(dock)
        dock.setFloating(False)
        if self.dockWidgetArea(dock) == Qt.DockWidgetArea.NoDockWidgetArea:
            self.addDockWidget(last_area or default_area, dock)
        dock.show()
        dock.raise_()

    def update_redock_action(self):
        self.redock_action.setEnabled(any(dock.isFloating() for dock, _, _ in self.panels))

    def redock_floating_panels(self):
        for dock, default_area, _ in self.panels:
            if dock.isFloating():
                self.redock_panel(dock, default_area)

    def refresh_window_menu(self):
        tabs = self.iris.images
        for action in self.window_menu.actions():
            if action.property("imageTab"):
                self.window_menu.removeAction(action)
                action.deleteLater()
        count = tabs.count()
        self.image_separator.setVisible(bool(count))
        names = Counter(tabs.tabText(index) for index in range(count))
        for index in range(count):
            widget = tabs.widget(index)
            name = tabs.tabText(index)
            if names[name] > 1:
                name = f"{name} · {widget.path.parent.name.replace('&', '&&')}"
            action = self.window_menu.addAction(name, lambda _checked=False, target=widget: tabs.setCurrentWidget(target))
            action.setProperty("imageTab", True)
            action.setCheckable(True)
            action.setChecked(index == tabs.currentIndex())

    def update_image_actions(self, count):
        self.close_image_action.setEnabled(count > 0)
        self.next_image_action.setEnabled(count > 1)
        self.previous_image_action.setEnabled(count > 1)

    def close_current_image(self):
        self.iris.close_image(self.iris.images.currentIndex())

    def cycle_images(self, offset):
        tabs = self.iris.images
        if tabs.count() > 1:
            tabs.setCurrentIndex((tabs.currentIndex() + offset) % tabs.count())

    def reset_layout(self):
        self.apply_layout(restore=False)

    def apply_layout(self, restore):
        widths, heights = {}, {}
        for dock, default_area, default_size in self.panels:
            key = f"window/panels/{dock.objectName()}"
            area = default_area
            size = default_size
            visible = True
            floating = False
            if restore:
                saved_area = self.settings.value(f"{key}/area", area.value, type=int)
                area = next((location for location in (LEFT, RIGHT, TOP, BOTTOM) if location.value == saved_area),
                            default_area)
                size = self.settings.value(f"{key}/size", default_size, type=int)
                visible = self.settings.value(f"{key}/visible", True, type=bool)
                floating = visible and self.settings.value(f"{key}/floating", False, type=bool)

            if dock.isFloating():
                dock.setFloating(False)
            if self.dockWidgetArea(dock) != area:
                self.addDockWidget(area, dock)
            if floating:
                dock.setFloating(True)
                dock.restoreGeometry(self.settings.value(f"{key}/geometry", QByteArray(), type=QByteArray))
            dock.setVisible(visible)
            if visible and not floating:
                sizes = widths if area in (LEFT, RIGHT) else heights
                sizes[dock] = max(1, size)

        if widths:
            self.resizeDocks(list(widths), list(widths.values()), Qt.Orientation.Horizontal)
        if heights:
            self.resizeDocks(list(heights), list(heights.values()), Qt.Orientation.Vertical)

    def show_settings(self):
        SettingsDialog(self.settings, self).exec()

    def show_about(self):
        QMessageBox.about(self, "关于 AstroWeave",
                          f"AstroWeave {VERSION}\nI.R.I.S. · Image Reduction and Integration System")

    def closeEvent(self, event):
        self.iris.stop_processing()
        self.settings.setValue("window/geometry", self.saveGeometry())
        for dock, default_area, _ in self.panels:
            key = f"window/panels/{dock.objectName()}"
            area = self.dockWidgetArea(dock)
            if area == Qt.DockWidgetArea.NoDockWidgetArea:
                area = default_area
            self.settings.setValue(f"{key}/area", area.value)
            visible = not dock.isHidden()
            floating = visible and dock.isFloating()
            self.settings.setValue(f"{key}/visible", visible)
            self.settings.setValue(f"{key}/floating", floating)
            if floating:
                self.settings.setValue(f"{key}/geometry", dock.saveGeometry())
            elif visible:
                self.settings.setValue(f"{key}/size", dock.width() if area in (LEFT, RIGHT) else dock.height())
        self.settings.sync()
        super().closeEvent(event)
