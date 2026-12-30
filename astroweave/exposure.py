"""Decode real camera images and save individual exposures."""

from dataclasses import dataclass, field
from datetime import datetime
from io import BytesIO
import os
from pathlib import Path
from shutil import disk_usage
import re
from string import Formatter
import warnings

import numpy as np
from astropy.io import fits
from astropy.utils.exceptions import AstropyUserWarning
from astropy.wcs import WCS
import tifffile

DEFAULT_PATTERN = "{date}/{target}/{frame}_{filter}_{exposure}s_{index}"
FORMATS = {"FITS": ".fits", "TIFF": ".tiff"}
ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
PREFIX = "imaging/"
BAYER_PATTERNS = ("RGGB", "BGGR", "GRBG", "GBRG")


def bayer_pattern(value, x=0, y=0):
    pattern = str(value).strip().upper()
    if pattern not in BAYER_PATTERNS:
        return ""
    try:
        x, y = int(x), int(y)
    except (ValueError, TypeError):
        x = y = 0
    return "".join(pattern[((row + y) % 2) * 2 + (col + x) % 2]
                   for row in range(2) for col in range(2))


def bayer_rgb(pixels, pattern, stride=1):
    """Average the two green sites in each Bayer cell for a compact RGB preview."""
    height, width = (dimension // 2 * 2 for dimension in pixels.shape)
    hop = stride * 2
    planes = {}
    for index, channel in enumerate(pattern):
        row, col = divmod(index, 2)
        values = pixels[row:height:hop, col:width:hop].astype(np.float32)
        planes[channel] = (planes[channel] + values) * .5 if channel in planes else values
    return np.stack([planes[channel] for channel in "RGB"])


def filename_preview(values, filter_name, clock, index=1):
    def safe_text(text, fallback):
        return ILLEGAL_CHARS.sub("_", text).strip(" .") or fallback

    tokens = {
        "date": clock.strftime("%Y-%m-%d"), "time": clock.strftime("%H-%M-%S"),
        "target": safe_text(values["target"], "未命名目标"), "frame": values["frame"],
        "filter": safe_text(filter_name, "无滤镜"), "exposure": f"{values['exposure']:g}",
        "gain": str(values["gain"]), "offset": str(values["offset"]),
        "binning": values["binning"], "index": f"{index:04d}",
    }
    pattern = values["pattern"].replace("\\", "/")
    for _, name, spec, conversion in Formatter().parse(pattern):
        if name is not None and (name not in tokens or spec or conversion):
            raise ValueError("命名模板含有未知或不支持的占位符")
    parts = pattern.format_map(tokens).split("/")
    if any(not part or part in (".", "..") or ILLEGAL_CHARS.search(part) or part != part.rstrip(" .")
           or part.split(".", 1)[0].upper() in RESERVED_NAMES for part in parts):
        raise ValueError("请使用有效的相对路径与文件名")
    extension = FORMATS[values["format"]]
    leaf = parts[-1]
    if not leaf.casefold().endswith(extension):
        parts[-1] += extension
    return str(Path(*parts))


@dataclass
class CameraFrame:
    pixels: np.ndarray
    preview: np.ndarray
    histogram: np.ndarray
    statistics: tuple
    bitpix: int
    header: fits.Header = field(default_factory=fits.Header)
    wcs: WCS | None = None
    bayer: str = ""
    notice: str = ""
    wheel_slot: int | None = None
    wheel_filter: str = ""

    def channels_at(self, x, y):
        if self.pixels.ndim == 3:
            return zip(("R", "G", "B"), self.pixels[:, y, x])
        if not self.bayer:
            return [("灰度", self.pixels[y, x])]

        def color_at(column, row):
            return self.bayer[(row % 2) * 2 + (column % 2)]

        native = color_at(x, y)
        height, width = self.pixels.shape
        nearby = {channel: [] for channel in "RGB"}
        for row in range(max(0, y - 1), min(height, y + 2)):
            for column in range(max(0, x - 1), min(width, x + 2)):
                nearby[color_at(column, row)].append(float(self.pixels[row, column]))
        return [(channel, self.pixels[y, x]) if channel == native else
                (channel + "*", np.mean(nearby[channel]) if nearby[channel] else float("nan"))
                for channel in "RGB"]


def celestial_wcs(header):
    if not str(header.get("CTYPE1", "")).upper().startswith(("RA--", "DEC-")):
        return None
    try:
        # The third FITS axis is a color or singleton plane. SIP applies
        # only to the two detector axes, even on RGB image cubes.
        wcs = WCS(header, naxis=2).celestial
        return wcs if wcs.has_celestial else None
    except (KeyError, ValueError):
        return None


def decode_frame(payload, stretch="自动", *, bayer="", debayer=True):
    # Validate on-disk checksums before Astropy scales unsigned camera pixels.
    # Cameras without CHECKSUM/DATASUM remain supported.
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings("error", message="File may have been truncated", category=AstropyUserWarning)
            warnings.filterwarnings("error", message="(Checksum|Datasum) verification failed",
                                    category=AstropyUserWarning)
            with fits.open(BytesIO(payload), memmap=False, checksum=True) as hdus:
                for hdu in hdus:
                    if hdu.is_image and hdu.header.get("NAXIS") in (2, 3) and hdu.data is not None:
                        pixels = np.asarray(hdu.data)
                        header = hdu.header.copy()
                        break
                else:
                    raise ValueError("FITS 图像中没有可显示的图像数据")
    except AstropyUserWarning as error:
        raise ValueError(f"FITS 数据不完整或校验失败 · {error}") from error
    except (KeyError, IndexError, TypeError, OverflowError) as error:
        raise ValueError(f"无法读取 FITS 头或像素格式 · {error}") from error
    if pixels.ndim == 3 and pixels.shape[0] == 1:
        pixels = pixels[0]
    return prepare_frame(pixels, stretch, header, bayer=bayer, debayer=debayer)


def prepare_frame(pixels, stretch="自动", header=None, *, bayer="", debayer=True):
    if (pixels.ndim not in (2, 3) or (pixels.ndim == 3 and pixels.shape[0] != 3)
            or min(pixels.shape[-2:]) < 1):
        raise ValueError("目前支持单平面或三通道 FITS 图像")
    header = fits.Header() if header is None else header
    bitpix = abs(int(header.get("BITPIX", pixels.dtype.itemsize * 8)))
    height, width = pixels.shape[-2:]
    stride = max(1, (max(height, width) + 1399) // 1400)
    pattern = ""
    if debayer and pixels.ndim == 2 and min(height, width) >= 2:
        pattern = bayer_pattern(header.get("BAYERPAT"), header.get("XBAYROFF", 0),
                                header.get("YBAYROFF", 0)) or bayer
    if pattern and stride % 2 == 0:
        stride += 1
    sampled = pixels[..., ::stride, ::stride].astype(np.float32)
    finite = sampled[np.isfinite(sampled)]
    if not finite.size:
        raise ValueError("图像没有有效像素")
    minimum, maximum = float(np.min(finite)), float(np.max(finite))
    low, high = (minimum, maximum) if stretch == "线性" else np.percentile(finite, (1, 99.8))
    digital = np.iinfo(pixels.dtype) if pixels.dtype.kind in "ui" else None
    notice = "相机返回 JPEG，像素已在机身处理" if header.get("SRCFMT") in ("JPG", "JPEG") else ""
    if digital and np.count_nonzero(finite >= digital.max * .99) >= finite.size * .99:
        notice = "画面接近全幅饱和，请缩短曝光或降低增益"
    if high <= low:
        low, high = minimum, maximum
    histogram_low, histogram_high = minimum, maximum
    if minimum == maximum:
        notice = notice or "画面没有可拉伸的明暗差"
        if digital:
            low, high = float(digital.min), float(digital.max)
            histogram_low, histogram_high = low, high
        else:
            # Float images have no fixed digital range. Place a flat signal in the middle.
            radius = max(1.0, abs(minimum) * .01)
            low = histogram_low = minimum - radius
            high = histogram_high = maximum + radius
    median = float(np.median(finite))
    display = bayer_rgb(pixels, pattern, (stride + 1) // 2) if pattern else sampled
    normalized = np.clip((display - low) / max(float(high-low), 1e-6), 0, 1)
    if stretch == "反双曲正弦":
        normalized = np.arcsinh(normalized / .08) / np.arcsinh(1 / .08)
    shown = 255 * normalized
    shown = np.nan_to_num(shown).astype(np.uint8)
    if shown.ndim == 3:
        shown = np.moveaxis(shown, 0, -1)
    shown = np.ascontiguousarray(shown[::-1])
    bins = np.histogram(finite, 96, range=(histogram_low, histogram_high))[0]
    stats = (f"{width} × {height} px", str(bitpix), f"{np.mean(finite, dtype=np.float64):.2f}",
             f"{median:.2f}", f"{np.std(finite, dtype=np.float64):.2f}",
             f"{np.median(np.abs(finite-median)):.2f}", f"{minimum:.2f}", f"{maximum:.2f}")
    return CameraFrame(pixels, shown, bins, stats, bitpix, header, celestial_wcs(header), pattern, notice)


def available_space(directory):
    path = Path(directory)
    parent = next((p for p in (path, *path.parents) if p.exists()), None)
    if parent is None or not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
        raise ValueError(f"无法写入图像保存目录 · {directory}")
    return disk_usage(parent).free


def output_path(options, exposure, filter_name, index):
    directory = Path(options["directory"]).expanduser().resolve()
    relative = filename_preview({**options, **exposure}, filter_name, datetime.now(), index)
    destination = directory / relative
    parent = destination.parent.resolve()
    if not parent.is_relative_to(directory):
        raise ValueError("输出目录越出了拍摄保存目录")
    return destination


def save_frame(payload, frame, options, exposure, filter_name, index):
    destination = output_path(options, exposure, filter_name, index)
    destination.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(10000):
        path = destination if not attempt else destination.with_stem(f"{destination.stem}_{attempt+1:04d}")
        try:
            stream = path.open("xb")
        except FileExistsError:
            continue
        try:
            with stream:
                if options["format"] == "FITS":
                    stream.write(payload)
                else:
                    pixels = frame.pixels
                    color = pixels.ndim == 3
                    if color:
                        pixels = np.moveaxis(pixels, 0, -1)
                    tifffile.imwrite(stream, pixels[::-1], photometric="rgb" if color else "minisblack")
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path
    raise ValueError("输出目录中已有过多同名图像")
