; Kitchen installer (Inno Setup 6). Built by .github/workflows/windows.yml, which also puts uv.exe in installer\bin.
; Per-user install: no admin rights needed, and it never touches any Python the person already has.

#ifndef AppVersion
  #define AppVersion "0.2.0"
#endif

[Setup]
AppId={{6F4C2A1E-7B3D-4E8F-9A21-5C0D3B7E9F14}
AppName=Kitchen
AppVersion={#AppVersion}
AppPublisher=Kitchen (personal build)
DefaultDirName={autopf}\Kitchen
DefaultGroupName=Kitchen
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=KitchenSetup
SetupIconFile=kitchen.ico
UninstallDisplayIcon={app}\installer\kitchen.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no

[Messages]
FinishedLabel=Kitchen is installed. The setup window that opened downloaded its own Python and speech models.%n%nClick Finish to open the dashboard. Its Health page lists anything still to do, such as pairing your phone.

[Files]
Source: "..\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion; Excludes: "\.git,\.github,\android,\tests,\.venv,\.tools,\dist,\installer\bin,__pycache__,*.pyc,\config.local.toml,\data,.pytest_cache,\household.md"
Source: "..\household.md"; DestDir: "{app}"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "bin\uv.exe"; DestDir: "{app}\.tools"; Flags: ignoreversion

[Icons]
Name: "{autodesktop}\Kitchen"; Filename: "{app}\Kitchen.bat"; WorkingDir: "{app}"; IconFilename: "{app}\installer\kitchen.ico"; Comment: "Open the Kitchen dashboard"
Name: "{group}\Kitchen"; Filename: "{app}\Kitchen.bat"; WorkingDir: "{app}"; IconFilename: "{app}\installer\kitchen.ico"; Comment: "Open the Kitchen dashboard"
Name: "{group}\Kitchen health check"; Filename: "{app}\scripts\status.bat"; WorkingDir: "{app}"; IconFilename: "{app}\installer\kitchen.ico"
Name: "{group}\Uninstall Kitchen"; Filename: "{uninstallexe}"

[Run]
; The real setup: its own Python, the parts, the speech models, the background tasks. It asks for the Anthropic key
; (Enter skips it). A silent install (/VERYSILENT) sets KITCHEN_UNATTENDED so it never waits for typing.
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\setup.ps1"" -KeepAwake {code:UnattendedFlag}"; WorkingDir: "{app}"; StatusMsg: "Setting up Kitchen: downloading its own Python and the speech models. This takes a few minutes..."; Flags: waituntilterminated
Filename: "{app}\Kitchen.bat"; Description: "Open Kitchen now"; Flags: postinstall nowait skipifsilent shellexec

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-NoProfile -Command ""Get-ScheduledTask -TaskName 'Kitchen *' -ErrorAction SilentlyContinue | ForEach-Object {{ Stop-ScheduledTask -InputObject $_ -ErrorAction SilentlyContinue; Unregister-ScheduledTask -InputObject $_ -Confirm:$false }}; Get-Process python,pythonw -ErrorAction SilentlyContinue | Where-Object {{ $_.Path -like '{app}\*' }} | Stop-Process -Force"""; Flags: runhidden waituntilterminated; RunOnceId: "RemoveKitchenTasks"

[UninstallDelete]
; Kitchen's own Python and parts. Your lists, recipes and what it learned stay in %LOCALAPPDATA%\KitchenAssistant.
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\.tools"
Type: filesandordirs; Name: "{app}\kitchen\__pycache__"

[Code]
function UnattendedFlag(Param: String): String;
begin
  if WizardSilent then Result := '-Unattended' else Result := '';
end;
