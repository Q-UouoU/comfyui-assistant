/* ComfyUI 助手 · 右侧结果画廊
 * 由 gallery 服务注入到面板页面里，不改动 Open WebUI 自己的代码。
 */
(function () {
  if (window.__cgLoaded) return;
  window.__cgLoaded = true;
  // 版本标记：写进 DOM，方便外部（含隔离世界）确认这次到底加载了哪一版
  try {
    document.documentElement.setAttribute('data-cg-built', 'v78');
  } catch (e) {}

  const API = 'http://127.0.0.1:' + (window.__CG_PORT || 3030);
  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));

  let chatId = '';
  let items = [];
  let refs = []; // 用户上传的原图，单独放「参考图」位，不算结果批次
  let lastSig = '';
  let selectMode = false;
  let selected = new Set();
  let openState = localStorage.getItem('cg_open') !== '0';
  let collapsedBatches = {};
  try {
    collapsedBatches = JSON.parse(localStorage.getItem('cg_collapsed_batches_v1') || '{}');
  } catch (e) {
    collapsedBatches = {};
  }

  // ------------------------------------------------------------ 骨架
  function build() {
    if ($('#cg-panel')) return;

    const rail = document.createElement('button');
    rail.id = 'cg-rail';
    rail.title = '本会话结果图';
    rail.innerHTML = '<span class="cg-rail-ico">🖼</span><span class="cg-rail-n" id="cg-count">0</span>';
    rail.addEventListener('click', () => setOpen(!openState));

    const panel = document.createElement('aside');
    panel.id = 'cg-panel';
    panel.innerHTML = `
      <header class="cg-head">
        <div class="cg-title">本会话结果 <b id="cg-total">0</b></div>
        <div class="cg-head-btns">
          <button id="cg-storage" class="cg-btn" title="存储清理：孤儿文件、临时文件、成品与参考图">清理</button>
          <button id="cg-select" class="cg-btn">多选</button>
          <button id="cg-close" class="cg-btn cg-icon" title="收起">×</button>
        </div>
      </header>
      <div id="cg-refs" class="cg-refs"></div>
      <div id="cg-list" class="cg-list"></div>
      <div id="cg-empty" class="cg-empty">这个会话还没出过图。<br>在下面说一句话就能出。</div>
      <footer id="cg-bulk" class="cg-bulk">
        <span>已选 <b id="cg-sel-n">0</b> 张</span>
        <span class="cg-spacer"></span>
        <button id="cg-bulk-del" class="cg-btn cg-danger">删除所选</button>
        <button id="cg-bulk-cancel" class="cg-btn">取消</button>
      </footer>
    `;
    document.body.appendChild(rail);
    document.body.appendChild(panel);

    $('#cg-close').addEventListener('click', () => setOpen(false));
    $('#cg-storage').addEventListener('click', () => openStorage());

    $('#cg-select').addEventListener('click', () => {
      selectMode = !selectMode;
      if (!selectMode) selected.clear();
      $('#cg-select').classList.toggle('cg-on', selectMode);
      $('#cg-select').textContent = selectMode ? '退出多选' : '多选';
      renderSelection();
    });

    $('#cg-bulk-cancel').addEventListener('click', () => {
      selectMode = false;
      selected.clear();
      $('#cg-select').classList.remove('cg-on');
      $('#cg-select').textContent = '多选';
      render();
    });

    $('#cg-bulk-del').addEventListener('click', async () => {
      if (!selected.size) return;
      const ok = await askConfirm(`确认删除选中的 ${selected.size} 张图？文件会从磁盘删掉，对话里会显示“已删除”。`);
      if (!ok) return;
      await doDelete(Array.from(selected));
      selected.clear();
      renderSelection();
    });

    setOpen(openState);
  }

  function setOpen(v) {
    openState = v;
    localStorage.setItem('cg_open', v ? '1' : '0');
    document.body.classList.toggle('cg-open', v);
    const rail = $('#cg-rail');
    if (rail) rail.classList.toggle('cg-hidden', v);
    syncChatReserve();
  }

  /* 右侧画廊展开时给对话区让位。
   * Open WebUI 的布局是「flex-row justify-end + 主列 max-width: calc(100% - 侧栏宽)」，
   * 靠右对齐剩余出来的左侧空隙容纳固定侧栏。所以让位必须同时做两件事：
   *   1) margin-right = 面板宽（把右边缘从面板上挪开）
   *   2) max-width 再减去面板宽（否则总宽超出，justify-end 失去剩余空间，
   *      整块内容被压到窗口最左、被固定侧栏覆盖）
   * 各窗口宽度与缩放档位下都会重算，侧栏拖动/收起时也会跟随。 */
  function syncChatReserve() {
    const chat = document.getElementById('chat-container');
    if (!chat) return;
    const panel = $('#cg-panel');
    const open = document.body.classList.contains('cg-open') && panel;
    if (!open) {
      chat.style.marginRight = '';
      chat.style.maxWidth = '';
      return;
    }
    const sb = document.getElementById('sidebar');
    let sideOcc = 0;
    if (sb) {
      const r = sb.getBoundingClientRect();
      const cs = getComputedStyle(sb);
      const floating = cs.position === 'fixed' || cs.position === 'absolute';
      if (floating && r.width > 4 && r.left <= 2) sideOcc = Math.round(r.width);
    }
    const panelW = Math.round(panel.getBoundingClientRect().width) || 318;
    chat.style.marginRight = panelW + 'px';
    chat.style.maxWidth = `calc(100% - ${sideOcc + panelW}px)`;
  }

  let reserveTimer = 0;
  function queueSyncChatReserve() {
    clearTimeout(reserveTimer);
    reserveTimer = setTimeout(syncChatReserve, 60);
  }

  window.addEventListener('resize', queueSyncChatReserve);
  document.addEventListener('DOMContentLoaded', queueSyncChatReserve);
  setTimeout(syncChatReserve, 300);
  setTimeout(syncChatReserve, 1500);
  (function watchSidebar() {
    const sb = document.getElementById('sidebar');
    if (!sb) {
      setTimeout(watchSidebar, 500);
      return;
    }
    const mo = new MutationObserver(queueSyncChatReserve);
    mo.observe(sb, { attributes: true, attributeFilter: ['class', 'style'] });
    sb.addEventListener('transitionend', queueSyncChatReserve);
    const root = document.documentElement;
    new MutationObserver(queueSyncChatReserve).observe(root, { attributes: true, attributeFilter: ['style'] });
  })();

  /* -------------------------------------------------- 第三方样式表防御（间距被清零）
   * 浏览器里装的篡改猴脚本（例："度娘加速 · 百度网盘直链"）用 @require 引了 layui，
   * layui.js 会自动往页面里塞 https://lib.baomitu.com/layui/<版本>/css/layui.css。
   * 那个文件开头是一条全局 reset：
   *   blockquote,body,button,dd,div,dl,dt,form,h1…h6,hr,input,legend,li,ol,p,pre,td,textarea,th,ul
   *   { margin:0; padding:0 }
   * 它不带 @layer、又排在 Tailwind 之后，于是把 Open WebUI 所有间距清零——
   * 表现就是：左侧栏文字贴边、输入框里"发送消息"顶到圆角、消息段落挤在一起。
   * 本站没有用到任何 layui 组件，因此直接禁用这张外部样式表，恢复原有布局。 */
  const CMP_HOSTILE_CSS = /\/layui[^?]*\.css(\?|$)/i;
  function neutralizeHostileCss() {
    let killed = 0;
    document.querySelectorAll('link[rel~="stylesheet"]').forEach((l) => {
      if (CMP_HOSTILE_CSS.test(l.href) && !l.disabled) { l.disabled = true; killed += 1; }
    });
    for (let i = 0; i < document.styleSheets.length; i += 1) {
      const ss = document.styleSheets[i];
      try {
        if (ss.href && CMP_HOSTILE_CSS.test(ss.href) && !ss.disabled) { ss.disabled = true; killed += 1; }
      } catch (e) { /* 跨域读规则会抛错，但 disabled 仍可设置 */ }
    }
    if (killed) console.info('[cmp] 已禁用会清空间距的外部 layui 样式表:', killed);
  }
  neutralizeHostileCss();
  document.addEventListener('DOMContentLoaded', neutralizeHostileCss);
  setTimeout(neutralizeHostileCss, 200);
  setTimeout(neutralizeHostileCss, 1200);
  setTimeout(neutralizeHostileCss, 3000);
  (function watchHead() {
    if (!document.head) { setTimeout(watchHead, 300); return; }
    new MutationObserver(neutralizeHostileCss).observe(document.head, { childList: true, subtree: true });
  })();

  // ------------------------------------------------------------ 数据
  function currentChatId() {
    const m = location.pathname.match(/^\/c\/([0-9a-fA-F-]{36})/);
    return m ? m[1] : '';
  }

  async function load() {
    const cid = currentChatId();
    if (!cid) {
      chatId = '';
      items = [];
      refs = [];
      render();
      return;
    }
    if (cid !== chatId) {
      chatId = cid;
      selected.clear();
      lastSig = '';
    }
    try {
      const r = await fetch(`${API}/api/gallery?chat_id=${cid}`, { cache: 'no-store' });
      const j = await r.json();
      items = j.items || [];
      refs = j.refs || [];
    } catch (e) {
      items = [];
      refs = [];
    }
    const sig = items.map((x) => x.file_id).join(',') + '|r:' + refs.map((x) => x.file_id).join(',');
    if (sig === lastSig) return; // 没变化就不重画，避免缩略图被反复重建
    lastSig = sig;
    render();
    // 从别的页面点「圈出局部改」跳过来时，遮罩画布要自动打开，不然用户还得再点一次。
    try {
      const raw = sessionStorage.getItem('cmp_mask_open');
      if (raw) {
        sessionStorage.removeItem('cmp_mask_open');
        // 新格式是 {file_id,name}，老格式是裸 file_id；跨会话只能靠 name 命中。
        let ref = { file_id: raw, name: '', path: '' };
        try {
          const o = JSON.parse(raw);
          if (o && typeof o === 'object') {
            ref = { file_id: String(o.file_id || ''), name: String(o.name || ''), path: String(o.path || '') };
          }
        } catch (e) { /* 老格式，按 file_id 走 */ }
        const target = items.find((x) => ref.file_id && x.file_id === ref.file_id)
          || items.find((x) => ref.name && String(x.name) === ref.name)
          // 跨对话圈涂：这张图在目标对话里没有自己的记录，就用原记录的 file_id 直接开画布
          // （/api/full 是按 file_id 查库，不认对话），遮罩会存回它自己那条记录。
          || (ref.file_id ? { file_id: ref.file_id, name: ref.name || '（来自另一个对话的图）', path: ref.path } : null);
        if (target) setTimeout(() => showImage(target, { draw: true }), 600);
      }
    } catch (e) {}
  }

  // ------------------------------------------------------------ 渲染
  function batchTime(it) {
    let ts = Number(it.created || 0);
    if (!ts) return '';
    if (ts < 100000000000) ts *= 1000;
    const d = new Date(ts);
    const pad = (n) => String(n).padStart(2, '0');
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function collapseMap() {
    if (!collapsedBatches[chatId] || typeof collapsedBatches[chatId] !== 'object') {
      collapsedBatches[chatId] = {};
    }
    return collapsedBatches[chatId];
  }

  function saveCollapsed() {
    try {
      localStorage.setItem('cg_collapsed_batches_v1', JSON.stringify(collapsedBatches));
    } catch (e) {}
  }

  function createItemEl(it, indexInBatch) {
    const el = document.createElement('div');
    el.className = 'cg-item' + (selected.has(it.file_id) ? ' cg-picked' : '');
    el.dataset.fid = it.file_id;
    el.dataset.mid = it.message_id || '';
    el.innerHTML = `
      <div class="cg-thumb">
        <img src="${API}/api/thumb?file_id=${it.file_id}" alt="${escapeHtml(it.name)}">
        <span class="cg-idx">${indexInBatch + 1}</span>
        <span class="cg-check">✓</span>
      </div>
      <div class="cg-name" title="${escapeHtml(it.name)}">${escapeHtml(it.name)}</div>
      <button class="cg-more" title="更多">更多</button>
    `;
    el.querySelector('.cg-more').addEventListener('click', (ev) => {
      ev.stopPropagation();
      showMenu(ev.currentTarget, it);
    });
    el.querySelector('.cg-thumb img').addEventListener('click', (ev) => {
      ev.stopPropagation();
      if (selectMode) {
        togglePick(it.file_id, el);
        return;
      }
      showImage(it);
    });
    el.addEventListener('click', (ev) => {
      if (selectMode && !ev.target.closest('.cg-more')) togglePick(it.file_id, el);
    });
    return el;
  }

  function render() {
    const list = $('#cg-list');
    if (!list) return;
    $('#cg-count').textContent = items.length;
    $('#cg-total').textContent = items.length;
    $('#cg-empty').style.display = items.length ? 'none' : 'block';
    list.classList.toggle('cg-selecting', selectMode);

    const groups = new Map();
    items.forEach((it) => {
      const bid = String(it.batch_id || it.message_id || it.file_id);
      if (!groups.has(bid)) {
        groups.set(bid, {
          bid,
          index: it.batch_index || groups.size + 1,
          time: batchTime(it),
          items: [],
        });
      }
      groups.get(bid).items.push(it);
    });

    list.innerHTML = '';
    // 「参考图」位移出滚动区，插在页头和列表之间，滚轮只滚结果批次，
    // 参考图栏永远钉在顶部，不会被滚到边栏外。
    //   原有语义不变：用户上传的原图独立放最上面，不占批次、不进多选、不进清理选择
    const refsSlot = $('#cg-refs');
    if (refsSlot) {
      refsSlot.innerHTML = '';
      refsSlot.classList.toggle('cg-has', !!refs.length);
      if (refs.length) {
        const box = document.createElement('section');
        box.className = 'cg-refbox';
        const shown = refs.slice(-6);
        box.innerHTML = `
          <div class="cg-refbox-head">
            <span class="cg-refbox-title">参考图</span>
            <span class="cg-refbox-meta">${refs.length > shown.length ? `最近 ${shown.length} 张 / 共 ${refs.length} 张` : `${refs.length} 张`} · 你发的原图，不算结果</span>
          </div>
          <div class="cg-refrow"></div>`;
        const row = box.querySelector('.cg-refrow');
        shown.forEach((rf) => {
          // 参考图卡片右下角加「更多」，和结果卡保持一致（放回消息栏 / 打开文件位置 / 查看详细信息）
          const b = document.createElement('div');
          b.className = 'cg-refcell';
          b.title = rf.name || '';
          b.dataset.fid = rf.file_id;
          b.innerHTML = `
            <img src="${API}/api/thumb?file_id=${encodeURIComponent(rf.file_id)}" alt="${escapeHtml(rf.name)}">
            <button class="cg-ref-more" title="更多">更多</button>`;
          b.querySelector('img').addEventListener('click', () => showImage(rf, { ro: true }));
          b.querySelector('.cg-ref-more').addEventListener('click', (ev) => {
            ev.stopPropagation();
            showRefMenu(ev.currentTarget, rf);
          });
          row.appendChild(b);
        });
        refsSlot.appendChild(box);
      }
    }
    const collapsed = collapseMap();
    Array.from(groups.values()).forEach((g) => {
      const isCollapsed = !!collapsed[g.bid];
      const section = document.createElement('section');
      section.className = 'cg-batch' + (isCollapsed ? ' cg-collapsed' : '');
      section.dataset.bid = g.bid;

      const allPicked = g.items.every((it) => selected.has(it.file_id));
      const somePicked = g.items.some((it) => selected.has(it.file_id));
      const coverItem = g.items[0];
      const head = document.createElement('header');
      head.className = 'cg-batch-head';
      head.innerHTML = `
        <label class="cg-batch-pick" title="选择这一批">
          <input type="checkbox" ${allPicked ? 'checked' : ''}>
        </label>
        <button class="cg-batch-cover" title="查看本批首张图">
          <img src="${API}/api/thumb?file_id=${coverItem.file_id}" alt="${escapeHtml(coverItem.name)}">
          <span class="cg-batch-cover-n">${g.items.length}</span>
        </button>
        <button class="cg-batch-toggle" title="${isCollapsed ? '展开这一批' : '收起这一批'}">
          <span class="cg-batch-title">第 ${g.index} 批</span>
          <span class="cg-batch-meta">${g.items.length} 张${g.time ? ' · ' + g.time : ''}</span>
          <span class="cg-batch-arrow">${isCollapsed ? '▸' : '▾'}</span>
        </button>
      `;

      head.querySelector('.cg-batch-cover').addEventListener('click', (ev) => {
        ev.stopPropagation();
        showImage(coverItem);
      });

      const checkbox = head.querySelector('input');
      checkbox.indeterminate = !allPicked && somePicked;
      checkbox.addEventListener('click', (ev) => ev.stopPropagation());
      checkbox.addEventListener('change', () => {
        const shouldPick = checkbox.checked;
        g.items.forEach((it) => {
          if (shouldPick) selected.add(it.file_id);
          else selected.delete(it.file_id);
        });
        render();
      });

      head.querySelector('.cg-batch-toggle').addEventListener('click', () => {
        collapsed[g.bid] = !collapsed[g.bid];
        saveCollapsed();
        section.classList.toggle('cg-collapsed', collapsed[g.bid]);
        const toggle = section.querySelector('.cg-batch-toggle');
        toggle.querySelector('.cg-batch-arrow').textContent = collapsed[g.bid] ? '▸' : '▾';
        toggle.title = collapsed[g.bid] ? '展开这一批' : '收起这一批';
      });

      const body = document.createElement('div');
      body.className = 'cg-grid cg-batch-body';
      g.items.forEach((it, i) => body.appendChild(createItemEl(it, i)));

      section.appendChild(head);
      section.appendChild(body);
      list.appendChild(section);
    });
    renderSelection();
  }

  function renderSelection() {
    $('#cg-bulk').classList.toggle('cg-show', selectMode);
    $('#cg-sel-n').textContent = selected.size;
    const list = $('#cg-list');
    if (list) list.classList.toggle('cg-selecting', selectMode);
    $$('.cg-item').forEach((el) => el.classList.toggle('cg-picked', selected.has(el.dataset.fid)));
    $$('.cg-batch').forEach((section) => {
      const fids = $$('.cg-item', section).map((el) => el.dataset.fid);
      const cb = $('.cg-batch-pick input', section);
      if (!cb || !fids.length) return;
      const picked = fids.filter((fid) => selected.has(fid)).length;
      cb.checked = picked === fids.length;
      cb.indeterminate = picked > 0 && picked < fids.length;
    });
  }

  function togglePick(fid, el) {
    if (selected.has(fid)) selected.delete(fid);
    else selected.add(fid);
    if (el) el.classList.toggle('cg-picked', selected.has(fid));
    renderSelection();
  }

  function escapeHtml(s) {
    return String(s || '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  // 锁脸（IP-Adapter / FaceID）依赖的 SDXL 外挂模型已经被清掉了，
  // model-picker 探测完会在 window 上留个结论；没探测到（undefined）就按能用处理，别误藏。
  function lockReady() {
    return window.__cmpLockReady !== false;
  }

  // ------------------------------------------------------------ 更多菜单
  let menuEl = null;
  // 菜单是在某个 click 处理里创建的，事件还会继续冒泡到下面那个 document 监听，
  // 那个监听一旦发现「点的地方不是菜单」就会立刻把它关掉。用创建时间挡一下同一次事件。
  let menuOpenAt = 0;
  function closeMenu() {
    if (menuEl) {
      menuEl.remove();
      menuEl = null;
    }
    // 兜底：任何没登记到 menuEl 的菜单（比如相册卡那个）也一并清掉，避免叠一堆
    document.querySelectorAll('.cg-menu').forEach((m) => m.remove());
  }

  function showMenu(anchor, it) {
    closeMenu();
    const menu = document.createElement('div');
    menu.className = 'cg-menu';
    menu.innerHTML = `
      <button data-act="locate">定位对话</button>
      <button data-act="open">打开文件位置</button>
      <button data-act="mask">圈出局部改</button>
      <button data-act="edit">指定该图编辑</button>
      <button data-act="editpage">到改图页改（Krea2）</button>
      ${lockReady() ? '<button data-act="face">按这张重画（锁脸）</button>' : ''}
      <button data-act="regen">基于这张重出</button>
      <button data-act="fav">${FAV.ids.get(it.file_id) ? '从收藏夹移出' : '收藏这张（含信息/工作流）'}</button>
      <button data-act="info">查看详细信息</button>
      <button data-act="del" class="cg-danger">删除该图</button>
    `;
    document.body.appendChild(menu);
    placeMenu(menu, anchor, 172);
    menuEl = menu;
    menuOpenAt = performance.now();

    menu.addEventListener('click', async (ev) => {
      const act = ev.target.dataset.act;
      if (!act) return;
      closeMenu();
      if (act === 'locate') locate(it);
      if (act === 'open') openFile(it);
      if (act === 'editpage') gotoEditPage(it);
      // 三个身份各管一段：编辑/局部改归改图页，锁脸/重出归生图页。
      // 当前页身份不对就先跳到对的页面（把路径和标记带过去），别就地乱发。
      if (act === 'mask' || act === 'edit' || act === 'face' || act === 'regen') {
        if (await routeToPage(act, it)) return;
      }
      if (act === 'mask') showImage(it, { draw: true });
      if (act === 'edit') editThis(it);
      if (act === 'face') faceRedraw(it);
      if (act === 'regen') regenThis(it);
      if (act === 'fav') await favToggle(it.file_id);
      if (act === 'info') showInfo(it.file_id);
      if (act === 'del') {
        const ok = await askConfirm(`删除 ${it.name}？文件会从磁盘删掉，对话里会显示“已删除”。`);
        if (ok) await doDelete([it.file_id]);
      }
    });
  }

  // 参考图卡片的「更多」——只有三项：放回消息栏 / 打开文件位置 / 查看详细信息。
  // 不放定位对话、圈改、收藏、删除：参考图是用户自己发的原图，这些动作对它没意义。
  function placeMenu(menu, anchor, w) {
    const r = anchor.getBoundingClientRect();
    const mw = w || 172;
    const mh = menu.offsetHeight || 190;
    let left = r.right - mw;
    let top = r.bottom + 6;
    if (left < 8) left = 8;
    if (top + mh > window.innerHeight - 8) top = Math.max(8, r.top - mh - 6);
    menu.style.left = left + 'px';
    menu.style.top = top + 'px';
  }

  function showRefMenu(anchor, rf) {
    closeMenu();
    const menu = document.createElement('div');
    menu.className = 'cg-menu';
    menu.innerHTML = `
      <button data-act="back" title="把这张原图引用回输入栏（不复制原图），接着写你的要求">放回消息栏</button>
      <button data-act="open" title="在资源管理器里打开这张图所在文件夹">打开文件位置</button>
      <button data-act="info">查看详细信息</button>
    `;
    document.body.appendChild(menu);
    placeMenu(menu, anchor, 172);
    menuEl = menu;
    menuOpenAt = performance.now();

    menu.addEventListener('click', (ev) => {
      const act = ev.target.dataset.act;
      if (!act) return;
      closeMenu();
      if (act === 'back') refBack(rf);
      if (act === 'open') openFile(rf);
      if (act === 'info') showInfo(rf.file_id);
    });
  }

  document.addEventListener('click', (ev) => {
    // 同一个 click 里刚弹出来的菜单别自己关掉
    if (performance.now() - menuOpenAt < 200) return;
    if (menuEl && !ev.target.closest('.cg-menu') && !ev.target.closest('.cg-more') && !ev.target.closest('.cg-ref-more')) closeMenu();
  });
  window.addEventListener('resize', closeMenu);

  // ------------------------------------------------------------ 动作
  function findMessageImage(fid) {
    const imgs = $$('img').filter((i) => !i.closest('#cg-panel') && !i.closest('#cg-rail') && (i.currentSrc || i.src || '').includes(fid));
    if (!imgs.length) return null;
    const img = imgs[0];
    return (
      img.closest('.chat-assistant') ||
      img.closest('.chat-user') ||
      img.closest('[id^="message-"]') ||
      img.closest('li') ||
      img.closest('figure') ||
      img.parentElement
    );
  }

  async function locate(it) {
    const box = findMessageImage(it.file_id);
    if (!box) {
      // 面板只加载最近的几条消息，很早的对话在页面上根本不存在，就把原图打开给你看
      toast('这段对话太早，面板没加载出来，先把原图打开给你');
      showInfo(it.file_id);
      return;
    }
    box.scrollIntoView({ behavior: 'auto', block: 'center' });
    highlight(box);
  }

  function highlight(box) {
    const old = document.querySelector('.cg-hl');
    if (old) old.remove();
    const d = document.createElement('div');
    d.className = 'cg-hl';
    document.body.appendChild(d);
    const place = () => {
      if (!box.isConnected) return;
      const r = box.getBoundingClientRect();
      d.style.left = Math.max(4, r.left - 6) + 'px';
      d.style.top = Math.max(4, r.top - 6) + 'px';
      d.style.width = Math.min(window.innerWidth - 8, r.width + 12) + 'px';
      d.style.height = Math.max(60, r.height + 12) + 'px';
    };
    place();
    // 图片是懒加载的，高度会变，跟着目标多校正几次
    const timer = setInterval(place, 120);
    setTimeout(() => {
      clearInterval(timer);
      d.remove();
    }, 2400);
  }

  async function openFile(it) {
    try {
      const r = await fetch(`${API}/api/open`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ file_id: it.file_id }),
      });
      if (!r.ok) throw new Error(await r.text());
      toast('已在资源管理器里定位到这张图');
    } catch (e) {
      toast('打开失败：' + e.message);
    }
  }

  function insertToEditor(text) {
    const el = document.querySelector('.ProseMirror[contenteditable="true"]') || document.querySelector('div[contenteditable="true"]');
    if (!el) return false;
    el.focus();
    const sel = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(el);
    range.collapse(false);
    sel.removeAllRanges();
    sel.addRange(range);
    try {
      return document.execCommand('insertText', false, text);
    } catch (e) {
      return false;
    }
  }

  // 「引用原图，不复制」：
  // 以前「编辑这张图 / 按这张重画 / 基于这张重出 / 改这张图的局部」是把图片再上传一份塞进输入栏，
  // Open WebUI 会往 uploads 新建副本，右侧「本会话结果」也会多出一批重名图，分不清旧图新图。
  // 现在改成：输入栏上方显示一张「引用原图」小卡片（缩略图 + 文件名，可点 × 取消），
  // 发送时只在消息正文里附上原图地址（/api/v1/files/<原 file_id>/content），
  // 不新建文件、不新增右侧批次；后端（cmp_auto / comfy_flow）按这个地址取原图。
  const REF_MARKERS = ['【基于这张重出】', '【编辑这张图】', '【锁脸重画】', '【改这张图的局部】'];
  let pendingRef = null; // { file_id, name }
  let refChip = null;

  function clearPendingRef() {
    pendingRef = null;
    if (refChip) {
      refChip.remove();
      refChip = null;
    }
  }

  function positionRefChip() {
    if (!refChip || !pendingRef) return;
    const plusEl = Array.from(document.querySelectorAll('#input-menu-button')).find((el) => {
      const r = el.getBoundingClientRect();
      return r.width > 1 && r.height > 1;
    });
    const comp =
      (plusEl && plusEl.closest('[data-composer-id]')) ||
      document.querySelector('#chat-input') ||
      document.querySelector('.ProseMirror[contenteditable="true"]');
    const r = comp ? comp.getBoundingClientRect() : null;
    if (r && r.width > 0) {
      refChip.style.left = Math.max(8, Math.round(r.left)) + 'px';
      refChip.style.bottom = Math.max(8, Math.round(window.innerHeight - r.top + 10)) + 'px';
    } else {
      refChip.style.left = '24px';
      refChip.style.bottom = '120px';
    }
  }

  function showRefChip() {
    if (!pendingRef) return;
    if (!refChip) {
      refChip = document.createElement('div');
      refChip.id = 'cmp-ref-chip';
      refChip.title = '这次发送会引用这张原图（不复制、不新增会话结果）';
      document.body.appendChild(refChip);
    }
    const nm = pendingRef.name || '原图';
    refChip.innerHTML =
      `<img class="cmp-ref-thumb" alt="" src="${API}/api/thumb?file_id=${encodeURIComponent(pendingRef.file_id)}">` +
      `<div class="cmp-ref-meta"><div class="cmp-ref-title">引用原图 · 不复制</div>` +
      `<div class="cmp-ref-name">${escapeHtml(nm)}</div></div>` +
      `<button type="button" class="cmp-ref-x" title="取消引用">×</button>`;
    const img = refChip.querySelector('.cmp-ref-thumb');
    if (img) img.addEventListener('error', () => { img.style.display = 'none'; });
    const x = refChip.querySelector('.cmp-ref-x');
    if (x) x.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); clearPendingRef(); });
    positionRefChip();
    requestAnimationFrame(positionRefChip);
  }

  function setPendingRef(it) {
    const fid = it && (it.file_id || it.fid || it.id || '');
    if (!fid) return false;
    const nm =
      it.name ||
      it.filename ||
      (it.path ? String(it.path).split(/[\\/]/).pop() : '') ||
      '原图';
    pendingRef = { file_id: String(fid), name: nm };
    showRefChip();
    return true;
  }

  // 给 fetch 打补丁：点发送时（POST /api/chat/completions）把原图地址补进 user_message.content。
  // 只有输入框里还带着四个菜单标记之一时才补，避免误伤后来另起的普通提问。
  (function patchCompletionsFetch() {
    if (window.__cmpRefFetchPatched) return;
    window.__cmpRefFetchPatched = true;
    const orig = window.fetch.bind(window);
    window.fetch = async function (input, init) {
      try {
        if (
          pendingRef &&
          init &&
          String(init.method || 'GET').toUpperCase() === 'POST' &&
          typeof init.body === 'string'
        ) {
          const url = typeof input === 'string' ? input : (input && input.url) || '';
          if (/\/api\/chat\/completions(?:\?|$)/.test(url)) {
            const j = JSON.parse(init.body);
            const um = j && j.user_message;
            let txt = '';
            let arr = null;
            if (um && typeof um === 'object' && typeof um.content === 'string') txt = um.content;
            else if (um && typeof um === 'object' && Array.isArray(um.content)) {
              arr = um.content;
              txt = arr
                .map((p) => (typeof p === 'string' ? p : p && typeof p.text === 'string' ? p.text : ''))
                .join('\n');
            } else if (typeof um === 'string') txt = um;
            else if (typeof j.content === 'string') txt = j.content;
            if (
              txt &&
              REF_MARKERS.some((m) => txt.includes(m)) &&
              !txt.includes('/api/v1/files/' + pendingRef.file_id)
            ) {
              const safeName = String(pendingRef.name || '原图').replace(/[\[\]()]/g, '_');
              const refLine = `![${safeName}](/api/v1/files/${pendingRef.file_id}/content)`;
              const newTxt = txt.replace(/\s*$/, '') + '\n\n' + refLine;
              if (arr) arr.push({ type: 'text', text: refLine });
              else if (um && typeof um === 'object') um.content = newTxt;
              else j.user_message = newTxt;
              init = Object.assign({}, init, { body: JSON.stringify(j) });
              clearPendingRef();
            }
          }
        }
      } catch (e) {}
      return orig(input, init);
    };
  })();

  // 输入框被清空（用户自己删掉了指令）→ 引用也一起取消
  document.addEventListener('input', (e) => {
    if (!pendingRef) return;
    const t = e.target;
    if (t && (t.classList?.contains('ProseMirror') || t.isContentEditable)) {
      const txt = (t.innerText || t.textContent || '').trim();
      if (!txt) clearPendingRef();
    }
  });
  window.addEventListener('resize', positionRefChip);

  async function sendWithImage(items, text, okMsg, fallbackText) {
    const it = (items || []).find(Boolean);
    if (it && setPendingRef(it)) {
      if (insertToEditor(text)) {
        toast(okMsg || '已引用原图，写上要求后发送');
        return true;
      }
      clearPendingRef();
    }
    const fb = fallbackText || text;
    if (insertToEditor(fb)) {
      toast('引用图没能挂上，这次改为带上图片路径');
      return true;
    }
    return false;
  }

  // #185：跳到「改图页」——不是往当前会话里塞，而是换到 Krea2 那个常驻会话，
  // 由 model-picker 负责找到/新建那个会话，并把这图的路径填进输入框。
  // 动作该落到哪一页：edit/mask → 改图页；face → 生图页(Anima)；regen → 按图的家族。
  // 返回 true 表示已经跳走了，调用方不要再就地执行。
  // regen 的家族不能只看路径：对话里的图是上传副本（..._draw_00010_.png 在 uploads 下），
  // 路径里没有 krea2 线索，得回查 PNG 里记录的底模再判。
  async function familyOfFile(it) {
    const p = String((it && it.path) || '');
    if (window.__cmpPageForAction) {
      const w = window.__cmpPageForAction('regen', p);
      if (w === 'kdraw') return 'krea2';
    }
    if (!it || !it.file_id) return '';
    try {
      const r = await fetch(`${API}/api/meta?file_id=${encodeURIComponent(it.file_id)}`, { cache: 'no-store' });
      if (!r.ok) return '';
      const j = await r.json();
      const base = String((j.summary && j.summary.checkpoint) || (j.panel && j.panel.base) || '');
      return /krea|kroma|wevisone/i.test(base) ? 'krea2' : base ? 'anima' : '';
    } catch (e) {
      return '';
    }
  }

  async function routeToPage(act, it) {
    const p = it && it.path ? String(it.path) : '';
    if (!p) return false;
    if (!window.__cmpPageKind || !window.__cmpGotoWith) return false;
    const cur = window.__cmpPageKind();
    let want = window.__cmpPageForAction ? window.__cmpPageForAction(act, p) : '';
    if (act === 'regen' && want === 'draw') {
      // 路径判不出家族时以图里记的底模为准，别把 Krea2 的图丢回 Anima 页。
      const fam = await familyOfFile(it);
      if (fam === 'krea2') {
        const probe = window.__cmpPageForAction('regen', 'krea2_x');
        if (probe) want = probe;
      }
    }
    if (!want || !cur || cur === want) return false;
    const marker = act === 'mask' ? '【改这张图的局部】'
      : act === 'face' ? '【锁脸重画】'
        : act === 'regen' ? '【基于这张重出】' : '【编辑这张图】';
    const hint = act === 'mask' ? '我的要求（改哪里、换成什么）：'
      : act === 'face' ? '要求：保持同一个人物的长相、发型和穿着，按我说的改场景/动作/光线。\n我的要求：'
        : act === 'regen' ? '我的要求（例如：保持构图换光线 / 换底模重出 / 用旧种子再来一张）：'
          : '我的要求：';
    const label = want === 'edit' ? '改图页' : want === 'kdraw' ? '生图页（Krea2）' : '生图页（Anima）';
    toast(`正在打开${label}…`);
    // 圈出局部改要连遮罩画布一起带过去：目标页加载完自动把那面画布打开。
    window.__cmpGotoWith(want, p, marker, hint, act === 'mask' ? it.file_id : '', act === 'mask' ? it.name : '');
    return true;
  }

  function gotoEditPage(it) {
    const p = it && it.path ? String(it.path) : '';
    if (!p) {
      toast('这张图没有本地路径，改用「指定该图编辑」');
      return;
    }
    toast('正在打开改图页…');
    location.href = '/?cmp_goto=edit&cmp_ref=' + encodeURIComponent(p);
  }

  function editThis(it) {
    const text = '【编辑这张图】\n我的要求：';
    const fallback = it && it.path ? `【编辑这张图】${it.path}\n我的要求：` : text;
    sendWithImage([it], text, '已引用原图（不复制），接着写你要怎么改', fallback).then((ok) => {
      if (!ok) {
        navigator.clipboard && navigator.clipboard.writeText(fallback);
        toast('输入框没找到，内容已复制到剪贴板');
      }
    });
  }

  // 「放回消息栏」：把参考图（用户自己发的原图）引用回输入栏，接着写要求。
  // 和「拿去改」是同一套机制（引用原 file_id，不复制新文件、不新增右侧批次），只是名字统一。
  function refBack(it) {
    const text = '【编辑这张图】\n我的要求：';
    const fallback = it && it.path ? `【编辑这张图】${it.path}\n我的要求：` : text;
    sendWithImage([it], text, '已把原图放回消息栏，接着写你的要求', fallback).then((ok) => {
      if (!ok) {
        navigator.clipboard && navigator.clipboard.writeText(fallback);
        toast('输入框没找到，内容已复制到剪贴板');
      }
    });
  }

  function faceRedraw(it) {
    if (!it) {
      toast('这张图读不到');
      return;
    }
    const text =
      '【锁脸重画】\n' +
      '要求：保持同一个人物的长相、发型和穿着，按我说的改场景/动作/光线。\n' +
      '我的要求：';
    const fallback = it.path
      ? `【锁脸重画】${it.path}\n` +
        '要求：保持同一个人物的长相、发型和穿着，按我说的改场景/动作/光线。\n' +
        '我的要求：'
      : text;
    sendWithImage([it], text, '已引用原图（不复制），写上要换成什么场景', fallback).then((ok) => {
      if (!ok) {
        navigator.clipboard && navigator.clipboard.writeText(fallback);
        toast('输入框没找到，内容已复制到剪贴板');
      }
    });
  }

  async function regenThis(it) {
    if (!it) {
      toast('这张图读不到');
      return;
    }
    // 种子/底模/LoRA/尺寸/正反词都已经写在这张 PNG 里了，
    // 后端会自己读，所以输入栏里只需要一句指令 + 图本身。
    const text = '【基于这张重出】\n我的要求（例如：保持构图换光线 / 换底模重出 / 用旧种子再来一张）：';
    let fallback = text;
    if (it.path) {
      const bits = [];
      try {
        const fid = it.file_id;
        if (fid) {
          const r = await fetch(`${API}/api/meta?file_id=${fid}`);
          if (r.ok) {
            const j = await r.json();
            const s = j.summary || {};
            if (s.tiled_refine && !s.size) {
              // 分块细化产物——那组 12 步/CFG 5 是细化参数，不是出图参数，别写成【旧参数】误导
              const t = s.tiled_refine;
              bits.push(`【这张是分块细化产物】画布 ${j.width}x${j.height}，分块 ${t.tile_width}x${t.tile_height}，重绘 ${t.denoise}，${t.steps}步，种子 ${t.seed}`);
            } else {
            if (s.seed !== null && s.seed !== undefined && s.seed !== '') bits.push(`【旧种子】${s.seed}`);
            const p = [];
            if (s.checkpoint) p.push(`底模 ${s.checkpoint}`);
            if ((s.loras || []).length) p.push('LoRA ' + s.loras.map((l) => `${l.name}:${l.weight}`).join('|'));
            if (s.steps) p.push(`${s.steps}步`);
            if (s.cfg) p.push(`CFG ${s.cfg}`);
            if (s.sampler) p.push(`${s.sampler}/${s.scheduler || ''}`);
            if (j.width && j.height) p.push(`${j.width}x${j.height}`);
            if (p.length) bits.push(`【旧参数】${p.join('，')}`);
            }
          }
        }
      } catch (e) {}
      fallback = [`【基于这张重出】${it.path}`, ...bits, text.split('\n')[1]].join('\n');
    }
    const ok = await sendWithImage([it], text, '已引用原图（不复制），写上要求后发送', fallback);
    if (!ok) {
      navigator.clipboard && navigator.clipboard.writeText(fallback);
      toast('输入框没找到，内容已复制到剪贴板');
    }
  }

  async function doDelete(fids) {
    try {
      const r = await fetch(`${API}/api/delete`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ file_ids: fids }),
      });
      const j = await r.json();
      fids.forEach((fid) => markDomDeleted(fid));
      toast(`已删除 ${j.count || fids.length} 张`);
      selectMode = false;
      selected.clear();
      const sb = $('#cg-select');
      if (sb) {
        sb.classList.remove('cg-on');
        sb.textContent = '多选';
      }
      lastSig = '';
      await load();
    } catch (e) {
      toast('删除失败：' + e.message);
    }
  }

  function markDomDeleted(fid) {
    $$(`img[src*="${fid}"]`).forEach((img) => {
      const ph = document.createElement('div');
      ph.className = 'cg-deleted-ph';
      ph.textContent = '这张图已删除';
      img.replaceWith(ph);
    });
  }

  // ------------------------------------------------------------ 看大图 + 涂遮罩
  const DAB = 'rgba(255,45,85,1)';

  function showImage(it, opts) {
    // opts.fav = {id, list} 时看的是收藏副本——图从 favorites 目录取，
    // 翻页条是当前收藏栏里的图；要编辑就先把副本落户成对话文件（promote）。
    const favMode = !!(opts && opts.fav);
    const favList = favMode && Array.isArray(opts.fav.list) ? opts.fav.list.slice() : [];
    let favId = favMode ? String(opts.fav.id || (it && it.id) || '') : '';
    let fid = typeof it === 'string' ? it : (it.file_id || '');
    let path = typeof it === 'string' ? '' : (it.path || '');
    const favImgUrl = (x) => `${API}/api/favorites/full?id=${encodeURIComponent(x)}`;
    const favThumbUrl = (x) => `${API}/api/favorites/thumb?id=${encodeURIComponent(x)}`;
    const box = document.createElement('div');
    box.className = 'cg-lightbox';
    box.innerHTML = `
      <div class="cg-lightbox-bar">
        <span class="cg-lb-hint" data-hint>${favMode ? '收藏副本 · 点任意处关闭' : '点任意处关闭'}</span>
        ${favMode ? `
          <button class="cg-btn" data-open-fav title="在资源管理器中打开收藏副本所在文件夹">打开文件位置</button>
          <button class="cg-btn" data-draw>✎ 圈出局部改</button>
          <button class="cg-btn" data-edit>指定该图编辑</button>
          ${lockReady() ? `<button class="cg-btn" data-face title="把这张作为人脸参考，换场景/动作时保持同一个人">按这张重画（锁脸）</button>` : ''}
          <button class="cg-btn" data-regen>基于这张重出</button>
          <button class="cg-btn" data-info>查看详细信息</button>
          <button class="cg-btn cg-danger" data-fav>移出收藏</button>
        ` : (opts && opts.ro ? `
          <button class="cg-btn" data-edit title="把这张原图放回消息栏（引用、不复制），接着写你要怎么改">放回消息栏</button>
          <button class="cg-btn" data-open title="在资源管理器里打开这张图所在文件夹">打开文件位置</button>
          <button class="cg-btn" data-info>查看详细信息</button>
        ` : `
          <button class="cg-btn" data-locate title="在对话里定位到这张图">定位对话</button>
          <button class="cg-btn" data-open title="在资源管理器里打开这张图所在文件夹">打开文件位置</button>
          <button class="cg-btn" data-draw>✎ 圈出局部改</button>
          <button class="cg-btn" data-edit>指定该图编辑</button>
          ${lockReady() ? `<button class="cg-btn" data-face title="把这张作为人脸参考，换场景/动作时保持同一个人">按这张重画（锁脸）</button>` : ''}
          <button class="cg-btn" data-regen>基于这张重出</button>
          <button class="cg-btn" data-fav>☆ 收藏</button>
          <button class="cg-btn" data-info>查看详细信息</button>
          <button class="cg-btn cg-danger" data-del>删除该图</button>
        `)}
        <button class="cg-btn cg-icon" data-close>×</button>
      </div>
      <div class="cg-lb-stage">
        <img src="${favMode ? favImgUrl(favId) : API + '/api/full?file_id=' + fid}" alt="">
        <canvas class="cg-lb-canvas cg-lb-canvas-soft" aria-hidden="true"></canvas>
        <canvas class="cg-lb-canvas cg-lb-canvas-hard"></canvas>
        <div class="cg-brush-ring" data-brush-ring></div>
      </div>
      <button class="cg-lb-nav cg-lb-prev" data-prev title="上一张（←）" aria-label="上一张">‹</button>
      <button class="cg-lb-nav cg-lb-next" data-next title="下一张（→）" aria-label="下一张">›</button>
      <span class="cg-lb-count" data-count></span>
      <div class="cg-lb-strip" data-strip></div>
      <div class="cg-lb-tools">
        <button class="cg-btn cg-on" data-brush>画笔</button>
        <button class="cg-btn" data-rect>框选</button>
        <button class="cg-btn" data-eraser>橡皮</button>
        <span class="cg-lb-lab">粗细</span>
        <input type="range" min="8" max="200" value="56" data-size>
        <span class="cg-lb-lab">柔边范围</span>
        <input type="range" min="0" max="300" step="1" value="24" data-soft title="按原图分辨率计算的边缘向外过渡宽度，0=硬边；会随图片缩放等比显示">
        <span class="cg-lb-val" data-soft-val>24px</span>
        <button class="cg-btn" data-undo>撤销</button>
        <button class="cg-btn" data-clear>清空</button>
        <button class="cg-btn cg-on" data-snap title="把粗略的框/涂抹自动吸附到物体边缘（小笔触不处理）">🧲 贴边</button>
        <button class="cg-btn" data-bigger title="把圈住的范围再放大一圈">扩大一圈</button>
        <button class="cg-btn cg-primary" data-go>就改这里</button>
        <span class="cg-spacer"></span>
        <button class="cg-btn" data-exit>不涂了</button>
      </div>`;
    document.body.appendChild(box);

    const img = box.querySelector('.cg-lb-stage > img');
    const cv = box.querySelector('.cg-lb-canvas-hard');
    const ctx = cv.getContext('2d');
    const softCv = box.querySelector('.cg-lb-canvas-soft');
    const softCtx = softCv ? softCv.getContext('2d') : null;
    const hint = box.querySelector('[data-hint]');
    const sizeEl = box.querySelector('[data-size]');
    const softEl = box.querySelector('[data-soft]');
    const softValEl = box.querySelector('[data-soft-val]');
    const brushRing = box.querySelector('[data-brush-ring]');
    let strokes = []; // {kind:'path'|'rect', erase:bool, size, pts}
    let tool = 'brush'; // brush | rect | eraser
    let cur = null;
    let rectStart = null;
    let pending = null;
    let ready = false;

    function fit() {
      if (!img.naturalWidth) return;
      cv.width = img.naturalWidth;
      cv.height = img.naturalHeight;
      if (softCv) {
        softCv.width = img.naturalWidth;
        softCv.height = img.naturalHeight;
      }
      ready = true;
      redraw();
    }
    if (img.complete && img.naturalWidth) setTimeout(fit, 0);
    img.addEventListener('load', fit);

    // ----   同目录翻页 + 下方缩略图条：不用退出再点下一张
    const stripEl = box.querySelector('[data-strip]');
    const countEl = box.querySelector('[data-count]');
    const prevBtn = box.querySelector('[data-prev]');
    const nextBtn = box.querySelector('[data-next]');
    let navList = [];
    let navIdx = 0;
    // 当前正在看的那张（大图翻页后会变）：给「指定该图编辑 / 基于这张重出」等菜单动作取 file_id/path/name
    const curItem = () => {
      const n = navList[navIdx] || {};
      return {
        file_id: fid,
        path: path || n.path || (it && it.path) || '',
        name: n.name || (it && it.name) || '',
      };
    };

    function renderStrip() {
      if (!stripEl) return;
      stripEl.innerHTML = navList.map((x, i) =>
        `<img src="${x.fav ? favThumbUrl(x.file_id) : API + '/api/thumb?file_id=' + x.file_id}" data-i="${i}" class="${i === navIdx ? 'cg-on' : ''}" title="${escapeHtml(x.name || '')}" alt="">`
      ).join('');
      if (countEl) countEl.textContent = navList.length > 1 ? `${navIdx + 1} / ${navList.length}` : '';
      if (prevBtn) prevBtn.disabled = navIdx <= 0;
      if (nextBtn) nextBtn.disabled = navIdx >= navList.length - 1;
      const on = stripEl.querySelector('img.cg-on');
      if (on && on.scrollIntoView) {
        try {
          on.scrollIntoView({ block: 'nearest', inline: 'center' });
        } catch (e) {}
      }
    }

    function goTo(i) {
      if (!navList.length || i < 0 || i >= navList.length || i === navIdx) return;
      navIdx = i;
      const item = navList[i];
      fid = item.file_id;
      favId = item.fav ? item.file_id : '';
      path = item.path || '';
      strokes = [];
      pending = null;
      rectStart = null;
      cur = null;
      ready = false;
      img.src = item.fav ? favImgUrl(favId) : `${API}/api/full?file_id=${fid}`;
      syncFavBtn();
      renderStrip();
    }

    async function loadNearby() {
      if (favMode) {
        navList = favList.map((x) => ({ file_id: x.id, fav: true, name: x.name }));
        navIdx = Math.max(0, navList.findIndex((x) => x.file_id === favId));
        renderStrip();
        return;
      }
      try {
        const r = await fetch(`${API}/api/nearby?file_id=${fid}&limit=80`, { cache: 'no-store' });
        const j = await r.json();
        navList = Array.isArray(j.items) ? j.items : [];
        navIdx = Math.max(0, navList.findIndex((x) => x.file_id === fid));
        renderStrip();
      } catch (e) {
        navList = [];
      }
    }
    loadNearby();

    function onKey(ev) {
      if (!document.contains(box)) {
        window.removeEventListener('keydown', onKey);
        return;
      }
      if (box.classList.contains('cg-painting')) return;
      if (ev.key === 'Escape') {
        // 以前 Esc 只会把底下的收藏面板关掉，大图反而留着；现在 Esc 先关大图并回到原处
        ev.preventDefault();
        box.remove();
        window.removeEventListener('keydown', onKey);
        if (opts && typeof opts.onClose === 'function') opts.onClose();
        return;
      }
      if (ev.key === 'ArrowLeft') {
        ev.preventDefault();
        goTo(navIdx - 1);
      } else if (ev.key === 'ArrowRight') {
        ev.preventDefault();
        goTo(navIdx + 1);
      }
    }
    window.addEventListener('keydown', onKey);

    // ----   收藏：图 + 信息 + 工作流整份复制，只复制不移动
    const favBtn = box.querySelector('[data-fav]');
    function syncFavBtn() {
      if (!favBtn) return;
      if (favMode) {
        favBtn.textContent = '移出收藏';
        favBtn.title = '从收藏夹移出这张（只删收藏里的副本，原图和对话都不动）';
        favBtn.classList.remove('cg-on');
        return;
      }
      const f = FAV.ids.get(fid);
      favBtn.textContent = f ? '★ 已收藏' : '☆ 收藏';
      favBtn.classList.toggle('cg-on', !!f);
      favBtn.title = f
        ? '再点一次从收藏夹移出（只删收藏里的副本，原图不动）'
        : '把这张图连同信息和完整工作流复制到收藏夹';
    }
    syncFavBtn();
    if (!FAV.loaded) favRefresh().then(() => { if (document.contains(box)) syncFavBtn(); });
    favBtn?.addEventListener('click', async (ev) => {
      ev.stopPropagation();
      if (favMode) {
        const ok = await askConfirm('从收藏夹移出这张？只删收藏里的副本，原图和对话都不动。');
        if (!ok) return;
        try {
          const r = await fetch(`${API}/api/favorites/remove`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ids: [favId] }),
          });
          if (!r.ok) throw new Error('移出失败');
          await favRefresh();
          box.remove();
          window.removeEventListener('keydown', onKey);
          showFavorites(true);
        } catch (e) {
          toast(e.message);
        }
        return;
      }
      favToggle(fid).then(syncFavBtn);
    });

    // 收藏副本要编辑（圈选重绘 / 按这张重画）时，先把它登记成一条对话文件，
    // 换出 file_id 再走原来的编辑链路，原收藏目录继续不动。
    async function favEditFrom(kind) {
      toast('先把收藏副本导入成对话文件…');
      try {
        const f = await favPromote(favId);
        const item = { file_id: f.file_id, path: f.path || '', name: f.name || '' };
        box.remove();
        window.removeEventListener('keydown', onKey);
        if (kind === 'draw') showImage(item, { draw: true });
        else if (kind === 'face') faceRedraw(item);
        else if (kind === 'regen') regenThis(item);
        else editThis(item);
      } catch (e) {
        toast('导入失败：' + e.message);
      }
    }

    const comp = (s) => (s.erase ? 'destination-out' : 'source-over');
    const softOf = () => Math.max(0, Number(softEl?.value || 0));
    const displayScale = () => {
      const r = img.getBoundingClientRect();
      return r.width > 1 ? r.width / Math.max(cv.width, 1) : 1;
    };

    // 所有笔迹层都保存“硬边选区”。柔边只是显示层/后端参数，不能在绘制过程中
    // 把笔芯本身涂成半透明，否则多段叠加和橡皮会让圈内强度不均匀。
    function dab(s, c2, p) {
      const radius = Math.max(s.size / 2, 1);
      c2.globalCompositeOperation = comp(s);
      c2.fillStyle = DAB;
      c2.beginPath();
      c2.arc(p[0], p[1], radius, 0, Math.PI * 2);
      c2.fill();
    }

    function seg(s, c2, a, b) {
      c2.globalCompositeOperation = comp(s);
      c2.strokeStyle = DAB;
      c2.lineWidth = s.size;
      c2.lineCap = 'round';
      c2.lineJoin = 'round';
      c2.beginPath();
      c2.moveTo(a[0], a[1]);
      c2.lineTo(b[0], b[1]);
      c2.stroke();
    }

    function drawOne(s, c2) {
      if (s.kind === 'rect') {
        const [a, b] = s.pts;
        const x = Math.min(a[0], b[0]);
        const y = Math.min(a[1], b[1]);
        const w = Math.abs(b[0] - a[0]);
        const h = Math.abs(b[1] - a[1]);
        c2.globalCompositeOperation = comp(s);
        c2.fillStyle = DAB;
        c2.fillRect(x, y, w, h);
        return;
      }
      if (s.pts.length === 1) {
        dab(s, c2, s.pts[0]);
        return;
      }
      for (let i = 1; i < s.pts.length; i++) seg(s, c2, s.pts[i - 1], s.pts[i]);
    }

    function syncSoftLayer() {
      if (!softCtx || !softCv) return;
      softCtx.clearRect(0, 0, softCv.width, softCv.height);
      softCtx.drawImage(cv, 0, 0);
      const feather = softOf();
      if (feather <= 0.5) {
        softCv.style.visibility = 'hidden';
        softCv.style.filter = 'none';
        cv.style.opacity = '';
      } else {
        // 柔边时只显示这一层模糊结果；若再显示硬边层，看起来会像“实色笔迹 + 零柔边副本”。
        // cv 仍保留在原位接收指针事件，导出时也仍使用它的硬边 alpha。
        const screenBlur = Math.max(0, feather * displayScale() / 2);
        softCv.style.visibility = 'visible';
        softCv.style.filter = `blur(${screenBlur.toFixed(3)}px)`;
        cv.style.opacity = '0';
      }
    }

    function redraw() {
      ctx.clearRect(0, 0, cv.width, cv.height);
      strokes.forEach((s) => drawOne(s, ctx));
      if (pending) drawOne({ kind: 'rect', erase: false, pts: pending }, ctx);
      ctx.globalCompositeOperation = 'source-over';
      ctx.filter = 'none';
      syncSoftLayer();
    }

    function pos(ev) {
      const r = img.getBoundingClientRect();
      return [
        Math.round(((ev.clientX - r.left) / Math.max(r.width, 1)) * cv.width),
        Math.round(((ev.clientY - r.top) / Math.max(r.height, 1)) * cv.height),
      ];
    }

    const sizeOf = () => +sizeEl.value;
    let lastPointer = null;

    function updateBrushCursor(ev) {
      if (!brushRing) return;
      if (ev && Number.isFinite(ev.clientX)) {
        lastPointer = { clientX: ev.clientX, clientY: ev.clientY };
      }
      if (tool === 'rect' || !box.classList.contains('cg-painting') || !lastPointer) {
        brushRing.style.opacity = '0';
        return;
      }
      const stageRect = cv.parentElement.getBoundingClientRect();
      const imgRect = img.getBoundingClientRect();
      const scale = imgRect.width / Math.max(cv.width, 1);
      const feather = softOf();
      // 外圈表示“笔芯半径 + 向外柔边”，内圈虚线才是原始笔刷边界。
      const diameter = Math.max(2, (sizeOf() + feather * 2) * scale);
      const featherScreen = Math.max(0, feather * scale);
      brushRing.style.opacity = '1';
      brushRing.style.left = `${lastPointer.clientX - stageRect.left}px`;
      brushRing.style.top = `${lastPointer.clientY - stageRect.top}px`;
      brushRing.style.width = `${diameter}px`;
      brushRing.style.height = `${diameter}px`;
      brushRing.style.setProperty('--feather-screen', `${featherScreen.toFixed(1)}px`);
      brushRing.classList.toggle('cg-hard-ring', featherScreen < 0.5);
      brushRing.classList.toggle('cg-eraser-ring', tool === 'eraser');
    }

    function hideBrushCursor() {
      if (brushRing) brushRing.style.opacity = '0';
    }

    softEl?.addEventListener('input', () => {
      if (softValEl) softValEl.textContent = `${softOf()}px`;
      syncSoftLayer();
      updateBrushCursor();
    });
    sizeEl?.addEventListener('input', () => updateBrushCursor());

    cv.addEventListener('pointerdown', (ev) => {
      if (!ready) return;
      ev.preventDefault();
      try {
        cv.setPointerCapture(ev.pointerId);
      } catch (e) {}
      const p = pos(ev);
      updateBrushCursor(ev);
      if (tool === 'rect') {
        rectStart = p;
        pending = [p, p];
        redraw();
        return;
      }
      cur = { kind: 'path', erase: tool === 'eraser', size: sizeOf(), pts: [p] };
      strokes.push(cur);
      dab(cur, ctx, p);
      syncSoftLayer();
    });

    cv.addEventListener('pointermove', (ev) => {
      if (!ready) return;
      const p = pos(ev);
      updateBrushCursor(ev);
      if (rectStart) {
        pending = [rectStart, p];
        redraw();
        return;
      }
      if (!cur) return;
      const prev = cur.pts[cur.pts.length - 1];
      if (Math.abs(p[0] - prev[0]) < 2 && Math.abs(p[1] - prev[1]) < 2) return;
      seg(cur, ctx, prev, p);
      cur.pts.push(p);
      syncSoftLayer();
    });

    const stop = () => {
      if (rectStart) {
        const big = pending && (Math.abs(pending[1][0] - pending[0][0]) > 4 || Math.abs(pending[1][1] - pending[0][1]) > 4);
        if (big) strokes.push({ kind: 'rect', erase: tool === 'eraser', pts: [pending[0], pending[1]] });
        rectStart = null;
        pending = null;
        redraw();
      }
      cur = null;
    };
    cv.addEventListener('pointerup', stop);
    cv.addEventListener('pointercancel', stop);
    cv.addEventListener('pointerleave', hideBrushCursor);

    function refreshGeometry() {
      if (!document.contains(box)) {
        window.removeEventListener('resize', refreshGeometry);
        return;
      }
      syncSoftLayer();
      updateBrushCursor();
    }
    window.addEventListener('resize', refreshGeometry);
    if ('ResizeObserver' in window) {
      const geometryObserver = new ResizeObserver(() => refreshGeometry());
      geometryObserver.observe(img);
    }

    function exportMask() {
      // 先在透明层上得到硬边笔迹（橡皮会在这一层擦除），再把笔迹从白底抠空。
      // 服务端约定 alpha=0 为要重绘的区域；不能直接在白底上画不透明红色。
      const shape = document.createElement('canvas');
      shape.width = cv.width;
      shape.height = cv.height;
      const sx = shape.getContext('2d');
      strokes.forEach((s) => drawOne(s, sx, true));

      const c = document.createElement('canvas');
      c.width = cv.width;
      c.height = cv.height;
      const x = c.getContext('2d');
      x.fillStyle = '#ffffff';
      x.fillRect(0, 0, c.width, c.height);
      x.globalCompositeOperation = 'destination-out';
      x.drawImage(shape, 0, 0);
      x.globalCompositeOperation = 'source-over';
      return c.toDataURL('image/png');
    }

    function setTool(name) {
      tool = name;
      box.querySelectorAll('.cg-lb-tools [data-brush]').forEach((b) => b.classList.toggle('cg-on', name === 'brush'));
      box.querySelectorAll('.cg-lb-tools [data-rect]').forEach((b) => b.classList.toggle('cg-on', name === 'rect'));
      box.querySelectorAll('.cg-lb-tools [data-eraser]').forEach((b) => b.classList.toggle('cg-on', name === 'eraser'));
      box.classList.toggle('cg-erasing', name === 'eraser');
      if (name === 'rect') hideBrushCursor();
    }

    function setPaint(on) {
      box.classList.toggle('cg-painting', on);
      box.querySelector('[data-draw]').classList.toggle('cg-on', on);
      if (!on) hideBrushCursor();
      hint.textContent = on
        ? '把要改的东西整个框住（框选最快），别只涂一小块，否则原物会留一半'
        : '点任意处关闭';
    }

    async function go() {
      if (!strokes.length) {
        toast('先在图上涂一下要改的地方');
        return;
      }
      const snapOn = box.querySelector('[data-snap]').classList.contains('cg-on');
      const feather = Math.max(0, Number(softEl?.value || 0));
      const goBtn = box.querySelector('[data-go]');
      const png = exportMask();
      if (goBtn) {
        goBtn.disabled = true;
        goBtn.textContent = snapOn ? '正在贴边…' : '正在保存…';
      }
      try {
        const r = await fetch(`${API}/api/mask`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ file_id: fid, png, snap: snapOn, feather }),
        });
        const txt = await r.text();
        if (!r.ok) {
          let msg = txt;
          try {
            msg = JSON.parse(txt).detail || txt;
          } catch (e) {}
          toast('遮罩没存上：' + String(msg).slice(0, 80));
          if (goBtn) {
            goBtn.disabled = false;
            goBtn.textContent = '就改这里';
          }
          return;
        }
        const j = JSON.parse(txt);
        box.remove();
        const text = `【改这张图的局部】\n【遮罩】${j.path}\n【柔边范围】${feather}px\n我的要求：`;
        const fallback = `【改这张图的局部】${path}\n【遮罩】${j.path}\n【柔边范围】${feather}px\n我的要求：`;
        const okMask = await sendWithImage(
          [{ file_id: fid, name: (path || '').split(/[\\/]/).pop() }],
          text,
          j.snapped ? '已引用原图（已贴住物体轮廓，不复制），写上要改成什么然后发送' : '已引用原图（不复制）：写上要改成什么，然后发送',
          fallback
        );
        if (!okMask) {
          navigator.clipboard && navigator.clipboard.writeText(fallback);
          toast('输入框没找到，已复制到剪贴板');
        }
      } catch (e) {
        toast('遮罩没存上：' + e.message);
        if (goBtn) {
          goBtn.disabled = false;
          goBtn.textContent = '就改这里';
        }
      }
    }

    box.addEventListener('click', async (ev) => {
      const t = ev.target;
      // 大图查看条补齐「更多」菜单里的全部动作
      if (t.closest('[data-locate]')) {
        box.remove();
        window.removeEventListener('keydown', onKey);
        locate(curItem());
        return;
      }
      if (t.closest('[data-open]')) {
        openFile({ file_id: fid });
        return;
      }
      if (t.closest('[data-open-fav]')) {
        try {
          await fetch(`${API}/api/favorites/open`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: favId, part: 'folder' }),
          });
          toast('已打开收藏副本所在文件夹');
        } catch (e) {
          toast('打开失败：' + e.message);
        }
        return;
      }
      if (t.closest('[data-edit]')) {
        if (favMode) {
          favEditFrom('edit');
          return;
        }
        box.remove();
        window.removeEventListener('keydown', onKey);
        editThis(curItem());
        return;
      }
      if (t.closest('[data-regen]')) {
        if (favMode) {
          favEditFrom('regen');
          return;
        }
        box.remove();
        window.removeEventListener('keydown', onKey);
        regenThis(curItem());
        return;
      }
      if (t.closest('[data-del]')) {
        const nm = curItem().name || '这张图';
        const ok = await askConfirm(`删除 ${nm}？文件会从磁盘删掉，对话里会显示“已删除”。`);
        if (!ok) return;
        const dead = fid;
        box.remove();
        window.removeEventListener('keydown', onKey);
        await doDelete([dead]);
        return;
      }
      // 先认按钮，再挡画布/工具条，否则点“就改这里”会被当成画布点击忽略掉
      if (t.closest('[data-draw]')) {
        if (favMode) {
          favEditFrom('draw');
          return;
        }
        setPaint(!box.classList.contains('cg-painting'));
        return;
      }
      if (t.closest('[data-face]')) {
        if (favMode) {
          favEditFrom('face');
          return;
        }
        box.remove();
        faceRedraw(curItem());
        return;
      }
      if (t.closest('[data-info]')) {
        box.remove();
        if (favMode) showFavInfo(favId);
        else showInfo(fid);
        return;
      }
      if (t.closest('[data-brush]')) {
        setTool('brush');
        return;
      }
      if (t.closest('[data-rect]')) {
        setTool('rect');
        return;
      }
      if (t.closest('[data-eraser]')) {
        setTool(tool === 'eraser' ? 'brush' : 'eraser');
        return;
      }
      if (t.closest('[data-snap]')) {
        const btn = t.closest('[data-snap]');
        btn.classList.toggle('cg-on');
        toast(btn.classList.contains('cg-on') ? '贴边已开：粗框会自动吸附物体轮廓' : '贴边已关：按我涂的范围改');
        return;
      }
      if (t.closest('[data-bigger]')) {
        // 原物体露在圈外的部分改不到，一键把范围再放大一圈
        if (!strokes.length) {
          toast('先框一下要改的地方');
          return;
        }
        strokes = strokes.map((s) => {
          if (s.kind === 'rect') {
            const [a, b] = s.pts;
            const pad = 28;
            return {
              kind: 'rect',
              erase: s.erase,
              pts: [
                [Math.min(a[0], b[0]) - pad, Math.min(a[1], b[1]) - pad],
                [Math.max(a[0], b[0]) + pad, Math.max(a[1], b[1]) + pad],
              ],
            };
          }
          return Object.assign({}, s, { size: Math.min((s.size || 40) + 40, 260) });
        });
        redraw();
        return;
      }
      if (t.closest('[data-undo]')) {
        strokes.pop();
        redraw();
        return;
      }
      if (t.closest('[data-clear]')) {
        strokes = [];
        redraw();
        return;
      }
      if (t.closest('[data-go]')) {
        go();
        return;
      }
      if (t.closest('[data-exit]')) {
        setPaint(false);
        return;
      }
      if (t.closest('[data-prev]')) {
        goTo(navIdx - 1);
        return;
      }
      if (t.closest('[data-next]')) {
        goTo(navIdx + 1);
        return;
      }
      if (t.closest('[data-strip] img')) {
        goTo(Number(t.dataset.i));
        return;
      }
      if (t.closest('[data-strip]') || t.closest('.cg-lb-nav') || t.closest('[data-count]')) return;
      if (t.closest('.cg-lb-canvas') || t.closest('.cg-lb-tools')) return;
      if (t.closest('[data-close]') || t === box) {
        box.remove();
        window.removeEventListener('keydown', onKey);
        if (opts && typeof opts.onClose === 'function') opts.onClose();
      }
    });

    if (opts && opts.draw) setPaint(true);
  }


  // ------------------------------------------------------------ 详细信息
  async function showInfo(fid, favId) {
    let j;
    try {
      if (favId) {
        // 收藏副本没有 file_id，信息取收藏目录里的 info.json，
        // 字段名对平之后走同一套弹窗，看起来和右边栏那张图的信息一样。
        const r = await fetch(`${API}/api/favorites/info?id=${encodeURIComponent(favId)}`);
        if (!r.ok) throw new Error(await r.text());
        const d = await r.json();
        j = {
          name: d.name || '',
          path: d.source_path || '',
          size: d.bytes || 0,
          created: d.created || 0,
          width: d.width,
          height: d.height,
          summary: d.summary || {},
          panel: d.panel || null,
          has_workflow: !!d.workflow_saved,
          saved_at: d.saved_at,
          note: d.note || '',
          image_path: '',
        };
      } else {
        const r = await fetch(`${API}/api/meta?file_id=${fid}`);
        if (!r.ok) throw new Error(await r.text());
        j = await r.json();
      }
    } catch (e) {
      toast('读不到这张图的信息：' + e.message);
      return;
    }
    const s = j.summary || {};
    const stemOf = (n) => String(n || '').replace(/\\/g, '/').split('/').pop().replace(/\.[^.]+$/, '');
    const resourceBadge = (r) => {
      if (!r || !r.status || r.status === 'ok' || r.status === 'empty') return '';
      if (r.status === 'renamed') {
        return `<div class="cg-res cg-res-renamed">该文件已改名为「${escapeHtml(stemOf(r.resolved))}」（此图为历史记录，参数保持原样）</div>`;
      }
      const sug = Array.isArray(r.suggest) && r.suggest[0] ? r.suggest[0] : '';
      return `<div class="cg-res cg-res-missing">${sug
        ? `该资源已删除或改名，可能是「${escapeHtml(stemOf(sug))}」`
        : '该资源已删除或改名（此图为历史记录，参数保持原样）'}</div>`;
    };
    const loras = (s.loras || []).map((l) =>
      `${escapeHtml(l.name)}（${l.weight ?? '—'}）${resourceBadge(l)}`
    ).join('<br>') || '—';
    const baseCell = `${escapeHtml(s.checkpoint || '—')}${resourceBadge({
      status: s.checkpoint_status,
      resolved: s.checkpoint_resolved,
      suggest: s.checkpoint_suggest,
    })}`;
    const hiresLine = (s.hires_scale && Number(s.hires_scale) > 1.001)
      ? `${Number(s.hires_scale).toFixed(2).replace(/\.?0+$/, '')}× 二次采样 · ${s.hires_steps ?? '—'} 步 · 重绘 ${s.hires_denoise ?? '—'} · ${s.hires_method || '—'}`
      : '';
    // 分块细化（Ultimate SD Upscale）。以前不认这个节点，详情里只剩一行「放大模型 4x-UltraSharp」，
    // 看着像只做了像素超分；其实重绘全靠下面这个节点，采样参数也是它的。
    const tr = s.tiled_refine || null;
    let trLine = '';
    let trSub = '';
    if (tr) {
      const seamOn = tr.seam_fix_mode && tr.seam_fix_mode !== 'None';
      const seam = seamOn
        ? `补缝 ${tr.seam_fix_mode}（重绘 ${tr.seam_fix_denoise ?? '—'}${tr.seam_fix_width ? '，宽 ' + tr.seam_fix_width : ''}）`
        : '不补缝';
      trLine = `分块 ${tr.tile_width}×${tr.tile_height} 逐块重绘 · 重绘幅度 ${tr.denoise ?? '—'} · ${tr.steps ?? '—'} 步 · CFG ${tr.cfg ?? '—'} · ${tr.sampler || '—'}/${tr.scheduler || '—'} · 种子 ${tr.seed ?? '—'}`;
      trSub = `整张画布 ${tr.target || ((j.width || '?') + '×' + (j.height || '?'))} · 分块边距 ${tr.tile_padding ?? '—'} · 边缘羽化 ${tr.mask_blur ?? '—'} · 拼接顺序 ${tr.mode || 'Linear'} · ${seam}`;
    }
    const kb = j.size ? (j.size / 1024 / 1024).toFixed(2) + ' MB' : '—';
    const when = j.created ? new Date(j.created * 1000).toLocaleString() : '—';

    // 面板快照。老图没有这一项，明确说明而不是留空让人猜。
    const pn = j.panel || null;
    let panelRows = '';
    if (pn && pn.entry === 'upscale') {
      // 放大/直连这类图没有档位/预设，按放大自己的字段单列一张表。
      panelRows = `
          <table class="cg-kv cg-kv-panel">
            <tr><th>入口</th><td>${escapeHtml(pn.entry_label || '放大')}</td></tr>
            <tr><th>放大倍率</th><td>${pn.scale ? escapeHtml(pn.scale + '×') : '—'}</td></tr>
            ${pn.source ? `<tr><th>源图</th><td class="cg-pre">${escapeHtml(pn.source)}</td></tr>` : ''}
            <tr><th>做法</th><td class="cg-pre">${escapeHtml(pn.mode || '—')}</td></tr>
            <tr><th>本张种子</th><td>${pn.seed === null || pn.seed === undefined ? '—' : pn.seed}</td></tr>
            ${pn.direct ? '<tr><th>说明</th><td class="cg-pre">面板「系统直连」跑的，没经过本地大模型；提示词、底模、LoRA 都沿用源图那张。</td></tr>' : ''}
          </table>`;
    } else if (pn) {
      // 编辑类入口不注入档位词，别把它显示成"自动"。
      const isEdit = !!pn.entry && pn.entry !== 'draw';
      const lvLine = isEdit
        ? `未注入档位词（${escapeHtml(pn.entry_label || pn.entry)}直接按下方提示词出图）`
        : pn.realism_on === false
        ? '已关闭（三项全部按自动发出）'
        : `${escapeHtml(pn.render_label || '自动')}${pn.render_custom ? '<span class="cg-tag">自定义词</span>' : ''}`
          + ` / ${escapeHtml(pn.face_label || '自动')}${pn.face_custom ? '<span class="cg-tag">自定义词</span>' : ''}`
          + ` / ${escapeHtml(pn.character_label || '自动')}`;
      const downgrade = [];
      if (!isEdit && pn.render_level_requested && pn.render_level_requested !== pn.render_level) {
        downgrade.push(`渲染档请求「${pn.render_level_requested}」→ 实出「${pn.render_level}」`);
      }
      if (!isEdit && pn.face_level_requested && pn.face_level_requested !== pn.face_level) {
        downgrade.push(`五官档请求「${pn.face_level_requested}」→ 实出「${pn.face_level}」`);
      }
      const hiresText = Number(pn.hires_scale) > 1.001
        ? `${escapeHtml(pn.hires_mode_label || pn.hires_mode || '放大')} ${pn.hires_scale}×`
        : '不放大';
      const trig = Array.isArray(pn.trigger_words) ? pn.trigger_words : [];
      const batchTotal = Number(pn.batch_size) || 1;
      const seedModeTag = pn.batch_seed_mode === 'fixed'
        ? '（固定批次）'
        : (pn.random_seed ? '（随机）' : '（固定）');
      const seedText = (pn.seed === null || pn.seed === undefined || pn.seed === '')
        ? '—'
        : `${pn.seed}${seedModeTag}`;
      // 每张都记自己的真实种子，"本张种子"是唯一能单张复现这一张的数字。
      const hasSeed = !(pn.seed === null || pn.seed === undefined || pn.seed === '');
      const seedCell = batchTotal > 1
        ? (pn.batch_index
            ? `${batchTotal} 张 · 本批第 ${pn.batch_index}/${batchTotal} 张 · 本张种子 ${seedText}`
              + (hasSeed ? '<div class="cg-dim">这颗种子只属于这一张，填回输入框即可复现它</div>' : '')
              + (pn.batch_seed !== undefined && String(pn.batch_seed) !== String(pn.seed)
                  ? `<div class="cg-dim">本批起始种子 ${pn.batch_seed}${pn.batch_seed_mode === 'fixed' ? '（后续每张依次 +1）' : ''}</div>`
                  : '')
            : `${batchTotal} 张 · 本批种子 ${seedText}`
              + '<div class="cg-dim">旧记录（早期版本）：整批共用一颗种子，第 2 张起无法用这颗种子单张复现</div>')
        : `1 张 · 种子 ${seedText}`;
      panelRows = `
          <table class="cg-kv cg-kv-panel">
            <tr><th>入口</th><td>${escapeHtml(pn.entry_label || '从零生成')}</td></tr>
            <tr><th>预设</th><td>${pn.preset ? escapeHtml(pn.preset) : '未用预设（面板单次设置）'}</td></tr>
            <tr><th>真人程度</th><td>${lvLine}${downgrade.length ? `<div class="cg-dim">${escapeHtml(downgrade.join('；'))}</div>` : ''}</td></tr>
            <tr><th>放大</th><td>${hiresText}</td></tr>
            <tr><th>张数 / 种子</th><td>${seedCell}</td></tr>
            ${trig.length ? `<tr><th>触发词</th><td class="cg-pre">${escapeHtml(trig.join(', '))}</td></tr>` : ''}
            ${pn.fixed_negative ? `<tr><th>固定负向</th><td class="cg-pre">${escapeHtml(pn.fixed_negative)}</td></tr>` : ''}
            ${Array.isArray(pn.notes) && pn.notes.length ? `<tr><th>说明</th><td class="cg-pre">${pn.notes.map((n) => '· ' + escapeHtml(n)).join('\n')}</td></tr>` : ''}
          </table>`;
    } else {
      panelRows = '<div class="cg-note cg-warn">这张图没有面板快照（早期版本出的图），档位/预设只能从下面的提示词推断。</div>';
    }

    const mask = document.createElement('div');
    // 详情要比大图（9600）和收藏夹面板（9500）都高一档，
    // 否则从收藏夹的「⋯」里点开详情会被收藏面板压住。
    mask.className = 'cg-modal-mask cg-info-mask';
    mask.innerHTML = `
      <div class="cg-modal">
        <header>
          <div>${escapeHtml(j.name)}</div>
          <button class="cg-btn cg-icon" data-close>×</button>
        </header>
        <div class="cg-modal-body">
          <div class="cg-modal-img"><img src="${favId ? API + '/api/favorites/thumb?id=' + encodeURIComponent(favId) : API + '/api/thumb?file_id=' + fid}" alt=""></div>
          ${favId ? `<div class="cg-note">这是收藏夹里的副本，下面记的是收藏那一刻的参数；源图后来改名或删了都不影响这里。</div>` : ''}
          ${favId ? `<div class="cg-fav-infonote"><span data-note-disp>${j.note ? escapeHtml(j.note) : '还没有备注'}</span><button class="cg-btn" data-act="note">${j.note ? '改备注' : '写备注'}</button></div>` : ''}
          ${panelRows}
          <table class="cg-kv">
            <tr><th>文件</th><td>${escapeHtml(j.path || '—')}</td></tr>
            <tr><th>尺寸 / 大小</th><td>${j.width || '?'}×${j.height || '?'} · ${kb}</td></tr>
            <tr><th>生成时间</th><td>${when}</td></tr>
            <tr><th>底模</th><td>${baseCell}</td></tr>
            <tr><th>LoRA</th><td>${loras}</td></tr>
            <tr><th>采样</th><td>种子 ${s.seed ?? '—'} · ${s.steps ?? '—'} 步 · CFG ${s.cfg ?? '—'} · ${escapeHtml(s.sampler || '—')} / ${escapeHtml(s.scheduler || '—')}</td></tr>
            <tr><th>重绘幅度</th><td>${s.denoise ?? '—'}</td></tr>
            <tr><th>原始尺寸</th><td>${escapeHtml(s.size || '—')}${!s.size && tr ? '<div class="cg-dim">输入是一张现成图（不是从零生成），没有原始 latent 尺寸</div>' : ''}</td></tr>
            ${hiresLine ? `<tr><th>放大采样</th><td>${escapeHtml(hiresLine)}</td></tr>` : ''}
            ${s.controlnet ? `<tr><th>ControlNet</th><td>${escapeHtml(s.controlnet)}</td></tr>` : ''}
            ${s.ipadapter ? `<tr><th>参考图(IPAdapter)</th><td>${escapeHtml(s.ipadapter)}</td></tr>` : ''}
            ${s.upscale_model ? `<tr><th>放大模型</th><td>${escapeHtml(s.upscale_model)}${tr ? '<div class="cg-dim">只负责像素放大打底（不重绘），真正的重绘看下面的「分块细化」</div>' : ''}</td></tr>` : (tr ? '<tr><th>放大方式</th><td>原图直接 lanczos 放大（不经像素超分）<div class="cg-dim">不走 4x 像素超分模型，笔触不会被磨平；细节补齐交给下面的「分块细化」</div></td></tr>' : '')}
            ${tr ? `<tr><th>分块细化</th><td>${escapeHtml(trLine)}<div class="cg-dim">${escapeHtml(trSub)}</div></td></tr>` : ''}
            <tr><th>提示词</th><td class="cg-pre">${escapeHtml(s.positive || '—')}${s.inherited_from ? `<div class="cg-dim">提示词继承自源图 ${escapeHtml(s.inherited_from)}（这张是放大/细化，工作流本身不带提示词）</div>` : ''}</td></tr>
            <tr><th>负面词</th><td class="cg-pre">${escapeHtml(s.negative || '—')}${s.inherited_from ? (s.negative ? '<div class="cg-dim">同上，继承自源图</div>' : '<div class="cg-dim">源图本身没有负向词</div>') : ''}</td></tr>
          </table>
          ${j.has_workflow ? '<div class="cg-note">这张图里带着完整工作流，模型可以直接读出来改，不用重做。</div>' : '<div class="cg-note cg-warn">这张图没读到工作流（可能是截图或被压缩过）。</div>'}
        </div>
        <footer>
          <button class="cg-btn" data-act="params">把这些参数写进输入框</button>
          <button class="cg-btn" data-act="edit">指定该图编辑</button>
          <button class="cg-btn" data-act="editpage">到改图页改（Krea2）</button>
          <button class="cg-btn cg-primary" data-close>关闭</button>
        </footer>
      </div>
    `;
    document.body.appendChild(mask);
    mask.addEventListener('click', async (ev) => {
      if (ev.target === mask || ev.target.hasAttribute('data-close')) mask.remove();
      if (ev.target.dataset.act === 'params') {
        const p = [
          `【这张图的生成参数】${j.name}`,
          `路径：${j.path}`,
          `底模：${s.checkpoint || '—'}`,
          `LoRA：${(s.loras || []).map((l) => l.name + ':' + l.weight).join(' | ') || '无'}`,
          `种子：${s.seed ?? '—'}　步数：${s.steps ?? '—'}　CFG：${s.cfg ?? '—'}　采样器：${s.sampler || '—'} / ${s.scheduler || '—'}`,
          `尺寸：${j.width}×${j.height}${s.size ? `（原始 latent：${s.size}）` : ''}`,
          ...(s.hires_scale && Number(s.hires_scale) > 1.001
            ? [`二次采样放大：${s.hires_scale}×，${s.hires_steps ?? '—'} 步，重绘 ${s.hires_denoise ?? '—'}，${s.hires_method || '—'}`]
            : []),
          ...(tr
            ? [`放大方式：${s.upscale_model ? `像素放大打底 ${s.upscale_model}` : '原图直接 lanczos 放大（不经像素超分）'}`, `分块细化：${trLine}；${trSub}`]
            : []),
          `提示词：${s.positive || '—'}`,
          `负面词：${s.negative || '—'}`,
          ``,
          `我的要求：`,
        ].join('\n');
        if (insertToEditor(p)) {
          mask.remove();
          toast('参数已写进输入框');
        } else {
          navigator.clipboard && navigator.clipboard.writeText(p);
          toast('参数已复制到剪贴板');
        }
      }
      if (ev.target.dataset.act === 'note' && favId) {
        const btn = ev.target;
        (async () => {
          const note = await askText('给这张写个备注（留空就清掉）', j.note || '', '比如：这套光影不错', 200);
          if (note === null) return;
          try {
            await favSetNote(favId, note);
            j.note = note;
            const d = mask.querySelector('[data-note-disp]');
            if (d) d.textContent = note || '还没有备注';
            btn.textContent = note ? '改备注' : '写备注';
            toast(note ? '备注已存' : '备注已清空');
          } catch (e) {
            toast(e.message || '备注没存上');
          }
        })();
        return;
      }
      if (ev.target.dataset.act === 'editpage') {
        const p = j.path || '';
        if (favId || !p) {
          toast(favId ? '收藏副本没有源路径，先用「指定该图编辑」落户' : '这张图没有本地路径');
          return;
        }
        mask.remove();
        gotoEditPage({ path: p });
        return;
      }
      if (ev.target.dataset.act === 'edit') {
        if (favId) {
          // 收藏副本的源图可能早就删了，不能拿 source_path 去编辑，先落户成对话文件
          mask.remove();
          toast('先把收藏副本导入成对话文件…');
          favPromote(favId)
            .then((f) => editThis({ file_id: f.file_id, path: f.path || '', name: f.name || j.name }))
            .catch((e) => toast('导入失败：' + e.message));
          return;
        }
        mask.remove();
        // 详情弹窗里的「指定该图编辑」也要落到改图页：当前若是生图身份，跳过去再填。
        if (await routeToPage('edit', { path: j.path, file_id: j.file_id })) return;
        editThis({ path: j.path });
      }
    });
  }

  // ------------------------------------------------------------ 二次确认
  function askConfirm(msg, okText) {
    return new Promise((resolve) => {
      const mask = document.createElement('div');
      mask.className = 'cg-modal-mask';
      // 比收藏夹面板（9500）再高一层，否则从收藏面板里确认删图时框会被盖住点不到
      mask.style.zIndex = '9800';
      mask.innerHTML = `
        <div class="cg-confirm">
          <div class="cg-confirm-msg">${escapeHtml(msg)}</div>
          <div class="cg-confirm-btns">
            <button class="cg-btn" data-no>取消</button>
            <button class="cg-btn cg-danger-solid" data-yes>${escapeHtml(okText || '删除')}</button>
          </div>
        </div>`;
      document.body.appendChild(mask);
      mask.addEventListener('click', (ev) => {
        if (ev.target === mask || ev.target.hasAttribute('data-no')) {
          mask.remove();
          resolve(false);
        } else if (ev.target.hasAttribute('data-yes')) {
          mask.remove();
          resolve(true);
        }
      });
    });
  }

  // ------------------------------------------------------------ 提示条
  let toastTimer = null;
  // ------------------------------------------------------------ 收藏夹（）
  // 收藏 = 把图连同 info.json、workflow.json 一起复制到 ComfyUI助手\favorites\<id>\，
  // 只复制不移动：默认存图文件夹里批量删了，收藏还在；从收藏夹移出也只删副本。
  // mode='albums' 是相册首页（收藏栏卡片），'grid' 是某一栏里的图墙。
  const FAV = {
    list: [],
    ids: new Map(),
    loaded: false,
    groups: [],
    view: 'all',
    mode: 'albums',
    garbage: null,
    q: '',
    picking: false,
    pick: new Set(),
    error: '',
  };

  async function favRefresh() {
    try {
      const r = await fetch(`${API}/api/favorites`, { cache: 'no-store' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const j = await r.json();
      FAV.list = Array.isArray(j.items) ? j.items : [];
      FAV.groups = Array.isArray(j.groups) ? j.groups : [];
      FAV.ids = new Map();
      FAV.list.forEach((x) => {
        if (x.source_file_id) FAV.ids.set(x.source_file_id, x);
      });
      FAV.loaded = true;
      FAV.error = '';
      updateFavBadge();
    } catch (e) {
      // 读失败时保留上一次的列表，绝不把「没读到」渲染成「收藏被清空」。
      FAV.error = '收藏列表没读到（画廊服务可能正在重启）。下面是上次读到的内容，可点重试。';
      try { console.warn('favorites refresh failed:', e); } catch (_) {}
    }
    try {
      const g = await fetch(`${API}/api/favorites/garbage`, { cache: 'no-store' });
      FAV.garbage = g.ok ? await g.json() : null;
    } catch (e) {
      FAV.garbage = null;
    }
  }

  function favFiltered() {
    let list = FAV.list;
    if (FAV.view === '') list = list.filter((x) => !x.group);
    else if (FAV.view !== 'all') list = list.filter((x) => x.group === FAV.view);
    const q = String(FAV.q || '').trim().toLowerCase();
    if (!q) return list;
    return list.filter((x) =>
      // 搜索范围加上提示词正文（索引里的 prompt，来自该条 info.json 的 summary.positive）
      [x.name, x.note, x.group, x.base, x.preset, x.prompt].some((v) => String(v || '').toLowerCase().includes(q))
    );
  }

  async function favSetNote(id, note) {
    const r = await fetch(`${API}/api/favorites/note`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, note }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || '备注没存上');
    await favRefresh();
    return j;
  }

  async function favPromote(favId) {
    const r = await fetch(`${API}/api/favorites/promote`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: favId }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || '导入失败');
    return j;
  }

  async function favAssign(ids, group) {
    const r = await fetch(`${API}/api/favorites/assign`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids, group: group || '' }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || '移动失败');
    await favRefresh();
    return j;
  }

  async function favGroupOp(action, payload) {
    const r = await fetch(`${API}/api/favorites/group/${action}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || '操作失败');
    await favRefresh();
    return j;
  }

  async function favToggle(fid, quiet) {
    const have = FAV.ids.get(fid);
    try {
      if (have) {
        const r = await fetch(`${API}/api/favorites/remove`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ids: [have.id] }),
        });
        if (!r.ok) throw new Error((await r.json()).detail || '移出失败');
        if (!quiet) toast('已从收藏夹移出（原图没动）');
      } else {
        const r = await fetch(`${API}/api/favorites/add`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ file_id: fid }),
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(j.detail || '收藏失败');
        if (!quiet) toast(j.existing ? '这张已经在收藏夹里了' : '已收藏：图 + 信息 + 工作流都复制了一份');
      }
      await favRefresh();
      return !have;
    } catch (e) {
      toast('收藏失败：' + e.message);
      return !!have;
    }
  }

  let favNavEl = null;
  function updateFavBadge() {
    if (!favNavEl) return;
    const n = favNavEl.querySelector('.cg-fav-n');
    if (n) n.textContent = FAV.list.length ? String(FAV.list.length) : '';
  }

  function installFavNav() {
    // 侧栏收起时 Open WebUI 只留图标，所以入口照抄「笔记」那一行的结构，
    // 文字自动跟着收/展，不会在窄条里挤成一团。
    if (favNavEl && favNavEl.tagName === 'A' && document.contains(favNavEl)) {
      updateFavBadge();
      return;
    }
    const stale = document.querySelector('#cg-fav-nav');
    if (stale) stale.remove();
    const notes = document.querySelector('#sidebar-notes-button');
    if (!notes || !notes.parentElement || !notes.parentElement.parentElement) return;
    const wrap = document.createElement('div');
    wrap.className = notes.parentElement.className;
    const btn = document.createElement('a');
    btn.id = 'cg-fav-nav';
    btn.className = notes.className;
    btn.setAttribute('role', 'button');
    btn.setAttribute('aria-label', '收藏夹');
    btn.setAttribute('title', '收藏夹：把图连同信息和完整工作流复制到这里');
    btn.innerHTML = notes.innerHTML;
    Array.from(btn.querySelectorAll('div')).forEach((d) => {
      if ((d.textContent || '').trim() === '笔记' && !d.querySelector('*')) d.textContent = '收藏夹';
    });
    const iconBox = btn.querySelector('div > svg');
    if (iconBox && iconBox.parentElement) iconBox.parentElement.innerHTML = '<span class="cg-fav-ico">★</span>';
    const label = Array.from(btn.querySelectorAll('div')).find((d) => (d.textContent || '').trim() === '收藏夹');
    if (label && !label.querySelector('.cg-fav-n')) {
      const num = document.createElement('span');
      num.className = 'cg-fav-n';
      label.appendChild(num);
    }
    btn.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      // 从侧栏点进来一律回到相册首页；从大图 × 返回时没走这里，所以会留在原来那一栏。
      FAV.mode = 'albums';
      FAV.view = 'all';
      showFavorites();
    });
    wrap.appendChild(btn);
    notes.parentElement.parentElement.insertBefore(wrap, notes.parentElement);
    favNavEl = btn;
    updateFavBadge();
  }

  function favWhen(ts) {
    if (!ts) return '—';
    const d = new Date(Number(ts) * 1000);
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getMonth() + 1}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  async function showFavInfo(id) {
    return showInfo('', id);
  }

  // 新建收藏栏 / 改名的输入框
  function askText(title, value, ph, max) {
    return new Promise((resolve) => {
      const mask = document.createElement('div');
      mask.className = 'cg-modal-mask cg-ask-text';
      mask.style.zIndex = '9800';
      const limit = Number(max) || 40;
      mask.innerHTML = `
        <div class="cg-ask-box">
          <div class="cg-ask-title">${escapeHtml(title)}</div>
          <input type="text" maxlength="${limit}" value="${escapeHtml(value || '')}" placeholder="${escapeHtml(ph || '给这个收藏栏起个名字')}">
          <div class="cg-ask-count" data-count>${String(value || '').length}/${limit}</div>
          <div class="cg-ask-actions">
            <button class="cg-btn" data-no>取消</button>
            <button class="cg-btn cg-primary" data-yes>确定</button>
          </div>
        </div>`;
      document.body.appendChild(mask);
      const input = mask.querySelector('input');
      const count = mask.querySelector('[data-count]');
      // 显示字数，写到上限前能看见还剩多少。
      if (count) {
        const sync = () => {
          const n = input.value.length;
          count.textContent = `${n}/${limit}`;
          count.classList.toggle('cg-ask-count-full', n >= limit);
        };
        input.addEventListener('input', sync);
        sync();
      }
      setTimeout(() => input && input.focus(), 30);
      const done = (val) => {
        mask.remove();
        resolve(val);
      };
      mask.addEventListener('click', (ev) => {
        if (ev.target === mask || ev.target.hasAttribute('data-no')) done(null);
        if (ev.target.hasAttribute('data-yes')) done(input.value.trim());
      });
      input.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') done(input.value.trim());
        if (ev.key === 'Escape') done(null);
      });
    });
  }

  // 收藏卡右下角「更多」：右边栏那张卡的菜单搬过来，去掉「定位对话」，
  // 「删除该图」换成「移出收藏」（收藏里删的只是副本，原图已经不在收藏夹里了）。
  function showFavMenu(anchor, it, mask) {
    closeMenu();
    const mb = mask || maskEl;
    const menu = document.createElement('div');
    menu.className = 'cg-menu cg-fav-menu';
    const cur = it.group || '';
    const rows = [`<button data-act="move" data-group="">${cur === '' ? '● ' : ''}未分组</button>`]
      .concat(
        (FAV.groups || []).map(
          (g) => `<button data-act="move" data-group="${escapeHtml(g)}">${cur === g ? '● ' : ''}${escapeHtml(g)}</button>`
        )
      )
      .join('');
    menu.innerHTML =
      `<div class="cg-menu-lab">移到收藏栏</div>` +
      rows +
      `<button data-act="newgroup" class="cg-fav-newgroup">＋ 新建收藏栏…</button>` +
      `<div class="cg-menu-sep"></div>` +
      `<button data-act="note">${it.note ? '改备注…' : '写备注…'}</button>` +
      `<button data-act="open">打开文件位置</button>` +
      `<button data-act="mask">圈出局部改</button>` +
      `<button data-act="edit">指定该图编辑</button>` +
      (lockReady() ? `<button data-act="face">按这张重画（锁脸）</button>` : ``) +
      `<button data-act="regen">基于这张重出</button>` +
      `<button data-act="info">查看详细信息</button>` +
      `<button data-act="rm" class="cg-danger">移出收藏</button>`;
    document.body.appendChild(menu);
    const r = anchor.getBoundingClientRect();
    const mw = 190;
    const mh = menu.offsetHeight || 280;
    let left = r.right - mw;
    let top = r.bottom + 6;
    if (left < 8) left = 8;
    if (top + mh > window.innerHeight - 8) top = Math.max(8, r.top - mh - 6);
    menu.style.left = left + 'px';
    menu.style.top = top + 'px';
    menuEl = menu;
    menuOpenAt = performance.now();

    menu.addEventListener('click', async (ev) => {
      const act = ev.target.dataset.act;
      if (!act) return;
      const group = ev.target.dataset.group || '';
      closeMenu();
      try {
        if (act === 'move') {
          await favAssign([it.id], group);
          favRender(mb);
          toast(`已移到「${group || '未分组'}」`);
          return;
        }
        if (act === 'newgroup') {
          const name = await askText('新建收藏栏，起个名字（40 字内）', '');
          if (!name) return;
          await favGroupOp('create', { name });
          await favAssign([it.id], name);
          toast(`已建「${name}」并把这张放进去`);
          favRender(mb);
          return;
        }
        if (act === 'note') {
          const note = await askText('给这张写个备注（留空就清掉）', it.note || '', '比如：这套光影不错', 200);
          if (note === null) return;
          await favSetNote(it.id, note);
          favRender(mb);
          toast(note ? '备注已存' : '备注已清空');
          return;
        }
        if (act === 'open') {
          fetch(`${API}/api/favorites/open`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: it.id, part: 'folder' }),
          }).catch(() => {});
          return;
        }
        if (act === 'info') {
          showFavInfo(it.id);
          return;
        }
        if (act === 'rm') {
          const ok = await askConfirm('从收藏夹移出这张？只删收藏里的副本，原图和对话都不动。');
          if (!ok) return;
          const r2 = await fetch(`${API}/api/favorites/remove`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ids: [it.id] }),
          });
          if (!r2.ok) throw new Error('移出失败');
          await favRefresh();
          favRender(mb);
          return;
        }
        if (act === 'mask' || act === 'edit' || act === 'face' || act === 'regen') {
          toast('先把收藏副本导入成对话文件…');
          const f = await favPromote(it.id);
          const item = { file_id: f.file_id, path: f.path || '', name: f.name || it.name };
          // 收藏里的动作同样按身份分流：编辑/局部改去改图页，锁脸/重出回生图页。
          if (await routeToPage(act, item)) return;
          if (act === 'mask') showImage(item, { draw: true });
          if (act === 'edit') editThis(item);
          if (act === 'face') faceRedraw(item);
          if (act === 'regen') regenThis(item);
        }
      } catch (e) {
        toast(e.message || '操作失败');
      }
    });
  }

  // 多选后的「移到收藏栏」：列现有栏 + 当场新建
  function showPickMenu(anchor, ids, mask) {
    closeMenu();
    const mb = mask || maskEl;
    const menu = document.createElement('div');
    menu.className = 'cg-menu cg-fav-menu';
    const rows = [`<button data-act="pick-move" data-group="">未分组</button>`]
      .concat(
        (FAV.groups || []).map(
          (g) => `<button data-act="pick-move" data-group="${escapeHtml(g)}">${escapeHtml(g)}</button>`
        )
      )
      .join('');
    menu.innerHTML =
      `<div class="cg-menu-lab">把 ${ids.length} 张移到</div>` +
      rows +
      `<button data-act="pick-new" class="cg-fav-newgroup">＋ 新建收藏栏…</button>`;
    document.body.appendChild(menu);
    const r = anchor.getBoundingClientRect();
    const mw = 190;
    const mh = menu.offsetHeight || 220;
    menu.style.left = Math.max(8, Math.min(r.left, window.innerWidth - mw - 8)) + 'px';
    menu.style.top = Math.max(8, r.top - mh - 6) + 'px';
    menuEl = menu;
    menuOpenAt = performance.now();
    menu.addEventListener('click', async (ev) => {
      const act = ev.target.dataset.act;
      if (!act) return;
      const group = ev.target.dataset.group || '';
      closeMenu();
      try {
        if (act === 'pick-move') {
          await favAssign(ids, group);
          FAV.pick.clear();
          toast(`已移到「${group || '未分组'}」`);
          favRender(mb);
          return;
        }
        if (act === 'pick-new') {
          const name = await askText('新建收藏栏，起个名字（40 字内）', '');
          if (!name) return;
          await favGroupOp('create', { name });
          const resNew = await favAssign(ids, name);
          FAV.pick.clear();
          // 同样用后端真实的 moved 数，不用请求数。
          const movedN = Array.isArray(resNew && resNew.moved) ? resNew.moved.length : ids.length;
          toast(`已建「${name}」并放进 ${movedN} 张`);
          favRender(mb);
        }
      } catch (e) {
        toast(e.message || '操作失败');
      }
    });
    setTimeout(() => document.addEventListener('click', closeMenu, { once: true }), 0);
  }

  // 相册卡片右上角「⋯」：只管这一栏本身（改名 / 删本栏）。
  function showAlbumMenu(anchor, name) {
    closeMenu();
    const menu = document.createElement('div');
    menu.className = 'cg-menu cg-fav-menu cg-album-menu';
    menu.innerHTML =
      `<div class="cg-menu-lab">收藏栏「${escapeHtml(name)}」</div>` +
      `<button data-act="rename">改名</button>` +
      `<button data-act="del" class="cg-danger">删本栏</button>`;
    document.body.appendChild(menu);
    menuEl = menu;
    menuOpenAt = performance.now();
    const r = anchor.getBoundingClientRect();
    const mw = 156;
    menu.style.left = Math.max(8, Math.min(r.right - mw, window.innerWidth - mw - 8)) + 'px';
    menu.style.top = r.bottom + 6 + 'px';
    menu.addEventListener('click', async (ev) => {
      const act = ev.target.dataset.act;
      if (!act) return;
      closeMenu();
      try {
        if (act === 'rename') {
          const nn = await askText('给收藏栏改名', name);
          if (!nn || nn === name) return;
          await favGroupOp('rename', { from: name, to: nn });
          if (FAV.view === name) FAV.view = nn;
          favRender();
          return;
        }
        if (act === 'del') {
          const n = FAV.list.filter((x) => x.group === name).length;
          const ok = await askConfirm(`删掉收藏栏「${name}」？栏里的 ${n} 张图会回到「未分组」，图本身不删。`);
          if (!ok) return;
          await favGroupOp('delete', { name });
          if (FAV.view === name) {
            FAV.view = 'all';
            FAV.mode = 'albums';
          }
          favRender();
        }
      } catch (e) {
        toast(e.message || '操作失败');
      }
    });
    setTimeout(() => document.addEventListener('click', closeMenu, { once: true }), 0);
  }

  let maskEl = null;

  // 相册卡片里的三张图。索引是倒序（最新在前），取前三张，不够补空槽。
  function favShots(items) {
    const slots = items
      .slice(0, 3)
      .map((x) => `<img src="${API}/api/favorites/thumb?id=${encodeURIComponent(x.id)}" alt="" loading="lazy">`);
    while (slots.length < 3) slots.push('<span class="cg-fav-slot"></span>');
    return slots.join('');
  }

  function favAlbumCard(key, label, items, editable) {
    const on = FAV.mode === 'grid' && String(FAV.view) === String(key);
    return `
      <div class="cg-fav-album${on ? ' cg-on' : ''}" data-album="${escapeHtml(String(key))}" role="button" tabindex="0" title="${escapeHtml(label)}">
        <div class="cg-fav-shots">${favShots(items)}</div>
        <div class="cg-fav-album-side">
          <b class="cg-fav-album-name">${escapeHtml(label)}</b>
          <span class="cg-fav-album-n">${items.length} 张${editable && !items.length ? ' · 空栏' : ''}</span>
          ${editable && !items.length ? '<span class="cg-fav-album-tip">右上 … 可改名或删</span>' : ''}
        </div>
        ${editable ? '<button class="cg-more cg-album-more" data-album-more title="改名 / 删本栏">…</button>' : ''}
      </div>`;
  }

  function favAlbumList() {
    const byGroup = (g) => FAV.list.filter((x) => x.group === g);
    let html =
      favAlbumCard('all', '全部收藏', FAV.list, false) + favAlbumCard('', '未分组', byGroup(''), false);
    (FAV.groups || []).forEach((g) => {
      html += favAlbumCard(g, g, byGroup(g), true);
    });
    html += `<button class="cg-fav-album cg-fav-album-new" data-album-new><span>＋ 新建收藏栏</span></button>`;
    // 收藏图拿去编辑时会复制一份到 uploads；收藏移出后那份副本不会自动消失。
    // 这里只在真有多余副本时露一个清理入口，确认后由后端删文件 + 文件记录。
    const gb = FAV.garbage;
    if (gb && gb.count > 0) {
      const mb = Number(gb.bytes || 0) / 1024 / 1024;
      html += `<button class="cg-fav-garbage" data-clean-now>清理遗留编辑缓存（${gb.count} 个${mb > 0.05 ? ` · ${mb.toFixed(1)} MB` : ''}）</button>`;
    }
    return html;
  }

  function favGridHtml(list) {
    const total = FAV.list.length;
    if (!list.length) {
      const q = String(FAV.q || '').trim();
      if (q) return `<div class="cg-note">没有匹配「${escapeHtml(q)}」的收藏。</div>`;
      return `<div class="cg-note">${
        total
          ? '这个收藏栏里还没有图。在图卡右下角「⋯」里可以「移到收藏栏」。'
          : '还没有收藏。大图上看中哪张，点上面「☆ 收藏」；缩略图右边的「更多」里也有。'
      }</div>`;
    }
    return list
      .map(
        (x) => `
        <div class="cg-fav-cell${FAV.pick.has(x.id) ? ' cg-pick' : ''}" data-id="${escapeHtml(x.id)}" role="button" tabindex="0" title="${escapeHtml(x.name || '')}">
          <span class="cg-fav-thumb"><img src="${API}/api/favorites/thumb?id=${encodeURIComponent(x.id)}" alt="" loading="lazy"><button class="cg-more cg-fav-more" data-more title="更多">⋯</button></span>
          <span class="cg-fav-name">${escapeHtml(x.name || '')}</span>
          ${x.note ? `<span class="cg-fav-note" title="${escapeHtml(x.note)}">${escapeHtml(x.note)}</span>` : ''}
          <span class="cg-fav-meta">${escapeHtml(favWhen(x.saved_at))}${x.group ? ' · ' + escapeHtml(x.group) : ''}${x.has_workflow ? ' · 含工作流' : ''}</span>
        </div>`
      )
      .join('');
  }

  function favRenderPickbar(box) {
    const b = box || maskEl;
    if (!b || !document.contains(b)) return;
    const modal = b.querySelector('.cg-fav-modal');
    if (!modal) return;
    let bar = modal.querySelector('.cg-fav-pickbar');
    if (!FAV.picking) {
      if (bar) bar.remove();
      return;
    }
    if (!bar) {
      bar = document.createElement('div');
      bar.className = 'cg-fav-pickbar';
      modal.appendChild(bar);
    }
    const n = FAV.pick.size;
    bar.innerHTML =
      `<span>已选 <b>${n}</b> 张</span>` +
      `<button class="cg-btn" data-pick-all>全选本栏</button>` +
      `<button class="cg-btn cg-primary" data-pick-move${n ? '' : ' disabled'}>移到收藏栏</button>` +
      `<button class="cg-btn cg-danger" data-pick-rm${n ? '' : ' disabled'}>移出收藏</button>` +
      `<button class="cg-btn" data-pick-cancel>取消</button>`;
  }

  function favRenderGrid(box) {
    const b = box || maskEl;
    if (!b || !document.contains(b)) return;
    const list = favFiltered();
    const g = b.querySelector('[data-grid]');
    if (g) g.innerHTML = favGridHtml(list);
    const t = b.querySelector('.cg-fav-title i');
    if (t) t.textContent = String(list.length);
  }

  function favRender(mask) {
    const box = mask || maskEl;
    if (!box || !document.contains(box)) return;
    const albums = box.querySelector('[data-albums]');
    const tabs = box.querySelector('[data-tabs]');
    const body = box.querySelector('[data-body]');
    const grid = box.querySelector('[data-grid]');
    const total = FAV.list.length;
    box.querySelector('[data-total]').textContent = String(total);
    const errBar = box.querySelector('[data-errorbar]');
    if (errBar) {
      if (FAV.error) {
        errBar.hidden = false;
        errBar.innerHTML =
          `<span class="cg-fav-errmsg">${escapeHtml(FAV.error)}</span>` +
          `<button class="cg-fav-retry" data-fav-retry type="button">重试</button>`;
      } else {
        errBar.hidden = true;
        errBar.innerHTML = '';
      }
    }

    if (FAV.mode === 'albums') {
      albums.style.display = '';
      tabs.style.display = 'none';
      body.style.display = 'none';
      // 相册首页按内容收高，进栏看图时再撑到固定高度
      const modal = box.querySelector('.cg-fav-modal');
      if (modal) modal.classList.add('cg-fav-auto');
      albums.innerHTML = favAlbumList();
      favRenderPickbar(box);
      return;
    }

    albums.style.display = 'none';
    tabs.style.display = '';
    body.style.display = '';
    const modalG = box.querySelector('.cg-fav-modal');
    if (modalG) modalG.classList.remove('cg-fav-auto');
    const list = favFiltered();
    const label = FAV.view === 'all' ? '全部收藏' : FAV.view === '' ? '未分组' : FAV.view;
    const editable = FAV.view !== 'all' && FAV.view !== '';
    tabs.innerHTML =
      `<button class="cg-fav-tab cg-fav-back" data-back>← 收藏栏</button>` +
      `<span class="cg-fav-title">${escapeHtml(label)}<i>${list.length}</i></span>` +
      `<input class="cg-fav-q" data-q placeholder="搜名称 / 备注" value="${escapeHtml(FAV.q || '')}">` +
      `<button class="cg-fav-tabop${FAV.picking ? ' cg-on' : ''}" data-pick>${FAV.picking ? '完成' : '多选'}</button>` +
      (editable
        ? `<span class="cg-fav-tabops"><button class="cg-fav-tabop" data-rename>改名</button><button class="cg-fav-tabop cg-danger" data-deltab>删本栏</button></span>`
        : '');
    grid.innerHTML = favGridHtml(list);
    favRenderPickbar(box);
  }

  async function showFavorites(refreshOnly, preferredId) {
    let mask = document.querySelector('.cg-fav-mask');
    if (mask && refreshOnly) {
      mask.remove();
      mask = null;
    }
    if (mask) {
      mask.remove();
      return;
    }
    await favRefresh();
    maskEl = null;
    mask = document.createElement('div');
    mask.className = 'cg-modal-mask cg-fav-mask';
    mask.innerHTML = `
      <div class="cg-modal cg-fav-modal">
        <header>
          <div>★ 收藏夹 <b data-total>${FAV.list.length}</b> 张</div>
          <span class="cg-fav-dir">${escapeHtml('ComfyUI助手\\favorites')}</span>
          <button class="cg-btn" data-all-open>打开收藏目录</button>
          <button class="cg-btn cg-icon" data-close>×</button>
        </header>
        <div class="cg-fav-errorbar" data-errorbar hidden></div>
        <div class="cg-fav-albums" data-albums></div>
        <div class="cg-fav-tabs" data-tabs></div>
        <div class="cg-fav-body" data-body>
          <div class="cg-fav-grid" data-grid></div>
        </div>
      </div>`;
    document.body.appendChild(mask);
    maskEl = mask;
    favRender(mask);

    mask.querySelector('[data-errorbar]')?.addEventListener('click', async (ev) => {
      const btn = ev.target.closest('[data-fav-retry]');
      if (!btn) return;
      btn.disabled = true;
      const old = btn.textContent;
      btn.textContent = '读取中…';
      await favRefresh();
      favRender(mask);
      if (FAV.error) {
        const b2 = mask.querySelector('[data-fav-retry]');
        if (b2) { b2.disabled = false; b2.textContent = old; }
      }
    });

    // 相册首页：点卡片进栏，卡片⋯改名/删栏，最右一张是新建。
    mask.querySelector('[data-albums]').addEventListener('click', async (ev) => {
      if (ev.target.closest('[data-clean-now]')) {
        const gb = FAV.garbage || { count: 0, bytes: 0 };
        const mb = Number(gb.bytes || 0) / 1024 / 1024;
        const ok = await askConfirm(
          `清理 ${gb.count} 个遗留编辑缓存${mb > 0.05 ? `（约 ${mb.toFixed(1)} MB）` : ''}？这些是收藏移出后留下的副本，删了不影响收藏和对话里的图；如果你正拿其中一张在编辑，先把这轮出完再清。`,
          '清理'
        );
        if (!ok) return;
        try {
          const r = await fetch(`${API}/api/favorites/garbage/clean`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({}),
          });
          const j = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(j.detail || '清理失败');
          toast(`已清理 ${j.count} 个副本${j.freed ? `，释放 ${(j.freed / 1024 / 1024).toFixed(1)} MB` : ''}`);
          await favRefresh();
          favRender(mask);
        } catch (e) {
          toast(e.message);
        }
        return;
      }
      if (ev.target.closest('[data-album-new]')) {
        const name = await askText('新建收藏栏', '');
        if (!name) return;
        try {
          await favGroupOp('create', { name });
          FAV.view = name;
          FAV.mode = 'grid';
          favRender(mask);
        } catch (e) {
          toast(e.message);
        }
        return;
      }
      const more = ev.target.closest('[data-album-more]');
      if (more) {
        ev.stopPropagation();
        showAlbumMenu(more, more.closest('[data-album]').dataset.album);
        return;
      }
      const card = ev.target.closest('[data-album]');
      if (card) {
        FAV.view = card.dataset.album;
        FAV.mode = 'grid';
        FAV.q = '';
        FAV.picking = false;
        FAV.pick.clear();
        favRender(mask);
      }
    });

    mask.querySelector('[data-tabs]').addEventListener('click', async (ev) => {
      if (ev.target.closest('[data-back]')) {
        FAV.mode = 'albums';
        FAV.q = '';
        FAV.picking = false;
        FAV.pick.clear();
        favRender(mask);
        return;
      }
      if (ev.target.closest('[data-pick]')) {
        FAV.picking = !FAV.picking;
        if (!FAV.picking) FAV.pick.clear();
        favRender(mask);
        return;
      }
      if (ev.target.closest('[data-rename]')) {
        if (FAV.view === 'all' || FAV.view === '') return;
        const name = await askText('给收藏栏改名', FAV.view);
        if (!name || name === FAV.view) return;
        try {
          await favGroupOp('rename', { from: FAV.view, to: name });
          FAV.view = name;
          favRender(mask);
        } catch (e) {
          toast(e.message);
        }
        return;
      }
      if (ev.target.closest('[data-deltab]')) {
        if (FAV.view === 'all' || FAV.view === '') return;
        const n = FAV.list.filter((x) => x.group === FAV.view).length;
        const ok = await askConfirm(`删掉收藏栏「${FAV.view}」？栏里的 ${n} 张图会回到「未分组」，图本身不删。`);
        if (!ok) return;
        try {
          await favGroupOp('delete', { name: FAV.view });
          FAV.view = 'all';
          FAV.mode = 'albums';
          favRender(mask);
        } catch (e) {
          toast(e.message);
        }
        return;
      }
    });

    mask.querySelector('[data-grid]').addEventListener('click', (ev) => {
      const more = ev.target.closest('[data-more]');
      if (more) {
        ev.stopPropagation();
        const cell = more.closest('.cg-fav-cell');
        const it = FAV.list.find((x) => x.id === cell.dataset.id);
        if (it) showFavMenu(more, it, mask);
        return;
      }
      const cell = ev.target.closest('.cg-fav-cell');
      if (cell) {
        const id = cell.dataset.id;
        if (FAV.picking) {
          if (FAV.pick.has(id)) FAV.pick.delete(id);
          else FAV.pick.add(id);
          cell.classList.toggle('cg-pick', FAV.pick.has(id));
          favRenderPickbar(mask);
          return;
        }
        const list = favFiltered();
        // 和右边栏一样用全屏大图看；看完关掉大图再回到收藏夹（栏目不丢）。
        mask.remove();
        showImage(
          { id },
          {
            fav: { id, list },
            onClose: () => {
              if (!document.querySelector('.cg-fav-mask')) showFavorites();
            },
          }
        );
      }
    });

    // 搜索框：只重画图墙，别整块重渲染，否则输入焦点会丢
    mask.querySelector('[data-tabs]').addEventListener('input', (ev) => {
      const q = ev.target.closest('[data-q]');
      if (!q) return;
      FAV.q = q.value;
      favRenderGrid(mask);
    });

    // 多选操作条
    mask.addEventListener('click', async (ev) => {
      const t = ev.target;
      if (t.closest('[data-pick-all]')) {
        favFiltered().forEach((x) => FAV.pick.add(x.id));
        favRenderGrid(mask);
        favRenderPickbar(mask);
        return;
      }
      if (t.closest('[data-pick-cancel]')) {
        FAV.picking = false;
        FAV.pick.clear();
        favRender(mask);
        return;
      }
      if (t.closest('[data-pick-rm]')) {
        const ids = Array.from(FAV.pick);
        if (!ids.length) return;
        const ok = await askConfirm(`把选中的 ${ids.length} 张从收藏夹移出？只删收藏里的副本，原图和对话都不动。`);
        if (!ok) return;
        try {
          const r = await fetch(`${API}/api/favorites/remove`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ids }),
          });
          const j = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(j.detail || '移出失败');
          FAV.pick.clear();
          await favRefresh();
          favRender(mask);
          // 用后端真实删掉的条数，避免某张已在别处被删时虚报数量。
          const done = Array.isArray(j.removed) ? j.removed.length : ids.length;
          toast(done === ids.length ? `已移出 ${done} 张` : `已移出 ${done} 张（${ids.length - done} 张已不在收藏里）`);
        } catch (e) {
          toast(e.message);
        }
        return;
      }
      if (t.closest('[data-pick-move]')) {
        const ids = Array.from(FAV.pick);
        if (!ids.length) return;
        showPickMenu(t.closest('[data-pick-move]'), ids, mask);
      }
    });

    mask.querySelector('[data-close]')?.addEventListener('click', () => mask.remove());
    mask.addEventListener('click', (ev) => {
      if (ev.target === mask) mask.remove();
    });
    mask.querySelector('[data-all-open]')?.addEventListener('click', () => {
      fetch(`${API}/api/favorites/open`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ part: 'folder' }),
      }).catch(() => {});
    });
    const onKey = (ev) => {
      if (!document.contains(mask)) {
        window.removeEventListener('keydown', onKey);
        return;
      }
      if (ev.key === 'Escape') {
        // 大图在上面时由大图自己处理，别把底下的收藏面板先关掉
        if (document.querySelector('.cg-lightbox, .cg-info-mask, .cg-ask-text')) return;
        mask.remove();
      }

    };
    window.addEventListener('keydown', onKey);
  }



  function toast(msg) {
    let el = $('#cg-toast');
    if (!el) {
      el = document.createElement('div');
      el.id = 'cg-toast';
      document.body.appendChild(el);
    }
    el.textContent = msg;
    el.classList.add('cg-show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('cg-show'), 2600);
  }

  // ------------------------------------------------------------ 对话内多图双列
  function isChatResultImg(img) {
    if (!img || !img.closest || img.closest('#cg-panel, .cg-lightbox, #cg-toast, #cg-rail')) return false;
    if (img.closest('.chat-user, [data-role="user"], .user-message')) return false;
    const src = img.currentSrc || img.src || '';
    return src.includes('/api/v1/files/');
  }

  function gridContainerFor(img) {
    let node = img;
    for (let depth = 0; depth < 9 && node && node.parentElement; depth++) {
      const parent = node.parentElement;
      const imageChildren = Array.from(parent.children).filter((ch) =>
        ch.querySelector && ch.querySelector('img[src*="/api/v1/files/"]')
      ).length;
      if (imageChildren >= 2) return parent;
      node = parent;
    }
    return null;
  }

  function enhanceChatGrids() {
    const imgs = $$('img').filter(isChatResultImg);
    imgs.forEach(ensurePromptChip);
    const groups = new Map();
    imgs.forEach((img) => {
      const box = gridContainerFor(img);
      if (!box) return;
      if (!groups.has(box)) groups.set(box, []);
      groups.get(box).push(img);
    });
    groups.forEach((groupImgs, box) => {
      if (groupImgs.length >= 2) box.classList.add('cg-chat-grid');
    });
  }

  // ------------------------------------------------------------   图上的「提示词」
  // 出图后模型不再在回复里复述提示词，改由图片自己带：右下角一个小标签，
  // 点开懒加载 /api/meta（只读一次、缓存住），显示中文摘要 + 实际正向词 + 反向词。
  const PTAG_CACHE = new Map();
  let ptagWin = null;

  function ptagFileId(img) {
    const src = img.currentSrc || img.src || '';
    const m = src.match(/\/api\/v1\/files\/([^/?#]+)/);
    return m ? m[1] : '';
  }

  function ptagEsc(ev) {
    if (ev.key === 'Escape') closePtagWin();
  }

  function closePtagWin() {
    if (ptagWin && ptagWin.parentNode) ptagWin.parentNode.removeChild(ptagWin);
    ptagWin = null;
    document.removeEventListener('keydown', ptagEsc, true);
  }

  function ptagHtml(meta) {
    const s = meta.summary || {};
    const pn = meta.panel || {};
    const cn = String(pn.prompt_cn || '').trim();
    const pos = String(s.positive || '').trim();
    const neg = String(s.negative || '').trim();
    const bits = [];
    if (s.checkpoint) bits.push('底模 ' + escapeHtml(s.checkpoint));
    if (s.tiled_refine) {
      // 分块细化的采样参数不来自 KSampler，标注一下，避免把细化参数误当成出图参数
      const t = s.tiled_refine;
      bits.push('分块细化 ' + escapeHtml(`${t.tile_width}×${t.tile_height} 重绘 ${t.denoise ?? '—'} · ${t.steps ?? '—'} 步`));
    }
    const loras = (s.loras || []).map((l) => l && l.name).filter(Boolean);
    if (loras.length) bits.push('LoRA ' + escapeHtml(loras.join('、')));
    let h = '';
    if (cn) h += `<div class="cg-pwin-sec"><b>中文摘要</b><p>${escapeHtml(cn)}</p></div>`;
    const inh = s.inherited_from ? `这张是放大/细化，提示词继承自源图 ${s.inherited_from}` : '';
    h += pos
      ? `<div class="cg-pwin-sec"><b>正向提示词</b>${inh ? `<p class="cg-pwin-dim">${escapeHtml(inh)}</p>` : ''}<p class="cg-pwin-pre">${escapeHtml(pos)}</p></div>`
      : `<div class="cg-pwin-sec"><b>正向提示词</b><p class="cg-pwin-dim">${
          meta.has_workflow
            ? '这张是放大/细化步骤，工作流本身就没有提示词（提示词在源图上，源图找得到时会自动借过来）'
            : '这张图里没有可读的工作流（旧图或被裁掉元数据）'
        }</p></div>`;
    if (neg) h += `<div class="cg-pwin-sec"><b>反向提示词</b><p class="cg-pwin-pre">${escapeHtml(neg)}</p></div>`;
    h += `<div class="cg-pwin-foot"><span>${bits.join(' · ')}</span>${pos ? '<button type="button" class="cg-pwin-copy">复制正向词</button>' : ''}</div>`;
    return h;
  }

  function openPtagWin(fid) {
    closePtagWin();
    ptagWin = document.createElement('div');
    ptagWin.className = 'cg-pwin-mask';
    ptagWin.innerHTML =
      '<div class="cg-pwin"><div class="cg-pwin-head">本次绘图提示词' +
      '<button type="button" class="cg-pwin-x" aria-label="关闭">×</button></div>' +
      '<div class="cg-pwin-body"><span class="cg-pwin-load">正在读取这张图的参数…</span></div></div>';
    document.body.appendChild(ptagWin);
    document.addEventListener('keydown', ptagEsc, true);
    ptagWin.addEventListener('click', (ev) => {
      if (ev.target === ptagWin) closePtagWin();
    });
    const x = ptagWin.querySelector('.cg-pwin-x');
    if (x) x.addEventListener('click', closePtagWin);
    const body = ptagWin.querySelector('.cg-pwin-body');
    const paint = (meta) => {
      if (!body) return;
      body.innerHTML = ptagHtml(meta);
      const cp = body.querySelector('.cg-pwin-copy');
      if (cp) {
        cp.addEventListener('click', () => {
          const t = String((meta.summary || {}).positive || '');
          const done = () => {
            cp.textContent = '已复制';
            setTimeout(() => {
              cp.textContent = '复制正向词';
            }, 1400);
          };
          try {
            if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(t).then(done, done);
            else done();
          } catch (e) {
            done();
          }
        });
      }
    };
    const hit = PTAG_CACHE.get(fid);
    if (hit) {
      paint(hit);
      return;
    }
    fetch(`${API}/api/meta?file_id=${encodeURIComponent(fid)}`, { cache: 'no-store' })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`接口返回 ${r.status}`))))
      .then((meta) => {
        PTAG_CACHE.set(fid, meta);
        paint(meta);
      })
      .catch((err) => {
        if (body) body.innerHTML = `<span class="cg-pwin-err">读不到这张图的提示词：${escapeHtml(err.message || '未知错误')}</span>`;
      });
  }

  function ensurePromptChip(img) {
    if (!img || img.dataset.cgPtag) return;
    const fid = ptagFileId(img);
    if (!fid) return;
    img.dataset.cgPtag = '1';
    const host = img.closest('a') || img.parentElement;
    if (!host) return;
    host.classList.add('cg-ptag-host');
    const chip = document.createElement('span');
    chip.className = 'cg-ptag';
    chip.setAttribute('role', 'button');
    chip.setAttribute('title', '查看这次出图用的提示词');
    chip.textContent = '提示词';
    chip.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      openPtagWin(fid);
    });
    host.appendChild(chip);
  }

  // ------------------------------------------------------------ 进度条（不吃本地大模型算力）
  // 点发送的瞬间就在输入栏上方亮一条状态，先用本地时间推「理解需求」阶段，
  // 再把 3030 端口的 /api/progress（读本地任务文件 + 问一次 ComfyUI 队列）接上来，
  // 出图时显示采样步数。整条链路只在页面里跑，不喊大模型。
  const PROG = {
    sentAt: 0, timer: 0, poll: 0, stopAt: 0, mode: '', hiding: false, idle: 0, rejectTs: 0,
    // 一批多张时记住批次号，第 1 张跑完不收条，继续跟同一批后面的张数
    batchId: '', batchDone: 0,
    // 点了「停止」先记一下，等真实终态回来再给结论，别一句话都不说就消失
    stopReq: false, stopGuard: 0, stopReqPolls: 0,
  };

  function progBox() {
    let el = $('#cg-prog');
    if (el) return el;
    el = document.createElement('div');
    el.id = 'cg-prog';
    el.innerHTML =
      '<div class="cg-prog-main">' +
      '<span class="cg-prog-dot"></span>' +
      '<span class="cg-prog-text"></span>' +
      '<span class="cg-prog-clock"></span>' +
      '</div>' +
      '<div class="cg-prog-bar"><i></i></div>' +
      '<div class="cg-prog-sub"></div>';
    document.body.appendChild(el);
    return el;
  }

  function progPaint(text, sub, percent, kind) {
    const el = progBox();
    el.classList.add('cg-on');
    el.classList.toggle('cg-indet', percent == null);
    el.classList.toggle('cg-done', kind === 'done');
    el.classList.toggle('cg-err', kind === 'err');
    el.classList.toggle('cg-warn', kind === 'warn');
    el.querySelector('.cg-prog-text').textContent = text;
    el.querySelector('.cg-prog-sub').textContent = sub || '';
    if (percent != null) el.querySelector('.cg-prog-bar > i').style.width = Math.max(0, Math.min(100, percent)) + '%';
    else el.querySelector('.cg-prog-bar > i').style.width = '';
  }

  function progClock() {
    const el = $('#cg-prog');
    if (!el || !PROG.sentAt) return;
    const s = (Date.now() - PROG.sentAt) / 1000;
    el.querySelector('.cg-prog-clock').textContent = s < 60 ? s.toFixed(1) + 's' : Math.floor(s / 60) + 'm' + Math.round(s % 60) + 's';
  }

  function progHide(delay) {
    if (PROG.hiding) return; // 反复调用不要互相取消，否则永远收不起来
    PROG.hiding = true;
    clearTimeout(PROG.stopAt);
    PROG.stopAt = setTimeout(() => {
      const el = $('#cg-prog');
      if (el) el.classList.remove('cg-on', 'cg-indet', 'cg-done', 'cg-err', 'cg-warn');
      clearInterval(PROG.timer);
      clearInterval(PROG.poll);
      clearTimeout(PROG.stopGuard);
      PROG.timer = PROG.poll = 0;
      PROG.sentAt = 0;
      PROG.mode = '';
      PROG.idle = 0;
      PROG.batchId = '';
      PROG.batchDone = 0;
      PROG.stopReq = false;
      PROG.stopReqPolls = 0;
      PROG.hiding = false;
    }, delay == null ? 900 : delay);
  }

  function progStart() {
    clearTimeout(PROG.stopAt);
    clearTimeout(PROG.stopGuard);
    clearInterval(PROG.timer);
    clearInterval(PROG.poll);
    PROG.hiding = false;
    PROG.sentAt = Date.now();
    PROG.mode = 'think';
    PROG.idle = 0;
    PROG.batchId = '';
    PROG.batchDone = 0;
    PROG.stopReq = false;
    PROG.stopReqPolls = 0;
    progPaint('已收到，正在理解需求…', '本地模型在把需求写成提示词，这一步不占显卡', null);
    progClock();
    PROG.timer = setInterval(progClock, 200);
    PROG.poll = setInterval(progPoll, 700);
    setTimeout(progPoll, 260);
  }

  // 这一轮对话已经结束却没有出图任务，尽量说清是为什么
  function progNoJobReason() {
    let txt = '';
    // Open WebUI 的消息节点没有稳定的 data 属性，按优先级找最后一条助手消息
    const sels = ['.chat-assistant', '[data-message-id]', '[id^="message-"]'];
    for (let k = 0; k < sels.length && !txt; k++) {
      try {
        const all = document.querySelectorAll(sels[k]);
        if (all.length) txt = String(all[all.length - 1].innerText || '').slice(-2000);
      } catch (e) {
        txt = '';
      }
    }
    if (/跨架构|拦截|被拒|拒绝原因/.test(txt)) return '画图请求被拦截，具体原因写在对话里';
    if (/不支持|无法|失败|报错/.test(txt)) return '这次没画出来，原因写在对话里';
    return '按普通对话处理了，没有提交画图任务';
  }

  // 判断这一轮是否还在生成：Open WebUI 生成中会挂一个可见的「停止」按钮，生成结束就撤掉
  function progGenerating() {
    const bs = document.querySelectorAll('button');
    for (let i = 0; i < bs.length; i++) {
      const b = bs[i];
      const label = String(b.getAttribute('aria-label') || b.title || '').trim();
      if (!/^(停止|stop|stop generating)$/i.test(label)) continue;
      if (b.offsetParent) return true;
    }
    return false;
  }

  async function progPoll() {
    if (!PROG.sentAt || PROG.hiding || PROG.mode === 'demo') return;
    const sentUnix = PROG.sentAt / 1000;
    const waited = (Date.now() - PROG.sentAt) / 1000;
    let d = null;
    try {
      const r = await fetch(API + '/api/progress', { cache: 'no-store' });
      d = await r.json();
    } catch (e) {
      d = null;
    }
    try {
    // 一批多张是逐张提交的，第 2 张起 submitted_at 会变、prompt_id 也变；
    // 先按批次号认（同一批就继续跟），没有批次号才退回原来的时间窗判断。
    const rawJob = d && d.job ? d.job : null;
    const jobBatch = rawJob ? String(rawJob.batch_id || '') : '';
    const job =
      rawJob && ((jobBatch && jobBatch === PROG.batchId) || Number(rawJob.submitted_at || 0) >= sentUnix - 4)
        ? rawJob
        : null;

    if (!job) {
      if (PROG.stopReq) {
        // 刚点停止时任务文件可能正在被重写、也可能这一轮本来就没有出图任务，
        // 先别急着下结论，连续两轮都没任务再说"只是把回答截断了"。
        PROG.stopReqPolls += 1;
        if (PROG.stopReqPolls >= 2) {
          progPaint('已停止', '这一轮没有出图任务，只是把回答截断了', null, 'warn');
          progHide(1400);
          return;
        }
        progPaint('正在停止…', '已发出停止；等 ComfyUI 收尾会把结果告诉你', null);
        return;
      }
      // 还没有出图任务：可能还在写提示词，也可能这一轮根本不会出图（被拦截、报错、纯聊天）
      const generating = progGenerating();
      PROG.idle = generating ? 0 : PROG.idle + 1;
      if (!generating && PROG.idle >= 3 && waited > 10) {
        // 回复都结束了还没提交任务，说明这一轮不会有图，别让进度条一直空转
        progPaint('这次没有出图', progNoJobReason(), null, 'warn');
        progHide(3000);
      } else if (waited > 150) {
        progPaint('这次没有出图任务', '按普通对话处理，进度条收起', null, 'warn');
        progHide(2600);
      } else if (waited > 45) {
        progPaint('还在生成提示词…', '本地模型思考中，超过 2 分钟多半是模型忙或被别的请求占用', null, 'warn');
      } else if (waited > 12) {
        progPaint('正在生成提示词…', '本地模型思考中，通常 10~40 秒；提示词一好就提交给 ComfyUI', null);
      }
      return;
    }

    const st = String(job.status || '');
    const pct = Number(job.progress || 0);
    // 兜底：任务记录长时间不更新、这一轮对话也已经结束，说明不会再推进了，先把黑条收掉
    const staleSec = Date.now() / 1000 - Number(job.updated_at || 0);
    if (staleSec > 60 && !progGenerating()) {
      progPaint('进度记录停更了', '这次任务没收到收尾信号；图片若已经出来会照常显示', null, 'warn');
      progHide(3000);
      return;
    }
    if (st === 'rejected') {
      // 拦截（跨架构等）：工具已经明确说这轮不会出图，直接把进度条收掉，不等对话结束
      // 时间窗收紧到 1 秒：避免把上一条请求留下的拦截记录算到这一轮头上
      if (PROG.rejectTs !== job.submitted_at && Number(job.submitted_at || 0) >= sentUnix - 1) {
        PROG.rejectTs = job.submitted_at;
        progPaint('这次没有出图', String(job.reason || '画图请求被拦截，原因写在对话里'), null, 'warn');
        progHide(2800);
      }
      return;
    }
    if (PROG.stopReq) {
      // 停止按钮不再只是"把条收起来"，要分清三种情形告诉用户发生了什么
      if (st === 'cancelled') {
        progPaint('已停止，这张没有保存', 'ComfyUI 任务已取消；想重出再发一次消息', 100, 'warn');
        progHide(2400);
        return;
      }
      if (st === 'success') {
        progPaint('停止前这张已经跑完了，图片保留', '采样在点停止之前就结束了，图会照常出现在对话里', 100, 'done');
        progHide(2400);
        return;
      }
      if (st === 'error' || st === 'timeout') {
        progPaint('已停止', st === 'timeout' ? '等待超时，图可能还会进图库' : '出图中断，原因写在对话里', null, 'warn');
        progHide(2400);
        return;
      }
      progPaint(
        '正在停止：已通知 ComfyUI 取消',
        '这张图不会保存；如果刚好在点停止前跑完，会照常保留',
        pct || null
      );
      return;
    }
    if (st === 'success') {
      const bi = Math.max(1, Number(job.batch_index || 1));
      const bt = Math.max(1, Number(job.batch_total || 1));
      if (bt > 1) {
        PROG.batchId = String(job.batch_id || PROG.batchId || '');
        const used = Math.round(Number(job.seconds || 0));
        if (bi < bt) {
          // 这一批还没跑完：不收条，只把文案推进到下一张
          PROG.batchDone = Math.max(PROG.batchDone, bi);
          clearTimeout(PROG.stopAt);
          PROG.stopAt = 0;
          PROG.hiding = false;
          progPaint(
            '第 ' + bi + '/' + bt + ' 张完成' + (used ? '（' + used + ' 秒）' : '') + '，接着跑第 ' + (bi + 1) + ' 张…',
            '这批要出 ' + bt + ' 张，逐张提交，最后一张出来才收进度条',
            Math.round((bi / bt) * 100)
          );
          return;
        }
        const totalSec = Math.round((Date.now() - PROG.sentAt) / 1000);
        progPaint(
          '本批 ' + bt + ' 张全部出完，正在放回对话…',
          '总用时约 ' + totalSec + ' 秒，进度条即将收起',
          100,
          'done'
        );
        progHide(1400);
        return;
      }
      progPaint('出图完成，正在放回对话…', '用时 ' + Math.round(Number(job.seconds || 0)) + ' 秒', 100, 'done');
      progHide(1400);
    } else if (st === 'error' || st === 'cancelled' || st === 'timeout') {
      const label = st === 'cancelled' ? '任务被取消' : st === 'timeout' ? '等待超时' : '出图报错';
      const bt = Math.max(1, Number(job.batch_total || 1));
      const bi = Math.max(1, Number(job.batch_index || 1));
      const where = bt > 1 ? '第 ' + bi + '/' + bt + ' 张' : '';
      progPaint(
        (where ? where + '：' : '') + label,
        st === 'error' ? '具体原因会写在对话里' : '可以按 2 关掉服务再重开试试',
        pct || null,
        'err'
      );
      progHide(6000);
    } else if (st === 'finishing') {
      const bt = Math.max(1, Number(job.batch_total || 1));
      const bi = Math.max(1, Number(job.batch_index || 1));
      progPaint((bt > 1 ? '第 ' + bi + '/' + bt + ' 张：' : '') + '采样完成，正在解码并保存图片…', '马上就好', 100);
    } else if (st === 'running') {
      const val = Number(job.progress_value || 0);
      const max = Number(job.progress_max || 0);
      const bt = Math.max(1, Number(job.batch_total || 1));
      const bi = Math.max(1, Number(job.batch_index || 1));
      // 分块细化（UltimateSDUpscale）：每块都从 1 重新数步数，tile_index/tile_total 是第几块/共几块
      const tt = Math.max(0, Number(job.tile_total || 0));
      const ti = Math.max(1, Number(job.tile_index || 1));
      const tiled = tt > 1;
      const overall = tiled
        ? Math.max(0, Math.min(100, Number.isFinite(Number(job.progress)) ? Number(job.progress) : Math.round((((ti - 1) + (max ? val / max : 0)) / tt) * 100)))
        : pct;
      let head = '';
      if (bt > 1) head += '第 ' + bi + '/' + bt + ' 张 · ';
      if (tiled) head += '第 ' + ti + '/' + tt + ' 张 · ';
      const text = max
        ? head + (tiled ? '采样中 ' : 'ComfyUI 采样中 ') + val + '/' + max + '（' + overall + '%）'
        : head + (tiled ? '采样中…' : 'ComfyUI 正在执行工作流…');
      // 预计剩余：分块时按整张图的整体进度算，比按单块步数算准
      let eta = 0;
      if (max) {
        const startSec = Number(job.submitted_at || 0) || PROG.sentAt / 1000;
        const elapsed = Math.max(0.1, Date.now() / 1000 - startSec);
        const frac = tiled ? ((ti - 1) + val / max) / tt : val / max;
        if (frac > 0.03) eta = Math.round((elapsed * (1 - frac)) / frac);
      }
      let sub;
      if (tiled) {
        sub = '整张分 ' + tt + ' 块逐块采样（含补缝），已完成 ' + (ti - 1) + ' 块';
      } else if (bt > 1) {
        sub = '这批共 ' + bt + ' 张，已完成 ' + (bi - 1) + ' 张';
      } else {
        sub = '显卡满负荷跑，别关面板';
      }
      progPaint(text, eta > 0 && eta < 1800 ? '按当前速度还要约 ' + eta + ' 秒' : sub, overall);
    } else {
      // queued / 刚提交
      const ahead = (d.running || []).length ? '显卡正忙着别的任务，' : '';
      const bt = Math.max(1, Number(job.batch_total || 1));
      const bi = Math.max(1, Number(job.batch_index || 1));
      const where = bt > 1 ? '第 ' + bi + '/' + bt + ' 张已提交，' : '已提交 ComfyUI，';
      progPaint(where + '排队等待显存…', ahead + '轮到自己就开始采样', null);
    }
    } catch (e) {
      // 进度条只是提示，任何异常都不能影响主流程
    }
  }

  // 面板的输入框是 tiptap 的 contenteditable（id=chat-input），不是 textarea
  function isComposer(node) {
    if (!node || !node.tagName) return false;
    if (node.id === 'chat-input') return true;
    if (node.tagName === 'TEXTAREA') return /chat-input/i.test(String(node.id || ''));
    if (node.isContentEditable && node.closest && node.closest('#chat-input')) return true;
    return false;
  }

  function composerText(node) {
    if (!node) return '';
    if (node.tagName === 'TEXTAREA' || node.tagName === 'INPUT') return String(node.value || '');
    return String(node.innerText || node.textContent || '');
  }

  function hookProgress() {
    document.addEventListener(
      'keydown',
      (ev) => {
        if (ev.key !== 'Enter' || ev.shiftKey || ev.isComposing || ev.ctrlKey) return;
        if (!isComposer(ev.target)) return;
        if (!composerText(ev.target).trim()) return;
        progStart();
      },
      true
    );
    document.addEventListener(
      'click',
      (ev) => {
        const btn = ev.target && ev.target.closest ? ev.target.closest('button') : null;
        if (!btn) return;
        const sig = ((btn.id || '') + ' ' + (btn.getAttribute('aria-label') || '') + ' ' + (btn.title || '')).toLowerCase();
        if (!/send-message|send message|发送/.test(sig)) return;
        const ta = $('#chat-input') || $('textarea');
        if (composerText(ta).trim()) progStart();
      },
      true
    );
    // 点「停止生成」就把进度条收掉
    document.addEventListener(
      'click',
      (ev) => {
        const btn = ev.target && ev.target.closest ? ev.target.closest('button') : null;
        if (!btn) return;
        const sig = ((btn.id || '') + ' ' + (btn.getAttribute('aria-label') || '') + ' ' + (btn.title || '')).toLowerCase();
        if (/stop|停止/.test(sig) && PROG.sentAt) {
          // 先记下"用户点了停止"，由下一次轮询按任务真实状态给结论：
          // 真取消了 / 图早就跑完了保留 / 只是文字被截断，三种说法不一样。
          PROG.stopReq = true;
          PROG.stopReqPolls = 0;
          clearTimeout(PROG.stopAt);
          PROG.stopAt = 0;
          PROG.hiding = false;
          progPaint('正在停止…', '已发出停止；等 ComfyUI 收尾会把结果告诉你', null);
          clearTimeout(PROG.stopGuard);
          PROG.stopGuard = setTimeout(() => {
            if (PROG.stopReq && PROG.sentAt && !PROG.hiding) {
              progPaint('已停止', '没等到任务收尾信号，进度条先收起', null, 'warn');
              progHide(1200);
            }
          }, 8000);
        }
      },
      true
    );

    // 预览用：地址后面加 ?cgprog=demo 就能把三个阶段演一遍，不产生任何出图任务
    if (/[?&]cgprog=demo/.test(location.search)) {
      setTimeout(() => {
        progStart();
        PROG.mode = 'demo';
        clearInterval(PROG.poll);
      }, 500);
      setTimeout(() => progPaint('ComfyUI 采样中 12/30（40%）', '按当前速度还要约 22 秒', 40), 2600);
      setTimeout(() => progPaint('采样完成，正在解码并保存图片…', '马上就好', 100), 5200);
      setTimeout(() => {
        progPaint('出图完成，正在放回对话…', '用时 128.8 秒', 100, 'done');
        progHide(1500);
      }, 6600);
    }
  }

  // ------------------------------------------------------------ 生命周期
  function tick() {
    load();
    enhanceChatGrids();
    installFavNav();
  }

  function hookHistory() {
    ['pushState', 'replaceState'].forEach((fn) => {
      const orig = history[fn];
      history[fn] = function () {
        const r = orig.apply(this, arguments);
        setTimeout(tick, 120);
        return r;
      };
    });
    window.addEventListener('popstate', () => setTimeout(tick, 120));
  }

  // ------------------------------------------------------------   存储清理
  // 原则：孤儿/成品/参考图只扫描、勾选、二次确认后才删；只有 temp 旧文件可一键清。
  const STORE = {
    scan: null, zone: 'output', files: [], filesTotal: 0, filesLoaded: false,
    orphPick: new Set(), filePick: new Set(), logPick: new Set(),
    showUnattached: false, busy: false,
  };
  const FILE_RENDER_CAP = 120;

  function fmtBytes(b) {
    b = Number(b) || 0;
    if (b >= 1073741824) return (b / 1073741824).toFixed(2) + ' GB';
    if (b >= 1048576) return (b / 1048576).toFixed(1) + ' MB';
    return Math.max(0.1, b / 1024).toFixed(0) + ' KB';
  }
  function fmtTs(ts) {
    ts = Number(ts) || 0;
    if (!ts) return '';
    if (ts < 1e11) ts *= 1000;
    const d = new Date(ts), p = (n) => String(n).padStart(2, '0');
    return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  }
  async function storeJSON(url, opts) {
    const r = await fetch(url, opts);
    if (!r.ok) {
      let msg = 'HTTP ' + r.status;
      try { const j = await r.json(); if (j.detail) msg = j.detail; } catch (e) {}
      throw new Error(msg);
    }
    return r.json();
  }

  function openStorage() {
    closeStorage();
    const mask = document.createElement('div');
    mask.className = 'cg-store-mask';
    mask.id = 'cg-store-mask';
    mask.innerHTML = `
      <div class="cg-store" role="dialog" aria-label="存储清理">
        <header class="cg-store-head">
          <div class="cg-store-title">存储清理</div>
          <button class="cg-btn cg-icon" data-act="close" title="关闭">×</button>
        </header>
        <div class="cg-store-body" id="cg-store-body">
          <div class="cg-store-loading">正在统计磁盘占用…</div>
        </div>
      </div>`;
    document.body.appendChild(mask);
    mask.addEventListener('click', (e) => {
      if (e.target === mask || e.target.closest('[data-act="close"]')) closeStorage();
    });
    mask.addEventListener('change', onStoreChange);
    mask.addEventListener('click', onStoreClick);
    loadScan();
  }
  function closeStorage() {
    const m = $('#cg-store-mask');
    if (m) m.remove();
  }

  async function loadScan() {
    const body = $('#cg-store-body');
    try {
      STORE.scan = await storeJSON(`${API}/api/maintenance/scan`);
      STORE.orphPick = new Set(STORE.scan.orphans.map((x) => x.id));
      STORE.logPick = new Set();
      renderStore();
      loadFiles(STORE.zone);
    } catch (e) {
      if (body) body.innerHTML = `<div class="cg-store-err">扫描失败：${escapeHtml(e.message)}<br>确认画廊服务（3030）在运行后重开。</div>`;
    }
  }

  function usageCard(label, st, hint) {
    return `<div class="cg-use-card" title="${escapeHtml(hint || '')}">
      <div class="cg-use-label">${label}</div>
      <div class="cg-use-bytes">${fmtBytes(st.bytes)}</div>
      <div class="cg-use-n">${st.count} 个文件</div>
    </div>`;
  }

  function orphanRow(x) {
    const where = x.chat_alive === false
      ? '所属会话已删除'
      : (x.chat_id ? '会话 ' + x.chat_id.slice(0, 8) : '未归属上传');
    return `<label class="cg-orph-row">
      <input type="checkbox" data-orph="${x.id}" ${STORE.orphPick.has(x.id) ? 'checked' : ''}>
      <img class="cg-orph-thumb" src="${API}${x.thumb}" alt="" loading="lazy">
      <span class="cg-orph-meta">
        <span class="cg-orph-name" title="${escapeHtml(x.name)}">${escapeHtml(x.name)}</span>
        <span class="cg-orph-sub">${fmtBytes(x.size)} · ${fmtTs(x.created)} · ${escapeHtml(where)}</span>
      </span>
    </label>`;
  }

  function renderStore() {
    const s = STORE.scan;
    const body = $('#cg-store-body');
    if (!body || !s) return;
    const freeGB = s.disk.free / 1073741824;
    const diskWarn = freeGB < 20;
    const orphN = s.orphans.length;
    const unattN = s.unattached.length;
    const pickedN = STORE.orphPick.size;
    const logBytes = s.logs.reduce((a, x) => a + x.bytes, 0);

    body.innerHTML = `
      ${diskWarn ? `<div class="cg-disk-warn">C 盘剩余 ${freeGB.toFixed(1)} GB，低于 20 GB，建议清理成品或旧副本。</div>` : ''}
      <div class="cg-use-grid">
        ${usageCard('成品 output', s.dirs.output, 'ComfyUI 输出原件，删除不影响对话里已发送的图')}
        ${usageCard('对话副本 uploads', s.dirs.uploads, '被消息引用的图，删了对话会裂图；只有孤儿可清')}
        ${usageCard('参考图 input', s.dirs.input, '拖入 ComfyUI 的输入参考图')}
        ${usageCard('临时 temp', s.dirs.temp, '中间文件，可安全清理 24 小时前的残留')}
        ${usageCard('缩略图缓存', s.dirs.cache, '画廊缩略图，删除后会自动重建')}
      </div>

      <section class="cg-sec">
        <div class="cg-sec-head">
          <b>孤儿文件</b>
          <span class="cg-sec-hint">有会话归属、但已不在任何对话消息里。删除前会把清单备份到 out 目录。</span>
        </div>
        <div class="cg-sec-actions">
          <button class="cg-btn" data-act="orph-all" ${orphN ? '' : 'disabled'}>全选孤儿</button>
          <button class="cg-btn cg-danger" data-act="orph-del" ${pickedN ? '' : 'disabled'}>删除选中（${pickedN}）</button>
          ${unattN ? `<button class="cg-btn" data-act="toggle-unattached">${STORE.showUnattached ? '收起' : '查看'}未归属上传（${unattN}）</button>` : ''}
        </div>
        <div class="cg-orph-list">
          ${orphN ? s.orphans.map(orphanRow).join('') : '<div class="cg-store-empty">没有孤儿文件。</div>'}
        </div>
        ${STORE.showUnattached && unattN ? `
          <div class="cg-sec-sub">未归属上传（可能是输入框里传了但没发出的图，默认不选）</div>
          <div class="cg-orph-list">${s.unattached.map(orphanRow).join('')}</div>` : ''}
      </section>

      <section class="cg-sec">
        <div class="cg-sec-head">
          <b>临时文件与日志</b>
          <span class="cg-sec-hint">temp 当前 ${fmtBytes(s.dirs.temp.bytes)}；日志共 ${fmtBytes(logBytes)}（正在写入的会自动跳过）。</span>
        </div>
        <div class="cg-sec-actions">
          <button class="cg-btn" data-act="temp-clean">清理 24 小时前的 temp</button>
          <button class="cg-btn cg-danger" data-act="logs-del" ${STORE.logPick.size ? '' : 'disabled'}>删除选中日志（${STORE.logPick.size}）</button>
        </div>
        <div class="cg-log-list">
          ${s.logs.map((x) => `<label class="cg-log-row">
            <input type="checkbox" data-log="${escapeHtml(x.name)}" ${STORE.logPick.has(x.name) ? 'checked' : ''}>
            <span class="cg-orph-name">${escapeHtml(x.name)}</span>
            <span class="cg-orph-sub">${fmtBytes(x.bytes)} · ${fmtTs(x.mtime)}</span>
          </label>`).join('')}
        </div>
      </section>

      <section class="cg-sec">
        <div class="cg-sec-head">
          <b>成品与参考图原件</b>
          <span class="cg-sec-hint">直接删 ComfyUI 目录里的文件；<b>不影响对话中已发送的图</b>（对话用的是 uploads 副本），但 output/input 里的原件会消失。最近 60 秒生成中的文件自动跳过。</span>
        </div>
        <div class="cg-sec-actions">
          <div class="cg-tabs">
            <button class="cg-tab ${STORE.zone === 'output' ? 'cg-on' : ''}" data-act="zone" data-zone="output">output 成品</button>
            <button class="cg-tab ${STORE.zone === 'input' ? 'cg-on' : ''}" data-act="zone" data-zone="input">input 参考图</button>
          </div>
          <span class="cg-spacer"></span>
          <button class="cg-btn" data-act="files-refresh">刷新列表</button>
          <button class="cg-btn cg-danger" data-act="files-del" ${STORE.filePick.size ? '' : 'disabled'}>删除选中（${STORE.filePick.size}）</button>
        </div>
        <div class="cg-file-list" id="cg-file-list"><div class="cg-store-loading">加载文件…</div></div>
      </section>
    `;
  }

  function renderFiles() {
    const box = $('#cg-file-list');
    if (!box) return;
    if (!STORE.filesLoaded) { box.innerHTML = '<div class="cg-store-loading">加载文件…</div>'; return; }
    if (!STORE.files.length) { box.innerHTML = '<div class="cg-store-empty">这个目录没有图片。</div>'; return; }
    const shown = STORE.files.slice(0, FILE_RENDER_CAP);
    box.innerHTML = `
      ${STORE.filesTotal > shown.length ? `<div class="cg-store-hint">仅显示最近的 ${shown.length} 个（共 ${STORE.filesTotal} 个），按时间倒序。</div>` : ''}
      <div class="cg-file-grid">
        ${shown.map((x) => `
          <label class="cg-file-card" title="${escapeHtml(x.rel)}">
            <input type="checkbox" data-file="${escapeHtml(x.rel)}" ${STORE.filePick.has(x.rel) ? 'checked' : ''}>
            <img src="${API}${x.thumb || x.url}" alt="" loading="lazy" decoding="async">
            <span class="cg-file-name">${escapeHtml(x.name)}</span>
            <span class="cg-file-sub">${fmtBytes(x.size)} · ${fmtTs(x.mtime)}${x.in_uploads ? ' · 对话有副本' : ''}</span>
          </label>`).join('')}
      </div>`;
  }

  async function loadFiles(zone) {
    STORE.zone = zone;
    STORE.filePick = new Set();
    STORE.filesLoaded = false;
    if (STORE.scan) renderStore();
    try {
      const j = await storeJSON(`${API}/api/maintenance/browse?zone=${encodeURIComponent(zone)}&limit=1000`);
      STORE.files = j.items || [];
      STORE.filesTotal = j.total || STORE.files.length;
      STORE.filesLoaded = true;
    } catch (e) {
      STORE.files = [];
      STORE.filesLoaded = true;
      const box = $('#cg-file-list');
      if (box) box.innerHTML = `<div class="cg-store-err">加载失败：${escapeHtml(e.message)}</div>`;
      return;
    }
    renderFiles();
  }

  function updateDelButtons() {
    const od = document.querySelector('[data-act="orph-del"]');
    if (od) { od.disabled = STORE.orphPick.size === 0; od.textContent = `删除选中（${STORE.orphPick.size}）`; }
    const ld = document.querySelector('[data-act="logs-del"]');
    if (ld) { ld.disabled = STORE.logPick.size === 0; ld.textContent = `删除选中日志（${STORE.logPick.size}）`; }
    const fd = document.querySelector('[data-act="files-del"]');
    if (fd) { fd.disabled = STORE.filePick.size === 0; fd.textContent = `删除选中（${STORE.filePick.size}）`; }
  }

  function onStoreChange(e) {
    const t = e.target;
    if (t.matches('[data-orph]')) {
      const id = t.getAttribute('data-orph');
      if (t.checked) STORE.orphPick.add(id); else STORE.orphPick.delete(id);
      updateDelButtons();
    } else if (t.matches('[data-log]')) {
      const n = t.getAttribute('data-log');
      if (t.checked) STORE.logPick.add(n); else STORE.logPick.delete(n);
      updateDelButtons();
    } else if (t.matches('[data-file]')) {
      const r = t.getAttribute('data-file');
      if (t.checked) STORE.filePick.add(r); else STORE.filePick.delete(r);
      updateDelButtons();
    }
  }

  async function onStoreClick(e) {
    const btn = e.target.closest('[data-act]');
    if (!btn || STORE.busy) return;
    const act = btn.getAttribute('data-act');

    if (act === 'close') return closeStorage();

    if (act === 'toggle-unattached') {
      STORE.showUnattached = !STORE.showUnattached;
      renderStore();
      return;
    }
    if (act === 'zone') {
      const z = btn.getAttribute('data-zone');
      if (z !== STORE.zone) await loadFiles(z);
      return;
    }
    if (act === 'files-refresh') { await loadFiles(STORE.zone); return; }

    if (act === 'orph-all') {
      const all = STORE.scan.orphans;
      const allPicked = all.every((x) => STORE.orphPick.has(x.id));
      STORE.orphPick = new Set(allPicked ? [] : all.map((x) => x.id));
      renderStore();
      return;
    }

    if (act === 'orph-del') {
      const ids = Array.from(STORE.orphPick);
      if (!ids.length) return;
      const ok = await askConfirm(`确认删除选中的 ${ids.length} 个孤儿文件？\n\n会同时删除数据库记录和 uploads 里的副本；删除前完整清单会备份到 out 目录的 orphans_backup_*.json。此操作不可恢复。`, '删除孤儿');
      if (!ok) return;
      STORE.busy = true;
      try {
        const r = await storeJSON(`${API}/api/maintenance/orphans/clean`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ids }),
        });
        toast(`已删 ${r.count} 个，释放 ${fmtBytes(r.freed)}${r.skipped.length ? `，跳过 ${r.skipped.length} 个` : ''}`);
        await loadScan();
      } catch (err) { toast('删除失败：' + err.message); }
      finally { STORE.busy = false; }
      return;
    }

    if (act === 'temp-clean') {
      STORE.busy = true;
      try {
        const r = await storeJSON(`${API}/api/maintenance/temp/clean`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ older_hours: 24 }),
        });
        toast(`清理临时文件 ${r.removed} 个，释放 ${fmtBytes(r.freed)}`);
        await loadScan();
      } catch (err) { toast('清理失败：' + err.message); }
      finally { STORE.busy = false; }
      return;
    }

    if (act === 'logs-del') {
      const names = Array.from(STORE.logPick);
      if (!names.length) return;
      const ok = await askConfirm(`删除选中的 ${names.length} 个日志文件？正在被服务写入的会自动跳过。`, '删除日志');
      if (!ok) return;
      STORE.busy = true;
      try {
        const r = await storeJSON(`${API}/api/maintenance/logs/clean`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ names }),
        });
        toast(`删除日志 ${r.removed.length} 个${r.skipped.length ? `，跳过 ${r.skipped.length} 个` : ''}`);
        await loadScan();
      } catch (err) { toast('删除失败：' + err.message); }
      finally { STORE.busy = false; }
      return;
    }

    if (act === 'files-del') {
      const rels = Array.from(STORE.filePick);
      if (!rels.length) return;
      const label = STORE.zone === 'output' ? 'output 成品' : 'input 参考图';
      const ok = await askConfirm(`确认删除选中的 ${rels.length} 个${label}原件？\n\n对话里已经发出的图不受影响（用的是 uploads 副本），但 ComfyUI 目录中的这些文件会被真删，无法恢复。`, '删除原件');
      if (!ok) return;
      STORE.busy = true;
      try {
        const r = await storeJSON(`${API}/api/maintenance/dir/delete`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ zone: STORE.zone, rels }),
        });
        toast(`删除 ${r.count} 个，释放 ${fmtBytes(r.freed)}${r.skipped.length ? `，跳过 ${r.skipped.length} 个` : ''}`);
        STORE.filePick = new Set();
        await Promise.all([loadFiles(STORE.zone), loadScan()]);
      } catch (err) { toast('删除失败：' + err.message); }
      finally { STORE.busy = false; }
    }
  }

  // 调试用的小钩子：控制台里 __cgProg.start() / __cgProg.paint(...) 可以直接看样式。
  // 先挂钩子再初始化：任何一步初始化抛错都不该让钩子和后面的 MutationObserver 一起失效。
  window.__cgProg = { start: progStart, paint: progPaint, hide: progHide, poll: progPoll };
  for (const [name, fn] of [
    ['build', build],
    ['hookHistory', hookHistory],
    ['hookProgress', hookProgress],
    ['favRefresh', favRefresh],
    ['installFavNav', installFavNav],
  ]) {
    try {
      fn();
    } catch (err) {
      console.warn(`[cg] ${name} 初始化失败，已跳过`, err);
    }
  }
  setInterval(tick, 4000);
  setTimeout(tick, 600);

  let gridScanQueued = false;
  const observer = new MutationObserver(() => {
    if (gridScanQueued) return;
    gridScanQueued = true;
    requestAnimationFrame(() => {
      gridScanQueued = false;
      enhanceChatGrids();
      installFavNav();
    });
  });
  observer.observe(document.body, { childList: true, subtree: true });
})();
