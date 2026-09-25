# -*- coding: utf-8 -*-
"""Taiwan active ETF top-five research page.

Ranking source: MoneyDJ return analysis.
Universe discovery: TWSE ETF weekly report, filtered to names containing 主動.
Detail source: MoneyDJ NAV and holdings pages.
"""
from __future__ import annotations

import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from html import escape
from io import StringIO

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


def _get_html(url):
    last_exc = None
    for _ in range(2):
        try:
            r = requests.get(url, headers=HEADERS, timeout=15)
            r.raise_for_status()
            if len(r.text or "") < 200:
                raise ValueError("unexpectedly short html")
            return r.text
        except Exception as exc:
            last_exc = exc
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
        symbols = list(FALLBACK_ACTIVE_ETFS)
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
            out["as_of"] = m.group(1) if m else ""
            break
        # Pull display name from page title-like table text if available.
        for table in tables:
            joined = " ".join(str(x) for x in table.astype(str).values.flatten()[:20])
            m = re.search(r"主動[^\s〈(]{2,20}", joined)
            if m:
                out["name"] = m.group(0)
                break
    except Exception:
        pass
    return _cache_set(key, out)


def top_five(period="6m"):
    period = period if period in {"1m","3m","6m","1y"} else "6m"
    key = "top5:" + period
    cached = _cache_get(key, 4 * 3600)
    if cached is not None:
        return cached
    rows = []
    symbols = discover_active_etfs()
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(fetch_return_profile, s): s for s in symbols}
        for fut in as_completed(futs):
            try:
                r = fut.result()
                val = r.get("returns", {}).get(period)
                if val is not None and math.isfinite(val):
                    rows.append(r)
            except Exception:
                continue
    rows.sort(key=lambda r: r["returns"][period], reverse=True)
    return _cache_set(key, rows[:5])


def fetch_nav_history(symbol):
    key = "nav:" + symbol
    cached = _cache_get(key, 4 * 3600)
    if cached is not None:
        return cached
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
        rows = []
    rows = list(reversed(rows[:30]))
    if rows:
        base = rows[0]["nav"]
        for r in rows:
            r["return_pct"] = round((r["nav"] / base - 1) * 100, 2) if base else None
    return _cache_set(key, rows)


def fetch_holdings(symbol):
    key = "hold:" + symbol
    cached = _cache_get(key, 4 * 3600)
    if cached is not None:
        return cached
    rows, as_of = [], ""
    try:
        for table in _read_tables(MONEYDJ_HOLD.format(symbol=symbol)):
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
        rows = []
    return _cache_set(key, {"as_of": as_of, "rows": rows[:20]})


