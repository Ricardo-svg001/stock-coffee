#!/usr/bin/env python3
"""Site-wide unique visitors via a first-party HttpOnly cookie.

Landing `/`, `/tw/`, and `/us/` share one cookie and one daily log.
Each line also records which cafe served the page (``m``: tw／us; the landing
page has none), so the site total stays one number while 台股／美股 weekly
visitors can be counted independently. Raw cookie values are never stored:
only HMAC-SHA256(vid)[:32] is appended under DATA_ROOT/visitor_stats/.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

COOKIE_NAME = "sc_vid"
COOKIE_MAX_AGE = 365 * 24 * 3600
HMAC_FALLBACK = "stock-coffee-sc-vid-hmac-v1"

_VID_HEX = re.compile(r"^[0-9a-f]{32}$")
_VID_UUID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.I,
)
_BOT_UA = re.compile(
    r"bot|crawler|crawl|spider|slurp|scrapy|httpclient|"
    r"facebookexternalhit|whatsapp|telegram|preview|pingdom|uptime|"
    r"monitor|headless|phantom|wget|curl|python-requests|go-http|"
    r"ahrefs|semrush|bingpreview|lighthouse|pagespeed",
    re.I,
)
_STATIC_EXT = (
    ".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp",
    ".svg", ".json", ".xml", ".txt", ".woff", ".woff2", ".map",
)

_pruned = False
MARKETS = ("tw", "us")
WEEK_DAYS = 7
_WEEKLY_TTL = 300          # 秒；版本更新視窗每次開都會讀，不必每次掃檔
_weekly_cache: dict = {}
_weekly_lock = threading.Lock()


def _hmac_key() -> bytes:
    return (os.environ.get("VISITOR_HMAC_SECRET") or HMAC_FALLBACK).encode("utf-8")


def hash_vid(vid: str) -> str:
    return hmac.new(_hmac_key(), vid.encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def normalize_vid(raw: str | None) -> str | None:
    if not raw:
        return None
    v = raw.strip().lower()
    if _VID_HEX.fullmatch(v):
        return v
    if _VID_UUID.fullmatch(v):
        return v.replace("-", "")
    return None


def new_vid() -> str:
    return uuid.uuid4().hex


def today_tpe() -> date:
    return (datetime.now(timezone.utc) + timedelta(hours=8)).date()


def stats_dir() -> Path:
    override = os.environ.get("VISITOR_STATS_DIR")
    if override:
        p = Path(override)
    else:
        root = os.environ.get("DATA_ROOT")
        if not root:
            cache = os.environ.get("CACHE_DIR")
            if cache:
                c = Path(cache)
                root = str(c.parent) if c.name in ("tw", "us") else cache
            else:
                root = str(Path(__file__).resolve().parent / "data")
        p = Path(root) / "visitor_stats"
    p.mkdir(parents=True, exist_ok=True)
    return p


def day_path(day: date | None = None) -> Path:
    return stats_dir() / ("%s.jsonl" % (day or today_tpe()).isoformat())


def _maybe_prune(folder: Path) -> None:
    global _pruned
    if _pruned:
        return
    _pruned = True
    cutoff = (today_tpe() - timedelta(days=400)).isoformat()
    try:
        for name in os.listdir(folder):
            if name.endswith(".jsonl") and name[:10] < cutoff:
                try:
                    os.remove(folder / name)
                except OSError:
                    pass
    except OSError:
        pass


def record_hash(vid_hash: str, market: str | None = None) -> None:
    if not vid_hash or len(vid_hash) != 32:
        return
    folder = stats_dir()
    _maybe_prune(folder)
    path = folder / ("%s.jsonl" % today_tpe().isoformat())
    row = {"h": vid_hash}
    if market in MARKETS:
        row["m"] = market
    line = json.dumps(row, separators=(",", ":")) + "\n"
    payload = line.encode("utf-8")
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)


def load_day(day: date, market: str | None = None) -> tuple[set[str], int]:
    """當日獨立訪客與瀏覽數；``market`` 為 tw／us 時只算那間咖啡館的頁面。"""
    visitors: set[str] = set()
    pageviews = 0
    path = day_path(day)
    try:
        with open(path, encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                h = obj.get("h")
                if market is not None and obj.get("m") != market:
                    continue
                if isinstance(h, str) and len(h) == 32:
                    visitors.add(h)
                    pageviews += 1
    except OSError:
        pass
    return visitors, pageviews


def summarize(days: int = 30) -> dict:
    end = today_tpe()
    daily = []
    window: set[str] = set()
    window_pv = 0
    d7_visitors: set[str] = set()
    d7_pv = 0
    today_uv = today_pv = 0
    for i in range(days):
        day = end - timedelta(days=i)
        vis, pv = load_day(day)
        daily.append({"date": day.isoformat(), "uv": len(vis), "pv": pv})
        window |= vis
        window_pv += pv
        if i == 0:
            today_uv, today_pv = len(vis), pv
        if i < 7:
            d7_visitors |= vis
            d7_pv += pv
    return {
        "today_uv": today_uv,
        "today_pv": today_pv,
        "d7_uv": len(d7_visitors),
        "d7_pv": d7_pv,
        "d30_uv": len(window),
        "d30_pv": window_pv,
        "daily": daily,
    }


def weekly_visitors(market: str, end: date | None = None) -> dict:
    """台股／美股各自的近 7 天（含今天，台北時間）獨立訪客。

    視窗每天往前滾動，在 7 天內去重；上週算過的人這週再來會重新計入。
    """
    end = end or today_tpe()
    key = (market, end.isoformat())
    now = time.time()
    with _weekly_lock:
        hit = _weekly_cache.get(key)
        if hit and now - hit[0] < _WEEKLY_TTL:
            return dict(hit[1])
    seen: set[str] = set()
    pv = 0
    for i in range(WEEK_DAYS):
        vis, views = load_day(end - timedelta(days=i), market)
        seen |= vis
        pv += views
    out = {"market": market, "uv": len(seen), "pv": pv,
           "from": (end - timedelta(days=WEEK_DAYS - 1)).isoformat(), "to": end.isoformat()}
    with _weekly_lock:
        if len(_weekly_cache) > 16:
            _weekly_cache.clear()
        _weekly_cache[key] = (now, out)
    return dict(out)


def weekly_by_market(end: date | None = None) -> dict:
    return {m: weekly_visitors(m, end) for m in MARKETS}


def format_diag_report() -> str:
    try:
        s = summarize(30)
    except Exception as e:
        return "\n【獨立訪客】讀取失敗：%s\n" % e
    lines = [
        "",
        "【獨立訪客】全站合計（不拆台股／美股）",
        "  識別方式         : 第一方 Cookie %s（HttpOnly，約 12 個月）" % COOKIE_NAME,
        "  日界             : 台北時間",
        "  儲存             : HMAC 雜湊，不含原始 Cookie",
        "  今日             : 獨立訪客 %d ／ 瀏覽 %d" % (s["today_uv"], s["today_pv"]),
        "  近 7 日          : 獨立訪客 %d ／ 瀏覽 %d（視窗內去重）"
        % (s["d7_uv"], s["d7_pv"]),
        "  近 30 日         : 獨立訪客 %d ／ 瀏覽 %d（視窗內去重）"
        % (s["d30_uv"], s["d30_pv"]),
    ]
    try:
        for m, w in weekly_by_market().items():
            lines.append("  近 7 日（%s）      : 獨立訪客 %d ／ 瀏覽 %d（%s～%s，只算該咖啡館頁面）"
                         % ("台股" if m == "tw" else "美股", w["uv"], w["pv"], w["from"], w["to"]))
    except Exception:
        pass
    lines.append("  每日明細（近 7 日）")
    any_day = False
    for row in s["daily"][:7]:
        if row["pv"] or row["uv"]:
            any_day = True
        lines.append("    %s  : 訪客 %d ／ 瀏覽 %d"
                     % (row["date"], row["uv"], row["pv"]))
    if not any_day and s["today_pv"] == 0:
        lines.append("    （尚無紀錄）")
    return "\n".join(lines) + "\n"


def _is_https(req) -> bool:
    if getattr(req, "is_secure", False):
        return True
    proto = (req.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip()
    return proto.lower() == "https"


def _is_html(resp) -> bool:
    ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    return ctype == "text/html"


def _is_bot(req) -> bool:
    ua = req.headers.get("User-Agent") or ""
    if not ua.strip():
        return True
    return _BOT_UA.search(ua) is not None


def _is_prefetch(req) -> bool:
    purpose = " ".join(filter(None, (
        req.headers.get("Sec-Purpose"),
        req.headers.get("Purpose"),
    ))).lower()
    return "prefetch" in purpose


def should_count(req, resp) -> bool:
    if req.method != "GET":
        return False
    code = resp.status_code
    if code < 200 or code >= 300:
        return False
    if not _is_html(resp):
        return False
    path = req.path or ""
    if path.startswith("/api/") or "/api/" in path:
        return False
    if path.startswith("/static/"):
        return False
    lower = path.lower()
    if lower.endswith(_STATIC_EXT):
        return False
    if _is_bot(req) or _is_prefetch(req):
        return False
    return True


def apply_to_response(req, resp, market: str | None = None):
    """Mint/refresh sc_vid on HTML and record a pageview (tagged with its cafe)."""
    html = _is_html(resp)
    if not html and not should_count(req, resp):
        return resp
    vid = normalize_vid(req.cookies.get(COOKIE_NAME))
    if vid is None:
        if not html:
            return resp
        vid = new_vid()
    if html and resp.status_code < 500:
        resp.set_cookie(
            COOKIE_NAME,
            vid,
            max_age=COOKIE_MAX_AGE,
            path="/",
            secure=_is_https(req),
            httponly=True,
            samesite="Lax",
        )
    if should_count(req, resp):
        record_hash(hash_vid(vid), market)
    return resp


def attach(flask_app, market: str | None = None):
    if getattr(flask_app, "_visitor_stats_attached", False):
        return flask_app
    flask_app._visitor_stats_attached = True

    @flask_app.after_request
    def _visitor_cookie_and_count(resp):
        try:
            from flask import request
            apply_to_response(request, resp, market)
        except Exception:
            pass
        return resp

    return flask_app
