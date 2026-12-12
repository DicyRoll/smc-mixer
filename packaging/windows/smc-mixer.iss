; SPDX-License-Identifier: GPL-3.0-or-later
; Inno Setup 6 script: per-user installer (no admin rights) for the PyInstaller build.
;   iscc /DAppVersion=X.Y.Z /DSourceDir=<dist\smc-mixer> /O<output dir> smc-mixer.iss
; build.ps1 runs this with the right paths.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "build\dist\smc-mixer"
#endif
#define AppName "SMC Mixer Control"
#define AppExe "smc-mixer.exe"
; Must match smcmixer/osplatform.py: APP_ID (mutex, AppUserModelID) and RUN_KEY/RUN_VALUE (autostart).
#define AppMutexName "SMCMixerControl"
#define AppUserModelID "SMCMixerControl.App"
#define RunKey "Software\Microsoft\Windows\CurrentVersion\Run"
#define RunValue "SMC Mixer Control"

[Setup]
AppId={{6E0B8F43-2C1D-4E7A-9B5F-8A3C1D2E4F60}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=SMC Mixer Control contributors
AppPublisherURL=https://github.com/DicyRoll/smc-mixer
AppSupportURL=https://github.com/DicyRoll/smc-mixer/issues
VersionInfoVersion={#AppVersion}
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\{#AppName}
DisableDirPage=auto
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
LicenseFile=..\..\LICENSE
OutputDir=out
OutputBaseFilename=SMC-Mixer-Setup-{#AppVersion}
SetupIconFile=build\smc-mixer.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; The running app is closed in PrepareToInstall (smc-mixer.exe --quit: clean shutdown, LEDs off).
; Restart Manager is the fallback for anything else holding files in {app}.
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "autostart"; Description: "Start {#AppName} when I log in"; GroupDescription: "Startup:"
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; PyInstaller's support files change between versions: don't leave old ones behind.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "{#AppUserModelID}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "{#AppUserModelID}"; Tasks: desktopicon

[Registry]
; Same value the app's Settings > "Start automatically when I log in" checkbox writes.
Root: HKCU; Subkey: "{#RunKey}"; ValueType: string; ValueName: "{#RunValue}"; \
    ValueData: """{app}\{#AppExe}"" --hidden"; Tasks: autostart

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall

[Code]
{ Ask a running instance to quit cleanly, then wait (up to 10 s) for its mutex to disappear. }
function CloseRunningApp(const Exe: String): Boolean;
var
  ResultCode, I: Integer;
begin
  Result := not CheckForMutexes('{#AppMutexName}');
  if Result then
    exit;
  if FileExists(Exe) then
    Exec(Exe, '--quit', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  for I := 1 to 50 do
  begin
    if not CheckForMutexes('{#AppMutexName}') then
    begin
      Result := True;
      exit;
    end;
    Sleep(200);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not CloseRunningApp(ExpandConstant('{app}\{#AppExe}')) then
    Result := '{#AppName} is still running. Quit it from its tray icon, then try again.';
end;

function InitializeUninstall(): Boolean;
begin
  Result := CloseRunningApp(ExpandConstant('{app}\{#AppExe}'));
  if not Result then
    MsgBox('{#AppName} is still running. Quit it from its tray icon, then run the uninstaller again.',
           mbError, MB_OK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  { The app's own Settings checkbox may have written the Run value too: always remove it.
    The configuration in %APPDATA%\smc-mixer is kept. }
  if CurUninstallStep = usPostUninstall then
    RegDeleteValue(HKEY_CURRENT_USER, '{#RunKey}', '{#RunValue}');
end;
