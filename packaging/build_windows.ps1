# Builds the Windows installer: dist\vektor-obd-<version>-windows-x64-setup.exe
#
#   powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
#
# Requirements (on a Windows PC or in GitHub Actions): Python 3.11+ with the project installed
# (`pip install -e . pyinstaller pillow`) and Inno Setup 6 (https://jrsoftware.org/isinfo.php or
# `choco install innosetup`). Another Python: $env:PYTHON = "C:\path\to\python.exe".
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$Py = if ($env:PYTHON) { $env:PYTHON } else { "python" }
$Version = & $Py -c "import tomllib,sys; print(tomllib.load(open(sys.argv[1],'rb'))['project']['version'])" "$Root\pyproject.toml"
$Build = "$Root\build"

# PyInstaller cannot see the editable package (vektor_obd -> src): src is copied as build\pkgsrc\vektor_obd.
$PkgSrc = "$Build\pkgsrc"
if (Test-Path $PkgSrc) { Remove-Item -Recurse -Force $PkgSrc }
New-Item -ItemType Directory -Force -Path $PkgSrc | Out-Null
Copy-Item -Recurse "$Root\src" "$PkgSrc\vektor_obd"

& $Py "$Root\packaging\make_icons.py" "$Build\icons"
if ($LASTEXITCODE -ne 0) { throw "make_icons failed" }
$env:VEKTOR_VERSION = $Version
$env:VEKTOR_ICON = "$Build\icons\vektor-obd-256.png"

Write-Host "==> PyInstaller (vektor-obd $Version, Windows x64)"
& $Py -m PyInstaller --noconfirm --clean --log-level WARN `
    --distpath "$Build\pyinstaller\dist" --workpath "$Build\pyinstaller\work" "$Root\packaging\vektor-obd.spec"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

# Smoke test: the packaged CLI answers.
& "$Build\pyinstaller\dist\vektor-obd\vektor.exe" --version
if ($LASTEXITCODE -ne 0) { throw "The executable does not start" }

Write-Host "==> Inno Setup"
$Iscc = (Get-Command iscc.exe -ErrorAction SilentlyContinue).Source
if (-not $Iscc) { $Iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" }
if (-not (Test-Path $Iscc)) { throw "Inno Setup 6 (ISCC.exe) not found. Install it with: choco install innosetup" }
New-Item -ItemType Directory -Force -Path "$Root\dist" | Out-Null
& $Iscc /Q "/DAppVersion=$Version" "/DSourceDir=$Build\pyinstaller\dist\vektor-obd" `
    "/DOutputDir=$Root\dist" `
    "$Root\packaging\windows\vektor-obd.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
Get-ChildItem "$Root\dist\*.exe" | ForEach-Object { Write-Host "==> Done: $($_.FullName)" }
