# -*- coding: utf-8 -*-
"""
OCS 大学计算引擎（本地确定性，零模型、零成本）
从纯题干解析结构化数据，用 Python 精确计算：
  求导 / 定积分 / 极限 / 矩阵乘法 / 行列式 / 可逆判定 / 排列组合 / 离散期望
严格对齐 hard_bank 生成的题干格式；任何一步解析不确定就返回 None，绝不硬猜。
计算函数在本模块内独立实现，与 hard_bank 不共用，便于交叉发现错误。
"""
import re
import math
import os
from fractions import Fraction
from math import comb, perm


# ----------------------------------------------------------------------
# 解析：矩阵 [a,b; c,d]
# ----------------------------------------------------------------------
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
                vals = re.split(r"[,\s]+", rs.strip())
                out.append([int(v) for v in vals if v])
            return out
        # 扁平格式 [a,b;c,d]：分号分行，逗号或空白分列
        rows = []
        for row in inner.split(";"):
            vals = re.split(r"[,\s]+", row.strip())
            rows.append([int(v) for v in vals if v])
        return rows
    except Exception:
        return None


def find_matrices(q):
    # 嵌套分支匹配 [[...],[...]]；扁平分支匹配 [0-9, ;+-]
    segs = re.findall(r"\[\s*(?:\[[^\[\]]*\]\s*,?\s*)+\]|\[[0-9,\s;+-]+\]", q)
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
    return int(r) if r.denominator == 1 else float(r)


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
        c = parse_poly(r0)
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
    polys = set()
    for r0 in raws:
        c = parse_poly(r0.strip())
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


def _num_out(v):
    """Fraction -> int（整数时）或 float"""
    if isinstance(v, Fraction):
        return int(v) if v.denominator == 1 else float(v)
    return v


def _safe_out(v):
    """Fraction -> 能写成有限小数的数值；写不成（如 1/3）就返回 None，避免和答案文本对不上"""
    if isinstance(v, Fraction):
        if v.denominator == 1:
            return int(v)
        den = v.denominator
        for p in (2, 5):
            while den % p == 0:
                den //= p
        return float(v) if den == 1 else None
    return v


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



