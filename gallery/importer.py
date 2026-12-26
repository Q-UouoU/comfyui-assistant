# -*- coding: utf-8 -*-
"""Civitai 一键导入：抓元数据 → 抓封面 → 下模型 → 写卡片。

设计要点
--------
1. 代理：优先读 Windows 系统代理（Clash 开启后会写 ProxyEnable/ProxyServer），
   读不到再退回 127.0.0.1:7892；也可在 config 里显式指定或强制直连。
2. 鉴权：只用 Civitai 官方 API Key（可选），不读浏览器 Cookie。公开模型无需任何凭据。
3. 登录墙识别：受限模型匿名下载会被 302 到 auth.civitai.com 并返回 HTML，
   这里按 content-type + 首字节判断，明确报“需要登录/需 Buzz”，绝不落坏文件。
"""
from __future__ import annotations

import html
import json
import os
import re
import struct
import sys
import threading
import time
from typing import Any, Callable, Dict, Optional
from urllib.parse import urljoin, urlsplit

import requests

try:
    import cover_util as _cover
except ImportError:  # 直接按路径跑脚本时兜底
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import cover_util as _cover

try:
    import security_log as _security_log
except ImportError:
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import security_log as _security_log

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "data", "import_config.json")

# LoRA 目录来自 config/paths.json（lora_dirs 第一个）；环境变量 CMP_LORA_DIR 仍可临时覆盖
_TOOLS_DIR = os.path.join(os.path.dirname(HERE), "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
try:
    import cmp_paths as _cmp_paths
except Exception:
    _cmp_paths = None
LORA_DIR = os.environ.get("CMP_LORA_DIR") or ((_cmp_paths.path("lora_dir") if _cmp_paths else "") or "")
LORA_COVER_DIR = os.environ.get("CMP_COVER_DIR") or os.path.join(HERE, "assets", "lora_covers")
LORA_CARDS_PATH = os.environ.get("CMP_CARDS_PATH") or os.path.join(HERE, "data", "lora_cards.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")
# 下载接口专用：伪装成浏览器会被 Civitai 重定向成模型页（只看到 HTML），用客户端 UA 才拿得到真实状态码和原因
API_UA = "ComfyUI-Assistant/1.0 (+local import)"
API_BASE = "https://civitai.com/api/v1"
FALLBACK_PROXY = "http://127.0.0.1:7892"
# 只允许从 CivitAI 官方域名下载（含子域名）。civitai 官方 307 若跳到外部 CDN，
# 默认拒绝并提示；用户确认可信后可在 import_config.json 的 cdn_allow_hosts 里逐域名放行。
DOWNLOAD_ALLOWED_DOMAINS = ("civitai.com", "civitai.red")


class SecurityDenied(ValueError):
    """安全策略拦截（下载地址不在白名单里）。继承 ValueError，预览接口会原样把原因返回给弹层。"""


def _allowed_domains() -> tuple:
    extra = _read_config().get("cdn_allow_hosts")
    domains = list(DOWNLOAD_ALLOWED_DOMAINS)
    if isinstance(extra, list):
        domains.extend(str(x).strip().lower().lstrip(".") for x in extra if str(x or "").strip())
    return tuple(dict.fromkeys(d for d in domains if d))


def _host_allowed(host: str) -> bool:
    host = str(host or "").rstrip(".").lower()
    if not host:
        return False
    return any(host == d or host.endswith("." + d) for d in _allowed_domains())


def _deny_download(url: str, reason: str, stage: str = "网络下载"):
    _security_log.log_event("网络下载", str(url or "")[:300], f"{stage}：{reason}", source="gallery_import")
    raise SecurityDenied(f"⛔ 安全策略已拒绝（{stage}）：{reason}。目标：{str(url or '')[:200]}")


def check_download_url(url: str, stage: str = "网络下载") -> str:
    """校验下载地址：只允许 http/https，且主机属于 civitai.com / civitai.red（含子域名与 cdn_allow_hosts）。"""
    text = str(url or "").strip()
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").rstrip(".").lower()
        port = parts.port
    except Exception:
        _deny_download(text, "地址格式不合法", stage)
        return text
    if parts.scheme.lower() not in ("http", "https"):
        _deny_download(text, "只允许 http/https 下载", stage)
    if parts.username is not None or parts.password is not None:
        _deny_download(text, "地址里不允许带用户名或密码", stage)
    if not host:
        _deny_download(text, "地址缺少域名", stage)
    if port is not None and port not in (80, 443):
        _deny_download(text, f"不允许访问非标准端口 {port}", stage)
    if not _host_allowed(host):
        _deny_download(
            text,
            f"只允许从 civitai.com / civitai.red 下载，域名 {host} 不在白名单内"
            f"（若确认是 Civitai 官方 CDN，可在 gallery/data/import_config.json 的 cdn_allow_hosts 里加入 \"{host}\" 后重试）",
            stage,
        )
    return text


def _get_following_allowed(url: str, *, headers=None, proxies=None, timeout=25, stream=False,
                           stage: str = "网络下载", max_hops: int = 6):
    """GET 并逐跳手动校验重定向，每一跳主机都必须在白名单内。返回还没读完的 requests.Response。"""
    current = check_download_url(url, stage)
    for _ in range(max_hops):
        r = requests.get(current, headers=headers, proxies=proxies, timeout=timeout,
                         stream=stream, allow_redirects=False)
        if r.status_code in (301, 302, 303, 307, 308):
            loc = r.headers.get("location") or ""
            r.close()
            if not loc:
                _deny_download(current, "跳转没有给出地址", "重定向")
            current = urljoin(current, loc)
            check_download_url(current, "重定向")
            continue
        return r
    _deny_download(url, "重定向次数过多，已停止", "重定向")

BASE_FAMILY_LABELS = {"anima": "Anima", "moss": "MOSS", "sdxl": "SDXL", "sd15": "SD 1.5", "krea2": "Krea 2"}


# ---------------------------------------------------------------- 配置 / 代理
def _read_config() -> Dict[str, Any]:
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_config(data: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


def _system_proxy() -> str:
    """读 Windows「Internet 选项」里的系统代理；读不到返回空串。"""
    try:
        import winreg  # type: ignore

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        )
        try:
            enabled = int(winreg.QueryValueEx(key, "ProxyEnable")[0])
        except OSError:
            enabled = 0
        server = ""
        try:
            server = str(winreg.QueryValueEx(key, "ProxyServer")[0] or "")
        except OSError:
            server = ""
        winreg.CloseKey(key)
        if not enabled or not server:
            return ""
        # 形如 "http=127.0.0.1:7892;https=127.0.0.1:7892" 或 "127.0.0.1:7892"
        if "=" in server:
            for part in server.split(";"):
                if part.lower().startswith("http="):
                    server = part.split("=", 1)[1]
                    break
            else:
                server = server.split(";")[0].split("=", 1)[-1]
        server = server.strip()
        if not server:
            return ""
        return server if server.startswith("http") else f"http://{server}"
    except Exception:
        return ""


def resolve_proxy() -> str:
    """最终使用的代理地址；空串表示直连。"""
    cfg = _read_config()
    mode = str(cfg.get("proxy_mode") or "auto").lower()
    if mode == "off":
        return ""
    if mode == "manual":
        return str(cfg.get("proxy") or "").strip() or FALLBACK_PROXY
    return _system_proxy() or FALLBACK_PROXY


def _proxies() -> Optional[Dict[str, str]]:
    p = resolve_proxy()
    return {"http": p, "https": p} if p else None


def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": UA,
        "Accept": "application/json",
        "Referer": "https://civitai.com/",
    })
    key = str(_read_config().get("api_key") or "").strip()
    if key:
        s.headers["Authorization"] = f"Bearer {key}"
    return s


