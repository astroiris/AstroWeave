"""Readbacks from PHD2's guide camera and timing of consecutive mount guide steps."""

from collections import deque
from math import isfinite
from statistics import median


CAMERA_METHODS = ("get_camera_binning", "get_camera_frame_size", "get_use_subframes",
                  "get_limit_frame", "get_pixel_scale")


def active_ao_name(equipment):
    ao = equipment.get("ao") or equipment.get("AO")
    if isinstance(ao, dict) and ao.get("connected") is True:
        return ao.get("name") or None
    return None


def primary_guide_axes(event, ao_name):
    if ao_name:
        if "Pos" in event and event.get("Mount") == ao_name:
            return "dx", "dy"
    elif "Pos" not in event:
        return "RADistanceRaw", "DECDistanceRaw"
    return None


CAMERA_HELP = (
    "BIN2\n在 PHD2 为 BIN2 建立单独的设备配置。连接导星相机，在高级设置 → 相机 → "
    "Binning 中选择 2。可选倍率取决于相机驱动。为新配置准备暗场并重新校准。"
    "在 AstroWeave 的设置 → 设备默认值 → 导星中可选用这套配置。\n\n"
    "读出位深\n使用 PHD2 的 ZWO 原生驱动时，断开导星相机，在连接设备窗口的相机属性中"
    "选择 8-bit 或 16-bit，再连接。其他驱动提供的模式可能不同。PHD2 的远程接口未提供位深回读。\n\n"
    "子帧与多星\n在高级设置 → 相机中启用子帧后，选定导星星时可以只下载星点附近的区域。"
    "子帧用于单星导星，多星导星需要关闭子帧。\n\n"
    "评估效果\n比较同一曝光和相近天况下的实测导星周期、信噪比与角秒 RMS。"
    "较短的周期可能跟随视宁度波动，较大的合并像素也会降低空间采样。"
)


class GuideCameraReadout:
    def __init__(self):
        self.binning = None
        self.frame_size = None
        self.subframes = None
        self.limit_frame = None
        self.pixel_scale = None
        self.intervals = deque(maxlen=12)
        self.last_step = None

    def reply(self, method, value):
        if method == "get_camera_binning":
            self.binning = value if type(value) is int and value > 0 else None
        elif method == "get_camera_frame_size":
            valid = (isinstance(value, list) and len(value) == 2
                     and all(type(n) is int and n > 0 for n in value))
            self.frame_size = tuple(value) if valid else None
        elif method == "get_use_subframes":
            self.subframes = value if isinstance(value, bool) else None
        elif method == "get_limit_frame":
            roi = value.get("roi") if isinstance(value, dict) else None
            valid = (isinstance(roi, list) and len(roi) == 4 and all(type(n) is int for n in roi)
                     and min(roi[:2]) >= 0 and min(roi[2:]) > 0)
            self.limit_frame = tuple(roi) if valid else None
        elif method == "get_pixel_scale":
            valid = type(value) in (int, float) and isfinite(value) and value > 0
            self.pixel_scale = value if valid else None

    def reset_cadence(self):
        self.last_step = None
        self.intervals.clear()

    def observe_step(self, message):
        frame, timestamp = message.get("Frame"), message.get("Time")
        if type(frame) is not int or type(timestamp) not in (int, float) or not isfinite(timestamp):
            self.reset_cadence()
            return
        if self.last_step:
            previous, start = self.last_step
            if frame == previous + 1 and timestamp > start:
                self.intervals.append(timestamp - start)
            else:
                self.reset_cadence()
        self.last_step = frame, timestamp

    def description(self, exposure):
        fields = [f"BIN{self.binning}" if self.binning else "BIN 未报告"]
        if self.frame_size:
            fields.append(f"画幅 {self.frame_size[0]} × {self.frame_size[1]} px")
        if self.pixel_scale:
            fields.append(f"{self.pixel_scale:.2f}″/px")
        fields.append({True: "子帧已启用", False: "子帧已关闭", None: "子帧状态未知"}[self.subframes])
        if self.limit_frame:
            x, y, w, h = self.limit_frame
            fields.append(f"限定区域 ({x}, {y}) · {w} × {h} px")
        if exposure is not None:
            fields.append(f"曝光 {exposure:g} s")
        if self.intervals:
            period = median(self.intervals)
            fields.append(f"导星周期 {period:.2f} s（{1 / period:.2f} Hz）")
        return "  ·  ".join(fields)
