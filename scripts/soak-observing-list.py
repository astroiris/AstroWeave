#!/usr/bin/python3
"""Generate and run a wall-clock queue against loopback INDI and PHD2.

The default smoke test uses four 1-second frames. The --overnight profile
uses a synthetic northern winter site, 8 targets and 32 x 900 s, with
1-hour refocusing. If this is not a suitable winter night it fails closed
before starting the run. No time or celestial-position checks are bypassed.
"""

import argparse
from datetime import datetime, timezone
import json
from math import sin
import os
from pathlib import Path
from subprocess import Popen, TimeoutExpired, run
import sys
from time import time, monotonic

from astropy.io import fits

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from virtual_observatory import Observatory, vector


class SkyRoom(Observatory):
    def __init__(self, folder, exposure):
        super().__init__({2: "compressed", 3: "fragment", 4: "bayer"})
        # Select a site at local mean solar time 20:18 for a December replay.
        self.site = dict(latitude=55., longitude=(20.3 * 15 - time() / 240 + 180) % 360 - 180, elevation=35.)
        self.initial_updates.append(vector("Mount", "GEOGRAPHIC_COORD", "Number",
                                           {"LAT": self.site["latitude"], "LONG": self.site["longitude"] % 360,
                                            "ELEV": self.site["elevation"]}, define=True))
        self.guide_interval = .5
        self.time_scale = 1.
        self.folder = folder
        self.seconds = exposure
        self.records = []
        self.slews = []

    def command(self, message, write):
        if message.get("name") == "EQUATORIAL_EOD_COORD" and message.tag == "newNumberVector":
            self.slews.append(dict(utc=time(), values={i.get("name"): float(i.text) for i in message}))
        return super().command(message, write)

    def expose(self, write, exposure):
        science = exposure == self.seconds
        if science and not self.records:
            self.guide_fault = "drop"
        row = dict(index=self.count + 1, begin=time(), exposure=exposure, filter=self.slot, gain=self.gain,
                   focus=self.focus, guiding=self.guiding, slew=len(self.slews), science=science)
        result = super().expose(write, exposure)
        row["end"] = time()
        if science:
            self.records.append(row)
            self.optimum = 1050 + round(40 * sin(len(self.records) / 6))
        with (self.folder / "shutters.jsonl").open("a", encoding="utf-8") as log:
            print(json.dumps(row), file=log)
        return result


