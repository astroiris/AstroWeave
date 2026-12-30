#!/usr/bin/python3
"""Run a timed local INDI simulation with FITS capture and concurrent device discovery."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
import json
from multiprocessing import get_context
import os
from pathlib import Path
import signal
from socket import socket
from subprocess import Popen, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic

from astropy.io import fits
import numpy as np
from PyQt6.QtCore import QSettings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from astroweave.indi import EquipmentError, IndiClient
from astroweave.observing import rig_settings, run_steps

HOST = "127.0.0.1"
SIMULATOR_NAMES = {"camera": "CCD Simulator", "filter": "Filter Simulator", "mount": "Telescope Simulator"}
SYSTEM_INDI = Path("/usr/bin")


def scan(port, done, window, progress):
    scans = failures = delayed = 0
    required = set(SIMULATOR_NAMES.values())
    while not done.is_set():
        try:
            with IndiClient(HOST, port, Event()) as client:
                started = monotonic()
                missing = required.difference(client.discover_equipment(window))
                if missing:
                    elapsed = monotonic() - started
                    detail = f"{elapsed:.3f} s 时缺少 {'、'.join(sorted(missing))}"
                    # Keep a missed short deadline as a failure, even if the
                    # same connection completes within the normal scan window.
                    if elapsed < 1.2:
                        pending = missing.difference(client.discover_equipment(1.2 - elapsed))
                        if not pending:
                            delayed += 1
                            detail += "，继续等待后已收齐"
                        else:
                            detail += f"，继续等待后仍缺少 {'、'.join(sorted(pending))}"
                    raise EquipmentError(detail)
        except (OSError, EquipmentError) as error:
            progress(f"并发探测失败 · {error}")
            failures += 1
        else:
            scans += 1
        done.wait(.2)
    return scans, failures, delayed


def observe(port, home, output, seconds, workers, scan_seconds, camera_timeout):
    cancel = Event()
    with IndiClient(HOST, port, cancel) as client:
        client.discover_equipment()
        for name in SIMULATOR_NAMES.values():
            client.connect_device(name)
    settings = QSettings(str(home / "sim.ini"), QSettings.Format.IniFormat)
    rig = rig_settings(settings)
    rig["names"].update(SIMULATOR_NAMES)
    rig.update(host=HOST, port=port, settle=0, filter_settle=0)
    if camera_timeout is not None:
        rig["camera_timeout"] = camera_timeout
    files = dict(directory=str(output / "fits"), format="FITS", pattern="{target}/{index}")
    frames = batches = 0
    errors = []
    timestamps, digests = set(), set()
    filters = Counter()
    checksum_status = Counter()
    log_lock = Lock()
    start = monotonic()

    def progress(message):
        with log_lock:
            print(f"{monotonic() - start:.3f} {message}", flush=True)

    def image_ready(frame, path):
        nonlocal frames
        if not frame.pixels.size or not Path(path).is_file():
            raise EquipmentError("保存的图像为空或文件不存在")
        if frame.wheel_slot != step["filter_slot"]:
            raise EquipmentError("滤镜轮回报的槽位与计划不符")
        with fits.open(path, memmap=False, checksum=True) as hdus:
            image = hdus[0]
            # Astropy returns 2 for an absent checksum. These simulators may
            # omit both cards, so always compare the saved pixels directly.
            checks = image.verify_checksum(), image.verify_datasum()
            if (0 in checks
                    or image.header.get("EXPTIME") != step["exposure"]
                    or not np.array_equal(image.data, frame.pixels)):
                raise EquipmentError("已保存图像的校验、曝光或像素与接收结果不符")
            when = image.header.get("DATE-OBS")
            if not when or when in timestamps:
                raise EquipmentError("模拟相机图像时间戳缺失或重复")
            timestamps.add(when)
            digests.add(sha256(image.data.tobytes()).hexdigest())
            checksum_status["both_verified" if checks == (1, 1) else "missing_cards"] += 1
            filters[frame.wheel_slot, frame.wheel_filter, str(image.header.get("FILTER", ""))] += 1
        frames += 1

    progress(f"相机下载超时设置 · {rig['camera_timeout']} s")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = [pool.submit(scan, port, cancel, scan_seconds, progress) for _ in range(workers)]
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
                  unique_times=len(timestamps), distinct_pixel_arrays=len(digests), checksums=dict(checksum_status),
                  filters=[dict(wheel_slot=slot, wheel_filter=name, camera_filter=header, count=n)
                           for (slot, name, header), n in sorted(filters.items())],
                  workers=workers, scan_seconds=scan_seconds, camera_timeout=rig['camera_timeout'],
                  scans=sum(r[0] for r in results), scan_errors=sum(r[1] for r in results),
                  late_scans=sum(r[2] for r in results))
    report["scan_attempts"] = report["scans"] + report["scan_errors"]
    (output / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return int(bool(errors or report["scan_errors"] or not frames))


def run_observer(*args):
    raise SystemExit(observe(*args))


def supervise(port, home, output, args):
    # Keep the simulation server owned by the parent even if the Python
    # interpreter or a native library in the observation process crashes.
    job = get_context("spawn").Process(target=run_observer, args=(
        port, home, output, args.seconds, args.workers, args.scan_seconds, args.camera_timeout))
    job.start()
    try:
        job.join()
    finally:
        if job.is_alive():
            job.terminate()
            job.join(5)
            if job.is_alive():
                job.kill()
                job.join()
        code = job.exitcode
        job.close()
        complete = (output / "summary.json").is_file()
        if not complete:
            record = dict(exitcode=code, workers=args.workers, scan_seconds=args.scan_seconds,
                          camera_timeout=args.camera_timeout,
                          files_on_disk=sum(1 for _ in (output / "fits").rglob("*.fits")))
            (output / "interrupted.json").write_text(json.dumps(record, indent=2) + "\n")
            print(f"观测进程提前退出（{code}），未完成验证 · {output}", file=sys.stderr)
    return 128 - code if code < 0 else code or int(not complete)


def stop_test(signum, _frame):
    # Allow the parent to shut down both the observer and the simulator.
    raise SystemExit(128 + signum)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="用于保存模拟图像和报告的目录")
    parser.add_argument("--seconds", type=int, default=1200, help="真实运行秒数")
    parser.add_argument("--workers", type=int, default=4, help="并发探测线程数")
    parser.add_argument("--scan-seconds", type=float, default=.3, choices=(.3, 1.2),
                        help="探测时间，0.3 秒用于加压，1.2 秒模拟常规扫描")
    parser.add_argument("--camera-timeout", type=int, metavar="SECONDS",
                        help="曝光后等待下载的秒数，默认使用软件初始设置。设为 3 可复现短超时压测")
    args = parser.parse_args()
    if args.camera_timeout is not None and not 1 <= args.camera_timeout <= 1200:
        parser.error("相机下载超时须在 1 至 1200 秒之间")
    if args.seconds < 1 or not 1 <= args.workers <= 32:
        parser.error("秒数必须大于零，并发探测线程数须在 1 至 32 之间")
    signal.signal(signal.SIGTERM, stop_test)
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
                return supervise(port, home, output, args)
            finally:
                server.terminate()
                try:
                    server.wait(5)
                except TimeoutExpired:
                    server.kill()
                    server.wait()


if __name__ == "__main__":
    raise SystemExit(main())
