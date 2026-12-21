# -*- coding: utf-8 -*-
"""第十二轮考试专项策略引擎：反向选择题、判断题绝对化词、多选期望收益决策。

三块能力都遵守同一原则：
1. 规则/词表/评分/置信度全部外置到 `规则/*.json`，读取失败时回落到内置默认表；
2. 只在本地有明确规则与依据时出手，任何不确定情形返回 None，交回原链路；
3. 与题库命中冲突时保留两条结论并标低置信，不静默二选一，也不自动写任何库。
"""
import copy
import json
import os
import re

_HERE = os.path.dirname(os.path.abspath(__file__))
RULES_DIR = os.path.join(_HERE, "规则")
KNOWLEDGE_RULES_FILE = os.path.join(RULES_DIR, "知识规则.json")
ABSOLUTE_WORDS_FILE = os.path.join(RULES_DIR, "绝对化词表.json")
MULTI_CONF_FILE = os.path.join(RULES_DIR, "多选置信规则.json")
MULTI_SCORING_FILE = os.path.join(RULES_DIR, "多选评分.json")

_DEFAULT_KNOWLEDGE_RULES = [
    {
        "id": "R1_perceptron_convergence",
        "名称": "感知机收敛定理（仅线性可分）",
        "题型": ["judgement"],
        "题干含": ["感知机", "期望的输出"],
        "命题含": [],
        "选项含": [],
        "判定": "错",
        "依据": "感知机学习算法仅在线性可分条件下收敛（收敛定理）；线性不可分（如 XOR 异或问题）时不收敛，不能保证对任何输入都得到期望输出，故“任何输入都能得到期望输出”为错。",
    },
    {
        "id": "R2_single_layer_regression",
        "名称": "单层网络可做回归（Adaline/LMS/线性激活）",
        "题型": ["single", "multiple"],
        "题干含": [],
        "命题含": [],
        "选项含": ["不能用于回归任务"],
        "判定": "伪",
        "依据": "单层网络并非不能做回归：改用线性激活（如 Adaline、LMS 线性神经元）即可做线性回归，因此“不能用于回归任务”判伪。",
    },
    {
        "id": "R3_cnn_sparse_structure_vs_activation",
        "名称": "CNN 局部稀疏连接是结构特性，生物神经元稀疏响应是激活特性",
        "题型": ["single", "multiple"],
        "题干含": [],
        "命题含": [],
        "选项含": ["局部稀疏", "生物神经元的稀疏性响应"],
        "判定": "伪",
        "依据": "CNN 的局部/稀疏连接是网络结构特性（局部感受野、稀疏连接）；生物神经元的稀疏响应是激活特性（稀疏激活），二者不等同，故该说法判伪。",
    },
    {
        "id": "R4_bp_hidden_units_not_necessarily_layered",
        "名称": "BP 网络“隐单元必须分层”表述不成立",
        "题型": ["single", "multiple"],
        "题干含": [],
        "命题含": [],
        "选项含": ["隐单元必须分层"],
        "判定": "伪",
        "依据": "BP 网络“隐单元必须分层”的表述不成立：前馈网络含隐层即可构成多层前馈网络，并不要求隐单元必须分层；BP 是误差反向传播学习算法。",
    },
]

_DEFAULT_ABSOLUTE_WORDS = [
    "任何", "一定", "所有", "必须", "绝不", "必然", "完全", "永远",
    "始终", "绝对", "从不", "唯一", "必定", "全都", "一律",
]

_DEFAULT_MULTI_SCORING = {"全对得分": 1.0, "少选得分": 0.5, "错选得分": 0.0}

