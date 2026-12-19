"""Terminal interface for the desktop application's settings and observing engine."""

import argparse
from contextlib import ExitStack, contextmanager
import json
from math import isfinite
import os
from pathlib import Path
import re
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
    "wait": ("wait", "等待指定秒数", "seconds", float),
}

QUICK_HELP = """AstroWeave 终端操作

  astrow                          进入交互终端
  astrow -desk                    打开桌面端
  astrow commands                 列出全部命令

  进入终端时先自检，输入 doctor 可重查。
{indi_help}
  1. astrow scan                  找到设备
  2. astrow connect camera "设备名"  连接相机
  3. astrow capture --exposure 2 --output ./frames

  astrow goto M42                 转向目标
  astrow sequence template        查看计划文件示例
  astrow sequence check 计划.docx  检查计划步骤
  astrow sequence run 计划.docx --dry-run
  astrow sequence run 计划.docx --log run.jsonl
  astrow capture -h               查看单条命令的参数

  在 astrow> 中输入 help 查看本页，按 Tab 补全命令、选项和路径。
  在 astrow> 中可输入 scan，也可以粘贴完整的 astrow scan。
  输入 exit、quit 或 退出结束会话。
  任务进行中按 Ctrl+C 请求停止，清理结束后可继续输入命令。
"""

PLAN_TEMPLATE = """# AstroWeave 拍摄计划
# 一行一个步骤。以 # 开头的是注释。
# 拍摄的两个数字依次为曝光秒数和帧数。
转向 M42
拍摄 60 10
等待 5
拍摄 120 5
"""


class UsageError(ValueError):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)

    def _parse_optional(self, value):
        if re.fullmatch(r"-\d+(?::\d+){1,2}(?:\.\d+)?", value):
            return None
        return super()._parse_optional(value)


