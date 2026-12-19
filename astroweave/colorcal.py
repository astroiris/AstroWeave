"""Stellar aperture photometry and Gaia XP based RGB balance."""

from concurrent.futures import ThreadPoolExecutor
import csv
from functools import cache
from io import BytesIO
import json
from pathlib import Path
import re
import tempfile
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

import numpy as np
from astropy.table import Table
from scipy.integrate import trapezoid
from scipy.spatial import cKDTree

from . import ASSETS
from .fitsio import celestial_wcs, intensity, number, read_image, write_image
from .quality import measure
from .reduction import check_cancel

GAVO = "https://dc.g-vo.org"
MIN_STARS = 5
BAND = np.arange(400., 701., 2.)
NARROW = {"ha", "halpha", "hα", "oiii", "sii", "ho", "so", "sho", "hoo", "soo", "hos"}
SATURATION_KEYS = ("SATURATE", "SATLEVEL", "SATURATI")


@cache
def profiles():
    return json.loads((ASSETS / "color_profiles.json").read_text(encoding="utf-8"))


def camera_key(header):
    camera = re.sub(r"[^a-z0-9]", "", str(header.get("INSTRUME", header.get("CAMERA", ""))).casefold())
    camera = camera.removeprefix("zwo")
    return next((key for key in profiles() if camera in {key, key + "pro", key + "p"}), None)


def read_curve(path, names):
    table = np.genfromtxt(path, delimiter=",", names=True, dtype=float, encoding="utf-8-sig")
    if table.dtype.names != names:
        raise ValueError("曲线 CSV 列名应为 " + ",".join(names) + "。")
    values = [np.atleast_1d(table[name]) for name in names]
    wavelengths = values[0]
    if len(wavelengths) < 3 or not np.isfinite(values).all() or np.any(np.diff(wavelengths) <= 0):
        raise ValueError("曲线需有至少三个有效采样点，波长按 nm 严格递增。")
    if np.any(np.asarray(values[1:]) < 0) or np.any(np.asarray(values[1:]) > 1):
        raise ValueError("响应及透过率应使用 0–1 的比例。")
    return values


def response(profile, header, response_csv=None, filter_csv=None):
    if response_csv:
        wavelength, *curves = read_curve(response_csv, ("wavelength_nm", "red", "green", "blue"))
        details = {"model": Path(response_csv).name, "kind": "custom", "source": str(response_csv)}
    else:
        key = profile if profile != "auto" else camera_key(header)
        if key is None:
            raise ValueError("无法自动匹配 FITS 中的相机型号，请手动选择预设或导入实测 RGB 响应。")
        selected = profiles()[key]
        wavelength, curves = np.asarray(selected["wavelength_nm"]), selected["rgb"]
        details = {k: selected[k] for k in ("camera", "sensor", "chart", "kind", "source")}
    if filter_csv:
        filter_wavelength, transmission = read_curve(filter_csv, ("wavelength_nm", "transmission"))
        if np.any((transmission > .02) & ((filter_wavelength < BAND[0]) | (filter_wavelength > BAND[-1]))):
            raise ValueError("所选滤镜在 400–700 nm 外仍有显著透过。此可见光校准需使用合适的截止滤镜。")
        window = np.interp(BAND, filter_wavelength, transmission, left=0., right=0.)
        details["filter"] = str(filter_csv)
    else:
        window = np.ones_like(BAND)
        details["filter"] = "理想 400–700 nm 可见光截止"
    outside = (BAND < wavelength[0]) | (BAND > wavelength[-1])
    if np.any(outside & (window > .02)):
        raise ValueError("响应曲线没有覆盖滤镜的有效波段。")
    effective = window * np.array([np.interp(BAND, wavelength, curve, left=0., right=0.) for curve in curves])
    if np.any(trapezoid(effective, BAND, axis=1) < 1):
        raise ValueError("滤光与传感器曲线组合后至少有一个颜色通道没有足够响应。")
    return effective, details