def check(folder, room, jobs):
    events = [json.loads(s) for s in (folder / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
    images = [Path(row["path"]) for row in events if row["event"] == "frame"]
    expected = sum(step["count"] for step in jobs)
    assert len(images) == len(room.records) == len(set(images)) == expected
    assert len(list((folder / "fits").rglob("*.fits"))) == expected
    assert events[-1]["status"] == "completed"
    assert room.parked and not room.guiding and len(room.slews) == len(jobs)
    positions, frames = [], 0
    for event in events:
        if event["event"] == "frame":
            frames += 1
        if event["event"] == "action_started" and event["action"] == "refocus":
            positions.append(frames)
    assert positions == list(range(4, expected, 4))
    for i, (image, row) in enumerate(zip(images, room.records)):
        step = jobs[i // 4]
        assert row["index"] >= i + 1 and row["slew"] == 1 + i // 4
        assert step["start"] <= row["begin"] < row["end"] < step["deadline"]
        assert row["guiding"] and row["gain"] == 100 and row["filter"] == 2
        assert row["end"] - row["begin"] >= row["exposure"] - .05
        with fits.open(image) as hdus:
            hdus.verify("exception")
            assert hdus[0].verify_checksum() == hdus[0].verify_datasum() == 1
            header = hdus[0].header
            assert header["FRAMEID"] == row["index"] and header["EXPTIME"] == row["exposure"]
            assert header["GAIN"] == 100
    return dict(targets=len(jobs), saved=expected, science_s=expected * room.seconds, refocus_after=positions,
                parked=room.parked, guiding=room.guiding, slews=room.slews, guide_events=room.guide_frames,
                guide_lost=room.guide_lost.is_set(), guide_connections=room.guide_opens,
                checksum_verified=len(images), exposures=room.count)


def exercise(folder, command, overnight):
    for name in ("config", "data"):
        (folder / name).mkdir(exist_ok=True)
    env = dict(os.environ, HOME=str(folder), XDG_CONFIG_HOME=str(folder / "config"),
               XDG_DATA_HOME=str(folder / "data"), PYTHONFAULTHANDLER="1")
    start = monotonic()
    with SkyRoom(folder, 900 if overnight else 1).open() as room:
        settings = room.settings(folder / "test.ini")
        for key, value in room.site.items():
            settings.setValue("site/" + key, value)
        settings.setValue("devices/guide/settle_timeout", 40)
        settings.setValue("devices/camera/timeout", 15)
        settings.sync()
        prefix = [*command, "--config", settings.fileName()]

        def query(name, *args):
            result = run([*prefix, *args, "--json"], cwd=ROOT, env=env, capture_output=True, timeout=120)
            (folder / (name + ".json")).write_bytes(result.stdout)
            (folder / (name + ".err")).write_bytes(result.stderr)
            result.check_returncode()
            return json.loads(result.stdout)

        targets = "altaz 65 90 东侧天区\n"
        if overnight:
            targets = ("M81, M31, NGC 869\nhms 03:23:00 +70:00:00 北天甲\ngalactic 118 18 银道北\n"
                       "altaz 50 0 极区甲\naltaz 62 350 极区乙\nradec 160.23 74.1 北天乙\ngalactic 0 0 银心\n")
        source = folder / "targets.txt"
        source.write_text(targets, encoding="utf-8")
        plan = query("plan", "plan", "--targets-file", str(source), "--min-alt", "25", "--filter-slot", "2",
                     "--exposure", str(room.seconds), "--count", "4", "--gain", "100",
                     "--guide", "--adaptive", "--park", "--save")
        jobs = [s for s in plan["steps"] if s["kind"] == "timed_target"]
        assert len(jobs) == (8 if overnight else 1) and plan["saved"]
        assert jobs[-1]["start"] + jobs[-1]["planned_seconds"] < time() + (36000 if overnight else 600)
        if overnight:
            assert [r["target"] for r in plan["targets"] if not r["scheduled"]] == ["银心"]
        run_args = ["sequence", "run", "--output", str(folder / "fits")]
        dry = query("check", *run_args, "--dry-run", "--live")
        assert not room.commands and dry["refocus_count"] == len(jobs) - 1 and dry["frames"] == 4 * len(jobs)
        with (folder / "terminal.log").open("wb") as log, (folder / "health.jsonl").open("w") as health:
            with Popen([*prefix, *run_args, "--log", str(folder / "journal.jsonl")],
                       env=env, cwd=ROOT, stdout=log, stderr=log) as process:
                try:
                    while process.poll() is None:
                        try:
                            process.wait(timeout=45)
                        except TimeoutExpired:
                            sample = dict(utc=datetime.now(timezone.utc).isoformat(), elapsed_s=round(monotonic()-start, 2),
                                          frames=len(room.records), exposures=room.count, guide=room.guide_frames)
                            status = Path(f"/proc/{process.pid}/status")
                            if status.exists():
                                for line in status.read_text().splitlines():
                                    if line.startswith(("VmRSS:", "Threads:")):
                                        sample[line.split(":")[0]] = int(line.split()[1])
                            print(json.dumps(sample), file=health, flush=True)
                            if monotonic() - start > (37800 if overnight else 750):
                                raise TimeoutError("Observing test did not finish")
                finally:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(10)
                        except TimeoutExpired:
                            process.kill()
                if process.returncode:
                    raise RuntimeError(f"CLI exit {process.returncode}, see {log.name}")
        report = check(folder, room, jobs)
        report.update(elapsed_s=round(monotonic() - start, 3), site=room.site)
        (folder / "summary.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cli", type=Path)
    parser.add_argument("--overnight", action="store_true", help="run the full northern winter queue in wall time")
    args = parser.parse_args()
    command = [sys.executable, "-m", "astroweave", "--terminal"]
    if args.cli:
        command = [str(args.cli.expanduser().absolute())]
    folder = args.output.expanduser().resolve() / datetime.now().strftime("scheduled-%Y%m%d-%H%M%S-%f")
    folder.mkdir(parents=True)
    print(folder, flush=True)
    exercise(folder, command, args.overnight)


if __name__ == "__main__":
    main()
