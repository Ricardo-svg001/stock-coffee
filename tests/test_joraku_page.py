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


def test_joraku_page_served():
    for path in ("/joraku", "/joraku/"):
        resp = _get(path)
        assert resp.status_code == 200, path
        html = resp.get_data(as_text=True)
        assert "<title>上洛｜Stock Coffee</title>" in html
        assert 'rel="canonical" href="https://stock-coffee.com/joraku"' in html
        assert '<a href="/" class="home-link">' in html
        assert "<!--home-->" not in html
    assert _get("/joraku").headers.get("Cache-Control") == "no-cache"


def test_joraku_online_and_menu():
    html = _get("/joraku").get_data(as_text=True)
    assert 'window.SC_GAME_API="/api/game"' in html
    assert "key:'jrk'" in html
    assert "netAutoJoin()" in html
    for menu_id in ("m-new", "m-rules", "m-bg", "m-exit"):
        assert f'id="{menu_id}"' in html


def test_joraku_map_and_rules():
    html = _get("/joraku").get_data(as_text=True)
    root = gateway.ROOT / "static" / "joraku"
    for name in ("map_desk.webp", "map_mobile.webp"):
        assert (root / name).is_file(), name
        assert f"/static/joraku/{name}" in html
    # 原版計分：京都第三輪第一名 15 分；變體規則 6 張
    assert "[[0,0,0],[4,2,0],[15,10,5]]" in html
    assert html.count("{id:") >= 6 and "疾風行軍" in html
    # 遠江（5）與信濃（6）相鄰
    assert "[5,6]" in html


def test_landing_links_to_joraku():
    html = (gateway.ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    assert 'href="/joraku"' in html
