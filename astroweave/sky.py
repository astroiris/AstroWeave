"""Interactive equatorial atlas using a bundled Stellarium catalogue subset."""

import gzip
import json
import math
from functools import cache

from PyQt6.QtCore import QPointF, QRect, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QRadialGradient
from PyQt6.QtWidgets import QWidget

from . import ASSETS

STAR_NAMES = {
    27989: "参宿四", 24436: "参宿七", 32349: "天狼星", 91262: "织女星",
    97649: "牛郎星", 11767: "北极星", 24608: "五车二", 21421: "毕宿五",
    37279: "南河三", 102098: "天津四", 69673: "大角星",
}


def ra_delta(ra, center):
    return (ra - center + 180) % 360 - 180


def coordinates(ra, dec):
    hours, minutes = divmod(round(ra * 4) % 1440, 60)
    return f"RA {hours:02d}ʰ {minutes:02d}ᵐ   Dec {dec:+.1f}°"


@cache
def load_catalogue():
    with gzip.open(ASSETS / "sky.json.gz", "rt", encoding="utf-8") as file:
        data = json.load(file)
    stars = data["stars"]
    by_hip = {}
    for star in stars:
        if star[4]:
            by_hip.setdefault(star[4], star)

    names = {int(hip): name for hip, name in data["names"].items()}
    search = {}
    for hip, star in by_hip.items():
        designation = f"HIP {hip}"
        names_for_star = (STAR_NAMES.get(hip), names.get(hip), designation)
        target = (next(name for name in names_for_star if name), *star[:2])
        for name in names_for_star:
            if name:
                search[name] = target

    constellations = []
    for abbreviation, latin, english, name, lines in data["constellations"]:
        path = [[by_hip[hip][:2] for hip in line] for line in lines]
        anchor = path[0][0][0]
        points = [by_hip[hip] for hip in dict.fromkeys(hip for line in lines for hip in line)]
        ra = (anchor + sum(ra_delta(star[0], anchor) for star in points) / len(points)) % 360
        dec = sum(star[1] for star in points) / len(points)
        for key in (name, latin, english, abbreviation):
            search[key] = (name, ra, dec)
        constellations.append((name, ra, dec, path))
    return stars, names, constellations, search


