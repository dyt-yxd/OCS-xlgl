# -*- coding: utf-8 -*-
"""
OCS 智能中转小管家
- 监听 127.0.0.1:8765，接收 OCS（智谱格式）请求
- 文科/选择题：直接并发问 FlashX / Flash，答案一致直接返回
- 数学/计算题：自动改成分步推理提示，模型先推导再给答案，清洗 LaTeX 后对比
- 答案不一致才问言溪，言溪“站队”某模型才采纳；言溪失败/三方不同则退回 FlashX
- 只自动保存，不自动提交（由 OCS 端 upload=save 控制）
"""
import json, os, queue, random, re, socket, sqlite3, signal, threading, itertools, urllib.request, time, datetime
import hashlib, hmac, secrets
from urllib.parse import urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from answer_map import to_letters, parse_options
from math_utils import (is_math, build_cot, extract_final, extract_letter, clean_latex,
                        parse_question, is_code, build_code_choice_cot)
from image_formula import restore, URL_RE
# 凭证管理已抽到独立模块（2026-12-04）：函数名保持不变，文件内所有调用点零改动
from credentials import load_zhipu_key, read_yanxi_token
# 可插拔来源框架（2026-12-04）：注册表在本文件后部、各调用函数就绪后构建
from providers import (load_config as _load_provider_config,
                       build_registry as _build_registry,
                       ProviderContext)
# 弹性组件（熔断器 + 时间预算）已抽到独立模块（2026-12-04），名字保持不变
from resilience import tiku_breaker, budget_start, budget_clear, budget_left
# 错题本（2026-12-04）：收集未答出/疑似答错的题，路径可用 OCS_WRONGBOOK 环境变量覆盖
import wrongbook
WRONG_BOOK = wrongbook.WrongBook()
try:
    import rules_config         # 规则外置加载器（可选，失败则只用内置默认表）
except Exception:
    rules_config = None
try:
    import exam_strategy        # 第十二轮专项策略：反向选择/绝对化词/多选期望收益
except Exception:
    exam_strategy = None
try:
    # 阅读原文回查（可选）：插件只发题干+选项，阅读题的原文靠本地题库补回来。
    # 缺题库文件时索引为空，lookup 恒返回 None，行为与没这个模块完全一致。
    import passage_lookup
except Exception:
    passage_lookup = None
try:
    from math_templates import poisson_letter   # 题型模板（可选）
except Exception:
    poisson_letter = None
# 拆分出来的两块（2026-12-01）：选项映射是最底层纯函数，规则族是各学科判定分支。
# 用别名导入，文件里几百个调用点一个字都不用改。
from option_map import (div_int_quotient as _div_int_quotient,
                        map_value_to_option as _map_value_to_option)
from rules_newgen import newgen_guard as _newgen_guard
try:
    import usage_stats          # 本地用量记账（可选，失败不影响答题）
except Exception:
    usage_stats = None
try:
    import answer_counter       # 累计作答持久计数器（可选，失败不影响答题）
except Exception:
    answer_counter = None
try:
    # 本地扩展计算（数据结构/概率/网络/物理），可选模块：
    # 缺文件或缺依赖时置 None，调用处整块跳过，不拖累其他机器
    from calc_extra import solve_extra
    from calc_extra import os_page_faults
except Exception:
    solve_extra = None
    os_page_faults = None
try:
    # 不定积分单选逐选项求导验证、求导单选逐选项符号匹配（sympy 可选依赖，缺失时自动关闭）
    from integr_extra import antideriv_letter, deriv_letter, partial_letter
except Exception:
    antideriv_letter = None
    deriv_letter = None
    partial_letter = None
try:
    # 微分方程单选通解结构匹配（纯正则）
    from ode_extra import ode_letter
except Exception:
    ode_letter = None
try:
    # 第51轮：标准极限本地 sympy 求解（子进程硬超时，失败回退模型）
    from limit_extra import solve_limit as _limit_solve
except Exception:
    _limit_solve = None
try:
    # 第52轮：高数 A（上）复习题型本地精算（独立常驻 worker，失败静默回退模型）
    from review_math_extra import solve_review as _review_math_solve
except Exception:
    _review_math_solve = None
from hard_code_eval import judge_verdict, hard_single_value
from uni_engine import (solve as uni_solve, solve_with_options as uni_solve_choice,
                        format_scalar_answer)
try:
    from eng_guard import solve as eng_solve, solve_blank as eng_blank
except Exception:                                  # 英语守卫是可选模块，缺失不影响主流程
    def eng_solve(_content):
        return None
    def eng_blank(_content):
        return None
from arith_eval import judge_arith, blank_arith, multi_arith
from arith_extra import (convert_value, judge_convert, percent_value,
                        var_value, multi_blank_value, geometry_value, judge_geometry,
                        equation_value, clock_diff_value, age_value,
                        linear2_value, incompatible_convert)
try:
    import answer_memory          # 本地答题记忆（可选，失败不影响主流程）
    try:
        # 启动时清一次过期/超量的"待复核"草稿，避免一个学期的一次性题把库撑胖
        _pd = answer_memory.prune_now()
        if _pd:
            print("[记忆] 启动清理草稿 %d 条" % _pd)
    except Exception as _e:
        print("[记忆] 启动清理草稿跳过:", _e)
except Exception:
    answer_memory = None
try:
    import deepseek_fallback      # 最后保险（可选，缺 deepseek_key.txt 自动关闭）
except Exception:
    deepseek_fallback = None
try:
    import ai_tutor              # 《人工智能导论》新题专用兜底（可选）
except Exception:
    ai_tutor = None
try:
    import subject_kb            # 其他 14 科概念/公式本地规则（可选）
except Exception:
    subject_kb = None

BASE = os.path.dirname(os.path.abspath(__file__))

# ---------- 题库尺子（尺子工程） ----------
# 记忆转正前先问一次题库：题库有原题、但正确答案与模型答案不一致 → 拒绝转正、冻结待人工。
# 这里只加载本地题库做"零延迟校验"，题库只做否决/印证，不提供答案。
# 生产包默认不带题库文件（体积考虑），找不到就自动降级为关闭，答题链路完全不受影响。
_BANK_RULER = {"map": {}, "src": None}
# 记忆里存的题干带着"【单选题】""题目："这类前缀（来自 OCS 题面），
# 题库里的题干是干净的，不剥掉就永远对不上。
_BANK_TAG = re.compile(r"^\s*【(单选题|多选题|判断题|填空题)】\s*")


def _bank_stem_norm(s):
    t = _BANK_TAG.sub("", str(s or ""))
    t = re.sub(r"^\s*题目[:：]\s*", "", t)
    return answer_memory.clean_text(t)


def _bank_opt_clean(o):
    """题库匹配用的选项归一：先按换行取首行，再走 clean_text。

    OCR 切页/切栏时会把下一行残余（如「三」「——」）粘到选项末尾；
    这类尾部残余不属于选项本身，银行尺子与调用方两边都截到首行后
    仍能按同一指纹命中，且不会放宽对正常选项的匹配。
    """
    s = str(o or "").replace("\r\n", "\n").replace("\r", "\n")
    if "\n" in s:
        s = s.split("\n", 1)[0]
    return answer_memory.clean_text(s)


def _bank_ruler_key(stem, clean_opts):
    """题干+选项集合 → 16 位指纹。用指纹而不是明文，是为了把 1968 条尺子压成
    一个 ~100KB 的 json 塞进通用包（明文题库要 1.5MB，体积上不值得）。"""
    raw = _bank_stem_norm(stem) + "|" + "#".join(sorted(clean_opts))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _bank_ruler_check(stem, opts):
    m = _BANK_RULER["map"]
    if not m or answer_memory is None:
        return None
    try:
        co = [_bank_opt_clean(o) for o in opts]
    except Exception:
        return None
    return m.get(_bank_ruler_key(stem, co))


def _bank_exact_answer(stem, options):
    """题干+选项归一化全等命中题库时，返回该用的答案；否则 None。

    尺子里存的是"正确答案内容"（多选用 | 连接），这里按当前选项顺序还原成字母，
    对不上（选项文字被改动/缺失）就放弃，绝不给错位答案。
    判断题返回"对/错"文本（与题库分支口径一致），其余题型返回字母。
    """
    if not options or answer_memory is None:
        return None
    hit = _bank_ruler_check(stem, options)
    if not hit:
        return None
    try:
        co = [_bank_opt_clean(o) for o in options]
    except Exception:
        return None
    letters = []
    for part in str(hit).split("|"):
        key = answer_memory.clean_text(part)
        if key not in co:
            return None
        letters.append(chr(65 + co.index(key)))
    if not letters:
        return None
    return "".join(sorted(set(letters)))


# ---------- 题库采信分层（2026-12-15） ----------
# 1) 长文/阅读型（题干 ≥600 字，或命中 _is_eng_reading）不采信题库答案：这类题在题库里
#    错位率最高，必须靠"原文 + 模型"。日志固定一行 "[题库] 长文题不采信题库答案 key=…"，
#    便于按题统计长文占比。
# 2) 非长文题仍题库优先，但按来源分层：多源一致（≥2 源同答案）可以覆盖记忆；
#    单源只能覆盖"低可信"记忆（待复核/草稿等）。
# 3) 人工判系统对（answer_memory.HUMAN_VERIFY）永远最高，任何来源都不得覆盖。
LONG_STEM_CHARS = 600
_CALIB_LOG = os.path.join(BASE, "采信分歧.jsonl")     # 题库-记忆分歧样本，一行一条
_BANK_SRC2 = {"map": None, "ans": {}}                # 与尺子答案一致的同键集合（多源判定）
_RULER_STEMS = {"map": None}                        # 题干 → 出现次数（只为写入日志分档）


def _is_long_question(content, stem=None):
    """长文/阅读型判定：只看这条请求本身，不看题库里那条记录的长度。
    #296 这类"原文在库里、调用方只发短题干"的题，内容很短 → 走短题干题库优先，不在此列。"""
    if len(str(content or "")) >= LONG_STEM_CHARS:
        return True
    try:
        return bool(_is_eng_reading(content))
    except Exception:
        return False


def _bank_refuse_long(stem, opts):
    """长文题不采信题库：打一行日志（同时给出指纹，便于按题对日志统计），返回指纹。"""
    key = None
    try:
        if stem and opts and answer_memory is not None:
            key = _bank_ruler_key(stem, [_bank_opt_clean(o) for o in opts])
    except Exception:
        key = None
    inbank = bool(key and key in _BANK_RULER["map"])
    print("[题库] 长文题不采信题库答案 key=%s（题干 %d 字，%s）"
          % ((key or "-")[:12], len(str(stem or "")),
             "库内有同键也不用" if inbank else "库内无同键"))
    return key


_MEM_VERIFY_CACHE = {"map": {}, "t": 0.0}


def _mem_verify_by_stem(stem):
    """记忆走"高相似"路径命中时，精确键对不上——按归一化题干再找一次 verify。
    整表 877 行，缓存 60 秒；拿不到就当低可信（宁可让题库覆盖，也不误伤人工钉住的条目
    的方法见 _mem_verify_text：它先用精确键，命中就用精确值）。"""
    now = time.time()
    m = _MEM_VERIFY_CACHE["map"]
    if now - _MEM_VERIFY_CACHE["t"] > 60 or not m:
        try:
            conn = sqlite3.connect("file:%s?mode=ro" % answer_memory.DB_PATH, uri=True)
            try:
                rows = conn.execute("SELECT stem, verify FROM mem WHERE IFNULL(dead,0)=0").fetchall()
            finally:
                conn.close()
            m = {}
            for s, v in rows:
                if s:
                    m[answer_memory.clean_text(_BANK_TAG.sub("", str(s)))] = v
            _MEM_VERIFY_CACHE["map"] = m
            _MEM_VERIFY_CACHE["t"] = now
        except Exception:
            return None
    return m.get(answer_memory.clean_text(_BANK_TAG.sub("", str(stem or ""))))


def _mem_verify_text(stem, opts):
    """只读一次记忆行的 verify 文本；精确键没有就按题干再找；都找不到返回 None。"""
    if answer_memory is None:
        return None
    try:
        key = answer_memory.fingerprint(stem, opts)[0]
        conn = sqlite3.connect("file:%s?mode=ro" % answer_memory.DB_PATH, uri=True)
        try:
            row = conn.execute("SELECT verify FROM mem WHERE key=?", (key,)).fetchone()
        finally:
            conn.close()
        if row:
            return row[0]
    except Exception:
        pass
    try:
        return _mem_verify_by_stem(stem)
    except Exception:
        return None


def _mem_trust_level(verify):
    """记忆可信度分档：human（人工钉住）> high（重复/交叉验证）> bank（题库核对/题库来源）
    > normal（待复核/草稿等）。"""
    v = str(verify or "")
    if answer_memory is not None and v.startswith(answer_memory.HUMAN_VERIFY):
        return "human"
    if v.startswith("重复验证通过") or v.startswith("交叉验证通过"):
        return "high"
    if v.startswith("题库"):
        return "bank"
    return "normal"


def _allow_bank_override(mem_verify, src_count, conflict=False):
    """题库能不能覆盖记忆（2026-12-15 第二版，两道闸）：

    1) 同键多源答案不一致 → 弃权，谁也别盖谁（题库自己都没统一口径）；
    2) 人工判系统对 → 任何来源、任意源数都不覆盖；
    3) 单源（1 源）→ 不得覆盖 题库核对/题库来源/重复验证通过/交叉验证通过，只放行低可信；
    4) 多源一致（≥2 源）→ 可覆盖除人工判系统对以外的记忆。
    """
    if conflict:
        return False
    lvl = _mem_trust_level(mem_verify)
    if lvl == "human":
        return False
    if int(src_count or 1) >= 2:
        return True
    return lvl == "normal"


def _bank_answer_set(stem, opts):
    """该题各来源给出的答案集（去重后的内容串）。>1 个即"同键多源答案不一致"。"""
    try:
        key = _bank_ruler_key(stem, [_bank_opt_clean(o) for o in opts])
    except Exception:
        return []
    s = set()
    want = _BANK_RULER["map"].get(key)
    if want:
        s.add(want)
    _bank_src2_map()                      # 顺带把 tiku 侧答案集装好
    for a in (_BANK_SRC2.get("ans") or {}).get(key, ()):
        s.add(a)
    return sorted(x for x in s if x)


def _log_calib(key, bank, mem, final, src_count, verify, why, answer_set=None, decision=""):
    """采信分歧样本落 jsonl：日后判断"题库值不值得信"就看这份。

    字段：key / 原答案（记忆）/ 新答案（题库）/ 原 verify / 源数 / 答案集 / 决策 / why
    决策取 override（题库盖记忆）、keep（保留记忆）、abstain（多源冲突弃权）。
    """
    try:
        rec = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "key": key,
               "mem_ans": mem, "bank_ans": bank, "final": final,
               "mem_verify": verify, "src": src_count,
               "answer_set": list(answer_set or []),
               "decision": decision or why, "why": why}
        with open(_CALIB_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _bank_src2_map():
    """tiku.db 里与尺子答案完全一致的同键集合，用来区分"多源一致"和"单源"。
    干净装机没有 tiku.db → 空表 → 一律按单源处理：保守，但不会因此答错。"""
    if _BANK_SRC2["map"] is not None:
        return _BANK_SRC2["map"]
    m = set()
    ansmap = {}                            # 同键各来源给的答案集合（判"多源不一致"用）
    try:
        if answer_memory is None or passage_lookup is None:
            raise RuntimeError("answer_memory/passage_lookup 不可用")
        p = os.path.join(BASE, "..", "题库", "tikuAdapter", "tiku.db")
        if os.path.isfile(p):
            conn = sqlite3.connect("file:%s?mode=ro" % p, uri=True)
            try:
                rows = conn.execute("SELECT question, options, answer FROM tiku").fetchall()
            finally:
                conn.close()
            for q, op, ans in rows:
                try:
                    opts = json.loads(op or "[]")
                    answers = json.loads(ans or "[]")
                except Exception:
                    continue
                if not isinstance(opts, list) or len(opts) < 2 or not answers:
                    continue
                _pg, stem = passage_lookup._split_passage(q)
                stem = stem or q
                co = [_bank_opt_clean(o) for o in opts]
                key = _bank_ruler_key(stem, co)
                val = "|".join(sorted(_bank_opt_clean(a) for a in answers))
                ansmap.setdefault(key, set()).add(val)
                if _BANK_RULER["map"].get(key) == val:
                    m.add(key)
    except Exception as e:
        print("[题库] 源数索引不可用（按单源处理）:", e)
    _BANK_SRC2["map"] = m
    _BANK_SRC2["ans"] = ansmap
    return m


def _bank_src_count(stem, opts):
    """该题的题库来源数：1=只有本地尺子；2=尺子与 tiku.db 答案一致（多源）。"""
    try:
        key = _bank_ruler_key(stem, [_bank_opt_clean(o) for o in opts])
    except Exception:
        return 1
    return 2 if key in _bank_src2_map() else 1


def _answer_content(answer, opts):
    """把"字母答案"翻成选项内容（多选按字母序用 | 连接，与 remember 存 ans_text 的口径一致）；
    不是字母就原样返回。"""
    a = str(answer or "").strip().upper()
    if not opts or not a or not all("A" <= ch <= "Z" for ch in a):
        return str(answer or "")
    le = "ABCDEFGH"
    idxs = [le.index(ch) for ch in a if ch in le]
    if len(idxs) != len(a) or any(i >= len(opts) for i in idxs):
        return str(answer or "")
    return "|".join(str(opts[i]).strip() for i in sorted(idxs))


def _ruler_stem_index():
    """题干归一化 → 该题干在尺子里出现几次。只用来给"查不到/选项集不一致"两类日志分档，
    不参与判定。开发机读全科 jsonl；干净装机没这个文件 → 空表，一律按"查不到"记。"""
    if _RULER_STEMS["map"] is not None:
        return _RULER_STEMS["map"]
    idx = {}
    cands = [os.path.join(BASE, "..", "测试", "OCS大批量测试", "学科题库", "_全科_全部.jsonl"),
             os.path.join(BASE, "..", "..", "测试", "OCS大批量测试", "学科题库", "_全科_全部.jsonl")]
    for p in cands:
        if not os.path.isfile(p):
            continue
        try:
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        it = json.loads(line)
                    except Exception:
                        continue
                    s = _bank_stem_norm(it.get("stem"))
                    if s:
                        idx[s] = idx.get(s, 0) + 1
        except Exception as e:
            print("[写入] 题干索引读取失败:", e)
        break
    _RULER_STEMS["map"] = idx
    return idx


def _write_admit(source, stem, opts, answer):
    """题库来源写入前的准入判定（2026-12-15）。返回三态：

        "write"  照常写，题库来源落 verify=题库核对
        "draft"  降级写：尺子没装载 / 题干在尺子里定位不到 / 选项集不同 → 落 verify=待复核，
                 不直接转正（见 answer_memory.remember(as_draft=True)）
        "reject" 尺子能定位且答案不一致 → 拒写

    只在"题库来源"这条路上生效；模型来源（模型一致/单模型等）完全不受影响。
    """
    if not str(source or "").startswith("题库"):
        return "write"
    if answer_memory is None or not opts:
        return "write"
    try:
        co = [_bank_opt_clean(o) for o in opts]
        key = _bank_ruler_key(stem, co)
        cand = _answer_content(answer, opts)
        if not _BANK_RULER["map"]:
            # 尺子没装载（干净装机/缺文件）：核不了就别冒充"人审过的答案"
            print("[写入] 尺子未装载/未定位，题库来源降级为待复核 key=%s source=%s 待写=%r"
                  % (key[:12], source, cand))
            return "draft"
        want = _BANK_RULER["map"].get(key)
        if want is None:
            n = (_ruler_stem_index() or {}).get(_bank_stem_norm(stem), 0)
            print("[写入] 尺子未装载/未定位，题库来源降级为待复核 key=%s source=%s 待写=%r（%s）"
                  % (key[:12], source, cand,
                     "题干在尺子里但选项集不同" if n else "尺子查不到该题"))
            return "draft"
        if not cand or _bank_opt_clean(cand) != _bank_opt_clean(want):
            print("[写入] 拒写：与尺子答案不一致 key=%s 待写=%r 尺子=%r" % (key[:12], cand, want))
            return "reject"
        return "write"
    except Exception as e:
        print("[写入] 准入校验异常，降级为待复核:", e)
        return "draft"


# ---------- 旁路运维通知（#283，只报不办） ----------
# notify 是可选模块：延迟导入 + 全吞异常。没配置 URL、没装 apprise、发信超时……
# 一律返回 False，答题链路连一行都不许多等。四个触发点 + 阅读超时降级都从这里走。
_NOTIFY_EVENT = {"pool_exhausted": "pool_exhausted", "breaker_open": "breaker_open",
                 "balance_low": "balance_low", "batch_done": "batch_done",
                 "circuit_open": "breaker_open", "low_balance": "balance_low"}


def _notify(event, **kw):
    """发一条旁路通知。返回 True（sent/queued）或 False，永不抛。"""
    try:
        import notify as _nt
        name = _NOTIFY_EVENT.get(event, event)
        fn = getattr(_nt, name, None) if name in _NOTIFY_EVENT.values() else None
        result = fn(**kw) if callable(fn) else _nt.notify(name, **kw)
        if isinstance(result, bool):
            return result
        return result in ("sent", "queued")
    except Exception:
        return False


def _notify_pool_exhausted(remain=0):
    """本地题库这条来源整体不可用时报警：后续全部走模型兜底，成本与准确率都会变。"""
    return _notify("pool_exhausted", pool_name="本地题库尺子", remain=remain)


def _stems_from_items(items):
    """题干归一化 → 出现次数。干净装机没有 jsonl，但 bank_ruler.json 里有题干，
    于是"查不到 / 选项集不同"这两类写入日志在装好的机器上也能分得清。"""
    idx = {}
    for it in items:
        try:
            s = _bank_stem_norm(it.get("stem"))
        except Exception:
            s = ""
        if s:
            idx[s] = idx.get(s, 0) + 1
    return idx


def _bank_map_from_items(items):
    """bank_ruler.json / jsonl 的条目 → {指纹: 正确答案内容}。
    opts 已按原键排序、answer 已对齐到该顺序，这里只做内容拼接。"""
    m = {}
    for it in items:
        try:
            st = it.get("stem")
            co = [_bank_opt_clean(o) for o in (it.get("opts") or [])]
            an = str(it.get("answer") or "").strip().upper()
            idx = sorted({ord(c) - 65 for c in an if "A" <= c <= "Z"})
            if not st or not co or not idx or any(i >= len(co) for i in idx):
                continue
            m[_bank_ruler_key(st, co)] = "|".join(sorted(co[i] for i in idx))
        except Exception:
            continue
    return m


def _bank_ruler_load():
    """装载尺子索引。返回条目数；0 表示未找到/不可用。

    装载顺序（2026-12-15 起）：
      1) 包内 bank_ruler.json —— 随包发行，干净装机也有题库能力（stem/opts/answer，约 270KB）
      2) tikuAdapter 生成物 —— 题库目录里同格式的 bank_ruler.json，或历史指纹尺子 _尺子.json
      3) 学科题库 jsonl —— 只在开发机存在
    三者都没有 → 尺子空：题库不命中、题库来源写入降级为待复核，行为与没这功能一致。
    任何一步失败只打一行日志，绝不影响启动。
    """
    if answer_memory is None:
        return 0
    # 1) 包内 bank_ruler.json
    pkg = os.path.join(BASE, "bank_ruler.json")
    why = ""                      # 主尺子没能用上的原因，回退日志里带出来
    if os.path.isfile(pkg):
        t0 = time.time()
        try:
            with open(pkg, "r", encoding="utf-8") as f:
                d = json.load(f)
            items = d.get("items") or []
            m = _bank_map_from_items(items)
            if m:
                _BANK_RULER["map"] = m
                _BANK_RULER["src"] = pkg + " (v%s / %d 条)" % (d.get("v", "?"), d.get("n", len(items)))
                _RULER_STEMS["map"] = _stems_from_items(items)
                answer_memory.set_bank_check(_bank_ruler_check)
                print("[尺子] 包内 bank_ruler.json 已装载 %d 条，用时 %d ms ← %s"
                      % (len(m), (time.time() - t0) * 1000, os.path.basename(pkg)))
                return len(m)
            why = "bank_ruler.json 里没有可用条目"
        except Exception as e:
            # 截断的 JSON / 权限问题都走这条：只报一句，继续找下一个来源
            why = "bank_ruler.json 读取失败（%s）" % type(e).__name__
            print("[尺子] %s，回退下一来源" % why)
    else:
        why = "包内没有 bank_ruler.json"
    # 2) tikuAdapter 生成物：装了免费题库的机器会有同格式产物；再退历史指纹尺子
    for gen in (os.path.join(BASE, "..", "题库", "tikuAdapter", "bank_ruler.json"),
                os.path.join(BASE, "_尺子.json")):
        if not os.path.isfile(gen):
            continue
        t0 = time.time()
        try:
            with open(gen, "r", encoding="utf-8") as f:
                d = json.load(f)
            if d.get("items"):
                m = _bank_map_from_items(d["items"])
            else:                       # 指纹尺子：{指纹: 答案内容}
                m = d.get("m") or {}
            if isinstance(m, dict) and m:
                _BANK_RULER["map"] = m
                _BANK_RULER["src"] = gen + " (v%s)" % d.get("v", "?")
                if d.get("items"):
                    _RULER_STEMS["map"] = _stems_from_items(d["items"])
                answer_memory.set_bank_check(_bank_ruler_check)
                bn = os.path.basename(gen)
                if bn == "_尺子.json":
                    # 固定格式，便于 grep：主尺子缺/坏时回退到指纹表
                    print("[尺子] 回退到 _尺子.json，%d 条（%s，用时 %d ms）"
                          % (len(m), why or "未使用主尺子", (time.time() - t0) * 1000))
                else:
                    print("[尺子] 回退到 %s，%d 条（%s，用时 %d ms）"
                          % (bn, len(m), why or "未使用主尺子", (time.time() - t0) * 1000))
                return len(m)
        except Exception as e:
            print("[尺子] %s 也读取失败，回退下一来源: %s" % (os.path.basename(gen), e))
    # 3) 完整题库（开发机才有）
    cands = [os.path.join(BASE, "_题库尺子.jsonl"),
             os.path.join(BASE, "..", "测试", "OCS大批量测试", "学科题库", "_全科_全部.jsonl"),
             os.path.join(BASE, "..", "..", "测试", "OCS大批量测试", "学科题库", "_全科_全部.jsonl")]
    for p in cands:
        if not os.path.isfile(p):
            continue
        m = {}
        try:
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except Exception:
                        continue
                    st, op = r.get("stem"), r.get("opts")
                    an = str(r.get("answer") or "").strip().upper()
                    if not st or not op or not an:
                        continue
                    # 题库里 opts 有两种形态：英语是 list，其余是 {"A": "...", ...} 的 dict
                    if isinstance(op, dict):
                        lk = sorted(str(k).strip().upper() for k in op.keys())
                        byk = {str(k).strip().upper(): _bank_opt_clean(op[k]) for k in op.keys()}
                        co = [byk[k] for k in lk if k in byk]
                        idx = [lk.index(c) for c in an if c in lk]
                    elif isinstance(op, list):
                        co = [_bank_opt_clean(o) for o in op]
                        idx = sorted({ord(c) - 65 for c in an if "A" <= c <= "Z"})
                        if any(i >= len(op) for i in idx):
                            continue
                    else:
                        continue
                    if not co or not idx:
                        continue
                    m[_bank_ruler_key(st, co)] = "|".join(sorted(co[i] for i in idx))
        except Exception as e:
            print("[尺子] 读取失败，跳过:", p, e)
            continue
        if m:
            _BANK_RULER["map"] = m
            _BANK_RULER["src"] = p
            answer_memory.set_bank_check(_bank_ruler_check)
            print("[尺子] 题库已装载 %d 条 ← %s" % (len(m), p))
            return len(m)
    print("[尺子] 未找到题库文件，转正校验关闭（答题不受影响）")
    _notify_pool_exhausted(0)
    return 0


try:
    _bank_ruler_load()
except Exception as _e:
    print("[尺子] 装载异常(忽略):", _e)


def _notify_balance_if_low():
    """启动时做一次余额阈值检查，**只在"正常 → 低于阈值"这个跨越上发一次**。

    为什么要有状态文件：余额快照在低位会持续几天，光靠进程内的 10 分钟去重，
    每重启一次就发一封，实际上变成了"启动即刷屏"。这里把"已经提醒过"落盘到
    notify_state.json（.gitignore 忽略），只有跨越才发；余额回到阈值以上就重置。
    状态文件读坏了就当没提醒过——宁可多发一封，也不要因为一个坏 JSON 永远不报警。
    """
    try:
        p = os.path.join(BASE, "zhipu_balance.txt")
        if not os.path.isfile(p):
            return False
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            first = (f.readline() or "").strip()
        money = float(re.sub(r"[^0-9.]", "", first) or 0)
        import notify as _nt
        cfg = _nt.load_config()
        thr = float(cfg.get("balance_threshold") or _nt.DEFAULT_BALANCE)
        # 记下"这次提醒是针对哪份配置发的"：如果用户后来改了 url/阈值（最常见是修好了
        # 那个填错的地址），指纹变了就当没提醒过、重新发一次——否则修好配置的人会以为还是坏的。
        url = ""
        try:
            url = _nt._resolve_url(None, cfg) or ""
        except Exception:
            url = (cfg.get("url") or "")
        cfg_fp = hashlib.sha1(("%s|%s" % (url, thr)).encode("utf-8")).hexdigest()[:12]
        st = _load_notify_state()
        if money >= thr:
            # 已恢复：清掉标记，下次再跌破才算新的跨越
            if st.get("balance_low"):
                _save_notify_state({"balance_low": False, "balance": money,
                                    "cfg_fp": cfg_fp, "ts": _now_str()})
                print("[通知] 余额回到阈值以上（%s ≥ %s 元），提醒状态已重置" % (money, thr))
            return False
        if st.get("balance_low"):
            if st.get("cfg_fp") and st.get("cfg_fp") != cfg_fp:
                print("[通知] 余额仍低于阈值，但通知配置变了，重新提醒一次")
            else:
                print("[通知] 余额 %s 元仍低于阈值 %s 元，上次已提醒过，本次不重发" % (money, thr))
                return False
        print("[通知] 余额 %s 元跌破阈值 %s 元，发一封提醒" % (money, thr))
        ok = _notify("balance_low", balance=money, threshold=thr)
        # 只有真的排上队才记状态：配置还没填好时不记，
        # 否则填好配置后要等到下一次跨越才提醒，中间一直静默。
        if ok:
            _save_notify_state({"balance_low": True, "balance": money,
                                "threshold": thr, "cfg_fp": cfg_fp, "ts": _now_str()})
        return ok
    except Exception:
        return False
    return False


def _now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")


NOTIFY_STATE = os.path.join(BASE, "notify_state.json")


def _load_notify_state():
    """读通知状态；缺失/坏掉一律返回 {}（= 没提醒过），绝不抛。"""
    try:
        with open(NOTIFY_STATE, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        print("[通知] 状态文件读取失败，按未提醒处理:", e)
        return {}


def _save_notify_state(d):
    """原子写（临时文件 + os.replace），失败只打一行，不影响启动。"""
    try:
        tmp = NOTIFY_STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, sort_keys=True)
        os.replace(tmp, NOTIFY_STATE)
        return True
    except Exception as e:
        print("[通知] 状态文件写入失败(忽略):", e)
        return False


try:
    _notify_balance_if_low()
except Exception:
    pass

ZHIPU_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
YANXI_URL = "https://tk.enncy.cn/query"
TIKU_URL = "http://localhost:8060/adapter-service/search"
# 只查免费且无需 token 的源：icodef、buguake（不挂科）。
# 付费源（万能/题库海/爱点/言溪/柠檬）没有 token 也会照样发起连接，纯浪费，
# 且每次请求会留下 5 条对外连接（限定为这 2 个免费源后降到 2 条/次），
# 能显著缓解 tikuAdapter 长时间运行后的假死。可用环境变量覆盖，留空=回到默认全部源。
TIKU_SOURCES = os.environ.get("OCS_TIKU_SOURCES", "icodef,buguake")
# 题库正常 0.2~3 秒返回；高并发下个别源（如 icodef 1 并发限流）会让 tikuAdapter 内部
# 重试积压，超时设短一点，题库一慢就快速回落模型，避免单题被拖到一分钟
TIKU_TIMEOUT = 8
# 连续超时熔断：tikuAdapter 长时间运行后可能假死（请求只进不出、全部拖到超时）。
# 熔断器与时间预算已迁移到 resilience 模块（2026-12-04），本文件直接使用导入的同名对象。
# 端口/日志可用环境变量覆盖：日常默认 8765 + relay_*.log；测试实例用独立端口和独立日志，互不污染
PORT = int(os.environ.get("OCS_PORT", "8765"))
# 绑定地址（#285）：默认仍是回环，不带 --host 时行为与历史逐项一致。
# 只接 IPv4 字面量，不做域名解析、不引入 dual-stack —— 面板和 OCS 端都按 IPv4 连。
BIND_HOST = "127.0.0.1"

# 控制接口 token：/shutdown 等只认带 X-OCS-Token 的 POST；写在包内（*.token 已忽略），
# 供安装向导/停止脚本读取；也可用 OCS_RELAY_TOKEN 显式覆盖。答题接口不要求 token。
CONTROL_TOKEN_PATH = os.path.join(BASE, ".relay.token")
CONTROL_TOKEN = os.environ.get("OCS_RELAY_TOKEN", "").strip()
# CORS 显式白名单（逗号分隔）可追加到默认的本机/扩展来源；默认不发通配 *。
EXTRA_CORS_ORIGINS = tuple(
    o.strip().rstrip("/") for o in os.environ.get("OCS_RELAY_CORS_ORIGINS", "").split(",") if o.strip()
)
# 浏览器扩展来源先按显式 ID 白名单放行；默认空列表=拒绝所有扩展来源。
# 过渡开关 OCS_RELAY_ALLOW_ALL_EXT=1 才恢复历史上的 blanket 放行（启动横幅与审计会标记）。
RELAY_EXT_IDS_ENV = "OCS_RELAY_EXT_IDS"
RELAY_ALLOW_ALL_EXT_ENV = "OCS_RELAY_ALLOW_ALL_EXT"
_EXT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")


def _extension_origin_id(origin):
    """返回扩展 Origin 的 ID（chrome-extension://<id>/ 的 id），非扩展或畸形返回 None。"""
    if not origin:
        return None
    try:
        u = urlsplit(origin)
    except ValueError:
        return None
    if (u.scheme or "").lower() not in ("chrome-extension", "moz-extension"):
        return None
    if u.username or u.password or u.port is not None:
        return None
    if u.path not in ("", "/") or u.query or u.fragment:
        return None
    eid = (u.hostname or "").lower()
    if not eid or not _EXT_ID_RE.match(eid):
        return None
    return eid


def _extension_allow_all():
    return os.environ.get(RELAY_ALLOW_ALL_EXT_ENV, "").strip() == "1"


def _extension_ids():
    """解析 OCS_RELAY_EXT_IDS；空项/脏项跳过，不阻断启动。"""
    out = set()
    for item in os.environ.get(RELAY_EXT_IDS_ENV, "").split(","):
        value = item.strip().lower()
        if value and _EXT_ID_RE.match(value):
            out.add(value)
    return out


def _origin_class(origin):
    """鉴权审计用来源分类：none/loopback/extension/other/allowlist。"""
    if not origin:
        return "none"
    if origin in EXTRA_CORS_ORIGINS:
        return "allowlist"
    if _extension_origin_id(origin) is not None:
        return "extension"
    try:
        u = urlsplit(origin)
    except ValueError:
        return "other"
    if u.scheme != "http" or u.path not in ("", "/"):
        return "other"
    host = (u.hostname or "").lower()
    if host == "localhost":
        host = "127.0.0.1"
    return "loopback" if host in ("127.0.0.1", "::1") else "other"


def _origin_allowed(origin):
    """浏览器 Origin 白名单：无 Origin/本机回环/显式扩展 ID 白名单；默认不放行扩展。"""
    if not origin:
        return True
    if origin in EXTRA_CORS_ORIGINS:
        return True
    if _extension_origin_id(origin) is not None:
        if _extension_allow_all():
            return True
        return _extension_origin_id(origin) in _extension_ids()
    try:
        u = urlsplit(origin)
    except ValueError:
        return False
    if u.scheme != "http" or u.path not in ("", "/"):
        return False
    host = (u.hostname or "").lower()
    if host == "localhost":
        host = "127.0.0.1"
    # 保留历史上对任意本机端口的兼容（既有 CORS 测试/本地页面依赖此口径）。
    return host in ("127.0.0.1", "::1")


def _init_control_token():
    """启动时生成/复用 token 并原子落盘；返回 token。"""
    global CONTROL_TOKEN
    if not CONTROL_TOKEN:
        CONTROL_TOKEN = secrets.token_urlsafe(32)
    try:
        tmp = CONTROL_TOKEN_PATH + ".%d.%s.tmp" % (os.getpid(), secrets.token_hex(3))
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(CONTROL_TOKEN)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CONTROL_TOKEN_PATH)
    except Exception as e:
        print("[警告] 控制 token 文件写入失败（关闭接口仍可用，但向导/停止脚本可能无法优雅停止）：", e)
    return CONTROL_TOKEN


