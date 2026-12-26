"""锁图表情识别（本地，不联网）。

两级方案：
1. FER+ 情绪分类（emotion-ferplus-8.onnx）：输出 neutral/happiness/surprise 等概率，
   对“笑/张嘴惊讶”这类粗表情比几何阈值稳；
2. 检测不到情绪模型时，退回 insightface 关键点嘴宽/张嘴指标。

由 comfy_flow 在出图前用 ComfyUI 自带 Python 以子进程调用：
    python expression_detect.py <图片路径> [insightface根目录] [fer模型路径]
输出单行 JSON：
    {"face": true, "expression": "smile", "scores": {...}, "mouth_open": ...}
expression 取值：smile / laugh / surprise / sad / angry / neutral / unknown。
识别失败不阻断出图（face=false 或 error）。
"""
import json
import sys

FER_LABELS = [
    "neutral", "happiness", "surprise", "sadness",
    "anger", "disgust", "fear", "contempt",
]


def _dist(a, b):
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def _read_bgr(path):
    import cv2
    import numpy as np
    try:
        data = np.fromfile(path, dtype=np.uint8)
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    except Exception:
        return None


def _detect_face(img, model_root):
    """返回 (kps, bbox, work)。大特写自动补边；失败返回 None。"""
    from insightface.model_zoo import get_model

    det_path = model_root + "/models/buffalo_l/det_10g.onnx"
    try:
        detector = get_model(det_path, providers=["CPUExecutionProvider"])
    except TypeError:
        detector = get_model(det_path)
    detector.prepare(ctx_id=-1, input_size=(640, 640))

    work = img
    bboxes = kpss = None
    for _ in range(3):
        bboxes, kpss = detector.detect(work, threshold=0.3)
        if kpss is not None and len(kpss) > 0:
            break
        ph, pw = work.shape[:2]
        import cv2
        work = cv2.copyMakeBorder(
            work, int(ph * 0.35), int(ph * 0.35), int(pw * 0.35), int(pw * 0.35),
            cv2.BORDER_REPLICATE,
        )
    if kpss is None or len(kpss) == 0:
        return None
    areas = (bboxes[:, 2] - bboxes[:, 0]) * (bboxes[:, 3] - bboxes[:, 1])
    i = int(__import__("numpy").argmax(areas))
    return kpss[i].astype("float32"), bboxes[i], work


def _fer_classify(work, bbox, fer_path):
    import cv2
    import numpy as np
    import onnxruntime as ort

    x1, y1, x2, y2 = [int(v) for v in bbox[:4]]
    bw, bh = x2 - x1, y2 - y1
    # 向外扩一点，避免裁掉下巴/额头；FER 输入是正方形灰度脸。
    x1 = max(0, x1 - int(0.08 * bw))
    y1 = max(0, y1 - int(0.12 * bh))
    x2 = min(work.shape[1], x2 + int(0.08 * bw))
    y2 = min(work.shape[0], y2 + int(0.08 * bh))
    face = work[y1:y2, x1:x2]
    if face.size == 0:
        return None
    gray = cv2.cvtColor(face, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, (64, 64), interpolation=cv2.INTER_AREA)
    blob = gray.astype("float32").reshape(1, 1, 64, 64)

    sess = ort.InferenceSession(fer_path, providers=["CPUExecutionProvider"])
    inp = sess.get_inputs()[0].name
    logits = sess.run(None, {inp: blob})[0].reshape(-1)
    # FER+ 官方后处理：softmax。
    logits = logits - logits.max()
    probs = np.exp(logits)
    probs = probs / probs.sum()
    return {FER_LABELS[i]: round(float(probs[i]), 3) for i in range(min(len(FER_LABELS), len(probs)))}


