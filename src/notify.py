# -*- coding: utf-8 -*-
"""旁路运维通知（#283）：Apprise 发邮件，独立模块，答题链路只在旁路通知处懒加载调用它。

设计约束（按工单）：
  - 发送在独立线程，异常全吞，硬超时 <= 10s：通知慢/挂掉都不许拖累答题。
  - 同类事件 10 分钟内只发一次（进程内 dict + 时间戳），防熔断时刷屏。
  - 配置放 答题系统/notify_config.json（.gitignore 已忽略，打包脚本也不收这个文件名）。
  - apprise 是**可选依赖**：没装也能 import 本模块，只是发送时报"缺依赖"并返回 failed。
  - 退出前调用 `shutdown(timeout)`：停止哨兵排到队尾，有限等待已入队通知发完。

配置样例（notify_config.json）：
    {
      "url": "mailtos://QQ号:授权码@smtp.qq.com?to=QQ号@qq.com&from=QQ号%40qq.com",
      "triggers": {"pool_exhausted": true, "breaker_open": true,
                   "balance_low": true, "batch_done": true},
      "dedup_sec": 600,
      "timeout": 10,
      "balance_threshold": 10
    }

  QQ 邮箱的样例必须带 from=：QQ 的 SMTP 要求信封发件地址等于登录账号，apprise 不给
  from 时默认拼成 账号@smtp.qq.com，会被拒并报 501 Mail from address must be same as
  authorization user。URL 里的 @ 写成 %40，即 from=QQ号%40qq.com（to= 也要写全收件人地址）。

用法：
    py -3.11 答题系统/notify.py --test                  # 读配置发一封测试邮件
    py -3.11 答题系统/notify.py --test --url mailtos://...# 临时覆盖 URL
    py -3.11 答题系统/notify.py --test --sync           # 同步发送，直接看返回值

测试与 git 钩子禁发信：设环境变量 OCS_NOTIFY_DISABLE=1 后，notify() 入口直接返回
"skipped"（计入 skipped，记一条 debug 日志），不发信也不碰 SMTP / apprise。未设该变量
时行为不变；测试夹具、pre-commit 钩子（guard_variant_check.py 等）在调用 python 前
统一设置它，防止跑测试/提交时真的发出告警邮件或改动 notify_state.json。
"""
import argparse
import json
import logging
import os
import queue
import threading
import time

MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get("OCS_NOTIFY_CONFIG") or os.path.join(MODULE_DIR, "notify_config.json")

DEFAULT_TIMEOUT = 10          # 硬超时上限（工单要求 <=10s）
DEFAULT_DEDUP_SEC = 600       # 同类事件 10 分钟内只发一次
DEFAULT_BALANCE = 10.0        # 余额阈值（元），低于它告警
DISABLE_ENV = "OCS_NOTIFY_DISABLE"   # 设 1/true 等：测试/钩子模式下禁发信

# 事件 -> (中文名, 主题标签)。主题固定带标签，收到 4 封时一眼能分辨是哪类事件。
EVENTS = {
    "pool_exhausted": ("题池耗尽", "[题池]"),
    "breaker_open": ("连续超时熔断", "[熔断]"),
    "balance_low": ("余额低于阈值", "[余额]"),
    "batch_done": ("批跑完成", "[批跑]"),
}

_LOCK = threading.Lock()
_LAST = {}                    # {事件名: 上次发送的 monotonic 时间}
_STATS = {"sent": 0, "failed": 0, "skipped": 0, "deduped": 0,
          "queued": 0, "dropped": 0}
_QUEUE_MAX = int(os.environ.get("OCS_NOTIFY_QUEUE_MAX", "200") or "200")
_QUEUE_MAX = max(1, _QUEUE_MAX)
_QUEUE = queue.Queue(maxsize=_QUEUE_MAX)
_STOP_SENTINEL = object()
_WORKER_LOCK = threading.Lock()
_WORKER = None

