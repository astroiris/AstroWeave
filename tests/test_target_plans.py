from threading import Event
import unittest
from unittest.mock import Mock, patch

from astroweave.adaptive_guide import GuideFeedback
from astroweave.indi import EquipmentError
from astroweave.observing import compile_steps, required_roles, run_steps
from astroweave.planning import resolve_targets, schedule, visible_windows


class PlanTests(unittest.TestCase):
    def target(self, *, count, exposure, guided=False):
        return dict(kind="timed_target", target="M42", frame="LIGHT", count=count, exposure=exposure,
                    ra=84, dec=-5, gain=-1, offset=-1, binning="1×1", filter_slot=0, delay=0,
                    dither_every=0, start=0, deadline=50000, latitude=0, longitude=0,
                    guided=guided, adaptive=False, unpark=False, refocus_interval=3600)

    def test_refocus_uses_completed_exposure_and_can_cross_targets(self):
        first = self.target(count=2, exposure=1200)
        second = dict(first, target="M31")
        jobs = compile_steps([first, second], {})
        science = [(action["kind"], action.get("count")) for _, action in jobs
                   if action["kind"] in ("refocus", "expose")]
        self.assertEqual(science, [("expose", 2), ("expose", 1), ("refocus", None), ("expose", 1)])
        self.assertIn("focus", required_roles([action for _, action in jobs]))
        long = self.target(count=2, exposure=5400)
        jobs = compile_steps([long], {})
        self.assertEqual([s["kind"] for _, s in jobs], ["window", "goto", "expose", "refocus", "expose"])
        done = self.target(count=3, exposure=1200)
        self.assertNotIn("refocus", [s["kind"] for _, s in compile_steps([done], {})])
        done.pop("refocus_interval")
        self.assertNotIn("refocus", [s["kind"] for _, s in compile_steps([done], {})])

    def test_guided_autofocus_pauses_guiding_reuses_camera_and_resumes(self):
        target = self.target(count=4, exposure=1200, guided=True)
        rig = dict(names={"camera": "Cam", "mount": "Mount", "focus": "Focus"},
                   host="localhost", port=7624, settle=0, autofocus_step=50, autofocus_exposure=2,
                   focus_settle=0, guide_timeout=30, guide_settle={"time": 10},
                   guide_host="localhost", guide_port=4400, latitude=0, longitude=0)
        order = []
        client = Mock()
        client.equipment.return_value.connected = True
        client.property.return_value.bounds = {"FOCUS_ABSOLUTE_POSITION": (0, 1000)}
        with (patch("astroweave.observing.time", return_value=1),
              patch("astroweave.observing.IndiClient") as factory,
              patch("astroweave.observing.request", return_value=True),
              patch("astroweave.observing.GuideFeedback") as monitor,
              patch("astroweave.observing.prepare_camera"),
              patch("astroweave.observing.camera_bayer", return_value=""),
              patch("astroweave.observing.ph_command", side_effect=lambda _, action, _cancel: order.append(action)),
              patch("astroweave.observing.capture_frame",
                    side_effect=lambda *_a, **_kw: (order.append("science"), Mock(notice=""))),
              patch("astroweave.autofocus.autofocus", side_effect=lambda *_a, **_kw: order.append("focus") or "OK") as auto):
            factory.return_value.__enter__.return_value = client
            monitor.return_value.__enter__.return_value.frame_notice.return_value = ""
            result = run_steps([target], rig, {}, False, Event(), Mock(), Mock())
        self.assertIn("4 张", result)
        self.assertEqual(order, ["stop_capture", "guide", "science", "science", "science",
                                 "stop_capture", "focus", "guide", "science", "stop_capture"])
        self.assertIs(auto.call_args.kwargs["client"], client)

    def test_capture_failure_reports_unconfirmed_final_parking(self):
        exposure = dict(self.target(count=1, exposure=1), kind="expose")
        rig = dict(names={"camera": "Cam", "mount": "Mount"}, host="localhost", port=7624)
        client = Mock()
        client.equipment.return_value.connected = True
        with (patch("astroweave.observing.time", return_value=1),
              patch("astroweave.observing.IndiClient") as factory,
              patch("astroweave.observing.prepare_camera"),
              patch("astroweave.observing.camera_bayer", return_value=""),
              patch("astroweave.observing.capture_frame", side_effect=EquipmentError("相机中断"))):
            factory.return_value.__enter__.return_value = client
            with self.assertRaisesRegex(EquipmentError, "相机中断。计划末尾的停泊尚未确认"):
                run_steps([{"kind": "unpark"}, exposure, {"kind": "park"}], rig, {}, False,
                          Event(), Mock(), Mock())
        client.park.assert_called_once_with("Mount", False)
    def test_waiting_briefly_can_save_an_urgent_target(self):
        windows = {"wide": [(0, 100)], "urgent": [(2, 14)], "hidden": []}
        jobs, omitted = schedule(windows, 10, 0)
        self.assertEqual(jobs, [("urgent", 2, 14), ("wide", 12, 100)])
        self.assertEqual(omitted, ["hidden"])

    def test_windows_remain_separate_and_names_deduplicate(self):
        self.assertEqual(visible_windows([1, 1, 0, 1, 1], [0, 120, 240, 360, 480]),
                         [(0, 120), (360, 480)])
        self.assertEqual(len(resolve_targets("M31、m 31\nNGC7000")), 2)
        with self.assertRaisesRegex(ValueError, "未找到"):
            resolve_targets("M31, an unknown target")

    def test_stale_windows_and_changed_site_stop_before_touching_hardware(self):
        target = dict(kind="timed_target", count=1, exposure=10, latitude=30, longitude=115, deadline=100)
        with patch("astroweave.observing.time", return_value=95):
            with self.assertRaisesRegex(EquipmentError, "窗口"):
                run_steps([target], {}, {}, False, Event(), print, print)
        with patch("astroweave.observing.time", return_value=50):
            with self.assertRaisesRegex(EquipmentError, "地点"):
                run_steps([target], {"latitude": 40, "longitude": 115}, {}, False, Event(), print, print)


class GuideFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.guide = GuideFeedback({"guide_host": "", "guide_port": 4400,
                                    "guide_settle": {"pixels": 1.5, "timeout": 1}}, True, Event(), Mock())
        self.guide.initial = {"exposure": 2000, "ra": .7, "dec": .7}
        self.guide.profile = 1
        self.guide.cadence = 2
        self.guide.durations = [1000, 2000, 2500, 4000, 8000]
        self.guide.call = Mock(return_value={"id": 1})
        self.remote = self.guide.initial.copy()
        self.guide.write_parameter = Mock(side_effect=self.remote.__setitem__)
        self.guide.read_parameter = Mock(side_effect=self.remote.__getitem__)
        self.now = 1000.
        clock = patch("astroweave.adaptive_guide.monotonic", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def step(self, ra, dec, snr=20, seconds=2, **values):
        self.now += seconds
        self.guide.event(dict(Event="GuideStep", RADistanceRaw=ra, DECDistanceRaw=dec,
                              SNR=snr, **values))

    def ra_oscillation(self, steps=24, **kwargs):
        for index in range(steps):
            self.step((-1)**index, .1, RADirection="East" if index % 2 else "West",
                      RADuration=150, **kwargs)

    def test_low_snr_changes_one_supported_exposure_with_cooldown(self):
        for _ in range(24):
            self.step(.1, .1, 8)
        for _ in range(24):
            self.step(.1, .1, 11)
        self.guide.write_parameter.assert_called_once_with("exposure", 2500)
        self.assertIsNone(self.guide.trial)

    def test_actual_reversals_reduce_ra_and_drift_raises_dec_after_review(self):
        self.ra_oscillation(12)
        self.guide.write_parameter.assert_not_called()
        self.ra_oscillation(12)
        self.guide.write_parameter.assert_called_once_with("ra", .67)
        for _ in range(24):
            self.step(.1, .1)
        for _ in range(24):
            self.step(.1, 1, DECDirection="North", DECDuration=100)
        self.assertEqual(self.guide.applied["dec"], .73)

    def test_unconfirmed_pulses_saturation_or_short_spans_cannot_change_settings(self):
        for index in range(24):
            self.step((-1)**index, 1, RADirection="West", RADuration=100)
        self.ra_oscillation(24, RALimited=True)
        self.ra_oscillation(24, seconds=.1)
        self.guide.write_parameter.assert_not_called()

    def test_failed_trial_rolls_back_and_same_setting_is_skipped(self):
        self.ra_oscillation()
        for _ in range(12):
            self.step(3, .1)
        self.assertEqual(self.remote["ra"], .7)
        self.assertIn(("ra", .67), self.guide.rejected)
        self.ra_oscillation(60)
        self.assertEqual(self.guide.write_parameter.call_count, 2)

    def test_better_dec_does_not_mask_worsening_ra_trial(self):
        for index in range(24):
            self.step((-1)**index, 3, RADirection="East" if index % 2 else "West", RADuration=120)
        self.assertEqual(self.remote["ra"], .67)
        for _ in range(12):
            self.step(2, .1)
        self.assertEqual(self.remote["ra"], .7)

    def test_manual_guiding_can_leave_exposure_under_native_control(self):
        self.guide.adjust_exposure = False
        for _ in range(48):
            self.step(.2, .2, 5)
        self.guide.write_parameter.assert_not_called()

    def test_lost_write_acknowledgement_recovers_owned_value_at_shutdown(self):
        self.guide.thread = Mock()
        self.guide.read_parameter.side_effect = lambda key, *_: self.remote[key]
        def write(key, value, cleanup=False):
            self.remote[key] = value
            if not cleanup:
                raise EquipmentError("响应超时")
        self.guide.write_parameter.side_effect = write
        with self.assertRaisesRegex(EquipmentError, "超时"):
            self.guide.change("ra", .67)
        self.guide.__exit__(None, None, None)
        self.assertEqual(self.remote["ra"], .7)

    def test_manual_override_during_trial_survives_rollback(self):
        self.ra_oscillation()
        self.remote["ra"] = .5
        for _ in range(12):
            self.step(3, .1)
        self.ra_oscillation(60)
        self.assertEqual(self.remote["ra"], .5)
        self.assertIn("ra", self.guide.overridden)
        self.assertNotIn("ra", self.guide.applied)
        self.guide.write_parameter.assert_called_once_with("ra", .67)

    def test_invalid_or_missing_centroids_cannot_open_shutter(self):
        for _ in range(3):
            self.step(.1, .1)
        token = self.guide.wait_ready()
        self.guide.event({"Event": "GuideStep", "SNR": 20})
        self.assertTrue(self.guide.frame_notice(token))
        self.step(float("nan"), .1)
        self.step(.1, .1, ErrorCode=4)
        self.assertEqual(self.guide.good, 0)
        self.step(.1, .1)
        self.step(.1, .1, seconds=10)
        self.assertEqual(self.guide.good, 1)

    def test_saturated_but_measured_star_keeps_lock_without_tuning(self):
        for _ in range(24):
            self.step(.1, .1, 8, ErrorCode=1)
        self.assertFalse(self.guide.frame_notice(self.guide.wait_ready()))
        self.guide.write_parameter.assert_not_called()
        self.assertFalse(self.guide.samples)
        self.guide.progress.assert_called_once()
        self.assertIn("饱和", self.guide.progress.call_args.args[0])
        for _ in range(24):
            self.step(.1, .1, 8)
        self.guide.write_parameter.assert_called_once_with("exposure", 2500)

    def test_interrupted_or_invalid_guide_steps_do_not_report_persistent_saturation(self):
        self.step(.1, .1, ErrorCode=1)
        self.step(.1, .1, ErrorCode=1)
        self.step(.1, .1, ErrorCode=True)
        self.assertEqual(self.guide.good, 0)
        self.step(.1, .1, ErrorCode=1)
        self.guide.progress.assert_not_called()

    def test_intermittent_saturation_does_not_flood_the_observation_log(self):
        for _ in range(12):
            for _ in range(3):
                self.step(.1, .1, ErrorCode=1)
            self.step(.1, .1)
            self.guide.event({"Event": "SettleDone", "Status": 0})
        self.guide.progress.assert_called_once()
        self.now += 300
        for _ in range(3):
            self.step(.1, .1, ErrorCode=1)
        self.assertEqual(self.guide.progress.call_count, 2)
        self.guide.write_parameter.assert_not_called()

    def test_slow_real_cadence_is_learned_and_socket_backlog_cannot_open_shutter(self):
        for frame in range(1, 7):
            self.step(.1, .1, Frame=frame, Time=9 * frame, seconds=9)
        self.assertEqual(self.guide.cadence, 9)
        token = self.guide.wait_ready()
        self.now += 45
        self.assertTrue(self.guide.frame_notice(token))
        for frame in range(7, 9):
            self.step(.1, .1, Frame=frame, Time=9 * frame, seconds=0)
        self.assertEqual(self.guide.good, 0)
        for frame in range(11, 14):
            self.step(.1, .1, Frame=frame, Time=9 * frame, seconds=0 if frame == 11 else 9)
        self.assertFalse(self.guide.frame_notice(self.guide.wait_ready()))

    def discover(self, reply):
        self.guide.initial = {}
        self.guide.call = Mock(side_effect=reply)
        with patch("astroweave.adaptive_guide.create_connection") as connect:
            connect.return_value.__enter__.return_value.settimeout.side_effect = lambda _: self.guide.stop.set()
            self.guide.watch()
        self.guide.stop.clear()

    def configure_ao(self, key, connected):
        responses = {"get_profile": {"id": 1}, "get_exposure": 2000,
                     "get_exposure_durations": [1000, 2000, 2500],
                     "get_current_equipment": {key: {"name": "AO Simulator", "connected": connected},
                                               "mount": {"name": "OnStep", "connected": True}}}
        self.discover(lambda method: responses[method])

    def test_reports_actual_algorithm_names_for_axes_without_aggression(self):
        def reply(method, params=()):
            if method == "get_algo_param":
                self.assertEqual(params[1], "algorithmName")
                return {"ra": "ZFilter", "dec": "None"}[params[0]]
            return {"get_profile": {"id": 1}, "get_current_equipment": {},
                    "get_algo_param_names": ["algorithmName", "minMove"],
                    "get_exposure": 2000, "get_exposure_durations": [1000, 2000]}[method]
        self.discover(reply)
        self.assertFalse(self.guide.error)
        self.assertEqual(self.guide.initial, {"exposure": 2000})
        log = [args[0] for args, _ in self.guide.progress.call_args_list]
        self.assertTrue(any("RA · ZFilter" in line for line in log))
        self.assertTrue(any("DEC · None" in line for line in log))

    def test_ao_primary_offsets_gate_exposures_and_secondary_bumps_are_ignored(self):
        for adjust, key in ((True, "AO"), (False, "ao")):
            with self.subTest(adjust=adjust):
                self.guide.adjust = adjust
                self.configure_ao(key, True)
                self.assertFalse(self.guide.error)
                self.assertNotIn("ra", self.guide.initial)
                self.assertNotIn("dec", self.guide.initial)
                start = (self.guide.last_frame or 0) + 1
                for frame in range(start, start + 3):
                    self.step(10, 10, Frame=frame, Mount="AO Simulator", Pos=[0, 1], dx=.1, dy=.2)
                    self.step(3, 3, seconds=0, Frame=frame, Mount="OnStep", RALimited=True)
                self.assertFalse(self.guide.frame_notice(self.guide.wait_ready()))
                self.step(0, 0, Mount="AO Simulator", Pos=[9, 9], dx=3, dy=4)
                self.assertEqual(self.guide.good, 0)

    def test_configured_but_disconnected_ao_cannot_write_mount_parameters(self):
        self.configure_ao("AO", False)
        self.assertIn("请先连接", self.guide.error)
        self.guide.call.assert_called_once_with("get_current_equipment")

    def test_external_stop_ends_this_session_even_if_guiding_restarts(self):
        self.ra_oscillation(12)
        self.guide.event({"Event": "GuidingStopped"})
        self.guide.event({"Event": "StartGuiding"})
        self.ra_oscillation()
        self.assertTrue(self.guide.ended.is_set())
        with self.assertRaisesRegex(EquipmentError, "已结束"):
            self.guide.wait_ready()
        self.guide.write_parameter.assert_not_called()

    def test_rapid_recovery_needs_measured_stability_but_dither_does_not_wait_twice(self):
        self.guide.recovery_seconds = 3
        self.guide.event({"Event": "StarLost"})
        self.guide.event({"Event": "AppState", "State": "Guiding"})
        for _ in range(5):
            self.step(.1, .1, seconds=.2)
        self.assertTrue(self.guide.recovering)
        self.step(2., 2., seconds=.2)
        for _ in range(3):
            self.step(.1, .1, seconds=1.)
        self.assertTrue(self.guide.recovering)
        self.step(.1, .1, seconds=1., Frame=20)
        self.assertFalse(self.guide.recovering)
        self.guide.event({"Event": "SettleBegin"})
        self.now += 30
        self.guide.event({"Event": "SettleDone", "Status": 0})
        for frame in range(60, 63):
            self.step(.1, .1, Frame=frame, seconds=.2)
        self.assertFalse(self.guide.recovering)
        self.assertFalse(self.guide.frame_notice(self.guide.wait_ready()))

    def test_loss_in_frame_and_settling_require_three_fresh_samples(self):
        for _ in range(3):
            self.step(.2, .2)
        token = self.guide.wait_ready()
        self.guide.event({"Event": "StarLost"})
        self.assertTrue(self.guide.frame_notice(token))
        self.assertFalse(self.guide.ended.is_set())
        for _ in range(3):
            self.step(.2, .2)
        self.assertFalse(self.guide.frame_notice(self.guide.wait_ready()))
        self.guide.event({"Event": "SettleBegin"})
        self.step(.2, .2)
        self.assertEqual(self.guide.good, 0)
        self.guide.event({"Event": "SettleDone", "Status": 1})
        self.step(.2, .2)
        self.assertEqual(self.guide.good, 0)
        self.guide.event({"Event": "SettleDone", "Status": 0})
        for _ in range(3):
            self.step(.2, .2)
        self.assertFalse(self.guide.frame_notice(self.guide.wait_ready()))
