# -*- coding: utf-8 -*-
"""
算术守卫扩展包（arith_extra）

arith_eval 只管纯四则运算；这里补上同样"答案唯一、本地能算"的四类题：
1) 单位换算（十进制体系：长度/质量/容量/时间/货币）
2) 百分数（"N 的 P%"、"打 P 折"、"增加/减少 P%"）
3) 带变量代入（"已知 x=3，求 x+5"）
4) 多空算式（"计算 12+8，以及 9-3" → "20#6"）

设计原则与 arith_eval 一致：能确定才算，解析不确定一律返回 None，退回模型，绝不硬猜。
"""
import re
from fractions import Fraction

# ----------------------------------------------------------------------
# 1. 单位换算
# ----------------------------------------------------------------------
# 每个单位族以"最小单位"为基准 1，给出换算系数
_UNITS = {
    # 长度（基准：毫米）
    "千米": ("len", 1000000.0), "公里": ("len", 1000000.0),
    "米": ("len", 1000.0),
    "分米": ("len", 100.0),
    "厘米": ("len", 10.0),
    "毫米": ("len", 1.0),
    "微米": ("len", 0.001),
    # 市制长度（1 尺 = 1/3 米，1 丈 = 10 尺，1 里 = 500 米）
    "丈": ("len", 1000.0 / 3.0 * 10), "尺": ("len", 1000.0 / 3.0), "寸": ("len", 1000.0 / 30.0),
    "里": ("len", 500000.0),
    # 英制长度
    "英寸": ("len", 25.4), "英尺": ("len", 304.8),
    "码": ("len", 914.4), "英里": ("len", 1609344.0),
    "海里": ("len", 1852000.0),          # 1 海里 = 1852 米
    "市尺": ("len", 1000.0 / 3.0),       # 1 市尺 = 1/3 米（与"尺"同值，别名）
    # 质量（基准：毫克）
    "吨": ("mass", 1000000000.0),
    "千克": ("mass", 1000000.0), "公斤": ("mass", 1000000.0),
    "斤": ("mass", 500000.0), "市斤": ("mass", 500000.0),
    "两": ("mass", 50000.0),
    "克": ("mass", 1000.0),
    "毫克": ("mass", 1.0),
    "磅": ("mass", 453592.37),
    "盎司": ("mass", 28350.0),           # 1 盎司 ≈ 28.35 克
    "担": ("mass", 50000000.0),          # 1 担 = 100 斤 = 50 千克
    "石": ("mass", 50000000.0),          # 1 石（dàn）= 100 斤，与担同
    # 容量 / 体积（基准：毫升，1 立方厘米 = 1 毫升）
    "立方米": ("cap", 1000000.0),
    "立方分米": ("cap", 1000.0),
    "升": ("cap", 1000.0),
    "立方厘米": ("cap", 1.0),
    "毫升": ("cap", 1.0),
    "立方毫米": ("cap", 0.001),
    "加仑": ("cap", 3785.411784),
    # 面积（基准：平方厘米）
    "平方千米": ("area", 10000000000.0),
    "公顷": ("area", 100000000.0),
    "平方米": ("area", 10000.0),
    "平方分米": ("area", 100.0),
    "平方厘米": ("area", 1.0),
    "平方毫米": ("area", 0.01),
    "亩": ("area", 2000.0 / 3.0 * 10000.0),    # 1 亩 = 2000/3 平方米 ≈ 666.67 平方米
    "英亩": ("area", 40468600.0),              # 1 英亩 ≈ 4046.86 平方米
    # 时间（基准：秒）
    "星期": ("time", 604800.0), "周": ("time", 604800.0),
    "天": ("time", 86400.0), "日": ("time", 86400.0),
    "小时": ("time", 3600.0), "时": ("time", 3600.0),
    "分钟": ("time", 60.0), "分": ("time", 60.0),
    "秒": ("time", 1.0),
    # 货币（基准：分）
    "元": ("money", 100.0), "块": ("money", 100.0),
    "角": ("money", 10.0),
    "分钱": ("money", 1.0),
}

_UNIT_ALT = "|".join(sorted(_UNITS.keys(), key=len, reverse=True))
_NUM = r"(\d+(?:\.\d+)?)"

# "3米等于多少厘米" / "3米等于几厘米" / "1米是多少厘米"
_ASK_CONVERT = re.compile(
    _NUM + r"\s*[米分克升吨元角秒小公毫]*?(" + _UNIT_ALT + r")\s*"
    r"(?:等于|折合|换算成|是)?\s*(?:多少|几)\s*(" + _UNIT_ALT + r")"
)
# "3米等于300厘米，对吗"（判断）
_CHECK_CONVERT = re.compile(
    _NUM + r"\s*(" + _UNIT_ALT + r")\s*(?:等于|=)\s*" + _NUM + r"\s*(" + _UNIT_ALT + r")"
)


# 中文"分"既可能是"分钟"（时间，60 秒），又可能是"分钱"（货币，1 分）。
# 单位表里只能存一个 key，所以按另一个单位所属族现场消歧，避免"19 角等于多少分"直接放弃。
_MONEY_FEN = ("money", 1.0)
_TIME_FEN = ("time", 60.0)


