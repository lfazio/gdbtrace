#!/bin/sh
# Récupère RIOT (OS pour l'embarqué, LGPL-2.1) dans .cache/riot, pour la démo examples/riot et
# ses tests (tests/test_riot.py, ignorés sans lui) ; inutile pour utiliser gdbtrace.
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
DEST="$ROOT/.cache/riot"
VERSION=2026.10
if [ ! -f "$DEST/Makefile.include" ]; then
    mkdir -p "$ROOT/.cache"
    git clone --depth 1 --branch "$VERSION" https://github.com/RIOT-OS/RIOT "$DEST"
fi
echo "RIOT $VERSION : $DEST (make -C examples/riot)"
