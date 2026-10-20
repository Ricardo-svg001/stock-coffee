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


def test_daytrade_page_served():
    for path in ("/daytrade", "/daytrade/"):
        resp = _get(path)
        assert resp.status_code == 200, path
        assert resp.headers["Content-Type"].startswith("text/html")
        html = resp.get_data(as_text=True)
        assert "<title>當沖模擬器｜Stock Coffee</title>" in html
        assert 'rel="canonical" href="https://stock-coffee.com/daytrade"' in html
        assert '<a href="/" class="home-link">' in html
        assert "<!--home-->" not in html
        # 先設定再開盤：設定畫面、盤面、外匯教學都在
        assert 'id="setup"' in html and 'id="game"' in html and 'id="tut"' in html


def test_daytrade_page_not_long_cached():
    assert _get("/daytrade").headers.get("Cache-Control") == "no-cache"


def test_daytrade_rules_present():
    html = _get("/daytrade").get_data(as_text=True)
    assert "DT_TAX=0.0015" in html          # 現股當沖證交稅
    assert "FUT_TAX=0.00002" in html        # 期交稅十萬分之二
    assert "USDTWD:{" in html               # 美元／台幣
    assert "GBPUSD" not in html


def test_daytrade_multi_instrument_board():
    html = _get("/daytrade").get_data(as_text=True)
    # 下方五鍵導覽：觀察清單、下單、持倉、帳戶、新聞
    for pane in ("watch", "trade", "pos", "acct", "news"):
        assert f'data-pane="{pane}"' in html
    # 股票 5 產業 × 2 檔
    assert html.count("['SC") == 10
    # 期貨含電子期、金融期（期交所 2026/8/12 保證金）
    assert "TE:{name:'電子期貨'" in html and "im:978000" in html
    assert "TF:{name:'金融期貨'" in html and "im:158000" in html
    # 新聞涵蓋債券、利率、原物料
    for cat in ("cat:'債券'", "cat:'利率'", "cat:'原物料'"):
        assert cat in html
    # 各市場下單介面：委託條件、開平倉、外匯停損停利
    assert "['ROD','ROD'],['IOC','IOC'],['FOK','FOK']" in html
    assert "['AUTO','自動'],['OPEN','新倉'],['CLOSE','平倉']" in html
    assert 'id="f_sl"' in html and 'id="f_tp"' in html


def test_landing_links_to_daytrade():
    html = (gateway.ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    links = html[html.index('<div class="landing-links">'):]
    links = links[:links.index("</div>")]
    assert 'class="landing-game" href="/daytrade"' in links
    assert "當沖模擬器" in links


def test_daytrade_random_temper_and_black_swan():
    html = _get("/daytrade").get_data(as_text=True)
    # 每個市場都有「隨機」盤勢，期貨預設隨機，收盤才揭曉
    assert html.count("random:{label:'隨機',random:true") == 3
    assert "fut:{contract:'MTX',dayTrade:true,temper:'random'}" in html
    assert "收盤揭曉" in html
    # 黑天鵝：盤中隨機時間、分段（急殺→續跌→可能反彈），崩跌時掛單變薄
    assert "n.legs=" in html and "spr:6,dur:1500" in html
    # 昨日尾盤波動排除跳動，不會提前反映黑天鵝
    assert "去掉最大的 20%" in html
