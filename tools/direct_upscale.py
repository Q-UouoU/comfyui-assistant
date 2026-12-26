"""
面板「系统直连」的执行器：不经过本地大模型，直接拼工作流提交 ComfyUI。

用法（由 gallery/server.py 起子进程调用）：
    python direct_upscale.py '{"path":"D:\\...\\a.png","family":"anima","scale":2,"prefix":"edit/direct"}'

stdout 最后一行是 JSON：{"ok":true,"path":...,"name":...,"seconds":...,"mode":...}
失败 {"ok":false,"error":...}。

家族分工：
    anima  —— 原图 lanczos 放大到目标尺寸 + Anima 分块细化（UltimateSDUpscaleNoUpscale，
              denoise 0.08、1024 一块、半块补缝），不经像素超分，保笔触。
    krea2  —— Krea2 的 SeedVR2 7B 2× 单跑一遍（不和 Kroma 叠着驻留，省显存）。
"""

import asyncio
import json
import os
import random
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("CMP_HOME", os.path.dirname(HERE))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import comfy_flow as cf  # noqa: E402


def _seed_for(path: str) -> int:
    try:
        seed, _old = cf._seed_of_image(path)
        if seed:
            return int(seed)
    except Exception:
        pass
    return random.randint(1, 2**31 - 1)


async def _run(args: dict) -> dict:
    path = str(args.get("path") or "")
    family = str(args.get("family") or "anima").lower()
    if family not in ("anima", "krea2"):
        return {"ok": False, "error": f"不认识的家族：{family}"}
    if not path or not os.path.isfile(path):
        return {"ok": False, "error": f"源图不存在：{path}"}
    prefix = str(args.get("prefix") or "edit/direct")
    with open(path, "rb") as f:
        data = f.read()
    name = os.path.basename(path)
    seed = _seed_for(path)

    if family == "krea2":
        res = await cf._krea2_upscale_pass(data, name, seed, prefix)
        mode = "SeedVR2 7B 2×（Krea2 链）"
    else:
        try:
            scale = float(args.get("scale") or 2.0)
        except (TypeError, ValueError):
            scale = 2.0
        scale = max(1.1, min(4.0, scale))
        assets = cf._load_assets()
        stack = cf._resolve_dit_stack(assets, "anima")
        w0, h0 = cf._img_size(data)
        up_name = cf._comfy_upload(data, name)
        tw = cf._snap_size(int(w0 * scale), 16)
        th = cf._snap_size(int(h0 * scale), 16)
        wf = cf._build_dit_esrgan_refine(
            stack=stack,
            prompt="",
            negative=cf.DEFAULT_NEG,
            loras=[],
            image_name=up_name,
            up_model="",
            target_w=tw,
            target_h=th,
            steps=int(stack.get("steps") or 20),
            cfg=float(stack.get("cfg") or 4.0),
            sampler=stack.get("sampler") or "euler",
            scheduler=stack.get("scheduler") or "simple",
            seed=seed,
            denoise=0.08,
            prefix=prefix,
            blend=1.0,
            sharpen=0.0,
            tiled=True,
            skip_pixel_upscale=True,
        )
        res = await cf._submit_and_wait(wf, timeout=1800, kind="direct_upscale")
        mode = f"lanczos 放大 {w0}×{h0} → {tw}×{th} + Anima 分块细化 0.08"

    if not isinstance(res, dict) or res.get("error"):
        return {"ok": False, "error": (res or {}).get("error") or "未知错误"}
    img = (res.get("images") or [{}])[0]
    return {
        "ok": True,
        "path": img.get("path") or "",
        "name": img.get("name") or "",
        "seconds": res.get("seconds"),
        "mode": mode,
        "src": name,
        "seed": seed,
    }


def main() -> int:
    t0 = time.time()
    try:
        args = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
    except Exception as e:
        print(json.dumps({"ok": False, "error": f"参数不是 JSON：{e}"}, ensure_ascii=False))
        return 2
    try:
        out = asyncio.run(_run(args))
    except Exception as e:
        out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    out.setdefault("wall", round(time.time() - t0, 1))
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())