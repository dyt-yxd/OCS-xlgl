# -*- coding: utf-8 -*-
"""
数学/计算题处理：
- is_math 判断是否为数学/计算题
- build_cot 把题目包装成“分步推理”提示
- extract_final 提取“答案：”后的最终答案
- clean_latex 清洗 LaTeX / 格式符号，转成纯文本
"""
import re

# 强数学标记：出现即判数学（LaTeX 结构、数学符号、明确数学术语）
STRONG_MARKS = [
    "^{", "_{", "\\frac", "\\dfrac", "dy/dx", "d/dx", "√", "∫", "∂", "π", "∑",
    "lim", "导数", "求导", "积分", "切线", "偏导", "参数方程", "极限", "微分", "分式",
    "\\begin", "\\left", "\\right", "\\cdot", "\\ln", "\\pi", "\\prime", "\\vert",
]
# 弱标记：代码/英语里也常见，单独出现不足以判数学，需数学模式或多个共现
WEAK_WORDS = ["cos", "sin", "tan", "ln", "exp", "log", "函数", "方程", "e^", "x^"]
# 代码语境：C 语言等题目里 ^ 是异或、_ 是标识符、函数/ log 是编程概念，应排除
CODE_HINTS = [
    "c语言", "c 语言", "printf", "scanf", "#include", "main", "int ", "char ", "void",
    "return", "程序", "编译", "变量", "语句", "运算符", "代码", "java", "python",
]
# 紧凑幂/下标模式（无空格）：x^2、e^x、a_1、a_{...}；排除带空格的异或 a ^ b 与字母间下划线 user_name
POWER_RE = re.compile(r"[A-Za-z0-9)\]]\^[A-Za-z0-9\\{(]")
SUBSCRIPT_RE = re.compile(r"[A-Za-z0-9)\]]_(?:\d|\{)")

# 任意 LaTeX 命令（反斜杠+至少两个字母），如 \frac \begin \ln
LATEX_CMD_RE = re.compile(r"\\[a-zA-Z]{2,}")

# 自然语言里的裸算式（数字 运算符 数字），不含连字符“-”以避免把日期 2026-11-12 误判
ARITH_RE = re.compile(r"\d+\s*[+×*/]\s*\d+")
# 中文运算符算式（数字+加/减/乘/除+数字），如“40加38等于多少”。
# 要求运算符两侧紧邻数字，避免误伤“加拿大/加油/乘客/除非”等含同字的非算术词
CHINESE_ARITH_RE = re.compile(r"\d+\s*[加减乘除]\s*\d+")
# 减法算式（数字-数字）单独识别：用边界排除多段连字符的日期/编号（2026-11-12、100-200-300），
# 让“54-29 等于多少”这类不带“计算”二字的减法题也能走分步推理
SUBTRACT_RE = re.compile(r"(?<![\d-])\d+\s*-\s*\d+(?!\d)(?!\s*-\s*\d)")
# 计算/算术语境词：出现即说明需要精确计算，应走分步推理而非直接心算
ARITH_WORDS = ["计算", "加法", "减法", "乘法", "除法", "偶数", "奇数",
               "余数", "等式", "最大", "最小"]

def _arith_word_hit(s):
    """精确匹配计算语境词，排除名词子串误伤：
    “计算机/计算器”里的“计算”、“最大化/最小化”里的“最大/最小”都不是要做计算。"""
    for w in ARITH_WORDS:
        if w == "计算":
            if re.search(r"计算(?!机|器)", s):
                return True
        elif w in ("最大", "最小"):
            # “最大的洋/最大的洲/最大的沙漠”是常识题，不做计算；
            # 只有带数值或数量语义（值/数/公约/公倍/元/个）时才算数学题
            if re.search(w + r"(?!化)", s) and (
                    re.search(r"\d", s) or any(k in s for k in
                    ("值", "数", "公约", "公倍", "元", "度", "厘米", "米"))):
                return True
        elif w in s:
            return True
    return False

def _has_term(low, term):
    """英文标记按整词匹配，避免 lim 命中 limit、sin 命中 Since、log 命中 catalog。"""
    t = term.lower()
    if re.fullmatch(r"[a-z]+", t):
        return re.search(r"(?<![a-z])" + re.escape(t) + r"(?![a-z])", low) is not None
    return t in low

