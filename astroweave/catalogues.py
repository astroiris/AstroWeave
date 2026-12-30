"""User-installed sky data. Loading the atlas never connects to a server."""

from bisect import bisect_left
from collections import Counter
import csv
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from functools import lru_cache
from hashlib import sha256
from http.client import IncompleteRead
from io import StringIO
import math
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from time import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

import numpy as np

from . import portable_settings
from .indi import check_cancel


@dataclass(frozen=True)
class Source:
    title: str
    detail: str
    url: str
    limit: int
    digest: str
    credit: str


# Fixed public requests only. No target, time, site or equipment data leaves this computer.
GAIA_ROWS = 62723
GAIA_QUERY = ("SELECT TOP 100000 source_id,ra,dec,phot_g_mean_mag "
              "FROM gaiadr3.gaia_source WHERE phot_g_mean_mag<=8")
SOURCES = {
    "nebulae": Source(
        "星云与星团", "Sh2、Barnard、LDN、LBN、vdB、RCW、Cr、Mel、Caldwell · 约 11.7 MB",
        "https://raw.githubusercontent.com/Stellarium/stellarium/"
        "9ca023a97f344975e1faa96f91b20a4c18a7c02b/nebulae/default/catalog.txt", 12_000_000,
        "38a7c8c19b07bb3b2a659769acf4e5611a261732727d8e541c52ce691ab607aa",
        "Stellarium DSO 3.23 · GitHub"),
    "ic": Source(
        "IC 深空天体", "含 IC 子编号，补充 NGC 天体的类型和角尺寸 · 约 3.9 MB",
        "https://raw.githubusercontent.com/mattiaverga/OpenNGC/"
        "d839b002484f4de9b3c3ead060df2bf12bc1e072/database_files/NGC.csv", 4_100_000,
        "e78523ee0cf278d6e6baa74ea967b2e128f5a4567912d7be56620f860b93f63c",
        "OpenNGC · Mattia Verga 等 · CC BY-SA 4.0 · GitHub"),
    "gaia": Source(
        "Gaia DR3 亮星", "仅 G ≤ 8 的 62,723 颗恒星，历元 J2016.0 · 约 4.2 MB",
        "https://gea.esac.esa.int/tap-server/tap/sync?" + urlencode(
            dict(REQUEST="doQuery", LANG="ADQL", FORMAT="csv", MAXREC=100000, QUERY=GAIA_QUERY)), 6_000_000,
        "4101d22cfa9489c6b6af8ba66e49224494b0b5a537d84fd0690586606875a3e0",
        "ESA Gaia / DPAC · Gaia Archive"),
}


def directory():
    portable = portable_settings()
    if portable:
        return portable.parent / "catalogues"
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local"
    else:
        local = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    return Path(local) / "astroweave" / "catalogues"


def data_path(key):
    if key not in SOURCES:
        raise ValueError("未知星表")
    return directory() / (key + ".data")


def signature():
    files = []
    for key in SOURCES:
        path = data_path(key)
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        except OSError:
            files.append((key, path, 0, 0))
        else:
            files.append((key, path, stat.st_mtime_ns, stat.st_size))
    return tuple(files)


@dataclass(frozen=True)
class Object:
    aliases: tuple
    ra: float
    dec: float
    kind: str
    size: float
    magnitude: float | None
    duplicate: str = ""

    @property
    def category(self):
        return CATEGORIES.get(self.kind, "")


# Source-specific object codes. Both data sets use arcminutes. Some
# diffuse sources report a radius. Zero means unknown, not a measured size.
GROUPS = {
    "星云": ("HII", "RN", "C+N", "NB", "EN", "PN", "BN", "GNe", "SNR", "Neb", "RfN", "Cl+N"),
    "暗星云": ("DN", "MoC"),
    "星团": ("OC", "GC", "Cl", "CL", "OpC", "OCl", "GCl", "*Ass"),
    "星系": ("G", "Gx", "AGx", "IG", "GiG", "GPair", "GTrpl", "GGroup"),
}
CATEGORIES = {code: category for category, codes in GROUPS.items() for code in codes}
CATEGORIES.update({"C+N": "星团＋星云", "Cl+N": "星团＋星云"})
TYPE_OPTIONS = {"nebula": "星云", "dark": "暗星云", "cluster": "星团", "galaxy": "星系"}
SIZE_OPTIONS = (("不限大小", 0), ("≥ 20′", 20), ("≥ 30′", 30), ("≥ 1°", 60), ("≥ 2°", 120))


def apparent_size(minutes):
    if minutes <= 0:
        return ""
    return f"{minutes / 60:.3g}°" if minutes >= 60 else f"{minutes:g}′"


