"""當沖模擬器用的「近 60 個交易日日K」資料包。

純函式、不連外：抓資料的函式由呼叫端傳進來（app.py 傳 `_stock_risk_daily`），
所以測試可以用假資料驗證。

資料包格式（前端 static/daytrade/real.js 讀取）：
    {"asof": "2026-10-22",            # 資料包裡最新的交易日
     "dates": ["2026-07-30", ...],     # 升冪，最多 max_days 天
     "stocks": [{"c": "2330", "n": "台積電", "i": "半導體業", "m": "tse",
                 "cap": 12345.6,       # 市值（億）
                 "d": [[o, h, l, c, 張數] 或 None, ...]}]}   # 與 dates 一一對應
"""
from datetime import datetime

MAX_DAYS = 60
MIN_DAYS_PER_STOCK = 20


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and v > 0 else None


def _bar(rec):
    """{'open','high','low','close','volume'} → [o,h,l,c,張]；資料不合理回 None。"""
    if not isinstance(rec, dict):
        return None
    o, h, l, c = (_num(rec.get(k)) for k in ("open", "high", "low", "close"))
    if None in (o, h, l, c):
        return None
    # 最高／最低要包住開收；來源偶爾差一個 tick，這裡校正而不是丟掉
    h = max(h, o, c)
    l = min(l, o, c)
    try:
        lots = int(round(float(rec.get("volume") or 0) / 1000.0))
    except (TypeError, ValueError):
        lots = 0
    return [round(o, 2), round(h, 2), round(l, 2), round(c, 2), max(0, lots)]


def build_bundle(top_rows, fetch_daily, max_days=MAX_DAYS, progress=None):
    """top_rows：[(code, name, cap億, 產業, name_en, market), ...]（市值大到小）。
    fetch_daily(code) → {YYYY-MM-DD: {open, high, low, close, volume(股)}}。
    """
    per = []
    count = {}
    total = len(top_rows)
    for idx, row in enumerate(top_rows):
        code, name, cap, industry = row[0], row[1], row[2], row[3]
        market = row[5] if len(row) > 5 else ""
        try:
            raw = fetch_daily(code) or {}
        except Exception:
            raw = {}
        bars = {}
        for date, rec in raw.items():
            b = _bar(rec)
            if b:
                bars[str(date)[:10]] = b
        if len(bars) >= MIN_DAYS_PER_STOCK:
            per.append((code, name, industry, market, cap, bars))
            for d in bars:
                count[d] = count.get(d, 0) + 1
        if progress:
            progress(idx + 1, total)
    return assemble(per, count, max_days)


def assemble(per, count, max_days=MAX_DAYS):
    """把逐檔資料對齊到共同的交易日軸。"""
    if not per:
        return {"asof": "", "dates": [], "stocks": []}
    # 只有少數股票有資料的日期（例如單檔補資料造成的雜訊日）不算交易日
    need = max(1, int(len(per) * 0.5))
    dates = sorted(d for d, n in count.items() if n >= need)[-max_days:]
    stocks = []
    for code, name, industry, market, cap, bars in per:
        series = [bars.get(d) for d in dates]
        if sum(1 for x in series if x) < MIN_DAYS_PER_STOCK:
            continue
        stocks.append({"c": code, "n": name, "i": industry or "其他",
                       "m": market, "cap": round(float(cap or 0), 1),
                       "d": series})
    return {"asof": dates[-1] if dates else "", "dates": dates,
            "stocks": stocks}


def default_sim_date(dates, today_iso):
    """模擬器預設交易日：資料裡「嚴格早於今天」的最新一天。

    網站的 API 資料可能比真實時間慢一天，所以預設再往前退一天比較安全；
    今天當天的資料即使已抓到也不拿來當預設。
    沒有任何早於今天的日期時回傳最舊的一天（至少要能開起來）。
    """
    older = [d for d in dates if d < today_iso]
    if older:
        return older[-1]
    return dates[0] if dates else ""


def bundle_covers(bundle, expected_iso):
    """資料包是否已涵蓋應有的最後一個交易日。"""
    return bool(bundle and bundle.get("asof") and bundle["asof"] >= expected_iso)


def valid_iso(s):
    try:
        datetime.strptime(str(s), "%Y-%m-%d")
        return True
    except ValueError:
        return False
