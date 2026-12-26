"""ComfyUI 助手 · 路径总闸（）

所有跨目录的绝对路径都从 <项目根>/config/paths.json 读，代码、启动脚本里不再写死盘符。
打包换机器时只改这一个文件（或整个目录跟着挪），其余文件不用动。

解析顺序（优先级从高到低）：
    1. 环境变量   CMP_HOME（项目根） / CMP_COMFYUI_ROOT / CMP_OWUI_ROOT / CMP_COMFYUI_PYTHON /
                  CMP_OWUI_PYTHON / CMP_LLAMA_EXE / CMP_LLM_MODEL / CMP_LLM_MMPROJ / CMP_LLAMA_LOG …
    2. config/paths.json 里显式写的键
    3. 由 comfyui_root / openwebui_root / llm_model 推导出来的缺省值（见 DEFAULTS）

相对路径一律以项目根为基准（比如 "openwebui_root": "../open-webui"）。
值里可以用 %ENV% 展开环境变量。

被谁用：
    - tools/comfy_flow.py、functions/comfy_context_trim.py（在 Open WebUI 里从数据库载入，__file__ 是临时文件，
      所以它们靠启动器 serve.py 设的 CMP_HOME 环境变量找到本模块）
    - gallery/server.py 及其同目录脚本（自己就能靠 __file__ 推出项目根，无需环境变量）
    - open-webui/serve.py、cmp_auto.py、llama_gate.py
    - 各 .ps1 启动器（由 paths.ps1 读同一份 config/paths.json）
"""
from __future__ import annotations

import json
import os
from pathlib import Path

_ROOT_CACHE = {"v": None}
_DATA_CACHE = {"p": None, "data": None}

# 环境变量 -> 配置键
ENV_KEYS = {
    "CMP_COMFYUI_ROOT": "comfyui_root",
    "CMP_COMFYUI_PYTHON": "comfyui_python",
    "CMP_COMFYUI_OUTPUT": "comfyui_output",
    "CMP_OWUI_ROOT": "openwebui_root",
    "CMP_OWUI_PYTHON": "openwebui_python",
    "CMP_LLAMA_EXE": "llama_exe",
    "CMP_LLM_MODEL": "llm_model",
    "CMP_LLM_MMPROJ": "llm_mmproj",
    "CMP_LLAMA_LOG": "llama_log",
    "CMP_LLAMA_GATE_LOG": "llama_gate_log",
    "CMP_COMFYUI_EXTRA_MODELS": "comfyui_extra_models",
    "CMP_LORA_DIR": "lora_dir_override",
}

# 相对路径 / 缺省推导用得到的键（值为相对项目根的路径或占位符，见 _derive）
DEFAULTS = {
    "comfyui_root": "",
    "comfyui_python": "",
    "comfyui_output": "",
    "comfyui_input": "",
    "comfyui_temp": "",
    "comfyui_custom_nodes": "",
    "comfyui_extra_models": "",
    "insightface_root": "",
    "lora_dirs": [],
    "openwebui_root": "",
    "openwebui_python": "",
    "openwebui_data": "",
    "webui_db": "",
    "uploads_dir": "",
    "panel_cache_file": "",
    "llama_exe": "",
    "llm_model": "",
    "llm_mmproj": "",
    "llama_log": "",
    "llama_gate_log": "",
    # 项目内部（都由 project_root 推出，正常不用写进 json）
    "jobs_dir": "out/jobs",
    "workflows_used_dir": "out/workflows_used",
    "gen_guard_file": "out/jobs/gen_guard.json",
    "masks_dir": "masks",
    "lock_ref_dir": "锁图参考",
    "ctx_usage_path": "out/ctx_usage.json",
    "ctx_debug_log": "out/ctx_debug.log",
    "tagdict_path": "tools/tagdict.py",
}


