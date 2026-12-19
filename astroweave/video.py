"""Native INDI timed SER recording."""

from base64 import b64decode
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from queue import Empty
from struct import unpack_from
from threading import Event
from time import monotonic
from uuid import uuid4
import zlib

import numpy as np
from PyQt6.QtGui import QImage

from .exposure import bayer_rgb
from .indi import Cancelled, EquipmentError, IndiClient, MAX_BLOB, check_cancel
from .observing import camera_bayer


@dataclass(frozen=True)
class VideoRecording:
    directory: str
    duration: int
    exposure: float
    gain: int


def video_image(extension, data, width, height, pattern):
    data = b64decode(data)
    if extension.endswith((".jpg", "_jpg", ".jpeg")):
        return QImage.fromData(data)
    if extension == ".stream.z":
        decoder = zlib.decompressobj()
        data = decoder.decompress(data, MAX_BLOB + 1)
        if not decoder.eof or len(data) > MAX_BLOB:
            return QImage()
    elif extension != ".stream":
        return QImage()
    count = width * height
    if count <= 0 or len(data) not in (count, 2 * count, 3 * count):
        return QImage()
    if len(data) == 3 * count:
        pixels = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 3)
    elif len(data) == 2 * count:
        pixels = (np.frombuffer(data, dtype="<u2").reshape(height, width) >> 8).astype(np.uint8)
    else:
        pixels = np.frombuffer(data, dtype=np.uint8).reshape(height, width)
    if pixels.ndim == 2 and pattern and min(height, width) >= 2:
        pixels = bayer_rgb(pixels, pattern, max(1, width // 1600)).astype(np.uint8).transpose(1, 2, 0)
    elif width > 1600:
        step = (width + 1599) // 1600
        pixels = pixels[::step, ::step]
    pixels = np.ascontiguousarray(pixels)
    h, w = pixels.shape[:2]
    mode = QImage.Format.Format_RGB888 if pixels.ndim == 3 else QImage.Format.Format_Grayscale8
    return QImage(pixels.data, w, h, pixels.strides[0], mode).copy()


@contextmanager
def video_stream(client, name):
    prop = "CCD_VIDEO_STREAM"
    stream = client.property(name, prop)
    if stream.values.get("STREAM_ON") == "On":
        raise EquipmentError("相机的视频流已开启，请先停止已有预览")
    client.enable_camera_images(name)
    check_cancel(client.cancel)
    marker = client.write(name, prop, {"STREAM_ON": "On", "STREAM_OFF": "Off"})

    def ready():
        current = client.vectors.get((name, prop))
        if current is None:
            raise EquipmentError("相机已停止提供视频流")
        if current.revision <= marker:
            return None
        if current.state == "Alert":
            raise EquipmentError(current.message or "相机驱动无法启动视频预览")
        return True if current.values.get("STREAM_ON") == "On" else None

    try:
        client.wait(ready, 10, "启动视频预览")
        yield
    finally:
        cancel, client.cancel = client.cancel, Event()
        try:
            client.select(name, prop, "STREAM_OFF", seconds=10, force=True)
        finally:
            client.cancel = cancel


def preview_pump(client, name, image_ready):
    next_frame = 0

    def preview():
        nonlocal next_frame
        blob = client.images.pop((name, "CCD1"), None)
        if blob is None or monotonic() < next_frame:
            return False
        dims = client.vectors.get((name, "CCD_STREAM_FRAME"))
        if dims is None:
            dims = client.vectors.get((name, "CCD_FRAME"))
        dimensions = dims.values if dims else {}
        _, extension, data = blob
        try:
            width = int(float(dimensions.get("WIDTH", 0)))
            height = int(float(dimensions.get("HEIGHT", 0)))
            image = video_image(extension, data, width, height, camera_bayer(client, name))
        except (ValueError, OverflowError, zlib.error):
            return False
        if image.isNull():
            return False
        next_frame = monotonic() + .08
        image_ready(image, "")
        return True

    return preview


def configure_video(client, name, exposure, gain):
    client.command(name, "STREAMING_EXPOSURE", {"STREAMING_EXPOSURE_VALUE": exposure})
    if gain >= 0:
        client.set_camera_control(name, "GAIN", gain)


def preview_video(rig, exposure, cancel, progress, image_ready, *, gain=-1, adjustments=None):
    name = rig["names"]["camera"]
    if not name:
        raise EquipmentError("请先在「设备」中选择并连接相机")
    recording = None
    with IndiClient(rig["host"], rig["port"], cancel) as client:
        if not client.equipment(name).connected:
            raise EquipmentError("相机未连接")
        stream = client.property(name, "CCD_VIDEO_STREAM")
        if not {"STREAM_ON", "STREAM_OFF"} <= stream.values.keys():
            raise EquipmentError("当前相机驱动没有提供标准 INDI 视频预览")
        record = client.vectors.get((name, "RECORD_STREAM"))
        if record and record.values.get("RECORD_OFF") != "On":
            raise EquipmentError("相机正在录制")
        try:
            while not cancel.is_set():
                configure_video(client, name, exposure, gain)
                with video_stream(client, name):
                    next_image = preview_pump(client, name, image_ready)
                    deadline = monotonic() + exposure + 10
                    receiving = False

                    def activity():
                        nonlocal deadline, receiving
                        requested = (exposure, gain)
                        if adjustments is not None:
                            try:
                                while True:
                                    requested = adjustments.get_nowait()
                                    if isinstance(requested, VideoRecording):
                                        return requested
                            except Empty:
                                pass
                        if requested != (exposure, gain):
                            return requested
                        if next_image():
                            deadline = monotonic() + exposure + 10
                            if not receiving:
                                progress("实时预览中")
                                receiving = True
                        elif monotonic() >= deadline:
                            raise EquipmentError("等待视频预览帧超时")
                        return None

                    updated = client.wait(activity, float("inf"), "等待视频预览或参数调整")
                if isinstance(updated, VideoRecording):
                    recording = updated
                    break
                exposure, gain = updated
                progress("正在应用视频参数…")
        except Cancelled:
            pass
    if recording is not None:
        return record_ser(rig, recording.directory, recording.exposure, recording.duration,
                          cancel, progress, image_ready, gain=recording.gain)
    return "已停止预览"


def record_ser(rig, directory, exposure, duration, cancel, progress, image_ready=None, *, gain=-1):
    name = rig["names"]["camera"]
    if not name:
        raise EquipmentError("请先在「设备」中选择并连接相机")
    path = PurePosixPath(directory)
    if not path.is_absolute() or "\n" in directory:
        raise ValueError("请填写 INDI 服务器上的绝对保存路径")
    if any(token in directory for token in ("_D_", "_H_", "_T_", "_F_", ":")):
        raise ValueError("保存目录含有 INDI 会替换的字符，请选择其他路径")
    local = rig["host"].strip().casefold() in ("localhost", "127.0.0.1", "::1")
    if local:
        Path(path).mkdir(parents=True, exist_ok=True)
    stem = f"AstroWeave-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}"
    destination = path / (stem + ".ser")
    with IndiClient(rig["host"], rig["port"], cancel) as client:
        if not client.equipment(name).connected:
            raise EquipmentError("相机未连接")
        client.discover_equipment(.35)
        record = client.vectors.get((name, "RECORD_STREAM"))
        if record is None:
            raise EquipmentError("当前相机驱动没有提供 INDI 视频录制功能")
        if "RECORD_DURATION_ON" not in record.values:
            raise EquipmentError("当前相机驱动不支持定时视频录制")
        if record.values.get("RECORD_OFF") != "On" or record.state == "Busy":
            raise EquipmentError("相机已经在录制")
        client.select(name, "CCD_STREAM_RECORDER", "SER")
        configure_video(client, name, exposure, gain)
        client.command(name, "RECORD_FILE", {"RECORD_FILE_DIR": directory, "RECORD_FILE_NAME": stem})
        client.command(name, "RECORD_OPTIONS", {"RECORD_DURATION": duration})
        live_preview = image_ready and (name, "CCD_VIDEO_STREAM") in client.vectors
        stream = video_stream(client, name) if live_preview else nullcontext()
        with stream:
            record_frames(client, name, duration, exposure, destination, record, cancel, progress,
                          preview_pump(client, name, image_ready) if live_preview else None)
    if not local:
        return f"录制结束 · INDI 服务器 {rig['host']} · {destination}"
    # INDI may publish RECORD_OFF immediately before it rewrites the header.
    finalize = Event()
    for _ in range(24):
        try:
            with Path(destination).open("rb") as recorded:
                header = recorded.read(178)
        except FileNotFoundError:
            header = b""
        if len(header) == 178 and header[:14].rstrip(b"\0") in (b"LUCAM-RECORDER", b"INDI-RECORDER"):
            frames = unpack_from("<I", header, 38)[0]
            if frames:
                return f"已保存 {frames} 帧 · {destination}"
        finalize.wait(.125)
    raise EquipmentError(f"未能确认 SER 中有已保存的视频帧 · {destination}")


def record_frames(client, name, duration, exposure, destination, record, cancel, progress, preview):
    check_cancel(cancel)
    marker = client.write(name, "RECORD_STREAM", {key: "On" if key == "RECORD_DURATION_ON" else "Off"
                                                 for key in record.values})

    def reading():
        if preview:
            preview()
        current = client.vectors.get((name, "RECORD_STREAM"))
        if current is None or current.revision > marker and current.state == "Alert":
            raise EquipmentError("相机驱动无法启动或继续录制")
        return current

    try:
        client.wait(lambda: True if reading().revision > marker else None, 12, "等待相机录制确认")
        progress(f"录制中 · {duration:g} 秒 · {destination.name}")
        client.wait(lambda: True if reading().values.get("RECORD_OFF") == "On" else None,
                    duration + max(exposure * 2, 15), "等待相机结束录制")
    except (EquipmentError, OSError) as error:
        try:
            client.cancel = Event()
            client.select(name, "RECORD_STREAM", "RECORD_OFF", seconds=10, force=True)
        except (EquipmentError, OSError) as stop_error:
            raise EquipmentError(f"{error}。未确认驱动停止，请检查 INDI 录制状态") from stop_error
        finally:
            client.cancel = cancel
        if not isinstance(error, Cancelled):
            raise
        progress("已停止录制，检查已保存的帧")