def flux_in_channels(wavelength, flux, effective):
    if np.shape(wavelength) != np.shape(flux) or len(wavelength) < 3:
        raise ValueError("参考谱的波长或流量列无效。")
    if not np.isfinite(wavelength).all() or np.any(np.diff(wavelength) <= 0):
        raise ValueError("参考谱的波长采样必须递增。")
    if wavelength[0] > BAND[0] or wavelength[-1] < BAND[-1]:
        raise ValueError("参考谱未覆盖 400–700 nm。")
    sampled = np.interp(BAND, wavelength, flux)
    if not np.isfinite(sampled).all():
        raise ValueError("参考星光谱有缺失值。")
    # Convert spectral energy density into photon density. Common hc cancels in RGB ratios.
    values = trapezoid(effective * (sampled * BAND), BAND, axis=1)
    if np.any(values <= 0):
        raise ValueError("至少一个理论颜色通道的积分不为正。")
    return values


def aperture_pixels(data, stars, fwhm, ceiling):
    return [(xy, flux) for xy, flux, _ in measure_apertures(data, stars, fwhm, ceiling)]


def measure_apertures(data, stars, fwhm, ceiling):
    if data.ndim == 2:
        data = data[None, ...]
    radius = float(np.clip(fwhm * 1.4, 3., 12.))
    outer = int(np.ceil(2.6 * radius))
    mid = 1.65 * radius
    tree = cKDTree(stars)
    height, width = data.shape[-2:]
    kept = []
    for index, (x, y) in enumerate(stars):
        ix, iy = round(x), round(y)
        if not (outer <= ix < width - outer and outer <= iy < height - outer):
            continue
        if any(neighbor != index for neighbor in tree.query_ball_point((x, y), mid)):
            continue
        yy, xx = np.ogrid[iy - outer:iy + outer + 1, ix - outer:ix + outer + 1]
        distances = (xx - x)**2 + (yy - y)**2
        inner = distances <= radius**2
        annulus = (distances >= mid**2) & (distances <= outer**2)
        stamp = data[:, iy - outer:iy + outer + 1, ix - outer:ix + outer + 1]
        core = stamp[:, inner]
        sky = stamp[:, annulus]
        if not np.isfinite(core).all() or not np.isfinite(sky).all() or np.max(core) >= .97 * ceiling:
            continue
        background = np.median(sky, axis=1)
        noise = 1.4826 * np.median(np.abs(sky - background[:, None]), axis=1)
        measured = np.sum(core - background[:, None], axis=1, dtype=np.float64)
        if np.any(measured <= np.maximum(0., 8 * noise * np.sqrt(core.shape[1]))):
            continue
        kept.append(((x, y), measured, background))
    return kept


def saturation_limit(data, header, specified):
    if specified > 0:
        return specified
    # Raw-camera thresholds no longer describe exposures normalized or composed later.
    if (header.get("AWPROD") not in {"STACK", "RGB", "COLOR"}
            and header.get("IMAGETYP") not in {"STACKED LIGHT", "RGB COMPOSITE", "COLOR BALANCED"}):
        limit = number(header, *SATURATION_KEYS)
        if limit and limit > 0:
            return limit
    if data.dtype.kind == "u" and data.dtype.itemsize <= 2:
        return float(np.iinfo(data.dtype).max)
    raise ValueError("无法确定本图的饱和阈值，请按当前线性像素单位填写饱和阈值。")


def remote_table(endpoint, args, byte_limit=8_000_000, timeout=14):
    query = Request(f"{GAVO}/{endpoint}?{urlencode(args)}", headers={"User-Agent": "AstroWeave/0.4"})
    with urlopen(query, timeout=timeout) as reply:
        data = reply.read(byte_limit + 1)
    if len(data) > byte_limit:
        raise ValueError("星表返回过多数据。")
    return Table.read(BytesIO(data), format="votable")


