"""Connection and hot-plug regressions against loopback INDI camera drivers."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from xml.etree.ElementTree import XMLPullParser

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from astroweave.cli import main
from astroweave.connections import ConnectionModel, ConnectionRow
from astroweave.hardware import HardwareProperties
from astroweave.indi import EquipmentError, IndiClient, PIXEL_FIELDS
from astroweave.presets import DEVICES
from astroweave.session import Session
from virtual_observatory import endpoint, vector


class CameraDriver:
    """CONNECTION and CCD_EXPOSURE can arrive at different times on real cameras."""
    def __init__(self):
        self.names = ["ZWO CCD ASI678MC"]
        self.online = set()
        self.commands = []
        self.delay = 0
        self.fault = None
        self.pixel_size = None
        self.updates = []

    def exposure(self, name):
        fields = vector(name, "CCD_EXPOSURE", "Number", {"CCD_EXPOSURE_VALUE": 0},
                        define=True, bounds=(.0001, 3600))
        if self.pixel_size is not None:
            fields += vector(name, "CCD_FORCE_BLOB", "Switch", {"On": "Off", "Off": "On"},
                             state="Idle", define=True)
            fields += vector(name, "CCD_INFO", "Number", {**dict.fromkeys(PIXEL_FIELDS, self.pixel_size),
                             "CCD_MAX_X": 0, "CCD_MAX_Y": 0, "CCD_BITSPERPIXEL": 0},
                             state="Idle", define=True, bounds=(1, 40))
        return fields

    def __call__(self, channel):
        send = channel.wfile.write
        parser = XMLPullParser(("end",))
        parser.feed(b"<indi>")
        while data := channel.rfile.read1(4096):
            parser.feed(data)
            for _, message in parser.read_events():
                if message.tag == "getProperties":
                    if self.delay:
                        sleep(self.delay)
                    for name in self.names:
                        send(vector(name, "DRIVER_INFO", "Text", {"DRIVER_INTERFACE": 2}, define=True))
                        on = name in self.online
                        busy = self.fault == "connecting"
                        send(vector(name, "CONNECTION", "Switch",
                                    {"CONNECT": "On" if on or busy else "Off",
                                     "DISCONNECT": "Off" if on or busy else "On"},
                                    state="Busy" if busy else "Ok", define=True))
                        if busy:
                            sleep(1.7)
                            self.online.add(name)
                            send(vector(name, "CONNECTION", "Switch", {"CONNECT": "On", "DISCONNECT": "Off"}))
                        if on or busy:
                            send(self.exposure(name))
                if message.tag in ("newNumberVector", "newSwitchVector") and message.get("name") in (
                        "CCD_INFO", "CCD_FORCE_BLOB"):
                    key = message.get("name")
                    values = {item.get("name"): item.text for item in message}
                    self.updates.append((key, values))
                    if key == "CCD_INFO":
                        self.pixel_size = float(values["CCD_PIXEL_SIZE_X"])
                    send(vector(message.get("device"), key, "Number" if key == "CCD_INFO" else "Switch", values))
                if message.tag != "newSwitchVector" or message.get("name") != "CONNECTION":
                    continue
                name = message.get("device")
                self.commands.append(name)
                if self.fault == "usb":
                    send(f'<message device="{name}" message="[ERROR] LIBUSB_ERROR_ACCESS"/>'.encode())
                    send(vector(name, "CONNECTION", "Switch", {"CONNECT": "Off", "DISCONNECT": "On"},
                                state="Alert"))
                    continue
                values = {item.get("name"): item.text for item in message}
                send(vector(name, "CONNECTION", "Switch", values))
                if values.get("CONNECT") == "On":
                    if self.fault == "unplug":
                        sleep(.05)
                        send(f'<delProperty device="{name}"/>'.encode())
                        continue
                    self.online.add(name)
                    if self.fault == "slow":
                        sleep(.85)
                    send(self.exposure(name))
                else:
                    self.online.discard(name)
                    send(f'<delProperty device="{name}" name="CCD_EXPOSURE"/>'.encode())


class CameraConnectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.path = Path(stack.enter_context(TemporaryDirectory())) / "camera.ini"
        self.driver = CameraDriver()
        self.host, self.port = stack.enter_context(endpoint(self.driver))
        self.settings = QSettings(str(self.path), QSettings.Format.IniFormat)
        self.settings.setValue("connection/host", self.host)
        self.settings.setValue("connection/port", self.port)
        self.settings.sync()

    def cli(self, *command):
        result = StringIO()
        with redirect_stdout(result), redirect_stderr(result):
            code = main(["--config", str(self.path), *command])
        self.settings.sync()
        return code, result.getvalue()

    def row(self):
        self.session = Session()
        self.model = ConnectionModel(self.settings, self.session)
        self.status = []
        self.model.status.connect(self.status.append)
        camera = next(device for device in DEVICES if device.key == "camera")
        row = ConnectionRow(camera, self.model)
        self.addCleanup(row.close)
        self.addCleanup(self.wait_for_operation)
        return row

    def wait_for_operation(self):
        until = monotonic() + 12
        while self.session.operation is not None and monotonic() < until:
            QTest.qWait(15)
        if self.session.operation is not None:
            self.session.stop()
            self.session.operation.wait(3000)
            self.fail("connection workflow did not finish")
        QApplication.processEvents()

    def test_cold_start_auto_detect_connect_disconnect_and_reconnect(self):
        self.driver.delay = 1.7
        row = self.row()
        row.action.click()
        self.wait_for_operation()
        self.assertEqual(self.settings.value("connection/camera"), self.driver.names[0], self.status)
        self.assertEqual(row.action.text(), "断开")
        self.driver.delay = 0
        row.action.click()
        self.wait_for_operation()
        self.assertFalse(self.driver.online)
        row.action.click()
        self.wait_for_operation()
        self.assertEqual(self.driver.online, set(self.driver.names))
        self.assertEqual(len(self.driver.commands), 3)

    def test_camera_page_shows_driver_error_and_retry_without_leaving_page(self):
        self.driver.fault = "usb"
        row = self.row()
        row.action.click()
        self.wait_for_operation()
        self.assertIn("LIBUSB_ERROR_ACCESS", self.status[-1])
        self.assertIn("权限", row.feedback.text())
        self.assertFalse(row.feedback.isHidden())
        self.assertNotEqual(row.state.text(), "已连接")
        self.driver.fault = None
        row.action.click()
        self.wait_for_operation()
        self.assertEqual(row.state.text(), "已连接")
        self.assertNotIn("LIBUSB_ERROR_ACCESS", row.feedback.text())

    def test_early_connect_ack_must_wait_for_camera_properties(self):
        self.driver.fault = "slow"
        row = self.row()
        row.action.click()
        self.wait_for_operation()
        self.assertEqual(self.model.camera_limits[self.driver.names[0]][0], (.0001, 3600))

    def test_unplug_after_ack_does_not_persist_false_success(self):
        self.driver.fault = "unplug"
        code, text = self.cli("connect", "camera")
        self.assertNotEqual(code, 0, text)
        self.assertNotIn("已连接", text)
        self.assertFalse(self.settings.value("connection/camera", ""))

    def test_already_connecting_is_not_sent_another_request(self):
        self.driver.fault = "connecting"
        code, text = self.cli("connect", "camera")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.driver.commands, [])

    def test_uniform_camera_matching_keeps_driver_name_and_rejects_ambiguity(self):
        self.driver.names = ["ZWO CCD ASI678MC #1", "ZWO CCD ASI678MC #2"]
        code, text = self.cli("connect", "camera", "ASI 678 MC")
        self.assertNotEqual(code, 0)
        self.assertIn("多个", text)
        self.assertEqual(self.driver.commands, [])
        code, text = self.cli("connect", "camera", "ZWO ASI678MC #2")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.driver.commands, [self.driver.names[1]])
        self.assertEqual(self.settings.value("connection/camera"), self.driver.names[1])

    def test_stale_saved_camera_suggests_others_without_switching(self):
        self.settings.setValue("connection/camera", "Old camera")
        self.settings.sync()
        code, text = self.cli("connect", "camera")
        self.assertNotEqual(code, 0)
        self.assertIn("Old camera", text)
        self.assertIn(self.driver.names[0], text)
        self.assertEqual(self.driver.commands, [])
        self.assertEqual(self.settings.value("connection/camera"), "Old camera")

    def test_ambiguous_connect_does_not_change_an_online_camera(self):
        self.driver.names.append("ToupCam Example")
        self.driver.online.add(self.driver.names[0])
        row = self.row()
        row.action.click()
        self.wait_for_operation()
        self.assertEqual(self.driver.commands, [])
        self.assertIn("选择", self.status[-1])
        self.assertEqual(row.combo.count(), 3)

    def test_gphoto_missing_pitch_blocks_capture_and_cli_accepts_actual_size(self):
        name = "Nikon DSLR Z6_2"
        self.driver.names = [name]
        self.driver.online.add(name)
        self.driver.pixel_size = 0
        with IndiClient(self.host, self.port, Event()) as client:
            client.discover_equipment(.2)
            with self.assertRaisesRegex(EquipmentError, "像元尺寸"):
                client.check_capture(name, 1, {})
        self.assertFalse(self.driver.updates)
        self.assertNotEqual(self.cli("connect", "camera", "Z62", "--pixel-size", "nan")[0], 0)
        self.assertNotEqual(self.cli("connect", "camera", "Z62", "--pixel-size", "50")[0], 0)
        self.assertFalse(self.driver.updates)
        code, log = self.cli("connect", "camera", "Z62", "--pixel-size", "5.94")
        self.assertEqual(code, 0, log)
        self.assertEqual(self.driver.updates, [("CCD_INFO", dict.fromkeys(PIXEL_FIELDS, "5.94"))])

    def test_gphoto_reasserts_idle_values_once_and_keeps_explicit_bulb(self):
        name = "GPhoto CCD"
        self.driver.names = [name]
        self.driver.online.add(name)
        self.driver.pixel_size = 4.2
        with IndiClient(self.host, self.port, Event()) as client:
            client.discover_equipment(.2)
            client.check_capture(name, 1, {})
            self.assertFalse(self.driver.updates)
            client.prepare_gphoto(name)
            client.prepare_gphoto(name)
            client.feed(vector(name, "CCD_FORCE_BLOB", "Switch", {"On": "On", "Off": "Off"}, state="Idle"))
            client.prepare_gphoto(name)
        self.assertEqual(self.driver.updates, [("CCD_INFO", dict.fromkeys(PIXEL_FIELDS, "4.2")),
                                             ("CCD_FORCE_BLOB", {"On": "Off", "Off": "On"})])

    def test_gphoto_desktop_never_sends_placeholder_dimensions(self):
        self.driver.names = ["GPhoto CCD"]
        self.driver.pixel_size = 0
        row = self.row()
        row.action.click()
        self.wait_for_operation()
        form = HardwareProperties(next(d for d in DEVICES if d.key == "camera"), self.model)
        self.addCleanup(form.close)
        form.refresh.click()
        self.wait_for_operation()
        self.assertEqual(form.properties.currentData(), "CCD_INFO")
        self.assertEqual(form.controls["CCD_PIXEL_SIZE_X"].value(), 0)
        form.apply.click()
        self.assertFalse(self.driver.updates)
        form.controls["CCD_PIXEL_SIZE_X"].setValue(3.85)
        form.square_pixels.setChecked(False)
        form.controls["CCD_PIXEL_SIZE_Y"].setValue(3.9)
        form.apply.click()
        self.wait_for_operation()
        self.assertEqual(self.driver.updates, [("CCD_INFO", dict(CCD_PIXEL_SIZE="3.85",
                          CCD_PIXEL_SIZE_X="3.85", CCD_PIXEL_SIZE_Y="3.9"))])
