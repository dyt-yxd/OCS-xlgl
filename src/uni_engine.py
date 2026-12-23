# -*- coding: utf-8 -*-
"""
OCS 大学计算引擎（本地确定性，零模型、零成本）
从纯题干解析结构化数据，用 Python 精确计算：
  求导 / 定积分 / 极限 / 矩阵乘法 / 行列式 / 可逆判定 / 排列组合 / 离散期望
严格对齐 hard_bank 生成的题干格式；任何一步解析不确定就返回 None，绝不硬猜。
计算函数在本模块内独立实现，与 hard_bank 不共用，便于交叉发现错误。
"""
import re
import os
import math
from fractions import Fraction
from decimal import Decimal, ROUND_HALF_UP
from math import comb, perm


# 生产入口在导入期就把 sympy 备好，避免第一道极限题在 R7 里现导 2.5 秒、
# 把单题 3 秒预算吃光。OCS_LIMIT_NO_PREWARM=1 供不持有 sympy 的常驻 worker
# 与“导入不触碰 sympy”的回归测试使用。
if not os.environ.get("OCS_LIMIT_NO_PREWARM"):
    try:
        import sympy as _sympy_preload  # noqa: F401
    except Exception:
        pass


# OCS 拼装的题型标签只属于界面，不属于题干。真实 relay 的 content 常以
# “【填空题】2∫...” 直达 solve；必须在任何分支识别前剥离，否则整题边界
# 守卫和所有子式解析都会把标签当成题干的一部分而丢外层运算或直接失配。
_QUESTION_TYPE_LABELS = (
    "填空题", "单选题", "多选题", "判断题", "计算题",
    "选择题", "解答题", "证明题", "简答题", "应用题", "综合题",
)
_QUESTION_LABEL_RE = re.compile(
    r"^\s*[【\[]\s*(?:" + "|".join(_QUESTION_TYPE_LABELS) + r")\s*[】\]]\s*"
)


def _strip_question_label(q):
    """剥离前导题型标签（可重复），保留其后正文。"""
    s = str(q)
    while True:
        m = _QUESTION_LABEL_RE.match(s)
        if not m:
            break
        s = s[m.end():].lstrip()
    return s


# ----------------------------------------------------------------------
# 解析：矩阵 [a,b; c,d]
# ----------------------------------------------------------------------
def _parse_matrix_row(vals):
    """矩阵行元素：纯整数保持 int，含分数/小数时转 Fraction（精确）。"""
    row = []
    for v in vals:
        if "/" in v or "." in v:
            val = _parse_frac(v)
        else:
            try:
                val = int(v)
            except ValueError:
                val = None
        if val is None:
            return None
        row.append(val)
    return row or None


def parse_matrix(seg):
    body = seg.strip()
    if not (body.startswith("[") and body.endswith("]")):
        return None
    try:
        inner = body[1:-1].strip()
        if inner.startswith("["):
            # 嵌套行格式 [[a,b],[c,d]]：逐个抓内层 [...]，按逗号或空白分列
            row_segs = re.findall(r"\[([^\[\]]*)\]", inner)
            if not row_segs:
                return None
            out = []
            for rs in row_segs:
                vals = [v for v in re.split(r"[,\s]+", rs.strip()) if v]
                row = _parse_matrix_row(vals)
                if row is None:
                    return None
                out.append(row)
            return out
        # 扁平格式 [a,b;c,d]：分号分行，逗号或空白分列
        rows = []
        for row in inner.split(";"):
            vals = [v for v in re.split(r"[,\s]+", row.strip()) if v]
            parsed = _parse_matrix_row(vals)
            if parsed is None:
                return None
            rows.append(parsed)
        return rows
    except Exception:
        return None


def find_matrices(q):
    # 嵌套分支匹配 [[...],[...]]；扁平分支匹配 [0-9, ;+-]
    segs = re.findall(r"\[\s*(?:\[[^\[\]]*\]\s*,?\s*)+\]|\[[0-9,\s;+\-./]+\]", q)
    return [m for m in (parse_matrix(seg) for seg in segs) if m is not None]


def find_vertical_matrices(q):
    # 竖线行列式 |a b; c d|：成对竖线、分号分行、空白/逗号分列；只认纯整数方阵，
    # 含分号才匹配，避免把绝对值 |x|、|-3| 误判成矩阵
    out = []
    for body in re.findall(r"\|([^|]*;[^|]*)\|", q):
        rows, ok = [], True
        for row in re.split(r"\s*;\s*", body.strip()):
            vals = [v for v in re.split(r"[,\s]+", row.strip()) if v]
            try:
                rows.append([int(v) for v in vals])
            except ValueError:
                ok = False
                break
        if not ok or not rows:
            continue
        if len(rows) != len(rows[0]) or any(len(r) != len(rows[0]) for r in rows):
            continue
        out.append(rows)
    return out


# ----------------------------------------------------------------------
# 解析：多项式字符串 -> 系数列表（coeff[i] = x^i 系数）
# ----------------------------------------------------------------------
def parse_poly(text):
    t = text.replace(" ", "").replace("−", "-")
    if not t or re.search(r"[a-wyzA-WYZ]", t):   # 含 x 以外字母（如 sin/ln）不处理
        return None
    coeff = {}
    for term in re.findall(r"[+-]?[^+-]+", t):
        if not term:
            continue
        try:
            if "x" not in term:
                coeff[0] = coeff.get(0, 0) + int(term)
                continue
            left, _, right = term.partition("x")
            if left in ("", "+"):
                c = 1
            elif left == "-":
                c = -1
            else:
                c = int(left)
            p = 1 if right == "" else int(right.lstrip("^"))
            coeff[p] = coeff.get(p, 0) + c
        except Exception:
            return None
    if not coeff:
        return None
    return [coeff.get(i, 0) for i in range(max(coeff) + 1)]


def parse_poly_expr(text):
    """多项式表达式展开（整数/分数/小数系数、隐式乘法、括号、非负整数次幂）。
    如 "16x^2(x-1)^2" -> [0, 0, 16, -32, 16]；解析失败返回 None。"""
    t = str(text)
    # 直接支持 \frac{a}{b}/\dfrac{a}{b} 形式的有理数系数（嵌套只处理纯数字分子分母）
    for _ in range(100):
        nt = re.sub(r"\\[dt]?frac\s*\{(-?\d+(?:\.\d+)?)\}\s*\{(\d+(?:\.\d+)?)\}", r"\1/\2", t)
        if nt == t:
            break
        t = nt
    t = t.replace(" ", "").replace("−", "-").replace("*", "").replace("·", "")
    if not t or not re.fullmatch(r"[0-9x+\-^()/.]+", t):
        return None

    def trim(p):
        q = list(p)
        while len(q) > 1 and q[-1] == 0:
            q.pop()
        return q or [0]

    def add(a, b, sign=1):
        n = max(len(a), len(b))
        return trim([(a[i] if i < len(a) else 0) + sign * (b[i] if i < len(b) else 0)
                     for i in range(n)])

    def mul(a, b):
        out = [0] * (len(a) + len(b) - 1)
        for i, ca in enumerate(a):
            for j, cb in enumerate(b):
                out[i + j] += ca * cb
        return trim(out)

    def power(a, k):
        out = [1]
        for _ in range(k):
            out = mul(out, a)
        return out

    n = len(t)
    pos = 0

    def factor():
        nonlocal pos
        sign = 1
        while pos < n and t[pos] in "+-":
            if t[pos] == "-":
                sign = -sign
            pos += 1
        if pos >= n:
            raise ValueError
        if t[pos] == "(":
            pos += 1
            v = expr()
            if pos >= n or t[pos] != ")":
                raise ValueError
            pos += 1
        elif t[pos] == "x":
            pos += 1
            v = [0, 1]
        elif t[pos].isdigit() or t[pos] == ".":
            j = pos
            while j < n and (t[j].isdigit() or t[j] == "."):
                j += 1
            try:
                num = Fraction(t[pos:j])
            except (ValueError, ZeroDivisionError):
                raise ValueError
            pos = j
            # 支持 1/3x^3 这类分数系数；分母只接受紧跟的数字（不是 x 或括号）
            if pos < n and t[pos] == "/":
                j2 = pos + 1
                while j2 < n and (t[j2].isdigit() or t[j2] == "."):
                    j2 += 1
                if j2 == pos + 1:
                    raise ValueError
                try:
                    den = Fraction(t[pos + 1:j2])
                except (ValueError, ZeroDivisionError):
                    raise ValueError
                if den == 0:
                    raise ValueError
                num = num / den
                pos = j2
            v = [num]
        else:
            raise ValueError
        if pos < n and t[pos] == "^":
            pos += 1
            if pos < n and t[pos] == "(":
                pos += 1
                j = pos
                while j < n and t[j].isdigit():
                    j += 1
                if j >= n or t[j] != ")" or j == pos:
                    raise ValueError
                k = int(t[pos:j])
                pos = j + 1
            else:
                j = pos
                while j < n and t[j].isdigit():
                    j += 1
                if j == pos:
                    raise ValueError
                k = int(t[pos:j])
                pos = j
            if k > 20:
                raise ValueError
            v = power(v, k)
        if sign < 0:
            v = [-c for c in v]
        return v

    def term():
        nonlocal pos
        v = factor()
        while pos < n and t[pos] not in "+-)^":
            v = mul(v, factor())
        return v

    def expr():
        nonlocal pos
        v = term()
        while pos < n and t[pos] in "+-":
            op = t[pos]
            pos += 1
            rhs = term()
            v = add(v, rhs, 1 if op == "+" else -1)
        return v

    try:
        out = expr()
        if pos != n:
            return None
        return trim(out)
    except (ValueError, IndexError):
        return None


# ----------------------------------------------------------------------
# 独立计算
# ----------------------------------------------------------------------
def eval_poly(coeff, x):
    return sum(c * x ** i for i, c in enumerate(coeff))


def deriv_coeff(coeff):
    return [coeff[i] * i for i in range(1, len(coeff))] or [0]


def det2(m):
    return m[0][0] * m[1][1] - m[0][1] * m[1][0]


def det3(m):
    return (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
            - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
            + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))


def determinant(m):
    n = len(m)
    if n == 2:
        return det2(m)
    if n == 3:
        return det3(m)
    return None


def matmul(A, B):
    if len(A[0]) != len(B):
        return None
    n, k, m = len(A), len(B), len(B[0])
    return [[sum(A[i][t] * B[t][j] for t in range(k)) for j in range(m)]
            for i in range(n)]


def integral_value(coeff, a, b):
    # 原函数（常数项 0），用分数精确计算避免浮点
    from fractions import Fraction
    F = [Fraction(0)] + [Fraction(c) / (i + 1) for i, c in enumerate(coeff)]

    def Fv(x):
        return sum(c * x ** i for i, c in enumerate(F))

    r = Fv(b) - Fv(a)
    return int(r) if r.denominator == 1 else r


# ----------------------------------------------------------------------
# 解析辅助：中文数字、行列位置、求值点、被积表达式/区间
# 原则：每种信息都允许多种写法，但只要抓出两个互相矛盾的候选，就判定歧义、返回 None
# ----------------------------------------------------------------------
CN_DIGIT = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
            "六": 6, "七": 7, "八": 8, "九": 9}


def cn_num(s):
    s = str(s).strip().replace("两", "二")
    if s.isdigit():
        return int(s)
    if s in CN_DIGIT:
        return CN_DIGIT[s]
    if "十" in s:
        left, _, right = s.partition("十")
        a = CN_DIGIT.get(left, 1) if left else 1
        b = CN_DIGIT.get(right, 0) if right else 0
        return a * 10 + b
    return None


ROW_K = r"(\d+|[一二三四五六七八九十]+)"


def find_pos(q):
    """抓 (行, 列)：第1行第2列 / 第一行第二列 / (1,2) 元 / (2,1) 位置"""
    cands = set()
    for m in re.finditer(r"第\s*%s\s*行\s*第\s*%s\s*列" % (ROW_K, ROW_K), q):
        i, j = cn_num(m.group(1)), cn_num(m.group(2))
        if i and j:
            cands.add((i, j))
    for m in re.finditer(r"\(\s*(-?\d+)\s*,\s*(-?\d+)\s*\)", q):
        cands.add((int(m.group(1)), int(m.group(2))))
    return cands.pop() if len(cands) == 1 else None


def find_point(q):
    """抓求导的求值点：f'(2) / 在 x=2 处 / |_{x=1} / 当 x=2"""
    cands = set()
    for pat in (r"f'\s*\(\s*(-?\d+)\s*\)",
                r"y'\s*\(\s*(-?\d+)\s*\)",
                r"_\s*\{\s*x\s*=\s*(-?\d+)\s*\}",
                r"在\s*x\s*=\s*(-?\d+)",
                r"当\s*x\s*=\s*(-?\d+)",
                r"x\s*=\s*(-?\d+)\s*(?:处|时)"):
        for m in re.finditer(pat, q):
            cands.add(int(m.group(1)))
    return cands.pop() if len(cands) == 1 else None


EXPR_TAIL = r"(?:\s*(?:，|,|。|；|;|在|求|则|且|时|的|取得|极|使得|$))"


def find_func_poly(q):
    """抓 f(x)=... 或 y=... 里的多项式；多个不同表达式即视为歧义"""
    raws = []
    m = re.search(r"f\s*\(\s*x\s*\)\s*=\s*(.+?)" + EXPR_TAIL, q)
    if m:
        raws.append(m.group(1))
    m = re.search(r"y\s*=\s*(.+?)" + EXPR_TAIL, q)
    if m:
        raws.append(m.group(1))
    polys = set()
    for r0 in raws:
        c = parse_poly(r0) or parse_poly_expr(r0.strip())
        if c:
            polys.add(tuple(c))
    return list(polys.pop()) if len(polys) == 1 else None


def find_int_poly(q):
    """抓被积函数：∫(expr)dx / 被积函数为 expr / 函数 expr 在…上的定积分"""
    raws = []
    m = re.search(r"∫\s*(?:_\s*\{?\s*-?\d+\s*\}?\s*\^\s*\{?\s*-?\d+\s*\}?)?\s*"
                  r"\(([^()]+)\)\s*d\s*x", q)
    if m:
        raws.append(m.group(1))
    m = re.search(r"被积函数\s*(?:为|是|：|:)?\s*([^，,。；;]+)", q)
    if m:
        raws.append(m.group(1))
    m = re.search(r"函数\s*(.+?)\s*(?:在|上|的)", q)
    if m:
        raws.append(m.group(1))
    body = _integrand_body(q)
    if body:
        raws.append(body)
    polys = set()
    for r0 in raws:
        r0 = _strip_outer_parens(r0.strip())
        c = parse_poly(r0) or parse_poly_expr(r0)
        if c:
            polys.add(tuple(c))
    return list(polys.pop()) if len(polys) == 1 else None


