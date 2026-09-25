# -*- coding: utf-8 -*-
"""Taiwan active ETF top-five research page.

Ranking source: MoneyDJ return analysis.
Universe discovery: TWSE ETF weekly report, filtered to names containing 主動.
Detail source: MoneyDJ NAV and holdings pages.
"""
from __future__ import annotations

import math
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from html import escape
from io import StringIO
from zoneinfo import ZoneInfo

import pandas as pd
import requests

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/140.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.7",
    "Referer": "https://www.moneydj.com/",
}
TWSE_WEEKLY = "https://www.twse.com.tw/zh/ETFReport/ETFWeekly?response=html"
MONEYDJ_RETURN = "https://www.moneydj.com/ETF/X/Basic/Basic0008.xdjhtm?etfid={symbol}.TW"
MONEYDJ_NAV = "https://www.moneydj.com/ETF/X/Basic/Basic0003.xdjhtm?etfid={symbol}.TW"
MONEYDJ_NAV_SERIES = ("https://www.moneydj.com/ETF/X/xdjbcd/Basic0003BCD.xdjbcd"
                      "?etfid={symbol}.TW&b={start}&c={end}")
MONEYDJ_HOLD = "https://www.moneydj.com/ETF/X/Basic/Basic0007B.xdjhtm?etfid={symbol}.TW"

FALLBACK_ACTIVE_ETFS = [
    "00980A","00981A","00982A","00983A","00984A","00985A","00986A","00987A",
    "00988A","00989A","00990A","00991A","00992A","00993A","00994A","00995A",
    "00996A","00997A","00998A","00999A",
    "00400A","00401A","00402A","00403A","00404A","00405A","00406A","00407A",
    "00408A","00409A","00410A",
]

_CACHE = {}
_LOCK = threading.Lock()
_HTTP_LOCAL = threading.local()
_REFRESH_LOCK = threading.Lock()
_REFRESH = {"running": False, "retry_at": 0, "error": False}
_SCHEDULER_STARTED = False
_TAIPEI = ZoneInfo("Asia/Taipei")
_SNAPSHOT_NAME = "active_etf_snapshot.json"
_SNAPSHOT_VERSION = 2
_RETRY_SECONDS = 15 * 60


def _snapshot_path():
    # The combined TW/US gateway imports both apps and leaves CACHE_DIR pointing
    # at the US cache; use the Taiwan-specific directory when DATA_ROOT is set.
    cache_dir = (os.environ.get("TW_CACHE_DIR") or
                 (os.path.join(os.environ["DATA_ROOT"], "tw") if os.environ.get("DATA_ROOT") else None) or
                 os.environ.get("CACHE_DIR") or os.path.join(os.path.dirname(__file__), "cache"))
    return os.path.join(cache_dir, _SNAPSHOT_NAME)


def _half_month_slot(now=None):
    now = now or datetime.now(_TAIPEI)
    return "%04d-%02d-%02d" % (now.year, now.month, 1 if now.day < 16 else 16)


def _read_snapshot():
    try:
        with open(_snapshot_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and data.get("rankings") else None
    except (OSError, ValueError):
        return None


def _write_snapshot(data):
    path = _snapshot_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = "%s.%s.tmp" % (path, os.getpid())
    try:
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _cache_get(key, ttl):
    now = time.time()
    with _LOCK:
        row = _CACHE.get(key)
        if row and now - row[0] < ttl:
            return row[1]
    return None


def _cache_set(key, value):
    with _LOCK:
        _CACHE[key] = (time.time(), value)
    return value


def _get_html(url, min_length=200):
    session = getattr(_HTTP_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        session.headers.update(HEADERS)
        _HTTP_LOCAL.session = session
    last_exc = None
    for attempt in range(2):
        try:
            r = session.get(url, timeout=15)
            r.raise_for_status()
            # MoneyDJ sends text/html without a charset header. requests then
            # assumes ISO-8859-1 even though the document declares UTF-8.
            if (r.encoding or "").lower() == "iso-8859-1":
                declared = re.search(rb"charset\s*=\s*['\"]?([\w-]+)", r.content[:2048], re.I)
                if declared:
                    r.encoding = declared.group(1).decode("ascii")
            if len(r.text or "") < min_length:
                raise ValueError("unexpectedly short html")
            return r.text
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(0.4)
    raise last_exc


def _read_tables(url):
    return pd.read_html(StringIO(_get_html(url)))


def _col_text(col):
    if isinstance(col, tuple):
        return " ".join(str(x) for x in col if str(x) != "nan")
    return str(col)


def _find_col(table, needle):
    for c in table.columns:
        if needle in _col_text(c):
            return c
    return None


def _num(v):
    if v is None:
        return None
    s = str(v).replace("%", "").replace(",", "").strip()
    if not s or s.upper() in {"N/A", "NA", "—", "-"}:
        return None
    try:
        return float(s)
    except ValueError:
        m = re.search(r"-?\d+(?:\.\d+)?", s)
        return float(m.group()) if m else None


def _source_date(value):
    """MoneyDJ often prints MM/DD; resolve it to the latest non-future date."""
    value = value.strip()
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})", value)
    if not match:
        return value
    now = datetime.now(_TAIPEI).date()
    try:
        date = now.replace(month=int(match.group(1)), day=int(match.group(2)))
        if date > now:
            date = date.replace(year=date.year - 1)
    except ValueError:
        return value
    return date.strftime("%Y/%m/%d")


