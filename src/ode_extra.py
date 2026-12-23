# -*- coding: utf-8 -*-
"""微分方程单选：按方程类型用通解结构匹配选项（纯正则，不依赖 sympy）。

三类确定公式：
  y' = a y          -> y = C·e^(a x)
  y' = a y + a      -> y = C·e^(a x) - 1
  y'' + k² y = 0    -> y = C1·cos(kx) + C2·sin(kx)
只在结构特征唯一命中时出字母，0 或多个匹配放弃（返回 None）。
"""
import re
from fractions import Fraction


def _norm(s):
    s = str(s).replace(" ", "")
    for ch in "\u2212\u2013\u2014\uff0d":
        s = s.replace(ch, "-")
    return s.replace("·", "*")


def _exp_option(s):
    """把选项解析成 (e 的 x 系数, 常数偏移)；非 C e^(kx)+b 结构返回 None。"""
    s = _norm(s)
    s = re.sub(r"(?i)exp\s*\(", "e^(", s)
    s = re.sub(r"e\s*\^\s*\{([^{}]*)\}", r"e^(\1)", s)
    m = re.search(
        r"e\s*\^\s*\(\s*([^()]+)\s*\)|e\s*\^\s*([+-]?(?:\d+(?:\.\d+)?)?x)",
        s,
    )
    if not m:
        return None
    exp = (m.group(1) or m.group(2) or "").strip()
    me = re.fullmatch(r"([+-]?\d*(?:\.\d+)?)\s*\*?\s*x", exp)
    if not me:
        return None
    raw = me.group(1)
    if raw in ("", "+"):
        k = Fraction(1)
    elif raw == "-":
        k = Fraction(-1)
    else:
        try:
            k = Fraction(raw)
        except (TypeError, ValueError):
            return None
    prefix = s[:m.start()]
    if not re.search(r"C\d*\*?$", prefix):
        return None
    rest = s[m.end():]
    if rest == "":
        off = Fraction(0)
    elif re.fullmatch(r"[+-]\d+", rest):
        off = Fraction(int(rest))
    else:
        return None
    return k, off


def ode_letter(content, options):
    q = _norm(content)
    # 二阶 y'' + k² y = 0：唯一同时含 cos(kx) 与 sin(kx) 的选项
    m2 = re.search(r"y''\+(\d+)²y=0", q)
    if m2:
        k = m2.group(1)
        hits = []
        for i, o in enumerate(options):
            s = _norm(o)
            if ("cos(%sx)" % k) in s and ("sin(%sx)" % k) in s:
                hits.append(chr(65 + i))
        return hits[0] if len(hits) == 1 else None

    # 一阶 y' = a y + b，特解为 -b/a（b 缺省即 0）
    m1 = re.search(r"y'=([+-]?\d*)y(?:([+-]\d+))?", q)
    if not m1:
        return None
    raw_a = m1.group(1)
    if raw_a in ("", "+"):
        a = Fraction(1)
    elif raw_a == "-":
        a = Fraction(-1)
    else:
        a = Fraction(int(raw_a))
    b = Fraction(int(m1.group(2))) if m1.group(2) else Fraction(0)
    target = -b / a
    hits = []
    for i, o in enumerate(options):
        parsed = _exp_option(o)
        if parsed is None:
            continue
        k, off = parsed
        if k == a and off == target:
            hits.append(chr(65 + i))
    return hits[0] if len(hits) == 1 else None
