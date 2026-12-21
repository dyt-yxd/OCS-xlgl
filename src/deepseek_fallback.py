# -*- coding: utf-8 -*-
"""DeepSeek 最后保险（可选模块）。

定位：只在前面所有免费手段都没有结论时才调用，平时一次都不碰——
  1) 两个智谱模型都失败（限流/空返回）；
  2) 两模型分歧、4 票投票没收敛、言溪也没给出结论。
题库命中、本地算出来、双模型一致这三条主路径永远不会走到这里，所以日常仍然零成本。

三个口径（重要）：
- 默认关闭：包根目录没有 deepseek_key.txt 就完全不启用，老用法一行不变。
- 关思考模式：DeepSeek 默认开 thinking，一道题会生成上千字推理链，又慢又贵；
  末端只剩 15 秒预算，必须显式 thinking=disabled。
- 连续失败熔断：key 无效/欠费/网络不通时，不让每道题都白等 15 秒。

费用：deepseek-flash（V4.1-Flash）空闲时段输入 1 元、输出 4 元每百万 tokens，
高峰（北京时间工作日 9-12、14-18）翻倍；单价写在 unit_price()，官方调价改这里。
"""
import datetime
import json
import os
import threading
import time
import urllib.error
import urllib.request

URL = "https://api.deepseek.com/chat/completions"
MODEL = os.environ.get("OCS_DEEPSEEK_MODEL", "deepseek-flash")
TIMEOUT = int(os.environ.get("OCS_DEEPSEEK_TIMEOUT", "15"))
FAIL_LIMIT = int(os.environ.get("OCS_DEEPSEEK_FAILS", "2"))
COOL_SECONDS = int(os.environ.get("OCS_DEEPSEEK_COOL", "1800"))

BASE = os.path.dirname(os.path.abspath(__file__))

try:
    import usage_stats          # 复用按天用量记账，费用按输入/输出分价
except Exception:
    usage_stats = None

_lock = threading.Lock()
_fails = 0
_cool_until = 0.0
_key_cache = None
_key_loaded = False


def _find_key():
    """凭证文件可以放包根目录，也可以放代码目录（与 zhipu_key.txt 同一套约定）。

    读取统一走 credentials：Windows 上是 DPAPI 密文时自动解密，旧明文照常兼容；
    credentials 不可用（极端缺文件）时才退回原明文读取，未配置仍返回 None。
    """
    for d in (BASE, os.path.dirname(BASE)):
        p = os.path.join(d, "deepseek_key.txt")
        if os.path.exists(p):
            try:
                import credentials as _cred
            except Exception:
                _cred = None
            if _cred is not None:
                try:
                    k = _cred.decrypt_read(p).strip()
                except Exception:
                    return None
            else:
                try:
                    with open(p, "r", encoding="utf-8-sig") as fh:
                        k = fh.read().strip()
                except Exception:
                    return None
            return k or None
    return None


def key():
    global _key_cache, _key_loaded
    with _lock:
        if not _key_loaded:
            _key_cache = _find_key()
            _key_loaded = True
        return _key_cache


def reload_key():
    """重新读 key 并清空熔断（改了 key 文件不用重启服务也能生效）。"""
    global _key_cache, _key_loaded, _fails, _cool_until
    with _lock:
        _key_cache = _find_key()
        _key_loaded = True
        _fails = 0
        _cool_until = 0.0
    return _key_cache


def enabled():
    return bool(key())


def state():
    """(状态, 冷却剩余秒, 连续失败数)，供检查脚本/日志使用。
    先触发 key 加载再进锁——不能锁内调 key()，threading.Lock 不可重入。"""
    k = key()
    with _lock:
        if _cool_until and time.time() < _cool_until:
            return "暂停", round(_cool_until - time.time()), _fails
        return ("就绪" if k else "未配置"), 0, _fails