def candidates(wcs, shape):
    height, width = shape
    center = wcs.pixel_to_world((width - 1) / 2, (height - 1) / 2).icrs
    corners = wcs.pixel_to_world([0, width - 1, 0, width - 1], [0, 0, height - 1, height - 1]).icrs
    radius = max(center.separation(corners).deg)
    if not np.isfinite(radius) or radius <= 0:
        raise ValueError("图像的 WCS 视场无效。")
    if radius > 5:
        raise ValueError("图像视场半径超过 5°，请裁切到合适面积再匹配光谱。")
    table = remote_table("gaia/s3/ssa/ssap.xml", {"REQUEST": "queryData", "MAXREC": 3600,
        "POS": f"{center.ra.deg:.9f},{center.dec.deg:.9f}", "SIZE": f"{min(5, radius * 1.03):.8f}"})
    return [(str(row["source_id"]), float(row["ra"]), float(row["dec"])) for row in table]


def spectrum(source):
    # Build the fixed DataLink URL ourselves. Catalogue entries never supply a network address.
    if not source.isascii() or not source.isdigit():
        raise ValueError("Gaia 源编号无效。")
    table = remote_table("gaia/s3/sdl/dlget", {"ID": source}, 100_000, 10)
    if str(table["spectral"].unit) != "nm":
        raise ValueError("光谱波长单位异常。")
    return np.asarray(table["spectral"]), np.asarray(table["flux"])


def match_stars(wcs, catalog, photometry):
    from astropy.coordinates import SkyCoord
    from astropy import units as u

    if not catalog or not photometry:
        return []
    coords = SkyCoord([star[1] for star in catalog] * u.deg, [star[2] for star in catalog] * u.deg)
    px, py = wcs.world_to_pixel(coords)
    predicted = np.column_stack((px, py))
    finite = np.isfinite(predicted).all(axis=1)
    if not finite.any():
        return []
    tree = cKDTree([star[0] for star in photometry])
    distance, index = tree.query(predicted[finite], distance_upper_bound=2.25)
    matches = []
    seen = set()
    original = np.flatnonzero(finite)
    for j in np.argsort(distance):
        if not np.isfinite(distance[j]) or index[j] in seen:
            continue
        seen.add(index[j])
        matches.append((catalog[original[j]][0], distance[j], *photometry[index[j]]))
    return matches


def fit_balance(observed, expected, white):
    observed, expected = np.asarray(observed), np.asarray(expected)
    log_ratio = np.log(expected / expected[:, 1:2]) - np.log(observed / observed[:, 1:2])
    axes = log_ratio[:, (0, 2)]
    center = np.median(axes, axis=0)
    scatter = 1.4826 * np.median(np.abs(axes - center), axis=0)
    valid = (np.abs(axes - center) <= np.maximum(.07, 3.5 * scatter)).all(axis=1)
    if np.count_nonzero(valid) < MIN_STARS:
        raise ValueError("通过颜色一致性检查的参考星不足 5 颗。")
    correction = np.exp(np.median(log_ratio[valid], axis=0)) * white[1] / white
    residual = np.median(np.abs(axes[valid] - np.median(axes[valid], axis=0)), axis=0)
    if max(residual) > .22 or np.any((correction < .05) | (correction > 20)):
        raise ValueError("参考星颜色偏差过大，请核对图像是否线性、选用的相机和滤镜是否一致。")
    return correction, valid, residual


