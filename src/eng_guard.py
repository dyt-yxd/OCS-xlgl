# -*- coding: utf-8 -*-
"""英语语法守卫 v5：v4 基线上补最高级冠词形态、-ed 形容词误判、被动时态线索。

v5 针对 250 道真题盲测暴露的 5 道错题：
1. `one of ____ stone bridges` / `one of ____ buildings`：blank 紧跟 one of 时，选项必须是 `the + 最高级`，
   光秃秃的 `oldest` 直接排除（v4 会选 C 这类漏冠词项）。
2. `still very ____ with me`：形容词槽（very/so/too/quite + ____）不再走一般过去时规则，
   并把 satisfied/tired/pleased 这类 -ed 形容词从「过去式候选」里剔除。
3. `____ by hand when they are ready`：被动时态线索增加「主句里现成的 is/are + 形容词」→ 现在时。
4. `since it ____ 18 years ago`：`since … ____ … 数字 + 时间 + ago` 这一形态判过去被动。

覆盖：冠词、介词搭配、词形（比较级/最高级/复数）、不规则动词（过去式/过去分词）、
主谓一致、副词、一般过去时、完成时/被动、by + 反身代词。判不准一律 None。
"""
import re
from functools import lru_cache

IRREG_COMP = {
    "good": ("better", "best"), "well": ("better", "best"),
    "bad": ("worse", "worst"), "ill": ("worse", "worst"),
    "many": ("more", "most"), "much": ("more", "most"),
    "little": ("less", "least"), "far": ("farther", "farthest"),
    "old": ("older", "oldest"), "late": ("later", "latest"),
}
IRREG_PLURAL = {
    "child": "children", "foot": "feet", "tooth": "teeth", "man": "men",
    "woman": "women", "mouse": "mice", "goose": "geese", "ox": "oxen",
    "knife": "knives", "leaf": "leaves", "life": "lives", "wife": "wives",
    "half": "halves", "shelf": "shelves", "thief": "thieves",
    "wolf": "wolves", "calf": "calves", "loaf": "loaves", "scarf": "scarves",
    "sheep": "sheep", "deer": "deer", "fish": "fish",
    "person": "people", "policeman": "policemen",
}
IRREG_VERB = {
    "go": ("went", "gone"), "see": ("saw", "seen"), "write": ("wrote", "written"),
    "take": ("took", "taken"), "break": ("broke", "broken"), "eat": ("ate", "eaten"),
    "buy": ("bought", "bought"), "read": ("read", "read"), "do": ("did", "done"),
    "have": ("had", "had"), "make": ("made", "made"), "come": ("came", "come"),
    "give": ("gave", "given"), "know": ("knew", "known"), "speak": ("spoke", "spoken"),
    "begin": ("began", "begun"), "drink": ("drank", "drunk"),
    "sing": ("sang", "sung"), "swim": ("swam", "swum"),
    "teach": ("taught", "taught"), "catch": ("caught", "caught"),
    "find": ("found", "found"), "tell": ("told", "told"),
    # v3 扩充（高考/四级高频）
    "fly": ("flew", "flown"), "grow": ("grew", "grown"), "throw": ("threw", "thrown"),
    "drive": ("drove", "driven"), "ride": ("rode", "ridden"), "rise": ("rose", "risen"),
    "fall": ("fell", "fallen"), "feel": ("felt", "felt"), "keep": ("kept", "kept"),
    "sleep": ("slept", "slept"), "leave": ("left", "left"), "meet": ("met", "met"),
    "say": ("said", "said"), "sell": ("sold", "sold"), "send": ("sent", "sent"),
    "spend": ("spent", "spent"), "build": ("built", "built"), "lose": ("lost", "lost"),
    "win": ("won", "won"), "sit": ("sat", "sat"), "stand": ("stood", "stood"),
    "wear": ("wore", "worn"), "choose": ("chose", "chosen"),
    "forget": ("forgot", "forgotten"), "hold": ("held", "held"),
    "hear": ("heard", "heard"), "put": ("put", "put"), "cut": ("cut", "cut"),
    "bring": ("brought", "brought"), "think": ("thought", "thought"),
    "fight": ("fought", "fought"), "hit": ("hit", "hit"), "hurt": ("hurt", "hurt"),
    "let": ("let", "let"), "cost": ("cost", "cost"), "become": ("became", "become"),
    "understand": ("understood", "understood"), "wake": ("woke", "woken"),
    "lend": ("lent", "lent"), "hide": ("hid", "hidden"), "freeze": ("froze", "frozen"),
    # v5 补充（真题里 set up 的过去分词没认出来）
    "set": ("set", "set"), "spread": ("spread", "spread"), "shut": ("shut", "shut"),
}
# 介词搭配：key 是"介词前面的那段词"，必须能唯一定出介词
PREP_PAIRS = [
    # 形容词 + 介词
    ("afraid", "of"), ("fond", "of"), ("proud", "of"), ("full", "of"),
    ("capable", "of"), ("tired", "of"), ("short", "of"), ("aware", "of"),
    ("sure", "of"), ("ashamed", "of"), ("interested", "in"), ("weak", "in"),
    ("rich", "in"), ("experienced", "in"), ("famous", "for"), ("known", "for"),
    ("responsible", "for"), ("ready", "for"), ("fit", "for"), ("suitable", "for"),
    ("sorry", "for"), ("late", "for"), ("different", "from"), ("similar", "to"),
    ("married", "to"), ("devoted", "to"), ("kind", "to"), ("polite", "to"),
    ("harmful", "to"), ("worried", "about"), ("curious", "about"),
    ("crazy", "about"), ("angry", "with"), ("satisfied", "with"),
    ("familiar", "with"), ("popular", "with"), ("busy", "with"),
    ("strict", "with"), ("pleased", "with"), ("disappointed", "with"),
    ("fed up", "with"), ("good at", "at"),
    # 动词 + 介词（只收能唯一定介词的高频固定搭配）
    ("depend", "on"), ("depends", "on"), ("rely", "on"), ("insist", "on"),
    ("concentrate", "on"), ("focus", "on"), ("congratulate", "on"),
    ("apply", "for"), ("ask", "for"), ("hope", "for"), ("wait", "for"),
    ("search", "for"), ("prepare", "for"), ("leave", "for"), ("pay", "for"),
    ("listen", "to"), ("belong", "to"), ("refer", "to"), ("lead", "to"),
    ("contribute", "to"), ("stick", "to"), ("object", "to"),
    ("get used", "to"), ("look forward", "to"), ("looking forward", "to"),
    ("apologize", "for"), ("apologized", "for"), ("complain", "about"),
    ("worry", "about"), ("deal", "with"), ("get along", "with"),
    ("good", "at"), ("bad", "at"),
]
THE_NOUNS = {"sun", "moon", "earth", "sky", "world", "east", "west",
             "piano", "violin", "guitar", "drum"}
