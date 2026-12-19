"""I.R.I.S. processing parameters and background tasks."""

from pathlib import Path
from threading import Event

from PyQt6.QtCore import QObject, QRunnable, QSignalBlocker, QUrl, Qt, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QFont
from PyQt6.QtWidgets import (
    QCheckBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
    QLineEdit, QMessageBox, QPlainTextEdit, QScrollArea, QSizePolicy, QSpinBox, QTabWidget, QWidget,
)

from .background import BackgroundOptions
from .catalogues import SOURCES
from .colorcal import profiles
from .composition import PALETTES, SPLIT_MODES
from .demosaic import ALGORITHMS, PATTERNS
from .reduction import COMBINATIONS, NORMALIZATIONS, WEIGHTS, ReductionOptions
from .ui import ACCENT, MUTED, ComboBox, button, column, label, row


class ProcessSignals(QObject):
    ready = pyqtSignal(object)
    failed = pyqtSignal(str)
    progress = pyqtSignal(str)


class ProcessJob(QRunnable):
    def __init__(self, operation):
        super().__init__()
        self.operation = operation
        self.cancel = Event()
        self.signals = ProcessSignals()

    def run(self):
        try:
            self.signals.ready.emit(self.operation(self.cancel, self.signals.progress.emit))
        except Exception as error:
            self.signals.failed.emit(str(error) or type(error).__name__)


def choices(mapping, title):
    combo = ComboBox()
    combo.setAccessibleName(title)
    for key, name in mapping.items():
        combo.addItem(name, key)
    return combo


def form_layout():
    form = QFormLayout()
    form.setVerticalSpacing(6)
    form.setHorizontalSpacing(8)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    return form


class ToolPanel(QWidget):
    def __init__(self, name, workspace):
        super().__init__()
        self.workspace = workspace
        layout = column(self, (0, 0, 0, 0))
        top = row(margins=(7, 4, 3, 4), spacing=6)
        top.addWidget(label(name, 13, weight=QFont.Weight.DemiBold))
        top.addStretch()
        close = button("×", kind="closeParameters")
        close.setAccessibleName("收起参数")
        close.setToolTip("收起参数")
        close.clicked.connect(workspace.close_parameters)
        top.addWidget(close)
        layout.addLayout(top)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        self.content = column(body, (6, 5, 6, 7), 6)
        area.setWidget(body)
        layout.addWidget(area, 1)
        self.actions = row(margins=(6, 5, 6, 2), spacing=5)
        layout.addLayout(self.actions)
        self.abort = button("停止")
        self.abort.setEnabled(False)
        self.abort.clicked.connect(workspace.stop_processing)

    def text(self, message, color=MUTED):
        result = label(message, 12, color)
        result.setWordWrap(True)
        self.content.addWidget(result)
        return result

    def section(self, name):
        self.content.addSpacing(4)
        self.content.addWidget(label(name, 14, weight=QFont.Weight.Bold))


