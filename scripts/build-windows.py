#!/usr/bin/env python3
"""Cross-build the AstroWeave Windows x64 installer and portable ZIP on Linux."""

import argparse
from hashlib import sha256
from pathlib import Path
import re
from shutil import copyfile, copytree, ignore_patterns, move, rmtree, which
from subprocess import run
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlretrieve
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "packaging/windows"
PYTHON_RELEASE = "3.13.17"
PYTHON_HASH = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"


def launchers(work, payload, compiler, resource_compiler, version):
    icon = work / "astroweave.ico"
    with Image.open(ROOT / "astroweave/assets/astroweave.png") as original:
        original.save(icon, sizes=[(size, size) for size in (16, 24, 32, 48, 64, 128, 256)])
    numbers = version.replace(".", ",") + ",0"
    (work / "app.rc").write_text(f'''1 ICON "astroweave.ico"
1 VERSIONINFO
FILEVERSION {numbers}
PRODUCTVERSION {numbers}
FILEOS 0x40004
FILETYPE 1
BEGIN
    BLOCK "StringFileInfo"
    BEGIN
        BLOCK "040904b0"
        BEGIN
            VALUE "ProductName", "AstroWeave"
            VALUE "FileDescription", "AstroWeave"
            VALUE "FileVersion", "{version}"
            VALUE "ProductVersion", "{version}"
        END
    END
    BLOCK "VarFileInfo"
    BEGIN
        VALUE "Translation", 0x409, 1200
    END
END
''', encoding="ascii")
    run([resource_compiler, "--preprocessor", compiler, "--preprocessor-arg=-E", "--preprocessor-arg=-xc",
         "-i", "app.rc", "-o", "app.o"], cwd=work, check=True)
    base = [compiler, "-Os", "-s", "-municode", str(SOURCE / "launcher.c"), "app.o"]
    # The GUI must reopen detached streams in Python's CRT, not MinGW's legacy MSVCRT.
    run([*base, "-mwindows", "-DASTROWEAVE_DESKTOP", "-D_UCRT", "-lucrt",
         "-o", payload / "AstroWeave.exe"], cwd=work, check=True)
    run([*base, "-mconsole", "-o", payload / "astrow.exe"], cwd=work, check=True)
    return icon


def runtime(payload, downloads):
    runtime_dir = payload / "runtime"
    filename = f"python-{PYTHON_RELEASE}-embed-amd64.zip"
    archive = downloads / filename
    if not archive.is_file():
        temporary = archive.with_suffix(".part")
        urlretrieve(f"https://www.python.org/ftp/python/{PYTHON_RELEASE}/{filename}", temporary)
        temporary.replace(archive)
    if sha256(archive.read_bytes()).hexdigest() != PYTHON_HASH:
        raise SystemExit(f"SHA-256 mismatch for {archive}")
    with ZipFile(archive) as distribution:
        distribution.extractall(runtime_dir)
    (runtime_dir / "python313._pth").write_text("python313.zip\n.\nLib/site-packages\n../app\n", encoding="ascii")
    packages = runtime_dir / "Lib/site-packages"
    wheels = downloads / "wheels"
    wheels.mkdir(exist_ok=True)
    run([sys.executable, "-m", "pip", "install", "--no-compile", "--no-deps", "--require-hashes",
         "--only-binary=:all:", "--platform", "win_amd64", "--implementation", "cp",
         "--python-version", "3.13", "--abi", "cp313", "--find-links", wheels, "--target", packages,
         "--requirement", SOURCE / "requirements.txt"], check=True)
    # pip creates host-specific console scripts under target/bin. The application imports the wheels directly.
    if (packages / "bin").is_dir():
        rmtree(packages / "bin")
    # The USB worker decodes NEF before loading Qt. LibRaw needs the C++
    # runtime even on PCs without the system redistributable. Use the copy
    # from the pinned Qt wheel beside raw_r.dll for both build formats.
    copyfile(packages / "PyQt6/Qt6/bin/msvcp140.dll", packages / "rawpy/msvcp140.dll")


