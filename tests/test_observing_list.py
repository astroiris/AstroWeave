"""Offline reference geometry and ordering checks for the shared planner."""

from datetime import datetime
from itertools import permutations
import json
import random
from threading import Event
import unittest
from unittest.mock import patch

from astropy import units as u
from astropy.coordinates import AltAz, FK5, SkyCoord, get_sun
from astropy.time import Time
import numpy as np

from astroweave.earth_orientation import offline_iers
from astroweave.indi import Cancelled, EquipmentError, Vector
from astroweave.observing import compile_steps, validate_windows
from astroweave.planning import build_plan, make_plan, schedule, suggestions
from astroweave.sequence import normalize_steps, parse_json_plan
from astroweave.site import horizontal, mount_site
from astroweave.targets import (coordinate_target, location_for, merge_targets, parse_targets, resolve_targets,
                                separation)
from astroweave.visibility import TRANSIT_GAP, check_sky, sky_for

SITE = dict(latitude=39.9, longitude=116.4, elevation=50.)
START = int(datetime.fromisoformat("2022-12-29T20:00:00+08:00").timestamp())
RIG = dict(SITE, settle=5, guide_timeout=60, guide_settle={"time": 12})


def example(names="M31,M42,M45", start=START, site=SITE, count=10, exposure=180., **options):
    return build_plan(names, site, 30, {"exposure": exposure}, count, False, False, False,
                      RIG, start, Event(), **options)


class ObservationInputTests(unittest.TestCase):
    def test_catalogue_identifiers_and_aliases_are_exact(self):
        self.assertEqual(resolve_targets("NGC 07000"), resolve_targets("ngc7000"))
        self.assertEqual(resolve_targets("M31"), resolve_targets("M 031、m 31"))
        with self.assertRaisesRegex(ValueError, "未找到"):
            resolve_targets("M42,NGC999999")
        self.assertEqual(resolve_targets("Barnard33"), resolve_targets("B33"))

    def test_common_coordinates_and_near_duplicates(self):
        raw = parse_targets("# mixed\nM31\nhms 00:42:44 +41:16:09 近似坐标\n"
                            "radec 10.6847 41.2691 M31坐标\ngalactic 0 0 银心\necliptic 90 0 夏至",
                            SITE, START)
        targets, repeated = merge_targets([], raw)
        self.assertEqual(repeated, ["近似坐标", "M31坐标"])
        self.assertEqual(len(targets), 3)
        self.assertAlmostEqual(targets[1][1], 266.405, places=3)
        self.assertAlmostEqual(targets[1][2], -28.936, places=3)
        self.assertAlmostEqual(targets[2][2], 23.4393, places=3)
        self.assertEqual(len(merge_targets([], [("X", 359.99999, 90), ("Y", 0, 90)])[0]), 1)
        with self.assertRaisesRegex(ValueError, "同名"):
            merge_targets([("A", 1, 2)], [("A", 27, 0)])
        with self.assertRaisesRegex(ValueError, "同名"):
            merge_targets(resolve_targets("M31"), [("NGC224", 27, 0)])
        self.assertEqual(len(merge_targets([], parse_targets("M31, M 31, NGC 224", SITE, START))[1]), 2)
        with self.assertRaisesRegex(ValueError, "32"):
            merge_targets([], [(f"X{i}", i, 0) for i in range(33)])

    def test_altitude_first_north_through_east_and_site_at_entry(self):
        for site in (SITE, dict(latitude=-42., longitude=-175., elevation=2000.),
                     dict(latitude=0., longitude=0., elevation=0.)):
            for az in (0, 90, 130, 270):
                with self.subTest(site=site, az=az):
                    target = coordinate_target("altaz", "45", str(az), site, START)
                    altitude, azimuth = horizontal(target, site, Time(START, format="unix"))
                    self.assertAlmostEqual(altitude, 45, places=5)
                    self.assertLess(abs((azimuth - az + 180) % 360 - 180), 1e-5)
        target = coordinate_target("altaz", "45", "90", SITE, START)
        new = coordinate_target("altaz", "45", "90", SITE, START + 3600)
        self.assertGreater(separation(target, new), 5)
        plan = example([target], start=START + 600)
        self.assertAlmostEqual(plan.steps[0]["ra"], target[1], places=7)
        self.assertAlmostEqual(plan.steps[0]["dec"], target[2], places=7)

    def test_truncated_and_invalid_input_rejects_whole_batch(self):
        for row in ("altaz 95 80", "altaz 45 -2", "altaz 80 361", "radec 12:30 -4",
                    "galactic nan 0", "hms 24:70 -5", "galactic 45", "hms 0 -91", "radec inf 0"):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "第 2 行"):
                parse_targets(f"M31\n{row}", SITE, START)
        for invalid in ({}, dict(SITE, latitude=False), dict(SITE, elevation=10000), dict(SITE, longitude=181)):
            with self.assertRaises(ValueError):
                coordinate_target("altaz", "45", "90", invalid, START)

    def test_mount_coordinates_are_east_positive_and_checked(self):
        vector = Vector("Number", {"LAT": "-28.1", "LONG": "275.25", "ELEV": "280"})
        self.assertEqual(mount_site(vector), dict(latitude=-28.1, longitude=-84.75, elevation=280.))
        for values in ({"LAT": "nan", "LONG": "120"}, {"LAT": 90}, {"LAT": 0, "LONG": 361}):
            with self.assertRaises(EquipmentError):
                mount_site(Vector("Number", values))
        vector.state = "Alert"
        with self.assertRaises(EquipmentError):
            mount_site(vector)


