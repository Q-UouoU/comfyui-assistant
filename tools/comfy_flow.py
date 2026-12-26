"""
title: ComfyUI 工作流
author: local
version: 1.0
description: 按需拼装 ComfyUI 工作流：底模、LoRA 链、尺寸、步数、CFG、采样器、二次放大都能现场指定
"""

import asyncio
import functools
import json
import os
import random
import re
import subprocess
import time
import unicodedata
import uuid
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import unquote

import httpx

# ================================================================
#   路径总闸：外部目录（ComfyUI / Open WebUI / 文字模型 / LoRA）一律从
# <项目根>/config/paths.json 读，本文件不写死任何盘符路径。
# 本文件在 Open WebUI 里是从数据库载入的（__file__ 是临时文件），所以项目根靠启动器
# serve.py 设的 CMP_HOME 环境变量；直接 import tools/comfy_flow.py 时靠 __file__ 反推。
# ================================================================
def _load_cmp_paths():
    import importlib.util
    cands = []
    home = (os.environ.get("CMP_HOME") or "").strip().strip('"')
    if home:
        cands.append(os.path.join(home, "tools", "cmp_paths.py"))
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        cands.append(os.path.join(here, "cmp_paths.py"))
        cands.append(os.path.join(os.path.dirname(here), "tools", "cmp_paths.py"))
    except Exception:
        pass
    for p in cands:
        if p and os.path.isfile(p):
            try:
                spec = importlib.util.spec_from_file_location("cmp_paths", p)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
            except Exception:
                continue
    return None


_CMP_PATHS = _load_cmp_paths()
PROJECT_ROOT = ""


def _pp(key, default=""):
    """路径表取值（外部目录）；路径模块不可用时退回 default。"""
    if _CMP_PATHS is not None:
        try:
            v = _CMP_PATHS.path(key)
            if v:
                return v
        except Exception:
            pass
    return default


def _ppl(key):
    if _CMP_PATHS is not None:
        try:
            return list(_CMP_PATHS.paths(key))
        except Exception:
            pass
    return []


def _proj(*parts):
    """项目内目录：先定位项目根（CMP_HOME / __file__），再拼相对段。"""
    root = PROJECT_ROOT
    if not root and _CMP_PATHS is not None:
        try:
            root = str(_CMP_PATHS.project_root())
        except Exception:
            root = ""
    if not root:
        home = (os.environ.get("CMP_HOME") or "").strip().strip('"')
        if home and os.path.isdir(home):
            root = home
    if not root:
        try:
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        except Exception:
            root = ""
    if not parts:
        return root
    return os.path.join(root, *parts) if root else os.path.join(*parts)


COMFY = "http://127.0.0.1:8188"

DEFAULT_CKPT = "illustriousXL10_v10(Nyalia用)(擅人).safetensors"
DEFAULT_LORA = "nyalia画风-Illustriou_NoobAI(触发词_nyaliahuafeng)(civit id_2007290).safetensors"
TRIGGER = "nyaliahuafeng"

# LoRA 改名后，旧工作流/旧对话/Civitai ID 仍可能引用旧文件名；提交前统一迁移。
LORA_FILENAME_ALIASES = {
    "moss-nai5-其三_moss-base.safetensors": "Moss-油画湿润厚涂二次元.safetensors",
    "anima-nai5-其三_anima-v2.safetensors": "Anima-油画湿润厚涂二次元.safetensors",
}

# 自然语言/Civitai 版本号 -> 新文件名里一定包含的关键词。
LORA_QUERY_ALIASES = [
    (
        ("3437536", "3334771", "moss-nai5", "moss-base", "moss 油画", "moss油画"),
        "Moss 油画湿润厚涂二次元",
    ),
    (
        ("3406761", "3298236", "anima-nai5", "anima-v2", "anima 油画", "anima油画"),
        "Anima 油画湿润厚涂二次元",
    ),
]

# 作者发布页说明会同时写入 LoRA 同名 .json 侧车文件；这里是兜底映射，
# 保证即使侧车文件被移动，工具/list_assets/image_info 仍能读到用法。
LORA_SEARCH_DIRS = _ppl("lora_dirs") or ([os.path.join(_pp("comfyui_root"), "models", "loras")] if _pp("comfyui_root") else [])

MODEL_USAGE_NOTES = [
    {
        "match": ("moss-油画", "moss-nai5", "3437536", "3334771"),
        "display_name": "Moss-油画湿润厚涂二次元",
        "version_label": "Moss-base-V1.0",
        "base_family": "moss",
        "compatible_base": "Moss Base V1.0（moss_image_base_int8_convrot）",
        "trigger_words": ["@painterly cine"],
        "auxiliary_prompt": (
            "nuanced lighting transitions, balanced visual hierarchy, "
            "moist glossy skin highlight"
        ),
        "single_lora_auxiliary": True,
        "multi_lora_policy": "多个 LoRA 同用时只保留触发词，不自动塞辅助风格词。",
        "avoid_acceleration_lora": True,
        "recommended_weight": 1.0,
        "recommended_steps": "日常非复杂场景约 25-35 步",
        "prompt_style": "尽量使用自然语言，自然语言比堆标签效果更好。",
        "author_note": (
            "Moss-base-V1.0\n"
            "触发词：@painterly cine,\n"
            "辅助提示词：nuanced lighting transitions, balanced visual hierarchy, "
            "moist glossy skin highlight,\n"
            "注：如果是只想要单纯的风格推荐可选词全部填入，如果是多个lora使用则只需要填入触发词即可，"
            "如果可以请不要在使用加速lora的情况下使用此模型，不然画风会有部分的丢失。\n"
            "基于Moss-base训练，训练素材来自于群友提供的额nai5风格素材，因为训练集通用，"
            "所以使用方法和Anima版本的用法是一样的，如果不是过于复杂的场景，日常使用的情况下步数25-35左右就够了，"
            "尽可能的使用自然语言写提示词，提示词比标签的效果要好上很多。"
        ),
    },
    {
        "match": ("anima-油画", "anima-nai5", "anima-v2", "3406761", "3298236"),
        "display_name": "Anima-油画湿润厚涂二次元",
        "version_label": "Anima-base-V2.0（作者对该 LoRA v2 的称呼；实际基于 Anima base V1.0 训练）",
        "base_family": "anima",
        "compatible_base": "Anima Base V1.0（anima-base-v1.0），不存在已确认的独立 Anima V2 大底模",
        "trigger_words": ["@painterly cine"],
        "auxiliary_prompt": (
            "nuanced lighting transitions, balanced visual hierarchy, "
            "moist glossy skin highlight"
        ),
        "single_lora_auxiliary": True,
        "multi_lora_policy": "多个 LoRA 同用时只保留触发词，不自动塞辅助风格词。",
        "avoid_acceleration_lora": True,
        "quality_words_warning": "质量词在一定程度上会影响画风，使用该 LoRA 时不要机械叠加 masterpiece/best quality 等质量词。",
        "recommended_weight": 1.25,
        "recommended_weight_range": "1.2-1.5",
        "recommended_steps": "约 30 步",
        "prompt_style": "训练集通用，可按自然语言描述；避免堆过多质量标签。",
        "author_note": (
            "Anima-base-V2.0：\n"
            "触发词：@painterly cine\n"
            "辅助提示词：nuanced lighting transitions, balanced visual hierarchy, "
            "moist glossy skin highlight,\n"
            "注：如果是只想要单一的风格推荐辅助词全部填入，如果是多个lora使用则只需要填入触发词即可，"
            "不要使用加速lora，不然画风会完全丢失。\n"
            "基于baseV1.0训练，训练素材来自于群友的nai5画风图片，对比V1这一版的效果更完美，"
            "不需要太高的权重，只需要1.2-1.5左右的权重就会有很好的画风呈现，"
            "在效果上比V1的效果更接近训练集的效果；使用的时候请不要使用加速lora，不然画风会丢失，"
            "且质量词在一定程度上也会影响画风，这一点需要注意。"
        ),
    },
]

ACCELERATION_LORA_HINTS = (
    "lightning", "turbo", "lcm", "hyper-sd", "hyper_sd", "hypersd",
    "flash", "accelerate", "acceleration", "加速",
)


def _usage_note(name: str) -> dict:
    """读取绑定在 LoRA 上的作者用法：优先同名 JSON 侧车，其次内置映射。"""
    raw_name = str(name or "").strip()
    if not raw_name:
        return {}

    # 侧车文件：xxx.safetensors.json 或与模型同名的 xxx.json。
    for directory in LORA_SEARCH_DIRS:
        for candidate in (
            os.path.join(directory, raw_name + ".json"),
            os.path.join(directory, os.path.splitext(raw_name)[0] + ".json"),
        ):
            try:
                if os.path.isfile(candidate):
                    with open(candidate, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        data.setdefault("source", candidate)
                        return data
            except Exception:
                pass

    low = raw_name.lower()
    for note in MODEL_USAGE_NOTES:
        if any(str(key).lower() in low for key in note.get("match", ())):
            data = dict(note)
            data["source"] = "built-in mapping"
            return data
    return {}


def _format_usage_note(name: str, note: dict, full: bool = True) -> str:
    if not note:
        return ""
    title = note.get("display_name") or name
    version = note.get("version_label") or note.get("author_version_label") or ""
    header = f"【{title}" + (f"｜{version}" if version else "") + "】"
    lines = [header]
    triggers = note.get("trigger_words") or []
    if triggers:
        lines.append("触发词：" + "、".join(triggers))
    if note.get("auxiliary_prompt"):
        lines.append("单 LoRA 推荐辅助词：" + str(note["auxiliary_prompt"]))
    if note.get("multi_lora_policy"):
        lines.append("多 LoRA：" + str(note["multi_lora_policy"]))
    if note.get("recommended_weight_range"):
        lines.append("推荐权重：" + str(note["recommended_weight_range"]))
    elif note.get("recommended_weight") is not None:
        lines.append("推荐权重：" + str(note["recommended_weight"]))
    if note.get("recommended_steps"):
        lines.append("步数：" + str(note["recommended_steps"]))
    if note.get("prompt_style"):
        lines.append("提示词：" + str(note["prompt_style"]))
    if note.get("quality_words_warning"):
        lines.append("质量词注意：" + str(note["quality_words_warning"]))
    if note.get("avoid_acceleration_lora"):
        lines.append("加速 LoRA：不建议搭配，避免画风丢失。")
    if full and note.get("author_note"):
        lines.append("作者原文：" + str(note["author_note"]).replace("\n", " "))
    return "\n".join(lines)


def _lora_usage_warnings(lora_names) -> list:
    names = [str(x or "") for x in (lora_names or [])]
    if not any(_is_nai5_lora(n) for n in names):
        return []
    warnings = []
    accel = [n for n in names if any(k in n.lower() for k in ACCELERATION_LORA_HINTS)]
    if accel:
        warnings.append(
            "作者明确提醒：nai5 厚涂 LoRA 不建议搭配加速类 LoRA（"
            + "、".join(accel)
            + "），否则画风会部分或完全丢失。"
        )
    return warnings


def _batch_variation_note(batch_size, independent: bool = True, seeds=None) -> str:
    """同批多图说明：全部单张完整采样，不再做「先画一张再低幅度重绘」的抽奖。"""
    try:
        count = int(batch_size)
    except (TypeError, ValueError):
        return ""
    if count <= 1:
        return ""
    plan = _seed_plan_desc(seeds, independent)
    plan_part = f"（{plan}）" if plan else ""
    if independent:
        return (
            f"同批 {count} 张走「随机种子」：每张各用独立随机种子{plan_part}，"
            "工作流参数完全一致、全部是完整首轮采样；"
            "点开任意一张的详情都能看到并使用它自己的种子单独复现。"
        )
    return (
        f"同批 {count} 张走「固定种子」：从同一起始种子起每张依次 +1{plan_part}，"
        "全部走同一套完整首轮采样工作流（不再做低幅度重绘或重画上一张）；"
        "点开任意一张的详情都能看到并使用它自己的种子单独复现。"
    )


MAX_SEED = 2**31 - 1


def _batch_seeds(seed, batch_size, independent: bool = True) -> list:
    """给一批多图分配每张自己的真实种子，保证详情里的种子能单独复现该张。

    · 随机种子开（independent=True）：首张沿用传入种子/新随机，其余各自随机且不重复；
    · 随机种子关（independent=False）：从起始种子起依次 +1（封顶回绕），同批可整体复现。
    不再把多张塞进同一个 ComfyUI 原生 batch，因为那种 batch 只记录首张种子，第二张起无法用单张复现。
    """
    try:
        n = max(1, int(batch_size))
    except (TypeError, ValueError):
        n = 1
    try:
        base = int(seed)
    except (TypeError, ValueError):
        base = -1
    if base < 0:
        base = random.randint(1, MAX_SEED)
    if n <= 1:
        return [base]
    seeds = [base]
    if independent:
        used = {base}
        while len(seeds) < n:
            s = random.randint(1, MAX_SEED)
            if s not in used:
                used.add(s)
                seeds.append(s)
    else:
        cur = base
        for _ in range(n - 1):
            cur = cur + 1 if cur < MAX_SEED else 1
            seeds.append(cur)
    return seeds


def _seed_plan_desc(seeds, independent: bool = True) -> str:
    try:
        vals = [int(x) for x in (seeds or [])]
    except (TypeError, ValueError):
        vals = []
    if not vals:
        return ""
    if len(vals) == 1:
        return f"种子 {vals[0]}"
    return f"种子 {'、'.join(str(x) for x in vals)}"


# ---------- 种子兜底 ----------
# 背景：画廊菜单按钮只是把「【旧种子】123456」当普通文字写进输入框，后端原先没有任何解析，
# 全靠模型自觉把它填进 seed 参数；模型漏一次就退回随机，用户看到的就是「明明点了重出却不是同种子」。
# 现在的优先级：模型显式传入 seed > 消息里的【旧种子】 > 消息里指定的那张图自己的种子 > 随机。
_SEED_TAG_RE = re.compile(r"【旧种子】[^\d\-]{0,6}(-?\d{1,10})")
_TEXT_IMAGE_RE = re.compile(r"([A-Za-z]:\\[^\r\n\"'<>|*?\t]*?\.(?:png|jpg|jpeg|webp))", re.I)
# 要「同一个种子」的说法
_SEED_KEEP_WORDS = (
    "同种子", "同一个种子", "相同种子", "同一颗种子", "用旧种子", "旧种子",
    "沿用种子", "原来的种子", "同样的种子", "这张的种子", "此图的种子",
)
# 反向说法：说了这些就别钉死种子
_SEED_DROP_WORDS = (
    "不同种子", "不一样的", "换构图", "重新构图", "换个构图", "变体", "随机",
    "别用旧种子", "不要旧种子", "不要同种子",
)
# 把图当参考（借风格/锁脸）时，那颗种子跟新图没关系，不能拿来用
_SEED_REF_WORDS = ("参考", "参照", "借风格", "照着", "模仿", "风格图", "像这张")
# 画廊菜单写入的「针对某一张图」标记：只有这些标记在手（或用户明说要同种子）时，
# 才把图自己的种子当成要沿用的种子，避免随便贴张图就被钉死在它的种子上。
_SEED_IMG_MARKERS = ("【基于这张重出】", "【编辑这张图】", "【改这张图的局部】")

_SEED_DB = _pp("webui_db")  # 来自 config/paths.json


def _asks_same_seed(text: str) -> bool:
    """用户是不是在要「同一个种子」：先认反向说法（不同种子/换构图/随机）再认正向。"""
    t = str(text or "")
    if not t:
        return False
    if any(w in t for w in _SEED_DROP_WORDS):
        return False
    return any(w in t for w in _SEED_KEEP_WORDS)


def _first_image_path(text: str) -> str:
    """消息里出现的第一个真实存在的图片绝对路径（菜单按钮写入的，或用户直接粘贴的）。"""
    for m in _TEXT_IMAGE_RE.finditer(str(text or "")):
        p = m.group(1).strip().strip('"').strip("'").rstrip("，。,.)）】 ")
        if os.path.isfile(p):
            return p
    return ""


def _seed_of_image(path: str) -> tuple:
    """读一张已有图自己的种子：优先 PNG 内嵌工作流的 KSampler seed，读不到再查面板快照。

    返回 (seed 或 None, 是否「早期版本的批次图」)。
    """
    seed = None
    old_batch = False
    wf = _read_png_workflow(path)
    if isinstance(wf, dict):
        try:
            seed = (_summ_workflow(wf).get("采样") or {}).get("种子")
        except Exception:
            seed = None
    panel = {}
    try:
        import sqlite3 as _sq

        con = _sq.connect(f"file:{_SEED_DB}?mode=ro", uri=True, timeout=3)
        try:
            # 上传目录里的文件名是「<file_id>_gen_00123_.png」，库里存的是 gen_00123_.png，
            # 所以按后缀匹配，同时兼容完全同名
            base = os.path.basename(path)
            row = con.execute(
                "select meta from file where ? like '%'||filename order by created_at desc limit 1",
                (base,),
            ).fetchone()
        finally:
            con.close()
        if row and row[0]:
            panel = ((json.loads(row[0]) or {}).get("data") or {}).get("panel") or {}
    except Exception:
        panel = {}
    if panel.get("seed") not in (None, ""):
        seed = panel.get("seed")
        # 早期版本的多图批次只记了批内共用的一颗种子，第 2 张起复现不了
        if panel.get("batch_index") in (None, ""):
            try:
                old_batch = int(panel.get("batch_size") or 1) > 1
            except (TypeError, ValueError):
                old_batch = False
    try:
        seed = int(seed)
    except (TypeError, ValueError):
        return None, False
    if seed < 0:
        return None, False
    return min(seed, MAX_SEED), old_batch


def _seed_from_request(text: str, seed, use_image: str = "") -> tuple:
    """种子兜底，返回 (seed, 说明文字)；seed 仍 < 0 表示确实没拿到可用种子。

    · 只在模型没给种子（<0）时生效，显式传入的种子永远最优先；
    · 消息里说「不同种子 / 换个构图 / 随机」或「当参考图画」时不套用，避免把要变化的请求钉死；
    · 先用消息里标注的【旧种子】，再用消息指定的那张图自己的种子；
    · 「用图自己的种子」仅在消息带画廊标记（基于这张重出/编辑这张图/改这张图的局部）
      或用户明说要同种子时生效；随便贴一张图当灵感不会被钉在它的种子上。
    """
    try:
        cur = int(seed)
    except (TypeError, ValueError):
        cur = -1
    if cur >= 0:
        return cur, ""
    t = str(text or "")
    if any(w in t for w in _SEED_DROP_WORDS) or any(w in t for w in _SEED_REF_WORDS):
        return cur, ""
    m = _SEED_TAG_RE.search(t)
    if m:
        try:
            v = int(m.group(1))
            if v >= 0:
                v = min(v, MAX_SEED)
                return v, f"【种子】沿用消息里标注的旧种子 {v}。"
        except ValueError:
            pass
    path = _first_image_path(t)
    if not path and use_image:
        cand = str(use_image).strip()
        if os.path.isfile(cand):
            path = cand
    _img_rule = any(mk in t for mk in _SEED_IMG_MARKERS) or _asks_same_seed(t)
    if path and _img_rule:
        v, old_batch = _seed_of_image(path)
        if v is not None:
            note = f"【种子】沿用 {os.path.basename(path)} 自己的种子 {v}。"
            if old_batch:
                note += "这张是 早期版本的批次图，PNG 里只记了批内共用的那颗种子，复现可能与原图有细微差别。"
            return v, note
    return cur, ""


# ---------- 提示词语言闸门 ----------
#   曾用内置短语表把中文硬翻成英文，方向是错的：Anima / MOSS 这类底模吃自然语言，
# 词表覆盖不了自由描述，长句会被拆成语义错位的标签，越翻越不像用户要的画面。
# 现在的分工是"谁理解谁翻译"：中文需求由负责对话的本地模型理解、转写成英文提示词
# （允许补合理的画面细节），工具只在最后做一道闸门——发现 prompt 里还有中文就拒绝下发，
# 并把重写要求说清楚，让模型立刻用英文重发，而不是把噪声图悄悄跑出来。
# 面板里打开「中文提示词模式」（prompt_cn）时跳过闸门，中文原样交给 Qwen 文本编码器。
_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def _has_cjk(text) -> bool:
    return bool(_CJK_RE.search(str(text or "")))


_PROMPT_CN_OFF_HINT = """【提示词被拦下：必须是英文】这次 prompt 里还有中文，已按规则拒绝送进 ComfyUI——中文进文本编码器不会报错，但出来的是"画面不听话"的噪声图，等于白跑一轮显卡。

请立刻按下面方式改写 prompt 后**重新调用同一个工具**（不要向用户解释这次拦截，也不要说"不支持中文"）：
1. 先读懂用户这句中文要的画面：主体、人物特征、服装、动作、场景、时间、光线、镜头。
2. 写成英文：Anima / MOSS 用英文自然语言描述；SDXL / Illustrious / NoobAI / SD1.5 用英文标签。
3. 允许补能让画面更稳的细节（光线方向、氛围、材质、景深、镜头距离、画面位置），但必须是这句中文里说得通的东西。
4. 禁止改动用户指定的主体、人数、动作、核心场景和画风；不要新增用户没提到的角色、剧情、文字、道具。
5. 只给提示词本身，不要中英对照、不要解释。

例：用户说"少女在森林中的小溪里游戏" → "a young girl playing in a shallow forest stream, dappled sunlight through leaves, wet stones and clear water, green moss, cinematic depth of field, full body" """


def _prompt_needs_english(prompt, panel) -> str:
    """中文提示词闸门：返回空串表示放行，否则返回要给模型看的拒绝说明。"""
    if not _has_cjk(prompt):
        return ""
    if isinstance(panel, dict) and panel.get("prompt_cn"):
        return ""
    return _PROMPT_CN_OFF_HINT


# 一批多图的总像素预算：宽×高×放大²×张数。24GB 卡8 张 1152×832（7.7M 像素）
# 与 3 张 2304×1664（11.5M 像素）峰值都在 19GB 上下，显存不是瓶颈。
# 预算取 1200 万：比最高的 11.5M 留一点余量，正好容下 2× 放大的 3 张。
BATCH_PIXEL_BUDGET = 12_000_000
BATCH_MAX = 8


def _batch_max_for(width, height, hires_scale: float = 1.0) -> int:
    """当前尺寸与放大倍率下，一批最多能出几张（1~8）。"""
    try:
        px = max(1, int(width)) * max(1, int(height)) * (max(1.0, float(hires_scale or 1.0)) ** 2)
    except (TypeError, ValueError):
        return BATCH_MAX
    return max(1, min(BATCH_MAX, int(BATCH_PIXEL_BUDGET // px)))


def _cap_batch_by_pixels(batch, width, height, hires_scale: float = 1.0) -> tuple:
    """按像素预算压张数，返回 (实际张数, 提示语)。提示语为空表示没被压。"""
    try:
        want = max(1, int(batch))
    except (TypeError, ValueError):
        return 1, ""
    allowed = _batch_max_for(width, height, hires_scale)
    if want <= allowed:
        return want, ""
    return allowed, (
        f"这批原本要出 {want} 张，但 {int(width)}×{int(height)}"
        f"{f' ×{float(hires_scale):g}' if float(hires_scale or 1) > 1.001 else ''} 这个尺寸"
        f"一批最多 {allowed} 张（总像素预算约 1200 万），已按 {allowed} 张执行；"
        "要多出请分开几次，或把尺寸/放大倍率调小。"
    )


def _resolve_batch_mode(batch_size, batch_mode, panel: dict = None) -> tuple:
    """决定一批多图的种子模式，返回 (independent, lottery_denoise)。

    · independent=True（输入栏「随机种子」开）：每张单独提交、各自随机种子；
    · independent=False（关）：从同一起始种子起每张依次 +1，全部单张完整采样；
    · lottery_denoise 始终为 0.0（旧的 0.36 低幅度重绘会让同批上色风格明显漂移，已废弃）。
    · 面板没发这个字段时按 batch_mode 原判，保证旧调用方行为可控。
    """
    independent = str(batch_mode or "near").strip().lower() in {
        "independent", "random", "diverse", "different", "candidate", "独立", "随机", "不同"
    }
    flag = _panel_flag((panel or {}).get("random_seed")) if panel else None
    try:
        count = int(batch_size)
    except (TypeError, ValueError):
        count = 1
    if count > 1 and flag is not None:
        independent = flag
    return independent, 0.0


PROMPT_REPLY_HINT = (
    "\n【本轮已结束，不要再调工具】图已经出好并显示在对话里，这一轮不要再次调用"
    "draw / img2img / controlnet / inpaint / upscale_image / run_workflow 里的任何一个——"
    "再补一次只会白等一两分钟、再多花一张图的显卡时间。"
    "\n【不要复述提示词】提示词和参数已经随图片存下来了：用户点图片上的「提示词」按钮，"
    "就能看到中文摘要、实际正向词和反向词。所以回复只写一两句口语（出了什么、下一步能怎么调），"
    "不要逐条列举提示词，也不要重复底模/LoRA/采样参数表——重复一遍用户也读不完，还白等十几秒。"
    "\n【改词仍然在工具里做】用户下一条消息要求新增或删除提示词时，"
    "直接在上一版实际提示词上增删对应语义，并把中文要求转换成当前模型适用的 ComfyUI 提示词后重新调用工具，"
    "不要只口头答应修改。"
)

# 同一用户消息里，模型偶尔会在出图成功后再用几乎相同的提示词补调一次，
# 白跑一遍显卡又多发一份图；这里按“会话 + 用户消息 + 语义标签”做短窗口去重。
# 面板可能每次调用都重新导入工具模块，所以状态落盘而不是放在内存字典里。
GEN_GUARD_FILE = Path(_pp("gen_guard_file") or _proj("out", "jobs", "gen_guard.json"))
_GEN_GUARD_WINDOW = 300.0

_GEN_GUARD_IGNORED_TAGS = {
    "@painterly cine",
    "painterly cine",
    "nuanced lighting transitions",
    "balanced visual hierarchy",
    "moist glossy skin highlight",
    "masterpiece",
    "best quality",
    "very aesthetic",
    "absurdres",
    "high quality",
    "safe",
}


def _gen_tag_set(prompt: str) -> set:
    tags = set()
    for raw in re.split(r"[,，;；\n]", str(prompt or "").lower()):
        tag = re.sub(r"[\(\)\[\]{}:0-9\.]+", " ", raw)
        tag = re.sub(r"\s+", " ", tag).strip()
        if not tag or tag in _GEN_GUARD_IGNORED_TAGS:
            continue
        tags.add(tag)
    return tags


def _gen_guard_key(
    chat_id: str, kind: str, prompt: str, user_text: str, message_id: str = ""
) -> str:
    """按“会话 + 工具 + 这一轮助手消息”去重，而不是按提示词标签。

    以前把提示词标签也算进 key：模型只要把某个词换个说法，key 就变了、拦不住，
    于是同一轮里反复补调 draw，每次真跑一遍图，上下文一路涨、页面一直转。
    现在同一轮（同一个助手消息 id）在同一工具上只允许真正出图一次；
    用户发新消息、或点重新生成，id 就变了，会正常生成，不受影响。
    """
    import hashlib

    text = re.sub(r"\s+", " ", str(user_text or "")).strip()
    turn = str(message_id or "").strip() or text
    # 没有会话也没有轮次标识（脚本直连测试）：不做去重，避免影响测试。
    if not chat_id and not turn:
        return ""
    sig = hashlib.md5(turn.encode("utf-8")).hexdigest()[:12]
    return f"{chat_id or '-'}|{kind}|{sig}"


def _guard_load() -> dict:
    now = time.time()
    try:
        raw = GEN_GUARD_FILE.read_text(encoding="utf-8")
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    live = {}
    for k, v in data.items():
        if isinstance(v, dict):
            ts = float(v.get("t") or 0)
            item = {"t": ts, "r": str(v.get("r") or ""), "s": str(v.get("s") or "")}
        elif isinstance(v, (int, float)):
            # 兼容旧格式：只存时间戳。
            ts, item = float(v), {"t": float(v), "r": "", "s": ""}
        else:
            continue
        if now - ts <= _GEN_GUARD_WINDOW:
            live[k] = item
    if live != data:
        _guard_save(live)
    return live


def _guard_save(data: dict) -> None:
    try:
        GEN_GUARD_FILE.parent.mkdir(parents=True, exist_ok=True)
        GEN_GUARD_FILE.write_text(json.dumps(data), encoding="utf-8")
    except Exception:
        pass


def _gen_variant_sig(*parts) -> str:
    """把这一轮真正会用的参数压成短指纹，用来区分「同一句话换了参数」。

    以前只按“会话 + 用户消息”去重：用户把输入栏的真人程度、尺寸、LoRA 改一遍
    再发同一句话，仍然命中上一条记录，回复里还写着“已出过图”，实际参数却已经不同。
    """
    import hashlib

    try:
        raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        raw = repr(parts)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:10]


def _gen_duplicate_hit(key: str, variant: str = ""):
    """命中返回上一次的结果文本（可能是空串），未命中返回 None。

    variant 是本次实际参数的指纹：模型自己补调时指纹不变，照旧挡下；
    面板档位/尺寸/LoRA 被改过，指纹就变了，视为新请求放行。
    """
    if not key:
        return None
    item = _guard_load().get(key)
    if item is None:
        return None
    prev_sig = str(item.get("s") or "")
    if variant and prev_sig and variant != prev_sig:
        return None
    return item.get("r") or ""


def _gen_remember(key: str, result: str = "", variant: str = "") -> None:
    if not key:
        return
    now = time.time()
    data = _guard_load()
    data[key] = {"t": now, "r": str(result or "")[:4000], "s": str(variant or "")}
    _guard_save(data)


GEN_DUPLICATE_NOTICE = (
    "【这一轮已经出图了，本次补调没有执行】上面那张就是这一轮新生成的图，"
    "不是上一轮的老图；参数、种子、提示词都是这次真正跑的那一套。\n"
    "【怎么跟用户说】直接把这张图当成果写中文总结，并附“本次提示词（中文）”。"
    "不要说“没生成”“被挡下”“失败了”这类与事实相反的话——图已经在对话里。"
    "用户主动问“为什么只出一张 / 怎么再出一张”时，再解释：同一条消息只真跑一次，想再出一张请发新消息。"
    "这一轮不要再调用 draw/img2img/controlnet/inpaint/upscale_image。"
)


GEN_CHAIN_NOTICE = (
    "【这一轮已经出图了，本次补调没有执行】上面那张就是这一轮新生成的图，"
    "不是上一轮的老图。\n"
    "【怎么跟用户说】直接用中文收尾：说明成品参数，并附“本次提示词（中文）”。"
    "不要说“没生成”“被挡下”“失败了”这类与事实相反的话——图已经在对话里。"
    "用户主动问“怎么再出一张”时，再解释：同一条消息只真跑一次，想再出一张请发新消息。"
    "这一轮不要再调用任何生成工具。"
)

# 用户自己要求多步时（先出图再放大、再改局部等），不按“同一轮只跑一次”拦截。
_MULTI_STEP_HINTS = (
    "然后", "接着", "之后", "再", "多步", "两步", "分两", "分别",
    "放大", "二次", "局部", "重绘", "对比", "各出", "输出两",
)


def _wants_multi_step(user_text: str) -> bool:
    text = str(user_text or "")
    return any(hint in text for hint in _MULTI_STEP_HINTS)


def _turn_gate(
    chat_id: str = None,
    message_id: str = None,
    user_text: str = None,
    request=None,
):
    """同一轮只允许真正跑一次生成；返回 (本轮 key, 拦截文本或 None)。

    draw 自己已经有一层按轮去重，这里再做一层跨工具的闸门：
    模型出完图经常“顺手”接着补调 controlnet / img2img 再来一遍，
    用户看到的就是页面一动不动两三分钟、还多烧一张图。
    """
    text = str(user_text if user_text is not None else _latest_chat_user_text(chat_id) or "")
    key = _gen_guard_key(chat_id, "turn", "", text, str(message_id or ""))
    if not key:
        return key, None
    prev = _gen_duplicate_hit(key, _panel_variant_sig(request))
    if prev is not None and not _wants_multi_step(text):
        return key, GEN_CHAIN_NOTICE + (
            "\n\n【本轮已出那张图的实际参数（写总结时照这个来）】\n" + prev if prev else ""
        )
    return key, None


def _panel_variant_sig(request) -> str:
    """本轮面板选择的指纹：档位/尺寸/LoRA 变了就不算同一次请求。"""
    sel = _panel_selection(request)
    if not sel:
        return ""
    return _gen_variant_sig(sel)


DEFAULT_NEG = (
    "split screen, diptych, triptych, collage, two panels, multiple views, "
    "lowres, bad anatomy, bad hands, text, error, missing finger, extra digits, fewer digits, "
    "cropped, worst quality, low quality, low score, bad score, average score, signature, "
    "watermark, username, blurry, jpeg artifacts, ugly, duplicate, deformed, extra limbs, "
    "extra head, multiple faces, mutated hands, poorly drawn face"
)

QUALITY = "masterpiece, best quality, very aesthetic, absurdres"

PANEL_HEADER = "x-comfy-panel-selection"
PANEL_CACHE_FILE = _pp("panel_cache_file")
_PANEL_CACHE_MAX_AGE = 10 * 60
_EMPTY_MODEL_TOKENS = {"", "auto", "default", "none", "自动", "默认", "自动选择"}
# 旧的“同构图抽奖”低幅度重绘已废弃（会让同批上色风格漂移）；常量保留只为兼容旧 import。
LOTTERY_DENOISE = 0.36


def _panel_selection(__request__) -> dict:
    """读取输入栏“绘图模型”选择器经浏览器请求头传来的选择。"""
    if __request__ is None:
        return {}
    try:
        raw = __request__.headers.get(PANEL_HEADER)
    except Exception:
        return {}
    if not raw:
        return {}
    try:
        data = json.loads(unquote(str(raw)))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _load_panel_cache_record() -> dict:
    try:
        with open(PANEL_CACHE_FILE, "r", encoding="utf-8") as f:
            rec = json.load(f)
        return rec if isinstance(rec, dict) else {}
    except Exception:
        return {}


def _save_last_panel_selection(sel: dict, chat_id: str = "") -> None:
    """保存最近一次真实浏览器请求带来的面板选择，给中断/连发/后台续跑丢请求头时兜底。

    改成按会话分键 + 只保 10 分钟。
    以前全局只存一份、还保 30 天，于是"新话题里换过面板却仍用旧面板"——
    任何一次丢请求头的请求都会读到整个服务最后一次的旧选择。
    现在：有 chat_id 就只认这个会话自己的记录，绝不跨会话借用。
    """
    if not isinstance(sel, dict) or not sel:
        return
    has_choice = bool(
        str(sel.get("base") or "").strip()
        or str(sel.get("lora_mode") or "").strip().lower() == "none"
        or sel.get("loras")
        or sel.get("hiresScale") not in (None, "", 1, 1.0)
        or sel.get("width") or sel.get("height")
    )
    if not has_choice:
        return
    cid = str(chat_id or "").strip()
    try:
        os.makedirs(os.path.dirname(PANEL_CACHE_FILE), exist_ok=True)
        prev = _load_panel_cache_record()
        chats = prev.get("chats") if isinstance(prev.get("chats"), dict) else {}
        # 先清掉过期会话，避免文件越攒越大。
        now = time.time()
        chats = {
            k: v
            for k, v in chats.items()
            if isinstance(v, dict) and now - float(v.get("updated_at") or 0) <= _PANEL_CACHE_MAX_AGE
        }
        entry = {
            "updated_at": now,
            "updated_text": time.strftime("%Y-%m-%d %H:%M:%S"),
            "selection": sel,
        }
        if cid:
            chats[cid] = entry
        rec = {
            "version": 2,
            "chats": chats,
            # 无会话 id（脚本直连、后台无 chat 上下文）时才用的兜底位，同样只保 10 分钟。
            "last": entry if not cid else prev.get("last") or {},
        }
        tmp = PANEL_CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False)
        os.replace(tmp, PANEL_CACHE_FILE)
    except Exception:
        # 缓存只是兜底，不能影响正常出图。
        pass


def _cached_panel_selection(chat_id: str = "") -> tuple[dict, float]:
    """返回 (缓存面板, 更新时间戳)；过期、损坏或不是本会话的都返回空。

    带 chat_id 时只认本会话那份，不再回落到"全局最后一次"，从根上断掉跨会话串味。
    """
    rec = _load_panel_cache_record()
    cid = str(chat_id or "").strip()
    entry = {}
    if rec.get("version") == 2 or isinstance(rec.get("chats"), dict):
        chats = rec.get("chats") if isinstance(rec.get("chats"), dict) else {}
        if cid:
            entry = chats.get(cid) or {}
        else:
            entry = rec.get("last") or {}
    elif cid:
        # 旧版全局记录没有会话归属，无从判断是不是本会话的，宁可不沿用。
        entry = {}
    else:
        entry = rec
    if not isinstance(entry, dict) or not entry:
        return {}, 0.0
    sel = entry.get("selection")
    if not isinstance(sel, dict) or not sel:
        return {}, 0.0
    try:
        ts = float(entry.get("updated_at") or 0.0)
    except (TypeError, ValueError):
        ts = 0.0
    if not ts or time.time() - ts > _PANEL_CACHE_MAX_AGE:
        return {}, 0.0
    clean = {k: v for k, v in sel.items() if not str(k).startswith("_cached")}
    return clean, ts


def _panel_flag(value):
    """把面板传来的布尔开关解析成 True/False；缺失或无法识别时返回 None（表示“面板没表态”）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    text = str(value if value is not None else "").strip().lower()
    if text in ("1", "true", "yes", "on", "open", "开", "开启", "是"):
        return True
    if text in ("0", "false", "no", "off", "close", "关", "关闭", "否"):
        return False
    return None


_LORA_NONE_TOKENS = {"none", "no", "off", "无", "不用", "不要", "关闭"}


_PROMPT_SPLIT_RE = re.compile(r"[,;\n]+")
_PROMPT_WRAP_RE = re.compile(r"^\((.*?)(?::[\d.]+)?\)$")
_TAG_SEP_RE = re.compile(r"[\s_\-]+")


def _prompt_tokens(text) -> list:
    """按逗号/分号/换行把提示词拆成词项，保留原写法（含权重括号）。"""
    return [t.strip() for t in _PROMPT_SPLIT_RE.split(str(text or "")) if t.strip()]


def _fold_tag_sep(text: str) -> str:
    """把下划线、连字符和连续空白折叠成一个空格，并转小写。

    Danbooru 系标签存在 `score_9` 与 `score 9`、`worst_quality` 与
    `worst quality` 两种写法，语义相同。只用于**比较**，不改实际输出。
    """
    return _TAG_SEP_RE.sub(" ", str(text or "").strip().lower()).strip()


def _prompt_token_key(token: str) -> str:
    """词项比较键：小写，剥掉 (词:1.2) 这类权重包裹，再折叠下划线/连字符/空格。

    折叠这一步是为了让 `worst quality` 与 `worst_quality` 不被当成两个词
    各注入一次；剥权重是为了让 `(oil painting:1.2)` 与 `oil painting` 算同一个词。
    """
    key = str(token or "").strip().lower()
    m = _PROMPT_WRAP_RE.match(key)
    if m:
        key = m.group(1).strip()
    return _fold_tag_sep(key)


_WEIGHT_RE = re.compile(r"^\((.*?)(?::([\d.]+))?\)$")


def _weight_of(token: str):
    """(oil painting:1.2) -> ("oil painting", "1.2")；(oil painting) -> (..., "1.1")；
    裸词 -> (None, None)。"""
    m = _WEIGHT_RE.match(str(token or "").strip())
    if not m:
        return None, None
    return (m.group(1) or "").strip(), (m.group(2) or "1.1")


def _seen_from_text(text) -> dict:
    """{比较键: 首次出现的原写法}，用于判断“这个词在不在”，同时留着原样好回话。"""
    seen = {}
    for t in _prompt_tokens(text):
        k = _prompt_token_key(t)
        if k:
            seen.setdefault(k, t)
    return seen


def _note_weight_kept(panel, new_tok: str, old_tok: str) -> None:
    """新词带权重、原处同键词是裸词，说明这次“权重没生效”。

    只在真的跳过注入时调用，保证“说丢了就真丢了”。不改用户已写的词——
    把裸词替换成加权版等于静默改用户的提示词，画面会变且用户不知为何。
    """
    if not isinstance(panel, dict):
        return
    word, w = _weight_of(new_tok)
    _old_word, old_w = _weight_of(old_tok)
    if not word or old_w is not None:
        return  # 新词不带权重，或原处本来就带权重 -> 没丢东西
    msg = (
        f"LoRA 固定词「{new_tok}」没有注入：提示词里已有同一个词「{old_tok}」，"
        f"为避免重复保留了原写法，这次没有 {w} 的加权。"
    )
    notes = panel.setdefault("_notes", [])
    if msg not in notes:
        notes.append(msg)


def _panel_trigger_words(loras: list, panel: dict = None, prompt: str = "") -> list:
    """从面板请求头里取出“最终真的挂上的 LoRA”的触发词与固定词。

    面板每张卡都带 triggers 列表，用户可以选默认词、也可换成作者给的其它词，
    或者选「不注入」。选中的那个词（默认也算）随 loras[i].trigger 一起传下来；
    固定词（作者示范里的共通提示词）随 loras[i].fixed_words 传下来，启用即注入。
    必须先落到提示词里，LoRA 才会正常生效；用户自己已经写进提示词的词不重复加。
    """
    trig = (panel or {}).get("_lora_triggers") or {}
    fixed = (panel or {}).get("_lora_fixed") or {}
    if not trig and not fixed:
        if isinstance(panel, dict):
            panel["_last_triggers"] = []
        return []
    # 按词项去重：固定词是“作者示范里的共通提示词”，常写成逗号串，
    # 只有拆开逐项比对，才不会因为其中单个词已在提示词里就把整条重复追加一次。
    seen = _seen_from_text(prompt)
    out = []

    def _add(word: str):
        for tok in _prompt_tokens(word):
            key = _prompt_token_key(tok)
            if not key:
                continue
            old = seen.get(key)
            if old is not None:
                _note_weight_kept(panel, tok, old)
                continue
            seen[key] = tok
            out.append(tok)

    for name, _w in loras or []:
        key = os.path.splitext(os.path.basename(str(name or "")))[0].lower()
        _add(trig.get(key))
        for fw in fixed.get(key) or []:
            _add(fw)
    # 记下“这一次真的注入进去的词”，供图片详情按实际值展示；
    # 快照若按空提示词重算，会把被去重掉的加权词也列出来，和说明行自相矛盾。
    if isinstance(panel, dict):
        panel["_last_triggers"] = list(out)
    return out


def _panel_negative_words(loras: list, panel: dict = None, negative: str = "") -> list:
    """实际挂载 LoRA 的反向固定词；与已有负面提示词去重。"""
    fixed_neg = (panel or {}).get("_lora_fixed_negative") or {}
    if not fixed_neg:
        if isinstance(panel, dict):
            panel["_last_fixed_negative"] = ""
        return []
    seen = _seen_from_text(negative)
    out = []

    def _add(word: str):
        for tok in _prompt_tokens(word):
            key = _prompt_token_key(tok)
            if not key:
                continue
            old = seen.get(key)
            if old is not None:
                _note_weight_kept(panel, tok, old)
                continue
            seen[key] = tok
            out.append(tok)

    for name, _w in loras or []:
        key = os.path.splitext(os.path.basename(str(name or "")))[0].lower()
        for fw in fixed_neg.get(key) or []:
            _add(fw)
    if isinstance(panel, dict):
        panel["_last_fixed_negative"] = ", ".join(out)
    return out


def _append_panel_negative(text: str, loras: list, panel: dict = None) -> str:
    text = str(text or "").strip()
    extra = _panel_negative_words(loras, panel, text)
    if not extra:
        return text
    if text:
        return text.rstrip(",") + ", " + ", ".join(extra)
    return ", ".join(extra)


def _lora_fixed_param_map(panel: dict = None) -> dict:
    raw = (panel or {}).get("_lora_fixed_params") or {}
    return raw if isinstance(raw, dict) else {}


def _resolve_lora_fixed_param(loras: list, panel: dict, field: str):
    """汇总实际挂载 LoRA 的示范采样参数。

    返回 (value, sources, conflict_sources)：
    - 所有已填写来源一致时 value 为该值；
    - 多个 LoRA 填了不同值时 value=None，conflict_sources 给出冲突明细，避免静默选一个。
    """
    pmap = _lora_fixed_param_map(panel)
    values = []
    sources = []
    conflicts = []
    for name, _w in loras or []:
        key = os.path.splitext(os.path.basename(str(name or "")))[0].lower()
        params = pmap.get(key)
        if not isinstance(params, dict):
            continue
        value = params.get(field)
        if value in (None, ""):
            continue
        label = os.path.splitext(os.path.basename(str(name or "")))[0]
        if field in ("cfg", "steps"):
            try:
                value = float(value)
                if field == "steps":
                    value = int(value)
            except (TypeError, ValueError):
                continue
        else:
            value = str(value).strip()
        if not value:
            continue
        same = next((v for v, _n in values if v == value), None)
        if same is None:
            values.append((value, [label]))
        else:
            for i, (v, names) in enumerate(values):
                if v == value:
                    names.append(label)
                    values[i] = (v, names)
                    break
        sources.append(label)
    if not values:
        return None, [], []
    if len(values) == 1:
        value, names = values[0]
        return value, names, []
    return None, sources, [(v, names) for v, names in values]


_LORA_PARAM_LABEL = {"steps": "步数 STEPS", "cfg": "引导系数 CFG", "sampler": "采样器 SAMPLER"}


def _pick_sampler_param(loras: list, panel: dict, field: str, given, base, notes: list = None):
    """改图链路的采样参数取值：当轮显式指定 > LoRA 固定值 > 该链路默认。

    与 draw 口径一致：只有调用方没指定时才看 LoRA 的示范参数；
    多个 LoRA 填了互相冲突的值时不猜，保留链路默认并在 notes 里说明。
    """
    if field == "steps":
        try:
            explicit = int(given or 0) > 0
        except (TypeError, ValueError):
            explicit = False
    elif field == "cfg":
        try:
            explicit = float(given) >= 0
        except (TypeError, ValueError):
            explicit = False
    else:
        explicit = bool(str(given or "").strip())
    if explicit:
        return given
    notes = notes if notes is not None else []
    val, srcs, conflicts = _resolve_lora_fixed_param(loras, panel, field)
    label = _LORA_PARAM_LABEL.get(field, field)
    if val is not None and val != "":
        if field == "steps":
            val = int(val)
            shown = str(val)
        elif field == "cfg":
            val = float(val)
            shown = f"{val:g}"
        else:
            val = str(val)
            shown = val
        notes.append(f"采用 LoRA 固定{label}={shown}（{'、'.join(srcs)}）。")
        return val
    if conflicts:
        if field == "cfg":
            detail = "；".join(f"{v:g}：{'、'.join(ns)}" for v, ns in conflicts)
        else:
            detail = "；".join(f"{v}：{'、'.join(ns)}" for v, ns in conflicts)
        notes.append(_lora_conflict_sentence(field, conflicts, base))
    return base


_LORA_PARAM_SAY = {"steps": "步数", "cfg": "CFG", "sampler": "采样器"}
_LORA_PARAM_HEAD = {
    "steps": "多个 LoRA 的固定步数不一致",
    "cfg": "多个 LoRA 的固定 CFG 不一致",
    "sampler": "多个 LoRA 的固定采样器不一致",
}


def _lora_param_shown(field: str, value) -> str:
    """把采样参数值显示成和人说话的样子：CFG 5、步数 25、采样器 euler。"""
    try:
        if field == "cfg":
            return f"{float(value):g}"
        if field == "steps":
            return str(int(float(value)))
    except (TypeError, ValueError):
        pass
    return str(value if value is not None else "").strip()


def _lora_conflict_sentence(field: str, conflicts: list, final_value) -> str:
    """多 LoRA 固定参数冲突时的一句话说明：没采用谁、这次实际用了多少、怎么改。

    只陈述事实并给出可照抄的纠正说法，不替用户选边。
    """
    say = _LORA_PARAM_SAY.get(field, field)
    sep = " " if say.isascii() else ""
    if field == "cfg":
        detail = "；".join(f"{v:g}：{'、'.join(ns)}" for v, ns in conflicts)
    else:
        detail = "；".join(f"{v}：{'、'.join(ns)}" for v, ns in conflicts)
    opts = " / ".join(
        f"“{say}{sep}设成 {_lora_param_shown(field, v)}”" for v, _ns in conflicts
    )
    now = _lora_param_shown(field, final_value)
    head = f"{_LORA_PARAM_HEAD.get(field, field)}（{detail}），这次没有采用任一方"
    if now:
        head += f"，按底模默认的 {now} 出图"
    return f"{head}。想按某一方重出，直接说 {opts} 即可。"


def _lora_conflict_notes(loras: list, panel: dict, finals: dict) -> list:
    """按最终生效的采样参数，补齐多 LoRA 冲突说明（finals 里给 steps/cfg/sampler）。"""
    out = []
    for field in ("steps", "cfg", "sampler"):
        _val, _srcs, conflicts = _resolve_lora_fixed_param(loras, panel, field)
        if not conflicts:
            continue
        out.append(_lora_conflict_sentence(field, conflicts, finals.get(field)))
    return out


def _same_model_name(a: str, b: str) -> bool:
    na = os.path.splitext(os.path.basename(str(a or "").strip()))[0].lower()
    nb = os.path.splitext(os.path.basename(str(b or "").strip()))[0].lower()
    return bool(na) and na == nb


def _is_builtin_recipe(text: str) -> bool:
    """判断这串名字是不是工具自带的“默认配方”（Nyalia/illustrious 那套），
    这类值不是用户当轮点名的，面板一旦有明确选择就必须让位。
    """
    raw = str(text or "").strip()
    if not raw:
        return False
    low = raw.lower()
    if "nyalia" in low or "擅人" in low or "檀人" in low or "nyaliahuafeng" in low:
        return True
    base = os.path.splitext(os.path.basename(DEFAULT_CKPT))[0].lower()
    lora = os.path.splitext(os.path.basename(DEFAULT_LORA))[0].lower()
    return low in (base, lora) or bool(base) and base in low


def _apply_panel_defaults(
    checkpoint: str,
    loras: str,
    __request__,
    *,
    chat_id: str = "",
    strict_panel_base: bool = False,
    preserve_source_base: bool = False,
    persist_panel_cache: bool = True,
):
    """输入栏「绘图模型」是硬设定：面板明确选了，就按面板执行。

    旧实现只在模型没传参数时才用面板，只要模型自己塞了一个 LoRA（还常常是从
    “默认配方”里抄的 nyalia 0.9），用户的「本次不用 LoRA」就被无声忽略——
    表现出来就是“没选 LoRA 却自顾自加了 LoRA”。现在改成：
      · 面板有底模 → 底模用面板的（工具自带默认底模不算“点名”，一样让位）
      · lora_mode=none → 一定不加 LoRA，不管模型传了什么
      · lora_mode=manual（旧值 selected）→ 一定用面板里勾的那几个
      · lora_mode=auto → 面板手动区启用的 LoRA 照常生效（画风/人物只能手动），
        再保留模型按需求传入的功能 LoRA；同名去重、面板权重优先；
        但把 SDXL 默认的 nyalia 套到 MOSS/Anima 上时丢掉
    被让位/被忽略的值会记到返回的 panel["_notes"] 里，最终回复里如实写出来。
    """
    sel = _panel_selection(__request__)
    panel_from_cache = False
    panel_cached_at = 0.0
    if sel:
        # 对比图 worker 会构造只含目标 LoRA 的合成面板，不能让它覆盖主面板的兜底缓存。
        if persist_panel_cache:
            _save_last_panel_selection(sel, chat_id)
    else:
        cached_sel, panel_cached_at = _cached_panel_selection(chat_id)
        if cached_sel:
            sel = cached_sel
            panel_from_cache = True
    if not sel:
        return checkpoint, loras, {}

    notes = []
    if panel_from_cache:
        cached_time = time.strftime("%m-%d %H:%M", time.localtime(panel_cached_at)) if panel_cached_at else "刚才"
        cached_base = str(sel.get("base") or sel.get("baseFamily") or "已保存选择")
        notes.append(
            f"⚠️ 【面板是沿用的，不是你这次点的】这一轮的请求没带上浏览器面板（常见于上一轮还没收尾就连发、"
            f"停掉重发、或后台续跑），于是沿用了本会话 {cached_time} 的选择「{cached_base}」。"
            f"如果你刚改过模型/LoRA/尺寸，请把光标点进输入栏、再发一次；想彻底避免就在这条回复下发新消息。"
        )
    ckpt = str(checkpoint or "").strip()
    panel_base = str(sel.get("base") or "").strip()
    family = str(sel.get("base_family") or sel.get("baseFamily") or "").strip().lower()

    if panel_base and panel_base.lower() not in _EMPTY_MODEL_TOKENS:
        same_base = (not ckpt or ckpt.lower() in _EMPTY_MODEL_TOKENS
                     or _same_model_name(ckpt, panel_base))
        allow_model_base = (
            not same_base
            and not _is_builtin_recipe(ckpt)
            and (not strict_panel_base or preserve_source_base)
        )
        if same_base:
            checkpoint = panel_base
        elif allow_model_base:
            reason = "同参数重出/基于原图复现" if preserve_source_base else "本轮点名"
            notes.append(f"底模按{reason}的「{ckpt}」执行；输入栏选的是「{panel_base}」")
        else:
            if _is_builtin_recipe(ckpt):
                notes.append(f"底模已按输入栏「{panel_base}」执行，忽略工具自带默认底模")
            elif strict_panel_base:
                notes.append(
                    f"底模已按输入栏固定为「{panel_base}」，忽略工具参数传入的「{ckpt}」；"
                    "旧图元数据或模型推断不能覆盖面板，要换底模请切换底部模型选择器。"
                )
            else:
                notes.append(f"底模已按输入栏「{panel_base}」执行，忽略本轮传入的「{ckpt}」")
            checkpoint = panel_base

    lora_text = str(loras or "").strip()
    lora_low = lora_text.lower()
    said_none = lora_low in _LORA_NONE_TOKENS
    mode = str(sel.get("lora_mode") or "auto").strip().lower()
    if mode == "selected":
        mode = "manual"

    def _key_of(token: str) -> str:
        name = str(token).split(":", 1)[0].strip()
        name = os.path.splitext(os.path.basename(name))[0]
        return name.lower()

    def _panel_parts():
        parts = []
        for item in sel.get("loras") or []:
            if isinstance(item, str):
                name, weight = item, None
            elif isinstance(item, dict):
                name, weight = item.get("name", ""), item.get("weight")
            else:
                continue
            name = str(name or "").strip()
            if not name:
                continue
            try:
                if weight is None or weight == "":
                    parts.append(name)
                else:
                    w = max(0.0, min(2.0, float(weight)))
                    parts.append(f"{name}:{w:g}")
            except Exception:
                parts.append(name)
        return parts

    if mode == "none":
        if lora_text and not said_none:
            notes.append(f"输入栏是「本次不用 LoRA」，忽略本轮传入的「{lora_text}」")
        loras = "none"
    elif mode == "manual":
        parts = _panel_parts()
        if parts:
            panel_loras = "|".join(parts)
            if lora_text and not said_none and lora_text != panel_loras:
                notes.append(f"LoRA 已按输入栏「{panel_loras}」执行，忽略本轮传入的「{lora_text}」")
            loras = panel_loras
        elif lora_text and _is_builtin_recipe(lora_text):
            loras = ""
        elif said_none:
            loras = "none"
    else:  # auto：手动区已启用项 + 模型按需求选的功能 LoRA，同名去重
        model_tokens = []
        if lora_text and not said_none:
            if _is_builtin_recipe(lora_text) and family in ("anima", "moss"):
                notes.append("当前是 MOSS/Anima 底模，已忽略 SDXL 默认的 Nyalia 画风 LoRA")
            else:
                model_tokens = [t.strip() for t in re.split(r"[|,，]", lora_text) if t.strip()]

        merged = {}
        order = []
        for token in model_tokens:
            key = _key_of(token)
            if key and key not in merged:
                merged[key] = token
                order.append(key)
        for token in _panel_parts():
            key = _key_of(token)
            if not key:
                continue
            if key not in merged:
                order.append(key)
            elif merged[key] != token:
                notes.append(f"同名 LoRA「{key}」以输入栏权重为准")
            merged[key] = token
        loras = "|".join(merged[k] for k in order)

    sel = dict(sel)
    # 面板里每张 LoRA 选中的触发词（默认词 / 自选词；选「不注入」时该项没有 trigger）：
    # 先存成 文件名→词 的表，等确定最终挂哪些 LoRA 后，再挑出来拼进提示词。
    trig_map = {}
    fixed_map = {}
    fixed_neg_map = {}
    fixed_params_map = {}
    for item in sel.get("loras") or []:
        if not isinstance(item, dict):
            continue
        tname = str(item.get("name") or "").strip()
        if not tname:
            continue
        lkey = os.path.splitext(os.path.basename(tname))[0].lower()
        ttext = str(item.get("trigger") or "").strip()
        if ttext:
            trig_map[lkey] = ttext
        fixed_words = []
        raw_fixed = item.get("fixed_words")
        if isinstance(raw_fixed, list):
            for fw in raw_fixed:
                if isinstance(fw, dict):
                    fw = fw.get("text")
                fw = str(fw or "").strip()
                if fw and fw not in fixed_words and len(fw) <= 300:
                    fixed_words.append(fw)
        if fixed_words:
            fixed_map[lkey] = fixed_words[:100]
        fixed_negative = []
        raw_negative = item.get("fixed_negative")
        if isinstance(raw_negative, list):
            for fw in raw_negative:
                if isinstance(fw, dict):
                    fw = fw.get("text")
                fw = str(fw or "").strip()
                if fw and fw not in fixed_negative and len(fw) <= 300:
                    fixed_negative.append(fw)
        if fixed_negative:
            fixed_neg_map[lkey] = fixed_negative[:100]
        raw_params = item.get("fixed_params")
        if isinstance(raw_params, dict):
            params = {}
            try:
                if raw_params.get("cfg") not in (None, ""):
                    cfgv = float(raw_params.get("cfg"))
                    if 0.1 <= cfgv <= 30:
                        params["cfg"] = round(cfgv, 2)
            except (TypeError, ValueError):
                pass
            try:
                if raw_params.get("steps") not in (None, ""):
                    stepv = int(float(raw_params.get("steps")))
                    if 1 <= stepv <= 150:
                        params["steps"] = stepv
            except (TypeError, ValueError):
                pass
            sampler_v = str(raw_params.get("sampler") or "").strip()
            if sampler_v and len(sampler_v) <= 80 and re.fullmatch(r"[A-Za-z0-9_\-./ ]+", sampler_v):
                params["sampler"] = sampler_v
            if params:
                fixed_params_map[lkey] = params
    sel["_lora_triggers"] = trig_map
    sel["_lora_fixed"] = fixed_map
    sel["_lora_fixed_negative"] = fixed_neg_map
    sel["_lora_fixed_params"] = fixed_params_map
    sel["_notes"] = [n for n in notes if n]
    return checkpoint, loras, sel


def _latest_chat_user_text(chat_id: str = None) -> str:
    """读取当前会话最后一条用户消息，用于阻止模型重放已取消的旧工具调用。"""
    if not chat_id:
        return ""
    import sqlite3

    try:
        con = sqlite3.connect(f"file:{PANEL_DB}?mode=ro", uri=True, timeout=3)
        row = con.execute(
            "select content from chat_message where chat_id=? and role='user' "
            "order by created_at desc limit 1",
            (str(chat_id),),
        ).fetchone()
        con.close()
    except Exception:
        return ""
    if not row or row[0] is None:
        return ""
    raw = str(row[0])
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return str(obj.get("content") or "")
        return str(obj)
    except Exception:
        return raw


_CN_BATCH_DIGITS = {
    "一": 1,
    "两": 2,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}

_BATCH_COUNT_PATTERNS = [
    # 模型/高级用户可能直接写 batch_size=5；表单里常见“图片数：2张”。
    ("param", re.compile(r"batch[_\s-]*size\s*[=:：]\s*(\d+)", re.I)),
    (
        "label",
        re.compile(
            r"(?:图片数量|图像数量|出图数量|生成数量|图片数|图像数|张数|数量)"
            r"\s*[:：是]?\s*(\d+|[一二两三四五六七八九十])"
        ),
    ),
    # 日常说法：“出4张”“同一批来 3 张”“生成 2 张图”。
    (
        "count",
        re.compile(r"(\d+|[一二两三四五六七八九十])\s*张(?:图|图片|照片)?"),
    ),
    (
        "variant",
        re.compile(
            r"(\d+|[一二两三四五六七八九十])\s*个\s*(?:版本|方案|候选|变体|样式)"
        ),
    ),
]

_BATCH_NEGATION_WORDS = ("不要", "不用", "别", "禁止", "不是", "无需", "请勿")
_BATCH_REFERENCE_WORDS = ("参考图", "原图", "输入图", "上传图", "遮罩")


def _batch_number(token: str) -> int | None:
    token = str(token or "").strip()
    if token.isdigit():
        try:
            return int(token)
        except ValueError:
            return None
    return _CN_BATCH_DIGITS.get(token)


def _explicit_batch_size(text: str, maximum: int = 8) -> int | None:
    """从用户最新原话中识别明确的出图数量。

    只识别“图片数：N”“N 张”“N 个版本”等强数量表达；尺寸、步数、柔边像素和
    放大倍率都不带“张/个版本”等量词，因此不会被误判。否定句和“这一张参考图”
    这类指代输入图的表达会跳过。
    """
    if not text:
        return None

    normalized = unicodedata.normalize("NFKC", str(text))
    candidates = {"param": [], "label": [], "count": [], "variant": []}

    for priority, pattern in _BATCH_COUNT_PATTERNS:
        for match in pattern.finditer(normalized):
            value = _batch_number(match.group(1))
            if value is None or value <= 0:
                continue

            clause_start = max(
                normalized.rfind(sep, 0, match.start())
                for sep in "，。；、,;.!?！？\n"
            )
            prefix = normalized[max(clause_start + 1, match.start() - 20):match.start()]
            if any(word in prefix for word in _BATCH_NEGATION_WORDS):
                continue

            # “这一张参考图 / 那张原图”是在指定输入，不是要求生成一张。
            if priority in {"count", "variant"}:
                immediate_prefix = normalized[max(0, match.start() - 1):match.start()]
                suffix = normalized[match.end():match.end() + 10]
                if immediate_prefix in {"这", "那", "某"}:
                    continue
                if any(word in suffix for word in _BATCH_REFERENCE_WORDS):
                    continue

            candidates[priority].append(value)

    for priority in ("param", "label", "variant", "count"):
        if candidates[priority]:
            return max(1, min(int(maximum), candidates[priority][-1]))
    return None


def _fallback_batch_size_from_user_text(
    batch_size, user_text: str, maximum: int = 8
) -> int:
    """模型漏传多张时，用用户原话兜底；模型已传 >1 时不反向覆盖。"""
    try:
        current = int(batch_size)
    except (TypeError, ValueError):
        current = 1
    if current > 1:
        return current
    requested = _explicit_batch_size(user_text, maximum=maximum)
    return requested if requested and requested > 1 else current


def _resolve_batch_size(batch_size, user_text: str, panel: dict = None, maximum: int = 8) -> int:
    """张数优先级：模型显式传参 > 用户原话“N张” > 面板“图片数量” > 默认 1。

    面板值只在用户没有用文字明确数量时生效；面板上限 8，实际还会被
    `_cap_batch_by_pixels` 按「宽×高×放大²」的总像素预算再压一次。
    """
    try:
        current = max(1, int(batch_size))
    except (TypeError, ValueError):
        current = 1
    if current > 1:
        return min(current, maximum)

    requested = _explicit_batch_size(user_text, maximum=maximum)
    if requested and requested >= 1:
        return min(requested, maximum)

    try:
        panel_batch = int((panel or {}).get("batch_size") or 1)
    except (TypeError, ValueError):
        panel_batch = 1
    if panel_batch > 1:
        return min(panel_batch, 8)
    return current


# 人物锁图面板：参考图由画廊服务（3030）上传到这个目录，工具运行时再喂给 ComfyUI。
LOCK_REF_DIR = _pp("lock_ref_dir") or _proj("锁图参考")
LOCK_FACEID_MODEL_KEY = "faceid-plusv2_sdxl"
LOCK_EXPR_MODEL_KEY = "ip-adapter-plus-face_sdxl"
LOCK_STYLE_MODEL_KEY = "ip-adapter-plus_sdxl"
LOCK_FACEID_LORA = "ip-adapter-faceid_sdxl_lora.safetensors"
LOCK_CLIP_KEY = "CLIP-ViT-H-14"
LOCK_POSE_CN_KEY = "xinsir_openpose_sdxl"
# 锁脸时追加的负面词：抑制塑料皮肤/坏手（姿态尾部已留给模型修正手指）。
LOCK_EXTRA_NEG = (
    "plastic skin, waxy skin, deformed fingers, mutated hands, bad hands, "
    "bad anatomy, disfigured, blurry face, extra fingers"
)
# 表情自动识别：用 ComfyUI 自带 Python（有 insightface/onnxruntime）跑本地脚本。
LOCK_PROJECT_DIR = _proj()
EXPR_DETECT_SCRIPT = os.path.join(LOCK_PROJECT_DIR, "tools", "expression_detect.py")
EXPR_FER_MODEL = os.path.join(LOCK_PROJECT_DIR, "models", "emotion-ferplus-8.onnx")
COMFY_PYTHON = os.environ.get("COMFY_PYTHON") or _pp("comfyui_python")
INSIGHTFACE_ROOT = _pp("insightface_root")

# 识别结果 -> 自动追加的出图提示词（booru 风格，适配 Illustrious/NoobAI）。
EXPR_TAG_MAP = {
    "smile": "smile, gentle smile, slight smile",
    "laugh": "open mouth smile, laughing, happy, closed eyes",
    "surprise": "surprised expression, open mouth, wide eyes",
    "sad": "sad expression, frown",
    "angry": "angry expression, furrowed brows, frown",
    "neutral": "expressionless, neutral expression, closed mouth",
}
# 用户提示词已显式写了表情时，不自动覆盖。
EXPR_USER_KEYWORDS = (
    "smile", "smiling", "grin", "laugh", "frown", "scowl", "angry", "sad",
    "surprised", "shocked", "expressionless", "neutral expression",
    "open mouth", "crying", "blush",
)


def _lock_config(panel: dict):
    """解析输入栏「人物锁图」面板经请求头传来的结构化参数；未启用或没传人脸图返回 None。"""
    if not isinstance(panel, dict):
        return None
    lk = panel.get("lock")
    if not isinstance(lk, dict) or not lk.get("enabled"):
        return None
    face = os.path.basename(str(lk.get("face") or "").strip())
    if not face:
        return None

    def num(key, lo, hi, default):
        try:
            v = float(lk.get(key, default))
        except (TypeError, ValueError):
            v = default
        return max(lo, min(hi, v))

    expr_mode = str(lk.get("expr_mode") or ("auto" if lk.get("expr_auto", True) else "off")).strip().lower()
    if expr_mode not in ("auto", "off", *EXPR_TAG_MAP.keys()):
        expr_mode = "auto"

    return {
        "face_file": face,
        "pose_file": os.path.basename(str(lk.get("pose") or "").strip()),
        # 服装/画风参考是独立上传槽；旧面板没有该字段时为空，不再拿人脸特写顶替。
        "style_file": os.path.basename(str(lk.get("style") or "").strip()),
        "face_weight": num("face_weight", 0.0, 1.4, 0.8),
        # FaceID-PlusV2 自带的人脸像素特征强度（表情/视线/角度），与身份 embedding 互补。
        "faceid_v2_weight": num("faceid_v2_weight", 0.0, 3.0, 1.0),
        # 表情/五官画面：IP-Adapter Plus-Face 直接编码对齐后的人脸像素，
        # 笑/视线/头部角度这类“画面表情”主要由这一路传递。
        "expr_weight": num("expr_weight", 0.0, 1.4, 0.65),
        "style_weight": num("style_weight", 0.0, 1.4, 0.5),
        "face_end": num("face_end", 0.3, 1.0, 0.85),
        "expr_end": num("expr_end", 0.3, 1.0, 0.85),
        "pose_weight": num("pose_weight", 0.0, 1.6, 1.0),
        "pose_end": num("pose_end", 0.3, 1.0, 0.9),
        "pose_hands": bool(lk.get("pose_hands", True)),
        "pose_face": bool(lk.get("pose_face", True)),
        # 表情策略：auto=仅在识别到明显表情时补词；也可手动指定或 off 关闭。
        "expr_auto": expr_mode != "off",
        "expr_mode": expr_mode,
    }


def _lock_pick_asset(options, keyword: str):
    """从 ComfyUI 模型枚举里按关键词挑文件，找不到返回空串。"""
    key = str(keyword or "").lower()
    for name in options or []:
        if key in str(name).lower():
            return name
    return ""


def _detect_face_expression(face_file: str, prompt: str):
    """识别人脸参考图表情，返回 (追加提示词, 识别标签)。

    结果按“文件+mtime+大小”缓存到参考图旁，同一张脸不重复加载模型。
    任何失败都返回 ("", None)，绝不阻断出图。
    """
    if not face_file:
        return "", None
    low = str(prompt or "").lower()
    if any(w in low for w in EXPR_USER_KEYWORDS):
        return "", "用户已指定表情"

    path = os.path.join(LOCK_REF_DIR, face_file)
    if not os.path.isfile(path):
        return "", None

    try:
        st = os.stat(path)
        cache_path = path + ".expr.json"
        cache_key = f"{int(st.st_mtime)}_{st.st_size}"
        data = None
        if os.path.isfile(cache_path):
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    cached = json.load(f)
                if cached.get("key") == cache_key:
                    data = cached.get("result")
            except Exception:
                data = None

        if data is None:
            if not (os.path.isfile(COMFY_PYTHON) and os.path.isfile(EXPR_DETECT_SCRIPT)):
                return "", "识别环境缺失"
            cmd = [
                COMFY_PYTHON, "-X", "utf8", EXPR_DETECT_SCRIPT,
                path, INSIGHTFACE_ROOT,
            ]
            if os.path.isfile(EXPR_FER_MODEL):
                cmd.append(EXPR_FER_MODEL)
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=150, encoding="utf-8", errors="replace",
            )
            data = None
            for line in reversed((proc.stdout or "").splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    data = json.loads(line)
                    break
            if data is None:
                return "", None
            try:
                with open(cache_path, "w", encoding="utf-8") as f:
                    json.dump({"key": cache_key, "result": data}, f, ensure_ascii=False)
            except Exception:
                pass

        if not data.get("face"):
            return "", None
        expr = str(data.get("expression") or "unknown")
        # 自动模式只采信明显表情；“中性/不确定”不强行写词，避免误判成面瘫。
        if expr not in ("smile", "laugh", "surprise", "sad", "angry"):
            return "", None
        tags = EXPR_TAG_MAP.get(expr, "")
        return tags, expr if tags else None
    except Exception:
        return "", None


def _mask_belongs_to_latest_user(mask_ref: str, chat_id: str = None) -> bool:
    """带遮罩路径的局部重绘只能对应用户最新一次圈选，避免顺序执行上一轮残留调用。"""
    mask = str(mask_ref or "").strip()
    if not mask or not chat_id:
        return True
    latest = _latest_chat_user_text(chat_id)
    if "【遮罩】" not in latest:
        return True
    base = mask.replace("\\", "/").split("/")[-1]
    return base in latest or mask in latest


def _mask_matches_source_image(
    image_ref: str,
    resolved_image_name: str,
    mask_ref: str,
    resolved_mask_name: str,
    mask_settings: dict = None,
) -> bool:
    """识别模型把原图路径/文件名误填到 mask 参数的情况。

    图库圈选遮罩有 sidecar 或 mask_ 前缀；普通区域自动遮罩不会走显式 mask。
    原图本身是 RGB 照片，不能作为 alpha 选区，否则会生成接近全幅的错误重绘。
    """
    mask = str(mask_ref or "").strip()
    if not mask:
        return False
    settings = mask_settings if isinstance(mask_settings, dict) else {}
    if settings.get("source") == "comfyui-gallery-mask":
        return False

    def base_name(value: str) -> str:
        value = str(value or "").replace("\\", "/").split("?")[0].rstrip("/")
        return value.split("/")[-1].lower()

    mask_base = base_name(resolved_mask_name or mask)
    image_base = base_name(resolved_image_name or image_ref)
    if mask_base.startswith("mask_"):
        return False
    if mask_base and image_base and mask_base == image_base:
        return True

    image_path = str(image_ref or "").strip()
    mask_path = mask
    if os.path.isabs(image_path) and os.path.isabs(mask_path):
        try:
            if os.path.samefile(image_path, mask_path):
                return True
        except OSError:
            if os.path.normcase(os.path.abspath(image_path)) == os.path.normcase(os.path.abspath(mask_path)):
                return True

    # 图库遮罩目录中的历史文件即使被复制/改名，也按可信选区处理。
    try:
        if os.path.isabs(mask_path) and os.path.commonpath(
            [os.path.abspath(mask_path), os.path.abspath(MASK_ROOT)]
        ) == os.path.abspath(MASK_ROOT):
            return False
    except (OSError, ValueError):
        pass

    # Open WebUI 上传原图通常是 <uuid>_gen_xxxxx_.png，而遮罩由图库命名为 mask_gen_...。
    return bool(re.search(r"(?:^|_)gen_\d+", mask_base)) and not mask_base.startswith("mask_")


def _dit_action_unsupported(family: str, action: str) -> str:
    # 这类拒绝也没有提交任务，留一条记录让进度条立刻收起
    _note_reject_progress(f"{family.upper()} 不支持 {action}，没有出图")
    return (
        f"{family.upper()} 的{action}还没有接通对应专用节点或参考链。"
        "普通圈选局部重绘已可直接使用；若当前是锁脸、图生图放大、ControlNet 等高级流程，"
        "请在面板里切回 SDXL/Illustrious/NoobAI 底模，或等对应节点接入。"
        "工具不会偷偷换成别的架构后仍声称使用原模型。"
    )


# ---------------------------------------------------------------- 资产查询

def _object_info() -> dict:
    with httpx.Client(timeout=60) as c:
        return c.get(f"{COMFY}/object_info").json()


def _enum(info: dict, node: str, field: str) -> list:
    """读某个节点的下拉候选值。ComfyUI 现在有三种给法，都得认：
    1) ["a","b"]                      老格式
    2) [["a","b"]]                    包了一层
    3) ["COMBO", {"options":["a"]}]   新版 COMBO 写法（UpscaleModelLoader 这种）
    """
    try:
        spec = info[node]["input"]
    except Exception:
        return []
    for group in ("required", "optional"):
        try:
            raw = spec.get(group, {})[field]
        except Exception:
            continue
        if not isinstance(raw, list) or not raw:
            continue
        first = raw[0]
        # 新版 COMBO
        if first == "COMBO" and len(raw) > 1 and isinstance(raw[1], dict):
            opts = raw[1].get("options")
            if isinstance(opts, list):
                return [x for x in opts if isinstance(x, str)]
        if isinstance(first, dict):
            opts = first.get("options")
            if isinstance(opts, list):
                return [x for x in opts if isinstance(x, str)]
        # 包了一层
        if isinstance(first, list):
            return [x for x in first if isinstance(x, str)]
        # 老格式
        vals = [x for x in raw if isinstance(x, str)]
        if vals:
            return vals
    return []


def _load_assets() -> dict:
    info = _object_info()
    return {
        "checkpoints": _enum(info, "CheckpointLoaderSimple", "ckpt_name"),
        "loras": _enum(info, "LoraLoader", "lora_name"),
        "samplers": _enum(info, "KSampler", "sampler_name"),
        "schedulers": _enum(info, "KSampler", "scheduler"),
        "upscale_methods": _enum(info, "LatentUpscaleBy", "upscale_method"),
        "controlnets": _enum(info, "ControlNetLoader", "control_net_name"),
        "ipadapters": _enum(info, "IPAdapterModelLoader", "ipadapter_file"),
        "clip_vision": _enum(info, "CLIPVisionLoader", "clip_name"),
        "diffusion_models": _enum(info, "UNETLoader", "unet_name"),
        "text_encoders": _enum(info, "CLIPLoader", "clip_name"),
        "vaes": _enum(info, "VAELoader", "vae_name"),
        "nodes": set(info.keys()),
    }


def _cn_is_sd15(name: str) -> bool:
    n = name.lower()
    return ("sd15" in n) or ("sd1.5" in n) or ("sd11" in n) or ("control_v11" in n) or ("control_v1p" in n)


def _pick_inpaint_cn(assets: dict, ckpt: str, want: str = "auto"):
    """选局部重绘专用的 inpaint ControlNet。

    返回 (cn_name, kind)；没有合适的就返回 ("", "")，调用方退回经典遮罩采样。
    kind:
      - "alimama"：SDXL/NoobAI 系 inpaint CN，用 ControlNetInpaintingAliMamaApply
      - "advanced"：SD1.5 control_v11p_sd15_inpaint，用 ControlNetApplyAdvanced（喂涂黑图）
    want:
      - "auto"/"" 按底模家族自动挑
      - "off"/"none"/"无"/"经典" 明确不用
      - 其它字符串当作文件名关键词强制指定
    """
    cns = assets.get("controlnets", []) or []
    nodes = assets.get("nodes", set()) or set()
    w = str(want or "auto").strip().lower()

    if w in ("off", "none", "no", "无", "不用", "关闭", "经典", "普通"):
        return "", ""

    if w not in ("auto", "yes", "on", "true", "1", "自动", "开启", ""):
        hit = _pick(want, cns)
        if not hit:
            raise ValueError(f"找不到指定的局部重绘 ControlNet：{want}")
        kind = "advanced" if _cn_is_sd15(hit) else "alimama"
        if kind == "alimama" and "ControlNetInpaintingAliMamaApply" not in nodes:
            kind = "advanced" if "ControlNetApplyAdvanced" in nodes else ""
        return hit, kind

    if _is_sd15(ckpt):
        name = _pick("control_v11p_sd15_inpaint", cns)
        if not name:
            cand = [x for x in cns if "inpaint" in x.lower() and _cn_is_sd15(x)]
            name = cand[0] if cand else ""
        return (name, "advanced") if name and "ControlNetApplyAdvanced" in nodes else ("", "")

    # SDXL / Illustrious / NoobAI 家族：优先新一代 inpaint CN，明确排除 SD1.5 的
    pool = [x for x in cns if "inpaint" in x.lower() and not _cn_is_sd15(x)]
    if not pool:
        return "", ""

    def score(x: str) -> int:
        n = x.lower()
        s = 0
        for kw, p in (("noobai", 5), ("noob", 4), ("wenaka", 5), ("illustrious", 4),
                      ("sdxl", 3), ("inpainting", 2), ("inpaint", 1), ("fp16", 1)):
            if kw in n:
                s += p
        return s

    name = sorted(pool, key=score, reverse=True)[0]
    if "ControlNetInpaintingAliMamaApply" in nodes:
        return name, "alimama"
    if "ControlNetApplyAdvanced" in nodes:
        return name, "advanced"
    return "", ""


def _blackout_masked(image_bytes: bytes, mask_bytes: bytes) -> bytes:
    """把遮罩要重绘的洞在原图上涂成纯黑，作为 inpaint ControlNet 的引导图。

    多数 inpaint CN 的训练输入就是「挖空区域涂黑的原图」；alpha=0 / 遮罩白=洞。
    """
    import io

    from PIL import Image

    im = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    alpha = Image.open(io.BytesIO(mask_bytes)).convert("RGBA").split()[-1]
    if alpha.size != im.size:
        alpha = alpha.resize(im.size, Image.NEAREST)
    black = Image.new("RGB", im.size, (0, 0, 0))
    # alpha 小的地方是洞（我们的遮罩约定：透明=要重绘）
    hole = alpha.point(lambda v: 255 if v < 128 else 0)
    return _png(Image.composite(black, im, hole))


_PICK_STOPWORDS = {"the", "and", "for", "with", "from"}


def _pick(name: str, options: list) -> str:
    """把人话里的名字对到 ComfyUI 里的真实文件名。"""
    if not name:
        return ""
    raw = name.strip()
    low = raw.lower()
    # Civitai 版本号/文件号、旧文件名、用户口语别名先翻译成新文件名关键词。
    for keys, alias in LORA_QUERY_ALIASES:
        if any(k in low for k in keys):
            low += " " + alias.lower()
    bare = low[:-12] if low.endswith(".safetensors") else low

    for o in options:
        if o == raw:
            return o
    for o in options:
        if o.lower() == low:
            return o
    for o in options:
        if bare and bare in o.lower():
            return o

    # 分词兜底：取名字里较长的词做匹配；v1/v2、1.5 这类版本号即使短也必须参与，
    # 否则 "anima-nai5 v2" 会因为 v2 只有两个字符而和 v1 同分、按文件名顺序误选 v1。
    tokens = [
        t for t in bare.replace("-", " ").replace("_", " ").replace("(", " ").replace(")", " ").split()
        if (len(t) >= 3 and t not in _PICK_STOPWORDS) or re.fullmatch(r"v?\d+(?:\.\d+)*", t)
    ]
    versions = set(re.findall(r"v\d+(?:\.\d+)+|v\d+|\d+\.\d+", low))
    best, best_score = "", -10**9
    for o in options:
        ol = o.lower()
        score = sum(3 if re.fullmatch(r"v?\d+(?:\.\d+)*", t) else 1 for t in tokens if t in ol)
        for ver in versions:
            if ver in ol:
                score += 20
            else:
                score -= 12
        if score > best_score:
            best, best_score = o, score
    return best


def _pick_lora(name: str, assets: dict, family: str = "") -> str:
    """DiT 新链路优先在同架构 LoRA 里匹配，避免 MOSS/Anima 同名画风互相误选。

    面板（输入栏「绘图模型」）传来的就是 ComfyUI 里的真实文件名，先做一次
    文件级精确比对——同架构池子是按文件名里有没有 "anima" 之类筛的，
    「Ani平涂镜头感（AniFrame&Anime Through the Lens）」这种名字里没有 "anima"
    的合法 Ani LoRA 会掉出池子，再去模糊匹配就会张冠李戴（曾被对成构图增强）。
    """
    all_loras = assets.get("loras", []) or []
    raw = str(name or "").strip()
    if raw:
        for o in all_loras:
            if o == raw:
                return o
        base = os.path.splitext(os.path.basename(raw))[0].lower()
        for o in all_loras:
            if os.path.splitext(os.path.basename(o))[0].lower() == base:
                return o
    fam = str(family or "").lower()
    if fam in ("moss", "anima"):
        pool = [n for n in all_loras if fam in n.lower()]
        hit = _pick(name, pool)
        if hit:
            return hit
    return _pick(name, all_loras)


def _resolve_ckpt(name: str, opts: list) -> tuple:
    hit = _pick(name, opts)
    if hit:
        return hit, ""
    return "", f"没有找到名为「{name}」的底模。可用的有：{'; '.join(opts)}"


def _parse_loras(loras) -> list:
    """支持 'a:0.9|b:0.7' / JSON 列表 / 纯名字。"""
    if not loras:
        return []
    items = []
    if isinstance(loras, list):
        items = loras
    else:
        s = str(loras).strip()
        if s.startswith("["):
            try:
                items = json.loads(s)
            except Exception:
                items = [x for x in s.replace("|", ",").split(",") if x.strip()]
        else:
            items = [x for x in s.split("|") if x.strip()]

    out = []
    for it in items:
        if isinstance(it, dict):
            out.append((str(it.get("name", "")).strip(), float(it.get("weight", -1.0))))
            continue
        t = str(it).strip()
        if not t:
            continue
        w = -1.0
        if ":" in t:
            head, tail = t.rsplit(":", 1)
            try:
                w = float(tail)
                t = head.strip()
            except ValueError:
                pass
        out.append((t, w))
    return out


# ---------------------------------------------------------------- 工作流拼装

class _Graph:
    def __init__(self):
        self.nodes = {}
        self._n = 0

    def add(self, class_type: str, inputs: dict) -> str:
        self._n += 1
        nid = str(self._n)
        self.nodes[nid] = {"class_type": class_type, "inputs": inputs}
        return nid

    def dump(self) -> dict:
        return self.nodes


def _ip_apply(
    g,
    model_ref,
    image_name: str,
    weight: float = 0.8,
    preset: str = "PLUS FACE (portraits)",
    weight_type: str = "linear",
    start: float = 0.0,
    end: float = 0.6,
):
    """挂一个 IPAdapter：把参考图的人脸/风格注入模型。返回新的 model 引用。
    end 默认只作用到 60% 的采样步——后面 40% 交给提示词自己画，
    否则参考图的柔光/低对比会一路压到收尾，出图发灰发糊（试过）。
    """
    li = g.add("LoadImage", {"image": image_name})
    uni = g.add("IPAdapterUnifiedLoader", {"model": model_ref, "preset": preset})
    adv = g.add(
        "IPAdapterAdvanced",
        {
            "model": [uni, 0],
            "ipadapter": [uni, 1],
            "image": [li, 0],
            "weight": float(weight),
            "weight_type": weight_type,
            "combine_embeds": "concat",
            "start_at": float(start),
            "end_at": float(end),
            "embeds_scaling": "V only",
        },
    )
    return [adv, 0]


def _build(
    prompt: str,
    negative: str,
    ckpt: str,
    loras: list,
    width: int,
    height: int,
    steps: int,
    cfg: float,
    sampler: str,
    scheduler: str,
    seed: int,
    batch: int,
    hires_scale: float,
    hires_denoise: float,
    hires_steps: int,
    hires_method: str,
    prefix: str,
    quality_prefix: str,
    ip_image: str = "",
    ip_weight: float = 0.7,
    ip_preset: str = "PLUS FACE (portraits)",
    lottery_denoise: float = 0.0,
    lock: dict = None,
) -> dict:
    g = _Graph()

    ck = g.add("CheckpointLoaderSimple", {"ckpt_name": ckpt})
    model_ref, clip_ref = [ck, 0], [ck, 1]

    for name, weight in loras:
        nid = g.add(
            "LoraLoader",
            {
                "model": model_ref,
                "clip": clip_ref,
                "lora_name": name,
                "strength_model": weight,
                "strength_clip": weight,
            },
        )
        model_ref, clip_ref = [nid, 0], [nid, 1]

    pos_text = ", ".join([t for t in [quality_prefix.strip(), prompt.strip()] if t])
    pos = g.add("CLIPTextEncode", {"clip": clip_ref, "text": pos_text})
    neg = g.add("CLIPTextEncode", {"clip": clip_ref, "text": negative})

    if ip_image:
        model_ref = _ip_apply(g, model_ref, ip_image, ip_weight, ip_preset)

    # 人物锁图面板：FaceID-PlusV2 管身份，标准 IP-Adapter Plus 管服装/画风，
    # DWPose + SDXL OpenPose ControlNet 管姿态。三路职责分开，权重不混算。
    cond_pos, cond_neg = [pos, 0], [neg, 0]
    if lock:
        clip_vision_name = lock.get("clip_vision")
        if clip_vision_name:
            clipv = g.add("CLIPVisionLoader", {"clip_name": clip_vision_name})
        else:
            clipv = None

        face_image_node = g.add("LoadImage", {"image": lock["face_image"]})

        if lock.get("face_model"):
            insight = g.add(
                "IPAdapterInsightFaceLoader", {"provider": "CUDA", "model_name": "buffalo_l"}
            )
            face_loader = g.add(
                "IPAdapterModelLoader", {"ipadapter_file": lock["face_model"]}
            )
            face_inputs = {
                "model": model_ref,
                "ipadapter": [face_loader, 0],
                "image": [face_image_node, 0],
                "weight": float(lock["face_weight"]),
                "weight_faceidv2": float(lock.get("faceid_v2_weight", 1.0)),
                "weight_type": "linear",
                "combine_embeds": "concat",
                "start_at": 0.0,
                "end_at": float(lock["face_end"]),
                "embeds_scaling": "V only",
                "insightface": [insight, 0],
            }
            if clipv is not None:
                face_inputs["clip_vision"] = [clipv, 0]
            face_id = g.add("IPAdapterFaceID", face_inputs)
            model_ref = [face_id, 0]

        def _ipa_advanced(model_ref, ipa_file, image_ref, weight, end_at):
            loader = g.add("IPAdapterModelLoader", {"ipadapter_file": ipa_file})
            inputs = {
                "model": model_ref,
                "ipadapter": [loader, 0],
                "image": image_ref,
                "weight": float(weight),
                "weight_type": "linear",
                "combine_embeds": "concat",
                "start_at": 0.0,
                "end_at": float(end_at),
                "embeds_scaling": "V only",
            }
            if clipv is not None:
                inputs["clip_vision"] = [clipv, 0]
            node_id = g.add("IPAdapterAdvanced", inputs)
            return [node_id, 0]

        # 表情/五官画面：Plus-Face 直接吃人脸裁剪图，传递笑容、视线、头部角度。
        expr_w = float(lock.get("expr_weight") or 0.0)
        if expr_w > 0.01 and lock.get("expr_model"):
            model_ref = _ipa_advanced(
                model_ref,
                lock["expr_model"],
                [face_image_node, 0],
                expr_w,
                lock.get("expr_end", 0.85),
            )

        # 服装/画风参考：独立整身图；没有单独上传时不允许用人脸特写顶替，
        # 否则会把特写构图和饰品硬抄到成品里。
        style_w = float(lock.get("style_weight") or 0.0)
        if style_w > 0.01 and lock.get("style_model") and lock.get("style_image"):
            style_image_node = g.add("LoadImage", {"image": lock["style_image"]})
            model_ref = _ipa_advanced(
                model_ref,
                lock["style_model"],
                [style_image_node, 0],
                style_w,
                0.8,
            )

        if lock.get("pose_image") and lock.get("pose_cn"):
            pose_src = g.add("LoadImage", {"image": lock["pose_image"]})
            dw_inputs = {
                "image": [pose_src, 0],
                "detect_hand": "enable" if lock.get("pose_hands", True) else "disable",
                "detect_body": "enable",
                # 面部关键点帮助传递头部朝向与嘴部开合；xinsir CN 对稀疏脸点兼容。
                "detect_face": "enable" if lock.get("pose_face", True) else "disable",
                "resolution": 1024,
                "scale_stick_for_xinsr_cn": "enable",
            }
            if lock.get("dw_bbox"):
                dw_inputs["bbox_detector"] = lock["dw_bbox"]
            if lock.get("dw_pose"):
                dw_inputs["pose_estimator"] = lock["dw_pose"]
            pose_map = g.add("DWPreprocessor", dw_inputs)
            cn_loader = g.add("ControlNetLoader", {"control_net_name": lock["pose_cn"]})
            cn_apply = g.add(
                "ControlNetApplyAdvanced",
                {
                    "positive": cond_pos,
                    "negative": cond_neg,
                    "control_net": [cn_loader, 0],
                    "image": [pose_map, 0],
                    "strength": float(lock["pose_weight"]),
                    "start_percent": 0.0,
                    "end_percent": float(lock["pose_end"]),
                    "vae": [ck, 2],
                },
            )
            cond_pos, cond_neg = [cn_apply, 0], [cn_apply, 1]

    lottery = int(batch) > 1 and float(lottery_denoise or 0.0) > 0.01
    first_batch = 1 if lottery else int(batch)
    lat = g.add("EmptyLatentImage", {"width": width, "height": height, "batch_size": first_batch})

    ks = g.add(
        "KSampler",
        {
            "model": model_ref,
            "seed": seed,
            "steps": steps,
            "cfg": cfg,
            "sampler_name": sampler,
            "scheduler": scheduler,
            "positive": cond_pos,
            "negative": cond_neg,
            "latent_image": [lat, 0],
            "denoise": 1.0,
        },
    )

    latent_out = [ks, 0]
    if lottery:
        # 同一份基础 latent 复制 N 份，再用同一提示词和较低 denoise 并行细化。
        # 这比直接 EmptyLatent(batch=N) 更能锁住构图，同时让每张的细节噪声独立。
        rep = g.add("RepeatLatentBatch", {"samples": latent_out, "amount": int(batch)})
        ks_lottery = g.add(
            "KSampler",
            {
                "model": model_ref,
                "seed": seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": sampler,
                "scheduler": scheduler,
                "positive": cond_pos,
                "negative": cond_neg,
                "latent_image": [rep, 0],
                "denoise": float(lottery_denoise),
            },
        )
        latent_out = [ks_lottery, 0]
    if hires_scale and hires_scale > 1.001:
        up = g.add(
            "LatentUpscaleBy",
            {"samples": latent_out, "upscale_method": hires_method, "scale_by": float(hires_scale)},
        )
        ks2 = g.add(
            "KSampler",
            {
                "model": model_ref,
                "seed": seed,
                "steps": hires_steps or steps,
                "cfg": cfg,
                "sampler_name": sampler,
                "scheduler": scheduler,
                "positive": cond_pos,
                "negative": cond_neg,
                "latent_image": [up, 0],
                "denoise": hires_denoise,
            },
        )
        latent_out = [ks2, 0]

    dec = g.add(
        "VAEDecodeTiled",
        {
            "samples": latent_out,
            "vae": [ck, 2],
            "tile_size": 512,
            "overlap": 64,
            "temporal_size": 64,
            "temporal_overlap": 8,
        },
    )
    g.add("SaveImage", {"images": [dec, 0], "filename_prefix": prefix})
    return g.dump()


# ------------------------------------------------- MOSS / Anima 独立 DiT 流程


def _family_text(text: str = "") -> str:
    """只看底模/编码器名字判断架构。"""
    blob = str(text or "").lower()
    if "seedvr2" in blob:
        return "upscale"          # 纯放大模型，不是底模
    if "krea2" in blob or "kroma" in blob or "wevisone" in blob:
        return "krea2"
    if "moss" in blob:
        return "moss"
    if "anima" in blob or "qwen_3_06b" in blob or "cosmos_predict2" in blob:
        return "anima"
    return "sdxl"


def _lora_family(name: str) -> str:
    """按 LoRA 文件名猜它训练用的架构；猜不出来返回空串（不参与拦截）。"""
    n = os.path.splitext(os.path.basename(str(name or "")))[0].lower()
    if not n:
        return ""
    if "krea2" in n or "kroma" in n:
        return "krea2"
    if "moss" in n:
        return "moss"
    if n.startswith("ani") or "anima" in n or "ani30" in n or "ani60" in n:
        return "anima"
    if "nyalia" in n or "illustri" in n or "noob" in n or "sdxl" in n:
        return "sdxl"
    return ""


def _family_of(text: str = "", lora_names=None) -> str:
    """按底模/编码器/LoRA 文件名判断绘画架构。

    MOSS-Image、Anima、SDXL/Illustrious/Noob 是三套不能混用的加载链。
    底模和 LoRA 分开判断——底模名字能给出明确架构时以底模为准，
    避免 LoRA 名字里的 “Ani” 把 Illustrious 底模误判进 DiT 分支；
    只有底模完全没给时才用 LoRA 名兜底。自带默认底模不再兜底：
    它本身就是 SDXL（Illustrious），再兜底只会让 Anima 的 LoRA 偷偷换掉链路。
    """
    fam = _family_text(text)
    if fam != "sdxl":
        return fam
    if not str(text or "").strip():
        for n in lora_names or []:
            f = _lora_family(n)
            if f and f != "sdxl":
                return f
    return "sdxl"


class LoraFamilyMismatch(ValueError):
    """跨架构 LoRA：调用方要原样把说明给用户，不要套「XX 前就出问题了」的前缀。"""


_LORA_FAMILY_NAME = {"moss": "MOSS", "anima": "Anima", "sdxl": "SDXL", "krea2": "Krea2 编辑"}

# Krea2 系底模只能走编辑链（krea2_edit / krea2_inpaint）。出图/图生图/局部重绘这些老链路
# 里没有 Krea2EditModelPatch 和 GroundedEncode，硬跑只会报「不是独立 DiT 家族」。
# 这里给一句能直接照着做的话，别让模型自己猜。
_KREA2_REDIRECT = (
    "【把下面两行原样转告用户，不要自己缩写】\n"
    "Krea2（Kroma-OPD / turbo）是编辑专用底模，{action}这条链还没有接它，本次没有出图。\n"
    "要改图、换装、换背景、改光影 → 直接调 krea2_edit（给它一张图 + 一句中文指令，不用先画一张）；"
    "要从零画一张 → 把面板底模换成 Anima 再出图（本地现在只有 Anima 能文生图）。"
    "另外：Krea2 的编辑 LoRA（general/identity/anypaint/lineart）只能配 Krea2 底模，别挂到别的底模上。"
)


def _krea2_redirect(action: str) -> str:
    _note_reject_progress(f"Krea2 底模不支持{action}，没有出图")
    return _KREA2_REDIRECT.format(action=action)


#   双身份：draw 能出哪几种家族的图，由工具内容在末尾覆盖。
# comfy_draw（生图身份）只放 anima/moss/sdxl；comfy_edit（改图身份）只放 krea2。
# 老 comfy_flow 不覆盖，等于全放行，保持原行为。
DRAW_ALLOW_FAMILIES = ("anima", "moss", "sdxl", "krea2")

_FAMILY_CN = {"anima": "Anima", "moss": "MOSS", "sdxl": "SDXL", "krea2": "Krea2"}


def _identity_refuse(family: str) -> str:
    """身份和面板底模池不一致时，别硬出图，直接说清该换什么。"""
    fam = _FAMILY_CN.get(family, family)
    allowed = "、".join(_FAMILY_CN.get(x, x) for x in DRAW_ALLOW_FAMILIES)
    _note_reject_progress(f"当前身份不能出 {fam} 图，没有出图")
    return (
        f"【把下面这句原样转告用户】当前这个助手身份只能出 {allowed} 的图，"
        f"但面板上选的底模是 {fam}，所以这次没有出图。\n"
        f"两种做法：① 在输入栏「绘图模型」里换成本身份支持的底模；"
        f"② 换用另一个身份（生图 / 改图各管一半）再发一次。"
    )


def _lora_family_guard(family: str, loras: list) -> str:
    """跨架构 LoRA 直接拒绝：挂上去要么加载报错，要么整张废图。

    返回的是给用户看的最终说明，字段固定、上下分明——上层模型复述时按字段抄就不会读反。
    """
    bad = []
    for name, _w in loras or []:
        fam = _lora_family(name)
        if fam and fam != family:
            label = os.path.splitext(os.path.basename(str(name)))[0]
            bad.append((label, fam))
    if not bad:
        return ""
    base = _LORA_FAMILY_NAME.get(family, family)
    conflict = "；".join(f"{label}（{_LORA_FAMILY_NAME.get(fam, fam)} 架构）" for label, fam in bad)
    bad_fam = next(f for _l, f in bad)
    _note_reject_progress(
        f"跨架构拦截：底模 {base}，LoRA 是 {_LORA_FAMILY_NAME.get(bad_fam, bad_fam)} 架构"
    )
    return (
        f"【跨架构拦截】本次没有出图。\n"
        f"【底模架构】{base}\n"
        f"【冲突 LoRA】{conflict}\n"
        f"【拒绝原因】跨架构 LoRA 与底模不兼容，加载会报错或出废图。这条限制在工具内部，"
        f"换工具、换写法、改用 run_workflow 拼同一套组合都会被拒。\n"
        f"【正确操作】二选一：① 保留底模，移除上面这些 LoRA；② 保留 LoRA，把底模切到 "
        f"{_LORA_FAMILY_NAME.get(bad_fam, '同架构')} 架构的底模。\n"
        f"【补充】本次只是没执行，不代表该底模不支持当前这个操作本身。"
    )


def _workflow_family_problems(wf: dict) -> str:
    """自查工作流里有没有跨架构的底模 + LoRA 组合。"""
    ckpts, loras = [], []
    for node in wf.values():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "")
        ins = node.get("inputs") or {}
        if ct in ("CheckpointLoaderSimple", "CheckpointLoader"):
            ckpts.append(str(ins.get("ckpt_name") or ""))
        elif ct in ("UNETLoader", "UnetLoaderGGUF"):
            ckpts.append(str(ins.get("unet_name") or ""))
        elif ct in ("LoraLoader", "LoraLoaderModelOnly"):
            loras.append(str(ins.get("lora_name") or ""))
    fams = {_family_text(c) for c in ckpts if c}
    fams |= {_lora_family(x) for x in loras}
    fams = {f for f in fams if f}
    if len(fams) > 1:
        detail = "、".join(sorted(_LORA_FAMILY_NAME.get(f, f) for f in fams))
        _note_reject_progress(f"跨架构拦截：工作流混用了 {detail}，没有提交")
        return (
            f"【跨架构拦截】这个工作流没有提交。\n"
            f"【混用的架构】{detail}\n"
            f"【拒绝原因】跨架构的底模和 LoRA 放在同一张图里会直接报错或出废图。"
            f"这条限制在工具内部，改写节点、换调用入口都不会放行。\n"
            f"【正确操作】把底模、LoRA、文本编码器统一到同一架构后重写工作流。"
        )
    return ""


def _is_nai5_lora(name: str) -> bool:
    n = str(name or "").lower()
    return "nai5" in n or "painterly" in n or "油画湿润厚涂" in n


def _lora_default_weight(name: str, family: str = "") -> float:
    """没写权重时，按 LoRA 发布页的推荐值给。"""
    n = str(name or "").lower()
    if _is_nai5_lora(n):
        # 旧 Anima v1 已删除；现在保留的 Anima 中文名文件就是原 v2，按作者建议给较高权重。
        if "anima-v2" in n or ("anima" in n and "油画" in n) or "3406761" in n:
            return 1.25
        return 1.0
    if family in ("moss", "anima"):
        return 0.9
    return 0.9


def _pick_best(options: list, must=(), prefer=(), avoid=()) -> str:
    """从文件名列表里按关键词打分挑最匹配的一个。"""
    best, best_score = "", -10**9
    for raw in options or []:
        n = str(raw).lower()
        if must and not all(k in n for k in must):
            continue
        score = 0
        for i, k in enumerate(prefer):
            if k in n:
                score += 100 - i * 3
        for k in avoid:
            if k in n:
                score -= 40
        if score > best_score:
            best, best_score = raw, score
    return best


def _resolve_dit_stack(assets: dict, family: str, diffusion: str = "", text_encoder: str = "", vae: str = "") -> dict:
    """选 MOSS / Anima 的 DiT、文本编码器、VAE 三件套。"""
    dits = assets.get("diffusion_models", []) or []
    tes = assets.get("text_encoders", []) or []
    vaes = assets.get("vaes", []) or []

    if family == "moss":
        dit = (
            _pick(diffusion, dits) if diffusion else ""
        ) or _pick_best(
            dits,
            must=("moss",),
            prefer=("moss_image_base_int8_convrot", "moss_image_base", "base_int8", "base_bf16", "moss"),
            avoid=("sft", "edit", "control", "depth"),
        )
        te = (
            _pick(text_encoder, tes) if text_encoder else ""
        ) or _pick_best(
            tes,
            must=("qwen3.5",),
            prefer=("w4a8_gptq", "9b", "qwen35", "qwen3.5"),
            avoid=("vl",),
        )
        vae = (_pick(vae, vaes) if vae else "") or _pick_best(
            vaes, must=("flux2",), prefer=("flux2-vae_small", "small", "flux2"), avoid=()
        )
        clip_type, latent_kind, shift = "moss_image", "flux2", None
        default_steps, default_cfg, sampler, scheduler = 25, 2.5, "er_sde", "simple"
    elif family == "anima":
        dit = (
            _pick(diffusion, dits) if diffusion else ""
        ) or _pick_best(
            dits,
            must=("anima",),
            prefer=("anima-base-v1.0", "base-v1.0", "anima_base", "base"),
            avoid=("aesthetic", "turbo", "preview", "lite", "v1.1", "v1.2", "v2"),
        )
        te = (
            _pick(text_encoder, tes) if text_encoder else ""
        ) or _pick_best(tes, must=("qwen_3_06b",), prefer=("qwen_3_06b_base", "06b"), avoid=())
        vae = (_pick(vae, vaes) if vae else "") or _pick_best(
            vaes, must=("qwen_image",), prefer=("qwen_image_vae",), avoid=()
        )
        # 官方 anima_comparison.json 里 CLIPLoader type 仍是 stable_diffusion；
        # 真正的 AnimaTokenizer/网络结构由 ComfyUI 按权重识别。
        clip_type, latent_kind, shift = "stable_diffusion", "sdxl4", 3.0
        default_steps, default_cfg, sampler, scheduler = 30, 4.0, "er_sde", "simple"
    else:
        raise ValueError(f"不是独立 DiT 家族：{family}")

    missing = []
    if not dit:
        missing.append("扩散模型 diffusion_models")
    if not te:
        missing.append("文本编码器 text_encoders")
    if not vae:
        missing.append("VAE")
    if missing:
        raise ValueError(
            f"{family} 缺少：{'、'.join(missing)}。"
            f"已扫描目录：diffusion_models={dits}; text_encoders={tes}; vae={vaes}。"
            "若文件刚下载完，重启 ComfyUI 后再试。"
        )

    return {
        "family": family,
        "dit": dit,
        "text_encoder": te,
        "vae": vae,
        "clip_type": clip_type,
        "latent_kind": latent_kind,
        "shift": shift,
        "steps": default_steps,
        "cfg": default_cfg,
        "sampler": sampler,
        "scheduler": scheduler,
    }


_NAI5_STYLE_WORDS = (
    "@painterly cine", "painterly cine",
    "nuanced lighting transitions", "balanced visual hierarchy",
    "moist glossy skin highlight",
)


def _strip_nai5_words(text: str) -> str:
    """没有挂 nai5 厚涂 LoRA 时，把它的触发词/辅助词从提示词里清掉。"""
    p = str(text or "")
    if not p:
        return p
    low = p.lower()
    if not any(w in low for w in _NAI5_STYLE_WORDS):
        return p
    for word in _NAI5_STYLE_WORDS:
        p = re.sub(re.escape(word), " ", p, flags=re.I)
    p = re.sub(r",\s*", ", ", p)
    p = re.sub(r"(?:,\s*)+", ", ", p)
    return p.strip(" ,")


_PAINT_STYLE_HINTS = (
    "oil painting", "impressionis", "monet", "油画", "印象派", "莫奈",
    "水彩", "watercolor", "笔触", "brushstroke", "brushwork",
)
_PAINT_MEDIUM_WORDS = (
    "oil painting texture", "visible brushstroke", "loose brushwork",
    "plein air", "canvas texture", "impasto",
)


def _style_medium_boost(text: str) -> str:
    """用户点了油画/印象派/莫奈这类画风时，补上“材质词”。

    验证（2026-12-16 A/B，Anima 底模、不挂 LoRA、同种子）：
      只有 "impressionist painting style, monet-style brushstrokes" → 还是动漫平涂；
      补上 oil painting texture / visible brushstrokes / loose brushwork / plein air painting
      → 立刻出现真实的厚涂笔触和画布质感。
    泛泛的流派词对动漫底模几乎没用，决定质感的是这几句物质描述，所以这里做兜底。
    """
    p = str(text or "")
    low = p.lower()
    if not any(h in low for h in _PAINT_STYLE_HINTS):
        return p
    if any(w in low for w in _PAINT_MEDIUM_WORDS):
        return p
    return p.rstrip(" ,.") + (
        ", oil painting texture, visible brushstrokes, loose brushwork, "
        "light and shadow play, plein air painting"
    )


# ---------------------------------------------------------------- 渲染档位
# 面板只给一个“语义档位”，这里按底模方言翻译成具体正/负向词。
# 统一的是“真人感/动漫感的方向”，不是各底模最终外观；每个动漫底模还有写实上限。
RENDER_LEVELS = ("flat_anime", "semi_anime", "thick_anime", "painterly_real", "photo_real")
RENDER_LEVEL_LABELS = {
    "auto": "自动",
    "flat_anime": "平涂动漫",
    "semi_anime": "半厚涂动漫",
    "thick_anime": "厚涂动漫",
    "painterly_real": "厚涂真人",
    "photo_real": "照片真人",
}
_LEVEL_INDEX = {k: i for i, k in enumerate(RENDER_LEVELS)}

# 与“平涂/照片”档位直接打架的绘画材质词：这两档下即使是 _style_medium_boost 刚补的也要剥掉。
_PAINT_TEXTURE_RE = re.compile(
    r"(?:oil painting texture|visible brushstrokes?|loose brush(?:work|strokes?)|"
    r"canvas texture|impasto|thick paint(?: texture)?|oil painting|"
    r"watercolor(?: texture)?|painterly brushwork)",
    re.I,
)

# 写实系大模型文件名特征（本地目前没装，先把方言和上限预留好）。
_REAL_CKPT_HINTS = (
    "realvis", "juggernaut", "realistic", "epicrealism", "photoreal",
    "dreamshaper", "realitiesedge", "leosam", "absolutereality",
    "majicmixreal", "realismengine", "sd_xl_base", "sdxl_base",
)
_ANIME_CKPT_HINTS = (
    "anime", "illustrious", "noobai", "noob", "nyalia", "anything",
    "counterfeit", "animagine", "wai", "hassaku", "moss", "anima",
)

# (方言, 档位) -> (正向词, 负向词)。动漫系用标签方言，写实系用更自然的摄影/绘画描述。
_RENDER_WORDS = {
    ("anime", "flat_anime"): (
        "anime style, 2d, flat color, cel shading, clean lineart, crisp anime coloring",
        "realistic, photorealistic, 3d, oil painting, painterly, thick paint, "
        "visible brushstrokes, impasto, sketch, grayscale",
    ),
    ("anime", "semi_anime"): (
        "anime illustration, semi-realistic anime, painterly anime, soft shading, "
        "stylized facial features, detailed anime eyes",
        "photorealistic, real photo, 3d render, western cartoon, chibi",
    ),
    ("anime", "thick_anime"): (
        "thick paint illustration, impasto oil brushwork, oil painting, "
        "painterly rendering, "
        "layered color depth, rich shadow gradients, clear highlights, soft edge blending",
        "real photo, 3d render, flat color, cel shading, clean lineart, "
        "sticker, bold outline, chibi, flat lighting, overexposed, soft focus",
    ),
    ("anime", "painterly_real"): (
        "semi-realistic painterly portrait, realistic anatomy, natural human skin tones, "
        "soft brushwork, detailed face, lifelike proportions",
        "cel shading, flat color, flat anime coloring, chibi, deformed cartoon eyes, "
        "sticker, bold outline",
    ),
    ("anime", "photo_real"): (
        "photorealistic, raw photo, realistic skin texture, skin pores, natural lighting, "
        "35mm photograph, shallow depth of field",
        "anime, illustration, painting, cel shading, cartoon, 3d render, drawing",
    ),
    ("real", "flat_anime"): (
        "anime style illustration, 2d, flat colors, cel shading, clean lineart",
        "photorealistic, photo, skin pores, 3d render, oil painting",
    ),
    ("real", "semi_anime"): (
        "anime-influenced illustration, stylized face, soft painterly rendering, clean shapes",
        "raw photo, skin pores, 3d render",
    ),
    ("real", "thick_anime"): (
        "thick paint illustration, impasto brushwork, painterly anime-influenced portrait, "
        "layered color depth, rich shadow gradients, clear highlights",
        "photo, skin pores, 3d render, flat color, cel shading, bold outline, "
        "flat lighting, washed out, overexposed",
    ),
    ("real", "painterly_real"): (
        "oil painting portrait, realistic anatomy, natural skin tones, visible brushwork, "
        "classical lighting",
        "anime, cel shading, flat color, chibi",
    ),
    ("real", "photo_real"): (
        "photorealistic, raw photo, realistic skin texture with pores, natural lighting, "
        "35mm photograph, shallow depth of field, high detail",
        "anime, illustration, painting, brushstrokes, cel shading, cartoon, 3d render, drawing",
    ),
}

# 画风 LoRA 关键词：挂着它们时，LoRA 的画风倾向会压过档位词，需要明确提示而不是假装生效。
_STYLE_LORA_HINTS = ("油画", "厚涂", "水彩", "画风", "painterly", "oil", "watercolor", "style")


def _style_dialect(family: str = "", ckpt: str = "") -> str:
    """anime=二次元标签方言；real=写实摄影/自然语言方言。

    面板 family 只到 sdxl 一档，而 SDXL 里既有 Illustrious/NoobAI 动漫模型，
    也可能有 RealVisXL 写实模型，所以还要看 checkpoint 文件名。
    """
    name = str(ckpt or "").lower()
    if family in ("anima", "moss"):
        return "anime"
    if any(h in name for h in _ANIME_CKPT_HINTS):
        return "anime"
    if any(h in name for h in _REAL_CKPT_HINTS):
        return "real"
    # 本地现存 SDXL/SD1.5 基本都是动漫系；认不出来时按动漫方言更稳。
    return "anime"


def _render_cap(family: str, dialect: str, ckpt: str = "") -> str:
    """该底模能撑到的最高档位；超过就如实降级，而不是硬塞照片词出塑料假人。"""
    if dialect == "real" and not _is_sd15(ckpt):
        return "photo_real"
    # Anima/MOSS/Illustrious/NoobAI/SD1.5 动漫底子的写实天花板约为“厚涂真人”。
    return "painterly_real"


def _is_style_lora(name: str) -> bool:
    n = str(name or "").lower()
    if _is_nai5_lora(n):
        return True
    return any(h in n for h in _STYLE_LORA_HINTS)


def _strip_paint_medium(text: str) -> str:
    """剥掉油画/厚涂/画布等材质短语（用于平涂/照片档位与莫奈类需求打架时）。"""
    p = str(text or "")
    if not p:
        return p
    p = _PAINT_TEXTURE_RE.sub(" ", p)
    p = p.replace("，", ",")
    p = re.sub(r"[ \t]+", " ", p)
    p = re.sub(r"\s*,\s*", ", ", p)
    p = re.sub(r"(?:,\s*){2,}", ", ", p)
    return p.strip(" ,.")


def _level_word_override(panel: dict, kind: str, level: str):
    """面板里用户自改的档位词（）。

    结构：panel["level_words"] = {"render": {档位: {"pos": "...", "neg": "..."}}, "face": {...}}
    按档位名匹配，不绑方言：用户改的是"这个档位要用的词"，换底模沿用。
    返回 (pos, neg, used)；没改过返回 (None, None, False)。
    """
    if not isinstance(panel, dict):
        return None, None, False
    table = panel.get("level_words") or panel.get("levelWords")
    if not isinstance(table, dict):
        return None, None, False
    group = table.get(kind)
    if not isinstance(group, dict):
        return None, None, False
    hit = group.get(level)
    if not isinstance(hit, dict):
        return None, None, False
    pos = hit.get("pos")
    neg = hit.get("neg")
    used = False
    pos = pos.strip() if isinstance(pos, str) and pos.strip() else None
    if isinstance(neg, str):
        neg = neg.strip()
    else:
        neg = None
    if pos is not None or neg is not None:
        used = True
    return pos, neg, used


def _render_level_plan(panel: dict, family: str, ckpt: str = "", lora_names=None,
                       prompt: str = "") -> dict:
    """把面板 render_level 翻译成一次出图要用的正/负词和说明。

    返回 {level, pos, neg, prompt, medium_boost, notes}：
      · 自动/非法档位：pos/neg 为空，medium_boost=True，完全保持旧行为；
      · 超过底模上限：降级并写 note；
      · 平涂/照片档：关闭油画材质补词，并剥掉已存在的冲突材质词；
      · 挂了画风 LoRA：提示 LoRA 倾向强于档位。
    """
    empty = {
        "level": "", "pos": "", "neg": "", "prompt": str(prompt or ""),
        "medium_boost": True, "strip_medium": False, "notes": [],
    }
    if not isinstance(panel, dict):
        return empty
    level = str(
        panel.get("render_level") or panel.get("renderLevel") or ""
    ).strip().lower()
    if not level or level in ("auto", "none", "default", "自动") or level not in RENDER_LEVELS:
        return empty

    notes = []
    dialect = _style_dialect(family, ckpt)
    cap = _render_cap(family, dialect, ckpt)
    effective = level
    if _LEVEL_INDEX[level] > _LEVEL_INDEX[cap]:
        notes.append(
            f"当前底模的写实上限约为「{RENDER_LEVEL_LABELS[cap]}」，"
            f"输入栏的「{RENDER_LEVEL_LABELS[level]}」已降级执行；"
            "要稳定出照片真人需换 RealVisXL/Juggernaut 等写实 SDXL 底模"
        )
        effective = cap

    pos, neg = _RENDER_WORDS[(dialect, effective)]
    _pos, _neg, _used = _level_word_override(panel, "render", effective)
    if _pos is not None:
        pos = _pos
    if _neg is not None:
        neg = _neg
    notes.append(
        f"渲染档位：{RENDER_LEVEL_LABELS[effective]}"
        + ("（动漫标签方言）" if dialect == "anime" else "（写实自然语言方言）")
        + ("·面板自定义词" if _used else "")
    )

    cleaned = str(prompt or "")
    strip_medium = effective in ("flat_anime", "photo_real")
    if strip_medium:
        before = cleaned
        cleaned = _strip_paint_medium(cleaned)
        if cleaned != before:
            if effective == "flat_anime":
                notes.append("平涂档位与油画厚涂笔触冲突，已移除油画质感/笔触/画布颗粒等材质词")
            else:
                notes.append("照片档位与绘画笔触冲突，已移除油画/厚涂等绘画材质词")

    style_loras = [
        os.path.splitext(os.path.basename(str(n)))[0]
        for n in (lora_names or []) if _is_style_lora(n)
    ]
    if style_loras and effective in ("flat_anime", "photo_real"):
        notes.append(
            "当前挂着画风 LoRA「" + "、".join(style_loras[:2]) + "」，它的画风倾向强于档位词，"
            f"「{RENDER_LEVEL_LABELS[effective]}」只能在其基础上微调；"
            "想明显换质感请在 LoRA 面板选「本次不用 LoRA」"
        )

    return {
        "level": effective,
        "pos": pos,
        "neg": neg,
        "prompt": cleaned,
        "medium_boost": not strip_medium,
        "strip_medium": strip_medium,
        "notes": notes,
    }


# ---------------------------------------------------------------- 五官写实度
# 与“渲染档位”正交：渲染档位管上色/笔触（平涂、半厚涂、厚涂），这里管脸的结构
# （鼻翼有没有、鼻子是否简化成尖角、眼睛占脸比例）。验证同一档“半厚涂动漫”
# 会随机出两种脸，根因就是这两个维度被混在一个档位里。
FACE_LEVELS = ("moe", "light", "semi", "real")
FACE_LEVEL_LABELS = {
    "auto": "自动",
    "moe": "萌系简化",
    "light": "轻微写实",
    "semi": "半写实",
    "real": "写实真人",
}
_FACE_INDEX = {k: i for i, k in enumerate(FACE_LEVELS)}

_FACE_WORDS = {
    ("anime", "moe"): (
        "minimal nose, tiny pointed nose tip, no visible nostrils, simplified facial features, "
        "large expressive eyes, smooth featureless cheeks",
        "defined nose wings, visible nostrils, realistic nasal anatomy, detailed nose bridge, "
        "mature facial proportions, aged face, wrinkles",
    ),
    ("anime", "light"): (
        "small defined nose wings, soft nostril shadow, rounded nose tip, subtle nose bridge, "
        "anime eyes with soft shading, soft form-defining shadow on cheeks, "
        "soft facial shadow defining facial volume",
        "minimal nose, tiny pointed nose tip, nostril-less nose, flat featureless face, big lips",
    ),
    ("anime", "semi"): (
        "realistic nose with visible wings and nostril shadow, natural facial proportions, "
        "defined lips, detailed eyelids, soft realistic skin shading",
        "simplified nose, exaggerated anime eyes, flat facial features, tiny pointed nose",
    ),
    ("anime", "real"): (
        "photorealistic facial anatomy, defined nostrils, natural skin texture with pores, "
        "realistic eye sockets, mature facial structure",
        "anime facial features, simplified nose, oversized eyes, cel shading, flat facial features",
    ),
    ("real", "moe"): (
        "anime-style simplified face, minimal nose, no visible nostrils, large stylized eyes",
        "realistic nose wings, visible nostrils, skin pores, photo, mature face",
    ),
    ("real", "light"): (
        "small nose with soft nostril shadow, stylized but anatomically plausible face, "
        "moderate anime eyes",
        "flat featureless face, nostril-less nose, tiny pointed nose",
    ),
    ("real", "semi"): (
        "realistic nose anatomy with defined wings and nostril shadow, natural facial proportions, "
        "detailed lips and eyelids",
        "simplified nose, exaggerated anime eyes, flat facial features",
    ),
    ("real", "real"): (
        "photorealistic facial anatomy, defined nostrils, natural skin pores, realistic eye sockets, "
        "mature facial structure",
        "anime facial features, simplified nose, oversized eyes, cel shading",
    ),
}

# 渲染档位里其实属于“面部结构”的词。五官档一旦明确，这些要让位，否则两边互相拉扯
# （验证：半厚涂档自带的 stylized facial features / detailed anime eyes 会把脸强行
# 拉回萌系，鼻翼消失，鼻尖收成小三角）。
_RENDER_FACE_TOKENS = (
    "stylized facial features",
    "detailed anime eyes",
    "detailed face",
    "lifelike proportions",
    "natural human skin tones",
    "soft realistic skin shading",
)


def _strip_tokens(text: str, tokens) -> str:
    """按短语整段剥除（逗号分隔的标签串），用于把面部词主权让给五官档。"""
    p = str(text or "")
    if not p:
        return p
    low = p.lower()
    for tok in tokens or ():
        if tok.lower() in low:
            p = re.sub(re.escape(tok), " ", p, flags=re.I)
            low = p.lower()
    p = re.sub(r"\s*,\s*", ", ", p)
    p = re.sub(r"(?:,\s*){2,}", ", ", p)
    p = re.sub(r"[ \t]+", " ", p)
    return p.strip(" ,.")


def _face_cap(family: str, dialect: str, ckpt: str = "") -> str:
    """该底模能撑到的最高五官写实档。动漫底子封顶在半写实（硬要真人鼻只会假）。"""
    if dialect == "real" and not _is_sd15(ckpt):
        return "real"
    return "semi"


def _face_level_plan(panel: dict, family: str, ckpt: str = "", lora_names=None) -> dict:
    """把面板 face_level 翻译成正/负词与说明；未设置时返回空计划（不影响旧行为）。"""
    empty = {"level": "", "pos": "", "neg": "", "notes": [], "strip_render_face": False}
    if not isinstance(panel, dict):
        return empty
    level = str(panel.get("face_level") or panel.get("faceLevel") or "").strip().lower()
    if not level or level in ("auto", "none", "default", "自动") or level not in FACE_LEVELS:
        # 按用户口径（）：厚涂动漫只负责笔触，脸保持平面动漫感；
        # 不再自动注入半写实体积词，想要立体请显式选「半写实」。
        return empty

    notes = []
    dialect = _style_dialect(family, ckpt)
    cap = _face_cap(family, dialect, ckpt)
    effective = level
    if _FACE_INDEX[level] > _FACE_INDEX[cap]:
        notes.append(
            f"当前底模的五官写实上限约为「{FACE_LEVEL_LABELS[cap]}」，"
            f"输入栏的「{FACE_LEVEL_LABELS[level]}」已降级执行；"
            "真的要写实鼻孔/毛孔需换 RealVisXL 等写实 SDXL 底模"
        )
        effective = cap

    pos, neg = _FACE_WORDS[(dialect, effective)]
    _pos, _neg, _used = _level_word_override(panel, "face", effective)
    if _pos is not None:
        pos = _pos
    if _neg is not None:
        neg = _neg
    notes.append(
        f"五官写实度：{FACE_LEVEL_LABELS[effective]}"
        + ("（动漫原理）" if dialect == "anime" else "（写实原理）")
        + ("·面板自定义词" if _used else "")
    )

    #   回退：厚涂动漫 + 轻微写实不再追加面部体积词。
    # 用户明确要 gen_00124 那种"厚笔触 + 平面动漫脸"，补体积反而破坏效果。
    # 需要立体时由用户显式把五官档切「半写实」。

    style_loras = [
        os.path.splitext(os.path.basename(str(n)))[0]
        for n in (lora_names or []) if _is_style_lora(n)
    ]
    if style_loras:
        notes.append(
            "当前挂着画风 LoRA「" + "、".join(style_loras[:2]) + "」，它的五官画法会盖过五官档，"
            "档位只能微调；想完全按档位走请选「本次不用 LoRA」"
        )

    return {
        "level": effective,
        "pos": pos,
        "neg": neg,
        "notes": notes,
        "strip_render_face": True,
    }


def _merge_extra_neg(*parts) -> str:
    """把多段附加负面词合并，去重保序。"""
    seen, out = set(), []
    for raw in parts:
        for item in str(raw or "").split(","):
            t = " ".join(item.strip().split())
            if t and t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
    return ", ".join(out)


# ── 人物模式（Anima / MOSS 专用）───────────────────────────────────────────
# 研究结论（out/character_mode/）：C0/00027 那种人物不是靠"堆解剖词"来的，恰恰相反——
# 它是**不注入任何面部锚点**、并且人物在画面里占得住的结果。
#   · 只给场景词不给人物存在感 → 人被森林吃掉（A0）
#   · 加 semi-realistic face / natural facial proportions 这类解剖词 → 直接推到照片级真人（A1/A2/A4）
#   · 补人物占比 + 反面压掉动漫脸 → 稳定回到 C0 那种半写实油画人物（A3）
# 所以这个档位做三件事：补人物占比、压掉动漫脸、提醒开 2×（脸的结构主要靠二次精修）。
CHARACTER_MODES = ("stable",)
CHARACTER_LABELS = {"auto": "自动", "stable": "稳定人物"}
_CHAR_FAMILIES = ("anima", "moss")

_CHAR_PRESENCE = "cowboy shot, character focus, face visible"
_CHAR_ANTI_ANIME = (
    "anime face, big anime eyes, simplified nose, flat facial features, chibi, mascot"
)
# 验证（out/character_mode/ 第五、六、七轮）：Anima 只要景别拉到 upper body 及更近，
# 脸就默认长成照片级真人；把「照片感」写进负面、把「画布质感」写进正面，脸才回到油画。
# 这两组词是人物模式真正的"真人程度"开关，而不是靠堆解剖词。
_CHAR_ANTI_PHOTO = (
    "photograph, photorealistic, dslr photo, skin pores, hyperrealistic, 3d render"
)
_CHAR_PAINT_SOFT = "painterly rendering, soft paint texture"
# 景别：越近越真人。cowboy/upper 是"人物当主角"的区间，half body 最接近 00027 的比例。
_CHAR_FRAMING_RE = re.compile(
    r"full body|half body|upper body|cowboy shot|close-?up|portrait|bust|全身|半身|特写",
    re.I,
)
# Anima 的文本编码器对「人数标签」极敏感：提示词里没有 1girl/1boy/solo 时，
# 它会把"年轻女人站在森林里"当成风景描述，人直接被场景吃掉（验证面板首跑就是）。
_CHAR_PERSON_RE = re.compile(
    r"\b1girl\b|\b1boy\b|\bsolo\b|\bcouple\b|\b\d+\s*(girl|boy|woman|man|people|person)s?\b",
    re.I,
)
_CHAR_GENDER_RE = re.compile(r"\b(girl|boy|woman|man|lady|guy|person|people)\b", re.I)


def _character_plan(panel: dict, family: str, ckpt: str = "", lora_names=None,
                    prompt: str = "", face_level: str = "", hires_scale=1,
                    render_level: str = "") -> dict:
    """把面板 character_mode 翻译成人物模式的词与说明；未开启时返回空计划。"""
    empty = {"mode": "", "pos": "", "neg": "", "notes": []}
    if not isinstance(panel, dict):
        return empty
    mode = str(panel.get("character_mode") or panel.get("characterMode") or "").strip().lower()
    if not mode or mode in ("auto", "none", "off", "自动") or mode not in CHARACTER_MODES:
        return empty

    notes = []
    parts = []
    text = str(prompt or "")
    if not _CHAR_PERSON_RE.search(text):
        # 没有人数标签时先补一个人物实例，否则人会被场景淹没。
        parts.append("1girl" if not _CHAR_GENDER_RE.search(text) or re.search(r"girl|woman|lady", text, re.I) else "1boy")
    elif not re.search(r"\bsolo\b", text, re.I):
        parts.append("solo")
    if not _CHAR_FRAMING_RE.search(text):
        # 提示词里没写景别时才补，避免跟用户写的"全身/特写"打架。
        parts.append(_CHAR_PRESENCE)
    rl = str(render_level or "").strip().lower()
    if rl in ("auto", "", "semi_anime", "painterly_real"):
        # 厚涂/未指定：补一点画布质感，让近距离的脸别滑成照片。平涂档不加。
        parts.append(_CHAR_PAINT_SOFT)
    pos = ", ".join(parts)

    neg = ""
    negs = []
    if face_level and face_level != "auto":
        notes.append(
            "人物模式：你同时选了五官写实度「" + FACE_LEVEL_LABELS.get(face_level, face_level)
            + "」，压动漫脸的负面词没有叠加，以五官档为准"
        )
    else:
        negs.append(_CHAR_ANTI_ANIME)
    if rl == "photo_real":
        notes.append("人物模式：渲染档位是「照片真人」，所以没有压照片感（这时候就是要真人）")
    else:
        # 景别拉近时 Anima 会自己往真人照片上跑，这条是"C0 还不是照片"的关键。
        negs.append(_CHAR_ANTI_PHOTO)
    neg = ", ".join(negs)

    if family not in _CHAR_FAMILIES:
        notes.append(
            "人物模式是按 Anima/MOSS 调的（靠「不注入面部锚点 + 压动漫脸 + 人物占比」生效），"
            "当前底模不是 DiT，效果会打折"
        )
    else:
        notes.append(
            "人物模式：稳定人物（Anima 专用调校）——已补人数/景别，正面加画布质感、负面压动漫脸与照片感"
        )

    # 旧版这里会在没开潜空间放大时劝用户开 2× 二次精修；验证潜空间放大在
    # Anima 高分辨率下容易出纺织纹，且默认放大已改为像素超分，这条引导删除。
    return {"mode": "stable", "pos": pos, "neg": neg, "notes": notes}


def _dedup_csv_items(text: str) -> str:
    """按逗号做词项去重，保留首次出现。

    recall_last 会把原图的完整正向词（已含质量词、档位词、面部词）
    原样交给模型，模型再原样传给 draw，draw 又按档位在前面补一遍 ——
    验证 gen_00244_ 的前缀重复了 427 字符，等于给同一批风格词加权两次，
    画面更油腻、细节更糊。这里按词项去重，重复的只留一份。
    """
    out, seen = [], set()
    for raw in str(text or "").split(","):
        item = raw.strip().rstrip(",.")
        if not item:
            continue
        key = _fold_tag_sep(item)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return ", ".join(out)


# 模型偶尔会按 XML 风格吐参数（Qwen 训练数据里很常见），
# 残渣会串进 negative_prompt，把基础质量负向词顶掉。
_XML_PARAM_RE = re.compile(r"</?parameter[^>]*>", re.I)
_XML_LOOSE_RE = re.compile(r"<[^>\n]{1,60}>")
_BARE_PARAM_LINE_RE = re.compile(r"(?m)^\s*[a-z][a-z0-9_]{2,30}\s*$")


def _clean_neg_text(text: str) -> str:
    """清掉负向词里的 XML 参数残渣与孤立参数名行。"""
    t = str(text or "")
    if not t.strip():
        return ""
    t = _XML_PARAM_RE.sub(" ", t)
    t = _XML_LOOSE_RE.sub(" ", t)
    t = _BARE_PARAM_LINE_RE.sub(" ", t)
    # save_prefix 的值（如 nylia/gen）被挤进负向词时一并去掉，它不是有效负向词。
    t = re.sub(r"(?m)^\s*[\w\-.]+/gen\b", " ", t)
    return re.sub(r"\s+", " ", t).strip(" ,")


def _dit_prompt(family: str, prompt: str, loras: list, quality_tags: str = "",
                style_tags: str = "", medium_boost: bool = True,
                panel: dict = None) -> str:
    p = " ".join(_strip_image_count_terms(str(prompt or "")).split())
    names = [n for n, _ in (loras or [])]
    nai_names = [n for n in names if _is_nai5_lora(n)]
    is_nai = bool(nai_names)

    if not is_nai:
        # 没挂 nai5 厚涂 LoRA 时，这些触发词/辅助词对模型没有任何作用，
        # 只会把画风往油画上拽（面板选了「不用 LoRA」时尤其不能留）。
        p = _strip_nai5_words(p)

    if medium_boost:
        p = _style_medium_boost(p)

    trigger = []
    if is_nai and "painterly cine" not in p.lower():
        trigger.append("@painterly cine")
    # 面板里选中的触发词（作者的默认词或自选词）也补进来，否则挂上 LoRA 也不出效果。
    for _w in _panel_trigger_words(loras, panel, p):
        if _w.lower() not in [t.lower() for t in trigger]:
            trigger.append(_w)

    # 作者规则：只使用这一个风格 LoRA 时可把推荐辅助词全部填入；
    # 同时使用多个 LoRA 时只保留触发词，避免辅助词和其它 LoRA/提示词互相污染。
    auxiliary = []
    aux_phrase = (
        "nuanced lighting transitions, balanced visual hierarchy, "
        "moist glossy skin highlight"
    )
    already_aux = any(
        k in p.lower()
        for k in ("nuanced lighting", "balanced visual hierarchy", "moist glossy skin")
    )
    if is_nai and len(names) == 1 and not already_aux:
        auxiliary.append(aux_phrase)

    if family == "anima":
        if str(quality_tags or "").strip():
            head = str(quality_tags).strip()
        elif is_nai:
            # 作者明确提醒质量词会影响这版 LoRA 的画风；未显式给质量词时不自动堆。
            head = ""
        else:
            head = "masterpiece, best quality, safe"
        # 档位词紧跟质量词之后、用户画面词之前，词序越靠前权重越高。
        # 触发词跟质量词重复时（如 masterpiece）只留一份。
        _trig = [t for t in trigger if t.lower() not in str(head or "").lower()]
        parts = [head, style_tags] + _trig + auxiliary + [p]
        return _dedup_csv_items(
            ", ".join(x.strip().rstrip(",.") for x in parts if x.strip())
        )

    # MOSS 更偏自然语言。非 nai5 链路保留轻量光影补词；nai5 按上面的作者规则补全。
    if not is_nai and not quality_tags and not any(
        k in p.lower() for k in ("lighting", "light transition", "光影", "光线")
    ):
        auxiliary.append("nuanced lighting transitions, balanced visual hierarchy")

    _trig2 = [t for t in trigger if t.lower() not in str(quality_tags or "").lower()]
    prefix = ". ".join(x.strip().rstrip(",.") for x in _trig2 + auxiliary if x.strip())
    parts = [x for x in (prefix, style_tags, p) if x and x.strip()]
    return " ".join(
        _dedup_csv_items(x.strip().rstrip(",.")).rstrip(".") + "."
        for x in parts if x.strip()
    )


def _dit_negative(family: str, negative: str = "", extra: str = "",
                  loras: list = None, panel: dict = None) -> str:
    if family == "anima":
        base = "worst quality, low quality, score_1, score_2, score_3, blurry, jpeg artifacts"
    else:
        base = "nsfw, worst quality, bad anatomy, bad hands, watermark, jpeg artifact, blurry"
    # 模型给的负向词只做“追加”，不再整体顶掉基础质量词。
    # 之前一旦模型传了（可能被 XML 残渣污染、被截断的）文本，worst quality /
    # low quality / score_1..3 就整段丢失，那批图天然更糊。
    given = _clean_neg_text(negative)
    if given:
        base = _dedup_csv_items(base + ", " + given)
    extra = str(extra or "").strip().strip(",")
    if extra:
        base = base.rstrip(",") + ", " + extra
    return _append_panel_negative(base, loras or [], panel)


def _align(v: int, m: int = 16) -> int:
    v = max(256, int(v))
    return max(m, (v // m) * m)


# Anima / MOSS 走 Qwen-Image 系底模，训练分辨率约 1~1.5MP。验证（同种子同提示词）：
# 3.5MP、4.1MP、4.8MP 的二段采样都干净，6.3MP（1024x1536 放 2×）整片糊成纺织纹，
# 换 bislerp、把 denoise 抬到 0.6 都救不回来 —— 纯粹是分辨率超出模型能收敛的范围。
# 所以 DiT 链路设像素上限，并按 0.25 倍阶梯向下取整，避免出 1.51× 这种怪值。
_DIT_MAX_PIXELS = 4_500_000


def _clamp_dit_hires(width, height, scale):
    """把 DiT 的潜空间放大倍率压到像素预算内，返回 (有效倍率, 是否被压)。"""
    try:
        w = max(64, int(width))
        h = max(64, int(height))
        s = float(scale)
    except (TypeError, ValueError):
        return 1.0, False
    if s <= 1.001:
        return s if s > 0 else 1.0, False
    base = w * h
    if base * s * s <= _DIT_MAX_PIXELS:
        return s, False
    allowed = max(1.0, int((_DIT_MAX_PIXELS / base) ** 0.5 * 4) / 4)
    allowed = min(allowed, s)
    return round(allowed, 2), allowed < s - 0.001


def _dit_upscale_model_name(info=None) -> str:
    """像素超分用哪个模型：优先 4x-UltraSharp，其次目录里任意一个。"""
    try:
        info = info if info is not None else _object_info()
        models = _enum(info, "UpscaleModelLoader", "model_name")
    except Exception:
        models = []
    return _pick("ultrasharp", models) or (models[0] if models else "")


def _usdu_available(info=None) -> bool:
    """分块细化要用 UltimateSDUpscale 的 NoUpscale 变体，缺节点就别走这条路。"""
    try:
        info = info if info is not None else _object_info()
        return "UltimateSDUpscaleNoUpscale" in info or "UltimateSDUpscale" in info
    except Exception:
        return False


def _pixel_finish_skip(text: str) -> bool:
    """用户明确说只要潜空间放大、不要像素超分时，尊重他，不做补齐。"""
    t = str(text or "").lower()
    for k in ("不要超分", "别超分", "不用超分", "只要潜空间", "只要潜空", "别做像素放大", "不要像素放大", "不用esrgan"):
        if k in t:
            return True
    return False


def _build_dit(
    stack: dict,
    prompt: str,
    negative: str,
    loras: list,
    width: int,
    height: int,
    steps: int,
    cfg: float,
    sampler: str,
    scheduler: str,
    seed: int,
    batch: int,
    prefix: str,
    lottery_denoise: float = 0.0,
    hires_scale: float = 1.0,
    hires_denoise: float = 0.45,
    hires_steps: int = 0,
    hires_method: str = "bislerp",
    pixel_target=None,
    refine_denoise: float = 0.0,
    refine_blend: float = 0.4,
    refine_steps: int = 0,
    refine_cfg: float = 0.0,
    tiled: bool = False,
    skip_pixel_upscale: bool = False,
) -> dict:
    """MOSS / Anima 通用的 UNETLoader + 独立 CLIP/VAE + DiT 采样链。

    pixel_target=(宽, 高) 时，解码后再补齐到目标尺寸：默认用像素超分模型 + lanczos；
    skip_pixel_upscale=True（）则跳像素超分，直接 lanczos 放大，给分块细化保笔触用。

    refine_denoise>0.01 时（面板「细化放大」档），在放大后的像素上再走一次
    VAE 重采样补细节，最后用 ImageBlend 把结果与原超分图按 refine_blend 融合，
    保住厚涂笔触（blend 越小原笔触保留越多）。

    tiled=True（）：同一档改用 UltimateSDUpscale 分块重采样——把大图切成
    tile 逐块补细节，噪声只在小块内重新解释，拼缝用 half tile 二次采样修掉。
    这是"放大后内容变了"的正解：全图 img2img 会让整张图重新收敛一遍，分块只动局部。
    """
    g = _Graph()
    _info = _object_info()
    nodes = set(_info.keys())
    required_nodes = ["UNETLoader", "CLIPLoader", "VAELoader", "CLIPTextEncode", "KSampler", "VAEDecode", "SaveImage"]
    if int(batch) > 1 and float(lottery_denoise or 0.0) > 0.01:
        required_nodes.append("RepeatLatentBatch")
    if float(hires_scale or 1.0) > 1.001:
        required_nodes.append("LatentUpscaleBy")
    for cls in required_nodes:
        if cls not in nodes:
            raise RuntimeError(f"当前 ComfyUI 缺少核心节点 {cls}，请先更新/重启 ComfyUI。")
    if loras and "LoraLoaderModelOnly" not in nodes:
        raise RuntimeError("当前 ComfyUI 缺少 LoraLoaderModelOnly，无法给 MOSS/Anima 挂 LoRA，请更新 ComfyUI。")

    model = g.add("UNETLoader", {"unet_name": stack["dit"], "weight_dtype": "default"})
    model_ref = [model, 0]

    for name, weight in loras:
        lid = g.add(
            "LoraLoaderModelOnly",
            {"model": model_ref, "lora_name": name, "strength_model": float(weight)},
        )
        model_ref = [lid, 0]

    if stack.get("family") == "anima":
        if "ModelSamplingAuraFlow" not in nodes:
            raise RuntimeError("当前 ComfyUI 缺少 ModelSamplingAuraFlow，不能按 Anima 的 shift=3 采样。")
        ms = g.add("ModelSamplingAuraFlow", {"model": model_ref, "shift": float(stack.get("shift") or 3.0)})
        model_ref = [ms, 0]

    clip = g.add(
        "CLIPLoader",
        {"clip_name": stack["text_encoder"], "type": stack["clip_type"], "device": "default"},
    )
    vae = g.add("VAELoader", {"vae_name": stack["vae"]})
    pos = g.add("CLIPTextEncode", {"clip": [clip, 0], "text": prompt})
    neg = g.add("CLIPTextEncode", {"clip": [clip, 0], "text": negative})

    w, h = _align(width), _align(height)
    if stack.get("latent_kind") == "flux2":
        latent_cls = "EmptyFlux2LatentImage"
        if latent_cls not in nodes:
            raise RuntimeError("当前 ComfyUI 缺少 EmptyFlux2LatentImage；MOSS 需要新版 ComfyUI，请更新后重启。")
    else:
        latent_cls = "EmptyLatentImage"
    lottery = int(batch) > 1 and float(lottery_denoise or 0.0) > 0.01
    lat = g.add(latent_cls, {"width": w, "height": h, "batch_size": 1 if lottery else max(1, int(batch))})

    ks = g.add(
        "KSampler",
        {
            "model": model_ref,
            "seed": int(seed),
            "steps": int(steps),
            "cfg": float(cfg),
            "sampler_name": sampler,
            "scheduler": scheduler,
            "positive": [pos, 0],
            "negative": [neg, 0],
            "latent_image": [lat, 0],
            "denoise": 1.0,
        },
    )
    latent_out = [ks, 0]
    if lottery:
        rep = g.add("RepeatLatentBatch", {"samples": latent_out, "amount": int(batch)})
        ks_lottery = g.add(
            "KSampler",
            {
                "model": model_ref,
                "seed": int(seed),
                "steps": int(steps),
                "cfg": float(cfg),
                "sampler_name": sampler,
                "scheduler": scheduler,
                "positive": [pos, 0],
                "negative": [neg, 0],
                "latent_image": [rep, 0],
                "denoise": float(lottery_denoise),
            },
        )
        latent_out = [ks_lottery, 0]

    hires_scale = _clamp_dit_hires(width, height, hires_scale)[0]
    if float(hires_scale or 1.0) > 1.001:
        hires_method = str(hires_method or "").strip()
        if hires_method not in ("nearest-exact", "bilinear", "area", "bicubic", "bislerp"):
            hires_method = "bislerp"
        up = g.add(
            "LatentUpscaleBy",
            {
                "samples": latent_out,
                "upscale_method": hires_method,
                "scale_by": float(hires_scale),
            },
        )
        hires_sampler = g.add(
            "KSampler",
            {
                "model": model_ref,
                "seed": int(seed),
                "steps": int(hires_steps) if int(hires_steps or 0) > 0 else int(steps),
                "cfg": float(cfg),
                "sampler_name": sampler,
                "scheduler": scheduler,
                "positive": [pos, 0],
                "negative": [neg, 0],
                "latent_image": [up, 0],
                "denoise": float(hires_denoise),
            },
        )
        latent_out = [hires_sampler, 0]

    dec = g.add("VAEDecode", {"samples": latent_out, "vae": [vae, 0]})
    out_ref = [dec, 0]
    _upm_ref = None
    if pixel_target and len(pixel_target) == 2:
        try:
            pw, ph = max(64, int(pixel_target[0])), max(64, int(pixel_target[1]))
        except (TypeError, ValueError):
            pw, ph = 0, 0
        if pw and ph:
            # 分块细化档跳过像素超分，直接 lanczos 放大，避免超分模型磨平笔触。
            up_name = "" if skip_pixel_upscale else _dit_upscale_model_name(_info)
            if up_name and "UpscaleModelLoader" in nodes and "ImageUpscaleWithModel" in nodes:
                um = g.add("UpscaleModelLoader", {"model_name": up_name})
                pu = g.add("ImageUpscaleWithModel", {"upscale_model": [um, 0], "image": out_ref})
                out_ref = [pu, 0]
                _upm_ref = [um, 0]
            if "ImageScale" in nodes:
                sc = g.add(
                    "ImageScale",
                    {
                        "image": out_ref,
                        "upscale_method": "lanczos",
                        "width": pw,
                        "height": ph,
                        "crop": "disabled",
                    },
                )
                out_ref = [sc, 0]
    # 分块细化（UltimateSDUpscaleNoUpscale）——像素已经补齐到目标尺寸，这里只做
    # 分块低幅度重采样：每块 1024、边缘留 64 的上下文、拼缝用半块二次采样修。
    # 与全图 VAEEncode+KSampler 相比，大图不会被整体重新解释一次，内容漂移小得多。
    # 用 NoUpscale 变体而不是 UltimateSDUpscale：后者会先用超分模型把整张图再放大 4×
    # 再缩回原尺寸，白烧一次几十倍显存和几秒时间，对"同尺寸分块细化"没有意义。
    if tiled and float(refine_denoise or 0.0) > 0.01:
        if "UltimateSDUpscaleNoUpscale" not in nodes:
            raise RuntimeError(
                "当前 ComfyUI 没有 UltimateSDUpscaleNoUpscale 节点（ComfyUI_UltimateSDUpscale 未加载），"
                "做不了分块细化。"
            )
        tw_tile, th_tile = 1024, 1024
        if float(pw or 0) and float(ph or 0):
            tw_tile = max(512, min(1024, int(pw)))
            th_tile = max(512, min(1024, int(ph)))
        # 分块重采样的面积上限：块数随面积涨，一块一块采样，14MP 要跑二十多块、
        # 单次提交会超时。超过就先在 6.5MP 上分块细化，最后 lanczos 补到目标尺寸。
        _usdu_ref = out_ref
        _usdu_w, _usdu_h = int(pw or 0), int(ph or 0)
        _USDU_CAP = 6_500_000
        if _usdu_w and _usdu_h and _usdu_w * _usdu_h > _USDU_CAP:
            _k = (_USDU_CAP / float(_usdu_w * _usdu_h)) ** 0.5
            _usdu_w = max(64, int(_usdu_w * _k) // 8 * 8)
            _usdu_h = max(64, int(_usdu_h * _k) // 8 * 8)
            if "ImageScale" in nodes:
                _pre = g.add(
                    "ImageScale",
                    {
                        "image": out_ref,
                        "upscale_method": "lanczos",
                        "width": _usdu_w,
                        "height": _usdu_h,
                        "crop": "disabled",
                    },
                )
                _usdu_ref = [_pre, 0]
        # 分块采样只认 USDU 自己的 sampler/scheduler 白名单，DiT 常用的 er_sde 等不在里面，
        # 不在名单就退回最稳的 euler + karras，否则整份工作流会被 ComfyUI 直接判非法。
        _u_samplers = _enum(_info, "UltimateSDUpscaleNoUpscale", "sampler_name")
        _u_scheds = _enum(_info, "UltimateSDUpscaleNoUpscale", "scheduler")
        _t_sampler = sampler if (not _u_samplers or sampler in _u_samplers) else (
            "euler" if "euler" in _u_samplers else _u_samplers[0]
        )
        _t_sched = scheduler if (not _u_scheds or scheduler in _u_scheds) else (
            "karras" if "karras" in _u_scheds else _u_scheds[0]
        )
        # 分块采样的步数：denoise 已经把 sigma 区间截短了，再按原步数跑一遍纯浪费。
        # 按 denoise × 步数 × 2.2 折算，夹在 8~20 步，验证比照搬 30 步快一倍多且看不出差别。
        if int(refine_steps or 0) > 0:
            _refine_n = int(refine_steps)
        else:
            _refine_n = max(8, min(20, int(round(float(steps) * float(refine_denoise) * 2.2))))
        usdu = g.add(
            "UltimateSDUpscaleNoUpscale",
            {
                "upscaled_image": _usdu_ref,
                "model": model_ref,
                "positive": [pos, 0],
                "negative": [neg, 0],
                "vae": [vae, 0],
                "seed": int(seed) + 1,
                "steps": _refine_n,
                "cfg": float(refine_cfg) if float(refine_cfg or 0.0) > 0.0 else max(1.0, min(30.0, float(cfg))),
                "sampler_name": _t_sampler,
                "scheduler": _t_sched,
                "denoise": float(refine_denoise),
                "mode_type": "Linear",
                "tile_width": int(tw_tile),
                "tile_height": int(th_tile),
                "mask_blur": 16,
                "tile_padding": 64,
                "seam_fix_mode": "Half Tile",
                "seam_fix_denoise": 0.35,
                "seam_fix_width": 64,
                "seam_fix_mask_blur": 12,
                "seam_fix_padding": 32,
                "force_uniform_tiles": True,
                "tiled_decode": True,
            },
        )
        out_ref = [usdu, 0]
        # 细化是在 6.5MP 上做的，最后补回面板要的最终尺寸。
        if _usdu_w and _usdu_h and (_usdu_w, _usdu_h) != (int(pw or 0), int(ph or 0)) and "ImageScale" in nodes:
            _post = g.add(
                "ImageScale",
                {
                    "image": out_ref,
                    "upscale_method": "lanczos",
                    "width": int(pw),
                    "height": int(ph),
                    "crop": "disabled",
                },
            )
            out_ref = [_post, 0]
    # e：面板「像素超分 + 细化」档——在超分完的像素上补一次低幅度重采样。
    # 必须过 VAE 上下采样，天生会柔化，所以最后按 refine_blend 与原超分图融回去。
    elif float(refine_denoise or 0.0) > 0.01:
        for cls in ("VAEEncode", "ImageBlend"):
            if cls not in nodes:
                raise RuntimeError(f"当前 ComfyUI 缺少 {cls}，做不了像素超分后的细化。")
        _base_ref = out_ref
        enc = g.add("VAEEncode", {"pixels": _base_ref, "vae": [vae, 0]})
        rk = g.add(
            "KSampler",
            {
                "model": model_ref,
                "seed": int(seed) + 1,
                "steps": int(refine_steps) if int(refine_steps or 0) > 0 else max(12, min(30, int(steps))),
                "cfg": float(refine_cfg) if float(refine_cfg or 0.0) > 0.0 else max(1.0, min(30.0, float(cfg))),
                "sampler_name": sampler,
                "scheduler": scheduler,
                "positive": [pos, 0],
                "negative": [neg, 0],
                "latent_image": [enc, 0],
                "denoise": float(refine_denoise),
            },
        )
        rdec = g.add("VAEDecode", {"samples": [rk, 0], "vae": [vae, 0]})
        _blend = max(0.0, min(1.0, float(refine_blend if refine_blend is not None else 0.4)))
        if _blend < 0.999:
            mix = g.add(
                "ImageBlend",
                {
                    "image1": [rdec, 0],
                    "image2": _base_ref,
                    "blend_factor": round(1.0 - _blend, 3),
                    "blend_mode": "normal",
                },
            )
            out_ref = [mix, 0]
        else:
            out_ref = [rdec, 0]
    g.add("SaveImage", {"images": out_ref, "filename_prefix": prefix})
    return g.dump()


# ---------------------------------------------------------------- 图像进出

OUT_ROOT = _pp("comfyui_output")
MASK_ROOT = _pp("masks_dir") or _proj("masks")
PANEL_DB = _pp("webui_db")
IMG_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")

# ================================================================
#   安全策略：模型工具只允许读白名单目录、只允许从 CivitAI 官方域名下载
# ----------------------------------------------------------------
# · 目录白名单来自本地实际运行环境的目录常量（换机器安装时改上面的路径常量即可跟着走），
#   另可在 gallery/data/security_config.json 里用 {"extra_allowed_roots": [...]} 追加。
# · 所有路径先做 realpath 规范化（挡掉 ..、符号链接/目录联接、8.3 短名），再判断是否落在白名单内。
# · 下载只认 civitai.com / civitai.red（含子域名）的 http/https 地址；重定向逐跳手动校验，
#   不交给 httpx 自动跟。
# · 任何越界都会写一行事件到 gallery/data/security_events.jsonl（Open WebUI 页面弹窗读它），
#   并抛出带「⛔ 安全策略已拒绝」字样的错误给模型。
# ================================================================
DOWNLOAD_ALLOWED_DOMAINS = ("civitai.com", "civitai.red")
SECURITY_CONFIG_PATH = os.path.join(LOCK_PROJECT_DIR, "gallery", "data", "security_config.json")
SECURITY_EVENTS_FILE = os.path.join(LOCK_PROJECT_DIR, "gallery", "data", "security_events.jsonl")
_MAX_REMOTE_IMAGE_BYTES = 64 * 1024 * 1024
_MAX_LOCAL_IMAGE_BYTES = 128 * 1024 * 1024
_SECURITY_MAX_HOPS = 6


def _security_config() -> dict:
    try:
        with open(SECURITY_CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _security_allowed_roots() -> list:
    uploads_dir = os.path.join(os.path.dirname(PANEL_DB), "uploads")
    comfy_input = os.path.join(os.path.dirname(OUT_ROOT), "input")
    roots = [
        OUT_ROOT,          # ComfyUI 出图
        comfy_input,       # ComfyUI 输入图
        MASK_ROOT,         # 图库圈选遮罩
        LOCK_REF_DIR,      # 人物锁图参考图
        uploads_dir,       # Open WebUI 对话附件 / 面板图片副本
        _proj("favorites"),  # 收藏夹原图（file 行直接指向这里，不再复制副本）
    ]
    extra = _security_config().get("extra_allowed_roots")
    if isinstance(extra, list):
        roots.extend(str(x) for x in extra if str(x or "").strip())
    return [r for r in roots if r]


def _security_allowed_domains() -> tuple:
    extra = _security_config().get("extra_download_domains")
    domains = list(DOWNLOAD_ALLOWED_DOMAINS)
    if isinstance(extra, list):
        domains.extend(str(x).strip().lower().lstrip(".") for x in extra if str(x or "").strip())
    return tuple(dict.fromkeys(d for d in domains if d))


def _security_real(path: str) -> str:
    try:
        return os.path.normcase(os.path.realpath(os.path.abspath(path)))
    except Exception:
        return os.path.normcase(os.path.abspath(path))


def _security_is_under(path: str, root: str) -> bool:
    try:
        p = _security_real(path)
        r = _security_real(root)
        return os.path.commonpath([p, r]) == r
    except Exception:
        return False


def _security_log_event(kind: str, target: str, message: str) -> None:
    try:
        rec = {
            "id": uuid.uuid4().hex[:12],
            "ts": int(time.time() * 1000),
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "kind": str(kind or "")[:40],
            "target": str(target or "")[:300],
            "message": str(message or "")[:600],
            "source": "model_tool",
        }
        os.makedirs(os.path.dirname(SECURITY_EVENTS_FILE), exist_ok=True)
        if os.path.exists(SECURITY_EVENTS_FILE) and os.path.getsize(SECURITY_EVENTS_FILE) > 256 * 1024:
            try:
                with open(SECURITY_EVENTS_FILE, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.read().splitlines()[-100:]
                with open(SECURITY_EVENTS_FILE, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines) + ("\n" if lines else ""))
            except Exception:
                pass
        with open(SECURITY_EVENTS_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _security_deny(kind: str, target: str, reason: str):
    _security_log_event(kind, target, reason)
    raise ValueError(f"⛔ 安全策略已拒绝（{kind}）：{reason}。目标：{str(target or '')[:200]}")


def _security_check_path(path: str, kind: str = "读取本地文件") -> str:
    """绝对路径必须落在白名单目录内，否则记录并拒绝。返回原始 path。"""
    raw = str(path or "")
    if "\x00" in raw:
        _security_deny(kind, raw, "路径里含非法字符")
    if not any(_security_is_under(raw, root) for root in _security_allowed_roots()):
        _security_deny(kind, raw, "只允许访问出图/输入/遮罩/锁图参考/上传附件这些工作目录，其它文件夹一律不读")
    return raw


def _security_check_url(url: str, kind: str = "网络下载") -> str:
    """下载地址只允许 http/https 且主机属于 civitai.com / civitai.red（含子域名）。"""
    from urllib.parse import urlsplit

    text = str(url or "").strip()
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").rstrip(".").lower()
        port = parts.port
    except Exception:
        _security_deny(kind, text, "地址格式不合法")
        return text
    if parts.scheme.lower() not in ("http", "https"):
        _security_deny(kind, text, "只允许 http/https 下载")
    if parts.username is not None or parts.password is not None:
        _security_deny(kind, text, "地址里不允许带用户名或密码")
    if not host:
        _security_deny(kind, text, "地址缺少域名")
    if port is not None and port not in (80, 443):
        _security_deny(kind, text, f"不允许访问非标准端口 {port}")
    domains = _security_allowed_domains()
    if not any(host == d or host.endswith("." + d) for d in domains):
        _security_deny(kind, text, f"只允许从 civitai.com / civitai.red 下载，域名 {host} 不在白名单内")
    return text


def _security_fetch_remote_image(url: str):
    """按白名单下载图片：逐跳手动校验重定向，限制大小，拦截时记事件并抛错。"""
    current = str(url or "").strip()
    for _hop in range(_SECURITY_MAX_HOPS):
        _security_check_url(current, "网络下载")
        with httpx.Client(timeout=180, follow_redirects=False) as c:
            with c.stream("GET", current) as r:
                if r.status_code in (301, 302, 303, 307, 308):
                    loc = r.headers.get("location") or ""
                    if not loc:
                        raise ValueError(f"HTTP {r.status_code} 没有给出跳转地址")
                    try:
                        current = str(httpx.URL(current).join(loc))
                    except Exception as e:
                        raise ValueError(f"跳转地址解析不了（{e}）")
                    continue
                r.raise_for_status()
                ctype = (r.headers.get("content-type") or "").lower()
                if "html" in ctype or "json" in ctype:
                    raise ValueError("远程地址返回的是网页/文本，不是图片")
                buf = bytearray()
                for chunk in r.iter_bytes():
                    buf.extend(chunk)
                    if len(buf) > _MAX_REMOTE_IMAGE_BYTES:
                        raise ValueError("远程图片超过 64MB 上限，已拒绝下载")
                name = (os.path.basename(current.split("?")[0]) or "remote.png")
                return bytes(buf), name
    _security_deny("网络下载", url, "重定向次数过多，已停止")


def _is_image_name(n) -> bool:
    return str(n).lower().endswith(IMG_EXTS)


def _png_workflow_bytes(raw: bytes) -> dict:
    """从 PNG 字节里读 ComfyUI 内嵌的 workflow JSON（tEXt 里 key=prompt / iTXt 里 prompt）。

    改成吃字节，因为「图就是参数卡」要能直接从附件/上传读，不依赖硬盘路径。
    """
    import io
    import struct
    import zlib

    try:
        buf = io.BytesIO(raw or b"")
        if buf.read(8) != b"\x89PNG\r\n\x1a\n":
            return {}
        while True:
            hdr = buf.read(8)
            if len(hdr) < 8:
                break
            ln, typ = struct.unpack(">I4s", hdr)
            data = buf.read(ln)
            buf.read(4)
            if typ == b"tEXt" and data.startswith(b"prompt\x00"):
                try:
                    return json.loads(data.split(b"\x00", 1)[1].decode("utf-8", "ignore"))
                except Exception:
                    return {}
            if typ == b"zTXt" and data.startswith(b"prompt\x00"):
                try:
                    payload = data.split(b"\x00", 1)[1][1:]
                    return json.loads(zlib.decompress(payload).decode("utf-8", "ignore"))
                except Exception:
                    return {}
            if typ == b"iTXt" and data.startswith(b"prompt\x00"):
                try:
                    _kw, rest = data.split(b"\x00", 1)
                    comp_flag = rest[0:1]
                    body = rest[2:]
                    _lang, rest2 = body.split(b"\x00", 1)
                    _tk, text = rest2.split(b"\x00", 1)
                    if comp_flag == b"\x01":
                        text = zlib.decompress(text)
                    return json.loads(text.decode("utf-8", "ignore"))
                except Exception:
                    return {}
            if typ == b"IEND":
                break
    except Exception:
        pass
    return {}


def _png_workflow(path: str) -> dict:
    """读 ComfyUI 落盘 PNG 里内嵌的 workflow JSON（tEXt 里 key=prompt）。"""
    try:
        with open(path, "rb") as f:
            return _png_workflow_bytes(f.read())
    except Exception:
        return {}


def _wf_source_params(wf: dict) -> dict:
    """把内嵌工作流压成一套可复现参数：底模 / LoRA / 正反词 / 尺寸 / 采样 / 种子。"""
    if not isinstance(wf, dict) or not wf:
        return {}
    out = {
        "checkpoint": "", "loras": "", "prompt": "", "negative": "",
        "width": 0, "height": 0, "steps": 0, "cfg": 0.0,
        "sampler": "", "scheduler": "", "seed": -1, "denoise": 0.0,
    }
    encodes = {}
    loras = []
    ks = {}

    def _num(v, cast=int):
        try:
            return cast(v)
        except Exception:
            return 0 if cast is int else 0.0

    for nid, node in wf.items():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "")
        ins = node.get("inputs") or {}
        if ct == "CLIPTextEncode":
            encodes[str(nid)] = str(ins.get("text") or "")
        elif ct in ("CheckpointLoaderSimple", "CheckpointLoader"):
            out["checkpoint"] = out["checkpoint"] or str(ins.get("ckpt_name") or "")
        elif ct == "UNETLoader":
            out["checkpoint"] = out["checkpoint"] or str(ins.get("unet_name") or "")
        elif ct in ("LoraLoader", "LoraLoaderModelOnly"):
            name = str(ins.get("lora_name") or "")
            if name:
                w = ins.get("strength_model", 1)
                loras.append("%s:%s" % (name, w))
        elif ct in ("EmptyLatentImage", "EmptySD3LatentImage"):
            if not out["width"]:
                out["width"] = _num(ins.get("width"), int)
                out["height"] = _num(ins.get("height"), int)
        elif ct in ("KSampler", "KSamplerAdvanced"):
            for key, slot, cast in (
                ("steps", "steps", int), ("cfg", "cfg", float),
                ("scheduler", "scheduler", str), ("denoise", "denoise", float),
            ):
                if ks.get(slot) in (None, "", 0, 0.0):
                    v = ins.get(key)
                    if v not in (None, ""):
                        ks[slot] = v
            if ks.get("sampler") in (None, ""):
                ks["sampler"] = ins.get("sampler_name") or ins.get("sampler") or ""
            if ks.get("seed") in (None, "", -1):
                v = ins.get("seed", ins.get("noise_seed"))
                if v not in (None, ""):
                    ks["seed"] = v
            for key, slot in (("positive", "pos"), ("negative", "neg")):
                ref = ins.get(key)
                if isinstance(ref, list) and ref and str(ref[0]) in encodes:
                    text = encodes[str(ref[0])]
                    if slot == "pos" and not out["prompt"]:
                        out["prompt"] = text
                    elif slot == "neg" and not out["negative"]:
                        out["negative"] = text
    if (not out["prompt"] or not out["negative"]) and encodes:
        vals = sorted(encodes.values(), key=len, reverse=True)
        if not out["prompt"] and vals:
            out["prompt"] = vals[0]
        if not out["negative"] and len(vals) > 1:
            out["negative"] = vals[1]
    out["loras"] = "|".join(loras)
    out["steps"] = _num(ks.get("steps"), int)
    out["cfg"] = _num(ks.get("cfg"), float)
    out["sampler"] = str(ks.get("sampler") or "")
    out["scheduler"] = str(ks.get("scheduler") or "")
    out["seed"] = _num(ks.get("seed"), int)
    out["denoise"] = _num(ks.get("denoise"), float)
    return out


def _png_source_params(path_or_bytes) -> dict:
    """一张图的「参数卡」：PNG 里有什么就给什么，读不到就是空字典。"""
    if isinstance(path_or_bytes, (bytes, bytearray)):
        wf = _png_workflow_bytes(bytes(path_or_bytes))
    elif isinstance(path_or_bytes, str) and path_or_bytes and os.path.isfile(path_or_bytes):
        wf = _png_workflow(path_or_bytes)
    else:
        return {}
    return _wf_source_params(wf)


def _turn_source_image(text: str, files=None, chat_id: str = ""):
    """本轮到底指的是哪张图 —— 不解路径、也能从「输入栏里的附件」拿。

    返回 (path 或 "", (bytes, name) 或 None, err 或 "")。顺序：
      1. 消息里真实存在的绝对路径（老的「菜单塞路径」用法依旧能跑）
      2. 消息里的 file_id / /api/v1/files/<id>/content
      3. 本轮用户消息带的图片附件（输入栏「更多」放进来的图）
      4. 带画廊标记（基于这张重出/编辑这张图/改这张图的局部）时取本会话上一张
    """
    t = str(text or "")
    path = _first_image_path(t)
    if path:
        return path, None, ""
    m = re.search(r"/api/v1/files/([0-9a-fA-F-]{36})", t)
    if not m:
        m = re.fullmatch(r"\s*([0-9a-fA-F-]{36})\s*", t)
    if m:
        data = _read_panel_file(m.group(1))
        if data:
            return "", (data, "ref_%s.png" % m.group(1)[:8]), ""
    _atts = []
    for f in reversed(list(files or [])):
        if not isinstance(f, dict):
            continue
        url = str(f.get("url") or "")
        mm = re.search(r"/api/v1/files/([0-9a-fA-F-]{36})", url)
        if not mm:
            continue
        _atts.append(mm.group(1))
        data = _read_panel_file(mm.group(1))
        if data:
            return "", (data, str(f.get("name") or "attach.png")), ""
    if _atts:
        # 有附件但一个都读不出来：这是「图被清理了」，必须说清楚，
        # 不能退回会话里上一张图（否则就是拿别的图改/放大）。
        return "", None, (
            "输入栏里这张图读不出来（附件可能被清理了）。请重新把原图拖进来，"
            "或说说 output 里的文件名；这次没有拿别的图顶替。"
        )
    if any(mk in t for mk in _SEED_IMG_MARKERS):
        got = _last_chat_image(chat_id)
        if got:
            return "", got, ""
    return "", None, ""


def _wf_prompt_texts(wf: dict):
    """从 workflow 里取 (正向词, 反向词, 采样参数)。优先跟 KSampler 的引用，认不出再按长度猜。"""
    pos = neg = ""
    ks = {}
    ckpt = ""
    loras = []
    size = ""
    if not isinstance(wf, dict):
        return pos, neg, ks
    encodes = {}
    for nid, node in wf.items():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "")
        ins = node.get("inputs") or {}
        if ct == "CLIPTextEncode":
            encodes[str(nid)] = str(ins.get("text") or "")
        elif ct == "CheckpointLoaderSimple":
            ckpt = ckpt or str(ins.get("ckpt_name") or "")
        elif ct == "UNETLoader":
            ckpt = ckpt or str(ins.get("unet_name") or "")
        elif ct in ("LoraLoader", "LoraLoaderModelOnly"):
            loras.append(
                "%s(%s)" % (str(ins.get("lora_name") or ""), ins.get("strength_model", 1))
            )
        elif ct in ("EmptyLatentImage", "EmptySD3LatentImage"):
            size = size or "%sx%s" % (ins.get("width") or "?", ins.get("height") or "?")
        if ct in ("KSampler", "KSamplerAdvanced", "SamplerCustom", "KSamplerSelect"):
            cand = {
                "steps": ins.get("steps"),
                "cfg": ins.get("cfg"),
                "sampler": ins.get("sampler_name") or ins.get("sampler"),
                "scheduler": ins.get("scheduler"),
                "seed": ins.get("seed", ins.get("noise_seed")),
                "denoise": ins.get("denoise"),
            }
            cand = {k: v for k, v in cand.items() if v not in (None, "")}
            if cand:
                ks.update(cand)
            for key, slot in (("positive", "pos"), ("negative", "neg")):
                ref = ins.get(key)
                if isinstance(ref, list) and ref:
                    txt = encodes.get(str(ref[0]))
                    if txt is not None:
                        if slot == "pos":
                            pos = txt
                        else:
                            neg = txt
    if not pos and not neg and encodes:
        vals = sorted(encodes.values(), key=len, reverse=True)
        pos = vals[0] if vals else ""
        neg = vals[1] if len(vals) > 1 else ""
    if ckpt:
        ks["ckpt"] = ckpt
    if loras:
        ks["loras"] = loras
    if size:
        ks["size"] = size
    return pos, neg, ks


def _file_from_last_user(chat_id: str) -> str:
    """模型没传 file 时，从本会话最后一条用户消息里把图片文件名抓出来。

    用文字点名旧图（“改 gen_00226_”）时，名字本来就在消息里，不必要求模型
    每次都正确填参数；取最后出现的一个（通常就是他要改的那张）。
    """
    import sqlite3

    if not chat_id:
        return ""
    try:
        con = sqlite3.connect(PANEL_DB)
        try:
            row = con.execute(
                "select content from chat_message where chat_id=? and role='user' "
                "order by created_at desc limit 1",
                (chat_id,),
            ).fetchone()
        finally:
            con.close()
    except Exception:
        return ""
    text = str((row or [""])[0] or "")
    hits = re.findall(
        r"(?:gen|inpaint|upscale|mask)_\d+_?(?:\.(?:png|jpe?g|webp))?", text, re.IGNORECASE
    )
    return hits[-1] if hits else ""


def _last_chat_file(chat_id: str, filename: str = ""):
    """本会话出图的 (file_id, 文件名, 本地路径)。

    给了 filename 就按文件名（或路径末段）匹配那张图；不给则优先取产物图
    （gen_/inpaint_/upscale_），避免把用户随手拖进来的参考图当成“上一张出图”。
    """
    import sqlite3

    if not chat_id:
        return None
    want = os.path.basename(str(filename or "").strip().replace("\\", "/"))
    try:
        con = sqlite3.connect(PANEL_DB)
        try:
            rows = con.execute(
                "select files from chat_message where chat_id=? and files like '%image%' "
                "order by created_at desc limit 40",
                (chat_id,),
            ).fetchall()
            found = []
            for (fj,) in rows:
                try:
                    files = json.loads(fj or "[]")
                except Exception:
                    continue
                for f in reversed(files):
                    url = str(f.get("url") or "")
                    name = str(f.get("name") or "")
                    if "/api/v1/files/" in url:
                        fid = url.split("/api/v1/files/")[1].split("/")[0]
                        row = con.execute("select path from file where id=?", (fid,)).fetchone()
                        found.append((fid, name, str((row or [""])[0] or "")))
        finally:
            con.close()
    except Exception:
        return None

    if want:
        for item in found:
            if item[1] == want or os.path.basename(item[2] or "") == want:
                return item
        for item in found:
            if want in item[1] or want in os.path.basename(item[2] or ""):
                return item
        return None

    def _is_product(item):
        base = os.path.basename(item[2] or item[1] or "").lower()
        return base.startswith(("gen_", "inpaint_", "upscale_"))

    for item in found:
        if item[2] and _is_product(item):
            return item
    for item in found:
        if item[2]:
            return item
    for item in found:
        if _is_product(item):
            return item
    return found[0] if found else None


def _read_panel_file(fid: str):
    """从面板的 file 表里按 id 取原图字节。"""
    import os
    import sqlite3

    try:
        con = sqlite3.connect(PANEL_DB)
        row = con.execute("select path from file where id=?", (fid,)).fetchone()
        con.close()
        if row and row[0] and os.path.exists(row[0]):
            _security_check_path(row[0], "读取本地文件")
            with open(row[0], "rb") as f:
                return f.read()
    except Exception:
        pass
    return None


def _last_chat_image(chat_id: str):
    """这个会话里最近一张出过的图。"""
    import sqlite3

    if not chat_id:
        return None
    try:
        con = sqlite3.connect(PANEL_DB)
        rows = con.execute(
            "select files from chat_message where chat_id=? and files like '%image%' "
            "order by created_at desc limit 8",
            (chat_id,),
        ).fetchall()
        con.close()
    except Exception:
        return None

    for (fj,) in rows:
        try:
            files = json.loads(fj or "[]")
        except Exception:
            continue
        for f in reversed(files):
            fid = _entry_file_id(f)
            if fid:
                data = _read_panel_file(fid)
                if data:
                    return data, f.get("name") or "last.png"
    return None


def _newest_output():
    import os

    best, best_t = None, 0.0
    for root, _dirs, names in os.walk(OUT_ROOT):
        for n in names:
            if not _is_image_name(n):
                continue
            p = os.path.join(root, n)
            try:
                t = os.path.getmtime(p)
            except OSError:
                continue
            if t > best_t:
                best, best_t = p, t
    if best:
        with open(best, "rb") as f:
            return f.read(), os.path.basename(best)
    return None


_AUTO_WORDS = (
    "",
    "auto",
    "last",
    "latest",
    "附件",
    "上一张",
    "这张",
    "刚才那张",
    "我发的",
    "我发的图",
    "用户发的图",
    "参考图",
)


_HISTORY_WORDS = ("last_chat", "history", "上一张", "历史上一张", "刚才出的那张", "会话里的上一张")


def _entry_file_id(f):
    """从一条附件记录里取出 file id。新版前端 files[].url 可能就是裸 id，
    也可能放在 file.id / id 里，不再保证是 /api/v1/files/<id>/content。"""
    import re

    if not isinstance(f, dict):
        return ""
    for key in ("file", "data"):
        sub = f.get(key)
        if isinstance(sub, dict) and sub.get("id"):
            return str(sub["id"])
    for key in ("id", "url", "path"):
        v = str(f.get(key) or "")
        m = re.search(r"/api/v1/files/([0-9a-fA-F-]{36})", v)
        if m:
            return m.group(1)
        if re.fullmatch(r"[0-9a-fA-F-]{36}", v):
            return v
    return ""


def _resolve_image(ref, files=None, chat_id: str = None):
    """把人话里的“这张图”解析成 (bytes, name)。支持：附件、上一张、面板文件、ComfyUI 地址、绝对路径、output 文件名。"""
    import os
    import re

    raw = str(ref or "").strip()
    low = raw.lower()

    if low in _HISTORY_WORDS:
        got = _last_chat_image(chat_id) or _newest_output()
        if got:
            return got
        raise ValueError("这个会话里还没有出过图。")

    if low in _AUTO_WORDS or not raw:
        # 模型没填（或只写“这张/附件”）时，直接用本轮消息里的图片附件，
        # 这样「把图放进输入栏就能改」不再依赖模型把路径抄对。
        _atts = [f for f in (files or []) if isinstance(f, dict) and _entry_file_id(f)]
        for f in reversed(_atts):
            data = _read_panel_file(_entry_file_id(f))
            if data:
                return data, f.get("name") or "attach.png"
        if _atts:
            # 有附件但读不出来：说明这张附件已失效，必须报错，
            # 绝不能偷偷换成会话里别的图（那正是「拿上一张放大」的坑）。
            raise ValueError(
                "输入栏里这张图读不出来（附件可能被清理了）。请重新拖一张原图进来，或说说 output 里的文件名。"
            )
        # 画廊菜单「引用原图」不再上传附件，只在消息正文里附一条
        # ![name](/api/v1/files/<原 file_id>/content)；这里按引用地址读原图（不复制），
        # 且只认 markdown 图片引用，避免把同段文字里的遮罩路径误当成原图。
        if chat_id:
            try:
                _lt = _latest_chat_user_text(chat_id) or ""
            except Exception:
                _lt = ""
            for _fid in reversed(re.findall(r"!\[[^\]]*\]\(/api/v1/files/([0-9a-fA-F-]{36})/content\)", _lt)):
                _data = _read_panel_file(_fid)
                if _data:
                    return _data, f"ref_{_fid[:8]}.png"
        got = _last_chat_image(chat_id) or _newest_output()
        if got:
            return got
        raise ValueError("没找到可用的图。把图发给我，或者说清是哪一张（比如 gen_00005_.png）。")

    m = re.search(r"/api/v1/files/([0-9a-fA-F-]{36})", raw)
    if m:
        data = _read_panel_file(m.group(1))
        if data:
            return data, f"ref_{m.group(1)[:8]}.png"
        raise ValueError("这张面板图片读不出来，可能已经被清理了。")

    if re.fullmatch(r"[0-9a-fA-F-]{36}", raw):
        data = _read_panel_file(raw)
        if data:
            return data, f"ref_{raw[:8]}.png"

    if low.startswith(("http://", "https://")):
        try:
            return _security_fetch_remote_image(raw)
        except ValueError as e:
            if "⛔" in str(e):
                raise
            raise ValueError(f"下载这张图失败：{e}")
        except Exception as e:
            raise ValueError(f"下载这张图失败：{e}")

    # 绝对路径只允许落在白名单工作目录内（出图/输入/遮罩/锁图参考/上传附件）
    _looks_abs = bool(re.match(r"^[A-Za-z]:[\\/]", raw) or raw.startswith("\\\\"))
    if _looks_abs or (os.path.isabs(raw) and os.path.exists(raw)):
        _security_check_path(raw, "读取本地文件")
        if not os.path.exists(raw):
            raise ValueError(f"找不到文件：{raw}")
        if os.path.splitext(raw)[1].lower() not in IMG_EXTS:
            _security_deny("读取本地文件", raw, "只允许读取图片文件（png/jpg/jpeg/webp/bmp）")
        if os.path.getsize(raw) > _MAX_LOCAL_IMAGE_BYTES:
            raise ValueError("本地图片超过 128MB 上限，已拒绝读取")
        with open(raw, "rb") as f:
            return f.read(), os.path.basename(raw)

    base = os.path.basename(raw.replace("\\", "/"))
    for root, _dirs, names in os.walk(OUT_ROOT):
        if base in names:
            with open(os.path.join(root, base), "rb") as f:
                return f.read(), base
    # 也算上对话附件目录（上传后的名字是「<file_id>_原名.png」），
    # 让「只说图名」也能拿到图，不再依赖 DB 记录。
    _up = os.path.join(os.path.dirname(PANEL_DB), "uploads")
    if os.path.isdir(_up):
        exact = os.path.join(_up, base)
        if os.path.isfile(exact):
            with open(exact, "rb") as f:
                return f.read(), base
        try:
            cands = [n for n in os.listdir(_up) if n.endswith("_" + base)]
        except Exception:
            cands = []
        if cands:
            cands.sort(key=lambda n: os.path.getmtime(os.path.join(_up, n)), reverse=True)
            with open(os.path.join(_up, cands[0]), "rb") as f:
                return f.read(), base
    # 消息正文里的原图引用 ![名字](/api/v1/files/<id>/content) 也对得上时直接读原图
    # （收藏夹图片的 file 行直接指到收藏目录，不在 output/uploads 里）。
    if chat_id:
        try:
            _lt = _latest_chat_user_text(chat_id) or ""
            for _alt, _fid in reversed(
                re.findall(r"!\[([^\]]*)\]\(/api/v1/files/([0-9a-fA-F-]{36})/content\)", _lt)
            ):
                _alt_base = os.path.basename(str(_alt or "").replace("\\", "/")).strip()
                if _alt_base == base or (raw and raw in str(_alt or "")):
                    _data = _read_panel_file(_fid)
                    if _data:
                        return _data, base
        except Exception:
            pass
    raise ValueError(f"找不到图片「{raw}」。把图发给我，或者说 output 里的文件名。")


def _comfy_upload(data: bytes, name: str) -> str:
    """把图塞进 ComfyUI 的 input 目录，返回 LoadImage 能用的名字。"""
    with httpx.Client(timeout=180) as c:
        r = c.post(
            f"{COMFY}/upload/image",
            files={"image": (name, data, "image/png")},
            data={"overwrite": "true"},
        )
        r.raise_for_status()
        j = r.json()
    sub = j.get("subfolder") or ""
    return f"{sub}/{j['name']}" if sub else j["name"]


def _img_size(data: bytes):
    import io

    from PIL import Image

    with Image.open(io.BytesIO(data)) as im:
        return im.size


def _region_boxes(text: str) -> list:
    """“上半 / 左下 / 中间 / 0,0,1,0.4” → 归一化矩形列表。"""
    words = {
        "全图": (0, 0, 1, 1),
        "all": (0, 0, 1, 1),
        "上半": (0, 0, 1, 0.5),
        "top": (0, 0, 1, 0.5),
        "下半": (0, 0.5, 1, 0.5),
        "bottom": (0, 0.5, 1, 0.5),
        "左半": (0, 0, 0.5, 1),
        "left": (0, 0, 0.5, 1),
        "右半": (0.5, 0, 0.5, 1),
        "right": (0.5, 0, 0.5, 1),
        "中间": (0.25, 0.25, 0.5, 0.5),
        "center": (0.25, 0.25, 0.5, 0.5),
    }
    s = str(text or "").strip()
    if not s:
        return []
    for k, v in words.items():
        if k in s:
            return [v]

    boxes = []
    for part in s.replace("；", ";").replace("、", ";").split(";"):
        nums = [x for x in part.replace("，", ",").split(",") if x.strip()]
        if len(nums) == 4:
            try:
                boxes.append(tuple(float(x) for x in nums))
            except ValueError:
                pass
    return boxes


def _mask_png(w: int, h: int, boxes: list) -> bytes:
    """生成 ComfyUI 认的遮罩：RGBA 里「透明」= 要重绘。
    （ComfyUI 的 LoadImage 只把 alpha 当遮罩，纯黑白图会被当成“没有遮罩”。）"""
    import io

    from PIL import Image, ImageDraw

    im = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    d = ImageDraw.Draw(im)
    for x, y, bw, bh in boxes:
        d.rectangle(
            [int(x * w), int(y * h), max(int((x + bw) * w) - 1, int(x * w)), max(int((y + bh) * h) - 1, int(y * h))],
            fill=(255, 255, 255, 0),
        )
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _mask_from_image(data: bytes, w: int, h: int) -> bytes:
    """把用户给的遮罩图（白=改 / 黑=不改，或已带透明）统一成 ComfyUI 认的 RGBA 遮罩。"""
    import io

    from PIL import Image

    im = Image.open(io.BytesIO(data))
    if im.mode != "RGBA":
        gray = im.convert("L").resize((w, h), Image.LANCZOS)
        alpha = gray.point(lambda v: 0 if v > 127 else 255)
        out = Image.new("RGB", (w, h), (255, 255, 255)).convert("RGBA")
        out.putalpha(alpha)
    else:
        out = im.resize((w, h), Image.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()


def _grow_mask(data: bytes, px: int) -> bytes:
    """把「要重绘」的区域向外扩 px 像素（对 alpha 做腐蚀 = 透明区变大），接缝更自然。"""
    if int(px) <= 0:
        return data
    import io

    from PIL import Image, ImageFilter

    im = Image.open(io.BytesIO(data))
    if im.mode != "RGBA":
        im = im.convert("RGBA")
    a = im.split()[-1].filter(ImageFilter.MinFilter(min(int(px) * 2 + 1, 61)))
    im.putalpha(a)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _feather_mask(data: bytes, radius: int) -> bytes:
    """对遮罩边缘做高斯羽化，过渡曲线与图库 CSS 预览一致。

    这里不能再把原始硬选区 ``lighter`` 叠回去：否则大柔边时会重新出现
    一圈边界，和前端“单层柔边笔迹”的视觉不一致。sigma=radius/2 对应
    前端的 CSS ``blur(radius * 显示比例 / 2)``。
    """
    if int(radius) <= 0:
        return data
    import io

    from PIL import Image, ImageFilter, ImageOps

    im = Image.open(io.BytesIO(data))
    if im.mode != "RGBA":
        im = im.convert("RGBA")
    repaint = ImageOps.invert(im.split()[-1])  # 255 = 要重绘
    soft = repaint.filter(ImageFilter.GaussianBlur(float(radius) / 2.0))
    im.putalpha(ImageOps.invert(soft))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _auto_feather(w: int, h: int) -> int:
    """按图大小自动定过渡宽度：短边的 2%，夹在 10~56 像素之间。"""
    return int(max(10, min(56, round(min(w, h) * 0.02))))


def _mask_edit_settings(mask_ref: str, chat_id: str = None) -> dict:
    """读取图库圈选时与 mask.png 同名保存的编辑参数（如柔边范围）。"""
    import json as _json
    import os

    raw = str(mask_ref or "").strip()
    if not raw:
        return {}
    path = ""
    if os.path.isabs(raw) and os.path.exists(raw):
        _security_check_path(raw, "读取遮罩参数")
        path = raw
    if not path:
        try:
            path = _resolve_image_path(raw, chat_id)
        except Exception:
            path = ""
    if not path:
        return {}
    sidecar = path + ".json"
    if not os.path.exists(sidecar):
        return {}
    try:
        with open(sidecar, "r", encoding="utf-8") as f:
            data = _json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------- 编辑类工作流


def _head_pos(quality_prefix: str, prompt: str) -> str:
    return ", ".join([t for t in [quality_prefix.strip(), prompt.strip()] if t])


def _build_i2i(
    prompt,
    negative,
    ckpt,
    loras,
    image_name,
    denoise,
    steps,
    cfg,
    sampler,
    scheduler,
    seed,
    batch,
    upscale_scale,
    upscale_denoise,
    prefix,
    quality_prefix,
    ip_image: str = "",
    ip_weight: float = 0.7,
    ip_preset: str = "PLUS FACE (portraits)",
):
    g = _Graph()
    ck = g.add("CheckpointLoaderSimple", {"ckpt_name": ckpt})
    model_ref, clip_ref = [ck, 0], [ck, 1]
    for name, weight in loras:
        nid = g.add(
            "LoraLoader",
            {
                "model": model_ref,
                "clip": clip_ref,
                "lora_name": name,
                "strength_model": weight,
                "strength_clip": weight,
            },
        )
        model_ref, clip_ref = [nid, 0], [nid, 1]

    pos = g.add("CLIPTextEncode", {"clip": clip_ref, "text": _head_pos(quality_prefix, prompt)})
    neg = g.add("CLIPTextEncode", {"clip": clip_ref, "text": negative})

    if ip_image:
        model_ref = _ip_apply(g, model_ref, ip_image, ip_weight, ip_preset)

    li = g.add("LoadImage", {"image": image_name})
    enc = g.add("VAEEncode", {"pixels": [li, 0], "vae": [ck, 2]})
    latent = [enc, 0]
    if int(batch) > 1:
        rep = g.add("RepeatLatentBatch", {"samples": latent, "amount": int(batch)})
        latent = [rep, 0]

    ks = g.add(
        "KSampler",
        {
            "model": model_ref,
            "seed": seed,
            "steps": steps,
            "cfg": cfg,
            "sampler_name": sampler,
            "scheduler": scheduler,
            "positive": [pos, 0],
            "negative": [neg, 0],
            "latent_image": latent,
            "denoise": float(denoise),
        },
    )
    out = [ks, 0]
    if upscale_scale and upscale_scale > 1.001:
        up = g.add(
            "LatentUpscaleBy",
            {"samples": out, "upscale_method": "nearest-exact", "scale_by": float(upscale_scale)},
        )
        ks2 = g.add(
            "KSampler",
            {
                "model": model_ref,
                "seed": seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": sampler,
                "scheduler": scheduler,
                "positive": [pos, 0],
                "negative": [neg, 0],
                "latent_image": [up, 0],
                "denoise": float(upscale_denoise),
            },
        )
        out = [ks2, 0]

    dec = g.add(
        "VAEDecodeTiled",
        {
            "samples": out,
            "vae": [ck, 2],
            "tile_size": 512,
            "overlap": 64,
            "temporal_size": 64,
            "temporal_overlap": 8,
        },
    )
    g.add("SaveImage", {"images": [dec, 0], "filename_prefix": prefix})
    return g.dump()


# 局部重绘的采样画布上限。DiT 局部采样是按整张画布原生分辨率跑的，
# 3360×2496（8.4MP）跑 25 步要 5 分半、GPU 满载不掉，用户端直接卡死。
# 超过这个面积就把「采样用的画布」缩下来，采完再放回原尺寸，圈外像素仍然是原图。
_INPAINT_SAMPLE_CAP = 2_400_000


def _inpaint_sample_size(w: int, h: int, cap: int = _INPAINT_SAMPLE_CAP) -> tuple:
    """把采样画布压到 cap 面积以内，返回 (sw, sh)；不需要压时返回 (0, 0)。

    尺寸按 16 对齐，避免 DiT 的 patch/VAE 步长报错。
    """
    if w <= 0 or h <= 0 or w * h <= cap:
        return 0, 0
    s = (float(cap) / float(w * h)) ** 0.5
    sw = max(16, int(w * s) // 16 * 16)
    sh = max(16, int(h * s) // 16 * 16)
    while sw * sh > cap and sw > 16 and sh > 16:
        # 每次把长边收一格，直到落进上限
        if sw >= sh:
            sw -= 16
        else:
            sh -= 16
    return sw, sh


def _inpaint_sample_assets(data: bytes, mask_bytes: bytes, w: int, h: int):
    """大图局部重绘的采样预处理（）。

    需要压缩时，把原图与 RGBA 遮罩在 Python 侧缩到采样画布并上传，
    返回 (sw, sh, 小图名, 小遮罩名)；无需压缩返回 (0, 0, "", "")。
    遮罩必须走和原链路一致的 RGBA alpha，不能用节点缩放 MASK（核心没有 MaskScale）。
    """
    sw, sh = _inpaint_sample_size(w, h)
    if not sw:
        return 0, 0, "", ""
    import io

    from PIL import Image

    with Image.open(io.BytesIO(data)) as im:
        img_b = _png(im.convert("RGB").resize((sw, sh), Image.LANCZOS))
    with Image.open(io.BytesIO(mask_bytes)) as m:
        ms = m.convert("RGBA").resize((sw, sh), Image.LANCZOS)
        buf = io.BytesIO()
        ms.save(buf, format="PNG")
        mask_b = buf.getvalue()
    return (
        sw,
        sh,
        _comfy_upload(img_b, "inpaint_src_small.png"),
        _comfy_upload(mask_b, "inpaint_mask_small.png"),
    )


def _build_dit_inpaint(
    stack: dict,
    prompt: str,
    negative: str,
    loras: list,
    image_name: str,
    mask_name: str,
    steps: int,
    cfg: float,
    sampler: str,
    scheduler: str,
    seed: int,
    denoise: float,
    prefix: str,
    orig_w: int = 0,
    orig_h: int = 0,
    sample_image_name: str = "",
    sample_mask_name: str = "",
) -> dict:
    """MOSS/Anima 的原生遮罩局部采样。

    这些 DiT 不是专用 inpaint 模型，也没有对应 ControlNet；因此采用
    VAEEncode + SetLatentNoiseMask，只让遮罩区域进入采样，最后再按同一软遮罩
    与原图合成，尽量保证圈外像素不被 VAE 解码整体改写。
    """
    g = _Graph()
    nodes = set(_object_info().keys())
    required = [
        "UNETLoader", "CLIPLoader", "VAELoader", "CLIPTextEncode",
        "LoadImage", "VAEEncode", "SetLatentNoiseMask", "KSampler",
        "VAEDecodeTiled", "ImageCompositeMasked", "SaveImage",
    ]
    if loras:
        required.append("LoraLoaderModelOnly")
    if stack.get("family") == "anima":
        required.append("ModelSamplingAuraFlow")
    for cls in required:
        if cls not in nodes:
            raise RuntimeError(f"当前 ComfyUI 缺少节点 {cls}，无法执行 {stack.get('family')} 局部重绘。")

    model = g.add("UNETLoader", {"unet_name": stack["dit"], "weight_dtype": "default"})
    model_ref = [model, 0]
    for name, weight in loras:
        lid = g.add(
            "LoraLoaderModelOnly",
            {"model": model_ref, "lora_name": name, "strength_model": float(weight)},
        )
        model_ref = [lid, 0]

    if stack.get("family") == "anima":
        ms = g.add("ModelSamplingAuraFlow", {"model": model_ref, "shift": float(stack.get("shift") or 3.0)})
        model_ref = [ms, 0]

    clip = g.add(
        "CLIPLoader",
        {"clip_name": stack["text_encoder"], "type": stack["clip_type"], "device": "default"},
    )
    vae = g.add("VAELoader", {"vae_name": stack["vae"]})
    pos = g.add("CLIPTextEncode", {"clip": [clip, 0], "text": prompt})
    neg = g.add("CLIPTextEncode", {"clip": [clip, 0], "text": negative})

    image = g.add("LoadImage", {"image": image_name})
    mask = g.add("LoadImage", {"image": mask_name})

    # 大图由调用方在 Python 侧把采样用图/遮罩缩好并单独上传
    # （sample_image_name/sample_mask_name）。这里小图采样、放大回原尺寸，
    # 最后仍用原图 + 原尺寸遮罩合成，圈外像素不吃缩放。
    downscaled = bool(sample_image_name and sample_mask_name and orig_w and orig_h)
    enc_image = (
        g.add("LoadImage", {"image": sample_image_name}) if downscaled else image
    )
    enc_mask = (
        g.add("LoadImage", {"image": sample_mask_name}) if downscaled else mask
    )
    encoded = g.add("VAEEncode", {"pixels": [enc_image, 0], "vae": [vae, 0]})
    masked_latent = g.add(
        "SetLatentNoiseMask",
        {"samples": [encoded, 0], "mask": [enc_mask, 1]},
    )
    ks = g.add(
        "KSampler",
        {
            "model": model_ref,
            "seed": int(seed),
            "steps": int(steps),
            "cfg": float(cfg),
            "sampler_name": sampler,
            "scheduler": scheduler,
            "positive": [pos, 0],
            "negative": [neg, 0],
            "latent_image": [masked_latent, 0],
            "denoise": float(denoise),
        },
    )
    decoded = g.add(
        "VAEDecodeTiled",
        {
            "samples": [ks, 0],
            "vae": [vae, 0],
            "tile_size": 512,
            "overlap": 64,
            "temporal_size": 64,
            "temporal_overlap": 8,
        },
    )
    decoded_ref = [decoded, 0]
    if downscaled:
        if "ImageScale" not in nodes:
            raise RuntimeError("当前 ComfyUI 缺少 ImageScale 节点，无法把局部重绘结果放回原尺寸。")
        back = g.add(
            "ImageScale",
            {
                "image": [decoded, 0],
                "upscale_method": "lanczos",
                "width": int(orig_w),
                "height": int(orig_h),
                "crop": "disabled",
            },
        )
        decoded_ref = [back, 0]
    composite = g.add(
        "ImageCompositeMasked",
        {
            "destination": [image, 0],
            "source": decoded_ref,
            "x": 0,
            "y": 0,
            "resize_source": False,
            "mask": [mask, 1],
        },
    )
    g.add("SaveImage", {"images": [composite, 0], "filename_prefix": prefix})
    return g.dump()


def _build_dit_esrgan_refine(
    stack: dict,
    prompt: str,
    negative: str,
    loras: list,
    image_name: str,
    up_model: str,
    target_w: int,
    target_h: int,
    steps: int,
    cfg: float,
    sampler: str,
    scheduler: str,
    seed: int,
    denoise: float,
    prefix: str,
    blend: float = 1.0,
    sharpen: float = 0.0,
    tiled: bool = False,
    skip_pixel_upscale: bool = False,
) -> dict:
    """MOSS/Anima 的「放大 + 低幅度重绘」单张放大（）。

    Anima/MOSS 是独立 DiT，没有 SD 系的 CheckpointLoaderSimple refine 链。
    这里复用 inpaint 已验证过的 UNETLoader/CLIPLoader/VAELoader +
    VAEEncode/KSampler/VAEDecodeTiled，只把采样输入换成放大后的图，
    用低 denoise 补细节——不经过 SDXL，也不改用户底模。

    tiled=True（）：采样换成 UltimateSDUpscaleNoUpscale 分块重采样，
    大图不再整体重解释一次，脸和构图更稳（这条给 ⟦CMP-UPSCALE⟧ 直连用）。
    skip_pixel_upscale=True（）：不经 ESRGAN 像素超分，直接 lanczos 放大到目标尺寸，
    保住原始笔触，再交给分块细化补细节。
    """
    g = _Graph()
    nodes = set(_object_info().keys())
    required = [
        "UNETLoader", "CLIPLoader", "VAELoader", "CLIPTextEncode",
        "LoadImage", "ImageScale", "SaveImage",
    ]
    if not skip_pixel_upscale:
        required += ["UpscaleModelLoader", "ImageUpscaleWithModel"]
    if tiled:
        required.append("UltimateSDUpscaleNoUpscale")
    else:
        required += ["VAEEncode", "KSampler", "VAEDecodeTiled"]
    if loras:
        required.append("LoraLoaderModelOnly")
    if stack.get("family") == "anima":
        required.append("ModelSamplingAuraFlow")
    if not tiled and blend is not None and float(blend) < 0.999:
        required.append("ImageBlend")
    if sharpen and float(sharpen) > 0.01:
        required.append("ImageSharpen")
    for cls in required:
        if cls not in nodes:
            raise RuntimeError(
                f"当前 ComfyUI 缺少节点 {cls}，无法执行 {stack.get('family')} 的放大细化。"
            )

    model = g.add("UNETLoader", {"unet_name": stack["dit"], "weight_dtype": "default"})
    model_ref = [model, 0]
    for name, weight in loras:
        lid = g.add(
            "LoraLoaderModelOnly",
            {"model": model_ref, "lora_name": name, "strength_model": float(weight)},
        )
        model_ref = [lid, 0]

    if stack.get("family") == "anima":
        ms = g.add(
            "ModelSamplingAuraFlow",
            {"model": model_ref, "shift": float(stack.get("shift") or 3.0)},
        )
        model_ref = [ms, 0]

    clip = g.add(
        "CLIPLoader",
        {"clip_name": stack["text_encoder"], "type": stack["clip_type"], "device": "default"},
    )
    vae = g.add("VAELoader", {"vae_name": stack["vae"]})
    pos = g.add("CLIPTextEncode", {"clip": [clip, 0], "text": prompt})
    neg = g.add("CLIPTextEncode", {"clip": [clip, 0], "text": negative})

    li = g.add("LoadImage", {"image": image_name})
    if skip_pixel_upscale:
        sc = g.add(
            "ImageScale",
            {
                "image": [li, 0],
                "upscale_method": "lanczos",
                "width": int(target_w),
                "height": int(target_h),
                "crop": "disabled",
            },
        )
    else:
        up = g.add("UpscaleModelLoader", {"model_name": up_model})
        big = g.add("ImageUpscaleWithModel", {"upscale_model": [up, 0], "image": [li, 0]})
        sc = g.add(
            "ImageScale",
            {
                "image": [big, 0],
                "upscale_method": "lanczos",
                "width": int(target_w),
                "height": int(target_h),
                "crop": "disabled",
            },
        )
    out_ref = [sc, 0]
    if tiled:
        # 分块重采样，整张图不再被重新收敛一次。
        # 面积封顶——分块是一块一块采样，块数随面积涨，20MP 要跑二十多块、
        # 单次提交必然超时。超过 6.5MP 就先在 6.5MP 上分块细化，末尾 lanczos 补回目标。
        info = _object_info()
        _usdu_ref = out_ref
        _TILED_CAP = 6_500_000
        _need_tail = False
        if int(target_w) * int(target_h) > _TILED_CAP:
            _k = (_TILED_CAP / float(int(target_w) * int(target_h))) ** 0.5
            _mw = max(64, int(int(target_w) * _k) // 16 * 16)
            _mh = max(64, int(int(target_h) * _k) // 16 * 16)
            _mid = g.add(
                "ImageScale",
                {
                    "image": [sc, 0],
                    "upscale_method": "lanczos",
                    "width": _mw,
                    "height": _mh,
                    "crop": "disabled",
                },
            )
            _usdu_ref = [_mid, 0]
            _need_tail = True
        _u_samplers = _enum(info, "UltimateSDUpscaleNoUpscale", "sampler_name")
        _u_scheds = _enum(info, "UltimateSDUpscaleNoUpscale", "scheduler")
        _t_sampler = sampler if (not _u_samplers or sampler in _u_samplers) else (
            "euler" if "euler" in _u_samplers else _u_samplers[0]
        )
        _t_sched = scheduler if (not _u_scheds or scheduler in _u_scheds) else (
            "karras" if "karras" in _u_scheds else _u_scheds[0]
        )
        # 步数按 denoise 折算（denoise 已截短 sigma 区间，照搬原步数纯浪费），夹在 8~20。
        _refine_n = max(8, min(20, int(round(float(steps) * float(denoise) * 2.2))))
        usdu = g.add(
            "UltimateSDUpscaleNoUpscale",
            {
                "upscaled_image": _usdu_ref,
                "model": model_ref,
                "positive": [pos, 0],
                "negative": [neg, 0],
                "vae": [vae, 0],
                "seed": int(seed),
                "steps": _refine_n,
                "cfg": float(cfg),
                "sampler_name": _t_sampler,
                "scheduler": _t_sched,
                "denoise": float(denoise),
                "mode_type": "Linear",
                "tile_width": 1024,
                "tile_height": 1024,
                "mask_blur": 16,
                "tile_padding": 64,
                "seam_fix_mode": "Half Tile",
                "seam_fix_denoise": 0.35,
                "seam_fix_width": 64,
                "seam_fix_mask_blur": 12,
                "seam_fix_padding": 32,
                "force_uniform_tiles": True,
                "tiled_decode": True,
            },
        )
        out_ref = [usdu, 0]
        if _need_tail:
            _tail = g.add(
                "ImageScale",
                {
                    "image": [usdu, 0],
                    "upscale_method": "lanczos",
                    "width": int(target_w),
                    "height": int(target_h),
                    "crop": "disabled",
                },
            )
            out_ref = [_tail, 0]
    else:
        enc = g.add("VAEEncode", {"pixels": [sc, 0], "vae": [vae, 0]})
        ks = g.add(
            "KSampler",
            {
                "model": model_ref,
                "seed": int(seed),
                "steps": int(steps),
                "cfg": float(cfg),
                "sampler_name": sampler,
                "scheduler": scheduler,
                "positive": [pos, 0],
                "negative": [neg, 0],
                "latent_image": [enc, 0],
                "denoise": float(denoise),
            },
        )
        dec = g.add(
            "VAEDecodeTiled",
            {
                "samples": [ks, 0],
                "vae": [vae, 0],
                "tile_size": 512,
                "overlap": 64,
                "temporal_size": 64,
                "temporal_overlap": 8,
            },
        )
        # b：DiT 的 VAE 重建本身会抹平厚涂笔触，光靠降 denoise 救不回来。
        # 这里把细化结果和 ESRGAN 纯像素图按比例融回去：blend 越小，原笔触保留越多。
        out_ref = [dec, 0]
        if blend is not None and 0.0 < float(blend) < 0.999:
            mix = g.add(
                "ImageBlend",
                {
                    "image1": [dec, 0],
                    "image2": [sc, 0],
                    "blend_factor": round(1.0 - float(blend), 4),
                    "blend_mode": "normal",
                },
            )
            out_ref = [mix, 0]
    # c：VAE 重建会把笔触抹软，混合只还原一部分；这里再补一次很轻的锐化。
    if sharpen and float(sharpen) > 0.01:
        sh = g.add(
            "ImageSharpen",
            {"image": out_ref, "sharpen_radius": 1, "sigma": 0.5, "alpha": float(sharpen)},
        )
        out_ref = [sh, 0]
    g.add("SaveImage", {"images": out_ref, "filename_prefix": prefix})
    return g.dump()


def _build_inpaint(
    prompt,
    negative,
    ckpt,
    loras,
    image_name,
    mask_name,
    denoise,
    grow,
    steps,
    cfg,
    sampler,
    scheduler,
    seed,
    prefix,
    quality_prefix,
    ip_image: str = "",
    ip_weight: float = 0.7,
    ip_preset: str = "PLUS FACE (portraits)",
    cn_name: str = "",
    cn_kind: str = "",
    cn_strength: float = 1.0,
    cn_hint_name: str = "",
    cn_end: float = 1.0,
    orig_w: int = 0,
    orig_h: int = 0,
    sample_image_name: str = "",
    sample_mask_name: str = "",
):
    g = _Graph()
    nodes = set(_object_info().keys())
    ck = g.add("CheckpointLoaderSimple", {"ckpt_name": ckpt})
    model_ref, clip_ref = [ck, 0], [ck, 1]
    for name, weight in loras:
        nid = g.add(
            "LoraLoader",
            {
                "model": model_ref,
                "clip": clip_ref,
                "lora_name": name,
                "strength_model": weight,
                "strength_clip": weight,
            },
        )
        model_ref, clip_ref = [nid, 0], [nid, 1]

    pos = g.add("CLIPTextEncode", {"clip": clip_ref, "text": _head_pos(quality_prefix, prompt)})
    neg = g.add("CLIPTextEncode", {"clip": clip_ref, "text": negative})

    if ip_image:
        model_ref = _ip_apply(g, model_ref, ip_image, ip_weight, ip_preset)

    li = g.add("LoadImage", {"image": image_name})
    mi = g.add("LoadImage", {"image": mask_name})
    # 大图由调用方在 Python 侧缩好采样图/遮罩并单独上传（sample_*），
    # 小图采样后放大回原尺寸，合成仍用原图与原遮罩。
    downscaled = bool(sample_image_name and sample_mask_name and orig_w and orig_h)
    enc_image = (
        g.add("LoadImage", {"image": sample_image_name}) if downscaled else li
    )
    enc_mask = (
        g.add("LoadImage", {"image": sample_mask_name}) if downscaled else mi
    )
    # 先编码（小）图，再把遮罩当「噪声区」交给采样器（SetLatentNoiseMask）。
    # 比 VAEEncodeForInpaint 的灰块填法更认提示词：遮罩里按文字重画，遮罩外原样不动。
    enc = g.add("VAEEncode", {"pixels": [enc_image, 0], "vae": [ck, 2]})
    sln = g.add("SetLatentNoiseMask", {"samples": [enc, 0], "mask": [enc_mask, 1]})

    pos_ref, neg_ref = [pos, 0], [neg, 0]
    if cn_name and cn_kind:
        # 专用 inpaint ControlNet：锁住洞外结构与物体姿态，高重绘幅度也不跑形。
        cnl = g.add("ControlNetLoader", {"control_net_name": cn_name})
        hint_ref = [enc_image, 0]
        if cn_hint_name:
            chi = g.add("LoadImage", {"image": cn_hint_name})
            hint_ref = [chi, 0]
            if downscaled:
                if "ImageScale" not in nodes:
                    raise RuntimeError("当前 ComfyUI 缺少 ImageScale 节点，无法缩放结构引导图。")
                chi_s = g.add(
                    "ImageScale",
                    {
                        "image": [chi, 0],
                        "upscale_method": "lanczos",
                        "width": _inpaint_sample_size(int(orig_w), int(orig_h))[0],
                        "height": _inpaint_sample_size(int(orig_w), int(orig_h))[1],
                        "crop": "disabled",
                    },
                )
                hint_ref = [chi_s, 0]
        if cn_kind == "alimama":
            cna = g.add(
                "ControlNetInpaintingAliMamaApply",
                {
                    "positive": [pos, 0],
                    "negative": [neg, 0],
                    "control_net": [cnl, 0],
                    "vae": [ck, 2],
                    "image": hint_ref,
                    "mask": [enc_mask, 1],
                    "strength": float(cn_strength),
                    "start_percent": 0.0,
                    "end_percent": float(cn_end),
                },
            )
        else:
            cna = g.add(
                "ControlNetApplyAdvanced",
                {
                    "positive": [pos, 0],
                    "negative": [neg, 0],
                    "control_net": [cnl, 0],
                    "image": hint_ref,
                    "strength": float(cn_strength),
                    "start_percent": 0.0,
                    "end_percent": float(cn_end),
                    "vae": [ck, 2],
                },
            )
        pos_ref, neg_ref = [cna, 0], [cna, 1]

    ks = g.add(
        "KSampler",
        {
            "model": model_ref,
            "seed": seed,
            "steps": steps,
            "cfg": cfg,
            "sampler_name": sampler,
            "scheduler": scheduler,
            "positive": pos_ref,
            "negative": neg_ref,
            "latent_image": [sln, 0],
            "denoise": float(denoise),
        },
    )
    dec = g.add(
        "VAEDecodeTiled",
        {
            "samples": [ks, 0],
            "vae": [ck, 2],
            "tile_size": 512,
            "overlap": 64,
            "temporal_size": 64,
            "temporal_overlap": 8,
        },
    )
    dec_ref = [dec, 0]
    if downscaled:
        if "ImageScale" not in nodes:
            raise RuntimeError("当前 ComfyUI 缺少 ImageScale 节点，无法把局部重绘结果放回原尺寸。")
        back = g.add(
            "ImageScale",
            {
                "image": [dec, 0],
                "upscale_method": "lanczos",
                "width": int(orig_w),
                "height": int(orig_h),
                "crop": "disabled",
            },
        )
        dec_ref = [back, 0]
    # 羽化遮罩 = 1 的地方整块换新，= 0 的地方原样，中间几十像素渐变。
    comp = g.add(
        "ImageCompositeMasked",
        {
            "destination": [li, 0],
            "source": dec_ref,
            "x": 0,
            "y": 0,
            "resize_source": False,
            "mask": [mi, 1],
        },
    )
    g.add("SaveImage", {"images": [comp, 0], "filename_prefix": prefix})
    return g.dump()


def _png(im) -> bytes:
    import io

    buf = io.BytesIO()
    im.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def _hint_map(data: bytes, kind: str, w: int, h: int) -> bytes:
    """自己算 ControlNet 的引导图（不联网、不下载标注模型）。
    canny/线稿/软边 走边缘检测，深度走模糊亮度近似。"""
    import io

    from PIL import Image, ImageFilter, ImageOps

    g = Image.open(io.BytesIO(data)).convert("L").resize((w, h), Image.LANCZOS)

    if kind in ("lineart", "lineart_anime"):
        e = ImageOps.autocontrast(g.filter(ImageFilter.FIND_EDGES))
        e = ImageOps.invert(e).point(lambda v: 0 if v < 165 else 255)
        e = e.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(0.6))
        return _png(e)

    if kind == "softedge":
        s = g.filter(ImageFilter.MedianFilter(5)).filter(ImageFilter.FIND_EDGES)
        s = ImageOps.autocontrast(s)
        return _png(ImageOps.invert(s.filter(ImageFilter.GaussianBlur(1.2))))

    if kind == "depth":
        d = g.resize((max(8, w // 24), max(8, h // 24)), Image.BILINEAR)
        d = d.resize((w, h), Image.BICUBIC).filter(ImageFilter.GaussianBlur(6))
        return _png(ImageOps.autocontrast(d))

    if kind == "scribble":
        e = ImageOps.autocontrast(g.filter(ImageFilter.CONTOUR))
        return _png(e.point(lambda v: 0 if v < 140 else 255))

    # 默认 canny：白线黑底
    e = ImageOps.autocontrast(g.filter(ImageFilter.FIND_EDGES))
    e = e.point(lambda v: 255 if v > 55 else 0).filter(ImageFilter.MaxFilter(3))
    return _png(e)


def _build_controlnet(
    prompt,
    negative,
    ckpt,
    loras,
    hint_name,
    cn_name,
    strength,
    width,
    height,
    steps,
    cfg,
    sampler,
    scheduler,
    seed,
    prefix,
    quality_prefix,
    preproc: str = "",
    src_image: str = "",
):
    g = _Graph()
    ck = g.add("CheckpointLoaderSimple", {"ckpt_name": ckpt})
    model_ref, clip_ref = [ck, 0], [ck, 1]
    for name, weight in loras:
        nid = g.add(
            "LoraLoader",
            {
                "model": model_ref,
                "clip": clip_ref,
                "lora_name": name,
                "strength_model": weight,
                "strength_clip": weight,
            },
        )
        model_ref, clip_ref = [nid, 0], [nid, 1]

    pos = g.add("CLIPTextEncode", {"clip": clip_ref, "text": _head_pos(quality_prefix, prompt)})
    neg = g.add("CLIPTextEncode", {"clip": clip_ref, "text": negative})

    if preproc and src_image:
        # 先让标注模型算引导图。
        # 姿态（openpose）额外做一步：缩到 84% 再补黑边居中——骨架图的黑底对 ControlNet 是“无信号”，
        # 补边不会留下边框痕迹，还能防止模型把人物画到出框、头顶被切。
        # 线稿/深度/软边的底色不干净，补边会画出一圈矩形框，所以保持原尺寸直接喂。
        do_pad = preproc == "OpenposePreprocessor"
        sw = max(64, int(width * (0.84 if do_pad else 1.0)) // 8 * 8)
        sh = max(64, int(height * (0.84 if do_pad else 1.0)) // 8 * 8)
        li_src = g.add("LoadImage", {"image": src_image})
        sc = g.add(
            "ImageScale",
            {
                "image": [li_src, 0],
                "upscale_method": "bilinear",
                "width": sw,
                "height": sh,
                "crop": "disabled",
            },
        )
        pre = g.add(
            "AIO_Preprocessor",
            {"image": [sc, 0], "preprocessor": preproc, "resolution": int(max(sw, sh))},
        )
        if do_pad:
            dx, dy = int(width) - sw, int(height) - sh
            top = int(dy * 0.75)
            pad = g.add(
                "ImagePadForOutpaint",
                {
                    "image": [pre, 0],
                    "left": dx // 2,
                    "top": top,
                    "right": dx - dx // 2,
                    "bottom": dy - top,
                    "feathering": 24,
                },
            )
        img_ref = [pad, 0] if do_pad else [pre, 0]
    else:
        li = g.add("LoadImage", {"image": hint_name})
        img_ref = [li, 0]

    cnl = g.add("ControlNetLoader", {"control_net_name": cn_name})
    cna = g.add(
        "ControlNetApplyAdvanced",
        {
            "positive": [pos, 0],
            "negative": [neg, 0],
            "control_net": [cnl, 0],
            "image": img_ref,
            "strength": float(strength),
            "start_percent": 0.0,
            "end_percent": 1.0,
        },
    )
    lat = g.add("EmptyLatentImage", {"width": int(width), "height": int(height), "batch_size": 1})
    ks = g.add(
        "KSampler",
        {
            "model": model_ref,
            "seed": seed,
            "steps": steps,
            "cfg": cfg,
            "sampler_name": sampler,
            "scheduler": scheduler,
            "positive": [cna, 0],
            "negative": [cna, 1],
            "latent_image": [lat, 0],
            "denoise": 1.0,
        },
    )
    dec = g.add(
        "VAEDecodeTiled",
        {
            "samples": [ks, 0],
            "vae": [ck, 2],
            "tile_size": 512,
            "overlap": 64,
            "temporal_size": 64,
            "temporal_overlap": 8,
        },
    )
    g.add("SaveImage", {"images": [dec, 0], "filename_prefix": prefix})
    return g.dump()


# ---------------------------------------------------------------- 放大 / 标注模型

AUX_ROOT = os.path.join(_pp("comfyui_custom_nodes") or os.path.join(_pp("comfyui_root"), "custom_nodes"), "comfyui_controlnet_aux", "ckpts")

AUX_FILES = {
    "openpose": [r"lllyasviel\Annotators\body_pose_model.pth", r"lllyasviel\Annotators\hand_pose_model.pth"],
    "depth": [r"depth-anything\Depth-Anything-V2-Large\depth_anything_v2_vitl.pth"],
    "softedge": [r"lllyasviel\Annotators\ControlNetHED.pth"],
    "lineart": [r"lllyasviel\Annotators\sk_model.pth", r"lllyasviel\Annotators\sk_model2.pth"],
}

AUX_PREPROC = {
    "openpose": "OpenposePreprocessor",
    "depth": "DepthAnythingV2Preprocessor",
    "softedge": "HEDPreprocessor",
    "lineart": "LineArtPreprocessor",
}


def _aux_ready(kind: str) -> bool:
    """本地是否已经有这类标注模型的权重（没有就走本地近似算法）。"""
    import os

    files = AUX_FILES.get(kind) or []
    return bool(files) and all(os.path.exists(os.path.join(AUX_ROOT, f)) for f in files)


def _build_esrgan(
    image_name: str,
    model_name: str,
    target_w: int,
    target_h: int,
    prefix: str,
    refine=None,
) -> dict:
    g = _Graph()
    li = g.add("LoadImage", {"image": image_name})
    up = g.add("UpscaleModelLoader", {"model_name": model_name})
    big = g.add("ImageUpscaleWithModel", {"upscale_model": [up, 0], "image": [li, 0]})
    sc = g.add(
        "ImageScale",
        {
            "image": [big, 0],
            "upscale_method": "lanczos",
            "width": int(target_w),
            "height": int(target_h),
            "crop": "disabled",
        },
    )
    out = [sc, 0]

    if refine:
        ck = g.add("CheckpointLoaderSimple", {"ckpt_name": refine["ckpt"]})
        model_ref, clip_ref = [ck, 0], [ck, 1]
        for name, weight in refine["loras"]:
            nid = g.add(
                "LoraLoader",
                {
                    "model": model_ref,
                    "clip": clip_ref,
                    "lora_name": name,
                    "strength_model": weight,
                    "strength_clip": weight,
                },
            )
            model_ref, clip_ref = [nid, 0], [nid, 1]
        pos = g.add(
            "CLIPTextEncode",
            {"clip": clip_ref, "text": _head_pos(refine.get("quality_prefix", ""), refine.get("prompt", ""))},
        )
        neg = g.add("CLIPTextEncode", {"clip": clip_ref, "text": refine["negative"]})
        enc = g.add("VAEEncode", {"pixels": out, "vae": [ck, 2]})
        ks = g.add(
            "KSampler",
            {
                "model": model_ref,
                "seed": refine["seed"],
                "steps": refine["steps"],
                "cfg": refine["cfg"],
                "sampler_name": refine["sampler"],
                "scheduler": refine["scheduler"],
                "positive": [pos, 0],
                "negative": [neg, 0],
                "latent_image": [enc, 0],
                "denoise": float(refine["denoise"]),
            },
        )
        dec = g.add(
            "VAEDecodeTiled",
            {
                "samples": [ks, 0],
                "vae": [ck, 2],
                "tile_size": 512,
                "overlap": 64,
                "temporal_size": 64,
                "temporal_overlap": 8,
            },
        )
        out = [dec, 0]

    g.add("SaveImage", {"images": out, "filename_prefix": prefix})
    return g.dump()


# ---------------------------------------------------------------- 提交与等待

def _migrate_workflow_names(workflow: dict) -> dict:
    """把旧工作流里的 LoRA 文件名迁移到用户可读的新文件名。"""
    if not isinstance(workflow, dict):
        return workflow
    alias = {k.lower(): v for k, v in LORA_FILENAME_ALIASES.items()}
    for node in workflow.values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for key, value in list(inputs.items()):
            if not isinstance(value, str) or not value.lower().endswith(".safetensors"):
                continue
            base = value.replace("\\", "/").split("/")[-1].lower()
            if base in alias:
                inputs[key] = alias[base]
    return workflow


def _usdu_tile_total(workflow: dict) -> int:
    """估算分块细化（UltimateSDUpscale 系节点）本次要跑多少趟采样。

    ComfyUI 的 progress 消息每趟都从 1 重新数步数，前端只看到「5/12」反复跳；
    这里按 USDU 的算法先算出总趟数 = 分块重绘 + 半块补缝，看板据此显示「第 x/y 张」。
    口径（ComfyUI_UltimateSDUpscale 补丁版）：
      p.width = round(图宽*倍率/8)*8（NoUpscale 倍率 1.0）
      rows = ceil(p.height / tile_height)，cols = ceil(p.width / tile_width)
      Linear: 重绘 rows*cols；补缝 Half Tile: rows*(cols-1) + (rows-1)*cols
    算不出来就返回 0（前端当普通任务处理）。
    """
    try:
        if not isinstance(workflow, dict):
            return 0

        def _num(v):
            try:
                return float(v)
            except Exception:
                return 0.0

        for node in workflow.values():
            if not isinstance(node, dict):
                continue
            if node.get("class_type") not in ("UltimateSDUpscaleNoUpscale", "UltimateSDUpscale"):
                continue
            ins = node.get("inputs") or {}
            w = h = 0.0
            # 输入图尺寸：通常来自上游 ImageScale（width/height 是字面量）；
            # 否则再往上找一层，找到 LoadImage 这种拿不到尺寸的就算了。
            src = ins.get("upscaled_image") or ins.get("image")
            chain = []
            if isinstance(src, list) and len(src) >= 2:
                chain.append(str(src[0]))
            seen = set()
            while chain and (not w or not h):
                nid = chain.pop(0)
                if nid in seen:
                    continue
                seen.add(nid)
                up = workflow.get(nid) or {}
                uin = up.get("inputs") or {}
                cw, ch = _num(uin.get("width")), _num(uin.get("height"))
                if cw > 0 and ch > 0:
                    w, h = cw, ch
                    break
                for v in uin.values():
                    if isinstance(v, list) and len(v) >= 2:
                        chain.append(str(v[0]))
            if not w or not h:
                return 0
            # 只有 NoUpscale 是 1.0 倍；普通版要乘 upscale_by。
            if node.get("class_type") == "UltimateSDUpscale":
                by = _num(ins.get("upscale_by")) or 1.0
                w, h = w * by, h * by
            w = round(w / 8.0) * 8
            h = round(h / 8.0) * 8
            tw = _num(ins.get("tile_width"))
            th = _num(ins.get("tile_height"))
            if not tw or not th:
                return 0
            rows = int((int(h) + int(th) - 1) // int(th))
            cols = int((int(w) + int(tw) - 1) // int(tw))
            if rows <= 0 or cols <= 0:
                return 0
            mode = str(ins.get("mode_type") or "Linear")
            redraw = rows * cols if mode != "None" else 0
            sf = str(ins.get("seam_fix_mode") or "None")
            seams = 0
            if sf == "Band":
                seams = rows + cols - 2
            elif sf == "Half Tile":
                seams = rows * (cols - 1) + (rows - 1) * cols
            elif sf == "Half Tile + Intersections":
                seams = rows * (cols - 1) + (rows - 1) * cols + (rows - 1) * (cols - 1)
            total = redraw + seams
            return total if total > 0 else 0
    except Exception:
        return 0
    return 0


_JOB_EMITTER: ContextVar = ContextVar("comfy_job_emitter", default=None)
JOB_DIR = Path(
    os.environ.get("COMFY_JOB_DIR")
    or _pp("jobs_dir")
    or _proj("out", "jobs")
)


def bind_job_emitter(fn):
    """把本次工具调用的 Open WebUI 事件发射器传给底层 ComfyUI 等待循环。"""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        token = _JOB_EMITTER.set(kwargs.get("__event_emitter__"))
        try:
            return await fn(*args, **kwargs)
        finally:
            _JOB_EMITTER.reset(token)

    return wrapper


_JOB_TERMINAL_STATUS = {"success", "error", "cancelled", "timeout"}


def _write_job(pid: str, **changes) -> None:
    if not pid:
        return
    try:
        JOB_DIR.mkdir(parents=True, exist_ok=True)
        path = JOB_DIR / f"{pid}.json"
        data = {}
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        prev_status = str(data.get("status") or "")
        new_status = str(changes.get("status") or "")
        if (
            new_status
            and new_status not in _JOB_TERMINAL_STATUS
            and prev_status in _JOB_TERMINAL_STATUS
        ):
            # 终态写过就不能被盖回去：WebSocket 的收尾消息常常晚于 /history 轮询，
            # 之前会把 success 覆盖成 finishing，进度条便一直挂在「解码保存」上。
            changes.pop("status", None)
        data.update(changes)
        data["prompt_id"] = pid
        data["updated_at"] = time.time()
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        _touch_current_job(data)
        _prune_jobs()
    except Exception:
        # 任务记录只是辅助能力，不能影响出图主链路。
        pass


_CURRENT_JOB_FILE = JOB_DIR / "current.json"
_PRUNE_STATE = {"at": 0.0}
# 保留最近 3 天、最多 400 个任务记录；进度取的是指针文件，历史文件只用来回看。
_JOB_KEEP_SECONDS = 3 * 86400
_JOB_KEEP_COUNT = 400


def _touch_current_job(data: dict) -> None:
    """把「最新一次任务」写进 current.json，进度接口只读这一个文件。

    以前 /api/progress 每次都 listdir 并逐个 parse 全部 job（目前已 278 个、还在涨），
    前端每 700 ms 轮询一次，等于每 0.7 秒白读几百个 JSON。现在写入端顺手维护指针。
    并发时按 updated_at 比大小，旧任务不会盖掉新任务。
    """
    try:
        fresh = float(data.get("updated_at") or 0)
        if fresh <= 0:
            return
        old = 0.0
        if _CURRENT_JOB_FILE.exists():
            try:
                old = float(json.loads(_CURRENT_JOB_FILE.read_text(encoding="utf-8")).get("updated_at") or 0)
            except Exception:
                old = 0.0
        if fresh < old:
            return
        JOB_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _CURRENT_JOB_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, _CURRENT_JOB_FILE)
    except Exception:
        pass


def _prune_jobs() -> None:
    """每 10 分钟最多扫一次：删掉过旧的 job 文件，避免目录无限长大。"""
    now = time.time()
    if now - float(_PRUNE_STATE.get("at") or 0) < 600:
        return
    _PRUNE_STATE["at"] = now
    try:
        items = []
        for p in JOB_DIR.glob("*.json"):
            if p.name in ("current.json", "progress_reject.json", "gen_guard.json"):
                continue
            try:
                items.append((p.stat().st_mtime, p))
            except Exception:
                continue
        items.sort(reverse=True)
        for i, (mtime, p) in enumerate(items):
            if i < _JOB_KEEP_COUNT and (now - mtime) < _JOB_KEEP_SECONDS:
                continue
            try:
                p.unlink()
            except Exception:
                pass
    except Exception:
        pass


REJECT_JOB_FILE = JOB_DIR / "progress_reject.json"


def _note_reject_progress(reason: str) -> None:
    """被拦截时留一条任务记录：前端进度条据此立刻收起，不再空等到超时。

    只写单个覆盖文件，字段和出图任务保持一致（submitted_at 让前端能认出是这一轮）。
    """
    try:
        ts = time.time()
        data = {
            "status": "rejected",
            "reason": str(reason or "")[:120],
            "submitted_at": ts,
            "updated_at": ts,
            "progress": 0,
            "prompt_id": "rejected",
        }
        JOB_DIR.mkdir(parents=True, exist_ok=True)
        tmp = REJECT_JOB_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, REJECT_JOB_FILE)
        _touch_current_job(data)
    except Exception:
        # 进度提示是辅助能力，写不进去也不能影响拦截本身。
        pass


async def _emit_job_status(emitter, description: str, done: bool = False, **extra) -> None:
    if emitter is None:
        return
    data = {"action": "comfyui_job", "description": description, "done": done}
    data.update(extra)
    try:
        await emitter({"type": "status", "data": data})
    except Exception:
        pass


def _comfy_queue_ids(items) -> list:
    ids = []
    for item in items or []:
        if isinstance(item, (list, tuple)) and len(item) > 1:
            ids.append(str(item[1]))
        elif isinstance(item, dict):
            pid = item.get("prompt_id") or item.get("id")
            if pid:
                ids.append(str(pid))
    return ids


async def _cancel_comfy_job(client: httpx.AsyncClient, pid: str) -> str:
    """只取消属于当前 prompt_id 的运行/排队任务，避免误中断用户的其他 ComfyUI 任务。"""
    try:
        queue = (await client.get(f"{COMFY}/queue", timeout=8)).json()
        running = _comfy_queue_ids(queue.get("queue_running"))
        pending = _comfy_queue_ids(queue.get("queue_pending"))
        if pid in running:
            await client.post(f"{COMFY}/interrupt", timeout=8)
            return "interrupted"
        if pid in pending:
            await client.post(f"{COMFY}/queue", json={"delete": [pid]}, timeout=8)
            return "deleted"
    except Exception:
        pass
    return "not_found"


async def _watch_comfy_progress(client_id: str, pid: str, state: dict) -> None:
    """监听 ComfyUI 原生 WebSocket，把采样步数/节点状态推到对话界面。"""
    try:
        import websockets
    except Exception:
        return

    ws_url = (
        COMFY.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
        + f"/ws?clientId={client_id}"
    )
    emitter = _JOB_EMITTER.get()
    last_emit = 0.0
    last_percent = -1
    last_node = ""

    try:
        async with websockets.connect(
            ws_url,
            open_timeout=8,
            ping_interval=20,
            ping_timeout=10,
            max_size=2_000_000,
        ) as ws:
            while not state.get("stop"):
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
                except asyncio.TimeoutError:
                    continue
                except Exception:
                    break

                if isinstance(raw, (bytes, bytearray)):
                    continue
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue

                msg_type = msg.get("type") or ""
                data = msg.get("data") or {}
                if isinstance(data, dict) and data.get("prompt_id") and data.get("prompt_id") != pid:
                    continue

                now = time.time()
                if msg_type == "execution_start":
                    await _emit_job_status(emitter, "ComfyUI 已开始执行工作流…")
                elif msg_type == "execution_cached":
                    nodes = data.get("nodes") or []
                    if nodes:
                        await _emit_job_status(emitter, f"复用已缓存节点 {len(nodes)} 个，继续执行…")
                elif msg_type == "progress":
                    value = int(data.get("value") or 0)
                    maximum = int(data.get("max") or 0)
                    node = str(data.get("node") or "")
                    tile_total = int(state.get("tile_total") or 0)
                    if tile_total > 1:
                        # 分块细化：每一块（含补缝）都从 1 重新数步数。
                        # 步数回落（value < 上一步）就说明刚进下一块。
                        prev = int(state.get("prev_value") or 0)
                        if prev > 0 and value < prev:
                            state["tile_index"] = min(tile_total, int(state.get("tile_index") or 1) + 1)
                        state["prev_value"] = value
                        ti = max(1, min(tile_total, int(state.get("tile_index") or 1)))
                        local_pct = int(value * 100 / maximum) if maximum else 0
                        local_frac = (value / maximum) if maximum else 0.0
                        percent = int(max(0, min(100, ((ti - 1) + local_frac) * 100.0 / tile_total)))
                        if percent != last_percent or now - last_emit >= 2.0:
                            last_percent = percent
                            last_emit = now
                            if node and node != last_node:
                                last_node = node
                            text = (
                                f"第 {ti}/{tile_total} 张 · ComfyUI 采样中 {value}/{maximum}（{local_pct}%）"
                                if maximum
                                else f"第 {ti}/{tile_total} 张 · ComfyUI 采样中…"
                            )
                            _write_job(
                                pid,
                                status="running",
                                progress=percent,
                                progress_value=value,
                                progress_max=maximum,
                                node=node,
                                tile_index=ti,
                                tile_total=tile_total,
                            )
                            await _emit_job_status(
                                emitter, text, progress=percent, value=value, max=maximum,
                                tile=ti, tiles=tile_total,
                            )
                    else:
                        percent = int(value * 100 / maximum) if maximum else 0
                        if percent != last_percent or now - last_emit >= 2.0:
                            last_percent = percent
                            last_emit = now
                            if node and node != last_node:
                                last_node = node
                            text = f"ComfyUI 采样中 {value}/{maximum}（{percent}%）" if maximum else "ComfyUI 采样中…"
                            _write_job(
                                pid,
                                status="running",
                                progress=percent,
                                progress_value=value,
                                progress_max=maximum,
                                node=node,
                            )
                            await _emit_job_status(emitter, text, progress=percent, value=value, max=maximum)
                elif msg_type == "executing":
                    node = data.get("node")
                    if node is None:
                        state["finishing"] = True
                        _write_job(pid, status="finishing", progress=100)
                        await _emit_job_status(emitter, "采样完成，正在保存并回传图片…")
                    elif str(node) != last_node:
                        last_node = str(node)
                        if now - last_emit >= 1.0:
                            last_emit = now
                            _write_job(pid, status="running", node=last_node)
                            await _emit_job_status(emitter, f"正在执行 ComfyUI 节点 {last_node}…")
                elif msg_type in {"execution_error", "execution_interrupted"}:
                    state["terminal_message"] = msg_type
                    _write_job(pid, status="error" if msg_type == "execution_error" else "cancelled")
                    break
    except asyncio.CancelledError:
        raise
    except Exception:
        # WebSocket 只是进度通道；主流程仍可通过 /history 轮询拿到结果。
        return


async def _submit_and_wait(
    workflow: dict, timeout: float = 900.0, kind: str = "image", batch: dict = None
) -> dict:
    """提交一个工作流并等结果。

    batch 传入 {"batch_id","batch_index","batch_total"}，写进任务记录，
    前端进度条据此在一批多张时保持挂起、逐张更新文案，而不是第一张成功就收起。
    """
    workflow = _migrate_workflow_names(workflow)
    emitter = _JOB_EMITTER.get()
    client_id = str(uuid.uuid4())
    pid = None
    watcher = None
    # 分块细化（USDU）会一块一块地反复采样，每块步数都从 1 重数；
    # 先算好总块数，让进度条能显示「第 x/y 张」并把百分比摊到整张图上。
    tile_total = _usdu_tile_total(workflow)
    state = {"stop": False, "tile_total": tile_total, "tile_index": 1, "prev_value": 0}
    t0 = time.time()
    _batch_fields = {}
    if isinstance(batch, dict):
        _batch_fields = {
            k: batch.get(k)
            for k in ("batch_id", "batch_index", "batch_total")
            if batch.get(k) not in (None, "")
        }

    try:
        await _emit_job_status(emitter, "正在提交到 ComfyUI…")
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(f"{COMFY}/prompt", json={"prompt": workflow, "client_id": client_id})
            if r.status_code != 200:
                await _emit_job_status(emitter, f"ComfyUI 拒收（{r.status_code}）", done=True)
                return {"error": f"ComfyUI 拒收（{r.status_code}）：{r.text[:600]}"}
            pid = r.json().get("prompt_id")
            _archive_workflow(workflow, pid, kind)
            _tile_fields = {"tile_total": tile_total, "tile_index": 1 if tile_total > 1 else 0} if tile_total > 0 else {}
            _write_job(
                pid,
                kind=kind,
                client_id=client_id,
                status="queued",
                submitted_at=t0,
                timeout=timeout,
                **_batch_fields,
                **_tile_fields,
            )

        watcher = asyncio.create_task(_watch_comfy_progress(client_id, pid, state))
        await _emit_job_status(emitter, "已进入 ComfyUI 队列，等待显卡开始处理…")

        async with httpx.AsyncClient(timeout=60) as c:
            while time.time() - t0 < timeout:
                await _sleep(2)
                try:
                    h = (await c.get(f"{COMFY}/history/{pid}")).json()
                except Exception:
                    continue
                if pid in h:
                    entry = h[pid]
                    st = entry.get("status") or {}
                    if st.get("status_str") == "error":
                        msgs = st.get("messages") or []
                        detail = str(msgs)[:600]
                        _write_job(pid, status="error", error=detail, seconds=round(time.time() - t0, 1))
                        await _emit_job_status(emitter, "ComfyUI 执行报错", done=True)
                        return {"error": f"ComfyUI 执行报错：{detail}"}

                    images = []
                    for out in (entry.get("outputs") or {}).values():
                        for img in out.get("images", []) or []:
                            q = (
                                f"filename={img['filename']}"
                                f"&subfolder={img.get('subfolder', '')}"
                                f"&type={img.get('type', 'output')}"
                            )
                            images.append(
                                {
                                    "name": img["filename"],
                                    "url": f"{COMFY}/view?{q}",
                                    "bytes": 0,
                                    "prompt_id": pid,
                                    "batch_id": pid,
                                    # 成品图就在本地 output 目录，回传时直接读文件，
                                    # 少一次 http 回环下载（每张 1.28 MB、多图串行更明显）。
                                    "path": os.path.join(
                                        OUT_ROOT,
                                        str(img.get("subfolder") or ""),
                                        str(img["filename"]),
                                    )
                                    if str(img.get("type", "output")) == "output"
                                    else "",
                                }
                            )
                    seconds = round(time.time() - t0, 1)
                    _write_job(pid, status="success", seconds=seconds, image_count=len(images))
                    await _emit_job_status(emitter, f"出图完成，用时 {seconds} 秒，正在放回对话…", done=True)
                    return {"images": images, "seconds": seconds, "prompt_id": pid}

        _write_job(pid, status="timeout", seconds=round(time.time() - t0, 1))
        await _emit_job_status(
            emitter,
            f"等待超过 {int(timeout)} 秒；任务号 {pid}。若 ComfyUI 稍后完成，图片仍会进入图库。",
            done=True,
        )
        return {
            "error": f"等了 {int(timeout)} 秒还没出结果，ComfyUI 可能卡住了。",
            "prompt_id": pid,
        }
    except asyncio.CancelledError:
        if pid:
            _write_job(pid, status="cancelling")
            try:
                async with httpx.AsyncClient(timeout=10) as cancel_client:
                    action = await _cancel_comfy_job(cancel_client, pid)
                _write_job(pid, status="cancelled", cancel_action=action)
            except Exception:
                _write_job(pid, status="cancel_failed")
        await _emit_job_status(emitter, "已请求停止当前 ComfyUI 任务。", done=True)
        raise
    finally:
        state["stop"] = True
        # 任务收尾看一眼占用：超过高水位（默认 19GB）才让 ComfyUI 卸缓存，
        # 普通出图留着模型下次快 5~8 秒；Kroma 那种 22GB 峰值才需要救场。
        _schedule_free_vram()
        if watcher is not None:
            watcher.cancel()
            try:
                await watcher
            except (asyncio.CancelledError, Exception):
                pass


# ── 显存紧张时让 ComfyUI 吐回缓存 ────────────────────────────────
# 24GB 卡上的验证分布：文字模型（--cpu-moe 常驻）约 5GB、ComfyUI 空闲约 5.8GB、
# 桌面约 1.7GB。普通出图峰值 14~15GB，余量够，两个模型本来就该同时待着，别卸。
# 但 Kroma-OPD 这种 13GB 底模 + 编码器的活峰值能到 22GB 以上，这时文字模型会被
# Windows 挤到系统内存，回复要等两分钟甚至空回。所以只在跑完发现占用过高时才卸：
#   COMFY_AUTO_FREE=auto（默认，按阈值判断）/ =1 每次都卸 / =0 从不卸
AUTO_FREE_VRAM = os.environ.get("COMFY_AUTO_FREE", "auto")
_FREE_HIGH_WATER = int(os.environ.get("COMFY_FREE_ABOVE_MIB", "19000"))
_FREE_TASK = {"task": None}


def _gpu_used_mib() -> int:
    try:
        out = subprocess.run(
            [r"C:\Windows\System32\nvidia-smi.exe", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=8,
        ).stdout.strip().splitlines()
        return int(out[0].strip())
    except Exception:
        return -1


def _log_vram(used: int, act: str) -> None:
    """把「跑完时的占用 + 有没有卸」记一行，调阈值时看这个文件就够了。"""
    try:
        path = JOB_DIR / "vram.log"
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{used}\t{act}\t{_FREE_HIGH_WATER}\n")
    except Exception:
        pass


async def _release_vram(delay: float = 2.0) -> None:
    await asyncio.sleep(delay)
    mode = str(AUTO_FREE_VRAM).lower()
    if mode in ("0", "false", "no"):
        return
    used = _gpu_used_mib()
    if mode in ("1", "true", "yes", "on"):
        pass
    else:
        if used < 0 or used < _FREE_HIGH_WATER:
            _log_vram(used, "keep")
            return
    _log_vram(used, "free")
    try:
        async with httpx.AsyncClient(timeout=6) as c:
            await c.post(
                f"{COMFY}/free",
                json={"unload_models": True, "free_memory": True},
            )
    except Exception:
        pass


def _schedule_free_vram(delay: float = 2.0) -> None:
    if str(AUTO_FREE_VRAM).lower() in ("0", "false", "no"):
        return
    old = _FREE_TASK.get("task")
    if old is not None and not old.done():
        old.cancel()
    try:
        _FREE_TASK["task"] = asyncio.create_task(_release_vram(delay))
    except RuntimeError:
        _FREE_TASK["task"] = None


async def _sleep(sec: float):
    import asyncio

    await asyncio.sleep(sec)


ENTRY_LABELS = {
    "draw": "从零生成",
    "img2img": "按这张重画",
    "inpaint": "局部重绘",
    "upscale": "放大",
    "controlnet": "ControlNet 控形",
    "workflow": "自定义工作流",
}

WORKFLOW_ARCHIVE_DIR = Path(
    os.environ.get("COMFY_WORKFLOW_ARCHIVE_DIR")
    or _pp("workflows_used_dir")
    or _proj("out", "workflows_used")
)
WORKFLOW_ARCHIVE_KEEP = 600


def _archive_workflow(workflow: dict, pid: str, kind: str = "image") -> None:
    """每次提交给 ComfyUI 的工作流存一份到 out/workflows_used/。

    以前工作流只在内存和 PNG 里，ComfyUI 一重启 /history 就清空，对话记录里也不好取。
    这里按 prompt_id 一提交一个文件（<时间>_<prompt_id>.json，内容含 kind 与工作流本体），
    超过 WORKFLOW_ARCHIVE_KEEP 个时删最旧的，避免无限堆积。
    """
    if not pid:
        return
    try:
        WORKFLOW_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        path = WORKFLOW_ARCHIVE_DIR / f"{time.strftime('%Y%m%d_%H%M%S')}_{pid}.json"
        if path.exists():
            return
        path.write_text(
            json.dumps(
                {
                    "prompt_id": pid,
                    "kind": str(kind or "image"),
                    "at": round(time.time(), 1),
                    "workflow": workflow,
                },
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )
        olds = sorted(WORKFLOW_ARCHIVE_DIR.glob("*.json"))
        for old in olds[:-WORKFLOW_ARCHIVE_KEEP]:
            try:
                old.unlink()
            except Exception:
                pass
    except Exception:
        pass


async def _run_batch_workflows(build_wf, seeds, snapshot_for=None) -> dict:
    """一批多图改为每张单独提交（batch=1、各自真实种子）。

    返回 {"images": [...], "seconds": 总秒数, "batch_id": 首批 prompt_id}；
    出错时返回 {"error": "...", "images": 已完成图片, ...}，已完成的图片不会丢。
    每张图保留自己的 prompt_id（工作流归档/收藏夹能精确回溯），同时共用同一个
    batch_id 让画廊仍把它们归为同一批。
    """
    import copy

    emitter = _JOB_EMITTER.get()
    all_images = []
    total_seconds = 0.0
    batch_id = ""
    total = len(seeds)
    # 给这批任务一个自己的标识，写进每条任务记录。
    # 前端靠它认出"这还是同一批"，第 1 张完成时不收进度条，只把文案改成第 2/3 张。
    job_batch_id = "b" + uuid.uuid4().hex[:12] if total > 1 else ""
    for idx, seed_i in enumerate(seeds):
        if total > 1:
            await _emit_job_status(
                emitter, f"本批第 {idx + 1}/{total} 张（种子 {seed_i}）：正在排队出图…"
            )
        try:
            wf = build_wf(seed_i)
        except Exception as e:
            return {
                "error": f"本批第 {idx + 1} 张（种子 {seed_i}）工作流没拼起来：{e}",
                "images": all_images,
                "seconds": round(total_seconds, 1),
                "batch_id": batch_id,
                "succeeded": len(all_images),
            }
        res = await _submit_and_wait(
            wf,
            batch={
                "batch_id": job_batch_id,
                "batch_index": idx + 1,
                "batch_total": total,
            },
        )
        if "error" in res:
            return {
                "error": f"本批第 {idx + 1}/{total} 张（种子 {seed_i}）失败：{res['error']}",
                "images": all_images,
                "seconds": round(total_seconds, 1),
                "batch_id": batch_id,
                "succeeded": len(all_images),
            }
        imgs = res.get("images") or []
        pid = str(res.get("prompt_id") or "")
        if pid and not batch_id:
            batch_id = pid
        snap = snapshot_for(seed_i, idx + 1) if snapshot_for else None
        for im in imgs:
            im["seed"] = seed_i
            im["seed_index"] = idx + 1
            im["batch_id"] = batch_id or pid or im.get("batch_id") or ""
            if snap is not None:
                im["panel_snapshot"] = copy.deepcopy(snap)
        all_images.extend(imgs)
        try:
            total_seconds += float(res.get("seconds") or 0)
        except (TypeError, ValueError):
            pass
    return {
        "images": all_images,
        "seconds": round(total_seconds, 1),
        "batch_id": batch_id,
    }


def _panel_snapshot(panel: dict, style_plan: dict, face_plan: dict, char_plan: dict,
                    ckpt: str, loras: list, seed, batch_size, hires_scale,
                    hires_mode: str = "", entry: str = "draw", notes=None,
                    prompt_cn: str = "", batch_seed=None, batch_index: int = 1,
                    batch_seed_mode: str = "") -> dict:
    """/这次出图实际用了哪些面板参数，写进图片的 file.meta。

    面板参数以前只在请求头里，图存下来就丢了，详情页只能让人从提示词猜。
    这里按"实际生效值"记录（含降级后的档位），并标出哪一档用了用户自改词。
    编辑类入口（图生图/局部重绘/放大/控形/自定义工作流）不注入档位词，
    用 entry 标明入口并把三档记成「未注入」，避免详情页误报成"自动"。
    """
    p = panel or {}
    _no_level = bool(entry) and entry != "draw"
    rl = "" if _no_level else str(style_plan.get("level") or "")
    fl = "" if _no_level else str(face_plan.get("level") or "")
    cm = "" if _no_level else str(char_plan.get("mode") or "")
    _rp, _rn, r_custom = _level_word_override(p, "render", rl) if rl else (None, None, False)
    _fp, _fn, f_custom = _level_word_override(p, "face", fl) if fl else (None, None, False)
    mode_labels = {"latent": "潜空间放大", "pixel": "4× 像素超分", "refine": "细化放大（分块）", "tiled": "细化放大（分块）", "lanczos": "像素放大", "": "不放大"}
    try:
        # 优先用本次真正注入的词；拿不到才按空提示词兜底推算。
        _inj = p.get("_last_triggers")
        if _inj is None:
            _inj = _panel_trigger_words(loras, p, "")
        triggers = sorted({str(t) for t in _inj if str(t).strip()})
    except Exception:
        triggers = []
    try:
        _fneg = p.get("_last_fixed_negative")
        if _fneg is None:
            _fneg = ", ".join(str(x) for x in _panel_negative_words(loras, p, ""))
        fixed_neg = _fneg
    except Exception:
        fixed_neg = ""
    preset = str(p.get("preset") or p.get("preset_name") or p.get("presetName") or "").strip()
    _notes = [str(x) for x in (notes if notes is not None else (p.get("_notes") or []))]
    return {
        "v": "",
        "entry": str(entry or "draw"),
        "entry_label": ENTRY_LABELS.get(str(entry or "draw"), str(entry or "draw")),
        "realism_on": False if _no_level else p.get("realism_on") is not False,
        "render_level": rl or ("none" if _no_level else "auto"),
        "render_label": RENDER_LEVEL_LABELS.get(rl, "自动") if rl else ("未注入（编辑入口）" if _no_level else "自动"),
        "render_level_requested": str(p.get("render_level") or p.get("renderLevel") or "auto"),
        "render_custom": bool(r_custom),
        "face_level": fl or ("none" if _no_level else "auto"),
        "face_label": FACE_LEVEL_LABELS.get(fl, "自动") if fl else ("未注入（编辑入口）" if _no_level else "自动"),
        "face_level_requested": str(p.get("face_level") or p.get("faceLevel") or "auto"),
        "face_custom": bool(f_custom),
        "character_mode": cm or ("none" if _no_level else "auto"),
        "character_label": CHARACTER_LABELS.get(cm, "自动") if cm else ("未注入（编辑入口）" if _no_level else "自动"),
        "hires_mode": str(hires_mode or ""),
        "hires_mode_label": mode_labels.get(str(hires_mode or ""), str(hires_mode or "")),
        "hires_scale": round(float(hires_scale or 1), 3),
        "batch_size": int(batch_size or 1),
        "seed": int(seed) if str(seed).lstrip("-").isdigit() else seed,
        # 每张图存自己的真实种子，并记下它在批次里的序号与起始种子，
        # 详情页显示「本张种子」，任意一张都能用这个种子单张复现。
        "batch_seed": int(batch_seed) if str(batch_seed).lstrip("-").isdigit() else (int(seed) if str(seed).lstrip("-").isdigit() else seed),
        "batch_index": int(batch_index or 1),
        "batch_seed_mode": str(batch_seed_mode or ("random" if p.get("random_seed") is not False else "fixed")),
        "random_seed": p.get("random_seed") is not False,
        "base": str(ckpt or ""),
        "loras": [{"name": str(n), "weight": w} for n, w in (loras or [])],
        "trigger_words": triggers,
        "fixed_negative": fixed_neg,
        "preset": preset,
        "notes": _notes,
        # 模型写的一句中文摘要，随图保存，供对话里「提示词」浮层展示，
        # 这样回复里不用再复述整套提示词。
        "prompt_cn": str(prompt_cn or "").strip()[:200],
        "at": round(time.time(), 1),
    }


async def _to_panel_file(img: dict, request, user, chat_id, message_id, panel_snapshot=None) -> dict:
    """把 ComfyUI 的图搬进面板自己的文件存储，返回同源 URL。
    ComfyUI 的 /view 地址是跨端口的，前端渲染不出来（会显示占位符），必须落到 /api/v1/files/<id>/content。"""
    fallback = {"type": "image", "url": img["url"], "name": img["name"]}
    if request is None or user is None:
        return fallback
    try:
        from open_webui.models.users import UserModel
        from open_webui.routers.images import upload_image

        # 能拿到本地 output 路径就直接读，省掉 8188 的一次回环下载；
        # 读不到（路径不存在/权限问题）再退回原来的 HTTP 取图。
        data = b""
        _p = str(img.get("path") or "")
        if _p and os.path.isfile(_p):
            try:
                with open(_p, "rb") as fh:
                    data = fh.read()
            except Exception:
                data = b""
        if not data:
            async with httpx.AsyncClient(timeout=120) as c:
                r = await c.get(img["url"])
                r.raise_for_status()
                data = r.content

        um = user if not isinstance(user, dict) else UserModel(**user)
        metadata = {"chat_id": chat_id, "message_id": message_id}
        batch_id = img.get("batch_id") or img.get("prompt_id")
        if batch_id:
            metadata["batch_id"] = batch_id
        snap = img.get("panel_snapshot") or panel_snapshot
        if snap:
            metadata["panel"] = snap
            metadata["prompt_id"] = img.get("prompt_id") or batch_id
        _, info = await upload_image(
            request,
            data,
            "image/png",
            metadata,
            um,
            name=img["name"].rsplit(".", 1)[0],
        )
        if info.get("url"):
            return {"type": "image", **info}
    except Exception:
        pass
    return fallback


async def _emit_images(
    images: list,
    __event_emitter__=None,
    __chat_id__: str = None,
    __message_id__: str = None,
    __request__=None,
    __user__=None,
    panel_snapshot=None,
):
    if not images:
        return
    # 同一次 emit 出来的图必须落同一个 batch_id，否则右栏会把「小图 + 原尺寸成稿」拆成两批。
    # 有的图是 ComfyUI 结果（自带 batch_id），有的是我们自己合成的（没有），这里统一补一个共享 id。
    _shared_bid = ""
    for _i in images:
        _shared_bid = _i.get("batch_id") or _i.get("prompt_id") or ""
        if _shared_bid:
            break
    if not _shared_bid:
        _shared_bid = str(__message_id__ or "")
    if _shared_bid:
        for _i in images:
            if not (_i.get("batch_id") or _i.get("prompt_id")):
                _i["batch_id"] = _shared_bid
    # 多张图并发回传（原来逐张 await，4 张就要串 4 次读写）。
    # 限 3 路并发，避免一次打满磁盘和上传通道；gather 保序，files 顺序与出图一致。
    _sem = asyncio.Semaphore(3)

    async def _one(_i):
        async with _sem:
            return await _to_panel_file(
                _i, __request__, __user__, __chat_id__, __message_id__, panel_snapshot
            )

    # 某一张失败只降级那一张到 ComfyUI 原址，不影响同批其它图。
    _res = await asyncio.gather(*[_one(i) for i in images], return_exceptions=True)
    files = []
    for _i, _r in zip(images, _res):
        if isinstance(_r, BaseException) or not _r:
            files.append({"type": "image", "url": _i["url"], "name": _i["name"]})
        else:
            files.append(_r)
    #   关键：batch_id 直接写进 message.files 条目。
    # 画廊 chat_images() 先读 f["batch_id"]，再看 file 表的 meta；上传时那条 metadata 在部分情况下
    # 不会落进 meta（验证合成的 _full.png 就丢了），写在这里才是稳的，右栏才能把两张并成一批。
    if _shared_bid:
        for _f in files:
            if isinstance(_f, dict) and not (_f.get("batch_id") or _f.get("prompt_id")):
                _f["batch_id"] = _shared_bid
    if __event_emitter__:
        try:
            await __event_emitter__({"type": "chat:message:files", "data": {"files": files}})
        except Exception:
            pass
    # 落库，刷新后图还在
    try:
        from open_webui.models.chats import Chats

        if __chat_id__ and __message_id__:
            await Chats.add_message_files_by_id_and_message_id(__chat_id__, __message_id__, files)
    except Exception:
        pass


# ---------------------------------------------------------------- 对外工具


def _is_sd15(ckpt: str) -> bool:
    n = (ckpt or "").lower()
    return any(k in n for k in ("anything", "sd15", "sd1.5", "v1-5", "animefull", "counterfeit"))


def _fit_sd15(w: int, h: int, cap: int = 896) -> tuple:
    """SD1.5 系模型超过 ~900px 就会出双头/糊脸，按比例缩到 cap 以内，保持长宽比并对齐 64。"""
    m = max(w, h)
    if m <= cap:
        return w, h
    k = cap / m
    nw, nh = int(w * k) // 64 * 64, int(h * k) // 64 * 64
    return max(512, nw), max(512, nh)


def _snap_size(v: int, step: int, min_v: int = 256, max_v: int = 4096) -> int:
    """把用户在面板里选择的原始宽高吸附到对应架构要求的步长。"""
    try:
        n = int(round(float(v)))
    except (TypeError, ValueError):
        n = min_v
    n = max(min_v, min(max_v, n))
    return max(step, int(round(n / step)) * step)


def _size_alignment(family: str, ckpt: str = "") -> int:
    if family in ("moss", "anima"):
        return 16
    if family == "sd15" or _is_sd15(ckpt):
        return 64
    # SDXL / Illustrious / NoobAI 与常见 VAE 都能稳定接受 32 对齐。
    return 32


def _panel_positive_int(panel: dict, key: str) -> int:
    try:
        value = int((panel or {}).get(key) or 0)
        return value if value > 0 else 0
    except (TypeError, ValueError):
        return 0


def _preserve_source_params_requested(user_text: str) -> bool:
    """用户明确要复现/重出某张图时，保留工具从原图元数据拿到的尺寸与底模。"""
    text = str(user_text or "")
    markers = (
        "【基于这张重出】", "基于这张重出", "按这张重出", "同参数重出",
        "相同参数重出", "同一参数重出", "按原参数重出", "复刻这张",
        # 图自带参数，用户口头也常这么说
        "用这张的参数", "按这张的参数", "拿这张的参数", "这张图的参数",
        "用图里的参数", "照这张的参数", "按原图参数", "原参数重出",
    )
    return any(x in text for x in markers)


def _user_explicit_size_request(user_text: str) -> bool:
    """判断尺寸是不是用户本轮原话要求的，而不是模型从旧图元数据推断的。"""
    text = str(user_text or "")
    if not text:
        return False
    if re.search(r"\d{3,4}\s*(?:x|×|\*|X)\s*\d{3,4}", text):
        return True
    if re.search(r"(?:宽|宽度|width)\s*[:：]?\s*\d{3,4}", text, re.IGNORECASE):
        return True
    if re.search(r"(?:高|高度|height)\s*[:：]?\s*\d{3,4}", text, re.IGNORECASE):
        return True
    if re.search(r"\b\d{1,2}\s*[:：]\s*\d{1,2}\b", text):
        return True
    return bool(re.search(
        r"竖图|竖版|竖向|纵向|横图|横版|横向|方图|正方形|"
        r"portrait|landscape|square",
        text, re.IGNORECASE,
    ))


def _user_explicit_hires_request(user_text: str) -> bool:
    text = str(user_text or "")
    if not text:
        return False
    if re.search(r"不要放大|别放大|无需放大|不用放大|不放大|原尺寸", text):
        return True
    return bool(re.search(
        r"放大\s*(?:到|至)?\s*[2-4](?:\.\d+)?\s*(?:倍|x|X)|"
        r"[2-4](?:\.\d+)?\s*(?:倍|x|X)\s*放大|"
        r"高清放大|二次放大|upscale|hires",
        text, re.IGNORECASE,
    ))


def _resolve_draw_hires(hires_arg, panel: dict, user_text: str = "", preserve_source: bool = False):
    # 面板发上来的是驼峰 hiresScale，这里必须兼容两种写法，否则面板的放大倍率永远读成 1×。
    _panel_hires_raw = (panel or {}).get("hires_scale")
    if _panel_hires_raw in (None, ""):
        _panel_hires_raw = (panel or {}).get("hiresScale")
    try:
        panel_hires = float(_panel_hires_raw) if _panel_hires_raw not in (None, "") else 1.0
    except (TypeError, ValueError):
        panel_hires = 1.0
    panel_hires = max(1.0, min(4.0, panel_hires))

    try:
        hires_value = float(hires_arg)
    except (TypeError, ValueError):
        hires_value = -1.0

    explicit = preserve_source or _user_explicit_hires_request(user_text)
    note = ""
    if hires_value < 0:
        hires_value = panel_hires
    elif panel_hires > 1.001 and not explicit and abs(hires_value - panel_hires) > 0.01:
        note = (
            f"二次放大已按输入栏固定为 {panel_hires:g}×，"
            f"忽略模型推断的 {hires_value:g}×；要改放大倍率请调整底部「出图参数」。"
        )
        hires_value = panel_hires
    return max(1.0, min(4.0, hires_value)), note


def _resolve_draw_dimensions(width_arg, height_arg, panel: dict, user_text: str = ""):
    """面板尺寸优先；只有用户本轮明确给了尺寸/构图方向，或要求同参数重出时才放行模型参数。"""
    panel_width = _panel_positive_int(panel, "width")
    panel_height = _panel_positive_int(panel, "height")
    try:
        width_arg = int(width_arg)
        height_arg = int(height_arg)
    except (TypeError, ValueError):
        width_arg = height_arg = 0

    preserve_source = _preserve_source_params_requested(user_text)
    explicit_user_size = _user_explicit_size_request(user_text)
    forced_to_panel = False
    note = ""

    if (
        panel_width > 0 and panel_height > 0
        and not preserve_source and not explicit_user_size
        and (width_arg > 0 or height_arg > 0)
        and (width_arg != panel_width or height_arg != panel_height)
    ):
        note = (
            f"尺寸已按输入栏固定为 {panel_width}×{panel_height}，"
            f"忽略模型从旧元数据/默认值推断的 {max(0, width_arg)}×{max(0, height_arg)}；"
            "要改尺寸请调整底部「出图参数」。"
        )
        width_arg = height_arg = 0
        forced_to_panel = True

    panel_size_explicit = (
        forced_to_panel
        or (width_arg <= 0 and height_arg <= 0 and panel_width > 0 and panel_height > 0)
    )
    width = width_arg if width_arg > 0 else (panel_width or 1216)
    height = height_arg if height_arg > 0 else (panel_height or 832)
    return width, height, panel_size_explicit, note


def _strip_image_count_terms(text: str) -> str:
    """删掉“2 images / 两张图 / 分屏 / diptych”这类张数词。

    用户说“图片数：2张”时，小模型会把 “2 images” 直接写进正向提示词；
    扩散模型会照字面画成一张左右分屏的双联画（每张成品里出现两个小图、中间一道硬缝）。
    张数只该走 batch_size，绝不能进提示词。
    """
    import re

    pattern = re.compile(
        r"^(?:a\s+|an\s+)?(?:two|three|four|2|3|4|multiple|several|double|multi)\s+"
        r"(?:images?|pics?|pictures?|panels?|frames?|views?|shots?|scenes?|grids?)\b"
        r"|^(?:diptych|triptych|collage|split[\s_-]*(?:screen|view|image|panel)s?"
        r"|side[\s_-]*by[\s_-]*side|image[\s_-]*grid|photo[\s_-]*grid"
        r"|two[\s_-]*panels?|multiple[\s_-]*views?|two[\s_-]*different[\s_-]*images?)\b"
        r"|^(?:两张|两幅|双联|两格|分屏|拼图|多图|多个画面|多张)",
        re.IGNORECASE,
    )
    kept = []
    for raw in str(text or "").split(","):
        tag = " ".join(raw.strip().split())
        if not tag:
            continue
        if pattern.search(tag.strip(" .;")):
            continue
        kept.append(tag)
    return ", ".join(kept)


def clean_tags(text: str, limit: int = 60) -> str:
    """把提示词拆成标签去重（大小写不敏感、保序），防止模型把同义词刷十几遍。"""
    parts = []
    for raw in str(text).replace("\n", ",").split(","):
        t = " ".join(raw.strip().split())
        if t:
            parts.append(t)
    seen, out = set(), []
    for t in parts:
        k = t.lower().strip(" .;")
        if k and k not in seen:
            seen.add(k)
            out.append(t)
    if len(out) > limit:
        out = out[:limit]
    return _strip_image_count_terms(", ".join(out))


# ---- 本地 Danbooru tag 词典（tools/tagdict.py）：只做确定性查表归一，模型全程看不见这张表 ----
TAGDICT_PATH = _pp("tagdict_path") or _proj("tools", "tagdict.py")


def _tagdict_module():
    """懒加载 tools/tagdict.py，挂进 sys.modules：整个 Open WebUI 进程只加载一次表，之后查表是字典 O(1)。"""
    import importlib.util
    import sys

    mod = sys.modules.get("comfy_tagdict")
    if mod is not None:
        return mod
    if not os.path.exists(TAGDICT_PATH):
        return None
    try:
        spec = importlib.util.spec_from_file_location("comfy_tagdict", TAGDICT_PATH)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["comfy_tagdict"] = mod
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        sys.modules.pop("comfy_tagdict", None)
        return None


def _tagdict_normalize(prompt: str) -> str:
    """别名归一：只改命中词典的 tag 段（qipao→china_dress、long hair→long_hair），
    自然语言片段与权重括号原样保留；表缺失或任何异常都回退原文，绝不拦出图。"""
    try:
        mod = _tagdict_module()
        if mod is None:
            return prompt
        return mod.normalize_prompt(prompt)
    except Exception:
        return prompt


async def list_assets() -> str:
    """列出本地可用底模、LoRA、采样器、调度器、放大算法。不确定模型/LoRA 准确文件名时先调它。
    
    :return: 可用清单"""
    try:
        a = _load_assets()
    except Exception as e:
        return f"读不到 ComfyUI 的模型清单（{e}），先确认 ComfyUI 开着。"

    lines = ["底模（checkpoint）："]
    lines += [f"{i+1}. {x}" for i, x in enumerate(a["checkpoints"])]
    lines += ["", "LoRA："]
    lines += [f"{i+1}. {x}" for i, x in enumerate(a["loras"])]

    bound_notes = []
    for lora_name in a["loras"]:
        note = _usage_note(lora_name)
        if note:
            bound_notes.append(_format_usage_note(lora_name, note, full=True))
    if bound_notes:
        lines += ["", "LoRA 作者绑定用法（调用对应 LoRA 时必须遵守）："]
        lines += bound_notes

    lines += ["", "采样器：" + ", ".join(a["samplers"])]
    lines += ["调度器：" + ", ".join(a["schedulers"])]
    lines += ["放大算法：" + ", ".join(a["upscale_methods"])]
    if a.get("diffusion_models"):
        lines += ["", "独立 DiT 扩散模型（UNETLoader，如 MOSS/FLUX/Qwen 系）："]
        lines += [f"{i+1}. {x}" for i, x in enumerate(a["diffusion_models"])]
    if a.get("text_encoders"):
        lines += ["", "独立文本编码器（CLIPLoader）："]
        lines += [f"{i+1}. {x}" for i, x in enumerate(a["text_encoders"])]
    lines += [
        "",
        f"兜底底模（仅面板没选、模型也没指定时才用）：{DEFAULT_CKPT}",
        f"兜底 LoRA（仅面板没选、模型也没指定时才用）：{DEFAULT_LORA}",
        "重要：输入栏「绘图模型」里的底模 / LoRA 是硬设定，工具会强制按面板执行；"
        "面板选了「本次不用 LoRA」时一定会丢掉任何 LoRA 参数。不要把上面这套兜底当成“默认配方”写进回复。",
    ]

    try:
        info = _object_info()
        cn = _enum(info, "ControlNetLoader", "control_net_name")
        up = _enum(info, "UpscaleModelLoader", "model_name")
        ip = _enum(info, "IPAdapterModelLoader", "ipadapter_file")
        inpaint_cn = [x for x in cn if "inpaint" in x.lower()]
        lines += ["", "ControlNet 全量："]
        lines += [f"{i+1}. {x}" for i, x in enumerate(cn)] or ["无"]
        lines += [
            "",
            "局部重绘专用 inpaint ControlNet："
            + ("、".join(inpaint_cn) if inpaint_cn else "无（inpaint 走经典遮罩采样）"),
        ]
        lines += ["（SD1.5 的 control_v11* 只能配 SD1.5 底模；NoobAI/Illustrious/SDXL 的 inpaint CN 配 SDXL 底模，inpaint 工具会自动选）"]
        lines += ["", "ESRGAN 类放大模型：" + ("、".join(up) if up else "无（放大走潜空间，见 upscale_image）")]
        lines += ["IPAdapter 锁脸模型：" + ("、".join(ip) if ip else "无（没装，锁脸暂时做不了）")]
        cv = _enum(info, "CLIPVisionLoader", "clip_name")
        lines += ["CLIP Vision（IPAdapter 必需）：" + ("、".join(cv) if cv else "无")]
        ok = [k for k in ("openpose", "depth", "softedge", "lineart") if _aux_ready(k)]
        lines += [
            "标注模型（决定 ControlNet 能否用真预处理）："
            + ("、".join(ok) if ok else "无（都在用本地近似算法）")
        ]
    except Exception as e:
        lines += ["", f"（ControlNet / 放大模型清单没读到：{e}）"]
    return "\n".join(lines)


def _edit_source_image(chat_id: str = None):
    """改图语境：取用户本条消息点名的那张图及其元数据。

    它不改用户面板选择，只用来做两件事 ——
    ① 本次没指定 LoRA 时把源图那套沿用过来（LoRA 决定画风，是“其他都不动”里最容易漂的一项）；
    ② 核对底模 / LoRA / 采样 / 尺寸，把不一致的地方说出来，不把换了画风说成“没动”。
    """
    want = _file_from_last_user(chat_id)
    if not want:
        return None
    got = _last_chat_file(chat_id, want)
    if not got or not got[2] or not os.path.isfile(got[2]):
        return None
    try:
        pos, neg, ks = _wf_prompt_texts(_png_workflow(got[2]))
    except Exception:
        return None
    return {"name": got[1] or got[0], "path": got[2], "pos": pos, "neg": neg, "ks": ks or {}}


def _lora_base_map(names) -> dict:
    """把 'Ani30…(x).safetensors(1.0)' / 'a.safetensors' 归一成 {小写基名: 显示名}。"""
    out = {}
    for raw in names or []:
        s = str(raw or "").strip()
        if not s:
            continue
        if s.endswith(")") and "(" in s:
            s = s.rsplit("(", 1)[0]
        base = os.path.basename(s).strip()
        key = os.path.splitext(base)[0].strip().lower()
        if key and key not in out:
            out[key] = base
    return out


def _lora_base_set(names) -> set:
    return set(_lora_base_map(names).keys())


def _src_lora_requests(src: dict) -> list:
    """把源图元数据里的 LoRA 还原成 [(文件名, 权重)]。"""
    out = []
    for raw in (src or {}).get("ks", {}).get("loras") or []:
        s = str(raw or "").strip()
        if not s:
            continue
        weight = -1.0
        if s.endswith(")") and "(" in s:
            head, tail = s.rsplit("(", 1)
            try:
                weight = float(tail.rstrip(")"))
            except ValueError:
                weight = -1.0
            s = head
        s = os.path.basename(s).strip()
        if s:
            out.append((s, weight))
    return out


def _edit_diff_notes(src, ckpt, loras, steps, cfg, sampler, scheduler, width, height) -> list:
    """列出本次出图与原图不一致的项，写进设置说明里。"""
    notes = []
    if not isinstance(src, dict):
        return notes
    ks = src.get("ks") or {}

    src_ckpt = os.path.splitext(os.path.basename(str(ks.get("ckpt") or "")))[0].lower()
    now_ckpt = os.path.splitext(os.path.basename(str(ckpt or "")))[0].lower()
    if src_ckpt and now_ckpt and src_ckpt != now_ckpt:
        notes.append(f"底模与原图不同（原图 {ks.get('ckpt')}，本次 {ckpt}），画风会跟着变")

    src_map = _lora_base_map(ks.get("loras"))
    now_map = _lora_base_map([n for n, _ in (loras or [])])
    if set(src_map) != set(now_map):
        bits = []
        only_src = [src_map[k] for k in sorted(set(src_map) - set(now_map))]
        only_now = [now_map[k] for k in sorted(set(now_map) - set(src_map))]
        if only_src:
            bits.append("原图有而本次没有：" + "、".join(only_src))
        if only_now:
            bits.append("本次换成：" + "、".join(only_now))
        notes.append("LoRA 与原图不一致（" + "；".join(bits) + "），画风会和原图不同")

    for key, label, cur in (
        ("steps", "步数", steps),
        ("cfg", "CFG", cfg),
        ("sampler", "采样器", sampler),
        ("scheduler", "调度", scheduler),
    ):
        want_v = ks.get(key)
        if want_v in (None, ""):
            continue
        same = False
        try:
            if key == "cfg":
                same = abs(float(want_v) - float(cur)) < 1e-6
            elif key == "steps":
                same = int(float(want_v)) == int(cur)
            else:
                same = str(want_v).strip().lower() == str(cur).strip().lower()
        except (TypeError, ValueError):
            same = str(want_v).strip().lower() == str(cur).strip().lower()
        if not same:
            sep = " " if label.isascii() else ""
            notes.append(f"{label}{sep}与原图不同（原图 {want_v}，本次 {cur}）")

    size = str(ks.get("size") or "")
    if "x" in size.lower():
        try:
            sw, sh = [int(float(x)) for x in size.lower().split("x", 1)]
            if (sw, sh) != (int(width), int(height)):
                notes.append(f"尺寸与原图不同（原图 {sw}x{sh}，本次 {width}x{height}）")
        except (TypeError, ValueError):
            pass
    return notes


async def recall_last(
    kind: str = "all",
    file: str = "",
    __chat_id__: str = None,
    __user__=None,
) -> str:
    """取回本会话某张图真实用过的参数和提示词原文，用于「在那一版基础上改」。

    数据从图片自身内嵌的 ComfyUI 元数据读取（不是从聊天记录里回忆），逐字准确、不会串行。
    要改某一版时先调用它，拿到正向词原文后在原文上逐字增删，再把完整正向词交给 draw。

    :param kind: all=参数+正反向词（默认）；prompt=只要正反向词；params=只要参数
    :param file: 留空=本会话最后一张出图；也可写文件名（如 gen_00210_.png）或路径，用于指定非最新那张
    :return: 那张图的真实参数与提示词原文
    """
    want = str(file or "").strip()
    if not want:
        # 模型漏填 file 时，从用户消息里的 gen_/inpaint_ 文件名兜底。
        want = _file_from_last_user(__chat_id__)
    got = _last_chat_file(__chat_id__, want)
    if not got:
        if want:
            return (
                "本会话里没找到名为「%s」的图，文件名可在大图详情里看到；"
                "也可以直接说“上一张”让我按最后一张来。" % want
            )
        return "这个会话里还没有出过图，没有可参照的上一版。"
    fid, name, path = got
    if not path or not os.path.isfile(path):
        return (
            "找到了这张图的记录（%s），但原图文件不在本地，读不到它的提示词。"
            "可以按你说的重新描述一张，或者把那张图拖进来。" % (name or fid)
        )
    try:
        wf = _png_workflow(path)
        pos, neg, ks = _wf_prompt_texts(wf)
    except Exception as e:
        return "读取这张图（%s）失败：%s" % (name or fid, e)
    if not pos:
        return "这张图（%s）里没有内嵌提示词元数据，读不到原文。" % (name or fid)

    mode = str(kind or "all").strip().lower()
    head = ("%s 的真实参数" if want else "上一张图 %s 的真实参数") % (name or fid)
    lines = []
    if mode != "prompt":
        bits = []
        if ks.get("ckpt"):
            bits.append("底模 %s" % ks["ckpt"])
        if ks.get("loras"):
            bits.append("LoRA %s" % "、".join(ks["loras"]))
        for key, label in (
            ("steps", "步数"),
            ("cfg", "CFG"),
            ("sampler", "采样器"),
            ("scheduler", "调度"),
            ("seed", "seed"),
            ("size", "尺寸"),
            ("denoise", "重绘幅度"),
        ):
            if key in ks:
                bits.append("%s %s" % (label, ks[key]))
        lines.append("【%s】%s" % (head, " · ".join(bits)))
    if mode != "params":
        lines.append("【正向词原文】\n%s" % pos)
        if neg:
            lines.append("【反向词原文】\n%s" % neg)
        lines.append(
            "要改就基于这份正向词逐字增删（风格词、触发词不要重写），"
            "改完把完整正向词传给 draw；这条回复里不要复述提示词。"
        )
    return "\n\n".join(lines)


@bind_job_emitter
async def draw(
    prompt: str,
    prompt_cn: str = "",
    negative_prompt: str = "",
    checkpoint: str = "",
    loras: str = "",
    width: int = -1,
    height: int = -1,
    steps: int = 0,
    cfg: float = -1.0,
    sampler: str = "",
    scheduler: str = "",
    seed: int = -1,
    batch_size: int = 1,
    batch_mode: str = "near",
    hires_scale: float = -1.0,
    hires_denoise: float = 0.45,
    hires_steps: int = 0,
    hires_method: str = "bislerp",
    quality_tags: str = "",
    save_prefix: str = "nyalia/gen",
    reference_image: str = "",
    reference_weight: float = 0.8,
    reference_preset: str = "",
    __event_emitter__=None,
    __chat_id__: str = None,
    __message_id__: str = None,
    __request__=None,
    __user__=None,
    __files__=None,
) -> str:
    """按参数拼工作流出图，出完自动显示在对话里。checkpoint/loras 含 moss 或 anima 时自动走 DiT 配方（不用 SDXL 放大与 IPAdapter）。
    
    :param prompt: 画面描述，**必须是你转写好的英文**（MOSS/Anima 用英文自然语言，SDXL/SD1.5 用英文标签）。用户说中文时由你理解并扩写成英文，允许补光线/氛围/材质/镜头，不许改主体动作场景；提示词里还留中文会被拒绝下发
        画风要写成材质与笔触，光写流派名对动漫底模几乎没用：油画/印象派 → `oil painting texture, visible brushstrokes, loose brushwork, light and shadow play, plein air painting, canvas texture`（点名画家就加 `claude monet` / `van gogh` / `renoir`）；水彩 → `watercolor, wet-on-wet wash, paper texture, soft bleeding edges`；厚涂 → 再加 `impasto, thick paint strokes`。工具发现画风要求但缺材质词时会自动补一组，你按上面写全就不会重复追加。
        渲染档位（平涂/半厚涂/厚涂动漫/厚涂真人/照片真人）与五官写实度由面板翻译并注入，prompt 里只写画面内容：不写档位词、不写与之相反的词、不写面部解剖词。
    :param prompt_cn: 把最终正向提示词概括成一句通顺中文（60 字内），只用于图片上的「提示词」展示、不参与绘图。正常每次出图都传一句；留空时前端只显示原文
    :param negative_prompt: 负面词，留空用默认
    :param checkpoint: 正常新对话必须留空。输入栏「绘图模型」是强制选择；不要从用户粘贴的旧图元数据、采样器或提示词推断底模名。只有同参数重出/基于原图复现时才传原底模。
    :param loras: 竖线分隔、可带权重（"nyalia:0.9|xx:0.6"）；none 为不用。输入栏选了「本次不用 LoRA」时这里传什么都会被忽略
    :param width: 正常留 -1 跟随输入栏“出图参数”；仅当用户本轮明确给出尺寸/方向时传用户要求值，不要从旧元数据推断，缺省 1216
    :param height: -1 同上，缺省 832
    :param seed: -1 随机；续作旧图时传旧种子
    :param batch_size: 默认 1；漏传但用户原话写了“图片数：N张”时自动兜底。张数只走这个参数，prompt 里绝不能写 “2 images / 两张图 / 分屏”，否则画面会被画成左右拼接的双联图
    :param batch_mode: 一般别传：输入栏「出图参数 → 随机种子」开关优先（默认开＝每张独立随机种子；关＝固定起始种子每张依次 +1）。两种模式每张都是完整单张采样，详情各自记录真实种子。
    :param hires_scale: 正常留 -1 跟随输入栏；仅用户本轮明确指定倍数或明确不放大时覆盖，1.0 不放大
    :param quality_tags: 追加在正向词前的质量词，留空自动；Anima nai5 留空不追加
    :param reference_image: 参考图（锁长相/风格），留空不挂 IPAdapter
    :param reference_weight: 0~1.5，默认 0.8；锁脸 0.8~0.9，借风格 0.5~0.6
    :param reference_preset: IPAdapter 预设，留空自动（有人脸 PLUS FACE，纯风格 PLUS）
    跨架构（Anima/MOSS 与 SDXL/SD1.5）的 LoRA 会被直接拒绝；被拒时把返回里的
    【底模架构】【冲突 LoRA】【拒绝原因】【正确操作】原样转述，不要颠倒归属，也不要说成「该功能不支持」。
    :return: 结果说明"""
    latest_user_text = _latest_chat_user_text(__chat_id__)
    preserve_source_params = _preserve_source_params_requested(latest_user_text)
    # 「图就是参数卡」：先把本轮那张图找出来（路径 / 输入栏附件 / file_id 都认），
    # 再读它 PNG 里内嵌的工作流。这样不管图存在哪、收藏过没有，只要有原图就能复现。
    _src_path, _src_bin, _src_err = _turn_source_image(latest_user_text, __files__, __chat_id__)
    if _src_err and preserve_source_params:
        return _src_err
    _src_card = {}
    try:
        if _src_path:
            _src_card = _png_source_params(_src_path)
        elif _src_bin:
            _src_card = _png_source_params(_src_bin[0])
    except Exception:
        _src_card = {}
    if preserve_source_params and _src_card:
        # 模型没点名底模/LoRA 时，按原图参数卡走（面板仍然优先，除非用户就是要同参数复现）。
        if not str(checkpoint or "").strip() and _src_card.get("checkpoint"):
            checkpoint = _src_card["checkpoint"]
            if not str(loras or "").strip() and _src_card.get("loras"):
                loras = _src_card["loras"]
    checkpoint, loras, panel = _apply_panel_defaults(
        checkpoint,
        loras,
        __request__,
        chat_id=__chat_id__,
        strict_panel_base=True,
        preserve_source_base=preserve_source_params,
    )
    lock_cfg = _lock_config(panel)

    # Krea2 家族单独分流：turbo 走文生图专用链，Kroma-OPD 只改图。
    # 放在英文闸门和 tag 归一之前，是因为 Krea2 的 Qwen3-VL 编码器吃中文自然语言。
    _pre_fam = _family_of(checkpoint, [n for n, _ in _parse_loras(loras)])
    if _pre_fam not in DRAW_ALLOW_FAMILIES:
        return _identity_refuse(_pre_fam)
    if _pre_fam == "krea2":
        return await _krea2_t2i_from_draw(
            prompt, negative_prompt, width, height, seed, batch_size,
            checkpoint, panel, latest_user_text,
            __event_emitter__, __chat_id__, __message_id__, __request__, __user__,
            loras=loras,
        )

    if "【改这张图的局部】" in latest_user_text and "【遮罩】" in latest_user_text:
        return (
            "当前最新请求是圈选局部重绘，不能先调用 draw 整图重画。"
            "请只调用一次 inpaint：image 用【改这张图的局部】后的路径，mask 用【遮罩】后的路径，"
            "并把【柔边范围】传给 feather；若 inpaint 返回架构不支持，直接转告限制，不要改跑 draw。"
        )

    # 张数优先级：模型显式参数 > 用户原话“N张” > 输入栏“图片数量”面板选择。
    batch_size = _resolve_batch_size(batch_size, latest_user_text, panel, maximum=8)
    # 「基于这张重出」刚需条件一致（同种子同参数），不允许被面板张数放大成一批，
    # 否则会和「随机种子」开关叠加成多张不同种子，偏离“复现这张”的目的。
    if "【基于这张重出】" in latest_user_text:
        batch_size = 1
    # 种子兜底 —— 消息带了【旧种子】或指定了某张图，就用那张图自己的种子，
    # 不再指望模型记得把旧种子填进 seed 参数（它漏了就是随机，用户却以为复现了）。
    # 面板的「随机种子」开关只决定多图时每张怎么分配，不会覆盖这里定下来的种子。
    seed, _seed_note = _seed_from_request(latest_user_text, seed)
    # 图是「输入栏附件」时消息里没有路径，_seed_from_request 抓不到种子，
    # 这里从 PNG 参数卡补上（只在同参数复现 / 明确要同种子时生效）。
    if _src_card and _src_card.get("seed", -1) >= 0 and (
        preserve_source_params or _asks_same_seed(latest_user_text)
    ):
        try:
            _cur_seed = int(seed)
        except (TypeError, ValueError):
            _cur_seed = -1
        if _cur_seed < 0:
            seed = _src_card["seed"]
            panel.setdefault("_notes", []).append(
                "【种子】取自这张图 PNG 里记录的 %d。" % int(seed)
            )
    # 用户说「同种子」时，模型常会自己编一个数字塞进 seed（比如拿时间戳凑），
    # 用户以为复现了其实没有。这种数字在消息里找不到依据就当它没给，回到兜底优先级。
    try:
        _model_seed = int(seed)
    except (TypeError, ValueError):
        _model_seed = -1
    if (
        _model_seed >= 0
        and _asks_same_seed(latest_user_text)
        and str(_model_seed) not in str(latest_user_text)
    ):
        seed, _seed_note = _seed_from_request(latest_user_text, -1)
    if _seed_note:
        panel.setdefault("_notes", []).append(_seed_note)
    try:
        _seed_missing = int(seed) < 0
    except (TypeError, ValueError):
        _seed_missing = True
    _same_seed_hint = ""
    if _seed_missing and _asks_same_seed(latest_user_text):
        # 只说一句提示，不替用户改张数、也不拦着不出图：照当前面板设置正常出，
        # 让用户知道这一轮种子是随机的，想要同种子得自己把种子写进消息。
        panel.setdefault("_notes", []).append(
            "希望同种子请在消息内容中输入指定种子，例如「用种子 454304144 再出一张」；"
            "这一轮没有可用种子，已按当前设置照常出图（种子按随机规则）"
        )
        _same_seed_hint = (
            "【原样转述给用户】希望同种子请在消息内容中输入指定种子，"
            "例如「用种子 454304144 再出一张」。\n"
        )
    # 张数走 batch_size，提示词里带 “2 images/两张图” 会被画成左右分屏，这里先洗掉。
    prompt = _strip_image_count_terms(prompt)
    # 中文提示词闸门——理解与转写由对话模型负责，工具只负责拦下中文。
    _blocked = _prompt_needs_english(prompt, panel)
    if _blocked:
        return _blocked
    # 同参数复现时，若模型没写提示词，就用原图 PNG 里记录的那套正反词补上。
    if preserve_source_params and _src_card:
        if not str(prompt or "").strip() and _src_card.get("prompt"):
            prompt = _src_card["prompt"]
            panel.setdefault("_notes", []).append("【提示词】本轮没给描述，已沿用原图 PNG 里记录的正向词。")
        if not str(negative_prompt or "").strip() and _src_card.get("negative"):
            negative_prompt = _src_card["negative"]
    # Danbooru tag 别名归一（只动命中的 tag 段，自然语言原样）
    prompt = _tagdict_normalize(prompt)

    gen_key = _gen_guard_key(
        __chat_id__, "draw", prompt, latest_user_text, str(__message_id__ or "")
    )
    # 同一句话但面板档位/尺寸/LoRA 被改过（比如“真人程度”换档），按新请求处理。
    gen_variant = _gen_variant_sig(
        _panel_selection(__request__), checkpoint, loras, width, height, batch_size
    )
    prev_result = _gen_duplicate_hit(gen_key, gen_variant)
    if prev_result is not None:
        # 先讲清“没有再跑一次”，再附上一轮实际参数，避免模型把回放的旧结果当成又出了一张。
        return GEN_DUPLICATE_NOTICE + (
            "\n\n【本轮已出那张图的实际参数（写总结时照这个来）】\n" + prev_result
            if prev_result
            else ""
        )

    # 放大倍率同样以面板为准；只有用户本轮明确要求其他倍率/不放大，或同参数重出时放行。
    hires_scale, hires_note = _resolve_draw_hires(
        hires_scale, panel, latest_user_text, preserve_source_params
    )
    if hires_note:
        panel.setdefault("_notes", []).append(hires_note)

    width, height, panel_size_explicit, panel_size_note = _resolve_draw_dimensions(
        width, height, panel, latest_user_text
    )
    if panel_size_note:
        panel.setdefault("_notes", []).append(panel_size_note)
    # 同参数复现且用户本轮没点名尺寸 → 用原图 PNG 里写着的那组尺寸。
    if preserve_source_params and _src_card and not _user_explicit_size_request(latest_user_text):
        _cw = int(_src_card.get("width") or 0)
        _ch = int(_src_card.get("height") or 0)
        if _cw > 0 and _ch > 0 and (width, height) != (_cw, _ch):
            width, height = _cw, _ch
            panel.setdefault("_notes", []).append("【尺寸】沿用原图 PNG 里的 %d×%d。" % (_cw, _ch))

    # 张数还要过一道像素预算：尺寸/放大倍率一大，面板允许的 8 张就会压回 3~4 张。
    batch_size, batch_cap_note = _cap_batch_by_pixels(batch_size, width, height, hires_scale)

    # 输入栏「随机种子」开关（面板硬设定）：开＝每张独立随机种子，关＝固定起始种子每张依次 +1；不再走同构图抽奖。
    # 面板没发这个字段时退回后端原有 batch_mode 判断。
    batch_independent, lottery_denoise = _resolve_batch_mode(batch_size, batch_mode, panel)

    try:
        assets = _load_assets()
    except Exception as e:
        return f"连不上 ComfyUI（{COMFY}）：{e}。请先启动 ComfyUI。"

    # LoRA 先解析：LoRA 文件名本身也能判断该走哪套底模架构
    lora_req = _parse_loras(loras)
    if loras and str(loras).strip().lower() in ("none", "no", "无", "不用"):
        lora_req = []

    # 改图时若本次没指定任何 LoRA（面板没选、模型也没传、也没说不用），
    # 就沿用源图那套 ——「其他都不动」里 LoRA 是决定画风的那一项，掉回默认 LoRA 等于偷换画风。
    _src_edit = _edit_source_image(__chat_id__)
    _said_no_lora = str(loras or "").strip().lower() in ("none", "no", "无", "不用")
    if _src_edit and not lora_req and not _said_no_lora:
        _cand = []
        _fam0 = _family_of(checkpoint, [])
        for _n, _w in _src_lora_requests(_src_edit):
            _hit = _pick_lora(_n, assets, _fam0)
            if _hit:
                _cand.append((_hit, _w))
        if _cand:
            lora_req = _cand
            loras = "|".join(_n if _w < 0 else "%s:%s" % (_n, _w) for _n, _w in _cand)
            panel.setdefault("_notes", []).append(
                "本次没指定 LoRA，已沿用原图的 " + _lora_desc(_cand) + "，避免画风漂移"
            )

    family = _family_of(checkpoint, [n for n, _ in lora_req])
    if family == "krea2":
        return _krea2_redirect("文生图")
    if family in ("moss", "anima"):
        if str(reference_image or "").strip() or lock_cfg:
            _note_reject_progress(f"{family.upper()} 不支持人物锁图/参考图，没有出图")
            return (
                f"{family.upper()} 这条新 DiT 链路暂时不能套用 SDXL 的 IPAdapter/FaceID/DWPose 锁图；"
                "请在「模型选择」里切到 Illustrious/NoobAI 等 SDXL 底模后再开人物锁图，"
                "或先使用普通文生图/图生图。"
            )

        dit_loras, unknown = [], []
        for name, w in lora_req:
            hit = _pick_lora(name, assets, family)
            if not hit:
                unknown.append(name)
                continue
            if w < 0:
                w = _lora_default_weight(hit, family)
            dit_loras.append((hit, float(w)))
        if unknown:
            return f"这几个 LoRA 找不到：{'; '.join(unknown)}。可用的是：{'; '.join(assets.get('loras', []))}"

        # 跨架构 LoRA 直接拒绝（SDXL 的 LoRA 挂到 Anima/MOSS 上会加载失败或出废图）。
        _fam_guard = _lora_family_guard(family, dit_loras)
        if _fam_guard:
            return _fam_guard

        usage_warnings = _lora_usage_warnings([n for n, _ in dit_loras])

        # LoRA 作者示范参数：仅在调用方没有显式传该采样字段时采用；多 LoRA 同字段冲突时不猜。
        if int(steps) <= 0:
            val, srcs, conflicts = _resolve_lora_fixed_param(dit_loras, panel, "steps")
            if val:
                steps = int(val)
                panel.setdefault("_notes", []).append(f"采用 LoRA 固定步数 STEPS={steps}（{'、'.join(srcs)}）。")
        if float(cfg) < 0:
            val, srcs, conflicts = _resolve_lora_fixed_param(dit_loras, panel, "cfg")
            if val is not None:
                cfg = float(val)
                panel.setdefault("_notes", []).append(f"采用 LoRA 固定引导系数 CFG={cfg:g}（{'、'.join(srcs)}）。")
        if not str(sampler or "").strip():
            val, srcs, conflicts = _resolve_lora_fixed_param(dit_loras, panel, "sampler")
            if val:
                sampler = str(val)
                panel.setdefault("_notes", []).append(f"采用 LoRA 固定采样器 SAMPLER={sampler}（{'、'.join(srcs)}）。")

        try:
            stack = _resolve_dit_stack(assets, family, checkpoint)
        except Exception as e:
            return str(e)

        # 采样参数：前面已按「当轮显式 > LoRA 固定值」把 steps/cfg/sampler 填好，
        # 这里只按哨兵值（0 / -1 / 空）判断是否仍未指定，再回落到官方配方。
        # 不再用「等于旧签名默认值(30/5/dpmpp_2m)就当没传」的老兼容判断：
        # 那会让显式请求 30 步 / CFG5 / dpmpp_2m 静默失效。
        use_steps = int(steps) if int(steps) > 0 else stack["steps"]
        use_cfg = float(cfg) if float(cfg) >= 0 else stack["cfg"]
        use_sampler = str(sampler).strip() if str(sampler or "").strip() else stack["sampler"]
        use_scheduler = str(scheduler).strip() if str(scheduler or "").strip() else stack["scheduler"]

        # 多 LoRA 固定参数冲突：最终值定下来之后再说明「这次实际用了多少、想改怎么说」。
        for _cn in _lora_conflict_notes(
            dit_loras, panel, {"steps": use_steps, "cfg": use_cfg, "sampler": use_sampler}
        ):
            if _cn not in panel.setdefault("_notes", []):
                panel["_notes"].append(_cn)

        # 把和原图不一致的地方写进设置说明，别把“换过画风/参数”说成“其他都没动”。
        if _src_edit:
            for _dn in _edit_diff_notes(
                _src_edit, checkpoint, dit_loras, use_steps, use_cfg,
                use_sampler, use_scheduler, width, height,
            ):
                if _dn not in panel.setdefault("_notes", []):
                    panel["_notes"].append(_dn)

        if use_sampler not in assets.get("samplers", []):
            low = [s for s in assets.get("samplers", []) if use_sampler.lower() in s.lower()]
            if not low:
                return f"当前 ComfyUI 不支持采样器 {use_sampler}，请更新 ComfyUI 或改用 er_sde。"
            use_sampler = low[0]
        if use_scheduler not in assets.get("schedulers", []):
            low = [s for s in assets.get("schedulers", []) if use_scheduler.lower() in s.lower()]
            if not low:
                return f"当前 ComfyUI 不支持调度器 {use_scheduler}。"
            use_scheduler = low[0]

        size_step = _size_alignment(family)
        width = _snap_size(width, size_step, min_v=512 if panel_size_explicit else 256)
        height = _snap_size(height, size_step, min_v=512 if panel_size_explicit else 256)
        # 放大方式由面板显式选择，不再默认把潜空间放大塞进流程。
        # · pixel（Anima/MOSS 默认）：原始分辨率采样，再用 4x-UltraSharp 像素超分到目标尺寸；
        # · latent：潜空间二次采样 + 重绘，超过 4.5MP 按 0.25 阶梯限档并明确告知。
        _want_hires = float(hires_scale)
        _final_w = int(round(width * _want_hires)) if _want_hires > 1.001 else width
        _final_h = int(round(height * _want_hires)) if _want_hires > 1.001 else height
        _up_mode = str(panel.get("hires_mode") or panel.get("hiresMode") or "").strip().lower()
        if _up_mode == "tiled":
            # tiled 是 refine 的实现方式，旧预设里的 tiled 也归到这一档。
            _up_mode = "refine"
        if _up_mode not in ("pixel", "latent", "refine"):
            _up_mode = "refine" if family in ("anima", "moss") else "latent"
        if _pixel_finish_skip(latest_user_text):
            # 用户本轮明确说“不要超分/只要潜空间”，文字指令优先于面板默认。
            _up_mode = "latent"
        # 面板「细化放大（分块）」档默认跳过像素超分——直接 lanczos 放大到目标尺寸，
        # 再用 UltimateSDUpscaleNoUpscale 低幅度分块细化（denoise 0.08），保笔触不磨皮。
        # 只有本地没有分块节点时才退回旧的「像素超分 + 全图细化」。
        _refine_denoise = 0.0
        _refine_blend = 0.4
        _tiled = False
        _skip_pixel_upscale = False
        pixel_target = None
        if _want_hires <= 1.001:
            hires_scale = 1.0
            if _up_mode == "refine":
                panel.setdefault("_notes", []).append(
                    "放大方式填的是「细化放大（分块）」，但倍率是 1×（不放大），"
                    "这次没有可细化的像素，按原始尺寸直接出图。"
                )
        elif _up_mode in ("pixel", "refine"):
            hires_scale = 1.0
            pixel_target = (_final_w, _final_h)
            _up_for_note = _dit_upscale_model_name()
            if _up_mode == "refine" and family in ("anima", "moss") and _usdu_available():
                _tiled = True
                _skip_pixel_upscale = True
                _refine_denoise = 0.08
                panel.setdefault("_notes", []).append(
                    f"放大方式：细化放大（分块）。底模按 {width}x{height} 原始分辨率采样，"
                    f"直接用 lanczos 放大到 {_final_w}x{_final_h}"
                    f"（面板 {_want_hires:g}×，{_final_w * _final_h / 1e6:.1f}MP），"
                    "再按 1024 像素一块、块间重叠 64 做 denoise 0.08 的分块重采样，"
                    "拼缝用半块二次采样修补；不走像素超分模型，笔触不会被磨平，"
                    "内容也不会被整张重新解释；每块都要采样一次，耗时比纯超分明显长。"
                )
            elif _up_mode == "refine":
                if _up_for_note:
                    _refine_denoise = 0.30
                    panel.setdefault("_notes", []).append(
                        f"放大方式：像素超分 + 全图细化。底模按 {width}x{height} 原始分辨率采样，"
                        f"用 {_up_for_note} 超分并缩放到 {_final_w}x{_final_h}"
                        f"（面板 {_want_hires:g}×，{_final_w * _final_h / 1e6:.1f}MP），"
                        "再做一次 denoise 0.30 的低幅度重采样补细节，"
                        f"并按 blend {_refine_blend:g} 与原超分图融合（原笔触保留 "
                        f"{round((1 - _refine_blend) * 100)}%）；"
                        "本地没有可用的分块细化节点（UltimateSDUpscaleNoUpscale），这次退回全图细化。"
                    )
                else:
                    panel.setdefault("_notes", []).append(
                        f"放大方式：像素放大。本地没找到超分模型，用 lanczos 把 {width}x{height} "
                        f"重采样到 {_final_w}x{_final_h}（面板 {_want_hires:g}×），细节会比 4x 模型软。"
                    )
            elif _up_for_note:
                panel.setdefault("_notes", []).append(
                    f"放大方式：4× 像素超分。底模按 {width}x{height} 原始分辨率采样，"
                    f"再用 {_up_for_note} 超分并缩放到 {_final_w}x{_final_h}"
                    f"（面板 {_want_hires:g}×，{_final_w * _final_h / 1e6:.1f}MP），"
                    "不做潜空间二次采样、不会被重绘改脸。"
                )
            else:
                panel.setdefault("_notes", []).append(
                    f"放大方式：像素放大。本地没找到超分模型，用 lanczos 把 {width}x{height} "
                    f"重采样到 {_final_w}x{_final_h}（面板 {_want_hires:g}×），细节会比 4x 模型软。"
                )
        else:
            hires_scale, _hires_clamped = _clamp_dit_hires(width, height, _want_hires)
            if _hires_clamped:
                panel.setdefault("_notes", []).append(
                    f"放大方式：潜空间精修。{family.upper()} 潜空间二次采样封顶 4.5MP，"
                    f"面板 {_want_hires:g}× 会到 {_final_w}x{_final_h}"
                    f"（{_final_w * _final_h / 1e6:.1f}MP），已限到 {hires_scale:g}×"
                    f"（{int(round(width * hires_scale))}x{int(round(height * hires_scale))}）；"
                    "要更大的成品请把放大方式切到「细化放大（分块）」。"
                    "该方式对细节改动比较大，可能会增加细节。"
                )
            else:
                panel.setdefault("_notes", []).append(
                    f"放大方式：潜空间精修。潜空间二次采样到 "
                    f"{int(round(width * hires_scale))}x{int(round(height * hires_scale))}"
                    f"（{hires_scale:g}×，{width * height * hires_scale * hires_scale / 1e6:.1f}MP），"
                    "重绘幅度由后端固定。该方式对细节改动比较大，可能会增加细节。"
                )
        batch_size = max(1, min(8, int(batch_size)))
        sd = random.randint(1, 2**31 - 1) if int(seed) < 0 else int(seed)
        style_plan = _render_level_plan(
            panel, family, checkpoint, [n for n, _ in dit_loras], prompt
        )
        face_plan = _face_level_plan(panel, family, checkpoint, [n for n, _ in dit_loras])
        char_plan = _character_plan(
            panel, family, checkpoint, [n for n, _ in dit_loras], prompt,
            face_plan["level"], hires_scale, style_plan["level"],
        )
        prompt = style_plan["prompt"]
        style_pos = style_plan["pos"]
        if face_plan["strip_render_face"]:
            # 五官档明确时，档位词里的面部描述让位，避免两边对着拉。
            style_pos = _strip_tokens(style_pos, _RENDER_FACE_TOKENS)
        combined_pos = ", ".join(
            x for x in (style_pos, face_plan["pos"], char_plan["pos"]) if x.strip()
        )
        for _note in style_plan["notes"] + face_plan["notes"] + char_plan["notes"]:
            if _note not in panel.setdefault("_notes", []):
                panel["_notes"].append(_note)
        dit_prompt = _dit_prompt(
            family,
            prompt,
            dit_loras,
            quality_tags,
            style_tags=combined_pos,
            medium_boost=style_plan["medium_boost"],
            panel=panel,
        )
        dit_neg = _dit_negative(
            family, negative_prompt,
            _merge_extra_neg(style_plan["neg"], face_plan["neg"], char_plan["neg"]),
            dit_loras, panel,
        )
        prefix = save_prefix if save_prefix and save_prefix != "nyalia/gen" else f"{family}/gen"

        # 同批每张单独提交、各自真实种子，全部走同一套完整采样（不再做 0.36 重绘抽奖）。
        _seed_mode = "random" if batch_independent else "fixed"
        sd_list = _batch_seeds(sd, batch_size, batch_independent)

        def _dit_wf(seed_i):
            return _build_dit(
                stack=stack,
                prompt=dit_prompt,
                negative=dit_neg,
                loras=dit_loras,
                width=width,
                height=height,
                steps=max(1, min(150, use_steps)),
                cfg=max(0.1, min(30.0, use_cfg)),
                sampler=use_sampler,
                scheduler=use_scheduler,
                seed=seed_i,
                batch=1,
                prefix=prefix,
                lottery_denoise=0.0,
                hires_scale=float(hires_scale),
                hires_denoise=float(hires_denoise),
                hires_steps=int(hires_steps or 0),
                hires_method=hires_method,
                pixel_target=pixel_target,
                refine_denoise=_refine_denoise,
                refine_blend=_refine_blend,
                tiled=_tiled,
                skip_pixel_upscale=_skip_pixel_upscale,
            )

        def _dit_snap_for(seed_i, idx):
            # Anima/MOSS 走 DiT 链路，也要把面板档位写进 file.meta；
            # 每张记录自己的种子与批次序号。
            return _panel_snapshot(
                panel, style_plan, face_plan, char_plan, stack["dit"], dit_loras,
                seed_i, batch_size, float(_want_hires or 1),
                _up_mode if float(_want_hires or 1) > 1.001 else "",
                prompt_cn=prompt_cn,
                batch_seed=sd_list[0], batch_index=idx, batch_seed_mode=_seed_mode,
            )

        res = await _run_batch_workflows(_dit_wf, sd_list, _dit_snap_for)
        if "error" in res:
            _partial = res.get("images") or []
            if _partial:
                await _emit_images(
                    _partial, __event_emitter__, __chat_id__, __message_id__, __request__, __user__,
                    panel_snapshot=None,
                )
                return f"{res['error']}；前 {len(_partial)} 张已完成并保留在对话里。"
            return res["error"]
        await _emit_images(
            res["images"], __event_emitter__, __chat_id__, __message_id__, __request__, __user__,
            panel_snapshot=None,
        )
        _batch_note = _batch_variation_note(batch_size, batch_independent, sd_list)
        lora_desc = "、".join(f"{n}（{w:g}）" for n, w in dit_loras) or "无"
        warning_text = "\n".join(usage_warnings)
        if pixel_target:
            final_w, final_h = _final_w, _final_h
            size_text = (
                f"尺寸：{width}x{height} 原始采样 → 像素超分缩放到 {final_w}x{final_h}"
                f"（面板 {_want_hires:g}×，未做潜空间二次采样）"
            )
        elif float(hires_scale) > 1.001:
            final_w = int(round(width * hires_scale))
            final_h = int(round(height * hires_scale))
            size_text = (
                f"尺寸：{width}x{height} → 最终 {final_w}x{final_h}"
                f"（{hires_scale:g}× 潜空间二次采样，重绘 {hires_denoise:g}）"
            )
        else:
            size_text = f"尺寸：{width}x{height}（未放大）"
        result_text = (
            f"出图完成，图已经显示在对话里。\n"
            f"架构：{family.upper()} 独立 DiT 链路\n"
            f"底模：{stack['dit']}\n文本编码器：{stack['text_encoder']}\nVAE：{stack['vae']}\n"
            f"LoRA：{lora_desc}\n"
            + (f"设置说明：{'；'.join(panel.get('_notes') or [])}\n" if panel.get("_notes") else "")
            + (f"作者用法提醒：{warning_text}\n" if warning_text else "")
            + f"{size_text}，采样：{use_sampler}/{use_scheduler}，"
            f"{use_steps} 步，CFG {use_cfg:g}，{_seed_plan_desc(sd_list, batch_independent)}，共 {batch_size} 张，耗时 {res['seconds']} 秒\n"
            + (f"{batch_cap_note}\n" if batch_cap_note else "")
            + f"实际提示词：{dit_prompt}"
            + (f"\n{_batch_note}" if _batch_note else "")
            + _same_seed_hint
            + PROMPT_REPLY_HINT
        )
        _gen_remember(gen_key, result_text, gen_variant)
        _gen_remember(
            _gen_guard_key(__chat_id__, "turn", "", latest_user_text, str(__message_id__ or "")),
            result_text,
            gen_variant,
        )
        return result_text

    # 底模（SDXL / Illustrious / NoobAI / SD1.5）
    ckpt = DEFAULT_CKPT
    if checkpoint and checkpoint.strip().lower() not in ("", "default", "默认"):
        ckpt, err = _resolve_ckpt(checkpoint, assets["checkpoints"])
        if err:
            return err

    if lock_cfg and _is_sd15(ckpt):
        _note_reject_progress("SD1.5 不支持人物锁图，没有出图")
        return (
            "人物锁图面板的 FaceID-PlusV2 与姿态 ControlNet 目前只配了 SDXL 版本，"
            "当前底模是 SD1.5。请在「模型选择」切到 Illustrious / NoobAI 后再启用锁图；"
            "如果只是普通出图，把锁图面板开关关掉即可。"
        )

    if not loras:
        # 默认 LoRA 是 SDXL 的，套到 SD1.5 底模上会直接报错，所以换 SD1.5 时默认不加
        lora_req = [] if _is_sd15(ckpt) else [(DEFAULT_LORA, -1.0)]

    resolved_loras, unknown = [], []
    for name, w in lora_req:
        hit = _pick_lora(name, assets, "sdxl")
        if hit:
            if w < 0:
                w = 0.9
            resolved_loras.append((hit, w))
        else:
            unknown.append(name)
    if unknown:
        return f"这几个 LoRA 找不到：{'; '.join(unknown)}。可用的是：{'; '.join(assets['loras'])}"

    # 跨架构 LoRA 直接拒绝，不静默挂上去出废图；自动补的默认 LoRA 不参与判定。
    if loras and str(loras).strip().lower() not in ("none", "no", "无", "不用"):
        _fam_guard = _lora_family_guard("sdxl", resolved_loras)
        if _fam_guard:
            return _fam_guard

    # LoRA 固定采样元数据：只补调用方未显式给出的字段；冲突时保留原默认并说明。
    if int(steps) <= 0:
        val, srcs, conflicts = _resolve_lora_fixed_param(resolved_loras, panel, "steps")
        if val:
            steps = int(val)
            panel.setdefault("_notes", []).append(f"采用 LoRA 固定步数 STEPS={steps}（{'、'.join(srcs)}）。")
    if float(cfg) < 0:
        val, srcs, conflicts = _resolve_lora_fixed_param(resolved_loras, panel, "cfg")
        if val is not None:
            cfg = float(val)
            panel.setdefault("_notes", []).append(f"采用 LoRA 固定引导系数 CFG={cfg:g}（{'、'.join(srcs)}）。")
    if not str(sampler or "").strip():
        val, srcs, conflicts = _resolve_lora_fixed_param(resolved_loras, panel, "sampler")
        if val:
            sampler = str(val)
            panel.setdefault("_notes", []).append(f"采用 LoRA 固定采样器 SAMPLER={sampler}（{'、'.join(srcs)}）。")

    # 采样器/调度器纠错：空值先回落到本链路默认，再做模糊匹配。
    # 注意不能直接拿空串进 fuzzy："" in "euler" 恒为真，会被误判成列表第一项。
    sampler = str(sampler or "").strip() or "dpmpp_2m"
    if sampler not in assets["samplers"]:
        low = [s for s in assets["samplers"] if sampler.lower() in s.lower()]
        sampler = low[0] if low else "dpmpp_2m"
    scheduler = str(scheduler or "").strip() or "karras"
    if scheduler not in assets["schedulers"]:
        low = [s for s in assets["schedulers"] if scheduler.lower() in s.lower()]
        scheduler = low[0] if low else "karras"
    if hires_method not in assets["upscale_methods"]:
        hires_method = "bislerp"
    if int(steps) <= 0:
        steps = 30
    if float(cfg) < 0:
        cfg = 5.0
    if float(hires_scale) <= 0:
        hires_scale = 1.0

    # 多 LoRA 固定参数冲突：最终值定下来之后再说明「这次实际用了多少、想改怎么说」。
    for _cn in _lora_conflict_notes(
        resolved_loras, panel, {"steps": steps, "cfg": cfg, "sampler": sampler}
    ):
        if _cn not in panel.setdefault("_notes", []):
            panel["_notes"].append(_cn)

    # 质量词：Nyalia 画风自带质量词；换别的底模则补上常规质量词
    if quality_tags:
        q = quality_tags
    elif any("nyalia" in n.lower() for n, _ in resolved_loras):
        q = QUALITY
    elif _is_sd15(ckpt):
        q = "masterpiece, best quality, highres, ultra-detailed"
    else:
        q = QUALITY

    # 渲染档位（平涂/半厚涂/厚涂真人/照片真人）：按 SDXL/SD1.5 方言翻译并处理冲突词。
    style_plan = _render_level_plan(
        panel,
        "sd15" if _is_sd15(ckpt) else "sdxl",
        ckpt,
        [n for n, _ in resolved_loras],
        prompt,
    )
    face_plan = _face_level_plan(
        panel, "sd15" if _is_sd15(ckpt) else "sdxl", ckpt, [n for n, _ in resolved_loras]
    )
    char_plan = _character_plan(
        panel, "sd15" if _is_sd15(ckpt) else "sdxl", ckpt,
        [n for n, _ in resolved_loras], prompt, face_plan["level"],
        hires_scale, style_plan["level"],
    )
    prompt = style_plan["prompt"]
    style_pos = style_plan["pos"]
    if face_plan["strip_render_face"]:
        style_pos = _strip_tokens(style_pos, _RENDER_FACE_TOKENS)
    for _note in style_plan["notes"] + face_plan["notes"] + char_plan["notes"]:
        if _note not in panel.setdefault("_notes", []):
            panel["_notes"].append(_note)

    # 触发词：nyalia 的硬编码词，加上面板里选中的词（默认词/自选词），用户已经写了则不重复
    trig = _trigger(resolved_loras, prompt, panel)

    # 顺序保持手册里的验证配方：触发词 -> 质量词 -> 档位词 -> 用户提示词
    trig = [t for t in trig if t.lower() not in str(q).lower()]
    head = ", ".join([t for t in trig + [q] if t])
    if not any(_is_nai5_lora(n) for n, _ in resolved_loras):
        prompt = _strip_nai5_words(prompt)
    prompt = clean_tags(prompt)
    if style_plan.get("strip_medium"):
        prompt = _strip_paint_medium(prompt)
    elif style_plan.get("medium_boost"):
        prompt = _style_medium_boost(prompt)
    # 词序：质量词（head）→ 档位词 → 五官写实度词 → 人物模式词 → 用户画面词。
    front = ", ".join(
        x for x in (style_pos, face_plan["pos"], char_plan["pos"]) if x.strip()
    )
    if front:
        prompt = front + ", " + prompt
    neg = negative_prompt.strip() or DEFAULT_NEG
    extra_neg = _merge_extra_neg(style_plan["neg"], face_plan["neg"], char_plan["neg"])
    if extra_neg:
        neg = neg.rstrip(",") + ", " + extra_neg
    if style_plan["neg"]:
        neg = neg.rstrip(",") + ", " + style_plan["neg"]
    neg = _append_panel_negative(neg, resolved_loras, panel)

    if panel_size_explicit:
        size_step = _size_alignment("sd15" if _is_sd15(ckpt) else "sdxl", ckpt)
        width = _snap_size(width, size_step)
        height = _snap_size(height, size_step)
    else:
        width = max(256, min(4096, int(width)))
        height = max(256, min(4096, int(height)))
        if _is_sd15(ckpt):
            width, height = _fit_sd15(width, height)
        else:
            width = _snap_size(width, 32)
            height = _snap_size(height, 32)
    steps = max(1, min(150, int(steps)))
    batch_size = max(1, min(8, int(batch_size)))
    sd = random.randint(1, 2**31 - 1) if int(seed) < 0 else int(seed)

    ip_name, ip_preset = "", ""
    if str(reference_image or "").strip() and not lock_cfg:
        try:
            rdata, rname = _resolve_image(reference_image, __files__, __chat_id__)
            ip_name = _comfy_upload(rdata, rname)
        except Exception as e:
            return f"参考图没用上：{e}"
        ip_preset = str(reference_preset or "").strip() or "PLUS FACE (portraits)"

    # 人物锁图面板：参考图已由画廊服务存到本地目录，这里上传给 ComfyUI 并校验模型齐全。
    lock_graph = None
    lock_desc = ""
    if lock_cfg:
        def _read_ref(file_name: str, label: str):
            # 只接受纯文件名，挡掉 ../ 之类越出锁图参考目录的写法
            safe_name = os.path.basename(str(file_name or ""))
            if not safe_name or safe_name != str(file_name):
                _security_deny("读取锁图参考", str(file_name), "锁图参考文件名不合法")
            path = os.path.join(LOCK_REF_DIR, safe_name)
            if not safe_name or not os.path.isfile(path):
                raise FileNotFoundError(f"{label}文件不存在（{file_name}），请在「人物锁图」面板重新上传")
            with open(path, "rb") as f:
                return f.read()

        try:
            face_bytes = _read_ref(lock_cfg["face_file"], "人脸参考图")
            face_image = _comfy_upload(face_bytes, lock_cfg["face_file"])
            pose_image = ""
            if lock_cfg["pose_file"] and lock_cfg["pose_weight"] > 0.01:
                pose_bytes = _read_ref(lock_cfg["pose_file"], "姿态参考图")
                pose_image = _comfy_upload(pose_bytes, lock_cfg["pose_file"])
            style_image = ""
            if lock_cfg.get("style_file") and lock_cfg["style_weight"] > 0.01:
                style_bytes = _read_ref(lock_cfg["style_file"], "服装/画风参考图")
                style_image = _comfy_upload(style_bytes, lock_cfg["style_file"])
        except FileNotFoundError as e:
            return str(e)
        except Exception as e:
            return f"锁图参考图上传 ComfyUI 失败：{e}"

        face_model = _lock_pick_asset(assets.get("ipadapters"), LOCK_FACEID_MODEL_KEY)
        expr_model = (
            _lock_pick_asset(assets.get("ipadapters"), LOCK_EXPR_MODEL_KEY)
            if lock_cfg["expr_weight"] > 0.01
            else ""
        )
        style_model = (
            _lock_pick_asset(assets.get("ipadapters"), LOCK_STYLE_MODEL_KEY)
            if style_image and lock_cfg["style_weight"] > 0.01
            else ""
        )
        clip_name = _lock_pick_asset(assets.get("clip_vision"), LOCK_CLIP_KEY)
        pose_cn = (
            _lock_pick_asset(assets.get("controlnets"), LOCK_POSE_CN_KEY) if pose_image else ""
        )

        missing = []
        if not face_model:
            missing.append("FaceID-PlusV2 模型（ip-adapter-faceid-plusv2_sdxl.bin）")
        if lock_cfg["expr_weight"] > 0.01 and not expr_model:
            missing.append("表情模型（ip-adapter-plus-face_sdxl_vit-h.safetensors）")
        if not clip_name:
            missing.append("CLIP Vision（CLIP-ViT-H）")
        if pose_image and not pose_cn:
            missing.append("SDXL 姿态 ControlNet（xinsir openpose sdxl）")
        if missing:
            return "人物锁图缺少必要模型：" + "、".join(missing) + "。下载完成并重启 ComfyUI 后再试。"

        # FaceID-PlusV2 必须搭配同名 LoRA；权重固定 0.7，身份强度由 FaceID 节点权重控制。
        if not any(LOCK_FACEID_LORA.lower() in str(n).lower() for n, _ in resolved_loras):
            resolved_loras.append((LOCK_FACEID_LORA, 0.7))

        neg = (neg + ", " + LOCK_EXTRA_NEG).strip().strip(",")

        # 表情锁定：手动指定优先；auto 仅在识别到明显表情时追加；运行时注入，不进输入框。
        expr_auto_label = ""
        expr_mode = str(lock_cfg.get("expr_mode") or "auto")
        if expr_mode in EXPR_TAG_MAP:
            expr_tags = EXPR_TAG_MAP[expr_mode]
            prompt = (str(prompt).rstrip(", ") + ", " + expr_tags).strip(", ")
            expr_auto_label = expr_mode
        elif expr_mode == "auto":
            expr_tags, expr_label = _detect_face_expression(lock_cfg["face_file"], prompt)
            if expr_tags:
                prompt = (str(prompt).rstrip(", ") + ", " + expr_tags).strip(", ")
                expr_auto_label = "识别:" + str(expr_label or "")

        lock_graph = {
            "face_image": face_image,
            "pose_image": pose_image,
            "style_image": style_image,
            "face_model": face_model,
            "expr_model": expr_model,
            "style_model": style_model,
            "clip_vision": clip_name,
            "pose_cn": pose_cn,
            "dw_bbox": "yolox_l.onnx",
            "dw_pose": "dw-ll_ucoco_384.onnx",
            "face_weight": lock_cfg["face_weight"],
            "faceid_v2_weight": lock_cfg["faceid_v2_weight"],
            "expr_weight": lock_cfg["expr_weight"],
            "expr_end": lock_cfg["expr_end"],
            "style_weight": lock_cfg["style_weight"],
            "face_end": lock_cfg["face_end"],
            "pose_weight": lock_cfg["pose_weight"],
            "pose_end": lock_cfg["pose_end"],
            "pose_hands": lock_cfg["pose_hands"],
            "pose_face": lock_cfg["pose_face"],
        }
        lock_desc = (
            f"人物锁图：FaceID {lock_cfg['face_weight']:g}（结束 {lock_cfg['face_end']:g}）"
            + (f"，表情/五官 {lock_cfg['expr_weight']:g}" if expr_model else "")
            + (f"，表情识别→{expr_auto_label}" if expr_auto_label else "")
            + (f"，服装画风 {lock_cfg['style_weight']:g}" if style_model else "")
            + (
                f"，姿势+手部 {lock_cfg['pose_weight']:g}（结束 {lock_cfg['pose_end']:g}）"
                if pose_image
                else ""
            )
            + "\n"
        )

    # 同批每张单独提交、各自真实种子，全部走同一套完整采样（不再做 0.36 重绘抽奖）。
    _seed_mode = "random" if batch_independent else "fixed"
    sd_list = _batch_seeds(sd, batch_size, batch_independent)

    def _sdxl_wf(seed_i):
        return _build(
            prompt=prompt.strip(),
            negative=neg,
            ckpt=ckpt,
            loras=resolved_loras,
            width=width,
            height=height,
            steps=steps,
            cfg=float(cfg),
            sampler=sampler,
            scheduler=scheduler,
            seed=seed_i,
            batch=1,
            hires_scale=float(hires_scale or 1.0),
            hires_denoise=float(hires_denoise),
            hires_steps=int(hires_steps or 0),
            hires_method=hires_method,
            prefix=save_prefix,
            quality_prefix=head,
            ip_image=ip_name,
            ip_weight=float(reference_weight),
            ip_preset=ip_preset or "PLUS FACE (portraits)",
            lottery_denoise=0.0,
            lock=lock_graph,
        )

    def _sdxl_snap_for(seed_i, idx):
        try:
            _snap_up = str(_up_mode or "")
        except NameError:
            _snap_up = str(panel.get("hires_mode") or panel.get("hiresMode") or "")
        return _panel_snapshot(
            panel, style_plan, face_plan, char_plan, ckpt, resolved_loras,
            seed_i, batch_size, hires_scale, _snap_up, prompt_cn=prompt_cn,
            batch_seed=sd_list[0], batch_index=idx, batch_seed_mode=_seed_mode,
        )

    res = await _run_batch_workflows(_sdxl_wf, sd_list, _sdxl_snap_for)
    if "error" in res:
        _partial = res.get("images") or []
        if _partial:
            await _emit_images(
                _partial, __event_emitter__, __chat_id__, __message_id__, __request__, __user__,
                panel_snapshot=None,
            )
            return f"{res['error']}；前 {len(_partial)} 张已完成并保留在对话里。"
        return res["error"]
    await _emit_images(
        res["images"], __event_emitter__, __chat_id__, __message_id__, __request__, __user__,
        panel_snapshot=None,
    )
    _batch_note = _batch_variation_note(batch_size, batch_independent, sd_list)

    lora_desc = "、".join(f"{n}（{w}）" for n, w in resolved_loras) or "无"
    # f：像素超分/细化档的最终尺寸来自 pixel_target，不是 hires_scale，
    # 否则会误报“未放大”；同时把放大方式写进尺寸行，避免概述时漏掉细化。
    try:
        _pt_out = pixel_target
    except NameError:
        _pt_out = None
    try:
        _refine_on = float(_refine_denoise) > 0.01
        _refine_b = float(_refine_blend)
        _refine_den = float(_refine_denoise)
        _tiled_out = bool(_tiled)
        _want_h = float(_want_hires)
    except NameError:
        _refine_on, _refine_b, _refine_den, _tiled_out, _want_h = False, 0.4, 0.0, False, float(hires_scale)
    if _pt_out:
        out_w, out_h = int(_pt_out[0]), int(_pt_out[1])
        if _tiled_out and _refine_on:
            _mode_txt = "细化放大（分块，原图直接 lanczos 放大，不经像素超分）"
            _extra = f"，denoise {_refine_den:g}、blend {_refine_b:g}"
        elif _refine_on:
            _mode_txt = "像素超分 + 全图细化"
            _extra = (
                f"，denoise {_refine_den:g}、blend {_refine_b:g} 保留 {round((1 - _refine_b) * 100)}% 原笔触"
            )
        else:
            _mode_txt = "4× 像素超分"
            _extra = ""
        size_line = (
            f"尺寸：{width}x{height} → 最终 {out_w}x{out_h}"
            f"（放大 {_want_h:g}×，{_mode_txt}{_extra}）\n"
        )
    else:
        out_w = int(width * hires_scale) if hires_scale > 1.001 else width
        out_h = int(height * hires_scale) if hires_scale > 1.001 else height
        if hires_scale > 1.001:
            size_line = f"尺寸：{width}x{height} → 最终 {out_w}x{out_h}（放大 {hires_scale:g}×，放大重绘 {hires_denoise:g}）\n"
        else:
            size_line = f"尺寸：{width}x{height}（未放大）\n"

    result_text = (
        f"出图完成，图已经显示在对话里。\n"
        f"底模：{ckpt}\n"
        f"LoRA：{lora_desc}\n"
        + (f"设置说明：{'；'.join(panel.get('_notes') or [])}\n" if panel.get("_notes") else "")
        + (f"参考图：{ip_name}（IPAdapter {ip_preset}，强度 {reference_weight}）\n" if ip_name else "")
        + (lock_desc if lock_desc else "")
        + size_line
        + f"采样：{sampler} / {scheduler}，{steps} 步，CFG {cfg}，{_seed_plan_desc(sd_list, batch_independent)}，共 {batch_size} 张\n"
        f"耗时：{res['seconds']} 秒\n"
        + (f"{batch_cap_note}\n" if batch_cap_note else "")
        + f"实际提示词：{(head + ', ' if head else '') + prompt.strip()}"
        + (f"\n{_batch_note}" if _batch_note else "")
        + _same_seed_hint
        + PROMPT_REPLY_HINT
    )
    _edit_variant = _panel_variant_sig(__request__)
    _gen_remember(gen_key, result_text, _edit_variant)
    _gen_remember(
        _gen_guard_key(__chat_id__, "turn", "", latest_user_text, str(__message_id__ or "")),
        result_text,
        _edit_variant,
    )
    return result_text


@bind_job_emitter
async def run_workflow(
    workflow_json: str,
    note: str = "",
    __event_emitter__=None,
    __chat_id__: str = None,
    __message_id__: str = None,
    __request__=None,
    __user__=None,
) -> str:
    """高级用法：提交自己写的 ComfyUI API 格式工作流（节点编号 -> {class_type, inputs}），需要额外节点时用。
    
    不支持把 Anima / MOSS 的底模与 SDXL / SD1.5 的底模或 LoRA 混在同一张图里，
    这类工作流提交后会被工具直接拒绝（不会执行）；换节点写法、换调用入口也一样。
    被拒绝时请把返回里的【底模架构】【冲突 LoRA】【拒绝原因】【正确操作】原样转述给用户，
    不要颠倒底模与 LoRA 的归属，也不要把「本次没执行」说成「该底模不支持这个功能」。
    
    :param workflow_json: 完整 API 工作流 JSON 字符串
    :param note: 一句话说明这工作流在干什么，会回显给用户
    :return: 结果说明"""
    try:
        wf = json.loads(workflow_json) if isinstance(workflow_json, str) else workflow_json
    except Exception as e:
        return f"工作流 JSON 解析失败：{e}"
    if not isinstance(wf, dict) or not wf:
        return "工作流为空，或者不是 节点编号 -> 节点 的结构。"

    _fam_problem = _workflow_family_problems(wf)
    if _fam_problem:
        return _fam_problem

    res = await _submit_and_wait(wf)
    if "error" in res:
        return res["error"]
    await _emit_images(
        res["images"], __event_emitter__, __chat_id__, __message_id__, __request__, __user__,
        panel_snapshot=_panel_snapshot(
            {}, {}, {}, {}, "", [], None, len(res.get("images") or []) or 1, 1,
            entry="workflow", notes=[note] if str(note or "").strip() else [],
        ),
    )
    return f"自定义工作流执行完成{'（' + note + '）' if note else ''}，{len(res['images'])} 张图，耗时 {res['seconds']} 秒。"


async def list_nodes(keyword: str = "") -> str:
    """查本地装了哪些节点类型，可按关键词过滤（controlnet/inpaint/upscale）。
    
    :param keyword: 留空列出全部
    :return: 节点类名清单"""
    try:
        info = _object_info()
    except Exception as e:
        return f"读不到节点清单：{e}"
    names = sorted(info.keys())
    if keyword.strip():
        k = keyword.strip().lower()
        names = [n for n in names if k in n.lower()]
    if not names:
        return f"没有匹配「{keyword}」的节点。"
    return "共 %d 个：" % len(names) + ", ".join(names[:200])


_PANEL_DB = _pp("webui_db")  # 与上面 PANEL_DB 同源（config/paths.json），保留这个别名兼容旧引用


def _panel_db_rows(sql: str, args=()):
    import sqlite3

    try:
        con = sqlite3.connect(f"file:{_PANEL_DB}?mode=ro", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute(sql, args)]
        finally:
            con.close()
    except Exception:
        return []


def _resolve_image_path(ref, chat_id: str = None) -> str:
    """把各种写法解析成磁盘上的绝对路径（用来读 PNG 里内嵌的生成参数）。"""
    import os
    import re

    raw = str(ref or "").strip()
    low = raw.lower()

    if low in _HISTORY_WORDS or low in _AUTO_WORDS:
        if chat_id:
            rows = _panel_db_rows(
                "SELECT path, filename FROM file WHERE meta LIKE ? ORDER BY created_at DESC LIMIT 1",
                (f"%{chat_id}%",),
            )
            for r in rows:
                if r.get("path") and os.path.exists(r["path"]):
                    _security_check_path(r["path"], "读取本地文件")
                    return r["path"]
        got = _newest_output()
        if got:
            return os.path.join(OUT_ROOT, "**", got[1])

    if os.path.isabs(raw) and os.path.exists(raw):
        _security_check_path(raw, "读取本地文件")
        if os.path.splitext(raw)[1].lower() not in IMG_EXTS:
            _security_deny("读取本地文件", raw, "只允许读取图片文件（png/jpg/jpeg/webp/bmp）")
        return raw

    m = re.search(r"/api/v1/files/([0-9a-fA-F-]{36})", raw)
    fid = m.group(1) if m else (raw if re.fullmatch(r"[0-9a-fA-F-]{36}", raw) else "")
    if fid:
        rows = _panel_db_rows("SELECT path FROM file WHERE id = ?", (fid,))
        if rows and rows[0].get("path") and os.path.exists(rows[0]["path"]):
            _security_check_path(rows[0]["path"], "读取本地文件")
            return rows[0]["path"]

    base = os.path.basename(raw.replace("\\", "/"))
    if base:
        # 模型常把 gen_00225_.png 说成 gen_00225_，这里补全扩展名、再按前缀兜底，
        # 免得它拿错名字反复试 image_info。
        tries = [base]
        if not os.path.splitext(base)[1]:
            tries.append(base + ".png")
        for cand in tries:
            rows = _panel_db_rows("SELECT path FROM file WHERE filename = ? ORDER BY created_at DESC LIMIT 1", (cand,))
            if rows and rows[0].get("path") and os.path.exists(rows[0]["path"]):
                _security_check_path(rows[0]["path"], "读取本地文件")
                return rows[0]["path"]
        for cand in tries:
            for root, _dirs, names in os.walk(OUT_ROOT):
                if cand in names:
                    return os.path.join(root, cand)
        if not os.path.splitext(base)[1]:
            hits = []
            for root, _dirs, names in os.walk(OUT_ROOT):
                for n in names:
                    if n.startswith(base) and n.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                        p = os.path.join(root, n)
                        try:
                            hits.append((os.path.getmtime(p), p))
                        except OSError:
                            continue
            if hits:
                hits.sort(reverse=True)
                return hits[0][1]
    return ""


def _read_png_workflow(path: str):
    """从 ComfyUI 出的 PNG 里读它自带的工作流（这段 JSON 是 ComfyUI 写进图片的）。"""
    import json as _json

    try:
        from PIL import Image
    except Exception:
        return None
    try:
        with Image.open(path) as im:
            info = im.info or {}
    except Exception:
        return None
    raw = info.get("prompt") or info.get("workflow")
    if not raw:
        return None
    try:
        return _json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return None


def _summ_workflow(wf: dict) -> dict:
    """把工作流里的关键设置抠出来，变成人/模型都能读的一行行。"""
    if not isinstance(wf, dict):
        return {}
    out = {"底模": "", "LoRA": [], "正提示词": "", "负提示词": "", "采样": {},
           "尺寸": "", "ControlNet": "", "参考图": "", "放大模型": "", "分块细化": {}, "源图": []}
    texts = []
    for nid, node in wf.items():
        if not isinstance(node, dict):
            continue
        ct = node.get("class_type", "")
        ins = node.get("inputs", {}) or {}
        if ct == "CheckpointLoaderSimple":
            out["底模"] = ins.get("ckpt_name", "")
        elif ct == "UNETLoader":
            out["底模"] = ins.get("unet_name", "")
        elif ct == "LoraLoader":
            out["LoRA"].append(f"{ins.get('lora_name','')}（模型 {ins.get('strength_model')} / 文本 {ins.get('strength_clip')}）")
        elif ct == "LoraLoaderModelOnly":
            out["LoRA"].append(f"{ins.get('lora_name','')}（模型 {ins.get('strength_model')}）")
        elif ct == "CLIPTextEncode":
            texts.append(str(ins.get("text", "")))
        elif ct == "KSampler":
            out["采样"] = {
                "种子": ins.get("seed"),
                "步数": ins.get("steps"),
                "CFG": ins.get("cfg"),
                "采样器": ins.get("sampler_name"),
                "调度器": ins.get("scheduler"),
                "重绘幅度": ins.get("denoise"),
            }
        elif ct in ("EmptyLatentImage", "EmptyFlux2LatentImage"):
            out["尺寸"] = f"{ins.get('width')}x{ins.get('height')}（{ins.get('batch_size')} 张）"
        elif ct == "ControlNetLoader":
            out["ControlNet"] = ins.get("control_net_name", "")
        elif ct == "ControlNetApplyAdvanced":
            out["ControlNet"] += f"，强度 {ins.get('strength')}"
        elif ct == "IPAdapterAdvanced":
            out["参考图"] = f"IPAdapter 强度 {ins.get('weight')}，权重类型 {ins.get('weight_type')}，作用区间 {ins.get('start_at')}~{ins.get('end_at')}"
        elif ct == "IPAdapterUnifiedLoader":
            out["参考图"] += f"（预设 {ins.get('preset')}）"
        elif ct == "UpscaleModelLoader":
            out["放大模型"] = ins.get("model_name", "")
        elif ct in ("UltimateSDUpscaleNoUpscale", "UltimateSDUpscale", "UltimateSDUpscaleCustomSample"):
            # 分块细化。这类工作流没有 KSampler，步数/CFG/重绘幅度/种子都在这个节点上
            tile_wh = f"{ins.get('tile_width')}x{ins.get('tile_height')}"
            seam_mode = ins.get("seam_fix_mode") or "None"
            seam = (f"补缝 {seam_mode}（重绘 {ins.get('seam_fix_denoise')}，宽 {ins.get('seam_fix_width')}）"
                    if seam_mode != "None" else "不补缝")
            out["分块细化"] = {
                "节点": ct,
                "画布": "",
                "分块": tile_wh,
                "步数": ins.get("steps"),
                "CFG": ins.get("cfg"),
                "采样器": f"{ins.get('sampler_name')}/{ins.get('scheduler')}",
                "重绘幅度": ins.get("denoise"),
                "种子": ins.get("seed"),
                "拼接": f"{ins.get('mode_type') or 'Linear'}，{seam}",
                "边缘": f"边距 {ins.get('tile_padding')}，羽化 {ins.get('mask_blur')}",
            }
            src = ins.get("upscaled_image") or ins.get("image")
            if isinstance(src, list) and src:
                up = wf.get(str(src[0])) or {}
                uin = (up.get("inputs") or {}) if isinstance(up, dict) else {}
                if isinstance(up, dict) and up.get("class_type") == "ImageScale" and uin.get("width") and uin.get("height"):
                    out["分块细化"]["画布"] = f"{uin.get('width')}x{uin.get('height')}"
        elif ct == "LoadImage":
            out["源图"].append(str(ins.get("image", "")))
    if texts:
        out["正提示词"] = texts[0]
        if len(texts) > 1:
            out["负提示词"] = texts[1]
    return out


async def image_info(image: str = "auto", include_workflow: bool = False, __chat_id__: str = None) -> str:
    """查已有图的生成参数（底模/LoRA/种子/步数/CFG/尺寸/ControlNet/参考图），可连工作流一起返回。用户说“换模型重画但保持一致”“在这张基础上改”“这图什么参数出的”时先调它。
    
    :param image: 默认 auto（刚发的图/上一张出图）；也可写绝对路径或 output 文件名
    :param include_workflow: 是否连完整工作流 JSON 返回（要改工作流时 True）
    :return: 参数清单"""
    import os

    path = ""
    try:
        path = _resolve_image_path(image, __chat_id__)
    except ValueError as e:
        if "⛔" in str(e):
            return str(e)
        return f"找不到这张图：{e}"
    except Exception as e:
        return f"找不到这张图：{e}"
    if not path or not os.path.exists(path):
        try:
            _d, nm = _resolve_image(image, None, __chat_id__)
            path = _resolve_image_path(nm, __chat_id__) or ""
        except Exception:
            path = ""
    if not path or not os.path.exists(path):
        return "找不到这张图，先说清是哪一张（可以直接写文件名，比如 gen_00005_.png）。"

    wf = _read_png_workflow(path)
    if not wf:
        return f"{os.path.basename(path)} 里没有读到生成参数（可能是截图、或被压缩过、或不是 ComfyUI 直接出的图）。"

    s = _summ_workflow(wf)
    lines = [f"图：{os.path.basename(path)}"]
    for k in ("底模", "LoRA", "尺寸", "采样", "分块细化", "ControlNet", "参考图", "放大模型", "源图", "正提示词", "负提示词"):
        v = s.get(k)
        if not v:
            continue
        if isinstance(v, list):
            if not v:
                continue
            v = "；".join(str(x) for x in v)
        if isinstance(v, dict):
            v = "，".join(f"{kk} {vv}" for kk, vv in v.items() if vv not in (None, ""))
        lines.append(f"{k}：{v}")
    lora_names = []
    for node in (wf.values() if isinstance(wf, dict) else []):
        if not isinstance(node, dict):
            continue
        if node.get("class_type") in ("LoraLoader", "LoraLoaderModelOnly"):
            name = (node.get("inputs") or {}).get("lora_name", "")
            if name and name not in lora_names:
                lora_names.append(name)
    for lora_name in lora_names:
        note = _usage_note(lora_name)
        if note:
            lines.append(_format_usage_note(lora_name, note, full=False))

    if s.get("分块细化"):
        lines.append("→ 这是分块细化（Ultimate SD Upscale）产物：「分块细化」里的步数/CFG/重绘幅度/种子是逐块重绘用的，不是从零出图的参数；上面的「放大模型」只负责像素放大打底。想出同款效果，把这张图当输入图再做一次分块放大。")
    elif s.get("采样", {}).get("种子") is not None:
        lines.append("→ 想保持这张的构图一致，把上面的种子原样传给 draw/img2img 的 seed。")
    if include_workflow:
        import json as _json

        lines.append("")
        lines.append("完整工作流（可直接喂给 run_workflow 改）：")
        lines.append(_json.dumps(wf, ensure_ascii=False))
    return "\n".join(lines)


# ---------------------------------------------------------------- 改图类工具


def _prep(assets: dict, checkpoint: str, loras: str, family: str = "", no_default_lora: bool = False):
    """解析底模 + LoRA（和 draw 同一套规则，出错就抛 ValueError）。

    no_default_lora=True 时不再自动补 DEFAULT_LORA——DiT（Anima/MOSS）用不上
    SDXL 的默认 LoRA，硬挂上去只会加载一堆对不上的键（）。
    """
    ckpt = DEFAULT_CKPT
    if checkpoint and checkpoint.strip().lower() not in ("", "default", "默认"):
        ckpt, err = _resolve_ckpt(checkpoint, assets["checkpoints"])
        if err:
            raise ValueError(err)

    req = _parse_loras(loras)
    if loras and str(loras).strip().lower() in ("none", "no", "无", "不用"):
        req = []
    auto_default = not loras and not no_default_lora
    if auto_default:
        req = [] if _is_sd15(ckpt) else [(DEFAULT_LORA, 0.9)]

    resolved, unknown = [], []
    for name, w in req:
        hit = _pick(name, assets["loras"])
        if hit:
            # 负权重只是“没写权重”的占位，别拿 -1 真去加载（会反向作用把画风搞坏）。
            if float(w) < 0:
                w = _lora_default_weight(hit, family or _family_text(ckpt))
            resolved.append((hit, w))
        else:
            unknown.append(name)
    if unknown:
        raise ValueError(f"这几个 LoRA 找不到：{'; '.join(unknown)}")
    # 跨架构 LoRA 直接拒绝。自动补的默认 LoRA 不参与判定（它本来就配同名默认底模）。
    if not auto_default:
        guard = _lora_family_guard(family or _family_text(ckpt), resolved)
        if guard:
            raise LoraFamilyMismatch(guard)
    return ckpt, resolved


def _qprefix(ckpt: str, loras: list, quality_tags: str = "") -> str:
    if quality_tags:
        return quality_tags
    if any("nyalia" in n.lower() for n, _ in loras):
        return QUALITY
    if _is_sd15(ckpt):
        return "masterpiece, best quality, highres, ultra-detailed"
    return QUALITY


def _trigger(loras: list, prompt: str, panel: dict = None) -> list:
    """要补进提示词开头的触发词：nyalia 的硬编码词 + 面板里选中的词。"""
    words = []
    if any(TRIGGER in n.lower() for n, _ in loras) and TRIGGER not in str(prompt).lower():
        words.append(TRIGGER)
    for w in _panel_trigger_words(loras, panel, prompt):
        if w.lower() not in [x.lower() for x in words]:
            words.append(w)
    return words


def _lora_desc(loras: list) -> str:
    return "、".join(f"{n}（{w}）" for n, w in loras) or "无"


@bind_job_emitter
async def img2img(
    prompt: str,
    image: str = "auto",
    negative_prompt: str = "",
    denoise: float = 0.55,
    checkpoint: str = "",
    loras: str = "",
    steps: int = 0,
    cfg: float = -1.0,
    sampler: str = "",
    scheduler: str = "",
    seed: int = -1,
    batch_size: int = 1,
    upscale_scale: float = 1.0,
    upscale_denoise: float = 0.35,
    save_prefix: str = "edit/img2img",
    reference_image: str = "",
    reference_weight: float = 0.8,
    reference_preset: str = "",
    __event_emitter__=None,
    __chat_id__: str = None,
    __message_id__: str = None,
    __request__=None,
    __user__=None,
    __files__=None,
) -> str:
    """拿已有图重画，构图保留程度看 denoise。用户说“改成油画风/在这张基础上细化/换风格重画”时用。

    **只在 SD1.5 / SDXL / Illustrious / NoobAI 系可用。** Anima/MOSS（DiT）没有整张重画链路，
    调用会被直接拒绝并返回替代方案（inpaint 局部、或切 SDXL）；不要为了“改画风”硬调本工具。

    :param prompt: 英文标签，希望变成什么样
    :param image: 默认 auto（刚发的图/上一张出图）；也可写面板地址、绝对路径、output 文件名
    :param denoise: 0.2 微调画质，0.55 明显改风格，0.8 基本重画（默认 0.55）
    :param checkpoint: 留空用 Nyalia 擅人
    :param loras: 规则同 draw，none 为不用
    :param upscale_scale: 出完再放大几倍，1.0 不放大
    :param reference_image: 另给人脸/风格参考图挂 IPAdapter（锁长相）
    :param reference_weight: 0~1.5，默认 0.8；更贴 0.9，借气质 0.6
    :return: 结果说明"""
    checkpoint, loras, _panel = _apply_panel_defaults(
        checkpoint, loras, __request__, chat_id=__chat_id__
    )
    # 图生图的提示词同样必须是英文。
    _blocked = _prompt_needs_english(prompt, _panel)
    if _blocked:
        return _blocked
    prompt = _tagdict_normalize(prompt)  #   tag 别名归一
    latest_user_text = _latest_chat_user_text(__chat_id__)
    _turn_key, _turn_block = _turn_gate(__chat_id__, __message_id__, None, __request__)
    if _turn_block is not None:
        return _turn_block
    batch_size = _resolve_batch_size(batch_size, latest_user_text, _panel, maximum=8)
    # 「基于这张重出」要的是同一条件复现，不能被面板张数放大成一批。
    if "【基于这张重出】" in latest_user_text:
        batch_size = 1
    _fam = _family_of(checkpoint, [n for n, _ in _parse_loras(loras)])
    if _fam == "krea2":
        return _krea2_redirect("图生图")
    if _fam in ("moss", "anima"):
        # 拒绝时把替代路径说清楚，否则用户以为整条图生图链路都死了。
        return _dit_action_unsupported(_fam, "图生图") + (
            "\n如果只是要放大、不重画，直接说“把这张放大 2 倍”："
            "纯像素超分不需要加载底模，这条链路本身就能跑。"
        )
    try:
        assets = _load_assets()
        ckpt, resolved = _prep(assets, checkpoint, loras, _fam)
        data, name = _resolve_image(image, __files__, __chat_id__)
        w0, h0 = _img_size(data)
        src_name = _comfy_upload(data, name)
        ip_name = ""
        if str(reference_image or "").strip():
            rdata, rname = _resolve_image(reference_image, __files__, __chat_id__)
            ip_name = _comfy_upload(rdata, rname)
    except Exception as e:
        if isinstance(e, LoraFamilyMismatch):
            return str(e)
        return f"改图前就出问题了：{e}"

    _edit_notes = []
    steps = _pick_sampler_param(resolved, _panel, "steps", steps, 28, _edit_notes)
    cfg = _pick_sampler_param(resolved, _panel, "cfg", cfg, 6.0, _edit_notes)
    sampler = _pick_sampler_param(resolved, _panel, "sampler", sampler, "dpmpp_2m", _edit_notes)
    sampler = sampler if sampler in assets["samplers"] else "dpmpp_2m"
    scheduler = str(scheduler or "").strip() or "karras"
    scheduler = scheduler if scheduler in assets["schedulers"] else "karras"
    batch_size, batch_cap_note = _cap_batch_by_pixels(batch_size, w0, h0, upscale_scale or 1.0)
    # 改图时没给种子，就沿用这张源图自己的种子（消息里说「不同种子/换构图」时不套用）
    seed, _seed_note = _seed_from_request(latest_user_text, seed)
    if _seed_note:
        _edit_notes.append(_seed_note)
    sd = random.randint(1, 2**31 - 1) if int(seed) < 0 else int(seed)

    _q = _qprefix(ckpt, resolved)
    # 触发词若已经在质量词里（如美学提升的默认词就是 masterpiece），不再重复一遍
    _q_keys = {_prompt_token_key(t) for t in _prompt_tokens(_q)}
    trig = [t for t in _trigger(resolved, prompt, _panel) if _prompt_token_key(t) not in _q_keys]
    head = ", ".join([t for t in trig + [_q] if t])
    i2i_negative = _append_panel_negative(negative_prompt.strip() or DEFAULT_NEG, resolved, _panel)
    wf = _build_i2i(
        prompt=prompt.strip(),
        negative=i2i_negative,
        ckpt=ckpt,
        loras=resolved,
        image_name=src_name,
        denoise=float(denoise),
        steps=int(steps),
        cfg=float(cfg),
        sampler=sampler,
        scheduler=scheduler,
        seed=sd,
        batch=int(batch_size),
        upscale_scale=float(upscale_scale or 1.0),
        upscale_denoise=float(upscale_denoise),
        prefix=save_prefix,
        quality_prefix=head,
        ip_image=ip_name,
        ip_weight=float(reference_weight),
        ip_preset=str(reference_preset or "").strip() or "PLUS FACE (portraits)",
    )

    res = await _submit_and_wait(wf)
    if "error" in res:
        return res["error"]
    await _emit_images(
        res["images"], __event_emitter__, __chat_id__, __message_id__, __request__, __user__,
        panel_snapshot=_panel_snapshot(
            _panel, {}, {}, {}, ckpt, resolved, sd, batch_size,
            float(upscale_scale or 1), "latent" if float(upscale_scale or 1) > 1.001 else "",
            entry="img2img", notes=_edit_notes,
        ),
    )

    ow = int(w0 * (upscale_scale or 1.0)) if upscale_scale and upscale_scale > 1.001 else w0
    oh = int(h0 * (upscale_scale or 1.0)) if upscale_scale and upscale_scale > 1.001 else h0
    return (
        f"改好了，图已显示。\n"
        f"参考图：{name}（{w0}x{h0}）→ 输出 {ow}x{oh}\n"
        + (f"锁脸参考：{ip_name}（IPAdapter 强度 {reference_weight}）\n" if ip_name else "")
        + f"底模：{ckpt}\nLoRA：{_lora_desc(resolved)}\n"
        + f"重绘幅度：{denoise}，{steps} 步，CFG {cfg}，种子 {sd}，共 {batch_size} 张\n"
        + (f"设置说明：{'；'.join(_edit_notes)}\n" if _edit_notes else "")
        + f"耗时：{res['seconds']} 秒\n"
        + f"实际提示词：{(head + ', ' if head else '') + prompt.strip()}"
        + PROMPT_REPLY_HINT
    )


@bind_job_emitter
async def inpaint(
    prompt: str,
    image: str = "auto",
    mask: str = "",
    mask_box: str = "",
    negative_prompt: str = "",
    denoise: float = 0.85,
    grow: int = 12,
    feather: int = 0,
    checkpoint: str = "",
    loras: str = "",
    steps: int = 0,
    cfg: float = -1.0,
    sampler: str = "",
    scheduler: str = "",
    seed: int = -1,
    save_prefix: str = "edit/inpaint",
    reference_image: str = "",
    reference_weight: float = 0.8,
    reference_preset: str = "",
    inpaint_cn: str = "auto",
    cn_strength: float = 1.0,
    __event_emitter__=None,
    __chat_id__: str = None,
    __message_id__: str = None,
    __request__=None,
    __user__=None,
    __files__=None,
) -> str:
    """局部重绘：只改指定区域。用户说“帽子换红/背景换海边/把手修好”时用。
    
    :param prompt: 该区域里应出现什么（英文；用户说中文时由你转写成英文自然语言，写全这一整块该有的东西）
    :param image: 默认 auto（刚发的图/上一张出图）
    :param mask: 遮罩图（白=改，黑=不动），路径或文件名；留空用 mask_box
    :param mask_box: 「上半」「下半」「左半」「右半」「中间」「全图」，或 "x,y,宽,高"（0~1 小数，多个用分号）
    :param denoise: 区域内重绘幅度，默认 0.85。换物种/换物件（猫→狗、杯子→花）0.95~1.0；只换颜色或花纹（灰猫→橘猫、红裙→蓝裙）0.8~0.9，先从 0.85 试，旧颜色没盖住再加；手部/手指结构修复 0.9 左右
    :param grow: 区域词/自动遮罩额外外扩像素，默认 12；图库画笔遮罩已含柔边，不再叠加
    :param feather: 边缘高斯过渡宽度（原图像素），未指定按图自动；图库圈选保存的值（含 0=硬边）经同名 JSON 传入。要“过渡柔一点”加大，要“边界清楚”减小
    :param loras: 规则同 draw
    :param reference_image: 人脸/风格参考图，挂 IPAdapter 保长相。**仅 SD 链**，Anima/MOSS 会忽略/拒绝
    :param inpaint_cn: auto=按底模自动；off=关闭走经典遮罩；也可给 ControlNet 文件名关键词强制指定
    :param cn_strength: 结构引导强度 0~1.5，默认 1.0；姿势被带偏降到 0.7~0.85
    写法要点：prompt 要写“填满这块区域的一整个东西”（如 a whole orange tabby cat, full body, sitting on the table），
    并写明朝向与脑袋完整；不要只写零件，否则旧的会残一半。要纯色时正向写 solid uniform orange fur, flat even coat color, no pattern，
    并把 tabby/striped fur/stripes/dark stripes 放进 negative_prompt（只写 no stripes 往往不听）。
    框切断了原物体时，框外那半截会留着——提醒用户重涂或“扩大一圈”把整个物体框进来。
    :return: 结果说明"""
    _turn_key, _turn_block = _turn_gate(__chat_id__, __message_id__, None, __request__)
    if _turn_block is not None:
        return _turn_block
    checkpoint, loras, _panel = _apply_panel_defaults(
        checkpoint, loras, __request__, chat_id=__chat_id__
    )
    # 局部重绘的提示词同样必须是英文（只有这一块区域要出现什么）。
    _blocked = _prompt_needs_english(prompt, _panel)
    if _blocked:
        return _blocked
    prompt = _tagdict_normalize(prompt)  #   tag 别名归一
    parsed_loras = _parse_loras(loras)
    _fam = _family_of(checkpoint, [n for n, _ in parsed_loras])
    if not _mask_belongs_to_latest_user(mask, __chat_id__):
        return "已跳过一条不属于最新圈选请求的旧遮罩工具调用；只处理用户最新发送的局部重绘。"
    if _fam == "krea2":
        return _krea2_redirect("局部重绘") + "\n（想把指定区域换成别的东西，用 krea2_edit 配 general_edit_v2 就够，不必出遮罩）"
    try:
        assets = _load_assets()
        if _fam in ("moss", "anima"):
            # DiT 链不能走旧 checkpoint/LoRA 解析；图像和遮罩预处理仍可复用。
            ckpt, resolved = str(checkpoint or ""), []
        else:
            ckpt, resolved = _prep(assets, checkpoint, loras, _fam)
        data, name = _resolve_image(image, __files__, __chat_id__)
        w0, h0 = _img_size(data)
        if _fam in ("moss", "anima"):
            align = _size_alignment(_fam)
            aw, ah = _snap_size(w0, align), _snap_size(h0, align)
            if (aw, ah) != (w0, h0):
                import io

                from PIL import Image

                with Image.open(io.BytesIO(data)) as im:
                    data = _png(im.convert("RGB").resize((aw, ah), Image.LANCZOS))
                w0, h0 = aw, ah
        src_name = _comfy_upload(data, name)
        requested_feather = int(feather or 0)
        mask_settings = _mask_edit_settings(mask, __chat_id__) if str(mask or "").strip() else {}
        sidecar_feather = mask_settings.get("feather")
        sidecar_has_number = (
            isinstance(sidecar_feather, (int, float)) and not isinstance(sidecar_feather, bool)
        )
        if requested_feather > 0:
            fe = max(0, min(300, requested_feather))
        elif sidecar_has_number:
            fe = max(0, min(300, int(sidecar_feather)))
        else:
            fe = _auto_feather(w0, h0)

        # 图库画笔的柔边预览已经按“原始笔迹 + 向外 feather”展示；再叠加固定 grow
        # 会让实际遮罩比用户看到的大一圈，且显式 feather=0 也无法得到硬边。
        # 只有区域词/旧客户端自动遮罩才保留额外外扩。
        gallery_controlled = (
            str(mask_settings.get("source") or "") == "comfyui-gallery-mask"
            and (requested_feather > 0 or sidecar_has_number)
        )
        mask_grow = 0 if gallery_controlled else max(0, int(grow))

        mask_name = ""
        mask_bytes = b""
        if str(mask or "").strip():
            mdata, mname = _resolve_image(mask, None, __chat_id__)
            if _mask_matches_source_image(image, name, mask, mname, mask_settings):
                return (
                    "已停止本次局部重绘：mask 参数被填成了原图或普通生成图，而不是圈选导出的黑白遮罩。"
                    "请使用用户消息中【遮罩】后面的 mask_*.png 路径；若没有遮罩文件，应改用 mask_box 区域描述。"
                )
            mask_bytes = _feather_mask(_grow_mask(_mask_from_image(mdata, w0, h0), mask_grow), fe)
            mask_name = _comfy_upload(mask_bytes, "mask_user.png")
        else:
            boxes = _region_boxes(mask_box)
            if not boxes:
                return "局部重绘得知道改哪块：要么给遮罩图，要么说「上半 / 下半 / 中间 / 0,0,1,0.4」这样的区域。只想整张润色的话用 img2img。"
            mask_bytes = _feather_mask(_grow_mask(_mask_png(w0, h0, boxes), mask_grow), fe)
            mask_name = _comfy_upload(mask_bytes, "mask_auto.png")
        ip_name = ""
        if str(reference_image or "").strip():
            rdata, rname = _resolve_image(reference_image, __files__, __chat_id__)
            ip_name = _comfy_upload(rdata, rname)

        if _fam in ("moss", "anima"):
            if str(reference_image or "").strip():
                return _dit_action_unsupported(_fam, "带锁脸参考的局部重绘")

            dit_loras = []
            for lname, weight in parsed_loras:
                hit = _pick_lora(lname, assets, _fam)
                if not hit:
                    return f"这几个 LoRA 找不到：{lname}。"
                if weight < 0:
                    weight = _lora_default_weight(hit, _fam)
                dit_loras.append((hit, float(weight)))

            # 跨架构 LoRA 直接拒绝。
            _fam_guard = _lora_family_guard(_fam, dit_loras)
            if _fam_guard:
                return _fam_guard

            stack = _resolve_dit_stack(assets, _fam, checkpoint)
            # 采样参数优先级：当轮显式指定 > LoRA 固定值（作者示范参数）> 底模配方
            _edit_notes = []
            use_steps = _pick_sampler_param(dit_loras, _panel, "steps", steps, stack["steps"], _edit_notes)
            use_cfg = _pick_sampler_param(dit_loras, _panel, "cfg", cfg, stack["cfg"], _edit_notes)
            use_sampler = _pick_sampler_param(dit_loras, _panel, "sampler", sampler, stack["sampler"], _edit_notes)
            use_scheduler = str(scheduler or "").strip() or stack["scheduler"]
            if use_sampler not in assets.get("samplers", []):
                low = [s for s in assets.get("samplers", []) if use_sampler.lower() in s.lower()]
                if not low:
                    return f"当前 ComfyUI 不支持采样器 {use_sampler}。"
                use_sampler = low[0]
            if use_scheduler not in assets.get("schedulers", []):
                low = [s for s in assets.get("schedulers", []) if use_scheduler.lower() in s.lower()]
                if not low:
                    return f"当前 ComfyUI 不支持调度器 {use_scheduler}。"
                use_scheduler = low[0]

            dit_prompt = _dit_prompt(_fam, prompt, dit_loras, panel=_panel)
            dit_negative = _dit_negative(_fam, negative_prompt, loras=dit_loras, panel=_panel)
            dit_seed = random.randint(1, 2**31 - 1) if int(seed) < 0 else int(seed)
            _sw, _sh, _simg, _smask = _inpaint_sample_assets(data, mask_bytes, w0, h0)
            wf = _build_dit_inpaint(
                stack=stack,
                prompt=dit_prompt,
                negative=dit_negative,
                loras=dit_loras,
                image_name=src_name,
                mask_name=mask_name,
                steps=max(1, min(150, use_steps)),
                cfg=max(0.1, min(30.0, use_cfg)),
                sampler=use_sampler,
                scheduler=use_scheduler,
                seed=dit_seed,
                denoise=float(denoise),
                prefix=save_prefix if save_prefix and save_prefix != "nyalia/inpaint" else f"{_fam}/inpaint",
                orig_w=w0,
                orig_h=h0,
                sample_image_name=_simg,
                sample_mask_name=_smask,
            )
            dit_res = await _submit_and_wait(wf)
            if "error" in dit_res:
                return dit_res["error"]
            await _emit_images(
                dit_res["images"], __event_emitter__, __chat_id__, __message_id__, __request__, __user__,
                panel_snapshot=_panel_snapshot(
                    _panel, {}, {}, {}, stack["dit"], dit_loras, dit_seed, 1, 1,
                    entry="inpaint", notes=_edit_notes,
                ),
            )
            lora_desc = "、".join(f"{n}（{w:g}）" for n, w in dit_loras) or "无"
            _cap_note = (
                f"，采样画布 {_sw}x{_sh}（原图 {w0}x{h0}，超面积上限自动压缩，圈外像素仍是原图）"
                if (_sw and _sh)
                else ""
            )
            return (
                f"局部改好了，图已显示。\n"
                f"原图：{name}（{w0}x{h0}），改动位置：{'遮罩图 ' + mask if str(mask or '').strip() else '区域「' + mask_box + '」'}\n"
                f"架构：{_fam.upper()} 原生遮罩采样（暂无专用 inpaint ControlNet，复杂姿势建议缩小范围并提高重绘幅度）\n"
                f"底模：{stack['dit']}\nLoRA：{lora_desc}\n"
                f"重绘幅度：{denoise}，外扩 {mask_grow}px，边缘过渡 {fe}px，{use_steps} 步，"
                f"{use_sampler}/{use_scheduler}，CFG {use_cfg:g}，种子 {dit_seed}，耗时 {dit_res['seconds']} 秒{_cap_note}\n"
                + (f"设置说明：{'；'.join(_edit_notes)}\n" if _edit_notes else "")
                + f"实际提示词：{dit_prompt}"
                + PROMPT_REPLY_HINT
            )

        cn_name, cn_kind = _pick_inpaint_cn(assets, ckpt, inpaint_cn)
        cn_hint_name = ""
        if cn_name and mask_bytes:
            # 挖空涂黑的原图：SD1.5 inpaint CN 直接吃；AliMama 节点若自带涂黑逻辑，黑上再乘也无副作用
            cn_hint_name = _comfy_upload(_blackout_masked(data, mask_bytes), "mask_black.png")
    except Exception as e:
        if isinstance(e, LoraFamilyMismatch):
            return str(e)
        return f"局部重绘前就出问题了：{e}"

    _edit_notes = []
    steps = _pick_sampler_param(resolved, _panel, "steps", steps, 30, _edit_notes)
    cfg = _pick_sampler_param(resolved, _panel, "cfg", cfg, 6.0, _edit_notes)
    sampler = _pick_sampler_param(resolved, _panel, "sampler", sampler, "dpmpp_2m", _edit_notes)
    sampler = sampler if sampler in assets["samplers"] else "dpmpp_2m"
    scheduler = str(scheduler or "").strip() or "karras"
    scheduler = scheduler if scheduler in assets["schedulers"] else "karras"
    sd = random.randint(1, 2**31 - 1) if int(seed) < 0 else int(seed)

    _q = _qprefix(ckpt, resolved)
    # 触发词若已经在质量词里（如美学提升的默认词就是 masterpiece），不再重复一遍
    _q_keys = {_prompt_token_key(t) for t in _prompt_tokens(_q)}
    trig = [t for t in _trigger(resolved, prompt, _panel) if _prompt_token_key(t) not in _q_keys]
    head = ", ".join([t for t in trig + [_q] if t])
    inpaint_negative = _append_panel_negative(negative_prompt.strip() or DEFAULT_NEG, resolved, _panel)
    _cap_sw, _cap_sh, _cap_img, _cap_mask = _inpaint_sample_assets(data, mask_bytes, w0, h0)
    wf = _build_inpaint(
        prompt=prompt.strip(),
        negative=inpaint_negative,
        ckpt=ckpt,
        loras=resolved,
        image_name=src_name,
        mask_name=mask_name,
        denoise=float(denoise),
        grow=int(mask_grow),
        steps=int(steps),
        cfg=float(cfg),
        sampler=sampler,
        scheduler=scheduler,
        seed=sd,
        prefix=save_prefix,
        quality_prefix=head,
        ip_image=ip_name,
        ip_weight=float(reference_weight),
        ip_preset=str(reference_preset or "").strip() or "PLUS FACE (portraits)",
        cn_name=cn_name,
        cn_kind=cn_kind,
        cn_strength=float(cn_strength),
        cn_hint_name=cn_hint_name,
        orig_w=w0,
        orig_h=h0,
        sample_image_name=_cap_img,
        sample_mask_name=_cap_mask,
    )

    res = await _submit_and_wait(wf)
    if "error" in res:
        return res["error"]
    await _emit_images(
        res["images"], __event_emitter__, __chat_id__, __message_id__, __request__, __user__,
        panel_snapshot=_panel_snapshot(
            _panel, {}, {}, {}, ckpt, resolved, sd, 1, 1,
            entry="inpaint", notes=_edit_notes,
        ),
    )
    where = f"遮罩图 {mask}" if str(mask or "").strip() else f"区域「{mask_box}」"
    if cn_name:
        kind_desc = "AliMama inpaint" if cn_kind == "alimama" else "SD1.5 inpaint ControlNet"
        struct_line = f"结构引导：{cn_name}（{kind_desc}，强度 {cn_strength}）\n"
    else:
        struct_line = "结构引导：无专用 inpaint 模型，走经典遮罩重绘（大幅改动时姿势/轮廓可能漂移）\n"
    return (
        f"局部改好了，图已显示。\n"
        f"原图：{name}（{w0}x{h0}），改动位置：{where}\n"
        + (f"锁脸参考：{ip_name}（IPAdapter 强度 {reference_weight}）\n" if ip_name else "")
        + struct_line
        + f"底模：{ckpt}\nLoRA：{_lora_desc(resolved)}\n"
        f"重绘幅度：{denoise}，外扩 {mask_grow}px，边缘过渡 {fe}px，{steps} 步，CFG {cfg}，种子 {sd}\n"
        + (f"设置说明：{'；'.join(_edit_notes)}\n" if _edit_notes else "")
        + f"耗时：{res['seconds']} 秒\n"
        f"实际提示词：{(head + ', ' if head else '') + prompt.strip()}"
        + PROMPT_REPLY_HINT
    )


@bind_job_emitter
async def upscale_image(
    image: str = "auto",
    scale: float = 2.0,
    denoise: float = -1.0,
    blend: float = 0.4,
    sharpen: float = 0.0,
    prompt: str = "",
    checkpoint: str = "",
    loras: str = "",
    steps: int = 0,
    cfg: float = -1.0,
    sampler: str = "",
    scheduler: str = "",
    seed: int = -1,
    save_prefix: str = "edit/upscale",
    __event_emitter__=None,
    __chat_id__: str = None,
    __message_id__: str = None,
    __request__=None,
    __user__=None,
    __files__=None,
) -> str:
    """放大一张图：Anima/MOSS 默认直接 lanczos 放大 + 分块细化（不经像素超分，保笔触）；SD 系有 ESRGAN 走真放大，没有才用潜空间放大。
    
    :param image: 默认 auto（刚发的图/上一张出图）
    :param scale: 放大倍数，默认 2.0
    :param denoise: 细化重绘幅度。留空（-1）时 Anima/MOSS 默认 0.08（直接 lanczos 放大到目标尺寸 +
        UltimateSDUpscaleNoUpscale 分块细化，1024 一块、半块补缝，不走 4x 像素超分），SD 系沿用 0.35；
        想多补细节可显式给 0.12~0.18，想只做纯像素超分给 0。
        Anima/MOSS 只在小块里重解释噪声，主体/脸/笔触不会被磨平；代价是每块采样较慢。
        目标超过 6.5MP 时先在 6.5MP 上分块细化，末尾纯像素补到目标；超过 40MP 自动跳过细化。
    :param blend: 仅「全图细化」链用（SD 系、或 DiT 缺分块节点时的回落）。分块链没有 ImageBlend，
        传了也不起作用。细化结果占多少，剩下按原像素图融回，默认 0.4（保留 60% 原笔触）。
        1 = 完全用细化结果（笔触会被 VAE 重建抹软）；想要更厚涂可以降到 0.35。
    :param sharpen: 仅 DiT 细化用。收尾的轻锐化强度 0~1.5，默认 0（不锐化，用户认为锐化反而伤笔触）。
        只有用户明确说要更锐/更硬才给 0.35~0.6，超过 0.6 会出硬边与噪点。
    :param prompt: 可选，补细节时强调的内容
    :param loras: 规则同 draw
    :param steps: 细化步数；不填用 LoRA 固定值，再没有就是 20
    :param cfg: 细化引导系数；不填用 LoRA 固定值，再没有就是 5
    :param sampler: 细化采样器；不填用 LoRA 固定值，再没有就是 dpmpp_2m
    :param scheduler: 细化调度器；不填用 LoRA 固定值，再没有就是 karras
    跨架构 LoRA 会被直接拒绝；被拒只代表这次没执行，不代表该底模不支持放大本身。
    :return: 结果说明"""
    _turn_key, _turn_block = _turn_gate(__chat_id__, __message_id__, None, __request__)
    if _turn_block is not None:
        return _turn_block
    checkpoint, loras, _panel = _apply_panel_defaults(
        checkpoint, loras, __request__, chat_id=__chat_id__
    )
    # 带细化的放大也要英文提示词（纯像素超分不传 prompt，不受影响）。
    _blocked = _prompt_needs_english(prompt, _panel)
    if _blocked:
        return _blocked
    prompt = _tagdict_normalize(prompt)  #   tag 别名归一
    _fam = _family_of(checkpoint, [n for n, _ in _parse_loras(loras)])
    if _fam == "krea2":
        return _krea2_redirect("放大（细化）") + "\n纯像素超分（denoise=0）不加载底模，仍然可用"
    _dit_family = _fam in ("moss", "anima")
    # Anima/MOSS 放大默认走「原图直接 lanczos 放大 + 分块细化 denoise 0.08」，
    # 不经 4x 像素超分（否则笔触会被磨平）。denoise=0 仍可显式要纯像素超分。
    if float(denoise) < 0:
        denoise = 0.35 if not _dit_family else 0.08
    try:
        _info_up = _object_info()
        up_models = _enum(_info_up, "UpscaleModelLoader", "model_name")
        _usdu_ok_up = bool(_usdu_available(_info_up))
    except Exception:
        up_models = []
        _usdu_ok_up = False
    up_model = _pick("ultrasharp", up_models) or (up_models[0] if up_models else "")
    if _dit_family and not up_model and not (_usdu_ok_up and float(denoise) > 0.01):
        # 真实原因不是“节点没接”，而是本地没有超分模型、退不到潜空间放大。
        _note_reject_progress(f"{_fam.upper()} 没有可用的超分模型，没有放大")
        return (
            f"{_fam.upper()} 底模这条链路不做潜空间放大（那一步要加载底模重新采样），"
            "而本地现在没找到可用的超分模型（UpscaleModelLoader 列表是空的）。"
            "装一个 4x-UltraSharp 之类的放大模型后就能直接放大；"
            "急着出也可以临时切到 SDXL/Illustrious/NoobAI 底模走潜空间放大。"
        )
    try:
        assets = _load_assets()
        # DiT 系不套 SDXL 的默认 LoRA（nyalia 那些键对不上 Anima/MOSS 的 UNET）。
        ckpt, resolved = _prep(assets, checkpoint, loras, _fam, no_default_lora=_dit_family)
        data, name = _resolve_image(image, __files__, __chat_id__)
        w0, h0 = _img_size(data)
        src_name = _comfy_upload(data, name)
    except Exception as e:
        if isinstance(e, LoraFamilyMismatch):
            return str(e)
        return f"放大前就出问题了：{e}"

    # 放大没给种子时沿用源图自己的种子，细化那一遍的噪声就和原图一致，
    # 内容漂移小得多（放大仍是「超分 + 细化」，不是逐像素复制）。
    _up_text = _latest_chat_user_text(__chat_id__)
    seed, _seed_note = _seed_from_request(_up_text, seed)
    sd = random.randint(1, 2**31 - 1) if int(seed) < 0 else int(seed)
    tw, th = int(w0 * scale) // 8 * 8, int(h0 * scale) // 8 * 8

    # 改成和 draw 的二次放大同一条分块链（UltimateSDUpscaleNoUpscale）。
    # 之前这里是全图 VAEEncode+KSampler，大图会被整体重新解释一次，"放大后内容变了"。
    # 分块只在小块内重解释噪声，主体/脸/构图稳；代价是同尺寸约 2 倍耗时。
    # 面积超过 6.5MP 时先在 6.5MP 上分块细化，末尾再纯像素补到目标（补像素不改内容）。
    # 分块链里没有 ImageBlend，blend/sharpen 只对回落的全图链有效。
    _TILED_REFINE_MAX = 40_000_000
    _dit_stack = None
    _dit_refine_note = ""
    _up_tiled = False
    if _dit_family and float(denoise) > 0.01:
        if tw * th > _TILED_REFINE_MAX:
            _dit_refine_note = (
                f"（目标 {tw * th / 1e6:.1f}MP 超过 {_fam.upper()} 分块细化上限 40MP，"
                "这次只做纯像素放大，不再叠细化）"
            )
        else:
            try:
                _dit_stack = _resolve_dit_stack(assets, _fam, ckpt)
            except Exception as e:
                _dit_refine_note = f"（{_fam.upper()} 细化链没备好：{e}；这次只做纯像素放大）"
            if _dit_stack and _usdu_ok_up:
                # DiT 的潜空间对齐比 SD 更严，细化前把目标尺寸再对齐一次。
                _fit = _size_alignment(_fam)
                tw, th = _snap_size(tw, _fit), _snap_size(th, _fit)
                _up_tiled = True
            elif _dit_stack:
                _dit_stack = None
                _dit_refine_note = "（本地缺 UltimateSDUpscaleNoUpscale，DiT 分块细化不可用）"
    if _dit_family and not up_model and not _up_tiled:
        return (
            f"{_fam.upper()} 这次没法放大：没有可用的超分模型，分块细化也没走成"
            f"{_dit_refine_note or '（可能目标太大或缺节点）'}。"
        )

    _def_steps = int(_dit_stack["steps"]) if _dit_stack else 20
    _def_cfg = float(_dit_stack["cfg"]) if _dit_stack else 5.0
    _def_sampler = _dit_stack["sampler"] if _dit_stack else "dpmpp_2m"
    _def_sched = _dit_stack["scheduler"] if _dit_stack else "karras"
    # 细化的采样参数也走「当轮显式 > LoRA 固定值 > 本链路默认」。
    # DiT 的默认值取它自己的配方（Anima 30 步 / CFG 4 / er_sde / simple）。
    _up_notes = []
    steps = _pick_sampler_param(resolved, _panel, "steps", steps, _def_steps, _up_notes)
    cfg = _pick_sampler_param(resolved, _panel, "cfg", cfg, _def_cfg, _up_notes)
    sampler = _pick_sampler_param(resolved, _panel, "sampler", sampler, _def_sampler, _up_notes)
    sampler = sampler if sampler in assets["samplers"] else _def_sampler
    scheduler = str(scheduler or "").strip() or _def_sched
    scheduler = scheduler if scheduler in assets["schedulers"] else _def_sched
    if _dit_family and up_model and not _dit_stack:
        # 纯像素放大既不采样也不碰提示词。步数/CFG/采样器说明、质量前缀、
        # 触发词、负向全都不参与，别写进结果和快照，也别让“固定词没注入”这类说明误报。
        _up_notes = []
        _q, trig, head, up_negative = "", [], "", ""
    else:
        # DiT 细化不套 SDXL 的 masterpiece / best quality 那套质量词。
        _q = "" if _dit_family else _qprefix(ckpt, resolved)
        # 触发词若已经在质量词里（如美学提升的默认词就是 masterpiece），不再重复一遍
        _q_keys = {_prompt_token_key(t) for t in _prompt_tokens(_q)}
        trig = [t for t in _trigger(resolved, prompt, _panel) if _prompt_token_key(t) not in _q_keys]
        head = ", ".join([t for t in trig + [_q] if t])
        up_negative = _append_panel_negative(DEFAULT_NEG, resolved, _panel)

    note = ""
    refine = None
    if _dit_stack and _up_tiled:
        # Anima/MOSS 直接用 lanczos 放大到目标尺寸，再走分块细化（不经像素超分，保笔触）。
        wf = _build_dit_esrgan_refine(
            stack=_dit_stack,
            prompt=_head_pos(head, prompt.strip()),
            negative=up_negative,
            loras=resolved,
            image_name=src_name,
            up_model=up_model,
            target_w=tw,
            target_h=th,
            steps=int(steps),
            cfg=float(cfg),
            sampler=sampler,
            scheduler=scheduler,
            seed=sd,
            denoise=float(denoise),
            prefix=save_prefix,
            blend=float(blend),
            sharpen=float(sharpen or 0.0),
            tiled=True,
            skip_pixel_upscale=True,
        )
        mode = f"直接 lanczos 放大（{tw}×{th}）+ {_fam.upper()} 分块细化 {float(denoise):g}（不经像素超分）"
        if tw * th > 6_500_000:
            mode += f"，先细化到 ≈6.5MP 再补到 {tw}×{th}"
        if float(sharpen or 0.0) > 0.01:
            mode += f" + 轻锐化 {float(sharpen):g}"
    elif up_model:
        refine = None
        if _dit_stack:
            # Anima/MOSS 用自己的 DiT 链细化（UNETLoader + VAEEncode + KSampler），
            # 底模、LoRA、提示词全部沿用当前这条链，不碰 SDXL。
            wf = _build_dit_esrgan_refine(
                stack=_dit_stack,
                prompt=_head_pos(head, prompt.strip()),
                negative=up_negative,
                loras=resolved,
                image_name=src_name,
                up_model=up_model,
                target_w=tw,
                target_h=th,
                steps=int(steps),
                cfg=float(cfg),
                sampler=sampler,
                scheduler=scheduler,
                seed=sd,
                denoise=float(denoise),
                prefix=save_prefix,
                blend=float(blend),
                sharpen=float(sharpen or 0.0),
                tiled=bool(_up_tiled),
            )
            mode = f"ESRGAN 真放大（{up_model}）+ {_fam.upper()} 细化 {float(denoise):g}"
            if not _up_tiled and 0.0 < float(blend) < 0.999:
                mode += f"，原笔触保留 {round((1.0 - float(blend)) * 100)}%"
            if float(sharpen or 0.0) > 0.01:
                mode += f" + 轻锐化 {float(sharpen):g}"
        else:
            if float(denoise) > 0.01:
                if _dit_family:
                    # 想细化但没备好 DiT 链（超 4.5MP 或缺节点），说清为什么只剩纯放大。
                    note = _dit_refine_note or "（Anima/MOSS 底模这次只做纯像素放大，不叠加细化重绘）"
                elif tw * th > 16_000_000:
                    note = "（目标超过 1600 万像素，这次只做纯放大，不叠加细化，免得显存吃紧）"
                else:
                    refine = {
                        "ckpt": ckpt,
                        "loras": resolved,
                        "prompt": prompt.strip(),
                        "negative": up_negative,
                        "quality_prefix": head,
                        "denoise": float(denoise),
                        "steps": int(steps),
                        "cfg": float(cfg),
                        "sampler": sampler,
                        "scheduler": scheduler,
                        "seed": sd,
                    }
            wf = _build_esrgan(src_name, up_model, tw, th, save_prefix, refine)
            mode = f"ESRGAN 真放大（{up_model}）" + (f" + 细化 {denoise}" if refine else "")
    else:
        wf = _build_i2i(
            prompt=prompt.strip(),
            negative=up_negative,
            ckpt=ckpt,
            loras=resolved,
            image_name=src_name,
            denoise=0.0,
            steps=int(steps),
            cfg=float(cfg),
            sampler=sampler,
            scheduler=scheduler,
            seed=sd,
            batch=1,
            upscale_scale=float(scale),
            upscale_denoise=float(denoise),
            prefix=save_prefix,
            quality_prefix=head,
        )
        mode = f"潜空间放大（没有 ESRGAN 模型）+ 重绘 {denoise}"

    res = await _submit_and_wait(wf)
    if "error" in res:
        return res["error"]
    # 纯像素放大既没加载底模也没挂 LoRA，快照别把它们写成"这次用了"。
    # DiT 带细化时底模和 LoRA 是真用了的，照实写。
    if _dit_family and up_model and not _dit_stack:
        _snap_ckpt, _snap_loras = "（未加载，纯像素放大）", []
        _panel = dict(_panel)
        _panel["_last_triggers"] = []
        _panel["_last_fixed_negative"] = ""
    else:
        # DiT 细化实际加载的是 stack 里的 UNET，快照按它写（_prep 解析出的 ckpt
        # 在这里可能是 SDXL 的默认底模，写进去会和实际工作流对不上）。
        _snap_ckpt = (_dit_stack["dit"] if _dit_stack else ckpt)
        _snap_loras = resolved
    await _emit_images(
        res["images"], __event_emitter__, __chat_id__, __message_id__, __request__, __user__,
        panel_snapshot=_panel_snapshot(
            _panel, {}, {}, {}, _snap_ckpt, _snap_loras, sd, 1, float(scale or 1),
            # /分块细化标 refine，纯 ESRGAN 标 pixel，只有潜空间放大才标 latent。
            ("refine" if _dit_stack else ("pixel" if up_model else "latent")) if float(scale or 1) > 1.001 else "",
            entry="upscale",
            notes=[mode],
        ),
    )
    return (
        f"放大了，图已显示。\n"
        f"原图：{name}（{w0}x{h0}）→ {tw}x{th}\n"
        f"方式：{mode}{note}\n"
        + (
            f"底模：{_dit_stack['dit']}（{_fam.upper()} 独立链），LoRA：{_lora_desc(resolved)}\n"
            if _dit_stack
            else (
                "底模：未加载（纯像素放大，不经过底模）\n"
                if _dit_family
                else f"底模：{ckpt}，LoRA：{_lora_desc(resolved)}\n"
            )
        )
        + (
            f"细化参数：{steps} 步，CFG {cfg:g}，{sampler} / {scheduler}\n"
            if (refine or _dit_stack) and float(denoise) > 0.01
            else ""
        )
        + (f"设置说明：{'；'.join(_up_notes)}\n" if _up_notes else "")
        + (f"{_seed_note}\n" if _seed_note else "")
        + f"耗时：{res['seconds']} 秒"
    )


_CN_ALIAS = (
    ("pyracanny", "pyracanny", "PyraCannyPreprocessor"),
    ("canny", "canny", "CannyEdgePreprocessor"),
    ("边缘", "canny", "CannyEdgePreprocessor"),
    ("描边", "canny", "CannyEdgePreprocessor"),
    ("轮廓", "canny", "CannyEdgePreprocessor"),
    ("动漫线", "lineart_anime", "AnimeLineArtPreprocessor"),
    ("线稿", "lineart", "LineArtPreprocessor"),
    ("lineart", "lineart", "LineArtPreprocessor"),
    ("深度", "depth", "DepthAnythingV2Preprocessor"),
    ("depth", "depth", "DepthAnythingV2Preprocessor"),
    ("姿态", "openpose", "OpenposePreprocessor"),
    ("骨架", "openpose", "OpenposePreprocessor"),
    ("pose", "openpose", "OpenposePreprocessor"),
    ("软边", "softedge", "HEDPreprocessor"),
    ("softedge", "softedge", "HEDPreprocessor"),
    ("涂鸦", "scribble", "ScribblePreprocessor"),
    ("scribble", "scribble", "ScribblePreprocessor"),
    ("线框", "mlsd", "M-LSDPreprocessor"),
    ("mlsd", "mlsd", "M-LSDPreprocessor"),
    ("法线", "normal", "MiDaS-NormalMapPreprocessor"),
    ("分块", "tile", "TilePreprocessor"),
    ("tile", "tile", "TilePreprocessor"),
    ("shuffle", "shuffle", "ShufflePreprocessor"),
)


@bind_job_emitter
async def controlnet(
    prompt: str,
    image: str = "auto",
    control_type: str = "canny",
    strength: float = 0.8,
    negative_prompt: str = "",
    checkpoint: str = "",
    loras: str = "",
    width: int = 0,
    height: int = 0,
    steps: int = 0,
    cfg: float = -1.0,
    sampler: str = "",
    scheduler: str = "",
    seed: int = -1,
    save_prefix: str = "edit/cn",
    __event_emitter__=None,
    __chat_id__: str = None,
    __message_id__: str = None,
    __request__=None,
    __user__=None,
    __files__=None,
) -> str:
    """ControlNet 控形：取参考图轮廓/线稿/深度/姿态画新图。本地 ControlNet 都是 SD1.5，默认 anything-v5 底模，长边压到 896 内。
    
    :param prompt: 想画成什么样（英文标签）
    :param image: 默认 auto（刚发的图/上一张出图）
    :param control_type: 姿态(openpose)/深度(depth)/边缘(canny)/线稿(lineart)/动漫线(lineart_anime)/软边(softedge)/涂鸦(scribble)
    :param strength: 控制强度 0~1，默认 0.8
    :param checkpoint: 留空用 anything-v5
    :param loras: 规则同 draw
    :param width: 0 表示按参考图（height 同）
    :return: 结果说明"""
    _turn_key, _turn_block = _turn_gate(__chat_id__, __message_id__, None, __request__)
    if _turn_block is not None:
        return _turn_block
    checkpoint, loras, _panel = _apply_panel_defaults(
        checkpoint, loras, __request__, chat_id=__chat_id__
    )
    _fam = _family_of(checkpoint, [n for n, _ in _parse_loras(loras)])
    if _fam == "krea2":
        return _krea2_redirect("ControlNet 控形")
    if _fam in ("moss", "anima"):
        return _dit_action_unsupported(_fam, "ControlNet 控形")
    prompt = _tagdict_normalize(prompt)  #   tag 别名归一
    try:
        info = _object_info()
        assets = {
            "checkpoints": _enum(info, "CheckpointLoaderSimple", "ckpt_name"),
            "loras": _enum(info, "LoraLoader", "lora_name"),
            "samplers": _enum(info, "KSampler", "sampler_name"),
            "schedulers": _enum(info, "KSampler", "scheduler"),
        }
        cn_models = _enum(info, "ControlNetLoader", "control_net_name")

        want = ""
        low = str(control_type or "").lower()
        for zh, key, _pn in _CN_ALIAS:
            if zh in low:
                want = key
                break
        if not want:
            want = low.strip() or "canny"

        if want in ("mlsd", "normal", "shuffle", "tile"):
            return (
                f"「{want}」这类还缺标注模型，没下载，全离线跑不了。\n"
                "现在能用的：姿态（openpose）、深度（depth）、线稿（lineart）、软边（softedge）、边缘（canny）。"
            )

        cn_name = _pick(want, cn_models)
        if not cn_name:
            cn_name = _pick(want.replace("lineart_anime", "lineart_anime").replace("_anime", ""), cn_models)
        if not cn_name:
            return f"没有「{want}」这类 ControlNet。本地有：{'; '.join(cn_models)}"

        if not checkpoint:
            checkpoint = "anything"
        # ControlNet 固定走 SD1.5，这里只拦 Anima/MOSS 这类跨链 LoRA；
        # SD1.5 与 SDXL 的 LoRA 靠文件名分不出来，不做猜测性拦截。
        ckpt, resolved = _prep(assets, checkpoint, loras, "sdxl")
        if not _is_sd15(ckpt):
            return f"ControlNet 只有 SD1.5 的（{'; '.join(cn_models[:3])}…），当前底模是 {ckpt}，对不上。改用 anything-v5 这类 SD1.5 底模。"

        data, name = _resolve_image(image, __files__, __chat_id__)
        w0, h0 = _img_size(data)
    except Exception as e:
        if isinstance(e, LoraFamilyMismatch):
            return str(e)
        return f"ControlNet 开始前就出问题了：{e}"

    if not width or not height:
        width, height = _fit_sd15(w0, h0)
    width = max(512, int(width) // 64 * 64)
    height = max(512, int(height) // 64 * 64)

    use_aux = _aux_ready(want)
    hint_name, src_name, preproc = "", "", ""
    if use_aux:
        preproc = AUX_PREPROC[want]
        try:
            src_name = _comfy_upload(data, name)
        except Exception as e:
            return f"上传参考图失败：{e}"
    else:
        try:
            hint_name = _comfy_upload(_hint_map(data, want, width, height), f"hint_{want}.png")
        except Exception as e:
            return f"生成引导图失败：{e}"

    _edit_notes = []
    steps = _pick_sampler_param(resolved, _panel, "steps", steps, 28, _edit_notes)
    cfg = _pick_sampler_param(resolved, _panel, "cfg", cfg, 7.0, _edit_notes)
    sampler = _pick_sampler_param(resolved, _panel, "sampler", sampler, "dpmpp_2m", _edit_notes)
    sampler = sampler if sampler in assets["samplers"] else "dpmpp_2m"
    scheduler = str(scheduler or "").strip() or "karras"
    scheduler = scheduler if scheduler in assets["schedulers"] else "karras"
    sd = random.randint(1, 2**31 - 1) if int(seed) < 0 else int(seed)
    _q = _qprefix(ckpt, resolved)
    # 触发词若已经在质量词里（如美学提升的默认词就是 masterpiece），不再重复一遍
    _q_keys = {_prompt_token_key(t) for t in _prompt_tokens(_q)}
    trig = [t for t in _trigger(resolved, prompt, _panel) if _prompt_token_key(t) not in _q_keys]
    head = ", ".join([t for t in trig + [_q] if t])
    controlnet_negative = _append_panel_negative(negative_prompt.strip() or DEFAULT_NEG, resolved, _panel)

    wf = _build_controlnet(
        prompt=prompt.strip(),
        negative=controlnet_negative,
        ckpt=ckpt,
        loras=resolved,
        hint_name=hint_name,
        cn_name=cn_name,
        strength=float(strength),
        width=width,
        height=height,
        steps=int(steps),
        cfg=float(cfg),
        sampler=sampler,
        scheduler=scheduler,
        seed=sd,
        prefix=save_prefix,
        quality_prefix=head,
        preproc=preproc,
        src_image=src_name,
    )

    res = await _submit_and_wait(wf)
    if "error" in res:
        return res["error"]
    await _emit_images(
        res["images"], __event_emitter__, __chat_id__, __message_id__, __request__, __user__,
        panel_snapshot=_panel_snapshot(
            _panel, {}, {}, {}, ckpt, resolved, sd, 1, 1, entry="controlnet",
        ),
    )
    return (
        f"控形出图完成，图已显示。\n"
        f"参考图：{name}（{w0}x{h0}）→ 输出 {width}x{height}\n"
        f"ControlNet：{cn_name}，引导图 {want}"
        + (f"（{preproc} 真模型）" if preproc else "（本地近似算法）")
        + f"，强度 {strength}\n"
        f"底模：{ckpt}\nLoRA：{_lora_desc(resolved)}\n"
        f"{steps} 步，CFG {cfg}，种子 {sd}\n"
        + (f"设置说明：{'；'.join(_edit_notes)}\n" if _edit_notes else "")
        + f"耗时：{res['seconds']} 秒\n"
        f"实际提示词：{(head + ', ' if head else '') + prompt.strip()}"
        + PROMPT_REPLY_HINT
    )



# ---------------------------------------------------------------- Krea 2 编辑链
# Krea 2（Kroma v0.3.1 turbo OPD int8 + Identity/General 编辑 LoRA）走
# 「模板 + 少量参数替换」：模板是 ComfyUI 前端「导出 (API)」出来的 JSON，放在
# <项目根>/workflows/ 下。文字模型只填提示词/图片/模式/种子，不用自己拼 20~30 个节点。
#
# 两条链的分工（验证确认）：
#   krea2_edit    —— 指令式改图。一句中文说清要什么，模型照做且不动没提到的设计
#                    （例：把裙子改成深墨绿色 → 只换裤裙颜色，上衣/腰带/发型原样）。
#   krea2_inpaint —— 区域修复。按遮罩把那一块「重新画得和周围一致」，提示词只作语义提示，
#                    不保证照指令改颜色；用于补线、修崩坏、去杂物。

_KREA2_EDIT_TPL = "krea2_edit.api.json"

# 受控 overrides 的白名单。
# krea2_edit.api.json 一共 21 个节点、68 个可填输入，但逐项核对下来，绝大多数是
# 连线（pixels/samples/model）、加载器文件名（vae_name/clip_name/unet_name）、
# 或 turbo 的设计固定值（steps 8 / cfg 1 / er_sde）—— 放开只会把链路改废。
# 真正「官方留了自由度、而 14 个参数没暴露」的只有下面这几个：
#   ref_position / ref_position_a  Krea2EditModelPatch 的参考图摆放。
#       官方 tooltip 原文：aligned (trained) 是训练口径（钉在输出布局上）；
#       beside = 放在画布旁边，身份仍流动但布局钉死消失，人可以被更自由地重排
#       （"the person can be restaged more freely"）；bag of features 是实验档。
#       双图时 ref_position 管最后一张（人物）、ref_position_a 管前面那张（场景）。
#   ref_boost_a   双图里场景那张单独给强度，现在双图统一吃 ref_boost。
#   weight_dtype  UNETLoader 精度，显存紧的时候能换。
#   grounding_px  Krea2EditGroundedEncode 的内部工作分辨率。
# 注意 denoise 不在名单里：KSampler 的 latent_image 接的是 ComfySwitchNode→EmptySD3
# 空 latent，不是原图 latent，denoise<1 只是在空白上少加噪，出的是废图，不是「少改一点」。
_KREA2_OVERRIDE_OK = (
    "ref_position", "ref_position_a", "ref_boost_a", "weight_dtype", "grounding_px",
)
_KREA2_T2I_TPL = "krea2_t2i.api.json"
_KREA2_INPAINT_TPL = "krea2_inpaint.api.json"
_KREA2_UPSCALE_TPL = "krea2_seedvr2_upscale.api.json"
_KREA2_ANYPAINT_FIXED = "画面连贯、光线方向与周围一致、细节自然衔接"

# 指令里出现这些词，说明要动人物姿态/机位/场景本身（走 Identity LoRA）；
# 其余一律走 General（改色、改光、删物、加物、风格化都是它，误判成本更高）。
_KREA2_IDENTITY_WORDS = (
    "姿势", "动作", "机位", "角度", "视角", "三视图", "设定表", "合影", "加入",
    "坐在", "站在", "躺在", "走到", "换到", "换个背景", "换背景", "新场景", "重定",
)


def _krea2_tpl(name: str) -> dict:
    """读 API 格式模板（用 PowerShell 存过盘的文件可能带 BOM，用 utf-8-sig 兜住）。"""
    path = _proj("workflows", name)
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def _krea2_panel_loras(panel: dict) -> tuple:
    """从输入栏面板读出 Krea2 的两个编辑 LoRA（#181）。

    面板里能勾的就是这两张卡（K2功能编辑 / K2人物一致），权重也能填；
    K2局部重绘属于 anypaint，不参与这条链，勾了也不影响。
    返回 (mode, {general: w, identity: w})，没勾任何一张时 mode 为空、权重表为空。
    """
    mode = str((panel or {}).get("lora_mode") or "auto").strip().lower()
    if mode == "none":
        return "", {}
    weights = {}
    for item in (panel or {}).get("loras") or []:
        if isinstance(item, str):
            name, weight = item, None
        elif isinstance(item, dict):
            name, weight = item.get("name", ""), item.get("weight")
        else:
            continue
        low = str(name or "").lower()
        key = ""
        if "general_edit" in low:
            key = "general"
        elif "identity_edit" in low:
            key = "identity"
        if not key:
            continue
        try:
            w = float(weight) if weight not in (None, "") else 0.0
        except Exception:
            w = 0.0
        weights[key] = max(0.05, min(1.5, w)) if w > 0 else 0.0
    if not weights:
        return "", {}
    if len(weights) == 2:
        return "both", weights
    return ("general" if "general" in weights else "identity"), weights


def _krea2_card_weights() -> dict:
    """读 LoRA 卡片上的推荐权重（gallery/data/lora_cards.json），改图链兜底用。"""
    try:
        with open(_proj("gallery", "data", "lora_cards.json"), "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception:
        return {}
    items = data.get("items") if isinstance(data, dict) else data
    out = {}
    for c in items or []:
        if not isinstance(c, dict):
            continue
        stem = os.path.splitext(os.path.basename(str(c.get("name") or "")))[0].lower()
        try:
            w = float(c.get("default_weight"))
        except Exception:
            continue
        if stem:
            out[stem] = max(-2.0, min(2.0, w))
    return out


def _krea2_panel_style_loras(panel: dict) -> tuple:
    """改图页底栏里的画风 / 概念 / 功能卡（真串进改图链）。

    返回 ([(ComfyUI 文件名, 权重)], [这条链上用不到的名字])。
    编辑型四张不在这里处理：general / identity 由 `_krea2_panel_loras` 决定模式，
    anypaint / lineart 改图链用不上，回收进提示里，避免「勾了却像没勾」。
    """
    if str((panel or {}).get("lora_mode") or "auto").strip().lower() == "none":
        return [], []
    assets = None
    cards = _krea2_card_weights()
    out, dead = [], []
    for item in (panel or {}).get("loras") or []:
        if isinstance(item, str):
            name, weight = item, None
        elif isinstance(item, dict):
            name, weight = item.get("name", ""), item.get("weight")
        else:
            continue
        low = str(name or "").lower()
        if not low:
            continue
        stem = os.path.splitext(os.path.basename(str(name)))[0]
        if "general_edit" in low or "identity_edit" in low:
            continue
        if "anypaint" in low or "lineart" in low:
            dead.append(stem)
            continue
        if assets is None:
            try:
                assets = _load_assets()
            except Exception:
                assets = {"loras": []}
        hit = _pick_lora(name, assets, "krea2")
        if not hit:
            dead.append(stem + "（本地没这个文件）")
            continue
        try:
            w = float(weight) if weight not in (None, "") else 0.0
        except Exception:
            w = 0.0
        if w == 0:
            w = cards.get(os.path.splitext(os.path.basename(hit))[0].lower()) or cards.get(stem.lower()) or 1.0
        out.append((hit, max(-2.0, min(2.0, w))))
    return out, dead


def _krea2_edit_insert_style(g: dict, loras: list) -> dict:
    """把画风 / 概念 LoRA 串在 UNETLoader(17) 与编辑 LoRA(33/16) 之间。

    Krea2EditModelPatch 吃的是「已经打过 LoRA 的 model」，所以必须插在
    general_edit / identity_edit 之前；两处指向 UNETLoader 的 model 输入都要换成最后一环。
    """
    if not loras:
        return g
    cur = ["17", 0]
    nid = 50
    while str(nid) in g:
        nid += 1
    for name, weight in loras:
        g[str(nid)] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": cur, "lora_name": name, "strength_model": float(weight)},
            "_meta": {"title": "LoRA（Krea2 改图·画风）"},
        }
        cur = [str(nid), 0]
        nid += 1
    for key in ("33", "16"):
        node = g.get(key) or {}
        if (node.get("inputs") or {}).get("model") == ["17", 0]:
            node["inputs"]["model"] = cur
    return g


def _krea2_mode(text: str, mode: str, has_image2: bool) -> tuple:
    """决定这次用哪个编辑 LoRA，返回 (mode, 一句人话理由)。"""
    m = str(mode or "auto").strip().lower()
    if has_image2:
        return "both", "带了两张图，按「图1=场景、图2=人物」合成"
    if m in ("identity", "general", "both"):
        return m, "按调用方指定的模式"
    hit = [w for w in _KREA2_IDENTITY_WORDS if w in (text or "")]
    if hit:
        return "identity", f"指令里出现「{hit[0]}」，按人物/身份编辑"
    return "general", "按功能编辑（改色、改光、删物、换背景、风格化）"


def _krea2_has_alpha(data: bytes) -> bool:
    try:
        import io

        from PIL import Image

        im = Image.open(io.BytesIO(data))
        if im.mode not in ("RGBA", "LA", "PA"):
            return False
        lo, _hi = im.getchannel("A").getextrema()
        return lo < 250
    except Exception:
        return False


async def _krea2_upscale_pass(data: bytes, name: str, seed: int, prefix: str) -> dict:
    """SeedVR2 7B 2× 放大单独跑一遍，避免和 13.5G 的 Kroma 同时驻留爆显存。"""
    g = _krea2_tpl(_KREA2_UPSCALE_TPL)
    g["1"]["inputs"]["image"] = _comfy_upload(data, name)
    g["8"]["inputs"]["seed"] = int(seed)
    g["11"]["inputs"]["filename_prefix"] = prefix
    return await _submit_and_wait(g, timeout=1200, kind="krea2_upscale")


def _krea2_out_dims(images: list) -> tuple:
    for i in images:
        p = i.get("path") or ""
        if p and os.path.isfile(p):
            try:
                with open(p, "rb") as f:
                    return _img_size(f.read())
            except Exception:
                pass
    return (0, 0)


def _krea2_keep_chinese(text: str, user_text: str) -> str:
    """生图页（Anima 身份）的规则会把中文翻成英文标签，但 Krea2 的 Qwen3-VL 编码器吃中文原句。

    兜底：模型给的提示词里一个汉字都没有、而用户原话有汉字时，回退到用户原句，
    去掉「帮我画」「生成一张」这类前缀，避免整句英文标签把画质拖下去。
    """
    t = (text or "").strip()
    if re.search(r"[\u4e00-\u9fff]", t):
        return t
    src = _strip_image_count_terms(user_text or "").strip()
    if not re.search(r"[\u4e00-\u9fff]", src):
        return t
    src = re.sub(r"^(?:请|帮我|麻烦|给我|替我|用\s*[Kk]rea2\s*)+", "", src).strip()
    src = re.sub(r"^(?:画|生成|出|来)(?:一张|一个|一幅|张|幅|个)?", "", src).strip(" ：:，,。")
    return src or t


# 编辑型 LoRA 的语义只属于 krea2_edit 改图链（general/identity/anypaint/lineart 四张），
# 挂到文生图上没有意义，这里按文件名识别后一律不挂。
_KREA2_EDIT_LORA_KEYS = ("general_edit", "identity_edit", "anypaint", "lineart")


def _krea2_t2i_lora_plan(loras_text) -> tuple:
    """Krea2 turbo 文生图这一轮该挂哪些 LoRA，返回 (plan, notes, error)。

    以前这条链根本没接 LoRA 节点，所以「turbo 不挂 LoRA」只是代码没做，不是模型不行：
    验证同一模板同种子，权重 0.0 与 1.5 出图均值差 RGB≈53/41/44，说明 LoRA 确实在改权重。
    现在图省事图链接上了 LoraLoaderModelOnly，面板勾的画风/概念型 LoRA（如 Anime Verve）
    会真挂上去；编辑型仍只在改图链生效。
    """
    req = _parse_loras(loras_text)
    if not req:
        return [], [], ""
    keep, dropped = [], []
    for name, weight in req:
        low = str(name or "").lower()
        if any(k in low for k in _KREA2_EDIT_LORA_KEYS):
            dropped.append(os.path.splitext(os.path.basename(str(name)))[0])
            continue
        keep.append((name, weight))
    notes = []
    if dropped:
        notes.append("编辑型 LoRA（" + "、".join(dropped) + "）只在改图链（krea2_edit）生效，文生图这一轮没挂。")
    if not keep:
        return [], notes, ""
    assets = _load_assets()
    out, unknown = [], []
    for name, weight in keep:
        hit = _pick_lora(name, assets, "krea2")
        if not hit:
            unknown.append(str(name))
            continue
        w = float(weight)
        if w < 0:
            w = _lora_default_weight(hit, "krea2")
        out.append((hit, max(-2.0, min(2.0, w))))
    if unknown:
        return [], notes, (
            "这几个 LoRA 找不到：" + "; ".join(unknown) +
            "。可用的有：" + "; ".join(assets.get("loras", []))
        )
    guard = _lora_family_guard("krea2", out)
    if guard:
        return [], notes, guard
    return out, notes, ""


def _krea2_graph_with_loras(g: dict, loras: list) -> dict:
    """把 LoRA 串到 UNETLoader(1) 与 Krea2PromptWeight(4/5) 之间。

    Krea2PromptWeight 的 model 输出同时接了 KSampler，正负两个节点都要改成 LoRA 之后的模型，
    否则正负分支拿到的是没打 LoRA 的模型。
    """
    cur = ["1", 0]
    nid = 10
    while str(nid) in g:
        nid += 1
    for name, weight in loras:
        g[str(nid)] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": cur, "lora_name": name, "strength_model": float(weight)},
            "_meta": {"title": "LoRA（Krea2 文生图）"},
        }
        cur = [str(nid), 0]
        nid += 1
    for key in ("4", "5"):
        if key in g:
            g[key]["inputs"]["model"] = cur
    return g


async def _krea2_t2i_from_draw(
    prompt, negative_prompt, width, height, seed, batch,
    checkpoint, panel, latest_user_text,
    emitter, chat_id, message_id, request, user,
    loras="",
) -> str:
    """draw 的 Krea2 分支：只有 turbo 能文生图，Kroma-OPD 是编辑专精，直接指路 krea2_edit。

    这条链不经过英文闸门和 tag 归一是故意的 —— Krea2 的 Qwen3-VL 编码器吃中文自然语言，
    翻译成英文标签反而掉质量。
    """
    name = str(checkpoint or "").strip()
    low = name.lower()
    # 锁图（FaceID / IP-Adapter / DWPose）是 SDXL 那套外挂模型的流程，Krea2 的 DiT 链不吃这些节点。
    # 面板上开着锁图还往前走，只会出一张没锁住的图，所以这里直接说清楚。
    if isinstance(panel, dict) and isinstance(panel.get("lock"), dict) and panel["lock"].get("enabled"):
        return (
            "Krea2 文生图不支持「锁图」。锁图要靠 FaceID-PlusV2 / IP-Adapter / DWPose 这些 SDXL 外挂模型，"
            "Krea2 的 DiT 链没有这些节点。\n"
            "要保持人物长相请改用「改图页（Krea2）」：把人物那张图当底图，说清要改什么，"
            "身份由 identity_edit_v2 LoRA 负责。"
        )
    if "opd" in low or "kroma" in low:
        return _krea2_redirect("文生图") + "\n（要把 Krea2 当出图底模用，底模请选 krea2_turbo_int8_convrot）"

    text = _strip_image_count_terms(prompt).strip()
    if not text:
        return (
            "还没有画面描述。用一句中文写清要画什么，例如"
            "「雨夜霓虹街道上穿黑色皮衣的女生，侧身回望，电影感打光」。"
        )
    text = _krea2_keep_chinese(text, latest_user_text)
    # 先把 LoRA 定下来，触发词要在写提示词时一起带上（面板没传触发词时这里是空列表）。
    _t2i_loras, _lora_notes, _lora_err = _krea2_t2i_lora_plan(loras)
    if _lora_err:
        return _lora_err
    for _note in _lora_notes:
        panel.setdefault("_notes", []).append(_note)
    if _t2i_loras:
        _trig_words = _panel_trigger_words(_t2i_loras, panel, text)
        if _trig_words:
            text = (text.rstrip("，。,.") + " " + ", ".join(_trig_words)).strip()
    try:
        _w, _h, _explicit, _note = _resolve_draw_dimensions(width, height, panel, latest_user_text)
        if _note:
            panel.setdefault("_notes", []).append(_note)
    except Exception:
        _w, _h = 832, 1248
    try:
        _w = int(_w)
        _h = int(_h)
    except Exception:
        _w, _h = 832, 1248
    if _w <= 0 or _h <= 0:
        _w, _h = 832, 1248
    _w = max(256, _w - _w % 16)
    _h = max(256, _h - _h % 16)

    try:
        _batch = max(1, min(8, int(_resolve_batch_size(batch, latest_user_text, panel, maximum=8))))
    except Exception:
        _batch = 1
    try:
        _seed_in, _seed_note = _seed_from_request(latest_user_text, seed)
        if _seed_note:
            panel.setdefault("_notes", []).append(_seed_note)
        _seed_in = int(_seed_in)
    except Exception:
        _seed_in = -1

    try:
        g = _krea2_tpl(_KREA2_T2I_TPL)
    except Exception as e:
        return f"Krea2 生图模板读不出来（{_proj('workflows', _KREA2_T2I_TPL)}）：{e}"

    _t2i_loras, _lora_notes, _lora_err = _krea2_t2i_lora_plan(loras)
    if _lora_err:
        return _lora_err
    for _note in _lora_notes:
        panel.setdefault("_notes", []).append(_note)

    if _t2i_loras:
        g = _krea2_graph_with_loras(g, _t2i_loras)

    neg = str(negative_prompt or "").strip()
    base_seed = random.randint(1, 2**31 - 1) if _seed_in < 0 else _seed_in
    images = []
    seeds = []
    seconds = 0.0
    for i in range(_batch):
        sd = base_seed + i
        g["6"]["inputs"].update({"width": _w, "height": _h, "batch_size": 1})
        g["4"]["inputs"]["text"] = text
        g["5"]["inputs"]["text"] = neg
        g["7"]["inputs"]["seed"] = sd
        res = await _submit_and_wait(g, timeout=900, kind="krea2_draw")
        if "error" in res:
            if images:
                break
            return res["error"]
        seeds.append(sd)
        seconds += float(res.get("seconds") or 0)
        images.extend([x for x in res.get("images", []) if x.get("path")] or res.get("images", []))

    if not images:
        return "Krea2 这次没返回图片，看下 ComfyUI 日志。"
    await _emit_images(images, emitter, chat_id, message_id, request, user)
    ow, oh = _krea2_out_dims(images)
    seed_desc = str(seeds[0]) if len(seeds) == 1 else " / ".join(str(s) for s in seeds)
    _lora_desc = "、".join(f"{os.path.splitext(os.path.basename(n))[0]}（{w:g}）" for n, w in _t2i_loras) or "无"
    return (
        f"画好了，图已显示。\n"
        f"底模：Krea2 turbo（int8），8 步 / CFG 1 / er_sde\n"
        f"LoRA：{_lora_desc}\n"
        f"提示词：{text}\n"
        f"尺寸：{ow or _w}x{oh or _h}"
        + (f"，{len(seeds)} 张（每张独立种子）" if len(seeds) > 1 else "")
        + f"\n种子：{seed_desc}（想复现就带上这个种子）\n"
        f"耗时：{seconds:.1f} 秒"
        f"\n（Krea2 文生图只挂画风/概念型 LoRA；编辑型的是 general/identity/anypaint/lineart 四张，只在改图链生效）"
    )


def _flatten_over_white(data: bytes):
    """透明底图先垫白再送改图链（）。返回 (字节, 是否改过)。

    透明区直接送进去会被模型当黑色画，出来就是黑底（av065 / keepdesign 都这样）。
    """
    try:
        import io as _io
        from PIL import Image
        im = Image.open(_io.BytesIO(data))
        if im.mode not in ("RGBA", "LA", "P"):
            return data, False
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        buf = _io.BytesIO()
        bg.save(buf, format="PNG")
        return buf.getvalue(), True
    except Exception:
        return data, False


async def _krea2_seg_mask(src_name: str, query: str, prefix: str = "krea2/segauto"):
    """在 1MP 缩图上跑 WeVisOne 分割，返回 (mask 图本地路径, 耗时秒)。

    只用来算 bbox 和羽化范围：4000×6000 直接在原分辨率上跑 2B VL 没必要（也慢），
    1MP 上分出来的位置已经够定位，真要贴合再按比例放大 mask。
    """
    g = {
        "1": {"class_type": "LoadImage", "inputs": {"image": src_name}},
        "2": {"class_type": "ImageScaleToTotalPixels", "inputs": {
            "image": ["1", 0], "upscale_method": "lanczos", "megapixels": 1, "resolution_steps": 16}},
        "3": {"class_type": "CLIPLoader", "inputs": {
            "clip_name": "wevisone_vl_2b_int8_convrot.safetensors",
            "type": "stable_diffusion", "device": "default"}},
        "4": {"class_type": "WeVisOneDetect", "inputs": {
            "clip": ["3", 0], "image": ["2", 0], "task": "segmentation",
            "query": query, "individual_masks": False, "max_length": 4096}},
        "5": {"class_type": "MaskToImage", "inputs": {"mask": ["4", 0]}},
        "6": {"class_type": "SaveImage", "inputs": {"images": ["5", 0], "filename_prefix": prefix}},
    }
    res = await _submit_and_wait(g, timeout=300, kind="krea2_seg")
    if "error" in res:
        raise RuntimeError(res["error"])
    imgs = [i for i in res["images"] if i.get("path")] or res["images"]
    if not imgs:
        raise RuntimeError("分割没有返回图")
    return imgs[0]["path"], float(res.get("seconds") or 0)


def _krea2_make_crop(data: bytes, mask_path: str, margin: float = 0.06, min_side: int = 192):
    """按 mask 的 bbox 在原图上裁剪，返回 (裁剪图 PNG 字节, 裁剪框, 裁剪后的 mask 图)。"""
    import io

    from PIL import Image

    orig = Image.open(io.BytesIO(data)).convert("RGB")
    m = Image.open(mask_path).convert("L").resize(orig.size, Image.LANCZOS)
    bb = m.point(lambda v: 255 if v > 32 else 0).getbbox()
    if not bb:
        raise RuntimeError(f"遮罩是空的（「{mask_path}」里没分到东西）")
    pad = int(max(bb[2] - bb[0], bb[3] - bb[1]) * float(margin))
    box = [bb[0] - pad, bb[1] - pad, bb[2] + pad, bb[3] + pad]
    box[0] = max(0, box[0])
    box[1] = max(0, box[1])
    box[2] = min(orig.width, box[2])
    box[3] = min(orig.height, box[3])
    for _axis in (0, 1):
        _lo, _hi = _axis, _axis + 2
        if box[_hi] - box[_lo] < min_side:
            _grow = (min_side - (box[_hi] - box[_lo])) // 2 + 1
            box[_lo] = max(0, box[_lo] - _grow)
            box[_hi] = min((orig.width, orig.height)[_axis], box[_hi] + _grow)
    box = [int(round(v)) for v in box]
    crop = orig.crop(tuple(box))
    mcrop = m.crop(tuple(box))
    buf = io.BytesIO()
    crop.save(buf, format="PNG")
    return buf.getvalue(), tuple(box), mcrop


def _krea2_paste_back(orig_data: bytes, edited_path: str, box, mask_crop, out_path: str,
                      feather: float = 0.0):
    """把编辑过的裁剪块缩放回裁剪尺寸，按羽化遮罩贴回原图，整张按原尺寸存盘。"""
    import io

    from PIL import Image, ImageFilter

    orig = Image.open(io.BytesIO(orig_data)).convert("RGB")
    bw, bh = box[2] - box[0], box[3] - box[1]
    ed = Image.open(edited_path).convert("RGB").resize((bw, bh), Image.LANCZOS)
    a = mask_crop.convert("L").point(lambda v: 255 if v > 32 else 0)
    fr = float(feather) if feather else max(6.0, min(bw, bh) * 0.012)
    a = a.filter(ImageFilter.GaussianBlur(fr))
    orig.paste(ed, (box[0], box[1]), a)
    orig.save(out_path, format="PNG")
    return out_path


@bind_job_emitter
async def krea2_edit(
    prompt: str,
    image: str = "auto",
    image2: str = "",
    mode: str = "auto",
    ref_boost: float = 0.0,
    style_card: str = "auto",
    mask_target: str = "",
    mask_grow: int = 6,
    mask_blur: float = 8.0,
    keep_size: bool = True,
    crop_mp: float = 1.0,
    upscale: bool = False,
    seed: int = -1,
    save_prefix: str = "krea2/edit",
    overrides: str = "",
    __event_emitter__=None,
    __chat_id__: str = None,
    __message_id__: str = None,
    __request__=None,
    __user__=None,
    __files__=None,
) -> str:
    """Krea 2 指令式改图：一句话说清要改什么，没提到的设计原样保留。

    适合：换衣服颜色/材质、改光影与色调、加阴影、换背景、删掉画面里的东西、加物件、
    改招牌文字、整体风格化（例如「变成高质量动漫插画」）、重定场景/姿势/机位、三视图设定表、
    把人合成进已有场景。中文指令直接写，不需要翻译成英文。

    :param prompt: 中文指令句，写清「改什么 + 其余保持不变」。
        例：把裙子改成深墨绿色，其他一切保持不变；给这个场景加上从左侧来的暖金色侧光；
        移除那个戴红帽子的游客；为这个人生成一张角色参考图（正面、四分之三侧、侧面、背面四个视角）。
    :param image: 要改的图，默认 auto（刚发的图 / 上一张出图）
    :param image2: 可选第二张图。双图时图1=场景、图2=人物（把人物合进场景）
    :param mode: auto / identity / general / both。优先级：输入栏面板勾的 LoRA > 本参数 > 关键词判断。
        auto 时若面板勾了「K2功能编辑」走 general、勾了「K2人物一致」走 identity、两张都勾走 both（权重取面板填的值）；
        面板没勾才按指令里的关键词猜（出现「姿势/角度/换背景」等走 identity，其余 general）。
        identity 管人物相关（换场景、新姿势、新机位、换装、合成、三视图）；
        general 管功能（删物、改色、重打光、换背景、加物、改字、风格化）；
        both 两个 LoRA 各 0.6（面板填了权重就用面板的）。
        面板里另外勾的画风 / 概念卡（如「kr动漫光影（Anime Verve）」）会一起串进这条链，
        权重取面板值、没填就用卡上的推荐值；anypaint / lineart 这类改图链用不上的会明写不挂。
    :param ref_boost: 参考强度，0=按模式取默认（2）。**越低越敢改，越高越贴原图**：
        0.6~0.9 配一张光影画风卡（面板勾「kr动漫光影」）＝补光影/体积又守住款的唯一稳档，
        0.65 是最佳点（  验证：盘扣、领口撞色、衿边、菱格纹全在，布褶也出来了）；
        0.6~0.9 不挂卡会让白布发脏；0.5 以下款式基本保不住；
        1.4~3.4 几乎不动画面（拿去补光影会像没改，只在要严丝合缝复刻结构时用）。
        用户要求「只补光影/体积、款式别动」时用这条链，不要用 krea2_inpaint。
    :param style_card: 画风/光影卡的兜底开关。auto（默认）：ref_boost 在 0.3~1.0 且用户没在面板勾任何画风卡时，
        自动挂「kr动漫光影（Anime Verve）」×1 —— 这一档没有光影卡会把白布画脏，属于必要依赖，挂了会在结果里明写；
        none：不自动挂；也可以直接填卡名（如「kr哈法斯光影」）。
    :param mask_target: 遮罩约束。填一个中文名词（上衣 / 裙子 / 脸 / 头发 / 鞋 等），交给 WeVisOne 2B 小模型自动分割，
        **只把这一块的重绘结果贴回原图，遮罩外逐像素保持原样**。用户抱怨「整张图都被重绘了、
        脸和背景也变了」时就该传它。留空＝整图重绘（默认，换姿势/换背景这类本来就要整张改）。
        名词越准越好：填「衣服」会连短裤一起框进去。
    :param mask_grow: 遮罩外扩像素（默认 6），接缝明显就调到 10~16
    :param mask_blur: 遮罩羽化半径（默认 8），调大接缝更软但会带入一点周围颜色
    :param keep_size: 输出保持原图分辨率（**默认开，所有改图都走**）。
        填了 mask_target：走「原图裁剪 → 只把遮罩那块缩到 1MP 送 Krea2 编辑 → 缩放回裁剪尺寸 → 按羽化遮罩贴回原图」，
        遮罩外像素 100% 是原图像素；没填 mask_target（整图改 / 换装 / 换背景）：直接把 1MP 结果插值放回原尺寸。
        两种情况都会**返回一批 2 张**：① 模型 1MP 直出原件（便于对比）② 原尺寸成稿。
        整图改那一档只是尺寸对齐，大图不会比小图多出细节，结果里会写明。会自动跳过 upscale。
    :param crop_mp: 裁剪块送进 Krea2 时的像素量（默认 1.0＝模型原生档）。调到 1.5 能让遮罩内的线条更锐，
        但超过 1MP 越多越容易结构漂移，只在「大图上衣物细节被磨糊」时才试 1.5。
    :param upscale: 是否再用 SeedVR2 7B 做 2× 放大（单独跑一遍，约 10~20 秒；默认关；keep_size 时忽略）
    :param seed: 种子，-1 随机
    :param save_prefix: 保存前缀
    :param overrides: 受控高级覆盖，JSON 字符串，一般不用传。
        格式 `[{"type":"Krea2EditModelPatch","inputs":{"ref_position":"beside"}}]`，
        也可以写 `{"id":"7","inputs":{...}}` 按节点 id 定位。
        **只允许 5 个字段**：ref_position / ref_position_a / ref_boost_a / weight_dtype / grounding_px，
        传别的会被拒收并在结果里列出可用清单（不会静默失效）。
        用途举例：双图合成想让人物更自由地重排 → ref_position=beside；
        想让场景更贴原图、人物更松 → ref_position_a=aligned (trained) + ref_position=beside。
        denoise 不支持：这条链的 KSampler 从空 latent 起，denoise<1 出的是废图。
    :return: 结果说明
    """
    text = (prompt or "").strip()
    if not text:
        return (
            "还没说要改什么。用一句中文讲清目标，比如"
            "「把外套换成米白色针织开衫，其他保持不变」或「把背景换成雪山，人物保持不变」。"
        )
    has_b = bool(str(image2 or "").strip())
    # 面板优先：勾了 K2 功能编辑 / K2人物一致 就按面板走，没勾才按指令关键词猜。
    _panel = _panel_selection(__request__)
    if not _panel:
        # 请求头丢了（中断续跑、后台补发）时按会话缓存兜底；过期记录函数自己会返回空。
        try:
            _panel, _ts = _cached_panel_selection(__chat_id__)
        except Exception:
            _panel = {}
    _panel_mode, _panel_w = _krea2_panel_loras(_panel or {})
    _asked = str(mode or "").strip().lower()
    _note = ""
    if _panel_mode:
        # 面板是用户手点的，优先级最高：勾了什么就用什么。
        _mode = _panel_mode
        _src = "按面板勾选的 LoRA"
        _why = {
            "general": "面板勾了 K2功能编辑（改色/改光/换装/风格化）",
            "identity": "面板勾了 K2人物一致（换姿势/换场景/三视图）",
            "both": "面板两张都勾了，各取面板权重",
        }[_mode]
        if _asked in ("identity", "general", "both") and _asked != _mode:
            _note = f"\n提示：调用方要的 {_asked} 被面板勾选覆盖（面板勾的是 {_panel_mode}）"
    elif _asked in ("identity", "general", "both"):
        _mode, _why = _krea2_mode(text, mode, has_b)
        _src = "按调用方指定"
    else:
        _mode, _why = _krea2_mode(text, mode, has_b)
        _src = "按指令关键词"
    try:
        data, name = _resolve_image(image, __files__, __chat_id__)
        w0, h0 = _img_size(data)
        data, _flattened = _flatten_over_white(data)
        src = _comfy_upload(data, name)
        src2 = ""
        n2 = ""
        if has_b:
            d2, n2 = _resolve_image(image2, __files__, __chat_id__)
            src2 = _comfy_upload(d2, n2)
    except Exception as e:
        return f"读图就出问题了：{e}"

    try:
        g = _krea2_tpl(_KREA2_EDIT_TPL)
    except Exception as e:
        return f"Krea2 编辑模板读不出来（{_proj('workflows', _KREA2_EDIT_TPL)}）：{e}"
    g["20"]["inputs"]["image"] = src

    # LoRA 权重：面板填了就用面板的，没填按作者口径（单用 1.0，两个一起各 0.6）
    wg = float(_panel_w.get("general") or 0)
    wi = float(_panel_w.get("identity") or 0)
    if _mode == "identity":
        g.pop("33", None)
        g["16"]["inputs"].update({"model": ["17", 0], "strength_model": wi or 1.0})
        g["7"]["inputs"]["model"] = ["16", 0]
        lora_desc = f"identity_edit_v2_r128 ×{wi or 1.0:g}"
    elif _mode == "general":
        g.pop("16", None)
        g["33"]["inputs"].update({"model": ["17", 0], "strength_model": wg or 1.0})
        g["7"]["inputs"]["model"] = ["33", 0]
        lora_desc = f"general_edit_v2 ×{wg or 1.0:g}"
    else:
        # 两个 LoRA 同时挂，权重总和超了就会把画面糊成重绘稿（验证 1.1+0.7 人脸和手都糊）。
        # 作者口径是各 0.6，这里给个 0.8 的单卡上限，超了就压下来并在结果里说明。
        # 若源图本身已经是出图产物（edit_/gen_/draw_ 系列），等于「二改二」，
        # 上一轮已经把纹理磨过一遍，再按 0.8 挂会继续塌（验证 edit_00018 再改背景 → edit_00019 整图发糊），
        # 所以链式改图把上限收到 0.6。
        _chained = bool(re.search(r"(?:^|[\\/])(?:edit|gen|draw)_\d+", str(name or "")))
        _cap = 0.6 if _chained else 0.8
        _raw = (wg or 0.6, wi or 0.6)
        wg2, wi2 = min(_raw[0], _cap), min(_raw[1], _cap)
        if (wg2, wi2) != _raw:
            _note += f"\n提示：双 LoRA 单卡权重超过 {_cap:g} 会把画面糊掉，已把 {_raw[0]:g}/{_raw[1]:g} 压到 {wg2:g}/{wi2:g}"
        if _chained:
            _note += f"\n提示：源图 {name} 是上一轮出图产物，二次改图会累积重绘劣化，双 LoRA 已按 {_cap:g} 挂；想要最干净的效果，用单张 general LoRA 从原图重做"
        g["16"]["inputs"]["strength_model"] = wi2
        g["33"]["inputs"]["strength_model"] = wg2
        lora_desc = f"general_edit_v2 ×{wg2:g} + identity_edit_v2_r128 ×{wi2:g}"

    # 面板里勾的画风 / 概念卡也真挂进改图链（排版与验证：UNETLoader → 画风 → 编辑 LoRA）。
    _style_loras, _dead_loras = _krea2_panel_style_loras(_panel or {})
    if _dead_loras:
        _note += (
            "\n提示：这次勾的 " + "、".join(_dead_loras) + " 在改图链上用不到"
            "（局部重绘 / 线稿类只在自己的链路生效），本次没挂。"
        )
    # 低 ref_boost（0.3~1.0）是「补光影」档，光影画风卡是它的质感来源。
    # 用户忘勾时自动补一张并在结果里明写，避免「白布被画脏」这种静默失效。
    _auto_card = ""
    _rb_eff = float(ref_boost or 0)
    if not _style_loras and _rb_eff > 0 and 0.3 <= _rb_eff <= 1.0:
        _sc = str(style_card or "auto").strip()
        if _sc.lower() != "none":
            _wanter = _sc if _sc.lower() != "auto" else "kr动漫光影（Anime Verve）"
            try:
                _assets = _load_assets()
                _hit = _pick_lora(_wanter, _assets, "krea2")
            except Exception:
                _hit = None
            if _hit:
                _style_loras = [(_hit, 1.0)]
                _auto_card = os.path.splitext(os.path.basename(_hit))[0]
                _note += (
                    f"\n提示：面板没勾画风卡，这一档（ref_boost {_rb_eff:g}）没有光影卡会把白布画脏，"
                    f"已自动挂「{_auto_card}」×1；不想要就传 style_card=none。"
                )
    if _style_loras:
        g = _krea2_edit_insert_style(g, _style_loras)
        lora_desc += " + " + " + ".join(
            f"{os.path.splitext(os.path.basename(n))[0]} ×{w:g}" for n, w in _style_loras
        )

    if src2:
        g["IMG2"] = {"class_type": "LoadImage", "inputs": {"image": src2}}
        g["SCALE2"] = {
            "class_type": "ImageScaleToTotalPixels",
            "inputs": {"image": ["IMG2", 0], "upscale_method": "lanczos",
                       "megapixels": 1, "resolution_steps": 16},
        }
        g["ENC2"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["SCALE2", 0], "vae": ["15", 0]}}
        g["5"]["inputs"]["image_b"] = ["SCALE2", 0]
        g["8"]["inputs"]["image_b"] = ["SCALE2", 0]
        g["7"]["inputs"]["source_image_b"] = ["SCALE2", 0]
        g["7"]["inputs"]["source_latent_b"] = ["ENC2", 0]

    g["8"]["inputs"]["prompt"] = text
    g["13"]["inputs"]["value"] = text
    rb = float(ref_boost or 0)
    if rb <= 0:
        rb = 2.0
    g["7"]["inputs"]["ref_boost"] = rb
    sd = random.randint(1, 2**31 - 1) if int(seed) < 0 else int(seed)
    g["18"]["inputs"]["seed"] = sd

    # 遮罩约束贴回。krea2_edit 这条链本来没有 mask，KSampler 在整个 latent 上跑，
    # 所以哪怕 ref_boost 压到 0.65，脸、头发、短裤、背景也会被连带重画。
    # 这里用 WeVisOne 2B（就是「说『腿』就能在腿上遮罩」那个节点）自动分割，
    # 只把遮罩内的编辑结果贴回输入图，遮罩外逐像素保持原样。
    _masked = False
    _msk_note = ""
    _mt = str(mask_target or "").strip()
    _auto_mt = False
    if not _mt:
        # 模型经常漏传 mask_target（验证 35B 两轮都没填），这里按 prompt 自己认部位兜底：
        # 只在「只补光影/体积/材质，款式别动」这类话里启用，取「补」字之前出现的那个部位名词。
        _mt = _guess_zone(text)
        _auto_mt = bool(_mt)

    # 输出保持原图分辨率。做法是「原图裁剪 → 只把遮罩那块缩到 1MP 给 Krea2 改 →
    # 缩回裁剪尺寸 → 按羽化遮罩贴回原图」，遮罩外像素直接来自原图，不经过模型。
    _crop_mode = False
    _crop_box = None
    _crop_mask = None
    _crop_sec = 0.0
    # 改成「默认保持原尺寸」——只要点了部位（mask_target），默认就走裁剪回贴；
    # 原图本身不到 1.05MP 时没东西可保（1MP 出图已经和原图同量级），直接按常规遮罩贴回，省一次分割。
    _px = float(w0 or 0) * float(h0 or 0)
    _want_keep = bool(keep_size) or bool(re.search(
        r"原图(?:的)?(?:分辨率|尺寸|大小)|保持原(?:图)?(?:尺寸|大小|分辨率)|不要缩小|同尺寸|"
        r"多大(?:就|都)?多大|给多大.*返回多大|原尺寸返回|输出.*原(?:图)?尺寸|别缩(?:小|图)", str(prompt or "")))
    if _want_keep and _mt and _px > 0 and _px <= 1.05e6:
        _msk_note += (f"\n原图只有 {int(_px / 1e4) / 100:g}MP（{w0}×{h0}），本来就在 1MP 量级，"
                      f"这次直接按 1MP 出图并遮罩贴回，没走裁剪回贴。")
        _want_keep = False
    if _mt and _want_keep:
        try:
            _mpath, _crop_sec = await _krea2_seg_mask(src, _mt)
            _cbytes, _crop_box, _crop_mask = _krea2_make_crop(data, _mpath)
            _cname = os.path.splitext(os.path.basename(name or "img"))[0] + "_crop.png"
            _cname = _comfy_upload(_cbytes, _cname)
            g["20"]["inputs"]["image"] = _cname
            if float(crop_mp or 0) > 0 and float(crop_mp) != 1.0:
                g["22"]["inputs"]["megapixels"] = float(crop_mp)
            g.pop("WV_CLIP", None)
            _crop_mode = True
        except Exception as e:
            _msk_note = f"\n裁剪回贴没做成（{e}），本次退回 1MP 输出。"

    if _mt and not _crop_mode:
        try:
            g["WV_CLIP"] = {"class_type": "CLIPLoader", "inputs": {
                "clip_name": "wevisone_vl_2b_int8_convrot.safetensors",
                "type": "stable_diffusion", "device": "default"}}
            g["WV_SEG"] = {"class_type": "WeVisOneDetect", "inputs": {
                "clip": ["WV_CLIP", 0], "image": ["22", 0], "task": "segmentation",
                "query": _mt, "individual_masks": False, "max_length": 4096}}
            g["WV_MASK"] = {"class_type": "GrowMaskWithBlur", "inputs": {
                "mask": ["WV_SEG", 0],
                "expand": int(mask_grow or 0),
                "incremental_expandrate": 0.0,
                "tapered_corners": True,
                "flip_input": False,
                "blur_radius": float(mask_blur or 0),
                "lerp_alpha": 1.0,
                "decay_factor": 1.0,
                # 这个节点的 fill_holes=True 会把整张图填成纯白（验证 4.76% → 100%），必须关掉
                "fill_holes": False,
            }}
            g["WV_COMP"] = {"class_type": "ImageCompositeMasked", "inputs": {
                "destination": ["22", 0], "source": ["10", 0],
                "x": 0, "y": 0, "resize_source": False, "mask": ["WV_MASK", 0]}}
            g["2"]["inputs"]["images"] = ["WV_COMP", 0]
            _masked = True
        except Exception as e:
            _msk_note = f"\n遮罩没挂上（{e}），本次还是整图重绘。"
    g["2"]["inputs"]["filename_prefix"] = save_prefix

    # 受控 overrides —— 放在所有内置 patch 之后、提交之前，所以它的优先级最高。
    # 不符白名单的字段一律拒收并回带可用清单，不做「悄悄忽略」。
    _ov_note = ""
    _ov_raw = str(overrides or "").strip()
    if _ov_raw:
        try:
            _ov = json.loads(_ov_raw)
            if isinstance(_ov, dict):
                _ov = [_ov]
            if not isinstance(_ov, list):
                raise ValueError("要写成 [{...}] 或单个 {...}")
            _applied, _bad = [], []
            for _item in _ov:
                if not isinstance(_item, dict):
                    _bad.append(f"{_item!r} 不是对象")
                    continue
                _wid = str(_item.get("id") or "").strip()
                _wty = str(_item.get("type") or "").strip()
                _ins = _item.get("inputs") or {}
                if not isinstance(_ins, dict) or not _ins:
                    _bad.append(f"{_wid or _wty or '?'}: inputs 为空")
                    continue
                _tg = []
                for _nid, _node in g.items():
                    if not isinstance(_node, dict):
                        continue
                    if _wid and _nid == _wid:
                        _tg.append(_nid)
                    elif not _wid and _wty and str(_node.get("class_type") or "") == _wty:
                        _tg.append(_nid)
                if not _tg:
                    _bad.append(f"找不到节点 id={_wid or '-'} type={_wty or '-'}")
                    continue
                for _k, _v in _ins.items():
                    if _k not in _KREA2_OVERRIDE_OK:
                        _bad.append(f"{_k} 不在可改清单")
                        continue
                    for _nid in _tg:
                        g[_nid].setdefault("inputs", {})[_k] = _v
                        _applied.append(f"{_nid}({g[_nid].get('class_type')}).{_k}={_v}")
            if _applied:
                _ov_note += "\n手动覆盖：" + "、".join(_applied)
            if _bad:
                _ov_note += ("\n没采用的覆盖项：" + "；".join(_bad) +
                             "\n可改字段只有：" + "、".join(_KREA2_OVERRIDE_OK))
        except Exception as e:
            _ov_note += (
                f"\noverrides 读不出来（{e}），本次按默认参数跑。"
                "正确格式：[{\"type\":\"Krea2EditModelPatch\",\"inputs\":{\"ref_position\":\"beside\"}}]。"
                "可改字段只有：" + "、".join(_KREA2_OVERRIDE_OK)
            )

    # 返回文本里 _ov_note 后面紧跟「耗时：」，这里统一补一个换行，免得粘成一行
    if _ov_note:
        _ov_note += "\n"

    res = await _submit_and_wait(g, timeout=900, kind="krea2_edit")
    if "error" in res:
        return res["error"]
    images = [i for i in res["images"] if i.get("path")] or res["images"]
    if _crop_mode and images:
        try:
            _ep = images[0]["path"]
            _base = os.path.splitext(os.path.basename(_ep))[0].rstrip("_")
            _out = os.path.join(os.path.dirname(_ep), _base + "_full.png")
            _krea2_paste_back(data, _ep, _crop_box, _crop_mask, _out)
            # 返回两张——先小图（模型 1MP 直出的编辑块原件，方便对比看改了哪儿），
            # 再大图（贴回原画布、尺寸＝原图）。右栏按「一批」展示，1 号位小图、2 号位大图。
            #   修：两张必须带同一个 batch_id，否则右栏会把它们拆成两批（验证 edit_00031 就被拆了）。
            _bid = images[0].get("batch_id") or images[0].get("prompt_id") or ""
            _small = {"name": os.path.basename(_ep), "path": _ep, "url": ""}
            _full = {"name": os.path.basename(_out), "path": _out, "url": ""}
            if _bid:
                _small["batch_id"] = _full["batch_id"] = _bid
            images = [_small, _full]
            _crop_mode = True
        except Exception as e:
            _crop_mode = False
            _msk_note += f"\n回贴原图失败（{e}），这张还是 1MP 的编辑结果。"
    up_note = ""
    if upscale and images and not _crop_mode:
        try:
            with open(images[0]["path"], "rb") as f:
                _b = f.read()
            up = await _krea2_upscale_pass(_b, "krea2_up_in.png", sd, save_prefix + "_up")
            if "error" in up:
                up_note = f"\n放大没做成：{up['error'][:200]}"
            else:
                _up_imgs = [i for i in up["images"] if i.get("path")] or up["images"]
                if _up_imgs:
                    images = _up_imgs
                    uw, uh = _krea2_out_dims(images)
                    up_note = f"\n已用 SeedVR2 7B 做 2× 放大：{uw}×{uh}（+{up['seconds']} 秒）"
        except Exception as e:
            up_note = f"\n放大没做成：{e}"

    # 没有裁剪块可依附的改图（整图改 / 换装 / 换背景 / 原图本来就不到 1.05MP）也默认出原尺寸成稿，
    # 同样凑成「一批 2 张」：① 模型 1MP 直出原件 ② 插值放回原尺寸的成稿。
    # 这里只是尺寸对齐，不重绘细节——整图改本来就没有遮罩约束，大图不会比小图多出细节，结果里要写明。
    _big_note = ""
    if images and not _crop_mode and bool(keep_size) and not upscale and w0 and h0:
        _cw, _ch = _krea2_out_dims(images)
        if (_cw, _ch) != (w0, h0):
            try:
                import io as _io

                from PIL import Image as _Image

                _ep = images[0]["path"]
                _base = os.path.splitext(os.path.basename(_ep))[0].rstrip("_")
                _out = os.path.join(os.path.dirname(_ep), _base + "_full.png")
                _img = _Image.open(_ep).convert("RGB").resize((w0, h0), _Image.LANCZOS)
                _img.save(_out, format="PNG")
                _bid = images[0].get("batch_id") or images[0].get("prompt_id") or ""
                _big = {"name": os.path.basename(_out), "path": _out, "url": ""}
                if _bid:
                    images[0]["batch_id"] = _big["batch_id"] = _bid
                images = [images[0], _big]
                _big_note = (
                    f"原尺寸成稿：把 {_cw}×{_ch} 的编辑结果插值放回 {w0}×{h0}（这张没有遮罩可依附，"
                    f"大图的细节不会比小图更多，放大只为对齐尺寸）"
                )
            except Exception as e:
                _big_note = f"原尺寸成稿没做成（{e}），这次只有 1MP 原件。"

    await _emit_images(
        images, __event_emitter__, __chat_id__, __message_id__, __request__, __user__,
    )
    _two = len(images) > 1
    ow, oh = _krea2_out_dims(images[1:] if _two else images)
    _small_wh = _krea2_out_dims(images[:1]) if _two else (0, 0)
    return (
        f"改好了，图已显示。\n"
        f"指令：{text}\n"
        f"模式：{_mode}（{_src}：{_why}）{_note}\n"
        f"LoRA：{lora_desc}，ref_boost {rb:g}\n"
        f"底模：Krea2-Kroma v0.3.1 turbo OPD（int8），8 步 / CFG 1 / er_sde\n"
        + (f"遮罩：WeVisOne 自动分割「{_mt}」，外扩 {int(mask_grow or 0)}px / 羽化 {float(mask_blur or 0):g}px，"
           f"只贴回这一块，其余像素原样"
           + ("（你没指定 mask_target，我按指令里的部位自己认的）\n" if _auto_mt else "\n") if _masked else "")
        + (f"裁剪回贴：按 WeVisOne 分割「{_mt}」的边界裁出 {(_crop_box[2] - _crop_box[0]) if _crop_box else 0}×"
           f"{(_crop_box[3] - _crop_box[1]) if _crop_box else 0} 的一块，缩到 {float(crop_mp or 1):g}MP 给 Krea2 改，再按羽化遮罩贴回原图；"
           f"遮罩外像素直接来自原图（分割 +{_crop_sec:g}s）\n" if _crop_mode else "")
        + (f"出一批 2 张：① 1MP 直出的编辑块 {_small_wh[0]}×{_small_wh[1]}（看改了哪儿最直观）"
           f"　② 贴回原画布 {ow}x{oh}（成稿，尺寸＝原图）\n" if _crop_mode and _small_wh[0] else "")
        + (f"出一批 2 张：① 1MP 直出 {_small_wh[0]}×{_small_wh[1]}（模型原始结果）"
           f"　② 原尺寸成稿 {ow}x{oh}（插值对齐，尺寸＝原图）\n" if (not _crop_mode and _two and _small_wh[0]) else "")
        + f"输入：{name}（{w0}x{h0}）"
        + (f" + 第二张图 {n2}" if src2 else "")
        + f"\n输出：{ow}x{oh}，种子 {sd}（想复现就带上这个种子）"
        + ("（＝原图尺寸，没有缩小）" if (ow, oh) == (w0, h0) and w0 else "") + "\n"
        + (f"底子：原图是透明底，已先垫白再送模型（不垫会被画成黑底）\n" if _flattened else "")
        + _msk_note
        + _ov_note
        + (f"{_big_note}\n" if _big_note else "")
        + f"耗时：{res['seconds']} 秒{up_note}"
    )


_ZONE_WORDS = [
    "上衣", "衣身", "衬衫", "T恤", "外套", "夹克", "卫衣", "针织衫", "衣服", "裙子", "连衣裙",
    "短裤", "长裤", "裤脚", "裤子", "袖子", "袖口", "领口", "帽子", "头发", "脸部",
    "脸", "眼睛", "手", "鞋", "腿部", "腿", "背景",
]


def _guess_zone(prompt: str) -> str:
    """从「只补光影/体积」这类指令里猜出该遮哪个部位（  兜底用）。

    模型经常漏传 mask_target，验证 35B 两轮都没填。这里按句式认：
    取「补」字之前出现的部位名词（「只给上衣补体积和光影…脸和短裤都不要动」→ 上衣），
    越靠近「补」字越优先，长词优先（上衣 > 衣）。认不出来就返回空，退回整图重绘。
    """
    text = str(prompt or "")
    if not text:
        return ""
    if not re.search(r"补(上|个|一点|些)?(光影|体积|明暗|布褶|质感|细节)|只补|补一", text):
        return ""
    cut = len(text)
    for kw in ("补", "加强", "细化", "加亮", "加深"):
        i = text.find(kw)
        if 0 <= i < cut:
            cut = i
    head = text[:cut]
    best, best_pos, best_len = "", -1, 0
    for w in _ZONE_WORDS:
        i = head.rfind(w)
        if i < 0:
            continue
        end = i + len(w)
        if end > best_pos or (end == best_pos and len(w) > best_len):
            best, best_pos, best_len = w, end, len(w)
    return best


def _krea2_keep_design(prompt: str) -> list:
    """判断这条局部重绘请求其实是在要「只补光影/体积、款式别动」（）。

    命中就返回命中的词，让调用方改走 krea2_edit；不命中返回空列表。
    判据：出现了光影/体积类词，并且（出现了保款式类词 或 完全没出现重画/替换类词）。
    """
    text = str(prompt or "")
    if not text:
        return []
    # 先剔掉「不要整张重画 / 别重绘」这类否定句，否则模型自己写的否定话会把判断带偏
    flat = re.sub(
        r"(不要|别|不用|不需要|勿|禁止)[^，。；,;]{0,8}(重画|重新画|重绘|补线|去掉|移除|换掉|替换|擦掉)",
        "",
        text,
    )
    light = [k for k in ("光影", "明暗", "体积", "立体", "质感", "布褶", "褶皱", "打光") if k in text]
    if not light:
        return []
    design = [k for k in ("款式", "纹样", "设计", "盘扣", "滚边", "原样", "不变", "保持", "不要改变") if k in text]
    limit = [k for k in ("只", "仅", "别动", "不动") if k in text]
    redraw = [k for k in ("重画", "重新画", "补线", "去掉", "移除", "换掉", "替换", "擦掉", "去杂物", "修手", "修鞋") if k in flat]
    if redraw:
        return []
    if design or limit:
        return light + design + limit


@bind_job_emitter
async def krea2_inpaint(
    image: str = "auto",
    mask_target: str = "",
    prompt: str = "",
    grow: int = 6,
    steps: int = 8,
    denoise: float = 0.55,
    seed: int = -1,
    save_prefix: str = "krea2/inpaint",
    __event_emitter__=None,
    __chat_id__: str = None,
    __message_id__: str = None,
    __request__=None,
    __user__=None,
    __files__=None,
) -> str:
    """Krea 2 局部重绘 / 修复：只把遮罩里那一块重画得和周围一致。

    适合：补线、补色块、修崩坏的手/鞋/饰品、去掉遮罩里的杂物、透明底立绘的边缘修补、
    把遮罩里那件东西整个换掉。
    不适合：**「要保住款式只补光影/体积」**——遮罩内是整块重画的，纹样和配件会被重新解释
    （  验证：denoise 0.45 也会把盘扣数量和滚边走向换掉）。那种需求用 krea2_edit
    + ref_boost 0.65 + 光影画风卡。
    也不适合：按指令改颜色/改设计（用 krea2_edit）；不做画布外扩（本链路只处理图内区域）。

    :param image: 要修的图，默认 auto
    :param mask_target: 修哪里，填一个中文名词，交给 WeVisOne 自动分割，例如
        衣服 / 头发 / 脸 / 手 / 腿 / 鞋 / 帽子 / 背景。留空则用图片自带的透明通道当遮罩
        （透明底 PNG 立绘就是这个用法）。
    :param prompt: 描述这块区域该长什么样（这块衣料有什么样的明暗、褶皱、材质），会真正送进模型
    :param grow: 遮罩向外扩的百分比（默认 6），边缘接缝明显就调大到 10~15
    :param steps: 采样步数，默认 8（turbo）
    :param denoise: 遮罩内的重绘幅度，默认 0.55。
        **这一档决定「保设计」还是「换设计」**：0.4~0.6 只在原有颜色和纹样上加明暗、褶皱（保款式）；
        0.7 以上开始自己发挥，0.9~1.0 等于按 prompt 重新设计这块（款式会变）。
        用户说「只补光影/质感/体积、款式别动」就用 0.45~0.55；说「这块可以重做/换个花样」才用 0.8 以上。
    :param seed: 种子，-1 随机
    :param save_prefix: 保存前缀
    :return: 结果说明
    """
    try:
        data, name = _resolve_image(image, __files__, __chat_id__)
        w0, h0 = _img_size(data)
        src = _comfy_upload(data, name)
    except Exception as e:
        return f"读图就出问题了：{e}"

    #   硬拦：这条链保不住款式，用户要「只补光影/体积、设计别动」时直接改走 krea2_edit。
    # 光靠系统提示不管用（验证 35B 会跟着上一轮的历史继续选 inpaint），所以在工具里兜一层。
    _keeper = _krea2_keep_design(prompt)
    if _keeper:
        _why = "；".join(_keeper)
        _edit_prompt = str(prompt or "").strip()
        if not any(k in _edit_prompt for k in ("保持原样", "保持不变", "不要改变", "保持不动")):
            _edit_prompt += "衣服的款式、颜色、花纹、配饰保持原样，只增加明暗与体积刻画。"
        _res = await krea2_edit(
            prompt=_edit_prompt,
            image=image,
            mode="general",
            ref_boost=0.65,
            seed=seed,
            save_prefix="krea2/keepdesign",
            style_card="auto",
            __event_emitter__=__event_emitter__,
            __chat_id__=__chat_id__,
            __message_id__=__message_id__,
            __request__=__request__,
            __user__=__user__,
            __files__=__files__,
        )
        return (
            "这条需求没走局部重绘，已自动改走 krea2_edit（保款式）。\n"
            f"原因：遮罩内是整块重采样，会重编款式；这次的要求命中了「{_why}」。\n"
            "改用：krea2_edit + mode=general + ref_boost 0.65 + 光影画风卡，只加明暗不动设计。\n"
            "——\n"
            + str(_res)
        )

    target = str(mask_target or "").strip()
    use_alpha = not target
    if use_alpha and not _krea2_has_alpha(data):
        return (
            "这张图没有透明通道，得告诉我要修哪块。"
            "给 mask_target 填一个名词（衣服 / 头发 / 脸 / 手 / 鞋 / 背景），我用 WeVisOne 自动分割。"
        )
    try:
        g = _krea2_tpl(_KREA2_INPAINT_TPL)
    except Exception as e:
        return f"Krea2 局部重绘模板读不出来（{_proj('workflows', _KREA2_INPAINT_TPL)}）：{e}"

    g["1351"]["inputs"]["image"] = src
    g["1358"]["inputs"]["switch"] = not use_alpha
    if not use_alpha:
        g["1359:1333"]["inputs"]["query"] = target
    g["1356"]["inputs"]["生长百分比"] = max(0, int(grow))
    #   修：模板里 Krea2AnyPaintEncode 的 prompt 真正的来源不是节点 1360 的 text（那个输入被
    # anything 覆盖了，写进去是死参数），而是 CR Text Concatenate(1357, 1379) → showAnything。
    # 而 1379 是个开关：false 取 1344（CR Prompt Text）、true 取 1377（WD14 反推标签）。
    # 这么久以来真正送进模型的只有 1357 那句固定英文 + 空的 1344，所以「局部重绘的 prompt
    # 基本不听话」——不是不听，是根本没传进去。现在固定句留 1357，用户要求写进 1344。
    _say = str(prompt or "").strip()
    g["1357"]["inputs"]["prompt"] = _KREA2_ANYPAINT_FIXED
    if "1379" in g:
        g["1379"]["inputs"]["switch"] = False
    if "1344" in g:
        g["1344"]["inputs"]["prompt"] = _say
    g["1360"]["inputs"]["text"] = (
        _KREA2_ANYPAINT_FIXED + (". " + _say if _say else "")
    )
    g["1342"]["inputs"]["steps"] = max(1, int(steps))
    # denoise 是「保设计 / 换设计」的开关。模板原本写死 1.0，等于把遮罩内按 prompt 重画一遍，
    # 所以「只补光影」也会把款式改掉。默认压到 0.55，原有颜色与纹样能留住。
    g["1342"]["inputs"]["denoise"] = min(1.0, max(0.05, float(denoise)))
    sd = random.randint(1, 2**31 - 1) if int(seed) < 0 else int(seed)
    g["1362"]["inputs"]["seed"] = sd
    g["1337"]["inputs"]["filename_prefix"] = save_prefix

    res = await _submit_and_wait(g, timeout=900, kind="krea2_inpaint")
    if "error" in res:
        return res["error"]
    images = [i for i in res["images"] if i.get("path")] or res["images"]
    await _emit_images(
        images, __event_emitter__, __chat_id__, __message_id__, __request__, __user__,
    )
    ow, oh = _krea2_out_dims(images)
    return (
        f"修好了，图已显示。\n"
        f"遮罩：{'图片自带透明通道' if use_alpha else f'WeVisOne 自动分割「{target}」'}，外扩 {int(grow)}%\n"
        f"方式：AnyPaint 局部重绘 + Krea2-Kroma（{steps} 步，重绘幅度 {min(1.0, max(0.05, float(denoise))):.2f}），只改遮罩内，其余像素原样贴回\n"
        f"输入：{name}（{w0}x{h0}）→ 输出 {ow}x{oh}\n"
        f"种子：{sd}\n"
        f"耗时：{res['seconds']} 秒"
    )


# ---------------------------------------------------------------- 工具入口
# 面板要求模块里必须有 Tools 类，工具方法从它身上取。


class Tools:
    list_assets = staticmethod(list_assets)
    recall_last = staticmethod(recall_last)
    draw = staticmethod(draw)
    img2img = staticmethod(img2img)
    inpaint = staticmethod(inpaint)
    upscale_image = staticmethod(upscale_image)
    controlnet = staticmethod(controlnet)
    run_workflow = staticmethod(run_workflow)
    list_nodes = staticmethod(list_nodes)
    image_info = staticmethod(image_info)
    krea2_edit = staticmethod(krea2_edit)
    krea2_inpaint = staticmethod(krea2_inpaint)
