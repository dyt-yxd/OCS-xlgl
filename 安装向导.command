#!/usr/bin/env bash
# OCS 小管家 · macOS 安装向导入口：强制从安装向导第一页开始
cd "$(dirname "$0")" || exit 1

if command -v python3 >/dev/null 2>&1; then
    exec python3 install_wizard.py --wizard
fi

osascript -e 'display dialog "安装向导需要 Python 3.8 以上版本。点「好」打开下载页，安装完成后重新双击本文件。" buttons {"好"} default button 1 with icon caution' >/dev/null 2>&1
open "https://www.python.org/downloads/"
