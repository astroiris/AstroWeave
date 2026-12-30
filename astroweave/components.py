"""Local component inventory and on-demand installation from signed APT repositories."""

from dataclasses import dataclass
from hashlib import sha256
import os
import platform
from pathlib import Path
from shlex import quote
from shutil import which

from PyQt6.QtCore import QProcess, QSettings, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QCheckBox, QDialog, QFileDialog, QListWidget, QPlainTextEdit, QWidget

from .ui import ACCENT, MUTED, ComboBox, button, column, label, row
from .indi import EquipmentError

INDI_ROOT = Path("/usr/lib/astroweave/indi")
INDI_SOURCE = "https://indilib.org/download/ubuntu.html"
BACKUP_PACKAGES = {
    "core": ("astroweave-driver-core_2.1.6-1_amd64.deb", "5bdc7656597fcb9fe06bd6b7d85c7f65d69ca40cc8f39089592bcd79c640a4b1"),
    "touptek": ("astroweave-driver-touptek_2.1.6-1_amd64.deb", "795b02f0d969e18e8bd5ba2fca1e0a9bc55e6438e4f000ff6576d9e7f2c22b2d"),
    "zwo": ("astroweave-driver-zwo_2.1.6-1_amd64.deb", "f944c84fd04690381d98f09b2125268f0d024ea5289068830491aa4a08beed58"),
    "phd2": ("phd2_2.6.14+astroweave1_amd64.deb", "f30a79020dcbb64ae95c9e6bf9e96780f1b17ce8dfdda4363ae4257b8918d574"),
}


@dataclass(frozen=True)
class Driver:
    key: str
    title: str
    executable: str
    package: str
    description: str
    tool: bool = False


DRIVERS = (
    Driver("touptek", "图谱天文（ToupTek Astro）相机", "indi_toupcam_ccd", "indi-toupbase", "适用于 Toupcam SDK 支持的天文相机"),
    Driver("zwo", "ZWO ASI 相机", "indi_asi_ccd", "indi-asi", "适用于 ASI SDK 支持的深空、行星和导星相机"),
    Driver("qhy", "QHYCCD 相机", "indi_qhy_ccd", "indi-qhy", "使用 QHYCCD SDK 的相机"),
    Driver("playerone", "Player One 相机", "indi_playerone_ccd", "indi-playerone", "使用 Player One SDK 的相机"),
    Driver("nikon", "尼康 Nikon 单反与微单", "indi_nikon_ccd", "indi-gphoto",
           "按机身型号探测，例如 Z 6II。和通用 gPhoto 共用安装包，启动时二选一"),
    Driver("gphoto", "gPhoto 通用单反与微单", "indi_gphoto_ccd", "indi-gphoto",
           "单相机兼容模式，设备名称固定为 GPhoto CCD。尼康相机优先使用 Nikon 驱动"),
    Driver("sx", "Starlight Xpress 相机", "indi_sx_ccd", "indi-sx", "Starlight Xpress 系列相机"),
    Driver("flipflat", "Flip-Flat 协议平场板", "indi_flipflat", "indi-bin", "支持 Alnitak Flip-Flat 协议的设备"),
    Driver("onstep", "OnStep / OnStepX 赤道仪", "indi_lx200_OnStep", "indi-bin", "LX200 OnStep · 串口与网络连接"),
    Driver("moonlite", "MoonLite 协议电调焦", "indi_moonlite_focus", "indi-bin", "实现 MoonLite 串口协议的硬件与固件"),
    Driver("myfocuser", "myFocuserPro2 电调焦", "indi_myfocuserpro2_focus", "indi-bin", "使用 myFocuserPro2 固件的调焦器"),
    Driver("qhycfw", "QHYCFW2 协议滤镜轮", "indi_qhycfw2_wheel", "indi-bin", "使用 QHYCFW2 串口协议的滤镜轮"),
    Driver("xagyl", "XAGYL 协议滤镜轮", "indi_xagyl_wheel", "indi-bin", "使用 XAGYL 串口协议的滤镜轮"),
    Driver("server", "INDI 本机服务", "indiserver", "indi-bin", "本机服务器、模拟器及基础设备协议", True),
    Driver("phd2", "PHD2 导星", "phd2", "phd2", "独立导星程序，可连接本地或远程设备", True),
)
SIMULATORS = ("indi_simulator_ccd", "indi_simulator_telescope", "indi_simulator_focus",
              "indi_simulator_rotator", "indi_simulator_wheel")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
