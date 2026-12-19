# -*- coding: utf-8 -*-
"""OCS 小管家 · 本地 Web 安装向导服务（B 方案，深蓝单主题）。

只使用 Python 标准库：
  - 只绑定 127.0.0.1 的随机空闲端口，不对外网开放；
  - 启动时生成一次性 token，所有 /api 请求都必须带上（X-Wizard-Token 或 ?token=），
    缺失或错误返回 401；非本机 Host / Origin / 客户端地址一律拒绝；
  - 业务逻辑不重写，全部复用 install_wizard.Wizard 里的方法（端口判活、防火墙、
    免费题库、网页控制台、启动/停止、可选凭证读写等）；
  - 旧 tkinter 界面完整保留：install_wizard.main() 默认走本服务，
    带 --tk 或 Web 启动失败时自动退回旧界面。

Windows 下优先用 msedge --app=URL --window-size=1000,700 打开独立窗口（无地址栏），
找不到 Edge 或其它平台退回默认浏览器。测试/验收可先 create_server() 再自行启动线程。
"""

import hmac
import importlib.util
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

import install_wizard as iw

UI_FILES = ("index.html", "style.css", "app.js")
EDGE_RELATIVE = os.path.join("Microsoft", "Edge", "Application", "msedge.exe")
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
CHECK_ITEMS = (
    ("python", "Python 运行环境", "小管家本身是 Python 程序"),
    ("pip", "pip 包管理器", "安装 Pillow 等可选依赖要用"),
    ("pillow", "Pillow 图像库", "公式图片还原要用；不装也能启动"),
    ("write", "安装目录可写", "需要写入配置和日志"),
    ("port", "端口", "服务监听端口，被占用时需要换一个"),
    ("net", "能访问智谱接口", "只有联网模式需要；本地模式可忽略"),
)


