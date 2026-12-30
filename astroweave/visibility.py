"""Offline geometry shared by the observing list and the live shutter checks."""

from dataclasses import dataclass
from math import ceil

import numpy as np
from astropy import units as u
from astropy.coordinates import AltAz, FK5, SkyCoord, get_sun
from astropy.time import Time

from .earth_orientation import offline_iers
from .indi import EquipmentError, check_cancel
from .targets import location_for

# The controller cannot flip the pier automatically. Exclude both sides of
# upper transit. A small angular reserve also covers extrema between samples.
TRANSIT_GAP = 2.5
RESERVE = .02
SAMPLE_SECONDS = 60
SUN_LIMITS = (-18, -12, -6)


@dataclass
class Track:
    target: tuple
    alt: np.ndarray
    azimuth: float
    windows: list
    state: str
    reason: str

    @property
    def trend(self):
        change = self.alt[min(5, len(self.alt) - 1)] - self.alt[0]
        return "↑" if change > .02 else "↓" if change < -.02 else "→"

    @property
    def direction(self):
        return f"{self.alt[0]:.1f}° {self.trend} / {self.azimuth:.1f}°"


@dataclass
class Sky:
    times: np.ndarray
    sun: np.ndarray
    tracks: dict


def visible_windows(mask, times):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return [(int(times[first]), int(times[end - 1])) for first, end in zip(edges[::2], edges[1::2])
            if end - first > 1]


def positions(site, targets, seconds, *, paired=False):
    """All targets at all times, or one target per time for a queue replay."""
    location = location_for(site)
    clock = Time(seconds, format="unix")
    frame = AltAz(location=location, obstime=clock, pressure=0*u.hPa)
    coords = SkyCoord([target[1] for target in targets], [target[2] for target in targets], unit="deg")
    if not paired:
        coords = coords[:, None]
    with offline_iers():
        altitude_sun = get_sun(clock).transform_to(frame).alt.deg
        sidereal = clock.sidereal_time("mean", longitude=location.lon).deg
        ra_date = coords.transform_to(FK5(equinox=clock[0])).ra.deg
        horizontal = coords.transform_to(frame)
        altitude, azimuth = horizontal.alt.deg, horizontal.az.deg
    ha = (sidereal - ra_date + 180) % 360 - 180
    if not all(np.isfinite(column).all() for column in (altitude, azimuth, ha, altitude_sun)):
        raise ValueError("天空位置计算无效，请核对观测地点和系统时间")
    return altitude, azimuth, ha, altitude_sun


def conditions(alt, ha, sun, altitude, sun_limit):
    return (alt >= altitude + RESERVE, abs(ha) >= TRANSIT_GAP + RESERVE, sun <= sun_limit - RESERVE)


def sky_for(targets, site, altitude, start, cancel, *, sun_limit=-12, hours=0):
    if not targets or not 5 <= altitude <= 85 or sun_limit not in SUN_LIMITS or hours not in (0, 6, 12, 24):
        raise ValueError("请选择目标、高度下限、暮光条件和观测时长")
    check_cancel(cancel)
    times = np.arange(int(start), int(start) + (hours or 24) * 3600 + 1, SAMPLE_SECONDS, dtype=np.int64)
    altitudes, azimuths, ha, sun = positions(site, targets, times)
    if not hours:
        dark = sun <= sun_limit - RESERVE
        dawn = np.flatnonzero(~dark & np.logical_or.accumulate(dark))
        if len(dawn):
            # Even the final minute before dawn belongs to this night.
            stop = max(2, int(dawn[0]))
            times, sun = times[:stop], sun[:stop]
            altitudes, ha = altitudes[:, :stop], ha[:, :stop]
    sky = Sky(times, sun, {})
    for target, alt, az, angle in zip(targets, altitudes, azimuths, ha):
        check_cancel(cancel)
        high, clear, dark = conditions(alt, angle, sun, altitude, sun_limit)
        windows = visible_windows(high & clear & dark, times)
        state = ("等天黑" if not dark[0] else "等升高" if not high[0] else
                 "避开中天" if not clear[0] else "现在可拍")
        reason = ""
        if not windows:
            if not dark.any():
                reason = f"太阳未降到 {sun_limit}° 以下"
            elif not (dark & high).any():
                reason = f"夜间最高 {max(alt[dark]):.1f}°，未达 {altitude:g}° 加余量"
            elif not (dark & high & clear).any():
                reason = "唯一可用时段落在中天保护区"
            else:
                reason = "连续窗口不足 1 分钟"
        sky.tracks[target] = Track(target, alt, float(az[0]), windows, state, reason)
    return sky


def check_sky(intervals):
    """Verify elapsed or edited plans against the real sky, including the interior
    of long exposures. Never rely on just a start altitude or a file's deadline.
    """
    if not intervals:
        return
    stamps, targets, slices = [], [], []
    for step, begin, end in intervals:
        if not 0 <= end - begin <= 86400:
            raise EquipmentError("观测时段无效，请重新编排")
        size = ceil((end - begin) / SAMPLE_SECONDS) + 1
        slices.append((step, slice(len(stamps), len(stamps) + size)))
        stamps.extend(np.linspace(begin, end, size))
        targets.extend([(step["target"], step["ra"], step["dec"])] * size)
    alt, _, ha, sun = positions(intervals[0][0], targets, stamps, paired=True)
    for step, section in slices:
        high, clear, dark = conditions(alt[section], ha[section], sun[section],
                                       step["min_altitude"], step["sun_limit"])
        reason = ""
        if not high.all():
            reason = f"时段内最低高度 {min(alt[section]):.2f}°，不足 {step['min_altitude']:g}° 加余量"
        elif not clear.all():
            reason = "时段进入中天保护区，无法自动翻转"
        elif not dark.all():
            reason = f"太阳高度未持续低于 {step['sun_limit']}°"
        if reason:
            raise EquipmentError(f"{step['target']} · {reason}，请重新编排")
