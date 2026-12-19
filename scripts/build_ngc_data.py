#!/usr/bin/python3
"""Compile the NGC entries from OpenNGC's database_files/NGC.csv (CC BY-SA 4.0)."""

import argparse
import csv
import gzip
import io
import json
from pathlib import Path


def degrees(value):
    first, minutes, seconds = map(float, value.lstrip("+-").split(":"))
    return (-1 if value.startswith("-") else 1) * (first + minutes / 60 + seconds / 3600)


def compile_ngc(source):
    with source.open(encoding="utf-8", newline="") as handle:
        for entry in csv.DictReader(handle, delimiter=";"):
            name = entry["Name"]
            if not name.startswith("NGC") or entry["Type"] == "NonEx" or not (entry["RA"] and entry["Dec"]):
                continue
            designation = "NGC " + name[3:].lstrip("0")
            magnitude = entry["V-Mag"] or entry["B-Mag"]
            yield (designation, round(15 * degrees(entry["RA"]), 7), round(degrees(entry["Dec"]), 7),
                   float(magnitude) if magnitude else None, entry["Type"] == "Dup", entry["M"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    with (root / "astroweave/assets/ngc.json.gz").open("wb") as output:
        with gzip.GzipFile(filename="", fileobj=output, mode="wb", mtime=0) as archive:
            with io.TextIOWrapper(archive, encoding="utf-8") as text:
                json.dump(list(compile_ngc(args.source)), text, separators=(",", ":"))


if __name__ == "__main__":
    main()
