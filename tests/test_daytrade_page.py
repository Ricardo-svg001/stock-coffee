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


def test_landing_links_to_daytrade():
    html = (gateway.ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    links = html[html.index('<div class="landing-links">'):]
    links = links[:links.index("</div>")]
    assert 'class="landing-game" href="/daytrade"' in links
    assert "當沖模擬器" in links
