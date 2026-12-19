"""Linear image inspection, display-only screen stretch and histogram."""

from dataclasses import dataclass
from threading import Event

import numpy as np

from PyQt6.QtCore import QObject, QPointF, QRect, QRunnable, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QImageReader, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QSizePolicy, QWidget

from .fitsio import is_tiff, read_science_image
from .frames import is_fits
from .ui import MUTED, ComboBox, column, label, row


class PreviewCanvas(QWidget):
    hovered = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(230, 110)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.image_rect = QRect()
        self.image = QPixmap()
        self.display_pixmap = QPixmap()
        self.display_size = None

    def set_image(self, pixmap=None):
        self.image = pixmap if pixmap is not None else QPixmap()
        self.display_size = None
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#15171b"))
        if not self.image.isNull():
            size = self.image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            target = QRect(self.rect())
            target.setSize(size)
            target.moveCenter(self.rect().center())
            ratio = self.devicePixelRatioF()
            key = (size.width(), size.height(), ratio)
            if key != self.display_size:
                pixels = size * ratio
                self.display_pixmap = self.image.scaled(pixels, Qt.AspectRatioMode.IgnoreAspectRatio,
                                                        Qt.TransformationMode.SmoothTransformation)
                self.display_pixmap.setDevicePixelRatio(ratio)
                self.display_size = key
            painter.drawPixmap(target.topLeft(), self.display_pixmap)
            self.image_rect = QRect(target)
            return

        self.image_rect = QRect()

        width, height = self.width(), self.height()
        for section in (1, 2, 3):
            x, y = width * section // 4, height * section // 4
            painter.setPen(QPen(QColor("#384049"), 1, Qt.PenStyle.DotLine))
            painter.drawLine(x, 0, x, height)
            painter.drawLine(0, y, width, y)
        painter.setPen(QPen(QColor("#70808d"), 1))
        left, right = width // 5, width - width // 5
        top, bottom = height // 5, height - height // 5
        for x, h_direction in ((left, 1), (right, -1)):
            for y, v_direction in ((top, 1), (bottom, -1)):
                painter.drawLine(x, y, x + 16 * h_direction, y)
                painter.drawLine(x, y, x, y + 16 * v_direction)
        painter.drawLine(width // 2 - 7, height // 2, width // 2 + 7, height // 2)
        painter.drawLine(width // 2, height // 2 - 7, width // 2, height // 2 + 7)


    def mouseMoveEvent(self, event):
        point = event.position().toPoint()
        rect = self.image_rect
        if rect.contains(point):
            self.hovered.emit(((point.x() - rect.x()) / rect.width(), (point.y() - rect.y()) / rect.height()))
        else:
            self.hovered.emit(None)

    def leaveEvent(self, event):
        self.hovered.emit(None)
        super().leaveEvent(event)


STRETCHES = {
    "auto": ("自动中间调", "按中位数和 MAD 估计背景，用同一曲线拉伸三通道。"),
    "linear": ("线性", "把有限的最小值与最大值线性映射到屏幕灰度范围。"),
    "asinh": ("反双曲正弦", "低亮度接近线性，高亮度压缩，方便查看暗部。"),
    "log": ("对数", "更强地抬高暗部，也会放大暗部噪声。"),
    "sqrt": ("平方根", "较温和地提亮中低亮度。"),
}
CURVES = ("#f3818b", "#73d6a4", "#83aaff")


def stretch_display(data, method, source_range=None):
    finite = data[np.isfinite(data)]
    if not finite.size:
        return np.zeros(data.shape, dtype=np.float32)
    sample = finite[::max(1, finite.size // 160_000)]
    if method == "linear" and source_range is not None:
        lo, hi = source_range
    else:
        lo, hi = np.percentile(sample, (.35, 99.85))
    background = float(np.median(sample))
    if method == "auto":
        deviation = 1.4826 * float(np.median(np.abs(sample.astype(np.float64) - background)))
        if deviation > 0:
            lo = max(float(np.min(sample)), background - 2.8 * deviation)
    if hi <= lo:
        lo, hi = float(np.min(finite)), float(np.max(finite))
    if hi <= lo:
        return np.where(np.isfinite(data), .5, 0).astype(np.float32)
    unit = np.clip((data.astype(np.float64) - lo) / (hi - lo), 0, 1)
    if method == "auto":
        x, y = np.clip((background - lo) / (hi - lo), .0001, .9999), .25
        midpoint = x * (1 - y) / (x + y - 2 * x * y)
        unit = (midpoint - 1) * unit / ((2 * midpoint - 1) * unit - midpoint)
    elif method == "log":
        unit = np.log1p(100 * unit) / np.log(101)
    elif method == "asinh":
        unit = np.arcsinh(10 * unit) / np.arcsinh(10)
    elif method == "sqrt":
        unit = np.sqrt(unit)
    return np.nan_to_num(unit, nan=0).astype(np.float32)


def raster_data(path):
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        raise ValueError("无法读取图像。")
    # Preserve 16-bit grayscale and RGB PNGs without passing through the display pixmap.
    if image.isGrayscale():
        gray16 = image.format() == QImage.Format.Format_Grayscale16 or image.depth() == 64
        dtype = np.uint16 if gray16 else np.uint8
        image = image.convertToFormat(QImage.Format.Format_Grayscale16 if gray16 else QImage.Format.Format_Grayscale8)
        width_in_samples = image.bytesPerLine() // np.dtype(dtype).itemsize
        view = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), dtype)
        return view.reshape(image.height(), width_in_samples)[:, :image.width()].copy()
    rgb64 = image.depth() == 64
    image = image.convertToFormat(QImage.Format.Format_RGBA64 if rgb64 else QImage.Format.Format_RGBA8888)
    dtype = np.uint16 if rgb64 else np.uint8
    view = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), dtype)
    pixels = view.reshape(image.height(), -1)[:, :image.width() * 4].reshape(image.height(), image.width(), 4)
    return np.ascontiguousarray(np.moveaxis(pixels[:, :, :3], -1, 0))