def project_root() -> Path:
    """项目根：环境变量 CMP_HOME 优先，否则本文件所在 tools/ 的上一级。"""
    if _ROOT_CACHE["v"] is not None:
        return _ROOT_CACHE["v"]
    env = (os.environ.get("CMP_HOME") or "").strip().strip('"')
    if env and os.path.isdir(env):
        _ROOT_CACHE["v"] = Path(env).resolve()
        return _ROOT_CACHE["v"]
    here = Path(__file__).resolve().parent          # <root>/tools
    _ROOT_CACHE["v"] = here.parent
    return _ROOT_CACHE["v"]


def config_path() -> Path:
    return project_root() / "config" / "paths.json"


def _norm(val, root: Path):
    """相对路径按项目根展开；%VAR% 展开；统一 normpath。"""
    if val is None:
        return ""
    if isinstance(val, list):
        return [x for x in (_norm(v, root) for v in val) if x]
    s = os.path.expandvars(str(val)).strip()
    if not s:
        return ""
    p = Path(s)
    if not p.is_absolute():
        p = root / p
    return os.path.normpath(str(p))


def _derive(raw: dict, root: Path) -> dict:
    """在用户写死的键之上，补齐/推导派生键（没显式写才推）。"""
    out = dict(raw)
    comfy_rel = Path(out.get("comfyui_root") or "")
    comfy_abs = Path(out.get("comfyui_root")) if out.get("comfyui_root") else None
    if comfy_abs is not None:
        # ComfyUI 根：...\ComfyUI-aki-v3\ComfyUI  →  上一级是 ...\ComfyUI-aki-v3（含 python\python.exe）
        v3_dir = comfy_abs.parent
        if not out.get("comfyui_output"):
            out["comfyui_output"] = os.path.join(str(comfy_abs), "output")
        if not out.get("comfyui_input"):
            out["comfyui_input"] = os.path.join(str(comfy_abs), "input")
        if not out.get("comfyui_temp"):
            out["comfyui_temp"] = os.path.join(str(comfy_abs), "temp")
        if not out.get("comfyui_custom_nodes"):
            out["comfyui_custom_nodes"] = os.path.join(str(comfy_abs), "custom_nodes")
        if not out.get("insightface_root"):
            out["insightface_root"] = os.path.join(str(comfy_abs), "models", "insightface")
        if not out.get("comfyui_python"):
            cand = os.path.join(str(v3_dir), "python", "python.exe")
            out["comfyui_python"] = cand
        if not out.get("comfyui_extra_models"):
            out["comfyui_extra_models"] = os.path.normpath(os.path.join(str(v3_dir), ".."))
        if not out.get("lora_dirs"):
            out["lora_dirs"] = [
                os.path.join(out["comfyui_extra_models"], "Lora"),
                os.path.join(str(comfy_abs), "models", "loras"),
            ]
        # 日志默认跟 ComfyUI 的上级目录放一起
        if not out.get("comfyui_log"):
            out["comfyui_log"] = os.path.join(os.path.normpath(os.path.join(str(v3_dir), "..")), "comfyui.log")
    if out.get("lora_dir_override"):
        out["lora_dirs"] = [out["lora_dir_override"]]
    elif isinstance(out.get("lora_dirs"), str) and out["lora_dirs"]:
        out["lora_dirs"] = [out["lora_dirs"]]
    elif out.get("lora_dirs"):
        out["lora_dirs"] = list(out["lora_dirs"])
    if not out.get("lora_dir"):
        out["lora_dir"] = (out.get("lora_dirs") or [""])[0]

    ow = out.get("openwebui_root") or ""
    if ow:
        if not out.get("openwebui_data"):
            out["openwebui_data"] = os.path.join(ow, "data")
        dat = out["openwebui_data"]
        if not out.get("webui_db"):
            out["webui_db"] = os.path.join(dat, "webui.db")
        if not out.get("uploads_dir"):
            out["uploads_dir"] = os.path.join(dat, "uploads")
        if not out.get("panel_cache_file"):
            out["panel_cache_file"] = os.path.join(dat, "comfy_panel_cache.json")
        if not out.get("openwebui_python"):
            out["openwebui_python"] = os.path.join(ow, "venv", "Scripts", "python.exe")

    if out.get("llm_model") and not out.get("llm_mmproj"):
        d = os.path.dirname(out["llm_model"])
        for cand in ("mmproj-Qwen4-35B-A3B-F16.gguf", "mmproj-F16.gguf"):
            if os.path.exists(os.path.join(d, cand)):
                out["llm_mmproj"] = os.path.join(d, cand)
                break
    if out.get("llama_exe") and not out.get("llama_log"):
        out["llama_log"] = _llama_home_log(out["llama_exe"], "llama-server.log", root)
    if not out.get("llama_gate_log"):
        src = out.get("llama_exe") or out.get("llm_model") or ""
        out["llama_gate_log"] = _llama_home_log(src, "llama-gate-server.log", root) if src else os.path.join(str(root), "out", "llama-gate-server.log")
    return out


