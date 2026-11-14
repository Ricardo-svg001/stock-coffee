import os
import sys
import types
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_landing_html_market_entries_and_hero():
    html = (ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    assert 'href="/tw/"' in html
    assert 'href="/us/"' in html
    assert "台股咖啡館" in html
    assert "美股咖啡館" in html
    assert "Taiwan Stock Café" in html
    assert "US Stock Café" in html
    for token in ("__LANDSCAPE_MOTION__", "__LANDSCAPE_STILL__", "__OG_IMAGE__"):
        assert token in html
    # Light and dark themes, driven by the system preference.
    assert '<meta name="color-scheme" content="light dark">' in html
    assert "light-dark(" in html
    assert "prefers-color-scheme: dark" in html
    # Progressive load: still JPG first (preloaded), GIF fades in only when motion is allowed.
    assert 'rel="preload" as="image" href="__LANDSCAPE_STILL__"' in html
    assert "is-ready" in html
    assert 'id="bgStill"' in html
    assert 'id="bgMotion"' in html
    assert "prefers-reduced-motion: reduce" in html
    assert 'src="__LANDSCAPE_MOTION__"' not in html
    assert 'src="__LANDSCAPE_STILL__"' in html
    # Scene keeps its pixel-art aspect ratio so it never shifts layout while loading.
    assert "aspect-ratio: 1280 / 862" in html
    assert "image-rendering: pixelated" in html
    # Brand boot splash on the entry homepage (same idea as TW/US apps).
    assert 'id="bootSplash"' in html
    assert "minMs = 480" in html
    assert "/tw/icon-192.png?v=3" in html
    # Account entry lives in the landing header, never a fixed overlay on market pages.
    assert 'src="/static/account-landing.js' in html
    assert 'id="scLandingAccountButton"' in html
    assert 'id="scLandingAccountStatus"' in html
    account_css = html[html.index(".landing-account {"):html.index(".landing-account-status {")]
    assert "position: fixed" not in account_css
    for name in ("landing-landscape.gif", "landing-landscape.jpg"):
        assert (ROOT / "static" / name).is_file()
    assert (ROOT / "static" / "landing-landscape.gif").read_bytes()[:6] in (b"GIF87a", b"GIF89a")


def test_landing_images_are_long_cached_and_html_is_not():
    os.environ.setdefault("ENABLE_PREFETCH", "0")
    os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
    try:
        import holidays  # noqa: F401
    except ModuleNotFoundError:
        sys.modules["holidays"] = types.SimpleNamespace(
            country_holidays=lambda *args, **kwargs: {})

    from werkzeug.test import Client
    import app as gateway

    client = Client(gateway.app)
    html_resp = client.get("/")
    assert html_resp.status_code == 200
    assert "no-store" in (html_resp.headers.get("Cache-Control") or "")
    html = html_resp.get_data(as_text=True)
    assert "?v=" in html
    assert "Date.now(" not in html
    assert 'src="/static/account-landing.js?v=' in html
    for name in (
        "landing-landscape.gif",
        "landing-portrait.gif",
        "landing-landscape.jpg",
        "landing-portrait.jpg",
    ):
        resp = client.get("/static/" + name)
        assert resp.status_code == 200
        cc = resp.headers.get("Cache-Control") or ""
        assert "public" in cc
        assert "max-age=31536000" in cc
        assert "immutable" in cc
        assert "no-store" not in cc
        assert "no-cache" not in cc
