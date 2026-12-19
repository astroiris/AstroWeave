"""Run a snapshot, mount GoTo, or an ordered imaging sequence."""

from contextlib import ExitStack, nullcontext
from datetime import datetime
from math import isfinite
from pathlib import Path
from threading import Event
from time import monotonic, time
import warnings

from .adaptive_guide import GuideFeedback
from astropy.coordinates import SkyCoord
from astropy import units as u
from astropy.utils.exceptions import AstropyUserWarning
from .plates import center_and_scale, local_solver, solve_image
from .presets import device_key, filter_presets
from .exposure import FORMATS, bayer_pattern, decode_frame, filename_preview, save_frame
from .indi import Cancelled, EquipmentError, IndiClient, check_cancel
from .phd2 import request


ROLE_NAMES = {"camera": "相机", "mount": "赤道仪", "focus": "电调焦", "frame": "场旋器", "filter": "滤镜轮", "flat": "平场板"}


def rig_settings(settings):
    value = settings.value
    guide = device_key("guide")
    return {
        "host": value("connection/host", "localhost", type=str),
        "latitude": value("site/latitude", 0., type=float),
        "longitude": value("site/longitude", 0., type=float),
        "port": value("connection/port", 7624, type=int),
        "names": {key: value(f"connection/{key}", "", type=str).strip() for key in ROLE_NAMES},
        "camera_bayer": value(device_key("camera") + "bayer", "自动", type=str),
        "camera_sensor": value(device_key("camera") + "sensor_type", "自动", type=str),
        "camera_timeout": value(device_key("camera") + "timeout", 30, type=int),
        "settle": value(device_key("mount") + "settle", 5.0, type=float),
        "goto_center": value("devices/mount/goto_center", False, type=bool),
        "center_exposure": value("devices/mount/center_exposure", 3., type=float),
        "center_tolerance": value("devices/mount/center_tolerance", 1., type=float),
        "center_retries": value("devices/mount/center_retries", 3, type=int),
        "no_sync": value("devices/mount/no_sync", True, type=bool),
        "index_dir": value("solver/index_dir", "", type=str).strip(),
        "focus_settle": value(device_key("focus") + "settle", 1.0, type=float),
        "rotator_settle": value(device_key("frame") + "settle", 1.0, type=float),
        "filter_settle": value(device_key("filter") + "settle", 1.0, type=float),
        "guide_host": value(guide + "host", "localhost", type=str),
        "guide_port": value(guide + "port", 4400, type=int),
        "guide_timeout": value(guide + "start_timeout", 60, type=int),
        "guide_exposure": round(value(guide + "exposure", 2.0, type=float) * 1000),
        "guide_settle": {"pixels": value(guide + "settle_px", 1.5, type=float),
                         "time": value(guide + "settle_min", 12, type=int),
                         "timeout": value(guide + "settle_timeout", 40, type=int)},
        "dither_amount": value(guide + "dither", 1.5, type=float),
        "dither_ra": value(guide + "dither_ra_only", False, type=bool),
        "filters": dict(filter_presets(settings)),
        "preview_stretch": value("preview/stretch", "自动", type=str),
    }


def ph_command(rig, method, cancel):
    settle = rig["guide_settle"]
    options = {
        "guide": {"settle": settle},
        "dither": {"amount": rig["dither_amount"], "raOnly": rig["dither_ra"], "settle": settle},
        "stop_capture": {},
        "loop": {},
    }
    if method in ("guide", "loop"):
        exposure = rig["guide_exposure"]
        durations = request(rig["guide_host"], rig["guide_port"], "get_exposure_durations", {}, cancel)
        if exposure not in durations:
            raise EquipmentError(f"PHD2 不支持 {exposure / 1000:g} s 导星曝光，请修改导星参数")
        request(rig["guide_host"], rig["guide_port"], "set_exposure", {"exposure": exposure}, cancel)
    seconds = 8 if method == "stop_capture" else settle["timeout"] + rig["guide_timeout"]
    result = request(rig["guide_host"], rig["guide_port"], method, options[method], cancel, seconds,
                     settle=method in ("guide", "dither"))
    if method != "stop_capture":
        return result
    deadline = monotonic() + max(8, rig["guide_exposure"] / 1000 + 3)
    while monotonic() < deadline:
        state = request(rig["guide_host"], rig["guide_port"], "get_app_state", {}, cancel, 3)
        if state in ("Stopped", "Selected"):
            return result
        cancel.wait(.2)
    raise EquipmentError("PHD2 停止后仍在曝光，请检查相机状态")