def connection_state() -> Dict[str, Any]:
    """给面板显示“代理/密钥/连通性”状态。"""
    proxy = resolve_proxy()
    cfg = _read_config()
    out = {
        "proxy": proxy,
        "proxy_mode": str(cfg.get("proxy_mode") or "auto"),
        "has_key": bool(str(cfg.get("api_key") or "").strip()),
        "ok": False,
        "message": "",
    }
    try:
        r = _session().get(f"{API_BASE}/models?limit=1", proxies=_proxies(), timeout=15)
        out["ok"] = r.status_code == 200
        out["message"] = f"HTTP {r.status_code}"
    except Exception as e:
        out["message"] = f"{type(e).__name__}: {e}"
    return out


# ---------------------------------------------------------------- URL 解析
def parse_civitai_url(url: str) -> Dict[str, str]:
    text = str(url or "").strip()
    if not text:
        raise ValueError("请粘贴 Civitai 模型页链接")
    # 链接里出现的完整 URL 都必须是 civitai.com / civitai.red，其它域名直接拒绝
    for u in re.findall(r"https?://[^\s<>\"'）)\]]+", text):
        try:
            host = (urlsplit(u).hostname or "").rstrip(".").lower()
        except Exception:
            host = ""
        if not _host_allowed(host):
            _deny_download(u, f"只支持 civitai.com / civitai.red 的链接，域名 {host or '未知'} 不在白名单内", "导入链接")
    if "://" in text and not re.search(r"https?://[^\s<>\"'）)\]]+", text):
        _deny_download(text, "链接格式不合法", "导入链接")
    m = re.search(r"/api/download/models/(\d+)", text)
    if m:
        return {"version_id": m.group(1)}
    mid = re.search(r"civitai\.(?:com|red)/models/(\d+)", text, re.I)
    vid = re.search(r"modelVersionId=(\d+)", text)
    if not mid:
        raise ValueError("没认出模型链接，需要 https://civitai.com/models/数字… 或 https://civitai.red/models/数字… 这种")
    return {"model_id": mid.group(1), "version_id": vid.group(1) if vid else ""}


# ---------------------------------------------------------------- 元数据整形
_TAG_RE = re.compile(r"<[^>]+>")


