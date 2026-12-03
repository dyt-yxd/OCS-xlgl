# -*- coding: utf-8 -*-
"""题型模板：一类题一个函数，输入题干与选项，输出选项字母或 None。

为什么单独成模块：
  smart_relay.py 已经四千多行，再往里塞"每类题一套正则+算术"会越来越难维护。
  这里约定每个模板只做三件事——认出题型、算出确定结果、在选项里找唯一匹配，
  匹配不到一律返回 None（交回原链路），绝不硬猜。

现收录：
  poisson_letter —— 泊松分布求某点概率 P(X=k)=e^-λ·λ^k/k!
                    选项一般是 4 位小数的近似值，按选项自身小数位取容差比较。
"""
import math
import re

__all__ = ["poisson_letter"]


def _num_option(text):
    """把 "0.0064" / "0" / "7" 解析成 (数值, 小数位数)；不是纯数字返回 None。"""
    s = str(text).strip().replace(" ", "").replace("，", ",")
    m = re.fullmatch(r"-?\d+(?:\.(\d+))?", s)
    if not m:
        return None
    try:
        return float(s), len(m.group(1) or "")
    except ValueError:
        return None


def poisson_letter(content, options=None):
    """泊松 P(X=k)：算出 e^-λ·λ^k/k!，按选项小数位容差找唯一匹配。

    认法（保守）：题干同时出现 X~P( 或"泊松"、λ 的值、以及 P(X=k) 的 k。
    任何一项缺、或无唯一匹配，都返回 None 交模型。
    """
    if not options or len(options) < 2:
        return None
    q = str(content)
    if "X~P" not in q and "泊松" not in q:
        return None
    mk = re.search(r"[Pp]\s*[\(（]\s*X\s*=\s*(\d+)\s*[\)）]", q)
    if not mk:
        return None
    k = int(mk.group(1))
    mlam = (re.search(r"λ\s*=\s*(\d+(?:\.\d+)?)", q)
            or re.search(r"[Pp]\s*[\(（]\s*λ\s*=\s*(\d+(?:\.\d+)?)\s*[\)）]", q))
    if not mlam:
        return None
    lam = float(mlam.group(1))
    if not (0 < lam <= 1000) or k > 100:
        return None
    p = math.exp(-lam) * (lam ** k) / math.factorial(k)

    hits = []
    for i, o in enumerate(options):
        parsed = _num_option(o)
        if parsed is None:
            continue
        val, dec = parsed
        # 整数选项（0/7/11 这类干扰项）按"精确值"对待：概率 0.000167 不能被 0 的
        # 0.5 容差当成命中，否则会和真正的 0.0002 撞成"两个匹配"而放弃。
        tol = 1e-12 if dec == 0 else 0.5 * (10 ** -dec) + 1e-12
        if abs(val - p) <= tol:
            hits.append(chr(65 + i))
    return hits[0] if len(hits) == 1 else None