def _token_ok(header_value):
    tok = CONTROL_TOKEN or ""
    return bool(tok) and bool(header_value) and hmac.compare_digest(str(header_value), tok)


def _is_loopback(host):
    return host.startswith("127.") or host == "::1"


def _internal_client_ok(host):
    """内部命令只接受本机回环客户端（含 IPv4-mapped IPv6）。"""
    return str(host or "") in ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def _host_allowed(host_header):
    """Host 头必须指向本机回环；含任何空白/凭证/路径/非回环主机一律拒绝。"""
    if not host_header:
        return False
    raw = str(host_header)
    if not raw or raw != raw.strip() or any(ch.isspace() for ch in raw):
        return False
    value = raw
    try:
        u = urlsplit("//" + value)
        if u.username or u.password or u.path not in ("", "/"):
            return False
        host = (u.hostname or "").lower()
        if host == "localhost":
            host = "127.0.0.1"
        if host not in ("127.0.0.1", "::1"):
            return False
        u.port  # 触发端口解析校验
        return True
    except ValueError:
        return False


def _check_ipv4(text):
    """--host 只收 IPv4 字面量，且只允许回环地址（#285 已定不对局域网开放）。

    非回环绑定等于把无鉴权答题入口暴露给同网段设备，直接启动失败比事后靠防火墙兜底更稳。
    """
    parts = str(text).split(".")
    if len(parts) != 4 or not all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
        raise SystemExit("--host 只接受 IPv4 字面地址（如 127.0.0.1），收到：%r" % (text,))
    if not _is_loopback(str(text)):
        raise SystemExit("--host 只允许回环地址（127.0.0.1）；非回环绑定已关闭，收到：%r" % (text,))
    return str(text)


def _lan_ips(bind):
    """本机可用 IPv4：绑 0.0.0.0 时列全，绑具体网卡 IP 时只报它自己。"""
    if not bind.startswith("0.0.0.0"):
        return [bind]
    ips = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not _is_loopback(ip):
                ips.append(ip)
    except Exception:
        pass
    if not ips:
        # 某些 Windows 主机名解析不到网卡地址，用 UDP connect 拿主网卡出口 IP。
        # connect 只建路由表项、不发包，所以离线也不会卡。
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("8.8.8.8", 53))
                ips = [s.getsockname()[0]]
            finally:
                s.close()
        except Exception:
            pass
    return ips
_LOG_PREFIX = os.environ.get("OCS_LOG_PREFIX", "relay")
WRONGBOOK_CMD_LOG = os.path.join(BASE, _LOG_PREFIX + "_wrongbook_cmd.log")
_WB_CMD_LOCK = threading.Lock()
_WB_CMD_LOG_LOCK = threading.Lock()
_WB_CMD_STATS = {"total": 0, "failed": 0,
                 "last_failed_at": None, "last_failed_kind": None}
_INTERNAL_WRONGBOOK_ACTIONS = ("fix", "dismiss", "restart", "undo", "grade", "review", "remove")

DEBUG_LOG = os.path.join(BASE, _LOG_PREFIX + "_debug.log")
DEBUG_LOG_MAX = int(os.environ.get("OCS_DEBUG_MAX", str(2 * 1024 * 1024)))  # 调试日志单文件上限默认 2MB，超了滚成 .1，只留最近一份，避免无限长
MAX_CONCURRENCY = 8  # 同时处理的题目上限；再多就排队，避免一拥而上触发免费模型限流
DECIDE_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENCY)
AUDIT_LOG = os.path.join(BASE, _LOG_PREFIX + "_audit.log")
AUDIT_LOG_MAX = int(os.environ.get("OCS_AUDIT_MAX", str(1024 * 1024)))   # 审计日志单文件上限默认 1MB


def _env_int(name, default):
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


SECURITY_LOG = os.path.join(BASE, _LOG_PREFIX + "_security.log")
SECURITY_LOG_MAX = max(1024, _env_int("OCS_SECURITY_MAX", AUDIT_LOG_MAX))
AUTH_FAIL_WINDOW = max(1, _env_int("OCS_AUTH_FAIL_WINDOW", 60))
AUTH_FAIL_LIMIT = max(1, _env_int("OCS_AUTH_FAIL_LIMIT", 10))
_SECURITY_LOCK = threading.Lock()
_AUTH_LIMITERS_LOCK = threading.Lock()


class _AuthLimiter:
    """单服务内存限频器：同一 IP 在窗口内鉴权失败达到阈值后暂时拒绝。"""

    def __init__(self, window, limit):
        self.window = float(window)
        self.limit = int(limit)
        self._lock = threading.Lock()
        self._fails = {}

    def blocked(self, ip):
        now = time.monotonic()
        key = str(ip or "")
        with self._lock:
            q = self._fails.get(key)
            if not q:
                return False
            cutoff = now - self.window
            q[:] = [t for t in q if t > cutoff]
            if not q:
                self._fails.pop(key, None)
                return False
            return len(q) >= self.limit

    def fail(self, ip):
        now = time.monotonic()
        key = str(ip or "")
        with self._lock:
            q = self._fails.setdefault(key, [])
            q[:] = [t for t in q if t > now - self.window]
            q.append(now)
            if len(self._fails) > 1024:
                cutoff = now - self.window
                for k in list(self._fails):
                    if not self._fails[k] or self._fails[k][-1] <= cutoff:
                        self._fails.pop(k, None)


def _auth_limiter(server):
    limiter = getattr(server, "_ocs_auth_limiter", None)
    if limiter is None:
        with _AUTH_LIMITERS_LOCK:
            limiter = getattr(server, "_ocs_auth_limiter", None)
            if limiter is None:
                limiter = _AuthLimiter(AUTH_FAIL_WINDOW, AUTH_FAIL_LIMIT)
                try:
                    setattr(server, "_ocs_auth_limiter", limiter)
                except Exception:
                    pass
    return limiter


AUDIT_EVERY = 20              # 守卫每命中 20 次，后台抽查 1 次题库答案做对照
_audit_q = queue.Queue(maxsize=100)
_AUDIT_STOP = object()
_MEMV_STOP = object()
_AUDIT_THREAD = None
_MEMV_THREAD = None
_audit_seq = itertools.count()
_audit_lock = threading.Lock()
audit_stats = {"hit": 0, "sampled": 0, "diff": 0, "queued": 0, "dropped": 0}
# 记忆交叉验证：模型答案落"待复核"草稿后，后台用打乱选项顺序的免费 Flash 再答一次。
# 两次指向同一个选项内容 → 转正（下次秒回）；指向不同内容 → 冻结待人工。
# 关键：验的是"这一次"，不依赖这道题以后还会不会再出现。
_memv_q = queue.Queue(maxsize=200)
_memv_lock = threading.Lock()
_memv_stats = {"queued": 0, "pass": 0, "fail": 0, "skip": 0, "dropped": 0}
_QUEUE_WARN_SEC = float(os.environ.get("OCS_QUEUE_WARN_SEC", "60") or 60)
_queue_warn_last = {}


def _queue_drop_notice(name, size):
    """队列满丢弃时的限频告警：默认同一队列每 60 秒最多打印一次。"""
    now = time.time()
    if now - _queue_warn_last.get(name, 0.0) < _QUEUE_WARN_SEC:
        return
    _queue_warn_last[name] = now
    print("[队列] %s 队列已满（上限 %d），开始丢弃任务；请检查下游服务速度" % (name, size),
          flush=True)


def _notify_queue_snapshot():
    """通知队列的只读快照；notify 是可选模块，缺失时返回空骨架并留一条日志。"""
    try:
        import notify as _nt
        st = _nt.stats() or {}
        keys = ("sent", "failed", "skipped", "deduped", "queued", "dropped")
        return {
            "depth": int(st.get("queue_depth", 0) or 0),
            "maxsize": int(st.get("queue_max", 0) or 0),
            "stats": {k: st.get(k, 0) for k in keys},
        }
    except Exception as e:
        try:
            debug_dump("队列 notify 快照不可用: %s: %s" % (type(e).__name__, e))
        except Exception:
            pass
        return {"depth": 0, "maxsize": 0, "stats": {}}


def queue_snapshot():
    """暴露后台队列深度/上限/丢弃计数，供 /status 与排障脚本查询。"""
    with _audit_lock:
        a = dict(audit_stats)
    with _memv_lock:
        m = dict(_memv_stats)
    return {
        "audit": {"depth": _audit_q.qsize(), "maxsize": _audit_q.maxsize, "stats": a},
        "memv": {"depth": _memv_q.qsize(), "maxsize": _memv_q.maxsize, "stats": m},
        "notify": _notify_queue_snapshot(),
    }


def wrongbook_cmd_snapshot():
    """内部错题本命令的累计计数（供 /status 查询）。"""
    with _WB_CMD_LOCK:
        return dict(_WB_CMD_STATS)


def _wrongbook_cmd_note(failed=False, kind=""):
    with _WB_CMD_LOCK:
        _WB_CMD_STATS["total"] += 1
        if failed:
            _WB_CMD_STATS["failed"] += 1
            _WB_CMD_STATS["last_failed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _WB_CMD_STATS["last_failed_kind"] = str(kind or "error")[:40]


def _wrongbook_cmd_log(action, ok, started, err_kind=""):
    """只记动作/结果/耗时/错误类别，不记录题干、答案或笔记正文。"""
    try:
        record = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "src": "relay",
            "action": str(action)[:32],
            "result": "ok" if ok else "error",
            "ok": bool(ok),
            "ms": round((time.perf_counter() - started) * 1000.0, 1),
            "error": str(err_kind or ("ok" if ok else "error"))[:40],
        }
        line = json.dumps(record, ensure_ascii=False)
        with _WB_CMD_LOG_LOCK:
            with open(WRONGBOOK_CMD_LOG, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:
        pass


def _wrongbook_internal_result(action, payload):
    """内部命令到 WrongBook 既有方法的协议转换；不改变任何业务判定。"""
    key, wrote, ok, err = None, False, False, None
    if wrongbook is None:
        err = "错题本模块未加载"
    else:
        try:
            book = wrongbook.WrongBook()
            fid = payload.get("id")
            if action == "undo":
                r = book.undo_last()
                ok, err = bool(r.get("ok")), r.get("error")
            elif not fid:
                err = "缺少 id"
            elif action == "fix":
                r = book.fix(fid, payload.get("answer"), ans_text=payload.get("ans_text"))
                ok, err, key = bool(r.get("ok")), r.get("error"), r.get("key")
                wrote = bool(r.get("memory_written"))
            elif action == "dismiss":
                ok = book.dismiss(fid, note=payload.get("note") or "") is not None
            elif action == "restart":
                ok = book.restart(fid) is not None
            elif action == "grade":
                ok = book.review(fid, bool(payload.get("success"))) is not None
            elif action == "review":
                ok = book.mark_reviewed(fid) is not None
            elif action == "remove":
                ok = bool(book.remove(fid))
        except Exception as e:
            ok, err = False, "%s: %s" % (type(e).__name__, str(e)[:120])
    return {"ok": ok, "error": err, "key": key, "memory_written": wrote}
# 交叉复验默认关闭：现在的策略是"等题目第二次出现"（用重复当筛子），
# 一次性题目不给它多花一次调用。真要开，设 OCS_MEM_CROSS=1。
MEM_CROSS = os.environ.get("OCS_MEM_CROSS", "0") == "1"
MAX_BODY = 1024 * 1024  # 请求体上限 1MB：真实题干远小于此，挡住超长怪题长时间占用
DRAIN_MAX = 32 * 1024 * 1024  # 超限请求最多再排空 32MB 残留数据（本地回环足够快），超过就快速断开

# 非严格加载：无凭证时模块仍可导入（供 CI / 单元测试），真正启动服务时在 __main__ 再严格校验
ZHIPU_KEY = load_zhipu_key(required=False)

def debug_dump(record):
    try:
        # 超过上限就把当前日志滚成 .1（覆盖旧的 .1），只保留最近一份，磁盘不会越用越多
        if os.path.exists(DEBUG_LOG) and os.path.getsize(DEBUG_LOG) > DEBUG_LOG_MAX:
            try:
                os.replace(DEBUG_LOG, DEBUG_LOG + ".1")
            except Exception:
                pass
        with open(DEBUG_LOG, "a", encoding="utf-8") as f:
            f.write("=" * 60 + "\n" + record + "\n")
    except Exception:
        pass

def norm(s):
    # 归一化用于答案比较：删除空白、常见标点和多空分隔符 #，统一大写
    for ch in [" ", "　", "，", "。", "\n", "\t", "#", "\r"]:
        s = s.replace(ch, "")
    return str(s).upper().strip()


def _rotate_write(path, maxsize, text):
    """带轮转的追加写：超过上限就滚成 .1，只留最近一份。"""
    try:
        if os.path.exists(path) and os.path.getsize(path) > maxsize:
            try:
                os.replace(path, path + ".1")
            except Exception:
                pass
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)
    except Exception:
        pass


def _audit_cmp_key(s, is_judge):
    s = str(s)
    if is_judge:
        return _normalize_judge(s) or norm(s)
    t = norm(s)
    m = re.match(r"^([A-H])", t)
    return m.group(1) if m else t


def _audit_verdict(answer, tiku_ans, is_judge):
    """一致 / 接近（格式差异，如 300 与 300米）/ 疑似不一致 / 无对照"""
    if not tiku_ans:
        return "无对照"
    a = _audit_cmp_key(answer, is_judge)
    b = _audit_cmp_key(tiku_ans, is_judge)
    if a == b:
        return "一致"
    if len(a) >= 2 and len(b) >= 2 and (a in b or b in a):
        return "接近(格式差异)"
    return "疑似不一致"


def audit_hit(content, answer, source, tiku_only=False):
    """守卫命中后抽样审计：只把样本丢进队列由后台线程查题库，绝不阻塞答题。
    tiku_only=True 用于"本地记忆"命中：只拿题库当尺子（题库没这题就跳过），
    不再额外调模型——记忆答案本来就是模型给的，再问一遍同源模型没有意义。"""
    try:
        with _audit_lock:
            audit_stats["hit"] += 1
            n = next(_audit_seq)
        every = 200 if tiku_only else AUDIT_EVERY   # 记忆命中量大，抽稀一点，别把题库服务打满
        if n % every != 0:
            return
        try:
            _audit_q.put_nowait((content, str(answer), source, bool(tiku_only)))
        except queue.Full:
            with _audit_lock:
                audit_stats["dropped"] += 1
            _queue_drop_notice("audit", _audit_q.maxsize)
            return
        with _audit_lock:
            audit_stats["sampled"] += 1
            audit_stats["queued"] += 1
    except Exception:
        pass


