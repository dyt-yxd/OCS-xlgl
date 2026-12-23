# -*- coding: utf-8 -*-
"""第八轮大学数学确定性计算层。

本模块只在 limit_extra 的常驻 sympy worker 子进程里调用，入口 ``compute(q)``；
返回 ``{"ok": True, "value": ...}`` 或 ``{"ok": False, "value": None}``。
不新起 sympy，不 eval/exec；所有无法唯一确定的结果返回 False，由调用方回退模型。
"""
import re


def _sp():
    import sympy as _sp
    return _sp


def _norm(s):
    s = str(s or "")
    repl = {
        "−": "-", "–": "-", "—": "-", "×": "*", "·": "*", "÷": "/",
        "（": "(", "）": ")", "，": ",", "：": ":", "；": ";",
        "≤": "<=", "≥": ">=", "＜": "<", "＞": ">", "π": "pi",
        "∞": "∞", "′": "'", "’": "'", "＇": "'", "²": "^2", "³": "^3",
    }
    for a, b in repl.items():
        s = s.replace(a, b)
    s = s.replace("√(", "sqrt(")
    s = re.sub(r"√\s*([A-Za-z0-9]+)", r"sqrt(\1)", s)
    s = s.replace("√", "sqrt")
    return s


def _convert_sqrt(s):
    """把裸 sqrt(...) 转成 parser 支持的 \\sqrt{...}。"""
    out = []
    i = 0
    n = len(s)
    while i < n:
        if s.startswith("sqrt(", i):
            j = i + 5
            depth = 1
            k = j
            while k < n and depth:
                if s[k] == "(":
                    depth += 1
                elif s[k] == ")":
                    depth -= 1
                k += 1
            if depth:
                out.append(s[i:])
                break
            inner = _convert_sqrt(s[j:k - 1])
            out.append("\\sqrt{" + inner + "}")
            i = k
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def _parse(text):
    from limit_extra import parse_formula
    s = _norm(text)
    s = s.replace("**", "^")
    s = _convert_sqrt(s)
    s = re.sub(r"(?<![A-Za-z])oo(?![A-Za-z])", "∞", s)
    if not s.strip():
        return None
    return parse_formula(s)


def _wrap(inner):
    inner = inner.strip()
    if re.fullmatch(r"[A-Za-z0-9]+", inner) or re.fullmatch(r"[0-9]+/[0-9]+", inner):
        return inner
    return "(" + inner + ")"


def _rewrite_call(s, name, fn):
    """把 name(inner) 逐层替换成 fn(inner)，括号可嵌套。"""
    start = 0
    while True:
        m = re.search(r"(?<![A-Za-z])" + re.escape(name) + r"\s*\(", s[start:])
        if not m:
            return s
        i = start + m.start()
        open_i = s.find("(", i)
        depth = 1
        j = open_i + 1
        while j < len(s) and depth:
            if s[j] == "(":
                depth += 1
            elif s[j] == ")":
                depth -= 1
            j += 1
        if depth:
            return s
        inner = s[open_i + 1:j - 1]
        s = s[:i] + fn(inner) + s[j:]
        start = i


def _fmt(e, expand=False):
    sp = _sp()
    try:
        e = sp.expand(e) if expand else sp.simplify(e)
    except Exception:
        return None
    if e is None:
        return None
    s = sp.sstr(e)
    s = s.replace("**", "^")
    s = _rewrite_call(s, "exp", lambda a: "e^" + _wrap(a))
    s = _rewrite_call(s, "log", lambda a: "ln" + ("" if re.fullmatch(r"[0-9]+", a.strip()) else " ") + _wrap(a))
    s = _rewrite_call(s, "sqrt", lambda a: "√" + ("" if re.fullmatch(r"[A-Za-z0-9]+", a.strip()) else "(") + a.strip() + ("" if re.fullmatch(r"[A-Za-z0-9]+", a.strip()) else ")"))
    s = _rewrite_call(s, "Abs", lambda a: "|" + a.strip() + "|")
    s = s.replace("pi", "π").replace("E", "e").replace("oo", "∞")
    s = s.replace("atan(", "arctan(").replace("asin(", "arcsin(")
    s = s.replace("acos(", "arccos(").replace("acot(", "arccot(")
    s = s.replace("*", "")
    s = re.sub(r"(?<=[0-9A-Za-z)])(?=(?:sin|cos|tan|cot|sec|csc|arcsin|arccos|arctan|arccot|ln)\b)", " ", s)
    s = (s.replace("arc tan", "arctan").replace("arc sin", "arcsin")
          .replace("arc cos", "arccos").replace("arc cot", "arccot"))
    s = re.sub(r"\b(sin|cos|tan|cot|sec|csc|arcsin|arccos|arctan|arccot)\s*\(\s*([A-Za-zπ])\s*\)", r"\1 \2", s)
    s = re.sub(r"\bln\s*\(\s*([0-9]+)\s*\)", r"ln\1", s)
    s = re.sub(r"\bln\s*\(\s*([A-Za-zπ])\s*\)", r"ln \1", s)
    s = s.replace("+-", "-")
    # 常见规范化：-1 + e / -1 + π/2 → e - 1 / π/2 - 1（保留“1-e”这类负号项顺序）
    m = re.match(r"^-(\d+(?:\.\d+)?)\s*\+\s*(.+)$", s)
    if m:
        s = m.group(2).strip() + "-" + m.group(1)
    return s


def _series_text(e, var, order):
    sp = _sp()
    p = sp.Poly(sp.expand(e), var)
    terms = sorted(p.terms(), key=lambda t: t[0][0])
    parts = []
    for monom, coeff in terms:
        deg = int(monom[0])
        if coeff == 0:
            continue
        term = coeff * var ** deg
        parts.append(_fmt(term))
    if not parts:
        return "0"
    out = parts[0]
    for p in parts[1:]:
        if p.startswith("-"):
            out += p
        else:
            out += "+" + p
    return out


