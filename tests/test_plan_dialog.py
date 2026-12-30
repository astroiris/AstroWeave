"""Drive the desktop planner without discovering or controlling local devices."""

from datetime import datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QSettings, QTimer, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

from astroweave.catalogue_dialog import CatalogueDialog
from astroweave.plan_dialog import PlanDialog, RecommendationDialog
from astroweave.planning import recommendation_pool, resolve_targets
from astroweave.window import MainWindow


def wait_until(predicate, timeout=15):
    end = monotonic() + timeout
    while not predicate() and monotonic() < end:
        QTest.qWait(25)
    if not predicate():
        raise AssertionError("Timed out waiting for the desktop planner")


class PlannerDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.settings = QSettings(str(self.path / "plan.ini"), QSettings.Format.IniFormat)
        self.site = dict(latitude=39.9, longitude=116.4, elevation=50.)
        for key, value in self.site.items():
            self.settings.setValue("site/" + key, value)
        self.settings.setValue("connection/startup_scan", False)
        self.window = MainWindow(self.settings)
        self.addCleanup(self.window.close)
        self.capture = self.window.capture
        self.seq = self.capture.imaging.sequence
        self.when = int(datetime.fromisoformat("2022-12-29T20:00:00+08:00").timestamp())
        self.enterContext(patch("astroweave.plan_dialog.time", side_effect=lambda: self.when))
        self.hardware = self.enterContext(patch.object(self.capture.session, "start", return_value=False))

    def dialog(self):
        d = PlanDialog(self.seq, self.site)
        self.addCleanup(lambda: wait_until(lambda: d.session.operation is None))
        self.addCleanup(d.reject)
        d.show()
        QTest.qWait(5)
        return d

    def test_atlas_collect_and_compile_without_hardware(self):
        sky = self.capture.atlas_page
        for key in ("M31", "M42", "m 31", "M45"):
            sky.query.setText(key)
            sky.find_target()
            sky.add_plan.click()
        self.assertEqual(len(self.seq.draft_targets), 3)
        self.assertIn("3", sky.view_plan.text())
        self.assertFalse(self.seq.steps)
        d = self.dialog()
        d.exposure.setValue(180.)
        d.guide.setChecked(True)
        d.park.setChecked(True)
        d.generate.click()
        wait_until(lambda: d.session.operation is None and not d.pending)
        self.assertTrue(d.use.isEnabled(), d.status.text())
        self.assertIn("相机", d.status.text())
        self.assertEqual(sum(s.get("count", 0) for s in d.steps), 30)
        self.assertTrue(all(s["guided"] for s in d.steps if s["kind"] == "timed_target"))
        self.assertEqual(d.steps[-1]["kind"], "park")
        for width, height in ((750, 490), (960, 580), (1130, 728)):
            d.resize(width, height)
            QTest.qWait(20)
            self.assertFalse(d.grab().isNull())
            self.assertFalse(d.table.isColumnHidden(3))
            self.assertFalse(d.table.isColumnHidden(4))
            self.assertFalse(d.table.horizontalScrollBar().isVisible())
            self.assertFalse(d.sidebar.horizontalScrollBar().isVisible())
        d.altitude.setValue(45)
        self.assertFalse(d.use.isEnabled())
        self.assertFalse(d.steps)
        self.hardware.assert_not_called()

    def test_editing_search_releases_old_target_and_label_picks_do_not_slew(self):
        sky = self.capture.atlas_page
        sky.query.setText("M42")
        sky.find_target()
        self.assertTrue(sky.add_plan.isEnabled())
        QTest.keyClicks(sky.query, "0")
        self.assertIsNone(sky.selected_target)
        self.assertFalse(sky.add_plan.isEnabled())
        self.assertFalse(sky.goto.isEnabled())
        sky.query.clear()
        sky.group.setCurrentIndex(sky.group.findData("星云"))
        self.assertGreater(sky.results.count(), 0)
        self.assertIsNone(sky.selected_target)
        self.assertIn(resolve_targets("M42")[0], sky.atlas.filtered)
        self.assertNotIn(resolve_targets("M31")[0], sky.atlas.filtered)
        sky.reset()
        self.assertIsNone(sky.atlas.filtered)
        chart = sky.atlas
        chart.resize(820, 506)
        chart.zoom(.3)
        chart.grab()
        self.assertTrue(chart.label_hits)
        for i, (rect, target) in enumerate(chart.label_hits):
            self.assertFalse(any(rect.intersects(other) for other, _ in chart.label_hits[:i]))
        rect, target = chart.label_hits[0]
        chart.pick_target(rect.center())
        self.assertEqual(sky.selected_target, target)
        self.assertTrue(sky.add_plan.isEnabled())
        self.hardware.assert_not_called()

    def test_coordinate_input_locks_direction_in_one_click_and_duplicate_does_not_slew(self):
        d = self.dialog()
        d.system.setCurrentIndex(d.system.findData("altaz"))
        d.first.setText("45")
        d.second.setText("90")
        d.name.setText("东侧目标")
        d.generate.click()
        wait_until(lambda: d.use.isEnabled())
        self.assertEqual(len(d.targets), 1)
        fixed = tuple(d.targets[0])
        self.assertEqual(fixed[0], "东侧目标")
        self.assertFalse(d.has_input())
        self.when += 600
        d.count.setValue(2)
        d.generate.click()
        wait_until(lambda: d.use.isEnabled())
        self.assertEqual((d.steps[0]["ra"], d.steps[0]["dec"]), fixed[1:])
        d.system.setCurrentIndex(d.system.findData("hms"))
        d.first.setText("05:35:16.48")
        d.second.setText("-05:23:22.8")
        d.add.click()
        d.system.setCurrentIndex(d.system.findData("galactic"))
        d.first.setText("0")
        d.second.setText("0")
        d.add.click()
        d.system.setCurrentIndex(d.system.findData("name"))
        d.names.setPlainText("m42")
        d.add.click()
        self.assertIn("合并", d.status.text())
        self.assertEqual(len(d.targets), 3)
        d.system.setCurrentIndex(d.system.findData("hms"))
        d.first.setText("05:35:17")
        d.second.setText("-05:23:28")
        d.add.click()
        self.assertEqual(len(d.targets), 4, "Keep a distinct pointing 9 arcsec from M42")
        d.generate.click()
        wait_until(lambda: d.use.isEnabled())
        self.assertTrue(any(not entry.scheduled for entry in d.plan.entries))
        self.hardware.assert_not_called()

    def test_invalid_replacement_cannot_reuse_stale_preview_or_mutate_original(self):
        self.seq.steps = [{"kind": "wait", "seconds": 1.}]
        d = self.dialog()
        d.names.setPlainText("M31")
        d.generate.click()
        wait_until(lambda: d.use.isEnabled())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            d.accept()
        self.assertTrue(d.isVisible())
        d.names.setPlainText("M31,NoSuchTarget")
        d.generate.click()
        self.assertFalse(d.steps)
        self.assertFalse(d.use.isEnabled())
        self.assertIn("未找到", d.status.text())
        self.assertEqual(self.seq.steps, [{"kind": "wait", "seconds": 1.}])
        self.hardware.assert_not_called()

    def test_actual_dialog_adoption_save_reload_and_protected_actions(self):
        self.seq.add_target(resolve_targets("M31")[0])
        def supply():
            d = self.seq.findChild(PlanDialog)
            d.count.setValue(3)
            d.exposure.setValue(80.)
            d.altitude.setValue(30.75)
            d.park.setChecked(True)
            d.session.busy_changed.connect(lambda busy: None if busy else QTimer.singleShot(0, d.accept))
            d.generate.click()
            QTimer.singleShot(15000, d.reject)
        QTimer.singleShot(0, supply)
        self.seq.plan_targets()
        self.assertEqual(len(self.seq.steps), 2)
        self.assertEqual(self.seq.steps[0]["exposure"], 80.)
        self.seq.save()
        self.assertEqual(self.seq.load(), self.seq.steps)
        for index in (0, 1):
            self.seq.list.setCurrentRow(index)
            for name in ("duplicate", "delete", "up", "down"):
                self.assertFalse(self.seq.actions[name].isEnabled())
            self.seq.duplicate()
            self.seq.delete()
            self.seq.shift(1 - 2 * index)
            self.assertEqual(self.seq.load(), self.seq.steps)
        again = self.dialog()
        self.assertEqual(again.altitude.value(), 30.75)
        self.assertEqual(again.exposure.value(), 80.)
        self.assertEqual(again.count.value(), 3)
        again.reject()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            self.seq.run()
        self.hardware.assert_not_called()

    def test_refresh_during_close_is_cancelled_cleanly(self):
        self.seq.add_target(resolve_targets("M31")[0])
        d = self.dialog()
        d.request("sky")
        d.reject()
        wait_until(lambda: d.session.operation is None and not d.isVisible())
        self.assertFalse(d.steps)
        self.hardware.assert_not_called()

    def check_owner_close(self, dialog):
        self.window.show()
        dialog.show()
        started, release = Event(), Event()

        def task(cancel, *_):
            started.set()
            release.wait(5)
            return cancel.is_set()

        self.assertTrue(dialog.session.start(task))
        operation = dialog.session.operation
        try:
            wait_until(started.is_set)
            self.assertFalse(self.window.close())
            self.assertTrue(operation.cancel.is_set())
            self.assertFalse(self.window.close())
            self.assertTrue(self.window.isVisible())
            self.assertTrue(dialog.isVisible())
        finally:
            release.set()
            wait_until(lambda: dialog.session.operation is None)
        wait_until(lambda: not dialog.isVisible() and not self.window.isVisible())
        self.assertIsNone(self.window.closing_dialog)
        self.hardware.assert_not_called()

    def test_owner_close_waits_for_planner_worker(self):
        self.check_owner_close(self.dialog())

    def test_owner_close_waits_for_catalogue_worker(self):
        self.check_owner_close(CatalogueDialog(self.capture.options))

    def test_owner_close_cancels_catalogue_retry(self):
        self.window.show()
        dialog = CatalogueDialog(self.capture.options)
        dialog.show()
        dialog.retry.start(60000)
        self.assertFalse(self.window.close())
        wait_until(lambda: not self.window.isVisible())
        self.assertFalse(dialog.busy())
        self.assertFalse(dialog.isVisible())
        self.hardware.assert_not_called()

    def test_owner_close_does_not_bypass_nested_confirmation(self):
        self.window.show()
        dialog = self.dialog()
        confirmation = QDialog(dialog)
        confirmation.open()
        self.assertFalse(self.window.close())
        self.assertTrue(self.window.isVisible())
        self.assertTrue(confirmation.isVisible())
        confirmation.reject()
        self.window.close()
        wait_until(lambda: not self.window.isVisible())
        self.hardware.assert_not_called()

    def test_night_recommendations_preserve_pinned_choices_and_exclude_draft(self):
        d = self.dialog()
        d.add_targets(resolve_targets("M31"))
        choices = recommendation_pool(self.site, 30, self.when, Event(), exclude=d.targets)
        self.assertNotIn(d.targets[0], [item[0].target for item in choices])
        r = RecommendationDialog(d, choices)
        self.addCleanup(r.reject)
        r.show()
        QTest.qWait(10)
        self.assertGreater(r.table.rowCount(), 1)
        r.table.item(1, 0).setCheckState(Qt.CheckState.Checked)
        chosen = r.selected()
        r.group.setCurrentIndex(r.group.findData("星云"))
        r.size_limit.setCurrentIndex(r.size_limit.findData(120))
        self.assertEqual(r.selected(), chosen)
        self.assertTrue(r.use.isEnabled())
        self.assertEqual(r.choices[0][0].target, chosen[0])
        r.table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
        self.assertFalse(r.use.isEnabled())
        self.hardware.assert_not_called()