def documentation(payload):
    (payload / "docs/images").mkdir(parents=True)
    for name in ("观测列表.md", "观测目标示例.txt", "大视场星云候选.txt"):
        copyfile(ROOT / "docs" / name, payload / "docs" / name)
    for name in ("自动编排预览", "大视场星图", "可拍推荐", "扩展星表"):
        copyfile(ROOT / f"docs/images/{name}.png", payload / f"docs/images/{name}.png")
    for src, dst, encoding in (("usb-guide.txt", "USB 连接说明.txt", "utf-8-sig"),
                               ("check-usb.cmd", "USB 检查.cmd", "ascii")):
        (payload / dst).write_text((SOURCE / src).read_text(encoding="utf-8"),
                                   encoding=encoding, newline="\r\n")


def portable_zip(payload, archive):
    with ZipFile(archive, "w", ZIP_DEFLATED, compresslevel=6) as bundle:
        bundle.writestr("AstroWeave/AstroWeave.portable", b"")
        for path in sorted(payload.rglob("*")):
            if path.is_file():
                bundle.write(path, Path("AstroWeave") / path.relative_to(payload))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--downloads", type=Path, help="Directory for the embedded Python ZIP and optional wheels/ cache")
    formats = parser.add_mutually_exclusive_group()
    formats.add_argument("--portable", action="store_true", help="Build a ZIP with isolated settings")
    formats.add_argument("--both", action="store_true", help="Build the installer and ZIP from the same files")
    args = parser.parse_args()
    compiler = which("x86_64-w64-mingw32-gcc") or which("x86_64-w64-mingw32-gcc-posix")
    cpp = which("x86_64-w64-mingw32-g++") or which("x86_64-w64-mingw32-g++-posix")
    resource_compiler = which("x86_64-w64-mingw32-windres")
    nsis = which("makensis")
    if not all((compiler, cpp, resource_compiler)):
        parser.error("Install the MinGW-w64 x86-64 C and C++ compilers and binutils")
    if not args.portable and not nsis:
        parser.error("Install NSIS to build the installer")
    version = re.search(r'^VERSION = "(\d+\.\d+\.\d+)"$',
                        (ROOT / "astroweave/__init__.py").read_text(), re.MULTILINE).group(1)
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    prefix = f"AstroWeave-{version}-windows-x64"
    with TemporaryDirectory(prefix="astroweave-windows-") as directory:
        work = Path(directory)
        downloads = args.downloads.resolve() if args.downloads else work / "downloads"
        downloads.mkdir(parents=True, exist_ok=True)
        payload = work / "payload"
        payload.mkdir()
        icon = launchers(work, payload, compiler, resource_compiler, version)
        runtime(payload, downloads)
        copytree(ROOT / "astroweave", payload / "app/astroweave",
                 ignore=ignore_patterns("__pycache__", "*.pyc", "installer.py"))
        run([cpp, "-std=c++17", "-Os", "-Wall", "-Wextra", "-static", "-shared", "-s",
             SOURCE / "wpd.cpp", "-lole32", "-luuid", "-o", payload / "app/astroweave/_wpd.dll"],
            check=True)
        copyfile(ROOT / "packaging/debian/copyright", payload / "app/astroweave/assets/attribution.txt")
        documentation(payload)
        outputs = []
        if not args.portable:
            built = work / f"{prefix}-setup.exe"
            run([nsis, "-WX", "-V3", f"-DVERSION={version}", f"-DOUTPUT={built}",
                 f"-DAPP_ICON={icon}", f"-DPAYLOAD={payload}", SOURCE / "setup.nsi"], check=True)
            outputs.append(built)
        if args.portable or args.both:
            built = work / f"{prefix}-portable.zip"
            portable_zip(payload, built)
            outputs.append(built)
        for built in outputs:
            output = dist / built.name
            move(built, output)
            print(output)


if __name__ == "__main__":
    main()
