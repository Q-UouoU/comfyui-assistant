# -*- coding: utf-8 -*-
"""L3 集成（离线打桩）：krea2_edit 的 overrides 注入。

承接 测35B/test_overrides.py 的 5 个用例，改成 pytest、带真断言。
不上传、不提交、不占显存——只检查最终工作流图上的节点值。
"""
import asyncio
import io
import json

import pytest
from PIL import Image

from _paths import CMP_HOME

WF = CMP_HOME / "workflows" / "krea2_edit.api.json"


@pytest.fixture
def png():
    buf = io.BytesIO()
    Image.new("RGBA", (64, 96), (255, 255, 255, 255)).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def patched(flow, fake_comfy, monkeypatch, png):
    """补齐 conftest 没打的两个 IO 点，返回 captured。"""
    monkeypatch.setattr(flow, "_resolve_image", lambda img, files=None, chat=None: (png, "probe.png"))

    async def noop_emit(*a, **k):
        return None

    monkeypatch.setattr(flow, "_emit_images", noop_emit)
    return fake_comfy


def _run(flow, overrides):
    return asyncio.run(
        flow.krea2_edit(
            prompt="把上衣的光影补一下，其余保持不变",
            image="probe.png",
            overrides=overrides,
            keep_size=False,
        )
    )


def test_override_by_type(flow, patched):
    """按类型定位：所有 Krea2EditModelPatch 节点都该被改。"""
    out = _run(flow, '[{"type":"Krea2EditModelPatch","inputs":{"ref_position":"beside"}}]')
    g = patched["graph"]
    assert g["7"]["inputs"]["ref_position"] == "beside"
    assert "覆盖" in out


def test_override_by_id_two_fields(flow, patched):
    """按 id 定位，一次改两个字段。"""
    out = _run(flow, '{"id":"7","inputs":{"ref_position_a":"bag of features","ref_boost_a":0.5}}')
    g = patched["graph"]
    assert g["7"]["inputs"]["ref_position_a"] == "bag of features"
    assert g["7"]["inputs"]["ref_boost_a"] == 0.5
    assert "覆盖" in out


def test_denoise_is_rejected(flow, patched):
    """denoise 不在白名单里，必须被拒收，且不能动到 KSampler。"""
    out = _run(flow, '[{"type":"KSampler","inputs":{"denoise":0.6}}]')
    g = patched["graph"]
    assert g["9"]["inputs"]["denoise"] == 1, "denoise 被改了——这条链不是 img2img"
    assert any(k in out for k in ("可改", "不支持", "拒", "允许")), f"没给出拒收说明：{out[-300:]}"


def test_broken_json_is_reported(flow, patched):
    """JSON 语法错误不能静默忽略，也不能把工作流改坏。"""
    out = _run(flow, '[{"type":"Krea2EditModelPatch", inputs:}]')
    g = patched["graph"]
    assert g["7"]["inputs"]["ref_position"] == "aligned (trained)"
    assert any(k in out for k in ("JSON", "格式", "解析")), f"没说明 JSON 有问题：{out[-300:]}"


def test_empty_overrides_changes_nothing(flow, patched):
    """不传时必须与工作流默认值完全一致。"""
    wf = json.loads(WF.read_text(encoding="utf-8"))
    _run(flow, "")
    g = patched["graph"]
    for nid in ("7", "9"):
        for k, v in wf[nid]["inputs"].items():
            if isinstance(v, list):
                continue
            assert g[nid]["inputs"][k] == v, f"节点 {nid}.{k} 被动过：{v} → {g[nid]['inputs'][k]}"