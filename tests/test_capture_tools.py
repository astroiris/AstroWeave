"""Check pixel orientation and the polar geometry without moving hardware."""

import os
from dataclasses import replace
from pathlib import Path
from struct import pack_into
from tempfile import TemporaryDirectory
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from astropy import units as u
from astropy.coordinates import AltAz, EarthLocation, SkyCoord
from astropy.io import fits
from astropy.time import Time
from astropy.utils import iers
from astropy.wcs import WCS
import numpy as np
from PyQt6.QtCore import QPointF
from PyQt6.QtWidgets import QApplication

from astroweave.alignment import polar_error
from astroweave.exposure import bayer_pattern, bayer_rgb, prepare_frame
from astroweave.image_view import ImageCanvas
from astroweave.plates import write_solved_fits
from astroweave.video import confirmed_ser_frames


class ImageReadoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_rgb_and_wcs_use_same_original_pixel(self):
        header = fits.Header({
            "CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN",
            "CRPIX1": 1, "CRPIX2": 2, "CRVAL1": 180, "CRVAL2": 25,
            "CDELT1": -.001, "CDELT2": .002,
        })
        pixels = np.array([[[11, 12], [13, 14]], [[21, 22], [23, 24]], [[31, 32], [33, 34]]])
        canvas = ImageCanvas()
        canvas.resize(480, 240)
        canvas.show_frame(prepare_frame(pixels, header=header))
        bounds = canvas.image_rect()
        readout = canvas.point_info(QPointF(bounds.x() + 5, bounds.y() + 5))
        self.assertIn("像素 (0, 0)   R 13   G 23   B 33", readout)
        self.assertIn("ICRS   RA 12:00:00.00   Dec +25:00:00.0", readout)
        self.assertIn("像素比例 3.600 × 7.200 ″/px", readout)
        self.assertEqual(canvas.point_info(QPointF(0, 0)), ())

    def test_bayer_keeps_native_measurement_and_marks_estimates(self):
        raw = np.array([[100, 50], [60, 20]], dtype=np.uint16)
        frame = prepare_frame(raw, header=fits.Header({"BAYERPAT": "RGGB"}))
        self.assertEqual(frame.channels_at(0, 0), [("R", 100), ("G*", 55), ("B*", 20)])

    def test_bayer_preview_uses_offsets_and_preserves_raw_frame(self):
        header = fits.Header({"BAYERPAT": "RGGB", "XBAYROFF": 1, "YBAYROFF": 1})
        raw = np.tile([[20, 50], [60, 100]], (3, 4)).astype(np.uint16)
        frame = prepare_frame(raw, "线性", header)
        self.assertEqual(frame.bayer, "BGGR")
        np.testing.assert_array_equal(frame.preview[0, 0], [255, 111, 0])
        np.testing.assert_array_equal(frame.pixels, raw)
        for pattern in ("RGGB", "BGGR", "GRBG", "GBRG"):
            with self.subTest(pattern=pattern):
                samples = np.array([{"R": 100, "G": 50, "B": 25}[c] for c in pattern]).reshape(2, 2)
                np.testing.assert_array_equal(bayer_rgb(samples, bayer_pattern(pattern))[:, 0, 0],
                                              [100, 50, 25])

    def test_uniform_saturated_preview_is_bright(self):
        raw = np.full((8, 8), 65520, dtype=np.uint16)
        frame = prepare_frame(raw)
        self.assertGreaterEqual(frame.preview.min(), 254)
        self.assertIn("饱和", frame.notice)
        self.assertEqual(frame.histogram[-1], raw.size)
        np.testing.assert_array_equal(frame.pixels, raw)

    def test_collapsed_percentiles_use_actual_range_for_preview(self):
        raw = np.full((25, 25), 1000, dtype=np.uint16)
        raw[0, 0] = 2000
        frame = prepare_frame(raw)
        self.assertEqual(frame.preview[-1, 0], 255)
        self.assertEqual(frame.preview[0, 0], 0)

    def test_export_replaces_old_cd_matrix_and_keeps_capture_metadata(self):
        old = fits.Header({
            "CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CD1_1": -.005, "CD2_2": .005,
            "BAYERPAT": "RGGB", "DATE-OBS": "2021-03-12T20:00:00",
        })
        solution = WCS(fits.Header({
            "CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CDELT1": -.001, "CDELT2": .002,
            "CRVAL1": 180, "CRVAL2": 25, "CRPIX1": 1, "CRPIX2": 1,
        }))
        pixels = np.arange(16, dtype=np.uint16).reshape(4, 4)
        frame = replace(prepare_frame(pixels, header=old), wcs=solution)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "solved.fits"
            write_solved_fits(frame, path)
            with fits.open(path) as hdus:
                self.assertEqual(hdus[0].verify_checksum(), 1)
                self.assertEqual(hdus[0].verify_datasum(), 1)
            header = fits.getheader(path)
            self.assertNotIn("CD1_1", header)
            self.assertEqual(header["BAYERPAT"], old["BAYERPAT"])
            self.assertEqual(header["DATE-OBS"], old["DATE-OBS"])
            np.testing.assert_array_equal(fits.getdata(path), pixels)
            sky = WCS(header).pixel_to_world(2, 2)
            self.assertLess(sky.separation(solution.pixel_to_world(2, 2)).arcsec, .001)


