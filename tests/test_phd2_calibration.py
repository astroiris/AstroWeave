"""PHD2 sends events and JSON-RPC replies over the same stream."""

import json
from threading import Event
import unittest
from unittest.mock import patch

from astroweave.indi import EquipmentError
from astroweave.phd2 import request


ACK = {"jsonrpc": "2.0", "id": 1, "result": 0}
FAILED = {"Event": "CalibrationFailed", "Reason": "RA Calibration Failed: star did not move enough"}
SETTLED = {"Event": "SettleDone", "Status": 0}


def call(method, events):
    data = b"".join(json.dumps(item).encode() + b"\r\n" for item in events)
    with patch("astroweave.phd2.create_connection") as connection:
        connection.return_value.__enter__.return_value.recv.side_effect = [data[:28], data[28:], b""]
        return request("localhost", 4400, method, {}, Event(), settle=method in ("guide", "dither"))


class CalibrationEvents(unittest.TestCase):
    def test_failure_preceding_acknowledgement_is_not_lost(self):
        with self.assertRaisesRegex(EquipmentError, "RA Calibration Failed.*校准步长"):
            call("guide", [FAILED, ACK, SETTLED])

    def test_rpc_rejection_takes_priority_over_early_event(self):
        with self.assertRaisesRegex(EquipmentError, "equipment not connected"):
            call("guide", [FAILED, {"id": 1, "error": {"message": "equipment not connected"}}])

    def test_unrelated_events_do_not_fail_a_dither_or_stop_request(self):
        self.assertEqual(call("dither", [ACK, FAILED, SETTLED]), SETTLED)
        self.assertEqual(call("stop_capture", [FAILED, ACK]), 0)
        self.assertEqual(call("guide", [ACK, {"Event": "CalibrationComplete"}, SETTLED]), SETTLED)
