import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from astropy.time import Time
from PyQt6.QtCore import QSettings, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication

from astroweave import ASSETS
from astroweave.coordinate_target import to_icrs
from astroweave.ui import STYLE, THEMES
from astroweave.window import MainWindow


class CoordinateTests(unittest.TestCase):
    def test_galactic_origin_and_ecliptic_longitude(self):
        center = to_icrs("galactic", "0", "0")
        self.assertAlmostEqual(center.ra.deg, 266.405, places=3)
        self.assertAlmostEqual(center.dec.deg, -28.936, places=3)
        summer = to_icrs("ecliptic", "90", "0")
        self.assertAlmostEqual(summer.ra.deg, 90, places=3)
        self.assertAlmostEqual(summer.dec.deg, 23.4393, places=3)

    def test_ra_units_declination_sign_and_reference_epochs(self):
        a = to_icrs("icrs", "12:30:00", "−00:30:00", hours=True)
        self.assertAlmostEqual(a.ra.deg, 187.5)
        self.assertAlmostEqual(a.dec.deg, -.5)
        self.assertAlmostEqual(to_icrs("icrs", "24:00:00", "0", True).ra.deg, 0)
        for key in ("j2000", "b1950", "date", "ecliptic_date"):
            other = to_icrs(key, "187.5", "-0.5", now=Time("J2050"))
            self.assertGreater(other.separation(a).arcsec, .001)
        for lon, lat in (("25", "0"), ("0", "-91"), ("4:75:00", "0"), ("", "0")):
            with self.assertRaises(ValueError):
                to_icrs("icrs", lon, lat, hours=True)


class FramingUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = QSettings(tmp.name + "/app.ini", QSettings.Format.IniFormat)
        self.win = MainWindow(self.settings)
        self.addCleanup(self.win.close)

    def test_dialog_previews_without_slewing_then_goto_uses_selected_policy(self):
        page = self.win.capture.atlas_page
        def enter():
            dialog = page.coordinate_dialog
            dialog.system.setCurrentIndex(dialog.system.findData("galactic"))
            dialog.lon.setText("0")
            dialog.lat.setText("-99")
            self.assertFalse(dialog.apply.isEnabled())
            dialog.lat.setText("0")
            dialog.name.setText("银心")
            dialog.apply.click()
        for verify in (True, False):
            if not verify:
                self.settings.setValue("devices/mount/coordinate_center", False)
                page.reset()
            with patch.object(page.session, "start", return_value=True) as start:
                QTimer.singleShot(0, enter)
                page.by_coordinate.click()
                start.assert_not_called()
                self.assertEqual(page.selected_target[0], "银心")
                self.assertAlmostEqual(page.atlas.ra, 266.405, places=3)
                self.assertEqual(page.center_after_goto.isChecked(), verify)
                page.goto_target()
                with patch("astroweave.capture.run_steps") as run:
                    start.call_args.args[0](None, None, None)
                    self.assertEqual(run.call_args.args[0][0]["center"], verify)
                    self.assertAlmostEqual(run.call_args.args[0][0]["dec"], -28.936, places=3)

    def test_theme_persistence_and_shared_icon(self):
        styles = set()
        combo = self.win.capture.options.theme
        for key in THEMES:
            combo.setCurrentIndex(combo.findData(key))
            styles.add(self.win.styleSheet())
        self.assertEqual(len(styles), len(THEMES))
        self.assertIn(STYLE, styles)
        reopened = MainWindow(self.settings)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.styleSheet(), self.win.styleSheet())
        brand = QIcon(str(ASSETS / "astroweave.png"))
        self.assertFalse(brand.isNull())
        self.assertEqual(brand.pixmap(32).toImage(), self.win.windowIcon().pixmap(32).toImage())
