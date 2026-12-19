"""Component selection for the distributable Debian installation bundle."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import os
import pwd
import sys

from PyQt6.QtCore import QProcess, QSettings
from PyQt6.QtWidgets import QApplication, QCheckBox, QPlainTextEdit, QWidget

from .components import DRIVERS
from .ui import ACCENT, MUTED, STYLE, button, column, icon, label, row


def installation_plan(directory, selected, include_phd2):
    manifest = json.loads((directory / "manifest.json").read_text())
    if platform.machine() not in ("x86_64", "amd64"):
        raise ValueError("当前安装包适用于 x86_64 Linux")
    packages = {"astroweave", "astroweave-driver-core"}
    packages.update(driver.package for driver in DRIVERS if driver.key in selected)
    if include_phd2:
        packages.add("phd2")
    paths = []
    for name in sorted(packages):
        if name == "indi-bin":
            paths.append(name)
            continue
        entry = manifest["packages"][name]
        path = directory / entry["file"]
        if path.parent != directory or not path.is_file():
            raise ValueError(f"找不到安装组件 {name}")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != entry["sha256"]:
            raise ValueError(f"组件校验失败 {name}")
        paths.append(str(path))
    return paths


class Installer(QWidget):
    def __init__(self, directory):
        super().__init__()
        self.directory = directory
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.output)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.failed)
        self.setWindowTitle("安装 AstroWeave 与设备驱动")
        self.setMinimumWidth(600)
        self.setStyleSheet(STYLE)
        layout = column(self, (20, 17, 20, 17), 10)
        layout.addWidget(label("选择设备组件", 23))
        description = label("适用于 Ubuntu 24.04 / Zorin OS 18 的 x86_64 系统。设备驱动随包提供，系统依赖由 APT 安装。", 12, MUTED)
        description.setWordWrap(True)
        layout.addWidget(description)
        self.checks = {}
        for driver in DRIVERS:
            check = QCheckBox(driver.title)
            check.setToolTip(driver.description)
            check.setChecked(driver.key in ("touptek", "zwo", "onstep"))
            self.checks[driver.key] = check
            layout.addWidget(check)
        self.phd2 = QCheckBox("PHD2 导星软件")
        self.phd2.setChecked(True)
        layout.addWidget(self.phd2)
        self.status = label("主程序、INDI 服务和基础协议库将一并安装。", 12, ACCENT)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.document().setMaximumBlockCount(600)
        self.log.setMinimumHeight(135)
        layout.addWidget(self.log)
        actions = row(spacing=7)
        self.install_button = button("安装所选组件", kind="primary")
        self.install_button.clicked.connect(self.install)
        actions.addWidget(self.install_button)
        self.open_button = button("打开 AstroWeave")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(lambda: QProcess.startDetached("/usr/bin/astroweave", []))
        actions.addWidget(self.open_button)
        actions.addStretch()
        layout.addLayout(actions)

    def install(self):
        selected = [key for key, check in self.checks.items() if check.isChecked()]
        try:
            paths = installation_plan(self.directory, selected, self.phd2.isChecked())
        except (OSError, ValueError, KeyError) as error:
            self.status.setText(str(error))
            return
        self.selected = selected
        account = pwd.getpwuid(os.getuid()).pw_name
        helper = self.directory / "install-components.sh"
        if not helper.is_file():
            self.status.setText("缺少安装程序")
            return
        self.install_button.setEnabled(False)
        for check in (*self.checks.values(), self.phd2):
            check.setEnabled(False)
        self.log.clear()
        self.status.setText("等待管理员认证，然后安装所选组件…")
        self.process.start("pkexec", [str(helper), account, *paths])

    def output(self):
        self.log.appendPlainText(bytes(self.process.readAllStandardOutput()).decode(errors="replace").rstrip())

    def failed(self, _error):
        self.status.setText(self.process.errorString())
        self.enable_controls()

    def enable_controls(self):
        self.install_button.setEnabled(True)
        for check in (*self.checks.values(), self.phd2):
            check.setEnabled(True)

    def finished(self, code, status):
        self.enable_controls()
        if code != 0 or status != QProcess.ExitStatus.NormalExit:
            self.status.setText("安装未完成，请查看上方信息")
            return
        settings = QSettings("AstroWeave", "AstroWeave")
        for driver in DRIVERS:
            settings.setValue(f"drivers/{driver.key}", driver.key in self.selected)
        settings.sync()
        self.open_button.setEnabled(True)
        self.status.setText("安装完成。USB 相机可重插后识别，串口访问权限在重新登录后生效。")

    def closeEvent(self, event):
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.status.setText("组件安装正在进行，请等待安装结束")
            event.ignore()
        else:
            super().closeEvent(event)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    directory = args.directory.resolve()
    if args.check:
        for path in installation_plan(directory, [driver.key for driver in DRIVERS], True):
            print(Path(path).name)
        return 0
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setWindowIcon(icon("brand"))
    installer = Installer(directory)
    installer.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
