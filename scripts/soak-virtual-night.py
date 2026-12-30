#!/usr/bin/python3
"""Exercise the real CLI on 22 hours of synthetic exposures, with no physical endpoints.

The default run accelerates exposures and guide events. Use --speed 1 for wall time.
Each run owns a fresh directory, a private HOME and two loopback TCP listeners.
"""
import argparse
from datetime import datetime, timezone
import json
from math import sin
import os
from pathlib import Path
from subprocess import Popen, TimeoutExpired
import sys
from time import monotonic, time

from astropy.io import fits

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from virtual_observatory import Observatory


class Night(Observatory):
    def __init__(self, speed):
        super().__init__({1: "checksum", 3: "bayer", 4: "compressed", 5: "fragment",
                          7: "late", 8: "first"})
        self.guide_fault = None
        self.guide_interval = max(.05, 2 / speed)
        self.time_scale = 1 / speed
        self.integration = 0
        self.expected = []

    def expose(self, write, exposure):
        if exposure >= 300:
            if not self.expected:
                self.guide_fault = "drop"
            self.expected.append((self.count + 1, exposure, self.gain, self.slot))
            self.integration += exposure
            self.optimum = 1050 + round(40 * sin(self.integration / 12000))
        return super().expose(write, exposure)


def make_steps():
    # Artificial windows for a loopback mount only. No assumptions about local sky visibility.
    now = int(time())
    steps = [dict(kind="expose", target="transport", exposure=.1, count=4, gain=100)]
    for index, (count, exposure) in enumerate([(12, 300), (2, 5400)] + [(18, 900)] * 4):
        steps.append(dict(kind="timed_target", target=f"Virtual-{index}", count=count, exposure=exposure,
                          gain=100, binning="1×1", filter_slot=index % 3 + 1, offset=-1, frame="LIGHT",
                          delay=0, dither_every=3, guided=True, adaptive=True,
                          refocus_interval=3600, ra=15. + 48 * index, dec=15., unpark=True,
                          start=now, deadline=now+86400, latitude=0., longitude=0.))
    return [*steps, dict(kind="park")]


def check_schedule(records):
    """Check when focus and dither ran, including both uninterrupted 90-minute shots."""
    saved = 0
    focuses, dithers = [], []
    for event in records:
        if event["event"] == "frame":
            saved += 1
            if event["frame"] != saved:
                raise RuntimeError(f"Out-of-order frame at position {saved}")
        elif event["event"] == "action_started" and event.get("action") == "refocus":
            focuses.append(saved)
        elif event["event"] == "progress" and "抖动与稳定" in event["message"]:
            dithers.append(saved)

    # The first four frames check transport only. The first science hour ends
    # at 16. Next, each 90-minute shot must finish before refocusing. The
    # remaining 15-minute shots give four frames per hour, across targets.
    expected_focus = [16, 17, *range(18, 90, 4)]
    if focuses != expected_focus:
        raise RuntimeError(f"Unexpected refocus positions after frames {focuses}")
    expected_dithers = []
    start = 4
    for step in make_steps()[1:-1]:
        end = start + step["count"]
        # A scheduled refocus already stops guiding and settles it again.
        expected_dithers.extend(n for n in range(start + step["dither_every"], end,
                                                 step["dither_every"]) if n not in expected_focus)
        start = end
    if dithers != expected_dithers:
        raise RuntimeError(f"Unexpected dither positions after frames {dithers}")
    return dict(focus_after_frames=focuses, dither_after_frames=dithers)


