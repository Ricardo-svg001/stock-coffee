import os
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


def test_panda_page_served_at_panda():
    for path in ("/panda", "/panda/"):
        resp = _get(path)
        assert resp.status_code == 200, path
        assert resp.headers["Content-Type"].startswith("text/html")
        html = resp.get_data(as_text=True)
        assert "<title>熊貓樂園｜Stock Coffee</title>" in html
        assert 'rel="canonical" href="https://stock-coffee.com/panda"' in html
        assert '<a href="/" class="home-link">' in html
        assert "<!--home-->" not in html
        assert '<canvas id="c"></canvas>' in html


def test_panda_page_not_long_cached():
    assert _get("/panda").headers.get("Cache-Control") == "no-cache"


def test_panda_page_is_self_contained():
    html = (gateway.ROOT / "static" / "panda.html").read_text(encoding="utf-8")
    # 單一 HTML：不載入外部腳本、樣式或圖片素材
    assert "<script src=" not in html
    assert "<link rel=\"stylesheet\"" not in html
    assert "<img" not in html
    # 三首背景音樂、計時、商店與糧食槽都在頁面內
    for name in ("午後咖啡", "竹林小雨", "星空夜盤"):
        assert name in html
    assert 'id="hTime"' in html
    assert 'id="bShop"' in html and 'id="bStore"' in html and 'id="bPour"' in html


def test_landing_links_to_panda():
    html = (gateway.ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    links = html[html.index('<div class="landing-links">'):]
    links = links[:links.index("</div>")]
    assert 'class="landing-game" href="/panda"' in links
    assert "熊貓樂園" in links