class OrderingTests(unittest.TestCase):
    def test_approval_margin_at_window_close_does_not_delay_other_targets(self):
        windows = {"tight": [(0, 110)], "a": [(0, 160)], "b": [(100, 260)]}
        jobs, omitted = schedule(windows, 100, 0, margin=60)
        self.assertEqual(jobs, [("a", 0, 160), ("b", 100, 260)])
        self.assertEqual(omitted, ["tight"])

    def test_completion_count_and_finish_match_exhaustive_search(self):
        randomizer = random.Random(31)
        for _ in range(36):
            # Two nightside windows split by a transit. Slot duration can
            # change even for identical batches because of timed refocusing.
            windows = {i: [(randomizer.randint(0, 12), randomizer.randint(15, 33)),
                           (randomizer.randint(35, 50), randomizer.randint(55, 80))] for i in range(6)}
            lengths = [randomizer.randint(6, 15) for _ in windows]
            best = (0, 0)
            for order in permutations(windows):
                end = 0
                for n, target in enumerate(order):
                    choices = [max(end, a) + lengths[n] for a, b in windows[target] if max(end, a) + lengths[n] <= b]
                    if not choices:
                        break
                    end = min(choices)
                    best = min(best, (-n - 1, end))
            jobs, omitted = schedule(windows, lengths, 0)
            self.assertEqual((-len(jobs), jobs[-1][1] + lengths[len(jobs) - 1]), best)
            self.assertEqual(sorted([i for i, *_ in jobs] + omitted), list(windows))

    def test_large_queues_and_cancel(self):
        windows = {i: [(0, 321)] for i in range(32)}
        jobs, omitted = schedule(windows, 10, 0)
        self.assertFalse(omitted)
        self.assertEqual([a for _, a, _ in jobs], list(range(0, 320, 10)))
        cancel = Event()
        cancel.set()
        with self.assertRaises(Cancelled):
            schedule(windows, 10, 0, cancel=cancel)


