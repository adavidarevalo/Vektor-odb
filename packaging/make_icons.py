"""Rasteriza el icono SVG a PNG para los instaladores (PyInstaller lo convierte a .ico / .icns con Pillow).

    python packaging/make_icons.py build/icons     → build/icons/vektor-obd-<N>.png  (N = 16…1024)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QGuiApplication
from vektor_obd.desktop_entry import render_png

SIZES = (16, 24, 32, 48, 64, 128, 256, 512, 1024)


def main() -> None:
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "build/icons")
    target.mkdir(parents=True, exist_ok=True)
    svg = Path(__file__).resolve().parent.parent / "assets" / "vektor-obd-icon.svg"
    _app = QGuiApplication([])
    for size in SIZES:
        render_png(svg, size, target / f"vektor-obd-{size}.png")
    print(f"Iconos en {target}")


if __name__ == "__main__":
    main()
