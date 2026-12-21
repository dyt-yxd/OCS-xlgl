/* OCS 共享轮询调度：普通全局脚本，不依赖模块系统或第三方库。 */
(function () {
  'use strict';

  function start(opts) {
    opts = opts || {};
    var interval = Number(opts.interval);
    if (!isFinite(interval) || interval < 0) interval = 0;
    var busy = false;
    var timer = null;
    var stopped = false;
    /* 默认走 SSE；events 为空串/false 时保持 b1 的纯轮询路径。 */
    var events = opts.events === undefined ? '/api/v1/events' : opts.events;
    var pollInterval = interval;
    var sse = null;
    var sseErrors = 0;
    var sseFallback = !events || typeof window.EventSource !== 'function';

    function clearTimer() {
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
    }

    function callNotice(name, a, b) {
      var notice = opts.notice;
      if (!notice || typeof notice[name] !== 'function') return;
      try { notice[name](a, b); } catch (e) {}
    }

    function handleError(err) {
      var retry = function () { refresh(); };
      callNotice('fail', err, retry);
      if (typeof opts.onError === 'function') {
        try { opts.onError(err, retry); } catch (e) {}
      }
    }

    async function tick() {
      if (stopped || busy || document.hidden) return;
      if (typeof opts.shouldSkip === 'function') {
        try {
          if (opts.shouldSkip()) return;
        } catch (e) {
          return;
        }
      }
      busy = true;
      try {
        if (typeof opts.run === 'function') {
          try {
            await opts.run();
            callNotice('hide');
          } catch (err) {
            handleError(err);
          }
        } else {
          try {
            var r = await fetch(opts.url, opts.fetchOptions);
            var d;
            try { d = await r.json(); } catch (e) { throw new Error('接口返回格式异常'); }
            if (typeof opts.validate === 'function') {
              opts.validate(d, r);
            } else if (!r.ok || !d || d.ready !== true) {
              throw new Error((d && d.error) || '服务尚未就绪');
            }
            if (typeof opts.onData === 'function') opts.onData(d, r);
            callNotice('hide');
          } catch (err) {
            handleError(err);
          }
        }
      } finally {
        busy = false;
      }
    }

    function schedule() {
      clearTimer();
      if (stopped) return;
      timer = setTimeout(async function () {
        timer = null;
        if (stopped) return;
        if (document.hidden) {
          timer = null;
          return;
        }
        await tick();
        if (stopped) return;
        if (document.hidden) {
          timer = null;
          return;
        }
        schedule();
      }, pollInterval);
    }

    function refresh() {
      if (stopped) return;
      return tick();
    }

    function fallbackToPolling() {
      if (sseFallback) return;
      sseFallback = true;
      sseErrors = 0;
      clearTimer();
      pollInterval = interval;
      if (sse) {
        try { sse.close(); } catch (e) {}
        sse = null;
      }
      if (!stopped && !document.hidden) schedule();
    }

    function connectEvents() {
      if (sseFallback || stopped) return;
      try {
        sse = new EventSource(events);
      } catch (e) {
        fallbackToPolling();
        return;
      }
      sse.onopen = function () { sseErrors = 0; };
      sse.onmessage = function (ev) {
        var payload;
        try { payload = JSON.parse(ev && ev.data); } catch (e) { return; }
        if (!payload || typeof payload !== 'object') return;
        var type = payload.type;
        var rev = payload.rev;
        if (typeof type !== 'string' || typeof rev !== 'number') return;
        /* 事件只作通知，页面状态仍由 refresh() 重新拉取后判定。 */
        if (!document.hidden) refresh();
      };
      sse.onerror = function () {
        if (stopped || !sse) return;
        sseErrors += 1;
        /* readyState=2 即 EventSource.CLOSED；0 即 EventSource.CONNECTING，先交给浏览器自动重连。 */
        if (sse.readyState === 2 || sseErrors >= 3) fallbackToPolling();
      };
    }

    function onVisibility() {
      if (stopped) return;
      if (document.hidden) {
        clearTimer();
      } else {
        callNotice('loading');
        refresh();
        schedule();
      }
    }

    if (!sseFallback) {
      /* SSE 在线时保留慢速兜底轮询，避免慢订阅丢事件后页面长期不刷新。 */
      pollInterval = Math.max(interval * 2, 15000);
      connectEvents();
    }

    if (!document.hidden) {
      if (opts.immediate !== false) {
        callNotice('loading');
        refresh();
        schedule();
      } else {
        schedule();
      }
    }
    document.addEventListener('visibilitychange', onVisibility);

    return {
      stop: function () {
        stopped = true;
        clearTimer();
        if (sse) {
          try { sse.close(); } catch (e) {}
          sse = null;
        }
        document.removeEventListener('visibilitychange', onVisibility);
      },
      refresh: refresh
    };
  }

  window.OCSPoll = { start: start };
})();
