"""Terminal interface for the desktop application's settings and observing engine."""

import argparse
from contextlib import contextmanager
import json
from math import isfinite
from pathlib import Path
import shlex
import signal
import sys
from threading import Event
from time import time

from . import VERSION

ROLES = ("camera", "mount", "focus", "frame", "filter", "flat")
FRAMES = ("icrs", "j2000", "date", "b1950", "ecliptic", "ecliptic_date", "galactic")
CONTROL = {
    "park": ("park", "停泊赤道仪"),
    "unpark": ("unpark", "解除赤道仪停泊"),
    "filter": ("filter", "切换滤镜槽位", "slot", int),
    "focus": ("focus", "移动电调焦", "position", int),
    "rotate": ("frame", "转动场旋器", "angle", float),
    "cool": ("cool", "相机制冷", "temperature", float),
    "cool-off": ("cooler_off", "关闭相机制冷"),
    "flat-open": ("flat_open", "打开平场板"),
    "flat-close": ("flat_close", "关闭平场板"),
    "light-on": ("light_on", "开启平场灯"),
    "light-off": ("light_off", "关闭平场灯"),
    "guide": ("guide", "开始 PHD2 导星"),
    "guide-stop": ("stop_capture", "停止 PHD2 导星"),
    "guide-loop": ("guide_loop", "PHD2 循环曝光"),
    "dither": ("dither", "执行 PHD2 抖动"),
}


class UsageError(ValueError):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)


def capture_args(command):
    for name, typ, help_text in (
        ("exposure", float, "单帧曝光秒数"), ("gain", int, "增益，-1 使用驱动值"),
        ("offset", int, "偏置，-1 使用驱动值"), ("filter-slot", int, "滤镜槽位，0 保持当前"),
    ):
        command.add_argument("--" + name, type=typ, help=help_text)
    command.add_argument("--bin", type=int, choices=(1, 2, 3, 4), help="像素合并倍率")
    command.add_argument("--count", type=int, default=1, help="曝光帧数")


def output_args(command):
    output = command.add_mutually_exclusive_group()
    output.add_argument("--output", help="保存目录，覆盖桌面设置")
    output.add_argument("--no-save", action="store_true", help="仅采集并输出图像统计")
    command.add_argument("--format", choices=("FITS", "TIFF"), help="保存格式")


