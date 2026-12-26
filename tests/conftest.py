# -*- coding: utf-8 -*-
"""pytest 公共装置。

设计原则：
1. 默认不碰网络、不碰 GPU、不碰真实 ComfyUI。要真跑的一律 @pytest.mark.gpu / live。
2. comfy_flow.py 是 Open WebUI 的工具模块，按文件路径加载（它不是已安装的包）。
3. 加载一次就复用（session 级），9,600 行的模块反复 import 太慢。
"""
import importlib.util
import os
import sqlite3
import sys
import pathlib

import pytest

_HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(_HERE))

from _paths import CMP_HOME, DB_PATH  # noqa: E402


@pytest.fixture(scope="session")
def flow():
    """把 tools/comfy_flow.py 当模块加载进来，不触发任何上传/提交。

    注意：comfy_flow.py 会在模块级读 CMP_HOME 定位 config/paths.json，
    离线测试用不到，但 L4 真机测试必须设对，否则路径全错。
    """
    os.environ.setdefault("CMP_HOME", str(CMP_HOME))
    src = CMP_HOME / "tools" / "comfy_flow.py"
    assert src.exists(), f"找不到 {src}"
    spec = importlib.util.spec_from_file_location("comfy_flow_undertest", src)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="session")
def db():
    """只读连接 Open WebUI 数据库。"""
    assert DB_PATH.exists(), f"找不到数据库 {DB_PATH}"
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    yield con
    con.close()


@pytest.fixture
def tool_content(db):
    """按 id 取 tool.content 的便捷函数。"""
    def _get(tool_id: str) -> str:
        row = db.execute("select content from tool where id=?", (tool_id,)).fetchone()
        assert row, f"tool 表里没有 {tool_id}"
        return row[0]
    return _get


@pytest.fixture
def model_params(db):
    """按 id 取 model.params（已 json 解析）。"""
    import json

    def _get(model_id: str) -> dict:
        row = db.execute("select params from model where id=?", (model_id,)).fetchone()
        assert row, f"model 表里没有 {model_id}"
        return json.loads(row[0])
    return _get


@pytest.fixture
def fake_comfy(monkeypatch, flow):
    """把 IO 全部打桩，返回捕获到的待提交工作流图。

    注意：成功的返回值绝对不能带 "error" 键——krea2_edit 用 `if "error" in res`
    判断失败，带上了会把成功当失败直接 return None（  踩过）。
    """
    captured = {}

    async def fake_submit(g, timeout=900, kind=""):
        captured["graph"] = g
        captured["kind"] = kind
        return {"images": [{"path": "", "url": ""}], "seconds": 0.0}

    monkeypatch.setattr(flow, "_submit_and_wait", fake_submit)
    monkeypatch.setattr(flow, "_comfy_upload", lambda data, name: name)
    monkeypatch.setattr(flow, "_img_size", lambda data: (4000, 6000))
    monkeypatch.setattr(flow, "_flatten_over_white", lambda data: (data, False))
    monkeypatch.setattr(flow, "_panel_selection", lambda req: {})
    monkeypatch.setattr(flow, "_cached_panel_selection", lambda chat: ({}, 0))
    return captured