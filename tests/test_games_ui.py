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


def test_board_games_get_low_volume_background_music():
    js = (ROOT / "static" / "games-music.js").read_text(encoding="utf-8")
    # 兩首原創、Web Audio 即時合成，不載入音檔
    assert "咖啡館小步舞" in js and "午後跳跳糖" in js
    assert ".mp3" not in js and ".ogg" not in js and "new Audio(" not in js
    # 預設開啟、小音量；第一次互動才出聲（瀏覽器規定），分頁在背景時暫停
    assert "var cfg = { on: true, vol: 0.35, track: 'mix' };" in js
    assert "addEventListener('pointerdown', firstGesture, true);" in js
    assert "visibilitychange" in js
    client = _client()
    for game in CARD_TABLES + ("game",):
        html = client.get(f"/{game}").get_data(as_text=True)
        assert '<script src="/static/games-music.js?v=' in html, game


def test_love_letter_discard_pile_pace_and_easier_ai():
    ll = (ROOT / "static" / "loveletter.html").read_text(encoding="utf-8")
    # 棄牌堆：中央可點開，查看時遊戲暫停（pause() 會等 S.modal 關掉）
    assert 'id="openDisc"' in ll
    assert "if(S.modal==='disc'&&S.players.length)return discModalHTML();" in ll
    assert "if(b.id==='openDisc'){openModal('disc');return;}" in ll
    assert "while(S.modal){await wait(200);chk(tok);}" in ll
    # 節奏放慢
    assert "const PACE={roundStart:1500,draw:1100,think:1500,afterPlay:1900,reveal:1200};" in ll
    assert "else{await pause(PACE.think);a=aiChoose(p);}" in ll
    # 難度下降：只有一半機率利用記住的資訊，衛兵亂猜，選牌更隨機
    assert "const AI_RECALL=.5,AI_NOISE=2.2;" in ll
    assert "g=pickRand(kinds().filter(k=>k!==1))" in ll


def test_card_games_play_in_landscape_on_phones_like_monopoly():
    js = (ROOT / "static" / "games-lobby.js").read_text(encoding="utf-8")
    # 直拿提示與股市大富翁相同的條件（觸控、直向、窄螢幕）
    assert "rot.id = 'scRotate';" in js and "請將手機轉為橫向" in js
    assert "@media (hover:none) and (pointer:coarse) and (orientation:portrait) and (max-width:767px)" in CSS
    # 開始遊戲時在 Android 嘗試全螢幕＋鎖定橫向
    assert "o.lock('landscape')" in js
    # 標記遊戲，讓各遊戲的牌尺寸可以分開調整
    assert "document.documentElement.dataset.game" in js
    # 橫向：固定一個畫面高，靠 #app::before 換欄成左右兩欄，不搬動 DOM
    assert "@media (orientation:landscape) and (max-height:520px)" in CSS
    assert "#app:not(:has(>.setup))::before{content:\"\";order:10;flex-basis:100%;width:0;margin:0}" in CSS
    # :is() 不可夾 ID，否則會蓋過各遊戲的專屬調整
    assert "#tableZone" not in CSS
    for game in ("uno", "loveletter", "joraku", "dominion"):
        assert f'html[data-game="{game}"]' in CSS, game


def test_music_has_two_original_pop_ballad_tracks():
    js = (ROOT / "static" / "games-music.js").read_text(encoding="utf-8")
    # 抖音風流行抒情：中速、鋼琴／鐘琴旋律＋鋪底＋輕電子鼓；旋律原創，仍不載入任何音檔
    for name in ("晚風便利店", "雨後的公車站"):
        assert name in js, name
    assert "name: '晚風便利店', bpm: 88" in js and "name: '雨後的公車站', bpm: 92" in js
    assert "lead: 'piano', pad: true, drums: 'pop'" in js
    assert "lead: 'bell', pad: true, drums: 'halftime'" in js
    assert "var ORDER = ['a', 'b', 'c', 'd'];" in js
    assert 'data-track="c"' in js and 'data-track="d"' in js and "全部輪播" in js
    assert ".mp3" not in js and "youtube" not in js.lower()
