# -*- coding: utf-8 -*-
"""测试用的常量与路径。

单独成文件而不是塞进 conftest，是为了让 test_*.py 能 `from _paths import ...`，
conftest 只负责 sys.path 和 fixture。
"""
import os
import pathlib

# 项目根（ComfyUI 助手）。默认取本仓库根目录，可用环境变量覆盖
CMP_HOME = pathlib.Path(
    os.environ.get("CMP_HOME") or pathlib.Path(__file__).resolve().parents[1]
)

# Open WebUI 根与数据库（工具代码的真相在库里的 tool.content）
# 默认按「四个目录同级」的布局推导：<父目录>/open-webui
OWUI_ROOT = pathlib.Path(
    os.environ.get("CMP_OWUI_ROOT") or (CMP_HOME.parent / "open-webui")
)
DB_PATH = OWUI_ROOT / "data" / "webui.db"
INDEX_HTML = (
    OWUI_ROOT
    / "venv"
    / "Lib"
    / "site-packages"
    / "open_webui"
    / "frontend"
    / "index.html"
)

# 三个身份工具 + 四个模型行
TOOL_IDS = ("comfy_draw", "comfy_kdraw", "comfy_edit")
MODEL_IDS = ("comfyui-anima", "comfyui-krea2", "comfyui-krea2-draw")

# 可覆盖字段白名单（）
OVERRIDE_FIELDS = {
    "ref_position",
    "ref_position_a",
    "ref_boost_a",
    "weight_dtype",
    "grounding_px",
}

# 前端注入的四段资源
INJECTED_ASSETS = ("gallery.js", "gallery.css", "ctx-meter.js", "model-picker.js")