def _truth(res):
    sp = _sp()
    if res is True or res is sp.true:
        return True
    if res is False or res is sp.false:
        return False
    return None


def _out(e, expand=False):
    sp = _sp()
    if e is None:
        return None
    try:
        if e is sp.nan or e is sp.zoo:
            return None
        if e.has(sp.nan, sp.zoo, sp.oo, -sp.oo, sp.I, -sp.I):
            return None
        if e.has(sp.AccumBounds):
            return None
        if e.has(sp.Integral, sp.Derivative, sp.Sum):
            return None
        if e.has(sp.Piecewise):
            return None
        # 非初等/特殊函数解（erfi、Ei、Si、LambertW 等）不算“精确初等答案”
        allowed = {
            "sin", "cos", "tan", "cot", "sec", "csc", "asin", "acos", "atan", "acot",
            "sinh", "cosh", "tanh", "coth", "sech", "csch", "asinh", "acosh", "atanh",
            "exp", "log", "Abs", "sqrt", "sign", "Min", "Max",
        }
        try:
            for fn in e.atoms(sp.Function):
                if type(fn).__name__ not in allowed:
                    return None
        except Exception:
            return None
        if not expand:
            e = sp.simplify(e)
    except Exception:
        return None
    if e.is_Integer:
        return int(e)
    if e.is_Rational:
        p, q = int(e.p), int(e.q)
        if q == 1:
            return p
        den = q
        for prime in (2, 5):
            while den % prime == 0:
                den //= prime
        if den == 1:
            return float(p) / q
        return {"__frac__": [p, q]}
    if e.is_Float:
        return float(e)
    return _fmt(e, expand=expand)


def _leading_factor(prefix):
    """取表达式前导纯数字系数（如 2∫、求2∂），无系数返回 1；看不清返回 None。"""
    p = (prefix or "").strip()
    p = re.sub(r"(?:求|计算|试求|则)\s*$", "", p).strip()
    p = re.sub(r"[*×]\s*$", "", p).strip()
    # 允许“2计算二重积分”“2倍…”这类数字在整段前缀最前面的写法
    m = re.match(r"\s*([+-]?\d+(?:\.\d+)?)\s*(?:倍(?:的)?)?\s*[^\d]*$", p)
    if m:
        return _parse(m.group(1))
    m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*$", p)
    if not m:
        return 1
    before = p[:m.start()]
    if before and not re.search(r"(?:^|\s|求|计算|试求|则|[:：])\s*$", before):
        return None
    return _parse(m.group(1))


def _suffix_factor(text):
    """取紧跟表达式的 *n、/n 或“的n倍”，返回 (系数, 剩余文本)。"""
    t = (text or "").lstrip()
    m = re.match(r"的\s*([+-]?\d+(?:\.\d+)?)\s*倍", t)
    if m:
        return _parse(m.group(1)), t[m.end():]
    m = re.match(r"[*×]\s*([+-]?\d+(?:\.\d+)?)", t)
    if m:
        return _parse(m.group(1)), t[m.end():]
    m = re.match(r"/\s*([+-]?\d+(?:\.\d+)?)", t)
    if m:
        v = _parse(m.group(1))
        if v is None or v == 0:
            return None, text
        return 1 / v, t[m.end():]
    return 1, text


def _leading_factor_or_none(prefix):
    v = _leading_factor(prefix)
    return v


def _trailing_factor(text):
    """取全句末尾的“的n倍”系数（应用题的“面积的2倍”）。"""
    m = re.search(r"的\s*([+-]?\d+(?:\.\d+)?)\s*倍\s*$", text or "")
    if m:
        return _parse(m.group(1)), text[:m.start()]
    return 1, text


def _parse_limit_target(text):
    s = _norm(text).strip()
    direction = "both"
    # 兼容 LaTeX 的 0^{+} / 0^{+}/ 0^- 写法
    m = re.search(r"\^\s*\{\s*([+-])\s*\}\s*$", s)
    if m:
        direction = m.group(1)
        s = s[:m.start()].strip()
    else:
        m = re.search(r"\^\s*([+-])\s*$", s)
        if m:
            direction = m.group(1)
            s = s[:m.start()].strip()
    if (s.endswith("+") or s.endswith("-")) and direction == "both":
        direction = s[-1]
        s = s[:-1].strip()
    if s in ("∞", "+∞", "oo", "+oo"):
        return _sp().oo, direction
    if s in ("-∞", "-oo"):
        return -_sp().oo, direction
    val = _parse(s)
    if val is None:
        return None
    return val, direction


LIM_RE = re.compile(
    r"lim\s*(?:\(\s*([A-Za-z])\s*(?:→|->|to)\s*([^()]+?)\s*\)|"
    r"_\s*\{\s*([A-Za-z])\s*(?:→|->|to)\s*([^{}]+?)\s*\}|"
    r"_\s*([A-Za-z])\s*(?:→|->|to)\s*([^\s]+))\s*(.*)$"
)


def _solve_limit(s):
    if "lim" not in s:
        return None
    m = LIM_RE.search(s)
    if not m:
        return None
    var_name = m.group(1) or m.group(3) or m.group(5)
    target_text = m.group(2) or m.group(4) or m.group(6)
    rest = (m.group(7) or "").strip()
    expr_text = rest
    expr_text = re.split(r"(?:等于|的值为|的值是|值是多少|是多少|结果是|结果是多少|的极限|[\?？=])", expr_text, 1)[0].strip()
    if not expr_text:
        return None
    var = _sp().Symbol(var_name)
    expr = _parse(expr_text)
    if expr is None:
        return None
    target = _parse_limit_target(target_text)
    if target is None:
        return None
    target_value, direction = target
    try:
        if direction == "both":
            # 有限点双边极限：分别算左右，避免 sympy 默认方向把 |x|/x 误给 1
            if target_value.is_finite:
                lv = _sp().limit(expr, var, target_value, "-")
                rv = _sp().limit(expr, var, target_value, "+")
                res_l, res_r = _out(lv), _out(rv)
                if res_l is None or res_r is None:
                    return None
                if res_l != res_r:
                    return None
                val = lv
            else:
                val = _sp().limit(expr, var, target_value)
        else:
            val = _sp().limit(expr, var, target_value, direction)
    except Exception:
        return None
    out = _out(val)
    if out is None:
        return None
    return {"ok": True, "value": out}


