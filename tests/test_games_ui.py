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


def test_mobile_lobby_is_split_into_tabs():
    # 根本原因：大廳一頁塞進人數、座位、規則、牌組、背景與連線，手機頁面太長得用力下滑。
    js = (ROOT / "static" / "games-lobby.js").read_text(encoding="utf-8")
    for label in ("玩家", "規則", "背景", "連線"):
        assert f"label: '{label}'" in js, label
    # 遊戲改設定會用 innerHTML 重繪大廳，分頁要在重繪後重新套用
    assert "new MutationObserver(run).observe(app, { childList: true });" in js
    assert "button[data-n]" in js  # 玩家人數歸在「玩家」分頁
    assert '.setup[data-lobby-step="players"]>[data-step]:not([data-step="players"])' in CSS
    assert "@media (min-width:960px){.lobby-tabs{display:none}}" in CSS


def test_card_tables_load_lobby_tabs_script():
    client = _client()
    for game in CARD_TABLES:
        html = client.get(f"/{game}").get_data(as_text=True)
        assert '<script src="/static/games-lobby.js?v=' in html, game
        assert html.index('/static/games-lobby.js') > html.index('id="app"'), game
