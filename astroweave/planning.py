"""Build and explain a non-overlapping, time-limited observing queue."""

from dataclasses import dataclass
from datetime import datetime
from heapq import nsmallest
from math import ceil

from .catalogues import matches_group
from .indi import check_cancel
from .sky import catalogue
from .targets import MAX_TARGETS, merge_targets, parse_targets, resolve_targets, separation
from .visibility import Sky, Track, sky_for, visible_windows

REFOCUS_MINUTES = 60
# The user still needs time to approve the preview and run the live checks.
# This is spare time at each closing boundary, not a pause between targets.
LAUNCH_MARGIN = 60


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


def schedule(windows, duration, start, *, sky=None, cancel=None, margin=0):
    """Maximise completed targets, then minimise idle time and prefer higher altitude.

    Durations depend on slot number, not on which target occupies a slot. For
    any visited subset, its earliest finish dominates later finishes because
    waiting is allowed. A bounded frontier keeps large lists responsive.
    """
    choices = [target for target, spans in windows.items() if spans]
    lengths = duration if isinstance(duration, list) else [duration] * len(choices)
    if not choices:
        return [], list(windows)
    deadlines = [windows[target][-1][1] for target in choices]
    # Map each completed subset to (finish, negative score, jobs).
    frontier = {0: (start, 0, ())}
    for slot, length in enumerate(lengths[:len(choices)]):
        if cancel is not None:
            check_cancel(cancel)
        later = {}
        for mask, (cursor, score, jobs) in frontier.items():
            for index, target in enumerate(choices):
                bit = 1 << index
                if mask & bit:
                    continue
                for opens, closes in windows[target]:
                    begin = max(opens, cursor)
                    finish = begin + length
                    if finish + margin > closes:
                        continue
                    # If the finish is tied, favour high targets and windows at
                    # risk of closing, with stable input order as the last tie.
                    quality = 0
                    if sky is not None:
                        middle = (begin + length // 2 - start) // int(sky.times[1] - sky.times[0])
                        quality = float(sky.tracks[target].alt[middle])
                    urgency = min(40, 108000 / max(120, deadlines[index] - start)) / (1 + slot)
                    cost = score - quality - urgency
                    union = mask | bit
                    if union not in later or (finish, cost) < later[union][:2]:
                        later[union] = finish, cost, jobs + ((target, begin, closes),)
                    break
        if not later:
            break
        if len(choices) > 13 and len(later) > 256:
            # Preserve both early finishers and schedules that make room for
            # short windows which have not opened yet.
            fast = nsmallest(128, later, key=lambda key: later[key][:2])
            urgent = nsmallest(128, later, key=lambda key: (later[key][1], later[key][0]))
            frontier = {key: later[key] for key in (*fast, *urgent)}
        else:
            frontier = later
    _, _, best = min(frontier.values(), key=lambda value: value[:2])
    chosen = {target for target, _, _ in best}
    return list(best), [target for target in windows if target not in chosen]


def local_time(timestamp):
    return datetime.fromtimestamp(timestamp).strftime("%m-%d %H:%M")


def local_span(begin, end, reference=None):
    first, last = datetime.fromtimestamp(begin), datetime.fromtimestamp(end)
    base = first.date() if reference is None else datetime.fromtimestamp(reference).date()
    return f"{first:%H:%M} – {last:%H:%M}" + (" +1" if base < last.date() else "")


def slot_budget(snapshot, count, guide, park, rig, refocus_count):
    overhead = 120 + rig["settle"]
    if guide:
        overhead += rig["guide_timeout"] + rig["guide_settle"]["time"] + 8
    if rig.get("goto_center"):
        # Include the first solve and the configured correction attempts.
        retries = rig.get("center_retries", 1)
        overhead += (1 + retries) * (rig["center_exposure"] + 30) + retries * rig["settle"]
    if snapshot.get("filter_slot"):
        overhead += rig.get("filter_settle", 1) + 10
    if park:
        overhead += 60
    return ceil(overhead + count * (snapshot["exposure"] + 3) + refocus_count * focus_budget(rig, guide))


@dataclass
class Entry:
    track: Track
    note: str
    begin: int = 0
    end: int = 0
    closes: int = 0
    refocus: int = 0

    @property
    def scheduled(self):
        return self.end > self.begin


@dataclass
class Plan:
    sky: Sky
    steps: list
    entries: list
    site: dict
    altitude: float
    sun_limit: int
    count: int
    exposure: float
    repeated: list

    @property
    def scheduled(self):
        return [entry for entry in self.entries if entry.scheduled]

    @property
    def summary(self):
        n = len(self.scheduled)
        return (f"排入 {n}/{len(self.entries)} 个目标 · {n * self.count} 张 · "
                f"总曝光 {n * self.count * self.exposure:g} s")

    def report(self):
        now = datetime.fromtimestamp(self.sky.times[0]).astimezone()
        lines = [f"{now:%m-%d %H:%M:%S %Z} · 纬度 {self.site['latitude']:g}° · 经度 {self.site['longitude']:g}°"
                 f" · 太阳 {self.sky.sun[0]:.1f}° · 高度 ≥ {self.altitude:g}° · 太阳 ≤ {self.sun_limit}°",
                 self.summary]
        for entry in self.entries:
            track = entry.track
            when = (f"{local_time(entry.begin)} – {local_time(entry.end)}" if entry.scheduled else "未排入")
            focus = f" · 自动对焦 {entry.refocus} 次" if entry.refocus else ""
            lines.append(f"{when}  {track.target[0]} · 现在高度/方位 {track.direction} · {entry.note}{focus}")
        if self.repeated:
            lines.append("已合并重复目标 · " + "、".join(self.repeated))
        if self.steps:
            lines.append("计划仅预览，执行前请核对设备、地点、时间和保存设置。")
        return "\n".join(lines)


def build_plan(names, site, altitude, snapshot, count, guide, adaptive, park, rig, start, cancel,
               *, refocus_minutes=REFOCUS_MINUTES, sun_limit=-12, hours=0):
    from .sequence import normalize_steps

    if type(count) is not int or not 1 <= count <= 10000:
        raise ValueError("每个目标的帧数须在 1 至 10000 之间")
    if type(refocus_minutes) is not int or not 0 <= refocus_minutes <= 1440:
        raise ValueError("自动对焦间隔须在 0 至 1440 分钟之间")
    if adaptive and not guide:
        raise ValueError("自适应调节需要同时启用 PHD2 导星")
    # Inherit only camera controls. A previous DARK, delay, dither, filename
    # or guiding selection must not leak into the new LIGHT plan.
    values = {k: snapshot[k] for k in ("exposure", "gain", "offset", "binning", "filter_slot") if k in snapshot}
    try:
        batch = normalize_steps([dict(values, kind="expose", count=count)])[0]
    except ValueError as error:
        raise ValueError("曝光、增益、滤镜或像素合并设置无效") from error
    start = int(start)
    check_cancel(cancel)
    raw = parse_targets(names, site, start) if isinstance(names, str) else names
    targets, repeated = merge_targets([], raw)
    if not targets:
        raise ValueError("请添加至少一个目标")
    interval = refocus_minutes * 60
    durations, focus_counts = [], []
    elapsed = 0.
    for _ in targets:
        batches, elapsed = focus_batches(count, batch["exposure"], interval, elapsed)
        focus_counts.append(sum(due for _, due in batches))
        durations.append(slot_budget(batch, count, guide, park, rig, focus_counts[-1]))
    sky = sky_for(targets, site, altitude, start, cancel, sun_limit=sun_limit, hours=hours)
    windows = {target: track.windows for target, track in sky.tracks.items()}
    ordered, omitted = schedule(windows, durations, start, sky=sky, cancel=cancel, margin=LAUNCH_MARGIN)

    entries, steps = [], []
    last_end = start
    for index, (target, begin, closes) in enumerate(ordered):
        name, ra, dec = target
        track = sky.tracks[target]
        end = begin + durations[index]
        gap_park = park and index > 0 and begin - last_end >= 180
        if gap_park:
            steps.append({"kind": "park"})
        step = dict(batch, kind="timed_target", target=name, ra=ra, dec=dec,
                    start=begin, deadline=closes, guided=guide, adaptive=adaptive,
                    unpark=park and (index == 0 or gap_park), refocus_interval=interval,
                    latitude=site["latitude"], longitude=site["longitude"], elevation=site["elevation"],
                    min_altitude=altitude, sun_limit=sun_limit, planned_seconds=durations[index],
                    center=bool(rig.get("goto_center")))
        steps.append(step)
        if begin > last_end:
            note = f"等到 {local_time(begin)} 开窗"
        elif closes - end < 1800:
            note = "窗口将关闭，优先拍摄"
        else:
            note = "立即开始" if index == 0 else "接续前一目标"
        entries.append(Entry(track, note, begin, end, closes, focus_counts[index]))
        last_end = end
    if steps and park:
        steps.append({"kind": "park"})
    for target in omitted:
        track = sky.tracks[target]
        longest = max((end - begin for begin, end in track.windows), default=0)
        if track.reason:
            reason = track.reason
        elif longest < min(durations) + LAUNCH_MARGIN:
            reason = f"最长 {longest // 60} 分钟，含余量至少需要 {ceil((min(durations) + LAUNCH_MARGIN) / 60)} 分钟"
        else:
            reason = "与队列冲突，可减帧或移除其他目标"
        entries.append(Entry(track, reason))
    return Plan(sky, steps, entries, site, altitude, sun_limit, count, batch["exposure"], repeated)


def make_plan(*args, **kwargs):
    plan = build_plan(*args, **kwargs)
    return plan.steps, plan.report()


def recommendation_pool(site, altitude, start, cancel, *, sun_limit=-12, hours=0, duration=0, exclude=()):
    """Evaluate all familiar or extended subjects, never a random sample.

    Only this shortlist is subject to the 20 arcminute cut. An explicitly
    requested ID always uses the full searchable catalogue, at any size.
    """
    library = catalogue()
    pool = dict.fromkeys(target for _, target, common, _ in library.deep
                         if common or library.properties.get(target, ("", 0))[1] >= 20)
    for index in range(1, 111):
        target = library.exact(f"M{index}")
        if target:
            pool.setdefault(target)
    candidates = [target for target in pool if not any(separation(target, t)*3600 < 5 for t in exclude)]
    choices = []
    # Bound the time in one non-interruptible vector transform as well as peak
    # memory. Each batch uses exactly the same time and local horizon.
    for offset in range(0, len(candidates), 192):
        check_cancel(cancel)
        batch = candidates[offset:offset + 192]
        sky = sky_for(batch, site, altitude, start, cancel, sun_limit=sun_limit, hours=hours)
        for target, track in sky.tracks.items():
            window = next(((a, b) for a, b in track.windows if b - a >= duration + LAUNCH_MARGIN), None)
            if not window:
                continue
            begin, end = window
            mask = (sky.times >= begin) & (sky.times <= end)
            peak = float(track.alt[mask].max())
            familiar = 18 if " · " in target[0] or target[0].startswith("M ") else 0
            rank = (begin > start, (begin - start) // 1800, -peak - familiar, -float(track.alt[0]), target)
            choices.append((rank, (track, begin, end, peak)))
    return [item for _, item in sorted(choices, key=lambda pair: pair[0])]


def pick_suggestions(pool, *, limit=12, group="", minimum=0):
    library = catalogue()
    result = []
    for item in pool:
        if len(result) >= min(MAX_TARGETS, limit):
            break
        target = item[0].target
        category, minutes = library.properties.get(target, ("", 0))
        if not matches_group(category, group) or minutes < minimum:
            continue
        if all(separation(target, other[0].target) >= 8 for other in result):
            result.append(item)
    return result


def suggestions(site, altitude, start, cancel, *, sun_limit=-12, hours=0, duration=0, limit=12, group="", minimum=0):
    pool = recommendation_pool(site, altitude, start, cancel, sun_limit=sun_limit, hours=hours, duration=duration)
    return pick_suggestions(pool, limit=limit, group=group, minimum=minimum)
