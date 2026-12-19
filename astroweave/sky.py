"""Interactive equatorial atlas using a bundled Stellarium catalogue subset."""

import gzip
import json
import math
from functools import cache

from astropy import units as u
from astropy.coordinates import BarycentricMeanEcliptic, Galactic, ICRS, SkyCoord
import numpy as np
from PyQt6.QtCore import QPointF, QRect, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QRadialGradient
from PyQt6.QtWidgets import QWidget

from . import ASSETS

STAR_NAMES = {
    27989: "参宿四", 24436: "参宿七", 32349: "天狼星", 91262: "织女星",
    97649: "牛郎星", 11767: "北极星", 24608: "五车二", 21421: "毕宿五",
    37279: "南河三", 102098: "天津四", 69673: "大角星",
}

REFERENCE_PLANES = (
    ("equator", "天赤道（ICRS）", "#82caca"),
    ("ecliptic", "黄道（J2000 平黄道）", "#f0b977"),
    ("galactic", "银道面（银纬 0°）", "#d5a0d9"),
)


@cache
def plane_points(key):
    frames = {"equator": ICRS(), "ecliptic": BarycentricMeanEcliptic(equinox="J2000"), "galactic": Galactic()}
    lon = np.linspace(0, 360, 721)
    coords = SkyCoord(lon * u.deg, np.zeros_like(lon) * u.deg, frame=frames[key]).icrs
    return tuple(zip(coords.ra.deg.tolist(), coords.dec.deg.tolist()))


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
    with (ASSETS / "deep_sky.json").open(encoding="utf-8") as file:
        compiled = json.load(file)
    deep_objects = []
    for designation, entry in compiled.items():
        target = (entry["name"], entry["ra"], entry["dec"])
        deep_objects.append((designation, target, entry["common"], -math.inf))
        for name in (target[0], designation, designation.replace(" ", ""), *entry["aliases"]):
            search[name] = target
    with gzip.open(ASSETS / "ngc.json.gz", "rt", encoding="utf-8") as file:
        ngc = json.load(file)
    for designation, ra, dec, magnitude, duplicate, messier in ngc:
        target = search.get(designation)
        if target is None and messier:
            target = search.get(f"M {int(messier)}") or search.get(f"M{int(messier)}")
        if target is None:
            target = (designation, ra, dec)
            if not duplicate:
                deep_objects.append((designation, target, False, magnitude))
        search[designation] = search[designation.replace(" ", "")] = target
    deep_objects.sort(key=lambda entry: math.inf if entry[3] is None else entry[3])
    return stars, names, constellations, search, deep_objects


