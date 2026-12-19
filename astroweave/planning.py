"""Turn catalogue targets into time-limited imaging jobs for one observing site."""

from datetime import datetime
from math import ceil
import re

import numpy as np
from astropy import units as u
from astropy.coordinates import AltAz, EarthLocation, FK5, SkyCoord, get_sun
from astropy.time import Time
from astropy.utils import iers

from .indi import check_cancel
from .sky import load_catalogue

REFOCUS_MINUTES = 60


def focus_batches(count, exposure, interval, elapsed):
    if not interval:
        return [(count, False)], 0.0
    batches = []
    while count:
        due = elapsed + 1e-9 >= interval
        if due:
            elapsed = 0.0
        length = min(count, max(1, ceil((interval - elapsed - 1e-9) / exposure)))
        batches.append((length, due))
        elapsed += length * exposure
        count -= length
    return batches, elapsed


def focus_budget(rig, guided):
    exposure = rig.get("autofocus_exposure", 2.0)
    settle = rig.get("focus_settle", 1.0)
    guide = rig["guide_timeout"] + rig["guide_settle"]["time"] + 8 if guided else 0
    return ceil(max(180, 24 * (exposure + settle + 4)) + guide)


def resolve_targets(text):
    aliases = {"".join(key.casefold().split()): target for key, target in load_catalogue()[3].items()}
    targets, unknown = [], []
    for name in re.split(r"[,，、;；\n]+", text):
        key = "".join(name.casefold().split())
        if not key:
            continue
        target = aliases.get(key)
        if target is None:
            unknown.append(name.strip())
        elif target not in targets:
            targets.append(target)
    if unknown:
        raise ValueError("星表未找到 " + "、".join(unknown))
    if not 1 <= len(targets) <= 32:
        raise ValueError("请输入 1 至 32 个不同目标")
    return targets


def visible_windows(mask, times):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return [(int(times[first]), int(times[end - 1])) for first, end in zip(edges[::2], edges[1::2])
            if end - first > 1]


def schedule_order(windows, duration, start, priority):
    remaining = dict(windows)
    ordered = []
    cursor = start
    while remaining:
        length = duration[len(ordered)] if isinstance(duration, list) else duration
        choices = []
        for target, intervals in remaining.items():
            for opens, closes in intervals:
                begin = max(cursor, opens)
                if begin + length <= closes:
                    choices.append((begin, closes, target))
                    break
        if not choices:
            break
        begin, closes, target = min(choices, key=priority)
        ordered.append((target, begin, closes))
        del remaining[target]
        cursor = begin + length
    return ordered, list(remaining)


def schedule(windows, duration, start):
    # Compare filling idle time with reserving a short, soon-to-open window.
    candidates = [
        schedule_order(windows, duration, start, lambda item: item),
        schedule_order(windows, duration, start, lambda item: (item[1], item[0], item[2])),
        schedule_order(windows, duration, start, lambda item: (windows[item[2]][-1][1], item[0], item[1])),
    ]
    return min(candidates, key=lambda result: (len(result[1]), result[0][-1][1] if result[0] else start))


def make_plan(names, site, altitude, snapshot, count, guide, adaptive, park, rig, start, cancel,
              *, refocus_minutes=REFOCUS_MINUTES):
    targets = resolve_targets(names)
    location = EarthLocation.from_geodetic(site["longitude"] * u.deg, site["latitude"] * u.deg,
                                           site["elevation"] * u.m)
    times = np.arange(start, start + 86401, 120)
    clock = Time(times, format="unix")
    frame = AltAz(location=location, obstime=clock)
    windows = {}
    with (iers.conf.set_temp("auto_download", False), iers.conf.set_temp("auto_max_age", None),
          iers.conf.set_temp("iers_degraded_accuracy", "warn")):
        darkness = get_sun(clock).transform_to(frame).alt.deg <= -12
        sidereal = clock.sidereal_time("mean", longitude=location.lon).deg
        for name, ra, dec in targets:
            check_cancel(cancel)
            coord = SkyCoord(ra=ra*u.deg, dec=dec*u.deg)
            high = coord.transform_to(frame).alt.deg >= altitude
            ra_date = coord.transform_to(FK5(equinox=clock[0])).ra.deg
            hour_angle = (sidereal - ra_date + 180) % 360 - 180
            # Leave a gap either side of upper transit; this controller does not perform a pier flip.
            windows[name, ra, dec] = visible_windows(darkness & high & (abs(hour_angle) >= 2.5), times)
    overhead = 120 + rig["settle"] + (rig["guide_timeout"] + rig["guide_settle"]["time"] if guide else 0)
    if rig.get("goto_center"):
        # Estimate an initial solve and a verification frame after one correction.
        overhead += 2 * (rig["center_exposure"] + 30) + rig["settle"]
    if park:
        overhead += 60
    base_duration = ceil(overhead + count * (snapshot["exposure"] + 3))
    interval = refocus_minutes * 60
    durations, focus_counts = [], []
    elapsed = 0.0
    for _ in targets:
        batches, elapsed = focus_batches(count, snapshot["exposure"], interval, elapsed)
        focus_counts.append(sum(due for _, due in batches))
        durations.append(base_duration + focus_counts[-1] * focus_budget(rig, guide))
    ordered, omitted = schedule(windows, durations, start)
    steps, lines = [], []
    last_end = None
    for index, ((name, ra, dec), begin, closes) in enumerate(ordered):
        duration = durations[index]
        if park and last_end is not None and begin - last_end >= 180:
            steps.append({"kind": "park"})
        steps.append({**snapshot, "kind": "timed_target", "frame": "LIGHT", "target": name, "ra": ra, "dec": dec,
                      "count": count, "delay": 0.0, "dither_every": 0, "start": begin, "deadline": closes,
                      "guided": guide, "adaptive": guide and adaptive, "unpark": park, "refocus_interval": interval,
                      "latitude": site["latitude"], "longitude": site["longitude"]})
        focus_note = f" · 自动对焦 {focus_counts[index]} 次" if focus_counts[index] else ""
        lines.append(f"{local_time(begin)} – {local_time(begin + duration)}  {name}  ·  {count} 张{focus_note}")
        last_end = begin + duration
    if steps and park:
        steps.append({"kind": "park"})
    for target in omitted:
        reason = "可用时段不足或与其他目标冲突" if windows[target] else "没有满足高度、夜色及中天余量的窗口"
        lines.append(f"未排入  {target[0]}  ·  {reason}")
    return steps, "\n".join(lines)


def local_time(timestamp):
    return datetime.fromtimestamp(timestamp).strftime("%m-%d %H:%M")
