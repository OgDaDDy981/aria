; =====================================================
; ARIA Desktop AI Agent — Inno Setup Installer Script (v7.1.0)
; =====================================================

#define AppName "ARIA"
#define AppFullName "ARIA — Autonomous Responsive Intelligent Agent"
#define AppVersion "7.1.0"
#define AppPublisher "ARIA Local Intelligence"
#define AppExeName "ARIA.exe"

[Setup]
AppId={{7E4A9C2D-6B18-4F3A-9D5E-2C8B1A7F0E44}
AppName={#AppFullName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\ARIA
DefaultGroupName={#AppName}
OutputDir=output
OutputBaseFilename=ARIA_Setup_v{#AppVersion}
SetupIconFile=..\web\aria_icon.ico
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
AppMutex=Local\ARIA_Desktop_SingleInstance_Mutex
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
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"; IconFilename: "{app}\_internal\web\aria_icon.ico"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; IconFilename: "{app}\_internal\web\aria_icon.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "Launch ARIA now"; Flags: nowait postinstall skipifsilent runasoriginaluser

[Code]
function InitializeSetup(): Boolean;
var
  WvVersion: string;
begin
  Result := True;
  if not RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', WvVersion) and
     not RegQueryStringValue(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', WvVersion) then
  begin
    MsgBox('Microsoft Edge WebView2 Runtime was not detected. ARIA requires WebView2 to open its desktop window. Install it from Microsoft before launching ARIA.', mbInformation, MB_OK);
  end;
end;
