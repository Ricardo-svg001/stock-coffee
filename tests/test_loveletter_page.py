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


def test_loveletter_page_served():
    for path in ("/loveletter", "/loveletter/"):
        resp = _get(path)
        assert resp.status_code == 200, path
        html = resp.get_data(as_text=True)
        assert "<title>情書｜Stock Coffee</title>" in html
        assert 'rel="canonical" href="https://stock-coffee.com/loveletter"' in html
        assert '<a href="/" class="home-link">' in html
        assert "<!--home-->" not in html
    assert _get("/loveletter").headers.get("Cache-Control") == "no-cache"


def test_loveletter_online_and_menu():
    html = _get("/loveletter").get_data(as_text=True)
    assert 'window.SC_GAME_API="/api/game"' in html
    assert "key:'llt'" in html
    assert "netAutoJoin()" in html
    for menu_id in ("m-new", "m-rules", "m-bg", "m-exit"):
        assert f'id="{menu_id}"' in html


def test_loveletter_cards_and_editions():
    html = _get("/loveletter").get_data(as_text=True)
    root = gateway.ROOT / "static" / "loveletter"
    # 經典版 1–8，2019 新版另有間諜（10）與宰相（11）
    for k in (1, 2, 3, 4, 5, 6, 7, 8, 10, 11):
        assert (root / f"{k}.webp").is_file(), k
        assert f"/static/loveletter/{k}.webp" in html
    assert "classic:{" in html and "y2019:{" in html
    assert "間諜" in html and "宰相" in html
    # 2019 新版最多 6 人
    assert "goal:{2:6,3:5,4:4,5:3,6:3}" in html


def test_landing_links_to_loveletter():
    html = (gateway.ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    assert 'href="/loveletter"' in html
