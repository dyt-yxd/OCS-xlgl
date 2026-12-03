# -*- coding: utf-8 -*-
"""从完整题库生成指纹尺子 `src/_尺子.json`。

背景：完整题库 1.5MB，直接放进发行包会让体积翻倍；而运行时真正需要的只是
"这道题（题干 + 选项集合）对应哪个正确答案"这一个映射。
用 16 位 sha1 指纹做 key，2000 条大约 100KB，随包发行才合理。

要求先在 `src/` 下放好完整题库（`_题库尺子.jsonl`），格式为每行一个 JSON：
{"stem": ..., "opts": ..., "answer": ...}。也可以把 src 路径塞进 OCS_SRC。

用法：
    python tools/build_ruler.py
"""
import os
import sys
import json
import shutil

# 重建尺子只是读题库、算指纹，不调模型，因此不要求填 API Key
os.environ.setdefault("OCS_ALLOW_NO_KEY", "1")

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get("OCS_SRC", os.path.join(os.path.dirname(HERE), "src"))
COMPACT = os.path.join(BASE, "_尺子.json")
sys.path.insert(0, BASE)

# 先把已有的紧凑尺子挪开，否则 import 时会优先读它，生成出来的还是旧内容
if os.path.exists(COMPACT):
    shutil.move(COMPACT, COMPACT + ".old")

try:
    import smart_relay as R
finally:
    if os.path.exists(COMPACT + ".old") and not os.path.exists(COMPACT):
        shutil.move(COMPACT + ".old", COMPACT)

m = R._BANK_RULER["map"]
src = R._BANK_RULER["src"] or ""
if not m or "jsonl" not in src:
    raise SystemExit("没有装载到完整题库，放弃生成：src=%r n=%d" % (src, len(m)))

out = {"v": 1, "n": len(m), "src": os.path.basename(src), "m": m}
with open(COMPACT + ".new", "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
os.replace(COMPACT + ".new", COMPACT)
print("生成 %s：%d 条，%d 字节" % (os.path.basename(COMPACT), len(m), os.path.getsize(COMPACT)))
