"""Virtual Windows portable devices. Never open a physical USB device."""
from contextlib import contextmanager, ExitStack, nullcontext, redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
from socket import socket
from struct import pack, unpack
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from astropy.io import fits

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QBuffer, QIODevice, QSettings
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from astroweave import usb_camera, wpd
from astroweave.cli import main
from astroweave.connections import ConnectionModel, ConnectionRow
from astroweave.indi import EquipmentError
from astroweave.presets import DEVICES
from astroweave.session import Session
from virtual_observatory import Observatory


def usb_id(serial="1111", vid="04b0", pid="044C"):
    return rf"\\?\USB#VID_{vid}&PID_{pid}#{serial}#{{virtual-camera}}"


def camera(serial="1111"):
    return wpd.camera_name(usb_id(serial), "Digital Camera", "Camera", "NIKON")


def array(fmt, *values):
    return pack("<I" + fmt * len(values), len(values), *values)


def jpeg():
    image = QImage(65, 48, QImage.Format.Format_RGB888)
    image.fill(QColor(175, 90, 29))
    output = QBuffer()
    output.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(output, "JPEG", 97):
        raise RuntimeError("JPEG encoder unavailable")
    return bytes(output.data())


class PortableDevice:
    def __init__(self):
        self.found = {camera(): usb_id()}
        self.operations = {0x9207, 0x1007, 0x1008, 0x1009, 0x1004, 0x1014, 0x1015, 0x1016}
        self.shutter = 10000
        self.fault = ""
        self.opened, self.closed, self.shots = 0, 0, 0
        self.commands = []
        self.image = jpeg()

    def devices(self):
        return self.found

    @contextmanager
    def open(self, identifier):
        if identifier not in self.found.values():
            raise AssertionError("wrong USB device opened")
        self.opened += 1
        try:
            yield self
        finally:
            self.closed += 1

    def command(self, opcode, *params, payload=b"", limit=0):
        self.commands.append((opcode, params, payload))
        if opcode == 0x1001:
            if self.fault == "busy":
                raise wpd.ResponseError(opcode, 0x2019)
            if self.fault == "garbled":
                return b"\0"*10
            return (pack("<HIHBH", 100, 10, 100, 0, 0) + array("H", *self.operations)
                    + array("H") + array("H", 0x500D))
        if opcode == 0x1014:
            return pack("<HHBIIBH3I", params[0], 6, 1, 10000, self.shutter, 2, 3, 10, 10000, 30000)
        if opcode == 0x1016:
            self.shutter = unpack("<I", payload)[0]
            return b""
        if opcode == 0x1015:
            return pack("<I", 42 if self.fault == "wrong" else self.shutter)
        if opcode == 0x1004:
            if self.fault == "partial-storage":
                return pack("<II", 2, 0x10001)
            return array("I", 0x10000 if self.fault == "card" else 0x10001)
        if opcode == 0x1007:
            if self.fault == "unplug" and self.shots:
                raise wpd.CameraError("相机已断开")
            if self.fault == "handles":
                return pack("<I", 10000000)
            if self.fault == "repeated":
                return array("I", 9, 9)
            if self.fault == "duplicate" and self.shots:
                return array("I", 9, 10, 11)
            return array("I", *range(9, 10 + self.shots))
        if opcode in (0x9207, 0x100E):
            self.shots += 1
            if self.fault == "full":
                raise wpd.ResponseError(opcode, 0x200C)
            return b""
        if opcode == 0x1008:
            name = f"DSC_{params[0]:04d}.JPG\0"
            size = len(self.image) + int(self.fault == "short")
            return bytes(8) + pack("<I", size) + bytes(40) + bytes([len(name)]) + name.encode("utf-16-le")
        if opcode == 0x1009:
            return self.image
        raise AssertionError(f"unexpected camera operation {opcode:x}")

    def request(self, action, cancel, *, name="", exposure=0., timeout=0.):
        try:
            result, data = wpd.work(dict(action=action, name=name, exposure=exposure, timeout=timeout), self)
        except wpd.CameraError as error:
            raise EquipmentError(str(error)) from error
        if action == "capture":
            return data
        return result


class UsbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        stack = self.stack = ExitStack()
        self.addCleanup(stack.close)
        self.dir = Path(stack.enter_context(TemporaryDirectory()))
        self.path = self.dir / "usb.ini"
        self.body = PortableDevice()
        self.settings = QSettings(str(self.path), QSettings.Format.IniFormat)
        blocked = stack.enter_context(socket())
        blocked.bind(("127.0.0.1", 0))
        self.settings.setValue("connection/host", "127.0.0.1")
        self.settings.setValue("connection/port", blocked.getsockname()[1])
        self.settings.sync()
        stack.enter_context(patch.object(usb_camera, "available", return_value=True))
        stack.enter_context(patch.object(usb_camera, "request", self.body.request))

    def cli(self, *args, success=True):
        result = StringIO()
        with redirect_stderr(result), redirect_stdout(result):
            rc = main(["--config", str(self.path), *args])
        self.settings.sync()
        self.assertEqual(rc == 0, success, result.getvalue())
        return result.getvalue()

    def test_scan_only_uses_usb_enumeration_no_open_or_saved_preset(self):
        self.assertIn("Nikon Z 6II [USB ", self.cli("scan"))
        self.assertEqual(self.body.opened, 0)
        self.assertFalse(self.settings.value("connection/camera", ""))
        self.assertFalse(self.settings.value(usb_camera.USB_SETTING, ""))
        self.assertNotIn("1111#", camera())
        self.assertIsNone(wpd.camera_name(usb_id(vid="04A9"), "Nikon", "", "Nikon"))
        self.assertIsNone(wpd.camera_name("Bluetooth/NIKON", "NIKON", "", "NIKON"))
        self.assertTrue(usb_camera.is_usb(wpd.camera_name(usb_id(pid="ffff"), "NIKON D850", "", "")))

    def test_cli_connect_preview_save_reopen_and_disconnect_without_indi(self):
        for alias in ("Nikon Z62", "Z 6II", "Nikon Z 6_2", "Z6II"):
            self.assertIn("已连接", self.cli("connect", "camera", *alias.split()))
            self.assertEqual(self.settings.value(usb_camera.USB_SETTING), camera())
        self.assertIn("已连接", self.cli("status", "--live"))
        times = json.loads(self.cli("properties", "camera"))["exposure_seconds"]
        self.assertEqual(times, [.001, 1, 3])
        self.assertEqual(self.body.shots, 0)
        result = self.cli("capture", "--exposure", ".001", "--output", str(self.dir))
        self.assertIn("JPEG", result)
        self.assertEqual(self.body.shots, 1)
        self.assertIn((0x9207, (0xffffffff, 0), b""), self.body.commands)
        files = list(self.dir.rglob("*.fits"))
        self.assertEqual(len(files), 1)
        with fits.open(files[0]) as saved:
            hdu = saved[0]
            self.assertEqual(hdu.verify_checksum(), 1)
            self.assertEqual(hdu.header["INSTRUME"], "Nikon Z 6II")
            self.assertEqual(hdu.header["EXPTIME"], .001)
            self.assertEqual(hdu.data.shape, (3, 48, 65))
            np.testing.assert_allclose(hdu.data[:, 11, 32], [175, 90, 29], atol=3)
        self.cli("disconnect", "camera")
        self.assertFalse(self.settings.value(usb_camera.USB_SETTING, ""))
        self.assertIn("请先连接", self.cli("capture", "--exposure", ".001", "--no-save", success=False))
        self.assertEqual(self.body.shots, 1)
        self.assertEqual(self.body.opened, self.body.closed)

    def test_same_model_must_select_its_usb_identifier(self):
        self.body.found[camera("second")] = usb_id("second")
        self.assertIn("多个", self.cli("connect", "camera", "Z62", success=False))
        for partial in ("Z6", "Z6III", "Nikon"):
            self.cli("connect", "camera", partial, success=False)
        self.assertEqual(self.body.opened, 0)
        self.cli("connect", "camera", camera("second"))
        self.body.found.pop(camera("second"))
        self.assertIn("移除", self.cli("capture", "--exposure", ".001", "--no-save", success=False))
        self.assertEqual(self.body.shots, 0)

    def test_windows_failures_report_the_command_and_system_error(self):
        with self.assertRaisesRegex(wpd.CameraError, "0x1001.*0x80070005.*访问被拒绝"):
            wpd.check_hr(-2147024891, "传输 PTP 指令 0x1001 失败")

    def test_no_storage_list_or_shutter_readback_limits_the_available_actions(self):
        self.body.operations.remove(0x1004)
        self.assertIn("文件读取", self.cli("doctor", "--camera", success=False))
        self.body.operations.add(0x1004)
        self.body.operations.remove(0x1015)
        self.cli("connect", "camera", "Z62")
        times = json.loads(self.cli("properties", "camera"))["exposure_seconds"]
        self.assertEqual(times, [1.0])
        self.cli("capture", "--exposure", ".001", "--no-save", success=False)
        self.assertFalse(any(payload for _, _, payload in self.body.commands))
        self.assertEqual(self.body.shots, 0)

    def test_exposure_must_match_hardware_before_shutter(self):
        self.cli("connect", "camera")
        for extra, expected in ((["--exposure", "1.5"], "档位"), (["--gain", "100"], "ISO"),
                                (["--bin", "2"], "1×1"), (["--frame", "DARK"], "亮场")):
            self.assertIn(expected, self.cli("capture", "--no-save", *extra, success=False))
        self.assertEqual(self.body.shots, 0)

    def test_failed_probes_cannot_save_a_connection(self):
        for fault, expected in (("busy", "相机忙"), ("garbled", "不完整")):
            self.body.fault = fault
            self.assertIn(expected, self.cli("connect", "camera", "Z62", success=False))
        self.body.fault = ""
        self.body.operations.remove(0x9207)
        self.assertIn("拍摄", self.cli("connect", "camera", success=False))
        self.assertFalse(self.settings.value(usb_camera.USB_SETTING, ""))
        self.assertEqual(self.body.opened, self.body.closed)

    def test_missing_card_bad_handles_and_unconfirmed_shutter_do_not_trigger(self):
        for fault, expected in (("card", "存储卡"), ("partial-storage", "存储卡列表"),
                                ("handles", "文件列表"), ("repeated", "重复"), ("wrong", "未确认")):
            body = PortableDevice()
            body.fault = fault
            with self.assertRaisesRegex(EquipmentError, expected):
                body.request("capture", Event(), name=camera(), exposure=.001, timeout=.1)
            self.assertEqual(body.shots, 0)
            self.assertEqual(body.opened, body.closed)

    def test_uncertain_exposure_stops_without_retrigger_or_fits(self):
        self.cli("connect", "camera")
        for fault, expected in (("unplug", "断开"), ("full", "空间不足"),
                                ("short", "不完整"), ("duplicate", "唯一识别"), ("jpeg", "解码")):
            with self.subTest(fault=fault):
                self.body.shots = 0
                self.body.fault = fault
                if fault == "jpeg":
                    self.body.image = b"invalid jpeg"
                self.assertIn(expected, self.cli("capture", "--exposure", ".001", "--count", "3",
                                                  "--output", str(self.dir), success=False))
                self.assertEqual(self.body.shots, 1)
                self.assertEqual(self.body.opened, self.body.closed)
                self.assertFalse(list(self.dir.rglob("*.fits")))

    def test_conversion_error_keeps_shutter_status_after_releasing_camera(self):
        self.body.image = b"corrupt JPEG"
        with self.assertRaisesRegex(wpd.CameraError, "解码") as caught:
            wpd.work(dict(action="capture", name=camera(), exposure=.001, timeout=.2), self.body)
        self.assertTrue(caught.exception.shutter_attempted)
        self.assertTrue(caught.exception.photo_received)
        self.assertEqual(self.body.shots, 1)
        self.assertEqual(self.body.opened, self.body.closed)

    def test_truncated_jpeg_is_rejected_even_when_object_size_matches(self):
        data = jpeg()
        meta = dict(filename="capture.JPG", started="2026-01-01T00:00:00.000")
        for loss in (2, len(data) // 2):
            with self.assertRaisesRegex(wpd.CameraError, "结束标记"):
                wpd.image_fits(data[:-loss], meta, camera(), 1.)
        frame = wpd.image_fits(data + bytes(4), meta, camera(), 1.)
        with fits.open(BytesIO(frame)) as hdus:
            self.assertEqual(hdus[0].data.shape, (3, 48, 65))

    def test_nef_preserves_visible_pixels_and_computes_bayer_after_fits_row_flip(self):
        source = np.arange(48, dtype=np.uint16).reshape(6, 8) + 4000
        raw = SimpleNamespace(raw_image_visible=source, color_desc=b"RGBG", white_level=16383,
                              sizes=SimpleNamespace(top_margin=2, left_margin=1),
                              raw_color=lambda y, x: ((0, 1), (3, 2))[y % 2][x % 2])
        simulator = SimpleNamespace(LibRawError=RuntimeError, imread=lambda _: nullcontext(raw))
        meta = dict(filename="capture.NEF", started="2026-01-01T00:00:00.000")
        with patch.dict("sys.modules", rawpy=simulator):
            frame = wpd.image_fits(b"fixture", meta, camera(), 1.)
        with fits.open(BytesIO(frame), memmap=False) as hdus:
            hdu = hdus[0]
            self.assertEqual((hdu.verify_checksum(), hdu.verify_datasum()), (1, 1))
            self.assertEqual(hdu.header["BAYERPAT"], "BGGR")
            self.assertEqual(hdu.header["WHITELEV"], 16383)
            np.testing.assert_array_equal(hdu.data[::-1], source)

    def test_standard_capture_no_bulb_or_zero_denominator(self):
        self.body.operations.remove(0x9207)
        self.body.operations.add(0x100E)
        frame = self.body.request("capture", Event(), name=camera(), exposure=.001, timeout=.1)
        with fits.open(BytesIO(frame)) as hdus:
            self.assertEqual(hdus[0].verify_datasum(), 1)
        self.assertIn((0x100E, (0, 0), b""), self.body.commands)
        self.assertEqual(wpd.shutter_seconds(0xD100, 1 << 16 | 125), .008)
        for value in (0, 0xffffffff, 0xfffffffe, 1 << 16):
            self.assertIsNone(wpd.shutter_seconds(0xD100, value))

    def test_desktop_scan_busy_retry_disconnect_and_unplug(self):
        session = Session()
        model = ConnectionModel(self.settings, session)
        row = ConnectionRow(next(d for d in DEVICES if d.key == "camera"), model)
        self.addCleanup(row.close)

        def click(button):
            button.click()
            end = monotonic() + 10
            while session.operation is not None and monotonic() < end:
                QTest.qWait(10)
            if session.operation is not None:
                session.stop()
                session.operation.wait(3000)
                self.fail("Windows USB action timed out")

        click(row.rescan)
        self.assertEqual(row.combo.currentData(), camera())
        self.assertEqual(row.state.text(), "未连接")
        click(row.usb_check)
        self.assertIn("读到 3 个快门档位", row.feedback.text())
        self.assertFalse(self.settings.value(usb_camera.USB_SETTING, ""))
        self.assertEqual(row.state.text(), "未连接")
        self.body.fault = "busy"
        click(row.action)
        self.assertIn("相机忙", row.feedback.text())
        self.assertEqual(row.state.text(), "未连接")
        self.body.fault = ""
        click(row.action)
        self.assertEqual(row.state.text(), "已连接", row.feedback.text())
        self.assertEqual(model.camera_limits[camera()][0], (.001, 3))
        click(row.action)
        self.assertEqual(row.state.text(), "未连接")
        click(row.action)
        self.body.found.clear()
        click(row.rescan)
        self.assertEqual(row.state.text(), "未连接")
        self.assertIn("USB", row.feedback.text())
        self.assertNotIn(camera(), model.camera_limits)

        # A different body of the same model must not inherit the connection.
        opened = self.body.opened
        self.body.found[camera("second")] = usb_id("second")
        click(row.rescan)
        self.assertEqual(self.body.opened, opened)
        self.assertEqual(row.state.text(), "未连接")
        self.assertEqual(row.combo.currentData(), camera())

        self.body.found[camera()] = usb_id()
        click(row.rescan)
        self.assertEqual(row.state.text(), "已连接")
        self.assertEqual(row.combo.currentData(), camera())
        self.assertEqual(set(model.camera_limits), {camera()})
        click(row.action)
        click(row.rescan)
        self.assertFalse(self.settings.value(usb_camera.USB_SETTING, ""))
        self.assertEqual(row.state.text(), "未连接")
        self.assertEqual(self.body.shots, 0)

    def test_usb_camera_with_indi_filter_wheel_and_separate_network_camera(self):
        with Observatory().open() as rig:
            rig.settings(self.path)
            self.settings.sync()
            listing = self.cli("scan")
            self.assertIn("CCD", listing)
            self.assertIn(camera(), listing)
            self.cli("connect", "camera", "Nikon", "Z62")
            self.cli("capture", "--exposure", ".001", "--filter-slot", "2", "--no-save")
            self.assertEqual(rig.slot, 2)
            self.assertEqual(self.body.shots, 1)
            self.assertEqual(rig.count, 0)
            self.cli("connect", "camera", "CCD")
            self.assertFalse(self.settings.value(usb_camera.USB_SETTING, ""))
            self.cli("capture", "--exposure", ".1", "--no-save")
            self.assertEqual(rig.count, 1)
            self.assertEqual(self.body.shots, 1)

    def test_windows_service_failure_keeps_network_camera_usable(self):
        with Observatory().open() as rig, patch.object(usb_camera, "request", side_effect=EquipmentError("WPD error")):
            rig.settings(self.path)
            self.settings.sync()
            listing = self.cli("scan")
            self.assertIn("CCD", listing)
            self.assertIn("WPD error", listing)
            self.cli("capture", "--exposure", ".1", "--no-save")
            self.assertEqual(rig.count, 1)

    def test_required_indi_wheel_loss_during_usb_preflight_stops_before_shutter(self):
        from astroweave.indi import IndiClient

        with Observatory().open() as rig:
            rig.settings(self.path)
            self.settings.sync()
            self.cli("connect", "camera", "Nikon", "Z62")
            with patch.object(IndiClient, "discover_equipment", side_effect=EquipmentError("模拟断开")):
                listing = self.cli("scan")
                self.assertIn(camera(), listing)
                self.assertIn("模拟断开", listing)
                message = self.cli("capture", "--exposure", ".001", "--filter-slot", "2",
                                   "--no-save", success=False)
            self.assertIn("模拟断开", message)
            self.assertEqual(self.body.shots, 0)
            self.assertEqual(rig.slot, 1)

    def test_shutter_slider_and_menu_only_offer_reported_times(self):
        from astroweave.imaging import Snapshot

        session = Session()
        view = Snapshot(self.settings, session)
        self.addCleanup(view.close)
        view.use_camera(camera())
        view.set_camera_limits((.001, 3), None, (.001, 1., 3.))
        selector = view.controls["exposure"]
        self.assertTrue(selector.number.isHidden())
        self.assertFalse(selector.shutter.isHidden())
        self.assertEqual(selector.shutter.count(), 3)
        selector.slider.setValue(1)
        self.assertEqual(selector.value(), 1.)
        selector.shutter.setCurrentIndex(0)
        self.assertEqual(selector.slider.value(), 0)
        self.assertEqual(selector.value(), .001)
        self.assertFalse(view.controls["gain"].isEnabled())
        view.set_camera_limits((1., 1.), None, (1.,))
        self.assertFalse(selector.slider.isEnabled())
        self.assertEqual(selector.value(), 1.)
        view.use_camera("CCD")
        view.set_camera_limits((.0001, 3600), (0, 300))
        self.assertTrue(view.controls["gain"].isEnabled())
        self.assertTrue(selector.shutter.isHidden())
        self.assertTrue(selector.slider.isEnabled())
        selector.setValue(3.85)
        self.assertEqual(selector.value(), 3.85)

    def test_usb_cooler_rejected_before_network_mount_moves(self):
        self.cli("connect", "camera", "Z62")
        self.assertIn("制冷", self.cli("cool", "-10", success=False))
        self.assertEqual(self.body.shots, 0)

    def test_camera_doctor_is_read_only_and_does_not_disclose_paths_or_serial(self):
        before = self.path.read_bytes()
        report = self.cli("doctor", "--camera", "--json")
        self.assertTrue(json.loads(report)["ok"])
        self.assertIn("快门", report)
        self.assertNotIn(str(self.path), report)
        self.assertNotIn(camera(), report)
        self.assertNotIn("1111", report)
        self.assertEqual(self.body.shots, 0)
        self.assertFalse(any(payload for _, _, payload in self.body.commands))
        self.assertEqual(self.path.read_bytes(), before)
        self.body.fault = "busy"
        self.assertIn("相机忙", self.cli("doctor", "--camera", success=False))
        self.assertEqual(self.body.shots, 0)

    def test_usb_bus_only_lists_present_nikon_product_ids(self):
        products = wpd.nikon_products([r"USB\VID_04b0&PID_044c\sensitive_serial",
                                       r"USB\VID_04B0&PID_044C&MI_00\device",
                                       r"USB\VID_04a9&PID_044c\printer", r"BT\VID_04B0&PID_044C\other"])
        self.assertEqual(products, ["044C"])
        with patch.object(usb_camera, "request", return_value={"names": [], "products": products}):
            text = self.cli("doctor", "--camera", success=False)
            self.assertIn("04B0:044C", text)
            self.assertIn("便携设备", text)
            self.assertNotIn("sensitive_serial", text)
        with patch.object(usb_camera, "request", return_value={"names": [], "products": []}):
            self.assertIn("数据传输", self.cli("doctor", "--camera", success=False))

    def test_disconnect_releases_binding_when_unplugged(self):
        self.cli("connect", "camera")
        self.body.found.clear()
        self.assertIn("已断开", self.cli("disconnect", "camera"))
        self.body.found[camera()] = usb_id()
        self.assertIn("请先连接", self.cli("capture", "--exposure", ".001", "--no-save", success=False))
        self.assertEqual(self.body.shots, 0)
