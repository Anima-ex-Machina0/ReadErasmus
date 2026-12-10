; Optional Inno Setup 6 recipe for ReadErasmus (Native install to Program Files)
#define MyAppName "ReadErasmus"
#define MyAppVersion "1.2.0"
#define MyAppPublisher "Anima ex Machina"
#define MyAppExeName "ReadErasmus.exe"

[Setup]
AppId={{8F2A91B4-4E53-4A72-9D1C-8A0E5C4B1101}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
LicenseFile=..\LICENSE
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\release
OutputBaseFilename=ReadErasmus_InnoSetup
SetupIconFile=..\app\assets\readerasmus.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ChangesAssociations=yes

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "Создать ярлык на Рабочем столе"; GroupDescription: "Дополнительные значки:"
Name: "associate"; Description: "Назначить программой по умолчанию для PDF, DJVU, FB2, EPUB, DOCX, CBZ"; GroupDescription: "Ассоциации файлов:"

[Files]
Source: "..\dist\ReadErasmus\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Удалить {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\ReadErasmus\Capabilities"; ValueType: string; ValueName: "ApplicationName"; ValueData: "{#MyAppName}"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\ReadErasmus\Capabilities"; ValueType: string; ValueName: "ApplicationDescription"; ValueData: "Чтение, OCR и работа с документами"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\RegisteredApplications"; ValueType: string; ValueName: "{#MyAppName}"; ValueData: "Software\ReadErasmus\Capabilities"; Flags: uninsdeletevalue; Tasks: associate

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Запустить {#MyAppName}"; Flags: nowait postinstall skipifsilent
