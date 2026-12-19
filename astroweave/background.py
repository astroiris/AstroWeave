"""Fit a relative illumination flat to Gaia DR3 reference star magnitudes."""

import csv
from dataclasses import dataclass
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import numpy as np
from scipy.interpolate import RectBivariateSpline
from scipy.ndimage import uniform_filter
from scipy.spatial import cKDTree
from scipy.spatial.distance import cdist

from . import catalogues
from .colorcal import SATURATION_KEYS, match_stars, measure_apertures, saturation_limit
from .demosaic import identify_bayer
from .fitsio import celestial_wcs, intensity, read_image, write_image
from .quality import measure
from .reduction import check_cancel

MODEL_NAME = "gaia-response.fits"
MIN_STARS = 12
GAIA_COLUMNS = "source_id, ra, dec, phot_g_mean_mag, phot_bp_mean_mag, phot_rp_mean_mag"


@dataclass(frozen=True)
class BackgroundOptions:
    scale: int | None = None
    offset: float | None = None


def reference_stars(path, data, header, wcs, cancel, progress):
    progress("测量星点及星周天空")
    luminance = intensity(data.astype(np.float32, copy=False))
    sample = luminance[::max(1, luminance.shape[0] // 256), ::max(1, luminance.shape[1] // 256)]
    valid = sample[np.isfinite(sample)]
    if not valid.size:
        raise ValueError("图像没有可用像素用于 Gaia 星等测量。")
    # Suppress slow gradients only in the detection image. Apertures use the original pixels.
    local = uniform_filter(np.where(np.isfinite(luminance), luminance, np.median(valid)), size=35)
    detection = luminance - local
    del luminance, local
    quality = measure(detection, limit=300)
    if quality.fwhm is None:
        raise ValueError("可测星点不足，无法构建 Gaia 响应平场。")
    try:
        ceiling = saturation_limit(data, header, 0)
    except ValueError:
        ceiling = np.inf
    photometry = measure_apertures(data, quality.stars, quality.fwhm, ceiling)
    if len(photometry) < MIN_STARS:
        raise ValueError(f"可用星点只有 {len(photometry)} 颗，Gaia 响应平场至少需要 {MIN_STARS} 颗。")
    *_, rows = catalogues.query(path, "gaia", cancel, progress, limit=2000, columns=GAIA_COLUMNS)
    positions, standard = [], {}
    for identifier, ra, dec, g, bp, rp in rows:
        try:
            ra, dec, g, bp, rp = map(float, (ra, dec, g, bp, rp))
        except ValueError:
            continue
        if np.isfinite((ra, dec, g, bp, rp)).all() and -.5 <= bp - rp <= 3.5:
            positions.append((identifier, ra, dec))
            standard[identifier] = g, bp - rp

    matches = match_stars(wcs, positions, photometry)
    if len(matches) < MIN_STARS:
        raise ValueError(f"只有 {len(matches)} 颗星匹配到 Gaia DR3 星等和颜色，至少需要 {MIN_STARS} 颗。")
    distances = np.array([match[1] for match in matches])
    locations = np.array([match[2] for match in matches])
    fluxes = np.array([match[3] for match in matches])
    sky = np.array([match[4] for match in matches])
    g, color = np.array([standard[match[0]] for match in matches]).T
    flux = fluxes[:, 0] if data.ndim == 2 else fluxes @ np.array([.25, .5, .25])
    check_cancel(cancel)
    return [match[0] for match in matches], locations, distances, -2.5 * np.log10(flux), g, color, sky, quality


def spatial_terms(points, shape):
    height, width = shape
    x = 2 * points[:, 0] / (width - 1) - 1
    y = 2 * points[:, 1] / (height - 1) - 1
    return np.column_stack((np.ones_like(x), x, y, x*y, x*x, y*y))


def require_coverage(points, shape):
    height, width = shape
    if len(points) < MIN_STARS:
        raise ValueError(f"通过测光质量检查的星点不足 {MIN_STARS} 颗。")
    quadrants = (points[:, 0] > (width - 1) / 2).astype(int) + 2*(points[:, 1] > (height - 1) / 2)
    if len(set(quadrants)) < 3 or np.any(np.ptp(points, axis=0) < [.55*width, .55*height]):
        raise ValueError("匹配星点的空间分布不足，无法可靠校正整个画幅。")


def fit_magnitudes(points, difference, color, shape):
    pivot = float(np.median(color))
    design = spatial_terms(points, shape)
    # A color term accounts for the camera's passband differing from Gaia G.
    use_color = np.ptp(color) >= .3
    if use_color:
        design = np.column_stack((design, color - pivot))
    keep = np.ones(len(points), dtype=bool)
    for _ in range(5):
        require_coverage(points[keep], shape)
        terms, _, rank, _ = np.linalg.lstsq(design[keep], difference[keep], rcond=None)
        if rank != design.shape[1]:
            raise ValueError("星点分布或颜色无法稳定约束 Gaia 平场。")
        residual = difference - design @ terms
        center = np.median(residual[keep])
        scatter = 1.4826 * np.median(np.abs(residual[keep] - center))
        accepted = np.abs(residual - center) <= max(.045, 3.6 * scatter)
        if np.array_equal(accepted, keep):
            break
        keep = accepted
    require_coverage(points[keep], shape)
    terms, _, rank, _ = np.linalg.lstsq(design[keep], difference[keep], rcond=None)
    if rank != design.shape[1]:
        raise ValueError("星点分布或颜色无法稳定约束 Gaia 平场。")
    return terms[:6], float(terms[6]) if use_color else 0., pivot, keep


def make_response(points, difference, color, shape, options, cancel):
    terms, color_term, pivot, keep = fit_magnitudes(points, difference, color, shape)
    positions = points[keep]
    adjusted = difference - (color - pivot)*color_term - terms[0]
    relative_terms = terms.copy()
    relative_terms[0] = 0
    residual = adjusted[keep] - spatial_terms(positions, shape) @ relative_terms
    scatter = float(np.median(np.abs(residual - np.median(residual))))
    if scatter > .20:
        raise ValueError("Gaia 星等测光偏差过大。请检查图像线性、波段和星点饱和情况。")

    height, width = shape
    short = min(shape)
    nearest = cKDTree(positions).query(positions, k=2)[0][:, 1]
    auto_scale = int(np.clip(round(1.6 * np.median(nearest)), max(16, short // 12), short // 2))
    scale = options.scale if options.scale is not None else auto_scale
    nx, ny = (max(9, min(96, int(np.ceil(length * 3 / scale)) + 1)) for length in (width, height))
    xs, ys = np.linspace(0, width - 1, nx), np.linspace(0, height - 1, ny)
    grid = np.empty((ny, nx))
    for index, y in enumerate(ys):
        check_cancel(cancel)
        row = np.column_stack((xs, np.full(nx, y)))
        weights = np.exp(-.5 * cdist(row, positions, "sqeuclidean") / scale**2)
        grid[index] = spatial_terms(row, shape) @ relative_terms + (weights @ residual) / (weights.sum(axis=1) + .75)

    # Limit extrapolation beyond the measured stellar footprint.
    observed_trend = adjusted[keep] - residual
    lo, hi = np.min(observed_trend), np.max(observed_trend)
    margin = max(.12, .45 * (hi - lo))
    clipped = float(np.mean((grid < lo - margin) | (grid > hi + margin)))
    grid = np.clip(grid, lo - margin, hi + margin)
    unscaled = RectBivariateSpline(ys, xs, grid, kx=1, ky=1, s=0)
    sample = (np.arange(256) + .5) / 256
    grid -= np.median(unscaled(sample * (height - 1), sample * (width - 1)))
    response = 10 ** (-.4 * grid)
    if response.min() < .25 or response.max() > 4 or clipped > .35:
        raise ValueError("Gaia 星点约束的响应变化过大，无法安全生成校正平场。")

    fit = RectBivariateSpline(ys, xs, grid, kx=1, ky=1, s=0)
    spatial_mag = fit.ev(points[:, 1], points[:, 0])
    before = adjusted
    after = adjusted - spatial_mag
    for residuals in (before, after):
        residuals -= np.median(residuals[keep])
    return fit, spatial_mag, keep, before, after, {
        "smoothing_size_px": int(scale), "color_term_mag_per_mag": color_term, "color_pivot_bp_rp": pivot,
        "matched_stars": int(len(points)), "used_stars": int(keep.sum()),
        "median_abs_residual_before_mag": float(np.median(np.abs(before[keep]))),
        "median_abs_residual_after_mag": float(np.median(np.abs(after[keep]))),
        "response_min": float(response.min()), "response_max": float(response.max()),
        "extrapolation_limited_fraction": clipped,
    }


def extract_background(path, directory, options, cancel, progress):
    check_cancel(cancel)
    data, header = read_image(path, native=True)
    if data.ndim == 2 and identify_bayer(header)[1] != "mono":
        raise ValueError("Gaia 响应平场需要单色或解拜尔后的线性 FITS。请先解拜尔。")
    wcs = celestial_wcs(header)
    if wcs is None:
        raise ValueError("Gaia 响应平场需要有效 WCS，请先在天体测量中解算。")
    height, width = data.shape[-2:]
    short = min(height, width)
    if short < 48:
        raise ValueError("图像短边至少需要 48 像素，才能取得足够的 Gaia 星点。")
    if options.scale is not None and not 16 <= options.scale <= short // 2:
        raise ValueError(f"平滑尺寸必须介于 16 和 {short // 2} 像素之间。")
    if options.offset is not None and (not np.isfinite(options.offset) or options.offset < 0):
        raise ValueError("统一减值应为有限的非负数。")

    ids, locations, distances, observed, g, color, sky, quality = reference_stars(
        path, data, header, wcs, cancel, progress)
    progress(f"匹配 {len(ids)} 颗 Gaia DR3 星点，拟合星等差响应面")
    fit, spatial_mag, keep, before, after, report = make_response(
        locations, observed - g, color, (height, width), options, cancel)
    star_response = 10 ** (-.4 * spatial_mag)
    flat_sky = sky / star_response[:, None]
    suggested = max(0., float(np.min(np.percentile(flat_sky[keep], 10, axis=0))
                              - 3 * (quality.noise or 0) / np.min(star_response[keep])))
    offset = suggested if options.offset is None else options.offset
    report.update(input=str(path), offset=offset, auto_offset=suggested,
                  method="gaia_dr3_relative_illumination_flat", fwhm_px=quality.fwhm)
    progress(f"应用 Gaia 响应平场  ·  统一减值 {offset:.8g}")

    corrected = np.empty(data.shape, dtype=np.float32)
    flat = np.empty((height, width), dtype=np.float32)
    xs = np.arange(width)
    block_size = max(1, min(128, 1_000_000 // width))
    for row in range(0, height, block_size):
        check_cancel(cancel)
        bottom = min(row + block_size, height)
        response = 10 ** (-.4 * fit(np.arange(row, bottom), xs))
        flat[row:bottom] = response
        block = data[..., row:bottom, :]
        corrected[..., row:bottom, :] = np.where(np.isfinite(block), block / response - offset, np.nan)

    directory = Path(directory)
    with TemporaryDirectory(prefix=".iris-", dir=directory) as temp:
        output = Path(temp) / "result"
        output.mkdir()
        (output / ".astroweave-output").touch()
        result_header = header.copy()
        for key in SATURATION_KEYS:
            result_header.pop(key, None)
        result_header["AWPROD"] = "FLATCOR"
        result_header["BGSCALE"] = (report["smoothing_size_px"], "Gaia flat smoothing size (px)")
        result_header["BGOFFSET"] = (offset, "Scalar subtracted after division")
        result_header["GFLSTARS"] = report["used_stars"]
        result_header.add_history("Divided by relative Gaia DR3 stellar response, then subtracted a scalar.")
        write_image(output / "background-corrected.fits", corrected, result_header)
        flat_header = wcs.to_header(relax=True)
        flat_header["AWPROD"] = "STARFLAT"
        flat_header["IMAGETYP"] = "GAIA RESPONSE FLAT"
        flat_header["BUNIT"] = "1"
        write_image(output / MODEL_NAME, flat, flat_header)
        bands = ("mono",) if data.ndim == 2 else tuple("rgb")
        with (output / "star-photometry.csv").open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(("gaia_dr3_id", "distance_px", "x_px", "y_px", "gaia_g_mag", "gaia_bp_rp",
                             "instrumental_mag", "raw_mag_difference", "mag_residual_before",
                             "mag_residual_after", "response", "used",
                             *(f"sky_before_{band}" for band in bands), *(f"sky_after_{band}" for band in bands)))
            for i, source in enumerate(ids):
                writer.writerow((source, distances[i], *locations[i], g[i], color[i], observed[i], observed[i] - g[i],
                                 before[i], after[i], star_response[i], bool(keep[i]), *sky[i], *(flat_sky[i] - offset)))
        (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        check_cancel(cancel)
        final = directory / f"iris-background-{uuid4().hex[:10]}"
        output.rename(final)
    return final / "background-corrected.fits", report
