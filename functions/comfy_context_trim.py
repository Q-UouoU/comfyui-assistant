"""
title: ComfyUI 上下文精简
author: local
version: 0.9
description: 精简历史图片，折叠历史轮次的提示词复述，并剔除已停止、未完成或上下文溢出的旧轮次，避免模型补跑残留工具调用；同时记录每次请求的真实上下文 token 用量供输入栏药丸显示；给最新用户消息里的中文角色名/作品名补上标准 Danbooru tag。webui.db / tagdict / out 路径改走 config/paths.json，不再写死盘符。
"""

import json
import os
import re
import sqlite3
import sys
from pathlib import Path

from pydantic import BaseModel


_DATA_IMAGE_MARKDOWN = re.compile(r"!\[[^\]]*\]\(\s*data:image/[^)]+\)", re.IGNORECASE)
_DATA_IMAGE_URL = re.compile(r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+", re.IGNORECASE)
_FILE_URL = re.compile(r"(?:https?://[^/\s)]+)?/api/v1/files/[0-9a-fA-F-]{36}(?:/[^\s)]*)?")
# “本次提示词（中文）：…… ”整段，直到空行或文本结束。  兼容 **粗体** 包裹。
_PROMPT_SECTION = re.compile(
    r"(\*{0,2}本次提示词（中文）\*{0,2}[：:][ \t]*)([\s\S]*?)(?=\n[ \t]*\n|\Z)"
)
_PROMPT_FOLD_MARK = "……（历史提示词已折叠；要改词请基于上一版或直接说清改哪一项）"
# keep_chars=0 时整段换成这句指针——提示词全文在图片浮层和图片元数据里，
# 模型要改词时调 recall_last 现读，不必让每个历史轮次都背一份。
_PROMPT_POINTER = "见该图上的「提示词」浮层；要改词请先调 recall_last 取原文。"
# recall_last 回放的正向词原文也不堆进历史。
_PROMPT_BLOCK = re.compile(r"(【正向词原文】[ \t]*\n+)([\s\S]*?)(?=\n[ \t]*\n|\Z)")
# 图库详情里「把这些参数写进输入框」会把整段正向/负面词塞进一条 user 消息，
# 进历史后永久常驻。保留最近一轮，更早的只留头部的模型与采样参数。
_PARAMS_BLOCK = re.compile(r"(【这张图的生成参数】[^\n]*\n)([\s\S]*)")
_PARAMS_FIELDS = (
    "提示词",
    "负面词",
    "我的要求",
    "路径：",
    "底模：",
    "LoRA：",
    "种子：",
    "尺寸：",
    "二次采样放大：",
)


def _fold_params_block(text: str) -> str:
    """图库「把这些参数写进输入框」带进来的长提示词，只在最新一轮保留正文。

    短的模型/采样参数（底模、LoRA、种子、步数、尺寸）留下，因为改图时还要用；
    提示词与负面词正文换成指针，需要时调 recall_last / image_info 现读。
    """
    if not isinstance(text, str) or "【这张图的生成参数】" not in text:
        return text
    lines = text.split("\n")
    out = []
    in_block = False
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith("【这张图的生成参数】"):
            in_block = True
            out.append(line)
            index += 1
            continue
        if in_block and (line.startswith("提示词") or line.startswith("负面词")):
            label = "提示词" if line.startswith("提示词") else "负面词"
            cursor = index + 1
            while cursor < len(lines):
                nxt = lines[cursor]
                if (not nxt.strip()) or nxt.lstrip().startswith(_PARAMS_FIELDS) or nxt.startswith("【"):
                    break
                cursor += 1
            out.append("%s：（已折叠，要原文请调 recall_last 或 image_info）" % label)
            index = cursor
            continue
        out.append(line)
        index += 1
    return "\n".join(out)

# ----------------------------------------------------------------   路径总闸
# 本过滤器在 Open WebUI 里从数据库载入（__file__ 是临时文件），所以项目根靠启动器 serve.py
# 设的 CMP_HOME 环境变量；外部目录（webui.db / tagdict / out）全从 <项目根>/config/paths.json 取。
def _load_cmp_paths():
    import importlib.util

    cands = []
    home = (os.environ.get("CMP_HOME") or "").strip().strip('"')
    if home:
        cands.append(os.path.join(home, "tools", "cmp_paths.py"))
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        cands.append(os.path.join(here, "cmp_paths.py"))
        cands.append(os.path.join(os.path.dirname(here), "tools", "cmp_paths.py"))
    except Exception:
        pass
    for p in cands:
        if p and os.path.isfile(p):
            try:
                spec = importlib.util.spec_from_file_location("cmp_paths", p)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
            except Exception:
                continue
    return None


_CMP_PATHS = _load_cmp_paths()


def _cp_path(key, default=""):
    if _CMP_PATHS is not None:
        try:
            v = _CMP_PATHS.path(key)
            if v:
                return v
        except Exception:
            pass
    return default


def _cp_proj(*parts):
    """项目内文件：CMP_HOME → 项目根；都没有时退回相对当前目录（降级模式）。"""
    root = ""
    if _CMP_PATHS is not None:
        try:
            root = str(_CMP_PATHS.project_root())
        except Exception:
            root = ""
    if not root:
        home = (os.environ.get("CMP_HOME") or "").strip().strip('"')
        root = home if (home and os.path.isdir(home)) else ""
    return os.path.join(root, *parts) if root else os.path.join(*parts)


DEFAULT_WEBUI_DB = _cp_path("webui_db")
NON_TERMINAL_STATUSES = {"incomplete", "in_progress", "pending", "started", "streaming"}
COMFY_MODEL_ID = "comfyui-assistant"
COMFY_TOOL_ID = "comfy_flow"
FILTER_ID = "comfy_context_trim"
# 中文角色名/作品名补 Danbooru tag（模块与 comfy_flow 共用同一个 sys.modules 槽位）
TAGDICT_PATH = _cp_path("tagdict_path") or _cp_proj("tools", "tagdict.py")


def _tagdict_module():
    mod = sys.modules.get("comfy_tagdict")
    if mod is not None:
        return mod
    import importlib.util

    if not TAGDICT_PATH or not os.path.exists(TAGDICT_PATH):
        return None
    spec = importlib.util.spec_from_file_location("comfy_tagdict", TAGDICT_PATH)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["comfy_tagdict"] = mod
    spec.loader.exec_module(mod)
    return mod


class Filter:
    class Valves(BaseModel):
        enabled: bool = True
        keep_latest_user_image_url: bool = True
        drop_interrupted_turns: bool = True
        # 历史轮次里“本次提示词（中文）……”整段复述占了上下文近一半字符，
        # 只保留最近几轮完整（改词要靠上一版），更早的折叠成前几十字。
        # 有 recall_last 之后，kept 之外整段换成指针；keep_chars=0 表示不留正文。
        fold_prompt_history: bool = True
        fold_prompt_keep_turns: int = 1
        fold_prompt_keep_chars: int = 0
        # 排查上下文爆点时打开：每次请求往 out/ctx_debug.log 记一行构成明细。
        debug_ctx_log: bool = False

    def __init__(self):
        self.valves = self.Valves()

    # ---------- 文本/图片精简 ----------

    def _norm_text(self, value) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            value = str(value)
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                value = parsed.get("content") or parsed.get("text") or value
            elif isinstance(parsed, list):
                parts = []
                for item in parsed:
                    if isinstance(item, dict):
                        parts.append(str(item.get("text") or item.get("content") or ""))
                    else:
                        parts.append(str(item))
                value = "\n".join(parts)
            elif isinstance(parsed, str):
                value = parsed
        except Exception:
            pass
        return re.sub(r"\s+", " ", str(value)).strip()

    def _message_text(self, message: dict) -> str:
        content = message.get("content")
        if isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict):
                    if part.get("type") in {"text", "input_text", "output_text"}:
                        parts.append(str(part.get("text") or ""))
                    elif "text" in part and not any(
                        key in part for key in ("image_url", "image", "input_image")
                    ):
                        parts.append(str(part.get("text") or ""))
                elif isinstance(part, str):
                    parts.append(part)
            return re.sub(r"\s+", " ", "\n".join(parts)).strip()
        return self._norm_text(content)

    def _url_marker(self, url: str, *, latest_user: bool) -> str:
        url = str(url or "").strip()
        if url.startswith("data:image/"):
            if latest_user and self.valves.keep_latest_user_image_url:
                return (
                    "[本轮用户上传的图片数据未送入文本模型；"
                    "绘图工具可通过 __files__/last_chat 读取该附件。]"
                )
            return "[历史图片数据已省略；如需修改，请从右侧图库选择“指定该图编辑”或“圈出局部改”。]"

        file_match = _FILE_URL.search(url)
        if file_match:
            shown = file_match.group(0)
            if len(shown) > 500:
                shown = shown[:500]
            prefix = "本轮图片" if latest_user else "历史图片"
            return f"[{prefix}文件地址：{shown}；绘图工具可直接读取，不需要视觉识别。]"

        if len(url) > 500:
            url = url[:500] + "…"
        prefix = "本轮图片" if latest_user else "历史图片"
        return f"[{prefix}地址：{url}；绘图工具可直接读取。]"

    def _strip_part(self, part, *, latest_user: bool):
        if isinstance(part, list):
            return [self._strip_part(item, latest_user=latest_user) for item in part]

        if not isinstance(part, dict):
            if isinstance(part, str):
                return self._strip_string(part, latest_user=latest_user)
            return part

        part_type = str(part.get("type") or "")
        if part_type in {"image_url", "input_image", "image"} or "image_url" in part:
            image_url = part.get("image_url")
            if isinstance(image_url, dict):
                url = image_url.get("url") or image_url.get("detail") or ""
            elif isinstance(image_url, str):
                url = image_url
            else:
                image_value = part.get("image")
                if isinstance(image_value, dict):
                    url = image_value.get("url") or image_value.get("data") or ""
                else:
                    url = str(image_value or "")
            return {
                "type": "text",
                "text": self._url_marker(url, latest_user=latest_user),
            }

        # 工具输出/自定义消息里可能嵌套 output、content、messages。
        return {
            key: self._strip_part(value, latest_user=latest_user)
            for key, value in part.items()
            if key not in {"image", "image_base64", "base64"}
        }

    def _strip_string(self, text: str, *, latest_user: bool) -> str:
        if not isinstance(text, str) or "data:image/" not in text:
            return text

        text = _DATA_IMAGE_MARKDOWN.sub(
            "[内联图片已省略；绘图工具按文件路径读取。]",
            text,
        )
        text = _DATA_IMAGE_URL.sub(
            "[内联图片数据已省略；绘图工具按文件路径读取。]",
            text,
        )
        return text

    # ----------   历史提示词折叠 ----------

    def _fold_prompt_section(self, text: str) -> str:
        """把“本次提示词（中文）：”整段折叠：keep_chars=0 时换成指针，否则留前 N 字。"""
        if not isinstance(text, str):
            return text
        if (
            "本次提示词" not in text
            and "【正向词原文】" not in text
            and "【这张图的生成参数】" not in text
        ):
            return text
        try:
            keep = max(0, int(self.valves.fold_prompt_keep_chars))
        except Exception:
            keep = 0

        def _repl(match):
            head = match.group(1) or "本次提示词（中文）："
            body = (match.group(2) or "").strip()
            if keep <= 0:
                return head + _PROMPT_POINTER
            if len(body) <= keep:
                return match.group(0)
            return head + body[:keep] + _PROMPT_FOLD_MARK

        try:
            text = _PROMPT_SECTION.sub(_repl, text)
        except Exception:
            pass
        try:
            text = _PROMPT_BLOCK.sub(
                lambda m: (m.group(1) or "") + "（已折叠，需要时再调 recall_last）", text
            )
        except Exception:
            pass
        try:
            text = _fold_params_block(text)
        except Exception:
            pass
        return text

    def _fold_message_prompt(self, message: dict) -> None:
        content = message.get("content")
        if isinstance(content, str):
            message["content"] = self._fold_prompt_section(content)
            return
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    part["text"] = self._fold_prompt_section(part["text"])

    def _log_ctx(self, messages, body) -> None:
        """诊断：记一行本次请求里每条消息的字符数与工具定义大小，便于定位上下文构成。"""
        import time

        total = 0
        parts = []
        for item in messages:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "?")
            content = item.get("content")
            if isinstance(content, list):
                n = sum(
                    len(str(p.get("text") or "")) if isinstance(p, dict) else len(str(p))
                    for p in content
                )
            else:
                n = len(str(content or ""))
            total += n
            parts.append("%s=%d" % (role, n))
        tools = body.get("tools") or []
        try:
            tchars = len(json.dumps(tools, ensure_ascii=False)) if tools else 0
        except Exception:
            tchars = 0
        keys = []
        for key, value in body.items():
            if key in ("messages", "tools"):
                continue
            try:
                n = len(json.dumps(value, ensure_ascii=False))
            except Exception:
                n = len(str(value))
            if n:
                keys.append("%s:%d" % (key, n))
        line = "%s model=%s m=%d chars=%d tools=%d tchars=%d keys=[%s] | %s\n" % (
            time.strftime("%H:%M:%S"),
            str(body.get("model") or "-")[:28],
            len(messages),
            total,
            len(tools),
            tchars,
            " ".join(keys),
            " ".join(parts),
        )
        path = Path(
            os.environ.get("COMFY_CTX_LOG")
            or _cp_path("ctx_debug_log")
            or _cp_proj("out", "ctx_debug.log")
        )
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)

    # ---------- 上下文用量（） ----------
    # Open WebUI 的 chat_message.usage 恒为空，页面看不出这轮对话离上下文上限还有多远。
    # 在请求真正发给 llama-server 之前，按最终 messages + tools 调一次 /tokenize 拿真实 token 数，
    # 写到 out/ctx_usage.json；画廊(3030) 的 /api/ctx_usage 读它，输入栏药丸显示「上下文 xx%」。

    CTX_USAGE_PATH = _cp_path("ctx_usage_path") or _cp_proj("out", "ctx_usage.json")
    LLAMA_URL = "http://127.0.0.1:8080"
    _ctx_limit_cache = {"at": 0.0, "value": 0}
    _ctx_extras_cache = {}

    def _ctx_limit(self) -> int:
        import time as _t
        import urllib.request

        cache = Filter._ctx_limit_cache
        now = _t.time()
        if cache["value"] and now - cache["at"] < 120:
            return int(cache["value"])
        value = 0
        try:
            with urllib.request.urlopen(self.LLAMA_URL + "/props", timeout=2) as r:
                props = json.loads(r.read().decode("utf-8", "ignore"))
            value = int((props.get("default_generation_settings") or {}).get("n_ctx") or props.get("n_ctx") or 0)
        except Exception:
            value = 0
        if value <= 0:
            try:
                with urllib.request.urlopen(self.LLAMA_URL + "/slots", timeout=2) as r:
                    slots = json.loads(r.read().decode("utf-8", "ignore"))
                value = int((slots[0] if slots else {}).get("n_ctx") or 0)
            except Exception:
                value = 0
        if value > 0:
            cache["value"] = value
            cache["at"] = now
        return int(cache["value"] or 32768)

    def _model_ctx_extras(self, model_id: str):
        """取模型自己的系统提示词和挂载的工具定义（Open WebUI 在过滤器之后才把它们塞进请求）。

        验证：inlet 里 body 既没有 system 消息也没有 tools（native 函数调用时 OWUI 是后补的），
        所以要和模型行/工具行拼起来才能得到跟 llama-server 实际吃进去一致的 prompt。
        返回 (system_text, tools_openai_list)。
        """
        import time as _t

        cache = Filter._ctx_extras_cache
        mid = str(model_id or COMFY_MODEL_ID or "comfyui-assistant")
        now = _t.time()
        hit = cache.get(mid)
        if hit and now - hit["at"] < 60:
            return hit["system"], hit["tools"]
        system_text, tools = "", []
        try:
            con = sqlite3.connect(str(self._db_path()), timeout=3)
            try:
                row = con.execute("select params, meta from model where id=?", (mid,)).fetchone()
                if row:
                    try:
                        params = json.loads(row[0] or "{}")
                    except Exception:
                        params = {}
                    system_text = str(params.get("system") or "")
                    try:
                        meta = json.loads(row[1] or "{}")
                    except Exception:
                        meta = {}
                    tool_ids = meta.get("toolIds") or []
                    for tid in tool_ids:
                        trow = con.execute("select specs from tool where id=?", (str(tid),)).fetchone()
                        if not trow or not trow[0]:
                            continue
                        try:
                            specs = json.loads(trow[0]) if isinstance(trow[0], str) else trow[0]
                        except Exception:
                            specs = None
                        if isinstance(specs, list):
                            for spec in specs:
                                if isinstance(spec, dict) and spec.get("name"):
                                    tools.append({"type": "function", "function": spec})
            finally:
                con.close()
        except Exception:
            pass
        cache[mid] = {"at": now, "system": system_text, "tools": tools}
        return system_text, tools

    def _record_ctx_usage(self, messages, body, chat_id) -> None:
        import time as _t
        import urllib.request

        # 拼出跟真正发给 llama-server 一致的输入：模型系统提示词 + 历史消息 + 工具定义。
        eff_messages = list(messages)
        has_system = any(isinstance(m, dict) and m.get("role") == "system" for m in eff_messages)
        tools = list(body.get("tools") or [])
        if not has_system or not tools:
            sys_text, db_tools = self._model_ctx_extras(body.get("model"))
            if not has_system and sys_text:
                eff_messages = [{"role": "system", "content": sys_text}] + eff_messages
            if not tools and db_tools:
                tools = db_tools

        try:
            payload = json.dumps(
                {"messages": eff_messages, "tools": tools},
                ensure_ascii=False,
                default=str,
            )
        except Exception:
            payload = json.dumps(eff_messages, ensure_ascii=False, default=str)

        def _post(path_suffix, obj, timeout=4):
            req = urllib.request.Request(
                self.LLAMA_URL + path_suffix,
                data=json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "ignore"))

        tokens = 0
        # 首选：让 llama-server 用它自己的对话模板把 messages + tools 渲染成真正的 prompt，再数 token。
        # 这样和模型实际吃进去的长度一致（包括工具说明、<|im_start|> 等模板标记）。
        method = "template"
        try:
            req_body = {"messages": eff_messages}
            if tools:
                req_body["tools"] = tools
            rendered = _post("/apply-template", req_body).get("prompt")
            if isinstance(rendered, str) and rendered:
                data = _post("/tokenize", {"content": rendered})
                tokens = len(data.get("tokens") or [])
            if tokens <= 0:
                raise ValueError("empty tokens")
        except Exception:
            # 旧版 llama-server 没有 /apply-template：退回把 messages+tools 的 JSON 数字符。
            method = "tokenize"
            tokens = 0
            try:
                data = _post("/tokenize", {"content": payload}, timeout=3)
                tokens = len(data.get("tokens") or [])
                if tokens <= 0:
                    raise ValueError("empty tokens")
                tokens += len(messages) * 4 + 8
            except Exception:
                # llama-server 没开或太忙：按 Qwen 中文验证约 0.78 token/字退化估算。
                tokens = int(len(payload) * 0.78)
                method = "estimate"
        limit = self._ctx_limit()
        record = {
            "chat_id": str(chat_id or ""),
            "tokens": int(tokens),
            "limit": int(limit),
            "percent": round(100.0 * tokens / limit, 1) if limit else 0.0,
            "method": method,
            "messages": len(messages),
            "updated_at": _t.time(),
        }
        path = Path(os.environ.get("COMFY_CTX_USAGE") or self.CTX_USAGE_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        # 按会话分桶存。原来是「只留最近一次请求」，多标签页/多会话交替时会被别的会话
        # 覆写，于是当前会话药丸变成「上下文 —」。现在顶层仍留一份 last（兼容旧读法），
        # 同时按 chat_id 存最近 40 个会话，各自读自己的那一份。
        store = {"by_chat": {}}
        try:
            with open(path, "r", encoding="utf-8") as fp:
                old = json.load(fp)
            if isinstance(old, dict):
                prev = old.get("by_chat")
                if isinstance(prev, dict):
                    store["by_chat"] = {
                        str(k): v for k, v in prev.items() if isinstance(v, dict)
                    }
                elif old.get("chat_id"):
                    # 迁移旧格式：把上一条记录挪进分桶
                    store["by_chat"][str(old.get("chat_id"))] = old
        except Exception:
            store["by_chat"] = {}
        if record["chat_id"]:
            store["by_chat"][record["chat_id"]] = record
        if len(store["by_chat"]) > 40:
            keep = sorted(
                store["by_chat"].items(),
                key=lambda kv: float(kv[1].get("updated_at") or 0),
                reverse=True,
            )[:40]
            store["by_chat"] = dict(keep)
        out = dict(record)
        out["by_chat"] = store["by_chat"]
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)
        os.replace(tmp, path)
        # 诊断：另存一份各条消息的长度拆分，核对和 llama-server 实际 prompt 计数是否一致。
        try:
            parts = []
            for item in eff_messages:
                if not isinstance(item, dict):
                    continue
                content = item.get("content")
                if isinstance(content, list):
                    kinds = ",".join(
                        str(p.get("type")) + ":" + str(len(str(p.get("text") or p.get("image_url") or "")))
                        for p in content
                        if isinstance(p, dict)
                    )
                    parts.append("%s[%s]" % (item.get("role"), kinds))
                else:
                    parts.append("%s:%d" % (item.get("role"), len(str(content or ""))))
            probe = {
                "ts": _t.time(),
                "tokens": int(tokens),
                "method": method,
                "payload_chars": len(payload),
                "tools": len(tools),
                "tools_chars": len(json.dumps(tools, ensure_ascii=False, default=str)),
                "messages": parts,
            }
            with open(path.parent / "ctx_probe.json", "w", encoding="utf-8") as f:
                json.dump(probe, f, ensure_ascii=False)
        except Exception:
            pass

    # ---------- 中断轮次识别 ----------

    def _db_path(self) -> Path:
        return Path(os.environ.get("COMFY_WEBUI_DB") or DEFAULT_WEBUI_DB)

    def _error_is_blocking(self, error) -> bool:
        if error is None:
            return False
        if isinstance(error, dict):
            return bool(error)
        text = str(error).strip()
        if not text or text in {"null", "{}", "None"}:
            return False
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return bool(parsed)
            return parsed not in (None, "", [])
        except Exception:
            return True

    def _output_state(self, output):
        """返回 (条目列表, 是否有未完成调用, 是否有完整工具/图片产物)。"""
        if isinstance(output, str):
            try:
                output = json.loads(output)
            except Exception:
                return [], False, bool(output.strip())

        if not isinstance(output, list):
            return [], False, False

        has_pending = False
        has_terminal_result = False

        for item in output:
            if not isinstance(item, dict):
                if str(item).strip():
                    has_terminal_result = True
                continue

            status = str(item.get("status") or "").strip().lower()
            item_type = str(item.get("type") or "").strip()

            if status in NON_TERMINAL_STATUSES:
                has_pending = True

            if item_type in {"function_call_output", "tool_result"}:
                # 即使工具返回“已取消”，它也是终止结果；但如果没有最终答复，
                # 上层仍会把这一停止轮次整体丢弃。
                has_terminal_result = True
            elif item_type in {"image", "image_url", "file"}:
                has_terminal_result = True
            elif item_type == "function_call" and status in {"completed", "failed", "error", "cancelled", "canceled"}:
                has_terminal_result = True
            elif item.get("content") or item.get("text") or item.get("output"):
                if status not in NON_TERMINAL_STATUSES:
                    has_terminal_result = True

        return output, has_pending, has_terminal_result

    def _load_interrupted_user_turns(self, chat_id: str):
        """读取未完整结束的 user 轮次。

        返回 (完整消息ID集合, 归一化用户文本集合, 已终止失败文本集合)。
        第三个集合只包含错误、被停止或空回复等不会再继续执行的轮次，用于清理
        重新生成时挂在最新 user 后面的旧 assistant/tool 消息。
        """
        ids = set()
        texts = set()
        terminal_texts = set()
        if not chat_id or not self.valves.drop_interrupted_turns:
            return ids, texts, terminal_texts

        db_path = self._db_path()
        if not db_path.exists():
            return ids, texts, terminal_texts

        con = None
        try:
            con = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=3)
            con.row_factory = sqlite3.Row
            user_rows = con.execute(
                """
                SELECT id, content FROM chat_message
                WHERE chat_id=? AND role='user'
                ORDER BY created_at ASC, rowid ASC
                """,
                (str(chat_id),),
            ).fetchall()

            for user in user_rows:
                full_user_id = str(user["id"] or "")
                short_user_id = (
                    full_user_id[len(str(chat_id)) + 1 :]
                    if full_user_id.startswith(str(chat_id) + "-")
                    else full_user_id
                )
                assistant = con.execute(
                    """
                    SELECT done, content, output, error, files FROM chat_message
                    WHERE role='assistant' AND parent_id IN (?, ?)
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT 1
                    """,
                    (full_user_id, short_user_id),
                ).fetchone()

                interrupted = False
                terminal = False
                if assistant is None:
                    # 用户消息后没有助手消息：通常是发送后立刻停止/失败。
                    interrupted = True
                    terminal = True
                else:
                    output, has_pending, has_terminal_result = self._output_state(assistant["output"])
                    assistant_text = self._norm_text(assistant["content"])
                    files_text = str(assistant["files"] or "").strip()
                    has_files = files_text not in {"", "null", "[]", "{}"}
                    has_error = self._error_is_blocking(assistant["error"])
                    empty_reply = (
                        not assistant_text and not has_files and not has_terminal_result
                    )

                    if has_error:
                        interrupted = True
                        terminal = True
                    elif assistant["done"] == 1 and (has_pending or empty_reply):
                        # done=1 但工具调用停在 incomplete，或只剩空回复：属于已终止/被停止。
                        interrupted = True
                        terminal = True
                    elif assistant["done"] == 0 or has_pending:
                        # 仍可能在执行或等待续跑；历史轮次可隔离，但不清理当前续跑后缀。
                        interrupted = True
                        terminal = False
                    elif empty_reply:
                        interrupted = True
                        terminal = True

                if interrupted:
                    uid = str(user["id"] or "")
                    text = self._norm_text(user["content"])
                    if uid:
                        ids.add(uid)
                    if text:
                        texts.add(text)
                        if terminal:
                            terminal_texts.add(text)
        except Exception:
            # 上下文清理不能影响正常聊天；数据库不可读时退回原始请求。
            return set(), set(), set()
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass

        return ids, texts, terminal_texts

    def _contains_id(self, value, target: str) -> bool:
        if not target:
            return False
        if isinstance(value, str):
            return value == target or target in re.split(r"[,;\s]+", value)
        if isinstance(value, (list, tuple, set)):
            return any(self._contains_id(item, target) for item in value)
        if isinstance(value, dict):
            candidates = [
                value.get("id"),
                value.get("name"),
                value.get("model_id"),
                value.get("tool_id"),
            ]
            return any(self._contains_id(item, target) for item in candidates)
        return False

    def _is_comfy_request(self, body: dict, model, metadata: dict) -> bool:
        """新版后台运行可能把基础模型对象传给过滤器，因此不能只依赖 model.info。

        全局注册后用该门控保证其它模型/会话完全不受影响。
        """
        metadata = metadata if isinstance(metadata, dict) else {}
        if self._contains_id(metadata.get("filter_ids"), FILTER_ID):
            return True
        if self._contains_id(metadata.get("tool_ids"), COMFY_TOOL_ID):
            return True
        if self._contains_id(metadata.get("model_id"), COMFY_MODEL_ID):
            return True
        if isinstance(body, dict) and self._contains_id(body.get("model"), COMFY_MODEL_ID):
            return True

        model_candidates = []
        if isinstance(model, dict):
            model_candidates.extend(
                [
                    model.get("id"),
                    model.get("name"),
                    model.get("model"),
                    (model.get("info") or {}).get("id") if isinstance(model.get("info"), dict) else None,
                ]
            )
            info_meta = {}
            if isinstance(model.get("info"), dict) and isinstance(model["info"].get("meta"), dict):
                info_meta = model["info"]["meta"]
            elif isinstance(model.get("meta"), dict):
                info_meta = model["meta"]
            if self._contains_id(info_meta.get("filterIds"), FILTER_ID):
                return True
            if self._contains_id(info_meta.get("toolIds"), COMFY_TOOL_ID):
                return True
        return any(self._contains_id(item, COMFY_MODEL_ID) for item in model_candidates)

    def _message_matches_user_turn(self, message: dict, user_ids: set, user_texts: set) -> bool:
        mid = str(message.get("id") or "").strip()
        if mid:
            if mid in user_ids:
                return True
            for uid in user_ids:
                if len(mid) >= 12 and len(uid) >= 12 and (mid.endswith(uid) or uid.endswith(mid)):
                    return True

        text = self._message_text(message)
        return bool(text and text in user_texts)

    def _drop_interrupted_history(self, messages: list, chat_id: str, metadata: dict = None) -> list:
        if not self.valves.drop_interrupted_turns or not chat_id:
            return messages

        metadata = metadata if isinstance(metadata, dict) else {}
        user_positions = [
            index
            for index, message in enumerate(messages)
            if isinstance(message, dict) and message.get("role") == "user"
        ]
        if not user_positions:
            return messages

        # 最后一条 user 是当前显式请求；即使上一次执行失败，也允许本次重试携带它。
        latest_user_index = user_positions[-1]
        user_ids, user_texts, terminal_texts = self._load_interrupted_user_turns(chat_id)
        if not user_ids and not user_texts:
            return messages

        drop = set()

        # 重新生成时，后端可能把上一条失败 assistant 的 output 挂在最新 user 后面。
        # 显式续跑/工具审批恢复除外，那条链路需要保留待完成 tool_call 配对。
        is_tool_resume = bool(
            metadata.get("assistant_message_id")
            or metadata.get("tool_approval_resume")
            or metadata.get("resume_tool_calls")
        )
        latest_user_text = self._message_text(messages[latest_user_index])
        if (
            not is_tool_resume
            and latest_user_text
            and latest_user_text in terminal_texts
        ):
            for index in range(latest_user_index + 1, len(messages)):
                message = messages[index]
                if isinstance(message, dict) and message.get("role") == "system":
                    continue
                drop.add(index)

        for position_number, start in enumerate(user_positions[:-1]):
            end = (
                user_positions[position_number + 1]
                if position_number + 1 < len(user_positions)
                else len(messages)
            )
            user_message = messages[start]
            if not self._message_matches_user_turn(user_message, user_ids, user_texts):
                continue

            for index in range(start, end):
                message = messages[index]
                # 系统提示不属于某个被停止的用户轮次，不能随区间删除。
                if isinstance(message, dict) and message.get("role") == "system":
                    continue
                drop.add(index)

        if not drop:
            return messages
        return [message for index, message in enumerate(messages) if index not in drop]

    def _inject_cn_names(self, messages: list, latest_user_index: int) -> None:
        """给最新一条用户消息补中文名 tag（就地改写该条消息的 content）。"""
        if latest_user_index < 0 or latest_user_index >= len(messages):
            return
        message = messages[latest_user_index]
        if not isinstance(message, dict):
            return
        mod = _tagdict_module()
        if mod is None:
            return
        content = message.get("content")
        if isinstance(content, str):
            message["content"] = mod.rewrite_chinese_names(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    part["text"] = mod.rewrite_chinese_names(part["text"])

    # ---------- Open WebUI 入口 ----------

    async def outlet(
        self,
        body: dict,
        __model__: dict = None,
        __metadata__: dict = None,
    ) -> dict:
        """拦掉「没挂工具时模型吐的伪工具调用」。

        模型没拿到函数时，会照着 Qwen 模板把 <tool_call>…</tool_call> 当正文吐出来，
        页面上就是一坨不会执行的 XML。结构化 tool_calls 之外的这类文本一律清掉。
        """
        if not self.valves.enabled or not isinstance(body, dict):
            return body
        messages = body.get("messages")
        if not isinstance(messages, list):
            return body
        for message in messages:
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            if message.get("tool_calls"):
                continue
            content = message.get("content")
            if not isinstance(content, str) or "<tool_call>" not in content:
                continue
            cleaned = re.sub(r"<tool_call>.*?</tool_call>", "", content, flags=re.S)
            cleaned = re.sub(r"<tool_call>.*", "", cleaned, flags=re.S)
            cleaned = cleaned.strip()
            if not cleaned:
                cleaned = (
                    "这轮没有挂出图工具，刚才那段是模型自己写的伪调用（不会执行），已拦掉。"
                    "请在页面把 comfy_edit / comfy_draw 打开再发一次。"
                )
            message["content"] = cleaned
        return body

    async def inlet(
        self,
        body: dict,
        __user__: dict = None,
        __model__: dict = None,
        __chat_id__: str = None,
        __metadata__: dict = None,
    ) -> dict:
        if not self.valves.enabled or not isinstance(body, dict):
            return body

        messages = body.get("messages")
        if not isinstance(messages, list):
            return body

        metadata = __metadata__ if isinstance(__metadata__, dict) else {}
        if not self._is_comfy_request(body, __model__, metadata):
            return body

        # chat_id 的入口在不同版本/调用方式下不一样（页面给 __chat_id__，
        # API 调用可能只在 body.metadata 里），四处都兜一遍，否则记录落成空 chat_id，
        # 药丸永远查不到自己那一档。
        body_meta = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
        chat_id = (
            __chat_id__
            or metadata.get("chat_id")
            or body_meta.get("chat_id")
            or body.get("chat_id")
            or ""
        )

        try:
            messages = self._drop_interrupted_history(messages, str(chat_id), metadata)
        except Exception:
            # 清理逻辑异常时不阻断绘图请求。
            messages = body.get("messages")
            if not isinstance(messages, list):
                return body

        latest_user_index = -1
        for index in range(len(messages) - 1, -1, -1):
            if isinstance(messages[index], dict) and messages[index].get("role") == "user":
                latest_user_index = index
                break

        # 只有更早的助手消息才折叠提示词复述；最近 N 轮保持完整，
        # 因为“再改一个词”要基于上一版实际提示词。
        protect_assistant = set()
        fold_on = bool(getattr(self.valves, "fold_prompt_history", False))
        if fold_on:
            assistant_indexes = [
                i
                for i, item in enumerate(messages)
                if isinstance(item, dict) and item.get("role") == "assistant"
            ]
            try:
                keep_n = max(0, int(self.valves.fold_prompt_keep_turns))
            except Exception:
                keep_n = 1
            if keep_n:
                protect_assistant = set(assistant_indexes[-keep_n:])

        for index, message in enumerate(messages):
            if not isinstance(message, dict):
                continue

            latest_user = index == latest_user_index

            # 最新一条用户消息里的图片保留给视觉模型；历史轮次（含大量生成结果）只留路径标记。
            if latest_user:
                continue

            # 图库「把这些参数写进输入框」产生的长提示词，只在最新一轮保留正文。
            if fold_on and message.get("role") == "user":
                try:
                    content0 = message.get("content")
                    if isinstance(content0, str):
                        message["content"] = _fold_params_block(content0)
                    elif isinstance(content0, list):
                        for part in content0:
                            if isinstance(part, dict) and isinstance(part.get("text"), str):
                                part["text"] = _fold_params_block(part["text"])
                except Exception:
                    pass

            if (
                fold_on
                and message.get("role") == "assistant"
                and index not in protect_assistant
            ):
                try:
                    self._fold_message_prompt(message)
                except Exception:
                    pass
            # recall_last 回放的正向词原文也不留在历史里，需要时再读一次。
            if fold_on and message.get("role") == "tool":
                try:
                    self._fold_message_prompt(message)
                except Exception:
                    pass

            content = message.get("content")
            if isinstance(content, list):
                message["content"] = [
                    self._strip_part(part, latest_user=False) for part in content
                ]
            elif isinstance(content, str):
                message["content"] = self._strip_string(content, latest_user=False)

            # 某些版本把多模态文件放在 files/images 字段；请求阶段只保留文件元信息，不保留 base64。
            for field in ("images", "image_urls"):
                values = message.get(field)
                if isinstance(values, list) and values:
                    markers = [
                        self._url_marker(
                            value if isinstance(value, str) else str(value),
                            latest_user=False,
                        )
                        for value in values
                    ]
                    message[field] = []
                    if isinstance(message.get("content"), str):
                        message["content"] += "\n" + "\n".join(markers)

        body["messages"] = messages
        # 最新用户消息里的中文角色名/作品名就地补上标准 tag（岩永琴子 -> 岩永琴子(iwanaga_kotoko)），
        # 只补括号、不改别的字；模型自己翻译时照抄 tag 就不会再把日文名罗马音拼错。
        # 只发给模型的副本，数据库里用户原话不变；词典缺失/异常时原样放行。
        try:
            self._inject_cn_names(messages, latest_user_index)
        except Exception:
            pass
        # 诊断：把本次真正发给模型的各条消息长度记一行，用来定位上下文到底由什么构成。
        if getattr(self.valves, "debug_ctx_log", False):
            try:
                self._log_ctx(messages, body)
            except Exception:
                pass
        # 按最终 messages + tools 记一次真实 token 用量，供输入栏「上下文 xx%」药丸读取。
        # 放到线程里跑，tokenize 慢或 llama-server 没开都不阻塞本轮请求。
        try:
            import asyncio

            await asyncio.to_thread(self._record_ctx_usage, messages, body, chat_id)
        except Exception:
            pass
        return body