# 通用冠词兜底只对"确定可数"的普通名词生效；不可数名词零冠词，猜 a/an 必错
COUNTABLE_NOUNS = {
    "apple", "orange", "banana", "table", "chair", "window", "island", "engine",
    "animal", "flower", "pencil", "umbrella", "book", "dog", "cat", "car",
    "boy", "girl", "house", "school", "teacher", "student", "door", "bag",
}
UNCOUNTABLE_NOUNS = {
    "water", "music", "money", "knowledge", "information", "advice", "time",
    "air", "gold", "bread", "news", "furniture", "homework", "weather",
}
AN_WORDS = {"hour", "honest", "honor", "honour", "heir"}
A_WORDS = {"useful", "university", "unique", "unit", "user", "usual",
           "european", "one", "once", "uniform", "union", "united"}
ADV_OF = {"good": "well", "quick": "quickly", "slow": "slowly",
          "careful": "carefully", "happy": "happily", "easy": "easily",
          "bad": "badly", "loud": "loudly", "clear": "clearly"}
LY_ADJ = {"friendly", "lovely", "lonely", "likely", "daily", "early", "silly",
          "ugly", "only", "holy"}
ADJ_LIST = {"tall", "fast", "big", "long", "young", "short", "old", "cold",
            "warm", "hot", "cheap", "small", "large", "nice", "fine",
            "strong", "weak", "high", "low", "deep", "wide", "thin", "fat",
            "clever", "quiet", "bright", "dark", "clean", "new", "hard",
            "kind", "safe", "slow", "quick", "rich", "poor", "early",
            "easy", "happy", "heavy", "busy", "dry", "wet", "great",
            "cool", "soft", "loud", "brave", "calm", "fresh", "glad",
            "huge", "light", "mild", "sad", "smart", "sweet", "tight",
            "wise", "close", "cute", "fair", "neat", "rude", "sharp",
            "sick", "sore", "steep", "stiff", "swift", "thick", "plain"}