_DEFAULT_MULTI_CONF = [
    {
        "题干含": ["人工智能发展史", "说法正确"],
        "选项": [
            {"含": ["1986年", "反向传播"], "置信": 0.96,
             "依据": "1986 年 Rumelhart、Hinton、Williams 等提出前馈神经网络反向传播（BP）学习算法，表述正确。"},
            {"含": ["1949年", "赫布"], "置信": 0.95,
             "依据": "1949 年心理学家 Hebb 提出赫布学习规则，表述正确。"},
            {"含": ["1982年", "霍普菲尔德"], "置信": 0.95,
             "依据": "1982 年 Hopfield 提出全连接离散神经网络模型（Hopfield 网络），表述正确。"},
            {"含": ["1958年", "罗森布拉特"], "置信": 0.96,
             "依据": "1958 年 Rosenblatt 提出感知器模型，表述正确。"},
        ],
    },
    {
        "题干含": ["单层感知机", "局限性"],
        "选项": [
            {"含": ["无法解决异或"], "置信": 0.97,
             "依据": "XOR 线性不可分，单层感知机无法求解。"},
            {"含": ["只能处理线性可分"], "置信": 0.97,
             "依据": "单层感知机是线性分类器，只能处理线性可分数据。"},
            {"含": ["没有隐藏层"], "置信": 0.95,
             "依据": "单层感知机没有隐藏层，表示能力有限。"},
            {"含": ["不能用于回归"], "置信": 0.05,
             "依据": "判伪：单层网络换线性激活（Adaline/LMS）可做线性回归，不能判为局限。",
             "规则id": "R2_single_layer_regression"},
        ],
    },
]

_REVERSE_STEM_RE = re.compile(r"错误的是|不正确的是|错误的有|说法错误|表述错误|说法不正确")
_FALSE_VERDICTS = {"伪", "错", "假", "否", "FALSE", "0"}


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _str_list(value):
    if not isinstance(value, list):
        return []
    return [x.strip() for x in value if isinstance(x, str) and x.strip()]


def _norm_rule(entry):
    if not isinstance(entry, dict):
        return None
    rid = entry.get("id")
    basis = entry.get("依据")
    verdict = entry.get("判定")
    if not isinstance(rid, str) or not rid.strip():
        return None
    if not isinstance(basis, str) or not basis.strip():
        return None
    if not isinstance(verdict, str) or not verdict.strip():
        return None
    rule = {
        "id": rid.strip(),
        "名称": str(entry.get("名称", rid)).strip(),
        "题型": _str_list(entry.get("题型")),
        "题干含": _str_list(entry.get("题干含")),
        "命题含": _str_list(entry.get("命题含")),
        "选项含": _str_list(entry.get("选项含")),
        "判定": verdict.strip(),
        "依据": basis.strip(),
    }
    return rule


def load_knowledge_rules(path=None):
    """读取本地知识规则；文件缺失/损坏/无有效规则时回落内置默认表。"""
    data = _read_json(path or KNOWLEDGE_RULES_FILE)
    raw = data.get("规则") if isinstance(data, dict) else data
    if isinstance(raw, list):
        rules = [r for r in (_norm_rule(x) for x in raw) if r]
        if rules:
            return rules
    return copy.deepcopy(_DEFAULT_KNOWLEDGE_RULES)


def rule_is_false(rule):
    return str(rule.get("判定", "")).strip().upper() in _FALSE_VERDICTS


def match_knowledge_rule(stem, option_text="", qtype=None, rules=None, path=None):
    """按“题干含/命题含/选项含/题型”全部满足匹配一条知识规则。"""
    stem = str(stem or "")
    opt = str(option_text or "")
    qtype = str(qtype or "").strip().lower()
    for rule in (rules if rules is not None else load_knowledge_rules(path)):
        if qtype and rule["题型"] and qtype not in rule["题型"]:
            continue
        if rule["题干含"] and not all(k in stem for k in rule["题干含"]):
            continue
        if rule["命题含"] and not all(k in stem for k in rule["命题含"]):
            continue
        if rule["选项含"]:
            if not opt or not all(k in opt for k in rule["选项含"]):
                continue
        return rule
    return None


def load_absolute_words(path=None):
    data = _read_json(path or ABSOLUTE_WORDS_FILE)
    words = None
    if isinstance(data, dict):
        words = data.get("绝对化词", data.get("词"))
    elif isinstance(data, list):
        words = data
    clean = []
    for w in (words if isinstance(words, list) else []):
        if isinstance(w, str) and w.strip() and w.strip() not in clean:
            clean.append(w.strip())
    return clean or list(_DEFAULT_ABSOLUTE_WORDS)


def absolute_word_hits(stem, path=None):
    stem = str(stem or "")
    return [w for w in load_absolute_words(path) if w in stem]


def _norm_bank_answer(answer):
    s = str(answer or "").strip()
    if not s:
        return None
    if s in ("正确", "对", "√", "TRUE", "True", "true", "是"):
        return "对"
    if s in ("错误", "错", "×", "FALSE", "False", "false", "否"):
        return "错"
    up = s.upper().replace("#", "").replace(" ", "")
    if re.fullmatch(r"[A-H]+", up):
        return "".join(sorted(set(up)))
    return s


