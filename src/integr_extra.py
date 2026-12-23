# -*- coding: utf-8 -*-
"""单选符号验证（sympy 可选依赖）。

- antideriv_letter：不定积分单选，不自己积分（结果形式多易错），改对每个选项求导，
  恰好一个选项的导数等于被积函数时才出答案。
- deriv_letter：求导单选，对题干函数求导，逐选项做符号等价匹配，唯一才出答案。

0 个或 ≥2 个匹配（选项等价/题干歧义）一律放弃交模型；sympy 未安装时本模块整体失效。
"""
import re
import threading

# 延迟导入 sympy，避免 import smart_relay 被符号库冷启动拖住；
# 第一次真正需要求导/积分时才加载，失败一次后自动关闭本模块能力。
sp = None
_X = None
_Y = None
_LOCALS = None
_SYMPY_ATTEMPTED = False
_SYMPY_LOCK = threading.Lock()


def _ensure_sympy():
    global sp, _X, _Y, _LOCALS, _SYMPY_ATTEMPTED
    if sp is not None:
        return True
    if _SYMPY_ATTEMPTED:
        return False
    with _SYMPY_LOCK:
        if sp is not None:
            return True
        if _SYMPY_ATTEMPTED:
            return False
        _SYMPY_ATTEMPTED = True
        try:
            import sympy as _sp
        except Exception:      # 没装 sympy 或导入异常：本功能自动关闭
            sp = None
            _X = None
            _Y = None
            _LOCALS = None
            return False
        sp = _sp
        _X = sp.Symbol("x")
        _Y = sp.Symbol("y")
        _LOCALS = {"x": _X, "y": _Y, "E": sp.E, "exp": sp.exp, "pi": sp.pi}
        return True


def _norm(s):
    """把题面写法转成 sympy 能解析的表达式；无法确定含义的写法直接抛异常让上层放弃。"""
    s = str(s)
    # 优先复用 limit_extra 的白名单解析器：裸函数名、sin^2 x、\frac、e^{...}
    # 等都能被正确识别；解析失败再走旧的字符串归一兜底。
    try:
        from limit_extra import parse_formula
        probe = re.sub(r"\s*\+\s*C\s*$", "", s).replace("**", "^")
        parsed = parse_formula(probe)
        if parsed is not None:
            return str(parsed)
    except Exception:
        pass
    # 乘号写法：× 以及中点 ·(U+00B7)/•(U+2022)/⋅(U+22C5)/∙(U+2219) 统一成 *
    s = (s.replace("²", "^2").replace("³", "^3").replace("π", "pi")
         .replace("×", "*").replace("·", "*").replace("•", "*")
         .replace("⋅", "*").replace("∙", "*"))
    s = s.replace(" ", "")
    s = re.sub(r"\+?\s*C$", "", s)          # 去掉积分常数 +C
    s = s.replace("e^(", "exp(")
    s = re.sub(r"(?<![a-zA-Z])e(?![a-zA-Z(])", "E", s)   # 单独的 e 视作自然常数
    s = re.sub(r"(\d)(?=[a-zA-Z(])", r"\1*", s)           # 2x / 2( 补乘号
    # 相邻单字母变量补乘号："xy" 不补会被 sympy 当成一个名为 xy 的符号（二元函数选项如 3xy^2）
    s = re.sub(r"([xy])(?=[xy])", r"\1*", s)
    s = re.sub(r"\)(?=[a-zA-Z0-9])", ")*", s)             # )x 补乘号
    s = re.sub(r"(?<![a-zA-Z])(x|pi)(?=\()", r"\1*", s)   # x( 补乘号
    return s


def _get_options(content, options):
    """统一选项来源：优先用调用方（_extract_options）拆好的 list；
    否则退回 parse_question + parse_options（真实 OCS 的“题目：/选项：”格式）。"""
    if options:
        return [str(t) for t in options]
    try:
        from answer_map import parse_options
        from math_utils import parse_question
        _, opt_text = parse_question(content)
        if not opt_text:
            return None
        return [t for _, t in parse_options(opt_text)]
    except Exception:
        return None


