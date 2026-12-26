"""
title: Nyalia 出图
author: local
version: 0.2
description: 调用本地 ComfyUI 生成 Nyalia 画风插画（1216x832 二次采样到 2432x1664）
"""

import json
import os
import random
import time

import requests

COMFY = "http://127.0.0.1:8188"


def _load_cmp_paths():
    """本工具在 Open WebUI 里从数据库载入（__file__ 是临时文件），靠 CMP_HOME 找项目根。"""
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
        if os.path.isfile(p):
            try:
                spec = importlib.util.spec_from_file_location("cmp_paths", p)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
            except Exception:
                continue
    return None


_CMP_PATHS = _load_cmp_paths()
_PROJ = str(_CMP_PATHS.project_root()) if _CMP_PATHS is not None else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW = os.path.join(_PROJ, "workflows", "txt2img_hires.api.json")


class Tools:
    def draw(self, prompt: str) -> str:
        """按英文提示词画一张 Nyalia 画风插画，画完直接返回图片。

        :param prompt: 英文 danbooru 风格提示词，逗号分隔，描述画面内容；不要包含画风触发词
        """
        text = (prompt or "").strip()
        if not text:
            return "提示词为空，无法出图。请把画面描述补全。"

        try:
            with open(WORKFLOW, "r", encoding="utf-8") as f:
                wf = json.load(f)
        except Exception as e:
            return f"读取工作流失败：{e}"

        seed = random.randint(1, 2**31 - 1)
        wf["4"]["inputs"]["text"] = text
        for node in ("8", "10"):
            wf[node]["inputs"]["seed"] = seed

        try:
            r = requests.post(f"{COMFY}/prompt", json={"prompt": wf}, timeout=30)
            if r.status_code != 200:
                return f"ComfyUI 拒绝任务（{r.status_code}）：{r.text[:300]}"
            pid = r.json()["prompt_id"]
        except Exception as e:
            return f"连不上 ComfyUI（{COMFY}）：{e}。请确认 ComfyUI 已启动。"

        deadline = time.time() + 420
        while time.time() < deadline:
            time.sleep(2)
            try:
                h = requests.get(f"{COMFY}/history/{pid}", timeout=15).json()
            except Exception:
                continue
            if pid in h:
                entry = h[pid]
                status = (entry.get("status") or {}).get("status_str", "")
                if status == "error":
                    return "出图失败：ComfyUI 报错，请查看 ComfyUI 控制台。"
                for out in (entry.get("outputs") or {}).values():
                    for img in out.get("images", []) or []:
                        url = (
                            f"{COMFY}/view?filename={img['filename']}"
                            f"&subfolder={img.get('subfolder','')}&type={img.get('type','output')}"
                        )
                        return (
                            f"画好了（2432×1664，Nyalia 画风）：\n\n"
                            f"![出图]({url})\n\n"
                            f"提示词：{text}\n种子：{seed}"
                        )

        return "等了 7 分钟还没出图，ComfyUI 可能卡住了。"