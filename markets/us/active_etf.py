"""US active ETF ranking, refreshed on the 1st and 16th (New York time).

Universe and disclosed holdings: ETF Explorer. Period returns: TradingView.
Daily price history: ETF Explorer, with Yahoo/Nasdaq as fallback.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo

import requests

_NY = ZoneInfo("America/New_York")
_CSV_URL = "https://etfexplorer.com/screener.csv?mgmt=active"
_PRICE_URL = "https://etfexplorer.com/api/v1/etf/{}/history?days=400"
_HOLDINGS_URL = "https://etfexplorer.com/api/v1/etf/{}/holdings?limit=20"
_SCANNER_URL = "https://scanner.tradingview.com/america/scan"
_HISTORY_URL = ("https://api.nasdaq.com/api/quote/{}/historical"
                "?assetclass=etf&fromdate={}&todate={}&limit=9999")
_YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}?range=1y&interval=1d"
_HEADERS = {"User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
            "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9"}
_LOCAL = threading.local()
_LOCK = threading.Lock()
_STATE = {"running": False, "retry_at": 0.0, "error": False}
_SCHEDULER_STARTED = False
_VERSION = 2
_PERIODS = {"1m": 1, "3m": 3, "6m": 6, "1y": 12}


def _now():
    return datetime.now(_NY)


def _slot(now=None):
    now = now or _now()
    return "%04d-%02d-%02d" % (now.year, now.month, 1 if now.day < 16 else 16)


def _path():
    root = os.environ.get("US_CACHE_DIR") or (
        os.path.join(os.environ["DATA_ROOT"], "us") if os.environ.get("DATA_ROOT") else None
    ) or os.environ.get("CACHE_DIR") or os.path.join(os.path.dirname(__file__), "cache")
    return os.path.join(root, "active_etf_snapshot.json")


def _read():
    try:
        with open(_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and data.get("rankings") else None
    except (OSError, ValueError):
        return None


def _write(data):
    path = _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = "%s.%s.tmp" % (path, os.getpid())
    try:
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _get(url, timeout=18):
    session = getattr(_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        session.headers.update(_HEADERS)
        _LOCAL.session = session
    response = session.get(url, timeout=timeout)
    response.raise_for_status()
    return response


def _months_before(date, months):
    year = date.year
    month = date.month - months
    while month < 1:
        year -= 1
        month += 12
    from calendar import monthrange
    return date.replace(year=year, month=month, day=min(date.day, monthrange(year, month)[1]))


def _universe():
    rows = csv.DictReader(io.StringIO(_get(_CSV_URL, timeout=30).text))
    funds = {}
    for row in rows:
        symbol = (row.get("Symbol") or "").strip().upper()
        name = (row.get("Name") or "").strip()
        if re.fullmatch(r"[A-Z0-9]{2,7}", symbol) and name:
            funds[symbol] = name
    if not funds:
        raise ValueError("Active ETF universe is empty")
    return funds


def _history_nasdaq(symbol, start, end):
    url = _HISTORY_URL.format(symbol, start.isoformat(), end.isoformat())
    raw = ((_get(url).json().get("data") or {}).get("tradesTable") or {}).get("rows") or []
    rows = {}
    for item in raw:
        try:
            day = datetime.strptime(item["date"], "%m/%d/%Y").date()
            close = float(str(item["close"]).replace("$", "").replace(",", ""))
            if math.isfinite(close) and close > 0:
                rows[day.isoformat()] = round(close, 4)
        except (KeyError, TypeError, ValueError):
            continue
    return [{"date": day, "price": rows[day]} for day in sorted(rows)]


def _history_yahoo(symbol):
    data = _get(_YAHOO_URL.format(symbol)).json()
    chart = (data.get("chart") or {}).get("result") or []
    if not chart:
        raise ValueError("Yahoo chart is empty for %s" % symbol)
    result = chart[0]
    timestamps = result.get("timestamp") or []
    prices = (((result.get("indicators") or {}).get("quote") or [{}])[0].get("close") or [])
    rows = {}
    for timestamp, value in zip(timestamps, prices):
        try:
            price = float(value)
            if math.isfinite(price) and price > 0:
                day = datetime.fromtimestamp(int(timestamp), _NY).date().isoformat()
                rows[day] = round(price, 4)
        except (TypeError, ValueError, OverflowError):
            continue
    if len(rows) < 2:
        raise ValueError("Yahoo chart has no price history for %s" % symbol)
    return [{"date": day, "price": rows[day]} for day in sorted(rows)]


def _history_explorer(symbol):
    data = _get(_PRICE_URL.format(symbol)).json()
    rows = {}
    for item in data.get("data") or []:
        day = item.get("d")
        try:
            price = float(item.get("close"))
        except (TypeError, ValueError):
            continue
        if day and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) and math.isfinite(price) and price > 0:
            rows[day] = round(price, 4)
    if len(rows) < 2:
        raise ValueError("ETF Explorer has no price history for %s" % symbol)
    return [{"date": day, "price": rows[day]} for day in sorted(rows)]


def _history(symbol, start, end):
    try:
        return _history_explorer(symbol), "ETF Explorer"
    except Exception:
        try:
            return _history_yahoo(symbol), "Yahoo Finance"
        except Exception:
            return _history_nasdaq(symbol, start, end), "Nasdaq"


def _holdings(symbol):
    data = _get(_HOLDINGS_URL.format(symbol)).json()
    rows = []
    as_of = ""
    for item in data.get("data") or []:
        name = str(item.get("name") or "").strip()
        ticker = str(item.get("holding_symbol") or "").strip()
        try:
            weight = float(item.get("weight_pct"))
        except (TypeError, ValueError):
            continue
        if name and math.isfinite(weight):
            rows.append({"name": name, "ticker": ticker, "weight": weight})
            if not as_of and item.get("as_of"):
                as_of = str(item["as_of"])[:10].replace("-", "/")
    return {"as_of": as_of, "rows": rows}


_EXCLUDED_STRATEGY = re.compile(
    r"(?i)(?:\b(?:leveraged|inverse|ultrapro|weeklypay|single[- ]stock)\b|"
    r"\b(?:[2-9](?:\.\d+)?|1\.[1-9]\d*)\s*x\b|\b(?:daily bull|daily bear)\b|"
    r"\boption income strategy ETF\b)"
)


_SINGLE_ASSET = re.compile(
    r"(?i)\b(bitcoin|ethereum|ether|solana|xrp|cardano|chainlink|stellar|"
    r"dogecoin|litecoin|avalanche|polkadot|oil|crude)\b"
)


def _ordinary_strategy(name):
    if _EXCLUDED_STRATEGY.search(name):
        return False
    assets = {match.group(1).lower() for match in _SINGLE_ASSET.finditer(name)}
    crypto = assets - {"oil", "crude"}
    basket_words = re.search(r"(?i)\b(ecosystem|mining|miners|infrastructure|companies|equity)\b", name)
    return not (len(assets) == 1 and crypto and not basket_words)


def _ordinary_holdings(holdings):
    rows = (holdings or {}).get("rows") or []
    if not rows:
        return False
    if any(abs(row["weight"]) > 60 for row in rows):
        return False
    if sum(abs(row["weight"]) for row in rows) > 120:
        return False
    investments = [row for row in rows
                   if not re.fullmatch(r"cash(?:\s*&\s*other)?", row["name"], re.I)]
    return len(investments) >= 2


def _scanner_profiles(funds):
    columns = ["name", "description", "Perf.1M", "Perf.3M", "Perf.6M", "Perf.Y", "close", "time"]
    query = {"filter": [{"left": "type", "operation": "equal", "right": "fund"}],
             "options": {"lang": "en"}, "columns": columns, "range": [0, 10000]}
    response = requests.post(_SCANNER_URL, json=query, headers=_HEADERS, timeout=35)
    response.raise_for_status()
    result = response.json()
    raw = result.get("data") or []
    if len(raw) < result.get("totalCount", 0):
        raise ValueError("TradingView scanner result is incomplete")
    profiles = {}
    recent = _now().date() - timedelta(days=7)
    for item in raw:
        values = item.get("d") or []
        if len(values) != len(columns):
            continue
        symbol = str(values[0] or "").upper()
        exchange = str(item.get("s") or "").split(":", 1)[0]
        if symbol not in funds or exchange not in {"AMEX", "NASDAQ", "NYSE", "CBOE"}:
            continue
        try:
            source_date = datetime.fromtimestamp(int(values[7]), _NY).date()
            close = float(values[6])
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        if source_date < recent or not math.isfinite(close) or close <= 0:
            continue
        returns = {}
        for period, value in zip(_PERIODS, values[2:6]):
            try:
                number = float(value)
                if math.isfinite(number):
                    returns[period] = round(number, 4)
            except (TypeError, ValueError):
                continue
        if returns:
            profiles[symbol] = {"symbol": symbol, "name": funds[symbol],
                                "returns": returns, "as_of": source_date.isoformat(),
                                "source": "TradingView"}
    if not profiles:
        raise ValueError("No matching active ETFs in TradingView scanner")
    return profiles


def _build():
    funds = _universe()
    now = _now()
    start = _months_before(now.date(), 12) - timedelta(days=10)
    end = now.date()
    profiles = _scanner_profiles(funds)
    ordered = {}
    for period in _PERIODS:
        eligible = (item for item in profiles.items()
                    if period in item[1]["returns"] and _ordinary_strategy(item[1]["name"]))
        ordered[period] = [symbol for symbol, _ in sorted(
            eligible, key=lambda item: item[1]["returns"][period], reverse=True)]
    rankings = {period: [] for period in _PERIODS}
    cursors = {period: 0 for period in _PERIODS}
    holdings = {}
    with ThreadPoolExecutor(max_workers=10) as pool:
        while any(len(rankings[period]) < 5 and cursors[period] < len(ordered[period])
                  for period in _PERIODS):
            batch = set()
            for period in _PERIODS:
                if len(rankings[period]) >= 5:
                    continue
                next_cursor = min(cursors[period] + 12, len(ordered[period]))
                batch.update(ordered[period][cursors[period]:next_cursor])
                cursors[period] = next_cursor
            futures = {pool.submit(_holdings, symbol): symbol
                       for symbol in batch if symbol not in holdings}
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    holdings[symbol] = future.result()
                except Exception:
                    logging.exception("US active ETF holdings failed: %s", symbol)
                    holdings[symbol] = None
            for period in _PERIODS:
                rankings[period] = [
                    symbol for symbol in ordered[period][:cursors[period]]
                    if _ordinary_holdings(holdings.get(symbol))
                ][:5]
    leaders = set().union(*map(set, rankings.values()))
    details = {symbol: {"holdings": holdings[symbol]} for symbol in leaders}
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = {pool.submit(_history, symbol, start, end): symbol for symbol in leaders}
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                details[symbol]["prices"], details[symbol]["price_source"] = future.result()
            except Exception:
                logging.exception("US active ETF prices failed: %s", symbol)
    return {"schema_version": _VERSION, "slot": _slot(now),
            "captured_at": _now().isoformat(timespec="minutes"),
            "universe_count": len(funds), "priced_count": len(profiles),
            "profiles": {symbol: profiles[symbol] for symbol in leaders},
            "rankings": rankings, "details": details}


def _refresh():
    try:
        _write(_build())
        with _LOCK:
            _STATE.update(error=False, retry_at=0.0)
    except Exception:
        logging.exception("US active ETF refresh failed")
        with _LOCK:
            _STATE.update(error=True, retry_at=time.time() + 15 * 60)
    finally:
        with _LOCK:
            _STATE["running"] = False


def _schedule_refresh():
    with _LOCK:
        if _STATE["running"] or time.time() < _STATE["retry_at"]:
            return
        _STATE["running"] = True
    threading.Thread(target=_refresh, name="us-active-etf-refresh", daemon=True).start()


def _ensure_scheduler():
    global _SCHEDULER_STARTED
    with _LOCK:
        if _SCHEDULER_STARTED:
            return
        _SCHEDULER_STARTED = True
    def run():
        while True:
            now = _now()
            if now.day < 16:
                next_run = now.replace(day=16, hour=0, minute=0, second=0, microsecond=0)
            else:
                next_run = (now.replace(day=28) + timedelta(days=4)).replace(
                    day=1, hour=0, minute=0, second=0, microsecond=0)
            threading.Event().wait(max(1, (next_run - now).total_seconds()))
            _schedule_refresh()
    threading.Thread(target=run, name="us-active-etf-scheduler", daemon=True).start()


def page_payload(period="6m"):
    period = period if period in _PERIODS else "6m"
    _ensure_scheduler()
    snapshot = _read()
    stale = not snapshot or snapshot.get("slot") != _slot() or snapshot.get("schema_version") != _VERSION
    if stale:
        _schedule_refresh()
    snapshot = snapshot or {}
    if snapshot.get("schema_version") != _VERSION:
        snapshot = {}
    profiles = snapshot.get("profiles") or {}
    details = snapshot.get("details") or {}
    leaders = [{**profiles[symbol], "rank": rank, **details.get(symbol, {})}
               for rank, symbol in enumerate((snapshot.get("rankings") or {}).get(period, []), 1)
               if symbol in profiles]
    with _LOCK:
        state = dict(_STATE)
    return {"period": period, "leaders": leaders, "universe_count": snapshot.get("universe_count", 0),
            "priced_count": snapshot.get("priced_count", 0), "captured_at": snapshot.get("captured_at", ""),
            "stale": stale, "refreshing": state["running"], "error": state["error"]}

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
    base_path = payload.get("base_path") if payload.get("base_path") in ("", "/us") else ""
    leaders = payload.get("leaders", [])
    period_labels = {"1m":"1 個月","3m":"3 個月","6m":"6 個月","1y":"1 年"}
    buttons = "".join(
        "<a class='period %s' href='%s/active-etfs?period=%s'>%s</a>" %
        ("on" if period == p else "", base_path, p, label)
        for p, label in period_labels.items()
    )
    cards = []
    data_blob = {}
    captured_at = payload.get("captured_at") or ""
    try:
        fetched_label = datetime.fromisoformat(captured_at).astimezone(_NY).strftime("%Y/%m/%d %H:%M")
    except ValueError:
        fetched_label = "尚無資料"
    status = "資料擷取時間：%s（紐約時間）。每月 1 日與 16 日起重新整理。" % escape(fetched_label)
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
            "<div class='ret'>%s：<b>%s%%</b></div><small class='source-date'>價格資料日：%s · %s</small></div>"
            "<button type='button' onclick=\"selectFund('%s')\">查看收盤價與持股</button></article>" %
            (sym, r["rank"], name, sym, period_labels.get(period, period),
             "—" if ret is None else ("%.2f" % ret), escape(r.get("as_of") or "未標示"),
             escape(r.get("source") or "未標示"), sym)
        )
        data_blob[r["symbol"]] = {"prices": r.get("prices") or [],
                                  "price_source": r.get("price_source") or "未標示",
                                  "holdings_html": holding_rows,
                                  "holdings_as_of": r.get("holdings", {}).get("as_of") or "未標示",
                                  "name": r.get("name") or r["symbol"]}
    safe_json = json.dumps(data_blob, ensure_ascii=False).replace("</", "<\\/")
    first = leaders[0]["symbol"] if leaders else ""
    html = """<!doctype html><html lang='zh-Hant-TW'><head><meta charset='utf-8'>
