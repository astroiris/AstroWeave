"""Calibrate FITS exposures, build masters, and optionally stack the lights."""

from collections import defaultdict
import csv
from hashlib import sha256
from dataclasses import dataclass
import json
from pathlib import Path
import re
from statistics import mean
import tempfile
from uuid import uuid4
import warnings

import numpy as np

from .demosaic import bayer_sites, identify_bayer, reconstruct
from .fitsio import clear_wcs, image_header, intensity, number, read_image, superpixel_header, write_image
from .frames import find_band, is_fits
from .quality import align, measure, sky_stats

COMBINATIONS = {"mean": "平均", "median": "中位数", "sigma": "σ 剔除平均"}
WEIGHTS = {
    "uniform": "等权",
    "night": "每晚平均 FWHM",
    "fwhm": "逐帧 FWHM",
    "noise": "背景噪声逆方差",
    "exposure": "曝光时间",
}
NORMALIZATIONS = {
    "none": "原始强度（同曝光）",
    "background": "背景匹配（同曝光）",
    "rate": "曝光率 + 背景匹配",
}
CAMERA_KEYS = (
    ("INSTRUME", "CAMERA"), ("GAIN",), ("EGAIN",), ("ISO",), ("OFFSET", "BLKLEVEL"),
    ("XBINNING", "XBIN"), ("YBINNING", "YBIN"), ("XORGSUBF",), ("YORGSUBF",),
    ("READMODE",),
)


@dataclass(frozen=True)
class ReductionOptions:
    calibrators: tuple[str, ...]
    master_methods: dict[str, str]
    debayer: bool | None
    pattern: str | None
    demosaic: str
    stack: bool
    light_method: str
    weight: str
    normalization: str
    sigma: float
    across_nights: bool = False


class ReductionCancelled(ValueError):
    pass


def check_cancel(cancel):
    if cancel.is_set():
        raise ReductionCancelled("已取消。")


