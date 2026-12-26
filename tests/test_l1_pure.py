# -*- coding: utf-8 -*-
"""L1 纯函数单元测试。

只断言「行为契约」，不断言实现细节——否则每次微调都会假红。
这些函数都不碰网络、不碰 GPU，跑一次 0.1 秒，适合每次都跑。
"""
import io

import pytest
from PIL import Image


@pytest.fixture(scope="module")
def png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 96), (255, 255, 255)).save(buf, "PNG")
    return buf.getvalue()


# ---------------------------------------------------------------- 中文判定


@pytest.mark.parametrize(
    "text,expected",
    [
        ("把上衣改成深墨绿色", True),
        ("一个女孩", True),
        ("1girl, solo, white shirt", False),
        ("", False),
    ],
)
def test_has_cjk(flow, text, expected):
    assert flow._has_cjk(text) is expected


# ---------------------------------------------------------------- 重复护栏用的签名


def test_variant_sig_is_deterministic(flow):
    assert flow._gen_variant_sig("a", 1, {"k": "v"}) == flow._gen_variant_sig("a", 1, {"k": "v"})


def test_variant_sig_distinguishes_values(flow):
    """不同参数必须产生不同签名。

    历史事故：用数组当 JSON.stringify 的 replacer，会把嵌套对象的键全部过滤掉，
    导致所有签名塌缩成同一个字符串、每次正常调用都被判成重复。这条就是防它。
    """
    assert flow._gen_variant_sig({"a": 1}) != flow._gen_variant_sig({"a": 2})
    assert flow._gen_variant_sig({"a": {"b": 1}}) != flow._gen_variant_sig({"a": {"b": 2}})


def test_variant_sig_returns_str(flow):
    assert isinstance(flow._gen_variant_sig(None), str)


# ---------------------------------------------------------------- 图尺寸


def test_img_size(flow, png_bytes):
    assert flow._img_size(png_bytes) == (64, 96)


# ---------------------------------------------------------------- 批次与像素上限


@pytest.mark.parametrize("w,h", [(832, 1248), (4000, 6000), (1024, 1024)])
def test_batch_max_for_is_positive(flow, w, h):
    n = flow._batch_max_for(w, h)
    assert isinstance(n, int) and n >= 1, f"{w}x{h} 的批次上限异常：{n}"


def test_cap_batch_by_pixels_never_exceeds_request(flow):
    """像素上限只能压、不能涨。"""
    r = flow._cap_batch_by_pixels(8, 4000, 6000)
    assert isinstance(r, tuple)
    assert 1 <= r[0] <= 8


def test_resolve_batch_size_respects_maximum(flow):
    n = flow._resolve_batch_size(99, "", None, maximum=4)
    assert isinstance(n, int) and 1 <= n <= 4


# ---------------------------------------------------------------- 模型名比对


def test_same_model_name_is_symmetric(flow):
    """对称性：a 与 b 相同 == b 与 a 相同（不许有方向性）。"""
    pairs = [("Krea2-Kroma", "krea2-kroma"), ("anima-base", "anima-base-v1.0")]
    for a, b in pairs:
        assert flow._same_model_name(a, b) == flow._same_model_name(b, a)


# ---------------------------------------------------------------- 种子与 token


def test_asks_same_seed_returns_bool(flow):
    assert isinstance(flow._asks_same_seed("用刚才那个种子再来一张"), bool)


def test_prompt_token_key_returns_str(flow):
    assert isinstance(flow._prompt_token_key("1girl"), str)


def test_fold_tag_sep_returns_str(flow):
    assert isinstance(flow._fold_tag_sep("1girl, solo, long hair"), str)