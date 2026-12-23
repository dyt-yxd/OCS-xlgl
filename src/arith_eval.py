# -*- coding: utf-8 -*-
"""
本地算术确定性校验（arith_eval）

为什么要有它：免费模型能推指针、能推宏，却在 "61+5=68 对吗" 这种题上稳定答错。
原因是模型对数字做的是"模式续写"而不是"计算"，多位数进位是它的天然弱项，
再叠加上题干自带一个错误结论（"=68"），它倾向顺着题干往下说。

本模块只用 Python 四则运算算一遍，算完对答案，零网络、零费用、零不确定性。
解析不确定时一律返回 None，退回模型路径，绝不硬猜。
"""
import re
from fractions import Fraction

# 全角转半角 + 常见运算符归一
_OP_MAP = {
    "＋": "+", "－": "-", "—": "-",
    "×": "*", "✕": "*", "x": "*", "X": "*",
    "÷": "/", "／": "/",
    "　": " ",
}


def _norm(s):
    if s is None:
        return ""
    s = str(s)
    out = []
    for ch in s:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:  # 全角字符
            ch = chr(code - 0xFEE0)
        out.append(_OP_MAP.get(ch, ch))
    return "".join(out)


def _apply(a, op, b):
    """只认 + - * / 四种，其余返回 None。"""
    try:
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "/":
            if b == 0:
                return None
            return a / b
    except Exception:
        return None
    return None


def _fmt(v):
    """数值转答案字符串：整数不带小数点，其余保留必要小数。"""
    if v is None:
        return None
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    s = ("%.6f" % v).rstrip("0").rstrip(".")
    return s


def _equal(a, b):
    return abs(a - b) < 1e-9


# ----------------------------------------------------------------------
# 多步 / 带括号算式（"37+63×15"、"（12+8）×3-10"）
#
# 为什么单独写一遍：原来的正则只认 "a op b" 两个数，遇到长算式会把前半截当成
# 整题（"计算 37+63×15" 会被截成 37+63 算成 100），这是硬答错，比交模型更糟。
# 所以先整串聚合，用 Fraction 精确算（不用 eval）；除不尽或语法不合法返回 None
# 交给模型；只抓到长算式一段时也禁止退回两数正则。
# ----------------------------------------------------------------------
_EXPR_CHARS = re.compile(r"[0-9.+\-*/()]+")
# 不是算式字符的一律当分隔符（中文说明、标点、空白都算），
# 这样题干尾部的"只输出答案""保留两位小数"不会把整串算式切坏。
_SEG = re.compile(r"[^0-9.+\-*/()]+")


def _expr_parts(s):
    """按非算式字符切段，只保留带数字的段（"计算 (37+63)×15 只输出答案" → ["(37+63)*15"]）。"""
    out = []
    for p in _SEG.split(str(s).replace("＝", "=")):
        p = p.strip()
        if p and any(ch.isdigit() for ch in p):
            out.append(p)
    return out


_TAG = re.compile(r"^\s*[(（]\s*\d{1,3}\s*[)）]\s*")


_CN_HINT = re.compile(r"\d\s*(?:加|减|乘|除)[去上以]?\s*\d")