def parser():
    root = Parser(prog="astrow", description="AstroWeave 天文设备控制。直接运行进入交互终端。")
    root.add_argument("-desk", action="store_true", help="打开同一套软件的桌面界面")
    root.add_argument("--version", action="version", version=f"AstroWeave {VERSION}")
    root.add_argument("--config", metavar="INI", help="使用指定配置文件，默认与桌面共用设置")
    actions = root.add_subparsers(dest="action", metavar="命令")
    actions.add_parser("status", help="显示已配置设备和服务器地址")
    endpoint = actions.add_parser("server", help="设置 INDI 服务器")
    endpoint.add_argument("host")
    endpoint.add_argument("port", type=int, nargs="?", default=7624)
    actions.add_parser("scan", help="扫描已运行的 INDI 服务器上的设备")
    indi = actions.add_parser("indi", help="在前台运行本机 INDI 服务")
    indi.add_argument("--simulator", action="store_true", help="启动模拟设备")
    indi.add_argument("--driver", action="append", help="驱动目录键，可重复，如 zwo、touptek、onstep")
    site = actions.add_parser("site", help="设置观测地点，东经和北纬为正")
    site.add_argument("latitude", type=float)
    site.add_argument("longitude", type=float)
    site.add_argument("--elevation", type=float, default=0)
    output = actions.add_parser("output", help="保存共用的图像输出设置")
    output.add_argument("directory")
    output.add_argument("--format", choices=("FITS", "TIFF"))
    output.add_argument("--pattern", help="文件名模板")
    for name, help_text in (("connect", "连接并保存所选设备"), ("disconnect", "断开已选设备")):
        cmd = actions.add_parser(name, help=help_text)
        cmd.add_argument("role", choices=ROLES)
        if name == "connect":
            cmd.add_argument("device", nargs="?", help="INDI 设备名，省略则使用已保存设备或唯一候选")
    find = actions.add_parser("target", help="按离线星表名称查找坐标")
    find.add_argument("name", nargs="+")
    goto = actions.add_parser("goto", help="按目标名或坐标转向赤道仪")
    goto.add_argument("target", nargs="?", help="例如 M42 或 'NGC 7000'")
    goto.add_argument("--coords", nargs=2, metavar=("经度", "纬度"))
    goto.add_argument("--system", choices=FRAMES, default="icrs")
    goto.add_argument("--hours", action="store_true", help="以小时输入赤经")
    goto.add_argument("--center", action=argparse.BooleanOptionalAction, default=None, help="转向后拍照解算并居中")
    capture = actions.add_parser("capture", help="拍摄单张或一批图像")
    capture_args(capture)
    output_args(capture)
    capture.add_argument("--target", help="用于命名文件的目标")
    capture.add_argument("--frame", choices=("LIGHT", "DARK", "FLAT", "BIAS"))
    capture.add_argument("--delay", type=float, default=0, help="帧间延时秒数")
    capture.add_argument("--dither-every", type=int, default=0, help="每几张抖动一次")
    sequence = actions.add_parser("sequence", help="显示、导入或执行桌面共用的拍摄计划")
    modes = sequence.add_subparsers(dest="mode", required=True)
    modes.add_parser("show", help="输出当前计划 JSON")
    load = modes.add_parser("load", help="将 JSON 导入为当前计划")
    load.add_argument("file", type=Path)
    run = modes.add_parser("run", help="执行桌面已保存的计划或指定 JSON 文件")
    run.add_argument("file", nargs="?", type=Path)
    output_args(run)
    plan = actions.add_parser("plan", help="按多个目标和可见窗口生成拍摄计划")
    capture_args(plan)
    plan.set_defaults(count=10)
    plan.add_argument("targets", nargs="+", help="目标名列表，含空格的名称需要加引号")
    plan.add_argument("--min-alt", type=float, default=30, help="最低高度角")
    plan.add_argument("--guide", action="store_true")
    plan.add_argument("--adaptive", action="store_true", help="允许按导星反馈试调参数")
    plan.add_argument("--park", action="store_true", help="计划结束后停泊")
    plan.add_argument("--save", action="store_true", help="保存到桌面共用计划")
    for name, (_, help_text, *fields) in CONTROL.items():
        cmd = actions.add_parser(name, help=help_text)
        if fields:
            field, typ = fields
            cmd.add_argument(field, type=typ)
    guide_status = actions.add_parser("guide-status", help="读取 PHD2 导星状态")
    guide_status.add_argument("--start", action="store_true", help="按设置启动本机 PHD2")
    focus = actions.add_parser("autofocus", help="按星点 FWHM 自动对焦")
    focus.add_argument("--step", type=int, default=100)
    focus.add_argument("--exposure", type=float, default=2.0)
    focus.add_argument("--bin", type=int, choices=(1, 2, 3, 4), default=1)
    video = actions.add_parser("video", help="录制定时 SER 视频")
    video.add_argument("--exposure", type=float, required=True, help="单帧曝光秒数")
    video.add_argument("--duration", type=float, required=True, help="录制秒数")
    video.add_argument("--output", required=True, help="INDI 服务器上的绝对保存路径")
    video.add_argument("--gain", type=int, default=-1)
    solve = actions.add_parser("solve", help="读取或解算图像中心坐标")
    solve.add_argument("file", type=Path)
    solve.add_argument("--index", help="覆盖解算索引目录")
    solve.add_argument("--hint", nargs=2, type=float, metavar=("RA", "DEC"), help="大致 ICRS 坐标（度）")
    solve.add_argument("--scale", type=float, help="大致图像比例（角秒/像素）")
    solve.add_argument("--force", action="store_true", help="忽略已有 WCS 并重新解算")
    solve.add_argument("--output", type=Path, help="另存带 WCS 的 FITS")
    polar = actions.add_parser("polar", help="用三张带 WCS 和拍摄时间的 FITS 计算极轴偏差")
    polar.add_argument("files", type=Path, nargs=3, metavar="FITS")
    return root


def settings_for(path):
    from PyQt6.QtCore import QSettings

    settings = (QSettings(str(Path(path).expanduser().resolve()), QSettings.Format.IniFormat)
                if path else QSettings("AstroWeave", "AstroWeave"))
    settings.sync()
    return settings


def update(settings, values):
    from PyQt6.QtCore import QSettings

    for key, value in values.items():
        settings.setValue(key, value)
    settings.sync()
    if settings.status() != QSettings.Status.NoError:
        raise OSError("无法保存 AstroWeave 配置")


def bounded(value, low, high, name):
    if not isfinite(value) or not low <= value <= high:
        raise UsageError(f"{name}须在 {low:g} 至 {high:g} 范围内")
    return value


