from threading import Event
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from astropy.coordinates import SkyCoord

from astroweave.indi import Cancelled, EquipmentError, IndiClient
from astroweave.observing import center_target, expand_target, required_roles, run_steps


class CenterTargetTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(vectors={})
        self.cancel = Event()
        self.step = dict(kind="goto", ra=.01, dec=72.)
        self.rig = dict(names={"mount": "m", "camera": "c"}, center_exposure=3, center_tolerance=1.,
                        center_retries=1, settle=0, no_sync=True, camera_timeout=8,
                        preview_stretch="自动", index_dir="/chosen")
        self.target = SkyCoord(.01, 72., unit="deg")
        for name in ("prepare_camera", "decode_frame", "solve_image", "center_and_scale"):
            mocked = patch("astroweave.observing." + name)
            setattr(self, name, mocked.start())
            self.addCleanup(mocked.stop)

    def run_center(self, *centers):
        self.center_and_scale.side_effect = [(s, 1, 1) for s in centers]
        return center_target(self.client, self.step, self.rig, self.cancel, Mock())

    def test_goto_confirmation_uses_actual_angular_distance(self):
        mount = IndiClient("localhost", 1, self.cancel)
        mount.property = Mock(return_value=SimpleNamespace(state="Idle"))
        mount.select = Mock()
        mount.command = Mock()
        for declination, expected in ((89, True), (-89, True), (0, False)):
            with self.subTest(dec=declination):
                mount.slew("mount", 359.9, declination)
                target = mount.command.call_args.args[2]
                measured = SimpleNamespace(values={"RA": (target["RA"] + .1) % 24, "DEC": target["DEC"]})
                confirm = mount.command.call_args.kwargs["confirm"]
                self.assertEqual(confirm(measured), expected)

    def test_wrap_and_verify_independently(self):
        result = self.run_center(SkyCoord(359.8, 72., unit="deg"), self.target)
        self.assertIn("目标已居中", result)
        self.assertAlmostEqual(self.client.slew.call_args.args[1], .22, places=3)
        self.client.sync_coordinates.assert_not_called()
        self.assertEqual(self.solve_image.call_count, 2)
        self.assertTrue(all(c.kwargs["force"] for c in self.solve_image.call_args_list))

    def test_on_target_needs_one_image_and_no_motion(self):
        self.assertIn("0.00′", self.run_center(self.target))
        self.client.slew.assert_not_called()
        self.client.take_exposure.assert_called_once()

    def test_sync_is_opt_in_and_final_miss_fails(self):
        self.rig["no_sync"] = False
        self.client.vectors["m", "ON_COORD_SET"] = SimpleNamespace(permission="rw", values={"SYNC": "Off"})
        off = SkyCoord(.2, 72., unit="deg")
        with self.assertRaisesRegex(EquipmentError, "仍未居中"):
            self.run_center(off, off)
        self.client.sync_coordinates.assert_called_once_with("m", off)
        self.client.slew.assert_called_once_with("m", .01, 72., 0)

    def test_solver_error_or_cancel_never_issues_correction(self):
        self.solve_image.side_effect = EquipmentError("未找到解")
        with self.assertRaisesRegex(EquipmentError, "未找到解"):
            self.run_center()
        self.solve_image.side_effect = lambda *a, **k: self.cancel.set()
        with self.assertRaises(Cancelled):
            self.run_center(self.target)
        self.client.slew.assert_not_called()

    def test_prerequisites_and_target_order(self):
        self.assertEqual(required_roles([self.step]), {"mount"})
        self.rig.update(goto_center=True, names={"mount": "m", "camera": ""})
        with patch("astroweave.observing.IndiClient") as hardware:
            with self.assertRaisesRegex(ValueError, "相机"):
                run_steps([self.step], self.rig, {}, False, self.cancel, Mock(), Mock())
            hardware.assert_not_called()
        steps = expand_target(dict(kind="timed_target", ra=1, dec=2, guided=True, unpark=False,
                                   start=1, deadline=100, target="M", exposure=4, count=3))
        self.assertEqual([s["kind"] for s in steps][2:5], ["goto", "guide", "expose"])
