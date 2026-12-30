"""INDI switches can describe a sustained condition rather than a pending command."""
from contextlib import nullcontext
from threading import Event
import unittest
from unittest.mock import patch

from astroweave.indi import Cancelled, EquipmentError, IndiClient, Vector
from astroweave.observation_report import live_checks
from astroweave.observing import run_steps


class CameraAndPanel(IndiClient):
    def __init__(self):
        super().__init__("127.0.0.1", 0, Event())
        self.commands = []
        self.replies = []
        self.vectors = {
            ("Cam", "CONNECTION"): Vector("Switch", {"CONNECT": "On"}),
            ("Cam", "CCD_EXPOSURE"): Vector("Number", {"CCD_EXPOSURE_VALUE": "1"}),
            ("Cam", "CCD_COOLER"): Vector("Switch", {"COOLER_OFF": "On", "COOLER_ON": "Off"}, permission="wo"),
            ("Cam", "CCD_TEMPERATURE"): Vector("Number", {"CCD_TEMPERATURE_VALUE": "0"},
                                                {"CCD_TEMPERATURE_VALUE": (-20, 20)}),
            ("Panel", "CONNECTION"): Vector("Switch", {"CONNECT": "On"}),
            ("Panel", "FLAT_LIGHT_CONTROL"): Vector("Switch", {"FLAT_LIGHT_OFF": "On", "FLAT_LIGHT_ON": "Off"}),
        }

    def discover_equipment(self, *args, **kwargs):
        return {name: self.equipment(name) for name in ("Cam", "Panel")}

    def send(self, message):
        key = message.get("device"), message.get("name")
        data = {field.get("name"): field.text for field in message}
        self.commands.append(key[1])
        if key[1] == "CCD_COOLER" and data["COOLER_ON"] == "On":
            self.replies.append((key, "Busy", data))
        elif key[1] == "CCD_TEMPERATURE":
            self.replies.extend([(key, "Busy", data), (key, "Ok", data)])
        else:
            self.replies.append((key, "Idle", data))

    def pump(self):
        if not self.replies:
            raise EquipmentError("no further driver response")
        key, state, data = self.replies.pop(0)
        vector = self.vectors[key]
        self.revision += 1
        vector.state = state
        vector.revision = self.revision
        vector.values.update(data)


