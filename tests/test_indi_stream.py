"""INDI has no end-of-document marker while a device stays connected."""
from socket import socketpair
from threading import Event
import unittest
from unittest.mock import patch

from astroweave.indi import EquipmentError, IndiClient


def reader():
    return IndiClient("127.0.0.1", 0, Event())


EXPOSURE = (b'<setNumberVector device="CCD Simulator" name="CCD_EXPOSURE" state="Busy" '
            b'timeout="60" timestamp="2026-12-19T07:32:50">\n'
            b'    <oneNumber name="CCD_EXPOSURE_VALUE">\n2\n    </oneNumber>\n</setNumberVector>\n')


class StreamTests(unittest.TestCase):
    def test_redefinition_replaces_controls_while_set_updates_only_named_values(self):
        client = reader()
        client.feed(b'<defNumberVector device="CCD" name="CCD_CONTROLS" perm="rw">'
                    b'<defNumber name="GAIN" label="Gain" min="0" max="480">10</defNumber>'
                    b'<defNumber name="OFFSET" min="0" max="50">2</defNumber></defNumberVector>')
        client.feed(b'<setNumberVector device="CCD" name="CCD_CONTROLS">'
                    b'<oneNumber name="OFFSET">3</oneNumber></setNumberVector>')
        first = client.vectors["CCD", "CCD_CONTROLS"]
        self.assertEqual(first.values, {"GAIN": "10", "OFFSET": "3"})
        self.assertIn("GAIN", first.bounds)
        client.feed(b'<defNumberVector device="CCD" name="CCD_CONTROLS" perm="ro">'
                    b'<defNumber name="OFFSET">4</defNumber></defNumberVector>')
        current = client.vectors["CCD", "CCD_CONTROLS"]
        self.assertEqual(current.values, {"OFFSET": "4"})
        self.assertNotIn("GAIN", current.labels)
        self.assertNotIn("GAIN", current.bounds)
        self.assertEqual(current.permission, "ro")
        self.assertGreater(current.revision, first.revision)

    def test_concurrent_discovery_preserves_frame_between_busy_and_ok(self):
        client = reader()
        definition = (b'<defNumberVector device="CCD Simulator" name="CCD_EXPOSURE" state="Busy" perm="rw">'
                      b'<defNumber name="CCD_EXPOSURE_VALUE" min="0" max="60">2</defNumber></defNumberVector>')
        client.feed(b'<defSwitchVector device="CCD Simulator" name="CONNECTION" state="Ok">'
                    b'<defSwitch name="CONNECT">On</defSwitch></defSwitchVector>')
        client.feed(definition.replace(b"Busy", b"Idle"))
        image = (b'<setBLOBVector device="CCD Simulator" name="CCD1" state="Ok">'
                 b'<oneBLOB name="CCD1" format=".fits">QUJD</oneBLOB></setBLOBVector>')
        # A different client scanning the server can trigger a fresh definition
        # of the still-busy property after the BLOB but before completion.
        replies = iter([EXPOSURE, image, definition, definition + EXPOSURE.replace(b"Busy", b"Ok")])
        with patch.object(client, "read_pending"), patch.object(client, "send") as send, \
                patch.object(client, "pump", side_effect=lambda: client.feed(next(replies))):
            self.assertEqual(client.take_exposure("CCD Simulator", 2, 3), b"ABC")
        self.assertEqual(send.call_count, 2)  # enableBLOB and a single exposure
        self.assertFalse(client.images)
        self.assertEqual(client.vectors["CCD Simulator", "CCD_EXPOSURE"].state, "Ok")

    def test_real_busy_transition_still_discards_a_delayed_previous_frame(self):
        client = reader()
        image = (b'<setBLOBVector device="CCD Simulator" name="CCD1">'
                 b'<oneBLOB name="CCD1" format=".fits">T0xE</oneBLOB></setBLOBVector>')
        definition = EXPOSURE.replace(b"setNumberVector", b"defNumberVector").replace(b"oneNumber", b"defNumber")
        for busy in (EXPOSURE, definition):
            client.feed(EXPOSURE.replace(b"Busy", b"Ok") + image)
            self.assertIn(("CCD Simulator", "CCD1"), client.images)
            client.feed(busy)
            self.assertNotIn(("CCD Simulator", "CCD1"), client.images)

    def test_last_update_is_visible_at_every_packet_boundary(self):
        for split in range(1, len(EXPOSURE)):
            client = reader()
            client.feed(EXPOSURE[:split])
            client.feed(EXPOSURE[split:])
            self.assertEqual(client.revision, 1, f"split at byte {split}")
            prop = client.vectors["CCD Simulator", "CCD_EXPOSURE"]
            self.assertEqual((prop.state, prop.values["CCD_EXPOSURE_VALUE"]), ("Busy", "2"))

    def test_camera_is_discoverable_without_another_packet(self):
        msg = (b'<defSwitchVector device="Camera" name="CONNECTION" label="Camera connection" '
               b'group="Main Control" perm="rw" rule="OneOfMany" state="Ok" timeout="60" '
               b'timestamp="2026-12-19T07:32:50"><defSwitch name="CONNECT">On</defSwitch></defSwitchVector>')
        client = reader()
        recv, send = socketpair()
        with recv, send:
            recv.settimeout(.5)
            client.socket = recv
            pos = msg.index(b">") - 1
            for data in (msg[:pos], msg[pos:]):
                send.sendall(data)
                client.pump()
            self.assertTrue(client.discover_equipment(0)["Camera"].connected)

    def test_positions_quotes_and_removal_one_byte_at_a_time(self):
        msg = ("""<setNumberVector device='Mount' name='EQUATORIAL_EOD_COORD' state='Ok' """
               """message='测量 "A > B" &amp; C' timestamp='2026-12-19T07:32:50'>"""
               """<oneNumber name='RA'>12.5</oneNumber><oneNumber name='DEC'>-6</oneNumber>"""
               """</setNumberVector>""").encode()
        client = reader()
        for i in range(len(msg)):
            client.feed(msg[i:i+1])
        vector = client.vectors["Mount", "EQUATORIAL_EOD_COORD"]
        self.assertEqual(vector.message, '测量 "A > B" & C')
        self.assertEqual(vector.values, {"RA": "12.5", "DEC": "-6"})
        client.feed(b'<delProperty device="Mount" message="now > before"')
        self.assertTrue(client.vectors)
        client.feed(b'/>')
        self.assertFalse(client.vectors)

    def test_image_text_streams_while_only_the_unfinished_tag_waits(self):
        client = reader()
        client.feed(EXPOSURE + b'<setBLOBVector device="CCD Simulator" nam')
        self.assertEqual(client.revision, 1)
        client.feed(b'e="CCD1"><oneBLOB name="CCD1" format=".fits">')
        block = b"QUJD" * 65536
        client.feed(block)
        self.assertEqual(client.depth, 2)
        client.feed(b"</oneBLOB></setBLOBVec")
        self.assertFalse(client.images)
        client.feed(b"tor>")
        self.assertEqual(client.images["CCD Simulator", "CCD1"], (2, ".fits", block.decode()))
        self.assertEqual(len(client.root), 0)

    def test_invalid_or_unbounded_input_still_fails(self):
        client = reader()
        client.feed(b"<setNumberVector")
        with self.assertRaises(EquipmentError):
            client.feed(b"></wrong>")
        with patch("astroweave.indi.MAX_BLOB", 20), self.assertRaises(EquipmentError):
            client = reader()
            client.feed(b'<message/><message device="')
            client.feed(b"x" * 25)
