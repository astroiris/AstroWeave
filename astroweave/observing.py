"""Run a snapshot, mount GoTo, or an ordered imaging sequence."""

from contextlib import ExitStack
from datetime import datetime
from threading import Event
from time import monotonic

from .devices import device_key, filter_presets
from .exposure import FORMATS, bayer_pattern, decode_frame, filename_preview, save_frame
from .indi import Cancelled, EquipmentError, IndiClient, check_cancel
from .phd2 import request


ROLE_NAMES = {"camera": "相机", "mount": "赤道仪", "focus": "电调焦", "frame": "场旋器", "filter": "滤镜轮", "flat": "平场板"}


def rig_settings(settings):
    value = settings.value
    guide = device_key("guide")
    return {
        "host": value("connection/host", "localhost", type=str),
        "port": value("connection/port", 7624, type=int),
        "names": {key: value(f"connection/{key}", "", type=str).strip() for key in ROLE_NAMES},
        "camera_bayer": value(device_key("camera") + "bayer", "自动", type=str),
        "camera_sensor": value(device_key("camera") + "sensor_type", "自动", type=str),
        "camera_timeout": value(device_key("camera") + "timeout", 30, type=int),
        "settle": value(device_key("mount") + "settle", 5.0, type=float),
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
        elif kind in ("cool", "cooler_off"):
            required.add("camera")
        elif kind in ("filter", "focus", "frame"):
            required.add(kind)
        elif kind in ("flat_open", "flat_close"):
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
    binning = int(values["binning"].split("×")[0])
    if (device, "CCD_BINNING") in client.vectors or binning != 1:
        axes = {"HOR_BIN": binning, "VER_BIN": binning}
        client.command(device, "CCD_BINNING", axes,
                       confirm=lambda vector: all(client.matches(vector, axis, value) for axis, value in axes.items()))
    for name, attribute in (("GAIN", "gain"), ("OFFSET", "offset")):
        value = values[attribute]
        if value < 0:
            continue
        control = client.wait(lambda: client.camera_control(device, name), 3,
                              f"等待驱动公布 {name} 控制（也可选择「跟随驱动」）")
        prop, key, _ = control
        client.position(device, prop, key, value, tolerance=.01, seconds=12)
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


def run_steps(steps, rig, files, save, cancel, progress, image_ready):
    preflight(steps, rig, files, save)
    roles = required_roles(steps)
    by_role = rig["names"]
    frame_index = 0
    guiding_started = False
    with ExitStack() as stack:
        client = stack.enter_context(IndiClient(rig["host"], rig["port"], cancel)) if roles else None
        for device in sorted({by_role[role] for role in roles}):
            progress(f"检查 {device}")
            if not client.equipment(device).connected:
                raise EquipmentError(f"{device} 未连接。请在「设备」页面连接后重试")
        try:
            for i, step in enumerate(steps, 1):
                kind = step["kind"]
                check_cancel(cancel)
                title = "手动微调赤道仪" if kind == "mount_jog" else STEP_NAMES[kind]
                progress(f"步骤 {i}/{len(steps)} · {title}")
                if kind == "goto":
                    client.slew(by_role["mount"], step["ra"], step["dec"], rig["settle"])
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
                    for j in range(step["count"]):
                        check_cancel(cancel)
                        progress(f"曝光 {j+1}/{step['count']} · {step['exposure']:g} s")
                        payload = client.take_exposure(camera, step["exposure"], rig["camera_timeout"])
                        frame = decode_frame(payload, rig["preview_stretch"], bayer=fallback, debayer=debayer)
                        frame_index += 1
                        destination = None
                        if save:
                            filter_name = rig["filters"].get(step["filter_slot"],
                                         str(step["filter_slot"]) if step["filter_slot"] else "")
                            destination = save_frame(payload, frame, files, step, filter_name, frame_index)
                            progress(f"已保存 {destination.name}")
                        image_ready(frame, str(destination) if destination else "")
                        interval = step["dither_every"]
                        if j + 1 < step["count"]:
                            if interval and (j+1) % interval == 0:
                                progress("PHD2 抖动与稳定")
                                ph_command(rig, "dither", cancel)
                            cancel.wait(step["delay"])
                check_cancel(cancel)
        except (EquipmentError, OSError, ValueError) as error:
            if guiding_started:
                try:
                    ph_command(rig, "stop_capture", Event())
                except (EquipmentError, OSError, ValueError):
                    raise EquipmentError(f"{error}。PHD2 停止请求失败，请检查导星状态") from error
            raise
    return f"完成 {len(steps)} 个步骤 · {frame_index} 张图像"


def move(client, device, prop, field, value, abort, **kwargs):
    try:
        client.position(device, prop, field, value, **kwargs)
    except Cancelled as error:
        if not client.abort(device, abort):
            raise EquipmentError(f"{error}。无法发送停止请求，请检查设备") from error
        raise


STEP_NAMES = {
    "goto": "GoTo 转向", "expose": "曝光批次", "filter": "切换滤镜", "focus": "移动电调焦",
    "flat_open": "打开平场板", "flat_close": "关闭平场板",
    "frame": "转动场旋器", "guide": "开始导星", "stop_capture": "停止导星", "cool": "相机制冷",
    "cooler_off": "关闭制冷", "wait": "等待", "park": "停泊", "unpark": "解除停泊",
    "guide_loop": "导星循环曝光", "dither": "导星抖动",
}
