#!/usr/bin/env bash
# Builds ShiftFlow.app and a drag-to-install .dmg (macOS).
#
#   scripts/build-mac.sh             build dist/ShiftFlow.app and dist/ShiftFlow-<version>-mac-<arch>.dmg
#   scripts/build-mac.sh --install   same, then copy the app to /Applications (quit ShiftFlow first)
set -euo pipefail
cd "$(dirname "$0")/.."

PY=.venv/bin/python
[ -x "$PY" ] || { echo "No .venv found. Run: python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2; exit 1; }

$PY -m pip install -q pyinstaller dmgbuild
rm -rf build dist
.venv/bin/pyinstaller --noconfirm ShiftFlow.spec

VERSION=$($PY -c "from shiftflow import __version__; print(__version__)")
DMG="dist/ShiftFlow-$VERSION-mac-$(uname -m).dmg"

# styled installer window: background + icon layout (scripts/dmg_settings.py)
$PY scripts/make_dmg_background.py dist/dmg-background.tiff
.venv/bin/dmgbuild -s scripts/dmg_settings.py \
  -D app=dist/ShiftFlow.app -D background=dist/dmg-background.tiff \
  "Install ShiftFlow" "$DMG"
rm -f dist/dmg-background.tiff

echo "Built: dist/ShiftFlow.app"
echo "Built: $DMG"

if [ "${1:-}" = "--install" ]; then
  if pgrep -x ShiftFlow >/dev/null; then
    echo "ShiftFlow is running. Quit it from the menu bar, then run: ditto dist/ShiftFlow.app /Applications/ShiftFlow.app" >&2
    exit 1
  fi
  ditto dist/ShiftFlow.app /Applications/ShiftFlow.app
  echo "Installed: /Applications/ShiftFlow.app"
fi
