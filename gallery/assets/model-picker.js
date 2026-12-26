/* ComfyUI 助手 · 输入栏“绘图模型”选择器
 * 选择结果只在绘图请求里通过请求头传给本地工具，不改动聊天正文。
 */
(function () {
  window.__cmpBuild = '3id-2';
  if (window.__cmpModelPickerLoaded) return;
  window.__cmpModelPickerLoaded = true;

  const API = 'http://127.0.0.1:' + (window.__CG_PORT || 3030);
  const STORE_KEY = 'cmp_model_selection_v1';
  const $ = (s, r) => (r || document).querySelector(s);

  let catalog = { bases: [], loras: [] };
  let catalogLoading = false;
  // 只有成功拿到过一次真实目录后才允许清理失效选择，否则首帧的空目录会把选择全删掉。
  let catalogLoaded = false;
  let popOpen = false;
  let scaleOpen = false;
  let presetOpen = false;
  let lockOpen = false;
  let realismOpen = false;
  let cmdOpen = false;
  let charCardOn = false;
  let loraQuery = '';
  let loraCards = {};
  let loraCardsLoaded = false;
  let loraShowAll = false;
  let loraDetailName = '';
  let loraAddOpen = false;   // 「仅手动可选」区的添加弹窗
  let loraTagEdit = false;   // 详情里正在编辑分类标签
  let mzRemoving = false;    // 手动区处于“点×移除”模式
  let mzDraft = [];          // 添加弹窗里多选待确定的 LoRA
  let presetQuery = '';
  let presetScrollTop = 0;
  let presets = [];
  let presetsLoaded = false;
  let presetMenuId = '';
  let presetProjects = [];          // 项目（只一层，不能嵌套）
  let presetProjectOpen = {};       // 项目 id -> 是否展开
  let presetProjectMenuId = '';     // 展开着「项目 · 更多」的那个项目
  const SCALE_OPTIONS = [1, 1.5, 2, 3, 4];
  // 一批多图的总像素预算（宽×高×放大²×张数）。24GB 卡验证：8 张 1152×832＝7.7M 像素、
  // 3 张 2304×1664＝11.5M 像素，峰值都在 19GB 上下，显存不是瓶颈；取 1200 万正好容下 2× 的 3 张。
  const BATCH_PIXEL_BUDGET = 12000000;
  const BATCH_MAX = 8;

  function batchMaxFor(w, h, scale) {
    const px = Math.max(1, Number(w) || 0)
      * Math.max(1, Number(h) || 0)
      * Math.pow(Math.max(1, Number(scale) || 1), 2);
    const allowed = Math.floor(BATCH_PIXEL_BUDGET / px);
    return Math.max(1, Math.min(BATCH_MAX, allowed || 1));
  }

  function batchOptions() {
    const { w, h } = displaySize();
    const max = batchMaxFor(w, h, state.hiresScale);
    const out = [];
    for (let v = 1; v <= max; v += 1) out.push(v);
    return out;
  }
  // 渲染档位：面板只存语义，具体提示词由工具按底模方言翻译。
  const LEVEL_OPTIONS = [
    ['auto', '自动'],
    ['flat_anime', '平涂动漫'],
    ['semi_anime', '半厚涂动漫'],
    ['thick_anime', '厚涂动漫'],
    ['painterly_real', '厚涂真人'],
    ['photo_real', '照片真人'],
  ];
  const LEVEL_LABELS = Object.fromEntries(LEVEL_OPTIONS);
  // 五官写实度：管脸的结构（有无鼻翼、鼻子是否简化成尖角），和上色档位正交。
  const FACE_OPTIONS = [
    ['auto', '自动'],
    ['moe', '萌系简化'],
    ['light', '轻微写实'],
    ['semi', '半写实'],
    ['real', '写实真人'],
  ];
  const FACE_LABELS = Object.fromEntries(FACE_OPTIONS);
  // 人物模式：Anima/MOSS 专用。只管"人在画面里占得住、脸不被画风带萌"，不管画风与场景。
  const CHAR_OPTIONS = [
    ['auto', '自动'],
    ['stable', '稳定人物'],
  ];
  const CHAR_LABELS = Object.fromEntries(CHAR_OPTIONS);

  //   档位词可编辑：这里是工具端 comfy_flow.py 默认词的前端镜像。
  // 只用于编辑弹层显示"默认"和「恢复默认」；出图时以面板传上去的覆盖词为准。
  // 两边必须一致——改工具默认词时同步改这里，否则"默认"会显示成一句假话。
  const DEFAULT_LEVEL_WORDS = {
    anime: {
      render: {
        flat_anime: [
          'anime style, 2d, flat color, cel shading, clean lineart, crisp anime coloring',
          'realistic, photorealistic, 3d, oil painting, painterly, thick paint, visible brushstrokes, impasto, sketch, grayscale',
        ],
        semi_anime: [
          'anime illustration, semi-realistic anime, painterly anime, soft shading, stylized facial features, detailed anime eyes',
          'photorealistic, real photo, 3d render, western cartoon, chibi',
        ],
        thick_anime: [
          'thick paint illustration, impasto oil brushwork, oil painting, painterly rendering, layered color depth, rich shadow gradients, clear highlights, soft edge blending',
          'real photo, 3d render, flat color, cel shading, clean lineart, sticker, bold outline, chibi, flat lighting, overexposed, soft focus',
        ],
        painterly_real: [
          'semi-realistic painterly portrait, realistic anatomy, natural human skin tones, soft brushwork, detailed face, lifelike proportions',
          'cel shading, flat color, flat anime coloring, chibi, deformed cartoon eyes, sticker, bold outline',
        ],
        photo_real: [
          'photorealistic, raw photo, realistic skin texture, skin pores, natural lighting, 35mm photograph, shallow depth of field',
          'anime, illustration, painting, cel shading, cartoon, 3d render, drawing',
        ],
      },
      face: {
        moe: [
          'minimal nose, tiny pointed nose tip, no visible nostrils, simplified facial features, large expressive eyes, smooth featureless cheeks',
          'defined nose wings, visible nostrils, realistic nasal anatomy, detailed nose bridge, mature facial proportions, aged face, wrinkles',
        ],
        light: [
          'small defined nose wings, soft nostril shadow, rounded nose tip, subtle nose bridge, anime eyes with soft shading, soft form-defining shadow on cheeks, soft facial shadow defining facial volume',
          'minimal nose, tiny pointed nose tip, nostril-less nose, flat featureless face, big lips',
        ],
        semi: [
          'realistic nose with visible wings and nostril shadow, natural facial proportions, defined lips, detailed eyelids, soft realistic skin shading',
          'simplified nose, exaggerated anime eyes, flat facial features, tiny pointed nose',
        ],
        real: [
          'photorealistic facial anatomy, defined nostrils, natural skin texture with pores, realistic eye sockets, mature facial structure',
          'anime facial features, simplified nose, oversized eyes, cel shading, flat facial features',
        ],
      },
    },
    real: {
      render: {
        flat_anime: [
          'anime style illustration, 2d, flat colors, cel shading, clean lineart',
          'photorealistic, photo, skin pores, 3d render, oil painting',
        ],
        semi_anime: [
          'anime-influenced illustration, stylized face, soft painterly rendering, clean shapes',
          'raw photo, skin pores, 3d render',
        ],
        thick_anime: [
          'thick paint illustration, impasto brushwork, painterly anime-influenced portrait, layered color depth, rich shadow gradients, clear highlights',
          'photo, skin pores, 3d render, flat color, cel shading, bold outline, flat lighting, washed out, overexposed',
        ],
        painterly_real: [
          'oil painting portrait, realistic anatomy, natural skin tones, visible brushwork, classical lighting',
          'anime, cel shading, flat color, chibi',
        ],
        photo_real: [
          'photorealistic, raw photo, realistic skin texture with pores, natural lighting, 35mm photograph, shallow depth of field, high detail',
          'anime, illustration, painting, brushstrokes, cel shading, cartoon, 3d render, drawing',
        ],
      },
      face: {
        moe: [
          'anime-style simplified face, minimal nose, no visible nostrils, large stylized eyes',
          'realistic nose wings, visible nostrils, skin pores, photo, mature face',
        ],
        light: [
          'small nose with soft nostril shadow, stylized but anatomically plausible face, moderate anime eyes',
          'flat featureless face, nostril-less nose, tiny pointed nose',
        ],
        semi: [
          'realistic nose anatomy with defined wings and nostril shadow, natural facial proportions, detailed lips and eyelids',
          'simplified nose, exaggerated anime eyes, flat facial features',
        ],
        real: [
          'photorealistic facial anatomy, defined nostrils, natural skin pores, realistic eye sockets, mature facial structure',
          'anime facial features, simplified nose, oversized eyes, cel shading',
        ],
      },
    },
  };
  const ANIME_CKPT_HINTS = [
    'anime', 'illustrious', 'noobai', 'noob', 'nyalia', 'anything',
    'counterfeit', 'animagine', 'wai', 'hassaku', 'moss', 'anima',
  ];
  const REAL_CKPT_HINTS = [
    'realvis', 'juggernaut', 'realistic', 'epicrealism', 'photoreal',
    'dreamshaper', 'realitiesedge', 'leosam', 'absolutereality',
    'majicmixreal', 'realismengine', 'sd_xl_base', 'sdxl_base',
  ];
  // 与工具的 _style_dialect 同规则：先看家族，再看底模文件名。
  function levelDialect() {
    const fam = String(state.baseFamily || '').toLowerCase();
    const name = String(state.base || '').toLowerCase();
    if (fam === 'anima' || fam === 'moss') return 'anime';
    if (ANIME_CKPT_HINTS.some((h) => name.includes(h))) return 'anime';
    if (REAL_CKPT_HINTS.some((h) => name.includes(h))) return 'real';
    return 'anime';
  }
  function levelWordsOf(kind, level) {
    const table = DEFAULT_LEVEL_WORDS[levelDialect()] || {};
    const d = (table[kind] || {})[level] || null;
    const ov = ((state.levelWords || {})[kind] || {})[level] || null;
    return {
      pos: ov && typeof ov.pos === 'string' ? ov.pos : (d ? d[0] : ''),
      neg: ov && typeof ov.neg === 'string' ? ov.neg : (d ? d[1] : ''),
      custom: !!ov,
      defPos: d ? d[0] : '',
      defNeg: d ? d[1] : '',
    };
  }
  function hasCustomLevelWords(kind, level) {
    if (!level || level === 'auto') return false;
    return !!(((state.levelWords || {})[kind] || {})[level]);
  }

  // 「真人程度」只对做过对照实验、配方已对齐的底模开放；其余底模进菜单是空态。
  // 给新底模做完实验后，在这里加一行即可（key 是 base_family）。
  const REALISM_READY = {
    anima: {
      label: 'Anima',
      note: '下面三项都是在 anima-base-v1.0 上做的同种子对照实验，换成这个底模才准。',
    },
  };
  function realismSupport() {
    const fam = String(state.baseFamily || '').toLowerCase();
    return REALISM_READY[fam] || null;
  }

  const defaultLock = () => ({
    enabled: false,
    // 画廊服务「锁图参考」目录里的文件名；只存服务端路径，不把图片塞进输入框。
    face: '',   // 人脸/表情参考（建议脸部特写）
    style: '',  // 服装/发色/画风参考（建议整身图，可选）
    pose: '',   // 姿势/手部参考（建议整身图，可选）
    faceWeight: 0.8,    // FaceID-PlusV2 身份权重
    exprWeight: 0.65,  // IP-Adapter Plus-Face：表情/视线/头部角度；0 = 关闭
    styleWeight: 0.5,  // IP-Adapter Plus：服装/发色/画风；0 = 关闭
    faceEnd: 0.85,     // FaceID 作用到 85% 步数，最后留给光影皮肤
    exprEnd: 0.85,     // 表情画面引导结束比例
    poseWeight: 1.0,   // DWPose 姿态 ControlNet 强度（不受 IP 权重和限制）
    poseEnd: 0.9,      // 姿态引导结束比例；越高动作/手部越贴参考
    poseHands: true,   // 手部关键点（抬手撩发等动作需要）
    exprMode: 'auto',  // auto/smile/laugh/surprise/sad/angry/neutral/off
  });

  const defaultState = () => ({
    base: '',
    baseKind: '',
    baseFamily: '',
    // auto：跟随需求（功能 LoRA 可由系统匹配，手动区选中的始终保留）；
    // manual：全部手动选（只用手动启停区里启用的）；none：本次不用 LoRA。
    // selected 是旧版值，载入时按 manual 处理。
    loraMode: 'auto',
    loras: [], // [{name, weight}] 当前启用的 LoRA（手动启停区）
    // 用户手动钉进「仅手动可选」区的功能类 LoRA 文件名；画风/人物按分类自动在区里。
    manualPins: [],
    hiresScale: 1,
    // 每次生成张数（batch_size），只走工具参数，不写进提示词。
    batchSize: 1,
    // 一批多图时每张各用独立随机种子；关掉＝同一批从起始种子起每张依次 +1（全部单张完整采样）。默认开。
    randomSeed: true,
    //   中文提示词模式：默认关（模型把中文需求转写成英文再出图，Anima/MOSS 更稳）。
    // 打开＝原样把中文送进文本编码器，跳过后端的中文拦截，属于实验/对照用的逃生门。
    promptCn: false,
    // 0 表示跟随所选底模/助手默认；>0 是用户在“出图参数”里固定的原始尺寸。
    width: 0,
    height: 0,
    // auto=不注入档位词；其余四档由后端按底模翻译，动漫底模选照片真人会自动降级。
    renderLevel: 'auto',
    // auto=不注入五官词；其余四档控制鼻翼/眼睛等面部结构写实度。
    faceLevel: 'auto',
    // auto=不干预；stable=人物模式（补人物占比 + 压动漫脸，Anima/MOSS 专用）
    characterMode: 'auto',
    // 「真人程度」总开关：关掉时下面三项一律按“自动”发出，等于完全不干预。
    realismOn: true,
    //   用户自改的档位词：{render: {档位: {pos, neg}}, face: {...}}；空 = 全用工具默认。
    levelWords: {},
    lock: defaultLock(),
  });

  function normalizeLock(raw) {
    const d = defaultLock();
    const s = raw && typeof raw === 'object' ? raw : {};
    const num = (v, min, max, fb) => {
      const n = Number(v);
      return Number.isFinite(n) ? Math.max(min, Math.min(max, n)) : fb;
    };
    return {
      enabled: Boolean(s.enabled),
      face: typeof s.face === 'string' ? s.face : '',
      style: typeof s.style === 'string' ? s.style : '',
      pose: typeof s.pose === 'string' ? s.pose : '',
      faceWeight: num(s.faceWeight, 0, 1.4, d.faceWeight),
      exprWeight: num(s.exprWeight, 0, 1.4, d.exprWeight),
      styleWeight: num(s.styleWeight, 0, 1.4, d.styleWeight),
      faceEnd: num(s.faceEnd, 0.3, 1, d.faceEnd),
      exprEnd: num(s.exprEnd, 0.3, 1, d.exprEnd),
      poseWeight: num(s.poseWeight, 0, 1.6, d.poseWeight),
      poseEnd: num(s.poseEnd, 0.3, 1, d.poseEnd),
      poseHands: typeof s.poseHands === 'boolean' ? s.poseHands : d.poseHands,
      exprMode: ['auto', 'smile', 'laugh', 'surprise', 'sad', 'angry', 'neutral', 'off']
        .includes(s.exprMode) ? s.exprMode
        : (s.exprAuto === false ? 'off' : d.exprMode),
    };
  }

  function parseState(raw) {
    if (!raw) return null;
    try {
      const s = JSON.parse(raw);
      if (!s || typeof s !== 'object') return null;
      const merged = {
        ...defaultState(),
        ...s,
        loraMode: s.loraMode === 'selected' ? 'manual' : (s.loraMode || 'auto'),
        loras: Array.isArray(s.loras) ? s.loras : [],
        manualPins: Array.isArray(s.manualPins) ? s.manualPins : [],
        levelWords: s.levelWords && typeof s.levelWords === 'object' ? s.levelWords : {},
        lock: normalizeLock(s.lock),
      };
      delete merged.__page;
      return merged;
    } catch (e) {
      return null;
    }
  }

  function loadState() {
    const s = parseState(localStorage.getItem(STORE_KEY));
    return s || defaultState();
  }

  let state = loadState();
  //   当前设置来自哪个预设（只用于出图后的图片详情）；任何参数改动都会清掉。
  let currentPresetName = '';

  // #185 双页面：生图页和改图页各自记一套底模/LoRA/参数。
  // 一个键存一套，切页面时整块换掉，否则从生图页切到改图页会把 K2 那两张卡当"跨架构"清掉。
  const STORE_KEY_PAGE = { draw: STORE_KEY + ':draw', edit: STORE_KEY + ':edit' };

  function pageStoreKey(kind) {
    return STORE_KEY_PAGE[kind] || '';
  }

  // 把当前 state 换成某个页面的那套；没有存过就用当前这套当种子。
  function adoptPageState(kind) {
    if (!kind || state.__page === kind) return false;
    const saved = parseState(localStorage.getItem(pageStoreKey(kind)));
    const next = saved || { ...state };
    next.__page = kind;
    state = next;
    return true;
  }

  function saveState() {
    currentPresetName = '';
    const raw = JSON.stringify(state);
    localStorage.setItem(STORE_KEY, raw);
    if (state.__page && pageStoreKey(state.__page)) {
      localStorage.setItem(pageStoreKey(state.__page), raw);
    }
    updateButton();
    updateScale();
    updateLock();
  }

  function shortName(name) {
    return String(name || '')
      .replace(/\.(safetensors|ckpt|pt|pth|gguf)$/i, '')
      .replace(/\\/g, '/')
      .split('/')
      .pop();
  }

  function familyLabel(f) {
    return { moss: 'MOSS', anima: 'Anima', sdxl: 'SDXL', sd15: 'SD1.5' }[f] || f || '';
  }

  function selectedLoraNames() {
    return new Set((state.loras || []).map((x) => x.name));
  }

  function loraWeight(name) {
    const hit = (state.loras || []).find((x) => x.name === name);
    return hit && hit.weight != null ? hit.weight : '';
  }

  //   卡片上的推荐权重（作者给的默认强度）；没填就返回 null，让后端按底模族兜底。
  function loraDefaultWeight(name) {
    const card = loraCards[name];
    const raw = card && card.default_weight;
    if (raw == null || raw === '') return null;
    const val = Number(raw);
    return Number.isFinite(val) && val >= -2 && val <= 2 ? val : null;
  }

  function setLora(name, checked, weight) {
    const list = state.loras || [];
    const idx = list.findIndex((x) => x.name === name);
    if (checked) {
      if (idx >= 0) {
        if (weight !== undefined) list[idx].weight = weight;
      } else {
        const entry = { name, weight: weight === '' || weight == null ? loraDefaultWeight(name) : Number(weight) };
        // 多触发词的卡：默认先挂作者的主触发词，用户可在「触发/固定词」里改成别的或不注入
        const first = loraTriggers(name)[0];
        if (first) entry.trigger = first.text;
        // 固定词/示范采样元数据同样在启用时复制一份到当前选择，预设/请求头都以这份快照为准
        const fixed = loraFixedWords(name);
        if (fixed.length) entry.fixed_words = fixed;
        const fixedNeg = loraFixedNegative(name);
        if (fixedNeg.length) entry.fixed_negative = fixedNeg;
        const fixedParams = loraFixedParams(name);
        if (fixedParams.cfg || fixedParams.steps || fixedParams.sampler) {
          entry.fixed_params = fixedParams;
        }
        list.push(entry);
      }
      // 启用与“是否属于仅手动区”是两件事：点封面只负责启停，入区由添加/移除管理。
    } else if (idx >= 0) {
      list.splice(idx, 1);
    }
    state.loras = list;
    saveState();
  }

  // ------------------------------------------------- 触发词（多触发词 LoRA）
  function loraTriggers(name) {
    const card = loraCards[name];
    const list = card && Array.isArray(card.triggers) ? card.triggers : [];
    return list.filter((t) => t && t.text);
  }

  // 启用即注入作者主触发词。「不注入」这一档已经去掉——
  // 底模有触发词的 LoRA 不写词等于白挂，所以没选过就按作者默认词走。
  function loraTrigger(name) {
    const hit = (state.loras || []).find((x) => x.name === name);
    const stored = hit && hit.trigger ? String(hit.trigger) : '';
    if (stored) return stored;
    const first = loraTriggers(name)[0];
    return first ? first.text : '';
  }

  function setLoraTrigger(name, text) {
    const hit = (state.loras || []).find((x) => x.name === name);
    if (!hit) return;
    if (text) hit.trigger = text;
    else delete hit.trigger;
    saveState();
  }

  // 固定词：启用中的 LoRA 以选择项里的快照为准（预设会存这份），未启用时读全局卡元数据。
  function normalizeWordList(list) {
    if (!Array.isArray(list)) return [];
    return list.map((x) => (x && typeof x === 'object' ? x.text : x))
      .map((x) => String(x || '').trim())
      .filter(Boolean);
  }

  function loraFixedWords(name) {
    const hit = (state.loras || []).find((x) => x.name === name);
    if (hit && Array.isArray(hit.fixed_words)) return normalizeWordList(hit.fixed_words);
    const card = loraCards[name];
    return normalizeWordList(card && (card.fixed_words || card.fixed_positive));
  }

  function loraFixedNegative(name) {
    const hit = (state.loras || []).find((x) => x.name === name);
    if (hit && Array.isArray(hit.fixed_negative)) return normalizeWordList(hit.fixed_negative);
    const card = loraCards[name];
    return normalizeWordList(card && card.fixed_negative);
  }

  function normalizeFixedParams(raw) {
    const p = raw && typeof raw === 'object' ? raw : {};
    const cfg = p.cfg === '' || p.cfg == null ? '' : String(p.cfg);
    const steps = p.steps === '' || p.steps == null ? '' : String(p.steps);
    return { cfg, steps, sampler: String(p.sampler || '').trim() };
  }

  function loraFixedParams(name) {
    const hit = (state.loras || []).find((x) => x.name === name);
    if (hit && hit.fixed_params && typeof hit.fixed_params === 'object') {
      return normalizeFixedParams(hit.fixed_params);
    }
    const card = loraCards[name];
    return normalizeFixedParams(card && card.fixed_params);
  }

  function fixedParamsForSave(p) {
    const out = {};
    const cfgRaw = String(p && p.cfg != null ? p.cfg : '').trim();
    const stepsRaw = String(p && p.steps != null ? p.steps : '').trim();
    const sampler = String(p && p.sampler || '').trim();
    if (cfgRaw) {
      const cfg = Number(cfgRaw);
      if (Number.isFinite(cfg)) out.cfg = cfg;
    }
    if (stepsRaw) {
      const steps = Number(stepsRaw);
      if (Number.isFinite(steps)) out.steps = Math.round(steps);
    }
    if (sampler) out.sampler = sampler;
    return out;
  }

  function fixedParamsText(p) {
    const v = normalizeFixedParams(p);
    return [
      v.cfg ? `CFG ${v.cfg}` : '',
      v.steps ? `STEPS ${v.steps}` : '',
      v.sampler ? `SAMPLER ${v.sampler}` : '',
    ].filter(Boolean).join(' / ');
  }

  // 菜单里增删固定词/元数据：全局元数据落盘，同时同步当前启用项，保证请求头/预设立刻拿到新值。
  async function saveLoraMetaPatch(name, patch, okMsg) {
    try {
      const r = await fetch(`${API}/api/lora-cards/meta`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, patch }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok || data.ok === false) throw new Error(data.detail || `HTTP ${r.status}`);
      await loadLoraCards();
      (state.loras || []).forEach((x) => {
        if (x.name !== name) return;
        if (Object.prototype.hasOwnProperty.call(patch, 'fixed_words')) {
          x.fixed_words = normalizeWordList(patch.fixed_words);
        }
        if (Object.prototype.hasOwnProperty.call(patch, 'fixed_negative')) {
          x.fixed_negative = normalizeWordList(patch.fixed_negative);
        }
        if (Object.prototype.hasOwnProperty.call(patch, 'fixed_params')) {
          x.fixed_params = fixedParamsForSave(patch.fixed_params);
        }
      });
      saveState();
      renderLoras();
      renderManualZone();
      if (okMsg) setStatus(okMsg);
      return true;
    } catch (err) {
      setStatus(`固定信息保存失败：${err.message || err}`);
      return false;
    }
  }

  async function saveFixedWords(name, list, kind = 'positive') {
    const words = normalizeWordList(list);
    const patch = kind === 'negative' ? { fixed_negative: words } : { fixed_words: words };
    return saveLoraMetaPatch(name, patch, `${kind === 'negative' ? '反向' : '正向'}固定词已保存（${words.length} 个）`);
  }

  async function saveFixedParams(name, params) {
    const clean = fixedParamsForSave(params);
    return saveLoraMetaPatch(name, { fixed_params: clean }, '固定采样元数据已保存');
  }

  // 触发词弹层：卡片上是「单选」，详细信息 / 导入弹层上是「新增·移除」。
  // 用 body 级浮层而不是卡片内嵌，卡片太窄，塞在里面的菜单会被裁掉。
  const IMP_TRIG = '__import__';
  let trigPop = null;
  let trigAnchorEl = null;
  let trigTarget = '';
  let trigList = [];
  let fixList = [];
  let fixNegList = [];
  let fixParams = { cfg: '', steps: '', sampler: '' };
  const FALLBACK_SAMPLERS = ['euler', 'euler_ancestral', 'dpmpp_2m', 'dpmpp_2m_sde', 'dpmpp_3m_sde', 'er_sde', 'lcm'];
  let trigDraft = { text: '', note: '' };
  let trigNoteEdit = null; // { idx, text }：单选菜单里正在编辑批注的那一行
  let trigRemove = new Set();

  function ensureTrigPop() {
    let pop = $('#cmp-trig-pop');
    if (!pop) {
      pop = document.createElement('div');
      pop.id = 'cmp-trig-pop';
      pop.className = 'cmp-trig-pop';
      pop.innerHTML = '';
      document.body.appendChild(pop);
      pop.addEventListener('click', onTrigPopClick);
      pop.addEventListener('input', (e) => {
        if (e.target.id === 'cmp-trig-text') trigDraft.text = e.target.value;
        else if (e.target.id === 'cmp-trig-note') trigDraft.note = e.target.value;
        else if (e.target.id === 'cmp-trig-note-edit' && trigNoteEdit) trigNoteEdit.text = e.target.value;
      });
      pop.addEventListener('keydown', (e) => {
        if (e.key !== 'Enter') return;
        if (e.target.id === 'cmp-trig-note-edit') {
          e.preventDefault();
          const btn = pop.querySelector('[data-act="trignotesave"]');
          if (btn) btn.click();
        } else if (e.target.matches && e.target.matches('[data-fixinput]')) {
          e.preventDefault();
          const kind = e.target.getAttribute('data-fixinput') === 'negative' ? 'negative' : 'positive';
          const btn = pop.querySelector(`[data-act="fixadd"][data-kind="${kind}"]`);
          if (btn) btn.click();
        }
      });
      pop.addEventListener('change', async (e) => {
        const paramEl = e.target.closest('[data-fixparam]');
        if (paramEl && trigTarget && trigTarget !== IMP_TRIG) {
          const key = paramEl.getAttribute('data-fixparam');
          if (!['cfg', 'steps', 'sampler'].includes(key)) return;
          fixParams = Object.assign({}, fixParams, { [key]: paramEl.value });
          if (await saveFixedParams(trigTarget, fixParams)) {
            fixParams = loraFixedParams(trigTarget);
            renderTrigPop();
            if (!trigAnchorEl || !trigAnchorEl.isConnected) trigAnchorEl = trigAnchorFor(trigTarget);
            positionTrigPop(trigAnchorEl);
          }
          return;
        }
        const cb = e.target.closest('input[data-idx]');
        if (!cb) return;
        const idx = Number(cb.getAttribute('data-idx'));
        if (cb.checked) trigRemove.add(idx);
        else trigRemove.delete(idx);
      });
      document.addEventListener('click', (e) => {
        if (!trigPop) return;
        const t = e.target;
        if (!t || typeof t.closest !== 'function') return;
        if (t.closest('#cmp-trig-pop')) return;
        if (t.closest('[data-act="trigpick"],[data-act="trigedit"],[data-act="trigadd-import"],[data-act="imp-trigadd"]')) return;
        closeTrigPop();
      }, true);
      document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && trigPop) closeTrigPop();
      });
      window.addEventListener('resize', () => { if (trigPop) closeTrigPop(); });
    }
    return pop;
  }

  // 列表第一个触发词是作者给的主词（默认项），菜单里标「默认」，且不允许移除
  function defaultTriggerText(name) {
    if (name === IMP_TRIG) return (impTriggers[0] || {}).text || '';
    const list = loraTriggers(name);
    return (list[0] || {}).text || '';
  }

  function trigPopHtml() {
    if (!trigPop) return '';
    const defText = defaultTriggerText(trigTarget);
    // 多触发词（>1）才给对比入口；只有默认词的 LoRA 没什么可比的。
    const canCompare = trigPop.mode === 'pick' && trigList.length > 1;
    const headTitle = trigPop.mode === 'pick' ? '触发 / 固定词' : '触发词管理';
    const head = `<div class="cmp-trig-head"><span>${headTitle}</span>
      <span class="cmp-trig-headbtns">
        ${canCompare ? '<button type="button" class="cmp-trig-cmpbtn" data-act="trigcompare" title="用同一提示词和参数，把每个触发词各出一张并拼成对比大图">对比图</button>' : ''}
        <button type="button" class="cmp-icon-btn cmp-trig-close" data-act="trigclose" title="关闭">×</button>
      </span></div>`;
    if (trigPop.mode === 'pick') {
      const cur = loraTrigger(trigTarget);
      const rows = trigList.map((t, i) => {
        const on = cur === t.text;
        const noteTxt = String(t.note || '').trim();
        const editing = trigNoteEdit && trigNoteEdit.idx === i;
        const noteLine = editing
          ? `<div class="cmp-trig-noteline">
              <input class="cmp-trig-note-input" id="cmp-trig-note-edit" type="text" placeholder="这个词的作用，例如：偏插画笔触" value="${escapeAttr(trigNoteEdit.text)}" />
              <button type="button" class="cmp-trig-noteedit cmp-on" data-act="trignotesave" data-idx="${i}">保存</button>
              <button type="button" class="cmp-trig-noteedit" data-act="trignotecancel">取消</button>
            </div>`
          : `<div class="cmp-trig-noteline">
              ${noteTxt
                ? `<span class="cmp-trig-note" title="${escapeAttr(noteTxt)}">${escapeHtml(noteTxt)}</span>`
                : '<span class="cmp-trig-note cmp-empty">未填写批注</span>'}
              <button type="button" class="cmp-trig-noteedit" data-act="trignote" data-idx="${i}">编辑批注</button>
            </div>`;
        return `<div class="cmp-trig-opt">
          <button type="button" class="cmp-trig-row ${on ? 'cmp-on' : ''}" data-act="trigset" data-val="${escapeAttr(t.text)}">
            <span class="cmp-trig-txt">${escapeHtml(t.text)}</span>
            ${t.text === defText ? '<span class="cmp-trig-def">默认</span>' : ''}
            <span class="cmp-trig-tick">${on ? '✓' : ''}</span>
          </button>
          ${noteLine}
        </div>`;
      }).join('');
      const fixedBlock = trigTarget === IMP_TRIG ? '' : (() => {
        const wordRows = (list, kind) => list.map((w, i) => `
          <div class="cmp-trig-opt">
            <div class="cmp-trig-row cmp-trig-fixrow" title="${escapeAttr(w)}">
              <span class="cmp-trig-txt">${escapeHtml(w)}</span>
              <button type="button" class="cmp-trig-fixdel" data-act="fixdel" data-kind="${kind}" data-idx="${i}" title="移除这条固定词">×</button>
            </div>
          </div>`).join('');
        const samplerNames = Array.from(new Set([...(catalog.samplers || []), ...FALLBACK_SAMPLERS]));
        const samplerOptions = [`<option value="">不固定</option>`]
          .concat(samplerNames.map((s) => `<option value="${escapeAttr(s)}" ${fixParams.sampler === s ? 'selected' : ''}>${escapeHtml(s)}</option>`))
          .join('');
        return `<div class="cmp-trig-fixed">
          <div class="cmp-trig-sec-title">固定词</div>
          <p class="cmp-trig-hint">此Lora在作者示范中的共通提示词适合固定调用。</p>
          <div class="cmp-fix-group">
            <div class="cmp-fix-label">正向</div>
            <div class="cmp-trig-body cmp-trig-fixed-body">
              ${wordRows(fixList, 'positive') || '<p class="cmp-trig-hint">还没有正向固定词。</p>'}
              <div class="cmp-trig-fixadd">
                <input class="cmp-search cmp-trig-input" data-fixinput="positive" type="text" placeholder="正向提示词，例如 red eyes, twin tails" />
                <button type="button" class="cmp-mini cmp-on" data-act="fixadd" data-kind="positive">添加</button>
              </div>
            </div>
          </div>
          <div class="cmp-fix-group">
            <div class="cmp-fix-label">反向</div>
            <div class="cmp-trig-body cmp-trig-fixed-body">
              ${wordRows(fixNegList, 'negative') || '<p class="cmp-trig-hint">还没有反向固定词。</p>'}
              <div class="cmp-trig-fixadd">
                <input class="cmp-search cmp-trig-input" data-fixinput="negative" type="text" placeholder="反向提示词，例如 lowres, bad anatomy" />
                <button type="button" class="cmp-mini cmp-on" data-act="fixadd" data-kind="negative">添加</button>
              </div>
            </div>
          </div>
          <div class="cmp-fix-meta">
            <div class="cmp-fix-label">固定其它元数据</div>
            <p class="cmp-trig-hint cmp-fix-meta-hint">当轮未指定时随 LoRA 采用；多个 LoRA 值冲突则不覆盖。</p>
            <div class="cmp-fix-grid">
              <label class="cmp-fix-field">
                <span>提示词引导系数（CFG）</span>
                <input class="cmp-search cmp-fix-num" data-fixparam="cfg" type="number" min="0.1" max="30" step="0.1"
                  value="${escapeAttr(fixParams.cfg)}" placeholder="留空" />
              </label>
              <label class="cmp-fix-field">
                <span>采样步数（STEPS）</span>
                <input class="cmp-search cmp-fix-num" data-fixparam="steps" type="number" min="1" max="150" step="1"
                  value="${escapeAttr(fixParams.steps)}" placeholder="留空" />
              </label>
              <label class="cmp-fix-field cmp-fix-field-wide">
                <span>采样器（SAMPLER）</span>
                <select class="cmp-select cmp-fix-select" data-fixparam="sampler">${samplerOptions}</select>
              </label>
            </div>
          </div>
        </div>
        <div class="cmp-trig-sep"><span>触发词</span></div>`;
      })();
      return `${head}
        ${fixedBlock}
        <p class="cmp-trig-sub">作者要求一次只用一个；启用即注入选中的词（默认就是作者主触发词）</p>
        <div class="cmp-trig-body">
          ${rows || '<p class="cmp-trig-hint">这张卡还没有触发词（启用后只按权重生效）。</p>'}
        </div>`;
    }
    const tabs = `<div class="cmp-trig-tabs">
      <button type="button" class="cmp-mini ${trigPop.tab === 'add' ? 'cmp-on' : ''}" data-act="trigtabs" data-val="add">新增</button>
      <button type="button" class="cmp-mini ${trigPop.tab === 'remove' ? 'cmp-on' : ''}" data-act="trigtabs" data-val="remove">移除</button>
    </div>`;
    if (trigPop.tab === 'add') {
      return `${head}${tabs}
        <div class="cmp-trig-body">
          <input class="cmp-search cmp-trig-input" id="cmp-trig-text" type="text" placeholder="触发词，例如 Niji_oil_eop" value="${escapeAttr(trigDraft.text)}" />
          <input class="cmp-search cmp-trig-input" id="cmp-trig-note" type="text" placeholder="备注（可选）" value="${escapeAttr(trigDraft.note)}" />
          <p class="cmp-trig-hint">请使用 Lora 作者说明的触发词，否则无法正常生效。</p>
          <div class="cmp-trig-foot"><button type="button" class="cmp-mini cmp-on" data-act="trigadd">添加</button></div>
        </div>`;
    }
    const rows = trigList.map((t, i) => {
      const locked = t.text === defText;
      return `<label class="cmp-trig-row cmp-trig-pickrow ${locked ? 'cmp-trig-locked' : ''}">
        <input type="checkbox" data-idx="${i}" ${trigRemove.has(i) && !locked ? 'checked' : ''} ${locked ? 'disabled' : ''} />
        <span class="cmp-trig-txt">${escapeHtml(t.text)}</span>
        ${t.note ? `<span class="cmp-trig-note">${escapeHtml(t.note)}</span>` : ''}
        ${locked ? '<span class="cmp-trig-def">默认</span>' : ''}
      </label>`;
    }).join('');
    return `${head}${tabs}
      <div class="cmp-trig-body">
        ${rows || '<p class="cmp-trig-hint">还没有触发词。</p>'}
        <div class="cmp-trig-foot"><button type="button" class="cmp-mini cmp-on" data-act="trigdel">移除所选</button></div>
      </div>`;
  }

  function renderTrigPop() {
    const pop = ensureTrigPop();
    if (!trigPop) { pop.classList.remove('cmp-open'); pop.innerHTML = ''; return; }
    pop.innerHTML = trigPopHtml();
    pop.classList.add('cmp-open');
  }

  function positionTrigPop(anchor) {
    const pop = $('#cmp-trig-pop');
    if (!pop || !anchor) return;
    const r = anchor.getBoundingClientRect();
    pop.style.visibility = 'hidden';
    pop.style.left = '0px';
    pop.style.top = '0px';
    const w = pop.offsetWidth || 260;
    const h = pop.offsetHeight || 200;
    const vh = window.innerHeight || document.documentElement.clientHeight || 800;
    // 面板本身很窄，菜单浮在面板里会盖住下面的字段；导入弹层 / 详细信息里的菜单改贴到宿主左侧
    const detailHost = anchor.closest('#cmp-lora-list.cmp-lora-detailbox');
    const host = anchor.closest('.cmp-mz-modal') || detailHost
      || (trigPop && trigPop.mode === 'edit' ? anchor.closest('#cmp-lora-list') : null);
    if (host) {
      const hr = host.getBoundingClientRect();
      let left = hr.left - w - 10;
      if (left < 8) left = Math.min(hr.right + 10, Math.max(8, window.innerWidth - w - 8));
      // 锚点被重渲染换掉时 rect 全是 0，用宿主顶部兜底，不要让菜单飘到左上角
      const at = r.width || r.height ? r.top : hr.top + 40;
      const top = Math.max(8, Math.min(at, vh - h - 8));
      pop.style.left = `${left}px`;
      pop.style.top = `${top}px`;
      pop.style.visibility = 'visible';
      return;
    }
    let left = Math.min(Math.max(8, r.left), Math.max(8, window.innerWidth - w - 8));
    let top = r.bottom + 4;
    if (top + h > vh - 8) top = r.top - h - 4;
    // 面板贴着窗口底部时“放到上方”也可能超出，最后再夹一次，保证整个菜单都在屏幕里
    top = Math.max(8, Math.min(top, vh - h - 8));
    pop.style.left = `${left}px`;
    pop.style.top = `${top}px`;
    pop.style.visibility = 'visible';
  }

  function trigAnchorFor(name) {
    if (trigAnchorEl && trigAnchorEl.isConnected) return trigAnchorEl;
    if (name === IMP_TRIG) return document.querySelector('#cmp-imp-modal [data-act="imp-trigadd"]');
    const safe = (name || '').replace(/"/g, '\\"');
    return document.querySelector(`[data-act="trigpick"][data-name="${safe}"]`)
      || document.querySelector(`[data-act="trigedit"][data-name="${safe}"]`)
      || document.querySelector('[data-act="trigpick"]')
      || document.querySelector('[data-act="trigedit"]');
  }

  // 保存触发词后面板会整块重渲染，原来的锚点按钮会被换掉；
  // 弹层开着时盯一下 DOM，锚点变了就重新找、重新摆位置，免得菜单飘到屏幕左上角。
  let trigWatch = 0;

  function freshEditAnchor() {
    if (trigTarget === IMP_TRIG) return document.querySelector('#cmp-imp-modal [data-act="imp-trigadd"]');
    const safe = (trigTarget || '').replace(/"/g, '\\"');
    const act = trigPop && trigPop.mode === 'pick' ? 'trigpick' : 'trigedit';
    return document.querySelector(`[data-act="${act}"][data-name="${safe}"]`)
      || document.querySelector(`[data-act="trigpick"][data-name="${safe}"]`)
      || document.querySelector(`[data-act="trigedit"][data-name="${safe}"]`)
      || document.querySelector(`#cmp-lora-list [data-act="${act}"]`);
  }

  function startTrigWatch() {
    if (trigWatch) return;
    trigWatch = setInterval(() => {
      if (!trigPop) { stopTrigWatch(); return; }
      const r = trigAnchorEl && trigAnchorEl.isConnected ? trigAnchorEl.getBoundingClientRect() : null;
      if (r && r.width > 0) return;
      const next = freshEditAnchor();
      if (next && next !== trigAnchorEl) {
        trigAnchorEl = next;
        positionTrigPop(next);
      }
    }, 250);
  }

  function stopTrigWatch() {
    if (trigWatch) { clearInterval(trigWatch); trigWatch = 0; }
  }

  function openTrigPick(name, anchor) {
    trigTarget = name;
    trigList = loraTriggers(name).slice();
    fixList = loraFixedWords(name).slice();
    fixNegList = loraFixedNegative(name).slice();
    fixParams = loraFixedParams(name);
    trigNoteEdit = null;
    trigPop = { mode: 'pick', tab: 'add' };
    trigAnchorEl = anchor && anchor.isConnected ? anchor : trigAnchorFor(name);
    renderTrigPop();
    positionTrigPop(trigAnchorEl);
    startTrigWatch();
  }

  function openTrigEdit(name, anchor) {
    trigTarget = name;
    trigList = (name === IMP_TRIG ? impTriggers : loraTriggers(name)).map((t) => ({ text: t.text, note: t.note || '' }));
    trigDraft = { text: '', note: '' };
    trigRemove = new Set();
    trigNoteEdit = null;
    trigPop = { mode: 'edit', tab: 'add' };
    trigAnchorEl = anchor && anchor.isConnected ? anchor : trigAnchorFor(name);
    renderTrigPop();
    positionTrigPop(trigAnchorEl);
    startTrigWatch();
  }

  function closeTrigPop() {
    trigPop = null;
    trigAnchorEl = null;
    stopTrigWatch();
    const pop = $('#cmp-trig-pop');
    if (pop) {
      pop.classList.remove('cmp-open');
      pop.innerHTML = '';
    }
  }

  async function saveTriggers(list) {
    if (trigTarget === IMP_TRIG) {
      impTriggers = list.map((t) => ({ text: t.text, note: t.note || '' }));
      impTrigUser = true;
      renderImport();
      setStatus(`触发词已更新（${impTriggers.length} 个）`);
      return true;
    }
    try {
      const r = await fetch(`${API}/api/lora-cards/meta`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: trigTarget, patch: { triggers: list } }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok || data.ok === false) throw new Error(data.detail || `HTTP ${r.status}`);
      await loadLoraCards();
      // 选中的那个词被删掉了就退回第一个（没有就置空），别让摘要里留一个不存在的词
      const cur = loraTrigger(trigTarget);
      const all = loraTriggers(trigTarget);
      if (cur && !all.some((t) => t.text === cur)) setLoraTrigger(trigTarget, all[0] ? all[0].text : '');
      renderLoras();
      renderManualZone();
      setStatus(`触发词已保存（${all.length} 个）`);
      return true;
    } catch (err) {
      setStatus(`触发词保存失败：${err.message || err}`);
      return false;
    }
  }

  async function onTrigPopClick(e) {
    const pop = $('#cmp-trig-pop');
    const act = e.target.closest('[data-act]');
    if (!act) return;
    const a = act.getAttribute('data-act');
    if (a === 'trigclose') { closeTrigPop(); return; }
    if (a === 'trigcompare') { openCompare(trigTarget); return; }
    if (a === 'trigtabs') {
      trigPop.tab = act.getAttribute('data-val') === 'remove' ? 'remove' : 'add';
      trigRemove = new Set();
      renderTrigPop();
      return;
    }
    if (a === 'trigset') {
      const val = act.getAttribute('data-val') || '';
      // 卡片按钮对未启用的 LoRA 也开放：选词即启用（setLora 会先挂默认词与固定词，再覆盖成本次选择）。
      if (!selectedLoraNames().has(trigTarget)) setLora(trigTarget, true);
      setLoraTrigger(trigTarget, val);
      closeTrigPop();
      renderLoras();
      updateButton();
      setStatus(val ? `触发词：${val}` : '按作者默认触发词注入');
      return;
    }
    if (a === 'fixadd') {
      const kind = act.getAttribute('data-kind') === 'negative' ? 'negative' : 'positive';
      const inp = pop.querySelector(`[data-fixinput="${kind}"]`);
      const current = kind === 'negative' ? fixNegList : fixList;
      const text = String(inp && inp.value || '').trim();
      if (!text) { setStatus(`${kind === 'negative' ? '反向' : '正向'}固定词不能为空`); return; }
      if (current.some((w) => w.toLowerCase() === text.toLowerCase())) {
        setStatus('这个固定词已经在列表里了');
        return;
      }
      const next = current.concat(text);
      if (await saveFixedWords(trigTarget, next, kind)) {
        if (kind === 'negative') fixNegList = next;
        else fixList = next;
        renderTrigPop();
        if (!trigAnchorEl || !trigAnchorEl.isConnected) trigAnchorEl = trigAnchorFor(trigTarget);
        positionTrigPop(trigAnchorEl);
        const again = pop.querySelector(`[data-fixinput="${kind}"]`);
        if (again) again.focus();
      }
      return;
    }
    if (a === 'fixdel') {
      const kind = act.getAttribute('data-kind') === 'negative' ? 'negative' : 'positive';
      const current = kind === 'negative' ? fixNegList : fixList;
      const idx = Number(act.getAttribute('data-idx'));
      if (!Number.isInteger(idx) || idx < 0 || idx >= current.length) return;
      const next = current.filter((_, i) => i !== idx);
      if (await saveFixedWords(trigTarget, next, kind)) {
        if (kind === 'negative') fixNegList = next;
        else fixList = next;
        renderTrigPop();
        if (!trigAnchorEl || !trigAnchorEl.isConnected) trigAnchorEl = trigAnchorFor(trigTarget);
        positionTrigPop(trigAnchorEl);
      }
      return;
    }
    if (a === 'trignote') {
      const idx = Number(act.getAttribute('data-idx'));
      const t = trigList[idx];
      if (!t) return;
      trigNoteEdit = { idx, text: String(t.note || '') };
      renderTrigPop();
      if (!trigAnchorEl || !trigAnchorEl.isConnected) trigAnchorEl = trigAnchorFor(trigTarget);
      positionTrigPop(trigAnchorEl);
      const inp = $('#cmp-trig-note-edit');
      if (inp) { inp.focus(); inp.select(); }
      return;
    }
    if (a === 'trignotecancel') {
      trigNoteEdit = null;
      renderTrigPop();
      if (!trigAnchorEl || !trigAnchorEl.isConnected) trigAnchorEl = trigAnchorFor(trigTarget);
      positionTrigPop(trigAnchorEl);
      return;
    }
    if (a === 'trignotesave') {
      if (!trigNoteEdit) return;
      const idx = trigNoteEdit.idx;
      const note = String(trigNoteEdit.text || '').trim();
      const next = trigList.map((t, i) => ({ text: t.text, note: i === idx ? note : (t.note || '') }));
      if (await saveTriggers(next)) {
        trigList = next;
        trigNoteEdit = null;
        renderTrigPop();
        if (!trigAnchorEl || !trigAnchorEl.isConnected) trigAnchorEl = trigAnchorFor(trigTarget);
        positionTrigPop(trigAnchorEl);
      }
      return;
    }
    if (a === 'trigadd') {
      const text = String(trigDraft.text || '').trim();
      if (!text) { setStatus('触发词不能为空'); return; }
      if (trigList.some((t) => t.text === text)) { setStatus('这个触发词已经在列表里了'); return; }
      const next = trigList.concat([{ text, note: String(trigDraft.note || '').trim() }]);
      if (await saveTriggers(next)) {
        trigList = next;
        trigDraft = { text: '', note: '' };
        const keep = trigPop;
        closeTrigPop();
        // 保存后保持弹层打开，方便连续加第二个、第三个
        if (keep) openTrigEdit(trigTarget, trigAnchorFor(trigTarget));
      }
      return;
    }
    if (a === 'trigdel') {
      if (!trigRemove.size) { setStatus('先勾选要移除的触发词'); return; }
      const defText = defaultTriggerText(trigTarget);
      // 默认项（作者主词）无论怎么勾都不删
      const next = trigList.filter((t, i) => t.text === defText || !trigRemove.has(i));
      if (await saveTriggers(next)) {
        trigList = next;
        trigRemove = new Set();
        closeTrigPop();
      }
    }
  }


  // 手动区成员：画风/人物按分类自动进入；其余靠 manualPins 或当前启用状态进入。
  function isManualOnlyCard(x) {
    return Boolean(x) && (x.category === '画风' || x.category === '人物');
  }

  function isManualPinned(name) {
    return (state.manualPins || []).includes(name);
  }

  function pinManual(name, save = true) {
    const pins = state.manualPins || [];
    if (name && !pins.includes(name)) {
      pins.push(name);
      state.manualPins = pins;
      if (save) saveState();
    }
  }

  function unpinManual(name) {
    // 只移出手动区，不改变启用状态；仍启用的卡片在下方完整网格里可见、可关。
    state.manualPins = (state.manualPins || []).filter((n) => n !== name);
    saveState();
  }

  function manualZoneCards() {
    const pins = new Set(state.manualPins || []);
    return (catalog.loras || [])
      .map((x) => loraCard(x.name))
      .filter((x) => loraFitsBase(x))
      .filter((x) => isManualOnlyCard(x) || pins.has(x.name))
      .sort((a, b) => {
        if (isManualOnlyCard(a) !== isManualOnlyCard(b)) return isManualOnlyCard(a) ? -1 : 1;
        return String(a.code).localeCompare(String(b.code), 'zh-CN');
      });
  }

  // 添加弹窗候选：适配当前底模、且还不在手动区的非自动分类 LoRA。
  function manualAddCandidates() {
    const pins = new Set(state.manualPins || []);
    return loraSorted(
      (catalog.loras || [])
        .map((x) => loraCard(x.name))
        .filter((x) => loraFitsBase(x))
        .filter((x) => !isManualOnlyCard(x) && !pins.has(x.name))
    );
  }

  function summary() {
    const parts = [];
    if (state.base) parts.push(shortName(state.base));
    if (state.loraMode === 'none') {
      parts.push('不用 LoRA');
    } else if (state.loraMode === 'manual') {
      parts.push(state.loras.length ? `手动 ${state.loras.length} 个 LoRA` : '手动选 LoRA');
    } else if (state.loras.length) {
      parts.push(`手动 ${state.loras.length} 个`);
    }
    return parts.join(' + ');
  }

  function updateButton() {
    const btn = $('#cmp-model-btn');
    if (!btn) return;
    const text = summary();
    $('.cmp-summary', btn).textContent = text || '自动';
    btn.classList.toggle('cmp-active', Boolean(text));
    btn.title = text ? `当前绘图模型：${text}` : '选择绘图底模和 LoRA';
  }

  function scaleLabel(value) {
    const n = Number(value || 1);
    return `${Number.isInteger(n) ? n : n.toFixed(1)}×`;
  }

  // Anima/MOSS（Qwen-Image 系）潜空间二次采样有像素预算：超过必糊。
  //  Anima/MOSS 默认放大走「细化放大（分块）」：原图直接 lanczos 放大，再分块细化 denoise 0.08，不经像素超分；
  // 潜空间精修只作为手动选项，且档位按预算限死。
  const DIT_LATENT_MAX_PIXELS = 4500000;

  function isDitFamily(family) {
    return family === 'anima' || family === 'moss';
  }

  const HIRES_LABEL = { pixel: '4× 像素超分', refine: '细化放大（分块）', latent: '潜空间精修' };

  function modeOfState(s) {
    const fam = (s && (s.baseFamily || s.base_family)) || state.baseFamily || '';
    const m = s && (s.hiresMode || s.hires_mode);
    if (m === 'pixel' || m === 'latent' || m === 'refine') return m;
    return isDitFamily(fam) ? 'refine' : 'latent';
  }

  // 预设可能来自 早期版本：只存了倍率，没存放大方式。此时无法还原当时的链路，
  // 按当前家族默认解释（Anima/MOSS=细化放大（分块），其它=潜空间），详情里明确标注是推断值。
  function presetHiresMode(s) {
    const raw = s && (s.hiresMode || s.hires_mode);
    const explicit = raw === 'pixel' || raw === 'latent' || raw === 'refine';
    return { mode: explicit ? raw : modeOfState(s), explicit };
  }

  // 保存预设前把潜空间倍率收敛到当前尺寸允许的档位，避免旧倍率在应用时才被界面静默改掉。
  function normalizedHiresForSave(s) {
    const mode = modeOfState(s);
    let scale = Number(s.hiresScale || 1);
    if (scale > 1.001 && mode === 'latent' && isDitFamily(s.baseFamily || state.baseFamily)) {
      const rules = sizeRulesFor(s.baseFamily || state.baseFamily);
      const w = Number(s.width) > 0 ? Number(s.width) : rules.defaultW;
      const h = Number(s.height) > 0 ? Number(s.height) : rules.defaultH;
      const allowed = scaleOptionsFor(mode, w, h).map(Number);
      if (!allowed.some((v) => Math.abs(v - scale) < 0.001)) {
        scale = allowed[allowed.length - 1] || 1;
      }
    }
    return { mode, scale };
  }

  // 切换放大方式时记住各方式自己的倍率：潜空间限档不应吃掉像素模式选过的高档位。
  const scaleMemoryByMode = { pixel: 0, refine: 0, latent: 0 };

  function latentCapFor(w, h) {
    const base = Math.max(1, Number(w) || 0) * Math.max(1, Number(h) || 0);
    if (base <= 0) return 1.5;
    return Math.max(1, Math.floor(Math.sqrt(DIT_LATENT_MAX_PIXELS / base) * 4) / 4);
  }

  function scaleOptionsFor(mode, w, h) {
    if (isDitFamily(state.baseFamily) && mode === 'latent') {
      const cap = latentCapFor(w, h);
      return SCALE_OPTIONS.filter((v) => v <= cap + 0.001);
    }
    return SCALE_OPTIONS;
  }

  function scaleHint(scale, w, h, mode) {
    const n = Number(scale || 1);
    if (n <= 1.001) return '不放大，直接出原始尺寸。';
    const tw = Math.round(w * n);
    const th = Math.round(h * n);
    const mp = (w * h * n * n) / 1e6;
    if (isDitFamily(state.baseFamily) && mode === 'latent') {
      const cap = latentCapFor(w, h);
      if (n <= cap + 0.001) {
        return `潜空间二次采样做到 ${tw}×${th}（${mp.toFixed(1)}MP），重绘幅度由后端固定。`
          + `该方式对细节改动比较大，可能会增加细节。`;
      }
      return `Anima/MOSS 潜空间二次采样封顶 ${(DIT_LATENT_MAX_PIXELS / 1e6).toFixed(1)}MP`
        + `（当前尺寸最高约 ${cap}×），再高会整片糊；要更大请改用「细化放大（分块）」。`;
    }
    if (mode === 'refine') {
      return `底模只按原始分辨率采样，直接用 lanczos 放大到 ${tw}×${th}（${mp.toFixed(1)}MP），`
        + `再按 1024 一块逐块做 denoise 0.08 的分块细化（块间重叠 64）；`
        + `不经 4x 像素超分，笔触不会被磨平，脸和构图更稳；比纯超分慢。`;
    }
    if (mode === 'pixel') {
      return `底模只按原始分辨率采样，再用 4x-UltraSharp 像素超分 + lanczos 缩放到 ${tw}×${th}`
        + `（${mp.toFixed(1)}MP）；不做潜空间二次采样，构图不会被重绘改动。`;
    }
    return `潜空间二次采样直接做到 ${tw}×${th}（${mp.toFixed(1)}MP）。该方式对细节改动比较大，可能会增加细节。`;
  }

  function sizeRulesFor(family) {
    if (family === 'sd15') {
      return {
        step: 64, min: 256, max: 1024, defaultW: 640, defaultH: 512,
        hint: 'SD1.5 系按 64 对齐；建议短边不低于 512、长边尽量不超过 896。这里设置的是放大前原始尺寸。',
      };
    }
    if (family === 'sdxl') {
      return {
        step: 32, min: 512, max: 2048, defaultW: 1216, defaultH: 832,
        hint: 'SDXL / Illustrious / NoobAI 按 32 对齐；这里设置的是放大前原始尺寸。',
      };
    }
    if (family === 'moss' || family === 'anima') {
      return {
        step: 16, min: 512, max: 2048, defaultW: 1216, defaultH: 832,
        hint: `${familyLabel(family)} DiT 链路按 16 对齐；这里设置的是放大前原始尺寸。`,
      };
    }
    return {
      step: 64, min: 256, max: 2048, defaultW: 1216, defaultH: 832,
      hint: '未固定具体模型时使用通用 64 对齐；选定底模后会自动切换为该架构的步长。这里设置的是放大前原始尺寸。',
    };
  }

  function sizeRules() {
    return sizeRulesFor(state.baseFamily || '');
  }

  function snapSize(value, rules) {
    const n = Number(value);
    if (!Number.isFinite(n) || n <= 0) return 0;
    const clamped = Math.max(rules.min, Math.min(rules.max, n));
    return Math.max(rules.step, Math.round(clamped / rules.step) * rules.step);
  }

  function displaySize() {
    const rules = sizeRules();
    return {
      rules,
      w: state.width > 0 ? snapSize(state.width, rules) : rules.defaultW,
      h: state.height > 0 ? snapSize(state.height, rules) : rules.defaultH,
      custom: state.width > 0 && state.height > 0,
    };
  }

  function snapStoredSize() {
    if (state.width > 0 || state.height > 0) {
      const rules = sizeRules();
      state.width = snapSize(state.width || rules.defaultW, rules);
      state.height = snapSize(state.height || rules.defaultH, rules);
    }
  }

  function updateScale() {
    const btn = $('#cmp-scale-btn');
    if (!btn) return;
    const scale = Number(state.hiresScale || 1);
    const size = displaySize();
    const customSize = size.custom;
    const upText = scale > 1.001
      ? `放大 ${scaleLabel(scale)}（${HIRES_LABEL[modeOfState(state)] || '4× 像素超分'}）`
      : `放大 ${scaleLabel(scale)}`;
    $('.cmp-scale-label', btn).textContent = state.promptCn === true ? '出图参数·中文词' : '出图参数';
    btn.title = (customSize
      ? `原始尺寸 ${size.w}×${size.h}；${upText}。`
      : `原始尺寸跟随模型默认；${upText}。`)
      + (state.promptCn === true ? '中文提示词模式已打开：中文原样进编码器。' : '')
      + '当轮明确指定时以当轮为准。';
    renderScalePop();
    updateRealism();
  }

  // 「真人程度」按钮：显示当前设定摘要，底模没对齐过时提示空态。
  function realismBadge() {
    if (!realismSupport()) return '无';
    if (state.realismOn === false) return '关闭';
    const parts = [];
    if (state.renderLevel && state.renderLevel !== 'auto' && LEVEL_LABELS[state.renderLevel]) {
      parts.push(LEVEL_LABELS[state.renderLevel]);
    }
    if (state.faceLevel && state.faceLevel !== 'auto' && FACE_LABELS[state.faceLevel]) {
      parts.push(`五官${FACE_LABELS[state.faceLevel]}`);
    }
    if (state.characterMode === 'stable') parts.push('人物模式');
    return parts.length ? parts.join('·') : '未设定';
  }

  function updateRealism() {
    const btn = $('#cmp-realism-btn');
    if (!btn) return;
    const sup = realismSupport();
    const badge = realismBadge();
    const label = $('.cmp-scale-label', btn);
    const closed = Boolean(sup) && state.realismOn === false;
    if (label) label.textContent = !sup ? '真人程度·无' : (closed ? '真人程度·关' : '真人程度');
    const active = Boolean(sup) && state.realismOn !== false &&
      badge !== '未设定' && badge !== '关闭' && badge !== '无';
    btn.classList.toggle('cmp-scale-active', active);
    btn.classList.toggle('cmp-locked', !sup);
    btn.title = sup
      ? `真人程度：${badge}${state.realismOn === false ? '（已关闭，三项都不注入）' : ''}`
      : '真人程度：暂无此底模的定制控件（三项不注入）';
    renderRealismPop();
  }

  function renderRealismPop() {
    const pop = $('#cmp-realism-pop');
    if (!pop) return;
    const sup = realismSupport();
    const on = state.realismOn !== false;
    if (!sup) {
      pop.innerHTML = `
        <div class="cmp-param-head">真人程度</div>
        <div class="cmp-param-body">
          <div class="cmp-realism-empty">
            <b>${baseIsKrea2() ? 'Krea2 不需要这套控件' : '暂无此底模的定制控件'}</b>
            ${baseIsKrea2()
              ? 'Krea2 的“真人/动漫”方向由参考图和整句中文描述决定，不靠注入档位词；<br>换装、改材质这类事直接说清楚“换成什么、原来那件怎么处理”比调档位有效得多。'
              : `这套控件是在 ${Object.values(REALISM_READY).map((x) => x.label).join('、')} 上做对照实验得出的，
            换个底模提示词得重测一遍才准。`}<br>当前底模：
            ${escapeHtml(state.base ? shortName(state.base) : '未选择（跟随助手默认）')}
          </div>
        </div>`;
      return;
    }
    const level = LEVEL_LABELS[state.renderLevel] ? state.renderLevel : 'auto';
    const face = FACE_LABELS[state.faceLevel] ? state.faceLevel : 'auto';
    const char = CHAR_LABELS[state.characterMode] ? state.characterMode : 'auto';
    pop.innerHTML = `
      <div class="cmp-param-head">真人程度 · ${escapeHtml(sup.label)}</div>
      <div class="cmp-param-body">
        <div class="cmp-realism-switch">
          <span class="cmp-realism-switch-text">
            ${on ? '已开启：按下面三项设定' : '已关闭：三项都不生效'}
            <small>${on
              ? '关掉就完全不注入这些词，等于交给底模自由发挥。'
              : '打开后才按你选的三项出图。'}</small>
          </span>
          <button type="button" id="cmp-realism-toggle" class="${on ? 'cmp-on' : 'cmp-off'}">
            ${on ? '开' : '关'}
          </button>
        </div>
        <div class="cmp-size-hint">${escapeHtml(sup.note)}</div>

        ${realismLevelsHtml()}
      </div>`;

    $('#cmp-realism-toggle', pop)?.addEventListener('click', (e) => {
      e.stopPropagation();
      e.preventDefault();
      state.realismOn = !(state.realismOn !== false);
      saveState();
      updateRealism();
    });

    bindRealismLevels(pop);
    if (charCardOn) requestAnimationFrame(() => positionCharCard($('.cmp-char-info-btn', pop)));
  }

  // 真人程度三项（渲染档位 / 五官写实度 / 人物模式）的公共渲染：
  // 只在「真人程度」面板里用，预设摘要复用同一套标签表。
  function realismLevelsHtml() {
    const level = LEVEL_LABELS[state.renderLevel] ? state.renderLevel : 'auto';
    const face = FACE_LABELS[state.faceLevel] ? state.faceLevel : 'auto';
    const char = CHAR_LABELS[state.characterMode] ? state.characterMode : 'auto';
    const on = state.realismOn !== false;
    return `
      <div class="cmp-realism-body ${on ? '' : 'cmp-realism-off'}">
        <div class="cmp-param-divider"></div>
        <div class="cmp-field">
          <div class="cmp-field-head">
            <label>渲染档位（动漫 / 真人方向）</label>
            <button type="button" class="cmp-mini cmp-level-words-btn" data-lw-kind="render"
              data-lw-level="${level}" ${level === 'auto' ? 'disabled' : ''}>
              ${level === 'auto' ? '编辑档位提示词' : (hasCustomLevelWords('render', level) ? '编辑档位提示词 · 已改' : '编辑档位提示词')}
            </button>
          </div>
          <div class="cmp-level-grid">
            ${LEVEL_OPTIONS.map(([value, label]) => `
              <button type="button" class="cmp-scale-option ${value === level ? 'cmp-on' : ''}" data-level="${value}">
                ${label}
              </button>
            `).join('')}
          </div>
          <div class="cmp-size-hint">
            同一档位会按当前底模自动翻译成对应提示词；动漫底模选「照片真人」会降到「厚涂真人」并在结果里说明。
            选「自动」则完全不附加档位词。
          </div>
        </div>

        <div class="cmp-param-divider"></div>
        <div class="cmp-field">
          <div class="cmp-field-head">
            <label>五官写实度（鼻子与面部结构）</label>
            <button type="button" class="cmp-mini cmp-level-words-btn" data-lw-kind="face"
              data-lw-level="${face}" ${face === 'auto' ? 'disabled' : ''}>
              ${face === 'auto' ? '编辑档位提示词' : (hasCustomLevelWords('face', face) ? '编辑档位提示词 · 已改' : '编辑档位提示词')}
            </button>
          </div>
          <div class="cmp-level-grid">
            ${FACE_OPTIONS.map(([value, label]) => `
              <button type="button" class="cmp-scale-option ${value === face ? 'cmp-on' : ''}" data-face="${value}">
                ${label}
              </button>
            `).join('')}
          </div>
          <div class="cmp-size-hint">
            「萌系简化」鼻子收成小尖角、不画鼻翼；「轻微写实」保留小鼻翼和鼻底阴影；「半写实」鼻翼与唇线更明确。
            这一项只管脸，不管上色；动漫底模最高到「半写实」。
          </div>
        </div>

        <div class="cmp-param-divider"></div>
        <div class="cmp-field">
          <div class="cmp-field-head">
            <label>人物模式</label>
            <button type="button" class="cmp-mini cmp-info-btn cmp-char-info-btn">详细介绍</button>
          </div>
          <div class="cmp-level-grid cmp-level-grid-2">
            ${CHAR_OPTIONS.map(([value, label]) => `
              <button type="button" class="cmp-scale-option ${value === char ? 'cmp-on' : ''}" data-char="${value}">
                ${label}
              </button>
            `).join('')}
          </div>
          <div class="cmp-size-hint">
            「稳定人物」只管人物：补人数与景别、压掉动漫脸和照片感，画风和场景照你说的走。建议配 2× 放大。
          </div>
        </div>
      </div>`;
  }

  //   编辑某一档的提示词：默认来自工具端词表，改了就存进 state（随预设保存），
  // 出图时随请求头 level_words 传给工具，工具优先用覆盖词。
  function openLevelWordsEditor(kind, level) {
    if (!level || level === 'auto') return;
    const isRender = kind === 'render';
    const levelLabel = (isRender ? LEVEL_LABELS : FACE_LABELS)[level] || level;
    const mask = document.createElement('div');
    mask.className = 'cmp-modal-mask';
    mask.innerHTML = `
      <div class="cmp-modal cmp-level-words-modal" role="dialog" aria-modal="true">
        <div class="cmp-modal-title">编辑档位提示词 · ${escapeHtml(levelLabel)}</div>
        <div class="cmp-lw-note" data-lw-note></div>
        <div class="cmp-lw-lab">正向词</div>
        <textarea class="cmp-lw-text" data-lw-pos rows="5" spellcheck="false"></textarea>
        <div class="cmp-lw-lab">负向词</div>
        <textarea class="cmp-lw-text" data-lw-neg rows="4" spellcheck="false"></textarea>
        <div class="cmp-lw-hint">
          只影响「${escapeHtml(levelLabel)}」这一档，其它档位不变；留空表示该方向不加词。
          两项都改回默认文本时，这一档自动回到「默认」。
        </div>
        <div class="cmp-modal-actions">
          <button type="button" class="cmp-icon-btn" data-lw-reset>恢复默认</button>
          <button type="button" class="cmp-icon-btn" data-lw-cancel>取消</button>
          <button type="button" class="cmp-primary" data-lw-save>保存</button>
        </div>
      </div>`;
    document.body.appendChild(mask);
    const noteEl = $('[data-lw-note]', mask);
    const posEl = $('[data-lw-pos]', mask);
    const negEl = $('[data-lw-neg]', mask);
    const fill = () => {
      const w = levelWordsOf(kind, level);
      posEl.value = w.pos;
      negEl.value = w.neg;
      if (noteEl) {
        noteEl.textContent = w.custom
          ? '当前：自定义（已存进面板与预设，出图按你写的词走）'
          : '当前：默认（工具内置词；保存后这一档改用你写的词）';
        noteEl.classList.toggle('cmp-lw-custom', w.custom);
      }
    };
    fill();
    mask.addEventListener('click', (e) => e.stopPropagation());
    mask.addEventListener('pointerdown', (e) => {
      e.stopPropagation();
      if (e.target === mask) mask.remove();
    });
    $('[data-lw-cancel]', mask)?.addEventListener('click', () => mask.remove());
    $('[data-lw-reset]', mask)?.addEventListener('click', () => {
      if (state.levelWords && state.levelWords[kind]) {
        delete state.levelWords[kind][level];
        if (!Object.keys(state.levelWords[kind]).length) delete state.levelWords[kind];
      }
      saveState();
      fill();
      updateRealism();
    });
    $('[data-lw-save]', mask)?.addEventListener('click', () => {
      const pos = posEl.value.trim();
      const neg = negEl.value.trim();
      const w = levelWordsOf(kind, level);
      state.levelWords = state.levelWords && typeof state.levelWords === 'object' ? state.levelWords : {};
      state.levelWords[kind] = state.levelWords[kind] || {};
      if (pos === w.defPos && neg === w.defNeg) {
        delete state.levelWords[kind][level];
        if (!Object.keys(state.levelWords[kind]).length) delete state.levelWords[kind];
      } else {
        state.levelWords[kind][level] = { pos, neg };
      }
      saveState();
      fill();
      updateRealism();
      mask.remove();
    });
  }

  function bindRealismLevels(root) {
    if (!root) return;
    root.querySelectorAll('.cmp-scale-option[data-level]').forEach((item) => {
      item.addEventListener('click', (e) => {
        e.stopPropagation();
        if (state.realismOn === false) return;
        const value = item.getAttribute('data-level') || 'auto';
        state.renderLevel = LEVEL_LABELS[value] ? value : 'auto';
        saveState();
        updateRealism();
      });
    });
    root.querySelectorAll('.cmp-scale-option[data-face]').forEach((item) => {
      item.addEventListener('click', (e) => {
        e.stopPropagation();
        if (state.realismOn === false) return;
        const value = item.getAttribute('data-face') || 'auto';
        state.faceLevel = FACE_LABELS[value] ? value : 'auto';
        saveState();
        updateRealism();
      });
    });
    root.querySelectorAll('.cmp-scale-option[data-char]').forEach((item) => {
      item.addEventListener('click', (e) => {
        e.stopPropagation();
        if (state.realismOn === false) return;
        const value = item.getAttribute('data-char') || 'auto';
        state.characterMode = CHAR_LABELS[value] ? value : 'auto';
        saveState();
        updateRealism();
      });
    });
    root.querySelectorAll('.cmp-level-words-btn').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        e.preventDefault();
        if (btn.disabled) return;
        openLevelWordsEditor(btn.getAttribute('data-lw-kind') || 'render', btn.getAttribute('data-lw-level') || '');
      });
    });
    root.querySelectorAll('.cmp-char-info-btn').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        e.preventDefault();
        toggleCharCard(e.currentTarget);
      });
    });
  }

  // ------------------------------------------------------------ 人物模式「详细介绍」卡片
  const CHAR_CARD_ROWS = [
    ['想要脸更大、更细腻', '稳定人物 + 2× 放大（在 1× 下脸部结构撑不起来，容易糊）'],
    ['想要半写实少女脸', '稳定人物 + 渲染档「半厚涂动漫」+ 五官档「半写实」'],
    ['想要萌系动漫脸', '稳定人物 +「半厚涂动漫」+ 五官档「萌系简化」（这时它以五官档为准，不叠加反动漫负面）'],
    ['想要纯风景或全景', '需要在提示词里自己写 full body（全身）、wide shot（全景）等，它不会强行补景别'],
  ];

  function ensureCharCard() {
    let card = $('#cmp-char-card');
    if (card) return card;
    card = document.createElement('div');
    card.id = 'cmp-char-card';
    card.className = 'cmp-char-card';
    card.innerHTML = `
      <div class="cmp-char-card-head">
        <span>人物模式怎么选</span>
        <button type="button" class="cmp-char-card-x" aria-label="关闭">×</button>
      </div>
      <div class="cmp-char-card-body">
        ${CHAR_CARD_ROWS.map(([want, how]) => `
          <div class="cmp-char-card-row">
            <div class="cmp-char-card-want">${want}</div>
            <div class="cmp-char-card-how"><span class="cmp-char-card-arrow">→</span>${how}</div>
          </div>
        `).join('')}
      </div>`;
    document.body.appendChild(card);
    card.addEventListener('click', (e) => {
      e.stopPropagation();
      if (e.target.closest('.cmp-char-card-x')) closeCharCard();
    });
    return card;
  }

  function positionCharCard(btn) {
    const card = $('#cmp-char-card');
    if (!card) return;
    const anchor = btn || $('.cmp-char-info-btn');
    if (!anchor) return;
    const r = anchor.getBoundingClientRect();
    // 优先贴在面板外侧（右边放不下就放左边），避免卡片盖住正在看的选项
    const host = anchor.closest('#cmp-realism-pop') || anchor.closest('#cmp-scale-pop');
    const hr = host ? host.getBoundingClientRect() : r;
    const width = Math.min(340, window.innerWidth - 16);
    card.style.width = `${width}px`;
    const h = card.offsetHeight || 300;
    let left;
    if (hr.right + 8 + width <= window.innerWidth - 8) {
      left = hr.right + 8;
    } else if (hr.left - 8 - width >= 8) {
      left = hr.left - 8 - width;
    } else {
      left = Math.max(8, Math.min(r.left, window.innerWidth - width - 8));
    }
    const top = Math.max(8, Math.min(hr.bottom - h, window.innerHeight - h - 8));
    card.style.left = `${left}px`;
    card.style.top = `${top}px`;
    card.style.bottom = 'auto';
  }

  function toggleCharCard(btn) {
    if (charCardOn) {
      closeCharCard();
      return;
    }
    const card = ensureCharCard();
    charCardOn = true;
    card.classList.add('cmp-open');
    positionCharCard(btn);
    btn?.classList.add('cmp-on');
  }

  function closeCharCard() {
    charCardOn = false;
    const card = $('#cmp-char-card');
    if (card) card.classList.remove('cmp-open');
    document.querySelectorAll('.cmp-char-info-btn').forEach((b) => b.classList.remove('cmp-on'));
  }

  document.addEventListener('click', (e) => {
    if (!charCardOn) return;
    if (e.target && e.target.closest && (e.target.closest('#cmp-char-card') || e.target.closest('.cmp-char-info-btn'))) return;
    closeCharCard();
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && charCardOn) closeCharCard();
  });

  function renderScalePop() {
    const pop = $('#cmp-scale-pop');
    if (!pop) return;
    const scale = Number(state.hiresScale || 1);
    const { rules, w, h, custom } = displaySize();
    const batchMax = batchMaxFor(w, h, scale);
    const batchList = [];
    for (let v = 1; v <= batchMax; v += 1) batchList.push(v);
    const batchSize = Math.max(1, Math.min(batchMax, Number(state.batchSize || 1)));
    if (Number(state.batchSize || 1) > batchMax) {
      // 尺寸或放大倍率被调大后，原来的张数会超出预算，自动收敛过去。
      state.batchSize = batchMax;
      saveState();
    }
    const randomSeed = state.randomSeed !== false;
    const promptCn = state.promptCn === true;
    const upMode = modeOfState(state);
    const ditFamily = isDitFamily(state.baseFamily);
    // #182：Krea2 只认面板上的尺寸和张数，放大和提示词语言由模板与编码器决定。
    const krea2 = baseIsKrea2();
    const allowedScales = scaleOptionsFor(upMode, w, h);
    let scaleInList = allowedScales.some((v) => Math.abs(v - scale) < 0.001);
    if (!scaleInList && scale > 1.001) {
      // 切到潜空间模式后，当前倍数超出该尺寸的像素预算：当场收敛到允许的最大档。
      state.hiresScale = allowedScales[allowedScales.length - 1];
      saveState();
    }
    const effScale = Number(state.hiresScale || 1);
    pop.innerHTML = `
      <div class="cmp-param-head">出图参数</div>
      <div class="cmp-param-body">
        <div class="cmp-field">
          <label for="cmp-width-range">原始宽度 <b id="cmp-width-value">${w}</b> px</label>
          <input id="cmp-width-range" class="cmp-range" type="range"
            min="${rules.min}" max="${rules.max}" step="${rules.step}" value="${w}" />
        </div>
        <div class="cmp-field">
          <label for="cmp-height-range">原始高度 <b id="cmp-height-value">${h}</b> px</label>
          <input id="cmp-height-range" class="cmp-range" type="range"
            min="${rules.min}" max="${rules.max}" step="${rules.step}" value="${h}" />
        </div>
        <div class="cmp-size-hint">${rules.hint}</div>
        <button type="button" class="cmp-mini cmp-size-reset" id="cmp-size-reset">跟随模型默认尺寸</button>

        <div class="cmp-param-divider"></div>
        ${krea2 ? `
        <div class="cmp-field">
          <div class="cmp-size-hint"><b>Krea2 的出图参数是固定的</b>：8 步、CFG 1、采样器 er_sde、调度 simple，由模板写死（这套组合是 Krea2 官方给 turbo / OPD 的推荐值，改了只会变糊）。<br>这里调得动的只有上面两行原始尺寸和下面的张数。</div>
        </div>` : `
        ${ditFamily ? `
        <div class="cmp-field">
          <label>放大方式</label>
          <div class="cmp-scale-grid cmp-scale-grid-inline">
            <button type="button" class="cmp-scale-option ${upMode === 'refine' ? 'cmp-on' : ''}" data-hires-mode="refine"
              title="底模出完图后直接用 lanczos 放大到目标倍率，再按 1024 像素一块、块间重叠 64 做 denoise 0.08 的分块细化，拼缝用半块二次采样修补。不走 4x 像素超分模型，笔触不会被磨平；噪声只在小块内重新解释，脸和构图稳，代价是每块都要采样，比纯超分慢。">
              细化放大（分块）
            </button>
            <button type="button" class="cmp-scale-option ${upMode === 'pixel' ? 'cmp-on' : ''}" data-hires-mode="pixel"
              title="底模只出原始分辨率，再用 4x-UltraSharp 像素超分放大；不做潜空间二次采样，不会重绘改脸。">
              4× 像素超分
            </button>
            <button type="button" class="cmp-scale-option ${upMode === 'latent' ? 'cmp-on' : ''}" data-hires-mode="latent"
              title="潜空间二次采样 + 低幅度重绘，对细节改动比较大，可能会增加细节。Anima/MOSS 超过 4.5MP 会糊，倍率已按当前尺寸限档。">
              潜空间精修
            </button>
          </div>
          <div class="cmp-size-hint">「细化放大（分块）」＝ 原图直接按倍率用 lanczos 放大，再把大图切成 1024 一块逐块做 denoise 0.08 的细化（块间重叠 64），拼缝用半块二次采样修掉。不经 4x 像素超分，笔触不会被磨平；脸、构图也稳；代价是每块都要采样，比纯超分明显慢。本地缺 UltimateSDUpscale 或非 Anima/MOSS 底模时会退回全图细化并说明。</div>
        </div>` : ''}
        <div class="cmp-field">
          <label>放大倍率（在原始尺寸之后处理）</label>
          <div class="cmp-scale-grid">
            ${allowedScales.map((v) => `
              <button type="button" class="cmp-scale-option ${Math.abs(v - effScale) < 0.001 ? 'cmp-on' : ''}" data-scale="${v}">
                ${scaleLabel(v)}
              </button>
            `).join('')}
          </div>
          <div class="cmp-size-hint">${scaleHint(effScale, w, h, upMode)}</div>
        </div>`}

        <div class="cmp-param-divider"></div>
        <div class="cmp-field">
          <label>图片数量（同一次生成的张数）</label>
          <div class="cmp-scale-grid">
            ${batchList.map((v) => `
              <button type="button" class="cmp-scale-option ${v === batchSize ? 'cmp-on' : ''}" data-batch="${v}">
                ${v} 张
              </button>
            `).join('')}
          </div>
          <div class="cmp-size-hint">只控制生成批次，不会写进提示词；对话里直接说“出 3 张”仍然有效。<br>当前 ${w}×${h}${effScale > 1.001 ? ` ×${effScale}` : ''} 下单批最多 ${batchMax} 张，张数越多总耗时按张数线性增加。</div>
          <label class="cmp-switch-row" title="开启后一批多图每张各用独立随机种子；关闭则同一批从固定起始种子起每张依次 +1，全部走同一套完整采样（不再二次重绘）。只在 2 张及以上生效，不随预设保存。">
            <input type="checkbox" id="cmp-random-seed" ${randomSeed ? 'checked' : ''} />
            <span>随机种子（每张不同）</span>
          </label>
          <div class="cmp-size-hint">默认开启：一批多图时每张用独立随机种子；关掉则同一批从起始种子起每张依次 +1，所有图走同一套完整采样。详情里每张都会显示自己的种子，可直接单张复现。</div>
        </div>

        <div class="cmp-param-divider"></div>
        ${krea2 ? `
        <div class="cmp-field">
          <label>提示词语言</label>
          <div class="cmp-size-hint"><b>中文（Krea2 固定）</b>：Krea2 的 Qwen3-VL 编码器直接读中文自然语言，走的是整句描述而不是英文逗号标签；翻译成英文反而掉质量，所以这里不给切换。</div>
        </div>` : `
        <div class="cmp-field">
          <label>提示词语言</label>
          <label class="cmp-switch-row" title="默认关：你发中文，助手先把它理解成画面、补好光线氛围镜头，再写成英文提示词交给底模，Anima/MOSS 出图更准。打开＝中文原样送进文本编码器（跳过后端拦截），只建议做对照实验。">
            <input type="checkbox" id="cmp-prompt-cn" ${promptCn ? 'checked' : ''} />
            <span>中文提示词模式（实验）</span>
          </label>
          <div class="cmp-size-hint">关（默认）：中文由助手转写成英文提示词——会补合理的氛围、光影、镜头细节，但不会改动你说的人物、动作和场景。<br>开：中文原样进编码器。Anima/MOSS 的编码器认中文，但底模主要在英文样本上训练，画面容易“不听话”；SDXL/Illustrious/NoobAI 遇中文基本只出噪声。</div>
        </div>`}
      </div>`;

    const bindRange = (inputId, valueId, key) => {
      const input = $('#' + inputId, pop);
      const valueEl = $('#' + valueId, pop);
      input.addEventListener('pointerdown', (e) => e.stopPropagation());
      input.addEventListener('mousedown', (e) => e.stopPropagation());
      input.addEventListener('click', (e) => e.stopPropagation());
      input.addEventListener('input', (e) => {
        e.stopPropagation();
        valueEl.textContent = e.target.value;
        state[key] = Number(e.target.value);
      });
      input.addEventListener('change', (e) => {
        e.stopPropagation();
        state[key] = snapSize(e.target.value, rules);
        saveState();
        renderScalePop();
      });
    };
    bindRange('cmp-width-range', 'cmp-width-value', 'width');
    bindRange('cmp-height-range', 'cmp-height-value', 'height');

    $('#cmp-size-reset', pop).addEventListener('click', (e) => {
      e.stopPropagation();
      state.width = 0;
      state.height = 0;
      saveState();
      renderScalePop();
    });

    pop.querySelectorAll('.cmp-scale-option[data-scale]').forEach((item) => {
      item.addEventListener('click', (e) => {
        e.stopPropagation();
        state.hiresScale = Number(item.getAttribute('data-scale')) || 1;
        scaleMemoryByMode[modeOfState(state)] = state.hiresScale;
        saveState();
        renderScalePop();
      });
    });

    pop.querySelectorAll('.cmp-scale-option[data-hires-mode]').forEach((item) => {
      item.addEventListener('click', (e) => {
        e.stopPropagation();
        const mode = item.getAttribute('data-hires-mode');
        if (mode !== 'pixel' && mode !== 'latent' && mode !== 'refine') return;
        const oldMode = modeOfState(state);
        scaleMemoryByMode[oldMode] = Number(state.hiresScale) || 1;
        state.hiresMode = mode;
        const allowed = scaleOptionsFor(mode, w, h).map(Number);
        const remembered = Number(scaleMemoryByMode[mode]) || 0;
        if (allowed.includes(remembered)) {
          state.hiresScale = remembered;
        } else if (!allowed.includes(Number(state.hiresScale))) {
          state.hiresScale = allowed[allowed.length - 1];
        }
        saveState();
        renderScalePop();
      });
    });

    pop.querySelectorAll('.cmp-scale-option[data-batch]').forEach((item) => {
      item.addEventListener('click', (e) => {
        e.stopPropagation();
        state.batchSize = Math.max(1, Math.min(batchMax, Number(item.getAttribute('data-batch')) || 1));
        saveState();
        renderScalePop();
      });
    });
    if (charCardOn) requestAnimationFrame(() => positionCharCard($('.cmp-char-info-btn', pop)));

    const seedChk = $('#cmp-random-seed', pop);
    if (seedChk) {
      ['pointerdown', 'mousedown', 'click'].forEach((type) => {
        seedChk.addEventListener(type, (e) => e.stopPropagation());
      });
      seedChk.addEventListener('change', (e) => {
        e.stopPropagation();
        state.randomSeed = Boolean(e.target.checked);
        saveState();
      });
    }
    const promptCnChk = $('#cmp-prompt-cn', pop);
    if (promptCnChk) {
      ['pointerdown', 'mousedown', 'click'].forEach((type) => {
        promptCnChk.addEventListener(type, (e) => e.stopPropagation());
      });
      promptCnChk.addEventListener('change', (e) => {
        e.stopPropagation();
        state.promptCn = Boolean(e.target.checked);
        saveState();
      });
    }
  }

  function positionScalePop() {
    const btn = $('#cmp-scale-btn');
    const pop = $('#cmp-scale-pop');
    if (!btn || !pop) return;
    const r = btn.getBoundingClientRect();
    const width = 300;
    pop.style.width = `${width}px`;
    pop.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - width - 8))}px`;
    pop.style.bottom = `${Math.max(8, window.innerHeight - r.top + 8)}px`;
  }

  // 四个参数药丸（出图参数 / 真人程度 / 预设 / 锁图）不再画 ▾，
  // 展开时靠“蓝字 + 半透明蓝底”与底模按钮保持一致，这里统一跟随浮层开关。
  function syncPills() {
    [
      ['#cmp-scale-btn', '#cmp-scale-pop'],
      ['#cmp-realism-btn', '#cmp-realism-pop'],
      ['#cmp-preset-btn', '#cmp-preset-pop'],
      ['#cmp-lock-btn', '#cmp-lock-pop'],
      ['#cmp-cmd-btn', '#cmp-cmd-pop'],
    ].forEach(([btnSel, popSel]) => {
      const btn = $(btnSel);
      const pop = $(popSel);
      if (btn) btn.classList.toggle('cmp-open', Boolean(pop && pop.classList.contains('cmp-open')));
    });
  }

  function setScaleOpen(v) {
    scaleOpen = v;
    const pop = $('#cmp-scale-pop');
    if (pop) pop.classList.toggle('cmp-open', v);
    syncPills();
    if (v) {
      setOpen(false);
      setPresetOpen(false);
      setLockOpen(false);
      setRealismOpen(false);
      setCmdOpen(false);
      renderScalePop();
      requestAnimationFrame(positionScalePop);
    }
  }

  function positionRealismPop() {
    const btn = $('#cmp-realism-btn');
    const pop = $('#cmp-realism-pop');
    if (!btn || !pop) return;
    const r = btn.getBoundingClientRect();
    const width = 320;
    pop.style.width = `${width}px`;
    pop.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - width - 8))}px`;
    pop.style.bottom = `${Math.max(8, window.innerHeight - r.top + 8)}px`;
  }

  function setRealismOpen(v) {
    realismOpen = v;
    const pop = $('#cmp-realism-pop');
    if (pop) pop.classList.toggle('cmp-open', v);
    syncPills();
    if (!v) closeCharCard();
    if (v) {
      setOpen(false);
      setPresetOpen(false);
      setLockOpen(false);
      setScaleOpen(false);
      setCmdOpen(false);
      renderRealismPop();
      requestAnimationFrame(positionRealismPop);
    }
  }

  // ------------------------------------------------------------ 人物锁图面板

  const LOCK_SLIDERS = [
    { key: 'faceWeight', label: '人脸身份（FaceID）', min: 0.4, max: 1.1, step: 0.05 },
    { key: 'exprWeight', label: '表情 / 视线 / 头部角度（Plus-Face，0 关）', min: 0, max: 1.2, step: 0.05 },
    { key: 'styleWeight', label: '服装 / 发色 / 画风（需独立画风图，0 关）', min: 0, max: 1.1, step: 0.05 },
    { key: 'faceEnd', label: 'FaceID 结束比例', min: 0.5, max: 1, step: 0.05 },
    { key: 'exprEnd', label: '表情引导结束比例', min: 0.5, max: 1, step: 0.05 },
    { key: 'poseWeight', label: '姿势强度（DWPose，含手部）', min: 0, max: 1.4, step: 0.05 },
    { key: 'poseEnd', label: '姿势结束比例（越高动作越贴参考）', min: 0.5, max: 1, step: 0.05 },
  ];

  function refUrl(file) {
    return file ? `${API}/api/ref-file/${encodeURIComponent(file)}` : '';
  }

  function updateLock() {
    const btn = $('#cmp-lock-btn');
    if (!btn) return;
    const lk = state.lock || {};
    const label = $('.cmp-lock-label', btn);
    const locked = Boolean(lk.enabled && lk.face);
    if (label) {
      label.textContent = locked ? '锁图中' : '锁图';
    }
    btn.classList.toggle('cmp-lock-on', locked);
    btn.title = lk.face
      ? `人物锁图已${lk.enabled ? '开启' : '关闭'}：${lk.face}`
      : '人物锁图：上传人脸/姿势/服装参考，可视化调整 FaceID、IP-Adapter、DWPose';
  }

  function lockTile(kind, title, file) {
    const url = refUrl(file);
    return `
      <div class="cmp-lock-tile">
        <label class="cmp-upload ${file ? 'cmp-has-img' : ''}" data-kind="${kind}">
          ${
            file
              ? `<img src="${escapeAttr(url)}" alt="${escapeAttr(title)}" />`
              : `<span class="cmp-up-empty"><b>＋</b>${title}</span>`
          }
          <input type="file" accept="image/*" data-kind="${kind}" hidden />
          ${file ? `<button type="button" class="cmp-up-clear" data-clear="${kind}" title="移除">×</button>` : ''}
        </label>
        <div class="cmp-lock-tile-label">${title}</div>
      </div>`;
  }

  function renderLockPop() {
    const pop = $('#cmp-lock-pop');
    if (!pop) return;
    const lk = normalizeLock(state.lock);
    state.lock = lk;
    pop.innerHTML = `
      <div class="cmp-param-head">
        锁图
        <label class="cmp-lock-switch">
          <input type="checkbox" id="cmp-lock-enable" ${lk.enabled ? 'checked' : ''} />
          <span>${lk.enabled ? '已启用' : '已关闭'}</span>
        </label>
      </div>
      <div class="cmp-param-body cmp-lock-top">
        <div class="cmp-param-divider"></div>
      </div>
      <div class="cmp-param-body ${lk.enabled ? '' : 'cmp-lock-disabled'}">
        <div class="cmp-lock-grid cmp-lock-grid-3">
          ${lockTile('face', '人脸+表情（特写）', lk.face)}
          ${lockTile('pose', '姿势+手部（整身）', lk.pose)}
          ${lockTile('style', '服装画风（可选）', lk.style)}
        </div>
        <div class="cmp-size-hint">
          人脸特写走 FaceID 锁身份、Plus-Face 锁笑容/视线；姿势整身图走 DWPose（含手部关键点）锁动作；
          服装画风请单独传整身参考，不要用人脸特写顶替。仅 SDXL 系底模可用；MOSS / Anima / SD1.5 会明确提示不支持。
        </div>
        <label class="cmp-lock-hands">
          <input type="checkbox" id="cmp-lock-hands" ${lk.poseHands ? 'checked' : ''} />
          <span>锁定手部/手指关键点（抬手、撩发等动作建议开启）</span>
        </label>
        <div class="cmp-field cmp-lock-expr-row">
          <label for="cmp-lock-expr-mode">表情锁定</label>
          <select id="cmp-lock-expr-mode" class="cmp-select">
            <option value="auto"${lk.exprMode === 'auto' ? ' selected' : ''}>智能识别（明显笑/惊讶时自动强化）</option>
            <option value="smile"${lk.exprMode === 'smile' ? ' selected' : ''}>微笑</option>
            <option value="laugh"${lk.exprMode === 'laugh' ? ' selected' : ''}>大笑 / 张嘴笑</option>
            <option value="surprise"${lk.exprMode === 'surprise' ? ' selected' : ''}>惊讶</option>
            <option value="sad"${lk.exprMode === 'sad' ? ' selected' : ''}>难过</option>
            <option value="angry"${lk.exprMode === 'angry' ? ' selected' : ''}>生气</option>
            <option value="neutral"${lk.exprMode === 'neutral' ? ' selected' : ''}>无表情</option>
            <option value="off"${lk.exprMode === 'off' ? ' selected' : ''}>不附加表情词</option>
          </select>
        </div>
        <div class="cmp-param-divider"></div>
        ${LOCK_SLIDERS.map((cfg) => `
          <div class="cmp-field">
            <label for="cmp-lock-${cfg.key}">${cfg.label}
              <b id="cmp-lock-${cfg.key}-v">${Number(lk[cfg.key]).toFixed(2)}</b>
            </label>
            <input id="cmp-lock-${cfg.key}" class="cmp-range" type="range"
              min="${cfg.min}" max="${cfg.max}" step="${cfg.step}" value="${lk[cfg.key]}" />
          </div>
        `).join('')}
      </div>`;

    $('#cmp-lock-enable', pop).addEventListener('click', (e) => e.stopPropagation());
    $('#cmp-lock-enable', pop).addEventListener('change', (e) => {
      e.stopPropagation();
      state.lock.enabled = e.target.checked;
      if (state.lock.enabled && !state.lock.face) {
        // 启用但还没图：保持勾选，上传后自动生效；这里仅刷新提示。
      }
      saveState();
      updateLock();
      renderLockPop();
    });

    pop.querySelectorAll('.cmp-lock-tile .cmp-upload[data-kind]').forEach((item) => {
      // 点参考图槽不要冒泡出去，否则会被“外部点击”逻辑当成点到外面而关掉弹层。
      item.addEventListener('click', (e) => e.stopPropagation());
    });

    const handsChk = $('#cmp-lock-hands', pop);
    if (handsChk) {
      handsChk.addEventListener('click', (e) => e.stopPropagation());
      handsChk.addEventListener('change', (e) => {
        e.stopPropagation();
        state.lock.poseHands = e.target.checked;
        saveState();
      });
    }

    const exprModeSel = $('#cmp-lock-expr-mode', pop);
    if (exprModeSel) {
      exprModeSel.addEventListener('click', (e) => e.stopPropagation());
      exprModeSel.addEventListener('change', (e) => {
        e.stopPropagation();
        state.lock.exprMode = e.target.value;
        saveState();
      });
    }

    pop.querySelectorAll('input[type="file"]').forEach((input) => {
      input.addEventListener('click', (e) => e.stopPropagation());
      input.addEventListener('change', async (e) => {
        e.stopPropagation();
        const kind = input.getAttribute('data-kind');
        const file = e.target.files && e.target.files[0];
        if (!file) return;
        const empty = pop.querySelector(`.cmp-upload[data-kind="${kind}"] .cmp-up-empty`);
        if (empty) empty.textContent = '上传中…';
        try {
          const dataUrl = await new Promise((resolve, reject) => {
            const fr = new FileReader();
            fr.onload = () => resolve(fr.result);
            fr.onerror = reject;
            fr.readAsDataURL(file);
          });
          const r = await fetch(`${API}/api/ref-upload`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ kind, data_url: dataUrl }),
          });
          if (!r.ok) {
            const j = await r.json().catch(() => ({}));
            throw new Error(j.detail || `上传失败（${r.status}）`);
          }
          const j = await r.json();
          state.lock[kind] = j.file;
          state.lock.enabled = true;
          saveState();
          updateLock();
          renderLockPop();
        } catch (err) {
          // 不再用阻塞式 alert，失败原因就地写在槽位里，完整信息放 title。
          const msg = (err && err.message) || String(err);
          if (empty) {
            empty.textContent = `上传失败：${msg.slice(0, 36)}，点此重试`;
            empty.title = msg;
          }
        }
      });
    });

    pop.querySelectorAll('.cmp-up-clear').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        const kind = btn.getAttribute('data-clear');
        state.lock[kind] = '';
        saveState();
        updateLock();
        renderLockPop();
      });
    });

    LOCK_SLIDERS.forEach((cfg) => {
      const input = $(`#cmp-lock-${cfg.key}`, pop);
      const valueEl = $(`#cmp-lock-${cfg.key}-v`, pop);
      input.addEventListener('pointerdown', (e) => e.stopPropagation());
      input.addEventListener('mousedown', (e) => e.stopPropagation());
      input.addEventListener('click', (e) => e.stopPropagation());
      input.addEventListener('input', (e) => {
        e.stopPropagation();
        valueEl.textContent = Number(e.target.value).toFixed(2);
        state.lock[cfg.key] = Number(e.target.value);
      });
      input.addEventListener('change', (e) => {
        e.stopPropagation();
        state.lock[cfg.key] = Number(e.target.value);
        saveState();
      });
    });
  }

  // ------------------------------------------------------------ 常用指令
  // 改图 / 编辑只读「图片自己的快照」，底栏当前的面板设置并不参与；
  // 所以把常说的那几句存在这里，点一下直接填进输入框，按当轮文字生效。
  const CMD_STORE = 'cmp_quick_cmds_v1';
  // 系统直连指令——不可编辑、不可删除，点了不进输入框。
  // 以前这里只是塞一句 ⟦CMP-UPSCALE⟧ refine 2× 到输入框，其实还得过一遍本地大模型
  //（三份 system 里也没有这个 token 的规则，等于假直连）。现在点一下直接 POST 3030 的
  // /api/upscale-direct，服务端拼工作流跑 ComfyUI，结果接在对话末尾。
  const SYS_CMD_ID = '__cmp_sys_upscale';
  const SYS_CMD_TITLE = '细化保笔触放大';
  // 这条要自己选倍率，选好才能点；选过就记住。
  const SYS_SCALE_STORE = 'cmp_sys_scale_v1';
  const SYS_SCALES = ['1.5', '2', '2.5', '3', '3.5', '4'];

  // 直连卡按身份出，Anima 一条（分块细化）、Krea2 一条（SeedVR2）。
  // 用户自己写的常用指令是纯文本，不分家族（点了只填输入框，跟用户消息同类）。
  function directFamily() {
    const fam = identityFamily();
    if (fam === 'anima') return 'anima';
    if (fam === 'krea2draw' || fam === 'krea2') return 'krea2';
    const kind = currentPageKind();
    if (kind === 'kdraw' || kind === 'edit') return 'krea2';
    return 'anima';
  }

  function sysScale() {
    try {
      const v = String(localStorage.getItem(SYS_SCALE_STORE) || '');
      return SYS_SCALES.includes(v) ? v : '';
    } catch (e) {
      return '';
    }
  }

  function setSysScale(v) {
    try {
      if (v) localStorage.setItem(SYS_SCALE_STORE, String(v));
      else localStorage.removeItem(SYS_SCALE_STORE);
    } catch (e) {}
  }
  // 每条加一个「标题」——一句话概括这条要干什么，点条目仍然填正文；
  // 标题和正文都可以在编辑态里改，标题留空时自动取正文前 12 字。
  const CMD_DEFAULTS = [
    { title: '带细化再放大', text: '再放大一次这张，带细化，但笔触别糊，油画感要留住' },
    { title: '纯像素 2×', text: '放大这张到 2×，只要纯像素超分，不要细化' },
    { title: '按预设重出', text: '这张按面板预设的参数重出，别改脸' },
  ];

  function autoTitle(text) {
    const t = String(text || '').replace(/\s+/g, ' ').trim();
    if (!t) return '未命名指令';
    return t.length > 12 ? `${t.slice(0, 12)}…` : t;
  }

  function loadCmds() {
    try {
      const raw = localStorage.getItem(CMD_STORE);
      if (raw === null) {
        const seed = CMD_DEFAULTS.map((it, i) => ({
          id: `c${Date.now()}${i}`,
          title: it.title,
          text: it.text,
        }));
        localStorage.setItem(CMD_STORE, JSON.stringify(seed));
        return seed;
      }
      const arr = JSON.parse(raw);
      if (!Array.isArray(arr)) return [];
      return arr
        .filter((x) => x && typeof x.text === 'string' && x.text.trim())
        .map((x) => ({
          id: String(x.id || `c${Math.random().toString(36).slice(2)}`),
          // 老数据只有 text：先按三条默认文案对回原标题，对不上再取正文前 12 字。
          title: (() => {
            const t = String(x.title || '').trim();
            if (t) return t;
            const hit = CMD_DEFAULTS.find((d) => d.text === x.text);
            return hit ? hit.title : autoTitle(x.text);
          })(),
          text: String(x.text),
        }));
    } catch (e) {
      return [];
    }
  }

  function saveCmds(list) {
    try {
      localStorage.setItem(CMD_STORE, JSON.stringify(list));
    } catch (e) {
      /* 隐私模式下写不进去就算了，本次会话仍可用 */
    }
  }

  // 把一句话放进 Open WebUI 的输入框（Tiptap/ProseMirror），只填不发。
  // #chat-input 有时是外层容器、真正的可编辑节点是里面的 contenteditable，
  // 往容器里插入 + 在最外层派发 paste，ProseMirror 都不接，于是"点了没反应"。
  // 现在先找到真正能编辑的元素，插完再校验文本是否真的出现，失败返回 false 让调用方提示。
  function findComposer() {
    const usable = (el) =>
      !!el && (el.isContentEditable || el.tagName === 'TEXTAREA' || el.tagName === 'INPUT');
    const outer = document.getElementById('chat-input');
    if (outer) {
      if (usable(outer)) return outer;
      const inner = outer.querySelector('[contenteditable="true"], .ProseMirror, textarea');
      if (usable(inner)) return inner;
    }
    const pm = document.querySelector('.ProseMirror[contenteditable="true"]');
    if (usable(pm)) return pm;
    return null;
  }

  function readComposer(el) {
    if (!el) return '';
    if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') return String(el.value || '');
    return String(el.innerText || el.textContent || '');
  }

  function pushToChatInput(text) {
    const value = String(text || '').trim();
    if (!value) return false;
    const el = findComposer();
    if (!el) return false;
    const probe = value.slice(0, 6).replace(/\s+/g, '');
    const inserted = () => readComposer(el).replace(/\s+/g, '').includes(probe);
    try {
      el.focus();
      if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') {
        const start = Number.isFinite(el.selectionStart) ? el.selectionStart : el.value.length;
        const end = Number.isFinite(el.selectionEnd) ? el.selectionEnd : start;
        el.value = el.value.slice(0, start) + value + el.value.slice(end);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        return inserted();
      }
      // contenteditable：光标落到末尾再插，避免插到中间把已有文字切断
      const sel = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(el);
      range.collapse(false);
      sel.removeAllRanges();
      sel.addRange(range);
      let ok = false;
      try {
        ok = document.execCommand('insertText', false, value);
      } catch (e) {
        ok = false;
      }
      if (ok && inserted()) return true;
      // 退路 1：beforeinput（部分浏览器把 execCommand 拒掉）
      try {
        el.dispatchEvent(
          new InputEvent('beforeinput', {
            inputType: 'insertText',
            data: value,
            bubbles: true,
            cancelable: true,
          })
        );
      } catch (e) {}
      if (inserted()) return true;
      // 退路 2：paste 事件，Tiptap 会自己接
      try {
        const dt = new DataTransfer();
        dt.setData('text/plain', value);
        el.dispatchEvent(
          new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true })
        );
      } catch (e) {}
      return inserted();
    } catch (e) {
      return false;
    }
  }

  function positionCmdPop() {
    const btn = $('#cmp-cmd-btn');
    const pop = $('#cmp-cmd-pop');
    if (!btn || !pop) return;
    const r = btn.getBoundingClientRect();
    const width = Math.min(380, Math.max(280, window.innerWidth - 24));
    pop.style.width = `${width}px`;
    pop.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - width - 8))}px`;
    const maxH = Math.min(window.innerHeight * 0.7, 560);
    const h = Math.min(pop.scrollHeight || maxH, maxH);
    let top = r.top - h - 10;
    if (top < 8) top = 8;
    if (top + h > window.innerHeight - 8) top = Math.max(8, window.innerHeight - h - 8);
    pop.style.top = `${top}px`;
    pop.style.bottom = 'auto';
    pop.style.maxHeight = `${maxH}px`;
  }

  function startEditCmd(row, id) {
    const it = loadCmds().find((x) => x.id === id);
    if (!it) return;
    row.classList.add('cmp-cmd-editing');
    row.innerHTML = `
        <input class="cmp-cmd-title-input" type="text" spellcheck="false" placeholder="标题：一句话说明这条干什么" value="${escapeAttr(it.title || '')}" />
        <textarea class="cmp-cmd-input" rows="3" spellcheck="false" placeholder="正文：点条目时填进输入框的原话">${escapeHtml(it.text)}</textarea>
        <div class="cmp-cmd-edit-actions">
          <button type="button" class="cmp-icon-btn" data-act="save">保存</button>
          <button type="button" class="cmp-icon-btn" data-act="cancel">取消</button>
        </div>`;
    const ti = $('.cmp-cmd-title-input', row);
    const ta = $('.cmp-cmd-input', row);
    [ti, ta].forEach((el) => {
      if (!el) return;
      ['pointerdown', 'mousedown', 'click'].forEach((t) =>
        el.addEventListener(t, (e) => e.stopPropagation())
      );
      el.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
          e.stopPropagation();
          renderCmdPop();
          positionCmdPop();
        }
      });
    });
    if (ti) {
      ti.focus();
      try {
        ti.setSelectionRange(ti.value.length, ti.value.length);
      } catch (e) {}
    }
    $('[data-act="save"]', row)?.addEventListener('click', (e) => {
      e.stopPropagation();
      const text = String(ta ? ta.value : '').trim();
      const title = String(ti ? ti.value : '').trim();
      const list = loadCmds()
        .map((x) => (x.id === id ? { ...x, title, text } : x))
        .filter((x) => x.text.trim());
      saveCmds(list);
      renderCmdPop();
      positionCmdPop();
    });
    $('[data-act="cancel"]', row)?.addEventListener('click', (e) => {
      e.stopPropagation();
      renderCmdPop();
      positionCmdPop();
    });
  }

  function renderCmdPop() {
    const pop = $('#cmp-cmd-pop');
    if (!pop) return;
    const list = loadCmds();
    const sc = sysScale();
    // 直连卡按身份给一条，Anima 页只出分块细化，Krea2 两页只出 SeedVR2，
    // 不存在「拿错链去放大」的可能（后端还会按源图家族再拦一次）。
    const sysFam = directFamily();
    pop.innerHTML = `
      <div class="cmp-param-head">常用指令</div>
      <div class="cmp-param-body cmp-cmd-body">
        <div class="cmp-cmd-list">
          ${
            sysFam === 'anima'
              ? `<div class="cmp-cmd-item cmp-cmd-sys${sc ? '' : ' cmp-cmd-needscale'}" data-sys="1" data-fam="anima">
            <div class="cmp-cmd-head">
              <span class="cmp-cmd-title">${escapeHtml(SYS_CMD_TITLE)}</span>
              <span class="cmp-cmd-tools">
                <select class="cmp-cmd-scale" data-act="scale" title="选倍率，选好才能点">
                  <option value=""${sc ? '' : ' selected'}>倍率</option>
                  ${SYS_SCALES.map((v) => `<option value="${v}"${sc === v ? ' selected' : ''}>${v}×</option>`).join('')}
                </select>
                <span class="cmp-cmd-lock" title="系统直连指令，不可编辑/删除">🔒</span>
              </span>
            </div>
            <button type="button" class="cmp-cmd-use" data-act="use-sys" title="点一下直接放大（不填输入框）">直连放大 <span class="cmp-cmd-sys-tag">不经大模型</span></button>
            <div class="cmp-cmd-sub">把本对话最后一张图按选定倍率 lanczos 放大 + Anima 分块细化 0.08（1024 一块、重叠 64、半块补缝，不经像素超分），不经过本地大模型，出图直接进对话。</div>
          </div>`
              : `<div class="cmp-cmd-item cmp-cmd-sys" data-sys="1" data-fam="krea2">
            <div class="cmp-cmd-head">
              <span class="cmp-cmd-title">SeedVR2 2× 放大（Krea2）</span>
              <span class="cmp-cmd-tools">
                <span class="cmp-cmd-lock" title="系统直连指令，不可编辑/删除">🔒</span>
              </span>
            </div>
            <button type="button" class="cmp-cmd-use" data-act="use-sys" title="点一下直接放大（不填输入框）">直连放大 <span class="cmp-cmd-sys-tag">不经大模型</span></button>
            <div class="cmp-cmd-sub">把本对话最后一张图用 SeedVR2 7B 2× 放大（Krea2 那条链，单独跑、不叠 Kroma 底模），不经过本地大模型，出图直接进对话。</div>
          </div>`
          }
          ${
            list.length
              ? list
                  .map(
                    (it) => `
            <div class="cmp-cmd-item" data-id="${escapeAttr(it.id)}">
              <div class="cmp-cmd-head">
                <span class="cmp-cmd-title">${escapeHtml(it.title || autoTitle(it.text))}</span>
                <span class="cmp-cmd-tools">
                  <button type="button" class="cmp-icon-btn" data-act="edit" title="编辑标题和正文">✎</button>
                  <button type="button" class="cmp-icon-btn" data-act="del" title="删除这条">✕</button>
                </span>
              </div>
              <button type="button" class="cmp-cmd-use" data-act="use" title="点一下填进输入框">${escapeHtml(it.text)}</button>
            </div>`
                  )
                  .join('')
              : '<div class="cmp-size-hint">还没有常用指令，点下面「新增一条」写一句。</div>'
          }
        </div>
        <button type="button" class="cmp-icon-btn cmp-cmd-add" data-act="add">+ 新增一条</button>
        <div class="cmp-size-hint">点卡片任意处会直接填进输入框（不会自动发送；右上角 ✎ 编辑 / ✕ 删除）；改图、编辑按当轮这句话执行，不看底栏当前面板设置。</div>
        <div class="cmp-size-hint">带 🔒 的是系统直连指令：点了不进输入框、也不经过本地大模型，直接把本对话最后一张图跑一遍 ComfyUI 放大（Anima 页给分块细化，Krea2 页给 SeedVR2），出图接在对话末尾。</div>
      </div>`;

    const sel = $('[data-act="scale"]', pop);
    if (sel) {
      ['pointerdown', 'mousedown', 'click'].forEach((t) =>
        sel.addEventListener(t, (e) => e.stopPropagation())
      );
      sel.addEventListener('change', () => {
        setSysScale(sel.value);
        const item = pop.querySelector('.cmp-cmd-sys');
        if (item) item.classList.toggle('cmp-cmd-needscale', !sel.value);
      });
    }

    // 点卡片任意处都能触发（标题、说明、空白处），只有右上角那组工具（倍率下拉 / ✎ / ✕ / 🔒）不触发。
    const sysRow = pop.querySelector('.cmp-cmd-sys');
    if (sysRow) {
      const famSel = sysRow.getAttribute('data-fam') || 'anima';
      sysRow.title = famSel === 'anima'
        ? '点卡片任意处直接放大（右上角选倍率）'
        : '点卡片任意处直接放大';
      sysRow.addEventListener('click', async (e) => {
        if (e.target.closest('.cmp-cmd-tools')) return;
        e.stopPropagation();
        let scaleV = 2;
        if (famSel === 'anima') {
          const v = sysScale();
          if (!v) {
            // 没选倍率就不让跑，抖一下把注意力引到倍率栏。
            const item = pop.querySelector('.cmp-cmd-sys');
            if (item) {
              item.classList.remove('cmp-cmd-shake');
              void item.offsetWidth;
              item.classList.add('cmp-cmd-shake');
            }
            if (sel) sel.focus();
            return;
          }
          scaleV = parseFloat(v) || 2;
        }
        const chatId = chatIdFromUrl();
        if (!chatId) {
          alert('先打开一个对话，再点直连放大（要按这个对话的最后一张图来放大）。');
          return;
        }
        const btn = sysRow.querySelector('[data-act="use-sys"]');
        const oldHtml = btn ? btn.innerHTML : '';
        setCmdOpen(false);
        setStatus(
          famSel === 'anima'
            ? '直连放大：lanczos 放大 + Anima 分块细化，约 1 分钟…'
            : '直连放大：SeedVR2 2×，约 10~20 秒…'
        );
        if (btn) {
          btn.disabled = true;
          btn.innerHTML = '直连放大中…';
        }
        try {
          const r = await fetch(`${API}/api/upscale-direct`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ chat_id: chatId, family: famSel, scale: scaleV }),
          });
          const d = await r.json().catch(() => ({}));
          const msg = d.detail || d.error || `HTTP ${r.status}`;
          if (!r.ok || !d.ok) throw new Error(msg);
          setStatus(`直连放大完成：${d.mode || ''}，${d.seconds || '?'} 秒`);
          // 成功不弹 alert（原生弹窗会卡住页面），只在药丸上留一句再自刷。
          btn && (btn.innerHTML = '已完成，刷新中…');
          await new Promise((r) => setTimeout(r, 900));
          location.reload();
        } catch (err) {
          setStatus('直连放大失败');
          alert('直连放大失败：' + (err && err.message ? err.message : err));
          if (btn) {
            btn.disabled = false;
            btn.innerHTML = oldHtml;
          }
          setCmdOpen(true);
        }
      });
    }

    pop.querySelectorAll('.cmp-cmd-item').forEach((row) => {
      if (row.getAttribute('data-sys')) return;
      const id = row.getAttribute('data-id');
      row.title = '点卡片任意处填进输入框（右上角 ✎ 编辑 / ✕ 删除）';
      // 整张卡片都可点（标题行、空白处也算），点 ✎ / ✕ 不会触发填充
      row.addEventListener('click', (e) => {
        if (row.classList.contains('cmp-cmd-editing')) return;
        if (e.target.closest('.cmp-cmd-tools')) return;
        e.stopPropagation();
        const it = loadCmds().find((x) => x.id === id);
        if (!it) return;
        setCmdOpen(false);
        if (!pushToChatInput(it.text)) {
          // 输入框还没挂载（新会话首屏极短瞬间）：提示一句，别静默失败。
          alert('没能把文字放进输入框：请先把光标点进输入框，再点一次这条指令。');
        }
      });
      $('[data-act="edit"]', row)?.addEventListener('click', (e) => {
        e.stopPropagation();
        startEditCmd(row, id);
        positionCmdPop();
      });
      $('[data-act="del"]', row)?.addEventListener('click', (e) => {
        e.stopPropagation();
        saveCmds(loadCmds().filter((x) => x.id !== id));
        renderCmdPop();
        positionCmdPop();
      });
    });

    $('[data-act="add"]', pop)?.addEventListener('click', (e) => {
      e.stopPropagation();
      const id = `c${Date.now()}`;
      saveCmds([
        ...loadCmds(),
        { id, title: '新指令', text: '新指令：说清要做什么，例如「把这张图的脸部再细化一遍，背景别动」' },
      ]);
      renderCmdPop();
      positionCmdPop();
      const row = pop.querySelector(`.cmp-cmd-item[data-id="${id}"]`);
      if (row) {
        startEditCmd(row, id);
        positionCmdPop();
      }
    });
  }

  function setCmdOpen(v) {
    cmdOpen = v;
    const pop = $('#cmp-cmd-pop');
    if (pop) {
      pop.classList.toggle('cmp-open', v);
      syncPills();
      // 内联 display 兜底：样式表命中旧缓存时面板也能开。
      pop.style.display = v ? 'flex' : 'none';
      if (v) {
        pop.style.position = 'fixed';
        pop.style.zIndex = '9500';
      }
    }
    if (v) {
      setOpen(false);
      setScaleOpen(false);
      setPresetOpen(false);
      setLockOpen(false);
      setRealismOpen(false);
      renderCmdPop();
      positionCmdPop();
      requestAnimationFrame(positionCmdPop);
    }
  }

  function positionLockPop() {
    const btn = $('#cmp-lock-btn');
    const pop = $('#cmp-lock-pop');
    if (!btn || !pop) return;
    const r = btn.getBoundingClientRect();
    const width = Math.min(340, Math.max(260, window.innerWidth - 24));
    pop.style.width = `${width}px`;
    pop.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - width - 8))}px`;
    // 先算高度再定位，避免面板顶部被视口顶出去（之前用 bottom 定位，面板较高时上半部分会被裁掉）。
    const maxH = Math.min(window.innerHeight * 0.76, 680);
    const h = Math.min(pop.scrollHeight || maxH, maxH);
    let top = r.top - h - 10;
    if (top < 8) top = 8;
    if (top + h > window.innerHeight - 8) top = Math.max(8, window.innerHeight - h - 8);
    pop.style.top = `${top}px`;
    pop.style.bottom = 'auto';
    pop.style.maxHeight = `${maxH}px`;
  }

  function setLockOpen(v) {
    lockOpen = v;
    const pop = $('#cmp-lock-pop');
    if (pop) {
      pop.classList.toggle('cmp-open', v);
      syncPills();
      // 内联 display 兜底：即使样式表命中了旧缓存或加载失败，面板也能显示出来。
      pop.style.display = v ? 'flex' : 'none';
      if (v) {
        pop.style.position = 'fixed';
        pop.style.zIndex = '9500';
      }
    }
    if (v) {
      setOpen(false);
      setScaleOpen(false);
      setPresetOpen(false);
      setRealismOpen(false);
      setCmdOpen(false);
      try {
        renderLockPop();
      } catch (err) {
        if (pop) {
          pop.innerHTML = `<div class="cmp-param-head">锁图</div>
            <div class="cmp-param-body"><div class="cmp-size-hint">面板渲染出错：${escapeHtml(err && err.message ? err.message : String(err))}</div></div>`;
        }
        throw err;
      }
      positionLockPop();
      requestAnimationFrame(positionLockPop);
    }
  }

  function defaultPresetName() {
    const d = new Date();
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  }

  function presetSettings() {
    const hires = normalizedHiresForSave(state);
    if (hires.scale !== Number(state.hiresScale || 1)) {
      state.hiresScale = hires.scale;
      saveState();
    }
    return {
      base: state.base || '',
      baseKind: state.baseKind || '',
      baseFamily: state.baseFamily || '',
      loraMode: state.loraMode || 'auto',
      loras: (state.loras || []).filter((x) => x && x.name).map((x) => ({
        ...x,
        // 预设保存每张 LoRA 的触发词、正反向固定词和示范采样元数据快照；摘要小字不展示这些。
        fixed_words: loraFixedWords(x.name),
        fixed_negative: loraFixedNegative(x.name),
        fixed_params: fixedParamsForSave(loraFixedParams(x.name)),
      })),
      manualPins: Array.isArray(state.manualPins) ? state.manualPins.filter(Boolean) : [],
      // 放大方式与倍率分别落盘；旧预设没有方式时由 presetHiresMode 按家族解释。
      hiresMode: hires.mode,
      hiresScale: hires.scale,
      batchSize: Math.max(1, Math.min(8, Number(state.batchSize || 1))),
      width: Number(state.width || 0),
      height: Number(state.height || 0),
      realismOn: state.realismOn !== false,
      renderLevel: LEVEL_LABELS[state.renderLevel] ? state.renderLevel : 'auto',
      faceLevel: FACE_LABELS[state.faceLevel] ? state.faceLevel : 'auto',
      characterMode: CHAR_LABELS[state.characterMode] ? state.characterMode : 'auto',
      //   自改档位词随预设保存（空对象＝全用工具默认）。
      levelWords: state.levelWords && typeof state.levelWords === 'object' ? state.levelWords : {},
      lock: normalizeLock(state.lock),
    };
  }

  // 按显示宽度截断：全角（中文/全角符号）记 2，半角记 1；maxCols=16 即 8 个全角位。
  function clipCodeWidth(name, maxCols = 16) {
    const s = shortName(name);
    let width = 0;
    let out = '';
    for (const ch of s) {
      const code = ch.codePointAt(0);
      const w = (code >= 0x1100 && (
        code <= 0x115f || code === 0x2329 || code === 0x232a ||
        (code >= 0x2e80 && code <= 0xa4cf && code !== 0x303f) ||
        (code >= 0xac00 && code <= 0xd7a3) ||
        (code >= 0xf900 && code <= 0xfaff) ||
        (code >= 0xfe30 && code <= 0xfe6f) ||
        (code >= 0xff00 && code <= 0xff60) ||
        (code >= 0xffe0 && code <= 0xffe6) ||
        (code >= 0x1f300 && code <= 0x1faff)
      )) ? 2 : 1;
      if (width + w > maxCols) return out + '…';
      out += ch;
      width += w;
    }
    return out;
  }

  function loraModeLabel(mode) {
    if (mode === 'none') return '不用Lora';
    if (mode === 'manual' || mode === 'selected') return '手动选Lora';
    return '自动Lora';
  }

  function presetSummary(settings) {
    const s = settings || {};
    const parts = [];
    parts.push(s.base ? clipCodeWidth(s.base, 24) : '自动模型');

    // 手动启停区当前启用的 LoRA；每个代号最多 8 个全角位，权重跟在后面。
    const enabled = Array.isArray(s.loras) ? s.loras.filter((x) => x && x.name) : [];
    if (enabled.length) {
      const text = enabled.map((x) => {
        const w = x.weight != null && x.weight !== '' ? ` ${Number(x.weight)}` : '';
        // 自选的触发词（不是作者默认那个）在权重后标一句「（自选触发）」；默认和「不注入」都不占字
        const def = (loraTriggers(x.name)[0] || {}).text || '';
        const tr = x.trigger && x.trigger !== def ? '（自选触发）' : '';
        return `${clipCodeWidth(x.name)}${w}${tr}`;
      }).join('、');
      parts.push(text);
    } else {
      parts.push('未选Lora');
    }

    parts.push(loraModeLabel(s.loraMode));

    // 原始分辨率：没存自定义值时显示该底模族的默认值。
    const w = Number(s.width || 0);
    const h = Number(s.height || 0);
    let rw = w;
    let rh = h;
    if (!(rw > 0 && rh > 0)) {
      const fam = s.baseFamily || state.baseFamily || '';
      const fakeState = { baseFamily: fam };
      const rules = sizeRulesFor(fam);
      rw = rules.defaultW;
      rh = rules.defaultH;
    }
    parts.push(`${rw}×${rh}`);

    const scale = Number(s.hiresScale || 1);
    if (scale > 1.001) {
      const { mode } = presetHiresMode(s);
      parts.push(`${scaleLabel(scale)}${mode === 'pixel' ? '像素超分' : (mode === 'refine' ? '直放+分块细化' : '潜空间放大')}`);
    } else {
      parts.push('不放大');
    }

    // 真人程度三项：摘要原来只写底模 / LoRA / 分辨率 / 放大，缺了这三项，
    // 按「真人程度」面板里的顺序补在放大倍率之后，不截断行数。
    if (s.realismOn === false) {
      parts.push('已关闭');
    } else {
      const lv = LEVEL_LABELS[s.renderLevel] || '自动';
      const fc = FACE_LABELS[s.faceLevel] || '自动';
      const ch = CHAR_LABELS[s.characterMode] || '自动';
      parts.push(lv === '自动' && fc === '自动' && ch === '自动'
        ? '全自动'
        : `${lv}／${fc}／${ch}`);
    }
    return parts.join(' · ');
  }

  async function presetApi(path, options) {
    const r = await fetch(`${API}${path}`, {
      method: options && options.method ? options.method : 'GET',
      headers: { 'Content-Type': 'application/json' },
      body: options && options.body ? JSON.stringify(options.body) : undefined,
      cache: 'no-store',
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok || data.ok === false) {
      throw new Error(data.detail || `HTTP ${r.status}`);
    }
    return data;
  }

  async function loadPresets() {
    try {
      const data = await presetApi('/api/presets');
      presets = Array.isArray(data.presets) ? data.presets : [];
      presetProjects = Array.isArray(data.projects) ? data.projects : [];
      presetsLoaded = true;
    } catch (e) {
      presets = [];
      presetProjects = [];
      presetsLoaded = false;
      presetNotice = `预设读取失败：${e.message || e}`;
    }
    renderPresetPop();
  }

  let presetNotice = '';
  let presetSaving = false; // 保存中防连点，避免多按一次多出一条「未命名预设」

  // 预设创建时间：帮助用户回忆这份预设是什么时候调出来的。
  // created_at 是秒级时间戳；老文件没有该字段时后端会退化为文件修改时间。
  function presetCreatedText(p) {
    const ts = Number(p && p.created_at) || 0;
    if (!ts) return '';
    const d = new Date(ts * 1000);
    if (Number.isNaN(d.getTime())) return '';
    const p2 = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())} ${p2(d.getHours())}:${p2(d.getMinutes())}`;
  }

  // 预设引用的模型被改名/删除时，后端 /api/presets 会在 resource 里给出状态。
  // 这里只负责展示，并允许把旧引用一键关联到模糊匹配到的现存文件（同时改写预设 JSON）。
  function presetResourceWarnsHtml(p) {
    const rw = p && p.resource;
    if (!rw) return '';
    const rows = [];
    const pushOne = (kind, r) => {
      if (!r || r.status === 'ok' || r.status === 'empty') return;
      const oldFull = String(r.name || '');
      const old = shortName(oldFull);
      if (r.status === 'renamed') {
        const neuFull = String(r.resolved || '');
        rows.push({
          kind, oldFull, newFull: neuFull,
          text: `「${old}」已改名为「${shortName(neuFull)}」`,
          btn: neuFull ? '更新引用' : '',
        });
      } else {
        const sugFull = Array.isArray(r.suggest) && r.suggest[0] ? String(r.suggest[0]) : '';
        rows.push({
          kind, oldFull, newFull: sugFull,
          text: sugFull
            ? `「${old}」文件已删除或改名，可能是「${shortName(sugFull)}」`
            : `「${old}」文件已删除或改名`,
          btn: sugFull ? '关联到此文件' : '',
        });
      }
    };
    (Array.isArray(rw.loras) ? rw.loras : []).forEach((r) => pushOne('lora', r));
    if (rw.base) pushOne('base', rw.base);
    if (!rows.length) return '';
    return `<div class="cmp-preset-warns">${rows.map((r) => `
      <div class="cmp-preset-warn ${r.newFull ? 'is-action' : 'is-missing'}">
        <span class="cmp-preset-warn-txt">${escapeHtml(r.text)}</span>
        ${r.btn ? `<button type="button" class="cmp-preset-relink"
          data-relink-kind="${r.kind}"
          data-relink-old="${escapeAttr(r.oldFull)}"
          data-relink-new="${escapeAttr(r.newFull)}">${escapeHtml(r.btn)}</button>` : ''}
      </div>`).join('')}</div>`;
  }

  // 预设卡片（普通区与项目内共用一套结构和事件）
  function presetCardHtml(p) {
    return `
      <div class="cmp-preset-item ${p.pinned ? 'cmp-pinned' : ''}">
        <button type="button" class="cmp-preset-main" data-apply="${escapeAttr(p.id)}" title="应用此预设">
          <span class="cmp-preset-name">${p.pinned ? '<span class="cmp-pin-ico">📌</span>' : ''}${escapeHtml(p.name)}</span>
          <span class="cmp-preset-meta">${escapeHtml(presetSummary(p.settings))}</span>
          ${presetCreatedText(p) ? `<span class="cmp-preset-time">创建于 ${escapeHtml(presetCreatedText(p))}</span>` : ''}
        </button>
        ${presetResourceWarnsHtml(p)}
        <button type="button" class="cmp-preset-more" data-menu="${escapeAttr(p.id)}" title="预设操作" aria-label="预设操作">⋯</button>
      </div>`;
  }

  // 「项目」区：一行只放名字（一行厚度），展开后把里面的预设平铺出来，不再套滚动框。
  function presetProjectsHtml(items, q) {
    if (!presetProjects.length) return '';
    const known = new Set(presetProjects.map((p) => p.id));
    const blocks = presetProjects.map((proj) => {
      const mine = items.filter((p) => p.project === proj.id);
      const open = q ? true : Boolean(presetProjectOpen[proj.id]);
      return `
        <div class="cmp-proj ${open ? 'cmp-proj-open' : ''}">
          <div class="cmp-proj-head">
            <button type="button" class="cmp-proj-toggle" data-proj-toggle="${escapeAttr(proj.id)}" title="${open ? '收起' : '展开'}该项目">
              <span class="cmp-proj-caret">${open ? '▾' : '▸'}</span>
              <span class="cmp-proj-name">${proj.pinned ? '<span class="cmp-pin-ico">📌</span>' : ''}${escapeHtml(proj.name)}</span>
              <span class="cmp-proj-count">${mine.length}</span>
            </button>
            <button type="button" class="cmp-preset-more cmp-proj-more" data-proj-menu="${escapeAttr(proj.id)}" title="项目操作" aria-label="项目操作">⋯</button>
          </div>
          ${open ? `
            <div class="cmp-proj-body">
              ${mine.length
                ? mine.map(presetCardHtml).join('')
                : `<div class="cmp-empty cmp-empty-in">${q ? '没有匹配的预设' : '空项目：保存预设后，在该预设的「⋯ → 移入项目」里放进来。'}</div>`}
            </div>` : ''}
        </div>`;
    }).join('');
    // 项目 id 已失效的预设按普通预设显示，避免整条消失
    void known;
    return `<div class="cmp-preset-projects"><div class="cmp-proj-sec-label">项目</div>${blocks}</div>`;
  }

  function renderPresetPop(options = {}) {
    const pop = $('#cmp-preset-pop');
    if (!pop) return;
    // 点三点/置顶等操作会整体重建列表；默认保留滚动位置，避免滚到底部后菜单一弹就跳回顶部。
    const prevBody = pop.querySelector('.cmp-preset-body');
    if (!options.resetScroll && prevBody) presetScrollTop = prevBody.scrollTop;
    if (options.resetScroll) presetScrollTop = 0;
    $('#cmp-preset-row-float')?.remove();
    $('#cmp-proj-row-float')?.remove();
    const q = presetQuery.trim().toLowerCase();
    const items = q ? presets.filter((p) => String(p.name || '').toLowerCase().includes(q)) : presets;
    const projIds = new Set(presetProjects.map((p) => p.id));
    const looseItems = items.filter((p) => !p.project || !projIds.has(p.project));

    pop.innerHTML = `
      <div class="cmp-param-head">预设</div>
      <div class="cmp-preset-body">
        <input id="cmp-preset-search" class="cmp-search" type="search" placeholder="搜索预设文件名…" value="${escapeAttr(presetQuery)}" />
        <div class="cmp-preset-actions">
          <button type="button" class="cmp-primary cmp-preset-save" id="cmp-preset-save">保存预设</button>
          <button type="button" class="cmp-icon-btn" id="cmp-preset-newproj">新建项目</button>
          <button type="button" class="cmp-icon-btn" id="cmp-preset-folder">打开文件夹</button>
        </div>
        ${presetProjectsHtml(items, q)}
        ${presetProjects.length ? '<div class="cmp-preset-divider"></div>' : ''}
        <div id="cmp-preset-list" class="cmp-preset-list">
          ${looseItems.length ? looseItems.map(presetCardHtml).join('') : (presetProjects.length
            ? '<div class="cmp-empty cmp-empty-in">普通区没有预设了，都在上面的项目里。</div>'
            : `<div class="cmp-empty">${q ? '没有匹配的预设' : '还没有预设；先调好模型和出图参数，再点“保存预设”。'}</div>`)}
        </div>
        ${presetNotice ? `<div class="cmp-preset-notice">${escapeHtml(presetNotice)}</div>` : ''}
      </div>
      <div class="cmp-preset-foot">预设保存的是绘图模型、出图参数（不包括图数设置）、真人程度的设置。</div>`;

    const presetBody = $('.cmp-preset-body', pop);
    if (presetBody) presetBody.scrollTop = presetScrollTop;

    const search = $('#cmp-preset-search', pop);
    search.addEventListener('pointerdown', (e) => e.stopPropagation());
    search.addEventListener('click', (e) => e.stopPropagation());
    search.addEventListener('input', (e) => {
      e.stopPropagation();
      presetQuery = e.target.value;
      presetMenuId = '';
      renderPresetPop({ resetScroll: true });
      const next = $('#cmp-preset-search', pop);
      if (next) {
        next.focus();
        next.setSelectionRange(next.value.length, next.value.length);
      }
    });

    $('#cmp-preset-save', pop).addEventListener('click', async (e) => {
      e.stopPropagation();
      if (presetSaving) return;
      const name = await openNameDialog({ title: '保存预设', value: defaultPresetName(), confirmText: '保存' });
      if (!name) return;
      presetSaving = true;
      try {
        presetNotice = '正在保存…';
        renderPresetPop();
        await presetApi('/api/presets/save', { method: 'POST', body: { name, settings: presetSettings() } });
        currentPresetName = String(name || '');
        presetQuery = '';
        presetNotice = '';
        await loadPresets();
      } catch (err) {
        presetNotice = `保存失败：${err.message || err}`;
        renderPresetPop();
      } finally {
        presetSaving = false;
      }
    });

    $('#cmp-preset-folder', pop).addEventListener('click', async (e) => {
      e.stopPropagation();
      try {
        await presetApi('/api/presets/open-folder', { method: 'POST', body: {} });
      } catch (err) {
        presetNotice = `打开文件夹失败：${err.message || err}`;
        renderPresetPop();
      }
    });

    $('#cmp-preset-newproj', pop).addEventListener('click', async (e) => {
      e.stopPropagation();
      const name = await openNameDialog({ title: '新建项目', value: '', confirmText: '创建' });
      if (!name) return;
      try {
        const res = await presetApi('/api/presets/projects/create', { method: 'POST', body: { name } });
        const pid = res && res.project ? res.project.id : '';
        if (pid) presetProjectOpen[pid] = true;
        presetNotice = '';
        await loadPresets();
      } catch (err) {
        presetNotice = `新建项目失败：${err.message || err}`;
        renderPresetPop();
      }
    });

    pop.querySelectorAll('[data-proj-toggle]').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const id = btn.getAttribute('data-proj-toggle');
        presetProjectOpen[id] = !presetProjectOpen[id];
        presetMenuId = '';
        presetProjectMenuId = '';
        renderPresetPop();
      });
    });

    pop.querySelectorAll('[data-proj-menu]').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const id = btn.getAttribute('data-proj-menu');
        presetProjectMenuId = presetProjectMenuId === id ? '' : id;
        presetMenuId = '';
        renderPresetPop();
      });
    });

    pop.querySelectorAll('[data-apply]').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const p = presets.find((x) => x.id === btn.getAttribute('data-apply'));
        if (p) applyPreset(p);
      });
    });

    pop.querySelectorAll('[data-menu]').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const id = btn.getAttribute('data-menu');
        presetMenuId = presetMenuId === id ? '' : id;
        presetProjectMenuId = '';
        renderPresetPop();
      });
    });

    pop.querySelectorAll('[data-relink-kind]').forEach((btn) => {
      btn.addEventListener('click', async (e) => {
        e.stopPropagation();
        const kind = btn.getAttribute('data-relink-kind');
        const oldName = btn.getAttribute('data-relink-old');
        const newName = btn.getAttribute('data-relink-new');
        if (!oldName || !newName) return;
        btn.disabled = true;
        const oldText = btn.textContent;
        btn.textContent = '关联中…';
        try {
          const res = await presetApi('/api/resource-relink', {
            method: 'POST',
            body: { kind, old: oldName, new: newName },
          });
          const n = Array.isArray(res.presets_updated) ? res.presets_updated.length : 0;
          presetNotice = `已把「${shortName(oldName)}」更新为「${shortName(newName)}」${n ? `（同步 ${n} 份预设）` : ''}`;
          await loadPresets();
        } catch (err) {
          presetNotice = `关联失败：${err.message || err}`;
          renderPresetPop();
        }
      });
    });

    if (presetMenuId) {
      const p = presets.find((x) => x.id === presetMenuId);
      const moreBtn = pop.querySelector(`[data-menu="${cssEscape(presetMenuId)}"]`);
      if (p && moreBtn) {
        const menu = document.createElement('div');
        menu.id = 'cmp-preset-row-float';
        menu.className = 'cmp-preset-rowmenu cmp-open';
        menu.innerHTML = `
          <button type="button" data-action="pin" data-id="${escapeAttr(p.id)}">${p.pinned ? '取消置顶' : '置顶'}</button>
          <button type="button" data-action="info" data-id="${escapeAttr(p.id)}">详细信息</button>
          <button type="button" data-action="move" data-id="${escapeAttr(p.id)}">移入项目…</button>
          <button type="button" data-action="rename" data-id="${escapeAttr(p.id)}">重命名</button>
          <button type="button" class="cmp-danger" data-action="delete" data-id="${escapeAttr(p.id)}">删除</button>`;
        document.body.appendChild(menu);
        positionPresetRowMenu(moreBtn, menu);
        menu.addEventListener('pointerdown', (e) => e.stopPropagation());
        menu.addEventListener('click', (e) => e.stopPropagation());

        menu.querySelectorAll('button[data-action]').forEach((btn) => {
          btn.addEventListener('click', async (e) => {
            e.stopPropagation();
            const id = btn.getAttribute('data-id');
            const action = btn.getAttribute('data-action');
            const target = presets.find((x) => x.id === id);
            presetMenuId = '';
            menu.remove();
            if (!target) return;
            try {
              if (action === 'info') {
                openPresetDetail(target);
                return;
              }
              if (action === 'move') {
                const pid = await openMoveDialog(target);
                if (pid === null) return;
                await presetApi('/api/presets/projects/move', { method: 'POST', body: { id, project: pid } });
                if (pid) presetProjectOpen[pid] = true;
                await loadPresets();
                return;
              }
              if (action === 'rename') {
                const name = await openNameDialog({ title: '重命名预设', value: target.name, confirmText: '保存' });
                if (!name) return;
                await presetApi('/api/presets/rename', { method: 'POST', body: { id, name } });
              } else if (action === 'pin') {
                await presetApi('/api/presets/pin', { method: 'POST', body: { id, pinned: !target.pinned } });
              } else if (action === 'delete') {
                const okDel = await openConfirmDialog({
                  title: '删除预设',
                  message: `确定删除预设“${target.name}”吗？\n只删除预设文件，不删除图片和模型。`,
                  confirmText: '删除',
                  danger: true,
                });
                if (!okDel) return;
                await presetApi('/api/presets/delete', { method: 'POST', body: { id } });
              }
              await loadPresets();
            } catch (err) {
              presetNotice = `${action}失败：${err.message || err}`;
              renderPresetPop();
            }
          });
        });
      } else {
        presetMenuId = '';
      }
    }

    if (presetProjectMenuId) {
      const proj = presetProjects.find((x) => x.id === presetProjectMenuId);
      const projBtn = pop.querySelector(`[data-proj-menu="${cssEscape(presetProjectMenuId)}"]`);
      if (proj && projBtn) {
        const menu = document.createElement('div');
        menu.id = 'cmp-proj-row-float';
        menu.className = 'cmp-preset-rowmenu cmp-open';
        menu.innerHTML = `
          <button type="button" data-paction="pin" data-id="${escapeAttr(proj.id)}">${proj.pinned ? '取消置顶' : '置顶'}</button>
          <button type="button" data-paction="rename" data-id="${escapeAttr(proj.id)}">重命名</button>
          <button type="button" class="cmp-danger" data-paction="delete" data-id="${escapeAttr(proj.id)}">删除</button>`;
        document.body.appendChild(menu);
        positionPresetRowMenu(projBtn, menu);
        menu.addEventListener('pointerdown', (e) => e.stopPropagation());
        menu.addEventListener('click', (e) => e.stopPropagation());
        menu.querySelectorAll('button[data-paction]').forEach((btn) => {
          btn.addEventListener('click', async (e) => {
            e.stopPropagation();
            const id = btn.getAttribute('data-id');
            const action = btn.getAttribute('data-paction');
            const target = presetProjects.find((x) => x.id === id);
            presetProjectMenuId = '';
            menu.remove();
            if (!target) return;
            try {
              if (action === 'rename') {
                const name = await openNameDialog({ title: '重命名项目', value: target.name, confirmText: '保存' });
                if (!name) return;
                await presetApi('/api/presets/projects/rename', { method: 'POST', body: { id, name } });
              } else if (action === 'pin') {
                await presetApi('/api/presets/projects/pin', { method: 'POST', body: { id, pinned: !target.pinned } });
              } else if (action === 'delete') {
                const inside = presets.filter((x) => x.project === id).length;
                const tip = inside
                  ? `确定删除项目“${target.name}”吗？\n里面的 ${inside} 份预设不会删，会回到普通区。`
                  : `确定删除项目“${target.name}”吗？`;
                if (!(await openConfirmDialog({ title: '删除项目', message: tip, confirmText: '删除', danger: true }))) return;
                await presetApi('/api/presets/projects/delete', { method: 'POST', body: { id } });
                delete presetProjectOpen[id];
              }
              await loadPresets();
            } catch (err) {
              presetNotice = `项目操作失败：${err.message || err}`;
              renderPresetPop();
            }
          });
        });
      } else {
        presetProjectMenuId = '';
      }
    }
  }

  // 「移入项目」：返回项目 id（'' = 移回普通区），取消返回 null
  function openMoveDialog(p) {
    return new Promise((resolve) => {
      const mask = document.createElement('div');
      mask.className = 'cmp-modal-mask';
      mask.style.zIndex = '9750';
      const cur = p.project || '';
      mask.innerHTML = `
        <div class="cmp-modal cmp-move-modal" role="dialog" aria-modal="true">
          <div class="cmp-modal-title">把「${escapeHtml(p.name)}」放到</div>
          <div class="cmp-move-list">
            <button type="button" class="cmp-move-opt ${cur ? '' : 'cmp-on'}" data-move="">
              <span>普通区</span><small>不放进任何项目</small>
            </button>
            ${presetProjects.map((proj) => `
              <button type="button" class="cmp-move-opt ${cur === proj.id ? 'cmp-on' : ''}" data-move="${escapeAttr(proj.id)}">
                <span>${escapeHtml(proj.name)}</span><small>${presets.filter((x) => x.project === proj.id && x.id !== p.id).length} 份预设</small>
              </button>`).join('')}
            ${presetProjects.length ? '' : '<div class="cmp-empty cmp-empty-in">还没有项目，先点面板上的“新建项目”。</div>'}
          </div>
          <div class="cmp-modal-actions">
            <button type="button" class="cmp-icon-btn" data-act="cancel">取消</button>
          </div>
        </div>`;
      document.body.appendChild(mask);
      const done = (val) => { mask.remove(); resolve(val); };
      mask.addEventListener('pointerdown', (e) => {
        e.stopPropagation();
        if (e.target === mask) done(null);
      });
      mask.addEventListener('click', (e) => e.stopPropagation());
      mask.querySelectorAll('[data-move]').forEach((btn) => {
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          done(btn.getAttribute('data-move') || '');
        });
      });
      mask.querySelector('[data-act="cancel"]').addEventListener('click', (e) => {
        e.stopPropagation();
        done(null);
      });
    });
  }

  function applyPreset(preset) {
    const s = preset && preset.settings ? preset.settings : {};
    // 预设不管“出图张数”，载入时保留用户当前设的张数，别被重置回 1 张。
    const keepBatch = Math.max(1, Math.min(8, Number(state.batchSize || 1)));
    state = {
      ...defaultState(),
      ...s,
      loraMode: s.loraMode === 'selected' ? 'manual' : (s.loraMode || 'auto'),
      loras: Array.isArray(s.loras) ? s.loras : [],
      manualPins: Array.isArray(s.manualPins) ? s.manualPins : [],
      lock: normalizeLock(s.lock),
      batchSize: keepBatch,
    };
    // 旧预设没有 hiresMode：按恢复后的底模家族补当前默认（Anima/MOSS=细化放大（分块））。
    state.hiresMode = presetHiresMode(s).mode;
    loraDetailName = '';
    loraAddOpen = false;
    loraTagEdit = false;
    mzRemoving = false;
    mzDraft = [];
    snapStoredSize();
    // updateScale() 会按潜空间 4.5MP 上限收敛倍率；收敛后再同步方式记忆，避免切方式时回弹。
    updateScale();
    scaleMemoryByMode[state.hiresMode] = Number(state.hiresScale || 1);
    saveState();
    currentPresetName = String((preset && preset.name) || '');
    renderCatalog();
    if (lockOpen) renderLockPop();
    // 预设里带着「真人程度」整组（开关 + 三档），载入后按钮与菜单要跟着变。
    updateRealism();
    presetMenuId = '';
    presetProjectMenuId = '';
    setPresetOpen(false);
  }

  function positionPresetPop() {
    const btn = $('#cmp-preset-btn');
    const pop = $('#cmp-preset-pop');
    if (!btn || !pop) return;
    const r = btn.getBoundingClientRect();
    const width = 404;
    pop.style.width = `${width}px`;
    pop.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - width - 8))}px`;
    pop.style.bottom = `${Math.max(8, window.innerHeight - r.top + 8)}px`;
  }

  function positionPresetRowMenu(anchor, menu) {
    if (!anchor || !menu) return;
    const r = anchor.getBoundingClientRect();
    const m = menu.getBoundingClientRect();
    const width = m.width || 112;
    const height = m.height || 116;
    let left = r.right - width;
    let top = r.bottom + 5;
    if (top + height > window.innerHeight - 8) {
      top = Math.max(8, r.top - height - 5);
    }
    left = Math.max(8, Math.min(left, window.innerWidth - width - 8));
    top = Math.max(8, Math.min(top, window.innerHeight - height - 8));
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
  }

  function closePresetRowMenu() {
    if (presetProjectMenuId || $('#cmp-proj-row-float')) {
      presetProjectMenuId = '';
      $('#cmp-proj-row-float')?.remove();
    }
    if (!presetMenuId && !$('#cmp-preset-row-float')) return;
    presetMenuId = '';
    $('#cmp-preset-row-float')?.remove();
  }

  // ------------------------------------------------------------ 预设「详细信息」
  const PRESET_KIND_LABEL = { checkpoint: 'Checkpoint', diffusion: 'DiT', dit: 'DiT', unet: 'DiT' };

  function presetDetailRows(p) {
    const s = (p && p.settings) || {};
    const rows = [];
    const fam = s.baseFamily || '';
    const rules = sizeRulesFor(fam);
    const w = Number(s.width || 0);
    const h = Number(s.height || 0);
    const size = (w > 0 && h > 0)
      ? `${w} × ${h}`
      : `默认 ${rules.defaultW} × ${rules.defaultH}（未存自定义尺寸）`;
    const loras = Array.isArray(s.loras) ? s.loras.filter((x) => x && x.name) : [];
    const pins = Array.isArray(s.manualPins) ? s.manualPins.filter(Boolean) : [];
    const lock = normalizeLock(s.lock);
    const labelOf = (map, v, fallback) => (map && map[v]) || fallback;

    rows.push(['底模 / 大模型', s.base
      ? `${shortName(s.base)}${s.baseKind ? `（${PRESET_KIND_LABEL[s.baseKind] || s.baseKind}）` : ''}`
      : '自动（跟随助手默认）']);
    rows.push(['LoRA 模式', loraModeLabel(s.loraMode)]);
    // 已使用 LoRA：每张占一个独立框，列全权重 / 触发词 / 固定词，避免多个 LoRA 挤成一行。
    const loraBoxes = loras.length ? `<div class="cmp-preset-loraboxes">${loras.map((x) => {
      const weight = x.weight != null && x.weight !== '' ? Number(x.weight) : null;
      const defTrig = (loraTriggers(x.name)[0] || {}).text || '';
      // 没写 trigger 的老预设＝按作者默认词注入，不要再展示成「不注入」
      const trig = String(x.trigger || defTrig || '').trim();
      const trigHtml = trig
        ? `${escapeHtml(trig)}${trig === defTrig ? '<em class="cmp-preset-tag">默认</em>' : '<em class="cmp-preset-tag">自选</em>'}`
        : '<span class="cmp-lc-dim">无触发词</span>';
      // 新预设存了固定信息快照；老预设没有对应字段时退回当前全局元数据，仅用于展示。
      const cardMeta = loraCards[x.name] || {};
      const fw = Array.isArray(x.fixed_words) || Array.isArray(x.fixed_positive)
        ? normalizeWordList(x.fixed_words || x.fixed_positive)
        : normalizeWordList(cardMeta.fixed_words || cardMeta.fixed_positive);
      const fn = Array.isArray(x.fixed_negative)
        ? normalizeWordList(x.fixed_negative)
        : normalizeWordList(cardMeta.fixed_negative);
      const fpRaw = x.fixed_params && typeof x.fixed_params === 'object' ? x.fixed_params : cardMeta.fixed_params;
      const fpText = fixedParamsText(fpRaw);
      const wordHtml = (words) => words.length
        ? words.map((w) => `<code>${escapeHtml(w)}</code>`).join(' ')
        : '<span class="cmp-lc-dim">无</span>';
      return `<div class="cmp-preset-lorabox">
        <div class="lb-head">
          <span class="lb-name" title="${escapeAttr(x.name)}">${escapeHtml(shortName(x.name))}</span>
          <span class="lb-weight">权重 ${weight == null ? '默认' : weight}</span>
        </div>
        <div class="lb-line"><span class="lb-k">触发词</span><span class="lb-v">${trigHtml}</span></div>
        <div class="lb-line"><span class="lb-k">正向词</span><span class="lb-v lb-words">${wordHtml(fw)}</span></div>
        <div class="lb-line"><span class="lb-k">反向词</span><span class="lb-v lb-words">${wordHtml(fn)}</span></div>
        <div class="lb-line"><span class="lb-k">元数据</span><span class="lb-v lb-words">${fpText ? escapeHtml(fpText) : '<span class="cmp-lc-dim">未记录</span>'}</span></div>
      </div>`;
    }).join('')}</div>` : '<span class="cmp-lc-dim">未选</span>';
    rows.push(['已使用 LoRA', loraBoxes, { html: true, block: true }]);
    rows.push(['仅手动可选', pins.length ? pins.map(shortName).join('、') : '无']);
    const hiresScale = Number(s.hiresScale || 1);
    const hiresInfo = presetHiresMode(s);
    const hiresModeText = HIRES_LABEL[hiresInfo.mode] || '4× 像素超分';
    const hiresLegacyNote = hiresInfo.explicit ? '' : '（旧预设未存放大方式，按当前底模默认解释）';
    rows.push(['原始尺寸', size]);
    rows.push(['放大倍率', hiresScale > 1.001 ? scaleLabel(hiresScale) : '不放大']);
    rows.push(['放大方式', hiresScale > 1.001
      ? `${hiresModeText}${hiresLegacyNote}`
      : `不放大；已存方式：${hiresModeText}${hiresLegacyNote}`]);
    rows.push(['图片数量', `${Math.max(1, Math.min(8, Number(s.batchSize || 1)))} 张`]);
    rows.push(['真人程度', s.realismOn === false ? '关（三项都不注入）' : '开']);
    rows.push(['渲染档位', labelOf(LEVEL_LABELS, s.renderLevel, '自动')]);
    rows.push(['五官写实度', labelOf(FACE_LABELS, s.faceLevel, '自动')]);
    rows.push(['人物模式', labelOf(CHAR_LABELS, s.characterMode, '自动')]);
    rows.push(['锁图', lock.enabled
      ? `开：人脸 ${lock.face ? shortName(lock.face) : '—'}／服装 ${lock.style ? shortName(lock.style) : '—'}／姿势 ${lock.pose ? shortName(lock.pose) : '—'}`
      : '关']);
    return rows;
  }

  function openPresetDetail(p) {
    if (!$('#cmp-preset-detail-mask')) {
      const mask = document.createElement('div');
      mask.id = 'cmp-preset-detail-mask';
      mask.className = 'cmp-modal-mask';
      document.body.appendChild(mask);
    }
    const mask = $('#cmp-preset-detail-mask');
    const rows = presetDetailRows(p);
    mask.innerHTML = `
      <div class="cmp-modal cmp-preset-detail" role="dialog" aria-modal="true">
        <div class="cmp-modal-title">预设详情 · ${escapeHtml(p.name || '')}</div>
        <div class="cmp-preset-detail-body">
          ${rows.map(([k, v, opt]) => opt && opt.block ? `
            <div class="cmp-preset-detail-row is-block">
              <span class="cmp-preset-detail-k">${escapeHtml(k)}</span>
              <div class="cmp-preset-detail-v">${opt.html ? v : escapeHtml(v)}</div>
            </div>` : `
            <div class="cmp-preset-detail-row">
              <span class="cmp-preset-detail-k">${escapeHtml(k)}</span>
              <span class="cmp-preset-detail-v">${opt && opt.html ? v : escapeHtml(v)}</span>
            </div>`).join('')}
        </div>
        <div class="cmp-modal-actions">
          <button type="button" class="cmp-primary" data-act="ok">知道了</button>
        </div>
      </div>`;
    mask.style.display = 'flex';
    mask.addEventListener('click', (e) => e.stopPropagation());
    mask.addEventListener('pointerdown', (e) => {
      e.stopPropagation();
      if (e.target === mask) mask.style.display = 'none';
    });
    if (!mask.dataset.cmpEsc) {
      mask.dataset.cmpEsc = '1';
      document.addEventListener('keydown', (e) => {
        const m = $('#cmp-preset-detail-mask');
        if (e.key === 'Escape' && m && m.style.display !== 'none') m.style.display = 'none';
      });
    }
    $('[data-act="ok"]', mask).addEventListener('click', (e) => {
      e.stopPropagation();
      mask.style.display = 'none';
    });
  }

  function setPresetOpen(v) {
    presetOpen = v;
    const pop = $('#cmp-preset-pop');
    if (pop) pop.classList.toggle('cmp-open', v);
    syncPills();
    $('#cmp-preset-row-float')?.remove();
    $('#cmp-proj-row-float')?.remove();
    if (v) {
      setOpen(false);
      setScaleOpen(false);
      setLockOpen(false);
      setRealismOpen(false);
      setCmdOpen(false);
      presetMenuId = '';
      presetProjectMenuId = '';
      renderPresetPop({ resetScroll: true });
      requestAnimationFrame(positionPresetPop);
      loadPresets();
    }
  }

  function openNameDialog({ title, value, confirmText }) {
    return new Promise((resolve) => {
      const mask = document.createElement('div');
      mask.className = 'cmp-modal-mask';
      mask.innerHTML = `
        <div class="cmp-modal" role="dialog" aria-modal="true">
          <div class="cmp-modal-title">${escapeHtml(title || '命名')}</div>
          <input class="cmp-modal-input" type="text" value="${escapeAttr(value || '')}" />
          <div class="cmp-modal-actions">
            <button type="button" class="cmp-icon-btn" data-act="cancel">取消</button>
            <button type="button" class="cmp-primary" data-act="ok">${escapeHtml(confirmText || '保存')}</button>
          </div>
        </div>`;
      document.body.appendChild(mask);
      const input = $('.cmp-modal-input', mask);
      setTimeout(() => {
        input.focus();
        input.select();
      }, 0);

      const close = (val) => {
        mask.remove();
        resolve(val);
      };
      mask.addEventListener('click', (e) => e.stopPropagation());
      mask.addEventListener('pointerdown', (e) => {
        e.stopPropagation();
        if (e.target === mask) close(null);
      });
      $('[data-act="cancel"]', mask).addEventListener('click', (e) => {
        e.stopPropagation();
        close(null);
      });
      $('[data-act="ok"]', mask).addEventListener('click', (e) => {
        e.stopPropagation();
        close(input.value.trim());
      });
      input.addEventListener('keydown', (e) => {
        e.stopPropagation();
        if (e.key === 'Enter') {
          e.preventDefault();
          close(input.value.trim());
        } else if (e.key === 'Escape') {
          e.preventDefault();
          close(null);
        }
      });
    });
  }

  // 替代阻塞式 window.confirm 的应用内确认框，返回 Promise<boolean>。
  // 取消 / 点遮罩 / Esc 都是 false；Enter 等价于点确认。
  function openConfirmDialog({ title, message, confirmText, cancelText, danger }) {
    return new Promise((resolve) => {
      const mask = document.createElement('div');
      mask.className = 'cmp-modal-mask cmp-confirm-mask';
      mask.innerHTML = `
        <div class="cmp-modal cmp-confirm-modal" role="alertdialog" aria-modal="true">
          <div class="cmp-modal-title">${escapeHtml(title || '请确认')}</div>
          ${message ? `<div class="cmp-confirm-msg">${escapeHtml(message).replace(/\n/g, '<br>')}</div>` : ''}
          <div class="cmp-modal-actions">
            <button type="button" class="cmp-icon-btn" data-act="cancel">${escapeHtml(cancelText || '取消')}</button>
            <button type="button" class="cmp-primary${danger ? ' cmp-danger' : ''}" data-act="ok">${escapeHtml(confirmText || '确定')}</button>
          </div>
        </div>`;
      document.body.appendChild(mask);
      const okBtn = $('[data-act="ok"]', mask);
      setTimeout(() => okBtn.focus(), 0);

      const onKey = (e) => {
        if (e.key === 'Escape' || e.key === 'Enter') {
          e.preventDefault();
          e.stopPropagation();
          close(e.key === 'Enter');
        }
      };
      const close = (val) => {
        document.removeEventListener('keydown', onKey, true);
        mask.remove();
        resolve(!!val);
      };
      document.addEventListener('keydown', onKey, true);
      mask.addEventListener('click', (e) => e.stopPropagation());
      mask.addEventListener('pointerdown', (e) => {
        e.stopPropagation();
        if (e.target === mask) close(false);
      });
      $('[data-act="cancel"]', mask).addEventListener('click', (e) => {
        e.stopPropagation();
        close(false);
      });
      okBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        close(true);
      });
    });
  }

  async function fetchModels(force) {
    if (catalogLoading) return;
    catalogLoading = true;
    setStatus(force ? '正在重新扫描模型文件夹…' : '正在同步模型列表…');
    try {
      const r = await fetch(`${API}/api/comfy/models${force ? '?refresh=1' : ''}`, { cache: 'no-store' });
      if (!r.ok) {
        const j = await r.json().catch(() => ({}));
        throw new Error(j.detail || `HTTP ${r.status}`);
      }
      catalog = await r.json();
      catalogLoaded = true;
      // 上次存的 LoRA 可能属于另一个架构（例如切过 Krea2 又切回 Anima），载入时就清掉
      const droppedCross = pruneLoraPools();
      if (droppedCross) saveState();
      const pruned = renderCatalog();
      loadLoraCards();
      const c = catalog.counts || {};
      setStatus(`已同步：${c.checkpoints || 0} 个检查点，${c.diffusion_models || 0} 个 DiT，${c.loras || 0} 个 LoRA${pruned ? `，已移除 ${pruned} 个磁盘上已删除的选择` : ''}${droppedCross ? '，已清掉不适配当前底模的 LoRA' : ''}`);
    } catch (e) {
      setStatus(`同步失败：${e.message || e}（确认图库服务和 ComfyUI 已启动）`);
    } finally {
      catalogLoading = false;
    }
  }

  function setStatus(msg) {
    const el = $('#cmp-status');
    if (el) el.textContent = msg;
  }

  function baseOptions() {
    // 身份限定：三个身份各看自己那一族底模（#184/#187）
    const onlyFam = identityFamily();
    const allowFam = onlyFam ? IDENTITY_FAMILY[onlyFam] : '';
    const groups = [
      ['', onlyFam ? '自动选择（跟随当前身份）' : '自动选择（按需求/LoRA 判断）'],
      ['checkpoint:sdxl', 'SDXL / Illustrious / NoobAI 检查点'],
      ['checkpoint:sd15', 'SD1.5 检查点'],
      ['diffusion:moss', 'MOSS 扩散模型'],
      ['diffusion:anima', 'Anima 扩散模型'],
      ['diffusion:krea2', onlyFam === 'krea2' ? 'Krea2 底模（Kroma-OPD 改图）' : 'Krea2 底模（krea2_turbo 生图）'],
      ['diffusion:other', '其他扩散模型'],
    ].filter((g) => !onlyFam || !g[0] || g[0].split(':')[1] === allowFam);
    const select = $('#cmp-base');
    if (!select) return;
    const current = state.base ? `${state.baseKind || 'checkpoint'}::${state.base}` : '';
    select.innerHTML = groups.map(([key, label]) => {
      if (!key) return `<option value="">${label}</option>`;
      const [kind, fam] = key.split(':');
      const items = (catalog.bases || []).filter((b) => b.kind === kind && b.family === fam)
        // 生图（Krea2）只给 turbo：Kroma-OPD 是编辑专精，拿去文生图会直接被拒。
        // 注意 Kroma 的文件名里也带 turbo-opd，所以判断要 turbo 命中且 opd/kroma 不命中。
        .filter((b) => onlyFam !== 'krea2draw'
          || (/turbo/i.test(b.name) && !/opd|kroma/i.test(b.name)));
      if (!items.length) return '';
      return `<optgroup label="${label}">${items.map((b) => {
        const value = `${b.kind}::${b.name}`;
        return `<option value="${escapeAttr(value)}">${escapeHtml(shortName(b.name))}</option>`;
      }).join('')}</optgroup>`;
    }).join('');
    select.value = current;
    if (state.base && select.value !== current) {
      // 模型文件可能被移动/删除；保留值但提示，不静默换成别的模型。
      const opt = document.createElement('option');
      opt.value = current;
      opt.textContent = `当前文件不存在：${shortName(state.base)}`;
      select.appendChild(opt);
      select.value = current;
    }
  }

  // 切底模时清掉跨架构的 LoRA：Krea2 的编辑 LoRA 挂到 Anima/SDXL 上必崩，反过来也一样。
  // 认不出架构的（family 为空）保留，避免误删用户手选的旧卡。
  function pruneLoraPools() {
    const fam = state.baseFamily;
    if (!fam || !['moss', 'anima', 'krea2'].includes(fam)) return false;
    const famOf = (name) => {
      const card = (catalog.loras || []).find((x) => x.name === name);
      return card ? card.family : '';
    };
    const ok = (name) => {
      const f = famOf(name);
      return !f || f === fam;
    };
    const count = () => (state.loras || []).length + (state.manualPins || []).length;
    const before = count();
    state.loras = (state.loras || []).filter((x) => ok((x && x.name) || x));
    if (Array.isArray(state.manualPins)) state.manualPins = state.manualPins.filter(ok);
    return before !== count();
  }

  function loraCompatible(loraFamily) {
    // 互斥架构：MOSS / Anima / Krea2 的 LoRA 不能混挂，选了什么底模就只看同架构的 LoRA
    if (!state.baseFamily || !['moss', 'anima', 'krea2'].includes(state.baseFamily)) return true;
    return loraFamily === state.baseFamily;
  }

  // ---------------------------------------------------------------- LoRA 卡片
  // 元数据（中文代号 / 类别 / 适配底模 / 许可 / 作者说明）来自 3030 的 /api/lora-cards；
  // 拉不到就退回文件名，保证选择功能不会因为元数据缺失而挂掉。
  const FAMILY_TEXT = { anima: 'Anima', moss: 'MOSS', sdxl: 'SDXL', sd15: 'SD1.5', krea2: 'Krea2' };
  const LIC_TEXT = {
    inherited: '继承底模许可',
    independent: '独立许可',
    restricted: '商用受限',
    credit: '可商用·须署名',
    paid: '付费资源',
    unchecked: '未核查',
  };

  function loraCard(name) {
    const hit = loraCards[name];
    if (hit) return hit;
    const item = (catalog.loras || []).find((x) => x.name === name) || {};
    const fam = item.family || 'sdxl';
    return {
      name,
      code: shortName(name),
      category: '',
      family: fam,
      family_label: FAMILY_TEXT[fam] || fam.toUpperCase(),
      base_label: FAMILY_TEXT[fam] || fam.toUpperCase(),
      origin_name: name,
      source_url: '',
      license: '',
      license_level: 'unchecked',
      trigger: '',
      weight_tip: '',
      usage: '',
      has_cover: false,
      cover_url: '',
      size_mb: 0,
    };
  }

  async function loadLoraCards() {
    try {
      const r = await fetch(`${API}/api/lora-cards`, { cache: 'no-store' });
      if (!r.ok) return;
      const j = await r.json();
      const map = {};
      (j.items || []).forEach((x) => { map[x.name] = x; });
      loraCards = map;
      loraCardsLoaded = true;
      renderLoras();
    } catch (e) {
      /* 元数据拿不到不影响选 LoRA，静默降级 */
    }
  }

  // 底模决定看到哪些 LoRA：选了 Anima 就只列 anima 系，MOSS 只列 moss 系，SDXL 只列 SDXL 系。
  // Krea2 turbo 是纯文生图底模；Krea2 的四个 LoRA 都是编辑 LoRA，挂到 turbo 出图上没有意义。
  function baseIsKrea2Turbo() {
    const b = shortName(state.base || '').toLowerCase();
    return b.includes('krea2') && b.includes('turbo') && !b.includes('opd') && !b.includes('kroma');
  }

  // #182：Krea2 两个底模（turbo 生图 / Kroma 改图）共用的一套限制——
  //   步数/CFG/采样器由模板写死（8 步 / CFG 1 / er_sde），面板调了也不生效；
  //   没有高清放大路径（要放大得单独走 upscale_image）；
  //   编码器是 Qwen3-VL，吃中文自然语言，翻成英文标签反而掉质量。
  function baseIsKrea2() {
    return String(state.baseFamily || '').toLowerCase() === 'krea2';
  }

  // #184/#187：底模池跟着当前助手身份走。三个身份各管一套底模，规则也不混用：