def _mouth_metrics(kps, work, model_root):
    """106 点嘴部指标（兜底用）。"""
    import cv2
    import numpy as np
    import onnxruntime as ort
    from insightface.utils.face_align import estimate_norm

    m112 = estimate_norm(kps, 112)
    if isinstance(m112, tuple):
        m112 = m112[0]
    m = m112.copy()
    m[:2, :] *= 192 / 112.0
    aligned = cv2.warpAffine(work, m, (192, 192), borderValue=0.0)

    lmk_path = model_root + "/models/buffalo_l/2d106det.onnx"
    sess = ort.InferenceSession(lmk_path, providers=["CPUExecutionProvider"])
    inp = sess.get_inputs()[0].name
    blob = cv2.dnn.blobFromImage(
        aligned, 1.0 / 128.0, (192, 192), (127.5, 127.5, 127.5), swapRB=True
    )
    pred = sess.run(None, {inp: blob})[0].reshape(-1, 2)
    pts_local = pred * 128.0 + 96.0
    m_inv = cv2.invertAffineTransform(m)
    pts = cv2.transform(pts_local.reshape(1, -1, 2), m_inv).reshape(-1, 2)

    # 52=左嘴角 61=右嘴角，53-60 为上下唇内/外缘。
    left, right = pts[52], pts[61]
    mw = _dist(left, right) or 1.0
    cy = (left[1] + right[1]) / 2.0
    cx = (left[0] + right[0]) / 2.0
    center = [q for i, q in enumerate(pts) if 53 <= i <= 60 and abs(q[0] - cx) < 0.4 * mw]
    if len(center) >= 2:
        ys = [q[1] for q in center]
        upper_y, lower_y = min(ys), max(ys)
    else:
        upper_y = lower_y = cy
    mouth_open = max(0.0, lower_y - upper_y) / mw
    curve = ((upper_y + lower_y) / 2.0 - cy) / mw

    iod = _dist(kps[0], kps[1]) or 1.0
    width_iod = _dist(kps[3], kps[4]) / iod
    return {
        "mouth_width_iod": round(float(width_iod), 3),
        "mouth_open": round(float(mouth_open), 3),
        "mouth_curve": round(float(curve), 3),
    }


def detect(path: str, model_root: str, fer_path: str | None = None) -> dict:
    img = _read_bgr(path)
    if img is None:
        return {"face": False, "error": "read_failed"}

    found = _detect_face(img, model_root)
    if found is None:
        return {"face": False}
    kps, bbox, work = found

    result = {"face": True}

    if fer_path:
        try:
            scores = _fer_classify(work, bbox, fer_path)
            if scores:
                result["scores"] = scores
                happy = scores.get("happiness", 0.0)
                surprise = scores.get("surprise", 0.0)
                neutral = scores.get("neutral", 0.0)
                if surprise >= 0.35 and surprise > happy:
                    result["expression"] = "surprise"
                elif happy >= 0.55:
                    result["expression"] = "laugh" if surprise > 0.25 else "smile"
                elif happy >= 0.35 and happy >= neutral * 0.8:
                    result["expression"] = "smile"
                elif neutral >= 0.5:
                    result["expression"] = "neutral"
                else:
                    top = max(scores, key=scores.get)
                    result["expression"] = top if top in ("sadness", "anger") else "unknown"
        except Exception as e:
            result["fer_error"] = type(e).__name__

    try:
        result.update(_mouth_metrics(kps, work, model_root))
    except Exception as e:
        result["lmk_error"] = type(e).__name__

    if "expression" not in result:
        # 几何兜底：张嘴明显优先；嘴角弧度阈值偏保守，避免无表情误判。
        mo = result.get("mouth_open", 0.0)
        curve = result.get("mouth_curve", 0.0)
        if mo > 0.55:
            result["expression"] = "laugh"
        elif curve > 0.22:
            result["expression"] = "smile"
        else:
            result["expression"] = "unknown"

    return result


if __name__ == "__main__":
    import os
    default_root = ""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import cmp_paths as _cp  # insightface 根目录走 config/paths.json
        default_root = _cp.path("insightface_root") or ""
    except Exception:
        default_root = ""
    root = sys.argv[2] if len(sys.argv) > 2 else default_root
    fer = sys.argv[3] if len(sys.argv) > 3 else None
    try:
        print(json.dumps(detect(sys.argv[1], root, fer), ensure_ascii=False))
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(json.dumps({"face": False, "error": type(e).__name__ + ": " + str(e)[:120]}, ensure_ascii=False))
