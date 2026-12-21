/* OCS 共享交互工具：普通全局脚本（非 ES module），不引入任何依赖。
   提供分级通知 OCSUi.toast 与剪贴板 OCSUi.copyText。 */
(function () {
  'use strict';

  var TYPES = ['info', 'ok', 'warn', 'error'];
  /* 各类型默认停留时长（ms）；error 不自动收起，避免漏看错误。 */
  var DEFAULT_DURATION = { info: 3200, ok: 3200, warn: 4000, error: 0 };

  var container = null;

  function getContainer() {
    if (container && document.body.contains(container)) return container;
    container = document.createElement('div');
    container.className = 'ocs-toasts';
    container.setAttribute('role', 'status');
    container.setAttribute('aria-live', 'polite');
    document.body.appendChild(container);
    return container;
  }

  function normalizeType(type) {
    return TYPES.indexOf(type) >= 0 ? type : 'info';
  }

  /* 关闭一条通知：先退场动画，再从 DOM 移除。 */
  function closeToast(el) {
    if (!el || el.classList.contains('is-out')) return;
    el.classList.add('is-out');
    var done = function () { if (el.parentNode) el.parentNode.removeChild(el); };
    var timer = setTimeout(done, 180);
    el.addEventListener('animationend', function h() {
      clearTimeout(timer);
      el.removeEventListener('animationend', h);
      done();
    });
  }

  /* 去重：同类型同文本已在队列里就不重复堆。 */
  function isDuplicate(type, message) {
    if (!container) return false;
    var items = container.querySelectorAll('.ocs-toast');
    for (var i = 0; i < items.length; i++) {
      var msg = items[i].querySelector('.ocs-toast__msg');
      if (msg && msg.textContent === message && items[i].getAttribute('data-type') === type) {
        return true;
      }
    }
    return false;
  }

  /**
   * 弹出一条分级通知。
   * @param {string} message 文本
   * @param {string} [type] info|ok|warn|error，默认 info
   * @param {object} [opts] { duration:ms, retry:fn, retryLabel:string }
   * @returns {HTMLElement} 通知节点
   */
  function toast(message, type, opts) {
    opts = opts || {};
    type = normalizeType(type);
    message = String(message == null ? '' : message);

    var box = getContainer();
    if (isDuplicate(type, message)) return null;

    var el = document.createElement('div');
    el.className = 'ocs-toast is-' + type;
    el.setAttribute('data-type', type);

    var dot = document.createElement('span');
    dot.className = 'ocs-toast__dot';
    el.appendChild(dot);

    var msg = document.createElement('span');
    msg.className = 'ocs-toast__msg';
    msg.textContent = message;
    el.appendChild(msg);

    if (typeof opts.retry === 'function') {
      var action = document.createElement('button');
      action.type = 'button';
      action.className = 'ocs-toast__action';
      action.textContent = opts.retryLabel || '重试';
      action.addEventListener('click', function () {
        try { opts.retry(); } catch (e) {}
      });
      el.appendChild(action);
    }

    box.appendChild(el);

    var duration = (typeof opts.duration === 'number') ? opts.duration : DEFAULT_DURATION[type];
    if (duration > 0) {
      setTimeout(function () { closeToast(el); }, duration);
    }
    return el;
  }

  function hideAll() {
    if (!container) return;
    var items = container.querySelectorAll('.ocs-toast');
    for (var i = 0; i < items.length; i++) closeToast(items[i]);
  }

  /** 复制文本到剪贴板（含降级方案），成功/失败走 toast。返回 Promise<boolean>。 */
  function copyText(text) {
    text = String(text == null ? '' : text);
    function fallback() {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      document.body.removeChild(ta);
      return ok;
    }
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      return navigator.clipboard.writeText(text).then(function () {
        toast('已复制', 'ok');
        return true;
      }).catch(function () {
        var ok = fallback();
        toast(ok ? '已复制' : '复制失败', ok ? 'ok' : 'error');
        return ok;
      });
    }
    var ok = fallback();
    toast(ok ? '已复制' : '复制失败', ok ? 'ok' : 'error');
    return Promise.resolve(ok);
  }

  window.OCSUi = {
    toast: toast,
    close: closeToast,
    hideAll: hideAll,
    copyText: copyText
  };
})();
