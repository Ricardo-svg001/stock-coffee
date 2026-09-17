import os
import sys
import types
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_landing_html_overlay_buttons():
    html = (ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    assert 'href="/tw/"' in html
    assert 'href="/us/"' in html
    assert "台股咖啡館" in html
    assert "美股咖啡館" in html
    assert "Taiwan Stock Café" in html
    assert "US Stock Café" in html
    assert "position: absolute" in html
    assert "__LANDSCAPE_MOTION__" in html
    assert "__PORTRAIT_MOTION__" in html
    assert "__LANDSCAPE_STILL__" in html
    assert "__PORTRAIT_STILL__" in html
    assert "__OG_IMAGE__" in html
    # Progressive load: still JPG first, doors hidden until ready, GIF fades in.
    assert 'rel="preload"' in html
    assert "is-ready" in html
    assert "bgStill" in html
    assert "bgMotion" in html
    # Brand boot splash on the entry homepage (same idea as TW/US apps).
    assert 'id="bootSplash"' in html
    assert "boot-skel" in html
    assert "minMs = 480" in html
    assert "/tw/icon-192.png?v=3" in html
    assert "left: 36.0%" in html
    assert "left: 57.0%" in html
    assert "top: 7.6%" in html
    assert "width: 13.2%" in html
    assert "height: 15.2%" in html
    assert "width: 11.8%" in html
    # Desktop landscape type sits on the wall boards; keep it readable.
    assert "clamp(8px, 0.82vw, 11px)" not in html
    assert "clamp(15px, 15cqw, 30px)" in html
    assert "container-type: inline-size" in html
    assert 'class="flag"' in html
    assert "aspect-ratio: 1280 / 862" in html
    assert "bottom: 26%" in html
    assert "width: 100vw" in html
    assert "object-fit: fill" in html
    assert "1280 / 862" in html
    assert "max(100vw" in html
    assert "min(100vw" not in html
    assert "overflow: hidden" in html
    # Account entry belongs to this landing template, below the market choices.
    assert 'src="/static/account-landing.js"' in html
    assert 'id="scLandingAccountButton"' in html
    assert 'id="scLandingAccountStatus"' in html
    account_css = html[html.index(".landing-account {"):html.index("  .doors a {", html.index(".landing-account {"))]
    assert "position: absolute" in account_css
    assert "position: fixed" not in account_css
    assert "bottom: max(14px, env(safe-area-inset-bottom))" in account_css
    # Default <img> must not point at the heavy GIF (that caused buttons-first flash).
    assert 'src="__LANDSCAPE_MOTION__"' not in html
    assert 'srcset="__PORTRAIT_MOTION__"' not in html
    assert 'src="__LANDSCAPE_STILL__"' in html
    assert (ROOT / "static" / "landing-landscape.gif").is_file()
    assert (ROOT / "static" / "landing-portrait.gif").is_file()
    assert (ROOT / "static" / "landing-landscape.jpg").is_file()
    assert (ROOT / "static" / "landing-portrait.jpg").is_file()
    assert (ROOT / "static" / "landing-landscape.gif").read_bytes()[:6] in (b"GIF87a", b"GIF89a")
    assert (ROOT / "static" / "landing-portrait.gif").read_bytes()[:6] in (b"GIF87a", b"GIF89a")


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
    assert 'src="/static/account-landing.js"' in html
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
