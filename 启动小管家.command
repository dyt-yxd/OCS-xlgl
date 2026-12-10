#!/usr/bin/env bash
# OCS 小管家 · macOS 启动入口：直接进入控制台并自动拉起服务，不弹安装向导
cd "$(dirname "$0")" || exit 1

if command -v python3 >/dev/null 2>&1; then
    exec python3 install_wizard.py --console
fi

osascript -e 'display dialog "OCS 小管家需要 Python 3.8 以上版本。点「好」打开下载页，安装完成后重新双击本文件。" buttons {"好"} default button 1 with icon caution' >/dev/null 2>&1
open "https://www.python.org/downloads/"
