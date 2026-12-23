# -*- coding: utf-8 -*-
"""第52轮：高数 A（上）期末复习题的本地 sympy 求解（可选模块）。

只做“题干→本地精确答案”的确定性分支；题型不认识、解析不确定、选项不唯一、
输出含未求值积分或自由参数时一律返回失败，由调用方回退模型。

设计约束：
* 不使用 eval/exec，只复用 ``limit_extra`` 的白名单 LaTeX 解析器；
* sympy 只在常驻 worker 子进程里导入一次；主进程 import 不阻塞；
* worker 硬超时 3 秒，超时 kill 并后台重建，当前请求回退；
* 解析/求值都在 worker 内，主进程只做便宜的正则候选筛选。
"""
import atexit
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time

# 本模块的 worker 复用 limit_extra 的解析器；worker 内不应再起一个 limit worker。
os.environ.setdefault("OCS_LIMIT_NO_PREWARM", "1")
from limit_extra import _ensure_sympy, parse_formula  # noqa: E402

DEFAULT_TIMEOUT = 3.0
MAX_TIMEOUT = 3.0
MAX_TEXT_LEN = 4000
WORKER_FLAG = "--review-worker"
_READY_WAIT = 0.25
_LOCK_WAIT = 0.3
sp = None
_RETRYABLE = re.compile(
    r"连续区间|定义域|间断点|原函数|实根|切线|一阶导数|二阶导数|数列|\\lim|\\int|∫|"
    r"df\s*\(|\\frac\s*\{d\}\s*\{dx\}|d\s*/\s*dx|f\s*\^\s*\{|f\s*'{1,4}\s*\(|dx\s*=\s*d"
)


def _ensure_ready():
    """在工作进程内按需导入 sympy（主进程永远不会走到这里）。"""
    global sp
    if sp is not None:
        return True
    if not _ensure_sympy():
        return False
    import sympy as _sp
    sp = _sp
    return True


def _normalize_math_text(text):
    """去掉题目搬运时的 Markdown/LaTeX 包装，保留数学内容。"""
    s = str(text or "")
    s = s.replace("$", " ").replace("\\(", " ").replace("\\)", " ")
    s = s.replace("\\{", " ").replace("\\}", " ")
    s = re.sub(r"\\(?:left|right)(?![A-Za-z])", "", s)
    s = s.replace("\\cdot", " ").replace("\\times", " ")
    s = re.sub(r"\\underline\{[^{}]*\}", "____", s)
    s = re.sub(r"(?<!\\)\\[,;! ]", " ", s)
    return s


def _stem_of(stem, content=None):
    s = str(content if content is not None else stem or "")
    if "题目：" in s:
        s = s.split("题目：", 1)[1]
    for marker in ("选项：", "\nA.", "\nA、", "\nA．"):
        if marker in s:
            s = s.split(marker, 1)[0]
    s = re.sub(r"^\s*【[^】]*】", "", s)
    if not s.strip() and stem:
        s = str(stem)
    return _normalize_math_text(s).strip()


def _clean_option(text):
    s = str(text or "").strip()
    s = re.sub(r"^\s*[A-D]\s*[.、．:：]\s*", "", s)
    s = re.sub(r"\\mathrm\s*\{\s*d\s*\}", "d", s)
    s = re.sub(r"\s*[。；;]\s*$", "", s)
    return _normalize_math_text(s).strip()


def _has_c(text):
    return bool(re.search(r"(?<![A-Za-z])C(?![A-Za-z])", str(text or "")))


def _option_expr(text, strip_dx=False, remove_c=True):
    s = _clean_option(text)
    if strip_dx:
        s = re.sub(r"\s*d\s*x\s*$", "", s)
    if remove_c:
        s = re.sub(r"\s*\+\s*C\s*$", "", s)
    return parse_formula(s)


def _match_choice(value, options, require_c=False, strip_dx=False, remove_c=True):
    if value is None or not options:
        return None
    hits = []
    for idx, opt in enumerate(options):
        if require_c and not _has_c(opt):
            continue
        parsed = _option_expr(opt, strip_dx=strip_dx, remove_c=remove_c)
        if parsed is None:
            continue
        try:
            if sp.simplify(parsed - value) == 0:
                hits.append(idx)
        except Exception:
            continue
    if len(hits) == 1:
        return chr(65 + hits[0])
    return None


