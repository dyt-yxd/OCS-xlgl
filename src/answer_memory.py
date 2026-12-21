# -*- coding: utf-8 -*-
"""
answer_memory —— 本地答题记忆（零成本、零外部依赖，仅用 Python 标准库）

设计原则（与 smart_relay 约定）：
1. 只记"固定题面、会重复"的题，归一化后按指纹精确匹配；
2. 纯数字选项的随机计算题自动跳过——数字一变就是新题，记了也对不上；
3. "换说法"走三道闸：极性词一致 + 选项集合完全一致 + 题干相似度≥阈值，且唯一才认；
4. 宁可认不出，绝不认错：认不出一律返回 None，由调用方走原流程。

存储：SQLite，每次操作新开连接 + 全局锁，保证多线程安全。
"""
import os
import re
import json
import time
import sqlite3
import hashlib
import threading
from datetime import datetime, timedelta
from difflib import SequenceMatcher

_HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(_HERE, "answer_memory.db")
CURRENT_MEM_SCHEMA_VERSION = 1   # PRAGMA user_version；只增不回退
# 建表/补列的唯一定义，存储迁移工具与运行期初始化共用，避免两套列清单漂移。
MEM_TABLE_SQL = """CREATE TABLE IF NOT EXISTS mem(
                       key TEXT PRIMARY KEY,
                       stem TEXT,
                       opts TEXT,
                       answer TEXT,
                       ans_text TEXT,
                       source TEXT,
                       hits INTEGER DEFAULT 0,
                       created TEXT,
                       last TEXT,
                       verify TEXT,
                       pend_n INTEGER DEFAULT 0,
                       pend_ans TEXT,
                       pend_conflict INTEGER DEFAULT 0)"""
MEM_OPTIONAL_COLUMNS = (("ans_text", "TEXT"), ("verify", "TEXT"),
                        ("pend_n", "INTEGER DEFAULT 0"), ("pend_ans", "TEXT"),
                        ("pend_conflict", "INTEGER DEFAULT 0"), ("pend_ts", "TEXT"),
                        ("dead", "INTEGER DEFAULT 0"))
MEM_BASE_COLUMNS = ("key", "stem", "opts", "answer", "ans_text", "source",
                    "hits", "created", "last", "verify", "pend_n", "pend_ans",
                    "pend_conflict")
MEM_EXPECTED_COLUMNS = MEM_BASE_COLUMNS + tuple(
    c for c, _ in MEM_OPTIONAL_COLUMNS if c not in MEM_BASE_COLUMNS)
SIM_THRESHOLD = 0.90          # 近义词放行门槛
MAX_FULL_SCAN = 8000          # 超过此行数只走精确匹配，不做相似全表扫描
_LOCK = threading.Lock()
_RECALL_STATS = {"calls": 0, "hits": 0, "exact": 0, "similar": 0,
                 "candidates": 0, "total_ms": 0.0, "last_log": 0.0}
_MEM_HAS_ANS_TEXT = False    # 库是否已补 ans_text 列（首次连接时探查）
_WRITE_RETRIES = 8           # BEGIN IMMEDIATE / commit 被临时锁住时的有限重试
_RETRY_BASE_SEC = 0.03

_PUNCT = "？?。.、，,；;：:！!~～·"
_NEG = ("不", "错误", "错", "非", "无", "FALSE")

# 字母型答案（单/多选）：A、ABC 这类。必须连带"每个字母指向的选项内容"一起存，
# 否则同一题换了选项顺序，字母就指错了（指纹按排序选项算，顺序信息本身不进指纹）。
_LETTER_ANS = re.compile(r"^[A-H]{1,8}$")

# 高置信来源才允许写入；本地引擎类不写（下次引擎照样算，存了冗余）
_CACHEABLE_EXACT = ("模型一致", "复核投票", "言溪仲裁")

# 待复核闸（路线②-B）：题库外的题，第一次只记"见过"，不当场生效；
# 第二次再被问到、答案与底稿一致才写入并立即可用——用"重复"本身当筛子，
# 只给真有重复价值的题做缓存，不占库、不背一次性题目的错误风险。
PEND_NEED = 2
PEND_CONFLICT_MAX = 2
# 并发/重试去重：同一道题在极短时间内被重复写入只算一票。
# 不加这条，4 个并发请求（或客户端重试）就能凑成"两次一致"，把 B 方案的闸门打穿——
# 实测 8 线程同题并发时，第一轮就有一票被当成第二次，直接转正。
# 窗口取 30 秒：并发请求虽然同时发出，但各自等模型的时间不一样，写入时刻能相差
# 5–10 秒（实测 3 秒窗口拦不住 4 并发）。同一道题半分钟内被写两次，基本上是重试或并发，
# 不是"第二次考试又遇到"；代价只是这种重复会晚一轮才转正，不影响任何答案。
try:
    PEND_DEDUP_SEC = float(os.environ.get("OCS_PEND_DEDUP_SEC", "30"))
except Exception:
    PEND_DEDUP_SEC = 30.0

# 草稿治理：题库外的新题每道都会留一张"待复核"草稿，题目不重复它就永远躺着。
# 一个学期几千道一次性题，不治理的话库会被死数据撑胖，体检和查询都被拖慢。
# 只删"待复核"草稿，题库核对/重复验证通过/人工判系统对等任何已定论条目一律不碰。
DRAFT_TTL_DAYS = 7          # 草稿超过 7 天没再被问到，删
DRAFT_MAX = 2000            # 草稿总量硬上限，超了按 last 从旧到新削
_PRUNE_INTERVAL = 600       # 两次清理之间至少隔 10 分钟，避免每条写入都 COUNT
_PRUNE_TS = 0.0
_PRUNE_TOTAL = 0
# 只有这些 verify 状态的条目才允许命中（NULL = 老库升级前条目，保持可用，不倒退）
_OK_VERIFY = ("题库核对", "题库来源", "人工判系统对", "重复验证通过", "交叉验证通过",
              "重复验证通过+题库印证", "交叉验证通过+题库印证",
              "重复验证通过+在线题库印证", "交叉验证通过+在线题库印证")