def discover_active_etfs():
    cached = _cache_get("universe", 12 * 3600)
    if cached is not None:
        return cached
    symbols = []
    try:
        for table in _read_tables(TWSE_WEEKLY):
            cols = [_col_text(c) for c in table.columns]
            if not any("證券代號" in c for c in cols):
                continue
            code_col = _find_col(table, "證券代號")
            name_col = _find_col(table, "證券名稱") or _find_col(table, "證券簡稱")
            if code_col is None or name_col is None:
                continue
            for _, row in table.iterrows():
                code = str(row.get(code_col, "")).strip()
                name = str(row.get(name_col, "")).strip()
                if "主動" in name and re.fullmatch(r"[0-9A-Z]{5,6}", code):
                    symbols.append(code)
    except Exception:
        symbols = []
    if not symbols:
        symbols = (_read_snapshot() or {}).get("symbols") or list(FALLBACK_ACTIVE_ETFS)
    return _cache_set("universe", sorted(set(symbols)))


def fetch_return_profile(symbol):
    key = "ret:" + symbol
    cached = _cache_get(key, 6 * 3600)
    if cached is not None:
        return cached
    out = {"symbol": symbol, "name": symbol, "returns": {}}
    try:
        url = MONEYDJ_RETURN.format(symbol=symbol)
        page_text = _get_html(url)
        tables = pd.read_html(StringIO(page_text))
        title_match = re.search(r"<title[^>]*>(.*?)</title>", page_text, flags=re.I | re.S)
        if title_match:
            title_text = re.sub(r"<[^>]+>", "", title_match.group(1))
            title_text = re.sub(r"[-–｜|].*$", "", title_text).strip()
            title_text = re.sub(r"\\([^)]*\\)", "", title_text).strip()
            if title_text:
                out["name"] = title_text
        for table in tables:
            if table.empty:
                continue
            text_cols = [_col_text(c) for c in table.columns]
            if not any("一個月" in c for c in text_cols):
                continue
            first = table.iloc[0]
            label = str(first.iloc[0])
            if "市價" not in label and "淨值" not in label:
                continue
            # Prefer NAV row if present; keep market row only as fallback.
            chosen = first
            for _, r in table.iterrows():
                if "淨值" in str(r.iloc[0]):
                    chosen = r
                    break
            mapping = {"1m":"一個月","3m":"三個月","6m":"六個月","1y":"一年"}
            for k, label_text in mapping.items():
                col = next((c for c in table.columns if label_text in _col_text(c)), None)
                out["returns"][k] = _num(chosen.get(col)) if col is not None else None
            m = re.search(r"\(([^()]+)\)", str(chosen.iloc[0]))
            out["as_of"] = _source_date(m.group(1)) if m else ""
            break
        # Pull display name from page title-like table text if available.
        for table in tables:
            joined = " ".join(str(x) for x in table.astype(str).values.flatten()[:20])
            m = re.search(r"主動[^\s〈(]{2,20}", joined)
            if m:
                out["name"] = m.group(0)
                break
    except Exception:
        return out
    return _cache_set(key, out) if any(v is not None for v in out["returns"].values()) else out


def _parse_nav_series(body):
    """MoneyDJ chart response: comma-separated dates, NAVs, then market prices."""
    parts = body.strip().split()
    if len(parts) < 2:
        return []
    dates, navs = parts[0].split(","), parts[1].split(",")
    if len(dates) != len(navs):
        return []
    rows = []
    for raw_date, raw_nav in zip(dates, navs):
        if not re.fullmatch(r"\d{8}", raw_date):
            continue
        nav = _num(raw_nav)
        if nav is None or not math.isfinite(nav) or nav <= 0:
            continue
        try:
            date = datetime.strptime(raw_date, "%Y%m%d").strftime("%Y/%m/%d")
        except ValueError:
            continue
        rows.append({"date": date, "nav": nav})
    return sorted({row["date"]: row for row in rows}.values(), key=lambda row: row["date"])


def fetch_nav_history(symbol):
    key = "nav:" + symbol
    cached = _cache_get(key, 4 * 3600)
    if cached is not None:
        return cached
    end = datetime.now(_TAIPEI).date()
    start = end - timedelta(days=366)
    url = MONEYDJ_NAV_SERIES.format(symbol=symbol, start=start.strftime("%Y%m%d"),
                                    end=end.strftime("%Y%m%d"))
    try:
        rows = _parse_nav_series(_get_html(url, min_length=1))
        if rows:
            return _cache_set(key, rows)
    except Exception:
        logging.exception("Active ETF NAV series failed for %s", symbol)
    # The regular page still provides a short history if the chart endpoint fails.
    rows = []
    try:
        for table in _read_tables(MONEYDJ_NAV.format(symbol=symbol)):
            cols = [_col_text(c) for c in table.columns]
            if not (any("日期" in c for c in cols) and any("淨值" in c for c in cols)):
                continue
            dcol = _find_col(table, "日期")
            ncol = _find_col(table, "淨值")
            if dcol is None or ncol is None:
                continue
            for _, r in table.iterrows():
                nav = _num(r.get(ncol))
                date = str(r.get(dcol, "")).strip()
                if nav is not None and re.search(r"\d{4}/\d{1,2}/\d{1,2}", date):
                    rows.append({"date": date, "nav": nav})
            if rows:
                break
    except Exception:
        return []
    rows = list(reversed(rows[:30]))
    return _cache_set(key, rows)