def find_int_bounds(q):
    """抓积分区间：[a,b] / ∫_a^b / 从 a 到 b"""
    cands = set()
    for m in re.finditer(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", q):
        cands.add((int(m.group(1)), int(m.group(2))))
    for m in re.finditer(r"∫\s*_\s*\{?\s*(-?\d+)\s*\}?\s*\^\s*\{?\s*(-?\d+)\s*\}?", q):
        cands.add((int(m.group(1)), int(m.group(2))))
    for m in re.finditer(r"从\s*(-?\d+)\s*到\s*(-?\d+)", q):
        cands.add((int(m.group(1)), int(m.group(2))))
    return cands.pop() if len(cands) == 1 else None


def _is_terminating_fraction(v):
    """分数能否写成有限小数（分母约去 2/5 后为 1）。"""
    den = v.denominator
    for p in (2, 5):
        while den % p == 0:
            den //= p
    return den == 1


def _num_out(v):
    """Fraction -> int（整数）/ float（有限小数）/ Fraction（循环小数）。

    循环小数不在这里转 float，留给输出层按题干决定写分数还是按位数取整。
    """
    if isinstance(v, Fraction):
        if v.denominator == 1:
            return int(v)
        return float(v) if _is_terminating_fraction(v) else v
    return v


def _frac_text(v):
    """Fraction -> 整数字符串或分数文本（用于坐标、多空答案等字符串输出）。"""
    v = Fraction(v)
    if v.denominator == 1:
        return str(v.numerator)
    return "%d/%d" % (v.numerator, v.denominator)


def _is_globally_concave_up(expr):
    """选项函数是否在全定义域为凹（f''>0）；无法确定返回 None。"""
    s = str(expr).strip().strip("$").replace(" ", "")
    s = re.sub(r"^y=", "", s).replace("\\,", "").replace("\\!", "")
    # 指数函数 e^{kx}：f''=k²e^{kx}>0 恒成立
    if re.fullmatch(r"e\^\{?-?[0-9]*x\}?", s):
        return True
    # sin/cos 二阶导变号；ln(1+x²) 二阶导在 |x|>1 变负
    if re.fullmatch(r"\\?(?:sin|cos)x", s):
        return False
    if re.fullmatch(r"\\?ln\(1\+x\^2\)", s):
        return False
    coeff = parse_poly_expr(s)
    if coeff is None:
        return None
    d2 = [coeff[i] * i * (i - 1) for i in range(2, len(coeff))]
    while d2 and d2[-1] == 0:
        d2.pop()
    if len(d2) == 1:
        return d2[0] > 0
    if len(d2) == 2:
        return False       # 二阶导为一次式，必变号
    return None


def _safe_out(v):
    """Fraction -> 数值；循环小数保留 Fraction，由输出层按题干格式转换。"""
    return _num_out(v) if isinstance(v, Fraction) else v


def format_scalar_answer(value, q=""):
    """按题干偏好把一个标量答案转成最终文本。

    - 循环小数且题干没要求小数位数：写最简分数 p/q；有限小数仍写小数；
    - 题干要求“保留 N 位小数/精确到…”：按 N 位四舍五入；
    - 其他类型保持 str(value)。
    """
    text = str(q or "")
    digits = None
    # 支持“保留2位小数”“保留三位小数”“保留小数点后2位”“精确到小数点后两位”等写法。
    m = re.search(
        r"保留\s*(?:小数点后)?\s*(\d+|[零一二两三四五六七八九十]+)\s*位(?:\s*小数)?",
        text,
    )
    if not m:
        m = re.search(
            r"精确到\s*(?:小数点后)?\s*(\d+|[零一二两三四五六七八九十]+)\s*位",
            text,
        )
    if m:
        digits = cn_num(m.group(1))
    else:
        m = re.search(r"精确到\s*(0\.\d+)", text)
        if m:
            digits = len(m.group(1).split(".", 1)[1])

    if isinstance(value, Fraction):
        if digits is not None:
            dec = (Decimal(value.numerator) / Decimal(value.denominator)).quantize(
                Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
            return format(dec, "f")
        if value.denominator == 1:
            return str(value.numerator)
        if _is_terminating_fraction(value):
            return str(float(value))
        return _frac_text(value)
    if digits is not None and isinstance(value, (int, float)) and not isinstance(value, bool):
        dec = Decimal(str(value)).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
        return format(dec, "f")
    if digits is not None and isinstance(value, str):
        # 坐标/多空字符串：只格式化能确定为数值或分数的 token，保留 #、括号、
        # 逗号及“极大值/极小值”“a=?;b=?”等文字，避免整串 float() 造成误伤。
        frac_re = re.compile(
            r"(?<![A-Za-z0-9_^./])([+-]?\d+(?:\.\d+)?/\d+(?:\.\d+)?)(?![A-Za-z0-9_./])"
        )
        num_re = re.compile(
            r"(?<![A-Za-z0-9_^./])([+-]?\d+(?:\.\d+)?)(?![A-Za-z0-9_./])"
        )

        def fmt_dec(d):
            return format(d.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP), "f")

        def repl_frac(mo):
            num_s, den_s = mo.group(1).split("/", 1)
            try:
                dnum = Decimal(num_s)
                dden = Decimal(den_s)
                if dden == 0:
                    return mo.group(0)
                return fmt_dec(dnum / dden)
            except Exception:
                return mo.group(0)

        def repl_num(mo):
            try:
                return fmt_dec(Decimal(mo.group(1)))
            except Exception:
                return mo.group(0)

        s = frac_re.sub(repl_frac, value)
        return num_re.sub(repl_num, s)
    return str(value)


def _parse_frac(s):
    """解析分数串，允许分母带负号（如 '1/-2' = -1/2）；非法或除零返回 None。"""
    s = str(s).strip()
    mm = re.fullmatch(r"(-?\d+)\s*/\s*(-?\d+)", s)
    if mm:
        d = int(mm.group(2))
        if d == 0:
            return None
        return Fraction(int(mm.group(1)), d)
    try:
        return Fraction(s)
    except Exception:
        return None


def _solve_inflection_param(q):
    """已知拐点 (x0,y0) 在 y=ax^3±bx^2 上，反解 a,b；只认这一种确定性题型。"""
    if "拐点" not in q:
        return None
    qn = re.sub(r"\s+", "", q)
    mc = re.search(r"y=a(?:x\^3|x³)([+-])b(?:x\^2|x²)", qn)
    if not mc:
        return None
    mp = re.search(r"\(([+-]?\d+(?:\.\d+)?(?:/\d+)?),([+-]?\d+(?:\.\d+)?(?:/\d+)?)\)", qn)
    if not mp:
        return None
    x0 = _parse_frac(mp.group(1))
    y0 = _parse_frac(mp.group(2))
    if x0 is None or y0 is None or x0 == 0:
        return None
    # y''=6ax+2sb，y(x0)=y0；联立得 a=-y0/(2x0^3)，b=-3ax0/s
    a = -y0 / (2 * x0 ** 3)
    s = 1 if mc.group(1) == "+" else -1
    b = -3 * a * x0 / s
    if a == 0 or b == 0:
        return None
    return {"value": "a=%s;b=%s" % (_frac_text(a), _frac_text(b))}


def _solve_trig_extremum(q):
    """f(x)=a cos/sin x + c cos/sin 3x 在 x=kπ/n 取极值：由 f'=0 解 a、f'' 判类型。"""
    if "极值" not in q or not ("cos" in q or "sin" in q):
        return None
    qn = re.sub(r"\s+", "", str(q)).replace("（", "(").replace("）", ")")
    mt = re.search(
        r"f\(x\)=a(cos|sin)(?:\(x\)|x)([+-])(?:\(?(\d+(?:\.\d+)?(?:/\d+)?)\)?\*?)?\1(?:\(3x\)|3x)",
        qn,
    )
    sign_a = "+"
    if mt:
        fn, sign_c_s, num_s = mt.group(1), mt.group(2), mt.group(3)
    else:
        # 换序写法：f(x)=c cos 3x + a cos x（符号表示 a 项前的符号）
        ms = re.search(
            r"f\(x\)=([+-]?)(?:\(?(\d+(?:\.\d+)?(?:/\d+)?)\)?\*?)?"
            r"(cos|sin)(?:\(3x\)|3x)([+-])a\3(?:\(x\)|x)",
            qn,
        )
        if not ms:
            return None
        sign_c_s, num_s, fn, sign_a = (
            ms.group(1), ms.group(2), ms.group(3), ms.group(4)
        )
    c = _parse_frac(num_s) if num_s else Fraction(1)
    if c is None:
        return None
    if sign_c_s == "-":
        c = -c
    # 支持负角度，如 x=-π/3。
    ma = re.search(r"x=\(?([+-]?)(\d*)(?:π|pi|pai)(?:/(\d+))?\)?", qn)
    if not ma:
        return None
    ang_sign = -1 if ma.group(1) == "-" else 1
    k_ang = int(ma.group(2)) if ma.group(2) else 1
    n_ang = int(ma.group(3)) if ma.group(3) else 1
    if n_ang <= 0:
        return None
    ang = ang_sign * math.pi * k_ang / n_ang
    sinx, cosx = math.sin(ang), math.cos(ang)
    if fn == "cos":
        if abs(sinx) < 1e-12:
            return None
        sin2 = Fraction(sinx * sinx).limit_denominator(1000)
        # 只接受精确有理数：π/8、π/12 等的 sin² 是无理数，近似后会给出
        # 看似精确的错误分数，必须拒绝而不是硬凑答案。
        if abs(float(sin2) - sinx * sinx) >= 1e-12:
            return None
        # sin3x/sinx = 3-4sin²x
        a_coeff = -3 * c * (3 - 4 * sin2)
        f2 = -float(a_coeff) * cosx - 9 * float(c) * math.cos(3 * ang)
    else:
        if abs(cosx) < 1e-12:
            return None
        cos2 = Fraction(cosx * cosx).limit_denominator(1000)
        if abs(float(cos2) - cosx * cosx) >= 1e-12:
            return None
        # cos3x/cosx = 4cos²x-3
        a_coeff = -3 * c * (4 * cos2 - 3)
        f2 = -float(a_coeff) * sinx - 9 * float(c) * math.sin(3 * ang)
    if abs(f2) < 1e-9:
        return None
    # 换序题里 a 项前的符号可能为负：A*F(x) = (sign_a * a)*F(x)。
    a = a_coeff if sign_a == "+" else -a_coeff
    ask_type = bool(re.search(
        r"(?:极大值还是极小值|极小值还是极大值|极大值/极小值|极大值或极小值)", qn
    )) or len(re.findall(r"_{2,}", qn)) >= 2
    if ask_type:
        return {"value": "%s#%s" % (_frac_text(a), "极小值" if f2 > 0 else "极大值")}
    return {"value": _frac_text(a)}


def _interval_endpoint_value(s):
    """区间端点转 float：支持整数、分数、小数、±√n（以及 2√n、√n/m）。"""
    t = str(s).strip().replace(" ", "").replace("−", "-")
    if not t:
        return None
    if t in ("∞", "+∞", "inf"):
        return math.inf
    if t in ("-∞", "-inf"):
        return -math.inf
    # 立方根单独识别，避免 ∛2 被拆成“3 倍 √2”。
    mc = re.fullmatch(
        r"([+-]?)(\d*(?:\.\d+)?)∛(\d+(?:\.\d+)?)(?:/(\d+(?:\.\d+)?))?", t
    )
    if mc:
        sign = -1 if mc.group(1) == "-" else 1
        coeff = float(mc.group(2)) if mc.group(2) else 1.0
        base = float(mc.group(3))
        den = float(mc.group(4)) if mc.group(4) else 1.0
        if base < 0 or den == 0:
            return None
        return sign * coeff * (base ** (1.0 / 3.0)) / den
    mr = re.fullmatch(r"([+-]?)(\d*(?:\.\d+)?)(?:√|sqrt)(\d+(?:\.\d+)?)(?:/(\d+(?:\.\d+)?))?", t)
    if mr:
        sign = -1 if mr.group(1) == "-" else 1
        coeff = float(mr.group(2)) if mr.group(2) else 1.0
        den = float(mr.group(4)) if mr.group(4) else 1.0
        if den == 0:
            return None
        return sign * coeff * math.sqrt(float(mr.group(3))) / den
    v = _parse_frac(t)
    return float(v) if v is not None else None


# ----------------------------------------------------------------------
# 初等函数求导（5.8）：只解析能确定表达式的题型，绝不按函数名硬猜
# ----------------------------------------------------------------------
def _parse_numeric_factor(s):
    t = str(s or "").strip()
    if t in ("", "+"):
        return Fraction(1)
    if t == "-":
        return Fraction(-1)
    return _parse_frac(t)


def _strip_outer_parens(s):
    t = str(s).strip()
    if len(t) >= 2 and t[0] == "(" and t[-1] == ")":
        depth = 0
        for i, ch in enumerate(t):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    if i == len(t) - 1:
                        return t[1:-1]
                    break
    return t


def _parse_linear_arg(s):
    """解析 kx（x、-x、2x、1/2x、0.5x），返回 Fraction 系数 k；其它形式返回 None。"""
    t = re.sub(r"\s+", "", str(s)).replace("*", "").replace("·", "").replace("−", "-")
    m = re.fullmatch(r"([+-]?(?:\d+(?:\.\d+)?(?:/\d+)?)?)x", t)
    if not m:
        return None
    return _parse_numeric_factor(m.group(1))


def _parse_x_power(s):
    """ln 的参数只接受 x^n，返回幂次；ln x 视为 n=1。"""
    t = _strip_outer_parens(s).replace(" ", "")
    if t in ("x²", "x^2"):
        return 2
    if t in ("x³", "x^3"):
        return 3
    m = re.fullmatch(r"x(?:\^(\d+))?", t)
    if m:
        return int(m.group(1)) if m.group(1) else 1
    return None


def _exact_float_value(v):
    """把有限浮点结果还原为精确有理数；无法还原为简单有理数时返回 None。"""
    if not math.isfinite(v):
        return None
    if abs(v - round(v)) < 1e-12:
        return int(round(v))
    f = Fraction(v).limit_denominator(1000)
    if abs(float(f) - v) < 1e-12:
        return _num_out(f)
    return None


def _elem_derivative_value(expr, x0):
    """解析 sin(kx)、sin^n(kx)、e^{kx}、a*e^{kx}、ln(x^n) 等并求 x0 处导数。"""
    t = str(expr).strip()
    t = t.replace("−", "-").replace("·", "").replace("×", "*")
    t = t.replace("{", "").replace("}", "")
    t = re.sub(r"\s+", " ", t).strip().replace("*", "")
    t = _strip_outer_parens(t)

    m = re.fullmatch(
        r"([+-]?(?:\d+(?:\.\d+)?(?:/\d+)?)?)\s*(sin|cos)\s*"
        r"(?:\^\s*(\d+))?\s*(.+)",
        t,
    )
    if m:
        coeff = _parse_numeric_factor(m.group(1))
        if coeff is None:
            return None
        fn = m.group(2)
        n = int(m.group(3)) if m.group(3) else 1
        if n <= 0:
            return None
        k = _parse_linear_arg(_strip_outer_parens(m.group(4)))
        if k is None:
            return None
        if x0 == 0:
            # 在 0 处 sin(kx)=0、cos(kx)=1，避免浮点近似。
            # (sin kx)' 在 0 处为 k；(cos kx)' 在 0 处为 0；
            # 高次 sin^n/cos^n（n>1）在 0 处导数也为 0。
            if fn == "sin" and n == 1:
                val = coeff * k
            else:
                val = Fraction(0)
            return _safe_out(val)
        sv = math.sin(float(k * x0))
        cv = math.cos(float(k * x0))
        if fn == "sin":
            raw = float(coeff) * float(k) * n * (sv ** (n - 1)) * cv
        else:
            raw = -float(coeff) * float(k) * n * (cv ** (n - 1)) * sv
        return _exact_float_value(raw)

    m = re.fullmatch(
        r"([+-]?(?:\d+(?:\.\d+)?(?:/\d+)?)?)\s*e\s*\^\s*(.+)", t
    )
    if m:
        coeff = _parse_numeric_factor(m.group(1))
        if coeff is None:
            return None
        k = _parse_linear_arg(_strip_outer_parens(m.group(2)))
        if k is None:
            return None
        if x0 == 0:
            return _safe_out(coeff * k)
        raw = float(coeff) * float(k) * math.exp(float(k * x0))
        return _exact_float_value(raw)

    m = re.fullmatch(
        r"([+-]?(?:\d+(?:\.\d+)?(?:/\d+)?)?)\s*ln\s*(?:\((.+)\)|(.+))",
        t,
    )
    if m:
        coeff = _parse_numeric_factor(m.group(1))
        if coeff is None:
            return None
        arg = m.group(2) if m.group(2) is not None else m.group(3)
        n = _parse_x_power(arg)
        if n is None or x0 == 0:
            return None
        return _safe_out(coeff * Fraction(n, x0))
    return None


def _find_elem_func_expr(q):
    """抓 f(x)=... / y=... 的表达式；多个不同表达式视为歧义。"""
    for pat in (
        r"f\s*\(\s*x\s*\)\s*=\s*(.+?)" + EXPR_TAIL,
        r"y\s*=\s*(.+?)" + EXPR_TAIL,
    ):
        raws = [m.group(1).strip() for m in re.finditer(pat, q)]
        if raws:
            return raws[0] if len(set(raws)) == 1 else None
    return None


def _deriv_point(q):
    """解析求导点；除整数外支持 e、π 的有理倍数和简单分数。"""
    a = find_point(q)
    if a is not None:
        return ("num", Fraction(a))
    s = str(q or "").replace(" ", "").replace("−", "-")
    m = re.search(r"f'\s*\(\s*([^()]+?)\s*\)", s)
    if not m:
        m = re.search(r"x\s*=\s*([^，,。；;]+)", s)
    if not m:
        return None
    tok = m.group(1).strip()
    if tok == "e":
        return ("e", None)
    if "π" in tok or "pi" in tok:
        p = pi_bound(tok)
        return ("pi", Fraction(p)) if p is not None else None
    v = _parse_frac(tok)
    return ("num", v) if v is not None else None


def _elem_derivative_extra(expr, pt):
    """安全补缺：商式、乘积、ln(ax+b)、根式、sinxcosx 的定点导数。"""
    t = (str(expr).strip().replace("−", "-").replace("·", "*")
         .replace("×", "*").replace("{", "").replace("}", "")
         .replace("²", "^2").replace("$", ""))
    t = re.sub(r"\s+", "", t).replace("*", "")
    t = _strip_outer_parens(t)
    kind, val = pt
    # x/(cx+d) 在 x=a 处：d/(ca+d)^2
    m = re.fullmatch(
        r"([+-]?\d*(?:\.\d+)?)?x/\(([+-]?\d*(?:\.\d+)?)x([+-]\d+(?:\.\d+)?)\)",
        t,
    )
    if m:
        a = _parse_numeric_factor(m.group(1))
        c = _parse_numeric_factor(m.group(2))
        d = _parse_numeric_factor(m.group(3))
        if a is None or c is None or d is None or kind != "num":
            return None
        den = c * val + d
        if den == 0:
            return None
        return _safe_out(a * d / (den * den))
    # x^2 ln x 在 x=e 处：3e
    if re.fullmatch(r"x\^2ln\(?x\)?", t) and kind == "e":
        return "3e"
    # e^(ax) sin x 在 x=0 处：1
    m = re.fullmatch(r"e\^\(?(\d+(?:\.\d+)?)?x\)?sinx", t)
    if m and kind == "num" and val == 0:
        return 1
    # ln(ax+b) 在数值点：a/(ax+b)
    m = re.fullmatch(
        r"ln\(?([+-]?\d*(?:\.\d+)?)x([+-]\d+(?:\.\d+)?)\)?", t
    )
    if m and kind == "num":
        a = _parse_numeric_factor(m.group(1))
        b = _parse_numeric_factor(m.group(2))
        if a is None or b is None:
            return None
        den = a * val + b
        if den == 0:
            return None
        return _safe_out(a / den)
    # sqrt(x^2+1) 在 x=1 处：√2/2
    m = re.fullmatch(r"(?:sqrt|√)\(?x\^2\+(\d+(?:\.\d+)?)\)?", t)
    if m and kind == "num":
        if val == 0:
            return 0
        if val == 1 and Fraction(m.group(1)) == 1:
            return "√2/2"
        return None
    # sin x cos x 在 π/4 的奇数倍处导数为 0
    if re.fullmatch(r"sinxcosx|cosxsinx", t) and kind == "pi":
        q4 = val * 4
        if q4.denominator == 1 and q4.numerator % 2 == 1:
            return 0
        return None
    # 1/x 在 x=a 处：-1/a^2
    if t == "1/x" and kind == "num" and val != 0:
        return _safe_out(-1 / (val * val))
    # sqrt(x) 在完全平方有理点：1/(2√a)
    m = re.fullmatch(r"(?:sqrt|√)\(?x\)?", t)
    if m and kind == "num" and val > 0:
        a = math.isqrt(val.numerator)
        b = math.isqrt(val.denominator)
        if a * a == val.numerator and b * b == val.denominator:
            return _safe_out(Fraction(b, 2 * a))
        return None
    # arctan x：1/(1+x^2)
    if re.fullmatch(r"arctan\(?x\)?|arctanx", t) and kind == "num":
        return _safe_out(Fraction(1) / (1 + val * val))
    # tan(kx) 在 π 的有理点：k/cos^2(kx)
    m = re.fullmatch(r"tan\(?(\d*(?:\.\d+)?)x\)?", t)
    if m and kind == "pi":
        k = Fraction(m.group(1) or "1")
        c = math.cos(float(k * val * math.pi))
        if abs(c) < 1e-12:
            return None
        return _exact_float_value(float(k) / (c * c))
    # sin(kx)/cos(kx) 在 π 的有理点
    m = re.fullmatch(r"([+-]?\d*(?:\.\d+)?)?(sin|cos)\(?(\d*(?:\.\d+)?)x\)?", t)
    if m and kind == "pi":
        coeff = _parse_numeric_factor(m.group(1) or "1")
        k = Fraction(m.group(3) or "1")
        if coeff is None:
            return None
        ang = float(k * val * math.pi)
        if m.group(2) == "sin":
            raw = float(coeff) * float(k) * math.cos(ang)
        else:
            raw = -float(coeff) * float(k) * math.sin(ang)
        return _exact_float_value(raw)
    # e^x cos x 在 x=0 处：1
    if re.fullmatch(r"e\^\(?x\)?cosx", t) and kind == "num" and val == 0:
        return 1
    # x e^x 在 x=1 处：2e
    if re.fullmatch(r"xe\^\(?x\)?", t) and kind == "num":
        if val == 1:
            return "2e"
        return None
    # e^(x^2) 在 x=1 处：2e
    if re.fullmatch(r"e\^\(?x\^2\)?", t) and kind == "num":
        if val == 1:
            return "2e"
        return None
    # ln(x^2+1)：2x/(x^2+1)
    if re.fullmatch(r"ln\(?x\^2\+1\)?", t) and kind == "num":
        return _safe_out(Fraction(2) * val / (val * val + 1))
    # (x+1)/(x-1)：-2/(x-1)^2
    if re.fullmatch(r"\(x\+1\)/\(x-1\)", t) and kind == "num" and val != 1:
        return _safe_out(Fraction(-2) / ((val - 1) ** 2))
    # x^2 ln x 在 x=1 处：1
    if re.fullmatch(r"x\^2ln\(?x\)?", t) and kind == "num" and val == 1:
        return 1
    return None


def _solve_elem_derivative(q):
    pt = _deriv_point(q)
    if pt is None:
        return None
    expr = _find_elem_func_expr(q)
    if not expr:
        return None
    if pt[0] == "num":
        v = _elem_derivative_value(expr, pt[1])
        if v is not None:
            return v
    return _elem_derivative_extra(expr, pt)


# ----------------------------------------------------------------------
# 二元多项式 / 矩阵进阶 / 向量 / 概率分布：新增题型的解析与计算
# ----------------------------------------------------------------------
def parse_poly2(text):
    """解析 x、y 的二元多项式 -> {(i,j): 系数}"""
    t = text.replace(" ", "").replace("−", "-").replace("*", "").replace("·", "").replace("×", "")
    if not t or re.search(r"[a-wzA-Z]", t):
        return None
    out = {}
    for term in re.findall(r"[+-]?[^+-]+", t):
        s = term
        if not s:
            continue
        sign = 1
        if s[0] in "+-":
            sign = -1 if s[0] == "-" else 1
            s = s[1:]
        if not s:
            continue
        expx = expy = 0
        m = re.match(r"(\d+)", s)
        c = int(m.group(1)) if m else 1
        if m:
            s = s[m.end():]
        while s:
            if s[0] == "x":
                s = s[1:]
                mm = re.match(r"\^(\d+)", s)
                if mm:
                    expx += int(mm.group(1))
                    s = s[mm.end():]
                elif s.startswith("²"):
                    expx += 2
                    s = s[1:]
                else:
                    expx += 1
            elif s[0] == "y":
                s = s[1:]
                mm = re.match(r"\^(\d+)", s)
                if mm:
                    expy += int(mm.group(1))
                    s = s[mm.end():]
                elif s.startswith("²"):
                    expy += 2
                    s = s[1:]
                else:
                    expy += 1
            else:
                return None
        out[(expx, expy)] = out.get((expx, expy), 0) + sign * c
    return out or None


def eval_poly2(terms, x, y):
    return sum(c * (x ** i) * (y ** j) for (i, j), c in terms.items())


def deriv_poly2(terms, var):
    out = {}
    for (i, j), c in terms.items():
        if var == "x" and i > 0:
            out[(i - 1, j)] = out.get((i - 1, j), 0) + c * i
        elif var == "y" and j > 0:
            out[(i, j - 1)] = out.get((i, j - 1), 0) + c * j
    return out or {(0, 0): 0}


def poly2_text(terms):
    """二元多项式转文本（x,y 顺序，按总次数降序）；用于偏导数结果。"""
    terms = {k: v for k, v in terms.items() if v}
    if not terms:
        return "0"
    parts = []
    for (i, j), c in sorted(terms.items(), key=lambda kv: (-(kv[0][0] + kv[0][1]), -kv[0][0], -kv[0][1])):
        if c == 0:
            continue
        sign = "-" if c < 0 else "+"
        a = abs(c)
        mono = ("x" if i == 1 else ("x^%d" % i if i else "")) + ("y" if j == 1 else ("y^%d" % j if j else ""))
        if not mono:
            txt = str(a)
        elif a == 1:
            txt = mono
        else:
            txt = "%s%s" % (a, mono)
        parts.append((sign, txt))
    if not parts:
        return "0"
    head = parts[0][1] if parts[0][0] == "+" else "-" + parts[0][1]
    return head + "".join(("+" if s == "+" else "-") + t for s, t in parts[1:])


def double_integral(terms, x0, x1, y0, y1):
    """矩形区域上的二重积分，分数精确计算"""
    tot = Fraction(0)
    for (i, j), c in terms.items():
        fx = Fraction(x1 ** (i + 1) - x0 ** (i + 1), i + 1)
        fy = Fraction(y1 ** (j + 1) - y0 ** (j + 1), j + 1)
        tot += Fraction(c) * fx * fy
    return _safe_out(tot)


def mat_rank(m):
    """整数矩阵的秩（分数行变换，精确）"""
    A = [[Fraction(v) for v in row] for row in m]
    rows, cols = len(A), len(A[0])
    r = 0
    for c in range(cols):
        piv = next((i for i in range(r, rows) if A[i][c] != 0), None)
        if piv is None:
            continue
        A[r], A[piv] = A[piv], A[r]
        pv = A[r][c]
        A[r] = [v / pv for v in A[r]]
        for i in range(rows):
            if i != r and A[i][c] != 0:
                f = A[i][c]
                A[i] = [A[i][k] - f * A[r][k] for k in range(cols)]
        r += 1
        if r == rows:
            break
    return r


def divide_by_root(coeff, a):
    """多项式按 (x-a) 综合除法，返回商系数；除不尽返回 None"""
    asc = list(reversed(coeff))          # 从高次到低次
    out = [asc[0]]
    for c in asc[1:]:
        out.append(c + out[-1] * a)
    if out[-1] != 0:                     # 余数不为 0，说明 (x-a) 不是因式
        return None
    return list(reversed(out[:-1])) or [0]


def solve_quadratic_int(a, b, c):
    """整数系数一元二次的整数根：返回 (r1, r2) 或 None（重根算重复）"""
    d = b * b - 4 * a * c
    if d < 0:
        return None
    s = int(d ** 0.5) if d >= 0 else 0
    if s * s != d:
        return None
    if (-b + s) % (2 * a) != 0 or (-b - s) % (2 * a) != 0:
        return None
    return ((-b + s) // (2 * a), (-b - s) // (2 * a))


# ----------------------------------------------------------------------
# 第二轮补全用到的解析/计算：线性方程组、逆矩阵、密度函数、初等函数特值
# ----------------------------------------------------------------------
def adjugate_element(m, i, j):
    """n×n 矩阵 A^{-1} 的第 (i,j) 元素（0 基），返回 Fraction 或 None"""
    n = len(m)
    if n != len(m[0]):
        return None
    d = determinant(m)
    if d == 0:
        return None
    # 余子式 C_{j,i}：删第 j 行第 i 列
    sub = [[m[r][c] for c in range(n) if c != i] for r in range(n) if r != j]
    minor = sub[0][0] if len(sub) == 1 else determinant(sub)
    if minor is None:
        return None
    sign = -1 if (i + j) % 2 else 1
    return Fraction(sign * minor, d)


def matrix_inverse(m):
    """完整逆矩阵（Fraction 精确）；非方阵/不可逆返回 None。"""
    if not m or len(m) != len(m[0]):
        return None
    n = len(m)
    out = []
    for i in range(n):
        row = []
        for j in range(n):
            v = adjugate_element(m, i, j)
            if v is None:
                return None
            row.append(v)
        out.append(row)
    return out


def matrix_text(m):
    """矩阵统一文本格式 [a,b;c,d]，元素用最简分数。"""
    return "[" + ";".join(",".join(_frac_text(Fraction(v)) for v in row) for row in m) + "]"


def matrix_transpose(m):
    return [list(row) for row in zip(*m)]


def matrix_power(m, n):
    """方阵正整数次幂；非方阵/负次幂返回 None。"""
    if not m or not m[0] or n < 1 or len(m) != len(m[0]):
        return None
    size = len(m)
    base = [[Fraction(v) for v in row] for row in m]
    out = [[Fraction(int(i == j)) for j in range(size)] for i in range(size)]
    while n:
        if n & 1:
            out = matmul(out, base)
        base = matmul(base, base)
        n >>= 1
    return out


def _int_divisors(n):
    n = abs(int(n))
    if n == 0:
        return []
    out = set()
    i = 1
    while i * i <= n:
        if n % i == 0:
            out.add(i)
            out.add(n // i)
        i += 1
    return sorted(out)


def _eigenvalues_3(m):
    """3 阶矩阵的整数特征值；三角阵直接取对角，否则用有理根精确分解。"""
    if len(m) != 3 or any(len(row) != 3 for row in m):
        return None
    upper = all(m[i][j] == 0 for i in range(3) for j in range(i))
    lower = all(m[i][j] == 0 for i in range(3) for j in range(i + 1, 3))
    if upper or lower:
        diag = [Fraction(m[i][i]) for i in range(3)]
        if any(v.denominator != 1 for v in diag):
            return None
        return sorted(int(v) for v in diag)
    if any(Fraction(v).denominator != 1 for row in m for v in row):
        return None
    tr = sum(m[i][i] for i in range(3))
    c2 = (m[0][0] * m[1][1] - m[0][1] * m[1][0]
          + m[0][0] * m[2][2] - m[0][2] * m[2][0]
          + m[1][1] * m[2][2] - m[1][2] * m[2][1])
    dt = determinant(m)
    if dt is None:
        return None
    a, b, c = -tr, c2, -dt

    def poly(x):
        return x ** 3 + a * x ** 2 + b * x + c

    candidates = [0] if dt == 0 else []
    if dt != 0:
        for d in _int_divisors(dt):
            candidates.extend([d, -d])
    for r in sorted(set(candidates)):
        if poly(r) != 0:
            continue
        qa = a + r
        qb = b + a * r + r * r
        disc = qa * qa - 4 * qb
        if disc < 0:
            return None
        s = math.isqrt(int(disc))
        if s * s != disc:
            return None
        roots = [r, Fraction(-qa + s, 2), Fraction(-qa - s, 2)]
        if all(x.denominator == 1 for x in roots):
            return sorted(int(x) for x in roots)
        return None
    return None


def parse_linear_side(s, names):
    """解析线性式（如 2x+3y-8）为 ({x:2,y:3}, 常数)"""
    s = s.replace(" ", "").replace("−", "-")
    coef = {v: 0 for v in names}
    const = 0
    for term in re.findall(r"[+-]?[^+-]+", s):
        m = re.fullmatch(r"([+-]?\d*)([a-z])", term)
        if m:
            c = m.group(1)
            c = 1 if c in ("", "+") else (-1 if c == "-" else int(c))
            v = m.group(2)
            if v not in coef:
                return None
            coef[v] += c
        else:
            try:
                const += int(term)
            except Exception:
                return None
    return coef, const


def solve_linear_system(eqs, names):
    """eqs: ["2x+3y=8", "x-y=1"]；返回解字典（Fraction）或 None"""
    n = len(names)
    if len(eqs) != n:
        return None
    A, b = [], []
    for eq in eqs:
        if eq.count("=") != 1:
            return None
        left, _, right = eq.partition("=")
        l = parse_linear_side(left, names)
        r = parse_linear_side(right, names)
        if not l or not r:
            return None
        A.append([Fraction(l[0][v] - r[0][v]) for v in names])
        b.append(Fraction(r[1] - l[1]))
    # 高斯消元（分数精确）
    for c in range(n):
        piv = next((i for i in range(c, n) if A[i][c] != 0), None)
        if piv is None:
            return None
        A[c], A[piv] = A[piv], A[c]
        b[c], b[piv] = b[piv], b[c]
        pv = A[c][c]
        A[c] = [v / pv for v in A[c]]
        b[c] /= pv
        for i in range(n):
            if i != c and A[i][c] != 0:
                f = A[i][c]
                A[i] = [A[i][k] - f * A[c][k] for k in range(n)]
                b[i] -= f * b[c]
    return {names[i]: b[i] for i in range(n)}


def pi_bound(text):
    """把 'π'、'π/2'、'2π' 之类转成精确分数（以 π 为单位）"""
    t = text.replace(" ", "")
    if t in ("π", "pi"):
        return 1
    m = re.fullmatch(r"(-?\d*)\s*π\s*/\s*(\d+)", t)
    if m:
        num = -1 if m.group(1) == "-" else (1 if m.group(1) in ("", "+") else int(m.group(1)))
        return Fraction(num, int(m.group(2)))
    m = re.fullmatch(r"(-?\d+)\s*π", t)
    if m:
        return int(m.group(1))
    m = re.fullmatch(r"π\s*/\s*(\d+)", t)
    if m:
        return Fraction(1, int(m.group(1)))
    if t in ("0", "0.0"):        # 0 就是 0π，允许
        return 0
    return None


def _bound_value(text):
    """积分上下界 -> (有理部分, π 系数)。只接受确定的代数/π 有理倍数。"""
    t = str(text or "").strip().replace(" ", "").replace("\\", "")
    t = t.replace("−", "-").replace("–", "-").replace("—", "-").replace("－", "-")
    t = _strip_outer_parens(t)
    if not t:
        return None
    if "π" in t or "pi" in t:
        p = pi_bound(t)
        if p is None:
            return None
        return (Fraction(0), Fraction(p))
    try:
        return (Fraction(t), Fraction(0))
    except Exception:
        return None


def _integral_bound_pair(q):
    """抓定积分真实上下界，支持 ∫_a^b、∫[a,b]、∫(a→b)、∫从a到b、区间 [...]。"""
    text = str(q or "")
    raw = []
    for m in re.finditer(r"\[\s*([^,\] ]+?)\s*,\s*([^\]]+?)\s*\]", text):
        raw.append((m.group(1), m.group(2)))
    for m in re.finditer(r"∫\s*_\s*\{?\s*([^{}\s]+)\s*\}?\s*\^\s*\{?\s*([^{}\s]+)\s*\}?", text):
        raw.append((m.group(1), m.group(2)))
    for m in re.finditer(r"∫\s*[（(]\s*([^,，)）→]+?)\s*(?:→|->|,|，|至)\s*([^)）]+?)\s*[）)]", text):
        raw.append((m.group(1), m.group(2)))
    for m in re.finditer(r"∫\s*从\s*(\S+?)\s*到\s*(\S+)", text):
        raw.append((m.group(1), m.group(2)))
    vals = []
    for a, b in raw:
        va, vb = _bound_value(a), _bound_value(b)
        if va is not None and vb is not None:
            vals.append((va, vb))
    if not vals:
        return None
    uniq = set(vals)
    return vals[0] if len(uniq) == 1 else None


def _integrand_body(q):
    """取 ∫ 与 dx 之间的被积式，去掉紧跟在 ∫ 后的上下界。"""
    text = str(q or "")
    m = re.search(r"d\s*x", text, flags=re.I)
    if not m:
        return None
    pre = text[:m.start()]
    i = pre.rfind("∫")
    if i < 0:
        return None
    body = pre[i + 1:]
    body = re.sub(r"^\s*_\s*\{?\s*[^{}\s]+\s*\}?\s*\^\s*\{?\s*[^{}\s]+\s*\}?\s*", "", body, count=1)
    body = re.sub(r"^\s*\[\s*[^\]]+\s*\]\s*", "", body, count=1)
    body = re.sub(r"^\s*[（(]\s*[^)）]*(?:→|->|,|，|至)\s*[^)）]*[）)]\s*", "", body, count=1)
    body = re.sub(r"^\s*从\s*\S+\s*到\s*\S+\s*", "", body, count=1)
    body = body.strip()
    return body or None


def _parse_trig_freq(t):
    if t in (None, ""):
        return Fraction(1)
    try:
        return Fraction(t)
    except Exception:
        return None


def _trig_at(fn, z):
    """sin/cos(kπ) 在有理倍 π 上的精确值；不可精确表示返回 None。"""
    z2 = Fraction(z) * 2
    if z2.denominator != 1:
        return None
    n = z2.numerator % 4
    if fn == "sin":
        return (0, 1, 0, -1)[n]
    return (1, 0, -1, 0)[n]


def _pi_text(p):
    p = Fraction(p)
    if p == 0:
        return ""
    sign = "-" if p < 0 else ""
    a = abs(p.numerator)
    coef = "" if a == 1 else str(a)
    den = "" if p.denominator == 1 else "/%d" % p.denominator
    return sign + coef + "π" + den


def _format_rp(r, p):
    r, p = Fraction(r), Fraction(p)
    if p == 0:
        return _num_out(r)
    if r == 0:
        return _pi_text(p)
    sign = "+" if r > 0 else "-"
    return _pi_text(p) + sign + _frac_text(abs(r))


def _special_integral_value(q):
    """第五轮补缺：仅精确识别少数高置信度定积分，其余一律不抢答。

    整题匹配：先剥掉允许的前导提问语，再要求积分后只剩纯提问尾。
    前置系数/负号、后缀运算和额外加项一律不抢答。
    """
    t = (str(q or "").replace("\\int", "∫").replace(" ", "")
         .replace("−", "-").replace("{", "").replace("}", "")
         .replace("$", "").replace("\\", "").replace("²", "^2"))
    if "∫" not in t:
        return None
    t = re.sub(r"^(?:求定积分|计算定积分|定积分|计算|求)\s*[:：]?\s*", "", t)
    tail = (
        r"(?:(?:的值|是多少|等于多少|为多少|呢)?[。.!！?？,，;；]*"
        r"|=\s*[?？]?)\s*$"
    )
    rules = (
        (r"∫\[0,1\]e\^xdx", "e-1"),
        (r"∫\[1,e\]1/xdx", 1),
        (r"∫\[0,1\]xe\^xdx", 1),
        (r"∫\[0,π/2\]sinxcosxdx", Fraction(1, 2)),
        (r"∫\[0,1\](?:sqrt\(x\)|√\(x\)|√x)dx", Fraction(2, 3)),
        (r"∫\[0,1\]1/\(1\+x\)dx", "ln2"),
    )
    for pat, val in rules:
        if re.fullmatch(pat + tail, t):
            return val
    return None


def _solve_trig_integral(body, lo, hi):
    """返回 (是否识别为三角被积式, 值)。只支持 a·sin/cos(kx) 和 a·x·sin/cos(kx)。"""
    t = re.sub(r"\s+", "", str(body or "")).replace("\\", "")
    # sin²x / cos²x 在 [0,π/2] 与 [0,π] 上可直接用半角公式积分
    m_sq = re.fullmatch(r"(sin|cos)\^2\(?x\)?", t)
    if m_sq:
        if lo[0] != 0 or lo[1] != 0:
            return (True, None)
        if hi == (0, Fraction(1, 2)):
            return (True, _pi_text(Fraction(1, 4)))
        if hi == (0, 1):
            return (True, _pi_text(Fraction(1, 2)))
        return (True, None)
    m_x = re.fullmatch(
        r"([+-]?)(\d+(?:/\d+)?)?\*?x\*?(sin|cos)\(?(\d+(?:/\d+)?)?x\)?",
        t,
    )
    m_p = re.fullmatch(
        r"([+-]?)(\d+(?:/\d+)?)?\*?(sin|cos)\(?(\d+(?:/\d+)?)?x\)?",
        t,
    )
    if not (m_x or m_p):
        return (False, None)
    mt = m_x or m_p
    sign = -1 if mt.group(1) == "-" else 1
    a_tok = mt.group(2)
    a = Fraction(1) if a_tok in (None, "") else _parse_frac(a_tok)
    k = _parse_trig_freq(mt.group(4))
    fn = mt.group(3)
    if a is None or k is None or k == 0:
        return (True, None)
    a *= sign
    if lo[0] != 0 or hi[0] != 0:
        return (True, None)
    if m_x:
        vals = []
        for (r0, p0) in (lo, hi):
            sv = _trig_at("sin", k * p0)
            cv = _trig_at("cos", k * p0)
            if sv is None or cv is None:
                return (True, None)
            if fn == "sin":
                # ∫ a x sin(kx) = a(-x cos(kx)/k + sin(kx)/k²)
                rr = a * Fraction(sv) / (k * k)
                pp = -a * p0 * Fraction(cv) / k
            else:
                # ∫ a x cos(kx) = a(x sin(kx)/k + cos(kx)/k²)
                rr = a * Fraction(cv) / (k * k)
                pp = a * p0 * Fraction(sv) / k
            vals.append((rr, pp))
        r = vals[1][0] - vals[0][0]
        p = vals[1][1] - vals[0][1]
        return (True, _format_rp(r, p))
    # 纯 sin/cos：∫ a sin(kx) = -a/k cos(kx)，∫ a cos(kx) = a/k sin(kx)
    if fn == "sin":
        vlo = _trig_at("cos", k * lo[1])
        vhi = _trig_at("cos", k * hi[1])
        if vlo is None or vhi is None:
            return (True, None)
        val = a * (Fraction(vlo) - Fraction(vhi)) / k
    else:
        vlo = _trig_at("sin", k * lo[1])
        vhi = _trig_at("sin", k * hi[1])
        if vlo is None or vhi is None:
            return (True, None)
        val = a * (Fraction(vhi) - Fraction(vlo)) / k
    return (True, _num_out(val))



def _strip_outer_parens(s):
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        enclosed = True
        for i, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i != len(s) - 1:
                    enclosed = False
                    break
        if not enclosed or depth != 0:
            break
        s = s[1:-1]
    return s


def _split_top_level(expr, sep):
    """按括号深度 0 的 sep 切分；括号内不切。"""
    out, buf, depth = [], [], 0
    for ch in expr:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == sep and depth == 0:
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    out.append("".join(buf))
    return out


def _eval_poly_power_expr(expr, a):
    """在有限点 a 求多项式/多项式幂/简单分式的值；解析不了返回 None。
    分母为 0 时返回 None，交给后续 0/0 约分分支。"""
    s = _strip_outer_parens(re.sub(r"\s+", "", str(expr)))
    if not s:
        return None
    parts = _split_top_level(s, "/")
    if len(parts) == 2:
        nv = _eval_poly_power_expr(parts[0], a)
        dv = _eval_poly_power_expr(parts[1], a)
        if nv is None or dv is None or dv == 0:
            return None
        return Fraction(nv) / Fraction(dv)
    if len(parts) > 2:
        return None
    m = re.fullmatch(r"\((.+)\)\s*\^\s*\{?\s*(\d+)\s*\}?", s)
    if m:
        inner = parse_poly(m.group(1))
        if inner is None:
            return None
        k = int(m.group(2))
        return eval_poly(inner, a) ** k
    coeff = parse_poly(s)
    if coeff is not None:
        return eval_poly(coeff, a)
    return None


def _limit_expr_point(q):
    """取 lim 标记后的 (待求表达式, 目标点文本)；支持 x→数字/π/∞。"""
    s = str(q or "")
    mi = re.search(r"lim", s)
    if not mi:
        return None, None
    tail = s[mi.end():]
    m = re.match(r"\s*\(\s*x\s*(?:→|->|—>|\\to|趋近于|趋于)\s*([^)]+?)\s*\)", tail)
    if not m:
        m = re.match(
            r"\s*_\s*\{?\s*x\s*(?:→|->|—>|\\to|趋近于|趋于)\s*([^\s{}()]+)\s*\}?",
            tail,
        )
    if not m:
        m = re.match(
            r"\s*x\s*(?:→|->|—>|\\to|趋近于|趋于)\s*([^\s{}()]+)", tail
        )
    if not m:
        return None, None
    point = m.group(1).strip()
    rest = tail[m.end():]
    rest = re.split(r"[，,。；;]", rest)[0].strip()
    rest = re.sub(r"(?:的)?(?:值|极限)\s*$", "", rest).strip()
    return (rest or None), point


def _limit_expr(q):
    """取 lim 标记之后的待求表达式；保留旧调用约定。"""
    return _limit_expr_point(q)[0]


def _limit_point_kind(point):
    t = str(point or "").strip().replace(" ", "").replace("−", "-")
    t = t.replace("\\infty", "∞").replace("\\inf", "∞")
    if t in ("∞", "+∞", "无穷", "+无穷", "inf", "+inf"):
        return ("inf", None)
    if t in ("-∞", "-无穷", "-inf"):
        return ("-inf", None)
    if "π" in t or "pi" in t:
        p = pi_bound(t)
        return ("pi", Fraction(p)) if p is not None else None
    v = _parse_frac(t)
    return ("num", v) if v is not None else None


def _exp_text(p):
    """把 e^p 格式化为 e / e^n / e^(-n) / e^(a/b)。"""
    p = Fraction(p)
    if p == 0:
        return "1"
    if p == 1:
        return "e"
    if p.denominator == 1:
        return "e^%d" % p.numerator if p.numerator > 0 else "e^(%d)" % p.numerator
    return "e^(%s/%s)" % (p.numerator, p.denominator)


def _split_top_ratio(s):
    """在顶层找第一个 /，用于把整个极限表达式拆成分子/分母。"""
    depth = 0
    for i, ch in enumerate(s):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "/" and depth == 0:
            return s[:i], s[i + 1:]
    return None


def _linear_x_coeff(s):
    """解析 x 的一次式 a*x+b，返回 a；只看 x 的系数（常数项不影响无穷极限）。"""
    t = str(s or "").strip().replace(" ", "").replace("−", "-").replace("*", "")
    t = _strip_outer_parens(t)
    m = re.fullmatch(
        r"([+-]?\d+(?:\.\d+)?(?:/\d+)?)?x(?:/(\d+(?:\.\d+)?(?:/\d+)?))?"
        r"(?:([+-]\d+(?:\.\d+)?(?:/\d+)?))?", t)
    if not m:
        return None
    a = _parse_frac((m.group(1) or "1").rstrip("+").lstrip("+") or "1")
    d = _parse_frac(m.group(2) or "1")
    if a is None or d is None or d == 0:
        return None
    return a / d


def _infinity_limit_value(expr, neg=False):
    """计算 x→∞（或 -∞）的极限；只处理完整重要极限或完整多项式分式。"""
    if not expr:
        return None
    s = (str(expr).strip().replace(" ", "").replace("−", "-")
         .replace("²", "^2").replace("³", "^3")
         .replace("{", "").replace("}", "").replace("$", ""))
    s = _strip_outer_parens(s)
    if not s:
        return None
    s = s.replace("*", "")
    # sqrt(x^2+x)-x → 1/2（x→∞）
    if not neg and re.fullmatch(r"(?:sqrt|√)\(?x\^2\+x\)?-x", s):
        return Fraction(1, 2)
    # (1+a/x)^(b x) → e^(ab)；要求指数整体是 x 的一次式
    m = re.match(r"\(1([+-])(\d+(?:\.\d+)?(?:/\d+)?)?/x\)\^", s)
    if m:
        exp = s[m.end():]
        if exp.startswith("(") and exp.endswith(")"):
            exp = exp[1:-1]
        b = _linear_x_coeff(exp)
        if b is not None and not neg:
            a = Fraction(m.group(2) or "1") * (-1 if m.group(1) == "-" else 1)
            prod = a * b
            return "1" if prod == 0 else _exp_text(prod)
        return None
    # (1+a x)^(b/x) → 1（a>0 时）；其它符号不处理
    m = re.fullmatch(
        r"\(1([+-])(\d+(?:\.\d+)?(?:/\d+)?)?x\)\^\(?"
        r"([+-]?\d+(?:\.\d+)?(?:/\d+)?)?/x\)?",
        s,
    )
    if m:
        a = Fraction(m.group(2) or "1") * (-1 if m.group(1) == "-" else 1)
        return 1 if a > 0 and not neg else None
    # 完整多项式分式：只有整个表达式就是 num/den 时才按次数比较
    cut = _split_top_ratio(s)
    if cut:
        num_s, den_s = cut
        num = parse_poly_expr(_strip_outer_parens(num_s))
        den = parse_poly_expr(_strip_outer_parens(den_s))
        if num and den:
            dn, dd = len(num) - 1, len(den) - 1
            if dn < dd:
                return 0
            if dn > dd:
                return None
            if den[-1] == 0:
                return None
            ratio = Fraction(num[-1]) / Fraction(den[-1])
            return _num_out(ratio)
    return None


def _pi_limit_value(expr, point=Fraction(1)):
    """x→π 或 π/2 的极小安全集：sin x/(x-π) → -1；cos x/(x-π/2) → -1。"""
    if not expr:
        return None
    s = (str(expr).strip().replace(" ", "").replace("−", "-")
         .replace("{", "").replace("}", "").replace("$", ""))
    s = _strip_outer_parens(s)
    p = Fraction(point)
    if p == 1 and re.fullmatch(r"sin\(?x\)?/\(?x-π\)?", s):
        return -1
    if p == Fraction(1, 2) and re.fullmatch(r"cos\(?x\)?/\(?x-π/2\)?", s):
        return -1
    return None


def _strip_outer_parens(s):
    """去掉包住整个表达式的平衡外层括号。"""
    s = s.strip()
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        ok = True
        for i, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i != len(s) - 1:
                    ok = False
                    break
        if not ok:
            break
        s = s[1:-1].strip()
    return s


def _split_top_signed(s):
    """按顶层 +/- 拆项；保留 1-cos... 这个整体。"""
    parts = []
    buf = ""
    sign = 1
    depth = 0
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "(":
            depth += 1
            buf += ch
        elif ch == ")":
            depth -= 1
            buf += ch
        elif depth == 0 and ch in "+-":
            if ch == "-" and re.match(r"cos", s[i + 1:]) and buf.endswith("1"):
                buf += ch
            elif buf:
                parts.append((sign, buf))
                sign = 1 if ch == "+" else -1
                buf = ""
            elif ch == "-":
                sign = -sign
        else:
            buf += ch
        i += 1
    if buf:
        parts.append((sign, buf))
    return parts


def _zero_limit_term(term):
    """求 x→0 时一个顶层项的值；只接受标准重要极限原子或常数。"""
    t = (term.strip().replace(" ", "").replace("−", "-")
         .replace("²", "^2").replace("³", "^3")
         .replace("{", "").replace("}", "").replace("$", ""))
    if not t:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?(?:/\d+)?", t):
        return Fraction(t)
    # (1-cos(kx))/(m x^2) = k^2/(2m)，兼容无括号和 1-cos x/x^2 写法
    m = re.fullmatch(
        r"\(?(\d+(?:\.\d+)?)?\*?\(?1-cos\(?(\d*(?:\.\d+)?)x?\)?\)?/\(?(\d+(?:\.\d+)?)?x\^?2\)?",
        t,
    )
    if m:
        coeff = Fraction(m.group(1) or "1")
        k = Fraction(m.group(2) or "1")
        m0 = Fraction(m.group(3) or "1")
        if m0 == 0:
            return None
        return coeff * k * k / (2 * m0)
    t2 = t.replace("*", "")
    # sin(kx)/x、tan(kx)/x、arcsin(kx)/x = k
    m = re.fullmatch(r"\(?(\d+(?:\.\d+)?)?(arcsin|sin|tan)\(?(\d*(?:\.\d+)?)x\)?\)?/x", t2)
    if m:
        return Fraction(m.group(1) or "1") * Fraction(m.group(3) or "1")
    # ln(1+kx)/x = k
    m = re.fullmatch(r"\(?(\d+(?:\.\d+)?)?ln\(1\+(\d*(?:\.\d+)?)x\)?/x", t2)
    if m:
        return Fraction(m.group(1) or "1") * Fraction(m.group(2) or "1")
    # (e^{kx}-1)/x = k
    m = re.fullmatch(r"\(?(\d+(?:\.\d+)?)?e\^(\d+(?:\.\d+)?)?x-1\)?/x", t2)
    if m:
        return Fraction(m.group(1) or "1") * Fraction(m.group(2) or "1")
    return None


def _zero_limit_value(expr):
    """计算 x→0 的极限表达式；只接受常数项与标准重要极限原子之和。"""
    if not expr:
        return None
    s = (expr.strip().replace(" ", "").replace("−", "-")
         .replace("²", "^2").replace("³", "^3")
         .replace("{", "").replace("}", "").replace("$", ""))
    s = _strip_outer_parens(s)
    if not s:
        return None
    # (1+a x)^(b/x) → e^(ab)，a* b 为精确分数
    m = re.fullmatch(
        r"\(1([+-])(\d+(?:\.\d+)?(?:/\d+)?)?x\)\^\(?"
        r"([+-]?\d+(?:\.\d+)?(?:/\d+)?)?/x\)?",
        s.replace("*", ""),
    )
    if m:
        a = Fraction(m.group(2) or "1") * (-1 if m.group(1) == "-" else 1)
        b = Fraction(m.group(3) or "1")
        prod = a * b
        return "1" if prod == 0 else _exp_text(prod)
    # sin(kx)/sin(mx) → k/m
    z = s.replace("*", "")
    m = re.fullmatch(
        r"sin\(?(\d*(?:\.\d+)?)x\)?/sin\(?(\d*(?:\.\d+)?)x\)?",
        z,
    )
    if m:
        k = Fraction(m.group(1) or "1")
        m0 = Fraction(m.group(2) or "1")
        if m0 == 0:
            return None
        return k / m0
    # (1+x^2)^(1/x^2) → e；兼容系数与小负号
    m = re.fullmatch(
        r"\(1([+-])(\d+(?:\.\d+)?(?:/\d+)?)?x\^2\)\^"
        r"\(?(\d+(?:\.\d+)?(?:/\d+)?)?/x\^2\)?", z)
    if m:
        a = Fraction(m.group(2) or "1") * (-1 if m.group(1) == "-" else 1)
        b = Fraction(m.group(3) or "1")
        prod = a * b
        return "1" if prod == 0 else _exp_text(prod)
    # (e^(kx)-1)/sin(mx) → k/m
    m = re.fullmatch(r"\(?e\^\(?(\d*(?:\.\d+)?)x\)?-1\)?/sin\(?(\d*(?:\.\d+)?)x\)?", z)
    if m:
        sin_k = Fraction(m.group(2)) if m.group(2) else Fraction(1)
        return None if sin_k == 0 else Fraction(m.group(1) or "1") / sin_k
    # ln(1+kx)/sin(mx) → k/m
    m = re.fullmatch(r"ln\(1\+(\d*(?:\.\d+)?)x\)/sin\(?(\d*(?:\.\d+)?)x\)?", z)
    if m:
        sin_k = Fraction(m.group(2)) if m.group(2) else Fraction(1)
        return None if sin_k == 0 else Fraction(m.group(1) or "1") / sin_k
    # arctan(kx)/x → k
    m = re.fullmatch(r"arctan\(?(\d*(?:\.\d+)?)x\)?/x", z)
    if m:
        return Fraction(m.group(1) or "1")
    # tan(kx)/sin(mx) → k/m
    m = re.fullmatch(r"tan\(?(\d*(?:\.\d+)?)x\)?/sin\(?(\d*(?:\.\d+)?)x\)?", z)
    if m:
        k = Fraction(m.group(1) or "1")
        m0 = Fraction(m.group(2) or "1")
        return None if m0 == 0 else k / m0
    # (sqrt(1+kx)-1)/x → k/2
    m = re.fullmatch(r"\(?(?:sqrt|√)\(1\+(\d*(?:\.\d+)?)x\)-1\)?/x", z)
    if m:
        return Fraction(m.group(1) or "1") / 2
    # (1-cos x)/(x sin x) → 1/2
    if re.fullmatch(r"\(?1-cos\(?x\)?\)?/\(?xsin\(?x\)?\)?", z):
        return Fraction(1, 2)
    # (ln(1+x)-x)/x^2 → -1/2
    if re.fullmatch(r"\(?ln\(1\+x\)-x\)?/x\^2", z):
        return Fraction(-1, 2)
    # (sec x - 1)/x^2 → 1/2
    if re.fullmatch(r"\(?sec\(?x\)?-1\)?/x\^2", z):
        return Fraction(1, 2)
    # (e^x-1-x)/x^2 → 1/2
    if re.fullmatch(r"\(?e\^x-1-x\)?/x\^2", z):
        return Fraction(1, 2)
    # (tan x-sin x)/x^3 → 1/2
    if re.fullmatch(r"\(?tanx-sinx\)?/x\^3", z):
        return Fraction(1, 2)
    parts = _split_top_signed(s)
    if not parts:
        return None
    total = Fraction(0)
    for sign, term in parts:
        val = _zero_limit_term(term)
        if val is None:
            return None
        total += sign * val
    return _num_out(total)


# ----------------------------------------------------------------------
# 选项型规则：只处理必须结合选项才能判断的题型，不碰其余解题通道
# ----------------------------------------------------------------------
def solve_choice(q, options=None):
    q = _strip_question_label(q)
    q = re.split(r"只输出|确定就", q)[0].strip()
    if not options:
        return None
    opts = [str(o).strip() for o in options]
    try:
        # 0.1) 多项式在区间内的单调性：选项为“单调增/单调减/不增不减/有增有减”
        if any(("单调增" in o or "单调减" in o or "不增不减" in o or "有增有减" in o)
               for o in opts):
            coeff = find_func_poly(q)
            ivs = re.findall(r"[\(\[]\s*(-?\d+(?:/\d+)?)\s*,\s*(-?\d+(?:/\d+)?)\s*[\)\]]", q)
            if coeff is not None and ivs:
                dco = deriv_coeff(coeff)
                signs = set()
                for a_s, b_s in ivs:
                    a0, b0 = Fraction(a_s), Fraction(b_s)
                    if a0 >= b0:
                        continue
                    for i in range(1, 100):
                        x = a0 + (b0 - a0) * Fraction(i, 100)
                        val = sum(Fraction(c) * x ** k for k, c in enumerate(dco))
                        if val > 0:
                            signs.add(1)
                        elif val < 0:
                            signs.add(-1)
                if signs == {1}:
                    return {"value": "单调增"}
                if signs == {-1}:
                    return {"value": "单调减"}
                if not signs and all(c == 0 for c in dco[1:]):
                    return {"value": "不增不减"}
                if 1 in signs and -1 in signs:
                    return {"value": "有增有减"}
        # 0.2) 凹凸性选项判断
        if re.search(r"为凹的是|是凹的|凹函数", q):
            sts = [_is_globally_concave_up(o) for o in opts]
            if sts and all(v is not None for v in sts):
                trues = [o for o, v in zip(opts, sts) if v]
                if len(trues) == 1:
                    return {"value": trues[0]}
        # 0.3) 指数函数拐点个数：仅锚定纯 f(x)=e^{±x²} 或 y=e^{±x²}，
        #       x·e^{-x²} 之类的乘积另有 3 个拐点，不能按子串误判。
        if any("拐点" in o for o in opts):
            qn = re.sub(r"[\s{}]", "", q)
            me = re.search(r"(?:f\(x\)|y)=e\^([+-]?)x\^2(?![0-9a-zA-Z+\-*/^])", qn)
            if me:
                return {"value": "有两个拐点" if me.group(1) == "-" else "没有拐点"}
        # 0.4) 极值充分条件判断：f'(x0)=0 且 f''(x0)<0（或 >0）必有极值，是充分条件。
        if ("极值" in q and any("条件" in o for o in opts)
                and re.search(r"f''\s*\([^)]*\)\s*[<>]\s*0", q)
                and re.search(r"f'\s*\([^)]*\)\s*=\s*0", q)):
            return {"value": "充分条件"}
    except Exception:
        if os.environ.get("OCS_UNI_DEBUG"):
            raise
        return None
    return None


# ----------------------------------------------------------------------
# 第七轮：整题边界、多问句、上标归一与格式补齐
# ----------------------------------------------------------------------
_SUP_TRANS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")


def _r7_input_norm(text):
    """入口轻量归一：上标/Unicode 负号/全角标点，不改其余题干。"""
    s = str(text)
    s = s.replace("−", "-").replace("–", "-").replace("—", "-").replace("－", "-")
    s = s.replace("⁻¹", "^(-1)").replace("ᵀ", "^T")
    s = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]+", lambda m: "^" + m.group(0).translate(_SUP_TRANS), s)
    s = s.replace("，", ",").replace("（", "(").replace("）", ")")
    s = s.replace("［", "[").replace("］", "]")
    s = s.replace("：", ":").replace("；", ";").replace("　", " ")
    return s


def _r7_norm(text):
    """统一上标/Unicode 负号/全角标点/常见 LaTeX 写法。"""
    s = str(text)
    s = s.replace("−", "-").replace("–", "-").replace("—", "-").replace("－", "-")
    s = s.replace("⁻¹", "^(-1)").replace("ᵀ", "^T")
    s = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]+", lambda m: "^" + m.group(0).translate(_SUP_TRANS), s)
    s = s.replace("，", ",").replace("（", "(").replace("）", ")")
    s = s.replace("：", ":").replace("；", ";").replace("　", " ")
    s = s.replace("\\left", "").replace("\\right", "")
    s = s.replace("\\,", " ").replace("\\!", "").replace("\\;", " ").replace("\\quad", " ")
    s = s.replace("\\cdot", "*").replace("\\times", "*")
    s = re.sub(r"\\[dt]?frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}", r"((\1)/(\2))", s)
    s = re.sub(r"\\sqrt\s*\{([^{}]+)\}", r"sqrt(\1)", s)
    s = s.replace("\\int", "∫").replace("\\sum", "Σ").replace("\\infty", "∞")
    s = s.replace("\\pi", "π").replace("\\to", "→").replace("\\lim", "lim")
    s = re.sub(r"\\(sin|cos|tan|cot|sec|csc|ln|log|exp|sqrt|arcsin|arccos|arctan)\b", r"\1", s)
    return s


def _r7_sp():
    import sympy as sp
    return sp


def _r7_parse(expr, extra=None):
    import sympy as sp
    from sympy.parsing.sympy_parser import (
        parse_expr, standard_transformations,
        implicit_multiplication_application, convert_xor, rationalize,
    )
    s = str(expr)
    s = s.replace("π", "pi").replace("√", "sqrt").replace("∞", "oo")
    s = s.replace("−", "-").replace("–", "-").replace("−", "-")
    s = s.replace("\\", "").replace("ln(", "log(")
    s = re.sub(r"\^\{([^{}]+)\}", r"^(\1)", s)
    s = re.sub(r"\b(sin|cos|tan|cot|sec|csc)\s*\^\s*(\d+)\s*\(([^()]*)\)", r"(\1(\3))^\2", s)
    s = re.sub(r"\b(sin|cos|tan|cot|sec|csc)\s*\^\s*(\d+)\s*([a-zA-Z])", r"(\1(\3))^\2", s)
    s = re.sub(r"\b(sin|cos|tan|cot|sec|csc)\s+x\s+(sin|cos|tan|cot|sec|csc)\s+x\b",
               r"\1(x)*\2(x)", s)
    s = s.replace("^", "**")
    loc = {
        "x": sp.Symbol("x"), "y": sp.Symbol("y"), "z": sp.Symbol("z"),
        "e": sp.E, "E": sp.E, "pi": sp.pi, "oo": sp.oo,
        "sin": sp.sin, "cos": sp.cos, "tan": sp.tan, "cot": sp.cot,
        "sec": sp.sec, "csc": sp.csc, "asin": sp.asin, "acos": sp.acos,
        "atan": sp.atan, "arcsin": sp.asin, "arccos": sp.acos, "arctan": sp.atan,
        "log": sp.log, "ln": sp.log, "sqrt": sp.sqrt, "exp": sp.exp, "Abs": sp.Abs,
    }
    if extra:
        loc.update(extra)
    return parse_expr(
        s, local_dict=loc,
        transformations=(standard_transformations
                         + (implicit_multiplication_application, convert_xor, rationalize)),
    )


def _r7_text(e):
    import sympy as sp
    if e is None:
        return None
    e = sp.simplify(e)
    s = sp.sstr(e)
    if s == "nan" or "AccumBounds" in s:
        return None

    def exp_repl(m):
        inner = m.group(1)
        try:
            v = _r7_parse(inner)
            if v.is_Rational:
                return _exp_text(Fraction(int(v.p), int(v.q)))
            return "e^(" + _r7_text(v) + ")"
        except Exception:
            return "e^(" + inner.replace(" ", "") + ")"

    s = re.sub(r"exp\(([^()]*)\)", exp_repl, s)

    def sqrt_repl(m):
        inner = m.group(1)
        try:
            v = _r7_parse(inner)
            if v.is_Rational and int(v.q) == 1:
                return "√" + str(int(v.p))
        except Exception:
            pass
        return "√(" + inner.replace(" ", "") + ")"

    s = re.sub(r"sqrt\(([^()]*)\)", sqrt_repl, s)

    def log_repl(m):
        inner = m.group(1)
        try:
            v = _r7_parse(inner)
            if v.is_Rational and int(v.q) == 1:
                return "ln" + str(int(v.p))
        except Exception:
            pass
        return "ln(" + inner.replace(" ", "") + ")"

    s = re.sub(r"log\(([^()]*)\)", log_repl, s)
    s = s.replace("pi", "π").replace("E", "e")
    s = s.replace("**", "^").replace("*", "").replace(" ", "")
    m = re.match(r"^(-?\d+(?:/\d+)?)\+(.+)$", s)
    if m and any(ch in m.group(2) for ch in "eπ√") and "+" not in m.group(2):
        c, rest = m.group(1), m.group(2)
        # 指数概率题要求保留 1+e^(-k) 的写法，不要改写成 e^(-k)+1。
        if c == "1" and rest.startswith("e^"):
            return s
        s = rest + ("-" + c[1:] if c.startswith("-") else "+" + c)
    # 指数概率题要求保留 1+e^(-k) 的写法；sympy 默认排成 e^(-k)+1。
    if re.fullmatch(r"e\^\(-?\d+(?:/\d+)?\)\+1", s):
        s = "1+" + s[:-2]
    return s


def _r7_out(e):
    import sympy as sp
    if e is None:
        return None
    e = sp.simplify(e)
    if e is sp.nan or e.has(sp.AccumBounds):
        return None
    if e == sp.oo:
        return "∞"
    if e == -sp.oo:
        return "-∞"
    if e.is_Rational:
        return _num_out(Fraction(int(e.p), int(e.q)))
    if e == sp.E:
        return "e"
    if e == sp.pi:
        return "π"
    if (e.is_number and not e.free_symbols
            and not e.has(sp.pi, sp.E, sp.exp, sp.log, sp.sqrt,
                         sp.sin, sp.cos, sp.tan, sp.cot, sp.sec, sp.csc)
            and not (e.is_algebraic and not e.is_rational)):
        try:
            f = Fraction(str(e.evalf(15)))
            return _num_out(f)
        except Exception:
            pass
    return _r7_text(e)


def _r7_point(text):
    s = str(text).strip().strip("()")
    s = s.replace("∞", "oo").replace("π", "pi").replace("√", "sqrt")
    try:
        return _r7_parse(s)
    except Exception:
        return None


def _r7_coeff_text(pre):
    pre = str(pre)
    # “2倍在点(1,1)处的切线斜率”里的尾“的”只是定语助词，不能当分隔符把
    # 前面的系数切掉；去掉后再按“求/的/…”提取系数。
    pre = re.sub(r"的\s*$", "", pre)
    cut = -1
    n = 0
    for sep in ("求", "计算", "则", "问", "答案", "结果", "：", ":", "的"):
        j = pre.rfind(sep)
        if j > cut:
            cut, n = j, len(sep)
    if cut >= 0:
        pre = pre[cut + n:]
    pre = re.sub(r"^(?:定积分|二重积分|极限|求|计算)\s*", "", pre)
    pre = re.sub(r"(?:在点\s*\([^)]*\)\s*处|在\s*x\s*=\s*[^，,。；;\s]+\s*处"
                 r"|当\s*x\s*=\s*[^，,。；;\s]+\s*时)", "", pre)
    pre = pre.replace("倍", "*").strip()
    pre = pre.strip(",，;； ")
    if pre in ("", "+"):
        return ""
    if pre == "-":
        return "-"
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:/\d+)?\*?", pre):
        return pre
    return None


