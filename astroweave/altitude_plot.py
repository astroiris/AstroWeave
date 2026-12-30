"""Selected target's altitude, usable intervals and reserved time in local time."""

from datetime import datetime
from time import time

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import QApplication, QToolTip, QWidget

from .ui import ACCENT, MUTED, theme_color
from .visibility import visible_windows


class AltitudePlot(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(118)
        self.setMaximumHeight(224)
        self.setMouseTracking(True)
        self.setAccessibleName("目标高度曲线、最低高度、观测窗口与计划时段")
        self.sky = self.track = self.entry = None

    def display(self, sky, track, minimum, twilight, entry=None):
        self.sky, self.track, self.entry = sky, track, entry
        self.minimum, self.twilight = minimum, twilight
        self.update()

    def mouseMoveEvent(self, event):
        if self.track is None:
            return
        fraction = (event.position().x() - 36) / max(1, self.width() - 60)
        times = self.sky.times
        i = round(min(1, max(0, fraction)) * (len(times) - 1))
        status = "可拍" if any(a <= times[i] <= b for a, b in self.track.windows) else "窗口外"
        QToolTip.showText(event.globalPosition().toPoint(),
                          f"{datetime.fromtimestamp(times[i]):%m-%d %H:%M} · 高度 {self.track.alt[i]:.1f}°"
                          f" · 太阳 {self.sky.sun[i]:.1f}° · {status}", self)

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            self.draw(painter)
        finally:
            painter.end()

    def draw(self, painter):
        theme = QApplication.instance().property("interfaceTheme")

        def color(text):
            return QColor(theme_color(text, theme))

        painter.fillRect(self.rect(), color("#181d22"))
        painter.setPen(color(MUTED))
        if self.track is None:
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "选择目标，查看高度曲线")
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = painter.font()
        font.setPixelSize(11)
        painter.setFont(font)
        times, alt = self.sky.times, self.track.alt
        start, last = times[0], times[-1]
        left, top = 36., 10.
        w, h = max(1., self.width() - 60.), max(1., self.height() - 38.)

        def x(stamp):
            return left + (stamp - start) / max(1, last - start) * w

        def y(deg):
            return top + (90 - deg) / 90 * h

        for a, b in visible_windows(self.sky.sun > self.twilight, times):
            painter.fillRect(QRectF(x(a), top, x(b) - x(a), h), color("#342f28"))
        for a, b in self.track.windows:
            painter.fillRect(QRectF(x(a), top, x(b) - x(a), h), color("#1e3744"))
        for degree in (0, 30, 60, 90):
            painter.setPen(color(MUTED))
            painter.drawText(QPointF(6, y(degree) + 4), f"{degree}°")
            painter.setPen(QPen(color("#3e4b55"), 1, Qt.PenStyle.DotLine))
            painter.drawLine(QPointF(left, y(degree)), QPointF(left + w, y(degree)))
        ticks = max(2, min(10, int(w / 70)))
        interval = next(item for item in (300, 600, 900, 1800, 3600, 7200, 10800, 14400, 21600, 43200)
                        if item >= (last - start) / ticks)
        first = datetime.fromtimestamp(start)
        offset = (first.hour * 3600 + first.minute * 60 + first.second) % interval
        stamps = list(range(int(start) + (-offset % interval), int(last) + 1, interval))
        for stamp in stamps:
            painter.setPen(color(MUTED))
            painter.drawText(QPointF(x(stamp) - 16, top + h + 21), datetime.fromtimestamp(stamp).strftime("%H:%M"))
        painter.save()
        painter.setClipRect(QRectF(left, top, w, h + 2))
        painter.setPen(QPen(color("#e9b462"), 1.3, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(left, y(self.minimum)), QPointF(left + w, y(self.minimum)))
        painter.setPen(QPen(color(ACCENT), 2))
        painter.drawPolyline(QPolygonF([QPointF(x(t), y(d)) for t, d in zip(times, alt)]))
        if self.entry and self.entry.scheduled:
            a, b = self.entry.begin, self.entry.end
            painter.fillRect(QRectF(x(a), y(0) - 6, max(2., x(b) - x(a)), 6), color("#62d6b6"))
            painter.setPen(QPen(color("#62d6b6"), 2.7))
            mask = (times >= a) & (times <= b)
            painter.drawPolyline(QPolygonF([QPointF(x(t), y(d)) for t, d in zip(times[mask], alt[mask])]))
        now = min(last, max(start, time()))
        painter.setPen(QPen(color("#e6f5ff"), 1))
        painter.drawLine(QPointF(x(now), top), QPointF(x(now), top + h))
        painter.restore()