def matches_group(category, selected):
    return not selected or category == selected or (category == "星团＋星云" and selected in ("星团", "星云"))


@dataclass
class ICData:
    objects: tuple
    ngc: dict

    def __len__(self):
        return len(self.objects)

    def __iter__(self):
        return iter(self.objects)


def _designation(prefix, value):
    return prefix + " " + re.sub(r"^0+(?=\d)", "", value.strip()) if value else ""


def _degrees(value):
    degrees, minutes, seconds = map(float, value.split(":"))
    return degrees + math.copysign(minutes / 60 + seconds / 3600, degrees)


def ic_objects(rows, ngc):
    for row in csv.DictReader(rows, delimiter=";"):
        if row["Name"].startswith("NGC") and row["Type"] not in ("NonEx", "Dup"):
            # Enrich the existing NGC targets without changing the bundled
            # positions or adding another entry for the same object.
            ngc[_designation("NGC", row["Name"][3:])] = row["Type"], float(row["MajAx"] or 0)
            continue
        if (not row["Name"].startswith("IC") or row["Type"] == "NonEx"
                or not row["RA"] or not row["Dec"]):
            continue
        duplicate = ""
        if row["Type"] == "Dup":
            duplicate = _designation("NGC", row["NGC"]) or _designation("IC", row["IC"])
        aliases = [_designation("IC", row["Name"][2:])]
        aliases.extend(name.strip() for name in row["Common names"].split(",") if name.strip())
        yield Object(tuple(aliases), _degrees(row["RA"]) * 15, _degrees(row["Dec"]), row["Type"],
                     float(row["MajAx"] or 0), float(row["V-Mag"]) if row["V-Mag"] else None, duplicate)


def nebula_objects(rows):
    # Column numbers in the 3.23 header are 1-based. Retain cross-references
    # without assuming an extended nebula is centred on its associated cluster.
    columns = ((21, "Sh2-"), (20, "B "), (22, "vdB "), (23, "RCW "), (24, "LDN "),
               (25, "LBN "), (26, "Cr "), (27, "Mel "), (19, "C "))
    records, names = [], Counter()
    for row in csv.reader(rows, delimiter="\t"):
        if not row or row[0].startswith("#"):
            continue
        aliases = tuple(prefix + row[column] for column, prefix in columns if int(row[column] or 0))
        if aliases:
            names.update(aliases)
            records.append((aliases, row))
    for aliases, row in records:
        # A few published identifiers point to distinct positions. An unqualified
        # ID must never silently send the telescope to whichever row came last.
        identifiers = tuple(f"{name} @{row[0]}" if names[name] > 1 else name for name in aliases)
        # For dark nebulae the column describes opacity, not visual magnitude.
        mag = 99 if row[5] == "DN" else float(row[4])
        yield Object(identifiers, float(row[1]), float(row[2]), row[5], float(row[7]), mag if mag < 90 else None)


class Gaia:
    """Keep source IDs as strings, not floats. Vectorise the viewport cut."""

    def __init__(self, data):
        rows = csv.reader(data)
        if next(rows, []) != ["source_id", "ra", "dec", "phot_g_mean_mag"]:
            raise ValueError("Gaia 返回格式异常")
        # The TAP service does not guarantee row order or decimal formatting.
        # Verify the complete, canonical bright subset before displaying it.
        records = sorted(rows)
        if len(records) != GAIA_ROWS:
            raise ValueError("Gaia 亮星数据不完整")
        digest = sha256()
        self.ids = []
        self.points = np.empty((len(records), 3))
        for index, (source, ra, dec, mag) in enumerate(records):
            if not re.fullmatch("[0-9]{1,19}", source):
                raise ValueError("Gaia 编号无效")
            a, b, m = float(ra), float(dec), float(mag)
            if not (0 <= a < 360 and -90 <= b <= 90 and -5 <= m <= 8):
                raise ValueError("Gaia 天区或亮度无效")
            digest.update(f"{source},{a:.6f},{b:.6f},{m:.4f}\n".encode("ascii"))
            self.ids.append(source)
            self.points[index] = a, b, m
        if digest.hexdigest() != SOURCES["gaia"].digest:
            raise ValueError("Gaia 亮星子集与已核对的版本不同")

    def find(self, source):
        index = bisect_left(self.ids, source)
        if index < len(self.ids) and self.ids[index] == source:
            a, b, _ = self.points[index]
            return f"Gaia DR3 {source}", float(a), float(b)
        return None

    def visible(self, ra, dec, width, height):
        if width > 74:
            return
        x, y, mag = self.points.T
        mask = (np.abs(y - dec) <= height / 2) & (np.abs((x - ra + 180) % 360 - 180) <= width / 2)
        if width > 36:
            mask &= mag <= 7
        for i in np.flatnonzero(mask):
            yield x[i], y[i], mag[i], self.ids[i]

    def __len__(self):
        return len(self.ids)