def _attach_conflict(result, bank_answer):
    bank = _norm_bank_answer(bank_answer)
    result["bank_answer"] = bank
    result["low_confidence"] = False
    result["conflict_note"] = None
    result["conclusions"] = list(result.get("conclusions") or [])
    if bank:
        if bank != str(result.get("answer", "")).strip().upper():
            if result.get("strategy") == "absolute_judgement":
                result["answer"] = str(result.get("answer"))
            result["low_confidence"] = True
            result["conflict_note"] = "公开题库版本为 %s，争议待老师确认" % bank
            result["conclusions"].append({"来源": "公开题库/题库命中", "答案": bank})
            result.setdefault("derivation", []).append(
                "冲突：公开题库版本为 %s，与本地逐项判定 %s 不一致；保留两条结论并标低置信。"
                % (bank, result.get("answer"))
            )
        else:
            result["conclusions"].append({"来源": "公开题库/题库命中", "答案": bank})
    return result


def format_source(result):
    labels = {
        "reverse_choice": "反向判定",
        "absolute_judgement": "绝对化词判定",
        "multi_expected": "期望收益决策",
    }
    name = labels.get(result.get("strategy"), "本地策略")
    if result.get("low_confidence") and result.get("conflict_note"):
        return "%s·低置信(%s)" % (name, result["conflict_note"])
    return name


def attach_bank_answer(result, bank_answer):
    """给已求出的策略结果补上题库冲突信息（低置信标记 + 保留两条结论）。"""
    if result is None:
        return None
    _attach_conflict(result, bank_answer)
    result["source"] = format_source(result)
    return result


def solve_reverse_choice(stem, options, bank_answer=None, rules=None, path=None):
    """反向选择题：四个选项逐项给出真/伪判定与依据，再反向输出唯一“伪”项。"""
    stem = str(stem or "")
    opts = [str(o) for o in (options or [])]
    if len(opts) < 2 or not _REVERSE_STEM_RE.search(stem):
        return None
    if rules is None:
        rules = load_knowledge_rules(path)
    verdicts = []
    for idx, text in enumerate(opts):
        letter = chr(65 + idx)
        rule = match_knowledge_rule(stem, text, qtype="single", rules=rules)
        if rule and rule_is_false(rule):
            verdict, basis, rid = "伪", rule["依据"], rule["id"]
        elif rule:
            verdict, basis, rid = "真", rule["依据"], rule["id"]
        else:
            verdict, basis, rid = "真", "未命中本地错误规则；按教材表述成立（未发现反例）。", None
        verdicts.append({"option": letter, "text": text, "verdict": verdict,
                         "basis": basis, "rule_id": rid})
    false_rows = [v for v in verdicts if v["verdict"] == "伪"]
    if len(false_rows) != 1:
        return None
    answer = false_rows[0]["option"]
    derivation = [
        "%s. %s → %s：%s" % (v["option"], v["text"], v["verdict"], v["basis"])
        for v in verdicts
    ]
    derivation.append("反向选择题：唯一判定为“伪”的选项是 %s，故输出 %s。" % (answer, answer))
    result = {
        "strategy": "reverse_choice",
        "answer": answer,
        "verdicts": verdicts,
        "derivation": derivation,
        "conclusions": [{"来源": "逐选项真伪判定", "答案": answer}],
    }
    _attach_conflict(result, bank_answer)
    result["source"] = format_source(result)
    return result


def solve_absolute_judgement(stem, bank_answer=None, rules=None, words_path=None, path=None):
    """判断题绝对化词检测：命中绝对化词后强制核查前置条件，有规则依据才出“对/错”。"""
    stem = str(stem or "")
    hits = absolute_word_hits(stem, words_path)
    if not hits:
        return None
    if rules is None:
        rules = load_knowledge_rules(path)
    rule = match_knowledge_rule(stem, "", qtype="judgement", rules=rules)
    if not rule:
        return None
    answer = "错" if rule_is_false(rule) else "对"
    basis = "%s 命中绝对化词：%s；已强制核查前置条件。" % (rule["依据"], "、".join(hits))
    result = {
        "strategy": "absolute_judgement",
        "answer": answer,
        "matched_words": hits,
        "rule_id": rule["id"],
        "basis": basis,
        "derivation": [
            "绝对化词命中：%s。" % "、".join(hits),
            "核查前置条件：%s" % rule["依据"],
            "结论：%s。" % answer,
        ],
        "conclusions": [{"来源": "绝对化词前置条件核查", "答案": answer}],
    }
    _attach_conflict(result, bank_answer)
    result["source"] = format_source(result)
    return result


