# -*- coding: utf-8 -*-
"""按题干回查阅读原文（只读，本地题库）。

为什么要它：插件只把「题干 + 选项」POST 过来，阅读题的原文根本不进 content，
模型只能凭问句猜（实测双模型一致答错）。这里用本地题库把原文找回来补进请求。

三道闸全过才返回原文，任何一道不过一律返回 None（宁可不补，也不补错）：
  a) 题干归一化后全等 —— 直接复用 answer_memory.clean_text，不另写一套归一化
  b) 选项集完全一致   —— 同样归一化后排序后逐个比较（不是"有交集"）
  c) 原文唯一         —— 同一题干对应多段不同原文时放弃

数据源（首次调用时载入一次，之后只查内存；缺文件就当空表，功能自然关闭）：
  1) 包内 passage_index.json   随包发行的原文索引（干净装机唯一可用的一份）
  2) 题库/tikuAdapter/tiku.db  tiku.question 里嵌着原文（"阅读下面短文…问题:<题干>"）
  3) 测试/OCS大批量测试/学科题库/_全科_全部.jsonl   text 字段（开发机才有）
三者按 1→2→3 载入并合并去重：同一题干出现两段不同原文时，闸 c 会一律放弃。
"""
import json
import os
import re
import sqlite3
import threading

from answer_memory import clean_text

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)

_PASSAGE_INDEX = os.path.join(BASE, "passage_index.json")
_TIKU_DB = os.path.join(ROOT, "题库", "tikuAdapter", "tiku.db")
_JSONL = os.path.join(ROOT, "测试", "OCS大批量测试", "学科题库", "_全科_全部.jsonl")

_READ_EN = re.compile(r"(?i)\b(passage|paragraph|the author|the text|the article)\b")
_READ_CN = re.compile(r"阅读下面短文|阅读理解|短文|文章")

_INDEX = {}          # 归一化题干 -> [{"opts": tuple, "passage": str, "src": str}]
_LOADED = False
_LOCK = threading.Lock()
_STATS = {"pkg": 0, "jsonl": 0, "tiku": 0, "passages": 0, "skipped": 0}


def _split_passage(q):
    """从"阅读下面短文…<原文>…问题：<题干>"里切出 (原文, 题干)；切不出返回 (None, None)"""
    if not q or "阅读下面短文" not in q:
        return None, None
    i = q.find("阅读下面短文")
    rest = q[i:]
    j = rest.find("\n\n")
    if j < 0:
        # 有些源只用单个换行分隔，退一步按"然后回答问题"定位
        j = rest.find("回答问题")
        if j < 0:
            return None, None
        rest = rest[j:]
        j = rest.find("\n")
        if j < 0:
            return None, None
    body = rest[j:].lstrip("\n")
    m = re.search(r"问题\s*[:：]", body)
    if not m:
        return None, None
    passage = body[:m.start()].strip()
    stem = body[m.end():].strip()
    stem = re.split(r"\n\s*[A-H][.、]", stem)[0].strip()
    if len(passage) < 200 or not stem:
        return None, None
    return passage, stem


def _add(stem, opts, passage, src):
    if not stem or not opts or not passage:
        return
    c_stem = clean_text(stem)
    c_opts = tuple(sorted(clean_text(o) for o in opts))
    if not c_stem or not c_opts:
        return
    _INDEX.setdefault(c_stem, []).append({"opts": c_opts, "passage": passage, "src": src})
    _STATS["passages"] += 1


def _load_package():
    """读随包的 passage_index.json（干净装机上唯一的数据源）；缺失/损坏就跳过，不抛错"""
    if not os.path.isfile(_PASSAGE_INDEX):
        return
    try:
        with open(_PASSAGE_INDEX, "r", encoding="utf-8") as f:
            doc = json.load(f)
        items = doc.get("items") or []
    except Exception:
        _STATS["skipped"] += 1
        return
    for it in items:
        if not isinstance(it, dict):
            continue
        _add(it.get("stem"), it.get("opts") or [], it.get("passage") or "", "pkg")
        _STATS["pkg"] += 1


def _load_jsonl():
    if not os.path.exists(_JSONL):
        return
    for line in open(_JSONL, encoding="utf-8", errors="replace"):
        line = line.strip()
        if not line:
            continue
        try:
            o = json.loads(line)
        except Exception:
            _STATS["skipped"] += 1
            continue
        op = o.get("opts") or []
        opts = [op[k] for k in sorted(op)] if isinstance(op, dict) else list(op)
        passage, _stem = _split_passage(o.get("text") or "")
        if not passage:
            continue
        _add(o.get("stem"), opts, passage, "jsonl")
        _STATS["jsonl"] += 1


def _load_tiku():
    if not os.path.exists(_TIKU_DB):
        return
    conn = None
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % _TIKU_DB, uri=True)
        rows = conn.execute("SELECT question, options FROM tiku").fetchall()
    except Exception:
        return
    finally:
        if conn is not None:
            conn.close()
    for question, options in rows:
        passage, stem = _split_passage(question)
        if not passage:
            continue
        try:
            opts = json.loads(options or "[]")
        except Exception:
            continue
        if not isinstance(opts, list) or len(opts) < 2:
            continue
        _add(stem, opts, passage, "tiku")
        _STATS["tiku"] += 1


def load(force=False):
    """载入一次；并发安全。返回统计信息。"""
    global _LOADED
    with _LOCK:
        if _LOADED and not force:
            return dict(_STATS)
        _INDEX.clear()
        for k in _STATS:
            _STATS[k] = 0
        _load_package()
        _load_tiku()
        _load_jsonl()
        _LOADED = True
        return dict(_STATS)


def stats():
    return dict(_STATS, stems=len(_INDEX))


def reset(entries=None):
    """测试用：清空索引，并可灌入 (题干, 选项, 原文) 三元组；不读盘。"""
    global _LOADED
    with _LOCK:
        _INDEX.clear()
        for k in _STATS:
            _STATS[k] = 0
        for stem, opts, passage in (entries or []):
            _add(stem, opts, passage, "test")
        _LOADED = True
    return dict(_STATS)


def lookup(stem, opts):
    """三道闸全过返回原文，否则 None"""
    if not _LOADED:
        load()
    if not stem or not opts:
        return None
    c_stem = clean_text(stem)
    c_opts = tuple(sorted(clean_text(o) for o in opts))
    cands = [e for e in _INDEX.get(c_stem, []) if e["opts"] == c_opts]
    if not cands:
        return None
    passages = {e["passage"] for e in cands}
    if len(passages) != 1:
        return None
    return passages.pop()


def looks_like_reading(stem):
    """问句形态上是不是阅读题（用于无原文时的标注，不影响是否拼接）"""
    s = str(stem or "")
    return bool(_READ_EN.search(s) or _READ_CN.search(s))


_TITLE = re.compile(r"题目\s*[:：]\s*")


def splice_into(content, passage):
    """把原文插到「题目：」之后、题干之前，形成「题目：<原文>\n\n<题干>」。

    为什么不直接拼在整段 content 最前面：parse_question() 会按题型/题目标记切片，
    原文落在标记之前就成了模型看得到、解析看不到的死文字——_is_eng_reading 只看
    parse_question 的结果，长阅读守卫因此失效（实测把题库分支又放回来，答案反而变差）。
    插在「题目：」之后，parse_question 拿到的题干就包含原文，守卫与记忆口径都正常。
    没有「题目：」标记时退化为前置拼接。
    """
    if not passage:
        return content
    m = _TITLE.search(content)
    if m:
        return content[:m.end()] + passage + "\n\n" + content[m.end():]
    return passage + "\n\n" + content