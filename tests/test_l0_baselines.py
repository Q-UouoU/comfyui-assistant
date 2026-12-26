# -*- coding: utf-8 -*-
"""L0 基线锁：关键文件的 sha256 必须与 baselines.json 一致。

这不是"禁止改动"，是"改动必须被看见"：
任何 workflows/*.json、前端 js/css、comfy_flow.py、配置双身份.py、gallery/server.py 改了，
这里就会红，并列出具体文件。复核 diff 确认是有意的改动后，跑
    python tests\\update_baselines.py
把基线推进到新版本。
"""
import hashlib
import json

import pytest

from _paths import CMP_HOME

BASELINES = CMP_HOME / "tests" / "baselines.json"


def sha256(path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture(scope="module")
def baselines() -> dict:
    assert BASELINES.exists(), (
        f"找不到 {BASELINES}。先跑一次 tests\\update_baselines.py 生成基线。"
    )
    return json.loads(BASELINES.read_text(encoding="utf-8"))


def test_baseline_covers_core_files(baselines):
    """基线里必须包含那几个"改了就会出事"的文件，防止有人缩范围绕过。"""
    must = [
        "tools/comfy_flow.py",
        "functions/comfy_context_trim.py",
        "配置双身份.py",
        "gallery/server.py",
        "workflows/krea2_edit.api.json",
        "gallery/assets/gallery.js",
        "gallery/assets/gallery.css",
    ]
    missing = [m for m in must if m not in baselines]
    assert not missing, f"基线漏了关键文件：{missing}"


def test_no_key_file_changed(baselines):
    """逐个核对哈希。红了就说明有实质改动，复核后再更新基线。"""
    changed, missing = [], []
    for rel, meta in baselines.items():
        p = CMP_HOME / rel
        if not p.exists():
            missing.append(rel)
            continue
        if sha256(p) != meta["sha256"]:
            changed.append(f"{rel}（{meta['bytes']:,} → {p.stat().st_size:,} 字节）")

    assert not missing, f"基线里的文件不见了：{missing}"
    assert not changed, (
        "以下关键文件内容变了，如果是有意改动，复核后跑 tests\\update_baselines.py：\n  "
        + "\n  ".join(changed)
    )