def load_multi_scoring(path=None):
    data = _read_json(path or MULTI_SCORING_FILE)
    if not isinstance(data, dict):
        return dict(_DEFAULT_MULTI_SCORING)
    try:
        full = float(data.get("全对得分", _DEFAULT_MULTI_SCORING["全对得分"]))
        half = float(data.get("少选得分", _DEFAULT_MULTI_SCORING["少选得分"]))
        wrong = float(data.get("错选得分", _DEFAULT_MULTI_SCORING["错选得分"]))
    except (TypeError, ValueError):
        return dict(_DEFAULT_MULTI_SCORING)
    if not (0.0 <= half <= full and 0.0 <= wrong <= full):
        return dict(_DEFAULT_MULTI_SCORING)
    return {"全对得分": full, "少选得分": half, "错选得分": wrong}


def _norm_multi_conf(data):
    raw = data.get("题目") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        stems = _str_list(item.get("题干含"))
        opts = item.get("选项")
        if not stems or not isinstance(opts, list):
            continue
        norm_opts = []
        for o in opts:
            if not isinstance(o, dict):
                continue
            need = _str_list(o.get("含"))
            if not need:
                continue
            try:
                p = float(o.get("置信"))
            except (TypeError, ValueError):
                continue
            if not 0.0 <= p <= 1.0:
                continue
            norm_opts.append({
                "含": need,
                "置信": p,
                "依据": str(o.get("依据", "")).strip(),
                "规则id": str(o.get("规则id", "")).strip() or None,
            })
        if norm_opts:
            out.append({"题干含": stems, "选项": norm_opts})
    return out


def load_multi_conf(path=None):
    data = _read_json(path or MULTI_CONF_FILE)
    conf = _norm_multi_conf(data)
    if conf:
        return conf
    return copy.deepcopy(_DEFAULT_MULTI_CONF)


def expected_multi_score(chosen_mask, probs, scoring):
    """按独立伯努利真值分布，精确计算给定已选集合的期望得分。"""
    n = len(probs)
    total = 0.0
    for true_mask in range(1 << n):
        p_true = 1.0
        for i, p in enumerate(probs):
            p_true *= p if (true_mask >> i) & 1 else (1.0 - p)
        if chosen_mask & ~true_mask:
            gain = scoring["错选得分"]
        elif chosen_mask == true_mask:
            gain = scoring["全对得分"]
        elif chosen_mask and (chosen_mask & true_mask) == chosen_mask:
            gain = scoring["少选得分"]
        else:
            gain = 0.0
        total += p_true * gain
    return total


def optimize_multi_choice(probs, scoring=None):
    """枚举全部候选集合，返回最优选项集合、每个选项加入/不加入期望收益与完整推导。"""
    if not probs:
        return None
    probs = [float(p) for p in probs]
    if any(p < 0.0 or p > 1.0 for p in probs):
        return None
    if len(probs) > 8:
        return None
    scoring = scoring or load_multi_scoring()
    n = len(probs)
    scores = [expected_multi_score(mask, probs, scoring) for mask in range(1 << n)]

    def mask_text(mask):
        return "".join(chr(65 + i) for i in range(n) if (mask >> i) & 1) or "（空）"

    best_mask = max(range(1 << n),
                    key=lambda m: (round(scores[m], 12), m.bit_count(), -m))
    best_answer = "".join(chr(65 + i) for i in range(n) if (best_mask >> i) & 1)
    decisions = []
    for i in range(n):
        with_i = max(scores[m] for m in range(1 << n) if (m >> i) & 1)
        without_i = max(scores[m] for m in range(1 << n) if not ((m >> i) & 1))
        decisions.append({
            "option": chr(65 + i),
            "confidence": round(probs[i], 6),
            "加入最优期望": round(with_i, 6),
            "不加入最优期望": round(without_i, 6),
            "期望收益差": round(with_i - without_i, 6),
            "决策": "加入" if (best_mask >> i) & 1 else "不加入",
        })
    subsets = sorted(
        [{"选项集合": mask_text(m), "期望得分": round(scores[m], 6), "最优": m == best_mask}
         for m in range(1 << n)],
        key=lambda x: (-x["期望得分"], x["选项集合"]),
    )
    derivation = [
        "评分规则：全对 %.2f 分，少选（非空真子集）%.2f 分，错选整题归零 %.2f 分。"
        % (scoring["全对得分"], scoring["少选得分"], scoring["错选得分"]),
        "逐选项置信度：%s" % "，".join(
            "%s=%.2f" % (chr(65 + i), probs[i]) for i in range(n)),
        "最优选项集合：%s，期望得分 %.6f。" % (best_answer, scores[best_mask]),
    ]
    for d in decisions:
        derivation.append(
            "选项 %s：加入最优期望 %.6f，不加入最优期望 %.6f，差值 %+.6f → %s。"
            % (d["option"], d["加入最优期望"], d["不加入最优期望"],
               d["期望收益差"], d["决策"])
        )
    for row in subsets:
        derivation.append("候选集合 %s：期望得分 %.6f%s"
                          % (row["选项集合"], row["期望得分"],
                             "（最优）" if row["最优"] else ""))
    return {
        "best_mask": best_mask,
        "answer": best_answer,
        "expected_score": round(scores[best_mask], 6),
        "option_decisions": decisions,
        "subset_scores": subsets,
        "scoring": scoring,
        "derivation": derivation,
    }


