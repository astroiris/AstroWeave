"""Enter a fixed sky direction and convert it to the atlas and mount's ICRS frame."""

from math import isfinite
import re
import warnings

from astropy import units as u
from astropy.coordinates import Angle, BarycentricMeanEcliptic, FK4, FK5, Galactic, ICRS, SkyCoord
from astropy.time import Time
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QLineEdit

from .ui import ComboBox, MUTED, column, label

FRAMES = {
    "icrs": "赤道 · ICRS", "j2000": "赤道 · FK5 J2000", "date": "赤道 · FK5 当日平春分点",
    "b1950": "赤道 · FK4 B1950", "ecliptic": "黄道 · 质心平黄道 J2000",
    "ecliptic_date": "黄道 · 质心平黄道（当日）", "galactic": "银道 · IAU",
}
EQUATORIAL = {"icrs", "j2000", "date", "b1950"}


def read_angle(value, unit, low, high):
    value = value.strip().replace("−", "-")
    if unit == u.hourangle and re.fullmatch(r"\+?24(?::00?(?::00?(?:\.0+)?)?)?", value):
        return Angle(0, unit)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        try:
            angle = Angle(value, unit=unit)
            number = angle.to_value(unit)
        except (ValueError, TypeError, Warning) as error:
            raise ValueError("请输入十进制数或用冒号分隔的时分秒、度分秒") from error
    if not isfinite(number) or not low <= number <= high + 1e-12:
        raise ValueError(f"坐标值须在 {low} 至 {high} 之间")
    return angle


def to_icrs(system, lon, lat, hours=False, now=None):
    hours = hours and system in EQUATORIAL
    lon = read_angle(lon, u.hourangle if hours else u.deg, 0, 24 if hours else 360)
    lat = read_angle(lat, u.deg, -90, 90)
    epoch = Time.now() if now is None else now
    frames = {
        "icrs": ICRS(), "j2000": FK5(equinox="J2000"), "date": FK5(equinox=epoch),
        "b1950": FK4(equinox="B1950"), "galactic": Galactic(),
        "ecliptic": BarycentricMeanEcliptic(equinox="J2000"),
        "ecliptic_date": BarycentricMeanEcliptic(equinox=epoch),
    }
    return SkyCoord(lon, lat, frame=frames[system]).icrs


class CoordinateDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("按坐标 GoTo")
        self.target = None
        layout = column(self, (16, 14, 16, 12), 7)
        self.system = ComboBox()
        for key, name in FRAMES.items():
            self.system.addItem(name, key)
        self.unit = ComboBox()
        self.unit.addItems(["小时（h）", "角度（°）"])
        self.lon, self.lat, self.name = QLineEdit(), QLineEdit(), QLineEdit()
        self.lon_label, self.lat_label = label(""), label("")
        for widget in (label("坐标系"), self.system, self.lon_label, self.unit, self.lon,
                       self.lat_label, self.lat, label("目标名称（可选）"), self.name):
            layout.addWidget(widget)
        self.lat.setPlaceholderText("例如 +41:16:09 或 +41.2692")
        self.hint = label("", 12, MUTED)
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.apply = actions.button(QDialogButtonBox.StandardButton.Ok)
        self.apply.setText("选为 GoTo 目标")
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        layout.addWidget(actions)
        self.system.currentIndexChanged.connect(self.fields)
        self.unit.currentIndexChanged.connect(self.fields)
        for edit in (self.lon, self.lat, self.name):
            edit.textChanged.connect(self.preview)
        self.fields()

    def fields(self):
        key = self.system.currentData()
        eq = key in EQUATORIAL
        self.unit.setVisible(eq)
        axis = ("赤经", "赤纬") if eq else (("银经 l", "银纬 b") if key == "galactic" else ("黄经 λ", "黄纬 β"))
        self.lon_label.setText(axis[0] if eq else axis[0] + "（°）")
        self.lat_label.setText(axis[1] + "（°）")
        self.lon.setAccessibleName(axis[0])
        self.lat.setAccessibleName(axis[1])
        self.lon.setPlaceholderText("例如 00:42:44 或 0.7122" if eq and self.unit.currentIndex() == 0 else "例如 10.6847°")
        self.preview()

    def preview(self):
        self.target = None
        self.apply.setEnabled(False)
        if not self.lon.text().strip() or not self.lat.text().strip():
            self.hint.setText("")
            return
        try:
            coord = to_icrs(self.system.currentData(), self.lon.text(), self.lat.text(), self.unit.currentIndex() == 0)
        except ValueError as error:
            self.hint.setText(str(error))
            return
        direction = f"ICRS {coord.ra.deg:.6f}°, {coord.dec.deg:+.6f}°"
        self.hint.setText(direction)
        self.target = (self.name.text().strip() or direction, coord.ra.deg, coord.dec.deg)
        self.apply.setEnabled(True)

    def accept(self):
        if self.target is not None:
            super().accept()
