import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "tools"))
import cmp_paths as _cp  # 路径来自 config/paths.json
_PROJ = _os.path.dirname(_os.path.abspath(__file__))
import json
import sys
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


content = open(_os.path.join(_PROJ, "tools", "nyalia_draw.py"), encoding="utf-8").read()

code, res = call(
    "POST",
    "/api/v1/tools/create",
    {
        "id": "nyalia_draw",
        "name": "Nyalia 出图",
        "content": content,
        "meta": {"description": "调用本地 ComfyUI 生成 Nyalia 画风插画（2432x1664）"},
    },
)
print("create tool:", code, str(res)[:300])

code, m = call("GET", "/api/v1/models/model?id=comfyui-assistant")
print("get model:", code)
if code != 200:
    sys.exit(1)

print("current toolIds:", m.get("meta", {}).get("toolIds"))
m.setdefault("meta", {})["toolIds"] = ["nyalia_draw"]
code, res = call(
    "POST",
    "/api/v1/models/model/update?id=comfyui-assistant",
    {
        "id": "comfyui-assistant",
        "name": m.get("name"),
        "base_model_id": m.get("base_model_id"),
        "meta": m.get("meta"),
        "params": m.get("params"),
        "access_control": m.get("access_control"),
    },
)
print("attach tool:", code, str(res)[:300])

code, chk = call("GET", "/api/v1/models/model?id=comfyui-assistant")
print("verify toolIds:", chk.get("meta", {}).get("toolIds") if code == 200 else code)