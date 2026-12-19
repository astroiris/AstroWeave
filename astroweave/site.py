"""Local observing site and horizontal coordinates."""

from astropy import units as u
from astropy.coordinates import AltAz, EarthLocation, SkyCoord
from astropy.time import Time
from astropy.utils import iers

from .parameters import Parameter as P

SITE_FIELDS = (
    P("enabled", "在星图显示地平坐标", False),
    P("name", "观测地点名称", ""),
    P("latitude", "纬度（北为正）", 0.0, -90, 90, " °"),
    P("longitude", "经度（东为正）", 0.0, -180, 180, " °"),
    P("elevation", "海拔", 0.0, -500, 9000, " m"),
)


def site_settings(settings):
    return {parameter.key: settings.value("site/" + parameter.key, parameter.default, type=type(parameter.default))
            for parameter in SITE_FIELDS}


def horizontal(target, site, clock=None):
    _, ra, dec = target
    location = EarthLocation.from_geodetic(site["longitude"] * u.deg, site["latitude"] * u.deg,
                                            site["elevation"] * u.m)
    frame = AltAz(obstime=clock if clock is not None else Time.now(), location=location)
    equatorial = SkyCoord(ra=ra * u.deg, dec=dec * u.deg, frame="icrs")
    with iers.conf.set_temp("auto_download", False):
        position = equatorial.transform_to(frame)
    return position.alt.deg, position.az.deg