def is_math(content):
    s = str(content)
    low = s.lower()
    is_code = any(h in low for h in CODE_HINTS)
    # 代码语境：只认强 LaTeX 标记（代码题几乎不会出现），弱标记一律不判
    if is_code:
        return any(_has_term(low, m) for m in STRONG_MARKS) or bool(LATEX_CMD_RE.search(s))
    if any(_has_term(low, m) for m in STRONG_MARKS):
        return True
    if LATEX_CMD_RE.search(s):
        return True
    if POWER_RE.search(s) or SUBSCRIPT_RE.search(s):
        return True
    # 自然语言算术/计算：裸算式或计算语境词，需走分步推理避免直答心算错误
    if ARITH_RE.search(s):
        return True
    if CHINESE_ARITH_RE.search(s):
        return True
    if SUBTRACT_RE.search(s):
        return True
    if _arith_word_hit(s):
        return True
    # 非代码语境：多个弱词共现才判（如“函数 f(x)=ln x”）
    return sum(1 for w in WEAK_WORDS if _has_term(low, w)) >= 2

def parse_question(content):
    """从 OCS 拼装的 content 中拆出纯题目和选项。"""
    q, opts = content, ""
    if "题目：" in content:
        after = content.split("题目：", 1)[1]
        if "选项：" in after:
            q = after.split("选项：", 1)[0].strip()
            o = after.split("选项：", 1)[1]
            for mark in ["只输出", "确定就"]:
                if mark in o:
                    o = o.split(mark)[0]
            opts = o.strip()
        else:
            q = after.strip()
    return q, opts

# 简单 LaTeX 命令到纯文本的映射（符号/函数名/希腊字母），长命令需优先匹配
LATEX_SYMBOL_MAP = {
    "\\ln": "ln", "\\sin": "sin", "\\cos": "cos", "\\tan": "tan",
    "\\log": "log", "\\exp": "exp", "\\lim": "lim",
    "\\alpha": "α", "\\beta": "β", "\\gamma": "γ", "\\theta": "θ",
    "\\lambda": "λ", "\\mu": "μ", "\\sigma": "σ", "\\omega": "ω",
    "\\phi": "φ", "\\delta": "δ", "\\varepsilon": "ε", "\\epsilon": "ε",
    "\\pi": "π", "\\infty": "∞", "\\leq": "≤", "\\geq": "≥",
    "\\le": "≤", "\\ge": "≥", "\\neq": "≠", "\\ne": "≠",
    "\\pm": "±", "\\cdot": "*", "\\times": "*", "\\div": "/",
    "\\cup": "∪", "\\cap": "∩",
    "\\degree": "°", "\\circ": "°", "\\ldots": "...", "\\cdots": "...",
    "\\int": "∫", "\\sum": "Σ", "\\partial": "∂", "\\to": "→",
    "\\quad": " ", "\\qquad": " ",
    "\\limits": "", "\\nolimits": "",
}


def _is_single_latex_atom(s):
    """根号/指数内部是否已是单原子，单原子不再加括号以保持既有输出。"""
    s = str(s).strip()
    return bool(re.fullmatch(r"\d+(?:\.\d+)?|[A-Za-z]|[α-ωΑ-Ωπ∞]", s))


def _is_simple_exp_term(s):
    """指数是单个项（含负号、乘积/除法的简单写法）时保持旧输出，
    不额外加括号；和式、复杂分式才加括号（e^{x+1} -> e^(x+1)）。"""
    s = str(s).strip()
    # 保留旧行为：单个数字/字母、字母项、以及 -1/3、-2/pai 这类简单分式不加括号；
    # 但 2x 这类“数字×变量”必须加括号，否则 e^{2x} 会被压成 e^2x。
    return bool(re.fullmatch(
        r"-?(?:"
        r"\d+(?:\.\d+)?(?:/[A-Za-z0-9α-ωΑ-Ωπ]+)?"
        r"|[A-Za-zα-ωΑ-Ωπ][A-Za-z0-9α-ωΑ-Ωπ]*(?:/[A-Za-z0-9α-ωΑ-Ωπ]+)?"
        r")",
        s,
    ))


def _convert_matrix_envs(s):
    """把常见 LaTeX 矩阵环境转成统一的 [a,b;c,d]，避免残留 & 和 \\\\。"""
    def repl(m):
        body = m.group(2)
        rows = re.split(r"\\\\", body)
        clean_rows = []
        for row in rows:
            cells = [c.strip() for c in row.split("&")]
            if cells:
                clean_rows.append(",".join(cells))
        return "[" + ";".join(clean_rows) + "]"
    return re.sub(r"\\begin\s*\{(pmatrix|bmatrix|Bmatrix|vmatrix|Vmatrix|matrix)\}"
                  r"(.*?)\\end\s*\{\1\}", repl, s, flags=re.S)

def _read_latex_group(s, i):
    """从 i 处读取一个 LaTeX {...} 分组，返回 (内部文本, 结束后下标)；失败返回 (None, i)。"""
    n = len(s)
    while i < n and s[i].isspace():
        i += 1
    if i >= n or s[i] != "{":
        return None, i
    depth = 0
    start = i + 1
    j = i
    while j < n:
        if s[j] == "{":
            depth += 1
        elif s[j] == "}":
            depth -= 1
            if depth == 0:
                return s[start:j], j + 1
        j += 1
    return None, i


