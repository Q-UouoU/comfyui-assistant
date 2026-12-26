"""ComfyUI 助手 · 右侧结果画廊服务（http://127.0.0.1:3030）

只干一件事：把「这个会话里出过的图」整理成列表，供面板右侧侧栏使用：
看缩略图、定位对话、打开文件位置、把图塞回输入框继续改、看生成参数、删除（单张 / 多选批量）。

数据全部来自 Open WebUI 自己的库（webui.db 的 chat_message / file 两张表）和 PNG 内嵌工作流，
不复制图片；删除是真删磁盘文件，并把对话里那张图的位置改成「已删除」占位。
"""

from __future__ import annotations

import base64
import difflib
import functools
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from urllib.parse import quote
from typing import List

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(PROJECT_ROOT, "tools"))
import cover_util as _cover_util
import security_log as _security_log
import cmp_paths as _paths  # 外部路径全部来自 <项目根>/config/paths.json

# 让子进程 / 延迟导入的模块也知道项目根
os.environ.setdefault("CMP_HOME", PROJECT_ROOT)

DB_PATH = _paths.path("webui_db") or (os.path.join(_paths.get("openwebui_data") or "", "webui.db") if _paths.get("openwebui_data") else "")
UPLOAD_DIR = _paths.path("uploads_dir") or (os.path.join(_paths.get("openwebui_data") or "", "uploads") if _paths.get("openwebui_data") else "")
PANEL_DIR = _paths.get("openwebui_root") or (os.path.dirname(os.path.dirname(DB_PATH)) if DB_PATH else "")
CACHE_DIR = os.path.join(HERE, "cache")
ASSET_DIR = os.path.join(HERE, "assets")
MASK_DIR = os.path.join(os.path.dirname(HERE), "masks")
REF_DIR = os.path.join(os.path.dirname(HERE), "锁图参考")
PRESET_DIR = os.path.join(os.path.dirname(HERE), "ComfyUI助手预设")
PORT = 3030
DELETED_MARK = "*（这张图已删除）*"

# ComfyUI 本地 API；绘图模型选择器通过这里同步模型目录，避免浏览器跨端口直连。
COMFY_URL = "http://127.0.0.1:8188"

# 贴边分割用 ComfyUI 自带 Python（装了 segment_anything + CUDA 版 torch）
COMFY_PY = _paths.path("comfyui_python")
SAM_WORKER = os.path.join(HERE, "sam_segment.py")

# 出图链路（tools/comfy_flow.py）每次提交都会往这里写一行任务状态，进度条直接读它
JOB_DIR = os.path.join(os.path.dirname(HERE), "out", "jobs")
# 上下文用量。过滤器 comfy_context_trim 在每次请求发给本地模型前按最终 messages+tools
# 调 llama-server /tokenize 计出真实 token 数，写到这个文件；输入栏「上下文 xx%」药丸只读它。
CTX_USAGE_PATH = os.path.join(os.path.dirname(HERE), "out", "ctx_usage.json")
# 涂抹面积小于这个比例时认为是“精修小笔触”，不做物体级分割
SNAP_MIN_RATIO = 0.008

os.makedirs(CACHE_DIR, exist_ok=True)
os.makedirs(MASK_DIR, exist_ok=True)
os.makedirs(REF_DIR, exist_ok=True)
os.makedirs(PRESET_DIR, exist_ok=True)

app = FastAPI(title="ComfyUI Assistant Gallery")
# 只信任本地 Open WebUI(3000) / 画廊(3030) 的页面；不再允许任意网站跨域读接口。
_ALLOWED_ORIGINS = [
    "http://127.0.0.1:3000",
    "http://localhost:3000",
    "http://127.0.0.1:3030",
    "http://localhost:3030",
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _local_origin_guard(request: Request, call_next):
    """拒绝非本地 Host（防 DNS rebinding）和带外站 Origin/Referer 的写操作（防外部网页 CSRF 调本地维护接口）。"""
    try:
        host = (request.headers.get("host") or "").strip().lower()
        hostname = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        if hostname not in ("127.0.0.1", "localhost", "[::1]", "::1"):
            return JSONResponse({"detail": "forbidden host"}, status_code=403)
        method = request.method.upper()
        if method not in ("GET", "HEAD", "OPTIONS"):
            origin = (request.headers.get("origin") or "").strip().rstrip("/").lower()
            if origin:
                if origin not in _ALLOWED_ORIGINS:
                    return JSONResponse({"detail": "⛔ 来源不在本地页面白名单内，已拒绝"}, status_code=403)
            else:
                referer = (request.headers.get("referer") or "").strip().lower()
                if referer and not any(referer.startswith(o + "/") or referer == o for o in _ALLOWED_ORIGINS):
                    return JSONResponse({"detail": "⛔ 来源不在本地页面白名单内，已拒绝"}, status_code=403)
    except Exception:
        pass
    return await call_next(request)


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def _j(raw, default):
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


# ---------------------------------------------------------------- 会话 -> 图

def chat_images(chat_id: str, results_only: bool = False) -> List[dict]:
    """按对话里消息的顺序，列出挂在这个会话上的所有图。

    results_only=True 时只返回「产物」（右栏本会话结果用）：
    早期版本这里把所有挂在消息上的图都算进去，用户上传的原图（user 角色消息、
    meta.data 里没有 batch_id）于是变成「第 1 批」，和出图混在一起，看着像又生成了一张。
    """
    con = db()
    try:
        msgs = con.execute(
            "SELECT id, role, files, created_at FROM chat_message WHERE chat_id=? ORDER BY created_at, id",
            (chat_id,),
        ).fetchall()
        files_rows = {r["id"]: dict(r) for r in con.execute("SELECT id, filename, path, meta, created_at FROM file").fetchall()}
    finally:
        con.close()

    seen, out = set(), []
    for m in msgs:
        for f in _j(m["files"], []) or []:
            if not isinstance(f, dict):
                continue
            fid = f.get("id") or ""
            if not fid or fid in seen:
                continue
            row = files_rows.get(fid)
            path = (row or {}).get("path") or ((f.get("file") or {}).get("path") if isinstance(f.get("file"), dict) else "") or ""
            meta_data = (_j((row or {}).get("meta"), {}) or {}).get("data") or {}
            # 产物一定有 batch_id / prompt_id；用户上传的图两者都没有。
            generated = bool(meta_data.get("batch_id") or meta_data.get("prompt_id"))
            if results_only and not generated and m["role"] != "assistant":
                seen.add(fid)
                continue
            batch_id = (
                f.get("batch_id")
                or f.get("prompt_id")
                or meta_data.get("batch_id")
                or meta_data.get("prompt_id")
                or m["id"]
            )
            seen.add(fid)
            out.append(
                {
                    "file_id": fid,
                    "name": f.get("name") or (row or {}).get("filename") or os.path.basename(path),
                    "path": path,
                    "exists": bool(path and os.path.exists(path)),
                    "size": os.path.getsize(path) if path and os.path.exists(path) else 0,
                    "created": m["created_at"],
                    "message_id": m["id"],
                    "batch_id": str(batch_id),
                    "url": f"/api/v1/files/{fid}/content",
                }
            )

    # 兜底：有些图挂在 file.meta.data.chat_id 上但没进 message.files
    for fid, row in files_rows.items():
        if fid in seen:
            continue
        data = (_j(row.get("meta"), {}) or {}).get("data") or {}
        if data.get("chat_id") != chat_id:
            continue
        # 产物才有 batch_id / prompt_id；用户上传的图这里也挡掉
        if results_only and not (data.get("batch_id") or data.get("prompt_id")):
            continue
        path = row.get("path") or ""
        if not os.path.exists(path):
            continue
        message_id = data.get("message_id") or ""
        batch_id = data.get("batch_id") or data.get("prompt_id") or message_id or fid
        out.append(
            {
                "file_id": fid,
                "name": row.get("filename") or os.path.basename(path),
                "path": path,
                "exists": True,
                "size": os.path.getsize(path),
                "created": row.get("created_at"),
                "message_id": message_id,
                "batch_id": str(batch_id),
                "url": f"/api/v1/files/{fid}/content",
            }
        )
    out = [x for x in out if x["exists"]]
    # 兜底补进来的图（原消息已删、只剩 file 记录）以前一律追加在末尾，
    # 会让右栏出现「第 9 批 17:54 下面接着第 10 批 16:50」的时间倒挂。
    # 统一按时间稳定排序后再编号，让右栏批次顺序与对话从上到下一致。
    def _ts(x):
        try:
            v = float(x.get("created") or 0)
        except Exception:
            v = 0.0
        return v / 1000.0 if v > 1e11 else v

    out.sort(key=_ts)
    counts = {}
    for x in out:
        counts[x["batch_id"]] = counts.get(x["batch_id"], 0) + 1
    indexes = {}
    for x in out:
        bid = x["batch_id"]
        if bid not in indexes:
            indexes[bid] = len(indexes) + 1
        x["batch_index"] = indexes[bid]
        x["batch_count"] = counts[bid]
    return out


def chat_refs(chat_id: str) -> List[dict]:
    """这个会话里「用户上传/引用的原图」，单独给右栏「参考图」位用。

    与 chat_images(results_only=True) 正好互补：产物有 batch_id，上传图没有。
    """
    con = db()
    try:
        msgs = con.execute(
            "SELECT id, role, files, created_at FROM chat_message WHERE chat_id=? ORDER BY created_at, id",
            (chat_id,),
        ).fetchall()
        files_rows = {r["id"]: dict(r) for r in con.execute("SELECT id, filename, path, meta, created_at FROM file").fetchall()}
    finally:
        con.close()

    seen, out = set(), []
    for m in msgs:
        if (m["role"] or "") != "user":
            continue
        for f in _j(m["files"], []) or []:
            if not isinstance(f, dict):
                continue
            fid = f.get("id") or ""
            if not fid or fid in seen:
                continue
            row = files_rows.get(fid) or {}
            path = row.get("path") or ((f.get("file") or {}).get("path") if isinstance(f.get("file"), dict) else "") or ""
            data = (_j(row.get("meta"), {}) or {}).get("data") or {}
            if data.get("batch_id") or data.get("prompt_id"):
                continue
            if not path or not os.path.exists(path):
                continue
            seen.add(fid)
            out.append(
                {
                    "file_id": fid,
                    "name": f.get("name") or row.get("filename") or os.path.basename(path),
                    "path": path,
                    "size": os.path.getsize(path),
                    "created": m["created_at"],
                    "message_id": m["id"],
                    "url": f"/api/v1/files/{fid}/content",
                }
            )
    return out


def _file_row(file_id: str):
    con = db()
    try:
        r = con.execute("SELECT id, filename, path, meta, created_at FROM file WHERE id=?", (file_id,)).fetchone()
        return dict(r) if r else None
    finally:
        con.close()


# ---------------------------------------------------------------- PNG 参数

def _png_info(path: str) -> dict:
    try:
        from PIL import Image
    except Exception:
        return {}
    try:
        with Image.open(path) as im:
            info = im.info or {}
            w, h = im.size
    except Exception:
        return {}
    wf = None
    raw = info.get("prompt")
    if raw:
        wf = _j(raw, None) if not isinstance(raw, dict) else raw
    return {"width": w, "height": h, "workflow": wf}


def _node_prompt_text(node) -> str:
    """单个节点自己带的提示词文本（不跟连线）。"""
    if not isinstance(node, dict):
        return ""
    ins = node.get("inputs") or {}
    for key in ("text", "value", "prompt"):
        v = ins.get(key)
        if isinstance(v, str) and v.strip():
            return v
    return ""


def _walk_prompt_text(wf: dict, node_id, seen=None, depth: int = 0) -> str:
    """从某个输出端往上走连线，把第一段提示词文本找出来。

    Krea2 改图那条链是 PrimitiveStringMultiline → Krea2EditGroundedEncode → 采样器，
    文本不在直接相连的节点上，所以要顺着条件连线一路往上摸。
    """
    seen = seen if seen is not None else set()
    key = str(node_id)
    if key in seen or depth > 8:
        return ""
    seen.add(key)
    node = wf.get(key)
    if not isinstance(node, dict):
        return ""
    t = _node_prompt_text(node)
    if t.strip():
        return t
    for v in (node.get("inputs") or {}).values():
        if isinstance(v, list) and len(v) == 2 and isinstance(v[0], (str, int)):
            t = _walk_prompt_text(wf, v[0], seen, depth + 1)
            if t.strip():
                return t
    return ""


def _png_prompt_texts(wf: dict) -> list:
    """从工作流里抠提示词。

    Krea2 两条链的提示词不在 CLIPTextEncode 里——
    文生图/改图用的是 Krea2PromptWeight（正/负各一个节点），改图页的整句指令装在
    PrimitiveStringMultiline 里。以前只认 CLIPTextEncode，Krea2 的图一律显示
    「这张图里没有可读的工作流」，其实工作流一直都在。
    """
    out = []
    if not isinstance(wf, dict):
        return out
    for node in wf.values():
        if not isinstance(node, dict):
            continue
        ct = node.get("class_type", "")
        ins = node.get("inputs", {}) or {}
        if ct in ("CLIPTextEncode", "Krea2PromptWeight"):
            out.append(str(ins.get("text", "")))
        elif ct in ("PrimitiveStringMultiline", "PrimitiveString"):
            v = ins.get("value", ins.get("text", ""))
            if v is not None:
                out.append(str(v))
    return out


def summarize(wf: dict) -> dict:
    s = {
        "checkpoint": "",
        "base_kind": "",
        "diffusion_model": "",
        "text_encoder": "",
        "vae": "",
        "loras": [],
        "positive": "",
        "negative": "",
        "seed": None,
        "steps": None,
        "cfg": None,
        "sampler": "",
        "scheduler": "",
        "denoise": None,
        "size": "",
        "hires_scale": None,
        "hires_method": "",
        "hires_denoise": None,
        "hires_steps": None,
        "controlnet": "",
        "ipadapter": "",
        "upscale_model": "",
        "tiled_refine": None,
        "source_images": [],
    }
    if not isinstance(wf, dict):
        return s
    has_ksampler = False
    for node in wf.values():
        if not isinstance(node, dict):
            continue
        ct = node.get("class_type", "")
        ins = node.get("inputs", {}) or {}
        if ct == "CheckpointLoaderSimple":
            s["checkpoint"] = ins.get("ckpt_name", "")
            s["base_kind"] = "checkpoint"
        elif ct == "UNETLoader":
            s["diffusion_model"] = ins.get("unet_name", "")
            s["base_kind"] = "diffusion"
            # 图片信息面板统一用“底模”展示；DiT 架构的底模来自 UNETLoader。
            if not s["checkpoint"]:
                s["checkpoint"] = s["diffusion_model"]
        elif ct == "CLIPLoader":
            s["text_encoder"] = ins.get("clip_name", "")
        elif ct == "VAELoader":
            s["vae"] = ins.get("vae_name", "")
        elif ct in ("LoraLoader", "LoraLoaderModelOnly"):
            s["loras"].append(
                {
                    "name": ins.get("lora_name", ""),
                    "weight": ins.get("strength_model"),
                    "clip_weight": ins.get("strength_clip"),
                }
            )
        elif ct == "KSampler":
            has_ksampler = True
            latent_ref = ins.get("latent_image")
            latent_src_id = ""
            if isinstance(latent_ref, list) and latent_ref:
                latent_src_id = str(latent_ref[0])
            latent_src_ct = ""
            src_node = wf.get(latent_src_id) if latent_src_id else None
            if isinstance(src_node, dict):
                latent_src_ct = str(src_node.get("class_type") or "")

            s.update(
                {
                    "seed": ins.get("seed"),
                    "steps": ins.get("steps"),
                    "cfg": ins.get("cfg"),
                    "sampler": ins.get("sampler_name"),
                    "scheduler": ins.get("scheduler"),
                    "denoise": ins.get("denoise"),
                }
            )
            if latent_src_ct == "LatentUpscaleBy":
                s["hires_denoise"] = ins.get("denoise")
                s["hires_steps"] = ins.get("steps")
        elif ct in ("EmptyLatentImage", "EmptyFlux2LatentImage"):
            s["size"] = f'{ins.get("width")}x{ins.get("height")}'
        elif ct == "LatentUpscaleBy":
            s["hires_scale"] = ins.get("scale_by")
            s["hires_method"] = ins.get("upscale_method", "")
        elif ct == "ControlNetLoader":
            s["controlnet"] = ins.get("control_net_name", "")
        elif ct == "ControlNetApplyAdvanced":
            base = s["controlnet"] or "ControlNet"
            s["controlnet"] = f'{base}（强度 {ins.get("strength")}）'
        elif ct == "IPAdapterAdvanced":
            s["ipadapter"] = f'强度 {ins.get("weight")}，区间 {ins.get("start_at")}~{ins.get("end_at")}'
        elif ct == "IPAdapterUnifiedLoader":
            s["ipadapter"] = f'{ins.get("preset")}；' + s["ipadapter"]
        elif ct == "UpscaleModelLoader":
            s["upscale_model"] = ins.get("model_name", "")
        elif ct in ("UltimateSDUpscaleNoUpscale", "UltimateSDUpscale", "UltimateSDUpscaleCustomSample"):
            # 分块细化（Ultimate SD Upscale）。以前这里不认这个节点，
            # 详情里就只剩一只 4x-UltraSharp：看不到「真正重绘的是分块细化」这回事。
            tr = {
                "node_class": ct,
                "steps": ins.get("steps"),
                "cfg": ins.get("cfg"),
                "sampler": ins.get("sampler_name") or "",
                "scheduler": ins.get("scheduler") or "",
                "denoise": ins.get("denoise"),
                "seed": ins.get("seed"),
                "mode": ins.get("mode_type") or "Linear",
                "tile_width": ins.get("tile_width"),
                "tile_height": ins.get("tile_height"),
                "tile_padding": ins.get("tile_padding"),
                "mask_blur": ins.get("mask_blur"),
                "seam_fix_mode": ins.get("seam_fix_mode") or "None",
                "seam_fix_denoise": ins.get("seam_fix_denoise"),
                "seam_fix_width": ins.get("seam_fix_width"),
                "upscale_by": ins.get("upscale_by"),
                "target": "",
            }
            # 上游 ImageScale 的宽高就是分块细化实际要跑的整张画布尺寸
            src = ins.get("upscaled_image") or ins.get("image")
            if isinstance(src, list) and src:
                up = wf.get(str(src[0])) or {}
                if isinstance(up, dict) and up.get("class_type") == "ImageScale":
                    uin = up.get("inputs") or {}
                    if uin.get("width") and uin.get("height"):
                        tr["target"] = f'{uin.get("width")}x{uin.get("height")}'
            s["tiled_refine"] = tr
        elif ct == "LoadImage":
            s["source_images"].append(str(ins.get("image", "")))
        elif ct in ("Seed (rgthree)", "Seed"):
            # Krea2 改图链的种子挂在独立节点上，KSampler 里的 seed 是个连线。
            _sd = ins.get("seed")
            if isinstance(_sd, (int, float)):
                s["_seed_node"] = int(_sd)
    # 分块细化的工作流里没有 KSampler（采样参数写在 USDU 节点上），
    # 采样/重绘幅度这几栏就用它的，别整行都是「—」。
    if not has_ksampler and s.get("tiled_refine"):
        tr = s["tiled_refine"]
        s["seed"] = tr.get("seed")
        s["steps"] = tr.get("steps")
        s["cfg"] = tr.get("cfg")
        s["sampler"] = tr.get("sampler") or ""
        s["scheduler"] = tr.get("scheduler") or ""
        s["denoise"] = tr.get("denoise")
    # 种子落在独立 Seed 节点、KSampler 里是连线时，用节点的那个值顶上。
    if not isinstance(s.get("seed"), (int, float)) and isinstance(s.get("_seed_node"), int):
        s["seed"] = s["_seed_node"]
    s.pop("_seed_node", None)
    # 提示词先按「采样器上的 positive / negative 连线」定位，这样正负不会串。
    # （以前只认 CLIPTextEncode、再按节点顺序取第一段，Anima 的图会把负向词当成正向。）
    _pos = _neg = ""
    _pair = False
    for node in wf.values():
        if not isinstance(node, dict):
            continue
        ins = node.get("inputs") or {}
        p_in, n_in = ins.get("positive"), ins.get("negative")
        if isinstance(p_in, list) and isinstance(n_in, list):
            _pair = True
            if not _pos:
                _pos = _walk_prompt_text(wf, p_in[0])
            if not _neg:
                _neg = _walk_prompt_text(wf, n_in[0])
            if _pos and _neg:
                break
    # 采样器上正/负连线都在时，以连线为准（Anima 的细化链正向本来就是空串，
    # 真提示词在源图上，别去猜别处的文本，否则会把负向词当成正向）。
    if not _pair:
        _texts = [t for t in _png_prompt_texts(wf) if t.strip()]
        if _texts and not _pos:
            _pos = _texts[0]
        if len(_texts) > 1 and not _neg:
            _neg = _texts[1]
    if _pos and _neg and _pos.strip() == _neg.strip():
        _neg = ""
    s["positive"] = _pos.strip()
    s["negative"] = _neg.strip()
    return s


# ---------------------------------------------------------------- 源图索引（）

# 放大/细化这类图的工作流里没有提示词（只吃一张源图）。要按「只要有原图就能读出工作流」
# 的要求把源图的提示词借过来，先得能按文件名找到那张源图：uploads（聊天里的图）、
# ComfyUI 的 input（上传给工作流的副本）、output（历史成品）。
_SRC_INDEX = {"at": 0.0, "map": {}}


def _source_index() -> dict:
    now = time.time()
    if _SRC_INDEX["map"] and now - _SRC_INDEX["at"] < 120:
        return _SRC_INDEX["map"]
    m = {}
    roots = [UPLOAD_DIR, os.path.join(COMFY_ROOT, "input"), os.path.join(COMFY_ROOT, "output")]
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for r, _dirs, files in os.walk(root):
            for fn in files:
                if fn.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                    m.setdefault(fn, os.path.join(r, fn))
    _SRC_INDEX.update({"at": now, "map": m})
    return m


def _clean_upload_name(name: str) -> str:
    """uploads 里的副本名是 <uuid>_原文件名，展示时把 uuid 前缀去掉。"""
    base = os.path.basename(str(name or "").replace("\\", "/"))
    m = re.match(
        r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}_(.+)$", base
    )
    return m.group(1) if m else base