log = logging.getLogger("ocs.notify")
if not log.handlers:            # 库被 import 时不要把日志丢进 root logger
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("[通知] %(levelname)s %(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)
    log.propagate = False


def load_config(path=None):
    """读配置；文件不存在/坏掉都返回 {}，绝不抛。"""
    path = path or CONFIG_PATH
    try:
        with open(path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        return cfg if isinstance(cfg, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:      # 坏 json、权限问题等
        log.warning("配置读取失败，按未配置处理: %s", e)
        return {}


def _resolve_url(url=None, cfg=None):
    return (url or os.environ.get("OCS_NOTIFY_URL")
            or (cfg or {}).get("url") or "").strip()


def _send_blocking(url, title, body, timeout=DEFAULT_TIMEOUT):
    """真正发信。返回 True/False，任何异常都不外抛。"""
    try:
        import apprise             # 懒加载：没装 apprise 时模块照样能 import
    except Exception as e:
        log.error("未安装 apprise，通知跳过: %s", e)
        return False
    try:
        ap = apprise.Apprise()
        if not ap.add(url):
            log.error("通知 URL 不被 apprise 接受（格式或凭据问题）: %s", url.split("@")[-1])
            return False
        ok = ap.notify(title=title, body=body, timeout=timeout)
        return bool(ok)
    except Exception as e:         # 网络、DNS、授权码错、SMTP 拒绝…… 全吞
        log.error("通知发送失败: %s: %s", type(e).__name__, e)
        return False


def _send_one(url, title, body, timeout, event, dedup=True):
    """发送单条通知并记账；供单个后台 worker 调用，异常全部吞掉。"""
    try:
        ok = _send_blocking(url, title, body, timeout)
    except BaseException as e:      # 兜底：连 _send_blocking 自己炸了也不许带崩线程
        log.error("通知异常已吞: %s: %s", type(e).__name__, e)
        ok = False
    with _LOCK:
        _STATS["sent" if ok else "failed"] += 1
        if ok and dedup:
            _LAST[event] = time.monotonic()
    if ok:
        log.info("已发送 %s", event or title)
    else:
        log.warning("发送失败（不影响主链路） %s", event or title)
    return ok


def _worker():
    """单个后台 worker：串行消费有界队列，避免每个事件新建一个 daemon 线程。"""
    while True:
        item = _QUEUE.get()
        try:
            if item is _STOP_SENTINEL:
                break
            _send_one(*item)
        except BaseException as e:
            log.error("通知队列异常已吞: %s: %s", type(e).__name__, e)
            with _LOCK:
                _STATS["failed"] += 1
        finally:
            _QUEUE.task_done()


def _ensure_worker():
    global _WORKER
    with _WORKER_LOCK:
        if _WORKER is None or not _WORKER.is_alive():
            _WORKER = threading.Thread(target=_worker, name="ocs-notify", daemon=True)
            _WORKER.start()


def wait_idle(timeout=3.0):
    """测试/诊断用：等待队列中的通知处理完，返回是否已清空。"""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while _QUEUE.unfinished_tasks:
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def queue_depth():
    return _QUEUE.qsize()


def shutdown(timeout=2.0):
    """有限等待：把停止哨兵排到队尾，排空前面的通知后让 worker 退出。

    返回 True 表示 worker 已在时限内退出；False 表示仍有发送在途（进程退出时
    只能丢弃剩余任务）。timeout 是总预算，不是每条通知的等待时间。
    """
    deadline = time.monotonic() + max(0.0, float(timeout))
    with _WORKER_LOCK:
        worker = _WORKER
    if worker is not None and worker.is_alive():
        try:
            _QUEUE.put(_STOP_SENTINEL, timeout=max(0.0, deadline - time.monotonic()))
        except queue.Full:
            pass
        worker.join(timeout=max(0.0, deadline - time.monotonic()))
    return not (worker is not None and worker.is_alive())


def _is_disabled():
    """OCS_NOTIFY_DISABLE=1/true/yes/on 时为 True（测试与 git 钩子禁发信）。"""
    return os.environ.get(DISABLE_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def notify(event, subject=None, body="", url=None, dedup=True, blocking=False,
           cfg=None, timeout=None):
    """发一条通知，返回明确的发送状态：

    "sent" / "queued" / "failed" / "skipped" / "deduped"。
    异步路径立即返回 "queued"（是否真正发出由后台线程记账）；同步路径返回 "sent"/"failed"。
    去重时间戳只在发送成功后写入：失败后同一事件可立即重试，成功后窗口内才去重。
    """
    cfg = cfg if cfg is not None else load_config()
    if _is_disabled():
        with _LOCK:
            _STATS["skipped"] += 1
        log.debug("%s 已设置，跳过通知 %s", DISABLE_ENV, event)
        return "skipped"
    if not cfg.get("triggers", {}).get(event, True):
        with _LOCK:
            _STATS["skipped"] += 1
        return "skipped"
    resolved = _resolve_url(url, cfg)
    if not resolved:
        with _LOCK:
            _STATS["skipped"] += 1
        log.debug("未配置通知 URL，跳过 %s", event)
        return "skipped"
    now = time.monotonic()
    gap = float(cfg.get("dedup_sec") or DEFAULT_DEDUP_SEC)
    if dedup:
        with _LOCK:
            last = _LAST.get(event)
            if last is not None and now - last < gap:
                _STATS["deduped"] += 1
                log.info("同类事件 %s 在 %.0fs 内已发过，跳过", event, gap)
                return "deduped"
    tag = EVENTS.get(event, ("", ""))[1]
    name = subject or EVENTS.get(event, (event, ""))[0]
    title = ("%s %s" % (tag, name)).strip()
    to = float(timeout or cfg.get("timeout") or DEFAULT_TIMEOUT)
    to = min(to, DEFAULT_TIMEOUT)             # 工单硬上限：绝不超过 10s
    if blocking:
        try:
            ok = _send_blocking(resolved, title, body, to)
        except BaseException as e:  # 同步路径同样不许外抛
            log.error("通知异常已吞: %s: %s", type(e).__name__, e)
            ok = False
        with _LOCK:
            _STATS["sent" if ok else "failed"] += 1
            if ok and dedup:
                _LAST[event] = time.monotonic()
        return "sent" if ok else "failed"
    _ensure_worker()
    try:
        _QUEUE.put_nowait((resolved, title, body, to, event, dedup))
    except queue.Full:
        with _LOCK:
            _STATS["dropped"] += 1
            _STATS["failed"] += 1
        log.warning("通知队列已满（上限 %d），丢弃 %s", _QUEUE_MAX, event or title)
        return "failed"
    with _LOCK:
        _STATS["queued"] += 1
    return "queued"


# ---------------- 四个触发点的语义包装 ----------------
def pool_exhausted(pool_name="题池", remain=0, **kw):
    return notify("pool_exhausted", body="%s 已耗尽（剩余 %s），后续题目将全部走模型兜底。"
                  % (pool_name, remain), **kw)


def breaker_open(fails=0, seconds=0, **kw):
    return notify("breaker_open", body="题库接口连续失败 %s 次，熔断 %s 秒，期间全部走模型兜底。"
                  % (fails, seconds), **kw)


def balance_low(balance=None, threshold=None, **kw):
    cfg = kw.pop("cfg", None) or load_config()
    thr = threshold if threshold is not None else cfg.get("balance_threshold", DEFAULT_BALANCE)
    return notify("balance_low", body="账户余额 %s 元，已低于阈值 %s 元，注意充值。"
                  % (balance, thr), cfg=cfg, **kw)


def batch_done(total=0, ok=0, seconds=0.0, **kw):
    rate = (100.0 * ok / total) if total else 0.0
    return notify("batch_done", body="批跑完成：%d 题，正确 %d 条（%.1f%%），耗时 %.1fs。"
                  % (total, ok, rate, seconds), **kw)


def stats():
    with _LOCK:
        d = dict(_STATS)
        d["queue_depth"] = _QUEUE.qsize()
        d["queue_max"] = _QUEUE_MAX
        return d


def reset_dedup():
    """测试用：清空去重表与统计。"""
    with _LOCK:
        _LAST.clear()
        for k in _STATS:
            _STATS[k] = 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="OCS 旁路通知：发一封测试邮件")
    ap.add_argument("--test", action="store_true", help="发一封测试邮件")
    ap.add_argument("--url", default=None, help="临时覆盖配置里的 URL")
    ap.add_argument("--event", default="batch_done", choices=sorted(EVENTS), help="模拟哪个事件")
    ap.add_argument("--subject", default=None)
    ap.add_argument("--body", default="这是一封 OCS 小管家的测试通知。")
    ap.add_argument("--sync", action="store_true", help="同步发送并打印结果（默认异步）")
    ap.add_argument("--config", default=None, help="指定配置文件路径")
    a = ap.parse_args(argv)
    if not a.test:
        ap.print_help()
        return 2
    cfg = load_config(a.config)
    url = _resolve_url(a.url, cfg)
    if not url:
        print("未配置通知 URL：在 %s 写 url，或用 --url 传 mailtos://..." % CONFIG_PATH)
        return 1
    status = notify(a.event, subject=a.subject, body=a.body, url=url, dedup=False,
                    blocking=True, cfg=cfg)
    if _is_disabled() or status == "skipped":
        print("已禁用（%s），未发送 → %s" % (DISABLE_ENV, url.split("@")[-1]))
        return 1
    print("发送%s → %s" % ("成功" if status == "sent" else "失败", url.split("@")[-1]))
    return 0 if status == "sent" else 1


if __name__ == "__main__":
    raise SystemExit(main())