def _lookup(u, other):
    if u == "分":
        fam = _UNITS.get(other, ("", 0.0))[0]
        if fam == "time":
            return _TIME_FEN
        return _MONEY_FEN
    return _UNITS.get(u)


def _ratio(u1, u2):
    """返回 1 个 u1 等于多少个 u2；不同族或未知返回 None。"""
    a = _lookup(u1, u2)
    b = _lookup(u2, u1)
    if not a or not b or a[0] != b[0]:
        return None
    return a[1] / b[1]


def incompatible_convert(text):
    """识别"两个单位都已知、但物理量族不同"的伪问题（如 3米→平方米、1升→千克）。

    返回 True 表示确定不可换算，调用方应直接放弃（不抢答、不写记忆）；
    同族可换算、或任一单位不在表里（未知，交模型）返回 None。
    """
    s = str(text or "")
    m = _ASK_CONVERT.search(s)
    if not m:
        return None
    u1, u2 = m.group(2), m.group(3)
    a = _lookup(u1, u2)
    b = _lookup(u2, u1)
    if a and b and a[0] != b[0]:
        return True
    return None


def _fmt(v):
    if v is None:
        return None
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return ("%.6f" % v).rstrip("0").rstrip(".")


def _finite_dp(v):
    """v 能在 4 位小数内精确表示时返回位数，除不尽（如 1/3）返回 None。"""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if abs(v) >= 1e12:
        return None
    for k in range(0, 5):
        if abs(v - round(v, k)) < 1e-6:
            return k
    return None


def _dp_guard(val, text):
    """除不尽且题干没写"保留N位小数"时不本地作答，交给模型读题裁位数。"""
    if val is None:
        return None
    if _finite_dp(val) is None:
        s = str(text) if text is not None else ""
        if "保留" not in s and "小数位" not in s and "精确到" not in s:
            return None
    return val


def _dp_from_text(text):
    """读题干里的“保留两位小数/精确到0.01”等要求，返回小数位；没有则 None。"""
    s = str(text) if text is not None else ""
    cn = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6}
    m = re.search(r"保留\s*([0-9一二两三四五六])\s*位", s)
    if m is None:
        m = re.search(r"精确到\s*([0-9一二两三四五六])\s*位", s)
    if m:
        c = m.group(1)
        return int(c) if c.isdigit() else cn[c]
    m = re.search(r"精确到\s*0\.(\d+)", s)
    if m:
        return len(m.group(1))
    return None


def _dp_guard_str(val, text):
    """字符串结果版：除不尽时按题干要求取位；题干没写就返回 None 交模型。"""
    if val is None:
        return None
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return val
    if _finite_dp(fv) is None:
        dp = _dp_from_text(text)
        if dp is None:
            return None
        return ("%." + str(dp) + "f") % fv
    return val

_COMPOUND_HM = re.compile(
    r"(\d+(?:\.\d+)?)\s*个?\s*(?:小时|时)"
    r"(?:\s*(?:零|又|多|整|半)*\s*(?:(\d+(?:\.\d+)?)\s*(?:分钟|分)))?"
)


def _compound_time(s):
    """"2小时30分等于多少分钟" → 150。
    复合时间量必须单独算：旧的单量规则只会抓到后面的"30分"，答 30 是硬答错。
    """
    m = _COMPOUND_HM.search(s)
    if not m:
        return None
    h = float(m.group(1))
    mi = float(m.group(2)) if m.group(2) else 0.0
    total = h * 60 + mi
    if re.search(r"(?:多少|几)\s*分钟", s):
        return _fmt(total)
    if re.search(r"(?:多少|几)\s*秒", s):
        return _fmt(total * 60)
    if re.search(r"(?:多少|几)\s*小时", s):
        return _fmt(total / 60.0)
    return None


# 混合单位加减/并列："11米加上32厘米等于多少厘米"、"1米20厘米等于多少厘米"。
# 旧逻辑只会匹配到后半段"32厘米…多少厘米"，直接把 32 当答案（本地硬答错），所以必须先拦。
_MIXED_ADD = re.compile(
    _NUM + r"\s*(" + _UNIT_ALT + r")\s*(?:加上|加|再加上|和|与)\s*"
    + _NUM + r"\s*(" + _UNIT_ALT + r")")
_MIXED_SUB = re.compile(
    _NUM + r"\s*(" + _UNIT_ALT + r")\s*(?:减去|减掉|减)\s*"
    + _NUM + r"\s*(" + _UNIT_ALT + r")")
_MIXED_JOIN = re.compile(
    _NUM + r"\s*(" + _UNIT_ALT + r")\s*" + _NUM + r"\s*(" + _UNIT_ALT + r")")


def _prefix_quantity(s, pos, target):
    """加减匹配段起点 pos 前面若紧挨着一个"数字+单位"（复合前缀，如"1小时35分加8分"里的 1小时），
    换算到目标单位返回；没有前缀返回 0；前缀单位与目标不同族、无法换算返回 None。"""
    m = re.search(r"(\d+(?:\.\d+)?)\s*(" + _UNIT_ALT + r")\s*$", s[:pos])
    if not m:
        return 0
    r = _ratio(m.group(2), target)
    if r is None:
        return None
    return float(m.group(1)) * r


