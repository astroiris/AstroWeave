"""Exercise the real client, sequence engine, file writer and guide watcher over TCP."""
from contextlib import ExitStack
from errno import ENOSPC
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import time
import unittest
from unittest.mock import patch

from astropy.io import fits

from astroweave.adaptive_guide import GuideFeedback
from astroweave.indi import Cancelled, EquipmentError
from astroweave.observation_report import preview, run_logged, summarize_log
from astroweave.observing import decode_frame, rig_settings, save_frame
from astroweave.sequence import normalize_steps
from virtual_observatory import Observatory, vector


class SignalInjectionTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.log = self.path / "run.jsonl"
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        self.room = cleanup.enter_context(Observatory().open())
        self.rig = rig_settings(self.room.settings(self.path / "test.ini"))
        self.files = dict(directory=str(self.path), format="FITS", pattern="test/{index}")
        self.notes, self.frames = [], []
        self.cancel = Event()

    def observe(self, steps):
        run_logged(self.log, None, normalize_steps(steps), self.rig, self.files, True, self.cancel,
                   self.notes.append, lambda frame, path: self.frames.append((frame, path)))

    def verify(self, status, indices):
        report = summarize_log(self.log)
        self.assertEqual(report["status"], status)
        self.assertEqual(report["saved"], len(indices))
        images = sorted(self.path.rglob("*.fits"))
        self.assertEqual(len(images), len(indices))
        for path, index in zip(images, indices):
            with fits.open(path) as hdus:
                self.assertEqual(hdus[0].header["FRAMEID"], index)
                self.assertEqual(hdus[0].verify_checksum(), 1)
                self.assertEqual(hdus[0].verify_datasum(), 1)

    def target(self, **changes):
        step = dict(kind="timed_target", target="M42", count=6, exposure=900, gain=100, binning="1×1",
                    filter_slot=2, offset=-1, delay=0., dither_every=0, guided=True, adaptive=True,
                    refocus_interval=3600, ra=83.8, dec=-5.4, unpark=True, frame="LIGHT", start=int(time())-1,
                    deadline=int(time())+10000, latitude=0., longitude=0.)
        return [{**step, **changes}, dict(kind="park")]

    def test_invalid_site_rejects_timed_slew_before_guiding_but_allows_manual_capture(self):
        settings = self.room.settings(self.path / "damaged.ini")
        settings.setValue("site/latitude", "not a latitude")
        self.rig = rig_settings(settings)
        with self.assertRaisesRegex(EquipmentError, "观测地点"):
            self.observe(self.target())
        self.assertEqual(self.room.commands, [])
        self.assertEqual(self.room.rpc, [])
        self.assertTrue(self.room.parked)
        self.verify("failed", [])

        self.log = self.path / "single.jsonl"
        self.observe([dict(kind="expose", count=1, exposure=1.)])
        self.verify("completed", [1])

    def test_end_to_end_autofocus_and_park(self):
        self.room.faults = {2: "truncated"}
        self.observe(self.target())
        self.assertTrue(self.room.parked)
        self.assertFalse(self.room.guiding)
        self.assertEqual(self.room.slot, 2)
        self.assertEqual(self.room.rpc.count("guide"), 2)
        self.assertLessEqual(abs(self.room.focus-self.room.optimum), 5)
        self.assertTrue(any("自动对焦完成" in text for text in self.notes))
        self.verify("completed", [1, 3, 4, 5, self.room.count-1, self.room.count])
        self.assertTrue(all(f.header["EXPTIME"] == 900 and f.header["GAIN"] == 100 for f, _ in self.frames))

    def test_noise_transport_and_bayer(self):
        self.room.faults = {1: "compressed", 2: "fragment", 3: "first", 4: "bayer"}
        self.observe([dict(kind="expose", count=4, gain=100, exposure=1)])
        self.verify("completed", [1, 2, 3, 4])
        self.assertEqual(self.frames[-1][0].bayer, "RGGB")
        self.assertEqual(self.frames[-1][0].preview.shape, (64, 80, 3))

    def test_reject_damage_and_retry_only_completed_frames(self):
        faults = ("checksum", "zlib", "base64", "bitpix", "truncated")
        self.room.faults = {2*i + 1: fault for i, fault in enumerate(faults)}
        self.observe([dict(kind="expose", count=len(faults))])
        self.verify("completed", list(range(2, 2*len(faults)+1, 2)))
        self.assertEqual(sum("重拍本帧一次" in text for text in self.notes), len(faults))

    def test_repeat_corruption_stops_with_no_files(self):
        self.room.faults = {1: "checksum", 2: "checksum"}
        with self.assertRaisesRegex(EquipmentError, "重拍后"):
            self.observe([dict(kind="expose", count=3)])
        self.assertEqual(self.room.count, 2)
        self.verify("failed", [])

    def test_socket_loss_never_repeats_uncertain_exposure(self):
        self.room.faults = {2: "disconnect"}
        with self.assertRaisesRegex(EquipmentError, "断开|停止曝光"):
            self.observe([dict(kind="expose", count=3)])
        self.assertEqual(self.room.count, 2)
        self.verify("failed", [1])

    def test_broken_xml_is_a_controlled_failure(self):
        self.room.faults = {1: "xml"}
        with self.assertRaisesRegex(EquipmentError, "INDI"):
            self.observe([dict(kind="expose")])
        self.assertEqual(self.room.count, 1)
        self.assertTrue(self.room.aborted.wait(1))
        self.verify("failed", [])

    def test_exposure_alert_stops(self):
        self.room.faults = {1: "alert"}
        with self.assertRaisesRegex(EquipmentError, "曝光失败"):
            self.observe([dict(kind="expose")])
        self.assertTrue(self.room.aborted.wait(1))
        self.verify("failed", [])

    def test_lost_camera_reply_triggers_abort(self):
        self.room.faults = {1: "silent"}
        with self.assertRaisesRegex(EquipmentError, "超时"):
            self.observe([dict(kind="expose", exposure=.01)])
        self.assertTrue(self.room.aborted.wait(1))
        self.verify("failed", [])

    def test_cancel_inflight_exposure_stops_batch(self):
        self.room.faults = {1: "silent"}
        def stop():
            self.room.started.wait(3)
            self.cancel.set()
        thread = Thread(target=stop)
        thread.start()
        self.addCleanup(thread.join)
        with self.assertRaises(Cancelled):
            self.observe([dict(kind="expose", count=3, exposure=60)])
        self.assertTrue(self.room.aborted.wait(1))
        self.verify("cancelled", [])

    def test_phd_loss_then_recovery(self):
        self.room.guide_fault = "drop"
        self.room.time_scale = 1.
        self.observe([dict(kind="guide"), dict(kind="expose", count=3, exposure=.25, guided=True),
                      dict(kind="stop_capture")])
        self.assertTrue(self.room.guide_lost.is_set())
        self.assertGreaterEqual(self.room.guide_opens, 2)
        self.assertTrue(any("重新连接 PHD2" in message for message in self.notes))
        self.assertIn("导星", self.frames[0][0].notice)
        self.assertFalse(self.room.guiding)
        self.verify("completed", [1, 2, 3])

    def test_clean_retry_does_not_inherit_guide_loss_from_discarded_frame(self):
        self.room.faults = {1: "checksum"}
        self.room.guide_fault = "drop"
        self.room.time_scale = 1.
        self.observe([dict(kind="guide"), dict(kind="expose", count=1, exposure=.25, guided=True),
                      dict(kind="stop_capture")])
        self.assertTrue(self.room.guide_lost.is_set())
        self.assertGreaterEqual(self.room.guide_opens, 2)
        self.assertTrue(any("重拍本帧一次" in message for message in self.notes))
        self.verify("completed", [2])
        self.assertEqual(self.frames[0][0].notice, "")

    def test_guide_loss_during_preview_or_saving_does_not_mark_delivered_image(self):
        guide = GuideFeedback(self.rig, False, self.cancel, self.notes.append)

        def interrupt_then(operation):
            def invoke(*args, **kwargs):
                guide.interrupt()
                return operation(*args, **kwargs)
            return invoke

        with (patch("astroweave.observing.GuideFeedback", return_value=guide),
              patch("astroweave.observing.decode_frame", side_effect=interrupt_then(decode_frame)),
              patch("astroweave.observing.save_frame", side_effect=interrupt_then(save_frame))):
            self.observe([dict(kind="guide"), dict(kind="expose", count=2, exposure=.1, guided=True),
                          dict(kind="stop_capture")])
        self.assertGreaterEqual(guide.interruptions, 4)
        self.assertEqual([f.notice for f, _ in self.frames], ["", ""])
        self.verify("completed", [1, 2])

    def test_bursts_of_good_guide_frames_do_not_override_recovery_duration(self):
        self.room.guide_fault = "intermittent"
        self.room.time_scale = 1.
        self.rig["guide_settle"].update(time=1, timeout=2)
        with self.assertRaisesRegex(EquipmentError, "停止开启新曝光"):
            self.observe([dict(kind="guide"), dict(kind="expose", count=3, exposure=.6, guided=True)])
        self.assertTrue(self.room.guide_lost.is_set())
        self.assertEqual(self.room.count, 1)
        self.assertIn("导星", self.frames[0][0].notice)
        self.assertFalse(self.room.guiding)
        self.verify("failed", [1])

    def test_failed_calibration_stops_guide_without_opening_shutter(self):
        self.room.guide_fault = "calibration"
        self.rig["guide_timeout"] = self.rig["guide_settle"]["timeout"] = 1
        with self.assertRaisesRegex(EquipmentError, "导星校准失败.*star did not move enough.*校准步长"):
            self.observe([dict(kind="guide"), dict(kind="expose", guided=True)])
        self.assertIn("stop_capture", self.room.rpc)
        self.assertEqual(self.room.count, 0)
        self.assertFalse(self.room.guiding)
        self.verify("failed", [])

    def test_phd_persistent_star_loss_blocks_shutter(self):
        self.room.guide_fault = "lost"
        self.rig["guide_settle"]["timeout"] = 1
        with self.assertRaisesRegex(EquipmentError, "停止开启新曝光"):
            self.observe([dict(kind="guide"), dict(kind="expose", guided=True)])
        self.assertEqual(self.room.count, 0)
        self.assertFalse(self.room.guiding)
        self.verify("failed", [])

    def test_lost_tracking_during_timed_target_blocks_next_frame(self):
        self.room.faults = {1: "tracking"}
        with self.assertRaisesRegex(EquipmentError, "跟踪.*停泊"):
            self.observe(self.target(count=3, guided=False, adaptive=False))
        self.assertEqual(self.room.count, 1)
        self.verify("failed", [1])

    def test_live_preflight_catches_gain_and_bin_before_commands(self):
        for change in (dict(gain=401), dict(binning="4×4")):
            steps = normalize_steps([dict(kind="expose", **change)])
            with self.subTest(change=change), self.assertRaises(EquipmentError):
                preview(steps, self.rig, self.files, True, self.cancel, live=True)
            self.assertEqual(self.room.commands, [])

    def test_late_previous_blob_cannot_replace_the_next_image(self):
        self.room.faults = {2: "late", 3: "first"}
        self.observe([dict(kind="expose", count=3, exposure=.1)])
        self.verify("completed", [1, 2, 3])

    def test_active_other_exposure_blocks_camera_changes_and_unpark(self):
        self.room.initial_updates = [vector("CCD", "CCD_EXPOSURE", "Number",
                                            {"CCD_EXPOSURE_VALUE": 15}, state="Busy")]
        with self.assertRaisesRegex(EquipmentError, "正在曝光"):
            self.observe(self.target())
        self.assertEqual(self.room.commands, [])
        self.verify("failed", [])

    def test_recording_elsewhere_blocks_single_shot_before_gain_change(self):
        self.room.initial_updates = [vector("CCD", "RECORD_STREAM", "Switch",
                                            {"RECORD_OFF": "Off", "RECORD_ON": "On"}, state="Busy")]
        with self.assertRaisesRegex(EquipmentError, "录制"):
            self.observe([dict(kind="expose", count=1, gain=100)])
        self.assertEqual(self.room.commands, [])
        self.verify("failed", [])

    def test_camera_offline_reports_immediately_without_retry(self):
        self.room.faults = {1: "offline"}
        with self.assertRaisesRegex(EquipmentError, "连接中断"):
            self.observe([dict(kind="expose", count=3, exposure=.01)])
        self.assertEqual(self.room.count, 1)
        self.verify("failed", [])

    def test_invalid_slew_readback_requests_abort_and_blocks_shutter(self):
        self.room.bad_readbacks["EQUATORIAL_EOD_COORD"] = {"RA": "?", "DEC": "1"}
        with self.assertRaisesRegex(EquipmentError, "RA"):
            self.observe(self.target())
        self.assertTrue(self.room.motion_aborted.wait(1))
        self.assertEqual(self.room.count, 0)
        self.verify("failed", [])

    def test_invalid_filter_readback_blocks_shutter(self):
        self.room.bad_readbacks["FILTER_SLOT"] = {"FILTER_SLOT_VALUE": "?"}
        with self.assertRaisesRegex(EquipmentError, "FILTER_SLOT_VALUE"):
            self.observe([dict(kind="expose", filter_slot=2)])
        self.assertEqual(self.room.count, 0)
        self.verify("failed", [])

    def test_external_filter_record_preserves_original_inconsistent_camera_header(self):
        self.room.faults = {1: "filter_header"}
        self.room.initial_updates.append(vector("Wheel", "FILTER_NAME", "Text",
                                               {"FILTER_SLOT_NAME_2": "Green"}, define=True))
        self.observe([dict(kind="filter", slot=2), dict(kind="expose")])
        self.verify("completed", [1])
        frame, path = self.frames[0]
        self.assertIn("核对滤镜", frame.notice)
        with fits.open(path) as hdus:
            self.assertEqual(hdus[0].header["FILTER"], "Red")
            self.assertEqual(hdus[0].verify_checksum(), 1)
        records = (json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines())
        row = next(r for r in records if r["event"] == "frame")
        self.assertEqual((row["wheel_slot"], row["wheel_filter"], row["camera_filter"]), (2, "Green", "Red"))

    def test_wheel_moved_during_exposure_keeps_suspect_frame_and_stops(self):
        self.room.faults = {1: "wheel_moved"}
        with self.assertRaisesRegex(EquipmentError, "滤镜轮槽位已改变"):
            self.observe([dict(kind="expose", filter_slot=2, count=3)])
        self.assertEqual(self.room.count, 1)
        self.assertIn("实际为 3", self.frames[0][0].notice)
        self.verify("failed", [1])

    def test_out_of_space_mid_save_keeps_existing_files_and_cleans_partial(self):
        self.files["format"] = "TIFF"
        protected = self.path / "test" / "0001.tiff"
        protected.parent.mkdir()
        protected.write_bytes(b"old")

        def disk_full(stream, *args, **kwargs):
            stream.write(b"partial")
            raise OSError(ENOSPC, "disk full")

        with patch("astroweave.exposure.tifffile.imwrite", side_effect=disk_full):
            with self.assertRaisesRegex(EquipmentError, "disk full"):
                self.observe([dict(kind="expose", count=2)])
        self.assertEqual(self.room.count, 1)
        self.assertEqual(list(protected.parent.iterdir()), [protected])
        self.assertEqual(protected.read_bytes(), b"old")
        self.verify("failed", [])

    def test_unusable_subdirectory_stops_before_unpark(self):
        (self.path / "test").write_text("untouched")
        with self.assertRaisesRegex(ValueError, "无法写入"):
            self.observe(self.target())
        self.assertEqual(self.room.commands, [])
        self.assertEqual((self.path / "test").read_text(), "untouched")
        self.verify("failed", [])

    def test_incompatible_gain_stops_before_unpark(self):
        with self.assertRaisesRegex(EquipmentError, "gain"):
            self.observe(self.target(gain=401))
        self.assertEqual(self.room.commands, [])
        self.assertTrue(self.room.parked)
        self.verify("failed", [])

    def test_corrupt_focus_frames_return_to_start_without_saving_them(self):
        # Four science frames, then two valid focus samples at the initial
        # position. Both packets from the first displaced position are bad.
        self.room.faults = {7: "truncated", 8: "checksum"}
        with self.assertRaisesRegex(EquipmentError, "起始位置.*停泊"):
            self.observe(self.target())
        self.assertIn(950, self.room.moves)
        self.assertEqual(self.room.focus, 1000)
        self.assertFalse(self.room.guiding)
        self.verify("failed", [1, 2, 3, 4])

    def test_cloud_cover_stops_autofocus_and_resumes_no_exposures(self):
        self.room.faults = {5: "cloud", 6: "cloud"}
        with self.assertRaisesRegex(EquipmentError, "星点不足"):
            self.observe(self.target())
        self.assertFalse(self.room.guiding)
        self.assertEqual(self.room.count, 6)
        self.verify("failed", [1, 2, 3, 4])
