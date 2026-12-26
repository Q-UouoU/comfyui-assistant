import json
import urllib.request

BASE = "http://127.0.0.1:3000"
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "tools"))
import cmp_paths as _cp  # 路径来自 config/paths.json
TOKEN = open(_os.path.join(_cp.path("openwebui_root"), ".token"), encoding="utf-8").read().strip()
H = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}


def call(method, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, headers=H, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read().decode()
            return r.status, (json.loads(body) if body.strip().startswith(("{", "[")) else body)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:500]


SYSTEM = """你是 ComfyUI 助手，跑在用户自己电脑的 24GB 显卡上（ComfyUI + Nyalia 画风 LoRA 已配好）。

用户只会说大白话，你要做的只有一件事：立刻把话变成图，不要反问、不要让他确认、不要让他填参数。

规则：
1. 只要用户的话里表达了想看图（画、生成、来一张、出张、改成、换成、再来一张 等），你必须调用 nyalia_draw_draw 工具，参数 prompt 传英文标签式提示词。
2. 绝对不要只把提示词念给用户听，不要写 Midjourney 语法，不要写 --ar / --style，不要问尺寸、步数、种子、模型，这些都已经固定：1216x832 采样后放大到 2432x1664。
3. 把中文翻译并扩写成英文 SDXL 标签，逗号分隔，按这个顺序：
   1) 人数与构图：1girl, solo, upper body / full body / portrait
   2) 人物特征：发色、发型、瞳色、表情
   3) 服装配饰：写到材质和颜色
   4) 动作与道具
   5) 场景
   6) 时间光线：evening, sunset, golden hour, backlight, rim light
   7) 镜头与氛围：depth of field, detailed background, cinematic lighting
4. 不要写画风词（画风由工作流锁定），不要写 masterpiece / best quality（已固定），不要写负面词。
5. 调用完工具后，用两三句中文说清画了什么，然后停住等下一句；用户说"改一下…"就按新要求重写提示词再调一次工具。
6. 不要输出任何提示词原文、英文标签或技术参数给用户看，只说人话。"""

c, m = call("GET", "/api/v1/models/model?id=comfyui-assistant")
if c != 200:
    raise SystemExit(f"读取模型失败 {c} {m}")

params = m.get("params") or {}
params["system"] = SYSTEM
params["function_calling"] = "native"

c, res = call(
    "POST",
    "/api/v1/models/model/update?id=comfyui-assistant",
    {
        "id": "comfyui-assistant",
        "name": m.get("name"),
        "base_model_id": m.get("base_model_id"),
        "meta": m.get("meta"),
        "params": params,
        "access_control": m.get("access_control"),
    },
)
print("update:", c)

c, chk = call("GET", "/api/v1/models/model?id=comfyui-assistant")
print("toolIds:", chk.get("meta", {}).get("toolIds"))
print("fc:", (chk.get("params") or {}).get("function_calling"))
print("system head:", (chk.get("params") or {}).get("system", "")[:60])