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


MINUS_CHARS = "\u2212\u2013\u2014\uff0d"


def _norm_sign(s):
    for ch in MINUS_CHARS:
        s = s.replace(ch, "-")
    return s


def opt_frac(s):
    """把选项文本解析成数值：支持 "8/9"、"1/12"、"3"、"-0.125"；非数值（∞/文字）返回 None。"""
    s = _norm_sign(str(s).strip().replace(" ", ""))
    m = re.fullmatch(r"(-?\d+)\s*/\s*(\d+)", s)
    if m:
        d = int(m.group(2))
        return (int(m.group(1)) / d) if d else None
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        return float(s)
    ms = re.fullmatch(
        r"(-?\d+(?:\.\d+)?)(?:[eE]([+-]?\d+)|[×*]10\^\{?([+-]?\d+)\}?)",
        s,
    )
    if ms:
        try:
            return float(ms.group(1)) * 10 ** int(ms.group(2) or ms.group(3))
        except (TypeError, ValueError, OverflowError):
            return None
    return None


def num_in_text(s):
    """从带单位/文字的选项里抽数值：先试分数 a/b，再抽首个数字（含小数）。

    用于 "24 N"、"12.5 m/s" 这类 opt_frac 解析不了的带单位选项。
    代数表达式（x^3、2x+5、y=1 等）、符号/常数/根式（√2/2、π/2、2π、ln2）
    不是带单位数值，直接放弃，避免把指数/下标里的数字误当成选项数值。
    """
    t = str(s).strip().strip("$").replace(" ", "")
    t = _norm_sign(t)
    if not t:
        return None
    # 科学计数法优先识别；同时确保它后面只能是单位，不能接代数式。
    ms = re.search(
        r"(-?\d+(?:\.\d+)?)(?:[eE]([+-]?\d+)|[×*]10\s*\^\s*\{?\s*([+-]?\d+)\s*\}?)",
        t,
    )
    if ms:
        suffix = t[ms.end():]
        if (re.search(r"\d", suffix)
                or re.search(r"[\^_=√∛∜πΠ∞]", suffix)
                or re.search(r"(?i)(sin|cos|tan|log|ln|exp)", suffix)):
            return None
        try:
            return float(ms.group(1)) * 10 ** int(ms.group(2) or ms.group(3))
        except (TypeError, ValueError, OverflowError):
            return None
    # LaTeX 分数选项：\frac{1}{2}、\dfrac{3}{2} 等。分子/分母必须是纯数值，
    # 含 π、根式、变量或其它运算时放弃，绝不能只抽其中某个数字。
    if re.search(r"\\(?:d|t)?frac(?![A-Za-z])", t):
        mfrac = re.fullmatch(
            r"(-?)\\[dt]?frac\s*\{(-?\d+(?:\.\d+)?)\}\s*\{(\d+(?:\.\d+)?)\}\s*(.*)",
            t,
        )
        if not mfrac:
            return None
        den = float(mfrac.group(3))
        if den == 0:
            return None
        # 后面只允许不带数字的单位/文字，避免把多个分式或代数式硬算成一个数。
        # 同时拒绝 π/pi、根式、LaTeX 命令等非单位尾巴，避免把 \frac{1}{2}\pi
        # 误当成 0.5；普通单位（如 kg）仍保留。
        suffix = mfrac.group(4)
        if re.search(r"\d", suffix):
            return None
        if re.search(r"[πΠ√∛∜∞]|\\|(?i:pi|sqrt)", suffix):
            return None
        val = float(mfrac.group(2)) / den
        return -val if mfrac.group(1) == "-" else val
    if ("=" in t
            or re.search(r"(?<![A-Za-z])[xyz](?![A-Za-z])", t)
            or re.search(r"[\^_]", t)
            or re.search(r"[πΠ√∛∜∞]", t)
            or "\\" in t
            or re.search(r"(?i)(sin|cos|tan|log|ln|exp)", t)):
        return None
    mf = re.search(r"(-?\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)", t)
    if mf:
        den = float(mf.group(2))
        if not den:
            return None
        suffix = t[mf.end():]
        if re.search(r"\d", suffix):
            return None
        return float(mf.group(1)) / den
    m = re.search(r"-?\d+(?:\.\d+)?", t)
    if not m:
        return None
    suffix = t[m.end():]
    if re.search(r"\d", suffix):
        return None
    return float(m.group(0))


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
    # 文字选项（如单调性"有增有减"、拐点个数"有两个拐点"）：去掉空白后精确匹配，
    # 仍要求唯一命中，零个或多个一律放弃。
    if isinstance(value, str):
        vtxt = re.sub(r"\s+", "", value).strip("$")
        if vtxt:
            hits = [chr(65 + i) for i, o in enumerate(options)
                    if re.sub(r"\s+", "", str(o)).strip("$") == vtxt]
            if len(hits) == 1:
                return hits[0]
    return None
