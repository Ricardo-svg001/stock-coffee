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


def test_uno_page_served_at_uno():
    for path in ("/uno", "/uno/"):
        resp = _get(path)
        assert resp.status_code == 200, path
        assert resp.headers["Content-Type"].startswith("text/html")
        html = resp.get_data(as_text=True)
        assert "<title>UNO 牌桌｜Stock Coffee</title>" in html
        assert 'rel="canonical" href="https://stock-coffee.com/uno"' in html
        assert '<a href="/" class="home-link">' in html
        assert "<!--home-->" not in html
        assert 'window.SC_HOME="/"' in html


def test_uno_page_not_long_cached():
    assert _get("/uno").headers.get("Cache-Control") == "no-cache"


def test_uno_page_has_menu_and_themes():
    html = _get("/uno").get_data(as_text=True)
    for menu_id in ("m-new", "m-rules", "m-bg", "m-exit"):
        assert f'id="{menu_id}"' in html
    for theme in ("boardgame", "beach", "market", "river"):
        assert f"{theme}:{{" in html


def test_uno_assets_exist():
    root = gateway.ROOT / "static"
    for key in ("yq", "sh", "wu", "hao", "zheng", "kai", "mom", "mc_m", "mc_f"):
        assert (root / "uno" / "img" / f"{key}.webp").is_file(), key
        assert f"/static/uno/img/{key}.webp" in (root / "uno.html").read_text(encoding="utf-8")
    for bg in ("b_market", "b_river"):
        assert (root / "story" / "img" / f"{bg}.webp").is_file(), bg


def test_landing_links_to_uno():
    html = (gateway.ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    links = html[html.index('<div class="landing-links">'):]
    links = links[:links.index("</div>")]
    assert 'href="/uno"' in links
