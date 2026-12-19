#!/usr/bin/python3
"""Package the selected INDI build and vendor SDKs in a private prefix."""

import argparse
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

parser = argparse.ArgumentParser()
parser.add_argument("build_root", type=Path)
args = parser.parse_args()
build_root = args.build_root.resolve()
project = Path(__file__).resolve().parents[1]
output = project / "dist"
output.mkdir(exist_ok=True)
thirdparty = build_root / "indi-3rdparty-2.1.6"
cache = (build_root / "core-build/CMakeCache.txt").read_text()
indi_source = Path(next(line.split("=", 1)[1] for line in cache.splitlines()
                        if line.startswith("CMAKE_HOME_DIRECTORY:")))
VERSION = "2.1.6-1"
CORE_PROGRAMS = (
    "indiserver", "indi_lx200generic", "indi_moonlite_focus", "indi_myfocuserpro2_focus",
    "indi_qhycfw2_wheel", "indi_xagyl_wheel", "indi_simulator_ccd", "indi_simulator_telescope",
    "indi_simulator_focus", "indi_simulator_rotator", "indi_simulator_wheel",
)
COMMON = "libc6 (>= 2.38), libstdc++6, libgcc-s1, libcfitsio10t64, libusb-1.0-0, zlib1g"


def copy_file(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        destination.symlink_to(source.readlink())
    else:
        shutil.copy2(source, destination)


def make_package(kind):
    name = f"astroweave-driver-{kind}"
    with TemporaryDirectory(prefix=name + "-") as temporary:
        root = Path(temporary)
        prefix = root / "usr/lib/astroweave/indi"
        binaries, libraries = prefix / "bin", prefix / "lib"
        binaries.mkdir(parents=True)
        libraries.mkdir()
        docs = root / "usr/share/doc" / name
        docs.mkdir(parents=True)
        dependencies = COMMON
        if kind == "core":
            for program in CORE_PROGRAMS:
                matches = [path for path in (build_root / "core-build").rglob(program) if path.is_file()]
                if len(matches) != 1:
                    raise RuntimeError(f"Cannot locate built {program}")
                copy_file(matches[0], binaries / program)
            (binaries / "indi_lx200_OnStep").symlink_to("indi_lx200generic")
            seen = set()
            for path in (build_root / "core-build").rglob("lib*.so*"):
                if path.name not in seen:
                    copy_file(path, libraries / path.name)
                    seen.add(path.name)
            for filename in ("LICENSE", "COPYING.GPL", "COPYING.LGPL", "COPYING.BSD", "COPYRIGHT"):
                copy_file(indi_source / filename, docs / filename)
            dependencies += ", libev4t64, libgsl27, libgslcblas0, libjpeg-turbo8, libnova-0.16-0t64, libcurl4t64, libfftw3-double3"
        else:
            dependencies += f", astroweave-driver-core (= {VERSION})"
            if kind == "touptek":
                executable, sdk, patterns = "indi_toupcam_ccd", "libtoupcam", ("libtoupcam.so*",)
                build = build_root / "toup-build"
                rules = ("99-toupcam.rules",)
                licenses = ("COPYING.LGPL",)
            else:
                executable, sdk, patterns = "indi_asi_ccd", "libasi", ("libASICamera2.so*",)
                build = build_root / "asi-build"
                rules = ("99-asi.rules",)
                licenses = ("license.txt",)
            copy_file(build / executable, binaries / executable)
            sdk_prefix = build_root / "sdk/usr/lib/astroweave/indi/lib"
            for pattern in patterns:
                for path in sdk_prefix.glob(pattern):
                    copy_file(path, libraries / path.name)
            for rule in rules:
                source = thirdparty / sdk / rule
                copy_file(source, root / "lib/udev/rules.d" / f"99-astroweave-{kind}.rules")
            for filename in licenses:
                copy_file(thirdparty / sdk / filename, docs / filename)
            license_file = thirdparty / ("indi-toupbase" if kind == "touptek" else "indi-asi") / "LICENSE"
            if license_file.is_file():
                copy_file(license_file, docs / "driver-LICENSE")
            copy_file(indi_source / "COPYING.GPL", docs / "COPYING.GPL")
        (docs / "SOURCE.txt").write_text(
            "Built from INDI and INDI third-party v2.1.6.\n"
            "https://github.com/indilib/indi/tree/v2.1.6\n"
            "https://github.com/indilib/indi-3rdparty/tree/v2.1.6\n"
            "Only selected drivers are packaged. Native code has not been modified.\n"
            "Private runtime prefix /usr/lib/astroweave/indi.\n")
        for path in binaries.iterdir():
            if not path.is_symlink():
                subprocess.run(["strip", "--strip-unneeded", path], check=True)
        control = root / "DEBIAN"
        control.mkdir()
        size = int(subprocess.check_output(["du", "-sk", root / "usr"]).split()[0])
        (control / "control").write_text(
            f"Package: {name}\nVersion: {VERSION}\nArchitecture: amd64\nSection: science\nPriority: optional\n"
            f"Maintainer: AstroWeave local build <astroweave@localhost>\nInstalled-Size: {size}\n"
            f"Depends: {dependencies}\nDescription: AstroWeave INDI {kind} drivers\n"
            " Selected INDI drivers and their runtime dependencies in a private prefix.\n")
        if kind != "core":
            (control / "postinst").write_text("#!/bin/sh\nset -e\nif command -v udevadm >/dev/null; then udevadm control --reload-rules || true; fi\n")
            (control / "postinst").chmod(0o755)
        subprocess.run(["dpkg-deb", "--root-owner-group", "--build", root,
                        output / f"{name}_{VERSION}_amd64.deb"], check=True)


for component in ("core", "touptek", "zwo"):
    make_package(component)
