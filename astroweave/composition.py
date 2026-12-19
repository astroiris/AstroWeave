"""Build a linear RGB FITS from already-separated monochrome bands."""

import json
from pathlib import Path
import tempfile
from uuid import uuid4

import numpy as np
from scipy.ndimage import map_coordinates

from .demosaic import identify_bayer
from .fitsio import celestial_wcs, read_science_image, replace_wcs, write_image
from .frames import find_band
from .quality import align, measure
from .reduction import check_cancel

PALETTES = {
    "RGB": ("R", "G", "B"),
    "SHO": ("SII", "Ha", "OIII"),
    "HOO": ("Ha", "OIII", "OIII"),
    "SOO": ("SII", "OIII", "OIII"),
    "HOS": ("Ha", "OIII", "SII"),
}


def reproject(plane, source_wcs, target_wcs, shape, cancel):
    result = np.empty(shape, dtype=np.float32)
    valid = np.isfinite(plane)
    values = np.where(valid, plane, 0)
    mask = valid.astype(np.float32)
    for start in range(0, shape[0], 128):
        check_cancel(cancel)
        end = min(start + 128, shape[0])
        yy, xx = np.mgrid[start:end, :shape[1]]
        sky = target_wcs.pixel_to_world(xx, yy)
        sx, sy = source_wcs.world_to_pixel(sky)
        sample = np.array([sy, sx])
        sample[~np.isfinite(sample)] = -1
        coverage = map_coordinates(mask, sample, order=1, mode="constant", cval=0, prefilter=False)
        target = result[start:end]
        map_coordinates(values, sample, output=target, order=1, mode="constant", cval=0, prefilter=False)
        target[coverage < .9999] = np.nan
    if np.count_nonzero(np.isfinite(result)) < result.size * .25:
        raise ValueError("其中一个波段与参考图像的有效重叠不足 25%。")
    return result


def compose(paths, gains, registered, destination, cancel, progress, extras=()):
    channels, entries = [], []
    target_wcs = reference_stars = header = reference_plane = None
    destination = Path(destination)
    resolved = {}

    def source_plane(path):
        nonlocal target_wcs, reference_stars, header, reference_plane
        check_cancel(cancel)
        if path in resolved:
            return resolved[path]
        plane, meta = read_science_image(path)
        if plane.ndim != 2 or identify_bayer(meta)[1] != "mono":
            raise ValueError(f"{path.name} 需要已拆分的单通道 FITS 或灰度 TIFF。")
        if reference_plane is None:
            header = meta.copy()
            target_wcs = celestial_wcs(meta)
            reference_plane = plane
        elif registered:
            if plane.shape != reference_plane.shape:
                raise ValueError("选了已对齐模式，各输入必须有相同像素尺寸。")
        else:
            source_wcs = celestial_wcs(meta)
            if source_wcs is not None and target_wcs is not None:
                plane = reproject(plane, source_wcs, target_wcs, reference_plane.shape, cancel)
            elif plane.shape == reference_plane.shape:
                if reference_stars is None:
                    reference_stars = measure(reference_plane).stars
                plane = align(plane, measure(plane).stars, reference_stars, path.name)
            else:
                raise ValueError("像素尺寸不同，请先为各波段执行天体测量，再使用 WCS 合成。")
        resolved[path] = (plane, meta)
        return plane, meta

    extras = extras or (None,) * 3
    for channel, path, gain, extra in zip("RGB", paths, gains, extras):
        progress(f"组合 {channel} 通道  ·  {path.name}")
        terms = [(path, gain)] + ([extra] if extra else [])
        mixture = None
        sources = []
        for piece, factor in terms:
            plane, metadata = source_plane(piece)
            band = find_band(piece, metadata)
            sources.append({"band": band, "source": str(piece), "gain": factor})
            part = plane * factor
            mixture = part if mixture is None else mixture + part
        channels.append(mixture)
        bands = "+".join(dict.fromkeys(entry["band"] or "UNKNOWN" for entry in sources))
        header[f"{channel}_BAND"] = bands.encode("ascii", errors="replace").decode()
        entries.append({"channel": channel, "sources": sources})

    units = {str(meta.get("BUNIT", "")).strip().casefold() for _, meta in resolved.values()}
    if len(units) > 1:
        raise ValueError("通道的 FITS BUNIT 不一致，请先统一强度单位。")
    for key in ("EXPTIME", "EXPOSURE", "TOTEXP", "NCOMBINE", "DATE-OBS", "AWNIGHT", "BAND"):
        header.pop(key, None)
    header["AWPROD"] = "RGB"
    header["FILTER"] = "RGB"
    header["IMAGETYP"] = "RGB COMPOSITE"
    header["COLORTYP"] = "RGB"
    header.add_history("AstroWeave linear RGB composite; see the accompanying report.json.")
    with tempfile.TemporaryDirectory(prefix=".iris-", dir=destination) as temporary:
        output = Path(temporary) / "result"
        output.mkdir()
        (output / ".astroweave-output").touch()
        write_image(output / "composite-rgb.fits", np.stack(channels), header)
        (output / "report.json").write_text(json.dumps({"channels": entries}, ensure_ascii=False, indent=2), encoding="utf-8")
        check_cancel(cancel)
        final = destination / f"iris-composite-{uuid4().hex[:10]}"
        output.rename(final)
    return final / "composite-rgb.fits"


