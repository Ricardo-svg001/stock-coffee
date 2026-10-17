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


def test_game_page_served_at_game():
    for path in ("/game", "/game/"):
        resp = _get(path)
        assert resp.status_code == 200, path
        assert resp.headers["Content-Type"].startswith("text/html")
        html = resp.get_data(as_text=True)
        assert "<title>股市大富翁｜Stock Coffee</title>" in html
        assert 'rel="canonical" href="https://stock-coffee.com/game"' in html
        assert 'href="/"' in html  # 回咖啡館首頁
        assert 'id="board"' in html


def test_game_page_hides_claude_only_online_mode():
    html = _get("/game").get_data(as_text=True)
    # 線上對戰依賴 claude.ai 的即時房間；在自架網站上沒有 window.claude 時要整段隱藏。
    assert "if(!(typeof window!=='undefined'&&window.claude&&window.claude.use))return '';" in html
    assert 'id="ruleNet"' in html


def test_game_page_not_long_cached():
    resp = _get("/game")
    assert resp.headers.get("Cache-Control") == "no-cache"