class RootParser(Parser):
    def format_help(self):
        if os.name == "nt":
            indi_help = "  先运行 astrow server 主机地址 7624，连接运行 INDI 的设备主机。"
        else:
            indi_help = ("  交互模式下 scan 可按需启动本机驱动。\n"
                         "  单条命令可复用已有服务，手动启动用 astrow indi，模拟设备用 astrow indi --simulator。")
        return QUICK_HELP.format(indi_help=indi_help)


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
    root = RootParser(prog="astrow", description="AstroWeave 命令索引", add_help=False)
    root.add_argument("-h", "--help", action="help", help="查看简明流程")
    root.add_argument("-desk", action="store_true", help="打开同一套软件的桌面界面")
    root.add_argument("--version", action="version", version=f"AstroWeave {VERSION}")
    root.add_argument("--config", metavar="INI", help="使用指定配置文件，默认与桌面共用设置")
    actions = root.add_subparsers(dest="action", metavar="命令", parser_class=Parser)
    actions.add_parser("commands", help="显示全部终端命令")
    doctor = actions.add_parser("doctor", help="检查运行依赖、设备操作占用和服务连接")
    doctor.add_argument("--json", action="store_true", help="输出可供脚本读取的 JSON")
    actions.add_parser("exit", aliases=["quit", "退出"], help="退出当前交互终端")
    status = actions.add_parser("status", help="显示已配置设备和服务器地址")
    status.add_argument("--live", action="store_true", help="读出设备的实际连接状态")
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
        cmd.add_argument("role", choices=(*ROLES, "all"))
        if name == "connect":
            cmd.add_argument("device", nargs="?", help="INDI 设备名，省略则使用已保存设备或唯一候选")
    props = actions.add_parser("properties", help="读取所选设备的 INDI 驱动参数")
    props.add_argument("role", choices=ROLES)
    props.add_argument("property", nargs="?", help="只显示一个 INDI 属性")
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
    capture.add_argument("--guided", action="store_true", help="等待 PHD2 稳定反馈后才开启下一帧")
    capture.add_argument("--adaptive", action="store_true", help="按导星反馈调整参数，需同时指定 --guided")
    sequence = actions.add_parser("sequence", help="显示、导入或执行桌面共用的拍摄计划")
    modes = sequence.add_subparsers(dest="mode", required=True)
    show = modes.add_parser("show", help="输出当前计划或指定文件的标准 JSON")
    show.add_argument("file", nargs="?", type=Path)
    modes.add_parser("template", help="输出可复制到 TXT 或 Word 的计划示例")
    check = modes.add_parser("check", help="检查并预览 TXT、DOCX 或 JSON 计划")
    check.add_argument("file", type=Path)
    check.add_argument("--live", action="store_true", help="附加只读设备检查")
    check.add_argument("--json", action="store_true", help="输出可供脚本读取的 JSON")
    output_args(check)
    load = modes.add_parser("load", help="导入 TXT、DOCX 或 JSON 为当前计划")
    load.add_argument("file", type=Path)
    run = modes.add_parser("run", help="执行已保存的计划，或读取 TXT、DOCX、JSON 后执行")
    run.add_argument("file", nargs="?", type=Path)
    output_args(run)
    run.add_argument("--dry-run", action="store_true", help="检查执行配置并展开计划")
    run.add_argument("--live", action="store_true", help="与 --dry-run 一起做只读设备检查")
    run.add_argument("--json", action="store_true", help="与 --dry-run 一起输出 JSON")
    run.add_argument("--log", type=Path, metavar="JSONL", help="把执行过程记录到新日志文件")
    report = modes.add_parser("report", help="从观测日志读取任务结果")
    report.add_argument("file", type=Path)
    report.add_argument("--json", action="store_true", help="输出可供脚本读取的 JSON")
    plan = actions.add_parser("plan", help="按多个目标和可见窗口生成拍摄计划")
    capture_args(plan)
    plan.set_defaults(count=10)
    plan.add_argument("targets", nargs="+", help="目标名列表，含空格的名称需要加引号")
    plan.add_argument("--min-alt", type=float, default=30, help="最低高度角")
    plan.add_argument("--guide", action="store_true")
    plan.add_argument("--adaptive", action="store_true", help="允许按导星反馈试调参数")
    plan.add_argument("--park", action="store_true", help="计划结束后停泊")
    plan.add_argument("--refocus-minutes", type=int, help="累计曝光多少分钟后对焦，默认 60，0 关闭")
    plan.add_argument("--save", action="store_true", help="保存到桌面共用计划")
    for name, (_, help_text, *fields) in CONTROL.items():
        cmd = actions.add_parser(name, help=help_text)
        if fields:
            field, typ = fields
            cmd.add_argument(field, type=typ)
    guide_status = actions.add_parser("guide-status", help="读取 PHD2 导星状态")
    guide_status.add_argument("--start", action="store_true", help="按设置启动本机 PHD2")
    guide_connect = actions.add_parser("guide-connect", help="连接 PHD2 的相机和赤道仪")
    guide_connect.add_argument("--profile", help="使用指定的 PHD2 配置")
    actions.add_parser("guide-disconnect", help="断开 PHD2 的设备")
    guide_server = actions.add_parser("guide-server", help="设置 PHD2 服务器地址")
    guide_server.add_argument("host")
    guide_server.add_argument("port", type=int, nargs="?", default=4400)
    jog = actions.add_parser("jog", help="向指定方向点动赤道仪")
    jog.add_argument("direction", type=str.lower, choices=("north", "south", "east", "west"))
    sync = actions.add_parser("sync", help="将已解算 FITS 的中心坐标同步到赤道仪")
    sync.add_argument("file", type=Path)
    focus = actions.add_parser("autofocus", help="按星点 FWHM 自动对焦")
    focus.add_argument("--step", type=int, help="覆盖电调焦设置中的初始步长")
    focus.add_argument("--exposure", type=float, help="覆盖电调焦设置中的对焦曝光秒数")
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
    from .sequence import CAMERA_CONTROLS, STEP_FIELDS

    step = {"kind": "expose", "count": args.count}
    for parameter in STEP_FIELDS["expose"]:
        key = parameter.key
        if key in step:
            continue
        value = getattr(args, key, None)
        if key == "binning" and args.bin is not None:
            value = f"{args.bin}×{args.bin}"
        if value is None:
            value = parameter.default
            if key not in CAMERA_CONTROLS:
                value = settings.value(PREFIX + key, value, type=type(value))
        step[key] = value
    if getattr(args, "adaptive", False) and not args.guided:
        raise UsageError("使用 --adaptive 时需同时指定 --guided")
    if getattr(args, "guided", False):
        step.update(guided=True, adaptive=args.adaptive)
    return validated([step])[0]