def required_roles(steps):
    required = set()
    for step in steps:
        kind = step["kind"]
        if kind == "expose":
            required.add("camera")
            if step["filter_slot"]:
                required.add("filter")
        elif kind in ("goto", "park", "unpark", "mount_jog"):
            required.add("mount")
            if kind == "goto" and step.get("center"):
                required.add("camera")
        elif kind in ("cool", "cooler_off"):
            required.add("camera")
        elif kind in ("filter", "focus", "frame"):
            required.add(kind)
        elif kind in ("flat_open", "flat_close", "light_on", "light_off"):
            required.add("flat")
    return required


def preflight(steps, rig, files, save):
    if not steps:
        raise ValueError("请先添加序列步骤")
    missing = [ROLE_NAMES[role] for role in sorted(required_roles(steps)) if not rig["names"][role]]
    if missing:
        raise ValueError("请在「设备 → 连接」选择并连接 " + "、".join(missing))
    if save and any(step["kind"] == "expose" for step in steps):
        if not files["directory"]:
            raise ValueError("请在「设置 → 文件与保存」指定保存目录")
        directory = Path(files["directory"]).expanduser()
        if directory.exists() and not directory.is_dir():
            raise ValueError(f"图像保存路径不是文件夹 · {directory}")
        if files["format"] not in FORMATS:
            raise ValueError("请选择 FITS 或 TIFF 保存格式")
        for step in steps:
            if step["kind"] == "expose":
                filename_preview({**files, **step}, rig["filters"].get(step["filter_slot"], ""), datetime.now())


def prepare_camera(client, device, values):
    switch = client.property(device, "CCD_FRAME_TYPE")
    # Property definitions arrive in several messages on slower drivers.
    client.discover_equipment(.25)
    if "FRAME_" + values["frame"] not in switch.values:
        raise EquipmentError("相机驱动不支持所选帧类型")
    client.select(device, "CCD_FRAME_TYPE", "FRAME_" + values["frame"])
    binning = int(values["binning"].split("×")[0]) if values.get("binning") else None
    if binning is not None and ((device, "CCD_BINNING") in client.vectors or binning != 1):
        axes = {"HOR_BIN": binning, "VER_BIN": binning}
        client.command(device, "CCD_BINNING", axes,
                       confirm=lambda vector: all(client.matches(vector, axis, value) for axis, value in axes.items()))
    for name, attribute in (("GAIN", "gain"), ("OFFSET", "offset")):
        value = values[attribute]
        if value < 0:
            continue
        client.set_camera_control(device, name, value)
    if (device, "UPLOAD_MODE") in client.vectors:
        client.select(device, "UPLOAD_MODE", "UPLOAD_CLIENT")
    client.property(device, "CCD_EXPOSURE")
    transfer = client.vectors.get((device, "CCD_TRANSFER_FORMAT"))
    if transfer and "FORMAT_FITS" in transfer.values:
        client.select(device, "CCD_TRANSFER_FORMAT", "FORMAT_FITS")


def camera_bayer(client, device, override=""):
    capture = client.vectors.get((device, "CCD_CAPTURE_FORMAT"))
    if capture and any(value == "On" and any(token in key.upper() for token in ("RGB", "MONO", "Y8"))
                       for key, value in capture.values.items()):
        return ""
    cfa = client.vectors.get((device, "CCD_CFA"))
    values = cfa.values if cfa else {}
    return bayer_pattern(override or values.get("CFA_TYPE", ""), values.get("CFA_OFFSET_X", 0),
                         values.get("CFA_OFFSET_Y", 0))


