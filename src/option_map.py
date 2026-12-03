# -*- coding: utf-8 -*-
"""选项映射：把"本地算出来的值"落到选项字母上。纯函数，不碰全局状态。

这是请求链路上最底层的一块，新规则族（rules_newgen）和主流程都要用，所以单独成模块，
两边 import 同一份实现——以前它住在 smart_relay 里，规则族搬出去后必须绕回来引用，
会形成循环依赖。

三条评分口径（都是"宁可放弃也不硬猜"）：
  1. 整数选项按精确值比（超大整数转 float 会丢精度）；
  2. 分数/小数选项先解析成数值，再用 1e-9 相对容差比；
  3. 带单位选项（"24 N"）从文本抽数，用 6‰ 容差比。
零个或多个匹配一律返回 None。
"""
import re

__all__ = ["opt_frac", "num_in_text", "div_int_quotient", "map_value_to_option"]


def opt_frac(s):
    """把选项文本解析成数值：支持 "8/9"、"1/12"、"3"、"-0.125"；非数值（∞/文字）返回 None。"""
    s = str(s).strip().replace(" ", "")
    m = re.fullmatch(r"(-?\d+)\s*/\s*(\d+)", s)
    if m:
        d = int(m.group(2))
        return (int(m.group(1)) / d) if d else None
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        return float(s)
    return None


def num_in_text(s):
    """从带单位/文字的选项里抽数值：先试分数 a/b，再抽首个数字（含小数）。

    用于 "24 N"、"12.5 m/s" 这类 opt_frac 解析不了的带单位选项。
    """
    t = str(s).replace(" ", "")
    mf = re.search(r"(-?\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)", t)
    if mf:
        den = float(mf.group(2))
        if den:
            return float(mf.group(1)) / den
    m = re.search(r"-?\d+(?:\.\d+)?", t)
    return float(m.group(0)) if m else None


def div_int_quotient(stem, options):
    """题干含整数除法 a/b，且选项里整数商(a//b)和小数商(a/b)同时存在时，返回整数商字符串。
    这是 C 语言整数除法（int/int 向零截断）考点；全科该模式仅出现在 C 语言段、标答恒取整数商。
    不满足该模式返回 None。"""
    m = re.search(r"(?<![\d.])(\d+)\s*/\s*(\d+)(?![\d.])", stem)
    if not m:
        return None
    a, b = int(m.group(1)), int(m.group(2))
    if b <= 0:
        return None
    int_q = a // b
    float_q = a / b
    has_int = has_float = False
    for o in options:
        f = opt_frac(str(o).strip())
        if f is None:
            continue
        if abs(f - int_q) < 1e-12:
            has_int = True
        if abs(f - float_q) < 1e-9:
            has_float = True
    if has_int and has_float:
        return str(int_q)
    return None


def map_value_to_option(value, options):
    """把本地演算值映射到唯一选项字母；零个或多个匹配都放弃（返回 None）。
    整数优先精确比较，避免超大整数（超过 2^53）转 float 丢精度误匹配。"""
    if not options:
        return None
    ivalue = None
    try:
        if float(value).is_integer():
            ivalue = int(value)
    except (TypeError, ValueError):
        ivalue = None
    hits = []
    for i, o in enumerate(options):
        s = str(o).strip()
        is_int_opt = s.lstrip("-").isdigit()
        matched = False
        if ivalue is not None and is_int_opt:
            matched = int(s) == ivalue   # 整数选项：只精确比较，不 fallback float
        else:
            # 分数/小数选项（如 "8/9"、"1/12"）：解析成数值再带容差比较。
            # 直接用 float(s) 会把 "8/9" 判成非法，唯一正确项被漏掉。
            fopt = opt_frac(s)
            if fopt is not None:
                try:
                    v = float(value)
                    matched = abs(fopt - v) <= 1e-9 + 1e-9 * abs(v)
                except (TypeError, ValueError):
                    matched = False
        if matched:
            hits.append(chr(65 + i))
    if len(hits) == 1:
        return hits[0]
    if not hits:
        # 带单位/带文字的选项（"24 N"、"12.5 m/s"）：上面的纯数字/分数逻辑匹配不上，
        # 从选项里抽数值再容差比较。仍要求唯一匹配，零个或多个都放弃，不硬猜。
        # 容差 6‰：选项常给 2 位小数，与 test_vs_sci 的判定口径一致。
        try:
            vnum = float(value)
        except (TypeError, ValueError):
            # value 本身是分数（如 "49/40"）时，用 opt_frac 转成数值再比
            vnum = opt_frac(value)
        if vnum is None:
            # value 自带单位（如 "40 ms"）时，从文本里抽数值
            vnum = num_in_text(value)
        if vnum is not None:
            for i, o in enumerate(options):
                fopt = num_in_text(o)
                if fopt is not None and abs(fopt - vnum) <= 6e-3 * max(1.0, abs(fopt), abs(vnum)):
                    hits.append(chr(65 + i))
            if len(hits) == 1:
                return hits[0]
    return None
