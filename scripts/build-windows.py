#!/usr/bin/env python3
"""Cross-build AstroWeave's offline Windows x64 installer on Linux."""

import argparse
from hashlib import sha256
from pathlib import Path
import re
from shutil import copyfile, copytree, ignore_patterns, move, rmtree, which
from subprocess import run
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlretrieve
from zipfile import ZipFile

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "packaging/windows"
PYTHON_RELEASE = "3.13.17"
PYTHON_HASH = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"


def launchers(work, payload, compiler, resource_compiler):
    icon = work / "astroweave.ico"
    with Image.open(ROOT / "astroweave/assets/astroweave.png") as original:
        original.save(icon, sizes=[(size, size) for size in (16, 24, 32, 48, 64, 128, 256)])
    (work / "app.rc").write_text('1 ICON "astroweave.ico"\n', encoding="ascii")
    run([resource_compiler, "--preprocessor", compiler, "--preprocessor-arg=-E", "--preprocessor-arg=-xc",
         "-i", "app.rc", "-o", "app.o"], cwd=work, check=True)
    base = [compiler, "-Os", "-s", "-municode", str(SOURCE / "launcher.c"), "app.o"]
    run([*base, "-mwindows", "-DASTROWEAVE_DESKTOP", "-o", payload / "AstroWeave.exe"], cwd=work, check=True)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--downloads", type=Path, help="Directory for the embedded Python ZIP and optional wheels/ cache")
    args = parser.parse_args()
    compiler = which("x86_64-w64-mingw32-gcc") or which("x86_64-w64-mingw32-gcc-posix")
    resource_compiler = which("x86_64-w64-mingw32-windres")
    nsis = which("makensis")
    if not all((compiler, resource_compiler, nsis)):
        parser.error("Install NSIS and the MinGW-w64 x86-64 compiler and binutils")
    version = re.search(r'^VERSION = "(\d+\.\d+\.\d+)"$',
                        (ROOT / "astroweave/__init__.py").read_text(), re.MULTILINE).group(1)
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    output = dist / f"AstroWeave-{version}-windows-x64-setup.exe"
    with TemporaryDirectory(prefix="astroweave-windows-") as directory:
        work = Path(directory)
        downloads = args.downloads.resolve() if args.downloads else work / "downloads"
        downloads.mkdir(parents=True, exist_ok=True)
        payload = work / "payload"
        payload.mkdir()
        icon = launchers(work, payload, compiler, resource_compiler)
        runtime(payload, downloads)
        copytree(ROOT / "astroweave", payload / "app/astroweave",
                 ignore=ignore_patterns("__pycache__", "*.pyc", "installer.py"))
        copyfile(ROOT / "packaging/debian/copyright", payload / "app/astroweave/assets/attribution.txt")
        built = work / output.name
        run([nsis, "-WX", "-V3", f"-DVERSION={version}", f"-DOUTPUT={built}",
             f"-DAPP_ICON={icon}", f"-DPAYLOAD={payload}", SOURCE / "setup.nsi"], check=True)
        move(built, output)
    print(output)


if __name__ == "__main__":
    main()
