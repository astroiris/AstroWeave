"""Terminal startup checks that only read configuration and endpoint state."""

from importlib.util import find_spec
import os
from shutil import which
from threading import Event
from xml.etree.ElementTree import ParseError


def diagnose(config):
    from .cli import settings_for

    checks = []

    def add(name, state, detail):
        checks.append({"name": name, "state": state, "detail": detail})

    missing = [module for module in ("PyQt6", "astropy", "numpy", "scipy", "tifffile") if find_spec(module) is None]
    if missing:
        add("运行依赖", "error", "缺少 " + "、".join(missing) + "，请检查 AstroWeave 安装")
        return checks
    try:
        from PyQt6.QtCore import QSettings
        from .components import DRIVERS, LOCAL_HOSTS, WINDOWS_INDI_HINT, enabled_drivers, program
        from .connections import server_address
        from .indi import EquipmentError, IndiClient
        from .phd2 import launch_options, request
        from .session import hardware_lock
        from .usb_camera import available as usb_available, is_usb, request as usb_request
    except ImportError as error:
        add("运行依赖", "error", str(error))
        return checks
    add("运行依赖", "ok", "找到核心依赖，配置组件可加载")
    settings = settings_for(config)
    if settings.status() != QSettings.Status.NoError:
        add("配置文件", "error", f"无法读取 {settings.fileName()}")
        return checks
    add("配置文件", "ok", settings.fileName())
    try:
        with hardware_lock():
            pass
    except (EquipmentError, OSError) as error:
        add("设备操作", "warning", str(error))
    else:
        add("设备操作", "ok", "当前无 AstroWeave 操作占用")
    usb_names = []
    if usb_available():
        try:
            usb_names = usb_request("scan", Event())["names"]
            message = "、".join(usb_names) or "未发现尼康 USB 相机。插入相机并打开电源后可运行 scan"
            selected = settings.value("connection/camera", "", type=str)
            missing_usb = is_usb(selected) and selected not in usb_names
            if missing_usb:
                message += f"。未发现已选机身 {selected}"
            add("Windows USB", "warning" if missing_usb else "ok", message)
        except (EquipmentError, OSError) as error:
            add("Windows USB", "warning", str(error))
    try:
        host, port = server_address(settings)
        if not 1 <= port <= 65535:
            raise ValueError("端口超出 1–65535")
    except (TypeError, ValueError) as error:
        add("INDI 配置", "error", f"{error}。可运行 server 修正")
        return checks
    endpoint = f"{host}:{port}"
    drivers = enabled_drivers(settings) if host in LOCAL_HOSTS else []
    if host in LOCAL_HOSTS:
        unavailable = [d.title for d in DRIVERS if not d.tool and not program(d.executable)
                       and settings.value(f"drivers/{d.key}", False, type=bool)]
        if unavailable:
            add("本机驱动", "warning", "已启用但未安装 " + "、".join(unavailable))
    try:
        with IndiClient(host, port, Event(), connect_timeout=.6) as client:
            devices = client.discover_equipment(.65)
    except ConnectionRefusedError:
        if host in LOCAL_HOSTS and usb_names:
            add("INDI", "ok", "未启动本机 INDI，直连 USB 相机无需此服务")
        elif host in LOCAL_HOSTS and os.name == "nt":
            add("INDI", "warning", f"{endpoint} 连接被拒绝。{WINDOWS_INDI_HINT}，或运行 astrow server 设置")
        elif host in LOCAL_HOSTS and drivers and program("indiserver"):
            add("INDI", "warning", f"{endpoint} 本机服务尚未启动，输入 scan 可按需启动")
        elif host in LOCAL_HOSTS:
            add("INDI", "warning", f"{endpoint} 本机服务尚未启动，请先在桌面设置中安装并启用驱动")
        else:
            add("INDI", "error", f"{endpoint} 拒绝连接，请检查远端服务或用 server 修改地址")
    except ParseError:
        add("INDI", "error", f"{endpoint} 返回的内容不符合 INDI 协议，请检查端口是否被其他服务占用")
    except (EquipmentError, OSError, ValueError, OverflowError) as error:
        add("INDI", "error", f"{endpoint} · {error}")
    else:
        if devices:
            add("INDI", "ok", f"{endpoint} 已响应，发现 {len(devices)} 个设备")
            for role in ("camera", "mount", "focus", "frame", "filter", "flat"):
                name = settings.value(f"connection/{role}", "", type=str)
                if name and not is_usb(name):
                    device = devices.get(name)
                    status = "已连接" if device and device.connected else "已发现，等待连接" if device else "未发现"
                    add(role, "ok" if device and device.connected else "warning", f"{name} · {status}")
        else:
            add("INDI", "warning", f"{endpoint} 端口可达，暂未收到 INDI 设备属性")
    if settings.value("connection/guide_enabled", False, type=bool):
        try:
            guide = launch_options(settings)
            address = guide["host"], guide["port"]
            state = request(*address, "get_app_state", {}, Event(), .6)
        except (OSError, EquipmentError, TypeError, ValueError, OverflowError) as error:
            add("PHD2", "warning", f"无法确认服务状态 · {error}")
        else:
            add("PHD2", "ok", f"{address[0]}:{address[1]} · {state}")
    if which("solve-field") is None:
        add("图像解算", "warning", "未找到 Astrometry.net，需解算的操作不可用")
    return checks


def check_usb_camera(cancel=None, *, locked=False):
    """Read-only test for support reports. Do not load the user's profile or expose identifiers."""
    from contextlib import nullcontext
    from .indi import Cancelled, EquipmentError
    from .session import hardware_lock
    from .usb_camera import CameraLink, available, missing_camera, request as usb_request

    checks = []

    def add(name, state, detail):
        checks.append({"name": name, "state": state, "detail": detail})

    if not available():
        add("Windows USB", "error", "此检查适用于 Windows 直连相机。Linux 请使用 scan 检查 INDI 相机驱动")
        return checks
    cancel = cancel or Event()
    try:
        with nullcontext() if locked else hardware_lock():
            scan = usb_request("scan", cancel)
            names = scan["names"]
            if not names:
                add("Windows USB", "error", missing_camera(scan.get("products")))
                return checks
            add("便携设备服务", "ok", f"识别到 {len(names)} 台尼康 USB 设备")
            if len(names) > 1:
                add("相机通信", "warning", "发现多台机身，请在设备页按完整名称选择。单机检查时只连接一台相机")
                return checks
            link = CameraLink(None, names, cancel)
            link.connect_device(names[0], camera=True)
            times = link.times[names[0]]
            add("相机通信", "ok", f"读到 {len(times)} 个快门档位，{min(times):.8g}–{max(times):.8g} s，未触发快门")
    except Cancelled:
        raise
    except EquipmentError as error:
        add("相机通信" if checks else "Windows USB", "error", str(error))
    except OSError as error:
        add("Windows USB", "error", f"无法启动 USB 组件，请完整解压软件。系统错误 {error.errno}")
    return checks


def print_checks(checks, title="AstroWeave 启动自检"):
    labels = {"ok": "通过", "warning": "提示", "error": "异常"}
    print(title)
    for check in checks:
        print(f"  [{labels[check['state']]}] {check['name']} · {check['detail']}")
    pending = sum(check["state"] != "ok" for check in checks)
    print(f"自检完成 · {pending} 项需留意" if pending else "自检完成 · 检查项通过", flush=True)