def combine(files, output, method, sigma=3, weights=None, cancel=None):
    """Block-wise combination with per-pixel masks and weight renormalization."""
    first = np.load(files[0], mmap_mode="r")
    shape = first.shape
    del first
    if len(files) == 1:
        return np.load(files[0], mmap_mode="r")
    width = shape[-1]
    channels = shape[0] if len(shape) == 3 else 1
    step = max(1, min(256, (24 * 1024**2) // (len(files) * channels * width * 4)))
    result = np.lib.format.open_memmap(output, mode="w+", dtype=np.float32, shape=shape)
    weights = np.ones(len(files), dtype=float) if weights is None else np.asarray(weights, dtype=float)
    weights = weights.reshape((-1,) + (1,) * len(shape))
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="All-NaN slice encountered", category=RuntimeWarning)
        for start in range(0, shape[-2], step):
            if cancel is not None:
                check_cancel(cancel)
            end = min(start + step, shape[-2])
            batch = np.empty((len(files), *shape[:-2], end - start, width), dtype=np.float32)
            for index, filename in enumerate(files):
                batch[index] = np.load(filename, mmap_mode="r")[..., start:end, :]
            valid = np.isfinite(batch)
            batch[~valid] = np.nan
            if method == "median":
                result[..., start:end, :] = np.nanmedian(batch, axis=0)
                continue
            if method == "sigma" and len(files) >= 5:
                center = np.nanmedian(batch, axis=0)
                deviation = np.abs(batch - center)
                spread = 1.4826 * np.nanmedian(deviation, axis=0)
                tolerance = np.maximum(sigma * spread, np.abs(center) * 1e-6 + 1e-7)
                valid &= (deviation <= tolerance) | (valid.sum(axis=0) < 5)
            total = np.sum(valid * weights, axis=0)
            summed = np.sum(np.where(valid, batch, 0) * weights, axis=0)
            out = result[..., start:end, :]
            out.fill(np.nan)
            np.divide(summed, total, out=out, where=total > 0)
    result.flush()
    return result


def normalized_flat(pixels, pattern):
    corrected = np.array(pixels, dtype=np.float32, copy=True)
    if corrected.ndim == 3:
        segments = list(corrected)
    elif pattern:
        segments = [corrected[y::2, x::2] for sites in bayer_sites(pattern).values() for y, x in sites]
    else:
        segments = [corrected]
    for segment in segments:
        valid = np.isfinite(segment) & (segment > 0)
        if np.count_nonzero(valid) < .75 * segment.size:
            raise ValueError("平场超过 25% 的像素没有正的有效响应，请核对曝光和校准帧。")
        segment /= np.median(segment[valid])
        segment[~valid] = np.nan
    return corrected


def value(header, keys):
    for key in keys:
        candidate = header.get(key)
        if candidate is None or not str(candidate).strip():
            continue
        numeric = number(header, key)
        return numeric if numeric is not None else str(candidate).strip().casefold()
    return None


def geometry(header):
    return tuple(header.get(f"NAXIS{i}") for i in range(1, header.get("NAXIS", 0) + 1))


def exposure(header):
    return number(header, "EXPTIME", "EXPOSURE")


def temperature(header):
    return number(header, "CCD-TEMP", "SENSORT", "CCDTEMP")


def agrees(a, b):
    return a is None or b is None or a == b


def same_exposure(a, b):
    return a is not None and b is not None and abs(a - b) <= max(.01, .005 * max(a, b))


def compatible(candidate, reference):
    cfa, color = identify_bayer(candidate)
    ref_cfa, ref_color = identify_bayer(reference)
    if color == "rgb" or ref_color == "rgb":
        if color != ref_color:
            return False
    return geometry(candidate) == geometry(reference) and agrees(cfa, ref_cfa) and all(
        agrees(value(candidate, keys), value(reference, keys)) for keys in CAMERA_KEYS)


def for_stack(headers, normalization):
    reference = headers[0]
    for h in headers[1:]:
        if not compatible(h, reference):
            raise ValueError("亮场相机参数或尺寸不同。请在素材中选取同一套设备的亮场叠加。")
    for keys in (*CAMERA_KEYS, ("OBJECT",)):
        known = {item for h in headers if (item := value(h, keys)) is not None}
        if len(known) > 1:
            raise ValueError(f"亮场的 {keys[0]} 不一致。请分别叠加不同目标、滤镜或相机参数。")
    exps = [exposure(h) for h in headers]
    if normalization == "rate":
        if any(item is None or item <= 0 for item in exps):
            raise ValueError("曝光率归一需要每张亮场有正数 EXPTIME，或改用同曝光归一方式。")
    elif any(item is not None for item in exps):
        if not all(same_exposure(item, exps[0]) for item in exps):
            raise ValueError("亮场曝光时间不同或部分缺失，请补齐 FITS 曝光信息或分组叠加。不同曝光可选「曝光率 + 背景匹配」。")


def light_weights(records, method):
    if method == "uniform":
        derived = [1.0] * len(records)
    elif method == "night":
        nights = defaultdict(list)
        for item in records:
            if item["night"] is None or item["fwhm_px"] is None:
                raise ValueError("按夜 FWHM 加权需要每张亮场都有拍摄日和足够星点。请补齐日期或选其他权重。")
            nights[item["night"]].append(item["fwhm_px"])
        totals = {night: 1 / mean(widths)**2 / len(widths) for night, widths in nights.items()}
        derived = [totals[item["night"]] for item in records]
    else:
        key = {"fwhm": "fwhm_px", "noise": "noise", "exposure": "exposure_s"}[method]
        values = [item[key] for item in records]
        if any(item is None or item <= 0 for item in values):
            raise ValueError(f"部分亮场缺少「{WEIGHTS[method]}」所需的有效值，请改选权重或剔除相关帧。")
        derived = values if method == "exposure" else [1 / item**2 for item in values]
    return np.asarray(derived) / sum(derived)


class Masters:
    def __init__(self, data, options, output, scratch, cancel, messages):
        self.data = data
        self.options = options
        self.output = output
        self.scratch = scratch
        self.cancel = cancel
        self.messages = messages
        self.cache = {}
        self.details = []
        self.warned = set()

    def match(self, frame, header, kind):
        candidates = [(f, h) for f, h in self.data[kind] if compatible(h, header)]
        if kind == "Dark":
            reference = exposure(header)
            temp = temperature(header)
            candidates = [(f, h) for f, h in candidates
                          if same_exposure(reference, exposure(h))
                          and (temp is None or temperature(h) is None or abs(temp - temperature(h)) <= 2)]
        elif kind == "Flat":
            band = find_band(frame.path, header)
            candidates = [(f, h) for f, h in candidates
                          if agrees(band.casefold() if band else None,
                                    name.casefold() if (name := find_band(f.path, h)) else None)]
            by_band = [(f, h) for f, h in candidates
                       if band and (name := find_band(f.path, h)) and name.casefold() == band.casefold()]
            if by_band:
                candidates = by_band
            if frame.night:
                local = [(f, h) for f, h in candidates if f.night == frame.night]
                if local:
                    candidates = local
        if kind == "Flat" and len({name.casefold() for f, h in candidates if (name := find_band(f.path, h))}) > 1:
            raise ValueError(f"{frame.path.name} 的平场波段不唯一，请填写亮场 FILTER 或使用波段目录。")
        for aliases in CAMERA_KEYS:
            if len({v for _, h in candidates if (v := value(h, aliases)) is not None}) > 1:
                raise ValueError(f"{frame.path.name} 匹配到不同的 {aliases[0]} 主校准来源，请按拍摄设置分组。")
        if kind == "Dark" and len(temps := [t for _, h in candidates if (t := temperature(h)) is not None]) > 1:
            if max(temps) - min(temps) > 2:
                # Keep only the closest known-temperature set.
                if temp is None:
                    raise ValueError(f"{frame.path.name} 缺少温度，暗场有不同温度组。")
                selected = min(temps, key=lambda reading: abs(reading - temp))
                candidates = [(f, h) for f, h in candidates if temperature(h) is not None
                              and abs(temperature(h) - selected) <= 1]
        return candidates

    def warn(self, note):
        if note not in self.warned:
            self.warned.add(note)
            self.messages.append(note)

    def get(self, frame, header, kind, required=True):
        candidates = self.match(frame, header, kind)
        if not candidates:
            if required:
                details = "。暗场需要匹配曝光；有温度时还要匹配温度" if kind == "Dark" else ""
                raise ValueError(f"{frame.path.name} 找不到匹配的 {kind} 素材{details}。")
            return None

        key = (kind, tuple(f.path for f, _ in candidates), identify_bayer(header)[0] if kind == "Flat" else None)
        if key in self.cache:
            return np.load(self.cache[key], mmap_mode="r")
        if kind == "Dark" and (temperature(header) is None or any(temperature(h) is None for _, h in candidates)):
            self.warn("部分暗场缺少温度记录，匹配使用可用的尺寸、设备参数和曝光，请核对实际温度。")
        method = self.options.master_methods[kind]
        if method == "sigma" and len(candidates) < 5:
            self.warn(f"{kind} 有一组少于五张，σ 剔除平均按普通平均执行。")
        files = []
        used_pattern, _ = identify_bayer(header)
        if kind == "Flat" and not used_pattern and self.options.debayer is not False:
            used_pattern = self.options.pattern
        with tempfile.TemporaryDirectory(dir=self.scratch) as temporary:
            work = Path(temporary)
            for index, (source, info) in enumerate(candidates):
                check_cancel(self.cancel)
                pixels, _ = read_image(source.path)
                if kind == "Flat":
                    correction = self.get(source, info, "Dark", required=False) if "Dark" in self.options.calibrators else None
                    if correction is None and "Bias" in self.options.calibrators:
                        correction = self.get(source, info, "Bias")
                    if correction is None:
                        self.warn("部分平场没有可用的匹配暗场或偏置场，按原始平场归一。")
                    else:
                        pixels -= correction
                    pixels = normalized_flat(pixels, used_pattern or identify_bayer(info)[0])
                target = work / f"{index:05d}.npy"
                np.save(target, pixels)
                files.append(target)
            name = f"master-{kind.casefold()}-{len(self.details) + 1:03d}"
            master = combine(files, work / "combined.npy", method, self.options.sigma, cancel=self.cancel)
            destination = self.scratch / f"{name}.npy"
            if kind == "Flat":
                master = normalized_flat(master, used_pattern)
            np.save(destination, master)
            # Close memory maps before removing temporaries on Windows.
            del master
        self.cache[key] = destination
        master_header = candidates[0][1].copy()
        clear_wcs(master_header)
        master_header["AWPROD"] = "MASTER"
        master_header["IMAGETYP"] = f"MASTER {kind.upper()}"
        master_header["NCOMBINE"] = len(candidates)
        master_header["OBJECT"] = f"Master {kind}"
        if kind == "Flat":
            master_header["BUNIT"] = "relative"
        master_header.add_history(f"AstroWeave {method} master from {len(candidates)} input frames.")
        out = self.output / f"{name}.fits"
        write_image(out, np.load(destination, mmap_mode="r"), master_header)
        self.details.append({"file": f"masters/{out.name}", "method": method, "sources": [str(f.path) for f, _ in candidates]})
        return np.load(destination, mmap_mode="r")


def calibrate_light(frame, header, masters, options):
    pixels, _ = read_image(frame.path)
    if "Dark" in options.calibrators:
        pixels -= masters.get(frame, header, "Dark")
    elif "Bias" in options.calibrators:
        pixels -= masters.get(frame, header, "Bias")
    if "Flat" in options.calibrators:
        pixels /= masters.get(frame, header, "Flat")

    pattern, mode = identify_bayer(header)
    if options.debayer is not False and mode != "rgb" and options.pattern:
        pattern = options.pattern
    if options.debayer is not False and mode == "unknown-color" and not pattern:
        raise ValueError(f"{frame.path.name} 缺少可识别的拜耳阵列，请手动选阵列或关闭解拜尔。")
    if options.debayer is True and not pattern and mode != "rgb":
        raise ValueError(f"{frame.path.name} 未声明拜耳阵列，请选择手动阵列或关闭解拜尔。")
    header = header.copy()
    header["AWPROD"] = "CALIB"
    header["IMAGETYP"] = "CALIBRATED LIGHT"
    header.add_history("AstroWeave: raw matching dark contains bias; it is subtracted only once.")
    if pattern and options.debayer is not False:
        pixels = reconstruct(pixels, pattern, options.demosaic)
        if options.demosaic == "superpixel":
            superpixel_header(header)
        for key in ("BAYERPAT", "XBAYROFF", "YBAYROFF"):
            header.pop(key, None)
        header["COLORTYP"] = "RGB"
        header.add_history(f"AstroWeave Bayer {pattern} reconstructed using {options.demosaic}.")
        pattern = None
    return pixels, header, pattern or (mode == "unknown-color" and options.debayer is False)


def path_band(band):
    if not band:
        return "unlabeled"
    safe = re.sub(r"[^\w.+-]", "_", band).strip(". ")[:42]
    reserved = {"unlabeled", "con", "prn", "aux", "nul"}
    reserved.update(f"{prefix}{number}" for prefix in ("com", "lpt") for number in range(1, 10))
    if safe == band and safe.split(".", 1)[0].casefold() not in reserved:
        return safe
    return f"{safe or 'band'}-{sha256(band.encode()).hexdigest()[:8]}"


def stack_group(indexes, files, records, qualities, target, scratch, options, cancel, progress, weight_key):
    if len(indexes) == 1:
        index = indexes[0]
        pixels, header = read_image(files[index][0])
        if options.normalization == "rate":
            exp = records[index]["exposure_s"]
            if not exp or exp <= 0:
                raise ValueError("曝光率归一需要正数 EXPTIME。")
            pixels /= exp
        records[index][weight_key] = 1.0 if options.light_method != "median" else None
        write_stack(target, pixels, header, indexes, records, options)
        return

    reference = max(indexes, key=lambda index: len(qualities[index].stars))
    method = options.weight if options.light_method != "median" else "uniform"
    if weight_key == "daily_weight" and method == "night":
        method = "uniform"
    group_weights = dict(zip(indexes, light_weights([records[i] for i in indexes], method)))
    order = [reference] + [i for i in indexes if i != reference]
    aligned = []
    with tempfile.TemporaryDirectory(dir=scratch) as group_work:
        work = Path(group_work)
        for index in order:
            check_cancel(cancel)
            pixels, header = read_image(files[index][0])
            if index == reference:
                reference_shape = pixels.shape
            elif pixels.shape != reference_shape:
                raise ValueError("部分亮场解拜尔后的通道数或尺寸不一致，请分别叠加。")
            if options.normalization != "none":
                if options.normalization == "rate":
                    pixels /= records[index]["exposure_s"]
                planes = [pixels] if pixels.ndim == 2 else pixels
                medians = [sky_stats(plane)[0] for plane in planes]
                if index == reference:
                    backgrounds = medians
                else:
                    for plane, base, source in zip(planes, backgrounds, medians):
                        plane += base - source
            if index != reference:
                progress(f"匹配星点  ·  {Path(records[index]['input']).name}")
                pixels = align(pixels, qualities[index].stars, qualities[reference].stars, Path(records[index]["input"]).name)
            saved = work / f"aligned-{index:04d}.npy"
            np.save(saved, pixels)
            aligned.append(saved)
            records[index][weight_key] = float(group_weights[index]) if options.light_method != "median" else None
        del pixels
        progress(f"叠加亮场  ·  {target.parent.name}")
        output = combine(aligned, work / "stack.npy", options.light_method, options.sigma,
                         [group_weights[i] for i in order], cancel)
        write_stack(target, output, files[reference][1], indexes, records, options)
        del output


def write_stack(target, pixels, header, indexes, records, options):
    stack_header = header.copy()
    stack_header["AWPROD"] = "STACK"
    stack_header["IMAGETYP"] = "STACKED LIGHT"
    stack_header["NCOMBINE"] = len(indexes)
    exposure_times = [records[i]["exposure_s"] for i in indexes]
    if all(t is not None for t in exposure_times):
        stack_header["TOTEXP"] = (sum(exposure_times), "Total input exposure in seconds")
    stack_header.pop("AWNIGHT", None)
    dates = {records[i]["night"] for i in indexes}
    if len(dates) == 1 and (night := next(iter(dates))):
        stack_header["AWNIGHT"] = night
    for key in ("EXPTIME", "EXPOSURE", "DATE-OBS"):
        stack_header.pop(key, None)
    if options.normalization == "rate":
        stack_header["BUNIT"] = f"{stack_header.get('BUNIT', 'ADU')}/s"
    stack_header.add_history(f"AstroWeave {options.light_method} stack, normalization {options.normalization}.")
    target.parent.mkdir(parents=True, exist_ok=True)
    write_image(target, pixels, stack_header)


def reduce(lights, frames, destination, options, cancel, progress):
    lights = [frame for frame in lights if is_fits(frame.path)]
    if not lights:
        raise ValueError("请先导入可校准的 FITS 亮场。")
    if options.across_nights and not options.stack:
        raise ValueError("跨夜叠加需要启用每日叠加。")
    destination = Path(destination)
    data = defaultdict(list)
    for frame in frames:
        check_cancel(cancel)
        if frame.kind in options.calibrators and is_fits(frame.path):
            data[frame.kind].append((frame, image_header(frame.path)))
    headers, bands, daily, by_band = [], [], defaultdict(list), defaultdict(list)
    known_case = {}
    for index, frame in enumerate(lights):
        check_cancel(cancel)
        header = image_header(frame.path)
        band = find_band(frame.path, header)
        if band:
            band = known_case.setdefault(band.casefold(), band)
        headers.append(header)
        bands.append(band)
        daily[frame.night, band].append(index)
        by_band[band].append(index)
    across = {band: indexes for band, indexes in by_band.items()
              if options.across_nights and len({lights[i].night for i in indexes}) > 1}
    if options.stack:
        for indexes in (*daily.values(), *across.values()):
            if len(indexes) > 1:
                for_stack([headers[i] for i in indexes], options.normalization)
    if options.across_nights and not across:
        raise ValueError("跨夜叠加需要同一波段至少有两个拍摄日。")

    final = destination / f"iris-calibration-{uuid4().hex[:10]}"
    notes, products = [], []
    with tempfile.TemporaryDirectory(prefix=".iris-", dir=destination) as temporary:
        work = Path(temporary)
        output, scratch = work / "results", work / "scratch"
        (output / "masters").mkdir(parents=True)
        scratch.mkdir()
        (output / ".astroweave-output").touch()
        masters = Masters(data, options, output / "masters", scratch, cancel, notes)
        records, calibrated, qualities = [], [], []
        for index, (frame, header, band) in enumerate(zip(lights, headers, bands), 1):
            check_cancel(cancel)
            progress(f"校准亮场 {index}/{len(lights)}  ·  {frame.path.name}")
            pixels, calibrated_header, pattern = calibrate_light(frame, header, masters, options)
            if options.stack and pattern:
                raise ValueError("原始拜耳马赛克无法直接做几何重采样。请启用解拜尔，或关闭叠加以输出校准单张。")
            if band:
                try:
                    calibrated_header["FILTER"] = band
                except ValueError:
                    calibrated_header["FILTER"] = path_band(band).encode("ascii", "replace").decode()
            day = frame.night.isoformat() if frame.night else "undated"
            target = output / "calibrated" / day / path_band(band) / f"calibrated-{index:04d}.fits"
            target.parent.mkdir(parents=True, exist_ok=True)
            write_image(target, pixels, calibrated_header)
            calibrated.append((target, calibrated_header))
            quality = None
            noise = None
            if options.stack:
                quality = measure(intensity(pixels), number(header, "SATURATE", "SATLEVEL"))
                noise = quality.noise
                exp = exposure(header)
                if options.normalization == "rate" and noise is not None and exp and exp > 0:
                    noise /= exp
            qualities.append(quality)
            records.append({"input": str(frame.path), "output": target.relative_to(output).as_posix(),
                            "night": frame.night.isoformat() if frame.night else None, "band": band,
                            "fwhm_px": quality.fwhm if quality else None, "exposure_s": exposure(header),
                            "noise": noise, "daily_weight": None, "combined_weight": None})
        del pixels

        if options.stack:
            if options.light_method == "sigma" and any(1 < len(group) < 5 for group in (*daily.values(), *across.values())):
                notes.append("少于五张的亮场组按加权平均执行。")
            for band, indexes in across.items():
                target = output / "combined" / path_band(band) / "stack-light.fits"
                stack_group(indexes, calibrated, records, qualities, target, scratch, options, cancel, progress, "combined_weight")
                products.append(target.relative_to(output))
            for (night, band), indexes in daily.items():
                target = output / "daily" / (night.isoformat() if night else "undated") / path_band(band) / "stack-light.fits"
                stack_group(indexes, calibrated, records, qualities, target, scratch, options, cancel, progress, "daily_weight")
                products.append(target.relative_to(output))

        with (output / "frame-weights.csv").open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=records[0].keys())
            writer.writeheader()
            writer.writerows(records)
        (output / "report.json").write_text(json.dumps(
            {"masters": masters.details, "notes": notes, "products": [path.as_posix() for path in products],
             "weight_mode": options.weight if options.stack and options.light_method != "median" else None,
             "light_method": options.light_method if options.stack else None,
             "normalization": options.normalization if options.stack else None},
            ensure_ascii=False, indent=2), encoding="utf-8")
        check_cancel(cancel)
        output.rename(final)
    preview = final / (products[0] if products else records[0]["output"])
    return final, preview, tuple(notes)