# ----------------------------------------------------------------------
# 主入口：纯题干 -> {"value":...} 或 {"judge":bool} 或 None
# ----------------------------------------------------------------------
def solve(q):
    q = str(q)
    # 无选项的判断/填空经 parse_question 后尾部会带"只输出…"指令，先裁掉再解析
    q = re.split(r"只输出|确定就", q)[0].strip()
    has_deriv_word = bool(re.search(r"导|f'|y'|d\s*f?\s*/\s*d\s*x", q))
    if re.search(r"二阶导|二次导|d\s*\^\s*2|d²", q):
        return None      # 高阶导数本题型不处理（"二阶行列式"不是导数，不能用裸"二阶"拦截）
    if "分别" in q or re.search(r"各[是为]\s*(多少|几|什么)", q):
        return None      # 一题问多个量，只答一个必错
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
                return None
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

        # 4) 矩阵乘法
        if len(find_matrices(q)) == 2 and (
                "AB" in q or "乘积" in q or "相乘" in q or "乘" in q):
            mats = find_matrices(q)
            C = matmul(mats[0], mats[1])
            if C is None:
                return None
            pos = find_pos(q)
            if not pos:
                return None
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
        if ("方程组" in q or ("方程" in q and q.count("=") >= 2)) and "微分方程" not in q:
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
            want = re.search(r"(?:求|则|其中)\s*([xyz])\s*(?:的)?值?", q) or re.search(r"([xyz])\s*=\s*\?", q)
            var = want.group(1) if want else names[0]
            if var not in sol:
                return None
            out = _safe_out(sol[var])
            return None if out is None else {"value": out}

        # 4.6) 概率密度：k 归一化 / 区间概率
        if "概率密度" in q or "密度函数" in q:
            # 全角/半角括号也要截断，否则 f(x)=k（0≤x≤4）会把括号吃进 body 导致解析失败
            m = re.search(r"f\s*\(\s*x\s*\)\s*=\s*([^，,。；;在（(]+)", q)
            if not m:
                return None
            body = m.group(1).replace("k", "").replace("K", "").strip()
            coeff = parse_poly(body) if body else [Fraction(1)]   # f(x)=k 常数密度
            bounds = find_int_bounds(q)
            if bounds is None:
                mb = re.search(r"([\d.]+)\s*(?:≤|<=|<)\s*x\s*(?:≤|<=|<)\s*([\d.]+)", q)
                if mb:
                    bounds = (mb.group(1), mb.group(2))
            if coeff is None or bounds is None:
                return None
            a0, a1 = bounds
            def F(x):
                return sum(Fraction(c, i + 1) * x ** (i + 1)
                           for i, c in enumerate(coeff))
            tot = F(Fraction(a1)) - F(Fraction(a0))     # ∫ h dx
            if tot == 0:
                return None
            k = Fraction(1) / tot
            mv = re.search(r"P\s*\(\s*([\d.]+)\s*<\s*X\s*<\s*([\d.]+)\s*\)", q)
            if mv:
                lo, hi = Fraction(mv.group(1)), Fraction(mv.group(2))
                if not (Fraction(a0) <= lo < hi <= Fraction(a1)):
                    return None
                v = k * (F(hi) - F(lo))
                out = _safe_out(v)
                return None if out is None else {"value": out}
            if "k" in q or "K" in q or "常数" in q:
                out = _safe_out(k)
                return None if out is None else {"value": out}
            return None

        # 4.7) 隐函数求导 dy/dx = -F_x / F_y
        if "隐函数" in q or re.search(r"dy\s*/\s*dx", q):
            fx = re.search(r"[Ff]\s*\(\s*x\s*[,，]\s*y\s*\)\s*=\s*(.+?)" + EXPR_TAIL, q)
            if not fx:
                fx = re.search(r"方程\s*([^=]+?)\s*=\s*0", q)
            if not fx:
                return None
            terms = parse_poly2(fx.group(1))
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
            # sin / cos 在 π 的有理倍数区间上，结果为有理数，先单独处理
            if re.search(r"sin|cos", q):
                mb = re.search(r"\[\s*([^,\]]+?)\s*,\s*([^\]]+?)\s*\]", q)
                if not mb:
                    return None
                p1, p2 = pi_bound(mb.group(1)), pi_bound(mb.group(2))
                if p1 is None or p2 is None:
                    return None      # 非 π 倍数区间，结果含 cos1 之类，不做
                def cos_at(k):
                    if k in (0, 2, -2):
                        return 1
                    if k in (1, -1):
                        return -1
                    if k in (Fraction(1, 2), Fraction(-1, 2), Fraction(3, 2)):
                        return 0
                    raise ValueError
                def sin_at(k):
                    if k in (0, 1, -1, 2, -2):
                        return 0
                    if k == Fraction(1, 2):
                        return 1
                    if k == Fraction(-1, 2):
                        return -1
                    raise ValueError
                try:
                    k1, k2 = Fraction(p1), Fraction(p2)
                    if "sin" in q and "cos" not in q:
                        v = cos_at(k1) - cos_at(k2)
                    elif "cos" in q and "sin" not in q:
                        v = sin_at(k2) - sin_at(k1)
                    else:
                        return None
                except ValueError:
                    return None
                out = _safe_out(Fraction(v))
                return None if out is None else {"value": out}
        if "∫" in q or "定积分" in q:
            if "∫∫" in q or "二重积分" in q:
                return None      # 二重积分拥有独立分支，这里不接
            if q.count("∫") > 1 or q.count("定积分") > 1:
                return None      # 多个积分不能只算一个
            coeff = find_int_poly(q)
            bounds = find_int_bounds(q)
            if coeff is None or bounds is None:
                return None
            return {"value": integral_value(coeff, bounds[0], bounds[1])}

        # 5.5) 偏导数（必须排在普通求导之前，"偏导"里也含"导"字）
        if "偏导" in q or "∂" in q:
            mv = (re.search(r"∂\s*f\s*/\s*∂\s*([xy])", q)
                  or re.search(r"对\s*([xy])\s*的偏导", q)
                  or re.search(r"关于\s*([xy])\s*的偏导", q))
            if not mv:
                return None
            var = mv.group(1)
            fx = re.search(r"f\s*\(\s*x\s*[,，]\s*y\s*\)\s*=\s*(.+?)" + EXPR_TAIL, q)
            if not fx:
                return None
            terms = parse_poly2(fx.group(1))
            pos = find_pos(q)
            if not terms or not pos:
                return None
            return {"value": eval_poly2(deriv_poly2(terms, var), pos[0], pos[1])}

        # 5.6) 切线斜率 / 法线斜率
        if "切线" in q or "法线" in q:
            if "切线方程" in q or "法线方程" in q:
                return None      # 要的是方程不是斜率
            coeff = find_func_poly(q)
            a = find_point(q)
            if coeff is None or a is None:
                return None
            k = eval_poly(deriv_coeff(coeff), a)
            if "法线" in q:
                if k == 0:
                    return None
                return {"value": _num_out(Fraction(-1, k))}
            return {"value": k}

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
            if any(w in q for w in ("极值点", "驻点", "取得极值", "极小值点", "极大值点",
                                    "取得极小值", "取得极大值")):
                return {"value": x0}
            return {"value": eval_poly(coeff, x0)}

        # 5.8) 初等函数求导（只取能算出有理数的点：sin/cos 在 0、e^x 在 0、ln 在 1/a 能写成有限小数的点）
        if re.search(r"sin|cos|ln|e\s*\^", q) and has_deriv_word:
            a = find_point(q)
            if a is None:
                return None
            if "sin" in q and a == 0:
                return {"value": 1}          # (sin x)' = cos x, cos 0 = 1
            if "cos" in q and a == 0:
                return {"value": 0}          # (cos x)' = -sin x, -sin 0 = 0
            if re.search(r"e\s*\^", q) and a == 0:
                return {"value": 1}          # (e^x)' = e^x, e^0 = 1
            if "ln" in q and a not in (0,):
                v = _safe_out(Fraction(1, a))
                return None if v is None else {"value": v}
            return None

        # 5.9) 初等函数定积分已在 #5 定积分分支内处理（sin/cos 的 π 区间）

        # 6) 复合函数求导 f(x)=(mx+n)^k 的 f'(a)（必须排在普通求导前）
        mcp = re.search(r"\(\s*(-?\d*)\s*x\s*([+-]\s*\d+)\s*\)\s*\^\s*(\d+)", q)
        if mcp and has_deriv_word:
            a = find_point(q)
            if a is None:
                return None
            ms = mcp.group(1).strip()
            m = -1 if ms == "-" else (1 if ms in ("", "+") else int(ms))
            n = int(mcp.group(2).replace(" ", ""))
            k = int(mcp.group(3))
            return {"value": k * m * (m * a + n) ** (k - 1)}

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

        # 8) 无穷极限：分子分母同次时取首项系数之比
        #    必须同时出现极限语境；否则 "级数 Σ(1/8)^n（n 从 0 到 ∞）" 里的 1/8 会被当成
        #    无穷极限分式，直接返回 1/8，把级数和算成公比（这是实盘测出来的硬错误）。
        if ("∞" in q or "无穷" in q) and ("极限" in q or "lim" in q or "趋" in q):
            mi = (re.search(r"\(([^()]+)\)\s*/\s*\(([^()]+)\)", q)
                  or re.search(r"([0-9x^+\-]+)\s*/\s*([0-9x^+\-]+)", q))
            if not mi:
                return None
            num = parse_poly(mi.group(1))
            den = parse_poly(mi.group(2))
            if num is None or den is None:
                return None
            dn, dd = len(num) - 1, len(den) - 1
            if dn < dd:
                return {"value": 0}
            if dn > dd:
                return None      # 趋于无穷，本题型不处理
            return {"value": _num_out(Fraction(num[-1], den[-1]))}

        # 9) 极限（有限点）
        if "lim" in q or "极限" in q:
            norm = (q.replace(" ", "").replace("（", "(").replace("）", ")")
                    .replace("²", "^2").replace("³", "^3"))
            zero_pt = bool(re.search(r"x(?:→|->|趋近于|趋于)0", norm))
            # 9.0) 两个重要极限及其常见等价变形（结果确定，直接给值）
            if zero_pt:
                norm2 = norm.replace("(", "").replace(")", "")
                # 只认自变量恰好为 x 的标准形，sin(2x)/x 这类带系数的不匹配，交模型
                if "sin" in norm and re.search(r"sin\(?x\)?/x(?!\^)", norm) and "x^2" not in norm:
                    return {"value": 1}
                if "tan" in norm and re.search(r"tan\(?x\)?/x(?!\^)", norm):
                    return {"value": 1}
                if re.search(r"1-cos\(?x\)?/x\^2", norm):
                    return {"value": _num_out(Fraction(1, 2))}
                if re.search(r"e\^?x-1", norm2) and "/x" in norm2:
                    return {"value": 1}
                if "ln" in norm2 and "1+x" in norm2 and "/x" in norm2:
                    return {"value": 1}
                if "arcsin" in norm and re.search(r"arcsin\(?x\)?/x(?!\^)", norm):
                    return {"value": 1}
                # 9.0b) 带系数的标准重要极限：sin(kx)/x=k、tan(kx)/x=k、ln(1+kx)/x=k、
                #      (1-cos(kx))/(mx^2)=k^2/(2m)。全是教材通用公式，系数非 1 时也确定。
                ms = re.search(r"sin\((\d+(?:\.\d+)?)x\)/x(?!\^)", norm)
                if ms and "x^2" not in norm:
                    return {"value": _num_out(Fraction(ms.group(1)) / 1)}
                mt = re.search(r"tan\((\d+(?:\.\d+)?)x\)/x(?!\^)", norm)
                if mt and "x^2" not in norm:
                    return {"value": _num_out(Fraction(mt.group(1)) / 1)}
                ml = re.search(r"ln\(1\+(\d+(?:\.\d+)?)x\)/x(?!\^)", norm)
                if ml and "x^2" not in norm:
                    return {"value": _num_out(Fraction(ml.group(1)) / 1)}
                mcc = re.search(r"1-cos(\d+(?:\.\d+)?)?x/(\d+(?:\.\d+)?)?x\^2", norm2)
                if mcc:
                    k = Fraction(mcc.group(1) or "1")
                    m0 = Fraction(mcc.group(2) or "1")
                    if m0 != 0:
                        return {"value": _num_out(k * k / (2 * m0))}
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
            k_m = re.search(r"(?:取|选出|选)\s*(\d+)\s*个", q)
            if n_m and k_m:
                n, k = int(n_m.group(1)), int(k_m.group(1))
                if 0 < k <= n:
                    return {"value": comb(n, k) if want_comb else perm(n, k)}
            return None

        # 10.5) 几何级数 Σ(r)^n（n 从 0 到 ∞）无穷和：1/(1-r)，仅 |r|<1 收敛
        mg = re.search(r"[Σ∑]\s*\(\s*(-?[\d/]+)\s*\)\s*\^\s*n", q)
        if mg and ("∞" in q or "无穷" in q):
            rr = _parse_frac(mg.group(1))
            if rr is not None and abs(rr) < 1:
                return {"value": _num_out(Fraction(1) / (1 - rr))}

        # 11) 级数求和：等比 / 等差前 n 项（"级数收敛/无穷和"走 11.5）
        n_cn = r"(\d+|[一二三四五六七八九十]+)"
        # 11.0) 敛散判别：p 级数 / 几何级数 / n!/n^n（比值法结论固定的三种）
        # 【2026-11-26 扩词】题干可能写"敛散性/判敛/是否收敛"，
        # 不能只认"收敛/发散"两个裸词，只扩触发词、不动判别逻辑。
        _conv_kw = ("收敛", "发散", "敛散", "判敛")
        if ("级数" in q or "∑" in q) and any(k in q for k in _conv_kw):
            norm = q.replace(" ", "").replace("（", "(").replace("）", ")")
            # 先认带指数的 p 级数 1/n^p。题干常同时写"p级数…1/n^4"，
            # 不能用 "|" 让裸"p级数"分支先命中、group(1)=None 而误判成"没给 p"。
            mp = re.search(r"1\s*/\s*n\s*\^\s*(\d+)", norm, re.IGNORECASE)
            if mp:
                return {"judge": int(mp.group(1)) > 1}
            # 只说"p 级数"没给指数 → 无法判断（放在调和分支之前）
            if re.search(r"p\s*级数", norm, re.IGNORECASE):
                return None
            if re.search(r"1\s*/\s*n(?![ )\^])", norm, re.IGNORECASE):
                return {"judge": False}      # 调和级数发散
            if re.search(r"n!\s*/\s*n\s*\^\s*n", norm, re.IGNORECASE):
                return {"judge": True}
            if re.search(r"∑?\s*\(?1\s*/\s*2\)\s*\^\s*n", norm, re.IGNORECASE):
                return {"judge": True}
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
                return {"judge": abs(r) < 1}
            if abs(r) >= 1:
                return None      # 发散，无有限和
            v = _safe_out(Fraction(a) / (1 - r))
            return None if v is None else {"value": v}
        if "等比" in q:
            m = re.search(r"首项\s*(-?\d+)\s*[，,、]\s*公比\s*(-?\d+).*?前\s*%s\s*项" % n_cn, q)
            a = r = n = None
            if m:
                a, r, n = int(m.group(1)), int(m.group(2)), cn_num(m.group(3))
            else:
                m = re.search(r"a\s*1\s*=\s*(-?\d+)[，,、]\s*q\s*=\s*(-?\d+)"
                              r".*?S\s*(?:_\s*)?\{?\s*%s\s*\}?" % n_cn, q)
                if m:
                    a, r, n = int(m.group(1)), int(m.group(2)), cn_num(m.group(3))
                else:
                    m = re.search(r"前\s*%s\s*项" % n_cn, q)
                    lst = re.findall(r"-?\d+", re.sub(r"前\s*\S+\s*项.*", "", q))
                    if m and len(lst) >= 2:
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
                return {"value": a * n}
            num = a * (r ** n - 1)
            if num % (r - 1) != 0:
                return None
            return {"value": num // (r - 1)}
        if "等差" in q:
            m = re.search(r"首项\s*(-?\d+)\s*[，,、]\s*公差\s*(-?\d+).*?前\s*%s\s*项" % n_cn, q)
            if m:
                a1, d0, n = int(m.group(1)), int(m.group(2)), cn_num(m.group(3))
                if n is None:
                    return None
                return {"value": n * a1 + d0 * n * (n - 1) // 2}
            m = re.search(r"a\s*1\s*=\s*(-?\d+)[，,、]\s*d\s*=\s*(-?\d+)"
                          r".*?S\s*_\s*\{?\s*%s\s*\}?" % n_cn, q)
            if m:
                a1, d0, n = int(m.group(1)), int(m.group(2)), cn_num(m.group(3))
                if n is None:
                    return None
                return {"value": n * a1 + d0 * n * (n - 1) // 2}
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
                if "方差" in q:
                    val = val * (1 - p)
            elif "泊松" in q:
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

        # 12) 期望
        if "期望" in q or "E(X)" in q or "E（X）" in q:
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


if __name__ == "__main__":
    _self_test()