def validated(steps):
    from .sequence import normalize_steps

    try:
        return normalize_steps(steps)
    except (ValueError, TypeError) as error:
        raise UsageError("拍摄计划的步骤、参数类型或数值范围无效") from error


def goto_step(args, settings, rig):
    from .planning import resolve_targets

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
    return {"kind": "goto", "target": name, "ra": ra, "dec": dec,
            "center": center if args.center is None else args.center}


def control_step(args):
    kind, _, *fields = CONTROL[args.action]
    values = {fields[0]: getattr(args, fields[0])} if fields else {}
    return validated([{"kind": kind, **values}])[0]


def read_sequence(settings, path):
    from .plan_files import read_document

    if path is not None:
        path = Path(path).expanduser()
        suffix = path.suffix.lower()
        if suffix not in (".txt", ".docx", ".json"):
            raise UsageError("请选择 UTF-8 TXT、Word .docx 或 JSON 文件。旧版 .doc 请先另存为 .docx")
        if suffix != ".json":
            return parse_document_plan(read_document(path), settings)
        source = path.read_text(encoding="utf-8-sig")
    else:
        source = settings.value("sequence/steps", "[]", type=str)
    try:
        return validated(json.loads(source))
    except json.JSONDecodeError as error:
        raise UsageError(f"计划 JSON 无法读取 · 第 {error.lineno} 行 · {error.msg}") from error


