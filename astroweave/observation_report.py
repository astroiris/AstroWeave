"""Read-only sequence previews and JSON Lines execution records."""

from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import disk_usage
from threading import Lock
from time import monotonic
from uuid import uuid4

from . import VERSION
from .indi import EquipmentError, IndiClient
from .observing import check_connected, compile_steps, preflight, required_roles, run_steps, validate_windows
from .phd2 import request
from .plates import local_solver

GUIDE_COMMANDS = {"guide", "stop_capture", "guide_loop", "dither"}


def guide_required(actions):
    return any(step["kind"] in GUIDE_COMMANDS or step.get("guided")
               or 0 < step.get("dither_every", 0) < step.get("count", 0) for step in actions)


def output_preview(files, save, exposures):
    if not save or not exposures:
        return None
    directory = Path(files["directory"]).expanduser().resolve() if files["directory"] else None
    return {"directory": str(directory) if directory else None, "format": files["format"],
            "pattern": files["pattern"]}


def available_space(directory):
    path = Path(directory)
    parent = next(p for p in (path, *path.parents) if p.exists())
    if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
        raise ValueError(f"无法写入图像保存目录 · {directory}")
    return disk_usage(parent).free


def live_checks(actions, rig, roles, cancel):
    connected = {}
    if roles:
        with IndiClient(rig["host"], rig["port"], cancel) as client:
            client.discover_equipment()
            check_connected(client, (rig["names"][role] for role in roles), lambda _: None)
            for role in sorted(roles):
                name = rig["names"][role]
                connected[role] = client.equipment(name)
            if any(step["kind"] == "refocus" for step in actions):
                from .autofocus import focus_position

                focus_position(client, rig["names"]["focus"])
            check_camera_limits(client, rig, actions, connected.get("filter"))
    guide_state = None
    if guide_required(actions):
        endpoint = rig["guide_host"], rig["guide_port"]
        guide_state = request(*endpoint, "get_app_state", {}, cancel)
        if any(step["kind"] != "stop_capture" and guide_required([step]) for step in actions):
            if not request(*endpoint, "get_connected", {}, cancel):
                raise EquipmentError("PHD2 设备未连接，请先运行 astrow guide-connect")
    return {"devices": {role: device.name for role, device in connected.items()}, "phd2_state": guide_state}


def check_camera_limits(client, rig, actions, wheel):
    camera = rig["names"]["camera"]
    exposure = client.vectors.get((camera, "CCD_EXPOSURE"))
    bounds = exposure.bounds.get("CCD_EXPOSURE_VALUE") if exposure else None
    frame_type = client.vectors.get((camera, "CCD_FRAME_TYPE"))
    slots = {slot for slot, _ in wheel.filter_slots} if wheel else set()
    for step in actions:
        kind = step["kind"]
        if kind == "expose":
            seconds = step["exposure"]
            chosen = step["filter_slot"]
            if frame_type and f"FRAME_{step['frame']}" not in frame_type.values:
                raise EquipmentError(f"{camera} 不支持 {step['frame']} 帧")
        elif kind == "goto" and step["center"]:
            seconds, chosen = rig["center_exposure"], 0
        elif kind == "refocus":
            seconds, chosen = rig["autofocus_exposure"], step["filter_slot"]
        elif kind == "filter":
            seconds, chosen = None, step["slot"]
        else:
            continue
        if seconds is not None and bounds and not bounds[0] <= seconds <= bounds[1]:
            raise EquipmentError(f"{camera} 的曝光 {seconds:g} s 超出驱动范围 {bounds[0]:g}–{bounds[1]:g} s")
        if chosen and slots and chosen not in slots:
            raise EquipmentError(f"{wheel.name} 未报告滤镜槽位 {chosen}")


def preview(steps, rig, files, save, cancel, *, precheck=False, live=False):
    if not steps:
        raise ValueError("计划中没有步骤")
    jobs = compile_steps(steps, rig)
    actions = [action for _, action in jobs]
    roles = required_roles(actions)
    exposures = [step for step in actions if step["kind"] == "expose"]
    frames = Counter()
    for step in exposures:
        frames[step["frame"]] += step["count"]
    total = sum(s["exposure"] * s["count"] for s in exposures)
    explicit_wait = sum(s["seconds"] for s in actions if s["kind"] == "wait")
    explicit_wait += sum(s["delay"] * (s["count"] - 1) for s in exposures)
    solving = any(step["kind"] == "goto" and step["center"] for step in actions)
    output = output_preview(files, save, exposures)
    result = {"ok": True, "steps": len(steps), "actions": [{"step": index, **step} for index, step in jobs],
              "frames": sum(frames.values()), "frame_types": dict(frames), "exposure_seconds": total,
              "refocus_count": sum(step["kind"] == "refocus" for step in actions),
              "explicit_wait_seconds": explicit_wait, "required_devices": {r: rig["names"][r] or None for r in sorted(roles)},
              "requires_phd2": guide_required(actions), "requires_solver": solving, "output": output,
              "configuration_checked": precheck or live, "live": None}
    if precheck or live:
        validate_windows(steps, rig)
        preflight(actions, rig, files, save)
        if output:
            output["available_bytes"] = available_space(output["directory"])
        if solving:
            local_solver()
            if rig["index_dir"] and not any(path.is_file() for path in
                                           Path(rig["index_dir"]).expanduser().glob("index-*.fits")):
                raise EquipmentError("所选目录中找不到 index-*.fits")
    if live:
        result["live"] = live_checks(actions, rig, roles, cancel)
    return result