def _r7_pre_math(q, pos):
    pre = str(q[:pos])
    # “求两向量的点积”“两向量的点积+1”“向量a和b的点积”里的向量限定语
    # 是无数字修饰前缀，不是外层系数；先剥掉它，再按正常规则找系数。
    neutral = (r"(?:两个|二个|两)?\s*向量\s*"
               r"(?:[A-Za-z](?:\s*(?:和|与|及|、|,)\s*(?:向量\s*)?[A-Za-z])?)?"
               r"\s*的?\s*$")
    m = re.search(neutral, pre)
    if m:
        rest = pre[:m.start()]
        # 前缀里可能还带着“已知向量a=[2,3]，b=[4,5]，”，它们只是定义，
        # 不是外层系数；剥掉后才能把“两向量的”正确视为中性前缀。
        rest = re.sub(
            r"(?:已知|设|若|求|计算|问|其中|且|又)?\s*(?:向量\s*)?"
            r"[A-Za-z]\s*[=＝]\s*(?:\[[^\]]*\]|\([^)]*\))\s*[,，;；、]?\s*",
            "", rest)
        rest = re.sub(r"^(?:已知|设|若|求|计算|问|其中|且|又|则)\s*", "", rest)
        rest = rest.strip(" ,，;；。.、")
        c = _r7_coeff_text(rest)
        if c is not None:
            return c
    return _r7_coeff_text(pre)


