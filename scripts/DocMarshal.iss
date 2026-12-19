[Setup]
AppId=DocMarshal.Desktop
AppName=DocMarshal
AppVersion={#Version}
AppPublisher=John Combs
AppPublisherURL=https://github.com/johndrcombs-cmd/DocMarshal
AppMutex=Local\DocMarshal
WizardStyle=modern
DefaultDirName={localappdata}\Programs\DocMarshal
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
SetupIconFile=..\assets\docmarshal.ico
UninstallDisplayIcon={app}\DocMarshal.exe
OutputDir=..\dist
Compression=lzma2/fast
SolidCompression=yes
LicenseFile=..\LICENSE
CloseApplications=no
#ifdef Rehearsal
OutputBaseFilename=Rehearsal
CreateUninstallRegKey=no
UsePreviousAppDir=no
#else
OutputBaseFilename=DocMarshal-Setup
#endif

[Files]
Source: "..\dist\DocMarshal\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

#ifndef Rehearsal
[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Icons]
Name: "{userprograms}\DocMarshal\DocMarshal"; Filename: "{app}\DocMarshal.exe"
Name: "{userprograms}\DocMarshal\Try DocMarshal"; Filename: "{app}\DocMarshal.exe"; Parameters: "--demo"
Name: "{userdesktop}\DocMarshal Desktop"; Filename: "{app}\DocMarshal.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\DocMarshal.exe"; Description: "Open DocMarshal"; Flags: postinstall nowait skipifsilent
Filename: "https://www.naps2.com/download"; Description: "Get NAPS2 for scanning"; Flags: shellexec postinstall unchecked skipifsilent
Filename: "https://github.com/UB-Mannheim/tesseract/wiki"; Description: "Get Tesseract for OCR"; Flags: shellexec postinstall unchecked skipifsilent
#endif
