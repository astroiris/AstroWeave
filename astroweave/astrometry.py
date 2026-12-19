"""Read celestial WCS and optionally solve a field using local Astrometry.net."""

from pathlib import Path
from shutil import which
import os
import signal
import subprocess
import sys
import tempfile
from time import monotonic
from uuid import uuid4

import numpy as np
from astropy.io import fits

from .demosaic import identify_bayer, reconstruct
from .fitsio import celestial_wcs, intensity, number, read_image, replace_wcs, write_image
from .quality import measure


def light_plane(pixels, header):
    pattern, _ = identify_bayer(header)
    if pattern and pixels.ndim == 2:
        return intensity(reconstruct(pixels, pattern, "bilinear"))
    return intensity(pixels)


def summarize(path):
    pixels, header = read_image(path)
    height, width = pixels.shape[-2:]
    quality = measure(light_plane(pixels, header), number(header, "SATURATE", "SATLEVEL"))
    rows = [("文件", path.name), ("分辨率", f"{width} × {height} px"),
            ("检测到的星点", str(len(quality.stars))),
            ("星点 FWHM 中位数", f"{quality.fwhm:.2f} px" if quality.fwhm else "星点不足")]
    if "DATE-OBS" in header:
        rows.append(("观测时间（FITS）", str(header["DATE-OBS"])))
    if "AWNIGHT" in header:
        rows.append(("拍摄日", str(header["AWNIGHT"])))
    if "FILTER" in header:
        rows.append(("波段", str(header["FILTER"])))
    if (total := number(header, "TOTEXP")) is not None:
        rows.append(("总输入曝光", f"{total:g} s"))
    if (exposure := number(header, "EXPTIME", "EXPOSURE")) is not None:
        rows.append(("曝光（FITS）", f"{exposure:g} s"))
    wcs = celestial_wcs(header)
    if wcs is None:
        rows.append(("天球坐标", "FITS 中没有可用 WCS，可尝试离线解算。"))
        return rows, False
    x, y = (width - 1) / 2, (height - 1) / 2
    center = wcs.pixel_to_world(x, y).icrs
    right = wcs.pixel_to_world(x + 1, y).icrs
    up = wcs.pixel_to_world(x, y + 1).icrs
    sx, sy = center.separation(right).arcsec, center.separation(up).arcsec
    if not np.isfinite([center.ra.deg, center.dec.deg, sx, sy]).all() or min(sx, sy) <= 0:
        rows.append(("天球坐标", "WCS 无法转换到有效坐标，可尝试离线解算。"))
        return rows, False
    horizontal = wcs.pixel_to_world(-.5, y).separation(wcs.pixel_to_world(width - .5, y)).deg
    vertical = wcs.pixel_to_world(x, -.5).separation(wcs.pixel_to_world(x, height - .5)).deg
    rows += [
        ("图像中心赤经（ICRS）", center.ra.to_string(unit="hour", sep=":", precision=2, pad=True)),
        ("图像中心赤纬（ICRS）", center.dec.to_string(unit="deg", sep=":", precision=1, alwayssign=True, pad=True)),
        ("中心像元比例", f"{sx:.4f} × {sy:.4f} ″/px"),
        ("视场", f"{horizontal:.4f}° × {vertical:.4f}°"),
        ("图像上方向位置角", f"{center.position_angle(up).deg:.2f}°（北向东）"),
    ]
    if quality.fwhm:
        rows.append(("角秒 FWHM", f"{quality.fwhm * np.sqrt(sx * sy):.2f} ″"))
    return rows, True