WINDOWS_INDI_HINT = ("Windows 内置尼康 USB 直连试用功能，可在「设备 → 相机」重新探测。"
                     "其他设备请在「设置 → 连接与启动」填入运行驱动的 INDI 主机地址和端口")
PHD2_DOWNLOAD = "https://openphdguiding.org/downloads/"


def program(name):
    path = INDI_ROOT / "bin" / name
    return str(path) if path.is_file() and os.access(path, os.X_OK) else which(name)


def enabled_drivers(settings):
    if os.name == "nt":
        return []
    return [d for d in DRIVERS if not d.tool and program(d.executable)
            and settings.value(f"drivers/{d.key}", False, type=bool)]


def camera_scan_hint(host, drivers):
    if host not in LOCAL_HOSTS:
        return "请在相机所在的远端 INDI 主机上启动相机驱动，再重新探测"
    if os.name == "nt":
        return WINDOWS_INDI_HINT
    if not any(d.executable.endswith("_ccd") for d in drivers):
        return "请在「设置 → 驱动与组件」安装、勾选对应相机驱动并启动，或检查已有 INDI 主机上的驱动"
    if any(d.key in ("nikon", "gphoto") for d in drivers):
        return ("请先用 USB 数据线直连并打开相机，退出照片导入程序。确认没有拍摄任务后重新启动相机驱动。"
                "通用驱动会显示为 GPhoto CCD")
    return "请检查相机供电、USB 数据线和驱动，确认没有拍摄任务后重新启动相机驱动"


def local_indi_command(host, port, drivers, directory):
    if not 1 <= port <= 65535:
        raise EquipmentError("INDI 端口无效，请先保存服务器设置")
    if os.name == "nt":
        raise EquipmentError(WINDOWS_INDI_HINT)
    if host not in LOCAL_HOSTS:
        raise EquipmentError("本机服务需要 localhost，请先配置 INDI 地址")
    if {"indi_nikon_ccd", "indi_gphoto_ccd"} <= set(drivers):
        raise EquipmentError("尼康与通用 gPhoto 会争用相机，请只启用一个驱动")
    names = ("indiserver", *drivers)
    paths = [program(name) for name in names]
    missing = [name for name, path in zip(names, paths) if not path]
    if missing:
        raise EquipmentError("尚未安装 " + "、".join(missing) + "，请在「设置 → 驱动与组件」下载")
    prefix = quote(str(INDI_ROOT / "lib"))
    for index, path in enumerate(paths):
        if Path(path).parent == INDI_ROOT / "bin":
            wrapper = directory / names[index]
            wrapper.write_text(f'#!/bin/sh\nexport LD_LIBRARY_PATH={prefix}"${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}"'
                               f'\nexec {quote(path)} "$@"\n')
            wrapper.chmod(0o700)
            paths[index] = str(wrapper)
    # One 8192² 16-bit FITS with its header already exceeds indiserver's
    # default 128 MiB backlog. Allow one MAX_BLOB frame with base64 overhead.
    return [paths[0], "-p", str(port), "-u", str(directory / "indi.sock"), "-m", "256", *paths[1:]]


def ubuntu_ppa():
    try:
        info = platform.freedesktop_os_release()
    except (AttributeError, OSError):
        return False
    return bool(info.get("UBUNTU_CODENAME") or info.get("ID") == "ubuntu")


def install_commands(driver, ppa=False):
    packages = [driver.package]
    if not driver.tool and driver.package != "indi-bin" and not program("indiserver"):
        packages.append("indi-bin")
    if ppa:
        repository = "ppa:pch/phd2" if driver.key == "phd2" else "ppa:mutlaqja/ppa"
        prepare = ["/usr/bin/add-apt-repository", "-y", repository]
    else:
        prepare = ["/usr/bin/apt-get", "update"]
    return [prepare, ["/usr/bin/apt-get", "-y", "--no-remove", "--no-install-recommends", "install", *packages]]


def backup_command(key, directory):
    names = ("core", key) if key in ("touptek", "zwo") else (key,)
    paths = []
    for name in names:
        filename, expected = BACKUP_PACKAGES[name]
        path = Path(directory).resolve() / filename
        if not path.is_file() or sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"未找到通过校验的 {filename}")
        paths.append(str(path))
    return ["/usr/bin/apt-get", "-y", "--no-remove", "--no-install-recommends", "install", *paths]


