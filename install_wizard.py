# -*- coding: utf-8 -*-
"""OCS 小管家 · 图形安装向导 / 控制台

两个独立入口，职责分开：
  - 双击「启动小管家.bat」（等价命令行参数 --console）：
    直接进入控制台并自动拉起服务（看状态、启动/停止、改配置），不弹向导。
  - 双击「安装向导.bat」（等价命令行参数 --wizard）：
    强制从第一步开始走安装向导（自检 → 装依赖 → 选模式 → 拿 Key → 填写 → 启动）。
  - 不带参数运行：按 .wizard_state.json 自动判断（已安装进控制台，否则进向导）。

默认界面是本地 Web 向导（wizard_server.py + 向导界面/，B 方案）。
带 --tk 可强制旧 tkinter 界面；Web 向导启动失败时也会自动退回旧界面。
旧界面代码完整保留，只用 Python 标准库，不引入任何额外依赖。
"""

import json
import os

# Windows 高 DPI：必须在导入 tkinter 之前声明，否则 150% 缩放下窗口会被系统二次放大，
# 底部按钮被推到屏幕外。
if os.name == "nt":
    try:
        import ctypes
        ctypes.windll.user32.SetProcessDpiAwarenessContext(-4)
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox
from tkinter import ttk

# psutil 是可选依赖（打包清单里没有它），只用来"不建连接地查端口在不在听"。
# 缺了必须能照常跑：下面 port_listening 会自动退回解析 netstat。
try:
    import psutil
except Exception:
    psutil = None

# ---------------- 路径 ----------------
BASE = os.path.dirname(os.path.abspath(__file__))
KEY_PATH = os.path.join(BASE, "zhipu_key.txt")
STATE_PATH = os.path.join(BASE, ".wizard_state.json")
LOG_PATH = os.path.join(BASE, "向导启动日志.txt")
DEFAULT_PORT = 8765

# 免费题库聚合器 tikuAdapter：仅 Windows 随包发行，监听本机 8060。
# macOS 不提供该程序，相关逻辑用「exe 是否存在」判断后自动跳过。
TIKU_DIR = os.path.join(BASE, "题库", "tikuAdapter")
TIKU_EXE = os.path.join(TIKU_DIR, "tikuAdapter.exe")
TIKU_PORT = 8060
TIKU_ADAPTER_URL = "http://127.0.0.1:%d" % TIKU_PORT
# tikuAdapter 上游把监听地址写死 0.0.0.0:8060（main.go 里 server.Run("0.0.0.0:8060")），
# 不认 --host/--addr 参数，也不能改 exe。只能靠 Windows 防火墙挡住入站，只留本机可用。
TIKU_FW_RULE = "ocs-tikuAdapter-deny-in"
# 主服务写出的可选凭证文件（统一放包根目录，代码在「程序」子目录，其 credentials 会找上一级）
DEEPSEEK_KEY_PATH = os.path.join(BASE, "deepseek_key.txt")
YANXI_TOKEN_PATH = os.path.join(BASE, "yanxi_token.txt")


def mask_secret(value):
    """可选凭证的展示掩码（Python/JS 两份实现共用同一组规则）。

    空串/空白 -> ""；长度 < 12 -> "****"；否则首 6 + "****" + 末 4。
    只用于界面展示，不参与任何业务判断。
    """
    text = (value or "").strip()
    if not text:
        return ""
    if len(text) < 12:
        return "****"
    return text[:6] + "****" + text[-4:]


def find_app_dir():
    """程序目录：分发包内叫「程序」，公开仓叫「src」，本机开发树叫「答题系统」。"""
    for name in ("程序", "src", "答题系统"):
        d = os.path.join(BASE, name)
        if os.path.isfile(os.path.join(d, "smart_relay.py")):
            return d
    return None


APP_DIR = find_app_dir()

# 本地只读控制台：独立进程 panel_server.py，监听 8770，和 8765 主服务不是同一个端口。
# 以前向导把「打开控制台」指向 http://127.0.0.1:8765/panel/，而 8765 没有这个路由，
# 点开只是一段 JSON。现在统一走 8770。
PANEL_PORT = 8770
PANEL_URL = "http://127.0.0.1:%d/" % PANEL_PORT
# 面板日志用 .log 结尾：repack.py 的 PURGE_IN_PACKAGE 会把它剔出分包
PANEL_LOG = os.path.join(BASE, "控制台日志.log")


def find_panel_dir():
    """面板目录：包里是「程序\\panel」，开发树是「答题系统\\panel」。

    统一按 APP_DIR 推导，两种布局都对，不写死任何一层。
    """
    if APP_DIR is None:
        return None
    d = os.path.join(APP_DIR, "panel")
    if os.path.isfile(os.path.join(d, "panel_server.py")):
        return d
    return None


# ---------------- 端口判活（不建连接） ----------------
# 本机内核对「无人监听的端口」返回 TCP 失败要约 2 秒才回（成功路径只要 0–15ms），
# 所以判活只要用 connect_ex，服务停着时每问一次就白等 2 秒。界面每 3 秒问一轮，
# 两次探测就把 Tk 主线程塞满，窗口被 Windows 判成「未响应」——这就是卡死的根。
# 查系统连接表不发包、不走那条失败路径，永远毫秒级。
_LISTEN_CACHE = {}
_LISTEN_TTL = 1.5      # 一次刷新里要问 8765/8770/8060，缓存一下免得重复遍历连接表


def port_listening(port):
    """端口上有没有进程在 LISTEN。只查连接表，绝不建连接。"""
    now = time.time()
    hit = _LISTEN_CACHE.get(port)
    if hit is not None and now - hit[0] < _LISTEN_TTL:
        return hit[1]
    up = _listen_now(port)
    _LISTEN_CACHE[port] = (now, up)
    return up


def _listen_now(port):
    """真正查一次：psutil 优先，缺了退回 netstat；两条路都不建连接。"""
    if psutil is not None:
        try:
            for c in psutil.net_connections(kind="tcp"):
                la = getattr(c, "laddr", None)
                if la and getattr(la, "port", None) == port and c.status == psutil.CONN_LISTEN:
                    return True
            return False
        except Exception:
            pass      # psutil 在部分平台/权限下拿不到全表，退回 netstat，不能让界面崩
    cmd = ["netstat", "-ano"] if os.name == "nt" else ["netstat", "-an"]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                             errors="ignore", timeout=3, creationflags=flags).stdout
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
        # Windows/macOS 用冒号或点分隔，Linux netstat 为 127.0.0.1:PORT；逐列匹配避免平台差异
        for token in parts[1:5]:
            if token.endswith(":%d" % port) or token.endswith(".%d" % port):
                return True
    return False


# ---------------- tikuAdapter 防火墙规则探测（只读） ----------------
# 规则绑的是 exe 绝对路径：用户把包换到别的盘/目录后，旧规则依然存在、名字也对，
# 但已经拦不到新位置的 exe。以前只判断"规则存在与否"，这种情况会被当成已保护。
FW_OK = "ok"             # 规则存在且指向当前 exe
FW_MISSING = "missing"   # 规则不存在
FW_STALE = "stale"       # 规则存在但指向别的路径（过期）


def is_admin_user():
    """当前进程是否带管理员令牌。非 Windows 一律 False。"""
    if os.name != "nt":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _decode_console_bytes(raw):
    """netsh 按控制台代码页输出（中文 Windows 是 GBK），不是 UTF-8；逐级回退避免乱码。"""
    for enc in ("utf-8", "gbk", "mbcs"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("latin-1", errors="replace")


def run_netsh(args, timeout=10):
    """执行一条 netsh 命令，返回 (退出码, 标准输出文本, 标准错误文本)。"""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=flags)
    except Exception as e:
        return -1, "", str(e)
    return (p.returncode, _decode_console_bytes(p.stdout or b""),
            _decode_console_bytes(p.stderr or b""))


# 中文 Windows 的 netsh 输出是本地化的（"程序:"），英文镜像则是 "Program:"；
# 而且不加 verbose 时中文输出根本没有程序路径这一行，命令里必须带 verbose。
_FW_PROGRAM_LABELS = ("program:", "程序:")


def parse_firewall_rule_program(text):
    """从 netsh show rule(verbose) 文本里取程序路径；找不到规则（无该字段）返回 None。"""
    program = None
    for line in text.splitlines():
        s = line.strip()
        low = s.lower()
        for label in _FW_PROGRAM_LABELS:
            if low.startswith(label):
                program = s[len(label):].strip().strip('"')
    return program


def _same_exe_path(a, b):
    if not a or not b:
        return False
    try:
        na = os.path.normcase(os.path.normpath(os.path.expandvars(a)))
        nb = os.path.normcase(os.path.normpath(os.path.expandvars(b)))
    except Exception:
        return False
    return na == nb


def classify_firewall_rule(text, exe_path=TIKU_EXE):
    """把 netsh show rule 的输出归类成三态之一。"""
    program = parse_firewall_rule_program(text or "")
    if program is None:
        return FW_MISSING
    return FW_OK if _same_exe_path(program, exe_path) else FW_STALE


def firewall_rule_state(rule_name=TIKU_FW_RULE, exe_path=TIKU_EXE, runner=None):
    """三态：ok=规则存在且指向当前 exe；missing=规则不存在；stale=存在但指向别处。

    找不到规则时 netsh 退出码是 1、输出一句英文提示；中文系统还可能本地化文案，
    所以只认结构化的 "Program:" 行，不看文案也不只看退出码。
    """
    if os.name != "nt":
        return FW_MISSING
    runner = runner or run_netsh
    _rc, out, _err = runner(["netsh", "advfirewall", "firewall", "show", "rule",
                             "name=%s" % rule_name, "verbose"])
    return classify_firewall_rule(out, exe_path)


def firewall_add_command(rule_name=TIKU_FW_RULE, exe_path=TIKU_EXE):
    """可直接复制到管理员命令行执行的建规则命令（给非管理员用户自救用）。"""
    return ('netsh advfirewall firewall add rule name="%s" dir=in action=block '
            'program="%s" enable=yes profile=any' % (rule_name, exe_path))


def firewall_delete_command(rule_name=TIKU_FW_RULE):
    return 'netsh advfirewall firewall delete rule name="%s"' % rule_name