SPLIT_MODES = {
    "rgb": ("RGB 三通道", ("R", "G", "B")),
    "ho": ("HO 双窄带", ("Ha", "OIII")),
    "so": ("SO 双窄带", ("SII", "OIII")),
}


def decompose(path, mode, green_fraction, destination, cancel, progress):
    data, header = read_science_image(path)
    if data.ndim != 3:
        raise ValueError("图像拆解需要一张已有 R、G、B 三通道的 FITS 或 TIFF。")
    names = SPLIT_MODES[mode][1]
    source_bands = {channel: header.get(f"{channel}_BAND") for channel in "RGB"}
    if mode == "rgb":
        planes = [(data[i], {channel: 1.0}) for i, channel in enumerate("RGB")]
    else:
        blue_fraction = 1 - green_fraction
        if green_fraction == 1:
            oxygen = data[1]
        elif green_fraction == 0:
            oxygen = data[2]
        else:
            oxygen = green_fraction * data[1] + blue_fraction * data[2]
        planes = [(data[0], {"R": 1.0}), (oxygen, {"G": green_fraction, "B": blue_fraction})]

    parent = Path(destination)
    final = parent / f"iris-channels-{uuid4().hex[:10]}"
    sources = []
    with tempfile.TemporaryDirectory(prefix=".iris-", dir=parent) as temporary:
        output = Path(temporary) / "result"
        output.mkdir()
        (output / ".astroweave-output").touch()
        for name, (plane, terms) in zip(names, planes):
            check_cancel(cancel)
            progress(f"写出单色通道  ·  {name}")
            meta = header.copy()
            if wcs := celestial_wcs(header):
                replace_wcs(meta, wcs)
            for key in ("CTYPE3", "CUNIT3", "CDELT3", "CRVAL3", "CRPIX3", "BAND", "R_BAND", "G_BAND", "B_BAND",
                        "BAYERPAT", "XBAYROFF", "YBAYROFF"):
                meta.pop(key, None)
            meta["COLORTYP"] = "MONO"
            meta["AWPROD"] = "CHANNEL"
            meta["IMAGETYP"] = "EXTRACTED CHANNEL"
            meta["FILTER"] = name
            if original := header.get("FILTER"):
                meta["SRCFILT"] = original
            meta.add_history(f"AstroWeave {mode.upper()} channel extraction: {terms}")
            target = f"{name}.fits"
            write_image(output / target, plane, meta)
            sources.append({"file": target, "band": name, "RGB_weights": terms})
        report = {"source": str(path), "mode": mode, "source_bands": source_bands, "outputs": sources}
        (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        check_cancel(cancel)
        output.rename(final)
    return final, tuple(final / f"{name}.fits" for name in names)