def _mixed_unit_arith(s):
    """两段不同单位的量做加/减/并列，先统一到问句单位再算。
    只在问句明确要"多少X/几X"、两段同族时出手，其余返回 None 交模型。"""
    am = re.search(r"(?:等于|是|一共|共)?\s*(?:多少|几)\s*(" + _UNIT_ALT + r")", s)
    if not am:
        return None
    tu = am.group(1)
    for rx, sign in ((_MIXED_SUB, -1), (_MIXED_ADD, 1)):
        m = rx.search(s)
        if not m:
            continue
        n1, u1, n2, u2 = float(m.group(1)), m.group(2), float(m.group(3)), m.group(4)
        r1, r2 = _ratio(u1, tu), _ratio(u2, tu)
        if r1 is None or r2 is None:
            return None
        # 匹配段前面可能还有复合前缀（"1小时35分加上8分"里正则只抓到"35分加8分"，
        # 必须把"1小时"补回来，否则会漏掉整段前缀、快速答错）
        pre = _prefix_quantity(s, m.start(), tu)
        if pre is None:
            return None
        return _fmt(pre + n1 * r1 + sign * n2 * r2)
    # 并列写法 "1米20厘米等于多少厘米"：第二段后面紧接问句才算，避免把等式当加减
    m = _MIXED_JOIN.search(s)
    if m and m.end() < len(s):
        tail = s[m.end():m.end() + 8]
        if re.match(r"\s*(?:等于|是|一共|共)?\s*(?:多少|几)", tail):
            n1, u1, n2, u2 = float(m.group(1)), m.group(2), float(m.group(3)), m.group(4)
            r1, r2 = _ratio(u1, tu), _ratio(u2, tu)
            if r1 is not None and r2 is not None:
                return _fmt(n1 * r1 + n2 * r2)
    return None


def _convert_impl(text):
    """单位换算填空题：'3米等于多少厘米' → '300'；不是单位换算返回 None。"""
    if text is None:
        return None
    s = str(text)
    mx = _mixed_unit_arith(s)
    if mx is not None:
        return mx
    cm = _COMPOUND_HM.search(s)
    if cm and (cm.group(2) or re.search(r"(?:多少|几)\s*(?:分钟|秒|小时)", s)):
        # 出现"X小时"就说明是复合量：只走复合算法；问法不认识就交模型，
        # 绝不能退回单量规则把"5分"当成整题（1小时零5分会被答成 5，实际 65）
        return _dp_guard_str(_compound_time(s), s)
    m = _ASK_CONVERT.search(s)
    if not m:
        return None
    # 匹配段前面若还出现数字，说明前面另有量（如"7秒加8米等于多少米"，跨族混合被
    # _mixed_unit_arith 拒掉后，这里不能从"8米等于多少米"截断只答后半段，否则快速答错）
    if re.search(r"\d", s[:m.start()]):
        return None
    n = float(m.group(1))
    u1, u2 = m.group(2), m.group(3)
    r = _ratio(u1, u2)
    if r is None:
        return None
    return _dp_guard_str(_fmt(n * r), s)


def convert_value(text):
    """单位换算填空：除不尽且题干没写保留几位时返回 None，交给模型按题目要求取位。"""
    return _convert_impl(text)


_AGE_RE = re.compile(r"(\d+)\s*岁")


def age_value(text):
    """简易年龄题：'父亲36岁、儿子9岁，多少年后父亲是儿子的2倍' → 18；
    '小明8岁，妈妈比他大24岁，5年后多少岁' → 37。条件对不上就交模型。"""
    s = str(text or "")
    ages = [int(x) for x in _AGE_RE.findall(s)]
    if not ages:
        return None
    # 倍数题：a + x = k(b + x)
    if len(ages) >= 2 and re.search(r"多少年(?:后|以后)|几年(?:后|以后)", s):
        km = re.search(r"(\d+(?:\.\d+)?)\s*倍", s)
        if km:
            k = float(km.group(1))
            a, b = ages[0], ages[1]
            if a < b:
                a, b = b, a
            if abs(k - 1) < 1e-9:
                return None
            x = (a - k * b) / (k - 1)
            if x <= 0 or abs(x - round(x)) > 1e-9:
                return None
            return str(int(round(x)))
    # 差 + 若干年后
    dm = re.search(r"大\s*(\d+)\s*岁", s)
    ym = re.search(r"(\d+)\s*年(?:后|以后)", s)
    if dm and ym:
        return str(ages[0] + int(dm.group(1)) + int(ym.group(1)))
    return None


_CLOCK_RE = re.compile(r"(\d{1,2})\s*[:：]\s*(\d{2})")


