# -*- coding: utf-8 -*-
"""累计作答持久计数器：解决日志轮转后“累计作答”变少的问题。

背景：面板“累计作答”原本是数 debug 日志里还在的块，日志超上限滚成 .1、
更早的删除后，老记录丢失，总数会变小、不单调。

做法：
- 每个实例（按日志前缀）一个计数文件，两个进程各写各的，避免跨进程竞争
- 首次创建时以当前日志（含 .1）里还在的作答块数为基线，之后每成功作答一次 +1
- 线程锁 + tmp 原子替换，重启/轮转都不丢，只增不减
- 所有异常吞掉，计数失败绝不影响答题主流程

另外单独记“今日”计数（2026-11-28 补）：面板“今日作答”原来也是数日志块，
8MB 日志两分钟就轮转一次，数字会在 3 万~6 万之间来回跳。现在同一个计数文件里
多存 day / day_total：同一天内只增不减，跨过零点换日期时才从当天日志块数重新起算。

再按分钟记“近一小时”（同日补）：“近一小时”和分时柱同样数日志块，轮转后只剩最近
两分钟的量。现在文件里多存 min（最近 90 分钟每分钟的作答数），近一小时由它汇总，
日志轮转不再影响；首次加载时用当天日志里还在的分钟数做种子。
"""
import json
import os
import re
import threading
import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
_LOCK = threading.Lock()
_KEEP_MIN = 90          # 只留最近 90 分钟的分钟桶，够 60 分钟窗口 + 一点余量

# 每个作答块恰好一行“时间 YYYY-MM-DD HH:MM:SS ...”；错误块是“[错误]”开头，不会误计
_RE_TIME = re.compile(r"^时间 (\d{4}-\d\d-\d\d)", re.M)
_RE_MIN = re.compile(r"^时间 (\d{4}-\d\d-\d\d \d\d:\d\d)", re.M)
_RE_SRC = re.compile(r"采用答案\(([^)]+)\)")


def _counter_path(log_prefix):
    return os.path.join(HERE, "answer_count_%s.json" % log_prefix)


def _debug_paths(log_prefix):
    base = os.path.join(HERE, log_prefix + "_debug.log")
    return [base + ".1", base]


def _baseline(log_prefix):
    n = 0
    for p in _debug_paths(log_prefix):
        try:
            with open(p, encoding="utf-8", errors="ignore") as f:
                n += len(_RE_TIME.findall(f.read()))
        except Exception:
            pass
    return n


def _baseline_today(log_prefix):
    """当天日志里还剩多少作答块（跨零点、首次初始化、面板兜底都用它）。"""
    today = datetime.date.today().isoformat()
    n = 0
    for p in _debug_paths(log_prefix):
        try:
            with open(p, encoding="utf-8", errors="ignore") as f:
                n += sum(1 for d in _RE_TIME.findall(f.read()) if d == today)
        except Exception:
            pass
    return n


def _labels_from_logs(log_prefix):
    """当天日志里还留着的作答，按“来源标签原文”计数（给 day_src 播种/面板兜底用）。
    这里不做来源归类，原样保留中文标签，归类逻辑交给面板的 bucket，避免两处各写一份。"""
    today = datetime.date.today().isoformat()
    out = {}
    for p in _debug_paths(log_prefix):
        try:
            with open(p, encoding="utf-8", errors="ignore") as f:
                for block in f.read().split("时间 "):
                    if block.startswith(today):
                        m = _RE_SRC.search(block)
                        if m:
                            lab = m.group(1).strip()
                            out[lab] = out.get(lab, 0) + 1
        except Exception:
            pass
    return out


_READ_CACHE = {}


def _sig(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _load_for_read(path, log_prefix):
    sig = _sig(path)
    hit = _READ_CACHE.get(path)
    if hit is not None and hit[0] == sig:
        return hit[1]
    d = _load_or_init(path, log_prefix)
    _READ_CACHE[path] = (sig, d)
    if len(_READ_CACHE) > 16:
        _READ_CACHE.clear()
        _READ_CACHE[path] = (sig, d)
    return d


def _load_or_init(path, log_prefix):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("total"), int):
            return d
    except Exception:
        pass
    # 首次：用当前日志块数做基线，从此独立累加，不再依赖日志
    return {"total": _baseline(log_prefix)}


def _minutes_from_logs(log_prefix, keep=_KEEP_MIN):
    """从日志里数最近 keep 分钟每分钟的作答块（只用于首次给分钟桶播种/面板兜底）。"""
    now = datetime.datetime.now().replace(second=0, microsecond=0)
    edge = (now - datetime.timedelta(minutes=keep)).strftime("%Y-%m-%d %H:%M")
    out = {}
    for p in _debug_paths(log_prefix):
        try:
            with open(p, encoding="utf-8", errors="ignore") as f:
                for k in _RE_MIN.findall(f.read()):
                    if k >= edge:          # 定长 "YYYY-MM-DD HH:MM"，字典序即时间序
                        out[k] = out.get(k, 0) + 1
        except Exception:
            pass
    return out


