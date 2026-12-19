"""Linear Bayer reconstruction on the stored FITS pixel grid."""

import numpy as np
from scipy.ndimage import convolve

PATTERNS = ("RGGB", "BGGR", "GRBG", "GBRG")
ALGORITHMS = {
    "bilinear": ("双线性", "用相邻同色像素插值，速度快、结果稳定。细星点和锐利边缘容易被抹平。"),
    "malvar": ("Malvar–He–Cutler", "5×5 滤波器用跨通道梯度修正插值，通常能保留更多细节。饱和星点或高反差边缘附近可能出现振铃或伪色。"),
    "superpixel": ("超像素（2×2）", "每组 2×2 像素直接取 R、B 和两个 G 的平均。避免跨组插值，宽高各减半，细节和采样分辨率随之降低。"),
}
GREEN = np.array([
    [0, 0, -1, 0, 0], [0, 0, 2, 0, 0], [-1, 2, 4, 2, -1],
    [0, 0, 2, 0, 0], [0, 0, -1, 0, 0],
], dtype=np.float32) / 8
ACROSS = np.array([
    [0, 0, 0.5, 0, 0], [0, -1, 0, -1, 0], [-1, 4, 5, 4, -1],
    [0, -1, 0, -1, 0], [0, 0, 0.5, 0, 0],
], dtype=np.float32) / 8
OPPOSITE = np.array([
    [0, 0, -1.5, 0, 0], [0, 2, 0, 2, 0], [-1.5, 0, 6, 0, -1.5],
    [0, 2, 0, 2, 0], [0, 0, -1.5, 0, 0],
], dtype=np.float32) / 8
CROSS = np.array([[0, 1, 0], [1, 4, 1], [0, 1, 0]], dtype=np.float32)
BILINEAR = np.array([[1, 2, 1], [2, 4, 2], [1, 2, 1]], dtype=np.float32)


def identify_bayer(header):
    """Return an effective pattern and a file type from explicit FITS metadata."""
    if str(header.get("NAXIS", "")) == "3" and str(header.get("NAXIS3", "")) == "3":
        return None, "rgb"
    declared = str(header.get("BAYERPAT", "")).strip().upper().replace(" ", "")
    if declared in PATTERNS:
        def parity(key):
            try:
                return int(header.get(key, 0)) % 2
            except (ValueError, TypeError):
                return 0
        x, y = parity("XBAYROFF"), parity("YBAYROFF")
        return "".join(declared[((row + y) % 2) * 2 + (col + x) % 2]
                       for row in range(2) for col in range(2)), "bayer"
    color = str(header.get("COLORTYP", "")).strip().upper()
    if declared and declared not in {"NONE", "MONO", "MONOCHROME"}:
        return None, "unknown-color"
    if color in {"COLOR", "COLOUR", "CFA", "BAYER", "OSC", "RGB"}:
        return None, "unknown-color"
    return None, "mono"


def bayer_sites(pattern):
    return {channel: [(index // 2, index % 2) for index, value in enumerate(pattern) if value == channel]
            for channel in "RGB"}


def reconstruct(raw, pattern, method):
    if pattern not in PATTERNS or raw.ndim != 2 or min(raw.shape) < 2:
        raise ValueError("解拜尔需要二维图像和有效的 2×2 拜耳阵列。")
    sites = bayer_sites(pattern)
    if method == "superpixel":
        height, width = (length // 2 * 2 for length in raw.shape)
        plane = raw[:height, :width]
        return np.stack([sum(plane[y::2, x::2] for y, x in sites[channel]) / len(sites[channel])
                         for channel in "RGB"])

    if method == "bilinear":
        output = []
        for channel in "RGB":
            mask = np.zeros(raw.shape, dtype=bool)
            for y, x in sites[channel]:
                mask[y::2, x::2] = True
            valid = mask & np.isfinite(raw)
            kernel = CROSS if channel == "G" else BILINEAR
            values = convolve(np.where(valid, raw, 0), kernel, mode="mirror")
            coverage = convolve(valid.astype(np.float32), kernel, mode="mirror")
            result = np.full(raw.shape, np.nan, dtype=np.float32)
            np.divide(values, coverage, out=result, where=coverage > 0)
            result[mask] = raw[mask]
            output.append(result)
        return np.stack(output)

    if method != "malvar":
        raise ValueError("未知的解拜尔算法。")

    output = np.empty((3, *raw.shape), dtype=np.float32)
    for kernel, instruction in (
        (GREEN, "green"), (ACROSS, "horizontal"), (ACROSS.T, "vertical"), (OPPOSITE, "opposite"),
    ):
        values = convolve(raw, kernel, mode="mirror")
        if instruction == "green":
            for channel in "RB":
                (y, x), = sites[channel]
                output[1, y::2, x::2] = values[y::2, x::2]
        else:
            for index, channel, other in ((0, "R", "B"), (2, "B", "R")):
                (y, x), = sites[channel]
                if instruction == "horizontal":
                    x = 1 - x
                elif instruction == "vertical":
                    y = 1 - y
                else:
                    (y, x), = sites[other]
                output[index, y::2, x::2] = values[y::2, x::2]
    for index, channel in enumerate("RGB"):
        for y, x in sites[channel]:
            output[index, y::2, x::2] = raw[y::2, x::2]
    return output
