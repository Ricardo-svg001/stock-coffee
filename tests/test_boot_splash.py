"""Branded boot splash bridges the system splash like major apps."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_tw_and_us_include_boot_splash_shell():
    for rel, title in (
        ("markets/tw/app.py", "台股咖啡館"),
        ("markets/us/app.py", "美股咖啡館"),
    ):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert 'id="bootSplash"' in src, rel
        assert "boot-skel" in src, rel
        assert "minMs = 480" in src, rel
        assert title in src, rel
        assert "#bootSplash" in src, rel
        assert "background:#F1EAD9" in src or "background: #F1EAD9" in src, rel


def test_landing_includes_boot_splash_shell():
    src = (ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    assert 'id="bootSplash"' in src
    assert "boot-skel" in src
    assert "minMs = 480" in src
    assert "Stock Coffee" in src
    assert "#bootSplash" in src
    assert "#1a120c" in src


def test_boot_splash_icon_is_preloaded():
    tw = (ROOT / "markets/tw/app.py").read_text(encoding="utf-8")
    us = (ROOT / "markets/us/app.py").read_text(encoding="utf-8")
    landing = (ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    assert 'rel="preload" as="image" href="/icon-192.png?v=3"' in tw
    assert 'rel="preload" as="image" href="/icon.png?v=2"' in us
    assert 'rel="preload" as="image" href="/tw/icon-192.png?v=3"' in landing
