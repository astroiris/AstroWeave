#!/usr/bin/python3
"""Run a timed local INDI simulation with FITS capture and concurrent device discovery."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
from socket import socket
from subprocess import Popen, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic

from PyQt6.QtCore import QSettings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from astroweave.indi import EquipmentError, IndiClient
from astroweave.observing import rig_settings, run_steps

HOST = "127.0.0.1"
SIMULATOR_NAMES = {"camera": "CCD Simulator", "filter": "Filter Simulator", "mount": "Telescope Simulator"}
SYSTEM_INDI = Path("/usr/bin")


def scan(port, done):
    scans = failures = 0
    while not done.is_set():
        try:
            with IndiClient(HOST, port, Event()) as client:
                if not set(SIMULATOR_NAMES.values()).issubset(client.discover_equipment(.3)):
                    raise EquipmentError("部分模拟设备未在探测时间内响应")
        except (OSError, EquipmentError) as error:
            print(f"并发探测失败 · {error}", flush=True)
            failures += 1
        else:
            scans += 1
        done.wait(.2)
    return scans, failures


def observe(port, home, output, seconds, workers):
    cancel = Event()
    with IndiClient(HOST, port, cancel) as client:
        client.discover_equipment()
        for name in SIMULATOR_NAMES.values():
            client.connect_device(name)
    settings = QSettings(str(home / "sim.ini"), QSettings.Format.IniFormat)
    rig = rig_settings(settings)
    rig["names"].update(SIMULATOR_NAMES)
    rig.update(host=HOST, port=port, settle=0, filter_settle=0, camera_timeout=3)
    files = dict(directory=str(output / "fits"), format="FITS", pattern="{target}/{index}")
    frames = batches = 0
    errors = []
    start = monotonic()

    def progress(message):
        print(f"{monotonic() - start:.3f} {message}", flush=True)

    def image_ready(frame, path):
        nonlocal frames
        if not frame.pixels.size or not Path(path).is_file():
            raise EquipmentError("保存的图像为空或文件不存在")
        frames += 1

    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = [pool.submit(scan, port, cancel) for _ in range(workers)]
        try:
            while (remaining := seconds - (monotonic() - start)) > 0:
                batches += 1
                step = dict(kind="expose", frame="LIGHT", target=f"batch-{batches:03d}", count=max(
                    1, min(25, int(remaining / 2.2))), exposure=2, gain=-1, offset=-1, binning="2×2",
                    filter_slot=1 + batches % 3, delay=0, dither_every=0)
                try:
                    progress(run_steps([step], rig, files, True, cancel, progress, image_ready))
                except (OSError, EquipmentError, ValueError) as error:
                    errors.append(str(error))
                    progress(f"批次失败 · {error}")
                    cancel.wait(1)
        finally:
            cancel.set()
        results = [job.result() for job in jobs]
    report = dict(seconds=round(monotonic() - start, 3), frames=frames, batches=batches, errors=errors,
                  scans=sum(s for s, _ in results), scan_errors=sum(e for _, e in results))
    (output / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return int(bool(errors or report["scan_errors"] or not frames))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="用于保存模拟图像和报告的目录")
    parser.add_argument("--seconds", type=int, default=1200, help="真实运行秒数")
    parser.add_argument("--workers", type=int, default=4, help="并发探测线程数")
    args = parser.parse_args()
    if args.seconds < 1 or not 1 <= args.workers <= 32:
        parser.error("秒数必须大于零，并发探测线程数须在 1 至 32 之间")
    output = args.output.expanduser().resolve() / datetime.now().strftime("obs-%Y%m%d-%H%M%S-%f")
    output.mkdir(parents=True)
    programs = [SYSTEM_INDI / name for name in
                ("indiserver", "indi_simulator_ccd", "indi_simulator_telescope", "indi_simulator_wheel")]
    if any(not path.is_file() for path in programs):
        parser.error("系统需安装 indi-bin")
    with socket() as reservation:
        reservation.bind((HOST, 0))
        port = reservation.getsockname()[1]
    with TemporaryDirectory(prefix="astroweave-stress-") as directory, (output / "indi.log").open("w") as log:
        home = Path(directory)
        env = {**os.environ, "HOME": directory, "XDG_CONFIG_HOME": str(home / "config")}
        command = [programs[0], "-p", str(port), "-u", home / "indi.sock", *programs[1:]]
        with Popen(command, cwd=home, stdout=log, stderr=log, env=env, start_new_session=True) as server:
            try:
                for _ in range(40):
                    try:
                        with IndiClient(HOST, port, Event()):
                            break
                    except ConnectionRefusedError:
                        if server.poll() is not None:
                            raise EquipmentError(f"INDI 模拟器启动失败，请查看 {output / 'indi.log'}")
                        Event().wait(.1)
                else:
                    raise EquipmentError("等待 INDI 模拟器启动超时")
                return observe(port, home, output, args.seconds, args.workers)
            finally:
                server.terminate()
                try:
                    server.wait(5)
                except TimeoutExpired:
                    server.kill()
                    server.wait()


if __name__ == "__main__":
    raise SystemExit(main())
