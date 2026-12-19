; Instalador de Windows para Vektor OBD (Inno Setup 6). Lo llama packaging\build_windows.ps1 con
; /DAppVersion, /DSourceDir (carpeta de PyInstaller) y /DOutputDir.
;
; Se instala por usuario, sin permisos de administrador (se puede elegir "para todos" en el asistente).
; Los datos del usuario (%LOCALAPPDATA%\vektor-obd y %APPDATA%\vektor-obd) no se borran al desinstalar.

#define AppName "Vektor OBD"

[Setup]
AppId={{6F1C2E7A-4B8D-4E2A-9C51-7A3D2B9E0F14}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Vektor OBD
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=vektor-obd-{#AppVersion}-windows-x64-setup
UninstallDisplayIcon={app}\vektor-obd.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ShowLanguageDialog=auto

[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\vektor-obd.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\vektor-obd.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\vektor-obd.exe"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