def _audit_worker():
    while True:
        try:
            item = _audit_q.get()
            if item is _AUDIT_STOP:
                return
            content, answer, source, tiku_only = item
            tiku_ans = ""
            ref = "题库"
            try:
                tiku_ans = call_tiku_adapter(content) or ""
            except Exception:
                tiku_ans = ""
            if not tiku_ans:
                if tiku_only:
                    continue          # 记忆条目只认题库这把尺子；题库没有就不评，别乱下结论
                # 题库没有原题时（算术题基本都是这种），让一个免费模型独立算一遍当对照，
                # 免得审计永远停在"无对照"、什么信息也不产出
                ref = "模型(免费Flash，非题库)"
                try:
                    _ap = ("你是严谨的答题助手。请直接作答，只输出最终答案，不要解释，不要加单位说明。\n"
                           + content)
                    tiku_ans = call_zhipu(MODEL_F, _ap, timeout=40, retries=1) or ""
                except Exception:
                    tiku_ans = ""
            is_judge = "【判断题】" in content
            verdict = _audit_verdict(answer, tiku_ans, is_judge)
            if verdict.startswith("疑似"):
                with _audit_lock:
                    audit_stats["diff"] += 1
                # 错题本：对照发现疑似答错，收录进待裁决队列
                try:
                    WRONG_BOOK.add(content, given=answer,
                                   reason="疑似答错", source=source)
                except Exception:
                    pass
            record = ("[审计] %s 来源=%s 结论=%s\n题目:\n%s\n本系统答案: %s\n对照答案(%s): %s\n"
                      % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                         source, verdict, content, answer, ref, tiku_ans or "(无)"))
            _rotate_write(AUDIT_LOG, AUDIT_LOG_MAX, "=" * 60 + "\n" + record)
        except Exception:
            pass


def _letters_to_text(letter, opts):
    """字母答案 → "选项内容按字母序用 | 拼接"，与 answer_memory 里 ans_text 的格式对齐。"""
    s = str(letter or "").upper()
    idxs = sorted({ord(c) - 65 for c in s if "A" <= c <= "H"})
    if not idxs or any(i >= len(opts) for i in idxs):
        return None
    if answer_memory is None:
        return None
    return "|".join(answer_memory.clean_text(opts[i]) for i in idxs)


def _norm_truefalse(s):
    t = answer_memory.clean_text(s) if answer_memory else str(s).strip()
    if t in ("对", "正确", "是", "TRUE", "T", "√"):
        return "对"
    if t in ("错", "错误", "否", "FALSE", "F", "×", "X"):
        return "错"
    return t


def _schedule_mem_verify(key, stem, opts, answer, qtype_hint):
    """把新写的草稿丢进后台队列，立刻独立复验一次；队列满就放弃（绝不阻塞答题）。"""
    try:
        _memv_q.put_nowait((key, stem, list(opts or []), str(answer), str(qtype_hint or "")))
    except queue.Full:
        with _memv_lock:
            _memv_stats["dropped"] += 1
        _queue_drop_notice("memv", _memv_q.maxsize)
        return
    except Exception:
        return
    with _memv_lock:
        _memv_stats["queued"] += 1


def _memv_worker():
    """交叉验证后台线程：打乱选项重问一次，答案内容对得上才放行。"""
    while True:
        try:
            item = _memv_q.get()
            if item is _MEMV_STOP:
                return
            key, stem, opts, answer, qhint = item
            if answer_memory is None:
                continue
            info = answer_memory.pending_info(key)
            if not info or info[0] != "待复核":
                continue                      # 已被别的路径转正/冻结，不重复劳动
            _v, ans_text, ans0, opts_j = info
            try:
                opts = json.loads(opts_j or "[]")
            except Exception:
                pass
            raw = ""
            got = None
            if len(opts) >= 2:
                shuffled = opts[:]
                random.shuffle(shuffled)
                if shuffled == opts:          # 极小概率打乱后原样，强制反序
                    shuffled = list(reversed(opts))
                multi = len(str(ans0).strip()) > 1
                txt = "【%s】\n%s\n%s" % (
                    "多选题" if multi else "单选题", stem,
                    "\n".join("%s. %s" % (chr(65 + i), o) for i, o in enumerate(shuffled)))
                raw = call_zhipu(MODEL_F,
                                 "你是严谨的答题助手。只输出最终答案字母，不要解释。\n" + txt,
                                 timeout=40, retries=1) or ""
                letter = _clean_choice(raw, valid="ABCDEFGH", options=shuffled)
                got = _letters_to_text(letter, shuffled)
                ok = bool(got) and got == str(ans_text)
            else:
                raw = call_zhipu(MODEL_F,
                                 "你是严谨的答题助手。只输出最终答案，不要解释。\n" + stem,
                                 timeout=40, retries=1) or ""
                is_tf = ("判断" in qhint) or ("【判断题】" in stem)
                if is_tf:
                    got = _norm_truefalse(raw)
                    ok = bool(str(raw).strip()) and got == _norm_truefalse(ans0)
                else:
                    got = answer_memory.clean_text(raw)
                    ok = bool(str(raw).strip()) and got == answer_memory.clean_text(ans0)
            if not str(raw).strip():
                _memv_stats["skip"] += 1      # 没拿到答案=验不了，草稿留着等下次，不算冲突
                continue
            if ok:
                if answer_memory.promote(key):
                    _memv_stats["pass"] += 1
                    print("[记忆] 交叉验证通过:", stem[:26])
            else:
                if answer_memory.freeze(key):
                    _memv_stats["fail"] += 1
                    print("[记忆] 交叉验证不一致，冻结待人工:", stem[:26],
                          "| 草稿=", str(ans_text or ans0)[:18], "| 复验=", str(got or raw)[:18])
        except Exception as e:
            print("[记忆] 交叉验证异常:", e)


# ---------- 优雅关闭 ----------
# 以前停止脚本直接 taskkill /F，进程被硬切：在飞请求断在半路，复核队列整队丢失，
# 端口有时要等 TIME_WAIT 才能重绑，看起来像"重启后没生效"。
# 现在所有关闭来源（/shutdown、Ctrl+C、SIGTERM、控制台关闭）都收口到 _request_shutdown。
_SERVER = None
_STOP = threading.Event()
_CLOSE_INFO = {"reason": None, "t0": None}


def _request_shutdown(reason="signal"):
    """置位并让 serve_forever 退出。必须在别的线程里调：shutdown() 会一直阻塞
    到 serve_forever 返回，在 serve_forever 自己的线程里调会死锁。"""
    if _STOP.is_set():
        return
    _CLOSE_INFO["reason"] = reason
    _CLOSE_INFO["t0"] = time.time()
    _STOP.set()
    print("[关闭] 收到 %s，停止接收新请求..." % reason, flush=True)
    srv = _SERVER
    if srv is not None:
        try:
            srv.shutdown()
        except Exception as e:
            print("[关闭] shutdown 异常:", e, flush=True)


def _on_signal(signum, frame):
    threading.Thread(target=_request_shutdown, args=("信号%d" % signum,), daemon=True).start()


def _stop_bg_workers(timeout=1.5):
    """给审计/复验队列排哨兵并有限等待；超时只记录，不能拖住退出。"""
    for name, q, thread, sentinel in (
            ("audit", _audit_q, _AUDIT_THREAD, _AUDIT_STOP),
            ("memv", _memv_q, _MEMV_THREAD, _MEMV_STOP)):
        if thread is None or not thread.is_alive():
            continue
        try:
            q.put_nowait(sentinel)
        except queue.Full:
            try:
                q.put(sentinel, timeout=0.1)
            except queue.Full:
                pass
        thread.join(timeout=timeout)
        if thread.is_alive():
            print("[关闭] %s 队列线程未在 %.1fs 内退出，剩余任务随进程退出丢弃" %
                  (name, timeout), flush=True)


def _final_flush():
    """serve_forever 已退出：给在飞请求一点收尾时间，停后台线程，打印摘要。
    记忆库是短连接且逐条 commit，这里不需要额外 flush。"""
    time.sleep(0.6)  # ThreadingHTTPServer 的请求线程是 daemon，主线程退出即硬断，先让它们收尾
    _stop_bg_workers()
    try:
        import notify as _notify
        _notify.shutdown(timeout=1.5)
    except Exception as e:
        print("[关闭] 通知 worker 收尾跳过:", e, flush=True)
    try:
        if answer_memory is not None:
            st = answer_memory.stats()
            print("[关闭] 记忆库：%d 条 / 累计命中 %d 次 / 待定 %d / 已下线 %d"
                  % (st.get("entries", 0), st.get("hits", 0),
                     st.get("pending", 0), st.get("retired", 0)), flush=True)
    except Exception as e:
        print("[关闭] 记忆库摘要跳过:", e, flush=True)
    print("[关闭] 已优雅退出，端口 %d 释放" % PORT, flush=True)


# 429 中仅“瞬时速率/访问量”类业务码可退避重试；欠费(1113)、使用上限、套餐权限类
# 重试不会恢复，快速失败让另一个模型兜底，避免无意义等待拖慢单题
RETRYABLE_RATE_CODES = {"1302", "1305"}

# 模型单次等待预算：默认 25 秒、1 次（不重试），避免 90s×3 把单题拖到分钟级。
# 双模型并发 + 早返回已让快模型先贡献答案；可用环境变量按网络情况回调。
MODEL_HTTP_TIMEOUT = float(os.environ.get("OCS_MODEL_TIMEOUT", "25") or 25)
MODEL_HTTP_RETRIES = max(1, int(os.environ.get("OCS_MODEL_RETRIES", "1") or 1))

