"""Image display with a live readout of original pixel values and sky position."""

from math import floor, isfinite

from astropy import units as u
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPixmap
from PyQt6.QtWidgets import QWidget

from .ui import MUTED


class ImageCanvas(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(240)
        self.setMouseTracking(True)
        self.pixmap = QPixmap()
        self.frame = None
        self.hover = None
        self.setAccessibleName("图像预览及像素读数")

    def show_frame(self, frame):
        pixels = frame.preview
        height, width = pixels.shape[:2]
        mode = QImage.Format.Format_Grayscale8 if pixels.ndim == 2 else QImage.Format.Format_RGB888
        image = QImage(pixels.data, width, height, pixels.strides[0], mode).copy()
        self.show_image(image, frame)

    def show_image(self, image, frame=None):
        self.frame = frame
        self.hover = None
        self.pixmap = QPixmap.fromImage(image)
        self.update()

    def image_rect(self):
        size = self.pixmap.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        target = QRect(0, 0, size.width(), size.height())
        target.moveCenter(self.rect().center())
        return target

    def point_info(self, position):
        target = self.image_rect()
        if self.frame is None or not target.contains(floor(position.x()), floor(position.y())):
            return ()
        height, width = self.frame.pixels.shape[-2:]
        x = floor((position.x() - target.x()) * width / target.width())
        row = floor((position.y() - target.y()) * height / target.height())
        y = height - 1 - row
        values = "   ".join(f"{name} {value:.7g}" for name, value in self.frame.channels_at(x, y))
        if "*" in values:
            values += "  (*邻域估算)"
        lines = [f"像素 ({x}, {row})   {values}"]
        if self.frame.wcs is None:
            lines.append("天球坐标 · 等待图像解算")
        else:
            try:
                wcs = self.frame.wcs
                sky = wcs.pixel_to_world(x, y).icrs
                if not isfinite(sky.ra.deg) or not isfinite(sky.dec.deg):
                    raise ValueError("invalid sky coordinates")
                ra = sky.ra.to_string(unit=u.hourangle, sep=":", precision=2, pad=True)
                dec = sky.dec.to_string(unit=u.deg, sep=":", precision=1, pad=True, alwayssign=True)
                sx = sky.separation(wcs.pixel_to_world(x + 1, y)).arcsec
                sy = sky.separation(wcs.pixel_to_world(x, y + 1)).arcsec
                lines += [f"ICRS   RA {ra}   Dec {dec}", f"像素比例 {sx:.3f} × {sy:.3f} ″/px"]
            except (ValueError, TypeError, AttributeError):
                lines.append("此点没有有效天球坐标")
        return lines

    def mouseMoveEvent(self, event):
        self.hover = event.position()
        self.update()

    def leaveEvent(self, event):
        self.hover = None
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event):
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), QColor("#15171a"))
            if self.pixmap.isNull():
                painter.setPen(QColor(MUTED))
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "等待图像")
                return
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(self.image_rect(), self.pixmap)
            if self.hover is not None:
                self.draw_readout(painter, self.point_info(self.hover))
        finally:
            painter.end()

    def draw_readout(self, painter, lines):
        if not lines:
            return
        metrics = painter.fontMetrics()
        width = min(self.width() - 16, max(metrics.horizontalAdvance(line) for line in lines) + 18)
        height = len(lines) * metrics.lineSpacing() + 12
        box = QRect(self.width() - width - 8, self.height() - height - 8, width, height)
        painter.fillRect(box, QColor(15, 19, 24, 226))
        painter.setPen(QColor("#e8eef7"))
        for index, line in enumerate(lines):
            text = metrics.elidedText(line, Qt.TextElideMode.ElideRight, width - 18)
            painter.drawText(box.x() + 9, box.y() + 6 + metrics.ascent() + index * metrics.lineSpacing(), text)