def _cn_to_symbol(s):
    """把 "74加15乘5等于多少" 这类中文算式转成 "74+15*5"。
    只在整串除数字/运算符/括号/空白之外没有别的字时生效，别的一律返回 None 交模型。
    实测模型对这类题时对时错（53加17乘9 答 153，正确 206），能本地算的就别让它心算。"""
    t = str(s).strip()
    # 真实请求带壳："这是【填空题】。\n题目：(86加6)乘5等于多少\n只输出答案"
    idx = t.find("题目:")
    if idx >= 0:
        t = t[idx + len("题目:"):]
    t = re.sub(r"(?:只输出|只回答|只给出|仅输出|只需|请只)[^\n]*", "", t)
    t = re.sub(r"(?:[,，]?\s*(?:对吗|对不对|正确吗|是否正确|等于多少|是多少|等于几|"
               r"的结果|结果是多少|得多少))\s*$", "", t)
    t = t.replace("再", "")
    if not _CN_HINT.search(t):
        return None
    # 先换双字词（"减去/加上/乘以/除以"），再换单字，否则"减去"会变成"-去"
    for a, b in (("除以", "/"), ("乘以", "*"), ("减去", "-"), ("加上", "+"),
                 ("加", "+"), ("减", "-"), ("乘", "*"), ("除", "/")):
        t = t.replace(a, b)
    t = re.sub(r"\s+", "", t)
    if not re.fullmatch(r"[0-9+\-*/×÷（）().=\[\]]+", t):
        return None
    if not re.search(r"[+\-*/×÷]", t):
        return None
    return t


def _clean_expr(s):
    """题干里恰好只有一段纯算式时返回它；多段（多空/多题）、含等号、不合语法一律 None。"""
    t = _TAG.sub("", str(s)).replace("＝", "=")
    if t.count("=") or t.count("?"):
        return None          # 等式/问号由 judge/blank 自己拆，不做二次猜测
    # 题号（"1."）这类不含运算符的数字段自然被过滤掉
    parts = [p for p in _expr_parts(t) if re.search(r"[+\-*/]", p)]
    if len(parts) != 1:
        return None
    ex = parts[0]
    if not _EXPR_CHARS.fullmatch(ex):
        return None
    return ex


class _Poly:
    """递归下降：expr := term (('+'|'-') term)*；term := factor (('*'|'/') factor)*。"""

    def __init__(self, toks):
        self.t = toks
        self.i = 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else None

    def expr(self):
        v = self.term()
        if v is None:
            return None
        while True:
            p = self.peek()
            if p and p[0] == "o" and p[1] in "+-":
                self.i += 1
                r = self.term()
                if r is None:
                    return None
                v = v + r if p[1] == "+" else v - r
            else:
                return v

    def term(self):
        v = self.factor()
        if v is None:
            return None
        while True:
            p = self.peek()
            if p and p[0] == "o" and p[1] in "*/":
                self.i += 1
                r = self.factor()
                if r is None:
                    return None
                if p[1] == "*":
                    v = v * r
                else:
                    if r == 0:
                        return None
                    v = v / r
            else:
                return v

    def factor(self):
        p = self.peek()
        if p is None:
            return None
        if p[0] == "n":
            self.i += 1
            return p[1]
        if p[0] == "o" and p[1] == "(":
            self.i += 1
            v = self.expr()
            if v is None:
                return None
            q = self.peek()
            if not (q and q[0] == "o" and q[1] == ")"):
                return None
            self.i += 1
            return v
        if p[0] == "o" and p[1] in "+-":
            self.i += 1
            v = self.factor()
            if v is None:
                return None
            return v if p[1] == "+" else -v
        return None


def _tokens(t):
    out, i, n = [], 0, len(t)
    while i < n:
        ch = t[i]
        if ch.isdigit() or ch == ".":
            j = i
            while j < n and (t[j].isdigit() or t[j] == "."):
                j += 1
            try:
                out.append(("n", Fraction(t[i:j])))
            except (ValueError, ZeroDivisionError):
                return None
            i = j
        elif ch in "+-*/()":
            out.append(("o", ch))
            i += 1
        else:
            return None
    return out


def poly_value(expr):
    """精确求值，返回 Fraction；语法不合法或除零返回 None。"""
    if expr is None:
        return None
    toks = _tokens(str(expr))
    if not toks:
        return None
    p = _Poly(toks)
    v = p.expr()
    if v is None or p.i != len(toks):
        return None
    return v


