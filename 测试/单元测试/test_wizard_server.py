# -*- coding: utf-8 -*-
"""本地 Web 向导服务（wizard_server）的安全门与核心 API 单测。

所有会写文件的用例都把 install_wizard 的 BASE / STATE_PATH / KEY_PATH 等
重定向到临时目录，绝不触碰真实凭证、题库或安装状态。
"""
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import install_wizard as iw  # noqa: E402
import wizard_server as ws  # noqa: E402


FAKE_RELAY = r"""
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/status":
            body = json.dumps({"status": "ok"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, fmt, *args):
        return

HTTPServer(("127.0.0.1", int(os.environ["OCS_PORT"])), Handler).serve_forever()
"""


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """把向导会读写的路径全部移到临时目录。"""
    monkeypatch.setattr(iw, "BASE", str(tmp_path))
    monkeypatch.setattr(iw, "STATE_PATH", str(tmp_path / ".wizard_state.json"))
    monkeypatch.setattr(iw, "LOG_PATH", str(tmp_path / "向导启动日志.txt"))
    monkeypatch.setattr(iw, "KEY_PATH", str(tmp_path / "zhipu_key.txt"))
    monkeypatch.setattr(iw, "DEEPSEEK_KEY_PATH", str(tmp_path / "deepseek_key.txt"))
    monkeypatch.setattr(iw, "YANXI_TOKEN_PATH", str(tmp_path / "yanxi_token.txt"))
    monkeypatch.setattr(iw, "APP_DIR", None)
    monkeypatch.setattr(iw, "TIKU_EXE", str(tmp_path / "tikuAdapter.exe"))
    monkeypatch.delenv("OCS_WIZARD_PAGE", raising=False)
    return tmp_path


@pytest.fixture
def server(isolated):
    backend = ws.WizardBackend(entry_mode="wizard")
    ui_dir = os.path.join(ROOT, "向导界面")
    httpd, backend, token = ws.create_server(
        backend=backend, token="test-token", ui_dir=ui_dir)
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield httpd, backend, token
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(2.0)


def request(httpd, method, path, token=None, body=None, headers=None):
    conn = http.client.HTTPConnection(
        "127.0.0.1", httpd.server_address[1], timeout=8)
    hdrs = dict(headers or {})
    if token is not None:
        hdrs["X-Wizard-Token"] = token
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    try:
        conn.request(method, path, body=data, headers=hdrs)
        res = conn.getresponse()
        raw = res.read()
        status = res.status
    finally:
        conn.close()
    try:
        obj = json.loads(raw.decode("utf-8")) if raw else None
    except Exception:
        obj = None
    return status, obj, raw


