import os
from tempfile import TemporaryDirectory
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

from astroweave.connections import ConnectionModel
from astroweave.indi import IndiClient, Vector
from astroweave.mount import MountPanel
from astroweave.session import Session


class MountGuideRateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = QSettings(tmp.name + "/state.ini", QSettings.Format.IniFormat)
        self.session = Session()
        self.model = ConnectionModel(settings, self.session)
        self.panel = MountPanel(settings, self.model)
        self.panel.endpoint = ("localhost", 7624, "OnStep")
        self.panel.reader = IndiClient("localhost", 7624, None)
        self.vectors = self.panel.reader.vectors
        self.vectors["OnStep", "CONNECTION"] = Vector("Switch", {"CONNECT": "On"}, state="Ok")

    def test_onstep_driver_reports_readonly_independent_axes(self):
        vector = Vector("Number", {"GUIDE_RATE_WE": "0.25", "GUIDE_RATE_NS": "0.5"}, permission="ro")
        self.vectors["OnStep", "GUIDE_RATE"] = vector
        self.panel.refresh(update_clock=False)
        self.assertIn("RA 0.25×", self.panel.guide_rates.text())
        self.assertIn("Dec 0.5×", self.panel.guide_rates.text())
        self.assertIn("只读", self.panel.guide_rates.text())
        vector.values["GUIDE_RATE_WE"] = "nan"
        self.assertIn("RA —", self.panel.guide_rate_text())
        vector.state = "Alert"
        self.assertIn("异常", self.panel.guide_rate_text())
        self.vectors["OnStep", "CONNECTION"].values["CONNECT"] = "Off"
        self.assertIn("等待赤道仪连接", self.panel.guide_rate_text())

    def test_slew_speed_and_timed_pulses_are_not_guide_rate(self):
        self.vectors["OnStep", "TELESCOPE_SLEW_RATE"] = Vector("Switch", {"SLEW_GUIDE": "On"})
        self.vectors["OnStep", "TELESCOPE_TIMED_GUIDE_NS"] = Vector("Number", {"TIMED_GUIDE_N": "250"})
        self.assertIn("驱动未报告", self.panel.guide_rate_text())