def _extract_after_eq(s, name):
    m = re.search(name + r"\s*=\s*(.+?)(?=\s*(?:求|在|当|的|，|,|。|;|$))", s)
    return m.group(1).strip() if m else None


def _point_value(expr, var, point):
    sp = _sp()
    try:
        val = sp.simplify(expr.subs(var, point))
    except Exception:
        return None
    return _out(val)


_CN_DIGIT = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


def _cn_order(text):
    """把“一/二/三/十/十二/二十”等中文数字转成整数；无法解析返回 None。"""
    if not text:
        return None
    if text in _CN_DIGIT:
        return _CN_DIGIT[text]
    if "十" in text:
        left, _, right = text.partition("十")
        tens = _CN_DIGIT.get(left, 1) if left else 1
        ones = _CN_DIGIT.get(right, 0) if right else 0
        if left and left not in _CN_DIGIT:
            return None
        if right and right not in _CN_DIGIT:
            return None
        return tens * 10 + ones
    return None


def _derivative_order(s):
    """解析“二阶/三阶/四阶”“2 阶/3 阶/4 阶”及 f'''' 等写法。"""
    # 阿拉伯数字阶数优先；支持 1~20 阶，范围外不猜。
    m = re.search(r"(\d+)\s*阶", s)
    if m:
        n = int(m.group(1))
        return n if 1 <= n <= 20 else None
    # 中文数字阶数，至少覆盖一~九、十、十二等；无法解析返回 None。
    m = re.search(r"([一二三四五六七八九十]{1,3})\s*阶", s)
    if m:
        n = _cn_order(m.group(1))
        return n if n and 1 <= n <= 20 else None
    # f'''' / y''' 等撇号写法。
    m = re.search(r"(?:f|y)\s*('+)", s)
    if m:
        n = len(m.group(1))
        return n if 1 <= n <= 20 else None
    # d^n y / dx^n（Leibniz 写法），含 d²y/dx² 归一化后的形式。
    m = re.search(r"d\s*\^?\s*(\d+)\s*y\s*/\s*d\s*x", s)
    if m:
        n = int(m.group(1))
        return n if 1 <= n <= 20 else None
    m = re.search(r"d\s*([²³])\s*y", s)
    if m:
        n = {"²": 2, "³": 3}[m.group(1)]
        return n
    # 显式出现未知字母阶数（如“n 阶”），无法求值，交给上层回退。
    if re.search(r"([A-Za-z])\s*阶", s):
        return None
    return 1


def _solve_derivative(s):
    # 概念选择题（如“f'(x0)=0 且 f''(x0)<0 是极值的什么条件 ( )”）不是求导计算题，
    # 不能把其中的 f'(x0) 当表达式求值，交回 uni_engine 的选项规则。
    if re.search(r"\(\s*\)\s*[。.]?\s*$", s) and ("极值" in s or "条件" in s):
        return None
    if not re.search(r"导数|求导|d\s*(?:\^?\s*\d+\s*)?y\s*/\s*d\s*x|f\s*'+|y\s*'+", s):
        return None
    sp = _sp()
    # 参数方程
    if ("参数方程" in s or (re.search(r"\bx\s*=", s) and re.search(r"\by\s*=", s) and re.search(r"\bt\b|θ", s))) and \
            (re.search(r"d\s*(?:\^?\s*\d+\s*)?y\s*/\s*d\s*x", s) or "导数" in s or "二阶" in s):
        xm = re.search(r"x\s*=\s*(.+?)(?=\s*(?:,|，|;|；|求|$))", s)
        ym = re.search(r"y\s*=\s*(.+?)(?=\s*(?:,|，|;|；|求|$))", s)
        if xm and ym:
            tv = "θ" if "θ" in s else "t"
            t = sp.Symbol(tv)
            xexpr = _parse(xm.group(1))
            yexpr = _parse(ym.group(1))
            if xexpr is not None and yexpr is not None:
                dx = sp.diff(xexpr, t)
                dy = sp.diff(yexpr, t)
                if dx != 0:
                    first = sp.simplify(dy / dx)
                    order = _derivative_order(s)
                    if order is None:
                        return None
                    if order > 1:
                        # 参数方程的高阶导数按 (d/dt)/dx 递推。
                        out_expr = first
                        for _ in range(order - 1):
                            out_expr = sp.simplify(sp.diff(out_expr, t) / dx)
                        out = _out(out_expr)
                    else:
                        out = _out(first)
                    if out is not None:
                        return {"ok": True, "value": out}
    # 隐函数 dy/dx（方程形式，非显式 y=f(x)）
    if re.search(r"dy\s*/\s*dx", s) and "=" in s and not re.search(r"\bf\s*\(\s*x\s*\)\s*=", s) and not re.search(r"(?:^|[，,\s])y\s*=\s*(?![^=]*=)", s):
        em = re.search(r"([^，,。;；]+?=[^，,。;；]+?)(?=\s*(?:，|,|。|;|；|求|$))", s)
        if em:
            left, right = em.group(1).split("=", 1)
            left = re.sub(r"^[^A-Za-z0-9]+", "", left)
            x, y = sp.Symbol("x"), sp.Symbol("y")
            L, R = _parse(left), _parse(right)
            if L is not None and R is not None:
                F = L - R
                fx, fy = sp.diff(F, x), sp.diff(F, y)
                if fy != 0:
                    out = _out(sp.simplify(-fx / fy))
                    if out is not None:
                        return {"ok": True, "value": out}
    # 显式函数
    expr_text = None
    m = re.search(r"f\s*\(\s*x\s*\)\s*=\s*(.+?)(?=\s*(?:求|在|当|的|，|,|。|;|$))", s)
    if m:
        expr_text = m.group(1).strip()
    else:
        m = re.search(r"(?:^|[，,\s])y\s*=\s*(.+?)(?=\s*(?:求|在|当|的|，|,|。|;|$))", s)
        if m:
            expr_text = m.group(1).strip()
    if not expr_text:
        return None
    x = sp.Symbol("x")
    expr = _parse(expr_text)
    if expr is None:
        return None
    order = _derivative_order(s)
    if order is None:
        return None
    try:
        d = sp.factor(sp.simplify(sp.diff(expr, x, order)))
    except Exception:
        return None
    # 具体点（f'(1/2)、在 x=... 处）
    pt = None
    pm = re.search(r"f\s*'+\s*\(\s*([^()]+?)\s*\)", s)
    if pm:
        cand = pm.group(1).strip()
        if cand != "x":
            pt = _parse(cand)
    if pt is None:
        pm = re.search(r"(?:在|当)\s*x\s*=\s*([^处时，,。;；]+)", s)
        if pm:
            pt = _parse(pm.group(1))
    if pt is not None:
        out = _point_value(d, x, pt)
    else:
        out = _out(d)
    if out is None:
        return None
    return {"ok": True, "value": out}


