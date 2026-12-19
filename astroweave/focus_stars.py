"""Measure the median stellar FWHM on the linear, full-resolution camera frame."""

import numpy as np
from scipy.ndimage import gaussian_filter, maximum_filter

from .indi import check_cancel


RADIUS = 10
Y, X = np.mgrid[-RADIUS:RADIUS+1, -RADIUS:RADIUS+1]
RIM = np.maximum(abs(X), abs(Y)) >= RADIUS - 1
DESIGN = np.stack((np.ones_like(X), X, Y, X*X, X*Y, Y*Y), axis=-1)


def star_width(patch, valid, saturation):
    if not np.isfinite(patch).all():
        return None
    rim = patch[RIM & valid]
    background = np.median(rim)
    signal = patch - background
    peak = np.max(signal[valid])
    if peak <= 0 or np.max(patch[valid]) >= saturation:
        return None
    noise = 1.4826 * np.median(abs(rim - background))
    if peak < 8 * noise:
        return None
    # Flat-topped cores can saturate below the FITS container's nominal maximum.
    if np.count_nonzero((signal >= peak * .997) & valid) >= 5:
        return None
    core = valid & (signal > max(peak * .15, noise * 3))
    if np.count_nonzero(core) < 8 or np.any(core & RIM):
        return None
    matrix = DESIGN[core]
    logarithm = np.log(signal[core] / peak)
    coeff, _, rank, _ = np.linalg.lstsq(matrix, logarithm, rcond=None)
    if rank != 6 or np.sqrt(np.mean((matrix @ coeff - logarithm)**2)) > .20:
        return None
    precision = -np.array([[2*coeff[3], coeff[4]], [coeff[4], 2*coeff[5]]])
    eigen = np.linalg.eigvalsh(precision)
    if eigen[0] <= 0 or eigen[1] > 4 * eigen[0]:
        return None
    center = np.linalg.solve(precision, coeff[1:3])
    if np.linalg.norm(center) > 2:
        return None
    width = 2.35482 / np.prod(eigen)**.25
    return float(width) if 1.4 <= width <= 12 else None


def field_fwhm(frame, cancel):
    pixels = frame.pixels
    plane = pixels[1] if pixels.ndim == 3 else pixels
    saturation = np.iinfo(plane.dtype).max if plane.dtype.kind in "ui" else np.inf
    for key in ("SATURATE", "SATLEVEL"):
        try:
            limit = float(frame.header[key])
            if np.isfinite(limit) and limit > 0:
                saturation = min(saturation, limit)
        except (KeyError, TypeError, ValueError):
            pass
    h, w = plane.shape
    widths = []
    green_parity = frame.bayer.index("G") % 2 if frame.bayer else None
    for top in range(RADIUS, h-RADIUS, 320):
        for left in range(RADIUS, w-RADIUS, 320):
            check_cancel(cancel)
            bottom, right = min(top+320, h-RADIUS), min(left+320, w-RADIUS)
            region = plane[top-RADIUS:bottom+RADIUS, left-RADIUS:right+RADIUS].astype(np.float32)
            finite = np.isfinite(region)
            if not np.any(finite):
                continue
            image = np.where(finite, region, np.median(region[finite][::8]))
            if green_parity is not None:
                yy, xx = np.ogrid[:region.shape[0], :region.shape[1]]
                green = (yy + xx + top + left) % 2 == green_parity
                image = np.where(green, image * 2, 0.)
            smooth = gaussian_filter(image, 1.25)
            sample = smooth[::4, ::4]
            sky = np.median(sample)
            noise = np.median(abs(sample - sky)) * 1.4826
            peaks = (smooth == maximum_filter(smooth, 7)) & (smooth > sky + max(5*noise, abs(sky)*1e-6, 1e-10))
            ys, xs = np.nonzero(peaks[RADIUS:-RADIUS, RADIUS:-RADIUS])
            for index, (y, x) in enumerate(zip(ys, xs)):
                if index % 64 == 0:
                    check_cancel(cancel)
                patch = region[y:y+2*RADIUS+1, x:x+2*RADIUS+1]
                valid = np.ones_like(X, dtype=bool) if green_parity is None else (
                    (X + Y + top + left + y + x) % 2 == green_parity)
                width = star_width(patch, valid, saturation)
                if width is not None:
                    widths.append(width)
    return (float(np.median(widths)) if widths else float("nan")), len(widths)