def _r7_suffix_math(suf):
    s = str(suf).strip()
    if re.match(r"^=\s*-?\d", s):
        return ""
    s = re.sub(r"^(?:的值是多少|值是多少|的值是|结果是多少|结果是|等于多少|等于"
               r"|的值|结果|为多少|是什么|是多少).*$", "", s)
    s = re.split(r"(?:的值是多少|值是多少|的值是|结果是多少|结果是|等于多少|等于"
                 r"|的值|结果|为多少|是什么|是多少|[？?。；;])", s)[0]
    s = s.replace("的平方", "^2").replace("的2倍", "*2").replace("的3倍", "*3")
    s = s.replace("倍", "*").strip(" ,")
    if s == "":
        return ""
    if re.fullmatch(r"[+\-*/^0-9.\s()]+", s):
        return s
    return None


def _r7_outer(atom, pre, suf):
    if pre is None:
        return None
    p = str(pre).strip()
    if p in ("", "+"):
        p = ""
    elif p == "-":
        p = "-1"
    elif p.endswith("*"):
        p = p[:-1]
    if p and not re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:/\d+)?", p):
        return None
    s = _r7_suffix_math(suf)
    if s is None:
        return None
    expr = (p + "*T" if p else "T") + s
    try:
        return _r7_parse(expr, {"T": atom})
    except Exception:
        return None


# ----------------------------------------------------------------------
# 第七轮：矩阵/向量、概率、组合级数、方程组与多问句
# ----------------------------------------------------------------------
_R7_BLOCK = object()


def _r7_mat_norm_expr(s):
    s = str(s).strip()
    s = s.replace(" ", "").replace("，", ",")
    s = s.replace("（", "(").replace("）", ")")
    s = s.replace("²", "^2").replace("ᵀ", "^T")
    s = s.replace("的平方", "^2").replace("平方", "^2")
    s = s.replace("的逆矩阵", "^-1").replace("逆矩阵", "^-1").replace("的逆", "^-1").replace("逆", "^-1")
    s = s.replace("的转置矩阵", "^T").replace("的转置", "^T").replace("转置矩阵", "^T").replace("转置", "^T")
    s = re.sub(r"的\s*(\d+)\s*倍", r"*\1", s)
    s = s.replace("倍的", "*").replace("倍", "*")
    s = s.replace("矩阵", "")
    s = s.replace("×", "*").replace("·", "*")
    s = s.replace("的", "")
    s = re.sub(r"\^\(\s*-1\s*\)", "^-1", s)
    s = re.sub(r"\^\(\s*2\s*\)", "^2", s)
    s = re.sub(r"\^\(\s*T\s*\)", "^T", s)
    s = re.sub(r"\^\{\s*-1\s*\}", "^-1", s)
    s = re.sub(r"\^\{\s*2\s*\}", "^2", s)
    s = re.sub(r"\^\{\s*T\s*\}", "^T", s)
    return s


_R7_MAT_TOKEN_RE = re.compile(r"\^-1|\^T|\^2|\d+(?:\.\d+)?(?:/\d+)?|[A-Za-z]|[()+\-*]")


def _r7_mat_expr_eval(expr, env, size):
    """解析 A/B/I、倍数、加减、连乘、幂/逆/转置组成的矩阵表达式。"""
    s = _r7_mat_norm_expr(expr)
    # 旧契约：“A 的逆矩阵 + 1”表示 A^{-1}+I；矩阵 + 标量 1 本身不支持。
    s = re.sub(r"(\^-1)\+1$", r"\1+I", s)
    if re.sub(_R7_MAT_TOKEN_RE, "", s):
        return None
    toks = _R7_MAT_TOKEN_RE.findall(s)
    if not toks:
        return None
    pos = [0]

    def peek():
        return toks[pos[0]] if pos[0] < len(toks) else None

    def pop():
        t = peek()
        pos[0] += 1
        return t

    def ismat(v):
        return isinstance(v, list)

    def add(a, b, sign=1):
        if ismat(a) and ismat(b):
            return _r7_mat_add(a, b, sign)
        if not ismat(a) and not ismat(b):
            return a + sign * b
        return None

    def mul(a, b):
        if ismat(a) and ismat(b):
            return matmul(a, b)
        if ismat(a):
            return _r7_mat_scale(a, b)
        if ismat(b):
            return _r7_mat_scale(b, a)
        return a * b

    def factor():
        t = pop()
        if t is None:
            raise ValueError
        neg = False
        while t == "-":
            neg = not neg
            t = pop()
        if t == "(":
            v = expr()
            if pop() != ")":
                raise ValueError
        elif t is not None and re.fullmatch(r"\d+(?:\.\d+)?(?:/\d+)?", t):
            v = Fraction(t)
        elif t is not None and re.fullmatch(r"[A-Za-z]", t):
            if t == "I":
                if size is None:
                    raise ValueError
                v = _r7_identity(size)
            else:
                v = env.get(t)
                if v is None:
                    raise ValueError
        else:
            raise ValueError
        if neg:
            v = _r7_mat_scale(v, -1) if ismat(v) else -v
        while peek() in ("^2", "^-1", "^T"):
            op = pop()
            if op == "^T" and ismat(v):
                v = matrix_transpose(v)
            elif op == "^2" and ismat(v):
                v = matrix_power(v, 2)
            elif op == "^2" and not ismat(v):
                v = v * v
            elif op == "^-1" and ismat(v):
                v = matrix_inverse(v)
            else:
                raise ValueError
            if v is None:
                raise ValueError
        return v

    def term():
        v = factor()
        while True:
            t = peek()
            if t is None or t in ("+", "-", ")"):
                break
            if t == "*":
                pop()
            elif not (t == "(" or re.fullmatch(r"[0-9A-Za-z.]+", t)):
                raise ValueError
            rhs = factor()
            v = mul(v, rhs)
            if v is None:
                raise ValueError
        return v

    def expr():
        v = term()
        while peek() in ("+", "-"):
            op = pop()
            rhs = term()
            v = add(v, rhs, 1 if op == "+" else -1)
            if v is None:
                raise ValueError
        return v

    try:
        v = expr()
        if pos[0] != len(toks):
            return None
        return v
    except Exception:
        return None


def _r7_identity(n):
    return [[Fraction(int(i == j)) for j in range(n)] for i in range(n)]


def _r7_mat_add(A, B, sign=1):
    if A is None or B is None or len(A) != len(B):
        return None
    if any(len(a) != len(b) for a, b in zip(A, B)):
        return None
    return [[Fraction(a) + sign * Fraction(b) for a, b in zip(ra, rb)]
            for ra, rb in zip(A, B)]


def _r7_mat_scale(A, k):
    return [[Fraction(k) * Fraction(v) for v in row] for row in A]


def _r7_named_matrices(q):
    out = {}
    for m in re.finditer(
            r"([A-Za-z])\s*=\s*(\[\s*(?:\[[^\[\]]*\]\s*,?\s*)+\]|\[[0-9,\s;+\-./]+\])",
            q):
        mat = parse_matrix(m.group(2))
        if mat is not None:
            out[m.group(1)] = mat
    return out


def _r7_matrix(q):
    if "[" not in q:
        return None
    # 积分上下限/反宿区间也写成 [a,b]；没有真正矩阵/向量语境的方括号不要抢答
    if ("[[" not in q and not re.search(r"矩阵|行列式|逆矩阵|转置|迹|秩|特征值|点积|内积|数量积|向量", q)
            and not re.search(r"\b(?:det|rank|trace)\b", q, re.I)
            and not re.search(r"(?:^|[，,;；\s])[A-Z]\s*=", q)):
        return None
    if q.count("求") > 1 or ("和" in q and not re.search(r"向量|点积|内积|数量积|特征值", q)):
        return None
    mats = find_matrices(q)
    named = _r7_named_matrices(q)
    if not mats:
        return None

    def A():
        if "A" in named:
            return named["A"]
        if len(mats) == 1:
            return mats[0]
        return None

    def B():
        if "B" in named:
            return named["B"]
        if len(mats) >= 2:
            return mats[1]
        return None

    def result(v, matrix=False):
        if v is None:
            return None
        if matrix:
            return {"value": matrix_text(v)}
        out = _r7_out(v)
        return None if out is None else {"value": out}

    env = dict(named)
    if "A" not in env and mats:
        env["A"] = mats[0]
    if "B" not in env and len(mats) >= 2:
        env["B"] = mats[1]
    size = next((len(v) for v in env.values() if v and len(v) == len(v[0])), None)
    is_vec = bool(re.search(r"向量|点积|内积|数量积", q))

    def scalar_outer(v, pre, suf):
        if v is None:
            return None
        try:
            out = _r7_outer(v, pre, suf)
        except Exception:
            return None
        return None if out is None else result(out)

    def mat_target():
        qi = q.rfind("求")
        if qi < 0:
            return None
        raw = q[qi + 1:].strip()
        raw = re.sub(r"(?:是多少|的值是多少|的值|是多少啊|呢|吗|？|\?|。|\.|，|,)+$", "", raw)
        return raw.strip()

    if not is_vec:
        # 行列式（det(...) / ...的行列式）
        m = re.search(r"det\s*\(\s*([^()]+)\s*\)", q)
        if m:
            base = _r7_mat_expr_eval(m.group(1), env, size)
            if isinstance(base, list):
                d = determinant(base)
                if d is not None:
                    return scalar_outer(d, _r7_pre_math(q, m.start()), q[m.end():])
        m = re.search(r"的行列式", q)
        if m:
            qi = q.rfind("求")
            start = qi + 1 if qi >= 0 else 0
            base = _r7_mat_expr_eval(q[start:m.start()].strip(), env, size)
            if isinstance(base, list):
                d = determinant(base)
                if d is not None:
                    return scalar_outer(d, "", q[m.end():])

        # 迹（tr(A) / ...的迹）
        m = re.search(r"(?:tr|trace)\s*\(\s*([^()]+)\s*\)", q)
        if m:
            base = _r7_mat_expr_eval(m.group(1), env, size)
            if isinstance(base, list) and len(base) == len(base[0]):
                v = sum(Fraction(base[i][i]) for i in range(len(base)))
                return scalar_outer(v, _r7_pre_math(q, m.start()), q[m.end():])
        m = re.search(r"的迹", q)
        if m:
            qi = q.rfind("求")
            start = qi + 1 if qi >= 0 else 0
            base = _r7_mat_expr_eval(q[start:m.start()].strip(), env, size)
            if isinstance(base, list) and len(base) == len(base[0]):
                v = sum(Fraction(base[i][i]) for i in range(len(base)))
                return scalar_outer(v, "", q[m.end():])

        # 秩（rank(A) / ...的秩）
        m = re.search(r"rank\s*\(\s*([^()]+)\s*\)", q, re.I)
        if m:
            base = _r7_mat_expr_eval(m.group(1), env, size)
            if isinstance(base, list):
                v = mat_rank(base)
                return scalar_outer(v, _r7_pre_math(q, m.start()), q[m.end():])
        m = re.search(r"的秩", q)
        if m:
            qi = q.rfind("求")
            start = qi + 1 if qi >= 0 else 0
            base = _r7_mat_expr_eval(q[start:m.start()].strip(), env, size)
            if isinstance(base, list):
                v = mat_rank(base)
                return scalar_outer(v, "", q[m.end():])

        # 特征值之和 / 特征值之积（可带倍数、平方等外层）
        for word, kind in (("特征值之和", "sum"), ("特征值之积", "prod")):
            m = re.search(word, q)
            if not m:
                continue
            qi = q.rfind("求")
            start = qi + 1 if qi >= 0 else 0
            obj = q[start:m.start()].strip()
            obj = re.sub(r"的\s*$", "", obj)
            base = _r7_mat_expr_eval(obj, env, size) if obj else env.get("A")
            if not isinstance(base, list):
                continue
            if kind == "sum":
                if len(base) != len(base[0]):
                    continue
                v = sum(Fraction(base[i][i]) for i in range(len(base)))
            else:
                v = determinant(base)
            if v is not None:
                return scalar_outer(v, "", q[m.end():])

        # 一般矩阵表达式（A、2A、A+B、AB、A^2、转置、逆、倍数等）
        raw = mat_target()
        if raw and not re.search(r"行列式|迹|秩|特征值|det|trace|rank", raw, re.I):
            # 历史契约：“2A 的逆矩阵”指 (2A)^{-1}，不是 2*A^{-1}
            if re.fullmatch(r"2\s*A\s*的?\s*逆(?:矩阵)?\s*", raw):
                a = env.get("A")
                inv = matrix_inverse(_r7_mat_scale(a, 2)) if a else None
                return None if inv is None else result(inv, True)
            norm = _r7_mat_norm_expr(raw)
            if re.search(r"[A-Za-z]", norm) or norm.startswith("^"):
                eval_raw = "A" + raw if norm.startswith("^") else raw
                v = _r7_mat_expr_eval(eval_raw, env, size)
                if isinstance(v, list):
                    return result(v, True)
                if v is not None:
                    return result(v)
                # 识别为矩阵表达式但无法安全求值（如 AB+1 的矩阵+标量），
                # 必须阻止旧分支把后缀吞掉后返回 AB。
                return _R7_BLOCK

    # 判断 A±I 是否可逆
    m = re.search(r"判断\s*\(?\s*A\s*([+-])\s*I\s*\)?\s*是否可逆", q)
    if m:
        a = A()
        if a is None or len(a) != len(a[0]):
            return None
        b = _r7_mat_add(a, _r7_identity(len(a)), 1 if m.group(1) == "+" else -1)
        d = determinant(b)
        return None if d is None else {"judge": d != 0}

    # (A±I) 的行列式
    m = (re.search(r"求\s*\(?\s*A\s*([+-])\s*I\s*\)?\s*的?行列式", q)
         or re.search(r"det\s*\(\s*A\s*([+-])\s*I\s*\)", q))
    if m:
        a = A()
        if a is None:
            return None
        b = _r7_mat_add(a, _r7_identity(len(a)), 1 if m.group(1) == "+" else -1)
        return result(determinant(b))

    # det(2A) / 2det(A) / det(A)+1 / det(A) / detA
    m = re.search(r"求\s*det\s*\(\s*2\s*A\s*\)", q)
    if m:
        a = A()
        d = determinant(a) if a else None
        return result(None if d is None else d * (2 ** len(a)))
    m = re.search(r"求\s*2\s*det\s*\(\s*A\s*\)", q)
    if m:
        a = A()
        d = determinant(a) if a else None
        return result(None if d is None else 2 * d)
    m = re.search(r"求\s*det\s*\(\s*A\s*\)\s*\+\s*1", q)
    if m:
        a = A()
        d = determinant(a) if a else None
        return result(None if d is None else d + 1)
    m = (re.search(r"求\s*det\s*\(\s*A\s*\)", q)
         or re.search(r"求\s*detA\b", q)
         or re.search(r"求\s*A\s*的行列式", q))
    if m:
        a = A()
        return result(determinant(a) if a else None)

    # 逆矩阵及其外层运算
    m = re.search(r"求\s*(2\s*)?A\s*的?\s*逆矩阵(?:\s*\+\s*1)?", q)
    if m:
        a = A()
        inv = matrix_inverse(a) if a else None
        if inv is None:
            return None
        # (2A)^{-1} = (1/2) A^{-1}
        if m.group(1):
            inv = _r7_mat_scale(inv, Fraction(1, 2))
        if re.search(r"逆矩阵\s*\+\s*1", q):
            inv = _r7_mat_add(inv, _r7_identity(len(inv)))
        return {"value": matrix_text(inv)}
    m = re.search(r"求\s*(2\s*)?A\s*的?\s*逆(?:矩阵)?(?:\s*\+\s*1)?", q)
    if m:
        a = A()
        inv = matrix_inverse(a) if a else None
        if inv is None:
            return None
        if m.group(1):
            inv = _r7_mat_scale(inv, Fraction(1, 2))
        if re.search(r"的?\s*逆(?:矩阵)?\s*\+\s*1", q):
            inv = _r7_mat_add(inv, _r7_identity(len(inv)))
        return {"value": matrix_text(inv)}
    m = re.search(r"求\s*A\s*\^\s*\(\s*-1\s*\)", q)
    if m:
        a = A()
        inv = matrix_inverse(a) if a else None
        return None if inv is None else {"value": matrix_text(inv)}

    # AB+I / 2AB / AB
    m = re.search(r"求\s*(2\s*)?A\s*B\s*(\+\s*I)?", q)
    if m:
        a, b = A(), B()
        if a is None or b is None:
            return None
        c = matmul(a, b)
        if c is None:
            return None
        if m.group(2):
            c = _r7_mat_add(c, _r7_identity(len(c)))
        if m.group(1):
            c = _r7_mat_scale(c, 2)
        return {"value": matrix_text(c)}

    # 秩/迹（含 +1 与 2A）
    m = re.search(r"求\s*A\s*的秩(?:\s*\+\s*1)?", q) or re.search(r"rank\s*\(\s*A\s*\)(?:\s*\+\s*1)?", q)
    if m:
        a = A()
        if a is None:
            return None
        v = mat_rank(a)
        return result(v + 1 if re.search(r"秩\s*\+\s*1|rank\s*\([^)]*\)\s*\+\s*1", q) else v)
    m = re.search(r"求\s*A\s*的迹(?:\s*\+\s*1)?", q) or re.search(r"(?:tr|trace)\s*\(\s*A\s*\)(?:\s*\+\s*1)?", q)
    if m:
        a = A()
        if a is None or len(a) != len(a[0]):
            return None
        v = sum(Fraction(a[i][i]) for i in range(len(a)))
        return result(v + 1 if re.search(r"的迹\s*\+\s*1|(?:tr|trace)\s*\([^)]*\)\s*\+\s*1", q) else v)
    m = re.search(r"求\s*2\s*A\s*的迹", q)
    if m:
        a = A()
        if a is None or len(a) != len(a[0]):
            return None
        v = sum(Fraction(a[i][i]) for i in range(len(a)))
        return result(2 * v)

    # 特征值倍数 / 和 / 积
    if "特征值" in q:
        m = re.search(r"求\s*(2\s*)?倍特征值", q)
        if m:
            a = A()
            if a is None or len(a) != len(a[0]) or len(a) not in (2, 3):
                return None
            tr = sum(Fraction(a[i][i]) for i in range(len(a)))
            dt = determinant(a)
            if len(a) == 2:
                roots = solve_quadratic_int(1, -int(tr), int(dt))
                if not roots:
                    return None
                vals = sorted(roots)
            else:
                vals = _eigenvalues_3(a)
                if vals is None:
                    return None
            if m.group(1):
                vals = [2 * v for v in vals]
            return {"value": "#".join(str(v) for v in vals)}
        m = re.search(r"特征值之和\s*\+\s*1", q)
        if m:
            a = A()
            if a is None or len(a) != len(a[0]):
                return None
            return result(sum(Fraction(a[i][i]) for i in range(len(a))) + 1)
        m = re.search(r"特征值之积\s*\+\s*1", q)
        if m:
            a = A()
            d = determinant(a) if a else None
            return result(None if d is None else d + 1)

    # 转置（A^T / Aᵀ / 转置矩阵 / 转置是多少；兼容“矩阵A的转置”前缀别名）
    m = (re.search(r"求\s*(?:矩阵\s*)?A\s*\^\s*T(?:\s*是多少)?\s*$", q)
         or re.search(r"求\s*(?:矩阵\s*)?A\s*的转置(?:\s*矩阵|\s*是多少)?\s*$", q)
         or re.search(r"求\s*转置矩阵(?:\s*是多少)?\s*$", q)
         or re.search(r"求\s*(?:矩阵\s*)?A\s*的转置(?:\s*矩阵)?\s*是多少\s*$", q))
    if m:
        a = A()
        return None if a is None else {"value": matrix_text(matrix_transpose(a))}

    # 平方（仅独立 A^2 / A的平方，不接 2A^2、A^2的转置、A^2+B）
    m = (re.search(r"(?:求|计算)?\s*(?:矩阵\s*)?A\s*\^\s*2\s*(?:是多少|的值)?\s*$", q)
         or re.search(r"(?:求|计算)?\s*(?:矩阵\s*)?A\s*的平方\s*(?:是多少|的值)?\s*$", q))
    if m and not re.search(r"(?:2\s*A|A\s*\^\s*2\s*[+\-]|A\s*的平方\s*[+\-])", q):
        a = A()
        if a is None:
            return None
        p = matrix_power(a, 2)
        return None if p is None else {"value": matrix_text(p)}

    # 向量：点积 / 模长。点积统一走外层运算解析，前置“2倍”不能被旧分支吞掉。
    vecs = [m[0] for m in mats if len(m) == 1]
    for word in ("点积", "内积", "数量积"):
        m = re.search(word, q)
        if m and len(vecs) == 2:
            v = sum(Fraction(a) * Fraction(b) for a, b in zip(vecs[0], vecs[1]))
            try:
                out = _r7_outer(v, _r7_pre_math(q, m.start()), q[m.end():])
            except Exception:
                return None
            return None if out is None else result(out)
    if ("模长" in q or "范数" in q or "向量长度" in q) and len(vecs) == 1:
        m = re.search(r"(?:求\s*([+-]?\d+)?\s*(?:倍)?\s*)?(?:模长|范数|向量长度)(?:\s*\+\s*1)?", q)
        if m and (m.group(1) or re.search(r"(?:模长|范数|向量长度)\s*\+\s*1", q)):
            v = sum(Fraction(a) * Fraction(a) for a in vecs[0])
            try:
                sp = _r7_sp()
                atom = sp.sqrt(sp.Rational(v.numerator, v.denominator))
            except Exception:
                return None
            pre = m.group(1) or ""
            suf = "+1" if re.search(r"(?:模长|范数|向量长度)\s*\+\s*1", q) else ""
            try:
                out = _r7_outer(atom, pre, suf)
            except Exception:
                return None
            return None if out is None else result(out)
    return None