def _convert_frac_sqrt(s):
    """递归转换 \\frac 与 \\sqrt，直到任意嵌套都稳定处理。

    先处理命令本身，再递归处理分子/分母/根号内部，避免嵌套花括号导致
    外层 frac 匹配不到、最后把命令名当成普通文本残留（如 frac√22）。
    """
    out = []
    i = 0
    n = len(s)
    while i < n:
        mf = re.match(r"\\(?:d|t|c)?frac(?![A-Za-z])", s[i:])
        if mf:
            j = i + len(mf.group(0))
            num, j2 = _read_latex_group(s, j)
            if num is not None:
                den, j3 = _read_latex_group(s, j2)
                if den is not None:
                    out.append("(" + _convert_frac_sqrt(num) + ")/("
                               + _convert_frac_sqrt(den) + ")")
                    i = j3
                    continue
        ms = re.match(r"\\sqrt(?![A-Za-z])", s[i:])
        if ms:
            j = i + len(ms.group(0))
            while j < n and s[j].isspace():
                j += 1
            index = None
            if j < n and s[j] == "[":
                k = s.find("]", j + 1)
                if k != -1:
                    index = s[j + 1:k].strip()
                    j = k + 1
            inner, j2 = _read_latex_group(s, j)
            if inner is not None:
                conv = _convert_frac_sqrt(inner)
                if index:
                    out.append("∛" if index == "3" else ("√[" + index + "]"))
                else:
                    out.append("√")
                if _is_single_latex_atom(conv):
                    out.append(conv)
                else:
                    out.append("(" + conv + ")")
                i = j2
                continue
        out.append(s[i])
        i += 1
    return "".join(out)


def clean_latex(text):
    # None/空 安全返回空串，与 extract_final 口径一致，避免输出字符串 "None"
    s = str(text or "")
    # 矩阵环境先转成统一的 [a,b;c,d]，再剥其它环境名（否则 & 与 \\ 会残留）
    s = _convert_matrix_envs(s)
    # 环境包裹：\begin{cases}...\end{cases} 直接去掉环境名，避免残留 begin/end
    s = re.sub(r"\\begin\s*\{[^{}]*\}|\\end\s*\{[^{}]*\}", " ", s)
    # 换行命令 \\ 先变成中文分号（LaTeX 表格/分段）
    s = s.replace("\\\\", "；")
    # 分式/根式递归转换：先处理命令再递归内部，避免嵌套时漏掉外层 frac。
    # \frac{a}{b} -> (a)/(b)，\sqrt{x} -> √x，\sqrt[3]{x} -> ∛x。
    s = _convert_frac_sqrt(s)
    # 无括号简写 \frac12 -> (1)/(2)（标准花括号形式已在上面循环处理）
    s = re.sub(r"\\[dt]?frac\s*([A-Za-z0-9.]+)([A-Za-z0-9.]+)", r"(\1)/(\2)", s)
    # 字体/文本命令：只保留花括号里的内容（\mathrm{d}x -> dx）
    s = re.sub(r"\\operatorname\*", r"\\operatorname", s)
    for _ in range(100000):
        m = re.search(r"\\(?:mathrm|mathbf|mathit|mathsf|operatorname|text(?:bf|it|rm)?)\s*\{([^{}]*)\}", s)
        if not m:
            break
        s = s[:m.start()] + m.group(1) + s[m.end():]
    # 盒子、文本、帽子、横线、括号、向量
    s = re.sub(r"\\boxed\s*\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\text\s*\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:hat|bar|overline|underline|vec)\s*\{([^{}]*)\}", r"\1", s)
    # 二项式系数 -> C(n,k)
    s = re.sub(r"\\(?:d|t)?binom\s*\{([^{}]*)\}\s*\{([^{}]*)\}",
               r"C(\1,\2)", s)
    s = s.replace("\\left", "").replace("\\right", "")
    # 函数命令前若紧贴字母/数字/右括号（如 a\cos x、\frac{1}{3}\cos 3x），先补空格，
    # 否则直接替换会粘成 acosx 这类新变量，改变原式含义。
    s = re.sub(
        r"(?<=[A-Za-z0-9\)\]\}])(?=\\(?:ln|sin|cos|tan|cot|sec|csc|log|exp|lim)(?![A-Za-z]))",
        " ",
        s,
    )
    # 符号/函数命令映射：长命令优先，避免 \leq 被 \le 抢先
    for cmd in sorted(LATEX_SYMBOL_MAP, key=len, reverse=True):
        s = s.replace(cmd, LATEX_SYMBOL_MAP[cmd])
    # 偏导记号收紧：∂ f -> ∂f，便于 (∂f)/(∂x) 解析
    s = re.sub(r"∂\s+", "∂", s)
    # 指数花括号分组：e^{x+1} -> e^(x+1)，单原子 e^{x} -> e^x 保持既有输出
    s = re.sub(
        r"\^\s*\{([^{}]*)\}",
        lambda m: ("°" if m.group(1).strip() == "°"
                   else "^" + (
                       m.group(1).strip()
                       if (_is_single_latex_atom(m.group(1))
                           or _is_simple_exp_term(m.group(1)))
                       else "(" + m.group(1).strip() + ")")),
        s,
    )
    # 间距命令
    s = re.sub(r"\\[,;!:\s]", "", s)
    # 去掉公式定界符与 markdown 加粗
    for d in ["\\(", "\\)", "\\[", "\\]", "$$", "$", "**", "`", "\u3000"]:
        s = s.replace(d, "")
    # 兜底：任何残留反斜杠命令去掉反斜杠保留名称，并清理孤立花括号，确保不残留 LaTeX
    s = re.sub(r"\\([a-zA-Z]+)", r"\1", s)
    # 兜底 2：转义字符 \{ \} \_ \% \& 等直接去反斜杠（花括号随后统一删除）
    s = s.replace("\\", "")
    s = s.replace("{", "").replace("}", "")
    # 简单分子分母去括号：(a)/(b) -> a/b（a、b 不含括号或运算符）
    s = re.sub(r"\(([^()+\-*/ ]+)\)/\(([^()+\-*/ ]+)\)", r"\1/\2", s)
    # 分母为 1 的分数简化：(a)/(1) -> a，a/1 -> a
    s = re.sub(r"\(([^()]*)\)/\(1\)", r"\1", s)
    s = re.sub(r"(-?\d+(?:\.\d+)?)/1(?!\d)", r"\1", s)
    # 负数字分子括号：(-a)/b -> -a/b
    s = re.sub(r"\(-(\d+)\)/", r"-\1/", s)
    # 孤立的简单括号 (a) -> a；负向后顾保证不删除紧跟函数名的调用括号 exp(x)，
    # 以及导数记号 f'(x_0)、f''(x_0) 里的括号（去掉会让极值充分条件等规则失配）
    s = re.sub(r"(?<![A-Za-z0-9_'√∛^])\(([+\-]?\w+)\)(?![/\w])", r"\1", s)
    # 多余的包裹括号（单分子/分母）简化
    s = re.sub(r"\s+", " ", s).strip()
    return s

