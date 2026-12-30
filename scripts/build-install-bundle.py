#!/usr/bin/python3
"""Build the base application installer. Optional drivers come from the in-app catalog."""

import hashlib
import json
from pathlib import Path
import re
import shutil
import tarfile
from tempfile import TemporaryDirectory


def root_owner(entry):
    entry.uid = entry.gid = 0
    entry.uname = entry.gname = "root"
    return entry


project = Path(__file__).resolve().parents[1]
version = re.search(r'^VERSION = "([^"]+)"$', (project / "astroweave/__init__.py").read_text(),
                    re.MULTILINE).group(1)
revision = (project / "packaging/debian/revision").read_text().strip()
if not revision.isdecimal():
    raise SystemExit("Invalid Debian revision")
filename = f"astroweave_{version}-{revision}_all.deb"
package = project / "dist" / filename
if not package.is_file():
    raise SystemExit(f"Run scripts/build-deb.sh first to build {filename}")
with TemporaryDirectory(prefix="astroweave-linux-") as temporary:
    destination = Path(temporary) / f"AstroWeave-{version}-linux-amd64"
    destination.mkdir()
    shutil.copy2(package, destination / filename)
    manifest = {"version": version, "packages": {"astroweave": {
        "file": filename, "sha256": hashlib.sha256(package.read_bytes()).hexdigest()}}}
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (destination / "astroweave/assets").mkdir(parents=True)
    for name in ("__init__.py", "installer.py", "ui.py", "assets/astroweave.png"):
        shutil.copy2(project / "astroweave" / name, destination / "astroweave" / name)
    shutil.copy2(project / "packaging/debian/install-components.sh", destination / "install-components.sh")
    launcher = destination / "安装AstroWeave.sh"
    launcher.write_text('''#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")"
if ! /usr/bin/python3 -I -c 'import PyQt6.QtWidgets' >/dev/null 2>&1; then
    if [ "${1:-}" = "--check" ]; then
        echo "检查安装包需要 python3-pyqt6" >&2
        exit 1
    fi
    pkexec /usr/bin/apt-get -y install --no-install-recommends python3-pyqt6
fi
exec /usr/bin/python3 -B -E -s -m astroweave.installer "$PWD" "$@"
''')
    launcher.chmod(0o755)
    (destination / "README.txt").write_text(
        "解压后运行 安装AstroWeave.sh，安装主程序及系统依赖。\n"
        "为 Ubuntu 24.04 / Zorin OS 18 的 x86_64 系统构建。\n"
        "设备驱动请在设置的驱动目录中按需下载。\n"
        "安装后重新登录以启用 dialout 串口访问，USB 相机可重插后识别。\n")
    archive = package.parent / (destination.name + ".tar.gz")
    with tarfile.open(archive, "w:gz") as bundle:
        bundle.add(destination, arcname=destination.name, filter=root_owner)
    print(archive)