def _parse_f_derivative_option(text):
    """解析 "2x f'(x^2)" 这类选项，返回 (外系数, f' 参数) 或 None。"""
    s = _normalize_math_text(str(text or ""))
    s = s.replace("·", " ").replace("×", " ")
    s = re.sub(r"^\s*y\s*=\s*", "", s)
    m = re.search(r"f\s*'\s*\(", s)
    if not m:
        return None
    start = m.end()
    depth = 1
    i = start
    while i < len(s) and depth:
        if s[i] == "(":
            depth += 1
        elif s[i] == ")":
            depth -= 1
        i += 1
    if depth:
        return None
    arg_text = s[start:i - 1]
    if s[i:].strip():
        return None
    coef_text = s[:m.start()].strip()
    coef_text = re.sub(r"[*·×]\s*$", "", coef_text).strip()
    coef = _parse_expr(coef_text) if coef_text else sp.Integer(1)
    arg = _parse_expr(arg_text)
    if coef is None or arg is None:
        return None
    return coef, arg


def _match_f_derivative_choice(derivative, inner, options):
    hits = []
    for idx, opt in enumerate(options):
        parsed = _parse_f_derivative_option(opt)
        if parsed is None:
            continue
        coef, arg = parsed
        try:
            if (sp.simplify(coef - derivative) == 0
                    and sp.simplify(arg - inner) == 0):
                hits.append(idx)
        except Exception:
            continue
    if len(hits) == 1:
        return chr(65 + hits[0])
    return None


def _option_interval(text):
    s = _clean_option(text)
    m = re.search(r"([\[\(])\s*([^,]+?)\s*,\s*([^,]+?)\s*([\]\)])", s)
    if not m:
        return None
    left = parse_formula(m.group(2))
    right = parse_formula(m.group(3))
    if left is None or right is None:
        return None
    return sp.Interval(left, right, left_open=(m.group(1) == "("),
                       right_open=(m.group(4) == ")"))


def _endpoint_equal(left, right):
    if left == right:
        return True
    try:
        if left in (sp.oo, -sp.oo) or right in (sp.oo, -sp.oo):
            return False
        return sp.simplify(left - right) == 0
    except Exception:
        return False


def _match_interval(domain, options):
    if domain is None or not options:
        return None
    exact, near = [], []
    for idx, opt in enumerate(options):
        parsed = _option_interval(opt)
        if parsed is None:
            continue
        try:
            if domain == parsed:
                exact.append(idx)
                continue
            if (isinstance(domain, sp.Interval) and isinstance(parsed, sp.Interval)
                    and _endpoint_equal(domain.start, parsed.start)
                    and _endpoint_equal(domain.end, parsed.end)):
                near.append(idx)
        except Exception:
            continue
    if len(exact) == 1:
        return chr(65 + exact[0])
    if not exact and len(near) == 1:
        return chr(65 + near[0])
    return None


def _fmt(expr):
    return str(expr)


def _fmt_interval(value):
    """把 sympy 区间写成试卷常用形式：[-2, 2]、(-∞, 1)。"""
    if isinstance(value, sp.Interval):
        left = "[" if not value.left_open else "("
        right = "]" if not value.right_open else ")"
        return f"{left}{_fmt(value.start)}, {_fmt(value.end)}{right}"
    if isinstance(value, sp.Union):
        return " ∪ ".join(_fmt_interval(a) for a in value.args)
    return _fmt(value)


def _absorb_logs(expr):
    """把不定积分的 log(...) 写成 log(Abs(...))，覆盖实数域上的绝对值口径。"""
    if expr is None:
        return None
    try:
        if isinstance(expr, sp.log):
            return sp.log(sp.Abs(expr.args[0]))
        if expr.args:
            return expr.func(*[_absorb_logs(a) for a in expr.args])
    except Exception:
        return expr
    return expr


def _parse_expr(text):
    try:
        return parse_formula(text)
    except Exception:
        return None


def _case_branches(text):
    m = re.search(r"\\begin\{cases\}(.*?)\\end\{cases\}", text, re.S)
    if not m:
        return []
    out = []
    for part in re.split(r"\\\\", m.group(1)):
        part = part.strip().strip(";").replace("&", " ").strip()
        if not part:
            continue
        mm = re.match(r"(.+?)\s*,\s*(x\s*(?:>=|>|<=|<)\s*.+)$", part)
        if not mm:
            continue
        expr = _parse_expr(mm.group(1))
        if expr is None:
            continue
        cm = re.match(r"x\s*(>=|>|<=|<)\s*(.+)$", mm.group(2).strip())
        if not cm:
            continue
        out.append((expr, cm.group(1), _parse_expr(cm.group(2))))
    return out


def _limit_side(expr, x, point, direction):
    try:
        return sp.limit(expr, x, point, dir=direction)
    except Exception:
        return None


