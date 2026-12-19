#!/usr/bin/env bash
# Genera el instalador de macOS: dist/vektor-obd-<versión>-macos-<arch>.dmg
#
#   packaging/build_macos.sh
#
# Requisitos (en un Mac o en GitHub Actions): Python 3.11+ con el proyecto instalado
# (`pip install -e . pyinstaller pillow`). Otro Python: PYTHON=/ruta/python.
# La app sale sin firma de Apple (firma ad hoc): la primera vez hay que permitirla en
# Configuración del Sistema → Privacidad y seguridad → «Abrir igualmente».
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
"$APP/Contents/MacOS/vektor-obd" --version     # prueba rápida: la CLI empaquetada responde

echo "==> Imagen de disco"
STAGE="$BUILD/dmg"
rm -rf "$STAGE" && mkdir -p "$STAGE" "$ROOT/dist"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Aplicaciones"
rm -f "$DMG"
hdiutil create -volname "$APP_NAME $VERSION" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
echo "==> Listo: $DMG ($(du -h "$DMG" | cut -f1))"
