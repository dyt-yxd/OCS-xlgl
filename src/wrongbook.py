# -*- coding: utf-8 -*-
"""错题本：收集系统未答出或疑似答错的题，按间隔重复（Spaced Repetition）安排复习。

间隔重复模型（固定阶梯 + 回忆评分，SM-2 的简化实用版）：
- 新错题 stage=0，立即到期；每次“回忆成功”升一级，到期时间按阶梯推后；
- 间隔阶梯（天）：1 → 2 → 4 → 7 → 15 → 30，走完最后一级即“毕业”（reviewed=True）；
- “回忆失败”打回 stage=0、立即到期，需要重新短期巩固；
- 到期判定只看 due 时间戳，due <= 当前时间 就该复习。

设计取向：
- 本地 JSON 持久化，轻量可读，不依赖网络与第三方服务；
- 以题面指纹去重，同一道题反复出现只更新时间与原因，不重复堆积；
- 旧数据（只有 ts/reviewed）加载时自动补齐 stage/due，平滑升级；
- 全部读写容错，文件损坏不影响主服务启动；
- 存储路径可用环境变量 OCS_WRONGBOOK 覆盖，便于测试隔离。
"""
import hashlib
import json
import os
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PATH = os.path.join(BASE, "wrongbook.json")
DAY = 86400
# 第 k 次回忆成功（stage 升到 k）后，间隔多少天再复习；共 6 级，走完即毕业。
INTERVALS_DAYS = [1, 2, 4, 7, 15, 30]
_LOCK = threading.Lock()


def fingerprint(content):
    """题面指纹（16 位），用于去重。"""
    return hashlib.sha1(str(content).encode("utf-8")).hexdigest()[:16]


class WrongBook:
    """错题集合，保持插入顺序，按题面指纹唯一，按间隔重复排期。"""

    def __init__(self, path=None):
        self.path = path or os.environ.get("OCS_WRONGBOOK") or DEFAULT_PATH
        self._items = {}
        self._order = []
        self.load()

    # ---------- 持久化 ----------

    def _migrate(self, rec):
        """补齐间隔重复字段，兼容只有 ts/reviewed 的旧记录。"""
        now = time.time()
        if "stage" not in rec:
            # 旧的已掌握记录直接视为毕业；其余从新题阶段开始
            rec["stage"] = len(INTERVALS_DAYS) if rec.get("reviewed") else 0
        if "due" not in rec:
            # 旧未掌握题立即到期；毕业题给一个很远的到期时间
            rec["due"] = rec.get("ts", now) if rec["stage"] < len(INTERVALS_DAYS) else now + 365 * DAY
        return rec

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except Exception:
            return
        if isinstance(data, list):
            for rec in data:
                if isinstance(rec, dict) and rec.get("id"):
                    self._migrate(rec)
                    self._items[rec["id"]] = rec
                    self._order.append(rec["id"])

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump([self._items[i] for i in self._order],
                          f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception:
            pass

    # ---------- 增删查 ----------

    def add(self, content, given="", reason="未答出", source=""):
        """记录一道错题；同指纹已存在则更新并打回新题阶段，不重复堆积。"""
        fid = fingerprint(content)
        now = time.time()
        if fid in self._items:
            rec = self._items[fid]
            # 再次答错说明没真正掌握：重置复习进度，立即重新排期
            rec.update({"given": given, "reason": reason, "source": source,
                        "ts": now, "reviewed": False,
                        "stage": 0, "due": now})
        else:
            rec = {"id": fid, "content": content, "given": given,
                   "reason": reason, "source": source, "ts": now,
                   "reviewed": False, "stage": 0, "due": now}
            self._items[fid] = rec
            self._order.append(fid)
        self.save()
        return rec

    def all(self):
        return [self._items[i] for i in self._order]

    def due_items(self, now=None):
        """已到期、需要现在复习的题（未毕业且 due <= now），按到期时间升序。"""
        now = time.time() if now is None else now
        items = [r for r in self.all()
                 if not r.get("reviewed") and r.get("due", now) <= now]
        return sorted(items, key=lambda r: r.get("due", 0))

    def pending(self):
        """待复习队列：当前已到期的题（兼容旧命名）。"""
        return self.due_items()

    def upcoming(self, now=None):
        """还没到期、已安排在未来复习的题。"""
        now = time.time() if now is None else now
        return [r for r in self.all()
                if not r.get("reviewed") and r.get("due", now) > now]

    def quiz(self, limit=None):
        """抽取已到期题，limit 控制数量。"""
        items = self.due_items()
        return items[:limit] if limit else items

    def review(self, fid, success):
        """记录一次回忆结果，推进或重置复习进度。

        success=True ：升一级，按阶梯推后到期；走完最后一级则毕业。
        success=False：打回 stage=0，立即到期，重新短期巩固。
        """
        rec = self._items.get(fid)
        if not rec:
            return None
        now = time.time()
        if success:
            stage = int(rec.get("stage", 0)) + 1
            if stage >= len(INTERVALS_DAYS):
                # 走完整个阶梯，判定掌握
                rec.update({"stage": len(INTERVALS_DAYS),
                            "reviewed": True,
                            "due": now + 365 * DAY})
            else:
                rec.update({"stage": stage, "reviewed": False,
                            "due": now + INTERVALS_DAYS[stage - 1] * DAY})
        else:
            rec.update({"stage": 0, "reviewed": False, "due": now})
        self.save()
        return rec

    def mark_reviewed(self, fid):
        """手动标记已掌握（直接毕业）。"""
        rec = self._items.get(fid)
        if rec:
            now = time.time()
            rec.update({"reviewed": True,
                        "stage": len(INTERVALS_DAYS),
                        "due": now + 365 * DAY})
            self.save()
        return rec

    def record_fix(self, fid, before, after, source="错题本", when=None):
        """订正留痕（#284）：写进这条记录自己的 note 与 fix，不新增表、不改接口格式。

        fix 里留着原答案，撤销时按它改回去 —— 撤销不该要求人再回忆一遍错误答案。
        """
        rec = self._items.get(fid)
        if not rec:
            return None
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
            del self._items[fid]
            self._order.remove(fid)
            self.save()
            return True
        return False

    def clear_reviewed(self):
        """清掉已毕业（掌握）的题，保留仍在复习的。"""
        for fid in [i for i in self._order if self._items[i].get("reviewed")]:
            del self._items[fid]
            self._order.remove(fid)
        self.save()

    def stats(self, now=None):
        """汇总复习概况，供面板展示。"""
        now = time.time() if now is None else now
        due = self.due_items(now)
        return {
            "total": len(self._order),
            "due": len(due),
            "upcoming": len(self.upcoming(now)),
            "mastered": sum(1 for r in self.all() if r.get("reviewed")),
        }
