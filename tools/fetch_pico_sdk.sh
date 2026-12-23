#!/bin/sh
# Récupère le Pico SDK (avec TinyUSB) et construit picotool dans .cache, pour la sonde
# debugprobe sur RP2350 et le firmware de test examples/rp2350 ; inutile pour utiliser gdbtrace.
# Rien n'est installé dans le système. Chaîne : arm-none-eabi-gcc, bibliothèque C picolibc
# (Debian n'a plus de newlib pour arm-none-eabi : PICO_CLIB=picolibc), et libstdc++ pour ARM
# (paquet libstdc++-arm-none-eabi : le SDK compile un fichier C++, new_delete.cpp).
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SDK="$ROOT/.cache/pico-sdk"
TOOL_SRC="$ROOT/.cache/picotool-src"
TOOL="$ROOT/.cache/picotool"
VERSION=2.3.1
mkdir -p "$ROOT/.cache"
if [ ! -f "$SDK/pico_sdk_init.cmake" ]; then
    git clone --depth 1 --branch "$VERSION" https://github.com/raspberrypi/pico-sdk "$SDK"
fi
git -C "$SDK" submodule update --init --depth 1 lib/tinyusb
if [ ! -x "$TOOL/bin/picotool" ]; then
    [ -d "$TOOL_SRC/.git" ] || git clone --depth 1 --branch "$VERSION" \
        https://github.com/raspberrypi/picotool "$TOOL_SRC"
    cmake -S "$TOOL_SRC" -B "$TOOL_SRC/build" -G Ninja -DPICO_SDK_PATH="$SDK" \
        -DCMAKE_INSTALL_PREFIX="$TOOL" -DCMAKE_BUILD_TYPE=Release
    cmake --build "$TOOL_SRC/build"
    cmake --install "$TOOL_SRC/build"
fi
"$TOOL/bin/picotool" version
echo "Pico SDK $VERSION : PICO_SDK_PATH=$SDK picotool_DIR=$TOOL/lib/cmake/picotool"
