import json
import os
from tempfile import TemporaryDirectory
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

from astroweave.connections import ConnectionModel
from astroweave.guide_camera import CAMERA_METHODS
from astroweave.guiding import GuidePanel
from astroweave.session import Session


class Phd2Stream:
    def __init__(self):
        self.sent = []
        self.incoming = b""

    def write(self, data):
        self.sent.append(json.loads(data))
        return len(data)

    def readAll(self):
        data, self.incoming = self.incoming, b""
        return data


class GuideCameraTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = QSettings(tmp.name + "/guide.ini", QSettings.Format.IniFormat)
        self.session = Session()
        self.model = ConnectionModel(self.settings, self.session)
        self.monitor = self.model.guide_monitor
        self.stream = Phd2Stream()
        self.monitor.socket = self.stream
        self.panel = GuidePanel(self.settings, self.model)
        self.monitor.connected()

    def receive(self, message):
        self.stream.incoming += json.dumps(message).encode() + b"\r\n"
        self.monitor.receive()

    def respond(self, method, value=None, error=None):
        identifier = next(key for key, (name, _) in self.monitor.pending.items() if name == method)
        self.receive({"id": identifier, "error": error} if error else {"id": identifier, "result": value})

    def equipment(self, connected=True, name="ZWO ASI Camera"):
        self.monitor.send("get_current_equipment")
        self.respond("get_current_equipment", {"camera": {"name": name, "connected": connected}})

    def step(self, frame, timestamp, **extra):
        self.receive({"Event": "GuideStep", "Frame": frame, "Time": timestamp,
                      "RADistanceRaw": 0.4, "DECDistanceRaw": 0.3, "SNR": 15, **extra})

    def test_camera_only_connection_displays_server_readbacks(self):
        self.respond("get_connected", False)
        self.assertTrue(set(CAMERA_METHODS).isdisjoint(p["method"] for p in self.stream.sent))
        self.equipment()
        self.assertTrue(set(CAMERA_METHODS).issubset(p["method"] for p in self.stream.sent))
        self.respond("get_camera_binning", 2)
        self.respond("get_camera_frame_size", [1536, 1024])
        self.respond("get_use_subframes", False)
        self.respond("get_limit_frame", {"roi": [16, 32, 512, 256]})
        self.respond("get_pixel_scale", 2.53)
        self.respond("get_exposure", 1500)
        value = self.panel.camera_info.text()
        for part in ("BIN2", "1536 × 1024", "2.53″/px", "子帧已关闭", "(16, 32)", "512 × 256", "1.5 s"):
            self.assertIn(part, value)

    def test_cadence_uses_consecutive_server_timestamps_and_resets(self):
        self.equipment()
        self.receive({"Event": "StartGuiding"})
        self.step(30, 90)
        self.step(30, 90.2, Pos=[0, 1])  # secondary AO event for the same frame
        self.step(31, 92.5)
        self.step(32, 95)
        self.step(33, 99)
        self.assertIn("2.50 s（0.40 Hz）", self.panel.camera_info.text())
        self.step(37, 180)
        self.assertNotIn("Hz", self.panel.camera_info.text())
        self.step(38, 181)
        self.assertIn("1.00 Hz", self.panel.camera_info.text())
        self.receive({"Event": "Paused"})
        self.assertNotIn("Hz", self.panel.camera_info.text())
        self.receive({"Event": "Resumed"})
        self.step(39, 241)
        self.step(40, 242, ErrorCode=1)
        self.step(41, 243)
        self.assertNotIn("Hz", self.panel.camera_info.text())

    def test_saturation_replaces_old_rms_and_clears_on_recovery_or_stop(self):
        self.equipment()
        self.receive({"Event": "StartGuiding"})
        self.step(1, 1)
        self.assertIn("RMS", self.panel.metrics.text())
        self.receive({"Event": "StarLost"})
        self.step(2, 2, ErrorCode=1)
        self.assertEqual(self.monitor.state, "Guiding")
        self.assertIn("饱和", self.panel.metrics.text())
        self.assertFalse(self.monitor.samples)
        self.step(3, 3)
        self.assertNotIn("饱和", self.panel.metrics.text())
        self.assertEqual(len(self.monitor.samples), 1)
        self.step(4, 4, ErrorCode=1)
        self.receive({"Event": "GuidingStopped"})
        self.assertNotIn("饱和", self.panel.metrics.text())

    def test_calibration_failure_ends_settling_and_keeps_reason(self):
        notices = []
        self.monitor.notice.connect(notices.append)
        self.receive({"Event": "SettleBegin"})
        self.receive({"Event": "CalibrationFailed", "Reason": "Dec Calibration Failed: star did not move enough"})
        self.assertFalse(self.monitor.settling)
        self.assertEqual(self.monitor.state, "LostLock")
        self.assertIn("Dec Calibration Failed", notices[-1])
        self.assertIn("校准步长", notices[-1])
        self.receive({"Event": "CalibrationFailed"})
        self.assertIn("校准日志", notices[-1])

    def test_failed_star_selection_and_settle_display_reason_and_suggestion(self):
        notices = []
        self.monitor.notice.connect(notices.append)
        for reason, hint in (("Failed to find a suitable guide star.", "星点筛选"),
                             ("timed-out waiting for guider to settle", "跟踪误差")):
            self.receive({"Event": "SettleDone", "Status": 1, "Error": reason})
            self.assertIn(reason, notices[-1])
            self.assertIn(hint, notices[-1])
            self.assertEqual(self.monitor.state, "LostLock")

    def test_unknown_rpc_skips_only_that_method_until_reconnect(self):
        self.equipment()
        self.respond("get_limit_frame", error={"code": -32601, "message": "method not found"})
        self.respond("get_camera_binning", error={"code": 1, "message": "camera not connected"})
        self.stream.sent.clear()
        self.equipment()
        methods = [p["method"] for p in self.stream.sent]
        self.assertNotIn("get_limit_frame", methods)
        self.assertIn("get_camera_binning", methods)
        self.respond("get_camera_binning", 2)
        self.monitor.disconnected()
        self.monitor.connected()
        self.stream.sent.clear()
        self.equipment()
        self.assertIn("get_limit_frame", [p["method"] for p in self.stream.sent])
        self.assertNotIn("BIN2", self.panel.camera_info.text())

    def test_ao_camera_centroid_is_counted_once_per_exposure(self):
        self.respond("get_current_equipment", {
            "camera": {"name": "Camera", "connected": True}, "AO": {"name": "Tip-Tilt", "connected": True}})
        self.receive({"Event": "AppState", "State": "Guiding"})
        for frame in range(1, 4):
            self.step(frame, frame * 2, Mount="Tip-Tilt", Pos=[0, 1], dx=.1, dy=-.2)
            self.step(frame, frame * 2, Mount="OnStep")
        self.assertEqual(list(self.monitor.samples), [(.1, -.2, 15)] * 3)
        self.assertIn("相机 X", self.panel.metrics.text())
        self.assertIn("0.50 Hz", self.panel.camera_info.text())

    def test_disconnect_and_replacement_discard_stale_readbacks(self):
        self.equipment()
        self.respond("get_camera_binning", 2)
        self.respond("get_pixel_scale", 2.5)
        old_subframe_id = next(k for k, (m, _) in self.monitor.pending.items() if m == "get_use_subframes")
        self.equipment(False)
        self.equipment(True, "Simulator")
        self.receive({"id": old_subframe_id, "result": True})
        self.assertIsNone(self.monitor.camera.subframes)
        self.assertIsNone(self.monitor.pixel_scale)
        self.respond("get_camera_binning", 1)
        self.assertIn("BIN1", self.panel.camera_info.text())
        self.monitor.disconnected()
        self.assertEqual(self.panel.camera_info.text(), "")
        self.assertFalse(self.monitor.pending)
        self.assertIsNone(self.monitor.camera.binning)

    def test_scale_and_frame_validation(self):
        self.equipment()
        self.respond("get_pixel_scale", 2.6)
        self.respond("get_camera_frame_size", [1280, 960])
        self.receive({"Event": "AppState", "State": "Guiding"})
        self.step(5, 10)
        self.step(6, 12.4)
        self.assertTrue(self.monitor.samples)
        self.equipment()
        self.respond("get_pixel_scale", None)
        self.respond("get_camera_frame_size", [0, 960])
        self.respond("get_camera_binning", True)
        self.respond("get_limit_frame", {"roi": [0, 0, -5, 0]})
        self.assertIsNone(self.monitor.pixel_scale)
        self.assertIsNone(self.monitor.camera.binning)
        self.assertIsNone(self.monitor.camera.frame_size)
        self.assertIsNone(self.monitor.camera.limit_frame)
        self.assertFalse(self.monitor.samples)
        self.assertNotIn("Hz", self.panel.camera_info.text())

    def test_unexpected_event_types_do_not_poison_the_ui(self):
        self.receive({"Event": "AppState", "State": "Guiding"})
        self.receive({"Event": "AppState", "State": {}})
        self.assertEqual(self.monitor.state, "Guiding")
        self.respond("get_connected", "false")
        self.assertFalse(self.monitor.devices_connected)
        self.respond("get_exposure", float("nan"))
        self.assertIsNone(self.monitor.exposure)
        self.receive({"Event": "GuideStep", "RADistanceRaw": 1e200, "DECDistanceRaw": 1, "SNR": 10})
        self.receive({"Event": "StarLost"})
        self.assertEqual(self.monitor.state, "LostLock")
