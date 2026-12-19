from threading import Event
import unittest

import numpy as np

from astroweave.autofocus import FocusQualityError, FocusSearch
from astroweave.exposure import prepare_frame
from astroweave.focus_stars import field_fwhm
from astroweave.indi import Cancelled


class StellarWidthTests(unittest.TestCase):
    def test_linear_psf_across_tiles_mono_rgb_and_bayer(self):
        y, x = np.mgrid[:164, :673]
        field = np.random.default_rng(12).normal(450, 3, x.shape) + x*.03
        for cy in (24, 74, 139):
            for cx in (30, 80, 333, 545, 639):
                field += 1800*np.exp(-.5*((x-cx-.25)**2/4 + (y-cy-.7)**2/5))
        field[58, 90] = 65535
        field[40:49, 36:45] = 32000
        frame = field.astype('uint16')
        bayer = frame.copy()
        bayer[::2, ::2] //= 3
        bayer[1::2, 1::2] //= 2
        for pixels, pattern in ((frame, ''), (np.stack((frame, frame, frame)), ''), (bayer, 'RGGB')):
            with self.subTest(pattern=pattern, shape=pixels.shape):
                width, count = field_fwhm(prepare_frame(pixels, bayer=pattern), Event())
                self.assertEqual(count, 15)
                self.assertAlmostEqual(width, 2.35482*20**.25, delta=.04)

    def test_saturated_frame_and_cancel(self):
        frame = prepare_frame(np.full((120, 100), 65535, 'uint16'))
        width, count = field_fwhm(frame, Event())
        self.assertEqual(count, 0)
        self.assertTrue(np.isnan(width))
        cancel = Event()
        cancel.set()
        with self.assertRaises(Cancelled):
            field_fwhm(frame, cancel)


class FocusSearchTests(unittest.TestCase):
    def test_reversal_feedback_and_final_same_direction_verification(self):
        optical = 965
        moves, notices = [], []

        def move(target):
            nonlocal optical
            moves.append(target)
            optical = max(target-35, min(target, optical))

        def sample(position):
            return 2.7 + ((optical-1130) / 120)**2

        run = FocusSearch(1000, (650, 1470), 80, False, move, sample, lambda _: None, notices.append)
        self.assertIn("完成", run.run())
        self.assertLessEqual(abs(optical-1130), 10)
        self.assertTrue(all(650 <= pos <= 1470 for pos in moves))
        self.assertTrue(any("表观空程约" in notice for notice in notices))
        self.assertGreater(moves[-1], moves[-2])

    def test_flat_curve_or_limit_does_not_claim_success(self):
        for metric in (lambda p: 3., lambda p: 2+p/100):
            moves = []
            run = FocusSearch(145, (100, 201), 20, True, moves.append, metric, lambda _: None, lambda _: None)
            with self.assertRaises(FocusQualityError):
                run.run()
            self.assertTrue(all(100 <= p <= 201 for p in moves))