def clock_diff_value(text):
    """两个时刻之间差多少：'从8:20到10:05经过了____分钟' → 105。
    只在题干里出现两个时刻、且有 经过/相差/间隔/从…到 时出手；其余交模型。"""
    if text is None:
        return None
    s = str(text)
    ms = _CLOCK_RE.findall(s)
    if len(ms) < 2:
        return None
    if not re.search(r"经过|相差|间隔|从.{0,8}到", s):
        return None
    h1, m1 = int(ms[0][0]), int(ms[0][1])
    h2, m2 = int(ms[1][0]), int(ms[1][1])
    if not (0 <= h1 < 24 and 0 <= h2 < 24 and 0 <= m1 < 60 and 0 <= m2 < 60):
        return None
    diff = (h2 * 60 + m2) - (h1 * 60 + m1)
    if diff < 0:
        diff += 1440                       # 跨零点
    if re.search(r"(?:多少|几)\s*小时", s):
        return _fmt(round(diff / 60.0, 6))
    return str(diff)


def judge_convert(text):
    """单位换算判断：'3米等于300厘米，对吗' → '对'/'错'；不是这种形式返回 None。"""
    if text is None:
        return None
    s = str(text)
    m = _CHECK_CONVERT.search(s)
    if not m:
        return None
    n1 = float(m.group(1))
    u1, n2, u2 = m.group(2), float(m.group(3)), m.group(4)
    r = _ratio(u1, u2)
    if r is None:
        return None
    return "对" if abs(n1 * r - n2) < 1e-9 else "错"


# ----------------------------------------------------------------------
# 2. 百分数 / 折扣
# ----------------------------------------------------------------------
_PCT_OF = re.compile(_NUM + r"\s*的\s*" + _NUM + r"\s*(?:%|％|百分之)")
_PCT_TWOSTEP = re.compile(
    r"先\s*(?:涨价|提价|加价|上涨|提高|增加|上升|升|涨)\s*(\d+(?:\.\d+)?)\s*(?:%|％|百分之)\s*[，,、；;]?\s*"
    r"(?:再|后又|然后|接着|随后|之后|后)\s*(?:降价|减价|下降|降低|减少|跌|调低|降)\s*(\d+(?:\.\d+)?)\s*(?:%|％|百分之)"
)
_DISCOUNT = re.compile(r"(?:原价|售价|价格)?\s*" + _NUM + r"\s*元?\s*(?:钱|的商品|的东西)?\s*打\s*" + _NUM + r"\s*折")
_INCREASE = re.compile(_NUM + r"\s*(?:增加|提高|上涨|上升)了?\s*" + _NUM + r"\s*(?:%|％|百分之)")
_DECREASE = re.compile(_NUM + r"\s*(?:减少|降低|下降|下调)了?\s*" + _NUM + r"\s*(?:%|％|百分之)")


def percent_value(text):
    """百分数/折扣填空，返回数值字符串；不是这类题返回 None。"""
    if text is None:
        return None
    s = str(text)

    m = _PCT_OF.search(s)
    if m:
        base = float(m.group(1))
        p = float(m.group(2))
        return _fmt(base * p / 100.0)

    # 先涨后降两步百分数："先涨价10%，再降价10%，现价是原价的百分之几" → 99
# 模型对这种两步题稳定算成 0.9×0.9=81，本地一次算准
    m = _PCT_TWOSTEP.search(s)
    if m:
        p1, p2 = float(m.group(1)), float(m.group(2))
        f = (1 + p1 / 100.0) * (1 - p2 / 100.0)
        if "百分之" in s and ("几" in s or "多少" in s):
            post = s[m.end():m.end() + 30]
            # "现价比原价降低了百分之几"问的是净变化(1%)，不是现值占比(99%)，不本地接
            if re.search(r"(?:降低|下降|减少|便宜|省|少)\s*了?\s*(?:多少|百分之|几)", post):
                return None
            return _fmt(round(f * 100.0, 6))
        return None

    m = _INCREASE.search(s)
    if m:
        base = float(m.group(1))
        p = float(m.group(2))
        return _fmt(base * (1 + p / 100.0))

    m = _DECREASE.search(s)
    if m:
        base = float(m.group(1))
        p = float(m.group(2))
        return _fmt(base * (1 - p / 100.0))

    m = _DISCOUNT.search(s)
    if m:
        price = float(m.group(1))
        z = float(m.group(2))
        # "打8折"=80%；"打8.5折"=85%。折扣数必须落在 0-10 之间才认
        if not (0 < z <= 10):
            return None
        return _fmt(price * z / 10.0)

    return None


# ----------------------------------------------------------------------
# 3. 带变量代入：已知 x=3，求 x+5
# ----------------------------------------------------------------------
_VAR_GIVEN = re.compile(r"(?:已知|设|若|当)?\s*([a-zA-Z])\s*=\s*(-?\d+(?:\.\d+)?)")
_VAR_ASK = re.compile(r"([a-zA-Z])\s*(?:[+\-*/])\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*(?:[+\-*/])\s*([a-zA-Z])")