SING_SUBJECT_HEADS = ("the number of", "each of", "every one of", "everyone",
                      "neither of", "either of", "one of", "mathematics",
                      "news", "physics")
PLURAL_SUBJECT_HEADS = ("a number of", "the police", "police", "people",
                        "the cattle", "cattle")
PAST_MARKERS = ("yesterday", " ago", "in 19", "just now",
                "two days ago", "a moment ago")
PAST_RE = re.compile(r"last\s+(week|night|year|month|term|sunday|monday|tuesday|"
                     r"wednesday|thursday|friday|saturday)")
# 以 -ed 结尾但属形容词的词，不能当过去式候选（v5 新增，真题里 satisfied 被误判成过去式）
ED_ADJ = {"satisfied", "tired", "interested", "excited", "pleased", "worried",
          "surprised", "frightened", "bored", "amazed", "annoyed", "embarrassed",
          "disappointed", "scared", "married", "crowded", "talented", "gifted",
          "limited", "balanced", "experienced", "skilled", "detailed", "related",
          "pleased", "confused", "determined", "devoted", "dressed", "educated"}
ADJ_SLOT_RE = re.compile(r"(?:very|so|too|quite|really|still|rather|extremely|"
                         r"pretty|fairly)\s+____")


def _opts(body):
    out = []
    for line in body.splitlines():
        m = re.match(r"^\s*([A-H])[\.、\s]\s*(.+?)\s*$", line)
        if m:
            out.append((m.group(1), m.group(2).strip()))
    return out


def _pick(opts, want):
    want = want.strip().lower()
    hits = [L for L, t in opts if t.strip().lower() == want]
    return hits[0] if len(hits) == 1 else None


def _sentence(body):
    m = re.search(r"题目[：:]\s*(.+?)(?:\n|$)", body)
    return m.group(1).strip() if m else body


def rule_article(sent, opts):
    m = re.search(r"____\s+([A-Za-z][\w'-]*)", sent)
    if not m:
        return None
    nxt = m.group(1).lower()
    if re.search(r"\bby\s+____\s+(bus|bike|car|train|plane|ship|air)\b", sent, re.I) \
       or re.search(r"\bgo(es)?\s+to\s+____\s+(school|bed|work|church)\b", sent, re.I):
        return _pick(opts, "不填") or _pick(opts, "(不填)") or _pick(opts, "-")
    if nxt in THE_NOUNS:
        return _pick(opts, "the")
    if nxt in A_WORDS:
        return _pick(opts, "a")
    if nxt in AN_WORDS:
        return _pick(opts, "an")
    if nxt in UNCOUNTABLE_NOUNS:
        return None                      # 不可数名词零冠词，不猜 a/an
    if nxt in COUNTABLE_NOUNS:
        return _pick(opts, "an") if nxt[0] in "aeiou" else _pick(opts, "a")
    return None


@lru_cache(maxsize=None)
def _variants(key):
    """把搭配左词生成可能的词形（含单三/过去式/进行时/被动）"""
    out = {key}
    if " " in key:
        parts = key.split(" ")
        for i, w in enumerate(parts):
            for v in _variants(w):
                out.add(" ".join(parts[:i] + [v] + parts[i + 1:]))
        return frozenset(out)
    out |= {key + "s", key + "es", key + "ed", key + "d", key + "ing", key[:-1] + "ing"}
    if key.endswith("y"):
        out |= {key[:-1] + "ied", key[:-1] + "ies"}
    if len(key) > 2 and key[-1] not in "aeiou" and key[-2] in "aeiou" and key[-3] not in "aeiou":
        out |= {key + key[-1] + "ed", key + key[-1] + "ing"}   # refer → referred
    return frozenset(out)


