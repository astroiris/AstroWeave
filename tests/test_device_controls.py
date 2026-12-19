import os
from tempfile import TemporaryDirectory
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QSettings
from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import QApplication, QPushButton

from astroweave.connections import ConnectionModel, ConnectionRow
from astroweave.capture import CapturePage
from astroweave.devices import DeviceWorkspace
from astroweave.indi import Equipment
from astroweave.presets import DevicePresets
from astroweave.session import Session


class DeviceControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = QSettings(tmp.name + "/saved.ini", QSettings.Format.IniFormat)
        self.settings.setValue("devices/filter/alias", "wheel")
        self.settings.setValue("devices/filter/slot", 3)
        self.settings.setValue("devices/filter/filters", [{"name": "L"}, {"name": "OIII"}])
        self.settings.setValue("connection/filter", "Wheel")
        self.session = Session()
        self.model = ConnectionModel(self.settings, self.session)
        self.devices = DeviceWorkspace(self.settings, self.model)
        self.presets = DevicePresets(self.settings, self.model)
        self.presets.saved.connect(self.devices.refresh_defaults)

    def test_live_switch_uses_driver_slots_and_keeps_saved_default(self):
        self.model.equipment["Wheel"] = Equipment("Wheel", frozenset({"filter"}), True, True, (),
                                                  ((1, "Red"), (2, "Green"), (3, "Blue")), 1)
        self.model.changed.emit()
        form = self.devices.device_forms["filter"]
        self.assertEqual(len(form.slots), 3)
        self.assertIn("当前", form.slots[1].text())
        self.assertIn("OIII", form.slots[2].text())
        commands = QSignalSpy(form.command)
        form.slots[2].click()
        self.assertEqual(list(commands[0]), ["filter", 2])
        self.assertEqual(self.settings.value("devices/filter/slot", type=int), 3)

    def test_camera_labels_preserve_actual_driver_names_and_instances(self):
        form = self.devices.device_forms["camera"]
        row = form.findChild(ConnectionRow)
        for raw, label in (
            ("ToupCam ATR3CMOS26000KPA", "图谱天文 ATR3CMOS26000KPA"),
            ("ToupTek Astro ATR2600C #2", "ToupTek Astro ATR2600C #2"),
            ("Other 26000KPA", "Other 26000KPA"),
            ("ZWO CCD ASI678MM", "ZWO ASI678MM"),
        ):
            with self.subTest(raw=raw):
                self.model.select("camera", raw)
                row.refresh()
                self.assertEqual(row.combo.currentData(), raw)
                self.assertEqual(row.combo.currentText(), label)
        self.assertFalse(hasattr(self.presets.forms["camera"], "camera_model"))

    def test_all_presets_in_settings_and_no_hardware_action_on_save(self):
        for key, form in self.devices.device_forms.items():
            self.presets.select_device(key)
            self.assertEqual(self.presets.selector.currentData(), key)
            self.assertFalse(any(b.text() == "保存预设" for b in form.findChildren(QPushButton)))
        commands = QSignalSpy(self.devices.command)
        live = self.devices.device_forms["camera"].targets["temperature"]
        live.setValue(-15)
        form = self.presets.forms["camera"]
        form.controls["temperature"].setValue(-5)
        form.save()
        self.assertEqual(self.settings.value("devices/camera/temperature", type=float), -5)
        self.assertEqual(live.value(), -15)
        self.assertEqual(len(commands), 0)

    def test_preview_uses_connected_slots_with_local_names(self):
        page = CapturePage(self.settings)
        wheel = Equipment("Wheel", frozenset({"filter"}), True, True, (),
                          tuple((i, f"Filter {i}") for i in range(1, 9)), 2)
        page.connections.equipment["Wheel"] = wheel
        page.connections.changed.emit()
        choices = page.imaging.snapshot.filter
        self.assertIn("OIII", choices.itemText(choices.findData(2)))
        choices.setCurrentIndex(choices.findData(8))
        self.assertEqual(choices.currentData(), 8)
        self.assertIn("Filter 8", choices.currentText())
        page.connections.reset_endpoint()
        self.assertEqual(choices.currentData(), 0)

    def test_switch_camera_uses_driver_gain_and_discards_last_models_controls(self):
        self.settings.setValue("imaging/gain", 100)
        self.settings.setValue("devices/camera/gain", 100)
        page = CapturePage(self.settings)
        snapshot = page.imaging.snapshot
        self.assertEqual(snapshot.values()["gain"], -1)
        page.connections.select("camera", "Camera A")
        snapshot.controls["gain"].setValue(10)
        page.connections.changed.emit()
        self.assertEqual(snapshot.values()["gain"], 10)
        page.connections.select("camera", "Camera B")
        self.assertEqual(snapshot.values()["gain"], -1)
