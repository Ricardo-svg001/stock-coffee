import os
import sys
import types
from datetime import timedelta
from pathlib import Path

import pytest
from flask import Flask

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import visitor_stats as vs


@pytest.fixture
def stats_home(tmp_path, monkeypatch):
    monkeypatch.setenv("VISITOR_STATS_DIR", str(tmp_path))
    vs._pruned = False
    return tmp_path


def _app():
    app = Flask("visitor-test")

    @app.get("/")
    def home():
        return "<html>ok</html>", 200, {"Content-Type": "text/html; charset=utf-8"}

    @app.get("/privacy")
    def privacy():
        return "<html>privacy</html>", 200, {"Content-Type": "text/html"}

    @app.get("/api/ping")
    def api():
        return {"ok": True}

    @app.get("/healthz")
    def health():
        return {"ok": True}

    vs.attach(app)
    return app


def _cookie(resp, name=vs.COOKIE_NAME):
    # Flask test client may expose set-cookie as multiple headers.
    raw = resp.headers.getlist("Set-Cookie") or ([resp.headers.get("Set-Cookie")] if resp.headers.get("Set-Cookie") else [])
    for item in raw:
        if item and item.startswith(name + "="):
            return item
    return ""


def test_hash_is_not_raw_uuid(stats_home):
    vid = "a" * 32
    digest = vs.hash_vid(vid)
    assert digest != vid
    assert len(digest) == 32
    vs.record_hash(digest)
    text = vs.day_path().read_text(encoding="utf-8")
    assert vid not in text
    assert digest in text


def test_same_hash_same_day_is_one_visitor(stats_home):
    h = vs.hash_vid("b" * 32)
    vs.record_hash(h)
    vs.record_hash(h)
    vs.record_hash(vs.hash_vid("c" * 32))
    s = vs.summarize(1)
    assert s["today_uv"] == 2
    assert s["today_pv"] == 3


def test_html_sets_httponly_cookie_and_counts(stats_home):
    client = _app().test_client()
    resp = client.get("/", headers={"User-Agent": "Mozilla/5.0"})
    assert resp.status_code == 200
    cookie = _cookie(resp)
    assert cookie
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie
    assert "Path=/" in cookie
    assert "Secure" not in cookie
    s = vs.summarize(1)
    assert s["today_uv"] == 1
    assert s["today_pv"] == 1


def test_repeat_visit_same_cookie_is_still_one_unique(stats_home):
    client = _app().test_client()
    headers = {"User-Agent": "Mozilla/5.0"}
    client.get("/", headers=headers)
    client.get("/privacy", headers=headers)
    s = vs.summarize(1)
    assert s["today_uv"] == 1
    assert s["today_pv"] == 2


def test_api_json_is_not_counted_and_gets_no_cookie(stats_home):
    client = _app().test_client()
    resp = client.get("/api/ping", headers={"User-Agent": "Mozilla/5.0"})
    assert resp.status_code == 200
    assert vs.COOKIE_NAME not in (resp.headers.get("Set-Cookie") or "")
    assert vs.summarize(1)["today_pv"] == 0


def test_bot_user_agent_is_not_counted(stats_home):
    client = _app().test_client()
    resp = client.get("/", headers={"User-Agent": "Googlebot/2.1"})
    assert vs.COOKIE_NAME in (resp.headers.get("Set-Cookie") or "")
    assert vs.summarize(1)["today_pv"] == 0


def test_prefetch_is_not_counted(stats_home):
    client = _app().test_client()
    client.get("/", headers={
        "User-Agent": "Mozilla/5.0",
        "Sec-Purpose": "prefetch",
    })
    assert vs.summarize(1)["today_pv"] == 0


def test_diag_report_is_sitewide_copy(stats_home):
    text = vs.format_diag_report()
    assert "【獨立訪客】" in text
    assert "不拆台股／美股" in text
    assert "sc_vid" in text
    assert "今日" in text
    assert "近 7 日" in text
    assert "近 30 日" in text


def test_window_unique_is_not_sum_of_daily(stats_home, monkeypatch):
    today = vs.today_tpe()
    h = vs.hash_vid("d" * 32)

    def fake_load(day):
        if day in (today, today - timedelta(days=1)):
            return {h}, 1
        return set(), 0

    monkeypatch.setattr(vs, "load_day", fake_load)
    s = vs.summarize(30)
    assert s["d7_uv"] == 1
    assert s["d7_pv"] == 2


def test_gateway_landing_and_both_cafes_share_one_visitor(stats_home, monkeypatch):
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
    headers = [("User-Agent", "Mozilla/5.0 (Macintosh) Chrome/120")]
    r0 = client.get("/", headers=headers)
    assert r0.status_code == 200
    cookies = r0.headers.get("Set-Cookie") or ""
    assert "sc_vid=" in cookies
    assert "HttpOnly" in cookies

    r1 = client.get("/tw/privacy", headers=headers)
    r2 = client.get("/us/privacy", headers=headers)
    assert r1.status_code == 200
    assert r2.status_code == 200
    body_tw = r1.get_data(as_text=True)
    body_us = r2.get_data(as_text=True)
    assert "sc_vid" in body_tw
    assert "不拆開" in body_tw
    assert "sc_vid" in body_us
    assert "不拆開" in body_us

    s = vs.summarize(1)
    assert s["today_uv"] == 1
    assert s["today_pv"] >= 3

    catalog = client.get("/api/catalog.json", headers=headers)
    assert catalog.status_code == 200
    after = vs.summarize(1)
    assert after["today_uv"] == s["today_uv"]
    assert after["today_pv"] == s["today_pv"]


def test_existing_diag_pages_embed_the_report():
    tw = (ROOT / "markets/tw/app.py").read_text(encoding="utf-8")
    us = (ROOT / "markets/us/app.py").read_text(encoding="utf-8")
    assert "format_diag_report" in tw
    assert "format_diag_report" in us
    assert "【獨立訪客】" in vs.format_diag_report()