def fetch_holdings(symbol):
    key = "hold:" + symbol
    cached = _cache_get(key, 4 * 3600)
    if cached is not None:
        return cached
    rows, as_of = [], ""
    try:
        page_text = _get_html(MONEYDJ_HOLD.format(symbol=symbol))
        date_match = re.search(r"資料日期\s*[:：]\s*(\d{4}/\d{1,2}/\d{1,2})", page_text)
        as_of = date_match.group(1) if date_match else ""
        for table in pd.read_html(StringIO(page_text)):
            cols = [_col_text(c) for c in table.columns]
            if not any("投資比例" in c for c in cols):
                continue
            name_col = _find_col(table, "個股名稱") or table.columns[0]
            weight_col = _find_col(table, "投資比例")
            if weight_col is None:
                continue
            for _, r in table.iterrows():
                name = str(r.get(name_col, "")).strip()
                weight = _num(r.get(weight_col))
                if name and weight is not None:
                    rows.append({"name": name, "weight": weight})
            if rows:
                break
    except Exception:
        return {"as_of": "", "rows": []}
    return _cache_set(key, {"as_of": as_of, "rows": rows[:20]})


def _build_snapshot():
    """Fetch every period once, then fetch detail only for funds shown in a top five."""
    # A new half-month period must contact the sources even if an earlier refresh
    # populated the short-lived per-symbol memory cache just before the boundary.
    with _LOCK:
        _CACHE.clear()
    symbols = discover_active_etfs()
    profiles = []
    with ThreadPoolExecutor(max_workers=10) as ex:
        futures = [ex.submit(fetch_return_profile, symbol) for symbol in symbols]
        for future in as_completed(futures):
            try:
                row = future.result()
                if any(v is not None and math.isfinite(v) for v in row.get("returns", {}).values()):
                    profiles.append(row)
            except Exception:
                logging.exception("Active ETF return profile failed")
    if not profiles:
        raise RuntimeError("No active ETF return profiles available")
    rankings = {}
    for period in ("1m", "3m", "6m", "1y"):
        eligible = [row for row in profiles if (value := row.get("returns", {}).get(period)) is not None
                    and math.isfinite(value)]
        eligible.sort(key=lambda row: row["returns"][period], reverse=True)
        rankings[period] = [row["symbol"] for row in eligible[:5]]
    leaders = {row["symbol"]: row for row in profiles if any(
        row["symbol"] in ranking for ranking in rankings.values())}
    details = {}
    with ThreadPoolExecutor(max_workers=10) as ex:
        futures = {}
        for symbol in leaders:
            futures[ex.submit(fetch_nav_history, symbol)] = (symbol, "nav")
            futures[ex.submit(fetch_holdings, symbol)] = (symbol, "holdings")
        for future in as_completed(futures):
            symbol, kind = futures[future]
            try:
                details.setdefault(symbol, {})[kind] = future.result()
            except Exception:
                logging.exception("Active ETF %s failed for %s", kind, symbol)
    return {
        "schema_version": _SNAPSHOT_VERSION,
        "slot": _half_month_slot(),
        "captured_at": datetime.now(_TAIPEI).isoformat(timespec="minutes"),
        "universe_count": len(symbols),
        "symbols": symbols,
        "profiles": leaders,
        "rankings": rankings,
        "details": details,
    }


def _refresh_snapshot():
    try:
        snapshot = _build_snapshot()
        _write_snapshot(snapshot)
        with _REFRESH_LOCK:
            _REFRESH["error"] = False
            _REFRESH["retry_at"] = 0
    except Exception:
        logging.exception("Active ETF snapshot refresh failed")
        with _REFRESH_LOCK:
            _REFRESH["error"] = True
            _REFRESH["retry_at"] = time.time() + _RETRY_SECONDS
    finally:
        with _REFRESH_LOCK:
            _REFRESH["running"] = False


def _schedule_refresh():
    with _REFRESH_LOCK:
        if _REFRESH["running"] or time.time() < _REFRESH["retry_at"]:
            return
        _REFRESH["running"] = True
    threading.Thread(target=_refresh_snapshot, name="active-etf-refresh", daemon=True).start()


def _ensure_scheduler():
    """Keep the 1st/16th refresh active while this web worker is running."""
    global _SCHEDULER_STARTED
    with _REFRESH_LOCK:
        if _SCHEDULER_STARTED:
            return
        _SCHEDULER_STARTED = True

    def run():
        while True:
            now = datetime.now(_TAIPEI)
            if now.day < 16:
                next_run = now.replace(day=16, hour=0, minute=0, second=0, microsecond=0)
            else:
                next_run = (now.replace(day=28) + timedelta(days=4)).replace(
                    day=1, hour=0, minute=0, second=0, microsecond=0)
            threading.Event().wait(max(1, (next_run - now).total_seconds()))
            _schedule_refresh()

    threading.Thread(target=run, name="active-etf-scheduler", daemon=True).start()