def capture_step(args, settings):
    from .exposure import PREFIX
    from .sequence import STEP_FIELDS

    step = {"kind": "expose", "count": args.count}
    for parameter in STEP_FIELDS["expose"]:
        key = parameter.key
        if key in step:
            continue
        value = getattr(args, key, None)
        if key == "binning" and args.bin is not None:
            value = f"{args.bin}×{args.bin}"
        if value is None:
            value = settings.value(PREFIX + key, parameter.default, type=type(parameter.default))
        step[key] = value
    return validated([step])[0]


def validated(steps):
    from .sequence import normalize_steps

    try:
        return normalize_steps(steps)
    except (ValueError, TypeError) as error:
        raise UsageError("拍摄计划的步骤、参数类型或数值范围无效") from error


def read_sequence(settings, path):
    source = path.read_text(encoding="utf-8") if path else settings.value("sequence/steps", "[]", type=str)
    try:
        return validated(json.loads(source))
    except json.JSONDecodeError as error:
        raise UsageError(f"计划 JSON 无法读取 · 第 {error.lineno} 行 · {error.msg}") from error


def emit_frame(frame, path):
    if path:
        print(f"文件 {path}", flush=True)
    print(f"图像 {frame.statistics[0]} · BITPIX {frame.bitpix} · 中值 {frame.statistics[3]}", flush=True)
    if frame.notice:
        print(frame.notice, flush=True)


def devices(args, settings, rig, cancel):
    from .indi import EquipmentError, IndiClient

    with IndiClient(rig["host"], rig["port"], cancel) as client:
        discovered = client.discover_equipment()
        if args.action == "scan":
            for device in sorted(discovered.values(), key=lambda item: item.name):
                state = "已连接" if device.connected else "未连接"
                print(f"{device.name} · {', '.join(sorted(device.roles)) or '未知类型'} · {state}")
            if not discovered:
                print("未发现 INDI 设备")
            return
        name = getattr(args, "device", None) or rig["names"][args.role]
        if not name and args.action == "connect":
            candidates = [d.name for d in discovered.values() if args.role in d.roles]
            if len(candidates) == 1:
                name = candidates[0]
        device = discovered.get(name)
        if device is None or (device.classified and args.role not in device.roles):
            raise EquipmentError(f"找不到所选 {args.role} 设备，请用 astrow scan 查看设备名")
        if args.action == "connect":
            client.connect_device(name)
            update(settings, {f"connection/{args.role}": name})
            print(f"已连接 {name}")
        else:
            client.disconnect_device(name)
            print(f"已断开 {name}")