def _integrand(q):
    """从题干取被积函数：∫ ... dx 之间的部分。"""
    m = re.search(r"∫\s*(.*?)\s*d\s*x", q)
    if not m:
        return None
    body = m.group(1).strip().lstrip("(")
    if body.endswith(")") and body.count("(") < body.count(")"):
        body = body[:-1]
    return body or None


_CN_DIGIT = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
             "七": 7, "八": 8, "九": 9, "十": 10, "两": 2}
# "的 3 阶导数" / "的3阶导数" / "的三阶导数" / "的二阶导数"（中文数字）
_ORDER_PAT = r"(?:的)?\s*(\d+|十|[一二三四五六七八九两])\s*阶导数"


def _order_of(q):
    """题干问的是几阶导数；普通"的导数"算 1 阶。大于 10 阶一律不认（防止误匹配"n 阶"）。"""
    m = re.search(_ORDER_PAT, str(q))
    if not m:
        return 1
    tok = m.group(1)
    if tok.isdigit():
        n = int(tok)
    else:
        n = _CN_DIGIT.get(tok, 0) or 10   # "十" 单独出现按 10
    return n if 1 <= n <= 10 else 0


def _deriv_func(q):
    """从"函数 f(x)=... 的导数 / 的 3 阶导数"取被求导函数体（在"的…导数"处截断）。"""
    m = re.search(r"f\s*\(\s*x\s*\)\s*=\s*(.+?)\s*的?\s*(?:\d+|十|[一二三四五六七八九两])?\s*阶?导数", q)
    if not m:
        return None
    return m.group(1).strip() or None


_POWER_FORM_RE = re.compile(r"\(\s*-?\d*x\s*[+-]\s*\d+\s*\)\s*\^\s*\d+")


def _tiebreak_deriv(q, opts, hits):
    """(mx+n)^k 求导出现“展开式 vs 因式式”等价时，题库标准答案恒取完全展开式
    （无括号的多项式）。仅当 hits 中恰好一个选项不含括号时才裁决，否则放弃。"""
    qn = str(q).replace("²", "^2").replace("³", "^3")   # 题干用 Unicode 上标，先归一再匹配
    if not _POWER_FORM_RE.search(qn):
        return None
    expanded = []
    for letter in hits:
        raw = str(opts[ord(letter) - ord("A")]).replace(" ", "")
        if "(" not in raw:          # 完全展开式不含括号；因式式形如 14*(7*x+1)
            expanded.append(letter)
    return expanded[0] if len(expanded) == 1 else None


def _tiebreak_integr(body, opts, hits):
    """被积函数含 0 常数项（ax+0）时，积分标准答案保留“0x”项，化简掉 0x 的是干扰项。
    仅当 body 确实以 +0/-0 结尾、且 hits 中恰好一个选项含 0x 时才裁决，否则放弃。"""
    if not re.search(r"[+-]\s*0\s*$", str(body)):
        return None
    kept = []
    for letter in hits:
        raw = str(opts[ord(letter) - ord("A")]).replace(" ", "")   # 原始文本判断，_norm 会把 0x 补成 0*x
        if "0x" in raw:
            kept.append(letter)
    return kept[0] if len(kept) == 1 else None


def antideriv_letter(content, options=None):
    """返回唯一匹配的选项字母；任何不确定情形返回 None（交模型）。"""
    if not _ensure_sympy():
        return None
    if "不定积分" not in content or "【单选题】" not in content:
        return None
    try:
        from math_utils import parse_question
        q = parse_question(content)[0]
        opts = _get_options(content, options)
        if not opts or len(opts) < 2 or len(opts) > 6:
            return None
        if any(len(t) > 40 for t in opts):
            return None
        body = _integrand(q)
        if not body:
            return None
        f = sp.sympify(_norm(body), locals=_LOCALS)
        hits = []
        for idx, text in enumerate(opts):
            g = sp.sympify(_norm(text), locals=_LOCALS)
            if sp.simplify(sp.diff(g, _X) - f) == 0:
                hits.append(chr(ord("A") + idx))
        if len(hits) == 1:
            return hits[0]
        if len(hits) >= 2:
            # 等价选项：仅在“ax+0 保留 0x”这一确定结构下做形式裁决，否则放弃
            return _tiebreak_integr(body, opts, hits)
        return None
    except Exception:
        return None


