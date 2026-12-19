"""Validate and share observing sequence definitions between interfaces."""

from math import isfinite

from .observing import STEP_NAMES
from .parameters import BINNING, Parameter as P

EXPOSURE = (
    P("target", "目标名称", ""), P("frame", "帧类型", "LIGHT", choices=("LIGHT", "DARK", "FLAT", "BIAS")),
    P("exposure", "曝光时间", 1.0, .000001, 3600, " s"),
    P("gain", "增益", -1, -1, 2000, zero_text="跟随驱动"),
    P("offset", "偏置", -1, -1, 1024, zero_text="跟随驱动"),
    P("binning", "像素合并", "1×1", choices=BINNING),
)
FILTER_FIELD = P("filter_slot", "滤镜槽位", 0, 0, 16, zero_text="保持当前滤镜")
STEP_FIELDS = {
    "expose": EXPOSURE + (FILTER_FIELD, P("count", "帧数", 1, 1, 10000),
                         P("delay", "帧间延时", 0.0, 0, 3600, " s"),
                         P("dither_every", "每几帧抖动", 0, 0, 10000, zero_text="关闭")),
    "goto": (P("target", "目标名称", ""), P("ra", "赤经 · ICRS", 0.0, 0, 359.999, " °"),
             P("dec", "赤纬 · ICRS", 0.0, -90, 90, " °")),
    "filter": (P("slot", "滤镜槽位", 1, 1, 16),),
    "focus": (P("position", "目标步数", 0, 0, 1000000, " 步"),),
    "frame": (P("angle", "机械角度", 0.0, 0, 359.999, " °"),),
    "cool": (P("temperature", "目标温度", -10.0, -50, 40, " °C"),),
    "wait": (P("seconds", "等待时间", 5.0, 0, 3600, " s"),),
}


def normalize_steps(steps):
    if not isinstance(steps, list):
        raise ValueError
    if any(not isinstance(step, dict) or not isinstance(step.get("kind"), str)
           or step["kind"] not in STEP_NAMES for step in steps):
        raise ValueError
    normalized = []
    for step in steps:
        kind = step["kind"]
        fields = {}
        parameters = STEP_FIELDS.get(kind, ())
        if kind == "timed_target":
            parameters = STEP_FIELDS["expose"] + STEP_FIELDS["goto"][1:] + (
                P("start", "", 0, 0, 4102444800), P("deadline", "", 0, 0, 4102444800),
                P("guided", "", False), P("adaptive", "", False), P("unpark", "", False),
                P("latitude", "", 0., -90, 90), P("longitude", "", 0., -180, 180))
            if any(p.key not in step for p in parameters) or step["frame"] != "LIGHT":
                raise ValueError
        for parameter in parameters:
            value = step.get(parameter.key, parameter.default)
            if parameter.choices and value not in parameter.choices:
                raise ValueError
            if isinstance(parameter.default, str):
                if not isinstance(value, str):
                    raise ValueError
            elif isinstance(parameter.default, bool):
                if type(value) is not bool:
                    raise ValueError
            elif (type(value) not in (int, float) or not isfinite(value)
                  or value < parameter.minimum
                  or (parameter.key != "exposure" and
                      value > (100000 if parameter.key == "gain" else parameter.maximum))
                  or isinstance(parameter.default, int) and type(value) is not int):
                raise ValueError
            fields[parameter.key] = value
        if kind == "timed_target" and fields["start"] >= fields["deadline"]:
            raise ValueError
        if kind == "goto" and "center" in step:
            if type(step["center"]) is not bool:
                raise ValueError
            fields["center"] = step["center"]
        normalized.append({"kind": kind, **fields})
    return normalized