//   生图（Anima）→ anima-base
//   生图（Krea2）→ krea2_turbo（Kroma 是编辑专精，不能文生图）
//   改图（Krea2）→ Kroma-OPD
  const IDENTITY_FAMILY = { anima: 'anima', krea2draw: 'krea2', krea2: 'krea2' };
  const IDENTITY_DEFAULT = {
    anima: (b) => /anima-base/i.test(b.name),
    krea2draw: (b) => /turbo/i.test(b.name) && !/opd|kroma/i.test(b.name),
    krea2: (b) => /kroma|opd/i.test(b.name),
  };

  function currentAssistantName() {
    // 输入栏那颗按钮就是 #model-selector-model-button；页面里可能同时挂着一个隐藏的
    // 输入栏版本（和 #input-menu-button 一样的坑），可见的优先。
    const nodes = document.querySelectorAll('#model-selector-model-button');
    let name = '';
    let sawVisible = false;
    for (let i = 0; i < nodes.length; i += 1) {
      const el = nodes[i];
      const raw = (el.getAttribute('aria-label') || el.textContent || '').trim();
      const t = raw.replace(/^已选择：/, '').trim();
      if (!t) continue;
      const visible = el.getClientRects().length > 0 && el.offsetParent !== null;
      if (visible && !sawVisible) {
        name = t;
        sawVisible = true;
      } else if (!sawVisible && !name) {
        name = t;
      }
    }
    return name;
  }

  function identityFamily() {
    const name = currentAssistantName();
    if (!name) return '';
    // 「生图（Krea2）」必须先判，否则会被 comfyui-krea2 / 改图 的规则吃掉。
    if (/comfyui-krea2-draw/i.test(name)) return 'krea2draw';
    if (/comfyui-anima/i.test(name)) return 'anima';
    if (/comfyui-krea2/i.test(name)) return 'krea2';
    if (/生图/.test(name) && /krea2/i.test(name)) return 'krea2draw';
    if (/生图/.test(name) && /anima/i.test(name)) return 'anima';
    if (/改图/.test(name) && /krea2/i.test(name)) return 'krea2';
    return '';
  }

  // 身份和当前底模对不上时自动换过去，并清掉跨架构的 LoRA。
  // 返回 true 表示改过，调用方负责重画和提示。
  function alignBaseToIdentity() {
    const fam = identityFamily();
    if (!fam) return '';
    const wantFamily = IDENTITY_FAMILY[fam];
    const matches = IDENTITY_DEFAULT[fam];
    if (state.base && String(state.baseFamily || '').toLowerCase() === wantFamily && matches({ name: state.base })) return '';
    const pool = (catalog.bases || []).filter((b) => b.family === wantFamily);
    if (!pool.length) return '';
    const pick = pool.find(matches) || pool[0];
    state.base = pick.name;
    state.baseKind = pick.kind;
    state.baseFamily = pick.family;
    pruneLoraPools();
    saveState();
    return pick.name;
  }

  // Krea2 的两类 LoRA 不能一视同仁（）：
  // · 编辑型（general / identity / anypaint / lineart）语义只在 krea2_edit 改图链，
  //   挂到 turbo 文生图上等于白挂，所以 turbo 底模下屏蔽；
  // · 画风/概念型（Civitai 导入的 Anime Verve 这类）turbo 文生图照挂，验证真在改权重。
  function loraEditOnly(x) {
    if (!x || typeof x === 'string') return false;
    if (x.edit_only) return true;
    return /general_edit|identity_edit|anypaint|lineart/i.test(String(x.name || ''));
  }

  function loraFitsBase(x) {
    const family = typeof x === 'string' ? x : (x && x.family);
    if (!state.baseFamily) return true;
    if (family !== state.baseFamily) return false;
    if (baseIsKrea2Turbo() && family === 'krea2') return !loraEditOnly(x);
    return true;
  }

  function loraSorted(items) {
    const chosen = selectedLoraNames();
    const rank = (x) => (chosen.has(x.name) ? 0 : loraFitsBase(x) ? 1 : 2);
    return items.slice().sort((a, b) => {
      const ra = rank(a);
      const rb = rank(b);
      if (ra !== rb) return ra - rb;
      if (a.category !== b.category) return a.category === '画风' ? -1 : b.category === '画风' ? 1 : 0;
      return String(a.code).localeCompare(String(b.code), 'zh-CN');
    });
  }

  function loraGridHtml(list, opts = {}) {
    const chosen = selectedLoraNames();
    const mode = state.loraMode === 'selected' ? 'manual' : (state.loraMode || 'auto');
    const selectionOff = Boolean(opts.off) || mode === 'none';
    return list.map((x) => {
      const on = chosen.has(x.name);
      const w = loraWeight(x.name);
      const trigs = loraTriggers(x.name);
      const curTrig = loraTrigger(x.name);
      const removable = Boolean(opts.removing) && !isManualOnlyCard(x);
      const cover = x.has_cover
        ? `<img class="cmp-lc-img" src="${escapeAttr(API + x.cover_url)}" alt="${escapeAttr(x.code)}" loading="lazy" />`
        : `<button type="button" class="cmp-lc-nocover" data-act="cover" data-name="${escapeAttr(x.name)}">设置封面</button>`;
      return `
        <div class="cmp-lc ${on ? 'cmp-on' : ''}" data-name="${escapeAttr(x.name)}">
          <div class="cmp-lc-cover ${selectionOff ? 'cmp-lc-off' : ''}" data-act="toggle" data-name="${escapeAttr(x.name)}" role="checkbox"
               aria-checked="${on ? 'true' : 'false'}" tabindex="0" title="${escapeAttr(x.code)}${x.name && x.code !== x.name ? '｜' + x.name : ''}">
            ${cover}
            ${on && !opts.removing ? '<span class="cmp-lc-tick">✓</span>' : ''}
            ${x.category ? `<span class="cmp-lc-cat cmp-cat-${escapeAttr(x.category === '画风' ? 'style' : x.category === '人物' ? 'char' : 'util')}">${escapeHtml(x.category)}</span>` : ''}
            ${trigs.length > 1 ? `<span class="cmp-lc-multi" style="top:${x.category ? 22 : 4}px">多触发词</span>` : ''}
            ${removable ? `<button type="button" class="cmp-mz-x" data-act="mz-unpin" data-name="${escapeAttr(x.name)}" title="从仅手动区移除">×</button>` : ''}
            <button type="button" class="cmp-lc-more" data-act="detail" data-name="${escapeAttr(x.name)}">详细信息</button>
          </div>
          <div class="cmp-lc-foot">
            <span class="cmp-lc-code" title="${escapeAttr(x.code)}">${escapeHtml(x.code)}</span>
            <button type="button" class="cmp-lc-trig${curTrig ? ' cmp-on' : ''}" data-act="trigpick" data-name="${escapeAttr(x.name)}"
              title="触发词：${escapeAttr(curTrig || (trigs[0] && trigs[0].text) || '不注入')}；正向固定词 ${loraFixedWords(x.name).length} 个，反向固定词 ${loraFixedNegative(x.name).length} 个">触发/固定词</button>
          </div>
          ${on ? `<div class="cmp-lc-wrow">权重
            <input class="cmp-weight cmp-lc-weight" data-weight="${escapeAttr(x.name)}" type="number" step="0.05" min="0" max="2"
              ${selectionOff ? 'disabled' : ''}
              value="${w === '' || w == null ? '' : escapeAttr(String(w))}" title="权重，留空用助手推荐值${loraDefaultWeight(x.name) != null ? `（推荐 ${loraDefaultWeight(x.name)}）` : ''}"
              placeholder="${loraDefaultWeight(x.name) != null ? escapeAttr(String(loraDefaultWeight(x.name))) : ''}" /></div>` : ''}
        </div>`;
    }).join('');
  }

  function loraDetailHtml(x) {
    const chosen = selectedLoraNames();
    const on = chosen.has(x.name);
    const w = loraWeight(x.name);
    const licCls = LIC_TEXT[x.license_level] ? x.license_level : 'unchecked';
    const tagEditing = loraTagEdit && loraDetailName === x.name;
    const catValue = x.category || '功能';
    const categoryCell = tagEditing ? `
      <span class="cmp-tag-edit">
        <select id="cmp-tag-select" class="cmp-select cmp-tag-select">
          ${['功能', '画风', '人物'].map((c) =>
            `<option value="${c}" ${c === catValue ? 'selected' : ''}>${c}</option>`).join('')}
        </select>
        <button type="button" class="cmp-mini cmp-tag-save" data-act="tagsave" data-name="${escapeAttr(x.name)}">保存</button>
        <button type="button" class="cmp-mini" data-act="tagcancel">取消</button>
      </span>` : escapeHtml(x.category || '未标注');
    const trigs = loraTriggers(x.name);
    const trigCell = `${trigs.length
      ? trigs.map((t) => `<code>${escapeHtml(t.text)}</code>${t.note ? `<span class="cmp-lc-dim">（${escapeHtml(t.note)}）</span>` : ''}`).join(' ')
      : '<span class="cmp-lc-dim">无</span>'}
      <button type="button" class="cmp-mini cmp-trig-edit" data-act="trigedit" data-name="${escapeAttr(x.name)}">编辑</button>`;
    const fixedWords = loraFixedWords(x.name);
    const fixedNegWords = loraFixedNegative(x.name);
    const fixedMeta = fixedParamsText(loraFixedParams(x.name));
    const wordHtml = (label, words, empty) => `<div class="cmp-fixed-detail-line">
      <span class="cmp-fixed-detail-k">${label}</span>
      <span>${words.length ? words.map((w) => `<code>${escapeHtml(w)}</code>`).join(' ') : `<span class="cmp-lc-dim">${empty}</span>`}</span>
    </div>`;
    const fixedCell = `<div class="cmp-fixed-detail">
        ${wordHtml('正向', fixedWords, '无')}
        ${wordHtml('反向', fixedNegWords, '无')}
        <div class="cmp-fixed-detail-line">
          <span class="cmp-fixed-detail-k">元数据</span>
          <span>${fixedMeta ? escapeHtml(fixedMeta) : '<span class="cmp-lc-dim">未记录</span>'}</span>
        </div>
      </div>
      <button type="button" class="cmp-mini cmp-trig-edit" data-act="trigpick" data-name="${escapeAttr(x.name)}">管理</button>`;
    const rows = [
      ['中文代号', escapeHtml(x.code)],
      ['原名', `<span class="cmp-lc-mono">${escapeHtml(x.origin_name)}</span>`],
      ['文件', `<span class="cmp-lc-mono">${escapeHtml(x.name)}</span>${x.size_mb ? `　${x.size_mb} MB` : ''}`],
      ['模型类别', categoryCell],
      ['适配底模', escapeHtml(x.base_label || x.family_label)],
      ['触发词', trigCell],
      ['固定词', fixedCell],
      ['推荐权重', x.weight_tip ? escapeHtml(x.weight_tip) : '<span class="cmp-lc-dim">未标注</span>'],
      ['来源地址', x.source_url
        ? `<a href="${escapeAttr(x.source_url)}" target="_blank" rel="noreferrer">${escapeHtml(x.source_url)}</a>`
        : '<span class="cmp-lc-dim">未登记</span>'],
    ];
    return `
      <div class="cmp-lcd-head">
        <button type="button" class="cmp-lcd-back" data-act="back">‹ 返回</button>
        <span class="cmp-lcd-title">${escapeHtml(x.code)}</span>
        <button type="button" class="cmp-lcd-pick ${on ? 'cmp-on' : ''}" data-act="toggle" data-name="${escapeAttr(x.name)}">
          ${on ? '已启用' : '启用'}
        </button>
      </div>
      <div class="cmp-lcd-body">
        <div class="cmp-lcd-cover">
          ${x.has_cover
            ? `<img src="${escapeAttr(API + x.cover_url)}" alt="${escapeAttr(x.code)}" />`
            : '<div class="cmp-lcd-nocover">还没有封面</div>'}
          <div class="cmp-lcd-coveracts">
            <button type="button" class="cmp-mini" data-act="cover" data-name="${escapeAttr(x.name)}">${x.has_cover ? '换封面' : '设置封面'}</button>
            ${x.has_cover ? `<button type="button" class="cmp-mini" data-act="clearcov" data-name="${escapeAttr(x.name)}">清除</button>` : ''}
            <button type="button" class="cmp-mini" data-act="openfolder" data-name="${escapeAttr(x.name)}">打开文件夹</button>
            <button type="button" class="cmp-mini" data-act="renamefile" data-name="${escapeAttr(x.name)}">重命名</button>
            <button type="button" class="cmp-mini" data-act="tagedit" data-name="${escapeAttr(x.name)}">编辑标签</button>
          </div>
        </div>
        <dl class="cmp-lcd-rows">
          ${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}
        </dl>
        <div class="cmp-lcd-sec">
          <div class="cmp-lcd-sec-title">许可情况 <span class="cmp-lc-lic cmp-lic-${licCls}">${LIC_TEXT[licCls]}</span></div>
          <p>${escapeHtml(x.license || '未核查（本地没有该 LoRA 的作者声明文件）。')}</p>
        </div>
        <div class="cmp-lcd-sec">
          <div class="cmp-lcd-sec-title">使用推荐 &amp; 说明</div>
          <p class="cmp-lc-usage">${escapeHtml(x.usage || '作者没有留下使用说明。')}</p>
        </div>
        ${on ? `<div class="cmp-lcd-weight">权重
          <input class="cmp-weight" data-weight="${escapeAttr(x.name)}" type="number" step="0.05" min="0" max="2"
            value="${w === '' || w == null ? '' : escapeAttr(String(w))}" placeholder="留空＝助手推荐" /></div>` : ''}
      </div>`;
  }

  function renderLoras() {
    const box = $('#cmp-lora-list');
    if (!box) return;
    renderManualZone();
    renderLoraConflict();

    if (loraDetailName) {
      const x = loraCard(loraDetailName);
      box.classList.add('cmp-lora-detailbox');
      box.innerHTML = loraDetailHtml(x);
      setLoraFilterNote('');
      return;
    }
    box.classList.remove('cmp-lora-detailbox');

    const q = loraQuery.trim().toLowerCase();
    const all = (catalog.loras || []).map((x) => loraCard(x.name));
    const chosen = selectedLoraNames();
    // 已选中的一定要留在列表里，否则换了底模就取消不掉它了。
    let list = loraShowAll ? all : all.filter((x) => loraFitsBase(x) || chosen.has(x.name));
    if (q) list = list.filter((x) => `${x.code} ${x.name} ${x.category}`.toLowerCase().includes(q));
    list = loraSorted(list);
    const hiddenCount = all.length - all.filter((x) => loraFitsBase(x) || chosen.has(x.name)).length;

    if (!all.length) {
      box.innerHTML = '<div class="cmp-empty">模型文件夹里还没有 LoRA</div>';
      setLoraFilterNote('');
      return;
    }
    if (!list.length) {
      const fam = state.baseFamily ? (FAMILY_TEXT[state.baseFamily] || state.baseFamily) : '';
      box.innerHTML = `<div class="cmp-empty">${q ? '没有匹配的 LoRA' : fam ? `这个底模（${escapeHtml(fam)}）下没有可用的 LoRA` : '没有 LoRA'}</div>`;
    } else {
      const modeNow = state.loraMode === 'selected' ? 'manual' : (state.loraMode || 'auto');
      const offCls = modeNow === 'none' ? ' is-off' : '';
      box.innerHTML = `<div class="cmp-lora-grid${offCls}">${loraGridHtml(list, { off: modeNow === 'none' })}</div>`;
    }
    const famLabel = state.baseFamily ? (FAMILY_TEXT[state.baseFamily] || state.baseFamily) : '';
    if (baseIsKrea2Turbo()) {
      setLoraFilterNote('Krea2 turbo 文生图能挂画风/概念型 LoRA；编辑型（general/identity/anypaint/lineart）只在 Kroma-OPD 改图链里生效'
        + (hiddenCount > 0 ? `　<a href="#" data-act="showall">显示全部（另有 ${hiddenCount} 个）</a>` : ''));
    } else if (loraShowAll) {
      setLoraFilterNote(`显示全部 ${all.length} 个 LoRA　<a href="#" data-act="showall">只看适配${famLabel ? ' ' + famLabel : ''}</a>`);
    } else if (famLabel && hiddenCount > 0) {
      setLoraFilterNote(`只显示适配 ${escapeHtml(famLabel)} 的 LoRA　<a href="#" data-act="showall">显示全部（另有 ${hiddenCount} 个）</a>`);
    } else if (famLabel) {
      setLoraFilterNote(`只显示适配 ${escapeHtml(famLabel)} 的 LoRA`);
    } else {
      setLoraFilterNote('未指定底模，显示全部 LoRA');
    }
  }

  function setLoraFilterNote(html) {
    const el = $('#cmp-lora-filter');
    if (el) el.innerHTML = html;
  }

  // ------------------------------------------------- 「仅手动可选」区（封面卡）
  function mzModalCardHtml(x) {
    const picked = mzDraft.includes(x.name);
    const cover = x.has_cover
      ? `<img class="cmp-lc-img" src="${escapeAttr(API + x.cover_url)}" alt="${escapeAttr(x.code)}" loading="lazy" />`
      : '<div class="cmp-lc-nocover cmp-mz-nocover">无封面</div>';
    return `
      <button type="button" class="cmp-lc cmp-mz-pick ${picked ? 'cmp-on' : ''}"
        data-act="mz-pick" data-name="${escapeAttr(x.name)}" title="${escapeAttr(x.code)}">
        <div class="cmp-lc-cover">
          ${cover}
          ${picked ? '<span class="cmp-lc-tick">✓</span>' : ''}
          ${x.category ? `<span class="cmp-lc-cat cmp-cat-${escapeAttr(x.category === '画风' ? 'style' : x.category === '人物' ? 'char' : 'util')}">${escapeHtml(x.category)}</span>` : ''}
        </div>
        <div class="cmp-lc-foot">
          <span class="cmp-lc-code">${escapeHtml(x.code)}</span>
        </div>
      </button>`;
  }

  // ------------------------------------------------- 多 LoRA 固定参数冲突预检
  // 面板选完就能看出冲突，不用等出图才发现。只报同一字段有两方不同取值的情况，
  // 语义与后端 _resolve_lora_fixed_param 一致：冲突时不采用任一方，按底模默认出图。
  const LORA_PARAM_FIELDS = [
    { key: 'cfg', label: 'CFG' },
    { key: 'steps', label: '步数' },
    { key: 'sampler', label: '采样器' },
  ];

  function loraParamKey(field, raw) {
    const v = String(raw == null ? '' : raw).trim();
    if (!v) return '';
    if (field === 'cfg' || field === 'steps') {
      const n = Number(v);
      if (!Number.isFinite(n)) return '';
      return field === 'steps' ? String(Math.round(n)) : String(n);
    }
    return v.toLowerCase();
  }

  function loraConflictLabel(name) {
    const card = loraCard(name);
    const raw = card && card.code ? String(card.code).trim() : shortName(name);
    // 代号常带括号全称（如「Ani30％写实脸（AniNiji oil painting drawing）」），提示条里只保留括号前那段。
    const cut = raw.split('（')[0].split('(')[0].trim();
    return cut || raw;
  }

  function loraFixedParamConflicts() {
    const list = (state.loras || []).filter((x) => x && x.name);
    if (list.length < 2) return [];
    const out = [];
    LORA_PARAM_FIELDS.forEach((f) => {
      const buckets = [];
      list.forEach((x) => {
        const params = x.fixed_params && typeof x.fixed_params === 'object' ? x.fixed_params : null;
        if (!params) return;
        const key = loraParamKey(f.key, params[f.key]);
        if (!key) return;
        const nm = loraConflictLabel(x.name);
        const hit = buckets.find((b) => b.key === key);
        if (hit) {
          if (hit.names.indexOf(nm) < 0) hit.names.push(nm);
        } else {
          buckets.push({ key, shown: String(params[f.key]).trim(), names: [nm] });
        }
      });
      if (buckets.length > 1) out.push({ label: f.label, buckets });
    });
    return out;
  }

  function renderLoraConflict() {
    const el = $('#cmp-lora-conflict');
    if (!el) return;
    const mode = state.loraMode === 'selected' ? 'manual' : (state.loraMode || 'auto');
    const items = mode === 'none' ? [] : loraFixedParamConflicts();
    if (!items.length) {
      el.hidden = true;
      el.innerHTML = '';
      return;
    }
    // 参与者只在开头列一次，明细只写「字段 值A / 值B」，避免长文件名重复四遍把提示条撑高。
    const who = [];
    items.forEach((it) => it.buckets.forEach((b) => b.names.forEach((n) => {
      if (who.indexOf(n) < 0) who.push(n);
    })));
    const whoTxt = who.length <= 3 ? who.join(' / ') : `${who.slice(0, 3).join(' / ')} 等 ${who.length} 条`;
    const detailTxt = items.map((it) => `${it.label} ${it.buckets.map((b) => b.shown).join(' / ')}`).join('　');
    const first = items[0];
    const tip = first.buckets.map((b) => `“${first.label} 设成 ${b.shown}”`).join(' 或 ');
    el.hidden = false;
    el.innerHTML = `<span class="cmp-lfc-ico">!</span><span class="cmp-lfc-txt"><b>固定参数冲突</b>（${escapeHtml(whoTxt)}）：${escapeHtml(detailTxt)}。这次按底模默认出图，不会采用任一方的值；想指定，在需求里补一句 ${escapeHtml(tip)}。</span>`;
  }

  function renderManualZone() {
    const zone = $('#cmp-manual-zone');
    if (!zone) return;
    if (loraDetailName) {
      zone.innerHTML = '';
      zone.classList.add('cmp-mz-hidden');
      return;
    }
    zone.classList.remove('cmp-mz-hidden');

    const members = manualZoneCards();
    const candidates = manualAddCandidates();
    const mode = state.loraMode === 'selected' ? 'manual' : (state.loraMode || 'auto');
    const off = mode === 'none';

    zone.innerHTML = `
      <div class="cmp-mz-head">
        <div class="cmp-mz-headtxt">
          <span class="cmp-mz-title">仅手动可选</span>
          <span class="cmp-mz-hint">只能手动启停，不会被自动调用${off ? '；当前「本次不用 LoRA」，选区已停用' : ''}</span>
        </div>
        <span class="cmp-mz-headbtns">
          <button type="button" class="cmp-mini cmp-mz-add ${loraAddOpen ? 'cmp-on' : ''}" data-act="mz-open">添加</button>
          <button type="button" class="cmp-mini cmp-mz-rmbtn ${mzRemoving ? 'cmp-on' : ''}" data-act="mz-rmmode">
            ${mzRemoving ? '完成' : '移除'}
          </button>
        </span>
      </div>
      <div class="cmp-lora-grid cmp-mz-grid ${mzRemoving ? 'is-removing' : ''} ${off ? 'is-off' : ''}">
        ${members.length
          ? loraGridHtml(members, { removing: mzRemoving, off })
          : `<div class="cmp-mz-empty">画风、人物类 LoRA 会自动出现在这里；也可点右上角「添加」。</div>`}
      </div>
      ${loraAddOpen ? `
        <div class="cmp-mz-modal">
          <div class="cmp-mz-modal-head">
            <span>添加 LoRA 到仅手动区（可多选）</span>
            <button type="button" class="cmp-icon-btn" data-act="mz-cancel" title="关闭">×</button>
          </div>
          <div class="cmp-mz-modal-body">
            ${candidates.length
              ? `<div class="cmp-lora-grid">${candidates.map(mzModalCardHtml).join('')}</div>`
              : '<div class="cmp-empty">没有可添加的 LoRA（适配本底模的功能类 LoRA 都已在区内）。</div>'}
          </div>
          <div class="cmp-mz-modal-foot">
            <span class="cmp-mz-draftcount">已选 ${mzDraft.length} 个</span>
            <span class="cmp-mz-footbtns">
              <button type="button" class="cmp-mini" data-act="mz-cancel">取消</button>
              <button type="button" class="cmp-primary cmp-mz-ok" data-act="mz-confirm">确定添加</button>
            </span>
          </div>
        </div>` : ''}`;

    // 封面卡的启停/详情/封面/权重等事件与下方主网格完全共用。
    bindLoraBox(zone.querySelector('.cmp-mz-grid'));
  }

  function bindManualZone(root) {
    const zone = $('#cmp-manual-zone', root || document);
    if (!zone || zone.__cmpBound) return;
    zone.__cmpBound = true;

    zone.addEventListener('click', (e) => {
      const actEl = e.target.closest('[data-act]');
      if (!actEl) return;
      const action = actEl.getAttribute('data-act');
      if (!action || !action.startsWith('mz-')) return;
      const name = actEl.getAttribute('data-name') || '';

      if (action === 'mz-open') {
        e.preventDefault();
        loraAddOpen = !loraAddOpen;
        mzRemoving = false;
        if (loraAddOpen) mzDraft = [];
        renderManualZone();
        return;
      }
      if (action === 'mz-rmmode') {
        e.preventDefault();
        mzRemoving = !mzRemoving;
        if (mzRemoving) loraAddOpen = false;
        renderManualZone();
        return;
      }
      if (action === 'mz-pick') {
        e.preventDefault();
        if (!name) return;
        const i = mzDraft.indexOf(name);
        if (i >= 0) mzDraft.splice(i, 1);
        else mzDraft.push(name);
        renderManualZone();
        return;
      }
      if (action === 'mz-confirm') {
        e.preventDefault();
        if (mzDraft.length) {
          const pins = new Set(state.manualPins || []);
          mzDraft.forEach((n) => pins.add(n));
          state.manualPins = Array.from(pins);
          saveState();
          setStatus(`已添加 ${mzDraft.length} 个到仅手动区`);
        }
        mzDraft = [];
        loraAddOpen = false;
        renderManualZone();
        renderLoras();
        return;
      }
      if (action === 'mz-cancel') {
        e.preventDefault();
        mzDraft = [];
        loraAddOpen = false;
        renderManualZone();
      }
    });
  }

  async function setLoraCoverFromFile(name, file) {
    if (!name || !file) return;
    if (file.size > 12 * 1024 * 1024) {
      setStatus('封面图超过 12MB，换一张小点的');
      return;
    }
    setStatus('正在保存封面…');
    try {
      const dataUrl = await new Promise((resolve, reject) => {
        const fr = new FileReader();
        fr.onload = () => resolve(fr.result);
        fr.onerror = () => reject(new Error('读取图片失败'));
        fr.readAsDataURL(file);
      });
      const r = await fetch(`${API}/api/lora-cover`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, data_url: dataUrl }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.detail || `HTTP ${r.status}`);
      await loadLoraCards();
      setStatus('封面已保存');
    } catch (e) {
      setStatus(`封面没保存上：${e.message || e}`);
    }
  }

  // ------------------------------------------------- Civitai 导入
  let impOpen = false, impUrl = '', impBusy = false, impErr = '',
      impData = null, impVer = 0, impCode = '', impCodeTouched = false,
      impCat = '', impJob = null, impTimer = null, impNet = null,
      impMsg = '', impPct = 0, impDone = '', impCfg = false, impKey = '',
      impPaused = false, impSpeed = 0, impFail = '', impWhyOpen = false, impNotice = '',
      impTriggers = [], impTrigUser = false, impVerExpand = false, impCatExpand = false;

  const impFmtSpeed = (v) => `${(Number(v) || 0).toFixed(1)} MB/s`;
  // 还没拿到任何字节时显示「连接中…」，不然 0% · 0.0 MB/s 看着像卡死
  const impIdleText = () => (impPaused ? '暂停中'
    : (impPct > 0 ? `${Math.round(impPct)}% · ${impFmtSpeed(impSpeed)}` : '连接中…'));

  // 下载中的按钮：平时显示「x% · 速度」，鼠标移上去变「暂停」，暂停后显示「暂停中」，点一下继续
  function impRunBtnHtml() {
    const v = impVersion();
    if (impBusy) {
      const idle = impIdleText();
      return `
        <button type="button" class="cmp-mini cmp-on cmp-imp-work${impPaused ? ' cmp-imp-paused' : ''}"
                data-act="imp-toggle" title="点一下${impPaused ? '继续' : '暂停'}">
          <span class="cmp-imp-idle">${idle}</span>
          <span class="cmp-imp-hover">${impPaused ? '继续' : '暂停'}</span>
        </button>
        <button type="button" class="cmp-mini cmp-imp-cancel" data-act="imp-cancel">取消下载</button>`;
    }
    if (impFail) {
      return `
        <button type="button" class="cmp-mini cmp-imp-fail" data-act="imp-why" title="点开看原因">出错了</button>
        <button type="button" class="cmp-mini" data-act="imp-start" ${!v ? 'disabled' : ''}>重试</button>`;
    }
    return `<button type="button" class="cmp-mini cmp-on" data-act="imp-start" ${!v ? 'disabled' : ''}>下载并入库</button>`;
  }

  function impWhyCardHtml() {
    if (!impFail || !impWhyOpen) return '';
    return `
      <div class="cmp-imp-whycard">
        <div class="cmp-imp-whyhead">
          <span>下载失败的原因</span>
          <button type="button" class="cmp-icon-btn" data-act="imp-why" title="收起">×</button>
        </div>
        <p>${escapeHtml(impFail)}</p>
        <p class="cmp-imp-note">改完密钥或换成公开版本后，点旁边的「重试」重新下。</p>
      </div>`;
  }

  async function impLoadNet() {
    try {
      const r = await fetch(`${API}/api/import/state`, { cache: 'no-store' });
      if (r.ok) impNet = await r.json();
    } catch (e) {
      impNet = null;
    }
    if (impOpen) renderImport();
  }

  function impVersion() {
    return impData && impData.versions ? impData.versions[impVer] : null;
  }

  function impSuggestCode(v) {
    const prefix = v && v.family === 'anima' ? 'Ani' : v && v.family === 'moss' ? 'Moss' : '';
    return (prefix + ((impData && impData.model_name) || '')).slice(0, 60);
  }

  function impNetLine() {
    if (!impNet) return '代理状态未知';
    const p = impNet.proxy && impNet.proxy !== '直连' ? `代理 ${impNet.proxy}` : '直连';
    const k = impNet.has_key ? '已填 API Key' : '未填 API Key（公开模型不需要）';
    return `${p} · ${k}`;
  }

  function impCfgHtml() {
    const ph = impNet && impNet.has_key ? '已保存密钥（重新填写可覆盖；留空保存＝清除）' : '留空＝不用密钥（公开模型不需要）';
    return `
      <div class="cmp-imp-cfg">
        <label class="cmp-imp-label">Civitai API Key</label>
        <input class="cmp-search" id="cmp-imp-key" type="password" placeholder="${escapeAttr(ph)}" value="${escapeAttr(impKey)}" />
        <p class="cmp-imp-note">只有「需要登录 / 早期访问」的模型才用得上；密钥只存本地 gallery/data/import_config.json，不读浏览器 Cookie。</p>
        <p class="cmp-imp-note">代理：自动读 Windows 系统代理，当前 ${escapeHtml(impNet && impNet.proxy ? impNet.proxy : '未探测')}。开着 Clash 就会自动走。</p>
        <div class="cmp-mz-footbtns"><button type="button" class="cmp-mini cmp-on" data-act="imp-save">保存</button></div>
      </div>`;
  }

  function impModalHtml() {
    const head = `
      <div class="cmp-mz-modal-head">
        <span>导入 Civitai LoRA</span>
        <button type="button" class="cmp-icon-btn" data-act="imp-close" title="关闭">×</button>
      </div>`;
    if (impDone) {
      return `<div class="cmp-mz-modal cmp-imp-modal">
        ${head}
        <div class="cmp-mz-modal-body">
          <p class="cmp-imp-ok">${escapeHtml(impDone)}</p>
          <p class="cmp-imp-note">代号可在「详细信息」里继续改；封面若没抓到，点封面可手动上传。</p>
          ${impCfg ? impCfgHtml() : ''}
        </div>
        <div class="cmp-mz-modal-foot">
          <button type="button" class="cmp-mini" data-act="imp-another">再导一个</button>
          <button type="button" class="cmp-mini cmp-on" data-act="imp-close">完成</button>
        </div>
      </div>`;
    }
    const body = impData ? impFormHtml() : `
      <div class="cmp-mz-modal-body">
        ${impCfg ? impCfgHtml() : ''}
        <p class="cmp-imp-note">把 Civitai 模型页链接粘进来（形如 <code>https://civitai.com/models/123456</code>，带 <code>?modelVersionId=</code> 更好）。</p>
        <input class="cmp-search cmp-imp-url" id="cmp-imp-url" type="text" placeholder="https://civitai.com/models/…" value="${escapeAttr(impUrl)}" />
        <p class="cmp-imp-note">${escapeHtml(impNetLine())}</p>
        ${impErr ? `<p class="cmp-imp-err">${escapeHtml(impErr)}</p>` : ''}
      </div>
      <div class="cmp-mz-modal-foot">
        <button type="button" class="cmp-mini ${impCfg ? 'cmp-on' : ''}" data-act="imp-cfg">密钥</button>
        <button type="button" class="cmp-mini cmp-on" data-act="imp-preview" ${impBusy ? 'disabled' : ''}>${impBusy ? '正在读取…' : '读取模型信息'}</button>
      </div>`;
    if (impData) return `<div class="cmp-mz-modal cmp-imp-modal">${head}${body}</div>`;
    return `<div class="cmp-mz-modal cmp-imp-modal">${head}${body}</div>`;
  }

  function impFormHtml() {
    const v = impVersion();
    const vs = (impData.versions || []).map((x, i) => `
      <option value="${i}" ${i === impVer ? 'selected' : ''}>${escapeHtml(x.version_name || x.version_id)}　${escapeHtml(x.family_label || '')}　${x.files && x.files[0] ? x.files[0].size_mb + 'MB' : ''}</option>`).join('');
    const cover = v && v.cover
      ? `<img class="cmp-imp-cover" src="${escapeAttr(v.cover)}" alt="" loading="lazy" />`
      : '<div class="cmp-imp-cover cmp-imp-nocover">无封面</div>';
    const file = v && v.files && v.files[0] ? v.files[0] : null;
    const avail = v && v.availability && v.availability !== 'Public'
      ? `<p class="cmp-imp-warn">该版本当前不可公开下载（${escapeHtml(v.availability)}），脚本不会自动扣 Buzz。</p>` : '';
    // 预览时已经拿下载接口探过一次：是早期访问还是缺权限，直接说清楚，别等点了“下载并入库”才报错
    const gate = v && v.gate && v.gate.reason
      ? `<p class="cmp-imp-warn">${escapeHtml(v.gate.reason)}</p>` : '';
    const catOpts = ['功能', '画风', '人物'].map((c) => `<option value="${c}" ${c === impCat ? 'selected' : ''}>${c}</option>`).join('');
    const verMulti = (impData.versions || []).length > 1;
    // 「展开」：下拉只显示一行，名字长的版本看不清；展开成列表能对着版本名/底模/体积挑
    const verList = impVerExpand ? `<div class="cmp-imp-verlist">${(impData.versions || []).map((x, i) => `
      <button type="button" class="cmp-imp-verrow ${i === impVer ? 'cmp-on' : ''}" data-act="imp-verpick" data-idx="${i}">
        <span class="cmp-imp-verrow-name">${escapeHtml(x.version_name || x.version_id)}</span>
        <span class="cmp-imp-verrow-meta">${escapeHtml(x.family_label || '')}${x.files && x.files[0] ? `　${x.files[0].size_mb}MB` : ''}</span>
      </button>`).join('')}</div>` : '';
    const catChips = ['功能', '画风', '人物'].map((c) =>
      `<button type="button" class="cmp-imp-chipbtn ${c === impCat ? 'cmp-on' : ''}" data-act="imp-catpick" data-val="${c}">${c}</button>`).join('');
    const trigChips = impTriggers.length
      ? impTriggers.map((t, i) => `<span class="cmp-imp-trigchip" title="${escapeAttr(t.note || '')}">${escapeHtml(t.text)}<button type="button" data-act="imp-trigdel" data-idx="${i}" title="移除">×</button></span>`).join('')
      : '<span class="cmp-imp-trigempty">作者未标注，可点「添加」手动补</span>';
    return `
      <div class="cmp-imp-actionbar">
        <button type="button" class="cmp-mini cmp-imp-back" data-act="imp-back" ${impBusy ? 'disabled' : ''}>返回</button>
        <button type="button" class="cmp-mini ${impCfg ? 'cmp-on' : ''}" data-act="imp-cfg">密钥</button>
        ${impRunBtnHtml()}
      </div>
      ${impWhyCardHtml()}
      <div class="cmp-mz-modal-body">
        ${impCfg ? impCfgHtml() : ''}
        <div class="cmp-imp-top">
          ${cover}
          <div class="cmp-imp-meta">
            <div class="cmp-imp-title">${escapeHtml(impData.model_name || '')}</div>
            <div class="cmp-imp-sub">${escapeHtml(impData.type || '')}　作者 ${escapeHtml(impData.creator || '未知')}</div>
            <div class="cmp-imp-sub">原名：${escapeHtml(v ? v.origin_name : '-')}</div>
            <div class="cmp-imp-sub">${escapeHtml(v ? v.license : '')}</div>
          </div>
        </div>
        <label class="cmp-imp-label">版本${verMulti ? '<span class="cmp-imp-multitag">（多版本可选）</span>' : ''}</label>
        <div class="cmp-imp-row">
          <select class="cmp-select" id="cmp-imp-ver">${vs}</select>
          <button type="button" class="cmp-imp-expand" data-act="imp-verexpand">${impVerExpand ? '收起' : '展开'}</button>
        </div>
        ${verList}
        <label class="cmp-imp-label">文件名（可自定义）</label>
        <input class="cmp-search" id="cmp-imp-code" type="text" value="${escapeAttr(impCode)}" />
        <label class="cmp-imp-label">分类（可自选）</label>
        <div class="cmp-imp-row">
          <select class="cmp-select" id="cmp-imp-cat">${catOpts}</select>
          <button type="button" class="cmp-imp-expand" data-act="imp-catexpand">${impCatExpand ? '收起' : '展开'}</button>
        </div>
        ${impCatExpand ? `<div class="cmp-imp-catlist">${catChips}</div>` : ''}
        <div class="cmp-imp-trighead">
          <span class="cmp-imp-label cmp-imp-triglabel">触发词</span>
          <button type="button" class="cmp-mini cmp-imp-addtrig" data-act="imp-trigadd">添加</button>
        </div>
        <div class="cmp-imp-trigs">${trigChips}</div>
        <p class="cmp-imp-note">文件：${file ? escapeHtml(file.name) + '　' + file.size_mb + 'MB　' + escapeHtml(file.fp || '') : '无'}</p>
        ${avail}
        ${gate}
        ${impErr && !impFail ? `<p class="cmp-imp-err">${escapeHtml(impErr)}</p>` : ''}
        ${impJob && impBusy ? `
          <div class="cmp-imp-prog" id="cmp-imp-prog"><span style="width:${Math.max(2, Math.min(100, impPct || 0))}%"></span></div>
          <p class="cmp-imp-note" id="cmp-imp-progmsg">${escapeHtml(impMsg || '')}</p>` : ''}
        ${!impJob && impMsg && !impFail ? `<p class="cmp-imp-note">${escapeHtml(impMsg)}</p>` : ''}
        ${impNotice ? `<p class="cmp-imp-note cmp-imp-notice">${escapeHtml(impNotice)}</p>` : ''}
      </div>
      <div class="cmp-mz-modal-foot">
        <span class="cmp-imp-footnote">${escapeHtml(impNetLine())}</span>
      </div>`;
  }

  function renderImport() {
    const host = $('#cmp-imp-modal');
    if (!host) return;
    host.innerHTML = impOpen ? impModalHtml() : '';
    // 按钮的高亮必须跟着开关走：通过 × 关掉时也要变回空心
    const btn = $('#cmp-imp-open');
    if (btn) btn.classList.toggle('cmp-on', impOpen);
  }

  // 弹层比面板高时，底部（早期访问提示、进度、报错）会被面板截掉，渲染完把它顶进视野
  function impReveal() {
    const host = $('#cmp-imp-modal');
    if (!host) return;
    const inner = host.querySelector('.cmp-mz-modal');
    if (!inner) return;
    inner.scrollIntoView({ block: 'end', inline: 'nearest' });
  }

  async function impPreview() {
    const input = $('#cmp-imp-url');
    if (input) impUrl = input.value.trim();
    if (!impUrl) { impErr = '先粘贴模型页链接'; renderImport(); return; }
    impBusy = true; impErr = ''; impDone = '';
    renderImport();
    try {
      const r = await fetch(`${API}/api/import/preview`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: impUrl }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.detail || `HTTP ${r.status}`);
      impData = j;
      // 链接里的 modelVersionId 决定下拉默认选中哪一项；下拉里仍然列出该模型的全部版本
      impVer = Number.isInteger(j.selected_index) ? j.selected_index : 0;
      impCodeTouched = false; impCode = j.suggest_code || impSuggestCode(impVersion());
      impCat = j.suggest_category || '功能';
      // 触发词先填 Civitai 标注的作者词，用户加过/删过就不再被版本切换覆盖
      const tw = (impVersion() && impVersion().trained_words) || [];
      impTriggers = tw.map((w) => ({ text: String(w).trim(), note: '' })).filter((t) => t.text);
      impTrigUser = false;
      impVerExpand = false; impCatExpand = false;
      impErr = '';
    } catch (e) {
      impErr = e.message || String(e);
    } finally {
      impBusy = false;
      renderImport();
      impReveal();
    }
  }

  async function impStart() {
    const v = impVersion();
    if (!v) return;
    const codeEl = $('#cmp-imp-code');
    if (codeEl) { impCode = codeEl.value.trim(); impCodeTouched = true; }
    const catEl = $('#cmp-imp-cat');
    if (catEl) impCat = catEl.value;
    if (!impCode) { impErr = '代号不能为空（它就是文件名）'; renderImport(); return; }
    impBusy = true; impErr = ''; impPct = 0; impMsg = '正在启动…'; impNotice = '';
    impFail = ''; impPaused = false; impSpeed = 0; impWhyOpen = false;
    renderImport();
    impReveal();
    try {
      const r = await fetch(`${API}/api/import/start`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ version: v, meta: impData, code: impCode, category: impCat, triggers: impTriggers }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.detail || `HTTP ${r.status}`);
      impJob = j.job_id;
      impMsg = '正在连接下载地址…';
      renderImport();
      impReveal();
      impPoll();
    } catch (e) {
      impBusy = false; impJob = null; impFail = e.message || String(e);
      renderImport();
      impReveal();
    }
  }

  // 轮询时只改数字和进度条，不整块重绘，否则鼠标悬停会被刷新打断（「暂停」两个字刚出现就消失）
  function impPaint() {
    const bar = $('#cmp-imp-prog');
    if (bar && bar.firstElementChild) {
      bar.firstElementChild.style.width = `${Math.max(2, Math.min(100, impPct || 0))}%`;
    }
    const msg = $('#cmp-imp-progmsg');
    if (msg) msg.textContent = impMsg || '';
    const work = $('#cmp-imp-modal .cmp-imp-work');
    if (work) {
      work.classList.toggle('cmp-imp-paused', !!impPaused);
      const idle = work.querySelector('.cmp-imp-idle');
      const hover = work.querySelector('.cmp-imp-hover');
      if (idle) idle.textContent = impIdleText();
      if (hover) hover.textContent = impPaused ? '继续' : '暂停';
    }
  }

  function impResetRun() {
    impJob = null; impBusy = false; impPaused = false; impSpeed = 0;
    impPct = 0; impMsg = ''; impFail = ''; impWhyOpen = false;
    clearTimeout(impTimer);
  }

  async function impControl(action) {
    if (!impJob) return;
    try {
      await fetch(`${API}/api/import/job/${impJob}/control`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action }),
      });
    } catch (e) { /* 下一次轮询会纠正显示 */ }
  }

  async function impCancel() {
    if (!impJob) return;
    impMsg = '正在取消…';
    impPaint();
    const jobId = impJob;
    try {
      const r = await fetch(`${API}/api/import/job/${jobId}/control`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'cancel' }),
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      setStatus('已取消下载，临时文件正在清理');
    } catch (e) {
      impErr = `取消失败：${e.message || e}`;
    }
  }

  function impPoll() {
    clearTimeout(impTimer);
    impTimer = setTimeout(async () => {
      if (!impJob) return;
      try {
        const r = await fetch(`${API}/api/import/job/${impJob}`, { cache: 'no-store' });
        const j = await r.json();
        impPct = j.pct || 0;
        impMsg = j.message || '';
        impSpeed = Number(j.speed) || 0;
        impPaused = !!j.paused;
        if (j.state === 'done') {
          impBusy = false; impJob = null; impDone = j.message || '已入库';
          impFail = ''; impPaused = false;
          renderImport();
          await fetchModels(true);
          await loadLoraCards();
          renderLoras();
          setStatus(impDone);
          return;
        }
        if (j.state === 'error' || j.state === 'missing') {
          impBusy = false; impJob = null; impPaused = false;
          impFail = j.message || '导入失败'; impWhyOpen = false;
          renderImport();
          impReveal();
          return;
        }
        if (j.state === 'cancelled') {
          impResetRun();
          impErr = ''; impMsg = ''; impNotice = '已取消下载，临时文件已清理';
          renderImport();
          setStatus('已取消下载');
          return;
        }
        impPaint();
        impPoll();
      } catch (e) {
        impMsg = `状态查询失败，重试中…（${e.message || e}）`;
        impPaint();
        impPoll();
      }
    }, 700);
  }

  function bindImport(root) {
    const host = $('#cmp-imp-modal', root);
    if (!host || host.__cmpBound) return;
    host.__cmpBound = true;
    host.addEventListener('click', async (e) => {
      const act = e.target.closest('[data-act]');
      if (!act) return;
      const a = act.getAttribute('data-act');
      if (a === 'imp-close') {
        // 关弹层时如果还在下载，先把任务取消掉，免得后台偷跑、留下半截文件没人管
        if (impJob && impBusy) { const job = impJob; await fetch(`${API}/api/import/job/${job}/control`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action: 'cancel' }) }).catch(() => {}); }
        impOpen = false; impResetRun(); impErr = '';
        impDone = '';
        closeTrigPop();
        renderImport();
      } else if (a === 'imp-another') {
        impData = null; impVer = 0; impCode = ''; impCodeTouched = false;
        impDone = ''; impErr = ''; impUrl = '';
        impTriggers = []; impTrigUser = false; impVerExpand = false; impCatExpand = false;
        closeTrigPop();
        impResetRun();
        renderImport();
      } else if (a === 'imp-preview') {
        impPreview();
      } else if (a === 'imp-back') {
        impData = null; impErr = '';
        impTriggers = []; impTrigUser = false; impVerExpand = false; impCatExpand = false;
        closeTrigPop();
        impResetRun();
        renderImport();
      } else if (a === 'imp-verexpand') {
        impVerExpand = !impVerExpand;
        renderImport();
      } else if (a === 'imp-catexpand') {
        impCatExpand = !impCatExpand;
        renderImport();
      } else if (a === 'imp-verpick') {
        impVer = Number(act.getAttribute('data-idx')) || 0;
        if (!impCodeTouched) impCode = impSuggestCode(impVersion());
        if (!impTrigUser) {
          const tw = (impVersion() && impVersion().trained_words) || [];
          impTriggers = tw.map((w) => ({ text: String(w).trim(), note: '' })).filter((t) => t.text);
        }
        renderImport();
      } else if (a === 'imp-catpick') {
        impCat = act.getAttribute('data-val') || '功能';
        renderImport();
      } else if (a === 'imp-trigadd') {
        openTrigEdit(IMP_TRIG, act);
      } else if (a === 'imp-trigdel') {
        const idx = Number(act.getAttribute('data-idx'));
        impTriggers = impTriggers.filter((_, i) => i !== idx);
        impTrigUser = true;
        closeTrigPop();
        renderImport();
      } else if (a === 'imp-start') {
        impStart();
      } else if (a === 'imp-toggle') {
        impPaused = !impPaused;
        impPaint();
        impControl(impPaused ? 'pause' : 'resume');
      } else if (a === 'imp-cancel') {
        impCancel();
      } else if (a === 'imp-why') {
        impWhyOpen = !impWhyOpen;
        renderImport();
      } else if (a === 'imp-cfg') {
        impCfg = !impCfg;
        renderImport();
      } else if (a === 'imp-save') {
        const el = $('#cmp-imp-key');
        if (el) impKey = el.value.trim();
        try {
          const r = await fetch(`${API}/api/import/config`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ proxy_mode: 'auto', api_key: impKey }),
          });
          if (r.ok) impNet = await r.json();
          impKey = ''; impCfg = false; impErr = '';
          renderImport();
          setStatus(impNet && impNet.has_key ? '已保存 API Key' : '已清除 API Key');
        } catch (e) {
          impErr = `保存失败：${e.message || e}`;
          renderImport();
        }
      }
    });
    host.addEventListener('change', (e) => {
      if (e.target.id === 'cmp-imp-ver') {
        impVer = Number(e.target.value) || 0;
        if (!impCodeTouched) impCode = impSuggestCode(impVersion());
        if (!impTrigUser) {
          const tw = (impVersion() && impVersion().trained_words) || [];
          impTriggers = tw.map((w) => ({ text: String(w).trim(), note: '' })).filter((t) => t.text);
        }
        renderImport();
      } else if (e.target.id === 'cmp-imp-cat') {
        impCat = e.target.value;
      }
    });
    host.addEventListener('input', (e) => {
      if (e.target.id === 'cmp-imp-code') { impCode = e.target.value; impCodeTouched = true; }
      else if (e.target.id === 'cmp-imp-url') { impUrl = e.target.value; }
      else if (e.target.id === 'cmp-imp-key') { impKey = e.target.value; }
    });
  }

  function bindLoraBox(box) {
    if (!box || box.__cmpBound) return;
    box.__cmpBound = true;

    box.addEventListener('click', async (e) => {
      const act = e.target.closest('[data-act]');
      const name = act ? act.getAttribute('data-name') || '' : '';
      if (!act) return;
      const action = act.getAttribute('data-act');

      if (action === 'showall') {
        e.preventDefault();
        loraShowAll = !loraShowAll;
        renderLoras();
        return;
      }
      if (action === 'mz-unpin') {
        e.preventDefault();
        if (!name) return;
        unpinManual(name);
        renderLoras();
        updateButton();
        return;
      }
      if (action === 'trigpick') {
        e.preventDefault();
        openTrigPick(name, act);
        return;
      }
      if (action === 'trigedit') {
        e.preventDefault();
        openTrigEdit(name, act);
        return;
      }
      if (action === 'toggle') {
        e.preventDefault();
        if (!name) return;
        const currentMode = state.loraMode === 'selected' ? 'manual' : (state.loraMode || 'auto');
        if (currentMode === 'none') {
          setStatus('当前是「本次不用 LoRA」，先切到自动或手动模式再启用');
          return;
        }
        // 移除模式下点封面不切换启停，避免想点 × 时误勾选。
        if (box.classList.contains('cmp-mz-grid') && mzRemoving) return;
        const on = selectedLoraNames().has(name);
        if (!on) {
          // 切底模后旧 LoRA 会留在列表里，这里顺手提示架构不同
          const card = loraCard(name);
          if (!loraFitsBase(card) && state.baseFamily) {
            setStatus(`注意：这个 LoRA 是 ${card.family_label} 系，和当前底模架构不同`);
          }
        }
        const wInp = box.querySelector(`.cmp-lc-weight[data-weight="${cssEscape(name)}"], .cmp-lcd-weight [data-weight="${cssEscape(name)}"]`);
        const w = wInp && wInp.value !== '' ? Number(wInp.value) : null;
        setLora(name, !on, w);
        renderLoras();
        updateButton();
        return;
      }
      if (action === 'detail') {
        e.preventDefault();
        loraTagEdit = false;
        loraDetailName = name;
        renderLoras();
        box.scrollTop = 0;
        return;
      }
      if (action === 'back') {
        e.preventDefault();
        loraTagEdit = false;
        loraDetailName = '';
        renderLoras();
        return;
      }
      if (action === 'tagedit') {
        e.preventDefault();
        loraTagEdit = true;
        renderLoras();
        return;
      }
      if (action === 'tagcancel') {
        e.preventDefault();
        loraTagEdit = false;
        renderLoras();
        return;
      }
      if (action === 'tagsave') {
        e.preventDefault();
        const sel = box.querySelector('#cmp-tag-select');
        const category = sel ? sel.value : '';
        if (!['功能', '画风', '人物'].includes(category)) return;
        try {
          const r = await fetch(`${API}/api/lora-cards/meta`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name, patch: { category } }),
          });
          const data = await r.json().catch(() => ({}));
          if (!r.ok || data.ok === false) throw new Error(data.detail || `HTTP ${r.status}`);
          loraTagEdit = false;
          await loadLoraCards();
          renderManualZone();
          setStatus(`标签已改为「${category}」`);
        } catch (err) {
          setStatus(`标签保存失败：${err.message || err}`);
        }
        return;
      }
      if (action === 'cover') {
        e.preventDefault();
        loraDetailName = name;
        renderLoras();
        const inp = $('#cmp-lc-file');
        if (inp) {
          inp.value = '';
          inp.dataset.name = name;
          inp.click();
        }
        return;
      }
      if (action === 'clearcov') {
        e.preventDefault();
        try {
          const r = await fetch(`${API}/api/lora-cover/clear`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name }),
          });
          const data = await r.json().catch(() => ({}));
          if (!r.ok || data.ok === false) throw new Error(data.detail || `HTTP ${r.status}`);
          await loadLoraCards();
          setStatus('封面已清除');
        } catch (err) {
          setStatus(`清除失败：${err.message || err}`);
        }
        return;
      }
      if (action === 'openfolder') {
        e.preventDefault();
        try {
          const r = await fetch(`${API}/api/lora-open`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name }),
          });
          if (!r.ok) throw new Error(`HTTP ${r.status}`);
          setStatus('已在资源管理器里打开');
        } catch (err) {
          setStatus(`打不开文件夹：${err.message || err}`);
        }
        return;
      }
      if (action === 'renamefile') {
        e.preventDefault();
        const oldStem = String(name || '').replace(/\.[^.]+$/, '');
        const val = await openNameDialog({
          title: '重命名 LoRA（文件名即代号）',
          value: oldStem,
          confirmText: '重命名并同步',
        });
        if (!val || val.trim() === oldStem) return;
        setStatus('正在重命名文件并同步预设…');
        try {
          const r = await fetch(`${API}/api/lora-rename`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ old: name, new_name: val.trim() }),
          });
          const data = await r.json().catch(() => ({}));
          if (!r.ok || data.ok === false) throw new Error(data.detail || `HTTP ${r.status}`);
          (state.loras || []).forEach((x) => {
            if (x && x.name === data.old) x.name = data.new;
          });
          if (Array.isArray(state.manualPins)) {
            state.manualPins = state.manualPins.map((n) => (n === data.old ? data.new : n));
          }
          saveState();
          loraDetailName = data.new;
          await loadLoraCards();
          const n = Array.isArray(data.presets_updated) ? data.presets_updated.length : 0;
          setStatus(`已重命名${n ? `，并同步 ${n} 份预设里的引用` : ''}`);
        } catch (err) {
          setStatus(`重命名失败：${err.message || err}`);
        }
      }
    });

    box.addEventListener('change', (e) => {
      const inp = e.target.closest('input[data-weight]');
      if (!inp) return;
      const name = inp.getAttribute('data-weight');
      if (!selectedLoraNames().has(name)) return;
      setLora(name, true, inp.value === '' ? null : Number(inp.value));
      updateButton();
    });

    box.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      const hit = e.target.closest('.cmp-lc-cover[data-act="toggle"]');
      if (!hit) return;
      e.preventDefault();
      hit.click();
    });
  }

  // 磁盘上已经没有的模型（被删或改名）要从当前选择里清掉，
  // 否则摘要、预设摘要和卡片里都会留一个点不开的空条目。
  // 目录没加载成功时不动选择；某一侧返回空列表时也不动，避免把正常选择误删。
  function sameBaseName(a, b) {
    const norm = (v) => String(v || '').replace(/^[^:]*::/, '').replace(/\\/g, '/').split('/').pop().toLowerCase();
    const x = norm(a);
    const y = norm(b);
    if (!x || !y) return false;
    if (x === y) return true;
    return x.replace(/\.(safetensors|ckpt|pt|pth|gguf)$/, '') === y.replace(/\.(safetensors|ckpt|pt|pth|gguf)$/, '');
  }

  function pruneSelection() {
    if (!catalogLoaded) return 0;
    const loras = catalog.loras || [];
    const bases = catalog.bases || [];
    const before = JSON.stringify([state.loras || [], state.manualPins || [], state.base, state.baseKind]);
    let dropped = 0;
    if (loras.length) {
      const loraNames = new Set(loras.map((x) => x.name));
      state.loras = (state.loras || []).filter((x) => {
        const keep = Boolean(x && loraNames.has(x.name));
        if (!keep) dropped += 1;
        return keep;
      });
      state.manualPins = (state.manualPins || []).filter((n) => {
        const keep = loraNames.has(n);
        if (!keep) dropped += 1;
        return keep;
      });
    } else if ((state.loras || []).length) {
      return 0;
    }
    if (state.base) {
      const still = bases.some((b) => sameBaseName(b.name, state.base) && (!state.baseKind || b.kind === state.baseKind));
      if (!still) {
        if (!bases.length) return 0;
        dropped += 1;
        state.base = '';
        state.baseKind = '';
        state.baseFamily = '';
      }
    }
    if (JSON.stringify([state.loras, state.manualPins, state.base, state.baseKind]) !== before) {
      saveState();
      updateButton();
      snapStoredSize();
    }
    return dropped;
  }

  function renderCatalog() {
    const dropped = pruneSelection();
    // 身份和底模对不上就先换过去（生图↔Anima、改图↔Krea2），再画下拉
    const swapped = alignBaseToIdentity();
    baseOptions();
    renderLoras();
    catalog.swapped = swapped || '';
    return dropped;
  }

  function renderPop() {
    const pop = $('#cmp-pop');
    if (!pop) return;
    $('#cmp-search').value = loraQuery;
    updateModeButtons();
    const dropped = renderCatalog();
    updateButton();
    syncPageBar();
    if (catalog.swapped) {
      const fam = identityFamily();
      const tip = fam === 'krea2' ? '改图只能出 Krea2（Kroma）'
        : fam === 'krea2draw' ? 'Krea2 生图只能出 krea2_turbo' : '生图只能出 Anima';
      setStatus(`已按当前助手身份把底模切成「${shortName(catalog.swapped)}」（${tip}）`);
    } else if (dropped) setStatus(`已移除 ${dropped} 个磁盘上已删除的选择`);
    if (!loraCardsLoaded) loadLoraCards();
  }

  function updateModeButtons() {
    const map = {
      auto: $('#cmp-mode-auto'),
      manual: $('#cmp-mode-manual'),
      none: $('#cmp-mode-none'),
    };
    const mode = state.loraMode === 'selected' ? 'manual' : (state.loraMode || 'auto');
    Object.entries(map).forEach(([key, btn]) => {
      if (btn) btn.classList.toggle('cmp-on', mode === key);
    });
  }

  function buildPopover() {
    const pop = document.createElement('div');
    pop.id = 'cmp-pop';
    pop.innerHTML = `
      <div class="cmp-head">
        <div class="cmp-title">绘图模型</div>
        <button class="cmp-icon-btn" id="cmp-refresh" type="button">同步文件夹</button>
        <button class="cmp-icon-btn" id="cmp-close" type="button">×</button>
      </div>
      <div class="cmp-pages" id="cmp-pages">
        <button type="button" class="cmp-page" data-page="draw"><b>生图页</b><span>Anima · 英文标签</span></button>
        <button type="button" class="cmp-page" data-page="kdraw"><b>生图页</b><span>Krea2 · 中文长句</span></button>
        <button type="button" class="cmp-page" data-page="edit"><b>改图页</b><span>Krea2 · 改图换装</span></button>
      </div>
      <div class="cmp-body">
        <div class="cmp-hint">三个页面各是一个独立身份，规则与 system 分开：「生图页（Anima）」只出 Anima、英文标签；「生图页（Krea2）」只出 krea2_turbo、中文长句；「改图页（Krea2）」用 Kroma 改图。底模池按身份过滤，选择存在本浏览器；当轮明确点名别的模型/LoRA 时以当轮为准。</div>
        <div class="cmp-field">
          <label for="cmp-base">底模 / 大模型</label>
          <select id="cmp-base" class="cmp-select"></select>
        </div>
        <div class="cmp-field">
          <label>LoRA（点封面启用；权重留空用助手推荐值）</label>
          <div class="cmp-lora-tools">
            <button type="button" class="cmp-mini" id="cmp-mode-auto">跟随需求自动</button>
            <button type="button" class="cmp-mini" id="cmp-mode-manual">全部手动选</button>
            <button type="button" class="cmp-mini" id="cmp-mode-none">本次不用 LoRA</button>
          </div>
          <div class="cmp-imp-bar">
            <button type="button" class="cmp-mini" id="cmp-imp-open">导入 Civitai 链接</button>
            <span class="cmp-imp-hint" id="cmp-imp-toggle-hint">贴模型页链接，自动抓说明/封面并下载入库</span>
          </div>
          <div id="cmp-imp-modal"></div>
          <div id="cmp-lora-conflict" class="cmp-lora-conflict" hidden></div>
          <div id="cmp-manual-zone" class="cmp-mz"></div>
          <input id="cmp-search" class="cmp-search" type="search" placeholder="搜索代号 / 文件名 / 类别…" />
          <div id="cmp-lora-filter" class="cmp-lora-filter"></div>
          <div id="cmp-lora-list" class="cmp-lora-list"></div>
          <input id="cmp-lc-file" type="file" accept="image/png,image/jpeg,image/webp" hidden />
        </div>
      </div>
      <div class="cmp-foot">
        <span id="cmp-status" class="cmp-status">尚未同步</span>
      </div>`;

    $('#cmp-close', pop).addEventListener('click', () => setOpen(false));
    $('#cmp-pages', pop).addEventListener('click', (e) => {
      const btn = e.target.closest('.cmp-page');
      if (!btn) return;
      e.preventDefault();
      goPage(btn.dataset.page);
    });
    $('#cmp-refresh', pop).addEventListener('click', () => fetchModels(true));
    $('#cmp-search', pop).addEventListener('input', (e) => {
      loraQuery = e.target.value;
      if (loraDetailName) loraDetailName = '';
      renderLoras();
    });
    bindLoraBox($('#cmp-lora-list', pop));
    bindManualZone(pop);
    bindImport(pop);
    $('#cmp-imp-open', pop).addEventListener('click', () => {
      impOpen = !impOpen;
      if (impOpen) { impDone = ''; impErr = ''; }
      renderImport();
      if (impOpen) impLoadNet();
      const btn = $('#cmp-imp-open', pop);
      if (btn) btn.classList.toggle('cmp-on', impOpen);
    });
    $('#cmp-lora-filter', pop).addEventListener('click', (e) => {
      const a = e.target.closest('[data-act="showall"]');
      if (!a) return;
      e.preventDefault();
      loraShowAll = !loraShowAll;
      renderLoras();
    });
    $('#cmp-lc-file', pop).addEventListener('change', (e) => {
      const file = e.target.files && e.target.files[0];
      const name = e.target.dataset.name || '';
      e.target.value = '';
      if (file) setLoraCoverFromFile(name, file);
    });
    $('#cmp-base', pop).addEventListener('change', (e) => {
      const value = e.target.value;
      if (!value) {
        state.base = '';
        state.baseKind = '';
        state.baseFamily = '';
      } else {
        const [kind, ...rest] = value.split('::');
        const name = rest.join('::');
        const item = (catalog.bases || []).find((b) => b.kind === kind && b.name === name);
        state.base = name;
        state.baseKind = kind;
        state.baseFamily = item ? item.family : '';
      }
      snapStoredSize();
      if (pruneLoraPools()) {
        setStatus('已清掉不适配当前底模的 LoRA（跨架构不能混挂）');
      }
      saveState();
      loraDetailName = '';
      renderLoras();
    });
    $('#cmp-mode-auto', pop).addEventListener('click', () => {
      state.loraMode = 'auto';
      saveState();
      updateModeButtons();
      renderLoras();
      setStatus('跟随需求自动选择功能 LoRA；画风/人物只能手动启用');
    });
    $('#cmp-mode-manual', pop).addEventListener('click', () => {
      state.loraMode = 'manual';
      saveState();
      updateModeButtons();
      renderLoras();
      setStatus('全部手动选：只启用你勾选的 LoRA');
    });
    $('#cmp-mode-none', pop).addEventListener('click', () => {
      state.loraMode = 'none';
      saveState();
      mzRemoving = false;
      renderLoras();
      updateModeButtons();
      setStatus('本次不使用任何 LoRA');
    });
    return pop;
  }

  function positionPop() {
    const btn = $('#cmp-model-btn');
    const pop = $('#cmp-pop');
    if (!btn || !pop) return;
    const r = btn.getBoundingClientRect();
    const width = Math.min(390, window.innerWidth - 16);
    pop.style.width = `${width}px`;
    pop.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - width - 8))}px`;
    pop.style.bottom = `${Math.max(8, window.innerHeight - r.top + 8)}px`;
  }

  function setOpen(v) {
    popOpen = v;
    if (v) {
      setScaleOpen(false);
      setPresetOpen(false);
      setLockOpen(false);
      setRealismOpen(false);
      setCmdOpen(false);
    }
    const pop = $('#cmp-pop');
    if (pop) pop.classList.toggle('cmp-open', v);
    if (v) {
      renderPop();
      requestAnimationFrame(positionPop);
      if (!catalog.bases.length && !catalogLoading) fetchModels(false);
    }
  }

  // 会话放进分组后，Open WebUI 会同时保留一个隐藏的输入栏组件和一个可见的输入栏，
  // 页面上出现两个 #input-menu-button。document.querySelector 会拿到排在前面的隐藏那个，
  // 按钮排被挂进 0×0 的隐藏输入栏，用户看到的就是“按钮全没了”。这里只选可见的输入栏。
  function pickVisiblePlus() {
    const all = Array.from(document.querySelectorAll('#input-menu-button'));
    if (!all.length) return null;
    const visible = all.filter((el) => {
      if (!el.isConnected) return false;
      const r = el.getBoundingClientRect();
      if (r.width < 2 || r.height < 2) return false;
      const cs = window.getComputedStyle(el);
      return cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0';
    });
    const inView = visible.filter((el) => {
      const r = el.getBoundingClientRect();
      return r.bottom > 0 && r.top < window.innerHeight && r.right > 0 && r.left < window.innerWidth;
    });
    const pool = inView.length ? inView : visible;
    return pool.length ? pool[pool.length - 1] : all[all.length - 1];
  }

  function mount() {
    const plus = pickVisiblePlus();
    if (!plus || !plus.parentElement) return;
    const host = plus.parentElement;
    // 如果按钮排之前挂在隐藏输入栏里，切到当前可见输入栏（保留原节点和事件监听）。
    const oldWrap = document.getElementById('cmp-model-wrap');
    if (oldWrap && oldWrap.parentElement !== host) host.appendChild(oldWrap);
    let wrap = oldWrap || $('#cmp-model-wrap', host);
    if (!wrap) {
      wrap = document.createElement('div');
      wrap.id = 'cmp-model-wrap';
      wrap.innerHTML = `
        <button id="cmp-model-btn" type="button" title="选择绘图底模和 LoRA">
          <span class="cmp-ico">🎨</span>
          <span class="cmp-summary">自动</span>
          <span class="cmp-caret">▾</span>
        </button>
        <button id="cmp-scale-btn" type="button" title="出图参数">
          <span class="cmp-scale-label">出图参数</span>
        </button>
        <button id="cmp-realism-btn" type="button" title="真人程度">
          <span class="cmp-scale-label">真人程度</span>
        </button>
        <button id="cmp-preset-btn" type="button" title="保存或应用绘图模型/出图参数预设">
          <span class="cmp-scale-label">预设</span>
        </button>
        <button id="cmp-lock-btn" type="button" title="人物锁图（人脸/服装/姿势参考）">
          <span class="cmp-lock-label">锁图</span>
        </button>
        <button id="cmp-cmd-btn" type="button" title="常用指令：点一条直接填进输入框">
          <span class="cmp-cmd-label">常用指令</span>
        </button>`;
      host.appendChild(wrap);

      let scalePop = $('#cmp-scale-pop');
      if (!scalePop) {
        scalePop = document.createElement('div');
        scalePop.id = 'cmp-scale-pop';
        document.body.appendChild(scalePop);
      }

      let presetPop = $('#cmp-preset-pop');
      if (!presetPop) {
        presetPop = document.createElement('div');
        presetPop.id = 'cmp-preset-pop';
        document.body.appendChild(presetPop);
      }

      let lockPop = $('#cmp-lock-pop');
      if (!lockPop) {
        lockPop = document.createElement('div');
        lockPop.id = 'cmp-lock-pop';
        document.body.appendChild(lockPop);
      }

      let realismPop = $('#cmp-realism-pop');
      if (!realismPop) {
        realismPop = document.createElement('div');
        realismPop.id = 'cmp-realism-pop';
        document.body.appendChild(realismPop);
      }

      let cmdPop = $('#cmp-cmd-pop');
      if (!cmdPop) {
        cmdPop = document.createElement('div');
        cmdPop.id = 'cmp-cmd-pop';
        document.body.appendChild(cmdPop);
      }
    }

    // Open WebUI 把「+」所在的容器整块做成可点击（一点就弹附件菜单）。容器被我们这排
    // 按钮撑宽之后，加号右侧的空隙、加号下方的空白也跟着变成「更多」的热区。这里在
    // 容器捕获阶段收口：只放行「+」本身和我们注入的那一排按钮。
    [host, host.parentElement && host.parentElement.parentElement].forEach((box) => {
      if (!box || box.dataset.cmpGuard === '1') return;
      box.dataset.cmpGuard = '1';
      ['pointerdown', 'mousedown', 'pointerup', 'click'].forEach((type) => {
        box.addEventListener(type, (e) => {
          const t = e.target;
          if (!t || typeof t.closest !== 'function') return;
          if (t.closest('#input-menu-button') || t.closest('#cmp-model-wrap')) return;
          e.stopPropagation();
        }, true);
      });
    });

    bindWrap(wrap);
    syncPills();
  }

  // 所有事件统一走幂等绑定：真实浏览器里 React 重渲染可能保留外层容器却丢掉监听，
  // 每次 mount 都补一次，且用 dataset 标记避免重复绑定导致“点了没反应/开关抖动”。
  function bindWrap(wrap) {
    if (!wrap || wrap.dataset.cmpBound === '1') return;
    wrap.dataset.cmpBound = '1';

    // 我们这排按钮挂在 Open WebUI「+（更多）」的同级 flex 里，而那一层整体会响应
    // 指针/点击去弹附件菜单。按钮之间的空隙、药丸下方的空白如果不拦住，点上去就会
    // 误弹“更多”菜单。这里在容器层面统一截断，按钮自己的监听仍然是先执行的。
    ['pointerdown', 'mousedown', 'pointerup', 'click'].forEach((type) => {
      wrap.addEventListener(type, (e) => e.stopPropagation());
    });

    {
      const scaleBtn = $('#cmp-scale-btn', wrap);
      // Open WebUI 输入栏会在父层处理指针/点击事件；不拦住的话，菜单刚展开
      // 就可能同时触发“+”菜单并抢走焦点。
      ['pointerdown', 'mousedown', 'click'].forEach((type) => {
        scaleBtn.addEventListener(type, (e) => e.stopPropagation());
      });
      scaleBtn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        setScaleOpen(!scaleOpen);
      });

      // 「批量&锁图」用文档级捕获处理：直接挂在按钮上的监听在 React 重渲染
      // 换掉按钮节点后会丢失（表现为点了没反应），捕获阶段按 id 匹配最稳。
      if (!window.__cmpLockDelegated) {
        window.__cmpLockDelegated = true;
        document.addEventListener(
          'pointerdown',
          (e) => {
            const t = e.target;
            if (t && t.closest && t.closest('#cmp-lock-btn')) e.stopPropagation();
          },
          true
        );
        document.addEventListener(
          'click',
          (e) => {
            const t = e.target;
            const btn = t && t.closest ? t.closest('#cmp-lock-btn') : null;
            if (!btn) return;
            e.preventDefault();
            e.stopPropagation();
            setLockOpen(!lockOpen);
          },
          true
        );
      }

      if (!window.__cmpCmdDelegated) {
        window.__cmpCmdDelegated = true;
        document.addEventListener(
          'pointerdown',
          (e) => {
            const t = e.target;
            if (t && t.closest && t.closest('#cmp-cmd-btn')) e.stopPropagation();
          },
          true
        );
        document.addEventListener(
          'click',
          (e) => {
            const t = e.target;
            const btn = t && t.closest ? t.closest('#cmp-cmd-btn') : null;
            if (!btn) return;
            e.preventDefault();
            e.stopPropagation();
            setCmdOpen(!cmdOpen);
          },
          true
        );
      }

      const presetBtn = $('#cmp-preset-btn', wrap);
      ['pointerdown', 'mousedown', 'click'].forEach((type) => {
        presetBtn.addEventListener(type, (e) => e.stopPropagation());
      });
      presetBtn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        setPresetOpen(!presetOpen);
      });

      // 「真人程度」和「批量&锁图」一样走文档级捕获：React 重渲染换掉按钮节点后
      // 直接挂在节点上的监听会失效（表现为点了没反应）。
      if (!window.__cmpRealismDelegated) {
        window.__cmpRealismDelegated = true;
        document.addEventListener(
          'pointerdown',
          (e) => {
            const t = e.target;
            if (t && t.closest && t.closest('#cmp-realism-btn')) e.stopPropagation();
          },
          true
        );
        document.addEventListener(
          'click',
          (e) => {
            const t = e.target;
            const btn = t && t.closest ? t.closest('#cmp-realism-btn') : null;
            if (!btn) return;
            e.preventDefault();
            e.stopPropagation();
            setRealismOpen(!realismOpen);
          },
          true
        );
      }

      // 弹层必须挂到 body：Open WebUI 输入栏祖先有 overflow/transform，
      // 留在按钮容器里会被裁掉或压在聊天内容下面。
      let pop = $('#cmp-pop');
      if (!pop) {
        pop = buildPopover();
        document.body.appendChild(pop);
      }

      $('#cmp-model-btn', wrap).addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        setOpen(!popOpen);
      });
      document.addEventListener('click', (e) => {
        // 点菜单里的按钮常常会重渲染整块 DOM，等事件冒到这里 e.target 已经脱离文档，
        // 这时 contains() 会假报“点在外部”把菜单关掉。用派发时固定的 composedPath 判定。
        const path = typeof e.composedPath === 'function' ? e.composedPath() : [];
        const inside = (node) => !!node && (path.length ? path.includes(node) : node.contains(e.target));
        const scaleMenu = $('#cmp-scale-pop');
        const trigMenu = $('#cmp-trig-pop');
        if (popOpen && wrap && !inside(wrap) && pop && !inside(pop) && !inside(trigMenu)) {
          setOpen(false);
        }
        if (scaleOpen && wrap && !inside(wrap) && scaleMenu && !inside(scaleMenu)) {
          setScaleOpen(false);
        }
        const presetMenu = $('#cmp-preset-pop');
        const presetFloat = $('#cmp-preset-row-float');
        const projFloat = $('#cmp-proj-row-float');
        if (
          presetOpen &&
          wrap &&
          !inside(wrap) &&
          presetMenu &&
          !inside(presetMenu) &&
          !inside(presetFloat) &&
          !inside(projFloat)
        ) {
          setPresetOpen(false);
        }
        const lockMenu = $('#cmp-lock-pop');
        if (lockOpen && wrap && !inside(wrap) && lockMenu && !inside(lockMenu)) {
          setLockOpen(false);
        }
        const realismMenu = $('#cmp-realism-pop');
        if (realismOpen && wrap && !inside(wrap) && realismMenu && !inside(realismMenu)) {
          setRealismOpen(false);
        }
        const cmdMenu = $('#cmp-cmd-pop');
        if (cmdOpen && wrap && !inside(wrap) && cmdMenu && !inside(cmdMenu)) {
          setCmdOpen(false);
        }
      });
      window.addEventListener('focus', () => {
        if (presetOpen) loadPresets();
      });
      const repositionPresetFloat = () => {
        const menu = $('#cmp-preset-row-float');
        const anchor = presetMenuId
          ? document.querySelector(`[data-menu="${cssEscape(presetMenuId)}"]`)
          : null;
        if (menu && anchor) positionPresetRowMenu(anchor, menu);
        const projMenu = $('#cmp-proj-row-float');
        const projAnchor = presetProjectMenuId
          ? document.querySelector(`[data-proj-menu="${cssEscape(presetProjectMenuId)}"]`)
          : null;
        if (projMenu && projAnchor) positionPresetRowMenu(projAnchor, projMenu);
      };
      window.addEventListener('resize', repositionPresetFloat);
      document.addEventListener('scroll', repositionPresetFloat, true);
      updateButton();
      updateScale();
      updateLock();
      updateRealism();
    }
  }

  function escapeHtml(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }
  function escapeAttr(s) { return escapeHtml(s); }
  function cssEscape(s) {
    return String(s).replace(/["\\]/g, '\\$&');
  }

  // 「真人程度」关闭、或当前底模没有对齐过的控件时，三项一律按自动发，等于完全不干预。
  function effectiveLevels() {
    const on = state.realismOn !== false && Boolean(realismSupport());
    return {
      render: on && LEVEL_LABELS[state.renderLevel] ? state.renderLevel : 'auto',
      face: on && FACE_LABELS[state.faceLevel] ? state.faceLevel : 'auto',
      char: on && CHAR_LABELS[state.characterMode] ? state.characterMode : 'auto',
    };
  }

  // ------------------------------------------------- 触发词对比图
  // 同一提示词 / 同一种子 / 同一参数，只轮换这张 LoRA 的触发词，串行出图后拼成大图。
  let cmpTarget = '';
  let cmpTimer = 0;
  let cmpJobId = '';
  let cmpItems = [];
  let cmpListErr = '';   // 历史列表读取失败时的提示（不清空 cmpItems）
  let cmpPollMisses = 0; // 进度连续查不到的次数，避免把“暂时查不到”误报成失败
  let cmpParamsOpen = false;

  function cmpCardWeight(name) {
    const hit = (state.loras || []).find((x) => x.name === name);
    const w = hit && hit.weight !== undefined && hit.weight !== null && hit.weight !== ''
      ? Number(hit.weight) : 0.9;
    return Number.isFinite(w) ? w : 0.9;
  }

  function cmpSnapDim(v, fallback) {
    const rules = sizeRules();
    return snapSize(Number(v) > 0 ? v : fallback, rules);
  }

  function cmpLoraKey(name) {
    return String(name || '').split(/[\\/]/).pop().replace(/\.[^.]+$/, '').toLowerCase();
  }

  function cmpIsolatedPanel(panel, loraName, weight) {
    const key = cmpLoraKey(loraName);
    const source = panel && typeof panel === 'object' ? panel : {};
    const target = (source.loras || []).find((x) => x && cmpLoraKey(x.name) === key);
    if (!target) {
      throw new Error('面板 LoRA 列表里找不到这张卡，请确认它处于启用状态后再试。');
    }
    // 对比只测当前这张 LoRA：外部主消息栏/面板里启用的其它 LoRA、自动模式和手动钉选都不参与。
    return {
      ...source,
      lora_mode: 'manual',
      loras: [{ ...target, weight }],
      manual_pins: [],
    };
  }

  function cmpFmtTime(ts) {
    try {
      const d = new Date(ts * 1000);
      const p = (n) => String(n).padStart(2, '0');
      return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
    } catch (e) { return ''; }
  }

  function cmpImageUrl(item, name) {
    const f = name || item.sheet || 'sheet.png';
    return `${API}/api/trigger-compare/image?job=${encodeURIComponent(item.id)}&name=${encodeURIComponent(f)}&t=${Math.round(item.mtime || 0)}`;
  }

  function ensureCmpRoot() {
    let root = $('#cmp-cmp-root');
    if (root) return root;
    root = document.createElement('div');
    root.id = 'cmp-cmp-root';
    root.innerHTML = `
      <div class="cmp-cmp-mask" data-act="cmp-mask"></div>
      <div class="cmp-cmp-modal" role="dialog" aria-label="触发词对比图">
        <div class="cmp-cmp-head">
          <span class="cmp-cmp-title">触发词对比<span class="cmp-cmp-lora" id="cmp-cmp-lora"></span></span>
          <button type="button" class="cmp-icon-btn" data-act="cmp-close" title="关闭">×</button>
        </div>
        <div class="cmp-cmp-gen">
          <div class="cmp-cmp-inputrow">
            <input id="cmp-cmp-prompt" class="cmp-cmp-prompt" type="text"
              placeholder="你想用什么内容做对比图？" maxlength="2000" />
            <button type="button" class="cmp-cmp-start" data-act="cmp-start">开始</button>
          </div>
          <button type="button" class="cmp-cmp-paramtoggle" data-act="cmp-params">
            参数设置<span class="cmp-cmp-arrow">▾</span>
          </button>
          <div class="cmp-cmp-params" id="cmp-cmp-params" hidden>
            <label class="cmp-cmp-field">
              <span>权重</span>
              <input id="cmp-cmp-weight" type="number" min="0" max="2" step="0.05" value="0.9" />
            </label>
            <label class="cmp-cmp-field cmp-cmp-range cmp-cmp-size2">
              <span>原始分辨率</span>
              <span class="cmp-cmp-dim">
                <span class="cmp-cmp-dimname">宽</span>
                <input id="cmp-cmp-width" type="range" min="512" max="2048" step="16" value="1152" />
                <em id="cmp-cmp-width-val">1152</em>
              </span>
              <span class="cmp-cmp-dim">
                <span class="cmp-cmp-dimname">高</span>
                <input id="cmp-cmp-height" type="range" min="512" max="2048" step="16" value="832" />
                <em id="cmp-cmp-height-val">832</em>
              </span>
            </label>
          </div>
          <div class="cmp-cmp-progress" id="cmp-cmp-progress" hidden>
            <div class="cmp-cmp-ptext" id="cmp-cmp-ptext">准备中…</div>
            <div class="cmp-cmp-track"><i id="cmp-cmp-bar"></i></div>
            <button type="button" class="cmp-cmp-cancel" data-act="cmp-cancel">取消任务</button>
          </div>
          <div class="cmp-cmp-err" id="cmp-cmp-err" hidden></div>
        </div>
        <div class="cmp-cmp-listhead">历史对比<span>上新下旧，点击图片放大</span></div>
        <div class="cmp-cmp-list" id="cmp-cmp-list"></div>
      </div>
      <div class="cmp-cmp-lightbox" id="cmp-cmp-lightbox" hidden>
        <div class="cmp-cmp-lb-mask" data-act="cmp-lb-close"></div>
        <div class="cmp-cmp-lb-box">
          <button type="button" class="cmp-icon-btn cmp-cmp-lb-close" data-act="cmp-lb-close" title="关闭">×</button>
          <img class="cmp-cmp-lb-img" id="cmp-cmp-lb-img" alt="触发词对比大图" />
          <aside class="cmp-cmp-lb-info" id="cmp-cmp-lb-info"></aside>
        </div>
      </div>`;
    document.body.appendChild(root);

    root.addEventListener('click', onCmpClick);
    root.addEventListener('input', (e) => {
      if (e.target.id === 'cmp-cmp-width' || e.target.id === 'cmp-cmp-height') {
        const lab = $(`#${e.target.id}-val`, root);
        if (lab) lab.textContent = e.target.value;
      }
    });
    document.addEventListener('click', (e) => {
      if (!root.classList.contains('cmp-open')) return;
      if (e.target.closest('.cmp-cmp-moremenu') || e.target.closest('[data-act="cmp-more"]')) return;
      root.querySelectorAll('.cmp-cmp-moremenu.cmp-on').forEach((m) => m.classList.remove('cmp-on'));
    });
    return root;
  }

  function renderCmpList() {
    const root = $('#cmp-cmp-root');
    const box = $('#cmp-cmp-list', root);
    if (!box) return;
    // 加载失败时给出可重试的提示，且不抹掉上一次已显示的记录。
    const errBar = cmpListErr
      ? `<div class="cmp-cmp-listerr"><span>${escapeHtml(cmpListErr)}</span>
          <button type="button" data-act="cmp-reload">重试</button></div>`
      : '';
    if (!cmpItems.length) {
      box.innerHTML = errBar || '<div class="cmp-cmp-empty">还没有对比图。填好描述后点「开始」，每个触发词会各出一张并拼在这里。</div>';
      return;
    }
    box.innerHTML = errBar + cmpItems.map((it) => {
      const words = (it.variants || []).map((v) => v.none ? '不注入' : v.word).filter(Boolean);
      return `<div class="cmp-cmp-item" data-id="${escapeAttr(it.id)}">
        <div class="cmp-cmp-itemmeta">
          <span class="cmp-cmp-itemtitle" title="${escapeAttr(it.title)}">${escapeHtml(it.title)}</span>
          <span class="cmp-cmp-itemsub">${cmpFmtTime(it.mtime)} · ${words.length} 张 · 种子 ${it.seed || '-'}</span>
        </div>
        <div class="cmp-cmp-thumbwrap">
          <img class="cmp-cmp-thumb" data-act="cmp-view" data-id="${escapeAttr(it.id)}"
            src="${cmpImageUrl(it)}" alt="触发词对比图" loading="lazy" />
          <button type="button" class="cmp-cmp-more" data-act="cmp-more" data-id="${escapeAttr(it.id)}">更多</button>
          <div class="cmp-cmp-moremenu" data-id="${escapeAttr(it.id)}">
            <button type="button" data-act="cmp-folder" data-id="${escapeAttr(it.id)}">打开文件位置</button>
            <button type="button" data-act="cmp-del" data-id="${escapeAttr(it.id)}">删除</button>
          </div>
        </div>
      </div>`;
    }).join('');
  }

  async function loadCmpList() {
    try {
      const q = cmpTarget ? `?lora=${encodeURIComponent(cmpTarget)}` : '';
      const r = await fetch(`${API}/api/trigger-compare/list${q}`, { cache: 'no-store' });
      if (!r.ok) throw new Error(`接口返回 ${r.status}`);
      const d = await r.json().catch(() => ({}));
      const all = Array.isArray(d.items) ? d.items : [];
      // 双保险：后端按 lora 过滤，前端再按当前 LoRA 文件名精确筛一次，避免串卡。
      cmpItems = cmpTarget
        ? all.filter((it) => (it.lora_name || it.title) === cmpTarget)
        : all;
      cmpListErr = '';
    } catch (e) {
      // 读失败不再把列表静默清空——保留上一次结果，并给一条可重试的提示。
      cmpListErr = `对比记录加载失败：${(e && e.message) || '网络异常'}`;
    }
    renderCmpList();
  }

  function setCmpProgress(running, text, done, total) {
    const root = $('#cmp-cmp-root');
    const prog = $('#cmp-cmp-progress', root);
    const start = $('.cmp-cmp-start', root);
    const err = $('#cmp-cmp-err', root);
    if (err) { err.hidden = true; err.textContent = ''; }
    if (prog) prog.hidden = !running;
    if (start) { start.disabled = running; start.textContent = running ? '生成中…' : '开始'; }
    if (running) {
      const t = $('#cmp-cmp-ptext', root);
      const bar = $('#cmp-cmp-bar', root);
      if (t) t.textContent = text || '生成中…';
      const pct = total > 0 ? Math.max(4, Math.round((done / total) * 100)) : 8;
      if (bar) bar.style.width = `${pct}%`;
    }
  }

  function setCmpError(msg) {
    const root = $('#cmp-cmp-root');
    const err = $('#cmp-cmp-err', root);
    if (!err) return;
    if (!msg) { err.hidden = true; err.textContent = ''; return; }
    err.hidden = false;
    err.textContent = msg;
  }

  function stopCmpTimer() {
    if (cmpTimer) { clearInterval(cmpTimer); cmpTimer = 0; }
  }

  async function cmpPoll() {
    if (!cmpJobId) return;
    let d = null;
    try {
      const r = await fetch(`${API}/api/trigger-compare/state?job_id=${encodeURIComponent(cmpJobId)}`, { cache: 'no-store' });
      if (r.ok) d = await r.json().catch(() => null);
    } catch (e) { d = null; }
    const p = (d && d.progress) || {};
    const status = p.status || (d && d.manifest && d.manifest.status) || '';
    if (!d || (!d.running && !status)) {
      // 状态暂时读不到（服务重启空窗、目录刚被清理、瞬时抖动）不再立刻报“生成失败”，
      // 先连续容忍 20 次（约 30 秒），仍读不到才给一条明确、可自证的提示。
      cmpPollMisses += 1;
      if (cmpPollMisses >= 20) {
        stopCmpTimer();
        setCmpProgress(false);
        setCmpError('连续 30 秒查不到这个任务的进度（可能服务重启或任务记录已被清理）。请稍后在下方历史记录里确认结果。');
        cmpJobId = '';
      }
      return;
    }
    cmpPollMisses = 0;
    if (d.running) {
      setCmpProgress(true, p.current || '生成中…', Number(p.done || 0), Number(p.total || 0));
      return;
    }
    stopCmpTimer();
    setCmpProgress(false);
    if (status === 'done') {
      await loadCmpList();
      const item = cmpItems.find((x) => x.id === cmpJobId);
      if (item) openCmpLightbox(item);
      setStatus('触发词对比图已生成');
    } else if (status === 'cancelled') {
      setCmpError('任务已取消，已生成的临时图片已清理。');
      loadCmpList();
    } else {
      setCmpError((p.error || (d.manifest && d.manifest.error) || '生成失败，请查看 worker.log。').slice(0, 600));
      loadCmpList();
    }
    cmpJobId = '';
  }

  function startCmpTimer(jobId) {
    stopCmpTimer();
    cmpJobId = jobId;
    cmpPollMisses = 0;
    cmpTimer = setInterval(cmpPoll, 1500);
    cmpPoll();
  }

  async function resumeCmpJob() {
    try {
      const r = await fetch(`${API}/api/trigger-compare/state`, { cache: 'no-store' });
      const d = await r.json().catch(() => ({}));
      // 只接管属于当前 LoRA 的任务；别的 LoRA 在跑时，本面板显示自己的历史。
      if (d && d.running && d.job_id && (!cmpTarget || !d.lora_name || d.lora_name === cmpTarget)) {
        setCmpProgress(true, (d.progress && d.progress.current) || '生成中…',
          Number(d.progress && d.progress.done || 0), Number(d.progress && d.progress.total || 0));
        startCmpTimer(d.job_id);
      }
    } catch (e) { /* 没有在跑的任务 */ }
  }

  function openCmpLightbox(item) {
    const root = $('#cmp-cmp-root');
    const lb = $('#cmp-cmp-lightbox', root);
    const img = $('#cmp-cmp-lb-img', root);
    const info = $('#cmp-cmp-lb-info', root);
    if (!lb || !img || !info) return;
    img.src = cmpImageUrl(item);
    const words = (item.variants || []).map((v) => {
      if (v.none) return '不注入';
      return v.deduped ? `${v.word}（已含于质量词，未重复注入）` : v.word;
    });
    const others = item.other_loras || [];
    const res = Array.isArray(item.resolution) && item.resolution[0]
      ? `${item.resolution[0]}×${item.resolution[1]}` : '-';
    const rawPrompt = String(item.raw_prompt || '').trim();
    const finalPrompt = String(item.prompt || '').trim();
    let promptRows;
    if (item.prompt_rewritten && rawPrompt && finalPrompt && rawPrompt !== finalPrompt) {
      promptRows = `
        <dt>原始描述</dt><dd class="cmp-cmp-lb-prompt cmp-cmp-lb-raw">${escapeHtml(rawPrompt)}</dd>
        <dt>转换提示词</dt><dd class="cmp-cmp-lb-prompt">${escapeHtml(finalPrompt)}</dd>`;
    } else {
      promptRows = `
        <dt>提示词</dt><dd class="cmp-cmp-lb-prompt">${escapeHtml(finalPrompt || rawPrompt || '-')}</dd>`;
    }
    info.innerHTML = `
      <div class="cmp-cmp-lb-title" title="${escapeAttr(item.title)}">${escapeHtml(item.title)}</div>
      <dl>
        <dt>底模</dt><dd>${escapeHtml(item.base || '-')}</dd>
        ${promptRows}
        <dt>种子</dt><dd>${item.seed || '-'}</dd>
        <dt>采样</dt><dd>${escapeHtml([item.sampler, item.steps ? item.steps + ' 步' : '', item.cfg_scale ? 'CFG ' + item.cfg_scale : ''].filter(Boolean).join(' / ') || '-')}</dd>
        <dt>分辨率</dt><dd>${res} · 放大 ×${item.upscale_rate || 1}</dd>
        <dt>其他 LoRA</dt><dd>${others.length ? escapeHtml(others.map((x) => `${x.name}（${x.weight}）`).join('、')) : '无'}</dd>
        <dt>触发词</dt><dd>${words.length ? escapeHtml(words.join('、')) : '-'}</dd>
        <dt>时间</dt><dd>${cmpFmtTime(item.mtime)}</dd>
      </dl>
      <div class="cmp-cmp-lb-actions">
        <button type="button" data-act="cmp-folder" data-id="${escapeAttr(item.id)}">打开文件位置</button>
        <button type="button" class="cmp-cmp-delbtn" data-act="cmp-del" data-id="${escapeAttr(item.id)}">删除</button>
      </div>`;
    lb.hidden = false;
  }

  function closeCmpLightbox() {
    const root = $('#cmp-cmp-root');
    const lb = $('#cmp-cmp-lightbox', root);
    if (lb) lb.hidden = true;
  }

  async function onCmpClick(e) {
    const actEl = e.target.closest('[data-act]');
    if (!actEl) return;
    const act = actEl.getAttribute('data-act');
    const root = $('#cmp-cmp-root');

    if (act === 'cmp-close' || act === 'cmp-mask') {
      root.classList.remove('cmp-open');
      stopCmpTimer();
      closeCmpLightbox();
      return;
    }
    if (act === 'cmp-lb-close') { closeCmpLightbox(); return; }

    if (act === 'cmp-params') {
      cmpParamsOpen = !cmpParamsOpen;
      const box = $('#cmp-cmp-params', root);
      const arrow = $('.cmp-cmp-arrow', actEl);
      if (box) box.hidden = !cmpParamsOpen;
      if (arrow) arrow.textContent = cmpParamsOpen ? '▴' : '▾';
      return;
    }

    if (act === 'cmp-more') {
      e.stopPropagation();
      const id = actEl.getAttribute('data-id');
      root.querySelectorAll('.cmp-cmp-moremenu').forEach((m) => {
        m.classList.toggle('cmp-on', m.getAttribute('data-id') === id && !m.classList.contains('cmp-on'));
      });
      return;
    }

    if (act === 'cmp-view') {
      const id = actEl.getAttribute('data-id');
      const item = cmpItems.find((x) => x.id === id);
      if (item) openCmpLightbox(item);
      return;
    }

    if (act === 'cmp-reload') {
      cmpListErr = '';
      renderCmpList();
      await loadCmpList();
      return;
    }

    if (act === 'cmp-folder') {
      const id = actEl.getAttribute('data-id');
      root.querySelectorAll('.cmp-cmp-moremenu.cmp-on').forEach((m) => m.classList.remove('cmp-on'));
      try {
        const r = await fetch(`${API}/api/trigger-compare/open-folder`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ job_id: id }),
        });
        // 原来不校验响应，404/500 也静默当成功。
        if (!r.ok) {
          const j = await r.json().catch(() => ({}));
          throw new Error(j.detail || `打开目录失败（${r.status}）`);
        }
      } catch (err) { setCmpError(`打开目录失败：${err.message || err}`); }
      return;
    }

    if (act === 'cmp-del') {
      const id = actEl.getAttribute('data-id');
      root.querySelectorAll('.cmp-cmp-moremenu.cmp-on').forEach((m) => m.classList.remove('cmp-on'));
      const okDelCmp = await openConfirmDialog({
        title: '删除对比记录',
        message: '删除这条对比记录及其全部图片文件？此操作不可恢复。',
        confirmText: '删除',
        danger: true,
      });
      if (!okDelCmp) return;
      try {
        const r = await fetch(`${API}/api/trigger-compare/delete`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ job_id: id }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
        closeCmpLightbox();
        await loadCmpList();
        setStatus('对比记录已删除');
      } catch (err) {
        setCmpError(`删除失败：${err.message || err}`);
      }
      return;
    }

    if (act === 'cmp-cancel') {
      if (!cmpJobId) return;
      try {
        const r = await fetch(`${API}/api/trigger-compare/cancel`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ job_id: cmpJobId }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
        if (d.comfy && d.comfy.interrupt === false) {
          setCmpProgress(true, '取消指令已记录；ComfyUI 没响应打断，当前这张可能仍会出完，随后停止。', 0, 0);
        } else {
          setCmpProgress(true, '正在取消…', 0, 0);
        }
      } catch (err) { setCmpError(`取消失败：${err.message || err}`); }
      return;
    }

    if (act === 'cmp-start') {
      const promptEl = $('#cmp-cmp-prompt', root);
      const prompt = String(promptEl.value || '').trim();
      if (!prompt) { setCmpError('请先填写对比用的画面描述。'); promptEl.focus(); return; }
      if (!cmpTarget) return;
      if (!(state.loras || []).some((x) => x.name === cmpTarget)) {
        setCmpError('这张 LoRA 当前未启用，请先在面板里打开它。');
        return;
      }
      const words = loraTriggers(cmpTarget).map((t) => ({ word: t.text }));
      words.push({ word: '', none: true });
      const cmpW = cmpSnapDim($('#cmp-cmp-width', root).value, 1152);
      const cmpH = cmpSnapDim($('#cmp-cmp-height', root).value, 832);
      const cmpWeight = Number($('#cmp-cmp-weight', root).value) || cmpCardWeight(cmpTarget);
      let cmpPanel;
      try {
        cmpPanel = cmpIsolatedPanel(selectionPayload(), cmpTarget, cmpWeight);
      } catch (err) {
        setCmpError(err.message || String(err));
        return;
      }
      const body = {
        lora_name: cmpTarget,
        prompt,
        weight: cmpWeight,
        width: cmpW,
        height: cmpH,
        // 对比图只看原始分辨率，放大倍率不参与（）。
        hires_scale: 1,
        panel: cmpPanel,
        variants: words,
      };
      setCmpError('');
      setCmpProgress(true, '正在提交任务…', 0, words.length);
      try {
        const r = await fetch(`${API}/api/trigger-compare/start`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
        await loadCmpList();
        startCmpTimer(d.job_id);
      } catch (err) {
        setCmpProgress(false);
        setCmpError(`启动失败：${err.message || err}`);
      }
    }
  }

  function openCompare(name) {
    if (!(state.loras || []).some((x) => x.name === name)) {
      setStatus('请先启用这张 LoRA，再生成触发词对比图。');
      return;
    }
    closeTrigPop();
    cmpTarget = name;
    const root = ensureCmpRoot();
    root.classList.add('cmp-open');
    $('#cmp-cmp-lora', root).textContent = name;
    const wEl = $('#cmp-cmp-weight', root);
    if (wEl) wEl.value = String(cmpCardWeight(name));
    const sz0 = displaySize();
    const cmpRules = sz0.rules;
    const cmpW0 = cmpSnapDim(sz0.w, cmpRules.defaultW);
    const cmpH0 = cmpSnapDim(sz0.h, cmpRules.defaultH);
    const cmpWEl = $('#cmp-cmp-width', root);
    const cmpHEl = $('#cmp-cmp-height', root);
    [cmpWEl, cmpHEl].forEach((el) => {
      if (!el) return;
      el.min = String(cmpRules.min);
      el.max = String(cmpRules.max);
      el.step = String(cmpRules.step);
    });
    if (cmpWEl) cmpWEl.value = String(cmpW0);
    if (cmpHEl) cmpHEl.value = String(cmpH0);
    const cmpWLab = $('#cmp-cmp-width-val', root);
    const cmpHLab = $('#cmp-cmp-height-val', root);
    if (cmpWLab) cmpWLab.textContent = String(cmpW0);
    if (cmpHLab) cmpHLab.textContent = String(cmpH0);
    cmpParamsOpen = false;
    const params = $('#cmp-cmp-params', root);
    if (params) params.hidden = true;
    const arrow = $('.cmp-cmp-arrow', root);
    if (arrow) arrow.textContent = '▾';
    setCmpProgress(false);
    setCmpError('');
    loadCmpList();
    resumeCmpJob();
  }

  function selectionPayload() {
    const lv = effectiveLevels();
    const size = displaySize();
    const batchCap = batchMaxFor(size.w, size.h, state.hiresScale);
    return {
      base: state.base || '',
      base_kind: state.baseKind || '',
      base_family: state.baseFamily || '',
      lora_mode: state.loraMode === 'selected' ? 'manual' : (state.loraMode || 'auto'),
      loras: (state.loras || []).filter((x) => x && x.name).map((x) => ({
        ...x,
        // 触发词：选了就发选中的，没选过就发作者主触发词（不再有「不注入」档）
        trigger: loraTrigger(x.name),
        // 以当前生效的固定信息为准（启用项快照 / 全局元数据兜底）。
        fixed_words: loraFixedWords(x.name),
        fixed_negative: loraFixedNegative(x.name),
        fixed_params: fixedParamsForSave(loraFixedParams(x.name)),
      })),
      manual_pins: (state.manualPins || []).filter(Boolean),
      hires_scale: Number(state.hiresScale || 1),
      hires_mode: modeOfState(state),
      batch_size: Math.max(1, Math.min(batchCap, Number(state.batchSize || 1))),
      // true＝同批每张独立随机种子；false＝固定起始种子每张依次 +1。默认开。不进预设。
      random_seed: state.randomSeed !== false,
      //   true＝中文提示词模式（中文原样进编码器，跳过后端拦截）；默认 false。
      prompt_cn: state.promptCn === true,
      width: Number(state.width || 0),
      height: Number(state.height || 0),
      realism_on: state.realismOn !== false,
      render_level: lv.render,
      face_level: lv.face,
      character_mode: lv.char,
      //   用户自改的档位词；空则不发，工具用内置默认。
      level_words: state.levelWords && Object.keys(state.levelWords).length ? state.levelWords : null,
      // 当前预设名只用于出图后的图片详情（"这张图用的哪个预设"）。
      preset: currentPresetName || '',
      lock: lockHeaderValue(),
    };
  }

  function selectionHeaderValue() {
    const payload = selectionPayload();
    const lk = payload.lock;
    const lockActive = Boolean(lk && lk.enabled && lk.face);
    const active = payload.base || payload.lora_mode === 'none' ||
      (payload.lora_mode === 'manual' && payload.loras.length) ||
      (payload.lora_mode === 'auto' && payload.loras.length) ||
      payload.hires_scale > 1.001 ||
      payload.batch_size > 1 ||
      (payload.width > 0 && payload.height > 0) ||
      payload.render_level !== 'auto' ||
      payload.face_level !== 'auto' ||
      payload.character_mode !== 'auto' ||
      payload.prompt_cn === true ||
      lockActive;
    return active ? encodeURIComponent(JSON.stringify(payload)) : '';
  }

  function lockHeaderValue() {
    const lk = normalizeLock(state.lock);
    if (!lk.enabled || !lk.face) return null;
    return {
      enabled: true,
      face: lk.face,
      style: lk.style || '',
      pose: lk.pose || '',
      face_weight: lk.faceWeight,
      expr_weight: lk.exprWeight,
      style_weight: lk.styleWeight,
      face_end: lk.faceEnd,
      expr_end: lk.exprEnd,
      pose_weight: lk.poseWeight,
      pose_end: lk.poseEnd,
      pose_hands: lk.poseHands !== false,
      pose_face: true,
      expr_mode: lk.exprMode || 'auto',
      expr_auto: (lk.exprMode || 'auto') !== 'off',
    };
  }

  // 画廊「到改图页改」带过来的图片路径。输入框预填会被 OWUI 的重渲染吞掉（试过），
  // 所以发送时在请求体里兜一道：最后一条 user 消息里没有引用标记，就把路径补进去。
  function pendingRefPath() {
    try { return sessionStorage.getItem('cmp_ref_pending') || ''; } catch (e) { return ''; }
  }

  function clearPendingRefPath() {
    try { sessionStorage.removeItem('cmp_ref_pending'); } catch (e) {}
  }

  function msgTextOf(content) {
    if (typeof content === 'string') return content;
    if (Array.isArray(content)) {
      return content.map((p) => (p && (p.text || p.content)) || '').join('\n');
    }
    return '';
  }

  function setMsgText(content, text) {
    if (typeof content === 'string') return text;
    if (Array.isArray(content)) {
      let done = false;
      const out = content.map((p) => {
        if (!done && p && p.type === 'text') {
          done = true;
          return { ...p, text };
        }
        return p;
      });
      if (!done) out.unshift({ type: 'text', text });
      return out;
    }
    return text;
  }

  function injectPendingRef(raw) {
    if (typeof raw !== 'string' || !raw) return raw;
    const ref = pendingRefPath();
    const hint = panelBaseHint();
    if (!ref && !hint) return raw;
    let body = null;
    try { body = JSON.parse(raw); } catch (e) { return raw; }
    const msgs = body && Array.isArray(body.messages) ? body.messages : null;
    if (!msgs || !msgs.length) return raw;
    for (let i = msgs.length - 1; i >= 0; i -= 1) {
      const m = msgs[i];
      if (!m || m.role !== 'user') continue;
      const cur = msgTextOf(m.content);
      const parts = [];
      // 换底模为 Krea2 生图时告诉模型「这轮用中文原句」，否则它会按 Anima 的英文规则写。
      if (hint && cur.indexOf('【绘图底模：') < 0) parts.push(hint);
      // 画廊带过来的图：消息里没有引用标记就补路径，补完清掉，避免下一轮继续粘着。
      // 标记跟着动作走（编辑 / 局部改 / 锁脸重画 / 基于这张重出），不再写死【编辑这张图】。
      if (ref) {
        const pm = takePendingMarker();
        const marker = (pm && pm.marker) || '【编辑这张图】';
        if (cur.indexOf(marker) < 0) parts.push(marker + ref);
        clearPendingMarker();
        clearPendingRefPath();
      }
      if (!parts.length) return raw;
      m.content = setMsgText(m.content, parts.join('\n') + '\n' + cur);
      try { return JSON.stringify(body); } catch (e) { return raw; }
    }
    return raw;
  }

  // 生图（Krea2）身份下，模型看不见面板选了 turbo，
  // 随消息带一句提示，让它直接用中文原句，别翻英文标签。
  function panelBaseHint() {
    if (identityFamily() !== 'krea2draw') return '';
    return '【绘图底模：krea2_turbo（Krea2 生图）· 提示词用中文一整句，不要翻英文、不要逗号标签】';
  }

  function patchNetwork() {
    if (window.__cmpFetchPatched) return;
    window.__cmpFetchPatched = true;

    const origFetch = window.fetch;
    window.fetch = function (input, init) {
      try {
        const url = typeof input === 'string' ? input : (input && input.url) || '';
        if (url.includes('/chat/completions')) {
          const val = selectionHeaderValue();
          if (val) {
            if (input instanceof Request) {
              const headers = new Headers(input.headers);
              headers.set('X-Comfy-Panel-Selection', val);
              input = new Request(input, { headers });
            } else {
              init = init || {};
              const headers = new Headers(init.headers || {});
              headers.set('X-Comfy-Panel-Selection', val);
              init.headers = headers;
            }
          }
          if (init && typeof init.body === 'string') {
            init.body = injectPendingRef(init.body);
          }
        }
      } catch (e) {
        // 选择器不能影响正常发送。
      }
      return origFetch.call(this, input, init);
    };

    const origOpen = XMLHttpRequest.prototype.open;
    const origSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (method, url) {
      this.__cmpUrl = String(url || '');
      return origOpen.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function (body) {
      try {
        if (this.__cmpUrl && this.__cmpUrl.includes('/chat/completions')) {
          const val = selectionHeaderValue();
          if (val) this.setRequestHeader('X-Comfy-Panel-Selection', val);
          if (typeof body === 'string') body = injectPendingRef(body);
        }
      } catch (e) {}
      return origSend.call(this, body);
    };
  }

  /* ==========================================================================
   * #185 双页面：生图页（Anima）/ 改图页（Krea2）
   * 之前的坑是「切身份必须开新会话」——老会话里换模型会返回空内容。
   * 这里的做法是：每个身份各养一个常驻会话，页面之间是"跳过去"，而不是"就地换模型"。
   * 会话 id 存在 localStorage（cmp_pages_v1），失效就重建。
   * ========================================================================== */
  const PAGE_KEY = 'cmp_pages_v1';
  const PAGE_DEF = {
    draw: { model: 'comfyui-anima', label: '生图页', title: '生图页（Anima）' },
    kdraw: { model: 'comfyui-krea2-draw', label: '生图页（Krea2）', title: '生图页（Krea2）' },
    edit: { model: 'comfyui-krea2', label: '改图页', title: '改图页（Krea2）' },
  };

  function pageToken() {
    try { return localStorage.getItem('token') || ''; } catch (e) { return ''; }
  }

  function pageRec() {
    try { return JSON.parse(localStorage.getItem(PAGE_KEY) || '{}') || {}; } catch (e) { return {}; }
  }

  function savePageRec(rec) {
    try { localStorage.setItem(PAGE_KEY, JSON.stringify(rec || {})); } catch (e) {}
  }

  function chatIdFromUrl() {
    const m = location.pathname.match(/\/c\/([0-9a-fA-F-]{36})/);
    return m ? m[1] : '';
  }

  // 当前在哪个页面：优先看助手身份，再看当前会话 id 是不是我们建的那几个。
  function currentPageKind() {
    const fam = identityFamily();
    if (fam === 'anima') return 'draw';
    if (fam === 'krea2draw') return 'kdraw';
    if (fam === 'krea2') return 'edit';
    const id = chatIdFromUrl();
    if (!id) return '';
    const rec = pageRec();
    return Object.keys(PAGE_DEF).find((k) => rec[k] && rec[k].id === id) || '';
  }

  async function chatExists(id) {
    if (!id) return false;
    try {
      const r = await fetch('/api/v1/chats/' + encodeURIComponent(id), {
        headers: { Authorization: 'Bearer ' + pageToken(), Accept: 'application/json' },
      });
      return r.ok;
    } catch (e) {
      return false;
    }
  }

  async function createPageChat(kind) {
    const def = PAGE_DEF[kind];
    const body = {
      chat: {
        id: (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now()),
        title: def.title,
        models: [def.model],
        messages: [],
        history: { messages: {}, currentId: null },
        tags: [],
        files: [],
        timestamp: Date.now(),
      },
    };
    const r = await fetch('/api/v1/chats/new', {
      method: 'POST',
      headers: {
        Authorization: 'Bearer ' + pageToken(),
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify(body),
    });
    if (!r.ok) throw new Error(`新建${def.label}失败（HTTP ${r.status}）`);
    let j = null;
    try { j = await r.json(); } catch (e) { j = null; }
    return (j && j.id) || body.chat.id;
  }

  async function ensurePageChat(kind) {
    const rec = pageRec();
    const cur = rec[kind] && rec[kind].id;
    if (cur && (await chatExists(cur))) return cur;
    const id = await createPageChat(kind);
    rec[kind] = { id, model: PAGE_DEF[kind].model, at: Date.now() };
    savePageRec(rec);
    return id;
  }

  async function goPage(kind, ref) {
    const def = PAGE_DEF[kind];
    if (!def) return;
    const here = currentPageKind();
    if (here === kind && !ref) {
      setStatus(`已经在${def.label}了`);
      return;
    }
    try {
      setStatus(`正在打开${def.label}…`);
      const id = await ensurePageChat(kind);
      if (chatIdFromUrl() === id && !ref) {
        setStatus(`已经在${def.label}了`);
        return;
      }
      location.href = '/c/' + id + (ref ? '?cmp_ref=' + encodeURIComponent(ref) : '');
    } catch (e) {
      setStatus(e.message || '打开失败');
    }
  }

  function syncPageBar() {
    const kind = currentPageKind();
    document.querySelectorAll('#cmp-pages .cmp-page').forEach((btn) => {
      btn.classList.toggle('cmp-on', btn.dataset.page === kind);
    });
  }

  // 画廊各种「以这张图为输入」的动作要落到对的页面上：
  //   编辑/局部改 → 改图页（Krea2 + Kroma）
  //   锁脸重画   → 生图页（Anima，锁图/FaceID 在 Anima 链上）
  //   基于这张重出 → 按这张图自己的家族走（krea2 产物回 Krea2 生图页，其余回 Anima 生图页）
  function markerTemplate(marker) {
    const map = {
      '【编辑这张图】': '我的要求：',
      '【改这张图的局部】': '我的要求（改哪里、换成什么）：',
      '【锁脸重画】': '要求：保持同一个人物的长相、发型和穿着，按我说的改场景/动作/光线。\n我的要求：',
      '【基于这张重出】': '我的要求（例如：保持构图换光线 / 换底模重出 / 用旧种子再来一张）：',
    };
    return map[marker] || '我的要求：';
  }

  function pageForAction(act, path) {
    if (act === 'edit' || act === 'mask') return 'edit';
    if (act === 'face') return 'draw';
    if (act === 'regen') return /[\\/]krea2[\\/]|krea2_/i.test(String(path || '')) ? 'kdraw' : 'draw';
    return '';
  }

  // 供画廊调用：当前在哪个页面 / 带着引用跳到某个页面。
  // maskRef 可以是 file_id 字符串，也可以是 {file_id, name}：跨会话时 file_id 会变
  // （同一张图在另一个对话里是另一条 file 记录），只能靠文件名兜底。
  function gotoPageWith(kind, path, marker, extra, maskFid, maskName) {
    if (!PAGE_DEF[kind]) return false;
    try {
      if (path) sessionStorage.setItem('cmp_ref_pending', String(path));
      sessionStorage.setItem('cmp_marker_pending', JSON.stringify({
        marker: marker || '【编辑这张图】',
        extra: extra || '',
      }));
      if (maskFid) {
        sessionStorage.setItem('cmp_mask_open', JSON.stringify({
          file_id: String(maskFid),
          name: maskName ? String(maskName) : '',
          path: path ? String(path) : '',
        }));
      }
    } catch (e) {}
    goPage(kind);
    return true;
  }

  function takePendingMarker() {
    let rec = null;
    try { rec = JSON.parse(sessionStorage.getItem('cmp_marker_pending') || 'null'); } catch (e) { rec = null; }
    return rec && rec.marker ? rec : null;
  }

  function clearPendingMarker() {
    try { sessionStorage.removeItem('cmp_marker_pending'); } catch (e) {}
  }

  // 画廊「到改图页改」跳过来时带的参数：cmp_goto=edit + cmp_ref=<图片路径>
  // 注意：OWUI 的路由会在落地后把 ?query 抹掉，所以路径要走 sessionStorage 中转一次，
  // 不能指望目标页还能从 location.search 里读到。
  function handlePageJump() {
    let qs = null;
    try { qs = new URLSearchParams(location.search); } catch (e) { qs = null; }
    const goto = qs ? qs.get('cmp_goto') || '' : '';
    const refIn = qs ? qs.get('cmp_ref') || '' : '';
    if (goto && PAGE_DEF[goto]) {
      if (refIn) {
        try { sessionStorage.setItem('cmp_ref_pending', refIn); } catch (e) {}
      }
      goPage(goto);
      return;
    }
    let pending = '';
    try { pending = sessionStorage.getItem('cmp_ref_pending') || ''; } catch (e) { pending = ''; }
    const ref = refIn || pending;
    if (!ref) return;
    const pmark = takePendingMarker();
    const marker = (pmark && pmark.marker) || '【编辑这张图】';
    const hint = (pmark && pmark.extra) || markerTemplate(marker);
    const text = marker + ref + '\n' + hint;
    // 上一次跳转留下的引用标记还躺在输入框里时先清掉，
    // 否则 pushToChatInput 是追加写，会出现两段引用叠在一起。
    const clearLeftoverMarker = () => {
      const el = findComposer();
      if (!el) return;
      const cur = readComposer(el).trim();
      if (!cur || !/^【(编辑这张图|改这张图的局部|锁脸重画|基于这张重出)】/.test(cur)) return;
      try {
        el.focus();
        if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') {
          el.value = '';
          el.dispatchEvent(new Event('input', { bubbles: true }));
          return;
        }
        const sel = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(el);
        sel.removeAllRanges();
        sel.addRange(range);
        document.execCommand('delete');
      } catch (e) { /* 清不掉就按追加走 */ }
    };
    let tries = 0;
    const timer = setInterval(() => {
      tries += 1;
      clearLeftoverMarker();
      if (pushToChatInput(text)) {
        clearInterval(timer);
        try { sessionStorage.removeItem('cmp_ref_pending'); } catch (e) {}
        setStatus('已把这张图填进输入框，补一句「怎么改」再发送');
        // ProseMirror 是受控组件，OWUI 有时会在随后的重渲染里把刚插进去的字抹掉。
        // 2.5 秒后回看一眼：没了就再补一次，还没成就复制到剪贴板兜底，别让人干瞪眼。
        setTimeout(() => {
          const el = findComposer();
          if (el && readComposer(el).trim()) return;
          if (!pushToChatInput(text)) {
            try { navigator.clipboard && navigator.clipboard.writeText(text); } catch (e) {}
            setStatus('输入框没留住这段，已复制到剪贴板：' + text.slice(0, 40) + '…');
          }
        }, 2500);
        return;
      }
      if (tries >= 24) {
        clearInterval(timer);
        try { sessionStorage.removeItem('cmp_ref_pending'); } catch (e) {}
        setStatus('没找到输入框，把这段手动贴进去：' + text);
      }
    }, 500);
  }

  // 锁图（FaceID / IP-Adapter / DWPose）依赖的 SDXL 外挂模型已随 SDXL 一并清掉，
  // 按盘上实况决定那颗「锁图」按钮露不露；同时把结论给画廊，让它把「按这张重画（锁脸）」也收起来。
  function probeLockReady() {
    fetch(`${API}/api/lock-ready`, { cache: 'no-store' })
      .then((r) => r.json())
      .then((j) => {
        const ok = !!(j && j.ready);
        window.__cmpLockReady = ok;
        document.documentElement.classList.toggle('cmp-no-lock', !ok);
      })
      .catch(() => { /* 探测失败就按能用处理，别顺手藏功能 */ });
  }

  function start() {
    // 先把给画廊用的三个入口挂上：mount/handlePageJump 里万一抛错，
    // 右栏菜单的身份分流也不至于整块失效。
    window.__cmpPageKind = currentPageKind;
    window.__cmpPageForAction = pageForAction;
    window.__cmpGotoWith = gotoPageWith;
    try { probeLockReady(); } catch (e) { console.error('[cmp] lockProbe', e); }
    try { patchNetwork(); } catch (e) { console.error('[cmp] patchNetwork', e); }
    try { mount(); } catch (e) { console.error('[cmp] mount', e); }
    try { handlePageJump(); } catch (e) { console.error('[cmp] pageJump', e); }
    setInterval(mount, 1200);
    // #184：用户切助手身份（生图↔改图）后，底模池和已选底模要跟着换。
    // 身份藏在输入栏那颗「已选择：…」按钮里，React 会换节点，所以定时现读。
    let lastFam = identityFamily();
    setInterval(() => {
      // 底模目录还没拉过（没打开过面板）就先拉一次，否则下面拿不到可选池，换不动底模。
      if (!(catalog.bases || []).length) fetchModels();
      const fam = identityFamily();
      const kind = fam === 'anima' ? 'draw' : fam === 'krea2draw' ? 'kdraw' : fam === 'krea2' ? 'edit' : '';
      // 双页面：先把这一页上次存的底模/LoRA/参数整套换上，再谈对齐底模。
      const adopted = adoptPageState(kind);
      const changed = fam !== lastFam;
      lastFam = fam;
      const picked = alignBaseToIdentity();
      if (!changed && !picked && !adopted) return;
      try {
        renderCatalog();
        updateButton();
        updateScale();
        updateRealism();
      } catch (e) { /* 面板还没挂上 */ }
      if (picked) {
        setStatus(`已按当前助手身份把底模切成「${shortName(picked)}」（${fam === 'krea2' ? '改图只能出 Krea2' : fam === 'anima' ? '生图只能出 Anima' : '不限'}）`);
      }
    }, 1500);
    const mo = new MutationObserver(() => mount());
    mo.observe(document.documentElement, { childList: true, subtree: true });
    window.addEventListener('resize', () => {
      if (popOpen) positionPop();
      if (scaleOpen) positionScalePop();
      if (lockOpen) positionLockPop();
    });
    window.addEventListener('scroll', () => {
      if (popOpen) positionPop();
      if (scaleOpen) positionScalePop();
      if (lockOpen) positionLockPop();
    }, true);
    updateButton();
    updateScale();
    updateLock();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }

})();