# ---------------- 业务桥（复用旧 Wizard 方法） ----------------
class WizardBackend:
    """把 install_wizard.Wizard 中与界面无关的方法包成 JSON API 的状态机。"""

    def __init__(self, entry_mode="auto"):
        self.entry_mode = entry_mode
        self.state = {"mode": "full", "key": "", "port": iw.DEFAULT_PORT}
        self._lock = threading.RLock()
        self._done = False
        self._entry = "wizard"
        self._page = 0
        self._auto_start = False
        self._launching = False

        # 旧 Wizard 里这些方法不碰控件，用 __new__ 绕过 Tk 初始化后直接复用。
        self.w = object.__new__(iw.Wizard)
        self.w.state = self.state
        self.w.proc = None
        self.w.tiku_proc = None
        self.w.panel_proc = None
        self.w._firewall_notice = ""
        self.w._console_print = self._noop
        self.w._launching = False

        self.checks = {}
        self._checks_running = False
        self._install = {"running": False, "done": False, "ok": False, "log": [], "pillow": None}
        self._launch = {
            "state": "idle", "text": "", "ok": False,
            "error": "", "already_running": False,
        }
        self._console = {
            "starting": False, "stopping": False,
            "status": "", "detail": "", "color": "cyan",
            "error_status": "", "error_detail": "",
        }
        self._console_state = {"relay_ok": False, "panel_ok": False,
                               "ts": 0.0, "probed": False}
        self._probe_busy = False
        self.on_shutdown = None

        self._decide_entry()
        self._init_checks()

    @staticmethod
    def _noop(*args, **kwargs):
        return None

    # ---- 启动落点（与旧 Wizard.__init__/_load_state 语义一致） ----
    def _decide_entry(self):
        if self.entry_mode == "console":
            self._entry = "console"
            self._page = -1
            self._auto_start = True
            return
        if self.entry_mode == "wizard":
            self._entry = "wizard"
            self._page = 0
            self._auto_start = False
            return
        # auto：只有这个入口读 .wizard_state.json（旧行为）
        forced = os.environ.get("OCS_WIZARD_PAGE")
        if forced is not None:
            try:
                p = int(forced)
                if 0 <= p <= 9:
                    self._entry = "wizard"
                    self._page = p
                    self._auto_start = False
                    return
            except Exception:
                pass
        done = False
        try:
            if os.path.isfile(iw.STATE_PATH):
                with open(iw.STATE_PATH, "r", encoding="utf-8") as f:
                    st = json.load(f)
                allowed = ("port",) if self.entry_mode == "wizard" else ("mode", "port")
                self.state.update({k: v for k, v in st.items() if k in allowed})
                done = bool(st.get("done"))
        except Exception:
            pass
        self._done = done
        if done:
            self._entry = "console"
            self._page = -1
            self._auto_start = False
        else:
            self._entry = "wizard"
            self._page = 0
            self._auto_start = False

    # ---- 状态快照 ----
    def state_snapshot(self):
        with self._lock:
            mode = self.state.get("mode", "local")
            port = self.state.get("port", iw.DEFAULT_PORT)
            key_set = bool(self.state.get("key"))
            done = bool(self._done)
            entry = self._entry
            page = self._page
            auto_start = self._auto_start
        advanced = self.advanced_snapshot()
        return {
            "entry": entry,
            "page": page,
            "auto_start": auto_start,
            "mode": mode,
            "port": port,
            "done": done,
            "key_set": key_set,
            "key_path": iw.KEY_PATH,
            "key_file_exists": os.path.isfile(iw.KEY_PATH),
            "deepseek_set": advanced["deepseek_set"],
            "yanxi_set": advanced["yanxi_set"],
            "pillow_installed": self._pillow_installed(),
            "app_dir": iw.APP_DIR or "",
            "app_dir_missing": iw.APP_DIR is None,
            "tiku_available": self.w.tiku_available(),
            "panel_url": iw.PANEL_URL,
            "panel_port": iw.PANEL_PORT,
            "state_file_exists": os.path.isfile(iw.STATE_PATH),
            "launch": dict(self._launch),
            "install": self._install_snapshot(),
            "console": self._console_snapshot(),
            "checks_running": self._checks_running,
        }

    def _pillow_installed(self):
        try:
            return importlib.util.find_spec("PIL") is not None
        except Exception:
            return False

    # ---- 模式 ----
    def set_mode(self, mode):
        if mode not in ("local", "full"):
            raise ValueError("未知的运行模式")
        with self._lock:
            self.state["mode"] = mode
        return self.state_snapshot()

    # ---- 环境自检 ----
    def _init_checks(self):
        with self._lock:
            self.checks = {}
            for key, name, desc in CHECK_ITEMS:
                self.checks[key] = {
                    "name": ("端口 %d" % self.state.get("port", iw.DEFAULT_PORT))
                    if key == "port" else name,
                    "desc": desc, "ok": None, "status": "未检测", "detail": None,
                }

    def _reset_checks(self):
        with self._lock:
            for key, name, desc in CHECK_ITEMS:
                self.checks[key] = {
                    "name": ("端口 %d" % self.state.get("port", iw.DEFAULT_PORT))
                    if key == "port" else name,
                    "desc": desc, "ok": None, "status": "检测中…", "detail": None,
                }

    def _set_check(self, key, ok, status, detail=None):
        with self._lock:
            c = self.checks.get(key)
            if c is not None:
                c["ok"] = bool(ok)
                c["status"] = status
                c["detail"] = detail

    def checks_snapshot(self):
        with self._lock:
            items = [dict({"key": k}, **dict(v)) for k, v in self.checks.items()]
            running = self._checks_running
        return {"running": running, "checks": items}

    def run_checks(self):
        with self._lock:
            if self._checks_running:
                return
            self._checks_running = True
            self._reset_checks()
        threading.Thread(target=self._checks_work, daemon=True).start()

    def _checks_work(self):
        try:
            # Python
            v = sys.version_info
            ok = (v.major, v.minor) >= iw.REQUIRED_PY
            self._set_check("python", ok, "%d.%d.%d" % (v.major, v.minor, v.micro),
                            None if ok else "版本过低，请安装 Python 3.8 以上")
            # pip
            okp = False
            try:
                r = subprocess.run(
                    [sys.executable, "-m", "pip", "--version"],
                    capture_output=True, text=True, timeout=20,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                okp = r.returncode == 0
            except Exception:
                okp = False
            self._set_check("pip", okp, "可用" if okp else "不可用",
                            None if okp else "请重装 Python 并勾选 pip")
            # Pillow
            okpil = self._pillow_installed()
            self._set_check("pillow", okpil, "已安装" if okpil else "未安装",
                            None if okpil else "下一步可以一键安装")
            # 目录可写
            okw = False
            try:
                t = os.path.join(iw.BASE, ".wtest")
                with open(t, "w", encoding="utf-8") as f:
                    f.write("ok")
                os.remove(t)
                okw = True
            except Exception:
                okw = False
            self._set_check("write", okw, "可写" if okw else "不可写",
                            None if okw else "请把压缩包解压到桌面或文档目录，不要放在 C:\\Program Files")
            # 端口
            busy, mine = self.w._port_state()
            if not busy:
                self._set_check("port", True, "空闲")
            elif mine:
                self._set_check("port", True, "已在本机运行", "小管家正在运行，可直接用")
            else:
                self._set_check("port", False, "被占用", "下一步可改用其他端口（如 8766）")
            # 网络
            okn = self.w._net_ok("open.bigmodel.cn", 443)
            self._set_check("net", okn, "可连通" if okn else "未连通",
                            None if okn else "只影响联网模式；本地模式可忽略")
        finally:
            with self._lock:
                self._checks_running = False

    # ---- Pillow 安装 ----
    def _install_snapshot(self):
        with self._lock:
            d = dict(self._install)
            d["log"] = list(self._install["log"])
        return d

    def install_snapshot(self):
        d = self._install_snapshot()
        d["pillow_installed"] = self._pillow_installed()
        return d

    def install_pillow(self):
        with self._lock:
            if self._install["running"]:
                return
            self._install = {
                "running": True, "done": False, "ok": False,
                "log": ["$ %s -m pip install Pillow" % os.path.basename(sys.executable)],
                "pillow": self._pillow_installed(),
            }
        threading.Thread(target=self._install_work, daemon=True).start()

    def _install_append(self, line):
        with self._lock:
            self._install["log"].append(line)

    def _install_work(self):
        ok = False
        try:
            cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "Pillow",
                   "-i", "https://pypi.tuna.tsinghua.edu.cn/simple"]
            p = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            for line in p.stdout:
                self._install_append(line.rstrip())
            p.wait()
            ok = p.returncode == 0
        except Exception as e:
            self._install_append("[错误] %s" % e)
            ok = False
        if ok:
            self._install_append("[完成] Pillow 安装成功")
        else:
            self._install_append("[失败] 安装未完成。可以跳过，不影响基本答题。")
        with self._lock:
            self._install["running"] = False
            self._install["done"] = True
            self._install["ok"] = ok
            self._install["pillow"] = True if ok else self._pillow_installed()

    # ---- Key 验证 ----
    def verify(self, key):
        key = (key or "").strip()
        if not key:
            return {"ok": False, "msg": "还没有填 Key"}
        with self._lock:
            self.state["key"] = key
        ok, msg = False, ""
        try:
            body = json.dumps({"model": "glm-4-flash",
                               "messages": [{"role": "user", "content": "hi"}],
                               "max_tokens": 1}).encode("utf-8")
            req = urllib.request.Request(
                "https://open.bigmodel.cn/api/paas/v4/chat/completions",
                data=body,
                headers={"Content-Type": "application/json",
                         "Authorization": "Bearer " + key},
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
        if ok:
            with self._lock:
                self.state["key"] = key
        return {"ok": ok, "msg": msg}

    # ---- 高级可选项 ----
    def advanced_snapshot(self):
        """只返回掩码与是否已配置，绝不向后端响应写入明文。"""
        deepseek = self.w._read_optional(iw.DEEPSEEK_KEY_PATH)
        yanxi = self.w._read_optional(iw.YANXI_TOKEN_PATH)
        return {
            "deepseek_set": bool(deepseek),
            "deepseek_mask": iw.mask_secret(deepseek) if deepseek else "",
            "yanxi_set": bool(yanxi),
            "yanxi_mask": iw.mask_secret(yanxi) if yanxi else "",
        }

    def save_advanced(self, deepseek=None, yanxi=None, deepseek_action=None,
                      yanxi_action=None, deepseek_given=False, yanxi_given=False):
        self.w.save_advanced_fields(
            deepseek=deepseek, yanxi=yanxi,
            deepseek_action=deepseek_action, yanxi_action=yanxi_action,
            deepseek_given=deepseek_given, yanxi_given=yanxi_given)
        return self.advanced_snapshot()

    # ---- 启动主服务 ----
    def launch_snapshot(self):
        with self._lock:
            return dict(self._launch)

    def _launch_update(self, **kw):
        with self._lock:
            self._launch.update(kw)

    def _launch_fail(self, msg):
        with self._lock:
            self._launch.update(state="error", text="启动失败：\n" + msg,
                                ok=False, error=msg, already_running=False)

    def _launch_ok(self, text, already=False):
        with self._lock:
            self._launch.update(state="done", text=text, ok=True,
                                error="", already_running=bool(already))
            self._done = True
            self._launching = False
            self.w._launching = False

    def launch_start(self):
        with self._lock:
            if self._launching:
                return dict(self._launch)
            self._launching = True
            self.w._launching = True
            self._launch.update(state="running", text="准备中…", ok=False,
                                error="", already_running=False)
        threading.Thread(target=self._launch_work, daemon=True).start()
        return self.launch_snapshot()

    def _launch_work(self):
        try:
            mode = self.state.get("mode")
            key = self.state.get("key") or ""
            if mode == "full" and key:
                try:
                    with open(iw.KEY_PATH, "w", encoding="utf-8") as f:
                        f.write(key.strip())
                except Exception as e:
                    self._launch_fail("写入 Key 失败：%s" % e)
                    return
            if iw.APP_DIR is None:
                self._launch_fail("找不到程序目录，无法启动")
                return
            port = self.state["port"]
            env = os.environ.copy()
            env["OCS_PORT"] = str(port)
            if mode == "local":
                # 公开仓旧版 smart_relay 顶层强制要 zhipu_key，缺了直接退出；
                # 本地模式不写 Key，靠这个变量放行。新版 relay 不读该变量，无副作用。
                env["OCS_ALLOW_NO_KEY"] = "1"

            busy, mine = self.w._port_state(port)
            if mine:
                self._launch_ok("服务已经在运行，直接进入下一步", already=True)
                return

            self._launch_update(
                text=self.w._with_fw_notice("正在启动 smart_relay.py …"))
            if self.w.tiku_available():
                self._launch_update(text="正在启动免费题库 tikuAdapter …")
                self.w.start_tiku_adapter()
            try:
                self._launch_update(
                    text=self.w._with_fw_notice("正在启动 smart_relay.py …"))
                log = open(iw.LOG_PATH, "w", encoding="utf-8")
                self.w.proc = subprocess.Popen(
                    [sys.executable, "-u", "smart_relay.py"], cwd=iw.APP_DIR, env=env,
                    stdout=log, stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            except Exception as exc:
                self._launch_fail(str(exc))
                return
            for _ in range(50):
                time.sleep(0.35)
                if self.w.proc.poll() is not None:
                    self._launch_fail(self.w._log_tail())
                    return
                if self.w.status_ok(port):
                    self.w._save_state()
                    self._launch_ok(self.w._with_fw_notice("启动成功 ✓"))
                    return
            self._launch_fail("等待 17 秒仍未就绪\n" + self.w._log_tail())
        except Exception as exc:
            self._launch_fail(str(exc))
        finally:
            with self._lock:
                self._launching = False
                self.w._launching = False

    # ---- 控制台 ----
    def _console_snapshot(self):
        with self._lock:
            return dict(self._console)

    def _console_msg(self, status, detail, color="cyan"):
        with self._lock:
            self._console["status"] = status
            self._console["detail"] = detail
            self._console["color"] = color

    def _console_clear_error(self):
        with self._lock:
            self._console["error_status"] = ""
            self._console["error_detail"] = ""

    def _console_error(self, status, detail):
        with self._lock:
            self._console["error_status"] = status
            self._console["error_detail"] = detail

    def _probe_console(self):
        with self._lock:
            if self._probe_busy:
                return
            self._probe_busy = True
        try:
            st = {"relay_ok": False, "panel_ok": False,
                  "ts": time.time(), "probed": True}
            try:
                st["relay_ok"] = self.w.status_ok(self.state["port"])
            except Exception:
                pass
            try:
                st["panel_ok"] = self.w.panel_ok()
            except Exception:
                pass
            with self._lock:
                self._console_state = st
        finally:
            with self._lock:
                self._probe_busy = False

    def _console_payload(self):
        with self._lock:
            state = dict(self._console_state)
            con = dict(self._console)
            port = self.state["port"]
            mode = self.state["mode"]
        panel_txt = ("网页控制台：运行中 %s" % iw.PANEL_URL if state.get("panel_ok")
                     else "网页控制台：未启动（点「打开控制台」会自动拉起）")
        if con["starting"] or con["stopping"]:
            return {
                "status_text": con["status"], "color": con["color"],
                "detail": self.w._with_fw_notice(con["detail"]),
                "starting": con["starting"], "stopping": con["stopping"],
                "relay_ok": state.get("relay_ok", False),
                "panel_ok": state.get("panel_ok", False),
                "probed": state.get("probed", False),
            }
        if con["error_status"]:
            return {
                "status_text": con["error_status"], "color": "red",
                "detail": self.w._with_fw_notice(con["error_detail"]),
                "starting": False, "stopping": False,
                "relay_ok": state.get("relay_ok", False),
                "panel_ok": state.get("panel_ok", False),
                "probed": state.get("probed", False),
            }
        if state.get("relay_ok"):
            status_text = "运行中 ●"
            color = "green"
            detail = self.w._with_fw_notice(
                "地址：http://127.0.0.1:%d    端口：%d    模式：%s\n%s"
                % (port, port, "联网增强" if mode == "full" else "本地模式", panel_txt))
        else:
            status_text = "已停止 ○"
            color = "muted"
            detail = self.w._with_fw_notice(
                "当前没有检测到运行中的服务。\n" + panel_txt)
        return {
            "status_text": status_text, "color": color, "detail": detail,
            "starting": False, "stopping": False,
            "relay_ok": state.get("relay_ok", False),
            "panel_ok": state.get("panel_ok", False),
            "probed": state.get("probed", False),
        }

    def console_status(self, probe=True):
        if probe:
            self._probe_console()
        return self._console_payload()

    def console_start(self, open_panel=False):
        """--console 入口的自动启动（旧 console_autostart）：tiku→relay→panel→打开浏览器。"""
        with self._lock:
            if self._console["starting"] or self._console["stopping"]:
                return self._console_payload()
            self._console["starting"] = True
            self._console["status"] = "正在自动启动…"
            self._console["detail"] = "正在拉起本地服务，通常 2–5 秒。"
            self._console["color"] = "cyan"
            self._console["error_status"] = ""
            self._console["error_detail"] = ""
        threading.Thread(target=self._console_start_work, args=(open_panel,),
                         daemon=True).start()
        return self._console_payload()

    def _console_start_work(self, open_panel):
        try:
            if iw.APP_DIR is None:
                self._console_error("无法启动",
                                    "找不到程序目录（程序/src 下没有 smart_relay.py）。")
                return
            port = self.state["port"]
            mode = self.state.get("mode")
            env = os.environ.copy()
            env["OCS_PORT"] = str(port)
            if mode == "local":
                env["OCS_ALLOW_NO_KEY"] = "1"

            relay_up = self.w.status_ok(port)
            panel_up = self.w.panel_ok()
            if relay_up and panel_up:
                self.w._save_state()
                self._done = True
                if open_panel:
                    self._open_browser(iw.PANEL_URL)
                return
            if relay_up:
                self._console_msg("正在启动网页控制台…",
                                  "主服务已在运行，正在补起 8770 网页控制台。")
            else:
                self._console_msg("正在自动启动…",
                                  "正在拉起本地服务，通常 2–5 秒。")
            if self.w.tiku_available():
                self._console_msg("正在自动启动…", "正在启动免费题库 tikuAdapter …")
                self.w.start_tiku_adapter()
            relay_ok = self.w.status_ok(port)
            if not relay_ok:
                try:
                    self._console_msg("正在自动启动…",
                                      self.w._with_fw_notice("正在启动 smart_relay.py …"))
                    log = open(iw.LOG_PATH, "w", encoding="utf-8")
                    self.w.proc = subprocess.Popen(
                        [sys.executable, "-u", "smart_relay.py"], cwd=iw.APP_DIR, env=env,
                        stdout=log, stderr=subprocess.STDOUT,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                except Exception as exc:
                    self._console_error("启动失败", str(exc)
                                        + "\n可点「启动服务」按向导流程重试，详细日志见 向导启动日志.txt。")
                    return
                for _ in range(50):
                    time.sleep(0.35)
                    if self.w.proc.poll() is not None:
                        self._console_error("启动失败", self.w._log_tail()
                                            + "\n可点「启动服务」按向导流程重试，详细日志见 向导启动日志.txt。")
                        return
                    if self.w.status_ok(port):
                        relay_ok = True
                        break
            if not relay_ok:
                self._console_error("启动失败", "等待 17 秒仍未就绪\n" + self.w._log_tail()
                                    + "\n可点「启动服务」按向导流程重试，详细日志见 向导启动日志.txt。")
                return
            self._console_msg("正在启动网页控制台…", "正在启动 8770 网页控制台 …")
            panel_ok = self.w.panel_start()
            self.w._save_state()
            self._done = True
            if panel_ok:
                if open_panel:
                    self._open_browser(iw.PANEL_URL)
            else:
                self._console_error("服务已起，控制台没起来",
                                    "8765 已就绪，但 8770 网页控制台没起来。"
                                    "日志见 控制台日志.log，可点「打开控制台」重试。")
        finally:
            with self._lock:
                self._console["starting"] = False

    def console_stop(self):
        with self._lock:
            if self._console["stopping"]:
                return self._console_payload()
            self._console["stopping"] = True
            self._console["status"] = "正在停止…"
            self._console["detail"] = "正在关闭 8765 / 8770 / 8060，通常几秒内完成。"
            self._console["color"] = "cyan"
            self._console["error_status"] = ""
            self._console["error_detail"] = ""
        try:
            port = self.state["port"]
            if iw.port_listening(port):
                try:
                    urllib.request.urlopen(
                        "http://127.0.0.1:%d/shutdown" % port, timeout=3).read()
                except Exception:
                    pass
            self.w.stop_tiku_adapter()
            self.w.panel_stop()
            for p in (port, iw.PANEL_PORT, iw.TIKU_PORT):
                self.w._kill_by_port(p)
        finally:
            with self._lock:
                self._console["stopping"] = False
                self._console_state = {"relay_ok": False, "panel_ok": False,
                                       "ts": time.time(), "probed": True}
            iw._LISTEN_CACHE.clear()
        self._probe_console()
        return self._console_payload()

    def console_open(self):
        if self.w.panel_ok():
            self._open_browser(iw.PANEL_URL)
            return {"ok": True, "url": iw.PANEL_URL}
        self._console_msg("正在启动网页控制台…", "正在拉起 8770 面板，约 2–3 秒。")
        ok = self.w.panel_start()
        if ok:
            with self._lock:
                self._console["status"] = ""
                self._console["detail"] = ""
            self._open_browser(iw.PANEL_URL)
            self._probe_console()
            return {"ok": True, "url": iw.PANEL_URL}
        self._console_error("网页控制台启动失败",
                            "8770 没能起来，日志见 控制台日志.log。"
                            "如果包里没有「程序\\panel\\panel_server.py」，请重新解压完整压缩包。")
        return {"ok": False, "url": iw.PANEL_URL, "error": "8770 没能起来"}

    def _open_browser(self, url):
        try:
            return bool(webbrowser.open(url))
        except Exception:
            return False

    def open_external(self, target):
        if target == "register":
            url = "https://open.bigmodel.cn/"
        elif target == "3d":
            url = iw.PANEL_URL + "3d"
        elif target == "panel":
            url = iw.PANEL_URL
        else:
            raise ValueError("未知的打开目标")
        return {"ok": self._open_browser(url), "url": url}

    def reconfigure(self):
        try:
            os.remove(iw.STATE_PATH)
        except Exception:
            pass
        with self._lock:
            self._done = False
            self._entry = "wizard"
            self._page = 0
            self._auto_start = False
            self.state["done"] = False
        return self.state_snapshot()

    def request_shutdown(self):
        cb = self.on_shutdown
        if cb is not None:
            try:
                cb()
            except Exception:
                pass


# ---------------- HTTP 服务 ----------------
class WizardHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, server_address, handler, backend, token, ui_dir):
        self.backend = backend
        self.token = token
        self.ui_dir = ui_dir
        super().__init__(server_address, handler)


class WizardRequestHandler(BaseHTTPRequestHandler):
    server_version = "OCS-Wizard"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    # ---- 安全门 ----
    def _client_is_local(self):
        try:
            return self.client_address[0] in LOCAL_HOSTS
        except Exception:
            return False

    def _host_ok(self):
        host = (self.headers.get("Host") or "").strip()
        port = self.server.server_address[1]
        allowed = set()
        for h in ("127.0.0.1", "localhost"):
            allowed.add("%s:%d" % (h, port))
        return host in allowed

    def _origin_ok(self):
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        port = self.server.server_address[1]
        allowed = {"http://127.0.0.1:%d" % port, "http://localhost:%d" % port}
        return origin in allowed

    def _token_ok(self, parsed):
        supplied = self.headers.get("X-Wizard-Token")
        if supplied is None:
            q = parse_qs(parsed.query).get("token")
            supplied = q[0] if q else ""
        if not supplied:
            return False
        try:
            return hmac.compare_digest(str(supplied), str(self.server.token))
        except Exception:
            return False

    # ---- 响应 ----
    def _send_bytes(self, status, data, ctype, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if data:
            try:
                self.wfile.write(data)
            except Exception:
                pass

    def _send_json(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, data, "application/json; charset=utf-8")

    def _send_error_json(self, status, message):
        self._send_json(status, {"ok": False, "error": message})

    def _send_empty(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    # ---- 路由 ----
    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def _handle(self, method):
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            if not self._client_is_local() or not self._host_ok():
                self._send_error_json(403, "拒绝非本机访问")
                return
            if path in ("/", "/index.html", "/style.css", "/app.js", "/favicon.ico"):
                if method != "GET":
                    self._send_error_json(405, "不支持的请求方法")
                    return
                self._serve_static(path)
                return
            if not path.startswith("/api/"):
                self._send_error_json(404, "未找到")
                return
            if not self._origin_ok():
                self._send_error_json(403, "拒绝非本机来源")
                return
            if not self._token_ok(parsed):
                self._send_error_json(401, "缺少或错误的访问令牌")
                return
            body = {}
            if method == "POST":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except Exception:
                    length = 0
                if length < 0 or length > 1024 * 1024:
                    self._send_error_json(413, "请求内容过大")
                    return
                raw = self.rfile.read(length) if length else b""
                if raw:
                    try:
                        body = json.loads(raw.decode("utf-8"))
                    except Exception:
                        self._send_error_json(400, "请求格式不正确")
                        return
                    if not isinstance(body, dict):
                        self._send_error_json(400, "请求格式不正确")
                        return
            self._dispatch(method, path, body)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            try:
                self._send_error_json(500, "向导服务内部错误：%s" % exc)
            except Exception:
                pass

    def _dispatch(self, method, path, body):
        backend = self.server.backend
        try:
            if path == "/api/state":
                if method != "GET":
                    self._send_error_json(405, "不支持的请求方法")
                    return
                data = backend.state_snapshot()
            elif path == "/api/checks":
                if method == "POST":
                    backend.run_checks()
                elif method != "GET":
                    self._send_error_json(405, "不支持的请求方法")
                    return
                data = backend.checks_snapshot()
            elif path == "/api/install":
                if method == "POST":
                    backend.install_pillow()
                elif method != "GET":
                    self._send_error_json(405, "不支持的请求方法")
                    return
                data = backend.install_snapshot()
            elif path == "/api/mode":
                if method != "POST":
                    self._send_error_json(405, "不支持的请求方法")
                    return
                data = backend.set_mode(str(body.get("mode", "")))
            elif path == "/api/verify":
                if method != "POST":
                    self._send_error_json(405, "不支持的请求方法")
                    return
                data = backend.verify(str(body.get("key", "")))
            elif path == "/api/advanced":
                if method == "POST":
                    data = backend.save_advanced(
                        body.get("deepseek"), body.get("yanxi"),
                        deepseek_action=body.get("deepseek_action"),
                        yanxi_action=body.get("yanxi_action"),
                        deepseek_given=("deepseek" in body),
                        yanxi_given=("yanxi" in body))
                elif method == "GET":
                    data = backend.advanced_snapshot()
                else:
                    self._send_error_json(405, "不支持的请求方法")
                    return
            elif path == "/api/launch":
                if method == "POST":
                    data = backend.launch_start()
                elif method == "GET":
                    data = backend.launch_snapshot()
                else:
                    self._send_error_json(405, "不支持的请求方法")
                    return
            elif path == "/api/console/status":
                if method != "GET":
                    self._send_error_json(405, "不支持的请求方法")
                    return
                data = backend.console_status(probe=True)
            elif path == "/api/console/start":
                if method != "POST":
                    self._send_error_json(405, "不支持的请求方法")
                    return
                data = backend.console_start(open_panel=bool(body.get("open")))
            elif path == "/api/console/stop":
                if method != "POST":
                    self._send_error_json(405, "不支持的请求方法")
                    return
                data = backend.console_stop()
            elif path == "/api/console/open":
                if method != "POST":
                    self._send_error_json(405, "不支持的请求方法")
                    return
                data = backend.console_open()
            elif path == "/api/open":
                if method != "POST":
                    self._send_error_json(405, "不支持的请求方法")
                    return
                data = backend.open_external(str(body.get("target", "")))
            elif path == "/api/reconfigure":
                if method != "POST":
                    self._send_error_json(405, "不支持的请求方法")
                    return
                data = backend.reconfigure()
            elif path == "/api/shutdown":
                if method != "POST":
                    self._send_error_json(405, "不支持的请求方法")
                    return
                self._send_json(200, {"ok": True})
                backend.request_shutdown()
                return
            else:
                self._send_error_json(404, "未找到")
                return
            self._send_json(200, data)
        except ValueError as exc:
            self._send_error_json(400, str(exc))

    def _serve_static(self, path):
        if path == "/favicon.ico":
            self._send_empty(204)
            return
        name = "index.html" if path == "/" else path.lstrip("/")
        if name not in UI_FILES:
            self._send_error_json(404, "未找到")
            return
        full = os.path.join(self.server.ui_dir, name)
        ctype = {"index.html": "text/html; charset=utf-8",
                 "style.css": "text/css; charset=utf-8",
                 "app.js": "application/javascript; charset=utf-8"}[name]
        try:
            with open(full, "rb") as f:
                data = f.read()
        except Exception:
            self._send_error_json(404, "未找到向导界面文件")
            return
        headers = {"Content-Security-Policy":
                   "default-src 'self'; img-src 'self' data:; "
                   "style-src 'self' 'unsafe-inline'; script-src 'self'; "
                   "connect-src 'self'; base-uri 'none'; form-action 'self'"}
        self._send_bytes(200, data, ctype, headers)


# ---------------- 创建 / 启动 ----------------
def create_server(backend=None, token=None, ui_dir=None, entry_mode="auto"):
    """创建监听 127.0.0.1 随机端口的服务，返回 (server, backend, token)。"""
    if ui_dir is None:
        ui_dir = os.path.join(iw.BASE, "向导界面")
    for name in UI_FILES:
        if not os.path.isfile(os.path.join(ui_dir, name)):
            raise RuntimeError("向导界面文件缺失：%s" % name)
    if backend is None:
        backend = WizardBackend(entry_mode=entry_mode)
    if token is None:
        token = secrets.token_urlsafe(32)
    httpd = WizardHTTPServer(("127.0.0.1", 0), WizardRequestHandler, backend, token, ui_dir)
    return httpd, backend, token


def make_url(server, token):
    port = server.server_address[1]
    return "http://127.0.0.1:%d/?token=%s" % (port, quote(token, safe=""))


def _edge_candidates():
    if os.name != "nt":
        return []
    seed_dirs = []
    for key in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        base = os.environ.get(key)
        if base:
            seed_dirs.append(base)
    out = []
    for base in seed_dirs:
        p = os.path.join(base, EDGE_RELATIVE)
        if p not in out:
            out.append(p)
    return out


def find_edge():
    for p in _edge_candidates():
        if os.path.isfile(p):
            return p
    if os.name == "nt":
        try:
            found = shutil.which("msedge")
            if found:
                return found
        except Exception:
            pass
    return None


def edge_command(edge_path, url, profile_dir=None):
    cmd = [edge_path, "--app=" + url, "--window-size=1000,700"]
    if profile_dir:
        cmd += ["--user-data-dir=" + profile_dir,
                "--no-first-run", "--no-default-browser-check"]
    return cmd


def open_ui_window(url, edge_path=None, profile_dir=None, popen=None, browser_open=None):
    """打开向导界面：Windows 优先 Edge 独立窗口，否则退回默认浏览器。

    返回 (进程或 None, 方式)；方式为 "edge" / "browser" / None（都失败）。
    """
    popen = popen or subprocess.Popen
    browser_open = browser_open or webbrowser.open
    if os.name == "nt":
        edge = edge_path if edge_path is not None else find_edge()
        if edge:
            try:
                proc = popen(edge_command(edge, url, profile_dir))
                return proc, "edge"
            except Exception:
                pass
    try:
        ok = browser_open(url)
    except Exception:
        ok = False
    return None, ("browser" if ok else None)


def run(entry_mode="auto"):
    """启动本地 Web 向导并等待窗口关闭。失败时抛异常，交由调用方回退 tkinter。"""
    httpd, backend, token = create_server(entry_mode=entry_mode)
    url = make_url(httpd, token)
    thread = threading.Thread(target=httpd.serve_forever,
                              kwargs={"poll_interval": 0.2}, daemon=True)
    thread.start()
    done = threading.Event()
    backend.on_shutdown = done.set

    edge = find_edge() if os.name == "nt" else None
    profile_dir = None
    if edge:
        try:
            profile_dir = tempfile.mkdtemp(prefix="ocs-wizard-edge-")
        except Exception:
            profile_dir = None
    proc = None
    try:
        proc, how = open_ui_window(url, edge_path=edge, profile_dir=profile_dir)
        if how is None:
            raise RuntimeError("没有找到可用的浏览器")
        if proc is not None:
            while proc.poll() is None:
                if done.wait(0.2):
                    break
        else:
            done.wait()
    finally:
        try:
            httpd.shutdown()
        except Exception:
            pass
        try:
            httpd.server_close()
        except Exception:
            pass
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        if profile_dir:
            shutil.rmtree(profile_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    _args = set(sys.argv[1:])
    _mode = "console" if "--console" in _args else "wizard" if "--wizard" in _args else "auto"
    raise SystemExit(run(entry_mode=_mode))
