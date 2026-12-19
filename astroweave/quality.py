"""Star measurements and the geometric transform used during light stacking."""

from dataclasses import dataclass

import astroalign
import numpy as np
from scipy.ndimage import affine_transform, gaussian_filter, maximum_filter
from scipy.optimize import least_squares
from scipy.spatial import cKDTree

GAUSSIAN_FWHM = 2.354820045
STAMP_SIZE = 8
DY, DX = np.mgrid[-STAMP_SIZE:STAMP_SIZE + 1, -STAMP_SIZE:STAMP_SIZE + 1]


@dataclass
class ImageQuality:
    stars: np.ndarray
    fwhm: float | None
    noise: float | None
    background: float


def sky_stats(plane):
    stride = max(1, int(np.sqrt(plane.size / 200_000)))
    sample = plane[::stride, ::stride]
    sample = sample[np.isfinite(sample)]
    if not sample.size:
        raise ValueError("图像没有有效像素。")
    background = float(np.median(sample))
    noise = float(1.4826 * np.median(np.abs(sample - background)))
    return background, noise if noise > 0 else None


def measure(plane, saturation=None, *, limit=130):
    background, noise = sky_stats(plane)
    star_floor = max(5 * (noise or 0), max(abs(background), 1.0) * 2e-6)
    pixels = np.where(np.isfinite(plane), plane, background)
    smoothed = gaussian_filter(pixels, .85)
    maxima = (maximum_filter(smoothed, size=7) == smoothed) & (smoothed > background + star_floor)
    maxima[:STAMP_SIZE] = maxima[-STAMP_SIZE:] = False
    maxima[:, :STAMP_SIZE] = maxima[:, -STAMP_SIZE:] = False
    ys, xs = np.nonzero(maxima)
    scores = smoothed[ys, xs]
    stars, widths = [], []
    for index in np.argsort(scores)[-limit:][::-1]:
        y, x = ys[index], xs[index]
        patch = plane[y-STAMP_SIZE:y+STAMP_SIZE+1, x-STAMP_SIZE:x+STAMP_SIZE+1]
        if not np.isfinite(patch).all() or (saturation and np.max(patch) >= saturation):
            continue
        baseline = np.median(np.concatenate((patch[0], patch[-1], patch[:, 0], patch[:, -1])))
        amplitude = patch[STAMP_SIZE, STAMP_SIZE] - baseline
        if amplitude < star_floor:
            continue
        normalized = (patch - baseline) / amplitude

        def residual(params):
            px, py, sx, sy, strength, offset = params
            model = strength * np.exp(-.5 * (((DX - px) / sx)**2 + ((DY - py) / sy)**2)) + offset
            return (model - normalized).ravel()

        fitted = least_squares(
            residual, (0, 0, 1.6, 1.6, 1, 0),
            bounds=((-2, -2, .45, .45, .3, -.5), (2, 2, 5.8, 5.8, 3, .5)),
            max_nfev=26,
        )
        px, py, sx, sy, _, _ = fitted.x
        fwhm = GAUSSIAN_FWHM * np.sqrt(sx * sy)
        if fitted.success and 1.25 <= fwhm <= 12 and min(sx, sy) / max(sx, sy) > .55:
            if float(np.sqrt(np.mean(fitted.fun**2))) < .105:
                stars.append((x + px, y + py))
                widths.append(fwhm)
    return ImageQuality(np.asarray(stars, dtype=float).reshape(-1, 2),
                        float(np.median(widths)) if len(widths) >= 3 else None,
                        noise, background)


def align(data, stars, reference, name):
    if len(stars) < 5 or len(reference) < 5:
        raise ValueError(f"{name} 的可用星点不足，无法安全叠加。可先关闭亮场叠加并输出单张。")
    try:
        transform, _ = astroalign.find_transform(stars, reference, max_control_points=42)
    except (astroalign.MaxIterError, ValueError) as error:
        raise ValueError(f"{name} 星点匹配失败，请检查目标、视场重叠及星点。") from error
    distances, matches = cKDTree(reference).query(transform(stars))
    consistent = set(matches[distances <= 1.35])
    if len(consistent) < max(5, min(12, int(min(len(stars), len(reference)) * .2))):
        raise ValueError(f"{name} 的星点匹配不足，无法安全叠加。")
    matrix = np.linalg.inv(transform.params)
    yx = [1, 0]
    linear = matrix[:2, :2][np.ix_(yx, yx)]
    offset = matrix[:2, 2][yx]
    output = np.empty_like(data)
    planes = ((data, output),) if data.ndim == 2 else zip(data, output)
    for plane, target in planes:
        valid = np.isfinite(plane)
        coverage = affine_transform(valid.astype(np.float32), linear, offset, order=1,
                                    mode="constant", cval=0, prefilter=False)
        affine_transform(np.where(valid, plane, 0), linear, offset, output=target, order=1,
                         mode="constant", cval=0, prefilter=False)
        target[coverage < .9999] = np.nan
    if np.count_nonzero(np.isfinite(output)) < output.size * .25:
        raise ValueError(f"{name} 与参考图像的有效重叠不足 25%。")
    return output
