"""Frame staging and the Image Reduction and Integration System workspace."""

from dataclasses import replace
from datetime import date, datetime
from html import escape
from pathlib import Path

from PyQt6.QtCore import QObject, QRunnable, QSignalBlocker, QThreadPool, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QAction, QBrush, QColor, QDesktopServices, QFont, QKeySequence,
)
from PyQt6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog,
    QFormLayout, QMessageBox, QPlainTextEdit, QStackedWidget, QTabWidget,
    QSizePolicy, QTreeWidget, QTreeWidgetItem, QWidget,
)

from . import astrometry, catalogues, colorcal
from .background import MODEL_NAME, extract_background
from .composition import compose, decompose
from .fitsio import is_tiff
from .imageview import FrameView
from .frames import FILE_FILTER, FRAME_TYPES, UNKNOWN, Frame, is_fits, scan
from .reduction import reduce
from .science_ui import (
    AstrometryPanel, BackgroundPanel, CalibrationPanel, ColorCalibrationPanel, CompositionPanel, DecompositionPanel,
    ProcessJob,
)
from .ui import ACCENT, MUTED, ComboBox, button, column, icon, label, row

TOOLS = ("校准", "天体测量", "图像拆解", "图像合成", "色彩校准", "背景提取")
TOOL_ICONS = ("layers", "target", "split", "combine", "balance", "background")
LAYOUT_HELP = """选择包含各拍摄夜的总目录，例如：

拍摄素材/
  2026-11-14/
    Light/Ha/  Light/OIII/  Dark/  Flat/Ha/  Flat/OIII/  Bias/
  2026-11-15/
    Light/Ha/  Light/OIII/  Dark/  Flat/Ha/  Flat/OIII/  Bias/

支持 RGB、Hα、O III、S II 等波段目录。优先使用 FITS 的 FILTER 或 BAND。
日期优先取日期目录，再读取 DATE-OBS 或文件名。无法识别的素材可手动调整。
在 I.R.I.S. 设置工作目录后，运行校准可生成每日、每波段的 FITS 叠加结果。
导入和处理保留原始文件。"""


class ImportSignals(QObject):
    ready = pyqtSignal(object)
    failed = pyqtSignal(str)


class ImportJob(QRunnable):
    def __init__(self, paths, root, override, existing):
        super().__init__()
        self.arguments = (paths, root, override, existing)
        self.signals = ImportSignals()

    def run(self):
        try:
            result = scan(*self.arguments)
        except (OSError, ValueError) as error:
            self.signals.failed.emit(str(error))
        else:
            self.signals.ready.emit(result)