def _is_infinite_value(value):
    if value is None:
        return False
    try:
        return value in (sp.oo, -sp.oo, sp.zoo) or bool(value.has(sp.oo, -sp.oo, sp.zoo))
    except Exception:
        return False


def _discontinuity_type(left, right, defined_at_point):
    if left is None or right is None:
        return None
    if _is_infinite_value(left) or _is_infinite_value(right):
        return "无穷"
    if bool(getattr(left, "is_finite", False)) and bool(getattr(right, "is_finite", False)):
        try:
            if sp.simplify(left - right) == 0:
                return "可去" if not defined_at_point else None
            return "跳跃"
        except Exception:
            return None
    return "震荡"


def _option_keyword_letter(options, keyword):
    hits = [chr(65 + i) for i, opt in enumerate(options) if keyword in str(opt)]
    return hits[0] if len(hits) == 1 else None


def _solve_domain(stem, options):
    m = re.search(r"函数\s*(?:y\s*=\s*)?(.+?)\s*(?:的连续区间|的定义域)", stem)
    if not m:
        return None
    expr = _parse_expr(m.group(1))
    if expr is None:
        return None
    x = sp.Symbol("x")
    try:
        domain = sp.calculus.util.continuous_domain(expr, x, sp.S.Reals)
    except Exception:
        return None
    if options:
        letter = _match_interval(domain, options)
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    return {"ok": True, "answer": _fmt_interval(domain), "reason": "ok"}


def _solve_sequence_limit(stem, options):
    if "数列" not in stem or "\\lim" in stem:
        return None
    m = re.search(r"数列\s*(.+?)\s*的极限", stem)
    if not m:
        return None
    expr = _parse_expr(m.group(1))
    if expr is None:
        return None
    n = sp.Symbol("n")
    try:
        value = sp.limit(expr, n, sp.oo)
    except Exception:
        return None
    if value is sp.nan or value.has(sp.zoo):
        return None
    try:
        value = sp.simplify(value)
    except Exception:
        return None
    if options:
        letter = _match_choice(value, options)
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    return {"ok": True, "answer": _fmt(value), "reason": "ok"}


def _solve_discontinuity(stem, options):
    if "间断点" not in stem and not any("间断点" in str(o) for o in (options or [])):
        return None
    pm = re.search(r"x\s*=\s*([+-]?\d+(?:\.\d+)?)\s*是函数", stem)
    if not pm:
        return None
    x = sp.Symbol("x")
    try:
        point = sp.Rational(pm.group(1))
    except Exception:
        return None
    branches = _case_branches(stem)
    if branches:
        sides = {}
        for expr, op, boundary in branches:
            try:
                if boundary is None or sp.simplify(boundary - point) != 0:
                    continue
            except Exception:
                continue
            direction = "-" if op in ("<", "<=") else "+"
            sides[direction] = _limit_side(expr, x, point, direction)
        left, right = sides.get("-"), sides.get("+")
        defined = False
    else:
        fm = re.search(r"设\s*f\s*\(\s*x\s*\)\s*=\s*(.+?)\s*[，,]\s*则", stem)
        if not fm:
            return None
        expr = _parse_expr(fm.group(1))
        if expr is None:
            return None
        left = _limit_side(expr, x, point, "-")
        right = _limit_side(expr, x, point, "+")
        try:
            value = sp.simplify(expr.subs(x, point))
            defined = bool(getattr(value, "is_finite", False))
        except Exception:
            defined = False
    kind = _discontinuity_type(left, right, defined)
    if kind is None:
        return None
    if options:
        letter = _option_keyword_letter(options, kind)
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    return {"ok": True, "answer": kind, "reason": "ok"}


def _solve_derivative_limit(stem, options):
    if "\\lim" not in stem or "f'" not in stem:
        return None
    km = re.search(r"f'\s*\([^)]*\)\s*=\s*(-?\d+(?:\.\d+)?)", stem)
    lm = re.search(r"\\lim_\{[^{}]*h[^{}]*\}\s*(.+?)\s*(?:=|（|$)", stem)
    if not km or not lm:
        return None
    fm = re.search(r"\\frac\s*\{(.+?)\}\s*\{(.+?)\}", lm.group(1))
    if not fm:
        return None
    numerator, denominator = fm.group(1), fm.group(2)

    def h_coeff(text):
        h = re.search(r"([+-]?)\s*(\d*\.?\d*)\s*h(?![A-Za-z])", text)
        if not h:
            return 0
        number = h.group(2)
        value = float(number) if number not in ("", ".") else 1.0
        if "." in number:
            return sp.Rational(str(value))
        return sp.Integer(int(value)) * (-1 if h.group(1) == "-" else 1)

    args = re.findall(r"f\s*\(([^()]*)\)", numerator)
    if len(args) < 2:
        return None
    a, b = h_coeff(args[0]), h_coeff(args[1])
    den = h_coeff(denominator)
    if den == 0:
        return None
    try:
        value = sp.Rational(km.group(1)) * (a - b) / den
    except Exception:
        return None
    if options:
        letter = _match_choice(value, options)
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    return {"ok": True, "answer": _fmt(value), "reason": "ok"}


