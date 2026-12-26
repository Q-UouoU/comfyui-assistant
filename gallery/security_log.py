# -*- coding: utf-8 -*-
"""  安全事件日志。

当模型工具或 Civitai 导入器尝试读取白名单外的本地文件 / 从非 civitai.com、
civitai.red 域名下载时，拦截方往 data/security_events.jsonl 追加一行记录；
Open WebUI 页面里注入的 security-guard.js 轮询 /api/security/events，看到新事件就弹出拒绝提示。

只做追加写 + 超长自动保留最后 100 行，任何异常都吞掉，绝不影响主流程。
"""
from __future__ import annotations

import json
import os
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
EVENTS_PATH = os.path.join(DATA_DIR, "security_events.jsonl")
MAX_BYTES = 256 * 1024
KEEP_LINES = 100


def log_event(kind: str, target: str, message: str, source: str = "model_tool") -> dict:
    """写一条拦截事件，返回记录（写失败也返回记录，不抛异常）。"""
    rec = {
        "id": uuid.uuid4().hex[:12],
        "ts": int(time.time() * 1000),
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "kind": str(kind or "")[:40],
        "target": str(target or "")[:300],
        "message": str(message or "")[:600],
        "source": str(source or "")[:40],
    }
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        if os.path.exists(EVENTS_PATH) and os.path.getsize(EVENTS_PATH) > MAX_BYTES:
            try:
                with open(EVENTS_PATH, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.read().splitlines()[-KEEP_LINES:]
                with open(EVENTS_PATH, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines) + ("\n" if lines else ""))
            except Exception:
                pass
        with open(EVENTS_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return rec


def read_events_since(since_ms: int = 0, limit: int = 20) -> list:
    """读取 ts > since_ms 的事件，按时间正序返回最后 limit 条。"""
    try:
        if not os.path.exists(EVENTS_PATH):
            return []
        with open(EVENTS_PATH, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()[-400:]
    except Exception:
        return []
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if not isinstance(rec, dict):
            continue
        try:
            ts = int(rec.get("ts") or 0)
        except Exception:
            ts = 0
        if ts > int(since_ms or 0):
            out.append(rec)
    out.sort(key=lambda r: int(r.get("ts") or 0))
    return out[-max(1, int(limit or 20)):]