def calibrate_color(path, directory, source_profile, response_csv, filter_csv, saturation, white_key,
                    cancel, progress):
    data, header = read_image(path, native=True)
    if data.ndim != 3:
        raise ValueError("色彩校准需要线性 RGB FITS，请先解拜尔或合成普通 RGB。")
    labels = (str(header.get(key, "")).casefold() for key in ("FILTER", "R_BAND", "G_BAND", "B_BAND"))
    bands = {re.sub(r"[\s_-]+", "", value) for label in labels for value in re.split(r"[+,/]", label)}
    if bands & NARROW:
        raise ValueError("此色彩校准针对宽带 RGB，请选择普通宽带图像。")
    wcs = celestial_wcs(header)
    if wcs is None:
        raise ValueError("图片缺少有效 WCS，请先在天体测量中解算。")
    effective, info = response(source_profile, header, response_csv, filter_csv)
    ceiling = saturation_limit(data, header, saturation)
    progress(f"选取未饱和星点  ·  剪切阈值 {ceiling:g}")
    check_cancel(cancel)
    working_data = data.astype(np.float32, copy=False)
    quality = measure(intensity(working_data), ceiling * .97)
    if quality.fwhm is None:
        raise ValueError("当前图像可测 FWHM 的星点不足。")
    photometry = aperture_pixels(working_data, quality.stars, quality.fwhm, ceiling)
    if len(photometry) < MIN_STARS:
        raise ValueError("未饱和、无明显重叠的星点不足 5 颗，请检查饱和阈值和图像。")

    check_cancel(cancel)
    progress(f"查询 Gaia DR3 XP  ·  {len(photometry)} 个有效星点")
    catalog = candidates(wcs, data.shape[-2:])
    paired = match_stars(wcs, catalog, photometry)[:24]
    if len(paired) < MIN_STARS:
        raise ValueError(f"只有 {len(paired)} 个星点匹配到 Gaia 光谱，请核对 WCS 或尝试星点更多的图像。")

    def expected(star):
        check_cancel(cancel)
        try:
            wave, flux = spectrum(star[0])
            return flux_in_channels(wave, flux, effective)
        except (ValueError, OSError):
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        synthetic = list(pool.map(expected, paired))
    check_cancel(cancel)
    pairs = [(p, theory) for p, theory in zip(paired, synthetic) if theory is not None]
    if len(pairs) < MIN_STARS:
        raise ValueError("可用 Gaia XP 光谱不足 5 颗，请检查网络与 WCS，或更换图像。")
    if white_key == "flat":
        white_spectrum = np.ones(BAND.size)
    else:
        white_spectrum = BAND**-5 / np.expm1(1.438776877e7 / (BAND * 5772))
    white = flux_in_channels(BAND, white_spectrum, effective)
    gains, accepted, residuals = fit_balance([star[3] for star, _ in pairs], [theory for _, theory in pairs], white)
    progress(f"应用线性色彩增益  ·  R {gains[0]:.4f}  G {gains[1]:.4f}  B {gains[2]:.4f}")

    target = Path(directory) / f"iris-color-{uuid4().hex[:10]}"
    with tempfile.TemporaryDirectory(prefix=".iris-", dir=directory) as temporary:
        output = Path(temporary) / "result"
        output.mkdir()
        (output / ".astroweave-output").touch()
        corrected = working_data * gains.astype(np.float32)[:, None, None]
        clean_header = header.copy()
        for key in SATURATION_KEYS:
            clean_header.pop(key, None)
        clean_header["AWPROD"] = "COLOR"
        clean_header["IMAGETYP"] = "COLOR BALANCED"
        clean_header["CCSTARS"] = int(np.count_nonzero(accepted))
        for channel, gain in zip("RGB", gains):
            clean_header[f"CCGAIN{channel}"] = float(gain)
        clean_header.add_history("AstroWeave RGB balance from Gaia DR3 XP aperture photometry.")
        write_image(output / "color-calibrated.fits", corrected, clean_header)
        with (output / "stars.csv").open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(("gaia_dr3_id", "match_px", "x_px", "y_px", "measured_r", "measured_g", "measured_b",
                             "theory_r_over_g", "theory_b_over_g", "accepted"))
            for ((source, distance, (x, y), flux), theory), keep in zip(pairs, accepted):
                writer.writerow((source, distance, x, y, *flux, theory[0] / theory[1], theory[2] / theory[1], bool(keep)))
        report = {"input": str(path), "profile": info, "white_reference": white_key,
                  "gains_rgb": gains.tolist(), "saturation_threshold": ceiling,
                  "matched_stars": len(pairs), "used_stars": int(np.count_nonzero(accepted)),
                  "median_log_color_residual": residuals.tolist(), "catalogue": f"{GAVO}/gaia/s3/ssa/info"}
        (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        check_cancel(cancel)
        output.rename(target)
    return target / "color-calibrated.fits", report
