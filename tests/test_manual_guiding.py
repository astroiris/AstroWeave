import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest
from unittest.mock import ANY, Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import QApplication

from astroweave.indi import Cancelled, EquipmentError, check_cancel
from astroweave.manual_guiding import ManualGuideTuner


class ManualGuideTunerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.rig = {"guide_host": "localhost", "guide_port": 4400}
        self.tuner = ManualGuideTuner()
        self.finished = QSignalSpy(self.tuner.session.finished)
        status = patch("astroweave.manual_guiding.request", return_value="Guiding")
        factory = patch("astroweave.manual_guiding.GuideFeedback")
        self.request = status.start()
        self.factory = factory.start()
        self.addCleanup(status.stop)
        self.addCleanup(factory.stop)
        self.monitor = self.factory.return_value
        self.monitor.error = ""
        self.monitor.ended = Event()
        self.monitor.thread.is_alive.return_value = True
        self.entered = Event()
        self.restoring = Event()
        self.allow_restore = Event()
        self.allow_restore.set()
        self.restore_error = None

        def enter():
            self.entered.set()
            return self.monitor

        def restore(*_):
            self.restoring.set()
            if not self.allow_restore.wait(3):
                raise TimeoutError("test timed out waiting for restoration")
            if self.restore_error:
                raise self.restore_error
            return False

        self.monitor.__enter__.side_effect = enter
        self.monitor.__exit__.side_effect = restore

    def tearDown(self):
        self.allow_restore.set()
        if self.tuner.session.operation is not None:
            self.tuner.release()
            self.wait_finished()

    def wait_finished(self):
        self.assertTrue(self.tuner.session.operation.wait(4000))
        self.app.processEvents()
        self.assertIsNone(self.tuner.session.operation)

    def start_monitor(self):
        self.assertTrue(self.tuner.start(self.rig))
        self.assertTrue(self.entered.wait(2))

    def test_attaches_once_to_existing_guiding_and_reports_its_end(self):
        task = Mock()
        self.assertIsNone(self.tuner.release())
        self.assertIs(self.tuner.handoff(task), task)
        self.start_monitor()
        self.assertFalse(self.tuner.start(self.rig))
        self.monitor.ended.set()
        self.wait_finished()
        self.assertIn("调参已结束", self.finished[0][0])
        self.request.assert_called_once_with("localhost", 4400, "get_app_state", {}, ANY, 4)
        self.monitor.__exit__.assert_called_once()

    def test_non_guiding_state_does_not_start_feedback_or_hardware(self):
        self.request.return_value = "Looping"
        self.assertTrue(self.tuner.start(self.rig))
        self.assertTrue(self.tuner.session.operation.wait(2000))
        barrier = self.tuner.release()
        self.wait_finished()
        self.assertIsNone(barrier.result(timeout=1))
        self.factory.assert_not_called()
        self.assertIn("开始导星", self.finished[0][0])
        self.assertEqual([call.args[2] for call in self.request.call_args_list], ["get_app_state"])

    def test_release_while_checking_state_unblocks_without_starting_feedback(self):
        checking_state = Event()

        def get_state(_host, _port, _method, _params, cancel, _timeout):
            checking_state.set()
            if not cancel.wait(2):
                raise TimeoutError("test timed out waiting for cancellation")
            check_cancel(cancel)

        self.request.side_effect = get_state
        self.assertTrue(self.tuner.start(self.rig))
        self.assertTrue(checking_state.wait(2))
        barrier = self.tuner.release()
        self.assertIsNone(barrier.result(timeout=2))
        self.wait_finished()
        self.factory.assert_not_called()
        self.assertIn("停止", self.finished[0][0])

    def test_handoff_waits_for_restoration_without_blocking_the_ui(self):
        self.allow_restore.clear()
        self.start_monitor()
        task = Mock(return_value="下一项操作")
        handed = self.tuner.handoff(task)
        self.assertTrue(self.restoring.wait(2))
        waiting, cancel, image = Event(), Event(), Mock()
        progress = Mock(side_effect=lambda _message: waiting.set())
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(handed, cancel, progress, image)
            try:
                self.assertTrue(waiting.wait(2))
                task.assert_not_called()
                self.assertFalse(result.done())
            finally:
                self.allow_restore.set()
            self.assertEqual(result.result(timeout=2), "下一项操作")
        task.assert_called_once_with(cancel, progress, image)
        self.wait_finished()

    def test_failed_restoration_blocks_new_work_but_allows_stop_and_disconnect(self):
        self.allow_restore.clear()
        self.restore_error = EquipmentError("恢复 PHD2 参数失败")
        self.start_monitor()
        task, stop = Mock(), Mock(return_value="stopped")
        guarded = self.tuner.handoff(task)
        emergency = self.tuner.handoff(stop, allow_restore_failure=True)
        barrier = self.tuner.release()
        self.allow_restore.set()
        self.wait_finished()
        with self.assertRaisesRegex(EquipmentError, "恢复 PHD2"):
            barrier.result(timeout=1)
        cancel, progress, image = Event(), Mock(), Mock()
        with self.assertRaisesRegex(EquipmentError, "恢复 PHD2"):
            guarded(cancel, progress, image)
        task.assert_not_called()
        self.assertEqual(emergency(cancel, progress, image), "stopped")
        progress.assert_any_call("恢复 PHD2 参数失败")
        self.assertIn("恢复 PHD2", self.finished[0][0])
        cancel.set()
        with self.assertRaises(Cancelled):
            emergency(cancel, progress, image)
        stop.assert_called_once_with(cancel, progress, image)

    def test_feedback_error_is_reported_after_successful_restoration(self):
        self.start_monitor()
        self.monitor.error = "PHD2 反馈连接中断"
        self.monitor.thread.is_alive.return_value = False
        self.assertTrue(self.restoring.wait(2))
        barrier = self.tuner.release()
        self.wait_finished()
        self.assertIsNone(barrier.result(timeout=1))
        self.assertEqual(self.finished[0][0], self.monitor.error)