def _is_peak(ts=None):
    """高峰时段：北京时间周一至周五 9:00-12:00、14:00-18:00（法定节假日按工作日算，误差很小）。"""
    t = datetime.datetime.now() if ts is None else ts
    if t.weekday() >= 5:
        return False
    m = t.hour * 60 + t.minute
    return (9 * 60 <= m < 12 * 60) or (14 * 60 <= m < 18 * 60)


def unit_price(ts=None):
    """返回 (输入元/百万 tokens, 输出元/百万 tokens)。"""
    if MODEL in ("deepseek-chat", "deepseek-reasoner"):
        # 旧 V3.2 档：输入 2 元、输出 3 元，不分时段
        return (2.0, 3.0)
    if MODEL == "deepseek-v4-pro":
        return (9.0, 27.0) if _is_peak(ts) else (4.5, 13.5)
    # deepseek-flash（V4.1-Flash-1017）
    return (2.0, 8.0) if _is_peak(ts) else (1.0, 4.0)


def estimate_cost(prompt, max_tokens, ts=None):
    """粗估一次调用的费用上限，用于日志/文档对照（按 1 token≈1.5 汉字折输入 token）。"""
    try:
        p_in = max(1, int(len(prompt) / 1.5) + 20)
        pit, pout = unit_price(ts)
        return round((p_in * pit + int(max_tokens) * pout) / 1e6, 6)
    except Exception:
        return 0.0


def _record(usage):
    if usage_stats is None:
        return
    try:
        p_in = int((usage or {}).get("prompt_tokens") or 0)
        p_out = int((usage or {}).get("completion_tokens") or 0)
        pit, pout = unit_price()
        cost = (p_in * pit + p_out * pout) / 1e6
        usage_stats.record_model(MODEL, usage, cost=cost)
    except Exception:
        pass


def _ok():
    global _fails, _cool_until
    with _lock:
        if _fails or _cool_until:
            print("[DeepSeek] 调用恢复正常")
        _fails = 0
        _cool_until = 0.0


def _fail(e):
    global _fails, _cool_until
    code = getattr(e, "code", None)
    with _lock:
        _fails += 1
        # 401/402/403 是 key 无效、余额不足、无权限：重试无意义，直接长冷却
        if code in (401, 402, 403) or _fails >= FAIL_LIMIT:
            _cool_until = time.time() + COOL_SECONDS
            _fails = 0
            print(f"[DeepSeek] 失败({e})，暂停 {COOL_SECONDS} 秒不再调用"
                  f"（改好 key/余额后重启服务或调用 reload_key 即可恢复）")
        else:
            print(f"[DeepSeek] 失败({e})，连续 {_fails} 次")
        # 把服务端的错误正文打出来，401/欠费一眼能看到原因
        if isinstance(e, urllib.error.HTTPError):
            try:
                print("[DeepSeek] 服务端返回:", e.read().decode("utf-8", "replace")[:300])
            except Exception:
                pass


def ask(prompt, timeout=None, max_tokens=800):
    """独立问一次 DeepSeek，返回原始文本；未配置/熔断中/任何失败返回 None。"""
    k = key()
    if not k:
        return None
    with _lock:
        if _cool_until and time.time() < _cool_until:
            return None
    body = {
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.01,
        "max_tokens": int(max_tokens),
        # 关键：默认 thinking=enabled，比关闭慢一个数量级、费用也高几倍
        "thinking": {"type": "disabled"},
    }
    t = TIMEOUT if timeout is None else timeout
    try:
        req = urllib.request.Request(
            URL, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + k},
            method="POST")
        with urllib.request.urlopen(req, timeout=t) as r:
            res = json.loads(r.read().decode("utf-8"))
        out = (res.get("choices") or [{}])[0].get("message", {}).get("content")
        if out is None or not str(out).strip():
            raise RuntimeError("DeepSeek 返回空内容")
        _record(res.get("usage"))
        _ok()
        return str(out).strip()
    except Exception as e:
        _fail(e)
        return None
