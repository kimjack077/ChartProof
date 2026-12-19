; ChartProof 离线安装包脚本（Inno Setup 6）
; 编译：iscc packaging\chartproof.iss    产物：packaging\output\ChartProof-Setup-<版本>.exe
; 说明：安装包随带 Python 运行时、PySide6 运行库、OCR 模型、图片解码组件、预置词典/模板/规则与配置；
;       安装、首次运行、日常使用均不联网；升级/卸载默认保留数据目录（D:\ChartProof 或 C:\ChartProof）。

#define MyAppName "护理病例校对审核系统（ChartProof）"
#define MyAppVersion "0.1.0"
#define MyAppExeName "ChartProof.exe"

[Setup]
AppId={{7B2C3D64-9D2A-4F58-9A8B-CHART-PROOF01}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=ChartProof
DefaultDirName={autopf}\ChartProof
DefaultGroupName=ChartProof
DisableProgramGroupPage=yes
SetupIconFile=chartproof.ico
OutputDir=output
OutputBaseFilename=ChartProof-Setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
UninstallDisplayIcon={app}\{#MyAppExeName}
; 卸载时不删除数据目录（用户历史数据默认永久保留；如确需清除，由用户手工处理）
UsePreviousAppDir=yes

[Languages]
Name: "chinesesimp"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"; Flags: unchecked

[Files]
Source: "..\dist\ChartProof\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 只清理安装目录下的程序文件（由卸载程序自动处理）；数据目录不在此列，避免误删病例数据与备份
Type: filesandordirs; Name: "{app}\presets"
Type: filesandordirs; Name: "{app}\models"
Type: filesandordirs; Name: "{app}\docs"
Type: filesandordirs; Name: "{app}\deliverables"
