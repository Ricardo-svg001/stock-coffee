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