def _read_group(s, i):
    """从 i 读一个 {..} 或单 token，返回 (text, new_i)。"""
    n = len(s)
    while i < n and s[i].isspace():
        i += 1
    if i >= n:
        return None, i
    if s[i] == "{":
        depth = 1
        j = i + 1
        while j < n and depth:
            if s[j] == "{":
                depth += 1
            elif s[j] == "}":
                depth -= 1
            j += 1
        if depth:
            return None, i
        return s[i + 1:j - 1], j
    j = i
    depth = 0
    while j < n:
        c = s[j]
        if c in "([":
            depth += 1
        elif c in ")]":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and c in "^_":
            break
        elif depth == 0 and c.isspace():
            break
        j += 1
    return s[i:j].strip(), j


def _extract_bounds(s, pos):
    """pos 指向 ∫ 之后。返回 (lo_text, hi_text, body_start)。"""
    rest = s[pos:]
    m = re.match(r"\s*\[\s*([^,\]]+)\s*,\s*([^\]\)]+)\s*[\)\]]", rest)
    if m:
        return m.group(1).strip(), m.group(2).strip(), pos + m.end()
    m = re.match(r"\s*从\s*([^到]+?)\s*到\s*([^\s，,。]+)", rest)
    if m:
        return m.group(1).strip(), m.group(2).strip(), pos + m.end()
    m = re.match(r"\s*\(\s*([^→]+?)\s*→\s*([^)]+?)\s*\)", rest)
    if m:
        return m.group(1).strip(), m.group(2).strip(), pos + m.end()
    # _a^b / _{a}^{b} / _a^{b}
    j = pos
    while j < len(s) and s[j].isspace():
        j += 1
    if j < len(s) and s[j] == "_":
        lo, j = _read_group(s, j + 1)
        while j < len(s) and s[j].isspace():
            j += 1
        if j < len(s) and s[j] == "^":
            hi, j = _read_group(s, j + 1)
            if lo is not None and hi is not None:
                return lo.strip(), hi.strip(), j
    return None, None, pos


def _solve_dual_integral(s):
    sp = _sp()
    if s.count("∫") < 2 and "二重积分" not in s:
        return None
    fac_end, s = _trailing_factor(s)
    if fac_end is None or re.search(r"(?:平方|立方)\s*$", s):
        return None
    # ∫∫_D f dxdy，D:...
    m = re.search(r"∫∫(?:_?\s*\{?[A-Za-z]\}?)?\s*(.+?)\s*d\s*x\s*d\s*y", s)
    if m:
        fac = _leading_factor(s[:m.start()])
        tail = s[m.end():]
        fac2, tail = _suffix_factor(tail)
        if fac is None or fac2 is None or re.match(r"\s*(?:[+\-*/]|的)", tail):
            return None
        expr = _parse(m.group(1))
        if expr is None:
            return None
        region = tail
        # 去掉 D: / 区域
        region = re.sub(r"^[\s,，:：]*(?:D\s*[:：]?|区域\s*[:：]?)?", "", region)
        # 仅处理 x 外层、y 内层的明确区域
        mx = re.search(r"([^,;，；]+?)\s*<=\s*x\s*<=\s*([^,;，；]+?)(?=$|[,;，；])", region)
        my = re.search(r"([^,;，；]+?)\s*<=\s*y\s*<=\s*([^,;，；]+)", region)
        if not mx or not my:
            return None
        x = sp.Symbol("x")
        y = sp.Symbol("y")
        xlo, xhi = _parse(mx.group(1)), _parse(mx.group(2))
        ylo, yhi = _parse(my.group(1)), _parse(my.group(2))
        if None in (xlo, xhi, ylo, yhi):
            return None
        try:
            val = sp.integrate(expr, (y, ylo, yhi), (x, xlo, xhi)) * fac * fac2 * fac_end
        except Exception:
            return None
        out = _out(val)
        return {"ok": True, "value": out} if out is not None else None
    # ∫[a,b]∫[c,d] f dy dx
    m = re.search(r"∫\s*\[\s*([^,\]]+)\s*,\s*([^\]]+)\s*\]\s*∫\s*\[\s*([^,\]]+)\s*,\s*([^\]]+)\s*\]\s*(.+?)\s*d\s*y\s*d\s*x", s)
    if m:
        fac = _leading_factor(s[:m.start()])
        fac2, tail = _suffix_factor(s[m.end():])
        if fac is None or fac2 is None or tail.strip(" 。.;；"):
            return None
        x = sp.Symbol("x")
        y = sp.Symbol("y")
        xlo, xhi = _parse(m.group(1)), _parse(m.group(2))
        ylo, yhi = _parse(m.group(3)), _parse(m.group(4))
        expr = _parse(m.group(5))
        if None in (xlo, xhi, ylo, yhi, expr):
            return None
        try:
            val = sp.integrate(expr, (y, ylo, yhi), (x, xlo, xhi)) * fac * fac2 * fac_end
        except Exception:
            return None
        out = _out(val)
        return {"ok": True, "value": out} if out is not None else None
    return None


