; v1 console package Windows installer wrapper (Inno Setup).
; Per-user, unsigned. Do not add uninstall rules for per-user support files.
;
; Each version's program folder has its own name. Setup copies the new folder beside the
; installed one, then replaces the exe in one step. Until that step the installed version is
; complete, and after it the new one is.
;
; /RELAUNCH=<exe>: started by the app to update itself. Setup opens <exe> when it ends,
; whether or not the install worked.

#ifndef MyAppVersion
  #error MyAppVersion must be defined (ISCC /DMyAppVersion=...)
#endif
#ifndef MyAppName
  #error MyAppName must be defined (ISCC /DMyAppName=...)
#endif
#ifndef MyAppExeName
  #error MyAppExeName must be defined (ISCC /DMyAppExeName=...)
#endif
#ifndef MyAppId
  #error MyAppId must be defined (ISCC /DMyAppId=...)
#endif
#ifndef MyAppIcon
  #error MyAppIcon must be defined (ISCC /DMyAppIcon=...)
#endif
#ifndef MyContentsDirectory
  #error MyContentsDirectory must be defined (ISCC /DMyContentsDirectory=...)
#endif
#ifndef MyContentsPrefix
  #error MyContentsPrefix must be defined (ISCC /DMyContentsPrefix=...)
#endif
#ifndef SourceDir
  #error SourceDir must be defined (ISCC /DSourceDir=...)
#endif
#ifndef OutputDir
  #error OutputDir must be defined (ISCC /DOutputDir=...)
#endif
#ifndef OutputBaseFilename
  #error OutputBaseFilename must be defined (ISCC /DOutputBaseFilename=...)
#endif

#define NewExeName MyAppExeName + ".new"
#define ShortcutPath "{autoprograms}\" + MyAppName

