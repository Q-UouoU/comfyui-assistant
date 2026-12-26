# -*- coding: utf-8 -*-
"""封面图入库前的处理：带生成信息的原样保留，不带生成信息的自动压缩。

为什么这么做
------------
1. Civitai 抓来的封面、用户手选的封面经常是 2~6MB 的 PNG，面板卡片只显示成小图，
   原图直接塞进 assets/lora_covers 属于纯占地方。
2. 但生成图里有时带着提示词/种子（A1111 的 `parameters`、ComfyUI 的 `prompt`/`workflow`、
   NovelAI 的 `Comment`），压缩成 JPEG 会把这部分信息抹掉，所以这类图不压，原样存。
3. 没有生成信息（比如从聊天软件转存、被平台洗过 metadata 的图）→ 压成 JPEG，
   长边最多 1400px、质量 88，视觉上基本看不出差别。
"""
from __future__ import annotations

import io
import os
from typing import Any, Dict

from PIL import Image

# 带这些关键字就认为图里存着生成信息
_META_KEYS = {
    "parameters", "prompt", "workflow", "comment", "description",
    "sd-metadata", "invokeai_metadata", "dream", "software",
}
# Software 单独判断：很多截图工具也写 Software，只有同时出现提示词字段才算生成信息
_SOFT_KEYS = {"software"}
_GEN_HINTS = (b"negative prompt", b"steps:", b'"class_type"', b'"nodes"', b"cfg scale", b"sampler")


def sniff_ext(raw: bytes) -> str:
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if raw[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return ".webp"
    return ""


def _png_text_keys(raw: bytes) -> list:
    keys = []
    i = 8
    n = len(raw)
    while i + 8 <= n:
        try:
            ln = int.from_bytes(raw[i:i + 4], "big")
            typ = raw[i + 4:i + 8]
        except Exception:
            break
        if typ in (b"tEXt", b"iTXt", b"zTXt"):
            body = raw[i + 8:i + 8 + ln]
            keys.append(body.split(b"\x00", 1)[0].decode("latin-1", "ignore").strip().lower())
        i += 12 + ln
        if typ == b"IEND":
            break
    return keys


def has_generation_meta(raw: bytes) -> bool:
    """判断这张图是否带着生成参数（提示词 / 种子 / 工作流）。"""
    ext = sniff_ext(raw)
    if ext == ".png":
        keys = [k for k in _png_text_keys(raw) if k]
        if any(k in _META_KEYS - _SOFT_KEYS for k in keys):
            return True
        if any(k in _SOFT_KEYS for k in keys):
            # Software 之外还得有提示词类的实际内容才算
            low = raw.lower()
            return any(h in low for h in _GEN_HINTS)
        return False
    if ext in (".jpg", ".webp"):
        try:
            with Image.open(io.BytesIO(raw)) as im:
                info_txt = " ".join(str(v) for v in (im.info or {}).values()).lower()
        except Exception:
            info_txt = ""
        low = raw[:200000].lower()
        blob = (info_txt + " " + low.decode("latin-1", "ignore")).lower()
        return any(h.decode() in blob for h in _GEN_HINTS) or "parameters" in blob
    return False


def prepare_cover(raw: bytes, stem: str, max_edge: int = 1400,
                  keep_kb: int = 400) -> Dict[str, Any]:
    """返回 {ext, data, compressed, note}。带生成信息的图不压。"""
    stem = stem or "lora"
    ext = sniff_ext(raw) or ".jpg"
    if has_generation_meta(raw):
        return {"ext": ext, "data": raw, "compressed": False,
                "note": "图里带生成信息，原图保存"}

    try:
        with Image.open(io.BytesIO(raw)) as im:
            w, h = im.size
            small_enough = len(raw) <= keep_kb * 1024 and max(w, h) <= max_edge
            if small_enough:
                return {"ext": ext, "data": raw, "compressed": False, "note": ""}
            im2 = im.convert("RGBA") if im.mode in ("RGBA", "LA", "P") else im.convert("RGB")
            if im2.mode == "RGBA":
                bg = Image.new("RGB", im2.size, (255, 255, 255))
                bg.paste(im2, mask=im2.split()[-1])
                im2 = bg
            im2.thumbnail((max_edge, max_edge), Image.LANCZOS)
            buf = io.BytesIO()
            im2.save(buf, "JPEG", quality=88, optimize=True, progressive=True)
            out = buf.getvalue()
            if len(out) >= len(raw):
                return {"ext": ext, "data": raw, "compressed": False, "note": ""}
            return {"ext": ".jpg", "data": out, "compressed": True,
                    "note": f"无生成信息，已压缩 {len(raw)/1048576:.1f}MB → {len(out)/1048576:.2f}MB"}
    except Exception:
        return {"ext": ext, "data": raw, "compressed": False, "note": ""}


def cover_filename(stem: str, ext: str) -> str:
    return os.path.splitext(stem)[0] + ext