def execute(args, settings, cancel, progress):
    from .observing import rig_settings, run_steps

    action = args.action
    rig = rig_settings(settings)
    if action == "status":
        print(f"INDI {rig['host']}:{rig['port']} · PHD2 {rig['guide_host']}:{rig['guide_port']}")
        for role, name in rig["names"].items():
            print(f"{role:<7} {name or '未选择'}")
        return
    if action == "server":
        update(settings, {"connection/host": args.host, "connection/port": bounded(args.port, 1, 65535, "端口")})
        return
    if action == "site":
        update(settings, {"site/latitude": bounded(args.latitude, -90, 90, "纬度"),
                          "site/longitude": bounded(args.longitude, -180, 180, "经度"),
                          "site/elevation": bounded(args.elevation, -500, 9000, "海拔"),
                          "site/enabled": True})
        return
    if action == "output":
        from datetime import datetime
        from .exposure import PREFIX, filename_preview
        from .options import output_settings
        from .sequence import STEP_FIELDS

        directory = Path(args.directory).expanduser().resolve()
        if directory.exists() and not directory.is_dir():
            raise UsageError("输出路径不是文件夹")
        files = output_settings(settings)
        values = {"directory": str(directory)}
        for key in ("format", "pattern"):
            if getattr(args, key) is not None:
                values[key] = getattr(args, key)
        defaults = {p.key: p.default for p in STEP_FIELDS["expose"]}
        filename_preview({**defaults, **files, **values}, "", datetime.now())
        update(settings, {PREFIX + key: value for key, value in values.items()})
        return
    if action in ("scan", "connect", "disconnect"):
        return devices(args, settings, rig, cancel)
    if action == "indi":
        return run_local_indi(args, settings, rig, cancel)
    if action in ("target", "goto", "plan"):
        from .planning import make_plan, resolve_targets

        if action == "target":
            for name, ra, dec in resolve_targets(" ".join(args.name)):
                print(f"{name} · RA {ra:.6f}° · Dec {dec:+.6f}° · ICRS")
            return
        if action == "plan":
            from .site import site_settings

            if not settings.contains("site/latitude") or not settings.contains("site/longitude"):
                raise UsageError("请先用 astrow site 设置观测地点")
            altitude = bounded(args.min_alt, 5, 85, "最低高度")
            snapshot = capture_step(args, settings)
            steps, report = make_plan("\n".join(args.targets), site_settings(settings), altitude,
                                      snapshot, args.count, args.guide, args.adaptive, args.park, rig, time(), cancel)
            print(report)
            if args.save and steps:
                update(settings, {"sequence/steps": json.dumps(steps, ensure_ascii=False)})
            return
        if bool(args.coords) == bool(args.target):
            raise UsageError("GoTo 需要指定目标名或 --coords 经度 纬度")
        if args.coords:
            from .coordinate_target import EQUATORIAL, to_icrs

            if args.hours and args.system not in EQUATORIAL:
                raise UsageError("只有赤道坐标系的赤经支持小时单位")
            coordinate = to_icrs(args.system, *args.coords, hours=args.hours)
            ra, dec = coordinate.ra.deg, coordinate.dec.deg
            name = f"RA {ra:.6f}° · Dec {dec:+.6f}°"
            center = settings.value("devices/mount/coordinate_center", True, type=bool)
        else:
            targets = resolve_targets(args.target)
            if len(targets) != 1:
                raise UsageError("单次 GoTo 只接受一个目标")
            name, ra, dec = targets[0]
            center = rig["goto_center"]
        steps = [{"kind": "goto", "target": name, "ra": ra, "dec": dec,
                  "center": center if args.center is None else args.center}]
    elif action == "capture":
        steps = [capture_step(args, settings)]
    elif action == "sequence":
        steps = read_sequence(settings, getattr(args, "file", None))
        if args.mode == "show":
            print(json.dumps(steps, ensure_ascii=False, indent=2))
            return
        if args.mode == "load":
            update(settings, {"sequence/steps": json.dumps(steps, ensure_ascii=False)})
            print(f"已导入 {len(steps)} 个步骤")
            return
    elif action in CONTROL:
        kind, _, *fields = CONTROL[action]
        values = {fields[0]: getattr(args, fields[0])} if fields else {}
        steps = validated([{"kind": kind, **values}])
    else:
        return tools_command(args, settings, rig, cancel, progress)

    from .options import output_settings

    files = output_settings(settings)
    save = False
    if action in ("capture", "sequence"):
        if args.output:
            files["directory"] = str(Path(args.output).expanduser().resolve())
        if args.format:
            files["format"] = args.format
        save = not args.no_save and (bool(args.output) or files[
            "save_preview" if action == "capture" and args.count == 1 else "save_images"])
    print(run_steps(steps, rig, files, save, cancel, progress, emit_frame), flush=True)


def run_local_indi(args, settings, rig, cancel):
    from subprocess import Popen, TimeoutExpired
    from tempfile import TemporaryDirectory

    from .components import DRIVERS, SIMULATORS, enabled_drivers, local_indi_command
    from .indi import EquipmentError

    if args.simulator and args.driver:
        raise UsageError("请分别启动模拟设备或所选驱动")
    drivers = {driver.key: driver.executable for driver in DRIVERS if not driver.tool}
    if args.simulator:
        names = SIMULATORS
    elif args.driver:
        unknown = [key for key in args.driver if key not in drivers]
        if unknown:
            raise UsageError("驱动键可选 " + "、".join(drivers))
        names = [drivers[key] for key in dict.fromkeys(args.driver)]
    else:
        names = [driver.executable for driver in enabled_drivers(settings)]
        if not names:
            raise UsageError("请指定 --driver 或 --simulator，或在桌面端保存启用的驱动")
    with TemporaryDirectory(prefix="astroweave-indi-") as directory:
        command = local_indi_command(rig["host"], rig["port"], names, Path(directory))
        with Popen(command, start_new_session=True) as process:
            while process.poll() is None and not cancel.wait(.25):
                pass
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(3)
                except TimeoutExpired:
                    process.kill()
                    process.wait()
            elif process.returncode:
                raise EquipmentError(f"INDI 本机服务退出 · 状态 {process.returncode}")