<meta name='viewport' content='width=device-width,initial-scale=1'><meta name='robots' content='noindex,follow'>
<title>美股主動式 ETF 報酬率統計｜Stock Coffee</title>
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
<div class='top'><a href='__HOME_URL__'>← 美股咖啡館</a></div>
<section class='hero'><h1>主動式 ETF 報酬率統計</h1>
<p>從 ETF Explorer 主動式篩選器所列的美國掛牌 ETF 中，依所選期間的市價報酬排序，只顯示前五名。點選基金可查看 1、3、6 個月或 1 年的價格走勢、區間報酬，以及公開持股比例。</p>
<div class='periods'>%s</div><p class='note data-time'>__DATA_TIME__</p><p class='note'>目前掃描 __UNIVERSE__ 檔主動式 ETF，其中 __PRICED__ 檔取得可用期間報酬；排名只納入有完整期間數值、至少兩筆非現金持股，且個別持股比重不超過 60% 的基金；依公開名稱與持股資料排除可辨識的槓桿、反向及單一標的策略；持股絕對權重合計超過 120% 也不列入。持股資料無法取得時，基金暫不列入排名。報酬為市價變動，未計配息；持股是資料來源最近公布的部位，並非即時持股。資料來源：<a href='https://etfexplorer.com/screener?mgmt=active'>ETF Explorer</a> 名單、持股與走勢；<a href='https://www.tradingview.com/etf-screener/'>TradingView</a> 期間報酬。走勢備援來源為 Yahoo Finance 和 Nasdaq。</p></section>
<section class='panel'><div class='leaders'>%s</div></section>
<section class='panel'><div class='detail-grid'><div class='chart-wrap'><h2 id='detailTitle'>基金收盤價</h2>
<div class='tabs'><button id='navTab' class='on' onclick="setMetric('price')">收盤價</button><button id='retTab' onclick="setMetric('return_pct')">區間報酬</button></div>
<div class='chart-periods' role='group' aria-label='圖表期間'><span>圖表期間</span><button type='button' data-chart-period='1m' onclick="setChartPeriod('1m')">1 個月</button><button type='button' data-chart-period='3m' onclick="setChartPeriod('3m')">3 個月</button><button type='button' data-chart-period='6m' onclick="setChartPeriod('6m')">6 個月</button><button type='button' data-chart-period='1y' onclick="setChartPeriod('1y')">1 年</button></div>
<div class='chart-plot'><svg id='chart' viewBox='0 0 760 280' preserveAspectRatio='none' tabindex='0' role='img'></svg><div id='chartTooltip' class='chart-tooltip' role='status' aria-live='polite' hidden></div></div><div class='note' id='chartNote'></div><p class='note chart-method'>圖表的區間報酬以圖中首末收盤價計算；上方排名採 TradingView 的期間報酬。資料時間與計算基準可能不同，兩者數值可能略有差異。</p></div>
<div><h2>最新持股比例</h2><p class='note' id='holdingsDate'></p><div style='max-height:380px;overflow:auto'><table><thead><tr><th>成分股</th><th>比例</th></tr></thead><tbody id='holdings'></tbody></table></div></div></div></section>
</main><script>
const DATA=%s; let current=%s, metric='price', chartPeriod=__CHART_PERIOD__, chartPoints=[], activePoint=-1;
const CHART_MONTHS={'1m':1,'3m':3,'6m':6,'1y':12};
function updateControls(){
  document.getElementById('navTab').classList.toggle('on',metric==='price');
  document.getElementById('retTab').classList.toggle('on',metric==='return_pct');
  for(const button of document.querySelectorAll('[data-chart-period]')){
    const on=button.dataset.chartPeriod===chartPeriod;
    button.classList.toggle('on',on);button.setAttribute('aria-pressed',String(on));
  }
}
function selectFund(sym){current=sym;metric='price';updateControls();render();}
function setMetric(value){metric=value;updateControls();renderChart();}
function setChartPeriod(value){if(!CHART_MONTHS[value])return;chartPeriod=value;updateControls();renderChart();}
function render(){const d=DATA[current];if(!d)return;document.getElementById('detailTitle').textContent=d.name+' '+current;document.getElementById('holdingsDate').textContent='持股資料日：'+d.holdings_as_of;document.getElementById('holdings').innerHTML=d.holdings_html;renderChart();}
function chartWindow(data){
  const all=(data?.prices||[]).filter(r=>/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(r.date)&&Number.isFinite(Number(r.price))&&Number(r.price)>0).sort((a,b)=>a.date.localeCompare(b.date));
  if(!all.length)return {rows:[],limited:false};
  const [year,month,day]=all[all.length-1].date.split('-').map(Number);
  const cutoff=new Date(Date.UTC(year,month-1,1));cutoff.setUTCMonth(cutoff.getUTCMonth()-CHART_MONTHS[chartPeriod]);
  const lastDay=new Date(Date.UTC(cutoff.getUTCFullYear(),cutoff.getUTCMonth()+1,0)).getUTCDate();cutoff.setUTCDate(Math.min(day,lastDay));
  const cutoffText=[cutoff.getUTCFullYear(),String(cutoff.getUTCMonth()+1).padStart(2,'0'),String(cutoff.getUTCDate()).padStart(2,'0')].join('-');
  const firstInWindow=all.findIndex(r=>r.date>=cutoffText);
  const start=Math.max(0,firstInWindow);
  const windowRows=all.slice(start),base=Number(windowRows[0]?.price);
  return {rows:windowRows.map(r=>({...r,price:Number(r.price),return_pct:(Number(r.price)/base-1)*100})),limited:all[0].date>cutoffText};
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
  for(const label of ['收盤價 '+point.row.price.toFixed(4),'區間報酬 '+point.row.return_pct.toFixed(2)+'%']){
    const span=document.createElement('span');span.textContent=label;tip.appendChild(span);
  }
  const px=point.x/760*rect.width,py=point.y/280*rect.height;
  tip.style.left=Math.max(85,Math.min(rect.width-85,px))+'px';tip.style.top=(py<90?py+14:py-8)+'px';
  tip.style.transform=py<90?'translateX(-50%)':'translate(-50%,-100%)';tip.hidden=false;
}
function renderChart(){
  hideChartPoint();activePoint=-1;
  const {rows,limited}=chartWindow(DATA[current]),svg=document.getElementById('chart');
  if(rows.length<2){chartPoints=[];svg.innerHTML='';document.getElementById('chartNote').textContent='目前沒有足夠收盤價歷史資料。';return;}
  const vals=rows.map(r=>r[metric]),min=Math.min(...vals),max=Math.max(...vals),pad=(max-min||1)*.08,lo=min-pad,hi=max+pad,W=760,H=280,L=42,R=12,T=16,B=30;
  const x=i=>L+i*(W-L-R)/(rows.length-1),y=v=>T+(hi-v)*(H-T-B)/(hi-lo||1);
  chartPoints=rows.map((row,i)=>({row,x:x(i),y:y(row[metric])}));
  const path=chartPoints.map((p,i)=>(i?'L':'M')+p.x.toFixed(1)+' '+p.y.toFixed(1)).join(' ');
  svg.innerHTML="<rect width='760' height='280' fill='transparent' pointer-events='all'/><line class='axis' x1='"+L+"' y1='"+(H-B)+"' x2='"+(W-R)+"' y2='"+(H-B)+"'/><path class='line' d='"+path+"'/>"+
    chartPoints.map(p=>"<circle class='point' cx='"+p.x.toFixed(1)+"' cy='"+p.y.toFixed(1)+"' r='2.1'/>").join('')+
    "<line id='hoverLine' class='hover-line' y1='"+T+"' y2='"+(H-B)+"' visibility='hidden'/><circle id='hoverDot' class='hover-dot' r='5' visibility='hidden'/>";
  svg.setAttribute('aria-label',DATA[current].name+' '+chartPeriod+' '+(metric==='price'?'收盤價':'區間報酬')+'走勢。使用左右方向鍵查看各日期數值。');
  const last=rows[rows.length-1];document.getElementById('chartNote').textContent=rows[0].date+' → '+last.date+' · '+
    (metric==='price'?'最新收盤價 '+last.price.toFixed(4):'區間收盤價變化 '+last.return_pct.toFixed(2)+'%')+
    ' · '+DATA[current].price_source+(limited?' · 此基金可用歷史資料較短':'');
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
    return add_cafe_navigation(html.replace("<div class='periods'>%s</div>", "<div class='periods'>" + buttons + "</div>")
            .replace("__DATA_TIME__", status)
            .replace("__UNIVERSE__", str(payload.get("universe_count", 0)))
            .replace("__PRICED__", str(payload.get("priced_count", 0)))
            .replace("__HOME_URL__", base_path + "/")
            .replace("<div class='leaders'>%s</div>", "<div class='leaders'>" + cards_html + "</div>")
            .replace("const DATA=%s;", "const DATA=" + safe_json + ";")
            .replace("let current=%s, metric='price',", "let current=" + repr(first) + ", metric='price',")
            .replace("__CHART_PERIOD__", json.dumps(period))
            .replace("__AUTO_REFRESH__", "setTimeout(()=>location.reload(),3000);" if payload.get("refreshing") else ""), "美股", base_path)