def page_payload(period="6m"):
    period = period if period in {"1m", "3m", "6m", "1y"} else "6m"
    _ensure_scheduler()
    snapshot = _read_snapshot()
    stale = (not snapshot or snapshot.get("slot") != _half_month_slot() or
             snapshot.get("schema_version") != _SNAPSHOT_VERSION)
    if stale:
        _schedule_refresh()
    snapshot = snapshot or {}
    profiles = snapshot.get("profiles") or {}
    details = snapshot.get("details") or {}
    leaders = []
    for rank, symbol in enumerate((snapshot.get("rankings") or {}).get(period, []), 1):
        profile = profiles.get(symbol)
        if profile:
            leaders.append({**profile, "rank": rank, **details.get(symbol, {})})
    with _REFRESH_LOCK:
        refreshing = _REFRESH["running"]
        error = _REFRESH["error"]
    return {"period": period, "leaders": leaders,
            "universe_count": snapshot.get("universe_count", 0),
            "captured_at": snapshot.get("captured_at", ""),
            "stale": stale, "refreshing": refreshing, "error": error}


NAV_CSS = """
.cafe-topbar{height:64px;display:flex;align-items:center;gap:15px;padding:0 max(18px,calc((100vw - 1180px)/2));background:#2f4a3a;color:#fff;box-shadow:0 4px 16px #33241a22;position:sticky;top:0;z-index:31}
.cafe-menu-button{width:42px;height:42px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:5px;background:#fff1;border:1px solid #ffffff55;border-radius:11px;cursor:pointer;flex:none}
.cafe-menu-button span{width:20px;height:2px;background:#fff;border-radius:2px}
.cafe-brand{font-size:18px;font-weight:900;color:#fff;text-decoration:none}
.cafe-topbar small{font-size:12px;color:#e9e0d0;margin-left:auto}
.cafe-drawer{position:fixed;top:0;bottom:0;left:0;width:min(340px,86vw);padding:18px 14px 30px;background:#fffaf2;box-shadow:8px 0 30px #33241a33;z-index:41;overflow:auto;transform:translateX(-105%);transition:transform .2s}
.cafe-drawer.open{transform:translateX(0)}
.cafe-drawer-head{display:flex;align-items:center;justify-content:space-between;padding:8px 9px 18px;border-bottom:1px solid #dfd0bd;font-weight:900;color:#2f4a3a}
.cafe-drawer-close{border:0;background:#e9ddca;border-radius:9px;width:36px;height:36px;font-size:22px;cursor:pointer;color:#33241a}
.cafe-drawer-label{font-size:12px;font-weight:900;color:#735943;padding:18px 11px 7px}
.cafe-drawer a{display:flex;align-items:center;gap:12px;min-height:44px;padding:10px 11px;margin:3px 0;border-radius:11px;color:#33241a;text-decoration:none;font-weight:800}
.cafe-drawer a:hover,.cafe-drawer a:focus-visible,.cafe-drawer a[aria-current=page]{background:#f3ebdd;color:#2f4a3a}
.cafe-overlay{position:fixed;inset:0;background:#1e1a17aa;z-index:40;display:none}
.cafe-overlay.open{display:block}
@media(max-width:700px){.cafe-topbar{height:60px;padding:0 14px}.cafe-topbar small{display:none}.cafe-brand{font-size:17px}}
"""
# 桌機頂欄與主站 #appTopbar／#brandBar 同一條奶油色咖啡館品牌列：選單鈕、品牌名與副標同位置。
# 高度與縮放沿用各館主站（台股 72px／125%、美股 64px／120%）。兩館這份要一起改。
NAV_DESKTOP_CSS = """
@media(min-width:761px){
.cafe-topbar{display:grid;grid-template-columns:46px minmax(0,1fr);grid-template-rows:auto auto;align-content:center;column-gap:14px;row-gap:5px;height:__BAR_H__;padding:0 __BAR_PAD__;background:#EFE7D8;color:#1F2A22;box-shadow:none}
.cafe-menu-button{grid-row:1/3;align-self:center;width:46px;height:46px;border:0;border-radius:50%;background:radial-gradient(circle at 30% 30%,#4A3A2A,#24362C);box-shadow:0 10px 24px rgba(36,54,44,.18)}
.cafe-menu-button span{background:#F7F1E6}
.cafe-topbar .cafe-brand{grid-column:2;align-self:end;color:#1F2A22;font:800 20px/1.1 "Noto Serif TC",serif}
.cafe-topbar small{grid-column:2;align-self:start;margin-left:0;color:#4A574D;font:500 11px "Noto Sans TC",sans-serif;letter-spacing:.04em}
}
@media(min-width:1024px){.cafe-topbar{zoom:__ZOOM__}}
"""
NAV_HTML = """<header class="cafe-topbar">
<button type="button" class="cafe-menu-button" id="cafeMenuButton" aria-label="開啟選單" aria-expanded="false" aria-controls="cafeDrawer"><span></span><span></span><span></span></button>
<a class="cafe-brand" href="__BASE__/">__MARKET__咖啡館</a><small>點左上角看全部功能</small>
</header><div class="cafe-overlay" id="cafeOverlay"></div>
<nav class="cafe-drawer" id="cafeDrawer" aria-label="網站選單">
<div class="cafe-drawer-head"><span>☕ __MARKET__咖啡館</span><button type="button" class="cafe-drawer-close" id="cafeCloseButton" aria-label="關閉選單">×</button></div>
<a href="__BASE__/">🏠 今日市場</a><a href="__OTHER__">__OTHER_FLAG__ 另一間咖啡館</a>
<div class="cafe-drawer-label">選股</div>
<a href="__BASE__/screener">🔥 強勢股篩選</a><a href="__BASE__/pro/rs">🏆 RS 指數</a>
<a href="__BASE__/industries">🧱 產業分析</a><a href="__BASE__/search">🔎 股票查詢</a>
<div class="cafe-drawer-label">資料與基金</div>
<a href="__BASE__/active-etfs" __ACTIVE__>📊 主動式 ETF</a>
<a href="__BASE__/__EPS_PATH__" __EPS__>📈 EPS 預估覆蓋</a>
<a href="__BASE__/articles">📚 投資教學</a></nav>"""
NAV_SCRIPT = """<script>
(function(){
 const button=document.getElementById('cafeMenuButton'),drawer=document.getElementById('cafeDrawer'),overlay=document.getElementById('cafeOverlay'),close=document.getElementById('cafeCloseButton');
 function setOpen(open){drawer.classList.toggle('open',open);overlay.classList.toggle('open',open);button.setAttribute('aria-expanded',String(open));if(open)close.focus();else button.focus()}
 button.addEventListener('click',()=>setOpen(true));close.addEventListener('click',()=>setOpen(false));overlay.addEventListener('click',()=>setOpen(false));
 document.addEventListener('keydown',event=>{if(event.key==='Escape'&&drawer.classList.contains('open'))setOpen(false)});
})();
</script>"""