def check(directory, rig):
    records = [json.loads(line) for line in (directory / "run.jsonl").read_text(encoding="utf-8").splitlines()]
    frames = [record for record in records if record["event"] == "frame"]
    if len(frames) != 90 or len(list(directory.rglob("*.fits"))) != 90:
        raise RuntimeError(f"Expected 90 saved frames, received {len(frames)}")
    expected = [(i, .1, 100, 1) for i in (2, 3, 4, 5)] + rig.expected
    plan = [(step["exposure"], step["filter_slot"]) for step in make_steps()[1:-1] for _ in range(step["count"])]
    if [(e, slot) for _, e, _, slot in rig.expected] != plan:
        raise RuntimeError("Science exposure or wheel order changed")
    for record, (counter, duration, gain, slot) in zip(frames, expected):
        if duration >= 300 and record.get("wheel_slot") != slot:
            raise RuntimeError(f"Incorrect recorded wheel slot at frame {counter}")
        with fits.open(record["path"]) as hdus:
            image = hdus[0]
            if (image.verify_checksum() != 1 or image.verify_datasum() != 1 or image.data.shape != (128, 160)
                    or (image.header["FRAMEID"], image.header["EXPTIME"], image.header["GAIN"])
                    != (counter, duration, gain)):
                raise RuntimeError(f"Invalid frame {record['path']}")
    messages = [record["message"] for record in records if record["event"] == "progress"]
    focus_count = sum("自动对焦完成" in text for text in messages)
    retries = sum("重拍本帧一次" in text for text in messages)
    notices = [r["frame"] for r in frames if r["notice"]]
    if notices != [5] or "导星" not in frames[4]["notice"]:
        raise RuntimeError(f"Expected a guide interruption only on frame 5, received notices on {notices}")
    if (not rig.parked or rig.guiding or not rig.guide_lost.is_set()
            or not any("重新连接 PHD2" in text for text in messages)
            or records[-1].get("status") != "completed" or retries != 1 or focus_count != 20
            or rig.rpc.count("dither") != 19):
        raise RuntimeError(f"Unexpected completion state, focus={focus_count}, retries={retries}")
    return dict(saved=len(frames), science=len(rig.expected), integration=rig.integration,
                focus=focus_count, guide_frames=rig.guide_frames, dither=rig.rpc.count("dither"),
                retry=retries, parked=rig.parked, guiding=rig.guiding, notices=notices,
                **check_schedule(records))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cli", type=Path, help="path to the packaged astrow or astrow.exe to test")
    parser.add_argument("--speed", type=float, default=10000, help="camera time acceleration, 1 for real time")
    args = parser.parse_args()
    if not 1 <= args.speed <= 100000:
        parser.error("choose a speed between 1 and 100000")
    command = [sys.executable, "-m", "astroweave", "--terminal"]
    if args.cli:
        # On Debian the astrow symlink selects terminal mode via argv[0].
        executable = args.cli.expanduser().absolute()
        if not executable.is_file() or not os.access(executable, os.X_OK):
            parser.error(f"CLI executable unavailable: {executable}")
        command = [str(executable)]
    folder = args.output.expanduser().resolve() / datetime.now().strftime("virtual-%Y%m%d-%H%M%S-%f")
    folder.mkdir(parents=True)
    print(folder, flush=True)
    env = dict(os.environ, HOME=str(folder), XDG_CONFIG_HOME=str(folder / "config"), PYTHONFAULTHANDLER="1")
    start = monotonic()
    with Night(args.speed).open() as rig:
        settings = rig.settings(folder / "test.ini")
        settings.setValue("devices/guide/settle_timeout", 40)
        settings.setValue("devices/camera/timeout", 15)
        settings.sync()
        plan = folder / "plan.json"
        plan.write_text(json.dumps(make_steps(), ensure_ascii=False, indent=2), encoding="utf-8")
        cmd = [*command, "--config", settings.fileName(), "sequence",
               "run", str(plan), "--output", str(folder / "fits"), "--log", str(folder / "run.jsonl")]
        with (folder / "terminal.log").open("w") as log, (folder / "health.jsonl").open("w") as health:
            with Popen(cmd, env=env, cwd=ROOT, stdout=log, stderr=log) as process:
                try:
                    while process.poll() is None:
                        try:
                            process.wait(timeout=60)
                        except TimeoutExpired:
                            status = Path(f"/proc/{process.pid}/status")
                            sample = dict(utc=datetime.now(timezone.utc).isoformat(),
                                          seconds=round(monotonic()-start), exposures=rig.count,
                                          guide_frames=rig.guide_frames)
                            if status.exists():
                                for line in status.read_text().splitlines():
                                    if line.startswith(("VmRSS:", "Threads:")):
                                        sample[line.split(":")[0]] = int(line.split()[1])
                            print(json.dumps(sample), file=health, flush=True)
                            if monotonic()-start > 86400/args.speed + 900:
                                raise TimeoutError("CLI failed to finish within the observation window")
                finally:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(10)
                        except TimeoutExpired:
                            process.kill()
            if process.returncode:
                raise RuntimeError(f"CLI exit {process.returncode}, see {log.name}")
        report = dict(seconds=round(monotonic()-start, 3), speed=args.speed, **check(folder, rig))
        (folder / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
