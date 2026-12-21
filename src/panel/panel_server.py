# -*- coding: utf-8 -*-
"""OCS 小管家 · 本地控制台（8770）

定位：监控为主。
- 读 relay_debug.log / relay_audit.log / 测试日志 / 进程状态，不写答题数据
- 例外：错题本页是「待裁决疑点」队列，人点「订正答案」会经 wrongbook.fix →
  answer_memory.human_correct 写入本地记忆库（这是唯一会写数据的入口，verify=人工判系统对）
- 独立端口独立进程，崩了也不影响 8765 答题主服务
"""
import os
import io
import re
import json
import time
import hashlib
import fnmatch
import datetime
import subprocess
import secrets
import hmac
import threading
import queue
import urllib.request
import urllib.error
import urllib.parse
try:
    import psutil
except Exception:
    psutil = None
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                  # 答题系统
import sys
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
try:
    import usage_stats          # 今日 token / 言溪调用记账（与 relay 共用同一份文件）
except Exception:
    usage_stats = None
try:
    import answer_counter       # 累计作答持久计数器（与 relay 共用同一份文件）
except Exception:
    answer_counter = None
try:
    import wrongbook            # 错题本数据（与 relay 共用同一份 wrongbook.json）
except Exception:
    wrongbook = None
DEBUG_LOG = os.path.join(ROOT, "relay_debug.log")
AUDIT_LOG = os.path.join(ROOT, "relay_audit.log")
# 测试实例（8766）写的是另一套日志；面板要能看到测试期流水，必须一起读
TEST_DEBUG_LOG = os.path.join(ROOT, "relay_test_debug.log")
TEST_AUDIT_LOG = os.path.join(ROOT, "relay_test_audit.log")
# 下面三个是开发树里的压测产物，分发包里根本没有。
# 以前写成绝对路径 D:\ai\OCS小管家\...，换机器、换安装路径必然指空。
# 改成按 ROOT 的上一级推导（包里 ROOT 是「程序」、开发树是「答题系统」），
# 文件不在时一律安全降级：read_text 返回空、卡片显示空值，不抛异常。
BASE = os.path.dirname(ROOT)                  # 安装根 / 工程根
SECURITY_LOG = os.path.join(ROOT, "panel_security.log")
LIB_EXTS = {"js": "application/javascript; charset=utf-8",
            "css": "text/css; charset=utf-8",
            "glb": "model/gltf-binary",
            "gltf": "model/gltf+json",
            "png": "image/png",
            "jpg": "image/jpeg",
            "bin": "application/octet-stream"}
TEST_ROOT = os.path.join(BASE, "测试")
TEST_LOG = os.path.join(TEST_ROOT, "夜间压测", "edge_to_1130.log")
BATCH_STATE = os.path.join(TEST_ROOT, "_跑批状态.json")   # 浸泡每轮覆盖写
CTRL_STATE = os.path.join(TEST_ROOT, "_主控状态.json")    # 通宵主控每 30s 覆盖写

PANEL_VERSION = "1.0.0+m5"
PANEL_PORT = 8770
RELAY_PORT = 8765
TIKU_PORT = 8060
_PANEL_STARTED_AT = time.time()
REFRESH_SEC = 4
MAX_POST_BODY = 64 * 1024
IDLE_AFTER_SEC = 60          # 这么久没人访问就降低 build 频率
IDLE_REFRESH_SEC = 30        # 空闲时最多 30 秒补一次快照
STATIC_MAX_BYTES = 8 * 1024 * 1024
STATIC_CACHE_LIMIT = 128 * 1024
STATIC_CHUNK = 64 * 1024
WB_GET_TTL = 2.0
AUTH_FAIL_WINDOW = 60
AUTH_FAIL_LIMIT = 10
_PANEL_AUTH_LOCK = threading.Lock()
_PANEL_AUTH_FAILS = {}
PANEL_SESSION_COOKIE = "OCS_PANEL_SESS"
PANEL_SESSION_ENV = "OCS_PANEL_SESSION_MAX"
PANEL_SESSION_DEFAULT = 1800
PANEL_SESSION_MIN = 60
PANEL_SESSION_LIMIT = 1024
PANEL_NO_SESSION_ENV = "OCS_PANEL_NO_SESSION"
PANEL_SESSION_ERROR = "需要有效的面板会话，请刷新页面后重试"
_PANEL_SESSIONS = {}
_PANEL_SESSIONS_LOCK = threading.Lock()

# M6：给启动器一个轻量的“这是哪版代码”指纹（含四页 HTML）。只看相对路径/大小/mtime_ns，
# 不读 three.min.js 等大文件全文；结果缓存 5 秒，避免每个 /api/version 都扫盘。
_CODE_FP_CACHE = {"mono": 0.0, "value": "", "files": 0}
_CODE_FP_LOCK = threading.Lock()
_CODE_FP_TTL = 5.0


def _code_fingerprint_files():
    """返回 (相对路径, 绝对路径) 列表，覆盖面板服务本体、lib/ 与四页 HTML。"""
    found = []
    main_py = os.path.join(HERE, "panel_server.py")
    if os.path.isfile(main_py):
        found.append(("panel_server.py", main_py))
    for name in ("console.html", "show.html", "show3d.html", "wrongbook.html"):
        full = os.path.join(HERE, name)
        if os.path.isfile(full):
            found.append((name, full))
    lib_dir = os.path.join(HERE, "lib")
    if os.path.isdir(lib_dir):
        for root, dirs, files in os.walk(lib_dir):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            for fn in sorted(files):
                if fnmatch.fnmatch(fn, "*.before*"):
                    continue
                full = os.path.join(root, fn)
                if not os.path.isfile(full):
                    continue
                rel = os.path.relpath(full, HERE).replace("\\", "/")
                found.append((rel, full))
    found.sort(key=lambda item: item[0])
    return found


def _code_fingerprint_info(force=False):
    """返回 (16 位指纹, 参与文件数)；短缓存，force=True 时强制重扫。"""
    now = time.monotonic()
    with _CODE_FP_LOCK:
        if (not force and _CODE_FP_CACHE["value"]
                and now - _CODE_FP_CACHE["mono"] < _CODE_FP_TTL):
            return _CODE_FP_CACHE["value"], _CODE_FP_CACHE["files"]
        h = hashlib.sha256()
        files = _code_fingerprint_files()
        for rel, full in files:
            try:
                st = os.stat(full)
            except OSError:
                continue
            h.update(("%s|%d|%d\n" % (rel, st.st_size, st.st_mtime_ns)).encode("utf-8"))
        value = h.hexdigest()[:16]
        _CODE_FP_CACHE.update({"mono": now, "value": value, "files": len(files)})
        return value, len(files)


def code_fingerprint(force=False):
    """面板代码指纹（panel_server.py + lib/ 递归 + 四页 HTML），16 位十六进制。"""
    return _code_fingerprint_info(force)[0]


def _panel_host_ok(host, port):
    """Host 只允许本机回环；含空白/凭证/路径/非回环主机一律拒绝，缺失拒绝。"""
    if not host or any(ch.isspace() for ch in host):
        return False
    if "@" in host or "/" in host or "\\" in host:
        return False
    try:
        u = urllib.parse.urlsplit("http://" + host)
    except ValueError:
        return False
    name = (u.hostname or "").lower()
    if name == "localhost":
        name = "127.0.0.1"
    if name not in ("127.0.0.1", "::1"):
        return False
    try:
        p = u.port
    except ValueError:
        return False
    return p is None or p == int(port)


def _panel_origin_kind(origin, port):
    if not origin:
        return "none"
    if _panel_origin_ok(origin, port):
        return "loopback"
    try:
        u = urllib.parse.urlsplit(origin)
    except ValueError:
        return "origin"
    if u.scheme in ("chrome-extension", "moz-extension"):
        return "ext"
    return "origin"


def _panel_auth_limited(ip):
    now = time.monotonic()
    with _PANEL_AUTH_LOCK:
        q = _PANEL_AUTH_FAILS.get(ip)
        if not q:
            return False
        q[:] = [t for t in q if t > now - AUTH_FAIL_WINDOW]
        if not q:
            _PANEL_AUTH_FAILS.pop(ip, None)
            return False
        return len(q) >= AUTH_FAIL_LIMIT


def _panel_auth_fail(ip):
    now = time.monotonic()
    with _PANEL_AUTH_LOCK:
        q = _PANEL_AUTH_FAILS.setdefault(ip, [])
        q[:] = [t for t in q if t > now - AUTH_FAIL_WINDOW]
        q.append(now)


def _panel_no_session():
    return os.environ.get(PANEL_NO_SESSION_ENV, "").strip() == "1"


def _panel_session_ttl():
    raw = os.environ.get(PANEL_SESSION_ENV, "").strip()
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return PANEL_SESSION_DEFAULT
    return max(PANEL_SESSION_MIN, value)


def _panel_session_prune_locked(now):
    ttl = _panel_session_ttl()
    stale = [sid for sid, sess in _PANEL_SESSIONS.items()
             if now - sess["last_seen"] > ttl]
    for sid in stale:
        _PANEL_SESSIONS.pop(sid, None)
    if len(_PANEL_SESSIONS) > PANEL_SESSION_LIMIT:
        ordered = sorted(_PANEL_SESSIONS.items(), key=lambda item: item[1]["last_seen"])
        for sid, _ in ordered[:len(_PANEL_SESSIONS) - PANEL_SESSION_LIMIT]:
            _PANEL_SESSIONS.pop(sid, None)


