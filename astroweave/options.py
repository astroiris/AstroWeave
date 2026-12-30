"""Stored device connections, file output, and atlas display preferences."""

from datetime import datetime
from pathlib import Path
from shutil import disk_usage

from PyQt6.QtCore import QSettings, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QFont
from PyQt6.QtWidgets import QCheckBox, QFileDialog, QLineEdit, QTabWidget, QWidget

from .presets import DevicePresets, filter_presets
from .exposure import DEFAULT_PATTERN, FORMATS, PREFIX, filename_preview
from .site import SITE_FIELDS, read_mount_site
from .catalogue_dialog import CatalogueDialog
from .catalogues import installed
from .sky import REFERENCE_PLANES
from .components import DriverOptions
from .parameters import Parameter as P, add_fields, field_value, form_layout, set_value, watch
from .ui import ACCENT, MUTED, THEMES, ComboBox, button, column, label, panel, row, scrollable

FILE_FIELDS = (
    P("save_images", "保存序列图像", True),
    P("save_preview", "保存单张预览", False),
    P("format", "图像格式", "FITS", choices=tuple(FORMATS)),
    P("pattern", "命名模板", DEFAULT_PATTERN),
)


def output_settings(settings):
    values = {field.key: settings.value(PREFIX + field.key, field.default, type=type(field.default))
              for field in FILE_FIELDS}
    values["directory"] = settings.value(PREFIX + "directory", "", type=str).strip()
    return values


class FileOptions(QWidget):
    def __init__(self, settings, current_exposure):
        super().__init__()
        self.settings, self.current_exposure = settings, current_exposure
        layout = column(self, (13, 12, 13, 14), 10)
        fields = form_layout()
        self.controls = add_fields(fields, FILE_FIELDS, settings, PREFIX)
        layout.addLayout(fields)
        destination = row(spacing=7)
        self.directory = QLineEdit(settings.value(PREFIX + "directory", "", type=str))
        self.directory.setAccessibleName("拍摄保存目录")
        self.directory.setPlaceholderText("选择保存目录")
        browse = button("浏览")
        browse.clicked.connect(self.choose_directory)
        destination.addWidget(self.directory, 1)
        destination.addWidget(browse)
        self.open_directory = button("打开目录")
        self.open_directory.clicked.connect(self.open_saved_directory)
        destination.addWidget(self.open_directory)
        layout.addWidget(label("保存目录"))
        layout.addLayout(destination)
        self.space = label("", 11, MUTED)
        layout.addWidget(self.space)
        hint = label("{date} {time} {target} {frame} {filter} {exposure} {gain} {offset} {binning} {index}", 11, MUTED)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addWidget(label("文件名预览", 13, weight=QFont.Weight.DemiBold))
        self.preview = label("", 12, ACCENT)
        self.preview.setWordWrap(True)
        layout.addWidget(self.preview)
        actions = row(spacing=6)
        save = button("保存文件设置", kind="primary")
        save.clicked.connect(self.save)
        actions.addWidget(save)
        self.status = label("", 12, ACCENT)
        actions.addWidget(self.status, 1)
        layout.addLayout(actions)
        layout.addStretch()
        for control in (*self.controls.values(), self.directory):
            watch(control, self.refresh)
        self.refresh()

    def choose_directory(self):
        selected = QFileDialog.getExistingDirectory(self, "选择拍摄保存目录", self.directory.text())
        if selected:
            self.directory.setText(selected)

    def values(self):
        return {"directory": self.directory.text().strip(),
                **{key: field_value(control) for key, control in self.controls.items()}}

    def open_saved_directory(self):
        directory = Path(self.directory.text().strip()).expanduser().resolve()
        if directory.is_dir() and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
            self.status.setText("系统无法打开此目录")

    def refresh(self):
        self.status.clear()
        values = self.values()
        directory = Path(values["directory"]).expanduser()
        exists = bool(values["directory"]) and directory.is_dir()
        self.open_directory.setEnabled(exists)
        if exists:
            try:
                self.space.setText(f"剩余空间 {disk_usage(directory).free / 1024**3:.1f} GiB")
            except OSError:
                self.space.setText("无法读取剩余空间")
        else:
            self.space.setText("目录将在拍摄保存时创建" if values["directory"] else "")
        exposure = self.current_exposure()
        filters = dict(filter_presets(self.settings))
        try:
            preview = filename_preview({**values, **exposure}, filters.get(exposure["filter_slot"], ""), datetime.now())
            self.valid_pattern = True
            path = str(directory / preview) if values["directory"] else preview
        except ValueError as error:
            self.valid_pattern, path = False, str(error)
        self.preview.setText(path)
        if output_settings(self.settings)["format"] not in FORMATS:
            self.status.setText("旧设置使用 XISF，请保存新的 FITS 或 TIFF 设置")

    def save(self):
        values = self.values()
        if not self.valid_pattern:
            self.status.setText("请修正命名模板")
            return
        for key, value in values.items():
            self.settings.setValue(PREFIX + key, value)
        self.settings.sync()
        self.status.setText("文件设置已保存" if self.settings.status() == QSettings.Status.NoError else "无法保存文件设置")


class Preferences(QWidget):
    def __init__(self, settings, prefix, parameters, on_save):
        super().__init__()
        self.settings, self.prefix, self.on_save = settings, prefix, on_save
        layout = column(self, (13, 12, 13, 14), 10)
        fields = form_layout()
        self.controls = add_fields(fields, parameters, settings, prefix)
        layout.addLayout(fields)
        actions = row(spacing=7)
        self.save = button("保存设置", kind="primary")
        self.save.clicked.connect(self.save_fields)
        actions.addWidget(self.save)
        self.status = label("", 12, ACCENT)
        self.status.setWordWrap(True)
        actions.addWidget(self.status, 1)
        layout.addLayout(actions)
        layout.addStretch()

    def save_fields(self):
        values = {key: field_value(control) for key, control in self.controls.items()}
        if "host" in values and not values["host"]:
            self.status.setText("请填写服务器地址")
            return
        for key, value in values.items():
            self.settings.setValue(self.prefix + key, value)
        self.settings.sync()
        ok = self.settings.status() == QSettings.Status.NoError
        self.status.setText("已保存" if ok else "无法保存")
        if ok:
            self.on_save()