def parse_document_plan(document, settings):
    from .observing import rig_settings
    from .plan_files import MAX_STEPS

    aliases = {"转向": "goto", "等待": "wait", "切换滤镜": "filter", "停泊": "park",
               "解除停泊": "unpark", "开始导星": "guide", "停止导星": "guide-stop"}
    allowed = {"goto", "capture", *CONTROL}
    commands, rig = parser(), rig_settings(settings)
    steps, target = [], ""
    for index, line in enumerate(document.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith(("#", "＃")) or line in ("拍摄计划", "AstroWeave 拍摄计划"):
            continue
        try:
            words = split_command(line.translate(str.maketrans("“”", '""')), comments=True)
            if words[0] == "拍摄":
                if len(words) < 3:
                    raise UsageError("请填写曝光秒数和帧数，例如 拍摄 60 10")
                words = ["capture", "--exposure", words[1], "--count", words[2], *words[3:]]
            else:
                words[0] = aliases.get(words[0], words[0])
            if words[0] not in allowed or any(arg in ("-h", "--help", "--version") for arg in words):
                raise UsageError(f"计划不支持此命令 · {words[0]}")
            args = commands.parse_args(words)
            if args.action == "goto":
                step = validated([goto_step(args, settings, rig)])[0]
                target = step["target"]
            elif args.action == "capture":
                if args.output or args.no_save or args.format:
                    raise UsageError("保存目录和格式请在执行整份计划时指定")
                if args.target is None and target:
                    args.target = target
                step = capture_step(args, settings)
            else:
                step = control_step(args)
            steps.append(step)
            if len(steps) > MAX_STEPS:
                raise UsageError(f"单份文档最多 {MAX_STEPS} 个步骤")
        except ValueError as error:
            raise UsageError(f"计划第 {index} 行或表格行 · {error}") from error
    if not steps:
        raise UsageError("文件中没有拍摄计划步骤")
    return steps


def emit_frame(frame, path):
    if path:
        print(f"文件 {path}", flush=True)
    print(f"图像 {frame.statistics[0]} · BITPIX {frame.bitpix} · 中值 {frame.statistics[3]}", flush=True)
    if frame.notice:
        print(frame.notice, flush=True)


def effective_output(settings, args, preview_frame=False):
    from .options import output_settings

    files = output_settings(settings)
    if args.output:
        files["directory"] = str(Path(args.output).expanduser().resolve())
    if args.format:
        files["format"] = args.format
    save = not args.no_save and (bool(args.output) or files["save_preview" if preview_frame else "save_images"])
    return files, save


def execute_sequence(args, settings, rig, cancel, progress):
    from .observation_report import preview, run_logged, summarize_log
    from .observing import run_steps
    from .planning import local_time
    from .sequence import describe_step

    if args.mode == "report":
        report = summarize_log(args.file)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            outcome = {"completed": "已完成", "failed": "失败", "cancelled": "已取消",
                       "incomplete": "缺少结束记录"}.get(report["status"], report["status"])
            print(f"{outcome} · {report['frames']} 张曝光 · {report['saved']} 个保存文件")
            if report["last_step"] is not None:
                print(f"最后进入步骤 {report['last_step']}")
            if report["error"]:
                print(report["error"])
        return
    steps = read_sequence(settings, getattr(args, "file", None))
    if args.mode == "show":
        print(json.dumps(steps, ensure_ascii=False, indent=2))
        return
    if args.mode == "load":
        update(settings, {"sequence/steps": json.dumps(steps, ensure_ascii=False)})
        print(f"已导入 {len(steps)} 个步骤")
        return
    files, save = effective_output(settings, args)
    dry = args.mode == "run" and args.dry_run
    if args.mode == "check" or dry:
        if dry and args.log:
            raise UsageError("写入观测日志需要实际执行计划")
        result = preview(steps, rig, files, save, cancel, precheck=dry, live=args.live)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        if result["live"] is not None:
            heading = "实时预检通过"
        elif dry:
            heading = "离线预检通过"
        else:
            heading = "计划有效"
        print(f"{heading} · {result['steps']} 个步骤 · {result['frames']} 张 · "
              f"曝光合计 {result['exposure_seconds']:g} s")
        if result["refocus_count"]:
            print(f"间隔自动对焦 {result['refocus_count']} 次")
        for role, name in result["required_devices"].items():
            print(f"设备 {role} · {name or '待选'}")
        if result["requires_phd2"]:
            print("需要 PHD2")
        if result["requires_solver"]:
            print("需要本地解算器")
        if result["output"]:
            output = result["output"]
            print(f"保存 {output['format']} · {output['directory'] or '待设保存目录'}")
        if dry:
            for action in result["actions"]:
                if action["kind"] == "window":
                    title = f"等待观测窗口 · {action['target']} · {local_time(action['start'])}"
                else:
                    title = describe_step(action)
                print(f"{action['step']:02d}  {title}")
        else:
            for index, step in enumerate(steps, 1):
                print(f"{index:02d}  {describe_step(step)}")
        return
    if args.live or args.json:
        raise UsageError("sequence run 的 --live 和 --json 需与 --dry-run 一起使用")
    if args.log:
        source = str(args.file.expanduser().resolve()) if args.file else None
        result = run_logged(args.log, source, steps, rig, files, save, cancel, progress, emit_frame)
    else:
        result = run_steps(steps, rig, files, save, cancel, progress, emit_frame)
    print(result, flush=True)


@contextmanager
def device_client(rig, settings, cancel, services=None, progress=None):
    from xml.etree.ElementTree import ParseError

    from .components import LOCAL_HOSTS, WINDOWS_INDI_HINT, enabled_drivers
    from .indi import EquipmentError, IndiClient

    host, port = rig["host"], rig["port"]
    with ExitStack() as connection:
        try:
            client = connection.enter_context(IndiClient(host, port, cancel))
        except ConnectionRefusedError as error:
            if host not in LOCAL_HOSTS:
                raise EquipmentError(f"INDI {host}:{port} 拒绝连接，请检查远端服务或运行 astrow server 修改地址") from error
            if os.name == "nt":
                raise EquipmentError(f"INDI {host}:{port} 拒绝连接。{WINDOWS_INDI_HINT}，或运行 astrow server 设置") from error
            if services is None:
                raise EquipmentError(f"本机 INDI {host}:{port} 未启动，可进入 astrow 输入 scan，"
                                     "或在另一终端启动 astrow indi") from error
            drivers = enabled_drivers(settings)
            if not drivers:
                raise EquipmentError("本机 INDI 未启动。请在桌面设置中安装并启用设备驱动，"
                                     "或在另一终端运行 astrow indi --simulator") from error
            from .local_indi import ready_service

            progress(f"正在启动本机 INDI · {host}:{port} · " + "、".join(d.title for d in drivers))
            services.enter_context(ready_service(host, port, [d.executable for d in drivers], cancel))
            client = connection.enter_context(IndiClient(host, port, cancel))
        try:
            yield client
        except ParseError as error:
            raise EquipmentError(f"{host}:{port} 返回的内容不符合 INDI 协议，请核对端口") from error


def devices(args, settings, rig, cancel, progress, services):
    from .indi import Cancelled, EquipmentError

    manager = services if args.action in ("scan", "connect") else None
    with device_client(rig, settings, cancel, manager, progress) as client:
        discovered = client.discover_equipment()
        if args.action == "scan":
            for device in sorted(discovered.values(), key=lambda item: item.name):
                state = "已连接" if device.connected else "未连接"
                print(f"{device.name} · {', '.join(sorted(device.roles)) or '未知类型'} · {state}")
            if not discovered:
                print("未发现 INDI 设备")
            return
        if args.role == "all":
            if getattr(args, "device", None):
                raise UsageError("批量连接使用已保存的设备，请省略设备名")
            names = dict.fromkeys(filter(None, rig["names"].values()))
            if not names:
                raise UsageError("还没有保存设备，请先用 astrow connect 单独选择设备")
            failures = []
            for name in names:
                try:
                    if name not in discovered:
                        raise EquipmentError("服务器未列出此设备")
                    if args.action == "connect":
                        client.connect_device(name)
                        print(f"已连接 {name}")
                    else:
                        client.disconnect_device(name)
                        print(f"已断开 {name}")
                except Cancelled:
                    raise
                except (OSError, EquipmentError) as error:
                    failures.append(f"{name} · {error}")
            if failures:
                raise EquipmentError("\n".join(failures))
            return
        name = getattr(args, "device", None) or rig["names"][args.role]
        if args.action == "connect" and args.role == "camera" and args.device and name not in discovered:
            from .presets import camera_display_name

            model = re.compile(r"(?<!\w)" + re.escape(name.strip()) + r"(?!\w)", re.IGNORECASE)
            matches = [d.name for d in discovered.values() if "camera" in d.roles
                       and (model.search(d.name) or model.search(camera_display_name(d.name)))]
            if len(matches) > 1:
                raise UsageError("相机型号匹配多个设备，请输入完整名称 · " + "、".join(matches))
            if matches:
                name = matches[0]
        if not name and args.action == "connect":
            candidates = [d.name for d in discovered.values() if args.role in d.roles]
            if len(candidates) == 1:
                name = candidates[0]
        device = discovered.get(name)
        if device is None or (device.classified and args.role not in device.roles):
            raise EquipmentError(f"找不到所选 {args.role} 设备，请用 astrow scan 查看设备名")
        if args.action == "properties":
            vectors = {
                prop: {"state": vector.state, "permission": vector.permission, "values": vector.values,
                       "bounds": vector.bounds}
                for (device_name, prop), vector in sorted(client.vectors.items())
                if device_name == name and (args.property is None or prop == args.property)
            }
            if not vectors:
                raise EquipmentError(f"{name} 未公布所选 INDI 属性")
            print(json.dumps(vectors, ensure_ascii=False, indent=2))
            return
        if args.action == "connect":
            client.connect_device(name)
            update(settings, {f"connection/{args.role}": name})
            print(f"已连接 {name}")
        else:
            client.disconnect_device(name)
            print(f"已断开 {name}")


def execute(args, settings, cancel, progress, services=None):
    from .observing import rig_settings, run_steps

    action = args.action
    rig = rig_settings(settings)
    if action == "status":
        print(f"INDI {rig['host']}:{rig['port']} · PHD2 {rig['guide_host']}:{rig['guide_port']}")
        states = None
        if args.live:
            with device_client(rig, settings, cancel) as client:
                states = client.discover_equipment()
        for role, name in rig["names"].items():
            state = ""
            if name and states is not None:
                device = states.get(name)
                state = " · " + (("已连接" if device.connected else "未连接") if device else "未发现")
            print(f"{role:<7} {name or '未选择'}{state}")
        return
    if action in ("server", "guide-server"):
        prefix = "connection/" if action == "server" else "devices/guide/"
        if not args.host.strip():
            raise UsageError("请输入服务器地址")
        update(settings, {prefix + "host": args.host.strip(), prefix + "port": bounded(args.port, 1, 65535, "端口")})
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
    if action in ("scan", "connect", "disconnect", "properties"):
        return devices(args, settings, rig, cancel, progress, services)
    if action == "indi":
        return run_local_indi(args, settings, rig, cancel)
    if action in ("target", "goto", "plan"):
        from .planning import REFOCUS_MINUTES, make_plan, resolve_targets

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
            minutes = args.refocus_minutes
            if minutes is None:
                minutes = settings.value("planner/refocus_minutes", REFOCUS_MINUTES, type=int)
            bounded(minutes, 0, 1440, "累计曝光对焦间隔")
            steps, report = make_plan("\n".join(args.targets), site_settings(settings), altitude,
                                      snapshot, args.count, args.guide, args.adaptive, args.park, rig, int(time()), cancel,
                                      refocus_minutes=minutes)
            print(report)
            if args.save and steps:
                update(settings, {"sequence/steps": json.dumps(steps, ensure_ascii=False),
                                  "planner/refocus_minutes": minutes})
            return
        steps = [goto_step(args, settings, rig)]
    elif action == "capture":
        steps = [capture_step(args, settings)]
    elif action == "sequence":
        return execute_sequence(args, settings, rig, cancel, progress)
    elif action in CONTROL:
        steps = [control_step(args)]
    elif action == "jog":
        if settings.value("connection/guide_enabled", False, type=bool):
            from .phd2 import request

            state = request(rig["guide_host"], rig["guide_port"], "get_app_state", {}, cancel, 3)
            if state in ("Guiding", "Calibrating", "LostLock", "Settling"):
                raise UsageError("请先停止 PHD2 导星，再点动赤道仪")
        steps = [{"kind": "mount_jog", "direction": args.direction.upper()}]
    else:
        return tools_command(args, settings, rig, cancel, progress)

    files, save = effective_output(settings, args, preview_frame=args.count == 1) if action == "capture" else ({}, False)
    print(run_steps(steps, rig, files, save, cancel, progress, emit_frame), flush=True)


def run_local_indi(args, settings, rig, cancel):
    from .components import DRIVERS, SIMULATORS, enabled_drivers
    from .indi import EquipmentError
    from .local_indi import local_service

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
    with local_service(rig["host"], rig["port"], names) as process:
        while process.poll() is None and not cancel.wait(.25):
            pass
        if process.returncode and not cancel.is_set():
            raise EquipmentError(f"INDI 本机服务退出 · 状态 {process.returncode}")


def tools_command(args, settings, rig, cancel, progress):
    if args.action == "guide-status":
        from .phd2 import ensure_server, guide_snapshot, launch_options

        config = launch_options(settings)
        if args.start:
            ensure_server(config, cancel, progress, launch=True)
        print(json.dumps(guide_snapshot(config, cancel), ensure_ascii=False, indent=2))
    elif args.action in ("guide-connect", "guide-disconnect"):
        from .indi import EquipmentError
        from .phd2 import guide_connection, launch_options

        connect = args.action == "guide-connect"
        profile = getattr(args, "profile", None) or settings.value("devices/guide/profile", "", type=str)
        connected, state = guide_connection(launch_options(settings), cancel, progress,
                                            connect=connect, profile_name=profile.strip())
        if connected != connect:
            raise EquipmentError("PHD2 未切换连接状态，请检查设备配置")
        values = {"connection/guide_enabled": connected}
        if connect and args.profile:
            values["devices/guide/profile"] = args.profile.strip()
        update(settings, values)
        print(f"PHD2 设备{'已连接' if connected else '已断开'} · {state}")
    elif args.action == "sync":
        from .observing import sync_mount
        from .plates import read_image

        frame = read_image(args.file, rig["preview_stretch"])
        print(sync_mount(frame, rig["host"], rig["port"], rig["names"]["mount"], cancel, progress))
    elif args.action == "autofocus":
        from .autofocus import autofocus

        step = rig["autofocus_step"] if args.step is None else args.step
        exposure = rig["autofocus_exposure"] if args.exposure is None else args.exposure
        options = {"step": bounded(step, 1, 10000, "初始步长"), "binning": f"{args.bin}×{args.bin}",
                   "exposure": bounded(exposure, .000001, 600, "对焦曝光"), "settle": rig["focus_settle"]}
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


def dispatch(args, commands, services=None):
    if args.action == "doctor":
        from .diagnostics import diagnose, print_checks

        checks = diagnose(args.config)
        ok = all(check["state"] != "error" for check in checks)
        if args.json:
            print(json.dumps({"ok": ok, "checks": checks}, ensure_ascii=False, indent=2))
        else:
            print_checks(checks)
        return 0 if ok else 1
    if args.action == "commands":
        print(argparse.ArgumentParser.format_help(commands), end="")
        return 0
    if args.action in ("exit", "quit", "退出"):
        return 0
    if args.action == "sequence" and args.mode == "template":
        print(PLAN_TEMPLATE, end="")
        return 0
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
    mutation = (action not in {"status", "server", "guide-server", "site", "output", "scan", "properties", "target", "plan",
                               "solve", "polar", "sequence", "indi"}
                or action == "sequence" and args.mode == "run" and not args.dry_run)
    try:
        with cancellation(cancel):
            if mutation:
                with hardware_lock():
                    execute(args, settings, cancel, progress, services)
            else:
                execute(args, settings, cancel, progress, services)
        return 130 if cancel.is_set() else 0
    except (EquipmentError, ValueError, OSError) as error:
        message = str(error) or type(error).__name__
        stopped = cancel.is_set() or isinstance(error, Cancelled)
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "cancelled": stopped, "error": message}, ensure_ascii=False))
        else:
            progress(message)
        return 130 if stopped else 1


