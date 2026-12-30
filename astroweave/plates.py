"""Load images for inspection and solve their sky coordinates locally."""

from dataclasses import replace
import os
from pathlib import Path
import re
from shutil import which
import signal
from subprocess import Popen, TimeoutExpired
from tempfile import TemporaryDirectory
from time import monotonic

from astropy.io import fits
from astropy.wcs import WCS
import numpy as np
from PyQt6.QtGui import QImage
import tifffile

from .exposure import CameraFrame, decode_frame, prepare_frame
from .indi import EquipmentError, check_cancel, MAX_BLOB


CELESTIAL_KEYWORD = re.compile(
    r"(?:WCSAXES|WCSNAME|RADESYS|RADECSYS|EQUINOX|LONPOLE|LATPOLE|"
    r"(?:CTYPE|CUNIT|CRVAL|CRPIX|CDELT|CROTA)[12]|(?:CD|PC|PV|PS)[12]_\d+|"
    r"(?:A|B|AP|BP)_(?:ORDER|DMAX|\d+_\d+)|"
    r"(?:CPDIS|CQDIS|CPERR|CQERR|DP|DQ|D2IMDIS|D2IMERR|D2IM)[12](?:\..*)?|"
    r"PLTRA[HMS]|PLTDEC(?:SN|[DMS])|CNPIX[12]|[XY]PIXELSZ|PPO\d+|AMD[XY]\d+)"
)


def read_image(path, stretch):
    path = Path(path)
    if path.stat().st_size > MAX_BLOB:
        raise ValueError("超出单张图像的大小限制")
    suffix = path.suffix.lower()
    if suffix in (".fit", ".fits", ".fts", ".fz"):
        return decode_frame(path.read_bytes(), stretch)
    if suffix in (".tiff", ".tif"):
        with tifffile.TiffFile(path) as tiff:
            series = tiff.series[0]
            if len(series.shape) > 3 or np.prod(series.shape) * series.dtype.itemsize > MAX_BLOB:
                raise ValueError("请选择单张 TIFF 图像")
            data = series.asarray()
            if series.axes == "YXS" and data.shape[2] in (3, 4):
                data = np.moveaxis(data[:, :, :3], -1, 0)
            elif series.axes == "SYX":
                data = data[:3]
            elif data.ndim != 2:
                raise ValueError("请选择灰度或 RGB TIFF 图像")
        return prepare_frame(np.ascontiguousarray(data[..., ::-1, :]), stretch)
    image = QImage(str(path))
    if image.isNull():
        raise ValueError("无法读取图像。支持 FITS、TIFF、JPEG 和 PNG")
    if image.sizeInBytes() > MAX_BLOB:
        raise ValueError("超出单张图像的大小限制")
    width, height = image.width(), image.height()
    dtype = np.uint8
    if image.format() == QImage.Format.Format_Grayscale16:
        mode, channels, dtype = QImage.Format.Format_Grayscale16, 1, np.uint16
    elif image.format() in (QImage.Format.Format_Grayscale8, QImage.Format.Format_Mono,
                            QImage.Format.Format_MonoLSB):
        mode, channels = QImage.Format.Format_Grayscale8, 1
    elif image.depth() == 64:
        mode, channels, dtype = QImage.Format.Format_RGBA64, 4, np.uint16
    else:
        mode, channels = QImage.Format.Format_RGB888, 3
    image = image.convertToFormat(mode)
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    pixels = np.frombuffer(bits, dtype=dtype).reshape(height, -1)[:, :width * channels][::-1]
    if channels > 1:
        pixels = np.moveaxis(pixels.reshape(height, width, channels)[:, :, :3], -1, 0)
    return prepare_frame(pixels.copy(), stretch)


def center_and_scale(frame):
    height, width = frame.pixels.shape[-2:]
    x, y = (width - 1) / 2, (height - 1) / 2
    center = frame.wcs.pixel_to_world(x, y).icrs
    x_scale = center.separation(frame.wcs.pixel_to_world(x + 1, y)).arcsec
    y_scale = center.separation(frame.wcs.pixel_to_world(x, y + 1)).arcsec
    return center, x_scale, y_scale


def header_scale(frame):
    try:
        size = float(frame.header["XPIXSZ"])
        focal = float(frame.header["FOCALLEN"])
    except (KeyError, TypeError, ValueError):
        return None
    return 206.264806 * size / focal if size > 0 and focal > 0 else None


