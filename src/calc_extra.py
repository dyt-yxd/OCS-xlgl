# -*- coding: utf-8 -*-
"""明日修复方案的本地计算原型（独立模块，不依赖 sympy，可被 smart_relay 直接 import）。

设计原则：宁可放弃不许硬猜 —— 任何参数缺失、单位混用、表述有歧义，一律返回 None。
接口：solve_extra(q) -> (答案字符串, 分支名) 或 None

2026-11-26 凌晨第二版：按 gen_sci / gen_cs 真实题干补齐物理 8 类、网络 3 类，
并修掉"经 X s"这类写法抽不到时间的漏洞。
"""
import math
import re
from fractions import Fraction

_MINUS_TRANS = str.maketrans("−–—－", "----")
_SUP_TRANS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")
_NUM = (r"[-−]?\d+(?:\.\d+)?"
        r"(?:\s*[×xX*]\s*10\s*(?:\^\s*\{?\s*[+\-−]?\d+\s*\}?|[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)?"
        r"|[eE]\s*[+\-−]?\d+)?")


def _sci_num(text):
    """解析 2×10^-6 / 2×10⁵ / 2e-6 / 普通数字，失败返回 None。"""
    t = str(text).translate(_MINUS_TRANS)
    t = re.sub(r"[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+", lambda m: "^" + m.group(0).translate(_SUP_TRANS), t)
    m = re.search(
        r"(-?\d+(?:\.\d+)?)\s*(?:[×xX*]\s*10\s*(?:\^\s*\{?\s*([+-]?\d+)\s*\}?)?|[eE]\s*([+-]?\d+))?",
        t)
    if not m:
        return None
    try:
        v = float(m.group(1))
        exp = m.group(2) if m.group(2) is not None else m.group(3)
        if exp is not None:
            v *= 10.0 ** int(exp)
        return v
    except Exception:
        return None


def _frac(x):
    """Fraction / 数值 -> 输出字符串：整数优先，否则分数 a/b，再否则 4 位小数。"""
    if isinstance(x, Fraction):
        if x.denominator == 1:
            return str(x.numerator)
        return "%d/%d" % (x.numerator, x.denominator)
    if isinstance(x, int):
        return str(x)
    v = float(x)
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return ("%.4f" % v).rstrip("0").rstrip(".")


def _dec(pattern, q, cast=float, idx=1):
    m = re.search(pattern, q)
    return cast(m.group(idx)) if m else None


def _time_val(q):
    """从"经 3 s / 3 s 内 / 经过 4 s / t=5 s"抽时间；避开 m/s 里的 s"""
    for pat in (r"(?:经过|经|用时|时间)\s*(-?[\d.]+)\s*s(?![/²])",
                r"t\s*=\s*(-?[\d.]+)",
                r"(-?[\d.]+)\s*s(?![a-zA-Z/²])"):
        m = re.search(pat, q)
        if m:
            try:
                return Fraction(m.group(1))
            except Exception:
                pass
    return None


