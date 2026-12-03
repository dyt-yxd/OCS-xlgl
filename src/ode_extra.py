# -*- coding: utf-8 -*-
"""微分方程单选：按方程类型用通解结构匹配选项（纯正则，不依赖 sympy）。

三类确定公式：
  y' = a y          -> y = C·e^(a x)
  y' = a y + a      -> y = C·e^(a x) - 1
  y'' + k² y = 0    -> y = C1·cos(kx) + C2·sin(kx)
只在结构特征唯一命中时出字母，0 或多个匹配放弃（返回 None）。
"""
import re


def _norm(s):
    return str(s).replace(" ", "")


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

    # 一阶 y' = a y，可选常数项 b
    m1 = re.search(r"y'=(-?\d+)y(?:([+-]\d+))?", q)
    if not m1:
        return None
    a = int(m1.group(1))
    b = m1.group(2)
    exp_part = "e^(%sx)" % a if a >= 0 else "e^(-%sx)" % (-a)
    hits = []
    for i, o in enumerate(options):
        s = _norm(o)
        if exp_part not in s:
            continue
        if b is not None:
            # 带常数项：通解恒以 -1 结尾
            if s.endswith("-1"):
                hits.append(chr(65 + i))
        else:
            # 齐次：不含偏移常数（结尾不是 -1/+1）
            if not re.search(r"[+-]1$", s):
                hits.append(chr(65 + i))
    return hits[0] if len(hits) == 1 else None