# 开头明确答案标记：【答案】B / 答案：ABC / **答案：B**（捕获字母串，兼容多选连写）
ANSWER_HEAD_RE = re.compile(r"^\s*[*【\s]*答案[】\s：:是为]*\**\s*([A-Za-z]+)")
# 带语境的结论：“答案是B / 正确答案：ACD / 故选 B”
LETTER_CTX_RE = re.compile(r"(?:正确答案|答案是|答案为|答案：|应选|故选|因此选|选择)[】\s是：:为]*\**\s*([A-Za-z]+)")
# 选项标记：“B. / B、 / B) / **B.”
LETTER_MARK_RE = re.compile(r"\**\s*([A-Za-z])\s*[\.、\)）]")

def extract_letter(text, valid=None):
    """模型啰嗦时，从大段解释里兜底提取选项字母（单选单字母、多选连写）；valid 为合法字母集合。
    优先级：纯字母列表 > 开头明确答案 > 语境结论 > 选项标记 > 孤立字母；超范围字母自动剔除。"""
    s = str(text)

    def keep(letters):
        up = "".join(letters).upper()
        if valid:
            up = "".join(c for c in up if c in valid)
        # 去重但保持出现顺序，避免 "A. ... A. ..." 返回 "AA"
        return "".join(dict.fromkeys(up))

    # 0) 纯字母列表：A B C / A,B,C / A、B、C / A#B#C / 答案：A,B,C（分隔符含空格）
    m = re.fullmatch(r"\s*(?:答案[：:]\s*)?([A-Za-z](?:\s*[,，、;；/# ]\s*[A-Za-z])+)\s*", s)
    if m:
        cand = keep(re.findall(r"[A-Za-z]", m.group(1)))
        if cand:
            return cand

    # 捕获到的字母串必须全部落在合法范围内，否则是英文单词（Correct/Beijing），整段丢弃
    def capture_ok(group):
        up = group.upper()
        if valid and any(c not in valid for c in up):
            return None
        return keep(up)

    m = ANSWER_HEAD_RE.search(s)
    if m:
        cand = capture_ok(m.group(1))
        if cand:
            return cand
    ctx = LETTER_CTX_RE.findall(s)
    if ctx:
        cand = capture_ok(ctx[-1])
        if cand:
            return cand
    marks = LETTER_MARK_RE.findall(s)
    if marks:
        cand = keep(marks)
        if cand:
            return cand
    letters = [c.upper() for c in re.findall(r"\b([A-Za-z])\b", s)]
    if valid:
        letters = [c for c in letters if c in valid]
    return letters[-1] if letters else None

