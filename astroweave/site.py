"""Local observing site and horizontal coordinates."""

from math import isfinite

from astropy import units as u
from astropy.coordinates import AltAz, EarthLocation, SkyCoord
from astropy.time import Time

from .earth_orientation import offline_iers
from .parameters import Parameter as P

SITE_FIELDS = (
    P("enabled", "在星图显示地平坐标", False),
    P("name", "观测地点名称", ""),
    P("latitude", "纬度（北为正）", 0.0, -90, 90, " °"),
    P("longitude", "经度（东为正）", 0.0, -180, 180, " °"),
    P("elevation", "海拔", 0.0, -500, 9000, " m"),
)


_NUMBERS = {p.key: p for p in SITE_FIELDS if isinstance(p.default, float)}


def site_number(settings, key):
    """Keep a real zero distinct from an absent or unreadable coordinate."""
    field = _NUMBERS[key]
    path = "site/" + key
    if not settings.contains(path):
        if key == "elevation":
            return field.default
        raise ValueError(f"观测地点缺少{field.name}，请先填写并保存")
    # Settings.value(type=float) normally recovers damaged UI preferences
    # with the field default. Using that default here could move the site.
    raw = settings.value(path)
    if type(raw) in (str, int, float):
        try:
            value = float(raw)
        except (ValueError, OverflowError):
            pass
        else:
            if isfinite(value) and field.minimum <= value <= field.maximum:
                return value
    raise ValueError(f"观测地点的{field.name}无效，请填写 {field.minimum} 到 {field.maximum}{field.unit} 并保存")


def site_settings(settings):
    return {p.key: site_number(settings, p.key) if p.key in _NUMBERS
            else settings.value("site/" + p.key, p.default, type=type(p.default))
            for p in SITE_FIELDS}


def horizontal(target, site, clock=None):
    _, ra, dec = target
    location = EarthLocation.from_geodetic(site["longitude"] * u.deg, site["latitude"] * u.deg,
                                            site["elevation"] * u.m)
    frame = AltAz(obstime=clock if clock is not None else Time.now(), location=location)
    equatorial = SkyCoord(ra=ra * u.deg, dec=dec * u.deg, frame="icrs")
    with offline_iers():
        position = equatorial.transform_to(frame)
    return position.alt.deg, position.az.deg


def longitude_difference(a, b):
    return abs((a - b + 180) % 360 - 180)


def mount_site(vector):
    """INDI GEOGRAPHIC_COORD longitude is east-positive in [0,360)."""
    from .indi import EquipmentError

    if vector is None or vector.state not in ("Ok", "Idle"):
        raise EquipmentError("赤道仪未提供稳定的观测地点，请核对设备位置")
    try:
        lat = float(vector.values["LAT"])
        lon = float(vector.values["LONG"])
        elevation = float(vector.values.get("ELEV", 0))
    except (KeyError, ValueError, TypeError, OverflowError) as error:
        raise EquipmentError("赤道仪回报的观测地点不完整") from error
    if not (-90 <= lat <= 90 and -180 <= lon <= 360 and -500 <= elevation <= 9000):
        raise EquipmentError("赤道仪回报的经纬度或海拔无效，请核对观测地点")
    return {"latitude": lat, "longitude": (lon + 180) % 360 - 180, "elevation": elevation}


def read_mount_site(rig, cancel):
    from .indi import EquipmentError, IndiClient

    device = rig["names"]["mount"]
    if not device:
        raise EquipmentError("请先在设备页选择并连接赤道仪")
    with IndiClient(rig["host"], rig["port"], cancel) as client:
        if not client.equipment(device).connected:
            raise EquipmentError("赤道仪未连接，无法读取观测地点")
        return mount_site(client.property(device, "GEOGRAPHIC_COORD"))


def compare_mount_site(client, device, site):
    from .indi import EquipmentError

    vector = client.vectors.get((device, "GEOGRAPHIC_COORD"))
    if vector is None:
        return False
    reported = mount_site(vector)
    # Some drivers round geographic coordinates to arcminutes. A materially
    # different site is a stop condition, never an instruction to rewrite it.
    if (abs(reported["latitude"] - site["latitude"]) > .05
            or longitude_difference(reported["longitude"], site["longitude"]) > .05):
        raise EquipmentError(f"赤道仪地点 {reported['latitude']:.4f}°, {reported['longitude']:.4f}° 与计划地点不符，"
                             "请核对「设置 → 观测地点」和驱动后重新编排")
    return True