def _panel_session_new(now=None):
    now = time.monotonic() if now is None else now
    sid = secrets.token_urlsafe(32)
    sess = {"csrf": secrets.token_urlsafe(32), "created_at": now, "last_seen": now}
    with _PANEL_SESSIONS_LOCK:
        _panel_session_prune_locked(now)
        _PANEL_SESSIONS[sid] = sess
        _panel_session_prune_locked(now)
    return sid, dict(sess)


def _panel_session_get(sid, now=None):
    if not sid:
        return None
    now = time.monotonic() if now is None else now
    ttl = _panel_session_ttl()
    with _PANEL_SESSIONS_LOCK:
        _panel_session_prune_locked(now)
        sess = _PANEL_SESSIONS.get(sid)
        if sess is None or now - sess["last_seen"] > ttl:
            _PANEL_SESSIONS.pop(sid, None)
            return None
        sess["last_seen"] = now
        return dict(sess)


def _panel_cookie_sid(cookie_header):
    for part in (cookie_header or "").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name == PANEL_SESSION_COOKIE:
            return value.strip()
    return ""


def _panel_session_cookie(sid):
    return "%s=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=%d" % (
        PANEL_SESSION_COOKIE, sid, _panel_session_ttl())


def _panel_ensure_session(cookie_header, now=None):
    now = time.monotonic() if now is None else now
    sid = _panel_cookie_sid(cookie_header)
    sess = _panel_session_get(sid, now)
    if sess is not None:
        return sid, sess, False
    sid, sess = _panel_session_new(now)
    return sid, sess, True


def _panel_origin_ok(origin, port):
    """POST 的 Origin 白名单：同源本机地址。无 Origin 视为本机脚本/旧客户端放行。"""
    if not origin:
        return True
    try:
        u = urllib.parse.urlsplit(origin)
    except ValueError:
        return False
    if u.scheme != "http" or u.path not in ("", "/"):
        return False
    host = (u.hostname or "").lower()
    if host == "localhost":
        host = "127.0.0.1"
    if host != "127.0.0.1":
        return False
    try:
        return u.port == int(port)
    except (TypeError, ValueError):
        return False
# 面板每 4 秒刷新一次、一次要查 4 个端口，子进程不带这个标志时
# 每查一次就在桌面闪一个黑框（用户实际遭遇过）。统一在这里关掉。
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

TODAY = datetime.date.today().isoformat()

# 一条完整的作答记录：“时间 … 题型=… 数学=…\n题目:\n…\n采用答案(来源): 答案  耗时=…s”
# 12.x 起时间行与“题目:”之间多了“完整性: 正常”一行，旧日志没有，
# 所以中间允许 0~2 行附加信息；用前瞻挡住下一个“时间”行，避免把下一块吞进来。
RE_BLOCK = re.compile(
    r"时间 (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) 题型=(\w+) 数学=(\w+)\r?\n"
    r"(?:(?!时间\s)(?:[^\r\n]*\r?\n)){0,2}?"
    r"题目:\r?\n(.*?)\r?\n采用答案\(([^)]*)\): (.*?)\s+耗时=([\d.]+)s", re.S)
RE_ERR = re.compile(r"\[错误\] (.*?)\r?\n")

CACHE = {"ready": False, "rev": 0}
# 端口判活结果的短缓存：build() 里 8765/8060 各问一次，worker 又每 4 秒一轮，
# 同一秒内的重复查询没必要重走一遍连接表/子进程。
_ALIVE_CACHE = {}
# 只读快照版本与 SSE 订阅。rev 只在进程内单调递增，不持久化、不跨进程同步。
EVENT_SSE_PATH = "/api/v1/events"
EVENT_QUEUE_MAX = 64
EVENT_HEARTBEAT_SEC = 15.0
_EVENT_REV = 0
_EVENT_LOCK = threading.RLock()
_EVENT_SUBS = set()
_EVENT_SUB_LOCK = threading.Lock()
_TEXT_CACHE = {}             # path -> (mtime_ns, size, normalized_text)
_JSON_CACHE = {}             # path -> (mtime_ns, size, parsed)
_STATIC_CACHE = {}           # (path, mtime_ns, size, nav) -> bytes
_BUILD_LOCK = threading.RLock()
_PANEL_STOP = threading.Event()
_LAST_BUILD_TS = 0.0
_LAST_ACCESS = time.time()
_WB_GET_CACHE = {"t": 0.0, "sig": None, "data": None}
_WB_EVENT_SIG = None
_WB_EVENT_LOCK = threading.Lock()
WRONGBOOK_MODE_ENV = "OCS_PANEL_WRONGBOOK_MODE"
WRONGBOOK_CMD_TIMEOUT = 5.0
WRONGBOOK_CMD_LOG = os.path.join(ROOT, "wrongbook_cmd.log")
WRONGBOOK_STAMP_SUFFIX = ".stamp"
_WB_CMD_LOCK = threading.Lock()
_WB_CMD_LOG_LOCK = threading.Lock()
_WB_CMD_STATS = {"total": 0, "failed": 0, "direct_fallbacks": 0,
                 "last_failed_at": None, "last_failed_kind": None}

# 统一导航：注入到四个页面底部右侧，点一下就直接切页面，不用记三个网址。
# 用独立 id 与内联样式，避免和各页面自己的 CSS 打架。
# 皮肤跟随 body[data-theme]：四页都是浅底/深底两种底，这里只换底色与文字色，
# 位置、尺寸、内边距、字号一个字不动（四页共享的贴底坐标）。
NAV_TMPL = """<style>
#navx{position:fixed;right:16px;bottom:16px;z-index:99999;display:flex;gap:4px;
padding:5px;border-radius:99px;background:#0c121b;
border:1px solid rgba(120,200,255,.20);
box-shadow:0 10px 30px rgba(0,0,0,.5);font:500 13.5px/1 system-ui,"Microsoft YaHei",sans-serif}
#navx a{display:block;padding:9px 15px;border-radius:99px;color:#9fb6c9;
text-decoration:none;letter-spacing:.02em;white-space:nowrap;
transition:color var(--d-med,.2s) var(--ease,ease),background-color var(--d-med,.2s) var(--ease,ease)}
#navx a:hover{color:#e6f6ff;background:rgba(60,162,221,.12)}
#navx a.on{color:var(--accent);background:var(--accent-soft);font-weight:600}
body[data-theme="magma"] #navx a:hover{background:rgba(233,110,58,.12)}
body[data-theme="abyss"] #navx a:hover, body[data-theme="midnight"] #navx a:hover{background:rgba(123,147,184,.12)}
body[data-theme="abyss"] #navx a.on, body[data-theme="midnight"] #navx a.on{background:var(--accent-soft);color:var(--accent)}
body[data-theme="porcelain"] #navx{background:#fff;border-color:rgba(20,50,70,.16);
box-shadow:0 8px 24px rgba(20,40,60,.14)}
body[data-theme="porcelain"] #navx a{color:#3f5162}
body[data-theme="porcelain"] #navx a:hover{color:#0b2b3a;background:rgba(24,108,145,.10)}
</style>
<div id="navx">
<a href="/" %s>控制台</a><a href="/show" %s>展示页</a><a href="/3d" %s>3D 沙盘</a><a href="/wrongbook" %s>错题本</a>
</div>
"""


def bucket(src):
    """把各种来源标签收敛成五类，便于算命中率。

    注意：大学引擎/本地扩展是本地算的，不能混进 model，
    否则"模型调用量"会被高估。
    """
    src = src or ""
    if "引擎" in src or "本地扩展" in src:
        return "engine"
    if "本地" in src:
        return "guard"
    if "题库" in src:
        return "tiku"
    if "言溪" in src:
        return "arb"
    return "model"