def _plain(html_text: str, limit: int = 8000) -> str:
    text = _TAG_RE.sub("\n", str(html_text or ""))
    text = html.unescape(text)
    lines = [ln.strip() for ln in text.splitlines()]
    out: list[str] = []
    for ln in lines:
        if not ln:
            if out and out[-1] != "":
                out.append("")
            continue
        out.append(ln)
    text = "\n".join(out).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text[:limit]


def guess_family(base_model: str) -> str:
    low = str(base_model or "").lower()
    # Civitai 把 Krea 2 的 baseModel 写成 "Krea 2" / "Krea2Turbo"，
    # 老逻辑认不出来会返回空串，服务端再按文件名兜底成 sdxl——导入的 Krea2 画风 LoRA
    # 于是显示成 SDXL，面板底模是 Krea2 时被当成跨架构过滤掉。
    if "krea" in low or "kroma" in low:
        return "krea2"
    if "anima" in low:
        return "anima"
    if "moss" in low:
        return "moss"
    if any(k in low for k in ("pony", "illustrious", "noobai", "sdxl", "sd xl")):
        return "sdxl"
    if "1.5" in low or "sd15" in low or low in ("sd 1.5", "sd1"):
        return "sd15"
    return ""


def guess_category(model_name: str, description: str, base_model: str) -> str:
    blob = f"{model_name} {base_model} {description[:1200]}".lower()
    if any(k in blob for k in ("character", "人物", "角色", "face", "portrait of", "cosplay")):
        return "人物"
    if any(k in blob for k in ("style", "画风", "画法", "painting", "illustration", "artist", "art style", "aesthetic")):
        return "画风"
    return "功能"


def license_of(model: Dict[str, Any], version: Dict[str, Any]) -> Dict[str, str]:
    """把 Civitai 的许可字段翻译成人话 + 归档级别。"""
    uses = version.get("allowCommercialUse") or model.get("allowCommercialUse") or []
    if isinstance(uses, str):
        uses = [uses]
    deriv = model.get("allowDerivatives")
    no_credit = model.get("allowNoCredit")
    creator = (model.get("creator") or {}).get("username") or ""

    parts = []
    if uses:
        parts.append("允许商用范围：" + "、".join(str(u) for u in uses))
    if deriv is not None:
        parts.append("允许二创：" + ("是" if deriv else "否"))
    if no_credit is not None:
        parts.append("可免署名：" + ("是" if no_credit else "否"))
    if creator:
        parts.append(f"作者：{creator}")
    text = "；".join(parts) or "作者未在页面声明许可"

    if uses and all(str(u).lower() == "none" for u in uses):
        level = "restricted"
    elif no_credit is False:
        level = "credit"
    elif uses:
        level = "independent"
    else:
        level = "unchecked"
    return {"license": text, "license_level": level}


def _pick_cover(version: Dict[str, Any]) -> str:
    images = version.get("images") or []
    for img in images:
        if img.get("url"):
            return str(img["url"])
    return ""


def _clean_triggers(words: list) -> str:
    parts = [str(w).strip().strip(",").strip() for w in words]
    return ", ".join([p for p in parts if p])


def _suggest_code(model_name: str, family: str) -> str:
    prefix = {"anima": "Ani", "moss": "Moss"}.get(family, "")
    name = str(model_name or "").strip() or "未命名LoRA"
    name = re.sub(r'[\\/:*?"<>|]+', " ", name).strip()
    return f"{prefix}{name}"[:60]


def _probe_gate(download_url: str) -> Dict[str, str]:
    """预览阶段先试一下下载接口：只取 1 字节，拿到 403 就能提前告诉用户是早期访问还是需要 Buzz。"""
    if not download_url:
        return {}
    check_download_url(download_url, "下载探测")
    key = str(_read_config().get("api_key") or "").strip()
    hdrs = {"Accept": "application/json", "User-Agent": API_UA,
            "Referer": "https://civitai.com/", "Range": "bytes=0-0"}
    if key:
        hdrs["Authorization"] = f"Bearer {key}"

    def _once() -> Dict[str, str]:
        with _get_following_allowed(download_url, headers=hdrs, proxies=_proxies(), timeout=25,
                                    stream=True, stage="下载探测") as r:
            if r.status_code in (200, 206):
                return {}
            detail = ""
            try:
                body = r.json()
                detail = str(body.get("message") or body.get("error") or "")
            except Exception:
                detail = ""
            low = detail.lower()
            if "early access" in low:
                return {"kind": "early_access", "reason":
                        "这个版本在早期访问期内（Early Access）：Civitai 要求用 Buzz 解锁，API Key 解决不了，"
                        "等它转公开或先去网页里解锁。"}
            if r.status_code in (401, 403):
                return {"kind": "login", "reason":
                        f"Civitai 拒绝下载（HTTP {r.status_code}）：{detail or '需要登录 / Buzz / 同意条款'}"}
            return {"kind": "http", "reason": f"下载接口返回 HTTP {r.status_code}：{detail or '未知原因'}"}

    last = ""
    # 代理偶尔会 SSLError（UNEXPECTED_EOF），一次失败不算真的门控，重试一次再报
    for _ in range(2):
        try:
            return _once()
        except Exception as e:
            last = type(e).__name__
            time.sleep(0.8)
    return {"kind": "unknown", "reason": f"下载接口探测失败：{last}"}


