# -*- coding: utf-8 -*-
"""L2 契约测试：磁盘源码 ↔ 数据库 ↔ 工作流 ↔ 前端注入。

这一层是本工程最重要的一道闸门。原因：
工具代码的真相在 DB 的 tool.content，磁盘只是源文件（要跑 配置双身份.py 才推过去）。
改了磁盘忘了推库，页面跑的还是旧代码，而且没有任何报错——只能靠这层测试发现。
"""
import json
import re

import pytest

from _paths import (
    CMP_HOME,
    INDEX_HTML,
    INJECTED_ASSETS,
    MODEL_IDS,
    OVERRIDE_FIELDS,
    TOOL_IDS,
)

FLOW_SRC = CMP_HOME / "tools" / "comfy_flow.py"
EDIT_WF = CMP_HOME / "workflows" / "krea2_edit.api.json"


@pytest.fixture(scope="module")
def disk_src() -> str:
    return FLOW_SRC.read_text(encoding="utf-8")


# ---------------------------------------------------------------- 工具与 DB


def test_tool_rows_exist(db):
    """三条身份工具必须都在库里。"""
    ids = {r[0] for r in db.execute("select id from tool")}
    missing = [t for t in TOOL_IDS if t not in ids]
    assert not missing, f"库里缺少工具：{missing}"


def test_db_content_covers_all_disk_functions(disk_src, tool_content):
    """磁盘上每个顶层函数都必须出现在 DB 的 comfy_edit 里。

    这是「改了磁盘忘推库」的最强检测：新增/改名一个函数而没跑 配置双身份.py，
    这个断言立刻红。反之也说明库里的代码是旧的。
    """
    disk_defs = set(re.findall(r"^def ([a-zA-Z_]\w*)", disk_src, re.M))
    assert len(disk_defs) > 100, f"解析到的函数太少（{len(disk_defs)}），正则可能失效"
    db_content = tool_content("comfy_edit")
    missing = sorted(n for n in disk_defs if f"def {n}(" not in db_content)
    assert not missing, (
        f"这些函数在磁盘有、DB 里没有，说明改完没跑「配置双身份.py」推库：{missing}"
    )


def test_db_content_has_override_anchor(tool_content):
    """overrides 参数必须已经在库里的代码里。"""
    content = tool_content("comfy_edit")
    for anchor in ('overrides: str = ""', "_KREA2_OVERRIDE_OK"):
        assert anchor in content, f"DB 里缺少 {anchor}，overrides 没推上去"


def test_disk_override_anchor(disk_src):
    """磁盘源码里 overrides 的三处改动都在。"""
    for anchor in ("_KREA2_OVERRIDE_OK = (", 'overrides: str = ""', "def krea2_edit("):
        assert anchor in disk_src, f"磁盘源码缺少 {anchor}"


def test_override_whitelist_is_exactly_five(disk_src):
    """白名单必须恰好是那 5 个字段——多一个少一个都算行为变更。"""
    m = re.search(r"_KREA2_OVERRIDE_OK\s*=\s*\((.*?)\)", disk_src, re.S)
    assert m, "没找到 _KREA2_OVERRIDE_OK 的定义"
    fields = tuple(re.findall(r'"([^"]+)"', m.group(1)))
    assert fields == (
        "ref_position",
        "ref_position_a",
        "ref_boost_a",
        "weight_dtype",
        "grounding_px",
    ), f"白名单被改动了：{fields}"
    assert set(fields) == OVERRIDE_FIELDS


# ---------------------------------------------------------------- 系统提示


def test_krea2_system_core_rules(model_params):
    """改图身份的系统提示里，几条硬规则不能丢。"""
    system = model_params("comfyui-krea2")["system"]
    for anchor in ("动手，别只汇报", "先判方向", "双图合成", "不要翻成英文"):
        assert anchor in system, f"系统提示缺少关键规则段：{anchor}"