@lru_cache(maxsize=None)
def _form_re(form):
    """动态词形正则缓存：不缓存的话每次 finditer 都重写 re 内部 512 槽缓存，
    把整站其它 re.search 一起挤到反复重编译（实测占单题本地耗时的八成）。"""
    return re.compile(r"(?<![a-z])" + re.escape(form) + r"(?![a-z])")


def rule_prep(sent, opts):
    s = " " + sent.replace("____", "␣").lower() + " "
    if re.search(r"(good|bad|harmful|useful)\s+␣\s+(you|us|me|him|her|them)\b", s):
        return _pick(opts, "for")          # good for you / bad for us
    # angry 后面接人用 with、接事用 about，不能一刀切
    m = re.search(r"angry\s+␣\s+(him|her|them|you|me|us|tom|jack|the boy|the man)\b", s)
    if m:
        return _pick(opts, "with")
    if re.search(r"angry\s+␣", s):
        return None
    for key, prep in sorted(PREP_PAIRS, key=lambda x: -len(x[0])):
        if key == "angry":
            continue
        for form in _variants(key):
            for m in _form_re(form).finditer(s):
                if "␣" in s[m.end():m.end() + 20]:
                    return _pick(opts, prep)
    if re.search(r"important\s+____\s+(us|me|you|them|him|her)\b", sent, re.I):
        return _pick(opts, "for")
    return None


def rule_adverb(sent, opts):
    if not re.search(r"(speaks?|sings?|works?|runs?|plays?|studies|drives?|writes?)\s+"
                     r"(?:[A-Za-z]+(?:s)?\s+)?____", sent):
        return None
    advs = [L for L, t in opts if t.strip().lower() in ADV_OF.values()]
    if len(advs) == 1:
        return advs[0]
    if advs:
        return None
    ly = [(L, t.strip().lower()) for L, t in opts
          if re.fullmatch(r"[a-z]{3,}ly", t.strip().lower())
          and t.strip().lower() not in LY_ADJ]
    return ly[0][0] if len(ly) == 1 else None


def _is_er(word):
    if not word.endswith("er"):
        return word in set(v[0] for v in IRREG_COMP.values())
    base = word[:-2]
    if base in ADJ_LIST:
        return True
    if len(base) > 1 and base.endswith("i") and (base[:-1] + "y") in ADJ_LIST:
        return True                       # easier → easy
    if len(base) > 2 and base[-1] == base[-2] and base[:-1] in ADJ_LIST:
        return True                       # bigger → big
    return word in set(v[0] for v in IRREG_COMP.values())


def _is_est(word):
    if not word.endswith("est"):
        return word in set(v[1] for v in IRREG_COMP.values())
    base = word[:-3]
    if base in ADJ_LIST:
        return True
    if len(base) > 1 and base.endswith("i") and (base[:-1] + "y") in ADJ_LIST:
        return True
    if len(base) > 2 and base[-1] == base[-2] and base[:-1] in ADJ_LIST:
        return True
    return word in set(v[1] for v in IRREG_COMP.values())


def rule_compare(sent, opts):
    s = sent.lower()
    if "than" in s:
        er = [L for L, t in opts if _is_er(t.strip().lower())]
        more = [L for L, t in opts if re.match(r"more\s+[a-z]", t.strip().lower())]
        if len(er) == 1:
            return er[0]
        if not er and len(more) == 1:
            return more[0]
        return None
    sup_ctx = (re.search(r"the\s+____", s) or re.search(r"is\s+the\s+____", s)
               or re.search(r"____[^.]*\bin\s+(our|my|his|her|the)\b", s)
               or re.search(r"____[^.]*\bi\s+have\s+ever\b", s))
    if sup_ctx:
        # v5：one of ____ + 复数名词，最高级前必须有 the；光秃秃的 oldest/youngest 一律不选
        if re.search(r"one of\s+____", s):
            the_est = [L for L, t in opts
                       if re.match(r"the\s+", t.strip().lower())
                       and _is_est(t.strip().lower().split(" ", 1)[1])]
            the_most = [L for L, t in opts
                        if re.match(r"the\s+most\s+[a-z]", t.strip().lower())]
            if len(the_est) == 1:
                return the_est[0]
            if not the_est and len(the_most) == 1:
                return the_most[0]
            return None
        est = [L for L, t in opts if _is_est(t.strip().lower())]
        most = [L for L, t in opts if re.match(r"(the\s+)?most\s+[a-z]", t.strip().lower())]
        if len(est) == 1:
            return est[0]
        if not est and len(most) == 1:
            return most[0]
    return None