class ColorCalibrationPanel(ToolPanel):
    def __init__(self, workspace):
        super().__init__("色彩校准", workspace)
        self.target = self.text("")
        self.target.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.text("使用带 WCS 的宽带线性 RGB FITS。按未饱和星点的 Gaia DR3 XP 光谱校准全图。")

        self.section("相机与滤镜")
        self.profiles = profiles()
        self.profile = choices({
            "auto": "从 FITS 自动识别",
            **{key: f"{info['camera']} · {info['sensor']}" for key, info in self.profiles.items()},
        }, "相机响应预设")
        self.profile.setSizeAdjustPolicy(ComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.profile.setMinimumContentsLength(14)
        self.profile.currentIndexChanged.connect(self.describe_profile)
        self.content.addWidget(self.profile)
        self.profile_hint = self.text("")
        self.curves = {}
        self.curve_names = {}
        self.add_curve("response", "导入 RGB 响应",
                       "CSV 列名为 wavelength_nm,red,green,blue。三条响应使用同一尺度，数值为 0–1。")
        self.add_curve("filter", "导入滤镜透过率",
                       "CSV 列名为 wavelength_nm,transmission。透过率为 0–1。")
        self.describe_profile()

        self.section("星点与白参考")
        self.saturation = QDoubleSpinBox()
        self.saturation.setAccessibleName("像素饱和阈值")
        self.saturation.setRange(0, 1e12)
        self.saturation.setDecimals(8)
        self.saturation.setSpecialValueText("自动读取")
        self.white = choices({"solar": "类太阳（5772 K）", "flat": "等能量光谱"}, "白参考")
        form = form_layout()
        form.addRow("饱和阈值", self.saturation)
        form.addRow("白参考", self.white)
        self.content.addLayout(form)
        self.text("浮点叠加图若无可靠阈值，请按当前像素尺度填写饱和点，例如归一化图像的 1.0。")
        self.content.addStretch()

        self.run_button = button("运行色彩校准", kind="primary")
        self.run_button.clicked.connect(self.run)
        self.actions.addWidget(self.run_button)
        self.actions.addWidget(self.abort)
        self.actions.addStretch()

    def add_curve(self, key, title, hint):
        controls = row(spacing=5)
        browse = button(title)
        browse.setToolTip(hint)
        browse.clicked.connect(lambda: self.choose_curve(key, title))
        clear = button("清除")
        clear.setToolTip(f"清除{title.removeprefix('导入')}文件")
        clear.clicked.connect(lambda: self.set_curve(key, None))
        controls.addWidget(browse)
        controls.addWidget(clear)
        controls.addStretch()
        self.content.addLayout(controls)
        self.curve_names[key] = self.text("")
        self.curve_names[key].setToolTip(hint)
        self.set_curve(key, None)

    def choose_curve(self, key, title):
        path, _ = QFileDialog.getOpenFileName(self, title, "", "CSV (*.csv)")
        if path:
            self.set_curve(key, Path(path))

    def set_curve(self, key, path):
        self.curves[key] = path
        default = "使用相机预设" if key == "response" else "默认假定滤镜仅透过 400–700 nm"
        self.curve_names[key].setText(path.name if path else default)
        if key == "response":
            self.profile.setEnabled(path is None)

    def describe_profile(self):
        info = self.profiles.get(self.profile.currentData())
        if info is None:
            description = "根据相机型号匹配内置曲线。"
        else:
            category = "量子效率" if info["kind"] == "qe" else "相对光谱响应"
            description = f"从厂商公布的 RGB {category}图提取，适合预览版估算。"
        self.profile_hint.setText(description)

    def run(self):
        self.workspace.run_color_calibration(self.profile.currentData(), self.curves["response"],
                                             self.curves["filter"], self.saturation.value(), self.white.currentData())


class BackgroundPanel(ToolPanel):
    def __init__(self, workspace):
        super().__init__("背景提取", workspace)
        self.target = self.text("")
        self.target.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.text("对照 Gaia DR3 星等构建响应平场。用原图除以平场，再统一减值。")

        self.scale = QSpinBox()
        self.scale.setAccessibleName("平滑尺寸")
        self.scale.setRange(16, 65535)
        self.scale.setValue(64)
        self.scale.setSuffix(" px")
        self.offset = QDoubleSpinBox()
        self.offset.setAccessibleName("统一减背景量")
        self.offset.setRange(0, 1e12)
        self.offset.setDecimals(9)
        self.offset.setStepType(QDoubleSpinBox.StepType.AdaptiveDecimalStepType)
        form = form_layout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.auto_scale = self.add_auto_row(form, "平滑尺寸", self.scale)
        self.auto_offset = self.add_auto_row(form, "统一减值", self.offset)
        self.content.addLayout(form)
        self.text("尺寸越大，邻近参考星的影响范围越宽。减值使用图像的像素单位。")
        self.text("需要带 WCS 的线性 FITS、网络和分布足够均匀的参考星。")
        self.model_button = button("查看 Gaia 响应平场", "background")
        self.model_button.setEnabled(False)
        self.model_button.clicked.connect(workspace.open_background_model)
        self.content.addWidget(self.model_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.content.addStretch()
        self.run_button = button("运行背景提取", kind="primary")
        self.run_button.clicked.connect(self.run)
        self.actions.addWidget(self.run_button)
        self.actions.addWidget(self.abort)
        self.actions.addStretch()

    def add_auto_row(self, form, title, control):
        fields = row(spacing=5)
        automatic = QCheckBox("自动")
        automatic.setAccessibleName(f"自动估算{title}")
        automatic.setChecked(True)
        automatic.toggled.connect(control.setDisabled)
        control.setEnabled(False)
        fields.addWidget(automatic)
        fields.addWidget(control, 1)
        form.addRow(title, fields)
        return automatic

    def run(self):
        self.workspace.run_background(BackgroundOptions(
            scale=None if self.auto_scale.isChecked() else self.scale.value(),
            offset=None if self.auto_offset.isChecked() else self.offset.value(),
        ))

    def show_result(self, report):
        if self.auto_scale.isChecked():
            self.scale.setValue(report["smoothing_size_px"])
        if self.auto_offset.isChecked():
            self.offset.setValue(report["auto_offset"])
        self.model_button.setEnabled(True)


class CalibrationPanel(ToolPanel):
    def __init__(self, workspace):
        super().__init__("校准", workspace)
        self.override = None
        self.scope = choices({"all": "全部 FITS 亮场", "selection": "仅选中的 FITS 亮场"}, "处理范围")
        self.scope.currentIndexChanged.connect(self.refresh)
        self.content.addWidget(self.scope)
        self.inputs = self.text("")
        self.section("主校准帧")
        form = form_layout()
        self.enabled, self.methods = {}, {}
        defaults = {"Bias": "median", "Dark": "sigma", "Flat": "mean"}
        for key, name, hint in (
            ("Bias", "偏置", "中位数耐离群值。使用匹配的原始暗场时，偏置只扣一次。"),
            ("Dark", "暗场", "按曝光、设备参数、可用温度匹配。σ 剔除可减少瞬时异常。"),
            ("Flat", "平场", "优先使用同一波段、同一晚的平场。每张先扣除匹配暗场或偏置，再归一。"),
        ):
            check = QCheckBox(name)
            check.setChecked(True)
            combo = choices(COMBINATIONS, f"{name}主帧合并方式")
            combo.setCurrentIndex(combo.findData(defaults[key]))
            check.toggled.connect(combo.setEnabled)
            for widget in (check, combo):
                widget.setToolTip(hint)
            self.enabled[key], self.methods[key] = check, combo
            form.addRow(check, combo)
        self.content.addLayout(form)

        self.section("解拜尔")
        line = row(spacing=5)
        self.debayer = QCheckBox("解拜尔")
        self.debayer.toggled.connect(self.change_debayer)
        line.addWidget(self.debayer)
        line.addStretch()
        reset = button("自动检测")
        reset.clicked.connect(self.auto_debayer)
        line.addWidget(reset)
        self.content.addLayout(line)
        self.sensor = self.text("")
        form = form_layout()
        self.pattern = choices({None: "使用 FITS 阵列", **{key: key for key in PATTERNS}}, "拜耳阵列")
        self.pattern.currentIndexChanged.connect(self.refresh)
        self.demosaic = choices({key: name for key, (name, _) in ALGORITHMS.items()}, "解拜尔算法")
        self.demosaic.setCurrentIndex(self.demosaic.findData("malvar"))
        self.demosaic.currentIndexChanged.connect(self.show_algorithm)
        form.addRow("阵列", self.pattern)
        form.addRow("算法", self.demosaic)
        self.content.addLayout(form)
        self.tradeoff = self.text("")
        self.show_algorithm()
        comparison = button("对比解拜尔算法")
        comparison.clicked.connect(self.compare)
        self.content.addWidget(comparison, alignment=Qt.AlignmentFlag.AlignLeft)

        self.section("亮场叠加")
        self.daily = QCheckBox("按拍摄日和波段叠加")
        self.daily.setChecked(True)
        self.across = QCheckBox("同波段跨夜叠加")
        self.content.addWidget(self.daily)
        self.content.addWidget(self.across)
        form = form_layout()
        self.combination = choices(COMBINATIONS, "亮场叠加方式")
        self.combination.setCurrentIndex(self.combination.findData("sigma"))
        self.weight = choices(WEIGHTS, "亮场权重")
        self.weight.currentIndexChanged.connect(self.show_weight)
        self.normalization = choices(NORMALIZATIONS, "亮场强度归一")
        self.normalization.setCurrentIndex(self.normalization.findData("background"))
        self.sigma = QDoubleSpinBox()
        self.sigma.setAccessibleName("σ 剔除阈值")
        self.sigma.setRange(1, 9)
        self.sigma.setValue(3)
        self.sigma.setDecimals(1)
        for title, control in (
            ("叠加方式", self.combination), ("权重", self.weight), ("强度归一", self.normalization),
            ("剔除 σ", self.sigma),
        ):
            form.addRow(title, control)
        self.content.addLayout(form)
        self.weight_hint = self.text("")
        self.show_weight()
        self.daily.toggled.connect(self.refresh_stacking)
        self.combination.currentIndexChanged.connect(self.refresh_stacking)
        run = button("运行校准", kind="primary")
        run.clicked.connect(self.run)
        self.run_button = run
        self.actions.addWidget(run)
        self.actions.addWidget(self.abort)
        self.actions.addStretch()
        self.refresh_stacking()

    def refresh_stacking(self):
        enabled = self.daily.isChecked()
        self.across.setEnabled(enabled)
        self.combination.setEnabled(enabled)
        self.normalization.setEnabled(enabled)
        self.weight.setEnabled(enabled and self.combination.currentData() != "median")
        # The same threshold also applies to any selected master with sigma clipping.
        self.sigma.setEnabled(True)

    def refresh(self):
        frames = self.workspace.processing_lights(self.scope.currentData())
        cfa = [f for f in frames if f.color == "bayer"]
        unknown = [f for f in frames if f.color == "unknown-color"]
        patterns = ", ".join(sorted({f.bayer for f in cfa if f.bayer}))
        manual = self.pattern.currentData()
        count = len(frames)
        nights = len({f.night for f in frames if f.night})
        self.inputs.setText(f"{count} 张 FITS 亮场 · {nights} 个拍摄日")
        detected = bool(cfa or unknown or (manual and any(f.color != "rgb" for f in frames)))
        with QSignalBlocker(self.debayer):
            self.debayer.setChecked(detected if self.override is None else self.override)
        parts = [f"识别 {len(cfa)} 张拜耳帧（{patterns}）"] if cfa else []
        if unknown:
            parts.append(f"{len(unknown)} 张彩色帧缺少阵列")
        if count > len(cfa) + len(unknown):
            parts.append(f"{count - len(cfa) - len(unknown)} 张单色或已有 RGB")
        self.sensor.setText("；".join(parts) or "从 FITS 文件头检测阵列。")

    def change_debayer(self, enabled):
        self.override = enabled

    def auto_debayer(self):
        self.override = None
        self.pattern.setCurrentIndex(0)
        self.refresh()

    def show_algorithm(self):
        self.tradeoff.setText(ALGORITHMS[self.demosaic.currentData()][1])

    def compare(self):
        QMessageBox.information(self, "解拜尔算法对比", "\n\n".join(f"{name}\n{tip}" for name, tip in ALGORITHMS.values()))

    def show_weight(self):
        hints = {
            "uniform": "让每帧等权参与。中位数忽略权重。",
            "night": "跨夜按 1 / 每晚平均 FWHM² 分配各晚总权重，再在当晚各帧均分。每日叠加采用等权。",
            "fwhm": "权重为 1 / 单帧 FWHM²，较锐利的图像占比更高。",
            "noise": "权重为 1 / 背景噪声方差，以稳健 MAD 估计背景噪声。",
            "exposure": "以每张 FITS 的曝光秒数为权重。相同曝光等权。",
        }
        self.weight_hint.setText(hints[self.weight.currentData()])

    def run(self):
        enabled = tuple(key for key, widget in self.enabled.items() if widget.isChecked())
        settings = ReductionOptions(
            enabled, {key: widget.currentData() for key, widget in self.methods.items()}, self.override,
            self.pattern.currentData(), self.demosaic.currentData(),
            self.daily.isChecked(), self.combination.currentData(), self.weight.currentData(),
            self.normalization.currentData(), self.sigma.value(), self.daily.isChecked() and self.across.isChecked(),
        )
        self.workspace.run_calibration(self.scope.currentData(), settings)


class AstrometryPanel(ToolPanel):
    def __init__(self, workspace):
        super().__init__("天体测量", workspace)
        self.target = self.text("请在图像工作区打开一张 FITS。")
        self.text("读取 FITS 的天球坐标与像元比例，测量星点数量和 FWHM。没有可用 WCS 时，可调用本地 Astrometry.net 解算。")
        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        self.result.setMinimumHeight(130)
        self.result.setAccessibleName("天体测量结果")
        tools = QTabWidget()
        tools.setAccessibleName("星表与解算方式")
        self.content.addWidget(tools)
        lookup_tab = QWidget()
        lookup_layout = column(lookup_tab, (0, 3, 0, 2), 6)
        self.catalogue = choices({"auto": "自动（Gaia 优先）", **{
            key: values[0] for key, values in SOURCES.items()
        }}, "星表来源")
        lookup_layout.addWidget(self.catalogue)
        self.lookup = button("查询活动图像视场")
        self.lookup.clicked.connect(lambda: workspace.run_catalogue(self.catalogue.currentData()))
        lookup_layout.addWidget(self.lookup)
        lookup_text = label("查询只发送中心赤经、赤纬和搜索范围。", 11, MUTED)
        lookup_text.setWordWrap(True)
        lookup_layout.addWidget(lookup_text)
        lookup_layout.addStretch()
        tools.addTab(lookup_tab, "星表")

        online_tab = QWidget()
        online_layout = column(online_tab, (0, 3, 0, 2), 6)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("API Key · 仅当前会话")
        self.key.setAccessibleName("Astrometry.net Nova API Key")
        online_layout.addWidget(self.key)
        self.online = button("提交星点在线解算")
        self.online.clicked.connect(workspace.run_online_solver)
        online_layout.addWidget(self.online)
        external = button("Astrometry.net 官网")
        external.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://nova.astrometry.net/")))
        online_layout.addWidget(external)
        online_text = label("只提交星点坐标及尺寸。", 11, MUTED)
        online_layout.addWidget(online_text)
        online_layout.addStretch()
        tools.addTab(online_tab, "在线解算")

        local_tab = QWidget()
        local_layout = column(local_tab, (0, 3, 0, 2), 6)
        self.index = button("选择本地索引目录")
        self.index.clicked.connect(self.browse)
        local_layout.addWidget(self.index)
        self.index_path = label("", 11, MUTED)
        self.index_path.setWordWrap(True)
        local_layout.addWidget(self.index_path)
        self.refresh_index()
        self.solve = button("执行离线解算")
        self.solve.clicked.connect(lambda: workspace.run_astrometry(True))
        local_layout.addWidget(self.solve)
        local_layout.addStretch()
        tools.addTab(local_tab, "离线解算")

        self.scale = QDoubleSpinBox()
        self.scale.setRange(0, 1200)
        self.scale.setDecimals(3)
        self.scale.setSuffix(" ″/px")
        self.scale.setSpecialValueText("自动")
        self.scale.setAccessibleName("预计像元比例")
        form = form_layout()
        form.addRow("预计比例", self.scale)
        self.content.addLayout(form)
        self.content.addWidget(self.result, 1)
        self.measure = button("测量", kind="primary")
        self.measure.clicked.connect(lambda: workspace.run_astrometry(False))
        self.actions.addWidget(self.measure)
        self.actions.addWidget(self.abort)
        self.actions.addStretch()

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, "选择 Astrometry.net 星表索引目录", self.index_directory())
        if path:
            self.workspace.settings.setValue("iris/indexes", path)
            self.refresh_index()

    def index_directory(self):
        return self.workspace.settings.value("iris/indexes", "", type=str)

    def refresh_index(self):
        self.index_path.setText(self.index_directory() or "使用 Astrometry.net 系统默认索引。")


SCIENCE_FILTER = "线性图像 (*.fit *.fits *.fts *.fit.gz *.fits.gz *.fts.gz *.tif *.tiff);;所有文件 (*)"


class DecompositionPanel(ToolPanel):
    def __init__(self, workspace):
        super().__init__("图像拆解", workspace)
        self.source = None
        self.text("打开已叠加的 RGB FITS 或 TIFF，输出保留线性像素值的单色 FITS。")
        self.source_label = self.text("使用图像工作区的活动图像")
        tools = row(spacing=5)
        self.pick_button = button("选择图像")
        self.pick_button.clicked.connect(self.pick)
        tools.addWidget(self.pick_button)
        active = button("用活动图像")
        active.clicked.connect(self.clear_source)
        tools.addWidget(active)
        self.content.addLayout(tools)
        form = form_layout()
        self.mode = choices({key: value[0] for key, value in SPLIT_MODES.items()}, "拆解模式")
        self.mode.currentIndexChanged.connect(self.update_mode)
        form.addRow("方式", self.mode)
        self.green = QDoubleSpinBox()
        self.green.setRange(0, 100)
        self.green.setValue(50)
        self.green.setDecimals(1)
        self.green.setSuffix(" %")
        self.green.setAccessibleName("O III 的绿色通道占比")
        form.addRow("O III 的 G 占比", self.green)
        self.content.addLayout(form)
        self.description = self.text("")
        self.update_mode()
        self.content.addStretch()
        self.run_button = button("拆解图像", kind="primary")
        self.run_button.clicked.connect(self.run)
        self.actions.addWidget(self.run_button)
        self.actions.addWidget(self.abort)
        self.actions.addStretch()

    def update_mode(self):
        mode = self.mode.currentData()
        self.green.setEnabled(mode != "rgb")
        if mode == "rgb":
            text = "输出 R、G、B 三张单色 FITS。"
        else:
            red = "Hα" if mode == "ho" else "S II"
            text = f"取 R 为 {red}，以设定比例混合 G 和 B，近似提取 O III。适用于相应双窄带滤镜拍摄的线性 RGB。"
        self.description.setText(text)

    def pick(self):
        value, _ = QFileDialog.getOpenFileName(self, "选择待拆解的彩色图像",
                                               self.workspace.work_directory(), SCIENCE_FILTER)
        if value:
            self.source = Path(value)
            self.source_label.setText(value)

    def clear_source(self):
        self.source = None
        self.source_label.setText("使用图像工作区的活动图像")

    def run(self):
        view = self.workspace.images.currentWidget()
        source = self.source or (view.path if view else None)
        self.workspace.run_decomposition(source, self.mode.currentData(), self.green.value() / 100)


class CompositionPanel(ToolPanel):
    def __init__(self, workspace):
        super().__init__("图像合成", workspace)
        self.text("将已分离的单通道 FITS 映射到 RGB。每个输出通道可混入第二个波段，分别设置倍数。")
        self.palette = choices({key: key for key in (*PALETTES, "自定义")}, "合成方案")
        self.palette.currentIndexChanged.connect(self.refresh_palette)
        form = form_layout()
        form.addRow("方案", self.palette)
        self.content.addLayout(form)
        self.palette_detail = self.text("")
        select = button("匹配最近叠加结果")
        select.clicked.connect(self.match_latest)
        self.content.addWidget(select)
        self.content.addSpacing(4)
        self.paths = {}
        self.gains = {}
        self.path_views = {}
        self.extra_paths = {}
        self.extra_gains = {}
        self.extras = {}
        for channel in "RGB":
            entry = row(spacing=6)
            entry.addWidget(label(channel, 14, ACCENT, QFont.Weight.Bold))
            control = button("选择 FITS")
            control.clicked.connect(lambda checked, key=channel: self.pick(key))
            entry.addWidget(control)
            gain = QDoubleSpinBox()
            gain.setAccessibleName(f"{channel} 通道倍数")
            gain.setRange(.001, 100)
            gain.setDecimals(3)
            gain.setValue(1)
            gain.setSuffix(" ×")
            entry.addWidget(gain, 1)
            self.gains[channel] = gain
            self.content.addLayout(entry)
            self.path_views[channel] = self.text("请选择单通道 FITS 或灰度 TIFF")
            extra = QCheckBox(f"混入第二个波段到 {channel}")
            self.extras[channel] = extra
            self.content.addWidget(extra)
            detail = QWidget()
            detail_layout = column(detail, spacing=3)
            extra_row = row(spacing=5)
            more = button("选择第二个波段")
            more.clicked.connect(lambda checked, key=channel: self.pick(key, additional=True))
            extra_row.addWidget(more)
            weight = QDoubleSpinBox()
            weight.setAccessibleName(f"{channel} 的第二波段倍数")
            weight.setRange(.001, 100)
            weight.setDecimals(3)
            weight.setValue(.5)
            weight.setSuffix(" ×")
            self.extra_gains[channel] = weight
            extra_row.addWidget(weight, 1)
            detail_layout.addLayout(extra_row)
            text = label("请选择第二个波段", 11, MUTED)
            text.setWordWrap(True)
            self.path_views[(channel, True)] = text
            detail_layout.addWidget(text)
            detail.hide()
            extra.toggled.connect(detail.setVisible)
            self.content.addWidget(detail)
        self.aligned = QCheckBox("输入已在同一像素网格")
        self.content.addWidget(self.aligned)
        self.text("默认先根据 WCS 或匹配星点统一各波段的像素网格。")
        self.match_status = self.text("")
        self.content.addStretch()
        self.refresh_palette()
        self.run_button = button("合成 RGB", kind="primary")
        self.run_button.clicked.connect(self.run)
        self.actions.addWidget(self.run_button)
        self.actions.addWidget(self.abort)
        self.actions.addStretch()

    def refresh_palette(self):
        mapping = PALETTES.get(self.palette.currentData())
        self.palette_detail.setText("  ·  ".join(f"{c} ← {band}" for c, band in zip("RGB", mapping))
                                    if mapping else "为三个输出通道各选择一个单色波段。")
        self.match_status.clear()

    def pick(self, channel, additional=False):
        value, _ = QFileDialog.getOpenFileName(
            self, f"选择 {channel} 通道的单色图像", self.workspace.work_directory(), SCIENCE_FILTER,
        )
        if value:
            self.assign(channel, Path(value), additional)

    def assign(self, channel, path, additional=False):
        if additional:
            self.extra_paths[channel] = path
            title = self.path_views[(channel, True)]
        else:
            self.paths[channel] = path
            title = self.path_views[channel]
        title.setText(path.name if path.parent.name == "" else f"{path.parent.name} / {path.name}")
        title.setToolTip(str(path))

    def match_latest(self):
        mapping = PALETTES.get(self.palette.currentData())
        if not mapping:
            self.match_status.setText("请选择预设的波段方案后再匹配。")
            return
        names = self.workspace.match_bands(mapping)
        if not names:
            self.match_status.setText("最近输出没有唯一匹配的三个波段，请手动选文件。")
            return
        for channel, path in zip("RGB", names):
            self.assign(channel, path)
        self.match_status.setText("已匹配三个通道。")

    def run(self):
        if not all(channel in self.paths for channel in "RGB"):
            self.match_status.setText("请先选择 R、G、B 三个通道。")
            return
        if any(self.extras[c].isChecked() and c not in self.extra_paths for c in "RGB"):
            self.match_status.setText("已启用混合，请为对应的通道选择第二个波段。")
            return
        extras = tuple((self.extra_paths[c], self.extra_gains[c].value()) if self.extras[c].isChecked() else None
                       for c in "RGB")
        self.workspace.run_composition(tuple(self.paths[c] for c in "RGB"),
                                       tuple(self.gains[c].value() for c in "RGB"),
                                       self.aligned.isChecked(), extras)
