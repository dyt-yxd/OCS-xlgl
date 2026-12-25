#!/usr/bin/env bash
# OCS 小管家 · macOS 安装向导入口：强制从安装向导第一页开始
cd "$(dirname "$0")" || exit 1
[ -f install_wizard.py ] || cd ..

if command -v python3 >/dev/null 2>&1; then
    python3 install_wizard.py --wizard
    rc=$?
    if [ $rc -ne 0 ]; then
        echo
        echo "[安装向导失败] 退出码 $rc"
        echo "常见原因："
        echo "  1) 缺少 Python 依赖 → 终端执行 python3 -m pip install -r src/requirements.txt 看报错"
        echo "  2) 端口 8765/8770/8060 被占用 → 先在控制台里点「停止」或关闭已打开的小管家窗口，再重试"
        echo "  3) 系统 Python 低于 3.8 → 装 python.org 版本后重试"
        read -n 1 -s -r -p "按任意键关闭窗口"
    fi
    exit $rc
fi

osascript -e 'display dialog "安装向导需要 Python 3.8 以上版本。点「好」打开下载页，安装完成后重新双击本文件。" buttons {"好"} default button 1 with icon caution' >/dev/null 2>&1
open "https://www.python.org/downloads/"