def rule_plural(sent, opts):
    if not re.search(r"\b(two|three|four|five|many|several|these|those)\s+____", sent, re.I):
        return None
    pl = [L for L, t in opts if t.strip().lower() in set(IRREG_PLURAL.values())]
    if len(pl) == 1:
        return pl[0]
    if pl:
        return None
    reg = [L for L, t in opts if re.fullmatch(r"[a-z]{2,}(s|es|ves)", t.strip().lower())]
    return reg[0] if len(reg) == 1 else None


def rule_participle(sent, opts):
    if not re.search(r"\b(has|have|had|was|were|been)\s+____", sent, re.I):
        return None
    pp = set(v[1] for v in IRREG_VERB.values())
    hits = [L for L, t in opts if t.strip().lower() in pp]
    if len(hits) == 1:
        return hits[0]
    if hits:
        return None
    reg = [L for L, t in opts
           if re.fullmatch(r"[a-z]{3,}ed", t.strip().lower())
           and t.strip().lower() not in ED_ADJ]
    return reg[0] if len(reg) == 1 else None


def rule_past(sent, opts):
    s = sent.lower()
    if not (any(m in s for m in PAST_MARKERS) or PAST_RE.search(s)):
        return None
    if "used to" in s:
        return None                      # used to + 动词原形，不是过去式填空
    if re.search(r"(already|just\s+now\s+finish)", s):
        return None
    if ADJ_SLOT_RE.search(s):          # very/so/too + ____ 是形容词槽，不是谓语
        return None
    if re.search(r"\b(has|have|had|since)\b", s):
        return None
    if re.search(r"____\s+by\s+(him|her|them|us|me|the|a|an)", s) or \
       re.search(r"\bby\s+(him|her|them)\b", s):
        return None
    if any(re.match(r"(was|were|has|have|had)\s+", t.strip().lower()) for _, t in opts):
        return None
    past = set(v[0] for v in IRREG_VERB.values())

    def _is_past_opt(t):
        """过去式候选：单个过去式词，或短语动词（首词是过去式，如 checked in / gave up）。
        短语动词必须一起算候选，否则会出现「checked / checked in / checked out」里
        只认出 checked 一个、误判成唯一答案。"""
        words = t.strip().lower().split()
        if not words:
            return False
        w0 = words[0]
        if len(words) > 1:
            # 短语动词：首词必须是确定的过去式，避免把 "check in" 原形算进来
            return w0 in past or (re.fullmatch(r"[a-z]{3,}ed", w0) is not None
                                  and w0 not in ED_ADJ)
        return w0 in past or (re.fullmatch(r"[a-z]{3,}ed", w0) is not None
                              and w0 not in ED_ADJ)

    hits = [L for L, t in opts if _is_past_opt(t)]
    return hits[0] if len(hits) == 1 else None


def rule_agreement(sent, opts):
    s = sent.lower()
    singular = any(h in s for h in SING_SUBJECT_HEADS)
    plural = any(h in s for h in PLURAL_SUBJECT_HEADS)
    if re.search(r"either\s+\w+\s+or\s+(he|she|it|tom|jack|mary)\b", s):
        singular, plural = True, False
    if re.search(r"\b(ten|five|three|two)\s+(years|dollars|miles|kilos)\b", s) and "number of" not in s:
        singular = True
    if not (singular ^ plural):
        return None
    want = ("is", "has", "was", "does", "goes", "plays") if singular else \
           ("are", "have", "were", "do", "go", "play")
    hits = [L for L, t in opts if t.strip().lower() in want]
    return hits[0] if len(hits) == 1 else None


