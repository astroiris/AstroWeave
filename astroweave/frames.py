"""Inspect files for import without changing the source images."""

import gzip
import os
import re
import zlib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .demosaic import identify_bayer
from .fitsio import image_header

FRAME_TYPES = ("Light", "Dark", "Flat", "Bias")
UNKNOWN = "待分类"
FITS_SUFFIXES = (".fit", ".fits", ".fts", ".fit.gz", ".fits.gz", ".fts.gz")
IMAGE_SUFFIXES = FITS_SUFFIXES + (".tif", ".tiff", ".png", ".jpg", ".jpeg")
FILE_FILTER = "天文图像 (" + " ".join(f"*{suffix}" for suffix in IMAGE_SUFFIXES) + ");;所有文件 (*)"
DATE_PATTERN = re.compile(r"^([12]\d{3})([-_]?)(\d{2})\2(\d{2})(?=$|[Tt _.-])")
ALIASES = {
    "light": "Light", "lights": "Light", "object": "Light", "亮场": "Light", "亮帧": "Light",
    "dark": "Dark", "darks": "Dark", "暗场": "Dark", "暗帧": "Dark",
    "flat": "Flat", "flats": "Flat", "平场": "Flat", "平帧": "Flat",
    "bias": "Bias", "biases": "Bias", "offset": "Bias", "zero": "Bias",
    "偏置": "Bias", "偏置帧": "Bias", "偏压": "Bias",
}


@dataclass(frozen=True)
class Frame:
    path: Path
    kind: str = UNKNOWN
    night: date | None = None
    bayer: str | None = None
    color: str = "mono"
    band: str | None = None
    generated: bool = False


@dataclass
class ImportResult:
    frames: list[Frame]
    duplicates: int = 0
    skipped: int = 0


def is_fits(path: Path) -> bool:
    return path.name.casefold().endswith(FITS_SUFFIXES)


def parse_date(text: str) -> date | None:
    match = DATE_PATTERN.match(text.strip())
    if not match:
        return None
    year, _, month, day = match.groups()
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def frame_kind(text: str, filename=False) -> str | None:
    words = re.findall(r"[a-z]+|[\u4e00-\u9fff]+", text.casefold())
    if any(word in {"darkflat", "darkflats", "flatdark", "flatdarks", "暗平场", "平场暗帧"} for word in words):
        return UNKNOWN
    if not filename:
        key = " ".join(word for word in words if word not in {"frame", "frames"})
        if key in {"dark flat", "flat dark", "dark flats", "flat darks"}:
            return UNKNOWN
        return ALIASES.get(key)
    found = {ALIASES[word] for word in words if word in ALIASES}
    if len(found) > 1:
        return UNKNOWN
    return next(iter(found), None)


def fits_header(path: Path) -> dict[str, str]:
    """Read up to 256 FITS header blocks from the primary HDU."""
    fields = {}
    opener = gzip.open if path.suffix.casefold() == ".gz" else open
    try:
        with opener(path, "rb") as stream:
            for index in range(256):
                block = stream.read(2880)
                if len(block) != 2880 or (index == 0 and not block.startswith(b"SIMPLE  =")):
                    return {}
                for offset in range(0, 2880, 80):
                    card = block[offset:offset + 80].decode("ascii", errors="replace")
                    keyword = card[:8].strip()
                    if keyword == "END":
                        return fields
                    if keyword in {
                        "DATE-OBS", "IMAGETYP", "FRAME", "FRAMETYP", "BAYERPAT", "COLORTYP",
                        "NAXIS", "NAXIS3", "XBAYROFF", "YBAYROFF", "FILTER", "BAND", "AWPROD",
                    } and card[8] == "=":
                        value = card[10:].lstrip()
                        fields[keyword] = value.split("'")[1].strip() if value.startswith("'") else value.split("/")[0].strip()
    except (OSError, EOFError, zlib.error):
        pass
    return {}


def inspect(path: Path, folders: tuple[str, ...], override: str | None) -> Frame:
    header = fits_header(path) if is_fits(path) else {}
    if header.get("NAXIS") == "0":
        try:
            header = image_header(path)
        except (OSError, ValueError):
            pass
    night = next((found for name in folders if (found := parse_date(name))), None)
    night = night or parse_date(str(header.get("DATE-OBS", ""))) or parse_date(path.name)
    kind = override or next((found for name in folders if (found := frame_kind(name))), None)
    if not kind:
        kind = next((found for key in ("IMAGETYP", "FRAMETYP", "FRAME") if (found := frame_kind(str(header.get(key, ""))))), None)
    kind = kind or frame_kind(path.stem, filename=True) or UNKNOWN
    pattern, color = identify_bayer(header)
    return Frame(path, kind, night, pattern, color, find_band(path, header), bool(header.get("AWPROD")))


def scan(paths, root=None, override=None, existing=()) -> ImportResult:
    result = ImportResult([])
    seen = set(existing)

    def failed(_error):
        result.skipped += 1

    def register(candidate, folders):
        if not candidate.name.casefold().endswith(IMAGE_SUFFIXES):
            return
        try:
            path = candidate.resolve(strict=True)
            if root is not None and not path.is_relative_to(root):
                result.skipped += 1
                return
            if not path.is_file():
                result.skipped += 1
                return
        except (OSError, RuntimeError):
            result.skipped += 1
            return
        if path in seen:
            result.duplicates += 1
            return
        seen.add(path)
        frame = inspect(path, folders, override)
        if root is None or not frame.generated:
            result.frames.append(frame)

    if root is None:
        for filename in paths:
            candidate = Path(filename)
            register(candidate, tuple(part.name for part in candidate.parents))
        return result

    try:
        root = Path(root).resolve(strict=True)
    except (OSError, RuntimeError):
        result.skipped += 1
        return result
    for directory, subdirectories, files in os.walk(root, onerror=failed):
        parent = Path(directory)
        if ".astroweave-output" in files or parent.name.startswith((".iris-", ".astroweave-solve-")):
            subdirectories.clear()
            continue
        subdirectories.sort(key=str.casefold)
        folders = tuple(reversed(parent.relative_to(root).parts)) + (root.name,)
        for filename in sorted(files, key=str.casefold):
            register(parent / filename, folders)
    return result


BAND_NAMES = {
    "r": "R", "red": "R", "g": "G", "green": "G", "b": "B", "blue": "B",
    "l": "L", "lum": "L", "luminance": "L", "ha": "Ha", "halpha": "Ha", "hα": "Ha",
    "oiii": "OIII", "oii": "OII", "sii": "SII", "hb": "Hb", "hbeta": "Hb",
    "ho": "HO", "so": "SO", "sho": "SHO", "hoo": "HOO", "soo": "SOO",
}


def normalized_band(value):
    return BAND_NAMES.get(re.sub(r"[^\wα]", "", str(value).casefold()).replace("_", ""))


def find_band(path, header):
    """Preserve vendor filter labels; recognize standard names in folders as fallback."""
    for key in ("FILTER", "BAND"):
        value = str(header.get(key, "")).strip()
        if value.casefold() not in {"", "none", "unknown", "n/a"}:
            return normalized_band(value) or value
    for directory in path.parents:
        if band := normalized_band(directory.name):
            return band
    match = re.match(r"^([a-zA-Z]+)[_ -]", path.name)
    return normalized_band(match[1]) if match else None
