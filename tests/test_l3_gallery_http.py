# -*- coding: utf-8 -*-
"""L3 集成：打 3030 画廊的真实 HTTP。

为什么打真实 HTTP 而不是直接 import server.py：open-webui 那个 venv 没 pip，
ComfyUI 的 python 又没装 fastapi，直接 import 会红。而 3030 是本地常驻服务，
打它的端口反而更接近用户真实路径（含 CORS、来源校验、no-cache 头这些中间件行为）。

服务没开时整组 skip，不产生假红——但会在输出里明确喊出来。
"""
import uuid

import pytest
import requests

BASE = "http://127.0.0.1:3030"
CHAT_ID = "19749673-7c61-4872-a972-47a1237c8706"


@pytest.fixture(scope="module")
def srv():
    """探测 3030 是否在跑。"""
    try:
        r = requests.get(f"{BASE}/api/gallery", params={"chat_id": "probe"}, timeout=3)
    except Exception as e:
        pytest.skip(f"3030 画廊没在跑（{type(e).__name__}），本组跳过")
    assert r.status_code == 200
    return BASE


def test_gallery_shape(srv):
    """右栏数据的结构契约：items 是产物、refs 是参考图，两者必须分开。"""
    r = requests.get(f"{srv}/api/gallery", params={"chat_id": CHAT_ID}, timeout=10)
    assert r.status_code == 200
    j = r.json()
    assert j["chat_id"] == CHAT_ID
    assert isinstance(j["items"], list)
    assert isinstance(j["refs"], list)


def test_gallery_unknown_chat_is_empty(srv):
    """不存在的会话不能炸，也不能返回别人的图。"""
    r = requests.get(f"{srv}/api/gallery", params={"chat_id": str(uuid.uuid4())}, timeout=10)
    assert r.status_code == 200
    j = r.json()
    assert j["items"] == []
    assert j["refs"] == []


def test_gallery_missing_chat_id_is_422(srv):
    """chat_id 是必填，缺了必须被框架挡掉而不是拿空串去查库。"""
    r = requests.get(f"{srv}/api/gallery", timeout=10)
    assert r.status_code == 422


def test_thumb_bogus_id_is_404(srv):
    r = requests.get(f"{srv}/api/thumb", params={"file_id": "no-such-file"}, timeout=10)
    assert r.status_code == 404


@pytest.mark.parametrize("name,kind", [("gallery.js", "javascript"), ("gallery.css", "css")])
def test_static_assets_no_cache(srv, name, kind):
    """前端资源必须 no-cache 直读磁盘，否则改了 js 用户还在跑旧的。"""
    r = requests.get(f"{srv}/{name}", timeout=20)
    assert r.status_code == 200
    cc = r.headers.get("cache-control", "")
    assert "no-store" in cc, f"{name} 的 Cache-Control 不是 no-store：{cc!r}"
    assert len(r.text) > 1000


def test_write_from_foreign_origin_blocked(srv):
    """外站网页不能借用户浏览器调本地维护接口（CSRF）。"""
    r = requests.post(
        f"{srv}/api/__probe_not_exist__",
        json={},
        headers={"Origin": "http://evil.example.com"},
        timeout=10,
    )
    assert r.status_code == 403


def test_write_without_origin_is_passed(srv):
    """本地同源请求（浏览器可能不带 Origin）不能被误杀。

    用不存在的路径探中间件：放行的表现是走到路由层拿到 404/405，
    被拦的表现是 403。
    """
    r = requests.post(f"{srv}/api/__probe_not_exist__", json={}, timeout=10)
    assert r.status_code != 403


def test_write_with_local_origin_is_passed(srv):
    r = requests.post(
        f"{srv}/api/__probe_not_exist__",
        json={},
        headers={"Origin": "http://127.0.0.1:3000"},
        timeout=10,
    )
    assert r.status_code != 403


def test_foreign_host_blocked(srv):
    """防 DNS rebinding：Host 不是本地名一律拒。"""
    r = requests.get(f"{srv}/api/gallery", params={"chat_id": CHAT_ID},
                     headers={"Host": "evil.example.com"}, timeout=10)
    assert r.status_code == 403