def firewall_rule_notice(state, program=None, rule_name=TIKU_FW_RULE, exe_path=TIKU_EXE):
    """按三态拼给用户看的提示（含可直接复制的命令）；state=ok 返回空串。"""
    if state == FW_OK:
        return ""
    if state == FW_STALE:
        head = ("未检测到有效的入站拦截规则：旧规则仍指向 %s（不是当前的 %s），"
                "本机 8060 可能对同网段开放。" % (program or "未知路径", exe_path))
        cmds = "%s\n%s" % (firewall_delete_command(rule_name),
                           firewall_add_command(rule_name, exe_path))
    else:
        head = "未检测到入站拦截规则：本机 8060 将对同网段开放。"
        cmds = firewall_add_command(rule_name, exe_path)
    return ("[免费题库] " + head + "请以管理员身份重新运行本向导，或在管理员命令行执行：\n" + cmds)


def ensure_firewall_rule(rule_name=TIKU_FW_RULE, exe_path=TIKU_EXE, runner=None,
                         admin_fn=None, out=print):
    """探测并按需修复入站拦截规则，返回提示文本（已就绪返回空串）。

    普通双击向导默认没有管理员令牌：非管理员只提示不动手，且不阻断启动；
    但提示必须让用户看得见（pythonw 没有控制台，调用方还要把它挂到界面上）。
    """
    if os.name != "nt":
        return ""
    runner = runner or run_netsh
    admin_fn = admin_fn or is_admin_user
    _rc, out_text, _err = runner(["netsh", "advfirewall", "firewall", "show", "rule",
                                  "name=%s" % rule_name, "verbose"])
    program = parse_firewall_rule_program(out_text or "")
    state = classify_firewall_rule(out_text, exe_path)
    if state == FW_OK:
        return ""
    notice = firewall_rule_notice(state, program, rule_name, exe_path)
    admin = bool(admin_fn())
    if not admin:
        if out:
            out(notice, flush=True)
        return notice
    # 管理员：过期先删旧规则再按当前 exe 重建；不存在直接建
    if state == FW_STALE:
        runner(["netsh", "advfirewall", "firewall", "delete", "rule", "name=%s" % rule_name])
    runner(["netsh", "advfirewall", "firewall", "add", "rule", "name=%s" % rule_name,
            "dir=in", "action=block", "program=%s" % exe_path,
            "enable=yes", "profile=any"])
    _after_rc, after_out, _e = runner(["netsh", "advfirewall", "firewall", "show", "rule",
                                       "name=%s" % rule_name, "verbose"])
    if classify_firewall_rule(after_out, exe_path) == FW_OK:
        return ""
    fail_msg = ("[免费题库] 自动创建入站拦截规则失败，本机 8060 可能对同网段开放。"
                "请在管理员命令行执行：\n" + firewall_add_command(rule_name, exe_path))
    if out:
        out(fail_msg, flush=True)
    return fail_msg


# ---------------- 配色（深色科技风：青 + 紫） ----------------
BG = "#0B1220"
CARD = "#131C2E"
CARD_HL = "#1B2740"
LINE = "#243149"
TEXT = "#E6EDF7"
MUTED = "#8FA3BF"
CYAN = "#22D3EE"
PURPLE = "#A78BFA"
GREEN = "#34D399"
YELLOW = "#FBBF24"
RED = "#F87171"

STEPS = ["欢迎", "自检", "依赖", "模式", "拿 Key", "填写", "高级", "确认", "启动", "完成"]

REQUIRED_PY = (3, 8)


def fmt_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return "%.0f %s" % (n, unit)
        n /= 1024.0
    return "%.1f TB" % n


