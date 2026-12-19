# Genera el instalador de Windows: dist\vektor-obd-<versión>-windows-x64-setup.exe
#
#   powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
#
# Requisitos (en una PC con Windows o en GitHub Actions): Python 3.11+ con el proyecto instalado
# (`pip install -e . pyinstaller pillow`) e Inno Setup 6 (https://jrsoftware.org/isinfo.php o
# `choco install innosetup`). Otro Python: $env:PYTHON = "C:\ruta\python.exe".
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$Py = if ($env:PYTHON) { $env:PYTHON } else { "python" }
$Version = & $Py -c "import tomllib,sys; print(tomllib.load(open(sys.argv[1],'rb'))['project']['version'])" "$Root\pyproject.toml"
$Build = "$Root\build"

# PyInstaller no ve el paquete editable (vektor_obd -> src): se copia src como build\pkgsrc\vektor_obd.
$PkgSrc = "$Build\pkgsrc"
if (Test-Path $PkgSrc) { Remove-Item -Recurse -Force $PkgSrc }
New-Item -ItemType Directory -Force -Path $PkgSrc | Out-Null
Copy-Item -Recurse "$Root\src" "$PkgSrc\vektor_obd"

& $Py "$Root\packaging\make_icons.py" "$Build\icons"
if ($LASTEXITCODE -ne 0) { throw "make_icons falló" }
$env:VEKTOR_VERSION = $Version
$env:VEKTOR_ICON = "$Build\icons\vektor-obd-256.png"

Write-Host "==> PyInstaller (vektor-obd $Version, Windows x64)"
& $Py -m PyInstaller --noconfirm --clean --log-level WARN `
    --distpath "$Build\pyinstaller\dist" --workpath "$Build\pyinstaller\work" "$Root\packaging\vektor-obd.spec"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller falló" }

# Prueba rápida: la CLI empaquetada responde.
& "$Build\pyinstaller\dist\vektor-obd\vektor.exe" --version
if ($LASTEXITCODE -ne 0) { throw "El ejecutable no arranca" }

Write-Host "==> Inno Setup"
$Iscc = (Get-Command iscc.exe -ErrorAction SilentlyContinue).Source
if (-not $Iscc) { $Iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" }
if (-not (Test-Path $Iscc)) { throw "No se encontró Inno Setup 6 (ISCC.exe). Instálalo con: choco install innosetup" }
New-Item -ItemType Directory -Force -Path "$Root\dist" | Out-Null
& $Iscc /Q "/DAppVersion=$Version" "/DSourceDir=$Build\pyinstaller\dist\vektor-obd" `
    "/DOutputDir=$Root\dist" `
    "$Root\packaging\windows\vektor-obd.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup falló" }
Get-ChildItem "$Root\dist\*.exe" | ForEach-Object { Write-Host "==> Listo: $($_.FullName)" }