class IrisPage(QWidget):
    show_console = pyqtSignal()
    image_count_changed = pyqtSignal(int)

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.frames: dict[Path, Frame] = {}
        self.process_job = None
        self.image_views: dict[Path, FrameView] = {}
        self.active_view = None
        self.preview_pool = QThreadPool(self)
        self.preview_pool.setMaxThreadCount(2)
        self.import_job = None
        self.background_input = self.background_output = None

        self.open_action = self.file_action("打开图像", "image", self.choose_images, QKeySequence.StandardKey.Open)
        self.files_action = self.file_action("添加素材", "plus", self.choose_files, "Ctrl+Shift+O")
        self.folder_action = self.file_action("导入文件夹", "folder", self.choose_folder)
        self.work_action = self.file_action("工作目录", "folder", self.set_work_directory)
        self.output_action = self.file_action("打开输出目录", "arrow", self.reveal_output)
        self.stop_action = self.file_action("停止", "stop", self.stop_processing)
        self.stop_action.setEnabled(False)
        self.kind = ComboBox()
        self.kind.setAccessibleName("单独导入文件时的帧类型")
        self.kind.addItems(("自动识别帧类型", *FRAME_TYPES))
        self.kind.setToolTip("单独导入文件时可指定帧类型。文件夹导入使用自动识别。")
        self.kind.setMaximumWidth(165)

        self.library_panel = self.build_library()
        self.parameters = QStackedWidget()
        self.parameters.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.parameters.addWidget(QWidget())
        self.calibration = CalibrationPanel(self)
        self.astrometry = AstrometryPanel(self)
        self.decomposition = DecompositionPanel(self)
        self.composition = CompositionPanel(self)
        self.color_calibration = ColorCalibrationPanel(self)
        self.background = BackgroundPanel(self)
        self.processing_panels = (self.calibration, self.astrometry, self.decomposition, self.composition,
                                  self.color_calibration, self.background)
        for page in self.processing_panels:
            self.parameters.addWidget(page)
        self.process_panel = self.build_tools()
        self.console_panel = self.build_log()
        column(self).addWidget(self.build_images(), 1)

        self.status = label("就绪", 12, MUTED)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.work_label = label("", 11, MUTED)
        self.work_label.setMaximumWidth(215)
        self.sync_active_image()
        self.update_work_dir()

    def file_action(self, title, symbol, callback, shortcut=None):
        action = QAction(icon(symbol), title, self)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(callback)
        return action

    def build_library(self):
        frame = QWidget()
        frame.setMinimumWidth(174)
        layout = column(frame, (6, 5, 6, 6), 5)

        self.library = QTreeWidget()
        self.library.setObjectName("library")
        self.library.setAccessibleName("按日期和帧类型分组的素材")
        self.library.setHeaderLabel("按日期和类型")
        self.library.setIndentation(15)
        self.library.setUniformRowHeights(True)
        self.library.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.library.itemActivated.connect(self.activate_item)
        self.library.itemSelectionChanged.connect(self.update_library_controls)
        layout.addWidget(self.library, 1)

        self.counts = label("0 个文件", 11, MUTED)
        layout.addWidget(self.counts)
        actions = row(spacing=4)
        self.edit = button("调整分类")
        self.edit.clicked.connect(self.edit_selection)
        self.remove = button("移除所选")
        self.remove.clicked.connect(self.remove_selected)
        actions.addWidget(self.edit, 1)
        actions.addWidget(self.remove, 1)
        layout.addLayout(actions)
        self.update_library_controls()
        return frame

    def build_images(self):
        frame = QWidget()
        frame.setObjectName("imageWorkspace")
        frame.setMinimumWidth(265)
        layout = column(frame)
        self.image_stack = QStackedWidget()
        self.image_stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        empty = QWidget()
        empty.setObjectName("emptyWorkspace")
        landing = column(empty, spacing=8)
        landing.addStretch()
        glyph = label("")
        glyph.setPixmap(icon("image", MUTED).pixmap(33, 33))
        landing.addWidget(glyph, alignment=Qt.AlignmentFlag.AlignHCenter)
        open_image = button("打开图像", kind="primary")
        open_image.clicked.connect(self.open_action.trigger)
        landing.addWidget(open_image, alignment=Qt.AlignmentFlag.AlignHCenter)
        landing.addWidget(label("FITS、TIFF 或常见图像格式", 11, MUTED), alignment=Qt.AlignmentFlag.AlignHCenter)
        landing.addStretch()
        self.image_stack.addWidget(empty)
        self.images = QTabWidget()
        self.images.setAccessibleName("已打开的图像")
        self.images.setTabsClosable(True)
        self.images.setMovable(True)
        self.images.setElideMode(Qt.TextElideMode.ElideMiddle)
        self.images.tabCloseRequested.connect(self.close_image)
        self.images.currentChanged.connect(self.sync_active_image)
        self.image_stack.addWidget(self.images)
        layout.addWidget(self.image_stack, 1)
        return frame

    def build_tools(self):
        frame = QWidget()
        frame.setMinimumWidth(258)
        layout = column(frame, (6, 5, 6, 4), 0)
        self.tool_buttons = []
        for index, (name, symbol) in enumerate(zip(TOOLS, TOOL_ICONS)):
            control = button(name, symbol, "process")
            control.setCheckable(True)
            control.clicked.connect(lambda checked, key=index: self.show_process(key) if checked else self.close_parameters())
            self.tool_buttons.append(control)
            layout.addWidget(control)
        layout.addSpacing(5)
        layout.addWidget(self.parameters, 1)
        return frame

    def build_log(self):
        frame = QWidget()
        layout = column(frame, (1, 1, 1, 1))
        self.log = QPlainTextEdit()
        self.log.setObjectName("processLog")
        self.log.setReadOnly(True)
        self.log.setAccessibleName("处理日志")
        self.log.document().setMaximumBlockCount(1800)
        layout.addWidget(self.log, 1)
        actions = row(margins=(5, 2, 5, 2), spacing=4)
        actions.addStretch()
        reveal = button("打开输出目录", "arrow")
        reveal.clicked.connect(self.output_action.trigger)
        actions.addWidget(reveal)
        clear = button("清空")
        clear.clicked.connect(self.log.clear)
        actions.addWidget(clear)
        layout.addLayout(actions)
        return frame

    def log_event(self, level, message, suggestion=None):
        stamp = datetime.now().strftime("%H:%M:%S")
        color = {"错误": "#efa8a1", "提示": "#e2c695", "完成": "#a4cdb6"}.get(level, ACCENT)
        details = escape(message).replace("\n", "<br>")
        self.log.appendHtml(f'<span style="color:{MUTED}">{stamp}</span>'
                            f'&nbsp; · &nbsp;<span style="color:{color}">{level}</span>&nbsp; {details}')
        if suggestion:
            self.log.appendPlainText(f"处理办法 · {suggestion}")
        self.log.ensureCursorVisible()

    def reveal_output(self):
        directory = self.settings.value("iris/last_output", "", type=str) or self.work_directory()
        if directory and Path(directory).is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(directory))
        else:
            self.log_event("提示", "工作目录尚未设定。", "先通过工具栏设置工作目录。")

    def work_directory(self):
        return self.settings.value("iris/workdir", "", type=str)

    def set_work_directory(self):
        directory = QFileDialog.getExistingDirectory(
            self, "选择 I.R.I.S. 工作目录",
            self.work_directory() or self.settings.value("workspace/folder", "", type=str),
        )
        if directory:
            self.settings.setValue("iris/workdir", directory)
            self.settings.remove("iris/last_output")
            self.settings.sync()
            self.update_work_dir()
            self.log_event("信息", f"工作目录已设为 {directory}")
        return directory

    def update_work_dir(self):
        path = self.work_directory()
        self.work_label.setText(self.work_label.fontMetrics().elidedText(
            path or "未设置工作目录", Qt.TextElideMode.ElideMiddle, 210,
        ))
        self.work_label.setToolTip(path or "为校准、叠加、解算和合成设置输出目录。")

    def output_directory(self):
        path = self.work_directory()
        if not path or not Path(path).is_dir():
            path = self.set_work_directory()
        return Path(path) if path else None

    def close_parameters(self):
        self.parameters.setCurrentIndex(0)
        for control in self.tool_buttons:
            control.setChecked(False)

    def show_process(self, index):
        self.parameters.setCurrentIndex(index + 1)
        for key, control in enumerate(self.tool_buttons):
            control.setChecked(key == index)
        self.sync_active_image()

    def choose_files(self):
        directory = self.settings.value("workspace/folder", "", type=str)
        paths, _ = QFileDialog.getOpenFileNames(self, "导入天文图像", directory, FILE_FILTER)
        if paths:
            override = self.kind.currentText() if self.kind.currentIndex() else None
            self.start_import(paths, override=override)

    def choose_images(self):
        directory = self.work_directory() or self.settings.value("workspace/folder", "", type=str)
        paths, _ = QFileDialog.getOpenFileNames(self, "直接打开图像", directory, FILE_FILTER)
        if paths:
            with QSignalBlocker(self.images):
                for path in paths:
                    self.add_image_tab(Path(path))
                self.images.setCurrentWidget(self.image_views[Path(paths[-1])])
            self.image_stack.setCurrentWidget(self.images)
            self.sync_active_image()
            self.log_event("信息", f"已打开 {len(paths)} 个外部图像。")

    def choose_folder(self):
        directory = self.settings.value("workspace/folder", "", type=str)
        root = QFileDialog.getExistingDirectory(self, "选择素材总目录或拍摄夜目录", directory)
        if root:
            self.start_import([], root=root)

    def show_import_guide(self):
        QMessageBox.information(self, "素材目录结构", LAYOUT_HELP)

    def start_import(self, paths, root=None, override=None):
        if self.import_job is not None:
            return
        self.files_action.setEnabled(False)
        self.folder_action.setEnabled(False)
        self.status.setText("正在扫描素材…")
        self.import_job = ImportJob(paths, root, override, tuple(self.frames))
        self.update_library_controls()
        self.import_job.signals.ready.connect(self.finish_import)
        self.import_job.signals.failed.connect(self.import_failed)
        QThreadPool.globalInstance().start(self.import_job)

    def finish_import(self, result):
        self.reset_import()
        if result.frames:
            self.frames.update((frame.path, frame) for frame in result.frames)
            self.rebuild_library()
        nights = {frame.night for frame in result.frames if frame.night}
        unclassified = sum(frame.kind == UNKNOWN or frame.night is None for frame in result.frames)
        summary = [f"导入 {len(result.frames)} 个文件 · {len(nights)} 个拍摄日"]
        if unclassified:
            summary.append(f"{unclassified} 个待复核")
        if result.duplicates:
            summary.append(f"跳过 {result.duplicates} 个重复文件")
        if result.skipped:
            summary.append(f"{result.skipped} 项无法读取")
        self.status.setText("  ·  ".join(summary))
        self.log_event("信息", self.status.text())

    def import_failed(self, reason):
        self.reset_import()
        self.status.setText("导入失败 · 见处理日志")
        self.log_event("错误", reason, "检查目录权限、文件格式和路径是否仍可访问。")
        self.show_console.emit()

    def reset_import(self):
        self.import_job = None
        self.files_action.setEnabled(True)
        self.folder_action.setEnabled(True)
        self.update_library_controls()

    def rebuild_library(self):
        expanded = set()
        collapsed_days = set()
        selected = set(self.selected_paths())
        for index in range(self.library.topLevelItemCount()):
            day = self.library.topLevelItem(index)
            if not day.isExpanded():
                collapsed_days.add(day.data(0, Qt.ItemDataRole.UserRole))
            for group in (day.child(child) for child in range(day.childCount())):
                if group.isExpanded():
                    expanded.add(group.data(0, Qt.ItemDataRole.UserRole))
        self.library.setUpdatesEnabled(False)
        try:
            with QSignalBlocker(self.library):
                self.library.clear()
                groups = {}
                for frame in sorted(self.frames.values(), key=lambda item: (item.night or date.max, item.kind, item.path.name.casefold())):
                    groups.setdefault(frame.night, {}).setdefault(frame.kind, []).append(frame)
                for night, kinds in groups.items():
                    day_name = night.isoformat() if night else "日期未定"
                    count = sum(len(frames) for frames in kinds.values())
                    day = QTreeWidgetItem(self.library, [f"{day_name}  ·  {count}"])
                    day.setData(0, Qt.ItemDataRole.UserRole, day_name)
                    day.setForeground(0, QBrush(QColor(ACCENT)))
                    day.setExpanded(day_name not in collapsed_days)
                    for kind in (*FRAME_TYPES, UNKNOWN):
                        if kind not in kinds:
                            continue
                        group = QTreeWidgetItem(day, [f"{kind}  ·  {len(kinds[kind])}"])
                        key = f"{day_name}/{kind}"
                        group.setData(0, Qt.ItemDataRole.UserRole, key)
                        group.setExpanded(key in expanded)
                        for frame in kinds[kind]:
                            item = QTreeWidgetItem(group, [frame.path.name])
                            item.setData(0, Qt.ItemDataRole.UserRole, str(frame.path))
                            item.setToolTip(0, str(frame.path) + (f"\n波段 {frame.band}" if frame.band else ""))
                            if frame.path in selected:
                                item.setSelected(True)
        finally:
            self.library.setUpdatesEnabled(True)
        self.counts.setText(f"{len(self.frames)} 个文件")
        self.update_library_controls()

    def selected_paths(self):
        return [
            Path(item.data(0, Qt.ItemDataRole.UserRole)) for item in self.library.selectedItems()
            if item.parent() is not None and item.parent().parent() is not None
        ]

    def update_library_controls(self):
        editable = self.import_job is None and bool(self.selected_paths())
        self.edit.setEnabled(editable)
        self.remove.setEnabled(editable)
        if hasattr(self, "calibration") and self.parameters.currentWidget() is self.calibration:
            self.calibration.refresh()

    def edit_selection(self):
        paths = self.selected_paths()
        if not paths:
            return
        current = self.frames[paths[0]]
        dialog = QDialog(self)
        dialog.setWindowTitle("调整素材分类")
        layout = column(dialog, (17, 15, 17, 15), 10)
        fields = QFormLayout()
        date_choices = ComboBox()
        date_choices.setEditable(True)
        date_choices.addItems(["保留现有日期", "日期未定", *sorted({f.night.isoformat() for f in self.frames.values() if f.night})])
        if len(paths) == 1:
            date_choices.setCurrentText(current.night.isoformat() if current.night else "日期未定")
        date_choices.lineEdit().setPlaceholderText("YYYY-MM-DD")
        date_choices.setAccessibleName("拍摄日期")
        kind = ComboBox()
        kind.addItems(("保留现有类型", *FRAME_TYPES, UNKNOWN))
        if len(paths) == 1:
            kind.setCurrentText(current.kind)
        kind.setAccessibleName("帧类型")
        fields.addRow("拍摄日期", date_choices)
        fields.addRow("帧类型", kind)
        layout.addLayout(fields)
        error = label("", 12, ACCENT)
        layout.addWidget(error)
        buttons = QDialogButtonBox()
        buttons.addButton("保存分类", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def validate():
            text = date_choices.currentText().strip()
            try:
                night_date = date.fromisoformat(text) if text not in ("保留现有日期", "日期未定", "") else None
            except ValueError:
                error.setText("日期格式示例 2026-11-14")
                return
            for path in paths:
                selected = self.frames[path]
                saved_date = selected.night if text == "保留现有日期" else night_date
                saved_kind = kind.currentText() if kind.currentIndex() else selected.kind
                self.frames[path] = replace(selected, kind=saved_kind, night=saved_date)
            dialog.accept()

        buttons.accepted.connect(validate)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.rebuild_library()
            self.status.setText(f"已调整 {len(paths)} 个文件的分类")

    def remove_selected(self):
        paths = self.selected_paths()
        for path in paths:
            view = self.image_views.get(path)
            if view:
                self.close_image(self.images.indexOf(view))
            del self.frames[path]
        self.rebuild_library()
        self.status.setText(f"已从工作区移除 {len(paths)} 个文件")

    def activate_item(self, item, _column):
        if item.parent() is not None and item.parent().parent() is not None:
            self.open_image(Path(item.data(0, Qt.ItemDataRole.UserRole)))

    def add_image_tab(self, path):
        view = self.image_views.get(path)
        if view is None:
            view = FrameView(self.frames.get(path) or Frame(path), self.preview_pool)
            view.preview_failed.connect(self.report_preview_error)
            self.image_views[path] = view
            index = self.images.addTab(view, path.name.replace("&", "&&"))
            self.images.setTabToolTip(index, str(path))
            self.image_count_changed.emit(self.images.count())
        return view

    def report_preview_error(self, error):
        view = self.sender()
        if view is self.active_view:
            self.log_event("错误", f"{view.path.name} · {error}", "检查文件是否完整以及图像格式。")
            self.show_console.emit()

    def open_image(self, path):
        with QSignalBlocker(self.images):
            self.images.setCurrentWidget(self.add_image_tab(path))
        self.image_stack.setCurrentWidget(self.images)
        self.sync_active_image()

    def close_image(self, index):
        view = self.images.widget(index)
        if view is None:
            return
        self.images.removeTab(index)
        del self.image_views[view.path]
        view.deleteLater()
        if not self.images.count():
            self.image_stack.setCurrentIndex(0)
        self.image_count_changed.emit(self.images.count())

    def sync_active_image(self, _index=None):
        view = self.images.currentWidget()
        if view is not self.active_view:
            if self.active_view is not None:
                self.active_view.deactivate()
            self.active_view = view
            if view is not None:
                view.activate()

        self.astrometry.target.setText(f"活动图像 · {view.path.name}" if view else "请在图像工作区打开一张 FITS。")
        fits_selected = bool(view and is_fits(view.path))
        idle = self.process_job is None
        self.astrometry.measure.setEnabled(fits_selected and idle)
        self.astrometry.solve.setEnabled(fits_selected and idle)
        self.astrometry.lookup.setEnabled(fits_selected and idle)
        self.astrometry.online.setEnabled(fits_selected and idle)
        self.color_calibration.target.setText(f"活动图像 · {view.path.name}" if fits_selected else "请打开一张线性 RGB FITS。")
        self.color_calibration.run_button.setEnabled(fits_selected and idle)
        background_source = self.background_source()
        self.background.target.setText(f"源图像 · {background_source.name}" if background_source
                                       else "请打开一张带 WCS 的线性 FITS。")
        self.background.run_button.setEnabled(bool(background_source) and idle)
        if self.parameters.currentWidget() is self.calibration:
            self.calibration.refresh()

    def start_process(self, title, operation, finished):
        if self.process_job is not None:
            return
        self.log_event("开始", title)
        self.status.setText(title)
        self.process_job = ProcessJob(operation)
        self.process_job.signals.ready.connect(lambda result: self.process_finished(finished, result))
        self.process_job.signals.failed.connect(self.process_failed)
        self.process_job.signals.progress.connect(self.process_progress)
        self.update_process_controls()
        QThreadPool.globalInstance().start(self.process_job)

    def process_progress(self, message):
        self.status.setText(message.splitlines()[0])
        self.log_event("信息", message)

    def update_process_controls(self):
        running = self.process_job is not None
        self.stop_action.setEnabled(running)
        for tool in (self.calibration, self.decomposition, self.composition):
            tool.run_button.setEnabled(not running)
        for tool in self.processing_panels:
            tool.abort.setEnabled(running)
        self.sync_active_image()

    def process_finished(self, action, result):
        self.process_job = None
        self.update_process_controls()
        action(result)

    def process_failed(self, reason):
        self.process_job = None
        self.update_process_controls()
        if reason.startswith(("已取消", "已停止", "解算已取消")):
            self.status.setText("处理已停止")
            self.log_event("信息", reason)
        else:
            self.status.setText("处理失败 · 见处理日志")
            tips = (
                (("平滑尺寸", "统一减值"), "核对画幅和原始像素单位，或先试用自动参数。"),
                (("Gaia 响应平场", "匹配星点", "Gaia 平场"), "核对 WCS、波段和星点覆盖。必要时使用星点分布更均匀的图像。"),
                (("饱和阈值", "剪切阈值"), "按输入图当前的线性像素单位填写剪切值。若经过曝光或背景归一，核对归一后的尺度。"),
                (("光谱", "Gaia XP"), "检查 GAVO 网络连接和 WCS 的定位精度，也可改用有更多参考星的图像。"),
                (("相机型号", "RGB 响应", "滤镜", "曲线"), "核对相机和滤镜，或导入以 nm、0–1 比例表示的实测曲线。"),
                (("暗场", "匹配的 Dark"), "导入与亮场曝光、增益、偏置和温度相符的暗场，或核对当前校准选项。"),
                (("平场", "匹配的 Flat"), "检查亮场与平场的相机设置、波段目录和 FILTER。"),
                (("偏置", "匹配的 Bias"), "导入与相机增益、偏置和尺寸匹配的 Bias。"),
                (("曝光", "EXPTIME"), "补齐 FITS 曝光时间。不同曝光的亮场可使用曝光率归一。"),
                (("FWHM", "权重"), "检查拍摄日和可用星点，或在校准面板切换权重方式。"),
                (("星点", "重叠", "对齐"), "确认目标相同、图像有足够重叠和可测星点。也可先输出校准单张。"),
                (("拜尔", "拜耳"), "核对 FITS 的 BAYERPAT，或手动指定阵列。"),
                (("WCS", "解算", "Astrometry.net"), "检查像元比例与索引范围。在线解算还需要有效的 API Key 和网络。"),
                (("星表", "HTTP"), "检查网络，或在天体测量中更换星表来源。"),
                (("Permission", "权限"), "选择当前用户可写的工作目录。"),
            )
            tip = next((text for keys, text in tips if any(key in reason for key in keys)),
                       "检查输入 FITS 和工作目录，保留日志中的具体错误信息。")
            self.log_event("错误", reason, tip)
            self.show_console.emit()

    def stop_processing(self):
        if self.process_job is not None:
            self.process_job.cancel.set()

    def processing_lights(self, scope):
        paths = set(self.selected_paths()) if scope == "selection" else None
        return [frame for frame in self.frames.values()
                if frame.kind == "Light" and is_fits(frame.path) and (paths is None or frame.path in paths)]

    def run_calibration(self, scope, options):
        lights = self.processing_lights(scope)
        if not lights:
            self.process_failed("处理范围内没有 FITS 亮场。请导入或选择已归类为 Light 的素材。")
            return
        directory = self.output_directory()
        if directory is None:
            return
        frames = tuple(self.frames.values())
        self.start_process("校准 FITS 亮场",
                           lambda cancel, progress: reduce(lights, frames, directory, options, cancel, progress),
                           self.calibration_finished)

    def calibration_finished(self, result):
        directory, preview, notes = result
        self.settings.setValue("iris/last_run", str(directory))
        for note in notes:
            self.log_event("提示", note)
        self.finish_output(preview, directory)
        for path in sorted(directory.glob("daily/*/*/stack-light.fits")):
            self.log_event("输出", path.relative_to(directory).as_posix())
        for path in sorted(directory.glob("combined/*/stack-light.fits")):
            self.log_event("输出", path.relative_to(directory).as_posix())

    def finish_output(self, path, directory):
        self.settings.setValue("iris/last_output", str(directory))
        self.status.setText(f"处理完成 · {path.name}")
        self.log_event("完成", str(path))
        self.open_image(path)

    def active_path(self):
        view = self.images.currentWidget()
        if view and is_fits(view.path):
            return view.path
        self.process_failed("请先打开一张 FITS 图像。")
        return None

    def background_source(self):
        view = self.images.currentWidget()
        if not view or not is_fits(view.path):
            return None
        if self.background_output and view.path in (
            self.background_output, self.background_output.with_name(MODEL_NAME),
        ):
            return self.background_input
        return view.path

    def run_background(self, options):
        path = self.background_source()
        if path is None:
            return
        directory = self.output_directory()
        if directory is not None:
            self.start_process("背景提取", lambda cancel, progress: extract_background(
                path, directory, options, cancel, progress), self.background_finished)

    def background_finished(self, result):
        path, report = result
        self.background_input, self.background_output = Path(report["input"]), path
        self.background.show_result(report)
        before = report["median_abs_residual_before_mag"]
        after = report["median_abs_residual_after_mag"]
        self.log_event("信息", f"采用 {report['used_stars']} 颗 Gaia 星 · 星等残差中位数 {before:.4f} → {after:.4f} mag")
        self.log_event("输出", "Gaia 响应平场、星等差表和校正报告已保存。")
        self.finish_output(path, path.parent)

    def open_background_model(self):
        if self.background_output:
            self.open_image(self.background_output.with_name(MODEL_NAME))

    def run_color_calibration(self, profile, response, transmission, saturation, white):
        path = self.active_path()
        if path is None:
            return
        directory = self.output_directory()
        if directory is None:
            return
        self.start_process(
            "色彩校准 · Gaia DR3 XP",
            lambda cancel, progress: colorcal.calibrate_color(
                path, directory, profile, response, transmission, saturation, white, cancel, progress),
            self.color_finished,
        )

    def color_finished(self, result):
        path, report = result
        red, green, blue = report["gains_rgb"]
        self.log_event("信息", f"采用 {report['used_stars']} 颗参考星 · R {red:.4f}  G {green:.4f}  B {blue:.4f}")
        self.log_event("输出", "星点测光 stars.csv · 校准报告 report.json")
        self.finish_output(path, path.parent)

    def run_astrometry(self, solve_field):
        path = self.active_path()
        if path is None:
            return
        if solve_field:
            directory = self.output_directory()
            if directory is None:
                return
            indexes, scale = self.astrometry.index_directory(), self.astrometry.scale.value()
            self.start_process("Astrometry.net 本地解算",
                               lambda cancel, _progress: astrometry.solve(path, directory, cancel, indexes, scale),
                               self.solved)
        else:
            self.start_process("测量 FITS 图像", lambda _cancel, _progress: astrometry.summarize(path),
                               self.show_measurements)

    def show_measurements(self, result):
        rows, wcs = result
        self.astrometry.result.setPlainText("\n".join(f"{label}  {value}" for label, value in rows))
        self.status.setText("天体测量完成")
        self.log_event("完成", "已读取有效天球 WCS。" if wcs else "已测量图像和星点，当前图像没有可用 WCS。",
                       None if wcs else "可在天体测量中选择本地索引解算或 Astrometry.net 在线解算。")

    def solved(self, path):
        self.finish_output(path, path.parent)
        self.run_astrometry(False)

    def run_online_solver(self):
        from os import environ
        path = self.active_path()
        if path is None:
            return
        key = self.astrometry.key.text().strip() or environ.get("ASTROMETRY_NET_API_KEY", "").strip()
        if not key:
            self.log_event("错误", "缺少 Astrometry.net API Key。", "在 Nova 官网个人账户获取 API Key 后填入。")
            return
        directory = self.output_directory()
        if directory is None:
            return
        scale = self.astrometry.scale.value()
        self.start_process("Astrometry.net 在线解算星点列表",
                           lambda cancel, progress: astrometry.solve_online(path, directory, key, scale, cancel, progress),
                           self.solved)

    def run_catalogue(self, source):
        path = self.active_path()
        if path:
            self.start_process("查询活动图像附近的在线星表",
                               lambda cancel, progress: catalogues.query(path, source, cancel, progress),
                               self.show_catalogue)

    def show_catalogue(self, result):
        name, ra, dec, radius, columns, rows = result
        text = [name, f"ICRS {ra:.5f}° / {dec:+.5f}°  ·  搜索半径 {radius:.4f}°", ""]
        if not rows:
            text.append("该范围内没有查询结果。")
        else:
            text.append("  |  ".join(columns))
            text.extend("  |  ".join(item for item in row) for row in rows)
        self.astrometry.result.setPlainText("\n".join(text))
        self.status.setText(f"{name} 返回 {len(rows)} 项")
        self.log_event("完成", self.status.text())

    def match_bands(self, mapping):
        working = self.work_directory()
        if not working:
            return None
        working = Path(working)
        split = self.settings.value("iris/last_split", "", type=str)
        if split and Path(split).parent == working:
            paths = tuple(Path(split) / f"{band}.fits" for band in mapping)
            if all(path.is_file() for path in paths):
                return paths
        latest = self.settings.value("iris/last_run", "", type=str)
        if not latest or Path(latest).parent != working:
            return None
        root = Path(latest)

        def mapped(base):
            paths = tuple(base / band / "stack-light.fits" for band in mapping)
            return paths if all(path.is_file() for path in paths) else None

        if result := mapped(root / "combined"):
            return result
        results = [match for date_root in (root / "daily").glob("*") if (match := mapped(date_root))]
        return results[0] if len(results) == 1 else None

    def run_decomposition(self, source, mode, green):
        if source is None or not (is_fits(source) or is_tiff(source)):
            self.process_failed("请选择要拆解的 RGB FITS 或 TIFF。")
            return
        directory = self.output_directory()
        if directory is not None:
            self.start_process("拆解图像通道",
                               lambda cancel, progress: decompose(source, mode, green, directory, cancel, progress),
                               self.decomposition_finished)

    def decomposition_finished(self, result):
        directory, paths = result
        self.settings.setValue("iris/last_split", str(directory))
        for path in paths:
            self.log_event("输出", str(path))
        self.finish_output(paths[0], directory)

    def run_composition(self, paths, gains, registered, extras=()):
        directory = self.output_directory()
        if directory is not None:
            self.start_process("合成单通道波段为线性 RGB",
                               lambda cancel, progress: compose(paths, gains, registered, directory, cancel, progress, extras),
                               lambda path: self.finish_output(path, path.parent))