def _solve_real_roots(stem, options):
    if "实根" not in stem and not any("实根" in str(o) for o in (options or [])):
        return None
    order_m = re.search(r"f\s*('{1,3})\s*\(\s*x\s*\)\s*=\s*0", stem)
    if not order_m:
        return None
    fm = re.search(r"f\s*\(\s*x\s*\)\s*=\s*(.+?)\s*[，,]\s*则", stem)
    if not fm:
        return None
    expr = _parse_expr(fm.group(1))
    if expr is None:
        return None
    x = sp.Symbol("x")
    try:
        expr = sp.diff(expr, x, len(order_m.group(1)))
        poly = sp.Poly(sp.expand(expr), x)
        roots = poly.real_roots()
        count = len(set(roots))
    except Exception:
        return None
    word = {0: "无", 1: "一", 2: "两", 3: "三", 4: "四", 5: "五", 6: "六"}.get(count)
    if word is None:
        return None
    if options:
        letter = _option_keyword_letter(options, word + "个实根") or (
            _option_keyword_letter(options, word) if word == "无" else None
        )
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    return {"ok": True, "answer": str(count), "reason": "ok"}


def _solve_chain_rule(stem, options):
    if "f'(" not in stem:
        return None
    marker = re.search(r"\\frac\s*\{d\}\s*\{dx\}|d\s*/\s*dx", stem)
    if not marker:
        return None
    x = sp.Symbol("x")
    after = stem[marker.end():]
    fm = re.search(r"f\s*\(", after)
    if not fm:
        return None
    start = after.find("(", fm.start()) + 1
    depth = 1
    i = start
    while i < len(after) and depth:
        if after[i] == "(":
            depth += 1
        elif after[i] == ")":
            depth -= 1
        i += 1
    if depth:
        return None
    inner = _parse_expr(after[start:i - 1])
    if inner is None:
        return None
    try:
        derivative = sp.diff(inner, x)
    except Exception:
        return None
    answer = f"{_fmt(derivative)} * f'({_fmt(inner)})"
    if options:
        letter = _match_f_derivative_choice(derivative, inner, options)
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    return {"ok": True, "answer": answer, "reason": "ok"}


def _solve_differential(stem, options):
    if "df(x)" not in stem or "已知函数" not in stem:
        return None
    fm = re.search(r"f\s*\(\s*x\s*\)\s*=\s*(.+?)\s*[，,]\s*则", stem)
    if not fm:
        return None
    expr = _parse_expr(fm.group(1))
    if expr is None:
        return None
    x = sp.Symbol("x")
    try:
        value = sp.diff(expr, x)
    except Exception:
        return None
    if options:
        letter = _match_choice(value, options, strip_dx=True)
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    return {"ok": True, "answer": _fmt(value), "reason": "ok"}


def _solve_antiderivative_primitive(stem, options):
    if "一个原函数是" not in stem:
        return None
    m = re.search(r"一个原函数是\s*(.+?)\s*[，,]\s*则", stem)
    if not m:
        return None
    value = _parse_expr(m.group(1))
    if value is None:
        return None
    tail = stem[m.end():]
    # 问“则 f(x)=”要求导；问“则 ∫f(x)dx= / 原函数”才求原函数并带 +C。
    if re.search(r"∫|\\int|不定积分", tail):
        mode = "integral"
    elif re.search(r"f\s*\(", tail):
        mode = "derivative"
    else:
        return None
    x = sp.Symbol("x")
    if mode == "derivative":
        try:
            out = sp.simplify(sp.diff(value, x))
        except Exception:
            return None
        if options:
            letter = _match_choice(out, options, remove_c=False)
            if letter is None:
                return {"ok": False, "answer": None, "reason": "no_unique_option"}
            return {"ok": True, "answer": letter, "reason": "ok"}
        return {"ok": True, "answer": _fmt(out), "reason": "ok"}
    if options:
        letter = _match_choice(value, options, require_c=True)
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    return {"ok": True, "answer": _fmt(value) + " + C", "reason": "ok"}