def tools_command(args, settings, rig, cancel, progress):
    if args.action == "guide-status":
        from .phd2 import ensure_server, guide_snapshot, launch_options

        config = launch_options(settings)
        if args.start:
            ensure_server(config, cancel, progress, launch=True)
        print(json.dumps(guide_snapshot(config, cancel), ensure_ascii=False, indent=2))
    elif args.action == "autofocus":
        from .autofocus import autofocus

        options = {"step": bounded(args.step, 1, 100000, "初始步长"), "binning": f"{args.bin}×{args.bin}",
                   "exposure": bounded(args.exposure, .000001, 3600, "曝光"), "settle": rig["focus_settle"]}
        print(autofocus(rig, options, cancel, progress, lambda *_: None, progress))
    elif args.action == "video":
        from .video import record_ser

        exposure = bounded(args.exposure, .000001, 3600, "曝光")
        duration = bounded(args.duration, 1, 3600, "录制时长")
        print(record_ser(rig, args.output, exposure, duration, cancel, progress, gain=args.gain))
    elif args.action == "solve":
        from .plates import center_and_scale, read_image, solve_image, write_solved_fits

        frame = read_image(args.file, rig["preview_stretch"])
        if args.hint:
            bounded(args.hint[0], 0, 360, "提示赤经")
            bounded(args.hint[1], -90, 90, "提示赤纬")
        if args.scale is not None:
            bounded(args.scale, .000001, 3600, "图像比例")
        solved = solve_image(frame, cancel, progress, args.index or rig["index_dir"],
                             args.hint, force=args.force, scale=args.scale)
        center, sx, sy = center_and_scale(solved)
        print(f"ICRS · RA {center.ra.deg:.6f}° · Dec {center.dec.deg:+.6f}° · {sx:.3f} × {sy:.3f} 角秒/像素")
        if args.output:
            if args.output.resolve() == args.file.resolve():
                raise UsageError("解算结果请选择新的输出文件")
            write_solved_fits(solved, args.output)
    elif args.action == "polar":
        from .alignment import alignment_sample, polar_error
        from .plates import read_image
        from .site import site_settings

        if not settings.contains("site/latitude") or not settings.contains("site/longitude"):
            raise UsageError("请先用 astrow site 设置观测地点")
        frames = [alignment_sample(read_image(path, rig["preview_stretch"])) for path in args.files]
        print(polar_error(frames, site_settings(settings)).description())


@contextmanager
def cancellation(cancel):
    def stop(_signum, _frame):
        if not cancel.is_set():
            print("收到停止请求，正在清理…", file=sys.stderr, flush=True)
            cancel.set()

    handlers = {}
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            handlers[sig] = signal.signal(sig, stop)
        yield
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


def dispatch(args):
    from .indi import Cancelled, EquipmentError
    from .session import hardware_lock

    if args.desk:
        from .__main__ import desktop

        if args.action:
            print("astrow -desk 只接受桌面启动参数", file=sys.stderr)
            return 2
        return desktop(["astrow"], args.config)
    settings = settings_for(args.config)
    cancel = Event()

    def progress(message):
        print(message, file=sys.stderr, flush=True)

    action = args.action
    mutation = (action not in {"status", "server", "site", "output", "scan", "target", "plan",
                               "solve", "polar", "sequence", "indi"}
                or action == "sequence" and args.mode == "run")
    try:
        with cancellation(cancel):
            if mutation:
                with hardware_lock():
                    execute(args, settings, cancel, progress)
            else:
                execute(args, settings, cancel, progress)
        return 130 if cancel.is_set() else 0
    except Cancelled as error:
        progress(str(error))
        return 130
    except (EquipmentError, ValueError, OSError) as error:
        progress(str(error) or type(error).__name__)
        return 130 if cancel.is_set() else 1


def main(argv):
    commands = parser()
    try:
        args = commands.parse_args(argv)
    except UsageError as error:
        print(f"{error}\n使用 astrow -h 查看帮助", file=sys.stderr)
        return 2
    if args.action or args.desk:
        return dispatch(args)
    interactive = sys.stdin.isatty()
    if interactive:
        print(f"AstroWeave {VERSION} · 输入 help 查看命令 · exit 退出")
    status = 0
    while True:
        try:
            line = input("astrow> " if interactive else "").strip()
            if not line:
                continue
            if line in ("exit", "quit"):
                return 0 if interactive else status
            words = shlex.split(line)
            if not words:
                continue
            if words[0] == "help":
                words = [*words[1:], "-h"]
            defaults = ["--config", args.config] if args.config else []
            parsed = commands.parse_args(defaults + words)
            if parsed.action or parsed.desk:
                code = dispatch(parsed)
                status = status or code
        except EOFError:
            if interactive:
                print()
            return 0 if interactive else status
        except KeyboardInterrupt:
            print()
        except UsageError as error:
            print(error, file=sys.stderr)
            status = status or 2
        except ValueError as error:
            print(error, file=sys.stderr)
            status = status or 2
        except SystemExit as error:
            status = status or int(error.code or 0)
