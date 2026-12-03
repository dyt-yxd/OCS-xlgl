# -*- coding: utf-8 -*-
"""偏难代码题的本地确定性演算与判断守卫。

免费模型对四类题会稳定答错（实测 3 轮复现）：宏展开补括号、位域取地址、宏先算实参、
部分移位题。提示词拦不住，就用本地解析 + 安全求值得到确定答案；解析没有十足把握时
一律返回 None，交回模型路径，绝不硬猜。

安全策略：表达式只允许整数/浮点常量与白名单运算符，通过 AST 白名单求值，
不使用 eval，任何标识符、调用、属性访问都直接拒绝。
"""
import ast
import re

# ---------- 安全求值 ----------

_ALLOWED_BIN = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.Mod: lambda a, b: a % b,
    ast.BitAnd: lambda a, b: a & b,
    ast.BitOr: lambda a, b: a | b,
    ast.BitXor: lambda a, b: a ^ b,
    ast.LShift: lambda a, b: a << b,
    ast.RShift: lambda a, b: a >> b,
}
_ALLOWED_UNARY = {
    ast.UAdd: lambda a: +a,
    ast.USub: lambda a: -a,
    ast.Invert: lambda a: ~a,
}


def safe_eval(expr):
    """白名单表达式求值；任何不支持的结构返回 None。"""
    expr = str(expr).strip()
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return None

    def walk(n):
        if isinstance(n, ast.Expression):
            return walk(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _ALLOWED_BIN:
            return _ALLOWED_BIN[type(n.op)](walk(n.left), walk(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _ALLOWED_UNARY:
            return _ALLOWED_UNARY[type(n.op)](walk(n.operand))
        raise ValueError("disallowed expression")

    try:
        return walk(tree)
    except Exception:
        return None


# ---------- 宏：文本展开后求值 ----------

_DEF_RE = re.compile(
    r"#define\s+([A-Za-z_]\w*)(\(([^)]*)\))?\s+(.+?)(?=[，。；]|\s*则|$)")
_CALL_RE = r"[A-Za-z_]\w*\s*(?:\(([^()]*)\))?"


def _find_call(q, name):
    """定位题面中对 name 的调用，返回实参文本列表（无参宏返回 []）。"""
    for m in re.finditer(r"\b" + re.escape(name) + r"\b(\(([^()]*)\))?", q):
        if m.group(1) is None:
            return []
        return [a.strip() for a in m.group(2).split(",")]
    return None


def eval_macro(q):
    """解析题面中的 #define 与其调用，先纯文本替换再求值。
    返回 (展开式, 数值) 或 None。"""
    defs = []
    define_spans = []
    for m in _DEF_RE.finditer(q):
        name, _, params, body = m.groups()
        body = body.strip()
        plist = [p.strip() for p in params.split(",")] if params else []
        defs.append((name, plist, body))
        define_spans.append(m.group(0))
    if not defs:
        return None
    # 调用点必须在 #define 之外，避免把定义行里的参数当调用
    q_calls = q
    for seg in define_spans:
        q_calls = q_calls.replace(seg, " ")
    # 题目通常只考一个宏；取题面里实际被调用的那个定义
    for name, plist, body in defs:
        if not plist:
            # 无参（对象式）宏：名称会出现在外围表达式里，如 A*2，整体替换后再求值
            if not re.search(r"\b" + re.escape(name) + r"\b", q_calls):
                continue
            for cand in re.findall(r"[0-9A-Za-z_+\-*/%()&|^~<> ]+", q_calls):
                if not re.search(r"\b" + re.escape(name) + r"\b", cand):
                    continue
                expanded = re.sub(r"\b" + re.escape(name) + r"\b", body, cand.strip())
                val = safe_eval(expanded)
                if val is not None:
                    return expanded, val
            return None
        args = _find_call(q_calls, name)
        if args is None:
            continue
        if len(args) != len(plist):
            return None
        expanded = body
        for p, a in zip(plist, args):
            # 纯文本替换，只替换独立参数名，不计算、不补括号
            expanded = re.sub(r"\b" + re.escape(p) + r"\b", a, expanded)
        val = safe_eval(expanded)
        if val is None:
            return None
        return expanded, val
    return None


# ---------- 位运算表达式 ----------

_BIT_EXPR_RE = re.compile(r"[~]?\s*\d+\s*(?:<<|>>|&|\||\^)\s*\d+")


def eval_bit_expr(q):
    """从题面提取单个位运算表达式并求值；含逻辑运算符或多个候选时放弃。"""
    if "&&" in q or "||" in q:
        return None
    matches = _BIT_EXPR_RE.findall(q)
    if len(matches) != 1:
        # 兼容单目取反 ~5
        u = re.findall(r"~\s*\d+", q)
        if len(u) == 1 and not matches:
            return safe_eval(u[0])
        return None
    return safe_eval(matches[0])


# ---------- 结构体位域 ----------

def eval_bitfield(q):
    """识别 width=n 的位域：问最大值给 2^n-1；给赋值 v 给 v mod 2^n。"""
    wm = re.search(r":\s*(\d+)", q)
    if not wm:
        return None
    width = int(wm.group(1))
    if not (1 <= width <= 31):
        return None
    if "最大值" in q or "最大" in q:
        return 2 ** width - 1
    vm = re.search(r"赋\s*值?\s*(\d+)|赋\s*(\d+)|=\s*(\d+)", q)
    if not vm:
        return None
    v = int(next(g for g in vm.groups() if g))
    return v % (2 ** width)


# ---------- 判断题事实守卫 ----------

def judge_verdict(q):
    """对教材级确定事实的判断题给出确定答案；无十足把握返回 None。"""
    s = str(q)
    # 位域成员不能取地址
    if (("位域" in s) or ("位段" in s)) and ("取地址" in s or ("&" in s and "地址" in s)):
        return "错"
    # 宏替换前不会先算实参
    if ("宏" in s or "#define" in s) and ("先算" in s or "计算实参" in s or "先计算" in s):
        return "错"
    # 位运算 & 与逻辑 && 不相同
    if ("&&" in s or "逻辑运算" in s) and ("相同" in s or "一样" in s):
        return "错"
    # 左移 n 位 = 乘 2^n
    if "左移" in s and ("2 的 n 次方" in s or "乘以" in s or "乘 2" in s):
        return "对"
    return None


# ---------- 单选统一入口 ----------

def hard_single_value(q):
    """偏难代码单选的本地演算值，按专题尝试；都不命中返回 None。"""
    if ("#define" in q) or ("宏" in q):
        r = eval_macro(q)
        if r is not None:
            return r[1]
    if ("位域" in q) or ("位段" in q):
        return eval_bitfield(q)
    if any(k in q for k in ("位运算", "按位", "异或", "取反", "左移", "右移")) or \
            any(k in q for k in ("&", "|", "^", "~", "<<", ">>")):
        return eval_bit_expr(q)
    return None