def expand_target(step):
    if step["kind"] != "timed_target":
        return [step]
    actions = [{"kind": "window", "start": step["start"], "target": step["target"],
                "integration": step["count"] * step["exposure"]}]
    if step["guided"]:
        actions.append({"kind": "stop_capture"})
    if step["unpark"]:
        actions.append({"kind": "unpark"})
    actions.append({"kind": "goto", "ra": step["ra"], "dec": step["dec"]})
    if step["guided"]:
        actions.append({"kind": "guide"})
    actions.append({**step, "kind": "expose"})
    if step["guided"]:
        actions.append({"kind": "stop_capture"})
    return [{**action, "deadline": step["deadline"]} for action in actions]


def check_window(step, seconds=0):
    if "deadline" in step and time() + seconds >= step["deadline"]:
        raise EquipmentError("目标观测窗口已结束或剩余时间不足，请重新生成计划")


def capture_frame(client, camera, exposure, rig, step, cancel, progress, *, bayer="", debayer=True, before_retry=None):
    for attempt in range(2):
        check_cancel(cancel)
        check_window(step, exposure)
        payload = client.take_exposure(camera, exposure, rig["camera_timeout"])
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("error", message="File may have been truncated", category=AstropyUserWarning)
                frame = decode_frame(payload, rig["preview_stretch"], bayer=bayer, debayer=debayer)
        except (OSError, ValueError, AstropyUserWarning) as error:
            if attempt:
                raise EquipmentError(f"重拍后仍无法读取相机 FITS · {error}") from error
            progress(f"相机已完成曝光，但 FITS 无法读取 · {error} · 重拍本帧一次")
            if before_retry is not None:
                before_retry()
        else:
            return payload, frame


def center_target(client, step, rig, cancel, progress):
    mount, camera = rig["names"]["mount"], rig["names"]["camera"]
    target = SkyCoord(step["ra"], step["dec"], unit="deg", frame="icrs")
    command = target
    exposure = rig["center_exposure"]
    tolerance = rig["center_tolerance"]
    retries = rig["center_retries"]
    prepare_camera(client, camera, {"frame": "LIGHT", "gain": -1, "offset": -1})
    for attempt in range(retries + 1):
        check_cancel(cancel)
        check_window(step, exposure)
        progress(f"居中复核 {attempt + 1}/{retries + 1} · 主相机曝光 {exposure:g} s")
        _, frame = capture_frame(client, camera, exposure, rig, step, cancel, progress, debayer=False)
        solved = solve_image(frame, cancel, progress, rig["index_dir"], (target.ra.deg, target.dec.deg), force=True)
        center, _, _ = center_and_scale(solved)
        offset = center.separation(target)
        check_cancel(cancel)
        check_window(step)
        if not isfinite(offset.degree) or offset.degree > 5:
            raise EquipmentError(f"居中解算偏差异常（{offset.degree:.2f}°），请核对目标与赤道仪指向")
        message = f"中心偏差 {offset.arcmin:.2f}′ · 容差 {tolerance:g}′"
        progress(message)
        if offset.arcmin <= tolerance:
            return "目标已居中 · " + message
        if attempt == retries:
            raise EquipmentError(f"已修正 {retries} 次，仍未居中 · {message}")
        mode = client.vectors.get((mount, "ON_COORD_SET"))
        if not rig["no_sync"] and mode and "SYNC" in mode.values and mode.permission != "ro":
            client.sync_coordinates(mount, center)
            command = target
        else:
            command = command.directional_offset_by(center.position_angle(target), offset)
        check_cancel(cancel)
        check_window(step)
        progress(f"正在修正赤道仪指向 · 第 {attempt + 1} 次")
        client.slew(mount, command.ra.deg, command.dec.deg, rig["settle"])