class CoolingAndPanelTests(unittest.TestCase):
    def setUp(self):
        self.client = CameraAndPanel()
        self.rig = {"names": {"camera": "Cam", "flat": "Panel"}}

    def execute(self, *steps):
        with patch("astroweave.observing.observing_link", return_value=nullcontext(self.client)):
            run_steps(steps, self.rig, {}, False, self.client.cancel, lambda _: None, lambda *_: None)

    def test_busy_active_switch_is_not_temperature_confirmation(self):
        self.execute(dict(kind="cool", temperature=-10), dict(kind="cooler_off"))
        self.assertEqual(self.client.commands, ["CCD_COOLER", "CCD_TEMPERATURE", "CCD_COOLER"])
        self.assertFalse(self.client.replies)
        self.assertEqual(self.client.vectors["Cam", "CCD_TEMPERATURE"].state, "Ok")
        self.assertEqual(self.client.vectors["Cam", "CCD_COOLER"].values["COOLER_OFF"], "On")

    def test_active_cooler_can_be_switched_off_while_temperature_is_moving(self):
        self.client.vectors["Cam", "CCD_COOLER"] = Vector(
            "Switch", {"COOLER_ON": "On", "COOLER_OFF": "Off"}, state="Busy")
        self.client.vectors["Cam", "CCD_TEMPERATURE"].state = "Busy"
        self.execute(dict(kind="cooler_off"))
        self.assertEqual(self.client.commands, ["CCD_COOLER"])
        self.assertEqual(self.client.vectors["Cam", "CCD_COOLER"].values["COOLER_OFF"], "On")

    def test_temperature_only_camera_can_hold_current_reading(self):
        del self.client.vectors["Cam", "CCD_COOLER"]
        self.execute(dict(kind="cool", temperature=0))
        self.assertEqual(self.client.commands, ["CCD_TEMPERATURE"])
        self.assertFalse(self.client.replies)

    def test_invalid_temperature_never_switches_on_hardware(self):
        with self.assertRaisesRegex(EquipmentError, "范围"):
            self.execute(dict(kind="cool", temperature=-25))
        self.assertFalse(self.client.commands)

    def test_read_only_thermometer_never_enables_cooling(self):
        self.client.vectors["Cam", "CCD_TEMPERATURE"].permission = "ro"
        with self.assertRaisesRegex(EquipmentError, "温度"):
            self.execute(dict(kind="cool", temperature=-10))
        self.assertFalse(self.client.commands)

    def test_temperature_only_camera_with_no_off_switch_blocks_entire_plan(self):
        del self.client.vectors["Cam", "CCD_COOLER"]
        with self.assertRaisesRegex(EquipmentError, "关闭制冷"):
            self.execute(dict(kind="cool", temperature=-10), dict(kind="cooler_off"))
        self.assertFalse(self.client.commands)

    def test_unsupported_cover_is_rejected_before_turning_on_the_light(self):
        steps = [dict(kind="light_on"), dict(kind="flat_open"), dict(kind="light_off")]
        with patch("astroweave.observation_report.observing_link", return_value=nullcontext(self.client)):
            with self.assertRaisesRegex(EquipmentError, "打开平场板"):
                live_checks(steps, self.rig, {"flat"}, self.client.cancel)
        with self.assertRaisesRegex(EquipmentError, "打开平场板"):
            self.execute(*steps)
        self.assertFalse(self.client.commands)

    def test_supported_light_and_cover_remain_independent(self):
        self.client.vectors["Panel", "CAP_PARK"] = Vector("Switch", {"UNPARK": "On", "PARK": "Off"})
        self.execute(dict(kind="flat_close"), dict(kind="light_on"), dict(kind="light_off"), dict(kind="flat_open"))
        self.assertEqual(self.client.commands, ["CAP_PARK", "FLAT_LIGHT_CONTROL", "FLAT_LIGHT_CONTROL", "CAP_PARK"])

    def test_unrelated_busy_switch_stays_protected(self):
        self.client.vectors["Panel", "FLAT_LIGHT_CONTROL"].state = "Busy"
        with self.assertRaisesRegex(EquipmentError, "正忙"):
            self.execute(dict(kind="light_on"))
        self.assertFalse(self.client.commands)

    def test_no_temperature_command_after_cooler_alert(self):
        self.client.replies.append((("Cam", "CCD_COOLER"), "Alert", {"COOLER_ON": "On"}))
        with self.assertRaisesRegex(EquipmentError, "驱动报告失败"):
            self.execute(dict(kind="cool", temperature=-12))
        self.assertEqual(self.client.commands, ["CCD_COOLER"])

    def test_conflicting_busy_readback_is_not_accepted(self):
        self.client.replies.append((("Cam", "CCD_COOLER"), "Busy", {"COOLER_ON": "On", "COOLER_OFF": "On"}))
        self.client.replies.append((("Cam", "CCD_COOLER"), "Alert", {}))
        with self.assertRaisesRegex(EquipmentError, "驱动报告失败"):
            self.execute(dict(kind="cool", temperature=-12))
        self.assertEqual(self.client.commands, ["CCD_COOLER"])

    def test_cancelled_temperature_wait_explains_that_power_may_remain_on(self):
        pump = self.client.pump

        def cancel_at_ramp():
            pump()
            if self.client.vectors["Cam", "CCD_TEMPERATURE"].state == "Busy":
                self.client.cancel.set()

        with patch.object(self.client, "pump", cancel_at_ramp):
            with self.assertRaisesRegex(Cancelled, "制冷可能仍在运行"):
                self.execute(dict(kind="cool", temperature=-12))
        self.assertEqual(self.client.commands, ["CCD_COOLER", "CCD_TEMPERATURE"])

    def test_stable_active_switch_allows_new_setpoint_without_toggling(self):
        self.client.vectors["Cam", "CCD_COOLER"] = Vector(
            "Switch", {"COOLER_ON": "On", "COOLER_OFF": "Off"}, state="Busy")
        self.execute(dict(kind="cool", temperature=-1), dict(kind="cool", temperature=-2))
        self.assertEqual(self.client.commands, ["CCD_TEMPERATURE", "CCD_TEMPERATURE"])
        self.assertFalse(self.client.replies)

    def test_no_cooler_switch_cannot_bypass_live_preflight(self):
        del self.client.vectors["Cam", "CCD_COOLER"]
        with patch("astroweave.observation_report.observing_link", return_value=nullcontext(self.client)):
            with self.assertRaisesRegex(EquipmentError, "关闭制冷"):
                live_checks([dict(kind="cooler_off")], self.rig, {"camera"}, self.client.cancel)
        self.assertFalse(self.client.commands)

    def test_existing_temperature_move_is_left_alone(self):
        self.client.vectors["Cam", "CCD_TEMPERATURE"].state = "Busy"
        with self.assertRaisesRegex(EquipmentError, "正在调节"):
            self.execute(dict(kind="cool", temperature=-3))
        self.assertFalse(self.client.commands)
