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


def test_game_page_enables_site_online_mode():
    html = _get("/game").get_data(as_text=True)
    # 本站用 HTTP 輪詢房間中繼（game_rooms.py）；頁面要注入 API 位置才會顯示「建立線上房間」。
    assert '<script>window.SC_GAME_API="/api/game";</script>' in html
    assert "function httpRooms(base)" in html
    assert 'id="ruleNet"' in html


def test_game_page_not_long_cached():
    resp = _get("/game")
    assert resp.headers.get("Cache-Control") == "no-cache"


def test_landing_links_to_game():
    html = (gateway.ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    assert 'class="landing-game" href="/game"' in html
    assert "股市大富翁" in html
    # 入口放在登陸舞台的帳號區內，不可用 fixed 定位蓋住市場頁。
    css = html[html.index(".landing-account .landing-game {"):html.index(".landing-account-status {")]
    assert "position: fixed" not in css


def test_game_popups_wait_twenty_seconds():
    html = _get("/game").get_data(as_text=True)
    assert "const POPUP_SEC=20;" in html
    assert "知道了（${n}）" in html


def test_game_has_desktop_layout():
    html = _get("/game").get_data(as_text=True)
    # 電腦版：棋盤依視窗高度放大置左、操作面板放右側，不可退回只有 540px 的手機欄寬。
    css = html[html.index("@media (min-width:1024px){"):html.index("</style>")]
    assert ".wrap{max-width:1440px" in html
    assert "#game:not([hidden]){--bs:" in css and "100vh" in css
    assert "grid-template-columns:var(--bs) minmax(380px,1fr)" in css
    assert "position:sticky" in css


def test_lobby_collects_name_length_and_ai_type():
    html = _get("/game").get_data(as_text=True)
    assert 'id="nm"' in html and "setName(this.value)" in html          # 玩家名稱
    assert "兩年・24 回合" in html and 'aria-label="遊戲年限"' in html      # 遊戲年限
    assert "電腦・${STY[k].n}" in html and "真人・同機輪流" in html       # 每個座位的 AI 類型
    assert "找一張空位，一起開局" in html and "/rooms'" in html            # 公開房間列表
    assert '<a href="/" class="nav-btn">' in html                          # 回咖啡館


def test_strategy_cards_have_hover_tilt_and_shine():
    html = _get("/game").get_data(as_text=True)
    assert 'class="gc-shine"' in html
    assert ".gcard:hover .gc-shine" in html and "@keyframes sweep" in html
    assert "addEventListener('pointermove'" in html
    # 減少動態效果時關閉傾斜與掃光
    assert "prefers-reduced-motion: reduce" in html