def add_cafe_navigation(page_html, market, base_path=""):
    """Use the same always-visible hamburger shell on standalone market pages."""
    if market not in ("台股", "美股"):
        raise ValueError("unknown market")
    base_path = base_path if base_path in ("", "/us") else ""
    eps_path = "eps-forecast-coverage" if market == "台股" else "eps-coverage"
    nav = (NAV_HTML.replace("__BASE__", base_path).replace("__MARKET__", market)
           .replace("__OTHER__", "/us/" if market == "台股" else "/tw/")
           .replace("__OTHER_FLAG__", "🇺🇸" if market == "台股" else "🇹🇼")
           .replace("__EPS_PATH__", eps_path)
           .replace("__ACTIVE__", 'aria-current="page"' if "<title>" + market + "主動式" in page_html else "")
           .replace("__EPS__", 'aria-current="page"' if "EPS" in page_html.split("</title>", 1)[0] else ""))
    desktop = (NAV_DESKTOP_CSS.replace("__BAR_H__", "72px" if market == "台股" else "64px")
               .replace("__BAR_PAD__", "16px" if market == "台股" else "14px")
               .replace("__ZOOM__", "1.25" if market == "台股" else "1.2"))
    return (page_html.replace("</style>", NAV_CSS + desktop + "</style>", 1)
            .replace("<body>", "<body>" + nav, 1)
            .replace("</body>", NAV_SCRIPT + "</body>", 1))


