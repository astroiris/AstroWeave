from contextlib import contextmanager
from itertools import count
from socketserver import StreamRequestHandler, ThreadingTCPServer
from threading import Event, Thread
from unittest.mock import Mock, patch
import io
import json
import unittest

import numpy as np
from astropy.io import fits

from astroweave.adaptive_guide import GuideFeedback
from astroweave.indi import Cancelled, EquipmentError
from astroweave.observing import capture_frame


class FrameRecoveryTests(unittest.TestCase):
    def setUp(self):
        stream = io.BytesIO()
        fits.PrimaryHDU(np.arange(16).reshape(4, 4)).writeto(stream)
        self.fits = stream.getvalue()
        self.camera = Mock()
        self.event = Event()
        self.notes = Mock()

    def capture_frame(self):
        return capture_frame(self.camera, "camera", 1, {"camera_timeout": 2, "preview_stretch": "自动"},
                             {}, self.event, self.notes)

    def test_one_bad_fits_recaptures_exactly_one_frame(self):
        self.camera.take_exposure.side_effect = [b"bad data", self.fits]
        payload, frame = self.capture_frame()
        self.assertEqual(payload, self.fits)
        self.assertEqual(frame.pixels.shape, (4, 4))
        self.assertEqual(self.camera.take_exposure.call_count, 2)
        self.assertIn("重拍本帧一次", self.notes.call_args.args[0])

    def test_persistent_corruption_does_not_retry_forever(self):
        self.camera.take_exposure.return_value = b"bad data"
        with self.assertRaisesRegex(EquipmentError, "重拍后"):
            self.capture_frame()
        self.assertEqual(self.camera.take_exposure.call_count, 2)

    def test_truncated_fits_is_not_saved_even_when_pixels_are_readable(self):
        self.camera.take_exposure.side_effect = [self.fits[:-10], self.fits]
        payload, _ = self.capture_frame()
        self.assertEqual(payload, self.fits)
        self.assertEqual(self.camera.take_exposure.call_count, 2)

    def test_uncertain_exposure_and_cancellation_are_not_replayed(self):
        self.camera.take_exposure.side_effect = EquipmentError("INDI 服务器已断开")
        with self.assertRaisesRegex(EquipmentError, "服务器已断开"):
            self.capture_frame()
        self.assertEqual(self.camera.take_exposure.call_count, 1)
        self.event.set()
        with self.assertRaises(Cancelled):
            self.capture_frame()
        self.assertEqual(self.camera.take_exposure.call_count, 1)


@contextmanager
def socket_server(handler):
    with ThreadingTCPServer(("127.0.0.1", 0), handler) as server:
        server.daemon_threads = True
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


class GuideRecoveryTests(unittest.TestCase):
    def test_silent_feedback_stops_waiting_for_new_exposures(self):
        class QuietPHD2(StreamRequestHandler):
            def handle(self):
                self.wfile.write(b'{"Event":"AppState","State":"LostLock"}\n')
                self.rfile.read()

        def rpc(_host, _port, method, *_args):
            return {"get_current_equipment": {}, "get_exposure": 1000}[method]

        with socket_server(QuietPHD2) as server, patch("astroweave.adaptive_guide.request", side_effect=rpc):
            rig = dict(guide_host=server.server_address[0], guide_port=server.server_address[1],
                       guide_settle=dict(pixels=1, timeout=1))
            with GuideFeedback(rig, False, Event(), Mock()) as guide:
                with self.assertRaisesRegex(EquipmentError, "已停止开启新曝光"):
                    guide.wait_ready()

    def test_closed_event_socket_reconnects_and_requires_fresh_frames(self):
        opened = count()
        break_socket = Event()
        recovered_socket = Event()
        allow_frames = Event()
        finished = Event()

        class FakePHD2(StreamRequestHandler):
            def event(self, message):
                self.wfile.write(json.dumps(message).encode() + b"\n")

            def handle(self):
                index = next(opened)
                self.event({"Event": "AppState", "State": "Guiding"})
                if index == 1:
                    recovered_socket.set()
                    if not allow_frames.wait(3):
                        return
                for frame in range(4):
                    self.event({"Event": "GuideStep", "Frame": frame, "RADistanceRaw": .2,
                                "DECDistanceRaw": .1, "SNR": 20})
                if index == 0:
                    break_socket.wait(3)
                else:
                    finished.wait(3)

        def rpc(_host, _port, method, *_args):
            return {"get_current_equipment": {}, "get_exposure": 1000}[method]

        with socket_server(FakePHD2) as server, patch("astroweave.adaptive_guide.request", side_effect=rpc):
            rig = dict(guide_host=server.server_address[0], guide_port=server.server_address[1],
                       guide_settle=dict(pixels=1, timeout=3))
            cancel, messages = Event(), Mock()
            with GuideFeedback(rig, False, cancel, messages) as guide:
                initial = guide.wait_ready()
                break_socket.set()
                self.assertTrue(recovered_socket.wait(2))
                self.assertNotEqual(guide.frame_notice(initial), "")
                self.assertLess(guide.good, 3)
                allow_frames.set()
                self.assertGreater(guide.wait_ready(), initial)
                finished.set()
