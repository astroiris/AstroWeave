"""Shared catalogue and coordinate input for the planner, sky atlas and CLI."""

from math import asin, cos, degrees, isfinite, radians, sin, sqrt
import re

from astropy import units as u
from astropy.coordinates import AltAz, EarthLocation, SkyCoord
from astropy.time import Time

from .coordinate_target import read_angle, to_icrs
from .earth_orientation import offline_iers
from .sky import catalogue, object_key

MAX_TARGETS = 32
COORDINATES = {
    "radec": ("赤经赤纬 · 角度", "赤经 (°)", "赤纬 (°)", "10.6847", "+41.2691"),
    "hms": ("赤经赤纬 · 小时", "赤经 (h)", "赤纬 (°)", "00:42:44", "+41:16:09"),
    "galactic": ("银道坐标", "银经 l (°)", "银纬 b (°)", "121.17", "−21.57"),
    "altaz": ("高度方位", "高度角 (°)", "方位角 (°)", "45", "180"),
    "ecliptic": ("黄道坐标", "黄经 λ (°)", "黄纬 β (°)", "27.85", "+33.35"),
}


def location_for(site):
    values = tuple(site.get(key) for key in ("longitude", "latitude", "elevation"))
    limits = ((-180, 180), (-90, 90), (-500, 9000))
    if any(type(value) not in (int, float) or not low <= value <= high
           for value, (low, high) in zip(values, limits)):
        raise ValueError("观测地点无效，请检查经度、纬度和海拔")
    return EarthLocation.from_geodetic(values[0] * u.deg, values[1] * u.deg, values[2] * u.m)


def coordinate_target(system, first, second, site, timestamp, name=""):
    """Horizontal input is altitude FIRST. Freeze the inertial direction now."""
    if system not in COORDINATES:
        raise ValueError("请选择坐标类型")
    if not first.strip() or not second.strip():
        raise ValueError("请填写两个坐标值")
    # Do not quietly reinterpret a sexagesimal right ascension as degrees.
    if system == "radec" and ":" in first:
        raise ValueError("十进制赤经请用度数，时分秒请选择「赤经赤纬 · 小时」或 hms")
    if system == "altaz":
        altitude = read_angle(first, u.deg, -90, 90)
        azimuth = read_angle(second, u.deg, 0, 360)
        frame = AltAz(location=location_for(site), obstime=Time(timestamp, format="unix"), pressure=0*u.hPa)
        with offline_iers():
            coord = SkyCoord(az=azimuth, alt=altitude, frame=frame).icrs
    else:
        coord = to_icrs("icrs" if system in ("hms", "radec") else system, first, second, system == "hms")
    ra, dec = float(coord.ra.deg), float(coord.dec.deg)
    if not isfinite(ra) or not isfinite(dec):
        raise ValueError("坐标转换失败，请检查观测时间和地点")
    return name.strip() or f"RA {ra:.5f}° Dec {dec:+.5f}°", ra, dec


def resolve_targets(text, *, unique=True):
    library = catalogue()
    targets = []
    seen = set()
    for name in re.split(r"[,，、;；\n]+", text):
        name = name.strip()
        if not name:
            continue
        target = library.exact(name)
        if not target:
            raise ValueError(f"星表未找到唯一目标 {name} · {library.missing(name)}")
        if not unique or target not in seen:
            targets.append(target)
        seen.add(target)
        if len(seen) > MAX_TARGETS:
            raise ValueError(f"每次最多编排 {MAX_TARGETS} 个不同目标")
        if len(targets) > 1000:
            raise ValueError("目标清单超过 1000 条")
    if not targets:
        raise ValueError("请输入目标编号或坐标")
    return targets


def separation(a, b):
    """Great-circle angle in degrees, stable near the poles and RA wrap."""
    _, x, y = a
    _, p, q = b
    value = sin(radians(y - q) / 2)**2 + cos(radians(y))*cos(radians(q))*sin(radians(x - p) / 2)**2
    return degrees(2 * asin(sqrt(min(1, max(0, value)))))


def merge_targets(current, additions):
    result, repeated = list(current), []
    library = catalogue()

    def key(name):
        matched = library.exact(name)
        return object_key(matched[0] if matched else name)

    names = {key(other[0]) for other in current}
    for name, ra, dec in additions:
        if (not isinstance(name, str) or not name.strip() or len(name) > 128 or not name.isprintable()
                or type(ra) not in (int, float) or type(dec) not in (int, float)
                or not 0 <= ra <= 360 or not -90 <= dec <= 90):
            raise ValueError("目标的名称或坐标无效，请核对赤经和赤纬")
        target = name.strip(), ra % 360, dec
        if any(separation(target, other) * 3600 < 5 for other in result):
            repeated.append(name)
            continue
        identifier = key(name)
        if identifier in names:
            raise ValueError(f"同名目标 {name} 指向不同位置，请改名或核对坐标")
        names.add(identifier)
        result.append(target)
        if len(result) > MAX_TARGETS:
            raise ValueError(f"每次最多编排 {MAX_TARGETS} 个不同目标")
    return result, repeated


def parse_targets(text, site, timestamp):
    """One coordinate entry per line, or a comma-separated list of catalogue IDs."""
    result = []
    lines = text.splitlines()
    if len(lines) > 1000:
        raise ValueError("目标清单超过 1000 行")
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split(maxsplit=3)
        system = fields[0].casefold()
        try:
            if system in COORDINATES:
                if len(fields) < 3:
                    raise ValueError("请按「坐标类型 值1 值2 可选名称」填写")
                result.append(coordinate_target(system, fields[1], fields[2], site, timestamp,
                                                fields[3] if len(fields) == 4 else ""))
            else:
                result.extend(resolve_targets(line, unique=False))
            if len(result) > 1000:
                raise ValueError("目标清单超过 1000 条")
        except ValueError as error:
            raise ValueError(f"第 {number} 行 · {error}") from error
    if not result:
        raise ValueError("请输入目标编号或坐标")
    return result