def solve(path, destination, cancel, index_directory=None, scale=None):
    binary = which("solve-field")
    if not binary:
        raise ValueError("未找到 Astrometry.net 的 solve-field。请安装程序并配置本地星表索引。")
    pixels, header = read_image(path)
    destination = Path(destination)
    with tempfile.TemporaryDirectory(prefix=".astroweave-solve-", dir=destination) as work_dir:
        temp = Path(work_dir)
        source = temp / "image.fits"
        fits.PrimaryHDU(data=light_plane(pixels, header)).writeto(source)
        command = [binary, "--overwrite", "--no-plots", "--no-verify", "--cpulimit", "180",
                   "--dir", str(temp), "--new-fits", "none", "--wcs", str(temp / "image.wcs")]
        if index_directory:
            index = Path(index_directory).resolve()
            if not index.is_dir() or not any(index.glob("index-*.fits")):
                raise ValueError("所选索引目录下找不到 index-*.fits。")
            from shutil import copy2
            local = temp / "indexes"
            local.mkdir()
            for file in index.glob("index-*.fits"):
                if file.is_file():
                    try:
                        (local / file.name).symlink_to(file)
                    except OSError:
                        # Native Windows installations may restrict creating symlinks.
                        copy2(file, local / file.name)
            config = temp / "astrometry.cfg"
            config.write_text("inparallel\nadd_path indexes\nautoindex\n", encoding="utf-8")
            command += ["--backend-config", str(config)]
        if scale and scale > 0:
            command += ["--scale-units", "arcsecperpix", "--scale-low", str(.8 * scale),
                        "--scale-high", str(1.2 * scale)]
        command.append(str(source))
        environment = os.environ.copy()
        environment["PATH"] = os.pathsep.join((str(Path(sys.executable).parent),
                                              environment.get("PATH", "")))
        with (temp / "solver.log").open("w+", encoding="utf-8") as log:
            with subprocess.Popen(command, cwd=temp, env=environment, stdout=log, stderr=subprocess.STDOUT,
                                  start_new_session=os.name == "posix") as process:
                deadline = monotonic() + 215
                while process.poll() is None:
                    if cancel.wait(.2) or monotonic() >= deadline:
                        if os.name == "posix":
                            os.killpg(process.pid, signal.SIGTERM)
                        else:
                            process.terminate()
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            if os.name == "posix":
                                os.killpg(process.pid, signal.SIGKILL)
                            else:
                                process.kill()
                        raise ValueError("解算已取消。" if cancel.is_set() else "离线解算超时。")
                if not (temp / "image.wcs").is_file() or process.returncode:
                    log.seek(0)
                    details = "\n".join(log.read().splitlines()[-7:])
                    raise ValueError(f"未解出有效天球坐标。请检查本地索引、视场和像元比例。\n{details}")
        wcs = celestial_wcs(fits.getheader(temp / "image.wcs"))
        if wcs is None:
            raise ValueError("解算输出缺少有效 WCS。")
        replace_wcs(header, wcs)
        header.add_history("Celestial WCS solved by Astrometry.net via AstroWeave.")
        return save_solved(pixels, header, destination, cancel)


def nova_request(endpoint, data=None, content_type=None):
    from urllib.error import URLError
    from urllib.request import Request, urlopen

    url = f"https://nova.astrometry.net/{endpoint}"
    headers = {"User-Agent": "AstroWeave/0.3"}
    if content_type is not None:
        headers["Content-Type"] = content_type
    try:
        with urlopen(Request(url, data=data, headers=headers), timeout=15) as response:
            return response.read(1024 * 1024)
    except (OSError, URLError) as error:
        raise ValueError(f"Astrometry.net 通信失败（{error}）。") from error


