; =====================================================
; ARIA Desktop AI Agent — Inno Setup Installer Script (v3.0.0)
; =====================================================

#define AppName "ARIA"
#define AppFullName "ARIA — Autonomous Responsive Intelligent Agent"
#define AppVersion "3.0.0"
#define AppPublisher "ARIA Local Intelligence"
#define AppExeName "ARIA.exe"

[Setup]
AppId={{A1B2C3D4-E5F6-7890-ABCD-EF1234567890}
AppName={#AppFullName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\ARIA
DefaultGroupName={#AppName}
OutputDir=output
OutputBaseFilename=ARIA_Setup_v{#AppVersion}
SetupIconFile=..\web\aria_icon.ico
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
UninstallDisplayIcon={app}\{#AppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &Desktop shortcut"; GroupDescription: "Additional icons:"

[Files]
Source: "..\dist\ARIA\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"; IconFilename: "{app}\web\aria_icon.ico"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; IconFilename: "{app}\web\aria_icon.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "Launch ARIA now"; Flags: nowait postinstall skipifsilent

[Dirs]
Name: "{app}\workspace"
