"""PHD2 event server requests and settling notifications."""

import json
import os
from pathlib import Path
from shutil import which
from socket import create_connection, timeout
from subprocess import DEVNULL, Popen
from time import monotonic

from .indi import EquipmentError, check_cancel


def checked_result(method, reply):
    if "error" in reply:
        error = reply["error"]
        message = error.get("message") if isinstance(error, dict) else error
        raise EquipmentError(error_message(str(message or "请求失败")))
    result = reply.get("result")
    valid = "result" in reply
    if method == "get_connected":
        valid = type(result) is bool
    elif method == "get_app_state":
        valid = isinstance(result, str) and bool(result)
    elif method == "get_current_equipment":
        valid = isinstance(result, dict)
    elif method in ("get_profile", "get_profiles"):
        profiles = result if method == "get_profiles" else [result]
        valid = isinstance(profiles, list) and all(
            isinstance(p, dict) and isinstance(p.get("name"), str) and type(p.get("id")) is int for p in profiles)
    elif method == "get_exposure":
        valid = type(result) in (int, float) and 0 < result < float("inf")
    elif method == "get_exposure_durations":
        valid = isinstance(result, list) and all(type(item) is int for item in result)
    if not valid:
        raise EquipmentError(f"PHD2 · {method} 返回的数据格式无效，请检查事件服务器")
    return result


def request(host, port, method, params, cancel, seconds=8, *, settle=False):
    deadline = monotonic() + seconds
    check_cancel(cancel)
    if not 1 <= port <= 65535:
        raise EquipmentError("PHD2 端口无效，请设置 1–65535 范围内的端口")
    with create_connection((host, port), timeout=min(3, seconds)) as wire:
        wire.settimeout(.25)
        message = {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}
        wire.sendall(json.dumps(message).encode() + b"\r\n")
        buffer = b""
        acknowledged = False
        settled = None
        calibration_failure = None
        while monotonic() < deadline:
            check_cancel(cancel)
            try:
                block = wire.recv(16384)
            except timeout:
                continue
            if not block:
                raise EquipmentError("PHD2 已断开")
            buffer += block
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    reply = json.loads(line)
                except (ValueError, RecursionError) as error:
                    raise EquipmentError("PHD2 消息格式错误，请检查事件服务器和端口") from error
                if not isinstance(reply, dict):
                    continue
                if reply.get("id") == 1:
                    result = checked_result(method, reply)
                    if not settle:
                        return result
                    acknowledged = True
                # PHD2 can keep looping after calibration fails and never send
                # SettleDone until we issue stop_capture. Retain an early event
                # until this connection's guide request has been acknowledged.
                if settle and method == "guide" and reply.get("Event") == "CalibrationFailed":
                    calibration_failure = calibration_error(reply.get("Reason"))
                if acknowledged and calibration_failure:
                    raise EquipmentError(calibration_failure)
                if settle and reply.get("Event") == "SettleDone":
                    settled = reply
                if acknowledged and settled is not None:
                    if settled.get("Status") != 0:
                        raise EquipmentError(error_message(str(settled.get("Error") or "导星未稳定")))
                    return settled
            if len(buffer) > 1_000_000:
                raise EquipmentError("PHD2 返回过长消息")
    raise EquipmentError(f"PHD2 · {method} {'等待稳定' if settle else '等待响应'}超时")


def launch_options(settings):
    return {
        "host": settings.value("devices/guide/host", "localhost", type=str).strip() or "localhost",
        "port": settings.value("devices/guide/port", 4400, type=int),
        "executable": settings.value("devices/guide/executable", "", type=str).strip(),
        "autostart": settings.value("devices/guide/autostart", True, type=bool),
        "timeout": settings.value("devices/guide/start_timeout", 60, type=int),
    }


def executable(config):
    configured = config["executable"]
    if configured:
        return which(str(Path(configured).expanduser())) or ""
    return which("phd2") or which(str(Path.home() / ".local/bin/phd2")) or ""