def _frac_str(v):
    """Fraction 转答案串；分母含 2、5 以外的因子（除不尽）返回 None。"""
    if v is None:
        return None
    d, a, b = v.denominator, 0, 0
    while d % 2 == 0:
        d //= 2
        a += 1
    while d % 5 == 0:
        d //= 5
        b += 1
    if d != 1:
        return None
    k = max(a, b)
    scaled = v.numerator * (10 ** k) // v.denominator
    s = str(abs(scaled))
    neg = "-" if scaled < 0 else ""
    if k == 0:
        return neg + s
    if len(s) <= k:
        s = "0" * (k - len(s) + 1) + s
    s = s[:-k] + "." + s[-k:]
    s = s.rstrip("0").rstrip(".")
    return neg + (s or "0")


_CLAIM_NUM = re.compile(r"-?\d+(?:\.\d+)?")


def _claim_value(s):
    """断言值：右侧恰好只有一个纯数字段时返回 Fraction（"982，对吗" → 982）。"""
    parts = _expr_parts(s)
    if len(parts) != 1:
        return None
    t = parts[0]
    if not _CLAIM_NUM.fullmatch(t):
        return None
    return Fraction(t)


def _judge_poly(s):
    """判断题的多步路径："37+63×15=982，对吗"。"""
    cut, sepn = -1, 0
    for sep in ("=", "＝", "等于", "等於"):
        i = s.rfind(sep)
        if i > cut:
            cut, sepn = i, len(sep)
    if cut <= 0:
        return None
    left, right = s[:cut], s[cut + sepn:]
    ex = _clean_expr(left)
    if ex is None:
        return None
    v = poly_value(ex)
    if v is None:
        return None
    if _frac_str(v) is None:
        return None          # 真值除不尽，题干那个有限小数多半是约等于，别硬判
    claim = _claim_value(right)
    if claim is None:
        return None
    return "对" if v == claim else "错"


def _partial(s, m):
    """正则只抓到了长算式的一段：命中的前面或后面还连着运算符/括号。"""
    if re.search(r"[+\-*/×÷(]\s*$", s[:m.start()]):
        return True
    if re.match(r"\s*[+\-*/×÷(]", s[m.end():]):
        return True
    return False


_NUM = r"(\d+(?:\.\d+)?)"
_OP = r"([+\-*/×÷＋－])"

# 等式形式：a op b = c（= 或 等于）
_EQ_RE = re.compile(_NUM + r"\s*" + _OP + r"\s*" + _NUM + r"\s*(?:=|等于|等於)\s*" + _NUM)

# 填空形式：计算 a op b
_CALC_RE = re.compile(r"计算\s*" + _NUM + r"\s*" + _OP + r"\s*" + _NUM)

# 填空形式：a op b = ?（问号）
_ASK_RE = re.compile(_NUM + r"\s*" + _OP + r"\s*" + _NUM + r"\s*(?:=|等于)\s*(?:[?？]|多少|几)")


def _calc_of_eq(m):
    a = float(m.group(1))
    op = _OP_MAP.get(m.group(2), m.group(2))
    b = float(m.group(3))
    c = float(m.group(4))
    v = _apply(a, op, b)
    if v is None:
        return None
    return _equal(v, c)


def judge_arith(text):
    """判断题：题干形如 "61+5等于68，对吗"。
    算式成立返回 "对"，不成立返回 "错"，不是这种形式返回 None。
    """
    s = _norm(text)
    r = _judge_remainder(s)
    if r is not None:
        return r
    v = _judge_poly(s)
    if v is not None:
        return v
    # "74加15乘5=149，对吗"：中文运算符先转符号再判，和符号写法同一套逻辑
    cn = _cn_to_symbol(s)
    if cn is not None and "=" in cn:
        v = _judge_poly(cn)
        if v is not None:
            return v
    m = _EQ_RE.search(s)
    if not m:
        return None
    if _partial(s, m):
        return None          # 只是长算式的一段，不硬判
    ok = _calc_of_eq(m)
    if ok is None:
        return None
    return "对" if ok else "错"