def split_command(line, *, comments=False):
    lexer = shlex.shlex(line, posix=True)
    lexer.whitespace_split = True
    if not comments:
        lexer.commenters = ""
    if os.name == "nt":
        lexer.escape = ""  # Keep Windows drive and UNC paths intact.
    return list(lexer)


def shell_words(line, interactive):
    while True:
        try:
            return split_command(line)
        except ValueError as error:
            if str(error) != "No escaped character" or not line.endswith("\\"):
                raise
            line = line[:-1] + input("...> " if interactive else "")


def main(argv):
    commands = parser()
    if argv and argv[0] == "help":
        argv = [*argv[1:], "-h"]
    try:
        args = commands.parse_args(argv)
    except UsageError as error:
        print(f"{error}\n使用 astrow -h 查看帮助", file=sys.stderr)
        return 2
    if args.action or args.desk:
        return dispatch(args, commands)
    interactive = sys.stdin.isatty()
    if interactive:
        from .cli_completion import setup_completion
        from .diagnostics import diagnose, print_checks

        print(f"AstroWeave {VERSION} · 正在自检…", flush=True)
        print_checks(diagnose(args.config))
        setup_completion(commands)
        print(f"AstroWeave {VERSION} · help 查看操作 · Tab 补全 · exit 退出")
    with ExitStack() as services:
        return shell_loop(commands, args, interactive, services)


def shell_loop(commands, args, interactive, services):
    status = 0
    while True:
        try:
            line = input("astrow> " if interactive else "").strip()
            if not line:
                continue
            words = shell_words(line, interactive)
            if not words:
                continue
            if words[0] == "astrow" or (os.name == "nt" and words[0].lower() == "astrow.exe"):
                words = words[1:] or ["-h"]
            if words[0] == "help":
                words = [*words[1:], "-h"]
            defaults = ["--config", args.config] if args.config else []
            parsed = commands.parse_args(defaults + words)
            if parsed.action in ("exit", "quit", "退出") and not parsed.desk:
                return 0 if interactive else status
            if parsed.action or parsed.desk:
                code = dispatch(parsed, commands, services)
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