/* ==========================================================================
 * 侧边栏对话多选删除（v111）
 * 只调用 Open WebUI 原生 DELETE /api/v1/chats/{id} 删除对话数据库记录；
 * 不调用画廊 /api/delete，不删除 uploads、ComfyUI 输出或画廊图片。
 * ========================================================================== */
(function () {
  if (window.__cmpChatBatchLoaded) return;
  window.__cmpChatBatchLoaded = true;

  const selected = new Set();
  let enabled = false;
  let busy = false;
  let allChats = [];
  let allLoading = false;
  let allLoadedAt = 0;
  let foldersCache = [];
  let foldersLoadedAt = 0;
  let busyAction = '';
  let scheduled = false;

  const CHAT_ID_RE = /\/c\/([0-9a-fA-F-]{36})(?:[?#]|$)/;

  function token() {
    try { return localStorage.getItem('token') || ''; } catch (e) { return ''; }
  }

  function currentChatId() {
    const m = location.pathname.match(CHAT_ID_RE);
    return m ? m[1] : null;
  }

  function chatIdFromRow(row) {
    if (!row) return '';
    const a = row.querySelector('a[href*="/c/"]');
    const href = a ? (a.getAttribute('href') || '') : '';
    const m = href.match(CHAT_ID_RE);
    return m ? m[1] : '';
  }

  function chatTitleFromRow(row) {
    const a = row.querySelector('a[href*="/c/"]');
    return (a?.getAttribute('aria-label') || a?.textContent || '').trim() || '未命名对话';
  }

  function chatRows() {
    return Array.from(document.querySelectorAll('#sidebar-chat-item'))
      .filter(row => !!chatIdFromRow(row));
  }

  function chatsSection() {
    return document.querySelector('[data-section-id="chats"]') ||
      document.querySelector('#sidebar-chats-content')?.closest('[data-section-id]') ||
      null;
  }

  function ensureEntry(section) {
    const handle = section.querySelector('[data-section-handle]');
    if (!handle) return null;
    const host = handle.querySelector('.contents') || handle;
    let btn = host.querySelector(':scope > .cmp-cb-entry');
    if (!btn) {
      btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cmp-cb-entry';
      btn.title = '多选对话，批量移动到分组或删除；图片文件保留';
      btn.textContent = '多选';
      btn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        setEnabled(!enabled);
      });
      host.appendChild(btn);
    }
    btn.textContent = enabled ? '完成' : '多选';
    btn.classList.toggle('is-active', enabled);
    return btn;
  }

  function ensureBar(section) {
    let bar = section.querySelector(':scope .cmp-cb-bar');
    if (!bar) {
      bar = document.createElement('div');
      bar.className = 'cmp-cb-bar';
      bar.innerHTML = `
        <label class="cmp-cb-all" title="选择当前侧边栏已加载显示的对话">
          <input type="checkbox" class="cmp-cb-visible-check" />
          <span>可见</span>
        </label>
        <button type="button" class="cmp-cb-all-api" title="读取对话列表并选择全部未归档对话">全部</button>
        <span class="cmp-cb-count">已选 0</span>
        <span class="cmp-cb-spacer"></span>
        <button type="button" class="cmp-cb-move" disabled>移动</button>
        <button type="button" class="cmp-cb-delete" disabled>删除</button>
        <button type="button" class="cmp-cb-cancel">取消</button>
      `;
      const content = section.querySelector('#sidebar-chats-content');
      if (content) content.prepend(bar);
      else {
        const handle = section.querySelector('[data-section-handle]');
        const headerRow = handle?.closest('.flex.items-start.justify-between') || handle;
        if (headerRow?.parentElement) headerRow.parentElement.insertBefore(bar, headerRow.nextSibling);
        else section.prepend(bar);
      }

      bar.querySelector('.cmp-cb-visible-check').addEventListener('click', (e) => {
        e.stopPropagation();
        const ids = chatRows().map(chatIdFromRow).filter(Boolean);
        const allPicked = ids.length > 0 && ids.every(id => selected.has(id));
        if (allPicked) ids.forEach(id => selected.delete(id));
        else ids.forEach(id => selected.add(id));
        render();
      });
      bar.querySelector('.cmp-cb-all-api').addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        selectAllFromApi();
      });
      bar.querySelector('.cmp-cb-move').addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        confirmMove();
      });
      bar.querySelector('.cmp-cb-delete').addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        confirmDelete();
      });
      bar.querySelector('.cmp-cb-cancel').addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        setEnabled(false);
      });
    }
    return bar;
  }

  function ensureRowCheck(row) {
    let box = row.querySelector(':scope > .cmp-cb-check');
    if (!box) {
      box = document.createElement('input');
      box.type = 'checkbox';
      box.className = 'cmp-cb-check';
      box.tabIndex = -1;
      box.setAttribute('aria-label', '选择对话');
      row.insertBefore(box, row.firstElementChild);
    }
    return box;
  }

  function render() {
    document.documentElement.classList.toggle('cmp-cb-mode', enabled);
    const section = chatsSection();
    if (!section) return;

    const entry = ensureEntry(section);
    const bar = ensureBar(section);
    if (entry) entry.style.display = '';
    if (bar) {
      bar.classList.toggle('is-on', enabled);
      bar.setAttribute('aria-hidden', enabled ? 'false' : 'true');
      const countEl = bar.querySelector('.cmp-cb-count');
      const delBtn = bar.querySelector('.cmp-cb-delete');
      const moveBtn = bar.querySelector('.cmp-cb-move');
      const allBtn = bar.querySelector('.cmp-cb-all-api');
      const visibleCheck = bar.querySelector('.cmp-cb-visible-check');
      if (countEl) {
        countEl.textContent = busy
          ? (busyAction === 'move' ? '移动中…' : '删除中…')
          : `已选 ${selected.size}`;
      }
      if (moveBtn) {
        moveBtn.disabled = !enabled || busy || selected.size === 0;
        moveBtn.textContent = busy && busyAction === 'move'
          ? '移动中…'
          : (selected.size ? `移动 ${selected.size}` : '移动');
      }
      if (delBtn) {
        delBtn.disabled = !enabled || busy || selected.size === 0;
        delBtn.textContent = busy && busyAction === 'delete'
          ? '删除中…'
          : (selected.size ? `删除 ${selected.size}` : '删除');
      }
      if (allBtn) {
        allBtn.disabled = busy || allLoading;
        if (allLoading) allBtn.textContent = '读取中';
        else if (allChats.length && selected.size >= allChats.length) allBtn.textContent = '清空全部';
        else allBtn.textContent = allChats.length ? `全部 ${allChats.length}` : '全部';
      }

      const visibleIds = chatRows().map(chatIdFromRow).filter(Boolean);
      if (visibleCheck) {
        const picked = visibleIds.filter(id => selected.has(id)).length;
        visibleCheck.checked = visibleIds.length > 0 && picked === visibleIds.length;
        visibleCheck.indeterminate = picked > 0 && picked < visibleIds.length;
        visibleCheck.disabled = busy;
      }
    }

    chatRows().forEach(row => {
      const id = chatIdFromRow(row);
      const box = ensureRowCheck(row);
      const on = selected.has(id);
      box.checked = on;
      box.disabled = busy;
      row.classList.toggle('cmp-cb-selected', on);
      row.classList.toggle('cmp-cb-busy', busy);
    });
  }

  function scheduleRender() {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => {
      scheduled = false;
      try { render(); } catch (e) {}
    });
  }

  function setEnabled(on) {
    if (busy) return;
    enabled = !!on;
    if (!enabled) selected.clear();
    render();
    if (enabled) loadAllChats(true);
  }

  async function loadAllChats(force) {
    if (allLoading || (!force && allLoadedAt && Date.now() - allLoadedAt < 60000)) return allChats;
    const auth = token();
    if (!auth) return [];
    allLoading = true;
    scheduleRender();
    try {
      // 不传 page：后端返回全量；显式包含文件夹内和置顶对话，只排除归档。
      const qs = '?include_folders=true&include_pinned=true&status=active';
      const r = await fetch('/api/v1/chats/' + qs, {
        method: 'GET',
        headers: { 'Authorization': `Bearer ${auth}`, 'Accept': 'application/json' },
        cache: 'no-store'
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const data = await r.json();
      allChats = Array.isArray(data) ? data : (Array.isArray(data?.items) ? data.items : []);
      allLoadedAt = Date.now();
    } catch (e) {
      allChats = [];
    } finally {
      allLoading = false;
      scheduleRender();
    }
    return allChats;
  }

  async function selectAllFromApi() {
    if (busy) return;
    if (allChats.length && selected.size >= allChats.length) {
      selected.clear();
      render();
      return;
    }
    const list = await loadAllChats(false);
    if (list.length) {
      list.forEach(c => { if (c?.id) selected.add(c.id); });
    } else {
      chatRows().map(chatIdFromRow).filter(Boolean).forEach(id => selected.add(id));
    }
    render();
  }

  function closeModal(modal) {
    if (modal?.parentNode) modal.parentNode.removeChild(modal);
  }

  function openModal({ title, body, confirmText, cancelText, danger = true, onConfirm }) {
    const old = document.getElementById('cmp-cb-modal');
    if (old) old.remove();

    const modal = document.createElement('div');
    modal.id = 'cmp-cb-modal';
    modal.className = 'cmp-cb-modal-mask';
    modal.innerHTML = `
      <div class="cmp-cb-modal" role="dialog" aria-modal="true">
        <div class="cmp-cb-modal-title"></div>
        <div class="cmp-cb-modal-body"></div>
        <div class="cmp-cb-modal-actions">
          <button type="button" class="cmp-cb-modal-cancel"></button>
          <button type="button" class="cmp-cb-modal-ok ${danger ? 'danger' : ''}"></button>
        </div>
      </div>
    `;
    modal.querySelector('.cmp-cb-modal-title').textContent = title;
    modal.querySelector('.cmp-cb-modal-body').textContent = body;
    const cancelBtn = modal.querySelector('.cmp-cb-modal-cancel');
    const okBtn = modal.querySelector('.cmp-cb-modal-ok');
    cancelBtn.textContent = cancelText || '取消';
    okBtn.textContent = confirmText || '确定';

    cancelBtn.addEventListener('click', () => closeModal(modal));
    modal.addEventListener('click', (e) => { if (e.target === modal) closeModal(modal); });
    okBtn.addEventListener('click', async () => {
      if (okBtn.disabled) return;
      try {
        const ret = onConfirm?.({ modal, okBtn, cancelBtn });
        if (ret && typeof ret.then === 'function') await ret;
        else closeModal(modal);
      } catch (e) {
        okBtn.disabled = false;
        okBtn.textContent = confirmText || '确定';
      }
    });
    document.body.appendChild(modal);
    okBtn.focus();
    return modal;
  }

  function confirmDelete() {
    const ids = Array.from(selected);
    if (!ids.length || busy) return;
    const current = currentChatId();
    const includesCurrent = current && ids.includes(current);

    openModal({
      title: `删除选定的 ${ids.length} 个对话？`,
      body: `只会删除 Open WebUI 中的对话记录和消息，不会删除 data/uploads、ComfyUI 输出目录或画廊里的图片文件。${includesCurrent ? '\n\n其中包含当前打开的对话，删除后会返回新对话页。' : ''}\n\n此操作不可恢复。`,
      confirmText: `删除 ${ids.length} 个对话`,
      cancelText: '保留',
      onConfirm: async ({ modal, okBtn, cancelBtn }) => {
        okBtn.disabled = true;
        cancelBtn.disabled = true;
        okBtn.textContent = '删除中 0/' + ids.length;
        busy = true;
        busyAction = 'delete';
        render();

        let okCount = 0;
        const failed = [];
        const auth = token();

        for (let i = 0; i < ids.length; i++) {
          const id = ids[i];
          okBtn.textContent = `删除中 ${i + 1}/${ids.length}`;
          try {
            const r = await fetch(`/api/v1/chats/${encodeURIComponent(id)}`, {
              method: 'DELETE',
              headers: {
                'Authorization': `Bearer ${auth}`,
                'Accept': 'application/json'
              },
              cache: 'no-store'
            });
            if (r.ok) {
              okCount++;
              selected.delete(id);
            } else {
              failed.push({ id, status: r.status });
            }
          } catch (e) {
            failed.push({ id, error: String(e && e.message || e) });
          }
        }

        busy = false;
        busyAction = '';
        render();

        if (!failed.length) {
          closeModal(modal);
          selected.clear();
          enabled = false;
          render();
          if (includesCurrent) {
            location.href = '/?cmp_batch_deleted=1';
          } else {
            location.reload();
          }
          return;
        }

        cancelBtn.disabled = false;
        okBtn.disabled = false;
        okBtn.textContent = '重试失败项';
        const body = modal.querySelector('.cmp-cb-modal-body');
        if (body) {
          body.textContent = `成功删除 ${okCount} 个，失败 ${failed.length} 个。失败项仍保持选中，可重试；也可取消后刷新页面再处理。不会删除任何图片文件。`;
        }
        okBtn.onclick = null;
        okBtn.addEventListener('click', () => {
          ids.splice(0, ids.length, ...failed.map(x => x.id));
          failed.length = 0;
          confirmDelete();
        }, { once: true });
      }
    });
  }

  async function loadFolders(force) {
    const auth = token();
    if (!auth) throw new Error('未登录');
    if (!force && foldersLoadedAt && Date.now() - foldersLoadedAt < 60000) return foldersCache;

    const r = await fetch('/api/v1/folders/', {
      method: 'GET',
      headers: { 'Authorization': `Bearer ${auth}`, 'Accept': 'application/json' },
      cache: 'no-store'
    });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const data = await r.json();
    foldersCache = Array.isArray(data) ? data : [];
    foldersLoadedAt = Date.now();
    return foldersCache;
  }

  function folderDepthList(folders) {
    const byParent = new Map();
    folders.forEach((folder) => {
      const key = folder.parent_id || null;
      if (!byParent.has(key)) byParent.set(key, []);
      byParent.get(key).push(folder);
    });

    const result = [];
    const seen = new Set();
    const collator = new Intl.Collator('zh-Hans-CN', { numeric: true, sensitivity: 'base' });

    function walk(parentId, depth) {
      const children = (byParent.get(parentId) || [])
        .slice()
        .sort((a, b) => collator.compare(String(a.name || ''), String(b.name || '')));
      children.forEach((folder) => {
        if (seen.has(folder.id)) return;
        seen.add(folder.id);
        result.push({ folder, depth });
        walk(folder.id, depth + 1);
      });
    }

    walk(null, 0);
    folders.forEach((folder) => {
      if (!seen.has(folder.id)) {
        seen.add(folder.id);
        result.push({ folder, depth: 0 });
      }
    });
    return result;
  }

  function openMoveDialog(ids, folders) {
    const old = document.getElementById('cmp-cb-modal');
    if (old) old.remove();

    const modal = document.createElement('div');
    modal.id = 'cmp-cb-modal';
    modal.className = 'cmp-cb-modal-mask';
    modal.innerHTML = `
      <div class="cmp-cb-modal cmp-cb-move-modal" role="dialog" aria-modal="true">
        <div class="cmp-cb-modal-title"></div>
        <div class="cmp-cb-modal-body">
          <div class="cmp-cb-move-desc"></div>
          <label class="cmp-cb-field">
            <span>目标分组文件夹</span>
            <select class="cmp-cb-folder-select"></select>
            <span class="cmp-cb-hint"></span>
          </label>
        </div>
        <div class="cmp-cb-modal-actions">
          <button type="button" class="cmp-cb-modal-cancel"></button>
          <button type="button" class="cmp-cb-modal-ok"></button>
        </div>
      </div>
    `;

    const titleEl = modal.querySelector('.cmp-cb-modal-title');
    const descEl = modal.querySelector('.cmp-cb-move-desc');
    const hintEl = modal.querySelector('.cmp-cb-hint');
    const selectEl = modal.querySelector('.cmp-cb-folder-select');
    const cancelBtn = modal.querySelector('.cmp-cb-modal-cancel');
    const okBtn = modal.querySelector('.cmp-cb-modal-ok');

    titleEl.textContent = `移动选定的 ${ids.length} 个对话`;
    descEl.textContent = '只修改对话所属分组，不会删除对话、图片或生成文件。';
    cancelBtn.textContent = '取消';
    okBtn.textContent = `移动 ${ids.length} 个`;

    const rootOption = document.createElement('option');
    rootOption.value = '';
    rootOption.textContent = '对话列表（移出文件夹）';
    selectEl.appendChild(rootOption);

    folderDepthList(folders).forEach(({ folder, depth }) => {
      const option = document.createElement('option');
      option.value = folder.id;
      option.textContent = `${'\u00A0\u00A0'.repeat(depth)}${depth ? '└ ' : ''}${folder.name || '未命名文件夹'}`;
      selectEl.appendChild(option);
    });

    hintEl.textContent = folders.length
      ? '包含分组下的子文件夹；移动后侧边栏会刷新。'
      : '当前还没有分组文件夹。可先取消，在左侧“分组”旁点“+”新建；也可以把对话移出文件夹。';

    function close() {
      if (modal.parentNode) modal.parentNode.removeChild(modal);
    }

    cancelBtn.addEventListener('click', () => {
      if (!busy) close();
    });
    modal.addEventListener('click', (e) => {
      if (e.target === modal && !busy) close();
    });

    okBtn.addEventListener('click', async () => {
      if (busy || okBtn.disabled) return;
      const folderId = selectEl.value || null;
      const attemptIds = ids.slice();
      const auth = token();

      okBtn.disabled = true;
      cancelBtn.disabled = true;
      selectEl.disabled = true;
      busy = true;
      busyAction = 'move';
      render();

      let okCount = 0;
      const failed = [];

      for (let i = 0; i < attemptIds.length; i++) {
        const id = attemptIds[i];
        okBtn.textContent = `移动中 ${i + 1}/${attemptIds.length}`;
        try {
          const r = await fetch(`/api/v1/chats/${encodeURIComponent(id)}/folder`, {
            method: 'POST',
            headers: {
              'Authorization': `Bearer ${auth}`,
              'Content-Type': 'application/json',
              'Accept': 'application/json'
            },
            body: JSON.stringify({ folder_id: folderId }),
            cache: 'no-store'
          });
          if (r.ok) {
            okCount++;
            selected.delete(id);
          } else {
            failed.push({ id, status: r.status });
          }
        } catch (e) {
          failed.push({ id, error: String(e && e.message || e) });
        }
      }

      busy = false;
      busyAction = '';
      render();

      if (!failed.length) {
        close();
        selected.clear();
        enabled = false;
        render();
        location.reload();
        return;
      }

      ids.splice(0, ids.length, ...failed.map(x => x.id));
      descEl.textContent = `成功移动 ${okCount} 个，失败 ${failed.length} 个。失败项仍保持选中，可重试；也可取消后刷新页面再处理。不会删除任何图片文件。`;
      hintEl.textContent = `目标：${selectEl.options[selectEl.selectedIndex]?.textContent || ''}`;
      okBtn.disabled = false;
      cancelBtn.disabled = false;
      selectEl.disabled = false;
      okBtn.textContent = '重试失败项';
    });

    document.body.appendChild(modal);
    selectEl.focus();
  }

  async function confirmMove() {
    if (busy) return;
    const ids = Array.from(selected);
    if (!ids.length) return;

    try {
      const folders = await loadFolders(true);
      openMoveDialog(ids, folders);
    } catch (e) {
      openModal({
        title: '无法读取分组文件夹',
        body: '请确认 Open WebUI 服务正常且登录未过期，然后重试。移动操作不会删除图片。',
        confirmText: '重试',
        cancelText: '取消',
        danger: false,
        onConfirm: () => confirmMove()
      });
    }
  }

  // 多选模式下拦截对话行的原生跳转/菜单，改为勾选；批量条和弹窗内部不拦截。
  window.addEventListener('click', (e) => {
    if (!enabled || busy) return;
    if (e.target.closest('.cmp-cb-bar, .cmp-cb-entry, .cmp-cb-modal-mask')) return;
    const row = e.target.closest('#sidebar-chat-item');
    if (!row) return;
    const id = chatIdFromRow(row);
    if (!id) return;
    e.preventDefault();
    e.stopPropagation();
    if (selected.has(id)) selected.delete(id);
    else selected.add(id);
    render();
  }, true);

  // 防止多选模式下键盘 Enter 仍打开对话。
  window.addEventListener('keydown', (e) => {
    if (!enabled || busy) return;
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const row = document.activeElement?.closest?.('#sidebar-chat-item');
    if (!row) return;
    e.preventDefault();
    e.stopPropagation();
    const id = chatIdFromRow(row);
    if (!id) return;
    if (selected.has(id)) selected.delete(id);
    else selected.add(id);
    render();
  }, true);

  function mount() {
    if (!document.body) return;
    const section = chatsSection();
    if (!section) return;
    ensureEntry(section);
    ensureBar(section);
    render();
  }

  let moTimer = 0;
  const mo = new MutationObserver(() => {
    if (moTimer) return;
    moTimer = setTimeout(() => {
      moTimer = 0;
      try { mount(); } catch (e) {}
    }, 120);
  });

  function start() {
    mount();
    setInterval(mount, 1500);
    mo.observe(document.documentElement, { childList: true, subtree: true });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})();