def ensure_server(config, cancel, progress, *, launch=False):
    try:
        return request(config["host"], config["port"], "get_app_state", {}, cancel, 1)
    except OSError:
        pass
    if config["host"] not in ("localhost", "127.0.0.1", "::1"):
        raise EquipmentError("无法访问远程 PHD2，请检查远程程序和服务器开关")
    if not launch and not config["autostart"]:
        raise EquipmentError("PHD2 未运行，请点击「启动 PHD2」")
    path = executable(config)
    if not path:
        raise EquipmentError("找不到 PHD2，请安装 PHD2 或在「PHD2」设置中填写程序路径")
    if config["port"] < 4400:
        raise EquipmentError("PHD2 本机实例端口应从 4400 开始")
    check_cancel(cancel)
    progress("正在启动 PHD2，等待事件服务器…")
    process = Popen([path, "-i", str(config["port"] - 4399)], stdout=DEVNULL, stderr=DEVNULL,
                    start_new_session=os.name != "nt")
    deadline = monotonic() + config["timeout"]
    while monotonic() < deadline:
        check_cancel(cancel)
        try:
            return request(config["host"], config["port"], "get_app_state", {}, cancel, 1)
        except OSError:
            if process.poll() not in (None, 0):
                raise EquipmentError(f"PHD2 启动失败，退出码 {process.returncode}")
        cancel.wait(.35)
    raise EquipmentError("PHD2 服务器未就绪，请完成 PHD2 配置向导，并在「工具」启用服务器")


def guide_snapshot(config, cancel):
    host, port = config["host"], config["port"]
    profiles = request(host, port, "get_profiles", {}, cancel)
    profile = request(host, port, "get_profile", {}, cancel)
    connected = request(host, port, "get_connected", {}, cancel)
    state = request(host, port, "get_app_state", {}, cancel)
    return {"profiles": profiles, "profile": profile, "connected": bool(connected), "state": state}


def guide_connection(config, cancel, progress, *, connect=None, profile_name=""):
    def call(method, params=None, seconds=8):
        return request(config["host"], config["port"], method, params or {}, cancel, seconds)

    if connect:
        ensure_server(config, cancel, progress)
    connected = bool(call("get_connected"))
    if connect and profile_name:
        current = call("get_profile")
        if current["name"] != profile_name:
            if connected:
                raise EquipmentError(f"PHD2 正在使用配置 {current['name']}，请先断开后切换到 {profile_name}")
            profile = next((p for p in call("get_profiles") if p["name"] == profile_name), None)
            if profile is None:
                raise EquipmentError(f"找不到 PHD2 配置 {profile_name}")
            call("set_profile", {"id": profile["id"]})
    if connect is not None and (not connect or not connected):
        call("set_connected", {"connected": connect}, 25)
        connected = bool(call("get_connected"))
    return connected, call("get_app_state")


def calibration_error(reason):
    reason = str(reason or "").strip()
    message = "PHD2 · 导星校准失败"
    if reason:
        message += f" · {reason}"
    if "star did not move enough" in reason.casefold():
        return message + "。星点移动不足，请检查导星输出、赤道仪导星速度和 PHD2 校准步长"
    return message + "。请查看 PHD2 校准日志"


def error_message(message):
    hints = {
        "could not start guiding": "请在 PHD2 中确认导星相机和赤道仪均已配置并连接",
        "cannot disconnect equipment while capture active": "请先停止导星或循环曝光，等待相机结束当前帧",
        "equipment not connected": "请在导星页连接 PHD2 设备",
        "failed to find a suitable guide star": (
            "未找到合适的导星星点。请查看 PHD2 循环曝光，检查焦点、曝光、云量和星点筛选条件"),
        "timed-out waiting for guider to settle": (
            "导星未能按时稳定。请在 PHD2 检查丢星原因、跟踪误差和抖动后的恢复情况"),
    }
    hint = hints.get(message.strip().casefold().rstrip("."))
    return f"PHD2 · {message}" + (f"。{hint}" if hint else "")
