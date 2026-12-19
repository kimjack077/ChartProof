# ChartProof 离线安装包构建脚本（Windows PowerShell 7+）
# 用法（在项目根目录）：powershell -ExecutionPolicy Bypass -File packaging\build.ps1
# 步骤：1) 在开发机有网环境安装 PyInstaller；2) 构建 onedir 程序；3) 生成版本清单；
#       4) 若装有 Inno Setup（ISCC.exe）则编译安装包到 packaging\output\。
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "未找到 .venv\Scripts\python.exe，请先按 README 准备开发环境" }

Write-Host "[1/5] 刷新交付资料（规则台账、模拟样本、版本清单）..."
& $Python tools\make_deliverables.py

Write-Host "[2/5] 检查 PyInstaller..."
& $Python -m PyInstaller --version 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "未安装 PyInstaller，尝试从网络安装 pyinstaller>=6.10（仅开发机需要联网）..."
    & $Python -m pip install "pyinstaller>=6.10"
}

Write-Host "[3/5] 构建 dist\ChartProof ..."
& $Python -m PyInstaller packaging\chartproof.spec --noconfirm --clean
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 构建失败" }
New-Item -ItemType Directory -Force -Path (Join-Path $Root "dist\ChartProof\deliverables") | Out-Null
Copy-Item -Recurse -Force (Join-Path $Root "deliverables\*") (Join-Path $Root "dist\ChartProof\deliverables")
Write-Host "程序已生成：$(Join-Path $Root 'dist\ChartProof\ChartProof.exe')"

$Iscc = Get-Command iscc.exe -ErrorAction SilentlyContinue
if (-not $Iscc) {
    $Candidates = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe", (Join-Path $Root ".local\inno\ISCC.exe"))
    $Iscc = $Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if ($Iscc) {
    Write-Host "[4/5] 编译 Inno Setup 安装包..."
    & $Iscc (Join-Path $Root "packaging\chartproof.iss")
    Write-Host "安装包输出目录：$(Join-Path $Root 'packaging\output')"
} else {
    Write-Host "[4/5] 未找到 Inno Setup（ISCC.exe），跳过安装向导编译。可在有 Inno Setup 6 的机器上执行：iscc packaging\chartproof.iss"
}
Write-Host "[5/5] 生成离线分发包 zip ..."
$OutDir = Join-Path $Root "packaging\output"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$ZipPath = Join-Path $OutDir "ChartProof-0.1.0-win64.zip"
if (Test-Path $ZipPath) { Remove-Item $ZipPath -Force }
Compress-Archive -Path (Join-Path $Root "dist\ChartProof\*") -DestinationPath $ZipPath -CompressionLevel Optimal
Write-Host "离线分发包：$ZipPath"
Write-Host "完成。目标机通过医院允许的文件传输渠道（禁止 U 盘）拷贝分发包/安装包，解压或安装后离线运行；升级/卸载默认保留数据目录 D:\ChartProof（或 C:\ChartProof）。"
