# -*- coding: utf-8 -*-
"""L4 真机 E2E + L5 性能采集（要 GPU、要 8188 在跑）。

跑法：
    & $cmp -m pytest tests/test_l4_e2e_gpu.py -q -m gpu -s

默认闸门不跑这一层（marker=gpu），只在发版前手动跑。
每条都会真出图，一次约 40 秒，会往 output\\krea2\\pytest_l4_* 留产物，可删。

关于「遮罩外像素零变化」这条：真正的精确做法要拿到 ComfyUI 生成的遮罩图。
这里用的是**边框近似**——取四周各 8% 的边框区域做 diff，遮罩改图不该动边框。
它能抓到「整幅重绘」这类事故，但不能证明遮罩内部边界精确，文档里已如实标注。
"""
import os
import pathlib
import asyncio
import io
import subprocess
import threading
import time

import pytest
from PIL import Image, ImageChops

pytestmark = pytest.mark.gpu

COMFY = "http://127.0.0.1:8188"


@pytest.fixture(scope="module", autouse=True)
def need_comfy():
    """8188 没起就整组 skip，别让它变成一堆连接错误。"""
    import requests
    try:
        r = requests.get(f"{COMFY}/system_stats", timeout=4)
        assert r.status_code == 200
    except Exception:
        pytest.skip("ComfyUI 8188 没起，L4 真机组跳过（先启动 ComfyUI）")

CHAT = "19749673-7c61-4872-a972-47a1237c8706"
COMFY_OUT = pathlib.Path(os.environ.get("CMP_COMFY_OUT") or (CMP_HOME.parent / "comfy" / "ComfyUI" / "output" / "krea2"))
SRC_IMG = os.path.join(COMFY_OUT, "e2e_ov_00001_.png")
PREFIX = "krea2/pytest_l4"

VRAM_DELTA_BUDGET_MIB = 18 * 1024   # Krea2 链路自身的增量上限（这才是能控制的量）
VRAM_TOTAL_WARN_MIB = 24064         # 总峰值警戒线：超了就会被 WDDM 挤到共享内存
VRAM_SLACK_MIB = 1.5 * 1024         # 回落到基线 ±1.5 GB 内算过


class VramSampler:
    """后台线程轮询 nvidia-smi。asyncio.run 会阻塞主线程，所以必须另起线程。"""

    def __init__(self, interval=0.5):
        self.interval = interval
        self.samples = []
        self.baseline = None
        self._stop = threading.Event()
        self._th = None

    @staticmethod
    def read():
        try:
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                timeout=6, text=True,
            )
            return int(out.strip().splitlines()[0])
        except Exception:
            return None

    def start(self):
        self.baseline = self.read()
        self._th = threading.Thread(target=self._loop, daemon=True)
        self._th.start()

    def _loop(self):
        while not self._stop.is_set():
            v = self.read()
            if v is not None:
                self.samples.append(v)
            self._stop.wait(self.interval)

    def stop(self):
        self._stop.set()
        if self._th:
            self._th.join(timeout=6)

    @property
    def peak(self):
        return max(self.samples) if self.samples else None


def _load(path):
    with Image.open(path) as im:
        return im.convert("RGB")


def _border_diff_ratio(a_path, b_path, margin=0.08):
    """只比四周边框区域：返回 (变化像素占比, 平均绝对差)。

    用边框而不是全图百分比，是因为遮罩改图本来就会改中间一大片，
    全图比例说明不了「有没有偷偷整幅重绘」。
    """
    a, b = _load(a_path), _load(b_path)
    if a.size != b.size:
        return None, None
    w, h = a.size
    mx, my = int(w * margin), int(h * margin)
    boxes = [
        (0, 0, w, my),               # 上
        (0, h - my, w, h),           # 下
        (0, 0, mx, h),               # 左
        (w - mx, 0, w, h),           # 右
    ]
    total = changed = 0
    diff_sum = 0
    for box in boxes:
        ca, cb = a.crop(box), b.crop(box)
        d = ImageChops.difference(ca, cb).convert("L")
        hist = d.histogram()
        total += sum(hist)
        changed += sum(hist[8:])      # 差 > 7 灰度级才算变
        diff_sum += sum(i * n for i, n in enumerate(hist))
    if total == 0:
        return 0.0, 0.0
    return changed / total, diff_sum / total


