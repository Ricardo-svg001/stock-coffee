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


ASSETS = ("daytrade/app.css", "daytrade/core.js", "daytrade/market.js",
          "daytrade/engine.js", "daytrade/real.js", "daytrade/ui.js")


def _src():
    """網頁本體加上拆出去的樣式與程式，規則檢查看整份原始碼。"""
    html = _get("/daytrade").get_data(as_text=True)
    return html + "".join((gateway.ROOT / "static" / a).read_text(encoding="utf-8") for a in ASSETS)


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
    html = _src()
    assert "DT_TAX=0.0015" in html          # 現股當沖證交稅
    assert "FUT_TAX=0.00002" in html        # 期交稅十萬分之二
    assert "USDTWD:{" in html               # 美元／台幣
    assert "GBPUSD" not in html


def test_daytrade_multi_instrument_board():
    html = _src()
    # 下方五鍵導覽：觀察清單、下單、持倉、帳戶、新聞
    for pane in ("watch", "trade", "pos", "acct", "news"):
        assert f'data-pane="{pane}"' in html
    # 股票 10 產業 × 3 檔，觀察清單可搜尋、篩選、自選、排序
    assert html.count("['SC") == 30
    assert 'id="wSearch"' in html and 'id="wSort"' in html and "data-star=" in html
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
    html = _src()
    # 每個市場都有「隨機」盤勢，期貨預設隨機，收盤才揭曉
    assert html.count("random:{label:'隨機',random:true") == 3
    assert "fut:{contract:'MTX',dayTrade:true,temper:'random'}" in html
    assert "收盤揭曉" in html
    # 黑天鵝：盤中隨機時間、分段（急殺→續跌→可能反彈），崩跌時掛單變薄
    assert "n.legs=" in html and "spr:6,dur:1500" in html
    # 昨日尾盤波動排除跳動，不會提前反映黑天鵝
    assert "去掉最大的 20%" in html


def test_daytrade_orders_conditions_halt_journal():
    html = _src()
    # 瞬間價格穩定措施：前 5 分鐘加權均價 ±3.5%、延緩 2 分鐘、只收 ROD 限價
    assert "const VW=300" in html and "Math.abs(p/vw-1)>.035" in html and "end:t+120" in html
    assert "延緩撮合中，只接受 ROD 限價委託" in html
    # 委託書號與狀態、改單
    assert "STATUS_N={working:'委託中',partial:'部分成交',filled:'完全成交',cancelled:'已刪單',rejected:'退單',expired:'已失效'}" in html
    assert "function openMod(" in html and "改量只能減少" in html
    # 條件單：觸價、STP／MIT、移動停損、二擇一
    assert "['STP','觸價']" in html and "停損買（STP）" in html and "觸價買（MIT）" in html
    assert "kind:'TRAIL'" in html and "二擇一" in html
    # 交易日誌
    assert 'data-tab="log"' in html and "曾浮盈卻虧損收場" in html


def test_daytrade_stock_price_range():
    html = _src()
    # 股票參考價 20～8,000 元，以對數尺度平均分層
    assert "const PX_LO=20,PX_HI=8000;" in html and "function stockRefs(r)" in html


def test_daytrade_quota_cap_and_odd_lot():
    html = _src()
    # 當沖額度上限 1,000 萬
    assert "QUOTA_MAX=10000000" in html and 'max="10000000"' in html
    # 盤中零股：09:10 起每 5 秒撮合、只收限價 ROD、不能當沖、賣出稅 0.3%、庫存跨日
    assert "const ODD_TAX=0.003,ODD_START=600;" in html and "S.t%5" in html
    assert "零股不能當沖：今天買的最快明天才能賣" in html
    assert "盤中零股不能改價改量" in html
    assert "['R','整股（張）'],['O','零股（股）']" in html
    assert "store.hold" in html and "store.px" in html


def test_daytrade_split_assets_served_in_order():
    html = _get("/daytrade").get_data(as_text=True)
    # 拆成樣式、共用工具、市場資料、交易引擎、介面；依序載入並帶版本號
    idx = []
    for a in ASSETS:
        assert f'"/static/{a}?v=' in html, a
        idx.append(html.index(f"/static/{a}?v="))
        resp = _get(f"/static/{a}")
        assert resp.status_code == 200, a
    assert idx == sorted(idx)
    assert "<style>" not in html and "<script>\n" not in html


def test_daytrade_inline_build_matches_sources():
    sys.path.insert(0, str(gateway.ROOT / "tools" / "daytrade"))
    import inline
    out = inline.build()
    assert "/static/daytrade/" not in out
    assert out.count("<script>") == 1 and "(()=>{" in out
    for a in ASSETS[1:]:
        body = (gateway.ROOT / "static" / a).read_text(encoding="utf-8").split("\n", 2)[2]
        assert body.strip()[:200] in out, a


def test_daytrade_story_ch1_data():
    import json
    d = json.loads((gateway.ROOT / "static" / "daytrade" / "story" / "ch1.json").read_text(encoding="utf-8"))
    assert d["days"] == 30 and [x["day"] for x in d["schedule"]] == list(range(1, 31))
    # 主角性別可自訂，男女走不同感情線
    assert d["routes"]["m"]["love"] == "yuqing" and d["routes"]["f"]["love"] == "shuheng"
    # 第 21 天全球急跌：日期固定、跌幅隨機
    assert d["crash"]["day"] == 21 and abs(sum(t["p"] for t in d["crash"]["tiers"]) - 1) < 1e-9
    assert d["schedule"][20]["market"] == "global_crash"
    # 絕境與大反轉
    assert d["schedule"][24]["title"] == "谷底" and d["schedule"][27]["title"] == "反轉"


def test_daytrade_real_stock_mode_wired():
    html = _src()
    # 真實前 300 大：資料來源、合成路徑、預設日期、圖表切換都在
    assert "/tw/api/daytrade/real" in html
    assert "function anchoredPath" in html and "function drawDaily" in html
    assert 'id="viewSeg"' in html and 'data-view="line"' in html and 'data-view="day"' in html
    assert "default_date" in html
    # 資料載入失敗時仍保留原本的虛構股票
    assert html.count("['SC") == 30


def test_daytrade_swing_mode_and_daily_k():
    html = _src()
    # 波段投資：留倉、不能槓桿／先賣後買、證交稅 0.3%、持股隔天接續、可跳到收盤
    assert "store.swing" in html and "store.swingBase" in html
    assert "波段模式不能先賣後買" in html and "波段模式不能槓桿" in html
    assert "r.tax=Math.floor(p*q*1000*.003)" in html
    assert 'id="btnSkip"' in html and "function realNextDay" in html
    # 日K（含均線）與日線折線
    assert 'data-view="dayk"' in html and "MA5" in html and "MA20" in html
