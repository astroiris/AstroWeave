#!/bin/sh
set -eu
account=$1
shift
test "$#" -gt 0
/usr/bin/apt-get -y install --no-install-recommends "$@" \
    astrometry-data-tycho2-08 astrometry-data-tycho2-09 astrometry-data-tycho2-10-19
if getent group dialout >/dev/null; then
    /usr/sbin/usermod -a -G dialout "$account"
fi
