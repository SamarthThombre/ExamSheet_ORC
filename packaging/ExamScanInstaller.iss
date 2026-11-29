; Inno Setup 6 script for ExamScan OCR Desktop Edition

#ifndef AppVersion
  #define AppVersion "2.2.0"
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