def var_value(text):
    """带变量代入求值：'已知 x=3，求 x+5' → '8'。
    只处理单变量、单加减乘除、无括号的形态；其余返回 None。
    """
    if text is None:
        return None
    s = str(text)
    # 微积分/幂函数题不是简单代入，交给大学引擎或模型
    if re.search(r"[\^]|导数?|积分|∫|f\s*'|y\s*'", s):
        return None
    givens = _VAR_GIVEN.findall(s)
    if len(givens) != 1:
        return None
    var, val = givens[0][0], float(givens[0][1])
    # 去掉"已知 x=3"这一段，避免它被当成表达式
    body = s.replace(givens[0][0] + "=", "").replace(givens[0][0] + " =", "")
    body = re.sub(r"(?:已知|设|若|当)?\s*" + re.escape(var) + r"\s*=\s*\S+", " ", body)

    # x op n  或  n op x
    m1 = re.search(r"\b" + re.escape(var) + r"\b\s*([+\-*/×÷])\s*(\d+(?:\.\d+)?)", body)
    m2 = re.search(r"(\d+(?:\.\d+)?)\s*([+\-*/×÷])\s*\b" + re.escape(var) + r"\b", body)
    op = None
    a = b = None
    if m1:
        op = m1.group(1)
        a, b = val, float(m1.group(2))
    elif m2:
        op = m2.group(2)
        a, b = float(m2.group(1)), val
    else:
        return None
    op = {"×": "*", "÷": "/"}.get(op, op)
    if op == "*":
        return _fmt(a * b)
    if op == "/":
        if b == 0:
            return None
        return _fmt(a / b)
    if op == "+":
        return _fmt(a + b)
    if op == "-":
        return _fmt(a - b)
    return None


# ----------------------------------------------------------------------
# 3b. 一元一次方程：解方程 3x+5=20 → x=5；2x=12 → x=6
# ----------------------------------------------------------------------
_EQ_HINT = re.compile(r"解方程|一元一次方程|方程|求\s*[a-zA-Z]|[a-zA-Z]\s*的值|[a-zA-Z]\s*等于多少")
_EQ_AXB = re.compile(r"(\d*)\s*([a-zA-Z])\s*([+\-])\s*(\d+(?:\.\d+)?)\s*=\s*(\d+(?:\.\d+)?)")
_EQ_AX = re.compile(r"(\d*)\s*([a-zA-Z])\s*=\s*(\d+(?:\.\d+)?)(?![0-9a-zA-Z])")


def _num_str(v):
    """Fraction → 答案串：能除尽写小数，除不尽写最简分数（教学题一般用分数）。"""
    if v is None:
        return None
    if v.denominator == 1:
        return str(v.numerator)
    d = v.denominator
    for p in (2, 5):
        while d % p == 0:
            d //= p
    if d == 1:
        f = float(v)
        return ("%.6f" % f).rstrip("0").rstrip(".")
    return "%d/%d" % (v.numerator, v.denominator)


def equation_value(text):
    """一元一次方程求未知数：'解方程 3x+5=20' → '5'；不是方程返回 None。

    只认 "ax+b=c" 和 "ax=c" 两种最简形态；x 出现在运算符左边右边都行。
    题干里 x 参与了运算（"已知 x=3，求 x+5"）不算方程，交给 var_value。
    """
    if text is None:
        return None
    s = str(text)
    # 切线/法线/微分方程不是求一元一次方程；含幂也不是一次方程，避免 "x=1" 被截出错误答案
    if any(k in s for k in ("切线", "法线", "微分", "^")):
        return None
    # 无"方程"字样、但题面本身就是严格的 ax+b=c / ax=c 形态也按方程处理
    # （下面还有代码语境、多变量保护，不会误伤赋值/编程题）
    if not (_EQ_HINT.search(s) or _EQ_AXB.search(s) or _EQ_AX.search(s)):
        return None
    # 代码题不是方程：出现分号/花括号/循环/自增/类型声明时，`int i=0` 只是赋值，
    # 旧版会把它当 "i=0" 解方程答 0（while 循环题因此答错）
    if any(k in s for k in (";", "{", "}", "while", "for", "++", "--",
                            "printf", "scanf", "int ", "char ", "float ", "double ")):
        return None
    # 多变量题（"已知 x=3，y=4，求 x+y"）不是一元一次方程，交模型
    # 希腊字母（μ/σ/λ/θ/α/β/γ/π）也是变量，统计题里 "μ=88、σ=12、x=96" 不能当成一元方程
    if len(re.findall(r"[a-zA-Zμσλθαβγπ]\s*=", s)) > 1:
        return None
    m = _EQ_AXB.search(s)
    if m:
        a = Fraction(int(m.group(1))) if m.group(1) else Fraction(1)
        b = Fraction(m.group(4))
        if m.group(3) == "-":
            b = -b
        c = Fraction(m.group(5))
        if a == 0:
            return None
        return _num_str((c - b) / a)
    if re.search(r"[a-zA-Z]\s*[+\-*/×÷]\s*[a-zA-Z0-9]", s):
        return None          # x 参与运算（x+5、x+y）= 求值题，不是解方程
    m = _EQ_AX.search(s)
    if m:
        a = Fraction(int(m.group(1))) if m.group(1) else Fraction(1)
        if a == 0:
            return None
        # 无系数、无"解方程/求值"字样的 "x=96" 是已知条件/赋值，不是方程，不接管
        # （统计题 "x=96 求 z 分数" 曾被这里当成一元方程答 96）
        if a == 1 and not _EQ_HINT.search(s):
            return None
        return _num_str(Fraction(m.group(3)) / a)
    return None