def _solve_high_derivative(stem, options):
    if "\\lim" in stem:
        return None
    sym = re.search(r"f\s*\^\s*\{\s*\(n\)\s*\}\s*\(\s*([^)]+)\s*\)", stem)
    num = re.search(r"f\s*\^\s*\{\s*\((\d+)\)\s*\}\s*\(\s*([^)]+)\s*\)", stem)
    primes = re.search(r"f\s*('{1,4})\s*\(\s*([^)]+)\s*\)", stem)
    if not (sym or num or primes):
        return None
    fm = re.search(r"f\s*\(\s*x\s*\)\s*=\s*(.+?)\s*[，,]\s*则", stem)
    if not fm:
        return None
    expr = _parse_expr(fm.group(1))
    if expr is None:
        return None
    x = sp.Symbol("x")
    if sym:
        point_text = sym.group(1)
        if point_text.strip() != "0":
            return None
        try:
            if sp.simplify(expr - sp.exp(x)) != 0:
                return None
        except Exception:
            return None
        value = sp.Integer(1)
    else:
        point_text = num.group(2) if num else primes.group(2)
        if not re.fullmatch(r"\s*[+-]?\d+(?:\.\d+)?\s*", point_text):
            return None
        order = int(num.group(1)) if num else len(primes.group(1))
        try:
            point = sp.Rational(point_text.strip())
            value = sp.diff(expr, x, order).subs(x, point)
            value = sp.simplify(value)
        except Exception:
            return None
    if options:
        letter = _match_choice(value, options)
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    return {"ok": True, "answer": _fmt(value), "reason": "ok"}


def _solve_first_derivative(stem, options):
    if "一阶导数" not in stem:
        return None
    x = sp.Symbol("x")
    cased = re.search(r"\\begin\{cases\}(.*?)\\end\{cases\}", stem, re.S)
    if cased:
        body = cased.group(1).replace("&", " ").replace("\\\\", "，")
        stem = stem[:cased.start()] + " " + body + " " + stem[cased.end():]
    # 去掉参数方程后的定义域条件，避免把 (a>0)/(t>0) 吃进 y 表达式。
    stem = re.sub(r"[（(]\s*[A-Za-z]+\s*[<>]=?\s*-?\d+(?:\.\d+)?\s*[）)]", " ", stem)
    param = re.search(
        r"x\s*=\s*(.+?)\s*[，,]\s*y\s*=\s*(.+?)"
        r"(?=\s*(?:所|确定|的|函数|[，,。;]|$))", stem)
    if param:
        try:
            xexpr = _parse_expr(param.group(1))
            yexpr = _parse_expr(param.group(2))
            if xexpr is None or yexpr is None:
                return None
            syms = xexpr.free_symbols | yexpr.free_symbols
            if not syms:
                return None
            if len(syms) == 1:
                p = next(iter(syms))
            else:
                # 参数方程中常带常数参数（如 x=a cos t, y=a sin t）；优先把
                # 常见参数名当作求导变量，不能因为 a 也是符号就放弃。
                cand = [v for v in syms if v.name in ("t", "θ", "theta", "τ", "s", "u")]
                if len(cand) != 1:
                    return None
                p = cand[0]
            dx = sp.diff(xexpr, p)
            if sp.simplify(dx) == 0:
                return None
            value = sp.simplify(sp.diff(yexpr, p) / dx)
            if value.has(sp.nan, sp.zoo, sp.oo, -sp.oo):
                return None
        except Exception:
            return None
        if options:
            letter = _match_choice(value, options)
            if letter is None:
                return {"ok": False, "answer": None, "reason": "no_unique_option"}
            return {"ok": True, "answer": letter, "reason": "ok"}
        return {"ok": True, "answer": _fmt(value), "reason": "ok"}
    cleaned = re.sub(r"\s*[（(]\s*x\s*[<>][^（）()]*[）)]\s*$", "", stem)
    ym = re.search(r"y\s*=\s*(.+?)(?=\s*[，,]\s*求|\s*求一阶导数|\s*。|$)", cleaned)
    if not ym:
        return None
    expr = _parse_expr(ym.group(1))
    if expr is None:
        return None
    try:
        value = sp.simplify(sp.diff(expr, x))
    except Exception:
        return None
    if options:
        letter = _match_choice(value, options)
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    return {"ok": True, "answer": _fmt(value), "reason": "ok"}