def clean_q(text):
    """题干压成一行，去掉固定包装词。

    发给模型的实际 prompt 长这样：
      你是一名严谨的大学答题助手，只输出答案…
      这是【单选题】，只有一个正确选项。
      题目：<真正的题干>
      选项：A. … B. …
      只输出正确选项的一个字母，如 A。
    流水里要能直接读题，所以从“题目：”处切开，去掉前面的角色设定与题型说明，
    再去掉结尾的输出指令；没有“题目：”的老格式（如题库直发）仍按【题型】前缀清理。
    """
    t = text.replace("\r", " ").replace("\n", " ")
    m = re.search(r"题目[:：]\s*", t)
    if m:
        t = t[m.end():]
    t = re.sub(r"^\s*【[^】]*】\s*", "", t)
    t = re.sub(r"\s*只输出[^。]*。?\s*$", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _file_sig(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def read_text(path):
    sig = _file_sig(path)
    if sig is None:
        _TEXT_CACHE.pop(path, None)
        return ""
    hit = _TEXT_CACHE.get(path)
    if hit is not None and hit[0] == sig:
        return hit[1]
    try:
        with io.open(path, encoding="utf-8", errors="ignore") as fh:
            t = fh.read()
    except Exception:
        return ""
    # Windows 文本模式写日志落的是 CRLF，而本文件的正则全按 \n 写。
    # 不归一的话整份日志一个块都匹配不到：统计（读持久计数器）有数，
    # 流水列表却是 0 条。统一成 \n 后再解析。
    t = t.replace("\r\n", "\n").replace("\r", "\n")
    _TEXT_CACHE[path] = (sig, t)
    if len(_TEXT_CACHE) > 128:
        _TEXT_CACHE.clear()
        _TEXT_CACHE[path] = (sig, t)
    return t


def port_alive(port):
    """端口上有没有进程在 LISTEN —— 只查连接表，不建连接。

    不能再用 connect_ex：本机内核在「目标端口无人监听」时，TCP 连接失败要约 2 秒
    才返回，而成功路径只要 0–15ms。服务停着时 build() 里的两次调用就要白等 2 秒，
    把整次刷新拖到 3 秒。查连接表不发包，永远毫秒级。
    结果缓存 1 秒：worker 每 4 秒刷一次、每个请求也会触发 build，不必反复遍历整张表。
    """
    now = time.time()
    hit = _ALIVE_CACHE.get(port)
    if hit is not None and now - hit[0] < 1.0:
        return hit[1]
    up = _listen_now(port)
    _ALIVE_CACHE[port] = (now, up)
    return up


def _listen_now(port):
    """真正的查询：psutil 优先，缺了退回 netstat；两条路都不建连接。"""
    if psutil is not None:
        try:
            for c in psutil.net_connections(kind="tcp"):
                la = getattr(c, "laddr", None)
                if la and getattr(la, "port", None) == port and c.status == psutil.CONN_LISTEN:
                    return True
            return False
        except Exception:
            pass      # 权限不足等情况拿不到全表，退回 netstat，绝不让面板崩
    cmd = ["netstat", "-ano"] if os.name == "nt" else ["netstat", "-an"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                             errors="ignore", timeout=3,
                             creationflags=_NO_WINDOW).stdout
    except Exception:
        return False
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4 or not parts[0].lower().startswith("tcp"):
            continue
        if not any(p.upper().startswith("LISTEN") for p in parts):
            continue
        # Windows：TCP  127.0.0.1:8765  0.0.0.0:0  LISTENING  92248
        # macOS：  tcp4  0  0  127.0.0.1.8770  *.*  LISTEN
        if parts[1].endswith(":%d" % port) or parts[3].endswith(".%d" % port):
            return True
    return False


def pid_on_port(port):
    """谁在监听这个端口。

    有 psutil 就直接查系统连接表，不拉子进程、不产生任何窗口；
    没有 psutil 才退回 netstat，并且必须带 CREATE_NO_WINDOW，否则每次查询都会闪窗。
    """
    if psutil is not None:
        try:
            for c in psutil.net_connections(kind="tcp"):
                la = c.laddr
                if la and getattr(la, "port", None) == port and c.pid \
                        and c.status == psutil.CONN_LISTEN:
                    return int(c.pid)
            return None
        except Exception:
            pass
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                             encoding="utf-8", errors="ignore", timeout=8,
                             creationflags=_NO_WINDOW).stdout
        for line in out.splitlines():
            parts = line.split()
            # TCP  127.0.0.1:8765  0.0.0.0:0  LISTENING  92248
            if (len(parts) >= 5 and parts[3] == "LISTENING"
                    and parts[-1].isdigit()
                    and parts[1].endswith(":%d" % port)):
                return int(parts[-1])
    except Exception:
        pass
    return None


def mem_mb(pid):
    if not pid:
        return None
    if psutil is not None:
        try:
            return round(psutil.Process(int(pid)).memory_info().rss / 1048576.0, 1)
        except Exception:
            pass
    try:
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="ignore", timeout=8,
                             creationflags=_NO_WINDOW).stdout
        line = out.strip().splitlines()[0] if out.strip() else ""
        cells = [c.strip('"') for c in line.split('","')]
        if len(cells) >= 5:
            kb = cells[-1].replace(" K", "").replace(",", "").strip()
            return round(int(kb) / 1024.0, 1)
    except Exception:
        pass
    return None


def real_qtype(raw, fallback):
    """以题干里的【题型】标记为准，标记缺失才用接口传的 model 字段。
    测试工具与题库调用方常把 model 统一写成 completion，直接用会全部显示成填空。"""
    for mark, val in (("多选题", "multiple"), ("单选题", "single"),
                      ("判断题", "judgement"), ("填空题", "completion"),
                      ("问答题", "qa")):
        if "【%s】" % mark in raw:
            return val
    return fallback


