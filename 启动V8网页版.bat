@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title ChartProof V8 智能审核（本地知识库 + 大模型）

if defined PYTHONPATH (set "PYTHONPATH=%CD%\src;%PYTHONPATH%") else (set "PYTHONPATH=%CD%\src")

set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY (
  py -3.11 --version >nul 2>nul
  if not errorlevel 1 set "PY=py -3.11"
)
if not defined PY (
  python --version >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo [错误] 未找到可用的 Python 3.11，请保留项目中的 .venv 目录或安装 Python 3.11。
  pause
  exit /b 1
)

echo 正在启动 ChartProof V8 智能审核（本地知识库 + 大语言模型），服务就绪后会自动打开默认浏览器...
echo 使用期间请不要关闭本窗口；按 Ctrl+C 或直接关闭窗口即停止服务。
echo.
%PY% -m chartproof_v8 %*
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" (
  echo.
  echo 服务已退出（代码 %CODE%）。
  pause
)
endlocal
