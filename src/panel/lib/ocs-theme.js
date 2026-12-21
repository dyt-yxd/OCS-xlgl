/* OCS 共享主题运行时：普通全局脚本（非 ES module），不引入任何依赖。 */
(function(){
  'use strict';
  var ALIAS = {midnight:'abyss'};
  var THEMES = ['aurora','porcelain','magma','abyss'];

  function normalize(t){ return ALIAS[t] || t; }
  function valid(t){ return THEMES.indexOf(normalize(t)) >= 0; }

  /* 共享 CSS 是否真的被浏览器应用了。
     有些部署把 .css 以 application/octet-stream 返回（例如静态资源白名单没更新旧进程），
     浏览器会直接拒绝当样式表用，此时 body 上的 --accent 等变量全为空，整页会变白。
     用变量探针判断，比看 <link> 是否 200 更准。 */
  function cssApplied(){
    try{
      var v = getComputedStyle(document.body).getPropertyValue('--accent');
      return !!(v && v.trim());
    }catch(e){ return true; }
  }

  /* 兜底：用 fetch 取 CSS 文本再注入 <style>，绕开样式表的 MIME 校验。
     fetch 只按字节取文本，不看 Content-Type，因此 octet-stream 也能救回来。 */
  function injectStylesheet(){
    if (!cssApplied()) {
      var href = null;
      try{
        var link = document.querySelector('link[href*="ocs-theme.css"]');
        if (link) href = link.href;
      }catch(e){}
      if (!href) href = 'lib/ocs-theme.css';
      try{
        fetch(href, { cache: 'no-store' }).then(function(r){
          if (!r || !r.ok) throw new Error('css fetch ' + (r && r.status));
          return r.text();
        }).then(function(text){
          if (!text || !text.trim()) return;
          if (document.getElementById('ocs-theme-fallback')) return;
          var s = document.createElement('style');
          s.id = 'ocs-theme-fallback';
          s.textContent = text;
          (document.head || document.documentElement).appendChild(s);
        }).catch(function(){});
      }catch(e){}
    }
  }

  function read(storageKeys){
    var keys = storageKeys || ['ocs-theme'];
    if (typeof keys === 'string') keys = [keys];
    try{
      for (var i = 0; i < keys.length; i++){
        var v = localStorage.getItem(keys[i]);
        if (v) return v;
      }
    }catch(e){}
    return null;
  }

  function apply(t, onChange){
    t = normalize(t);
    if (!valid(t)) return false;
    if (document.body) document.body.dataset.theme = t;
    try{
      document.querySelectorAll('.themes button').forEach(function(b){
        b.classList.toggle('on', b.dataset.t === t);
      });
    }catch(e){}
    try{ localStorage.setItem('ocs-theme', t); }catch(e){}
    if (typeof onChange === 'function'){
      try{ onChange(t); }catch(e){}
    }
    return true;
  }

  function init(opts){
    opts = opts || {};
    try{
      document.querySelectorAll('.themes button').forEach(function(b){
        b.addEventListener('click', function(){ apply(b.dataset.t, opts.onChange); });
      });
    }catch(e){}
    var chosen = null;
    var q = null;
    try{ q = new URLSearchParams(location.search).get('theme'); }catch(e){}
    if (q && valid(q)) chosen = q;
    if (!chosen){
      var saved = read(opts.storageKeys);
      if (saved && valid(saved)) chosen = saved;
    }
    if (chosen){
      apply(chosen, opts.onChange);
    }else if (opts.defaultTheme && valid(opts.defaultTheme)){
      apply(opts.defaultTheme, opts.onChange);
    }else if (typeof opts.onChange === 'function'){
      /* 没有可用的存储/URL 值时沿用 body 的初始主题，不额外写死默认。 */
      var initial = document.body && document.body.dataset.theme;
      if (valid(initial)){
        try{ opts.onChange(normalize(initial)); }catch(e){}
      }
    }
    /* 必须在主题落到 body 之后再探针：body 没有 data-theme 时原始层选择器不匹配，
       变量必然为空，先探测会把正常环境误判成样式表失效。 */
    injectStylesheet();
  }

  window.OCSTheme = {
    ALIAS: ALIAS,
    THEMES: THEMES,
    normalize: normalize,
    read: read,
    apply: apply,
    init: init,
    cssApplied: cssApplied
  };
})();