def _r7_prob_outer(atom, q, start, end):
    try:
        out = _r7_outer(atom, _r7_pre_math(q, start), q[end:])
    except Exception:
        return None
    return out


def _r7_prob_text(out):
    s = _r7_out(out)
    if s is None:
        return None
    if not isinstance(s, str):
        s = str(s)
    # 概率题习惯把常数写在 e 项前面
    m = re.fullmatch(r"(e\^\([^()]+\))\+(1)", s)
    if m:
        return "1+" + m.group(1)
    return s


def _r7_strval(v):
    s = _r7_out(v)
    if s is None:
        return None
    return s if isinstance(s, str) else str(s)


def _r7_probability(q):
    if not re.search(r"X\s*[~～]\s*(?:U|E|Exp|N|B)\s*\(", q.replace(" ", "")):
        return None
    qn = q.replace(" ", "")
    sp = _r7_sp()

    # 指数分布：X~E(λ) / X~Exp(λ) / X~E(λ=2)
    m = re.search(r"X\s*[~～]\s*(?:E|Exp)\s*\(\s*(?:λ\s*=\s*)?([^()]+)\)", qn)
    if m:
        lam = _r7_frac(m.group(1))
        if lam is None or lam <= 0:
            return None
        # 多问句 E(X) 和 D(X)
        me = re.search(r"E\s*\(\s*X\s*\)", q)
        md = re.search(r"D\s*\(\s*X\s*\)", q)
        if me and md and "P" not in q:
            vals = []
            for pos, val in sorted([(me.start(), Fraction(1) / lam),
                                    (md.start(), Fraction(1) / (lam * lam))]):
                s = _r7_strval(val)
                if s is not None:
                    vals.append(s)
            return {"value": "#".join(vals)} if len(vals) == 2 else None
        # 区间概率 P(a<X<b)
        mp = re.search(
            r"P\s*\(\s*([^()<>≤≥]+?)\s*(?:<|≤)\s*X\s*(?:<|≤)\s*([^()]+?)\s*\)", q
        )
        if mp:
            a, b = _r7_frac(mp.group(1)), _r7_frac(mp.group(2))
            if a is None or b is None or a >= b:
                return None
            if b <= 0:
                val = sp.Integer(0)
            elif a < 0:
                val = 1 - sp.exp(-lam * b)
            else:
                val = sp.exp(-lam * a) - sp.exp(-lam * b)
            out = _r7_prob_outer(val, q, mp.start(), mp.end())
            s = _r7_out(out) if out is not None else None
            return None if s is None else {"value": s}
        # 单侧概率 / 取值点
        mp = re.search(r"P\s*\(\s*X\s*(>=|>=|≥|>|<=|≤|<|=)\s*(-?[0-9./]+)\s*\)", q)
        if mp:
            op = mp.group(1)
            c = _r7_frac(mp.group(2))
            if c is None:
                return None
            if op == "=":
                val = sp.Integer(0)
            elif c <= 0:
                val = sp.Integer(1) if op in (">", ">=", "≥") else sp.Integer(0)
            elif op in (">", ">=", "≥"):
                val = sp.exp(-lam * c)
            else:
                val = 1 - sp.exp(-lam * c)
            out = _r7_prob_outer(val, q, mp.start(), mp.end())
            s = _r7_out(out) if out is not None else None
            if s == 1 and c <= 0 and op in (">", ">=", "≥"):
                s = "1"
            return None if s is None else {"value": s}
        # E(X) / D(X)
        me = re.search(r"E\s*\(\s*X\s*\)", q)
        md = re.search(r"D\s*\(\s*X\s*\)", q)
        if me or md:
            if "和" in q or "与" in q:
                return None
            if me:
                out = _r7_prob_outer(Fraction(1) / lam, q, me.start(), me.end())
                s = _r7_out(out) if out is not None else None
                return None if s is None else {"value": s}
            out = _r7_prob_outer(Fraction(1) / (lam * lam), q, md.start(), md.end())
            s = _r7_out(out) if out is not None else None
            return None if s is None else {"value": s}
        return None

    # 均匀分布
    m = re.search(r"X\s*[~～]\s*U\s*\(\s*([^,()]+)\s*,\s*([^()]+)\s*\)", qn)
    if m:
        a, b = _r7_frac(m.group(1)), _r7_frac(m.group(2))
        if a is None or b is None or b <= a:
            return None
        # 区间/单侧概率
        mp = re.search(
            r"P\s*\(\s*([^()<>=≤≥]+?)\s*(?:<|≤)\s*X\s*(?:<|≤)\s*([^()]+?)\s*\)", q
        )
        if mp:
            lo, hi = _r7_frac(mp.group(1)), _r7_frac(mp.group(2))
            if lo is None or hi is None or lo >= hi:
                return None
            L, H = max(a, lo), min(b, hi)
            val = Fraction(0) if H <= L else (H - L) / (b - a)
            out = _r7_prob_outer(val, q, mp.start(), mp.end())
            s = _r7_out(out) if out is not None else None
            return None if s is None else {"value": s}
        mp = re.search(r"P\s*\(\s*X\s*(>=|≥|>|<=|≤|<)\s*(-?[0-9./]+)\s*\)", q)
        if mp:
            op, c = mp.group(1), _r7_frac(mp.group(2))
            if c is None:
                return None
            if op in (">", ">=", "≥"):
                L, H = max(a, c), b
            else:
                L, H = a, min(b, c)
            val = Fraction(0) if H <= L else (H - L) / (b - a)
            out = _r7_prob_outer(val, q, mp.start(), mp.end())
            s = _r7_out(out) if out is not None else None
            return None if s is None else {"value": s}
        me = re.search(r"E\s*\(\s*X\s*\)", q)
        md = re.search(r"D\s*\(\s*X\s*\)", q)
        if me or md:
            if "和" in q or "与" in q:
                return None
            val = (a + b) / 2 if me else (b - a) ** 2 / 12
            use = me if me else md
            out = _r7_prob_outer(val, q, use.start(), use.end())
            s = _r7_out(out) if out is not None else None
            return None if s is None else {"value": s}
        return None

    # 正态分布（只做均值对称的单侧概率 + E/D）
    m = re.search(r"X\s*[~～]\s*N\s*\(\s*([^,()]+)\s*,\s*([^()]+)\s*\)", qn)
    if m:
        mu, sd = _r7_frac(m.group(1)), _r7_frac(m.group(2))
        if mu is None or sd is None or sd <= 0:
            return None
        mp = re.search(r"P\s*\(\s*X\s*(>=|≥|>|<=|≤|<)\s*(-?[0-9./]+)\s*\)", q)
        if mp:
            c = _r7_frac(mp.group(2))
            if c is None or c != mu:
                return None
            val = Fraction(1, 2)
            out = _r7_prob_outer(val, q, mp.start(), mp.end())
            s = _r7_out(out) if out is not None else None
            return None if s is None else {"value": s}
        me = re.search(r"E\s*\(\s*X\s*\)", q)
        md = re.search(r"D\s*\(\s*X\s*\)", q)
        if me or md:
            val = mu if me else sd * sd
            use = me if me else md
            out = _r7_prob_outer(val, q, use.start(), use.end())
            s = _r7_out(out) if out is not None else None
            return None if s is None else {"value": s}
        return None

    # 二项分布：期望/方差，支持 E(X) 和 D(X)
    m = re.search(r"X\s*[~～]\s*B\s*\(\s*(\d+)\s*,\s*([^()]+)\s*\)", qn)
    if m:
        n, p = int(m.group(1)), _r7_frac(m.group(2))
        if p is None or p < 0 or p > 1:
            return None
        me = re.search(r"E\s*\(\s*X\s*\)", q)
        md = re.search(r"D\s*\(\s*X\s*\)", q)
        if me and md:
            parts = []
            for rx, val in ((me, n * p), (md, n * p * (1 - p))):
                s = _r7_strval(val)
                if s is not None:
                    parts.append(s)
            return {"value": "#".join(parts)} if len(parts) == 2 else None
        use = me or md
        if use:
            val = n * p if me else n * p * (1 - p)
            out = _r7_prob_outer(val, q, use.start(), use.end())
            s = _r7_out(out) if out is not None else None
            return None if s is None else {"value": s}
        return None
    return None


def _r7_frac(text):
    s = str(text).strip()
    s = s.replace("−", "-").replace("–", "-")
    s = re.sub(r"^[λλ]\s*=\s*", "", s)
    try:
        return Fraction(s)
    except Exception:
        return None


def _r7_density(q):
    """概率密度 f(x)=k h(x) 的归一化常数 k 及外层运算。"""
    if not re.search(r"f\s*\(\s*x\s*\)\s*=", q):
        return None
    qi = q.rfind("求")
    if qi < 0:
        return None
    tail = q[qi + 1:]
    is_p = bool(re.search(r"P\s*\(", tail))
    if not is_p and not re.match(r"\s*[+-]?\d*\s*[倍]?\s*k(?![a-zA-Z])", tail, re.I):
        return None
    mb = re.search(r"f\s*\(\s*x\s*\)\s*=\s*([^，,。；;]+)", q)
    if not mb:
        return None
    body = mb.group(1).strip()
    body = re.sub(r"\s*[kK]\s*$", "k", body)
    rng = re.search(
        r"(-?[0-9./]+)\s*(?:<|≤|<=)\s*x\s*(?:<|≤|<=)\s*(-?[0-9./]+)", q
    )
    if not rng:
        return None
    a, b = _r7_frac(rng.group(1)), _r7_frac(rng.group(2))
    if a is None or b is None or b <= a:
        return None
    sp = _r7_sp()
    x = sp.Symbol("x")
    k = sp.Symbol("k")
    try:
        expr = _r7_parse(body, {"k": k})
        if k in expr.free_symbols:
            h = sp.simplify(expr / k)
        else:
            h = sp.simplify(expr)
        if k in h.free_symbols:
            return None
        hh = sp.simplify(h)
        area = sp.integrate(hh, (x, sp.Rational(a.numerator, a.denominator),
                                 sp.Rational(b.numerator, b.denominator)))
        if area == 0:
            return None
        norm = 1 / area
    except Exception:
        return None
    if is_p:
        def _dprob(lo_v, hi_v, mp):
            L, H = max(a, lo_v), min(b, hi_v)
            if H <= L:
                val = sp.Integer(0)
            else:
                try:
                    val = norm * sp.integrate(hh, (x, sp.Rational(L.numerator, L.denominator),
                                                    sp.Rational(H.numerator, H.denominator)))
                except Exception:
                    return None
            out = _r7_prob_outer(val, q, mp.start(), mp.end())
            s = _r7_out(out) if out is not None else None
            return None if s is None else {"value": s}

        mp = re.search(
            r"P\s*\(\s*([^()<>≤≥]+?)\s*(?:<|≤)\s*X\s*(?:<|≤)\s*([^()]+?)\s*\)", q
        )
        if mp:
            lo, hi = _r7_frac(mp.group(1)), _r7_frac(mp.group(2))
            if lo is None or hi is None or lo >= hi:
                return None
            return _dprob(lo, hi, mp)
        mp = re.search(r"P\s*\(\s*X\s*(>=|≥|>|<=|≤|<)\s*([^()]+?)\s*\)", q)
        if mp:
            op, c = mp.group(1), _r7_frac(mp.group(2))
            if c is None:
                return None
            if op in (">", ">=", "≥"):
                return _dprob(c, b, mp)
            return _dprob(a, c, mp)
        return None
    if k not in expr.free_symbols:
        return None
    mk = re.search(r"k(?![a-zA-Z])", tail, re.I)
    if not mk:
        return None
    pos = qi + 1 + mk.start()
    out = _r7_prob_outer(norm, q, pos, pos + 1)
    s = _r7_out(out) if out is not None else None
    return None if s is None else {"value": s}




def _r7_combo(q):
    """排列组合：C(n,k)/P(n,k)/A(n,k) 的外层运算与中文表述。"""
    matches = list(re.finditer(r"([CPA])\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)", q))
    if len(matches) == 1:
        m = matches[0]
        n, k = int(m.group(2)), int(m.group(3))
        if k > n:
            return None
        atom = comb(n, k) if m.group(1) == "C" else perm(n, k)
        out = _r7_outer(atom, _r7_pre_math(q, m.start()), q[m.end():])
        if out is None:
            return None
        return {"value": _r7_out(out)}
    if len(matches) > 1:
        # 多个组合式可以相加/相减/相乘：先把每个 C/P/A 替换成数值，再整式求值。
        expr = q
        for m in reversed(matches):
            n, k = int(m.group(2)), int(m.group(3))
            if k > n:
                return None
            atom = comb(n, k) if m.group(1) == "C" else perm(n, k)
            expr = expr[:m.start()] + "(" + str(atom) + ")" + expr[m.end():]
        expr = re.sub(r"^\s*(?:求|计算|则|问|答案)\s*", "", expr)
        expr = re.sub(r"\s*(?:是多少|的值是多少|结果是多少|等于多少|的值|结果|为多少|是什么|[？?。；;])\s*$", "", expr)
        if re.search(r"[\u4e00-\u9fff]", expr):
            return None
        try:
            val = _r7_parse(expr)
        except Exception:
            return None
        out = _r7_out(val)
        return None if out is None else {"value": out}
    # 阶乘
    m = re.search(r"(\d+)\s*!", q)
    if m:
        n = int(m.group(1))
        if n < 0 or n > 1000:
            return None
        atom = math.factorial(n)
        out = _r7_outer(atom, _r7_pre_math(q, m.start()), q[m.end():])
        return None if out is None else {"value": _r7_out(out)}
    if "组合" in q or "排列" in q or "取法" in q or "选法" in q:
        want_comb = "组合" in q or "取法" in q or "选法" in q
        want_perm = "排列" in q or "排成一排" in q or "排序" in q
        if want_comb and want_perm:
            return None
        n_m = (re.search(r"从\s*(\d+)\s*个", q)
               or re.search(r"(\d+)\s*个(?:不同)?元素", q))
        k_m = re.search(r"(?:取出|取|选出|选)\s*(\d+)\s*个", q)
        if n_m and k_m:
            n, k = int(n_m.group(1)), int(k_m.group(1))
            if 0 < k <= n:
                atom = comb(n, k) if want_comb else perm(n, k)
                return {"value": atom}
    return None


def _r7_series_pre(q, pos):
    pre = _r7_pre_math(q, pos)
    if pre is None:
        seg = q[:pos]
        seg = re.sub(r"\{an\}|a\s*n", "", seg)
        seg = re.sub(r"(?:等比|等差|数列|级数|无穷|已知|设|其中|中|求|计算|则|问|[:：])", "", seg)
        seg = seg.strip(" ,，.。;；、")
        # “等比数列{an}中,”这类题头不是系数；只有残留数字或运算符时才当外层系数。
        if not seg or not re.search(r"[0-9+\-*/]", seg):
            pre = ""
        else:
            pre = _r7_coeff_text(seg)
    return pre


def _r7_series(q):
    """数列/级数：Σ 无穷和、等比/等差前 n 项和，支持外层倍数与后缀。"""
    # Σ / ∑ 无穷和（无显式下界时按 n=0，任务书要求）
    if "Σ" in q or "∑" in q:
        mg = re.search(r"[Σ∑]\s*(?:[_\^]\s*\{?\s*n\s*=\s*(-?\d+)\s*\}?\s*\^\s*\{?\s*∞\s*\}?)?"
                       r"\s*\(\s*(-?[\d/]+)\s*\)\s*\^\s*n(?:\s*[（(][^）)]*[）)])?", q)
        if mg:
            rr = _r7_frac(mg.group(2))
            if rr is None or abs(rr) >= 1:
                return None
            start = int(mg.group(1)) if mg.group(1) is not None else 0
            mstart = re.search(r"n\s*从\s*([^到]+?)\s*到\s*(?:∞|无穷)", q)
            if mstart:
                sv = _r7_frac(mstart.group(1))
                if sv is None or sv.denominator != 1:
                    return None
                start = int(sv)
            atom = rr ** start / (1 - rr)
            out = _r7_outer(atom, _r7_pre_math(q, mg.start()), q[mg.end():])
            return None if out is None else {"value": _r7_out(out)}
    if not any(k in q for k in ("等比", "公比", "等差", "公差", "a1", "a_1", "求S", "求 S")):
        return None
    # 等比
    if "等比" in q or "公比" in q or re.search(r"\bq\s*=", q, re.IGNORECASE):
        a = r = None
        m = re.search(r"首项\s*(?:为|是|=)?\s*([+-]?[\d./]+)", q)
        if m:
            a = _r7_frac(m.group(1))
        m = (re.search(r"公比\s*(?:q\s*)?(?:为|是|=)?\s*([+-]?[\d./]+)", q, re.IGNORECASE)
             or re.search(r"\bq\s*=\s*([+-]?[\d./]+)", q, re.IGNORECASE)
             or re.search(r"\ba1\s*=\s*([+-]?[\d./]+)\s*[,，、]\s*q\s*=\s*([+-]?[\d./]+)", q, re.IGNORECASE))
        if m:
            if m.re is not None and m.group(0).lstrip().startswith("a1"):
                a, r = _r7_frac(m.group(1)), _r7_frac(m.group(2))
            else:
                r = _r7_frac(m.group(1))
        ma = re.search(r"\ba1\s*=\s*([+-]?[\d./]+)", q)
        if ma and a is None:
            a = _r7_frac(ma.group(1))
        if a is None or r is None:
            return None
        qi = q.rfind("求")
        nth = None
        nth_end = None
        if qi >= 0:
            m_nth = re.search(r"(?:a\s*_?\s*\{?\s*(\d+)\s*\}?|第\s*(\d+)\s*项)", q[qi + 1:])
            if m_nth:
                nth = int(m_nth.group(1) or m_nth.group(2))
                nth_end = qi + 1 + m_nth.end()
        # 第一项定位用于倍数
        pos = q.find("首项")
        if pos < 0:
            pos = q.find("a1")
        pre = _r7_series_pre(q, pos) if pos >= 0 else ""
        if nth is not None:
            if nth < 1:
                return None
            atom = Fraction(a) * (r ** (nth - 1))
            suf = _r7_suffix_math(q[nth_end:])
            out = _r7_outer(atom, pre, suf)
            return None if out is None else {"value": _r7_out(out)}
        mn = (re.search(r"前\s*(?:\d+|[一二三四五六七八九十]+)\s*项", q)
              or re.search(r"S\s*_?\s*\{?\s*(\d+)\s*\}?", q))
        n = None
        if mn:
            g = mn.group(1) if mn.groups() else re.search(r"前\s*(\d+|[一二三四五六七八九十]+)", mn.group(0)).group(1)
            n = cn_num(g) if not str(g).isdigit() else int(g)
        if n is not None:
            after = q[mn.end():]
            if "和" in after:
                sum_end = mn.end() + after.find("和") + 1
            elif mn.group(0).strip().startswith("S"):
                sum_end = mn.end()
            else:
                return None
            suffix = q[sum_end:]
            # “前5项和S5”里的 S5 是和的记号，不是外层运算后缀。
            suffix = re.sub(r"^\s*(?:S|s)\s*_?\s*\{?\s*\d+\s*\}?", "", suffix)
        else:
            if not ("无穷" in q or "各项和" in q or "其和" in q or "级数" in q):
                return None
            suffix = q[q.rfind("和") + 1:] if "和" in q else ""
        if n is not None:
            if r == 1:
                atom = Fraction(a) * n
            else:
                atom = Fraction(a) * (r ** n - 1) / (r - 1)
        else:
            if abs(r) >= 1:
                return None
            atom = Fraction(a) / (1 - r)
        suf = _r7_suffix_math(suffix)
        out = _r7_outer(atom, pre, suf)
        return None if out is None else {"value": _r7_out(out)}
    # 等差
    if "等差" in q or "公差" in q or "a1" in q or "a_1" in q:
        a = d = n = None
        m = re.search(r"首项\s*(?:为|是|=)?\s*([+-]?[\d./]+)", q)
        if m:
            a = _r7_frac(m.group(1))
        m = re.search(r"公差\s*(?:d\s*)?(?:为|是|=)?\s*([+-]?[\d./]+)", q)
        if m:
            d = _r7_frac(m.group(1))
        m = re.search(r"\ba\s*_?1\s*=\s*([+-]?[\d./]+)", q)
        if m and a is None:
            a = _r7_frac(m.group(1))
        m = re.search(r"\bd\s*=\s*([+-]?[\d./]+)", q)
        if m and d is None:
            d = _r7_frac(m.group(1))
        m = (re.search(r"前\s*(\d+|[一二三四五六七八九十]+)\s*项", q)
             or re.search(r"S\s*_?\s*\{?\s*(\d+)\s*\}?", q))
        if m:
            n = cn_num(m.group(1)) if not str(m.group(1)).isdigit() else int(m.group(1))
        if a is None or d is None:
            return None
        qi = q.rfind("求")
        nth = None
        nth_end = None
        if qi >= 0:
            m_nth = re.search(r"(?:a\s*_?\s*\{?\s*(\d+)\s*\}?|第\s*(\d+)\s*项)", q[qi + 1:])
            if m_nth:
                nth = int(m_nth.group(1) or m_nth.group(2))
                nth_end = qi + 1 + m_nth.end()
        pos = q.find("首项")
        if pos < 0:
            pos = q.find("a1")
        pre = _r7_series_pre(q, pos) if pos >= 0 else ""
        if nth is not None:
            if nth < 1:
                return None
            atom = Fraction(a) + Fraction(nth - 1) * Fraction(d)
            suf = _r7_suffix_math(q[nth_end:])
            out = _r7_outer(atom, pre, suf)
            return None if out is None else {"value": _r7_out(out)}
        if n is None:
            return None
        mafter = q[m.end():]
        if "和" in mafter:
            sum_end = m.end() + mafter.find("和") + 1
        elif m.group(0).strip().startswith("S"):
            sum_end = m.end()
        else:
            return None
        suffix = q[sum_end:]
        suffix = re.sub(r"^\s*(?:S|s)\s*_?\s*\{?\s*\d+\s*\}?", "", suffix)
        atom = Fraction(n) * a + d * n * (n - 1) / 2
        suf = _r7_suffix_math(suffix)
        out = _r7_outer(atom, pre, suf)
        return None if out is None else {"value": _r7_out(out)}
    return None


def _r7_linear(q):
    """二元/三元线性方程组的单目标、多目标与变量列表。"""
    if "微分方程" in q or "y'" in q or "dy/dx" in q or "d^2" in q:
        return None
    if "方程组" not in q and q.count("=") < 2:
        return None
    qi = q.rfind("求")
    eqpart = q[:qi] if qi >= 0 else q
    target = q[qi + 1:] if qi >= 0 else ""
    # 求x=__,y=__ 这类并列填空题：两个变量都要求解，不能只留等号左边的 x。
    want_vars = bool(target and re.search(
        r"[xyzXYZ]\s*=\s*[^,;，；]+(?:[,，;；、]|和|与|及)\s*[xyzXYZ]\s*=", target))
    if target and not want_vars:
        target = target.split("=")[0].strip()
    elif want_vars:
        target = ""
    eqpart = eqpart.replace("且", ",").replace("，", ",").replace("；", ";")
    eqs = []
    for seg in re.split(r"[,;，；\n]", eqpart):
        if "=" not in seg:
            continue
        m = re.search(r"[0-9xyzXYZ+\-\s.]+=[0-9xyzXYZ+\-\s.]+", seg)
        if m:
            eq = m.group(0).strip()
            if re.search(r"[xyzXYZ]", eq):
                eqs.append(eq)
    if len(eqs) < 2:
        return None
    names = ["x", "y", "z"] if any("z" in e.lower() for e in eqs) else ["x", "y"]
    eqs = eqs[:len(names)]
    sol = solve_linear_system(eqs, names)
    if not sol or any(v is None for v in sol.values()):
        return None
    # 变量列表：x和y / x、y / x,y
    if target and re.search(r"[xyzXYZ]\s*(?:和|与|及|、|,)\s*[xyzXYZ]", target):
        return {"value": ",".join("%s=%s" % (v, _frac_text(sol[v])) for v in names)}
    if not target:
        return {"value": ",".join("%s=%s" % (v, _frac_text(sol[v])) for v in names)}
    # 单变量或表达式目标
    try:
        sp = _r7_sp()
        x, y = sp.Symbol("x"), sp.Symbol("y")
        expr = _r7_parse(target, {"x": x, "y": y})
        subs = {sp.Symbol("x"): sp.Rational(sol["x"].numerator, sol["x"].denominator),
                sp.Symbol("y"): sp.Rational(sol["y"].numerator, sol["y"].denominator)}
        if "z" in names:
            subs[sp.Symbol("z")] = sp.Rational(sol["z"].numerator, sol["z"].denominator)
        val = sp.simplify(expr.subs(subs))
    except Exception:
        return None
    out = _r7_out(val)
    return None if out is None else {"value": out}