# 人工订正钉住的状态（#284）：模型投票只认"待复核"，题库来源又会覆盖旧结论，
# 所以人工判过的条目必须两路都不许翻案，靠这一个常量统一引用，避免各处手写字符串。
HUMAN_VERIFY = "人工判系统对"

# ---------- 题库尺子（尺子工程） ----------
# 用途：转正**之前**先问一次题库。题库有这题、但正确答案与模型给的答案不同，
#       就拒绝转正并置为"题库冲突"冻结，等人工看。
# 边界：题库只做否决/印证，绝不提供答案——它依旧是尺子，不是答案源。
#       没注入校验函数（生产包没带题库）或题库里没这题 → 返回 None，行为与旧版完全一致。
_BANK_CHECK = None


def set_bank_check(fn):
    """由 smart_relay 注入：fn(stem, opts) -> 正确选项内容（多选用 | 连接）或 None。"""
    global _BANK_CHECK
    _BANK_CHECK = fn


def _canon_text(t):
    """把答案内容规范成可与 ans_text 直接比较的形式（去标点/空白、排序、去空段）。"""
    parts = [clean_text(x) for x in str(t or "").split("|")]
    return "|".join(sorted(p for p in parts if p))


def bank_verdict(stem, opts, ans_text):
    """return 'pass' 题库印证一致 / 'block' 题库明确指向别的答案 / None 无法判定"""
    fn = _BANK_CHECK
    if fn is None or not str(ans_text or "").strip():
        return None
    try:
        want = fn(stem, list(opts or []))
    except Exception:
        return None
    if not want:
        return None
    return "pass" if _canon_text(want) == _canon_text(ans_text) else "block"


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _half_width(s):
    """全角空格/数字/字母转半角，本模块自包含，不依赖 smart_relay。"""
    out = []
    for ch in str(s):
        code = ord(ch)
        if code == 0x3000:
            out.append(" ")
        elif 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def clean_text(s):
    s = _half_width(s)
    s = re.sub(r"[（(]\s*[）)]", "", s)          # 空括号（填空占位）整个删掉
    s = s.replace("（", "(").replace("）", ")")  # 中文括号统一为英文
    s = re.sub(r"\s+", "", s)                   # 所有空白压掉
    for ch in _PUNCT:                           # 常见标点去掉
        s = s.replace(ch, "")
    return s.upper()


def _polar(s):
    return tuple(w for w in _NEG if w in s)


# 决定答案的"实质"符号：数字、字母变量、运算符。换说法只动虚词/近义词，不该改这些。
_HARD = re.compile(r"\d+(?:\.\d+)?|[A-Z]+|[+\-*/=×÷^<>]")


def _hard_tokens(s):
    return tuple(_HARD.findall(str(s)))


# 无条件理科词：出现即判理科。
# 概念型（方程/求导…）、应用题型（平均/提价…）、数学名词（质数/次方…）、
# 以及"平方米/立方米/亩/斤/吨/分钟"这类只在计算题里出现的单位。
_SCI_STRONG = re.compile(
    r"方程|积分|导数|极限|矩阵|行列式|概率|级数|函数|驻点|化学式|收敛|求导|微分|密度|"
    r"平均(?!海拔|气温|温度|人口|利润|利润率|工资)|提价|降价|涨价|百分|折扣|打[一二三四五六七八九十0-9]+折|"
    r"换算|分给|每人|剩余(?!价值)|相差|几倍|"
    r"平方米|立方米|公顷|亩|盎司|市尺|斤|吨|"
    r"排列|组合|排成|取出|速度|路程|单价|总价|效率|"
    r"质数|合数|因数|余数|次方|绝对值|阶乘|偶数|奇数|"
    r"[一二三四五六七八九十]+位数|几位数|"
    r"平方根|立方根|开方|平方(?!(?:千)?米|公里)|"
    r"(?:加上|减去|乘以|除以)|"
    r"(?<![A-Z])(?:SIN|COS|TAN|LOG|LN|LIM)(?![A-Z])|"
    r"∑|∫|∏|F\(|C\(|N\^")
# 中文/百分号运算：数字与运算符紧邻（"23加45""12乘34"）、运算符后接数字（"数减15"）、
# 中文数量（"三天""三小时"）、百分号、两数求和
_SCI_ARITH = re.compile(
    r"\d+\s*[加减乘除]\s*\d|\d+\s*倍|\d+\s*[%％]|[%％]|两数|数和是|之和是|之和为|之和等于|"
    r"[加减乘除]\s*\d+\s*(?:等于|是|得|为|多少)|"
    r"[二两三四五六七八九十]+\s*天|[二两三四五六七八九十]+\s*(?:小时|分钟|秒)")
# 几何词：只在题干带数字时才算计算题（"面积最大的国家"是常识，不是几何题）
_SCI_GEO = re.compile(
    r"面积|周长|体积|表面积|半径|直径|圆周|三角形|正方形|长方形|矩形|圆柱|圆锥|梯形|边长|底面积|侧面积|长度")
# 长度/质量单位：只在题干带数字（或"等于多少"）时才算换算题
# （"地球的半径大约是多少千米""长城长度是多少千米"是常识查询，不该判理科）
_SCI_UNIT = re.compile(r"千米|公里|厘米|分米|毫米|毫升|千克|公斤|升|平方千米|分钟")
_SCI_JUDGE = re.compile(r"对或错|只回答对|判断.*对错|是对的|是错的")
_SCI_OP = re.compile(r"^[+\-*/=×÷^<>]$")
_SCI_VAR = re.compile(r"^[A-Z]+$")