def _solve_tangent(stem, options):
    if "切线" not in stem and "法线" not in stem:
        return None
    m = re.search(r"曲线\s*(.+?)\s*在点\s*\(\s*(.+?)\s*,\s*(.+?)\s*\)", stem)
    if not m:
        return None
    curve_text, x_text, y_text = m.group(1), m.group(2), m.group(3)
    if "=" not in curve_text:
        return None
    left_text, right_text = curve_text.split("=", 1)
    left, right = _parse_expr(left_text), _parse_expr(right_text)
    x0, y0 = _parse_expr(x_text), _parse_expr(y_text)
    if left is None or right is None or x0 is None or y0 is None:
        return None
    x, y = sp.Symbol("x"), sp.Symbol("y")
    expr = left - right
    try:
        if sp.simplify(expr.subs({x: x0, y: y0})) != 0:
            return None
        fx, fy = sp.diff(expr, x), sp.diff(expr, y)
        denominator = fy.subs({x: x0, y: y0})
        if sp.simplify(denominator) == 0:
            return None
        slope = sp.simplify(-fx.subs({x: x0, y: y0}) / denominator)
        line = sp.simplify(y0 + slope * (x - x0))
        normal_slope = sp.simplify(-1 / slope) if sp.simplify(slope) != 0 else None
        normal_line = (sp.simplify(y0 + normal_slope * (x - x0))
                       if normal_slope is not None else None)
    except Exception:
        return None
    is_normal = "法线" in stem
    if "斜率" in stem:
        value = normal_slope if is_normal else slope
        if value is None:
            return None
        mode = "slope"
    elif "方程" in stem or "切线" in stem or "法线" in stem:
        value = normal_line if is_normal else line
        if value is None:
            return None
        mode = "equation"
    else:
        return None
    if options:
        if mode == "equation":
            opts = [re.sub(r"^\s*y\s*=\s*", "", str(o)) for o in options]
        else:
            opts = options
        letter = _match_choice(value, opts)
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    if mode == "slope":
        return {"ok": True, "answer": _fmt(value), "reason": "ok"}
    return {"ok": True, "answer": "y = " + _fmt(value), "reason": "ok"}


def _integrate(expr):
    if expr is None:
        return None
    x = sp.Symbol("x")
    try:
        value = sp.integrate(expr, x)
        if value.has(sp.Integral) or value.has(sp.Piecewise):
            return None
        return sp.simplify(value)
    except Exception:
        return None


def _solve_reverse_differential(stem, options):
    if "dx = d" not in stem and not re.search(r"d\s*x\s*=\s*d", stem):
        return None
    m = re.search(r"[：:]\s*(.+?)\s*d\s*x\s*=\s*d\s*_+", stem)
    if not m:
        return None
    expr = _parse_expr(m.group(1))
    value = _integrate(expr)
    if value is None:
        return None
    value = _absorb_logs(value)
    if options:
        letter = _match_choice(value, options)
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    return {"ok": True, "answer": _fmt(value), "reason": "ok"}


def _solve_integral_of_f(stem, options):
    m = re.search(
        r"(?:\\int|∫)\s*f\s*\(\s*x\s*\)\s*(?:\\mathrm\s*\{\s*d\s*\})?\s*d\s*x\s*=\s*"
        r"(.+?)\s*[，,]\s*则\s*f\s*\(\s*x\s*\)\s*=", stem)
    if not m:
        return None
    rhs = re.sub(r"\s*\+\s*C\s*$", "", m.group(1).strip())
    expr = _parse_expr(rhs)
    if expr is None:
        return None
    x = sp.Symbol("x")
    try:
        value = sp.simplify(sp.diff(expr, x))
    except Exception:
        return None
    if options:
        letter = _match_choice(value, options)
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    return {"ok": True, "answer": _fmt(value), "reason": "ok"}


def _solve_indefinite(stem, options):
    # 定积分/带上下限的积分不得走不定积分分支，更不能输出 +C。
    if (re.search(r"(?<!不)定积分", stem) or "区间" in stem or "上限" in stem or "下限" in stem
            or re.search(r"∫\s*_", stem)
            or re.search(r"(?:∫|\\int)\s*[\[（(]\s*-?[\d./]+\s*[,，]\s*-?[\d./]+\s*[\]）)]", stem)
            or re.search(r"在\s*[\[（(].+?[\]）)]\s*上", stem)):
        return None
    m = re.search(r"(?:\\int|∫)\s*(.+?)\s*(?:\\,)?d\s*x", stem)
    if not m:
        return None
    expr = _parse_expr(m.group(1))
    value = _integrate(expr)
    if value is None:
        return None
    value = _absorb_logs(value)
    if options:
        letter = _match_choice(value, options, require_c=True)
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    return {"ok": True, "answer": _fmt(value) + " + C", "reason": "ok"}