def decode(key, data):
    source = SOURCES[key]
    if not data or len(data) > source.limit:
        raise ValueError("文件为空或超过星表大小上限")
    if key != "gaia" and sha256(data).hexdigest() != source.digest:
        raise ValueError("星表文件不完整或版本不符")
    rows = StringIO(data.decode("utf-8-sig"))
    if key == "gaia":
        return Gaia(rows)
    if key == "ic":
        ngc = {}
        return ICData(tuple(ic_objects(rows, ngc)), ngc)
    return tuple(nebula_objects(rows))


@lru_cache(maxsize=6)
def read_pack(key, path, modified, size):
    try:
        if not 0 < size <= SOURCES[key].limit:
            raise ValueError("大小异常")
        with path.open("rb") as file:
            return decode(key, file.read(SOURCES[key].limit + 1)), ""
    except (OSError, ValueError, csv.Error, OverflowError) as error:
        return None, f"无法使用，请重新下载 · {error}"


def installed():
    return {entry[0]: read_pack(*entry) for entry in signature()}


def install(key, data, cancel):
    """Commit only a complete, verified file. Preserve an existing pack on failure."""
    path = data_path(key)
    check_cancel(cancel)
    try:
        records = decode(key, data)
    except (ValueError, csv.Error, OverflowError) as error:
        raise ValueError(f"{SOURCES[key].title}未安装 · {error}") from error
    check_cancel(cancel)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        tmp.write_bytes(data)
        check_cancel(cancel)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return len(records)


def import_pack(path, cancel):
    """Accept only a recognized, complete catalogue, regardless of its filename."""
    check_cancel(cancel)
    path = Path(path).expanduser()
    limit = max(source.limit for source in SOURCES.values())
    if not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValueError("请选择完整的扩展星表文件（不超过 12 MB）")
    with path.open("rb") as file:
        data = file.read(limit + 1)
    digest = sha256(data).hexdigest()
    for key, source in SOURCES.items():
        if key != "gaia" and digest == source.digest:
            return key, install(key, data, cancel)
    header = b"source_id,ra,dec,phot_g_mean_mag"
    if data.startswith((header, b"\xef\xbb\xbf" + header)):
        return "gaia", install("gaia", data, cancel)
    raise ValueError("未识别出完整的扩展星表，请选择从 AstroWeave 星表目录复制的 .data 文件")


RETRY_DELAYS = (20, 45)


def retry_delay(status, attempt, after=""):
    """Honor the service's Retry-After, without blocking a session indefinitely."""
    if status not in (408, 429, 500, 502, 503, 504) or attempt >= len(RETRY_DELAYS):
        return None
    seconds = RETRY_DELAYS[attempt]
    after = after.strip()
    if re.fullmatch(r"[0-9]+", after):
        if len(after) > 8:
            return None
        seconds = int(after)
    elif after:
        try:
            date = parsedate_to_datetime(after)
            if date.tzinfo is not None:
                seconds = math.ceil(date.timestamp() - time())
        except (ValueError, TypeError, OSError, OverflowError):
            pass
    return max(1, seconds) if seconds <= 120 else None


def retry_notice(status, attempt, seconds):
    return (f"星表服务暂时不可用（HTTP {status}），{seconds} 秒后重试"
            f"（{attempt + 1}/{len(RETRY_DELAYS)}）。可取消，原有星表不受影响。")


def fetch(source, cancel):
    with urlopen(source.url, timeout=90) as reply:
        data = bytearray()
        while True:
            check_cancel(cancel)
            block = reply.read(65536)
            if not block:
                break
            data.extend(block)
            if len(data) > source.limit:
                raise ValueError("下载超过星表大小上限")
    return data


def download(key, cancel, progress=None):
    source = SOURCES[key]
    attempt = 0
    while True:
        check_cancel(cancel)
        try:
            data = fetch(source, cancel)
        except HTTPError as error:
            error.close()
            delay = retry_delay(error.code, attempt, (error.headers or {}).get("Retry-After", ""))
            if delay is None:
                raise OSError(f"{source.title}下载失败（HTTP {error.code}）。原有星表未改动，请稍后再试。") from error
            if progress:
                progress(retry_notice(error.code, attempt, delay))
            attempt += 1
            cancel.wait(delay)
        except IncompleteRead as error:
            raise OSError("下载中断，原有星表未改动，请稍后再试。") from error
        else:
            return install(key, data, cancel)