class VideoIntegrityTests(unittest.TestCase):
    def test_count_requires_complete_ser_data_but_not_timestamps(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "video.ser"
            for color, depth, sample_bytes in ((0, 8, 1), (8, 12, 2), (100, 8, 3), (101, 16, 6)):
                header = bytearray(178)
                header[:14] = b"LUCAM-RECORDER"
                pack_into("<6I", header, 18, color, 0, 10, 12, depth, 5)
                size = 5 * 10 * 12 * sample_bytes
                for length, expected in ((0, 0), (size-1, 0), (size, 5), (size+40, 5)):
                    with self.subTest(color=color, length=length):
                        path.write_bytes(header + bytes(length))
                        self.assertEqual(confirmed_ser_frames(path), expected)


class PolarAlignmentTests(unittest.TestCase):
    def test_recovers_known_axis_in_both_hemispheres(self):
        for latitude, azimuth in ((34, 1.25), (-34, 181.25)):
            with self.subTest(latitude=latitude):
                site = {"latitude": latitude, "longitude": 117, "elevation": 150}
                mount = SkyCoord(alt=34.6*u.deg, az=azimuth*u.deg, frame="altaz").cartesian.xyz.value
                side = np.cross(mount, [0, 0, 1])
                side /= np.linalg.norm(side)
                up = np.cross(mount, side)
                observer = EarthLocation.from_geodetic(117*u.deg, latitude*u.deg, 150*u.m)
                samples = []
                with iers.conf.set_temp("auto_download", False):
                    for i, angle in enumerate(np.deg2rad([0, 25, 50])):
                        position = .68*mount + (np.cos(angle)*side + np.sin(angle)*up)*np.sqrt(1-.68**2)
                        time = Time("2021-03-12T20:00:00") + i*120*u.s
                        horizontal = SkyCoord(alt=np.arcsin(position[2])*u.rad,
                                              az=np.arctan2(position[1], position[0])*u.rad,
                                              frame=AltAz(obstime=time, location=observer))
                        samples.append((horizontal.icrs, time))
                correction = polar_error(samples, site)
                self.assertEqual(correction.north, latitude > 0)
                self.assertAlmostEqual(correction.altitude, -36, places=2)
                self.assertAlmostEqual(correction.azimuth, -75, places=2)
                with self.assertRaisesRegex(ValueError, "取样点过近"):
                    polar_error([samples[0]] * 3, site)