def _find_source_image(name: str) -> str:
    name = str(name or "").strip()
    if not name:
        return ""
    # LoadImage 里可能是子目录写法（sub\file.png），先按原名找，再按 basename 找。
    idx = _source_index()
    cand = idx.get(name) or idx.get(os.path.basename(name.replace("\\", "/")))
    if cand and os.path.isfile(cand):
        return cand
    return ""


# ---------------------------------------------------------------- 缩略图

def _thumb_path(file_id: str, src: str) -> str:
    dst = os.path.join(CACHE_DIR, f"{file_id}.jpg")
    try:
        if os.path.exists(dst) and os.path.getmtime(dst) >= os.path.getmtime(src):
            return dst
    except OSError:
        pass
    try:
        from PIL import Image

        with Image.open(src) as im:
            im = im.convert("RGB")
            im.thumbnail((420, 420), Image.LANCZOS)
            im.save(dst, "JPEG", quality=82)
        return dst
    except Exception:
        return src


# ---------------------------------------------------------------- 删图 + 改对话

def _patch_chat(chat_id: str, file_ids: List[str]) -> int:
    """把图片从消息的文件列表里摘掉，并在正文对应位置写「已删除」。"""
    if not chat_id or not file_ids:
        return 0
    idset = set(file_ids)
    con = db()
    touched = 0
    try:
        rows = con.execute("SELECT id, content, files FROM chat_message WHERE chat_id=?", (chat_id,)).fetchall()
        for r in rows:
            content = r["content"]
            if isinstance(content, str):
                try:
                    content = json.loads(content)
                except Exception:
                    pass
            files = _j(r["files"], []) or []
            kept, dropped = [], 0
            for f in files:
                if isinstance(f, dict) and f.get("id") in idset:
                    dropped += 1
                else:
                    kept.append(f)
            if not dropped:
                continue

            new_content = content
            if isinstance(content, str):
                txt = content
                for fid in idset:
                    txt = re.sub(r"!\[[^\]]*\]\([^)]*" + re.escape(fid) + r"[^)]*\)", DELETED_MARK, txt)
                    txt = re.sub(r"<img[^>]*" + re.escape(fid) + r"[^>]*>", DELETED_MARK, txt)
                if txt == content:
                    txt = (content.rstrip() + "\n\n" + DELETED_MARK * dropped).strip()
                new_content = txt
            elif isinstance(content, list):
                new_content = [c for c in content if not (isinstance(c, str) and any(fid in c for fid in idset))]
                new_content.append({"type": "text", "text": DELETED_MARK * dropped})
            else:
                new_content = DELETED_MARK * dropped

            con.execute(
                "UPDATE chat_message SET files=?, content=? WHERE id=?",
                (json.dumps(kept, ensure_ascii=False), json.dumps(new_content, ensure_ascii=False), r["id"]),
            )
            touched += 1
        if touched:
            con.commit()
    except Exception as e:
        print("[gallery] patch chat failed:", e)
    finally:
        con.close()
    return touched


# ---------------------------------------------------------------- ComfyUI 模型目录

def _comfy_request(path: str, method: str = "GET", timeout: int = 20):
    req = urllib.request.Request(COMFY_URL + path, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8")) if raw else {}


def _comfy_enum(object_info: dict, node: str, key: str) -> list:
    try:
        values = object_info[node]["input"]["required"][key][0]
        return [x for x in values if isinstance(x, str)]
    except Exception:
        return []


def _family_from_card(card: dict) -> str:
    """卡片自己写着 Krea 2 时，别再按文件名（「kr动漫光影」）猜出 SDXL。

    Civitai 的 baseModel 有 "Krea 2" 这种写法，导入时 guess_family 认不出来会留空，
    于是这里按文件名兜底成 sdxl，面板上就成了「底模 Krea 2 却挂不了这张 LoRA」。
    """
    blob = (str(card.get("base_label") or "") + " " + str(card.get("origin_name") or "")).lower()
    if "krea" in blob or "kroma" in blob:
        return "krea2"
    if "anima" in blob:
        return "anima"
    if "moss" in blob:
        return "moss"
    return ""


def _model_family(filename: str) -> str:
    n = str(filename or "").lower()
    if "seedvr2" in n:
        return "upscale"          # 纯放大模型，不是底模
    if "krea2" in n or "kroma" in n:
        return "krea2"            # Krea2 编辑底模（CLIPLoader type=krea2）
    if "wevisone" in n:
        return "krea2"            # Krea2 系的视觉编码器，跟着 Krea2 走
    if "moss" in n:
        return "moss"
    if "anima" in n or "qwen_3_06b" in n:
        return "anima"
    if any(k in n for k in ("sd15", "sd1.5", "anything-v5", "control_v11", "control_v1p")):
        return "sd15"
    return "sdxl"


# 模型目录枚举结果的进程内缓存（TTL 60 s；refresh=1、改名、导入完成后失效）
_MODELS_CACHE = {"at": 0.0, "data": None}
_MODELS_TTL = 60.0


def _models_cache_drop():
    _MODELS_CACHE["at"] = 0.0
    _MODELS_CACHE["data"] = None


@app.get("/api/comfy/models")
def api_comfy_models(refresh: int = 0):
    """给输入栏的“绘图模型”选择器同步本地 ComfyUI 已枚举的底模和 LoRA。

    加 60 秒进程内缓存。以前每次打开面板都让 ComfyUI 重扫 models 目录
    （/refresh + /object_info 3.5 MB，验证 400~450 ms）再扫一遍 LoRA 目录，
    页面一刷新就白等半秒。现在 TTL 内直接回缓存，只有：
      · 缓存过期（>60 s）
      · 前端显式 ?refresh=1（面板上的“重新扫描”）
      · 导入/改名后主动 _models_cache_drop()
    才真的重扫，保证删掉/新增的文件照样能反映出来。
    """
    now = time.time()
    if not refresh and _MODELS_CACHE["data"] and (now - _MODELS_CACHE["at"]) < _MODELS_TTL:
        return _MODELS_CACHE["data"]
    try:
        if refresh:
            # ComfyUI 的 /refresh 会重新扫描 models 目录；失败不影响读取当前缓存。
            try:
                _comfy_request("/refresh", method="POST", timeout=30)
                time.sleep(0.3)
            except Exception:
                pass
        info = _comfy_request("/object_info", timeout=30)
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"连不上 ComfyUI（{COMFY_URL}）：{e}")

    checkpoints = _comfy_enum(info, "CheckpointLoaderSimple", "ckpt_name")
    diffusion_models = _comfy_enum(info, "UNETLoader", "unet_name")
    loras = _comfy_enum(info, "LoraLoader", "lora_name")
    samplers = _comfy_enum(info, "KSampler", "sampler_name")

    # 磁盘才是事实：ComfyUI 缓存里已删除的 LoRA 名一律剔除，避免出现点不开的空卡。
    disk_basenames = {os.path.basename(n.replace("\\", "/")) for n in _lora_files_on_disk()}
    loras = [n for n in loras if _lora_rel_exists(n, disk_basenames)]

    bases = []
    upscalers = []
    for name in checkpoints:
        bases.append({
            "name": name,
            "kind": "checkpoint",
            "family": _model_family(name),
            "label": name,
        })
    for name in diffusion_models:
        fam = _model_family(name)
        entry = {
            "name": name,
            "kind": "diffusion",
            "family": fam,
            "label": name,
        }
        # 纯放大模型（seedvr2）不能当出图底模，单独列出来，避免在底模下拉里被误选
        if fam == "upscale":
            entry["kind"] = "upscale"
            upscalers.append(entry)
            continue
        bases.append(entry)

    data = {
        "comfy_url": COMFY_URL,
        "bases": bases,
        "upscalers": upscalers,
        "loras": [
            {"name": name, "family": _model_family(name), "label": name}
            for name in loras
        ],
        "samplers": samplers,
        "counts": {
            "checkpoints": len(checkpoints),
            "diffusion_models": sum(1 for b in bases if b["kind"] == "diffusion"),
            "upscalers": len(upscalers),
            "loras": len(loras),
        },
    }
    _MODELS_CACHE["at"] = time.time()
    _MODELS_CACHE["data"] = data
    return data


# ---------------------------------------------------------------- 接口

@app.get("/api/gallery")
def api_gallery(chat_id: str = Query(...)):
    # 右栏「本会话结果」只放产物，用户上传的原图不进这里
    # 上传的原图改走 refs（右栏顶部「参考图」位）
    return {"chat_id": chat_id, "items": chat_images(chat_id, results_only=True), "refs": chat_refs(chat_id)}


@app.get("/api/thumb")
def api_thumb(file_id: str):
    row = _file_row(file_id)
    if not row or not row.get("path") or not os.path.exists(row["path"]):
        raise HTTPException(404, "not found")
    return FileResponse(_thumb_path(file_id, row["path"]), media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})


@app.get("/api/full")
def api_full(file_id: str):
    row = _file_row(file_id)
    if not row or not os.path.exists(row.get("path") or ""):
        raise HTTPException(404, "not found")
    return FileResponse(row["path"])


@app.post("/api/ref-upload")
def api_ref_upload(payload: dict):
    """锁图面板的人脸/姿态参考图：前端传 dataURL，统一转成 PNG 存到「锁图参考」目录。

    工具运行时按返回的 file 名从同一目录取文件并上传给 ComfyUI；不进聊天输入框。
    """
    kind_raw = str(payload.get("kind") or "")
    kind = kind_raw if kind_raw in ("face", "pose", "style") else "face"
    data_url = str(payload.get("data_url") or "")
    m = re.match(r"^data:image/(?:png|jpe?g|webp);base64,(.+)$", data_url, re.S)
    if not m:
        raise HTTPException(400, "图片数据不对（需要 PNG/JPG/WebP）")
    try:
        from PIL import Image

        raw = base64.b64decode(m.group(1))
    except Exception:
        raise HTTPException(400, "图片解码失败")
    if len(raw) > 25 * 1024 * 1024:
        raise HTTPException(400, "图片太大（上限 25MB）")
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
        img = img.convert("RGB")
        w, h = img.size
        scale = min(1.0, 1536.0 / max(w, h))
        if scale < 1.0:
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
        name = f"{kind}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}.png"
        img.save(os.path.join(REF_DIR, name), "PNG")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"读不出图片：{e}")
    return {"file": name, "url": f"/api/ref-file/{name}"}


@app.get("/api/ref-file/{name}")
def api_ref_file(name: str):
    if not re.match(r"^[A-Za-z0-9_.-]+\.png$", name):
        raise HTTPException(400, "文件名不合法")
    path = os.path.join(REF_DIR, name)
    if not os.path.exists(path):
        raise HTTPException(404, "参考图不存在")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "max-age=3600"})


@app.get("/api/meta")
def api_meta(file_id: str):
    row = _file_row(file_id)
    if not row:
        raise HTTPException(404, "no such file")
    info = _png_info(row["path"] or "")
    data = (_j(row["meta"], {}) or {}).get("data") or {}
    summary = summarize(info.get("workflow") or {})
    _own_pos = bool(summary.get("positive"))
    # 放大/细化类的图本身没有提示词，把源图的提示词借过来（前端标「继承自源图」），
    # 这样「只要有原图，就能读出工作流」这条成立。
    if not summary.get("positive") and summary.get("source_images"):
        # 放大产物可能连着上一张放大产物（direct_00008 ← direct_00006 ← draw_00010），
        # 所以往前追最多 4 跳，直到找到一张真带提示词的图。
        try:
            _chain = []
            _cur = summary["source_images"][0]
            for _hop in range(4):
                _src = _find_source_image(_cur)
                if not _src:
                    break
                _chain.append(os.path.basename(_src))
                _sinfo = _png_info(_src) or {}
                _ssum = summarize(_sinfo.get("workflow") or {})
                if _ssum.get("positive"):
                    summary["positive"] = _ssum["positive"]
                    summary["negative"] = _ssum.get("negative") or ""
                    summary["inherited_from"] = _clean_upload_name(_src)
                    summary["inherited_path"] = _src
                    summary["inherited_chain"] = [_clean_upload_name(x) for x in _chain]
                    summary["source_checkpoint"] = _ssum.get("checkpoint") or ""
                    break
                _nxt = (_ssum.get("source_images") or [""])[0]
                if not _nxt:
                    break
                _cur = _nxt
        except Exception:
            pass
    # 标注工作流引用的模型是否还在磁盘上（图片是历史记录，不改动 PNG，只给状态）。
    try:
        lora_names, base_names = _model_name_sets()
        aliases = _read_aliases().get("aliases", {})
        for l in summary.get("loras") or []:
            r = resolve_resource(l.get("name"), "lora", lora_names, aliases)
            l["status"] = r["status"]
            l["resolved"] = r.get("resolved") or ""
            l["suggest"] = r.get("suggest") or []
        if summary.get("checkpoint"):
            r = resolve_resource(summary["checkpoint"], "base", base_names, aliases)
            summary["checkpoint_status"] = r["status"]
            summary["checkpoint_resolved"] = r.get("resolved") or ""
            summary["checkpoint_suggest"] = r.get("suggest") or []
    except Exception:
        pass
    panel = data.get("panel") or None
    if not panel and not _own_pos:
        # 放大产物本身不吃面板档位，老图也没有快照。按工作流反推一份，
        # 免得详情里误报「这张图没有面板快照（早期版本出的图）」。
        _is_up = bool(
            summary.get("tiled_refine")
            or "seedvr2" in (summary.get("checkpoint") or "").lower()
            or summary.get("source_images")
        )
        if _is_up:
            _mode = ""
            if summary.get("tiled_refine"):
                _tr = summary["tiled_refine"] or {}
                _mode = "分块细化"
                if _tr.get("target"):
                    _mode += f'（{_tr.get("target")}）'
            elif "seedvr2" in (summary.get("checkpoint") or "").lower():
                _mode = "SeedVR2 放大"
            panel = {
                "v": "",
                "entry": "upscale",
                "entry_label": "系统直连放大" if data.get("direct") else "放大产物",
                "scale": None,
                "source": _clean_upload_name((summary.get("source_images") or [""])[0]),
                "mode": _mode,
                "seed": summary.get("seed"),
                "direct": bool(data.get("direct")),
                "notes": [],
                "inferred": True,
            }
    return {
        "file_id": file_id,
        "name": row["filename"],
        "path": row["path"],
        "size": os.path.getsize(row["path"]) if row["path"] and os.path.exists(row["path"]) else 0,
        "created": row["created_at"],
        "chat_id": data.get("chat_id"),
        "message_id": data.get("message_id"),
        # 出图时面板档位/预设/种子的快照（老图没有这一项，前端显示"未记录"）。
        "panel": panel,
        "width": info.get("width"),
        "height": info.get("height"),
        "summary": summary,
        "has_workflow": bool(info.get("workflow")),
        "workflow": info.get("workflow"),
    }


