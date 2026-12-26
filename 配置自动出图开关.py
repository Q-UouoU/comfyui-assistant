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
        return e.code, e.read().decode()[:400]


CODE = '''"""
title: 自动开启图片生成
author: local
version: 0.1
description: 让每个新对话都默认具备 generate_image 能力，用户不必手动点开"图片"开关
"""

from pydantic import BaseModel


class Filter:
    class Valves(BaseModel):
        enabled: bool = True

    def __init__(self):
        self.valves = self.Valves()

    async def inlet(self, body: dict, __user__: dict = None, __model__: dict = None) -> dict:
        if not self.valves.enabled:
            return body
        features = body.get("features") or {}
        features["image_generation"] = True
        body["features"] = features
        return body
'''

c, res = call(
    "POST",
    "/api/v1/functions/create",
    {
        "id": "force_image_gen",
        "name": "自动开启图片生成",
        "type": "filter",
        "content": CODE,
        "meta": {"description": "每个新对话默认可用 generate_image"},
    },
)
print("create filter:", c, str(res)[:200])

c, m = call("GET", "/api/v1/models/model?id=comfyui-assistant")
if c != 200:
    raise SystemExit(f"读模型失败 {c} {m}")

meta = m.get("meta") or {}
meta["filterIds"] = ["force_image_gen"]
meta["toolIds"] = []  # 改回内置出图，避免两个出图工具打架

params = m.get("params") or {}
params["function_calling"] = "native"

c, res = call(
    "POST",
    "/api/v1/models/model/update?id=comfyui-assistant",
    {
        "id": "comfyui-assistant",
        "name": m.get("name"),
        "base_model_id": m.get("base_model_id"),
        "meta": meta,
        "params": params,
        "access_control": m.get("access_control"),
    },
)
print("update model:", c)

c, chk = call("GET", "/api/v1/models/model?id=comfyui-assistant")
print("filterIds:", chk.get("meta", {}).get("filterIds"), "toolIds:", chk.get("meta", {}).get("toolIds"))