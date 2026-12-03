# -*- coding: utf-8 -*-
"""规则外置加载器：把"确定性规则"从 smart_relay.py 里搬出来，改成读配置。

设计原则：
1. 配置坏了不能拖垮主流程 —— 读不到、解析失败、格式不对，一律回落到代码内置的默认表，
   只在 stderr 提示一行，答题照常走。
2. 支持热加载 —— 改 json 不用重启服务，下一次请求按 mtime 变化自动重读。
3. 只做"读 + 校验 + 转格式"，不含任何判题逻辑，判题仍在 smart_relay/uni_engine 里。
"""
import json
import os
import sys
import threading

_HERE = os.path.dirname(os.path.abspath(__file__))
RULES_DIR = os.path.join(_HERE, "规则")
SINGLE_FACT_FILE = os.path.join(RULES_DIR, "单选事实.json")

_lock = threading.Lock()
_cache = {"path": None, "mtime": None, "table": None}


def _warn(msg):
    try:
        sys.stderr.write("[规则] %s\n" % msg)
        sys.stderr.flush()
    except Exception:
        pass


def _norm_entry(entry):
    """把一条 json 规则转成 (关键词元组, 目标词)；不合法返回 None。"""
    if not isinstance(entry, dict):
        return None
    need = entry.get("需要题干含")
    target = entry.get("需要选项含")
    if not isinstance(need, list) or not need:
        return None
    if not all(isinstance(x, str) and x.strip() for x in need):
        return None
    if not isinstance(target, str) or not target.strip():
        return None
    return (tuple(x.strip() for x in need), target.strip())


def _load_file(path):
    """读文件并转成规则表；任何异常都返回 None（交给上层回落）。"""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        data = data.get("规则")
    if not isinstance(data, list):
        raise ValueError("顶层既不是数组也没有 规则 字段")
    table, bad = [], 0
    for entry in data:
        item = _norm_entry(entry)
        if item is None:
            bad += 1
            continue
        table.append(item)
    if bad:
        _warn("单选事实.json 有 %d 条格式不对，已跳过" % bad)
    if not table:
        raise ValueError("没有一条可用规则")
    return table


def single_fact_table(default):
    """返回单选事实表。配置可用就用配置，否则用 default（代码内置表）。

    用 mtime 判断是否重读，改完 json 保存即生效，无需重启。
    """
    path = SINGLE_FACT_FILE
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        # 文件不在：用默认表，且只在第一次提示，避免每个请求都刷日志
        if _cache["path"] != "missing":
            _warn("未找到 %s，使用内置默认规则表" % path)
            _cache["path"] = "missing"
        return default

    with _lock:
        if _cache["path"] == path and _cache["mtime"] == mtime and _cache["table"]:
            return _cache["table"]
        try:
            table = _load_file(path)
        except Exception as e:
            # 配置坏了：保留上一份可用表（有的话），否则用默认表
            _warn("单选事实.json 加载失败（%s），%s"
                  % (e, "沿用上一份" if (_cache["table"] and _cache["path"] == path) else "使用内置默认规则表"))
            _cache["mtime"] = mtime  # 记住坏文件的 mtime，别每次请求重复报错
            if _cache["path"] == path and _cache["table"]:
                return _cache["table"]
            _cache["path"] = path
            _cache["table"] = default
            return default
        _cache.update({"path": path, "mtime": mtime, "table": table})
        # 加载成功不打印：这条 stderr 会被"一键回归"之类把 stdout+stderr 拼起来解析的
        # 脚本当成正文（曾被误判成 1 道错题）。只有回落/跳过才需要出声。
        return table