def solve_online(path, destination, key, scale, cancel, progress):
    from io import BytesIO
    import json
    from urllib.parse import urlencode

    pixels, header = read_image(path)
    quality = measure(light_plane(pixels, header), number(header, "SATURATE", "SATLEVEL"))
    if len(quality.stars) < 10:
        raise ValueError("检测到的可用星点少于 10 个，无法提交在线解算。")
    if cancel.is_set():
        raise ValueError("已取消。")
    data = urlencode({"request-json": json.dumps({"apikey": key})}).encode("ascii")
    session = json.loads(nova_request("api/login", data, "application/x-www-form-urlencoded"))
    if session.get("status") != "success" or not session.get("session"):
        raise ValueError("Astrometry.net 登录失败。请核对官网个人账户中的 API Key。")
    height, width = pixels.shape[-2:]
    options = {"session": session["session"], "publicly_visible": "n",
               "allow_commercial_use": "n", "allow_modifications": "n",
               "image_width": width, "image_height": height, "crpix_center": True}
    if scale and scale > 0:
        options.update(scale_units="arcsecperpix", scale_type="ul",
                       scale_lower=.8 * scale, scale_upper=1.2 * scale)
    rows = quality.stars + 1  # FITS coordinates use 1-based pixel centers.
    buffer = BytesIO()
    table = fits.BinTableHDU.from_columns([
        fits.Column(name="X", format="D", array=rows[:, 0]),
        fits.Column(name="Y", format="D", array=rows[:, 1]),
    ])
    table.header["IMAGEW"] = width
    table.header["IMAGEH"] = height
    fits.HDUList([fits.PrimaryHDU(), table]).writeto(buffer)
    boundary = f"AstroWeave-{uuid4().hex}"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"request-json\"\r\n"
            f"Content-Type: text/plain\r\n\r\n{json.dumps(options)}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"sources.xyls\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n").encode("ascii") + buffer.getvalue()
    body += f"\r\n--{boundary}--\r\n".encode("ascii")
    if cancel.is_set():
        raise ValueError("已取消。")
    progress(f"Astrometry.net 提交 {len(rows)} 个星点坐标")
    submission = json.loads(nova_request("api/upload", body, f"multipart/form-data; boundary={boundary}"))
    if submission.get("status") != "success" or not submission.get("subid"):
        raise ValueError("Astrometry.net 未接受星点列表，请检查服务状态或改用离线解算。")
    submission_id = int(submission["subid"])
    progress(f"Astrometry.net 正在排队或解算  ·  提交号 {submission_id}")
    deadline = monotonic() + 190
    while monotonic() < deadline:
        if cancel.wait(3):
            raise ValueError("已停止等待在线解算结果。Astrometry.net 可能继续处理已提交的星点。")
        status = json.loads(nova_request(f"api/submissions/{submission_id}"))
        jobs = [int(job) for job in status.get("jobs", []) if job]
        calibrated = status.get("job_calibrations", [])
        if calibrated:
            job_id = int(calibrated[0][0])
            raw = nova_request(f"wcs_file/{job_id}")
            with fits.open(BytesIO(raw), memmap=False) as hdus:
                wcs = celestial_wcs(hdus[0].header)
            if wcs is None:
                raise ValueError("Astrometry.net 下载的结果缺少有效 WCS。")
            replace_wcs(header, wcs)
            header.add_history(f"Astrometry.net Nova solution, job {job_id}.")
            return save_solved(pixels, header, destination, cancel)
        if jobs:
            states = [json.loads(nova_request(f"api/jobs/{job}")).get("status") for job in jobs]
            if states and all(state == "failure" for state in states):
                raise ValueError(f"Astrometry.net 未找到解（提交号 {submission_id}）。请核对像元比例、星点或试用本地索引。")
        elif status.get("processing_finished"):
            raise ValueError(f"Astrometry.net 没有生成解算任务（提交号 {submission_id}）。")
    raise ValueError(f"等待 Astrometry.net 超时（提交号 {submission_id}）。可以稍后在官网查询任务。")


def save_solved(pixels, header, destination, cancel):
    if cancel.is_set():
        raise ValueError("已取消。")
    header["AWPROD"] = "WCS"
    destination = Path(destination)
    with tempfile.TemporaryDirectory(prefix=".astroweave-solve-", dir=destination) as temporary:
        scratch = Path(temporary) / "solved.fits"
        output = destination / f"astrometry-{uuid4().hex[:10]}.fits"
        write_image(scratch, pixels, header)
        if cancel.is_set():
            raise ValueError("已取消。")
        scratch.replace(output)
    return output