def solve_local(stem, options=None, content=None):
    """在 worker 内解析+求解。返回 ``{ok, answer, reason}``，不抛异常。"""
    if not _ensure_ready():
        return {"ok": False, "answer": None, "reason": "sympy_missing"}
    options = [str(o) for o in (options or [])]
    text = _stem_of(stem, content)
    if not text or len(text) > MAX_TEXT_LEN:
        return {"ok": False, "answer": None, "reason": "not_math"}
    if "证明" in text:
        return {"ok": False, "answer": None, "reason": "not_math"}
    handlers = (
        _solve_sequence_limit,
        _solve_derivative_limit,
        _solve_high_derivative,
        _solve_domain,
        _solve_discontinuity,
        _solve_real_roots,
        _solve_chain_rule,
        _solve_antiderivative_primitive,
        _solve_integral_of_f,
        _solve_reverse_differential,
        _solve_differential,
        _solve_tangent,
        _solve_first_derivative,
        _solve_indefinite,
    )
    for handler in handlers:
        try:
            result = handler(text, options)
        except Exception:
            result = None
        if result is not None:
            return result
    return {"ok": False, "answer": None, "reason": "not_math"}


class _WorkerSlot:
    __slots__ = ("proc", "ready", "dead", "q", "unavailable", "reader")

    def __init__(self, proc):
        self.proc = proc
        self.ready = threading.Event()
        self.dead = threading.Event()
        self.q = queue.Queue()
        self.unavailable = None
        self.reader = None


class _WorkerPool:
    """常驻单 worker；sympy 只导入一次；硬超时 kill 并后台重建。"""

    def __init__(self, command=None):
        self._command = list(command) if command is not None else None
        self._slot = None
        self._start_lock = threading.Lock()
        self._service_lock = threading.Lock()
        self._closing = False
        self._disabled = None

    def _cmd(self):
        return self._command or [sys.executable, os.path.abspath(__file__), WORKER_FLAG]

    def _kill(self, slot):
        if slot is None:
            return
        proc = slot.proc
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.5)
        except Exception:
            pass
        for stream in (proc.stdin, proc.stdout):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass
        slot.dead.set()

    def _spawn_locked(self):
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        kwargs = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "env": env,
            "bufsize": 0,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(self._cmd(), **kwargs)
        except Exception:
            return None
        slot = _WorkerSlot(proc)
        slot.reader = threading.Thread(target=self._reader_loop, args=(slot,),
                                       name="ocs-review-reader", daemon=True)
        slot.reader.start()
        return slot

    def _reader_loop(self, slot):
        try:
            for raw in slot.proc.stdout:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    data = json.loads(raw.decode("utf-8", "replace"))
                except Exception:
                    continue
                if not isinstance(data, dict):
                    continue
                if data.get("ready") is True:
                    slot.ready.set()
                    continue
                if data.get("ready") is False:
                    slot.unavailable = str(data.get("reason") or "sympy_missing")
                    if slot.unavailable == "sympy_missing":
                        with self._start_lock:
                            self._disabled = "sympy_missing"
                    slot.ready.set()
                    continue
                slot.q.put(data)
        except Exception:
            pass
        finally:
            slot.dead.set()
            if not slot.ready.is_set():
                slot.unavailable = slot.unavailable or "worker_exited"
                slot.ready.set()
            slot.q.put({"__dead": True})

    def ensure_started(self):
        with self._start_lock:
            if self._closing or self._disabled:
                return None
            slot = self._slot
            if slot is not None and not slot.dead.is_set() and slot.proc.poll() is None:
                return slot
            if slot is not None:
                self._slot = None
                self._kill(slot)
            slot = self._spawn_locked()
            self._slot = slot
            return slot

    def warmup(self, timeout=5.0):
        slot = self.ensure_started()
        if slot is None or slot.unavailable:
            return False
        if not slot.ready.wait(max(0.0, float(timeout))):
            return False
        return not slot.unavailable and slot.proc.poll() is None

    def _invalidate(self, slot, restart=True):
        with self._start_lock:
            if self._slot is slot:
                self._slot = None
        self._kill(slot)
        if restart and not self._closing and not self._disabled:
            threading.Thread(target=self.ensure_started, daemon=True,
                             name="ocs-review-restart").start()

    def close(self):
        with self._start_lock:
            self._closing = True
            slot = self._slot
            self._slot = None
        self._kill(slot)

    def request(self, payload, timeout):
        started = time.perf_counter()
        deadline = started + timeout
        slot = self.ensure_started()
        if self._disabled:
            return {"ok": False, "answer": None, "reason": self._disabled}
        if slot is None:
            return {"ok": False, "answer": None, "reason": "worker_error"}
        if slot.unavailable:
            return {"ok": False, "answer": None, "reason": slot.unavailable}
        remaining = max(0.0, deadline - time.perf_counter())
        if not slot.ready.wait(min(_READY_WAIT, remaining)):
            return {"ok": False, "answer": None, "reason": "warming"}
        if slot.unavailable:
            return {"ok": False, "answer": None, "reason": slot.unavailable}
        if slot.dead.is_set() or slot.proc.poll() is not None or self._slot is not slot:
            return {"ok": False, "answer": None, "reason": "not_ready"}
        lock_wait = min(_LOCK_WAIT, max(0.0, deadline - time.perf_counter()))
        if lock_wait <= 0:
            return {"ok": False, "answer": None, "reason": "timeout"}
        if not self._service_lock.acquire(timeout=lock_wait):
            return {"ok": False, "answer": None, "reason": "busy"}
        try:
            if slot.dead.is_set() or slot.proc.poll() is not None or self._slot is not slot:
                return {"ok": False, "answer": None, "reason": "not_ready"}
            line = json.dumps(payload, ensure_ascii=False) + "\n"
            try:
                slot.proc.stdin.write(line.encode("utf-8"))
                slot.proc.stdin.flush()
            except Exception:
                self._invalidate(slot, restart=True)
                return {"ok": False, "answer": None, "reason": "worker_error"}
            while True:
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    self._invalidate(slot, restart=True)
                    return {"ok": False, "answer": None, "reason": "timeout"}
                try:
                    data = slot.q.get(timeout=remaining)
                except queue.Empty:
                    self._invalidate(slot, restart=True)
                    return {"ok": False, "answer": None, "reason": "timeout"}
                if isinstance(data, dict) and data.get("__dead"):
                    self._invalidate(slot, restart=True)
                    return {"ok": False, "answer": None, "reason": "worker_error"}
                if not isinstance(data, dict):
                    continue
                data.setdefault("answer", None)
                data.setdefault("reason", "ok")
                data["ok"] = bool(data.get("ok"))
                return data
        finally:
            self._service_lock.release()


