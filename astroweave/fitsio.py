"""FITS image and celestial coordinates shared by reduction and astrometry."""

import re
import warnings

import numpy as np
from astropy.io import fits
from astropy.wcs import FITSFixedWarning, WCS

# Primary celestial WCS cards, including SIP terms and legacy linear matrices.
WCS_KEY = re.compile(
    r"^(WCSAXES|WCSNAME|RADESYS|RADECSYS|EQUINOX|LONPOLE|LATPOLE|"
    r"(CTYPE|CUNIT|CNAME|CRPIX|CRVAL|CDELT|CROTA)\d+|"
    r"(CD|PC|PV|PS)\d+_\d+|"
    r"(A|B|AP|BP)_(ORDER|DMAX|\d+_\d+)|"
    r"(CPDIS|CQDIS|D2IMDIS|DP|DQ|D2IM)\d+(\.\w+)?)$"
)


def image_header(path):
    with fits.open(path, memmap=False) as hdus:
        for hdu in hdus:
            if hdu.is_image and hdu.header.get("NAXIS") in (2, 3):
                header = hdu.header.copy()
                if hdu is not hdus[0]:
                    for key in hdus[0].header:
                        if key and key not in header and key not in ("COMMENT", "HISTORY"):
                            header[key] = hdus[0].header[key]
                return header
    raise ValueError(f"{path.name} 没有可读的二维 FITS 图像。")


def read_image(path, native=False):
    with fits.open(path, memmap=False) as hdus:
        for hdu in hdus:
            if not hdu.is_image or hdu.header.get("NAXIS") not in (2, 3):
                continue
            # Save metadata before Astropy applies BZERO and BSCALE to the data.
            header = hdu.header.copy()
            if hdu is not hdus[0]:
                for key in hdus[0].header:
                    if key and key not in header and key not in ("COMMENT", "HISTORY"):
                        header[key] = hdus[0].header[key]
            pixels = np.asarray(hdu.data, dtype=None if native else np.float32)
            if pixels.ndim != 2 and (pixels.ndim != 3 or pixels.shape[0] != 3):
                raise ValueError(f"{path.name} 需要二维 FITS 或三个颜色通道的 FITS。")
            if min(pixels.shape[-2:]) < 2:
                raise ValueError(f"{path.name} 图像尺寸太小。")
            return pixels, header
    raise ValueError(f"{path.name} 没有可读的 FITS 像素。")


def number(header, *keys):
    for key in keys:
        try:
            value = float(header[key])
            if np.isfinite(value):
                return value
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return None


def celestial_wcs(header):
    if not header.get("CTYPE1") or not header.get("CTYPE2"):
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FITSFixedWarning)
            wcs = WCS(header, naxis=2, relax=True)
        if wcs.has_celestial and np.isfinite(wcs.pixel_scale_matrix).all():
            if not np.isclose(np.linalg.det(wcs.pixel_scale_matrix), 0, atol=1e-20):
                return wcs
    except (ValueError, TypeError, KeyError):
        pass
    return None


def clear_wcs(header):
    for key in list(header):
        if WCS_KEY.fullmatch(key):
            del header[key]


def replace_wcs(header, wcs):
    clear_wcs(header)
    header.update(wcs.to_header(relax=True))


def superpixel_header(header):
    """Map each output pixel center to the center of its input 2×2 block."""
    wcs = celestial_wcs(header)
    if wcs is None or wcs.has_distortion:
        # SIP/reference lookup coefficients require a separate rescaling.
        clear_wcs(header)
        if wcs is not None:
            header.add_history("AstroWeave removed the WCS with distortion after 2x2 superpixel.")
        for key in ("PIXSCALE", "SECPIX", "SCALE", "XPIXSZ", "YPIXSZ", "PIXSIZE"):
            if key in header:
                del header[key]
        return
    wcs.wcs.crpix = (wcs.wcs.crpix + 0.5) / 2
    if wcs.wcs.has_cd():
        wcs.wcs.cd *= 2
    else:
        wcs.wcs.cdelt *= 2
    replace_wcs(header, wcs)
    for key in ("PIXSCALE", "SECPIX", "SCALE", "XPIXSZ", "YPIXSZ", "PIXSIZE"):
        if key in header:
            del header[key]


def write_image(path, data, header):
    header = header.copy()
    for key in ("BSCALE", "BZERO", "BLANK", "DATAMIN", "DATAMAX", "CHECKSUM", "DATASUM"):
        header.pop(key, None)
    fits.PrimaryHDU(data=np.asarray(data, dtype=np.float32), header=header).writeto(path, checksum=True)


def intensity(data):
    if data.ndim == 2:
        return data
    return (data[0] + 2 * data[1] + data[2]) / 4


def is_tiff(path):
    return path.suffix.casefold() in {".tif", ".tiff"}


def read_science_image(path, native=False):
    """Read a FITS or single-image TIFF in FITS spatial order."""
    if not is_tiff(path):
        return read_image(path, native=native)
    import tifffile

    with tifffile.TiffFile(path) as file:
        if len(file.series) != 1 or len(file.series[0].levels) != 1:
            raise ValueError(f"{path.name} 需要单张 TIFF，图层和金字塔 TIFF 暂不可处理。")
        series = file.series[0]
        if series.axes not in {"YX", "YXS", "SYX"}:
            raise ValueError(f"{path.name} 需要灰度或 RGB TIFF。")
        data = series.asarray()
        if series.axes == "YXS":
            data = np.moveaxis(data, -1, 0)
        if data.ndim == 3 and data.shape[0] not in (3, 4):
            raise ValueError(f"{path.name} 的颜色通道数不受支持。")
        if data.ndim == 3 and data.shape[0] == 4:
            data = data[:3]
        if data.ndim == 3 and file.pages[0].photometric.name != "RGB":
            raise ValueError(f"{path.name} 不是 RGB TIFF。")
    pixels = np.ascontiguousarray(data[..., ::-1, :], dtype=None if native else np.float32)
    header = fits.Header()
    if pixels.ndim == 3:
        header["COLORTYP"] = "RGB"
    return pixels, header
