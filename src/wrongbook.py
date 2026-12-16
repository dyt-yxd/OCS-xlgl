# -*- coding: utf-8 -*-
"""错题本：机器的自检台账 —— 每条是一个「待裁决的疑点」，不是人的复习本。

为什么改成裁决队列：错题是**小管家自己**写进来的（`WRONG_BOOK.add(..., reason="疑似答错")`），
答题的不是人。对着机器问"你记不记得"没有意义；真正要做的是人判一句"机器错了（正确答案是 X）"
或者"机器没错（题库/尺子错了）"。所以状态机只有三态：

    pending（待裁决） ──fix()────→ fixed（已订正）
                      ──dismiss()→ dismissed（误报：机器没错）
    fixed / dismissed ──restart()──→ pending

历史包袱：
- 旧记录只有 `reviewed` / `stage` / `due`（间隔重复那套）。这三个字段**原样保留、不再驱动逻辑**，
  只是为了不破坏旧文件与旧调用方；读取时 `reviewed=True` 的老记录迁移成 `fixed`。
- `stage` 六级台阶已从界面移除，数据不动。

撤销：每个变更动作先把改动前的记录整份快照进 `last_action`（只保留最近一次），
`undo_last()` 按快照回滚；订正动作还会把"记忆库那边该怎么退"记在 `mem_undo` 里。
"""
import copy
import hashlib
import json
import os
import re
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PATH = os.path.join(BASE, "wrongbook.json")
# 错题订正是否写回 answer_memory：默认关闭（#284 写入能力保留，要显式打开）。
# 为什么默认关：写回会把 verify 钉死成"人工判系统对"，模型和题库都翻不了案；
# 面板误点一次就污染活库，得靠 10 秒撤销窗口救。环境变量优先于配置文件。
FEEDBACK_ENV = "OCS_WB_MEMORY_FEEDBACK"
FEEDBACK_CONFIG = "wrongbook_config.json"
_TRUTHY = ("1", "true", "yes", "on")
DAY = 86400
# 第 k 次回忆成功（stage 升到 k）后，间隔多少天再复习；共 6 级，走完即毕业。
# 保留常量：旧调用方（review/mark_reviewed）还在用，界面已不展示台阶。
INTERVALS_DAYS = [1, 2, 4, 7, 15, 30]
# 撤销窗口：界面上「撤销上一步」只亮 10 秒，后端按同一口径卡死，避免"界面没了但接口还能退"
UNDO_WINDOW_SEC = 10
# 状态
PENDING = "pending"
FIXED = "fixed"
DISMISSED = "dismissed"
_LOCK = threading.Lock()

_TAG = re.compile(r"^【[^】]{1,8}】\s*")
_OPT = re.compile(r"^([A-H])\s*[.．、:：]\s*(.+)$")


def fingerprint(content):
    """题面指纹（16 位），用于去重。"""
    return hashlib.sha1(str(content).encode("utf-8")).hexdigest()[:16]


def memory_feedback_enabled():
    """错题订正写回记忆的总开关，默认关。

    环境变量 OCS_WB_MEMORY_FEEDBACK=1/true/yes/on 优先；没设时看同目录
    wrongbook_config.json 的 memory_feedback 布尔值。文件缺失/损坏按关处理，
    配置文件坏了不能反过来把活库写开。
    """
    val = os.environ.get(FEEDBACK_ENV)
    if val is not None:
        return val.strip().lower() in _TRUTHY
    path = os.path.join(BASE, FEEDBACK_CONFIG)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return False
    return bool(data.get("memory_feedback")) if isinstance(data, dict) else False


