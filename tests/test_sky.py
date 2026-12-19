"""Regressions for the zoom-dependent deep-sky label crash."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QImage, QPainter, QWheelEvent
from PyQt6.QtWidgets import QApplication

from astroweave.sky import SkyAtlas, plane_points


class SkyRenderingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.atlas = SkyAtlas()
        self.atlas.resize(960, 600)

    def tearDown(self):
        self.atlas.close()

    def test_deep_sky_labels_across_zoom_thresholds(self):
        # Orion includes common labels at 74 degrees and all labels at 24 degrees.
        for ra, dec in ((84, 2), (359, 0), (0, 89), (180, -89)):
            self.atlas.ra, self.atlas.dec = ra, dec
            for field in (96, 80, 74, 73.9, 64, 45, 24, 23.9, 18, 8):
                with self.subTest(ra=ra, dec=dec, field=field):
                    self.atlas.field = field
                    image = QImage(self.atlas.size(), QImage.Format.Format_RGB32)
                    painter = QPainter(image)
                    try:
                        self.atlas.paint_sky(painter)
                    finally:
                        painter.end()
                    self.assertFalse(image.paintingActive())

    def test_reference_planes_and_combined_render(self):
        ra, dec = plane_points("galactic")[0]
        self.assertAlmostEqual(ra, 266.405, places=2)
        self.assertAlmostEqual(dec, -28.936, places=2)
        self.assertAlmostEqual(plane_points("ecliptic")[180][1], 23.439, places=2)
        self.assertEqual(plane_points("equator")[0][1], 0)
        self.atlas.ra, self.atlas.dec = 0, 0
        self.atlas.field = 145
        def render(planes):
            self.atlas.reference_planes = planes
            image = QImage(self.atlas.size(), QImage.Format.Format_RGB32)
            with QPainter(image) as painter:
                self.atlas.paint_sky(painter)
            return image
        plain = render(())
        first = render(("ecliptic",))
        together = render(("equator", "ecliptic", "galactic"))
        self.assertNotEqual(plain, first)
        self.assertNotEqual(first, together)

    def test_failed_cached_render_releases_painter(self):
        devices = []

        def fail_drawing(painter):
            devices.append(painter.device())
            raise TypeError("deliberate drawing failure")

        self.atlas.paint_sky = fail_drawing
        with self.assertRaisesRegex(TypeError, "deliberate drawing failure"):
            self.atlas.paintEvent(None)
        self.assertFalse(devices[0].paintingActive())
        self.assertIsNone(self.atlas.render_key)
        self.assertTrue(self.atlas.rendered.isNull())

    def test_wheel_and_touchpad_events_stay_inside_zoom_limits(self):
        cases = (
            (QPoint(), QPoint(0, 120)),
            (QPoint(), QPoint(0, -120)),
            (QPoint(), QPoint(0, 2_000_000_000)),
            (QPoint(), QPoint(0, -2_000_000_000)),
            (QPoint(0, 40000), QPoint()),
            (QPoint(0, -40000), QPoint()),
        )
        for pixel_delta, angle_delta in cases:
            with self.subTest(pixel_delta=pixel_delta, angle_delta=angle_delta):
                event = QWheelEvent(QPointF(100, 100), QPointF(100, 100), pixel_delta, angle_delta,
                                    Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                    Qt.ScrollPhase.ScrollUpdate, False)
                self.atlas.wheelEvent(event)
                self.assertGreaterEqual(self.atlas.field, 8)
                self.assertLessEqual(self.atlas.field, 174)
                self.assertTrue(event.isAccepted())


if __name__ == "__main__":
    unittest.main()