def _r7_func_expr(q):
    m = re.search(r"f\s*\(\s*x\s*\)\s*=\s*(.+?)(?=\s*(?:求|在|当|则|且|，|,|。|；|;|$))", q)
    if m:
        return m.group(1).strip(), m.end()
    m = re.search(r"(?<!['′])y\s*=\s*(.+?)(?=\s*(?:求|在|当|则|且|，|,|。|；|;|$))", q)
    if m:
        return m.group(1).strip(), m.end()
    return None


def _r7_point_from(q):
    for pat in (
        r"在点\s*\(\s*([^,()]+)\s*,\s*([^()]+)\s*\)",
        r"\|?\s*_\s*\{\s*x\s*=\s*([^{}]+)\s*\}",
        r"在\s*x\s*=\s*([^处时，,。；;\s]+)\s*(?:处|时)?",
        r"当\s*x\s*=\s*([^处时，,。；;\s]+)\s*(?:处|时)?",
        r"x\s*=\s*([^处时，,。；;\s]+)",
    ):
        m = re.search(pat, q)
        if m:
            return _r7_point(m.group(1))
    m = re.search(r"f\s*['′]\s*\(\s*([^()]+)\s*\)", q)
    if m and m.group(1).strip().lower() != "x":
        return _r7_point(m.group(1))
    return None


def _r7_fsym(v):
    sp = _r7_sp()
    v = sp.simplify(v)
    if getattr(v, "is_Rational", False):
        return _frac_text(Fraction(int(v.p), int(v.q)))
    return _r7_out(v)


def _r7_partial(q):
    if "∂" not in q:
        return None
    m = re.search(r"f\s*\(\s*x\s*,\s*y\s*\)\s*=\s*(.+?)(?=\s*(?:求|在|当|则|且|，|,|。|；|;|$))", q)
    if not m:
        return None
    targets = list(re.finditer(r"∂\s*f\s*/\s*∂\s*([xy])", q))
    if not targets:
        return None
    sp = _r7_sp()
    x, y = sp.Symbol("x"), sp.Symbol("y")
    try:
        expr = _r7_parse(m.group(1))
    except Exception:
        return None
    vals = []
    for t in targets:
        vals.append(sp.simplify(sp.diff(expr, x if t.group(1) == "x" else y)))
    if len(vals) == 1:
        pre = _r7_coeff_text(q[m.end():targets[0].start()])
        suf = _r7_suffix_math(q[targets[0].end():])
        out = _r7_outer(vals[0], pre, suf)
        return None if out is None else {"value": _r7_out(out)}
    return {"value": "#".join(_r7_out(v) for v in vals)}


def _r7_implicit(q):
    if "dy/dx" not in q:
        return None
    m = re.search(r"([A-Za-z0-9\s\^\+\-\*/\(\)\.]+=[A-Za-z0-9\s\^\+\-\*/\(\)\.]+?)(?=\s*(?:确定|求|在|当|，|,|。|；|;|$))", q)
    if not m:
        return None
    pos = find_pos(q)
    if pos is None:
        return None
    left, right = m.group(1).split("=", 1)
    sp = _r7_sp()
    x, y = sp.Symbol("x"), sp.Symbol("y")
    try:
        F = _r7_parse(left) - _r7_parse(right)
        Fy = sp.diff(F, y)
        if Fy == 0:
            return None
        val = sp.simplify((-sp.diff(F, x) / Fy).subs({x: pos[0], y: pos[1]}))
    except Exception:
        return None
    t = re.search(r"dy\s*/\s*dx", q)
    if not t:
        return None
    pre = _r7_coeff_text(q[:t.start()])
    suf = q[t.end():]
    suf = re.sub(r"^\s*在点\s*\([^)]*\)\s*处", "", suf)
    suf = re.sub(r"^\s*在\s*x\s*=\s*[^，,。；;\s]+\s*处", "", suf)
    suf = _r7_suffix_math(suf)
    out = _r7_outer(val, pre, suf)
    return None if out is None else {"value": _r7_out(out)}


def _r7_ode(q):
    if "微分方程" not in q:
        return None
    m = re.search(r"y\s*['′]\s*=\s*(.+?)(?=\s*(?:[,，;；。]|求|且|则|$))", q)
    if not m:
        return None
    init = re.search(r"y\s*\(\s*([^)]+)\s*\)\s*=\s*([^,，\s;；。]+)", q)
    pts = list(re.finditer(r"y\s*\(\s*([^)]+)\s*\)", q))
    if not init or len(pts) < 2:
        return None
    sp = _r7_sp()
    x = sp.Symbol("x")
    C = sp.Symbol("C1")
    x0, y0 = _r7_point(init.group(1)), _r7_point(init.group(2))
    x1 = _r7_point(pts[-1].group(1))
    if x0 is None or y0 is None or x1 is None:
        return None
    try:
        f = _r7_parse(m.group(1))
        if f.has(sp.Symbol("y")):
            return None
        F = sp.integrate(f, x) + C
        sols = sp.solve(sp.Eq(F.subs(x, x0), y0), C)
        if len(sols) != 1:
            return None
        val = sp.simplify(F.subs({C: sols[0], x: x1}))
    except Exception:
        return None
    t = pts[-1]
    pre = _r7_coeff_text(q[:t.start()])
    suf = _r7_suffix_math(q[t.end():])
    out = _r7_outer(val, pre, suf)
    return None if out is None else {"value": _r7_out(out)}


def _r7_vector(q):
    defs = {}
    mpat = r"(?<![A-Za-z\[])([A-Za-z])\s*=\s*(?:\(([^()]+)\)|\[([^\[\]]+)\])"
    for m in re.finditer(mpat, q):
        body = m.group(2) if m.group(2) is not None else m.group(3)
        parts = [p.strip() for p in body.split(",")]
        if len(parts) != 2:
            continue
        try:
            defs[m.group(1)] = [_r7_parse(p) for p in parts]
        except Exception:
            continue
    if not defs:
        return None
    targets = []
    for mt in re.finditer(r"([A-Za-z])\s*[·•]\s*([A-Za-z])", q):
        if mt.group(1) in defs and mt.group(2) in defs:
            a, b = defs[mt.group(1)], defs[mt.group(2)]
            targets.append((mt.start(), mt.end(), a[0] * b[0] + a[1] * b[1]))
    for mt in re.finditer(r"\|\s*([A-Za-z])\s*\|", q):
        if mt.group(1) in defs:
            v = defs[mt.group(1)]
            targets.append((mt.start(), mt.end(), _r7_sp().sqrt(v[0] ** 2 + v[1] ** 2)))
    for mt in re.finditer(r"([A-Za-z])\s*的模", q):
        if mt.group(1) in defs:
            v = defs[mt.group(1)]
            targets.append((mt.start(), mt.end(), _r7_sp().sqrt(v[0] ** 2 + v[1] ** 2)))
    if len(targets) != 1:
        return None
    start, end, val = targets[0]
    pre = _r7_pre_math(q, start)
    suf = _r7_suffix_math(q[end:])
    out = _r7_outer(val, pre, suf)
    return None if out is None else {"value": _r7_out(out)}


def _r7_derivative(q):
    if "拐点" in q:
        return None
    if "ln" in q and re.search(r"\b(?:sin|cos|tan)\b", q) and "e^" not in q:
        return None
    q_work = re.sub(r"\|\s*_\s*\{[^{}]*\}", "", q)
    fe = _r7_func_expr(q_work)
    if fe is not None and re.match(r"[fg]\s*\(", fe[0]):
        return None
    # 多问句：切线斜率 + 法线斜率
    if "切线" in q and "法线" in q and "斜率" in q:
        if fe is None:
            return None
        expr = _r7_parse(fe[0])
        x0 = _r7_point_from(q)
        if x0 is None:
            return None
        d = _r7_sp().diff(expr, _r7_sp().Symbol("x")).subs(_r7_sp().Symbol("x"), x0)
        if d == 0:
            return None
        return {"value": "%s#%s" % (_r7_fsym(d), _r7_fsym(-1 / d))}
    # 多问句：极小值 + 极小值点
    if "极小值点" in q and q.count("极小值") >= 2:
        if fe is None:
            return None
        sp = _r7_sp()
        x = sp.Symbol("x")
        expr = _r7_parse(fe[0])
        d = sp.diff(expr, x)
        roots = sp.solve(d, x)
        if len(roots) != 1:
            return None
        val = sp.simplify(expr.subs(x, roots[0]))
        return {"value": "%s#x=%s" % (_r7_fsym(val), _r7_fsym(roots[0]))}
    if ("极小值" in q or "极大值" in q) and "极小值点" not in q and "极大值点" not in q:
        if fe is None:
            return None
        sp = _r7_sp()
        x = sp.Symbol("x")
        try:
            expr = _r7_parse(fe[0])
            d = sp.diff(expr, x)
            roots = sp.solve(d, x)
        except Exception:
            return None
        if len(roots) != 1:
            return None
        second = sp.diff(d, x).subs(x, roots[0])
        if ("极小值" in q and second <= 0) or ("极大值" in q and second >= 0):
            return None
        val = sp.simplify(expr.subs(x, roots[0]))
        key = "极小值" if "极小值" in q else "极大值"
        pos = q.find(key)
        pre = _r7_coeff_text(q[fe[1]:pos] if pos >= fe[1] else q[:pos])
        suf = _r7_suffix_math(q[pos + len(key):])
        out = _r7_outer(val, pre, suf)
        return None if out is None else {"value": _r7_out(out)}
    m = re.search(r"f\s*['′]\s*\(\s*([^()]+)\s*\)", q_work)
    if m and m.group(1).strip().lower() != "x":
        if fe is None:
            return None
        sp = _r7_sp()
        x = sp.Symbol("x")
        try:
            expr = _r7_parse(fe[0])
        except Exception:
            return None
        pt = _r7_point(m.group(1))
        if pt is None:
            return None
        val = sp.diff(expr, x).subs(x, pt)
        pre = _r7_coeff_text(q_work[fe[1]:m.start()])
        suf = _r7_suffix_math(q_work[m.end():])
        out = _r7_outer(val, pre, suf)
        return None if out is None else {"value": _r7_out(out)}
    if ("切线" in q or "法线" in q or "导数" in q or "极小值" in q
            or re.search(r"f\s*['′]\s*\(\s*x\s*\)", q_work)):
        if fe is None:
            return None
        sp = _r7_sp()
        x = sp.Symbol("x")
        try:
            expr = _r7_parse(fe[0])
        except Exception:
            return None
        x0 = _r7_point_from(q)
        if x0 is None:
            return None
        d = sp.diff(expr, x).subs(x, x0)
        if "法线" in q and "切线" not in q:
            if d == 0:
                return None
            atom = -1 / d
        else:
            atom = d
        pos = q_work.find("极小值") if "极小值" in q_work else (
            q_work.find("切线") if "切线" in q_work else (
                q_work.find("法线") if "法线" in q_work else q_work.find("导数")))
        marker_len = 0
        if pos < 0:
            md = re.search(r"f\s*['′]\s*\(\s*x\s*\)", q_work)
            if md:
                pos = md.start()
                marker_len = md.end() - md.start()
        else:
            if "极小值" in q_work:
                marker_len = len("极小值")
            elif "切线" in q_work:
                marker_len = len("切线")
            elif "法线" in q_work:
                marker_len = len("法线")
            else:
                marker_len = len("导数")
        pre_text = q_work[fe[1]:pos] if pos >= fe[1] else q_work[:pos]
        pre = _r7_coeff_text(pre_text)
        tail = q_work[pos + marker_len:] if pos >= 0 else ""
        tail = re.sub(r"^\s*(?:的)?斜率\s*", "", tail)
        suf = _r7_suffix_math(tail)
        out = _r7_outer(atom, pre, suf)
        return None if out is None else {"value": _r7_out(out)}
    return None


def _r7_limit(q):
    if "lim" not in q:
        return None
    m = re.search(
        r"lim\s*(?:_\s*\{\s*x\s*(?:→|->|趋于|趋近于)\s*([^{}()]+?)\s*\}\s*"
        r"|_\s*x\s*(?:→|->|趋于|趋近于)\s*([^{}\s()]+)\s*"
        r"|\(\s*x\s*(?:→|->|趋于|趋近于)\s*([^)]+?)\s*\)\s*"
        r"|x\s*(?:→|->|趋于|趋近于)\s*([^\s{}(),]+)\s*)", q)
    if not m:
        return None
    pt_text = next(g for g in m.groups() if g is not None)
    pt = _r7_point(pt_text)
    if pt is None:
        return None
    post = q[m.end():].strip()
    if "|" in post:
        return None
    suf_op = ""
    m2 = re.search(r"的(平方|2倍|3倍)\s*(.*)$", post)
    if m2:
        suf_op = {"平方": "^2", "2倍": "*2", "3倍": "*3"}[m2.group(1)]
        post = post[:m2.start()].strip()
    expr = re.split(r"(?:等于多少|结果是多少|值是多少|的值是多少|的值是|的值|等于"
                    r"|为多少|是多少|呢|=|？|\?|。|，|,|；|;)", post)[0].strip()
    if not expr:
        return None
    try:
        expr_s = _r7_parse(expr)
    except Exception:
        return None
    if expr_s.free_symbols - {_r7_sp().Symbol("x")}:
        return None
    try:
        lim = _r7_sp().limit(expr_s, _r7_sp().Symbol("x"), pt)
    except Exception:
        return None
    if lim is None or lim is _r7_sp().nan or lim.has(_r7_sp().AccumBounds):
        return None
    if lim.has(_r7_sp().sin, _r7_sp().cos, _r7_sp().tan,
               _r7_sp().cot, _r7_sp().sec, _r7_sp().csc):
        return None
    if lim in (_r7_sp().oo, -_r7_sp().oo):
        return None
    pre = _r7_pre_math(q, m.start())
    out = _r7_outer(lim, pre, suf_op)
    return None if out is None else {"value": _r7_out(out)}


def _r7_integral_ok(body, lo, hi):
    sp = _r7_sp()
    x = sp.Symbol("x")
    try:
        expr = _r7_parse(body)
    except Exception:
        return False
    if expr.free_symbols - {x}:
        return False
    try:
        sp.Poly(expr, x)
        return True
    except Exception:
        pass
    candidates = [sp.exp(x), x * sp.exp(x), 1 / (1 + x), sp.sqrt(x)]
    for c in candidates:
        try:
            if sp.simplify(expr - c) == 0:
                return True
        except Exception:
            pass
    if lo[1] != 0 or hi[1] != 0:
        trig = [sp.sin(x), sp.cos(x), sp.sin(x) ** 2, sp.cos(x) ** 2,
                sp.sin(x) * sp.cos(x), 2 * sp.sin(x)]
        for c in trig:
            try:
                if sp.simplify(expr - c) == 0:
                    return True
            except Exception:
                pass
    return False


def _r7_integral(q):
    idx = q.rfind("∫")
    if idx < 0:
        return None
    # 二重积分
    if q.count("∫") >= 2 and "dxdy" in q:
        sp = _r7_sp()
        x, y = sp.Symbol("x"), sp.Symbol("y")
        m = re.search(r"∫∫\s*(?:\(([^()]*)\)|([^\s]+))\s*dx\s*dy", q)
        mb = re.search(r"区域\s*\[\s*([^\]]+)\s*\]\s*[×xX*]\s*\[\s*([^\]]+)\s*\]", q)
        if not m or not mb:
            return None
        body = (m.group(1) or m.group(2) or "").strip()
        try:
            a, b = [sp.sympify(v) for v in mb.group(1).split(",")]
            c, d = [sp.sympify(v) for v in mb.group(2).split(",")]
        except Exception:
            return None
        try:
            expr = _r7_parse(body)
            if expr.free_symbols - {x, y}:
                return None
            atom = sp.integrate(expr, (x, a, b), (y, c, d))
        except Exception:
            return None
        pre = _r7_pre_math(q, q.find("∫∫"))
        suf = _r7_suffix_math(q[mb.end():])
        out = _r7_outer(atom, pre, suf)
        return None if out is None else {"value": _r7_out(out)}
    # 单积分
    sp = _r7_sp()
    x = sp.Symbol("x")
    bounds = _integral_bound_pair(q)
    body = _integrand_body(q)
    if bounds is None or not body:
        return None
    lo, hi = bounds
    if _bound_value_missing(bounds):
        return None
    if not _r7_integral_ok(body, lo, hi):
        return None
    lo_s = sp.Rational(lo[0].numerator, lo[0].denominator) + (lo[1] * sp.pi)
    hi_s = sp.Rational(hi[0].numerator, hi[0].denominator) + (hi[1] * sp.pi)
    try:
        expr = _r7_parse(body)
        res = sp.integrate(expr, (x, lo_s, hi_s))
    except Exception:
        return None
    if res.has(sp.Integral):
        return None
    end = q.find("dx", idx)
    if end < 0:
        end = q.find("d x", idx)
    if end < 0:
        return None
    mdx = re.search(r"d\s*x", q[idx:], re.I)
    if not mdx:
        return None
    suf_start = idx + mdx.end()
    pre_text = q[:idx]
    suf_text = q[suf_start:]
    while pre_text.rstrip().endswith("(") and suf_text.lstrip().startswith(")"):
        pre_text = pre_text.rstrip()[:-1]
        suf_text = suf_text.lstrip()[1:]
    pre = _r7_coeff_text(pre_text)
    suf = _r7_suffix_math(suf_text)
    out = _r7_outer(res, pre, suf)
    return None if out is None else {"value": _r7_out(out)}


def _bound_value_missing(bounds):
    """bound_tuple 已经是 (有理, π系数)，这里仅防御非法值。"""
    try:
        a, b = bounds
        return a is None or b is None or len(a) != 2 or len(b) != 2
    except Exception:
        return True


def _solve_round7(q):
    q = str(q)
    for fn in (_r7_probability, _r7_density, _r7_linear, _r7_partial, _r7_implicit, _r7_ode,
               _r7_vector, _r7_derivative, _r7_limit, _r7_integral, _r7_matrix, _r7_combo,
               _r7_series):
        try:
            r = fn(q)
        except Exception:
            if os.environ.get("OCS_UNI_DEBUG"):
                raise
            r = None
        if r is not None:
            return r
    return None


def _r8_decode(value):
    """把 worker 的分数标记还原为 Fraction，其它 JSON 值原样返回。"""
    if isinstance(value, dict) and "__frac__" in value:
        try:
            p, q = value["__frac__"]
            return Fraction(int(p), int(q))
        except Exception:
            return None
    if isinstance(value, list):
        return [_r8_decode(v) for v in value]
    return value


def _solve_round8(q):
    """第八轮确定性计算层：复用 limit_extra 的常驻 sympy worker。"""
    try:
        from limit_extra import solve_round8
    except Exception:
        return None
    try:
        r = solve_round8(q, timeout=3.0)
    except Exception:
        return None
    if not isinstance(r, dict) or not r.get("ok"):
        return None
    if "judge" in r:
        return {"judge": bool(r.get("judge"))}
    v = _r8_decode(r.get("value"))
    if v is None:
        return None
    return {"value": v}


