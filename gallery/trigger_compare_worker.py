# -*- coding: utf-8 -*-
"""触发词对比图 · 后台串行生成 worker。

由 gallery/server.py 用 Open WebUI 的 Python 拉起，也可以单独命令行跑：
    python trigger_compare_worker.py --job <任务目录>

任务目录里必须有 request.json：
{
  "lora_name": "xxx.safetensors",
  "prompt": "画面描述",
  "weight": 0.9,
  "width": 1152, "height": 832,
  "hires_scale": 1.0,
  "panel": { ...面板选择器原始 payload... },
  "variants": [ {"word": "@Niji9il"}, {"word": "", "none": true} ]
}

全程只挂目标 LoRA 并轮换它的触发词（含“不注入”对照组），种子 / 分辨率 / 放大 /
档位全部锁同一份；外部面板里的其它 LoRA 不参与。进度写 progress.json，取消靠 cancel.flag，
正在采样中的任务由 server 直接 POST ComfyUI /interrupt 打断。
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import io
import json
import os
import random
import re
import shutil
import sys
import time
import traceback
import urllib.request
from datetime import datetime
from urllib.parse import quote, urlsplit, urlunsplit, parse_qsl, urlencode

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
COMFY_FLOW = os.path.join(ROOT, "tools", "comfy_flow.py")
COMFY_URL = "http://127.0.0.1:8188"
LLM_URL = os.environ.get(
    "TRIGGER_COMPARE_LLM_URL", "http://127.0.0.1:8080/v1/chat/completions"
)
LLM_MODEL = os.environ.get("TRIGGER_COMPARE_LLM_MODEL", "qwen4-35b")

# 导入 comfy_flow 需要的运行环境（与出图工具保持一致）
# DATA_DIR 走 config/paths.json 的 openwebui_data，不再写死盘符
_TOOLS_DIR = os.path.join(ROOT, "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
try:
    import cmp_paths as _cmp_paths
except Exception:
    _cmp_paths = None
os.environ.setdefault(
    "DATA_DIR",
    (_cmp_paths.get("openwebui_data") if _cmp_paths else "")
    or os.path.join(os.path.dirname(ROOT), "open-webui", "data"),
)
os.environ.setdefault("WEBUI_SECRET_KEY", "local-test-key-0123456789")

FONT_REG = r"C:\Windows\Fonts\msyh.ttc"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"


# --------------------------------------------------------------- 基础工具

def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _safe_name(text: str, idx: int) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "_", str(text or "").strip())
    s = s.strip("_.")[:40]
    if not s:
        s = "none"
    return f"{idx:02d}_{s}.png"


def write_progress(job_dir: str, **kw) -> None:
    path = os.path.join(job_dir, "progress.json")
    data = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
    data.update(kw)
    data["updated_at"] = _now_iso()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_cf():
    spec = importlib.util.spec_from_file_location("comfy_flow_cmp", COMFY_FLOW)
    cf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cf)
    return cf


class _Req:
    """伪装成 FastAPI Request，只提供 comfy_flow 取面板请求头用的 .headers。"""

    def __init__(self, panel: dict):
        raw = quote(json.dumps(panel, ensure_ascii=False))
        self.headers = {"x-comfy-panel-selection": raw}


def _lora_key(name: str) -> str:
    return os.path.splitext(os.path.basename(str(name or "")))[0].lower()


def interrupt_comfy() -> None:
    """取消时尽力打断当前采样 / 清空排队（失败不影响主流程）。"""
    for path, payload in (("/interrupt", {}), ("/queue", {"clear": True})):
        try:
            req = urllib.request.Request(
                COMFY_URL + path,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=8).read()
        except Exception:
            pass


# --------------------------------------------------------------- 提示词规划

_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def _has_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(str(text or "")))


def _clean_llm_prompt(text: str) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    # 去掉模型偶尔包裹的代码块和“Prompt:”前缀。
    s = re.sub(r"^```(?:text|prompt)?\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*```$", "", s)
    s = re.split(
        r"\n\s*(?:negative prompt|负面提示词|负向提示词|反向提示词)\s*[:：]",
        s, flags=re.IGNORECASE,
    )[0]
    s = re.sub(
        r"^\s*(?:positive prompt|prompt|提示词|出图提示词|英文提示词)\s*[:：]\s*",
        "", s, flags=re.IGNORECASE,
    )
    # 触发词由每个对比变体单独注入；转换层不能提前写死某个 @ 词，否则变量不唯一。
    s = re.sub(r"@[A-Za-z0-9_.\-]+", " ", s)
    s = s.replace("\r", " ").replace("\n", " ")
    s = re.sub(r"\s*,\s*(?:,+\s*)+", ", ", s)
    s = re.sub(r"\s{2,}", " ", s)
    s = re.sub(r"\s+([,.;:])", r"\1", s)
    s = re.sub(r"[,;]{2,}", ",", s)
    return s.strip(" \t\r\n,;")


def _write_request(job_dir: str, req_data: dict) -> None:
    path = os.path.join(job_dir, "request.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(req_data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def prepare_compare_prompt(job_dir: str, req_data: dict) -> str:
    """整个对比任务只做一次白话→模型提示词转换，所有触发词变体共用。

    中文描述若本地文字模型不可用，必须明确失败；不能再把中文原句直接送进 DiT。
    已经是英文/标签的输入在模型不可用时可原样透传。
    """
    raw = str(req_data.get("raw_prompt") or req_data.get("prompt") or "").strip()
    if not raw:
        raise RuntimeError("缺少对比画面描述。")

    if req_data.get("prompt_optimized") and str(req_data.get("prompt") or "").strip():
        return str(req_data["prompt"]).strip()

    write_progress(job_dir, current="本地模型正在转换画面描述…")
    system_prompt = (
        "You convert the user's image description into one English prompt for an "
        "anime diffusion model. Output only the prompt itself.\n"
        "Rules:\n"
        "1. Faithfully preserve the number of subjects, gender, composition, "
        "pose, clothing, props, action, scene, time, lighting and camera framing. "
        "Do not change the topic or add a new main subject, person count, text or prop.\n"
        "2. Use comma-separated English tags in this order: subject count and framing, "
        "character features, clothing and accessories, action and props, scene, "
        "time and light, camera and atmosphere. 25-40 tags are enough; concise natural "
        "English phrases are also acceptable for DiT models.\n"
        "3. Do not write quality tags, negative prompts, sampler settings, dimensions, "
        "LoRA filenames, or LoRA trigger tokens such as @word. Quality, render level, "
        "face level, character stabilization and trigger injection are handled later.\n"
        "4. Preserve explicitly requested medium/style words such as oil painting, "
        "watercolor or a painter name, but do not select a LoRA.\n"
        "5. Do not output Chinese, explanations, markdown, quotes or labels."
    )
    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": raw},
        ],
        "temperature": 0.1,
        "top_p": 0.9,
        "max_tokens": 600,
        "stream": False,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        LLM_URL, data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=240) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
        content = ((body.get("choices") or [{}])[0].get("message") or {}).get("content")
        optimized = _clean_llm_prompt(content)
        if not optimized:
            raise RuntimeError("本地模型返回为空。")
        if _has_cjk(raw) and _has_cjk(optimized):
            raise RuntimeError("本地模型没有把中文描述转换成英文提示词。")
    except Exception as e:
        if _has_cjk(raw):
            req_data["raw_prompt"] = raw
            req_data["prompt_optimized"] = False
            req_data["prompt_optimizer"] = {
                "status": "error",
                "model": LLM_MODEL,
                "url": LLM_URL,
                "error": str(e)[:800],
                "at": _now_iso(),
            }
            _write_request(job_dir, req_data)
            raise RuntimeError(
                "白话提示词转换失败，已停止生成（避免把中文原句直接送入绘图模型）。"
                f"请确认本地文字模型 {LLM_URL} 可用后重试。原因：{str(e)[:300]}"
            ) from e

        # 英文标签/英文描述本身可被绘图链路理解；文字模型临时不可用时不阻断老用法。
        optimized = raw
        req_data["prompt_optimizer"] = {
            "status": "skipped",
            "reason": "llm_unavailable_non_cjk",
            "model": LLM_MODEL,
            "error": str(e)[:800],
            "at": _now_iso(),
        }
    else:
        req_data["prompt_optimizer"] = {
            "status": "ok",
            "model": LLM_MODEL,
            "url": LLM_URL,
            "at": _now_iso(),
        }

    req_data["raw_prompt"] = raw
    req_data["prompt"] = optimized
    req_data["prompt_optimized"] = True
    _write_request(job_dir, req_data)
    return optimized


# --------------------------------------------------------------- 单张生成

async def gen_one(cf, assets, base_panel: dict, req_data: dict, variant: dict,
                  seed: int, prefix: str):
    """按某个触发词变体跑一张，返回 (图片字节, 实际提示词, 采样信息)。"""
    panel = json.loads(json.dumps(base_panel))  # 深拷贝，互不污染
    target_key = _lora_key(req_data["lora_name"])
    weight = float(req_data.get("weight") if req_data.get("weight") not in (None, "") else 0.9)

    hit_item = None
    for item in panel.get("loras") or []:
        if isinstance(item, dict) and _lora_key(item.get("name")) == target_key:
            hit_item = item
            break
    if hit_item is None:
        raise RuntimeError("面板 LoRA 列表里找不到这张卡，请确认它处于启用状态后再试。")

    hit_item["weight"] = weight
    word = str(variant.get("word") or "").strip()
    if variant.get("none") or not word:
        hit_item.pop("trigger", None)
    else:
        hit_item["trigger"] = word

    # 对比只保留当前 LoRA：即使 request.panel 来自外部主面板且开着其它 LoRA，也不允许进入工作流。
    panel["lora_mode"] = "manual"
    panel["manual_pins"] = []
    panel["loras"] = [hit_item]

    prompt_text = str(req_data.get("prompt") or "").strip()
    width = int(req_data.get("width") or 0)
    height = int(req_data.get("height") or 0)
    # 触发词对比图固定原始分辨率，不做任何放大（面板倍率/放大方式不参与对比）。
    rate = 1.0

    checkpoint, loras_text, panel2 = cf._apply_panel_defaults(
        "", "", _Req(panel), persist_panel_cache=False
    )

    if str(loras_text or "").strip().lower() in cf._LORA_NONE_TOKENS:
        lora_req = []
    else:
        lora_req = cf._parse_loras(loras_text)

    family = cf._family_of(checkpoint, [n for n, _ in lora_req])
    if family not in ("anima", "moss"):
        raise RuntimeError("触发词对比目前只支持 Anima / MOSS（DiT 链路）底模，SDXL 系暂不支持。")

    dit_loras, unknown = [], []
    for name, w in lora_req:
        resolved = cf._pick_lora(name, assets, family)
        if not resolved:
            unknown.append(name)
            continue
        if w is None or w < 0:
            w = cf._lora_default_weight(resolved, family)
        dit_loras.append((resolved, float(w)))
    if unknown:
        raise RuntimeError("这几个 LoRA 找不到：" + "、".join(unknown))

    stack = cf._resolve_dit_stack(assets, family, checkpoint)

    # 与 draw() DiT 分支完全一致的档位 / 五官 / 人物计划，保证对比图就是面板真实出图效果。
    use_steps = int(stack["steps"])
    use_cfg = float(stack["cfg"])
    use_sampler = stack["sampler"]
    use_scheduler = stack["scheduler"]

    align = cf._size_alignment(family)
    width = cf._snap_size(width, align, min_v=512)
    height = cf._snap_size(height, align, min_v=512)

    names = [n for n, _ in dit_loras]
    style_plan = cf._render_level_plan(panel2, family, checkpoint, names, prompt_text)
    face_plan = cf._face_level_plan(panel2, family, checkpoint, names)
    char_plan = cf._character_plan(
        panel2, family, checkpoint, names, prompt_text,
        face_plan["level"], rate, style_plan["level"],
    )
    styled_prompt = style_plan["prompt"]
    style_pos = style_plan["pos"]
    if face_plan.get("strip_render_face"):
        style_pos = cf._strip_tokens(style_pos, cf._RENDER_FACE_TOKENS)
    combined_pos = ", ".join(
        x for x in (style_pos, face_plan.get("pos"), char_plan.get("pos")) if str(x or "").strip()
    )
    positive = cf._dit_prompt(
        family,
        styled_prompt,
        dit_loras,
        "",
        style_tags=combined_pos,
        medium_boost=style_plan["medium_boost"],
        panel=panel2,
    )
    negative = cf._dit_negative(
        family, "",
        cf._merge_extra_neg(style_plan.get("neg"), face_plan.get("neg"), char_plan.get("neg")),
    )

    # 精确判断这个触发词最终有没有被额外注入：用同一套参数但拿掉目标词再拼一次，
    # 纯字符串计算、不耗显卡。若两次完全相同，说明它被质量词/用户词去重掉了。
    trigger_added = None
    if word:
        trig_map = panel2.setdefault("_lora_triggers", {})
        saved_word = trig_map.pop(target_key, None)
        try:
            pos_without = cf._dit_prompt(
                family, styled_prompt, dit_loras, "",
                style_tags=combined_pos,
                medium_boost=style_plan["medium_boost"],
                panel=panel2,
            )
            trigger_added = positive != pos_without
        finally:
            if saved_word is not None:
                trig_map[target_key] = saved_word

    wf = cf._build_dit(
        stack=stack,
        prompt=positive,
        negative=negative,
        loras=dit_loras,
        width=width,
        height=height,
        steps=max(1, min(150, use_steps)),
        cfg=max(0.1, min(30.0, use_cfg)),
        sampler=use_sampler,
        scheduler=use_scheduler,
        seed=seed,
        batch=1,
        prefix=prefix,
        hires_scale=1.0,
        hires_denoise=0.45,
        hires_steps=0,
        hires_method="bislerp",
    )

    res = await cf._submit_and_wait(wf, timeout=900, kind="image")
    if "error" in res:
        raise RuntimeError(str(res["error"])[:800])
    images = res.get("images") or []
    if not images:
        raise RuntimeError("ComfyUI 没有返回图片。")
    img = images[0]
    url = img.get("url") or ""
    if not url:
        q = urlencode({"filename": img.get("name", ""), "subfolder": "", "type": "output"})
        url = f"{COMFY_URL}/view?{q}"
    else:
        # ComfyUI 拼出来的 /view 地址可能直接带中文文件名，urllib 按 ascii 编码请求行会报错；
        # 把 query 里的参数重新百分号编码，已编码的部分保持不变。
        try:
            parts = urlsplit(url)
            url = urlunsplit((
                parts.scheme, parts.netloc, parts.path,
                urlencode(parse_qsl(parts.query, keep_blank_values=True)),
                parts.fragment,
            ))
        except Exception:
            url = quote(url, safe=":/?&=%+")
    with urllib.request.urlopen(url, timeout=180) as r:
        data = r.read()

    info = {
        "prompt": positive,
        "negative": negative,
        "seed": seed,
        "steps": use_steps,
        "cfg": use_cfg,
        "sampler": use_sampler,
        "scheduler": use_scheduler,
        "width": width,
        "height": height,
        "hires_scale": rate,
        "seconds": res.get("seconds"),
        "resolved_loras": [{"name": n, "weight": w} for n, w in dit_loras],
        "base": stack.get("dit") or checkpoint,
        "trigger_added": trigger_added,
    }
    return data, info


# --------------------------------------------------------------- 拼图

def _font(size: int, bold: bool = False):
    path = FONT_BOLD if bold and os.path.exists(FONT_BOLD) else FONT_REG
    try:
        from PIL import ImageFont
        return ImageFont.truetype(path, size)
    except Exception:
        from PIL import ImageFont
        return ImageFont.load_default()


def _wrap_lines(draw, text: str, font, max_width: int, max_lines: int = 0):
    """按像素宽度贪心换行：中文逐字可断，ASCII 单词/数字/符号串作为整体不拆。
    max_lines>0 时末行省略号；超长单词内部硬断。"""
    import re
    text = str(text or "")
    tokens = re.findall(r"[A-Za-z0-9_./\\:：×%+\-—~]+|\s+|[^\sA-Za-z0-9]", text)
    lines, cur = [], ""

    def push(s):
        nonlocal cur
        lines.append(s)
        cur = ""

    for tok in tokens:
        if tok == "\n":
            push(cur)
            continue
        if tok.isspace() and not cur:
            continue
        if draw.textlength(cur + tok, font=font) <= max_width or not cur:
            cur += tok
            continue
        # 放不下：先换行；若单个 token 自身超宽，硬切成多段
        push(cur)
        if draw.textlength(tok, font=font) <= max_width:
            cur = tok.lstrip() if tok.isspace() else tok
            continue
        piece = ""
        for ch in tok:
            if draw.textlength(piece + ch, font=font) <= max_width or not piece:
                piece += ch
            else:
                lines.append(piece)
                piece = ch
        cur = piece
    if cur.strip():
        lines.append(cur.rstrip())
    elif cur and lines:
        pass
    if max_lines and len(lines) > max_lines:
        ell = "…"
        last = lines[max_lines - 1]
        while last and draw.textlength(last + ell, font=font) > max_width:
            last = last[:-1]
        lines = lines[:max_lines - 1] + [last.rstrip() + ell]
    return lines


def compose_sheet(job_dir: str, req_data: dict, manifest: dict) -> str:
    from PIL import Image, ImageDraw

    items = [v for v in manifest["variants"] if v.get("ok") and v.get("image")]
    if not items:
        raise RuntimeError("没有成功生成的子图，无法拼图。")

    cols = 2
    pad = 30
    gap = 20
    thumb_w = 620
    label_fs = 16
    label_lh = 23
    label_pad_y = 10

    # 先量第一张图的宽高比（同参数，所有图尺寸一致）
    first = Image.open(os.path.join(job_dir, items[0]["image"]))
    iw, ih = first.size
    thumb_h = round(thumb_w * ih / iw)

    f_title = _font(27, True)
    f_info = _font(16)
    f_label = _font(label_fs)
    f_note = _font(14)

    measure = Image.new("RGB", (10, 10))
    md = ImageDraw.Draw(measure)

    lora_name = req_data["lora_name"]
    base_name = manifest.get("base_model_filename") or ""
    title = f"{lora_name} ｜ {base_name}" if base_name else lora_name
    title_lines = _wrap_lines(md, title, f_title, thumb_w * cols + gap, max_lines=2)

    info_lines = []
    raw_txt = str(req_data.get("raw_prompt") or manifest.get("raw_prompt") or "").strip()
    prompt_txt = str(req_data.get("prompt") or manifest.get("optimized_prompt") or "").strip()
    if raw_txt and prompt_txt and raw_txt != prompt_txt:
        info_lines += _wrap_lines(md, f"原始描述：{raw_txt}", f_info, thumb_w * cols + gap)
        info_lines += _wrap_lines(md, f"转换提示词：{prompt_txt}", f_info, thumb_w * cols + gap)
    else:
        info_lines += _wrap_lines(md, f"提示词：{prompt_txt or raw_txt}", f_info, thumb_w * cols + gap)
    other = manifest.get("other_loras") or []
    other_txt = "、".join(f"{x['name']}（{x['weight']:g}）" for x in other) or "无"
    seed = manifest.get("seed")
    info_lines += [
        f"种子：{seed}",
        f"采样器：{manifest.get('sampler')}/{manifest.get('scheduler')}，"
        f"{manifest.get('steps')} 步，CFG {manifest.get('cfg_scale'):g}",
    ]
    info_lines += _wrap_lines(md, f"其他启用 LoRA：{other_txt}", f_info, thumb_w * cols + gap)

    title_h = len(title_lines) * 34 + 4
    info_h = len(info_lines) * 23 + 6
    head_h = 18 + title_h + info_h + 14
    divider_h = 1

    # 标签带按内容自适应高度：主参数最多两行，去重提示单独一行；同一行格子取等高。
    weight = float(req_data.get("weight") or 0.9)
    res_w = manifest.get("resolution", [0, 0])[0]
    res_h = manifest.get("resolution", [0, 0])[1]
    # 触发词对比图固定原始分辨率，不做任何放大（面板倍率/放大方式不参与对比）。
    rate = 1.0
    text_w = thumb_w - 24
    note_lh = 20

    cells = []
    for v in items:
        word = "（不注入）" if v.get("none") or not v.get("word") else v["word"]
        main = (
            f"触发词：{word}  |  LoRA权重：{weight:g}  |  "
            f"原始分辨率：{res_w}×{res_h}"
        )
        main_lines = _wrap_lines(md, main, f_label, text_w, max_lines=2)
        note_lines = []
        if v.get("deduped"):
            note_lines = _wrap_lines(
                md, "该词已包含在全局质量词中，未重复注入", f_note, text_w, max_lines=1
            )
        band_h = label_pad_y * 2 + label_lh * len(main_lines)
        if note_lines:
            band_h += 3 + note_lh * len(note_lines)
        cells.append({
            "v": v, "main": main_lines, "note": note_lines, "band_h": band_h,
        })

    rows = (len(cells) + cols - 1) // cols
    row_heights = []
    for r in range(rows):
        seg = cells[r * cols:(r + 1) * cols]
        row_heights.append(max(c["band_h"] for c in seg))
    grid_h = sum(h + thumb_h for h in row_heights) + (rows - 1) * gap
    width = pad * 2 + cols * thumb_w + (cols - 1) * gap
    height = pad + head_h + divider_h + 16 + grid_h + pad

    sheet = Image.new("RGB", (width, height), (23, 25, 30))
    d = ImageDraw.Draw(sheet)

    y = 16
    for tl in title_lines:
        d.text((pad, y), tl, font=f_title, fill=(238, 240, 245))
        y += 34
    y += 4
    for line in info_lines:
        d.text((pad, y), line, font=f_info, fill=(156, 164, 178))
        y += 23
    y += 6
    d.rectangle([pad, y, width - pad, y + 1], fill=(48, 52, 62))
    y += 1 + 16

    row_y = y
    for idx, cell in enumerate(cells):
        v = cell["v"]
        r, c = divmod(idx, cols)
        if c == 0 and r > 0:
            row_y += row_heights[r - 1] + thumb_h + gap
        x = pad + c * (thumb_w + gap)
        band_h = row_heights[r]
        cy = row_y

        d.rounded_rectangle(
            [x, cy, x + thumb_w, cy + band_h],
            radius=8, fill=(33, 37, 46), outline=(52, 57, 69),
        )
        ty = cy + label_pad_y
        for ln in cell["main"]:
            d.text((x + 12, ty), ln, font=f_label, fill=(214, 220, 230))
            ty += label_lh
        if cell["note"]:
            ty += 3
            for ln in cell["note"]:
                d.text((x + 12, ty), ln, font=f_note, fill=(224, 178, 110))
                ty += note_lh

        im = Image.open(os.path.join(job_dir, v["image"])).convert("RGB")
        im = im.resize((thumb_w, thumb_h), Image.LANCZOS)
        img_y = cy + band_h
        # 图片区域描边
        d.rectangle([x, img_y, x + thumb_w, img_y + thumb_h], fill=(12, 13, 16))
        sheet.paste(im, (x, img_y))
        d.rectangle([x, img_y, x + thumb_w, img_y + thumb_h], outline=(52, 57, 69))

    out = os.path.join(job_dir, "sheet.png")
    sheet.save(out, quality=94)
    return out


# --------------------------------------------------------------- 主流程

async def run(job_dir: str) -> int:
    req_path = os.path.join(job_dir, "request.json")
    with open(req_path, "r", encoding="utf-8") as f:
        req_data = json.load(f)

    variants = req_data.get("variants") or []
    if not variants:
        raise RuntimeError("没有需要对比的触发词。")

    write_progress(
        job_dir, status="starting", total=len(variants), done=0,
        current="准备模型与工作流…", started_at=_now_iso(),
    )

    # 与正常对话一致：先由本地文字模型把白话画面描述转换成绘图提示词。
    # 整个任务只转换这一次，下面所有触发词变体共用同一基础提示词。
    await asyncio.to_thread(prepare_compare_prompt, job_dir, req_data)
    raw_prompt = str(req_data.get("raw_prompt") or "").strip()
    optimized_prompt = str(req_data.get("prompt") or "").strip()

    cf = load_cf()
    assets = cf._load_assets()

    seed = req_data.get("seed")
    try:
        seed = int(seed)
    except (TypeError, ValueError):
        seed = random.randint(1, 2**31 - 1)

    manifest = {
        "id": os.path.basename(job_dir),
        "created_at": _now_iso(),
        "lora_filename": req_data["lora_name"],
        "base_model_filename": "",
        "user_prompt": raw_prompt or optimized_prompt,
        "raw_prompt": raw_prompt or optimized_prompt,
        "optimized_prompt": optimized_prompt,
        "prompt_rewritten": bool(raw_prompt and optimized_prompt and raw_prompt != optimized_prompt),
        "prompt_optimizer": req_data.get("prompt_optimizer") or {},
        "seed": seed,
        "sampler": "", "scheduler": "", "steps": 0, "cfg_scale": 0.0,
        "other_loras": [],
        "lora_weight": float(req_data.get("weight") or 0.9),
        "resolution": [int(req_data.get("width") or 0), int(req_data.get("height") or 0)],
        "upscale_rate": 1.0,
        "variants": [],
        "sheet": "",
        "status": "running",
    }

    # ComfyUI 的 SaveImage 前缀走 ASCII：job 目录名里带中文 LoRA 名，
    # 直接当前缀会让 /view 下载 URL 出现未编码中文。取开头的时间戳即可。
    m = re.match(r"(\d{8}_\d{6})", os.path.basename(job_dir))
    ascii_token = m.group(1) if m else str(int(time.time()))
    prefix = f"trigger_cmp/cmp_{ascii_token}"
    cancelled = False

    for i, variant in enumerate(variants, 1):
        if os.path.exists(os.path.join(job_dir, "cancel.flag")):
            cancelled = True
            break

        word = "（不注入）" if variant.get("none") or not variant.get("word") else variant["word"]
        write_progress(
            job_dir, status="running", total=len(variants), done=i - 1,
            current=f"第 {i}/{len(variants)} 张：{word}",
        )

        t0 = time.time()
        try:
            data, info = await gen_one(
                cf, assets, req_data.get("panel") or {}, req_data, variant, seed, prefix
            )
        except Exception as e:
            if os.path.exists(os.path.join(job_dir, "cancel.flag")):
                cancelled = True
                break
            tb = traceback.format_exc()
            write_progress(
                job_dir, status="error", done=i - 1,
                current=f"第 {i} 张失败：{word}", error=str(e)[:1000],
                trace=tb[-1800:],
            )
            manifest["status"] = "error"
            manifest["error"] = str(e)[:1000]
            manifest["error_trace"] = tb[-1800:]
            with open(os.path.join(job_dir, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump(manifest, f, ensure_ascii=False, indent=2)
            return 1

        fname = _safe_name(("none" if variant.get("none") else variant.get("word")), i)
        with open(os.path.join(job_dir, fname), "wb") as f:
            f.write(data)

        if i == 1:
            manifest["base_model_filename"] = info["base"]
            manifest["sampler"] = info["sampler"]
            manifest["scheduler"] = info["scheduler"]
            manifest["steps"] = info["steps"]
            manifest["cfg_scale"] = info["cfg"]
            target_key = _lora_key(req_data["lora_name"])
            manifest["other_loras"] = [
                x for x in info["resolved_loras"] if _lora_key(x["name"]) != target_key
            ]
            manifest["resolution"] = [info["width"], info["height"]]
            manifest["upscale_rate"] = info["hires_scale"]

        # 与真实出图同一套去重：词若已在质量词/用户词里，最终提示词不会重复出现。
        # 对比图上如实标注，避免“这个词和不注入长得一样”时误以为功能坏了。
        deduped = (not variant.get("none")) and bool(word) and info.get("trigger_added") is False

        manifest["variants"].append({
            "word": "" if variant.get("none") else str(variant.get("word") or ""),
            "none": bool(variant.get("none")),
            "deduped": deduped,
            "image": fname,
            "prompt": info["prompt"],
            "seconds": info.get("seconds") or round(time.time() - t0, 1),
            "ok": True,
        })
        with open(os.path.join(job_dir, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)

        write_progress(
            job_dir, status="running", total=len(variants), done=i,
            current=f"已完成 {i}/{len(variants)}：{word}",
        )

    if cancelled:
        # 取消：清掉已生成的单图，不拼残缺大图，保留 request/progress 供排查。
        for fn in os.listdir(job_dir):
            if fn.lower().endswith(".png") and fn != "sheet.png":
                try:
                    os.remove(os.path.join(job_dir, fn))
                except OSError:
                    pass
        manifest["status"] = "cancelled"
        with open(os.path.join(job_dir, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        write_progress(job_dir, status="cancelled", current="已取消，临时图片已清理。")
        return 2

    try:
        sheet_path = compose_sheet(job_dir, req_data, manifest)
    except Exception as e:
        write_progress(job_dir, status="error", error=f"拼图失败：{e}")
        manifest["status"] = "error"
        manifest["error"] = f"拼图失败：{e}"
        with open(os.path.join(job_dir, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        return 1

    manifest["status"] = "done"
    manifest["sheet"] = os.path.basename(sheet_path)
    manifest["finished_at"] = _now_iso()
    with open(os.path.join(job_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    write_progress(
        job_dir, status="done", done=len(variants), total=len(variants),
        current="对比图已生成。", sheet=manifest["sheet"],
    )
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", required=True)
    args = ap.parse_args()
    job_dir = os.path.abspath(args.job)
    try:
        rc = asyncio.run(run(job_dir))
    except Exception:
        tb = traceback.format_exc()
        try:
            write_progress(job_dir, status="error", error=tb[-1200:])
            with open(os.path.join(job_dir, "manifest.json"), "a", encoding="utf-8") as f:
                f.write("\n")
        except Exception:
            pass
        print(tb, file=sys.stderr)
        rc = 1
    sys.exit(rc)


if __name__ == "__main__":
    main()