@app.get("/api/nearby")
def api_nearby(file_id: str, limit: int = 80):
    """同一文件夹里的生成图（  大图翻页用），按生成时间排序，返回当前图附近的一段。"""
    row = _file_row(file_id)
    if not row or not row.get("path"):
        raise HTTPException(404, "no such file")
    folder = os.path.dirname(os.path.normpath(row["path"]))
    con = db()
    try:
        rows = con.execute(
            "SELECT id, filename, path, created_at FROM file ORDER BY created_at, filename"
        ).fetchall()
    finally:
        con.close()
    items = []
    for r in rows:
        p = r["path"] or ""
        if not p or os.path.dirname(os.path.normpath(p)) != folder:
            continue
        if not os.path.exists(p):
            continue
        items.append(
            {
                "file_id": r["id"],
                "name": r["filename"] or os.path.basename(p),
                "path": p,
                "created": r["created_at"],
            }
        )
    total = len(items)
    idx = next((i for i, x in enumerate(items) if x["file_id"] == file_id), -1)
    if idx < 0:
        return {"items": [], "index": -1, "total": total}
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 80
    limit = max(5, min(400, limit))
    start = max(0, idx - limit // 2)
    end = min(total, start + limit)
    start = max(0, end - limit)
    return {"items": items[start:end], "index": idx - start, "offset": start, "total": total}


# ---------------------------------------------------------------- 收藏夹（）
# 收藏 = 把图 + 信息 + 工作流整份复制到独立目录，只复制、不移动。
# 默认存图文件夹里批量删了也不影响收藏，收藏夹里删也只是删副本。
FAV_DIR = os.path.join(os.path.dirname(HERE), "favorites")
FAV_INDEX = os.path.join(FAV_DIR, "index.json")
FAV_ARCHIVE_DIR = os.path.join(os.path.dirname(HERE), "out", "workflows_used")
FAV_RESERVED = ("全部收藏", "未分组")
os.makedirs(FAV_DIR, exist_ok=True)

# 收藏的索引是「读出来 -> 改 -> 整份写回」，两个请求撞在一起会丢条目
# （并发加栏时验证 8 个只留下 1 个）。所有收藏接口串行执行。
_FAV_LOCK = threading.RLock()


def _fav_serial(fn):
    @functools.wraps(fn)
    def inner(*args, **kwargs):
        with _FAV_LOCK:
            return fn(*args, **kwargs)

    return inner


def _fav_bad_index(reason: str) -> None:
    """索引读坏了：备份一份再说，绝不静默当空数组返回（否则下次收藏会把整份索引覆盖掉）。"""
    bad = FAV_INDEX + ".broken-" + time.strftime("%Y%m%d_%H%M%S")
    try:
        shutil.copy2(FAV_INDEX, bad)
    except Exception:
        bad = FAV_INDEX
    raise HTTPException(500, f"收藏索引读不出来（已备份到 {os.path.basename(bad)}）：{reason}")


def _fav_read() -> List[dict]:
    if not os.path.exists(FAV_INDEX):
        return []
    try:
        with open(FAV_INDEX, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        _fav_bad_index(str(e))
    if isinstance(data, list):
        return data
    if not data:
        return []
    _fav_bad_index("顶层不是数组")
    return []


def _fav_write(items: List[dict]) -> None:
    tmp = FAV_INDEX + "." + uuid.uuid4().hex[:8] + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    os.replace(tmp, FAV_INDEX)


def _fav_dir(item) -> str:
    did = item.get("dir") if isinstance(item, dict) else str(item or "")
    return os.path.join(FAV_DIR, os.path.basename(str(did)))


def _fav_find(fid: str):
    fid = str(fid or "")
    return next((x for x in _fav_read() if x.get("id") == fid or x.get("dir") == fid), None)


def _fav_image(item: dict) -> str:
    name = os.path.basename(str(item.get("image") or item.get("name") or ""))
    folder = _fav_dir(item)
    p = os.path.join(folder, name)
    if os.path.exists(p):
        return p
    # 收藏目录被外部删/改名时不能直接 listdir 崩成 500，交给上层按「图不见了」处理
    if not os.path.isdir(folder):
        return ""
    for fn in os.listdir(folder):
        if fn.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            return os.path.join(folder, fn)
    return ""


def _fav_archive_workflow(prompt_id: str):
    """出图时没带 PNG 内嵌工作流的话，去 out/workflows_used 找同 prompt_id 的存档。"""
    if not prompt_id or not os.path.isdir(FAV_ARCHIVE_DIR):
        return None
    for fn in sorted(os.listdir(FAV_ARCHIVE_DIR), reverse=True):
        if prompt_id not in fn or not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(FAV_ARCHIVE_DIR, fn), "r", encoding="utf-8") as f:
                doc = json.load(f) or {}
        except Exception:
            continue
        if isinstance(doc, dict) and isinstance(doc.get("workflow"), (dict, list)):
            return doc["workflow"]
    return None


FAV_GROUPS = os.path.join(FAV_DIR, "groups.json")
# 每次 promote 都在这登记一条：收藏被移出后，索引里就没这条了，
# 只能靠这份台账认出 uploads 里哪些副本是收藏夹产出的，才敢清理。
FAV_PROMOTED = os.path.join(FAV_DIR, "promoted.json")


def _fav_promoted_read() -> List[dict]:
    if not os.path.exists(FAV_PROMOTED):
        return []
    try:
        with open(FAV_PROMOTED, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
    except Exception:
        return []


def _fav_promoted_write(items: List[dict]) -> None:
    tmp = FAV_PROMOTED + "." + uuid.uuid4().hex[:8] + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    os.replace(tmp, FAV_PROMOTED)


def _fav_promoted_note(file_id: str, path: str, fav_id: str, name: str) -> None:
    reg = [x for x in _fav_promoted_read() if str(x.get("file_id")) != file_id]
    reg.append({"file_id": file_id, "path": path, "fav_id": fav_id, "name": name, "at": time.time()})
    _fav_promoted_write(reg)


def _fav_garbage() -> List[dict]:
    """可清理的 promote 副本：收藏已移出（fav_id 不在索引里）的那些。"""
    live = {str(x.get("id")) for x in _fav_read()}
    out = []
    for x in _fav_promoted_read():
        fid = str(x.get("file_id") or "")
        if not fid:
            continue
        if str(x.get("fav_id") or "") in live:
            continue
        p = str(x.get("path") or "")
        row = _file_row(fid) or {}
        p = p or str(row.get("path") or "")
        size = 0
        if p and os.path.exists(p):
            try:
                size = os.path.getsize(p)
            except OSError:
                size = 0
        out.append({
            "file_id": fid,
            "path": p,
            "name": str(x.get("name") or (row.get("filename") or "")),
            "at": x.get("at") or 0,
            "size": size,
            "gone": not os.path.exists(p) and not bool(row),
        })
    return out


def _fav_groups_read() -> List[str]:
    """收藏栏（分组）的清单，单独存 groups.json，空栏也能留着。"""
    if not os.path.exists(FAV_GROUPS):
        return []
    try:
        with open(FAV_GROUPS, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data = data.get("groups") or []
        return [str(x) for x in data if str(x or "").strip()]
    except Exception:
        return []


def _fav_groups_write(groups: List[str]) -> None:
    tmp = FAV_GROUPS + "." + uuid.uuid4().hex[:8] + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"groups": groups}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, FAV_GROUPS)


@app.get("/api/favorites")
def api_fav_list():
    items = sorted(_fav_read(), key=lambda x: x.get("saved_at") or 0, reverse=True)
    backfilled = False
    for x in items:
        x["group"] = str(x.get("group") or "")
        # 旧收藏索引里没有提示词，读取时从该条的 info.json 惰性补一次，
        # 让收藏搜索能命中提示词正文（补完写回索引，之后不再重复读盘）。
        if "prompt" not in x:
            text = ""
            try:
                p = os.path.join(FAV_DIR, str(x.get("dir") or x.get("id") or ""), "info.json")
                if os.path.exists(p):
                    with open(p, "r", encoding="utf-8") as f:
                        doc = json.load(f) or {}
                    text = str((doc.get("summary") or {}).get("positive") or "")
            except Exception:
                text = ""
            x["prompt"] = text[:4000]
            backfilled = True
    if backfilled:
        try:
            _fav_write(items)
        except Exception:
            pass
    return {"items": items, "total": len(items), "dir": FAV_DIR, "groups": _fav_groups_read()}


@app.post("/api/favorites/group/create")
@_fav_serial
def api_fav_group_create(payload: dict):
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "栏名不能为空")
    if len(name) > 40:
        raise HTTPException(400, "栏名最长 40 个字")
    if name in FAV_RESERVED:
        raise HTTPException(400, f"「{name}」是固定栏名，换一个")
    groups = _fav_groups_read()
    if name not in groups:
        groups.append(name)
        _fav_groups_write(groups)
    return {"ok": True, "groups": groups}


@app.post("/api/favorites/group/rename")
@_fav_serial
def api_fav_group_rename(payload: dict):
    old = str(payload.get("from") or "").strip()
    new = str(payload.get("to") or "").strip()
    if not old or not new:
        raise HTTPException(400, "要给出原来的栏名和新栏名")
    if len(new) > 40:
        raise HTTPException(400, "栏名最长 40 个字")
    if new in FAV_RESERVED:
        raise HTTPException(400, f"「{new}」是固定栏名，换一个")
    groups = _fav_groups_read()
    if old not in groups:
        raise HTTPException(404, "没有这个收藏栏")
    if new != old and new in groups:
        raise HTTPException(400, "已经有同名收藏栏了")
    groups = [new if g == old else g for g in groups]
    _fav_groups_write(groups)
    items = _fav_read()
    touched = 0
    for x in items:
        if str(x.get("group") or "") == old:
            x["group"] = new
            touched += 1
    if touched:
        _fav_write(items)
    return {"ok": True, "groups": groups, "moved": touched}


@app.post("/api/favorites/group/delete")
@_fav_serial
def api_fav_group_delete(payload: dict):
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "要给出要删的栏名")
    if name in FAV_RESERVED:
        raise HTTPException(400, f"「{name}」是固定栏，不能删")
    groups = [g for g in _fav_groups_read() if g != name]
    _fav_groups_write(groups)
    items = _fav_read()
    freed = 0
    for x in items:
        if str(x.get("group") or "") == name:
            x["group"] = ""
            freed += 1
    if freed:
        _fav_write(items)
    return {"ok": True, "groups": groups, "freed": freed}


@app.post("/api/favorites/assign")
@_fav_serial
def api_fav_assign(payload: dict):
    ids = payload.get("ids")
    if not isinstance(ids, list) or not ids:
        ids = [payload.get("id")] if payload.get("id") else []
    ids = [str(x) for x in ids if x]
    if not ids:
        raise HTTPException(400, "没有指定收藏")
    group = str(payload.get("group") or "").strip()
    groups = _fav_groups_read()
    if group and group not in groups:
        groups.append(group)
        _fav_groups_write(groups)
    items = _fav_read()
    moved = []
    for x in items:
        if str(x.get("id")) in ids:
            x["group"] = group
            moved.append(x.get("id"))
    if moved:
        _fav_write(items)
    return {"ok": True, "moved": moved, "group": group, "groups": groups}