def local_solver():
    solver = which("solve-field")
    if not solver:
        raise EquipmentError("未安装 Astrometry.net 本地解算器（solve-field）")
    return solver


def solver_indexes(folder):
    path = Path(folder).expanduser().resolve()
    indexes = sorted(index for index in path.glob("index-*.fits") if index.is_file())
    if not indexes:
        raise EquipmentError("所选目录中找不到 index-*.fits")
    return indexes


def check_solver(folder):
    local_solver()
    if folder:
        solver_indexes(folder)


def solve_image(frame: CameraFrame, cancel, progress, index_folder="", hint=None, *, force=False, scale=None):
    check_cancel(cancel)
    if frame.wcs is not None and not force:
        return frame
    solver = local_solver()
    with TemporaryDirectory(prefix="astroweave-solve-") as directory:
        root = Path(directory)
        source = root / "image.fits"
        solution = root / "solution.wcs"
        pixels = frame.pixels
        # Astrometry.net extracts stars from a single intensity plane.
        mono = pixels.astype(np.float32).mean(axis=0) if pixels.ndim == 3 else pixels
        fits.PrimaryHDU(mono).writeto(source)
        args = [solver, "--no-plots", "--overwrite", "--no-verify", "--dir", directory,
                "--wcs", str(solution), "--new-fits", "none", "--cpulimit", "90",
                "--downsample", "2" if max(mono.shape) > 2000 else "1"]
        if index_folder:
            indexes = solver_indexes(index_folder)
            if os.name == "nt":
                index_path = indexes[0].parent
            else:
                index_path = root / "indexes"
                index_path.mkdir()
                for index in indexes:
                    (index_path / index.name).symlink_to(index)
            config = root / "indexes.cfg"
            config.write_text(f"add_path {index_path}\nautoindex\n", encoding="utf-8")
            args += ["--backend-config", str(config)]
        if hint is not None:
            args += ["--ra", str(hint[0]), "--dec", str(hint[1]), "--radius", "12"]
        if scale:
            args += ["--scale-units", "arcsecperpix", "--scale-low", str(scale * .75),
                     "--scale-high", str(scale * 1.25)]
        log = root / "solver.log"
        progress("Astrometry.net 正在解算星点…")
        with log.open("wb") as output:
            process = Popen([*args, str(source)], stdout=output, stderr=output, start_new_session=os.name != "nt")
            try:
                deadline = monotonic() + 105
                while process.poll() is None:
                    check_cancel(cancel)
                    if monotonic() >= deadline:
                        raise EquipmentError("解算超时。请检查索引视场或提供大致指向")
                    cancel.wait(.15)
            finally:
                if process.poll() is None:
                    if os.name == "nt":
                        process.terminate()
                    else:
                        os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=2)
                    except TimeoutExpired:
                        if os.name == "nt":
                            process.kill()
                        else:
                            os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
        check_cancel(cancel)
        if not solution.is_file():
            with log.open("rb") as output:
                output.seek(max(0, log.stat().st_size - 8192))
                diagnostics = output.read().decode(errors="replace")
            lines = [line.strip() for line in diagnostics.splitlines() if line.strip()]
            detail = lines[-1] if lines else f"退出码 {process.returncode}"
            raise EquipmentError(f"未找到解。请检查曝光星点和索引覆盖范围。{detail}")
        header = fits.getheader(solution)
        # solve-field outputs a header-only HDU. Its NAXIS=0 describes
        # that file, not the detector to which the solution applies.
        if header.get("NAXIS") == 0:
            header.update(NAXIS=2, NAXIS1=mono.shape[1], NAXIS2=mono.shape[0])
        result = WCS(header).celestial
        if not result.has_celestial:
            raise EquipmentError("解算器未返回有效的天球坐标")
        return replace(frame, wcs=result)


def write_solved_fits(frame, path):
    header = frame.header.copy()
    if frame.wcs is not None:
        # Keep capture metadata while replacing earlier coordinate and distortion cards.
        for key in set(header):
            if CELESTIAL_KEYWORD.fullmatch(key):
                header.remove(key, remove_all=True)
        header.update(frame.wcs.to_header(relax=True))
    fits.PrimaryHDU(frame.pixels, header=header).writeto(path, overwrite=False, checksum=True)