def scan_debug():
    # 跨零点后必须按“当天”过滤，不能沿用进程启动时的常量，否则新一天的记录全被丢掉
    today = datetime.date.today().isoformat()
    rows = []
    log_blocks = 0
    for path, inst in ((DEBUG_LOG + ".1", "日常"), (DEBUG_LOG, "日常"),
                       (TEST_DEBUG_LOG + ".1", "测试"), (TEST_DEBUG_LOG, "测试")):
        txt = read_text(path)
        for m in RE_BLOCK.finditer(txt):
            ts, qtype, ismath, q, src, ans, used = m.groups()
            log_blocks += 1
            if not ts.startswith(today):
                continue
            rows.append({
                "ts": ts, "qtype": real_qtype(q, qtype), "math": ismath == "True",
                "q": clean_q(q), "ans": ans.strip()[:80],
                "src": src, "b": bucket(src), "used": float(used),
                "inst": inst,
            })
    rows.sort(key=lambda r: r["ts"])
    total = len(rows)
    # 累计作答优先读持久计数器（日志轮转也不丢、只增不减）；模块缺失时回退到日志块数
    if answer_counter is not None:
        total_all = (answer_counter.read_total("relay")
                     + answer_counter.read_total("relay_test"))
        # 今日作答同样改读持久值：同一天只增不减，跨零点才归零；
        # 不再数日志块，否则 8MB 日志一轮转，数字就从 6 万掉回 3 万
        try:
            total = (answer_counter.read_day("relay")
                     + answer_counter.read_day("relay_test"))
        except Exception:
            pass
    else:
        total_all = log_blocks
    agg = {"guard": 0, "engine": 0, "tiku": 0, "model": 0, "arb": 0}
    by_qtype = {}
    for r in rows:
        by_qtype[r["qtype"]] = by_qtype.get(r["qtype"], 0) + 1
    # 来源构成改读持久的“今日按来源”计数，和今日总数同口径；
    # 计数器模块缺失时退回日志留存口径
    if answer_counter is not None:
        src_today = {}
        for pref in ("relay", "relay_test"):
            for k, v in (answer_counter.read_day_src(pref) or {}).items():
                src_today[k] = src_today.get(k, 0) + int(v)
        for label, n in src_today.items():
            k = bucket(label)
            agg[k] = agg.get(k, 0) + n
    else:
        for r in rows:
            agg[r["b"]] = agg.get(r["b"], 0) + 1
    # 今日总数里来源已不可考（日志轮转删掉）的部分，前端画成灰块，不硬猜
    lost = max(0, total - sum(agg.values()))
    used = [r["used"] for r in rows]
    used_sorted = sorted(used)
    avg = round(sum(used) / len(used), 2) if used else 0
    p95 = round(used_sorted[int(len(used_sorted) * 0.95) - 1], 2) if used else 0
    # 最近一小时
    now = datetime.datetime.now()
    last_hour = 0
    # 近 60 分钟按分钟聚合，供前端画分时柱
    buckets = [0] * 60
    # 优先用持久分钟桶：日志两分钟轮转一次，“近一小时”若数日志块只会剩最近两分钟的量
    mins = {}
    if answer_counter is not None:
        try:
            for pref in ("relay", "relay_test"):
                for k, v in (answer_counter.read_minutes(pref) or {}).items():
                    mins[k] = mins.get(k, 0) + int(v)
        except Exception:
            mins = {}
    if mins:
        for k, v in mins.items():
            try:
                dt = datetime.datetime.strptime(k, "%Y-%m-%d %H:%M")
            except Exception:
                continue
            gap = int((now - dt).total_seconds() // 60)
            if 0 <= gap < 60:
                buckets[59 - gap] += v
                last_hour += v
    else:
        for r in rows:
            try:
                dt = datetime.datetime.strptime(r["ts"], "%Y-%m-%d %H:%M:%S")
            except Exception:
                continue
            if (now - dt).total_seconds() <= 3600:
                last_hour += 1
            gap = int((now - dt).total_seconds() // 60)
            if 0 <= gap < 60:
                buckets[59 - gap] += 1
    minute_labels = [(now - datetime.timedelta(minutes=59 - i)).strftime("%H:%M")
                     for i in range(60)]
    # 错误行没有时间戳，用“今日第一条记录的位置”切段统计，并合并 8765/8766 四个日志文件
    errs = 0
    errs_client = 0
    for path in (DEBUG_LOG + ".1", DEBUG_LOG, TEST_DEBUG_LOG + ".1", TEST_DEBUG_LOG):
        txt = read_text(path)
        if not txt:
            continue
        start = None
        for m in RE_BLOCK.finditer(txt):
            if m.group(1).startswith(today):
                start = m.start()
                break
        if start is None:
            continue
        for m in RE_ERR.finditer(txt[start:]):
            msg = m.group(1)
            if "10054" in msg or "10053" in msg or "10058" in msg:
                errs_client += 1
            else:
                errs += 1
    # 本地守卫（规则判定）的最快响应，展示页用它替代写死的 0.01s
    gused = [r["used"] for r in rows if r["b"] == "guard"]
    guard_ms = round(min(gused), 2) if gused else None
    # 耗时分档：<0.1s / <1s / <3s / <5s / >=5s
    hist = [0, 0, 0, 0, 0]
    for u in used:
        if u < 0.1:
            hist[0] += 1
        elif u < 1:
            hist[1] += 1
        elif u < 3:
            hist[2] += 1
        elif u < 5:
            hist[3] += 1
        else:
            hist[4] += 1
    # 各来源速度：中位与 P95（速度必须从日志里的逐题耗时算，仍属留存口径）
    src_speed = {}
    for key in ("guard", "engine", "tiku", "model", "arb"):
        xs = sorted(r["used"] for r in rows if r["b"] == key)
        if xs:
            src_speed[key] = {"n": len(xs), "median": round(xs[len(xs) // 2], 2),
                              "p95": round(xs[min(len(xs) - 1, max(0, int(len(xs) * 0.95) - 1))], 2)}
        else:
            src_speed[key] = {"n": 0, "median": None, "p95": None}
    # 道数和上面的来源构成对齐（今日口径），只把中位/P95 留给留存样本，
    # 否则同一来源在两张表上数字不一样（如模型 4820 vs 4719）
    if answer_counter is not None:
        for key in src_speed:
            src_speed[key]["n"] = agg.get(key, src_speed[key]["n"])
    bad = {"empty": sum(1 for r in rows if not r["ans"]),
           "slow5": hist[4], "err": errs}
    return {
        "total": total, "last_hour": last_hour, "total_all": total_all,
        "retained": len(rows),          # 明细表只统计日志里还留着的作答，与今日总数不同口径
        "lost": lost,                   # 今日总数里日志已轮转、来源不可考的道数
        "guard_ms": guard_ms,
        "by_source": agg, "by_qtype": by_qtype,
        "avg": avg, "p95": p95,
        "minute": buckets, "minute_labels": minute_labels,
        "hist": hist, "src_speed": src_speed, "bad": bad,
        "recent": rows[-45:][::-1],
        "err_server": errs, "err_client": errs_client,
        "last_ts": rows[-1]["ts"] if rows else None,
    }


def scan_test():
    txt = read_text(TEST_LOG)
    if not txt:
        return None
    rounds = txt.count("边界 fuzz 种子 ")
    total_q = 0
    for m in re.finditer(r"共 (\d+) 道", txt):
        total_q += int(m.group(1))
    bad = 0
    for pat in (r"本地硬答错 (\d+)", r"抢答 (\d+)", r"请求错误：(\d+)"):
        for m in re.finditer(pat, txt):
            bad += int(m.group(1))
    probe_all = 0
    probe_model = 0
    probe_right = 0
    for m in re.finditer(r"探针 (\d+) 道：本地已覆盖 (\d+)，交模型 (\d+)", txt):
        probe_all += int(m.group(1))
        probe_model += int(m.group(3))
    for m in re.finditer(r"其中模型答对 (\d+)", txt):
        probe_right += int(m.group(1))
    tail = txt.strip().splitlines()[-3:]
    return {
        "rounds": rounds, "total": total_q, "bad": bad,
        "probe_all": probe_all, "probe_model": probe_model,
        "probe_right": probe_right, "tail": tail,
    }


def scan_audit():
    # 当前文件 + 滚动出来的 .1 一起读，否则历史审计全丢，面板会显示 0 条不一致
    txt = (read_text(AUDIT_LOG + ".1") + read_text(AUDIT_LOG)
           + read_text(TEST_AUDIT_LOG + ".1") + read_text(TEST_AUDIT_LOG))
    hits = txt.count("[审计]")
    # 审计结论只有三种真实取值：一致 / 疑似不一致 / 接近(格式差异)
    same = len(re.findall(r"结论=一致", txt))
    suspect = len(re.findall(r"结论=疑似不一致", txt))
    close = len(re.findall(r"结论=接近", txt))
    last = None
    m = re.findall(r"\[审计\] (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", txt)
    if m:
        last = m[-1]
    # 今日口径：审计行自带时间戳，可逐行筛
    day = datetime.date.today().isoformat()
    t_hits = t_same = t_sus = t_close = 0
    for line in txt.splitlines():
        if "[审计]" not in line or day not in line:
            continue
        t_hits += 1
        if "结论=一致" in line:
            t_same += 1
        elif "结论=疑似不一致" in line:
            t_sus += 1
        elif "结论=接近" in line:
            t_close += 1
    def _items(day_only=False, suspect_only=False, limit=14):
        """解析审计块，给前端一份可以逐条看的明细。"""
        out = []
        for blk in txt.split("=" * 60):
            if "[审计]" not in blk:
                continue
            m = re.search(r"\[审计\] (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) 来源=(\S+) 结论=(\S+)", blk)
            if not m:
                continue
            ts, src, verdict = m.groups()
            if day_only and not ts.startswith(day):
                continue
            if suspect_only and "疑似" not in verdict:
                continue
            qm = re.search(r"题目:\s*\n(.+?)\n本系统答案:", blk, re.S)
            am = re.search(r"本系统答案:\s*(.+)", blk)
            # 对照答案的括号里可能还套着括号（如 "模型(免费Flash，非题库)"），取到最后一个 )
            rm = re.search(r"对照答案\((.+)\)\s*:\s*(.+)", blk)
            q = qm.group(1).replace("\n", " ") if qm else ""
            q = re.sub(r"这是【[^】]*】。?\s*", "", q)
            q = re.sub(r"^题目[:：]\s*", "", q)
            q = re.sub(r"\s*只输出.*$", "", q).strip()[:52]
            out.append({"ts": ts, "src": src, "verdict": verdict, "q": q,
                        "sys": (am.group(1).strip()[:20] if am else ""),
                        "ref": (rm.group(2).strip()[:20] if rm else "")})
        return out[-limit:][::-1]

    return {"hits": hits, "same": same, "suspect": suspect,
            "close": close, "last": last,
            "today_hits": t_hits, "today_same": t_same,
            "today_suspect": t_sus, "today_close": t_close,
            "recent": _items(limit=14),
            "today_suspect_list": _items(day_only=True, suspect_only=True, limit=8)}


def read_balance():
    """余额：按“基准 + 本地记账”推算，避免反复登录智谱后台。

    zhipu_balance.txt 第一行写真实余额（元），第二行写读该余额的时间（YYYY-MM-DD HH:MM）。
    显示值 = 基准余额 - 基准时间之后本地记账的模型费用，前端标注“≈ 推算”。
    文件只有一行时按纯手动录入处理，不做扣减。
    """
    p = os.path.join(ROOT, "zhipu_balance.txt")
    if not os.path.exists(p):
        return None
    try:
        lines = [x.strip() for x in read_text(p).strip().splitlines() if x.strip()]
        if not lines:
            return None
        base = float(lines[0].replace("元", "").strip())
        mtime = datetime.datetime.fromtimestamp(os.path.getmtime(p)).strftime("%m-%d %H:%M")
        basetime = lines[1] if len(lines) > 1 else None
        snap = None
        if len(lines) > 2:
            try:
                snap = float(lines[2])
            except Exception:
                snap = None
        if basetime:
            # 快照是“基准日那一刻已花的当天累计”。cost_since 从基准日 00:00 起全量累计，
            # 两者相减正好等于“基准之后的花费”——当天、跨天、隔多天都成立。
            # 若没用快照（老格式或同步失败），只能退回按天粗扣，会在基准日多扣一段。
            spent = 0.0
            if usage_stats is not None:
                # 只扣智谱厂商自己的花费，DeepSeek 的钱不再从智谱余额里扣
                base_cost = usage_stats.vendor_cost_since("zhipu", basetime[:10])
                spent = max(0.0, base_cost - snap) if snap is not None else base_cost
            return {"amount": round(base - spent, 4), "base": base,
                    "spent": round(spent, 4), "basetime": basetime,
                    "snapshot": snap, "estimate": True, "mtime": mtime}
        return {"amount": base, "base": base, "spent": 0.0,
                "basetime": None, "estimate": False, "mtime": mtime}
    except Exception:
        return None


DS_BAL_CACHE = {"t": 0.0, "d": None}
DS_BAL_URL = "https://api.deepseek.com/user/balance"
DS_BAL_TTL = 60


def read_deepseek_balance():
    """DeepSeek 官方余额接口（GET /user/balance），60 秒缓存。
    失败不抛异常，返回带 error 的结构，面板照常渲染。"""
    now = time.time()
    cached = DS_BAL_CACHE["d"]
    if cached is not None and now - DS_BAL_CACHE["t"] < DS_BAL_TTL:
        return cached
    try:
        try:
            import deepseek_fallback as ds
        except Exception:
            ds = None
        k = ds.key() if ds is not None else None
        if not k:
            out = {"available": False, "balance": None, "granted": None,
                   "topped_up": None, "error": "未配置 deepseek_key.txt"}
        else:
            req = urllib.request.Request(
                DS_BAL_URL,
                headers={"Authorization": "Bearer " + k, "Accept": "application/json"},
                method="GET")
            with urllib.request.urlopen(req, timeout=12) as r:
                res = json.loads(r.read().decode("utf-8"))
            infos = res.get("balance_infos") or []
            cny = next((x for x in infos if x.get("currency") == "CNY"),
                       infos[0] if infos else {})

            def _f(key):
                try:
                    return float(cny.get(key))
                except Exception:
                    return None
            out = {"available": bool(res.get("is_available")),
                   "balance": _f("total_balance"), "granted": _f("granted_balance"),
                   "topped_up": _f("topped_up_balance"), "error": None}
    except Exception:
        out = {"available": False, "balance": None, "granted": None,
               "topped_up": None, "error": "余额接口请求失败"}
    out["updated"] = datetime.datetime.now().strftime("%H:%M:%S")
    DS_BAL_CACHE["t"] = now
    DS_BAL_CACHE["d"] = out
    return out


def build_vendors():
    """整合两个厂商的今日消费与余额，控制台 / 展示页统一从这里取数。"""
    vs = usage_stats.vendor_summary() if usage_stats else {"groups": {}}
    groups = vs.get("groups") or {}
    zhipu_bal = read_balance()
    ds_bal = read_deepseek_balance()
    z = groups.get("zhipu") or {}
    d = groups.get("deepseek") or {}
    return {
        "zhipu": {
            "label": "智谱", "today_cost": z.get("cost", 0.0),
            "calls": z.get("calls", 0), "tokens": z.get("tokens", 0),
            "models": z.get("models", {}),
            "balance": (zhipu_bal or {}).get("amount"),
            "balance_estimate": (zhipu_bal or {}).get("estimate"),
            "balance_base": (zhipu_bal or {}).get("base"),
            "balance_spent": (zhipu_bal or {}).get("spent"),
            "basetime": (zhipu_bal or {}).get("basetime"),
            "balance_error": None if zhipu_bal else "无余额基准",
        },
        "deepseek": {
            "label": "DeepSeek", "today_cost": d.get("cost", 0.0),
            "calls": d.get("calls", 0), "tokens": d.get("tokens", 0),
            "models": d.get("models", {}),
            "balance": ds_bal.get("balance"),
            "balance_available": ds_bal.get("available"),
            "balance_updated": ds_bal.get("updated"),
            "balance_error": ds_bal.get("error"),
        },
    }


TEST_STATUS = os.path.join(TEST_ROOT, "运行状态.json")
_ENV = {"t": 0.0, "d": None}
def _list_test_procs():
    r"""扫进程命令行，只留脚本路径落在 测试\ 下的 python 进程。psutil 不可用时返回空。

    只对「路径确实落在 测试\ 下」的进程再取 create_time / memory_info：
    这两个字段要对每个进程各问一次内核，370 个进程就要 1.9 秒，而真正命中的
    通常 0~2 个。整次 build() 的时间大头一度就在这里。
    """
    if psutil is None:
        return []
    out = []
    prefix = os.path.normcase(os.path.abspath(TEST_ROOT)) + os.sep
    try:
        for pr in psutil.process_iter(["pid", "cmdline"]):
            try:
                cmd = pr.info.get("cmdline") or []
                py = next((x for x in cmd if x.lower().endswith(".py")), None)
                if not py:
                    continue
                if not os.path.isabs(py):
                    try:
                        py = os.path.join(pr.cwd(), py)
                    except Exception:
                        continue
                p = os.path.normcase(os.path.abspath(py))
                if not p.startswith(prefix):
                    continue
                ct = None
                mi = None
                try:
                    pp = psutil.Process(pr.info["pid"])
                    ct = pp.create_time()
                    mi = pp.memory_info()
                except Exception:
                    pass
                out.append({
                    "pid": pr.info["pid"], "script": os.path.basename(py),
                    "mins": int((time.time() - ct) / 60) if ct else None,
                    "mem": round(mi.rss / 1048576.0, 1) if mi else None,
                })
            except Exception:
                continue
    except Exception:
        return []
    return out


def scan_env():
    r"""测试实例环境：现查现算，不写死任何测试名或时长。

    - 8766 测试实例：端口、PID、内存，每次 build 都查
    - 活动测试进程：扫 python 进程，命令行脚本路径落在 测试\ 下的才算（每 60 秒扫一次）
    - 细进度：读 测试\运行状态.json 心跳，超过 60 秒未更新即标记“心跳中断”
    """
    now = time.time()
    if not (_ENV["d"] and now - _ENV["t"] < 60):
        procs = _list_test_procs()
        hb = None
        try:
            if os.path.exists(TEST_STATUS):
                d = json.loads(read_text(TEST_STATUS))
                upd = d.get("updated") or ""
                try:
                    age = int((datetime.datetime.now() - datetime.datetime.strptime(
                        upd, "%Y-%m-%d %H:%M:%S")).total_seconds())
                except Exception:
                    age = None
                hb = {"name": d.get("name"), "pid": d.get("pid"), "hours": d.get("hours"),
                      "round": d.get("round"), "total": d.get("total"), "bad": d.get("bad"),
                      "started": d.get("started"), "updated": upd, "age": age,
                      "fresh": (age is not None and age < 60)}
        except Exception:
            hb = None
        _ENV["t"] = now
        _ENV["d"] = {"procs": procs, "hb": hb}
    env = dict(_ENV["d"])
    up = port_alive(8766)
    pid6 = pid_on_port(8766) if up else None
    env.update({"up": up, "pid": pid6, "mem": mem_mb(pid6) if pid6 else None,
                "root": TEST_ROOT})
    return env


def _read_json(path):
    sig = _file_sig(path)
    if sig is None:
        _JSON_CACHE.pop(path, None)
        return None
    hit = _JSON_CACHE.get(path)
    if hit is not None and hit[0] == sig:
        return hit[1]
    try:
        with io.open(path, encoding="utf-8") as f:
            obj = json.load(f)
    except Exception:
        return None
    _JSON_CACHE[path] = (sig, obj)
    if len(_JSON_CACHE) > 64:
        _JSON_CACHE.clear()
        _JSON_CACHE[path] = (sig, obj)
    return obj


def _maybe_notify_batch_done(s, alive):
    """批跑从"跑着"变成"停了"的那一刻发一封通知（旁路，只在面板进程里做）。

    判据用状态文件里的 ts（跑批每轮都会刷新），同一份 ts 只发一次；
    重复发信的去重还有 notify 自己的 10 分钟窗口兜底。
    """
    global _BATCH_LAST
    try:
        ts = s.get("ts")
        if not ts or alive:
            return
        if _BATCH_LAST == ts:
            return
        if not (s.get("answers") or 0):
            return                      # 一次都没答就跑挂了，没有汇总意义
        _BATCH_LAST = ts
        import notify                   # 延迟导入：面板不该因为通知模块缺失起不来
        notify.batch_done(total=int(s.get("answers") or 0), ok=int(s.get("ok") or 0),
                          seconds=float(s.get("elapsed_min") or 0) * 60.0)
    except Exception:
        pass


_BATCH_LAST = None


def read_batch():
    """跑批状态：数字只从两个状态文件读，面板不自己推算。

    浸泡每轮写 _跑批状态.json（题次/对错/目录），主控每 30s 写 _主控状态.json
    （重启次数/截止时刻）。超过 10 分钟没更新就当作已停，避免显示昨天残留的数字。
    """
    s = _read_json(BATCH_STATE) or {}
    c = _read_json(CTRL_STATE) or {}
    alive, age = False, None
    ts = s.get("ts")
    if ts:
        try:
            age = (datetime.datetime.now() - datetime.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")).total_seconds()
            alive = bool(s.get("running")) and age < 600
        except Exception:
            pass
    _maybe_notify_batch_done(s, alive)
    return {"alive": alive, "dir": s.get("dir"), "answers": s.get("answers"),
            "ok": s.get("ok"), "bad": s.get("bad"), "rate": s.get("rate"),
            "round": s.get("round"), "pool": s.get("pool"), "until": s.get("until"),
            "elapsed_min": s.get("elapsed_min"), "updated": ts,
            "age_sec": int(age) if age is not None else None,
            "soak_restarts": c.get("soak_restarts"), "relay_restarts": c.get("relay_restarts"),
            "ctrl_until": c.get("until"), "ctrl_updated": c.get("ts"),
            "relay_alive": _ctrl_alive(c, "relay_alive"),
            "soak_alive_ctrl": _ctrl_alive(c, "soak_alive")}


def _ctrl_alive(c, key):
    """主控状态只信 3 分钟内的；主控被停掉后旧文件会一直躺着说“活着”。"""
    ts = c.get("ts")
    if not ts:
        return False
    try:
        age = (datetime.datetime.now() - datetime.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")).total_seconds()
    except Exception:
        return False
    return bool(c.get(key)) and age < 180


def build():
    global _LAST_BUILD_TS
    with _BUILD_LOCK:
        return _build_locked()


def _build_locked():
    global _LAST_BUILD_TS
    t0 = time.time()
    relay_up = port_alive(RELAY_PORT)
    tiku_up = port_alive(TIKU_PORT)
    relay_pid = pid_on_port(RELAY_PORT) if relay_up else None
    tiku_pid = pid_on_port(TIKU_PORT) if tiku_up else None
    snap = {
        "ok": True,
        "ready": True,
        "error": "",
        "error_code": "",
        "now": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "today": datetime.date.today().isoformat(),
        "svc": {
            "relay": {"up": relay_up, "port": RELAY_PORT, "pid": relay_pid,
                      "mem": mem_mb(relay_pid)},
            "tiku": {"up": tiku_up, "port": TIKU_PORT, "pid": tiku_pid,
                     "mem": mem_mb(tiku_pid)},
        },
        "answer": scan_debug(),
        "test": scan_test(),
        "audit": scan_audit(),
        "usage": usage_stats.today_summary() if usage_stats else {},
        "balance": read_balance(),
        "vendors": build_vendors(),
        "batch": read_batch(),
        "env": scan_env(),
    }
    CACHE.clear()
    CACHE.update(snap)
    _LAST_BUILD_TS = time.time()
    _event_bump("snapshot")
    # 只在明显变慢时打一行：日志本来就多，正常的 100~300ms 不值得占位，
    # 但一旦又出现"某个判活/读日志走了 2 秒"的回归，这一行能直接指出时间点。
    cost = time.time() - t0
    if cost > 1.0:
        print("[面板] build 耗时 %.2fs（relay=%s tiku=%s）"
              % (cost, relay_up, tiku_up))


def _touch_access():
    global _LAST_ACCESS
    _LAST_ACCESS = time.time()


def _event_payload(type_, rev):
    """SSE 事件只暴露类型、版本号与时间，严禁携带题目/答案/token/日志正文。"""
    return {"type": str(type_), "rev": int(rev), "at": time.time()}


def _event_publish(type_, rev):
    event = _event_payload(type_, rev)
    with _EVENT_SUB_LOCK:
        subs = list(_EVENT_SUBS)
    for q in subs:
        try:
            q.put_nowait(event)
        except queue.Full:
            # 慢订阅不能阻塞构建/命令线程；丢弃本次通知，后续拉取快照兜底。
            pass
    return event


def _event_bump(type_):
    """递增进程内 rev，写回当前快照，并发布一条事件。"""
    global _EVENT_REV
    with _EVENT_LOCK:
        _EVENT_REV += 1
        rev = _EVENT_REV
        CACHE["rev"] = rev
        _event_publish(type_, rev)
        return rev


def _event_subscribe():
    q = queue.Queue(maxsize=EVENT_QUEUE_MAX)
    with _EVENT_LOCK:
        with _EVENT_SUB_LOCK:
            _EVENT_SUBS.add(q)
            rev = _EVENT_REV
            q.put_nowait(_event_payload("snapshot", rev))
    return q


def _event_unsubscribe(q):
    """幂等注销；连接断开或服务停止后都不应残留订阅。"""
    with _EVENT_SUB_LOCK:
        _EVENT_SUBS.discard(q)


def _event_wake_all():
    """服务停止时唤醒阻塞在 queue.get(timeout=15) 的 SSE 处理器。"""
    with _EVENT_SUB_LOCK:
        subs = list(_EVENT_SUBS)
    for q in subs:
        try:
            q.put_nowait(None)
        except queue.Full:
            pass


def _event_write(handler, text):
    try:
        handler.wfile.write(text.encode("utf-8"))
        handler.wfile.flush()
        return True
    except Exception:
        return False


def _event_stream(handler, subscription, stop_event=None, timeout=None):
    """SSE 主循环：初始 snapshot 已在订阅时入队，超时则发心跳注释。"""
    stop = _PANEL_STOP if stop_event is None else stop_event
    wait = EVENT_HEARTBEAT_SEC if timeout is None else timeout
    while not stop.is_set():
        try:
            event = subscription.get(timeout=wait)
        except queue.Empty:
            if not _event_write(handler, ": ping\n\n"):
                break
            continue
        except Exception:
            break
        if event is None:
            break
        try:
            payload = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        except Exception:
            continue
        if not _event_write(handler, "data: " + payload + "\n\n"):
            break


def _ensure_fresh(max_age):
    """访问时按需补一次快照；build 失败时保留上一次快照。"""
    if CACHE.get("ready") and time.time() - _LAST_BUILD_TS <= max_age:
        return
    try:
        build()
    except Exception as e:
        try:
            CACHE["error"] = "%s" % e
            CACHE["error_code"] = "snapshot_refresh_failed"
        except Exception:
            pass


def worker():
    global _LAST_ACCESS
    while not _PANEL_STOP.is_set():
        try:
            _wrongbook_event_check()
        except Exception:
            pass
        idle = time.time() - _LAST_ACCESS
        if idle < IDLE_AFTER_SEC or not CACHE.get("ready"):
            try:
                build()
            except Exception as e:
                CACHE["error"] = "%s" % e
                CACHE["error_code"] = "snapshot_refresh_failed"
        _PANEL_STOP.wait(IDLE_REFRESH_SEC if idle >= IDLE_AFTER_SEC else REFRESH_SEC)


def _security_log(reason, raw, *, result="deny", action="", origin=None, host=None,
                  path=None, ip="", rate=0, session_mode=None):
    """鉴权/静态拒绝审计；只记边界字段，不记 token、body 或题目内容。"""
    try:
        def clean(value, limit):
            try:
                text = str(value if value is not None else "")
            except Exception:
                text = ""
            return text.encode("unicode_escape").decode("ascii", "replace").replace(" ", "_")[:limit]
        shown_path = clean(raw if path is None else path, 300)
        shown_origin = clean("none" if origin is None else origin, 300)
        shown_host = clean("-" if host is None else host, 200)
        shown_session = ("off" if _panel_no_session() else "on") if session_mode is None else session_mode
        line = "%s [panel] rid=%s ip=%s host=%s origin=%s path=%s action=%s kind=%s result=%s rate=%d session=%s\n" % (
            time.strftime("%Y-%m-%d %H:%M:%S"), secrets.token_hex(4), clean(ip, 64),
            shown_host, shown_origin, shown_path, clean(action or "-", 120),
            clean(reason, 60), result, int(bool(rate)), clean(shown_session, 16))
        with open(SECURITY_LOG, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def _resolve_lib(raw):
    """解析 /lib/ 后面的原始 URL；合法返回 (绝对路径, 类型)，否则 (None, 原因)。"""
    value = raw
    for _ in range(5):
        nxt = urllib.parse.unquote(value)
        if nxt == value:
            break
        value = nxt
    else:
        return None, "encoded"
    if "%" in value:
        return None, "encoded"
    if not value or re.search(r"[\x00-\x1f\x7f]", value):
        return None, "control"
    if ".." in value or "\\" in value or value.startswith("/"):
        return None, "traversal"
    if re.match(r"^[A-Za-z]:", value) or ":" in value:
        return None, "drive"
    parts = value.split("/")
    if any(p in ("", ".") for p in parts):
        return None, "segment"
    for part in parts:
        if part != part.strip() or part.endswith("."):
            return None, "segment"
        if re.search(r'[<>"|?*#]', part):
            return None, "character"
        stem = part.split(".", 1)[0].upper()
        if (stem in {"CON", "PRN", "AUX", "NUL"}
                or re.match(r"^(COM|LPT)[1-9]$", stem)):
            return None, "reserved"
    ext = parts[-1].rsplit(".", 1)[-1].lower() if "." in parts[-1] else ""
    if ext not in LIB_EXTS:
        return None, "extension"
    root = os.path.realpath(os.path.join(HERE, "lib"))
    cand = os.path.realpath(os.path.join(root, *parts))
    try:
        root_n = os.path.normcase(root)
        cand_n = os.path.normcase(cand)
        if os.path.commonpath([root_n, cand_n]) != root_n:
            return None, "outside"
    except ValueError:
        return None, "outside"
    if not os.path.isfile(cand):
        return None, "missing"
    return cand, LIB_EXTS[ext]


def _wrongbook_path():
    if wrongbook is None:
        return None
    return os.environ.get("OCS_WRONGBOOK") or getattr(wrongbook, "DEFAULT_PATH", None)


def _wrongbook_stamp(path):
    """旁路失效戳：读不到时返回空串，现有 TTL+mtime/size 兜底继续生效。"""
    if not path:
        return ""
    try:
        with open(str(path) + WRONGBOOK_STAMP_SUFFIX, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except Exception:
        return ""


def _wrongbook_event_check(force=False, sig=None):
    """观察错题本文件/旁路戳；只有签名变化（或命令完成强制）才发布事件。"""
    global _WB_EVENT_SIG
    if sig is None:
        path = _wrongbook_path()
        sig = (_file_sig(path) if path else None, _wrongbook_stamp(path))
    with _WB_EVENT_LOCK:
        old = _WB_EVENT_SIG
        if not force:
            if old is None:
                _WB_EVENT_SIG = sig
                return False
            if old == sig:
                return False
        _WB_EVENT_SIG = sig
    _event_bump("wrongbook")
    return True


def _invalidate_wrongbook_cache():
    _WB_GET_CACHE.update({"t": 0.0, "sig": None, "data": None})


def _wrongbook_mode():
    """仅精确的 command 启用命令模式；空值/非法值/大小写或空格不符都落回 direct。"""
    return "command" if os.environ.get(WRONGBOOK_MODE_ENV) == "command" else "direct"


def _read_relay_token():
    tok = (os.environ.get("OCS_RELAY_TOKEN") or "").strip()
    if tok:
        return tok
    for d in (ROOT, os.path.join(BASE, "程序"), os.path.join(BASE, "src"), BASE):
        try:
            with open(os.path.join(d, ".relay.token"), "r", encoding="utf-8") as f:
                value = f.read().strip()
            if value:
                return value
        except Exception:
            continue
    return ""


def _wrongbook_cmd_note(ok, direct=False, kind=""):
    with _WB_CMD_LOCK:
        _WB_CMD_STATS["total"] += 1
        if not ok:
            _WB_CMD_STATS["failed"] += 1
            _WB_CMD_STATS["last_failed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _WB_CMD_STATS["last_failed_kind"] = str(kind or "error")[:40]
        if direct:
            _WB_CMD_STATS["direct_fallbacks"] += 1


def _wrongbook_cmd_snapshot():
    with _WB_CMD_LOCK:
        data = dict(_WB_CMD_STATS)
    data["mode"] = _wrongbook_mode()
    return data


def _log_wrongbook_command(action, ok, started, kind):
    """只记动作、结果、耗时、错误类别，不记录任何题干/答案正文。"""
    try:
        record = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "src": "panel",
            "action": str(action)[:32],
            "result": "ok" if ok else "error",
            "ok": bool(ok),
            "ms": round((time.perf_counter() - started) * 1000.0, 1),
            "error": str(kind or ("ok" if ok else "error"))[:40],
        }
        line = json.dumps(record, ensure_ascii=False)
        with _WB_CMD_LOG_LOCK:
            with open(WRONGBOOK_CMD_LOG, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:
        pass


def _wrongbook_direct_result(p, payload):
    """旧直写路径原样保留：direct 模式下仍由 panel 进程自己写错题本。"""
    fid = payload.get("id")
    ok, err, key, wrote = False, None, None, False
    if wrongbook is None:
        err = "错题本模块未加载"
    if wrongbook is not None:
        try:
            book = wrongbook.WrongBook()
            if p.endswith("/undo"):
                r = book.undo_last()
                ok, err = bool(r.get("ok")), r.get("error")
            elif not fid:
                err = "缺少 id"
            elif p.endswith("/fix"):
                r = book.fix(fid, payload.get("answer"), ans_text=payload.get("ans_text"))
                ok, err, key = bool(r.get("ok")), r.get("error"), r.get("key")
                wrote = bool(r.get("memory_written"))
            elif p.endswith("/dismiss"):
                ok = book.dismiss(fid, note=payload.get("note") or "") is not None
            elif p.endswith("/restart"):
                ok = book.restart(fid) is not None
            elif p.endswith("/grade"):
                ok = book.review(fid, bool(payload.get("success"))) is not None
            elif p.endswith("/review"):
                ok = book.mark_reviewed(fid) is not None
            else:
                ok = book.remove(fid)
        except Exception as e:
            ok, err = False, "%s: %s" % (type(e).__name__, str(e)[:120])
    return ok, err, key, wrote


def _wrongbook_dispatch(action, payload):
    """command 模式：转发给 relay 内部命令入口，失败时绝不退化成直写。"""
    started = time.perf_counter()
    ok, err, key, wrote, kind = False, None, None, False, "error"
    token = _read_relay_token()
    if not token:
        err, kind = "无法读取主服务控制 token，无法修改错题本，请先启动主服务", "no_token"
    else:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:%d/_internal/wrongbook/%s" % (RELAY_PORT, action),
            data=body, method="POST",
            headers={"Content-Type": "application/json", "X-OCS-Token": token})
        try:
            with urllib.request.urlopen(req, timeout=WRONGBOOK_CMD_TIMEOUT) as resp:
                status = getattr(resp, "status", 200)
                raw = resp.read()
            if status != 200:
                err, kind = "主服务返回错误（HTTP %s），错题本未修改" % status, "http"
            else:
                try:
                    obj = json.loads(raw.decode("utf-8"))
                except Exception:
                    obj = None
                if not isinstance(obj, dict) or "ok" not in obj:
                    err, kind = "主服务返回了无法识别的结果，错题本未修改", "bad_json"
                else:
                    ok = bool(obj.get("ok"))
                    key = obj.get("key")
                    wrote = bool(obj.get("memory_written"))
                    if ok:
                        err, kind = None, "ok"
                    else:
                        err = "主服务未能修改错题本：%s" % (obj.get("error") or "未知错误")
                        kind = "business"
        except urllib.error.HTTPError as e:
            err = "主服务返回错误（HTTP %s），错题本未修改" % e.code
            kind = "http"
            try:
                e.close()
            except Exception:
                pass
        except urllib.error.URLError as e:
            if isinstance(getattr(e, "reason", None), TimeoutError):
                err = "主服务响应超时，错题本未修改，请稍后重试"
                kind = "timeout"
            else:
                err = "主服务未运行或无法连接，无法修改错题本，请先启动主服务"
                kind = "unavailable"
        except TimeoutError:
            err, kind = "主服务响应超时，错题本未修改，请稍后重试", "timeout"
        except OSError:
            err = "主服务未运行或无法连接，无法修改错题本，请先启动主服务"
            kind = "unavailable"
        except Exception:
            err, kind = "转发错题本命令失败，请检查主服务日志", "forward_error"
    _wrongbook_cmd_note(ok, direct=False, kind=kind)
    _log_wrongbook_command(action, ok, started, kind)
    return ok, err, key, wrote


def _wrongbook_payload():
    """GET /api/wrongbook 的短 TTL 缓存；文件 mtime/size 变化立即失效。"""
    now = time.time()
    path = _wrongbook_path()
    stamp = _wrongbook_stamp(path)
    sig = (_file_sig(path) if path else None, stamp)
    hit = _WB_GET_CACHE
    try:
        # relay/外部写者只更新旁路戳时，缓存签名会变；这是“旁路戳写入后”的通知点。
        _wrongbook_event_check(sig=sig)
    except Exception:
        pass
    if hit["data"] is not None and now - hit["t"] < WB_GET_TTL and hit["sig"] == sig:
        return hit["data"]
    items = []
    stats = {"total": 0, "due": 0, "upcoming": 0, "mastered": 0}
    last_action = None
    error = ""
    error_code = ""
    if wrongbook is None:
        error = "错题本模块未加载，无法读取错题本。"
        error_code = "wrongbook_unavailable"
    else:
        try:
            book = wrongbook.WrongBook()
            items = book.all()
            if not isinstance(items, list):
                items = []
            get_stats = book.stats()
            if isinstance(get_stats, dict):
                stats = get_stats
            last_action = getattr(book, "_last_action", None)
        except Exception:
            items = []
            error = "错题本读取失败，请稍后重试。"
            error_code = "wrongbook_read_failed"
    data = {"ok": not error, "items": items, "stats": stats, "last_action": last_action,
            "error": error, "error_code": error_code,
            "memory_feedback": bool(wrongbook.memory_feedback_enabled())
            if wrongbook is not None else False}
    hit.update({"t": now, "sig": sig, "data": data, "stamp": stamp})
    return data


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send_file(self, path, ctype, nav=None, csrf=None, cookie=None):
        try:
            st = os.stat(path)
        except OSError:
            self.send_error(404)
            return
        if st.st_size > STATIC_MAX_BYTES:
            self.send_error(413, "static file too large")
            return
        cacheable = csrf is None
        key = (os.path.abspath(path), st.st_mtime_ns, st.st_size, nav) if cacheable else None
        data = _STATIC_CACHE.get(key) if key is not None else None
        if data is None and (nav is not None or st.st_size <= STATIC_CACHE_LIMIT):
            try:
                with io.open(path, "rb") as fh:
                    data = fh.read()
            except OSError:
                self.send_error(404)
                return
            text = None
            if nav is not None:
                # 在 </body> 前插导航；没有 body 收尾就追加到末尾
                on = ['class="on"' if i == nav else "" for i in range(4)]
                bar = NAV_TMPL % tuple(on)
                text = data.decode("utf-8", "ignore")
                if "</body>" in text:
                    text = text.replace("</body>", bar + "</body>", 1)
                else:
                    text += bar
            if csrf is not None:
                # CSRF 与当前会话绑定；含 CSRF 的 HTML 不跨会话进静态缓存。
                if text is None:
                    text = data.decode("utf-8", "ignore")
                meta = '<meta name="csrf-token" content="%s">' % csrf
                if "</head>" in text:
                    text = text.replace("</head>", meta + "</head>", 1)
                else:
                    text = meta + text
            if text is not None:
                data = text.encode("utf-8")
            if key is not None and len(data) <= STATIC_CACHE_LIMIT:
                _STATIC_CACHE[key] = data
                if len(_STATIC_CACHE) > 64:
                    _STATIC_CACHE.clear()
                    _STATIC_CACHE[key] = data
        length = len(data) if data is not None else st.st_size
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        if data is not None:
            self.wfile.write(data)
            return
        try:
            with io.open(path, "rb") as fh:
                while True:
                    chunk = fh.read(STATIC_CHUNK)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _file(self, name, ctype, nav=None, csrf=None, cookie=None):
        """固定 HTML 页面；name 只由本文件里的常量传入。"""
        path = os.path.join(HERE, name)
        if not os.path.isfile(path):
            self.send_error(404)
            return
        self._send_file(path, ctype, nav, csrf=csrf, cookie=cookie)

    def _page(self, name, ctype, nav):
        """页面响应：默认签发/续用会话，并把该会话的 CSRF 注入 HTML。"""
        csrf = None
        cookie = None
        if not _panel_no_session():
            sid, sess, is_new = _panel_ensure_session(self.headers.get("Cookie"))
            csrf = sess["csrf"]
            if is_new:
                cookie = _panel_session_cookie(sid)
        self._file(name, ctype, nav=nav, csrf=csrf, cookie=cookie)

    def _stream_events(self):
        subscription = _event_subscribe()
        # 流结束后不要复用这条连接；客户端断开/服务停止都要能及时回收线程。
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            _event_stream(self, subscription)
        finally:
            _event_unsubscribe(subscription)

    def do_GET(self):
        _touch_access()
        p = self.path.split("?")[0]
        port = getattr(self.server, "server_port", PANEL_PORT)
        if not _panel_host_ok(self.headers.get("Host"), port):
            _security_log("host", "", origin=self.headers.get("Origin"), host=self.headers.get("Host"),
                          path=p, ip=(self.client_address[0] if self.client_address else ""),
                          action="read")
            self.send_error(403)
            return
        if p == EVENT_SSE_PATH:
            self._stream_events()
        elif p in ("/", "/index.html", "/console"):
            self._page("console.html", "text/html; charset=utf-8", 0)
        elif p in ("/show", "/show.html"):
            self._page("show.html", "text/html; charset=utf-8", 1)
        elif p in ("/3d", "/3d.html"):
            self._page("show3d.html", "text/html; charset=utf-8", 2)
        elif p in ("/wrongbook", "/wrongbook.html"):
            self._page("wrongbook.html", "text/html; charset=utf-8", 3)
        elif p.startswith("/lib/"):
            # 只允许 lib/ 白名单内的静态文件；所有拒绝都伪装成 404 并记安全日志
            raw = p[5:]
            path, info = _resolve_lib(raw)
            if path is None:
                _security_log("lib/" + info, raw)
                self.send_error(404)
                return
            self._send_file(path, info)
        elif p == "/api/version":
            fp, file_count = _code_fingerprint_info()
            payload = {"ok": True, "version": PANEL_VERSION, "fingerprint": fp,
                       "pid": os.getpid(), "started_at": _PANEL_STARTED_AT,
                       "files": file_count}
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        elif p == "/api/status":
            _ensure_fresh(IDLE_REFRESH_SEC)
            with _BUILD_LOCK:
                snap = dict(CACHE)
            if not snap.get("ready"):
                status = 503
                payload = {"ok": False, "ready": False,
                           "error": snap.get("error") or "服务尚未就绪，请稍后重试",
                           "error_code": snap.get("error_code") or "service_not_ready"}
            else:
                status = 200
                payload = snap
            payload = dict(payload)
            try:
                rev = int(payload.get("rev", _EVENT_REV))
            except (TypeError, ValueError):
                rev = _EVENT_REV
            payload["rev"] = rev
            payload["wrongbook_cmd"] = _wrongbook_cmd_snapshot()
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-OCS-Rev", str(rev))
            self.end_headers()
            self.wfile.write(data)
        elif p == "/api/wrongbook":
            payload = _wrongbook_payload()
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200 if payload.get("ok") else 503)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_error(404)

    def _post_error(self, code, message):
        data = json.dumps({"ok": False, "error": message}, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _post_session_check(self, ip, origin, host, path):
        """写命令会话/CSRF 门；不记录 Cookie、CSRF 或 body。"""
        if _panel_no_session():
            return True
        sid = _panel_cookie_sid(self.headers.get("Cookie"))
        sess = _panel_session_get(sid)
        if sess is None:
            _panel_auth_fail(ip)
            _security_log("session", "", origin=origin, host=host, path=path, ip=ip,
                          action="post")
            self._post_error(401, PANEL_SESSION_ERROR)
            return False
        supplied = self.headers.get("X-CSRF-Token") or ""
        if not supplied or not hmac.compare_digest(supplied, sess["csrf"]):
            _panel_auth_fail(ip)
            _security_log("csrf", "", origin=origin, host=host, path=path, ip=ip,
                          action="post")
            self._post_error(401, PANEL_SESSION_ERROR)
            return False
        return True

    def do_POST(self):
        """错题本动作（裁决队列语义）：
        /api/wrongbook/fix      订正答案：默认只改错题本；开关打开才写 memory（verify=人工判系统对）→ fixed
        /api/wrongbook/dismiss  机器没错（题库/尺子错）→ 卡片 dismissed
        /api/wrongbook/restart  已订正/误报拉回待裁决
        /api/wrongbook/undo     撤销上一步（10 秒内）
        /api/wrongbook/grade    旧接口（回忆评分），保留兼容
        /api/wrongbook/review   旧接口（直接毕业），保留兼容
        /api/wrongbook/remove   删除
        只接受同源 JSON POST：校验 Origin、Content-Type、长度上限与 JSON 结构。
        """
        _touch_access()
        p = self.path.split("?")[0]
        port = getattr(self.server, "server_port", PANEL_PORT)
        ip = (self.client_address[0] if self.client_address else "")
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        if _panel_auth_limited(ip):
            _security_log("rate", "", origin=origin, host=host, path=p, ip=ip,
                          action="post", result="deny", rate=1)
            self._post_error(429, "请求过于频繁，请稍后重试")
            return
        allowed = ("/api/wrongbook/fix", "/api/wrongbook/dismiss", "/api/wrongbook/restart",
                   "/api/wrongbook/undo", "/api/wrongbook/grade", "/api/wrongbook/review",
                   "/api/wrongbook/remove")
        if p not in allowed:
            self.send_error(404)
            return
        if not _panel_host_ok(host, port):
            _panel_auth_fail(ip)
            _security_log("host", "", origin=origin, host=host, path=p, ip=ip, action="post")
            self._post_error(403, "Host 必须是本机地址")
            return
        origin_kind = _panel_origin_kind(origin, port)
        if origin_kind not in ("none", "loopback"):
            _panel_auth_fail(ip)
            _security_log(origin_kind, "", origin=origin, host=host, path=p, ip=ip,
                          action="post", rate=1)
            self._post_error(403, "跨源请求被拒绝")
            return
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            _security_log("action", ctype, origin=origin, host=host, path=p, ip=ip,
                          action="post", rate=1)
            self._post_error(415, "Content-Type 必须是 application/json")
            return
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except (TypeError, ValueError):
            length = -1
        if length < 0:
            _security_log("length", str(length), origin=origin, host=host, path=p, ip=ip,
                          action="post", rate=1)
            self._post_error(400, "Content-Length 非法")
            return
        if length > MAX_POST_BODY:
            _security_log("length", str(length), origin=origin, host=host, path=p, ip=ip,
                          action="post", rate=1)
            self._post_error(413, "请求体过大（上限 %d 字节）" % MAX_POST_BODY)
            return
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            _security_log("json", "", origin=origin, host=host, path=p, ip=ip,
                          action="post", rate=1)
            self._post_error(400, "JSON 格式错误")
            return
        if not isinstance(payload, dict):
            _security_log("json", "top-level", origin=origin, host=host, path=p, ip=ip,
                          action="post", rate=1)
            self._post_error(400, "JSON 顶层必须是对象")
            return
        if not self._post_session_check(ip, origin, host, p):
            return
        if _wrongbook_mode() == "command":
            ok, err, key, wrote = _wrongbook_dispatch(p.rsplit("/", 1)[-1], payload)
        else:
            ok, err, key, wrote = _wrongbook_direct_result(p, payload)
            _wrongbook_cmd_note(ok, direct=True, kind="direct")
        _security_log("ok", "", origin=origin, host=host, path=p, ip=ip, action="post",
                      result="allow")
        _invalidate_wrongbook_cache()
        # 命令完成即通知；成功的业务结果不在此判断，客户端收到后仍会拉快照核对。
        _wrongbook_event_check(force=True)
        data = json.dumps({"ok": ok, "error": err, "key": key, "memory_written": wrote},
                          ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class PanelHTTPServer(ThreadingHTTPServer):
    """监听队列放大 + 显式 daemon 线程。

    默认 request_queue_size 只有 5（socketserver 的历史值）。页面一回车要连取
    7 支 <script src> 外加几个 /api，而且每个请求都是独立连接（HTTP/1.0，不复用），
    快速连刷时一次性 SYN 很容易把队列顶满，内核直接回 RST —— 浏览器侧表现为
    net::ERR_CONNECTION_REFUSED，某支后处理脚本没到，页面就静悄悄没有 Bloom
    （实测 1/40~1/130，雾底 199.2 变 221.5）。这里放到 128，队列不再是瓶颈。
    """
    request_queue_size = 128
    daemon_threads = True


def main():
    if port_alive(PANEL_PORT):
        print("【已在运行】端口 %d 已有面板在监听。" % PANEL_PORT)
        raise SystemExit(0)
    build()
    _PANEL_STOP.clear()
    worker_thread = threading.Thread(target=worker, name="ocs-panel-refresh", daemon=True)
    worker_thread.start()
    srv = PanelHTTPServer(("127.0.0.1", PANEL_PORT), Handler)
    print("OCS 控制台已启动： http://127.0.0.1:%d/   （四个页面右下角可互跳）" % PANEL_PORT)
    if _panel_no_session():
        print("面板会话鉴权：已关闭（OCS_PANEL_NO_SESSION=1，回退 M4-a 兼容口径）。")
    else:
        print("面板会话鉴权：开启（Cookie %s；写命令必须带 X-CSRF-Token；会话 %d 秒）。" % (
            PANEL_SESSION_COOKIE, _panel_session_ttl()))
    print("监控只读；错题本「订正答案」会写入本地记忆库（verify=人工判系统对）。按 Ctrl+C 停止。")
    try:
        srv.serve_forever()
    finally:
        _PANEL_STOP.set()
        _event_wake_all()
        worker_thread.join(timeout=1.5)
        srv.server_close()


if __name__ == "__main__":
    main()