[Setup]
AppId={#MyAppId}
SetupMutex={#MyAppId}-setup
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
DefaultDirName={localappdata}\Programs\{#MyAppName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
DisableDirPage=yes
OutputDir={#OutputDir}
OutputBaseFilename={#OutputBaseFilename}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile={#MyAppIcon}
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
CloseApplications=yes
MinVersion=10.0
UsePreviousAppDir=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
english.WaitingForExe=Waiting for {#MyAppName} to close...
english.ExeInUse={#MyAppName} is still open, so setup cannot replace it.%n%nClose it, then click Retry. If you click Cancel, the version you have stays installed.
english.NotInstalled=Setup could not replace {#MyAppName} because it was still open. The version you had is still installed.%n%nClose {#MyAppName}, then run this setup again.

[Files]
; The first exe entry gives a first install its exe before its shortcut, and lets Inno find a
; running app to close. The second is what ReplaceExe moves into place.
Source: "{#SourceDir}\{#MyContentsDirectory}\*"; DestDir: "{app}\{#MyContentsDirectory}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceDir}\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion onlyifdoesntexist
Source: "{#SourceDir}\{#MyAppExeName}"; DestDir: "{app}"; DestName: "{#NewExeName}"; Flags: ignoreversion

[Icons]
; A roll-back would delete a shortcut that this setup had rewritten.
Name: "{#ShortcutPath}"; Filename: "{app}\{#MyAppExeName}"; Check: IsShortcutMissing

[UninstallDelete]
; Setup does not log an exe or shortcut that it skipped, or an app folder that it found.
Type: files; Name: "{app}\{#MyAppExeName}"
Type: files; Name: "{app}\{#NewExeName}"
Type: files; Name: "{#ShortcutPath}.lnk"
Type: filesandordirs; Name: "{app}\{#MyContentsPrefix}*"
Type: dirifempty; Name: "{app}"

[Code]
const
  MOVEFILE_REPLACE_EXISTING = 1;
  PM_REMOVE = 1;
  ReplaceAttemptMilliseconds = 100;
  MessagePumpMilliseconds = 10;
  UpdateWaitSeconds = 60;
  HandInstallWaitSeconds = 5;
  ExitCodeExeNotReplaced = 100;

type
  TWindowMessage = record
    Window: HWND;
    Message: UINT;
    WParam: Longint;
    LParam: Longint;
    Time: DWORD;
    PointX: Longint;
    PointY: Longint;
  end;

var
  IsExeReplaced: Boolean;

function MoveFileEx(ExistingName, NewName: String; Flags: DWORD): BOOL;
  external 'MoveFileExW@kernel32.dll stdcall setuponly';
function GetTickCount: DWORD;
  external 'GetTickCount@kernel32.dll stdcall setuponly';
function PeekMessage(var WindowMessage: TWindowMessage; Window: HWND; First, Last, Remove: UINT): BOOL;
  external 'PeekMessageW@user32.dll stdcall setuponly';
function TranslateMessage(var WindowMessage: TWindowMessage): BOOL;
  external 'TranslateMessage@user32.dll stdcall setuponly';
function DispatchMessage(var WindowMessage: TWindowMessage): Longint;
  external 'DispatchMessageW@user32.dll stdcall setuponly';

function RelaunchPath: String;
begin
  Result := ExpandConstant('{param:RELAUNCH}');
end;

function IsShortcutMissing: Boolean;
begin
  Result := not FileExists(ExpandConstant('{#ShortcutPath}.lnk'));
end;

{ Inno's Sleep does not handle window messages. }
procedure SleepWithResponsiveWindow(Milliseconds: Integer);
var
  Step: Integer;
  WindowMessage: TWindowMessage;
begin
  for Step := 1 to Milliseconds div MessagePumpMilliseconds do
  begin
    while PeekMessage(WindowMessage, 0, 0, 0, PM_REMOVE) do
    begin
      TranslateMessage(WindowMessage);
      DispatchMessage(WindowMessage);
    end;
    Sleep(MessagePumpMilliseconds);
  end;
end;

function TryToReplaceExe(WaitSeconds: Integer): Boolean;
var
  Attempt: Integer;
  MoveError: Integer;
  Started: DWORD;
begin
  Attempt := 0;
  Started := GetTickCount;
  repeat
    Attempt := Attempt + 1;
    Result := MoveFileEx(ExpandConstant('{app}\{#NewExeName}'),
      ExpandConstant('{app}\{#MyAppExeName}'), MOVEFILE_REPLACE_EXISTING);
    if Result then
    begin
      Log(Format('Replaced the exe at attempt %d', [Attempt]));
      Exit;
    end;
    { Every later DLL call overwrites this. }
    MoveError := DLLGetLastError;
    if Attempt = 1 then
      Log('The exe cannot be replaced yet: ' + SysErrorMessage(MoveError));
    SleepWithResponsiveWindow(ReplaceAttemptMilliseconds);
  until GetTickCount - Started >= WaitSeconds * 1000;
  Log('The exe could not be replaced: ' + SysErrorMessage(MoveError));
end;

procedure ReplaceExe;
var
  WaitSeconds: Integer;
begin
  WizardForm.StatusLabel.Caption := CustomMessage('WaitingForExe');
  WizardForm.FilenameLabel.Caption := '';
  if RelaunchPath <> '' then
    WaitSeconds := UpdateWaitSeconds
  else
    WaitSeconds := HandInstallWaitSeconds;
  repeat
    IsExeReplaced := TryToReplaceExe(WaitSeconds);
  until IsExeReplaced or (SuppressibleMsgBox(
    CustomMessage('ExeInUse'), mbError, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY);
end;

procedure DeleteOtherContentsDirectories;
var
  Found: TFindRec;
  IsOther: Boolean;
begin
  if not FindFirst(ExpandConstant('{app}\{#MyContentsPrefix}*'), Found) then
    Exit;
  try
    repeat
      IsOther := CompareText(Found.Name, '{#MyContentsDirectory}') <> 0;
      if IsOther and (Found.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0) then
        if not DelTree(ExpandConstant('{app}\') + Found.Name, True, True, True) then
          Log('Could not delete all of ' + Found.Name);
    until not FindNext(Found);
  finally
    FindClose(Found);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    ReplaceExe;
    if IsExeReplaced then
      DeleteOtherContentsDirectories;
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
var
  Text: String;
begin
  if CurPageID <> wpFinished then
    Exit;
  if IsExeReplaced then
  begin
    Text := SetupMessage(msgFinishedLabel);
    StringChangeEx(Text, '[name]', '{#MyAppName}', True);
    Text := Text + #13#10#13#10 + SetupMessage(msgClickFinish);
  end
  else
    Text := CustomMessage('NotInstalled');
  WizardForm.FinishedLabel.Caption := Text;
  WizardForm.AdjustLabelHeight(WizardForm.FinishedLabel);
end;

function GetCustomSetupExitCode: Integer;
begin
  if IsExeReplaced then
    Result := 0
  else
    Result := ExitCodeExeNotReplaced;
end;

{ Runs after an abort or a fatal error too. }
procedure DeinitializeSetup;
var
  ErrorCode: Integer;
begin
  if RelaunchPath = '' then
    Exit;
  if not Exec(RelaunchPath, '', ExtractFileDir(RelaunchPath), SW_SHOWNORMAL, ewNoWait, ErrorCode) then
    Log('Could not open the app: ' + SysErrorMessage(ErrorCode));
end;