def page_payload(period="6m"):
    leaders = top_five(period)
    out = []
    with ThreadPoolExecutor(max_workers=5) as ex:
        nav_f = {r["symbol"]: ex.submit(fetch_nav_history, r["symbol"]) for r in leaders}
        hold_f = {r["symbol"]: ex.submit(fetch_holdings, r["symbol"]) for r in leaders}
        for rank, row in enumerate(leaders, 1):
            sym = row["symbol"]
            out.append({
                **row,
                "rank": rank,
                "nav": nav_f[sym].result(),
                "holdings": hold_f[sym].result(),
            })
    return {"period": period, "leaders": out, "universe_count": len(discover_active_etfs())}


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
            "<div class='ret'>%s：<b>%s%%</b></div></div>"
            "<button type='button' onclick=\"selectFund('%s')\">查看淨值與持股</button></article>" %
            (sym, r["rank"], name, sym, period_labels.get(period, period),
             "—" if ret is None else ("%.2f" % ret), sym)
        )
        data_blob[r["symbol"]] = {"nav": r.get("nav") or [], "holdings_html": holding_rows,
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
main{max-width:1120px;margin:auto;padding:24px 18px 60px}.top a{color:var(--green);font-weight:850;text-decoration:none}
.hero,.panel,.fund-card{background:var(--foam);border:1px solid var(--grounds);border-radius:18px}.hero,.panel{padding:20px;margin-top:16px}.hero h1{margin:0 0 8px}.hero p,.note{color:var(--mocha);line-height:1.7}
.periods{display:flex;gap:8px;flex-wrap:wrap;margin-top:14px}.period{padding:9px 13px;border:1px solid var(--grounds);border-radius:999px;color:var(--espresso);text-decoration:none;font-weight:800}.period.on{background:var(--green);color:white;border-color:var(--green)}
.leaders{display:grid;gap:10px;margin-top:14px}.fund-card{display:grid;grid-template-columns:52px 1fr auto;align-items:center;gap:12px;padding:14px}.rank{font-size:22px;font-weight:900;color:var(--caramel)}h2{margin:0}.fund-card h2{font-size:17px}.fund-card h2 small{color:var(--mocha);font-size:12px}.ret{margin-top:5px;color:var(--mocha)}.fund-card button{border:0;border-radius:10px;padding:10px 12px;background:var(--green);color:#fff;font-weight:800}
.detail-grid{display:grid;grid-template-columns:1.5fr 1fr;gap:14px}.chart-wrap{min-height:340px}.tabs{display:flex;gap:8px;margin:10px 0}.tabs button{border:1px solid var(--grounds);background:white;border-radius:9px;padding:8px 10px;font-weight:800}.tabs button.on{background:var(--caramel);color:white}
svg{width:100%;height:280px;overflow:visible}.axis{stroke:#b9aa96}.line{fill:none;stroke:var(--green);stroke-width:3}.point{fill:var(--caramel)}
table{width:100%;border-collapse:collapse}th,td{padding:9px 6px;border-bottom:1px solid var(--grounds);font-size:13px;text-align:left}th:last-child,td:last-child{text-align:right}
@media(max-width:760px){.fund-card{grid-template-columns:42px 1fr}.fund-card button{grid-column:1/-1}.detail-grid{grid-template-columns:1fr}}
</style></head><body><main>
<div class='top'><a href='/'>← 台股咖啡館</a></div>
<section class='hero'><h1>主動式 ETF 報酬率統計</h1>
<p>從台灣上市主動式 ETF 中，依所選期間的淨值報酬率排序，只顯示前五名。點選基金可查看近 30 個交易日淨值變化、同期累積報酬，以及最新持股比例。</p>
<div class='periods'>%s</div><p class='note'>目前掃描 %s 檔主動式 ETF；排名只納入有完整期間數值的基金。資料來源：TWSE ETF 公開資料與 MoneyDJ。</p></section>
<section class='panel'><div class='leaders'>%s</div></section>
<section class='panel'><div class='detail-grid'><div class='chart-wrap'><h2 id='detailTitle'>基金淨值</h2>
<div class='tabs'><button id='navTab' class='on' onclick="setMetric('nav')">淨值</button><button id='retTab' onclick="setMetric('return_pct')">同期投報率</button></div>
<svg id='chart' viewBox='0 0 760 280' preserveAspectRatio='none'></svg><div class='note' id='chartNote'></div></div>
<div><h2>最新持股比例</h2><div style='max-height:380px;overflow:auto'><table><thead><tr><th>成分股</th><th>比例</th></tr></thead><tbody id='holdings'></tbody></table></div></div></div></section>
</main><script>
const DATA=%s; let current=%s, metric='nav';
function esc(s){return String(s??'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));}
function selectFund(sym){current=sym; metric='nav';document.getElementById('navTab').classList.add('on');document.getElementById('retTab').classList.remove('on');render();}
function setMetric(m){metric=m;document.getElementById('navTab').classList.toggle('on',m==='nav');document.getElementById('retTab').classList.toggle('on',m==='return_pct');renderChart();}
function render(){const d=DATA[current];if(!d)return;document.getElementById('detailTitle').textContent=d.name+' '+current;document.getElementById('holdings').innerHTML=d.holdings_html;renderChart();}
function renderChart(){const d=DATA[current],rows=(d?.nav||[]).filter(r=>Number.isFinite(Number(r[metric])));const svg=document.getElementById('chart');if(rows.length<2){svg.innerHTML='';document.getElementById('chartNote').textContent='目前沒有足夠淨值歷史資料。';return}
const vals=rows.map(r=>Number(r[metric])),min=Math.min(...vals),max=Math.max(...vals),pad=(max-min||1)*.08,lo=min-pad,hi=max+pad,W=760,H=280,L=42,R=12,T=16,B=30;
const x=i=>L+i*(W-L-R)/(rows.length-1),y=v=>T+(hi-v)*(H-T-B)/(hi-lo||1);let path=rows.map((r,i)=>(i?'L':'M')+x(i).toFixed(1)+' '+y(Number(r[metric])).toFixed(1)).join(' ');
svg.innerHTML="<line class='axis' x1='"+L+"' y1='"+(H-B)+"' x2='"+(W-R)+"' y2='"+(H-B)+"'/><path class='line' d='"+path+"'/>"+rows.map((r,i)=>"<circle class='point' cx='"+x(i).toFixed(1)+"' cy='"+y(Number(r[metric])).toFixed(1)+"' r='2.5'/>").join('');
document.getElementById('chartNote').textContent=rows[0].date+' → '+rows[rows.length-1].date+' · '+(metric==='nav'?'最新淨值 '+rows[rows.length-1].nav:'同期報酬 '+rows[rows.length-1].return_pct+'%');}
render();
</script></body></html>"""
    return (html.replace("%s", "__UNUSED__", 0)
            .replace("<div class='periods'>%s</div>", "<div class='periods'>" + buttons + "</div>")
            .replace("目前掃描 %s 檔主動式 ETF", "目前掃描 " + str(payload.get("universe_count", 0)) + " 檔主動式 ETF")
            .replace("<div class='leaders'>%s</div>", "<div class='leaders'>" + "".join(cards) + "</div>")
            .replace("const DATA=%s;", "const DATA=" + safe_json + ";")
            .replace("let current=%s, metric='nav';", "let current=" + repr(first) + ", metric='nav';"))