class DriverCatalog(QDialog):
    inventory_changed = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("下载驱动与组件")
        self.resize(560, 540)
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.process_error)
        self.commands = []
        self.installing = None
        self.missing = []
        self.selected = None
        layout = column(self, (15, 12, 15, 12), 8)
        self.list = QListWidget()
        self.list.setAccessibleName("可下载的驱动与组件")
        layout.addWidget(self.list, 1)
        self.detail = label("", 12, MUTED)
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        sources = row(spacing=6)
        sources.addWidget(label("下载渠道"))
        self.source = ComboBox()
        sources.addWidget(self.source, 1)
        self.docs = button("来源说明")
        self.docs.clicked.connect(self.open_source)
        sources.addWidget(self.docs)
        layout.addLayout(sources)
        self.install = button("下载并安装", kind="primary")
        self.install.clicked.connect(self.begin)
        self.source.currentIndexChanged.connect(
            lambda _: self.install.setText("选择备份并安装…" if self.source.currentData() == "backup" else "下载并安装"))
        layout.addWidget(self.install)
        self.status = label("", 12, ACCENT)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(94)
        self.log.document().setMaximumBlockCount(200)
        layout.addWidget(self.log)
        self.list.currentRowChanged.connect(self.select)

    def refresh(self):
        if self.installing:
            return
        previous = self.selected
        source = self.source.currentData()
        self.list.clear()
        self.missing = [d for d in DRIVERS if not program(d.executable)]
        if os.name == "nt":
            self.missing = [d for d in self.missing if d.key == "phd2"]
        self.list.addItems([d.title for d in self.missing])
        index = self.missing.index(previous) if previous in self.missing else (0 if self.missing else -1)
        self.list.setCurrentRow(index)
        if index < 0:
            self.select(-1)
        elif self.selected == previous and self.source.findData(source) >= 0:
            self.source.setCurrentIndex(self.source.findData(source))

    def select(self, index):
        self.selected = self.missing[index] if index >= 0 else None
        self.source.clear()
        driver = self.selected
        if os.name == "nt":
            self.install.hide()
            self.docs.setEnabled(driver is not None)
            if driver:
                self.source.addItem("PHD2 官方 Windows 安装包")
            self.detail.setText(WINDOWS_INDI_HINT + "。安装 PHD2 后，在导星设置中选择程序路径或连接已运行的事件服务器。")
            return
        self.install.setEnabled(driver is not None and which("pkexec") is not None and which("apt-get") is not None)
        self.docs.setEnabled(driver is not None)
        if not driver:
            self.detail.setText("目录中的组件均已安装")
            return
        self.source.addItem("系统已配置的 APT 软件源", False)
        if ubuntu_ppa() and which("add-apt-repository"):
            ppa = "pch/phd2" if driver.key == "phd2" else "mutlaqja/ppa"
            self.source.addItem(f"添加或刷新 Ubuntu PPA · {ppa}", True)
        if driver.key in ("touptek", "zwo", "phd2") and platform.machine() in ("x86_64", "amd64") and ubuntu_ppa():
            self.source.addItem("从已解压的驱动备份安装", "backup")
        details = f"{driver.description}。软件包 {driver.package}。APT 会安装必要依赖。"
        if driver.package == "indi-bin":
            details += "多个基础协议由 indi-bin 一并提供。"
        elif driver.key in ("touptek", "qhy"):
            details += "部分发行版的软件源未提供此包，请核对所选渠道。"
        self.detail.setText(details)

    def open_source(self):
        if self.selected:
            if self.source.currentData() == "backup":
                self.status.setText("选择包含驱动 .deb 的备份目录。将校验所选组件的 SHA-256，再交给 APT 安装。")
                return
            if self.selected.key == "phd2":
                url = PHD2_DOWNLOAD
            elif self.source.currentData():
                url = INDI_SOURCE
            else:
                url = "https://github.com/indilib/indi-3rdparty" if self.selected.package != "indi-bin" else "https://github.com/indilib/indi"
            QDesktopServices.openUrl(QUrl(url))

    def begin(self):
        if not self.selected or self.installing:
            return
        if self.source.currentData() == "backup":
            directory = QFileDialog.getExistingDirectory(self, "选择包含驱动 .deb 的备份目录")
            if not directory:
                return
            try:
                self.commands = [backup_command(self.selected.key, directory)]
            except (OSError, ValueError) as error:
                self.status.setText(str(error))
                return
        else:
            self.commands = install_commands(self.selected, self.source.currentData())
        self.installing = self.selected
        self.list.setDisabled(True)
        self.source.setDisabled(True)
        self.install.setDisabled(True)
        self.log.clear()
        self.next_command()

    def next_command(self):
        command = self.commands.pop(0)
        self.status.setText(f"{self.installing.title} · " + ("正在刷新软件源，等待系统授权…" if self.commands
                            else "正在下载安装，等待系统授权…"))
        self.process.start("/usr/bin/pkexec", command)

    def read_output(self):
        data = bytes(self.process.readAllStandardOutput()).decode(errors="replace").strip()
        if data:
            self.log.appendPlainText(data)

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.done_install("无法启动系统安装工具 · " + self.process.errorString())

    def finished(self, code, status):
        if not self.installing:
            return
        self.read_output()
        if code == 126 and status == QProcess.ExitStatus.NormalExit:
            self.done_install("已取消系统授权，可重新选择安装。")
        elif code or status != QProcess.ExitStatus.NormalExit:
            self.done_install("未完成安装。请查看日志，检查系统授权、网络及所选软件源是否提供此包。")
        elif self.commands:
            self.next_command()
        elif not program(self.installing.executable):
            self.done_install(f"包管理器已结束，但尚未找到 {self.installing.executable}")
        else:
            self.done_install(f"{self.installing.title} 已安装")

    def done_install(self, message):
        self.installing = None
        self.commands = []
        self.status.setText(message)
        self.list.setEnabled(True)
        self.source.setEnabled(True)
        self.refresh()
        self.inventory_changed.emit()

    def reject(self):
        if not self.installing:
            super().reject()


