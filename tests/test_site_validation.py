"""A missing or damaged observer location must never turn into a valid 0° site."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

from astroweave.cli import settings_for
from astroweave.indi import EquipmentError
from astroweave.observing import rig_settings, validate_windows
from astroweave.site import site_settings
from astroweave.window import MainWindow


class SiteValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "location.ini"
        self.settings = settings_for(self.path)
        self.settings.setValue("connection/startup_scan", False)
        self.settings.setValue("site/enabled", True)
        self.settings.setValue("site/latitude", 0.)
        self.settings.setValue("site/longitude", 0.)
        self.target = dict(kind="timed_target", count=1, exposure=1, latitude=0., longitude=0.,
                           deadline=int(time()) + 300)

    def test_explicit_zero_optional_elevation_and_inclusive_limits(self):
        site = site_settings(self.settings)
        self.assertEqual((site["latitude"], site["longitude"], site["elevation"]), (0., 0., 0.))
        validate_windows([self.target], rig_settings(self.settings))
        for lat, lon, elevation in ((90, 180, 9000), (-90, -180, -500)):
            for key, value in (("latitude", lat), ("longitude", lon), ("elevation", elevation)):
                self.settings.setValue("site/" + key, str(value))
            site = site_settings(self.settings)
            self.assertEqual((site["latitude"], site["longitude"], site["elevation"]), (lat, lon, elevation))

    def test_invalid_coordinate_cannot_pass_as_zero_or_run_a_saved_plan(self):
        for key, bad in (("latitude", ""), ("longitude", "broken"), ("latitude", "nan"),
                         ("longitude", float("inf")), ("latitude", -90.01), ("longitude", 180.01),
                         ("elevation", "unavailable"), ("elevation", 9001), ("latitude", False)):
            with self.subTest(key=key, value=bad):
                self.settings.setValue("site/" + key, bad)
                with self.assertRaisesRegex(ValueError, "观测地点"):
                    site_settings(self.settings)
                rig = rig_settings(self.settings)
                with self.assertRaisesRegex(EquipmentError, "观测地点"):
                    validate_windows([self.target], rig)
                validate_windows([{"kind": "expose"}], rig)
                self.settings.setValue("site/" + key, 0.)
                validate_windows([self.target], rig_settings(self.settings))

    def test_removed_coordinates_do_not_match_a_saved_zero_degree_plan(self):
        self.settings.remove("site/longitude")
        self.settings.sync()
        plain = QSettings(str(self.path), QSettings.Format.IniFormat)
        with self.assertRaisesRegex(EquipmentError, "观测地点"):
            validate_windows([self.target], rig_settings(plain))
        self.assertFalse(plain.contains("site/longitude"))

    def test_invalid_site_blocks_only_dependent_desktop_actions_and_can_be_repaired(self):
        self.settings.setValue("site/longitude", "missing")
        window = MainWindow(self.settings)
        self.addCleanup(window.close)
        window.show()
        self.app.processEvents()
        capture = window.capture
        self.assertIn("—", capture.mount.sidereal.text())
        sky = capture.atlas_page
        sky.selected_target = ("M 31", 10.68, 41.27)
        sky.update_horizontal()
        self.assertNotIn("高度", sky.horizontal.text())
        self.assertIn("经度", sky.horizontal.text())
        capture.navigation.button(2).click()
        imaging = capture.imaging
        polar = imaging.polar
        imaging.tabs.setCurrentIndex(next(i for i in range(imaging.tabs.count())
                                          if imaging.tabs.tabText(i) == "极轴校准"))
        self.app.processEvents()
        self.assertFalse(polar.capture.isEnabled())
        self.assertFalse(polar.open.isEnabled())
        self.assertIn("经度", polar.site_label.text())
        with patch("astroweave.imaging.PlanDialog") as dialog:
            imaging.sequence.plan_targets()
            dialog.assert_not_called()
        self.assertTrue(capture.options.site.isVisible())
        self.assertEqual(self.settings.value("site/longitude"), "missing")
        capture.options.site.controls["longitude"].setValue(0.)
        capture.options.site.save.click()
        capture.navigation.button(2).click()
        self.app.processEvents()
        self.assertTrue(polar.open.isEnabled())
        self.assertIn("高度", sky.horizontal.text())
        validate_windows([self.target], rig_settings(self.settings))


if __name__ == "__main__":
    unittest.main()