def test_krea2_system_override_is_opt_in(model_params):
    """overrides 必须是「默认不传」的口径，否则模型会到处乱传。"""
    system = model_params("comfyui-krea2")["system"]
    assert "默认一律不传" in system, "缺少 overrides 默认不传的约束"
    assert "ref_position" in system, "系统提示没教模型怎么用 ref_position"


def test_system_length_floor(model_params):
    """系统提示长度下限：防止误推成空串或半截。"""
    assert len(model_params("comfyui-krea2")["system"]) >= 5000
    assert len(model_params("comfyui-anima")["system"]) >= 2000


def test_model_rows_exist(db):
    ids = {r[0] for r in db.execute("select id from model")}
    missing = [m for m in MODEL_IDS if m not in ids]
    assert not missing, f"库里缺少模型行：{missing}"


# ---------------------------------------------------------------- 前端注入


@pytest.fixture(scope="module")
def index_html() -> str:
    assert INDEX_HTML.exists(), f"找不到 {INDEX_HTML}"
    return INDEX_HTML.read_text(encoding="utf-8")


def test_index_html_injections(index_html):
    """四段资源必须都注入，且都带缓存版本号。"""
    for asset in INJECTED_ASSETS:
        pattern = rf"{re.escape(asset)}\?v=\d+"
        assert re.search(pattern, index_html), f"index.html 里没有正常注入 {asset}?v=N"


def test_injection_versions_positive(index_html):
    """版本号必须是正整数，防止写成 v=0 或 v=（空）。"""
    for asset in INJECTED_ASSETS:
        m = re.search(rf"{re.escape(asset)}\?v=(\d+)", index_html)
        assert m, f"{asset} 缺版本号"
        assert int(m.group(1)) >= 1, f"{asset} 版本号异常：{m.group(1)}"


def test_assets_exist_on_disk():
    """注入的资源文件必须真的在 3030 的静态目录里。"""
    assets = CMP_HOME / "gallery" / "assets"
    for name in INJECTED_ASSETS:
        assert (assets / name).exists(), f"静态目录缺 {name}"


# ---------------------------------------------------------------- 工作流


@pytest.fixture(scope="module")
def edit_wf() -> dict:
    assert EDIT_WF.exists(), f"找不到 {EDIT_WF}"
    return json.loads(EDIT_WF.read_text(encoding="utf-8"))


def test_workflow_node_count(edit_wf):
    """21 节点是这条链的结构基线，动了就该有人来解释。"""
    assert len(edit_wf) == 21, f"krea2_edit 节点数变成 {len(edit_wf)}，结构被改动过"


def test_workflow_fixed_sampler_params(edit_wf):
    """turbo 固定值：steps=8 / cfg=1 / er_sde / simple / denoise=1。

    denoise 必须是 1：KSampler 的 latent 来自空 latent（switch=false），
    调低它只会出废图，不是「少改一点」。这条断言防的就是有人手滑去调它。
    """
    ks = edit_wf["9"]["inputs"]
    assert ks["steps"] == 8
    assert ks["cfg"] == 1
    assert ks["sampler_name"] == "er_sde"
    assert ks["scheduler"] == "simple"
    assert ks["denoise"] == 1, "denoise 被改了，这条链不是 img2img，调低会出废图"


def test_workflow_patch_node_has_override_fields(edit_wf):
    """节点 7 必须自带这 5 个可覆盖字段的默认值，否则 overrides 无从下手。"""
    inputs = edit_wf["7"]["inputs"]
    for field in ("ref_position", "ref_position_a", "ref_boost_a", "fit_mode"):
        assert field in inputs, f"节点 7 缺少 {field}"
    assert inputs["ref_position"] == "aligned (trained)"
    assert inputs["ref_position_a"] == "aligned (trained)"


def test_workflow_switchnode_is_off(edit_wf):
    """ComfySwitchNode 必须 switch=false（走空 latent），这是 overrides 不开 denoise 的依据。"""
    assert edit_wf["26"]["inputs"]["switch"] is False