class RunJournal:
    def __init__(self, stream):
        self.stream = stream
        self.lock = Lock()
        self.run_id = uuid4().hex
        self.frames = 0
        self.saved = 0
        self.error = None
        self.step = None

    def record(self, event, **fields):
        with self.lock:
            if self.error is None:
                row = {"event": event, "run_id": self.run_id, "utc": datetime.now(timezone.utc).isoformat(), **fields}
                try:
                    self.stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
                    self.stream.flush()
                except OSError as error:
                    self.error = error

    def action(self, index, action):
        self.step = index
        self.record("action_started", step=index, action=action["kind"])

    def frame(self, frame, path):
        self.frames += 1
        self.saved += bool(path)
        self.record("frame", step=self.step, frame=self.frames, path=path or None,
                    size=frame.statistics[0], bitpix=frame.bitpix, median=frame.statistics[3], notice=frame.notice)


def run_logged(path, source, steps, rig, files, save, cancel, progress, image_ready):
    path = Path(path).expanduser()
    with path.open("x", encoding="utf-8", buffering=1) as stream:
        journal = RunJournal(stream)
        canonical = json.dumps(steps, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        journal.record("run_started", schema=1, version=VERSION, source=source, steps=steps,
                       plan_sha256=sha256(canonical.encode("utf-8")).hexdigest(), rig=rig,
                       output=files if save else None)
        if journal.error:
            raise EquipmentError(f"无法初始化观测日志 · {path} · {journal.error}")
        started = monotonic()

        def message(text):
            journal.record("progress", message=text)
            progress(text)

        def receive(frame, destination):
            journal.frame(frame, destination)
            image_ready(frame, destination)

        status, error = "completed", None
        try:
            result = run_steps(steps, rig, files, save, cancel, message, receive, action_started=journal.action)
            if cancel.is_set():
                status = "cancelled"
        except Exception as problem:
            status = "cancelled" if cancel.is_set() else "failed"
            error = str(problem) or type(problem).__name__
            raise
        finally:
            journal.record("run_finished", status=status, error=error, elapsed_seconds=monotonic() - started,
                           frames=journal.frames, saved=journal.saved)
            if journal.error:
                progress(f"观测日志写入失败 · {path} · {journal.error}")
        if journal.error:
            raise EquipmentError("观测已结束，但日志不完整")
        return result


def summarize_log(path):
    result = None
    with Path(path).expanduser().open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.endswith("\n"):
                # An interrupted write can leave a partial final record.
                break
            try:
                event = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"观测日志第 {number} 行格式有误") from error
            if not isinstance(event, dict):
                raise ValueError(f"观测日志第 {number} 行格式有误")
            kind = event.get("event")
            if result is None:
                if (kind != "run_started" or event.get("schema") != 1
                        or not isinstance(event.get("run_id"), str) or not isinstance(event.get("utc"), str)):
                    raise ValueError("请选择 AstroWeave JSONL 观测日志")
                result = {"run_id": event["run_id"], "started_utc": event["utc"], "status": "incomplete",
                          "frames": 0, "saved": 0, "last_step": None, "last_image": None, "error": None}
            elif event.get("run_id") != result["run_id"]:
                raise ValueError(f"观测日志第 {number} 行任务编号不一致")
            elif kind == "action_started":
                result["last_step"] = event.get("step")
            elif kind == "frame":
                result["frames"] += 1
                if event.get("path"):
                    result["saved"] += 1
                    result["last_image"] = event["path"]
            elif kind == "run_finished":
                if event.get("status") not in ("completed", "failed", "cancelled"):
                    raise ValueError(f"观测日志第 {number} 行的任务结果无效")
                result.update(status=event["status"], error=event.get("error"), finished_utc=event.get("utc"),
                              elapsed_seconds=event.get("elapsed_seconds"))
                break
    if result is None:
        raise ValueError("观测日志缺少开始记录")
    return result