def extract_final(text):
    """提取模型最终答案，支持多空；输入为空/None 安全返回空字符串，不崩溃。"""
    s = str(text or "")

    def _clean_line(line):
        # 去掉可能残留的“答案：”前缀，再按 # / 括号外的中文逗号 / 换行分多空
        line = re.sub(r"^.*答案[：:]\s*", "", line).strip()
        parts = []
        buf = []
        depth = 0
        openers = "([{（【"
        closers = ")]}）】"
        for ch in line:
            if ch in openers:
                depth += 1
            elif ch in closers and depth > 0:
                depth -= 1
            if ch in "#\n" or (ch == "，" and depth == 0):
                parts.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
        parts.append("".join(buf))
        cleaned = [clean_latex(p) for p in parts]
        cleaned = [c for c in cleaned if c and c not in ["**", "***"]]
        return "#".join(cleaned)

    matches = re.findall(r"答案[：:]\s*([^\n]+)", s)
    if matches:
        # 模型偶会在正确答案后再写一行纯占位符（如复读题目里的“# #”）；
        # 从后往前取第一个清洗后非空的答案行，避免无效末行覆盖前面的有效答案
        for m in reversed(matches):
            cand = _clean_line(m)
            if cand:
                return cand
        raw = matches[-1].strip()
    else:
        lines = [l.strip() for l in s.splitlines() if l.strip()]
        if not lines:
            return ""
        raw = lines[-1]
    cand = _clean_line(raw)
    if cand:
        return cand
    # 兜底：先去掉“答案：”前缀再清洗，避免空答案行残留“答案：”字样
    stripped = re.sub(r"^.*答案[：:]\s*", "", raw).strip()
    return clean_latex(stripped)

def build_cot(content):
    """把题目包装成分步推理提示，最后强制以“答案：”输出。
    平衡版：保留关键正确性保护（正负号/移项翻转/等价判断/字母位置），
    要求简要推导、控制篇幅，避免冗长逐项展开导致响应过慢触发 OCS 超时。"""
    q, opts = parse_question(content)
    has_opt = bool(opts)
    is_judge = "【判断题】" in content
    base = (
        "你是严谨的大学答题助手。请简要分步推导：写清关键公式和中间量，代入数值，"
        "注意检查正负号并约分，控制篇幅，不要展开冗长过程。\n"
        "需要移项合并（如隐函数求导合并 y'）时，移过等号的项必须翻转正负号，"
        "提取公因子后回代检查分子、分母的符号，防止把减号误写成加号。\n"
        "题目：" + q + "\n"
    )
    if is_judge:
        # 判断题：先核对等式/陈述是否成立，最后只输出“对/错”，不要把计算结果当答案
        base += (
            "这是判断题：先计算或核对等式两边是否相等、陈述是否成立，再据此下判断。\n"
            "最后另起一行，以 '答案：' 开头只写一个字——成立写“对”，不成立写“错”，"
            "不要写数字、计算结果或其他任何内容。"
        )
        return base
    if has_opt:
        base += "选项：\n" + opts + "\n"
        base += (
            "对比选项时主动做代数化简（运用交换律、通分、展开、合并同类项），"
            "判断两个式子是否数学上等价，而不是逐字符比较；例如分母里 a+b 与 b+a 完全相同。\n"
            "本题各选项中恰有一个正确，禁止输出“无正确选项/无匹配/都不正确”之类的话；"
            "若觉得都不匹配，重新化简后选与你结果等价的那一个。\n"
        )
        base += (
            "最后另起一行，以 '答案：' 开头只写一个正确选项字母。写完务必核对："
            "该字母必须是正确选项在题目中的真实位置（第1个=A，第2个=B，第3个=C，第4个=D），不要写错位置。"
        )
    else:
        base += ("若有多个空格，分别给出答案，用 # 分隔。\n"
                 "最后另起一行，以 '答案：' 开头只给最终结果（分数用 a/b 格式，整数写整数，不要 LaTeX）。")
    return base


def is_code(content):
    """识别 C/Java/Python 等编程语境题，用于启用代码规则分步提示。"""
    low = str(content).lower()
    return any(h in low for h in CODE_HINTS)