BE_AUX = ("is", "are", "was", "were", "be", "been", "being",
          "has", "have", "had", "will", "would", "can", "could",
          "should", "must", "may", "might")
PP_SET = set(v[1] for v in IRREG_VERB.values())


PAST_HINT = ("yesterday", "last", " ago", "in 19")
PRES_HINT = ("now", "today", "every", "usually", "often", "always",
             "nowadays", "at present", "these days", "each year")
# v5：从句里现成的 is/are + 形容词/名词，说明整句是现在时（如 when they are ready）
PRES_CLAUSE_RE = re.compile(r"\b(when|while|as|if|after|before)\s+[A-Za-z]+\s+(is|are|am)\s+[A-Za-z]")
# v5：since … ____ … 18 years ago，空白后必须跟具体时长 + ago，判过去
SINCE_AGO_RE = re.compile(r"\bsince\s+[A-Za-z]+\s+____[^.]*\b"
                          r"(?:\d+|[a-z]+)\s+(?:years?|months?|weeks?|days?)\s+ago", re.I)


def _passive_tense(text):
    """返回 be 动词的时/数标签：pres / past / fut / None"""
    words = text.strip().lower().split()
    if len(words) < 2 or words[0] not in BE_AUX:
        return None
    if words[0] in ("is", "are", "am", "be", "being"):
        return "pres"
    if words[0] in ("was", "were"):
        return "past"
    if words[0] in ("has", "have", "had"):
        return "past"
    if words[0] in ("will", "would", "can", "could", "should", "must", "may", "might"):
        return "fut"
    return None


def rule_passive(sent, opts):
    """三段形态：① ____ … by + 施动者；② since … ____ … N years ago（判过去被动）。"""
    # "by the time / by then / by now" 是时间状语，不是被动施动者，不能当 by 短语
    BY_TIME_RE = re.compile(r"\bby\s+(?:the\s+)?(?:time|then|now|today|tomorrow|"
                            r"yesterday|next|last|this|that)\b", re.I)
    sent_no_time = BY_TIME_RE.sub(" ", sent)
    by_ctx = re.search(r"____(?:\s+[A-Za-z]+){0,4}\s+by\s+(the\s+|his\s+|her\s+|their\s+|our\s+|my\s+|your\s+)?[A-Za-z]",
                       sent_no_time, re.I)
    ago_ctx = SINCE_AGO_RE.search(sent)
    if not (by_ctx or ago_ctx):
        return None
    cand = []
    for L, t in opts:
        words = t.strip().lower().split()
        # 过去分词可能在第 2 或第 3 个词（will have repaired），不能只看 words[1]
        if 2 <= len(words) <= 3 and _passive_tense(t) and any(
                w in PP_SET or w.endswith("ed") for w in words[1:]):
            cand.append((L, _passive_tense(t)))
    if len(cand) == 1:
        return cand[0][0]
    if len(cand) < 2:
        return None
    if ago_ctx:                       # since … ago：只能是过去
        hit = [L for L, tn in cand if tn == "past"]
        return hit[0] if len(hit) == 1 else None
    s = sent.lower()
    past = any(h in s for h in PAST_HINT)
    pres = any(h in s for h in PRES_HINT) or bool(PRES_CLAUSE_RE.search(sent))
    want = "past" if (past and not pres) else ("pres" if (pres and not past) else None)
    if not want:
        return None
    hit = [L for L, tn in cand if tn == want]
    return hit[0] if len(hit) == 1 else None


REFLEX = {"i": "myself", "we": "ourselves", "you": None,
          "he": "himself", "she": "herself", "it": "itself",
          "they": "themselves"}


def rule_reflexive(sent, opts):
    """by ____ 且主语是人称代词：按主语反推反身代词；主语是名词就放弃"""
    if not re.search(r"by\s+____", sent, re.I):
        return None
    head = sent.split("____")[0]
    found = re.findall(r"(?<![A-Za-z])(they|we|you|he|she|i)(?![A-Za-z])", head.lower())
    if not found:
        return None
    subj = found[-1]
    if subj == "you":
        return None
    want = REFLEX.get(subj)
    if not want:
        return None
    return _pick(opts, want)