def solve_multi_choice(stem, options, bank_answer=None, conf_path=None, scoring_path=None,
                       rules=None):
    """多选题期望收益决策：需所有选项都有配置置信度，否则返回 None。"""
    stem = str(stem or "")
    opts = [str(o) for o in (options or [])]
    if len(opts) < 2:
        return None
    conf = load_multi_conf(conf_path)
    matched_q = None
    for item in conf:
        if all(k in stem for k in item["题干含"]):
            matched_q = item
            break
    if matched_q is None:
        return None
    probs, option_rows = [], []
    for idx, text in enumerate(opts):
        rule = None
        for cand in matched_q["选项"]:
            if all(k in text for k in cand["含"]):
                rule = cand
                break
        if rule is None:
            return None
        p = rule["置信"]
        basis = rule["依据"]
        # 知识规则明确判伪时，置信度不得高于 0.5（防止配置表写反）
        if rules is None:
            kr = match_knowledge_rule(stem, text, qtype="multiple", path=KNOWLEDGE_RULES_FILE)
        else:
            kr = match_knowledge_rule(stem, text, qtype="multiple", rules=rules)
        if kr and rule_is_false(kr):
            p = min(p, 0.05)
            if not basis:
                basis = kr["依据"]
            rule = dict(rule, 规则id=kr["id"])
        probs.append(p)
        option_rows.append({
            "option": chr(65 + idx),
            "text": text,
            "confidence": round(p, 6),
            "basis": basis,
            "rule_id": rule.get("规则id"),
        })
    opt = optimize_multi_choice(probs, load_multi_scoring(scoring_path))
    if opt is None:
        return None
    answer = opt["answer"]
    result = {
        "strategy": "multi_expected",
        "answer": answer,
        "option_probabilities": option_rows,
        "option_decisions": opt["option_decisions"],
        "subset_scores": opt["subset_scores"],
        "scoring": opt["scoring"],
        "expected_score": opt["expected_score"],
        "derivation": list(opt["derivation"]),
        "conclusions": [{"来源": "多选期望收益决策", "答案": answer}],
    }
    for row in option_rows:
        result["derivation"].insert(
            2 + option_rows.index(row),
            "选项 %s 置信度 %.2f（%s）：%s"
            % (row["option"], row["confidence"], row["basis"], row["text"]),
        )
    _attach_conflict(result, bank_answer)
    result["source"] = format_source(result)
    return result


def solve(stem, options=None, qtype=None, bank_answer=None):
    """统一入口：按题型分发；无明确本地规则时返回 None。"""
    opts = [str(o) for o in (options or [])]
    qt = str(qtype or "").strip().lower()
    if qt in ("judgement", "judge", "判断") or (not qt and opts == ["对", "错"]):
        return solve_absolute_judgement(stem, bank_answer=bank_answer)
    if qt in ("multiple", "multi", "多选"):
        return solve_multi_choice(stem, opts, bank_answer=bank_answer)
    if _REVERSE_STEM_RE.search(str(stem or "")):
        return solve_reverse_choice(stem, opts, bank_answer=bank_answer)
    return None