def build_code_cot(content):
    """代码类单选题轻量分步提示：强制按编程语言规则推演，纠正日常/数学直觉，
    简要控制篇幅，避免响应过慢。最后只输出一个选项字母。
    默认按 C 规则；题面写了 Python 时务必走 build_code_choice_cot(content, "python")，
    否则 C 的"整数截断"规则会把 5/2 答成 2.0/2（Python 真除法是 2.5）。"""
    q, opts = parse_question(content)
    base = (
        "你是严谨的大学编程答题助手。这是代码题，必须严格按 C 语言规则推演，"
        "不能用日常或数学直觉。先简要分步算，控制篇幅，不要展开冗长过程。\n"
        "重点核对这些易错规则：\n"
        "1. 运算符优先级：括号优先，先乘、除、取模，后加、减；不要一律从左到右。\n"
        "2. 两个整数相除结果向零截断：7/2=3、10/3=3，不四舍五入。% 是直接求余数，"
        "7%3 就是 1，不要先算 7/3 再对结果取模（那是错的）。\n"
        "3. 整数运算先按整数算完再转类型：5/2 赋给 double 仍是 2.0，不是 2.5。\n"
        "4. char 字符参与运算按 ASCII 整数值：'A'=65，'A'+1=66。\n"
        "5. 自增++、自减--注意前缀先用新值、后缀先用旧值；逻辑/比较运算结果只有 0 或 1。\n"
        "6. 二维数组下标规则：int a[m][n] 第一维合法范围 0~m-1，第二维 0~n-1，越界即错误。"
        "题目选项里出现“第几行/第几个”时，一律从 1 开始数：a[0] 是第 1 行、a[1] 是第 2 行、"
        "a[2] 是第 3 行。写“a[i] 表示第 i 行”是错误说法（i 是下标不是行号），"
        "a[1] 必须说成“第 2 行的首地址”，看见“第 1 行”的选项就是错的。\n"
        "7. 数组只初始化一部分时，其余元素自动为 0，不是随机值：int a[5]={1,2,3} 里 a[3]=0。\n"
        "8. strlen 数的是实际字符个数，绝不含结尾 '\\0'；sizeof 算的是总字节数含 '\\0'。"
        "char s[]=\"abc\" 时 strlen(s)=3、sizeof(s)=4；题目问哪个就按哪个答，不要把 strlen 答成 4。\n"
        "9. 二维下标必须写成 a[i][j]：a[i,j] 是逗号表达式（只取值 j），a(i)(j) 是函数调用，"
        "都不是合法的二维数组引用。\n"
    )
    # 偏难代码规则按题面关键词挂载，无关题目不增加篇幅
    lowq = q.lower()
    if any(k in q for k in ("位运算", "按位", "异或", "取反", "左移", "右移")) or \
            any(k in lowq for k in ("&", "|", "^", "~", "<<", ">>")):
        base += (
            "10. 位运算按二进制逐位处理，先把整数转成二进制再算："
            "& 按位与（两位都为1才得1）、| 按位或（有1得1）、^ 异或（不同得1）、"
            "~ 按位取反（补码规则 ~n=-(n+1)，如 ~5=-6）；"
            "<< 左移 n 位等于乘 2^n（1<<4=16），>> 右移 n 位等于整除 2^n。"
            "移位题必须数清移了几位，用二进制验证：32=100000，右移 3 位得到 100=4（32>>3=4），"
            "不要少移一位答成 8。"
            "注意 &、| 是位运算，&&、|| 才是逻辑运算（结果只有0或1），二者不要混。\n"
        )
    if ("#define" in q) or ("宏" in q):
        base += (
            "11. 宏是编译前的纯文本替换，不计算参数、不做类型检查。固定两步："
            "第一步把实参原文（连同加号）原样抄进定义体，禁止先算实参，也禁止给实参补括号"
            "（2*x 替换 x=3+4 必须写成 2*3+4=10，写成 2*(3+4)=14 是错的）；"
            "第二步再按优先级算展开式。"
            "#define SQ(x) x*x 时 SQ(2+3) 展开成 2+3*2+3=11（不是25）；"
            "#define D(x) 2*x 时 D(3+4) 展开成 2*3+4=10；"
            "#define MUL(x,y) x*y 时 MUL(1+2,3) 展开成 1+2*3=7；"
            "只有定义里带足括号的 #define SQ(x) ((x)*(x)) 才会得到 25。\n"
        )
    if ("二级指针" in q) or ("**" in q) or ("指针的指针" in q):
        base += (
            "12. 二级指针 pp 指向指针变量 p，解引用层数要数清：*pp 就是 p（结果是一个地址，即 &a），"
            "**pp 才是 p 指向的数据（整数 10）。"
            "int a=10,*p=&a,**pp=&p; 时 **pp=10；题目问 *pp 时要选地址（&a），"
            "不能选整数 10；通过 **pp 赋值会直接改 a。\n"
        )
    if ("位域" in q) or ("位段" in q):
        base += (
            "13. 结构体位域按位分配宽度：宽度为 n 的无符号位域可取值范围是 0~2^n-1"
            "（如 :2 只能取 0~3、:3 只能取 0~7），赋超范围的值只保留低位、结果截断；"
            "位域仍是结构体成员，访问写法与普通成员相同。\n"
        )
    base += "题目：" + q + "\n"
    if opts:
        base += "选项：\n" + opts + "\n"
        base += (
            "逐个核对每个选项是否符合上述 C 规则（越界、逗号表达式、括号调用、类型不符都算错），"
            "本题各选项中恰有一个合法正确，禁止输出“无正确选项/都不正确”；"
            "排除掉非法项后选唯一合规的那一个。\n"
        )
        base += (
            "输出前最后核对这一条：二维数组 a[m][n] 里 a[k] 是第 k+1 行的首地址，"
            "所以 a[1] 是第 2 行、a[2] 是第 3 行；选项写“第 1 行”对应的是 a[0]，是错的。\n"
        )
        base += (
            "最后另起一行，以 '答案：' 开头只写一个正确选项字母。写完核对："
            "该字母必须是正确选项在题目中的真实位置（第1个=A，第2个=B，第3个=C，第4个=D），不要写错位置。"
        )
    else:
        base += "最后另起一行，以 '答案：' 开头只给最终结果。"
    return base


