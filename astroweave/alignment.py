"""Determine the local equatorial mount axis from three plate-solved exposures."""

from dataclasses import dataclass
from math import atan2, degrees

from astropy import units as u
from astropy.coordinates import AltAz, EarthLocation, SkyCoord
from astropy.time import Time
from astropy.utils import iers
import numpy as np

from .plates import center_and_scale


@dataclass(frozen=True)
class AlignmentError:
    altitude: float
    azimuth: float
    total: float
    north: bool

    def description(self):
        azimuth_direction = "顺时针" if self.azimuth >= 0 else "逆时针"
        altitude_direction = "抬高" if self.altitude >= 0 else "降低"
        pole = "北天极" if self.north else "南天极"
        return (f"{pole} · 总偏差 {self.total:.2f}′\n"
                f"高度轴 {altitude_direction} {abs(self.altitude):.2f}′\n"
                f"方位轴 {azimuth_direction} {abs(self.azimuth):.2f}′（俯视）")


def alignment_sample(frame):
    if frame.wcs is None:
        raise ValueError("校准需要解算成功的图像")
    center, _, _ = center_and_scale(frame)
    date = frame.header.get("DATE-AVG") or frame.header.get("DATE-OBS")
    if not date:
        raise ValueError("FITS 缺少 DATE-OBS 或 DATE-AVG，无法校正地球自转")
    time = Time(date, scale="utc")
    if not frame.header.get("DATE-AVG"):
        time += float(frame.header.get("EXPTIME", frame.header.get("EXPOSURE", 0))) / 2 * u.s
    return center, time


def polar_error(samples, site):
    location = EarthLocation.from_geodetic(site["longitude"] * u.deg, site["latitude"] * u.deg,
                                           site["elevation"] * u.m)
    vectors = []
    with iers.conf.set_temp("auto_download", False):
        for center, time in samples:
            position = center.transform_to(AltAz(obstime=time, location=location))
            vectors.append(position.cartesian.xyz.value)
    # Three points on the same declination circle define the RA rotation axis.
    first, second, third = vectors
    a, b = second - first, third - first
    axis = np.cross(a, b)
    norm = np.linalg.norm(axis)
    if min(np.linalg.norm(a), np.linalg.norm(b), np.linalg.norm(third - second)) < .06 or norm < .0015:
        raise ValueError("三个取样点过近或几乎共线。请保持赤纬固定，加大两次赤经转动角度")
    axis /= norm
    latitude = site["latitude"]
    north = latitude >= 0
    target_alt = abs(latitude)
    target_az = 0 if north else 180
    pole = SkyCoord(alt=target_alt*u.deg, az=target_az*u.deg, frame="altaz")
    if np.dot(axis, pole.cartesian.xyz.value) < 0:
        axis *= -1
    x, y, z = axis
    altitude = degrees(atan2(z, np.hypot(x, y)))
    azimuth = degrees(atan2(y, x)) % 360
    actual = SkyCoord(alt=altitude*u.deg, az=azimuth*u.deg, frame="altaz")
    az_change = (target_az - azimuth + 180) % 360 - 180
    return AlignmentError((target_alt - altitude) * 60, az_change * 60,
                          actual.separation(pole).arcmin, north)