# 二元一次方程（单方程、两个未知数）求通解，全部用 Fraction 精确算，避免模型符号变形出错
_LINEAR_TOK = re.compile(r"([+-]?\d*\.?\d*)\s*([a-zA-Z])|([+-]?\d+\.?\d*)")


def _parse_linear_side(side):
    """解析等号一侧，返回 (变量系数dict, 常数Fraction)；出现无法识别的字符返回 None。"""
    s = side.strip()
    if not s:
        return None
    if s[0] not in "+-":
        s = "+" + s
    terms, const, pos = {}, Fraction(0), 0
    for m in _LINEAR_TOK.finditer(s):
        if s[pos:m.start()].strip():
            return None
        pos = m.end()
        if m.group(2):
            cs = m.group(1)
            coef = Fraction(1) if cs in ("", "+") else Fraction(-1) if cs == "-" else Fraction(cs)
            terms[m.group(2)] = terms.get(m.group(2), Fraction(0)) + coef
        else:
            const += Fraction(m.group(3))
    if s[pos:].strip():
        return None
    return terms, const


# 从带中文包装的题面里提取方程片段：由数字/字母/小数点/运算符/括号组成、含等号的连续串
_EQ_PART = re.compile(r"[0-9A-Za-z.+\-*/()（）]+\s*=\s*[0-9A-Za-z.+\-*/()（）]+")


def linear2_value(text):
    """二元一次方程求通解：'2x+3y=12' → 'x=6-3/2y'；不是标准二元一次方程返回 None。
    题面带中文包装（'解方程…只输出答案'）时先提取方程子串再解析。"""
    if text is None:
        return None
    s = str(text)
    if any(k in s for k in ("切线", "法线", "微分", "^", "方程组", ";", "{", "}",
                            "while", "for", "++", "--", "printf", "scanf")):
        return None
    # 候选：提取出的方程片段；没有提取到再退回整体（兼容纯方程输入）
    candidates = _EQ_PART.findall(s) or [s]
    for cand in candidates:
        # 相邻两个字母（"lr"、"grad"、"ax"）是乘积/缩写，不是 2x+3y 这种系数加变量的写法，
        # 否则 "学习率 lr=0.172" 会被拆成 l、r 两个变量解出荒谬的 l=0.172-r
        if re.search(r"[a-zA-Z][a-zA-Z]", cand):
            continue
        out = _linear2_solve(cand)
        if out is not None:
            return out
    return None


def _linear2_solve(s):
    """对单个不含中文包装的方程字符串求二元通解；失败返回 None。"""
    if "=" not in s:
        return None
    parts = s.split("=")
    if len(parts) != 2:
        return None
    pl, pr = _parse_linear_side(parts[0]), _parse_linear_side(parts[1])
    if not pl or not pr:
        return None
    lt, lc = pl
    rt, rc = pr
    coefs = dict(lt)
    for v, c in rt.items():
        coefs[v] = coefs.get(v, Fraction(0)) - c
    c = rc - lc
    if len(coefs) != 2:
        return None
    (v1, a), (v2, b) = list(coefs.items())
    if a == 0 or b == 0:
        return None
    k_const, k_var = c / a, -b / a
    if k_var == 1:
        vt = v2
    elif k_var == -1:
        vt = "-" + v2
    else:
        vt = _num_str(k_var) + v2
    head = _num_str(k_const)
    expr = head + vt if vt.startswith("-") else head + "+" + vt
    return "%s=%s" % (v1, expr)


# ----------------------------------------------------------------------
# 4. 多空算式：计算 12+8，以及 9-3  → "20#6"
# ----------------------------------------------------------------------
# 不再强制每个算式都带“计算”二字：一句里出现 2-4 个 a op b 都算多空算式
_MULTI_CALC = re.compile(r"(-?\d+(?:\.\d+)?)\s*([+\-*/×÷])\s*(-?\d+(?:\.\d+)?)")


def multi_blank_value(text):
    """多空算式：题干出现 2-4 个算式时按顺序返回 'a#b'；其余返回 None。

    题干若还要求汇总（"再把结果相加/一共多少/合计"），多空格式表达不了，交模型。
    """
    if text is None:
        return None
    s = str(text)
    # 纯多空算式不含字母与幂符号：否则会把 "x^4+4x^3" 里的 "4+4" 当算式切出垃圾答案
    if re.search(r"[A-Za-z^]", s):
        return None
    for w in ("相加", "求和", "总和", "总共", "一共", "合计", "加起来"):
        if w in s:
            return None
    hits = list(_MULTI_CALC.finditer(s))
    if len(hits) < 2 or len(hits) > 4:
        return None
    # 相邻两个算式之间还夹着运算符或括号，说明它们其实是同一个长算式
    # （"1/2+1/3" 曾被切成分数两段、答成 "0.5#0.333333"），不是多空题
    prev = None
    for m in hits:
        if prev is not None and re.search(r"[+\-*/×÷＋－()（）]", s[prev.end():m.start()]):
            return None
        prev = m
    out = []
    for m in hits:
        a, op, b = m.group(1), m.group(2), m.group(3)
        op = {"×": "*", "÷": "/"}.get(op, op)
        x, y = float(a), float(b)
        if op == "+":
            v = x + y
        elif op == "-":
            v = x - y
        elif op == "*":
            v = x * y
        elif op == "/":
            if y == 0:
                return None
            v = x / y
        else:
            return None
        out.append(_fmt(v))
    return "#".join(out)


