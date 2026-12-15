# -*- coding: utf-8 -*-
"""弹性组件：题库熔断器 + 单题时间预算。

从 smart_relay 抽出。两者都是进程内、线程安全、不依赖网络的内聚组件，
独立成模块后可单独测试，也避免主流程文件继续膨胀。
"""
import os
import threading
import time

# ---------- 熔断器参数（环境变量可覆盖）----------
# 连续失败 BREAKER_FAIL_LIMIT 次后熔断 BREAKER_OPEN_SECONDS 秒，
# 期间不再发请求、直接走模型；到点进入半开，放行一次试探：成功恢复，失败重新熔断。
# HTTP 200 但没搜到题不算失败（服务本身正常），只有连不上/超时/5xx 才记账。
BREAKER_FAIL_LIMIT = int(os.environ.get("OCS_TIKU_BREAK_FAILS", "3"))
BREAKER_OPEN_SECONDS = int(os.environ.get("OCS_TIKU_BREAK_SECONDS", "60"))


def _notify_open(fails):
    """熔断打开时发一封旁路通知。notify 是可选模块，延迟导入 + 全吞异常：
    没配置、没装 apprise、发信失败都不许影响熔断器自己的状态机。"""
    try:
        import notify
        notify.breaker_open(fails=fails, seconds=BREAKER_OPEN_SECONDS)
    except Exception:
        pass


class TikuBreaker:
    """题库熔断器（closed → open → half-open → closed），进程内线程安全。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._fails = 0
        self._open_until = 0.0
        self._half_open = False

    def allow(self):
        """是否允许本次请求；熔断中返回 False，窗口结束时放行一次（半开试探）。"""
        with self._lock:
            now = time.time()
            if self._open_until:
                if now < self._open_until:
                    return False
                # 熔断窗口结束：进入半开，只放行这一次试探
                self._half_open = True
                self._open_until = 0.0
                return True
            return True

    def record_success(self):
        with self._lock:
            if self._half_open or self._fails:
                print("[熔断] 题库已恢复，恢复正常查询")
            self._fails = 0
            self._open_until = 0.0
            self._half_open = False

    def record_failure(self):
        with self._lock:
            self._fails += 1
            if self._half_open:
                # 半开试探仍失败：重新熔断
                self._half_open = False
                self._open_until = time.time() + BREAKER_OPEN_SECONDS
                print(f"[熔断] 试探仍失败，继续暂停 {BREAKER_OPEN_SECONDS} 秒")
                _notify_open(self._fails)
                return
            if self._fails >= BREAKER_FAIL_LIMIT:
                self._open_until = time.time() + BREAKER_OPEN_SECONDS
                print(f"[熔断] 题库连续失败 {self._fails} 次，暂停 {BREAKER_OPEN_SECONDS} 秒，"
                      "期间直接走模型")
                _notify_open(self._fails)

    def status(self):
        """供检查脚本/面板展示：(状态名, 剩余秒数, 连续失败数)。"""
        with self._lock:
            now = time.time()
            if self._open_until and now < self._open_until:
                return "熔断中", round(self._open_until - now, 1), self._fails
            if self._half_open:
                return "半开试探", 0.0, self._fails
            return "正常", 0.0, self._fails


tiku_breaker = TikuBreaker()

# ---------- 单题时间预算 ----------
# 一次模型调用可能因重试拖到数分钟，超过调用方 120 秒上限会被直接放弃。
# 给每道题硬预算，超了就按已有结果返回/快速失败，不让单题吃掉两分钟。
MODEL_BUDGET = 100
_BUDGET = threading.local()


def budget_start(seconds=None):
    _BUDGET.deadline = time.time() + (MODEL_BUDGET if seconds is None else seconds)


def budget_clear():
    _BUDGET.deadline = None


def budget_left():
    d = getattr(_BUDGET, "deadline", None)
    return None if d is None else d - time.time()
