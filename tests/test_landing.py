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
    assert "__OG_IMAGE__" in html
    assert "left: 34.8%" in html
    assert "left: 54.4%" in html
    assert "aspect-ratio: 1280 / 862" in html
    assert "bottom: 26%" in html
    assert "width: 100vw" in html
    assert "object-fit: fill" in html
    assert "1280 / 862" in html
    assert "max(100vw" in html
    assert "min(100vw" not in html
    assert "overflow: hidden" in html
    assert (ROOT / "static" / "landing-landscape.gif").is_file()
    assert (ROOT / "static" / "landing-portrait.gif").is_file()
    assert (ROOT / "static" / "landing-landscape.jpg").is_file()
    assert (ROOT / "static" / "landing-portrait.jpg").is_file()
    assert (ROOT / "static" / "landing-landscape.gif").read_bytes()[:6] in (b"GIF87a", b"GIF89a")
    assert (ROOT / "static" / "landing-portrait.gif").read_bytes()[:6] in (b"GIF87a", b"GIF89a")
