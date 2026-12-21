# -*- coding: utf-8 -*-
"""定时同步智谱真实现金余额到 zhipu_balance.txt。

- 用系统 Edge 的持久用户目录（.zhipu_profile）保存登录态，登录一次长期复用
- 登录态过期：headless 本次跳过并返回码 2；有头模式等你手动登录
- 已登录：打开财务总览页读取“现金余额”，写回 zhipu_balance.txt
  （三行：余额 / 读取时间 / 读取那一刻今天已经花掉的模型费用快照）
- 第三行快照是关键：余额本身已经扣过当天花费，面板再按“今天累计”扣一遍就会重复，
  用“当前累计 − 快照”才能只扣基准时间之后的钱
- 用法：
    python balance_sync.py              有头模式，首次登录 / 调试
    python balance_sync.py --headless   定时任务用，不弹窗
"""
import argparse
import datetime
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    import usage_stats
except Exception:
    usage_stats = None
PROFILE = os.path.join(HERE, ".zhipu_profile")
OUT = os.path.join(HERE, "zhipu_balance.txt")
FIN_URL = "https://open.bigmodel.cn/finance-center/finance/overview"
AMOUNT_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*元")


def _is_login(page):
    return "/login" in page.url or page.locator("input[type=password]").count() > 0


def _close_popups(page):
    page.keyboard.press("Escape")
    for btn in page.locator("[class*=close], [aria-label*=关闭]").all()[:6]:
        try:
            if btn.is_visible():
                btn.click(timeout=1500)
                page.wait_for_timeout(400)
        except Exception:
            pass


def _extract_cash(page):
    """定位“现金余额”卡片，取其中金额；失败再用整页正则兜底。"""
    try:
        tag = page.locator("text=现金余额").first
        container = tag.locator("xpath=ancestor::*[div][1]")
        m = AMOUNT_RE.search(container.inner_text(timeout=3000))
        if m:
            return float(m.group(1))
    except Exception:
        pass
    m = re.search(r"现金余额[\s\S]{0,40}?([0-9]+(?:\.[0-9]+)?)\s*元",
                  page.inner_text("body"))
    return float(m.group(1)) if m else None


def run(headless):
    # playwright 只用于抓余额，是可选依赖：没装不影响主服务，其余功能照常启动。
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        print("缺少可选依赖 playwright，余额同步已跳过。"
              "需要时安装：py -3.11 -m pip install playwright（并准备 msedge）")
        print("原因：%s: %s" % (type(e).__name__, e))
        return 4
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            PROFILE, channel="msedge", headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
            viewport={"width": 1360, "height": 950},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(FIN_URL, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(3000)
        if _is_login(page):
            if headless:
                print("登录态已过期，本次跳过。请先有头模式登录：python balance_sync.py")
                ctx.close()
                return 2
            print("请在打开的窗口完成登录，脚本自动继续……")
            for _ in range(150):
                page.wait_for_timeout(2000)
                if not _is_login(page):
                    break
            page.goto(FIN_URL, wait_until="networkidle")
            page.wait_for_timeout(3000)
        _close_popups(page)
        page.wait_for_timeout(1500)
        amount = _extract_cash(page)
        ctx.close()
        if amount is None:
            print("未能解析现金余额，URL=", page.url)
            return 3
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        # 记下这一刻今天已经花掉多少钱：余额是从智谱财务页读的真值、已含这笔，
        # 面板推算时只扣“之后新增”的部分，避免同一天被扣两次
        cost_now = 0.0
        if usage_stats is not None:
            try:
                # 本文件是智谱余额，快照只存“智谱厂商”今日已花，
                # 与面板 vendor_cost_since('zhipu') 同口径，不再混入 DeepSeek
                _grp = (usage_stats.vendor_summary() or {}).get("groups") or {}
                cost_now = float(_grp.get("zhipu", {}).get("cost") or 0.0)
            except Exception:
                cost_now = 0.0
        tmp = OUT + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("%s\n%s\n%.6f\n" % (amount, now, cost_now))
        os.replace(tmp, OUT)
        print("已同步现金余额 %s 元，时间 %s，当时今日已花 %.4f 元（快照）"
              % (amount, now, cost_now))
        return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--headless", action="store_true")
    args = ap.parse_args()
    sys.exit(run(args.headless))
