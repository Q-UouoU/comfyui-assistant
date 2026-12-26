# -*- coding: utf-8 -*-
"""SAM 贴边分割（用 ComfyUI 的 Python 运行，它装了 segment_anything）。

输入：原图 + 用户粗涂/框选的遮罩（RGBA，alpha=0 表示框住的大致目标）。
输出：贴着物体轮廓的 RGBA 遮罩（约定不变：alpha=0 = 要重绘）。

用法：
  python sam_segment.py --image 原图.png --mask 粗遮罩.png --out 结果.png
输出最后一行 JSON：{"ok": true, "ratio": .., "bbox": [x0,y0,x1,y1]}
"""
import argparse
import json
import os
import sys

import numpy as np
from PIL import Image

def _default_ckpt() -> str:
    """SAM 权重路径 = <comfyui_root>/models/sam/sam_vit_b.pth（config/paths.json 推导）。"""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        tools_dir = os.path.join(os.path.dirname(here), "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import cmp_paths as _cp
        root = _cp.path("comfyui_root")
        if root:
            return os.path.join(root, "models", "sam", "sam_vit_b.pth")
    except Exception:
        pass
    return ""


DEFAULT_CKPT = _default_ckpt()


def _components(hole: np.ndarray):
    import cv2

    n, lab, stats, _ = cv2.connectedComponentsWithStats(hole.astype("uint8"), 8)
    boxes = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if area < 400:  # 忽略误触的小点
            continue
        boxes.append((x, y, x + w, y + h, area))
    # 最多取面积最大的 5 块，避免乱涂一堆时爆显存
    boxes.sort(key=lambda b: -b[4])
    return boxes[:5]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--mask", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--ckpt", default=os.environ.get("SAM_CKPT", DEFAULT_CKPT))
    ap.add_argument("--expand", type=float, default=0.06, help="框向外扩比例")
    args = ap.parse_args()

    import cv2
    import torch
    from segment_anything import SamPredictor, sam_model_registry

    img = np.array(Image.open(args.image).convert("RGB"))
    h, w = img.shape[:2]

    mask_im = Image.open(args.mask)
    if mask_im.size != (w, h):
        mask_im = mask_im.resize((w, h), Image.NEAREST)
    alpha = np.array(mask_im.convert("RGBA"))[:, :, 3]
    hole = alpha < 128

    boxes = _components(hole)
    if not boxes:
        print(json.dumps({"ok": False, "error": "遮罩里没有可分割的区域"}))
        sys.exit(2)

    if not os.path.exists(args.ckpt):
        print(json.dumps({"ok": False, "error": f"找不到 SAM 模型: {args.ckpt}"}))
        sys.exit(3)

    sam = sam_model_registry["vit_b"](checkpoint=args.ckpt)
    sam.to("cuda" if torch.cuda.is_available() else "cpu")
    predictor = SamPredictor(sam)
    predictor.set_image(img)

    final = np.zeros((h, w), dtype=np.uint8)
    for x0, y0, x1, y1, _area in boxes:
        bw, bh = x1 - x0, y1 - y0
        dx, dy = int(bw * args.expand), int(bh * args.expand)
        bx = np.array(
            [
                max(0, x0 - dx),
                max(0, y0 - dy),
                min(w - 1, x1 + dx),
                min(h - 1, y1 + dy),
            ],
            dtype=np.float32,
        )
        masks, scores, _ = predictor.predict(
            point_coords=None,
            point_labels=None,
            box=bx[None, :],
            multimask_output=True,
        )
        best = int(np.argmax(scores))
        final[masks[best]] = 255

    # 形态学补洞、去毛刺
    kernel = np.ones((5, 5), np.uint8)
    final = cv2.morphologyEx(final, cv2.MORPH_CLOSE, kernel, iterations=2)
    final = cv2.morphologyEx(final, cv2.MORPH_OPEN, kernel, iterations=1)

    ys, xs = np.where(final > 0)
    if len(xs) == 0:
        print(json.dumps({"ok": False, "error": "SAM 没分出物体"}))
        sys.exit(4)

    rgba = np.empty((h, w, 4), dtype=np.uint8)
    rgba[:, :, :3] = 255
    rgba[:, :, 3] = np.where(final > 0, 0, 255).astype(np.uint8)
    Image.fromarray(rgba, "RGBA").save(args.out)

    result = {
        "ok": True,
        "out": args.out,
        "ratio": float((final > 0).mean()),
        "bbox": [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())],
    }
    print("SAM_RESULT " + json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
