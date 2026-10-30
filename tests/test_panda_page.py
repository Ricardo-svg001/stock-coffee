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


def test_panda_serves_v2_game():
    for path in ("/panda", "/panda/"):
        resp = _get(path)
        assert resp.status_code == 200, path
        assert resp.headers["Content-Type"].startswith("text/html")
        html = resp.get_data(as_text=True)
        assert "<title>熊貓樂園｜Stock Coffee</title>" in html
        assert 'rel="canonical" href="https://stock-coffee.com/panda"' in html
        assert 'src="/panda/assets/index-' in html
        assert resp.headers.get("X-Robots-Tag") is None


def test_panda_classic_kept_at_classic():
    for path in ("/panda/classic", "/panda/classic/"):
        resp = _get(path)
        assert resp.status_code == 200, path
        html = resp.get_data(as_text=True)
        assert '<canvas id="c"></canvas>' in html
        assert "<title>熊貓樂園 原版｜Stock Coffee</title>" in html
        assert 'rel="canonical" href="https://stock-coffee.com/panda/classic"' in html
        assert '<a href="/panda" class="home-link">' in html
        assert "<!--home-->" not in html


def test_panda_page_not_cached():
    assert _get("/panda").headers.get("Cache-Control") == "no-store, max-age=0"
    assert _get("/panda/classic").headers.get("Cache-Control") == "no-store, max-age=0"


def test_panda_boot_purges_caches_then_loads_hq_assets():
    html = (gateway.ROOT / "static" / "panda.html").read_text(encoding="utf-8")
    boot = html[html.index("async function boot()"):]
    boot = boot[:boot.index("\n}\n")]
    # 進入頁面先清掉動畫幀與圖片快取
    assert boot.index("dropMemoryCaches()") < boot.index("neededRes()")
    assert "purgeBrowserCaches()" in boot
    for cache in ("pandaCache.clear()", "emojiCache.clear()", "bubbleCache"):
        assert cache in html[html.index("function dropMemoryCaches"):html.index("async function purgeBrowserCaches")]
    # 只刪熊貓自己的快取，不動全站 service worker 與存檔
    purge = html[html.index("async function purgeBrowserCaches"):]
    purge = purge[:purge.index("\n}\n")]
    assert "/^panda/i" in purge and "pandaPark.v" in purge
    # 高畫質素材（含熊貓動畫幀預熱）完成、畫出第一張全畫質畫面後才移除載入畫面
    assert "assetSteps({...r,warm:true})" in boot
    assert boot.index("frame(T,0)") < boot.index("classList.add('done')")
    # 開場與換解析度共用同一條素材管線
    assert html.count("buildScene();") == 1
    assert "function setup()" not in html
    assert "e.persisted" in html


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


def _panda_html():
    return (gateway.ROOT / "static" / "panda.html").read_text(encoding="utf-8")


def test_panda_save_waits_for_loaded_game():
    html = _panda_html()
    # 載入中切 App 或離開頁面時，不可把預設狀態（5000 金幣）寫回存檔
    save = html[html.index("function save(){"):]
    save = save[:save.index("\n}\n")]
    assert "!gameLoaded" in save
    assert "loadGame();gameLoaded=true;" in html


def test_panda_moves_save_to_canonical_host():
    html = _panda_html()
    # www 等非正式網址進來時，把存檔帶到正式網址，且只在進度較多時採用
    assert "link[rel=\"canonical\"]" in html and "#import=" in html
    imp = html[html.index("function importSaveFromHash()"):]
    imp = imp[:imp.index("\n}\n")]
    assert "playTime" in imp and "prog(inc)>prog(cur)" in imp
    assert "importSaveFromHash();loadGame();" in html


def test_panda_shows_build_version():
    html = _panda_html()
    assert "const PANDA_BUILD='" in html
    assert "熊貓樂園 版本 ${PANDA_BUILD}" in html


def test_panda_ground_reuses_canvases_and_limits_retries():
    html = _panda_html()
    # 所有 2D context 都經過檢查函式（另一處是包在 try 裡的功能偵測）
    assert html.count("getContext('2d')") == 2
    for fn in ("function ensureCanvas(", "function releaseCanvas(", "function renderFull(",
               "function renderDraft(", "function scheduleFull(", "function trimGroundMemory("):
        assert fn in html
    # 舊的「草稿就每幀重排重繪」寫法不可回來；失敗最多重試 4 次
    assert "if(GLdraft&&!fullPending" not in html
    assert "GQ.attempts>=4" in html
    # iPhone／觸控裝置像素倍率上限 2
    assert "if(IS_IOS||IS_TOUCH)return Math.min(d,2);" in html


def test_panda_next_redirects_to_panda():
    for path in ("/panda/next", "/panda/next/"):
        resp = _get(path)
        assert resp.status_code == 301
        assert resp.headers["Location"].endswith("/panda")


def test_panda_assets_are_hashed_and_long_cached():
    assets = gateway.ROOT / "static" / "panda-next" / "assets"
    name = next(p.name for p in assets.glob("index-*.js"))
    resp = _get(f"/panda/assets/{name}")
    assert resp.status_code == 200
    assert resp.headers["Cache-Control"] == "public, max-age=31536000, immutable"


def test_panda_classic_is_kept_as_reference():
    ref = gateway.ROOT / "games" / "panda-park" / "reference" / "panda-classic.html"
    assert ref.is_file() and "熊貓樂園" in ref.read_text(encoding="utf-8")