def _llama_home_log(exe_or_model: str, name: str, root: Path) -> str:
    """默认把日志放在“模型根”目录：…\\LLM\\llama.cpp\\bin\\x.exe → …\\LLM\\name；
    …\\LLM\\xxx.gguf → …\\LLM\\name。层级不够就退回项目 out/ 目录。"""
    p = Path(exe_or_model)
    parts = p.parts
    for i, seg in enumerate(parts):
        if seg.lower() in ("llama.cpp", "llama-server.exe") or seg.lower().endswith(".gguf"):
            home = Path(*parts[:i]) if i > 0 else root
            return os.path.normpath(os.path.join(str(home), name))
    return os.path.join(str(root), "out", name)


def load(force: bool = False) -> dict:
    """返回解析好的完整路径表（缓存；改完 paths.json 后重启服务生效，或 load(force=True)）。"""
    if _DATA_CACHE["data"] is not None and not force:
        return _DATA_CACHE["data"]
    root = project_root()
    cp = config_path()
    raw = {}
    if cp.exists():
        try:
            with open(cp, "r", encoding="utf-8-sig") as f:
                raw = json.load(f) or {}
        except Exception:
            raw = {}
    merged = dict(DEFAULTS)
    for k, v in raw.items():
        if k.startswith("_") or k == "note":
            continue
        merged[k] = v
    # 环境变量覆盖（最高优先级）
    for env, key in ENV_KEYS.items():
        v = (os.environ.get(env) or "").strip()
        if v:
            merged[key] = os.path.expandvars(v)
    # 归一化：列表保持列表，其余按项目根展开
    norm = {}
    for k, v in merged.items():
        norm[k] = _norm(v, root)
    norm["project_root"] = str(root)
    norm = _derive(norm, root)
    norm["_config_path"] = str(cp)
    _DATA_CACHE["data"] = norm
    return norm


def get(key: str, default=None):
    return load().get(key, default)


def path(key: str, default: str = "") -> str:
    v = load().get(key)
    if isinstance(v, list):
        return v[0] if v else default
    return v or default


def paths(key: str):
    v = load().get(key)
    return list(v) if isinstance(v, list) else ([v] if v else [])


def exists(key: str) -> bool:
    v = load().get(key)
    if isinstance(v, list):
        return any(os.path.exists(x) for x in v)
    return bool(v) and os.path.exists(str(v))


def summary() -> dict:
    """体检用：每个关键路径是否存在。"""
    d = load()
    out = {}
    for k in ("comfyui_root", "comfyui_python", "comfyui_output", "openwebui_root", "openwebui_python",
              "webui_db", "uploads_dir", "llama_exe", "llm_model", "llm_mmproj", "jobs_dir", "masks_dir",
              "lock_ref_dir", "tagdict_path"):
        v = d.get(k) or ""
        out[k] = {"path": v, "exists": bool(v) and os.path.exists(v)}
    out["lora_dirs"] = [{"path": x, "exists": os.path.exists(x)} for x in (d.get("lora_dirs") or [])]
    return out


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    print("project_root:", project_root())
    print("config      :", config_path())
    print(json.dumps(summary(), ensure_ascii=False, indent=1))