"""Run a snapshot, mount GoTo, or an ordered imaging sequence."""

from contextlib import ExitStack, nullcontext
from datetime import datetime
from math import isfinite
from pathlib import Path
from threading import Event
from time import monotonic, time

from .adaptive_guide import GuideFeedback
from astropy.coordinates import SkyCoord
from astropy import units as u
from .plates import center_and_scale, check_solver, solve_image
from .presets import device_key, filter_presets
from .exposure import FORMATS, available_space, bayer_pattern, decode_frame, output_path, save_frame
from .indi import Cancelled, EquipmentError, ImageTransferError, IndiClient, check_cancel
from .phd2 import request
from .planning import focus_batches, focus_budget, slot_budget
from .site import compare_mount_site, longitude_difference, site_settings
from .usb_camera import USB_SETTING, is_usb, observing_link
from .visibility import check_sky
from .targets import separation


ROLE_NAMES = {"camera": "相机", "mount": "赤道仪", "focus": "电调焦", "frame": "场旋器", "filter": "滤镜轮", "flat": "平场板"}


def rig_settings(settings):
    value = settings.value
    guide = device_key("guide")
    try:
        site = site_settings(settings)
    except ValueError:
        # Only timed targets depend on a saved location. Manual controls,
        # device discovery and ordinary exposures must remain available.
        site = {}
    return {
        "host": value("connection/host", "localhost", type=str),
        "latitude": site.get("latitude"),
        "longitude": site.get("longitude"),
        "elevation": site.get("elevation"),
        "port": value("connection/port", 7624, type=int),
        "names": {key: value(f"connection/{key}", "", type=str).strip() for key in ROLE_NAMES},
        "usb_active": value(USB_SETTING, "", type=str),
        "camera_timeout": value(device_key("camera") + "timeout", 30, type=int),
        "settle": value(device_key("mount") + "settle", 5.0, type=float),
        "goto_center": value("devices/mount/goto_center", False, type=bool),
        "center_exposure": value("devices/mount/center_exposure", 3., type=float),
        "center_tolerance": value("devices/mount/center_tolerance", 1., type=float),
        "center_retries": value("devices/mount/center_retries", 3, type=int),
        "no_sync": value("devices/mount/no_sync", True, type=bool),
        "index_dir": value("solver/index_dir", "", type=str).strip(),
        "focus_settle": value(device_key("focus") + "settle", 1.0, type=float),
        "autofocus_step": value(device_key("focus") + "autofocus_step", 50, type=int),
        "autofocus_exposure": value(device_key("focus") + "autofocus_exposure", 2.0, type=float),
        "rotator_settle": value(device_key("frame") + "settle", 1.0, type=float),
        "filter_settle": value(device_key("filter") + "settle", 1.0, type=float),
        "guide_host": value(guide + "host", "localhost", type=str),
        "guide_enabled": value("connection/guide_enabled", False, type=bool),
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


def check_guide_exposure(rig, cancel):
    exposure = rig["guide_exposure"]
    durations = request(rig["guide_host"], rig["guide_port"], "get_exposure_durations", {}, cancel)
    if not isinstance(durations, list) or exposure not in durations:
        raise EquipmentError(f"PHD2 不支持 {exposure / 1000:g} s 导星曝光，请修改导星参数")
    return exposure


def ph_command(rig, method, cancel):
    settle = rig["guide_settle"]
    options = {
        "guide": {"settle": settle},
        "dither": {"amount": rig["dither_amount"], "raOnly": rig["dither_ra"], "settle": settle},
        "stop_capture": {},
        "loop": {},
    }
    if method in ("guide", "loop"):
        exposure = check_guide_exposure(rig, cancel)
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
        elif kind == "refocus":
            required.update(("camera", "focus"))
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
    if is_usb(rig.get("names", {}).get("camera")) and any(s["kind"] in ("cool", "cooler_off") for s in steps):
        raise ValueError("Windows USB 直连机身不支持制冷控制")
    if save and any(step["kind"] == "expose" for step in steps):
        if not files["directory"]:
            raise ValueError("请在「设置 → 文件与保存」指定目录，终端可用 --output 指定")
        directory = Path(files["directory"]).expanduser()
        if directory.exists() and not directory.is_dir():
            raise ValueError(f"图像保存路径不是文件夹 · {directory}")
        if files["format"] not in FORMATS:
            raise ValueError("请选择 FITS 或 TIFF 保存格式")
        selected_slot = 0
        for step in steps:
            if step["kind"] == "filter":
                selected_slot = step["slot"]
            elif step["kind"] == "expose":
                selected_slot = step["filter_slot"] or selected_slot
                destination = output_path(files, step, filter_label(rig, selected_slot), 1)
                if available_space(destination.parent) == 0:
                    raise ValueError(f"图像保存目录空间已耗尽 · {destination.parent}")


def filter_label(rig, slot):
    return rig["filters"].get(slot, str(slot) if slot else "")


def check_mount_idle(client, mount):
    coordinates = client.property(mount, "EQUATORIAL_EOD_COORD")
    motion = (client.vectors.get((mount, f"TELESCOPE_MOTION_{axis}")) for axis in ("NS", "WE"))
    if coordinates.state in ("Busy", "Alert") or any(
            v and (v.state in ("Busy", "Alert") or "On" in v.values.values()) for v in motion):
        raise EquipmentError("赤道仪正在移动或状态异常，请先确认赤道仪已停止")
    if coordinates.permission == "ro":
        raise EquipmentError("赤道仪未提供可写的 GoTo 坐标")
    ra = IndiClient.read_number(coordinates, "RA")
    dec = IndiClient.read_number(coordinates, "DEC")
    if not (0 <= ra <= 24 and -90 <= dec <= 90):
        raise EquipmentError("赤道仪回报的坐标超出范围")
    return mount, ra * 15, dec


def check_external_guide(rig, cancel):
    if rig.get("guide_enabled"):
        state = request(rig["guide_host"], rig["guide_port"], "get_app_state", {}, cancel)
        if state not in ("Stopped", "Selected", "Looping"):
            raise EquipmentError(f"PHD2 当前处于 {state}，请先停止导星或在自动编排中启用导星")
        return state


def check_tracking_controls(client, mount):
    # Optional switches are absent on some drivers. If supplied, do not
    # discover an incompatible tracking mode only after the first slew.
    for name, choice in (("TELESCOPE_TRACK_MODE", "TRACK_SIDEREAL"), ("TELESCOPE_TRACK_STATE", "TRACK_ON")):
        control = client.vectors.get((mount, name))
        if control is None:
            continue
        enabled = control.values.get(choice) == "On"
        read_only_mode = name == "TELESCOPE_TRACK_MODE" and control.permission == "ro"
        if (choice not in control.values or control.state == "Alert"
                or not enabled and (read_only_mode or control.state == "Busy")):
            raise EquipmentError(f"无法启用恒星时跟踪 · {name}，请检查赤道仪状态及驱动")


def check_accessory_controls(client, rig, actions):
    """Reject unsupported controls before the first change to any device."""
    automatic = next((step["sky"] for step in actions if "sky" in step), None)
    if automatic:
        mount = rig["names"]["mount"]
        compare_mount_site(client, mount, automatic)
        check_mount_idle(client, mount)
        check_tracking_controls(client, mount)
        mode = client.property(mount, "ON_COORD_SET")
        if "TRACK" not in mode.values or mode.permission == "ro" or mode.state in ("Busy", "Alert"):
            raise EquipmentError("赤道仪不支持 GoTo 跟踪或状态异常，请先检查驱动")
        motion = next(step["kind"] for step in actions if step["kind"] in ("unpark", "park", "goto"))
        park = client.vectors.get((mount, "TELESCOPE_PARK"))
        if any(s["kind"] in ("park", "unpark") for s in actions):
            park = client.property(mount, "TELESCOPE_PARK")
            if park.permission == "ro" or not {"PARK", "UNPARK"} <= park.values.keys():
                raise EquipmentError("赤道仪不支持计划中的停泊操作，请关闭自动停泊后重新编排")
        if park and (park.state in ("Busy", "Alert") or motion == "goto" and park.values.get("PARK") == "On"):
            raise EquipmentError("请先确认赤道仪停泊状态并解除停泊，或重新编排并启用自动解除停泊")
    for step in actions:
        kind = step["kind"]
        if kind in ("cool", "cooler_off"):
            client.check_cooling(rig["names"]["camera"], step["temperature"] if kind == "cool" else None)
        elif kind in ("flat_open", "flat_close", "light_on", "light_off"):
            panel = rig["names"]["flat"]
            if kind not in client.equipment(panel).flat_actions:
                prop = "CAP_PARK" if kind.startswith("flat_") else "FLAT_LIGHT_CONTROL"
                raise EquipmentError(f"{panel} 不支持「{STEP_NAMES[kind]}」（{prop}），请核对设备或移除该步骤")


def check_camera_limits(client, rig, actions, wheel):
    slots = {slot for slot, _ in wheel.filter_slots} if wheel else set()
    position = None
    for step in actions:
        kind = step["kind"]
        if kind == "expose":
            seconds = step["exposure"]
        elif kind == "goto" and step["center"]:
            seconds = rig["center_exposure"]
        elif kind == "refocus":
            seconds = rig["autofocus_exposure"]
        elif kind == "filter":
            seconds = None
        else:
            continue
        if seconds is not None:
            client.check_capture(rig["names"]["camera"], seconds, step)
        chosen = step.get("filter_slot", step.get("slot"))
        if chosen:
            if slots and chosen not in slots:
                raise EquipmentError(f"{wheel.name} 未报告滤镜槽位 {chosen}")
            if position is None:
                position = client.property(rig["names"]["filter"], "FILTER_SLOT")
            if position.state in ("Alert", "Busy"):
                raise EquipmentError("滤镜轮正在移动或状态异常，请先确认槽位")
            actual = IndiClient.read_number(position, "FILTER_SLOT_VALUE")
            if position.permission == "ro" and actual != chosen:
                raise EquipmentError(f"滤镜轮只读，不能转到槽位 {chosen}")


def prepare_camera(client, device, values):
    if is_usb(device):
        if "exposure" in values:
            client.check_capture(device, values["exposure"], values)
        return
    switch = client.property(device, "CCD_FRAME_TYPE")
    # Property definitions arrive in several messages on slower drivers.
    client.discover_equipment(.25)
    client.property(device, "CCD_EXPOSURE")
    if "exposure" in values:
        client.check_capture(device, values["exposure"], values)
    else:
        client.check_camera_idle(device)
    if "FRAME_" + values["frame"] not in switch.values:
        raise EquipmentError("相机驱动不支持所选帧类型")
    client.prepare_gphoto(device)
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
    transfer = client.vectors.get((device, "CCD_TRANSFER_FORMAT"))
    if transfer and "FORMAT_FITS" in transfer.values:
        client.select(device, "CCD_TRANSFER_FORMAT", "FORMAT_FITS")


def camera_bayer(client, device):
    capture = client.vectors.get((device, "CCD_CAPTURE_FORMAT"))
    if capture and any(value == "On" and any(token in key.upper() for token in ("RGB", "MONO", "Y8"))
                       for key, value in capture.values.items()):
        return ""
    cfa = client.vectors.get((device, "CCD_CFA"))
    values = cfa.values if cfa else {}
    return bayer_pattern(values.get("CFA_TYPE", ""), values.get("CFA_OFFSET_X", 0),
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
    if "center" in step:
        actions[-1]["center"] = step["center"]
    if step["guided"]:
        actions.append({"kind": "guide"})
    actions.append({**step, "kind": "expose"})
    if step["guided"]:
        actions.append({"kind": "stop_capture"})
    return [{**action, "deadline": step["deadline"]} for action in actions]


def check_window(step, seconds=0):
    if "deadline" in step and time() + seconds >= step["deadline"]:
        raise EquipmentError("目标观测窗口已结束或剩余时间不足，请重新生成计划")


def check_live_sky(client, rig, action, seconds=0):
    sky = action.get("sky")
    if sky is None:
        return
    now = time()
    if now < sky["start"]:
        raise EquipmentError("系统时间早于目标开拍时刻，请核对时钟后重新编排")
    mount = rig["names"]["mount"]
    compare_mount_site(client, mount, sky)
    position = check_mount_idle(client, mount)
    if "pointing" in sky and separation(position, sky["pointing"]) > .5:
        raise EquipmentError("赤道仪实际指向较转向完成时偏移超过 0.5°，请核对跟踪和指向后重新编排")
    check_sky([(sky, now, now + seconds)])
    check_window(action, seconds)


def sync_mount(frame, host, port, mount, cancel, progress):
    if not mount or frame.wcs is None:
        raise EquipmentError("请先连接赤道仪，并提供已解算的图像")
    center, _, _ = center_and_scale(frame)
    with IndiClient(host, port, cancel) as client:
        if not client.equipment(mount).connected:
            raise EquipmentError("赤道仪未连接")
        client.discover_equipment(.25)
        progress("正在同步赤道仪坐标…")
        reported = client.sync_coordinates(mount, center)
    return f"赤道仪已确认同步 · RA {reported.ra.hour:.5f} h · Dec {reported.dec.deg:+.5f}°（JNow）"


def capture_frame(client, camera, exposure, rig, step, cancel, progress, *, bayer="", debayer=True,
                  feedback=None, exposure_label=""):
    for attempt in range(2):
        check_cancel(cancel)
        # A retry is a new observation. Discard the previous attempt's guide
        # interval along with its damaged image, and require a fresh lock.
        quality = feedback.wait_ready() if feedback is not None else None
        check_window(step, exposure)
        if "deadline" in step and (step.get("kind") in ("expose", "refocus") or "sky" in step):
            client.check_tracking(rig["names"]["mount"])
        slot = step.get("filter_slot")
        wheel = client.check_filter(rig["names"]["filter"], slot) if slot else None
        check_live_sky(client, rig, step, exposure)
        timeout = rig["camera_timeout"]
        if step.get("kind") == "refocus" and "deadline" in step:
            timeout = min(timeout, max(0, step["deadline"] - time() - exposure))
        if exposure_label and not attempt:
            progress(exposure_label)
        try:
            payload = client.take_exposure(camera, exposure, timeout)
            # The camera may include readout in the transfer. Preview and
            # saving on this computer are outside the acquisition interval.
            guide_notice = feedback.frame_notice(quality) if feedback is not None else ""
            try:
                frame = decode_frame(payload, rig["preview_stretch"], bayer=bayer, debayer=debayer)
            except (OSError, ValueError) as problem:
                raise ImageTransferError(str(problem)) from problem
            if guide_notice:
                frame.notice = " · ".join(filter(None, (frame.notice, guide_notice)))
            if wheel:
                frame.wheel_slot, frame.wheel_filter = wheel
                header_filter = str(frame.header.get("FILTER", "")).strip()
                if (header_filter and frame.wheel_filter
                        and header_filter.casefold() != frame.wheel_filter.casefold()):
                    notice = (f"滤镜轮槽位 {frame.wheel_slot} 为 {frame.wheel_filter}，"
                              f"相机 FITS 记录为 {header_filter}，请核对滤镜名称")
                    frame.notice = " · ".join(filter(None, (frame.notice, notice)))
            return payload, frame
        except ImageTransferError as error:
            if is_usb(camera):
                raise EquipmentError(f"USB 照片读取失败，请检查存储卡，未重复拍摄 · {error}") from error
            if attempt:
                raise ImageTransferError(f"重拍后仍无法读取相机 FITS · {error}") from error
            progress(f"相机已完成曝光，但 FITS 无法读取 · {error} · 重拍本帧一次")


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
        check_live_sky(client, rig, step)
        mode = client.vectors.get((mount, "ON_COORD_SET"))
        if not rig["no_sync"] and mode and "SYNC" in mode.values and mode.permission != "ro":
            client.sync_coordinates(mount, center)
            command = target
        else:
            command = command.directional_offset_by(center.position_angle(target), offset)
            if "sky" in step:
                # A safe catalogue target need not imply a safe offset slew.
                correction = dict(step["sky"], ra=command.ra.deg, dec=command.dec.deg)
                begin = time()
                check_sky([(correction, begin, begin + rig["settle"])])
        check_cancel(cancel)
        check_window(step)
        check_live_sky(client, rig, step)
        progress(f"正在修正赤道仪指向 · 第 {attempt + 1} 次")
        client.slew(mount, command.ra.deg, command.dec.deg, rig["settle"])


def compile_steps(steps, rig):
    jobs = []
    elapsed = 0.0
    for index, step in enumerate(steps, 1):
        actions = [action.copy() for action in expand_target(step)]
        if step["kind"] == "timed_target":
            batches, elapsed = focus_batches(step["count"], step["exposure"],
                                            step.get("refocus_interval", 0), elapsed)
            if any(due for _, due in batches):
                actions = add_refocus(actions, batches, rig, step["guided"])
            if "min_altitude" in step:
                guard = {key: step[key] for key in ("target", "ra", "dec", "start", "guided", "latitude", "longitude",
                                                    "elevation", "min_altitude", "sun_limit")}
                for action in actions:
                    action["sky"] = guard
                actions[0]["integration"] = step["planned_seconds"]
        # A compact plan with a refocus after every frame can expand to
        # millions of actions even when the input file is small.
        if len(jobs) + len(actions) > 100000:
            raise ValueError("计划展开后超过 100000 个动作，请拆分计划或调整对焦间隔")
        jobs.extend((index, action) for action in actions)
    for _, action in jobs:
        if action["kind"] == "goto":
            action.setdefault("center", rig.get("goto_center", False))
    return jobs


def add_refocus(actions, batches, rig, guided):
    index = next(i for i, action in enumerate(actions) if action["kind"] == "expose")
    original = actions[index]
    result = actions[:index - int(guided)]
    result[0]["integration"] += sum(due for _, due in batches) * focus_budget(rig, guided)
    deadline = original["deadline"]
    offset = 0
    for count, due in batches:
        if due:
            if guided and offset:
                result.append({"kind": "stop_capture", "deadline": deadline})
            result.append({"kind": "refocus", "deadline": deadline, "target": original["target"],
                           "binning": original["binning"], "filter_slot": original["filter_slot"],
                           "next_exposure": original["exposure"]})
        if guided and (not offset or due):
            result.append({"kind": "guide", "deadline": deadline})
        result.append({**original, "count": count, "batch_offset": offset, "batch_count": original["count"]})
        offset += count
    return result + actions[index + 1:]


def validate_windows(steps, rig):
    from .sequence import check_order

    check_order(steps)
    intervals = []
    cursor = 0
    elapsed = 0.
    for step in steps:
        if step["kind"] == "timed_target":
            check_window(step, step["count"] * step["exposure"])
            if any(rig.get(key) is None or not isfinite(rig[key]) for key in ("latitude", "longitude")):
                raise EquipmentError("观测地点缺失或无效，请检查经纬度和海拔后重新保存")
            if (abs(step["latitude"] - rig["latitude"]) > .001
                    or longitude_difference(step["longitude"], rig["longitude"]) > .001):
                raise EquipmentError("观测地点已变更，请重新生成目标计划")
            if "min_altitude" not in step:
                continue
            if rig.get("elevation") is None or abs(step["elevation"] - rig["elevation"]) > 1:
                raise EquipmentError("观测地点海拔已变更，请重新生成目标计划")
            batches, elapsed = focus_batches(step["count"], step["exposure"], step["refocus_interval"], elapsed)
            required = slot_budget(step, step["count"], step["guided"], step["unpark"],
                                   {**rig, "goto_center": step["center"]}, sum(due for _, due in batches))
            if required > step["planned_seconds"]:
                raise EquipmentError("设备或对焦参数改变，原预留时长不足，请重新编排")
            now = time()
            begin = max(cursor, step["start"], now)
            cursor = begin + step["planned_seconds"]
            if cursor >= step["deadline"] or step["start"] > now + 86400:
                raise EquipmentError(f"{step['target']} 的剩余观测窗口不足或时间异常，请重新编排")
            intervals.append((step, begin, cursor))
            if len(intervals) > 32:
                raise EquipmentError("自动编排超过 32 个目标，请拆分计划")
    check_sky(intervals)


def check_connected(client, devices, progress):
    for device in sorted(set(devices)):
        progress(f"检查 {device}")
        if not client.equipment(device).connected:
            raise EquipmentError(f"{device} 未连接，请先在设备页连接或运行 astrow connect")


def select_filter(client, rig, slot, cancel):
    if slot:
        client.position(rig["names"]["filter"], "FILTER_SLOT", "FILTER_SLOT_VALUE", slot)
        cancel.wait(rig["filter_settle"])


def refocus(client, step, rig, cancel, progress):
    from .autofocus import autofocus

    check_window(step, step["next_exposure"])
    select_filter(client, rig, step["filter_slot"], cancel)
    options = {"step": rig["autofocus_step"], "exposure": rig["autofocus_exposure"],
               "binning": step["binning"], "settle": rig["focus_settle"]}
    progress(f"{step['target']} · 到达累计曝光间隔，开始自动对焦")
    deadline = step["deadline"] - step["next_exposure"]
    result = autofocus(rig, options, cancel, progress, lambda *_: None, progress,
                       client=client, deadline=deadline, sky=step.get("sky"))
    progress(result)


def run_steps(steps, rig, files, save, cancel, progress, image_ready, *, step_started=None, action_started=None):
    validate_windows(steps, rig)
    jobs = compile_steps(steps, rig)
    actions = [action for _, action in jobs]
    preflight(actions, rig, files, save)
    if any(s["kind"] == "goto" and s["center"] for s in actions):
        check_solver(rig["index_dir"])
    roles = required_roles(actions)
    if any(step.get("guided") for step in steps):
        if not request(rig["guide_host"], rig["guide_port"], "get_connected", {}, cancel):
            raise EquipmentError("请先连接 PHD2 导星设备")
        if any(s["kind"] == "guide" and "sky" in s for s in actions):
            check_guide_exposure(rig, cancel)
    by_role = rig["names"]
    frame_index = 0
    selected_slot = 0
    centered = ""
    guiding_started = False
    pending_final_park = actions[-1]["kind"] == "park"
    mount_command_started = False
    with ExitStack() as stack:
        client = stack.enter_context(observing_link(rig, roles, cancel, IndiClient))
        check_connected(client, (by_role[role] for role in roles), progress)
        # Reject incompatible batches before slewing, unparking or starting guiding.
        if "camera" in roles and (len(actions) > 1 or actions[0].get("filter_slot")):
            client.property(by_role["camera"], "CCD_EXPOSURE")
            client.discover_equipment(.35)
            wheel = client.equipment(by_role["filter"]) if "filter" in roles else None
            check_camera_limits(client, rig, actions, wheel)
        elif "flat" in roles or any(s["kind"] in ("cool", "cooler_off") for s in actions):
            # CONNECTION can arrive in a separate packet before the controls.
            client.discover_equipment(.35)
        check_accessory_controls(client, rig, actions)
        if any(action["kind"] == "refocus" for action in actions):
            from .autofocus import focus_position

            focus_position(client, by_role["focus"])
        try:
            for i, step in jobs:
                kind = step["kind"]
                check_cancel(cancel)
                if kind != "stop_capture":
                    check_window(step)
                if step_started is not None:
                    step_started(i - 1)
                if action_started is not None:
                    action_started(i, step)
                if "sky" in step and kind in ("goto", "unpark", "guide", "refocus"):
                    client.read_pending()
                    check_live_sky(client, rig, step)
                if kind in ("goto", "mount_jog", "unpark", "park"):
                    mount_command_started = True
                title = STEP_NAMES.get(kind) or {
                    "mount_jog": "手动微调赤道仪", "window": "等待观测窗口", "refocus": "间隔自动对焦"}[kind]
                progress(f"步骤 {i}/{len(steps)} · {title}")
                if kind == "window":
                    progress(f"{step['target']} · 计划开始于 {datetime.fromtimestamp(step['start']):%m-%d %H:%M}")
                    report_at = monotonic() + 60
                    while time() < step["start"]:
                        check_cancel(cancel)
                        client.pump()
                        if "sky" in step and monotonic() >= report_at:
                            remaining = max(0, step["start"] - time())
                            progress(f"{step['target']} · 等待开窗 · 还需约 {remaining / 60:.0f} 分钟")
                            report_at = monotonic() + 60
                    check_window(step, step["integration"])
                    if "sky" in step:
                        if step["sky"]["guided"]:
                            if not request(rig["guide_host"], rig["guide_port"], "get_connected", {}, cancel):
                                raise EquipmentError("PHD2 导星设备已断开，请先重新连接")
                            check_guide_exposure(rig, cancel)
                        else:
                            check_external_guide(rig, cancel)
                        if any(action["kind"] == "goto" and action["center"] for j, action in jobs if j == i):
                            check_solver(rig["index_dir"])
                        client.read_pending()
                        check_live_sky(client, rig, step, step["integration"])
                        check_tracking_controls(client, by_role["mount"])
                        check_connected(client, (by_role[role] for role in roles), progress)
                        check_camera_limits(client, rig, [s for j, s in jobs if j == i],
                                            client.equipment(by_role["filter"]) if "filter" in roles else None)
                        progress(f"{step['target']} · 观测地点、实时高度和观测窗口已复核")
                elif kind == "goto":
                    mount = by_role["mount"]
                    client.slew(mount, step["ra"], step["dec"], rig["settle"])
                    if "deadline" in step:
                        mode = client.vectors.get((mount, "TELESCOPE_TRACK_MODE"))
                        if mode and mode.values.get("TRACK_SIDEREAL") != "On":
                            client.select(mount, "TELESCOPE_TRACK_MODE", "TRACK_SIDEREAL")
                        tracking = client.vectors.get((mount, "TELESCOPE_TRACK_STATE"))
                        if tracking and tracking.values.get("TRACK_ON") != "On":
                            if tracking.permission == "ro":
                                raise EquipmentError("赤道仪到位后仍未开始跟踪，驱动只提供只读状态")
                            client.select(mount, "TELESCOPE_TRACK_STATE", "TRACK_ON")
                        progress("已到位 · 恒星时跟踪" if mode else "已到位 · 使用赤道仪驱动跟踪模式")
                    if step["center"]:
                        centered = center_target(client, step, rig, cancel, progress)
                        progress(centered)
                    if "sky" in step:
                        # Compare subsequent readbacks to the actual, possibly
                        # solve-corrected driver position, not just catalogue RA.
                        client.read_pending()
                        step["sky"]["pointing"] = check_mount_idle(client, mount)
                elif kind == "mount_jog":
                    client.discover_equipment(.25)
                    client.jog(by_role["mount"], step["direction"])
                elif kind in ("park", "unpark"):
                    client.park(by_role["mount"], kind == "park")
                    if kind == "park" and step is actions[-1]:
                        pending_final_park = False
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
                    selected_slot = step["slot"]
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
                elif kind in ("cool", "cooler_off"):
                    client.set_cooling(by_role["camera"], step["temperature"] if kind == "cool" else None)
                elif kind in ("guide", "stop_capture", "dither", "guide_loop"):
                    if kind in ("guide", "guide_loop"):
                        guiding_started = True
                    ph_command(rig, "loop" if kind == "guide_loop" else kind, cancel)
                    if kind == "stop_capture":
                        guiding_started = False
                elif kind == "wait":
                    cancel.wait(step["seconds"])
                elif kind == "refocus":
                    refocus(client, step, rig, cancel, progress)
                elif kind == "expose":
                    select_filter(client, rig, step["filter_slot"], cancel)
                    selected_slot = step["filter_slot"] or selected_slot
                    if selected_slot and not step["filter_slot"]:
                        step = {**step, "filter_slot": selected_slot}
                    camera = by_role["camera"]
                    prepare_camera(client, camera, step)
                    fallback = camera_bayer(client, camera) if step["binning"] == "1×1" else ""
                    monitor = (GuideFeedback(rig, step["adaptive"], cancel, progress, adjust_exposure=guiding_started)
                               if step.get("guided") else nullcontext())
                    with monitor as feedback:
                        for j in range(step["count"]):
                            ordinal = step.get("batch_offset", 0) + j + 1
                            total = step.get("batch_count", step["count"])
                            payload, frame = capture_frame(
                                client, camera, step["exposure"], rig, step, cancel, progress,
                                bayer=fallback, debayer=step["binning"] == "1×1", feedback=feedback,
                                exposure_label=f"曝光 {ordinal}/{total} · {step['exposure']:g} s")
                            frame_index += 1
                            destination = None
                            if save:
                                filter_name = filter_label(rig, step["filter_slot"])
                                try:
                                    destination = save_frame(payload, frame, files, step, filter_name, frame_index)
                                except OSError as error:
                                    raise EquipmentError(f"图像保存失败 · {files['directory']} · {error.strerror or error}") from error
                                progress(f"已保存 {destination.name}")
                            if frame.notice:
                                progress(f"{destination.name if destination else f'第 {ordinal} 帧'} · {frame.notice}")
                            try:
                                if selected_slot:
                                    client.check_filter(by_role["filter"], selected_slot)
                                if "deadline" in step:
                                    client.check_tracking(by_role["mount"])
                            except (EquipmentError, OSError) as error:
                                frame.notice = " · ".join(filter(None, (frame.notice, str(error))))
                                image_ready(frame, str(destination) if destination else "")
                                raise
                            image_ready(frame, str(destination) if destination else "")
                            interval = step["dither_every"]
                            if j + 1 < step["count"]:
                                if interval and ordinal % interval == 0:
                                    progress("PHD2 抖动与稳定")
                                    ph_command(rig, "dither", cancel)
                                cancel.wait(step["delay"])
                check_cancel(cancel)
        except Exception as error:
            notices = []
            if guiding_started:
                try:
                    ph_command(rig, "stop_capture", Event())
                except (EquipmentError, OSError, ValueError):
                    notices.append("PHD2 停止请求失败，请检查导星状态")
            if pending_final_park and mount_command_started:
                notices.append("计划末尾的停泊尚未确认，请检查赤道仪状态")
            if notices:
                raise EquipmentError("。".join([str(error) or type(error).__name__, *notices])) from error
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
