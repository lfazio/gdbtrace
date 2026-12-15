#!/bin/sh
# Récupère Zephyr (Apache-2.0) dans .cache/zephyr, avec son seul module CMSIS, pour la démo
# examples/zephyr et ses tests (tests/test_zephyr.py, ignorés sans lui) ; inutile pour utiliser
# gdbtrace. Il faut cmake, ninja, dtc (apt device-tree-compiler) et west (pip) ; la démo est
# compilée par arm-none-eabi-gcc (ZEPHYR_TOOLCHAIN_VARIANT=gnuarmemb).
# --stm32 : ajoute le module hal_stm32 (gardé ensuite), pour la démo sur Nucleo-F446RE
# (make -C examples/zephyr zephyr-nucleo-f446re.elf, tests/test_board_rtos.py).
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
DEST="$ROOT/.cache/zephyr"
MODULES='+cmsis,+cmsis_6'
if [ "$1" = "--stm32" ] || [ -d "$DEST/modules/hal/stm32" ]; then
    MODULES="$MODULES,+hal_stm32"
fi
VERSION=v4.5.0
PY=${GDBTRACE_PYTHON:-$ROOT/.venv/bin/python}
command -v dtc > /dev/null || { echo "dtc absent : apt install device-tree-compiler" >&2; exit 1; }
"$PY" -m pip install -q west
if [ ! -f "$DEST/zephyr/VERSION" ]; then
    mkdir -p "$DEST"
    git clone --depth 1 --branch "$VERSION" https://github.com/zephyrproject-rtos/zephyr "$DEST/zephyr"
fi
cd "$DEST"
[ -d .west ] || "$PY" -m west init -l zephyr
"$PY" -m west config manifest.project-filter -- "-.*,$MODULES"
"$PY" -m west update --narrow -o=--depth=1
"$PY" -m pip install -q -r zephyr/scripts/requirements-base.txt
echo "Zephyr $VERSION : $DEST (make -C examples/zephyr)"
