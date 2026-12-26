/*   上下文用量药丸
 * 输入栏里显示「上下文 42%」：数据来自过滤器 comfy_context_trim 在每次请求发给本地模型前
 * 按最终 messages + tools 调 llama-server /tokenize 得到的真实 token 数（out/ctx_usage.json），
 * 经画廊 3030 的 /api/ctx_usage 读出来。
 * 颜色：<70% 绿 / 70~87% 黄 / ≥88% 红并提示「建议新对话」。
 */
(function () {
  'use strict';

  var API = 'http://127.0.0.1:3030/api/ctx_usage';
  var POLL_MS = 3000;
  var WARN = 70;
  var DANGER = 88;

  var lastChatId = null;
  var lastData = null;
  var lastError = false;
  var inflight = false;
  var tipTimer = null;

  function chatIdFromPath() {
    var m = String(location.pathname || '').match(/\/c\/([0-9a-fA-F-]{8,})/);
    return m ? m[1] : '';
  }

  function pad(n) { return n < 10 ? '0' + n : '' + n; }

  function fmtTime(ts) {
    try {
      var d = new Date(Number(ts) * 1000);
      if (isNaN(d.getTime())) return '';
      return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
    } catch (e) { return ''; }
  }

  function injectStyle() {
    if (document.getElementById('cmp-ctx-style')) return;
    var st = document.createElement('style');
    st.id = 'cmp-ctx-style';
    st.textContent = [
      '#cmp-ctx-pill{position:relative;height:30px;display:inline-flex;align-items:center;gap:5px;',
      'padding:0 11px;border:1px solid rgba(0,0,0,.10);border-radius:999px;background:rgba(255,255,255,.72);',
      'color:#374151;font-size:12px;font-weight:600;line-height:1;white-space:nowrap;cursor:pointer;',
      'flex:0 1 auto;min-width:0;box-sizing:border-box;overflow:hidden;text-overflow:ellipsis;}',
      '#cmp-ctx-pill:hover{background:#fff;border-color:rgba(37,99,235,.35);}',
      '#cmp-ctx-pill .cmp-ctx-dot{width:8px;height:8px;border-radius:50%;background:#9ca3af;flex:0 0 auto;}',
      '#cmp-ctx-pill.is-ok .cmp-ctx-dot{background:#22c55e;}',
      '#cmp-ctx-pill.is-warn{color:#b45309;border-color:rgba(245,158,11,.55);background:rgba(255,251,235,.95);}',
      '#cmp-ctx-pill.is-warn .cmp-ctx-dot{background:#f59e0b;}',
      '#cmp-ctx-pill.is-danger{color:#b91c1c;border-color:rgba(239,68,68,.60);background:rgba(254,242,242,.95);}',
      '#cmp-ctx-pill.is-danger .cmp-ctx-dot{background:#ef4444;}',
      '#cmp-ctx-pill .cmp-ctx-text{overflow:hidden;text-overflow:ellipsis;}',
      '#cmp-ctx-bubble{position:fixed;z-index:9600;max-width:300px;padding:9px 11px;border-radius:10px;',
      'border:1px solid rgba(0,0,0,.12);background:#fff;color:#1f2937;font-size:12px;line-height:1.55;',
      'box-shadow:0 12px 30px rgba(15,23,42,.2);display:none;white-space:normal;}',
      '#cmp-ctx-bubble.is-on{display:block;}',
      '#cmp-ctx-bubble b{font-weight:700;}',
      '#cmp-ctx-bubble .cmp-ctx-b-warn{color:#b91c1c;}'
    ].join('');
    (document.head || document.documentElement).appendChild(st);
  }

  function ensureBubble() {
    var b = document.getElementById('cmp-ctx-bubble');
    if (!b) {
      b = document.createElement('div');
      b.id = 'cmp-ctx-bubble';
      document.body.appendChild(b);
      document.addEventListener('pointerdown', function (e) {
        if (!b.classList.contains('is-on')) return;
        var t = e.target;
        if (t && t.closest && (t.closest('#cmp-ctx-bubble') || t.closest('#cmp-ctx-pill'))) return;
        b.classList.remove('is-on');
      }, true);
    }
    return b;
  }

  function ensurePill() {
    var wrap = document.getElementById('cmp-model-wrap');
    if (!wrap) return null;
    var pill = document.getElementById('cmp-ctx-pill');
    if (!pill) {
      injectStyle();
      pill = document.createElement('button');
      pill.id = 'cmp-ctx-pill';
      pill.type = 'button';
      pill.innerHTML = '<span class="cmp-ctx-dot"></span><span class="cmp-ctx-text">上下文 —</span>';
      pill.addEventListener('click', function (e) {
        e.preventDefault();
        e.stopPropagation();
        toggleBubble(pill);
      });
      wrap.appendChild(pill);
    }
    return pill;
  }

  function toggleBubble(pill) {
    var b = ensureBubble();
    if (b.classList.contains('is-on')) {
      b.classList.remove('is-on');
      return;
    }
    b.innerHTML = bubbleHtml();
    b.classList.add('is-on');
    // 先显示再量宽高，定位到药丸正上方
    var r = pill.getBoundingClientRect();
    var bw = b.offsetWidth;
    var bh = b.offsetHeight;
    var left = Math.max(8, Math.min(r.left, window.innerWidth - bw - 8));
    var top = Math.max(8, r.top - bh - 8);
    b.style.left = left + 'px';
    b.style.top = top + 'px';
    if (tipTimer) clearTimeout(tipTimer);
    tipTimer = setTimeout(function () { b.classList.remove('is-on'); }, 8000);
  }

  function bubbleHtml() {
    if (!lastData) {
      if (!chatIdFromPath()) {
        return '<b>上下文 —</b><br>这是一个新对话，发出第一条消息后这里会显示<br>真实用量（含系统提示词与工具说明的固定开销）。';
      }
      return '<b>上下文 —</b><br>本对话还没有发出请求（或本地模型后端暂时不可用）。发出消息后自动更新。';
    }
    var d = lastData;
    var pct = Number(d.percent || 0);
    var lines = [];
    lines.push('<b>本次请求上下文 ' + d.tokens + ' / ' + d.limit + ' tokens（' + pct + '%）</b>');
    lines.push('含系统提示词、工具说明（10 个工具）和全部历史消息；' + (d.method === 'estimate' ? '当前为字符估算值（tokenize 接口没响应）' : '按最终发给本地模型的内容逐字计出'));
    lines.push('消息 ' + d.messages + ' 条 · 更新于 ' + fmtTime(d.updated_at) + '（发出下一条后刷新）');
    if (pct >= DANGER) lines.push('<span class="cmp-ctx-b-warn">已接近上限：模型容易开始复读或跑偏，建议点左上角「新建对话」换新会话。</span>');
    else if (pct >= WARN) lines.push('<span class="cmp-ctx-b-warn">已用过半偏多：如果模型开始重复或答非所问，建议新开对话。</span>');
    else lines.push('余量充足：到 70% 变黄，到 88% 变红并建议新开对话。');
    return lines.join('<br>');
  }

  function render() {
    var pill = ensurePill();
    if (!pill) return;
    var textEl = pill.querySelector('.cmp-ctx-text');
    pill.classList.remove('is-ok', 'is-warn', 'is-danger');
    var title = '';
    if (!lastData) {
      textEl.textContent = '上下文 —';
      title = chatIdFromPath()
        ? '上下文用量：本对话还没有发出请求'
        : '上下文用量：新对话，发出第一条消息后显示';
    } else {
      var d = lastData;
      var pct = Number(d.percent || 0);
      var pctShown = Math.max(1, Math.round(pct));
      if (pct >= DANGER) {
        pill.classList.add('is-danger');
        textEl.textContent = '上下文 ' + pctShown + '% · 建议新对话';
      } else if (pct >= WARN) {
        pill.classList.add('is-warn');
        textEl.textContent = '上下文 ' + pctShown + '%';
      } else {
        pill.classList.add('is-ok');
        textEl.textContent = '上下文 ' + pctShown + '%';
      }
      title = '上下文 ' + d.tokens + ' / ' + d.limit + ' tokens（' + pct + '%）· 点开看详情';
    }
    pill.title = title;
    var b = document.getElementById('cmp-ctx-bubble');
    if (b && b.classList.contains('is-on')) b.innerHTML = bubbleHtml();
  }

  function refresh() {
    var cid = chatIdFromPath();
    if (cid !== lastChatId) {
      lastChatId = cid;
      lastData = null;
      lastError = false;
      render();
    }
    if (!cid) { render(); return; }
    if (inflight) return;
    inflight = true;
    var url = API + '?chat_id=' + encodeURIComponent(cid);
    fetch(url, { cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        inflight = false;
        if (chatIdFromPath() !== cid) return;
        lastError = !d;
        lastData = d && d.found ? d : null;
        render();
      })
      .catch(function () {
        inflight = false;
        lastError = true;
      });
  }

  function tick() {
    try { ensurePill(); } catch (e) {}
    try { refresh(); } catch (e) {}
  }

  // 切换对话（SPA 路由）后立刻刷新，不等下一轮轮询
  try {
    ['pushState', 'replaceState'].forEach(function (k) {
      var orig = history[k];
      if (typeof orig !== 'function') return;
      history[k] = function () {
        var ret = orig.apply(this, arguments);
        setTimeout(tick, 250);
        return ret;
      };
    });
    window.addEventListener('popstate', function () { setTimeout(tick, 250); });
  } catch (e) {}

  function boot() {
    tick();
    setInterval(tick, POLL_MS);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    setTimeout(boot, 0);
  }
})();