def parse_content(content):
    """从题面文本里拆出 (题干, 选项 dict)。拆不出返回 (None, None)。

    规则：从**末尾**往前收连续、字母递减的选项行（`A. xxx` / `A、xxx`），前面全是题干。
    从尾部收是必须的：题干里常有 "A、B 相互独立，P(A)=…" 这种以字母开头的正文，
    从头扫会把它当成选项 A。

    题干**保留**首行的 `【单选题】` 题型标签：answer_memory 里的 key 是按 relay 的
    `_extract_options()` 算的，那里的题干带着标签。剥掉标签去定 key 会算出一个新 key，
    订正就变成"另插一条"而不是"改这一条"了。
    """
    lines = [ln.strip() for ln in str(content or "").splitlines() if ln.strip()]
    tail = []
    expect = None
    for ln in reversed(lines):
        m = _OPT.match(ln)
        if not m:
            break
        letter = m.group(1)
        if expect is not None and ord(letter) != ord(expect) - 1:
            break
        tail.append((letter, m.group(2).strip()))
        expect = letter
    tail.reverse()
    if len(tail) < 2:
        return None, None
    n = len(tail)
    opts = {chr(65 + i): tail[i][1] for i in range(n)}
    stem = "\n".join(lines[:len(lines) - n]).strip()
    if not stem:
        return None, None
    return stem, opts


