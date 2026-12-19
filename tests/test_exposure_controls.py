import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import QApplication

from astroweave.parameters import Parameter, make_control


class ExposureControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.exposure = make_control(Parameter("exposure", "曝光", 1.0, .000001, 3600, " s"),
                                     1.0, with_slider=True)

    def test_driver_maximum_and_compact_units(self):
        self.exposure.set_driver_range((.000032, 2000))
        for seconds, shown, unit in ((.00015, "150", "µs"), (.003593, "3.593", "ms"),
                                     (300, "300", "s"), (2000, "2000", "s")):
            with self.subTest(seconds=seconds):
                self.exposure.setValue(seconds)
                self.assertEqual(self.exposure.value(), seconds)
                self.assertEqual(self.exposure.number.text(), shown)
                self.assertEqual(self.exposure.units.currentText(), unit)
        self.exposure.setValue(2500)
        self.assertEqual(self.exposure.value(), 2000)

    def test_unit_change_keeps_exposure_and_slider_uses_millisecond_band(self):
        self.exposure.setValue(.00015)
        changes = QSignalSpy(self.exposure.valueChanged)
        self.exposure.units.setCurrentText("ms")
        self.assertEqual(self.exposure.value(), .00015)
        self.assertEqual(self.exposure.number.text(), "0.15")
        self.assertEqual(len(changes), 0)
        self.exposure.slider.setValue(self.exposure.slider.maximum() // 2)
        self.assertGreater(self.exposure.value(), .001)
        self.assertLess(self.exposure.value(), 1)