def rule_struct(sent, opts):
    """固定结构题：first time 接现在完成 / one of whom / 强调句 that / 倍数 as much as。

    全部按"结构触发 + 选项唯一"出手，认不出就返回 None，不参与投票时也不产生额外意见。
    """
    s = sent.strip()
    # 1) this is the first time + 主语 + ____ → 现在完成时（have/has been）
    if re.search(r"\b(the|this|that)\s+first\s+time\s+(I|we|he|she|they|you)\s+____", s, re.I):
        for want in ("have been", "has been", "have", "has"):
            r = _pick(opts, want)
            if r:
                return r
        return None
    # 2) one of ____ + 谓语 → 定语从句关系代词 whom（先行词是人）
    if re.search(r"\bone\s+of\s+____", s, re.I):
        return _pick(opts, "whom")
    # 3) It was/is + 状语 + ____ + 完整句 → 强调句固定用 that
    if re.search(r"^it\s+(was|is)\b", s, re.I) and "____" in s \
            and re.search(r"____.*\b(was|were|is|are|did|had|held|happened|met)\b", s, re.I):
        return _pick(opts, "that")
    # 4) ____ 处填倍数比较：______ times as much as（其它语序都是错的）
    hits = [L for L, t in opts
            if re.fullmatch(r"(?:\w+\s+)?times?\s+as\s+much\s+as", t.strip().lower())]
    if "____" in s and re.search(r"\b(costs?|pays?|spends?|is|are)\s*____", s, re.I) \
            and len(hits) == 1:
        return hits[0]
    # 5) as well as 结构：主语只看第一个名词，动词用单三（选项里唯一的"词+s"）
    if re.search(r"\bas\s+well\s+as\b", s, re.I) and re.search(r"____", s):
        hits = [L for L, t in opts if re.fullmatch(r"[a-z]{3,}s", t.strip().lower())
                and not re.fullmatch(r"(is|was|has|does|goes)", t.strip().lower())]
        if len(hits) == 1:
            return hits[0]
    return None


RULES = [rule_article, rule_prep, rule_adverb, rule_compare, rule_plural,
         rule_participle, rule_past, rule_agreement, rule_passive,
         rule_reflexive, rule_struct]


def solve(body):
    sent = _sentence(body)
    opts = _opts(body)
    if len(opts) < 2 or "____" not in sent:
        return None
    letters = [L for L, _ in opts]
    if len(set(letters)) != len(letters):
        return None                      # 选项字母重复（如两行 A），题面已坏，不答
    opinions = set()
    for fn in RULES:
        try:
            r = fn(sent, opts)
        except Exception:
            r = None
        if r:
            opinions.add(r)
    return opinions.pop() if len(opinions) == 1 else None


def _regular_comp(w, kind):
    """规则形容词的比较级/最高级（y→ier/iest、单音节双写、其余 +er/+est）"""
    if len(w) < 3 or not w.isalpha():
        return None
    if w.endswith("y"):
        return w[:-1] + ("ier" if kind == "c" else "iest")
    if w.endswith("e"):
        return w + ("r" if kind == "c" else "st")
    vowels = "aeiou"
    if (len(w) <= 5 and w[-1] not in vowels and w[-1] not in "wxy"
            and w[-2] in vowels and w[-3] not in vowels):
        w2 = w + w[-1]
        return w2 + ("er" if kind == "c" else "est")
    return w + ("er" if kind == "c" else "est")


def solve_blank(body):
    m = re.search(r"写出\s*([A-Za-z]+)\s*的(比较级|最高级|复数形式|复数|过去式|过去分词)", body)
    if not m:
        return None
    w, kind = m.group(1).lower(), m.group(2)
    if kind in ("比较级", "最高级"):
        pair = IRREG_COMP.get(w)
        if pair:
            return pair[0] if kind == "比较级" else pair[1]
        if w in ADJ_LIST:
            return _regular_comp(w, "c" if kind == "比较级" else "s")
        return None
    if kind in ("复数形式", "复数"):
        return IRREG_PLURAL.get(w)
    pair = IRREG_VERB.get(w)
    if not pair:
        return None
    return pair[0] if kind == "过去式" else pair[1]