def run_steps(steps, rig, files, save, cancel, progress, image_ready, *, step_started=None):
    for step in steps:
        if step["kind"] == "timed_target":
            check_window(step, step["count"] * step["exposure"])
            if any(abs(step[key] - rig[key]) > .001 for key in ("latitude", "longitude")):
                raise EquipmentError("观测地点已变更，请重新生成目标计划")
    jobs = [(index, action.copy()) for index, step in enumerate(steps, 1) for action in expand_target(step)]
    actions = [action for _, action in jobs]
    for action in actions:
        if action["kind"] == "goto":
            action.setdefault("center", rig.get("goto_center", False))
    preflight(actions, rig, files, save)
    if any(s["kind"] == "goto" and s["center"] for s in actions):
        local_solver()
    roles = required_roles(actions)
    if any(step.get("guided") for step in steps):
        if not request(rig["guide_host"], rig["guide_port"], "get_connected", {}, cancel):
            raise EquipmentError("请先连接 PHD2 导星设备")
    by_role = rig["names"]
    frame_index = 0
    centered = ""
    guiding_started = False
    with ExitStack() as stack:
        client = stack.enter_context(IndiClient(rig["host"], rig["port"], cancel)) if roles else None
        for device in sorted({by_role[role] for role in roles}):
            progress(f"检查 {device}")
            if not client.equipment(device).connected:
                raise EquipmentError(f"{device} 未连接。请在「设备」页面连接后重试")
        try:
            for i, step in jobs:
                kind = step["kind"]
                check_cancel(cancel)
                if kind != "stop_capture":
                    check_window(step)
                if step_started is not None:
                    step_started(i - 1)
                title = STEP_NAMES.get(kind) or {"mount_jog": "手动微调赤道仪", "window": "等待观测窗口"}[kind]
                progress(f"步骤 {i}/{len(steps)} · {title}")
                if kind == "window":
                    progress(f"{step['target']} · 计划开始于 {datetime.fromtimestamp(step['start']):%m-%d %H:%M}")
                    while time() < step["start"]:
                        check_cancel(cancel)
                        client.pump()
                    check_window(step, step["integration"])
                elif kind == "goto":
                    mount = by_role["mount"]
                    client.slew(mount, step["ra"], step["dec"], rig["settle"])
                    if "deadline" in step:
                        mode = client.vectors.get((mount, "TELESCOPE_TRACK_MODE"))
                        if mode:
                            client.select(mount, "TELESCOPE_TRACK_MODE", "TRACK_SIDEREAL")
                        tracking = client.vectors.get((mount, "TELESCOPE_TRACK_STATE"))
                        if tracking and tracking.values.get("TRACK_ON") != "On":
                            client.select(mount, "TELESCOPE_TRACK_STATE", "TRACK_ON")
                        progress("已到位 · 恒星时跟踪" if mode else "已到位 · 使用赤道仪驱动跟踪模式")
                    if step["center"]:
                        centered = center_target(client, step, rig, cancel, progress)
                        progress(centered)
                elif kind == "mount_jog":
                    client.discover_equipment(.25)
                    client.jog(by_role["mount"], step["direction"])
                elif kind in ("park", "unpark"):
                    client.park(by_role["mount"], kind == "park")
                elif kind == "focus":
                    device = by_role["focus"]
                    move(client, device, "ABS_FOCUS_POSITION", "FOCUS_ABSOLUTE_POSITION", step["position"],
                         "FOCUS_ABORT_MOTION")
                    cancel.wait(rig["focus_settle"])
                elif kind == "frame":
                    device = by_role["frame"]
                    move(client, device, "ABS_ROTATOR_ANGLE", "ANGLE", step["angle"],
                         "ROTATOR_ABORT_MOTION", tolerance=.1)
                    cancel.wait(rig["rotator_settle"])
                elif kind == "filter":
                    client.position(by_role["filter"], "FILTER_SLOT", "FILTER_SLOT_VALUE", step["slot"])
                    cancel.wait(rig["filter_settle"])
                elif kind in ("light_on", "light_off"):
                    client.select(by_role["flat"], "FLAT_LIGHT_CONTROL",
                                  "FLAT_LIGHT_ON" if kind == "light_on" else "FLAT_LIGHT_OFF")
                elif kind in ("flat_open", "flat_close"):
                    cap = by_role["flat"]
                    choice = "UNPARK" if kind == "flat_open" else "PARK"
                    try:
                        client.select(cap, "CAP_PARK", choice, seconds=90)
                    except Cancelled:
                        if not client.abort(cap, "CAP_ABORT"):
                            raise EquipmentError("未确认平场板停止，请查看设备状态")
                        raise
                elif kind == "cool":
                    camera = by_role["camera"]
                    if (camera, "CCD_COOLER") in client.vectors:
                        client.select(camera, "CCD_COOLER", "COOLER_ON")
                    client.position(camera, "CCD_TEMPERATURE", "CCD_TEMPERATURE_VALUE",
                                    step["temperature"], tolerance=.6, seconds=1200)
                elif kind == "cooler_off":
                    client.select(by_role["camera"], "CCD_COOLER", "COOLER_OFF")
                elif kind in ("guide", "stop_capture", "dither", "guide_loop"):
                    if kind == "guide":
                        guiding_started = True
                    ph_command(rig, "loop" if kind == "guide_loop" else kind, cancel)
                    if kind == "stop_capture":
                        guiding_started = False
                elif kind == "wait":
                    cancel.wait(step["seconds"])
                elif kind == "expose":
                    if step["filter_slot"]:
                        client.position(by_role["filter"], "FILTER_SLOT", "FILTER_SLOT_VALUE", step["filter_slot"])
                        cancel.wait(rig["filter_settle"])
                    camera = by_role["camera"]
                    prepare_camera(client, camera, step)
                    debayer = rig.get("camera_sensor") != "单色"
                    fallback = (camera_bayer(client, camera, bayer_pattern(rig.get("camera_bayer")))
                                if debayer and step["binning"] == "1×1" else "")
                    monitor = (GuideFeedback(rig, step["adaptive"], cancel, progress, adjust_exposure=guiding_started)
                               if step.get("guided") else nullcontext())
                    with monitor as feedback:
                        for j in range(step["count"]):
                            check_cancel(cancel)
                            if feedback is not None:
                                initial_quality = feedback.wait_ready()
                            check_window(step, step["exposure"])
                            progress(f"曝光 {j+1}/{step['count']} · {step['exposure']:g} s")
                            payload, frame = capture_frame(client, camera, step["exposure"], rig, step, cancel,
                                                           progress, bayer=fallback, debayer=debayer,
                                                           before_retry=feedback.wait_ready if feedback else None)
                            frame_index += 1
                            destination = None
                            if save:
                                filter_name = rig["filters"].get(step["filter_slot"],
                                             str(step["filter_slot"]) if step["filter_slot"] else "")
                                try:
                                    destination = save_frame(payload, frame, files, step, filter_name, frame_index)
                                except OSError as error:
                                    raise EquipmentError(f"图像保存失败 · {files['directory']} · {error.strerror or error}") from error
                                progress(f"已保存 {destination.name}")
                            if feedback is not None:
                                notice = feedback.frame_notice(initial_quality)
                                if notice:
                                    frame.notice = " · ".join(filter(None, (frame.notice, notice)))
                                    progress(f"{destination.name if destination else '第 ' + str(j+1) + ' 帧'} · {notice}")
                            image_ready(frame, str(destination) if destination else "")
                            interval = step["dither_every"]
                            if j + 1 < step["count"]:
                                if interval and (j+1) % interval == 0:
                                    progress("PHD2 抖动与稳定")
                                    ph_command(rig, "dither", cancel)
                                cancel.wait(step["delay"])
                check_cancel(cancel)
        except Exception as error:
            if guiding_started:
                try:
                    ph_command(rig, "stop_capture", Event())
                except (EquipmentError, OSError, ValueError):
                    raise EquipmentError(f"{error}。PHD2 停止请求失败，请检查导星状态") from error
            raise
    if len(steps) == 1 and steps[0]["kind"] == "goto" and centered:
        return centered
    return f"完成 {len(steps)} 个步骤 · {frame_index} 张图像"


def move(client, device, prop, field, value, abort, **kwargs):
    try:
        client.position(device, prop, field, value, **kwargs)
    except Cancelled as error:
        if not client.abort(device, abort):
            raise EquipmentError(f"{error}。无法发送停止请求，请检查设备") from error
        raise


STEP_NAMES = {
    "timed_target": "计划目标",
    "goto": "GoTo 转向", "expose": "曝光批次", "filter": "切换滤镜", "focus": "移动电调焦",
    "flat_open": "打开平场板", "flat_close": "关闭平场板",
    "light_on": "打开平场光源", "light_off": "关闭平场光源",
    "frame": "转动场旋器", "guide": "开始导星", "stop_capture": "停止导星", "cool": "相机制冷",
    "cooler_off": "关闭制冷", "wait": "等待", "park": "停泊", "unpark": "解除停泊",
    "guide_loop": "导星循环曝光", "dither": "导星抖动",
}
