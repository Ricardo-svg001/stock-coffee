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


def _client():
    return Client(gateway.app)


def test_apex_robots_points_at_merged_sitemap():
    resp = _client().get("/robots.txt")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Sitemap: https://stock-coffee.com/sitemap.xml" in body
    assert "Disallow: /tw/api/" in body
    assert "Disallow: /us/api/" in body
    assert resp.headers.get("Location") in (None, "")


def test_apex_sitemap_lists_brand_and_both_markets():
    resp = _client().get("/sitemap.xml")
    assert resp.status_code == 200
    xml = resp.get_data(as_text=True)
    assert "<loc>https://stock-coffee.com/</loc>" in xml
    assert "<loc>https://stock-coffee.com/tw/</loc>" in xml
    assert "<loc>https://stock-coffee.com/us/</loc>" in xml
    assert "https://stock-coffee.com/tw/screener" in xml
    assert "https://stock-coffee.com/us/screener" in xml
    assert "https://us.stock-coffee.com" not in xml
    assert resp.headers.get("Location") in (None, "")


def test_market_sitemaps_stay_on_prefixed_origin():
    tw = _client().get("/tw/sitemap.xml").get_data(as_text=True)
    us = _client().get("/us/sitemap.xml").get_data(as_text=True)
    assert "https://stock-coffee.com/tw/" in tw
    assert "https://stock-coffee.com/us/" in us
    assert "https://us.stock-coffee.com" not in us


def test_legacy_screener_still_redirects_to_tw():
    resp = _client().get("/screener", follow_redirects=False)
    assert resp.status_code == 301
    assert resp.headers["Location"].endswith("/tw/screener")


def _us_html(path="/us/", headers=None):
    return _client().get(path, headers=headers or {}).get_data(as_text=True)


def test_us_feature_links_stay_under_us_not_tw():
    html = _us_html("/us/")
    for path in (
        "/us/screener", "/us/articles", "/us/industries",
        "/us/privacy", "/us/breakout-structure", "/us/alerts", "/us/twr",
        "/us/manifest.json",
    ):
        assert path in html, path
    assert 'href="/tw/"' in html
    assert "台股咖啡館" in html
    assert 'href="/screener"' not in html
    assert 'href="/tw/screener"' not in html
    assert 'href="/tw/articles"' not in html
    assert 'href="/tw/industries"' not in html
    assert 'href="/us/comparison"' not in html
    assert 'href="/tw/privacy"' not in html
    assert "/us/tw/" not in html
    assert 'register("/us/sw.js"' in html or "register('/us/sw.js'" in html
    assert "fetch(\"/us/api/screen\"" in html or "fetch('/us/api/screen'" in html
    assert "上市與上櫃普通股" not in html
    screen = _us_html("/us/screener")
    assert "嚴格多頭（10&gt;20&gt;50&gt;150）" in screen
    assert "5MA＞10MA＞月線＞季線" not in screen
    assert "上市與上櫃普通股" not in screen


def test_us_gzip_html_still_rewrites_feature_links():
    import gzip
    resp = _client().get("/us/", headers={"Accept-Encoding": "gzip"})
    data = resp.get_data()
    encoding = (resp.headers.get("Content-Encoding") or "").lower()
    if "gzip" in encoding or data[:2] == b"\x1f\x8b":
        html = gzip.decompress(data).decode("utf-8")
    else:
        html = data.decode("utf-8") if isinstance(data, bytes) else data
    assert 'href="/us/screener"' in html
    assert 'href="/screener"' not in html
    assert 'href="/tw/"' in html
    assert "var P='/us'" in html or 'var P="/us"' in html


def test_same_period_comparison_pages_and_apis_are_gone():
    client = _client()
    for path in ("/tw/comparison", "/us/comparison"):
        assert client.get(path).status_code == 404
    for path in ("/tw/api/comparison", "/us/api/comparison"):
        assert client.post(path, json={}).status_code == 404
