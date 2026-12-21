# -*- coding: utf-8 -*-
"""按天累计模型 token 用量与言溪调用次数，供面板实时展示。

- 只记“今天”，文件放在本目录 usage/YYYY-MM-DD.json
- 价格取自智谱公开定价（glm-4-flash 免费，flashx 0.1 元/百万 tokens），要改价直接改 PRICE
- 所有写入都吞异常，统计失败绝不影响答题主流程
"""
import datetime
import json
import os
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(HERE, "usage")
LOCK = threading.Lock()

PRICE = {
    "glm-4-flashx-250414": 0.1,
    "glm-4-flash-250414": 0.0,
}
DEFAULT_PRICE = 0.1
def _today():
    return datetime.date.today().isoformat()


def _path():
    os.makedirs(DIR, exist_ok=True)
    return os.path.join(DIR, _today() + ".json")


def _blank():
    return {"date": _today(), "models": {}, "yanxi": {"calls": 0}}


_READ_CACHE = {}


def _sig(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return _blank()
    if d.get("date") != _today():
        return _blank()
    return d


def _load_cached(path):
    sig = _sig(path)
    hit = _READ_CACHE.get(path)
    if hit is not None and hit[0] == sig:
        return hit[1]
    d = _load(path)
    _READ_CACHE[path] = (sig, d)
    if len(_READ_CACHE) > 64:
        _READ_CACHE.clear()
        _READ_CACHE[path] = (sig, d)
    return d


def _load_raw_cached(path):
    sig = _sig(path)
    hit = _READ_CACHE.get(path + "|raw")
    if hit is not None and hit[0] == sig:
        return hit[1]
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return None
    _READ_CACHE[path + "|raw"] = (sig, d)
    return d


def _save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    _READ_CACHE.pop(path, None)
    _READ_CACHE.pop(path + "|raw", None)


def record_model(model, usage, cost=None):
    """每次模型调用成功后调用；usage 是模型响应里的 usage 对象。
    cost 可选：调用方已按输入/输出分开单价算好的费用（DeepSeek 输入输出价差 4 倍，
    不能再用「总 token × 单一价格」口径）。传了就按实际值累加，不传仍走老口径。"""
    try:
        p_in = int((usage or {}).get("prompt_tokens") or 0)
        p_out = int((usage or {}).get("completion_tokens") or 0)
    except Exception:
        p_in = p_out = 0
    with LOCK:
        path = _path()
        d = _load(path)
        m = d["models"].setdefault(model, {"calls": 0, "in": 0, "out": 0})
        m["calls"] += 1
        m["in"] += p_in
        m["out"] += p_out
        if cost is not None:
            m["cost"] = round(float(m.get("cost") or 0.0) + float(cost), 6)
        _save(path, d)


def record_yanxi():
    with LOCK:
        path = _path()
        d = _load(path)
        d.setdefault("yanxi", {"calls": 0})["calls"] += 1
        _save(path, d)


def _entry_cost(name, v):
    """单个模型条目费用：优先用调用时算好的 cost（DeepSeek 输入/输出分价），
    老条目没有该字段则退回「总 token × 单一价格」。"""
    try:
        if v.get("cost") is not None:
            return float(v.get("cost") or 0.0)
        price = PRICE.get(name, DEFAULT_PRICE)
        return (int(v.get("in") or 0) + int(v.get("out") or 0)) * price / 1e6
    except Exception:
        return 0.0


def today_summary():
    d = _load_cached(_path())
    models = d.get("models") or {}
    tok_in = sum(int(v.get("in") or 0) for v in models.values())
    tok_out = sum(int(v.get("out") or 0) for v in models.values())
    calls = sum(int(v.get("calls") or 0) for v in models.values())
    cost = 0.0
    for name, v in models.items():
        cost += _entry_cost(name, v)
    return {
        "date": d.get("date"),
        "model_calls": calls,
        "tokens_in": tok_in,
        "tokens_out": tok_out,
        "tokens": tok_in + tok_out,
        "cost": round(cost, 4),
        "yanxi_calls": int((d.get("yanxi") or {}).get("calls") or 0),
    }


def cost_since(day_str):
    """累计 day_str（YYYY-MM-DD）当天及之后所有记账文件里的模型费用。
    按天粒度：同一天全部计入（记账上线时间晚于当日零点，误差不超过当天零星调用）。"""
    try:
        since = (day_str or "")[:10]
        if not since or not os.path.isdir(DIR):
            return 0.0
        total = 0.0
        for fn in sorted(os.listdir(DIR)):
            if not fn.endswith(".json"):
                continue
            day = fn[:-5]
            if day < since:
                continue
            d = _load_raw_cached(os.path.join(DIR, fn))
            if not isinstance(d, dict):
                continue
            for name, v in (d.get("models") or {}).items():
                total += _entry_cost(name, v)
        return round(total, 6)
    except Exception:
        return 0.0


def vendor_of(model):
    """按模型名判定厂商：glm-* 归智谱，deepseek* 归 DeepSeek，其余 other。"""
    m = (model or "").lower()
    if m.startswith("glm-") or m.startswith("zhipu"):
        return "zhipu"
    if m.startswith("deepseek"):
        return "deepseek"
    return "other"


VENDOR_LABEL = {"zhipu": "智谱", "deepseek": "DeepSeek", "other": "其他"}


def _blank_group(g):
    return {"vendor": g, "label": VENDOR_LABEL.get(g, g), "calls": 0,
            "in": 0, "out": 0, "tokens": 0, "cost": 0.0, "models": {}}


def vendor_summary():
    """今日按厂商分组：每个厂商的调用数、token、费用，及组内各模型明细。"""
    d = _load_cached(_path())
    groups = {}
    for name, v in (d.get("models") or {}).items():
        g = vendor_of(name)
        e = groups.setdefault(g, _blank_group(g))
        cin = int(v.get("in") or 0)
        cout = int(v.get("out") or 0)
        cc = _entry_cost(name, v)
        e["calls"] += int(v.get("calls") or 0)
        e["in"] += cin
        e["out"] += cout
        e["cost"] += cc
        e["models"][name] = {"calls": int(v.get("calls") or 0), "in": cin,
                             "out": cout, "cost": round(cc, 6)}
    for e in groups.values():
        e["cost"] = round(e["cost"], 6)
        e["tokens"] = e["in"] + e["out"]
    # 两个主厂商即使今天没调用也给空壳，前端不用判空
    for g in ("zhipu", "deepseek"):
        groups.setdefault(g, _blank_group(g))
    return {"date": d.get("date"), "groups": groups}


def vendor_cost_since(vendor, day_str):
    """指定厂商从 day_str（YYYY-MM-DD）当天起的累计费用，供分厂商余额推算。"""
    try:
        since = (day_str or "")[:10]
        if not since or not os.path.isdir(DIR):
            return 0.0
        total = 0.0
        for fn in sorted(os.listdir(DIR)):
            if not fn.endswith(".json"):
                continue
            day = fn[:-5]
            if day < since:
                continue
            d = _load_raw_cached(os.path.join(DIR, fn))
            if not isinstance(d, dict):
                continue
            for name, v in (d.get("models") or {}).items():
                if vendor_of(name) == vendor:
                    total += _entry_cost(name, v)
        return round(total, 6)
    except Exception:
        return 0.0