_REM_WORD = re.compile(r"余数|余几|余多少")
_REM_DIV = re.compile(r"(\d+)\s*(?:÷|/|除以)\s*(\d+)")
_REM_EQ = re.compile(r"(\d+)\s*(?:÷|/|除以)\s*(\d+)\s*的?余数\s*(?:是|为|等于)\s*(\d+)")
_FRAC_EXPR = re.compile(r"\d+/\d+")


def _frac_plain(v):
    """Fraction 直接写成 "分子/分母"（用于真分数运算的答案）。"""
    if v is None:
        return None
    if v.denominator == 1:
        return str(v.numerator)
    return "%d/%d" % (v.numerator, v.denominator)


def _judge_remainder(s):
    """"17÷5 的余数是 2，对吗" → 对/错；不是这种形式返回 None。"""
    m = _REM_EQ.search(s)
    if not m:
        return None
    a, b, c = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if b == 0:
        return None
    return "对" if a % b == c else "错"


def blank_arith(text):
    """填空题：题干形如 "计算 78+49 的结果" / "78+49=?"。
    返回算出的答案字符串；不是纯算式返回 None。
    多空题（题干里有不止一个算式）一律返回 None，交给模型按 # 分隔作答。
    """
    s = _norm(text)
    # 数列/级数语义不能按普通算式截取：例如"首项为1，公比为1/2的等比数列前5项和"
    # 会被截出 1/2 误答成 0.5。整题交给大学引擎/模型，本地算术不猜。
    if re.search(r"等比数列|等差数列|数列|首项|公比|公差|"
                 r"前\s*(?:\d+|[一二三四五六七八九十]+)\s*项(?:和|的和)?|级数", s):
        return None
    # 竖线行列式 |a b; c d|：竖线内的负数元素（如 -2）会被当成独立算式误提取，
    # 行列式统一交大学引擎/模型处理，本地算术不碰竖线分号格式
    if re.search(r"\|[^|]*;[^|]*\|", s):
        return None
    # 括号内是逗号分隔的多个数字（向量/坐标/序列，如 (1,6,3)、(6,-1,0)）：逗号会被算式
    # 分段器当成分隔符，括号里的负数（-1）会被孤立成一个"算式"误算出 -1。这类结构不是
    # 算术表达式，本地算术整体放弃，交给 _newgen_guard 的向量/点积规则或模型处理。
    if re.search(r"[（(]\s*-?\d+(?:\s*[,，]\s*-?\d+)+\s*[）)]", s):
        return None
    # "2/5 等于百分之几" / "把 3/4 化成百分数"：算的是 2÷5=0.4、3÷4=0.75，
    # 但问的是百分数（40、75）。本地直接给小数就是错的，这类整题交模型。
    if (re.search(r"百分之[几多少]", s) or "百分数" in s) and (
            re.search(r"\d\s*/\s*\d", s) or "÷" in s or "除以" in s):
        return None
    # "17÷5 的余数是多少"：问的是余数，绝不能按普通除法算出商 3.4
    if _REM_WORD.search(s):
        m = _REM_DIV.search(s)
        if not m:
            return None          # 提到余数但认不出除式：交模型，不当成普通除法
        a, b = int(m.group(1)), int(m.group(2))
        if b == 0:
            return None
        return str(a % b)
    # "74加15乘5" 这类中文运算符算式：先转符号本地算，别让模型心算（模型会答 153 这种）
    cn = _cn_to_symbol(s)
    if cn is not None and "=" not in cn:
        v = poly_value(cn)
        r = _frac_str(v)
        if r is not None:
            return r
        if v is not None and len(_FRAC_EXPR.findall(cn)) >= 2:
            return _frac_plain(v)
    ex = _clean_expr(s)
    if ex is not None:
        # 整串就是一个算式：一次算完，绝不用两数正则去截断
        v = poly_value(ex)
        r = _frac_str(v)
        if r is None and v is not None and len(_FRAC_EXPR.findall(ex)) >= 2:
            # "1/2+1/3" 这类真分数运算：除不尽时按分数写答案，比给循环小数稳
            return _frac_plain(v)
        return r
    m = _CALC_RE.search(s) or _ASK_RE.search(s)
    if not m:
        return None
    if _partial(s, m):
        return None          # 长算式被截了一段，交模型
    hits = _CALC_RE.findall(s) or _ASK_RE.findall(s)
    if not hits:
        return None
    if len(hits) > 1:
        return None
    a = float(hits[0][0])
    op = _OP_MAP.get(hits[0][1], hits[0][1])
    b = float(hits[0][2])
    return _fmt(_apply(a, op, b))


