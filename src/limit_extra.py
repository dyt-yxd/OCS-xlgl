# -*- coding: utf-8 -*-
"""第51轮：标准极限题的本地 sympy 求解（可选模块）。

只处理题干中明确出现一个 ``\\lim`` 的单一极限题；解析不确定、两侧极限不等、
结果发散/含自由符号/未求值、或越过预算时一律返回失败，由调用方回退模型。
不使用 eval/exec，只用本文件的白名单 LaTeX -> sympy 解析器。

生产路径把整次解析+求解放到子进程里，硬超时后可 kill、不遗留线程/进程；
本文件的 ``parse_formula`` / ``solve_local`` 供单测直接调用（不需要子进程）。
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

# sympy 延迟导入：import smart_relay 不应被 4 秒级的符号库冷启动拖住。
# 生产路径的 sympy 只在常驻 worker 子进程里导入一次。
sp = None
AccumBounds = None
StrPrinter = None
_FUNC_MAP = {}
_SYMPY_ATTEMPTED = False
_SYMPY_LOCK = threading.Lock()

DEFAULT_TIMEOUT = 3.0
MAX_TIMEOUT = 3.0
MAX_TEXT_LEN = 4000
WORKER_FLAG = "--limit-worker"
_READY_WAIT = 0.25
_LOCK_WAIT = 0.3
_LIMIT_RE = re.compile(r"\\lim(?![A-Za-z])")
_FUNC_NAMES = {
    "sin", "cos", "tan", "cot", "sec", "csc",
    "sinh", "cosh", "tanh", "coth",
    "arcsin", "arccos", "arctan", "arccot",
    "ln", "log", "exp",
}
# 裸函数名（无反斜杠、无括号）也必须是函数，不能拆成字母乘积。
# 长名优先，并排除命令行里已经带反斜杠的写法（如 \sin）。
_BARE_FUNC_RE = re.compile(
    r"(?<![A-Za-z\\])("
    r"arcsin|arccos|arctan|arccot|sinh|cosh|tanh|coth|"
    r"sin|cos|tan|cot|sec|csc|ln|log|exp"
    r")(?![A-Za-z])"
)


def _ensure_sympy():
    """第一次真正需要符号计算时才导入 sympy；失败一次后保持禁用。"""
    global sp, AccumBounds, StrPrinter, _FUNC_MAP, _SYMPY_ATTEMPTED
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
            from sympy.calculus.accumulationbounds import AccumBounds as _AB
            from sympy.printing.str import StrPrinter as _SP
            _FUNC_MAP = {
                "sin": _sp.sin, "cos": _sp.cos, "tan": _sp.tan, "cot": _sp.cot,
                "sec": _sp.sec, "csc": _sp.csc,
                "sinh": _sp.sinh, "cosh": _sp.cosh, "tanh": _sp.tanh, "coth": _sp.coth,
                "arcsin": _sp.asin, "arccos": _sp.acos, "arctan": _sp.atan,
                "ln": _sp.log, "log": _sp.log, "exp": _sp.exp,
            }
        except Exception:  # pragma: no cover - 无 sympy 的机器自动禁用
            sp = None
            AccumBounds = None
            StrPrinter = None
            _FUNC_MAP = {}
            return False
        sp = _sp
        AccumBounds = _AB
        StrPrinter = _SP
        return True


class LimitParseError(ValueError):
    """白名单解析器拒绝某段文本。"""


def _prepare(text):
    """只做与语义无关的 LaTeX 归一化；不做任何求值。"""
    s = str(text)
    s = s.replace("$", " ")
    s = s.replace("−", "-").replace("–", "-").replace("—", "-")
    s = s.replace("×", "*").replace("·", "*").replace("÷", "/")
    s = s.replace("π", r"\pi").replace("∞", r"\infty")
    s = s.replace("（", "(").replace("）", ")")
    s = re.sub(r"\\(?:left|right)(?![A-Za-z])", "", s)
    s = s.replace(r"\dfrac", r"\frac").replace(r"\tfrac", r"\frac")
    # 宽容写法：\fracpi2 视同 \frac\pi2（控制词边界在 pi 后）。
    s = re.sub(r"\\frac\s*pi(?![A-Za-z])", r"\\frac\\pi", s)
    s = re.sub(r"\\[,;!: ]", "", s)
    s = s.replace(r"\displaystyle", " ").replace(r"\limits", " ")
    s = re.sub(r"\\(?:quad|qquad)(?![A-Za-z])", " ", s)

    def _op(match):
        name = match.group(1).strip()
        if name in _FUNC_NAMES:
            return "\\" + name
        return name

    s = re.sub(r"\\operatorname\s*\{([^{}]*)\}", _op, s)
    s = re.sub(r"\\mathrm\s*\{([^{}]*)\}", r"\1", s)
    # 裸函数名（sin x、ln x 等）统一补成 \sin x，避免被当成字母乘积。
    s = _BARE_FUNC_RE.sub(lambda m: "\\" + m.group(1), s)
    return s


class _Parser:
    """递归下降解析器，只构造 sympy 对象，不调用 eval/exec。"""

    def __init__(self, text):
        self.s = _prepare(text)
        self.i = 0
        self.n = len(self.s)

    # ---- cursor helpers -------------------------------------------------
    def _ws(self):
        while self.i < self.n and self.s[self.i].isspace():
            self.i += 1

    def _at_end(self):
        self._ws()
        return self.i >= self.n

    def _peek_char(self):
        self._ws()
        return self.s[self.i] if self.i < self.n else ""

    def _peek_command(self):
        self._ws()
        if self.i >= self.n or self.s[self.i] != "\\":
            return ""
        j = self.i + 1
        if j < self.n and self.s[j].isalpha():
            while j < self.n and self.s[j].isalpha():
                j += 1
            return self.s[self.i + 1:j]
        return self.s[self.i:j + 1] if j < self.n else ""

    def _read_command(self):
        self._ws()
        if self.i >= self.n or self.s[self.i] != "\\":
            raise LimitParseError("expected command")
        j = self.i + 1
        if j < self.n and self.s[j].isalpha():
            while j < self.n and self.s[j].isalpha():
                j += 1
            name = self.s[self.i + 1:j]
            self.i = j
            return name
        if j >= self.n:
            raise LimitParseError("bad escape")
        self.i = j + 1
        raise LimitParseError("unsupported escape")

    def _read_braced(self):
        self._ws()
        if self.i >= self.n or self.s[self.i] != "{":
            raise LimitParseError("expected group")
        depth = 1
        j = self.i + 1
        while j < self.n:
            if self.s[j] == "{":
                depth += 1
            elif self.s[j] == "}":
                depth -= 1
                if depth == 0:
                    out = self.s[self.i + 1:j]
                    self.i = j + 1
                    return out
            j += 1
        raise LimitParseError("unclosed group")

    def _read_bracket(self):
        self._ws()
        if self.i >= self.n or self.s[self.i] != "[":
            raise LimitParseError("expected bracket")
        depth = 1
        j = self.i + 1
        while j < self.n:
            if self.s[j] == "[":
                depth += 1
            elif self.s[j] == "]":
                depth -= 1
                if depth == 0:
                    out = self.s[self.i + 1:j]
                    self.i = j + 1
                    return out
            j += 1
        raise LimitParseError("unclosed bracket")

    # ---- grammar --------------------------------------------------------
    def parse_all(self):
        self._ws()
        if self.i >= self.n:
            raise LimitParseError("empty")
        expr = self._expr()
        self._ws()
        if self.i < self.n:
            raise LimitParseError("trailing text")
        return expr

    def _expr(self):
        left = self._term()
        while True:
            self._ws()
            ch = self.s[self.i] if self.i < self.n else ""
            if ch not in ("+", "-"):
                break
            self.i += 1
            right = self._term()
            left = left + right if ch == "+" else left - right
        return left

    def _starts_factor(self):
        self._ws()
        if self.i >= self.n:
            return False
        ch = self.s[self.i]
        if ch in "({":
            return True
        if ch.isdigit() or ch == ".":
            return True
        if ch.isalpha():
            return True
        if ch == "\\":
            return True
        return False

    def _term(self, stop_at_func=False):
        left = self._factor()
        while True:
            self._ws()
            ch = self.s[self.i] if self.i < self.n else ""
            if ch in ("*", "/"):
                self.i += 1
                right = self._factor()
                left = left * right if ch == "*" else left / right
                continue
            if stop_at_func and self._peek_command() in _FUNC_NAMES:
                break
            if not self._starts_factor():
                break
            # \cdot / \times / \div 也在这里吃掉
            if self._peek_command() in ("cdot", "times", "div"):
                cmd = self._read_command()
                right = self._factor()
                left = left * right if cmd in ("cdot", "times") else left / right
                continue
            right = self._factor()
            left = left * right
        return left

    def _factor(self):
        self._ws()
        sign = 1
        while True:
            ch = self.s[self.i] if self.i < self.n else ""
            if ch == "+":
                self.i += 1
                self._ws()
            elif ch == "-":
                sign = -sign
                self.i += 1
                self._ws()
            else:
                break
        base = self._power()
        return -base if sign < 0 else base

    def _power(self):
        base = self._atom()
        self._ws()
        while self.i < self.n and self.s[self.i] == "!":
            self.i += 1
            base = sp.factorial(base)
        self._ws()
        if self.i < self.n and self.s[self.i] == "^":
            self.i += 1
            exponent = self._factor()
            return sp.Pow(base, exponent)
        return base

    def _read_arg(self):
        """TeX 单参数：{...}；或无花括号的单个 token（1、x、\\pi、\\frac...）。
        ``\\frac18``、``\\frac\\pi2``、``\\sqrt2`` 是常见简写，不能让解析器直接失败。"""
        self._ws()
        if self.i >= self.n:
            raise LimitParseError("unexpected end")
        ch = self.s[self.i]
        if ch == "{":
            return _Parser(self._read_braced()).parse_all()
        if ch == "\\":
            return self._atom()
        if ch.isdigit():
            self.i += 1
            return sp.Integer(int(ch))
        if ch.isalpha():
            self.i += 1
            return sp.Symbol(ch)
        return self._atom()

    def _atom(self):
        self._ws()
        if self.i >= self.n:
            raise LimitParseError("unexpected end")
        ch = self.s[self.i]
        if ch == "{":
            group = self._read_braced()
            return _Parser(group).parse_all()
        if ch == "(":
            self.i += 1
            expr = self._expr()
            self._ws()
            if self.i >= self.n or self.s[self.i] != ")":
                raise LimitParseError("missing )")
            self.i += 1
            return expr
        if ch == "|":
            self.i += 1
            expr = self._expr()
            self._ws()
            if self.i >= self.n or self.s[self.i] != "|":
                raise LimitParseError("missing |")
            self.i += 1
            return sp.Abs(expr)
        if ch.isdigit() or ch == ".":
            return self._read_number()
        if ch.isalpha():
            for word, value in (("infty", sp.oo), ("pai", sp.pi), ("pi", sp.pi)):
                if self.s.startswith(word, self.i):
                    after = self.i + len(word)
                    if after >= self.n or not self.s[after].isalpha():
                        self.i = after
                        return value
            self.i += 1
            if ch == "e":
                return sp.E
            return sp.Symbol(ch)
        if ch == "\\":
            name = self._read_command()
            if name == "frac":
                num = self._read_arg()
                den = self._read_arg()
                return num / den
            if name == "sqrt":
                self._ws()
                root = sp.Integer(2)
                if self.i < self.n and self.s[self.i] == "[":
                    root_text = self._read_bracket()
                    root_expr = _Parser(root_text).parse_all()
                    if not root_expr.is_Integer or int(root_expr) < 2:
                        raise LimitParseError("bad sqrt index")
                    root = root_expr
                arg = self._read_arg()
                return sp.Pow(arg, sp.Integer(1) / root)
            if name == "pi":
                return sp.pi
            if name == "infty":
                return sp.oo
            if name in _FUNC_MAP or name == "arccot":
                return self._func_value(name)
            raise LimitParseError("unsupported command: " + name)
        raise LimitParseError("unexpected char: " + ch)

    def _read_number(self):
        start = self.i
        while self.i < self.n and self.s[self.i].isdigit():
            self.i += 1
        if self.i < self.n and self.s[self.i] == ".":
            self.i += 1
            while self.i < self.n and self.s[self.i].isdigit():
                self.i += 1
        token = self.s[start:self.i]
        if token == ".":
            raise LimitParseError("bad number")
        return sp.Rational(token) if "." in token else sp.Integer(token)

    def _func_arg(self):
        """函数参数只吸收紧邻的乘积，不越过外层显式运算符。

        ``\\sin x / x`` 的参数是 x，而不是 sin(x/x)；括号内的 ``\\sin(x/2)``
        仍由 ``_atom`` 的括号分支完整解析。
        """
        self._ws()
        if self._peek_command() in _FUNC_NAMES:
            return self._atom()
        left = self._factor()
        while True:
            self._ws()
            ch = self.s[self.i] if self.i < self.n else ""
            if ch in ("*", "/", "+", "-"):
                break
            cmd = self._peek_command()
            if cmd in ("cdot", "times", "div"):
                break
            if cmd in _FUNC_NAMES:
                break
            if not self._starts_factor():
                break
            right = self._factor()
            left = left * right
        return left

    def _func_value(self, name):
        self._ws()
        exponent = None
        if self.i < self.n and self.s[self.i] == "^":
            self.i += 1
            exponent = self._factor()
        arg = self._func_arg()
        value = sp.pi / 2 - sp.atan(arg) if name == "arccot" else _FUNC_MAP[name](arg)
        return sp.Pow(value, exponent) if exponent is not None else value


def _parse_strict(text):
    return _Parser(text).parse_all()


def parse_formula(text):
    """白名单解析 LaTeX/纯文本公式；失败返回 None，不抛异常。"""
    if not _ensure_sympy():
        return None
    try:
        return _parse_strict(text)
    except Exception:
        return None


def _has_single_limit(stem, options):
    text = str(stem or "") + "\n" + "\n".join(str(o) for o in (options or []))
    return len(_LIMIT_RE.findall(text)) == 1


def _skip_ws_and_limits(text, pos):
    n = len(text)
    while pos < n:
        if text[pos].isspace():
            pos += 1
            continue
        if text.startswith(r"\limits", pos):
            pos += len(r"\limits")
            continue
        break
    return pos


def _extract_limit(stem):
    """返回 (表达式文本, 变量名, 目标文本, 方向) 或 None。"""
    s = str(stem or "")
    if len(_LIMIT_RE.findall(s)) != 1:
        return None
    m = _LIMIT_RE.search(s)
    if not m:
        return None
    pos = _skip_ws_and_limits(s, m.end())
    if pos >= len(s) or s[pos] != "_":
        # 兼容省略下标的常见重要极限写法（\lim \tan x/x）；只在出现标准
        # 零比零原子时按 x→0 处理，普通无下标极限仍交回模型。
        rest = s[pos:]
        if not re.search(r"sin|tan|arcsin|ln|e\^|exp", rest):
            return None
        cuts = ["=", "＝", "的值为", "值为", "的极限", "等于", "选项", "只输出", "确定就"]
        cut_at = len(rest)
        for pat in cuts:
            idx = rest.find(pat)
            if idx >= 0:
                cut_at = min(cut_at, idx)
        blank = re.search(r"[_＿]{2,}", rest)
        if blank:
            cut_at = min(cut_at, blank.start())
        line_opt = re.search(r"\n\s*[A-DＡ-Ｄ][\.、:：)）]", rest)
        if line_opt:
            cut_at = min(cut_at, line_opt.start())
        expr_text = rest[:cut_at].strip().rstrip("。，；;,. \t\r\n")
        if not expr_text:
            return None
        return expr_text, "x", "0", None
    pos += 1
    while pos < len(s) and s[pos].isspace():
        pos += 1
    if pos >= len(s) or s[pos] != "{":
        return None
    depth = 1
    j = pos + 1
    while j < len(s):
        if s[j] == "{":
            depth += 1
        elif s[j] == "}":
            depth -= 1
            if depth == 0:
                break
        j += 1
    if j >= len(s):
        return None
    sub = _prepare(s[pos + 1:j])
    rest = s[j + 1:]

    parts = re.split(r"\\(?:to|rightarrow|longrightarrow)(?![A-Za-z])|→", sub, maxsplit=1)
    if len(parts) != 2:
        return None
    var_text = parts[0].strip()
    target_text = parts[1].strip()
    var_match = re.fullmatch(r"(?:\\mathrm\{)?([A-Za-z])(?:\})?", var_text)
    if not var_match:
        return None
    var_name = var_match.group(1)

    cuts = ["=", "＝", "的值为", "值为", "的极限", "等于", "选项", "只输出", "确定就"]
    cut_at = len(rest)
    for pat in cuts:
        idx = rest.find(pat)
        if idx >= 0:
            cut_at = min(cut_at, idx)
    blank = re.search(r"[_＿]{2,}", rest)
    if blank:
        cut_at = min(cut_at, blank.start())
    line_opt = re.search(r"\n\s*[A-DＡ-Ｄ][\.、:：)）]", rest)
    if line_opt:
        cut_at = min(cut_at, line_opt.start())
    expr_text = rest[:cut_at].strip().rstrip("。，；;,. \t\r\n")
    if not expr_text:
        return None
    return expr_text, var_name, target_text, None


def _parse_target(target_text, var_name):
    t = _prepare(target_text).strip()
    direction = None
    m = re.search(r"\^\s*\{?\s*([+-])\s*\}?\s*$", t)
    if m:
        direction = m.group(1)
        t = t[:m.start()].strip()
    compact = re.sub(r"\s+", "", t)
    if compact in (r"\infty", r"+\infty"):
        if direction:
            return None
        return "infinite", sp.oo, None
    if compact == r"-\infty":
        if direction:
            return None
        return "infinite", -sp.oo, None
    val = parse_formula(t)
    if val is None or val.free_symbols or not val.is_number:
        return None
    if val in (sp.oo, -sp.oo, sp.nan, sp.zoo):
        return None
    return "finite", val, direction


def _bad_limit_value(expr, allow_infinite):
    if not isinstance(expr, sp.Basic):
        return True
    if expr.free_symbols:
        return True
    if expr.has(sp.nan, sp.zoo, sp.Limit, sp.Piecewise, sp.I):
        return True
    if AccumBounds is not None and (isinstance(expr, AccumBounds) or expr.has(AccumBounds)):
        return True
    if expr in (sp.oo, -sp.oo):
        return not allow_infinite
    if expr.is_number is not True:
        return True
    if expr.is_real is False:
        return True
    if expr.is_finite is True:
        return False
    if expr.is_finite is False:
        return not allow_infinite
    return True


def _same_limit(left, right):
    try:
        return sp.simplify(left - right) == 0
    except Exception:
        return False


def _compute_limit(expr, var, target, kind, direction):
    try:
        if kind == "infinite":
            value = sp.limit(expr, var, target)
            if _bad_limit_value(value, True):
                return None, "bad_result"
            return sp.simplify(value), "ok"
        if direction in ("+", "-"):
            value = sp.limit(expr, var, target, direction)
            if _bad_limit_value(value, True):
                return None, "bad_result"
            return sp.simplify(value), "ok"
        left = sp.limit(expr, var, target, "-")
        right = sp.limit(expr, var, target, "+")
        if _bad_limit_value(left, False) or _bad_limit_value(right, False):
            return None, "two_sided_divergent_or_invalid"
        if not _same_limit(left, right):
            return None, "two_sided_mismatch"
        return sp.simplify(left), "ok"
    except Exception:
        return None, "error"


def _format_expr(expr, pai=False):
    if sp is None:
        return None
    try:
        if sp is not None and "StrPrinter" in globals() and StrPrinter is not None:
            class _LimitPrinter(StrPrinter):
                def _print_Pi(self, expr_):
                    return "pai" if pai else "π"

                def _print_Exp1(self, expr_):
                    return "e"

                def _print_Infinity(self, expr_):
                    return "∞"

                def _print_NegativeInfinity(self, expr_):
                    return "-∞"

                def _print_Rational(self, expr_):
                    if expr_.q == 1:
                        return str(expr_.p)
                    return "%s/%s" % (expr_.p, expr_.q)

                def _print_exp(self, expr_):
                    return "e^{%s}" % self._print(expr_.args[0])

                def _print_log(self, expr_):
                    return "ln(%s)" % self._print(expr_.args[0])

                def _print_Abs(self, expr_):
                    return "|%s|" % self._print(expr_.args[0])

                def _print_Pow(self, expr_):
                    base, exponent = expr_.as_base_exp()
                    if exponent == sp.Rational(1, 2):
                        return "sqrt(%s)" % self._print(base)
                    if exponent == sp.Rational(-1, 2):
                        return "1/sqrt(%s)" % self._print(base)
                    b = self._print(base)
                    e = self._print(exponent)
                    if any(ch in e for ch in "+-/"):
                        e = "{%s}" % e
                    return "%s^%s" % (b, e)

            out = _LimitPrinter().doprint(expr)
        else:  # pragma: no cover
            out = sp.sstr(expr)
        out = out.replace("*", "").replace(" ", "")
        if "**" in out:
            return None
        return out
    except Exception:
        return None


def _option_to_expr(text):
    s = str(text or "").strip()
    s = re.sub(r"^\s*[A-DＡ-Ｄ]\s*[\.、:：)）]\s*", "", s)
    s = s.rstrip("。，；;,. ")
    return parse_formula(s)


def _option_letter(value, options):
    hits = []
    for i, opt in enumerate(options):
        ov = _option_to_expr(opt)
        if ov is None or ov.free_symbols:
            continue
        matched = False
        if value in (sp.oo, -sp.oo):
            matched = ov == value
        else:
            try:
                matched = sp.simplify(ov - value) == 0
            except Exception:
                matched = False
        if matched:
            hits.append(chr(65 + i))
    if len(hits) == 1:
        return hits[0]
    return None


def solve_local(stem, options=None, content=None):
    """在本进程内解析+求解，返回 dict（不含耗时/超时）。生产 worker 也调它。"""
    empty = {"ok": False, "answer": None, "reason": "not_limit"}
    if not _ensure_sympy():
        return {"ok": False, "answer": None, "reason": "sympy_missing"}
    options = [str(o) for o in (options or [])]
    if not _has_single_limit(stem, options):
        return empty
    # 多命题/验证等式类题不猜答案，交回原链路。
    if re.search(r"验证|证明|是否成立|是否正确|是否存在|下列.*?(?:正确|错误|成立)", str(stem or "")):
        return empty
    extracted = _extract_limit(stem)
    if extracted is None:
        return {"ok": False, "answer": None, "reason": "parse_failed"}
    expr_text, var_name, target_text, _ = extracted
    expr = parse_formula(expr_text)
    if expr is None:
        return {"ok": False, "answer": None, "reason": "parse_failed"}
    target = _parse_target(target_text, var_name)
    if target is None:
        return {"ok": False, "answer": None, "reason": "target_failed"}
    kind, target_value, direction = target
    var = sp.Symbol(var_name)
    value, reason = _compute_limit(expr, var, target_value, kind, direction)
    if value is None:
        return {"ok": False, "answer": None, "reason": reason}
    if _bad_limit_value(value, True):
        return {"ok": False, "answer": None, "reason": "bad_result"}

    has_choice = bool(options) or "【单选题】" in str(content or "") or "【多选题】" in str(content or "")
    if has_choice:
        if not options:
            return {"ok": False, "answer": None, "reason": "no_options"}
        letter = _option_letter(value, options)
        if letter is None:
            return {"ok": False, "answer": None, "reason": "no_unique_option"}
        return {"ok": True, "answer": letter, "reason": "ok"}
    pai = bool(re.search(r"(?<![A-Za-z])pai(?![A-Za-z])", str(content or stem or ""), re.I))
    formatted = _format_expr(value, pai=pai)
    if not formatted:
        return {"ok": False, "answer": None, "reason": "format_failed"}
    return {"ok": True, "answer": formatted, "reason": "ok"}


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
    """常驻单 worker：sympy 只导入一次；请求串行，硬超时后 kill 并后台重建。"""

    def __init__(self, command=None):
        self._command = list(command) if command is not None else None
        self._slot = None
        self._standby = None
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
                                       name="ocs-limit-reader", daemon=True)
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

    @staticmethod
    def _usable(slot):
        return slot is not None and not slot.dead.is_set() and slot.proc.poll() is None

    def _ensure_standby_locked(self):
        if self._closing or self._disabled:
            return None
        slot = self._standby
        if self._usable(slot):
            return slot
        if slot is not None:
            self._standby = None
            self._kill(slot)
        self._standby = self._spawn_locked()
        return self._standby

    def ensure_started(self):
        with self._start_lock:
            if self._closing or self._disabled:
                return None
            slot = self._slot
            if not self._usable(slot):
                if slot is not None:
                    self._slot = None
                    self._kill(slot)
                standby = self._standby
                if self._usable(standby):
                    # 上一次 kill/异常退出时，已预热的 spare 直接顶上。
                    self._standby = None
                    self._slot = standby
                    slot = standby
                else:
                    slot = self._spawn_locked()
                    self._slot = slot
            self._ensure_standby_locked()
            return slot

    def warmup(self, timeout=5.0, include_standby=True):
        started = time.perf_counter()
        limit = max(0.0, float(timeout))
        slot = self.ensure_started()
        if slot is None or slot.unavailable:
            return False
        if not slot.ready.wait(limit):
            return False
        if not self._usable(slot) or slot.unavailable:
            return False
        if include_standby:
            with self._start_lock:
                standby = self._standby
            if standby is not None and not standby.unavailable:
                remaining = max(0.0, limit - (time.perf_counter() - started))
                if not standby.ready.wait(remaining):
                    return False
                if not self._usable(standby) or standby.unavailable:
                    return False
        return True

    def _invalidate(self, slot, restart=True):
        with self._start_lock:
            if self._slot is slot:
                self._slot = None
                standby = self._standby
                if (not self._closing and not self._disabled
                        and self._usable(standby)):
                    self._standby = None
                    self._slot = standby
        self._kill(slot)
        if restart and not self._closing and not self._disabled:
            threading.Thread(target=self.ensure_started, daemon=True,
                             name="ocs-limit-restart").start()

    def close(self):
        with self._start_lock:
            self._closing = True
            slots = [self._slot, self._standby]
            self._slot = None
            self._standby = None
        for slot in slots:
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
if __name__ != "__main__" and not os.environ.get("OCS_LIMIT_NO_PREWARM"):
    # 进程导入时就把 worker（含 sympy 与 round8 子模块）预热好；worker 自身不递归起 worker。
    # OCS_LIMIT_NO_PREWARM=1 供其他常驻 worker 复用解析器时避免嵌套再起一个 limit worker。
    try:
        _POOL.ensure_started()
        _POOL.warmup(10.0)
    except Exception:
        pass


def _run_worker(payload, timeout):
    """兼容旧调用名：不再每次起子进程，而是复用常驻 worker。"""
    return _POOL.request(payload, timeout)


def warmup(timeout=5.0):
    """等待常驻 worker 就绪（测试用；生产在导入时后台预热，不阻塞）。"""
    return _POOL.warmup(timeout)


def compute_round8_local(q):
    """worker 内执行第八轮计算；结果必须 JSON 化。"""
    try:
        import round8_extra
        result = round8_extra.compute(q)
    except Exception:
        return {"ok": False, "value": None, "reason": "round8_error"}
    if not isinstance(result, dict) or not result.get("ok"):
        return {"ok": False, "value": None, "reason": "round8_none"}
    if "judge" in result:
        return {"ok": True, "judge": bool(result.get("judge")), "reason": "ok"}
    return {"ok": True, "value": result.get("value"), "reason": "ok"}


def solve_round8(q, timeout=DEFAULT_TIMEOUT):
    """第八轮安全入口：复用常驻 sympy worker，硬超时。"""
    started = time.perf_counter()
    if len(str(q or "")) > MAX_TEXT_LEN:
        return {"ok": False, "value": None, "reason": "too_long"}
    try:
        budget = min(max(float(timeout), 0.05), MAX_TIMEOUT)
    except (TypeError, ValueError):
        budget = DEFAULT_TIMEOUT
    payload = {"kind": "round8", "q": str(q or "")}
    result = _run_worker(payload, budget)
    # 冷启动或超时重建时，worker 可能正在导入 sympy/预热。首请求只等
    # 0.25s 就返回 warming；这里必须在剩余预算内等到 ready，不能固定
    # 1.5s 后放弃，否则重建后的相邻两题会误返回 None。
    for _ in range(3):
        if result.get("reason") != "warming":
            break
        remaining = budget - (time.perf_counter() - started)
        if remaining <= 0:
            break
        try:
            ready = _POOL.warmup(remaining, include_standby=False)
        except Exception:
            ready = False
        if not ready:
            break
        remaining = budget - (time.perf_counter() - started)
        if remaining <= 0:
            break
        result = _run_worker(payload, remaining)
    result.setdefault("value", None)
    result["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
    return result


def solve_limit(stem, options=None, content=None, timeout=DEFAULT_TIMEOUT):
    """安全入口：候选检测 + 常驻 worker 硬超时；返回 {ok, answer, reason, elapsed_ms}。"""
    started = time.perf_counter()
    options = [str(o) for o in (options or [])]
    if len(str(stem or "")) > MAX_TEXT_LEN or not _has_single_limit(stem, options):
        return {"ok": False, "answer": None, "reason": "not_limit",
                "elapsed_ms": int((time.perf_counter() - started) * 1000)}
    try:
        budget = min(max(float(timeout), 0.05), MAX_TIMEOUT)
    except (TypeError, ValueError):
        budget = DEFAULT_TIMEOUT
    payload = {
        "stem": str(stem or ""),
        "options": options,
        "content": str(content if content is not None else stem or ""),
    }
    result = _run_worker(payload, budget)
    result["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
    return result


def _worker_main():
    out = sys.stdout.buffer
    if not _ensure_sympy():
        out.write((json.dumps({"ready": False, "reason": "sympy_missing"}) + "\n").encode("utf-8"))
        out.flush()
        return
    # 让 round8_extra 里的 `from limit_extra import parse_formula` 命中当前
    # __main__ 模块，避免在 worker 内再导入一份 limit_extra 甚至嵌套起 worker。
    try:
        sys.modules.setdefault("limit_extra", sys.modules[__name__])
    except Exception:
        pass
    # 先预热 sympy 的 limit/integrate/dsolve/series 等子模块，再宣告 ready，
    # 使用户第一次提问不会因 worker 冷启动得到 warming/None。
    try:
        import round8_extra
        round8_extra.prewarm()
    except Exception:
        pass
    out.write((json.dumps({"ready": True}) + "\n").encode("utf-8"))
    out.flush()
    for raw in sys.stdin.buffer:
        raw = raw.strip()
        if not raw:
            continue
        try:
            payload = json.loads(raw.decode("utf-8"))
            if payload.get("kind") == "round8":
                result = compute_round8_local(payload.get("q", ""))
            else:
                result = solve_local(payload.get("stem", ""), payload.get("options"),
                                     payload.get("content"))
        except Exception:
            result = {"ok": False, "answer": None, "reason": "worker_internal_error"}
        try:
            out.write((json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8"))
            out.flush()
        except Exception:
            break


__all__ = ["DEFAULT_TIMEOUT", "LimitParseError", "parse_formula", "solve_limit",
           "solve_local", "solve_round8", "warmup"]


if __name__ == "__main__":
    if WORKER_FLAG in sys.argv:
        _worker_main()
