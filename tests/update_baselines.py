# -*- coding: utf-8 -*-
"""生成/更新 tests/baselines.json（关键资产 sha256 基线）。

用法（改完关键文件、复核过 diff 之后）：
    & "python.exe" tests/update_baselines.py

为什么要有这个：变异测试里我改了 krea2_edit.api.json 又还原，事后只能靠"备份是变异前的"
来自我安慰，没有哈希可对。基线把这件事变成可验证的：任何关键文件变了，
test_l0_baselines 立刻红，并打印出哪个文件变了，逼人显式确认后再更新基线。
"""
import hashlib
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).parent
ROOT = HERE.parent
OUT = HERE / "baselines.json"

# 纳入基线的范围：改了会影响实际行为的文件
TARGETS = []
TARGETS += sorted(p for p in (ROOT / "workflows").glob("*.json"))
TARGETS += sorted((ROOT / "gallery" / "assets").glob("*.js"))
TARGETS += sorted((ROOT / "gallery" / "assets").glob("*.css"))
TARGETS += [
    ROOT / "tools" / "comfy_flow.py",
    ROOT / "functions" / "comfy_context_trim.py",
    ROOT / "配置双身份.py",
    ROOT / "gallery" / "server.py",
    ROOT / "comfy_client.py",
]


def sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    data = {}
    for p in TARGETS:
        if not p.exists():
            print(f"跳过（不存在）：{p}")
            continue
        data[p.relative_to(ROOT).as_posix()] = {
            "sha256": sha256(p),
            "bytes": p.stat().st_size,
        }
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已写入 {OUT}，共 {len(data)} 个文件")
    for k, v in data.items():
        print(f"  {v['sha256'][:12]}  {v['bytes']:>9,}  {k}")
    return 0


if __name__ == "__main__":
    sys.exit(main())