def _solve_integral(s):
    if "∫" not in s:
        return None
    if s.count("∫") >= 2 or "二重积分" in s:
        return _solve_dual_integral(s)
    i = s.find("∫")
    prefix = s[:i]
    # 前导纯系数（2∫、求2∫）；其它运算符交给 R7 或直接回退
    fac = _leading_factor(prefix)
    if fac is None:
        return None
    for bad in ("+", "*", "/", "×", "÷"):
        if bad in prefix:
            return None
    lo, hi, body_start = _extract_bounds(s, i + 1)
    rest = s[body_start:]
    # dx 之前是表达式；取第一个 dx
    dm = re.search(r"d\s*x", rest)
    if not dm:
        return None
    body = rest[:dm.start()].strip()
    tail = rest[dm.end():]
    fac2, tail = _suffix_factor(tail)
    if fac2 is None:
        return None
    tail = tail.strip(" ？?。.")
    if tail and not re.match(r"^(?:等于|的值为|的值是|值是多少|是多少|结果是|结果是多少|=)", tail):
        return None
    expr = _parse(body)
    if expr is None:
        return None
    x = _sp().Symbol("x")
    try:
        if lo is None or hi is None:
            val = _sp().integrate(expr, x) * fac * fac2
            out = _out(val)
            if out is None:
                return None
            text = str(out)
            if not text or "C" in text:
                return None
            return {"ok": True, "value": text + " + C"}
        a, b = _parse(lo), _parse(hi)
        if a is None or b is None:
            return None
        val = _sp().integrate(expr, (x, a, b)) * fac * fac2
    except Exception:
        return None
    out = _out(val)
    return {"ok": True, "value": out} if out is not None else None


def _solve_ode(s):
    if "微分方程" not in s:
        return None
    sp = _sp()
    # 方程本体：微分方程 ... 满足/的/，/,
    m = re.search(r"微分方程\s*(.+?)(?=\s*(?:满足|的|，|,|$))", s)
    if not m:
        return None
    eqtext = m.group(1).strip()
    # 去掉等号两侧可能的空格、末尾标点
    eqtext = eqtext.rstrip("。;； ")
    if "=" not in eqtext:
        return None
    # 初值条件
    ics = {}
    for im in re.finditer(r"y\s*\(\s*([^)]+)\s*\)\s*=\s*([^,，。\s]+)", s):
        x0 = _parse(im.group(1))
        y0 = _parse(im.group(2))
        if x0 is not None and y0 is not None:
            ics[x0] = y0
    # 求特解/满足某条件但没给初值，或没有明说求通解：不猜测，交回模型
    if not ics and "通解" not in s:
        return None
    # 用单字母占位，避免 parser 对 y' / y 的依赖
    t = eqtext
    t = t.replace("y'''", "w3").replace("y''", "w").replace("y'", "v")
    t = t.replace("y", "u")
    left, right = t.split("=", 1)
    L, R = _parse(left), _parse(right)
    if L is None or R is None:
        return None
    x = sp.Symbol("x")
    Y = sp.Function("y")(x)
    sub = {"u": Y, "v": sp.Derivative(Y, x), "w": sp.Derivative(Y, x, 2), "w3": sp.Derivative(Y, x, 3)}
    try:
        eq = sp.Eq(L.subs(sub), R.subs(sub))
        init = {Y.subs(x, k): v for k, v in ics.items()}
        sol = sp.dsolve(eq, Y, ics=init or None)
    except Exception:
        return None
    if isinstance(sol, list):
        if len(sol) != 1:
            return None
        sol = sol[0]
    try:
        rhs = sol.rhs
    except Exception:
        return None
    if rhs.has(sp.Integral, sp.Derivative):
        return None
    out = _out(sp.expand(rhs))
    if out is None:
        return None
    return {"ok": True, "value": "y=" + str(out)}


def _ratio_convergence(term, n):
    """快速比值法：只返回确定的收敛/发散判断，极限为 1 或不确定时返回 None。

    对 n!/n^n、n/2^n 这类正项/交错项，比值极限比 Sum.is_convergent()
    快几个数量级；绝对值比值 <1 时可直接判定绝对收敛（因此普通收敛题
    也可用），>1 时发散。无法确定时交回 sympy 做完整判定。
    """
    sp = _sp()
    try:
        ratio = sp.simplify(sp.Abs(term.subs(n, n + 1) / term))
        r = sp.limit(ratio, n, sp.oo)
    except Exception:
        return None
    if r == 0:
        return "conv"
    if r in (sp.oo, -sp.oo, sp.zoo, sp.nan):
        return "div"
    try:
        if r.is_real and r.is_nonnegative:
            if r < 1:
                return "conv"
            if r > 1:
                return "div"
    except Exception:
        return None
    return None