def _code_cot_python(content):
    """Python 单选专用：绝不能复用 C 的整数截断规则（5/2 在 Python 3 是 2.5）。"""
    q, opts = parse_question(content)
    base = (
        "你是严谨的大学编程答题助手。这道题涉及 Python，必须按 Python 3 的真实规则推演，"
        "不要套用 C 语言的直觉（尤其除法）。先简要分步算，控制篇幅，不要展开冗长过程。\n"
        "Python 3 关键规则：\n"
        "1. / 是真除法，结果一定带小数：5/2=2.5、4/2=2.0；// 才是整除，向下取整：7//2=3；"
        "% 是求余，符号随除数。\n"
        "2. ** 是幂运算：2**3=8，不是 2*3。\n"
        "3. 字符串 * 整数是重复：'ab'*2='abab'；字符串 + 是拼接；字符串和数字相加会报 TypeError。\n"
        "4. list 可变，tuple 不可变；dict 的键必须可哈希；set 无序且不重复。\n"
        "5. 下标从 0 开始；切片 s[a:b] 不含 b；len('abc')=3，数的是字符个数。\n"
        "6. print 输出的是值本身，不带引号；input() 返回字符串，与数字比较前必须转换类型。\n"
        "7. Python 不用分号、花括号和 int main/printf，缩进就是代码块。\n"
        "题目：" + q + "\n"
    )
    if opts:
        base += "选项：\n" + opts + "\n"
        base += (
            "逐个核对每个选项是否符合上述 Python 规则（类型不符、会报错、结果形式不对的都算错），"
            "本题恰有一个正确选项，禁止输出“无正确选项/都不正确”；排除非法项后选唯一合规的。\n"
        )
        base += (
            "最后另起一行，以 '答案：' 开头只写一个正确选项字母。写完核对："
            "该字母必须是正确选项在题目中的真实位置（第1个=A，第2个=B，第3个=C，第4个=D），不要写错位置。"
        )
    else:
        base += "最后另起一行，以 '答案：' 开头只给最终结果。"
    return base


def _code_cot_cpp(content):
    """C++ 单选：整型除法与 C 相同，但输入输出与命名空间按 C++ 规则。"""
    head = (
        "本题是 C++ 题：整型运算规则与 C 相同（两个整数相除向零截断，7/2=3），"
        "输入输出用 cout << / cin >>，写了 using namespace std 才可省略 std::；"
        "引用 & 是别名不改拷贝语义。\n"
    )
    return head + build_code_cot(content)


def _tail_letter(opts):
    if not opts:
        return "最后另起一行，以 '答案：' 开头只给最终结果。"
    return ("最后另起一行，以 '答案：' 开头只写一个正确选项字母。写完核对："
            "该字母必须是正确选项在题目中的真实位置（第1个=A，第2个=B，第3个=C，第4个=D），不要写错位置。")