class SkyAtlas(QWidget):
    view_changed = pyqtSignal(str, str)
    target_picked = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(280)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setAccessibleName("交互星图")
        self.setToolTip("点击选择目标，拖动平移，滚轮缩放")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.stars, self.names, self.constellations, self.targets, self.deep_objects = load_catalogue()
        self.show_grid = True
        self.reference_planes = ()
        self.show_lines = True
        self.show_deep_objects = True
        self.show_deep_labels = True
        self.drag = None
        self.moved = False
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

    def highlight(self, target):
        self.target = target
        self.update()

    def project(self, ra, dec):
        scale = self.width() / self.field
        return QPointF(self.width() / 2 - ra_delta(ra, self.ra) * scale,
                       self.height() / 2 - (dec - self.dec) * scale)

    def visible_deep_objects(self):
        half_width = self.field / 2
        half_height = half_width * self.height() / max(self.width(), 1)
        magnitude_limit = 9 if self.field >= 74 else 12 if self.field >= 24 else 15
        for designation, target, common, magnitude in self.deep_objects:
            _, ra, dec = target
            if abs(dec - self.dec) > half_height or abs(ra_delta(ra, self.ra)) > half_width:
                continue
            if (magnitude is None and self.field <= 12) or (
                    magnitude is not None and magnitude <= magnitude_limit):
                yield designation, target, common

    def refresh(self):
        self.view_changed.emit(coordinates(self.ra, self.dec), f"视场 {self.field:.0f}°")
        self.update()

    def zoom(self, factor):
        self.field = max(8.0, min(174.0, self.field * factor))
        self.refresh()

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.pixelDelta().y() * 8
        if delta:
            exponent = max(-48, min(48, -delta / 120))
            self.zoom(1.2 ** exponent)
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag = event.position()
            self.moved = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            offset = event.position() - self.drag
            if not self.moved and offset.manhattanLength() < 5:
                return
            self.moved = True
            self.drag = event.position()
            degrees_per_pixel = self.field / max(self.width(), 1)
            self.ra = (self.ra + offset.x() * degrees_per_pixel) % 360
            self.dec = max(-90, min(90, self.dec + offset.y() * degrees_per_pixel))
            self.refresh()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self.drag is not None and not self.moved and (event.position() - self.drag).manhattanLength() < 5:
                self.pick_target(event.position())
            self.drag = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)

    def hideEvent(self, event):
        self.drag = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().hideEvent(event)

    def pick_target(self, position):
        scale = max(self.width(), 1) / self.field
        ra = (self.ra + (self.width() / 2 - position.x()) / scale) % 360
        dec = self.dec + (self.height() / 2 - position.y()) / scale
        limit = 8 / scale
        candidates = []
        for star_ra, star_dec, magnitude, _, hip in self.stars:
            if abs(star_dec - dec) > limit or abs(ra_delta(star_ra, ra)) > limit:
                continue
            name = STAR_NAMES.get(hip) or self.names.get(hip) or (
                f"HIP {hip}" if hip else f"恒星 · {coordinates(star_ra, star_dec)}")
            candidates.append((magnitude, (name, star_ra, star_dec)))
        if self.show_deep_objects:
            candidates.extend((-2000, target) for _, target, _ in self.visible_deep_objects()
                              if abs(target[2] - dec) <= limit and abs(ra_delta(target[1], ra)) <= limit)
        nearby = []
        for magnitude, target in candidates:
            point = self.project(*target[1:])
            distance = (point.x() - position.x()) ** 2 + (point.y() - position.y()) ** 2
            if distance <= 64:
                nearby.append((distance, magnitude, target))
        if nearby:
            self.target_picked.emit(min(nearby)[2])

    def paintEvent(self, _event):
        key = (self.size(), self.devicePixelRatioF(), self.ra, self.dec, self.field,
               self.show_grid, self.show_lines, self.show_deep_objects, self.show_deep_labels, self.reference_planes, self.target)
        if key != self.render_key:
            ratio = self.devicePixelRatioF()
            rendered = QPixmap(self.size() * ratio)
            rendered.setDevicePixelRatio(ratio)
            source = QPainter(rendered)
            try:
                self.paint_sky(source)
            finally:
                source.end()
            self.rendered = rendered
            self.render_key = key
        painter = QPainter(self)
        try:
            painter.drawPixmap(self.rect(), self.rendered)
        finally:
            painter.end()

    def paint_sky(self, painter):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width, height = self.width(), self.height()
        scale = width / self.field
        center_x, center_y = width / 2, height / 2

        project = self.project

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

        for key, caption, color in REFERENCE_PLANES:
            if key not in self.reference_planes:
                continue
            painter.setPen(QPen(QColor(color), 1.2, Qt.PenStyle.DashLine))
            points = iter(plane_points(key))
            previous = project(*next(points))
            labeled = False
            for coords in points:
                point = project(*coords)
                if abs(point.x() - previous.x()) < 180 * scale:
                    painter.drawLine(previous, point)
                    if not labeled and 12 < point.x() < width - 130 and 22 < point.y() < height - 25:
                        painter.drawText(point + QPointF(4, -4), caption)
                        labeled = True
                previous = point

        if self.show_lines:
            for name, ra, dec, paths in self.constellations:
                painter.setPen(QPen(QColor("#6273ad"), 1.05))
                for path in paths:
                    for start, end in zip(path, path[1:]):
                        a, b = project(*start), project(*end)
                        if abs(a.x() - b.x()) < 180 * scale:
                            painter.drawLine(a, b)
                point = project(ra, dec)
                if self.rect().contains(point.toPoint()) and (name, ra, dec) != self.target:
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
            if name and magnitude < 1150 and (name, ra, dec) != self.target:
                painter.setPen(neutral)
                painter.drawText(point + QPointF(7, 12), name)
                painter.setPen(Qt.PenStyle.NoPen)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#c79ce1"), 1))
        if self.show_deep_objects:
            label_cells = set()
            for designation, target, common in self.visible_deep_objects():
                if target == self.target:
                    continue
                point = project(*target[1:])
                if not self.rect().contains(point.toPoint()):
                    continue
                painter.drawRect(QRectF(point.x() - 3, point.y() - 3, 6, 6))
                cell = (int(point.x() / 68), int(point.y() / 18))
                if self.show_deep_labels and cell not in label_cells and (self.field < 24 or (common and self.field < 74)):
                    label_cells.add(cell)
                    painter.drawText(point + QPointF(6, -5), designation)
        if self.target:
            name, ra, dec = self.target
            point = project(ra, dec)
            painter.setPen(QPen(QColor("#8ecbfa"), 1.3))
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
                         "Stellarium · OpenNGC · ICRS")
