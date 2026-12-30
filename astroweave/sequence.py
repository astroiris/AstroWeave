"""Validate and share observing sequence definitions between interfaces."""

import json
from math import isfinite
from threading import TIMEOUT_MAX

from .observing import STEP_NAMES
from .parameters import BINNING, Parameter as P
from .visibility import SUN_LIMITS

CAMERA_CONTROLS = {"gain", "offset", "binning"}
# The camera's advertised limits take precedence over the editor's fallback
# slider ranges. Never accept durations too large for a system wait.
PLAN_MAXIMUM = {"exposure": TIMEOUT_MAX, "gain": 100000}

EXPOSURE = (
    P("target", "目标名称", ""), P("frame", "帧类型", "LIGHT", choices=("LIGHT", "DARK", "FLAT", "BIAS")),
    P("exposure", "曝光时间", 1.0, .000001, 86400, " s"),
    P("gain", "增益", -1, -1, 2000, zero_text="跟随驱动"),
    P("offset", "偏置", -1, -1, 1024, zero_text="跟随驱动"),
    P("binning", "像素合并", "1×1", choices=BINNING),
)
FILTER_FIELD = P("filter_slot", "滤镜槽位", 0, 0, 16, zero_text="保持当前滤镜")
SKY_FIELDS = (
    P("min_altitude", "", 30., 5, 85), P("sun_limit", "", -12, -18, -6),
    P("elevation", "", 0., -500, 9000), P("planned_seconds", "", 1, 1, 86400),
    P("center", "", False),
)
STEP_FIELDS = {
    "expose": EXPOSURE + (FILTER_FIELD, P("count", "帧数", 1, 1, 10000),
                         P("delay", "帧间延时", 0.0, 0, 3600, " s"),
                         P("dither_every", "每几帧抖动", 0, 0, 10000, zero_text="关闭")),
    "goto": (P("target", "目标名称", ""), P("ra", "赤经 · ICRS", 0.0, 0, 360, " °"),
             P("dec", "赤纬 · ICRS", 0.0, -90, 90, " °")),
    "filter": (P("slot", "滤镜槽位", 1, 1, 16),),
    "focus": (P("position", "目标步数", 0, 0, 1000000, " 步"),),
    "frame": (P("angle", "机械角度", 0.0, 0, 359.999, " °"),),
    "cool": (P("temperature", "目标温度", -10.0, -50, 40, " °C"),),
    "wait": (P("seconds", "等待时间", 5.0, 0, 3600, " s"),),
}


def parse_json_plan(source):
    def unique(pairs):
        result = {}
        for name, value in pairs:
            if name in result:
                raise ValueError(f"计划 JSON 字段重复 · {name}")
            result[name] = value
        return result

    try:
        return normalize_steps(json.loads(source, object_pairs_hook=unique))
    except json.JSONDecodeError as error:
        raise ValueError(f"计划 JSON 无法读取 · 第 {error.lineno} 行 · {error.msg}") from error
    except RecursionError as error:
        raise ValueError("计划 JSON 嵌套过深") from error
    except ValueError as error:
        if str(error):
            raise
        raise ValueError("拍摄计划的步骤、参数类型或数值范围无效") from error