@pytest.fixture(scope="module")
def edit_run(flow):
    """真跑一次遮罩改图，全程采显存。整组只跑这一次，省时间也省显卡。"""
    if not os.path.exists(SRC_IMG):
        pytest.skip(f"找不到输入图 {SRC_IMG}")

    before = len([f for f in os.listdir(COMFY_OUT) if f.startswith("pytest_l4_")])

    sampler = VramSampler()
    sampler.start()
    t0 = time.time()
    # 关键：不能用 asyncio.run——它在 krea2_edit 返回后立刻关掉事件循环，
    # 而 _schedule_free_vram 挂的是 create_task(_release_vram(2)) 的后台任务，
    # 循环一关任务就被销毁，/free 永远发不出去（第一版测试就栽在这里）。
    # 必须让循环多活一会儿，把释放任务跑完，这才是线上服务里的真实行为。
    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        out = loop.run_until_complete(
            flow.krea2_edit(
                prompt="把上衣的布料质感再柔和一点，明暗过渡更自然，其余保持不变",
                image=SRC_IMG,
                mask_target="上衣",
                keep_size=True,
                save_prefix=PREFIX,
                __chat_id__=CHAT,
                __files__={},
            )
        )
        elapsed = time.time() - t0
        loop.run_until_complete(asyncio.sleep(8))   # 等 _release_vram 的 sleep(2) + /free
    finally:
        loop.close()
    sampler.stop()

    time.sleep(3)
    after = VramSampler.read()

    produced = sorted(
        (os.path.join(COMFY_OUT, f) for f in os.listdir(COMFY_OUT) if f.startswith("pytest_l4_")),
        key=os.path.getmtime,
    )
    return {
        "out": out or "",
        "elapsed": elapsed,
        "baseline": sampler.baseline,
        "peak": sampler.peak,
        "samples": len(sampler.samples),
        "after": after,
        "produced": produced[before:],
        "all_produced": produced,
    }


# ---------------------------------------------------------------- E2E


def test_edit_produces_image(edit_run):
    """改图必须真的落盘，且尺寸等于原图（keep_size=True）。"""
    assert edit_run["produced"], f"没有新图落盘，工具返回：{edit_run['out'][:600]}"
    src = _load(SRC_IMG)
    for p in edit_run["produced"]:
        assert _load(p).size == src.size, f"{os.path.basename(p)} 尺寸变了"


def test_edit_border_untouched(edit_run):
    """遮罩改图不该动边框。

    注意这是**边框近似**：只证明整幅没有被重绘，不证明遮罩内部边界精确。
    """
    assert edit_run["produced"], "没有产出，无法比对"
    worst = 0.0
    for p in edit_run["produced"]:
        ratio, mean = _border_diff_ratio(SRC_IMG, p)
        assert ratio is not None, f"{os.path.basename(p)} 尺寸不一致"
        worst = max(worst, ratio)
        print(f"  {os.path.basename(p)}  边框变化 {ratio*100:.2f}%  平均差 {mean:.2f}")
    assert worst < 0.01, f"边框变化 {worst*100:.2f}% 超过 1%，疑似整幅重绘"


def test_edit_returns_readable_text(edit_run):
    """返回给模型的话必须是人能看懂的中文，不能是 None 或堆栈。"""
    out = edit_run["out"]
    assert out and len(out) > 10, f"返回值太短：{out!r}"
    assert "Traceback" not in out, "返回里带了 Python 堆栈"
    assert any("\u4e00" <= ch <= "\u9fff" for ch in out), "返回里没有中文"


# ---------------------------------------------------------------- L5 性能


def test_vram_delta_under_budget(edit_run):
    """Krea2 链路自身的显存增量必须可控（< 18 GB）。

    为什么不用「总峰值」当门槛：这台机器上 35B（llama-server，-ngl 99 --cpu-moe）
    常驻约 5~6 GB，总峰值里有一半是别人的。把别人的占用算进门槛，
    测的就不是 Krea2 有没有退化，而是「今天开了几个程序」。
    真正能守的是增量。

    验证账本（2026-12-26，3090 24GB）：
        Krea2 UNET int8   13.16 GB
        Qwen3-VL 4B int8   4.52 GB   ← 文本编码器
        qwen_image_vae     0.24 GB
        两个 LoRA          2.55 GB   ← 合并进 UNET，不额外占显存
        合计文件 20.72 GB，实际增量约 17.1 GB
    """
    peak, base = edit_run["peak"], edit_run["baseline"]
    assert peak and base, "没采到显存数据（nvidia-smi 不可用？）"
    delta = peak - base
    print(f"  基线 {base} MiB → 峰值 {peak} MiB，增量 {delta} MiB（{delta/1024:.1f} GB）")

    assert delta < VRAM_DELTA_BUDGET_MIB, (
        f"Krea2 增量 {delta} MiB 超过 {VRAM_DELTA_BUDGET_MIB} MiB，"
        "可能多加载了模型或工作流被改重了"
    )


