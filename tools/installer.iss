; Установщик SongLingo. Запускается из build.ps1. Права администратора не нужны.
#define Version "1.0.0"

[Setup]
AppId={{6B0B8C52-6C1B-4C3E-9B1B-5F2C1C9A7E10}
AppName=SongLingo
AppVersion={#Version}
AppPublisher=SongLingo
DefaultDirName={localappdata}\Programs\SongLingo
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
AppMutex=SongLingo.App
SetupIconFile=..\assets\logo.ico
UninstallDisplayIcon={app}\SongLingo.exe
OutputDir={#Out}
OutputBaseFilename=SongLingo-Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
VersionInfoVersion={#Version}

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#Source}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\SongLingo"; Filename: "{app}\SongLingo.exe"
Name: "{autodesktop}\SongLingo"; Filename: "{app}\SongLingo.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\SongLingo.exe"; Description: "{cm:LaunchProgram,SongLingo}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Автозапуск включается внутри программы, поэтому убираем его сами. Словарь пользователя остаётся.
Type: files; Name: "{userstartup}\SongLingo.lnk"