def is_science(stem):
    """判断是否理科/计算类，用于记忆取舍。
    数值计算题返回 True；英语填空、判断对错类概念事实、纯文科返回 False。"""
    s = str(stem)
    if "____" in s:
        return False
    su = s.upper()
    # 判断对错类：概念事实，固定答案，留给记忆
    if _SCI_JUDGE.search(s):
        return False
    if _SCI_STRONG.search(su):
        return True
    # "几位"要看上下文：题干里带数字（"12345 共有几位"）才是数位计算；
    # "我国陆地面积居第几位""排第几位"是常识/事实题，不该判理科（否则永远不入库）
    if "几位" in s and re.search(r"\d", s):
        return True
    if _SCI_ARITH.search(s):
        return True
    # 带数字（或"等于多少"）时，几何词/长度单位才按计算题处理
    has_num = bool(re.search(r"\d", s)) or ("等于多少" in s)
    if has_num and _SCI_GEO.search(su):
        return True
    if has_num and _SCI_UNIT.search(su):
        return True
    toks = _hard_tokens(su)
    if any(_SCI_OP.match(t) for t in toks):
        return True
    # 变量只在"单字母"时才当理科信号：x/y/P/n 是变量或逻辑符号；
    # 多字母（GPT、DNS、Ping、Cache、RM、BMI）在中文题干里是专有名词/缩写，是概念题，不该判理科
    if any(len(t) == 1 and _SCI_VAR.match(t) for t in toks):
        letters = len(re.findall(r"[A-Za-z]", s))
        # 英文句子字母占比高 → 英语
        if letters / max(len(s), 1) >= 0.5:
            return False
        return True
    return False


def all_numeric_options(opts):
    """选项全是数值 → 动态随机题，跳过记忆。"""
    if not opts:
        return False
    for o in opts:
        s = str(o).strip().replace(",", "")
        if not re.fullmatch(r"[+-]?\d+(\.\d+)?", s):
            return False
    return True


def fingerprint(stem, opts):
    c_stem = clean_text(stem)
    c_opts = sorted(clean_text(o) for o in opts)
    raw = c_stem + "|" + "#".join(c_opts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest(), c_stem, c_opts


def _is_locked(error):
    text = str(error).lower()
    return "locked" in text or "busy" in text


def _retry_locked(fn):
    """对 SQLite 的临时锁冲突做有限重试；其他异常原样抛出。"""
    for attempt in range(_WRITE_RETRIES):
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            if not _is_locked(exc) or attempt >= _WRITE_RETRIES - 1:
                raise
            time.sleep(_RETRY_BASE_SEC * (attempt + 1))


def _begin_immediate(conn):
    """写路径显式拿写锁，避免跨进程的读-改-写互相覆盖。"""
    if conn.in_transaction:
        return
    _retry_locked(lambda: conn.execute("BEGIN IMMEDIATE"))


def _commit(conn):
    _retry_locked(conn.commit)


def _init_schema(conn):
    """首次连接建表/补列；用 BEGIN IMMEDIATE 串行化，保证多进程首连幂等。"""
    def _run():
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(MEM_TABLE_SQL)
            cols = [r[1] for r in conn.execute("PRAGMA table_info(mem)")]
            for col, ddl in MEM_OPTIONAL_COLUMNS:
                if col not in cols:
                    conn.execute("ALTER TABLE mem ADD COLUMN %s %s" % (col, ddl))
            current_version = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
            if current_version < CURRENT_MEM_SCHEMA_VERSION:
                conn.execute("PRAGMA user_version = %d" % CURRENT_MEM_SCHEMA_VERSION)
            _commit(conn)
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
    _retry_locked(_run)
    globals()["_MEM_SCHEMA_READY"] = True
    # 服务启动首次连接时清一次草稿，之后靠写入节流
    _prune_drafts(conn, force=True)


def schema_version(conn):
    """只读返回当前 SQLite schema 版本（PRAGMA user_version）。"""
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0] or 0)


