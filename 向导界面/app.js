/* OCS 小管家 · 本地 Web 安装向导前端（纯原生 JS） */
(function () {
  "use strict";

  var STEPS = ["欢迎", "自检", "依赖", "模式", "拿 Key", "填写", "高级", "确认", "启动", "完成"];
  var TOKEN = new URLSearchParams(window.location.search).get("token") || "";

  var viewEl = document.getElementById("view");
  var stepperEl = document.getElementById("stepper");
  var footerEl = document.getElementById("footer");
  var toastEl = document.getElementById("toast");
  var fatalEl = document.getElementById("fatal");
  var fatalTextEl = document.getElementById("fatalText");
  var viewNameEl = document.getElementById("viewName");

  var app = null;
  var page = -1;              // -1 = 控制台
  var viewMode = "wizard";
  var epoch = 0;
  var closing = false;
  var sessionKey = "";
  var consoleBusy = false;
  var lastConsole = null;
  var launchAutoEntered = false;
  var launchPollErrors = 0;
  var initTries = 0;

  var checkTimer = null;
  var installTimer = null;
  var launchTimer = null;
  var introTimer = null;
  var consoleTimer = null;
  var toastTimer = null;

  function $(selector, root) {
    return (root || document).querySelector(selector);
  }

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }

  // 与 install_wizard.mask_secret 同一规则：首 6 + **** + 末 4；不足 12 位只回 ****。
  function maskSecret(value) {
    var text = String(value == null ? "" : value).trim();
    if (!text) return "";
    if (text.length < 12) return "****";
    return text.slice(0, 6) + "****" + text.slice(-4);
  }

  function pageHead(title, sub, action) {
    return '<div class="page-head' + (action ? ' with-action' : '') + '">' +
      '<div class="page-head-text"><h1>' + esc(title) + '</h1><p>' + esc(sub) + '</p></div>' +
      (action ? '<div class="page-head-action">' + action + '</div>' : '') + '</div>';
  }

  function setView(html) {
    viewEl.innerHTML = html;
    viewEl.scrollTop = 0;
    try {
      viewEl.focus({ preventScroll: true });
    } catch (err) {
      viewEl.focus();
    }
  }

  function setFooter(opts) {
    var o = opts || {};
    var parts = ['<div class="footer-hint">' + esc(o.hint || "") + '</div>', '<div class="footer-actions">'];
    if (o.back) {
      parts.push('<button class="btn secondary" id="btnBack" type="button">上一步</button>');
    }
    if (o.next) {
      parts.push('<button class="btn ' + (o.nextClass || "primary") + '" id="btnNext" type="button"' +
        (o.nextDisabled ? " disabled" : "") + '>' + esc(o.next) + "</button>");
    }
    parts.push("</div>");
    footerEl.innerHTML = parts.join("");
    if (o.back) {
      $("#btnBack", footerEl).addEventListener("click", o.onBack || function () {
        goPage(prevPage(page));
      });
    }
    if (o.next) {
      $("#btnNext", footerEl).addEventListener("click", o.onNext || function () {});
    }
  }

  function renderStepper(current) {
    if (viewMode === "console") {
      stepperEl.innerHTML = "";
      stepperEl.hidden = true;
      return;
    }
    stepperEl.hidden = false;
    stepperEl.innerHTML = STEPS.map(function (label, i) {
      var cls = "step";
      var currentStep = i === current;
      if (i < current) {
        cls += " done";
      } else if (currentStep) {
        cls += " current";
      }
      var node = i < current ? "✓" : String(i + 1);
      return '<div class="' + cls + '"' + (currentStep ? ' aria-current="step"' : "") + '>' +
        '<div class="node-row"><span class="node">' + node + '</span><span class="line"></span></div>' +
        '<span class="step-label">' + esc(label) + "</span></div>";
    }).join("");
  }

  function clearPollers() {
    window.clearTimeout(checkTimer);
    window.clearTimeout(installTimer);
    window.clearTimeout(launchTimer);
    window.clearTimeout(introTimer);
    window.clearTimeout(consoleTimer);
    checkTimer = null;
    installTimer = null;
    launchTimer = null;
    introTimer = null;
    consoleTimer = null;
  }

  function showToast(message) {
    if (!message) return;
    toastEl.textContent = message;
    toastEl.hidden = false;
    toastEl.classList.remove("show");
    void toastEl.offsetWidth;
    toastEl.classList.add("show");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(function () {
      toastEl.classList.remove("show");
      toastEl.hidden = true;
    }, 4200);
  }

  function showFatal(message) {
    closing = true;
    clearPollers();
    if (fatalTextEl) fatalTextEl.textContent = message;
    if (fatalEl) fatalEl.hidden = false;
  }

  function fail(err, silent) {
    if (closing) return;
    if (err && err.status === 401) {
      showFatal("访问令牌无效或已过期。请关闭这个窗口，重新双击「安装向导」入口。");
      return;
    }
    if (silent) return;
    showToast((err && err.message) || "操作没有完成，请再试一次。");
  }

  async function api(path, options) {
    var opts = options || {};
    var method = opts.method || "GET";
    var headers = { "X-Wizard-Token": TOKEN };
    var body;
    if (opts.body !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(opts.body);
    }
    var res;
    try {
      res = await fetch(path, { method: method, headers: headers, body: body, cache: "no-store" });
    } catch (err) {
      throw new Error("向导服务已断开，请关闭这个窗口后重新双击「安装向导」。");
    }
    var data = null;
    try {
      data = await res.json();
    } catch (err) {
      data = null;
    }
    if (res.status === 401) {
      var authErr = new Error((data && data.error) || "访问令牌无效");
      authErr.status = 401;
      throw authErr;
    }
    if (!res.ok) {
      var httpErr = new Error((data && data.error) || ("请求失败（HTTP " + res.status + "）"));
      httpErr.status = res.status;
      throw httpErr;
    }
    return data;
  }

  function prevPage(index) {
    var map = { 1: 0, 2: 1, 3: 2, 4: 3, 5: 4, 6: (app && app.mode === "full") ? 5 : 3, 7: 6, 8: 7, 9: 7 };
    return Object.prototype.hasOwnProperty.call(map, index) ? map[index] : 0;
  }

  function goPage(index) {
    if (closing) return;
    clearPollers();
    epoch += 1;
    viewMode = "wizard";
    page = index;
    launchAutoEntered = false;
    launchPollErrors = 0;
    renderStepper(index);
    if (viewNameEl) viewNameEl.textContent = "安装向导";
    document.title = "OCS 小管家 · 安装向导";
    var builders = [buildWelcome, buildChecks, buildDependencies, buildMode,
      buildKeyGuide, buildKey, buildAdvanced, buildConfirm, buildLaunch, buildDone];
    (builders[index] || builders[0])();
  }

  function setStatus(el, text, cls) {
    if (!el) return;
    el.textContent = text || "";
    el.className = "status-line" + (cls ? " " + cls : "");
  }

  function openExternal(target) {
    return api("/api/open", { method: "POST", body: { target: target } }).then(function (res) {
      if (res && res.ok === false) {
        showToast("没能自动打开浏览器，请手动访问：" + (res.url || ""));
      }
    }).catch(function (err) {
      fail(err);
    });
  }

  /* ================= 第 0 页：欢迎 ================= */
  function buildWelcome() {
    var localLines = ["不联网、不花钱", "只用本机规则、计算引擎和题库", "覆盖不到的题会返回空"];
    var fullLines = ["需要一个智谱 API Key（免费）", "双模型作答 + 一致性仲裁", "覆盖面明显更大"];
    function modeCard(title, dotCls, lines) {
      return '<div class="mode-card static"><div class="mode-head"><span class="dot ' + dotCls + '"></span><h2>' +
        esc(title) + '</h2></div><ul class="ticks ' + (dotCls === "green" ? "green" : "") + '">' +
        lines.map(function (line) { return "<li>" + esc(line) + "</li>"; }).join("") + "</ul></div>";
    }
    setView('<div class="page">' +
      pageHead("欢迎使用 OCS 小管家",
        "一个跑在你自己电脑上的本地答题服务。安装过程大约 5 分钟，中途需要几步人工操作（装 Python、申请免费 Key），我会一步一步带你走。") +
      '<div class="card"><p class="lead">两种运行模式，先了解差别，后面会让你选：</p>' +
      '<div class="modes">' + modeCard("本地模式", "green", localLines) + modeCard("联网增强", "cyan", fullLines) + "</div></div>" +
      '<div class="note"><span class="note-icon">i</span><div>提示：两种模式随时可以改，先用本地模式跑起来也完全没问题。</div></div>' +
      "</div>");
    setFooter({ back: false, next: "开始 →", hint: "全程不需要命令行基础", onNext: function () { goPage(1); } });
  }

  /* ================= 第 1 页：环境自检 ================= */
  function buildChecks() {
    var my = epoch;
    setView('<div class="page">' +
      pageHead("环境自检",
        "下面几项是运行的必要条件。绿色的可以直接下一步；红色会告诉你缺什么、怎么补。",
        '<button class="btn text sm" id="btnRecheck" type="button">重新检测</button>') +
      '<div class="card"><div class="check-list" id="checkList"></div></div></div>');
    setFooter({ back: true, next: "下一步 →", hint: "", onNext: function () { goPage(2); } });
    $("#btnRecheck").addEventListener("click", function () { startChecks(my); });
    startChecks(my);
  }

  async function startChecks(my) {
    var btn = document.getElementById("btnRecheck");
    if (btn) btn.disabled = true;
    try {
      var data = await api("/api/checks", { method: "POST", body: {} });
      if (my !== epoch) return;
      applyChecks(data);
      scheduleChecks(my);
    } catch (err) {
      if (my !== epoch) return;
      fail(err);
      var again = document.getElementById("btnRecheck");
      if (again) again.disabled = false;
    }
  }

  function applyChecks(data) {
    var list = document.getElementById("checkList");
    if (!list) return;
    var checks = (data && data.checks) || [];
    var running = !!(data && data.running);
    list.innerHTML = checks.map(function (c) {
      var cls = "";
      var icon = "○";
      if (c.ok === true) {
        cls = "ok";
        icon = "✓";
      } else if (c.ok === false) {
        cls = "fail";
        icon = "✗";
      } else if (running) {
        cls = "pending";
        icon = "";
      }
      var statusCls = c.ok === true ? "ok" : (c.ok === false ? "fail" : "");
      var desc = c.detail || c.desc || "";
      var status = c.status || (running ? "检测中…" : "未检测");
      return '<div class="check-row"><span class="check-icon ' + cls + '" aria-hidden="true">' + icon + "</span>" +
        '<div class="check-main"><div class="check-name">' + esc(c.name) + "</div>" +
        '<div class="check-desc">' + esc(desc) + "</div></div>" +
        '<div class="check-status ' + statusCls + '">' + esc(status) + "</div></div>";
    }).join("");
  }

  function scheduleChecks(my) {
    window.clearTimeout(checkTimer);
    checkTimer = window.setTimeout(async function () {
      if (my !== epoch) return;
      var data;
      try {
        data = await api("/api/checks");
      } catch (err) {
        if (my !== epoch) return;
        if (err && err.status === 401) {
          fail(err);
          return;
        }
        scheduleChecks(my);
        return;
      }
      if (my !== epoch) return;
      applyChecks(data);
      if (data && data.running) {
        scheduleChecks(my);
      } else {
        var btn = document.getElementById("btnRecheck");
        if (btn) btn.disabled = false;
      }
    }, 300);
  }

  /* ================= 第 2 页：依赖 ================= */
  function buildDependencies() {
    var my = epoch;
    var installed = !!(app && app.pillow_installed);
    var statusText = installed ? "Pillow：已安装 ✓" : "Pillow：尚未安装";
    var statusCls = installed ? "green" : "yellow";
    var btnText = installed ? "重新安装" : "安装 Pillow";
    setView('<div class="page">' +
      pageHead("安装可选依赖",
        "只有 Pillow（图片公式还原）需要额外安装。不装也能正常答题，只是图片题会退回普通流程。") +
      '<div class="card"><div class="dep-row"><div class="dep-info"><h2 class="dep-status ' + statusCls + '" id="depStatus">' +
      esc(statusText) + '</h2><p class="muted">安装源使用国内镜像，通常十几秒完成。</p></div>' +
      '<button class="btn primary" id="btnInstall" type="button">' + esc(btnText) + "</button></div>" +
      '<div class="log-box empty" id="installLog">等待操作…</div></div></div>');
    setFooter({ back: true, next: "下一步 →", hint: "不装也能继续", onNext: function () { goPage(3); } });
    $("#btnInstall").addEventListener("click", function () { startInstall(my); });
    refreshInstall(my);
  }

  async function refreshInstall(my) {
    try {
      var st = await api("/api/install");
      if (my !== epoch) return;
      app.install = st;
      app.pillow_installed = !!st.pillow_installed;
      applyInstall(st);
      if (st.running) scheduleInstallPoll(my, 200);
    } catch (err) {
      if (my !== epoch) return;
      if (err && err.status === 401) {
        fail(err);
        return;
      }
      fail(err, true);
    }
  }

  function applyInstall(st) {
    var status = document.getElementById("depStatus");
    var logEl = document.getElementById("installLog");
    var btn = document.getElementById("btnInstall");
    if (!status || !logEl || !btn) return;
    var installed = !!st.pillow_installed;
    var text;
    var cls;
    if (st.done && !st.ok) {
      text = "Pillow：安装失败，可跳过";
      cls = "red";
    } else if (installed) {
      text = "Pillow：已安装 ✓";
      cls = "green";
    } else {
      text = "Pillow：尚未安装";
      cls = "yellow";
    }
    status.textContent = text;
    status.className = "dep-status " + cls;
    var lines = st.log || [];
    logEl.textContent = lines.length ? (lines.join("\n") + "\n") : "等待操作…";
    logEl.classList.toggle("empty", lines.length === 0);
    logEl.scrollTop = logEl.scrollHeight;
    btn.disabled = !!st.running;
    btn.textContent = st.running ? "安装中…" : ((installed || st.done) ? "重新安装" : "安装 Pillow");
  }

  async function startInstall(my) {
    var btn = document.getElementById("btnInstall");
    if (btn) btn.disabled = true;
    try {
      var st = await api("/api/install", { method: "POST", body: {} });
      if (my !== epoch) return;
      app.install = st;
      app.pillow_installed = !!st.pillow_installed;
      applyInstall(st);
      scheduleInstallPoll(my, 150);
    } catch (err) {
      if (my !== epoch) return;
      fail(err);
      var again = document.getElementById("btnInstall");
      if (again) again.disabled = false;
    }
  }

  function scheduleInstallPoll(my, delay) {
    window.clearTimeout(installTimer);
    installTimer = window.setTimeout(async function () {
      if (my !== epoch) return;
      var st;
      try {
        st = await api("/api/install");
      } catch (err) {
        if (my !== epoch) return;
        if (err && err.status === 401) {
          fail(err);
          return;
        }
        scheduleInstallPoll(my, 800);
        return;
      }
      if (my !== epoch) return;
      app.install = st;
      app.pillow_installed = !!st.pillow_installed;
      applyInstall(st);
      if (st.running) scheduleInstallPoll(my, 250);
    }, delay);
  }

  /* ================= 第 3 页：运行模式 ================= */
  function buildMode() {
    var localLines = ["不联网，全程零成本", "本地规则 + 计算引擎 + 指纹题库", "覆盖不到时返回空串，不瞎猜"];
    var fullLines = ["需要智谱 API Key（有免费模型）", "两个模型分别作答，不一致时仲裁", "覆盖面最大，适合正式答题"];
    function modeCard(key, title, dotCls, lines, badge) {
      var badgeHtml = badge
        ? '<span class="mode-badge" aria-hidden="false">' + esc(badge) + "</span>"
        : "";
      return '<div class="mode-card' + (key === "full" ? " recommended" : "") +
        '" role="radio" tabindex="0" aria-checked="false" data-mode="' + key + '">' +
        '<div class="mode-head"><span class="dot ' + dotCls + '"></span><h2>' +
        esc(title) + "</h2>" + badgeHtml + "</div>" +
        '<ul class="ticks ' + (dotCls === "green" ? "green" : "") + '">' +
        lines.map(function (line) { return "<li>" + esc(line) + "</li>"; }).join("") + "</ul></div>";
    }
    setView('<div class="page">' +
      pageHead("选择运行模式",
        "强烈推荐联网增强（需要智谱 Key，有免费模型）；两种模式随时可以改，之后在控制台也能切换。") +
      '<div class="modes" role="radiogroup" aria-label="运行模式">' +
      modeCard("full", "联网增强", "cyan", fullLines, "强烈推荐") +
      modeCard("local", "本地模式", "green", localLines) + "</div></div>");
    setFooter({
      back: true, next: "下一步 →", hint: "",
      onNext: function () { goPage((app && app.mode === "full") ? 4 : 6); }
    });
    Array.prototype.forEach.call(document.querySelectorAll(".mode-card[data-mode]"), function (card) {
      card.addEventListener("click", function () { chooseMode(card.getAttribute("data-mode")); });
      card.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          chooseMode(card.getAttribute("data-mode"));
        }
      });
    });
    paintMode(app.mode);
  }

  function paintMode(key) {
    Array.prototype.forEach.call(document.querySelectorAll(".mode-card[data-mode]"), function (card) {
      var selected = card.getAttribute("data-mode") === key;
      card.classList.toggle("selected", selected);
      card.setAttribute("aria-checked", selected ? "true" : "false");
    });
  }

  async function chooseMode(key) {
    if (closing || !key || !app || key === app.mode) return;
    var my = epoch;
    var previous = app.mode;
    app.mode = key;
    paintMode(key);
    try {
      var st = await api("/api/mode", { method: "POST", body: { mode: key } });
      if (my !== epoch || page !== 3) return;
      app = st;
      paintMode(app.mode);
    } catch (err) {
      if (my !== epoch || page !== 3) return;
      app.mode = previous;
      paintMode(previous);
      fail(err);
    }
  }

  /* ================= 第 4 页：拿 Key 教程 ================= */
  function buildKeyGuide() {
    var steps = [
      ["1", "打开智谱开放平台", "点下面的按钮，浏览器会打开 open.bigmodel.cn"],
      ["2", "注册并实名认证", "用手机号注册，按提示完成实名（个人认证即可）"],
      ["3", "进入「API Keys」页面", "左侧菜单里找到 API Keys，点「新建」"],
      ["4", "复制这一串 Key", "形如 xxxxxxxx.yyyyyyyy，只复制这一串，前后不要带空格"]
    ];
    setView('<div class="page">' +
      pageHead("申请一个免费的 Key",
        "这一步只能你本人操作（需要手机号注册），我替不了。跟着下面做，大约 3 分钟。") +
      '<div class="card"><ol class="guide">' +
      steps.map(function (step) {
        return '<li><span class="guide-num">' + step[0] + '</span><div class="guide-main">' +
          '<div class="guide-title">' + esc(step[1]) + "</div>" +
          '<div class="guide-desc">' + esc(step[2]) + "</div></div></li>";
      }).join("") +
      '</ol><div class="actions"><button class="btn primary sm" id="btnOpenRegister" type="button">打开注册页面 ↗</button></div></div>' +
      '<div class="note warn"><span class="note-icon">!</span><div>' +
      esc("Key 相当于你的账号密码，不要发到群里、不要截图外传。它只保存在你本机的 zhipu_key.txt 里，不会上传到任何地方。") +
      "</div></div></div>");
    setFooter({ back: true, next: "我已经拿到了 →", hint: "", onNext: function () { goPage(5); } });
    $("#btnOpenRegister").addEventListener("click", function () { openExternal("register"); });
  }

  /* ================= 第 5 页：填 Key ================= */
  function buildKey() {
    setView('<div class="page">' +
      pageHead("填入 Key",
        "把刚才复制的 Key 粘贴进来，点「验证」确认真能用。验证只是发一个极小的测试请求。") +
      '<div class="card"><div class="field"><label for="keyInput">智谱 API Key</label>' +
      '<input class="input" id="keyInput" type="text" autocomplete="off" spellcheck="false" placeholder="形如 xxxxxxxx.yyyyyyyy">' +
      '</div><div class="actions"><button class="btn primary sm" id="btnVerify" type="button">验证</button>' +
      '<button class="btn secondary sm" id="btnPaste" type="button">从剪贴板粘贴</button></div>' +
      '<div class="status-line" id="verifyStatus"></div></div></div>');
    setFooter({ back: true, next: "下一步 →", hint: "", onNext: function () { goPage(6); } });
    var input = $("#keyInput");
    input.value = sessionKey;
    input.addEventListener("input", function () { sessionKey = input.value; });
    $("#btnVerify").addEventListener("click", function () { doVerify(); });
    $("#btnPaste").addEventListener("click", function () { doPaste(); });
  }

  async function doVerify() {
    var my = epoch;
    var input = document.getElementById("keyInput");
    var status = document.getElementById("verifyStatus");
    var btn = document.getElementById("btnVerify");
    if (!input || !status) return;
    var key = input.value.trim();
    if (!key) {
      setStatus(status, "还没有填 Key", "fail");
      return;
    }
    sessionKey = key;
    if (btn) {
      btn.disabled = true;
      btn.textContent = "验证中…";
    }
    setStatus(status, "正在向智谱发一个测试请求…", "");
    try {
      var res = await api("/api/verify", { method: "POST", body: { key: key } });
      if (my !== epoch) return;
      setStatus(status, res.msg || "", res.ok ? "ok" : "fail");
    } catch (err) {
      if (my !== epoch) return;
      if (err && err.status === 401) {
        fail(err);
        return;
      }
      setStatus(status, (err && err.message) || "验证失败，请稍后再试。", "fail");
    } finally {
      if (my === epoch) {
        var again = document.getElementById("btnVerify");
        if (again) {
          again.disabled = false;
          again.textContent = "验证";
        }
      }
    }
  }

  async function doPaste() {
    var input = document.getElementById("keyInput");
    var status = document.getElementById("verifyStatus");
    if (!input || !status) return;
    try {
      if (!navigator.clipboard || !navigator.clipboard.readText) {
        throw new Error("clipboard unavailable");
      }
      var text = ((await navigator.clipboard.readText()) || "").trim();
      if (!text) {
        setStatus(status, "剪贴板里没有文字", "fail");
        return;
      }
      input.value = text;
      sessionKey = text;
      setStatus(status, "已从剪贴板粘贴", "");
    } catch (err) {
      setStatus(status, "无法读取剪贴板，请直接按 Ctrl+V 粘贴", "fail");
    }
  }

  /* ================= 第 6 页：高级可选项 ================= */
  function paintSecret(kind, data) {
    var ds = kind === "ds";
    var configured = ds ? !!data.deepseek_set : !!data.yanxi_set;
    var mask = ds ? (data.deepseek_mask || "") : (data.yanxi_mask || "");
    var badge = document.getElementById(ds ? "dsState" : "yxState");
    var input = document.getElementById(ds ? "dsInput" : "yxInput");
    var remove = document.getElementById(ds ? "dsRemove" : "yxRemove");
    var hint = document.getElementById(ds ? "dsHint" : "yxHint");
    if (!badge || !input || !remove || !hint) return;
    if (configured) {
      badge.textContent = "已配置";
      badge.className = "secret-badge on";
      input.placeholder = "已配置（" + (mask || "****") + "），留空保持不变，输入新值则覆盖";
      hint.textContent = ds
        ? "注册平台：platform.deepseek.com，留空 = 保持现有配置不变；要关闭保险请点「移除」。"
        : "注册平台：tk.enncy.cn，留空 = 保持现有配置不变；要关闭仲裁请点「移除」。";
      remove.disabled = false;
    } else {
      badge.textContent = "未配置";
      badge.className = "secret-badge";
      input.placeholder = "留空则跳过";
      hint.textContent = ds
        ? "注册平台：platform.deepseek.com，留空则该保险自动关闭。"
        : "注册平台：tk.enncy.cn，留空则仲裁自动跳过。";
      remove.disabled = true;
    }
  }

  function bindAdvancedRemove(kind, my) {
    var ds = kind === "ds";
    var btn = document.getElementById(ds ? "dsRemove" : "yxRemove");
    if (!btn) return;
    btn.addEventListener("click", async function () {
      var name = ds ? "DeepSeek API Key" : "言溪 Token";
      var effect = ds ? "最后保险会关闭" : "仲裁会自动跳过";
      if (!window.confirm("确定要移除 " + name + " 吗？\n移除后" + effect + "。")) return;
      btn.disabled = true;
      try {
        var body = {};
        body[ds ? "deepseek_action" : "yanxi_action"] = "clear";
        var data = await api("/api/advanced", { method: "POST", body: body });
        if (my !== epoch) return;
        var input = document.getElementById(ds ? "dsInput" : "yxInput");
        if (input) input.value = "";
        paintSecret(kind, data);
        if (app) {
          if (ds) {
            app.deepseek_set = !!data.deepseek_set;
            app.deepseek_mask = data.deepseek_mask || "";
          } else {
            app.yanxi_set = !!data.yanxi_set;
            app.yanxi_mask = data.yanxi_mask || "";
          }
        }
        showToast(name + " 已移除");
      } catch (err) {
        if (my !== epoch) return;
        var state = document.getElementById(ds ? "dsState" : "yxState");
        if (state) {
          state.textContent = "移除失败";
          state.className = "secret-badge fail";
        }
        btn.disabled = false;
        showToast((err && err.message) || "移除失败，请重试");
      }
    });
  }

  function buildAdvanced() {
    var my = epoch;
    setView('<div class="page">' +
      pageHead("高级可选项（都可以跳过）",
        "下面两个都是可选增强，不填也能正常使用。留空直接点「下一步」即可，以后想加随时在控制台重新配置。") +
      '<div class="card"><div class="field"><div class="field-head">' +
      '<label for="dsInput">DeepSeek API Key（可选 · 最后保险，flash 模型很便宜）</label>' +
      '<span class="secret-badge" id="dsState">正在读取…</span></div>' +
      '<div class="secret-row"><input class="input" id="dsInput" type="password" autocomplete="new-password" spellcheck="false" placeholder="留空则跳过" disabled>' +
      '<button class="btn secondary sm" id="dsRemove" type="button" disabled>移除</button></div>' +
      '<p class="muted field-note" id="dsHint">注册平台：platform.deepseek.com，留空则该保险自动关闭。</p></div></div>' +
      '<div class="card"><div class="field"><div class="field-head">' +
      '<label for="yxInput">言溪 enncy Token（可选 · 分歧仲裁，付费）</label>' +
      '<span class="secret-badge" id="yxState">正在读取…</span></div>' +
      '<div class="secret-row"><input class="input" id="yxInput" type="password" autocomplete="new-password" spellcheck="false" placeholder="留空则跳过" disabled>' +
      '<button class="btn secondary sm" id="yxRemove" type="button" disabled>移除</button></div>' +
      '<p class="muted field-note" id="yxHint">注册平台：tk.enncy.cn，留空则仲裁自动跳过。</p></div></div></div>');
    setFooter({
      back: true, next: "下一步 →", hint: "已配置项留空 = 保持不变",
      onNext: function () { saveAdvanced(my); }
    });
    bindAdvancedRemove("ds", my);
    bindAdvancedRemove("yx", my);
    var ds = document.getElementById("dsInput");
    var yx = document.getElementById("yxInput");
    (async function () {
      try {
        var data = await api("/api/advanced");
        if (my !== epoch) return;
        paintSecret("ds", data);
        paintSecret("yx", data);
        if (app) {
          app.deepseek_set = !!data.deepseek_set;
          app.deepseek_mask = data.deepseek_mask || "";
          app.yanxi_set = !!data.yanxi_set;
          app.yanxi_mask = data.yanxi_mask || "";
        }
      } catch (err) {
        if (my === epoch) fail(err, true);
      } finally {
        if (my === epoch) {
          ds.disabled = false;
          yx.disabled = false;
        }
      }
    })();
  }

  async function saveAdvanced(my) {
    var btn = document.getElementById("btnNext");
    var ds = document.getElementById("dsInput");
    var yx = document.getElementById("yxInput");
    var dsText = ds ? ds.value.trim() : "";
    var yxText = yx ? yx.value.trim() : "";
    if (btn) btn.disabled = true;
    try {
      var data = await api("/api/advanced", {
        method: "POST",
        body: {
          deepseek: dsText,
          yanxi: yxText,
          deepseek_action: dsText ? "set" : "keep",
          yanxi_action: yxText ? "set" : "keep"
        }
      });
      if (my !== epoch) return;
      if (app) {
        app.deepseek_set = !!data.deepseek_set;
        app.deepseek_mask = data.deepseek_mask || "";
        app.yanxi_set = !!data.yanxi_set;
        app.yanxi_mask = data.yanxi_mask || "";
      }
      goPage(7);
    } catch (err) {
      if (my !== epoch) return;
      fail(err);
      var again = document.getElementById("btnNext");
      if (again) again.disabled = false;
    }
  }

  /* ================= 第 7 页：确认配置 ================= */
  function buildConfirm() {
    var my = epoch;
    setView('<div class="page">' +
      pageHead("确认配置", "下面这些就是即将写入的内容，看一眼没问题就继续。") +
      '<div class="card"><div class="kv" id="confirmBody"></div><div id="confirmNote"></div></div></div>');
    setFooter({ back: true, next: "开始启动 →", hint: "", onNext: function () { goPage(8); } });
    paintConfirm();
    api("/api/state").then(function (st) {
      if (my !== epoch) return;
      app = st;
      paintConfirm();
    }).catch(function (err) {
      if (my === epoch) fail(err, true);
    });
  }

  function paintConfirm() {
    var body = document.getElementById("confirmBody");
    if (!body || !app) return;
    var keyText = app.mode === "full" ? (app.key_path || "zhipu_key.txt") : "（本地模式不写 Key）";
    var items = [
      ["运行模式", app.mode === "full" ? "联网增强" : "本地模式"],
      ["智谱 Key", keyText],
      ["DeepSeek", app.deepseek_set ? "已配置" : "未配置（跳过）"],
      ["言溪仲裁", app.yanxi_set ? "已配置" : "未配置（跳过）"],
      ["免费题库", app.tiku_available ? "Windows 启用（tikuAdapter）" : "本平台不支持"],
      ["服务端口", String(app.port)],
      ["程序目录", app.app_dir || "未找到！"]
    ];
    body.innerHTML = items.map(function (item) {
      var bad = item[0] === "程序目录" && app.app_dir_missing;
      return '<div class="kv-row"><div class="kv-key">' + esc(item[0]) + "</div>" +
        '<div class="kv-val' + (bad ? " bad" : "") + '">' + esc(item[1]) + "</div></div>";
    }).join("");
    var note = document.getElementById("confirmNote");
    if (note) {
      note.innerHTML = app.app_dir_missing
        ? '<div class="note red"><span class="note-icon">!</span><div>程序目录没找到：请确认压缩包结构完整（应有「程序」或「src」文件夹）。</div></div>'
        : "";
    }
  }

  /* ================= 第 8 页：启动服务 ================= */
  function buildLaunch() {
    var my = epoch;
    launchAutoEntered = false;
    launchPollErrors = 0;
    setView('<div class="page">' +
      pageHead("启动服务",
        "正在拉起本地服务，通常 2–5 秒。如果失败，下面会给出原因。") +
      '<div class="card launch-card"><div class="launch-status muted" id="launchStatus">准备中…</div>' +
      '<div class="launch-bar" id="launchBar"><span></span></div></div></div>');
    setFooter({ back: false, next: null, hint: "" });
    introTimer = window.setTimeout(function () {
      if (my === epoch && page === 8) startLaunch();
    }, 300);
  }

  async function startLaunch() {
    if (closing || page !== 8) return;
    var my = epoch;
    launchPollErrors = 0;
    var retry = document.getElementById("btnNext");
    if (retry) {
      retry.disabled = true;
      retry.textContent = "重试中…";
    }
    try {
      var st = await api("/api/launch", { method: "POST", body: {} });
      if (my !== epoch || page !== 8) return;
      app.launch = st;
      applyLaunch(st);
      if (st.state === "running" || st.state === "idle") {
        scheduleLaunchPoll(my, 180);
      } else if (st.state === "error") {
        setLaunchFailure(st.text || st.error || "启动失败");
      } else if (st.state === "done") {
        handleLaunchDone(st, my);
      }
    } catch (err) {
      if (my !== epoch || page !== 8) return;
      if (err && err.status === 401) {
        fail(err);
        return;
      }
      setLaunchFailure((err && err.message) || "启动失败，请重试。");
    }
  }

  function applyLaunch(st) {
    var el = document.getElementById("launchStatus");
    if (!el) return;
    el.textContent = st.text || "准备中…";
    var cls = "muted";
    if (st.state === "done") {
      cls = "ok";
    } else if (st.state === "error") {
      cls = "fail";
    } else if ((st.text || "").indexOf("正在启动") === 0) {
      cls = "cyan";
    }
    el.className = "launch-status " + cls;
    var bar = document.getElementById("launchBar");
    if (bar) bar.hidden = st.state !== "running";
  }

  function scheduleLaunchPoll(my, delay) {
    window.clearTimeout(launchTimer);
    launchTimer = window.setTimeout(async function () {
      if (closing || my !== epoch || page !== 8) return;
      var st;
      try {
        st = await api("/api/launch");
      } catch (err) {
        if (closing || my !== epoch || page !== 8) return;
        if (err && err.status === 401) {
          fail(err);
          return;
        }
        launchPollErrors += 1;
        if (launchPollErrors > 5) {
          setLaunchFailure("无法读取启动进度，请确认本地向导服务是否仍在运行。");
        } else {
          scheduleLaunchPoll(my, 600);
        }
        return;
      }
      if (closing || my !== epoch || page !== 8) return;
      launchPollErrors = 0;
      app.launch = st;
      applyLaunch(st);
      if (st.state === "running" || st.state === "idle") {
        scheduleLaunchPoll(my, 200);
      } else if (st.state === "error") {
        setLaunchFailure(st.text || st.error || "启动失败");
      } else if (st.state === "done") {
        handleLaunchDone(st, my);
      }
    }, delay);
  }

  function handleLaunchDone(st, my) {
    if (launchAutoEntered) return;
    launchAutoEntered = true;
    var delay = st.already_running ? 600 : 500;
    window.setTimeout(function () {
      if (my === epoch && page === 8) goPage(9);
    }, delay);
  }

  function setLaunchFailure(message) {
    var el = document.getElementById("launchStatus");
    if (!el) return;
    var text = String(message || "启动失败，请重试。");
    el.textContent = text.indexOf("启动失败") === 0 ? text : ("启动失败：\n" + text);
    el.className = "launch-status fail";
    var bar = document.getElementById("launchBar");
    if (bar) bar.hidden = true;
    if (text.indexOf("找不到程序目录") >= 0) {
      setFooter({ back: true, next: null, hint: "", onBack: function () { goPage(7); } });
      return;
    }
    var hint = text.indexOf("写入 Key 失败") === 0 ? "" : "日志已保存在 向导启动日志.txt";
    setFooter({
      back: true, next: "重试", hint: hint,
      onBack: function () { goPage(7); },
      onNext: function () { startLaunch(); }
    });
  }

  /* ================= 第 9 页：完成 ================= */
  function buildDone() {
    var port = (app && app.port) || 8765;
    var panelPort = (app && app.panel_port) || 8770;
    var panelUrl = (app && app.panel_url) || ("http://127.0.0.1:" + panelPort + "/");
    setView('<div class="page">' +
      pageHead("安装完成",
        "服务已经在后台运行。关掉这个窗口不会影响它。下次双击「启动小管家」直接进控制台，想改配置就双击「安装向导」。") +
      '<div class="card"><div class="url">http://127.0.0.1:' + port + "</div>" +
      '<p class="muted">把这个地址告诉你的答题插件/前端即可。网页控制台是独立进程，单独占 ' + panelPort + " 端口，按钮会自己拉起。</p>" +
      '<div class="panel-url-line">' + esc(panelUrl) + "</div>" +
      '<div class="actions"><button class="btn primary sm" id="btnOpenPanel" type="button">打开控制台</button>' +
      '<button class="btn secondary sm" id="btnOpen3d" type="button">打开 3D 沙盘</button></div></div>' +
      '<div class="card"><p class="muted">接下来：在 OCS 网课助手的设置里，把接口地址填成上面的地址，即可开始使用。遇到问题可以看包内的 README.md。</p></div>' +
      "</div>");
    setFooter({ back: false, next: "关闭窗口", hint: "服务会继续在后台运行", onNext: closeWindow });
    $("#btnOpenPanel").addEventListener("click", openPanelFromDone);
    $("#btnOpen3d").addEventListener("click", function () { openExternal("3d"); });
  }

  async function openPanelFromDone() {
    var my = epoch;
    var btn = document.getElementById("btnOpenPanel");
    if (btn) btn.disabled = true;
    try {
      var res = await api("/api/console/open", { method: "POST", body: {} });
      if (my !== epoch || page !== 9) return;
      if (res && res.ok === false) {
        showToast("网页控制台启动失败：" + (res.error || "8770 没能起来"));
      }
    } catch (err) {
      if (my === epoch && page === 9) fail(err);
    } finally {
      if (my === epoch && page === 9) {
        var again = document.getElementById("btnOpenPanel");
        if (again) again.disabled = false;
      }
    }
  }

  /* ================= 控制台 ================= */
  function showConsole(initial) {
    if (closing) return;
    clearPollers();
    epoch += 1;
    viewMode = "console";
    page = -1;
    consoleBusy = false;
    lastConsole = null;
    renderStepper(-1);
    if (viewNameEl) viewNameEl.textContent = "控制台";
    document.title = "OCS 小管家 · 控制台";
    setView('<div class="page">' +
      pageHead("控制台", "小管家已经安装过。这里可以看运行状态、启动或停止服务。") +
      '<div class="card"><div class="console-status" id="consoleStatus">检查中…</div>' +
      '<div class="console-detail" id="consoleDetail"></div>' +
      '<div class="actions console-actions"><button class="btn primary sm" id="btnConsoleStart" type="button">启动服务</button>' +
      '<button class="btn danger sm" id="btnConsoleStop" type="button">停止服务</button>' +
      '<button class="btn secondary sm" id="btnConsoleOpen" type="button">打开控制台</button>' +
      '<button class="btn text sm" id="btnConsoleReconfig" type="button">重新配置</button></div></div>' +
      '<div class="card"><p class="muted">重新配置会重新走一遍向导，已填的 Key 不会丢；模式、端口可以改。</p></div>' +
      "</div>");
    setFooter({ back: false, next: "关闭窗口", hint: "服务在后台，关闭窗口不影响", onNext: closeWindow });
    $("#btnConsoleStart").addEventListener("click", consoleStartClick);
    $("#btnConsoleStop").addEventListener("click", consoleStopClick);
    $("#btnConsoleOpen").addEventListener("click", consoleOpenClick);
    $("#btnConsoleReconfig").addEventListener("click", consoleReconfigureClick);
    if (initial && initial.console) applyConsoleState(initial.console);
    if (initial && initial.auto_start) {
      startConsoleAuto();
    } else {
      pollConsole();
    }
  }

  function applyConsoleState(st) {
    lastConsole = st || {};
    var cs = document.getElementById("consoleStatus");
    var cd = document.getElementById("consoleDetail");
    if (!cs || !cd) return;
    cs.textContent = (st && st.status_text) || "检查中…";
    var cls = "console-status";
    if (st && st.color === "green") {
      cls += " green";
    } else if (st && st.color === "cyan") {
      cls += " cyan";
    } else if (st && st.color === "red") {
      cls += " red";
    }
    cs.className = cls;
    cd.textContent = (st && st.detail) || "";
    updateConsoleButtons();
  }

  function updateConsoleButtons() {
    var busy = consoleBusy || !!(lastConsole && (lastConsole.starting || lastConsole.stopping));
    ["btnConsoleStart", "btnConsoleStop", "btnConsoleOpen", "btnConsoleReconfig"].forEach(function (id) {
      var btn = document.getElementById(id);
      if (btn) btn.disabled = busy;
    });
  }

  function scheduleConsole(delay, my) {
    window.clearTimeout(consoleTimer);
    consoleTimer = window.setTimeout(function () {
      if (my === epoch && page === -1) pollConsole();
    }, delay);
  }

  async function pollConsole() {
    var my = epoch;
    try {
      var st = await api("/api/console/status");
      if (my !== epoch || page !== -1) return;
      applyConsoleState(st);
      scheduleConsole((st.starting || st.stopping) ? 1000 : 3000, my);
    } catch (err) {
      if (my !== epoch || page !== -1) return;
      if (err && err.status === 401) {
        fail(err);
        return;
      }
      fail(err, true);
      scheduleConsole(3000, my);
    }
  }

  function startConsoleAuto() {
    var my = epoch;
    consoleBusy = true;
    updateConsoleButtons();
    api("/api/console/start", { method: "POST", body: { open: true } }).then(function (st) {
      if (my !== epoch || page !== -1) return;
      applyConsoleState(st);
    }).catch(function (err) {
      if (my === epoch && page === -1) fail(err);
    }).finally(function () {
      if (my === epoch && page === -1) {
        consoleBusy = false;
        updateConsoleButtons();
        scheduleConsole(250, my);
      }
    });
  }

  async function consoleStartClick() {
    if (closing || consoleBusy) return;
    var my = epoch;
    window.clearTimeout(consoleTimer);
    consoleBusy = true;
    updateConsoleButtons();
    try {
      var st = await api("/api/console/status");
      if (my !== epoch || page !== -1) return;
      if (!st.relay_ok) {
        consoleBusy = false;
        goPage(8);
        return;
      }
      applyConsoleState(st);
    } catch (err) {
      if (my === epoch && page === -1) fail(err);
    } finally {
      if (my === epoch && page === -1) {
        consoleBusy = false;
        updateConsoleButtons();
        scheduleConsole(3000, my);
      }
    }
  }

  async function consoleStopClick() {
    if (closing || consoleBusy) return;
    var my = epoch;
    window.clearTimeout(consoleTimer);
    consoleBusy = true;
    updateConsoleButtons();
    try {
      var st = await api("/api/console/stop", { method: "POST", body: {} });
      if (my !== epoch || page !== -1) return;
      applyConsoleState(st);
    } catch (err) {
      if (my === epoch && page === -1) fail(err);
    } finally {
      if (my === epoch && page === -1) {
        consoleBusy = false;
        updateConsoleButtons();
        scheduleConsole(300, my);
      }
    }
  }

  async function consoleOpenClick() {
    if (closing || consoleBusy) return;
    var my = epoch;
    window.clearTimeout(consoleTimer);
    consoleBusy = true;
    updateConsoleButtons();
    try {
      var res = await api("/api/console/open", { method: "POST", body: {} });
      if (my !== epoch || page !== -1) return;
      if (res && res.ok === false) {
        showToast("网页控制台启动失败：" + (res.error || "8770 没能起来"));
      }
    } catch (err) {
      if (my === epoch && page === -1) fail(err);
    } finally {
      if (my === epoch && page === -1) {
        consoleBusy = false;
        updateConsoleButtons();
        scheduleConsole(300, my);
      }
    }
  }

  async function consoleReconfigureClick() {
    if (closing || consoleBusy) return;
    var my = epoch;
    consoleBusy = true;
    updateConsoleButtons();
    try {
      var st = await api("/api/reconfigure", { method: "POST", body: {} });
      if (my !== epoch || page !== -1) return;
      app = st;
      consoleBusy = false;
      goPage(0);
    } catch (err) {
      if (my === epoch && page === -1) {
        consoleBusy = false;
        updateConsoleButtons();
        fail(err);
      }
    }
  }

  /* ================= 关闭 ================= */
  async function closeWindow() {
    if (closing) return;
    closing = true;
    clearPollers();
    try {
      await api("/api/shutdown", { method: "POST", body: {} });
    } catch (err) {
      // 服务已经退出也没关系：这里只需要把窗口关掉。
    }
    window.setTimeout(function () {
      try {
        window.close();
      } catch (err) {
        // 浏览器不允许脚本关闭标签页时，下面给出可见提示。
      }
      window.setTimeout(function () {
        viewEl.innerHTML = '<div class="page"><div class="card"><h2>向导已关闭</h2>' +
          '<p class="muted">可以关闭这个窗口了。小管家服务会继续在后台运行。</p></div></div>';
        footerEl.innerHTML = "";
        if (viewNameEl) viewNameEl.textContent = "已关闭";
        document.title = "OCS 小管家";
      }, 200);
    }, 60);
  }

  /* ================= 初始化 ================= */
  async function init() {
    if (!TOKEN) {
      showFatal("访问令牌缺失。请关闭这个窗口，从「安装向导」入口重新打开。");
      return;
    }
    try {
      var st = await api("/api/state");
      app = st;
      if (st.entry === "console" && st.page < 0) {
        showConsole(st);
      } else {
        goPage((st.page >= 0 && st.page <= 9) ? st.page : 0);
      }
    } catch (err) {
      if (err && err.status === 401) {
        showFatal("访问令牌无效或已过期。请关闭这个窗口，重新双击「安装向导」入口。");
        return;
      }
      initTries += 1;
      if (initTries < 4) {
        window.setTimeout(init, 400 * initTries);
        return;
      }
      showFatal((err && err.message) || "无法连接本地向导服务。请关闭这个窗口后重新双击入口。");
    }
  }

  init();
})();