@app.post("/api/favorites/promote")
@_fav_serial
def api_fav_promote(payload: dict):
    """把收藏副本「落户」成一条 Open WebUI 文件记录，换出一个 file_id。

    收藏夹里的图不在对话里，没有 file_id；要在大图里圈选重绘、指定该图编辑、
    按这张重画或基于这张重出，都得先把副本登记进对话文件表。

    不再往 uploads 复制一份 —— file 行直接指向收藏目录里的原图
    （Open WebUI 本地存储 get_file 原样返回路径，/api/v1/files/<id>/content 能直接读），
    同一个 file_id 会记在收藏条目上，重复点不会重复登记。
    """
    it = _fav_find(str(payload.get("id") or ""))
    if not it:
        raise HTTPException(404, "没有这张收藏")
    items = _fav_read()
    cur = next((x for x in items if x.get("id") == it.get("id")), None)
    if not cur:
        raise HTTPException(404, "收藏索引里没有这张")
    old_id = str(cur.get("promoted_file_id") or "")
    if old_id:
        row = _file_row(old_id) or {}
        old_path = str(row.get("path") or cur.get("promoted_path") or "")
        # 旧指针如果指向的原图早被移走（文件不存在），不能直接沿用，重新落户到收藏原图
        if row and old_path and os.path.isfile(old_path):
            _fav_promoted_note(old_id, old_path, str(cur.get("id")), str(cur.get("name") or ""))
            return {"ok": True, "file_id": old_id, "existing": True, "name": cur.get("name"), "path": old_path}

    src = _fav_image(it)
    if not src or not os.path.exists(src):
        raise HTTPException(404, "收藏里的图不见了")
    name = str(cur.get("name") or os.path.basename(src))
    new_id = str(uuid.uuid4())
    dst = os.path.abspath(src)
    size = os.path.getsize(dst)
    file_hash = ""
    try:
        h = hashlib.md5()
        with open(dst, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        file_hash = h.hexdigest()
    except Exception:
        file_hash = ""
    con = db()
    try:
        uid = ""
        row = con.execute("SELECT user_id FROM file WHERE user_id IS NOT NULL AND user_id != '' LIMIT 1").fetchone()
        if row:
            uid = row["user_id"]
        meta = {"name": name, "content_type": "image/png", "size": size, "file_hash": file_hash}
        now = int(time.time())
        con.execute(
            "INSERT INTO file (id, user_id, filename, meta, created_at, hash, data, updated_at, path)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (new_id, uid, name, json.dumps(meta, ensure_ascii=False), now, None, "{}", now, dst),
        )
        con.commit()
    finally:
        con.close()
    cur["promoted_file_id"] = new_id
    cur["promoted_path"] = dst
    _fav_write(items)
    _fav_promoted_note(new_id, dst, str(cur.get("id")), name)
    return {"ok": True, "file_id": new_id, "existing": False, "name": name, "path": dst}


@app.get("/api/favorites/garbage")
def api_fav_garbage():
    """还没被清理的 promote 副本（收藏已经移出的那些）。只统计，不动手。"""
    rows = _fav_garbage()
    return {
        "ok": True,
        "count": len(rows),
        "bytes": sum(int(r.get("size") or 0) for r in rows),
        "files": rows,
    }


@app.post("/api/favorites/garbage/clean")
@_fav_serial
def api_fav_garbage_clean(payload: dict):
    """清理动作：删 uploads 文件 + file 表记录 + 台账条目。

    只碰台账里登记过、且对应收藏已经不在索引里的副本；
    还在收藏里的 promote 缓存一律跳过，正在编辑用的图不会被删。
    """
    only = payload.get("ids")
    pick = {str(x) for x in only} if isinstance(only, list) and only else None
    live = {str(x.get("id")) for x in _fav_read()}
    reg = _fav_promoted_read()
    keep, removed, freed = [], [], 0
    con = db()
    try:
        for x in reg:
            fid = str(x.get("file_id") or "")
            if not fid:
                continue
            if str(x.get("fav_id") or "") in live:
                keep.append(x)
                continue
            if pick is not None and fid not in pick:
                keep.append(x)
                continue
            p = str(x.get("path") or "")
            row = None
            try:
                row = con.execute("SELECT path FROM file WHERE id=?", (fid,)).fetchone()
            except Exception:
                row = None
            p = p or (row["path"] if row else "")
            if p and os.path.exists(p):
                try:
                    freed += os.path.getsize(p)
                except OSError:
                    pass
                try:
                    os.remove(p)
                except OSError:
                    pass
            try:
                con.execute("DELETE FROM file WHERE id=?", (fid,))
            except Exception:
                pass
            removed.append(fid)
        con.commit()
    finally:
        con.close()
    _fav_promoted_write(keep)
    return {"ok": True, "removed": removed, "count": len(removed), "freed": freed, "left": len(keep)}


@app.post("/api/favorites/note")
@_fav_serial
def api_fav_note(payload: dict):
    """给收藏写/清备注，索引和 info.json 两处一起改。"""
    fid = str(payload.get("id") or "")
    text = str(payload.get("note") or "").strip()
    if len(text) > 200:
        raise HTTPException(400, "备注最长 200 字")
    items = _fav_read()
    cur = next((x for x in items if str(x.get("id")) == fid), None)
    if not cur:
        raise HTTPException(404, "没有这张收藏")
    cur["note"] = text
    _fav_write(items)
    p = os.path.join(_fav_dir(cur), "info.json")
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                doc = json.load(f) or {}
            doc["note"] = text
            with open(p, "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False, indent=1)
        except Exception:
            pass
    return {"ok": True, "id": fid, "note": text}


@app.get("/api/favorites/status")
def api_fav_status(file_id: str):
    it = next((x for x in _fav_read() if x.get("source_file_id") == file_id), None)
    return {"favorited": bool(it), "id": (it or {}).get("id") or ""}


@app.post("/api/favorites/add")
@_fav_serial
def api_fav_add(payload: dict):
    fid = str(payload.get("file_id") or "")
    row = _file_row(fid)
    src = (row or {}).get("path") or ""
    if not row or not src or not os.path.exists(src):
        raise HTTPException(404, "原图不在了，没法收藏")
    items = _fav_read()
    old = next((x for x in items if x.get("source_file_id") == fid), None)
    if old:
        return {"ok": True, "item": old, "existing": True}

    info = _png_info(src)
    data = (_j(row["meta"], {}) or {}).get("data") or {}
    summary = summarize(info.get("workflow") or {})
    panel = data.get("panel") or {}
    prompt_id = data.get("prompt_id") or ""
    name = row["filename"] or os.path.basename(src)
    now = time.time()
    fav_id = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
    folder = os.path.join(FAV_DIR, fav_id)
    os.makedirs(folder, exist_ok=True)
    image_name = os.path.basename(name) or ("image" + (os.path.splitext(src)[1] or ".png"))
    shutil.copy2(src, os.path.join(folder, image_name))

    wf = info.get("workflow")
    wf_from = "png" if wf else ""
    if not wf:
        wf = _fav_archive_workflow(prompt_id)
        wf_from = "archive" if wf else ""
    if wf:
        with open(os.path.join(folder, "workflow.json"), "w", encoding="utf-8") as f:
            json.dump(wf, f, ensure_ascii=False, indent=1)

    note = str(payload.get("note") or "")
    info_doc = {
        "id": fav_id,
        "name": name,
        "image": image_name,
        "saved_at": now,
        "note": note,
        "source_file_id": fid,
        "source_path": src,
        "chat_id": data.get("chat_id") or "",
        "message_id": data.get("message_id") or "",
        "prompt_id": prompt_id,
        "created": row["created_at"],
        "width": info.get("width"),
        "height": info.get("height"),
        "bytes": os.path.getsize(src),
        "panel": panel or None,
        "summary": summary,
        "workflow_from": wf_from,
        "workflow_saved": bool(wf),
    }
    with open(os.path.join(folder, "info.json"), "w", encoding="utf-8") as f:
        json.dump(info_doc, f, ensure_ascii=False, indent=1)

    def _lv(pn):
        if pn.get("entry") and pn.get("entry") != "draw":
            return "未注入（" + str(pn.get("entry_label") or pn.get("entry")) + "）"
        if pn.get("realism_on") is False:
            return "已关闭"
        return " / ".join([str(pn.get("render_label") or "自动"), str(pn.get("face_label") or "自动")])

    item = {
        "id": fav_id,
        "dir": fav_id,
        "name": name,
        "image": image_name,
        "saved_at": now,
        "note": note,
        "source_file_id": fid,
        "source_path": src,
        "chat_id": data.get("chat_id") or "",
        "created": row["created_at"],
        "width": info.get("width"),
        "height": info.get("height"),
        "bytes": info_doc["bytes"],
        "entry": panel.get("entry") or "",
        "entry_label": panel.get("entry_label") or "",
        "preset": panel.get("preset") or "",
        "levels": _lv(panel) if panel else "",
        "base": summary.get("checkpoint") or "",
        "prompt": str(summary.get("positive") or "")[:4000],
        "prompt_id": prompt_id,
        "has_workflow": bool(wf),
        "workflow_from": wf_from,
    }
    items.append(item)
    _fav_write(items)
    return {"ok": True, "item": item, "existing": False}


@app.post("/api/favorites/remove")
@_fav_serial
def api_fav_remove(payload: dict):
    ids = payload.get("ids")
    if not isinstance(ids, list) or not ids:
        ids = [payload.get("id")] if payload.get("id") else []
    ids = [str(x) for x in ids if x]
    if not ids:
        raise HTTPException(400, "没有指定要移出的收藏")
    items = _fav_read()
    keep, gone = [], []
    for x in items:
        if str(x.get("id")) in ids:
            gone.append(x.get("id"))
            shutil.rmtree(_fav_dir(x), ignore_errors=True)
            thumb = os.path.join(CACHE_DIR, "fav_" + str(x.get("id")) + ".jpg")
            if os.path.exists(thumb):
                try:
                    os.remove(thumb)
                except OSError:
                    pass
        else:
            keep.append(x)
    if len(keep) != len(items):
        _fav_write(keep)
    return {"ok": True, "removed": gone}


@app.get("/api/favorites/thumb")
def api_fav_thumb(id: str):
    it = _fav_find(id)
    if not it:
        raise HTTPException(404, "没有这张收藏")
    p = _fav_image(it)
    if not p or not os.path.exists(p):
        raise HTTPException(404, "收藏里的图不见了")
    return FileResponse(_thumb_path("fav_" + str(it["id"]), p), media_type="image/jpeg",
                        headers={"Cache-Control": "max-age=3600"})


@app.get("/api/favorites/full")
def api_fav_full(id: str):
    it = _fav_find(id)
    p = _fav_image(it) if it else ""
    if not p or not os.path.exists(p):
        raise HTTPException(404, "收藏里的图不见了")
    ext = os.path.splitext(p)[1].lower()
    media = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(ext, "image/png")
    return FileResponse(p, media_type=media, headers={"Cache-Control": "max-age=600"})


@app.get("/api/favorites/info")
def api_fav_info(id: str):
    it = _fav_find(id)
    if not it:
        raise HTTPException(404, "没有这张收藏")
    p = os.path.join(_fav_dir(it), "info.json")
    if not os.path.exists(p):
        return {"file": it, "note": it.get("note") or ""}
    with open(p, "r", encoding="utf-8") as f:
        doc = json.load(f)
    # 备注在索引里也有，老副本的 info.json 没这个键时补上，别让详情显示成空
    if isinstance(doc, dict) and "note" not in doc:
        doc["note"] = it.get("note") or ""
    # 老收藏的 summary 是旧解析器算的（不认分块细化节点），有 workflow.json 就按新解析器补算
    try:
        if isinstance(doc, dict) and isinstance(doc.get("summary"), dict) and "tiled_refine" not in doc["summary"]:
            wp = os.path.join(_fav_dir(it), "workflow.json")
            if os.path.exists(wp):
                with open(wp, "r", encoding="utf-8") as wfp:
                    wf = json.load(wfp) or {}
                if isinstance(wf, dict) and wf:
                    doc["summary"] = summarize(wf)
    except Exception:
        pass
    return doc


@app.get("/api/favorites/workflow")
def api_fav_workflow(id: str):
    it = _fav_find(id)
    if not it:
        raise HTTPException(404, "没有这张收藏")
    p = os.path.join(_fav_dir(it), "workflow.json")
    if not os.path.exists(p):
        raise HTTPException(404, "这张收藏没有工作流")
    return FileResponse(p, media_type="application/json")


@app.post("/api/favorites/open")
def api_fav_open(payload: dict):
    fid = str(payload.get("id") or "")
    part = str(payload.get("part") or "folder")
    it = _fav_find(fid) if fid else None
    if not it:
        if part == "folder":
            subprocess.Popen(["explorer", os.path.normpath(FAV_DIR)])
            return {"ok": True, "path": FAV_DIR}
        raise HTTPException(404, "没有这张收藏")
    folder = _fav_dir(it)
    part = str(payload.get("part") or "folder")
    names = {"image": it.get("image") or it.get("name"), "info": "info.json", "workflow": "workflow.json"}
    target = os.path.join(folder, os.path.basename(str(names.get(part) or ""))) if part in names else folder
    if part != "folder" and os.path.exists(target):
        subprocess.Popen(["explorer", "/select,", os.path.normpath(target)])
    else:
        subprocess.Popen(["explorer", os.path.normpath(folder)])
    return {"ok": True, "path": target if os.path.exists(target) else folder}


@app.post("/api/open")
def api_open(payload: dict):
    fid = payload.get("file_id") or ""
    row = _file_row(fid)
    if not row or not os.path.exists(row.get("path") or ""):
        raise HTTPException(404, "not found")
    subprocess.Popen(["explorer", "/select,", os.path.normpath(row["path"])])
    return {"ok": True, "path": row["path"]}


@app.post("/api/delete")
def api_delete(payload: dict):
    ids = payload.get("file_ids") or []
    if not isinstance(ids, list):
        raise HTTPException(400, "file_ids must be a list")
    con = db()
    done, bychat = [], {}
    try:
        for fid in ids:
            row = con.execute("SELECT id, path, meta FROM file WHERE id=?", (fid,)).fetchone()
            chat_id = ""
            if row:
                chat_id = ((_j(row["meta"], {}) or {}).get("data") or {}).get("chat_id") or ""
                path = row["path"] or ""
                con.execute("DELETE FROM file WHERE id=?", (fid,))
                con.commit()
                if path and os.path.exists(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
            if not chat_id:
                m = con.execute("SELECT chat_id FROM chat_message WHERE files LIKE ?", ("%" + fid + "%",)).fetchone()
                chat_id = m["chat_id"] if m else ""
            thumb = os.path.join(CACHE_DIR, f"{fid}.jpg")
            if os.path.exists(thumb):
                try:
                    os.remove(thumb)
                except OSError:
                    pass
            if chat_id:
                bychat.setdefault(chat_id, []).append(fid)
            done.append(fid)
    finally:
        con.close()
    for cid, fids in bychat.items():
        _patch_chat(cid, fids)
    return {"deleted": done, "count": len(done)}


@app.post("/api/mask")
def api_mask(payload: dict):
    """收前端在图上涂的遮罩（PNG dataURL，涂过的地方是透明），存成 ComfyUI 认的遮罩图。

    ComfyUI 的 LoadImage 只把 alpha 当遮罩，所以这里是「涂过 = 透明」，
    和 tools/comfy_flow.py 里 _mask_png 的约定一致。
    """
    fid = str(payload.get("file_id") or "")
    data_url = str(payload.get("png") or "")
    row = _file_row(fid)
    if not row or not os.path.exists(row.get("path") or ""):
        raise HTTPException(404, "原图不在了，可能已经被删掉")
    m = re.match(r"^data:image/png;base64,(.+)$", data_url, re.S)
    if not m:
        raise HTTPException(400, "遮罩数据不对")
    try:
        from PIL import Image, ImageFilter

        raw = base64.b64decode(m.group(1))
        img = Image.open(io.BytesIO(raw)).convert("RGBA")
        with Image.open(row["path"]) as src:
            w0, h0 = src.size
    except Exception as e:
        raise HTTPException(400, f"读不出遮罩：{e}")

    if img.size != (w0, h0):
        img = img.resize((w0, h0), Image.NEAREST)

    alpha = img.split()[-1]
    painted = alpha.histogram()[0]  # alpha == 0 的像素数 = 涂过的面积
    ratio = painted / float(w0 * h0)
    if ratio < 0.0002:
        raise HTTPException(400, "还没涂到东西")
    if ratio > 0.92:
        raise HTTPException(400, "几乎整张都涂了，这样等于整张重画，用“图生图”更合适")

    stem = os.path.splitext(row["filename"] or "img")[0]
    stamp = int(time.time())
    name = f"mask_{stem}_{stamp}.png"
    out_path = os.path.join(MASK_DIR, name)

    want_snap = bool(payload.get("snap"))
    try:
        feather_value = payload.get("feather")
        feather_px = None if feather_value is None else max(0, min(300, int(round(float(feather_value)))))
    except (TypeError, ValueError):
        feather_px = None
    snapped = False
    snap_msg = ""

    # 大面积粗框/粗涂：用 SAM 把范围吸附到物体真实轮廓；小笔触不吸附。
    if want_snap and ratio >= SNAP_MIN_RATIO and os.path.exists(COMFY_PY) and os.path.exists(SAM_WORKER):
        raw_path = os.path.join(MASK_DIR, f"_raw_{stem}_{stamp}.png")
        try:
            img.save(raw_path)
            proc = subprocess.run(
                [
                    COMFY_PY,
                    SAM_WORKER,
                    "--image",
                    row["path"],
                    "--mask",
                    raw_path,
                    "--out",
                    out_path,
                ],
                capture_output=True,
                text=True,
                timeout=300,
                encoding="utf-8",
                errors="ignore",
            )
            line = next(
                (ln for ln in reversed((proc.stdout or "").splitlines()) if "SAM_RESULT" in ln),
                "",
            )
            sam_ok = False
            if proc.returncode == 0 and line:
                try:
                    payload = json.loads(line.split("SAM_RESULT", 1)[1].strip())
                    sam_ok = bool(payload.get("ok")) and os.path.exists(out_path)
                except Exception:
                    sam_ok = False
            if sam_ok:
                snapped = True
                try:
                    with Image.open(out_path) as sm:
                        sa = sm.convert("RGBA").split()[-1]
                        sm_rgba = Image.new("RGBA", (w0, h0), (255, 255, 255, 255))
                        sm_rgba.putalpha(sa.filter(ImageFilter.GaussianBlur(1.5)))
                        sm_rgba.save(out_path)
                except Exception:
                    pass
            else:
                snap_msg = (proc.stderr or proc.stdout or "SAM 分割失败")[-300:]
        except subprocess.TimeoutExpired:
            snap_msg = "SAM 分割超时"
        except Exception as e:
            snap_msg = str(e)[:300]
        finally:
            try:
                if os.path.exists(raw_path):
                    os.remove(raw_path)
            except OSError:
                pass

    if not snapped:
        # 新前端会把“柔边范围”作为独立参数保存；旧客户端没传时保留 2px 抗锯齿柔化。
        if feather_px is None:
            img.putalpha(alpha.filter(ImageFilter.GaussianBlur(2)))
        img.save(out_path)

    sidecar_path = out_path + ".json"
    try:
        with open(sidecar_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "feather": feather_px if feather_px is not None else "auto",
                    "source": "comfyui-gallery-mask",
                    "snapped": snapped,
                    "updated_at": time.time(),
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
    except OSError:
        sidecar_path = ""

    return {
        "path": out_path,
        "name": name,
        "ratio": round(ratio, 4),
        "width": w0,
        "height": h0,
        "snapped": snapped,
        "snap_message": snap_msg,
        "feather": feather_px,
        "settings_path": sidecar_path,
    }


# ---------------------------------------------------------------- 输入栏预设

PRESET_KEYS = {
    "base", "baseKind", "baseFamily", "loraMode", "loras", "manualPins",
    "hiresMode", "hiresScale", "width", "height",
    # 「真人程度」整组：开关 + 三档（只在研究对齐过的底模上生效，但存进预设便于整套切换）
    "realismOn", "renderLevel", "faceLevel", "characterMode",
}
PRESET_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def _clean_preset_name(name, fallback: str = "未命名预设") -> str:
    text = str(name or "").strip()
    text = re.sub(r"[\r\n\t]+", " ", text)
    text = re.sub(r'[\\/:*?"<>|]+', "_", text)
    text = text.strip(" .")
    text = (text[:80].strip(" .") or fallback).strip() or fallback
    # Windows 保留设备名不能作为文件名。
    if re.fullmatch(r"(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", text):
        text += "_"
    return text


def _preset_named_path(name: str) -> str:
    return os.path.join(PRESET_DIR, f"{_clean_preset_name(name)}.json")


def _same_path(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _iter_preset_paths():
    for filename in os.listdir(PRESET_DIR):
        if filename.lower().endswith(".json"):
            yield os.path.join(PRESET_DIR, filename)


def _read_preset_file(path: str):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return None
        stem = os.path.splitext(os.path.basename(path))[0]
        data.setdefault("id", stem)
        data.setdefault("name", stem)
        data.setdefault("settings", {})
        data.setdefault("pinned", False)
        data.setdefault("created_at", 0)
        data.setdefault("updated_at", 0)
        data.setdefault("pinned_at", 0)
        try:
            created_at = float(data.get("created_at") or 0)
        except (TypeError, ValueError):
            created_at = 0
        if created_at <= 0:
            try:
                created_at = os.path.getctime(path)
            except OSError:
                created_at = time.time()
            data["created_at"] = created_at
        return data
    except (OSError, json.JSONDecodeError):
        return None


def _unique_preset_path(name: str, exclude_path: str | None = None):
    base = _clean_preset_name(name)
    candidate = base
    index = 2
    while True:
        path = os.path.join(PRESET_DIR, f"{candidate}.json")
        if not os.path.exists(path) or _same_path(path, exclude_path):
            return path, candidate
        suffix = f" ({index})"
        candidate = f"{base[:80 - len(suffix)]}{suffix}"
        index += 1


def _atomic_write_preset(path: str, data: dict):
    tmp = os.path.join(PRESET_DIR, f".{os.path.basename(path)}.{uuid.uuid4().hex}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _persist_preset(data: dict, old_path: str | None = None, collision: str = "error") -> str:
    data["name"] = _clean_preset_name(data.get("name"))
    target = _preset_named_path(data["name"])

    if os.path.exists(target) and not _same_path(target, old_path):
        if collision == "suffix":
            target, final_name = _unique_preset_path(data["name"], old_path)
            data["name"] = final_name
        else:
            raise HTTPException(
                status_code=409,
                detail=f"已存在同名预设文件：{os.path.basename(target)}",
            )

    if old_path and os.path.exists(old_path):
        if _same_path(old_path, target):
            if os.path.basename(old_path) == os.path.basename(target):
                _atomic_write_preset(target, data)
            else:
                # Windows 大小写改名时，直接 replace 可能保留旧文件名大小写，
                # 先把旧文件挪开，再写入目标名。
                backup = old_path + f".rename-{uuid.uuid4().hex}.old"
                os.replace(old_path, backup)
                _atomic_write_preset(target, data)
                try:
                    os.remove(backup)
                except OSError:
                    pass
        else:
            _atomic_write_preset(target, data)
            os.remove(old_path)
    else:
        _atomic_write_preset(target, data)
    return target


def _sync_preset_filename(path: str, data: dict):
    """让页面名称、JSON 内 name 和磁盘文件名保持一致。

    旧版本文件名是 <id>.json：识别为历史文件并按内部 name 改名。
    其它情况下如果用户直接在文件夹里改了文件名，则以文件名为准同步回 JSON。
    """
    stem = os.path.splitext(os.path.basename(path))[0]
    preset_id = str(data.get("id") or "")
    internal_name = str(data.get("name") or "")

    if stem != internal_name:
        if preset_id and stem == preset_id and internal_name:
            desired_name = internal_name
        else:
            desired_name = stem
    else:
        desired_name = internal_name or stem

    desired_name = _clean_preset_name(desired_name, stem)
    data["name"] = desired_name
    target = _preset_named_path(desired_name)

    if str(data.get("name")) != internal_name or not _same_path(path, target):
        path = _persist_preset(data, old_path=path, collision="suffix")
    return path, data


def _find_preset(preset_id: str):
    pid = str(preset_id or "").strip()
    if not pid:
        return None, None
    for path in _iter_preset_paths():
        data = _read_preset_file(path)
        if data and str(data.get("id") or "") == pid:
            return path, data
    return None, None


def _preset_summary_item(data: dict, path: str | None = None) -> dict:
    created_at = data.get("created_at", 0) or 0
    if not created_at and path:
        # 早期预设文件没写 created_at，用文件时间兜底，避免列表里显示“无时间”。
        try:
            created_at = os.path.getmtime(path)
        except OSError:
            created_at = 0
    return {
        "id": data.get("id"),
        "name": data.get("name"),
        "file_name": os.path.basename(path) if path else f"{data.get('name')}.json",
        "settings": data.get("settings") if isinstance(data.get("settings"), dict) else {},
        "pinned": bool(data.get("pinned")),
        "project": _preset_project_id(data),
        "created_at": created_at,
        "updated_at": data.get("updated_at", 0),
        "pinned_at": data.get("pinned_at", 0),
    }


# ---------------------------------------------------------------- 预设「项目」
# 项目只是一层分类标签：预设文件仍然平铺在 PRESET_DIR 里（文件名即代号），
# 靠预设文件里的 project 字段挂到某个项目上，所以不涉及子目录、也不会互相嵌套。

PRESET_PROJECTS_PATH = os.path.join(HERE, "data", "preset_projects.json")


def _clean_project_name(name, fallback: str = "") -> str:
    text = str(name or "").strip()
    text = re.sub(r"[\r\n\t]+", " ", text)
    text = re.sub(r"\s{2,}", " ", text).strip(" .")
    return text[:40].strip() or fallback


def _read_projects() -> list:
    try:
        with open(PRESET_PROJECTS_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []
    items = raw.get("projects") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("id") or "").strip()
        name = _clean_project_name(item.get("name"), "")
        if not pid or not name:
            continue
        out.append({
            "id": pid,
            "name": name,
            "pinned": bool(item.get("pinned")),
            "created_at": float(item.get("created_at") or 0),
            "pinned_at": float(item.get("pinned_at") or 0),
        })
    return out


def _write_projects(items: list):
    os.makedirs(os.path.dirname(PRESET_PROJECTS_PATH), exist_ok=True)
    tmp = PRESET_PROJECTS_PATH + f".{uuid.uuid4().hex}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"projects": items}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PRESET_PROJECTS_PATH)


def _preset_project_id(data: dict) -> str:
    return str((data or {}).get("project") or "").strip()


def _project_exists(project_id: str) -> bool:
    if not project_id:
        return False
    return any(p["id"] == project_id for p in _read_projects())


@app.get("/api/presets")
def api_presets():
    lora_names, base_names = _model_name_sets()
    aliases = _read_aliases().get("aliases", {})
    items = []
    for path in _iter_preset_paths():
        data = _read_preset_file(path)
        if not data or not data.get("id"):
            continue
        try:
            path, data = _sync_preset_filename(path, data)
        except (OSError, HTTPException):
            # 文件夹中的临时占用/重名冲突不应让整个列表打不开。
            pass
        item = _preset_summary_item(data, path)
        try:
            item["resource"] = annotate_preset_settings(
                item.get("settings") or {}, lora_names, base_names, aliases
            )
        except Exception:
            item["resource"] = {"loras": [], "base": None}
        items.append(item)
    # 置顶仍分组；组内统一按创建时间倒序，避免重命名/更新设置导致位置跳动。
    items.sort(
        key=lambda x: (
            1 if x["pinned"] else 0,
            float(x.get("created_at") or 0),
        ),
        reverse=True,
    )
    projects = _read_projects()
    projects.sort(
        key=lambda x: (
            1 if x["pinned"] else 0,
            float(x.get("created_at") or 0),
        ),
        reverse=True,
    )
    return {"presets": items, "projects": projects, "dir": PRESET_DIR}


@app.post("/api/presets/save")
def api_preset_save(payload: dict):
    payload = payload if isinstance(payload, dict) else {}
    now = time.time()
    preset_id = str(payload.get("id") or "").strip()
    old_path = None
    existing = None

    if preset_id:
        old_path, existing = _find_preset(preset_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="预设不存在")
    else:
        preset_id = f"p_{int(now * 1000)}_{uuid.uuid4().hex[:8]}"

    raw_settings = payload.get("settings") if isinstance(payload.get("settings"), dict) else {}
    settings = {k: raw_settings[k] for k in PRESET_KEYS if k in raw_settings}
    if not isinstance(settings.get("loras"), list):
        settings["loras"] = []
    if "manualPins" in settings and not isinstance(settings["manualPins"], list):
        settings["manualPins"] = []
    # 放大方式三档都要能落盘——以前只认 pixel / latent，把「细化保笔触」(refine) 直接删了，
    # 于是存完预设再打开详情/应用，档位就悄悄退回按家族默认解释。
    if settings.get("hiresMode") not in ("pixel", "latent", "refine"):
        settings.pop("hiresMode", None)

    if existing:
        existing["name"] = _clean_preset_name(payload.get("name"), existing.get("name"))
        existing["settings"] = settings
        existing["updated_at"] = now
        data = existing
    else:
        project_id = str(payload.get("project") or "").strip()
        if project_id and not _project_exists(project_id):
            project_id = ""
        data = {
            "id": preset_id,
            "name": _clean_preset_name(payload.get("name")),
            "settings": settings,
            "pinned": False,
            "project": project_id,
            "created_at": now,
            "updated_at": now,
            "pinned_at": 0,
        }
    path = _persist_preset(data, old_path=old_path, collision="suffix")
    return {"ok": True, "preset": _preset_summary_item(data, path), "path": path}


@app.post("/api/presets/rename")
def api_preset_rename(payload: dict):
    payload = payload if isinstance(payload, dict) else {}
    preset_id = str(payload.get("id") or "")
    old_path, data = _find_preset(preset_id)
    if not data or not old_path:
        raise HTTPException(status_code=404, detail="预设不存在")
    data["name"] = _clean_preset_name(payload.get("name"), data.get("name"))
    data["updated_at"] = time.time()
    path = _persist_preset(data, old_path=old_path, collision="error")
    return {"ok": True, "preset": _preset_summary_item(data, path), "path": path}


@app.post("/api/presets/pin")
def api_preset_pin(payload: dict):
    payload = payload if isinstance(payload, dict) else {}
    preset_id = str(payload.get("id") or "")
    old_path, data = _find_preset(preset_id)
    if not data or not old_path:
        raise HTTPException(status_code=404, detail="预设不存在")
    pinned = bool(payload.get("pinned"))
    data["pinned"] = pinned
    data["pinned_at"] = time.time() if pinned else 0
    data["updated_at"] = time.time()
    path = _persist_preset(data, old_path=old_path, collision="error")
    return {"ok": True, "preset": _preset_summary_item(data, path), "path": path}


@app.post("/api/presets/delete")
def api_preset_delete(payload: dict):
    preset_id = str((payload or {}).get("id") or "")
    path, data = _find_preset(preset_id)
    if not path:
        raise HTTPException(status_code=404, detail="预设不存在")
    os.remove(path)
    return {"ok": True, "id": preset_id}


@app.post("/api/presets/open-folder")
def api_preset_open_folder():
    try:
        if os.name == "nt":
            os.startfile(PRESET_DIR)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", PRESET_DIR])
        else:
            subprocess.Popen(["xdg-open", PRESET_DIR])
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"无法打开文件夹：{e}")
    return {"ok": True, "path": PRESET_DIR}


@app.post("/api/presets/projects/create")
def api_project_create(payload: dict):
    payload = payload if isinstance(payload, dict) else {}
    name = _clean_project_name(payload.get("name"))
    if not name:
        raise HTTPException(status_code=400, detail="项目名不能为空")
    projects = _read_projects()
    if any(p["name"] == name for p in projects):
        raise HTTPException(status_code=409, detail=f"已有同名项目：{name}")
    now = time.time()
    item = {
        "id": f"pr_{int(now * 1000)}_{uuid.uuid4().hex[:6]}",
        "name": name,
        "pinned": False,
        "created_at": now,
        "pinned_at": 0,
    }
    projects.append(item)
    _write_projects(projects)
    return {"ok": True, "project": item}


@app.post("/api/presets/projects/rename")
def api_project_rename(payload: dict):
    payload = payload if isinstance(payload, dict) else {}
    project_id = str(payload.get("id") or "").strip()
    name = _clean_project_name(payload.get("name"))
    if not name:
        raise HTTPException(status_code=400, detail="项目名不能为空")
    projects = _read_projects()
    target = next((p for p in projects if p["id"] == project_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="项目不存在")
    if any(p["id"] != project_id and p["name"] == name for p in projects):
        raise HTTPException(status_code=409, detail=f"已有同名项目：{name}")
    target["name"] = name
    _write_projects(projects)
    return {"ok": True, "project": target}


@app.post("/api/presets/projects/pin")
def api_project_pin(payload: dict):
    payload = payload if isinstance(payload, dict) else {}
    project_id = str(payload.get("id") or "").strip()
    projects = _read_projects()
    target = next((p for p in projects if p["id"] == project_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="项目不存在")
    pinned = bool(payload.get("pinned"))
    target["pinned"] = pinned
    target["pinned_at"] = time.time() if pinned else 0
    _write_projects(projects)
    return {"ok": True, "project": target}


@app.post("/api/presets/projects/delete")
def api_project_delete(payload: dict):
    """删项目不删预设：里面的预设回到普通区，避免误删一堆调好的参数。"""
    payload = payload if isinstance(payload, dict) else {}
    project_id = str(payload.get("id") or "").strip()
    projects = _read_projects()
    target = next((p for p in projects if p["id"] == project_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="项目不存在")
    moved = 0
    for path in list(_iter_preset_paths()):
        data = _read_preset_file(path)
        if not data or _preset_project_id(data) != project_id:
            continue
        data["project"] = ""
        data["updated_at"] = time.time()
        try:
            _persist_preset(data, old_path=path, collision="error")
            moved += 1
        except (OSError, HTTPException):
            pass
    _write_projects([p for p in projects if p["id"] != project_id])
    return {"ok": True, "id": project_id, "presets_moved": moved, "name": target["name"]}


@app.post("/api/presets/projects/move")
def api_preset_move(payload: dict):
    """把预设移进项目（project 传空串即移回普通区）。"""
    payload = payload if isinstance(payload, dict) else {}
    preset_id = str(payload.get("id") or "").strip()
    project_id = str(payload.get("project") or "").strip()
    if project_id and not _project_exists(project_id):
        raise HTTPException(status_code=404, detail="项目不存在")
    path, data = _find_preset(preset_id)
    if not data or not path:
        raise HTTPException(status_code=404, detail="预设不存在")
    data["project"] = project_id
    data["updated_at"] = time.time()
    new_path = _persist_preset(data, old_path=path, collision="error")
    return {"ok": True, "preset": _preset_summary_item(data, new_path), "path": new_path}


@app.get("/api/progress")
def api_progress():
    """输入栏上方进度条的数据源：现在到底在干什么。

    只读本地任务文件（out/jobs/*.json，出图链路里本来就会写）+ 问一次 ComfyUI 队列，
    不调用任何模型，几百毫秒就能返回。
    """
    now = time.time()
    job = None
    # 优先读写入端维护的指针文件（out/jobs/current.json），只读一个 JSON。
    # 以前这里 listdir + 把 278 个 job 全 parse 一遍，而前端每 700 ms 就调一次。
    try:
        with open(os.path.join(JOB_DIR, "current.json"), "r", encoding="utf-8") as fp:
            job = json.load(fp)
    except Exception:
        job = None
    if not job:
        # 兜底：指针还没生成（旧版本刚升级、或被清理）时才扫目录。
        try:
            best = 0.0
            for name in os.listdir(JOB_DIR):
                if not name.endswith(".json"):
                    continue
                try:
                    with open(os.path.join(JOB_DIR, name), "r", encoding="utf-8") as fp:
                        data = json.load(fp)
                except Exception:
                    continue
                ts = float(data.get("updated_at") or 0)
                if ts > best:
                    best, job = ts, data
        except Exception:
            job = None
    try:
        if job and now - float(job.get("updated_at") or 0) > 900:
            job = None
    except Exception:
        job = None

    running, pending = [], []
    try:
        raw = urllib.request.urlopen(COMFY_URL + "/queue", timeout=3).read().decode("utf-8")
        q = json.loads(raw)
        running = [str(x[1]) for x in (q.get("queue_running") or []) if isinstance(x, list) and len(x) > 1]
        pending = [str(x[1]) for x in (q.get("queue_pending") or []) if isinstance(x, list) and len(x) > 1]
    except Exception:
        pass

    return {"now": now, "job": job, "running": running, "pending": pending}


@app.get("/health")
def health():
    return {
        "ok": True,
        "db": os.path.exists(DB_PATH),
        "mask_dir": os.path.isdir(MASK_DIR),
        "preset_dir": os.path.isdir(PRESET_DIR),
    }


@app.get("/api/ctx_usage")
def api_ctx_usage(chat_id: str = ""):
    """输入栏「上下文 xx%」药丸的数据源。

    过滤器 comfy_context_trim 在每次请求真正发给本地模型之前，按最终 messages+tools 调
    llama-server /tokenize 得到真实 token 数，写到 out/ctx_usage.json（只保留最近一次请求）。
    这里只读那一个 JSON：chat_id 对不上（或新对话还没发过请求）时 found=False。
    """
    rec = {}
    try:
        with open(CTX_USAGE_PATH, "r", encoding="utf-8") as fp:
            loaded = json.load(fp)
        if isinstance(loaded, dict):
            rec = loaded
    except Exception:
        rec = {}
    cid = str(chat_id or "").strip()
    # 优先读本会话自己那一档（by_chat），没有才退回顶层 last 记录。
    by_chat = rec.get("by_chat") if isinstance(rec.get("by_chat"), dict) else {}
    mine = by_chat.get(cid) if cid else None
    if isinstance(mine, dict):
        rec = mine
    found = bool(rec) and bool(cid) and str(rec.get("chat_id") or "") == cid
    if not found:
        rec = {}
    tokens = int(rec.get("tokens") or 0)
    limit = int(rec.get("limit") or 32768)
    percent = round(100.0 * tokens / limit, 1) if (limit > 0 and tokens > 0) else 0.0
    return {
        "found": found,
        "chat_id": cid,
        "tokens": tokens,
        "limit": limit,
        "percent": percent,
        "method": str(rec.get("method") or ""),
        "messages": int(rec.get("messages") or 0),
        "updated_at": float(rec.get("updated_at") or 0),
    }


_NO_CACHE = {"Cache-Control": "no-cache, no-store, must-revalidate", "Pragma": "no-cache"}


@app.get("/gallery.js")
def gallery_js():
    return FileResponse(
        os.path.join(ASSET_DIR, "gallery.js"),
        media_type="application/javascript",
        headers=_NO_CACHE,
    )


@app.get("/gallery.css")
def gallery_css():
    return FileResponse(
        os.path.join(ASSET_DIR, "gallery.css"), media_type="text/css", headers=_NO_CACHE
    )


@app.get("/model-picker.js")
def model_picker_js():
    return FileResponse(
        os.path.join(ASSET_DIR, "model-picker.js"),
        media_type="application/javascript",
        headers=_NO_CACHE,
    )


@app.get("/model-picker.css")
def model_picker_css():
    return FileResponse(
        os.path.join(ASSET_DIR, "model-picker.css"), media_type="text/css", headers=_NO_CACHE
    )


@app.get("/security-guard.js")
def security_guard_js():
    return FileResponse(
        os.path.join(ASSET_DIR, "security-guard.js"),
        media_type="application/javascript",
        headers=_NO_CACHE,
    )


@app.get("/ctx-meter.js")
def ctx_meter_js():
    """输入栏「上下文 xx%」药丸脚本，轮询 /api/ctx_usage。"""
    return FileResponse(
        os.path.join(ASSET_DIR, "ctx-meter.js"),
        media_type="application/javascript",
        headers=_NO_CACHE,
    )


@app.get("/api/security/events")
def api_security_events(since: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=50)):
    """供页面弹窗轮询——返回 ts > since(毫秒) 的拦截事件。"""
    events = _security_log.read_events_since(since, limit)
    return {"now": int(time.time() * 1000), "events": events}


# ---------------------------------------------------------------- LoRA 卡片
# LoRA 选项卡改成图片卡展示：中文代号 + 封面 + 悬停“详细信息”。
# 元数据单独存 data/lora_cards.json（键是物理文件名，绝不能跟着改），
# 封面图存 assets/lora_covers/，由 /lora-cover/<文件名> 提供。
LORA_DIR = _paths.path("lora_dir") or (_paths.paths("lora_dirs")[0] if _paths.paths("lora_dirs") else "")
# 36.xx：LoRA 可能同时放在多个目录（本地 Lora 库 + ComfyUI\models\loras）。
# 以前只扫 LORA_DIR 一个目录，放在 models\loras 里的模型（如 Krea2 的 4 个编辑 LoRA）
# 会被当成“文件已删除”从面板里过滤掉——ComfyUI 明明枚举得到它们。
LORA_DIRS = []
for _d in ([_paths.path("lora_dir")] if _paths.path("lora_dir") else []) + list(_paths.paths("lora_dirs")):
    _d = str(_d or "").strip()
    if _d and os.path.normcase(_d) not in {os.path.normcase(x) for x in LORA_DIRS}:
        LORA_DIRS.append(_d)
if not LORA_DIRS and LORA_DIR:
    LORA_DIRS = [LORA_DIR]
LORA_COVER_DIR = os.path.join(ASSET_DIR, "lora_covers")
LORA_CARDS_PATH = os.path.join(HERE, "data", "lora_cards.json")
LORA_CATS = ("画风", "人物", "功能")
FAMILY_LABELS = {
    "anima": "Anima",
    "moss": "MOSS",
    "sdxl": "SDXL",
    "sd15": "SD1.5",
    "krea2": "Krea2",
    "upscale": "放大",
}

os.makedirs(LORA_COVER_DIR, exist_ok=True)


# ------------------------------------------------- 资源改名/删除追踪
# 预设和图片工作流里存的都是物理文件名。用户在资源管理器里改名/删除后，
# 这些引用不会自动跟着变。这里用：
#   1) data/resource_aliases.json 记录 旧名 -> 新名（面板内改名或手动“关联”时写入）；
#   2) 实时比对磁盘/ComfyUI 枚举，给出 ok / renamed / missing 状态和模糊建议；
#   3) 改名/关联时批量改写预设 JSON（图片内嵌工作流是历史记录，不改 PNG，靠别名显示现名）。
ALIASES_PATH = os.path.join(HERE, "data", "resource_aliases.json")
_MODEL_CACHE = {"ts": 0.0, "loras": set(), "bases": set()}
_MODEL_CACHE_TTL = 60.0


def _read_aliases() -> dict:
    try:
        with open(ALIASES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("aliases"), dict):
            return data
    except Exception:
        pass
    return {"version": 1, "aliases": {}}


def _write_aliases(data: dict):
    os.makedirs(os.path.dirname(ALIASES_PATH), exist_ok=True)
    tmp = ALIASES_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ALIASES_PATH)


def _norm_model_name(name: str) -> str:
    """比较用：去扩展名、反斜杠目录、空白和常见标点差异。"""
    s = os.path.basename(str(name or "").replace("\\", "/"))
    s = os.path.splitext(s)[0].lower()
    return re.sub(r"[\s_\-（）()\[\]【】.]+", "", s)


def _model_name_sets(force: bool = False):
    now = time.time()
    if not force and _MODEL_CACHE["loras"] and now - _MODEL_CACHE["ts"] < _MODEL_CACHE_TTL:
        return _MODEL_CACHE["loras"], _MODEL_CACHE["bases"]
    loras = set(_lora_files_on_disk())
    lora_basenames = {os.path.basename(n.replace("\\", "/")) for n in loras}
    bases = set()
    try:
        info = _comfy_request("/object_info", timeout=30)
        for cls, key, bucket in (
            ("LoraLoader", "lora_name", loras),
            ("LoraLoaderModelOnly", "lora_name", loras),
            ("CheckpointLoaderSimple", "ckpt_name", bases),
            ("UNETLoader", "unet_name", bases),
        ):
            try:
                for n in _comfy_enum(info, cls, key):
                    if not n:
                        continue
                    if bucket is loras and not _lora_rel_exists(n, lora_basenames):
                        # ComfyUI 缓存里已被改名/删除的旧 LoRA 名不能算“存在”。
                        continue
                    bucket.add(n)
            except Exception:
                pass
    except Exception:
        pass
    _MODEL_CACHE.update(ts=now, loras=loras, bases=bases)
    return loras, bases


def _name_present(name: str, names: set) -> bool:
    if not name:
        return False
    if name in names:
        return True
    base = os.path.basename(str(name).replace("\\", "/"))
    if base in names:
        return True
    stem = os.path.splitext(name)[0]
    for n in names:
        if os.path.splitext(n)[0] == stem:
            return True
        if os.path.basename(n.replace("\\", "/")) == base:
            return True
    return False


def _suggest_name(name: str, names: set, limit: int = 1):
    target = _norm_model_name(name)
    if not target or len(target) < 4:
        return []
    scored = []
    for n in names:
        cand = _norm_model_name(n)
        if not cand:
            continue
        ratio = difflib.SequenceMatcher(None, target, cand).ratio()
        # 包含关系（比如只改了版本号/扩展名）给高保底分。
        contain = 0.92 if (target in cand or cand in target) and min(len(target), len(cand)) >= 6 else 0
        score = max(ratio, contain)
        if score >= 0.72:
            scored.append((score, n))
    scored.sort(reverse=True)
    return [n for _, n in scored[:limit]]


def resolve_resource(name: str, kind: str = "lora", names: set | None = None,
                     aliases: dict | None = None) -> dict:
    """返回 {name,status,resolved,suggest}；status ∈ ok/renamed/missing/empty。"""
    name = str(name or "").strip()
    if not name:
        return {"name": "", "status": "empty", "resolved": "", "suggest": []}
    if names is None:
        loras, bases = _model_name_sets()
        names = loras if kind == "lora" else bases
    if aliases is None:
        aliases = _read_aliases().get("aliases", {})

    if _name_present(name, names):
        return {"name": name, "status": "ok", "resolved": name, "suggest": []}

    cur, seen = name, set()
    for _ in range(6):
        hit = aliases.get(cur)
        if hit is None:
            hit = aliases.get(os.path.splitext(cur)[0])
        nxt = hit.get("new") if isinstance(hit, dict) else hit
        if not nxt or nxt in seen:
            break
        seen.add(cur)
        cur = str(nxt)
        if _name_present(cur, names):
            return {"name": name, "status": "renamed", "resolved": cur, "suggest": []}

    return {
        "name": name,
        "status": "missing",
        "resolved": cur if cur != name else "",
        "suggest": _suggest_name(cur, names),
    }


def _lora_ref_name(item) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        return str(item.get("name") or item.get("file") or item.get("lora") or "")
    return ""


def annotate_preset_settings(settings: dict, lora_names: set | None = None,
                             base_names: set | None = None, aliases: dict | None = None) -> dict:
    """给一份预设 settings 标出失效/改名的 LoRA 与底模。只返回异常项。"""
    settings = settings if isinstance(settings, dict) else {}
    if lora_names is None or base_names is None:
        lora_names, base_names = _model_name_sets()
    if aliases is None:
        aliases = _read_aliases().get("aliases", {})
    bad_loras = []
    seen_bad = set()
    for item in settings.get("loras") or []:
        rn = _lora_ref_name(item)
        if not rn:
            continue
        r = resolve_resource(rn, "lora", lora_names, aliases)
        if r["status"] != "ok" and rn not in seen_bad:
            seen_bad.add(rn)
            bad_loras.append(r)
    # 手动区钉选但未启用的 LoRA 同样检测删除/改名，避免预设里留下失效引用。
    for rn in settings.get("manualPins") or []:
        rn = str(rn or "").strip()
        if not rn or rn in seen_bad:
            continue
        r = resolve_resource(rn, "lora", lora_names, aliases)
        if r["status"] != "ok":
            seen_bad.add(rn)
            bad_loras.append(r)
    base_name = str(settings.get("base") or "")
    base_res = None
    if base_name:
        r = resolve_resource(base_name, "base", base_names, aliases)
        if r["status"] != "ok":
            base_res = r
    return {"loras": bad_loras, "base": base_res}


def _rewrite_preset_refs(old: str, new: str, kind: str = "lora") -> list:
    """把所有预设 JSON 里的 old 引用改成 new，返回被改的预设名列表。"""
    changed = []
    if not (old and new and old != new):
        return changed
    for path in _iter_preset_paths():
        data = _read_preset_file(path)
        if not data or not isinstance(data.get("settings"), dict):
            continue
        s = data["settings"]
        hit = False
        if kind == "lora" and isinstance(s.get("loras"), list):
            for item in s["loras"]:
                if isinstance(item, dict) and item.get("name") == old:
                    item["name"] = new
                    hit = True
                elif isinstance(item, str) and item == old:
                    idx = s["loras"].index(item)
                    s["loras"][idx] = new
                    hit = True
        if kind == "lora" and isinstance(s.get("manualPins"), list):
            for i, name in enumerate(s["manualPins"]):
                if isinstance(name, str) and name == old:
                    s["manualPins"][i] = new
                    hit = True
        if kind == "base" and s.get("base") == old:
            s["base"] = new
            hit = True
        if hit:
            data["updated_at"] = time.time()
            try:
                _atomic_write_preset(path, data)
                changed.append(str(data.get("name") or os.path.basename(path)))
            except OSError:
                pass
    return changed


@app.post("/api/resource-relink")
def api_resource_relink(payload: dict):
    """用户在面板上把“已删除/改名”的旧引用手动关联到一个现存文件。
    不改磁盘，只写别名并批量更新预设。"""
    old = os.path.basename(str(payload.get("old") or "").replace("\\", "/"))
    new = os.path.basename(str(payload.get("new") or "").replace("\\", "/"))
    kind = "base" if payload.get("kind") == "base" else "lora"
    if not old or not new:
        raise HTTPException(400, "old/new 都要给")
    names = _model_name_sets(force=True)[1 if kind == "base" else 0]
    if not _name_present(new, names):
        raise HTTPException(404, f"新文件不在模型列表里：{new}")
    alias_doc = _read_aliases()
    alias_doc["aliases"][old] = {"new": new, "ts": time.time(), "via": "relink"}
    _write_aliases(alias_doc)
    updated = _rewrite_preset_refs(old, new, kind)
    return {"ok": True, "old": old, "new": new, "presets_updated": updated}


def _rename_path(src: str, dst: str) -> None:
    """Windows 文件名大小写不敏感：只改大小写时直接 rename 会被判成“目标已存在”，
    必须先把文件挪到一个临时名，再落到新名字（中途失败则回滚）。"""
    same_file = os.path.normcase(os.path.abspath(src)) == os.path.normcase(os.path.abspath(dst))
    if same_file and src != dst:
        tmp = os.path.join(os.path.dirname(src), f".__cmp_rn_{os.urandom(4).hex()}.tmp")
        os.rename(src, tmp)
        try:
            os.rename(tmp, dst)
        except OSError:
            try:
                os.rename(tmp, src)
            except OSError:
                pass
            raise
        return
    os.rename(src, dst)


@app.post("/api/lora-rename")
def api_lora_rename(payload: dict):
    """在面板内重命名 LoRA：磁盘文件、封面、卡片元数据、预设引用、别名一次同步。"""
    old = _safe_cover_name(payload.get("old") or "")
    new_stem = str(payload.get("new_name") or "").strip()
    if not old or not new_stem:
        raise HTTPException(400, "old 和 new_name 都要给")
    if not old.lower().endswith(".safetensors"):
        old += ".safetensors"
    new_stem = re.sub(r'[\\/:*?"<>|]+', "_", new_stem)
    if not new_stem.lower().endswith(".safetensors"):
        new_name = new_stem + ".safetensors"
    else:
        new_name = new_stem
    if new_name == old:
        return {"ok": True, "unchanged": True}

    old_path = _lora_path(old)
    if not old_path:
        raise HTTPException(404, f"原文件不存在：{old}")
    # 改名留在原目录（LoRA 可能分布在多个目录，不能一律搬到 LORA_DIR）
    new_path = os.path.join(os.path.dirname(old_path), new_name)
    if not os.path.isfile(old_path):
        raise HTTPException(404, f"原文件不存在：{old}")
    case_only = old.lower() == new_name.lower()
    if os.path.exists(new_path) and not case_only:
        raise HTTPException(409, f"目标文件名已存在：{new_name}")
    _rename_path(old_path, new_path)

    # 封面：约定与文件同名（扩展名可能是 png/jpg/jpeg/webp），跟着改并更新卡片。
    cards_doc = _read_lora_cards()
    cards = cards_doc.setdefault("loras", {})
    card = cards.pop(old, {}) or {}
    old_stem, new_stem_only = os.path.splitext(old)[0], os.path.splitext(new_name)[0]
    old_cover = _safe_cover_name(card.get("cover") or "")
    if not old_cover:
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            cand = old_stem + ext
            if os.path.isfile(os.path.join(LORA_COVER_DIR, cand)):
                old_cover = cand
                break
    if old_cover:
        ext = os.path.splitext(old_cover)[1]
        new_cover = new_stem_only + ext
        try:
            op = os.path.join(LORA_COVER_DIR, old_cover)
            np = os.path.join(LORA_COVER_DIR, new_cover)
            if os.path.isfile(op) and (not os.path.exists(np) or op.lower() == np.lower()):
                _rename_path(op, np)
            card["cover"] = new_cover
        except OSError:
            card["cover"] = old_cover
    # 用户约定“代号=文件名（去扩展名）”，改名后代号一起改。
    card["code"] = new_stem_only
    cards[new_name] = card
    _write_lora_cards(cards_doc)

    # 只改大小写时不写别名：它不是“旧名→新名”的替换，写进去只会自相指向。
    if not case_only:
        alias_doc = _read_aliases()
        alias_doc["aliases"][old] = {"new": new_name, "ts": time.time(), "via": "rename"}
        _write_aliases(alias_doc)
    updated = _rewrite_preset_refs(old, new_name, "lora")
    _model_name_sets(force=True)
    _models_cache_drop()  # 名字变了，下次同步必须重扫
    return {"ok": True, "old": old, "new": new_name, "presets_updated": updated}


# ---------------------------------------------------------------- LoRA 卡片
def _read_lora_cards() -> dict:
    try:
        with open(LORA_CARDS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("loras"), dict):
            return data
    except Exception:
        pass
    return {"版本": 1, "loras": {}}


def _write_lora_cards(data: dict):
    tmp = LORA_CARDS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, LORA_CARDS_PATH)


def _card_triggers(card: dict) -> list:
    """一张卡的触发词候选，统一成 [{text, note}]。

    老卡片只有 `trigger` 一个字符串，里面既有官方词（@EOP4niji、masterpiece, very aesthetic），
    也有作者说明式的句子（“无”“subsurface scattering / … 等概念词”）。这里只把看起来像单个
    触发词的片段收进来：带中文、超长、写成“无”的都不算词，避免把说明文字当选项挂到菜单里。
    """
    out = []
    raw = card.get("triggers")
    if isinstance(raw, list):
        for it in raw:
            if isinstance(it, dict):
                text = str(it.get("text") or "").strip()
                note = str(it.get("note") or "").strip()
            else:
                text, note = str(it or "").strip(), ""
            if text:
                out.append({"text": text, "note": note})
    if out:
        return out

    legacy = str(card.get("trigger") or "").strip()
    for part in re.split(r"[,，、\n]+", legacy):
        token = part.strip()
        if not token or token == "无" or len(token) > 60:
            continue
        if re.search(r"[\u4e00-\u9fff]", token):
            continue
        out.append({"text": token, "note": ""})
    return out


def _clean_word_list(raw, limit: int = 100) -> list:
    out = []
    if isinstance(raw, list):
        for it in raw:
            if isinstance(it, dict):
                text = str(it.get("text") or "").strip()
            else:
                text = str(it or "").strip()
            if text and text not in out and len(text) <= 300:
                out.append(text)
    return out[:limit]


def _card_fixed_words(card: dict) -> list:
    """一张卡的正向固定提示词（作者示范里的共通词，用户维护，启用即随触发词注入）。"""
    return _clean_word_list(card.get("fixed_words") or card.get("fixed_positive"))


def _card_fixed_negative(card: dict) -> list:
    """一张卡的反向固定提示词。"""
    return _clean_word_list(card.get("fixed_negative") or card.get("fixed_negative_words"))


def _card_default_weight(card: dict):
    """卡片的推荐权重（作者给的默认强度）；没填就返回 None，前端沿用旧规则。"""
    raw = card.get("default_weight")
    try:
        if raw in (None, ""):
            return None
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not (-2.0 <= val <= 2.0):
        return None
    return round(val, 2)


def _card_fixed_params(card: dict) -> dict:
    """随卡保存的作者示范采样元数据；只做记录/预设快照，不自动覆盖出图参数。"""
    raw = card.get("fixed_params")
    if not isinstance(raw, dict):
        return {}
    out = {}
    try:
        if raw.get("cfg") not in (None, ""):
            cfg = float(raw.get("cfg"))
            if 0.1 <= cfg <= 30:
                out["cfg"] = round(cfg, 2)
    except (TypeError, ValueError):
        pass
    try:
        if raw.get("steps") not in (None, ""):
            steps = int(float(raw.get("steps")))
            if 1 <= steps <= 150:
                out["steps"] = steps
    except (TypeError, ValueError):
        pass
    sampler = str(raw.get("sampler") or "").strip()
    if sampler and len(sampler) <= 80 and re.fullmatch(r"[A-Za-z0-9_\-./ ]+", sampler):
        out["sampler"] = sampler
    return out


def _safe_cover_name(name: str) -> str:
    """封面文件名只留 basename，挡掉路径穿越；中文保持原样。"""
    base = os.path.basename(str(name or "").replace("\\", "/")).strip()
    return base if base and base not in (".", "..") else ""


def _lora_path(name: str) -> str:
    """在 LORA_DIRS 里找到这个 LoRA 的真实绝对路径；找不到返回空串。"""
    rel = str(name or "").replace("\\", "/").lstrip("/")
    if not rel:
        return ""
    base = os.path.basename(rel)
    for d in LORA_DIRS:
        for cand in (os.path.join(d, *rel.split("/")), os.path.join(d, base)):
            if os.path.isfile(cand):
                return cand
    return ""


def _lora_files_on_disk() -> list:
    """ComfyUI 掉线时的兜底：扫全部 LoRA 目录（含子目录，返回相对路径）。"""
    out = []
    for d in LORA_DIRS:
        try:
            for root, _dirs, files in os.walk(d):
                for f in files:
                    if f.lower().endswith(".safetensors"):
                        rel = os.path.relpath(os.path.join(root, f), d)
                        out.append(rel.replace("\\", "/"))
        except OSError:
            pass
    return sorted(out)


def _lora_rel_exists(name: str, disk_basenames: set | None = None) -> bool:
    """ComfyUI 枚举名可能带子目录前缀；按相对路径或 basename 判断文件是否还在（多目录）。"""
    rel = str(name or "").replace("\\", "/").lstrip("/")
    if not rel:
        return False
    if _lora_path(rel):
        return True
    base = os.path.basename(rel)
    if disk_basenames is None:
        return bool(_lora_path(base))
    return base in disk_basenames


def _lora_enumerated() -> list:
    """ComfyUI 枚举 + 磁盘扫描合并。

    ComfyUI 会缓存文件名列表，面板内改名/外部改名后短时间内可能仍返回旧名；
    磁盘是最新事实：过滤掉已不存在的枚举项，并补入磁盘上的新文件。
    """
    disk = _lora_files_on_disk()
    disk_set = set(disk)
    try:
        info = _comfy_request("/object_info", timeout=30)
        names = _comfy_enum(info, "LoraLoader", "lora_name")
        if names:
            kept = [n for n in names if _lora_rel_exists(n, disk_set)]
            known = {os.path.basename(str(n).replace("\\", "/")) for n in kept}
            for f in disk:
                if f not in known:
                    kept.append(f)
            return sorted(set(kept))
    except Exception:
        pass
    return disk


@app.get("/api/lora-cards")
def api_lora_cards():
    cards = _read_lora_cards().get("loras", {})
    items = []
    for name in _lora_enumerated():
        card = cards.get(name) or {}
        family = (str(card.get("base_family") or "").strip()
                  or _family_from_card(card)
                  or _model_family(name))
        cover = _safe_cover_name(card.get("cover") or "")
        cover_path = os.path.join(LORA_COVER_DIR, cover) if cover else ""
        has_cover = bool(cover_path) and os.path.exists(cover_path)
        path = _lora_path(name) or os.path.join(LORA_DIR, name)
        try:
            size_mb = round(os.path.getsize(path) / 1024 / 1024, 1)
            mtime = int(os.path.getmtime(path))
        except OSError:
            size_mb, mtime = 0, 0
        items.append({
            "name": name,
            "code": str(card.get("code") or "").strip() or os.path.splitext(os.path.basename(name))[0],
            "category": str(card.get("category") or "").strip(),
            "family": family,
            # 编辑专用（Krea2 的 general/identity/anypaint/lineart）：只在改图链路手动挂，
            # 不参与「跟随需求自动」，也不该跟 Anima/SDXL 底模混用。
            "edit_only": bool(card.get("edit_only")),
            "family_label": FAMILY_LABELS.get(family, family.upper()),
            "base_label": str(card.get("base_label") or "").strip() or FAMILY_LABELS.get(family, family),
            "origin_name": str(card.get("origin_name") or "").strip() or name,
            "source_url": str(card.get("source_url") or "").strip(),
            "license": str(card.get("license") or "").strip(),
            "license_level": str(card.get("license_level") or "").strip() or "unchecked",
            "trigger": str(card.get("trigger") or "").strip(),
            "triggers": _card_triggers(card),
            "fixed_words": _card_fixed_words(card),
            "fixed_negative": _card_fixed_negative(card),
            "fixed_params": _card_fixed_params(card),
            "weight_tip": str(card.get("weight_tip") or "").strip(),
            #   推荐权重：作者/Preset 给的默认权重，面板勾选时直接落到权重框。
            "default_weight": _card_default_weight(card),
            "usage": str(card.get("usage") or "").strip(),
            "cover": cover if has_cover else "",
            "cover_url": f"/lora-cover/{quote(cover)}?v={mtime}" if has_cover else "",
            "has_cover": has_cover,
            "size_mb": size_mb,
            "path": path,
        })
    items.sort(key=lambda x: (x["category"] != "画风", x["category"] != "人物", x["code"]))
    return {"lora_dir": LORA_DIR, "count": len(items), "items": items}


@app.get("/lora-cover/{filename}")
def lora_cover_file(filename: str):
    safe = _safe_cover_name(filename)
    path = os.path.join(LORA_COVER_DIR, safe)
    if not safe or not os.path.isfile(path):
        raise HTTPException(404, "no cover")
    ext = os.path.splitext(safe)[1].lower()
    media = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(ext, "image/png")
    return FileResponse(path, media_type=media, headers={"Cache-Control": "max-age=3600"})


def _sniff_image_ext(raw: bytes) -> str:
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if raw[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return ".webp"
    return ""


@app.post("/api/lora-cover")
def api_lora_cover(payload: dict):
    """设置封面：前端把用户选的图读成 dataURL 传进来。"""
    name = str(payload.get("name") or "")
    data_url = str(payload.get("data_url") or "")
    if not name or "," not in data_url:
        raise HTTPException(400, "name 和 data_url 都要给")
    header, b64 = data_url.split(",", 1)
    try:
        raw = base64.b64decode(b64)
    except Exception:
        raise HTTPException(400, "图片解码失败")
    ext = _sniff_image_ext(raw)
    if not ext:
        raise HTTPException(400, "只支持 PNG / JPG / WEBP")
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(400, "图片超过 12MB")

    cards = _read_lora_cards()
    card = cards.setdefault("loras", {}).setdefault(name, {})
    stem = str(card.get("code") or "").strip() or os.path.splitext(os.path.basename(name))[0]
    stem = re.sub(r'[\\/:*?"<>|]+', "_", stem)[:60] or "lora"
    # 带生成信息（提示词/种子/工作流）的图原样存，没有的自动压缩，别让 6MB 的 PNG 白占地方
    prepared = _cover_util.prepare_cover(raw, stem)
    fname = stem + prepared["ext"]

    # 同一张 LoRA 只留一张封面：先把旧封面删掉（可能是别的扩展名）
    old = _safe_cover_name(card.get("cover") or "")
    if old and old != fname:
        oldp = os.path.join(LORA_COVER_DIR, old)
        if os.path.isfile(oldp):
            try:
                os.remove(oldp)
            except OSError:
                pass
    with open(os.path.join(LORA_COVER_DIR, fname), "wb") as f:
        f.write(prepared["data"])
    card["cover"] = fname
    _write_lora_cards(cards)
    return {"ok": True, "cover": fname, "compressed": prepared["compressed"],
            "note": prepared["note"],
            "cover_url": f"/lora-cover/{quote(fname)}?v={int(time.time())}"}


@app.post("/api/lora-cover/clear")
def api_lora_cover_clear(payload: dict):
    cards = _read_lora_cards()
    card = (cards.get("loras") or {}).get(str(payload.get("name") or ""))
    if not card:
        return {"ok": True, "cleared": False}
    old = _safe_cover_name(card.get("cover") or "")
    card["cover"] = ""
    _write_lora_cards(cards)
    if old:
        oldp = os.path.join(LORA_COVER_DIR, old)
        if os.path.isfile(oldp):
            try:
                os.remove(oldp)
            except OSError:
                pass
    return {"ok": True, "cleared": bool(old)}


@app.post("/api/lora-cards/meta")
def api_lora_cards_meta(payload: dict):
    """就地改某张卡的元数据（代号 / 类别 / 适配底模 / 说明等），面板以后可扩编辑。"""
    name = str(payload.get("name") or "")
    patch = payload.get("patch") or {}
    if not name or not isinstance(patch, dict):
        raise HTTPException(400, "name 和 patch 都要给")
    allow = {"code", "category", "base_family", "base_label", "origin_name",
             "source_url", "license", "license_level", "trigger", "weight_tip", "usage"}
    cards = _read_lora_cards()
    card = cards.setdefault("loras", {}).setdefault(name, {})
    for k, v in patch.items():
        if k in allow:
            card[k] = str(v if v is not None else "").strip()
    # 触发词是列表（可增删），不能走上面的字符串通道
    if "triggers" in patch:
        items = patch.get("triggers")
        clean = []
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict):
                    text = str(it.get("text") or "").strip()
                    note = str(it.get("note") or "").strip()
                else:
                    text, note = str(it or "").strip(), ""
                if text:
                    clean.append({"text": text, "note": note})
        card["triggers"] = clean
        # 兼容老字段：面板摘要、预设里还在读 trigger，取第一个词
        card["trigger"] = clean[0]["text"] if clean else ""
    # 正向/反向固定词都是字符串列表，走独立清洗通道；fixed_positive 是新语义别名。
    if "fixed_positive" in patch or "fixed_words" in patch:
        raw = patch.get("fixed_positive") if "fixed_positive" in patch else patch.get("fixed_words")
        card["fixed_words"] = _clean_word_list(raw)
    if "fixed_negative" in patch:
        card["fixed_negative"] = _clean_word_list(patch.get("fixed_negative"))
    if "fixed_params" in patch:
        raw_params = patch.get("fixed_params")
        if raw_params is None:
            card["fixed_params"] = {}
        elif isinstance(raw_params, dict):
            # 复用读取侧的范围/字符校验；先临时挂到 card 上。
            card["fixed_params"] = _card_fixed_params({"fixed_params": raw_params})
        else:
            raise HTTPException(400, "fixed_params 必须是对象")
    if "default_weight" in patch:
        w = _card_default_weight({"default_weight": patch.get("default_weight")})
        if w is None:
            card.pop("default_weight", None)
        else:
            card["default_weight"] = w
    _write_lora_cards(cards)
    return {"ok": True, "lora": card}


@app.post("/api/lora-open")
def api_lora_open(payload: dict):
    """打开文件夹并选中这张 LoRA；没有 .safetensors 时退而打开目录。"""
    name = os.path.basename(str(payload.get("name") or "").replace("\\", "/"))
    path = _lora_path(name)
    if path and any(os.path.normcase(path).startswith(os.path.normcase(os.path.normpath(d)) + os.sep)
                    for d in LORA_DIRS):
        subprocess.Popen(["explorer", "/select,", path])
        return {"ok": True, "path": path, "mode": "select"}
    if os.path.isdir(LORA_DIR):
        subprocess.Popen(["explorer", os.path.normpath(LORA_DIR)])
        return {"ok": True, "path": LORA_DIR, "mode": "folder"}
    raise HTTPException(404, "LoRA 目录不存在")


# ---------------------------------------------------------------- Civitai 导入
try:
    import importer as _imp

    _imp.LORA_DIR = LORA_DIR
    _imp.LORA_COVER_DIR = LORA_COVER_DIR
    _imp.LORA_CARDS_PATH = LORA_CARDS_PATH
except Exception as _imp_err:  # 缺 requests 等情况下不影响主服务
    _imp = None
    print(f"[gallery] importer 不可用：{_imp_err}")


def _need_importer():
    if _imp is None:
        raise HTTPException(500, "导入模块未加载，检查 gallery/importer.py 和 requests 依赖")
    return _imp


@app.get("/api/import/state")
def api_import_state():
    m = _need_importer()
    return m.connection_state()


@app.post("/api/import/config")
def api_import_config(payload: dict):
    m = _need_importer()
    cfg = m._read_config()
    mode = str(payload.get("proxy_mode") or cfg.get("proxy_mode") or "auto").lower()
    if mode not in ("auto", "manual", "off"):
        mode = "auto"
    cfg["proxy_mode"] = mode
    if "proxy" in payload:
        cfg["proxy"] = str(payload.get("proxy") or "").strip()
    if "api_key" in payload:
        cfg["api_key"] = str(payload.get("api_key") or "").strip()
    m._write_config(cfg)
    return m.connection_state()


@app.post("/api/import/preview")
def api_import_preview(payload: dict):
    m = _need_importer()
    url = str(payload.get("url") or "").strip()
    try:
        return m.fetch_preview(url)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"{type(e).__name__}: {e}")


@app.post("/api/import/start")
def api_import_start(payload: dict):
    m = _need_importer()
    version = payload.get("version") or {}
    meta = payload.get("meta") or {}
    if not isinstance(version, dict) or not version.get("version_id"):
        raise HTTPException(400, "缺少版本信息，请先预览")
    job_id = m.start_job({
        "version": version,
        "meta": meta,
        "code": str(payload.get("code") or "").strip(),
        "category": str(payload.get("category") or "").strip(),
        "triggers": payload.get("triggers") or [],
    })
    return {"ok": True, "job_id": job_id}


@app.get("/api/import/job/{job_id}")
def api_import_job(job_id: str):
    m = _need_importer()
    st = m.job_state(job_id)
    # 新模型落盘后把模型枚举缓存作废，面板下一次同步就能看到新文件。
    try:
        if str((st or {}).get("state") or "") == "done":
            _models_cache_drop()
    except Exception:
        pass
    return st


@app.post("/api/import/job/{job_id}/control")
def api_import_control(job_id: str, payload: dict):
    """pause / resume / cancel：下载阶段暂停、继续、取消（取消会清掉 .part）。"""
    m = _need_importer()
    action = str(payload.get("action") or "").lower()
    if action not in ("pause", "resume", "cancel"):
        raise HTTPException(400, "action 只能是 pause / resume / cancel")
    return m.control_job(job_id, action)


# ---------------------------------------------------------------- 触发词对比图

TRIG_CMP_DIR = os.path.join(os.path.dirname(HERE), "out", "trigger_compare")
TRIG_CMP_WORKER = os.path.join(HERE, "trigger_compare_worker.py")
os.makedirs(TRIG_CMP_DIR, exist_ok=True)
# job_id -> subprocess.Popen；同一时间只允许一个对比任务占显卡
_CMP_PROCS: dict = {}


def _cmp_job_dir(job_id: str) -> str:
    """把 job_id 严格限制在对比图根目录下，杜绝路径穿越。"""
    jid = os.path.basename(str(job_id or "").strip())
    if not jid or jid in (".", "..") or not re.fullmatch(r"[0-9A-Za-z_\-一-龥]+", jid):
        raise HTTPException(status_code=400, detail="任务 id 非法")
    path = os.path.join(TRIG_CMP_DIR, jid)
    if os.path.commonpath([os.path.abspath(path), TRIG_CMP_DIR]) != TRIG_CMP_DIR:
        raise HTTPException(status_code=400, detail="任务路径非法")
    return path


def _cmp_proc_alive(job_id: str) -> bool:
    proc = _CMP_PROCS.get(job_id)
    return bool(proc is not None and proc.poll() is None)


def _cmp_read_json(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _cmp_lora_key(name: str) -> str:
    return os.path.splitext(os.path.basename(str(name or "")))[0].lower()


def _cmp_isolate_panel(panel: dict, lora_name: str, weight: float) -> dict:
    """对比任务只允许挂当前选中的这一张 LoRA，忽略外部面板里的其它 LoRA/自动规则。"""
    key = _cmp_lora_key(lora_name)
    target = None
    for item in panel.get("loras") or []:
        if isinstance(item, dict) and _cmp_lora_key(item.get("name")) == key:
            target = dict(item)
            break
    if target is None:
        raise HTTPException(status_code=400, detail="面板 LoRA 列表里找不到这张卡，请确认它处于启用状态后再试。")

    isolated = dict(panel)
    target["weight"] = weight
    isolated["lora_mode"] = "manual"
    isolated["loras"] = [target]
    # manual_pins 是其它手动钉选 LoRA 的文件名；对比链路只认 loras，这里也清空以免误导/复用。
    isolated["manual_pins"] = []
    return isolated


def _cmp_safe_job_file(job_dir: str, name: str) -> str | None:
    """只允许删除任务目录内的单层文件名；manifest 里的绝对路径/穿越路径一律忽略。"""
    fname = os.path.basename(str(name or "").strip())
    if not fname or fname in (".", ".."):
        return None
    path = os.path.abspath(os.path.join(job_dir, fname))
    if os.path.commonpath([path, os.path.abspath(job_dir)]) != os.path.abspath(job_dir):
        return None
    return path


@app.post("/api/trigger-compare/start")
def api_trig_compare_start(payload: dict):
    payload = payload if isinstance(payload, dict) else {}
    lora_name = str(payload.get("lora_name") or "").strip()
    prompt = str(payload.get("prompt") or "").strip()
    panel = payload.get("panel")
    variants = payload.get("variants")
    if not lora_name:
        raise HTTPException(status_code=400, detail="缺少 LoRA 文件名")
    if not prompt:
        raise HTTPException(status_code=400, detail="请先填写对比用的画面描述")
    if not isinstance(panel, dict) or not panel.get("loras"):
        raise HTTPException(status_code=400, detail="面板状态缺失，请刷新页面后重试")
    if not isinstance(variants, list) or not variants:
        raise HTTPException(status_code=400, detail="没有需要对比的触发词")
    if len(variants) > 12:
        raise HTTPException(status_code=400, detail="一次最多对比 12 个触发词")

    # 已有任务在跑就拒绝（ComfyUI 单卡串行，避免两个任务互相插队）
    for jid in list(_CMP_PROCS.keys()):
        if _cmp_proc_alive(jid):
            raise HTTPException(status_code=409, detail=f"已有对比任务正在生成：{jid}")
        _CMP_PROCS.pop(jid, None)

    try:
        weight = float(payload.get("weight"))
    except (TypeError, ValueError):
        weight = 0.9
    weight = max(0.0, min(2.0, weight))
    panel = _cmp_isolate_panel(panel, lora_name, weight)
    try:
        width = max(256, min(4096, int(payload.get("width") or 1152)))
        height = max(256, min(4096, int(payload.get("height") or 832)))
        rate = float(payload.get("hires_scale") or 1.0)
    except (TypeError, ValueError):
        width, height, rate = 1152, 832, 1.0
    rate = max(1.0, min(4.0, rate))

    key = re.sub(r"[^\w一-龥]+", "_", os.path.splitext(os.path.basename(lora_name))[0])[:24].strip("_") or "lora"
    job_id = f"{time.strftime('%Y%m%d_%H%M%S')}_{key}"
    job_dir = os.path.join(TRIG_CMP_DIR, job_id)
    suffix = 1
    while os.path.exists(job_dir):
        job_dir = os.path.join(TRIG_CMP_DIR, f"{time.strftime('%Y%m%d_%H%M%S')}_{key}_{suffix}")
        suffix += 1
    os.makedirs(job_dir, exist_ok=True)

    req = {
        "lora_name": lora_name,
        "prompt": prompt,
        "weight": weight,
        "width": width,
        "height": height,
        "hires_scale": rate,
        "panel": panel,
        "variants": [
            {"word": str(v.get("word") or ""), "none": bool(v.get("none"))}
            for v in variants if isinstance(v, dict)
        ],
    }
    with open(os.path.join(job_dir, "request.json"), "w", encoding="utf-8") as f:
        json.dump(req, f, ensure_ascii=False, indent=2)
    write_progress = os.path.join(job_dir, "progress.json")
    with open(write_progress, "w", encoding="utf-8") as f:
        json.dump({"status": "queued", "done": 0, "total": len(req["variants"]),
                   "current": "排队中…"}, f, ensure_ascii=False)

    log = open(os.path.join(job_dir, "worker.log"), "ab")
    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [sys.executable, TRIG_CMP_WORKER, "--job", job_dir],
        cwd=HERE, stdout=log, stderr=subprocess.STDOUT,
        creationflags=creationflags,
    )
    _CMP_PROCS[os.path.basename(job_dir)] = proc
    return {"ok": True, "job_id": os.path.basename(job_dir), "total": len(req["variants"])}


@app.get("/api/trigger-compare/state")
def api_trig_compare_state(job_id: str = ""):
    if not job_id:
        # 不带 id 时返回当前内存里在跑的任务
        for jid, proc in _CMP_PROCS.items():
            if proc.poll() is None:
                job_id = jid
                break
    if not job_id:
        return {"running": False}
    job_dir = _cmp_job_dir(job_id)
    prog = _cmp_read_json(os.path.join(job_dir, "progress.json"))
    manifest = _cmp_read_json(os.path.join(job_dir, "manifest.json"))
    req = _cmp_read_json(os.path.join(job_dir, "request.json"))
    alive = _cmp_proc_alive(job_id)
    status = prog.get("status") or manifest.get("status") or ("running" if alive else "unknown")
    if alive and status in ("done", "cancelled", "error"):
        # 进程刚退出、状态文件已落终态，以终态为准
        alive = False
    return {
        "running": alive and status not in ("done", "cancelled", "error"),
        "job_id": job_id,
        "lora_name": (req or {}).get("lora_name") or manifest.get("lora_filename") or "",
        "progress": prog,
        "manifest": manifest if manifest else None,
    }


@app.get("/api/trigger-compare/list")
def api_trig_compare_list(lora: str = ""):
    items = []
    if not os.path.isdir(TRIG_CMP_DIR):
        return {"items": []}
    lora_filter = str(lora or "").strip()
    for name in os.listdir(TRIG_CMP_DIR):
        job_dir = os.path.join(TRIG_CMP_DIR, name)
        if not os.path.isdir(job_dir):
            continue
        mf = _cmp_read_json(os.path.join(job_dir, "manifest.json"))
        req = _cmp_read_json(os.path.join(job_dir, "request.json"))
        lora_name = mf.get("lora_filename") or (req or {}).get("lora_name") or name
        # 每个 LoRA 的对比历史互相隔离：只返回当前 LoRA 的任务。
        if lora_filter and lora_name != lora_filter:
            continue
        sheet = mf.get("sheet") or ("sheet.png" if os.path.exists(os.path.join(job_dir, "sheet.png")) else "")
        if not sheet:
            continue
        try:
            mtime = os.path.getmtime(os.path.join(job_dir, sheet))
        except OSError:
            mtime = os.path.getmtime(job_dir)
        items.append({
            "id": name,
            "title": lora_name,
            "lora_name": lora_name,
            "base": mf.get("base_model_filename") or "",
            "created_at": mf.get("created_at") or "",
            "mtime": mtime,
            "seed": mf.get("seed"),
            "prompt": mf.get("optimized_prompt") or mf.get("user_prompt") or "",
            "raw_prompt": mf.get("raw_prompt") or mf.get("user_prompt") or "",
            "optimized_prompt": mf.get("optimized_prompt") or "",
            "prompt_rewritten": bool(mf.get("prompt_rewritten")),
            "prompt_optimizer": mf.get("prompt_optimizer") or {},
            "weight": mf.get("lora_weight"),
            "resolution": mf.get("resolution") or [0, 0],
            "upscale_rate": mf.get("upscale_rate") or 1.0,
            "sampler": mf.get("sampler") or "",
            "steps": mf.get("steps") or 0,
            "cfg_scale": mf.get("cfg_scale") or 0,
            "other_loras": mf.get("other_loras") or [],
            "variants": [
                {"word": v.get("word") or "", "none": bool(v.get("none")),
                 "deduped": bool(v.get("deduped"))}
                for v in (mf.get("variants") or []) if isinstance(v, dict)
            ],
            "sheet": sheet,
            "status": mf.get("status") or "done",
        })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return {"items": items}


@app.get("/api/trigger-compare/image")
def api_trig_compare_image(job: str, name: str):
    job_dir = _cmp_job_dir(job)
    fname = os.path.basename(str(name or ""))
    path = os.path.join(job_dir, fname)
    if not fname or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="图片不存在")
    return FileResponse(path)


@app.post("/api/trigger-compare/cancel")
def api_trig_compare_cancel(payload: dict):
    job_id = str((payload or {}).get("job_id") or "")
    job_dir = _cmp_job_dir(job_id)
    if not os.path.isdir(job_dir):
        raise HTTPException(status_code=404, detail="任务不存在")
    with open(os.path.join(job_dir, "cancel.flag"), "w", encoding="utf-8") as f:
        f.write(str(time.time()))
    # 正在采样中的那张要直接打断；排队中的由 worker 下一轮检查 flag 退出。
    # ComfyUI 没响应时不能假装「已打断」，把结果带回前端提示用户当前张可能仍会出完。
    comfy = {"interrupt": False, "clear_queue": False}
    try:
        req = urllib.request.Request(
            COMFY_URL + "/interrupt", data=b"{}",
            headers={"Content-Type": "application/json"}, method="POST",
        )
        urllib.request.urlopen(req, timeout=8).read()
        comfy["interrupt"] = True
    except Exception:
        pass
    try:
        req = urllib.request.Request(
            COMFY_URL + "/queue", data=json.dumps({"clear": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        urllib.request.urlopen(req, timeout=8).read()
        comfy["clear_queue"] = True
    except Exception:
        pass
    return {"ok": True, "comfy": comfy}


@app.post("/api/trigger-compare/delete")
def api_trig_compare_delete(payload: dict):
    job_id = str((payload or {}).get("job_id") or "")
    job_dir = _cmp_job_dir(job_id)
    if _cmp_proc_alive(job_id):
        raise HTTPException(status_code=409, detail="任务还在生成中，请先取消再删除")
    if not os.path.isdir(job_dir):
        raise HTTPException(status_code=404, detail="任务不存在")

    # 先按 manifest 明确删除大图和它的各触发词小图；只处理本任务目录内的 basename。
    # 已被用户移走/改名的文件跳过，不向目录外搜索，也不删除任务目录之外的任何文件。
    manifest = _cmp_read_json(os.path.join(job_dir, "manifest.json"))
    image_names = {"sheet.png", manifest.get("sheet")}
    for variant in manifest.get("variants") or []:
        if isinstance(variant, dict):
            image_names.add(variant.get("image"))

    for name in image_names:
        path = _cmp_safe_job_file(job_dir, str(name or ""))
        if path and os.path.isfile(path):
            os.remove(path)

    # 兜底清理目录内剩余图片（例如失败/取消任务未写进 manifest 的 NN_*.png），随后删除元数据。
    for fname in os.listdir(job_dir):
        if fname.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            path = _cmp_safe_job_file(job_dir, fname)
            if path and os.path.isfile(path):
                os.remove(path)

    shutil.rmtree(job_dir, ignore_errors=False)
    _CMP_PROCS.pop(job_id, None)
    return {"ok": True}


@app.post("/api/trigger-compare/open-folder")
def api_trig_compare_open_folder(payload: dict):
    job_id = str((payload or {}).get("job_id") or "")
    job_dir = _cmp_job_dir(job_id)
    if not os.path.isdir(job_dir):
        raise HTTPException(status_code=404, detail="任务不存在")
    sheet = os.path.join(job_dir, "sheet.png")
    try:
        if os.name == "nt":
            if os.path.exists(sheet):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(sheet)])
            else:
                os.startfile(job_dir)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", job_dir])
        else:
            subprocess.Popen(["xdg-open", job_dir])
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"无法打开文件夹：{e}")
    return {"ok": True, "path": job_dir}


# ============================================================   存储清理
# 设计底线（本地应用、无云端回拉）：
#   - 孤儿/成品/参考图一律「只扫描标记 + 用户二次确认后删除」，绝不自动删；
#   - 只有 ComfyUI temp 里超过 24h 的中间文件允许启动时自动清（任务完成即无意义）；
#   - 删 uploads 副本前校验路径必须在 UPLOAD_DIR 内、且没有别的 file 行共用；
#   - 删 output/input 只允许白名单图片后缀，且 realpath 不得逃出对应根目录。
COMFY_ROOT = _paths.path("comfyui_root")
TEMP_DIR = os.path.join(COMFY_ROOT, "temp")
INPUT_DIR = os.path.join(COMFY_ROOT, "input")
OUTPUT_DIR = os.path.join(COMFY_ROOT, "output")
MAINT_STATE_PATH = os.path.join(HERE, "data", "maint_state.json")
CLEAN_BACKUP_DIR = os.path.join(os.path.dirname(HERE), "out")
IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
DIR_ZONES = {"output": OUTPUT_DIR, "input": INPUT_DIR}
LOG_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+\.log$")


# 锁图（人物 FaceID / IP-Adapter / DWPose）依赖的是 SDXL 那套外挂模型，
# SDXL 底模清掉之后这些文件也一起没了，锁图整条链已经跑不通。
# 这里按磁盘实况探测，前端据此决定「锁图」按钮和「按这张重画（锁脸）」菜单要不要露出来；
# 以后把模型装回来，按钮会自己回来，不用改代码。
_LOCK_MODEL_SPEC = [
    # (模型子目录, 文件名必须同时包含的关键词, 缺了怎么跟用户说)
    ("ipadapter", ("faceid-plusv2", "sdxl"), "FaceID-PlusV2（ip-adapter-faceid-plusv2_sdxl）"),
    ("clip_vision", ("clip-vit-h",), "CLIP Vision（CLIP-ViT-H）"),
    ("loras", ("ip-adapter-faceid", "sdxl"), "FaceID 配套 LoRA（ip-adapter-faceid_sdxl_lora）"),
]
_lock_ready_cache = {"at": 0.0, "val": None}


def _lock_models() -> dict:
    """锁图需要的三个模型是否都在盘上。结果缓存 60 秒，避免每次开面板都扫目录。"""
    now = time.time()
    if _lock_ready_cache["val"] is not None and now - _lock_ready_cache["at"] < 60:
        return _lock_ready_cache["val"]
    models = os.path.join(COMFY_ROOT, "models")
    missing = []
    for sub, keys, label in _LOCK_MODEL_SPEC:
        d = os.path.join(models, sub)
        found = False
        if os.path.isdir(d):
            for root, _dirs, files in os.walk(d):
                for fn in files:
                    low = fn.lower()
                    if all(k in low for k in keys):
                        found = True
                        break
                if found:
                    break
        if not found:
            missing.append(label)
    val = {"ready": not missing, "missing": missing}
    _lock_ready_cache.update({"at": now, "val": val})
    return val


@app.get("/api/lock-ready")
def api_lock_ready():
    info = dict(_lock_models())
    info["note"] = (
        "锁图可用"
        if info["ready"]
        else "锁图依赖的 SDXL 外挂模型（FaceID / CLIP Vision / 配套 LoRA）不在盘上，锁图按钮已隐藏"
    )
    return info


# ---------------------------------------------------------------- 系统直连（不经过本地大模型）

# 面板「常用指令 → 系统直连」以前只是往输入框塞一句 ⟦CMP-UPSCALE⟧ 文本，
# 实际上还得走一遍本地大模型（而且三份 system 里都没有这个 token 的规则）。
# 现在改成真直连：前端点一下就 POST 这里，服务端起子进程跑 tools/direct_upscale.py，
# 拼好工作流直接提交 ComfyUI，结果落回对话（file 行 + chat_message 行），刷新就能看到。
_DIRECT_LOCK = threading.Lock()
_DIRECT_FAMILY_KEYS = (
    ("krea2", ("krea", "kroma", "wevisone")),
    ("anima", ("anima", "moss")),
)


def _image_family(path: str) -> str:
    """按 PNG 内嵌工作流 / 参数猜这张图是哪个家族出的，用来拦住「用错链放大」。"""
    blob = ""
    try:
        info = _png_info(path) or {}
        for k in ("workflow", "prompt", "parameters", "Workflow"):
            v = info.get(k)
            if v:
                blob += str(v)
    except Exception:
        blob = ""
    if not blob:
        try:
            with open(path, "rb") as f:
                blob = f.read(2_000_000).decode("utf-8", "ignore")
        except Exception:
            return ""
    low = blob.lower()
    for fam, keys in _DIRECT_FAMILY_KEYS:
        if any(k in low for k in keys):
            return fam
    return ""


def _direct_source(chat_id: str, payload: dict) -> str:
    """直连的源图：显式 file_id > 显式 path > 本对话最后一张存在的图。"""
    fid = str(payload.get("file_id") or "").strip()
    if fid:
        row = _file_row(fid)
        p = (row or {}).get("path") or ""
        if p and os.path.isfile(p):
            return p
    p = str(payload.get("path") or "").strip()
    if p and os.path.isfile(p):
        return p
    for it in reversed(chat_images(chat_id) or []):
        if it.get("exists") and it.get("path"):
            return it["path"]
    return ""


def _direct_writeback(
    chat_id: str,
    out_path: str,
    mode: str,
    seconds,
    src_path: str = "",
    family: str = "",
    scale=None,
) -> dict:
    """把直连产物按 OWUI 自己的格式落库：uploads 里的文件 + file 行 + chat_message 行。"""
    if out_path and not os.path.isfile(out_path):
        # 兜底：路径被编码搞坏时，按文件名去 output 里找刚生成的那个。
        base = os.path.basename(out_path.replace("\\", "/"))
        out_root = os.path.join(COMFY_ROOT, "output")
        newest, newest_at = "", 0.0
        if base and os.path.isdir(out_root):
            for root, _dirs, files in os.walk(out_root):
                if base not in files:
                    continue
                cand = os.path.join(root, base)
                try:
                    at = os.path.getmtime(cand)
                except OSError:
                    continue
                if at > newest_at:
                    newest, newest_at = cand, at
        if newest:
            out_path = newest
    if not out_path or not os.path.isfile(out_path):
        raise HTTPException(500, "直连跑完了但没找到产物文件")
    con = db()
    try:
        chat = con.execute("SELECT user_id FROM chat WHERE id=?", (chat_id,)).fetchone()
        if not chat:
            raise HTTPException(404, "对话不存在")
        uid = chat["user_id"]
        last = con.execute(
            "SELECT id, data FROM chat_message WHERE chat_id=? ORDER BY created_at DESC, id DESC LIMIT 1",
            (chat_id,),
        ).fetchone()
        mid = f"{chat_id}-{uuid.uuid4()}"
        short_new = mid[len(chat_id) + 1:]
        parent_short = ""
        if last:
            lid = str(last["id"] or "")
            parent_short = lid[len(chat_id) + 1:] if lid.startswith(chat_id + "-") else lid
        model_row = con.execute(
            "SELECT model_id FROM chat_message WHERE chat_id=? AND model_id IS NOT NULL "
            "AND model_id != '' ORDER BY created_at DESC LIMIT 1",
            (chat_id,),
        ).fetchone()
        model_id = (model_row["model_id"] if model_row else "") or ""

        fid = str(uuid.uuid4())
        base = os.path.basename(out_path)
        os.makedirs(UPLOAD_DIR, exist_ok=True)
        dst = os.path.join(UPLOAD_DIR, f"{fid}_{base}")
        shutil.copyfile(out_path, dst)
        now = int(time.time())
        # 直连产物也要有「面板快照」，否则详情里会被当成「早期版本的图」。
        # 字段按 entry=upscale 走前端专用分支（入口 / 倍率 / 源图 / 做法 / 本张种子）。
        _seed = None
        try:
            _seed = summarize((_png_info(out_path) or {}).get("workflow") or {}).get("seed")
        except Exception:
            _seed = None
        try:
            _scale_v = float(scale) if scale not in (None, "") else None
        except (TypeError, ValueError):
            _scale_v = None
        panel = {
            "v": "",
            "entry": "upscale",
            "entry_label": "系统直连放大",
            "scale": _scale_v,
            "source": _clean_upload_name(src_path) if src_path else "",
            "source_path": src_path or "",
            "mode": mode,
            "seed": _seed,
            "direct": True,
            "family": family,
            "notes": [mode],
        }
        meta = {
            "name": base,
            "content_type": "image/png",
            "size": os.path.getsize(dst),
            "file_hash": "",
            "data": {
                "chat_id": chat_id,
                "message_id": mid,
                "direct": True,
                "panel": panel,
            },
        }
        con.execute(
            "INSERT INTO file (id, user_id, filename, meta, created_at, hash, data, updated_at, path) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (fid, uid, base, json.dumps(meta, ensure_ascii=False), now, "", "{}", now, dst),
        )
        text = f"（系统直连）{mode}，用时 {seconds} 秒 —— 这条没过本地大模型。"
        files = [
            {
                "type": "image",
                "id": fid,
                "url": f"/api/v1/files/{fid}/content",
                "name": base,
                "content_type": "image/png",
            }
        ]
        con.execute(
            "INSERT INTO chat_message "
            "(id, chat_id, user_id, role, parent_id, content, model_id, files, done, created_at, updated_at, data) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                mid,
                chat_id,
                uid,
                "assistant",
                parent_short,
                json.dumps(text, ensure_ascii=False),
                model_id,
                json.dumps(files, ensure_ascii=False),
                1,
                now,
                now,
                json.dumps(
                    {"childrenIds": [], "modelIdx": 0, "meta_direct": {"mode": mode, "seconds": seconds}},
                    ensure_ascii=False,
                ),
            ),
        )
        if last:
            d = _j(last["data"], {}) or {}
            ch = list(d.get("childrenIds") or [])
            if short_new not in ch:
                ch.append(short_new)
            d["childrenIds"] = ch
            con.execute(
                "UPDATE chat_message SET data=? WHERE id=?",
                (json.dumps(d, ensure_ascii=False), last["id"]),
            )
        con.execute(
            "UPDATE chat SET updated_at=?, current_message_id=? WHERE id=?",
            (now, mid, chat_id),
        )
        con.commit()
        return {"file_id": fid, "message_id": mid, "path": dst, "name": base}
    finally:
        con.close()


@app.post("/api/upscale-direct")
def api_upscale_direct(payload: dict):
    """面板「系统直连」：真跑 ComfyUI，不经过本地大模型。"""
    chat_id = str(payload.get("chat_id") or "").strip()
    if not chat_id:
        raise HTTPException(400, "缺少 chat_id")
    family = str(payload.get("family") or "anima").lower()
    if family not in ("anima", "krea2"):
        raise HTTPException(400, "family 只能是 anima / krea2")
    try:
        scale = float(payload.get("scale") or 2.0)
    except (TypeError, ValueError):
        scale = 2.0
    src = _direct_source(chat_id, payload)
    if not src:
        raise HTTPException(400, "这个对话里还没有可以放大的图")
    got = _image_family(src)
    if got and got != family:
        raise HTTPException(
            409,
            f"这张图是 {got} 出的，不能走 {family} 的直连链（会换一套底模重新解释，画面会变）。"
            f"换到 {got} 那一栏点。",
        )
    if not _DIRECT_LOCK.acquire(blocking=False):
        raise HTTPException(429, "已经有一条直连在跑，等它结束再点")
    try:
        py = _paths.get("openwebui_python") or sys.executable
        script = os.path.join(PROJECT_ROOT, "tools", "direct_upscale.py")
        arg = json.dumps(
            {"path": src, "family": family, "scale": scale, "prefix": "edit/direct"},
            ensure_ascii=False,
        )
        t0 = time.time()
        # 子进程的输出必须钉死 UTF-8：Windows 上重定向时 python 默认走 cp936，
        # 中文路径会被解码坏掉（表现为「产物文件找不到」）。
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        try:
            proc = subprocess.run(
                [py, script, arg],
                capture_output=True,
                text=True,
                timeout=1850,
                cwd=PROJECT_ROOT,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
        except subprocess.TimeoutExpired:
            raise HTTPException(504, "直连跑了 30 分钟还没结束，已中断")
        out = {}
        for line in reversed((proc.stdout or "").strip().splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    out = json.loads(line)
                    break
                except Exception:
                    continue
        if not out.get("ok"):
            raise HTTPException(500, str(out.get("error") or (proc.stderr or "")[-400:] or "直连失败"))
        saved = _direct_writeback(
            chat_id,
            out.get("path") or "",
            out.get("mode") or "",
            out.get("seconds"),
            src_path=src,
            family=family,
            scale=scale,
        )
        return {
            "ok": True,
            "src": os.path.basename(src),
            "mode": out.get("mode"),
            "seconds": out.get("seconds"),
            "wall": round(time.time() - t0, 1),
            **saved,
        }
    finally:
        _DIRECT_LOCK.release()


def _dir_stat(path: str) -> dict:
    total, count, newest = 0, 0, 0.0
    if path and os.path.isdir(path):
        for root, _dirs, files in os.walk(path):
            for fn in files:
                try:
                    st = os.stat(os.path.join(root, fn))
                    total += st.st_size
                    count += 1
                    newest = max(newest, st.st_mtime)
                except OSError:
                    pass
    return {"bytes": total, "count": count, "newest": newest}


def _referenced_file_ids(con) -> set:
    ref = set()
    for row in con.execute("SELECT files FROM chat_message"):
        for f in _j(row["files"], []) or []:
            if isinstance(f, dict) and f.get("id"):
                ref.add(f["id"])
    return ref


def _orphan_scan(con, include_unattached: bool = True) -> dict:
    """返回两类无引用文件：
    orphans   —— 带 chat_id（会话可能已删或消息已删），主清理对象；
    unattached —— 连 chat_id 都没有（可能是输入框传了没发的图），只提示不默认选。
    """
    ref = _referenced_file_ids(con)
    orphans, unattached = [], []
    for r in con.execute("SELECT id, filename, path, meta, created_at FROM file").fetchall():
        if r["id"] in ref:
            continue
        data = (_j(r["meta"], {}) or {}).get("data") or {}
        cid = str(data.get("chat_id") or "")
        path = r["path"] or ""
        exists = bool(path and os.path.exists(path))
        size = 0
        if exists:
            try:
                size = os.path.getsize(path)
            except OSError:
                pass
        item = {
            "id": r["id"],
            "name": r["filename"] or os.path.basename(path),
            "path": path,
            "exists": exists,
            "size": size,
            "created": r["created_at"],
            "chat_id": cid,
            "message_id": str(data.get("message_id") or ""),
            "chat_alive": bool(cid and con.execute("SELECT 1 FROM chat WHERE id=?", (cid,)).fetchone()),
            "thumb": f"/api/thumb?file_id={r['id']}",
        }
        if cid:
            orphans.append(item)
        elif include_unattached:
            unattached.append(item)
    return {"orphans": orphans, "unattached": unattached}


def _safe_under(root: str, target: str) -> bool:
    try:
        root_real = os.path.realpath(root)
        target_real = os.path.realpath(target)
        return os.path.commonpath([root_real, target_real]) == root_real
    except (ValueError, OSError):
        return False


@app.get("/api/maintenance/scan")
def api_maint_scan():
    con = db()
    try:
        groups = _orphan_scan(con)
    finally:
        con.close()

    logs = []
    for fn in sorted(os.listdir(PANEL_DIR)) if os.path.isdir(PANEL_DIR) else []:
        if LOG_NAME_RE.match(fn):
            fp = os.path.join(PANEL_DIR, fn)
            try:
                logs.append({"name": fn, "bytes": os.path.getsize(fp), "mtime": os.path.getmtime(fp)})
            except OSError:
                pass

    return {
        "ok": True,
        "disk": shutil.disk_usage(PANEL_DIR)._asdict(),
        "dirs": {
            "uploads": _dir_stat(UPLOAD_DIR),
            "output": _dir_stat(OUTPUT_DIR),
            "input": _dir_stat(INPUT_DIR),
            "temp": _dir_stat(TEMP_DIR),
            "cache": _dir_stat(CACHE_DIR),
        },
        "orphans": groups["orphans"],
        "unattached": groups["unattached"],
        "logs": logs,
    }


def _backup_orphans(items: list) -> str:
    os.makedirs(CLEAN_BACKUP_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    path = os.path.join(CLEAN_BACKUP_DIR, f"orphans_backup_{stamp}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    return path


@app.post("/api/maintenance/orphans/clean")
def api_maint_orphans_clean(payload: dict):
    """删除无消息引用的 file 记录 + uploads 副本。
    ids 为空时删除全部「带 chat_id」的孤儿；unattached 必须显式传 ids 才会删。
    """
    ids = payload.get("ids")
    pick = {str(x) for x in ids} if isinstance(ids, list) and ids else None
    include_unattached = bool(payload.get("include_unattached"))

    con = db()
    removed, skipped, freed = [], [], 0
    backup_path = ""
    try:
        groups = _orphan_scan(con)
        candidates = list(groups["orphans"])
        if include_unattached:
            candidates += list(groups["unattached"])
        if pick is not None:
            candidates = [x for x in candidates if x["id"] in pick]
        if not candidates:
            return {"ok": True, "removed": [], "count": 0, "freed": 0, "skipped": [], "backup": ""}

        backup_path = _backup_orphans(candidates)
        all_rows = {r["id"]: dict(r) for r in con.execute("SELECT id, path FROM file").fetchall()}
        path_owners = {}
        for fid, r in all_rows.items():
            p = (r.get("path") or "").strip().lower()
            if p:
                path_owners.setdefault(p, []).append(fid)

        for it in candidates:
            fid, path = it["id"], (it.get("path") or "").strip()
            if path and not _safe_under(UPLOAD_DIR, path):
                skipped.append({"id": fid, "reason": "路径不在 uploads 目录"})
                continue
            owners = [x for x in path_owners.get(path.lower(), []) if x != fid] if path else []
            if owners:
                skipped.append({"id": fid, "reason": "文件被其他记录共用"})
                continue
            if path and os.path.exists(path):
                try:
                    freed += os.path.getsize(path)
                    os.remove(path)
                except OSError as e:
                    skipped.append({"id": fid, "reason": f"删文件失败：{e}"})
                    continue
            thumb = os.path.join(CACHE_DIR, f"{fid}.jpg")
            if os.path.exists(thumb):
                try:
                    os.remove(thumb)
                except OSError:
                    pass
            con.execute("DELETE FROM file WHERE id=?", (fid,))
            removed.append(fid)
        con.commit()
    finally:
        con.close()

    return {
        "ok": True,
        "removed": removed,
        "count": len(removed),
        "freed": freed,
        "skipped": skipped,
        "backup": backup_path,
    }


def _clean_temp_files(older_hours: float = 24.0) -> dict:
    cutoff = time.time() - older_hours * 3600.0
    removed, freed = 0, 0
    if not os.path.isdir(TEMP_DIR):
        return {"removed": 0, "freed": 0}
    for root, _dirs, files in os.walk(TEMP_DIR):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                if os.path.getmtime(fp) >= cutoff:
                    continue
                sz = os.path.getsize(fp)
                os.remove(fp)
                removed += 1
                freed += sz
            except OSError:
                pass
    return {"removed": removed, "freed": freed}


@app.post("/api/maintenance/temp/clean")
def api_maint_temp_clean(payload: dict = None):
    hours = float((payload or {}).get("older_hours") or 24)
    return {"ok": True, **_clean_temp_files(hours)}


@app.post("/api/maintenance/logs/clean")
def api_maint_logs_clean(payload: dict):
    names = payload.get("names") or []
    if not isinstance(names, list):
        raise HTTPException(400, "names 必须是列表")
    removed, skipped, freed = [], [], 0
    for name in names:
        name = os.path.basename(str(name))
        if not LOG_NAME_RE.match(name):
            skipped.append({"name": name, "reason": "只允许删除 .log"})
            continue
        fp = os.path.join(PANEL_DIR, name)
        if not _safe_under(PANEL_DIR, fp) or not os.path.exists(fp):
            continue
        try:
            freed += os.path.getsize(fp)
            os.remove(fp)
            removed.append(name)
        except OSError as e:
            skipped.append({"name": name, "reason": f"文件被占用或无权限：{e}"})
    return {"ok": True, "removed": removed, "freed": freed, "skipped": skipped}


def _upload_origin_names() -> set:
    """uploads 文件名形如 <uuid>_<原始名>，收集原始名用于提示 output/input 是否已有对话副本。"""
    names = set()
    try:
        for fn in os.listdir(UPLOAD_DIR):
            if "_" in fn:
                names.add(fn.split("_", 1)[1].lower())
            else:
                names.add(fn.lower())
    except OSError:
        pass
    return names


@app.get("/api/maintenance/browse")
def api_maint_browse(zone: str = Query(...), limit: int = Query(800)):
    root = DIR_ZONES.get(zone)
    if not root:
        raise HTTPException(400, "zone 只能是 output / input")
    if not os.path.isdir(root):
        return {"ok": True, "zone": zone, "root": root, "items": []}
    origins = _upload_origin_names()
    items = []
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            ext = os.path.splitext(fn)[1].lower()
            if ext not in IMG_EXTS:
                continue
            fp = os.path.join(dirpath, fn)
            try:
                st = os.stat(fp)
            except OSError:
                continue
            rel = os.path.relpath(fp, root)
            items.append({
                "rel": rel,
                "name": fn,
                "size": st.st_size,
                "mtime": st.st_mtime,
                "in_uploads": fn.lower() in origins,
                "url": f"/api/maintenance/raw?zone={zone}&rel={quote(rel)}",
                "thumb": f"/api/maintenance/thumb?zone={zone}&rel={quote(rel)}",
            })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return {"ok": True, "zone": zone, "root": root, "items": items[: max(1, min(limit, 2000))], "total": len(items)}


@app.get("/api/maintenance/raw")
def api_maint_raw(zone: str = Query(...), rel: str = Query(...)):
    root = DIR_ZONES.get(zone)
    if not root:
        raise HTTPException(400, "bad zone")
    target = os.path.normpath(os.path.join(root, rel))
    if not _safe_under(root, target) or not os.path.isfile(target):
        raise HTTPException(404, "not found")
    return FileResponse(target, headers={"Cache-Control": "max-age=3600"})


def _maint_thumb(zone: str, target: str) -> str:
    """a：成品网格之前直接用原图（4–20MB PNG），滚轮每一屏都要解码超大图导致卡顿；
    这里按 路径+mtime+大小 生成 420px JPEG 缩略图缓存（CACHE_DIR/maint_<hash>.jpg）。"""
    try:
        st = os.stat(target)
        key = hashlib.sha1(f"{zone}|{os.path.realpath(target)}|{int(st.st_mtime)}|{st.st_size}".encode("utf-8")).hexdigest()[:20]
        dst = os.path.join(CACHE_DIR, f"maint_{key}.jpg")
        if os.path.exists(dst) and os.path.getmtime(dst) >= st.st_mtime:
            return dst
        from PIL import Image

        os.makedirs(CACHE_DIR, exist_ok=True)
        with Image.open(target) as im:
            im = im.convert("RGB")
            im.thumbnail((420, 420), Image.LANCZOS)
            im.save(dst, "JPEG", quality=82)
        return dst
    except Exception:
        return target


@app.get("/api/maintenance/thumb")
def api_maint_thumb(zone: str = Query(...), rel: str = Query(...)):
    root = DIR_ZONES.get(zone)
    if not root:
        raise HTTPException(400, "bad zone")
    target = os.path.normpath(os.path.join(root, rel))
    if not _safe_under(root, target) or not os.path.isfile(target):
        raise HTTPException(404, "not found")
    media = "image/jpeg"
    path = _maint_thumb(zone, target)
    if path == target:
        ext = os.path.splitext(target)[1].lower()
        media = "image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg")
    return FileResponse(path, media_type=media, headers={"Cache-Control": "max-age=3600"})


@app.post("/api/maintenance/dir/delete")
def api_maint_dir_delete(payload: dict):
    """删除 output/input 里的原件。不碰 uploads 对话副本，所以已发送的对话图不受影响；
    但 ComfyUI 输出目录/输入目录里的文件会真的消失。近 60 秒修改的跳过，避免删正在写的图。
    """
    zone = str(payload.get("zone") or "")
    root = DIR_ZONES.get(zone)
    rels = payload.get("rels") or []
    if not root:
        raise HTTPException(400, "zone 只能是 output / input")
    if not isinstance(rels, list) or not rels:
        raise HTTPException(400, "rels 不能为空")

    removed, skipped, freed = [], [], 0
    now = time.time()
    for rel in rels:
        rel = str(rel)
        target = os.path.normpath(os.path.join(root, rel))
        if not _safe_under(root, target):
            skipped.append({"rel": rel, "reason": "路径越界"})
            continue
        if os.path.splitext(target)[1].lower() not in IMG_EXTS:
            skipped.append({"rel": rel, "reason": "非图片后缀"})
            continue
        if not os.path.isfile(target):
            skipped.append({"rel": rel, "reason": "文件不存在"})
            continue
        try:
            if now - os.path.getmtime(target) < 60:
                skipped.append({"rel": rel, "reason": "刚生成，可能仍在写入"})
                continue
            freed += os.path.getsize(target)
            os.remove(target)
            removed.append(rel)
        except OSError as e:
            skipped.append({"rel": rel, "reason": str(e)})
    return {"ok": True, "removed": removed, "count": len(removed), "freed": freed, "skipped": skipped}


def _startup_maintenance():
    """每天最多跑一次无风险清理：24h 前的 ComfyUI temp。任何异常都不能影响服务启动。"""
    try:
        today = time.strftime("%Y-%m-%d")
        state = {}
        if os.path.exists(MAINT_STATE_PATH):
            try:
                with open(MAINT_STATE_PATH, "r", encoding="utf-8") as f:
                    state = json.load(f) or {}
            except Exception:
                state = {}
        if state.get("temp_clean_date") == today:
            return
        res = _clean_temp_files(24)
        state["temp_clean_date"] = today
        state["last_temp_clean"] = res
        os.makedirs(os.path.dirname(MAINT_STATE_PATH), exist_ok=True)
        with open(MAINT_STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
        if res.get("removed"):
            print(f"[gallery] startup temp clean: {res['removed']} files, {res['freed']/1048576:.1f} MB")
    except Exception as e:
        print(f"[gallery] startup maintenance skipped: {e}")


if __name__ == "__main__":
    import uvicorn

    _startup_maintenance()
    print(f"[gallery] http://127.0.0.1:{PORT}")
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
