"""Extract the fields used by the offline atlas from Stellarium v25.4."""

import gzip
import json
import math
import re
import struct
import sys
from pathlib import Path

CATALOGUES = (
    "stars_0_0v0_20.cat",
    "stars_1_0v0_16.cat",
    "stars_2_0v0_17.cat",
)
OUTPUT = Path(__file__).resolve().parents[1] / "astroweave/assets/sky.json.gz"


def read_stars(path: Path):
    data = path.read_bytes()
    magic, kind, major, _, level, _, epoch = struct.unpack_from("<6If", data)
    if (magic, kind, major, epoch) != (0x835F040A, 0, 0, 2457389.0) or level > 2:
        raise ValueError(f"Unexpected catalogue format in {path}")
    zones = 20 * 4**level + 1
    counts = struct.unpack_from(f"<{zones}I", data, 28)
    start = 28 + zones * 4
    if len(data) != start + sum(counts) * 48:
        raise ValueError(f"Unexpected catalogue length in {path}")
    for offset in range(start, len(data), 48):
        x, y, z = struct.unpack_from("<3i", data, offset + 8)
        color, magnitude = struct.unpack_from("<2h", data, offset + 32)
        hip = int.from_bytes(data[offset + 45:offset + 48], "little") >> 5
        ra = math.degrees(math.atan2(y, x)) % 360
        dec = math.degrees(math.atan2(z, math.hypot(x, y)))
        yield [round(ra, 5), round(dec, 5), magnitude, color, hip]


def extract(directory: Path) -> dict:
    modern = json.loads((directory / "modern.json").read_text(encoding="utf-8"))
    translations = dict(re.findall(
        r'msgctxt "IAU constellation name"\nmsgid "([^"]+)"\nmsgstr "([^"]+)"',
        (directory / "zh_CN.po").read_text(encoding="utf-8"),
    ))
    constellations = []
    for item in modern["constellations"]:
        abbreviation = item["id"].split()[-1]
        latin = item["common_name"]["native"]
        english = item["common_name"]["english"]
        constellations.append([abbreviation, latin, english, translations.get(english, latin), item["lines"]])
    names = {
        int(key.split()[1]): objects[0]["english"]
        for key, objects in modern["common_names"].items()
        if key.startswith("HIP ") and objects[0].get("english")
    }
    endpoints = {hip for *_, lines in constellations for line in lines for hip in line}
    keep = endpoints | names.keys()
    stars = sorted(
        (star for name in CATALOGUES for star in read_stars(directory / name)
         if star[2] <= 6700 or star[4] in keep),
        key=lambda star: star[2],
    )
    missing = endpoints - {star[4] for star in stars}
    if missing:
        raise ValueError(f"Constellation endpoints missing from catalogue: {sorted(missing)}")
    return {"stars": stars, "constellations": constellations, "names": names}


if __name__ == "__main__":
    catalogue = extract(Path(sys.argv[1]))
    packed = json.dumps(catalogue, separators=(",", ":"), ensure_ascii=False).encode()
    OUTPUT.write_bytes(gzip.compress(packed, mtime=0))
    print(f"{len(catalogue['stars'])} stars, {len(catalogue['constellations'])} constellations")