def _solve_series(s):
    sp = _sp()
    if "级数" not in s and "Σ" not in s and "泰勒" not in s and "麦克劳林" not in s and "展开式" not in s:
        return None
    # 显式给出非整数下界（如“n从x到∞”）时级数定义不明确，不能用
    # 比值法/几何级数公式替它选一个起点，必须交回上层。
    if "n从" in s:
        bm = re.search(r"n\s*从\s*([^到\s]+)\s*到", s)
        if not bm or not re.fullmatch(r"-?\d+", bm.group(1)):
            return None
    # 幂级数收敛半径/收敛域
    if "幂级数" in s and ("收敛半径" in s or "收敛域" in s):
        m = re.search(r"Σ\s*(.+?)(?=\s*(?:的收敛半径|的收敛域|$))", s)
        if not m:
            return None
        term_text = m.group(1).strip()
        # 中心与系数形式：中心平移支持 (x-c)^n / (x+c)^n
        cm = re.search(r"\(\s*x\s*-\s*([^)]+?)\s*\)\s*\^\s*n", term_text)
        cp = re.search(r"\(\s*x\s*\+\s*([^)]+?)\s*\)\s*\^\s*n", term_text) if not cm else None
        if cm:
            center = _parse(cm.group(1))
        elif cp:
            cv = _parse(cp.group(1))
            center = -cv if cv is not None else None
        else:
            center = sp.Integer(0)
        if center is None:
            return None
        x = sp.Symbol("x")
        n = sp.Symbol("n")
        tm = _parse(term_text)
        if tm is None:
            return None
        # 系数 a_n：把 term 写成 Σ a_n (x-center)^n，再按比值法求半径。
        # 不能靠分母里是否出现 n 猜：n x^n 的系数是 n，((x-2)^n/3^n) 的系数是 3^-n。
        R = None
        try:
            u = sp.Symbol("u")
            shifted = tm.subs(x, u + center)
            coeff = sp.simplify(sp.powsimp(shifted / u**n, force=True))
            ratio = sp.simplify(sp.Abs(coeff.subs(n, n + 1) / coeff))
            rinv = sp.limit(ratio, n, sp.oo)
            if rinv == 0:
                R = sp.oo
            elif rinv in (sp.oo, -sp.oo, sp.zoo, sp.nan):
                R = sp.Integer(0)
            elif getattr(rinv, "is_number", False) and getattr(rinv, "is_real", False) and getattr(rinv, "is_positive", False):
                R = sp.simplify(1 / rinv)
        except Exception:
            R = None
        if R is None:
            # 退化兜底：只在比值法无法求极限时，识别常见的分母形式。
            den = term_text.split("^n", 1)[-1]
            if "n!" in den or "factorial" in den:
                R = sp.oo
            elif re.search(r"/\s*2\s*\^", den):
                R = sp.Integer(2)
            elif re.search(r"/\s*3\s*\^", den):
                R = sp.Integer(3)
            elif re.search(r"/\s*n\b", den) or re.search(r"n\b", den):
                R = sp.Integer(1)
        if R is None:
            return None
        if "收敛半径" in s or "半径" in s:
            return {"ok": True, "value": (_out(R) if R != sp.oo else "R")}
        if R == sp.oo:
            return {"ok": True, "value": "R"}
        left = center - R
        right = center + R
        def conv_at(v):
            try:
                tval = tm.subs(x, v)
                ssum = sp.Sum(tval, (n, 1, sp.oo))
                return _truth(ssum.is_convergent())
            except Exception:
                return None
        lc, rc = conv_at(left), conv_at(right)
        if lc is None or rc is None:
            return None
        lo_b = "[" if lc else "("
        hi_b = "]" if rc else ")"
        return {"ok": True, "value": lo_b + str(_out(left)) + "," + str(_out(right)) + hi_b}
    # 泰勒/麦克劳林
    if "泰勒" in s or "麦克劳林" in s or "展开式" in s:
        fm = re.search(r"(?:f\s*\(\s*x\s*\)|y)\s*=\s*(.+?)(?=\s*(?:在|的|，|,|$))", s)
        if not fm:
            return None
        expr = _parse(fm.group(1))
        if expr is None:
            return None
        center = sp.Integer(0)
        ctm = re.search(r"在\s*x\s*=\s*([^\s处，,。]+)", s)
        if ctm:
            center = _parse(ctm.group(1))
        om = re.search(r"到\s*x\s*\^\s*([0-9]+)\s*项", s)
        if not om:
            return None
        order = int(om.group(1))
        try:
            val = sp.series(expr, sp.Symbol("x"), center, order + 1).removeO()
        except Exception:
            return None
        return {"ok": True, "value": _series_text(val, sp.Symbol("x"), order)}
    # 级数敛散
    m = re.search(r"Σ\s*(.+?)(?=\s*(?:是否收敛|是绝对收敛|是条件收敛|$))", s)
    if not m:
        return None
    term = _parse(m.group(1).strip())
    if term is None:
        return None
    n = sp.Symbol("n")
    if "绝对收敛" in s or "条件收敛" in s:
        fast = _ratio_convergence(term, n)
        if fast == "conv":
            return {"ok": True, "value": "绝对收敛"}
        if fast == "div":
            return {"ok": True, "value": "发散"}
        try:
            abs_conv = _truth(sp.Sum(sp.Abs(term), (n, 1, sp.oo)).is_convergent())
            conv = _truth(sp.Sum(term, (n, 1, sp.oo)).is_convergent())
        except Exception:
            return None
        if abs_conv is None or conv is None:
            return None
        if not conv:
            return {"ok": True, "value": "发散"}
        return {"ok": True, "value": "绝对收敛" if abs_conv else "条件收敛"}
    fast = _ratio_convergence(term, n)
    if fast == "conv":
        return {"ok": True, "value": "收敛"}
    if fast == "div":
        return {"ok": True, "value": "发散"}
    try:
        conv = _truth(sp.Sum(term, (n, 1, sp.oo)).is_convergent())
    except Exception:
        return None
    if conv is None:
        return None
    return {"ok": True, "value": "收敛" if conv else "发散"}