class WindowTests(unittest.TestCase):
    def test_one_night_does_not_roll_unfinished_targets_into_tomorrow_evening(self):
        plan = example("M31, M42, NGC7000\ngalactic 0 0 银河中心")
        self.assertEqual(len(plan.scheduled), 2)
        skipped = {x.track.target[0]: x.note for x in plan.entries if not x.scheduled}
        self.assertIn("最高", skipped["银河中心"])
        self.assertIn("分钟", next(value for k, value in skipped.items() if "7000" in k))
        self.assertLess(plan.sky.times[-1], START + 12*3600)
        expanded = example("NGC 7000", hours=24)
        self.assertTrue(expanded.scheduled)
        self.assertGreater(expanded.scheduled[0].begin, START + 18*3600)

    def test_independent_samples_meet_night_altitude_and_no_flip(self):
        for lat, lon, date in ((39., 116., "2022-12-29T12:00:00+00:00"),
                               (-34., -70., "2023-04-08T18:00:00+00:00"),
                               (0., 180., "2023-02-13T11:00:00+00:00")):
            site = dict(SITE, latitude=lat, longitude=lon)
            now = int(datetime.fromisoformat(date).timestamp())
            targets = [(f"S{i}", 30*i, lat) for i in range(12)]
            plan = example(targets, site=site, start=now)
            self.assertGreater(len(plan.scheduled), 2)
            last = now
            with offline_iers():
                for item in plan.scheduled:
                    self.assertGreaterEqual(item.begin, last)
                    self.assertLessEqual(item.end, item.closes)
                    last = item.end
                    _, ra, dec = item.track.target
                    times = Time(np.linspace(item.begin, item.end, 51), format="unix")
                    frame = AltAz(obstime=times, location=location_for(site))
                    direction = SkyCoord(ra, dec, unit="deg")
                    self.assertGreaterEqual(min(direction.transform_to(frame).alt.deg), 30)
                    self.assertLessEqual(max(get_sun(times).transform_to(frame).alt.deg), -12)
                    lst = times.sidereal_time("mean", longitude=lon*u.deg)
                    current = direction.transform_to(FK5(equinox=times))
                    self.assertGreater(min(abs((lst.deg - current.ra.deg + 180) % 360 - 180)), TRANSIT_GAP)

    def test_reject_one_long_exposure_straddling_transit_even_if_both_ends_valid(self):
        target = resolve_targets("M42")[0]
        track = sky_for([target], SITE, 25, START, Event()).tracks[target]
        self.assertGreaterEqual(len(track.windows), 2)
        begin, end = track.windows[0][1] - 900, track.windows[1][0] + 900
        step = dict(SITE, target="M42", ra=target[1], dec=target[2], min_altitude=25, sun_limit=-12)
        check_sky([(step, begin, begin), (step, end, end)])
        with self.assertRaisesRegex(EquipmentError, "中天"):
            check_sky([(step, begin, end)])

    def test_polar_day_and_oversized_requests_explain_exclusions(self):
        polar = dict(SITE, latitude=88., longitude=0.)
        now = int(datetime.fromisoformat("2023-06-21T00:00:00+00:00").timestamp())
        plan = example("M31", now, polar)
        self.assertFalse(plan.steps)
        self.assertIn("太阳未降到", plan.report())
        self.assertEqual(suggestions(polar, 30, now, Event()), [])
        large = example("M31", exposure=5400, count=30)
        self.assertFalse(large.steps)
        self.assertIn("至少需要", large.entries[0].note)

    def test_recommendations_respect_required_duration(self):
        choices = suggestions(SITE, 30, START, Event(), duration=2200)
        self.assertGreater(len(choices), 1)
        for item, begin, end, peak in choices:
            self.assertGreaterEqual(end - begin, 2200)
            self.assertGreaterEqual(peak, 30)
            self.assertIn((begin, end), item.windows)

    def test_protected_plan_roundtrip_and_explicit_device_steps(self):
        rig = dict(RIG, goto_center=True, center_exposure=3.)
        steps, text = make_plan("M31, M42", SITE, 30, {"exposure": 600., "frame": "DARK"},
                                7, True, True, True, rig, START, Event())
        self.assertIn("自动对焦", text)
        self.assertEqual(parse_json_plan(json.dumps(steps)), steps)
        self.assertEqual(steps[-1]["kind"], "park")
        actions = [step for _, step in compile_steps(steps, dict(rig, goto_center=False))]
        self.assertEqual(sum(s.get("count", 0) for s in actions), 14)
        self.assertTrue(all(s.get("center") for s in actions if s["kind"] == "goto"))
        self.assertTrue(all(s.get("sky") for s in actions if s["kind"] not in ("park",)))
        self.assertTrue(all(s["frame"] == "LIGHT" for s in actions if s["kind"] == "expose"))
        self.assertEqual(sum(s["kind"] == "refocus" for s in actions), 2)

    def test_reject_corrupt_and_overlapping_jobs_and_changed_equipment(self):
        first, second = example("M31, M42").steps
        for update in (dict(planned_seconds=1), dict(min_altitude=-1), dict(sun_limit=0),
                       dict(dither_every=1), dict(center=0), dict(elevation=float("inf"))):
            with self.assertRaises(ValueError):
                normalize_steps([dict(first, **update)])
        with self.assertRaisesRegex(ValueError, "重叠"):
            normalize_steps([first, dict(second, start=first["start"] + 10)])
        with self.assertRaisesRegex(ValueError, "重叠"):
            normalize_steps([second, first])
        for key in ("min_altitude", "elevation", "center", "refocus_interval"):
            weakened = first.copy()
            weakened.pop(key)
            with self.assertRaisesRegex(ValueError, "不完整"):
                normalize_steps([weakened])
        with patch("astroweave.observing.time", return_value=START):
            validate_windows([first, second], RIG)
            for step in (dict(first, min_altitude=84), dict(first, dec=-80), dict(first, elevation=200)):
                with self.assertRaises(EquipmentError):
                    validate_windows([step], RIG)
            with self.assertRaisesRegex(EquipmentError, "参数改变"):
                validate_windows([first], dict(RIG, settle=300))
