#!/usr/bin/env bash
# Builds the macOS installer: dist/vektor-obd-<version>-macos-<arch>.dmg
#
#   packaging/build_macos.sh
#
# Requirements (on a Mac or in GitHub Actions): Python 3.11+ with the project installed
# (`pip install -e . pyinstaller pillow`). Another Python: PYTHON=/path/to/python.
# The app is not signed by Apple (ad hoc signature): the first time it must be allowed in
# System Settings → Privacy & Security → "Open Anyway".
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PYTHON:-python3}"
VERSION="$("$PY" -c 'import tomllib,sys; print(tomllib.load(open(sys.argv[1],"rb"))["project"]["version"])' "$ROOT/pyproject.toml")"
ARCH="$(uname -m)"
BUILD="$ROOT/build"
APP_NAME="Vektor OBD"
DMG="$ROOT/dist/vektor-obd-${VERSION}-macos-${ARCH}.dmg"

mkdir -p "$BUILD/pkgsrc"
ln -sfn "$ROOT/src" "$BUILD/pkgsrc/vektor_obd"
"$PY" "$ROOT/packaging/make_icons.py" "$BUILD/icons" >/dev/null
export VEKTOR_VERSION="$VERSION" VEKTOR_ICON="$BUILD/icons/vektor-obd-1024.png"

echo "==> PyInstaller (vektor-obd $VERSION, macOS $ARCH)"
"$PY" -m PyInstaller --noconfirm --clean --log-level WARN \
    --distpath "$BUILD/pyinstaller/dist" --workpath "$BUILD/pyinstaller/work" \
    "$ROOT/packaging/vektor-obd.spec"

APP="$BUILD/pyinstaller/dist/$APP_NAME.app"
"$APP/Contents/MacOS/vektor-obd" --version     # smoke test: the packaged CLI answers

echo "==> Disk image"
STAGE="$BUILD/dmg"
rm -rf "$STAGE" && mkdir -p "$STAGE" "$ROOT/dist"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Aplicaciones"
rm -f "$DMG"
hdiutil create -volname "$APP_NAME $VERSION" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
echo "==> Done: $DMG ($(du -h "$DMG" | cut -f1))"
