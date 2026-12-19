"""Read-only queries to Gaia, VizieR and SIMBAD around the active FITS."""

import csv
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np

from .fitsio import celestial_wcs, image_header
from .reduction import check_cancel

SOURCES = {
    "gaia": ("Gaia DR3 · ARI", "https://gaia.ari.uni-heidelberg.de/tap/sync",
             "source_id, ra, dec, phot_g_mean_mag"),
    "vizier": ("Gaia DR3 · VizieR", "https://vizier.idia.ac.za/viz-bin/asu-tsv",
               "Source, RA_ICRS, DE_ICRS, Gmag"),
    "simbad": ("SIMBAD · CfA", "https://simbad.harvard.edu/simbad/sim-tap/sync",
               "main_id, ra, dec, otype"),
    "esa": ("Gaia DR3 · ESA", "https://gea.esac.esa.int/tap-server/tap/sync",
            "source_id, ra, dec, phot_g_mean_mag"),
}


def field(path):
    header = image_header(path)
    wcs = celestial_wcs(header)
    if wcs is None:
        raise ValueError("星表查询需要图像的有效 WCS。先做解算，或打开已有 WCS 的 FITS。")
    width, height = header["NAXIS1"], header["NAXIS2"]
    center = wcs.pixel_to_world((width - 1) / 2, (height - 1) / 2).icrs
    corners = wcs.pixel_to_world([0, width - 1, 0, width - 1], [0, 0, height - 1, height - 1]).icrs
    radius = max(center.separation(corners).deg)
    if not np.isfinite([center.ra.deg, center.dec.deg, radius]).all():
        raise ValueError("WCS 的天球坐标无效，无法查询星表。")
    return center.ra.deg, center.dec.deg, max(.005, min(2, radius))


def parameters(key, columns, ra, dec, radius, limit=30):
    if key == "vizier":
        return {"-source": "I/355/gaiadr3", "-c": f"{ra:.9f} {dec:+.9f}", "-c.rd": f"{radius:.7f}",
                "-out": columns.replace(" ", ""), "-sort": "Gmag", "-out.max": limit}

    table = {"simbad": "basic", "gaia": "gaiadr3.gaia_source_lite", "esa": "gaiadr3.gaia_source"}[key]
    query = (f"SELECT TOP {limit:d} {columns} FROM {table} WHERE "
             f"CONTAINS(POINT('ICRS', ra, dec), CIRCLE('ICRS', {ra:.9f}, {dec:.9f}, {radius:.7f})) = 1")
    if key == "esa" or (key == "gaia" and limit > 30):
        query += " AND phot_g_mean_mag IS NOT NULL ORDER BY phot_g_mean_mag ASC"
    return {"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv", "QUERY": query}


def parse_table(key, columns, text):
    expected = [column.strip() for column in columns.split(",")]
    if key == "vizier":
        lines = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
        table = csv.reader(lines, delimiter="\t")
        result = [next(table, ())]
        for row in table:
            if row and row[0].strip().isdigit():
                result.append([item.strip() for item in row])
    else:
        result = list(csv.reader(text.splitlines()))
    if not result or [item.strip().casefold() for item in result[0]] != [item.casefold() for item in expected]:
        reason = next((line.split("Error=", 1)[1].strip() for line in text.splitlines() if "Error=" in line), "")
        raise ValueError(reason or "星表服务返回了无法识别的数据。")
    return expected, [row for row in result[1:] if len(row) == len(expected)]


def query(path, source, cancel, progress, *, limit=30, columns=None):
    ra, dec, radius = field(path)
    errors = []
    keys = SOURCES if source == "auto" else (source,)
    for key in keys:
        check_cancel(cancel)
        name, url, default_columns = SOURCES[key]
        selected = columns or default_columns
        progress(f"查询星表  ·  {name}")
        arguments = urlencode(parameters(key, selected, ra, dec, radius, limit))
        request = Request(f"{url}?{arguments}", headers={"User-Agent": "AstroWeave/0.3 (public catalogue client)"})
        try:
            with urlopen(request, timeout=12) as connection:
                text = connection.read(256_000).decode("utf-8-sig")
            check_cancel(cancel)
            names, rows = parse_table(key, selected, text)
            if not rows and source == "auto":
                progress(f"{name} 无结果，尝试后备星表。")
                continue
            return name, ra, dec, radius, names, rows
        except (ValueError, URLError, TimeoutError) as error:
            check_cancel(cancel)
            reason = f"{name}：{error}"
            errors.append(reason)
            progress(reason)
    if errors:
        raise ValueError("在线星表查询失败。\n" + "\n".join(errors))
    return "在线星表", ra, dec, radius, [], []