def render_page(payload):
    period = payload.get("period", "6m")
    leaders = payload.get("leaders", [])
    period_labels = {"1m":"1 個月","3m":"3 個月","6m":"6 個月","1y":"1 年"}
    buttons = "".join(
        "<a class='period %s' href='/active-etfs?period=%s'>%s</a>" %
        ("on" if period == p else "", p, label)
        for p, label in period_labels.items()
    )
    cards = []
    data_blob = {}
    captured_at = payload.get("captured_at") or ""
    try:
        fetched_label = datetime.fromisoformat(captured_at).astimezone(_TAIPEI).strftime("%Y/%m/%d %H:%M")
    except ValueError:
        fetched_label = "尚無資料"
    status = "資料擷取時間：%s（台北時間）。每月 1 日與 16 日起重新整理。" % escape(fetched_label)
    if payload.get("stale") and captured_at:
        if payload.get("refreshing"):
            status += " 目前顯示上次資料，正在重新擷取。"
        elif payload.get("error"):
            status += " 更新暫時失敗，仍顯示上次資料。"
        else:
            status += " 目前顯示上次資料。"
    elif payload.get("refreshing"):
        status += " 首次資料擷取中，頁面會自動更新。"
    elif payload.get("error") and not captured_at:
        status += " 資料暫時無法取得，請稍後重新整理。"
    for r in leaders:
        sym = escape(r["symbol"])
        name = escape(r.get("name") or r["symbol"])
        ret = r.get("returns", {}).get(period)
        holds = r.get("holdings", {}).get("rows", [])
        holding_rows = "".join(
            "<tr><td>%s</td><td>%.2f%%</td></tr>" % (escape(h["name"]), h["weight"])
            for h in holds
        ) or "<tr><td colspan='2'>暫無持股資料</td></tr>"
        cards.append(
            "<article class='fund-card' data-symbol='%s'>"
            "<div class='rank'>#%s</div><div><h2>%s <small>%s</small></h2>"
            "<div class='ret'>%s：<b>%s%%</b></div><small class='source-date'>報酬率資料日：%s</small></div>"
            "<button type='button' onclick=\"selectFund('%s')\">查看淨值與持股</button></article>" %
            (sym, r["rank"], name, sym, period_labels.get(period, period),
             "—" if ret is None else ("%.2f" % ret), escape(r.get("as_of") or "未標示"), sym)
        )
        data_blob[r["symbol"]] = {"nav": r.get("nav") or [], "holdings_html": holding_rows,
                                  "holdings_as_of": r.get("holdings", {}).get("as_of") or "未標示",
                                  "name": r.get("name") or r["symbol"]}
    import json
    safe_json = json.dumps(data_blob, ensure_ascii=False).replace("</", "<\\/")
    first = leaders[0]["symbol"] if leaders else ""
    html = """<!doctype html><html lang='zh-Hant-TW'><head><meta charset='utf-8'>
<meta name='viewport' content='width=device-width,initial-scale=1'><meta name='robots' content='noindex,follow'>
<title>台股主動式 ETF 報酬率統計｜Stock Coffee</title>
<style>
:root{--milk:#f3ebdd;--foam:#fffaf2;--grounds:#dfd0bd;--espresso:#33241a;--mocha:#735943;--green:#2f4a3a;--caramel:#8a4f2d}
*{box-sizing:border-box}body{margin:0;background:var(--milk);color:var(--espresso);font-family:-apple-system,BlinkMacSystemFont,"PingFang TC","Noto Sans TC",sans-serif}
main{max-width:1180px;margin:auto;padding:24px 18px 60px}.top a{color:var(--green);font-weight:850;text-decoration:none}
.hero,.panel,.fund-card{background:var(--foam);border:1px solid var(--grounds);border-radius:18px}.hero,.panel{padding:20px;margin-top:16px}.hero h1{margin:0 0 8px}.hero p,.note{color:var(--mocha);line-height:1.7}
.periods{display:flex;gap:8px;flex-wrap:wrap;margin-top:14px}.period{padding:9px 13px;border:1px solid var(--grounds);border-radius:999px;color:var(--espresso);text-decoration:none;font-weight:800}.period.on{background:var(--green);color:white;border-color:var(--green)}
.leaders{display:grid;gap:10px;margin-top:14px}.fund-card{display:grid;grid-template-columns:52px 1fr auto;align-items:center;gap:12px;padding:14px}.rank{font-size:22px;font-weight:900;color:var(--caramel)}h2{margin:0}.fund-card h2{font-size:17px}.fund-card h2 small{color:var(--mocha);font-size:12px}.ret{margin-top:5px;color:var(--mocha)}.fund-card button{border:0;border-radius:10px;padding:10px 12px;background:var(--green);color:#fff;font-weight:800}
.source-date{display:block;margin-top:4px;color:var(--mocha);font-size:13px}.data-time{font-size:14px;font-weight:700}
.detail-grid{display:grid;grid-template-columns:1.5fr 1fr;gap:14px}.chart-wrap{min-height:340px}.tabs,.chart-periods{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}.tabs button,.chart-periods button{border:1px solid var(--grounds);background:white;border-radius:9px;padding:8px 10px;font-weight:800;cursor:pointer}.tabs button.on{background:var(--caramel);color:white}.chart-periods{align-items:center;margin:14px 0}.chart-periods span{font-size:14px;color:var(--mocha);font-weight:700;margin-right:3px}.chart-periods button.on{background:var(--green);border-color:var(--green);color:white}
.chart-plot{position:relative}.chart-plot svg{display:block;width:100%;height:280px;overflow:visible;cursor:crosshair;touch-action:pan-y}.axis{stroke:#b9aa96}.line{fill:none;stroke:var(--green);stroke-width:3;pointer-events:none}.point{fill:var(--caramel);pointer-events:none}.hover-line{stroke:var(--caramel);stroke-width:1;stroke-dasharray:4 4;pointer-events:none}.hover-dot{fill:var(--foam);stroke:var(--caramel);stroke-width:3;pointer-events:none}.chart-tooltip{position:absolute;z-index:2;min-width:154px;padding:9px 11px;border:1px solid var(--grounds);border-radius:9px;background:var(--foam);box-shadow:0 5px 18px #33241a24;pointer-events:none;transform:translate(-50%,-100%);font-size:13px;line-height:1.5}.chart-tooltip[hidden]{display:none}.chart-tooltip strong,.chart-tooltip span{display:block}.chart-method{font-size:13px}
table{width:100%;border-collapse:collapse}th,td{padding:9px 6px;border-bottom:1px solid var(--grounds);font-size:13px;text-align:left}th:last-child,td:last-child{text-align:right}
@media(max-width:760px){.fund-card{grid-template-columns:42px 1fr}.fund-card button{grid-column:1/-1}.detail-grid{grid-template-columns:1fr}}
</style></head><body><main>
<div class='top'><a href='/'>← 台股咖啡館</a></div>
<section class='hero'><h1>主動式 ETF 報酬率統計</h1>
<p>從台灣上市主動式 ETF 中，依所選期間的淨值報酬率排序，只顯示前五名。點選基金可查看 1、3、6 個月或 1 年的淨值走勢、區間淨值變化，以及最新持股比例。</p>
<div class='periods'>%s</div><p class='note data-time'>__DATA_TIME__</p><p class='note'>目前掃描 %s 檔主動式 ETF；排名只納入有完整期間數值的基金。資料來源：TWSE ETF 公開資料與 MoneyDJ。</p></section>
<section class='panel'><div class='leaders'>%s</div></section>
<section class='panel'><div class='detail-grid'><div class='chart-wrap'><h2 id='detailTitle'>基金淨值</h2>
<div class='tabs'><button id='navTab' class='on' onclick="setMetric('nav')">淨值</button><button id='retTab' onclick="setMetric('return_pct')">同期投報率</button></div>
<div class='chart-periods' role='group' aria-label='圖表期間'><span>圖表期間</span><button type='button' data-chart-period='1m' onclick="setChartPeriod('1m')">1 個月</button><button type='button' data-chart-period='3m' onclick="setChartPeriod('3m')">3 個月</button><button type='button' data-chart-period='6m' onclick="setChartPeriod('6m')">6 個月</button><button type='button' data-chart-period='1y' onclick="setChartPeriod('1y')">1 年</button></div>
<div class='chart-plot'><svg id='chart' viewBox='0 0 760 280' preserveAspectRatio='none' tabindex='0' role='img'></svg><div id='chartTooltip' class='chart-tooltip' role='status' aria-live='polite' hidden></div></div><div class='note' id='chartNote'></div><p class='note chart-method'>圖表的區間報酬以首末淨值計算，未計配息；上方排名採 MoneyDJ 公布的期間報酬。</p></div>
<div><h2>最新持股比例</h2><p class='note' id='holdingsDate'></p><div style='max-height:380px;overflow:auto'><table><thead><tr><th>成分股</th><th>比例</th></tr></thead><tbody id='holdings'></tbody></table></div></div></div></section>
</main><script>
const DATA=%s; let current=%s, metric='nav', chartPeriod=__CHART_PERIOD__, chartPoints=[], activePoint=-1;
const CHART_MONTHS={'1m':1,'3m':3,'6m':6,'1y':12};
function updateControls(){
  document.getElementById('navTab').classList.toggle('on',metric==='nav');
  document.getElementById('retTab').classList.toggle('on',metric==='return_pct');
  for(const button of document.querySelectorAll('[data-chart-period]')){
    const on=button.dataset.chartPeriod===chartPeriod;
    button.classList.toggle('on',on);button.setAttribute('aria-pressed',String(on));
  }
}
function selectFund(sym){current=sym;metric='nav';updateControls();render();}
function setMetric(value){metric=value;updateControls();renderChart();}
function setChartPeriod(value){if(!CHART_MONTHS[value])return;chartPeriod=value;updateControls();renderChart();}
function render(){const d=DATA[current];if(!d)return;document.getElementById('detailTitle').textContent=d.name+' '+current;document.getElementById('holdingsDate').textContent='持股資料日：'+d.holdings_as_of;document.getElementById('holdings').innerHTML=d.holdings_html;renderChart();}
function chartWindow(data){
  const all=(data?.nav||[]).filter(r=>/^[0-9]{4}[/][0-9]{2}[/][0-9]{2}$/.test(r.date)&&Number.isFinite(Number(r.nav))&&Number(r.nav)>0).sort((a,b)=>a.date.localeCompare(b.date));
  if(!all.length)return {rows:[],limited:false};
  const [year,month,day]=all[all.length-1].date.split('/').map(Number);
  const cutoff=new Date(Date.UTC(year,month-1,1));cutoff.setUTCMonth(cutoff.getUTCMonth()-CHART_MONTHS[chartPeriod]);
  const lastDay=new Date(Date.UTC(cutoff.getUTCFullYear(),cutoff.getUTCMonth()+1,0)).getUTCDate();cutoff.setUTCDate(Math.min(day,lastDay));
  const cutoffText=[cutoff.getUTCFullYear(),String(cutoff.getUTCMonth()+1).padStart(2,'0'),String(cutoff.getUTCDate()).padStart(2,'0')].join('/');
  const firstInWindow=all.findIndex(r=>r.date>=cutoffText);
  const start=Math.max(0,firstInWindow);
  const windowRows=all.slice(start),base=Number(windowRows[0]?.nav);
  return {rows:windowRows.map(r=>({...r,nav:Number(r.nav),return_pct:(Number(r.nav)/base-1)*100})),limited:all[0].date>cutoffText};
}
function hideChartPoint(){document.getElementById('chartTooltip').hidden=true;const line=document.getElementById('hoverLine'),dot=document.getElementById('hoverDot');if(line)line.setAttribute('visibility','hidden');if(dot)dot.setAttribute('visibility','hidden');}
function showChartPoint(index){
  const point=chartPoints[index];if(!point)return;activePoint=index;
  const svg=document.getElementById('chart'),rect=svg.getBoundingClientRect(),tip=document.getElementById('chartTooltip');
  const line=document.getElementById('hoverLine'),dot=document.getElementById('hoverDot');
  line.setAttribute('x1',point.x);line.setAttribute('x2',point.x);line.setAttribute('visibility','visible');
  dot.setAttribute('cx',point.x);dot.setAttribute('cy',point.y);dot.setAttribute('visibility','visible');
  tip.replaceChildren();
  const title=document.createElement('strong');title.textContent=point.row.date;tip.appendChild(title);
  for(const label of ['淨值 '+point.row.nav.toFixed(4),'區間報酬 '+point.row.return_pct.toFixed(2)+'%']){
    const span=document.createElement('span');span.textContent=label;tip.appendChild(span);
  }
  const px=point.x/760*rect.width,py=point.y/280*rect.height;
  tip.style.left=Math.max(85,Math.min(rect.width-85,px))+'px';tip.style.top=(py<90?py+14:py-8)+'px';
  tip.style.transform=py<90?'translateX(-50%)':'translate(-50%,-100%)';tip.hidden=false;
}
function renderChart(){
  hideChartPoint();activePoint=-1;
  const {rows,limited}=chartWindow(DATA[current]),svg=document.getElementById('chart');
  if(rows.length<2){chartPoints=[];svg.innerHTML='';document.getElementById('chartNote').textContent='目前沒有足夠淨值歷史資料。';return;}
  const vals=rows.map(r=>r[metric]),min=Math.min(...vals),max=Math.max(...vals),pad=(max-min||1)*.08,lo=min-pad,hi=max+pad,W=760,H=280,L=42,R=12,T=16,B=30;
  const x=i=>L+i*(W-L-R)/(rows.length-1),y=v=>T+(hi-v)*(H-T-B)/(hi-lo||1);
  chartPoints=rows.map((row,i)=>({row,x:x(i),y:y(row[metric])}));
  const path=chartPoints.map((p,i)=>(i?'L':'M')+p.x.toFixed(1)+' '+p.y.toFixed(1)).join(' ');
  svg.innerHTML="<rect width='760' height='280' fill='transparent' pointer-events='all'/><line class='axis' x1='"+L+"' y1='"+(H-B)+"' x2='"+(W-R)+"' y2='"+(H-B)+"'/><path class='line' d='"+path+"'/>"+
    chartPoints.map(p=>"<circle class='point' cx='"+p.x.toFixed(1)+"' cy='"+p.y.toFixed(1)+"' r='2.1'/>").join('')+
    "<line id='hoverLine' class='hover-line' y1='"+T+"' y2='"+(H-B)+"' visibility='hidden'/><circle id='hoverDot' class='hover-dot' r='5' visibility='hidden'/>";
  svg.setAttribute('aria-label',DATA[current].name+' '+chartPeriod+' '+(metric==='nav'?'淨值':'區間報酬')+'走勢。使用左右方向鍵查看各日期數值。');
  const last=rows[rows.length-1];document.getElementById('chartNote').textContent=rows[0].date+' → '+last.date+' · '+
    (metric==='nav'?'最新淨值 '+last.nav.toFixed(4):'區間淨值變化 '+last.return_pct.toFixed(2)+'%')+
    (limited?' · 此基金可用歷史資料較短':'');
}
const chartSvg=document.getElementById('chart');
function pointFromPointer(event){const rect=chartSvg.getBoundingClientRect(),x=(event.clientX-rect.left)*760/rect.width;return chartPoints.reduce((best,p,i)=>Math.abs(p.x-x)<Math.abs(chartPoints[best].x-x)?i:best,0);}
chartSvg.addEventListener('pointermove',event=>{if(chartPoints.length)showChartPoint(pointFromPointer(event));});
chartSvg.addEventListener('pointerdown',event=>{if(chartPoints.length)showChartPoint(pointFromPointer(event));});
chartSvg.addEventListener('pointerleave',hideChartPoint);
chartSvg.addEventListener('keydown',event=>{if(!chartPoints.length||!['ArrowLeft','ArrowRight'].includes(event.key))return;event.preventDefault();showChartPoint(activePoint<0?chartPoints.length-1:Math.max(0,Math.min(chartPoints.length-1,activePoint+(event.key==='ArrowRight'?1:-1))));});
chartSvg.addEventListener('blur',hideChartPoint);
updateControls();
render();__AUTO_REFRESH__
</script></body></html>"""
    cards_html = "".join(cards) or "<p class='note'>" + (
        "資料擷取中，完成後會自動顯示排名。" if payload.get("refreshing") else
        "目前沒有可顯示的排名資料，請稍後重新整理。") + "</p>"
    universe_note = ("目前掃描 %s 檔主動式 ETF" % payload.get("universe_count", 0)
                     if captured_at else
                     "基金資料暫時無法更新" if payload.get("error") else "主動式 ETF 名單擷取中")
    return add_cafe_navigation(html.replace("<div class='periods'>%s</div>", "<div class='periods'>" + buttons + "</div>")
            .replace("__DATA_TIME__", status)
            .replace("目前掃描 %s 檔主動式 ETF", universe_note)
            .replace("<div class='leaders'>%s</div>", "<div class='leaders'>" + cards_html + "</div>")
            .replace("const DATA=%s;", "const DATA=" + safe_json + ";")
            .replace("let current=%s, metric='nav',", "let current=" + repr(first) + ", metric='nav',")
            .replace("__CHART_PERIOD__", json.dumps(period))
            .replace("__AUTO_REFRESH__", "setTimeout(()=>location.reload(),3000);" if payload.get("refreshing") else ""), "台股")
