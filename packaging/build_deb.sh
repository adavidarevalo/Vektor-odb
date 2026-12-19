#!/usr/bin/env bash
# Genera el instalador de Linux: dist/vektor-obd_<versión>_amd64.deb
#
#   packaging/build_deb.sh
#
# Requisitos (sólo en la máquina que construye): el .venv del proyecto con PyInstaller y Pillow
# (`.venv/bin/pip install pyinstaller pillow`), dpkg-deb y fakeroot. Otro Python: PYTHON=/ruta/python.
#
# El .deb instala:
#   /opt/vektor-obd/                         el ejecutable con Python, Qt y los datos incluidos
#   /usr/bin/vektor-obd, /usr/bin/vektor     comandos de terminal (sin argumentos abre la ventana)
#   /usr/share/applications/vektor-obd.desktop + iconos en hicolor
#   /usr/share/doc/vektor-obd/               manuales
# Los datos del usuario (base de datos, fotos, perfiles) siguen en ~/.local/share/vektor-obd y
# ~/.config/vektor-obd: desinstalar el paquete no los borra.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PYTHON:-$ROOT/.venv/bin/python}"
APP=vektor-obd
VERSION="$("$PY" -c 'import tomllib,sys; print(tomllib.load(open(sys.argv[1],"rb"))["project"]["version"])' "$ROOT/pyproject.toml")"
ARCH="$(dpkg --print-architecture)"
BUILD="$ROOT/build"
STAGE="$BUILD/deb/${APP}_${VERSION}_${ARCH}"
OUT="$ROOT/dist/${APP}_${VERSION}_${ARCH}.deb"

mkdir -p "$BUILD/pkgsrc"
ln -sfn "$ROOT/src" "$BUILD/pkgsrc/vektor_obd"

"$PY" "$ROOT/packaging/make_icons.py" "$BUILD/icons" >/dev/null
export VEKTOR_VERSION="$VERSION" VEKTOR_ICON="$BUILD/icons/vektor-obd-512.png"

echo "==> PyInstaller ($APP $VERSION, $ARCH)"
"$PY" -m PyInstaller --noconfirm --clean --log-level WARN \
    --distpath "$BUILD/pyinstaller/dist" --workpath "$BUILD/pyinstaller/work" \
    "$ROOT/packaging/vektor-obd.spec"

echo "==> Armando el paquete"
rm -rf "$STAGE"
mkdir -p "$STAGE/DEBIAN" "$STAGE/opt" "$STAGE/usr/bin" "$STAGE/usr/share/applications" \
         "$STAGE/usr/share/icons/hicolor/scalable/apps" "$STAGE/usr/share/doc/$APP"
cp -a "$BUILD/pyinstaller/dist/$APP" "$STAGE/opt/$APP"
ln -s "/opt/$APP/$APP" "$STAGE/usr/bin/$APP"
ln -s "/opt/$APP/$APP" "$STAGE/usr/bin/vektor"

# Lanzador e iconos: el mismo texto y los mismos PNG que `vektor install-desktop`.
"$PY" - "$ROOT" "$STAGE" "$APP" <<'PYEOF'
import os, sys
from pathlib import Path
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtGui import QGuiApplication
from vektor_obd.desktop_entry import PNG_SIZES, desktop_entry_text, render_png

root, stage, app = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
_qt = QGuiApplication([])
svg = root / "assets" / "vektor-obd-icon.svg"
share = stage / "usr" / "share"
(share / "applications" / f"{app}.desktop").write_text(desktop_entry_text(f"/opt/{app}/{app} ui", app),
                                                         encoding="utf-8")
(share / "icons/hicolor/scalable/apps" / f"{app}.svg").write_bytes(svg.read_bytes())
for size in PNG_SIZES:
    target = share / f"icons/hicolor/{size}x{size}/apps/{app}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    render_png(svg, size, target)
PYEOF

cp -a "$ROOT/docs/manual" "$STAGE/usr/share/doc/$APP/manual"
cp "$ROOT/README.md" "$STAGE/usr/share/doc/$APP/README.md"
cat > "$STAGE/usr/share/doc/$APP/copyright" <<EOF
Vektor OBD — licencia MIT.
Incluye Python, Qt/PySide6 (LGPLv3) y otras bibliotecas de código abierto con sus propias licencias.
Datos incluidos: base OBDex (CC0) y boletines técnicos de NHTSA (dominio público, gobierno de EE. UU.).
EOF

INSTALLED_KB="$(du -sk "$STAGE" --exclude=DEBIAN | cut -f1)"
cat > "$STAGE/DEBIAN/control" <<EOF
Package: $APP
Version: $VERSION
Section: utils
Priority: optional
Architecture: $ARCH
Installed-Size: $INSTALLED_KB
Depends: libc6 (>= 2.35), libegl1, libgl1, libfontconfig1, libxkbcommon0, libxkbcommon-x11-0, libxcb-cursor0, libdbus-1-3
Recommends: gnome-keyring
Maintainer: Vektor OBD <noreply@localhost>
Description: Diagnóstico OBD-II/UDS/CAN con copiloto de IA
 Telemetría en vivo, códigos de falla, escaneo de módulos y casos de taller
 para el adaptador vLinker FS USB, con copiloto de diagnóstico (Claude,
 DeepSeek o Kimi). El puerto serie requiere pertenecer al grupo dialout.
EOF

cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q /usr/share/applications || true
    command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true
    USER_NAME="${SUDO_USER:-${PKEXEC_UID:+$(id -nu "$PKEXEC_UID" 2>/dev/null)}}"
    if [ -n "$USER_NAME" ] && ! id -nG "$USER_NAME" 2>/dev/null | grep -qw dialout; then
        echo "Vektor OBD: para usar el vLinker ejecuta 'sudo usermod -aG dialout $USER_NAME' y vuelve a iniciar sesión."
    fi
fi
exit 0
EOF
cat > "$STAGE/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q /usr/share/applications || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true
exit 0
EOF
chmod 0755 "$STAGE/DEBIAN/postinst" "$STAGE/DEBIAN/postrm"

mkdir -p "$ROOT/dist"
fakeroot dpkg-deb --build -Zxz "$STAGE" "$OUT" >/dev/null
echo "==> Listo: $OUT ($(du -h "$OUT" | cut -f1))"
