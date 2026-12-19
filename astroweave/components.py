"""Installed driver components and local equipment-server selection."""

from dataclasses import dataclass
from pathlib import Path
from shutil import which

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QCheckBox, QWidget

from .ui import ACCENT, MUTED, button, column, label, row

INDI_ROOT = Path("/usr/lib/astroweave/indi")


@dataclass(frozen=True)
class Driver:
    key: str
    title: str
    executable: str
    package: str
    description: str


DRIVERS = (
    Driver("touptek", "ToupTek Astro ATR2600C / ToupTek 相机", "indi_toupcam_ccd", "astroweave-driver-touptek",
           "ToupTek SDK · ATR2600C / ATR3CMOS26000KPA"),
    Driver("zwo", "ZWO ASI715MC / ZWO ASI 相机", "indi_asi_ccd", "astroweave-driver-zwo",
           "ASI SDK · 支持 ASI715MC，具体型号由连接后的驱动识别"),
    Driver("flipflat", "Alnitak Flip-Flat 平场板", "indi_flipflat", "indi-bin",
           "使用 INDI Flip-Flat 驱动控制开合"),
    Driver("onstep", "OnStep / OnStepX 赤道仪", "indi_lx200_OnStep", "astroweave-driver-core",
           "LX200 OnStep · 串口与网络连接"),
    Driver("moonlite", "MoonLite 兼容电调焦", "indi_moonlite_focus", "astroweave-driver-core",
           "适用于实现 MoonLite 串口协议的硬件和固件"),
    Driver("myfocuser", "myFocuserPro2 电调焦", "indi_myfocuserpro2_focus", "astroweave-driver-core",
           "适用于 myFocuserPro2 固件"),
    Driver("qhycfw", "QHYCFW2 串口滤镜轮", "indi_qhycfw2_wheel", "astroweave-driver-core",
           "QHYCFW2 串口协议兼容设备"),
    Driver("xagyl", "XAGYL 协议滤镜轮", "indi_xagyl_wheel", "astroweave-driver-core",
           "XAGYL 串口协议兼容设备"),
)
SIMULATORS = ("indi_simulator_ccd", "indi_simulator_telescope", "indi_simulator_focus",
              "indi_simulator_rotator", "indi_simulator_wheel")


def program(name):
    path = INDI_ROOT / "bin" / name
    return str(path) if path.is_file() else which(name)


def enabled_drivers(settings):
    return [driver for driver in DRIVERS if settings.value(f"drivers/{driver.key}", False, type=bool)]


class DriverOptions(QWidget):
    def __init__(self, settings, model):
        super().__init__()
        self.settings, self.model = settings, model
        layout = column(self, (13, 12, 13, 14), 10)
        hint = label("勾选这套设备使用的协议，再启动本机服务。串口、波特率和网络参数可在各设备的「驱动参数」页读取和设置。", 12, MUTED)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.controls = {}
        for driver in DRIVERS:
            check = QCheckBox(driver.title)
            available = bool(program(driver.executable))
            check.setChecked(settings.value(f"drivers/{driver.key}", False, type=bool))
            check.setToolTip(driver.description)
            layout.addWidget(check)
            detail = label(driver.description + (" · 已安装" if available else " · 需使用完整安装包安装"), 11, MUTED)
            detail.setWordWrap(True)
            layout.addWidget(detail)
            self.controls[driver.key] = check
        actions = row(spacing=7)
        self.start = button("保存并启动所选驱动", kind="primary")
        self.start.clicked.connect(self.run)
        actions.addWidget(self.start)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = label("", 12, ACCENT)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        model.status.connect(self.status.setText)
        model.session.busy_changed.connect(lambda busy: self.start.setDisabled(busy))
        layout.addStretch()

    def run(self):
        if self.model.session.operation is not None:
            return
        for key, control in self.controls.items():
            self.settings.setValue(f"drivers/{key}", control.isChecked())
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            self.status.setText("无法保存驱动选择")
            return
        self.model.start_drivers()
