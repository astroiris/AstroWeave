#!/bin/sh
set -eu

project=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
version=$(sed -n 's/^VERSION = "\([^"]*\)"$/\1/p' "$project/astroweave/__init__.py")
test -n "$version"
# Keep APT upgrades ordered after the development version reset.
debian_epoch=1
revision=$(cat "$project/packaging/debian/revision")
case "$revision" in ''|*[!0-9]*) echo "Invalid Debian revision" >&2; exit 1;; esac

stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
package="$stage/package"
application="$package/usr/lib/astroweave/astroweave"
docs="$package/usr/share/doc/astroweave"
icons="$package/usr/share/icons/hicolor/256x256/apps"

install -d "$package/DEBIAN" "$application/assets" "$docs" "$icons" \
    "$package/usr/bin" "$package/usr/share/applications"
install -m 755 "$project/packaging/debian/astroweave" "$package/usr/bin/astroweave"
ln -s astroweave "$package/usr/bin/astrow"
install -m 644 "$project"/astroweave/*.py "$application"
install -m 644 "$project"/astroweave/assets/sky.json.gz "$project"/astroweave/assets/deep_sky.json "$application/assets"
install -m 644 "$project"/astroweave/assets/ngc.json.gz "$application/assets"
install -m 644 "$project/astroweave/assets/astroweave.png" "$icons"
install -m 644 "$project/astroweave/assets/astroweave.png" "$application/assets"
install -m 644 "$project"/astroweave/assets/*.txt "$project/packaging/debian/copyright" "$project/README.md" "$docs"
install -d "$docs/docs/images"
install -m 644 "$project/docs/cameras.md" "$project/docs/观测列表.md" "$project/docs/观测目标示例.txt" \
    "$project/docs/大视场星云候选.txt" "$docs/docs/"
for image in 自动编排预览 大视场星图 可拍推荐 扩展星表; do
    install -m 644 "$project/docs/images/$image.png" "$docs/docs/images/"
done
install -m 644 "$project/packaging/debian/astroweave.desktop" "$package/usr/share/applications"

size=$(du -sk "$package/usr" | cut -f1)
cat > "$package/DEBIAN/control" <<CONTROL
Package: astroweave
Version: $debian_epoch:$version-$revision
Section: science
Priority: optional
Architecture: all
Maintainer: AstroWeave <astroweave@localhost>
Installed-Size: $size
Depends: python3 (>= 3.10), python3-pyqt6 (>= 6.4), python3-astropy, python3-numpy, python3-scipy, python3-tifffile, fonts-noto-cjk, astrometry.net, pkexec
Recommends: fonts-inter, qt6-wayland, astrometry-data-tycho2-08, astrometry-data-tycho2-09, astrometry-data-tycho2-10-19
Suggests: indi-bin, phd2
Description: astronomical equipment control and imaging
 AstroWeave connects to INDI and PHD2 for camera previews, automated
 exposure sequences and mount GoTo from an offline star atlas.
CONTROL

mkdir -p "$project/dist"
dpkg-deb --root-owner-group --build "$package" "$project/dist/astroweave_${version}-${revision}_all.deb"
