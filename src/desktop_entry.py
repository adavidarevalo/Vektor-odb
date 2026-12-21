"""Desktop launcher for Ubuntu/GNOME: `vektor-obd.desktop` + icon in the hicolor theme.

Follows the freedesktop (XDG) specification:
  ~/.local/share/applications/vektor-obd.desktop
  ~/.local/share/icons/hicolor/scalable/apps/vektor-obd.svg
  ~/.local/share/icons/hicolor/<N>x<N>/apps/vektor-obd.png  (48…512; some docks/themes prefer them)

PNGs are rasterized with QtSvg (shipped with PySide6), so inkscape, rsvg-convert or
ImageMagick are not needed. `StartupWMClass`/app_id = "vektor-obd" matches
`QGuiApplication.setDesktopFileName()` so GNOME groups the window with its icon.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .config import DESKTOP_APP_ID, ICON_SVG

PNG_SIZES: tuple[int, ...] = (48, 64, 128, 256, 512)


@dataclass
class DesktopInstall:
    desktop_file: Path
    svg_icon: Path
    png_icons: list[Path] = field(default_factory=list)
    refreshed: list[str] = field(default_factory=list)


def _data_home() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME")
    return Path(xdg).expanduser() if xdg else Path.home() / ".local" / "share"


def launcher_command(extra_args: list[str]) -> str:
    """`vektor ui` with the same interpreter/virtual environment that installs the launcher."""
    exe = Path(sys.argv[0]).resolve() if sys.argv and sys.argv[0] else None
    if exe is not None and exe.name in {"vektor", "vektor-obd"} and exe.exists():
        base = [str(exe)]
    else:
        base = [sys.executable, "-m", "vektor_obd.cli"]
    return " ".join(_exec_quote(a) for a in [*base, "ui", *extra_args])


def _exec_quote(arg: str) -> str:
    """Escaping of the Exec key (Desktop Entry Spec): double quotes if there are reserved characters,
    escaping `"`, `` ` ``, `$` and `\\`; `%` is doubled because it introduces field codes."""
    arg = arg.replace("%", "%%")
    if not any(ch in arg for ch in ' \t\n"\'\\><~|&;$*?#()`'):
        return arg
    escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
    return f'"{escaped}"'


def desktop_entry_text(exec_line: str, icon: str) -> str:
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.5",
        "Name=Vektor OBD",
        "GenericName=Diagnóstico automotriz OBD-II",
        "Comment=Telemetría OBD-II/UDS/CAN con vLinker FS y copiloto de IA",
        f"Exec={exec_line}",
        f"Icon={icon}",
        "Terminal=false",
        "Categories=Utility;",
        "Keywords=OBD;OBD2;ELM327;vLinker;CAN;UDS;diagnóstico;auto;",
        f"StartupWMClass={DESKTOP_APP_ID}",
        "StartupNotify=true",
        "",
    ])


def render_png(svg: Path, size: int, target: Path) -> Path:
    """Rasterize the SVG to a square PNG with QtSvg (no display: uses QImage)."""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    if QGuiApplication.instance() is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        QGuiApplication([])  # QSvgRenderer needs a GUI application
    renderer = QSvgRenderer(str(svg))
    if not renderer.isValid():
        raise ValueError(f"SVG inválido: {svg}")
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    target.parent.mkdir(parents=True, exist_ok=True)
    if not image.save(str(target)):   # format taken from the .png extension
        raise OSError(f"No se pudo escribir {target}")
    return target


def install_desktop_entry(extra_args: list[str] | None = None, png: bool = True,
                          data_home: Path | None = None) -> DesktopInstall:
    if not ICON_SVG.exists():
        raise FileNotFoundError(f"No se encontró el icono {ICON_SVG}")
    home = data_home or _data_home()
    icons = home / "icons" / "hicolor"
    svg_target = icons / "scalable" / "apps" / f"{DESKTOP_APP_ID}.svg"
    svg_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ICON_SVG, svg_target)
    result = DesktopInstall(desktop_file=home / "applications" / f"{DESKTOP_APP_ID}.desktop", svg_icon=svg_target)
    if png:
        for size in PNG_SIZES:
            result.png_icons.append(render_png(ICON_SVG, size, icons / f"{size}x{size}" / "apps" / f"{DESKTOP_APP_ID}.png"))
    result.desktop_file.parent.mkdir(parents=True, exist_ok=True)
    result.desktop_file.write_text(desktop_entry_text(launcher_command(extra_args or []), DESKTOP_APP_ID),
                                   encoding="utf-8")
    result.desktop_file.chmod(0o755)
    # Refresh the launcher database if the tool exists. No icon-theme.cache is created in the user
    # directory: GNOME finds the icon without it, and an own cache would later hide the icons other
    # applications install until it is regenerated.
    for cmd in (["update-desktop-database", str(result.desktop_file.parent)],):
        if shutil.which(cmd[0]):
            done = subprocess.run(cmd, capture_output=True, check=False, timeout=30)
            if done.returncode == 0:
                result.refreshed.append(cmd[0])
    return result


def uninstall_desktop_entry(data_home: Path | None = None) -> list[Path]:
    home = data_home or _data_home()
    icons = home / "icons" / "hicolor"
    candidates = [home / "applications" / f"{DESKTOP_APP_ID}.desktop",
                  icons / "scalable" / "apps" / f"{DESKTOP_APP_ID}.svg",
                  *(icons / f"{s}x{s}" / "apps" / f"{DESKTOP_APP_ID}.png" for s in PNG_SIZES)]
    removed = []
    for path in candidates:
        if path.exists():
            path.unlink()
            removed.append(path)
    return removed
