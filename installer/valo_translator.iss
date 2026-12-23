; KOEVRA - Inno Setup 6 安装脚本
;
; 打包前先跑 PyInstaller：python build.py（或 --app-only 只打程序）
; 也可单独编译本脚本：
;   "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" installer\valo_translator.iss
;
; 安装内容：
;   {app}              程序本体（PyInstaller onedir 产物，含 SudachiPy 假名词典）
; 配置、API Key 与运行日志不放在安装目录，而是：
;   %LOCALAPPDATA%\KOEVRA\config.json / valo.log

#define AppName        "KOEVRA"
#ifndef AppVersion
  #define AppVersion   "1.1.0"
#endif
#define AppPublisher   "REN"
#define AppExeName     "KOEVRA.exe"
#define AppId          "{{7C1E2B7A-5F0D-4C1B-9E57-2A6B8F3D9C41}"
#ifndef DistDir
  #define DistDir    "..\dist\KOEVRA"
#endif


[Setup]
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\KOEVRA
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes

; 装到用户目录，全程不需要管理员权限
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog

ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=yes

OutputDir=output
OutputBaseFilename=KOEVRA-{#AppVersion}-Setup
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#AppExeName}
UninstallDisplayName={#AppName}

Compression=lzma2/max
SolidCompression=no
WizardStyle=modern
ShowLanguageDialog=auto


[Languages]
Name: "cn"; MessagesFile: "ChineseSimplified.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"


[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked


[Files]
; 程序本体
Source: "{#DistDir}\{#AppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#DistDir}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
; 使用说明
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion


[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{group}\卸载 {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon


[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent


[Code]
{ 升级时 exe 路径不变、只是被覆盖，Windows 的图标缓存不会自动失效，装完通知 shell 重读一次 }
procedure SHChangeNotify(wEventId: LongInt; uFlags: Cardinal;
  dwItem1, dwItem2: Cardinal);
  external 'SHChangeNotify@shell32.dll stdcall';

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep <> ssPostInstall then
    Exit;
  SHChangeNotify($08000000, $0000, 0, 0);
end;

{ 卸载时问一句要不要连配置一起删（里面有 API Key）；默认「否」，只重装建议保留 }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep <> usPostUninstall then
    Exit;

  DataDir := ExpandConstant('{localappdata}\KOEVRA');
  if not DirExists(DataDir) then
    Exit;

  if MsgBox('是否同时删除配置（含 API Key）和运行日志？' + #13#10 +
            '如果只是重装或升级，建议保留。' + #13#10 + #13#10 + DataDir,
            mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
    DelTree(DataDir, True, True, True);
end;
