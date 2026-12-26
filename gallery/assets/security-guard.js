/*   安全拦截弹窗：
 * 轮询 127.0.0.1:3030/api/security/events，模型工具/导入器触发安全策略拒绝时弹窗提示用户。
 * 独立脚本，不依赖 Open WebUI / gallery.js 内部状态，样式全部内联。 */
(function () {
  'use strict';
  if (window.__cmpSecurityGuardLoaded) return;
  window.__cmpSecurityGuardLoaded = true;

  var BASE = 'http://127.0.0.1:3030';
  var since = Date.now();
  var seen = {};
  var queue = [];
  var showing = false;
  var overlay = null;

  function el(tag, css, text) {
    var n = document.createElement(tag);
    if (css) n.style.cssText = css;
    if (text != null) n.textContent = text;
    return n;
  }

  function ensureOverlay() {
    if (overlay && overlay.isConnected) return overlay;
    overlay = el('div', [
      'position:fixed', 'inset:0', 'z-index:2147483647',
      'display:flex', 'align-items:center', 'justify-content:center',
      'background:rgba(0,0,0,.55)', 'backdrop-filter:blur(2px)',
      'font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif'
    ].join(';'));
    overlay.setAttribute('data-cmp-security-overlay', '1');
    document.body.appendChild(overlay);
    return overlay;
  }

  function closeModal() {
    if (overlay) {
      try { overlay.remove(); } catch (e) { overlay = null; }
    }
    overlay = null;
    showing = false;
    setTimeout(flush, 80);
  }

  function showNext(ev) {
    showing = true;
    var box = ensureOverlay();
    box.innerHTML = '';
    var card = el('div', [
      'width:min(520px,calc(100vw - 32px))', 'max-height:calc(100vh - 48px)', 'overflow:auto',
      'background:#1f2026', 'color:#f2f3f5', 'border:1px solid #e5484d', 'border-radius:14px',
      'box-shadow:0 20px 60px rgba(0,0,0,.55)', 'padding:20px 22px 18px', 'box-sizing:border-box'
    ].join(';'));
    card.setAttribute('role', 'alertdialog');
    card.setAttribute('aria-modal', 'true');

    var head = el('div', 'display:flex;align-items:center;gap:10px;font-size:17px;font-weight:700;color:#ff8a8f;margin-bottom:12px;');
    head.appendChild(el('span', 'font-size:20px;line-height:1;', '🛡️'));
    head.appendChild(el('span', '', '安全策略已拦截'));
    card.appendChild(head);

    var kind = String(ev.kind || '安全策略');
    var source = ev.source === 'gallery_import' ? 'Civitai 导入器' : '模型工具（comfy_flow）';
    var rows = [
      ['触发来源', source],
      ['拦截类型', kind],
      ['原因', String(ev.message || '')],
      ['目标', String(ev.target || '')],
      ['时间', String(ev.time || '')]
    ];
    rows.forEach(function (r) {
      if (!r[1]) return;
      var line = el('div', 'display:flex;gap:10px;margin:8px 0;font-size:13.5px;line-height:1.55;');
      line.appendChild(el('div', 'flex:0 0 68px;color:#9aa0ab;', r[0]));
      var v = el('div', 'flex:1;min-width:0;word-break:break-all;');
      v.textContent = r[1];
      if (r[0] === '目标') v.style.cssText += 'color:#ffd28a;font-family:ui-monospace,Consolas,monospace;font-size:12.5px;';
      line.appendChild(v);
      card.appendChild(line);
    });

    var tip = el('div', 'margin-top:12px;padding:9px 11px;border-radius:9px;background:rgba(229,72,77,.12);color:#ffc2c4;font-size:12.5px;line-height:1.55;',
      '这类操作不会执行。如需放行，请按使用说明里的白名单配置（gallery/data/security_config.json 或 import_config.json）。');
    card.appendChild(tip);

    var foot = el('div', 'display:flex;justify-content:flex-end;gap:10px;margin-top:16px;');
    var btn = el('button', [
      'border:none', 'border-radius:9px', 'background:#e5484d', 'color:#fff',
      'font-size:14px', 'font-weight:600', 'padding:9px 20px', 'cursor:pointer'
    ].join(';'), '知道了');
    btn.setAttribute('type', 'button');
    btn.addEventListener('click', closeModal);
    foot.appendChild(btn);
    card.appendChild(foot);

    box.appendChild(card);
    box.onclick = function (e) { if (e.target === box) closeModal(); };
    try { btn.focus(); } catch (e) {}
  }

  function flush() {
    if (showing || !queue.length) return;
    var ev = queue.shift();
    showNext(ev);
  }

  function onKey(e) {
    if (e.key === 'Escape' && showing) { try { e.stopPropagation(); } catch (err) {} closeModal(); }
  }
  window.addEventListener('keydown', onKey, true);

  function poll() {
    if (document.hidden) return;
    var url = BASE + '/api/security/events?since=' + encodeURIComponent(since) + '&_=' + Date.now();
    fetch(url, { cache: 'no-store', mode: 'cors' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) {
        if (!j || !Array.isArray(j.events)) return;
        j.events.forEach(function (ev) {
          if (!ev || !ev.id || seen[ev.id]) return;
          seen[ev.id] = 1;
          var ts = Number(ev.ts) || 0;
          if (ts > since) since = ts;
          queue.push(ev);
        });
        flush();
      })
      .catch(function () {});
  }

  // 页面切换/后台回来时立刻补一次
  document.addEventListener('visibilitychange', function () { if (!document.hidden) poll(); });
  setInterval(poll, 1500);
  setTimeout(poll, 800);
})();