class DriverOptions(QWidget):
    def __init__(self, settings, model):
        super().__init__()
        self.settings, self.model = settings, model
        layout = column(self, (13, 12, 13, 14), 8)
        actions = row(spacing=7)
        actions.addWidget(label("已安装组件", 16))
        actions.addStretch()
        self.browse = button("下载驱动与组件…")
        self.browse.clicked.connect(self.open_catalog)
        actions.addWidget(self.browse)
        layout.addLayout(actions)
        self.empty = label(WINDOWS_INDI_HINT if os.name == "nt"
                           else "本机尚未检测到组件。可打开下载目录选择设备驱动。", 12, MUTED)
        self.empty.setWordWrap(True)
        layout.addWidget(self.empty)
        self.entries = {}
        self.controls = {}
        for d in DRIVERS:
            entry = QWidget()
            lines = column(entry, spacing=2)
            if d.tool:
                lines.addWidget(label(d.title))
            else:
                check = QCheckBox(d.title)
                check.setChecked(settings.value(f"drivers/{d.key}", False, type=bool))
                lines.addWidget(check)
                self.controls[d.key] = check
            lines.addWidget(label(d.description, 11, MUTED))
            layout.addWidget(entry)
            self.entries[d.key] = entry
        self.controls["nikon"].toggled.connect(lambda on: on and self.controls["gphoto"].setChecked(False))
        self.controls["gphoto"].toggled.connect(lambda on: on and self.controls["nikon"].setChecked(False))
        self.start = button("保存并启动所选驱动", kind="primary")
        self.start.setVisible(os.name != "nt")
        self.start.clicked.connect(self.run)
        layout.addWidget(self.start)
        self.status = label("", 12, ACCENT)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.catalog = DriverCatalog(self)
        self.catalog.inventory_changed.connect(self.refresh)
        model.status.connect(self.status.setText)
        model.session.busy_changed.connect(self.refresh)
        layout.addStretch()
        self.refresh()

    def refresh(self):
        installed = {d.key for d in DRIVERS if program(d.executable)}
        for key, entry in self.entries.items():
            entry.setVisible(key in installed)
        self.empty.setVisible(os.name == "nt" or not installed)
        self.start.setEnabled(bool(installed.intersection(self.controls)) and self.model.session.operation is None)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def open_catalog(self):
        self.catalog.refresh()
        self.catalog.exec()

    def run(self):
        if self.model.session.operation is not None:
            return
        for d in DRIVERS:
            if not d.tool and program(d.executable):
                self.settings.setValue(f"drivers/{d.key}", self.controls[d.key].isChecked())
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            self.status.setText("无法保存驱动选择")
            return
        self.model.start_drivers()