# ----------------------------------------------------------------------
# 3. 数据结构 4 类
# ----------------------------------------------------------------------
def ds_btree_leaves(q):
    """含 n 个结点的完全二叉树，其叶子结点数 = n - floor(n/2)"""
    if "完全二叉树" not in q or "叶子" not in q:
        return None
    n = _dec(r"含?\s*(\d+)\s*个?\s*结点", q, int)
    if not n or n < 1:
        return None
    return _frac(n - n // 2)


def ds_digraph_arcs(q):
    """有向完全图弧数 = n(n-1)；无向完全图边数 = n(n-1)/2"""
    n = _dec(r"(\d+)\s*(?:阶|个?\s*顶点|个?\s*结点)", q, int)
    if not n or n < 1:
        return None
    if "有向完全图" in q and "弧" in q:
        return _frac(n * (n - 1))
    if ("无向完全图" in q or "完全图" in q) and "边" in q:
        return _frac(Fraction(n * (n - 1), 2))
    return None


def ds_connected_tree(q):
    """连通图（非完全图）的生成树边数 = n-1"""
    # 题干可能写"连通图"或"连通无向图"，认"连通"即可，完全图仍排除
    if "连通" not in q or "完全图" in q or "边" not in q:
        return None
    n = _dec(r"(\d+)\s*(?:阶|个?\s*顶点|个?\s*结点)", q, int)
    if not n or n < 1:
        return None
    return _frac(n - 1)


def ds_catalan(q):
    """n 个元素依次进栈，合法出栈序列数 = Catalan(n)"""
    if "栈" not in q:
        return None
    if not re.search(r"出栈序列|合法(?:的)?(?:序列|种数)|卡特兰", q):
        return None
    m = re.search(r"1\s*,\s*2\s*,\s*(?:\.\.\.|…)\s*,\s*(\d+)", q) \
        or re.search(r"(\d+)\s*个?\s*(?:元素|数)", q)
    if not m:
        return None
    n = int(m.group(1))
    if not (1 <= n <= 20):
        return None
    return _frac(Fraction(math.comb(2 * n, n), n + 1))


def ds_bsearch(q):
    """折半查找最多比较次数 = floor(log2 n) + 1"""
    if not ("折半" in q or "二分查找" in q):
        return None
    if not re.search(r"最多|最大", q):
        return None
    n = _dec(r"含\s*(\d+)\s*个?\s*元素", q, int) or _dec(r"(\d+)\s*个?\s*元素", q, int)
    if not n or n < 1:
        return None
    return str(int(math.floor(math.log2(n))) + 1)


def ds_bst_worst(q):
    """二叉排序树最坏情况（退化成单链）查找长度 = n"""
    if "排序树" not in q or not re.search(r"最坏|最差", q):
        return None
    if not re.search(r"查找长度|比较次数|查找次数", q):
        return None
    n = _dec(r"含?\s*(\d+)\s*个?\s*结点", q, int)
    if not n or n < 1:
        return None
    return _frac(n)


def ds_btree_degree1(q):
    """二叉树的度数1结点数：总结点 N、叶子 n0 时 n1 = N - 2*n0 + 1。
    题面常把它写成符号式“有 n 个叶结点、共 2n+2 个结点”，此时 n1 恒为 3。"""
    if "二叉树" not in q or not re.search(r"度数\s*为?\s*1|度为\s*1|单分支", q):
        return None
    if re.search(r"2\s*n\s*\+\s*2", q) and re.search(r"\d*\s*n\s*个?\s*叶", q):
        return "3"
    n0 = _dec(r"(\d+)\s*个?\s*叶", q, int)
    n = _dec(r"共?\s*(?:有)?\s*(\d+)\s*个?\s*结点", q, int)
    if not n0 or not n or n <= n0:
        return None
    v = n - 2 * n0 + 1
    if v < 0:
        return None
    return _frac(v)


def ds_sym_index(q):
    """对称矩阵下三角行序压缩存储：元素 a(i,j)（i>=j）在一维数组中的下标。
    “下标从 1 开始” 时 = i(i-1)/2 + j；从 0 开始再减 1。"""
    if "对称矩阵" not in q or "下三角" not in q:
        return None
    if not re.search(r"下标|位置|序号", q):
        return None
    m = re.search(r"[aA]\s*(\d+)\s*[.,]\s*(\d+)", q)
    if not m:
        return None
    i, j = int(m.group(1)), int(m.group(2))
    if i < 1 or j < 1 or j > i or i > 200:
        return None
    v = i * (i - 1) // 2 + j
    if re.search(r"下标\s*从\s*0\s*开始|下标从0", q):
        v -= 1
    return _frac(v)


def ds_right_child(q):
    """顺序编号下，编号 i 的结点右孩子编号 = 2i + 1（左孩子 2i）。"""
    if "二叉树" not in q:
        return None
    if "右孩子" not in q:
        return None
    m = re.search(r"编号\s*为?\s*(\d+)\s*的?\s*(?:结点)?存在右孩子", q)
    if not m:
        return None
    i = int(m.group(1))
    if i < 1:
        return None
    return _frac(2 * i + 1)


def comp_precision(q):
    """二分类精确率 Precision = TP / (TP + FP)。要求题干给全 TP/FP（FN/TN 可有可无）。"""
    if not re.search(r"精确率|precision|查准率", q, re.I):
        return None
    tp = _dec(r"TP\s*=\s*(\d+)", q, int)
    fp = _dec(r"FP\s*=\s*(\d+)", q, int)
    if tp is None or fp is None:
        return None
    if tp + fp == 0:
        return None
    return _frac(Fraction(tp, tp + fp))


def prob_divisible(q):
    """从 1..N 随机取整数，能被 k 整除的概率 = floor(N/k) / N"""
    if "随机" not in q or not re.search(r"整除", q):
        return None
    m = re.search(r"从\s*1\s*(?:到|~|至)\s*(\d+)", q)
    k = _dec(r"被\s*(\d+)\s*整除", q, int)
    if not m or not k or k < 1:
        return None
    n = int(m.group(1))
    if n < 1:
        return None
    return _frac(Fraction(n // k, n))


def ai_fc_params(q):
    """全连接层参数量公式 = 输入维度 × 输出维度 + 输出维度（偏置）。
    返回与选项同形的文字，交给文字映射；题干必须明确问“参数量计算公式”。"""
    if not re.search(r"全连接层", q) or not re.search(r"参数量", q):
        return None
    if not re.search(r"公式", q):
        return None
    return "输入维度 × 输出维度 + 输出维度"


def c_for_count(q):
    """C 语言 for 循环执行次数：for(i=a; i<b; i+=s) -> ceil((b-a)/s)。"""
    if "循环体" not in q and "执行次数" not in q:
        return None
    m = re.search(r"for\s*\(\s*[a-zA-Z_]\w*\s*=\s*(-?\d+)\s*;\s*[a-zA-Z_]\w*\s*(<|<=|>|>=)\s*(-?\d+)\s*;"
                  r"\s*[a-zA-Z_]\w*\s*(\+=|-=)\s*(\d+)\s*\)", q)
    if not m:
        return None
    a, op, b = int(m.group(1)), m.group(2), int(m.group(3))
    step = int(m.group(5))
    if step <= 0:
        return None
    if op in ("<", "<="):
        limit = b if op == "<" else b + 1
        span = limit - a
    else:
        limit = b if op == ">" else b - 1
        span = a - limit
    if span <= 0:
        return "0"
    return _frac((span + step - 1) // step)


def c_ptr_add(q):
    """int a=v; int *p=&a; *p=*p+k; -> a 变为 v+k（只认这种单层解引用自增）。"""
    if "*p" not in q or "&a" not in q:
        return None
    if not re.search(r"此时\s*[aA]\s*的值|a\s*的值是|a的值是", q):
        return None
    m1 = re.search(r"[aA]\s*=\s*(-?\d+)", q)
    m2 = re.search(r"\*p\s*=\s*\*p\s*(\+|-)\s*(\d+)", q)
    if not m1 or not m2:
        return None
    base = int(m1.group(1))
    k = int(m2.group(2))
    v = base + k if m2.group(1) == "+" else base - k
    return _frac(v)


def os_semaphore(q):
    """信号量当前值：S = 初值 - P 操作次数 + V 操作次数。只认三个量都明确给出的题。"""
    if "信号量" not in q:
        return None
    init = _dec(r"初值\s*(?:为)?\s*(-?\d+)", q, int)
    p = _dec(r"(\d+)\s*次\s*P\s*操作", q, int)
    v = _dec(r"(\d+)\s*次\s*V\s*操作", q, int)
    if init is None or (p is None and v is None):
        return None
    return _frac(init - (p or 0) + (v or 0))


def os_page_faults(q):
    """页面置换缺页次数：LRU（命中刷新最近使用）/ FIFO（命中不调整顺序）逐页模拟。
    序列必须是连写的单字符页码，物理块数必须明确，否则返回 None。"""
    if "LRU" in q.upper():
        algo = "LRU"
    elif re.search(r"FIFO|先进先出", q, re.I):
        algo = "FIFO"
    else:
        return None
    if not re.search(r"缺页", q):
        return None
    mseq = re.search(r"序列\s*(?:为)?\s*[:：]?\s*([0-9]{2,})", q)
    mfr = _dec(r"(\d+)\s*个\s*物理块", q, int) or _dec(r"(\d+)\s*个\s*页框", q, int)
    if not mseq or not mfr or mfr < 1:
        return None
    pages = [int(ch) for ch in mseq.group(1)]
    if len(pages) > 200 or mfr > 16:
        return None
    frames, faults = [], 0
    for p in pages:
        if p in frames:
            if algo == "LRU":
                frames.remove(p)
                frames.append(p)      # LRU 命中：移到最近使用端
            continue                  # FIFO 命中：位置不动
        faults += 1
        if len(frames) >= mfr:
            frames.pop(0)             # 淘汰队首（LRU=最久未用，FIFO=最早进入）
        frames.append(p)
    return _frac(faults)



# ----------------------------------------------------------------------
# 4. 概率与离散
# ----------------------------------------------------------------------
def series_radius(q):
    """幂级数 Σ(a^n·x^(kn)) 的收敛半径 R=a^(-1/k)。
    只接受能精确认出 x 指数倍数的整数底数；解析不了返回 None。"""
    if "收敛半径" not in q:
        return None
    m = re.search(r"(\d+)\s*\^\s*n", q)
    if not m:
        return None
    a = int(m.group(1))
    if a <= 0:
        return None
    mx = re.search(r"x\s*\^\s*\{?\s*\(?\s*(\d*)\s*n\s*\)?\s*\}?", q)
    k = int(mx.group(1)) if mx and mx.group(1) else 1
    if k <= 0:
        return None
    if k == 1:
        return "1/%d" % a
    # a 必须是完全 k 次幂，才能给出精确整数半径
    root = int(round(a ** (1.0 / k)))
    if root <= 0 or root ** k != a:
        return None
    return "1/%d" % root if root != 1 else "1"


def prob_cond(q):
    """条件概率/贝叶斯/独立事件：先精确解析各已知量，再按定义计算；
    方向认不准（如把 P(B) 误当联合 P(AB)）一律返回 None，交模型。"""
    if not re.search(r"P\s*\(\s*[AB]", q):
        return None

    def _g(pat):
        m = re.search(pat + r"\s*=\s*([\d./]+)", q)
        return m.group(1) if m else None

    pa = _g(r"P\s*\(\s*A\s*\)")
    pb = _g(r"P\s*\(\s*B\s*\)")
    pab = _g(r"P\s*\(\s*AB\s*\)")
    pba = _g(r"P\s*\(\s*B\s*\|\s*A\s*\)")
    pabc = _g(r"P\s*\(\s*A\s*\|\s*B\s*\)")
    # 问句里出现、但没给数值的量，即题目所求
    ask_ba = pba is None and bool(re.search(r"P\s*\(\s*B\s*\|\s*A", q))
    ask_ab = pabc is None and bool(re.search(r"P\s*\(\s*A\s*\|\s*B", q))
    ask_pab = pab is None and bool(re.search(r"P\s*\(\s*AB\s*\)", q))

    def _fr(x):
        return None if x is None else Fraction(x)

    # 贝叶斯反推：已知一个条件概率，求反向条件概率
    if ask_ab and pba is not None and pa is not None and pb is not None:
        return _frac(_fr(pba) * _fr(pa) / _fr(pb))
    if ask_ba and pabc is not None and pa is not None and pb is not None:
        return _frac(_fr(pabc) * _fr(pb) / _fr(pa))
    # 已知联合 P(AB)，按定义求条件概率
    if pab is not None:
        if ask_ba and pa is not None:
            return _frac(_fr(pab) / _fr(pa))
        if ask_ab and pb is not None:
            return _frac(_fr(pab) / _fr(pb))
    # 相互独立：P(AB) = P(A)·P(B)
    if ask_pab and "独立" in q and pa is not None and pb is not None:
        return _frac(_fr(pa) * _fr(pb))
    return None


def prob_binom_pk(q):
    if "二项分布" not in q and not re.search(r"B\s*\(\s*\d+\s*,\s*[\d./]+\s*\)", q):
        return None
    m = re.search(r"B\s*\(\s*(\d+)\s*,\s*([\d./]+)\s*\)", q)
    k = _dec(r"P\s*\(\s*X\s*=\s*(\d+)\s*\)", q, int)
    if not m or k is None:
        return None
    n, p = int(m.group(1)), Fraction(m.group(2))
    if not (0 <= k <= n):
        return None
    return _frac(math.comb(n, k) * (p ** k) * ((1 - p) ** (n - k)))


def prob_z(q):
    if "标准化" not in q and "z 值" not in q and "标准分数" not in q:
        return None
    x = _dec(r"[Xx]\s*=\s*(-?[\d.]+)", q)
    if x is None:
        x = _dec(r"观测值\s*(?:为|=)?\s*(-?[\d.]+)", q)
    mu = _dec(r"μ\s*=\s*(-?[\d.]+)", q)
    if mu is None:
        mu = _dec(r"均值\s*(?:为|=)?\s*(-?[\d.]+)", q)
    sd = _dec(r"σ\s*=\s*(-?[\d.]+)", q)
    if sd is None:
        sd = _dec(r"标准差\s*(?:为|=)?\s*(-?[\d.]+)", q)
    # N(μ, σ²) 紧凑格式：第二个参数是方差；若写成 2²/2^2 则底数就是 σ。
    nm = re.search(r"N\s*\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*(²|\^2)?\s*\)", q)
    if nm:
        if mu is None:
            mu = float(nm.group(1))
        if sd is None:
            base = float(nm.group(2))
            if nm.group(3):
                sd = base
            elif base >= 0:
                sd = math.sqrt(base)
    if None in (x, mu, sd) or sd == 0:
        return None
    return _frac((Fraction(str(x)) - Fraction(str(mu))) / Fraction(str(sd)))


def prob_relation(q):
    if "二元关系" not in q:
        return None
    n = _dec(r"(\d+)\s*元(?:素)?\s*(?:的)?\s*集合", q, int)
    if not n or n > 8:
        return None
    return str(2 ** (n * n))


def prob_variance(q):
    """离散分布列求方差 D(X)=E(X²)-E(X)²；概率和必须恰为 1，否则放弃。"""
    if not re.search(r"D\s*\(\s*X\s*\)|方差", q):
        return None
    mv = re.search(r"取\s*([\d.\-、,，]+)\s*的概率", q)
    mp = re.search(r"分别为\s*([\d./、,，]+)", q)
    if not mv or not mp:
        return None
    vals = [Fraction(x) for x in re.split(r"[、,，]", mv.group(1)) if x]
    probs = [Fraction(x) for x in re.split(r"[、,，]", mp.group(1)) if x]
    if len(vals) != len(probs) or len(vals) < 2 or sum(probs) != 1:
        return None
    ex = sum(v * p for v, p in zip(vals, probs))
    ex2 = sum(v * v * p for v, p in zip(vals, probs))
    return _frac(ex2 - ex * ex)


# ----------------------------------------------------------------------
# 5. 计算机网络
# ----------------------------------------------------------------------
def net_hosts(q):
    """每个子网可用主机数 = 2^(32-mask) - 2；多前缀时只认划分后的目标前缀。"""
    if not re.search(r"可用(?:主机|IP|地址)", q):
        return None
    ps = [int(x) for x in re.findall(r"/\s*(\d{1,2})", q)]
    if not ps:
        return None
    if len(ps) == 1:
        p = ps[0]
    else:
        m = re.search(r"划分(?:成|为)?\s*/\s*(\d{1,2})", q)
        if m:
            p = int(m.group(1))
        elif "划分" in q:
            p = ps[-1]
        else:
            return None
    if not (1 <= p <= 30):
        return None
    return str(2 ** (32 - p) - 2)


def net_subnets(q):
    """子网数：两前缀直接相减；单个前缀且题面是 C 类则按 /24 起算"""
    if "子网" not in q or not re.search(r"子网数|子网个数|子网数量|多少个子网|可划分", q):
        return None
    ps = [int(x) for x in re.findall(r"/\s*(\d{1,2})", q)]
    if len(ps) >= 2:
        old, new = ps[0], ps[1]
        if 0 < old < new <= 30:
            return str(2 ** (new - old))
        return None
    if ps and re.search(r"C 类", q):
        new = ps[0]
        if 24 < new <= 30:
            return str(2 ** (new - 24))
    return None


def net_delay(q):
    """传播时延 = 距离/速率 × 段数；题面问毫秒就给毫秒"""
    if "传播时延" not in q and "传播延迟" not in q:
        return None
    d = _dec(r"([\d.]+)\s*(?:km|公里)", q)
    v = _dec(r"([\d.]+)\s*(?:km/s|公里/秒)", q)
    unit_s = True
    if v is None:
        v = _dec(r"([\d.]+)\s*(?:m/s|米/秒)", q)
        unit_s = False
    if None in (d, v) or v == 0:
        return None
    seg = _dec(r"经过\s*(\d+)\s*段", q, int) or 1
    t = Fraction(str(d)) / Fraction(str(v))
    if not unit_s:
        t = (Fraction(str(d)) * 1000) / Fraction(str(v))
    total = t * seg
    # 题面明确要"秒"才给秒；其余按网络惯例给毫秒（题库答案就是 ms）
    if "秒" in q and "毫秒" not in q:
        return _frac(total) + " s"
    return _frac(total * 1000) + " ms"


def net_slowstart(q):
    """第 k 轮窗口 2^(k-1)；经过 n 个 RTT 后 2^n（封顶 32）"""
    if "慢启动" not in q:
        return None
    k = _dec(r"第\s*(\d+)\s*个?\s*轮", q, int)
    if k:
        return str(2 ** (k - 1)) if 1 <= k <= 10 else None
    n = _dec(r"经过\s*(\d+)\s*个\s*RTT", q, int)
    if n:
        return str(min(2 ** n, 32)) if 1 <= n <= 10 else None
    return None


def net_ipcls(q):
    """IP 首段 -> 类别（A 1-126 / B 128-191 / C 192-223 / D 224-239）

    返回带"类"字（"A 类"），与题库选项文本一致；
    若返回裸字母 "A"，会被文字映射误当成"选项 A"而错位。
    """
    if not re.search(r"IP 地址", q) or "属于" not in q:
        return None
    m = re.search(r"IP 地址\s*(\d+)\s*\.", q)
    if not m:
        return None
    a = int(m.group(1))
    if 1 <= a <= 126:
        return "A 类"
    if 128 <= a <= 191:
        return "B 类"
    if 192 <= a <= 223:
        return "C 类"
    if 224 <= a <= 239:
        return "D 类"
    return None


def net_crc(q):
    """生成多项式 -> 二进制位串（只认 x^4+x+1 这类整系数多项式）。
    按项拆解：x^k 对应第 k 位、裸 x 对应第 1 位、常数项对应第 0 位；
    旧实现只查 "x^k" 和 "+x"，把常数项 1 漏掉，x^4+x+1 会错成 10010。"""
    if "CRC" not in q or "位串" not in q:
        return None
    m = re.search(r"生成多项式为\s*(x[^，,。]*)", q)
    if not m:
        return None
    expr = m.group(1).replace(" ", "").replace("＋", "+")
    if not expr.startswith("x"):
        return None
    powers = set()
    for term in re.split(r"\+", expr):
        if not term:
            continue
        term = term.strip()
        if re.fullmatch(r"x\s*\^?\s*\d*", term):
            p = re.fullmatch(r"x\s*\^\s*(\d+)", term)
            powers.add(int(p.group(1)) if p else 1)
        elif re.fullmatch(r"\d+", term):
            powers.add(0)
        else:
            return None          # 认不出的项（系数、减号等）一律放弃
    if not powers:
        return None
    deg = max(powers)
    if deg > 16:
        return None
    return "".join("1" if i in powers else "0" for i in range(deg, -1, -1))


def net_mask_prefix(q):
    """子网掩码 -> 前缀长度（只认 255.255.255.255 形式的合法连续掩码）"""
    if not re.search(r"子网掩码|掩码", q):
        return None
    if not re.search(r"前缀|位数|/", q):
        return None
    m = re.search(r"(\d{1,3}\s*\.\s*\d{1,3}\s*\.\s*\d{1,3}\s*\.\s*\d{1,3})", q)
    if not m:
        return None
    parts = [int(x) for x in re.split(r"\s*\.\s*", m.group(1))]
    if len(parts) != 4 or any(p > 255 for p in parts):
        return None
    bits = "".join(format(p, "08b") for p in parts)
    ones = bits.count("1")
    # 合法掩码必须是连续 1 后接连续 0，否则放弃
    if bits != "1" * ones + "0" * (32 - ones):
        return None
    return str(ones)


# ----------------------------------------------------------------------
# 6. 大学物理
# ----------------------------------------------------------------------
def comp_cpu_time(q):
    """CPU 执行一条指令耗时 = 时钟周期数 / 主频。
    主频常以 MHz 给出；返回 ns 数值（两位小数），选项带 “ns/μs” 单位也能按数值匹配。"""
    if not re.search(r"主频|时钟频率", q):
        return None
    if not re.search(r"耗时|时间|执行一条", q):
        return None
    m = re.search(r"主频\s*(?:为)?\s*([\d.]+)\s*(GHz|MHz|kHz|Hz)", q)
    if not m:
        return None
    freq = float(m.group(1))
    unit = m.group(2)
    freq *= {"GHz": 1e9, "MHz": 1e6, "kHz": 1e3, "Hz": 1.0}[unit]
    cyc = _dec(r"需\s*(\d+)\s*个\s*时钟周期", q, int) or _dec(r"(\d+)\s*个\s*时钟周期", q, int)
    if not freq or not cyc or freq <= 0:
        return None
    ns = cyc / freq * 1e9
    txt = ("%.2f" % ns).rstrip("0").rstrip(".")
    if txt in ("", "0"):
        return None
    return txt


def _g_val(q):
    # 必须用 Fraction(str(...))，直接用 float 构造会得到巨大的二进制分数
    return Fraction(str(_dec(r"g\s*(?:取|=)\s*([\d.]+)", q) or "9.8"))


def phy_v(q):
    """v = v0 + at"""
    if not re.search(r"v0|初速度", q):
        return None
    if re.search(r"位移|距离", q):
        return None
    v0 = _dec(r"v0\s*=\s*(-?[\d.]+)", q) or _dec(r"初速度\s*(?:为)?\s*(-?[\d.]+)", q)
    a = _dec(r"加速度\s*(?:为)?\s*(-?[\d.]+)", q) or _dec(r"a\s*=\s*(-?[\d.]+)", q)
    t = _time_val(q)
    if None in (v0, a) or t is None:
        return None
    return _frac(Fraction(str(v0)) + Fraction(str(a)) * t)


def phy_s(q):
    """s = v0t + at^2/2"""
    if not re.search(r"位移", q):
        return None
    if "初速度" not in q and "v0" not in q:
        return None
    v0 = _dec(r"v0\s*=\s*(-?[\d.]+)", q) or _dec(r"初速度\s*(?:为)?\s*(-?[\d.]+)", q)
    a = _dec(r"加速度\s*(?:为)?\s*(-?[\d.]+)", q) or _dec(r"a\s*=\s*(-?[\d.]+)", q)
    t = _time_val(q)
    if None in (v0, a) or t is None:
        return None
    v0, a = Fraction(str(v0)), Fraction(str(a))
    return _frac(v0 * t + a * t * t / 2)


def phy_fall(q):
    """自由下落 h = gt^2/2"""
    if not re.search(r"自由下落|自由落体", q):
        return None
    t = _time_val(q)
    if t is None:
        return None
    return _frac(_g_val(q) * t * t / 2)


def phy_force(q):
    """F = ma"""
    m = _dec(r"质量\s*(?:为)?\s*([\d.]+)\s*kg", q) or _dec(r"m\s*=\s*([\d.]+)", q)
    # 两种写法：加速度 3 m/s² / 在 3 m/s² 的加速度下
    a = (_dec(r"加速度\s*(?:为)?\s*([\d.]+)", q)
         or _dec(r"([\d.]+)\s*m/s²?\s*的?加速度", q)
         or _dec(r"a\s*=\s*([\d.]+)", q))
    if None in (m, a):
        return None
    if not re.search(r"合力|所受的力|F\s*=", q):
        return None
    return _frac(Fraction(str(m)) * Fraction(str(a)))


def phy_ek(q):
    """Ek = mv^2/2；明确问变化/增至时算末初动能差。"""
    if "动能" not in q:
        return None
    m = _dec(r"质量\s*(?:为)?\s*([\d.]+)\s*kg", q) or _dec(r"m\s*=\s*([\d.]+)", q)
    if m is None:
        return None
    if re.search(r"变化量|增加量|减少量|增至|变为|由\s*[\d.]+", q):
        mm = re.search(r"(?:由|从)\s*([\d.]+)(?:\s*m/s)?\s*(?:增至|增加到|增大到|变为|减至|减少到|到)\s*([\d.]+)", q)
        if not mm:
            return None
        v1, v2 = mm.group(1), mm.group(2)
        return _frac(Fraction(str(m)) * (Fraction(str(v2)) ** 2 - Fraction(str(v1)) ** 2) / 2)
    v = _dec(r"速度\s*(?:为)?\s*([\d.]+)", q) or _dec(r"v\s*=\s*([\d.]+)", q)
    if v is None:
        return None
    return _frac(Fraction(str(m)) * Fraction(str(v)) ** 2 / 2)


def phy_ohm_voltage(q):
    """U = IR（题面要求"电压"）"""
    if "电压" not in q:
        return None
    r = _dec(r"电阻\s*(?:为)?\s*([\d.]+)\s*Ω", q) or _dec(r"电阻\s*([\d.]+)", q)
    i = _dec(r"([\d.]+)\s*A\s*电流", q) or _dec(r"电流\s*(?:为)?\s*([\d.]+)", q)
    if None in (r, i):
        return None
    return _frac(Fraction(str(i)) * Fraction(str(r)))


def phy_current(q):
    """I = U/R（题面要求"电流"）"""
    if "电流" not in q:
        return None
    u = _dec(r"电压\s*(?:为)?\s*([\d.]+)", q)
    r = _dec(r"电阻\s*(?:为)?\s*([\d.]+)", q)
    if None in (u, r) or r == 0:
        return None
    return _frac(Fraction(str(u)) / Fraction(str(r)))


def phy_power(q):
    """P = UI"""
    if "电功率" not in q and "功率" not in q:
        return None
    u = _dec(r"电压\s*(?:为)?\s*([\d.]+)", q)
    i = _dec(r"电流\s*(?:为)?\s*([\d.]+)", q)
    if None in (u, i):
        return None
    return _frac(Fraction(str(u)) * Fraction(str(i)))


def phy_series(q):
    """串联总电阻 R1+R2"""
    if "串联" not in q or "总电阻" not in q:
        return None
    rs = re.findall(r"([\d.]+)\s*Ω", q)
    if len(rs) != 2:
        return None
    return _frac(Fraction(rs[0]) + Fraction(rs[1]))


def phy_parallel(q):
    """并联总电阻 R1R2/(R1+R2)"""
    if "并联" not in q or "总电阻" not in q:
        return None
    rs = re.findall(r"([\d.]+)\s*Ω", q)
    if len(rs) != 2:
        return None
    a, b = Fraction(rs[0]), Fraction(rs[1])
    if a + b == 0:
        return None
    return _frac(a * b / (a + b))


def phy_wavelength(q):
    """λ = v/f"""
    if "波长" not in q:
        return None
    v = _dec(r"波速\s*(?:为)?\s*([\d.]+)", q)
    f = _dec(r"频率\s*(?:为)?\s*([\d.]+)\s*(?:Hz|Hz)?", q)
    if None in (v, f) or f == 0:
        return None
    return _frac(Fraction(str(v)) / Fraction(str(f)))


def phy_pendulum(q):
    """T = 2π√(L/g)"""
    if not re.search(r"单摆|摆长", q):
        return None
    L = _dec(r"摆长\s*(?:为)?\s*([\d.]+)", q) or _dec(r"L\s*=\s*([\d.]+)", q)
    if L is None or L <= 0:
        return None
    g = _g_val(q)
    return _frac(2 * math.pi * math.sqrt(float(L) / float(g)))


def phy_coulomb(q):
    """库仑力 F = kq1q2/r^2；支持 ×10^n / 上标 / e 记法。"""
    if "库仑" not in q:
        return None
    raw = re.findall(r"(" + _NUM + r")\s*C(?![A-Za-z])", q)
    qs = [_sci_num(x) for x in raw]
    qs = [x for x in qs if x is not None]
    r = _dec(r"相距\s*([\d.]+)\s*m", q)
    if len(qs) < 2 or r is None or float(r) == 0:
        return None
    k = 9e9
    return "%.4g" % (k * qs[0] * qs[1] / float(r) ** 2)


def phy_gas(q):
    """理想气体 PV=nRT；按问句求压强或体积，缺所需量返回 None。"""
    if "理想气体" not in q and not ("mol" in q and "K" in q and ("Pa" in q or "m³" in q)):
        return None
    n = _dec(r"([\d.]+)\s*mol", q)
    T = _dec(r"([\d.]+)\s*K", q)
    if None in (n, T):
        return None
    mV = re.search(r"(" + _NUM + r")\s*m\s*(?:³|3|\^3)", q)
    mP = re.search(r"(" + _NUM + r")\s*Pa", q)
    V = _sci_num(mV.group(1)) if mV else None
    P = _sci_num(mP.group(1)) if mP else None
    if V is not None and V <= 0:
        V = None
    if P is not None and P <= 0:
        P = None
    ask_p = bool(re.search(r"求[^，。；;]{0,8}压强|压强\s*(?:约)?\s*(?:为|是)?\s*(?:多少|____)|压强约为|问.{0,4}压强", q))
    ask_v = bool(re.search(r"求[^，。；;]{0,8}体积|体积\s*(?:约)?\s*(?:为|是)?\s*(?:多少|____)|体积约为|问.{0,4}体积", q))
    if ask_p == ask_v:
        return None
    R = 8.31
    if ask_p:
        if V is None:
            return None
        return "%.6g" % (float(n) * R * float(T) / V)
    if P is None:
        return None
    return "%.6g" % (float(n) * R * float(T) / P)


def phy_refract(q):
    """sin(i)/sin(r) = n2/n1"""
    if "折射" not in q:
        return None
    ns = re.findall(r"折射率\s*([\d.]+)", q)
    if len(ns) < 2:
        return None
    if float(ns[0]) == 0:
        return None
    return _frac(Fraction(ns[1]) / Fraction(ns[0]))


# ----------------------------------------------------------------------
# 统一入口
# ----------------------------------------------------------------------
RULES = [
    ("高数-收敛半径", series_radius),
    ("数据结构-叶子数", ds_btree_leaves),
    ("数据结构-完全图", ds_digraph_arcs),
    ("数据结构-连通图", ds_connected_tree),
    ("数据结构-卡特兰", ds_catalan),
    ("数据结构-折半查找", ds_bsearch),
    ("数据结构-排序树最坏", ds_bst_worst),
    ("数据结构-二叉树度数1", ds_btree_degree1),
    ("数据结构-对称矩阵下标", ds_sym_index),
    ("数据结构-右孩子编号", ds_right_child),
    ("概率-条件概率", prob_cond),
    ("概率-二项分布", prob_binom_pk),
    ("概率-标准化", prob_z),
    ("概率-二元关系", prob_relation),
    ("概率-方差", prob_variance),
    ("概率-整除", prob_divisible),
    ("AI-精确率", comp_precision),
    ("AI-全连接参数量", ai_fc_params),
    ("C语言-for次数", c_for_count),
    ("C语言-指针自增", c_ptr_add),
    ("操作系统-信号量", os_semaphore),
    ("操作系统-缺页", os_page_faults),
    ("网络-可用主机", net_hosts),
    ("网络-子网数", net_subnets),
    ("网络-传播时延", net_delay),
    ("网络-慢启动", net_slowstart),
    ("网络-IP分类", net_ipcls),
    ("网络-CRC", net_crc),
    ("网络-掩码前缀", net_mask_prefix),
    ("组成-指令耗时", comp_cpu_time),
    ("物理-位移", phy_s),
    ("物理-速度", phy_v),
    ("物理-自由落体", phy_fall),
    ("物理-合力", phy_force),
    ("物理-动能", phy_ek),
    ("物理-电压", phy_ohm_voltage),
    ("物理-电流", phy_current),
    ("物理-电功率", phy_power),
    ("物理-串联", phy_series),
    ("物理-并联", phy_parallel),
    ("物理-波长", phy_wavelength),
    ("物理-单摆", phy_pendulum),
    ("物理-库仑力", phy_coulomb),
    ("物理-气体体积", phy_gas),
    ("物理-折射率比", phy_refract),
]


def solve_extra(q):
    q = str(q)
    for tag, fn in RULES:
        try:
            v = fn(q)
        except Exception:
            v = None
        if v is not None:
            return v, tag
    return None