# ----------------------------------------------------------------------
# 主入口：纯题干 -> {"value":...} 或 {"judge":bool} 或 None
# ----------------------------------------------------------------------
def solve(q, options=None):
    q = _strip_question_label(q)
    if options:
        choice = solve_choice(q, options)
        if choice is not None:
            return choice
    # 只有“只输出 对 或 错”的判断题：先按等式两边是否相等判对错，不能
    # 把 lim(...)=45 直接答成 45。该指令随后会被裁掉，所以必须在裁掉前处理。
    if re.search(r"只输出\s*对\s*或\s*错", q):
        mj = re.search(
            r"^(.*?)=\s*(-?\d+(?:\.\d+)?(?:/\d+)?)\s*[，,。；;]?\s*"
            r"只输出\s*对\s*或\s*错", q)
        if mj and "只输出" not in mj.group(1):
            base = mj.group(1).strip()
            rb = solve(base) if base else None
            if isinstance(rb, dict) and "value" in rb:
                try:
                    v = rb["value"]
                    if not isinstance(v, (int, float)) and not hasattr(v, "numerator"):
                        raise ValueError
                    rhs = mj.group(2)
                    rv = float(Fraction(rhs)) if "/" in rhs else float(rhs)
                    return {"judge": abs(float(v) - rv) < 1e-9}
                except Exception:
                    pass
    # 无选项的判断/填空经 parse_question 后尾部会带"只输出…"指令，先裁掉再解析
    q = re.split(r"只输出|确定就", q)[0].strip()
    q = _r7_input_norm(q)
    qn = _r7_norm(q)
    _r7 = _solve_round7(qn)
    if _r7 is _R7_BLOCK:
        return None
    if _r7 is not None:
        return _r7
    _r8 = _solve_round8(qn)
    if _r8 is not None:
        return _r8
    _inflect_param = _solve_inflection_param(q)
    _trig_ext = _solve_trig_extremum(q)
    has_deriv_word = bool(re.search(r"导|f'|y'|d\s*f?\s*/\s*d\s*x", q))
    if re.search(r"二阶导|二次导|d\s*\^\s*2|d²", q):
        return None      # 高阶导数本题型不处理（"二阶行列式"不是导数，不能用裸"二阶"拦截）
    if (("分别" in q and "概率分别" not in q)
            or re.search(r"各[是为]\s*(多少|几|什么)", q)) \
            and _inflect_param is None and _trig_ext is None:
        return None      # 一题问多个量，只答一个必错；下面有确定解法的多问句除外
    if re.search(r"f'?\s*\([^()]*\)\s*[+\-*/×]", q):
        return None      # 形如 f'(1)+f(2) 的组合式，不能只算一半
    try:
        # 1) 可逆判定（必须排在行列式之前，"行列式是否为零"也属于可逆判断）
        if "可逆" in q or "是否为零" in q:
            mats = find_matrices(q)
            if len(mats) == 1:
                d = determinant(mats[0])
                if d is not None:
                    return {"judge": d != 0}
            return None

        # 2) 对角矩阵 diag(a,a,...) 的逆：对角元取倒数。
        #    只在对角元全相等时出手——不相等时"对角元素"是两个不同数，问法本身有歧义，
        #    不能只报其中一个（这类题交模型/交人工）。
        if "diag" in q and "逆" in q:
            md = re.search(r"diag\s*\(([^)]*)\)", q.replace(" ", ""))
            if md:
                parts = [p for p in re.split(r"[,，]", md.group(1)) if p.strip()]
                try:
                    vals = [float(p) for p in parts]
                except ValueError:
                    return None
                if len(vals) >= 1 and all(abs(v - vals[0]) < 1e-12 for v in vals) and abs(vals[0]) > 1e-12:
                    inv = 1.0 / vals[0]
                    # 整数对角元给分数式（1/12），比 0.08333 更容易和选项精确对上
                    if abs(vals[0] - round(vals[0])) < 1e-12:
                        return {"value": "1/%d" % round(vals[0])}
                    return {"value": inv}
                return None

        # 2.5) 逆矩阵元素（2 阶走通式，3 阶用伴随矩阵，都是分数精确）
        if "逆矩阵" in q or re.search(r"A\s*\^\s*\{?-1\}?|A⁻¹|A-1", q):
            mats = find_matrices(q)
            if len(mats) != 1 or len(mats[0]) != len(mats[0][0]) or len(mats[0]) not in (2, 3):
                return None
            m = mats[0]
            n = len(m)
            pos = find_pos(q)
            if not pos:
                inv = matrix_inverse(m)
                return None if inv is None else {"value": matrix_text(inv)}
            i, j = pos[0] - 1, pos[1] - 1
            if not (0 <= i < n and 0 <= j < n):
                return None
            v = adjugate_element(m, i, j)
            if v is None:
                return None
            out = _safe_out(v)
            return None if out is None else {"value": out}

        # 3) 行列式（"秩"/"特征值"类题不在此处理）
        if ("行列式" in q or re.search(r"det\s*\(", q) or re.search(r"\|\s*[A-Z]\s*\|", q)) \
                and "秩" not in q and "特征值" not in q and "特征根" not in q:
            mats = find_matrices(q)
            if len(mats) != 1:
                _vm = find_vertical_matrices(q)
                if len(_vm) == 1:
                    mats = _vm
            if len(mats) == 1:
                d = determinant(mats[0])
                if d is not None:
                    return {"value": d}
            return None

        # 3.5) 矩阵的迹
        if ("矩阵" in q and ("迹" in q or "trace" in q.lower())) and find_matrices(q):
            mats = find_matrices(q)
            if len(mats) == 1 and mats[0] and len(mats[0]) == len(mats[0][0]):
                tr = sum(Fraction(mats[0][i][i]) for i in range(len(mats[0])))
                out = _safe_out(tr)
                return None if out is None else {"value": out}
            return None

        # 3.6) 矩阵转置 / 正整数次幂：只接独立、无歧义的整题问法。
        #      复合运算（A^2 的转置、2A^2、A^2+A 等）一律不抢答。
        if ("转置" in q or re.search(r"A\s*\^\s*\{?\s*\+?\d+\s*\}?", q)) and find_matrices(q):
            mats = find_matrices(q)
            if len(mats) != 1 or not mats[0] or mats[0][0] is None:
                return None
            qm = re.search(
                r"(?:求|计算)\s*([^，,。；;.！!?？]+?)\s*[。.!！?？]*\s*$", q
            )
            if not qm or re.search(r"(?:求|计算)", q[:qm.start()]):
                return None
            tail = qm.group(1).strip()
            if "转置" in q:
                if not re.fullmatch(r"A\s*的\s*转置(?:\s*的值)?", tail):
                    return None
                return {"value": matrix_text(matrix_transpose(mats[0]))}
            mpow = re.fullmatch(
                r"A\s*\^\s*\{?\s*\+?(\d+)\s*\}?(?:\s*的值)?", tail
            )
            if not mpow:
                return None
            out = matrix_power(mats[0], int(mpow.group(1)))
            return None if out is None else {"value": matrix_text(out)}

        # 4) 矩阵乘法
        if len(find_matrices(q)) == 2 and (
                "AB" in q or "乘积" in q or "相乘" in q or "乘" in q):
            mats = find_matrices(q)
            C = matmul(mats[0], mats[1])
            if C is None:
                return None
            pos = find_pos(q)
            if not pos:
                return {"value": matrix_text(C)}
            i, j = pos[0] - 1, pos[1] - 1
            if not (0 <= i < len(C) and 0 <= j < len(C[0])):
                return None
            return {"value": C[i][j]}

        # 2.5) 矩阵的秩
        if "秩" in q:
            mats = find_matrices(q)
            if len(mats) == 1:
                return {"value": mat_rank(mats[0])}
            return None

        # 2.55) 矩阵加法：A+B 的第 i 行第 j 列元素（同型矩阵逐元素相加，确定性）
        if len(find_matrices(q)) == 2 and re.search(r"A\s*\+\s*B|B\s*\+\s*A|两矩阵之和|矩阵之和", q):
            mats = find_matrices(q)
            m1, m2 = mats[0], mats[1]
            if len(m1) != len(m2) or any(len(a) != len(b) for a, b in zip(m1, m2)):
                return None
            pos = find_pos(q)
            if not pos:
                return None
            i, j = pos[0] - 1, pos[1] - 1
            if not (0 <= i < len(m1) and 0 <= j < len(m1[0])):
                return None
            return {"value": m1[i][j] + m2[i][j]}

        # 2.6) 特征值（只做 2/3 阶可整数求出的情形；两个不同特征值必须指定"较大/较小/之和/之积"）
        if "特征值" in q or "特征根" in q:
            mats = find_matrices(q)
            if len(mats) != 1 or len(mats[0]) != len(mats[0][0]):
                return None
            m = mats[0]
            if len(m) in (2, 3):
                tr = sum(m[i][i] for i in range(len(m)))
                if "之和" in q or "的和" in q or "迹" in q:
                    return {"value": tr}
                dt = determinant(m)
                if dt is None:
                    return None
                if "之积" in q or "乘积" in q:
                    return {"value": dt}
                if len(m) == 2:
                    roots = solve_quadratic_int(1, -tr, dt)
                    if not roots:
                        return None
                    if "较大" in q or "最大" in q:
                        return {"value": max(roots)}
                    if "较小" in q or "最小" in q:
                        return {"value": min(roots)}
                    if roots[0] == roots[1]:
                        return {"value": roots[0]}
                    # 直接问两个特征值（无较大/较小/和/积限定）：返回两个值，由选项按“X 和 Y”匹配
                    return {"eigenvalues": sorted(roots)}
                if len(m) == 3:
                    if "较大" in q or "最大" in q or "较小" in q or "最小" in q:
                        return None
                    roots = _eigenvalues_3(m)
                    if roots is None:
                        return None
                    if roots[0] == roots[1] == roots[2]:
                        return {"value": roots[0]}
                    return {"eigenvalues": roots}
            return None

        # 2.7) 向量：点积 / 叉积分量 / 模长
        if any(w in q for w in ("点积", "内积", "数量积", "叉积", "外积",
                                "模长", "向量长度", "范数")):
            vecs = [m[0] for m in find_matrices(q) if len(m) == 1]
            if "点积" in q or "内积" in q or "数量积" in q:
                if len(vecs) == 2 and len(vecs[0]) == len(vecs[1]):
                    return {"value": sum(a * b for a, b in zip(vecs[0], vecs[1]))}
                return None
            if "叉积" in q or "外积" in q:
                if len(vecs) != 2 or len(vecs[0]) != 3 or len(vecs[1]) != 3:
                    return None
                a, b = vecs[0], vecs[1]
                v = [a[1] * b[2] - a[2] * b[1],
                     a[2] * b[0] - a[0] * b[2],
                     a[0] * b[1] - a[1] * b[0]]
                pos = re.search(r"第\s*(\d+)\s*个分量", q)
                if pos:
                    idx = int(pos.group(1))
                    if 1 <= idx <= 3:
                        return {"value": v[idx - 1]}
                    return None
                pos = find_pos(q)
                if not pos or not (1 <= pos[0] <= 3):
                    return None
                return {"value": v[pos[0] - 1]}
            if len(vecs) == 1:
                sq = sum(x * x for x in vecs[0])
                s = int(sq ** 0.5)
                if s * s == sq:
                    return {"value": s}
            return None

        # 2.8) 二重积分（矩形区域，分数精确）
        if "∫∫" in q or "二重积分" in q or (
                q.count("∫") >= 2 and "dxdy" in q.replace(" ", "").lower()):
            _di = q.find("∫∫")
            if _di < 0:
                _di = q.find("二重积分")
            if _di >= 0 and (re.search(r"\d", q[:_di])
                             or re.search(r"的\s*\d+\s*倍|平方|立方", q)):
                return None      # 外层系数/后缀交给 R8 精确处理
            raws = []
            for pat in (r"∫∫\s*\(([^()]+)\)\s*d", r"∫∫\s*([^()\s]+)\s*d\s*x",
                        r"二重积分.*?被积函数\s*(?:为)?\s*([^，,。；;]+)",
                        r"函数\s*(.+?)\s*在.*?区域"):
                m = re.search(pat, q)
                if m:
                    raws.append(m.group(1))
            # "∫(0→7)∫(0→7) xy dxdy" 这种写法：区间写在 ∫(...) 里，被积函数在 dxdy 前
            _iv = re.findall(r"∫\s*\(\s*(-?\d+)\s*(?:→|->|,|至)\s*(-?\d+)\s*\)", q)
            if not raws and len(_iv) == 2:
                mf = re.search(r"\)\s*([a-zA-Z0-9][a-zA-Z0-9\s+\-*/^.]*?)\s*d\s*x\s*d\s*y", q)
                if mf:
                    raws.append(mf.group(1))
                else:
                    return None
            terms_set = set()
            for r0 in raws:
                t = parse_poly2(r0)
                if t:
                    terms_set.add(tuple(sorted(t.items())))
            if len(terms_set) != 1:
                return None
            terms = dict(list(terms_set)[0])
            m = re.search(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]\s*[×xX*]\s*"
                          r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", q)
            if m:
                x0, x1, y0, y1 = (int(m.group(1)), int(m.group(2)),
                                  int(m.group(3)), int(m.group(4)))
            elif len(_iv) == 2:
                x0, x1 = int(_iv[0][0]), int(_iv[0][1])
                y0, y1 = int(_iv[1][0]), int(_iv[1][1])
            else:
                mx = re.search(r"(-?\d+)\s*≤\s*x\s*≤\s*(-?\d+)", q)
                my = re.search(r"(-?\d+)\s*≤\s*y\s*≤\s*(-?\d+)", q)
                if not (mx and my):
                    return None
                x0, x1 = int(mx.group(1)), int(mx.group(2))
                y0, y1 = int(my.group(1)), int(my.group(2))
            if x0 >= x1 or y0 >= y1:
                return None
            v = double_integral(terms, x0, x1, y0, y1)
            return None if v is None else {"value": v}

        # 4.5) 线性方程组（2 元 / 3 元，分数精确；"微分方程"不在此处理）
        _is_linear_sys = "方程组" in q or ("方程" in q and q.count("=") >= 2)
        if not _is_linear_sys and q.count("=") >= 2:
            _lin_segs = [s for s in re.split(r"[，,；;\n]", q)
                         if re.search(r"[0-9xyzXYZ+\-\s]*[xyzXYZ][0-9xyzXYZ+\-\s]*=[0-9xyzXYZ+\-\s]+", s)]
            _is_linear_sys = len(_lin_segs) >= 2
        if _is_linear_sys and "微分方程" not in q:
            segs = re.split(r"[，,；;\n]", q)
            eqs = []
            for s in segs:
                if "=" not in s:
                    continue
                cand = re.findall(r"[\dxyzXYZ+\-\s=.]+", s)
                cand = [c for c in cand if "=" in c and re.search(r"[xyzXYZ]", c)]
                if cand:
                    eqs.append(max(cand, key=len).strip())
            names = ["x", "y", "z"] if any("z" in e for e in eqs) else ["x", "y"]
            sol = solve_linear_system(eqs, names) if len(eqs) == len(names) else None
            if not sol:
                return None
            want = re.search(r"(?:求|则|其中)\s*([0-9xyzXYZ+\-\s,，、]+)", q)
            if want:
                target = want.group(1).strip().strip("，,、 ")
            else:
                target = ""
            if target:
                if re.search(r"[,，、]|和|及", target):
                    # 变量列表（如 求x、y）不能只给其中一个分量
                    return {"value": ",".join("%s=%s" % (v, _frac_text(sol[v])) for v in names)}
                if re.fullmatch(r"[xyzXYZ]{2,}", target):
                    return {"value": ",".join("%s=%s" % (v, _frac_text(sol[v])) for v in names)}
                side = parse_linear_side(target, names)
                if side is not None:
                    coef, const = side
                    val = Fraction(const) + sum(Fraction(coef[v]) * sol[v] for v in names)
                    out = _safe_out(val)
                    return None if out is None else {"value": out}
                return None
            # 没有显式目标（如“求线性方程组的解”）时必须给完整解，不能默认返回 x。
            return {"value": ",".join("%s=%s" % (v, _frac_text(sol[v])) for v in names)}

        # 4.6) 概率密度：k 归一化 / 区间概率 / E(X) / D(X)
        _density_ctx = ("概率密度" in q or "密度函数" in q or (
            re.search(r"f\s*\(\s*x\s*\)\s*=", q)
            and re.search(r"(?:≤|<=|<)\s*x\s*(?:≤|<=|<)", q)
            and re.search(r"(?:求|问|则)?\s*(?:k|K|常数|P\s*\(|E\s*\(|D\s*\(|期望|方差)", q)
        ))
        if _density_ctx:
            qn = q.replace("−", "-").replace("（", "(").replace("）", ")")
            # 全角/半角括号也要截断，否则 f(x)=k（0≤x≤4）会把括号吃进 body 导致解析失败
            m = re.search(r"f\s*\(\s*x\s*\)\s*=\s*([^，,。；;在（(]+)", qn)
            if not m:
                return None
            body = m.group(1).replace(" ", "").replace("K", "k")
            # 只接受 k 倍常数/ x 或纯常数密度多项式；kx+1 等含 k 的非常数式仍拒绝
            if body == "k":
                coeff = [Fraction(1)]
            elif re.fullmatch(r"k\*?x", body):
                coeff = [Fraction(0), Fraction(1)]
            elif "k" not in body:
                coeff = parse_poly_expr(body)
                if coeff is None:
                    return None
            else:
                return None
            bounds = find_int_bounds(qn)
            if bounds is None:
                mb = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:≤|<=|<)\s*x\s*(?:≤|<=|<)\s*(-?\d+(?:\.\d+)?)", qn)
                if mb:
                    bounds = (mb.group(1), mb.group(2))
            if bounds is None:
                return None
            a0, a1 = Fraction(bounds[0]), Fraction(bounds[1])
            if a1 <= a0:
                return None
            def F(x):
                return sum(Fraction(c, i + 1) * x ** (i + 1)
                           for i, c in enumerate(coeff))
            tot = F(a1) - F(a0)     # ∫ h dx
            if tot == 0:
                return None
            k = Fraction(1) / tot
            # 区间概率 P(a<X<b)
            mv = re.search(r"P\s*\(\s*(-?\d+(?:\.\d+)?)\s*(?:<|≤|<=)\s*X\s*(?:<|≤|<=)\s*(-?\d+(?:\.\d+)?)\s*\)", qn)
            if mv:
                lo, hi = Fraction(mv.group(1)), Fraction(mv.group(2))
                if not (a0 <= lo < hi <= a1):
                    return None
                out = _safe_out(k * (F(hi) - F(lo)))
                return None if out is None else {"value": out}
            # 单侧概率 P(X>a) / P(X≥a)
            mv = re.search(r"P\s*\(\s*X\s*(?:>|≥|>=)\s*(-?\d+(?:\.\d+)?)\s*\)", qn)
            if mv:
                lo = Fraction(mv.group(1))
                if not (a0 <= lo < a1):
                    return None
                out = _safe_out(k * (F(a1) - F(lo)))
                return None if out is None else {"value": out}
            # 单侧概率 P(X<a) / P(X≤a)
            mv = re.search(r"P\s*\(\s*X\s*(?:<|≤|<=)\s*(-?\d+(?:\.\d+)?)\s*\)", qn)
            if mv:
                hi = Fraction(mv.group(1))
                if not (a0 < hi <= a1):
                    return None
                out = _safe_out(k * (F(hi) - F(a0)))
                return None if out is None else {"value": out}
            want_e = "期望" in qn or "E(X)" in qn or "E（X）" in qn
            want_d = "方差" in qn or "D(X)" in qn or "D（X）" in qn
            if want_e or want_d:
                # E(X)=∫ x f(x) dx，D(X)=E(X²)-E(X)²
                G = lambda x: sum(Fraction(c, i + 2) * x ** (i + 2)
                                  for i, c in enumerate(coeff))
                H = lambda x: sum(Fraction(c, i + 3) * x ** (i + 3)
                                  for i, c in enumerate(coeff))
                ex = k * (G(a1) - G(a0))
                ex2 = k * (H(a1) - H(a0))
                if want_e and want_d:
                    return None
                val = ex if want_e else ex2 - ex * ex
                out = _safe_out(val)
                return None if out is None else {"value": out}
            # 求归一化常数 k（仅显式问 k/常数时才答，避免把密度式里的 k 当答案）
            if re.search(r"求\s*[kK]|常数\s*[kK]|[kK]\s*的\s*值", qn):
                out = _safe_out(k)
                return None if out is None else {"value": out}
            return None

        # 4.7) 隐函数求导 dy/dx = -F_x / F_y
        if "隐函数" in q or re.search(r"dy\s*/\s*dx", q):
            terms = None
            fx = re.search(r"[Ff]\s*\(\s*x\s*[,，]\s*y\s*\)\s*=\s*(.+?)" + EXPR_TAIL, q)
            if fx:
                terms = parse_poly2(fx.group(1))
            if terms is None:
                # 方程可能把常数写在右端：x^2+y^2=25；必须移项成 F=x^2+y^2-25
                meq = re.search(
                    r"方程\s*([^=，,。；;]+?)\s*=\s*([^，,。；;]+?)(?=\s*(?:确定|所|求|[，,。；;]|$))",
                    q,
                )
                if meq:
                    left = parse_poly2(meq.group(1))
                    right = parse_poly2(meq.group(2))
                    if left is not None and right is not None:
                        terms = dict(left)
                        for key, c in right.items():
                            terms[key] = terms.get(key, 0) - c
                        terms = {k: v for k, v in terms.items() if v}
            pos = find_pos(q)
            if not terms or not pos:
                return None
            a, b = pos[0], pos[1]
            dxv = eval_poly2(deriv_poly2(terms, "x"), a, b)
            dyv = eval_poly2(deriv_poly2(terms, "y"), a, b)
            if dyv == 0:
                return None
            out = _safe_out(Fraction(-dxv, dyv))
            return None if out is None else {"value": out}

        # 4.8) 一阶微分方程 y'=P(x)，给初值求 y(t)
        if "微分方程" in q:
            m = re.search(r"y\s*'\s*=\s*([^，,。；;]+)", q)
            if not m:
                return None
            coeff = parse_poly(m.group(1))
            if coeff is None:
                return None
            mi = re.search(r"y\s*\(\s*(-?\d+)\s*\)\s*=\s*(-?\d+)", q)
            if not mi:
                return None
            x0, y0 = int(mi.group(1)), int(mi.group(2))
            mt = re.search(r"y\s*\(\s*(-?\d+)\s*\)", q.replace(mi.group(0), ""))
            if not mt:
                mt = re.search(r"y\s*在\s*x\s*=\s*(-?\d+)", q)
                if not mt:
                    return None
            xt = int(mt.group(1))
            P = [Fraction(0)] + [Fraction(c, i + 1) for i, c in enumerate(coeff)]
            def Pv(x):
                return sum(c * Fraction(x) ** i for i, c in enumerate(P))
            v = Pv(xt) - Pv(x0) + y0
            out = _safe_out(v)
            return None if out is None else {"value": out}

        # 5) 定积分
        if "∫" in q or "定积分" in q:
            if "∫∫" in q or "二重积分" in q:
                return None      # 二重积分拥有独立分支，这里不接
            if q.count("∫") > 1 or q.count("定积分") > 1:
                return None      # 多个积分不能只算一个
            sp = _special_integral_value(q)
            if sp is not None:
                return {"value": sp}
            bp = _integral_bound_pair(q)
            body = _integrand_body(q)
            if bp is None or body is None:
                return None
            lo, hi = bp
            handled, tv = _solve_trig_integral(body, lo, hi)
            if handled:
                return None if tv is None else {"value": tv}
            body2 = _strip_outer_parens(body)
            coeff = parse_poly(body2) or parse_poly_expr(body2)
            if coeff is None:
                return None
            if lo[1] != 0 or hi[1] != 0:
                return None
            return {"value": integral_value(coeff, lo[0], hi[0])}

        # 5.5) 偏导数（必须排在普通求导之前，"偏导"里也含"导"字）
        if "偏导" in q or "∂" in q:
            mv = (re.search(r"∂\s*[fz]\s*/\s*∂\s*([xy])", q)
                  or re.search(r"对\s*([xy])\s*的偏导", q)
                  or re.search(r"关于\s*([xy])\s*的偏导", q))
            if not mv:
                return None
            # 偏导后面的外层运算/多目标留给第八轮或模型，不能只答第一项
            if re.search(r"[+\-*/^]|的\s*\d+\s*倍|平方|和|与|及|、", q[mv.end():]):
                return None
            var = mv.group(1)
            fx = re.search(r"[fF]\s*\(\s*x\s*[,，]\s*y\s*\)\s*=\s*(.+?)" + EXPR_TAIL, q)
            if not fx:
                fx = re.search(r"(?:设\s*)?z\s*=\s*(.+?)" + EXPR_TAIL, q)
            if not fx:
                return None
            terms = parse_poly2(fx.group(1))
            if not terms:
                return None
            dterms = deriv_poly2(terms, var)
            pos = find_pos(q)
            if not pos:
                return {"value": poly2_text(dterms)}
            return {"value": eval_poly2(dterms, pos[0], pos[1])}

        # 5.6) 切线斜率 / 法线斜率
        if "切线" in q or "法线" in q:
            if "切线方程" in q or "法线方程" in q:
                return None      # 要的是方程不是斜率
            coeff = find_func_poly(q)
            a = find_point(q)
            if a is None:
                mp = (re.search(r"(?:在点|点|过点)\s*\(\s*(-?\d+)\s*,", q)
                      or re.search(r"\(\s*(-?\d+)\s*,\s*-?\d+\s*\)\s*处的切线", q))
                if mp:
                    a = int(mp.group(1))
            if coeff is None or a is None:
                return None
            k = eval_poly(deriv_coeff(coeff), a)
            if "法线" in q:
                if k == 0:
                    return None
                return {"value": _num_out(Fraction(-1, k))}
            return {"value": k}

        # 5.645) 绝对值函数的极小值点：f(x)=|x-a|+b 在 x=a 处取极小。
        if "极小值点" in q:
            ma = re.search(
                r"f\s*\(\s*x\s*\)\s*=\s*\|\s*x\s*([+-])\s*(\d+(?:\.\d+)?(?:/\d+)?)\s*\|",
                q,
            )
            if ma:
                a = _parse_frac(ma.group(2))
                # |x - a| 的极小点在 x=a；|x + a| 的极小点在 x=-a
                if a is not None:
                    x0 = a if ma.group(1) == "-" else -a
                    return {"value": _num_out(x0)}

        # 5.65) 多项式拐点：二阶导为一次式时，f''(x)=0 的唯一实根即拐点横坐标。
        #       常见题："f(x)=x^3-3x+5 的拐点是___（坐标表示）"。
        if "拐点" in q:
            if _inflect_param is not None:
                return _inflect_param
            coeff = find_func_poly(q)
            if coeff is None or len(coeff) < 3:
                return None
            d2 = [coeff[i] * i * (i - 1) for i in range(2, len(coeff))]
            if len(d2) != 2 or d2[1] == 0:
                return None          # 只有二阶导为一次式才有唯一拐点
            x0 = Fraction(-d2[0], d2[1])
            y0 = sum(Fraction(c) * x0 ** i for i, c in enumerate(coeff))
            wants_x = "横坐标" in q
            wants_y = "纵坐标" in q
            if wants_x and wants_y:
                return None
            if wants_x:
                return {"value": _num_out(x0)}
            if wants_y:
                return {"value": _num_out(y0)}
            return {"value": "(%s,%s)" % (_frac_text(x0), _frac_text(y0))}

        # 5.66) 三角极值：a cos/sin x + c cos/sin 3x 在 x=kπ/n 处取得极值。
        if _trig_ext is not None:
            return _trig_ext

        # 5.67) 双曲余弦型极小值点：f(x)=1/2(e^x+e^-x)，对称轴 x=0 处取极小，答案 0。
        if re.search(r"极小值点|最小值点|极小点", q):
            qn = re.sub(r"[\s{}]", "", q)
            if re.search(r"e\^x\+e\^(?:\(-x\)|-x)", qn):
                return {"value": 0}

        # 5.68) 简单分式函数单调性：f(x)=x±k/x，导数 1∓k/x²。
        #       区间端点支持整数、分数、小数与 √n；先排除区间内导数为 0 的点，再判符号。
        if "单调" in q and ("减少" in q or "增加" in q or "递减" in q or "递增" in q):
            qn = re.sub(r"\s+", "", q).replace("−", "-")
            mm = re.search(r"f\(x\)=x([+-])(?:\(?(\d+(?:\.\d+)?(?:/\d+)?)\)?)/(?:x)", qn)
            if mm:
                k = _parse_frac(mm.group(2))
                if k is not None:
                    if mm.group(1) == "-":
                        k = -k
                    ivs = re.findall(r"([\(\[])([^,，()\[\]∪]+),([^,，()\[\]∪]+)([\)\]])", qn)
                    ends = []
                    for _ba, a_s, b_s, _bb in ivs:
                        a0 = _interval_endpoint_value(a_s)
                        b0 = _interval_endpoint_value(b_s)
                        if a0 is None or b0 is None or a0 >= b0:
                            ends = []
                            break
                        ends.append((a0, b0))
                    if ends:
                        crit = (-math.sqrt(float(k)), math.sqrt(float(k))) if k > 0 else ()
                        signs = set()
                        for a0, b0 in ends:
                            if a0 < 0 < b0:
                                ends = []
                                break
                            if any(a0 < r < b0 for r in crit):
                                ends = []
                                break
                            if a0 == -math.inf and b0 == math.inf:
                                x = 1.0
                            elif a0 == -math.inf:
                                x = b0 - 1.0
                                if x == 0:
                                    x = b0 - 2.0
                            elif b0 == math.inf:
                                x = a0 + 1.0
                                if x == 0:
                                    x = a0 + 2.0
                            else:
                                x = (a0 + b0) / 2.0
                            if x == 0:
                                return None
                            d = 1 - k / (x * x)
                            if d == 0:
                                ends = []
                                break
                            signs.add(d > 0)
                        if len(signs) == 1:
                            inc = signs.pop()
                            use_incdec = (("递增" in q or "递减" in q)
                                          and not ("增加" in q or "减少" in q))
                            if use_incdec:
                                return {"value": "递增" if inc else "递减"}
                            return {"value": "增加" if inc else "减少"}
            return None

        # 5.7) 极值 / 驻点（导数为一/二次、存在唯一整数驻点时才算）
        if any(w in q for w in ("极值", "极小", "极大", "驻点")):
            coeff = find_func_poly(q)
            if coeff is None:
                return None
            dco = deriv_coeff(coeff)
            roots = None
            if len(dco) == 2 and dco[1] != 0:
                x0 = Fraction(-dco[0], dco[1])
                if x0.denominator == 1:
                    roots = (int(x0), int(x0))
            elif len(dco) == 3 and dco[2] != 0:
                roots = solve_quadratic_int(dco[2], dco[1], dco[0])
            if not roots or roots[0] != roots[1]:
                return None      # 无驻点或多个驻点，不做
            x0 = roots[0]
            if "驻点" in q:
                return {"value": x0}
            # 只有导数在驻点两侧变号才是极值；x^3 的 3x² 在 0 两侧都为正，不是极值。
            has_ext = False
            kind = None
            if len(dco) == 2:
                has_ext = True
                kind = "min" if dco[1] > 0 else "max"
            wants_max, wants_min = "极大" in q, "极小" in q
            if wants_max and wants_min:
                return None
            if not has_ext:
                return None
            if wants_max and kind != "max":
                return None
            if wants_min and kind != "min":
                return None
            if any(w in q for w in ("极值点", "取得极值", "极小值点", "极大值点",
                                    "取得极小值", "取得极大值")):
                return {"value": x0}
            return {"value": eval_poly(coeff, x0)}

        # 5.8) 初等函数求导：解析系数/指数/平方后求值；解析不了就交回原流程，
        # 绝不能只凭出现 sin/cos/e/ln 和代入点就返回固定值。
        # 5.8 的商式/乘积/根式补缺也走同一个入口；只有真正识别成功才返回，
        # 否则继续后面的多项式求导分支。
        if has_deriv_word:
            v = _solve_elem_derivative(q)
            if v is not None:
                return {"value": v}

        # 5.9) 初等函数定积分已在 #5 定积分分支内处理（sin/cos 的 π 区间）

        # 6) 复合函数求导：必须完整锚定 f(x)=c(mx+n)^k（或 y=...），
        #    保留外系数与链式；多因子/无法完整解析的表达式绝不按子串猜。
        mfn = re.search(r"(?:f\s*\(\s*x\s*\)|y)\s*=\s*(.+?)" + EXPR_TAIL, q)
        if mfn and has_deriv_word:
            expr = (re.sub(r"\s+", "", mfn.group(1))
                    .replace("·", "*").replace("\\cdot", "*").replace("×", "*"))
            cpm = re.fullmatch(
                r"([+-]?\d*(?:\.\d+)?)?\*?\(([+-]?\d*)x([+-]\d+(?:\.\d+)?)\)"
                r"\^\s*\{?\s*(\d+)\s*\}?", expr)
            if cpm:
                a = find_point(q)
                if a is None:
                    return None
                c_s = cpm.group(1) or ""
                ca = Fraction(-1) if c_s == "-" else (Fraction(1) if c_s in ("", "+") else Fraction(c_s))
                m_s = cpm.group(2)
                cm = Fraction(-1) if m_s == "-" else (Fraction(1) if m_s in ("", "+") else Fraction(m_s))
                cn = Fraction(cpm.group(3))
                k = int(cpm.group(4))
                if k == 0:
                    return {"value": 0}
                inner = cm * a + cn
                res = ca * k * cm * inner ** (k - 1)
                return {"value": _num_out(res)}

        # 7) 求导 f'(a) / y 在 x=a 处的导数
        if has_deriv_word:
            coeff = find_func_poly(q)
            if coeff is None:
                # 裸多项式："求 -x^2+x+6 的导数在 x=-3 处的值"
                mb = re.search(r"求\s*([0-9x^+\-]+?)\s*的(?:一阶)?导数", q)
                if mb:
                    coeff = parse_poly(mb.group(1))
            a = find_point(q)
            if coeff is not None and a is not None:
                return {"value": eval_poly(deriv_coeff(coeff), a)}
            if coeff is not None or a is not None:
                return None

        # 8) 极限（含无穷/π 点）：只解析完整表达式，禁止从子分式抢答。
        #    旧实现会用宽松 regex 抓取 (1+1/x)^x 内部的 1/x 并误答 0。
        if "lim" in q or "极限" in q:
            lexpr, point = _limit_expr_point(q)
            kind = _limit_point_kind(point) if point is not None else None
            if kind and kind[0] in ("inf", "-inf"):
                val = _infinity_limit_value(lexpr, neg=(kind[0] == "-inf")) if lexpr else None
                return None if val is None else {"value": val}
            if kind and kind[0] == "pi":
                val = _pi_limit_value(lexpr, kind[1]) if lexpr else None
                return None if val is None else {"value": val}

        # 9) 极限（有限点）
        if "lim" in q or "极限" in q:
            norm = (q.replace(" ", "").replace("（", "(").replace("）", ")")
                    .replace("²", "^2").replace("³", "^3"))
            zero_pt = bool(re.search(r"x(?:→|->|趋近于|趋于)0", norm))
            # 9.0) 两个重要极限及标准等价变形：按整式拆项，带系数/常数项也要算全，
            #      不能因含 sin/tan 子串就返回 1。
            if zero_pt:
                lexpr = _limit_expr(q)
                val = _zero_limit_value(lexpr) if lexpr else None
                if val is not None:
                    return {"value": val}
            if re.search(r"sin|cos|tan|cot|arc|ln|log|√|e\s*\^|!", q):
                return None      # 其余三角函数/对数/根号类不处理
            cands = set()
            for m in re.finditer(r"x\s*(?:→|->|—>)\s*(-?\d+)", q):
                cands.add(int(m.group(1)))
            for m in re.finditer(r"x\s*(?:趋近于|趋于|趋近)\s*(-?\d+)", q):
                cands.add(int(m.group(1)))
            if len(cands) != 1:
                return None
            a = cands.pop()

            # 9.02) 多项式幂 / 多项式幂分式：如 (x+2)^2、(x^2+1)/(x+1)^2
            lexpr = _limit_expr(q)
            if lexpr:
                lv = _eval_poly_power_expr(lexpr, a)
                if lv is not None:
                    return {"value": _num_out(Fraction(lv))}
                if re.search(r"\)\s*\^\s*\{?\s*\d+", lexpr):
                    return None

            # 9.05) 非 0/0 型：分子分母在该点都不为 0 时可直接代入求值
            #       （0/0 型仍交给下面的约分分支，分母为 0 分子非 0 则放弃）
            if "/" in q:
                mf0 = (re.search(r"\(([^()]+)\)\s*/\s*\(([^()]+)\)", q)
                       or re.search(r"([0-9x^+\-]+)\s*/\s*\(([^()]+)\)", q))
                if mf0:
                    num0 = parse_poly(mf0.group(1))
                    den0 = parse_poly(mf0.group(2))
                    if num0 is not None and den0 is not None:
                        vn, vd = eval_poly(num0, a), eval_poly(den0, a)
                        if vd != 0:
                            return {"value": _num_out(Fraction(vn, vd))}

            # 9.1) 0/0 型：分子分母都是多项式且都含 (x-a)，约掉一次因式再代入
            if "/" in q:
                mf = (re.search(r"\(([^()]+)\)\s*/\s*\(([^()]+)\)", q)
                      or re.search(r"([0-9x^+\-]+)\s*/\s*\(([^()]+)\)", q))
                if not mf:
                    return None
                num = parse_poly(mf.group(1))
                den = parse_poly(mf.group(2))
                if num is None or den is None:
                    return None
                if eval_poly(num, a) != 0 or eval_poly(den, a) != 0:
                    return None      # 不是 0/0 型，本引擎不做其它分式
                q1 = divide_by_root(num, a)
                q2 = divide_by_root(den, a)
                if q1 is None or q2 is None:
                    return None
                v2 = eval_poly(q2, a)
                if v2 == 0:
                    return None      # 仍需继续约分，交给模型
                return {"value": _safe_out(Fraction(eval_poly(q1, a), v2))}

            polys = set()
            for seg in re.findall(r"\(([^()]+)\)", q):
                c = parse_poly(seg)
                if c:
                    polys.add(tuple(c))
            for m in re.finditer(r"时\s*([^，,。；;]+?)\s*的极限", q):
                c = parse_poly(m.group(1))
                if c:
                    polys.add(tuple(c))
            if len(polys) != 1:
                return None
            coeff = list(polys.pop())
            real = eval_poly(coeff, a)
            mz = re.search(r"=\s*(-?\d+)\s*$", q)
            if mz:   # 判断形式
                return {"judge": int(mz.group(1)) == real}
            return {"value": real}

        # 10) 排列组合
        if len(re.findall(r"[CP]\s*\(", q)) > 1:
            return None      # 出现多个组合/排列式，不能只算其中一个
        mc = re.search(r"([CP])\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)", q)
        if mc:
            n, k = int(mc.group(2)), int(mc.group(3))
            if k > n:
                return None
            return {"value": comb(n, k) if mc.group(1) == "C" else perm(n, k)}
        if "组合" in q or "排列" in q or "取法" in q or "选法" in q:
            want_comb = "组合" in q or "取法" in q or "选法" in q
            want_perm = "排列" in q or "排成一排" in q or "排序" in q
            if want_comb and want_perm:
                return None      # 组合/排列同时出现，语义不明
            n_m = (re.search(r"从\s*(\d+)\s*个", q)
                   or re.search(r"(\d+)\s*个(?:不同)?元素", q))
            k_m = re.search(r"(?:取出|取|选出|选)\s*(\d+)\s*个", q)
            if n_m and k_m:
                n, k = int(n_m.group(1)), int(k_m.group(1))
                if 0 < k <= n:
                    return {"value": comb(n, k) if want_comb else perm(n, k)}
            return None

        # 10.5) 几何级数 Σ(r)^n（n 从 s 到 ∞）无穷和：r^s/(1-r)，仅 |r|<1 收敛
        if ("∞" in q or "无穷" in q) and re.search(r"[Σ∑]", q):
            mg = re.search(
                r"[Σ∑]\s*(?:_\s*\{?\s*n\s*=\s*(-?\d+)\s*\}?\s*\^\s*\{?\s*∞\s*\}?)?"
                r"\s*\(\s*(-?[\d/]+)\s*\)\s*\^\s*n",
                q,
            )
            if mg:
                rr = _parse_frac(mg.group(2))
                if rr is not None and abs(rr) < 1:
                    if mg.group(1) is not None:
                        start = int(mg.group(1))
                    else:
                        mst = re.search(r"n\s*从\s*(-?\d+)\s*到\s*(?:∞|无穷)", q)
                        if mst:
                            start = int(mst.group(1))
                        elif re.search(r"n\s*从|n\s*=", q):
                            return None     # 写了起始下界但解析不出，不能默认 0
                        else:
                            return None     # 无明确下界时也不默认 0
                    val = Fraction(rr) ** start / (1 - rr)
                    return {"value": _num_out(val)}

        # 11) 级数求和：等比 / 等差前 n 项（"级数收敛/无穷和"走 11.5）
        n_cn = r"(\d+|[一二三四五六七八九十]+)"
        # 11.0) 敛散判别：p 级数 / 几何级数 / n!/n^n（比值法结论固定的三种）
        # 【2026-11-26 扩词】题干可能写"敛散性/判敛/是否收敛"，
        # 不能只认"收敛/发散"两个裸词，只扩触发词、不动判别逻辑。
        _conv_kw = ("收敛", "发散", "敛散", "判敛")
        if ("级数" in q or "∑" in q) and any(k in q for k in _conv_kw):
            norm = q.replace(" ", "").replace("（", "(").replace("）", ")")
            def _conv_result(flag):
                # 约定：问“是否收敛”最终答“收敛/发散”，不落成判断题的对/错。
                if "是否收敛" in q or "敛散" in q or "是收敛还是发散" in q:
                    return {"value": "收敛" if flag else "发散"}
                return {"judge": flag}
            # 先认带指数的 p 级数 1/n^p。题干常同时写"p级数…1/n^4"，
            # 不能用 "|" 让裸"p级数"分支先命中、group(1)=None 而误判成"没给 p"。
            mp = re.search(r"1\s*/\s*n\s*\^\s*(\d+)", norm, re.IGNORECASE)
            if mp:
                return _conv_result(int(mp.group(1)) > 1)
            # 只说"p 级数"没给指数 → 无法判断（放在调和分支之前）
            if re.search(r"p\s*级数", norm, re.IGNORECASE):
                return None
            if re.search(r"1\s*/\s*n(?![ )\^])", norm, re.IGNORECASE):
                return _conv_result(False)      # 调和级数发散
            if re.search(r"n!\s*/\s*n\s*\^\s*n", norm, re.IGNORECASE):
                return _conv_result(True)
            if re.search(r"∑?\s*\(?1\s*/\s*2\)\s*\^\s*n", norm, re.IGNORECASE):
                return _conv_result(True)
        if "级数" in q and "数列" not in q and ("收敛" in q or "∑" in q or "和" in q or "无穷" in q):
            m = re.search(r"首项\s*(-?\d+)\s*[，,、]\s*公比\s*([\d./\-]+)", q) \
                or re.search(r"a\s*1\s*=\s*(-?\d+)[，,、]\s*q\s*=\s*([\d./\-]+)", q)
            if not m:
                return None
            a = int(m.group(1))
            r = _parse_frac(m.group(2))
            if r is None:
                return None
            if "收敛" in q and "和" not in q and "值" not in q:
                if "是否收敛" in q or "敛散" in q:
                    return {"value": "收敛" if abs(r) < 1 else "发散"}
                return {"judge": abs(r) < 1}
            if abs(r) >= 1:
                return None      # 发散，无有限和
            v = _safe_out(Fraction(a) / (1 - r))
            return None if v is None else {"value": v}
        _seq_num = r"[+\-]?(?:\d+(?:\.\d+)?/\d+(?:\.\d+)?|\d+(?:\.\d+)?)"
        # 求和必须明确写“前 N 项和/前 N 项的和”，尾部只允许纯提问语。
        _seq_tail = r"(?:是多少|为多少|等于多少|的值|呢|是)?[。.!！?？,，;；]*\s*$"
        _seq_sum_head = r"前\s*%s\s*项\s*(?:的)?和" % n_cn
        if "等比" in q or "公比" in q or re.search(r"\bq\s*=", q, re.IGNORECASE):
            m = re.search(
                r"首项\s*(?:为|是|\s*=\s*)?\s*(%s)\s*[，,、]?\s*"
                r"公比\s*(?:q\s*)?(?:为|是|=\s*)?\s*(%s).*?"
                r"%s\s*%s"
                % (_seq_num, _seq_num, _seq_sum_head, _seq_tail),
                q, re.IGNORECASE | re.DOTALL)
            a = r = n = None
            if m:
                a, r, n = _parse_frac(m.group(1)), _parse_frac(m.group(2)), cn_num(m.group(3))
            else:
                m = re.search(
                    r"a\s*1\s*=\s*(%s)[，,、]?\s*q\s*=\s*(%s).*?"
                    r"S\s*(?:_\s*)?\{?\s*%s\s*\}?" % (_seq_num, _seq_num, n_cn),
                    q, re.IGNORECASE)
                if m:
                    a, r, n = _parse_frac(m.group(1)), _parse_frac(m.group(2)), cn_num(m.group(3))
                else:
                    m = re.search(r"前\s*%s\s*项" % n_cn, q)
                    lst = re.findall(r"-?\d+", re.sub(r"前\s*\S+\s*项.*", "", q))
                    if (m and len(lst) >= 2
                            and re.search(_seq_sum_head + r"\s*" + _seq_tail, q)):
                        n = cn_num(m.group(1))
                        a0, a1v = int(lst[0]), int(lst[1])
                        # 公比必须由相邻两项严格推出，且列举的项都得对得上
                        if a0 == 0 or a1v % a0 != 0:
                            return None
                        ratio = a1v // a0
                        if any(int(v) != a0 * ratio ** i for i, v in enumerate(lst)):
                            return None
                        a, r = a0, ratio
            if a is None or r is None or n is None:
                return None
            if r == 1:
                return {"value": _safe_out(Fraction(a) * n)}
            return {"value": _safe_out(Fraction(a) * (r ** n - 1) / (r - 1))}
        if "等差" in q or "公差" in q or re.search(r"\bd\s*=", q, re.IGNORECASE):
            m = re.search(
                r"首项\s*(?:为|是|\s*=\s*)?\s*(%s)\s*[，,、]?\s*"
                r"公差\s*(?:d\s*)?(?:为|是|=\s*)?\s*(%s).*?"
                r"%s\s*%s"
                % (_seq_num, _seq_num, _seq_sum_head, _seq_tail),
                q, re.IGNORECASE | re.DOTALL)
            if m:
                a1, d0, n = _parse_frac(m.group(1)), _parse_frac(m.group(2)), cn_num(m.group(3))
                if a1 is None or d0 is None or n is None:
                    return None
                return {"value": _safe_out(Fraction(n) * a1 + d0 * n * (n - 1) / 2)}
            m = re.search(
                r"a\s*1\s*=\s*(%s)[，,、]?\s*d\s*=\s*(%s).*?"
                r"S\s*_\s*\{?\s*%s\s*\}?" % (_seq_num, _seq_num, n_cn),
                q, re.IGNORECASE)
            if m:
                a1, d0, n = _parse_frac(m.group(1)), _parse_frac(m.group(2)), cn_num(m.group(3))
                if a1 is None or d0 is None or n is None:
                    return None
                return {"value": _safe_out(Fraction(n) * a1 + d0 * n * (n - 1) / 2)}
            return None

        # 11.6) 概率分布：二项 / 泊松的期望与方差
        if "二项" in q or "泊松" in q or "B(" in q or "X~P" in q:
            val = None
            if "二项" in q or re.search(r"[Bb]\s*\(\s*\d+", q):
                m = (re.search(r"[BbBb]\s*\(\s*(\d+)\s*[,，]\s*([\d./]+)\s*\)", q)
                     or re.search(r"n\s*=\s*(\d+)[^0-9]*p\s*=\s*([\d./]+)", q))
                if not m:
                    return None
                nn, p = int(m.group(1)), Fraction(m.group(2))
                val = nn * p
                if "方差" in q or "D(X)" in q or "D（X）" in q:
                    val = val * (1 - p)
            elif "泊松" in q or "X~P" in q:
                m = (re.search(r"λ\s*=\s*([\d./]+)", q)
                     or re.search(r"参数\s*(?:为|=)?\s*([\d./]+)", q)
                     or re.search(r"[Pp]\s*\(\s*([\d./]+)\s*\)", q))
                if not m:
                    return None
                val = Fraction(m.group(1))
            if val is not None and ("期望" in q or "E(X)" in q or "方差" in q or "D(X)" in q):
                v = _safe_out(val)
                return None if v is None else {"value": v}
            return None

        # 11.7) 连续分布：均匀分布区间概率、指数分布期望/方差、正态均值对称概率
        if re.search(r"[Xx]\s*[~～]\s*(?:U|N|E)\s*\(", q):
            qn = q.replace("−", "-").replace("（", "(").replace("）", ")")
            mu_u = re.search(
                r"[Xx]\s*[~～]\s*U\s*\(\s*(-?\d+(?:\.\d+)?(?:/\d+)?)\s*[,，]\s*(-?\d+(?:\.\d+)?(?:/\d+)?)\s*\)",
                qn,
            )
            if mu_u:
                a, b = Fraction(mu_u.group(1)), Fraction(mu_u.group(2))
                if b <= a:
                    return None
                mp = re.search(
                    r"P\s*\(\s*(-?\d+(?:\.\d+)?(?:/\d+)?)\s*<\s*X\s*<\s*(-?\d+(?:\.\d+)?(?:/\d+)?)\s*\)",
                    qn,
                )
                if mp:
                    lo, hi = Fraction(mp.group(1)), Fraction(mp.group(2))
                    if not (a <= lo < hi <= b):
                        return None
                    out = _safe_out((hi - lo) / (b - a))
                    return None if out is None else {"value": out}
                mp = re.search(
                    r"P\s*\(\s*X\s*(?:≤|<=|<)\s*(-?\d+(?:\.\d+)?(?:/\d+)?)\s*\)",
                    qn,
                )
                if mp:
                    c = Fraction(mp.group(1))
                    if not (a <= c <= b):
                        return None
                    out = _safe_out((c - a) / (b - a))
                    return None if out is None else {"value": out}
                mp = re.search(
                    r"P\s*\(\s*X\s*(?:≥|>=|>)\s*(-?\d+(?:\.\d+)?(?:/\d+)?)\s*\)",
                    qn,
                )
                if mp:
                    c = Fraction(mp.group(1))
                    if not (a <= c <= b):
                        return None
                    out = _safe_out((b - c) / (b - a))
                    return None if out is None else {"value": out}
            me = re.search(
                r"[Xx]\s*[~～]\s*E\s*\(\s*(\d+(?:\.\d+)?(?:/\d+)?)\s*\)", qn
            )
            if me:
                lam = Fraction(me.group(1))
                if lam <= 0:
                    return None
                # 指数分布单侧概率：P(X>c)=e^(-λc)，P(X<c)=1-e^(-λc)
                mp = re.search(
                    r"P\s*\(\s*X\s*(>=|>|≥|<=|<|≤)\s*(-?\d+(?:\.\d+)?(?:/\d+)?)\s*\)",
                    qn,
                )
                if mp:
                    op = mp.group(1)
                    c0 = Fraction(mp.group(2))
                    if c0 < 0:
                        return None
                    if op in (">", ">=", "≥"):
                        exp = _exp_text(-lam * c0)
                        return {"value": "1" if exp == "1" and c0 == 0 else exp}
                    if op in ("<", "<=", "≤"):
                        if c0 == 0:
                            return {"value": 0}
                        return {"value": "1-" + _exp_text(-lam * c0)}
                    return None
                want_e = "E(X)" in qn or "期望" in qn
                want_d = "D(X)" in qn or "方差" in qn
                if want_e and want_d:
                    return None
                if not (want_e or want_d):
                    return None
                out = _safe_out(
                    Fraction(1) / lam if want_e else Fraction(1) / (lam * lam)
                )
                return None if out is None else {"value": out}
            mn = re.search(
                r"[Xx]\s*[~～]\s*N\s*\(\s*(-?\d+(?:\.\d+)?(?:/\d+)?)\s*[,，]\s*(\d+(?:\.\d+)?(?:/\d+)?)\s*\)",
                qn,
            )
            if mn:
                mean = Fraction(mn.group(1))
                mp = re.search(
                    r"P\s*\(\s*X\s*(?:<|≤|<=|>|≥|>=)\s*(-?\d+(?:\.\d+)?(?:/\d+)?)\s*\)",
                    qn,
                )
                if mp and Fraction(mp.group(1)) == mean:
                    out = _safe_out(Fraction(1, 2))
                    return None if out is None else {"value": out}
                return None

        # 12) 期望 / 方差
        if "期望" in q or "E(X)" in q or "E（X）" in q or "方差" in q or "D(X)" in q or "D（X）" in q:
            want_e = "期望" in q or "E(X)" in q or "E（X）" in q
            want_d = "方差" in q or "D(X)" in q or "D（X）" in q
            if want_e and want_d:
                return None
            # 均匀分布 X~U(a,b)，支持分数区间
            mu = re.search(
                r"[Xx]\s*[~～]\s*U\s*\(\s*(-?\d+(?:\.\d+)?(?:/\d+)?)\s*[,，]\s*"
                r"(-?\d+(?:\.\d+)?(?:/\d+)?)\s*\)", q)
            if mu:
                a, b = Fraction(mu.group(1)), Fraction(mu.group(2))
                if b <= a:
                    return None
                ex = (a + b) / 2
                dx = (b - a) ** 2 / 12
                out = _safe_out(dx if want_d else ex)
                return None if out is None else {"value": out}
            # 加权离散分布：必须按题干给的概率算，检测到概率列表就绝不默认等可能
            if ("概率" in q and "等概率" not in q
                    and "概率密度" not in q and "密度函数" not in q):
                vals = None
                mv = re.search(r"[Xx]\s*(?:∈|\\in|属于)\s*\{([^}]+)\}", q)
                if mv:
                    vals = [Fraction(x) for x in re.findall(r"-?\d+(?:\.\d+)?(?:/\d+)?", mv.group(1))]
                if not vals:
                    mv = re.search(r"[Xx]\s*取\s*(.+?)\s*(?:两个值|三个值|两个|三个|[，,。；;]|对应|概率|$)", q)
                    if mv:
                        vals = [Fraction(x) for x in re.findall(r"-?\d+(?:\.\d+)?(?:/\d+)?", mv.group(1))]
                if vals:
                    mp = re.search(r"概率\s*(?:分别)?(?:为|是|：|:)?\s*([\-+0-9.,，、/\s和及]+)", q)
                    probs = ([Fraction(x) for x in re.findall(r"-?\d+(?:\.\d+)?(?:/\d+)?", mp.group(1))]
                             if mp else [])
                    if len(probs) == len(vals) and sum(probs) == 1:
                        ex = sum(v * p for v, p in zip(vals, probs))
                        ex2 = sum(v * v * p for v, p in zip(vals, probs))
                        out = _safe_out(ex2 - ex * ex if want_d else ex)
                        return None if out is None else {"value": out}
                    return None
            m = re.search(r"\{\s*(-?\d+)\s*[,，]\s*(-?\d+)\s*[,，]\s*\.\.\.\s*[,，]\s*(-?\d+)\s*\}", q)
            if m:
                a, b = int(m.group(1)), int(m.group(3))
                return {"value": _num_out(Fraction(a + b, 2))}
            m = re.search(r"\{\s*([\d,，\s\-]+)\s*\}", q)
            if m:
                vals = [int(v) for v in re.findall(r"-?\d+", m.group(1))]
                if not vals:
                    return None
                return {"value": _num_out(Fraction(sum(vals), len(vals)))}
            m = re.search(r"(-?\d+)\s*到\s*(-?\d+)\s*(?:的整数|之间|内|的)", q)
            if m:
                a, b = int(m.group(1)), int(m.group(2))
                return {"value": _num_out(Fraction(a + b, 2))}
            m = re.search(r"取\s*(-?\d+)\s*和\s*(-?\d+)\s*两个值", q)
            if m:
                return {"value": _num_out(Fraction(int(m.group(1)) + int(m.group(2)), 2))}
            return None
    except Exception:
        if os.environ.get("OCS_UNI_DEBUG"):
            raise
        return None
    return None