def _prune_minutes(minutes):
    """只留最近 keep 分钟，按分钟串直接比较（同格式定长，字典序即时间序）。"""
    if not isinstance(minutes, dict):
        return {}
    now = datetime.datetime.now().replace(second=0, microsecond=0)
    edge = (now - datetime.timedelta(minutes=_KEEP_MIN)).strftime("%Y-%m-%d %H:%M")
    return {k: int(v) for k, v in minutes.items()
            if isinstance(k, str) and k >= edge and isinstance(v, (int, float))}


def bump(log_prefix, src=None):
    """成功作答一次，累计 +1 并落盘。须在写本次 debug 块之前调用，
    保证首次初始化的基线不含当前这题。src 是本次作答的来源标签原文，
    传了就同时记“今日按来源”计数，让面板的来源构成和今日总数同口径。"""
    try:
        now = datetime.datetime.now()
        today = now.date().isoformat()
        key = now.strftime("%Y-%m-%d %H:%M")
        with _LOCK:
            path = _counter_path(log_prefix)
            d = _load_or_init(path, log_prefix)
            d["total"] = int(d["total"]) + 1
            # 跨零点（或首次加载这一天）时，今日计数从当天日志块数重新起算；
            # 同一天内直接 +1，只增不减，不再受日志轮转影响
            if d.get("day") != today or not isinstance(d.get("day_total"), int):
                d["day"] = today
                d["day_total"] = _baseline_today(log_prefix)
            d["day_total"] = int(d["day_total"]) + 1
            # 今日按来源：换天/首次用当天日志里还在的来源播种，之后逐题 +1
            if src:
                if d.get("day_src_day") != today or not isinstance(d.get("day_src"), dict):
                    d["day_src_day"] = today
                    d["day_src"] = _labels_from_logs(log_prefix)
                d["day_src"][src] = int(d["day_src"].get(src, 0)) + 1
            # 分钟桶：首次（或换天）用日志里还在的分钟数播种，之后逐题 +1
            minutes = d.get("min")
            if not isinstance(minutes, dict) or d.get("min_day") != today:
                minutes = _minutes_from_logs(log_prefix)
                d["min_day"] = today
            minutes = _prune_minutes(minutes)
            minutes[key] = minutes.get(key, 0) + 1
            d["min"] = minutes
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(tmp, path)
            _READ_CACHE.pop(path, None)
    except Exception:
        pass


def read_total(log_prefix):
    try:
        with _LOCK:
            path = _counter_path(log_prefix)
            return int(_load_for_read(path, log_prefix)["total"])
    except Exception:
        return 0


def read_day(log_prefix):
    """今日作答数：同一天内取持久值（只增不减）；换天或文件里还没有今日字段时，
    退化为数当天日志块（只读，不写盘），保证零点后不会把昨天的数带过来。"""
    try:
        today = datetime.date.today().isoformat()
        with _LOCK:
            path = _counter_path(log_prefix)
            d = _load_for_read(path, log_prefix)
            if d.get("day") == today and isinstance(d.get("day_total"), int):
                return max(0, int(d["day_total"]))
        return _baseline_today(log_prefix)
    except Exception:
        return 0


def read_day_src(log_prefix):
    """今日按来源标签原文的计数 {"标签": 道数}。文件里有今天的就用持久值；
    否则退化为数当天日志里还在的来源（只读），不写盘。"""
    try:
        today = datetime.date.today().isoformat()
        with _LOCK:
            d = _load_for_read(_counter_path(log_prefix), log_prefix)
            if d.get("day_src_day") == today and isinstance(d.get("day_src"), dict):
                return dict(d["day_src"])
        return _labels_from_logs(log_prefix)
    except Exception:
        return {}


def read_minutes(log_prefix):
    """最近 90 分钟的分钟桶 {"YYYY-MM-DD HH:MM": 次数}，用于算“近一小时”和分时柱。
    文件里有（且是今天的）就用持久值；否则退化为数当天日志里还在的分钟（只读）。"""
    try:
        today = datetime.date.today().isoformat()
        with _LOCK:
            d = _load_for_read(_counter_path(log_prefix), log_prefix)
            if d.get("min_day") == today and isinstance(d.get("min"), dict) and d["min"]:
                return _prune_minutes(d["min"])
        return _minutes_from_logs(log_prefix)
    except Exception:
        return {}