class Wizard(tk.Tk):
    def __init__(self, entry_mode="auto"):
        super().__init__()
        # entry_mode: "auto"=按状态文件判断；"console"=直接控制台并自动启动；"wizard"=强制向导
        self.entry_mode = entry_mode
        self.title("OCS 小管家 · 安装向导")
        self.configure(bg=BG)
        # 固定一个保守尺寸：Windows 150% 缩放下会自动再放大 1.5 倍，
        # 这里按放大后的物理尺寸留足余量，保证底栏按钮始终在屏幕内。
        self.geometry("900x640+40+30")
        self.minsize(820, 580)
        try:
            self.family = "Microsoft YaHei UI" if os.name == "nt" else "PingFang SC"
        except Exception:
            self.family = "TkDefaultFont"
        self.f = {
            "h1": tkfont.Font(family=self.family, size=22, weight="bold"),
            "h2": tkfont.Font(family=self.family, size=15, weight="bold"),
            "h3": tkfont.Font(family=self.family, size=11, weight="bold"),
            "body": tkfont.Font(family=self.family, size=10),
            "small": tkfont.Font(family=self.family, size=9),
            "mono": tkfont.Font(family="Consolas" if os.name == "nt" else "Menlo", size=9),
        }
        self.state = {"mode": "local", "key": "", "port": DEFAULT_PORT}
        self.proc = None
        self.tiku_proc = None
        self.panel_proc = None
        self.idx = 0
        self.checks = {}
        self._lock = threading.Lock()
        self._queue = []
        # 控制台的运行状态由后台线程探测、写进这个缓存，主线程只负责按它重画。
        # probed=False 表示还没探测过一轮，此时界面保持「检查中…」不要瞎写「已停止」。
        self._console_state = {"relay_ok": False, "panel_ok": False,
                               "ts": 0.0, "probed": False}
        self._console_probe_busy = False
        self._console_stopping = False
        self._console_starting = False
        self._launching = False
        # 防火墙未生效时的提示：跨页面保留，挂到启动页/控制台文案尾部让用户看见
        self._firewall_notice = ""
        self._build_shell()
        if self.entry_mode == "console":
            # 启动入口：先画控制台，500ms 后自动拉起服务（已在运行则不重复启动）
            self.show_console()
            self.after(500, self.console_autostart)
        elif self.entry_mode == "wizard":
            # 安装向导入口：无论是否安装过，都从第一页开始
            self.show(0)
        else:
            self._load_state()
        self.after(120, self._drain)

    # ---------------- 基础布局 ----------------
    def _center(self, w, h):
        self.update_idletasks()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry("%dx%d+%d+%d" % (w, h, max(0, (sw - w) // 2), max(0, (sh - h) // 2 - 20)))

    def _build_shell(self):
        # 顶栏：标题 + 步骤条
        self.top = tk.Frame(self, bg="#0E1626", height=72)
        self.top.pack(fill="x")
        self.top.pack_propagate(False)
        brand = tk.Frame(self.top, bg="#0E1626")
        brand.pack(side="left", padx=22, pady=14)
        tk.Label(brand, text="OCS", bg="#0E1626", fg=CYAN, font=("Consolas", 20, "bold")).pack(side="left")
        tk.Label(brand, text="  小管家", bg="#0E1626", fg=TEXT, font=self.f["h3"]).pack(side="left", pady=(6, 0))
        self.step_bar = tk.Frame(self.top, bg="#0E1626")
        self.step_bar.pack(side="right", padx=20, pady=20)
        self.step_labels = []
        for i, name in enumerate(STEPS):
            lb = tk.Label(self.step_bar, text="%d %s" % (i + 1, name), bg="#0E1626",
                          fg=MUTED, font=self.f["small"], padx=6)
            lb.pack(side="left")
            self.step_labels.append(lb)
            if i < len(STEPS) - 1:
                tk.Label(self.step_bar, text="›", bg="#0E1626", fg=LINE,
                         font=self.f["small"]).pack(side="left")

        # 底栏先 pack 并钉在窗口底部（side="bottom"）。
        # 原先 body 先 pack(expand=True)，页面内容一长就把 footer 整个顶出窗口，
        # 第 4 步「申请免费 Key」因此看不到「上一步 / 我已经拿到了 →」，流程直接卡死。
        self.footer = tk.Frame(self, bg=BG, height=58)
        self.footer.pack(side="bottom", fill="x", padx=26, pady=(0, 16))
        self.footer.pack_propagate(False)
        self.btn_back = tk.Button(self.footer, text="上一步", command=self.go_back,
                                  bg=CARD, fg=TEXT, activebackground=CARD_HL, activeforeground=TEXT,
                                  relief="flat", font=self.f["body"], padx=18, pady=7, cursor="hand2")
        self.btn_back.pack(side="left")
        self.btn_next = tk.Button(self.footer, text="下一步", command=self.go_next,
                                  bg=CYAN, fg="#04121A", activebackground="#67E8F9", activeforeground="#04121A",
                                  relief="flat", font=self.f["body"], padx=24, pady=7, cursor="hand2")
        self.btn_next.pack(side="right")
        self.hint = tk.Label(self.footer, text="", bg=BG, fg=MUTED, font=self.f["small"])
        self.hint.pack(side="right", padx=16)

        # 主体最后 pack，只吃剩余空间；放进 Canvas 里，内容长时可纵向滚动，
        # 不会把任何一块内容裁掉。
        self.body_wrap = tk.Frame(self, bg=BG)
        self.body_wrap.pack(side="top", fill="both", expand=True, padx=26, pady=(18, 8))
        self._canvas = tk.Canvas(self.body_wrap, bg=BG, highlightthickness=0, bd=0)
        # 深色细滚动条：Windows 原生 tk.Scrollbar 会被系统主题画成刺眼白条
        self._init_scroll_style()
        self._vsb = ttk.Scrollbar(self.body_wrap, orient="vertical",
                                  style="Ocs.Vertical.TScrollbar",
                                  command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._vsb.set)
        self._canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self._canvas, bg=BG)
        self._body_id = self._canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._on_body_config)
        self._canvas.bind("<Configure>", self._on_canvas_config)

    # ---------------- 滚动容器 ----------------
    def _init_scroll_style(self):
        try:
            st = ttk.Style(self)
            if "clam" in st.theme_names():
                st.theme_use("clam")
            st.configure("Ocs.Vertical.TScrollbar", width=10, background=LINE,
                         troughcolor=BG, bordercolor=BG, arrowcolor=MUTED,
                         darkcolor=LINE, lightcolor=LINE, relief="flat")
            st.map("Ocs.Vertical.TScrollbar",
                   background=[("active", CYAN), ("!active", LINE)])
        except Exception:
            pass

    def _on_body_config(self, _=None):
        try:
            self._canvas.configure(scrollregion=self._canvas.bbox("all"))
        except Exception:
            return
        self._sync_scrollbar()

    def _on_canvas_config(self, e):
        self._canvas.itemconfigure(self._body_id, width=e.width)
        self._sync_scrollbar()

    def _sync_scrollbar(self):
        """内容装得下就藏起滚动条，装不下才显示，避免无谓的灰条。"""
        try:
            need = self.body.winfo_reqheight()
            have = self._canvas.winfo_height()
        except Exception:
            return
        if have <= 1:
            return
        if need > have + 2:
            if not self._vsb.winfo_ismapped():
                self._vsb.pack(side="right", fill="y")
        else:
            if self._vsb.winfo_ismapped():
                self._vsb.pack_forget()
            self._canvas.yview_moveto(0)

    def _on_wheel(self, e):
        if not self._vsb.winfo_ismapped():
            return
        self._canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")

    def _bind_wheel(self, widget=None):
        w = widget or self.body
        w.bind("<MouseWheel>", self._on_wheel)
        for ch in w.winfo_children():
            self._bind_wheel(ch)

    # ---------------- 通用小部件 ----------------
    def _page_head(self, title, sub):
        tk.Label(self.body, text=title, bg=BG, fg=TEXT, font=self.f["h1"], anchor="w").pack(fill="x")
        if sub:
            tk.Label(self.body, text=sub, bg=BG, fg=MUTED, font=self.f["body"],
                     anchor="w", justify="left", wraplength=800).pack(fill="x", pady=(6, 0))
        tk.Frame(self.body, bg=LINE, height=1).pack(fill="x", pady=14)

    def _card(self, parent=None, pady=8):
        c = tk.Frame(parent or self.body, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        c.pack(fill="x", pady=pady)
        return c

    def _label(self, parent, text, fg=TEXT, font=None, wrap=790, **kw):
        return tk.Label(parent, text=text, bg=CARD, fg=fg, font=font or self.f["body"],
                        justify="left", anchor="w", wraplength=wrap, **kw)

    def _clear(self):
        for w in self.body.winfo_children():
            w.destroy()

    def _set_steps(self):
        for i, lb in enumerate(self.step_labels):
            if i < self.idx:
                lb.configure(fg=GREEN)
            elif i == self.idx:
                lb.configure(fg=CYAN)
            else:
                lb.configure(fg=MUTED)

    def _set_footer(self, back=True, next_text=None, hint=""):
        if back:
            self.btn_back.pack(side="left")
        else:
            self.btn_back.pack_forget()
        # 每次换页都先把「下一步」恢复成正常跳转：
        # 自检页/确认页/启动页会把 command 改成重跑检测或启动服务，
        # 若不重置，用户从确认页退回模式页再点「下一步」会误触启动。
        self.btn_next.configure(command=self.go_next)
        if next_text is None:
            self.btn_next.pack_forget()
        else:
            self.btn_next.configure(text=next_text)
            self.btn_next.pack(side="right")
        self.hint.configure(text=hint)

    def show(self, idx):
        self.idx = idx
        self.title("OCS 小管家 · 安装向导")
        self._clear()
        self._set_steps()
        getattr(self, "page_%d" % idx)()
        # 换页后回到顶部，并让滚轮在新页面的子控件上也生效
        self._canvas.yview_moveto(0)
        self._bind_wheel()

    # ---------------- 导航 ----------------
    def go_next(self):
        # 新 10 屏：0欢迎 1自检 2依赖 3模式 4拿Key 5填Key 6高级 7确认 8启动 9完成
        nxt = {
            0: 1, 1: 2, 2: 3,
            3: 4 if self.state["mode"] == "full" else 6,   # 本地模式跳过拿 Key/填 Key
            4: 5, 5: 6, 6: 7, 7: 8, 8: 9,
        }.get(self.idx)
        if nxt is not None:
            self.show(nxt)

    def go_back(self):
        prv = {
            1: 0, 2: 1, 3: 2, 4: 3, 5: 4,
            6: 5 if self.state["mode"] == "full" else 3,   # 本地从高级页退回模式页
            7: 6, 8: 7, 9: 7,
        }.get(self.idx)
        if prv is not None:
            self.show(prv)

    # ---------------- 状态 ----------------
    def _load_state(self):
        # 调试/验收用：OCS_WIZARD_PAGE=0..9 可直接打开指定页，不影响正常流程
        forced = os.environ.get("OCS_WIZARD_PAGE")
        if forced is not None:
            try:
                p = int(forced)
                if 0 <= p <= 9:
                    self.show(p)
                    return
            except Exception:
                pass
        done = False
        try:
            if os.path.isfile(STATE_PATH):
                with open(STATE_PATH, "r", encoding="utf-8") as f:
                    st = json.load(f)
                self.state.update({k: v for k, v in st.items() if k in ("mode", "port")})
                done = bool(st.get("done"))
        except Exception:
            pass
        if done:
            self.show_console()
        else:
            self.show(0)

    def _save_state(self):
        try:
            with open(STATE_PATH, "w", encoding="utf-8") as f:
                json.dump({"done": True, "mode": self.state["mode"], "port": self.state["port"]},
                          f, ensure_ascii=False)
        except Exception:
            pass

    # ================= 0 欢迎 =================
    def page_0(self):
        self._page_head("欢迎使用 OCS 小管家",
                        "一个跑在你自己电脑上的本地答题服务。安装过程大约 5 分钟，"
                        "中途需要几步人工操作（装 Python、申请免费 Key），我会一步一步带你走。")
        c = self._card()
        self._label(c, "两种运行模式，先了解差别，后面会让你选：", fg=TEXT, font=self.f["h3"]).pack(
            anchor="w", padx=20, pady=(16, 8))
        row = tk.Frame(c, bg=CARD)
        row.pack(fill="x", padx=20, pady=(0, 18))
        for title, color, lines in [
            ("本地模式", GREEN, ["不联网、不花钱", "只用本机规则、计算引擎和题库", "覆盖不到的题会返回空"]),
            ("联网增强", CYAN, ["需要一个智谱 API Key（免费）", "双模型作答 + 一致性仲裁", "覆盖面明显更大"]),
        ]:
            box = tk.Frame(row, bg=CARD_HL, highlightbackground=LINE, highlightthickness=1)
            box.pack(side="left", fill="both", expand=True, padx=6)
            tk.Label(box, text=title, bg=CARD_HL, fg=color, font=self.f["h3"]).pack(anchor="w", padx=14, pady=(12, 6))
            for ln in lines:
                tk.Label(box, text="· " + ln, bg=CARD_HL, fg=MUTED, font=self.f["small"]).pack(
                    anchor="w", padx=14, pady=1)
            tk.Frame(box, bg=CARD_HL, height=8).pack()
        tip = self._card()
        self._label(tip, "提示：两种模式随时可以改，先用本地模式跑起来也完全没问题。",
                    fg=MUTED, font=self.f["small"]).pack(anchor="w", padx=20, pady=12)
        self._set_footer(back=False, next_text="开始 →", hint="全程不需要命令行基础")

    # ================= 1 环境自检 =================
    def page_1(self):
        self._page_head("环境自检",
                        "下面几项是运行的必要条件。绿色的可以直接下一步；红色会告诉你缺什么、怎么补。")
        self.checks = {}
        items = [
            ("python", "Python 运行环境", "小管家本身是 Python 程序"),
            ("pip", "pip 包管理器", "安装 Pillow 等可选依赖要用"),
            ("pillow", "Pillow 图像库", "公式图片还原要用；不装也能启动"),
            ("write", "安装目录可写", "需要写入配置和日志"),
            ("port", "端口 %d" % self.state["port"], "服务监听端口，被占用时需要换一个"),
            ("net", "能访问智谱接口", "只有联网模式需要；本地模式可忽略"),
        ]
        box = self._card(pady=4)
        for key, name, desc in items:
            row = tk.Frame(box, bg=CARD)
            row.pack(fill="x", padx=18, pady=3)
            icon = tk.Label(row, text="○", bg=CARD, fg=MUTED, font=("Consolas", 13, "bold"), width=2)
            icon.pack(side="left")
            col = tk.Frame(row, bg=CARD)
            col.pack(side="left", fill="x", expand=True, padx=4)
            tk.Label(col, text=name, bg=CARD, fg=TEXT, font=self.f["h3"], anchor="w").pack(anchor="w")
            det = tk.Label(col, text=desc, bg=CARD, fg=MUTED, font=self.f["small"], anchor="w")
            det.pack(anchor="w")
            stat = tk.Label(row, text="检测中…", bg=CARD, fg=MUTED, font=self.f["small"])
            stat.pack(side="right", padx=6)
            self.checks[key] = {"icon": icon, "stat": stat, "det": det}
        self._set_footer(back=True, next_text="重新检测", hint="")
        self.btn_next.configure(command=self.run_checks)
        self.run_checks()

    def _set_check(self, key, ok, text, detail=None):
        c = self.checks.get(key)
        if not c:
            return
        c["icon"].configure(text="✓" if ok else "✗", fg=GREEN if ok else RED)
        c["stat"].configure(text=text, fg=GREEN if ok else RED)
        if detail:
            c["det"].configure(text=detail)

    def run_checks(self):
        for c in self.checks.values():
            c["icon"].configure(text="○", fg=MUTED)
            c["stat"].configure(text="检测中…", fg=MUTED)

        def work():
            # Python
            v = sys.version_info
            ok = (v.major, v.minor) >= REQUIRED_PY
            self._post(lambda: self._set_check(
                "python", ok, "%d.%d.%d" % (v.major, v.minor, v.micro),
                None if ok else "版本过低，请安装 Python 3.8 以上"))
            # pip
            okp = False
            try:
                r = subprocess.run([sys.executable, "-m", "pip", "--version"],
                                   capture_output=True, text=True, timeout=20,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                okp = r.returncode == 0
            except Exception:
                okp = False
            self._post(lambda: self._set_check(
                "pip", okp, "可用" if okp else "不可用",
                None if okp else "请重装 Python 并勾选 pip"))
            # Pillow
            okpil = False
            try:
                import importlib.util
                okpil = importlib.util.find_spec("PIL") is not None
            except Exception:
                okpil = False
            self._post(lambda: self._set_check(
                "pillow", okpil, "已安装" if okpil else "未安装",
                None if okpil else "下一步可以一键安装"))
            # 目录可写
            okw = False
            try:
                t = os.path.join(BASE, ".wtest")
                with open(t, "w", encoding="utf-8") as f:
                    f.write("ok")
                os.remove(t)
                okw = True
            except Exception:
                okw = False
            self._post(lambda: self._set_check(
                "write", okw, "可写" if okw else "不可写",
                None if okw else "请把压缩包解压到桌面或文档目录，不要放在 C:\\Program Files"))
            # 端口
            busy, mine = self._port_state()
            if not busy:
                self._post(lambda: self._set_check("port", True, "空闲"))
            elif mine:
                self._post(lambda: self._set_check("port", True, "已在本机运行", "小管家正在运行，可直接用"))
            else:
                self._post(lambda: self._set_check("port", False, "被占用",
                                                      "下一步可改用其他端口（如 8766）"))
            # 网络
            okn = self._net_ok("open.bigmodel.cn", 443)
            self._post(lambda: self._set_check(
                "net", okn, "可连通" if okn else "未连通",
                None if okn else "只影响联网模式；本地模式可忽略"))

        threading.Thread(target=work, daemon=True).start()
        self.btn_next.configure(text="下一步 →", command=self.go_next)

    def _port_state(self, port=None):
        """(busy, mine)。只查 LISTEN，绝不建连接：本机连未监听端口固定约 2 秒才回 RST，
        connect_ex 判活会让界面白等（2026-12-14 控制台卡死就是这么来的）。"""
        port = port or self.state["port"]
        if not port_listening(port):
            return False, False
        mine = False
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/status" % port, timeout=1) as r:
                j = json.loads(r.read().decode("utf-8"))
                mine = j.get("service") == "OCS小管家"
        except Exception:
            pass
        return True, mine

    def _net_ok(self, host, port):
        try:
            s = socket.create_connection((host, port), timeout=3)
            s.close()
            return True
        except Exception:
            return False

    # ================= 2 依赖 =================
    def page_2(self):
        self._page_head("安装可选依赖",
                        "只有 Pillow（图片公式还原）需要额外安装。不装也能正常答题，只是图片题会退回普通流程。")
        try:
            import importlib.util
            has = importlib.util.find_spec("PIL") is not None
        except Exception:
            has = False
        self.state["_pillow"] = has
        c = self._card()
        self.pillow_label = self._label(
            c, "Pillow：%s" % ("已安装 ✓" if has else "尚未安装"),
            fg=GREEN if has else YELLOW, font=self.f["h3"])
        self.pillow_label.pack(anchor="w", padx=20, pady=(16, 4))
        self._label(c, "安装源使用国内镜像，通常十几秒完成。", fg=MUTED, font=self.f["small"]).pack(
            anchor="w", padx=20, pady=(0, 14))
        btn_row = tk.Frame(c, bg=CARD)
        btn_row.pack(anchor="w", padx=20, pady=(0, 16))
        self.btn_install = tk.Button(btn_row, text="安装 Pillow", command=self.install_pillow,
                                     bg=PURPLE, fg="#12081F", activebackground="#C4B5FD",
                                     activeforeground="#12081F", relief="flat", font=self.f["body"],
                                     padx=18, pady=6, cursor="hand2")
        self.btn_install.pack(side="left")
        if has:
            self.btn_install.configure(text="重新安装")

        logbox = tk.Frame(self.body, bg="#05080F", highlightbackground=LINE, highlightthickness=1)
        logbox.pack(fill="both", expand=True, pady=(8, 0))
        self.log_text = tk.Text(logbox, bg="#05080F", fg="#9FE8C8", insertbackground=TEXT,
                                font=self.f["mono"], relief="flat", wrap="word", height=8)
        self.log_text.pack(fill="both", expand=True, padx=10, pady=8)
        self.log_text.insert("end", "等待操作…\n")
        self.log_text.configure(state="disabled")
        self._set_footer(back=True, next_text="下一步 →", hint="不装也能继续")

    # ---------------- 工作线程 → 主线程投递 ----------------
    # tkinter 不是线程安全的：工作线程里直接 self._post(...) 会抛
    # "main thread is not in main loop"，界面停在"正在启动…"但服务其实已经起来。
    # 统一投递到队列，由主线程定时取出执行。
    def _post(self, fn):
        with self._lock:
            self._queue.append(fn)

    def _drain(self):
        with self._lock:
            items, self._queue = self._queue, []
        for fn in items:
            try:
                fn()
            except Exception:
                pass
        self.after(80, self._drain)

    def append_log(self, line):
        def do():
            try:
                self.log_text.configure(state="normal")
                self.log_text.insert("end", line + "\n")
                self.log_text.see("end")
                self.log_text.configure(state="disabled")
            except Exception:
                pass
        self._post(do)

    def install_pillow(self):
        self.btn_install.configure(state="disabled", text="安装中…")
        self.append_log("$ %s -m pip install Pillow" % os.path.basename(sys.executable))

        def work():
            cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "Pillow",
                   "-i", "https://pypi.tuna.tsinghua.edu.cn/simple"]
            try:
                p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True, encoding="utf-8", errors="replace",
                                     creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                for line in p.stdout:
                    self.append_log(line.rstrip())
                p.wait()
                ok = p.returncode == 0
            except Exception as e:
                self.append_log("[错误] %s" % e)
                ok = False
            self._post(lambda: self.after_install(ok))

        threading.Thread(target=work, daemon=True).start()

    def after_install(self, ok):
        self.btn_install.configure(state="normal", text="重新安装")
        if ok:
            self.append_log("[完成] Pillow 安装成功")
            self.pillow_label.configure(text="Pillow：已安装 ✓", fg=GREEN)
            self.state["_pillow"] = True
        else:
            self.append_log("[失败] 安装未完成。可以跳过，不影响基本答题。")
            self.pillow_label.configure(text="Pillow：安装失败，可跳过", fg=RED)

    # ================= 3 选模式 =================
    def page_3(self):
        self._page_head("选择运行模式",
                        "这一步决定后面要不要填 Key。选错了也没关系，之后在控制台随时能改。")
        wrap = tk.Frame(self.body, bg=BG)
        wrap.pack(fill="x", pady=6)
        self.mode_boxes = {}
        for key, title, color, lines in [
            ("local", "本地模式", GREEN,
             ["不联网，全程零成本", "本地规则 + 计算引擎 + 指纹题库", "覆盖不到时返回空串，不瞎猜"]),
            ("full", "联网增强", CYAN,
             ["需要智谱 API Key（有免费模型）", "两个模型分别作答，不一致时仲裁", "覆盖面最大，适合正式答题"]),
        ]:
            box = tk.Frame(wrap, bg=CARD, highlightbackground=LINE, highlightthickness=2, cursor="hand2")
            box.pack(side="left", fill="both", expand=True, padx=8, ipady=10)
            tk.Label(box, text=title, bg=CARD, fg=color, font=self.f["h2"]).pack(anchor="w", padx=18, pady=(16, 6))
            for ln in lines:
                tk.Label(box, text="· " + ln, bg=CARD, fg=MUTED, font=self.f["body"]).pack(anchor="w", padx=18, pady=2)
            tk.Frame(box, bg=CARD, height=10).pack()
            self.mode_boxes[key] = box
            box.bind("<Button-1>", lambda e, k=key: self.pick_mode(k))
            for child in box.winfo_children():
                child.bind("<Button-1>", lambda e, k=key: self.pick_mode(k))
        self.pick_mode(self.state.get("mode", "local"))
        self._set_footer(back=True, next_text="下一步 →", hint="")

    def pick_mode(self, key):
        self.state["mode"] = key
        for k, box in self.mode_boxes.items():
            box.configure(highlightbackground=CYAN if k == key else LINE,
                          highlightthickness=2, bg=CARD_HL if k == key else CARD)
        for k, box in self.mode_boxes.items():
            for child in box.winfo_children():
                if isinstance(child, tk.Label):
                    child.configure(bg=CARD_HL if k == key else CARD)

    # ================= 4 拿 Key 教程 =================
    def page_4(self):
        self._page_head("申请一个免费的 Key",
                        "这一步只能你本人操作（需要手机号注册），我替不了。跟着下面做，大约 3 分钟。")
        c = self._card(pady=5)
        steps = [
            ("1", "打开智谱开放平台", "点下面的按钮，浏览器会打开 open.bigmodel.cn"),
            ("2", "注册并实名认证", "用手机号注册，按提示完成实名（个人认证即可）"),
            ("3", "进入「API Keys」页面", "左侧菜单里找到 API Keys，点「新建」"),
            ("4", "复制这一串 Key", "形如 xxxxxxxx.yyyyyyyy，只复制这一串，前后不要带空格"),
        ]
        for num, title, desc in steps:
            row = tk.Frame(c, bg=CARD)
            row.pack(fill="x", padx=20, pady=5)
            tk.Label(row, text=num, bg=CYAN, fg="#04121A", font=("Consolas", 11, "bold"),
                     width=2, height=1).pack(side="left", padx=(0, 12))
            col = tk.Frame(row, bg=CARD)
            col.pack(side="left", fill="x", expand=True)
            tk.Label(col, text=title, bg=CARD, fg=TEXT, font=self.f["h3"], anchor="w").pack(anchor="w")
            tk.Label(col, text=desc, bg=CARD, fg=MUTED, font=self.f["small"], anchor="w").pack(anchor="w")
        tk.Frame(c, bg=CARD, height=2).pack()
        br = tk.Frame(c, bg=CARD)
        br.pack(anchor="w", padx=20, pady=(0, 8))
        tk.Button(br, text="打开注册页面 ↗", command=lambda: webbrowser.open("https://open.bigmodel.cn/"),
                  bg=CYAN, fg="#04121A", relief="flat", font=self.f["body"], padx=16, pady=6,
                  cursor="hand2").pack(side="left")
        warn = self._card(pady=6)
        self._label(warn, "Key 相当于你的账号密码，不要发到群里、不要截图外传。"
                          "它只保存在你本机的 zhipu_key.txt 里，不会上传到任何地方。",
                    fg=YELLOW, font=self.f["small"]).pack(anchor="w", padx=20, pady=8)
        self._set_footer(back=True, next_text="我已经拿到了 →", hint="")

    # ================= 5 填 Key =================
    def page_5(self):
        self._page_head("填入 Key",
                        "把刚才复制的 Key 粘贴进来，点「验证」确认真能用。验证只是发一个极小的测试请求。")
        c = self._card()
        tk.Label(c, text="智谱 API Key", bg=CARD, fg=MUTED, font=self.f["small"]).pack(
            anchor="w", padx=20, pady=(16, 4))
        self.key_entry = tk.Entry(c, bg="#05080F", fg=TEXT, insertbackground=CYAN, relief="flat",
                                  font=self.f["mono"], width=70)
        self.key_entry.pack(anchor="w", padx=20, ipady=7)
        if self.state.get("key"):
            self.key_entry.insert(0, self.state["key"])
        br = tk.Frame(c, bg=CARD)
        br.pack(anchor="w", padx=20, pady=12)
        self.btn_verify = tk.Button(br, text="验证", command=self.do_verify, bg=PURPLE, fg="#12081F",
                                    relief="flat", font=self.f["body"], padx=18, pady=6, cursor="hand2")
        self.btn_verify.pack(side="left")
        tk.Button(br, text="从剪贴板粘贴", command=self.paste_key, bg=CARD_HL, fg=TEXT, relief="flat",
                  font=self.f["body"], padx=14, pady=6, cursor="hand2").pack(side="left", padx=8)
        self.verify_label = tk.Label(c, text="", bg=CARD, fg=MUTED, font=self.f["small"])
        self.verify_label.pack(anchor="w", padx=20, pady=(0, 16))
        self._set_footer(back=True, next_text="下一步 →", hint="")

    def paste_key(self):
        try:
            txt = self.clipboard_get().strip()
        except Exception:
            txt = ""
        if txt:
            self.key_entry.delete(0, "end")
            self.key_entry.insert(0, txt)
            self.verify_label.configure(text="已从剪贴板粘贴", fg=MUTED)
        else:
            self.verify_label.configure(text="剪贴板里没有文字", fg=YELLOW)

    def do_verify(self):
        key = self.key_entry.get().strip()
        if not key:
            self.verify_label.configure(text="还没有填 Key", fg=YELLOW)
            return
        self.state["key"] = key
        self.btn_verify.configure(state="disabled", text="验证中…")
        self.verify_label.configure(text="正在向智谱发一个测试请求…", fg=MUTED)

        def work():
            ok, msg = False, ""
            try:
                body = json.dumps({"model": "glm-4-flash",
                                   "messages": [{"role": "user", "content": "hi"}],
                                   "max_tokens": 1}).encode("utf-8")
                req = urllib.request.Request(
                    "https://open.bigmodel.cn/api/paas/v4/chat/completions",
                    data=body,
                    headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
                    method="POST")
                with urllib.request.urlopen(req, timeout=20) as r:
                    ok = r.status == 200
                    msg = "Key 有效，联网模式可用"
            except urllib.error.HTTPError as e:
                ok = False
                msg = {401: "Key 无效或被拒绝，请检查是否复制完整",
                       403: "没有权限，请确认已实名认证",
                       429: "请求太频繁或额度用尽，稍后再试"}.get(e.code, "HTTP %d" % e.code)
            except Exception as e:
                ok = False
                msg = "网络不通：%s（可先选本地模式）" % e
            self._post(lambda: self.after_verify(ok, msg))

        threading.Thread(target=work, daemon=True).start()

    def after_verify(self, ok, msg):
        self.btn_verify.configure(state="normal", text="验证")
        self.verify_label.configure(text=msg, fg=GREEN if ok else RED)
        if ok:
            self.state["key"] = self.key_entry.get().strip()

    # ================= 6 高级可选项 =================
    def page_6(self):
        self._page_head("高级可选项（都可以跳过）",
                        "下面两个都是可选增强，不填也能正常使用。留空直接点「下一步」即可，"
                        "以后想加随时在控制台重新配置。")
        # DeepSeek 最后保险（不预填明文：已配置时只显示掩码提示）
        c1 = self._card(pady=6)
        tk.Label(c1, text="DeepSeek API Key（可选 · 最后保险，flash 模型很便宜）",
                 bg=CARD, fg=MUTED, font=self.f["small"]).pack(anchor="w", padx=20, pady=(14, 4))
        self.ds_status = tk.Label(c1, text="", bg=CARD, fg=MUTED, font=self.f["small"])
        self.ds_status.pack(anchor="w", padx=20, pady=(0, 6))
        ds_row = tk.Frame(c1, bg=CARD)
        ds_row.pack(fill="x", padx=20)
        self.ds_entry = tk.Entry(ds_row, bg="#05080F", fg=TEXT, insertbackground=CYAN, relief="flat",
                                 font=self.f["mono"], width=70, show="•")
        self.ds_entry.pack(side="left", fill="x", expand=True, ipady=6)
        self.ds_remove_btn = tk.Button(ds_row, text="移除", command=self.remove_deepseek,
                                       bg=CARD_HL, fg=TEXT, activebackground=CARD_HL,
                                       activeforeground=TEXT, relief="flat", font=self.f["small"],
                                       padx=10, pady=4, cursor="hand2")
        self.ds_remove_btn.pack(side="left", padx=(8, 0))
        self.ds_hint = tk.Label(c1, text="", bg=CARD, fg=MUTED, font=self.f["small"],
                                anchor="w", justify="left", wraplength=700)
        self.ds_hint.pack(anchor="w", padx=20, pady=(6, 12))
        # 言溪仲裁（同上）
        c2 = self._card(pady=6)
        tk.Label(c2, text="言溪 enncy Token（可选 · 分歧仲裁，付费）",
                 bg=CARD, fg=MUTED, font=self.f["small"]).pack(anchor="w", padx=20, pady=(14, 4))
        self.yx_status = tk.Label(c2, text="", bg=CARD, fg=MUTED, font=self.f["small"])
        self.yx_status.pack(anchor="w", padx=20, pady=(0, 6))
        yx_row = tk.Frame(c2, bg=CARD)
        yx_row.pack(fill="x", padx=20)
        self.yx_entry = tk.Entry(yx_row, bg="#05080F", fg=TEXT, insertbackground=CYAN, relief="flat",
                                 font=self.f["mono"], width=70, show="•")
        self.yx_entry.pack(side="left", fill="x", expand=True, ipady=6)
        self.yx_remove_btn = tk.Button(yx_row, text="移除", command=self.remove_yanxi,
                                       bg=CARD_HL, fg=TEXT, activebackground=CARD_HL,
                                       activeforeground=TEXT, relief="flat", font=self.f["small"],
                                       padx=10, pady=4, cursor="hand2")
        self.yx_remove_btn.pack(side="left", padx=(8, 0))
        self.yx_hint = tk.Label(c2, text="", bg=CARD, fg=MUTED, font=self.f["small"],
                                anchor="w", justify="left", wraplength=700)
        self.yx_hint.pack(anchor="w", padx=20, pady=(6, 12))
        self._set_footer(back=True, next_text="下一步 →", hint="已配置项留空 = 保持不变")
        self.btn_next.configure(command=self.save_advanced)
        self._paint_advanced_status("ds")
        self._paint_advanced_status("yx")

    def _paint_advanced_status(self, kind):
        """只把掩码写到标签上，输入框永远不预填明文。"""
        if kind == "ds":
            value = self._read_optional(DEEPSEEK_KEY_PATH)
            status, hint, remove = self.ds_status, self.ds_hint, self.ds_remove_btn
            platform, effect, off = (
                "platform.deepseek.com", "保险", "留空则该保险自动关闭。")
        else:
            value = self._read_optional(YANXI_TOKEN_PATH)
            status, hint, remove = self.yx_status, self.yx_hint, self.yx_remove_btn
            platform, effect, off = (
                "tk.enncy.cn", "仲裁", "留空则仲裁自动跳过。")
        if value:
            status.configure(
                text="已配置（%s），留空不改，输入新值则覆盖" % mask_secret(value), fg=CYAN)
            hint.configure(text="注册平台：%s，留空 = 保持现有配置不变；要关闭%s请点「移除」。"
                           % (platform, effect))
            remove.configure(state="normal")
        else:
            status.configure(text="未配置，留空则跳过", fg=MUTED)
            hint.configure(text="注册平台：%s，%s" % (platform, off))
            remove.configure(state="disabled")

    def _remove_advanced(self, kind):
        name = "DeepSeek API Key" if kind == "ds" else "言溪 Token"
        effect = "最后保险会关闭" if kind == "ds" else "仲裁会自动跳过"
        if not messagebox.askyesno("移除确认", "确定要移除 %s 吗？\n移除后%s。"
                                   % (name, effect), parent=self):
            return
        if kind == "ds":
            self.save_advanced_fields(deepseek_action="clear")
            self.ds_entry.delete(0, "end")
        else:
            self.save_advanced_fields(yanxi_action="clear")
            self.yx_entry.delete(0, "end")
        self._paint_advanced_status(kind)

    def remove_deepseek(self):
        self._remove_advanced("ds")

    def remove_yanxi(self):
        self._remove_advanced("yx")

    def _read_optional(self, path):
        try:
            if os.path.exists(path):
                return open(path, "r", encoding="utf-8-sig").read().strip()
        except Exception:
            pass
        return ""

    def _write_optional(self, path, value):
        try:
            if value:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(value)
            elif os.path.exists(path):
                os.remove(path)
        except Exception:
            pass

    @staticmethod
    def _advanced_resolve(value, action, given):
        """把「新三元 action」或「旧空串=keep」统一成 (action, text)。"""
        if action is None:
            if value is None:
                text = ""
            elif not isinstance(value, str):
                raise ValueError("高级项的值必须是字符串")
            else:
                text = value.strip()
            return ("set" if given and text else "keep"), text
        if action not in ("keep", "set", "clear"):
            raise ValueError("未知的高级项保存动作")
        if action == "clear":
            return action, ""
        if value is None:
            text = ""
        elif not isinstance(value, str):
            raise ValueError("高级项的值必须是字符串")
        else:
            text = value.strip()
        if action == "set" and not text:
            raise ValueError("要保存的值不能为空")
        return action, text

    def save_advanced_fields(self, deepseek=None, yanxi=None, *,
                             deepseek_action=None, yanxi_action=None,
                             deepseek_given=False, yanxi_given=False):
        """按 keep/set/clear 三元语义保存两个可选凭证，空输入不再删除文件。"""
        plans = [
            (DEEPSEEK_KEY_PATH,) + self._advanced_resolve(
                deepseek, deepseek_action, deepseek_given),
            (YANXI_TOKEN_PATH,) + self._advanced_resolve(
                yanxi, yanxi_action, yanxi_given),
        ]
        for path, action, text in plans:
            if action == "set":
                self._write_optional(path, text)
            elif action == "clear":
                self._write_optional(path, "")

    def save_advanced(self):
        try:
            self.save_advanced_fields(
                deepseek=self.ds_entry.get(), yanxi=self.yx_entry.get(),
                deepseek_given=True, yanxi_given=True)
        except ValueError as exc:
            messagebox.showerror("保存失败", str(exc), parent=self)
            return
        self.go_next()

    # ================= 7 确认 =================
    def page_7(self):
        self._page_head("确认配置",
                        "下面这些就是即将写入的内容，看一眼没问题就继续。")
        c = self._card()
        items = [
            ("运行模式", "联网增强" if self.state["mode"] == "full" else "本地模式"),
            ("智谱 Key", KEY_PATH if self.state["mode"] == "full" else "（本地模式不写 Key）"),
            ("DeepSeek", "已配置" if os.path.exists(DEEPSEEK_KEY_PATH) else "未配置（跳过）"),
            ("言溪仲裁", "已配置" if os.path.exists(YANXI_TOKEN_PATH) else "未配置（跳过）"),
            ("免费题库", "Windows 启用（tikuAdapter）" if self.tiku_available() else "本平台不支持"),
            ("服务端口", str(self.state["port"])),
            ("程序目录", APP_DIR or "未找到！"),
        ]
        for k, v in items:
            row = tk.Frame(c, bg=CARD)
            row.pack(fill="x", padx=20, pady=7)
            tk.Label(row, text=k, bg=CARD, fg=MUTED, font=self.f["small"], width=14, anchor="w").pack(side="left")
            tk.Label(row, text=v, bg=CARD, fg=TEXT, font=self.f["mono"], anchor="w",
                     wraplength=620, justify="left").pack(side="left", fill="x", expand=True)
        if APP_DIR is None:
            tk.Label(c, text="程序目录没找到：请确认压缩包结构完整（应有「程序」或「src」文件夹）。",
                     bg=CARD, fg=RED, font=self.f["small"], wraplength=820,
                     justify="left").pack(anchor="w", padx=20, pady=(0, 14))
        else:
            tk.Frame(c, bg=CARD, height=10).pack()
        self._set_footer(back=True, next_text="开始启动 →", hint="")

    # ================= 8 启动 =================
    def page_8(self):
        self._page_head("启动服务",
                        "正在拉起本地服务，通常 2–5 秒。如果失败，下面会给出原因。")
        c = self._card()
        self.launch_label = self._label(c, "准备中…", fg=MUTED, font=self.f["h3"])
        self.launch_label.pack(anchor="w", padx=20, pady=(18, 10))
        self._set_footer(back=False, next_text=None, hint="")
        self.after(300, self.begin_launch)

    # ---------------- 免费题库 tikuAdapter（仅 Windows） ----------------
    def tiku_available(self):
        """免费题库只在 Windows 随包提供：exe 存在才启用，macOS 自动返回 False。"""
        return os.name == "nt" and os.path.isfile(TIKU_EXE)

    def tiku_ready(self):
        # 同两段式：没在听就直接 False。这个方法在启动线程里循环调用（最多 40 次），
        # 每次白等 2 秒的话，一次"启动服务"光等 tiku 就要 80 秒。
        if not port_listening(TIKU_PORT):
            return False
        try:
            urllib.request.urlopen(TIKU_ADAPTER_URL, timeout=2).read()
            return True
        except urllib.error.HTTPError:
            return True   # 服务已应答，只是路径/方法不匹配，也算活着
        except Exception:
            return False

    def ensure_tiku_firewall_rule(self):
        """确保入站禁止规则存在且指向当前 exe，返回给用户看的提示（正常返回空串）。

        规则按 exe 绝对路径绑定，换目录后会变成过期规则；非管理员只提示不阻断。
        只挡别的机器连进来；本机 127.0.0.1 调 8060 不受影响。
        """
        return ensure_firewall_rule(TIKU_FW_RULE, TIKU_EXE, out=self._console_print)

    def _console_print(self, *args, **kwargs):
        """pythonw 下 sys.stdout 是 None，print 本身就丢弃；有 stdout 时照常打印。"""
        try:
            print(*args, **kwargs)
        except Exception:
            pass

    def _with_fw_notice(self, text):
        """把防火墙提示挂在状态文案尾部（pythonw 没控制台，只能靠界面让用户看见）。"""
        notice = getattr(self, "_firewall_notice", "")
        return text + ("\n" + notice if notice else "")

    def start_tiku_adapter(self):
        """启动 tikuAdapter（8060），返回是否就绪；不支持的平台不阻断主流程。"""
        if not self.tiku_available():
            return True
        if self.tiku_ready():
            return True
        notice = self.ensure_tiku_firewall_rule()
        if notice:
            self._firewall_notice = notice
        try:
            self.tiku_proc = subprocess.Popen(
                [TIKU_EXE], cwd=TIKU_DIR,
                creationflags=subprocess.CREATE_NO_WINDOW,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            print("[免费题库] 启动失败:", e)
            return False
        for _ in range(40):
            time.sleep(0.3)
            if self.tiku_proc.poll() is not None:
                return False
            if self.tiku_ready():
                return True
        return False

    def stop_tiku_adapter(self):
        p = self.tiku_proc
        if p is None:
            return
        try:
            p.terminate()
            try:
                p.wait(timeout=5)
            except Exception:
                p.kill()
        except Exception:
            pass
        self.tiku_proc = None

    # ---------------- 网页控制台 panel_server（8770） ----------------
    def panel_ok(self):
        """8770 面板是否活着。返回 200 算活着；其他 HTTP 码说明服务已应答，也算活着。

        同样两段式：没有 LISTEN 就直接 False，不建连接。面板停着时每 3 秒白等 2 秒
        正是卡死的另一半原因。
        """
        if not port_listening(PANEL_PORT):
            return False
        try:
            with urllib.request.urlopen(PANEL_URL, timeout=1) as r:
                return r.status == 200
        except urllib.error.HTTPError:
            return True
        except Exception:
            return False

    def panel_start(self, wait=15):
        """起网页控制台。已在跑就直接返回 True（幂等，不重复起进程）。"""
        if self.panel_ok():
            return True
        d = find_panel_dir()
        if d is None:
            print("[网页控制台] 找不到 panel_server.py，跳过")
            return False
        try:
            log = open(PANEL_LOG, "a", encoding="utf-8", errors="replace")
        except Exception:
            log = subprocess.DEVNULL
        try:
            self.panel_proc = subprocess.Popen(
                [sys.executable, "-u", "panel_server.py"], cwd=d,
                stdout=log, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        except Exception as e:
            print("[网页控制台] 启动失败:", e)
            return False
        for _ in range(int(wait / 0.3)):
            time.sleep(0.3)
            if self.panel_proc.poll() is not None:
                return False
            if self.panel_ok():
                return True
        return False

    def panel_stop(self):
        """关网页控制台：先关本进程起的那个，再按端口兜底（上次双击残留的也要关）。"""
        p = self.panel_proc
        if p is not None:
            try:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=5)
                    except Exception:
                        p.kill()
            except Exception:
                pass
        self.panel_proc = None
        self._kill_by_port(PANEL_PORT)

    def _kill_by_port(self, port):
        """按监听端口结束进程（兜底）。Windows 之外的平台只关本进程起的进程。

        每个超时都必须给死：netstat 卡住只是慢，taskkill 卡住会让整个「停止服务」
        无限挂着——而这条路径一次要跑三个端口。
        """
        if os.name != "nt":
            return
        try:
            out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                                 encoding="utf-8", errors="ignore", timeout=3,
                                 creationflags=subprocess.CREATE_NO_WINDOW).stdout
        except Exception:
            return
        pids = set()
        for line in out.splitlines():
            parts = line.split()
            if (len(parts) >= 5 and parts[3] == "LISTENING" and parts[-1].isdigit()
                    and parts[1].endswith(":%d" % port)):
                pids.add(int(parts[-1]))
        for pid in pids:
            try:
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True,
                               timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
            except Exception:
                pass

    def _set_console_text(self, status=None, color=None, detail=None):
        """控制台卡片上的文字；控件已销毁（切走页面）就什么都不做。"""
        csw = getattr(self, "console_status", None)
        if csw is None or not csw.winfo_exists():
            return
        if status is not None:
            csw.configure(text=status, fg=color or MUTED)
        dtl = getattr(self, "console_detail", None)
        if detail is not None and dtl is not None and dtl.winfo_exists():
            dtl.configure(text=self._with_fw_notice(detail))

    def begin_launch(self):
        # 启动页用 after(300) 延迟调用本方法；若用户在这 300ms 内切走，
        # launch_label 已被 _clear 销毁，继续操作会抛 TclError，直接退出。
        if not getattr(self, "launch_label", None) or not self.launch_label.winfo_exists():
            return
        # 启动页是 after(300) 延迟触发的；判活挪到后台线程后，同一瞬间进来的第二次
        # 点击可能再排一次，两道都跑到 Popen 就会起两个 relay（Windows 下能同时占住
        # 8765）。这里用一把闸把「一次启动」串起来，重复触发直接忽略。
        if getattr(self, "_launching", False):
            return
        self._launching = True
        if self.state["mode"] == "full" and self.state.get("key"):
            try:
                with open(KEY_PATH, "w", encoding="utf-8") as f:
                    f.write(self.state["key"].strip())
            except Exception as e:
                self._launching = False
                self.launch_label.configure(text="写入 Key 失败：%s" % e, fg=RED)
                self._set_footer(back=True, next_text="重试", hint="")
                self.btn_next.configure(command=self.begin_launch)
                return
        if APP_DIR is None:
            self._launching = False
            self.launch_label.configure(text="找不到程序目录，无法启动", fg=RED)
            self._set_footer(back=True, next_text=None)
            return
        env = os.environ.copy()
        env["OCS_PORT"] = str(self.state["port"])
        if self.state.get("mode") == "local":
            # 公开仓旧版 smart_relay 顶层强制要 zhipu_key，缺了直接退出；
            # 本地模式不写 Key，靠这个变量放行。新版 relay 不读该变量，设置无副作用。
            env["OCS_ALLOW_NO_KEY"] = "1"

        def work():
            # 判活挪进这个线程：_port_state 要查 LISTEN、命中后还要问一次 /status，
            # 留在主线程会让「下一步」白等（服务没起时旧实现固定 0.6 秒、命中后最多 2 秒）。
            busy, mine = self._port_state(self.state["port"])
            if mine:
                # 判定期间 _launching 一直是 True，重复点击仍被上面那道闸挡住；
                # 确认「已在本机运行」才在回主线程时复位，闸不会漏。
                self._post(self._enter_ready_page)
                return
            self._post(lambda: self.launch_label.configure(
                text=self._with_fw_notice("正在启动 smart_relay.py …"), fg=CYAN))
            # 先拉起免费题库聚合器（仅 Windows；不支持或启动失败都不阻断主流程）
            if self.tiku_available():
                self._post(lambda: self.launch_label.configure(
                    text="正在启动免费题库 tikuAdapter …", fg=CYAN))
                self.start_tiku_adapter()
            try:
                self._post(lambda: self.launch_label.configure(
                    text=self._with_fw_notice("正在启动 smart_relay.py …"), fg=CYAN))
                log = open(LOG_PATH, "w", encoding="utf-8")
                self.proc = subprocess.Popen(
                    [sys.executable, "-u", "smart_relay.py"], cwd=APP_DIR, env=env,
                    stdout=log, stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            except Exception as exc:
                # 默认参数在 lambda 创建时就绑定值：except 结束后异常变量会被 Python 删除，
                # 直接在 lambda 里引用 e，延迟执行时会抛 NameError，失败原因被 _drain 吞掉。
                self._post(lambda exc=exc: self.launch_fail(str(exc)))
                return
            for _ in range(50):
                time.sleep(0.35)
                if self.proc.poll() is not None:
                    self._post(lambda: self.launch_fail(self._log_tail()))
                    return
                if self.status_ok(self.state["port"]):
                    self._post(self.launch_ok)
                    return
            self._post(lambda: self.launch_fail("等待 17 秒仍未就绪\n" + self._log_tail()))

        threading.Thread(target=work, daemon=True).start()

    def _enter_ready_page(self):
        """服务已在本机运行：复位启动闸、给文案、600ms 后直接进完成页。"""
        self._launching = False
        # 判活期间用户可能已经切走页面，控件没了就只跳页、不改字
        if getattr(self, "launch_label", None) and self.launch_label.winfo_exists():
            self.launch_label.configure(text="服务已经在运行，直接进入下一步", fg=GREEN)
        self.after(600, lambda: self.show(9))

    def _log_tail(self):
        try:
            with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                return "".join(f.readlines()[-8:])
        except Exception:
            return "（没有日志）"

    def status_ok(self, port):
        """先问端口在不在听，确认在听才发 /status；没起来时一次 HTTP 都不发。

        服务停着时那次连接要走满内核的 2 秒失败路径（见 port_listening 上面的说明），
        而这里每 3 秒就要问一轮，必须掐掉。确认有 LISTEN 之后连接走成功路径（0–15ms），
        timeout 收到 1 秒足够，还能顺手挡住"端口在听但进程卡死不应答"。
        """
        if not port_listening(port):
            return False
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/status" % port, timeout=1) as r:
                return json.loads(r.read().decode("utf-8")).get("status") == "ok"
        except Exception:
            return False

    def launch_ok(self):
        self._launching = False
        self.launch_label.configure(text=self._with_fw_notice("启动成功 ✓"), fg=GREEN)
        self._save_state()
        self.after(500, lambda: self.show(9))

    def launch_fail(self, msg):
        self._launching = False
        self.launch_label.configure(text="启动失败：\n" + msg, fg=RED)
        self._set_footer(back=True, next_text="重试", hint="日志已保存在 向导启动日志.txt")
        self.btn_next.configure(command=self.begin_launch)

    # ================= 9 完成 =================
    def page_9(self):
        self._page_head("安装完成",
                        "服务已经在后台运行。关掉这个窗口不会影响它。下次双击「启动小管家」直接进控制台，"
                        "想改配置就双击「安装向导」。")
        c = self._card()
        url = "http://127.0.0.1:%d" % self.state["port"]
        tk.Label(c, text=url, bg=CARD, fg=CYAN, font=("Consolas", 18, "bold")).pack(
            anchor="w", padx=20, pady=(18, 4))
        tk.Label(c, text="把这个地址告诉你的答题插件/前端即可。网页控制台是独立进程，"
                         "单独占 %d 端口，按钮会自己拉起。" % PANEL_PORT,
                 bg=CARD, fg=MUTED, font=self.f["small"]).pack(anchor="w", padx=20)
        tk.Label(c, text=PANEL_URL, bg=CARD, fg=PURPLE, font=("Consolas", 12),
                 ).pack(anchor="w", padx=20, pady=(6, 0))
        br = tk.Frame(c, bg=CARD)
        br.pack(anchor="w", padx=20, pady=16)
        tk.Button(br, text="打开控制台", command=self.console_open,
                  bg=CYAN, fg="#04121A", relief="flat", font=self.f["body"], padx=16, pady=6,
                  cursor="hand2").pack(side="left")
        tk.Button(br, text="打开 3D 沙盘", command=lambda: webbrowser.open(PANEL_URL + "3d"),
                  bg=CARD_HL, fg=TEXT, relief="flat", font=self.f["body"], padx=16, pady=6,
                  cursor="hand2").pack(side="left", padx=8)
        tips = self._card()
        self._label(tips, "接下来：在 OCS 网课助手的设置里，把接口地址填成上面的地址，"
                          "即可开始使用。遇到问题可以看包内的 README.md。",
                    fg=MUTED, font=self.f["small"]).pack(anchor="w", padx=20, pady=12)
        self._set_footer(back=False, next_text="关闭窗口", hint="服务会继续在后台运行")
        self.btn_next.configure(command=self.destroy)

    # ================= 控制台（二次打开） =================
    def show_console(self):
        self.idx = -1
        self.title("OCS 小管家 · 控制台")
        self._clear()
        for lb in self.step_labels:
            lb.configure(fg=MUTED)
        self._page_head("控制台", "小管家已经安装过。这里可以看运行状态、启动或停止服务。")
        c = self._card()
        self.console_status = tk.Label(c, text="检查中…", bg=CARD, fg=MUTED, font=self.f["h2"])
        self.console_status.pack(anchor="w", padx=20, pady=(18, 4))
        self.console_detail = tk.Label(c, text="", bg=CARD, fg=MUTED, font=self.f["small"],
                                       justify="left", anchor="w", wraplength=820)
        self.console_detail.pack(anchor="w", padx=20, pady=(0, 14))
        br = tk.Frame(c, bg=CARD)
        br.pack(anchor="w", padx=20, pady=(0, 18))
        tk.Button(br, text="启动服务", command=self.console_start, bg=GREEN, fg="#062017",
                  relief="flat", font=self.f["body"], padx=16, pady=6, cursor="hand2").pack(side="left")
        # 「停止服务」要留引用：点下去立刻置灰，防止连点排队（停止过程本身在后台线程跑）
        self.console_stop_btn = tk.Button(br, text="停止服务", command=self.console_stop, bg=RED,
                                          fg="#2A0707", relief="flat", font=self.f["body"],
                                          padx=16, pady=6, cursor="hand2")
        self.console_stop_btn.pack(side="left", padx=8)
        tk.Button(br, text="打开控制台", command=self.console_open, bg=CARD_HL, fg=TEXT,
                  relief="flat", font=self.f["body"], padx=16, pady=6, cursor="hand2").pack(side="left")
        tk.Button(br, text="重新配置", command=self.reconfigure, bg=CARD_HL, fg=TEXT,
                  relief="flat", font=self.f["body"], padx=16, pady=6, cursor="hand2").pack(side="left", padx=8)
        way = self._card()
        self._label(way, "重新配置会重新走一遍向导，已填的 Key 不会丢；模式、端口可以改。",
                    fg=MUTED, font=self.f["small"]).pack(anchor="w", padx=20, pady=12)
        self._set_footer(back=False, next_text="关闭窗口", hint="服务在后台，关闭窗口不影响")
        self.btn_next.configure(command=self.destroy)
        self.refresh_console()

    def refresh_console(self):
        # 控制台页每 3 秒自排程刷新；离开该页后控件被 _clear 销毁，
        # 旧回调若继续操作会抛 AttributeError，这里检测到控件不在就停止整条排程。
        csw = getattr(self, "console_status", None)
        if csw is None or not csw.winfo_exists():
            return
        # 主线程只读缓存重画，探测丢给后台线程：以前把 status_ok + panel_ok 串在这里跑，
        # 服务停着时两次探测各走满 2 秒超时（合计 4 秒 > 3 秒刷新周期），主线程被占满，
        # 消息泵排不进去，窗口被判「未响应」——卡死就是这么来的。
        self._render_console()
        self._console_probe_now()
        self.after(3000, self.refresh_console)

    def _console_probe_now(self):
        """起一次后台探测。已在探测中就不重复排队，避免刷新变快后堆线程。"""
        if getattr(self, "_console_probe_busy", False):
            return
        self._console_probe_busy = True

        def work():
            st = {"relay_ok": False, "panel_ok": False, "ts": 0.0, "probed": True}
            try:
                st["relay_ok"] = self.status_ok(self.state["port"])
                st["panel_ok"] = self.panel_ok()
            finally:
                st["ts"] = time.time()
                self._post(lambda st=st: self._console_probe_done(st))

        threading.Thread(target=work, daemon=True).start()

    def _console_probe_done(self, st):
        self._console_state = st
        self._console_probe_busy = False
        self._render_console()

    def _render_console(self):
        """按 self._console_state 写两个 Label；文案与改动前逐字一致。"""
        csw = getattr(self, "console_status", None)
        det = getattr(self, "console_detail", None)
        if csw is None or not csw.winfo_exists():
            return
        st = self._console_state
        if not st.get("probed"):
            return              # 还没探测过：保持「检查中…」，不误报「已停止」
        panel_txt = ("网页控制台：运行中 %s" % PANEL_URL if st.get("panel_ok")
                     else "网页控制台：未启动（点「打开控制台」会自动拉起）")
        if st.get("relay_ok"):
            csw.configure(text="运行中 ●", fg=GREEN)
            if det is not None and det.winfo_exists():
                det.configure(
                    text=self._with_fw_notice(
                        "地址：http://127.0.0.1:%d    端口：%d    模式：%s\n%s"
                        % (self.state["port"], self.state["port"],
                           "联网增强" if self.state["mode"] == "full" else "本地模式",
                           panel_txt)))
        else:
            csw.configure(text="已停止 ○", fg=MUTED)
            if det is not None and det.winfo_exists():
                det.configure(text=self._with_fw_notice("当前没有检测到运行中的服务。\n" + panel_txt))

    def console_start(self):
        """点「启动服务」：没在跑才走向导的启动页。

        判活放到后台线程：psutil 缺失时要拉一次 netstat（几百毫秒），
        而这里还是 Tk 回调，一律不占主线程。

        判活异步之后，两次点击不再被主线程自动排队，前一次的探测还没回来就
        再点一次会连着开两遍启动页、起第二个 relay（Windows 上两个进程能同时
        占住 8765），所以这里自己加一道闸。
        """
        if getattr(self, "_console_starting", False):
            return
        self._console_starting = True

        def work():
            try:
                need = not self.status_ok(self.state["port"])
            except Exception:
                need = True

            def done():
                self._console_starting = False
                if need:
                    self.show(8)

            self._post(done)

        threading.Thread(target=work, daemon=True).start()

    def console_autostart(self):
        """启动入口（--console）专用：服务没在跑就自动拉起，进度写进控制台卡片。

        顺序固定：tikuAdapter（8060）→ smart_relay（8765，等 /status ok）
        → panel_server（8770，等 HTTP 200）→ 自动打开浏览器。
        已在跑的环节一律跳过，保证重复双击不会起第二份进程。
        """
        csw = getattr(self, "console_status", None)
        # 离开控制台页后控件会被销毁，旧回调不再操作
        if csw is None or not csw.winfo_exists():
            return
        if APP_DIR is None:
            self.console_status.configure(text="无法启动", fg=RED)
            self.console_detail.configure(text="找不到程序目录（程序/src 下没有 smart_relay.py）。")
            return
        env = os.environ.copy()
        env["OCS_PORT"] = str(self.state["port"])
        if self.state.get("mode") == "local":
            # 公开仓旧版 smart_relay 顶层强制要 zhipu_key，本地模式靠这个变量放行；
            # 新版 relay 不读该变量，设置无副作用。
            env["OCS_ALLOW_NO_KEY"] = "1"

        def work():
            # 两次探测从主线程搬到这里：服务停着时它们要各走满 2 秒超时，
            # 留在主线程上就是双击图标后窗口先僵 4 秒。判定口径与原来一致。
            relay_up = self.status_ok(self.state["port"])
            panel_up = self.panel_ok()
            if relay_up and panel_up:
                # 全都在跑：只把浏览器送到控制台，不重复起任何进程
                self._post(lambda: self._console_launch_ok(True))
                return
            if relay_up:
                self._post(lambda: self._set_console_text(
                    "正在启动网页控制台…", CYAN, "主服务已在运行，正在补起 8770 网页控制台。"))
            else:
                self._post(lambda: self._set_console_text(
                    "正在自动启动…", CYAN, "正在拉起本地服务，通常 2–5 秒。"))
            # 1) 免费题库聚合器（仅 Windows；不支持或启动失败都不阻断主流程）
            if self.tiku_available():
                self._post(lambda: self.console_detail.configure(
                    text="正在启动免费题库 tikuAdapter …"))
                self.start_tiku_adapter()
            # 2) 主服务：已在跑就跳过
            relay_ok = self.status_ok(self.state["port"])
            if not relay_ok:
                try:
                    self._post(lambda: self.console_detail.configure(
                        text=self._with_fw_notice("正在启动 smart_relay.py …")))
                    log = open(LOG_PATH, "w", encoding="utf-8")
                    self.proc = subprocess.Popen(
                        [sys.executable, "-u", "smart_relay.py"], cwd=APP_DIR, env=env,
                        stdout=log, stderr=subprocess.STDOUT,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                except Exception as exc:
                    # 默认参数绑定，原因同 begin_launch：except 结束后异常变量会被删除
                    self._post(lambda exc=exc: self._console_launch_fail(str(exc)))
                    return
                for _ in range(50):
                    time.sleep(0.35)
                    if self.proc.poll() is not None:
                        self._post(lambda: self._console_launch_fail(self._log_tail()))
                        return
                    if self.status_ok(self.state["port"]):
                        relay_ok = True
                        break
            if not relay_ok:
                self._post(lambda: self._console_launch_fail("等待 17 秒仍未就绪\n" + self._log_tail()))
                return
            # 3) 网页控制台：内部已判重，已在跑直接返回 True
            self._post(lambda: self.console_detail.configure(
                text="正在启动 8770 网页控制台 …"))
            panel_ok = self.panel_start()
            # 4) 成功才开浏览器（主服务或面板缺一个都没意义）
            self._post(lambda: self._console_launch_ok(panel_ok))

        threading.Thread(target=work, daemon=True).start()

    def _console_launch_ok(self, panel_ready=True):
        self._save_state()
        self.refresh_console()
        if panel_ready:
            webbrowser.open(PANEL_URL)
        else:
            self._set_console_text("服务已起，控制台没起来", RED,
                                   "8765 已就绪，但 8770 网页控制台没起来。"
                                   "日志见 控制台日志.log，可点「打开控制台」重试。")

    def _console_launch_fail(self, msg):
        self.console_status.configure(text="启动失败", fg=RED)
        self.console_detail.configure(
            text=self._with_fw_notice(
                msg + "\n可点「启动服务」按向导流程重试，详细日志见 向导启动日志.txt。"))

    def console_stop(self):
        """停止顺序：/shutdown 关主服务 → 关 tikuAdapter → 关网页控制台，
        最后按端口兜底，防止有残留进程仍占着端口。

        整段跑在后台线程里：原来串在主线程上，最坏要 45 秒（shutdown 3 + terminate
        wait 5 + 面板 5 + 三个端口各一次 netstat），等于把窗口焊死几十秒。
        点击后立刻置灰按钮，停止期间再点直接返回，不会排第二次。
        """
        if getattr(self, "_console_stopping", False):
            return
        self._console_stopping = True
        btn = getattr(self, "console_stop_btn", None)
        if btn is not None and btn.winfo_exists():
            try:
                btn.configure(state="disabled")
            except Exception:
                pass
        self._set_console_text("正在停止…", CYAN, "正在关闭 8765 / 8770 / 8060，通常几秒内完成。")

        def work():
            try:
                # 服务没在听就别发 /shutdown：那不是"关服务"，是白等一次 2 秒的连接失败
                if port_listening(self.state["port"]):
                    try:
                        urllib.request.urlopen(
                            "http://127.0.0.1:%d/shutdown" % self.state["port"], timeout=3).read()
                    except Exception:
                        pass
                # 免费题库聚合器一起关掉，避免后台残留进程
                self.stop_tiku_adapter()
                # 网页控制台是独立进程，不关会一直留在后台
                self.panel_stop()
                # 端口兜底：本进程没记到 PID 的残留也一并清掉。
                # 8060 必须在这里，tikuAdapter 常被另一个控制台窗口/上次双击拉起，
                # 只 terminate self.tiku_proc 关不掉它。
                for port in (self.state["port"], PANEL_PORT, TIKU_PORT):
                    self._kill_by_port(port)
            finally:
                self._post(self._console_stop_done)

        threading.Thread(target=work, daemon=True).start()

    def _console_stop_done(self):
        self._console_stopping = False
        btn = getattr(self, "console_stop_btn", None)
        if btn is not None and btn.winfo_exists():
            try:
                btn.configure(state="normal")
            except Exception:
                pass
        # 先按"已停"落一版，随后后台探测会给出真实结果（万一还有残留进程能立刻翻回来）
        self._console_state = {"relay_ok": False, "panel_ok": False,
                               "ts": time.time(), "probed": True}
        self._render_console()
        # 刚杀完进程，缓存的「在听」已经过期，不清掉会让界面闪回一次「运行中」
        _LISTEN_CACHE.clear()
        self._console_probe_now()

    def console_open(self):
        """打开网页控制台：8770 没跑就先起，再打开 8770。

        旧实现打开的是 http://127.0.0.1:8765/panel/ —— 8765 没有这个路由，
        返回的是一段 JSON 状态而不是网页，必须改掉。
        """
        if self.panel_ok():
            webbrowser.open(PANEL_URL)
            return
        self._set_console_text("正在启动网页控制台…", CYAN, "正在拉起 8770 面板，约 2–3 秒。")

        def work():
            ok = self.panel_start()
            self._post(lambda: self._console_open_done(ok))

        threading.Thread(target=work, daemon=True).start()

    def _console_open_done(self, ok):
        if ok:
            webbrowser.open(PANEL_URL)
            self.refresh_console()
        else:
            self._set_console_text("网页控制台启动失败", RED,
                                   "8770 没能起来，日志见 控制台日志.log。"
                                   "如果包里没有「程序\\panel\\panel_server.py」，请重新解压完整压缩包。")

    def reconfigure(self):
        try:
            os.remove(STATE_PATH)
        except Exception:
            pass
        self.show(0)


def main():
    if sys.platform == "darwin":
        try:
            from ctypes import cdll
            cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")
        except Exception:
            pass
    # 两个入口靠参数区分：--console 直接控制台并自动启动，--wizard 强制安装向导
    args = set(sys.argv[1:])
    if "--console" in args:
        entry_mode = "console"
    elif "--wizard" in args:
        entry_mode = "wizard"
    else:
        entry_mode = "auto"
    # B 方案：默认走本地 Web 向导（独立窗口/默认浏览器）。
    # --tk 强制旧界面；Web 启动失败也自动退回旧 tkinter 界面，保证安装不中断。
    if "--tk" not in args:
        try:
            import wizard_server
            wizard_server.run(entry_mode=entry_mode)
            return
        except Exception as exc:
            try:
                with open(LOG_PATH, "a", encoding="utf-8") as f:
                    f.write("[Web向导] 启动失败，回退 tkinter：%s\n" % exc)
            except Exception:
                pass
    app = Wizard(entry_mode=entry_mode)
    app.mainloop()


if __name__ == "__main__":
    main()
