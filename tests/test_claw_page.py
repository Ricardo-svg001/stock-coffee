import os
import re
import sys
import types

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

from werkzeug.test import Client

import app as gateway


def _get(path):
    return Client(gateway.app).get(path)


def test_claw_page_served():
    for path in ("/claw", "/claw/"):
        resp = _get(path)
        assert resp.status_code == 200, path
        assert resp.headers["Content-Type"].startswith("text/html")
        html = resp.get_data(as_text=True)
        assert "<title>娃娃機模擬器｜Stock Coffee</title>" in html
        assert 'rel="canonical" href="https://stock-coffee.com/claw"' in html
        assert '<meta property="og:title" content="娃娃機模擬器">' in html
        assert '<a href="/" class="home-link">' in html
        assert "<!--home-->" not in html
        # 選單、HUD、控制台面板都在
        assert 'id="menu"' in html and 'id="hud"' in html and 'id="panel"' in html


def test_claw_page_loads_self_hosted_bundle():
    html = _get("/claw").get_data(as_text=True)
    # 程式打包成單一檔、由本站提供；不再用 importmap / modulepreload 從 CDN 拼模組
    assert "__CLAW_BUNDLE__" not in html and "__CLAW_BUNDLE_BYTES__" not in html
    assert "importmap" not in html and "modulepreload" not in html
    assert "cdn.jsdelivr.net" not in html
    m = re.search(r"var url='(/static/claw/claw\.[0-9a-f]+\.js)',total=(\d+);", html)
    assert m, "bundle url missing"
    resp = _get(m.group(1))
    assert resp.status_code == 200
    assert "javascript" in resp.headers["Content-Type"]
    assert "immutable" in resp.headers["Cache-Control"]
    assert int(m.group(2)) == len(resp.get_data())
    # 進度條與米色主題
    assert 'id="loadBar"' in html and "__clawProgress" in html
    assert "html.sc-light{" in html and "sc_theme" in html
    # 下載前先檢查 WebGL；無法建立時顯示操作說明，而不是原始錯誤
    assert "getContext('webgl2')" in html and "使用圖形加速功能" in html


def test_claw_page_not_long_cached():
    assert _get("/claw").headers.get("Cache-Control") == "no-cache"


def test_claw_machines_and_owner_presets():
    html = _get("/claw").get_data(as_text=True)
    assert "一鍵擺好槍口" in html
    url = re.search(r"var url='(/static/claw/claw\.[0-9a-f]+\.js)'", html).group(1)
    js = _get(url).get_data(as_text=True)
    for name in ("零食場", "選物場", "兌換場", "佛心台主", "一般難度", "黑心台主"):
        assert name in js, name


def test_landing_links_to_claw():
    html = (gateway.ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    links = html[html.index('<div class="landing-links">'):]
    links = links[:links.index("</div>")]
    assert 'class="landing-game" href="/claw"' in links
    assert "娃娃機模擬器" in links