# ----------------------------------------------------------------------
# 5. 几何：只算"结果确定、不涉及圆周率"的图形
# ----------------------------------------------------------------------
# 刻意不覆盖圆/圆柱/圆锥/球：它们的答案都带 π，"π 取 3.14 还是 3.1416、
# 保留几位小数"因题而异，本地算出来的数很可能与标准答案差一点，反而判错。
# 宁可不答交给模型，也不给一个"看着对、判错"的数。
_SHAPES = [
    ("正方体", "cube"), ("长方体", "cuboid"),
    ("正方形", "square"), ("长方形", "rect"), ("矩形", "rect"),
    ("平行四边形", "para"), ("梯形", "trapezoid"), ("三角形", "tri"),
]
_QTY = re.compile(
    r"(上底|下底|底边|边长|棱长|(?<!周)长|宽|(?<!升)(?<!身)高|底)\s*(?:度)?\s*(?:为|是|=)?\s*(\d+(?:\.\d+)?)"
)
_LEN_UNITS = ("千米", "公里", "米", "分米", "厘米", "毫米", "微米", "丈", "尺", "寸", "里",
              "英寸", "英尺", "码", "英里")

# 问句里可能出现的答案单位 → 它要求参数用哪个长度单位（不一致就先换算，容易错，直接交模型）
_RES_UNITS = {
    "平方千米": "千米", "公顷": "米", "平方米": "米", "平方分米": "分米",
    "平方厘米": "厘米", "平方毫米": "毫米",
    "立方米": "米", "立方分米": "分米", "立方厘米": "厘米", "立方毫米": "毫米",
    "毫升": "厘米", "升": "分米",
}


_POW_PREFIX = ("平方", "立方")


def _res_len_map(src_unit, ans_unit):
    """把 src_unit 的数值换到 ans_unit 隐含的长度单位所需的系数；不能安全换算返回 None。

    例："面积是多少平方厘米" → 参数全换成厘米。1 厘米 = 10 毫米，因此平方厘米换成
    平方毫米是 100 倍，这个倍数由"换完长度单位再按公式算"自动得到，不需要单独写。

    只放行规则单位（平方/立方+长度单位、升、毫升、立方分米…）；
    公顷（1 公顷 = 1e4 平方米，不是长度单位的平方）这类靠下面的系数校验挡掉，交模型。
    """
    e = _UNITS.get(ans_unit)
    if not e or e[0] not in ("area", "cap"):
        return None
    base = _RES_UNITS.get(ans_unit)
    if not base:
        return None
    ref = "厘米"          # 面积基准=平方厘米、体积基准=立方厘米=毫升，对应的长度单位都是厘米
    rb = _ratio(base, ref)
    if rb is None:
        return None
    dim = 2 if e[0] == "area" else 3
    if abs(rb ** dim - e[1]) > 1e-6 * max(1.0, e[1]):
        return None       # 公顷这类非线性单位：宁可交模型也不硬算
    return _ratio(src_unit, base)


def _unit_after(text, pos):
    """数字后面紧跟的长度单位；没有就返回空串。"""
    rest = text[pos:pos + 6].lstrip()
    for u in sorted(_LEN_UNITS, key=len, reverse=True):
        if rest.startswith(u):
            return u
    return ""


def _qty_map(text):
    """抽出题干里的量（长/宽/高/底/边长…）。同名只取第一次出现。"""
    out = {}
    for m in _QTY.finditer(text):
        k, v, u = m.group(1), float(m.group(2)), _unit_after(text, m.end(2))
        if k not in out:
            out[k] = (v, u)
    return out


def geometry_value(text):
    """几何计算：只处理无圆周率、单位为同一单位且问法明确的题；除不尽且题干未指定小数位时交模型。"""
    return _dp_guard_str(_geometry_impl(text), text)


