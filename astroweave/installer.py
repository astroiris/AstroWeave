"""Install the base application from its verified Debian package."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import os
import pwd
import sys

from PyQt6.QtCore import QProcess
from PyQt6.QtWidgets import QApplication, QPlainTextEdit, QWidget

from .ui import ACCENT, MUTED, STYLE, button, column, icon, label, row


def installation_plan(directory):
    manifest = json.loads((directory / "manifest.json").read_text())
    if platform.machine() not in ("x86_64", "amd64"):
        raise ValueError("当前安装包适用于 x86_64 Linux")
    entry = manifest["packages"]["astroweave"]
    path = directory / entry["file"]
    if path.parent != directory or not path.is_file():
        raise ValueError("找不到主程序安装包")
    if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
        raise ValueError("主程序安装包校验失败")
    return [str(path)]


class Installer(QWidget):
    def __init__(self, directory):
        super().__init__()
        self.directory = directory
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.output)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.failed)
        self.setWindowTitle("安装 AstroWeave")
        self.setMinimumWidth(600)
        self.setStyleSheet(STYLE)
        layout = column(self, (20, 17, 20, 17), 10)
        layout.addWidget(label("安装 AstroWeave", 23))
        description = label("适用于 Ubuntu 24.04 / Zorin OS 18 x86_64。需要设备驱动时，在软件的「设置 → 驱动与组件」按需下载。", 12, MUTED)
        description.setWordWrap(True)
        layout.addWidget(description)
        self.status = label("将安装主程序、系统依赖和解算索引。", 12, ACCENT)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.document().setMaximumBlockCount(600)
        self.log.setMinimumHeight(135)
        layout.addWidget(self.log)
        actions = row(spacing=7)
        self.install_button = button("安装主程序", kind="primary")
        self.install_button.clicked.connect(self.install)
        actions.addWidget(self.install_button)
        self.open_button = button("打开 AstroWeave")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(lambda: QProcess.startDetached("/usr/bin/astroweave", []))
        actions.addWidget(self.open_button)
        actions.addStretch()
        layout.addLayout(actions)

    def install(self):
        try:
            paths = installation_plan(self.directory)
        except (OSError, ValueError, KeyError) as error:
            self.status.setText(str(error))
            return
        account = pwd.getpwuid(os.getuid()).pw_name
        helper = self.directory / "install-components.sh"
        if not helper.is_file():
            self.status.setText("缺少安装程序")
            return
        self.install_button.setEnabled(False)
        self.log.clear()
        self.status.setText("等待管理员认证，然后安装主程序…")
        self.process.start("pkexec", [str(helper), account, *paths])

    def output(self):
        self.log.appendPlainText(bytes(self.process.readAllStandardOutput()).decode(errors="replace").rstrip())

    def failed(self, _error):
        self.status.setText(self.process.errorString())
        self.enable_controls()

    def enable_controls(self):
        self.install_button.setEnabled(True)

    def finished(self, code, status):
        self.enable_controls()
        if code != 0 or status != QProcess.ExitStatus.NormalExit:
            self.status.setText("安装未完成，请查看上方信息")
            return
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
        for path in installation_plan(directory):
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