def build_macro_cot(content):
    """宏题专用短提示：只讲文本展开，强制先写展开式，杜绝"先算实参"的直觉。"""
    q, opts = parse_question(content)
    base = (
        "你是严谨的 C 语言答题助手。这是宏（#define）题，宏在预处理阶段只做纯文本替换，"
        "不会计算参数、不做类型检查。严格按下面三步写，禁止跳步：\n"
        "第一步 原样展开：把实参原文（连同里面的加号、运算）逐字抄进定义体，"
        "这一步绝不能先算实参，也禁止给实参自行补括号——定义体 2*x 里的 x 替换成 3+4，"
        "必须写成 2*3+4（得 10），写成 2*(3+4)（得 14）是错的。\n"
        "第二步 按运算符优先级计算展开式（乘法优先于加法）。\n"
        "第三步 把算出的值与选项逐一比对，选对应字母。\n"
        "对照示例：#define SQ(x) x*x 时 SQ(2+3)，第一步展开成 2+3*2+3，第二步得 11；"
        "#define D(x) 2*x 时 D(3+4) 展开成 2*3+4=10（不是 14）；"
        "#define MUL(x,y) x*y 时 MUL(1+2,3) 展开成 1+2*3=7。"
        "只有定义里参数带足括号（如 ((x)*(x))）才会先把实参当整体算，得到 25。\n"
        "题目：" + q + "\n"
    )
    if opts:
        base += "选项：\n" + opts + "\n"
    base += _tail_letter(opts)
    return base


def build_bit_cot(content):
    """位运算专用：强制先写二进制，移位题数清位数。"""
    q, opts = parse_question(content)
    base = (
        "你是严谨的 C 语言答题助手。这是位运算题，必须先把每个整数写成二进制，再逐位处理，"
        "不要直接用十进制猜。\n"
        "逐位规则：& 两位都为1才得1；| 有1得1；^ 不同得1；~ 按位取反，补码下 ~n=-(n+1)（~5=-6）。"
        "移位：<< 左移 n 位等于乘 2^n，>> 右移 n 位等于整除 2^n，"
        "移位前先把题目里的移位数读准。验证示例：32=100000，右移 3 位得 100=4（32>>3=4，不是8）；"
        "1=00001，左移 4 位得 10000=16（1<<4=16，不是4）。\n"
        "区分：& | 是位运算；&& || 是逻辑运算，结果只有 0 或 1。\n"
        "输出时先写各数的二进制和逐位过程，再下结论。\n"
        "题目：" + q + "\n"
    )
    if opts:
        base += "选项：\n" + opts + "\n"
    base += _tail_letter(opts)
    return base


def build_ptr_cot(content):
    """二级指针专用：层数表 + 问 *pp 还是 **pp。"""
    q, opts = parse_question(content)
    base = (
        "你是严谨的 C 语言答题助手。这是二级指针题，先在脑中固定这条链：pp → p → a，"
        "每解一次引用就沿箭头走一格。\n"
        "int a=10,*p=&a,**pp=&p; 时：\n"
        "*pp 沿一格到 p，结果是 p 里存的地址（即 &a），不是整数 10；\n"
        "**pp 沿两格到 a，结果才是整数 10；\n"
        "执行 **pp=20 会沿两格改到最终变量，a 变成 20。\n"
        "先读题确认问的是 *pp 还是 **pp，再按上表选，不要把一层和两层的结果弄反。\n"
        "题目：" + q + "\n"
    )
    if opts:
        base += "选项：\n" + opts + "\n"
    base += _tail_letter(opts)
    return base


def build_bitfield_cot(content):
    """位域专用：n 位范围 0~2^n-1，超范围截断。"""
    q, opts = parse_question(content)
    base = (
        "你是严谨的 C 语言答题助手。这是结构体位域题，位域按位分配宽度，"
        "宽度为 n 的无符号成员能表示的范围是 0~2^n-1：\n"
        ":2 可取 0~3（最大 3）；:3 可取 0~7（最大 7）。"
        "赋值超过范围时只保留低位、结果截断，如 :2 的成员赋 5（二进制 101）只留低 2 位 01，实际得 1。\n"
        "题目：" + q + "\n"
    )
    if opts:
        base += "选项：\n" + opts + "\n"
    base += _tail_letter(opts)
    return base


def build_code_choice_cot(content, lang="c"):
    """代码类单选按真实语言 + 专题分流：python 用真除法规则，cpp 补 C++ 写法，
    C 类再按宏/位域/二级指针/位运算走专用短提示，避免长提示里关键规则被稀释。"""
    lang = (lang or "c").lower()
    if lang == "python":
        return _code_cot_python(content)
    if lang == "cpp":
        return _code_cot_cpp(content)
    q, _ = parse_question(content)
    if ("#define" in q) or ("宏" in q):
        return build_macro_cot(content)
    if ("位域" in q) or ("位段" in q) or re.search(r"struct\s*\{[^}]*:\s*\d+", q):
        return build_bitfield_cot(content)
    if ("二级指针" in q) or ("**" in q) or ("指针的指针" in q):
        return build_ptr_cot(content)
    if any(k in q for k in ("位运算", "按位", "异或", "取反", "左移", "右移")) or \
            any(k in q.lower() for k in ("&", "|", "^", "~", "<<", ">>")):
        return build_bit_cot(content)
    return build_code_cot(content)