class SkyAtlas(QWidget):
    view_changed = pyqtSignal(str, str)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(280)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setAccessibleName("交互星图")
        self.setToolTip("拖动平移，滚轮缩放")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.stars, self.names, self.constellations, self.targets = load_catalogue()
        self.show_grid = True
        self.show_lines = True
        self.drag = None
        self.render_key = None
        self.rendered = QPixmap()
        self.reset()

    def reset(self):
        self.ra, self.dec, self.field = 84.0, 2.0, 96.0
        self.target = None
        self.refresh()

    def center_on(self, target):
        self.target = target
        _, self.ra, self.dec = target
        self.field = 64.0
        self.refresh()

    def refresh(self):
        self.view_changed.emit(coordinates(self.ra, self.dec), f"视场 {self.field:.0f}°")
        self.update()

    def zoom(self, factor):
        self.field = max(8.0, min(174.0, self.field * factor))
        self.refresh()

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.pixelDelta().y() * 8
        if delta:
            self.zoom(1.2 ** (-delta / 120))
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            offset = event.position() - self.drag
            self.drag = event.position()
            degrees_per_pixel = self.field / max(self.width(), 1)
            self.ra = (self.ra + offset.x() * degrees_per_pixel) % 360
            self.dec = max(-90, min(90, self.dec + offset.y() * degrees_per_pixel))
            self.refresh()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)

    def hideEvent(self, event):
        self.drag = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().hideEvent(event)

    def paintEvent(self, _event):
        key = (self.size(), self.devicePixelRatioF(), self.ra, self.dec, self.field,
               self.show_grid, self.show_lines, self.target)
        if key != self.render_key:
            ratio = self.devicePixelRatioF()
            self.rendered = QPixmap(self.size() * ratio)
            self.rendered.setDevicePixelRatio(ratio)
            source = QPainter(self.rendered)
            self.paint_sky(source)
            source.end()
            self.render_key = key
        painter = QPainter(self)
        painter.drawPixmap(self.rect(), self.rendered)

    def paint_sky(self, painter):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width, height = self.width(), self.height()
        scale = width / self.field
        center_x, center_y = width / 2, height / 2

        def project(ra, dec):
            return QPointF(center_x - ra_delta(ra, self.ra) * scale, center_y - (dec - self.dec) * scale)

        background = QRadialGradient(center_x, center_y, width * 0.75)
        background.setColorAt(0, QColor("#151b39"))
        background.setColorAt(0.72, QColor("#0d1329"))
        background.setColorAt(1, QColor("#0a0f20"))
        painter.fillRect(self.rect(), background)
        font = QFont(self.font())
        font.setPixelSize(11)
        painter.setFont(font)

        if self.show_grid:
            grid_pen = QPen(QColor("#29334c"), 1, Qt.PenStyle.DotLine)
            grid_labels = QColor("#8795b2")
            step = 30 if self.field > 125 else 15 if self.field > 45 else 5 if self.field > 18 else 2
            top = max(0.0, project(self.ra, 90).y())
            bottom = min(float(height), project(self.ra, -90).y())
            for ra in range(0, 360, step):
                x = project(ra, self.dec).x()
                if 0 <= x < width:
                    painter.setPen(grid_pen)
                    painter.drawLine(QPointF(x, top), QPointF(x, bottom))
                    painter.setPen(grid_labels)
                    mark = f"{ra // 15}ʰ" if ra % 15 == 0 else f"{ra}°"
                    painter.drawText(QPointF(x + 5, max(15, top + 13)), mark)
            for dec in range(-90, 91, step):
                y = project(self.ra, dec).y()
                if 0 <= y < height:
                    painter.setPen(grid_pen)
                    painter.drawLine(QPointF(0, y), QPointF(width, y))
                    painter.setPen(grid_labels)
                    painter.drawText(QPointF(9, y - 5), f"{dec:+d}°")

        if self.show_lines:
            for name, ra, dec, paths in self.constellations:
                painter.setPen(QPen(QColor("#6273ad"), 1.05))
                for path in paths:
                    for start, end in zip(path, path[1:]):
                        a, b = project(*start), project(*end)
                        if abs(a.x() - b.x()) < 180 * scale:
                            painter.drawLine(a, b)
                point = project(ra, dec)
                if self.rect().contains(point.toPoint()):
                    painter.setPen(QColor("#a7b8eb"))
                    painter.drawText(point + QPointF(8, -8), name)

        painter.setPen(Qt.PenStyle.NoPen)
        faint = QColor("#6c7fa6")
        neutral = QColor("#d7e4ff")
        warm = QColor("#f9d7b6")
        cool = QColor("#9dc7ff")
        visible_dec = center_y / scale
        for ra, dec, magnitude, color, hip in reversed(self.stars):
            if abs(dec - self.dec) > visible_dec or abs(ra_delta(ra, self.ra)) > self.field / 2:
                continue
            point = project(ra, dec)
            radius = max(0.55, min(4, 3.3 - magnitude / 2400))
            if magnitude < 1300:
                halo = QRadialGradient(point, radius * 3.8)
                halo.setColorAt(0, QColor(164, 186, 255, 150))
                halo.setColorAt(1, QColor(164, 186, 255, 0))
                painter.setBrush(halo)
                painter.drawEllipse(point, radius * 3.8, radius * 3.8)
            shade = faint if magnitude > 5000 else warm if color > 780 else cool if color < 150 else neutral
            painter.setBrush(shade)
            painter.drawEllipse(point, radius, radius)
            name = STAR_NAMES.get(hip) or self.names.get(hip)
            if name and magnitude < 1150:
                painter.setPen(neutral)
                painter.drawText(point + QPointF(7, 12), name)
                painter.setPen(Qt.PenStyle.NoPen)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.target:
            name, ra, dec = self.target
            point = project(ra, dec)
            painter.setPen(QPen(QColor("#c8b7ff"), 1.3))
            painter.drawEllipse(point, 10, 10)
            painter.drawText(point + QPointF(13, -9), name)
        else:
            painter.setPen(QPen(QColor("#828bbd"), 1))
            for a, b in ((-10, -4), (4, 10)):
                painter.drawLine(QPointF(center_x + a, center_y), QPointF(center_x + b, center_y))
                painter.drawLine(QPointF(center_x, center_y + a), QPointF(center_x, center_y + b))

        painter.setPen(QColor("#a4b3d8"))
        painter.drawText(QRect(0, height - 29, width - 11, 24),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                         "Stellarium v25.4  ·  ICRS / J2016")