def wait_launch(httpd, token, timeout=8.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        status, data, _ = request(httpd, "GET", "/api/launch", token=token)
        assert status == 200
        last = data
        if data["state"] in ("done", "error"):
            return data
        time.sleep(0.1)
    raise AssertionError("启动没有在 %.1fs 内结束：%r" % (timeout, last))


# ---------------- 安全门 ----------------
def test_missing_or_wrong_token_is_401(server):
    httpd, _backend, token = server
    status, obj, _ = request(httpd, "GET", "/api/state")
    assert status == 401
    assert obj["ok"] is False

    status, _obj, _ = request(httpd, "GET", "/api/state", token="wrong")
    assert status == 401

    status, data, _ = request(httpd, "GET", "/api/state", token=token)
    assert status == 200
    assert data["entry"] == "wizard"


def test_token_can_be_passed_in_query_for_api(server):
    httpd, _backend, token = server
    status, data, _ = request(httpd, "GET", "/api/state?token=" + token)
    assert status == 200
    assert data["entry"] == "wizard"


def test_server_binds_only_loopback(server):
    httpd, _backend, _token = server
    assert httpd.server_address[0] == "127.0.0.1"
    assert httpd.socket.getsockname()[0] == "127.0.0.1"
    assert httpd.server_address[1] != 0


def test_non_local_host_and_origin_are_rejected(server):
    httpd, _backend, token = server
    port = httpd.server_address[1]

    status, _obj, _ = request(
        httpd, "GET", "/api/state", token=token,
        headers={"Host": "evil.example:%d" % port})
    assert status == 403

    status, _obj, _ = request(
        httpd, "GET", "/api/state", token=token,
        headers={"Origin": "http://evil.example"})
    assert status == 403

    status, _data, _ = request(
        httpd, "GET", "/api/state", token=token,
        headers={"Origin": "http://127.0.0.1:%d" % port})
    assert status == 200


def test_static_ui_is_served_without_token(server):
    httpd, _backend, _token = server
    status, _obj, raw = request(httpd, "GET", "/")
    assert status == 200
    assert "正在连接本地向导" in raw.decode("utf-8")


# ---------------- 核心 API 冒烟 ----------------
def test_mode_and_advanced_round_trip_in_temp_dir(server, isolated):
    httpd, _backend, token = server

    status, data, _ = request(
        httpd, "POST", "/api/mode", token=token, body={"mode": "full"})
    assert status == 200
    assert data["mode"] == "full"

    status, _obj, _ = request(
        httpd, "POST", "/api/mode", token=token, body={"mode": "bogus"})
    assert status == 400

    status, data, _ = request(httpd, "GET", "/api/state", token=token)
    assert status == 200
    assert data["mode"] == "full"
    assert data["key_path"] == str(isolated / "zhipu_key.txt")
    assert "key" not in data

    ds_key = "sk-68d4abcd1234efgh13669"
    yx_key = "yanxi-1234567890abcdef"
    status, data, raw = request(
        httpd, "POST", "/api/advanced", token=token,
        body={"deepseek": ds_key, "yanxi": yx_key})
    assert status == 200
    assert data["deepseek_set"] is True
    assert data["yanxi_set"] is True
    assert data["deepseek_mask"] == "sk-68d****3669"
    assert data["yanxi_mask"] == "yanxi-****cdef"
    body_text = raw.decode("utf-8")
    assert ds_key not in body_text and yx_key not in body_text
    assert (isolated / "deepseek_key.txt").read_text(encoding="utf-8") == ds_key
    assert (isolated / "yanxi_token.txt").read_text(encoding="utf-8") == yx_key

    status, data, raw = request(httpd, "GET", "/api/advanced", token=token)
    assert status == 200
    body_text = raw.decode("utf-8")
    assert ds_key not in body_text and yx_key not in body_text
    assert data["deepseek_mask"] == "sk-68d****3669"
    assert data["yanxi_mask"] == "yanxi-****cdef"


def test_advanced_get_only_returns_masks_and_no_plaintext(server, isolated):
    httpd, _backend, token = server
    ds_key = "sk-68d4abcd1234efgh13669"
    yx_key = "yanxi-1234567890abcdef"
    (isolated / "deepseek_key.txt").write_text(ds_key, encoding="utf-8")
    (isolated / "yanxi_token.txt").write_text(yx_key, encoding="utf-8")

    status, data, raw = request(httpd, "GET", "/api/advanced", token=token)
    assert status == 200
    assert set(data) == {"deepseek_set", "deepseek_mask", "yanxi_set", "yanxi_mask"}
    assert data == {
        "deepseek_set": True,
        "deepseek_mask": "sk-68d****3669",
        "yanxi_set": True,
        "yanxi_mask": "yanxi-****cdef",
    }
    text = raw.decode("utf-8")
    assert ds_key not in text and yx_key not in text

    status, state, state_raw = request(httpd, "GET", "/api/state", token=token)
    assert status == 200
    assert state["deepseek_set"] is True and state["yanxi_set"] is True
    state_text = state_raw.decode("utf-8")
    assert ds_key not in state_text and yx_key not in state_text


def test_mask_secret_vectors_python_and_js():
    vectors = [
        ("sk-68d4abcd1234efgh13669", "sk-68d****3669"),
        ("123456789012", "123456****9012"),
        ("12345678901", "****"),
        ("", ""),
        ("   ", ""),
    ]
    for value, expected in vectors:
        assert iw.mask_secret(value) == expected

    app_path = os.path.join(ROOT, "向导界面", "app.js")
    with open(app_path, "r", encoding="utf-8") as f:
        app_src = f.read()
    match = re.search(r"function maskSecret\(value\) \{.*?\n  \}", app_src, re.S)
    assert match is not None, "app.js 缺少 maskSecret 实现"
    node = shutil.which("node")
    if not node:
        pytest.skip("未找到 node，跳过 JS 掩码同向量核对")
    script = (
        "const vectors = " + json.dumps([v for v, _ in vectors], ensure_ascii=False) + ";\n"
        + match.group(0) + "\n"
        + "process.stdout.write(JSON.stringify(vectors.map(maskSecret)));"
    )
    proc = subprocess.run(
        [node, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == [expected for _, expected in vectors]


def test_advanced_keep_preserves_content_and_mtime(server, isolated):
    httpd, _backend, token = server
    ds = isolated / "deepseek_key.txt"
    yx = isolated / "yanxi_token.txt"
    ds.write_text("ds-keep-1234567890", encoding="utf-8")
    yx.write_text("yx-keep-1234567890", encoding="utf-8")
    stamp = 1_600_000_000_000_000_000
    for path in (ds, yx):
        os.utime(path, ns=(stamp, stamp))
    before = {path: (path.read_text(encoding="utf-8"), path.stat().st_mtime_ns)
              for path in (ds, yx)}

    status, data, _ = request(
        httpd, "POST", "/api/advanced", token=token,
        body={"deepseek_action": "keep", "yanxi_action": "keep",
              "deepseek": "SHOULD-NOT-WRITE", "yanxi": "SHOULD-NOT-WRITE"})
    assert status == 200
    assert data["deepseek_set"] is True and data["yanxi_set"] is True
    for path, (content, mtime_ns) in before.items():
        assert path.read_text(encoding="utf-8") == content
        assert path.stat().st_mtime_ns == mtime_ns


def test_advanced_missing_fields_do_not_touch_files(server, isolated):
    httpd, _backend, token = server
    ds = isolated / "deepseek_key.txt"
    yx = isolated / "yanxi_token.txt"
    ds.write_text("ds-body-1234567890", encoding="utf-8")
    yx.write_text("yx-body-1234567890", encoding="utf-8")
    stamp = 1_600_000_000_000_000_000
    for path in (ds, yx):
        os.utime(path, ns=(stamp, stamp))
    before = {path: (path.read_text(encoding="utf-8"), path.stat().st_mtime_ns)
              for path in (ds, yx)}

    for body in ({}, {"mode": "full"}):
        status, _data, _ = request(
            httpd, "POST", "/api/advanced", token=token, body=body)
        assert status == 200
        for path, (content, mtime_ns) in before.items():
            assert path.read_text(encoding="utf-8") == content
            assert path.stat().st_mtime_ns == mtime_ns


def test_advanced_set_writes_stripped_value_and_rejects_empty(server, isolated):
    httpd, _backend, token = server
    ds = isolated / "deepseek_key.txt"
    yx = isolated / "yanxi_token.txt"
    ds.write_text("old-ds-1234567890", encoding="utf-8")
    yx.write_text("old-yx-1234567890", encoding="utf-8")

    new_key = "sk-new-1234567890"
    status, data, raw = request(
        httpd, "POST", "/api/advanced", token=token,
        body={"deepseek": "  " + new_key + "  "})
    assert status == 200
    assert ds.read_text(encoding="utf-8") == new_key
    assert yx.read_text(encoding="utf-8") == "old-yx-1234567890"
    assert data["deepseek_mask"] == "sk-new****7890"
    assert new_key not in raw.decode("utf-8")

    status, data, _ = request(
        httpd, "POST", "/api/advanced", token=token,
        body={"deepseek_action": "set", "deepseek": "   "})
    assert status == 400
    assert "不能为空" in data["error"]
    assert ds.read_text(encoding="utf-8") == new_key

    status, data, _ = request(
        httpd, "POST", "/api/advanced", token=token,
        body={"yanxi_action": "delete"})
    assert status == 400
    assert yx.read_text(encoding="utf-8") == "old-yx-1234567890"


def test_advanced_clear_only_removes_requested_file(server, isolated):
    httpd, _backend, token = server
    ds = isolated / "deepseek_key.txt"
    yx = isolated / "yanxi_token.txt"
    ds.write_text("ds-clear-1234567890", encoding="utf-8")
    yx.write_text("yx-clear-1234567890", encoding="utf-8")

    status, data, raw = request(
        httpd, "POST", "/api/advanced", token=token,
        body={"deepseek_action": "clear"})
    assert status == 200
    assert not ds.exists()
    assert yx.read_text(encoding="utf-8") == "yx-clear-1234567890"
    assert data["deepseek_set"] is False
    assert data["deepseek_mask"] == ""
    assert data["yanxi_set"] is True
    assert "ds-clear-1234567890" not in raw.decode("utf-8")


def test_advanced_legacy_empty_string_keeps_files(server, isolated):
    httpd, _backend, token = server
    ds = isolated / "deepseek_key.txt"
    yx = isolated / "yanxi_token.txt"
    ds.write_text("ds-legacy-1234567890", encoding="utf-8")
    yx.write_text("yx-legacy-1234567890", encoding="utf-8")

    status, data, _ = request(
        httpd, "POST", "/api/advanced", token=token,
        body={"deepseek": "", "yanxi": ""})
    assert status == 200
    assert ds.read_text(encoding="utf-8") == "ds-legacy-1234567890"
    assert yx.read_text(encoding="utf-8") == "yx-legacy-1234567890"
    assert data["deepseek_set"] is True and data["yanxi_set"] is True


def test_step_titles_have_no_numbers_and_match_expected():
    root = ROOT
    with open(os.path.join(root, "向导界面", "app.js"), "r", encoding="utf-8") as f:
        app_src = f.read()
    with open(os.path.join(root, "install_wizard.py"), "r", encoding="utf-8") as f:
        tk_src = f.read()
    expected = [
        "欢迎使用 OCS 小管家",
        "环境自检",
        "安装可选依赖",
        "选择运行模式",
        "申请一个免费的 Key",
        "填入 Key",
        "高级可选项（都可以跳过）",
        "确认配置",
        "启动服务",
        "安装完成",
    ]
    app_titles = re.findall(r'pageHead\(\s*"([^"]+)"', app_src)
    tk_titles = re.findall(r'_page_head\(\s*"([^"]+)"', tk_src)
    assert app_titles == expected + ["控制台"]
    for title in expected:
        assert title in tk_titles
    for title in app_titles + tk_titles:
        assert not re.search(r"第\s*\d+\s*步", title), title


def test_advanced_ui_uses_password_inputs_and_actions():
    with open(os.path.join(ROOT, "向导界面", "app.js"), "r", encoding="utf-8") as f:
        src = f.read()
    assert 'id="dsInput" type="password"' in src
    assert 'id="yxInput" type="password"' in src
    assert "deepseek_action" in src and "yanxi_action" in src
    assert "window.confirm" in src
    assert "ds.value = data.deepseek" not in src
    assert "yx.value = data.yanxi" not in src
    assert "移除" in src and "已配置" in src


def test_tkinter_advanced_does_not_prefill_plaintext():
    with open(os.path.join(ROOT, "install_wizard.py"), "r", encoding="utf-8") as f:
        src = f.read()
    assert "self.ds_entry.insert(0" not in src
    assert "self.yx_entry.insert(0" not in src
    assert 'show="•"' in src
    assert "def _paint_advanced_status" in src
    assert "def save_advanced_fields" in src


def test_verify_empty_key_does_not_hit_network(server):
    httpd, _backend, token = server
    status, data, _ = request(
        httpd, "POST", "/api/verify", token=token, body={"key": ""})
    assert status == 200
    assert data == {"ok": False, "msg": "还没有填 Key"}


def test_snapshots_and_validation_errors(server):
    httpd, backend, token = server
    backend.console_status = lambda probe=True: backend._console_payload()

    status, data, _ = request(httpd, "GET", "/api/checks", token=token)
    assert status == 200
    assert data["running"] is False
    assert len(data["checks"]) == 6
    assert {c["key"] for c in data["checks"]} == {
        "python", "pip", "pillow", "write", "port", "net"}

    status, data, _ = request(httpd, "GET", "/api/install", token=token)
    assert status == 200
    assert {"running", "done", "pillow_installed"} <= set(data)

    status, data, _ = request(httpd, "GET", "/api/launch", token=token)
    assert status == 200
    assert data["state"] == "idle"

    status, data, _ = request(httpd, "GET", "/api/console/status", token=token)
    assert status == 200
    assert {"status_text", "detail", "relay_ok"} <= set(data)

    status, _obj, _ = request(
        httpd, "POST", "/api/open", token=token, body={"target": "bogus"})
    assert status == 400

    status, _obj, _ = request(httpd, "GET", "/api/mode", token=token)
    assert status == 405


def test_reconfigure_returns_to_wizard(server):
    httpd, _backend, token = server
    status, data, _ = request(
        httpd, "POST", "/api/advanced", token=token,
        body={"deepseek": "x", "yanxi": "y"})
    assert status == 200
    status, data, _ = request(
        httpd, "POST", "/api/reconfigure", token=token, body={})
    assert status == 200
    assert data["entry"] == "wizard"
    assert data["page"] == 0
    assert data["done"] is False
    assert data["deepseek_set"] is True


# ---------------- 启动流程（假 smart_relay，临时目录） ----------------
def test_launch_starts_fake_relay_and_writes_state(server, isolated, monkeypatch):
    httpd, backend, token = server
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    backend.state["port"] = port

    app_dir = isolated / "程序"
    app_dir.mkdir()
    (app_dir / "smart_relay.py").write_text(FAKE_RELAY, encoding="utf-8")
    monkeypatch.setattr(iw, "APP_DIR", str(app_dir))

    status, data, _ = request(
        httpd, "POST", "/api/launch", token=token, body={})
    assert status == 200
    assert data["state"] == "running"
    data = wait_launch(httpd, token)
    try:
        assert data["state"] == "done", data
        assert data["ok"] is True
        assert "启动成功" in data["text"]
        assert (isolated / ".wizard_state.json").is_file()
        saved = json.loads(
            (isolated / ".wizard_state.json").read_text(encoding="utf-8"))
        assert saved["done"] is True
        assert saved["port"] == port
    finally:
        proc = backend.w.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()


def test_launch_without_app_dir_reports_human_error(server):
    httpd, backend, token = server
    backend.state["port"] = 59999
    status, data, _ = request(
        httpd, "POST", "/api/launch", token=token, body={})
    assert status == 200
    data = wait_launch(httpd, token)
    assert data["state"] == "error"
    assert data["error"] == "找不到程序目录，无法启动"
    assert data["text"].startswith("启动失败：\n")


# ---------------- 入口与窗口 ----------------
def test_entry_modes_and_forced_page(isolated, monkeypatch):
    b = ws.WizardBackend(entry_mode="console")
    assert b.state_snapshot()["entry"] == "console"
    assert b.state_snapshot()["page"] == -1
    assert b.state_snapshot()["auto_start"] is True

    b = ws.WizardBackend(entry_mode="wizard")
    assert b.state_snapshot()["entry"] == "wizard"
    assert b.state_snapshot()["page"] == 0

    (isolated / ".wizard_state.json").write_text(
        json.dumps({"done": True, "mode": "full", "port": 8766}),
        encoding="utf-8")
    b = ws.WizardBackend(entry_mode="auto")
    snap = b.state_snapshot()
    assert snap["entry"] == "console"
    assert snap["done"] is True
    assert snap["mode"] == "full"
    assert snap["port"] == 8766

    monkeypatch.setenv("OCS_WIZARD_PAGE", "5")
    b = ws.WizardBackend(entry_mode="auto")
    snap = b.state_snapshot()
    assert snap["entry"] == "wizard"
    assert snap["page"] == 5


def test_edge_command_is_app_window():
    cmd = ws.edge_command(
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "http://127.0.0.1:1234/?token=abc")
    assert cmd[1] == "--app=http://127.0.0.1:1234/?token=abc"
    assert cmd[2] == "--window-size=1000,700"
    assert cmd[0].endswith("msedge.exe")


def test_open_ui_window_prefers_edge_and_falls_back(monkeypatch):
    monkeypatch.setattr(ws.os, "name", "nt")
    calls = []
    monkeypatch.setattr(ws, "find_edge", lambda: r"C:\Edge\msedge.exe")
    proc, how = ws.open_ui_window(
        "http://127.0.0.1:1/", popen=lambda cmd: calls.append(cmd) or object(),
        browser_open=lambda url: False)
    assert how == "edge"
    assert calls and calls[0][1].startswith("--app=")

    opened = []
    monkeypatch.setattr(ws, "find_edge", lambda: None)
    proc, how = ws.open_ui_window(
        "http://127.0.0.1:1/", popen=lambda cmd: object(),
        browser_open=lambda url: opened.append(url) or True)
    assert proc is None
    assert how == "browser"
    assert opened == ["http://127.0.0.1:1/"]
