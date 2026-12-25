@echo off
chcp 65001 >nul
title OCS 小管家 · 安装向导
setlocal enabledelayedexpansion
set "ROOT=%~dp0"

REM ---- 1) 找 pythonw（用 pythonw 启动向导，不弹黑色命令行窗口）----
set "PYW="
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do (
    if exist "%%D\pythonw.exe" if not defined PYW set "PYW=%%D\pythonw.exe"
)
if not defined PYW for /d %%D in ("%ProgramFiles%\Python3*") do (
    if exist "%%D\pythonw.exe" if not defined PYW set "PYW=%%D\pythonw.exe"
)
if not defined PYW (
    where pythonw >nul 2>nul && set "PYW=pythonw"
)
if not defined PYW (
    where pyw >nul 2>nul && set "PYW=pyw -3"
)

REM ---- 2) 没有 Python：弹窗说明并引导到下载页 ----
if not defined PYW (
    powershell -NoProfile -Command "Add-Type -AssemblyName System.Windows.Forms; $msg='这个安装向导需要 Python 3.8 以上版本。' + [char]13 + [char]10 + [char]13 + [char]10 + '点「确定」会打开下载页。安装时请务必勾选最下面的 Add Python to PATH，装完再双击本文件。'; $r=[System.Windows.Forms.MessageBox]::Show($msg,'OCS 小管家 · 缺少 Python',[System.Windows.Forms.MessageBoxButtons]::OKCancel,[System.Windows.Forms.MessageBoxIcon]::Information); if($r -eq [System.Windows.Forms.DialogResult]::OK){Start-Process 'https://www.python.org/downloads/'}"
    exit /b 1
)

REM ---- 3) 目录完整性检查 ----
if not exist "%ROOT%install_wizard.py" (
    powershell -NoProfile -Command "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.MessageBox]::Show('缺少 install_wizard.py，压缩包可能没解压完整，请重新解压。','OCS 小管家',[System.Windows.Forms.MessageBoxButtons]::OK,[System.Windows.Forms.MessageBoxIcon]::Warning)" >nul
    exit /b 1
)

REM ---- 4) 强制从安装向导第一页开始（即使已经安装过）----
start "" %PYW% "%ROOT%install_wizard.py" --wizard
exit /b 0
