#!/bin/sh
# Construit l'OpenOCD de Raspberry Pi dans .cache/openocd-rp : la RP2350 (port de débogage
# ADIv6, deux Cortex-M33, flash par les fonctions de sa ROM) n'est pas connue d'OpenOCD 0.12.0.
# Sondes : CMSIS-DAP v2 (Debug Probe, debugprobe sur un Pico ; libusb), ST-LINK. Rien n'est
# installé dans le système.
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SRC="$ROOT/.cache/openocd-rp-src"
DEST="$ROOT/.cache/openocd-rp"
VERSION=sdk-2.2.0
mkdir -p "$ROOT/.cache"
if [ ! -d "$SRC/.git" ]; then
    git clone --depth 1 --branch "$VERSION" --recurse-submodules --shallow-submodules \
        https://github.com/raspberrypi/openocd "$SRC"
fi
cd "$SRC"
[ -x configure ] || ./bootstrap nosubmodule
[ -f Makefile ] || ./configure --prefix="$DEST" --disable-werror --enable-internal-jimtcl \
    --enable-cmsis-dap-v2 --enable-stlink --disable-doxygen-html --disable-doxygen-pdf
make -j"$(nproc)"
make install
"$DEST/bin/openocd" --version 2>&1 | head -1
echo "openocd : $DEST/bin/openocd (scripts : $DEST/share/openocd/scripts)"