_POOL = _WorkerPool()
atexit.register(_POOL.close)
if __name__ != "__main__" and not os.environ.get("OCS_REVIEW_MATH_NO_PREWARM"):
    try:
        _POOL.ensure_started()
    except Exception:
        pass


def warmup(timeout=5.0):
    """等待常驻 worker 就绪（测试/预热脚本用）。"""
    return _POOL.warmup(timeout)


def solve_review(stem, options=None, content=None, timeout=DEFAULT_TIMEOUT):
    """安全入口：候选正则筛选 + 常驻 worker 硬超时；返回 {ok, answer, reason, elapsed_ms}。"""
    started = time.perf_counter()
    options = [str(o) for o in (options or [])]
    text = str(stem or "")
    content_text = str(content if content is not None else stem or "")
    if len(content_text) > MAX_TEXT_LEN or not _RETRYABLE.search(content_text):
        return {"ok": False, "answer": None, "reason": "not_math",
                "elapsed_ms": int((time.perf_counter() - started) * 1000)}
    try:
        budget = min(max(float(timeout), 0.05), MAX_TIMEOUT)
    except (TypeError, ValueError):
        budget = DEFAULT_TIMEOUT
    payload = {"stem": text, "options": options, "content": content_text}
    result = _POOL.request(payload, budget)
    result["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
    return result


def _worker_main():
    out = sys.stdout.buffer
    if not _ensure_ready():
        out.write((json.dumps({"ready": False, "reason": "sympy_missing"}) + "\n").encode("utf-8"))
        out.flush()
        return
    out.write((json.dumps({"ready": True}) + "\n").encode("utf-8"))
    out.flush()
    for raw in sys.stdin.buffer:
        raw = raw.strip()
        if not raw:
            continue
        try:
            payload = json.loads(raw.decode("utf-8"))
            result = solve_local(payload.get("stem", ""), payload.get("options"),
                                 payload.get("content"))
        except Exception:
            result = {"ok": False, "answer": None, "reason": "worker_internal_error"}
        try:
            out.write((json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8"))
            out.flush()
        except Exception:
            break


__all__ = ["DEFAULT_TIMEOUT", "solve_local", "solve_review", "warmup"]

if __name__ == "__main__":
    if WORKER_FLAG in sys.argv:
        _worker_main()