def _solve_multivar(s):
    sp = _sp()
    if not (re.search(r"∂|偏导|全微分|方向导数|驻点|梯度", s) or
            (re.search(r"f\s*\(\s*x\s*,\s*y\s*\)|z\s*=", s) and re.search(r"极小值|极大值|驻点", s))):
        return None
    # 显式 z= / f(x,y)=
    zm = re.search(r"(?:z|f\s*\(\s*x\s*,\s*y\s*\))\s*=\s*(.+?)(?=\s*(?:，|,|求|在|的|满足|$))", s)
    expr = _parse(zm.group(1)) if zm else None
    x, y = sp.Symbol("x"), sp.Symbol("y")
    # 隐式方程：x^2+y^2+z^2=1，求∂z/∂x / dy/dx
    eqm = re.search(r"([^，,。;；]+?=[^，,。;；]+?)(?=\s*(?:，|,|求|在|的|$))", s)
    # 偏导
    pm = re.search(r"∂\s*([a-zA-Z])\s*/\s*∂\s*([xyz])", s)
    pm2 = re.search(r"∂\s*\^?\s*2\s*([a-zA-Z])\s*/\s*∂\s*([xyz])\s*\^?\s*2", s)
    pm3 = re.search(r"∂\s*\^?\s*2\s*([a-zA-Z])\s*/\s*∂\s*([xyz])\s*∂\s*([xyz])", s)
    multi = list(re.finditer(r"∂\s*([a-zA-Z])\s*/\s*∂\s*([xyz])", s))
    if len(multi) >= 2:
        if expr is None:
            return None
        pt = _extract_point(s)
        try:
            vals = []
            for mt in multi:
                v = sp.Symbol(mt.group(2))
                d = sp.simplify(sp.diff(expr, v))
                if ("在点" in s or "在" in s) and pt is not None and len(pt) == 2:
                    d = d.subs({x: pt[0], y: pt[1]})
                vals.append(d)
        except Exception:
            return None
        outs = [_out(sp.expand(v), expand=True) for v in vals]
        if any(o is None for o in outs):
            return None
        outs = [re.sub(r"\s*([+-])\s*", r"\1", str(o)) if isinstance(o, str) else o for o in outs]
        return {"ok": True, "value": "#".join(str(o) for o in outs)}
    pme = pm3 or pm2 or pm
    if pme:
        target = pm.group(1) if pm else (pm2.group(1) if pm2 else pm3.group(1))
        var = pm.group(2) if pm else (pm2.group(2) if pm2 else pm3.group(2))
        second = bool(pm2 or pm3)
        mixed_var = pm3.group(3) if pm3 else None
        fac = _leading_factor(s[:pme.start()])
        fac2, after = _suffix_factor(s[pme.end():])
        if fac is None or fac2 is None:
            return None
        check = after.split("设", 1)[0]
        check = re.sub(r"(?:在点|点)\s*\([^)]*\)(?:处|的值|的值是)?|在\s*\([^)]*\)(?:处|的值)?|的值是|的值为|的值|是多少|等于|=.*|处", "", check)
        if re.search(r"[+\-*/^]|平方|倍|和|与|及|、", check.strip(" ，,。;；")):
            return None
        pt = _extract_point(s)
        if expr is not None:
            v = sp.Symbol(var)
            e = expr
            try:
                if pm3:
                    d = sp.diff(e, v, sp.Symbol(mixed_var))
                elif second:
                    d = sp.diff(e, v, 2)
                else:
                    d = sp.diff(e, v)
                d = d * fac * fac2
                if "在点" in s or "在" in s:
                    if pt is None:
                        return None
                    d = d.subs({x: pt[0], y: pt[1]}) if len(pt) == 2 else d.subs({x: pt[0]})
            except Exception:
                return None
            out = _out(sp.expand(d), expand=True)
            if isinstance(out, str):
                out = re.sub(r"\s*([+-])\s*", r"\1", out)
            return {"ok": True, "value": out} if out is not None else None
        if eqm:
            left, right = eqm.group(1).split("=", 1)
            left = re.sub(r"^[^A-Za-z0-9]+", "", left)
            L, R = _parse(left), _parse(right)
            if L is not None and R is not None:
                F = L - R
                z = sp.Symbol("z")
                try:
                    d = -sp.diff(F, var) / sp.diff(F, z if var == "z" else target)
                    d = sp.simplify(d) * fac * fac2
                except Exception:
                    return None
                out = _out(d)
                return {"ok": True, "value": out} if out is not None else None
    # 全微分
    if "全微分" in s and expr is not None:
        try:
            fx, fy = sp.diff(expr, x), sp.diff(expr, y)
        except Exception:
            return None
        outx, outy = _fmt(fx), _fmt(fy)
        if outx is None or outy is None:
            return None
        return {"ok": True, "value": outx + " dx+" + outy + " dy"}
    # 方向导数
    if "方向导数" in s and expr is not None:
        pt = _extract_point(s)
        pm = re.search(r"沿方向\s*\(([^)]+)\)", s)
        if pt is None or len(pt) != 2 or not pm:
            return None
        try:
            dirs = [_parse(v) for v in pm.group(1).split(",")]
        except Exception:
            return None
        if len(dirs) != 2 or any(v is None for v in dirs):
            return None
        norm = sp.sqrt(dirs[0] ** 2 + dirs[1] ** 2)
        if norm == 0:
            return None
        gx, gy = sp.diff(expr, x).subs({x: pt[0], y: pt[1]}), sp.diff(expr, y).subs({x: pt[0], y: pt[1]})
        val = sp.nsimplify(gx * dirs[0] / norm + gy * dirs[1] / norm)
        out = _out(val)
        return {"ok": True, "value": out} if out is not None else None
    # 驻点 / 极值
    if expr is not None and re.search(r"驻点|极小值|极大值", s):
        try:
            crit = sp.solve([sp.diff(expr, x), sp.diff(expr, y)], [x, y], dict=True)
        except Exception:
            return None
        if len(crit) != 1:
            return None
        pt = crit[0]
        if re.search(r"极小值|极大值", s):
            h = sp.hessian(expr, (x, y)).subs(pt)
            mtype = "极小" if re.search(r"极小值", s) else "极大"
            try:
                if mtype == "极小" and (h[0, 0] > 0 and h.det() > 0):
                    pass
                elif mtype == "极大" and (h[0, 0] < 0 and h.det() > 0):
                    pass
                else:
                    return None
            except Exception:
                return None
            val = expr.subs(pt)
            out = _out(val)
            return {"ok": True, "value": out} if out is not None else None
        if re.search(r"驻点", s):
            vals = [_fmt(pt.get(x, 0)), _fmt(pt.get(y, 0))]
            if any(v is None for v in vals):
                return None
            return {"ok": True, "value": "(" + vals[0] + "," + vals[1] + ")"}
    # 梯度
    if "梯度" in s and expr is not None:
        fx, fy = sp.diff(expr, x), sp.diff(expr, y)
        if "在点" in s or "在" in s:
            pt = _extract_point(s)
            if pt is not None and len(pt) == 2:
                fx = fx.subs({x: pt[0], y: pt[1]})
                fy = fy.subs({x: pt[0], y: pt[1]})
        ox, oy = _fmt(fx), _fmt(fy)
        if ox is None or oy is None:
            return None
        return {"ok": True, "value": "(" + ox + "," + oy + ")"}
    return None