def version_view(model: Dict[str, Any], version: Dict[str, Any]) -> Dict[str, Any]:
    base_model = str(version.get("baseModel") or "")
    family = guess_family(base_model)
    files = []
    for f in version.get("files") or []:
        if f.get("type") not in ("Model", None):
            continue
        meta = f.get("metadata") or {}
        files.append({
            "name": f.get("name"),
            "size_mb": round(float(f.get("sizeKB") or 0) / 1024, 1),
            "format": meta.get("format") or "",
            "fp": meta.get("fp") or "",
            "download_url": f.get("downloadUrl") or "",
            "sha256": (f.get("hashes") or {}).get("SHA256") or "",
        })
    lic = license_of(model, version)
    return {
        "version_id": str(version.get("id") or ""),
        "version_name": str(version.get("name") or ""),
        "base_model": base_model,
        "family": family,
        "family_label": BASE_FAMILY_LABELS.get(family, base_model or "未知"),
        "availability": str(version.get("availability") or ""),
        "early_access_ends": version.get("earlyAccessEndsAt"),
        "files": files,
        "trained_words": [w for w in (version.get("trainedWords") or []) if w],
        "cover": _pick_cover(version),
        "origin_name": f"{model.get('name')}-{version.get('name')}",
        "license": lic["license"],
        "license_level": lic["license_level"],
        "published_at": version.get("publishedAt") or version.get("createdAt") or "",
    }


def _http_error(status: int, what: str) -> str:
    if status in (401, 403):
        return (f"{what}需要登录才能读取（HTTP {status}）。"
                "这类模型通常还带 Buzz 付费或早期访问限制，脚本不会自动扣费；"
                "可以填入 Civitai API Key 后重试，或直接在浏览器里手动下载。")
    if status == 404:
        return f"{what}不存在（404），可能已被作者删除或设为私有"
    if status == 429:
        return f"{what}被限流（429），等一会儿再试"
    return f"{what}失败：HTTP {status}"


def _views_with_gate(model: Dict[str, Any], versions: list, probe_index: int = 0) -> list:
    """一个模型常常有十几个版本；全部列出来，只探测当前选中的那个，避免预览时发一堆请求。"""
    out = []
    for i, v in enumerate(versions):
        view = version_view(model, v)
        if i == probe_index:
            dl = (view.get("files") or [{}])[0].get("download_url") or ""
            gate = _probe_gate(dl)
            if gate:
                view["gate"] = gate
        out.append(view)
    return out


def fetch_preview(url: str) -> Dict[str, Any]:
    """解析链接并返回模型信息 + 所有版本候选。"""
    parsed = parse_civitai_url(url)
    s = _session()
    px = _proxies()

    if parsed.get("model_id"):
        mid = parsed["model_id"]
        r = s.get(f"{API_BASE}/models/{mid}", proxies=px, timeout=40)
        if r.status_code != 200:
            raise ValueError(_http_error(r.status_code, "读取模型信息"))
        model = r.json()
        versions = model.get("modelVersions") or []
        want = parsed.get("version_id") or ""
        # 链接里带的 modelVersionId 只用来“选中”下拉里的那一项，不能把其它版本过滤掉
        sel_idx = 0
        if want:
            for i, v in enumerate(versions):
                if str(v.get("id")) == want:
                    sel_idx = i
                    break
        if not versions:
            raise ValueError("这个模型没有可用版本")
        version = versions[sel_idx]
        preview_index = sel_idx
    else:
        vid = parsed["version_id"]
        r = s.get(f"{API_BASE}/model-versions/{vid}", proxies=px, timeout=40)
        if r.status_code != 200:
            raise ValueError(_http_error(r.status_code, "读取这个版本"))
        version = r.json()
        # 版本接口只带 modelId，补一次模型信息拿标题/许可/作者
        model = {"id": version.get("modelId"), "name": "", "creator": {}}
        if model["id"]:
            mr = s.get(f"{API_BASE}/models/{model['id']}", proxies=px, timeout=40)
            if mr.status_code == 200:
                model = mr.json()
                versions = [v for v in (model.get("modelVersions") or [])
                            if str(v.get("id")) == str(version.get("id"))] or [version]
            else:
                versions = [version]
        else:
            versions = [version]
        preview_index = 0

    desc = _plain(model.get("description") or "")
    model_name = str(model.get("name") or version.get("name") or "")
    type_name = str(model.get("type") or "")
    family0 = guess_family(str(version.get("baseModel") or ""))
    return {
        "model_id": str(model.get("id") or ""),
        "model_name": model_name,
        "type": type_name,
        "creator": (model.get("creator") or {}).get("username") or "",
        "source_url": f"https://civitai.com/models/{model.get('id')}",
        "description": desc,
        "suggest_category": guess_category(model_name, desc, str(version.get("baseModel") or "")),
        "suggest_code": _suggest_code(model_name, family0),
        "selected_index": preview_index,
        "versions": _views_with_gate(model, versions, preview_index),
        "proxy": resolve_proxy() or "直连",
    }


