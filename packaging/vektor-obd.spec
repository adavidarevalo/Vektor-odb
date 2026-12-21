# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller (modo carpeta) para Vektor OBD en Linux, Windows y macOS.

Lo usan packaging/build_deb.sh, packaging/build_windows.ps1 y packaging/build_macos.sh.

`config.py` looks for assets/, profiles/ and data/ in the package's parent folder; in the executable that
folder is `_internal/` (or `Contents/Frameworks` on macOS), so they are copied there with the same name.

Variables: VEKTOR_VERSION (version, set by the script), VEKTOR_ICON (1024 px PNG from make_icons.py).
"""

import os
import sys
from pathlib import Path

ROOT = Path(SPECPATH).parent
SRC = ROOT / "src"
VERSION = os.environ.get("VEKTOR_VERSION", "0.0.0")
ICON = os.environ.get("VEKTOR_ICON") or None

# The project is installed in editable mode (vektor_obd → src/) and PyInstaller cannot see that mapping:
# the scripts create build/pkgsrc/vektor_obd (link or copy of src/) and it is added to the search path here.
PKGSRC = ROOT / "build" / "pkgsrc"

datas = [
    (str(SRC / "i18n" / "catalog.json"), "vektor_obd/i18n"),
    (str(SRC / "services" / "obdex_seed.json"), "vektor_obd/services"),
    (str(ROOT / "assets"), "assets"),
    (str(ROOT / "profiles"), "profiles"),
    (str(ROOT / "data"), "data"),                     # public offline data: OBDex (CC0) and NHTSA TSBs
]

# Parts of Qt and packages the app does not use: they make the bundle hundreds of MB larger.
EXCLUDES = [
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick", "PySide6.QtWebChannel",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtQml",
    "PySide6.Qt3DCore", "PySide6.QtMultimedia", "PySide6.QtCharts", "PySide6.QtDataVisualization",
    "PySide6.QtGraphs", "PySide6.QtDesigner", "PySide6.QtLocation", "PySide6.QtPositioning",
    "PySide6.QtBluetooth", "PySide6.QtSql", "PySide6.QtTest",
    "vektor_obd.tests", "mypy", "tkinter", "matplotlib", "IPython", "pytest",
]

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(PKGSRC)],
    binaries=[],
    datas=datas,
    hiddenimports=["keyring.backends.SecretService", "keyring.backends.Windows", "keyring.backends.macOS",
                   "keyring.backends.fail", "keyring.backends.null"],
    excludes=EXCLUDES,
    noarchive=False,
)
pyz = PYZ(a.pure)


def executable(name, console):
    return EXE(pyz, a.scripts, [], exclude_binaries=True, name=name, console=console, icon=ICON,
               strip=False, upx=False)


app_exe = executable("vektor-obd", console=False)
if sys.platform == "win32":
    # On Windows a windowed program has no console: `vektor.exe` is added to use the CLI.
    cli_exe = executable("vektor", console=True)
    coll = COLLECT(app_exe, cli_exe, a.binaries, a.datas, name="vektor-obd", strip=False, upx=False)
else:
    coll = COLLECT(app_exe, a.binaries, a.datas, name="vektor-obd", strip=False, upx=False)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="Vektor OBD.app",
        icon=ICON,
        bundle_identifier="io.github.vektor-obd",
        version=VERSION,
        info_plist={
            "CFBundleName": "Vektor OBD",
            "CFBundleDisplayName": "Vektor OBD",
            "CFBundleShortVersionString": VERSION,
            "NSHighResolutionCapable": True,
            "LSApplicationCategoryType": "public.app-category.utilities",
            "NSHumanReadableCopyright": "Vektor OBD — MIT",
        },
    )
