"""Reopening a solved observation must preserve the sky position of every channel."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch
import warnings

from astropy.io import fits
from astropy.wcs import FITSFixedWarning, WCS
import numpy as np

from astroweave.exposure import celestial_wcs, prepare_frame
from astroweave.plates import read_image, solve_image, write_solved_fits


def distorted_solution():
    return WCS(fits.Header({
        "CTYPE1": "RA---TAN-SIP", "CTYPE2": "DEC--TAN-SIP",
        "CRPIX1": 31.5, "CRPIX2": 21.5, "CRVAL1": 359.98, "CRVAL2": -5.39111,
        "CDELT1": -.004, "CDELT2": .004,
        "A_ORDER": 2, "B_ORDER": 2, "A_2_0": .0002, "B_0_2": -.0004,
    }))


class PlateRoundTripTests(unittest.TestCase):
    def check_saved(self, planes):
        pixels = np.arange(planes * 42 * 62, dtype=np.uint16).reshape(planes, 42, 62)
        solution = distorted_solution()
        initial = prepare_frame(pixels if planes == 3 else pixels[0])
        with TemporaryDirectory() as directory:
            path = Path(directory) / "solved.fits"
            write_solved_fits(replace(initial, pixels=pixels, wcs=solution), path)
            restored = read_image(path, "自动")
            np.testing.assert_array_equal(restored.pixels, initial.pixels)
            self.assertIsNotNone(restored.wcs)
            self.assertIsNotNone(restored.wcs.sip)
            self.assertEqual(restored.wcs.pixel_n_dim, 2)
            for x, y in ((0, 0), (30.5, 20.5), (61, 41)):
                sky = restored.wcs.pixel_to_world(x, y)
                self.assertLess(sky.separation(solution.pixel_to_world(x, y)).arcsec, .001)
            with patch("astroweave.plates.local_solver", side_effect=AssertionError("unexpected solve")):
                self.assertIs(solve_image(restored, Event(), Mock()), restored)

    def test_rgb_sip_can_be_reused_offline(self):
        self.check_saved(3)

    def test_single_plane_cube_sip_can_be_reused_offline(self):
        self.check_saved(1)

    def test_axis_cross_terms_are_not_silently_discarded(self):
        header = distorted_solution().to_header(relax=True)
        header.update(NAXIS=3, NAXIS1=62, NAXIS2=42, NAXIS3=3, PC1_3=0.3)
        for ctype in (None, "CHANNEL"):
            with self.subTest(ctype=ctype):
                if ctype is not None:
                    header["CTYPE3"] = ctype
                self.assertIsNone(celestial_wcs(header))

    def test_header_only_solution_uses_the_detector_shape(self):
        def solver(args, **_kwargs):
            dest = args[args.index("--wcs") + 1]
            fits.PrimaryHDU(header=distorted_solution().to_header(relax=True)).writeto(dest)
            return Mock(poll=Mock(return_value=0))

        frame = prepare_frame(np.zeros((3, 42, 62), dtype=np.uint16))
        with patch("astroweave.plates.local_solver", return_value="solve-field"), \
                patch("astroweave.plates.Popen", side_effect=solver), warnings.catch_warnings():
            warnings.simplefilter("error", FITSFixedWarning)
            solved = solve_image(frame, Event(), Mock())
        self.assertEqual(solved.wcs.pixel_shape, (62, 42))
        self.assertIsNotNone(solved.wcs.sip)
