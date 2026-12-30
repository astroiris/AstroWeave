#!/usr/bin/python3
"""Cross-check locally built Linux and Windows distributions against this checkout."""

import argparse
from hashlib import sha256
from pathlib import Path
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "astroweave"


def require(condition, reason):
    if not condition:
        raise SystemExit(reason)


def digest(path):
    h = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def compare_tree(app, docs, windows):
    modules = {p.name for p in SOURCE.glob("*.py")}
    if windows:
        modules.remove("installer.py")
    require({p.name for p in app.glob("*.py")} == modules, f"Module list mismatch in {app}")
    for filename in modules:
        require(digest(SOURCE / filename) == digest(app / filename), f"Source mismatch: {filename}")
    for src in (SOURCE / "assets").iterdir():
        if src.is_file():
            dst = docs.parent / src.name if not windows and src.suffix == ".txt" else app / "assets" / src.name
            require(digest(src) == digest(dst), f"Asset mismatch: {src.name}")
    for name in ("观测列表.md", "观测目标示例.txt", "大视场星云候选.txt", "images/自动编排预览.png",
                 "images/大视场星图.png", "images/可拍推荐.png", "images/扩展星表.png"):
        require(digest(ROOT / "docs" / name) == digest(docs / name), f"Guide mismatch: {name}")
    require(not list(app.rglob("*.data")), "Optional catalogues found in application directory")


def verify_linux(work, deb, bundle, version, revision):
    target = work / "debian"
    for field, expected in (("Package", "astroweave"), ("Version", f"1:{version}-{revision}"),
                            ("Architecture", "all")):
        value = subprocess.check_output(["dpkg-deb", "--field", deb, field], text=True).strip()
        require(value == expected, f"Debian {field} mismatch: {value}")
    subprocess.run(["dpkg-deb", "--extract", deb, target], check=True)
    base = target / "usr"
    app = base / "lib/astroweave/astroweave"
    docs = base / "share/doc/astroweave"
    compare_tree(app, docs / "docs", windows=False)
    require(digest(ROOT / "README.md") == digest(docs / "README.md"), "README mismatch")
    require((base / "bin/astrow").readlink() == Path("astroweave"), "Terminal link missing")
    for path in ("bin/astroweave", "share/applications/astroweave.desktop"):
        require(digest(base / path) == digest(ROOT / "packaging/debian" / Path(path).name), path)
    prefix = bundle.name.removesuffix(".tar.gz")
    with tarfile.open(bundle, "r:gz") as tar:
        def read(name):
            return tar.extractfile(f"{prefix}/{name}").read()

        for name in ("install-components.sh", "安装AstroWeave.sh"):
            require(tar.getmember(f"{prefix}/{name}").mode & 0o111, f"Not executable: {name}")
        manifest = json.loads(read("manifest.json"))
        require(manifest["version"] == version and manifest["packages"]["astroweave"] ==
                {"file": deb.name, "sha256": digest(deb)}, "GUI manifest mismatch")
        require(sha256(read(deb.name)).hexdigest() == digest(deb), "GUI carries a different .deb")
        for name in ("__init__.py", "installer.py", "ui.py", "assets/astroweave.png"):
            require(read("astroweave/" + name) == (SOURCE / name).read_bytes(), f"GUI source mismatch: {name}")
        require(read("install-components.sh") == (ROOT / "packaging/debian/install-components.sh").read_bytes(),
                "Installation helper mismatch")
    print("Linux installation files and source match")


def verify_windows(work, setup, portable):
    target = work / "windows"
    tool = shutil.which("7z") or shutil.which("7zz")
    require(tool, "Install 7zip to extract the NSIS installer")
    subprocess.run([tool, "x", "-y", f"-o{target}", setup], stdout=subprocess.DEVNULL, check=True)
    compare_tree(target / "app/astroweave", target / "docs", windows=True)
    for path in ("AstroWeave.exe", "astrow.exe", "USB 检查.cmd", "USB 连接说明.txt",
                 "app/astroweave/_wpd.dll", "runtime/Lib/site-packages/rawpy/msvcp140.dll"):
        require((target / path).stat().st_size > 0, f"Missing {path}")
    files = {p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()}
    files = {p for p in files if p != "Uninstall.exe" and not p.startswith("$PLUGINSDIR/")}
    marker = "AstroWeave/AstroWeave.portable"
    require("AstroWeave.portable" not in files, "Portable marker in installer")
    with ZipFile(portable) as archive:
        expected = {"AstroWeave/" + name for name in files} | {marker}
        require(set(archive.namelist()) == expected and len(archive.namelist()) == len(expected),
                "Windows package file lists differ")
        require(archive.read(marker) == b"", "Incorrect portable marker")
        for name in sorted(files):
            require(sha256(archive.read("AstroWeave/" + name)).hexdigest() == digest(target / name),
                    f"Installer and ZIP differ: {name}")
    print(f"Windows installer and portable ZIP match across {len(files)} files")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", nargs="?", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    version = re.search(r'^VERSION = "(\d+\.\d+\.\d+)"$', (SOURCE / "__init__.py").read_text(),
                        re.MULTILINE).group(1)
    revision = (ROOT / "packaging/debian/revision").read_text().strip()
    packages = [args.dist / f"astroweave_{version}-{revision}_all.deb",
                args.dist / f"AstroWeave-{version}-linux-amd64.tar.gz",
                args.dist / f"AstroWeave-{version}-windows-x64-setup.exe",
                args.dist / f"AstroWeave-{version}-windows-x64-portable.zip"]
    sums = args.dist / "SHA256SUMS"
    for path in packages:
        require(path.is_file(), f"Missing {path}")
        line = f"{digest(path)}  {path.name}"
        if sums.is_file():
            require(line in sums.read_text().splitlines(), f"Checksum mismatch: {path.name}")
        print(line)
    with tempfile.TemporaryDirectory(prefix="astroweave-verify-") as directory:
        verify_linux(Path(directory), *packages[:2], version, revision)
        verify_windows(Path(directory), *packages[2:])


if __name__ == "__main__":
    main()
