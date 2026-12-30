"""Video drivers can acknowledge STREAM_OFF before finishing their last frame."""
from queue import SimpleQueue
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from astroweave.video import VideoRecording, preview_video, video_stream


NAME = "Camera"
RIG = {"names": {"camera": NAME}, "host": "localhost", "port": 7624}


class Driver:
    def __init__(self, stop):
        self.cancel = stop
        self.stream = SimpleNamespace(state="Ok", revision=0,
                                      values={"STREAM_OFF": "On", "STREAM_ON": "Off"})
        self.vectors = {(NAME, "CCD_VIDEO_STREAM"): self.stream}
        self.images = {}
        self.events = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def equipment(self, name):
        return SimpleNamespace(connected=True)

    def property(self, name, prop):
        return self.vectors[name, prop]

    def check_camera_idle(self, name):
        pass

    def enable_camera_images(self, name):
        pass

    def command(self, name, prop, values):
        self.events.append(values["STREAMING_EXPOSURE_VALUE"])

    def write(self, name, prop, values):
        marker = self.stream.revision
        self.stream.revision += 2
        self.stream.values.update(values)
        self.events.append("start")
        return marker

    def select(self, name, prop, option, **kwargs):
        self.stream.values.update(STREAM_OFF="On", STREAM_ON="Off")
        self.events.append("stop")

    def wait(self, predicate, seconds, description):
        result = predicate()
        if result is None:
            raise AssertionError(description)
        return result


class VideoTransitionTests(unittest.TestCase):
    def test_only_frames_after_start_confirmation_are_used(self):
        for revision in (1, 3):
            driver = Driver(Event())
            driver.images[NAME, "CCD1"] = (revision, ".stream", "AA==")
            with video_stream(driver, NAME):
                self.assertEqual((NAME, "CCD1") in driver.images, revision == 3)

    def test_cancel_during_handoff_does_not_start_recording(self):
        stop = Event()
        driver = Driver(stop)
        updates = SimpleQueue()
        updates.put(VideoRecording("/frames", 3, .05, -1))

        def cancel(delay):
            self.assertGreaterEqual(delay, .1)
            self.assertLessEqual(delay, 1)
            self.assertEqual(driver.events, [2., "start", "stop"])
            stop.set()
            return True

        with (patch("astroweave.video.IndiClient", return_value=driver),
              patch("astroweave.video.record_ser") as record,
              patch.object(stop, "wait", side_effect=cancel)):
            result = preview_video(RIG, 2., stop, lambda _: None, None, adjustments=updates)
        self.assertEqual(result, "已停止预览")
        record.assert_not_called()

    def test_coalesce_slider_changes_and_finish_before_recording(self):
        stop = Event()
        driver = Driver(stop)
        updates = SimpleQueue()
        updates.put((.5, -1))
        delays = []

        def settle(delay):
            delays.append(delay)
            self.assertEqual(driver.events[-1], "stop")
            if len(delays) == 1:
                updates.put((.4, -1))
                updates.put((.2, -1))
            return False

        def status(message):
            if "应用视频参数" in message:
                updates.put(VideoRecording("/frames", 3, .05, -1))

        with (patch("astroweave.video.IndiClient", return_value=driver),
              patch("astroweave.video.record_ser", return_value="saved") as record,
              patch.object(stop, "wait", side_effect=settle)):
            result = preview_video(RIG, .05, stop, status, None, adjustments=updates)
        self.assertEqual(result, "saved")
        self.assertEqual(driver.events, [.05, "start", "stop", .2, "start", "stop"])
        self.assertEqual(len(delays), 2)
        self.assertGreaterEqual(delays[0], .05)
        self.assertGreaterEqual(delays[1], .2)
        record.assert_called_once_with(RIG, "/frames", .05, 3, stop, status, None, gain=-1)
