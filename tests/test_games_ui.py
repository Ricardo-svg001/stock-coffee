"""牌桌遊戲共用外框：gateway 注入 static/games-ui.css，並修正手機大幅滑動時的破版。"""
import os
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "static" / "games-ui.css").read_text(encoding="utf-8")
GAME = (ROOT / "static" / "game.html").read_text(encoding="utf-8")
CARD_TABLES = ("uno", "rummi", "dominion", "joraku", "loveletter")


def _client():
    os.environ.setdefault("ENABLE_PREFETCH", "0")
    os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
    try:
        import holidays  # noqa: F401
    except ModuleNotFoundError:
        sys.modules["holidays"] = types.SimpleNamespace(country_holidays=lambda *a, **k: {})
    from werkzeug.test import Client
    import app as gateway
    return Client(gateway.app)


def test_card_tables_load_shared_games_css_after_their_own_styles():
    client = _client()
    for game in CARD_TABLES:
        html = client.get(f"/{game}").get_data(as_text=True)
        link = '<link rel="stylesheet" href="/static/games-ui.css?v='
        assert link in html, game
        # 排在遊戲內嵌樣式之後，才蓋得過同名規則
        assert html.rindex("</style>", 0, html.index("</head>")) < html.index(link), game


def test_scroll_break_fixes():
    # 回彈不露白底、背景不隨網址列收放跳動、觸控裝置不在固定背景上做即時模糊
    assert "html{background:var(--felt);overscroll-behavior-y:none}" in CSS
    assert "height:100lvh" in CSS
    assert "@media (pointer:coarse)" in CSS
    assert "backdrop-filter:none!important" in CSS
    # 大富翁棋盤用 svh，背景在觸控裝置不再 fixed
    assert "--bs:calc(100svh - 12px)" in GAME
    assert GAME.index("--bs:calc(100dvh - 12px)") < GAME.index("--bs:calc(100svh - 12px)")
    assert "@media (pointer:coarse){body{background-attachment:scroll}}" in GAME


def test_avatar_span_keeps_its_size():
    # 肖像是 <span>：沒有 display 時在按鈕裡寬高失效，被擠成 4px
    assert ".av{display:inline-block;vertical-align:middle}" in CSS


def test_lobby_two_columns_on_desktop_and_sticky_start_on_mobile():
    assert "@media (min-width:960px)" in CSS
    assert ".setup>div:has(>.seats){grid-column:1;grid-row:span 3;order:2}" in CSS
    assert ".setup>.row{\n  position:sticky;bottom:0" in CSS