def normalize_steps(steps):
    if not isinstance(steps, list):
        raise ValueError
    if any(not isinstance(step, dict) or not isinstance(step.get("kind"), str)
           or step["kind"] not in STEP_NAMES for step in steps):
        raise ValueError
    normalized = []
    for index, step in enumerate(steps, 1):
        kind = step["kind"]
        fields = {}
        parameters = STEP_FIELDS.get(kind, ())
        if kind == "timed_target":
            parameters = STEP_FIELDS["expose"] + STEP_FIELDS["goto"][1:] + (
                P("start", "", 0, 0, 4102444800), P("deadline", "", 0, 0, 4102444800),
                P("guided", "", False), P("adaptive", "", False), P("unpark", "", False),
                P("latitude", "", 0., -90, 90), P("longitude", "", 0., -180, 180))
            if any(field.key in step for field in SKY_FIELDS):
                parameters += SKY_FIELDS
                if any(field.key not in step for field in SKY_FIELDS) or "refocus_interval" not in step:
                    raise ValueError(f"第 {index} 步自动编排的观测条件不完整，请重新编排")
            if any(p.key not in step for p in parameters) or step["frame"] != "LIGHT":
                raise ValueError
        if kind == "goto" and not {"ra", "dec"} <= step.keys():
            raise ValueError(f"第 {index} 步 GoTo 缺少 ra 或 dec 坐标")
        if kind in ("focus", "frame", "filter", "cool", "wait") and parameters[0].key not in step:
            raise ValueError(f"第 {index} 步缺少参数 {parameters[0].key}")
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
            elif (type(value) not in (int, float) or type(value) is float and not isfinite(value)
                  or value < parameter.minimum
                  or value > PLAN_MAXIMUM.get(parameter.key, parameter.maximum)
                  or isinstance(parameter.default, int) and type(value) is not int):
                raise ValueError
            fields[parameter.key] = value
        if kind == "timed_target" and fields["start"] >= fields["deadline"]:
            raise ValueError
        if kind == "timed_target" and "min_altitude" in fields:
            if (fields["sun_limit"] not in SUN_LIMITS or not fields["target"].strip()
                    or fields["planned_seconds"] < fields["count"] * (fields["exposure"] + 3)
                    or fields["start"] + fields["planned_seconds"] > fields["deadline"]
                    or fields["deadline"] - fields["start"] > 86400
                    or fields["delay"] or fields["dither_every"]):
                raise ValueError(f"第 {index} 步观测条件或时段无效，请重新编排")
        if kind == "timed_target" and fields["adaptive"] and not fields["guided"]:
            raise ValueError(f"第 {index} 步自适应导星需要启用导星")
        if kind == "timed_target" and "refocus_interval" in step:
            interval = step["refocus_interval"]
            if type(interval) is not int or not 0 <= interval <= 86400:
                raise ValueError
            fields["refocus_interval"] = interval
        if kind == "goto" and "center" in step:
            if type(step["center"]) is not bool:
                raise ValueError
            fields["center"] = step["center"]
        if kind == "expose" and ("guided" in step or "adaptive" in step):
            guided, adaptive = step.get("guided", False), step.get("adaptive", False)
            if type(guided) is not bool or type(adaptive) is not bool or adaptive and not guided:
                raise ValueError
            fields.update(guided=guided, adaptive=adaptive)
        unknown = step.keys() - fields.keys() - {"kind"}
        if unknown:
            raise ValueError(f"第 {index} 步含未知参数 · " + "、".join(sorted(unknown)))
        normalized.append({"kind": kind, **fields})
    check_order(normalized)
    return normalized


def check_order(steps):
    end = 0
    for index, step in enumerate(steps, 1):
        if step["kind"] != "timed_target" or "planned_seconds" not in step:
            continue
        if step["start"] < end:
            raise ValueError(f"第 {index} 步与前面的观测时段重叠或顺序颠倒，请重新编排")
        end = step["start"] + step["planned_seconds"]


def describe_step(step):
    from .planning import local_time

    kind = step["kind"]
    if kind == "refocus":
        return f"间隔自动对焦 · {step['target']}"
    name = STEP_NAMES[kind]
    if kind in ("expose", "timed_target"):
        if kind == "timed_target":
            name = f"{local_time(step['start'])}"
            if "planned_seconds" in step:
                name += f" – {local_time(step['start'] + step['planned_seconds'])} · ≥{step['min_altitude']:g}°"
            name += " · " + step["target"] + " · 转向跟踪"
            if step.get("center"):
                name += " / 居中"
            if step["guided"]:
                name += " / 自适应导星" if step["adaptive"] else " / 导星"
            if step.get("refocus_interval"):
                name += f" · 每累计 {step['refocus_interval'] / 60:g} 分钟对焦"
        if kind == "expose" and step["target"]:
            name += f" · {step['target']}"
        name += f" · {step['count']} 张 × {step['exposure']:g} s · {step['frame']}"
        if kind == "expose" and step.get("guided"):
            name += " · 自适应导星" if step.get("adaptive") else " · 导星"
        if step["filter_slot"]:
            name += f" · 滤镜 {step['filter_slot']}"
    elif kind == "goto":
        name += f" · {step.get('target') or '目标'} · {step['ra']:.3f}°, {step['dec']:.3f}°"
        if step.get("center"):
            name += " · 拍照解算并居中"
    elif STEP_FIELDS.get(kind):
        parameter = STEP_FIELDS[kind][0]
        name += f" · {step[parameter.key]}{parameter.unit}"
    return name