def _extract_point(s):
    pm = re.search(r"(?:在点|点)\s*\(\s*([^,，]+?)\s*[,，]\s*([^)]+?)\s*\)", s)
    if not pm:
        pm = re.search(r"在\s*\(\s*([^,，]+?)\s*[,，]\s*([^)]+?)\s*\)", s)
    if not pm:
        return None
    a, b = _parse(pm.group(1)), _parse(pm.group(2))
    if a is None or b is None:
        return None
    if getattr(a, "is_number", False) and getattr(b, "is_number", False):
        return (a, b)
    return None


def _solve_application(s):
    sp = _sp()
    if "面积" in s and "围成" in s:
        ms = list(re.finditer(r"y\s*=\s*(.+?)(?=\s*(?:与|和|,|，|围成|$))", s))
        curves = [_parse(m.group(1)) for m in ms]
        if len(curves) != 2 or any(c is None for c in curves):
            return None
        fac = _leading_factor(s[:ms[0].start()])
        fac2, tail = _trailing_factor(s)
        if fac is None or fac2 is None:
            return None
        tail = s[s.find("围成"):]
        if "的" in tail and re.search(r"的\s*[+-]?\d+(?:\.\d+)?\s*倍", tail):
            tail = re.sub(r"的\s*[+-]?\d+(?:\.\d+)?\s*倍", "", tail)
        check = re.sub(r"(?:所)?围成的?(?:平面)?(?:区域|图形)?面积|面积|的", "", tail)
        if check.strip(" ，,。.;；"):
            return None
        x = sp.Symbol("x")
        try:
            roots = sp.solve(sp.Eq(curves[0], curves[1]), x)
        except Exception:
            return None
        roots = sorted([r for r in roots if getattr(r, "is_real", False) is True and getattr(r, "is_finite", False) is True])
        if len(roots) < 2:
            return None
        total = 0
        for a, b in zip(roots[:-1], roots[1:]):
            try:
                total += abs(sp.integrate(curves[0] - curves[1], (x, a, b)))
            except Exception:
                return None
        total = total * fac * fac2
        out = _out(total)
        return {"ok": True, "value": out} if out is not None else None
    if ("旋转体" in s or ("旋转" in s and "体积" in s)):
        ym = re.search(r"y\s*=\s*(.+?)(?=\s*(?:，|,|x\s*(?:∈|in)|$))", s)
        fac = _leading_factor(s[:ym.start()]) if ym else None
        fac2, _ = _trailing_factor(s)
        if fac is None or fac2 is None or re.search(r"(?:平方|立方)\s*$", s):
            return None
        tv = re.search(r"体积(.*)$", s)
        if tv:
            rest_v = tv.group(1).strip(" ？?。.;；")
            if rest_v and not re.fullmatch(r"(?:的\s*[+-]?\d+(?:\.\d+)?\s*倍|是多少|等于多少|值是多少)", rest_v):
                return None
        im = re.search(r"x\s*(?:∈|in)\s*\[\s*([^,]+?)\s*,\s*([^\]]+?)\s*\]", s)
        if not ym or not im:
            im = re.search(r"\[\s*([^,\]]+?)\s*,\s*([^\]]+?)\s*\]", s)
        if not ym or not im:
            return None
        expr = _parse(ym.group(1))
        a, b = _parse(im.group(1)), _parse(im.group(2))
        if expr is None or a is None or b is None:
            return None
        x = sp.Symbol("x")
        try:
            if re.search(r"绕\s*y\s*轴", s):
                val = sp.pi * 2 * sp.integrate(x * expr, (x, a, b))
            else:
                val = sp.pi * sp.integrate(expr ** 2, (x, a, b))
        except Exception:
            return None
        val = val * fac * fac2
        out = _out(val)
        return {"ok": True, "value": out} if out is not None else None
    return None


def compute(q):
    s = _norm(q)
    # 第八轮 dispatcher：先应用/级数/二重，再多元/导数/积分/极限
    for fn in (_solve_application, _solve_series, _solve_dual_integral,
               _solve_multivar, _solve_ode, _solve_derivative,
               _solve_integral, _solve_limit):
        try:
            r = fn(s)
        except Exception:
            r = None
        if r is not None:
            return r
    return {"ok": False, "value": None}


def prewarm():
    """在常驻 worker 接单前触发 sympy 与第八轮主要子模块的首次导入。

    这一步只运行在 limit_extra 的 worker 子进程里。主进程不导入 sympy；
    预热的计算都走 compute(q)，不会递归起 worker。
    """
    _sp()
    samples = (
        "lim(x→0+) x^x",
        "求幂级数 Σ(x^n/n) 的收敛半径",
    )
    for sample in samples:
        try:
            compute(sample)
        except Exception:
            pass
    return True