class WrongBook:
    """待裁决疑点集合，保持插入顺序，按题面指纹唯一。"""

    def __init__(self, path=None):
        self.path = path or os.environ.get("OCS_WRONGBOOK") or DEFAULT_PATH
        self._items = {}
        self._order = []
        self._last_action = None
        self.load()

    # ---------- 持久化 ----------

    def _migrate(self, rec):
        """补齐字段：间隔重复时代的 stage/due，和裁决时代的 status/dismissed。"""
        now = time.time()
        if "stage" not in rec:
            # 旧的已掌握记录直接视为毕业；其余从新题阶段开始
            rec["stage"] = len(INTERVALS_DAYS) if rec.get("reviewed") else 0
        if "due" not in rec:
            rec["due"] = rec.get("ts", now) if rec["stage"] < len(INTERVALS_DAYS) else now + 365 * DAY
        if not rec.get("status"):
            # 旧数据没有 status：已掌握的迁移成 fixed，其余都是待裁决
            rec["status"] = FIXED if rec.get("reviewed") else PENDING
        if "dismissed" not in rec:
            rec["dismissed"] = rec["status"] == DISMISSED
        return rec

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except Exception:
            return
        if isinstance(data, dict):
            rows = data.get("items") or []
            la = data.get("last_action")
            if isinstance(la, dict):
                self._last_action = la
        elif isinstance(data, list):
            rows = data                       # v1：裸列表
        else:
            return
        for rec in rows:
            if isinstance(rec, dict) and rec.get("id"):
                self._migrate(rec)
                self._items[rec["id"]] = rec
                self._order.append(rec["id"])

    def _payload(self):
        return {"v": 2, "items": [self._items[i] for i in self._order],
                "last_action": self._last_action}

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._payload(), f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
            return True
        except Exception:
            return False

    def _snapshot(self, action, ids, mem_undo=None):
        """改动前整份留底，只保留最近一次（界面上也就只给一次撤销）。"""
        before = {}
        for fid in ids:
            rec = self._items.get(fid)
            before[fid] = copy.deepcopy(rec) if rec else None
        snap = {"action": action, "ids": list(ids), "before": before, "ts": time.time()}
        if mem_undo:
            snap["mem_undo"] = mem_undo
        self._last_action = snap
        return snap

    # ---------- 增删查 ----------

    def add(self, content, given="", reason="未答出", source="", stem=None, opts=None):
        """记录一道疑点；同指纹已存在则更新，不重复堆积。

        stem / opts 给了就存下来：订正时要拿它们去 answer_memory 里定 key，
        比事后从题面文本反解析可靠得多（新代码应当传）。
        """
        fid = fingerprint(content)
        now = time.time()
        extra = {}
        if stem:
            extra["stem"] = stem
        if opts:
            extra["opts"] = opts
        if fid in self._items:
            rec = self._items[fid]
            rec.update({"given": given, "reason": reason, "source": source,
                        "ts": now, "reviewed": False,
                        "stage": 0, "due": now,
                        "status": PENDING, "dismissed": False})
            rec.update(extra)
        else:
            rec = {"id": fid, "content": content, "given": given,
                   "reason": reason, "source": source, "ts": now,
                   "reviewed": False, "stage": 0, "due": now,
                   "status": PENDING, "dismissed": False}
            rec.update(extra)
            self._items[fid] = rec
            self._order.append(fid)
        self.save()
        return rec

    def get(self, fid):
        return self._items.get(fid)

    def all(self):
        return [self._items[i] for i in self._order]

    def by_status(self, status):
        return [r for r in self.all() if (r.get("status") or PENDING) == status]

    def pending_items(self):
        return self.by_status(PENDING)

    def due_items(self, now=None):
        """兼容旧接口：pending 里已到 due 的（旧阶梯留下的 due 仍在用，界面不展示）。"""
        now = time.time() if now is None else now
        return [r for r in self.pending_items() if float(r.get("due") or 0) <= now]

    def pending(self, now=None):
        return self.pending_items()

    def upcoming(self, now=None):
        """兼容旧接口：pending 里 due 还没到的。"""
        now = time.time() if now is None else now
        return [r for r in self.pending_items() if float(r.get("due") or 0) > now]

    def quiz(self, limit=None):
        items = self.pending_items()
        return items[:limit] if limit else items

    # ---------- 裁决动作（每个都先快照） ----------

    def dismiss(self, fid, note=""):
        """机器没错：这条疑点是误报（题库/尺子错了）。进终态，保留记录可查。"""
        rec = self._items.get(fid)
        if not rec:
            return None
        with _LOCK:
            self._snapshot("dismiss", [fid])
            now = time.time()
            rec.update({"status": DISMISSED, "dismissed": True,
                        "dismissed_ts": now, "reviewed": False, "due": now + 365 * DAY})
            if note:
                old = rec.get("note") or ""
                rec["note"] = (old + "\n" if old else "") + "%s 误报：%s" % (
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)), note)
            self.save()
        return rec

    def restart(self, fid):
        """把已订正 / 误报的卡片拉回待裁决（"终态不可逆"的修复口）。"""
        rec = self._items.get(fid)
        if not rec:
            return None
        with _LOCK:
            self._snapshot("restart", [fid])
            now = time.time()
            rec.update({"status": PENDING, "dismissed": False,
                        "reviewed": False, "stage": 0, "due": now})
            rec.pop("dismissed_ts", None)
            self.save()
        return rec

    def fix(self, fid, answer, ans_text=None, source="错题本", corrector=None,
            write_memory=None):
        """订正答案：卡片进「已订正」；写回记忆受总开关控制，默认只改错题本。

        开关 open 时复用 answer_memory.human_correct（verify=人工判系统对），
        关闭时不碰记忆库，只留订正痕迹（与 #284 之前的 record_fix 行为一致）。
        corrector 默认懒加载 answer_memory.human_correct；测试可注入。
        write_memory 显式传 True/False 可覆盖开关（脚本/测试用）。
        返回 {"ok", "key", "error", "before", "memory_written"}
        """
        rec = self._items.get(fid)
        if not rec:
            return {"ok": False, "key": None, "error": "没有这条疑点", "before": None,
                    "memory_written": False}
        if not str(answer or "").strip():
            return {"ok": False, "key": None, "error": "答案为空", "before": None,
                    "memory_written": False}
        stem, opts = rec.get("stem"), rec.get("opts")
        if not stem or not opts:
            stem, opts = parse_content(rec.get("content"))
        if not stem or not opts:
            return {"ok": False, "key": None,
                    "error": "无法从题面解析出题干/选项，不能订正", "before": None,
                    "memory_written": False}
        # answer_memory.fingerprint 对 opts 是直接迭代的：传 dict 会把 A/B/C/D 这些**键**
        # 当成选项文本算进 key。这里一律按字母顺序摊平成选项文本列表再交出去。
        opts_list = ([opts[k] for k in sorted(opts)] if isinstance(opts, dict)
                     else list(opts))
        ans_s = str(answer).strip()
        if re.match(r"^[A-H]{1,8}$", ans_s.upper()):
            idxs = [ord(ch) - 65 for ch in ans_s.upper()]
            if any(i < 0 or i >= len(opts_list) for i in idxs):
                return {"ok": False, "key": None, "before": None, "memory_written": False,
                        "error": "答案字母 %s 超出选项范围（共 %d 项），未写入"
                                 % (ans_s.upper(), len(opts_list))}
        if write_memory is None:
            write_memory = memory_feedback_enabled()
        res = {"ok": True, "key": None, "before": None, "error": None}
        if write_memory:
            if corrector is None:
                try:
                    import answer_memory as _am
                    corrector = _am.human_correct
                except Exception as e:
                    return {"ok": False, "key": None, "memory_written": False,
                            "error": "记忆库不可用：%s" % e, "before": None}
            res = corrector(stem, opts_list, answer, ans_text=ans_text, source=source) or {}
            if not res.get("ok"):
                return {"ok": False, "key": res.get("key"), "before": None,
                        "error": res.get("error") or "写入失败", "memory_written": False}
        with _LOCK:
            mem_undo = None
            if write_memory:
                mem_undo = [{"stem": stem, "opts": opts, "key": res.get("key"),
                             "from": (res.get("before") or {}).get("answer")}]
            self._snapshot("fix", [fid], mem_undo=mem_undo)
            now = time.time()
            before_ans = rec.get("given") or ""
            rec.update({"status": FIXED, "dismissed": False, "reviewed": False,
                        "fixed_ts": now, "due": now + 365 * DAY,
                        "fix": {"from": before_ans, "to": ans_s,
                                "ts": now, "by": source, "key": res.get("key")},
                        "stem": stem, "opts": opts})
            line = "%s 原答案 %s → 新答案 %s（来源=%s）" % (
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                before_ans or "（空）", ans_s, source)
            old = rec.get("note") or ""
            rec["note"] = (old + "\n" if old else "") + line
            self.save()
        return {"ok": True, "key": res.get("key"), "error": None,
                "before": res.get("before"), "memory_written": bool(write_memory)}

    def review(self, fid, success):
        """兼容旧接口：老的"回忆评分"阶梯（界面已不用，数据字段保留）。

        新状态机只是把它翻译过去：走完六级 → fixed，打回 → pending。
        """
        rec = self._items.get(fid)
        if not rec:
            return None
        with _LOCK:
            self._snapshot("review", [fid])
            now = time.time()
            if success:
                stage = int(rec.get("stage", 0)) + 1
                if stage >= len(INTERVALS_DAYS):
                    rec.update({"stage": len(INTERVALS_DAYS), "reviewed": True,
                                "status": FIXED, "dismissed": False,
                                "due": now + 365 * DAY})
                else:
                    rec.update({"stage": stage, "reviewed": False, "status": PENDING,
                                "dismissed": False,
                                "due": now + INTERVALS_DAYS[stage - 1] * DAY})
            else:
                rec.update({"stage": 0, "reviewed": False, "status": PENDING,
                            "dismissed": False, "due": now})
            self.save()
        return rec

    def mark_reviewed(self, fid):
        """兼容旧接口：直接"毕业" → fixed。"""
        rec = self._items.get(fid)
        if rec:
            with _LOCK:
                self._snapshot("mark_reviewed", [fid])
                now = time.time()
                rec.update({"reviewed": True, "stage": len(INTERVALS_DAYS),
                            "status": FIXED, "dismissed": False,
                            "due": now + 365 * DAY})
                self.save()
        return rec

    def record_fix(self, fid, before, after, source="错题本", when=None):
        """只留痕、不写记忆（旧接口）。订正请用 fix()。"""
        rec = self._items.get(fid)
        if not rec:
            return None
        with _LOCK:
            self._snapshot("record_fix", [fid])
            stamp = time.strftime("%Y-%m-%d %H:%M:%S",
                                  time.localtime(time.time() if when is None else when))
            line = "%s 原答案 %s → 新答案 %s（来源=%s）" % (stamp, before, after, source)
            old = rec.get("note") or ""
            rec["note"] = (old + "\n" if old else "") + line
            rec["fix"] = {"from": before, "to": after, "ts": time.time(), "by": source}
            self.save()
        return rec

    def remove(self, fid):
        if fid in self._items:
            with _LOCK:
                self._snapshot("remove", [fid])
                del self._items[fid]
                self._order.remove(fid)
                self.save()
            return True
        return False

    def clear_reviewed(self):
        """清掉已订正（旧的"已掌握"）的题。"""
        gone = [i for i in self._order
                if self._items[i].get("status") == FIXED or self._items[i].get("reviewed")]
        if gone:
            with _LOCK:
                self._snapshot("clear", gone)
                for fid in gone:
                    del self._items[fid]
                    self._order.remove(fid)
                self.save()
        return len(gone)

    # ---------- 撤销 ----------

    def undo_last(self):
        """回滚最近一次裁决动作。返回 {"ok", "action", "error"}。

        窗口按 UNDO_WINDOW_SEC 卡（与界面上 10 秒一致）：过期就拒绝，避免
        "界面早就不给点了，接口却还能把半小时前的裁决抹掉"。
        """
        la = self._last_action
        if not isinstance(la, dict) or not la.get("ids"):
            return {"ok": False, "action": None, "error": "没有可撤销的动作"}
        if time.time() - float(la.get("ts") or 0) > UNDO_WINDOW_SEC:
            return {"ok": False, "action": la.get("action"), "error": "超过 10 秒，不能撤销"}
        with _LOCK:
            # 记忆库先退：退不回去就不动错题本，免得两边不一致
            for mu in (la.get("mem_undo") or []):
                try:
                    import answer_memory as _am
                    if mu.get("from") in (None, ""):
                        _am.retire(mu.get("key"), reason="撤销错题本订正")
                    else:
                        r = _am.human_revert(mu.get("stem"), mu.get("opts"), mu.get("from"))
                        if not r.get("ok"):
                            return {"ok": False, "action": la.get("action"),
                                    "error": "记忆库回退失败：%s" % r.get("error")}
                except Exception as e:
                    return {"ok": False, "action": la.get("action"),
                            "error": "记忆库回退异常：%s" % e}
            for fid, rec in (la.get("before") or {}).items():
                if rec is None:
                    if fid in self._items:
                        del self._items[fid]
                        if fid in self._order:
                            self._order.remove(fid)
                else:
                    self._items[fid] = rec
                    if fid not in self._order:
                        self._order.append(fid)
            action = la.get("action")
            self._last_action = None
            self.save()
        return {"ok": True, "action": action, "error": None}

    # ---------- 汇总 ----------

    def stats(self, now=None):
        """三个状态数 + 本周新疑点。旧键（due/upcoming/mastered）保留给老调用方。"""
        now = time.time() if now is None else now
        rows = self.all()
        pend = [r for r in rows if (r.get("status") or PENDING) == PENDING]
        fixed = [r for r in rows if r.get("status") == FIXED]
        dismissed = [r for r in rows if r.get("status") == DISMISSED]
        return {
            "total": len(rows),
            "pending": len(pend),
            "fixed": len(fixed),
            "dismissed": len(dismissed),
            "new_week": sum(1 for r in rows if float(r.get("ts") or 0) >= now - 7 * DAY),
            # 兼容旧字段（旧阶梯的 due/upcoming 仍有调用方）
            "due": len(self.due_items(now)),
            "upcoming": len(self.upcoming(now)),
            "mastered": len(fixed),
        }