# ---------------------------------------------------------------- 下载
def _safe_filename(text: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(text or "")).strip(" .")
    return name[:120] or "未命名LoRA"


def valid_safetensors(path: str) -> tuple[bool, str]:
    try:
        if os.path.getsize(path) < 1024 * 1024:
            return False, "文件过小"
        with open(path, "rb") as f:
            head = f.read(8)
            if len(head) < 8:
                return False, "文件不完整"
            n = struct.unpack("<Q", head)[0]
            if n <= 0 or n > 200 * 1024 * 1024:
                return False, f"header 长度异常 {n}"
            if not f.read(min(n, 16)).lstrip().startswith(b"{"):
                return False, "不是 safetensors"
        return True, ""
    except OSError as e:
        return False, str(e)


def _unique_target(directory: str, stem: str, ext: str) -> str:
    path = os.path.join(directory, stem + ext)
    i = 2
    while os.path.exists(path):
        path = os.path.join(directory, f"{stem} ({i}){ext}")
        i += 1
    return path


def _sniff_image_ext(raw: bytes) -> str:
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if raw[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return ".webp"
    return ""


def _read_cards() -> Dict[str, Any]:
    try:
        with open(LORA_CARDS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data.setdefault("loras", {})
            return data
    except (OSError, ValueError):
        pass
    return {"版本": 1, "说明": "LoRA 卡片元数据（键是物理文件名，改名请走面板）", "loras": {}}


def _write_cards(data: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(LORA_CARDS_PATH), exist_ok=True)
    tmp = LORA_CARDS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, LORA_CARDS_PATH)


def _remote_size(url: str, ua: str, timeout: int = 25) -> int:
    """用 Range: bytes=0-0 问一下文件有多大；直连和代理各试一次。"""
    check_download_url(url, "测速")
    for px in (None, _proxies()):
        try:
            with _get_following_allowed(url, headers={"User-Agent": ua, "Range": "bytes=0-0"},
                                        proxies=px, timeout=timeout, stream=True, stage="测速") as r:
                cr = r.headers.get("content-range") or ""
                if "/" in cr:
                    return int(cr.rsplit("/", 1)[1])
                n = int(r.headers.get("content-length") or 0)
                if r.status_code == 200 and n:
                    return n
        except SecurityDenied:
            raise
        except Exception:
            continue
    return 0


def _parallel_download(url: str, path: str, total: int, ua: str,
                       emit: Callable[..., None], workers: int = 8,
                       ctrl: Dict[str, Any] | None = None) -> str:
    """分段并发下载到 path。国内单线程下 CDN 常被压到 0.1MB/s，多连接能快数倍。

    返回 "ok" 下完且大小一致；"failed" 没成功（调用方回退单线程）；"cancelled" 用户取消。
    """
    workers = max(2, min(workers, 12))
    chunk = total // workers
    segs = []
    for i in range(workers):
        start = i * chunk
        end = total - 1 if i == workers - 1 else (i + 1) * chunk - 1
        segs.append((start, end))

    try:
        if os.path.exists(path):
            os.remove(path)
        with open(path, "wb") as f:
            f.truncate(total)
    except OSError:
        return "failed"

    state = {"done": 0, "segs": 0, "fail": False, "cancel": False}
    lock = threading.Lock()

    def worker(start: int, end: int) -> None:
        try:
            with open(path, "r+b") as f:
                f.seek(start)
                pos = start
                tries = 0
                while pos <= end:
                    if ctrl and ctrl.get("cancel"):
                        with lock:
                            state["cancel"] = True
                        return
                    while ctrl and ctrl.get("pause"):
                        if ctrl.get("cancel"):
                            with lock:
                                state["cancel"] = True
                            return
                        time.sleep(0.2)
                    try:
                        hh = {"User-Agent": ua, "Range": f"bytes={pos}-{end}"}
                        with _get_following_allowed(url, headers=hh, timeout=(12, 30), stream=True, stage="分段下载") as rr:
                            if rr.status_code not in (200, 206):
                                raise RuntimeError(f"HTTP {rr.status_code}")
                            for buf in rr.iter_content(1 << 20):
                                if ctrl and ctrl.get("cancel"):
                                    with lock:
                                        state["cancel"] = True
                                    return
                                if not buf:
                                    continue
                                room = end + 1 - pos
                                if len(buf) > room:
                                    buf = buf[:room]
                                f.write(buf)
                                pos += len(buf)
                                with lock:
                                    state["done"] += len(buf)
                                if pos > end:
                                    break
                    except Exception:
                        tries += 1
                        if tries >= 4:
                            raise
                        time.sleep(0.8 * tries)
                with lock:
                    state["segs"] += 1
        except Exception:
            with lock:
                state["fail"] = True

    started = time.time()
    last_emit = 0.0
    sp_t0, sp_base = started, 0
    paused_sent = False
    ths = [threading.Thread(target=worker, args=(a, b), daemon=True) for a, b in segs]
    for t in ths:
        t.start()
    while any(t.is_alive() for t in ths):
        time.sleep(0.4)
        now = time.time()
        if now - last_emit < 0.6:
            continue
        with lock:
            done = state["done"]
            segs_done = state["segs"]
            fail = state["fail"]
            cancel = state["cancel"]
        pct = round(done / total * 100, 1) if total else 0
        if cancel:
            break
        if ctrl and ctrl.get("pause"):
            emit(state="paused", pct=pct, message="暂停中…", paused=True,
                 received=done, total=total, speed=0)
            paused_sent = True
        else:
            speed = (done - sp_base) / max(now - sp_t0, 0.2) / 1e6
            sp_t0, sp_base = now, done
            emit(state="download", pct=pct, paused=False, speed=round(speed, 2),
                 message=f"{done/1e6:.1f}/{total/1e6:.1f} MB　{speed:.1f} MB/s　"
                         f"{segs_done}/{workers} 段",
                 received=done, total=total)
        last_emit = now
        if fail:
            break
    if paused_sent and not (ctrl and ctrl.get("pause")):
        last_emit_msg = "继续下载…"
        emit(state="download", pct=pct, paused=False, message=last_emit_msg)
    for t in ths:
        t.join(timeout=3)

    if state["cancel"]:
        return "cancelled"
    try:
        ok = (state["segs"] == workers and not state["fail"]
              and os.path.getsize(path) == total)
    except OSError:
        ok = False
    return "ok" if ok else "failed"


def run_import(
    version: Dict[str, Any],
    meta: Dict[str, Any],
    code: str,
    category: str,
    progress: Callable[[Dict[str, Any]], None] | None = None,
    ctrl: Dict[str, Any] | None = None,
    triggers: list | None = None,
) -> Dict[str, Any]:
    """真正执行：下载模型 + 封面 + 写卡片。ctrl 里放 pause / cancel 两个开关。"""
    def emit(**kw):
        if progress:
            progress(kw)

    def _pause_wait(pct: float = 0.0, received: int = 0, total: int = 0) -> None:
        if not ctrl or not ctrl.get("pause"):
            return
        emit(state="paused", pct=pct, message="暂停中…", paused=True,
             received=received, total=total)
        while ctrl.get("pause") and not ctrl.get("cancel"):
            time.sleep(0.25)
        if not ctrl.get("cancel"):
            emit(state="download", pct=pct, message="继续下载…", paused=False,
                 received=received, total=total)

    def _cancelled() -> bool:
        return bool(ctrl and ctrl.get("cancel"))

    code = _safe_filename(code)
    ext = ".safetensors"
    src_name = ""
    dl = ""
    for f in version.get("files") or []:
        if f.get("download_url"):
            dl = f["download_url"]
            src_name = f.get("name") or ""
            if str(f.get("name") or "").lower().endswith(".safetensors"):
                break
    if not dl:
        raise RuntimeError("这个版本没有可下载的模型文件")
    check_download_url(dl, "下载地址")
    avail = str(version.get("availability") or "")
    if avail and avail.lower() not in ("public", ""):
        ends = str(version.get("early_access_ends") or "")[:10]
        raise RuntimeError(
            f"该版本当前不可公开下载（{avail}，早期访问{('结束于 ' + ends) if ends else ''}）。"
            "脚本不会自动扣 Buzz，请等开放或手动处理。"
        )
    if not str(src_name).lower().endswith(".safetensors"):
        ext = os.path.splitext(src_name)[1] or ".safetensors"
        if ext.lower() != ".safetensors":
            raise RuntimeError(f"暂只支持 safetensors，这个文件是 {ext}")

    os.makedirs(LORA_DIR, exist_ok=True)
    target = _unique_target(LORA_DIR, code, ext)
    part = target + ".part"
    save_name = os.path.basename(target)

    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Referer": "https://civitai.com/"})
    key = str(_read_config().get("api_key") or "").strip()
    headers = {"Authorization": f"Bearer {key}"} if key else {}

    emit(state="download", pct=0, message="正在连接下载地址…")
    # 1) 用非浏览器 UA + Accept: json 请求：Civitai 才会回 JSON 错误原因（用浏览器 UA 会被重定向成模型页 HTML，看不出为什么失败）
    # 2) 先不跟重定向，把 civitai 的 307 和后面 CDN 的大文件分开处理：CDN 走分段并发，国内单线程常被压到 0.1MB/s
    hdrs = dict(headers)
    hdrs["Accept"] = "application/json"
    hdrs["User-Agent"] = API_UA

    with s.get(dl, proxies=_proxies(), timeout=(12, 30), stream=True, headers=hdrs,
               allow_redirects=False) as r0:
        status0 = r0.status_code
        ctype0 = (r0.headers.get("content-type") or "").lower()
        loc = r0.headers.get("location") or ""
        length0 = int(r0.headers.get("content-length") or 0)
        detail0 = ""
        if status0 not in (200, 206):
            try:
                body = r0.json()
                detail0 = str(body.get("message") or body.get("error") or "")[:200]
            except Exception:
                detail0 = ""

    if status0 in (401, 403):
        if "early access" in detail0.lower():
            raise RuntimeError(
                "这个版本在作者设置的早期访问期内（Early Access），Civitai 只认 Buzz 解锁，"
                "API Key 也绕不过去。脚本不会自动扣 Buzz：等它转公开，"
                "或者你在网页里用 Buzz 解锁后再导。"
            )
        raise RuntimeError(
            f"Civitai 拒绝下载（HTTP {status0}{'：' + detail0 if detail0 else ''}）"
            + ("。密钥无效或权限不够，请检查 API Key。" if status0 == 401
               else "。可能是 Buzz 付费、登录墙或条款同意限制。")
        )
    if status0 not in (200, 206) and not (300 <= status0 < 400 and loc):
        raise RuntimeError(f"下载失败：HTTP {status0}" + (f"（{detail0}）" if detail0 else ""))
    if status0 in (200, 206) and "text/html" in ctype0:
        raise RuntimeError(
            ("下载地址返回的是网页而不是模型文件：通常是 Buzz 付费限制或需要同意条款。"
             "已经带上 API Key 还这样，说明密钥解决不了，脚本也不会自动扣费。")
            if key else
            ("这个模型需要登录或付费（Buzz）才能下载，脚本不会自动扣费。"
             "请先在浏览器里手动下载，或填入 Civitai API Key 后重试。")
        )

    file_url = urljoin(dl, loc) if loc else dl
    # Civitai 307 指向的 CDN 也必须过白名单；不认识的域名直接拒绝并记事件
    check_download_url(file_url, "下载重定向")
    total = length0 if status0 in (200, 206) else 0
    if not total:
        total = _remote_size(file_url, API_UA)

    status = "failed"
    if total >= 8 * 1024 * 1024:
        emit(state="download", pct=0, message=f"正在分段并发下载（{total/1e6:.1f} MB）…")
        status = _parallel_download(file_url, part, total, API_UA, emit, ctrl=ctrl)
        if status == "cancelled":
            if os.path.exists(part):
                os.remove(part)
            raise ImportCancelled("已取消下载，临时文件已清理")
        if status != "ok":
            emit(state="download", pct=0, message="分段下载没成功，改单线程重试…")
            if os.path.exists(part):
                try:
                    os.remove(part)
                except OSError:
                    pass

    if status != "ok":
        with _get_following_allowed(file_url, proxies=_proxies(), timeout=(12, 45), stream=True,
                                    headers={"User-Agent": API_UA, "Referer": "https://civitai.com/"},
                                    stage="单线程下载") as r:
            ctype = (r.headers.get("content-type") or "").lower()
            if "text/html" in ctype:
                raise RuntimeError("下载地址返回的是网页而不是模型文件（大概是 Buzz / 登录墙）。")
            total = int(r.headers.get("content-length") or 0) or total
            done = 0
            started = time.time()
            last_emit = 0.0
            sp_t0 = started
            sp_base = 0
            cancelled = False
            with open(part, "wb") as f:
                for chunk in r.iter_content(1024 * 1024):
                    if _cancelled():
                        cancelled = True
                        break
                    if not chunk:
                        continue
                    _pause_wait(round(done / total * 100, 1) if total else 0, done, total)
                    f.write(chunk)
                    done += len(chunk)
                    now = time.time()
                    if now - last_emit > 0.6:
                        pct = round(done / total * 100, 1) if total else 0
                        speed = (done - sp_base) / max(now - sp_t0, 0.2) / 1e6
                        sp_t0, sp_base = now, done
                        emit(state="download", pct=pct, speed=round(speed, 2),
                             message=f"{done/1e6:.1f}/{total/1e6:.1f} MB　{speed:.1f} MB/s",
                             received=done, total=total)
                        last_emit = now
            if cancelled:
                if os.path.exists(part):
                    os.remove(part)
                raise ImportCancelled("已取消下载，临时文件已清理")
    if _cancelled():
        if os.path.exists(part):
            os.remove(part)
        raise ImportCancelled("已取消下载，临时文件已清理")
    if total and os.path.getsize(part) != total:
        raise RuntimeError(f"下载不完整：{os.path.getsize(part)}/{total} 字节")
    ok, why = valid_safetensors(part)
    if not ok:
        os.remove(part) if os.path.exists(part) else None
        raise RuntimeError(f"文件校验失败（{why}），可能不是有效的 safetensors")
    os.replace(part, target)
    emit(state="cover", pct=100, message="模型已下载，正在保存封面…")

    # 封面
    cover_name = ""
    cover_url = str(version.get("cover") or "")
    if cover_url:
        try:
            check_download_url(cover_url, "封面下载")
            os.makedirs(LORA_COVER_DIR, exist_ok=True)
            with _get_following_allowed(cover_url, proxies=_proxies(), timeout=60, stream=False,
                                        stage="封面下载") as cr:
                if cr.status_code == 200:
                    raw = cr.content
                    if len(raw) <= 12 * 1024 * 1024:
                        stem = _safe_filename(code)[:60]
                        # 带生成信息的封面原样存，没有的自动压缩（长边 1400、JPEG 88）
                        prepared = _cover.prepare_cover(raw, stem)
                        for old in os.listdir(LORA_COVER_DIR):
                            if os.path.splitext(old)[0] == stem:
                                try:
                                    os.remove(os.path.join(LORA_COVER_DIR, old))
                                except OSError:
                                    pass
                        cover_name = stem + prepared["ext"]
                        with open(os.path.join(LORA_COVER_DIR, cover_name), "wb") as f:
                            f.write(prepared["data"])
        except Exception:
            cover_name = ""

    # 卡片
    cards = _read_cards()
    # 触发词：导入弹层里手动加过的优先，没加就用 Civitai 标注的作者词
    user_triggers = []
    for it in (triggers or []):
        if isinstance(it, dict):
            text = str(it.get("text") or "").strip()
            note = str(it.get("note") or "").strip()
        else:
            text, note = str(it or "").strip(), ""
        if text:
            user_triggers.append({"text": text, "note": note})
    if not user_triggers:
        for w in (version.get("trained_words") or []):
            w = str(w).strip().strip(",")
            if w:
                user_triggers.append({"text": w, "note": ""})
    cards.setdefault("loras", {})[save_name] = {
        "code": os.path.splitext(save_name)[0],
        "cover": cover_name,
        "category": category or meta.get("suggest_category") or "功能",
        "base_family": version.get("family") or "",
        "base_label": version.get("family_label") or "",
        "origin_name": version.get("origin_name") or "-",
        "source_url": meta.get("source_url") or "",
        "license": version.get("license") or "",
        "license_level": version.get("license_level") or "unchecked",
        "trigger": user_triggers[0]["text"] if user_triggers else "",
        "triggers": user_triggers,
        "weight_tip": "",
        "usage": meta.get("description") or "",
        "version_id": version.get("version_id") or "",
    }
    _write_cards(cards)
    emit(state="done", pct=100,
         message=f"已入库：{save_name}" + ("" if cover_name else "（封面没抓到，可手动设置）"),
         file=save_name, cover=cover_name, size_mb=round(os.path.getsize(target) / 1024 / 1024, 1))
    return {"file": save_name, "cover": cover_name, "path": target}


# ---------------------------------------------------------------- 任务队列
_JOBS: Dict[str, Dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
_CTRL: Dict[str, Dict[str, bool]] = {}


class ImportCancelled(Exception):
    """用户点了「取消下载」。"""


def start_job(payload: Dict[str, Any]) -> str:
    job_id = f"imp_{int(time.time()*1000)}_{os.urandom(3).hex()}"
    state: Dict[str, Any] = {"state": "queued", "pct": 0, "speed": 0,
                             "message": "排队中…", "started": time.time(),
                             "job_id": job_id, "paused": False}
    ctrl = {"pause": False, "cancel": False}
    with _JOBS_LOCK:
        _JOBS[job_id] = state
        _CTRL[job_id] = ctrl

    def worker():
        try:
            run_import(
                payload["version"], payload["meta"],
                payload.get("code") or "", payload.get("category") or "",
                progress=lambda kw: state.update(kw),
                ctrl=ctrl,
                triggers=payload.get("triggers") or [],
            )
        except ImportCancelled as e:
            state.update(state="cancelled", pct=0, speed=0, paused=False, message=str(e))
        except Exception as e:
            state.update(state="error", message=str(e))
        finally:
            state["ended"] = time.time()

    threading.Thread(target=worker, daemon=True).start()
    return job_id


def control_job(job_id: str, action: str) -> Dict[str, Any]:
    """pause / resume / cancel。取消只对下载阶段生效，进度状态里会回 cancelled。"""
    with _JOBS_LOCK:
        st = _JOBS.get(job_id)
        ctrl = _CTRL.get(job_id)
    if st is None or ctrl is None:
        return {"ok": False, "error": "任务不存在或已过期"}
    if action == "pause":
        ctrl["pause"] = True
        st.update(paused=True)
        # 卡在建立连接时 worker 还没走到检查点，先把文案改掉，避免按钮变了、提示还是「正在连接」
        if st.get("state") in ("queued", "download"):
            st.update(message="暂停中…")
    elif action == "resume":
        ctrl["pause"] = False
        st.update(paused=False)
    elif action == "cancel":
        ctrl["cancel"] = True
        ctrl["pause"] = False
        # 网络卡住时 worker 还要等超时才退出，先把提示改掉，别让人以为按了没反应
        if st.get("state") in ("queued", "download", "cover", "paused"):
            st.update(state="download", message="正在取消…", paused=False)
    else:
        return {"ok": False, "error": "action 只能是 pause / resume / cancel"}
    return {"ok": True, "action": action, "paused": bool(ctrl.get("pause")),
            "cancelling": bool(ctrl.get("cancel")), "state": st.get("state")}


def job_state(job_id: str) -> Dict[str, Any]:
    with _JOBS_LOCK:
        return dict(_JOBS.get(job_id) or {"state": "missing", "message": "任务不存在或已过期"})
