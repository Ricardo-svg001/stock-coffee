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


def test_life_page_served_at_life():
    for path in ("/life", "/life/"):
        resp = _get(path)
        assert resp.status_code == 200, path
        assert resp.headers["Content-Type"].startswith("text/html")
        html = resp.get_data(as_text=True)
        assert "<title>生活品質計算器｜Stock Coffee</title>" in html
        assert 'rel="canonical" href="https://stock-coffee.com/life"' in html
        assert '<a href="/" class="home-link">' in html
        assert "<!--home-->" not in html
        assert 'id="home"' in html and 'id="calc"' in html


def test_life_page_not_long_cached():
    assert _get("/life").headers.get("Cache-Control") == "no-cache"


def test_life_page_shares_site_theme():
    html = _get("/life").get_data(as_text=True)
    # 與股市大富翁共用 sc_theme：深色預設、米色為 data-theme="light"
    assert "localStorage.getItem('sc_theme')" in html
    assert ':root[data-theme="light"]' in html


def test_landing_links_to_life_next_to_game():
    html = (gateway.ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    links = html[html.index('<div class="landing-links">'):]
    links = links[:links.index("</div>")]
    assert 'href="/game"' in links
    assert 'class="landing-game" href="/life"' in links
    assert "生活品質計算器" in links


def test_life_page_uses_new_build_housing_data():
    import json
    data = json.loads((gateway.ROOT / "static" / "life_housing.json").read_text(encoding="utf-8"))
    assert len(data["seasons"]) >= 4
    taipei = data["counties"]["臺北市"]
    assert len(taipei["d"]) == 12  # 每個行政區都有資料
    assert taipei["buy"][1] >= 100
    html = _get("/life").get_data(as_text=True)
    assert "const HOUSING={" in html
    assert "屋齡 5 年內的新成屋" in html
