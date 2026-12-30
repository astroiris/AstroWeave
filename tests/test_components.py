import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QProcess, QSettings
from PyQt6.QtWidgets import QApplication

from astroweave.components import DRIVERS, DriverOptions, backup_command, enabled_drivers
from astroweave.connections import ConnectionModel
from astroweave.session import Session


class ComponentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = temp.name
        self.settings = QSettings(temp.name + "/settings.ini", QSettings.Format.IniFormat)
        self.installed = {}
        self.enter_patch("astroweave.components.program", side_effect=self.installed.get)
        self.enter_patch("astroweave.components.which", side_effect=lambda name: "/usr/bin/" + name)
        self.page = DriverOptions(self.settings, ConnectionModel(self.settings, Session()))
        self.dialog = self.page.catalog
        self.start = self.enter_patch("astroweave.components.QProcess.start")
        self.enter_patch("astroweave.components.QProcess.readAllStandardOutput", return_value=b"")
        self.dialog.refresh()
        self.addCleanup(self.page.close)

    def enter_patch(self, *args, **kwargs):
        mock = patch(*args, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def choose(self, key):
        index = next(i for i, d in enumerate(self.dialog.missing) if d.key == key)
        self.dialog.list.setCurrentRow(index)
        return self.dialog.selected

    def complete_step(self, code=0):
        self.dialog.finished(code, QProcess.ExitStatus.NormalExit)

    @unittest.skipIf(os.name == "nt", "Linux APT driver installation")
    def test_empty_install_then_selected_camera_appears(self):
        self.assertFalse(self.page.empty.isHidden())
        self.assertEqual(len(self.dialog.missing), len(DRIVERS))
        driver = self.choose("playerone")
        self.start.assert_not_called()
        self.dialog.install.click()
        self.start.assert_called_once_with("/usr/bin/pkexec", ["/usr/bin/apt-get", "update"])
        self.complete_step()
        self.assertEqual(self.start.call_args.args[1][-3:], ["install", "indi-playerone", "indi-bin"])
        self.installed[driver.executable] = "/usr/bin/" + driver.executable
        self.installed["indiserver"] = "/usr/bin/indiserver"
        self.complete_step()
        self.assertTrue(self.page.empty.isHidden())
        self.assertFalse(self.page.entries[driver.key].isHidden())
        self.assertFalse(self.page.entries["server"].isHidden())
        self.assertNotIn(driver, self.dialog.missing)
        self.assertFalse(self.page.controls[driver.key].isChecked())

    @unittest.skipIf(os.name == "nt", "Linux APT driver installation")
    def test_failed_or_unverified_install_can_retry_same_component(self):
        driver = self.choose("qhy")
        self.dialog.install.click()
        self.complete_step(100)
        self.assertIn("未完成", self.dialog.status.text())
        self.assertEqual(self.dialog.selected, driver)
        self.dialog.install.click()
        self.complete_step()
        self.complete_step()
        self.assertIn(driver.executable, self.dialog.status.text())
        self.assertTrue(self.page.entries[driver.key].isHidden())
        self.assertTrue(self.dialog.install.isEnabled())

    @unittest.skipIf(os.name == "nt", "Local INDI service is Linux-only")
    def test_inventory_uses_installed_executables_and_existing_settings(self):
        self.installed["indi_asi_ccd"] = "/usr/lib/astroweave/indi/bin/indi_asi_ccd"
        self.settings.setValue("drivers/zwo", True)
        self.settings.setValue("drivers/qhy", True)
        self.page.refresh()
        self.dialog.refresh()
        self.assertEqual([d.key for d in enabled_drivers(self.settings)], ["zwo"])
        self.assertNotIn("zwo", [d.key for d in self.dialog.missing])
        self.start.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows remote INDI setup")
    def test_windows_catalog_describes_remote_indi_and_offers_phd2(self):
        self.assertEqual([d.key for d in self.dialog.missing], ["phd2"])
        self.assertIn("INDI", self.dialog.detail.text())
        self.assertTrue(self.page.start.isHidden())
        self.assertTrue(self.dialog.install.isHidden())
        self.assertEqual(enabled_drivers(self.settings), [])
        self.start.assert_not_called()

    def test_reject_missing_backup_before_install(self):
        with self.assertRaisesRegex(ValueError, "校验"):
            backup_command("touptek", self.directory)
        self.start.assert_not_called()
