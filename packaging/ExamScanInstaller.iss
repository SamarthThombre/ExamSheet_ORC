; Inno Setup 6 script for ExamScan OCR Desktop Edition

#ifndef AppVersion
  #define AppVersion "2.7.0"
#endif

#define AppName "ExamScan OCR"
#define AppPublisher "ExamScan"
#define AppExeName "examscan_ocr.exe"
#define DistDir "..\dist\examscan_ocr"

[Setup]
AppId={{8F6E1C42-3A9B-4E7D-9B2A-1D4E5F6A7B8C}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\ExamScan
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DirExistsWarning=no
PrivilegesRequired=lowest
OutputDir=..\dist\installer
OutputBaseFilename=ExamScanSetup-{#AppVersion}
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
SetupIconFile=examscan.ico
UninstallDisplayIcon={app}\{#AppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "Start ExamScan.bat"; DestDir: "{app}"; Flags: ignoreversion
Source: "Stop ExamScan.bat"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\Start {#AppName}"; Filename: "{app}\Start ExamScan.bat"; WorkingDir: "{app}"
Name: "{group}\Stop {#AppName}"; Filename: "{app}\Stop ExamScan.bat"; WorkingDir: "{app}"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\Start ExamScan.bat"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\Start ExamScan.bat"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent shellexec

[UninstallRun]
Filename: "{app}\Stop ExamScan.bat"; Flags: runhidden; RunOnceId: "StopExamScan"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
  PsCmd: String;
begin
  Result := '';
  PsCmd :=
    '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command "' +
    '8000..8010 | ForEach-Object { ' +
    '  try { Invoke-WebRequest -Method Post -Uri (''http://127.0.0.1:'' + $_ + ''/v2/jobs/drain-shutdown'') -Headers @{''X-API-Key''=''ep_admin_master_secret_key_deploy2''} -UseBasicParsing -TimeoutSec 1 | Out-Null } catch {} ' +
    '}; Start-Sleep -Milliseconds 700"';
  Exec('powershell.exe', PsCmd, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec('taskkill.exe', '/IM examscan_ocr.exe /T /F', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(1000);
end;