def deriv_letter(content, options=None):
    """对题干函数求导，逐选项符号等价匹配，唯一才出字母；0 或多个匹配放弃（交模型）。"""
    if not _ensure_sympy():
        return None
    if "【单选题】" not in content or not re.search(r"导数|f'|y'", content):
        return None
    if "不定积分" in content:
        return None
    try:
        from math_utils import parse_question
        q = parse_question(content)[0]
        opts = _get_options(content, options)
        if not opts or len(opts) < 2 or len(opts) > 6:
            return None
        if any(len(t) > 40 for t in opts):
            return None
        body = _deriv_func(q)
        if not body:
            return None
        order = _order_of(q)
        if not order:                 # 阶数解析不出来或超过 10 阶：不猜
            return None
        fp = sp.diff(sp.sympify(_norm(body), locals=_LOCALS), _X, order)
        hits = []
        for idx, text in enumerate(opts):
            g = sp.sympify(_norm(text), locals=_LOCALS)
            if sp.simplify(g - fp) == 0:
                hits.append(chr(ord("A") + idx))
        if len(hits) == 1:
            return hits[0]
        if len(hits) >= 2:
            # 等价选项：仅在“(mx+n)^k 取完全展开式”这一确定结构下做形式裁决，否则放弃
            return _tiebreak_deriv(q, opts, hits)
        return None
    except Exception:
        return None


def partial_letter(content, options=None):
    """符号偏导/全微分单选：对题干 z=... 求偏导或全微分，逐选项符号等价匹配，唯一才出字母。
    偏导（∂z/∂x、∂z/∂y）结果是二元多项式；全微分 dz = z_x·dx + z_y·dy。0/多个匹配放弃。"""
    if not _ensure_sympy():
        return None
    if "【单选题】" not in content:
        return None
    if not ("∂" in content or "偏导" in content or "全微分" in content):
        return None
    try:
        from math_utils import parse_question
        q = parse_question(content)[0]
        opts = [str(t) for t in options] if options else _get_options(content, options)
        if not opts or len(opts) < 2 or len(opts) > 6:
            return None
        mb = re.search(r"z\s*=\s*(.+?)(?=[，,;；]|的(?:全微分|偏导)|求|∂|$)", q)
        if not mb:
            return None
        loc = dict(_LOCALS)
        total = "全微分" in q
        if total:
            _dx, _dy = sp.symbols("dx dy")
            loc.update({"dx": _dx, "dy": _dy})
        body_expr = sp.sympify(_norm(mb.group(1)), locals=loc)
        if total:
            result = sp.diff(body_expr, _X) * _dx + sp.diff(body_expr, _Y) * _dy
        else:
            # 二阶混合偏导 ∂²z/∂x∂y（含 ∂²/∂x∂y 与 ∂²z/∂y∂x 两种写法）：
            # 先认这个，否则下面的一阶正则会从"∂²z"里漏过去。
            m2 = re.search(r"∂\s*[²2]\s*z?\s*/\s*∂\s*([xy])\s*∂\s*([xy])", q)
            if m2:
                a = _X if m2.group(1) == "x" else _Y
                b = _X if m2.group(2) == "x" else _Y
                result = sp.diff(sp.diff(body_expr, a), b)
            else:
                mv = re.search(r"∂\s*z\s*/\s*∂\s*([xy])", q)
                if not mv:
                    return None
                result = sp.diff(body_expr, _X if mv.group(1) == "x" else _Y)
        hits = []
        for idx, text in enumerate(opts):
            t = str(text)
            if total:
                t = re.sub(r"\s*d([xy])\b", r"*d\1", t)
            g = sp.sympify(_norm(t), locals=loc)
            if sp.simplify(g - result) == 0:
                hits.append(chr(ord("A") + idx))
        return hits[0] if len(hits) == 1 else None
    except Exception:
        return None