def _geometry_impl(text):
    """几何计算：只处理无圆周率、单位为同一单位且问法明确的题；否则 None。"""
    if text is None:
        return None
    t = str(text)
    shape = None
    for kw, code in _SHAPES:
        if kw in t:
            shape = code
            break
    if shape is None:
        return None

    ask_area = ("面积" in t or "占地" in t)
    ask_peri = ("周长" in t or "一圈" in t)
    ask_vol = ("体积" in t or "容积" in t)
    ask_surf = ("表面积" in t)
    # 表面积也算"面积"字样，必须先按表面积处理，避免被面积分支抢先
    if ask_surf:
        ask_area = False

    q = _qty_map(t)
    units = [u for _, u in q.values() if u]
    # 问句里的答案单位（平方…/立方…/升/毫升这一族）
    ans_units = [u for u in _UNITS if _UNITS[u][0] in ("area", "cap") and u in t]
    au = max(ans_units, key=lambda u: t.rfind(u)) if ans_units else None
    if au:
        fam = _UNITS[au][0]
        # 维度要对得上：问面积就不认"立方米"，问体积就不认"平方米"
        if (fam == "area" and not (ask_area or ask_surf)) or (fam == "cap" and not ask_vol):
            return None
        if len(units) < len(q):
            # 有的量写了单位、有的没写（或者全都没写）：题意不明，交模型
            return None
        # 参数单位与答案单位不同时先把参数统一换到答案单位隐含的长度单位再算：
        # "边长2米，面积是多少平方厘米" → 200 厘米 → 40000 平方厘米
        sc_of = {}
        for u in set(units):
            r = _res_len_map(u, au)
            if r is None:
                return None      # 公顷/加仑/跨族/怪单位：交模型，绝不硬算
            sc_of[u] = r
        q = {k: (v * sc_of[u], _RES_UNITS[au]) for k, (v, u) in q.items()}
    elif len(set(units)) > 1:
        # 没说答案单位时，参数混用单位一律不碰
        return None

    def g(*keys):
        vals = []
        for k in keys:
            if k not in q:
                return None
            vals.append(q[k][0])
        return vals

    if shape == "cube":
        a = g("棱长") or g("边长")
        if not a:
            return None
        a = a[0]
        if ask_vol:
            return _fmt(a ** 3)
        if ask_surf:
            return _fmt(6 * a * a)
        return None

    if shape == "cuboid":
        v = g("长", "宽", "高")
        if not v:
            return None
        l, w, h = v
        if ask_vol:
            return _fmt(l * w * h)
        if ask_surf:
            return _fmt(2 * (l * w + l * h + w * h))
        return None

    if shape == "square":
        a = g("边长") or g("长")
        if not a:
            return None
        a = a[0]
        if ask_area:
            return _fmt(a * a)
        if ask_peri:
            return _fmt(4 * a)
        return None

    if shape == "rect":
        v = g("长", "宽")
        if not v:
            return None
        l, w = v
        if ask_area:
            return _fmt(l * w)
        if ask_peri:
            return _fmt(2 * (l + w))
        return None

    if shape == "para":
        v = g("底", "高") or g("底边", "高")
        if not v:
            return None
        if ask_area:
            return _fmt(v[0] * v[1])
        return None

    if shape == "trapezoid":
        v = g("上底", "下底", "高")
        if not v:
            return None
        if ask_area:
            return _fmt((v[0] + v[1]) * v[2] / 2.0)
        return None

    if shape == "tri":
        v = g("底", "高") or g("底边", "高")
        if not v:
            return None
        if ask_area:
            return _fmt(v[0] * v[1] / 2.0)
        return None

    return None


# ----------------------------------------------------------------------
# 6. 几何判断题："正方形边长19，面积是361，对吗"
# 把断言改成问句交给几何计算，再和断言值比对；解析不了就交模型。
# ----------------------------------------------------------------------
_ASSERT = re.compile(r"(面积|周长|体积|表面积)\s*(?:是|为|等于)\s*(-?\d+(?:\.\d+)?)")
_TAIL = re.compile(r"[，,]?\s*(?:对吗|对不对|正确吗|是否正确|是吗)\s*$")


def judge_geometry(text):
    if text is None:
        return None
    s = str(text)
    m = _ASSERT.search(s)
    if not m:
        return None
    claim = float(m.group(2))
    ask = s[:m.start()] + m.group(1) + "是多少" + s[m.end():]
    ask = _TAIL.sub("", ask)
    v = _geometry_impl(ask)
    if v is None:
        return None
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return None
    return "对" if abs(fv - claim) < 1e-6 else "错"


if __name__ == "__main__":
    cases = [
        (convert_value, "3米等于多少厘米", "300"),
        (convert_value, "1小时等于多少分钟", "60"),
        (convert_value, "5千克等于多少克", "5000"),
        (convert_value, "2升等于多少毫升", "2000"),
        (convert_value, "1元等于多少角", "10"),
        (convert_value, "地球上最大的洋是", None),
        (convert_value, "计算机内部采用____进制", None),
        (judge_convert, "3米等于300厘米，对吗", "对"),
        (judge_convert, "1小时等于100分钟，对吗", "错"),
        (judge_convert, "钝角小于90度", None),
        (percent_value, "200的15%是多少", "30"),
        (percent_value, "80元打8折是多少钱", "64"),
        (percent_value, "100增加20%是多少", "120"),
        (percent_value, "100减少20%是多少", "80"),
        (percent_value, "正常成年人心率约每分钟多少次", None),
        (var_value, "已知 x=3，求 x+5", "8"),
        (var_value, "已知 a=10，求 100-a", "90"),
        (var_value, "已知 y=4，求 y*3", "12"),
        (multi_blank_value, "计算 12+8，以及计算 9-3", "20#6"),
        (multi_blank_value, "计算 53-7 的结果", None),
    ]
    f = 0
    for fn, text, want in cases:
        got = fn(text)
        ok = got == want
        if not ok:
            f += 1
        print(("OK   " if ok else "FAIL ") + f"{fn.__name__}('{text}') -> {got}  期望 {want}")
    print("\n失败数:", f)