class Histogram(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(67)
        self.setMaximumHeight(90)
        self.setAccessibleName("图像采样直方图")
        self.traces = []
        self.interval = (0, 1)

    def assign(self, interval, traces):
        self.interval, self.traces = interval, traces
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#1c2026"))
        left, right = 8, self.width() - 8
        top, bottom = 4, self.height() - 17
        painter.setPen(QPen(QColor("#363e47"), 1, Qt.PenStyle.DotLine))
        for fraction in (.25, .5, .75):
            x = left + (right - left) * fraction
            painter.drawLine(QPointF(x, top), QPointF(x, bottom))
        painter.setPen(QColor("#53606c"))
        painter.drawLine(left, bottom, right, bottom)
        if not self.traces:
            return
        maximum = max(1.0, *(float(np.max(values)) for values, _ in self.traces))
        for values, color in self.traces:
            path = QPainterPath()
            for index, value in enumerate(values):
                x = left + (right - left) * index / (len(values) - 1)
                y = bottom - (bottom - top) * float(value) / maximum
                if index:
                    path.lineTo(x, y)
                else:
                    path.moveTo(x, y)
            painter.setPen(QPen(QColor(color), 1.2))
            painter.drawPath(path)
        painter.setPen(QColor(MUTED))
        lower, upper = (f"{item:.6g}" for item in self.interval)
        painter.drawText(left + 1, self.height() - 3, lower)
        painter.drawText(right - painter.fontMetrics().horizontalAdvance(upper), self.height() - 3, upper)


def histogram_data(planes, colors, display):
    finite = planes[np.isfinite(planes)]
    if not finite.size:
        return (0, 1), []
    lower, upper = (0., 1.) if display else (float(np.min(finite)), float(np.max(finite)))
    if lower == upper:
        lower, upper = lower - .5, upper + .5
    interval = lower, upper
    traces = []
    for plane, color in zip(planes, colors):
        values = plane[np.isfinite(plane)]
        counts = np.histogram(values, bins=80, range=interval)[0]
        traces.append((np.log1p(counts), color))
    return interval, traces


@dataclass
class Preview:
    data: np.ndarray
    header: object
    image: QImage
    histogram: tuple


class PreviewSignals(QObject):
    ready = pyqtSignal(int, object)
    failed = pyqtSignal(int, str)


class PreviewJob(QRunnable):
    def __init__(self, revision, path, data, header, science, channel, stretch, displayed_histogram):
        super().__init__()
        self.signals = PreviewSignals()
        self.cancel = Event()
        self.revision = revision
        self.path, self.data, self.header = path, data, header
        self.science, self.channel, self.stretch = science, channel, stretch
        self.displayed_histogram = displayed_histogram

    def run(self):
        try:
            preview = None if self.cancel.is_set() else self.render()
        except Exception as error:
            self.signals.failed.emit(self.revision, str(error) or type(error).__name__)
        else:
            self.signals.ready.emit(self.revision, preview)

    def render(self):
        data, header = self.data, self.header
        if data is None:
            data, header = (read_science_image(self.path, native=True) if self.science
                            else (raster_data(self.path), {}))
        if self.cancel.is_set():
            return None
        samples = data
        height, width = samples.shape[-2:]
        step = max(1, (max(height, width) + 1199) // 1200)
        colors = CURVES
        if samples.ndim == 3 and self.channel >= 0:
            samples = samples[self.channel]
            colors = (colors[self.channel],)
        elif samples.ndim == 2:
            colors = ("#b5a3ff",)
        slab = samples[..., ::step, ::step]
        if self.science:
            slab = slab[..., ::-1, :]
        limits = None
        if self.stretch == "linear":
            if samples.dtype.kind in "iub":
                limits = np.min(samples), np.max(samples)
            else:
                finite = np.isfinite(samples)
                if finite.any():
                    limits = (np.min(samples, where=finite, initial=np.inf),
                              np.max(samples, where=finite, initial=-np.inf))
        shown = stretch_display(slab, self.stretch, limits)
        pixels = np.rint(shown * 255).astype(np.uint8)
        image_format = QImage.Format.Format_Grayscale8
        if pixels.ndim == 3:
            pixels = np.moveaxis(pixels, 0, -1)
            image_format = QImage.Format.Format_RGB888
        pixels = np.ascontiguousarray(pixels)
        qt_image = QImage(pixels.data, pixels.shape[1], pixels.shape[0], pixels.strides[0], image_format).copy()
        for_histogram = shown if self.displayed_histogram else slab
        if for_histogram.ndim == 2:
            for_histogram = for_histogram[None, ...]
        return Preview(data, header, qt_image, histogram_data(for_histogram, colors, self.displayed_histogram))


class FrameView(QWidget):
    preview_failed = pyqtSignal(str)

    def __init__(self, frame, pool):
        super().__init__()
        self.path = frame.path
        self.data = None
        self.pool = pool
        self.active = False
        self.revision = 0
        self.job = None
        self.last_pixel = None
        self.float_display = is_fits(self.path) or is_tiff(self.path)
        self.header = {}
        layout = column(self)
        self.canvas = PreviewCanvas()
        self.canvas.hovered.connect(self.pixel_at)
        layout.addWidget(self.canvas, 1)
        controls = row(margins=(7, 5, 7, 4), spacing=6)
        self.channel = ComboBox()
        self.channel.setObjectName("previewMode")
        self.channel.setSizeAdjustPolicy(ComboBox.SizeAdjustPolicy.AdjustToContents)
        self.channel.setAccessibleName("预览通道")
        self.channel.addItem("全图", -1)
        controls.addWidget(self.channel)
        controls.addWidget(label("拉伸", 11, MUTED))
        self.stretch = ComboBox()
        self.stretch.setObjectName("previewMode")
        self.stretch.setAccessibleName("拉伸模式")
        for key, (name, hint) in STRETCHES.items():
            self.stretch.addItem(name, key)
            self.stretch.setItemData(self.stretch.count() - 1, hint, Qt.ItemDataRole.ToolTipRole)
        if not self.float_display:
            self.stretch.setCurrentIndex(self.stretch.findData("linear"))
        controls.addWidget(self.stretch)
        controls.addStretch()
        layout.addLayout(controls)

        self.hist_mode = ComboBox()
        self.hist_mode.setAccessibleName("直方图数据")
        self.hist_mode.addItems(("原始值", "显示值"))
        self.hist_mode.setObjectName("previewMode")
        graph = row(margins=(7, 0, 7, 3), spacing=5)
        graph.addWidget(label("采样直方图", 11, MUTED))
        graph.addStretch()
        graph.addWidget(self.hist_mode)
        layout.addLayout(graph)
        self.histogram = Histogram()
        layout.addWidget(self.histogram)
        self.status = label("打开图像…", 11, MUTED)
        self.status.setContentsMargins(8, 4, 7, 5)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.status)
        self.summary = ""
        for control in (self.channel, self.stretch, self.hist_mode):
            control.currentIndexChanged.connect(self.render_preview)

    def activate(self):
        self.active = True
        if self.data is None:
            self.render_preview()

    def deactivate(self):
        self.active = False
        self.data = None
        self.last_pixel = None
        self.revision += 1
        if self.job is not None:
            self.job.cancel.set()

    def render_preview(self):
        self.revision += 1
        self.start_preview()

    def start_preview(self):
        if not self.active or self.job is not None:
            return
        args = (self.channel.currentData(), self.stretch.currentData(), self.hist_mode.currentIndex() == 1)
        self.job = PreviewJob(self.revision, self.path, self.data, self.header, self.float_display, *args)
        self.job.signals.ready.connect(self.apply_preview)
        self.job.signals.failed.connect(self.fail_preview)
        self.pool.start(self.job)

    def apply_preview(self, revision, preview):
        self.job = None
        if not self.active:
            return
        if preview is not None:
            self.data, self.header = preview.data, preview.header
        if revision != self.revision:
            self.start_preview()
            return
        if self.data.ndim == 3 and self.channel.count() == 1:
            self.channel.setItemText(0, "合成 RGB")
            for index, name in enumerate("RGB"):
                self.channel.addItem(name, index)
        height, width = self.data.shape[-2:]
        self.summary = f"{width} × {height} px"
        if band := self.header.get("FILTER"):
            self.summary += f"  ·  {band}"
        self.status.setText(self.summary)
        self.status.setToolTip(self.summary)
        self.last_pixel = None
        self.canvas.set_image(QPixmap.fromImage(preview.image))
        self.histogram.assign(*preview.histogram)

    def fail_preview(self, revision, error):
        self.job = None
        if not self.active:
            return
        if revision != self.revision:
            self.start_preview()
            return
        self.summary = error
        self.status.setText(f"无法打开图像 · {error}")
        self.status.setToolTip(error)
        self.preview_failed.emit(error)

    def pixel_at(self, point):
        if point is None or self.data is None:
            if self.last_pixel is not None:
                self.status.setText(self.summary)
                self.status.setToolTip(self.summary)
                self.last_pixel = None
            return
        height, width = self.data.shape[-2:]
        x = min(int(point[0] * width), width - 1)
        y = min(int(point[1] * height), height - 1)
        if self.float_display:
            y = height - 1 - y
        if self.last_pixel == (x, y):
            return
        self.last_pixel = x, y
        values = np.atleast_1d(self.data[..., y, x])
        raw = [str(n) if self.data.dtype.kind in "iu" else f"{n:.8g}" for n in values]
        names = "RGB" if len(raw) == 3 else ("值",)
        readout = f"x {x}  y {y}   " + "   ".join(f"{name} {n}" for name, n in zip(names, raw))
        self.status.setText(readout)
        self.status.setToolTip(readout)