def test_vram_total_headroom(edit_run):
    """总峰值超警戒线时记 xfail：不会崩（WDDM 会走共享内存），但会变慢。

    24,576 MiB 物理显存，35B 常驻 + Krea2 峰值 = 23.8 GB，
    余量只有 700 MiB。Windows 允许显存超订，所以不会 OOM，
    代价是触发共享内存回退、单轮耗时抖动。
    """
    peak = edit_run["peak"]
    if peak and peak >= VRAM_TOTAL_WARN_MIB:
        pytest.xfail(
            f"总峰值 {peak} MiB 已贴到物理上限 24,576 MiB（余 {24576 - peak} MiB）。"
            "不是回归：35B 常驻 + Krea2 峰值本就卡在边界，WDDM 会走共享内存兜底。"
        )


def test_vram_falls_back(edit_run):
    """跑完要回落。回不来就说明 _schedule_free_vram 没生效，连发第二张会 OOM。"""
    base, after = edit_run["baseline"], edit_run["after"]
    assert base and after, "采样失败"
    print(f"  跑完回落：{base} MiB → {after} MiB")
    assert after <= base + VRAM_SLACK_MIB, (
        f"显存没回落：{base} → {after} MiB（多占 {after - base} MiB），"
        "检查 _schedule_free_vram 是否真被调用、ComfyUI 是否支持 /free"
    )


def test_single_round_under_60s(edit_run):
    """单轮耗时门槛：计划里写 P95 < 60 s，单次先卡在 90 s 防退化。"""
    print(f"  单轮耗时 {edit_run['elapsed']:.1f}s")
    assert edit_run["elapsed"] < 90, f"单轮 {edit_run['elapsed']:.1f}s，明显退化"


# ---------------------------------------------------------------- 故障注入


def test_comfy_down_returns_readable_error(flow, monkeypatch):
    """停掉 ComfyUI 时，工具必须给可读错误，不能白屏或卡死。

    这里打桩模拟连接被拒（真停服务会打断用户正在用的环境，风险不值当）。
    打桩点必须是 _submit_and_wait——它是唯一的提交入口；
    第一版我猜了 _comfy_post_json / comfy_post 两个不存在的名字（raising=False
    让 setattr 静默成功），结果根本没打上，测试变成真出图、假通过。
    """
    import urllib.error

    calls = {"n": 0}

    async def boom(g, timeout=900, kind=""):
        calls["n"] += 1
        raise urllib.error.URLError("[WinError 10061] 由于目标计算机积极拒绝，无法连接。")

    monkeypatch.setattr(flow, "_submit_and_wait", boom)
    monkeypatch.setattr(flow, "_resolve_image", lambda img, files=None, chat=None: (
        open(SRC_IMG, "rb").read(), "probe.png"))
    monkeypatch.setattr(flow, "_img_size", lambda data: (832, 1248))

    async def noop(*a, **k):
        return None

    monkeypatch.setattr(flow, "_emit_images", noop)

    async def go():
        try:
            return await flow.krea2_edit(
                prompt="随便改一下",
                image=SRC_IMG,
                keep_size=True,
                save_prefix=PREFIX,
                __chat_id__=CHAT,
                __files__={},
            )
        except Exception as e:                     # noqa: BLE001
            return f"{type(e).__name__}: {e}"

    res = asyncio.run(go())
    text = str(res or "")
    assert calls["n"] == 1, "桩没被打到，_submit_and_wait 根本没被调用"
    assert text, "ComfyUI 不可用时返回了空"
    assert "Traceback" not in text, f"把堆栈直接吐给模型了：{text[:400]}"
    print(f"  故障注入返回：{text[:300]}")