class OptionsPage(QWidget):
    theme_changed = pyqtSignal(str)

    def __init__(self, settings, session, current_exposure, atlas_changed, server_changed, preview_changed, connections):
        super().__init__()
        layout = column(self, (22, 17, 22, 16), 12)
        layout.addWidget(label("设置", 25, weight=QFont.Weight.Bold))
        self.tabs = QTabWidget()
        self.server = Preferences(settings, "connection/", (
            P("host", "INDI 服务器", "localhost"), P("port", "端口", 7624, 1, 65535),
            P("startup_scan", "打开设备页时自动探测", True),
        ), server_changed)
        session.busy_changed.connect(lambda busy: self.server.save.setDisabled(busy))
        self.files = FileOptions(settings, current_exposure)
        self.site = Preferences(settings, "site/", SITE_FIELDS, atlas_changed)
        self.read_site = button("读取赤道仪地点")
        self.read_site.setToolTip("只读取连接的赤道仪回报的观测地点，核对后点击保存设置")
        self.site.layout().insertWidget(1, self.read_site)
        self.site_session = session
        self.read_site.clicked.connect(self.read_location)
        session.busy_changed.connect(self.read_site.setDisabled)
        session.busy_changed.connect(self.site.save.setDisabled)
        self.preview = Preferences(settings, "preview/", (
            P("stretch", "预览拉伸", "自动", choices=("自动", "线性", "反双曲正弦")),
            P("log_histogram", "直方图使用对数计数", True),
        ), preview_changed)
        self.tabs.addTab(scrollable(self.server), "连接与启动")
        self.tabs.addTab(scrollable(self.files), "文件与保存")
        self.tabs.addTab(scrollable(self.site), "观测地点")
        self.tabs.addTab(scrollable(self.preview), "拍摄预览")
        view = panel()
        controls = column(view, (13, 12, 13, 14), 9)
        layers = [("显示赤道网格", "atlas/grid", True), ("显示星座连线", "atlas/lines", True),
                  ("显示深空目标", "atlas/deep_objects", True), ("显示深空目标编号", "atlas/deep_labels", True)]
        layers.extend((caption, "atlas/" + key, False) for key, caption, _ in REFERENCE_PLANES)
        for caption, key, default in layers:
            check = QCheckBox(caption)
            check.setChecked(settings.value(key, default, type=bool))

            def toggle(on, setting=key):
                settings.setValue(setting, on)
                atlas_changed()

            check.toggled.connect(toggle)
            controls.addWidget(check)
        self.catalogues = button("管理扩展星表…")
        self.catalogues.clicked.connect(self.open_catalogues)
        self.catalogues_changed = atlas_changed
        controls.addWidget(self.catalogues)
        self.pack_status = label("", 12, MUTED)
        self.pack_status.setWordWrap(True)
        controls.addWidget(self.pack_status)
        self.refresh_catalogues()
        controls.addStretch()
        self.tabs.addTab(scrollable(view), "星图显示")
        self.drivers = DriverOptions(settings, connections)
        self.tabs.addTab(scrollable(self.drivers), "驱动与组件")
        self.presets = DevicePresets(settings, connections)
        self.tabs.addTab(self.presets, "设备默认值")
        appearance = QWidget()
        appearance_layout = column(appearance, (13, 12, 13, 14), 8)
        appearance_layout.addWidget(label("界面配色"))
        self.theme = ComboBox()
        self.theme.setAccessibleName("界面配色")
        for key, caption in THEMES.items():
            self.theme.addItem(caption, key)
        self.theme.setCurrentIndex(max(0, self.theme.findData(settings.value("appearance/theme", "graphite"))))
        def change_theme():
            key = self.theme.currentData()
            settings.setValue("appearance/theme", key)
            settings.sync()
            self.theme_changed.emit(key)
        self.theme.currentIndexChanged.connect(change_theme)
        appearance_layout.addWidget(self.theme)
        appearance_layout.addStretch()
        self.tabs.addTab(appearance, "外观")
        self.tabs.currentChanged.connect(lambda index: self.files.refresh() if index == 1 else None)
        layout.addWidget(self.tabs, 1)

    def refresh_catalogues(self):
        packs = installed()
        count = sum(bool(records) for records, _ in packs.values())
        errors = sum(bool(error) for _, error in packs.values())
        self.pack_status.setText(f"已安装 {count} 份扩展星表 · 星云与星团、IC、Gaia DR3 亮星"
                                 + (f" · {errors} 份需重新下载" if errors else ""))

    def read_location(self):
        from .observing import rig_settings

        def received(site):
            for key, value in site.items():
                set_value(self.site.controls[key], value)
            self.site.status.setText("已读取，请核对经纬度和海拔后保存")

        rig = rig_settings(self.site.settings)
        if self.site_session.start(lambda cancel, *_: read_mount_site(rig, cancel), received):
            self.site.status.setText("正在读取赤道仪地点…")
            self.site_session.operation.failed.connect(self.site.status.setText)

    def open_catalogues(self):
        dialog = CatalogueDialog(self)
        dialog.changed.connect(self.catalogues_changed)
        dialog.changed.connect(self.refresh_catalogues)
        dialog.exec()
        dialog.deleteLater()
