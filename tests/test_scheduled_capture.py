"""Replay plans from actual sky data against isolated INDI and PHD2 peers."""

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from astropy.io import fits

from astroweave.indi import Cancelled, EquipmentError
from astroweave.observation_report import preview
from astroweave.observing import rig_settings, run_steps
from astroweave.planning import build_plan
from astroweave.sequence import normalize_steps
from astroweave.site import read_mount_site
from virtual_observatory import Observatory, vector


def location(longitude=270):
    return vector("Mount", "GEOGRAPHIC_COORD", "Number",
                  {"LAT": 35., "LONG": longitude, "ELEV": 25}, define=True)


class GeneratedQueueTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.cancel = Event()
        self.room = self.enterContext(Observatory().open())
        self.room.initial_updates.append(location())
        self.site = dict(latitude=35., longitude=-90., elevation=25.)
        self.rig = rig_settings(self.room.settings(self.path / "test.ini"))
        self.rig.update(self.site)
        self.files = dict(directory=str(self.path), format="FITS", pattern="{target}/{index}")
        self.now = int(datetime.fromisoformat("2022-12-29T05:30:00+00:00").timestamp())
        for name in ("observing", "autofocus"):
            self.enterContext(patch(f"astroweave.{name}.time", side_effect=lambda: self.now))
        self.steps = self.make_plan("altaz 65 70 观测天区", 2)
        self.notes, self.frames, self.events = [], [], []

    def make_plan(self, names, count, exposure=1., guide=False, park=True):
        plan = build_plan(names, self.site, 30, dict(exposure=exposure, gain=100, filter_slot=2),
                          count, guide, guide, park, self.rig, self.now, self.cancel)
        self.assertTrue(plan.steps)
        return normalize_steps(plan.steps)

    def start_action(self, number, action):
        self.events.append(action["kind"])
        if action["kind"] == "window":
            self.now = max(self.now, action["start"])

    def image_ready(self, frame, path):
        self.frames.append(path)
        self.now += frame.header["EXPTIME"]

    def run_queue(self, *, before=None, after=None):
        return run_steps(self.steps, self.rig, self.files, True, self.cancel, self.notes.append,
                         after or self.image_ready, action_started=before or self.start_action)

    def test_read_only_device_check_and_mixed_target_capture_with_refocusing(self):
        self.assertEqual(read_mount_site(self.rig, self.cancel), self.site)
        self.steps = self.make_plan("M42, M45\naltaz 65 70 自定义天区\ngalactic 0 0 银心", 3, 900, True)
        self.room.faults = {2: "truncated"}
        report = preview(self.steps, self.rig, self.files, True, self.cancel, live=True)
        self.assertEqual(report["frames"], 9)
        self.assertEqual(report["refocus_count"], 2)
        self.assertFalse(self.room.commands)
        self.assertFalse(list(self.path.rglob("*.fits")))
        self.run_queue()
        self.assertEqual(len(self.frames), 9)
        self.assertEqual(self.events.count("refocus"), 2)
        self.assertEqual(self.events.count("goto"), 3)
        self.assertEqual(self.room.commands.count("EQUATORIAL_EOD_COORD"), 3)
        self.assertFalse(self.room.guiding)
        self.assertTrue(self.room.parked)
        self.assertTrue(any("重拍本帧" in text for text in self.notes))
        for path in self.frames:
            with fits.open(path) as hdus:
                self.assertEqual(hdus[0].verify_checksum(), 1)
                self.assertEqual(hdus[0].verify_datasum(), 1)
                self.assertEqual(hdus[0].header["EXPTIME"], 900)
                self.assertEqual(hdus[0].header["GAIN"], 100)

    def test_relocated_mount_blocks_all_writes(self):
        self.room.initial_updates = [location(275)]
        for operation in (lambda: preview(self.steps, self.rig, self.files, True, self.cancel, live=True),
                          self.run_queue):
            with self.assertRaisesRegex(EquipmentError, "地点"):
                operation()
            self.assertFalse(self.room.commands)
            self.assertFalse(self.room.rpc)

    def test_externally_parked_device_requires_explicit_permission(self):
        self.steps = self.make_plan("altaz 65 70", 1, park=False)
        with self.assertRaisesRegex(EquipmentError, "停泊"):
            self.run_queue()
        self.assertFalse(self.room.commands)

    def test_unknown_guide_exposure_is_rejected_before_slewing(self):
        self.steps = self.make_plan("altaz 65 70", 3, guide=True)
        self.rig["guide_exposure"] = 1537
        with self.assertRaisesRegex(EquipmentError, "导星曝光"):
            preview(self.steps, self.rig, self.files, True, self.cancel, live=True)
        with self.assertRaisesRegex(EquipmentError, "导星曝光"):
            self.run_queue()
        self.assertFalse(self.room.commands)
        self.assertFalse(set(self.room.rpc) - {"get_connected", "get_exposure_durations", "get_app_state"})

    def test_busy_filter_and_unsupported_tracking_stop_before_unpark(self):
        for problem, message in (
                (vector("Wheel", "FILTER_SLOT", "Number", {"FILTER_SLOT_VALUE": "1"}, state="Busy"), "滤镜轮"),
                (vector("Mount", "TELESCOPE_TRACK_MODE", "Switch", {"TRACK_LUNAR": "On"},
                        define=True), "恒星时跟踪")):
            self.room.initial_updates.append(problem)
            for operation in (lambda: preview(self.steps, self.rig, self.files, True, self.cancel, live=True),
                              self.run_queue):
                with self.subTest(message=message), self.assertRaisesRegex(EquipmentError, message):
                    operation()
                self.assertFalse(self.room.commands)
            self.room.initial_updates.pop()

    def test_external_tracking_mode_change_prevents_second_shutter(self):
        original = self.room.expose

        def switch_to_lunar(write, exposure):
            result = original(write, exposure)
            write(vector("Mount", "TELESCOPE_TRACK_MODE", "Switch", {"TRACK_SIDEREAL": "Off", "TRACK_LUNAR": "On"}))
            return result

        self.room.expose = switch_to_lunar
        with self.assertRaisesRegex(EquipmentError, "恒星时跟踪"):
            self.run_queue()
        self.assertEqual(self.room.count, 1)
        self.assertEqual(len(self.frames), 1)

    def test_missing_solver_indexes_rejected_before_slewing(self):
        self.rig.update(goto_center=True, index_dir=str(self.path / "missing-indexes"))
        self.steps = self.make_plan("altaz 65 70", 3)
        with patch("astroweave.plates.local_solver", return_value="/fake/solve-field"):
            with self.assertRaisesRegex(EquipmentError, "index-"):
                preview(self.steps, self.rig, self.files, True, self.cancel, live=True)
            with self.assertRaisesRegex(EquipmentError, "index-"):
                self.run_queue()
        self.assertFalse(self.room.commands)

    def test_bad_or_reordered_window_never_touches_the_mount(self):
        for step in (dict(self.steps[0], dec=-88), dict(self.steps[0], min_altitude=85)):
            self.steps[0] = step
            with self.assertRaisesRegex(EquipmentError, "高度"):
                self.run_queue()
        self.assertFalse(self.room.rpc)
        self.assertFalse(self.room.commands)

    def test_expiry_while_waiting_prevents_unparking(self):
        def late(_, action):
            if action["kind"] == "window":
                self.now = action["deadline"] - 3
        with self.assertRaisesRegex(EquipmentError, "窗口"):
            self.run_queue(before=late)
        self.assertFalse(self.room.commands)

    def test_clock_change_between_images_blocks_second_shutter(self):
        for reverse in (False, True):
            start = self.now
            def jump(frame, path):
                self.image_ready(frame, path)
                self.now = self.steps[0]["start"] - 60 if reverse else self.steps[0]["deadline"] - .1
            with self.assertRaisesRegex(EquipmentError, "窗口|系统时间"):
                self.run_queue(after=jump)
            self.now = start
        self.assertEqual(self.room.count, 2)
        self.assertEqual(len(self.frames), 2)

    def test_cancel_wait_never_slews(self):
        self.steps[0]["start"] += 90
        def stop(_, action):
            if action["kind"] == "window":
                self.cancel.set()
        with self.assertRaises(Cancelled):
            self.run_queue(before=stop)
        self.assertFalse(self.room.commands)

    def test_preflight_stops_when_a_second_client_is_already_exposing(self):
        self.room.initial_updates.append(vector("CCD", "CCD_EXPOSURE", "Number", {"CCD_EXPOSURE_VALUE": 15}, state="Busy"))
        with self.assertRaisesRegex(EquipmentError, "正在曝光"):
            self.run_queue()
        self.assertFalse(self.room.commands)

    def test_manual_slew_and_guiding_by_another_client_block_the_plan(self):
        self.room.initial_updates.append(vector("Mount", "TELESCOPE_MOTION_NS", "Switch", {"MOTION_NORTH": "On"},
                                                define=True, state="Busy"))
        with self.assertRaisesRegex(EquipmentError, "正在移动"):
            self.run_queue()
        self.room.initial_updates.pop()
        self.room.guiding = True
        self.rig["guide_enabled"] = True
        with self.assertRaisesRegex(EquipmentError, "停止导星"):
            preview(self.steps, self.rig, self.files, False, self.cancel, live=True)
        with self.assertRaisesRegex(EquipmentError, "停止导星"):
            self.run_queue()
        self.assertTrue(self.room.guiding)
        self.assertNotIn("stop_capture", self.room.rpc)
        self.assertFalse(self.room.commands)

    def test_large_external_repoint_between_exposures_stops_next_shutter(self):
        original = self.room.expose
        def moved(write, exposure):
            result = original(write, exposure)
            write(vector("Mount", "EQUATORIAL_EOD_COORD", "Number", {"RA": "22", "DEC": "1"}))
            return result
        self.room.expose = moved
        with self.assertRaisesRegex(EquipmentError, "指向"):
            self.run_queue()
        self.assertEqual(self.room.count, 1)