def call_zhipu(model, content, timeout=None, retries=None):
    timeout = MODEL_HTTP_TIMEOUT if timeout is None else timeout
    retries = MODEL_HTTP_RETRIES if retries is None else retries
    # 本地模式：没有 Key 时直接放弃，让调用方按原有降级逻辑继续往下走，
    # 不发起注定 401 的请求，也不让后台线程因为空凭证报错。
    if not ZHIPU_KEY:
        return None
    # 低温度降低答案随机漂移，提升同一题多次作答的稳定性
    body = {"model": model, "temperature": 0.01,
            "messages": [{"role": "user", "content": content}]}
    last_err = None
    for attempt in range(retries):
        # 每道题有总时长预算：剩余时间不够就缩超时，用完就立刻放弃让上层兜底
        left = budget_left()
        if left is not None:
            if left <= 4:
                raise TimeoutError("单题时长预算已用尽，放弃模型")
            timeout = min(timeout, left)
        try:
            req = urllib.request.Request(
                ZHIPU_URL, data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": "Bearer " + ZHIPU_KEY},
                method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as r:
                res = json.loads(r.read().decode("utf-8"))
            out = res["choices"][0]["message"].get("content")
            if usage_stats is not None:
                try:
                    usage_stats.record_model(model, res.get("usage"))
                except Exception:
                    pass
            # null 或空内容不能变成字符串 "None"/空串，统一当失败处理，让上层走兜底
            if out is None or not str(out).strip():
                raise RuntimeError("模型返回空内容")
            return str(out).strip()
        except urllib.request.HTTPError as e:
            last_err = e
            # 5xx 服务端错误可退避重试；4xx 其他（如鉴权）不重试
            if 500 <= e.code < 600:
                wait = min(2 ** attempt, 8) + 0.5
                print("[模型] %s 收到 %d，%.1fs 后重试(%d/%d)"
                      % (model, e.code, wait, attempt + 1, retries))
                time.sleep(wait)
                continue
            if e.code == 429:
                # 解析业务码：仅瞬时速率/访问量(1302/1305)退避重试；
                # 欠费(1113)、资源包/使用上限、套餐权限类重试无效，快速失败让另一模型兜底
                biz = ""
                try:
                    biz = str(json.loads(e.read().decode("utf-8", "replace"))
                              .get("error", {}).get("code", ""))
                except Exception:
                    pass
                if biz and biz not in RETRYABLE_RATE_CODES:
                    print("[模型] %s 业务码 %s 非瞬时限流，不重试，快速回落另一模型"
                          % (model, biz))
                    raise
                wait = min(2 ** attempt, 8) + 0.5
                print("[模型] %s 收到 429(%s)，%.1fs 后重试(%d/%d)"
                      % (model, biz or "未知", wait, attempt + 1, retries))
                time.sleep(wait)
                continue
            raise
        except Exception as e:
            last_err = e
            # 超时/网络类错误也重试
            if attempt < retries - 1:
                wait = 1.5 * (attempt + 1)
                print("[模型] %s %s，%.1fs 后重试(%d/%d)"
                      % (model, type(e).__name__, wait, attempt + 1, retries))
                time.sleep(wait)
                continue
            raise
    raise last_err

def call_yanxi(content, qtype):
    token = read_yanxi_token()
    if not token:
        return None
    # 统一用 parse_question 拆题干/选项，避免把“这是【判断题】”“只输出 对 或 错”整段当题干
    title, options = parse_question(content)
    for mark in ["只输出", "确定就"]:
        if mark in title:
            title = title.split(mark)[0].strip()
    body = {
        "token": token, "title": title, "options": options, "type": qtype,
        "v": "2", "suggestion_title": "", "suggestion_options": "",
    }
    req = urllib.request.Request(
        YANXI_URL, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        res = json.loads(r.read().decode("utf-8"))
    # 请求成功就记一次：言溪按查询次数扣额度，查到查不到都算
    if usage_stats is not None:
        try:
            usage_stats.record_yanxi()
        except Exception:
            pass
    if res.get("code") == 1 and res.get("data"):
        ans = res["data"].get("answer")
        if not ans:
            return None
        letters = to_letters(ans, options, qtype)
        if letters:
            return letters
        return str(ans).strip()
    return None

def _tiku_type(content, has_opts):
    if "【单选题】" in content: return 0
    if "【多选题】" in content: return 1
    if "【判断题】" in content: return 3
    if "【问答题】" in content or "【简答题】" in content: return 4
    if "【填空题】" in content: return 2
    return 0 if has_opts else 2

def _split_marked_options(opts_str):
    """处理带 A./B、/C) 标记的选项，支持同行和跨行，按标记位置切分；不足两个返回 None。
    标记必须位于行首/空白之后，避免把 e.g. 或选项正文里的“维生素C.”误当新选项。"""
    marks = list(re.finditer(r"(?<!\S)([A-Ha-h])\s*[\.、\)）．](?![A-Za-z])\s*", opts_str))
    if len(marks) < 2:
        return None
    result = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(opts_str)
        text = opts_str[m.end():end].strip()
        if text:
            result.append((m.group(1).upper(), text))
    return result or None

_OPT_MARK_RE = re.compile(r"(?<!\S)([A-Ha-h])\s*(?:[\.\)）．]\s*|、(?![A-Ha-h]))")
_TAIL_CMD_RE = re.compile(r"(只输出|确定就)[\s\S]*$")

def _split_options_from_stem(q):
    """题干里已经拼着 A./B./C./D. 选项时，切出 (纯题干, 选项列表)。
    只认从 A 开始、字母连续的标记序列，且至少两个，避免把正文里的 “e.g.” 当成选项。"""
    marks = list(_OPT_MARK_RE.finditer(q))
    if len(marks) < 2:
        return q, []
    for i, m in enumerate(marks):
        if m.group(1).upper() != "A":
            continue
        seq = [m]
        for m2 in marks[i + 1:]:
            L = m2.group(1).upper()
            if L == chr(ord("A") + len(seq)):
                seq.append(m2)
            elif len(seq) >= 2:
                break
        if len(seq) < 2:
            continue
        opts = []
        for j, mm in enumerate(seq):
            end = seq[j + 1].start() if j + 1 < len(seq) else len(q)
            t = _TAIL_CMD_RE.sub("", q[mm.end():end]).strip()
            opts.append(t)
        if all(opts):
            return q[:m.start()].strip(), opts
    return q, []

def _validate_tiku(key, text, options):
    """校验题库答案，防止题库错位/超范围带偏；合法返回答案，不合法返回 None。"""
    valid_letters = [chr(ord("A") + i) for i in range(len(options))]
    # 只认 ASCII 字母，排除“答案：”里的中文，避免把 CJK 当选项字母
    letters = re.findall(r"[A-Za-z]", str(key).upper())
    letters = list(dict.fromkeys(letters))  # 去重，避免 "AA" 这类重复
    if letters:
        # 选择题：返回的每个字母都必须落在实际选项范围内
        if options and all(c in valid_letters for c in letters):
            return "".join(letters)
        if not options:
            return "".join(letters)  # 无选项无法按范围校验，维持原字母
    if text:
        if not options:
            return str(text).strip()  # 填空/问答，无选项直接用文字
        # 有选项时，文字答案能对应到某个选项才采纳，并转成该选项字母
        nt = norm(text)
        for i, opt in enumerate(options):
            no = norm(opt)
            if no == nt or (len(nt) >= 2 and nt in no):
                return valid_letters[i]
    return None

def _flatten_raw_answers(all_answer):
    """拍平 tikuAdapter 的 allAnswer（二维数组，元素也可能再嵌套），去掉“答案：”前缀。
    字符串整体处理，绝不逐字符迭代。"""
    out = []

    def walk(item):
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            for v in item.values():
                walk(v)
        elif isinstance(item, (list, tuple, set)):
            for v in item:
                walk(v)
        elif item is not None:
            out.append(str(item))

    walk(all_answer)
    cleaned = []
    for x in out:
        x = re.sub(r"^.*答案[：:]\s*", "", x).strip()
        if x:
            cleaned.append(x)
    return cleaned

def _match_one(nt, options):
    """归一化文本 nt 与选项匹配：先全局精确相等，无精确项再退回包含匹配。
    分两轮是为了避免短答案被排在前面的长选项用子串带偏（如 21x^2 误中 21x^2干扰）。"""
    for i, opt in enumerate(options):
        if norm(opt) == nt:
            return i
    for i, opt in enumerate(options):
        no = norm(opt)
        if not no:
            continue
        if len(nt) >= 2 and (nt in no or no in nt):
            return i
    return None

def _map_text_to_options(text, options):
    """把一段答案文字映射到选项索引列表，兼容多选多词：
    先识别纯字母答案（A / AC / A#C），再整体精确相等，再按 # 与空格拆分逐词匹配，最后整体包含匹配。"""
    raw = str(text).strip()
    # 0) 纯字母答案：tikuAdapter 的 allAnswer 元素可能直接是 "A"/"AC"/"A#C"
    # 必须有选项可校验，且每个字母都落在合法选项范围内；否则它可能是全字母的
    # 英文单词（如 Java/HTML），逐字符拆会把其中的 A 误当选项，改走文字匹配
    if options and re.fullmatch(r"[A-Za-z](?:[\s,，、;；/#]*[A-Za-z])*", raw):
        chars = re.findall(r"[A-Za-z]", raw.upper())
        if all(0 <= (ord(c) - ord("A")) < len(options) for c in chars):
            idxs = []
            for c in chars:
                i = ord(c) - ord("A")
                if i not in idxs:
                    idxs.append(i)
            if idxs:
                return idxs
    # 用已转成字符串的 raw，避免传入 None/数字等非字符串时 norm 崩溃
    nt = norm(raw)
    if not nt:
        return []
    # 1) 整体与某选项精确相等（如答案“北京”对应选项“北京”）
    for i, opt in enumerate(options):
        if norm(opt) == nt:
            return [i]
    # 2) 拆分：按 # 再按空格，逐词匹配（“自由 法治#富强 和谐” -> 自由、法治、富强、和谐）
    found = []
    for chunk in re.split(r"#", raw):
        for token in re.split(r"[ \u3000]+", chunk):
            tnt = norm(token)
            if not tnt:
                continue
            r = _match_one(tnt, options)
            if r is not None and r not in found:
                found.append(r)
    # 3) 拆分无果，再尝试整体包含匹配（句子型答案对应短选项）
    if not found:
        r = _match_one(nt, options)
        if r is not None:
            found.append(r)
    return found

def _map_text_to_option(text, options):
    """单值版：取首个映射到的选项索引，无则 None。"""
    res = _map_text_to_options(text, options)
    return res[0] if res else None

def _extract_options(content):
    """从题目内容解析出 (题干, 选项列表)，选项无字母前缀也能处理。"""
    q, opts_str = parse_question(content)
    marked = _split_marked_options(opts_str)
    # 标记切分在“点号后紧跟英文”（如 A.CPU）时会漏掉开头选项、整体错位；
    # 仅当标记字母构成从 A 开始的连续序列时才采纳，否则回退 parse_options
    if marked:
        letters = list(dict.fromkeys(L for L, _ in marked))
        if all(L == chr(ord("A") + i) for i, L in enumerate(letters)):
            return q, [t for _, t in marked]
    parsed = parse_options(opts_str)
    if parsed:
        return q, [t for _, t in parsed]
    if not opts_str:
        # 真实 OCS 单选题面把 A./B./C./D. 直接拼在“题目：”之后，没有“选项：”分段，
        # parse_question 会把整段（含选项）都当成题干。此处从题干里按行首标记切出选项，
        # 否则 options 恒为空：纯数值题无法把计算结果映射成选项字母，非法字母也拦不住。
        stem, found = _split_options_from_stem(q)
        if found:
            return stem, found
    # 真实 OCS 选项无字母前缀，按行拆分，去掉空行和结尾的“只输出…”指令
    options = []
    for ln in re.split(r"[\n\r]+", opts_str):
        s = ln.strip()
        if not s or s.startswith("只输出") or s.startswith("确定就"):
            continue
        options.append(s)
    return q, options

def _all_numeric_options(options):
    """选项全部是数值（整数/小数）时返回 True。这类题的数字通常是动态生成的，题库里
    几乎只有“相似题”、答案错位率高，而模型对数值比较/计算可靠，应跳过题库直接走模型。"""
    if not options:
        return False
    for o in options:
        s = str(o).strip().replace(",", "")
        if not re.fullmatch(r"[+-]?\d+(\.\d+)?", s):
            return False
    return True

def _normalize_judge(raw):
    """把判断题输出归一化成“对/错”，无法识别返回 None。"""
    s = str(raw).strip()
    if s in ("对", "正确", "√", "T", "TRUE", "A", "YES", "Y"):
        return "对"
    if s in ("错", "错误", "×", "F", "FALSE", "B", "NO", "N"):
        return "错"
    # 不确定/信息不足：先判 None，避免“无法确定是否正确”被“正确”带成“对”
    if re.search(r"无法确定|不能确定|无法判断|不能判断|不确定|信息不足|无法作答|不能作答", s):
        return None
    # “没错/不错/是的/准确/无误”是肯定，必须先于“错”判断
    if re.search(r"没错|不错|是的|准确|无误", s):
        return "对"
    # 啰嗦文本：明确否定/错误词优先（“不对/不正确/有误”归错）
    if re.search(r"错误|有误|不正确|不对|错的|错|×|false|\bno\b", s, re.I):
        return "错"
    if re.search(r"正确|对|√|true|\byes\b", s, re.I):
        return "对"
    return None

def _fetch_tiku_answer(q, options, ttype):
    """请求 tikuAdapter 一次，返回原始 answer dict；熔断中或任何异常返回 {}。"""
    if not tiku_breaker.allow():
        return {}
    try:
        body = json.dumps({"question": q, "options": options, "type": ttype},
                          ensure_ascii=False).encode("utf-8")
        url = TIKU_URL
        if TIKU_SOURCES:
            url = TIKU_URL + ("&" if "?" in TIKU_URL else "?") + "use=" + TIKU_SOURCES
        req = urllib.request.Request(url, data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=TIKU_TIMEOUT) as r:
            res = json.loads(r.read().decode("utf-8"))
        # 能拿到完整 HTTP 响应就说明 tikuAdapter 活着，没搜到题也重置连续失败计数
        tiku_breaker.record_success()
        ans = res.get("answer", {})
        return ans if isinstance(ans, dict) else {}
    except urllib.error.HTTPError as e:
        # 5xx 属服务端故障，计入熔断；4xx 是请求本身的问题（参数/鉴权），不记账
        if 500 <= e.code < 600:
            tiku_breaker.record_failure()
        print("[题库] 请求失败:", e)
        return {}
    except Exception as e:
        # 超时/连接拒绝/网络不可达：tikuAdapter 假死或未启动，计入连续失败
        tiku_breaker.record_failure()
        print("[题库] 请求失败:", e)
        return {}

_TIKU_META = threading.local()

def _stash_tiku_meta(ans):
    """把本次题库响应的多源情况记到线程本地，供日志标注“命中几个源、几个源答一致”。
    tikuAdapter 不返回源名，allAnswer 里每个元素是一个源的答案，空串表示该源没查到。"""
    try:
        flat = [str(x).strip() for x in _flatten_raw_answers(ans.get("allAnswer"))]
        ne = [x for x in flat if x]
        _TIKU_META.total = len(flat)
        _TIKU_META.hit = len(ne)
        _TIKU_META.agree = max(ne.count(t) for t in set(ne)) if ne else 0
    except Exception:
        _TIKU_META.total = 0

def _take_tiku_meta():
    total = getattr(_TIKU_META, "total", 0)
    meta = {"hit": getattr(_TIKU_META, "hit", 0), "total": total,
            "agree": getattr(_TIKU_META, "agree", 0)}
    _TIKU_META.total = _TIKU_META.hit = _TIKU_META.agree = 0
    return meta if total else None

def call_tiku_adapter(content):
    """先问本地 tikuAdapter（聚合多个免费题库），命中返回答案（字母或文字），没命中返回 None。
    多选聚合源单次响应不稳定，连调两次取并集，降低偶发漏选。"""
    q, options = _extract_options(content)
    ttype = _tiku_type(content, bool(options))
    is_multi = "【多选题】" in content
    ans = _fetch_tiku_answer(q, options, ttype)
    if not ans:
        return None
    # 多选：再请求一次，合并两次各源答案（并集），缓解单源波动导致的漏选
    if is_multi and options:
        ans2 = _fetch_tiku_answer(q, options, ttype)
        if ans2:
            merged = list(_flatten_raw_answers(ans.get("allAnswer")))
            for x in _flatten_raw_answers(ans2.get("allAnswer")):
                if x not in merged:
                    merged.append(x)
            ans = dict(ans)
            ans["allAnswer"] = merged
    _stash_tiku_meta(ans)
    # 真实 API 有 answerKey（字符串数组）与 answerKeyText 两种形态，优先前者非空
    key = str(ans.get("answerKeyText", "") or "").strip()
    if not key:
        ak = ans.get("answerKey")
        if isinstance(ak, (list, tuple)):
            key = "".join(str(x).strip() for x in ak if str(x).strip())
        elif ak:
            key = str(ak).strip()
    if not key:
        # answerIndex 是选项下标数组，仅在确实传了选项时有意义
        ai = ans.get("answerIndex")
        if isinstance(ai, (list, tuple)) and options:
            try:
                key = "".join(chr(ord("A") + int(i)) for i in ai if 0 <= int(i) < len(options))
            except (TypeError, ValueError):
                key = ""
    text = str(ans.get("answerText", "") or "").strip()
    checked = _validate_tiku(key, text, options)
    if checked is None and (key or text):
        print(f"[题库] 校验未通过 key={key!r} text={text!r} 选项数={len(options)}，转模型")
        return None

    # 增强防错：用各题库源真实答案 allAnswer 交叉核对，防止“题干相似但选项不同”时
    # tikuAdapter 把不在选项里的答案硬塞给某个选项（真实答案是鼠标、选项无鼠标却返回 A）。
    if options:
        raw_answers = _flatten_raw_answers(ans.get("allAnswer"))
        if raw_answers:
            # 按“每个题库源一条答案”计票：同一源里的多选连写只算该源一次
            raw_votes = {}
            for x in raw_answers:
                for i in _map_text_to_options(x, options):
                    raw_votes[i] = raw_votes.get(i, 0) + 1
            if not raw_votes:
                print(f"[题库] 各源答案 {raw_answers} 与当前选项全部对不上，判定错位，转模型")
                return None
            if is_multi:
                # 多选：收集所有命中的选项字母（按选项顺序），不再只取一个导致漏选
                letters = "".join(chr(ord("A") + i) for i in sorted(raw_votes))
                # 部分命中检测：若有题库源答案对不上当前任何选项，说明题库原题选项与当前
                # 不同（如题库答海豚、当前是鲸鱼），题库只覆盖部分选项，直接返回会漏选，
                # 转模型用常识对当前这组选项完整判断
                unmapped = [x for x in raw_answers if not _map_text_to_options(x, options)]
                if unmapped:
                    print(f"[题库] 多选部分命中 {letters}，但 {unmapped} 对不上当前选项，转模型补全")
                    return None
                # 多选题正确项至少 2 个；题库各源只映射到 1 个选项说明源覆盖不全（部分命中），
                # 不能当成完整答案，转模型用逐选项推理对当前这组选项完整补全
                if len(letters) < 2:
                    print(f"[题库] 多选仅命中 {letters} 单个选项，疑似部分命中，转模型补全")
                    return None
                print(f"[题库] 多选各源映射到 {letters}")
                return letters
            # 单选：各源答案多数投票；checked 与各源一致才采纳，否则改采原始多数
            raw_letters = "".join(chr(ord("A") + i) for i in sorted(raw_votes))
            raw_majority = chr(ord("A") + max(raw_votes, key=raw_votes.get))
            if checked is not None and checked in raw_letters:
                return checked[0]  # 单选答案唯一，多字母只取首个
            print(f"[题库] 返回 {checked} 与各源倾向 {raw_letters} 冲突，改采原始多数 {raw_majority}")
            return raw_majority
    # 无 allAnswer 兜底：有选项的单选只保留一个字母；无选项的文字答案（判断/填空/问答）原样返回，
    # 切勿对中文文字取 [0] 截断成第一个字
    if checked and not is_multi and options:
        return checked[0]
    return checked

def _tiku_distinct_texts(content):
    """返回本次题库命中里各源不同答案文字的集合（拍平 allAnswer，并纳入 answerText）。
    用于判断证据强度：集合只有一个元素说明仅单源命中、属弱证据，值得让模型复核。"""
    q, options = _extract_options(content)
    ttype = _tiku_type(content, bool(options))
    ans = _fetch_tiku_answer(q, options, ttype)
    if not ans:
        return set()
    texts = set(_flatten_raw_answers(ans.get("allAnswer")))
    if ans.get("answerText"):
        texts.add(str(ans.get("answerText")).strip())
    return {t for t in texts if t}

def _model_overrides_single_tiku(content, tiku_letter, options):
    """单源单选题库命中的模型复核：双模型独立作答，仅当两模型都收敛成同一个、且与题库不同的
    合法字母时返回该字母（模型两票一致反对单源题库，采纳模型）；其余情况返回 None，维持题库。"""
    valid = {chr(ord("A") + i) for i in range(len(options))}
    raw_x, raw_f = _pair_call(content)
    mx = _clean_choice(raw_x, valid, options)
    mf = _clean_choice(raw_f, valid, options)
    if not mx or not mf:
        return None
    mx, mf = str(mx)[0], str(mf)[0]
    if mx == mf and mx in valid and mx != str(tiku_letter).upper():
        return mx
    return None

MODEL_X = "glm-4-flashx-250414"
MODEL_F = "glm-4-flash-250414"

DOMAIN_HINTS = [
    (("水果",),
     "按日常饮食分类判断：黄瓜、番茄、西红柿、白菜、土豆、胡萝卜、南瓜、茄子、辣椒、"
     "芹菜、生菜属蔬菜，不算水果（即使植物学上它们是果实）；"
     "水果指香蕉、苹果、葡萄、西瓜、橙子、梨、桃、柠檬、柚子、猕猴桃、草莓、芒果、樱桃。"),
    (("存储设备", "存储器", "外存储器", "存储介质"),
     "计算机存储设备包括硬盘、固态硬盘、内存、U 盘、移动硬盘、光盘、软盘、SD 卡、"
     "存储卡、磁带；键盘、鼠标、显示器、打印机、扫描仪、摄像头、音箱属输入或输出设备，"
     "不是存储设备。U 盘是标准的外存储设备，必须算入。"),
    (("传统节日",),
     "我国的传统节日指春节、元宵节、清明节、端午节、中秋节、重阳节、除夕；"
     "圣诞节、感恩节、复活节、万圣节、情人节、愚人节是西方节日，不是我国传统节日。"),
    (("社会主义核心价值观", "人生观", "人生价值", "人生矛盾", "理想信念", "中国精神",
      "爱国主义", "民族精神", "时代精神", "中华传统美德", "中国传统道德", "中国革命道德",
      "社会主义道德", "为人民服务", "集体主义", "道德修养", "社会公德", "职业道德",
      "家庭美德", "法治思维"),
     "《思想道德与法治》教材口径：人生观核心是人生目的；积极进取的人生态度是认真、务实、乐观、进取；"
     "处理人生矛盾要树立得失观、苦乐观、顺逆观、生死观、荣辱观（幸福观不属于人生矛盾五观）；"
     "评价人生价值坚持能力与贡献尽力、物质贡献与精神贡献、完善自身与贡献社会相统一，没有“内在价值与外在价值统一”；"
     "中国精神以爱国主义为核心的民族精神和以改革创新为核心的时代精神构成；"
     "中华民族生命力、凝聚力、创造力的不竭源泉是民族精神；"
     "爱国主义是调节个人与祖国关系的道德要求、政治原则和法律规范，不包括“传统美德”；"
     "时代精神体现思想观念、价值取向、精神风貌、社会风尚；"
     "社会主义道德以服务人民为核心、集体主义为原则；为人民服务是先进性广泛性统一、经济基础和人际关系客观要求、市场经济健康发展要求；"
     "加强道德修养的正确方法是学思并重、省察克治、慎独自律、知行合一、积善成德，坐而论道错误；"
     "中国传统道德有两重性、有精华也有糟粕，中国传统美德本身是正面概念；"
     "对马克思主义的信仰、对社会主义和共产主义的信念是共产党人的政治灵魂、经受考验的精神支柱、新时代大学生的崇高理想信念，不是“历史使命”。"),
]

def _domain_hint(content):
    """题干命中特定知识类别时追加确定性事实，压掉模型的常识漂移。
    只补事实、不改问法；命中即追加，未命中返回空串。"""
    try:
        q, _ = parse_question(content)
    except Exception:
        q = str(content or "")
    qn = norm(q)
    parts = []
    for keys, hint in DOMAIN_HINTS:
        if any(k in qn for k in keys):
            parts.append(hint)
    return "\n".join(parts)

_STORE_WORDS = ("u盘", "usb", "移动硬盘", "固态硬盘", "硬盘", "光盘", "软盘",
                "存储卡", "sd卡", "内存", "闪存", "磁带", "磁盘", "rom", "缓存")
# 内部存储器/运算部件：题干问"外部存储器"时必须排除，既不能补进答案，也要从已有答案里删掉
_INNER_MEM = ("内存", "缓存", "ram", "rom", "寄存器", "cpu", "控制器", "运算器")

# 思政/心理课里的几条硬事实。只在题意和选项字面都对得上时出手，对不上就交模型。
_NEG_EMO = ("焦虑", "抑郁", "愤怒", "悲伤", "恐惧", "嫉妒", "自卑",
            "沮丧", "烦躁", "内疚", "羞愧", "痛苦", "不安")
_POS_EMO = ("喜悦", "平静", "快乐", "乐观", "自信", "满足", "幸福",
            "开心", "兴奋", "放松", "平和")
_NATIONAL = ("国旗", "国歌", "国徽", "首都")
_SPORT_INJURY = ("扭伤", "拉伤", "挫伤", "骨折", "擦伤", "脱臼", "脑震荡",
                 "肌肉痉挛", "关节损伤")


def _facts_pre(content):
    """确定性事实前置：只在"题意明确 + 选项字面命中"时给答案，其余返回 None。

    目前几条：
    1) 多选题问"国家象征"——国旗/国歌/国徽/首都，模型常漏"首都"；
    2) 多选题问"负面/消极情绪"——选项字面是负面情绪词，模型常漏"抑郁"这类；
    3) 填空题问"根本大法"——标准是完整法律名称"中华人民共和国宪法"，模型只答"宪法"；
    4) 多选题问"运动损伤"——按词表收全，模型常漏"骨折"；
    5) 判断题问篮球上场人数——除 5 之外一律"错"；
    6) 填空题"中国人民____军"（国防核心力量）——模型会把"人民"抄进空里，应填"解放"；
    7) 填空题问安静时心率——标准 70，模型常答 60，固定题干直接给 70。
    """
    try:
        ct = str(content)
        qn = norm(parse_question(content)[0])
        pairs = re.findall(r"(?m)^([A-Z])\s*[\.、:：]\s*(.+)$", ct)
        # 1) 国家象征
        if ("多选题" in ct and "国家象征" in qn and pairs
                and "不属于" not in qn and "不是" not in qn):
            hit = [L for L, t in pairs if any(k in norm(t) for k in _NATIONAL)]
            if len(hit) >= 2:
                return "".join(sorted(set(hit)))
        # 2) 负面情绪
        if ("多选题" in ct and ("负面情绪" in qn or "消极情绪" in qn) and pairs
                and "不属于" not in qn and "不是" not in qn):
            hit, pos_hit = [], 0
            for L, t in pairs:
                tn = norm(t)
                if any(k in tn for k in _NEG_EMO):
                    hit.append(L)
                elif any(k in tn for k in _POS_EMO):
                    pos_hit += 1
            # 至少两项负面、且确实存在非负面选项时才改写
            if len(hit) >= 2 and pos_hit >= 1:
                return "".join(sorted(set(hit)))
        # 3) 根本大法（只对填空题，选项题还要映射字母）
        if ("根本大法" in qn and "【单选题】" not in ct
                and "【多选题】" not in ct and "【判断题】" not in ct):
            return "中华人民共和国宪法"
        # 4) 运动损伤（多选）
        if ("多选题" in ct and "运动损伤" in qn and pairs
                and "不属于" not in qn and "不是" not in qn):
            hit = [L for L, t in pairs if any(k in norm(t) for k in _SPORT_INJURY)]
            if len(hit) >= 2 and len(hit) < len(pairs):
                return "".join(sorted(set(hit)))
        # 5) 篮球上场人数（判断）：篮球每队场上 5 人，题干数字不是 5 就是"错"
        if ("【判断题】" in ct and "篮球" in qn and "队员" in qn
                and ("在场" in qn or "上场" in qn)):
            m = re.search(r"(\d+)\s*名", qn)
            if m:
                return "对" if int(m.group(1)) == 5 else "错"
        # 6) 国防核心力量 = 中国人民解放军（题干已出现"中国人民"，空要填"解放"，
        #    模型常把"人民"再抄一遍）
        if ("【填空题】" in ct and "中国人民" in qn and "军" in qn
                and ("国防" in qn or "核心力量" in qn) and "解放军" not in qn):
            return "解放"
        # 7) 正常成年人安静时心率（填空）：标准 70，模型常答 60。
        #    60 虽落在医学正常范围 60-100 内，但与题库标准不符；严格限定"安静+每分钟+多少次"，
        #    不碰"心率范围/最大心率"等其他问法
        if ("【填空题】" in ct and "安静" in qn and "心率" in qn
                and "每分钟" in qn and "多少次" in qn and "范围" not in qn):
            return "70"
        return None
    except Exception:
        return None


# 单选确定性事实表：(题干必须全部包含的关键词, 正确选项必须包含的关键词)。
# 命中条件：题干含全部关键词，且恰好一个选项含目标词，才返回该字母；否则交模型，不硬猜。
#
# 2026-12-01：规则搬到 规则\单选事实.json，改配置即生效、不用重启、不用动主代码。
# 下面这份是"内置默认表"，只在配置文件缺失/损坏时兜底，正常情况下不参与判题。
# 两边内容必须一致，改规则时优先改 json；json 丢了这里也能撑住。
_SINGLE_FACT_DEFAULT = [
    (["动态分配", "内存"], "MALLOC"),
    (["核函数", "SVM"], "高维"),
    (["自注意力", "缩放"], "梯度消失"),
    (["PRICE"], "冰敷"),
    (["法律区别于道德"], "国家强制力"),
    (["P↔Q"], "Q→P"),
    (["OSI", "上层"], "提供服务"),
    (["慢启动"], "翻倍"),
    (["一切从实际出发"], "唯物主义一元论"),
    (["A*"], "可采纳"),
    (["RM"], "重复次数"),
    # 计组：中断源设中断屏蔽触发器，置 1/清 0 实现对"中断请求"的管理（题库 1453 题，答案 B）
    (["屏蔽触发器"], "中断请求"),
]
_SINGLE_FACT_TABLE = _SINGLE_FACT_DEFAULT


def _single_fact_letter(content, options):
    """数据驱动的单选事实前置：题干含全部关键词、唯一选项含目标词才出字母。

    规则表来自 规则\单选事实.json（改完保存即生效）；配置缺失或损坏时用内置默认表。
    """
    try:
        table = _SINGLE_FACT_DEFAULT
        if rules_config is not None:
            table = rules_config.single_fact_table(_SINGLE_FACT_DEFAULT)
        qn = norm(parse_question(content)[0])
        opt_n = [norm(str(o)) for o in options]
        for need_all, target in table:
            if all(k in qn for k in need_all):
                hits = [chr(65 + i) for i, on in enumerate(opt_n) if target in on]
                if len(hits) == 1:
                    return hits[0]
    except Exception:
        return None
    return None


def _storage_fix(ans, content):
    """存储设备类多选题的确定性补救：题干问“属于存储设备”，而某个选项字面就是
    存储介质（U 盘/硬盘/光盘…）却没出现在答案里，补进去。
    只在多选题、问“属于”、非“不属于/不是”时生效，其他情况原样返回。"""
    try:
        if "多选题" not in str(content):
            return ans
        q = parse_question(content)[0]
        qn = norm(q)
        if "存储" not in qn:
            return ans
        if ("不属于" in qn) or ("不是" in qn):
            return ans
        pairs = re.findall(r"(?m)^([A-Z])\s*[\.、:：]\s*(.+)$", str(content))
        if not pairs:
            return ans
        letters = [L for L, txt in pairs if any(w in norm(txt).lower() for w in _STORE_WORDS)]
        if not letters:
            return ans
        cur = re.sub(r"[^A-Z]", "", str(ans or "").upper())
        if not cur:
            return ans
        # "外部存储器"题里的内存/ROM/CPU 是内部件，模型常误选，补答案时也要剔除
        inner = []
        if ("外部" in qn) or ("外存" in qn) or ("外接" in qn):
            inner = [L for L, txt in pairs
                     if any(w in norm(txt).lower() for w in _INNER_MEM)]
        if inner:
            kept = "".join(c for c in cur if c not in inner)
            if kept and kept != cur:
                print("[存储补救] 外部题剔除内部件 %s" % "".join(inner))
                cur = kept
        add = [L for L in letters if L not in cur and L not in inner]
        if not add:
            return cur if inner else ans
        merged = "".join(sorted(set(cur + "".join(add))))
        print("[存储补救] 原=%s 补=%s 新=%s" % (cur, "".join(add), merged))
        return merged
    except Exception:
        return ans

_CN_FESTIVALS = ("春节", "元宵", "清明", "端午", "中秋", "重阳", "除夕", "腊八")
_WEST_FESTIVALS = ("圣诞节", "感恩节", "复活节", "万圣节", "情人节", "愚人节", "母亲节", "父亲节")

def _festival_fix(ans, content):
    """我国传统节日类：选项里出现纯中国节日名（春节/元宵/清明/端午/中秋/重阳/除夕）时直接采用它，
    题库给成西方节日的错答案时按此纠正。仅在题干含“传统节日”且问“我国/中国”时生效。"""
    try:
        qn = norm(parse_question(content)[0])
        if "传统节日" not in qn:
            return ans
        if ("我国" not in qn) and ("中国" not in qn) and ("中华" not in qn):
            return ans
        # 反向题（问“不是/不属于我国的传统节日”）不能选中国节日，直接放行给模型
        if ("不是" in qn) or ("不属于" in qn) or ("除外" in qn) or ("不包括" in qn):
            return ans
        pairs = re.findall(r"(?m)^([A-Z])\s*[\.、:：]\s*(.+)$", str(content))
        if not pairs:
            return ans
        for L, txt in pairs:
            t = norm(txt)
            if any(k in t for k in _CN_FESTIVALS) and not any(w in t for w in _WEST_FESTIVALS):
                cur = re.sub(r"[^A-Z]", "", str(ans or "").upper())
                if cur and cur != L:
                    print("[传统节日纠正] 原=%s 改为=%s" % (cur, L))
                return L
        return ans
    except Exception:
        return ans

# 双模型并发：先返回的模型若已有有效答案，第二个模型最多再等 grace 秒。
# 历史日志里两模型同时给出一致答案时，慢的那个把 p50/p95 拖到 11s/46s；
# 早返回不改变“单模型兜底/双模型一致”的判定口径，只是不再让慢尾白等。
PAIR_SECOND_GRACE = float(os.environ.get("OCS_PAIR_SECOND_GRACE", "2.5") or 2.5)


def _pair_call(prompt):
    """并发调用两个模型，返回各自原始输出（失败为 None）。
    子线程不会继承 threading.local 的单题预算，这里把父线程剩余时间带进去，
    否则"双模型并发"这条路可以完全绕过预算、单题拖到几分钟。"""
    left = budget_left()

    def _call(provider_name):
        if left is not None:
            budget_start(left)
        # 经注册表调用：provider 注入的 caller 已绑定对应模型，
        # 配置禁用/缺凭证/异常时返回 None，与原 call_zhipu 失败语义一致
        return _provider_answer(provider_name, prompt)

    def _grab(name, f):
        try:
            return f.result()
        except Exception as e:
            print("[%s] 失败:" % name, e)
            return None

    ex = ThreadPoolExecutor(max_workers=2)
    fx = ex.submit(_call, "zhipu_flashx")
    fl = ex.submit(_call, "zhipu_flash")
    pending = {fx, fl}
    raw = {"x": None, "f": None}
    try:
        # 先等最快的一个；整体不超过单题预算
        first_wait = max(0.0, left) if left is not None else None
        done, pending = wait(pending, timeout=first_wait, return_when=FIRST_COMPLETED)
        for f in done:
            key = "x" if f is fx else "f"
            raw[key] = _grab("FlashX" if key == "x" else "Flash", f)
        if pending:
            first_ok = any(v is not None and str(v).strip() for v in raw.values())
            # 快模型已有答案 → 慢模型只再等 grace；快模型失败 → 继续等另一个到预算上限
            if first_ok:
                rem = budget_left()
                grace = PAIR_SECOND_GRACE if rem is None else min(PAIR_SECOND_GRACE, max(0.0, rem))
            else:
                rem = budget_left()
                grace = max(0.0, rem) if rem is not None else None
            if grace is None:
                done2, pending = wait(pending)
            elif grace > 0:
                done2, pending = wait(pending, timeout=grace, return_when=FIRST_COMPLETED)
            else:
                done2 = set()
            for f in done2:
                key = "x" if f is fx else "f"
                raw[key] = _grab("FlashX" if key == "x" else "Flash", f)
    finally:
        # 不等待落单的慢模型线程，避免它继续拖住请求返回；线程自身受 timeout 约束
        ex.shutdown(wait=False, cancel_futures=True)
    return raw["x"], raw["f"]

def _majority(votes):
    """归一化答案列表多数投票，返回 (最高键, 次数)；空票返回 (None, 0)，平票返回 (None, 次数)。"""
    counts = {}
    for v in votes:
        if v is None or not str(v).strip():
            continue
        counts[v] = counts.get(v, 0) + 1
    if not counts:
        return None, 0
    key, cnt = max(counts.items(), key=lambda kv: kv[1])
    if sorted(counts.values(), reverse=True).count(cnt) > 1:
        return None, cnt
    return key, cnt

def _clean_choice(raw, valid=None, options=None):
    """把选择题的模型输出规整成干净字母：纯字母直接用（需在范围内），啰嗦文本则提取。
    字母提取失败时，若模型直接返回选项文字（如英语题返回 "is"）则映射回选项字母；
    有明确合法范围却仍无法识别时返回 None，由上层当失败处理，不返回错误原文。"""
    t = str(raw).strip()
    if re.fullmatch(r"[A-Za-z]{1,6}", t):
        up = t.upper()
        if not valid or all(c in valid for c in up):
            return up
        kept = "".join(c for c in up if c in valid)  # 超范围：剔除非法字母
        if kept:
            return kept
    letter = extract_letter(t, valid)
    if letter:
        return letter
    # 模型可能直接返回选项文字（英语单词/中文选项原文），映射回对应选项字母
    if options:
        idxs = _map_text_to_options(t, options)
        if idxs:
            letters = "".join(chr(ord("A") + i) for i in idxs)
            if not valid or all(c in valid for c in letters):
                return letters
    return None if valid else t

def _resolve_single(final, valid, options):
    """单选题最终答案稳健收敛成一个合法字母，纠正模型“推理对、字母写错”的笔误：
    1) 优先用括号内的选项内容（如 B（8）里的 8）反查选项定位真实字母；
    2) 否则用干净的纯字母；3) 再否则把数值/文字整体映射到选项。都失败返回 None。"""
    s = str(final or "").strip()
    m = re.search(r"[（(]([^（）()]+)[）)]", s)
    if m and options:
        idx = _map_text_to_option(m.group(1).strip(), options)
        if idx is not None:
            return chr(ord("A") + idx)
    no_paren = re.sub(r"[（(][^（）()]*[）)]", "", s).strip()
    if re.fullmatch(r"[A-Za-z]+", no_paren):
        # 单选却返回多字母（如 "ABCD"、"BCAD"）：取首字母收敛，不返回多字母
        up = no_paren.upper()
        if not valid or up[0] in valid:
            return up[0]
    if options:
        idx = _map_text_to_option(no_paren or s, options)
        if idx is not None:
            return chr(ord("A") + idx)
    return None

def _is_blank(raw):
    return raw is None or not str(raw).strip()

def parse_multi_verdict(text, valid):
    """解析多选 CoT 里的“逐选项结论”，每行形如“A：是 / A：否”，由代码机械汇总，
    避免模型分析正确却在连写答案时漏写选项（如判 D=42 符合却漏 D）。
    无法解析出任何结论时返回 None，退回常规答案提取。"""
    verdicts = {}
    for m in re.finditer(r"(?m)^\s*([A-Za-z])\s*[.、．]?\s*[：:]\s*(是|否)", str(text or "")):
        letter = m.group(1).upper()
        if letter in valid:
            verdicts[letter] = (m.group(2) == "是")
    if not verdicts:
        return None
    return "".join(sorted(L for L, ok in verdicts.items() if ok))

def _blank_slot_count(content):
    """按题干里的下划线连续段/问号数量判断空格数，无明确多空标记时按单空（保守）。"""
    q, _ = parse_question(content)
    marks = len(re.findall(r"_+", q)) + len(re.findall(r"[？?]", q))
    return max(marks, 1)

def build_blank_prompt(content):
    """非数学无选项填空提示。规则前置（弱模型先建立“给变化新词、不照抄原词”的框架，
    再看题目才不会被题干原词锚定），并去掉原题 tail；单空禁止 #，多空才用 # 分隔。"""
    q, _ = parse_question(content)
    q = q.split("只输出")[0].strip()
    base = ("你是严谨的大学答题助手。下面是填空题，请只输出要填入的答案本身，不要解释，"
            "也不要给相关词或多余内容。\n"
            "若题目要求写出某个词的变化形式（如宾格、复数、时态等），答案必须是变化后的新词，"
            "绝不能照抄题目里给出的原词。\n"
            "若题目问数量（含“多少、几”），答案用阿拉伯数字，只写数字本身，不要写中文数字或单位。\n"
            "题目：" + q + "\n")
    if "余数" in q:
        base += ("本题问的是余数：只输出余数这一个整数（0 到除数减 1 之间），"
                 "不要写成“余数/除数”这种斜杠形式。\n")
    if _blank_slot_count(content) >= 2:
        base += "本题有多个空，请按顺序分别给出答案，用 # 分隔，只输出答案。"
    else:
        base += "本题只有一个空，只输出这一个答案，不要使用 # 或其他分隔符。"
    return base

# 判断题规则前置：模型对“13 是质数。”这类纯陈述会凭印象直接答“错”（实测连续 6/6 错），
# 让模型先按定义核实再下结论，实测同类 8 题全对。规则通用，不放具体题目答案。
JUDGE_RULES = (
    "【判断题】不要凭印象，先按定义把陈述核实一遍再下结论。\n"
    "核实要点：\n"
    "1. 判断“某个数 n 是否为质数”，就数它有几个正因数：质数恰好有 1 和自身两个正因数；"
    "1 只有 1 个因数，不是质数；0 也不是质数；2 是最小的质数。\n"
    "2. 判断奇偶，看这个整数能否被 2 整除；0 能被 2 整除，是偶数。\n"
    "3. 判断数学命题为真，要给出通用理由；怀疑为假时优先找一个反例。\n"
    "4. 涉及编程语言时按该语言的实际规则核实：C 数组下标从 0 开始、printf 是函数不是关键字、"
    "Python 列表可变而元组不可变、Python 的 / 是真除法。\n"
    "5. 文学、历史、法律等陈述按教材通用结论核实。\n"
    "6. 陈述是肯定句、结论为真就答“对”，不要因为句末没有问号就习惯性答“错”。\n"
    "7. 陈述里出现“所有”“都”“全部”“任何”“一定”“必然”这类绝对化表述时，先主动找一个反例；找到反例就答“错”（如“所有金属常温下都是固体”——汞是液体；“所有鸟都会飞”——企鹅不会飞）。\n"
    "8. 涉及概念或角的比较（锐角、直角、钝角、平角、斜率大小等），先回想定义原文再判：锐角小于 90 度，直角等于 90 度，钝角大于 90 度且小于 180 度。不要凭名称感觉下结论。\n"
    "只输出“对”或“错”一个字。\n"
)

def build_judge_cot(content):
    """判断题专用提示：规则前置 + 纯陈述句；偏难代码专题再补专题事实。
    题库未命中时用它替代直接回传原题。"""
    q, _ = parse_question(content)
    q = q.split("只输出")[0].strip()
    return JUDGE_RULES + _hard_judge_facts(content) + "陈述：" + q

def _is_reading_passage(content):
    """识别含长英文篇章的阅读理解单选：必须有“问题：”且英文字母量足够大，
    普通语法/词汇单选不会命中。"""
    if "【单选题】" not in content or "问题：" not in content:
        return False
    return len(re.findall(r"[A-Za-z]", content)) >= 200

def build_reading_cot(content):
    """阅读理解专用引导：要求回原文定位证据、逐选项排除，
    主旨/目的/标题题覆盖全文，减少凭印象选首项。"""
    return ("你是严谨的大学英语阅读助手，请严格依据下面短文作答，"
            "不要凭常识或印象选择。\n"
            + content
            + "\n作答要求：先回原文定位相关句子作为证据，再逐选项排除"
            "（与原文不符、偷换概念、以偏概全、无中生有的不选）；"
            "推断题只依据原文；主旨/目的/最佳标题题必须覆盖全文，"
            "只描述某段细节的不选。最后只输出一个字母。")

def _unwrap_scalar(raw):
    """模型偶尔把填空答案写成 JSON 片段（["11"]、'11'），去掉外壳只留内容。
    只处理"单个值被容器包住"的情形；真正的多元素数组不动，避免误拆多空答案。
    """
    s = str(raw or "").strip()
    if not s:
        return s
    # 题库/模型偶尔把答案写成 JSON 数组：["11"]、"["11","11"]"（同值重复）都收敛成单值；
    # 多源不同值的数组不在这里拆，交给原流程判断
    if s.startswith("[") and s.endswith("]"):
        try:
            arr = json.loads(s)
        except Exception:
            arr = None
        if isinstance(arr, list):
            vals = [str(x).strip() for x in arr if str(x).strip()]
            if vals and (len(vals) == 1 or len(set(vals)) == 1):
                return vals[0]
    m = re.fullmatch(r"\[\s*([\"']?)([^\[\]\"',]+)\1\s*\]", s)
    if m:
        return m.group(2).strip()
    m = re.fullmatch(r"([\"'])([^\[\]\"']+)\1", s)
    if m:
        return m.group(2).strip()
    return s


def _dedup_same_parts(ans, content):
    """单空题里模型把同一个答案重复输出（"97#97"）时收敛成一个；
    题干确实有多个空（含"分别/各自/每空"或两个以上空位）则原样保留，避免误删多空答案。
    另：单空题模型把题干片段也当答案输出（"40%#2/5"）时，只留题干里没有的那一段。"""
    s = str(ans or "")
    if "#" not in s:
        return ans
    parts = [p.strip() for p in s.split("#") if p.strip()]
    if len(parts) < 2:
        return ans
    q = parse_question(content)[0]
    single = q.count("___") <= 1 and not re.search(r"分别|各自|依次|每空|两个空|三个空", q)
    if single and len(set(parts)) == 1:
        return parts[0]
    if single:
        keep = [p for p in parts if p not in q]
        if len(keep) == 1:
            return keep[0]
    return ans


def _fix_remainder(ans, content):
    """求余数题被模型写成“余数/除数”（如 3/5）：余数必是单个整数，取斜杠前的数字。
    数学填空在 finalize 里走 extract_final，不经过 _clean_blank_answer，所以这里单独兜一层。"""
    a = str(_unwrap_scalar(ans) or "").strip()
    a = str(_dedup_same_parts(a, content) or "").strip()
    if "余数" not in parse_question(content)[0]:
        return _unwrap_scalar(ans)
    m = re.fullmatch(r"(\d+)\s*/\s*\d+", a)
    if m:
        return m.group(1)
    return a

_BLANK_HOLE = re.compile(r"[_＿]{2,}")


def _strip_after_hole(ans, content):
    """题干 "建立良好的____关系" 只该填"人际"，模型常把空格后的"关系"一起答成"人际关系"。
    只在单空、题干只有一个 ____、且答案以空格后紧随的短词结尾时去掉这段后缀。"""
    try:
        s = str(ans or "")
        if not s or "#" in s:
            return ans
        title = parse_question(content)[0]
        holes = list(_BLANK_HOLE.finditer(title))
        if len(holes) != 1:
            return ans
        tail = title[holes[0].end():]
        m = re.match(r'([^\s，。；：、（）()《》"“”]{1,4})', tail)
        if not m:
            return ans
        suf = m.group(1)
        if suf and s.endswith(suf) and len(s) > len(suf):
            return s[:-len(suf)]
        return ans
    except Exception:
        return ans


def _clean_blank_answer(raw, content):
    """填空答案保守收敛：去掉空段（末尾空 #），排除被重复的题干原词；
    无法安全判断的多段（如 张三#李四）保留 #，不擅自截断。数学填空不走这里。"""
    parts = [p.strip() for p in str(_dedup_same_parts(_unwrap_scalar(raw), content) or "").split("#") if p.strip()]
    if not parts:
        return str(raw or "").strip()
    # 求余数题被模型写成“余数/除数”（如 3/5）：余数必是单个整数，取斜杠前的数字
    if len(parts) == 1:
        return _strip_after_hole(_fix_remainder(parts[0], content), content)
    qn = norm(parse_question(content)[0])
    cand = [p for p in parts if norm(p) not in qn]
    if cand and len(cand) < len(parts):
        return "#".join(cand)
    return "#".join(parts)

# 编程填空强标记：题目明确要求写程序/代码时才启用代码填空通道；
# 不用"程序""变量"这类泛词（法律题"程序正义"、日常语句会误伤）
CODE_BLANK_STRONG = [
    "编写程序", "补全程序", "程序填空", "程序段", "完整程序", "程序的功能",
    "下列程序", "以下程序", "写一个函数", "定义函数", "函数补全",
    "#include", "printf(", "scanf(", "cout", "cin >>", "system.out",
    "def ", "print(", "input(", "range(", "import ", "std::", "iostream",
    "main()", "void main", "int main",
]

def _is_code_blank(content):
    """识别"要求写代码"的编程填空，与普通词句填空区分开。"""
    low = str(content).lower()
    return any(t in low for t in CODE_BLANK_STRONG)

def _code_lang(content):
    """识别编程题语言：cpp / python / c。
    按"显式语言名（权重 3）+ 语法特征（权重 2）"加权计分，取最高分；
    平票优先 C（国内课程最常见），避免单个 incidental 词（如题干提到 input()）把 C 题判成 Python。"""
    low = str(content).lower()
    cpp = py = c = 0
    # 1) 题目明确写出的语言名，最可信
    if "c++" in low or "cpp" in low:
        cpp += 3
    if "python" in low:
        py += 3
    for t in ("c语言", "c 语言", "c程序", "c 程序"):
        if t in low:
            c += 3
            break
    # 2) 代码语法特征：真正出现语言专属写法时才算
    for t in ("cout", "cin>>", "cin >>", "iostream", "using namespace", "std::"):
        if t in low:
            cpp += 2
    for t in ("def ", "print(", "input(", "range(", "import ", "raw_input"):
        if t in low:
            py += 2
    for t in ("printf(", "scanf(", "printf", "scanf", "stdio.h", "int main", "void main", "main()"):
        if t in low:
            c += 2
            break
    if "#include" in low:
        c += 1  # #include 是 C 与 C++ 共用写法，权重低，避免和 iostream 打平
    best = max(cpp, py, c)
    if best == 0:
        return None
    # 平票时优先 C（国内课程最常见），其次 C++，最后 Python
    for name, score in (("c", c), ("cpp", cpp), ("python", py)):
        if score == best:
            return name
    return "c"

# 偏难代码题的题面标记：这类题常被 is_math 抢占（宏/位域题含算术表达式），
# 单独识别以保证走代码 CoT 而不是数学 CoT
_HARD_CODE_MARK = ("#define", "宏", "位域", "位段", "二级指针", "指针的指针",
                   "位运算", "按位", "异或", "左移", "右移", "取反")

def _is_hard_code(content):
    s = str(content)
    low = s.lower()
    if any(k in s for k in _HARD_CODE_MARK):
        return True
    # 位域语法：struct 内出现 " : 数字"
    if re.search(r"struct\s*\{[^}]*:\s*\d+", s):
        return True
    return any(k in low for k in ("&", "|", "^", "~", "<<", ">>"))

def _hard_judge_facts(content):
    """判断题涉及偏难代码专题时，把专题事实前置。通用判断规则不含这些冷门事实，
    实测会把"位域不能取地址""宏不先算实参"判反。"""
    s = str(content)
    low = s.lower()
    parts = []
    if ("位域" in s) or ("位段" in s):
        parts.append("位域事实：位域成员按位分配宽度，不能对位域成员使用 & 取地址；"
                     "宽度为 n 的无符号位域取值范围是 0~2^n-1。")
    if ("#define" in s) or ("宏" in s):
        parts.append("宏事实：#define 宏在预处理阶段只做纯文本替换，替换前不会计算实参、"
                     "也不做类型检查；展开之后才按运算符优先级计算。")
    if ("二级指针" in s) or ("指针的指针" in s) or ("**" in s):
        parts.append("二级指针事实：*pp 只解引用一层，得到的是地址；**pp 解引用两层，"
                     "得到的才是最终数据。")
    if any(k in s for k in ("位运算", "按位", "异或", "左移", "右移", "取反")) or \
            any(k in low for k in ("&", "|", "^", "~", "<<", ">>")):
        parts.append("位运算事实：& | ^ ~ 是按位运算，&& || 才是逻辑运算（结果只有 0 或 1）；"
                     "左移 n 位等于乘 2^n。")
    if not parts:
        return ""
    return "本题涉及编程专题，先固定以下事实再核实陈述：\n" + "\n".join(parts) + "\n"






def _stack_perm_ok(push, pop):
    """进栈序列 push、允许进/出交替时，pop 是否是合法出栈序列（经典栈模拟）。"""
    if sorted(push) != sorted(pop):
        return False
    stack, j = [], 0
    for x in pop:
        if stack and stack[-1] == x:
            stack.pop()
            continue
        while j < len(push) and push[j] != x:
            stack.append(push[j])
            j += 1
        if j < len(push) and push[j] == x:
            j += 1
        else:
            return False
    return True


def _stack_seq_letter(content, options):
    """栈输出序列选择题：题干给进栈序列，选项是候选出栈序列。
    问“可能/合法”时唯一合法项出字母；问“不可能/非法”时唯一非法项出字母；
    合法项不唯一（如 1..n 的自然序）一律放弃，不硬猜。"""
    if not options or len(options) < 2:
        return None
    if not re.search(r"进\s*[栈钱]|入\s*栈", content):
        return None
    if not re.search(r"出\s*[栈钱]", content):
        return None
    m = re.search(r"元素\s*([\d\s,，、]+?)\s*(?:按顺序|依次|先后)", content)
    if not m:
        return None
    push = [int(x) for x in re.findall(r"\d+", m.group(1))]
    if not (2 <= len(push) <= 10):
        return None
    cands = []
    for o in options:
        nums = [int(x) for x in re.findall(r"\d+", str(o))]
        if len(nums) != len(push):
            return None
        cands.append(nums)
    legal = [_stack_perm_ok(push, c) for c in cands]
    neg = bool(re.search(r"不可能|不合法|非法|错误", content))
    if neg:
        idx = [i for i, v in enumerate(legal) if not v]
        return chr(65 + idx[0]) if len(idx) == 1 else None
    idx = [i for i, v in enumerate(legal) if v]
    return chr(65 + idx[0]) if len(idx) == 1 else None


def _is_eng_reading(content):
    """英语长阅读单选：题库在长文题上错位严重（实测命中 77 道只对 30），
    直接走模型反而有 94% 正确率，所以这类题跳过题库。
    同时要求题干英文特征明显，避免把语文/其他科的“阅读”误跳。"""
    q = parse_question(content)[0]
    if not (("阅读下面短文" in content) or ("阅读理解" in content)):
        if len(q) < 600:
            return False
    return len(re.findall(r"[a-zA-Z]", q)) >= 120


# 阅读题墙钟预算：主流程（双模型 + 复核投票）在长原文上可能跑到 20 秒以上，
# 用户侧等不起。给阅读题一个默认 20 秒的硬预算（OCS_READING_TIMEOUT 可改，0=关闭），
# 超时就降级成单模型快答并带 uncertain 标记，绝不无限等。
READING_TIMEOUT = float(os.environ.get("OCS_READING_TIMEOUT", "20") or 0)


def _is_reading_now(content):
    """当前这次请求算不算"阅读题"：内容足够长且英文占比够（与题库守卫同口径）。"""
    return len(content) >= 600 and _is_eng_reading(content)


def _decide_with_timeout(content, qtype, timeout):
    """在子线程里跑 decide 并限时；超时返回 None（调用方走降级），异常原样抛出。"""
    box = {}

    def _run():
        # 子线程不继承主线程的单题预算，这里重新起一份，避免内部模型调用无上限
        try:
            budget_start(timeout)
        except Exception:
            pass
        try:
            box["v"] = decide(content, qtype)
        except Exception as e:            # noqa: BLE001 —— 原样带回主线程
            box["e"] = e
        finally:
            try:
                budget_clear()
            except Exception:
                pass

    th = threading.Thread(target=_run, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        return None
    if "e" in box:
        raise box["e"]
    return box.get("v")


def _fast_reading_answer(content, options):
    """超时降级用：单模型快答一次（不再双模型、不再投票），拿不到就返回保守的 A。"""
    prompt = build_reading_cot(content) if _is_reading_passage(content) else content
    raw = None
    try:
        raw = _provider_answer("zhipu_flash", prompt)
    except Exception as e:
        print("[阅读] 降级快答失败:", e)
    valid = {chr(65 + i) for i in range(len(options or []))} or set("ABCD")
    ans = None
    if raw:
        try:
            ans = _clean_choice(raw, valid)
        except Exception:
            ans = None
        ans = ans or _unwrap_scalar(raw)
    return ans or "A"


def _code_blank_mode(content):
    """编程填空分两种模式：
    full=题目要求"编写程序"写完整程序；skeleton=给了程序骨架/含空位的代码，只需补全空位。
    有骨架（含 ; { ___ 等特征）优先按骨架处理；明确要求写程序且无骨架才是 full。"""
    q, _ = parse_question(content)
    if (";" in q) or ("{" in q) or ("___" in q) or ("____" in q):
        return "skeleton"
    if any(t in q for t in ["编写程序", "写一个程序", "设计程序", "编程实现", "编写一个程序", "写程序"]):
        return "full"
    return "skeleton"

def build_code_blank_prompt(content):
    """编程填空专用提示：普通填空提示要求"只输出答案本身"，会让模型把整段程序
    压缩成一个简短结果；按 full/skeleton 两种模式、C/C++/Python 三种语言标准分别要求。"""
    q, _ = parse_question(content)
    q = q.split("只输出")[0].strip()
    mode = _code_blank_mode(content)
    # 题目没写明语言时默认按 C 写（国内课程最常见），避免模型自由选择造成 C/C++ 写法混用
    lang = _code_lang(content) or "c"
    base = ("你是严谨的大学编程答题助手。下面是编程填空题，题目要求填写程序代码。\n"
            "题目：" + q + "\n")
    if mode == "full":
        base += ("本题要求编写完整程序：必须输出完整、可直接编译运行的程序，"
                 "包含必要的头文件/导入、入口函数（如 main）、输入输出语句，一行都不能省略。\n")
        if lang == "c":
            base += ("本题是 C 语言题，必须严格按 C 语言标准书写：只用标准库（如 #include <stdio.h>），"
                     "入口写成 int main(void){ ... return 0; }，用 printf 输出、scanf 读入；"
                     "不得使用 C++ 写法（cin、cout、iostream、using namespace std），"
                     "不得使用 conio.h、getch()、clrscr() 等非标准函数；"
                     "变量先声明后使用，注释尽量不写（必须写就用 /* */）。\n")
            base += ("例如题目「编写程序，输入两个整数 a 和 b，输出它们的和」，正确回答是一段"
                     "以 #include <stdio.h> 开头、含 int main(void)、scanf 读入、printf 输出、"
                     "return 0; 结尾的完整 C 程序；只写 a+b 或一个数值都算错误回答。\n")
        elif lang == "cpp":
            base += ("本题是 C++ 题，必须按 C++ 标准书写：用 #include <iostream> 和 "
                     "using namespace std;（或加 std:: 前缀），cin 读入、cout 输出，"
                     "入口 int main(){ ... return 0; }；不要混入 C 的 scanf/printf 写法，"
                     "不得使用 conio.h、getch() 等非标准函数，注释尽量不写。\n")
            base += ("例如题目「编写程序，输入两个整数 a 和 b，输出它们的和」，正确回答是一段"
                     "以 #include <iostream> 开头、含 int main()、cin 读入、cout 输出、"
                     "return 0; 结尾的完整 C++ 程序；只写 a+b 或一个数值都算错误回答。\n")
        elif lang == "python":
            base += ("本题是 Python 题，必须按 Python 3 标准书写：用 input() 读入（需要数字时用 "
                     "int(input()) 转换）、print() 输出；不要写花括号、分号和 #include 这类 "
                     "C/C++ 语法，不要用 Python 2 的 raw_input；注意 4 空格缩进；"
                     "只用标准库，题目没要求就不要 import 额外模块。\n")
            base += ("例如题目「编写程序，输入两个整数 a 和 b，输出它们的和」，正确回答是"
                     "形如 a=int(input()); b=int(input()); print(a+b) 的完整 Python 代码；"
                     "只写 a+b 或一个数值都算错误回答。\n")
        base += ("只输出代码本身：不要解释说明，不要 ``` 代码块标记，不要行号，保持缩进与换行。")
    else:
        base += ("本题给出了程序骨架，只需补全空位：只输出要填入空位的语句或表达式本身，"
                 "语法正确、能直接放进程序运行，不要输出整个程序，不要解释。")
        if lang == "c":
            base += "补全内容必须符合 C 语言标准语法：只用标准库函数，不用 C++ 写法或 getch 等非标准函数。"
        elif lang == "cpp":
            base += "补全内容必须符合 C++ 标准语法：只用 iostream 等标准库，不用 conio.h、getch 等非标准函数。"
        elif lang == "python":
            base += "补全内容必须符合 Python 3 语法：不加分号、不写花括号，保持正确缩进。"
    if _blank_slot_count(content) >= 2:
        base += "本题有多个空，请按顺序给出每空的答案，相邻两空之间单独用一行 # 分隔。"
    else:
        base += "本题只有一个空，直接输出该空的内容（代码里以 # 开头的行属于代码内容，照常输出）。"
    return base

def _looks_like_program(s):
    """full 模式自查：答案是否像一段完整程序（表达式/数值不算）。"""
    s = str(s or "").strip()
    if not s:
        return False
    low = s.lower()
    if "\n" in s or ";" in s:
        return True
    return any(k in low for k in ("main", "#include", "def ", "import ", "print", "cout", "scanf"))

def _code_blank_retry_prompt(content):
    """full 模式模型只给了短答案时的加强重试提示。"""
    return (build_code_blank_prompt(content) +
            "\n特别强调：只写一个表达式、一个数值或一句话都是错误回答，"
            "必须输出从头到尾完整、可直接编译运行的程序代码，一行都不能省略。")

def _clean_code_answer(raw):
    """编程填空答案轻度清洗：剥掉 ``` 围栏和"答案："前缀；不按 # 拆分——
    代码里 #include/#define 是合法内容，普通填空的 # 收敛会把代码拆坏。"""
    s = str(raw or "").strip()
    m = re.search(r"```[A-Za-z]*\s*\n(.*?)\n?\s*```", s, re.S)
    if m:
        s = m.group(1).strip()
    s = re.sub(r"(?m)^答案[:：]\s*", "", s)
    return s.strip()

def build_multi_cot(content):
    """多选题精简 CoT：保留“判定标准（先立类别尺子）+逐选项结论+答案”的单一连贯推理，
    砍掉冗长的反向自检与举例，输出显著变短，实测平均时延从约 14s 降到约 2s，10 道回归全对。
    逐选项结论仍由 parse_multi_verdict 机械汇总，防止连写漏项。"""
    q, opts = parse_question(content)
    base = ("你是严谨的大学答题助手。这是【多选题】，正确选项有 2 个或更多，但并非越多越好。\n"
            "先用一句话写“判定标准”：题目所问类别的定义、范围和关键特征，每个选项只按这把尺子衡量，"
            "不凭名称眼熟、句子好听或正面价值词作答。\n"
            "然后另起一行写“逐选项结论”，每行严格用“字母：是”或“字母：否”，每个选项都要写。\n"
            "判“是”必须同时满足：表述本身正确，且确实属于题干所问类别；"
            "注意概念偷换、绝对化（必须/只要/都/完全）、范围扩大或缩小、把“历史使命/幸福观/传统美德”等相近但不同的概念混入。\n"
            "结论写完后，对每个判“否”的选项再核实一次：冷门但确实属于该类别的成员不能漏，理由成立就改判；"
            "同时反过来逐个复核判“是”的选项：若它本身有知识性错误、或答非所问、或不属于该类别，就要改判为“否”，不能为了凑选项而硬选。\n"
            "最后以“答案：”开头连写全部为“是”的字母。\n"
            "题目：" + q + "\n")
    if opts:
        base += "选项：\n" + opts + "\n"
    return base


def _ai_deepseek_answer(content, stem, options, is_judge, is_multi, is_single,
                        has_choice, valid):
    """AI 导论新题优先走 DeepSeek + 教材口径提示；失败返回 None 交回原链路。
    只输出经规范化/清洗后的合法答案；不会写记忆，写记忆仍由调用方统一处理。"""
    if ai_tutor is None or deepseek_fallback is None:
        return None
    try:
        if not deepseek_fallback.enabled():
            return None
    except Exception:
        return None
    if not ai_tutor.is_ai_question(content):
        return None
    if is_judge:
        kind, mt = "judge", 16
    elif is_multi:
        kind, mt = "multi", 700
    elif has_choice:
        kind, mt = "single", 240
    else:
        kind, mt = "blank", 320
    try:
        prompt = ai_tutor.build_prompt(stem, options, kind)
    except Exception as e:
        print("[AI课程] 构造提示失败:", e)
        return None
    try:
        raw = deepseek_fallback.ask(prompt, timeout=30, max_tokens=mt)
    except Exception as e:
        print("[AI课程] DeepSeek 调用失败:", e)
        return None
    if _is_blank(raw):
        return None
    try:
        if is_judge:
            ans = _normalize_judge(extract_final(raw))
            if not ans:
                ans = _normalize_judge(raw)
            return ai_tutor.canonicalize_judge(stem, ans) if ans else None
        if is_multi:
            verdict = parse_multi_verdict(raw, valid)
            if verdict:
                ans = verdict
            else:
                ans = _clean_choice(extract_final(raw), valid, options)
                if ans:
                    ans = "".join(sorted(set(str(ans).upper())))
            if not ans:
                return None
            return ai_tutor.canonicalize_multi(stem, options, ans)
        if has_choice:
            ans = _resolve_single(extract_final(raw), valid, options)
            if not ans:
                alt = _clean_choice(raw, valid, options)
                if alt and len(str(alt)) == 1:
                    ans = alt
            if not ans:
                return None
            return ai_tutor.canonicalize_single(stem, options, ans)
        ans = _clean_blank_answer(raw, content)
        if not str(ans or "").strip():
            return None
        return ai_tutor.canonicalize_blank(stem, ans)
    except Exception as e:
        print("[AI课程] 解析 DeepSeek 答案失败:", e)
        return None


def _map_judge_to_option(flag, options):
    """引擎 judge 布尔在单选/多选题里映射到唯一文字选项字母；
    精确整词匹配（"条件收敛"不会误命中"收敛"），零个或多个匹配返回 None，不硬猜。"""
    if not options:
        return None
    pos_words = ("收敛", "可逆", "对", "正确", "是", "成立", "真")
    neg_words = ("发散", "不可逆", "错", "错误", "否", "不成立", "假")
    words = pos_words if flag else neg_words
    hits = []
    for i, o in enumerate(options):
        if str(o).strip() in words:
            hits.append(chr(65 + i))
    return hits[0] if len(hits) == 1 else None

def _map_eigenpair_to_option(vals, options):
    """两个/三个特征值映射到选项；选项数字集合相等即匹配（顺序不限），
    零个或多个匹配返回 None，不硬猜。若多个选项集合相同（如“2 和 3”与“3 和 2”这类
    仅顺序不同的等价项），用特征值返回顺序做二次消歧，有序完全一致的唯一项才取。"""
    if not options or not vals:
        return None
    target = [int(v) for v in vals]
    tset = set(target)
    set_hits = []
    for i, o in enumerate(options):
        nums = re.findall(r"-?\d+", str(o))
        if len(nums) == len(target) and set(int(n) for n in nums) == tset:
            set_hits.append((i, [int(n) for n in nums]))
    if not set_hits:
        return None
    if len(set_hits) == 1:
        return chr(65 + set_hits[0][0])
    order_hits = [chr(65 + i) for i, nums in set_hits if nums == target]
    return order_hits[0] if len(order_hits) == 1 else None

_FULLWIDTH_MAP = str.maketrans(dict(
    [("\u3000", " ")]
    + [(chr(0xFF10 + i), str(i)) for i in range(10)]
    + [(chr(0xFF21 + i), chr(65 + i)) for i in range(26)]
    + [(chr(0xFF41 + i), chr(97 + i)) for i in range(26)]
))


def normalize_width(s):
    """只把全角空格/全角数字/全角字母转半角，不动中文标点（"，"保持原样），避免改变语义。

    真实题库里常混入中文输入法打出的全角字符，会让本地引擎整段解析失效。
    2026-11-28 夜间 fuzz 实测：全角空格退化 9/85（10.6%）、全角数字退化 16/85（18.8%）。
    """
    if not s:
        return s
    return s.translate(_FULLWIDTH_MAP)


# 新题守卫（2026-11-28 凌晨 5900 道新题浸泡后补）：这四类题本地可机械精确算，
# 但旧守卫只认特定写法，新表述落到模型心算（位运算大量"差 1"）。


# ===== 本地规则板块（2026-11-28 重构：原 78 个分支平铺 → 按学科 5 块）=====
# 判题顺序：板块 1→5 依次尝试，谁先给出唯一命中就用谁；全部不中返回 None，交回题库 / 模型。
# 每个板块内部保持原有规则顺序（精确匹配在前，宽松兜底在后），判断逻辑未做任何改动。
# （规则族与选项映射已分别搬到 rules_newgen.py / option_map.py，导入见文件顶部）


# ---------------- 入口完整性闸：残缺题不写记忆，并显式标记 ----------------
# 只做"识别与标记"，不改答案：能答的题照常答，避免把本来能答对的题也一并拒掉。
# 目的是两件事——
#   ① 缺图题、OCR 被切碎的题，模型硬猜出来的答案不再进记忆库（从源头断污染）；
#   ② 日志里能单独数出"输入坏了"，不再和"模型能力不够"混成一个错误率。
_FOOTER_RE = re.compile(r"得分|评卷人|第\s*\d+\s*页")
# "如图/见图/下图/上图/图示/图中/附图/图1"；后两种是 OCR 把"图 1"写反或拆开的样子
# （"如 1 图所示"、"图 1 所示"），浸泡里 DFS 图题常这么出现，漏了就会当无图题硬猜。
_IMG_REF_RE = re.compile(r"如图|见图|下图|上图|图示|图中|附图|图\s*[0-9一二三四五六七八九十]"
                         r"|如\s*[0-9一二三四五六七八九十]\s*图")
_IMG_DATA_RE = re.compile(r"<img|data:image|https?://\S*\.(?:png|jpe?g|gif|bmp|webp)", re.I)
_OCR_SPLIT_RE = re.compile(r"\b[A-Z]{2,}\s+[A-Z]{2,}\b")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
# 判断题的答题占位符："（ ）""(  )""（　）"——本来就是残缺的括号，不是 OCR 吃掉半边。
_PLACEHOLDER_RE = re.compile(r"[（(][\s\u3000]*[）)]")


def _is_judge_q(qtype, content):
    """是不是判断题。题型来自请求的 qtype（payload 的 model/type，与入口注入【判断题】同源），
    或题干里已有【判断题】标签——两处口径原来散在各个分支里，统一到这里，
    避免各写一份字符串判断后慢慢长歪。"""
    return str(qtype or "").strip().lower() == "judge" or "【判断题】" in str(content or "")


def stem_health(content, qtype=""):
    """题干完整性体检：{"ok": bool, "flags": [...], "reason": str}。

    刻意保守——只在特征很明确时才打标记，标记只影响"是否写记忆"和日志，
    不影响怎么答。宁可漏判（少拦一条）也不要误判（把正常题当残缺）。
    """
    flags = []
    try:
        # 用 _extract_options 的题干（已剥掉选项），parse_question 在选项格式特殊时
        # 会把整段原文当题干返回，长度判断就不准了
        stem, opts = _extract_options(content)
        stem = stem or ""
        body = re.sub(r"\s+", "", re.sub(r"【[^】]*】", "", stem))
        raw = stem
        c = content or ""

        if len(body) < 3:
            flags.append("stem_too_short")

        # 缺图：题干引用了图（如图1/下图/图示），但正文里没有任何图片数据
        if _IMG_REF_RE.search(raw) and not _IMG_DATA_RE.search(c):
            flags.append("no_image")

        # OCR 把连写字符串劈开：中文题干里出现 "ABEU ING" 这种被空格切断的大写串
        if len(_CJK_RE.findall(raw)) >= 4 and _OCR_SPLIT_RE.search(raw):
            flags.append("ocr_split")

        # 截断：括号不配对（OCR 吃掉半边括号的典型特征）。
        # 只在"以中文为主"的题干上判——英文阅读材料正文本来就用括号，而且常带一句
        # 中文引导语（"阅读下面短文…"），只看有没有中文会把整类阅读题误判掉。
        # 判断题例外：它本来就靠"（ ）"占位让人打勾，先把占位符摘掉再数括号，
        # 否则每道正常的判断题都会被判成截断、永远写不进记忆（第 3 段实测）。
        # 只放宽这一种题型，单选/多选/填空的括号口径完全不变。
        _bracket_src = _PLACEHOLDER_RE.sub("", raw) if _is_judge_q(qtype, c) else raw
        _cjk_n = len(_CJK_RE.findall(raw))
        _cjk_ratio = _cjk_n / max(len(re.sub(r"\s+", "", raw)), 1)
        if _cjk_n >= 4 and _cjk_ratio >= 0.3 and (
                _bracket_src.count("（") != _bracket_src.count("）")
                or _bracket_src.count("(") != _bracket_src.count(")")):
            flags.append("bracket_unbalanced")

        # 页脚、"得分/评卷人"这类评卷痕迹混进题干
        if _FOOTER_RE.search(body):
            flags.append("footer_residue")

        # 选择题选项缺失：少于两个可选项就根本没法判断
        if ("单选题" in c or "多选题" in c) and len(opts or []) < 2:
            flags.append("options_missing")

        if "\ufffd" in c:
            flags.append("garbled")
    except Exception as e:
        print("[完整性] 体检异常，按正常处理:", e)
        return {"ok": True, "flags": [], "reason": ""}

    return {"ok": not flags, "flags": flags, "reason": ",".join(flags)}


def _local_bank_enabled_check():
    """local_bank 可用性：没有装载索引时无可答数据；OCS_LOCAL_BANK=0/off/false 可在不改
    配置文件的前提下硬关（灰度/应急回退用）。配置文件里的 enabled=false 则直接不注册。"""
    if not _BANK_RULER["map"]:
        return False
    return os.environ.get("OCS_LOCAL_BANK", "1").strip().lower() not in (
        "0", "off", "false")


def _local_bank_caller(content):
    """经 provider 抽象暴露的本地精确题库入口：复用既有归一化与键口径，不另造一套。

    长文/阅读型与 decide 第零步保持同一拒绝口径，避免同一题在不同入口结论不一致；
    只读返回字母，任何写入都不发生在这条路径上。
    """
    stem, opts = _extract_options(content)
    if not opts or _is_long_question(content, stem):
        return None
    return _bank_exact_answer(stem, opts)


def _build_providers():
    """把本文件已实现的稳定调用注入可插拔注册表。

    来源的启用与否、优先级顺序完全由 providers_config.json 控制；
    新增来源只需实现同样接口并在此注入，不必改动 decide 主流程。
    """
    callers = {
        "local_bank": {
            "caller": lambda content, ctx=None: _local_bank_caller(content),
            "enabled_check": _local_bank_enabled_check,
        },
        "tiku": {
            "caller": lambda content, ctx=None: call_tiku_adapter(content),
            "enabled_check": lambda: tiku_breaker.allow(),
        },
        "zhipu_flashx": {
            "caller": lambda content, ctx=None: call_zhipu(MODEL_X, content),
            "enabled_check": lambda: bool(ZHIPU_KEY),
        },
        "zhipu_flash": {
            "caller": lambda content, ctx=None: call_zhipu(MODEL_F, content),
            "enabled_check": lambda: bool(ZHIPU_KEY),
        },
        "yanxi": {
            "caller": lambda content, ctx=None: call_yanxi(
                content, getattr(ctx, "qtype", "") or ""),
            "enabled_check": lambda: read_yanxi_token() is not None,
        },
    }
    return _build_registry(_load_provider_config(), callers)


# 模块加载即完成接线；注册表可独立编排，也供面板/错题本等功能消费
PROVIDERS = _build_providers()


def _provider_answer(name, content, ctx=None):
    """外部答案来源的统一调用入口：经 PROVIDERS 注册表调用。

    来源未注册、被配置禁用、可用性检查失败（如缺凭证/熔断中）或调用抛异常时，
    一律返回 None，由调用方按既有逻辑降级，绝不向上抛。
    这样 decide 不再直接点名具体调用函数，来源开关与优先级真正由配置驱动。
    """
    provider = PROVIDERS.get(name)
    if provider is None:
        return None
    return provider.answer(content, ctx)


def _strategy_answer(content):
    """第十二轮专项策略前置入口：反向选择题/绝对化词判断/多选期望收益。

    只在本地规则有明确结论时返回结果；并把题库命中结论一并交给策略层，
    冲突时保留两条结论并标低置信（不静默二选一）。多选按既有口径不查题库。
    """
    if exam_strategy is None:
        return None
    try:
        stem, opts = _extract_options(content)
    except Exception:
        return None
    if "【判断题】" in content:
        qtype = "judgement"
    elif "【多选题】" in content:
        qtype = "multiple"
    elif "【单选题】" in content:
        qtype = "single"
    elif len(opts) == 2 and [str(o).strip() for o in opts] == ["对", "错"]:
        qtype = "judgement"
    else:
        qtype = "single"
    try:
        res = exam_strategy.solve(stem, opts, qtype=qtype, bank_answer=None)
    except Exception as e:
        print("[专项策略] 计算异常，交回原链路:", e)
        return None
    if res is None:
        return None
    bank_ans = None
    if qtype != "multiple":
        try:
            bank_ans = _provider_answer("local_bank", content)
        except Exception:
            bank_ans = None
        if not bank_ans:
            try:
                bank_ans = _provider_answer("tiku", content)
            except Exception:
                bank_ans = None
        if bank_ans and qtype == "judgement":
            bank_ans = _normalize_judge(bank_ans) or bank_ans
        elif bank_ans and qtype == "single":
            _m = re.match(r"\s*([A-Ha-h])", str(bank_ans))
            if _m:
                bank_ans = _m.group(1).upper()
    try:
        res = exam_strategy.attach_bank_answer(res, bank_ans)
    except Exception:
        pass
    return res


def restore_images_for_request(content):
    """请求入口统一做图片公式还原：返回 (还原后文本, 图片总数, 成功数)。"""
    urls = list(dict.fromkeys(URL_RE.findall(content)))
    total = len(urls)
    if not total:
        return content, 0, 0
    out, ok = restore(content)
    return out, total, ok


_EXAMPLE_QUOTE_TRANS = str.maketrans({
    "“": '"', "”": '"', "‘": "'", "’": "'",
    "「": '"', "」": '"', "『": '"', "』": '"',
})
_EXAMPLE_QUOTED_RE = re.compile(
    r"(?:如下输入|示例|例如)\s*[：:]?\s*"
    r"(?P<quote>[“\"'‘「『])(?P<value>[^”\"'’」』\n]+)[”\"'’」』]"
)
_EXAMPLE_PLAIN_RE = re.compile(
    r"(?:如下输入|示例|例如)\s*[：:]\s*"
    r"(?P<value>[^\s，。；,;)）\]】“”\"'‘’「」『』]+)"
)


def extract_answer_examples(content):
    """提取题干中明确标注为答题格式的示例串（如下输入/示例/例如）。

    只认这些标记，题干里“若结果是…”之类的推导中间值不会被当成答案格式；
    引号内原样返回，后续用 normalize_answer_example 做宽松比较。
    """
    text = str(content or "")
    out = []
    for match in _EXAMPLE_QUOTED_RE.finditer(text):
        value = match.group("value").strip()
        if value:
            out.append(value)
    for match in _EXAMPLE_PLAIN_RE.finditer(text):
        value = match.group("value").strip()
        if value:
            out.append(value)
    return list(dict.fromkeys(out))


def normalize_answer_example(value):
    """示例答案归一化：引号/空格/花括号/LaTeX 修饰与 \\frac 均折叠后比较。"""
    text = str(value or "").strip().translate(_EXAMPLE_QUOTE_TRANS)
    text = text.replace("\\dfrac", "\\frac").replace("\\tfrac", "\\frac")
    text = re.sub(r"\\frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r"\1/\2", text)
    text = re.sub(
        r"\\(?:left|right|mathrm|text|operatorname|displaystyle|limits)\b", "", text)
    text = re.sub(r"\\[,;:! ]", "", text)
    text = text.replace("{", "").replace("}", "").replace("\\", "")
    text = text.strip().strip("\"'")
    text = re.sub(r"\s+", "", text)
    return text.lower()


def is_example_answer(answer, examples):
    """答案归一化后是否与某个题干示例完全相等（不做包含匹配）。"""
    normalized = normalize_answer_example(answer)
    if not normalized:
        return False
    if isinstance(examples, str):
        examples = [examples]
    return any(normalized == normalize_answer_example(item) for item in (examples or []))


def decide(content, qtype, img_meta=None):
    # 核心保证：无论从哪个入口调用，都先还原上游图片公式（已还原内容无 URL，幂等）
    content, n_img = restore(content)
    if n_img:
        print(f"[识图] 还原公式图片 {n_img} 张")
    if img_meta and img_meta[0] > 0 and img_meta[1] == 0:
        print("[识图] 图片全部未识别，拒绝盲答")
        return "", "识图失败"
    # 全角→半角（空格/数字/字母）：中文输入法混入的全角字符会让本地解析失效
    content = normalize_width(content)
    # 前置本地硬算：答案唯一且能验算的题（算式/单位/百分数/变量/多空）先本地算完直接返回，
    # 既避开模型心算的错误，也省掉一次题库往返（每题约省 1 秒）。解析不确定就往下走原流程。
    _q0 = parse_question(content)[0]
    # 守卫专用题干：含 LaTeX 时先清洗（\frac{1}{2} → 1/2、\times → *），否则本地守卫认不出；
    # 只有题干里真的出现反斜杠才清洗，普通题干原样，零副作用
    _q0g = clean_latex(_q0) if "\\" in _q0 else _q0
    # LaTeX 展开后常留 "× 3" 这种运算符旁空格（\times 3），压缩掉才能被算式的字符白名单接受
    if "\\" in _q0:
        _q0g = re.sub(r"\s*([+\-*/×÷])\s*", r"\1", _q0g)
    # 确定性事实前置（国家象征/负面情绪/根本大法）：题意和选项字面都对得上才出手
    _f = _facts_pre(content)
    if _f is not None:
        print(f"[本地事实] 命中，答案 {_f}")
        audit_hit(content, _f, "本地事实")
        return _f, "本地事实"

    # 大学计算引擎（优先于通用算术守卫）：矩阵乘法/行列式/求导/定积分/极限/排列组合/期望，
    # 本地精确计算、不调模型；只认专门格式，解析不确定返回 None 再走原流程
    # 题型模板里"答案带近似值"的那类（泊松求点概率）必须排在引擎之前：
    # 引擎走的是 1e-9 精确比较，对 4 位小数选项永远匹配不上。
    if poisson_letter is not None:
        _pl2 = poisson_letter(content, _extract_options(content)[1])
        if _pl2 is not None:
            print(f"[本地模板] 泊松求点概率命中，答案 {_pl2}")
            audit_hit(content, _pl2, "本地模板")
            return _pl2, "本地模板"

    _uni = uni_solve(_q0g)
    if _uni is None:
        _uni_opts = _extract_options(content)[1]
        if _uni_opts:
            _uni = uni_solve_choice(_q0g, _uni_opts)
    if _uni is not None:
        _uni_opts = _extract_options(content)[1]
        _explicit_blank = "【填空题】" in content or "【计算题】" in content
        if "judge" in _uni:
            if "【判断题】" in content:
                _uans = "对" if _uni["judge"] else "错"
            else:
                # 单选/多选题：判定结论映射到文字选项字母，匹配不到唯一项返回 None 放弃
                _uans = _map_judge_to_option(_uni["judge"], _uni_opts)
        elif "eigenvalues" in _uni:
            _uans = _map_eigenpair_to_option(_uni["eigenvalues"], _uni_opts)
        elif _explicit_blank and not _uni_opts:
            _uans = format_scalar_answer(_uni["value"], content)
        else:
            # 无选项时没有可映射的 A/B/C/D；纯数值/标量结果直接按题干格式输出，
            # 避免【计算题】之外的其他题型标签落进 _map_value_to_option 返回 None。
            # OCR 丢掉题型标记时，带 A/B/C/D 的算术/求导题仍要映射回字母，不能回数值。
            _uans = (_map_value_to_option(_uni["value"], _uni_opts)
                     if _uni_opts else format_scalar_answer(_uni["value"], content))
        if _uans is not None:
            print(f"[大学引擎] 命中，答案 {_uans}")
            audit_hit(content, _uans, "大学引擎")
            return _uans, "大学引擎"

    # 第51轮：明确含 \lim 的单一极限题，模型前先本地 sympy 精确计算；
    # 子进程硬超时/解析不确定/两侧不等/结果不可靠时静默回退原链路（不增加模型调用）。
    if _limit_solve is not None and "\\lim" in content:
        _lp = _limit_solve(content, _extract_options(content)[1], content)
        if _lp and _lp.get("ok"):
            _la = str(_lp.get("answer") or "")
            if _la:
                _lms = int(_lp.get("elapsed_ms") or 0)
                _lbrief = re.sub(r"\s+", " ", content.strip())[:80]
                print(f"[本地极限] 命中：{_lbrief} => {_la}（耗时 {_lms / 1000:.2f}s）")
                audit_hit(content, _la, "本地极限")
                return _la, "本地极限"
        elif _lp and _lp.get("reason") not in (None, "not_limit"):
            _lms = int(_lp.get("elapsed_ms") or 0)
            print(f"[本地极限] 未命中：{_lp.get('reason')}（耗时 {_lms / 1000:.2f}s）")

    # 第52轮：高数 A（上）复习题型（连续区间/间断点/导数定义/实根/凑微分/
    # 复合求导/已知积分求原函数/积分计算/参数方程求导/切线）。独立常驻 worker，
    # 单题硬超时；结果不唯一或异常时静默回退题库/模型。
    if _review_math_solve is not None:
        try:
            _rm = _review_math_solve(content, _extract_options(content)[1], content)
        except Exception:
            _rm = None
        if _rm and _rm.get("ok"):
            _ra = str(_rm.get("answer") or "")
            if _ra:
                _rms = int(_rm.get("elapsed_ms") or 0)
                _rbrief = re.sub(r"\s+", " ", content.strip())[:80]
                print(f"[本地高数] 命中：{_rbrief} => {_ra}（耗时 {_rms / 1000:.2f}s）")
                audit_hit(content, _ra, "本地高数")
                return _ra, "本地高数"
        elif _rm and _rm.get("reason") not in (None, "not_math", "not_ready", "warming"):
            _rms = int(_rm.get("elapsed_ms") or 0)
            print(f"[本地高数] 未命中：{_rm.get('reason')}（耗时 {_rms / 1000:.2f}s）")

    _pre = None
    if "【判断题】" in content:
        # 判断题也带 正确/错误 两个选项，本地规则返回字母后按选项文本还原成 对/错
        _jd_opts = _extract_options(content)[1]
        _jd = _newgen_guard(content, _jd_opts) if _jd_opts else None
        if _jd:
            _jtxt = ""
            for _k, _v in zip("ABCD", _jd_opts):
                if _k == _jd:
                    _jtxt = str(_v)
            if re.search(r"错误|错|×|false|不对", _jtxt, re.I):
                _pre = "错"
            elif re.search(r"正确|对|√|true", _jtxt, re.I):
                _pre = "对"
            if _pre:
                print(f"[本地规则] 判断题结构命中，答案 {_pre}（选项 {_jd}）")
        if _pre is None:
            _pre = (judge_verdict(_q0g) or judge_arith(_q0g) or judge_convert(_q0g)
                    or judge_geometry(_q0g))
    elif "【多选题】" in content:
        _opts = _extract_options(content)[1]
        _pre = multi_arith(clean_latex(_opts) if "\\" in _opts else _opts)
    elif "【单选题】" in content:
        _dstem, _dopts = _extract_options(content)
        # 纯题干（不含选项）供本地算术用，避免选项里的数字（"-1 开始"、"Top-5"）被误当算式
        _dstem_g = clean_latex(_dstem) if "\\" in _dstem else _dstem
        if "\\" in _dstem:
            _dstem_g = re.sub(r"\s*([+\-*/×÷])\s*", r"\1", _dstem_g)
        # 不定积分：逐选项求导验证，唯一匹配才出字母（多解/等价选项放弃交模型）
        if antideriv_letter is not None and "不定积分" in content:
            _iv = antideriv_letter(content, _dopts)
            if _iv is not None:
                print(f"[本地积分] 求导验证唯一命中，答案 {_iv}")
                audit_hit(content, _iv, "本地积分")
                return _iv, "本地积分"
        # 求导函数：对题干函数求导，逐选项符号等价匹配，唯一才出字母
        if deriv_letter is not None and re.search(r"导数|f'|y'", content):
            _dl = deriv_letter(content, _dopts)
            if _dl is not None:
                print(f"[本地求导] 符号匹配唯一命中，答案 {_dl}")
                audit_hit(content, _dl, "本地求导")
                return _dl, "本地求导"
        # 偏导/全微分：对 z=... 求符号偏导或全微分，逐选项匹配，唯一才出字母
        if partial_letter is not None and re.search(r"∂|偏导|全微分", content):
            _pl = partial_letter(content, _dopts)
            if _pl is not None:
                print(f"[本地偏导] 符号匹配唯一命中，答案 {_pl}")
                audit_hit(content, _pl, "本地偏导")
                return _pl, "本地偏导"
        # 确定性事实表：数据驱动的概念题（malloc/可采纳/核函数等），唯一选项命中才出字母
        _sf = _single_fact_letter(content, _dopts)
        if _sf is not None:
            print(f"[本地事实] 单选事实命中，答案 {_sf}")
            audit_hit(content, _sf, "本地事实")
            return _sf, "本地事实"
        # 微分方程：按通解结构匹配唯一选项
        if ode_letter is not None and ("微分方程" in content or "通解" in content):
            _ol = ode_letter(content, _dopts)
            if _ol is not None:
                print(f"[本地微分方程] 通解结构命中，答案 {_ol}")
                audit_hit(content, _ol, "本地微分方程")
                return _ol, "本地微分方程"
        # 栈输出序列：模拟进/出栈，判定每个选项是否合法，唯一才出字母
        if re.search(r"进\s*[栈钱]", content) and re.search(r"出\s*[栈钱]", content):
            _sl = _stack_seq_letter(content, _dopts)
            if _sl is not None:
                print(f"[本地栈序列] 模拟判定唯一命中，答案 {_sl}")
                audit_hit(content, _sl, "本地规则")
                return _sl, "本地规则"
        # 单选里的算式/单位/百分数题（"计算 22+33 等于多少"）：用纯题干本地算出数值再映射字母
        # 页面置换缺页次数优先：题干里一串连写页码会被通用算术"盲算"，这里先按 FIFO/LRU 精确模拟
        if "缺页" in content and os_page_faults is not None:
            try:
                _pv = os_page_faults(_dstem_g)
            except Exception:
                _pv = None
            if _pv is not None:
                _pa = _map_value_to_option(str(_pv), _dopts)
                if _pa is not None:
                    audit_hit(content, _pa, "本地扩展")
                    return _pa, "本地扩展"
        # C 语言整数除法考点（选项里整数商和小数商并存）：直接取整数商，优先于普通算术
        _sv = _div_int_quotient(_dstem_g, _dopts)
        if _sv is None:
            _sv = (age_value(_dstem_g) or clock_diff_value(_dstem_g) or blank_arith(_dstem_g)
                   or convert_value(_dstem_g) or percent_value(_dstem_g) or var_value(_dstem_g)
                   or equation_value(_dstem_g) or linear2_value(_dstem_g)
                   or geometry_value(_dstem_g))
        if _sv is not None:
            _pre = _map_value_to_option(_sv, _dopts)
        if _pre is None:
            # 新题守卫：十进制位运算/二叉树反向/二元关系/Amdahl，本地精确算
            _pre = _newgen_guard(content, _dopts)
        if _pre is None:
            # 英语语法守卫：冠词/介词搭配/词形/不规则动词/主谓一致，规则判定唯一才出字母
            _pre = eng_solve(content)
    else:
        _pre = (age_value(_q0g) or clock_diff_value(_q0g) or multi_blank_value(_q0g)
                or blank_arith(_q0g) or convert_value(_q0g) or percent_value(_q0g)
                or var_value(_q0g) or equation_value(_q0g) or linear2_value(_q0g)
                or geometry_value(_q0g))
        if _pre is None:
            # 英语填空题（"写出 go 的过去式"这类）：文字答案直接给
            _pre = eng_blank(content)
    if _pre is not None:
        print(f"[本地算术] 命中，答案 {_pre}")
        audit_hit(content, _pre, "本地算术")
        return _pre, "本地算术"

    # 第十二轮专项策略（放在题库/模型之前）：反向选择题逐项判定、判断题绝对化词前置核查、
    # 多选期望收益决策。只在本地规则有明确依据时出手；与题库冲突时标低置信并保留两条结论。
    _strategy = _strategy_answer(content)
    if _strategy is not None:
        print("[专项策略] 命中(%s)，答案 %s" % (_strategy.get("source"), _strategy.get("answer")))
        audit_hit(content, _strategy["answer"], "本地规则")
        return _strategy["answer"], _strategy["source"]

    # 跨量纲伪问题（米→平方米、升→千克、小时→米）：两个单位都已知但物理量族不同、根本不可换算。
    # 模型识别不了会硬答，且双模型一致会把错误当高置信写进记忆，这里直接放弃：不抢答、不写记忆
    if incompatible_convert(_q0):
        print("[本地规则] 跨量纲不可换算，放弃作答")
        return "", "跨量纲放弃"

    # 本地扩展计算（calc_extra）：数据结构/概率/网络/物理里答案唯一、可验算的分支，
    # 放在题库与模型之前：命中就本地出答案，零网络零成本；解析不确定返回 None 继续走原流程。
    if solve_extra is not None:
        try:
            _er = solve_extra(_q0)
        except Exception:
            _er = None
        if _er is not None:
            _ev, _etag = _er
            if "【填空题】" in content:
                _eans = str(_ev)
            else:
                _eans = _map_value_to_option(str(_ev), _extract_options(content)[1])
                if _eans is None:
                    # 纯文字答案（如 "A 类"）走文字映射；该函数返回索引，转成字母
                    _eidx = _map_text_to_option(str(_ev), _extract_options(content)[1])
                    if _eidx is not None:
                        _eans = chr(65 + _eidx)
            if _eans is not None:
                print(f"[本地扩展] 命中 {_etag}，答案 {_eans}")
                audit_hit(content, _eans, "本地扩展")
                return _eans, "本地扩展"

    # 第零步：题库精确键优先（题干+选项归一化全等）。
    # 长文/阅读型例外：这类题在题库里错位率最高，一律不采信，只打一行日志后走原文+模型。
    # 注意 #296 不在此列——它题干短、原文在库里，按短题干题库优先处理。
    _stem0, options = _extract_options(content)
    _long_q = _is_long_question(content, _stem0)
    if _long_q:
        _bank_refuse_long(_stem0, options)
    # 经注册表调用 local_bank：开关与优先级都由 providers_config 驱动，不在 decide 里硬编码
    _exact = None if _long_q else _provider_answer("local_bank", content)
    if _exact:
        print(f"[题库] 精确键命中（题干+选项归一化全等），直接采用题库答案 {_exact}")
        if "【判断题】" in content:
            _exact = _normalize_judge(_exact) or _exact
        return _exact, "题库·精确键"

    # 第一步：先问免费题库（tikuAdapter 聚合多个题库），搜到原题标准答案直接用
    math = is_math(content)
    # 纯数值数学题（选项全是数字）跳过题库：动态数字在题库里几乎只有相似题、易错位，
    # 而模型对数值比较/计算可靠；其余题型仍坚持题库优先
    # 英语长阅读同样跳过题库：题库在长文题上错位严重（命中 77 道仅对 30），模型实测 94%
    # 注意：这里挡的只是"拿长文本去相似/模糊匹配"，精确键命中已在上面先返回
    if ((math and _all_numeric_options(options)) or ("【多选题】" in content)
            or _is_eng_reading(content)):
        if "【多选题】" in content:
            print("[题库] 多选题统一走模型逐选项推理，避免题库部分答案合法但漏选")
        elif _is_eng_reading(content):
            pass        # 长文题拒绝采信的那一行日志已在第零步统一打过，这里不重复
        else:
            print("[题库] 纯数值数学题，跳过题库直接走模型分步推理")
    else:
        try:
            hit = _provider_answer("tiku", content)
            if hit:
                # 单源弱证据单选题库命中：让双模型独立复核，仅在两模型一致且与题库不同时覆盖，
                # 防止单源题库硬错误（如把显示器误作输入设备）稳定带偏；
                # 多源一致、判断/多选、模型分歧或失败都维持原题库答案
                if (options and "【单选题】" in content and
                        len(_tiku_distinct_texts(content)) == 1):
                    override = _model_overrides_single_tiku(content, hit, options)
                    if override:
                        print(f"[题库] 单源答案 {hit} 与双模型一致答案 {override} 冲突，改采模型（来源=模型复核覆盖题库）")
                        # 模型复核推翻题库后，来源不再算题库；清掉本题的单源 meta，
                        # 避免被后续分支误当成“题库多源命中”，也避免污染下一题。
                        _take_tiku_meta()
                        return override, "模型复核覆盖题库"
                print(f"[题库] 命中: {hit}")
                hit = _unwrap_scalar(hit) or hit
                # 判断题与模型路径保持一致：归一化成“对/错”，避免题库原文“正确/错误”直接外发
                if "【判断题】" in content:
                    hit = _normalize_judge(hit) or hit
                    # 免费题库对含否定词的判断题容易给反向答案：若本地课程规则能确定判对错，以规则为准
                    if subject_kb is not None:
                        try:
                            _kb_j = subject_kb.local_answer(_stem0, options, "judge")
                        except Exception:
                            _kb_j = None
                        if _kb_j and _kb_j != hit:
                            print(f"[题库] 判断题答案 {hit} 与本地课程规则 {_kb_j} 冲突，改采本地规则")
                            _take_tiku_meta()
                            return _kb_j, "本地课程规则覆盖题库"
                hit = _festival_fix(hit, content)
                meta = _take_tiku_meta()
                if meta:
                    return hit, "题库·%d/%d源" % (meta["agree"], meta["total"])
                return hit, "题库"
        except Exception as e:
            print(f"[题库] 未命中/服务不可用: {e}")
    is_judge = "【判断题】" in content
    is_multi = "【多选题】" in content
    is_single = "【单选题】" in content
    has_choice = bool(options) or is_single or is_multi
    code_choice = False
    # valid 按实际选项数动态收敛，不再写死 8 字母，超范围答案会被拦截
    if options:
        valid = {chr(ord("A") + i) for i in range(len(options))}
    elif is_single or is_multi:
        valid = set("ABCD")
    else:
        valid = set("ABCDEFGH")
    # 偏难代码本地确定性守卫：模型对这些题稳定答错（3 轮复现），本地能确定就不调用模型
    if is_judge:
        _qv = judge_verdict(parse_question(content)[0])
        if _qv is not None:
            return _qv, "本地规则"
        # 算式判断（"61+5 等于 68，对吗"）：免费模型对多位数进位稳定答错，
        # 且会被题干自带的错误结论锚定；本地算完直接判对错
        _av = judge_arith(parse_question(content)[0])
        if _av is not None:
            return _av, "本地算术"
        _uv = judge_convert(parse_question(content)[0])
        if _uv is not None:
            return _uv, "本地算术"
    if is_single and _is_hard_code(content):
        _hv = hard_single_value(parse_question(content)[0])
        if _hv is not None:
            _letter = _map_value_to_option(_hv, options)
            if _letter is not None:
                audit_hit(content, _letter, "本地规则")
                return _letter, "本地规则"
    # 本地模式（没有 zhipu_key.txt）下模型必然调不通：单选形式的纯数值算术题
    # 如果继续走模型只会拿到空答案，这里先用本地算术算出数值再映射到唯一选项。
    # 有 Key 时不进这个分支，避免影响既有的模型准确率基线。
    if not ZHIPU_KEY and is_single and math and options:
        # 必须用 _extract_options 拆出的题干：parse_question()[0] 在这类输入上会原样
        # 返回含选项行的整段文本，代入算术解析必然失败。
        _q_loc = _stem0
        # 题干常以全角问号/句号收尾，本地算术解析器不认这些尾部标点
        # （实测"2+3×4 等于多少"能算，"2+3×4 等于多少？"返回 None）
        _q_loc = re.sub(r"[？?。！!\s]+$", "", str(_q_loc).strip())
        for _fn in (multi_blank_value, blank_arith, convert_value, percent_value,
                    var_value, equation_value, geometry_value):
            try:
                _lv = _fn(_q_loc)
            except Exception:
                _lv = None
            if _lv is None or isinstance(_lv, (list, tuple, dict)):
                continue
            _ll = _map_value_to_option(_lv, options)
            if _ll:
                audit_hit(content, _ll, "本地算术")
                return _ll, "本地算术"
    # 选项全是算式的多选（"下列算式中计算正确的是"）：本地逐项验算，比模型猜稳
    if is_multi:
        _mv = multi_arith(options)
        if _mv is not None:
            return _mv, "本地算术"
    # 纯算式填空（"计算 78+49 的结果"）：本地直接算，多个空或解析不确定则退回模型
    if not has_choice and not is_judge:
        _q = parse_question(content)[0]
        if not ZHIPU_KEY:
            # 本地模式：填空占位符和尾部标点会让解析器直接放弃
            # （实测 "1+1=____" 算不出，"1+1" 能算；"…等于多少？" 同理）。
            # 只在无 Key 时清洗，有 Key 的既有行为与准确率基线保持不变。
            _q = re.sub(r"[=＝]\s*[_＿]{2,}", "", str(_q))
            _q = re.sub(r"[_＿]{2,}", "", _q)
            _q = re.sub(r"[？?。！!\s]+$", "", _q).strip()
        _mb = multi_blank_value(_q)
        if _mb is not None:
            return _mb, "本地算术"
        _bv = blank_arith(_q)
        if _bv is not None:
            return _bv, "本地算术"
        _cv = convert_value(_q)
        if _cv is not None:
            return _cv, "本地算术"
        _pv = percent_value(_q)
        if _pv is not None:
            return _pv, "本地算术"
        _vv = var_value(_q)
        if _vv is not None:
            return _vv, "本地算术"
        _ev = equation_value(_q)
        if _ev is not None:
            return _ev, "本地算术"
        _gv = geometry_value(_q)
        if _gv is not None:
            return _gv, "本地算术"
    # 《人工智能导论》新题：本地规则/题库/记忆都没命中时，优先交给更强的 DeepSeek，
    # 带教材规范术语与固定结论提示；失败则自动回落到原来的双模型链路，不影响其他题型。
    if ai_tutor is not None and ai_tutor.is_ai_question(content):
        _ai_kind = ("judge" if is_judge else ("multi" if is_multi else
                    ("single" if has_choice else "blank")))
        _ai_local = ai_tutor.local_answer(_stem0, options, _ai_kind)
        if _ai_local:
            print(f"[AI课程] 本地规则命中，答案 {_ai_local}")
            audit_hit(content, _ai_local, "AI课程")
            return _ai_local, "AI课程·本地规则"
        _ai_ans = _ai_deepseek_answer(
            content, _stem0, options, is_judge, is_multi,
            is_single, has_choice, valid)
        if _ai_ans:
            print(f"[AI课程] DeepSeek 命中，答案 {_ai_ans}")
            audit_hit(content, _ai_ans, "AI课程")
            return _ai_ans, "AI课程·DeepSeek"
        print("[AI课程] DeepSeek 未返回可用答案，回退原模型链路")
    # 其他 14 科：只认“题干命中 + 选项字面匹配”的确定性概念/公式，不命中不抢答
    if subject_kb is not None:
        _kb_kind = ("judge" if is_judge else ("multi" if is_multi else
                    ("single" if has_choice else "blank")))
        try:
            _kb_ans = subject_kb.local_answer(_stem0, options, _kb_kind)
        except Exception as _e:
            print("[课程资料] 本地规则异常:", _e)
            _kb_ans = None
        if _kb_ans:
            print(f"[课程资料] 本地规则命中，答案 {_kb_ans}")
            audit_hit(content, _kb_ans, "课程资料")
            return _kb_ans, "课程资料·本地规则"
    if is_multi:
        # 多选（含算术/奇偶多选）始终走逐选项推理，避免被数学判定抢占成单选 CoT
        prompt = build_multi_cot(content)
    elif is_judge:
        # 判断题规则前置：纯陈述句最容易让模型凭印象误判（“13 是质数”实测 6/6 答错）
        prompt = build_judge_cot(content)
    elif has_choice and (is_code(content) or _code_lang(content) or _is_hard_code(content)):
        # 代码类单选（含宏/位域/位运算等偏难题）：按题面真实语言推演，
        # 且必须排在数学分支前——宏、位域题含算术表达式会被 is_math 抢占
        code_choice = True
        prompt = build_code_choice_cot(content, _code_lang(content) or "c")
    elif math:
        prompt = build_cot(content)
    elif has_choice:
        # 长文阅读理解走专门引导（回原文定位+逐选项排除）；其余普通单选仍原样
        prompt = build_reading_cot(content) if _is_reading_passage(content) else content
    elif _is_code_blank(content):
        # 编程填空（题目要求写代码/程序）：必须输出完整代码，不能套用"只给短答案"的普通填空提示
        prompt = build_code_blank_prompt(content)
    else:
        prompt = build_blank_prompt(content)
    _hint = _domain_hint(content)
    if _hint and '按此为准' not in prompt:
        prompt = prompt + '\n补充事实（按此为准）：\n' + _hint
        print('[定向知识] 已追加补充事实')
    raw_x, raw_f = _pair_call(prompt)
    # 空白输出与 None 一样视为失败，走另一个模型兜底，不返回空答案
    if _is_blank(raw_x):
        raw_x = None
    if _is_blank(raw_f):
        raw_f = None
    # 填空题被判成选择题：题干本身不含数字，两个模型却都只回一个 1-5 的序号
    # （如“地球上最大的洋是”被答成“1”），重试一次并要求输出文字答案
    if ("【填空题】" in content) and not re.search(r"\d", _q0):
        _only = [r for r in (raw_x, raw_f) if r is not None]
        if _only and all(re.fullmatch(r"[1-5]", str(r).strip()) for r in _only):
            print("[填空序号] 疑似输出题号，重试一次")
            _p2 = prompt + "\n本题是填空题，只填正确的答案文字（如“太平洋”），绝不能输出 1、2、3 这类序号。"
            raw_x, raw_f = _pair_call(_p2)
            if _is_blank(raw_x):
                raw_x = None
            if _is_blank(raw_f):
                raw_f = None

    def canon_choice(a):
        """多选按字母集合排序去重，使 AC 与 CA 等价；单选正确答案唯一，只取模型首选字母。"""
        if not a:
            return a
        if is_single:
            return str(a).upper()[0]
        if is_multi:
            return "".join(sorted(set(str(a).upper())))
        return a

    def finalize(raw):
        if is_judge:
            # 判断题统一走"先看最终行、再整段兜底"：规则提示下模型通常只吐一个字，
            # 偶尔会带一句说明，此时整段归一化会把说明里的“错误/正确”误当结论。
            ans = _normalize_judge(extract_final(raw))
            if ans:
                return ans
            return _normalize_judge(raw)
        if is_multi:
            # 优先用代码解析的“逐选项结论”机械汇总，避免模型分析对却连写漏项；
            # 解析不到再退回最终行提取字母，并清洗、排序去重；
            # 最后统一过存储设备补救（多选漏 U 盘/硬盘这类实物时补回字母）
            verdict = parse_multi_verdict(raw, valid)
            if verdict:
                return _storage_fix(verdict, content)
            return _storage_fix(canon_choice(_clean_choice(extract_final(raw), valid, options)), content)
        if math and has_choice:
            # 数学单选题：模型可能给字母或数值，统一稳健收敛成合法选项字母。
            # 兜底：模型末尾常连吐两行"答案："，最后一行可能是 "答案：1/4" 这种垃圾，
            # extract_final 会取到它 → 清洗失败 → 误判"双模型均失败"（AI 概念题实测）。
            # 此时回退整段提取字母，已验证能从"第三步：A 是正确描述"里取到 A。
            ans = _resolve_single(extract_final(raw), valid, options)
            if not ans:
                alt = _clean_choice(raw, valid, options)
                # 单选题只认唯一字母：整段提取常把推理里罗列的 A/B/C/D 全抓出来（ABCD），
                # 那比答不出更糟——会被当成答案填进答题框。
                if alt and len(alt) == 1:
                    ans = alt
            return ans
        if math:
            return _fix_remainder(extract_final(raw), content)
        if has_choice:
            return _storage_fix(canon_choice(_clean_choice(raw, valid, options)), content)
        if _is_code_blank(content):
            # 编程填空：代码里 #include/#define 是合法内容，绝不能按 # 拆分清洗
            return _clean_code_answer(raw)
        return _clean_blank_answer(raw, content)

    _example_values = extract_answer_examples(content)

    def _guard_example_candidates(ax, af):
        """填空题答案若照抄题干示例，带警示重问一次；仍照抄的候选作废。"""
        if not _example_values or is_judge or is_multi or has_choice:
            return ax, af
        hit_x = ax is not None and is_example_answer(ax, _example_values)
        hit_f = af is not None and is_example_answer(af, _example_values)
        if not (hit_x or hit_f):
            return ax, af
        print(f"[示例守卫] 候选命中题干示例（FlashX={ax!r}, Flash={af!r}），带警示重问一次")
        retry_prompt = prompt + "\n注意：题干里的“……”只是答案输入格式示例，不是本题答案，请独立计算后按该格式输出真实答案。"
        rx, rf = _pair_call(retry_prompt)

        def _retry(raw):
            if _is_blank(raw):
                return None
            value = finalize(raw)
            if _is_blank(value) or is_example_answer(value, _example_values):
                return None
            return value

        nx, nf = _retry(rx), _retry(rf)
        # 命中示例的一侧必须用重问结果（仍示例则为 None）；原本无输出的一侧
        # 若重问给出了合法非示例答案也要补上；原本已有合法答案的一侧保持原值。
        if hit_x or ax is None:
            ax = nx
        if hit_f or af is None:
            af = nf
        print(f"[示例守卫] 重问结果：FlashX={nx!r}, Flash={nf!r}；仍为示例的候选已作废")
        return ax, af

    def compare_key(a):
        # 数学多空保留 # 分隔符，仅去空白；其余用 norm（去标点/分隔符）
        if math:
            return re.sub(r"\s+", "", str(a)).upper()
        return norm(a)

    def _deepseek_guard(phase):
        """最后保险：前面所有免费手段都没给出结论时，让 DeepSeek 独立答一次。
        只在两处调用：①双模型均失败；②分歧且投票/言溪都无结论。
        题库命中、本地算、双模型一致这三条主路径永远走不到这里，日常零成本。
        未配置 deepseek_key.txt 时 enabled() 为 False，行为与之前完全一致。
        末端固定 15 秒：前面模型阶段最多 100 秒，合计 115 秒仍在 OCS 的 120 秒上限内。"""
        if deepseek_fallback is None:
            return None
        try:
            if not deepseek_fallback.enabled():
                return None
        except Exception:
            return None
        if _is_code_blank(content):
            mt = 1600
        elif is_multi:
            mt = 900
        elif math:
            mt = 900
        else:
            mt = 400
        try:
            print(f"[DeepSeek] {phase}触发最后保险（估费≤"
                  f"{deepseek_fallback.estimate_cost(prompt, mt):.4f} 元）")
            raw = deepseek_fallback.ask(prompt, timeout=15, max_tokens=mt)
        except Exception as e:
            print("[DeepSeek] 调用异常:", e)
            return None
        if _is_blank(raw):
            print("[DeepSeek] 无输出，按失败处理")
            return None
        ans = finalize(raw)
        if _is_blank(ans):
            print("[DeepSeek] 输出无法解析成答案，按失败处理")
            return None
        print(f"[DeepSeek] {phase}给出答案 {ans!r}")
        return ans

    # 单个模型失败时用另一个兜底；兜底结果仍为空/非法则当双失败，绝不返回 None
    ans_x = None if _is_blank(raw_x) else finalize(raw_x)
    ans_f = None if _is_blank(raw_f) else finalize(raw_f)
    # 清洗后仍无有效答案（如超范围字母）视为该模型失败
    if _is_blank(ans_x):
        ans_x = None
    if _is_blank(ans_f):
        ans_f = None
    # 填空题答案不得照抄题干里的“如下输入/示例”串（Q8）。先统一收敛，再做守卫，
    # 覆盖双模型一致、单模型兜底和复核投票之前的所有采用路径。
    ans_x, ans_f = _guard_example_candidates(ans_x, ans_f)
    if ans_x is None and ans_f is None:
        _ds = _deepseek_guard("双模型答案均无效")
        if _ds is not None:
            return _ds, "DeepSeek兜底"
        return "无法确定", "双模型均失败"
    if ans_x is None:
        return ans_f, "Flash兜底"
    if ans_f is None:
        return ans_x, "FlashX(Flash失败)"
    # 编程填空 full 模式自查：两个模型都没给完整程序时，加强提示重试一轮
    if (_is_code_blank(content) and _code_blank_mode(content) == "full"
            and not (_looks_like_program(ans_x) and _looks_like_program(ans_f))):
        print("[编程填空] 答案不是完整程序，加强提示重试")
        r2x, r2f = _pair_call(_code_blank_retry_prompt(content))
        if not _is_blank(r2x):
            a = _clean_code_answer(r2x)
            if _looks_like_program(a):
                ans_x = a
        if not _is_blank(r2f):
            a = _clean_code_answer(r2f)
            if _looks_like_program(a):
                ans_f = a
        lx, lf = _looks_like_program(ans_x), _looks_like_program(ans_f)
        if lx and not lf:
            return ans_x, "编程填空重试"
        if lf and not lx:
            return ans_f, "编程填空重试"
    nx, nf = compare_key(ans_x), compare_key(ans_f)
    print(f"[对比] 数学={math} FlashX={ans_x!r} Flash={ans_f!r} 一致={nx==nf}")
    if nx == nf:
        # 【2026-11-26 修正】不能返回结论词"一致"，它会被当成来源写进审计，
        # 整晚 1185 条来源因此失真。这里明确标注真实来源：两个模型给出相同答案。
        return ans_x, "模型一致"
    # 数学题或代码单选题分歧：两个模型再各答一次，共 4 票多数投票
    # （弱模型单次会随机错，代码题按规则推演也可能一次偏一种错法，多票更稳）
    if math or code_choice:
        print("[复核] 答案分歧，两个模型再各答一次进行投票")
        raw_x2, raw_f2 = _pair_call(prompt)
        votes, vote_raw = [], []
        for a in (ans_x, ans_f):
            k = compare_key(a)
            votes.append(k)
            vote_raw.append((k, a))
        for raw2 in (raw_x2, raw_f2):
            if _is_blank(raw2):
                continue
            # 与前两票口径一致：统一走 finalize 收敛（数学单选得到纯字母，填空得到数值），
            # 避免带括号的新格式让同一答案产生不同投票键
            a = finalize(raw2)
            if _is_blank(a):
                continue
            k = compare_key(a)
            votes.append(k)
            vote_raw.append((k, a))
        key, cnt = _majority(votes)
        print(f"[复核] 投票={votes} 多数={key} ({cnt}票)")
        if key is not None:
            # 返回该票的原始文本（保留 # 等多空分隔符），而不是归一化后的键
            for k, a in vote_raw:
                if k == key:
                    return a, "复核投票"
    # 文科分歧，或数学复核平票：言溪“站队”仲裁
    try:
        yx = _provider_answer("yanxi", content, ProviderContext(qtype=qtype))
        if yx:
            if math:
                yx = clean_latex(yx)
            elif is_judge:
                yx = _normalize_judge(yx) or yx
            elif has_choice:
                cleaned = _clean_choice(yx, valid, options)
                if cleaned:
                    yx = canon_choice(cleaned)
            ny = compare_key(yx)
            print(f"[言溪] 仲裁={yx!r}")
            if ny == nx or ny == nf:
                return yx, "言溪仲裁"
            print("[言溪] 三方答案均不同，不采纳")
    except Exception as e:
        print(f"[言溪] 失败: {e}")
    # 标准档最后保险：所有免费仲裁都没结论（言溪未配/失败/三方全不同）时，DeepSeek 当裁判长。
    # 与任一模型一致 → 标"DeepSeek确认"（提高置信，不算推翻）；都不同 → 标"DeepSeek仲裁"并采纳。
    _ds = _deepseek_guard("仲裁未决")
    if _ds is not None:
        nds = compare_key(_ds)
        if nds == nx or nds == nf:
            return _ds, "DeepSeek确认"
        print("[DeepSeek] 与两个模型答案都不同，按标准档采纳")
        return _ds, "DeepSeek仲裁"
    return ans_x, "退回FlashX"

def _audit_clean(value, limit=200):
    """审计字段单行化/转义；不含 body/token，仅用于 Host/Origin/path 等边界字段。"""
    try:
        text = str(value if value is not None else "")
    except Exception:
        text = ""
    return text.encode("unicode_escape").decode("ascii", "replace").replace(" ", "_")[:limit]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _cors_origin(self):
        origin = self.headers.get("Origin")
        if origin and _origin_allowed(origin):
            return origin
        return None

    def _send(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        origin = self._cors_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _client_ip(self):
        try:
            return str(self.client_address[0])
        except Exception:
            return ""

    def _auth_audit(self, result, kind, action="", path=None, rate=0):
        """写一条鉴权审计；绝不记录 token、请求体或题目内容。"""
        try:
            path = path if path is not None else (self.path or "/").split("?")[0]
            origin = self.headers.get("Origin") or "none"
            host = self.headers.get("Host") or "-"
            rid = getattr(self, "_ocs_auth_rid", "")
            if not rid:
                rid = secrets.token_hex(4)
                self._ocs_auth_rid = rid
            line = "%s [relay] rid=%s ip=%s host=%s origin=%s path=%s action=%s kind=%s result=%s ext_policy=%s rate=%d\n" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), rid, _audit_clean(self._client_ip(), 64),
                _audit_clean(host, 200), _audit_clean(origin, 300), _audit_clean(path, 300),
                _audit_clean(action or "-", 120), _audit_clean(kind, 40), result,
                "allow_all" if _extension_allow_all() else "allowlist", int(bool(rate)))
            with _SECURITY_LOCK:
                _rotate_write(SECURITY_LOG, SECURITY_LOG_MAX, line)
        except Exception:
            pass

    def _rate_blocked(self):
        try:
            return _auth_limiter(self.server).blocked(self._client_ip())
        except Exception:
            return False

    def _note_auth_fail(self):
        try:
            _auth_limiter(self.server).fail(self._client_ip())
        except Exception:
            pass

    def _rate_deny(self, action="", path=None):
        self._auth_audit("deny", "rate", action=action, path=path, rate=1)
        self._send({"error": "请求过于频繁，请稍后重试"}, code=429)

    def _deny_origin(self, action="", path=None):
        origin = self.headers.get("Origin")
        kind = "ext" if _extension_origin_id(origin) is not None else "origin"
        self._note_auth_fail()
        self._auth_audit("deny", kind, action=action, path=path)
        self._send({"error": "跨源请求被拒绝"}, code=403)

    def _internal_reject(self, action, started, code, message, kind):
        if kind in ("client", "host", "token", "origin", "ext"):
            self._note_auth_fail()
        self._auth_audit("deny", kind, action=action)
        _wrongbook_cmd_note(failed=True, kind=kind)
        _wrongbook_cmd_log(action, False, started, kind)
        self._send({"ok": False, "error": message, "key": None, "memory_written": False},
                   code=code)

    def _handle_internal_wrongbook(self, path):
        """本机独占的错题本命令入口：校验通过后只做协议转换，再调用 WrongBook。"""
        action = path.rsplit("/", 1)[-1]
        started = time.perf_counter()
        client = self.client_address[0] if self.client_address else ""
        if not _internal_client_ok(client):
            self._internal_reject(action, started, 403, "只允许本机回环客户端", "client")
            return
        if not _host_allowed(self.headers.get("Host")):
            self._internal_reject(action, started, 403, "Host 必须是本机地址", "host")
            return
        if not _token_ok(self.headers.get("X-OCS-Token")):
            self._internal_reject(action, started, 401, "缺少或错误的本机 token", "token")
            return
        if not _origin_allowed(self.headers.get("Origin")):
            okind = "ext" if _extension_origin_id(self.headers.get("Origin")) is not None else "origin"
            self._internal_reject(action, started, 403, "跨源请求被拒绝", okind)
            return
        if action not in _INTERNAL_WRONGBOOK_ACTIONS:
            self._internal_reject(action, started, 404, "未知的内部错题本动作", "action")
            return
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except (TypeError, ValueError):
            self._internal_reject(action, started, 400, "Content-Length 非法", "length")
            return
        if length < 0:
            self._internal_reject(action, started, 400, "Content-Length 不能为负", "length")
            return
        if length > MAX_BODY:
            remain = min(length, DRAIN_MAX)
            try:
                self.connection.settimeout(3.0)
                while remain > 0:
                    chunk = self.rfile.read(min(65536, remain))
                    if not chunk:
                        break
                    remain -= len(chunk)
            except Exception:
                pass
            self._internal_reject(action, started, 413, "请求体过大，上限 %d 字节" % MAX_BODY, "size")
            return
        self.connection.settimeout(10.0)
        try:
            raw = self.rfile.read(length) if length else b""
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("JSON 顶层必须是对象")
        except Exception:
            self._internal_reject(action, started, 400, "请求体不是合法的 JSON 对象", "json")
            return
        result = _wrongbook_internal_result(action, payload)
        ok = bool(result.get("ok"))
        _wrongbook_cmd_note(failed=not ok, kind="business" if not ok else "")
        _wrongbook_cmd_log(action, ok, started, "ok" if ok else "business")
        self._auth_audit("allow", "ok" if ok else "business", action=action)
        self._send(result, code=200)

    def do_GET(self):
        path = (self.path or "/").split("?")[0].rstrip("/").lower()
        if self._rate_blocked():
            self._rate_deny(path=path)
            return
        if not _host_allowed(self.headers.get("Host")):
            self._note_auth_fail()
            self._auth_audit("deny", "host", action="read", path=path)
            self._send({"error": "Host 必须是本机地址"}, code=403)
            return
        if not _origin_allowed(self.headers.get("Origin")):
            self._deny_origin(action="read", path=path)
            return
        if path == "/_internal" or path.startswith("/_internal/"):
            self._send({"error": "内部命令只接受 POST"}, code=405)
            return
        if path in ("/shutdown", "/stop", "/quit"):
            self._send({"error": "关闭接口只接受 POST 且需要本机 token"}, code=405)
            return
        # bind 供面板/排障确认实际绑定面（#285）：默认恒为 127.0.0.1
        self._send({"status": "ok", "service": "OCS小管家", "port": PORT, "bind": BIND_HOST,
                    "mode": "full" if ZHIPU_KEY else "local", "queues": queue_snapshot(),
                    "wrongbook_cmd": wrongbook_cmd_snapshot()})

    def do_OPTIONS(self):
        path = (self.path or "/").split("?")[0]
        if self._rate_blocked():
            self._rate_deny(action="options", path=path)
            return
        if not _host_allowed(self.headers.get("Host")):
            self._note_auth_fail()
            self._auth_audit("deny", "host", action="options", path=path)
            self._send({"error": "Host 必须是本机地址"}, code=403)
            return
        origin = self.headers.get("Origin")
        if not _origin_allowed(origin):
            self._deny_origin(action="options", path=path)
            return
        req_method = (self.headers.get("Access-Control-Request-Method") or "").upper()
        if req_method and req_method not in ("GET", "POST", "OPTIONS"):
            self._auth_audit("deny", "action", action="options", path=path)
            self._send({"error": "预检方法不在白名单内"}, code=403)
            return
        requested = self.headers.get("Access-Control-Request-Headers") or ""
        allowed_headers = {"content-type", "x-ocs-token"}
        bad = [h.strip() for h in requested.split(",")
               if h.strip() and h.strip().lower() not in allowed_headers]
        if bad:
            self._auth_audit("deny", "action", action="options", path=path)
            self._send({"error": "预检请求头不在白名单内"}, code=403)
            return
        self.send_response(204)
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-OCS-Token")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_POST(self):
        content = None
        _strategy = None
        try:
            path = (self.path or "/").split("?")[0].rstrip("/").lower()
            if self._rate_blocked():
                self._rate_deny(action="post", path=path)
                return
            if path == "/_internal" or path.startswith("/_internal/"):
                self._handle_internal_wrongbook(path)
                return
            if not _host_allowed(self.headers.get("Host")):
                self._note_auth_fail()
                self._auth_audit("deny", "host", action="post", path=path)
                self._send({"error": "Host 必须是本机地址"}, code=403)
                return
            if not _origin_allowed(self.headers.get("Origin")):
                self._deny_origin(action="post", path=path)
                return
            if path in ("/shutdown", "/stop", "/quit"):
                host = (self.client_address[0] if self.client_address else "")
                if host not in ("127.0.0.1", "::1"):
                    self._note_auth_fail()
                    self._auth_audit("deny", "client", action="shutdown", path=path)
                    self._send({"error": "只允许本机关闭"}, code=403)
                    return
                if not _token_ok(self.headers.get("X-OCS-Token")):
                    self._note_auth_fail()
                    self._auth_audit("deny", "token", action="shutdown", path=path)
                    self._send({"error": "缺少或错误的本机 token"}, code=401)
                    return
                self._auth_audit("allow", "ok", action="shutdown", path=path)
                self._send({"status": "closing", "service": "OCS小管家", "port": PORT})
                threading.Thread(target=_request_shutdown, args=("HTTP POST /shutdown",), daemon=True).start()
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
            except (TypeError, ValueError):
                self._send({"error": "Content-Length 非法"}, code=400)
                return
            if length < 0:
                self._send({"error": "Content-Length 不能为负"}, code=400)
                return
            if length > MAX_BODY:
                # 超限时必须把客户端已发出的数据尽量读完再回 413。
                # 只读 1MB 就关连接，客户端剩余数据会撞上 RST，连 413 都收不到（实测 WinError 10053）。
                remain = min(length, DRAIN_MAX)
                try:
                    self.connection.settimeout(3.0)
                    while remain > 0:
                        chunk = self.rfile.read(min(65536, remain))
                        if not chunk:
                            break
                        remain -= len(chunk)
                except Exception:
                    pass
                self._send({"error": "请求体过大，上限 %d 字节（真实题目不会这么长）" % MAX_BODY}, code=413)
                return
            self.connection.settimeout(10.0)
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("JSON 顶层必须是对象")
                content = payload["messages"][0]["content"]
            except Exception:
                self._send({"error": "请求体不是合法的答题 JSON"}, code=400)
                return
            if not isinstance(content, str):
                content = str(content)  # 非字符串统一转字符串，避免下游正则崩溃
            self._auth_audit("allow", "ok", action="answer", path=path)
            qtype = payload.get("model", "unknown")
            # 题型来自题库配置的 two 个可能位置：
            #   1) model 字段——本仓库的 ocs_relay_config.json 就是 "model": env.type（实测传的就是题型）
            #   2) type 字段——别的接入方式可能单独传
            # 两者都认。model 里像 "gpt-4" 这种不在题型词表里的值自然被忽略，不会误判。
            _TYPE_PREFIX = {"single": "【单选题】", "multiple": "【多选题】",
                            "judgement": "【判断题】", "completion": "【填空题】"}
            _raw_type = payload.get("type") or payload.get("model")
            _qp = _TYPE_PREFIX.get(str(_raw_type or "").strip().lower())
            if _qp and not re.search(r"【(单选题|多选题|判断题|填空题)】", content):
                content = _qp + "\n" + content
            # 入口先统一还原图片公式：后续体检、记忆键与 decide 都基于还原后的题面
            content, _img_total, _img_ok = restore_images_for_request(content)
            if _img_total:
                print(f"[识图] 还原公式图片 {_img_ok}/{_img_total} 张")
            t0 = time.time()
            if not DECIDE_SLOTS.acquire(timeout=60):
                self._send({"error": "服务繁忙：同时排队的题目过多，请稍后重试"}, code=500)
                return
            budget_start()
            _mem_stem, _mem_opts = _extract_options(content)
            _uncertain = None
            _content_decide = content
            # 入口体检：缺图 / OCR 切碎 / 截断 / 选项缺失。不阻断作答，只拦"写记忆"。
            _health = stem_health(content, qtype)
            if _img_total and _img_ok < _img_total:
                if "image_unrecognized" not in _health["flags"]:
                    _health["flags"].append("image_unrecognized")
                _health["ok"] = False
                _health["reason"] = ",".join(_health["flags"])
            if not _health["ok"]:
                print("[完整性] 标记=%s，本题不写记忆（仍照常作答）" % _health["reason"])
            try:
                _mem_hit = None
                _uncertain = None
                _content_decide = content
                # 第十二轮专项策略优先：命中时不再走记忆/题库/模型，也不自动写记忆；
                # 冲突说明保留在 _strategy["conflict_note"] 中，出口带低置信标记。
                _strategy = _strategy_answer(content)
                if _strategy is not None:
                    print("[专项策略] 命中(%s)，答案 %s" % (_strategy.get("source"), _strategy.get("answer")))
                if _strategy is None and answer_memory is not None:
                    try:
                        _mem_hit = answer_memory.recall(_mem_stem, _mem_opts)
                    except Exception as e:
                        print("[记忆] 查询失败:", e)
                _exact = None
                _long_q = _is_long_question(content, _mem_stem)
                if _strategy is not None:
                    pass
                elif _mem_hit is None and _long_q:
                    # 长文/阅读型：入口处就不采信题库，交给 decide 走原文+模型
                    # （拒绝采信的那一行日志由 decide 统一打，避免同一题打两行）
                    pass
                elif _mem_hit is None:
                    # 短题干题库精确键优先：题干+选项归一化键全等就直接用题库答案
                    # （#296 走的就是这条路：题干短、原文在库里，不因"能查出原文"而改判）
                    try:
                        # 与 decide 同一入口：local_bank 被关掉时这里同样拿不到答案，自动回退原链路
                        _exact = _provider_answer("local_bank", content)
                    except Exception as e:
                        _exact = None
                        print("[题库] 精确键查询失败:", e)
                    if _exact:
                        if _is_judge_q(qtype, content):
                            _exact = _normalize_judge(_exact) or _exact
                        print("[题库] 精确键命中，直接用题库答案 %s（不调模型）" % _exact)
                if (_strategy is None and _mem_hit is None and _exact is None
                        and passage_lookup is not None):
                    # 阅读原文回查：三道闸（题干全等 / 选项集一致 / 原文唯一）全过才拼，
                    # 只影响送给模型的文本，记忆键仍用原始 _mem_stem/_mem_opts，不污染指纹。
                    try:
                        _pg = passage_lookup.lookup(_mem_stem, _mem_opts)
                    except Exception as e:
                        _pg = None
                        print("[阅读] 回查异常:", e)
                    if _pg:
                        if _pg[:80] in content:
                            print("[阅读] 调用方已带原文，不重复拼接")
                        else:
                            _content_decide = passage_lookup.splice_into(content, _pg)
                            print("[阅读] 回查命中原文 %d 字符，已拼入请求" % len(_pg))
                    elif (passage_lookup.looks_like_reading(_mem_stem)
                          and len(content) < 600):
                        # 阅读型但原文既没带、也查不到：照常作答，但标出来让调用方自己判断
                        _uncertain = "阅读型题目未携带原文，本地题库未查到唯一原文"
                        print("[阅读] 本题阅读型、无原文、已标注")
                if _strategy is not None:
                    answer = _strategy["answer"]
                    source = _strategy["source"]
                    if _strategy.get("conflict_note"):
                        _uncertain = _strategy["conflict_note"]
                elif _mem_hit is not None:
                    # 记忆与题库精确键分歧：按来源分层采信（2026-12-15）
                    #   人工判系统对 → 永不被覆盖
                    #   多源一致（≥2 源）→ 可覆盖记忆
                    #   单源 → 只能覆盖低可信记忆（待复核/草稿），高可信（重复/交叉验证）保留
                    _bk = None
                    if not _long_q:
                        try:
                            _bk = _provider_answer("local_bank", content)
                        except Exception:
                            _bk = None
                    if _bk and _is_judge_q(qtype, content):
                        _bk = _normalize_judge(_bk) or _bk
                    if _bk and str(_bk).strip().upper() != str(_mem_hit).strip().upper():
                        _verify = _mem_verify_text(_mem_stem, _mem_opts)
                        _src = _bank_src_count(_mem_stem, _mem_opts)
                        _aset = _bank_answer_set(_mem_stem, _mem_opts)
                        _conflict = len(_aset) > 1
                        _key = _bank_ruler_key(
                            _mem_stem, [_bank_opt_clean(o) for o in _mem_opts]
                        ) if (answer_memory and _mem_opts) else None
                        if _conflict:
                            # 第一道闸：同键多源答案不一致 → 弃权，谁也别盖谁
                            print("[采信] key=%s 同键多源答案不一致（%s），弃权（保留记忆）：%s"
                                  % ((_key or "-")[:12], "/".join(_aset), _mem_hit))
                            _log_calib(_key, _bk, _mem_hit, _mem_hit, _src, _verify,
                                       "abstain_multi_source_conflict", _aset, "abstain")
                            answer, source = _mem_hit, "本地记忆"
                        elif _allow_bank_override(_verify, _src, _conflict):
                            print("[采信] key=%s 原来源=本地记忆(%s，%s) → 新来源=题库·精确键(%d源)，"
                                  "覆盖记忆=是：%s → %s"
                                  % ((_key or "-")[:12], _mem_hit, _verify or "无verify", _src,
                                     _mem_hit, _bk))
                            _log_calib(_key, _bk, _mem_hit, _bk, _src, _verify,
                                       "bank_override", _aset, "override")
                            answer, source = _bk, "题库·精确键"
                        else:
                            _lvl = _mem_trust_level(_verify)
                            _why = ("keep_mem_human" if _lvl == "human"
                                    else "keep_mem_bank_single_src" if _lvl == "bank"
                                    else "keep_mem_high_single_src")
                            print("[采信] key=%s 原来源=本地记忆(%s，%s) ＋ 题库·精确键(%d源，%s)，"
                                  "覆盖记忆=否（保留记忆）：%s"
                                  % ((_key or "-")[:12], _mem_hit, _verify or "无verify", _src, _bk,
                                     _mem_hit))
                            _log_calib(_key, _bk, _mem_hit, _mem_hit, _src, _verify, _why, _aset, "keep")
                            answer, source = _mem_hit, "本地记忆"
                    else:
                        answer, source = _mem_hit, "本地记忆"
                elif _exact is not None:
                    answer, source = _exact, "题库·精确键"
                elif READING_TIMEOUT > 0 and _is_reading_now(_content_decide):
                    # 阅读题限时：双模型+复核投票在长原文上可能拖到 20 秒开外，
                    # 超时立刻降级单模型快答并带 uncertain，不让调用方一直等
                    _r = _decide_with_timeout(_content_decide, qtype, READING_TIMEOUT)
                    if _r is None:
                        answer = _fast_reading_answer(_content_decide, _mem_opts)
                        source = "模型·超时降级"
                        _uncertain = ("阅读题作答超过 %.0f 秒，已降级为单模型快答（不保证正确）"
                                      % READING_TIMEOUT)
                        print("[阅读] 超时降级：%.0fs 预算用尽，单模型快答 = %s"
                              % (READING_TIMEOUT, answer))
                        # 旁路通知：降级意味着这道阅读题的答案不可靠，值得记一笔
                        _notify("timeout_degraded", subject="阅读题超时降级",
                                body="阅读题作答超过 %.0f 秒，已降级为单模型快答并带 uncertain，答案不保证正确。"
                                     % READING_TIMEOUT)
                    else:
                        answer, source = _r
                else:
                    answer, source = decide(_content_decide, qtype, img_meta=(_img_total, _img_ok))
                    # 错题本：系统未答出（空串或“无法确定”）时收录，供后续裁决
                    # stem/opts 一并存下：订正时要拿它们去 answer_memory 定 key，
                    # 比事后从题面文本反解析可靠（题面里常有 "A、B 相互独立" 这种干扰）
                    try:
                        if (not answer) or str(answer).strip() == "无法确定":
                            WRONG_BOOK.add(content, given=str(answer or ""),
                                           reason="未答出", source=source,
                                           stem=_mem_stem, opts=_mem_opts)
                    except Exception:
                        pass
                    if answer_memory is not None:
                        try:
                            # 理科/计算类的模型答案不进记忆：能本地算的交给守卫和引擎实时算，
                            # 避免模型错误（尤其符号变形）被高置信固化；文科/事实类固定答案照常记。
                            # is_science 基于实质 token，能识别变量/运算符/中文理科词，且不误伤英语
                            _mem_skip = (answer_memory.is_science(_mem_stem)
                                         and not str(source).startswith("题库"))
                            if not _health["ok"]:
                                # 题干本身残缺（缺图/OCR/截断）：答案是模型在半盲状态下猜的，
                                # 一旦固化就会长期错下去，所以这条闸在写库前直接拦掉。
                                _mem_skip = True
                                print("[记忆] 跳过写入：题干不完整（%s）" % _health["reason"])
                            if not _mem_skip:
                                # 写侧准入：题库来源的答案必须与尺子一致；
                                # 核不了（尺子未装载/定位不到）就降级成"待复核"，不冒充人审答案
                                _admit = _write_admit(source, _mem_stem, _mem_opts, answer)
                                _mem_ret = (False if _admit == "reject" else
                                            answer_memory.remember(_mem_stem, _mem_opts, answer,
                                                                   source, as_draft=(_admit == "draft")))
                                if _mem_ret is True:
                                    print("[记忆] 已保存可用, 来源:", source)
                                elif _mem_ret == "pending":
                                    # 题库外的题：第一次只记"见过"，不当场生效。
                                    # 第二次再遇到且答案一致才写入（阈值 PEND_NEED=2），
                                    # 这样库里只留真有重复价值的题，不被一次性题目污染。
                                    print("[记忆] 首次见到，只记草稿(等第二次确认), 来源:", source)
                                    if MEM_CROSS:
                                        _mk = answer_memory.fingerprint(_mem_stem, _mem_opts)[0]
                                        _schedule_mem_verify(_mk, _mem_stem, _mem_opts, answer,
                                                             _raw_type or "")
                        except Exception as e:
                            print("[记忆] 写入失败:", e)
            finally:
                budget_clear()
                DECIDE_SLOTS.release()
            # 填空/问答答案最后统一收一道：言溪仲裁直接返回原始串，绕过了 finalize 的清洗，
            # 会出现 "97#97" 这种同一答案写两遍；只收敛"全部段相同"的单空答案，多空不动
            if (answer and "#" in str(answer)
                    and "【判断题】" not in content
                    and "【单选题】" not in content and "【多选题】" not in content):
                answer = _dedup_same_parts(answer, content)
            # 审计抽样覆盖所有路径：守卫/规则在 decide 内部埋点，题库与模型路径在这里埋点，
            # 这样才拿得到"题库有原题"的对照样本，不至于审计永远是"无对照"
            if source not in ("本地算术", "本地规则"):
                # 本地记忆也纳入抽检：以前记忆命中完全绕过审计，库里错了也没人管。
                # 记忆条目只用题库当尺子（tiku_only），题库没这题就不评。
                audit_hit(content, answer, source, tiku_only=(source == "本地记忆"))
            used = time.time() - t0
            print(f"[完成] 来源={source} 耗时={used:.2f}s")
            if answer_counter is not None:
                try:
                    # 须在写本次 debug 块之前 +1，首次初始化的基线才不含当前这题；
                    # 同时把来源标签传进去，让面板的“来源构成”和“今日总数”同口径
                    answer_counter.bump(_LOG_PREFIX, source)
                except Exception:
                    pass
            debug_dump(
                f"时间 {datetime.datetime.now():%Y-%m-%d %H:%M:%S} 题型={qtype} 数学={is_math(content)}\n"
                f"完整性: {_health['reason'] or '正常'}\n"
                f"题目:\n{content}\n采用答案({source}): {answer}  耗时={used:.2f}s"
            )
            # 与 OCS 的接口约定：双模型失败不能再回"无法确定"——它只是一个普通字符串，
            # OCS 会当成真答案填进答题框，比答错更糟。这里回空串，由题库配置的 handler
            # 判空后返回 undefined，让 OCS 走"未搜索到"分支。
            if not str(answer).strip() or str(answer).strip() == "无法确定":
                answer = ""
            # OCS 规定多选答案用 # 分隔（A#C）；纯字母连写（AC）会被它当成一个整体答案，
            # 匹配不到任何选项，所以出口统一转成 # 连接。
            elif "【多选题】" in content and re.fullmatch(r"[A-Ha-h]{2,}", str(answer).strip()):
                answer = "#".join(str(answer).strip().upper())
            resp = {"choices": [{"index": 0, "message": {"role": "assistant", "content": answer}}]}
            if _uncertain:
                # 只新增可选字段：answer 与已有字段的结构/类型都不动，OCS 照旧取
                # choices[0].message.content；会看标记的调用方可以据此提示"补原文"。
                resp["uncertain"] = True
                resp["uncertain_reason"] = _uncertain
            if _strategy is not None:
                # 第十二轮：只加可选字段，不回改 answer 结构；保留逐项依据与冲突双方结论。
                resp["strategy"] = {
                    "name": _strategy.get("strategy"),
                    "source": _strategy.get("source"),
                    "answer": _strategy.get("answer"),
                    "low_confidence": bool(_strategy.get("low_confidence")),
                    "conflict_note": _strategy.get("conflict_note"),
                    "conclusions": _strategy.get("conclusions") or [],
                    "derivation": _strategy.get("derivation") or [],
                }
                if _strategy.get("verdicts"):
                    resp["strategy"]["verdicts"] = _strategy["verdicts"]
                if _strategy.get("option_probabilities"):
                    resp["strategy"]["option_probabilities"] = _strategy["option_probabilities"]
                if _strategy.get("low_confidence"):
                    resp["low_confidence"] = True
            if not _health["ok"]:
                # 显式标记：告诉调用方"这题输入不完整，答案可信度低，需人工确认"。
                # 只加字段、不改 answer，OCS 仍按 choices[0].message.content 取值。
                resp["integrity"] = {"ok": False, "flags": _health["flags"],
                                     "reason": _health["reason"]}
            self._send(resp)
        except Exception as e:
            print("[错误]", e)
            debug_dump(f"[错误] {e}\n原始内容: {content or ''}")
            self._send({"error": str(e)}, code=500)

def port_in_use(port):
    """端口是否已有进程在监听。Windows 允许 SO_REUSEADDR 重复绑定，
    两个进程同时跑会让请求被随机分发（历史上真出现过），所以启动前必须自检。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(1.0)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    except Exception:
        return False
    finally:
        s.close()

if __name__ == "__main__":
    # --host 只给命令行用：安装向导不传，所以从向导起的服务永远只在回环。
    # 对外开放等于无鉴权（/shutdown 仍限本机），这是有意的取舍，横幅里明说。
    import argparse
    _ap = argparse.ArgumentParser(
        description="OCS 智能中转小管家：默认只监听 127.0.0.1:%d。" % PORT)
    _ap.add_argument("--host", default="127.0.0.1", metavar="IPv4",
                     help="绑定地址，仅允许回环地址 127.0.0.1（默认，仅本机）；列表网开放已关闭")
    BIND_HOST = _check_ipv4(_ap.parse_args().host)
    _init_control_token()
    if not ZHIPU_KEY:
        print("【本地模式】没有找到 zhipu_key.txt 或内容为空。")
        print("  现在只启用本地规则、本地计算引擎和题库，不联网、不花钱。")
        print("  想开启双模型仲裁：把智谱 API Key 存成 zhipu_key.txt（包根目录或答题系统目录），重启即可。")
    if port_in_use(PORT):
        print("【已在运行】端口 %d 已经有小管家在监听，本次不重复启动。" % PORT)
        print("要重启的话，先运行「停止小管家」，再重新启动。两个进程同时开会让答案随机来自不同进程。")
        raise SystemExit(0)
    if ZHIPU_KEY:
        _AUDIT_THREAD = threading.Thread(target=_audit_worker, name="ocs-audit", daemon=True)
        _AUDIT_THREAD.start()
        print("审计线程已启动：守卫命中每 %d 次抽 1 次与题库对照，结果写 relay_audit.log" % AUDIT_EVERY)
        _MEMV_THREAD = threading.Thread(target=_memv_worker, name="ocs-memv", daemon=True)
        _MEMV_THREAD.start()
        print("记忆复验线程已启动：模型答案先落草稿，打乱选项独立复验一致才转正")
    else:
        print("本地模式：跳过模型审计与记忆复验线程（两者都要模型答案做对照）")
    print("智能中转小管家已启动：本机访问 http://127.0.0.1:%d" % PORT)
    print("实际绑定地址：%s:%d" % (BIND_HOST, PORT))
    if _extension_allow_all():
        print("【警告】扩展来源宽松模式（不推荐长期使用）：所有浏览器扩展来源都被放行")
    if not _is_loopback(BIND_HOST):
        for _ip in _lan_ips(BIND_HOST):
            print("局域网访问：http://%s:%d" % (_ip, PORT))
        print("【警告】已对局域网开放，控制 token 只是弱保护；对外监听等于无鉴权答题入口")
        print("若其他设备连不上：Windows 防火墙需要放行 TCP %d（或首次弹窗时选“允许访问”）" % PORT)
    print("言溪 token：", "已配置" if read_yanxi_token() else "未配置（分歧时将退回 FlashX）")
    if deepseek_fallback is None:
        print("最后保险 DeepSeek：模块未加载（不影响答题）")
    else:
        st, _, _ = deepseek_fallback.state()
        if st == "就绪":
            print(f"最后保险 DeepSeek：已启用（{deepseek_fallback.MODEL}，仅在双模型失败/仲裁无果时调用一次）")
        else:
            print("最后保险 DeepSeek：未配置 deepseek_key.txt，保持纯零成本模式")
    _SERVER = ThreadingHTTPServer((BIND_HOST, PORT), Handler)
    for _sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None),
                 getattr(signal, "SIGBREAK", None)):
        if _sig is None:
            continue
        try:
            signal.signal(_sig, _on_signal)
        except Exception:
            pass
    print("关闭方式：停止脚本会先 POST 带 token 的 /shutdown，Ctrl+C 也会优雅退出")
    try:
        _SERVER.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        _request_shutdown("Ctrl+C")
    finally:
        _final_flush()
        try:
            _SERVER.server_close()
        except Exception:
            pass
