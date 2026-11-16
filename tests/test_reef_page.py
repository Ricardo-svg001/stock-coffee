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

from pathlib import Path

from werkzeug.test import Client

import app as gateway

ROOT = Path(__file__).resolve().parent.parent


def _get(path):
    return Client(gateway.app).get(path)


def test_reef_page_served():
    for path in ("/reef", "/reef/"):
        resp = _get(path)
        assert resp.status_code == 200, path
        assert resp.headers["Content-Type"].startswith("text/html")
        html = resp.get_data(as_text=True)
        assert "<title>墾丁海底世界｜Stock Coffee</title>" in html
        assert 'rel="canonical" href="https://stock-coffee.com/reef"' in html
        assert '<meta property="og:title" content="墾丁海底世界">' in html
        assert '<a href="/" class="home-link">' in html
        assert "<!--home-->" not in html
        # WebGPU canvas, HUD, minimap and the species info card are all present
        assert 'id="c"' in html and 'id="h"' in html and 'id="m"' in html and 'id="cd"' in html
    assert _get("/reef").headers.get("Cache-Control") == "no-cache"


def test_reef_page_is_self_contained():
    html = (ROOT / "static" / "reef.html").read_text(encoding="utf-8")
    # one procedural HTML file: no external scripts, stylesheets or images
    assert "<script src=" not in html
    assert "<link rel=\"stylesheet\"" not in html
    assert "<img" not in html
    assert len(html.encode("utf-8")) < 1_000_000


def test_reef_listed_with_games_on_landing():
    html = (ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    links = html[html.index('<div class="landing-links">'):]
    assert 'class="landing-game" href="/reef"' in links and "墾丁海底世界" in links