def _option_value(text):
    """一个选项文字形如 "8×7=56"：算式成立返回 True，不成立返回 False，解析不了返回 None。"""
    s = _norm(text)
    m = _EQ_RE.search(s)
    if m and not _partial(s, m):
        return _calc_of_eq(m)
    # "37+63×15=982" 这种多步算式，_EQ_RE 只认两个数、而且容易只截到后半段，
    # 之前直接判"解析不了"会让整道多选交模型、漏掉正确项。这里补一条多步判断。
    r = _judge_poly(s)
    if r == "对":
        return True
    if r == "错":
        return False
    return None


def multi_arith(options):
    """多选题：选项全部是 "a op b = c" 形式的算式时，本地逐项验证后返回正确字母串。
    只要有一个选项解析不了，就整体返回 None（不猜）。
    """
    if not options or len(options) < 2:
        return None
    letters = "ABCDEFGH"
    good = []
    for i, item in enumerate(options):
        if isinstance(item, (tuple, list)):
            if len(item) < 2:
                return None
            letter, otext = item[0], item[1]
        else:
            if i >= len(letters):
                return None
            letter, otext = letters[i], item
        v = _option_value(otext)
        if v is None:
            return None
        if v:
            good.append(letter)
    if not good:
        return None
    return "".join(sorted(set(good)))


# ----------------------------------------------------------------------
# 自测：python arith_eval.py
# ----------------------------------------------------------------------
if __name__ == "__main__":
    cases = [
        ("53-22等于31，对吗", "对"),
        ("61+5等于68，对吗", "错"),
        ("72+25等于94，对吗", "错"),
        ("13+2等于17，对吗", "错"),
        ("13 是质数", None),
        ("所有的金属在常温下都是固体", None),
    ]
    for text, want in cases:
        got = judge_arith(text)
        print(("OK " if got == want else "FAIL ") + f"{text} -> {got} (期望 {want})")

    for text, want in [
        ("计算 78+49 的结果", "127"),
        ("计算 53-7 的结果", "46"),
        ("计算 4×5 的结果", "20"),
        ("计算 96-45 的结果", "51"),
        ("地球上最大的洋是", None),
    ]:
        got = blank_arith(text)
        print(("OK " if got == want else "FAIL ") + f"{text} -> {got} (期望 {want})")

    opts = [("A", "8×7=56"), ("B", "19+18=37"), ("C", "9×3=27"), ("D", "25+22=48")]
    print("multi ->", multi_arith(opts), "(期望 ABCD)")
    opts2 = [("A", "2×9=18"), ("B", "30+19=49"), ("C", "12+24=36"), ("D", "47-3=43")]
    print("multi2 ->", multi_arith(opts2), "(期望 ABCD)")
    opts3 = [("A", "6×5=29"), ("B", "16-7=9"), ("C", "8×5=42"), ("D", "4×7=28")]
    print("multi3 ->", multi_arith(opts3), "(期望 BD)")
    opts4 = [("A", "键盘"), ("B", "CPU")]
    print("multi4(非算式) ->", multi_arith(opts4), "(期望 None)")