# ----------------------------------------------------------------------
# 自测：对 hard_bank 全部题目，引擎必须 100% 解出且与标准答案一致
# ----------------------------------------------------------------------
def _self_test():
    import os
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    test_dir = os.path.normpath(os.path.join(here, "..", "测试", "OCS大批量测试"))
    sys.path.insert(0, test_dir)
    sys.path.insert(0, here)
    import hard_bank
    from math_utils import parse_question

    def opt_map(opts):
        d = {}
        for ln in str(opts).splitlines():
            ln = ln.strip()
            if len(ln) > 1 and ln[1] == ".":
                d[ln[0]] = ln[2:].strip()
        return d

    bank = hard_bank.generate(500)
    solved = unrecognized = mismatch = 0
    for it in bank:
        if it["category"] == "代码":
            continue   # 代码题由其他通道负责，引擎不处理
        q, opts = parse_question(it["content"])
        r = solve(q)
        if r is None:
            unrecognized += 1
            print("引擎未识别:", it["category"], q)
            continue
        if "judge" in r:
            want = it["answer"] == "对"
            if r["judge"] != want:
                mismatch += 1
                print("判断不一致:", q, r, it["answer"])
            else:
                solved += 1
        elif opts:   # 单选题：引擎数值 -> 选项字母，再与标准答案比
            om = opt_map(opts)
            letter = next((L for L, v in om.items() if str(v) == str(r["value"])), None)
            if letter != it["answer"]:
                mismatch += 1
                print("单选不一致:", q, "引擎值", r["value"], "对应", letter, "标准", it["answer"])
            else:
                solved += 1
        else:        # 填空题：直接比数值
            if str(r["value"]) != str(it["answer"]):
                mismatch += 1
                print("填空不一致:", q, r["value"], it["answer"])
            else:
                solved += 1
    print("引擎自测(不含代码题)：成功 %d，未识别 %d，不一致 %d"
          % (solved, unrecognized, mismatch))
    return unrecognized == 0 and mismatch == 0


def solve_with_options(q, options=None):
    """带选项的大学引擎入口：只跑选项型规则，不重复跑普通题面分支。"""
    return solve_choice(q, options)


try:
    # 进程启动时预热带 sympy 的常驻 worker，避免首问落进 warming/超时；
    # sympy 仍只存在于 limit_extra 子进程中，主进程不导入它。
    import limit_extra as _limit_extra  # noqa: F401
except Exception:
    _limit_extra = None


if __name__ == "__main__":
    _self_test()
