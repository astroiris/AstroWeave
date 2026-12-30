"""Exercise saved observing sites when bundled IERS predictions have aged."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from math import isfinite
import os
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from astropy.coordinates import SkyCoord
from astropy.time import Time
from astropy.utils import iers
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

from astroweave.alignment import polar_error
from astroweave.connections import ConnectionModel
from astroweave.earth_orientation import offline_iers
from astroweave.mount import MountPanel
from astroweave.session import Session
from astroweave.site import horizontal


SITE = {"latitude": 34., "longitude": 117., "elevation": 150.}


def policy():
    return iers.conf.auto_download, iers.conf.auto_max_age, iers.conf.iers_degraded_accuracy


@contextmanager
def expired_predictions():
    # Exercise the same failure even when CI happens to have a new data file.
    table = iers.IERS_B.open()
    original = table.ut1_utc

    def ut1(*args, **kwargs):
        if iers.conf.auto_max_age is not None:
            raise ValueError("predictive values older than auto_max_age")
        return original(*args, **kwargs)

    with (iers.conf.set_temp("auto_max_age", 30.0),
          patch.object(iers.earth_orientation_table, "get", return_value=table),
          patch.object(table, "ut1_utc", side_effect=ut1) as read):
        yield read


class OfflineCoordinateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def panel(self, saved):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = QSettings(directory.name + "/location.ini", QSettings.Format.IniFormat)
        if saved:
            settings.setValue("site/longitude", 117.)
            settings.sync()
            settings = QSettings(settings.fileName(), QSettings.Format.IniFormat)
        panel = MountPanel(settings, ConnectionModel(settings, Session()))
        self.addCleanup(panel.close)
        return panel

    def test_saved_and_new_longitude_update_the_clock_offline(self):
        before = policy()
        with expired_predictions() as read:
            for saved in (True, False):
                panel = self.panel(saved)
                if not saved:
                    self.assertIn("—", panel.sidereal.text())
                    panel.settings.setValue("site/longitude", 117.)
                    panel.refresh()
                self.assertRegex(panel.sidereal.text(), r"当地恒星时 \d\d:\d\d:\d\d")
            self.assertTrue(read.called)
        self.assertEqual(policy(), before)

    def test_unreadable_rotation_table_does_not_prevent_startup(self):
        before = policy()
        with expired_predictions() as read:
            read.side_effect = OSError("cannot read UT1")
            panel = self.panel(True)
            self.assertTrue(read.called)
            self.assertRegex(panel.sidereal.text(), r"当地恒星时 \d\d:\d\d:\d\d")
        self.assertEqual(policy(), before)

    def test_horizontal_and_polar_coordinates_with_expired_predictions(self):
        before = policy()
        with expired_predictions() as read:
            time = Time("2021-03-12T20:00:00")
            alt, az = horizontal(("M31", 10.684792, 41.269056), SITE, time)
            self.assertTrue(-90 <= alt <= 90 and 0 <= az < 360)
            self.assertTrue(read.called)
            read.reset_mock()
            samples = [(SkyCoord(ra, 40, unit="deg"), Time("2021-03-12T20:00:00"))
                       for ra in (10, 35, 60)]
            result = polar_error(samples, SITE)
            self.assertTrue(isfinite(result.total))
            self.assertTrue(read.called)
        self.assertEqual(policy(), before)

    def test_restore_after_overlapping_workers_and_exception(self):
        before = policy()
        entered, finish = Event(), Event()

        def worker():
            with offline_iers():
                entered.set()
                if not finish.wait(10):
                    raise TimeoutError("clock did not finish")
                self.assertEqual(policy(), (False, None, "warn"))

        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                with self.assertRaisesRegex(RuntimeError, "cancel"):
                    with offline_iers():
                        future = pool.submit(worker)
                        self.assertTrue(entered.wait(5))
                        raise RuntimeError("cancel")
                self.assertEqual(policy(), (False, None, "warn"))
            finally:
                finish.set()
            future.result(timeout=5)
        self.assertEqual(policy(), before)