def _prune_drafts(conn, force=False):
    """清理过期/超量的"待复核"草稿。只动 verify='待复核'，其余一概不碰。
    节流：默认 10 分钟最多跑一次；force=True 时（服务启动、手动调用）无条件跑。"""
    global _PRUNE_TS, _PRUNE_TOTAL
    t = time.time()
    if not force and t - _PRUNE_TS < _PRUNE_INTERVAL:
        return 0
    _PRUNE_TS = t
    dead = 0
    try:
        _begin_immediate(conn)
        cutoff = (datetime.now() - timedelta(days=DRAFT_TTL_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        cur = conn.execute(
            "DELETE FROM mem WHERE verify='待复核' AND IFNULL(last,'')<>'' AND last < ?",
            (cutoff,))
        dead += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        n = conn.execute("SELECT COUNT(*) FROM mem WHERE verify='待复核'").fetchone()[0]
        if n > DRAFT_MAX:
            over = n - DRAFT_MAX
            cur = conn.execute(
                """DELETE FROM mem WHERE key IN (
                       SELECT key FROM mem WHERE verify='待复核'
                       ORDER BY IFNULL(last,'') ASC, IFNULL(created,'') ASC LIMIT ?)""",
                (over,))
            dead += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        _commit(conn)
        if dead:
            _PRUNE_TOTAL += dead
            print("[记忆] 草稿清理 %d 条（TTL %d 天 / 上限 %d）" % (dead, DRAFT_TTL_DAYS, DRAFT_MAX))
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        print("[记忆] 草稿清理失败(忽略):", e)
    return dead


def prune_now():
    """手动全量清理一次，返回删除条数。"""
    with _LOCK:
        conn = _connect()
        try:
            return _prune_drafts(conn, force=True)
        finally:
            conn.close()


def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        conn.execute("PRAGMA busy_timeout=10000")
        # WAL 让读与写并发，同时保留 SQLite 原有的单写者语义
        _retry_locked(lambda: conn.execute("PRAGMA journal_mode=WAL"))
        if not globals().get("_MEM_SCHEMA_READY"):
            _init_schema(conn)
    except Exception:
        conn.close()
        raise
    globals()["_MEM_HAS_ANS_TEXT"] = True
    return conn


def _bump(conn, key):
    _begin_immediate(conn)
    conn.execute("UPDATE mem SET hits=hits+1, last=? WHERE key=?", (_now(), key))
    _commit(conn)


def _remap(ans, ans_text, c_opts):
    """把库里的答案换算成"当前选项顺序"下的答案。
    - 非字母答案（填空、判断、简答）：原样返回，与选项顺序无关
    - 字母答案 + 有 ans_text：按内容在当前选项里逐个定位，全部唯一才认
    - 字母答案 + 无 ans_text（老数据）：顺序不可信，一律不认（宁缺毋错）
    """
    a = str(ans or "").strip().upper()
    if not _LETTER_ANS.match(a):
        return str(ans).strip()
    if not c_opts or not ans_text:
        return None
    parts = [p for p in str(ans_text).split("|") if p]
    if not parts:
        return None
    letters = []
    for p in parts:
        pos = [i for i, o in enumerate(c_opts) if o == p]
        if len(pos) != 1:
            return None
        letters.append(chr(65 + pos[0]))
    if len(letters) != len(a):
        return None
    return "".join(sorted(letters))


def _recall_impl(stem, opts):
    """命中返回缓存答案字符串；任何拿不准都返回 None。"""
    if all_numeric_options(opts):
        return None
    key, c_stem, c_opts = fingerprint(stem, opts)
    cur = [clean_text(o) for o in opts] if opts else []   # 当前真实顺序（fingerprint 里的是排序版）
    opts_json = json.dumps(c_opts, ensure_ascii=False)
    candidate = None
    with _LOCK:
        conn = _connect()
        try:
            row = conn.execute("SELECT answer, ans_text, verify, IFNULL(dead,0) FROM mem WHERE key=?", (key,)).fetchone()
            if row:
                if row[3]:
                    return None          # 已下线（软删除）：运行中的进程写回也复活不了
                # 待复核/复核冲突的草稿不参与答题：宁可这次重新算，也不把没验过的答案当真
                if row[2] is not None and row[2] not in _OK_VERIFY:
                    return None
                mapped = _remap(row[0], row[1], cur)
                if mapped is None:
                    return None       # 精确命中但顺序还原不出来：宁可不认，也不给错答案
                _RECALL_STATS["exact"] += 1
                _bump(conn, key)
                return mapped
            # 高相似路径：全表候选，过三道闸（极性 / 选项集合 / 相似度）
            n_total = conn.execute("SELECT COUNT(*) FROM mem").fetchone()[0]
            if n_total <= MAX_FULL_SCAN:
                for k, s2, o2, ans, atext, vf in conn.execute(
                        "SELECT key,stem,opts,answer,ans_text,verify FROM mem WHERE IFNULL(dead,0)=0"):
                    if vf is not None and vf not in _OK_VERIFY:  # 草稿不参与相似匹配
                        continue
                    if o2 != opts_json:                       # 闸2：选项集合必须完全一致
                        continue
                    if _polar(s2) != _polar(c_stem):         # 闸1：极性词必须一致
                        continue
                    r = SequenceMatcher(None, s2, c_stem).ratio()
                    if r >= SIM_THRESHOLD:                   # 闸3：高相似
                        if _hard_tokens(s2) != _hard_tokens(c_stem):
                            # 闸4：数字/变量/运算符不同就是另一道题，共同包装后缀再像也不认
                            continue
                        mv = _remap(ans, atext, cur)            # 候选也只按当前顺序重映射
                        if mv is None:                       # 顺序还原不出来就不算候选
                            continue
                        _RECALL_STATS["candidates"] += 1
                        if candidate is not None:            # 多个候选 → 保守不认
                            candidate = None
                            break
                        candidate = (k, mv)
        finally:
            conn.close()
    if candidate:
        _RECALL_STATS["similar"] += 1
        with _LOCK:
            conn = _connect()
            try:
                _bump(conn, candidate[0])
            finally:
                conn.close()
        return candidate[1]
    return None


def recall(stem, opts):
    """recall 计时/命中率包装；匹配语义仍由 _recall_impl 决定。"""
    t0 = time.perf_counter()
    ans = _recall_impl(stem, opts)
    ms = (time.perf_counter() - t0) * 1000.0
    st = _RECALL_STATS
    st["calls"] += 1
    st["total_ms"] += ms
    if ans is not None:
        st["hits"] += 1
    now = time.time()
    if now - st["last_log"] >= 60.0 and st["calls"]:
        st["last_log"] = now
        print("[记忆] recall n=%d 命中=%d(%.1f%%) 精确=%d 近似=%d 候选=%d 平均=%.2fms"
              % (st["calls"], st["hits"], 100.0 * st["hits"] / st["calls"],
                 st["exact"], st["similar"], st["candidates"],
                 st["total_ms"] / st["calls"]))
    return ans


def _ans_sig(answer, ans_text):
    """投票比对用的"答案实质"：字母答案比选项内容（选项顺序一变字母就变），
    填空/判断/简答直接比文本。"""
    a = str(answer or "").strip()
    if _LETTER_ANS.match(a.upper()) and ans_text:
        return str(ans_text)
    return a


# 已定论、可作为"同题干身份"参照的 verify 值（草稿/冲突/下线不算）
_STABLE_VERIFY = ("题库核对", "题库来源", "人工判系统对", "重复验证通过",
                  "交叉验证通过", "重复验证通过+题库印证", "交叉验证通过+题库印证",
                  "重复验证通过+在线题库印证", "交叉验证通过+在线题库印证")


def _stem_set_conflict(conn, c_stem, opts_j):
    """选项集盲区防护：同一题干已存在"选项集合不同"的已定论条目，说明选项被改动
    （缺项/多项/换项），本题身份存疑，不许靠模型自洽或交叉验证转正。
    真实考试只打乱选项顺序、集合不变（指纹相同），不会命中此闸。"""
    row = conn.execute(
        """SELECT COUNT(*) FROM mem
           WHERE stem=? AND IFNULL(dead,0)=0 AND IFNULL(opts,'')<>?
                 AND verify IN (%s)""" % ",".join("?" * len(_STABLE_VERIFY)),
        (c_stem, opts_j, *_STABLE_VERIFY)).fetchone()
    return int(row[0] or 0) > 0


def remember(stem, opts, answer, source, as_draft=False):
    """写入记忆。
    题库来源：立即可用（题库是人审过的标准答案）。
    模型来源：先落"待复核"草稿，不参与答题；同题再被问到、模型答案与草稿一致
    满 PEND_NEED 次才转正；连续对不上 PEND_CONFLICT_MAX 次判"复核冲突"，永不自转。
    as_draft=True：题库来源但本轮核不了（尺子没装载/题干定位不到），降级成"待复核"草稿，
    不直接转正——没核对过的题库答案不该享有"题库核对"的可信度。
    返回值 True 仅表示"这条现在可以被命中"（题库写入，或本次刚好转正）。
    """
    if answer is None or str(answer).strip() in ("", "无法确定"):
        return False
    if all_numeric_options(opts):
        return False
    if not (str(source).startswith("题库") or source in _CACHEABLE_EXACT):
        return False
    key, c_stem, c_opts = fingerprint(stem, opts)
    raw = [clean_text(o) for o in opts] if opts else []
    a = str(answer).strip().upper()
    ans_text = None
    if _LETTER_ANS.match(a) and raw:
        idxs = [ord(ch) - 65 for ch in a]
        if not all(0 <= i < len(raw) for i in idxs):
            return False                 # 字母越界，映射不了内容 → 不写
        # 按字母序存内容，与 recall 的 sorted 输出对齐
        ans_text = "|".join(raw[i] for i in sorted(idxs))
    bank = str(source).startswith("题库")
    draft_only = bool(as_draft) and bank      # 题库来源但本轮核不了 → 降级草稿
    if draft_only:
        bank = False                          # 走草稿口径：verify=待复核，不直接可用
    sig = _ans_sig(answer, ans_text)
    opts_j = json.dumps(c_opts, ensure_ascii=False)
    now = _now()

    with _LOCK:
        conn = _connect()
        try:
            _begin_immediate(conn)
            row = conn.execute(
                "SELECT verify,pend_n,pend_ans,pend_conflict,pend_ts FROM mem WHERE key=?",
                (key,)).fetchone()

            # ---------- 首次见到这道题 ----------
            if row is None:
                conn.execute(
                    """INSERT INTO mem(key,stem,opts,answer,ans_text,source,hits,
                                       created,last,verify,pend_n,pend_ans,pend_conflict,pend_ts)
                       VALUES(?,?,?,?,?,?,0,?,?,?,?,?,0,?)""",
                    (key, c_stem, opts_j, str(answer), ans_text, str(source), now, now,
                     "题库核对" if bank else "待复核",
                     0 if bank else 1, None if bank else sig, None if bank else now))
                _commit(conn)
                if not bank:
                    _prune_drafts(conn)     # 新增草稿后顺手清理，内部节流
                return True if bank else "pending"

            v, pn, pa, pc = row[0], int(row[1] or 0), row[2] or "", int(row[3] or 0)
            pts = row[4] or ""

            # ---------- 题库来源最硬：直接覆盖转正 ----------
            if bank:
                if v == "人工判系统对":
                    return False         # 人工定过的，题库也不翻案
                conn.execute(
                    """UPDATE mem SET answer=?,ans_text=?,source=?,last=?,
                              verify='题库核对',pend_n=0,pend_ans=NULL,pend_conflict=0,
                              dead=0
                       WHERE key=?""",
                    (str(answer), ans_text, str(source), now, key))
                _commit(conn)
                return True

            # ---------- 降级草稿：题库来源但本轮核不了（尺子没装载/定位不到） ----------
            # 只刷新内容、固定落"待复核"，不给投票权——没核对过的答案不该靠重复出现转正；
            # 已经有人工/题库/验证定论的行也不许被它覆盖。
            if draft_only:
                if v == "人工判系统对" or (v is not None and v != "待复核"):
                    return False
                conn.execute(
                    """UPDATE mem SET answer=?,ans_text=?,source=?,last=?,
                              verify='待复核',pend_n=1,pend_ans=?,pend_conflict=0,dead=0
                       WHERE key=?""",
                    (str(answer), ans_text, str(source), now, sig, key))
                _commit(conn)
                return "pending"

            # ---------- 模型来源：只给"待复核"草稿投票 ----------
            # 其余状态（人工判系统对/重复验证通过/复核冲突/题库核对/题库来源/
            # 题库冲突/老库 NULL）都已定论，不让模型翻案
            if v != "待复核":
                return False

            # ---------- 并发/重试去重 ----------
            # 同一题在 PEND_DEDUP_SEC 秒内的重复写入只算一票：8 个并发请求同时打进来，
            # 或者客户端自动重试，不能被当成"第二次又见了"而直接转正。
            if pts and pa:
                try:
                    gap = (datetime.now() - datetime.strptime(pts, "%Y-%m-%d %H:%M:%S")).total_seconds()
                    if 0 <= gap < PEND_DEDUP_SEC:
                        return False
                except Exception:
                    pass

            if not pa:                   # 老待复核条目没有比对底稿：先记第一票
                conn.execute(
                    "UPDATE mem SET pend_n=1,pend_ans=?,pend_conflict=?,last=?,pend_ts=? WHERE key=?",
                    (sig, pc, now, now, key))
                _commit(conn)
                return False

            if sig != pa:                # 答案对不上 → 冲突
                pc += 1
                if pc >= PEND_CONFLICT_MAX:
                    conn.execute(
                        """UPDATE mem SET verify='复核冲突',pend_n=0,pend_ans=?,
                                  pend_conflict=?,last=?,pend_ts=? WHERE key=?""",
                        (sig, pc, now, now, key))
                    print("[记忆] 复核冲突，冻结待人工:", c_stem[:24])
                else:
                    conn.execute(
                        "UPDATE mem SET pend_n=0,pend_ans=?,pend_conflict=?,last=?,pend_ts=? WHERE key=?",
                        (sig, pc, now, now, key))
                _commit(conn)
                return False

            pn += 1                      # 一致 → 加一票
            if pn >= PEND_NEED:
                # 选项集盲区：同题干已存在不同选项集合的定论条目，说明选项被改动，
                # 身份存疑，拒绝靠模型自洽转正，冻结等人工。
                if _stem_set_conflict(conn, c_stem, opts_j):
                    conn.execute(
                        """UPDATE mem SET verify='选项集冲突',pend_n=?,pend_ans=?,
                                  pend_conflict=IFNULL(pend_conflict,0)+1,last=?,pend_ts=?
                           WHERE key=?""",
                        (pn, sig, now, now, key))
                    _commit(conn)
                    print("[记忆] 选项集冲突:同题干选项集合不一致,拒绝转正:", c_stem[:24])
                    return False
                # 尺子工程：转正前先过题库。模型自洽不等于正确——今天已抓到 2 例
                # "两次一致但答案是错的"（慢启动、嵌入式OS）。题库有这题却不认这个答案，
                # 就不许转正，直接冻结等人工；题库认同则记"题库印证"，方便日后审计。
                _vd = bank_verdict(c_stem, raw, ans_text)
                if _vd == "block":
                    conn.execute(
                        """UPDATE mem SET verify='题库冲突',pend_n=?,pend_ans=?,
                                  pend_conflict=IFNULL(pend_conflict,0)+1,last=?,pend_ts=?
                           WHERE key=?""",
                        (pn, sig, now, now, key))
                    _commit(conn)
                    print("[记忆] 尺子拦截:模型%d次一致但题库不认,冻结:" % pn, c_stem[:24])
                    return False
                _vf = "重复验证通过+题库印证" if _vd == "pass" else "重复验证通过"
                conn.execute(
                    """UPDATE mem SET answer=?,ans_text=?,source=?,last=?,
                              verify=?,pend_n=?,pend_ans=?,pend_conflict=0,
                              pend_ts=? WHERE key=?""",
                    (str(answer), ans_text, str(source), now, _vf, pn, sig, now, key))
                _commit(conn)
                print("[记忆] 复核转正(%d 次一致%s):" % (pn, "+题库印证" if _vd == "pass" else ""),
                      c_stem[:24])
                return True
            conn.execute(
                "UPDATE mem SET pend_n=?,pend_ans=?,pend_conflict=?,last=?,pend_ts=? WHERE key=?",
                (pn, sig, pc, now, now, key))
            _commit(conn)
            return False
        finally:
            conn.close()


def pending_info(key):
    """取一条草稿的比对底稿，供交叉验证用。返回 (verify, ans_text, answer, opts_json)。"""
    with _LOCK:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT verify,IFNULL(ans_text,''),IFNULL(answer,''),IFNULL(opts,'[]') "
                "FROM mem WHERE key=?", (key,)).fetchone()
        finally:
            conn.close()
    return row


def promote(key):
    """交叉验证通过 → 转正（只对仍在"待复核"的条目生效）。
    转正前同样过题库尺子：题库不认这个答案就直接冻结，不给"交叉验证通过"。"""
    with _LOCK:
        conn = _connect()
        try:
            _begin_immediate(conn)
            row = conn.execute(
                "SELECT stem,opts,ans_text FROM mem "
                "WHERE key=? AND IFNULL(verify,'')='待复核'", (key,)).fetchone()
            if not row:
                return False
            # 选项集盲区：同题干已有不同选项集合的定论，拒绝交叉验证转正。
            if _stem_set_conflict(conn, row[0], row[1] or "[]"):
                conn.execute(
                    "UPDATE mem SET verify='选项集冲突', "
                    "pend_conflict=IFNULL(pend_conflict,0)+1, last=? WHERE key=?",
                    (_now(), key))
                _commit(conn)
                print("[记忆] 选项集冲突:交叉验证也拒绝转正:", str(row[0])[:24])
                return False
            try:
                _opts = json.loads(row[1] or "[]")
            except Exception:
                _opts = []
            _vd = bank_verdict(row[0], _opts, row[2] or "")
            if _vd == "block":
                conn.execute(
                    "UPDATE mem SET verify='题库冲突', "
                    "pend_conflict=IFNULL(pend_conflict,0)+1, last=? WHERE key=?",
                    (_now(), key))
                _commit(conn)
                print("[记忆] 尺子拦截:交叉验证通过但题库不认,冻结:", str(row[0])[:24])
                return False
            _vf = "交叉验证通过+题库印证" if _vd == "pass" else "交叉验证通过"
            cur = conn.execute(
                "UPDATE mem SET verify=?, pend_conflict=0, last=? "
                "WHERE key=? AND IFNULL(verify,'')='待复核'", (_vf, _now(), key))
            _commit(conn)
            return cur.rowcount > 0
        finally:
            conn.close()


def freeze(key):
    """交叉验证答案与草稿不一致 → 冻结，永不自转，等人工处理。"""
    with _LOCK:
        conn = _connect()
        try:
            _begin_immediate(conn)
            cur = conn.execute(
                "UPDATE mem SET verify='复核冲突', "
                "pend_conflict=IFNULL(pend_conflict,0)+1, last=? "
                "WHERE key=? AND IFNULL(verify,'')='待复核'", (_now(), key))
            _commit(conn)
            return cur.rowcount > 0
        finally:
            conn.close()


def retire(key, reason=""):
    """下线一条记忆（软删除）。
    为什么不用 DELETE：删了磁盘记录，正在跑的那个进程内存里还有缓存，
    下次命中时会把旧记录原样写回来，形成"删了又复活"。今天修输入井那题就踩过。
    改成打 dead 标记后，即使被写回，dead 还是 1，照样不参与答题；
    题库重新写入时才会把 dead 清掉（视为拿到了新的标准答案）。"""
    with _LOCK:
        conn = _connect()
        try:
            _begin_immediate(conn)
            cur = conn.execute(
                "UPDATE mem SET dead=1, verify='已下线', last=? WHERE key=?", (_now(), key))
            _commit(conn)
            if cur.rowcount and reason:
                print("[记忆] 已下线:", str(reason)[:40])
            return cur.rowcount > 0
        finally:
            conn.close()


def human_correct(stem, opts, answer, ans_text=None, source="错题本"):
    """人工订正写回记忆：钉成 verify='人工判系统对'（模型与题库都不再翻案）。

    为什么不走 remember()：模型票只给"待复核"，题库来源又会覆盖既有结论，
    人工判过的东西两边都不该动，所以这里是一条独立写路径。

    返回 dict：{"ok": bool, "key": str, "before": {"answer","verify"} | None, "error": ...}
    before 是给调用方留痕用的（原答案要写进错题本备注，撤销时还得改回去）。

    字母答案（A / ABD …）且调用方没给 ans_text 时，按传入 opts 的原始顺序把字母换成
    清理后的选项文本（多选用 "|" 拼接）一并写入 ans_text：指纹里的选项是排序过的，
    不存内容的话 recall 的 _remap 还原不出顺序，这条订正永远命中不了。字母越界或
    opts 缺失直接返回 ok=False，不写半条。调用方给了 ans_text 的原样保留；非字母答案
    不补 ans_text，行为与旧版一致。
    """
    if answer is None or str(answer).strip() == "":
        return {"ok": False, "error": "答案为空", "key": None, "before": None}
    key, c_stem, c_opts = fingerprint(stem, opts)
    _a = str(answer).strip().upper()
    if _LETTER_ANS.match(_a) and (ans_text is None or str(ans_text).strip() == ""):
        _raw = [clean_text(o) for o in (opts or [])]
        _idxs = [ord(ch) - 65 for ch in _a]
        if not _raw:
            return {"ok": False, "key": key, "before": None,
                    "error": "答案 %s 是字母，但没有可用的选项，无法换算 ans_text，未写入" % _a}
        if any(i < 0 or i >= len(_raw) for i in _idxs):
            return {"ok": False, "key": key, "before": None,
                    "error": "答案字母 %s 超出选项范围（共 %d 项），未写入" % (_a, len(_raw))}
        # 与 remember() 同口径：按字母序存内容；_remap 只看内容不看顺序
        ans_text = "|".join(_raw[i] for i in sorted(_idxs))
    opts_j = json.dumps(c_opts, ensure_ascii=False)
    now = _now()
    with _LOCK:
        conn = _connect()
        try:
            _begin_immediate(conn)
            row = conn.execute(
                "SELECT answer,verify,IFNULL(dead,0) FROM mem WHERE key=?", (key,)).fetchone()
            # 已下线的不许静默复活：下线是人工动作，订正也是人工动作，两个动作对着干时
            # 必须由人来解，不能靠一次订正把"已下线"抹掉。
            if row and int(row[2] or 0) == 1:
                return {"ok": False, "key": key, "before": None,
                        "error": "该题已在记忆中下线（dead=1），请先解除下线再订正"}
            if row is None:
                conn.execute(
                    """INSERT INTO mem(key,stem,opts,answer,ans_text,source,hits,
                                       created,last,verify,pend_n,pend_ans,pend_conflict)
                       VALUES(?,?,?,?,?,?,0,?,?,?,0,NULL,0)""",
                    (key, c_stem, opts_j, str(answer), ans_text, str(source), now, now,
                     HUMAN_VERIFY))
                before = None
            else:
                before = {"answer": row[0], "verify": row[1]}
                conn.execute(
                    """UPDATE mem SET answer=?,ans_text=COALESCE(?,ans_text),source=?,
                              verify=?,pend_n=0,pend_ans=NULL,pend_conflict=0,last=?
                       WHERE key=?""",
                    (str(answer), ans_text, str(source), HUMAN_VERIFY, now, key))
            _commit(conn)
        finally:
            conn.close()
    return {"ok": True, "key": key, "before": before, "error": None}


def human_revert(stem, opts, answer):
    """撤销人工订正：answer 改回原答案，verify 退回"待复核"，让模型重新挣票。

    last 必须与 verify 一起刷新：_connect() 每进程首连会 _prune_drafts(force=True)，
    删除条件正是 verify='待复核' 且 last < now-7天 —— 只改 verify 的话，
    这条刚退回的草稿会在下一个进程连库时被当场删掉（#284 实测踩过）。
    """
    if answer is None or str(answer).strip() == "":
        return {"ok": False, "error": "原答案为空", "key": None}
    key, _c_stem, _c_opts = fingerprint(stem, opts)
    now = _now()
    with _LOCK:
        conn = _connect()
        try:
            _begin_immediate(conn)
            row = conn.execute("SELECT verify FROM mem WHERE key=?", (key,)).fetchone()
            if row is None:
                return {"ok": False, "key": key, "error": "记忆里没有这条，无需撤销"}
            if (row[0] or "") != HUMAN_VERIFY:
                return {"ok": False, "key": key,
                        "error": "当前状态是 %r，不是人工订正，撤销无意义" % (row[0],)}
            conn.execute(
                "UPDATE mem SET answer=?,ans_text=NULL,verify='待复核',pend_n=0,pend_ans=NULL,"
                "pend_conflict=0,last=? WHERE key=?",
                (str(answer), now, key))
            _commit(conn)
        finally:
            conn.close()
    return {"ok": True, "key": key, "error": None}


def stats():
    with _LOCK:
        conn = _connect()
        try:
            n = conn.execute("SELECT COUNT(*) FROM mem").fetchone()[0]
            h = conn.execute("SELECT COALESCE(SUM(hits),0) FROM mem").fetchone()[0]
            p = conn.execute("SELECT COUNT(*) FROM mem WHERE verify='待复核'").fetchone()[0]
            x = conn.execute("SELECT COUNT(*) FROM mem WHERE verify='复核冲突'").fetchone()[0]
            # 尺子工程新增两个观测口径：被题库否决冻结的、被题库印证的
            b = conn.execute("SELECT COUNT(*) FROM mem WHERE verify='题库冲突'").fetchone()[0]
            e = conn.execute("SELECT COUNT(*) FROM mem WHERE verify LIKE '%+题库印证' OR verify LIKE '%+在线题库印证'").fetchone()[0]
            d = conn.execute("SELECT COUNT(*) FROM mem WHERE IFNULL(dead,0)=1").fetchone()[0]
        finally:
            conn.close()
    return {"entries": n, "hits": h, "pending": p, "conflict": x,
            "bank_conflict": b, "bank_echo": e, "retired": d,
            "ruler": _BANK_CHECK is not None,
            "draft_ttl_days": DRAFT_TTL_DAYS, "draft_max": DRAFT_MAX,
            "draft_pruned": _PRUNE_TOTAL}


if __name__ == "__main__":
    # 自测：用临时库隔离，不污染真实 answer_memory.db
    import tempfile
    # 自测要在同一秒里连续写同一道题来模拟"第二次遇到"，必须关掉并发去重窗口，
    # 否则 PEND_DEDUP_SEC=30 会把第二次当成重试拦掉，这一项永远红。
    PEND_DEDUP_SEC = 0.0
    DB_PATH = os.path.join(tempfile.gettempdir(), "answer_memory_selftest.db")
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)

    base_stem = "下列关于我国宪法的说法正确的是"
    base_opts = ["是国家的根本大法", "是普通法律", "由国务院制定", "可以随意修改"]

    def check(name, cond):
        print(("PASS " if cond else "FAIL ") + name)
        assert cond, name

    check("首次未命中", recall(base_stem, base_opts) is None)
    check("写入题库答案(立即可用)", remember(base_stem, base_opts, "A", "题库标准"))
    check("二次精确命中", recall(base_stem, base_opts) == "A")
    check("加空格/全角仍命中", recall("下列 关于我国宪法的说法正确的是？", base_opts) == "A")
    near_opts = base_opts
    check("近义替换(下列→以下)命中", recall("以下关于我国宪法的说法正确的是", near_opts) == "A")
    check("极性翻转(正确→错误)不认", recall("下列关于我国宪法的说法错误的是", base_opts) is None)
    # 选项乱序：字母必须按"内容"重新定位，不能照搬库里存的字母
    rev = list(reversed(base_opts))
    check("选项反转→字母重映射(D)", recall(base_stem, rev) == "D")
    swp = [base_opts[1], base_opts[0], base_opts[3], base_opts[2]]
    check("选项交换→字母重映射(B)", recall(base_stem, swp) == "B")
    check("选项被换不认", recall(base_stem, ["是国家的根本大法", "是行政法规", "由国务院制定", "可以随意修改"]) is None)
    check("大改写不认", recall("在我国具有最高法律效力的法律是", ["宪法", "民法典", "刑法", "行政法"]) is None)
    # 多选题：ABC 也要按内容重映射
    m_stem = "下列属于我国公民基本权利的有"
    m_opts = ["选举权", "受教育权", "劳动权", "服兵役"]
    check("多选写入", remember(m_stem, m_opts, "ABC", "题库标准"))
    check("多选原序命中", recall(m_stem, m_opts) == "ABC")
    check("多选反转→重映射(BCD)", recall(m_stem, ["服兵役", "劳动权", "受教育权", "选举权"]) == "BCD")
    # 老数据（ans_text 为空）的字母答案：不认，逼它下次重新学
    old_stem = "我国现行宪法是哪一年通过的"
    old_opts = ["1954年", "1982年", "1978年", "1975年"]
    k0, _, co0 = fingerprint(old_stem, old_opts)
    c0 = sqlite3.connect(DB_PATH)
    try:
        c0.execute("INSERT INTO mem(key,stem,opts,answer,ans_text,source,hits,created,last)"
                   " VALUES(?,?,?,?,?,?,0,?,?)",
                   (k0, clean_text(old_stem), json.dumps(co0, ensure_ascii=False),
                    "B", None, "模型一致", _now(), _now()))
        c0.commit()
    finally:
        c0.close()
    check("老数据字母答案不认(待重学)", recall(old_stem, old_opts) is None)
    check("纯数字选项不命中", recall("计算37×24的结果是", ["888", "889", "890", "891"]) is None)
    check("纯数字选项不写入", remember("计算37×24的结果是", ["888", "889", "890", "891"], "888", "模型一致") is False)
    check("低置信来源不写入", remember(base_stem, base_opts, "A", "退回FlashX") is False)
    check("空答案不写入", remember(base_stem, base_opts, "", "模型一致") is False)

    # ---- 待复核闸（路线②）：模型答案先落草稿，三票一致才转正 ----
    p_stem = "下列哪一项属于我国的根本政治制度"
    p_opts = ["人民代表大会制度", "多党合作制度", "民族区域自治", "基层群众自治"]
    check("模型答案首写=草稿(不生效)", remember(p_stem, p_opts, "A", "模型一致") == "pending")
    check("草稿不参与答题", recall(p_stem, p_opts) is None)
    check("第二次一致→转正", remember(p_stem, p_opts, "A", "模型一致") is True)
    check("转正后可命中", recall(p_stem, p_opts) == "A")
    check("转正后选项反转→重映射(D)", recall(p_stem, list(reversed(p_opts))) == "D")
    check("转正后模型不能改答案", remember(p_stem, p_opts, "B", "模型一致") is False)
    check("转正后答案未被改", recall(p_stem, p_opts) == "A")

    # 冲突判死：答案一直变，永远不转正，也不参与答题
    cf_stem = "下列不属于我国基本经济制度内容的是"
    cf_opts = ["公有制为主体", "多种所有制共同发展", "按劳分配为主体", "按需分配"]
    remember(cf_stem, cf_opts, "D", "模型一致")     # 第 1 票 D
    remember(cf_stem, cf_opts, "C", "模型一致")     # 冲突 1，底稿换成 C
    remember(cf_stem, cf_opts, "A", "模型一致")     # 冲突 2 → 判死
    check("冲突判死后不命中", recall(cf_stem, cf_opts) is None)
    check("判死后不再接受投票", remember(cf_stem, cf_opts, "A", "模型一致") is False)
    check("判死后依然不命中", recall(cf_stem, cf_opts) is None)

    # 题库来源：跳过闸门，立即可用
    bank_stem = "我国的国家性质是"
    bank_opts = ["人民民主专政", "资产阶级专政", "君主制", "联邦制"]
    check("题库来源立即可用", remember(bank_stem, bank_opts, "A", "题库标准"))
    check("题库条立即命中", recall(bank_stem, bank_opts) == "A")

    # ---- 交叉验证接口（relay 后台线程会用）：一次复验就能转正，不依赖题目重复 ----
    cv_stem = "下列人物中被称为诗圣的是"
    cv_opts = ["李白", "杜甫", "白居易", "王维"]
    check("草稿写入", remember(cv_stem, cv_opts, "B", "模型一致") == "pending")
    check("草稿仍不命中", recall(cv_stem, cv_opts) is None)
    _k, _, _ = fingerprint(cv_stem, cv_opts)
    _info = pending_info(_k)
    check("能取到复验底稿", _info is not None and _info[0] == "待复核" and _info[1] == "杜甫")
    check("复验一致→转正", promote(_k) is True)
    check("转正后命中", recall(cv_stem, cv_opts) == "B")

    fz_stem = "下列不属于二十四节气的是"
    fz_opts = ["立春", "雨水", "中秋", "惊蛰"]
    check("草稿写入2", remember(fz_stem, fz_opts, "C", "模型一致") == "pending")
    _k2 = fingerprint(fz_stem, fz_opts)[0]
    check("复验不一致→冻结", freeze(_k2) is True)
    check("冻结后不命中", recall(fz_stem, fz_opts) is None)
    check("冻结后不再转正", promote(_k2) is False)

    print("统计:", stats())
    os.remove(DB_PATH)
    print("全部自测通过")
