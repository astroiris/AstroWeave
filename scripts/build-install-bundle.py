#!/usr/bin/python3
"""Build the base application installer. Optional drivers come from the in-app catalog."""

import hashlib
import json
from pathlib import Path
import re
import shutil
import tarfile

project = Path(__file__).resolve().parents[1]
version = re.search(r'^VERSION = "([^"]+)"$', (project / "astroweave/__init__.py").read_text(),
                    re.MULTILINE).group(1)
destination = project / "dist" / f"AstroWeave-{version}-ubuntu24.04-amd64"
destination.mkdir(exist_ok=True)
filename = f"astroweave_{version}_all.deb"
package = project / "dist" / filename
shutil.copy2(package, destination / filename)
manifest = {"version": version, "packages": {"astroweave": {
    "file": filename, "sha256": hashlib.sha256(package.read_bytes()).hexdigest()}}}
(destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
shutil.copytree(project / "astroweave", destination / "astroweave",
                ignore=shutil.ignore_patterns("__pycache__"), dirs_exist_ok=True)
shutil.copy2(project / "packaging/debian/install-components.sh", destination / "install-components.sh")
launcher = destination / "安装AstroWeave.sh"
launcher.write_text('''#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")"
if ! /usr/bin/python3 -c 'import PyQt6.QtWidgets' >/dev/null 2>&1; then
    pkexec /usr/bin/apt-get -y install --no-install-recommends python3-pyqt6
fi
exec /usr/bin/python3 -m astroweave.installer "$PWD"
''')
launcher.chmod(0o755)
(destination / "README.txt").write_text(
    "解压后运行 安装AstroWeave.sh，安装主程序及系统依赖。\n"
    "为 Ubuntu 24.04 / Zorin OS 18 的 x86_64 系统构建。\n"
    "设备驱动请在设置的驱动目录中按需下载。\n"
    "安装后重新登录以启用 dialout 串口访问，USB 相机可重插后识别。\n")
archive = Path(str(destination) + ".tar.gz")
with tarfile.open(archive, "w:gz") as bundle:
    bundle.add(destination, arcname=destination.name)
print(archive)
