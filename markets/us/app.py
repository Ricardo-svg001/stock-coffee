#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""美股咖啡館 US Stock Coffee — 強勢股與拉回選股（資料層＋篩選邏輯）

架構刻意與台股版對齊，方便日後兩邊互相移植：
  · 單一 Flask 檔 + 內嵌前端（前端稍後補）
  · 檔案快取 _load_cache / _save_cache，帶 TTL
  · 背景 JOBS + 輪詢，避免長時間請求卡住

資料來源（皆免費、免金鑰，各自封裝成獨立函式，日後要換來源只改那一支）：
  · 股票清單／市值／產業 → Nasdaq 官方篩選器 API
  · 每日收盤價           → Stooq CSV

均線採美股習慣：10 / 20 / 50 / 150
  50MA  ≈ 台股季線的地位
  150MA 用來看中長期趨勢（歐尼爾／Minervini 的趨勢模板也用這條）
"""

import csv
import hashlib
import hmac
import io
import json
import math
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import escape as html_escape
from urllib.parse import quote, urlparse

import requests
import holidays
from flask import Flask, jsonify, request, render_template_string, redirect

_DEFAULT_BUY_ME_A_COFFEE_URL = "https://buymeacoffee.com/stock.coffee"


def _buy_me_a_coffee_url():
    """Read a deploy-time support URL without permitting a non-BMC redirect."""
    raw = os.environ.get("BUY_ME_A_COFFEE_URL",
                         _DEFAULT_BUY_ME_A_COFFEE_URL).strip()
    parsed = urlparse(raw)
    if (parsed.scheme == "https"
            and parsed.netloc.lower() in {"buymeacoffee.com", "www.buymeacoffee.com"}
            and parsed.path.strip("/")):
        return raw
    return _DEFAULT_BUY_ME_A_COFFEE_URL


BUY_ME_A_COFFEE_URL = _buy_me_a_coffee_url()

# ---------------------------------------------------------------- 基本設定

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _leverage_module():
    """Load diagnostics beside this file, independent of gateway/test cwd."""
    import importlib.util
    import sys
    name = "stock_coffee_us_leverage_watch"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, os.path.join(BASE_DIR, "leverage_watch.py"))
        if spec is None or spec.loader is None:
            raise ImportError("unable to load leverage_watch.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules[name] = module
    return sys.modules[name]


CACHE_DIR = os.environ.get("CACHE_DIR") or os.path.join(BASE_DIR, "cache")
os.makedirs(CACHE_DIR, exist_ok=True)

APP_VERSION = "2026.09.20.3"
BUILD_COMMIT = (os.environ.get("RENDER_GIT_COMMIT") or "local")[:12]
BUILD_BRANCH = os.environ.get("RENDER_GIT_BRANCH") or "local"
BUILD_STARTED_AT = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
BREAKOUT_STRUCTURE_FILE = os.path.join(BASE_DIR, "breakout_structure_seed.json")
BREAKOUT_STRUCTURE_CACHE = "breakout_structure_seed_v4.json"
INDUSTRY_TAXONOMY_FILE = os.path.join(BASE_DIR, "industry_taxonomy_seed.json")
DEDUCTION_INDEX_SEED_FILE = os.path.join(BASE_DIR, "deduction_index_10y_seed.json")
FINRA_MARGIN_SEED_FILE = os.path.join(BASE_DIR, "finra_margin_debt_seed.json")
_INDUSTRY_TAXONOMY_MEMO = {"mtime": None, "data": None}
_FINRA_SEED_MEMO = {"mtime": None, "data": None}
STRUCTURE_VERSION = 4
STRUCTURE_REBASE_MIN_SESSIONS = 20
STRUCTURE_PERIODS = {"6m": 126, "1y": 252, "2y": 504, "5y": 1260}
_BREAKOUT_STRUCTURE_MEMO = {"mtime": None, "path": None, "rows": {}, "meta": {}}


def _build_info():
    return {"version": APP_VERSION, "commit": BUILD_COMMIT,
            "branch": BUILD_BRANCH, "started_at": BUILD_STARTED_AT}


def _build_badge_html():
    return ("<div class='site-version'>Version %s · commit %s · 本次服務啟動 %s</div>"
            % (APP_VERSION, BUILD_COMMIT, BUILD_STARTED_AT))

# 清掉先前異常中斷留下的暫存檔（舊版共用檔名時會留下垃圾）
for _f in os.listdir(CACHE_DIR):
    if _f.endswith(".tmp"):
        try:
            os.remove(os.path.join(CACHE_DIR, _f))
        except Exception:
            pass

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}

# 美股均線組合。改這裡即可，align_label 與前端選項都跟著走。
MA_SET = (10, 20, 50, 150)
MA_NAMES = {10: "10-day", 20: "20-day", 50: "50-day", 150: "150-day"}
MA_NAMES_ZH = {10: "10日線", 20: "20日線", 50: "50日線", 150: "150日線"}

# 要保留幾個交易日的歷史。
# 5 年 ≈ 1,260 個交易日 —— 支援到「5 年新高」，也涵蓋所有均線與 RS 需求。
#
# ⚠️ 加大這個值只影響「第一次抓取」；之後每天只補新的交易日（見 get_history）。
#    但**改這個常數會讓現有快取全部被判定為「太短」而整段重抓** ——
#    300 檔約 6 分鐘。這是一次性的，不是每天都會發生。
#
# ⚠️⚠️ **改這個值時，`NH_TIERS` 的最長級距必須跟著檢查。**
#    級距比 HIST_DAYS 長的話，`new_high_label()` 會因為 `len(closes) < n` 永遠跳過它，
#    結果是**那一級靜悄悄地永遠不會出現** —— 不會報錯，只是不見了。
#    2026-08-06 從 780（3 年）拉到 1260（5 年）就是為了讓「5 年新高」真的算得出來。
HIST_DAYS = 1260


# ---------------------------------------------------------------- 中文對照

# 產業與公司名稱的中英對照。放在外部 JSON，改完重啟即可，不必動程式。
# 找不到對照就回退英文原名 —— 不會空白，也不會擋住新上市的公司。
TRANS_FILE = os.path.join(BASE_DIR, "translations.json")
_TRANS = {"sectors": {}, "companies": {}}


def load_translations():
    global _TRANS
    try:
        with open(TRANS_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        _TRANS = {"sectors": d.get("sectors") or {},
                  "companies": d.get("companies") or {}}
    except Exception:
        _TRANS = {"sectors": {}, "companies": {}}
    return _TRANS


def zh_sector(en):
    return _TRANS["sectors"].get(en) or en


def zh_company(symbol, en):
    return _TRANS["companies"].get(symbol.upper()) or en


load_translations()


# ---------------------------------------------------------------- 快取

def _load_cache(name, max_age_hours):
    """max_age_hours=None 表示不管多舊都讀出來（增量更新時要拿舊資料來接）。"""
    p = os.path.join(CACHE_DIR, name)
    if not os.path.exists(p):
        return None
    if max_age_hours is None or time.time() - os.path.getmtime(p) < max_age_hours * 3600:
        try:
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    return None


def _save_cache(name, data):
    """原子寫入快取。

    ⚠️ **暫存檔名必須唯一**。背景預抓與使用者的篩選可能同時處理同一檔股票
    （兩邊都會呼叫 get_history / get_fundamentals），若共用 `name + ".tmp"`，
    先完成的那個會把暫存檔 rename 走，後完成的 `os.replace` 就會丟
    `FileNotFoundError: … fund_KO.json.tmp -> fund_KO.json`，整個篩選失敗。
    加上 uuid 讓每次寫入有自己的暫存檔，就不會互相搶。
    """
    dst = os.path.join(CACHE_DIR, name)
    tmp = "%s.%s.tmp" % (dst, uuid.uuid4().hex[:8])
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, dst)
    except Exception:
        # 寫快取失敗不該讓整個篩選壞掉 —— 下次再抓就好
        try:
            os.remove(tmp)
        except Exception:
            pass


# 同一檔股票可能被「背景預抓」與「使用者篩選」同時要求。
# 讓第一個進來的去抓，其他人等它抓完再讀快取 —— 省掉一半的網路請求，
# 也避免對 Nasdaq 造成不必要的壓力。
_INFLIGHT = {}
_INFLIGHT_LOCK = threading.Lock()


def _fetch_once(key, fetch, read_cache):
    """key 相同時只執行一次 fetch()；後到的執行緒等完再讀快取。"""
    with _INFLIGHT_LOCK:
        ev = _INFLIGHT.get(key)
        first = ev is None
        if first:
            ev = threading.Event()
            _INFLIGHT[key] = ev

    if not first:
        ev.wait(timeout=90)
        cached = read_cache()
        if cached is not None:
            return cached
        # 對方失敗或逾時，自己再試一次
    try:
        return fetch()
    finally:
        if first:
            with _INFLIGHT_LOCK:
                _INFLIGHT.pop(key, None)
            ev.set()


def _clear_cache(name):
    try:
        os.remove(os.path.join(CACHE_DIR, name))
    except Exception:
        pass


# ---------------------------------------------------------------- 網路

def _get(url, timeout=30, tries=3, wait=1.2):
    """帶重試的 GET，回傳 requests.Response；全部失敗才拋出。"""
    last = None
    for i in range(tries):
        try:
            r = requests.get(url, headers=HEADERS, timeout=timeout)
            r.raise_for_status()
            return r
        except Exception as e:
            last = e
            if i < tries - 1:
                time.sleep(wait * (i + 1))
    raise last


def _utcnow():
    """現在時刻，**帶時區的 UTC**。

    ⚠️ 不要用 `datetime.utcnow()`。它回傳的是 naive datetime，
    「代表 UTC」只存在於命名，物件本身不知道自己是什麼時區。
    後果是 `.timestamp()` 會被當成本地時間換算（台灣差 8 小時），
    跟 `datetime.now()` 比較也會**安靜地算錯**而不是報錯。
    Python 3.12 起已標記 deprecated，未來會移除。

    ⚠️ 換成 aware 之後，**全檔都必須一致**。混用 naive 與 aware 會丟
    `TypeError: can't compare offset-naive and offset-aware datetimes`。
    特別注意 `datetime(...)` 直接建構與 `strptime()` 預設都是 naive，
    要記得補 `tzinfo=timezone.utc`。
    """
    return datetime.now(timezone.utc)


def _num(x):
    """把 '$1,234.50'、'12.3%'、'--' 這類字串轉成 float，失敗回 None。"""
    if x is None:
        return None
    s = str(x).strip().replace(",", "").replace("$", "").replace("%", "")
    if s in ("", "--", "N/A", "NA", "nan"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


# ---------------------------------------------------------------- 來源一：股票清單

NASDAQ_SCREENER = ("https://api.nasdaq.com/api/screener/stocks"
                   "?tableonly=true&limit=25000&offset=0&download=true")


def _pick(row, *names):
    """從 dict 取值，忽略大小寫與底線差異（Nasdaq 偶爾會改欄位名）。"""
    norm = {str(k).lower().replace("_", ""): v for k, v in row.items()}
    for n in names:
        v = norm.get(n.lower().replace("_", ""))
        if v not in (None, "", "--"):
            return v
    return None


# 非普通股的證券類型。這些不該進選股器，而且會嚴重污染市值排名 ——
# 例如 GOOGM 是 Alphabet 的特別股（5,918 億），等於把 Alphabet 重複計算一次。
_NOT_STOCK = ("preferred stock", "preferred shares", "notes due", "corporate units",
              "tangible equity unit", "zones", "perpetual", "mandatory convertible")


def _not_common_stock(name):
    """判斷是不是特別股／公司債／單位信託這類非普通股。

    ⚠️ 只看**括號外**的證券類型描述。因為外國股票的 ADR 常在括號裡寫
    「(Each repstg 500 Preferred shares)」—— 例如 ITUB（伊塔烏銀行），
    那是正常可交易的 ADR，不能濾掉。
    """
    t = re.sub(r"\([^)]*\)", " ", name).lower()
    return any(w in t for w in _NOT_STOCK)


_SHORT_NAME_RULES = (
    re.compile(r"\s*\(.*$"),
    re.compile(r"\s+(American Depositary (Shares|Receipts?)|ADSs?|Sponsored ADR|ADR)\b.*$", re.I),
    re.compile(r"\s+(Class [A-Z] )?(Common|Ordinary|Capital) (Stock|Shares)\b.*$", re.I),
    re.compile(r"\s+(Registered|Subordinate Voting|Voting) Shares\b.*$", re.I),
)


def short_company_name(name):
    """去掉 Nasdaq 掛牌名稱裡的股份類別與存託憑證尾巴（前端 shortCoName 是同一套規則）。

    ⚠️ 只能用在**顯示**；判斷是不是普通股的 `_not_common_stock` 要看原始名稱。
    """
    out = str(name or "")
    for rule in _SHORT_NAME_RULES:
        out = rule.sub("", out)
    out = out.rstrip(" ,")
    return out or str(name or "")


def get_universe(n=500):
    """市值前 n 大的美股，回傳 [{symbol, name, mktcap, sector, industry, price}, …]。

    來源：Nasdaq 官方篩選器（涵蓋 NYSE / NASDAQ / AMEX）。
    已排除：市值缺漏、ETF/基金、含 '^' 或 '/' 的特殊代號。
    快取 12 小時（市值排名不需要更頻繁）。
    """
    cached = _load_cache("universe.json", 12)
    if cached is None:
        r = _get(NASDAQ_SCREENER, timeout=60)
        j = r.json()
        rows = (((j or {}).get("data") or {}).get("rows")
                or ((j or {}).get("data") or {}).get("table", {}).get("rows") or [])
        out = []
        for row in rows:
            sym = (_pick(row, "symbol") or "").strip().upper()
            cap = _num(_pick(row, "marketCap"))
            if not sym or not cap or cap <= 0:
                continue
            if any(c in sym for c in ("^", "/", " ", ".")):
                continue                      # 權證、指數等特殊代號
            name = (_pick(row, "name") or sym).strip()
            if any(w in name.lower() for w in (" etf", " fund", " trust ")):
                continue
            if _not_common_stock(name):
                continue
            out.append({
                "symbol": sym,
                "name": short_company_name(name),
                "mktcap": round(cap / 1e9, 2),          # 十億美元
                "sector": (_pick(row, "sector") or "—").strip(),
                "industry": (_pick(row, "industry") or "—").strip(),
                "price": _num(_pick(row, "lastsale")),
            })
        out.sort(key=lambda x: -x["mktcap"])
        cached = out[:1000]
        _save_cache("universe.json", cached)
    return cached[:n]


# ---------------------------------------------------------------- 來源二：日線收盤

STOOQ = "https://stooq.com/q/d/l/?s={sym}.us&i=d"
# ⚠️ range 要 >= HIST_DAYS 換算的年數，否則備援回來的資料永遠達不到滿額，
#    「5 年新高」那一級就會在走備援的那幾檔上安靜地消失。
YAHOO = ("https://query{n}.finance.yahoo.com/v8/finance/chart/{sym}"
         "?range=5y&interval=1d")

# 最近一次成功的來源，供 /api/prefetch-status 顯示
LAST_SOURCE = {"name": None, "fails": 0, "incremental": False}


NASDAQ_HIST = ("https://api.nasdaq.com/api/quote/{sym}/historical"
               "?assetclass=stocks&fromdate={frm}&todate={to}&limit=9999")


def _hist_nasdaq(symbol, frm_date=None):
    """Nasdaq 官方歷史報價。

    與股票清單同一台主機——實測那台對我們沒有設限，所以列為首選。
    回傳格式：data.tradesTable.rows[]，日期是 MM/DD/YYYY、價格帶 $ 與逗號，
    且**由新到舊**排列，這裡會轉成由舊到新。

    frm_date（"YYYY-MM-DD"）只抓該日之後 —— 增量更新用，避免每天重抓五年份。
    """
    to = _utcnow()
    if frm_date:
        frm = datetime.strptime(frm_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    else:
        frm = to - timedelta(days=int(HIST_DAYS * 1.5))   # 交易日換算日曆天
    j = _get(NASDAQ_HIST.format(sym=symbol.upper(),
                                frm=frm.strftime("%Y-%m-%d"),
                                to=to.strftime("%Y-%m-%d")), timeout=40, tries=2).json()
    tbl = ((j or {}).get("data") or {}).get("tradesTable") or {}
    raw = tbl.get("rows") or []
    if not raw:
        raise ValueError("沒有 tradesTable.rows（%s）" % str(j)[:80])
    rows = []
    for r in raw:
        d, c = (r.get("date") or "").strip(), _num(r.get("close"))
        if not d or c is None:
            continue
        try:                                   # MM/DD/YYYY → YYYY-MM-DD
            mm, dd, yy = d.split("/")
            rows.append(("%s-%s-%s" % (yy, mm, dd), c))
        except ValueError:
            continue
    rows.sort(key=lambda x: x[0])              # 由舊到新
    return rows


def _hist_stooq(symbol, frm_date=None):
    """Stooq CSV：Date,Open,High,Low,Close,Volume"""
    txt = _get(STOOQ.format(sym=symbol.lower()), timeout=25, tries=2).text
    if not txt.lstrip().lower().startswith("date"):
        raise ValueError("非 CSV 回應：%s" % txt[:80].replace("\n", " "))
    rows = []
    for rec in csv.DictReader(io.StringIO(txt)):
        d = (rec.get("Date") or "").strip()
        c = _num(rec.get("Close"))
        if d and c:
            rows.append((d, c))
    return rows


def _hist_yahoo(symbol, frm_date=None):
    """Yahoo Finance chart API：JSON，含時間戳與收盤價。"""
    last = None
    for n in (1, 2):                       # query1 擋了就換 query2
        try:
            j = _get(YAHOO.format(n=n, sym=symbol.upper()), timeout=25, tries=2).json()
            res = j["chart"]["result"][0]
            ts = res["timestamp"]
            q = res["indicators"]["quote"][0]["close"]
            rows = []
            for t, c in zip(ts, q):
                if c is None:
                    continue               # 停牌日
                rows.append((datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d"),
                             float(c)))
            if rows:
                return rows
            raise ValueError("回應沒有收盤價")
        except Exception as e:
            last = e
    raise last


# 依序嘗試；哪個先成功就用哪個。要停用某個來源，把它從清單移除即可。
#
# 2026-07-30 實測：
#   nasdaq ✅ 可用（與股票清單同一台主機，沒有設限）
#   stooq  ❌ 回 JavaScript 反爬蟲挑戰頁，純 HTTP 過不了
#   yahoo  ❌ 未帶 cookie/crumb 一律回 429
# 後兩者留著當備援（它們的政策可能再變），但排在後面。
HIST_SOURCES = [("nasdaq", _hist_nasdaq), ("stooq", _hist_stooq), ("yahoo", _hist_yahoo)]


def _expected_last_session():
    """理論上「應該已經有收盤價」的最後一個交易日（YYYY-MM-DD，美東）。

    ⚠️ 收盤後要留緩衝：Nasdaq 的當日 K 線要等官方結算寫入，
       收盤瞬間去抓常常只回到前一交易日。用跟排程同一個 18:00 ET。
    ⚠️ **不處理國定假日**（美股假日表會變，寫死會過期）。
       假日時這個函式會回一個「不存在的交易日」，快取永遠追不上 ——
       所以呼叫端一定要另外加時間下限，否則會變成每次請求都重抓。
    """
    et = _utcnow() - timedelta(hours=_et_offset_hours(_utcnow()))
    if et.hour < UPDATE_HOUR_ET:      # 今天的收盤還沒寫入，往前一天
        et -= timedelta(days=1)
    while et.weekday() >= 5:          # 週六日往前推到週五
        et -= timedelta(days=1)
    return et.strftime("%Y-%m-%d")


def _hist_is_stale(key):
    """快取的最後一個交易日是不是落後了？

    ⚠️ **這才是日 K 該用的判斷，不是 mtime。**
       原本用 12 小時 TTL：`_load_cache` 問「檔案多久沒寫」，
       而每次預抓都會重寫檔案 —— 只要 12 小時內有任何一次預抓
       （重啟、部署、本機開一下都算），收盤後的更新就整批命中快取、
       **一筆都不抓，然後回報成功**。資料因此卡在舊日期不動。

    ⚠️ 回 True 之後呼叫端仍要壓一個「最短重試間隔」：
       遇到國定假日時 `_expected_last_session()` 會指向一個不存在的交易日，
       快取永遠追不上，沒有下限就會變成每次請求都去抓。
    """
    rows = _load_cache(key, None) or []
    if not rows:
        return True
    return str(rows[-1][0]) < _expected_last_session()


HIST_RETRY_MIN_HOURS = 1.0     # 落後時最快多久重試一次（擋掉國定假日的無限重抓）

# ⚠️ 「上次嘗試時間」必須跟「快取檔 mtime」分開記。
#    用 mtime 當重試基準會連第一次都擋掉：抓回來的資料若沒有新的交易日，
#    檔案還是會被重寫，mtime 立刻變新 → 永遠不到重試門檻 → 一次都不抓。
#    放記憶體就好，重啟後重試一次是我們要的行為。
_STALE_TRY = {}
_STALE_LOCK = threading.Lock()

# ⚠️ 「抓失敗」與「抓成功但沒有新交易日」要用不同的退避時間。
#    兩者症狀一樣（快取日期沒前進），但成因完全相反：
#      · 國定假日 —— API 本來就沒有新資料，一小時後再試很合理
#      · 抓失敗（限流、逾時）—— 應該幾分鐘後就重試
#    共用一小時的話，300 檔裡零星失敗的那幾檔會被鎖住整整一小時，
#    結果就是**篩選結果同時混著新舊兩個日期**。（2026-08-04 實測）
HIST_RETRY_FAIL_MINUTES = 5.0
_HIST_FAILED = set()


def _stale_should_try(key):
    """資料落後時，這一次要不要真的去抓？（壓最短重試間隔）

    上一次是「抓失敗」的話用短退避，是「抓成功但沒有新交易日」才用長退避。
    """
    now = time.time()
    with _STALE_LOCK:
        gap = (HIST_RETRY_FAIL_MINUTES * 60 if key in _HIST_FAILED
               else HIST_RETRY_MIN_HOURS * 3600)
        if now - _STALE_TRY.get(key, 0) < gap:
            return False
        _STALE_TRY[key] = now
        _HIST_FAILED.discard(key)      # 這次的結果會重新決定退避長度
        return True


def get_history(symbol, max_age_hours=12, debug=False):
    """單一個股的收盤價序列，回傳 [(YYYY-MM-DD, close), …]，由舊到新。

    來源依 HIST_SOURCES 順序嘗試，任一成功即回傳。
    每檔一個快取檔，所以每天只需補抓一次；全部失敗回空清單，呼叫端自行忽略。
    debug=True 會把各來源的錯誤印出來（診斷用）。
    """
    key = "hist_%s.json" % symbol.upper()
    # ⚠️ 資料已經落後最新交易日 → 不管 mtime 多新都要重抓，
    #    但至少隔 HIST_RETRY_MIN_HOURS，免得國定假日時每次請求都打 API。
    if max_age_hours and _hist_is_stale(key) and _stale_should_try(key):
        max_age_hours = 0
    cached = _load_cache(key, max_age_hours)
    if cached is not None:
        return cached
    return _fetch_once(key,
                       lambda: _get_history_now(symbol, key, debug),
                       lambda: _load_cache(key, max_age_hours))


# ---------------------------------------------------------------- 拆股護欄
#
# ⚠️⚠️ **增量抓取遇上拆股，會安靜地毀掉一整檔股票的所有指標。**
#
# 機制：`_get_history_now()` 只抓「最後一天之後」的新資料再併回舊快取。
# 供應商在拆股後回的是**還原過**的新價格，但**舊的一千多列永遠不會被重抓** ——
# 於是同一條序列裡混著拆股前與拆股後兩種口徑。
#
# 具體後果（以 4 拆 1 為例）：序列上出現一根 −75% 的假崩盤，
# 50MA 還停在舊價位 → 這檔被判定「跌破所有均線」、創新高永遠不成立、
# RS 掉到最低百分位。**完全不會報錯，而且錯掉的列不會自我修復。**
# 前 300 大裡每年都有幾檔拆股（NVDA 2024-06 十拆一、AAPL 2020-08 四拆一）。
#
# 護欄做法：**比對跳動幅度是不是接近整數比例**，而不是只看「跌超過 N%」。
# 單日 −35% 在美股是可能的（財報爆雷），拿門檻硬切會把真崩盤誤判成拆股。
SPLIT_RATIOS = (1.5, 2, 3, 4, 5, 6, 7, 8, 10, 15, 20, 30)
SPLIT_TOL = 0.05                 # 比例容差 5%（拆股當天仍有正常漲跌）
_SPLIT_REFETCH = {}              # key → 已強制重抓的日期，同一天只做一次
SPLIT_NOTES = {}                 # key → 說明，給 /api/diag 看


def _split_ratio(prev, cur):
    """相鄰兩天的價格跳動像不像拆股？像的話回傳比例字串，否則回 None。"""
    try:
        prev, cur = float(prev), float(cur)
    except (TypeError, ValueError):
        return None
    if prev <= 0 or cur <= 0:
        return None
    r = prev / cur
    for n in SPLIT_RATIOS:
        if abs(r - n) <= n * SPLIT_TOL:          # 正拆：舊價高、新價低
            return "1:%g" % n
        if abs(r - 1.0 / n) <= (1.0 / n) * SPLIT_TOL:   # 反向拆股：舊價低、新價高
            return "%g:1" % n
    return None


def _find_split_breaks(rows):
    """整段掃描，回傳**所有**疑似拆股斷層 [(日期, 比例), …]。

    ⚠️ 掃全段而不是只看尾巴：程式可能好幾天沒跑，斷層不一定落在最近幾天。
       成本是每檔 1,260 次浮點比較，可以忽略。

    ⚠️⚠️ **一定要回傳全部，不能只回第一個。**
       同一檔股票可能先有一次真崩盤（查證後標記為「來源就長這樣」），
       之後才真的拆股。只回第一個的話，永遠回傳那個已查證的崩盤，
       **後來真正的拆股就被永久遮住了** —— 而那正是這個護欄要抓的東西。
    """
    out = []
    for i in range(1, len(rows)):
        ratio = _split_ratio(rows[i - 1][1], rows[i][1])
        if ratio:
            out.append((rows[i][0], ratio))
    return out


def _get_history_now(symbol, key, debug=False):
    """實際去抓。**已經有的歷史不重抓，只補新的交易日。**

    這是把歷史拉長（1 年 → 3 年 → 2026-08-06 起 5 年）之後的關鍵優化：
    一次抓 5 年約 140 KB，300 檔就是 40 MB —— 每天全部重抓很浪費，
    而且會讓每日更新的時間跟第一次一樣久。
    ⚠️ 那 40 MB 是**下載量**，不是存下來的大小；快取只留 [日期, 收盤價]。

    做法：
      1. 讀出快取（**不管多舊**，`max_age_hours=None`）
      2. 若舊資料的起點夠早（涵蓋 HIST_DAYS 所需區間），只抓「最後一天之後」的資料
      3. 合併、去重（以日期為鍵，新的覆蓋舊的）、排序、裁到 HIST_DAYS
      4. 若舊資料太短（例如剛把 HIST_DAYS 從 780 調到 1260），就整段重抓

    只有 Nasdaq 支援指定起始日；備援來源一律整段抓。
    """
    old = _load_cache(key, None) or []
    # JSON 讀回來是 [[date, close], …]，統一轉成 tuple 才能進 dict
    old = [(r[0], r[1]) for r in old if r and len(r) >= 2 and r[0] and r[1]]

    # 是否已經抓過完整區間？
    # ⚠️ 不能用「舊資料起點是否早於某個日曆日」來判斷 —— 資料裁到 HIST_DAYS 筆之後，
    #    起點必然晚於用日曆天推估的區間開頭，會導致永遠判定「不足」而每次全抓。
    #    改為：① 已經有滿額筆數，或 ② meta 記錄了上次完整抓取的起始日且涵蓋現在的需求。
    meta_key = "histmeta_%s.json" % symbol.upper()
    meta = _load_cache(meta_key, None) or {}
    need_from = (_utcnow() - timedelta(days=int(HIST_DAYS * 1.5))).strftime("%Y-%m-%d")
    have_full = bool(old) and (len(old) >= HIST_DAYS
                               or str(meta.get("full_from", "9999")) <= need_from)
    frm = old[-1][0] if have_full else None   # 從最後一天開始抓（含當天，讓當日收盤有機會更新）

    errs = []

    def _fetch(from_date):
        """跑一次來源鏈。from_date 為 None 代表整段重抓。"""
        for name, fn in HIST_SOURCES:
            try:
                got = fn(symbol, from_date) if name == "nasdaq" else fn(symbol)
                if got:
                    LAST_SOURCE["name"] = name
                    LAST_SOURCE["incremental"] = bool(from_date) and name == "nasdaq"
                    if from_date:                 # 增量：與舊資料合併
                        merged = dict(old)
                        merged.update(dict(got))  # 同一天以新抓到的為準
                        out = sorted(merged.items())
                    else:
                        out = sorted(dict(got).items())
                    return out[-HIST_DAYS:]
            except Exception as e:
                errs.append("%s: %s %s" % (name, type(e).__name__, str(e)[:90]))
        return []

    rows = _fetch(frm)

    # ---- 拆股護欄：只有「增量合併」的結果才可能混到兩種口徑 ----
    #
    # ⚠️ 比例比對必然會有偽陽性：單日 −50% 的財報爆雷跟 1:2 拆股在數字上長得一樣。
    #    偽陽性的代價只是「多抓一次完整歷史」，但**不能每天都多抓一次** ——
    #    所以確認過「來源本身就是這樣」之後，把結論記進 meta，日後直接跳過。
    #    📌 這條 memo 是整個護欄能不能長期存在的關鍵：
    #       沒有它，一檔五年前崩過盤的股票會被永遠每天多抓一次，
    #       而且 /api/diag 上會永遠掛著一個假警告。
    verified = {tuple(b) for b in (meta.get("verified_breaks") or [])}
    if frm and rows:
        fresh = [b for b in _find_split_breaks(rows) if b not in verified]
        if not fresh:
            SPLIT_NOTES.pop(key, None)
        elif _SPLIT_REFETCH.get(key) == _utcnow().strftime("%Y-%m-%d"):
            SPLIT_NOTES[key] = "%s 疑似拆股 %s，今日已重抓過，暫不重試" % fresh[0]
        else:
            _SPLIT_REFETCH[key] = _utcnow().strftime("%Y-%m-%d")
            full = _fetch(None)
            if full:
                rows, frm = full, None          # frm=None 讓下面重寫 meta
                again = [b for b in _find_split_breaks(rows) if b not in verified]
                if again:
                    # 整段重抓後仍有斷層 → 不是快取混到兩種口徑，
                    # 而是**來源本身就沒還原**（或那天真的暴跌）。記住，別再重抓。
                    meta["verified_breaks"] = sorted(
                        [list(b) for b in verified] + [list(b) for b in again])
                    _save_cache(meta_key, meta)
                    SPLIT_NOTES[key] = "%s 落差 %s：整段重抓後仍在，判定為來源原始資料" % again[0]
                else:
                    SPLIT_NOTES[key] = "%s 疑似拆股 %s，已整段重抓修正" % fresh[0]

    if not rows:
        _HIST_FAILED.add(key)          # ⚠️ 讓退避縮短成幾分鐘，不要跟假日共用一小時
        if old:
            # 抓不到新資料但有舊的 —— 用舊的，總比整個消失好
            LAST_SOURCE["fails"] += 1
            return old[-HIST_DAYS:]
        LAST_SOURCE["fails"] += 1
        if debug:
            for e in errs:
                print("    ⚠️ ", e)

    _save_cache(key, rows)
    if not frm and rows:
        # 剛做完一次完整抓取，記下起始日 —— 下次就能安心走增量。
        # ⚠️ 用更新而不是整個蓋掉：`verified_break`（拆股護欄的查證結論）
        #    也存在這個檔裡，蓋掉的話那檔股票會每天被重抓一次，永遠好不了。
        meta.update({"full_from": need_from, "at": rows[-1][0]})
        _save_cache(meta_key, meta)
    return rows


def load_histories(symbols, status_cb=None, workers=8, force=False):
    """並行抓多檔歷史。回傳 {symbol: [(date, close), …]}。
    Stooq 沒有批次端點，只能逐檔抓，所以第一次會比較久（之後吃快取）。

    ⚠️ **force=True 會繞過 12 小時 TTL。收盤後的每日更新一定要用它。**
       `_load_cache` 是看檔案 mtime，而每一次預抓都會重寫檔案 ——
       只要 12 小時內有任何一次預抓（重啟、部署都會觸發），
       收盤後的更新就會全部命中快取、一筆都不抓，而且**回報成功**。
       這是「安靜地不做事」，比直接失敗難查得多。
    """
    out, done = {}, [0]
    lock = threading.Lock()

    def work(sym):
        h = get_history(sym, max_age_hours=0 if force else 12)
        with lock:
            if len(h) >= max(MA_SET):
                out[sym] = h
            done[0] += 1
            if status_cb and done[0] % 25 == 0:
                status_cb(done[0], len(symbols))

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(work, symbols))
    if status_cb:
        status_cb(len(symbols), len(symbols))
    return out


# ---------------------------------------------------------------- 基本面

# 本益比與季報年增率。美股沒有月營收，也沒有像證交所那種一次拿全市場的端點，
# 只能逐檔抓 —— 所以快取放長（24 小時），並在部署時先預抓。
#
# ⚠️ 解析器依 Nasdaq 實際回應撰寫。若哪天格式改了，抓不到就回 None，
#    表格顯示「—」，不會讓篩選壞掉。要重新確認格式請跑 診斷基本面來源.command。

FUND_SUMMARY = "https://api.nasdaq.com/api/quote/{sym}/summary?assetclass=stocks"
FUND_REV = "https://api.nasdaq.com/api/company/{sym}/revenue?limit=1"
FUND_EARNINGS = "https://api.nasdaq.com/api/company/{sym}/earnings-surprise?limit=4"
NASDAQ_EPS_FORECAST = "https://api.nasdaq.com/api/analyst/{sym}/earnings-forecast"
FINNHUB_EPS_ESTIMATE = "https://finnhub.io/api/v1/stock/eps-estimate"
EPS_FORECAST_CACHE_HOURS = int(os.environ.get("EPS_FORECAST_CACHE_HOURS", "72"))
EPS_FORECAST_DAILY_BATCH = max(1, min(150, int(os.environ.get("EPS_FORECAST_DAILY_BATCH", "100"))))
EPS_FORECAST_HOURLY_BATCH = max(1, min(300, int(os.environ.get("EPS_FORECAST_HOURLY_BATCH", "300"))))
EPS_FORECAST_RETRY_HOURS = max(1, int(os.environ.get("EPS_FORECAST_RETRY_HOURS", "1")))
EPS_FORECAST_ROTATION_KEY = "eps_forecast_rotation_v1.json"
EPS_FORECAST_MONTHLY_KEY = "eps_forecast_monthly_refresh_v1.json"
EPS_FORECAST_MAINT_STATE = {
    "enabled": False, "thread_started": False, "last_run": "—",
    "last_result": "—", "covered": 0, "missing": 0, "monthly": "—",
}
EPS_FORECAST_PROVIDER_ORDER = tuple(
    x.strip().lower()
    for x in os.environ.get("EPS_FORECAST_PROVIDER_ORDER", "finnhub,nasdaq").split(",")
    if x.strip().lower() in {"finnhub", "nasdaq"}
) or ("finnhub", "nasdaq")

_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")


def _yoy(cur, prev):
    """年增率（%）。前期為零或負數時不計算 —— 由虧轉盈算出來的百分比沒有意義
    （去年 -0.01、今年 0.38 會算成「+3900%」，那個數字會誤導人）。"""
    if cur is None or prev is None or prev <= 0:
        return None
    return round((cur / prev - 1) * 100, 1)


def _paren_date(txt):
    """從 '$2.01 (03/28/2026)' 取出 (2.01, '2026-03-28')。"""
    m = re.search(r"\(([\d/]+)\)", str(txt or ""))
    d = None
    if m:
        try:
            mm, dd, yy = m.group(1).split("/")
            d = "%s-%s-%s" % (yy, mm.zfill(2), dd.zfill(2))
        except ValueError:
            d = None
    return _num(re.sub(r"\(.*?\)", "", str(txt or ""))), d


def get_fundamentals(symbol, max_age_hours=24):
    """季報年增率。回傳 {"eps_yoy", "rev_yoy", "period", "eps", "rev"}。

    來源：`company/{sym}/revenue?limit=1`。它的表格結構是
    **同一季跨三個會計年度並排**，正好是年增率需要的：

        表頭   Fiscal Quarter: │ 2026 (FY) │ 2025 (FY) │ 2024 (FY)
        March
          Revenue              │ $111,184(m)│ $95,359(m)│ $90,753(m)
          EPS                  │ $2.01 (03/28/2026) │ $1.65 (03/29/2025) │ …

    所以 value2 vs value3 就是「最新季 vs 去年同季」。
    已與 `earnings-surprise` 交叉驗證：AAPL Mar 2026 EPS 兩邊都是 2.01。

    解析方式：以月份名稱當作區塊起點，往下收 Revenue 與 EPS 兩列；
    用 EPS 欄括號裡的日期判斷哪一季最新（不同公司會計年度起訖不同，
    不能假設順序）。尚未公布的季度 value2 是空的，會自動跳過。
    """
    key = "fund_v3_%s.json" % symbol.upper()  # v3: 加入今年／去年季度 EPS
    cached = _load_cache(key, max_age_hours)
    if cached is not None:
        return cached
    return _fetch_once(key,
                       lambda: _get_fundamentals_now(symbol, key),
                       lambda: _load_cache(key, max_age_hours))


def _get_fundamentals_now(symbol, key):
    out = {"eps_yoy": None, "rev_yoy": None, "period": None,
           "eps": None, "rev": None, "eps_halves": [], "eps_quarters": [], "eps_points": []}
    try:
        j = _get(FUND_REV.format(sym=symbol.upper()), timeout=25, tries=2).json()
        rows = (((j or {}).get("data") or {}).get("revenueTable") or {}).get("rows") or []

        quarters, cur, eps_points = [], None, []
        for r in rows:
            label = str(r.get("value1") or "").strip()
            base = label.replace("(FYE)", "").strip()
            if base in _MONTHS:
                cur = {"q": base}
                quarters.append(cur)
            elif cur is not None and label == "Revenue":
                cur["rev"] = _num(str(r.get("value2") or "").replace("(m)", ""))
                cur["rev_prev"] = _num(str(r.get("value3") or "").replace("(m)", ""))
            elif cur is not None and label == "EPS":
                cur["eps"], cur["date"] = _paren_date(r.get("value2"))
                cur["eps_prev"], _ = _paren_date(r.get("value3"))
                for col in ("value2", "value3", "value4"):
                    amount, report_date = _paren_date(r.get(col))
                    if amount is not None and report_date:
                        eps_points.append((report_date, amount))

        # 挑「已公布且有去年同季可比」的最新一季
        usable = [q for q in quarters if q.get("date")
                  and (q.get("eps") is not None or q.get("rev") is not None)]
        if usable:
            q = max(usable, key=lambda x: x["date"])
            out["period"] = "%s %s" % (q["q"], q["date"][:4])
            out["eps"] = q.get("eps")
            out["rev"] = q.get("rev")
            out["eps_yoy"] = _yoy(q.get("eps"), q.get("eps_prev"))
            out["rev_yoy"] = _yoy(q.get("rev"), q.get("rev_prev"))

        # 依實際財報日期整理自然年度 H1／H2；每個半年需有兩季才顯示。
        grouped = {}
        for report_date, amount in set(eps_points):
            year, month = int(report_date[:4]), int(report_date[5:7])
            half = 1 if month <= 6 else 2
            grouped.setdefault((year, half), []).append(amount)
        halves = []
        for (year, half), amounts in sorted(grouped.items(), reverse=True):
            if len(amounts) >= 2:
                halves.append({"label": "%d H%d" % (year, half),
                               "value": round(sum(amounts), 2)})
            if len(halves) >= 4:
                break
        out["eps_halves"] = halves
        # CAN SLIM 的「近四季 vs 前四季」要用原始的逐季 EPS（依財報期末日期）。
        out["eps_points"] = sorted([d, round(float(v), 4)] for d, v in set(eps_points))

        # 公開個股頁需要今年與去年 Q1～Q4。Nasdaq revenue table 的 EPS
        # 列本來就附實際財報日期，依日期落在自然年度季度整理；尚未公布留空。
        quarter_map = {}
        for report_date, amount in set(eps_points):
            try:
                year = int(report_date[:4])
                month = int(report_date[5:7])
                quarter = (month - 1) // 3 + 1
                quarter_map[(year, quarter)] = round(float(amount), 4)
            except (TypeError, ValueError):
                continue
        current_year = _utcnow().year
        out["eps_quarters"] = [
            {"year": year, "quarter": quarter, "eps": quarter_map.get((year, quarter))}
            for year in (current_year, current_year - 1)
            for quarter in (1, 2, 3, 4)
        ]
    except Exception:
        pass

    if not out["eps_points"]:
        return _load_cache(key, None) or out
    out["fetched_at"] = _utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    _save_cache(key, out)
    return out


def load_fundamentals(symbols, status_cb=None, workers=8, force=False):
    """並行抓基本面。抓不到的給空值，不影響篩選。
    ⚠️ force=True 繞過 24 小時 TTL，理由同 load_histories。"""
    out, done = {}, [0]
    lock = threading.Lock()

    def work(sym):
        f = get_fundamentals(sym, max_age_hours=0 if force else 24)
        with lock:
            out[sym] = f
            done[0] += 1
            if status_cb and done[0] % 25 == 0:
                status_cb(done[0], len(symbols))

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(work, symbols))
    return out


def _parse_nasdaq_eps_forecast(payload, symbol):
    """Parse Nasdaq analyst yearly EPS consensus into a stable local schema."""
    data = (payload or {}).get("data") or {}
    # Nasdaq has used both shapes over time:
    #   data.earningsForecast.yearlyForecast
    #   data.yearlyForecast
    # Accept both so a schema wrapper change does not zero out the whole cache.
    forecast = data.get("earningsForecast") or data
    yearly = forecast.get("yearlyForecast") or data.get("yearlyForecast") or {}
    rows = yearly.get("rows") or []
    estimates = []
    for row in rows:
        eps = _num(row.get("consensusEPSForecast"))
        if eps is None:
            continue
        fiscal_end = str(row.get("fiscalEnd") or "").strip()
        ym = re.findall(r"(20\d{2})", fiscal_end)
        fiscal_year = int(ym[-1]) if ym else None
        count = _num(row.get("noOfEstimates"))
        up = _num(row.get("up"))
        down = _num(row.get("down"))
        estimates.append({
            "fiscal_year": fiscal_year,
            "fiscal_end": fiscal_end,
            "eps": round(float(eps), 4),
            "high": _num(row.get("highEPSForecast")),
            "low": _num(row.get("lowEPSForecast")),
            "analyst_count": int(count) if count is not None else None,
            "revisions_up": int(up) if up is not None else None,
            "revisions_down": int(down) if down is not None else None,
        })
    estimates.sort(key=lambda r: (r.get("fiscal_year") is None,
                                  r.get("fiscal_year") or 9999,
                                  r.get("fiscal_end") or ""))
    current_year = _utcnow().year
    future = [row for row in estimates if (row.get("fiscal_year") or 0) >= current_year]
    estimates = (future or estimates)[:3]
    if not estimates:
        return None
    as_of = yearly.get("asOf") or forecast.get("asOf") or ""
    return {
        "symbol": symbol.upper(),
        "estimates": estimates,
        "source": "Nasdaq Analyst Earnings Forecast",
        "source_url": "https://www.nasdaq.com/market-activity/stocks/%s/earnings" % symbol.lower(),
        "source_updated_at": str(as_of or "").strip(),
        "fetched_at": _utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def _parse_finnhub_eps_forecast(payload, symbol):
    """Parse Finnhub annual EPS estimates into the same private schema as Nasdaq."""
    rows = (payload or {}).get("data") or []
    estimates = []
    for row in rows:
        eps = _num(row.get("epsAvg"))
        if eps is None:
            continue
        period = str(row.get("period") or "").strip()
        ym = re.findall(r"(20\d{2})", period)
        fiscal_year = int(ym[-1]) if ym else None
        count = _num(row.get("numberAnalysts"))
        estimates.append({
            "fiscal_year": fiscal_year,
            "fiscal_end": period,
            "eps": round(float(eps), 4),
            "high": _num(row.get("epsHigh")),
            "low": _num(row.get("epsLow")),
            "analyst_count": int(count) if count is not None else None,
            "revisions_up": None,
            "revisions_down": None,
        })
    estimates.sort(key=lambda r: (r.get("fiscal_year") is None,
                                  r.get("fiscal_year") or 9999,
                                  r.get("fiscal_end") or ""))
    current_year = _utcnow().year
    future = [row for row in estimates if (row.get("fiscal_year") or 0) >= current_year]
    estimates = (future or estimates)[:3]
    if not estimates:
        return None
    return {
        "symbol": symbol.upper(),
        "estimates": estimates,
        "source": "Finnhub EPS Estimates",
        "source_url": "https://finnhub.io/",
        "source_updated_at": "",
        "fetched_at": _utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def _fetch_finnhub_eps_forecast(symbol):
    """Fetch Finnhub only when a server-side API key is configured."""
    api_key = (os.environ.get("FINNHUB_API_KEY") or "").strip()
    if not api_key:
        return None
    response = requests.get(
        FINNHUB_EPS_ESTIMATE,
        params={"symbol": symbol.upper(), "freq": "annual"},
        headers={**HEADERS, "X-Finnhub-Token": api_key},
        timeout=25,
    )
    response.raise_for_status()
    return _parse_finnhub_eps_forecast(response.json(), symbol)


def _fetch_eps_forecast_provider(symbol, provider):
    if provider == "finnhub":
        return _fetch_finnhub_eps_forecast(symbol)
    if provider == "nasdaq":
        response = _get(NASDAQ_EPS_FORECAST.format(sym=symbol), timeout=25, tries=2)
        return _parse_nasdaq_eps_forecast(response.json(), symbol)
    return None


def _eps_forecast_key(symbol):
    return "eps_forecast_v1_%s.json" % symbol.upper()


def get_eps_forecast(symbol, max_age_hours=EPS_FORECAST_CACHE_HOURS, allow_network=False):
    """Read EPS consensus cache; background refresh is the only normal network path.

    Provider order defaults to Finnhub -> Nasdaq. Finnhub is skipped automatically
    unless FINNHUB_API_KEY is configured, so existing Nasdaq behaviour remains a
    zero-config fallback.
    """
    symbol = symbol.upper().strip()
    key = _eps_forecast_key(symbol)
    cached = _load_cache(key, max_age_hours)
    if cached is not None:
        return cached
    stale = _load_cache(key, None)
    if not allow_network:
        return stale or {}
    for provider in EPS_FORECAST_PROVIDER_ORDER:
        try:
            parsed = _fetch_eps_forecast_provider(symbol, provider)
            if parsed:
                parsed["provider"] = provider
                _save_cache(key, parsed)
                return parsed
        except Exception:
            continue
    return stale or {}


def _eps_forecast_symbols(universe):
    return [str(u.get("symbol") or "").upper() for u in list(universe)[:300]
            if u.get("symbol")]


def eps_forecast_coverage(universe):
    """Return top-300 EPS cache coverage without making network requests."""
    symbols = _eps_forecast_symbols(universe)
    covered, missing = [], []
    for sym in symbols:
        payload = _load_cache(_eps_forecast_key(sym), None) or {}
        (covered if payload.get("estimates") else missing).append(sym)
    return {"total": len(symbols), "covered": covered, "missing": missing}


def _refresh_eps_symbols(symbols):
    """Force-refresh exactly these symbols and keep old cache on provider failure."""
    symbols = [str(sym or "").upper() for sym in symbols if sym]
    updated = 0

    def work(sym):
        before = _load_cache(_eps_forecast_key(sym), None) or {}
        result = get_eps_forecast(sym, max_age_hours=0, allow_network=True)
        return (bool(result.get("estimates")) and
                result.get("fetched_at") != before.get("fetched_at"))

    with ThreadPoolExecutor(max_workers=4) as ex:
        for ok in ex.map(work, symbols):
            updated += 1 if ok else 0
    return {"attempted": len(symbols), "updated": updated}


def refresh_eps_forecasts(universe, batch_size=EPS_FORECAST_DAILY_BATCH):
    """Startup/daily fill: missing caches first, then refresh a rotating slice."""
    symbols = _eps_forecast_symbols(universe)
    if not symbols:
        return {"updated": 0, "attempted": 0, "reason": "empty universe"}
    today = _utcnow().strftime("%Y-%m-%d")
    state = _load_cache(EPS_FORECAST_ROTATION_KEY, None) or {}
    if state.get("date") == today and int(state.get("updated") or 0) > 0:
        return {"updated": 0, "attempted": 0, "reason": "already refreshed today",
                "cursor": int(state.get("cursor") or 0)}
    cursor = int(state.get("cursor") or 0) % len(symbols)
    batch_size = min(max(1, int(batch_size)), len(symbols))
    rotated = [symbols[(cursor + i) % len(symbols)] for i in range(len(symbols))]
    coverage = eps_forecast_coverage([{"symbol": s} for s in rotated])
    missing = coverage["missing"]
    missing_set = set(missing)
    existing = [sym for sym in rotated if sym not in missing_set]
    selected = (missing + existing)[:batch_size]
    result = _refresh_eps_symbols(selected)
    next_cursor = (cursor + batch_size) % len(symbols)
    _save_cache(EPS_FORECAST_ROTATION_KEY, {
        "date": today, "cursor": next_cursor, "attempted": result["attempted"],
        "updated": result["updated"], "universe": len(symbols),
        "missing_before": len(missing),
        "completed_at": _utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
    })
    return {**result, "cursor": next_cursor, "missing_before": len(missing)}


def _eps_forecast_maintenance_once(universe=None, now_utc=None):
    """Hourly missing/stale refresh plus a monthly full review with catch-up.

    - Covered forecasts are checked daily; failures retry after an hour.
    - Review all top-300 once per Taiwan-local month, including missed day 1.
    """
    universe = list(universe or (_load_cache("universe.json", None) or []))[:300]
    symbols = _eps_forecast_symbols(universe)
    if not symbols:
        return {"reason": "empty universe", "attempted": 0, "updated": 0,
                "covered": 0, "missing": 0, "monthly": False}

    now_utc = now_utc or _utcnow()
    tpe = now_utc + timedelta(hours=8)
    month_key = tpe.strftime("%Y-%m")
    monthly_state = _load_cache(EPS_FORECAST_MONTHLY_KEY, None) or {}
    monthly_due = monthly_state.get("month") != month_key

    coverage_before = eps_forecast_coverage(universe)
    if monthly_due:
        result = _refresh_eps_symbols(symbols)
        _save_cache(EPS_FORECAST_MONTHLY_KEY, {
            "month": month_key,
            "attempted": result["attempted"],
            "updated": result["updated"],
            "completed_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
        monthly = True
    else:
        attempts = _load_cache("eps_forecast_attempts_v2.json", None) or {}
        targets = [sym for sym in symbols
                   if _reported_eps.age_hours((_load_cache(_eps_forecast_key(sym), None) or {}).get("fetched_at"), now_utc.replace(tzinfo=timezone.utc)) >= 24
                   and _reported_eps.age_hours(attempts.get(sym), now_utc.replace(tzinfo=timezone.utc)) >= 1]
        targets.sort(key=lambda sym: attempts.get(sym, ""))
        targets = targets[:EPS_FORECAST_HOURLY_BATCH]
        result = _refresh_eps_symbols(targets) if targets else {"attempted": 0, "updated": 0}
        attempts.update({sym: now_utc.isoformat() for sym in targets})
        _save_cache("eps_forecast_attempts_v2.json", attempts)
        monthly = False

    coverage_after = eps_forecast_coverage(universe)
    return {
        **result,
        "covered": len(coverage_after["covered"]),
        "missing": len(coverage_after["missing"]),
        "total": coverage_after["total"],
        "monthly": monthly,
    }


def _eps_forecast_maintenance():
    """Independent EPS scheduler: retry incomplete coverage every hour."""
    EPS_FORECAST_MAINT_STATE["enabled"] = True
    while True:
        try:
            result = _eps_forecast_maintenance_once()
            EPS_FORECAST_MAINT_STATE.update(
                last_run=_utcnow().strftime("%Y-%m-%d %H:%M UTC"),
                covered=result.get("covered", 0),
                missing=result.get("missing", 0),
                monthly=("本月已重新審查" if result.get("monthly")
                         else EPS_FORECAST_MAINT_STATE.get("monthly", "—")),
                last_result=(
                    "每月全量重新審查：%d/%d 更新；覆蓋 %d/%d" %
                    (result.get("updated", 0), result.get("attempted", 0),
                     result.get("covered", 0), result.get("total", 0))
                    if result.get("monthly") else
                    "缺漏／過期更新：%d/%d 更新；覆蓋 %d/%d" %
                    (result.get("updated", 0), result.get("attempted", 0),
                     result.get("covered", 0), result.get("total", 0))
                    if result.get("attempted", 0) else
                    "EPS 覆蓋已完整：%d/%d，每日檢查已覆蓋預估，過期重抓" %
                    (result.get("covered", 0), result.get("total", 0))
                ),
            )
        except Exception as exc:
            EPS_FORECAST_MAINT_STATE.update(
                last_run=_utcnow().strftime("%Y-%m-%d %H:%M UTC"),
                last_result="EPS 維護失敗，1 小時後重試：%s" % str(exc)[:100],
            )
        time.sleep(EPS_FORECAST_RETRY_HOURS * 3600)


def get_valuation(symbol, max_age_hours=24):
    """Nasdaq 個股摘要中的本益比與殖利率；只供進階欄位勾選後使用。"""
    symbol = symbol.upper()
    key = "valuation_v2_%s.json" % symbol
    cached = _load_cache(key, max_age_hours)
    if cached is not None:
        return cached

    def fetch():
        out = {"per": None, "yield": None}
        try:
            j = _get(FUND_SUMMARY.format(sym=symbol), timeout=25, tries=2).json()
            data = (((j or {}).get("data") or {}).get("summaryData") or {})
            per = (data.get("PERatio") or {}).get("value")
            yld = (data.get("Yield") or {}).get("value")
            per_value = _num(per)
            # Nasdaq 目前的 summary 已不一定回傳 PERatio。缺值時以官方最近
            # 四季 EPS 合計（TTM）及最新收盤價計算，虧損公司不顯示本益比。
            if per_value is None:
                price = _num((data.get("PreviousClose") or {}).get("value"))
                earnings = _get(FUND_EARNINGS.format(sym=symbol), timeout=25, tries=2).json()
                rows = (((earnings or {}).get("data") or {})
                        .get("earningsSurpriseTable") or {}).get("rows") or []
                eps_values = [_num(row.get("eps")) for row in rows[:4]]
                if price is not None and len(eps_values) == 4 and all(v is not None for v in eps_values):
                    eps_ttm = sum(eps_values)
                    if eps_ttm > 0:
                        per_value = round(price / eps_ttm, 2)
            out = {"per": per_value, "yield": _num(yld)}
        except Exception:
            pass
        _save_cache(key, out)
        return out

    return _fetch_once(key, fetch, lambda: _load_cache(key, max_age_hours))


def load_valuations(symbols, status_cb=None, workers=8):
    out, done = {}, [0]
    lock = threading.Lock()

    def work(sym):
        value = get_valuation(sym)
        with lock:
            out[sym] = value
            done[0] += 1
            if status_cb and done[0] % 25 == 0:
                status_cb(done[0], len(symbols))

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(work, symbols))
    return out


# ---------------------------------------------------------------- 即時報價
#
# 為什麼需要這條獨立的資料路：
#   美股有盤前盤後交易、又沒有漲跌幅限制，財報後隔夜跳空 10% 很常見
#   （2026-07-31 實測 AAPL 從 333.43 → 302.50，-9.27%）。
#   只看收盤價篩選，隔天可能已經是完全不同的價位。
#
# ⚠️ **盤中重抓歷史端點是沒用的**（2026-07-31 實測）：
#   `/quote/{SYM}/historical` 在盤中**不會回傳當日未完成的 bar**，
#   盤中重抓 300 檔會拿到跟早上一模一樣的資料，白跑 90 秒。
#   要拿盤中價格只能走 `/quote/{SYM}/info` —— 這是兩條不同的資料路。
#   （好處是：歷史快取不可能被未完成的 bar 污染。）
#
# ⚠️ **現價絕對不可以寫進 hist_ 快取**。均線與創新高必須建立在
#   「完整收盤價」之上，定義才穩定、結果才可重現。混入盤中價會讓
#   同一組條件在不同時間篩出不同結果，而且創新高會被盤中衝高誤判。
#
# 成本控制：**只對「篩選結果」抓現價，不是全部 300 檔**。
#   單檔約 2.4 秒，300 檔 / 8 併發要 90 秒，但結果通常只有 10～50 檔 → 5～15 秒。

QUOTE_URL = "https://api.nasdaq.com/api/quote/%s/info?assetclass=stocks"
QUOTE_TTL_H = 5.0 / 60.0        # 5 分鐘。報價變動快，但也不必每次篩選都重抓


def _quote_now(symbol):
    """抓一次即時報價。回傳 dict；任何失敗都回 {} 而不是拋例外。

    Nasdaq 的回應結構：
      data.primaryData    盤中報價（marketStatus=Open 時有效）
      data.secondaryData  盤前／盤後報價（休市時才有內容）
      data.marketStatus   Open / Closed / Pre-Market / After Hours
      data.keyStats.fiftyTwoWeekHighLow.value  "201.50 - 344.57"

    ⚠️ 欄位名以實測為準（2026-07-31 盤中），不要照 API 文件猜。

    ⚠️ **secondaryData 這條路現在很少走到，但不是死碼**：
       `attach_quotes()` 只在 09:30–16:00 ET 呼叫，所以正常日子都是 primaryData。
       但**半日交易**（感恩節隔天、平安夜等，13:00 ET 就收盤，一年約 3 天）
       在 13:00–16:00 這段我們的時間窗說「盤中」、Nasdaq 卻已回報 After Hours，
       這時就會走到 secondaryData。欄位名假設與 primaryData 相同，
       **這個假設沒有實測過**（需要挑半日交易當天才驗得到）。
       真的出錯也只是該檔顯示「—」，不影響篩選。
    """
    try:
        j = _get(QUOTE_URL % symbol.upper(), timeout=20, tries=2).json()
    except Exception:
        return {}
    d = (j or {}).get("data") or {}
    if not d:
        return {}

    status = str(d.get("marketStatus") or "").strip()
    primary = d.get("primaryData") or {}
    secondary = d.get("secondaryData") or {}

    def take(blk):
        px = _num((blk or {}).get("lastSalePrice"))
        if not px:
            return None
        return {"price": px,
                "pct": _num((blk or {}).get("percentageChange")),
                "ts": ((blk or {}).get("lastTradeTimestamp") or "").strip()}

    # 盤中用 primaryData；休市時 primaryData 是最後收盤，secondaryData 才是盤前／盤後
    reg, ext = take(primary), take(secondary)
    is_open = status.lower() == "open"
    use, kind = (reg, "regular") if is_open else ((ext, "extended") if ext else (reg, "close"))
    if not use:
        return {}

    out = {"price": use["price"], "pct": use["pct"], "ts": use["ts"],
           "kind": kind, "status": status}
    # 52 週高低是同一個請求免費附贈的，拿來當創新高的即時佐證
    try:
        rng = ((d.get("keyStats") or {}).get("fiftyTwoWeekHighLow") or {}).get("value") or ""
        lo, hi = [_num(x) for x in str(rng).split("-")[:2]]
        if lo and hi:
            out["w52_low"], out["w52_high"] = lo, hi
    except Exception:
        pass
    return out


def get_quote(symbol):
    key = "quote_%s.json" % symbol.upper()
    return _fetch_once(key,
                       lambda: _cache_quote(symbol, key),
                       lambda: _load_cache(key, QUOTE_TTL_H)) or {}


def _cache_quote(symbol, key):
    cached = _load_cache(key, QUOTE_TTL_H)
    if cached is not None:
        return cached
    q = _quote_now(symbol)
    if q:                       # 抓不到就不要寫空的進去蓋掉還堪用的舊值
        _save_cache(key, q)
    return q


def load_quotes(symbols, workers=8):
    """並行抓現價。抓不到的整檔略過 —— 現價是加值資訊，不能拖垮篩選。"""
    out = {}
    lock = threading.Lock()

    def work(sym):
        try:
            q = get_quote(sym)
        except Exception:
            q = {}
        if q:
            with lock:
                out[sym] = q

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(work, symbols))
    return out


def _is_regular_session(now_utc=None):
    """現在是不是美股**正常交易時段**（09:30–16:00 ET 的平日）。

    盤前（04:00–09:30）與盤後（16:00–20:00）刻意回 False —— 見 attach_quotes()。
    純時間計算，不打任何 API。`_et_offset_hours()` 定義在下面的排程區塊，
    Python 是呼叫時才解析名稱，所以順序沒問題。

    ⚠️ **美股國定假日不會被排除**（沒有假日表）。那幾天（一年約 9 天）
    會照常抓一次現價，拿到的是前一日收盤。成本可接受，
    不值得為此維護一份每年要更新的假日清單。
    """
    now_utc = now_utc or _utcnow()
    et = now_utc - timedelta(hours=_et_offset_hours(now_utc))
    if et.weekday() >= 5:
        return False
    return 570 <= et.hour * 60 + et.minute < 960      # 09:30 – 16:00 ET


def attach_quotes(rows):
    """把現價附加到篩選結果上。就地修改並回傳 (rows, 報價中繼資料)。

    `last_pct` 是**與前一日收盤的差幅**，用我們自己的收盤價算 ——
    不直接用 API 的 percentageChange，因為那是它自己的基準，
    跟我們表格上顯示的收盤價未必是同一天（例如我們的資料還沒更新到最新交易日）。
    """
    if not rows or os.environ.get("ENABLE_QUOTES", "1") != "1":
        return rows, {}
    # ⚠️ 只在**盤中**抓現價。
    #    盤前／盤後抓到的價格意義不大（成交量薄、價差大），
    #    但要付出完整的等待成本（每檔約 2.4 秒，50 檔就是 15 秒）。
    #    台灣早上看盤前計畫時美股已休市，這時篩選應該要**立刻**回來。
    #    時間判斷是純計算、不花任何網路請求。
    if not _is_regular_session():
        return rows, {"open": False}
    quotes = load_quotes([r["symbol"] for r in rows])
    meta = {}
    for r in rows:
        q = quotes.get(r["symbol"])
        if not q:
            continue
        r["last"] = q["price"]
        base = r.get("price")
        if base:
            r["last_pct"] = round((q["price"] - base) / base * 100, 2)
        r["last_ts"] = q.get("ts")
        if not meta:
            meta = {"status": q.get("status"), "kind": q.get("kind"), "ts": q.get("ts")}
    return rows, meta


# 年增率級距（給結果太多時的下拉篩選用）
def yoy_bucket(y):
    if y is None:
        return None
    if y < 0:
        return "neg"
    if y < 20:
        return "lo"
    if y < 50:
        return "mid"
    return "hi"


# ---------------------------------------------------------------- 均線計算

def _sma(closes, period):
    """最後一筆的簡單移動平均；資料不足回 None。"""
    if len(closes) < period:
        return None
    return sum(closes[-period:]) / period


def _ma_series(closes, period, back):
    """回傳最近 back 天的均線值（由舊到新）；不足回 []。"""
    if len(closes) < period + back - 1:
        return []
    return [sum(closes[i - period:i]) / period
            for i in range(len(closes) - back + 1, len(closes) + 1)]


# 創新高：與台股版同一套設計 —— **容忍 2% 誤差**。
# 理由（見台股版文章 040）：貼近前高但差一點點，意義跟剛好突破幾乎相同，
# 硬要「嚴格超越」會漏掉一堆正在測試前高的股票。
NH_TOL = 0.02
# ⚠️ 最長級距（1260）必須 <= HIST_DAYS，否則那一級永遠算不出來（見 HIST_DAYS 的註解）。
# ⚠️ **沒有「歷史新高」這一級，而且不該加。** 手上只有 5 年資料，
#    標成「歷史新高」等於宣稱一件我們沒有證據的事 —— 股價完全可能 6 年前更高。
#    台股版有這一級，是因為它有 6 年的 FinMind 資料。兩邊不要互相類比。
NH_TIERS = [("5y", 1260, "5年新高"), ("3y", 756, "3年新高"), ("2y", 504, "2年新高"),
            ("1y", 252, "1年新高"), ("6m", 126, "半年新高"), ("3m", 63, "3個月新高")]
NH_LABEL = {"5y": "5年新高", "3y": "3年新高", "2y": "2年新高", "1y": "1年新高",
            "6m": "半年新高", "3m": "3個月新高", "": "—"}
NH_ORDER = ["5y", "3y", "2y", "1y", "6m", "3m"]


def new_high_label(closes):
    """回傳最強的創新高級距 key（"1y"/"6m"/"3m"），都不符合回 ""。

    判定：最新收盤 >= 該期間最高收盤 × (1 - 2%)。
    由長到短檢查，取最長的那個 —— 創 1 年新高當然也創了 3 個月新高，
    顯示最長的才有資訊量。
    資料不足該期間長度時跳過該級距（不會用不完整的區間硬算）。
    """
    if not closes:
        return ""
    last = closes[-1]
    for key, n, _ in NH_TIERS:
        if len(closes) < n:
            continue
        if last >= max(closes[-n:]) * (1 - NH_TOL):
            return key
    return ""


# ---------------------------------------------------------------- 名言卡
#
# ⚠️⚠️ **`quotes/` 兩個專案共用同一份內容，新增名言必須兩邊一起加。**
#    來源是台股咖啡館（2026-08-07 複製過來，中英各 4 位作者、68 張卡）。
#    只加一邊的話，兩站的「第 N / 68」編號會對不上，
#    而且使用者在兩站之間切換時會發現內容不一樣 —— 那看起來像其中一站壞了。
#    📌 慣例寫在 `quotes/_如何新增名言.md.txt` 與兩邊的 PROJECT_CONTEXT。
QUOTES_DIR = os.environ.get("QUOTES_DIR") or os.path.join(BASE_DIR, "quotes")


def _load_quotes(lang="zh"):
    """讀名言檔，回傳 ([(作者, 主題, [句子...]), ...], [來源說明...])。

    front-matter：author（顯示名）、full（完整介紹）、
    mode（single＝一句一卡／group＝一主題一卡）。內文用 `## 主題` 分段。
    ⚠️ 中英**檔名必須完全一致**且主題數、句數相同 —— 系統是用「第幾張卡」
       對應翻譯的，數量不同會配到錯的句子（`檢查名言分類.command` 會驗）。
    """
    base = QUOTES_DIR if lang == "zh" else os.path.join(QUOTES_DIR, "en")
    cards, sources = [], []
    if not os.path.isdir(base):
        return cards, sources
    for fn in sorted(os.listdir(base)):
        if not fn.endswith(".md"):
            continue
        try:
            with open(os.path.join(base, fn), "r", encoding="utf-8") as f:
                raw = f.read()
        except Exception:
            continue
        meta, body = {}, raw
        if raw.startswith("---"):
            parts = raw.split("---", 2)
            if len(parts) >= 3:
                for ln in parts[1].strip().split("\n"):
                    if ":" in ln:
                        k, v = ln.split(":", 1)
                        meta[k.strip()] = v.strip()
                body = parts[2]
        author = meta.get("author", fn[:-3])
        mode = meta.get("mode", "single")
        if meta.get("full"):
            sources.append(meta["full"])
        tag, buf = None, []

        def flush():
            if not tag or not buf:
                return
            if mode == "group":
                cards.append((author, tag, list(buf)))
            else:
                for one in buf:
                    cards.append((author, tag, [one]))
        for ln in body.split("\n"):
            t = ln.strip()
            if t.startswith("## "):
                flush()
                tag, buf = t[3:].strip(), []
            elif t:
                buf.append(t)
        flush()
    return cards, sources


QUOTES, QUOTE_SOURCES = _load_quotes("zh")
QUOTES_EN, QUOTE_SOURCES_EN = _load_quotes("en")

# 市場階段 → 適合的名言主題。**key 與 PHASE_UI／MARKET_LIFECYCLE 完全相同**，
# 所以台股那份可以直接沿用（兩站的五個階段名一致）。
REGIME_TAGS = {
    "tailwind": ["上漲怎麼看", "持有贏家", "領導股", "CAN SLIM",
                 "只買突破", "研究歷史"],
    "transition": ["耐心與等待", "操作頻率", "紀律與節制", "等待的重要",
                   "等市場確認", "選擇戰場", "樂觀的代價", "賣出的重要"],
    "riskoff": ["下跌與虧損", "永遠不要攤平", "停損", "情緒管理", "快速停損"],
    "recovery_confirmed": ["趨勢才是真相", "順勢而為", "先勝後戰"],
}
# 不綁盤勢的通用主題。首頁固定會多顯示一張，每天輪替。
GENERIC_TAGS = ["投機者", "確定與隨機", "消息", "供需與市場", "市場的本質", "知己知彼"]


def _quote_set(lang):
    """對應語言的名言卡；英文缺檔時自動回退中文，不會空白。"""
    if lang == "en" and QUOTES_EN:
        return QUOTES_EN, QUOTE_SOURCES_EN
    return QUOTES, QUOTE_SOURCES


def _quote_day_no():
    """用**美東日期**當輪替基準（這個站講的是美股）。

    ⚠️ 不要用 UTC：美東下午還是同一個交易日，UTC 卻已經跳到隔天，
       名言會在盤中換掉 —— 使用者看到的是「早上一句、下午另一句」。
    """
    et = _utcnow() - timedelta(hours=_et_offset_hours(_utcnow()))
    return (et - datetime(2026, 1, 1, tzinfo=timezone.utc)).days


def _pick_by_tags(lang, tags, offset=0):
    """從指定主題挑一張當日名言；主題對不上就回 None。

    ⚠️⚠️ **池子一律用中文名言算索引。** 英文檔的主題是英文（`## Discipline`），
       各自比對會挑到不同索引 —— 切換語言就變成另一則，
       破壞「切語言看到的是同一則的翻譯」這個保證。
    """
    cards, _ = _quote_set(lang)
    if not cards:
        return None
    pool = [i for i, c in enumerate(QUOTES) if c[1] in tags and i < len(cards)]
    if not pool:
        return None
    idx = pool[(_quote_day_no() + offset) % len(pool)]
    author, tag, lines = cards[idx]
    return {"author": author, "tag": tag, "lines": lines,
            "no": idx + 1, "total": len(cards)}


def _daily_quotes(n=2, lang="zh"):
    """全庫每日輪替（最後防線）。同一天固定不變 —— 每次重整都換會顯得很隨便。"""
    cards, _ = _quote_set(lang)
    if not cards:
        return []
    out, total = [], len(cards)
    for i in range(n):
        idx = (_quote_day_no() * n + i) % total
        author, tag, lines = cards[idx]
        out.append({"author": author, "tag": tag, "lines": lines,
                    "no": idx + 1, "total": total})
    return out


def home_quotes(lang="zh", phase=None):
    """首頁兩張卡：**第一張跟著今天的市場階段，第二張每天輪一張通用**。

    ⚠️ 任何一張挑不到都安全降級：階段挑不到（unknown 或主題名打錯）→ 用通用補；
       通用也挑不到 → 退回全庫輪替。**首頁寧可少一張，也不要空白。**
    """
    out = []
    tags = REGIME_TAGS.get(phase or "")
    if tags:
        q = _pick_by_tags(lang, tags)
        if q:
            out.append(q)
    g = _pick_by_tags(lang, GENERIC_TAGS, offset=1 if out else 0)
    if g and (not out or g["no"] != out[0]["no"]):
        out.append(g)
    if len(out) < 2:
        for q in _daily_quotes(2, lang):
            if all(q["no"] != o["no"] for o in out):
                out.append(q)
            if len(out) == 2:
                break
    return out[:2]


# ---------------------------------------------------------------- 均線扣抵法
#
# 與台股版**同一套算法、同樣的函式名**（`_ma_deduction` / `_deduction_index_backtest`）——
# 兩邊要改就一起改。差別只有均線組合與資料來源。
#
# 「扣抵」是移動平均的算術性質，不是預測：
#   明日 MA = 今日 MA + (明日收盤 − 扣抵值) / N
#   扣抵值 = N 天前的那一筆收盤（明天會被移出視窗的那根 K 棒）
# 所以**扣抵值比現價低 → 均線必定上揚**，跟明天漲不漲沒有關係。
#
# ⚠️ **台股用 60／120（季線／半年線），美股用 50／150。**
#    50 日線在美股的地位相當於台股季線，150 日線是歐尼爾與 Minervini 的趨勢模板用的那條。
#    直接把 60／120 搬過來會變成「畫面說季線、實際算的是別的東西」。
# ⚠️⚠️ **為什麼是 50／100／150 三條，而不是選一條。**
#    2026-08-07 用 `回測跌破均線.command` 實測納斯達克綜合指數（1971 年以來）。
#    ⚠️⚠️ **那份回測有兩種問法，答案差一個量級：**
#      【A】每次穿越都當獨立事件 → 中位僅 −2%、七到九成在 20 日內收回
#      【B】用循環切段、只取底部前最後一次跌破 → 中位 −15%~−20%
#    **兩個都對，回答的是不同問題。**【B】用了「哪一次是最後一次」這個未來資訊，
#    不是即時訊號的期望值。
#
#    在【B】的定義下，100MA 三個期間都比 150MA 深 1.3~3 個百分點
#    （近 10 年 −19.8% vs −16.8%、近 25 年 −17.4% vs −15.3%、
#      1971 以來 −16.7% vs −15.4%），在【A】的假訊號率也不比 150MA 高。
#    **兩個角度都不輸** —— 這支持首頁市場階段用 100MA 當逆風線（PHASE_SLOW_MA），
#    也支持扣抵法把它納進來。
#
#    而 150MA 仍然要留：找強勢股的 MA_SET 與市場寬度都用它，
#    使用者在別的頁面看到的就是這條。三條都算，計算成本幾乎是零。
#
# 📌 **這一段的第一版寫成「100 與 150 分不出高下」，是因為只做了【A】。**
#    那正是台股 `台股大盤循環回測.md` 標為「已作廢的錯誤算法」的同一個坑。
#    改參數之前先確認你引用的數字回答的是哪一個問題。
#
# 📌 回測另一個重要發現：**單次跌破的假訊號率 71~93%** ——
#    所以扣抵法只回答「均線幾天後會走到這裡」，**不要延伸成買賣訊號**。
DEDUCT_MAS = (50, 100, 150)
# ⚠️⚠️ **這個值必須 >= 最長的均線天數。**
#    盤整情境下，N 日均線要「整個視窗都換成目標價」才會等於目標價 —— 也就是**剛好 N 天**。
#    往後推的天數若小於 N，那條均線的「盤整」那一列就會**永遠顯示「超過 N 個交易日」**，
#    而正確答案其實是算得出來的。使用者會以為那條線追不上，實際上只是我們沒算完。
DEDUCT_MAX_DAYS = max(DEDUCT_MAS)
def _ma_deduction(closes, target, days_ahead=DEDUCT_MAX_DAYS, periods=DEDUCT_MAS):
    """均線扣抵試算。回傳每條均線的現值、明日扣抵 K 棒、追上目標所需交易日。

    ⚠️ **「追上」要分兩個方向講清楚**：均線在價格下方時是均線往上追；
       在上方時是均線往下貼近。兩者意義完全相反。
    ⚠️ 均線**現在就已經到位**時天數是 0 不是 1 —— 顯示 1 會讓人以為還有一天。
    """
    out = {}
    for n in periods:
        if len(closes) < n:
            out[str(n)] = {"period": n, "ma": None, "error": "not_enough"}
            continue
        window = [float(x) for x in closes[-n:]]
        ma_now = sum(window) / n
        deduct_next = window[0]
        below = ma_now < target
        price = float(target)
        w = list(window)
        days, path, crossed = 0, [], None
        if (below and ma_now >= target) or (not below and ma_now <= target):
            crossed = 0
        for i in range(1, days_ahead + 1 if crossed is None else 1):
            w = w[1:] + [price]
            ma = sum(w) / n
            days = i
            if i <= 30 or i % 5 == 0:
                path.append({"d": i, "ma": round(ma, 2), "price": round(price, 2)})
            if crossed is None and ((below and ma >= price) or (not below and ma <= price)):
                crossed = i
                break
        out[str(n)] = {
            "period": n,
            "ma": round(ma_now, 2),
            "gap_pct": round((target - ma_now) / ma_now * 100, 2) if ma_now else None,
            "deduct_next": round(deduct_next, 2),
            "rising": deduct_next < target,
            "side": "below" if below else "above",
            "days": crossed,
            "days_scanned": days,
            "path": path,
        }
    return out


def _deduction_index_backtest(rows, short_ma=50, long_ma=150, years=10):
    """多頭首次回到 150MA 附近後，追蹤正式跌破、修復與最大額外跌幅。"""
    clean = []
    for date, close in rows:
        try:
            day = datetime.strptime(str(date)[:10], "%Y-%m-%d").date()
            value = float(close)
            if value > 0:
                clean.append((day, value))
        except (TypeError, ValueError):
            continue
    clean.sort(key=lambda row: row[0])
    if len(clean) < long_ma + 20:
        return {"error": "not_enough_history", "events": []}
    dates = [row[0] for row in clean]
    closes = [row[1] for row in clean]

    def rolling_ma(period):
        out = [None] * len(closes)
        total = sum(closes[:period])
        out[period - 1] = total / period
        for index in range(period, len(closes)):
            total += closes[index] - closes[index - period]
            out[index] = total / period
        return out

    short_values = rolling_ma(short_ma)
    long_values = rolling_ma(long_ma)
    cutoff = dates[-1] - timedelta(days=round(years * 365.25))
    horizon_sessions = 252
    events, index, bull_streak, armed = [], long_ma, 0, False
    while index < len(closes):
        bull = (closes[index] > short_values[index] > long_values[index]
                and closes[index] > long_values[index] * 1.04)
        bull_streak = bull_streak + 1 if bull else 0
        if bull_streak >= 20:
            armed = True
        ratio = closes[index] / long_values[index]
        prior_ratio = closes[index - 1] / long_values[index - 1]
        if (armed and dates[index] >= cutoff and 0.96 <= ratio <= 1.04
                and prior_ratio > 1.04):
            end = min(len(closes) - 1, index + horizon_sessions)
            half_break = None
            for future in range(index + 1, end + 1):
                if (half_break is None and future >= index + 3 and all(
                        closes[pos] <= long_values[pos] * 0.95
                        for pos in (future - 2, future - 1, future))):
                    half_break = future
                if half_break is not None:
                    break

            def event_value(position):
                if position is None:
                    return {"date": None, "sessions": None, "months": None}
                return {"date": dates[position].isoformat(),
                        "sessions": position - index,
                        "months": round((dates[position] - dates[index]).days / 30.44, 1)}

            recovery = None
            if half_break is not None:
                for future in range(half_break, len(closes)):
                    if future >= half_break + 2 and all(
                            closes[pos] >= long_values[pos]
                            for pos in (future - 2, future - 1, future)):
                        recovery = future
                        break
            recovery_end = recovery if recovery is not None else len(closes) - 1
            low_position = (min(range(half_break, recovery_end + 1),
                                key=lambda pos: closes[pos])
                            if half_break is not None else None)
            max_drawdown = (round((closes[low_position] / closes[half_break] - 1) * 100, 1)
                            if low_position is not None else None)
            events.append({"signal_date": dates[index].isoformat(),
                           "followup_sessions": len(closes) - 1 - index,
                           "half_break": event_value(half_break),
                           "half_recovery": ({"date": dates[recovery].isoformat(),
                                              "sessions": recovery - half_break,
                                              "months": round((dates[recovery] - dates[half_break]).days / 30.44, 1)}
                                             if recovery is not None else
                                             {"date": None, "sessions": None, "months": None}),
                           "max_drawdown_pct": max_drawdown,
                           "low_date": (dates[low_position].isoformat()
                                        if low_position is not None else None)})
            bull_streak, armed = 0, False
        index += 1

    def median(values):
        ordered = sorted(values)
        size = len(ordered)
        if not size:
            return None
        return round(ordered[size // 2] if size % 2 else
                     (ordered[size // 2 - 1] + ordered[size // 2]) / 2, 1)

    horizons = {}
    for months in range(3, 13):
        sessions = months * 21
        eligible = [event for event in events
                    if event["followup_sessions"] >= sessions
                    or (event["half_break"]["sessions"] is not None
                        and event["half_break"]["sessions"] <= sessions)]
        half_hits = sum(event["half_break"]["sessions"] is not None
                        and event["half_break"]["sessions"] <= sessions for event in eligible)
        horizons[str(months)] = {
            "eligible": len(eligible), "half_breaks": half_hits,
            "half_pct": round(half_hits / len(eligible) * 100, 1) if eligible else None}
    return {"as_of": dates[-1].isoformat(), "from": cutoff.isoformat(), "years": years,
            "short_ma": short_ma, "long_ma": long_ma, "zone_pct": 4,
            "bull_confirm_sessions": 20, "horizon_sessions": horizon_sessions,
            "event_count": len(events), "events": events, "horizons": horizons,
            "max_drawdown_median_pct": median([event["max_drawdown_pct"] for event in events
                                                if event["max_drawdown_pct"] is not None]),
            "half_median_months": median([event["half_break"]["months"] for event in events
                                          if event["half_break"]["months"] is not None])}


# ---------------------------------------------------------------- 風控頁
#
# 資料口徑已於 2026-08-07 用 `檢查資料口徑.command` 實測確認：
#   ・整合行情的成交（AAPL 單日 4,600 萬股，級距對）
#   ・高低價**不含盤前盤後**（70 次跳空只有 6% 被前一日高低涵蓋）
#   ・**只還原拆股、不還原配息**（KO／JNJ／PG 各 274 天重疊，差異 0.000%）
#
# ⚠️⚠️ **停損價是這個站上唯一一個使用者會直接照著下單的數字。**
#    其他欄位算錯，使用者頂多多看兩眼；停損算錯，他會真的把單掛在錯的價位。
#    所以這一區的任何一個數字，寧可顯示「—」也不要顯示可疑的值。
RISK_MAX = 5                    # 最多五檔，與台股風控版一致
RISK_ATR_PERIOD = 14
RISK_VOL_SESSIONS = 126         # 半年年化波動率
RISK_BETA_SESSIONS = 252        # Beta 用近一年
RISK_OHLC_DAYS = 150            # 抓幾個日曆天的 OHLC（約 100 個交易日，ATR14 綽綽有餘）
RISK_OHLC_TTL_H = 12
RISK_STOP_MULTIPLES = (1.5, 2.0, 3.0)


def _hist_ohlc_nasdaq(symbol):
    """近三個多月的 OHLC。**只給風控頁用，不進 `hist_` 快取。**

    ⚠️ `hist_` 只存 [日期, 收盤價]，是均線／創新高／RS 的唯一來源，
       定義必須穩定。OHLC 另存一份，兩者不要混。
    ⚠️ `todate` 一定要用今天 —— 端點對「結束日在過去」的區間會回空
       （2026-08-07 實測，第一版檢查腳本就是栽在這裡）。
    """
    to = _utcnow()
    frm = to - timedelta(days=RISK_OHLC_DAYS)
    j = _get(NASDAQ_HIST.format(sym=symbol.upper(),
                                frm=frm.strftime("%Y-%m-%d"),
                                to=to.strftime("%Y-%m-%d")), timeout=40, tries=2).json()
    raw = (((j or {}).get("data") or {}).get("tradesTable") or {}).get("rows") or []
    out = []
    for r in raw:
        d = (r.get("date") or "").strip()
        o, h, l, c = (_num(r.get("open")), _num(r.get("high")),
                      _num(r.get("low")), _num(r.get("close")))
        if not d or None in (h, l, c):
            continue
        try:
            mm, dd, yy = d.split("/")
        except ValueError:
            continue
        out.append({"date": "%s-%s-%s" % (yy, mm, dd),
                    "open": o, "high": h, "low": l, "close": c})
    out.sort(key=lambda x: x["date"])
    return out


def get_risk_daily(symbol):
    """逐檔快取 12 小時的 OHLC。抓不到時**不寫空快取**（否則整天都是空的）。"""
    key = "risk_daily_%s.json" % symbol.upper()
    cached = _load_cache(key, RISK_OHLC_TTL_H)
    if cached is not None:
        return cached
    try:
        rows = _hist_ohlc_nasdaq(symbol)
    except Exception:
        rows = []
    if rows:
        _save_cache(key, rows)
    return rows


def _atr(records, period=RISK_ATR_PERIOD):
    """Wilder ATR。records 是依日期排序的 high/low/close 字典串列。

    ⚠️ 真實波幅 = max(當日高低, |高−前收|, |低−前收|)。
       **中間那兩項就是跳空。** 所以「高低價不含盤後」不代表財報跳空被忽略 ——
       跳空會完整反映在隔天的 TR 上，這正是 Wilder 這樣定義的原因。
    """
    trs, prev_close = [], None
    for row in records:
        try:
            high, low, close = float(row["high"]), float(row["low"]), float(row["close"])
        except (KeyError, TypeError, ValueError):
            continue
        tr = high - low if prev_close is None else max(
            high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)
        prev_close = close
    if len(trs) < period:
        return None
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


def _daily_returns(closes):
    return [(closes[i] / closes[i - 1] - 1)
            for i in range(1, len(closes)) if closes[i - 1]]


def _annual_vol(closes, sessions=RISK_VOL_SESSIONS):
    """年化波動率（%）：日報酬標準差 × √252。資料不足回 None。"""
    if len(closes) < sessions + 1:
        return None
    rs = _daily_returns(closes[-(sessions + 1):])
    if len(rs) < 2:
        return None
    mean = sum(rs) / len(rs)
    var = sum((x - mean) ** 2 for x in rs) / (len(rs) - 1)
    return math.sqrt(var) * math.sqrt(252) * 100


def _beta(dated_closes, idx_map, sessions=RISK_BETA_SESSIONS):
    """對納斯達克綜合指數的 Beta。

    ⚠️ **一定要按日期對齊再算報酬**，不能各自取最後 N 筆。
       個股與指數的資料日期常常差一天（FRED 慢一個交易日），
       各取各的會把不同天的報酬配成一對 —— 算出來的 Beta 看起來正常，卻是錯的。
    """
    if not idx_map:
        return None
    pairs = [(d, c, idx_map[d]) for d, c in dated_closes if d in idx_map and c]
    if len(pairs) < 60:
        return None
    pairs = pairs[-(sessions + 1):]
    sr = _daily_returns([p[1] for p in pairs])
    ir = _daily_returns([p[2] for p in pairs])
    n = min(len(sr), len(ir))
    if n < 30:
        return None
    sr, ir = sr[-n:], ir[-n:]
    im = sum(ir) / n
    sm = sum(sr) / n
    var = sum((x - im) ** 2 for x in ir)
    if var <= 0:
        return None
    cov = sum((sr[i] - sm) * (ir[i] - im) for i in range(n))
    return cov / var


def _relative_strength_scores(periods=(20, 60, 120)):
    """以目前市值前 300 大為固定比較母體，轉成 1～99 百分位。

    只讀已有 hist_ 快取，不因使用者開風控頁就連網抓 300 檔。
    """
    universe = (_load_cache("universe.json", None) or [])[:300]
    histories = {}
    for stock in universe:
        sym = str(stock.get("symbol") or "").upper()
        rows = _load_cache("hist_%s.json" % sym, None) or []
        if sym and rows:
            histories[sym] = rows
    result = {sym: {} for sym in histories}
    for period in periods:
        gains = {}
        for sym, rows in histories.items():
            closes = [float(r[1]) for r in rows if len(r) > 1 and r[1] is not None]
            if len(closes) > period and closes[-period - 1] > 0:
                gains[sym] = closes[-1] / closes[-period - 1] - 1
        ordered = sorted(gains, key=lambda sym: (gains[sym], sym))
        total = len(ordered)
        for index, sym in enumerate(ordered):
            score = 99 if total == 1 else 1 + index / max(1, total - 1) * 98
            result.setdefault(sym, {})["rs%d" % period] = int(round(score))
    return result


def risk_metrics(symbols):
    """回傳每一檔的風控指標。找不到資料的欄位一律 None，前端顯示「—」。"""
    idx = _load_cache("nasdaq_index.json", 24 * 365) or {}
    uni = {u.get("symbol"): u for u in (_load_cache("universe.json", None) or [])}
    rs_scores = _relative_strength_scores()
    structures = get_breakout_structures(symbols)
    out = []
    for sym in symbols[:RISK_MAX]:
        sym = (sym or "").upper().strip()
        if not sym:
            continue
        hist = get_history(sym) or []
        closes = [c for _d, c in hist]
        ohlc = get_risk_daily(sym)
        atr = _atr(ohlc)
        last = closes[-1] if closes else None
        # ⚠️ ATR 與收盤價要用**同一批資料的最後一天**才對得起來；
        #    OHLC 有抓到就以它為準，因為 ATR 是從它算的。
        if ohlc:
            last = ohlc[-1]["close"]
        mas = {p: _sma(closes, p) for p in MA_SET}
        vol, beta = _annual_vol(closes), _beta(hist, idx)
        u = uni.get(sym) or {}
        out.append({
            "symbol": sym,
            "name": u.get("name") or sym,
            "name_zh": zh_company(sym, u.get("name") or sym),
            "sector": u.get("sector") or "",
            "sector_zh": zh_sector(u.get("sector") or ""),
            "close": round(last, 2) if last else None,
            "as_of": (ohlc[-1]["date"] if ohlc else (hist[-1][0] if hist else None)),
            "atr": round(atr, 2) if atr else None,
            "atr_pct": round(atr / last * 100, 2) if (atr and last) else None,
            "vol": round(vol, 1) if vol else None,
            "align": align_label(mas),
            "beta": round(beta, 2) if beta is not None else None,
            "ma": {str(p): (round(v, 2) if v else None) for p, v in mas.items()},
            "sessions": len(ohlc),
            "rs20": rs_scores.get(sym, {}).get("rs20"),
            "rs60": rs_scores.get(sym, {}).get("rs60"),
            "rs120": rs_scores.get(sym, {}).get("rs120"),
            "structure": structures.get(sym, {}),
        })
    return out


def align_label(mas):
    """由 {10:值, 20:值, 50:值, 200:值} 判定均線排列。

    與台股版同一套分類，只是週期換成美股習慣：
      strict_bull  嚴格多頭  10 > 20 > 50 > 150
      loose_bull   寬鬆多頭  10 > 20 > 50
      squeeze      均線糾結  四線收斂在 5% 內（優先判斷）
      loose_bear   寬鬆空頭  10 < 20 < 50
      strict_bear  嚴格空頭  10 < 20 < 50 < 150
      none         無序
    條件是照 MA_SET 的順序比較，所以改 MA_SET 這裡不必動。
    """
    vals = [mas.get(p) for p in MA_SET]
    if any(v is None for v in vals):
        return "none"
    lo, hi = min(vals), max(vals)
    if lo > 0 and (hi - lo) / lo <= 0.05:
        return "squeeze"
    a, b, c, d = vals                       # 依 MA_SET 順序：短 → 長
    if a > b > c > d:
        return "strict_bull"
    if a < b < c < d:
        return "strict_bear"
    if a > b > c:
        return "loose_bull"
    if a < b < c:
        return "loose_bear"
    return "none"


def _ma_desc(sign):
    """由 MA_SET 產生排列說明，例如 '10>20>50>150'。"""
    return sign.join(str(p) for p in MA_SET)


ALIGN_NAMES = {
    "strict_bull": ("嚴格多頭（%s）" % _ma_desc(">"), "Strict bullish (%s)" % _ma_desc(">")),
    "loose_bull": ("寬鬆多頭（%s）" % ">".join(str(p) for p in MA_SET[:3]),
                   "Loose bullish (%s)" % ">".join(str(p) for p in MA_SET[:3])),
    "squeeze": ("均線糾結（四線收斂 5% 內）", "MA squeeze (within 5%)"),
    "loose_bear": ("寬鬆空頭（%s）" % "<".join(str(p) for p in MA_SET[:3]),
                   "Loose bearish (%s)" % "<".join(str(p) for p in MA_SET[:3])),
    "strict_bear": ("嚴格空頭（%s）" % _ma_desc("<"), "Strict bearish (%s)" % _ma_desc("<")),
    "none": ("無序", "Unordered"),
}


# ---------------------------------------------------------------- 飆股前期結構回溯

def _structure_shape_labels(prices, allow_short=False):
    """只用收盤價輪廓做啟發式分類，不冒充 OHLCV 型態確認。"""
    vals = [float(x) for x in prices if x is not None]
    if len(vals) < 30:
        return []
    n, lo = len(vals), min(vals)
    trough = vals.index(lo)
    labels = []
    lows = []
    for i in range(10, n - 10):
        if vals[i] <= lo * 1.10 and vals[i] <= min(vals[i - 10:i + 11]):
            if not lows or i - lows[-1] >= 25:
                lows.append(i)
    if any(max(vals[a:b + 1]) >= max(vals[a], vals[b]) * 1.12
           for a, b in zip(lows, lows[1:])):
        labels.append("多重底")

    recent = vals[-min(120, n):]
    cuts = [recent[:len(recent) // 3],
            recent[len(recent) // 3:2 * len(recent) // 3],
            recent[2 * len(recent) // 3:]]
    amps = [(max(x) / min(x) - 1) for x in cuts if x and min(x) > 0]
    if len(amps) == 3 and amps[0] > amps[1] > amps[2] and amps[2] <= amps[0] * .72:
        labels.append("VCP 波動收縮")

    central = .18 <= trough / max(1, n - 1) <= .78
    if n >= (60 if allow_short else 120) and central:
        labels.append("U 型底")
    if n >= (60 if allow_short else 90) and central:
        tail = vals[-min(35, n // 4):]
        ceiling = max(vals[0], vals[-1])
        handle_dd = min(tail) / ceiling - 1 if ceiling else 0
        if -.20 <= handle_dd <= -.04:
            labels.append("杯柄")
    if n >= 240:
        middle = vals[int(n * .15):max(int(n * .85), int(n * .15) + 1)]
        if middle and min(middle) > 0 and max(middle) / min(middle) - 1 <= .50:
            labels.append("長期橫盤")
    return labels[:3]


def _structure_progress_metrics(values, peak_i, trough_i):
    """Price-only early diagnostics calculated with data available today."""
    current, peak = float(values[-1]), float(values[peak_i])
    right = [float(x) for x in values[trough_i:]]
    cut1, cut2 = len(right) // 3, len(right) * 2 // 3
    thirds = [right[:cut1], right[cut1:cut2], right[cut2:]]
    lows = [min(x) for x in thirds if x]
    higher_lows = (len(lows) == 3 and lows[1] >= lows[0] * 1.01 and
                   lows[2] >= lows[1] * .995)
    recent = [float(x) for x in values[-min(60, len(values)):]]
    cut1, cut2 = len(recent) // 3, len(recent) * 2 // 3
    blocks = [recent[:cut1], recent[cut1:cut2], recent[cut2:]]
    amplitudes = [(max(x) / min(x) - 1) * 100
                  for x in blocks if x and min(x) > 0]
    contraction = (len(amplitudes) == 3 and
                   amplitudes[0] > amplitudes[1] > amplitudes[2])

    def ma_rising(period):
        if len(values) < period + 10:
            return False
        return (sum(values[-period:]) / period >
                sum(values[-period - 10:-10]) / period)

    ma20_rising, ma60_rising = ma_rising(20), ma_rising(60)
    signals = [higher_lows, contraction, ma20_rising, ma60_rising]
    return {
        "progress_to_prior_high_pct": round(current / peak * 100, 1),
        "right_side_higher_lows": higher_lows,
        "volatility_contracting": contraction,
        "ma20_rising": ma20_rising, "ma60_rising": ma60_rising,
        "early_signal_score": sum(bool(x) for x in signals),
        "early_signal_total": len(signals),
        "volume_contraction": None, "breakout_volume_expansion": None,
    }


def _structure_cycle_history(dates, values, primary):
    """Record the primary base and independently rearm after later 20% pullbacks."""
    if not primary.get("available") or primary.get("prior_high") is None:
        return []

    def locate(text):
        day = str(text or "").replace("/", "-")
        try:
            return dates.index(day)
        except ValueError:
            return None

    def gain_at(pos):
        gains = []
        for days_back in (20, 40, 60):
            if pos > days_back and values[pos - days_back] > 0:
                gains.append((values[pos] / values[pos - days_back] - 1) * 100)
        return max(gains) if gains else float("-inf")

    def date_at(pos):
        return dates[pos].replace("-", "/") if pos is not None else None

    first_confirmation = locate(primary.get("confirmation_date"))
    first_peak = locate(primary.get("prior_high_date"))
    cycles = [{
        "cycle_no": 1, "cycle_type": "primary",
        "status": breakout_structure_status(primary),
        "prior_high": primary.get("prior_high"),
        "prior_high_date": primary.get("prior_high_date"),
        "trough": primary.get("trough"), "trough_date": primary.get("trough_date"),
        "max_drawdown_pct": primary.get("max_drawdown_pct"),
        "development_date": primary.get("development_date"),
        "warning_date": primary.get("early_warning_date"),
        "confirmation_date": primary.get("confirmation_date"),
        "consolidation_sessions": (first_confirmation - first_peak
                                    if first_confirmation is not None and
                                    first_peak is not None else None),
    }]
    if first_confirmation is None:
        return cycles

    cursor = first_confirmation
    while cursor + 2 < len(values):
        peak_i, peak = cursor + 1, float(values[cursor + 1])
        drawdown_started = False
        trough_i = developing_i = warning_i = confirmation_i = None
        for pos in range(peak_i + 1, len(values)):
            value = float(values[pos])
            if not drawdown_started:
                if value >= peak:
                    peak, peak_i = value, pos
                if pos > peak_i and value <= peak * .80:
                    drawdown_started, trough_i = True, pos
                continue
            if value < float(values[trough_i]):
                trough_i = pos
            if pos - peak_i < STRUCTURE_REBASE_MIN_SESSIONS:
                continue
            if developing_i is None and value >= peak * .80:
                developing_i = pos
            if developing_i is not None and warning_i is None and value >= peak * .90:
                warning_i = pos
            if (developing_i is not None and value >= peak * .98
                    and gain_at(pos) > 30):
                confirmation_i = pos
                break
        if not drawdown_started:
            break
        current_progress = float(values[-1]) / peak
        if confirmation_i is not None:
            status = "matched"
        elif warning_i is not None and current_progress >= .90:
            status = "near"
        elif developing_i is not None and current_progress >= .80:
            status = "developing"
        else:
            status = "resetting"
        end_i = confirmation_i if confirmation_i is not None else len(values) - 1
        cycles.append({
            "cycle_no": len(cycles) + 1, "cycle_type": "rebase", "status": status,
            "prior_high": round(peak, 2), "prior_high_date": date_at(peak_i),
            "trough": round(float(values[trough_i]), 2), "trough_date": date_at(trough_i),
            "max_drawdown_pct": round((float(values[trough_i]) / peak - 1) * 100, 1),
            "development_date": date_at(developing_i), "warning_date": date_at(warning_i),
            "confirmation_date": date_at(confirmation_i),
            "consolidation_sessions": end_i - peak_i,
            "confirmation_momentum_pct": (round(gain_at(confirmation_i), 1)
                                           if confirmation_i is not None else None),
        })
        if confirmation_i is None:
            break
        cursor = confirmation_i
    return cycles


def analyze_breakout_structure(rows, lookback_sessions=None):
    """辨識前高、至少 20% 回落、三個月整理與近期重回前高。"""
    clean = {}
    for row in rows or []:
        try:
            d, v = str(row[0])[:10], float(row[1])
            datetime.strptime(d, "%Y-%m-%d")
            if v > 0:
                clean[d] = v
        except (TypeError, ValueError, IndexError):
            continue
    points = sorted(clean.items())[-int(lookback_sessions or 1260):]
    min_required = 110 if lookback_sessions and int(lookback_sessions) <= 126 else 252
    if len(points) < min_required:
        return {"available": False, "matched": False,
                "reason": "所選期間的長期資料不足", "chart": []}

    # 美股真實單日漲跌可超過 15%，只攔截接近整數比例的疑似未還原拆股。
    split_breaks = _find_split_breaks(points)
    if split_breaks:
        bad, ratio = split_breaks[-1]
        return {"available": False, "matched": False,
                "reason": "收盤價在 %s 有疑似拆股斷層（%s）" % (bad, ratio),
                "chart": []}

    dates = [x[0] for x in points]
    values = [float(x[1]) for x in points]
    n, current = len(values), values[-1]
    recent = {days: (current / values[-days - 1] - 1) * 100
              for days in (20, 40, 60)
              if n > days and values[-days - 1] > 0}
    recent_days, recent_gain = max(recent.items(), key=lambda x: x[1])
    candidates = []
    for i in range(40, n - 60):
        peak = values[i]
        if peak <= 0 or peak < max(values[i - 40:i + 1]) * .995:
            continue
        if current < peak * .80:
            continue
        trough_i = min(range(i + 1, n), key=lambda j: values[j])
        drawdown = (values[trough_i] / peak - 1) * 100
        if drawdown > -20:
            continue
        eligible = max(i + 60, trough_i + 1)
        developing_starts = [j for j in range(eligible, n)
                             if values[j] >= peak * .80 and
                             (j == eligible or values[j - 1] < peak * .80)]
        if not developing_starts:
            continue
        developing_i = developing_starts[-1]
        near_i = next((j for j in range(developing_i, n)
                       if values[j] >= peak * .90), None)
        # A long base may develop for more than a year. It remains current when
        # the first 90% approach happened within the latest 120 sessions.
        if developing_i < n - 252 and (near_i is None or near_i < n - 120):
            continue
        if current >= peak * .90 and (near_i is None or near_i < n - 120):
            continue
        peak_dt = datetime.strptime(dates[i], "%Y-%m-%d")
        developing_dt = datetime.strptime(dates[developing_i], "%Y-%m-%d")
        months = (developing_dt - peak_dt).days / 30.4375
        if months < 3:
            continue
        breakout_i = next((j for j in range(eligible, n) if values[j] >= peak * .98), None)
        closeness = min(current / peak, peak / current)
        candidates.append((closeness, months, peak, i, trough_i, developing_i, near_i,
                           breakout_i, drawdown))

    weekly = {}
    for d, v in points:
        dt = datetime.strptime(d, "%Y-%m-%d")
        weekly[(dt.isocalendar()[0], dt.isocalendar()[1])] = [d, round(v, 2)]
    chart = list(weekly.values())
    first_dt = datetime.strptime(dates[0], "%Y-%m-%d")
    last_dt = datetime.strptime(dates[-1], "%Y-%m-%d")
    base = {"available": True, "matched": False,
            "as_of": dates[-1].replace("-", "/"),
            "recent_gain_pct": round(recent_gain, 1),
            "recent_period_days": recent_days, "chart": chart,
            "lookback_years": round((last_dt - first_dt).days / 365.25, 1)}
    if not candidates:
        base["stage"] = "none"
        base["reason"] = "未同時找到「回落 20%、整理 3 個月、目前回到前高 80%」"
        return base

    _close, months, peak, peak_i, trough_i, developing_i, near_i, breakout_i, drawdown = \
        max(candidates, key=lambda x: (x[0], x[1]))
    def gain_at(pos):
        gains = []
        for days in (20, 40, 60):
            if pos > days and values[pos - days] > 0:
                gains.append((values[pos] / values[pos - days] - 1) * 100)
        return max(gains) if gains else float("-inf")

    confirmation_i = next((j for j in range(near_i or developing_i, n)
                           if values[j] >= peak * .98 and gain_at(j) > 30), None)
    end_i = confirmation_i if confirmation_i is not None else (near_i or developing_i)
    progress = current / peak
    stage = ("matched" if confirmation_i is not None else
             "near" if progress >= .90 else "developing")
    base.update({
        "matched": confirmation_i is not None,
        "stage": stage,
        "prior_high": round(peak, 2),
        "prior_high_date": dates[peak_i].replace("-", "/"),
        "trough": round(values[trough_i], 2),
        "trough_date": dates[trough_i].replace("-", "/"),
        "max_drawdown_pct": round(drawdown, 1),
        "consolidation_months": max(3, int(round(months))),
        "development_date": dates[developing_i].replace("-", "/"),
        "near_high_date": (dates[near_i].replace("-", "/")
                           if near_i is not None else None),
        "early_warning_date": (dates[near_i].replace("-", "/")
                               if near_i is not None else None),
        "confirmation_date": (dates[confirmation_i].replace("-", "/")
                              if confirmation_i is not None else None),
        "signal_lead_days": ((datetime.strptime(dates[confirmation_i], "%Y-%m-%d") -
                              datetime.strptime(dates[near_i], "%Y-%m-%d")).days
                             if confirmation_i is not None and near_i is not None else None),
        "development_lead_days": ((datetime.strptime(dates[confirmation_i], "%Y-%m-%d") -
                                    datetime.strptime(dates[developing_i], "%Y-%m-%d")).days
                                   if confirmation_i is not None else None),
        "breakout_date": (dates[breakout_i][:7].replace("-", "/")
                          if breakout_i is not None else None),
        "post_breakout_gain_pct": round((current / peak - 1) * 100, 1),
        "pattern_labels": _structure_shape_labels(
            values[peak_i:end_i + 1],
            allow_short=bool(lookback_sessions and int(lookback_sessions) <= 252)),
        "markers": {"peak": dates[peak_i], "trough": dates[trough_i],
                    "development": dates[developing_i],
                    "warning": dates[near_i] if near_i is not None else None,
                    "confirmation": dates[confirmation_i] if confirmation_i is not None else None,
                    "breakout": dates[breakout_i] if breakout_i is not None else None},
        **_structure_progress_metrics(values, peak_i, trough_i),
    })
    cycles = _structure_cycle_history(dates, values, base)
    base["structure_cycles"] = cycles
    base["match_count"] = sum(cycle.get("status") == "matched" for cycle in cycles)
    base["repeat_match_count"] = max(0, base["match_count"] - 1)
    base["active_cycle_status"] = cycles[-1]["status"] if cycles else stage
    if stage == "developing":
        base["reason"] = "已回到前高 80%～90% 的結構發展區，尚未進入 90% 接近完成區"
    elif confirmation_i is None:
        base["reason"] = "已進入前高 90% 的提早觀察區，尚未同時達成前高 98% 與 30% 動能確認"
    return base


def replay_breakout_structure(rows, lookback_sessions=None,
                              target_prior_high_date=None, start_date=None):
    """Point-in-time replay: each run only receives data available that day."""
    clean = {}
    for row in rows or []:
        try:
            day, value = str(row[0])[:10], float(row[1])
            datetime.strptime(day, "%Y-%m-%d")
            if value > 0:
                clean[day] = value
        except (TypeError, ValueError, IndexError):
            continue
    points = sorted(clean.items())
    target = str(target_prior_high_date or "").replace("-", "/")
    start_at = datetime.strptime(start_date, "%Y-%m-%d") if start_date else None
    minimum = 110 if lookback_sessions and int(lookback_sessions) <= 126 else 252
    milestones, timeline = {}, []
    for end in range(minimum - 1, len(points)):
        result = analyze_breakout_structure(points[:end + 1], lookback_sessions)
        stage = breakout_structure_status(result)
        day = datetime.strptime(points[end][0], "%Y-%m-%d")
        if start_at is not None and day < start_at:
            continue
        same_structure = not target or result.get("prior_high_date") == target
        timeline.append({"date": points[end][0], "stage": stage,
                         "same_structure": same_structure})
        if not same_structure:
            continue
        if stage in ("developing", "near", "matched"):
            milestones.setdefault("developing", points[end][0])
        if stage in ("near", "matched"):
            milestones.setdefault("near", points[end][0])
        if stage == "matched":
            milestones.setdefault("matched", points[end][0])
        if stage == "matched":
            break
    return {"target_prior_high_date": target or None, "start_date": start_date,
            "milestones": milestones, "timeline": timeline,
            "no_future_data": True}


def breakout_structure_status(data):
    data = data or {}
    if not data.get("available"):
        return "unavailable"
    if data.get("matched"):
        return "matched"
    if data.get("stage") in ("near", "developing", "none"):
        return data["stage"]
    if data.get("prior_high") is not None:
        return "near"
    return "none"


def _breakout_structure_seed_paths():
    """持久化每日重建優先；部署內建 seed 作為冷啟動後備。"""
    return (os.path.join(CACHE_DIR, BREAKOUT_STRUCTURE_CACHE),
            BREAKOUT_STRUCTURE_FILE)


def _invalidate_breakout_structure_memo():
    _BREAKOUT_STRUCTURE_MEMO.update(mtime=None, path=None, rows={}, meta={})


def _read_breakout_structure_file(path):
    with open(path, "r", encoding="utf-8") as f:
        payload = json.load(f)
    if int(payload.get("version", 0)) != STRUCTURE_VERSION:
        raise ValueError("unsupported breakout-structure seed")
    rows = {str(k): v for k, v in (payload.get("rows") or {}).items()
            if isinstance(v, dict)}
    if not rows:
        raise ValueError("empty breakout-structure seed")
    meta = {k: payload.get(k) for k in
            ("version", "generated_at", "as_of", "universe", "source",
             "period_sessions", "missing", "stale_codes", "counts")}
    return rows, meta


def _load_breakout_structure_seed():
    """讀取前 300 大結構結果；每日快取優先，部署 seed 作為 fallback。"""
    for path in _breakout_structure_seed_paths():
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        if (_BREAKOUT_STRUCTURE_MEMO.get("path") == path and
                _BREAKOUT_STRUCTURE_MEMO.get("mtime") == mtime):
            return (_BREAKOUT_STRUCTURE_MEMO["rows"],
                    _BREAKOUT_STRUCTURE_MEMO["meta"])
        try:
            rows, meta = _read_breakout_structure_file(path)
        except Exception:
            continue
        _BREAKOUT_STRUCTURE_MEMO.update(
            mtime=mtime, path=path, rows=rows, meta=meta)
        return rows, meta
    return {}, {}


def _structure_session_as_of(histories=None):
    """美股結構資料應對齊的最新交易日；優先使用本輪 300 檔歷史。"""
    dates = []
    for rows in (histories or {}).values():
        if rows:
            dates.append(str(rows[-1][0])[:10])
    if dates:
        return max(dates)
    breadth = _load_cache("breadth.json", None) or {}
    if isinstance(breadth, dict) and breadth:
        return max(str(k)[:10] for k in breadth)
    home = _load_cache("home_screen.json", None) or {}
    return str(home.get("as_of") or "")[:10]


def _breakout_structure_freshness(meta=None, histories=None):
    if meta is None:
        _rows, meta = _load_breakout_structure_seed()
    meta = meta or {}
    actual = str(meta.get("as_of") or "")[:10]
    target = _structure_session_as_of(histories)
    stale_codes = [str(s) for s in (meta.get("stale_codes") or [])]
    missing = [str(s) for s in (meta.get("missing") or [])]
    if not actual:
        status = "missing"
    elif target and actual < target:
        status = "stale"
    elif stale_codes:
        status = "partial"
    else:
        status = "fresh"
    return {
        "status": status, "as_of": actual, "target_as_of": target,
        "missing_count": len(missing), "stale_count": len(stale_codes),
        "missing": missing[:30], "stale_codes": stale_codes[:30],
        "generated_at": meta.get("generated_at"), "source": meta.get("source"),
    }


def _structure_payload_row(rows, rank, meta):
    periods = {}
    for key, sessions in STRUCTURE_PERIODS.items():
        result = analyze_breakout_structure(rows, lookback_sessions=sessions)
        result["status"] = breakout_structure_status(result)
        periods[key] = result
    row = dict(periods.get("5y") or next(iter(periods.values()), {}))
    row.update(
        rank=rank,
        name=meta.get("name") or meta.get("symbol"),
        name_zh=zh_company(meta.get("symbol") or "", meta.get("name") or meta.get("symbol") or ""),
        sector=meta.get("sector") or "—",
        sector_zh=zh_sector(meta.get("sector") or "—"),
        industry=meta.get("industry") or "—",
        periods=periods,
        status=breakout_structure_status(row),
        _input_as_of=str(rows[-1][0])[:10] if rows else "",
        _reused_previous=False,
        _source_note="",
    )
    return row


def _unavailable_structure_row(rank, meta, reason):
    empty = {"available": False, "matched": False, "reason": reason,
             "chart": [], "status": "unavailable"}
    periods = {key: dict(empty) for key in STRUCTURE_PERIODS}
    row = dict(empty)
    row.update(
        rank=rank,
        name=meta.get("name") or meta.get("symbol"),
        name_zh=zh_company(meta.get("symbol") or "", meta.get("name") or meta.get("symbol") or ""),
        sector=meta.get("sector") or "—",
        sector_zh=zh_sector(meta.get("sector") or "—"),
        industry=meta.get("industry") or "—",
        periods=periods,
        _input_as_of="",
        _reused_previous=False,
        _source_note=reason,
    )
    return row


def _write_breakout_structure_cache(payload):
    _save_cache(BREAKOUT_STRUCTURE_CACHE, payload)
    _invalidate_breakout_structure_memo()


def _prefetch_breakout_structure(universe, histories, force=False):
    """使用本輪已抓好的 300 檔 hist 重建結構，不新增任何外部請求。"""
    prev_rows, prev_meta = _load_breakout_structure_seed()
    target = _structure_session_as_of(histories)
    prev_stale = list(prev_meta.get("stale_codes") or [])
    if (not force and target and prev_meta.get("as_of") == target and
            prev_rows and not prev_stale):
        return {"as_of": target, "rebuilt": False,
                "universe": len(prev_rows), "stale_codes": []}

    rows, missing, stale_codes, rebuilt_n = {}, [], [], 0

    def keep_previous(symbol, rank, meta, reason, input_as_of=""):
        if symbol in prev_rows:
            kept = dict(prev_rows[symbol])
            kept.update(
                rank=rank,
                name=meta.get("name") or symbol,
                name_zh=zh_company(symbol, meta.get("name") or symbol),
                sector=meta.get("sector") or "—",
                sector_zh=zh_sector(meta.get("sector") or "—"),
                industry=meta.get("industry") or "—",
                _reused_previous=True,
                _source_note=reason,
                _input_as_of=input_as_of or prev_rows[symbol].get("_input_as_of") or "",
            )
            return kept
        row = _unavailable_structure_row(rank, meta, reason)
        row["_input_as_of"] = input_as_of
        return row

    for rank, meta in enumerate(list(universe)[:300], 1):
        symbol = str(meta.get("symbol") or "").upper()
        hist = list((histories or {}).get(symbol) or [])
        if not hist:
            hist = _load_cache("hist_%s.json" % symbol, None) or []
        input_as_of = str(hist[-1][0])[:10] if hist else ""
        if len(hist) < 60:
            missing.append(symbol)
            rows[symbol] = keep_previous(
                symbol, rank, meta, "五年歷史股價快取不足", input_as_of)
            continue
        if target and input_as_of < target:
            stale_codes.append(symbol)
            rows[symbol] = keep_previous(
                symbol, rank, meta,
                "個股股價只到 %s，最新交易日應到 %s" % (input_as_of, target),
                input_as_of)
            continue
        try:
            rows[symbol] = _structure_payload_row(hist, rank, meta)
            rebuilt_n += 1
        except Exception as exc:
            stale_codes.append(symbol)
            rows[symbol] = keep_previous(
                symbol, rank, meta,
                "結構重算失敗：%s" % type(exc).__name__, input_as_of)

    total = min(300, len(universe))
    if rebuilt_n < max(1, int(total * .2)):
        return {
            "as_of": prev_meta.get("as_of"), "rebuilt": False,
            "universe": len(prev_rows), "missing": sorted(set(missing)),
            "stale_codes": sorted(set(stale_codes)),
            "reason": "hist cache too thin to rebuild",
        }

    counts = {"matched": 0, "near": 0, "developing": 0,
              "none": 0, "unavailable": 0}
    for source in rows.values():
        state = breakout_structure_status(
            breakout_structure_period_result(source, "5y"))
        counts[state] = counts.get(state, 0) + 1

    payload = {
        "version": STRUCTURE_VERSION,
        "generated_at": _utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of": target,
        "universe": len(rows),
        "source": "daily Nasdaq history cache; no extra network requests",
        "period_sessions": dict(STRUCTURE_PERIODS),
        "missing": sorted(set(missing)),
        "stale_codes": sorted(set(stale_codes)),
        "counts": counts,
        "rows": rows,
    }
    _write_breakout_structure_cache(payload)
    return {
        "as_of": target, "rebuilt": True, "universe": len(rows),
        "missing": payload["missing"], "stale_codes": payload["stale_codes"],
        "counts": counts,
    }


def breakout_structure_period_result(row, period):
    value = ((row or {}).get("periods") or {}).get(period)
    if isinstance(value, dict):
        return value
    return row if period == "5y" else {}


def _structure_filter_pass(data, mode):
    state = breakout_structure_status(data)
    if mode == "qualified":
        return state in ("matched", "near")
    if mode == "all_stages":
        return state in ("matched", "near", "developing")
    return state == mode


def _pattern_filter_pass(data, mode):
    labels = set((data or {}).get("pattern_labels") or [])
    if mode == "u":
        return "U 型底" in labels
    if mode == "cup":
        return "杯柄" in labels
    return bool(labels.intersection(("U 型底", "杯柄")))


def _breakout_structure_sectors(seeded=None):
    """回測種子裡出現過的 Nasdaq Sector；用英文名當穩定 id。"""
    if seeded is None:
        seeded, _meta = _load_breakout_structure_seed()
    seen = {}
    for row in (seeded or {}).values():
        key = str(row.get("sector") or "").strip()
        if not key or key in seen:
            continue
        seen[key] = str(row.get("sector_zh") or key).strip() or key
    return [{"id": key, "name": key, "name_zh": seen[key]}
            for key in sorted(seen.keys(), key=lambda k: (seen[k], k))]


def get_breakout_structure_screen(period="5y", status="all_stages", pattern="u_or_cup",
                                  sector="all"):
    period = period if period in STRUCTURE_PERIODS else "5y"
    status = status if status in ("matched", "near", "developing", "qualified",
                                  "all_stages") else "all_stages"
    pattern = pattern if pattern in ("u", "cup", "u_or_cup") else "u_or_cup"
    sector = str(sector or "all").strip() or "all"
    seeded, meta = _load_breakout_structure_seed()
    sectors = _breakout_structure_sectors(seeded)
    allowed = {item["id"] for item in sectors}
    if sector != "all" and sector not in allowed:
        sector = "all"
    results, counts = [], {"matched": 0, "near": 0, "developing": 0,
                           "none": 0, "unavailable": 0}
    sector_counts = {}
    for symbol, source in seeded.items():
        value = breakout_structure_period_result(source, period)
        state = breakout_structure_status(value)
        counts[state] = counts.get(state, 0) + 1
        if not _structure_filter_pass(value, status) or not _pattern_filter_pass(value, pattern):
            continue
        key = str(source.get("sector") or "").strip() or "-"
        sector_counts[key] = sector_counts.get(key, 0) + 1
        if sector != "all" and key != sector:
            continue
        results.append({"rank": source.get("rank"), "symbol": symbol,
                        "name": source.get("name") or symbol,
                        "name_zh": source.get("name_zh") or source.get("name") or symbol,
                        "sector": source.get("sector") or "-",
                        "sector_zh": source.get("sector_zh") or source.get("sector") or "-",
                        "structure_status": state, "structure": value})
    results.sort(key=lambda r: ({"matched": 0, "near": 1, "developing": 2}.get(
                                    r["structure_status"], 3),
                                r.get("rank") or 9999, r["symbol"]))
    for item in sectors:
        item["n"] = sector_counts.get(item["id"], 0)
    sectors = sorted(sectors, key=lambda item: (-item.get("n") or 0, item.get("name_zh") or item.get("id") or ""))
    return {"as_of": meta.get("as_of"), "universe": meta.get("universe") or len(seeded),
            "period": period, "status_filter": status, "pattern_filter": pattern,
            "sector_filter": sector, "sectors": sectors,
            "status_counts": counts, "results": results,
            "freshness": _breakout_structure_freshness(meta)}


def get_breakout_structures(symbols, histories=None, status_cb=None):
    """只分析勾選後的結果股票；使用既有五年 hist 快取，不增加外部請求。"""
    histories, out = histories or {}, {}
    seeded, _meta = _load_breakout_structure_seed()
    total = len(symbols)
    for i, symbol in enumerate(symbols, 1):
        if status_cb:
            status_cb(i, total)
        if symbol in seeded:
            out[symbol] = seeded[symbol]
            continue
        rows = histories.get(symbol)
        if rows is None:
            rows = _load_cache("hist_%s.json" % symbol.upper(), None) or []
        out[symbol] = analyze_breakout_structure(rows)
    return out


# ---------------------------------------------------------------- 觀察清單篩選

def screen_watchlist(universe_n=150, ma=50, direction="above", days=1,
                     match="any", align="none", eps_halves=False,
                     valuation=False, structure_history=False, status_cb=None):
    """觀察清單策略。

    universe_n  股票範圍：市值前 N 大（150 / 300）
    ma          均線週期：10 / 20 / 50 / 200
    direction   "above" 站上 ／ "below" 跌破
    days        檢查最近 1 天或 3 天
    match       days=3 時，"any" 部分符合（任一日）／"all" 完全符合（每日）
    align       均線排列條件；"none" 表示不限
    回傳 {"rows": [...], "as_of": 最新資料日期}
    """
    uni = get_universe(universe_n)
    symbols = [u["symbol"] for u in uni]
    if status_cb:
        status_cb(0, len(symbols))
    hist = load_histories(symbols, status_cb=status_cb)
    if status_cb:
        status_cb(len(symbols), len(symbols))
    fund = load_fundamentals(list(hist.keys()), status_cb=status_cb)

    meta = {u["symbol"]: u for u in uni}
    rank = {s: i + 1 for i, s in enumerate(symbols)}   # 市值排名，O(1) 查找
    rows, as_of = [], ""

    for sym, h in hist.items():
        dates = [d for d, _ in h]
        closes = [c for _, c in h]
        if len(closes) < max(MA_SET):
            continue

        ma_line = _ma_series(closes, ma, days)
        if len(ma_line) < days:
            continue
        px = closes[-days:]

        hits = [(p > m) if direction == "above" else (p < m)
                for p, m in zip(px, ma_line)]
        ok = all(hits) if (days > 1 and match == "all") else any(hits)
        if not ok:
            continue

        mas = {p: _sma(closes, p) for p in MA_SET}
        lab = align_label(mas)
        if align != "none" and lab != align:
            continue
        nh = new_high_label(closes)

        # 最後一個符合條件的日期，以及「幾天中符合幾天」
        # （選「部分符合」時，只顯示一個日期看不出符合了幾天）
        hit_idx = max(i for i, v in enumerate(hits) if v)
        hit_date = dates[-days:][hit_idx]
        hit_days = sum(1 for v in hits if v)
        as_of = max(as_of, dates[-1])

        m = meta.get(sym, {})
        last = closes[-1]
        en_name, en_sector = m.get("name", sym), m.get("sector", "—")
        rows.append({
            "rank": rank.get(sym, 9999),
            "symbol": sym,
            # 中英兩份都給，前端依語言挑 —— 日後加語言切換不必改後端
            "name": en_name,
            "name_zh": zh_company(sym, en_name),
            "sector": en_sector,
            "sector_zh": zh_sector(en_sector),
            "price": round(last, 2),
            "ret20": round((last / closes[-21] - 1) * 100, 2),
            "ret60": round((last / closes[-61] - 1) * 100, 2),
            "ma": round(ma_line[-1], 2),
            "gap": round((last / ma_line[-1] - 1) * 100, 2),
            "align": lab,
            "hit_date": hit_date,
            "new_high": nh,
            "hit_days": hit_days,
            "days": days,
            "mktcap": m.get("mktcap"),
            "eps_yoy": (fund.get(sym) or {}).get("eps_yoy"),
            "eps_halves": (fund.get(sym) or {}).get("eps_halves", []),
            "rev_yoy": (fund.get(sym) or {}).get("rev_yoy"),
            "period": (fund.get(sym) or {}).get("period"),
        })

    if valuation and rows:
        values = load_valuations([r["symbol"] for r in rows], status_cb=status_cb)
        for r in rows:
            value = values.get(r["symbol"], {})
            r["per"] = value.get("per")
            r["yield"] = value.get("yield")

    rows.sort(key=lambda r: r["rank"])
    if structure_history:
        structures = get_breakout_structures(
            [r["symbol"] for r in rows], histories=hist, status_cb=status_cb)
        for row in rows:
            row["structure"] = structures.get(row["symbol"], {})
    rows, qmeta = attach_quotes(rows)      # 只抓結果那幾檔，不是全部 300 檔
    return {"rows": rows, "as_of": as_of, "quote": qmeta,
            "ma_name": MA_NAMES.get(ma, str(ma)),
            "ma_name_zh": MA_NAMES_ZH.get(ma, str(ma))}


def screen_pullback(universe_n=150, ma=50, band=3.0, align="strict_bull",
                    eps_halves=False, valuation=False, structure_history=False,
                    status_cb=None):
    """飆股拉回找買點。

    找出**最近一日收盤價回到指定均線 ±band%** 範圍內的股票。
    用意不是預測底部，是給一個相對可控的進場位置：不追在最高點，
    而且停損點明確（跌破那條均線）。

    universe_n  市值前 N 大
    ma          回測均線（10 / 20 / 50 / 150）
    band        容忍區間，預設 ±3%
    align       均線排列條件；"none" 表示不限
    """
    uni = get_universe(universe_n)
    symbols = [u["symbol"] for u in uni]
    if status_cb:
        status_cb(0, len(symbols))
    hist = load_histories(symbols, status_cb=status_cb)
    if status_cb:
        status_cb(len(symbols), len(symbols))
    fund = load_fundamentals(list(hist.keys()), status_cb=status_cb)

    meta = {u["symbol"]: u for u in uni}
    rank = {s: i + 1 for i, s in enumerate(symbols)}
    rows, as_of = [], ""

    for sym, h in hist.items():
        closes = [c for _, c in h]
        if len(closes) < max(MA_SET):
            continue
        m = _sma(closes, ma)
        if not m:
            continue
        last = closes[-1]
        gap = (last / m - 1) * 100
        if abs(gap) > band:                 # 不在 ±band% 內就跳過
            continue

        mas = {p: _sma(closes, p) for p in MA_SET}
        lab = align_label(mas)
        if align != "none" and lab != align:
            continue
        nh = new_high_label(closes)

        as_of = max(as_of, h[-1][0])
        u = meta.get(sym, {})
        en_name, en_sector = u.get("name", sym), u.get("sector", "—")
        rows.append({
            "rank": rank.get(sym, 9999),
            "symbol": sym,
            "name": en_name,
            "name_zh": zh_company(sym, en_name),
            "sector": en_sector,
            "sector_zh": zh_sector(en_sector),
            "price": round(last, 2),
            "ret20": round((last / closes[-21] - 1) * 100, 2),
            "ret60": round((last / closes[-61] - 1) * 100, 2),
            "ma": round(m, 2),
            "gap": round(gap, 2),
            "align": lab,
            "hit_date": h[-1][0],
            "new_high": nh,
            "hit_days": 1,
            "days": 1,
            "mktcap": u.get("mktcap"),
            "eps_yoy": (fund.get(sym) or {}).get("eps_yoy"),
            "eps_halves": (fund.get(sym) or {}).get("eps_halves", []),
            "rev_yoy": (fund.get(sym) or {}).get("rev_yoy"),
            "period": (fund.get(sym) or {}).get("period"),
        })

    if valuation and rows:
        values = load_valuations([r["symbol"] for r in rows], status_cb=status_cb)
        for r in rows:
            value = values.get(r["symbol"], {})
            r["per"] = value.get("per")
            r["yield"] = value.get("yield")

    # 越貼近均線的排越前面（乖離絕對值小 → 拉回得剛剛好）
    rows.sort(key=lambda r: abs(r["gap"]))
    if structure_history:
        structures = get_breakout_structures(
            [r["symbol"] for r in rows], histories=hist, status_cb=status_cb)
        for row in rows:
            row["structure"] = structures.get(row["symbol"], {})
    rows, qmeta = attach_quotes(rows)      # 只抓結果那幾檔，不是全部 300 檔
    return {"rows": rows, "as_of": as_of, "band": band, "quote": qmeta,
            "ma_name": MA_NAMES.get(ma, str(ma)),
            "ma_name_zh": MA_NAMES_ZH.get(ma, str(ma))}


def _std(values):
    """樣本標準差；整理觀察只需要比例，避免為此增加 pandas/numpy 依賴。"""
    if len(values) < 2:
        return 0.0
    avg = sum(values) / len(values)
    return math.sqrt(sum((x - avg) ** 2 for x in values) / (len(values) - 1))


LEV_SYMBOL = "QLD"
LEV_NAME = "ProShares Ultra QQQ"

SEMICONDUCTOR_2X_SIGNAL_CACHE = "semiconductor_2x_signal_v2.json"
SEMICONDUCTOR_2X_BAND_PCT = 3.0
SEMICONDUCTOR_2X_SEED_FILE = os.path.join(BASE_DIR, "semiconductor_2x_signal_seed.json")
_SEMICONDUCTOR_2X_REFRESH_LOCK = threading.Lock()
_SEMICONDUCTOR_2X_REFRESH_STATE = {"retry_after": 0.0}
SEMICONDUCTOR_2X_VEHICLE = {
    "symbol": "USD",
    "name": "ProShares Ultra Semiconductors",
    "daily_leverage": "2x",
    "tracked_index": "Dow Jones U.S. Semiconductors Index",
}


def _semiconductor_2x_snapshot(sox_rows, usrec_rows, sahm_rows,
                               band_pct=SEMICONDUCTOR_2X_BAND_PCT):
    """Apply the owner's SOX-100MA rule without adding extra trend gates."""
    sox = [(str(d)[:10], float(v)) for d, v in (sox_rows or [])
           if d and v is not None]
    if len(sox) < 100:
        raise ValueError("SOX 至少需要 100 個交易日資料")
    close = sox[-1][1]
    ma100 = sum(v for _d, v in sox[-100:]) / 100.0
    gap_pct = (close / ma100 - 1.0) * 100.0
    near_100ma = abs(gap_pct) <= float(band_pct)

    def latest(rows):
        clean = [(str(d)[:10], float(v)) for d, v in (rows or [])
                 if d and v is not None]
        return clean[-1] if clean else (None, None)

    usrec_date, usrec_value = latest(usrec_rows)
    sahm_date, sahm_value = latest(sahm_rows)
    if not usrec_date or not sahm_date or not all(
            math.isfinite(v) for v in (usrec_value, sahm_value)):
        raise ValueError("景氣衰退濾網資料不完整")
    nber_recession = bool(usrec_value is not None and usrec_value >= 0.5)
    sahm_triggered = bool(sahm_value is not None and sahm_value >= 0.50)
    recession_block = nber_recession or sahm_triggered

    if recession_block:
        status = "recession_block"
        label = "景氣衰退濾網觸發：暫停正二買入"
    elif near_100ma:
        status = "buy_window"
        label = "SOX 回到 100MA 買入觀察區"
    else:
        status = "wait_price"
        label = "等待 SOX 回到 100MA"

    history = []
    values = [v for _d, v in sox]
    for i in range(max(99, len(sox) - 180), len(sox)):
        history.append({
            "date": sox[i][0],
            "close": round(values[i], 2),
            "ma100": round(sum(values[i - 99:i + 1]) / 100.0, 2),
        })

    return {
        "as_of": sox[-1][0],
        "sox": {
            "close": round(close, 2),
            "ma100": round(ma100, 2),
            "gap_pct": round(gap_pct, 2),
            "band_pct": float(band_pct),
            "lower": round(ma100 * (1 - float(band_pct) / 100.0), 2),
            "upper": round(ma100 * (1 + float(band_pct) / 100.0), 2),
            "near_100ma": near_100ma,
        },
        "recession": {
            "blocked": recession_block,
            "nber": {"series": "USREC", "date": usrec_date, "value": usrec_value,
                     "triggered": nber_recession},
            "sahm": {"series": "SAHMREALTIME", "date": sahm_date, "value": sahm_value,
                     "threshold": 0.50, "triggered": sahm_triggered},
        },
        "strategy": {
            "status": status,
            "label_zh": label,
            "rule": "SOX 距 100MA ±3% 且景氣衰退濾網未觸發",
        },
        "vehicle": dict(SEMICONDUCTOR_2X_VEHICLE),
        "history": history,
        "sources": {
            "sox": "FRED / NASDAQSOX",
            "recession": "FRED / USREC (NBER recession indicator)",
            "sahm": "FRED / SAHMREALTIME",
        },
    }


def _semiconductor_2x_etf_history():
    """Actual split-adjusted USD closing prices; never synthesize a 2x return."""
    start = (_utcnow() - timedelta(days=950)).strftime("%Y-%m-%d")
    end = _utcnow().strftime("%Y-%m-%d")
    try:
        response = requests.get(
            "https://api.nasdaq.com/api/quote/USD/historical",
            params={"assetclass": "etf", "fromdate": start, "todate": end, "limit": 9999},
            headers=HEADERS, timeout=(5, 15))
        response.raise_for_status()
        raw = ((response.json().get("data") or {}).get("tradesTable") or {}).get("rows") or []
        rows = []
        for item in raw:
            try:
                value = float(str(item["close"]).replace("$", "").replace(",", ""))
                day = datetime.strptime(item["date"], "%m/%d/%Y").strftime("%Y-%m-%d")
                if math.isfinite(value) and value > 0:
                    rows.append((day, value))
            except (KeyError, TypeError, ValueError):
                continue
        if len(rows) < 500:
            raise ValueError("USD history is incomplete")
        return {"rows": sorted(rows), "source": "Nasdaq / USD"}
    except Exception:
        # Yahoo's close is split-adjusted; adjclose would also include distributions.
        response = requests.get(
            "https://query1.finance.yahoo.com/v8/finance/chart/USD",
            params={"range": "5y", "interval": "1d"},
            headers={"User-Agent": "Mozilla/5.0"}, timeout=(5, 15))
        response.raise_for_status()
        result = response.json()["chart"]["result"][0]
        values = result["indicators"]["quote"][0]["close"]
        rows = [(datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d"), float(v))
                for t, v in zip(result["timestamp"], values)
                if v is not None and math.isfinite(float(v)) and float(v) > 0]
        if len(rows) < 500:
            raise ValueError("USD history is incomplete")
        return {"rows": sorted(rows), "source": "Yahoo Finance / USD"}


def _semiconductor_2x_monthly(sox_rows, etf_rows, months=24, etf_source="Nasdaq / USD"):
    """24 completed calendar months plus MTD, using common-date month-end closes."""
    def clean(rows):
        out = {}
        for day, value in rows:
            try:
                datetime.strptime(str(day), "%Y-%m-%d")
                value = float(value)
                if math.isfinite(value) and value > 0:
                    out[str(day)] = value
            except (TypeError, ValueError):
                continue
        return out

    idx, etf = clean(sox_rows), clean(etf_rows)
    dates = sorted(set(idx) & set(etf))
    if not dates:
        raise ValueError("SOX and USD have no shared trading dates")
    last = dates[-1]
    ends = {}
    for day in dates:
        ends[day[:7]] = (day, idx[day], etf[day])

    def expected_end(month):
        year, number = map(int, month.split("-"))
        following = datetime(year + (number == 12), number % 12 + 1, 1)
        day = (following - timedelta(days=1)).date()
        holidays = _market_holidays("us", [year])
        while day.weekday() >= 5 or day in holidays:
            day -= timedelta(days=1)
        return day.isoformat()

    ordered, rows = sorted(ends), []
    for previous, current in zip(ordered, ordered[1:]):
        py, pm = map(int, previous.split("-"))
        cy, cm = map(int, current.split("-"))
        if cy * 12 + cm != py * 12 + pm + 1:
            continue  # A missing month must not become a multi-month "monthly" return.
        baseline, close = ends[previous], ends[current]
        if baseline[0] != expected_end(previous):
            continue
        ir, er = close[1] / baseline[1] - 1, close[2] / baseline[2] - 1
        rows.append({"m": current, "idx": round(ir * 100, 2), "etf": round(er * 100, 2),
                     "ratio": round(er / ir, 2) if abs(ir) > 0.002 + 1e-12 else None,
                     "partial": close[0] < expected_end(current),
                     "from_date": baseline[0], "to_date": close[0], "_ir": ir, "_er": er})
    full = [r for r in rows if not r["partial"]][-months:]
    if len(full) < months:
        raise ValueError("SOX / USD require %s complete monthly returns" % months)
    month_numbers = [int(r["m"][:4]) * 12 + int(r["m"][5:]) for r in full]
    if any(b - a != 1 for a, b in zip(month_numbers, month_numbers[1:])):
        raise ValueError("SOX / USD monthly history has missing calendar months")
    rows = [r for r in rows if r["m"] >= full[0]["m"]]

    def cum(rs, key):
        result = 1.0
        for row in rs:
            result *= 1 + row[key]
        return result - 1

    def public(row):
        return {k: v for k, v in row.items() if not k.startswith("_")}

    years = []
    for year in sorted({r["m"][:4] for r in rows}, reverse=True):
        group = [r for r in rows if r["m"].startswith(year)]
        complete = [r for r in group if not r["partial"]]
        ir, er = (cum(complete, k) if complete else None for k in ("_ir", "_er"))
        years.append({"y": int(year), "n": len(complete), "partial": len(complete) < 12,
                      "idx": round(ir * 100, 2) if ir is not None else None,
                      "etf": round(er * 100, 2) if er is not None else None,
                      "ratio": round(er / ir, 2) if ir is not None and abs(ir) > 0.002 + 1e-12 else None,
                      "months": [public(r) for r in reversed(group)]})
    ir, er = (cum(full, k) for k in ("_ir", "_er"))
    return {"rows": [public(r) for r in rows], "years": years, "months": len(full),
            "data_date": last, "from_date": full[0]["from_date"],
            "cum_idx": round(ir * 100, 2), "cum_etf": round(er * 100, 2),
            "cum_ratio": round(er / ir, 2) if abs(ir) > 0.002 + 1e-12 else None,
            "idx_symbol": "SOX", "etf_symbol": "USD",
            "sources": {"idx": "FRED / NASDAQSOX", "etf": etf_source},
            "return_basis": "split-adjusted price return, excluding dividends"}


def _semiconductor_2x_monthly_fallback():
    candidates = [(_load_cache(SEMICONDUCTOR_2X_SIGNAL_CACHE, None) or {}).get("monthly"),
                  (_load_semiconductor_2x_seed() or {}).get("monthly")]
    candidates = [d for d in candidates if isinstance(d, dict) and d.get("months") == 24]
    if not candidates:
        return None
    view = dict(max(candidates, key=lambda d: d.get("data_date", "")))
    view["stale"] = True
    return view


def _semiconductor_2x_usable(data):
    if not isinstance(data, dict):
        return False
    sox = data.get("sox") or {}
    recession = data.get("recession") or {}
    try:
        return bool(
            data.get("as_of") and isinstance(data.get("history"), list)
            and len(data["history"]) >= 1
            and all(math.isfinite(float(sox[k])) and float(sox[k]) > 0
                    for k in ("close", "ma100"))
            and all(recession.get(k, {}).get("date")
                    and recession[k].get("value") is not None
                    and math.isfinite(float(recession[k]["value"]))
                    for k in ("nber", "sahm"))
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def _load_semiconductor_2x_seed():
    try:
        with open(SEMICONDUCTOR_2X_SEED_FILE, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if _semiconductor_2x_usable(data) else None
    except (OSError, ValueError):
        return None


def _refresh_semiconductor_2x_signal():
    """Only replace the last successful snapshot after all three series succeed."""
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            etf_future = pool.submit(_semiconductor_2x_etf_history)
            futures = [
                pool.submit(lambda: _fred_series_raw("NASDAQSOX", years=3)),
                pool.submit(lambda: _fred_series_raw("USREC", years=2)),
                pool.submit(lambda: _fred_series_raw("SAHMREALTIME", years=2)),
            ]
            series = [f.result() for f in futures]
            payload = _semiconductor_2x_snapshot(*series)
            try:
                etf = etf_future.result()
                payload["monthly"] = _semiconductor_2x_monthly(
                    series[0], etf["rows"], etf_source=etf["source"])
            except Exception as exc:
                payload["monthly"] = _semiconductor_2x_monthly_fallback()
                app.logger.warning("Semiconductor monthly refresh failed: %s", type(exc).__name__)
        if not _semiconductor_2x_usable(payload):
            raise ValueError("incomplete semiconductor strategy data")
        payload["fetched_at"] = _utcnow().strftime("%Y-%m-%d %H:%M UTC")
        payload["data_source"] = "live"
        _save_cache(SEMICONDUCTOR_2X_SIGNAL_CACHE, payload)
    except Exception as exc:
        _SEMICONDUCTOR_2X_REFRESH_STATE["retry_after"] = time.monotonic() + 300
        app.logger.warning("Semiconductor strategy refresh failed: %s", type(exc).__name__)
    finally:
        _SEMICONDUCTOR_2X_REFRESH_LOCK.release()


def _kick_semiconductor_2x_refresh():
    if not _SEMICONDUCTOR_2X_REFRESH_LOCK.acquire(blocking=False):
        return
    if time.monotonic() < _SEMICONDUCTOR_2X_REFRESH_STATE["retry_after"]:
        _SEMICONDUCTOR_2X_REFRESH_LOCK.release()
        return
    try:
        threading.Thread(target=_refresh_semiconductor_2x_signal, daemon=True).start()
    except Exception:
        _SEMICONDUCTOR_2X_REFRESH_LOCK.release()
        raise


def get_semiconductor_2x_signal(max_age_hours=3):
    """Serve a complete snapshot immediately; refresh FRED outside the HTTP request."""
    cached = _load_cache(SEMICONDUCTOR_2X_SIGNAL_CACHE, max_age_hours)
    if _semiconductor_2x_usable(cached):
        return cached
    candidates = [d for d in (
        _load_cache(SEMICONDUCTOR_2X_SIGNAL_CACHE, None),
        _load_semiconductor_2x_seed(),
    ) if _semiconductor_2x_usable(d)]
    _kick_semiconductor_2x_refresh()
    if not candidates:
        raise RuntimeError("策略資料正在背景更新，請稍後重新整理")
    view = dict(max(candidates, key=lambda d: d["as_of"]))
    view["stale"] = True
    view["refreshing"] = _SEMICONDUCTOR_2X_REFRESH_LOCK.locked()
    return view


def get_leverage_monthly(months=24):
    """QLD（2 倍納斯達克100）與納斯達克綜合指數的逐月報酬。

    ⚠️⚠️ **這個檔案沒有 pandas，也不要為了這個功能加。**
    美股版刻意只裝 flask / requests / gunicorn（＋推播用的兩個），
    見 PROJECT_CONTEXT 5.2。第一版我用 pandas 寫，線上直接
    `name 'pd' is not defined` —— 純 Python 做逐月彙總並不難，寫在下面。

    ⚠️⚠️ **選 QLD 不是 SSO**：全站大盤基準是納斯達克綜合指數，不是標普。
    （SSO 是 2 倍標普 500、TQQQ 是 3 倍，都不對應本站。）

    ⚠️ **QLD 追蹤納斯達克100，不是綜合指數** —— 前者非金融前 100 大、
    後者三千多檔。所以「實際倍數」本來就不會乾淨，這不是資料錯誤。
    📌 台股的 00631L 對加權指數也是同一個問題。

    ⚠️⚠️ **2026-08-14 更正**：原本這裡寫「拆股／配息都處理過」，**配息那半是錯的**。
    實測結果：
      ・**拆股 → 已還原**：NVDA 2024-06-03 回傳 115.0，當時實際成交約 1150（10:1 拆股）。
      ・**配息 → 未還原**：AAPL 2023-06-27 回傳 188.06，就是當天實際收盤價。
    對本函式（QLD 逐月績效）影響很小 —— 槓桿 ETF 配息低、期間也只有兩年。
    📌 但**任何長期累計報酬的功能都必須自己處理配息**，否則會系統性偏袒
    低配息的成長股、低估高股息股。見 `長期成長股列表`。
    """
    cached = _load_cache("leverage_monthly_v2.json", 12)   # ⚠️ v2: 新增 years 年度分組
    if cached is not None:
        return cached

    end = _utcnow()
    start = end - timedelta(days=int(365 * (months / 12.0) + 150))
    url = ("https://api.nasdaq.com/api/quote/%s/historical"
           "?assetclass=etf&fromdate=%s&todate=%s&limit=9999"
           % (LEV_SYMBOL, start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")))
    etf_daily = {}
    try:
        r = _get(url)
        rows = ((r.json().get("data") or {}).get("tradesTable", {}) or {}).get("rows", [])
        for row in rows:
            try:
                d = datetime.strptime(row["date"], "%m/%d/%Y").strftime("%Y-%m-%d")
                v = _num(row["close"])
                if v:
                    etf_daily[d] = v
            except Exception:
                continue
    except Exception:
        return {}
    idx_daily = {k: float(v) for k, v in (get_nasdaq_index() or {}).items() if v}
    if not etf_daily or not idx_daily:
        return {}

    def month_end_closes(daily):
        """每月最後一個交易日的收盤 → {"YYYY-MM": close}。純 Python，不用 pandas。"""
        out = {}
        for d in sorted(daily):
            out[d[:7]] = daily[d]        # 後面的日期會覆蓋前面的 → 留下該月最後一筆
        return out

    last = min(max(etf_daily), max(idx_daily))          # 兩邊都有資料的最後一天
    me = month_end_closes({k: v for k, v in etf_daily.items() if k <= last})
    mi = month_end_closes({k: v for k, v in idx_daily.items() if k <= last})
    ms = sorted(set(me) & set(mi))[-(months + 1):]
    if len(ms) < 2:
        return {}

    rows_out = []
    for i in range(1, len(ms)):
        pm, cm = ms[i - 1], ms[i]
        er = me[cm] / me[pm] - 1
        ir = mi[cm] / mi[pm] - 1
        rows_out.append({"m": cm, "etf": round(er * 100, 2), "idx": round(ir * 100, 2),
                         "ratio": (round(er / ir, 2) if abs(ir) > 0.002 else None),
                         "_er": er, "_ir": ir,
                         # ⚠️ 最後一個月幾乎一定沒過完 —— 半個月跟整月放同一欄最容易被誤讀
                         "partial": (cm == last[:7])})
    full = [r for r in rows_out if not r["partial"]]
    if not full:
        return {}

    def cum(rs, key):
        v = 1.0
        for r in rs:
            v *= 1 + r[key]
        return v - 1

    def stdev(vals):
        if len(vals) < 2:
            return 0.0
        m = sum(vals) / len(vals)
        return (sum((x - m) ** 2 for x in vals) / (len(vals) - 1)) ** 0.5

    # ---- 按年度分組：每年一個彙總，月份收在底下 ----
    # ⚠️ 年度彙總只用**完整月份**算。把未完月混進年度報酬，
    #    會讓「今年到目前為止」看起來像一個完整年度，是最容易誤讀的呈現。
    years = []
    for y in sorted({r["m"][:4] for r in rows_out}, reverse=True):
        gm = [r for r in rows_out if r["m"].startswith(y)]
        gf = [r for r in gm if not r["partial"]]
        ye = cum(gf, "_er") if gf else None
        yi = cum(gf, "_ir") if gf else None
        years.append({
            "y": int(y), "months": [{k: v for k, v in r.items() if not k.startswith("_")}
                                    for r in gm],
            "etf": round(ye * 100, 2) if ye is not None else None,
            "idx": round(yi * 100, 2) if yi is not None else None,
            "ratio": (round(ye / yi, 2) if (ye is not None and yi and abs(yi) > 0.002) else None),
            "n": len(gf),
            "partial": len(gf) < 12,      # 不足 12 個完整月 → 不要跟完整年度直接比
        })

    ce, ci = cum(full, "_er"), cum(full, "_ir")
    ve = stdev([r["_er"] for r in full])
    vi = stdev([r["_ir"] for r in full])
    out = {"rows": [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows_out],
           "years": years, "code": LEV_SYMBOL, "name": LEV_NAME, "data_date": last,
           "cum_etf": round(ce * 100, 1), "cum_idx": round(ci * 100, 1),
           "cum_ratio": round(ce / ci, 2) if ci else None,
           "up": sum(1 for r in full if r["_er"] > 0),
           "down": sum(1 for r in full if r["_er"] <= 0),
           "best": round(max(r["_er"] for r in full) * 100, 2),
           "worst": round(min(r["_er"] for r in full) * 100, 2),
           "vol_etf": round(ve * 100, 2), "vol_idx": round(vi * 100, 2),
           "months": len(full)}
    _save_cache("leverage_monthly_v2.json", out)
    return out



# ⚠️⚠️ 2026-08-14 事故：這兩個常數原本緊鄰 `screen_consolidation`，
#      刪除強勢股整理功能時被一起刪掉，但 5 處使用點還在 →
#      每次按 RS 篩選都 NameError → 500 HTML → 前端只顯示
#      「SyntaxError: Unexpected token '<'」，完全看不出真正原因。
#      📌 教訓：刪功能後要 grep 被刪區塊裡的**每個大寫常數**，確認沒有別處在用。
RS_PERIODS = (20, 60, 120, 250)
RS_CACHE_FILE = "rs_scores_v1.json"


def _percentile_scores(values):
    """把 {symbol: return} 換成 1～99 的市場百分位；同報酬者使用平均名次。"""
    ordered = sorted(values.items(), key=lambda x: x[1])
    n, out, i = len(ordered), {}, 0
    if n == 1:
        return {ordered[0][0]: 99}
    while i < n:
        j = i + 1
        while j < n and ordered[j][1] == ordered[i][1]:
            j += 1
        avg_rank = ((i + 1) + j) / 2.0
        score = int(round(1 + (avg_rank - 1) / (n - 1) * 98))
        for k in range(i, j):
            out[ordered[k][0]] = max(1, min(99, score))
        i = j
    return out


def _nasdaq_period_return(as_of, period):
    """納斯達克綜合指數截至 as_of（含）的 period 日報酬 %；資料不足回 None。"""
    try:
        idx = _load_cache("nasdaq_index.json", None) or {}
        dates = sorted(d for d in idx if str(d)[:10] <= str(as_of)[:10] and idx[d])
        if len(dates) < period + 1:
            return None
        base, last = float(idx[dates[-period - 1]]), float(idx[dates[-1]])
        return (last / base - 1) * 100 if base > 0 else None
    except Exception:
        return None


def build_rs_cache(universe=None, histories=None):
    """用已預抓的 hist 快取計算四種 RS，頁面查詢時不重跑 250 日。"""
    universe = universe or get_universe(300)
    if histories is None:
        histories = {}
        for u in universe:
            sym = u["symbol"]
            h = _load_cache("hist_%s.json" % sym, None) or []
            if h:
                histories[sym] = h
    latest = [h[-1][0] for h in histories.values() if h]
    if not latest:
        raise RuntimeError("尚無股價快取可建立 RS")
    as_of = max(set(latest), key=latest.count)
    periods = {}
    for period in RS_PERIODS:
        returns, detail = {}, {}
        for sym, h in histories.items():
            closes = [float(x[1]) for x in h if x and len(x) >= 2 and x[1] is not None]
            if len(closes) < period + 1 or closes[-period - 1] <= 0:
                continue
            gain = (closes[-1] / closes[-period - 1] - 1) * 100
            returns[sym] = gain
            detail[sym] = {"gain": round(gain, 2), "close": round(closes[-1], 2),
                           "date": h[-1][0]}
        scores = _percentile_scores(returns) if returns else {}
        for sym, score in scores.items():
            detail[sym]["rs"] = score
        periods[str(period)] = detail
    # ⚠️ RS 是同一母體的百分位，「RS > 80」永遠約佔母體 19%（300 檔恆為 57 檔），
    #    不會隨行情變動。首頁檔數另外要求 60 日漲幅跑贏納斯達克綜合指數。
    bench = _nasdaq_period_return(as_of, 60)
    home_rows = []
    for u in universe:
        value = (periods.get("60") or {}).get(u["symbol"]) or {}
        if int(value.get("rs") or 0) > 80 and (
                bench is None or float(value.get("gain") or 0) > bench):
            home_rows.append({"symbol": u["symbol"], "name_zh": zh_company(u["symbol"], u["name"]),
                              "rs": value["rs"], "gain": value["gain"]})
    home_rows.sort(key=lambda r: (-r["rs"], -r["gain"], r["symbol"]))
    out = {"as_of": as_of, "universe": len(universe), "periods": periods,
           "home_rs60": {"n": len(home_rows), "top": home_rows[:6],
                         "benchmark_gain": None if bench is None else round(bench, 2)},
           "updated_at": _utcnow().strftime("%Y-%m-%d %H:%M UTC")}
    _save_cache(RS_CACHE_FILE, out)
    return out


def screen_pro_rs(period=60, threshold=90, structure_history=False, status_cb=None):
    """市值前 300 大指定期間價格報酬的 1～99 市場百分位。"""
    period, threshold = int(period), int(threshold)
    if period not in RS_PERIODS:
        raise ValueError("RS 期間只支援 20、60、120 或 250 日")
    if threshold not in (80, 90, 95):
        raise ValueError("RS 門檻只支援 80、90 或 95")
    universe = get_universe(300)
    cache = _load_cache(RS_CACHE_FILE, None) or {}
    target = _home_screen_target_date()
    if not cache.get("periods") or (target and cache.get("as_of") != target):
        # 只讀本機 hist 快取重建，不呼叫 300 次外部 API；正常每日預抓已完成這步。
        cache = build_rs_cache(universe=universe)
    data = (cache.get("periods") or {}).get(str(period)) or {}
    rows = []
    for rank, u in enumerate(universe, 1):
        sym, d = u["symbol"], data.get(u["symbol"])
        if not d or int(d.get("rs") or 0) < threshold or (threshold == 80 and int(d.get("rs") or 0) == 80):
            continue
        rows.append({"rank": rank, "symbol": sym, "name": u["name"],
                     "name_zh": zh_company(sym, u["name"]), "sector": u["sector"],
                     "sector_zh": zh_sector(u["sector"]), "close": d["close"],
                     "gain": d["gain"], "rs": d["rs"]})
    rows.sort(key=lambda r: (-r["rs"], -r["gain"], r["rank"]))
    if structure_history:
        structures = get_breakout_structures(
            [r["symbol"] for r in rows], status_cb=status_cb)
        for row in rows:
            row["structure"] = structures.get(row["symbol"], {})
    return {"rows": rows, "results": rows, "scanned": len(data), "period": period,
            "threshold": threshold, "as_of": cache.get("as_of")}


def screen_pro_new_high(days=1, status_cb=None):
    """市值前 300 大，最近 1／3／5 日任一天符合既有創新高級距。"""
    days = int(days)
    if days not in (1, 3, 5):
        raise ValueError("篩選日數只支援近一日、近三日或近五日")
    universe = get_universe(300)
    histories = load_histories([u["symbol"] for u in universe], status_cb=status_cb)
    strength = {k: len(NH_ORDER) - i for i, k in enumerate(NH_ORDER)}
    rows, latest = [], []
    for rank, u in enumerate(universe, 1):
        h = histories.get(u["symbol"]) or []
        if h:
            latest.append(h[-1][0])
        best = None
        for offset in range(min(days, len(h))):
            segment = h[:len(h) - offset]
            label = new_high_label([x[1] for x in segment])
            if not label:
                continue
            event = {"label": label, "date": segment[-1][0]}
            if (best is None or strength.get(label, 0) > strength.get(best["label"], 0)
                    or (label == best["label"] and event["date"] > best["date"])):
                best = event
        if best:
            sym = u["symbol"]
            rows.append({"rank": rank, "symbol": sym, "name": u["name"],
                         "name_zh": zh_company(sym, u["name"]), "sector": u["sector"],
                         "sector_zh": zh_sector(u["sector"]), "new_high": best["label"],
                         "hit_date": best["date"]})
    rows.sort(key=lambda r: (-strength.get(r["new_high"], 0), r["rank"]))
    as_of = max(set(latest), key=latest.count) if latest else None
    return {"rows": rows, "results": rows, "scanned": len(histories),
            "days": days, "as_of": as_of}


# ---------------------------------------------------------------- 跑贏大盤
#
# 市值前 300 大近 5／10／20／60 個交易日報酬，與納斯達克綜合指數同一段交易日比較。
# **只讀既有 hist_／nasdaq_index 快取，不連網**；四個期間一次算完，
# 前端切換期間不必重算。結果在記憶體保留 10 分鐘。
#
# ⚠️ 個股報價已還原拆股、未還原配息；納斯達克綜合指數也是價格指數，兩邊口徑一致。
# ⚠️ 指數最後交易日必須等於個股主流最後交易日，否則期間錯位，不判定勝負。
OUTPERFORM_PERIODS = (5, 10, 20, 60)
_OUTPERFORM_MEMO = {"at": 0.0, "val": None}


def build_outperform():
    universe = (_load_cache("universe.json", None) or [])[:300]
    if not universe:
        raise RuntimeError("股票清單尚未建立，請稍後再試")
    histories = {}
    for u in universe:
        h = _load_cache("hist_%s.json" % u["symbol"], None) or []
        if h:
            histories[u["symbol"]] = h
    latest = [h[-1][0] for h in histories.values() if h]
    if not latest:
        raise RuntimeError("尚無股價快取可比較大盤")
    as_of = max(set(latest), key=latest.count)

    idx = _load_cache("nasdaq_index.json", None) or {}
    idx_dates = sorted(d for d in idx if str(d)[:10] <= as_of and idx[d])
    aligned = bool(idx_dates) and str(idx_dates[-1])[:10] == as_of
    benches = {}
    for p in OUTPERFORM_PERIODS:
        benches[p] = None
        if aligned and len(idx_dates) >= p + 1:
            base = float(idx[idx_dates[-p - 1]])
            if base > 0:
                benches[p] = (float(idx[idx_dates[-1]]) / base - 1) * 100

    rows, stale = [], 0
    for rank, u in enumerate(universe, 1):
        sym = u["symbol"]
        h = histories.get(sym)
        if not h or h[-1][0] != as_of:          # 資料未更新，不拿舊收盤比
            stale += 1
            continue
        closes = [float(x[1]) for x in h if x and len(x) >= 2 and x[1] is not None]
        returns, excess = {}, {}
        for p in OUTPERFORM_PERIODS:
            if len(closes) >= p + 1 and closes[-p - 1] > 0:
                ret = (closes[-1] / closes[-p - 1] - 1) * 100
                returns[str(p)] = round(ret, 2)
                if benches[p] is not None:
                    excess[str(p)] = round(ret - benches[p], 2)
        if not returns:
            continue
        sector = u.get("sector") or "—"
        rows.append({"rank": rank, "code": sym, "name": u.get("name") or sym,
                     "name_zh": zh_company(sym, u.get("name") or sym),
                     "sector": sector, "sector_zh": zh_sector(sector),
                     "close": round(closes[-1], 2), "returns": returns, "excess": excess})

    summary = {}
    for p in OUTPERFORM_PERIODS:
        k = str(p)
        sample = [r for r in rows if k in r["excess"]]
        summary[k] = {"benchmark": None if benches[p] is None else round(benches[p], 2),
                      "total": len(sample),
                      "beat": sum(1 for r in sample if r["excess"][k] > 0)}
    return {"as_of": as_of, "universe": len(universe), "stale": stale,
            "periods": list(OUTPERFORM_PERIODS), "benchmark": "Nasdaq Composite",
            "summary": summary, "rows": rows}


def get_outperform():
    now = time.time()
    if _OUTPERFORM_MEMO["val"] is not None and now - _OUTPERFORM_MEMO["at"] < 600:
        return _OUTPERFORM_MEMO["val"]
    val = build_outperform()
    _OUTPERFORM_MEMO.update(at=now, val=val)
    return val


# ---------------------------------------------------------------- CAN SLIM
#
# 威廉・歐尼爾（William O'Neil）的 CAN SLIM，美股版。股票池：市值前 300 大。
# 門檻採歐尼爾原書數字（台股版是另一套台股改編）：
#
#   C  最近一季 EPS 年增 ≥ 25%（本季 EPS > 0，去年同季 > 0）
#   A  近四季 EPS 合計年增 ≥ 25%，且最新一季營收年增 ≥ 20%
#      （Nasdaq 季報表只有三個會計年度並排，算不出三年年度複合成長，
#       所以用「近四季合計 vs 前四季合計」代替年度成長。）
#   N  收盤距 52 週（250 日）最高收盤 15% 以內
#   S  20 日平均成交量 ≥ 40 萬股
#   L  250 日 RS ≥ 80（市值前 300 大的 1～99 價格百分位）
#   I  法人持股：本版不納入
#   M  納斯達克綜合指數收盤站上 50 日均線（大盤濾網，市場層級）
#
# ⚠️⚠️ **漏斗順序是效能設計。** 價格面（N、L）只讀本機 hist 快取；
#    基本面只替 N 或 L 至少通過的股票讀（多半命中每日預抓的快取）；
#    成交量要逐檔打 Nasdaq，只替「C／A／N／L 最多差一項」的候選股抓。

US_CANSLIM_CACHE = "canslim_us_v3.json"   # v3: 結果附入場／出場日期
US_CANSLIM_CACHE_HOURS = 6
US_CANSLIM_RULES = {
    "c_eps_q_yoy": 25.0,
    "a_eps_ttm_yoy": 25.0,
    "a_rev_yoy": 20.0,
    "n_from_high": 15.0,
    "n_window": 250,
    "s_min_shares": 400000.0,
    "s_window": 20,
    "l_rs_min": 80,
    "l_days": 250,
    "m_ma": 50,
    "exit_trail_pct": 6.0,
    "exit_trail_days": 20,
    "exit_fast_ma": 8,
    "exit_slow_ma": 20,
}


def _ttm_eps_growth(points):
    """``points`` 為 [(YYYY-MM-DD, eps), …]；近四季合計 vs 前四季合計的年增。

    同一天只取一筆；不足八季回 (None, None, None)。
    """
    by_date = {}
    for row in points or []:
        try:
            d, v = str(row[0])[:10], float(row[1])
        except (TypeError, ValueError, IndexError):
            continue
        by_date[d] = v
    ordered = [by_date[d] for d in sorted(by_date, reverse=True)]
    if len(ordered) < 8:
        return None, None, None
    ttm, prev = sum(ordered[:4]), sum(ordered[4:8])
    return round(ttm, 2), round(prev, 2), _yoy(ttm, prev)


US_VOLUME_SESSIONS = 260   # 個股頁 K 棒最長顯示一年


def us_volume_history(symbol, max_age_hours=24, fetch=True):
    """單檔近 ~140 個交易日成交量 ``{YYYY-MM-DD: 股數}``，逐檔快取 24 小時。

    hist 快取只存收盤價（很多地方用 ``for d, c in h`` 解包，不能多塞一欄），
    所以成交量另存 ``vol_{SYM}.json``。``fetch=False`` 只讀檔（個股頁用）。
    抓不到時回舊檔，不寫空快取。
    """
    key = "vol_%s.json" % symbol.upper()
    cached = _load_cache(key, max_age_hours if fetch else None)
    if cached is not None or not fetch:
        return cached or {}
    out, opens = {}, {}
    try:
        to = _utcnow()
        frm = to - timedelta(days=int(US_VOLUME_SESSIONS * 1.5))
        j = _get(NASDAQ_HIST.format(sym=symbol.upper(), frm=frm.strftime("%Y-%m-%d"),
                                    to=to.strftime("%Y-%m-%d")), timeout=30, tries=2).json()
        raw = ((((j or {}).get("data") or {}).get("tradesTable") or {}).get("rows")) or []
        for r in raw:
            d, v = (r.get("date") or "").strip(), _num(r.get("volume"))
            if not d or v is None:
                continue
            try:
                mm, dd, yy = d.split("/")
            except ValueError:
                continue
            out["%s-%s-%s" % (yy, mm, dd)] = int(v)
            o = _num(r.get("open"))
            if o:
                opens["%s-%s-%s" % (yy, mm, dd)] = round(float(o), 4)
    except Exception:
        out = {}
    if out:
        out = {k: out[k] for k in sorted(out)[-US_VOLUME_SESSIONS:]}
        _save_cache(key, out)
        # 同一張 Nasdaq 歷史表的開盤價，給個股頁 K 棒用（只讀檔）。
        if opens:
            _save_cache("open_%s.json" % symbol.upper(),
                        {k: opens[k] for k in sorted(opens)[-US_VOLUME_SESSIONS:]})
        return out
    return _load_cache(key, None) or {}


def load_volume_histories(symbols, workers=4):
    """預抓用：逐檔補成交量（多半命中 24 小時快取）。"""
    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(lambda sym: us_volume_history(sym), symbols))


def _us_avg_volume(symbol, window=20):
    """近 window 個交易日平均成交量（股）；資料不足回 None。"""
    vols = [v for _d, v in sorted((us_volume_history(symbol) or {}).items()) if v]
    if len(vols) < window:
        return None
    return round(sum(vols[-window:]) / window)


def _us_canslim_price(hist, rules=US_CANSLIM_RULES):
    """單檔價格面：收盤、距 52 週高點、出場狀態。hist 為 [(date, close), …]。"""
    closes = [float(x[1]) for x in hist or [] if x and len(x) >= 2 and x[1] is not None]
    out = {"close": None, "from_high": None, "drawdown": None,
           "exit_trail": None, "exit_ma": None}
    if not closes:
        return out
    last = closes[-1]
    out["close"] = round(last, 2)
    if len(closes) >= rules["n_window"]:
        high = max(closes[-rules["n_window"]:])
        if high > 0:
            out["from_high"] = round((last / high - 1) * 100, 1)
    td = rules["exit_trail_days"]
    if len(closes) >= td:
        top = max(closes[-td:])
        if top > 0:
            dd = (last / top - 1) * 100
            out["drawdown"] = round(dd, 1)
            out["exit_trail"] = dd <= -rules["exit_trail_pct"]
    fast, slow = rules["exit_fast_ma"], rules["exit_slow_ma"]
    if len(closes) >= slow:
        out["exit_ma"] = sum(closes[-fast:]) / fast < sum(closes[-slow:]) / slow
    return out


def _us_canslim_market(index, rules=US_CANSLIM_RULES):
    """M：納斯達克綜合指數收盤是否站上 50MA。index 為 {date: close}。"""
    items = sorted((str(k)[:10], float(v)) for k, v in (index or {}).items() if v is not None)
    res = {"close": None, "ma": None, "gap": None, "ok": None,
           "date": items[-1][0] if items else ""}
    n = rules["m_ma"]
    if len(items) >= n:
        vals = [v for _d, v in items]
        close, ma = vals[-1], sum(vals[-n:]) / n
        res.update(close=round(close, 2), ma=round(ma, 2), ok=close > ma,
                   gap=round((close / ma - 1) * 100, 2))
    return res


def _us_canslim_evaluate(row, rules=US_CANSLIM_RULES):
    q, ttm, rev = row.get("q_yoy"), row.get("ttm_yoy"), row.get("rev_yoy")
    return {
        "C": q is not None and (row.get("q_eps") or 0) > 0 and q >= rules["c_eps_q_yoy"],
        "A": ttm is not None and ttm >= rules["a_eps_ttm_yoy"]
             and rev is not None and rev >= rules["a_rev_yoy"],
        "N": row.get("from_high") is not None and row["from_high"] >= -rules["n_from_high"],
        "S": row.get("avg_volume") is not None and row["avg_volume"] >= rules["s_min_shares"],
        "L": row.get("rs") is not None and row["rs"] >= rules["l_rs_min"],
    }


US_CANSLIM_SIGNAL_KEEP = 3   # 只列最近三次入場


def _rolling(vals, n, fn):
    """純 Python 的滾動視窗；前 n-1 筆為 None。"""
    return [fn(vals[i - n + 1:i + 1]) if i >= n - 1 else None for i in range(len(vals))]


def _canslim_trade_signals(dates, closes, l_flags, m_flags, rules=US_CANSLIM_RULES,
                           keep=US_CANSLIM_SIGNAL_KEEP):
    """依每日收盤回推 CAN SLIM 入場／出場日期，回傳最近 ``keep`` 筆（新到舊）。

    入場：未持有時，當日 N（距 n_window 日高點在 n_from_high% 內）、
    L（l_flags）、M（m_flags）同時成立，且當日沒有觸發出場條件。
    出場：持有中，當日收盤距近 exit_trail_days 日最高收盤回落達 exit_trail_pct%，
    或 exit_fast_ma 日均線跌破 exit_slow_ma 日均線。尚未出場的那筆 exit 為 None。
    C、A、S 沒有逐日歷史，沿用最新一期判斷（由呼叫端篩選）。
    """
    vals = [float(v) for v in closes]
    n = len(vals)
    if n < 2 or len(dates) != n:
        return []
    mean = lambda w: sum(w) / len(w)
    high = _rolling(vals, rules["n_window"], max)
    top = _rolling(vals, rules["exit_trail_days"], max)
    fast = _rolling(vals, rules["exit_fast_ma"], mean)
    slow = _rolling(vals, rules["exit_slow_ma"], mean)
    trades, pos = [], None
    for i, c in enumerate(vals):
        if slow[i] is None or fast[i] is None or top[i] is None or top[i] <= 0:
            continue
        trail = c <= top[i] * (1 - rules["exit_trail_pct"] / 100)
        cross = fast[i] < slow[i]
        if pos is None:
            near_high = high[i] is not None and high[i] > 0 and \
                c >= high[i] * (1 - rules["n_from_high"] / 100)
            if near_high and l_flags[i] and m_flags[i] and not (trail or cross):
                pos = {"entry": str(dates[i])[:10], "entry_price": round(c, 2)}
        elif trail or cross:
            pos.update(exit=str(dates[i])[:10], exit_price=round(c, 2),
                       exit_reason="trail" if trail else "ma",
                       ret=round((c / pos["entry_price"] - 1) * 100, 1))
            trades.append(pos)
            pos = None
    if pos is not None:
        pos.update(exit=None, exit_price=None, exit_reason=None,
                   ret=round((vals[-1] / pos["entry_price"] - 1) * 100, 1))
        trades.append(pos)
    return trades[-keep:][::-1]


def _us_canslim_signals(symbols, histories, index, rules=US_CANSLIM_RULES):
    """美股：L＝每日 l_days 日漲幅在全體股票中的 RS 百分位（同 _percentile_scores）
    ≥ l_rs_min；M＝納斯達克綜合指數站上 m_ma。回傳 {symbol: [trade, …]}。"""
    ld = rules["l_days"]
    series = {}
    for sym, h in (histories or {}).items():
        pts = [(str(x[0])[:10], float(x[1])) for x in h or []
               if x and len(x) >= 2 and x[1] is not None]
        if pts:
            series[sym] = pts
    wanted = [s for s in symbols if s in series and len(series[s]) >= 2]
    if not wanted:
        return {}
    days = sorted({d for s in wanted for d, _c in series[s]})
    # 每日漲幅：用各股自己的第 i 與 i-ld 筆（交易日序），以日期對齊。
    gains_by_day = {}
    for sym, pts in series.items():
        for i in range(ld, len(pts)):
            base = pts[i - ld][1]
            if base > 0:
                gains_by_day.setdefault(pts[i][0], {})[sym] = pts[i][1] / base - 1
    wanted_set = set(wanted)
    rs_ok = {s: set() for s in wanted}
    for d in days:
        g = gains_by_day.get(d)
        if not g or not wanted_set.intersection(g):
            continue
        for sym, score in _percentile_scores(g).items():
            if sym in wanted_set and score >= rules["l_rs_min"]:
                rs_ok[sym].add(d)
    idx = sorted((str(k)[:10], float(v)) for k, v in (index or {}).items() if v is not None)
    ivals = [v for _d, v in idx]
    ima = _rolling(ivals, rules["m_ma"], lambda w: sum(w) / len(w))
    m_ok = {d: ima[i] is not None and v > ima[i] for i, (d, v) in enumerate(idx)}
    out = {}
    for sym in wanted:
        pts = series[sym]
        ds = [d for d, _c in pts]
        out[sym] = _canslim_trade_signals(
            ds, [c for _d, c in pts], [d in rs_ok[sym] for d in ds],
            [m_ok.get(d, False) for d in ds], rules)
    return out

def _compute_us_canslim(status_cb=None):
    rules = US_CANSLIM_RULES
    cb = status_cb or (lambda *_a, **_k: None)
    universe = get_universe(300)
    histories = load_histories([u["symbol"] for u in universe], status_cb=cb)
    market = _us_canslim_market(get_nasdaq_index() or {}, rules)

    rows = {}
    for rank, u in enumerate(universe, 1):
        sym = u["symbol"]
        rows[sym] = dict({"rank": rank, "symbol": sym, "name": u["name"],
                          "name_zh": zh_company(sym, u["name"]), "sector": u["sector"],
                          "sector_zh": zh_sector(u["sector"])},
                         **_us_canslim_price(histories.get(sym) or [], rules))

    # L：250 日價格百分位（與 RS 指數頁同一種算法）
    gains = {}
    for sym, h in histories.items():
        closes = [float(x[1]) for x in h if x and len(x) >= 2 and x[1] is not None]
        if len(closes) > rules["l_days"] and closes[-rules["l_days"] - 1] > 0:
            gains[sym] = (closes[-1] / closes[-rules["l_days"] - 1] - 1) * 100
    for sym, score in (_percentile_scores(gains) if gains else {}).items():
        rows[sym]["rs"] = score
        rows[sym]["ret"] = round(gains[sym], 1)

    # 基本面：只給 N 或 L 至少通過的股票（N、L 都不過最多 3/5，不可能入選）。
    funnel = []
    for sym, r in rows.items():
        price_checks = _us_canslim_evaluate(r, rules)
        if price_checks["N"] or price_checks["L"]:
            funnel.append(sym)
    done, lock = [0], threading.Lock()

    def fund(sym):
        f = get_fundamentals(sym) or {}
        if "eps_points" not in f:          # 舊快取沒有逐季 EPS → 只替這檔重抓一次
            f = get_fundamentals(sym, max_age_hours=0) or {}
        ttm, ttm_prev, ttm_yoy = _ttm_eps_growth(f.get("eps_points"))
        with lock:
            rows[sym].update(q_eps=f.get("eps"), q_yoy=f.get("eps_yoy"), q_label=f.get("period"),
                             rev_yoy=f.get("rev_yoy"), ttm_eps=ttm, ttm_eps_prev=ttm_prev,
                             ttm_yoy=ttm_yoy)
            done[0] += 1
            cb(done[0], len(funnel))

    with ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(fund, funnel))

    pre = [s for s in funnel
           if sum(not v for k, v in _us_canslim_evaluate(rows[s], rules).items()
                  if k != "S") <= 1]
    done[0] = 0

    def vol(sym):
        v = _us_avg_volume(sym, rules["s_window"])
        with lock:
            rows[sym]["avg_volume"] = v
            done[0] += 1
            cb(done[0], len(pre))

    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(vol, pre))

    results = []
    for sym in pre:
        r = rows[sym]
        checks = _us_canslim_evaluate(r, rules)
        passed = sum(1 for v in checks.values() if v)
        if passed >= 4:
            r.update(checks=checks, passed=passed,
                     missing=[k for k, v in checks.items() if not v])
            results.append(r)
    results.sort(key=lambda r: (-r["passed"], -(r.get("rs") or 0), r["rank"]))
    try:
        signals = _us_canslim_signals([r["symbol"] for r in results], histories,
                                      get_nasdaq_index() or {}, rules)
    except Exception:
        signals = {}
    for r in results:
        r["signals"] = signals.get(r["symbol"], [])
    # 走勢圖：近 130 個交易日收盤 ＋ 成交量（候選股的成交量剛才已抓好，這裡只讀檔）。
    for r in results:
        vol = us_volume_history(r["symbol"], fetch=False)
        r["chart"] = [[str(d)[:10], round(float(c), 2), vol.get(str(d)[:10])]
                      for d, c in (histories.get(r["symbol"]) or [])[-130:]]
    latest = [h[-1][0] for h in histories.values() if h]
    return {"results": results, "market": market, "rules": rules,
            "universe": len(universe), "volume_checked": len(pre),
            "as_of": max(set(latest), key=latest.count) if latest else None,
            "computed_at": _utcnow().strftime("%Y-%m-%d %H:%M UTC")}


def screen_canslim(force=False, status_cb=None):
    """CAN SLIM 美股版。結果快取 6 小時；資料日期落後時自動重算。"""
    data = None if force else _load_cache(US_CANSLIM_CACHE, US_CANSLIM_CACHE_HOURS)
    target = _home_screen_target_date()
    if data and target and str(data.get("as_of") or "") < str(target):
        data = None
    if not data:
        data = _compute_us_canslim(status_cb=status_cb)
        _save_cache(US_CANSLIM_CACHE, data)
    return data


# ---------------------------------------------------------------- 背景工作

JOBS = {}
_JOBS_LOCK = threading.RLock()
_JOB_KEYS = {}
JOB_TTL_SEC = int(os.environ.get("JOB_TTL_SEC", "3600"))
JOB_MAX_RETAINED = int(os.environ.get("JOB_MAX_RETAINED", "100"))

# 選股與完整預抓都會載入大量歷史資料，必須共用同一個單工閘門。
_HEAVY_GATE = threading.Lock()
_HEAVY_OWNER = {"kind": None}


def _memory_info():
    """回傳目前 process RSS 與容器上限；取不到時安全地省略欄位。"""
    out = {}
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    out["used_mb"] = round(int(line.split()[1]) / 1024, 1)
                    break
    except Exception:
        pass
    for path in ("/sys/fs/cgroup/memory.max",
                 "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            with open(path) as f:
                value = f.read().strip()
            if value.isdigit() and int(value) < (1 << 60):
                out["limit_mb"] = round(int(value) / 1024 / 1024)
                break
        except Exception:
            pass
    if out.get("used_mb") and out.get("limit_mb"):
        out["used_pct"] = round(out["used_mb"] / out["limit_mb"] * 100)
    return out or None


def _job_key(fn, params):
    body = json.dumps(params or {}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str)
    return "%s:%s" % (getattr(fn, "__name__", "job"),
                       hashlib.sha256(body.encode("utf-8")).hexdigest())


def _cleanup_jobs(now=None):
    """完成工作保留一小時且最多 100 筆；執行中的工作不清除。"""
    now = now or time.time()
    terminal = []
    with _JOBS_LOCK:
        for jid, job in list(JOBS.items()):
            if not job.get("done"):
                continue
            ended = float(job.get("_ended_ts") or job.get("_created_ts") or now)
            terminal.append((ended, jid))
            if now - ended > JOB_TTL_SEC:
                JOBS.pop(jid, None)
        terminal = sorted((ts, jid) for ts, jid in terminal if jid in JOBS)
        for _ts, jid in terminal[:max(0, len(JOBS) - JOB_MAX_RETAINED)]:
            JOBS.pop(jid, None)
        for key, jid in list(_JOB_KEYS.items()):
            if jid not in JOBS or JOBS[jid].get("done"):
                _JOB_KEYS.pop(key, None)


def start_job(fn, params):
    now, key = time.time(), _job_key(fn, params)
    _cleanup_jobs(now)
    with _JOBS_LOCK:
        existing = _JOB_KEYS.get(key)
        if existing and existing in JOBS and not JOBS[existing].get("done"):
            return existing

        jid = uuid.uuid4().hex[:12]
        job = {"status": "排隊中…", "done": False, "progress": 0,
               "_created_ts": now,
               "created_at": _utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")}
        if _HEAVY_GATE.locked():
            owner = _HEAVY_OWNER.get("kind")
            job.update(status="失敗", done=True,
                       error=("背景資料正在更新，請稍後再試。" if owner == "prefetch"
                              else "已有一個選股任務執行中，請稍後再試。"),
                       _ended_ts=now,
                       ended_at=_utcnow().strftime("%Y-%m-%d %H:%M:%S UTC"))
            JOBS[jid] = job
            return jid
        JOBS[jid] = job
        _JOB_KEYS[key] = jid

    def run():
        acquired = False
        stop = threading.Event()

        def sample_memory():
            while not stop.wait(0.25):
                used = (_memory_info() or {}).get("used_mb")
                if used is not None:
                    with _JOBS_LOCK:
                        if jid in JOBS:
                            JOBS[jid]["memory_peak_mb"] = max(
                                float(JOBS[jid].get("memory_peak_mb") or 0), float(used))
        try:
            acquired = _HEAVY_GATE.acquire(blocking=False)
            if not acquired:
                job.update(status="失敗", done=True,
                           error="資料更新或另一個選股任務正在執行，請稍後再試。")
                return
            _HEAVY_OWNER["kind"] = "job"
            start_mem = (_memory_info() or {}).get("used_mb")
            job["memory_start_mb"] = start_mem
            job["memory_peak_mb"] = start_mem
            threading.Thread(target=sample_memory, name="job-memory-monitor", daemon=True).start()

            def cb(i, total):
                job["status"] = "讀取股價資料 %d / %d" % (i, total)
                job["progress"] = int(i * 100 / max(1, total))
            job["result"] = fn(status_cb=cb, **params)
            job.update(status="完成", done=True, progress=100)
        except Exception as e:
            job.update(status="失敗", done=True, error=str(e)[:200])
        finally:
            stop.set()
            end_mem = (_memory_info() or {}).get("used_mb")
            ended = time.time()
            job["memory_end_mb"] = end_mem
            if end_mem is not None:
                job["memory_peak_mb"] = max(float(job.get("memory_peak_mb") or 0), float(end_mem))
            job["_ended_ts"] = ended
            job["ended_at"] = _utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
            with _JOBS_LOCK:
                if _JOB_KEYS.get(key) == jid:
                    _JOB_KEYS.pop(key, None)
            if acquired:
                _HEAVY_OWNER["kind"] = None
                _HEAVY_GATE.release()
            _cleanup_jobs(ended)

    threading.Thread(target=run, name="stock-job", daemon=True).start()
    return jid


# ---------------------------------------------------------------- 預抓

PREFETCH_STATE = {"stage": "尚未開始", "done": False}


# ---------------------------------------------------------------- 市場階段
#
# 台股版用「融資張數 vs 歷史最高」判斷市場位置。美股**沒有對應物**：
#   FINRA margin debt 是月頻、而且是金額 —— 金額會隨股價膨脹，
#   正是台股當初刻意避開、改用張數的問題。
#
# 改用**市場寬度**：多少比例的個股站上自己的 150MA。
# 概念一樣（「多數人已在場內」vs「籌碼洗乾淨了」），而且**用現有的 hist_ 快取就能算**。
#
# 2026-08-05 改成三者分工：50MA 看順風／正常回檔，100MA 看真正逆風，
# 150MA 寬度只看市場是否被充分洗過。10 年納斯達克回測中，跌破 100MA 後
# 未來 20 日跌逾 10% 的比例約 16.7%，健康趨勢只有約 4.0%；首次回測 50MA
# 與均線糾結則沒有穩定的看空預測力，所以不能直接標成逆風或崩盤警訊。

BREADTH_MA = 150            # 個股用幾日均線算寬度
BREADTH_TOP = 85.0          # 當下寬度 ≥ 這個 → 頂部區（≈ P90）
BREADTH_WASH = 30.0         # 近 N 日最低寬度 ≤ 這個 → 洗過盤（≈ P7）
WASH_LOOKBACK = 90          # 「最近」是幾個交易日（≈ 半年的交易日數的一半，見下）
PHASE_FAST_MA = 50          # 指數短中期趨勢：相當於台股季線
PHASE_SLOW_MA = 100         # 指數中期風險線：跌破才視為真正逆風
PHASE_STICKY = 3            # 連續幾天成立才切換狀態
MARKET_PHASE_MAS = (5, 10, 20, 60, 120)
PHASE_GAP_PCT = 5.0
PHASE_RISKOFF_PCT = 3.0
PHASE_RECOVERY_PCT = 4.0
PHASE_CONFIRM_DAYS = 3

# 首頁折線圖保留 5 年（約 1,260 個交易日），與 `HIST_DAYS` 現在同長。
# ⚠️ 種子檔仍然要留著：新上市股票與剛加入股票池的個股不會有完整 5 年，
#    而且種子是「當時的成分股」算出來的，不是今天回算的。
# 較早的區段由隨程式部署的彙總種子檔提供，之後每日預抓用現行資料覆蓋／追加。
# ⚠️ 種子檔只有每天一個百分比，不會把 300 檔長歷史帶進正式環境。
BREADTH_KEEP = 5 * 252
BREADTH_SEED_FILE = os.path.join(BASE_DIR, "breadth_5y_seed.json")
MARKET_COUNT_KEEP = 3 * 252
MARKET_COUNT_CACHE = "market_count_3y.json"
MARKET_INDEX_KEEP = 3 * 252       # 首頁大盤折線圖：近三年納斯達克綜合指數

# 歷史寬度以今日前 300 大回算，仍有存活者偏誤；它只描述市場參與度，
# 不參與首頁四階段判斷，門檻應保守解讀。

# ---- 長期成長股列表 ----------------------------------------------------
# ⚠️⚠️ 這份資料**不在線上計算**，由本機 `研究/腳本/長期成長股列表.py` 算好、
#      隨程式一起部署。原因有兩個：
#        ① 線上沒有 `cache/long_term/`（300 檔十年報價，營運快取只留 1260 筆）。
#        ② 十年報酬變動極慢，每天重算沒有意義。
#      📌 所以更新流程是：本機重跑腳本 → `growth_seed.json` 更新 → 部署。
#      **忘了重跑腳本，網站顯示的就是舊數字**，所以頁面一定要顯示 `as_of`。
GROWTH_SEED_FILE = os.path.join(BASE_DIR, "growth_seed.json")
_GROWTH_CACHE = None


def get_growth():
    """讀取長期成長股種子檔。⚠️ 純讀檔 —— 不連網、不計算、不寫入。

    自我檢查：這個函式裡不應該出現 `requests.get`（見鐵律）。
    """
    global _GROWTH_CACHE
    if _GROWTH_CACHE is None:
        try:
            with open(GROWTH_SEED_FILE, encoding="utf-8") as f:
                _GROWTH_CACHE = json.load(f)
        except Exception as exc:
            # ⚠️ 不要回空清單假裝沒事 —— 那會讓頁面顯示「查無資料」，
            #    看起來像正常結果，實際上是檔案沒部署上去。
            _GROWTH_CACHE = {"error": "找不到 growth_seed.json（%s）"
                                      % type(exc).__name__}
    return _GROWTH_CACHE


NASDAQ_FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=NASDAQCOM"
MACRO_CACHE_FILE = "us_rate_inflation_v7.json"   # v7: macro payload 內建廣義購買力通膨
TREASURY_XML = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
JGB_DAILY_CSV = "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/jgbcme.csv"
JGB_HISTORY_CSV = "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/historical/jgbcme_all.csv"
FED_POLICY_CACHE_FILE = "fed_treasury_policy_v10.json"  # v10: 加入 FINRA 美股融資水位
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"
NYFED_EFFR_API = "https://markets.newyorkfed.org/api/rates/unsecured/effr/last/30.json"
FISCAL_DATA_API = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service"
FOMC_CALENDAR_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
FINRA_MARGIN_URL = "https://www.finra.org/rules-guidance/key-topics/margin-accounts/margin-statistics"
FINRA_MARGIN_HISTORY_URL = "https://www.finra.org/sites/default/files/2021-03/margin-statistics.xlsx"
FINRA_MARGIN_CACHE_FILE = "finra_margin_debt_v1.json"
FINRA_MARGIN_REFRESH_HOURS = 24
_FINRA_REFRESH_LOCK = threading.Lock()
_FINRA_REFRESH_THREAD = None
FED_POLICY_REFRESH_HOURS = 1
MACRO_REFRESH_HOURS = 1
MAX_BOND_LAG_DAYS = 1
HOLIDAY_CALENDAR_SPEC = {"us": "US+GoodFriday", "jp": "JP"}
QUALITY_STATUS_ZH = {
    "fresh": "資料最新", "pending": "尚待今日公布", "lag1": "落後一個交易日",
    "failed": "更新失敗，沿用舊資料", "overdue": "資料落後超過允許天數",
}
UPDATE_HISTORY_FILE = "update_history_v1.json"
UPDATE_HISTORY_LIMIT = 30
_MACRO_REFRESH_LOCK = threading.Lock()
_UPDATE_HISTORY_LOCK = threading.Lock()
MACRO_STATE = {"enabled": False, "last_run": "—", "last_result": "—",
               "latest_us_date": "—", "latest_jp_date": "—",
               "fed_policy_date": "—", "treasury_action_date": "—",
               "finra_margin_date": "—"}
# ⚠️ 新增欄位一定要換快取檔名。沿用舊檔會讓新那一格永遠讀到沒有它的舊快取，
#    畫面上少一列、卻不會報錯 —— 這是 5.5「看起來正常才最危險」的同一類。


_MARKET_HOLIDAY_CACHE = {}


def _record_update(source, latest_date, outcome, started, detail=""):
    """將最近 30 次外部資料抓取結果保存到持久化快取，供診斷頁追查。"""
    labels = {"success": "成功", "source_not_published": "來源未公布",
              "parse_failed": "解析失敗"}
    record = {
        "executed_at": _utcnow().strftime("%Y-%m-%d %H:%M:%S UTC"),
        "source": source,
        "latest_date": latest_date or "—",
        "outcome": outcome,
        "result": labels.get(outcome, outcome),
        "duration_sec": round(max(0.0, time.perf_counter() - started), 2),
    }
    if detail:
        record["detail"] = str(detail)[:160]
    with _UPDATE_HISTORY_LOCK:
        history = _load_cache(UPDATE_HISTORY_FILE, None) or []
        if not isinstance(history, list):
            history = []
        history.append(record)
        _save_cache(UPDATE_HISTORY_FILE, history[-UPDATE_HISTORY_LIMIT:])


def _source_outcome(latest_date, market):
    if not latest_date:
        return "parse_failed"
    return ("success" if _business_days_behind(latest_date, market=market) <= MAX_BOND_LAG_DAYS
            else "source_not_published")


def _easter_sunday(year):
    """Meeus/Jones/Butcher 演算法；用來補美國債市休市的 Good Friday。"""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f, g = (b + 8) // 25, (b - (b + 8) // 25 + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return datetime(year, month, day).date()


def _market_holidays(market, years):
    """各市場官方假日；美債另補 Good Friday 休市。"""
    key = (market or "weekday", tuple(sorted(set(years))))
    if key in _MARKET_HOLIDAY_CACHE:
        return _MARKET_HOLIDAY_CACHE[key]
    if market not in ("tw", "us", "jp"):
        result = set()
    else:
        country = {"tw": "TW", "us": "US", "jp": "JP"}[market]
        result = set(holidays.country_holidays(country, years=key[1]).keys())
        if market == "us":
            result.update(_easter_sunday(year) - timedelta(days=2) for year in key[1])
    _MARKET_HOLIDAY_CACHE[key] = result
    return result


def _business_days_behind(date_text, today=None, market=None):
    """資料日期落後幾個該市場交易日；排除週末與當地休市日。"""
    try:
        current = datetime.strptime(str(date_text)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return 999
    if today is None:
        utc = _utcnow()
        if market == "jp":
            today = (utc + timedelta(hours=9)).date()
        elif market == "tw":
            today = (utc + timedelta(hours=8)).date()
        else:
            today = (utc - timedelta(hours=_et_offset_hours(utc))).date()
    closed = _market_holidays(market, range(current.year, today.year + 1))
    behind = 0
    while current < today:
        current += timedelta(days=1)
        if current.weekday() < 5 and current not in closed:
            behind += 1
    return behind


def _macro_bonds_are_current(data):
    """美國與日本 2Y／10Y／30Y 都不得落後超過一個平日。"""
    items = {it.get("key"): it for it in (data or {}).get("items", [])}
    for market, keys in (("us", ("us2y", "us10y", "us30y")),
                         ("jp", ("jp2y", "jp10y", "jp30y"))):
        if any(key not in items for key in keys):
            return False
        if (max(_business_days_behind(items[key].get("date"), market=market) for key in keys)
                > MAX_BOND_LAG_DAYS):
            return False
    return True


def _macro_refresh_due(data):
    """已追上時每天更新；仍落後或抓取失敗時，每小時重試。"""
    if not data:
        return True
    fetched = data.get("fetched_at")
    try:
        fetched_dt = datetime.strptime(fetched, "%Y-%m-%d %H:%M UTC").replace(tzinfo=timezone.utc)
        age = _utcnow() - fetched_dt
    except (TypeError, ValueError):
        return True
    hours = 24 if _macro_bonds_are_current(data) else MACRO_REFRESH_HOURS
    return age.total_seconds() >= hours * 3600


def _fred_series_raw(series_id, years=3):
    """FRED 官方 CSV；回傳已去除缺值的 (日期, 數值) 序列。"""
    start = (_utcnow() - timedelta(days=366 * years + 14)).strftime("%Y-%m-%d")
    # Use the cacheable official CSV URL, then apply the same date range locally.
    # Date-query variants and the site's generic JSON headers can time out on FRED.
    r = requests.get(FRED_CSV, params={"id": series_id}, timeout=(5, 15))
    r.raise_for_status()
    rows = []
    for item in csv.DictReader(r.text.splitlines()):
        raw = str(item.get(series_id) or "").strip()
        if not raw or raw in (".", "NA"):
            continue
        try:
            rows.append((str(item.get("observation_date") or "")[:10], float(raw)))
        except (TypeError, ValueError):
            continue
    return [row for row in rows if len(row[0]) == 10 and row[0] >= start]


def _fred_policy_series_raw():
    """分批下載政策序列，單一批失敗時仍保留其他已取得資料。"""
    import zipfile
    ids = ("DFF", "DFEDTARL", "DFEDTARU", "IORB", "A191RL1Q225SBEA", "GDP", "RRPONTSYD", "RPONTSYD",
           "WALCL", "WSHOSHO", "TREAST", "WSHOMCB", "WDTGAL", "WRESBAL", "WTREGEN", "SOFR",
           "GFDEGDQ188S", "M2SL", "NASDAQ100", "BOGZ1LM883164115Q")
    start = (_utcnow() - timedelta(days=366 * 3 + 14)).strftime("%Y-%m-%d")
    output = {key: [] for key in ids}
    def parse(text, expected):
        for item in csv.DictReader(text.splitlines()):
            date_text = str(item.get("observation_date") or "")[:10]
            if len(date_text) != 10:
                continue
            for key in expected:
                raw = str(item.get(key) or "").strip()
                if not raw or raw in (".", "NA"):
                    continue
                try:
                    output[key].append((date_text, float(raw)))
                except ValueError:
                    continue

    # 一次請求全部序列偶爾會被 FRED 的壓縮下載端點中斷。分成三批後，至少
    # 已成功的批次仍會寫入快取，首頁不會整塊只剩「資料正在整理」。
    for index in range(0, len(ids), 5):
        batch = ids[index:index + 5]
        try:
            r = requests.get(FRED_CSV, params={"id": ",".join(batch), "cosd": start},
                             headers={"User-Agent": "curl/8.7.1", "Accept": "*/*"}, timeout=35)
            r.raise_for_status()
            blob = io.BytesIO(r.content)
            if zipfile.is_zipfile(blob):
                with zipfile.ZipFile(blob) as archive:
                    for name in archive.namelist():
                        if name.lower().endswith(".csv"):
                            parse(archive.read(name).decode("utf-8-sig", errors="replace"), batch)
            else:
                parse(r.content.decode("utf-8-sig", errors="replace"), batch)
        except Exception:
            continue
    if not any(output.values()):
        raise RuntimeError("FRED policy batches returned no observations")
    return output



def _parse_finra_margin_html(text):
    """解析 FINRA Margin Statistics 官網表格。

    FINRA 明確說沒有 data feed，因此直接讀官方頁面目前公布的月資料。
    單位維持 FINRA 原始口徑：百萬美元。period 使用 YYYY-MM，避免把
    「月底統計」硬塞成一個並不存在的精確日日期。
    """
    import html as _html
    rows = []
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", text or "", re.I | re.S):
        cells = []
        for cell in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", tr, re.I | re.S):
            plain = re.sub(r"<[^>]+>", " ", cell)
            plain = re.sub(r"\s+", " ", _html.unescape(plain)).strip()
            cells.append(plain)
        if len(cells) < 4 or not re.fullmatch(r"[A-Za-z]{3}-\d{2}", cells[0]):
            continue
        try:
            dt = datetime.strptime(cells[0], "%b-%y")
            nums = [float(cells[i].replace(",", "").replace("$", "")) for i in range(1, 4)]
        except (TypeError, ValueError):
            continue
        rows.append({
            "period": dt.strftime("%Y-%m"),
            "label": cells[0],
            "debit_million": nums[0],
            "cash_credit_million": nums[1],
            "margin_credit_million": nums[2],
        })
    rows.sort(key=lambda row: row["period"])
    if not rows:
        raise ValueError("FINRA margin statistics table not found")
    return rows


def _parse_finra_margin_xlsx(content):
    """Official monthly history since Jan 1997; pre-2010 credits were combined."""
    from io import BytesIO
    from math import isfinite
    from openpyxl import load_workbook

    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    rows = {}
    try:
        sheet = workbook.active
        values = sheet.iter_rows(values_only=True)
        header = next(values, ())
        if len(header) < 2 or header[0] != "Year-Month" or not str(header[1]).startswith("Debit Balances"):
            raise ValueError("FINRA history columns changed")
        for cells in values:
            period = cells[0]
            if not isinstance(period, str) or not re.fullmatch(r"\d{4}-\d{2}", period):
                continue
            dt = datetime.strptime(period, "%Y-%m")
            debit = float(cells[1])
            if not isfinite(debit) or debit <= 0:
                raise ValueError("Invalid FINRA debit balance")
            rows[period] = {"period": period, "label": dt.strftime("%b-%y"),
                            "debit_million": debit}
    finally:
        workbook.close()
    if not rows or min(rows) != "1997-01":
        raise ValueError("FINRA full history must start in January 1997")
    ordered = [rows[key] for key in sorted(rows)]
    months = [int(row["period"][:4]) * 12 + int(row["period"][5:]) for row in ordered]
    if any(b - a != 1 for a, b in zip(months, months[1:])):
        raise ValueError("FINRA history has missing months")
    return ordered


def _finra_margin_payload_from_rows(rows):
    """把月列編成首頁用的 FINRA payload。"""
    rows = [row for row in rows if row and row.get("period") and row.get("debit_million") is not None]
    rows.sort(key=lambda row: row["period"])
    if not rows:
        return {}
    latest = rows[-1]
    previous = rows[-2] if len(rows) >= 2 else None
    latest_dt = datetime.strptime(latest["period"], "%Y-%m")
    year_ago_period = "%04d-%02d" % (latest_dt.year - 1, latest_dt.month)
    year_ago = next((row for row in rows if row["period"] == year_ago_period), None)

    def pct_change(current, prior):
        try:
            return round((float(current) / float(prior) - 1) * 100, 2) if float(prior) else None
        except (TypeError, ValueError, ZeroDivisionError):
            return None

    debits = [float(row["debit_million"]) for row in rows if row.get("debit_million") is not None]
    high = max(debits) if debits else None
    return {
        "source": "FINRA Rule 4521(d) Margin Statistics",
        "unit": "USD millions",
        "latest": latest,
        "mom_pct": pct_change(latest.get("debit_million"),
                              previous.get("debit_million") if previous else None),
        "yoy_pct": pct_change(latest.get("debit_million"),
                              year_ago.get("debit_million") if year_ago else None),
        "distance_from_high_pct": pct_change(latest.get("debit_million"), high),
        "history_schema": 2,
        "history": rows,
        "fetched_at": _utcnow().strftime("%Y-%m-%d %H:%M UTC"),
    }


def _finra_margin_statistics_raw():
    """FINRA Rule 4521(d) 客戶融資餘額；官網通常於次月第三週更新。

    網頁與 Excel 分開抓：一邊失敗仍可用另一邊。兩邊都失敗才拋錯，
    讓呼叫端沿用 cache／seed，而不是把成功版本清掉。
    """
    recent, historical = [], []
    try:
        response = requests.get(FINRA_MARGIN_URL, headers=HEADERS, timeout=30)
        response.raise_for_status()
        recent = _parse_finra_margin_html(response.text)
    except Exception:
        recent = []
    try:
        history_response = requests.get(FINRA_MARGIN_HISTORY_URL, headers=HEADERS, timeout=30)
        history_response.raise_for_status()
        historical = _parse_finra_margin_xlsx(history_response.content)
    except Exception:
        historical = []
    if not recent and not historical:
        raise RuntimeError("FINRA margin statistics unavailable")
    # The webpage can be updated before the workbook; prefer it for overlapping months.
    by_period = {row["period"]: row for row in historical}
    by_period.update({row["period"]: row for row in recent})
    return _finra_margin_payload_from_rows([by_period[key] for key in sorted(by_period)])


def _finra_margin_row_from_any(item):
    """接受 seed 列 [period, debit, cash, margin] 或 cache 物件列。"""
    if isinstance(item, dict):
        period = str(item.get("period") or item.get("month") or "")
        debit = item.get("debit_million", item.get("debit_balances"))
        cash = item.get("cash_credit_million", item.get("free_credit_cash"))
        margin = item.get("margin_credit_million", item.get("free_credit_margin"))
    elif isinstance(item, (list, tuple)) and item:
        period = str(item[0] or "")
        debit = item[1] if len(item) > 1 else None
        cash = item[2] if len(item) > 2 else None
        margin = item[3] if len(item) > 3 else None
    else:
        return None
    if not re.fullmatch(r"\d{4}-\d{2}", period):
        return None
    try:
        debit = float(debit)
    except (TypeError, ValueError):
        return None
    dt = datetime.strptime(period, "%Y-%m")
    row = {"period": period, "label": dt.strftime("%b-%y"), "debit_million": debit}
    try:
        if cash is not None:
            row["cash_credit_million"] = float(cash)
    except (TypeError, ValueError):
        pass
    try:
        if margin is not None:
            row["margin_credit_million"] = float(margin)
    except (TypeError, ValueError):
        pass
    return row


def _finra_margin_rows_from_data(data):
    rows = []
    for item in (data or {}).get("history") or []:
        row = _finra_margin_row_from_any(item)
        if row:
            rows.append(row)
    latest = _finra_margin_row_from_any((data or {}).get("latest"))
    if latest:
        rows.append(latest)
    by_period = {row["period"]: row for row in rows}
    return [by_period[key] for key in sorted(by_period)]


def _finra_margin_usable(data):
    latest = (data or {}).get("latest") or {}
    history = (data or {}).get("history") or []
    debit = latest.get("debit_million", latest.get("debit_balances"))
    period = latest.get("period") or latest.get("month")
    return bool(period and debit is not None and history)


def _finra_merge_seed_history(live):
    """即時列蓋過 seed；HTML 只有近月時仍能畫 1997 年起的完整歷史。"""
    merged = {}
    for row in _finra_margin_rows_from_data(_load_finra_margin_seed()):
        merged[row["period"]] = row
    for row in _finra_margin_rows_from_data(live):
        merged[row["period"]] = row
    payload = _finra_margin_payload_from_rows([merged[key] for key in sorted(merged)])
    if live:
        payload["live_months"] = len(_finra_margin_rows_from_data(live))
    return payload


def _load_finra_margin_seed():
    """部署包內建的最近成功 FINRA 歷史；冷啟動與 Zeabur 抓取失敗時使用。"""
    path = FINRA_MARGIN_SEED_FILE
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    if _FINRA_SEED_MEMO["mtime"] == mtime and _FINRA_SEED_MEMO["data"] is not None:
        return _FINRA_SEED_MEMO["data"]
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
    except Exception:
        raw = {}
    payload = _finra_margin_payload_from_rows(_finra_margin_rows_from_data(raw))
    if payload:
        payload["data_source"] = "seed"
        payload["seeded_at"] = (raw or {}).get("seeded_at")
    _FINRA_SEED_MEMO["mtime"] = mtime
    _FINRA_SEED_MEMO["data"] = payload
    return payload


def _finra_margin_refresh_due(data):
    if not _finra_margin_usable(data):
        return True
    try:
        fetched = datetime.strptime(data.get("fetched_at"), "%Y-%m-%d %H:%M UTC").replace(
            tzinfo=timezone.utc)
        return (_utcnow() - fetched).total_seconds() >= FINRA_MARGIN_REFRESH_HOURS * 3600
    except (TypeError, ValueError):
        return True


def _finra_margin_view(data, data_source, stale):
    view = dict(data or {})
    view["data_source"] = data_source
    view["using_last_success"] = bool(stale or data_source == "seed")
    return view


def _cached_finra_margin_payload():
    cached = _load_cache(FINRA_MARGIN_CACHE_FILE, None) or {}
    if _finra_margin_usable(cached):
        return cached
    nested = (_load_cache(FED_POLICY_CACHE_FILE, None) or {}).get("margin_debt") or {}
    if _finra_margin_usable(nested):
        return nested
    return {}


def _refresh_finra_margin_cache():
    """背景更新：成功才覆寫 cache，失敗不清空既有成功版本。"""
    started = time.perf_counter()
    old = _cached_finra_margin_payload()
    try:
        live = _finra_margin_statistics_raw()
        data = _finra_merge_seed_history(live)
        err = ""
    except Exception as exc:
        data, err = None, "%s:%s" % (type(exc).__name__, exc)
    if _finra_margin_usable(data):
        data["fetched_at"] = _utcnow().strftime("%Y-%m-%d %H:%M UTC")
        data["data_source"] = "live"
        _save_cache(FINRA_MARGIN_CACHE_FILE, data)
        period = (data.get("latest") or {}).get("period")
        _record_update("FINRA margin debt", period, "success", started, "")
        MACRO_STATE["finra_margin_date"] = period or "—"
        return data
    # Zeabur／解析失敗時保留上次成功 cache；不要標成「官方沒公布」。
    _record_update("FINRA margin debt", (old.get("latest") or {}).get("period"),
                   "parse_failed", started, err or "empty")
    return old


def _kick_finra_margin_refresh():
    if (os.environ.get("ENABLE_DAILY_UPDATE") or "1") == "0":
        return
    global _FINRA_REFRESH_THREAD
    with _FINRA_REFRESH_LOCK:
        thread = _FINRA_REFRESH_THREAD
        if thread is not None and thread.is_alive():
            return
        thread = threading.Thread(target=_refresh_finra_margin_cache,
                                  name="finra-margin", daemon=True)
        _FINRA_REFRESH_THREAD = thread
        thread.start()


def get_finra_margin_debt():
    """讀取順序：成功 cache → 背景更新 → 失敗仍用 cache → 再不行用 seed。

    首頁請求不連網。TTL 過了只在背景重抓；成功才覆寫，失敗不清空。
    """
    cached = _cached_finra_margin_payload()
    if _finra_margin_usable(cached):
        stale = _finra_margin_refresh_due(cached)
        if stale:
            _kick_finra_margin_refresh()
        return _finra_margin_view(cached, "cache", stale)
    _kick_finra_margin_refresh()
    seed = _load_finra_margin_seed()
    if _finra_margin_usable(seed):
        return _finra_margin_view(seed, "seed", True)
    return {}


def _finra_margin_fold_html(margin_debt):
    """只要有可用 FINRA 資料就渲染卡片；seed／舊 cache 加沿用文案。"""
    import html as _h
    latest = (margin_debt or {}).get("latest") or {}
    history = (margin_debt or {}).get("history") or []
    debit = latest.get("debit_million", latest.get("debit_balances"))
    period = latest.get("period") or latest.get("month")
    if period is None or debit is None or not history:
        return ""

    def bi(zh, en):
        return ('<span class="q-zh">%s</span><span class="q-en" style="display:none">%s</span>'
                % (zh, en))

    def zh_usd_millions(value):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return "—"
        sign = "−" if value < 0 else ""
        value = abs(value)
        if value >= 1e6:
            text, unit = "%.2f" % (value / 1e6), "兆美元"
        else:
            text, unit = "%.1f" % (value / 100), "億美元"
        return sign + text.rstrip("0").rstrip(".") + unit

    def pct_signed(value):
        try:
            return "%+.2f%%" % float(value)
        except (TypeError, ValueError):
            return "—"

    margin_chart_data = _h.escape(json.dumps(
        [[row.get("period"), row.get("debit_million")] for row in history
         if row.get("period") and row.get("debit_million") is not None],
        ensure_ascii=False, separators=(",", ":")), quote=True)
    margin_value = float(debit)
    margin_period = _h.escape(str(period or "—"))
    margin_main_zh = zh_usd_millions(margin_value)
    margin_main_en = "$%.2fT" % (margin_value / 1e6)
    high_text = pct_signed(margin_debt.get("distance_from_high_pct"))
    fallback = ""
    if margin_debt.get("using_last_success"):
        fallback = (
            '<p class="margin-debt-fallback">'
            + bi("資料暫時沿用最近成功版本",
                 "Temporarily using the last successful version")
            + "</p>")
    source = _h.escape(str(margin_debt.get("data_source") or ""))
    return (
        '<details class="fed-policy-fold margin-debt-fold" data-finra-source="'
        + source + '"><summary>'
        + bi("美股融資水位<small>FINRA・" + margin_main_zh + "・" + margin_period + "</small>",
             "US margin debt<small>FINRA · " + margin_main_en + " · " + margin_period + "</small>")
        + '</summary><div class="margin-debt-wrap"><div class="margin-debt-kpis">'
        + '<div><small>' + bi("融資餘額", "Margin debt") + '</small><b>'
        + bi(margin_main_zh, margin_main_en) + '</b></div>'
        + '<div><small>' + bi("月增減", "MoM") + '</small><b>'
        + pct_signed(margin_debt.get("mom_pct")) + '</b></div>'
        + '<div><small>' + bi("年增減", "YoY") + '</small><b>'
        + pct_signed(margin_debt.get("yoy_pct")) + '</b></div>'
        + '<div><small>' + bi("距歷史高點", "From all-time high") + '</small><b>'
        + high_text + '</b></div></div>'
        + fallback
        + '<div class="liquidity-periods" role="group" aria-label="Margin debt period">'
        + ''.join('<button type="button" data-margin-months="%d" aria-pressed="%s" class="%s">%s</button>'
                  % (months, "true" if months == 0 else "false", "on" if months == 0 else "", label)
                  for months, label in [(12, "1Y"), (36, "3Y"), (60, "5Y"), (0, "ALL")])
        + '</div>'
        + '<div id="marginDebtChart" data-series="' + margin_chart_data + '"></div>'
        + '<p class="margin-debt-note">' + bi(
            "完整歷史自 1997 年 1 月起；距歷史高點＝（最新餘額／全歷史最高餘額－1）×100%，不隨圖表區間切換。2010 年 2 月起統一彙整會員資料。定義：FINRA Rule 4521(d) 客戶證券融資帳戶的借方餘額合計。FINRA 為月資料，通常在次月第三週公布；絕對金額會隨市場規模長期成長，應搭配月增、年增與市場趨勢判讀，不能單獨當作買賣訊號。",
            "History starts in January 1997. From all-time high = (latest / full-history maximum − 1) × 100%, independent of the chart period. Reporting was consolidated across member firms in February 2010. Definition: aggregate debit balances in customers’ securities margin accounts under FINRA Rule 4521(d). FINRA publishes monthly, generally in the third week of the following month. The nominal balance tends to grow with market size, so read it with MoM/YoY changes and market trend rather than as a standalone signal.")
        + '</p></div></details>')


def _fiscal_tga_raw():
    """Daily Treasury Statement 的 TGA 收盤水位，單位百萬美元。

    Fiscal Data 目前把這一列的數值放在 open_today_bal；account_type 已明確標示
    Closing Balance，因此依官方欄位內容取值，避免誤拿整張表其他帳戶。
    """
    r = requests.get(
        FISCAL_DATA_API + "/v1/accounting/dts/operating_cash_balance",
        params={
            "filter": "account_type:eq:Treasury General Account (TGA) Closing Balance",
            "sort": "-record_date", "page[size]": 400,
        }, headers=HEADERS, timeout=25)
    r.raise_for_status()
    rows = []
    for item in r.json().get("data", []):
        raw = item.get("close_today_bal")
        if raw in (None, "", "null"):
            raw = item.get("open_today_bal")
        try:
            rows.append((str(item.get("record_date") or "")[:10], float(raw)))
        except (TypeError, ValueError):
            continue
    return sorted(set(rows))


def _nyfed_effr_raw():
    """紐約聯準銀行每日 EFFR；比 FRED 轉載通常早一個資料日。"""
    r = requests.get(NYFED_EFFR_API, headers=HEADERS, timeout=25)
    r.raise_for_status()
    rows = []
    for item in r.json().get("refRates", []):
        try:
            rows.append((str(item.get("effectiveDate") or "")[:10],
                         float(item.get("percentRate"))))
        except (TypeError, ValueError):
            continue
    return sorted(set(rows))


def _nyfed_sofr_raw():
    """SOFR effective dates, not publication dates; official NY Fed JSON API."""
    r = requests.get("https://markets.newyorkfed.org/api/rates/secured/sofr/last/90.json",
                     headers=HEADERS, timeout=(5, 20))
    r.raise_for_status()
    rows = []
    for item in r.json().get("refRates", []):
        try:
            date = str(item.get("effectiveDate") or "")
            datetime.strptime(date, "%Y-%m-%d")
            value = float(item["percentRate"])
            if math.isfinite(value) and item.get("type") == "SOFR":
                rows.append((date, value))
        except (KeyError, TypeError, ValueError):
            continue
    if not rows:
        raise ValueError("NY Fed returned no SOFR observations")
    return sorted(dict(rows).items())


def _funding_snapshot(series, nyfed_sofr=None, previous=None):
    """Exact-date rates and matched H.4.1 week averages, all amounts in USD million.

    WDTGAL is a Wednesday level; WTREGEN and WRESBAL are week averages.
    Never substitute daily Treasury cash or Wednesday levels into this comparison.
    """
    def clean(rows):
        result = {}
        for date, raw in rows or []:
            try:
                datetime.strptime(date, "%Y-%m-%d")
                value = float(raw)
                if math.isfinite(value):
                    result[date] = value
            except (TypeError, ValueError):
                continue
        return result

    sofr = clean(series.get("SOFR"))
    ny = clean(nyfed_sofr)
    sofr.update(ny)  # NY Fed is the originator; FRED is the dated fallback.
    iorb = clean(series.get("IORB"))
    spreads = [{"date": d, "sofr_pct": sofr[d], "iorb_pct": iorb[d],
                "spread_bp": round((sofr[d] - iorb[d]) * 100, 4),
                "sofr_source": "NY Fed API" if d in ny else "FRED SOFR"}
               for d in sorted(sofr.keys() & iorb.keys())][-90:]
    result = {"schema": 1, "spread": {}, "tga_reserves": {}}
    if spreads:
        last = spreads[-1]
        recent = spreads[-20:]
        streak = 0
        for row in reversed(spreads):
            if row["spread_bp"] <= 0:
                break
            streak += 1
        result["spread"] = {**last, "history": spreads,
            "mean_20_bp": round(sum(r["spread_bp"] for r in recent) / len(recent), 4),
            "max_20_bp": max(r["spread_bp"] for r in recent),
            "sample_count": len(recent), "positive_observations": streak,
            "latest_sofr_date": max(sofr), "latest_iorb_date": max(iorb),
            "retained": False}
    tga, reserves = clean(series.get("WTREGEN")), clean(series.get("WRESBAL"))
    common = sorted(tga.keys() & reserves.keys())
    if common:
        date = common[-1]
        comparisons = []
        for weeks in (1, 4, 13):
            before = (datetime.strptime(date, "%Y-%m-%d") - timedelta(weeks=weeks)).strftime("%Y-%m-%d")
            if before not in tga or before not in reserves:
                continue
            dt, dr = round(tga[date] - tga[before], 3), round(reserves[date] - reserves[before], 3)
            comparisons.append({"weeks": weeks, "start_date": before, "end_date": date,
                "tga_change_million": dt, "tga_effect_million": -dt,
                "reserves_change_million": dr, "other_effects_million": round(dr + dt, 3)})
        result["tga_reserves"] = {"date": date, "tga_million": tga[date],
            "reserves_million": reserves[date], "basis": "week_average_ending_wednesday",
            "unit": "USD million", "tga_series": "WTREGEN", "reserves_series": "WRESBAL",
            "comparisons": comparisons, "retained": False}
    for key in ("spread", "tga_reserves"):
        old = (previous or {}).get(key) or {}
        if old and (not result[key] or old.get("date", "") > result[key].get("date", "")):
            result[key] = {**old, "retained": True}
    return result


def _funding_panel_html(data):
    """Cache-only, bilingual funding diagnostics; never infer a crisis threshold."""
    def bi(zh, en):
        return '<span class="q-zh">%s</span><span class="q-en" style="display:none">%s</span>' % (zh, en)

    def bp(value):
        return "—" if value is None else "%+.2f bp" % value

    def money(value):
        if value is None:
            return "—"
        return bi("%+.2f 億美元" % (value / 100), "%+.2f B USD" % (value / 1000))

    spread, balance = data.get("spread") or {}, data.get("tga_reserves") or {}
    out = ['<details id="fed-funding" class="fed-policy-fold funding-fold" open><summary>',
           bi("美元融資壓力與 TGA 影響", "Dollar funding pressure &amp; TGA effects"),
           '</summary><div class="funding-content"><div class="funding-grid"><div class="funding-card"><h3>SOFR − IORB</h3>',
           '<strong>' + bp(spread.get("spread_bp")) + '</strong><p>',
           bi("共同交易日：", "Matched effective date: ") + html_escape(spread.get("date") or "—"),
           '</p>']
    if spread:
        out += ['<p>SOFR %.2f%% · IORB %.2f%%</p>' % (spread["sofr_pct"], spread["iorb_pct"]),
                '<p>' + bi("近 %s 筆平均／最高：" % spread["sample_count"],
                           "Last %s observations, mean / max: " % spread["sample_count"]),
                bp(spread["mean_20_bp"]) + ' / ' + bp(spread["max_20_bp"]) + '</p>',
                '<p>' + bi("最近連續 %s 筆高於零" % spread["positive_observations"],
                           "%s consecutive available observations above zero" % spread["positive_observations"]) + '</p>']
    else:
        out += ['<p>' + bi("等待同日官方資料，不跨日配對。", "Awaiting matched official observations; no cross-date pairing.") + '</p>']
    if spread.get("retained"):
        out += ['<p>' + bi("來源未取得較新資料，沿用上次結果。", "No newer complete source data; previous result retained.") + '</p>']
    out += ['</div><div class="funding-card"><h3>' + bi("TGA 對準備金的機械性影響", "Mechanical TGA effect on reserves") + '</h3><strong>−ΔTGA</strong><p>',
            bi("TGA 上升抽離準備金；下降則補回，前提是其他項目不變。", "A rising TGA drains reserves; a falling TGA adds them, all else equal."),
            '</p><p>' + bi("同週平均截至：", "Matched week averages through: ") + html_escape(balance.get("date") or "—") + '</p><p>',
            bi("WTREGEN 與 WRESBAL；單位百萬美元。未混用每日或週三單日值。", "WTREGEN and WRESBAL, USD million. Daily and Wednesday-level observations are excluded."), '</p>']
    if balance.get("retained"):
        out += ['<p>' + bi("來源未取得較新資料，沿用上次結果。", "No newer complete source data; previous result retained.") + '</p>']
    out += ['</div></div><div class="funding-table-wrap"><table class="funding-table"><caption>',
            bi("同期間變化：理論貢獻與實際結果", "Matched-period changes: mechanical contribution and actual outcome"),
            '</caption><thead><tr>']
    for zh, en in [("期間", "Period"), ("TGA 影響 −ΔTGA", "TGA effect −ΔTGA"),
                   ("準備金實際變動", "Actual reserve change"), ("其餘項目合計", "Other effects combined")]:
        out += ['<th scope="col">' + bi(zh, en) + '</th>']
    out += ['</tr></thead><tbody>']
    for row in balance.get("comparisons") or []:
        out += ['<tr><th scope="row">' + bi("%s週" % row["weeks"], "%sW" % row["weeks"]),
                '<small>%s → %s</small></th>' % (html_escape(row["start_date"]), html_escape(row["end_date"]))]
        for key in ("tga_effect_million", "reserves_change_million", "other_effects_million"):
            out += ['<td>' + money(row[key]) + '</td>']
        out += ['</tr>']
    if not balance.get("comparisons"):
        out += ['<tr><td colspan="4">' + bi("尚無完整同期間比較資料", "No complete matched-period comparisons available") + '</td></tr>']
    out += ['</tbody></table></div><p class="policy-note">',
            bi("其餘項目＝準備金實際變動＋ΔTGA，包含 Fed 資產、逆回購、現金及其他負債的淨影響，並非單一原因。利差須比較平日基準、月底效應與持續性；沒有通用的 3／5 bp 危機線。",
               "Other effects = actual reserve change + ΔTGA, including Fed assets, reverse repos, currency and other liabilities. Compare spreads with normal days, reporting dates and persistence; 3/5 bp are not universal crisis thresholds."),
            '</p><details><summary>' + bi("近期利差與資料來源", "Recent spreads &amp; data sources") + '</summary><div class="funding-table-wrap"><table class="funding-table"><thead><tr><th>',
            bi("交易日", "Effective date"), '</th><th>SOFR</th><th>IORB</th><th>SOFR − IORB</th></tr></thead><tbody>']
    for row in reversed((spread.get("history") or [])[-20:]):
        out += ['<tr><td>%s</td><td>%.2f%%</td><td>%.2f%%</td><td>%s</td></tr>' %
                (html_escape(row["date"]), row["sofr_pct"], row["iorb_pct"], bp(row["spread_bp"]))]
    out += ['</tbody></table></div><p class="policy-note">',
            bi("每小時由背景更新；SOFR 次一營業日公布，配對較晚的來源可能使最新共同日落後。SOFR 來源：", "Background refresh hourly. SOFR is published the next business day; source lags can delay the latest matched date. SOFR source: "),
            html_escape(spread.get("sofr_source") or "—"), ' · ',
            ' · '.join('<a href="%s" target="_blank" rel="noopener noreferrer">%s</a>' % (url, label)
                       for url, label in [("https://markets.newyorkfed.org/static/docs/markets-api.html", "NY Fed API"),
                                          ("https://fred.stlouisfed.org/series/IORB", "IORB"),
                                          ("https://fred.stlouisfed.org/series/WTREGEN", "WTREGEN"),
                                          ("https://fred.stlouisfed.org/series/WRESBAL", "WRESBAL")]),
            '</p></details></div></details>']
    return ''.join(out)


def _fiscal_auctions_raw():
    """未來 14 日美國國債標售；只讀官方已公告資料。"""
    et_today = (_utcnow() - timedelta(hours=_et_offset_hours(_utcnow()))).date()
    end = et_today + timedelta(days=14)
    fields = ("record_date,cusip,security_type,security_term,auction_date,issue_date,"
              "offering_amt,total_accepted,bid_to_cover_ratio,high_yield")
    r = requests.get(
        FISCAL_DATA_API + "/v1/accounting/od/auctions_query",
        params={"fields": fields,
                "filter": "auction_date:gte:%s,auction_date:lte:%s" % (et_today, end),
                "sort": "auction_date", "page[size]": 100},
        headers=HEADERS, timeout=25)
    r.raise_for_status()
    seen, rows = set(), []
    for item in r.json().get("data", []):
        key = (item.get("cusip"), item.get("auction_date"))
        if key in seen:
            continue
        seen.add(key)
        try:
            amount = float(item.get("offering_amt") or 0) / 1e9
        except (TypeError, ValueError):
            amount = 0
        rows.append({"auction_date": str(item.get("auction_date") or "")[:10],
                     "issue_date": str(item.get("issue_date") or "")[:10],
                     "type": str(item.get("security_type") or ""),
                     "term": str(item.get("security_term") or ""),
                     "offering_bn": round(amount, 1)})
    return rows


def _fiscal_debt_burden_raw():
    """美國債務與財政負擔；全部來自 Fiscal Data 官方 API。

    毛利息與收入都取 MTS Table 7 的同一財政年度累計欄位，避免用年度利息
    除以月度收入。平均利率是所有付息債務的加權平均，不是聯邦基金利率。
    """
    def get_rows(path, params):
        response = requests.get(FISCAL_DATA_API + path, params=params,
                                headers=HEADERS, timeout=30)
        response.raise_for_status()
        return response.json().get("data", [])

    debt_rows = get_rows("/v2/accounting/od/debt_to_penny",
                         {"sort": "-record_date", "page[size]": 370})
    rate_rows = get_rows("/v2/accounting/od/avg_interest_rates",
                         {"filter": "security_desc:eq:Total Interest-bearing Debt",
                          "sort": "-record_date", "page[size]": 100})
    receipt_rows = get_rows("/v1/accounting/mts/mts_table_7",
                            {"filter": "classification_desc:eq:Total--Receipts This Year",
                             "sort": "-record_date", "page[size]": 100})
    interest_rows = get_rows("/v1/accounting/mts/mts_table_7",
                             {"filter": "classification_desc:eq:Interest on Treasury Debt Securities (Gross)",
                              "sort": "-record_date", "page[size]": 100})
    debt = debt_rows[0] if debt_rows else {}
    avg_rate = rate_rows[0] if rate_rows else {}
    receipts = receipt_rows[0] if receipt_rows else {}
    interest = interest_rows[0] if interest_rows else {}

    def value(row, key):
        try:
            return float(row.get(key))
        except (TypeError, ValueError):
            return None

    total = value(debt, "tot_pub_debt_out_amt")
    rate = value(avg_rate, "avg_interest_rate_amt")
    revenue = value(receipts, "current_fytd_rcpt_outly_amt")
    gross_interest = value(interest, "current_fytd_rcpt_outly_amt")
    fiscal_year = str(interest.get("record_fiscal_year") or receipts.get("record_fiscal_year") or "")

    def sorted_rows(rows):
        return sorted(rows, key=lambda row: str(row.get("record_date") or "")[:10])

    def debt_at_or_before(rows, date_text):
        found = None
        for row in sorted_rows(rows):
            if str(row.get("record_date") or "")[:10] > date_text:
                break
            candidate = value(row, "tot_pub_debt_out_amt")
            if candidate is not None:
                found = candidate
        return found

    # 使用本財政年度內的已公布月份。MTS是累計值，折線因此清楚呈現財年內
    # 的實際累計路徑；平均利率與總債務的年化粗估則為各期存量快照。
    try:
        fiscal_start = "%04d-10-01" % (int(fiscal_year) - 1)
    except (TypeError, ValueError):
        fiscal_start = ""
    def fy_rows(rows):
        return [row for row in sorted_rows(rows)
                if (str(row.get("record_fiscal_year") or "") == fiscal_year or
                    (not row.get("record_fiscal_year") and
                     str(row.get("record_date") or "")[:10] >= fiscal_start))]
    rates = fy_rows(rate_rows)
    receipts_by_date = {str(row.get("record_date") or "")[:10]: value(row, "current_fytd_rcpt_outly_amt")
                        for row in fy_rows(receipt_rows)}
    interest_by_date = {str(row.get("record_date") or "")[:10]: value(row, "current_fytd_rcpt_outly_amt")
                        for row in fy_rows(interest_rows)}
    history = {"avg_rate": [], "annualized_cost": [], "gross_interest": [],
               "revenue": [], "interest_share": []}
    for row in rates:
        date_text, period_rate = str(row.get("record_date") or "")[:10], value(row, "avg_interest_rate_amt")
        period_debt = debt_at_or_before(debt_rows, date_text)
        if period_rate is not None:
            history["avg_rate"].append((date_text, period_rate))
        if period_rate is not None and period_debt is not None:
            history["annualized_cost"].append((date_text, round(period_debt * period_rate / 100, 2)))
    for date_text in sorted(set(receipts_by_date) & set(interest_by_date)):
        period_revenue, period_interest = receipts_by_date[date_text], interest_by_date[date_text]
        if period_interest is not None:
            history["gross_interest"].append((date_text, period_interest))
        if period_revenue is not None:
            history["revenue"].append((date_text, period_revenue))
        if period_interest is not None and period_revenue:
            history["interest_share"].append((date_text, round(period_interest / period_revenue * 100, 3)))
    return {
        "debt": {
            "date": str(debt.get("record_date") or "")[:10],
            "total": total,
            "held_public": value(debt, "debt_held_public_amt"),
            "intragov": value(debt, "intragov_hold_amt"),
        },
        "interest": {
            "date": str(interest.get("record_date") or receipts.get("record_date") or "")[:10],
            "fiscal_year": fiscal_year,
            "gross_fytd": gross_interest,
            "revenue_fytd": revenue,
            "revenue_share_pct": (round(gross_interest / revenue * 100, 1)
                                  if gross_interest is not None and revenue else None),
            "avg_rate_pct": rate,
            "annualized_cost_estimate": (total * rate / 100
                                         if total is not None and rate is not None else None),
            "avg_rate_date": str(avg_rate.get("record_date") or "")[:10],
        },
        "history": history,
    }


def _fomc_calendar_raw():
    """由聯準會官方行事曆找下一場已排定 FOMC 會議。"""
    import html as _html
    r = requests.get(FOMC_CALENDAR_URL, headers=HEADERS, timeout=25)
    r.raise_for_status()
    body = r.text
    et_today = (_utcnow() - timedelta(hours=_et_offset_hours(_utcnow()))).date()
    months = {name: i for i, name in enumerate(
        ("January", "February", "March", "April", "May", "June",
         "July", "August", "September", "October", "November", "December"), 1)}
    meetings = []
    for year in (et_today.year, et_today.year + 1):
        marker = re.search(r">%d FOMC Meetings<" % year, body)
        if not marker:
            continue
        block = body[marker.start():]
        nxt = re.search(r">%d FOMC Meetings<" % (year - 1), block[1:])
        if nxt:
            block = block[:nxt.start() + 1]
        for chunk in re.split(r'row fomc-meeting[^>]*>', block)[1:]:
            month_m = re.search(r'fomc-meeting__month[^>]*>\s*<strong>([^<]+)', chunk)
            date_m = re.search(r'fomc-meeting__date[^>]*>(.*?)</div>', chunk, re.S)
            if not month_m or not date_m:
                continue
            month = months.get(_html.unescape(month_m.group(1)).strip())
            days = re.findall(r"\d{1,2}", re.sub(r"<[^>]+>", "", date_m.group(1)))
            if not month or not days:
                continue
            try:
                start_day, end_day = int(days[0]), int(days[-1])
                start_date = datetime(year, month, start_day).date()
                decision_date = datetime(year, month, end_day).date()
            except ValueError:
                continue
            meetings.append({"start_date": str(start_date), "decision_date": str(decision_date),
                             "label": "%s %s" % (month_m.group(1).strip(),
                                                   re.sub(r"<[^>]+>", "", date_m.group(1)).strip())})
    return next((row for row in sorted(meetings, key=lambda x: x["decision_date"])
                 if row["decision_date"] >= str(et_today)), {})


def _series_change(rows, periods):
    if len(rows) <= periods:
        return None
    return round(rows[-1][1] - rows[-1 - periods][1], 3)


def _liquidity_history(series):
    """用 H.4.1 的每週日期建立可比的三年流動性序列。

    WALCL、WSHOSHO、WDTGAL、WRESBAL 原單位為百萬美元；
    RRPONTSYD 原單位為十億美元，先乘 1,000 統一成百萬美元。
    淨流動性以 WALCL 每週觀察日為主，TGA 與 RRP 取當日或當日以前
    最近一筆，避免把未來數值倒填到過去。
    """
    def normalized(key, multiplier=1):
        return [(str(d)[:10], round(float(v) * multiplier, 3))
                for d, v in (series.get(key) or []) if d and v is not None]

    raw = {
        "securities": normalized("WSHOSHO"),
        "total_assets": normalized("WALCL"),
        "tga": normalized("WDTGAL"),
        "on_rrp": normalized("RRPONTSYD", 1000),
        "bank_reserves": normalized("WRESBAL"),
    }

    def last_at_or_before(rows, date_text):
        found = None
        for date, value in rows:
            if date > date_text:
                break
            found = value
        return found

    net = []
    for date, assets in raw["total_assets"]:
        tga = last_at_or_before(raw["tga"], date)
        rrp = last_at_or_before(raw["on_rrp"], date)
        if tga is not None and rrp is not None:
            net.append((date, round(assets - tga - rrp, 3)))
    raw["net_liquidity"] = net
    return {key: rows[-160:] for key, rows in raw.items()}


def _fed_policy_refresh_due(data):
    if (not data or (data.get("funding") or {}).get("schema") != 1
            or (data.get("leverage_watch") or {}).get("schema") != 2):
        return True
    try:
        fetched = datetime.strptime(data.get("fetched_at"), "%Y-%m-%d %H:%M UTC").replace(tzinfo=timezone.utc)
        return (_utcnow() - fetched).total_seconds() >= FED_POLICY_REFRESH_HOURS * 3600
    except (TypeError, ValueError):
        return True


def _fed_treasury_policy_data(force=False):
    """首頁用聯準會與財政部快照。只在背景排程更新，首頁本身不連網。"""
    old = _load_cache(FED_POLICY_CACHE_FILE, None) or {}
    if not force and not _fed_policy_refresh_due(old):
        return old
    started = time.perf_counter()
    series = {}
    errors = []
    margin_cached = old.get("margin_debt") or _load_cache(FINRA_MARGIN_CACHE_FILE, None) or {}
    if not _finra_margin_usable(margin_cached):
        margin_cached = _cached_finra_margin_payload()
    try:
        margin_fetched = datetime.strptime(
            str(margin_cached.get("fetched_at") or ""), "%Y-%m-%d %H:%M UTC"
        ).replace(tzinfo=timezone.utc)
        margin_due = (_utcnow() - margin_fetched).total_seconds() >= FINRA_MARGIN_REFRESH_HOURS * 3600
    except (TypeError, ValueError):
        margin_due = True
    margin_due = margin_due or margin_cached.get("history_schema") != 2
    leverage_mod = _leverage_module()
    with ThreadPoolExecutor(max_workers=12) as ex:
        insider_future = ex.submit(leverage_mod.fetch_insider)
        ndx_pe_future = ex.submit(leverage_mod.fetch_ndx_pe)
        concentration_future = ex.submit(leverage_mod.fetch_concentration)
        odte_future = ex.submit(leverage_mod.fetch_odte, _utcnow().date())
        sofr_future = ex.submit(_nyfed_sofr_raw)
        fred_future = ex.submit(_fred_policy_series_raw)
        effr_future = ex.submit(_nyfed_effr_raw)
        tga_future = ex.submit(_fiscal_tga_raw)
        auction_future = ex.submit(_fiscal_auctions_raw)
        fiscal_future = ex.submit(_fiscal_debt_burden_raw)
        fomc_future = ex.submit(_fomc_calendar_raw)
        margin_future = ex.submit(_refresh_finra_margin_cache) if margin_due else None
        try:
            series = fred_future.result(timeout=55)
        except Exception as exc:
            errors.append("FRED:%s" % type(exc).__name__)
        try:
            sofr_rows = sofr_future.result(timeout=30)
        except Exception as exc:
            sofr_rows = []
            errors.append("NYFed-SOFR:%s" % type(exc).__name__)
        try:
            effr = effr_future.result(timeout=35)
            if effr and (not series.get("DFF") or effr[-1][0] >= series["DFF"][-1][0]):
                series["DFF"] = effr
        except Exception:
            pass  # FRED DFF 是備援；NY Fed 暫時失敗不讓整張政策卡變成失敗。
        try:
            tga_rows = tga_future.result(timeout=35)
            # FRED 歷史資料正常時不覆蓋；只有缺值或明顯較舊時才用 Treasury
            # Daily Statement 備援，讓 TGA 主卡至少能可靠顯示最新已公布值。
            if tga_rows and (not series.get("WDTGAL") or tga_rows[-1][0] >= series["WDTGAL"][-1][0]):
                series["WDTGAL"] = tga_rows
        except Exception as exc:
            errors.append("TGA:%s" % type(exc).__name__)
        try:
            auctions = auction_future.result(timeout=35)
        except Exception as exc:
            auctions, errors = [], errors + ["Auctions:%s" % type(exc).__name__]
        try:
            fiscal_health = fiscal_future.result(timeout=55)
        except Exception as exc:
            fiscal_health, errors = {}, errors + ["FiscalHealth:%s" % type(exc).__name__]
        try:
            fomc = fomc_future.result(timeout=35)
        except Exception as exc:
            fomc, errors = {}, errors + ["FOMC:%s" % type(exc).__name__]
        leverage_sources = {}
        for source_key, future in (("concentration", concentration_future), ("odte", odte_future),
                                   ("insider", insider_future), ("ndx_pe", ndx_pe_future)):
            try:
                leverage_sources[source_key] = future.result(timeout=40)
            except Exception as exc:
                leverage_sources[source_key] = {}
                errors.append("Leverage-%s:%s" % (source_key, type(exc).__name__))
        if margin_future is None:
            margin_debt = margin_cached
        else:
            try:
                live_or_kept = margin_future.result(timeout=35)
                if _finra_margin_usable(live_or_kept):
                    margin_debt = live_or_kept
                else:
                    margin_debt, errors = margin_cached, errors + ["FINRA-Margin:empty"]
            except Exception as exc:
                margin_debt, errors = margin_cached, errors + ["FINRA-Margin:%s" % type(exc).__name__]

    # 分批下載仍可能只缺其中一批；針對首頁必要序列改走單序列官方 CSV 補回。
    # 這一步只在缺值時執行，避免平常增加 FRED 請求數。
    required_fred = ("DFEDTARL", "DFEDTARU", "IORB", "WALCL", "WSHOSHO", "WDTGAL", "RRPONTSYD",
                     "WRESBAL", "WTREGEN", "SOFR", "GFDEGDQ188S", "A191RL1Q225SBEA", "GDP",
                     "M2SL", "NASDAQ100", "BOGZ1LM883164115Q")
    missing_fred = [key for key in required_fred if not series.get(key)]
    if missing_fred:
        with ThreadPoolExecutor(max_workers=4) as ex:
            futures = {key: ex.submit(_fred_series_raw, key, 3) for key in missing_fred}
            for key, future in futures.items():
                try:
                    rows = future.result(timeout=30)
                    if rows:
                        series[key] = rows
                except Exception:
                    errors.append("FRED-%s:fallback" % key)

    def latest(key):
        rows = series.get(key) or []
        return ({"date": rows[-1][0], "value": rows[-1][1]} if rows else {})

    funding = _funding_snapshot(series, sofr_rows, old.get("funding"))
    leverage_margin = margin_debt
    leverage_margin_source = "cache"
    if not _finra_margin_usable(leverage_margin):
        leverage_margin = _load_finra_margin_seed()
        leverage_margin_source = "seed"
    leverage_watch = leverage_mod.build_snapshot(
        series, margin=_finra_margin_view(leverage_margin, leverage_margin_source,
                                         _finra_margin_refresh_due(leverage_margin)),
        concentration=leverage_sources["concentration"], odte=leverage_sources["odte"],
        previous=old.get("leverage_watch"), today=_utcnow().date(),
        insider=leverage_sources["insider"], ndx_pe=leverage_sources["ndx_pe"])
    policy = {key.lower(): latest(key) for key in ("DFF", "DFEDTARL", "DFEDTARU", "IORB")}
    one_year_ago = (_utcnow() - timedelta(days=366)).strftime("%Y-%m-%d")
    policy["history"] = {
        "effr": [row for row in (series.get("DFF") or []) if row[0] >= one_year_ago],
        "iorb": [row for row in (series.get("IORB") or []) if row[0] >= one_year_ago],
    }
    liquidity = {
        "on_rrp": {**latest("RRPONTSYD"), "change_20": _series_change(series.get("RRPONTSYD", []), 20)},
        "repo": {**latest("RPONTSYD"), "change_20": _series_change(series.get("RPONTSYD", []), 20)},
    }
    balance = {}
    for key, name in (("WALCL", "total_assets"), ("WSHOSHO", "securities"),
                      ("TREAST", "treasury_holdings"), ("WSHOMCB", "mbs_holdings"),
                      ("WRESBAL", "bank_reserves")):
        balance[name] = {**latest(key), "change_4w": _series_change(series.get(key, []), 4),
                         "change_13w": _series_change(series.get(key, []), 13)}
    history = _liquidity_history(series)
    net_rows = history.get("net_liquidity") or []
    net_liquidity = ({"date": net_rows[-1][0], "value": net_rows[-1][1],
                      "change_4w": _series_change(net_rows, 4),
                      "change_13w": _series_change(net_rows, 13)} if net_rows else {})
    liquidity["net_liquidity"] = net_liquidity
    debt_to_gdp = {**latest("GFDEGDQ188S"),
                   "change_4q": _series_change(series.get("GFDEGDQ188S", []), 4)}
    fiscal_health["debt_to_gdp"] = debt_to_gdp
    gdp_rows = series.get("A191RL1Q225SBEA", [])
    fiscal_health["real_gdp"] = {
        **latest("A191RL1Q225SBEA"),
        "prior_value": gdp_rows[-2][1] if len(gdp_rows) >= 2 else None,
        "prior_date": gdp_rows[-2][0] if len(gdp_rows) >= 2 else "",
    }
    fiscal_health["nominal_gdp"] = latest("GDP")
    fiscal_history = fiscal_health.setdefault("history", {})
    try:
        fiscal_start = "%04d-10-01" % (int((fiscal_health.get("interest") or {}).get("fiscal_year")) - 1)
    except (TypeError, ValueError):
        fiscal_start = ""
    fiscal_history["debt_gdp"] = [row for row in (series.get("GFDEGDQ188S") or [])
                                   if row[0] >= fiscal_start]
    # FRED GDP 單位是十億美元，圖表內統一轉為美元，以便共用金額格式化。
    fiscal_history["nominal_gdp"] = [(date_text, value * 1e9)
                                      for date_text, value in (series.get("GDP") or [])
                                      if date_text >= fiscal_start]
    fiscal_history["real_gdp_growth"] = [row for row in (series.get("A191RL1Q225SBEA") or [])
                                          if row[0] >= one_year_ago]
    fiscal_health["qt_model"] = {
        "soma_pct_gdp": 1.0, "ten_year_term_premium_bp": 10,
        "source_date": "2022-06-03",
        "source_url": ("https://www.federalreserve.gov/econres/notes/feds-notes/"
                       "substitutability-between-balance-sheet-reductions-and-policy-rate-hikes-"
                       "some-illustrations-and-a-discussion-20220603.html"),
    }
    treasury = {
        "tga": {**latest("WDTGAL"),
                "change_4w": _series_change(series.get("WDTGAL", []), 4),
                "change_13w": _series_change(series.get("WDTGAL", []), 13)},
        "auctions": auctions,
        "next_7d_offering_bn": round(sum(row["offering_bn"] for row in auctions
            if row.get("auction_date") <= str(((_utcnow() - timedelta(hours=_et_offset_hours(_utcnow()))).date()
                                               + timedelta(days=7)))), 1),
    }
    fresh_dates = [x.get("date") for x in (policy.get("dff"), liquidity.get("on_rrp"), treasury.get("tga"))
                   if x and x.get("date")]
    data = {"policy": policy, "liquidity": liquidity, "balance_sheet": balance,
            "treasury": treasury, "fiscal_health": fiscal_health, "next_fomc": fomc,
            "margin_debt": margin_debt, "liquidity_history": history, "funding": funding,
            "leverage_watch": leverage_watch,
            "as_of": max(fresh_dates) if fresh_dates else "",
            "fetched_at": _utcnow().strftime("%Y-%m-%d %H:%M UTC"), "errors": errors}
    # 部分來源失敗時保留前次完整子區塊；不能把正常畫面倒退成空白。
    def has_observation(value):
        if isinstance(value, dict):
            return (value.get("value") is not None or value.get("date") or value.get("decision_date") or
                    any(has_observation(v) for v in value.values()))
        if isinstance(value, list):
            return bool(value)
        return False
    old_fiscal = old.get("fiscal_health") or {}
    for subkey in ("debt", "interest", "debt_to_gdp", "real_gdp", "nominal_gdp", "history"):
        if not has_observation((data.get("fiscal_health") or {}).get(subkey)) and old_fiscal.get(subkey):
            data["fiscal_health"][subkey] = old_fiscal[subkey]
    for key in ("policy", "liquidity", "balance_sheet", "treasury", "fiscal_health",
                "next_fomc", "margin_debt", "liquidity_history"):
        if not has_observation(data.get(key)) and old.get(key):
            data[key] = old[key]
    if any((data.get("policy"), data.get("liquidity"), data.get("balance_sheet"), data.get("treasury"))):
        _save_cache(FED_POLICY_CACHE_FILE, data)
    outcome = "success" if not errors else ("parse_failed" if not old else "source_not_published")
    _record_update("聯準會 FRED＋美國財政部 Fiscal Data＋FINRA Margin Statistics", data.get("as_of"), outcome,
                   started, ", ".join(errors))
    return data or old


def _treasury_yields_raw():
    """美國財政部近三年 Daily Treasury Par Yield Curve Rates。"""
    import xml.etree.ElementTree as ET
    rows = []
    year = datetime.utcnow().year
    for target_year in range(year - 3, year + 1):
        r = requests.get(
            TREASURY_XML,
            params={"data": "daily_treasury_yield_curve", "field_tdr_date_value": target_year},
            headers=HEADERS, timeout=30,
        )
        r.raise_for_status()
        root = ET.fromstring(r.content)
        for entry in root.findall("{http://www.w3.org/2005/Atom}entry"):
            values = {node.tag.split("}")[-1]: (node.text or "").strip()
                      for node in entry.iter()}
            try:
                rows.append((values["NEW_DATE"][:10], float(values["BC_2YEAR"]),
                             float(values["BC_10YEAR"]), float(values["BC_30YEAR"])))
            except (KeyError, TypeError, ValueError):
                continue
    rows.sort()
    cutoff = (datetime.utcnow() - timedelta(days=365 * 3 + 10)).strftime("%Y-%m-%d")
    return [row for row in rows if row[0] >= cutoff]


def _treasury_yields():
    started = time.perf_counter()
    try:
        rows = _treasury_yields_raw()
        latest = rows[-1][0] if rows else ""
        _record_update("美國財政部 Daily Treasury XML", latest,
                       _source_outcome(latest, "us"), started)
        return rows
    except Exception as exc:
        _record_update("美國財政部 Daily Treasury XML", "", "parse_failed", started, exc)
        raise


def _jgb_yields_raw():
    """合併日本財務省歷史檔與當月每日檔，避免月底檔造成整月延遲。"""
    cutoff = (datetime.utcnow() - timedelta(days=365 * 3 + 10)).strftime("%Y-%m-%d")
    merged = {}
    errors = []
    for url, bust_cache in ((JGB_HISTORY_CSV, False), (JGB_DAILY_CSV, True)):
        try:
            params = {"_": int(time.time() // 3600)} if bust_cache else None
            r = requests.get(url, params=params,
                             headers={**HEADERS, "Cache-Control": "no-cache"}, timeout=30)
            r.raise_for_status()
            try:
                text = r.content.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = r.content.decode("cp932", errors="replace")
            reader = csv.DictReader(text.splitlines()[1:])
            for item in reader:
                try:
                    date = datetime.strptime((item.get("Date") or "").strip(), "%Y/%m/%d").strftime("%Y-%m-%d")
                    row = (date, float(item["2Y"]), float(item["10Y"]), float(item["30Y"]))
                except (KeyError, TypeError, ValueError):
                    continue
                if date >= cutoff:
                    merged[date] = row
        except Exception as exc:
            errors.append(exc)
    if not merged and errors:
        raise errors[-1]
    return [merged[date] for date in sorted(merged)]


def _jgb_yields():
    started = time.perf_counter()
    try:
        rows = _jgb_yields_raw()
        latest = rows[-1][0] if rows else ""
        _record_update("日本財務省 JGB 每日檔＋歷史檔", latest,
                       _source_outcome(latest, "jp"), started)
        return rows
    except Exception as exc:
        _record_update("日本財務省 JGB 每日檔＋歷史檔", "", "parse_failed", started, exc)
        raise


def _yield_analysis(treasury):
    history = [{"date": r[0], "us2y": r[1], "us10y": r[2], "us30y": r[3]} for r in treasury]
    if len(history) < 21:
        return history, []
    findings = []
    labels = {"us2y": "2Y", "us10y": "10Y", "us30y": "30Y"}
    for key in labels:
        values = [r[key] for r in history]
        recent, previous = values[-1] - values[-11], values[-11] - values[-21]
        if recent * previous < 0 and abs(recent - previous) >= .12:
            findings.append({"level": "watch", "text": "%s 趨勢反轉：近 10 個交易日轉為%s。" % (labels[key], "上行" if recent > 0 else "下行")})
        if key == "us30y" and len(values) >= 6 and abs(values[-1] - values[-6]) >= .20:
            move = (values[-1] - values[-6]) * 100
            findings.append({"level": "alert", "text": "30Y 五個交易日%s %.0f bp，長端利率變動快速。" % ("上升" if move > 0 else "下降", abs(move))})
    for key in ("us10y", "us30y"):
        values = sorted(r[key] for r in history[:-1])
        lo, hi = values[max(0, int(len(values)*.2)-1)], values[min(len(values)-1, int(len(values)*.8))]
        current = history[-1][key]
        if current > hi:
            findings.append({"level": "alert", "text": "%s %.2f%% 突破近三年關鍵高檔區 %.2f%%。" % (labels[key], current, hi)})
        elif current < lo:
            findings.append({"level": "alert", "text": "%s %.2f%% 跌破近三年關鍵低檔區 %.2f%%。" % (labels[key], current, lo)})
    for name, long_key, short_key in (("10Y－2Y", "us10y", "us2y"), ("30Y－10Y", "us30y", "us10y")):
        current = (history[-1][long_key] - history[-1][short_key]) * 100
        old = (history[-21][long_key] - history[-21][short_key]) * 100
        change = current - old
        if current * old < 0:
            findings.append({"level": "alert", "text": "%s 利差跨越零軸：曲線由%s轉為%s。" % (name, "正斜率" if old > 0 else "倒掛", "正斜率" if current > 0 else "倒掛")})
        elif abs(change) >= 25:
            findings.append({"level": "watch", "text": "%s 近 20 個交易日%s %.0f bp，曲線明顯%s。" % (name, "擴大" if change > 0 else "縮小", abs(change), "陡峭化" if change > 0 else "平坦化／加深倒掛")})
    if not findings:
        findings.append({"level": "normal", "text": "目前未出現設定門檻內的重大反轉、區間突破或曲線急變。"})
    return history, findings[:6]


def _bls_cpi_series():
    """BLS 經季節調整全城市 CPI（CUSR0000SA0），涵蓋至少最近十年。"""
    year = datetime.utcnow().year
    ranges = ((year - 11, year - 6), (year - 5, year))
    rows = {}
    for start, end in ranges:
        r = requests.get(
            "https://api.bls.gov/publicAPI/v2/timeseries/data/CUSR0000SA0",
            params={"startyear": start, "endyear": end}, headers=HEADERS, timeout=25,
        )
        r.raise_for_status()
        payload = r.json()
        if payload.get("status") != "REQUEST_SUCCEEDED":
            continue
        for series in payload.get("Results", {}).get("series", []):
            for item in series.get("data", []):
                period = str(item.get("period") or "")
                if not re.fullmatch(r"M\d{2}", period) or period == "M13":
                    continue
                try:
                    date = "%s-%s-01" % (item["year"], period[1:])
                    rows[date] = float(item["value"])
                except (KeyError, TypeError, ValueError):
                    continue
    return sorted(rows.items())


def _cached_bls_cpi_series():
    """共用 BLS CPI 快取，避免總經頁與績效比較重複請求 BLS。"""
    cached = _load_cache("us_cpi_index_v1.json", 24)
    if cached is not None:
        return [(str(date), float(value)) for date, value in cached]
    rows = _bls_cpi_series()
    if rows:
        _save_cache("us_cpi_index_v1.json", rows)
    return rows


def _us_cpi_for_years(years):
    """各年度 CPI：12 月對前一年 12 月；未完年度用最新月份。"""
    rows = _cached_bls_cpi_series()
    by_date = {date: value for date, value in rows}
    answer = {}
    for year in years:
        candidates = [(date, value) for date, value in rows
                      if date.startswith("%04d-" % year)]
        base = by_date.get("%04d-12-01" % (year - 1))
        if not candidates or not base:
            continue
        date, value = candidates[-1]
        month = int(date[5:7])
        answer[str(year)] = {
            "value": round((value / base - 1) * 100, 2),
            "period": date[:7],
            "full_year": month == 12,
        }
    return answer


_US_CPI_BROAD_FALLBACK = {
    "2016-06-01": 240.222,
    "2021-06-01": 270.654,
    "2025-06-01": 321.435,
    "2025-12-01": 326.031,
    "2026-06-01": 332.568,
}
_US_HPI_BROAD_FALLBACK = {
    "2016-06-01": 226.57,
    "2021-06-01": 336.42,
    "2025-06-01": 432.56,
    "2025-12-01": 439.97,
    "2026-06-01": 442.53,
}


def _cached_us_hpi_series():
    """FHFA Purchase-Only HPI；24h 快取，失敗時沿用舊快取與部署錨點。"""
    cached = _load_cache("us_hpi_index_v1.json", 24)
    if cached is not None:
        return [(str(date), float(value)) for date, value in cached]
    rows = []
    try:
        rows = _fred_series_raw("HPIPONM226S", years=12)
        if rows:
            _save_cache("us_hpi_index_v1.json", rows)
    except Exception:
        stale = _load_cache("us_hpi_index_v1.json", None)
        if stale:
            rows = [(str(date), float(value)) for date, value in stale]
    merged = {str(date): float(value) for date, value in rows}
    for date, value in _US_HPI_BROAD_FALLBACK.items():
        merged.setdefault(date, value)
    return sorted(merged.items())


def _us_broad_inflation_data(cpi_rows):
    cpi = {str(date): float(value) for date, value in (cpi_rows or [])}
    for date, value in _US_CPI_BROAD_FALLBACK.items():
        cpi.setdefault(date, value)
    housing = {str(date): float(value) for date, value in _cached_us_hpi_series()}
    common = sorted(set(cpi) & set(housing))
    if not common:
        return None
    latest = common[-1]
    latest_dt = datetime.strptime(latest, "%Y-%m-%d")
    periods = []

    def add(label, base):
        if base not in cpi or base not in housing:
            return
        cpi_rate = (cpi[latest] / cpi[base] - 1.0) * 100.0
        housing_rate = (housing[latest] / housing[base] - 1.0) * 100.0
        broad = ((1 + cpi_rate / 100.0) ** 0.75
                 * (1 + housing_rate / 100.0) ** 0.25 - 1) * 100.0
        periods.append({
            "label": label, "latest": latest[:7], "base": base[:7],
            "cpi": round(cpi_rate, 2), "housing": round(housing_rate, 2),
            "broad": round(broad, 2),
        })

    add("近一年", "%04d-%02d-01" % (latest_dt.year - 1, latest_dt.month))
    add("本年度", "%04d-12-01" % (latest_dt.year - 1))
    add("近五年", "%04d-%02d-01" % (latest_dt.year - 5, latest_dt.month))
    add("近十年", "%04d-%02d-01" % (latest_dt.year - 10, latest_dt.month))
    return {
        "source_period": latest[:7],
        "source_note": "BLS CPI + FHFA Purchase-Only HPI（月）",
        "periods": periods,
        "weights": {"cpi": 0.75, "housing": 0.25},
        "estimated": True,
    } if periods else None


def _us_rate_inflation_data(force=False):
    """美日 2Y／10Y／30Y 公債、三年走勢與美國累積 CPI。"""
    previous_data = _load_cache(MACRO_CACHE_FILE, None)
    if not force and previous_data is not None and not _macro_refresh_due(previous_data):
        return previous_data

    now = datetime.utcnow()
    with ThreadPoolExecutor(max_workers=3) as ex:
        treasury_future = ex.submit(_treasury_yields)
        jgb_future = ex.submit(_jgb_yields)
        cpi_future = ex.submit(_cached_bls_cpi_series)
        try:
            treasury = treasury_future.result(timeout=40)
        except Exception:
            treasury = []
        try:
            jgb = jgb_future.result(timeout=40)
        except Exception:
            jgb = []
        try:
            cpi = cpi_future.result(timeout=60)
        except Exception:
            cpi = []

    items = []
    if treasury:
        date, value2, value10, value30 = treasury[-1]
        previous = treasury[-2] if len(treasury) > 1 else None
        for key, label, value, col in (("us2y", "美國 2 年期公債", value2, 1),
                                       ("us10y", "美國 10 年期公債", value10, 2),
                                       ("us30y", "美國 30 年期公債", value30, 3)):
            item = {"key": key, "label": label, "unit": "%",
                    "value": round(value, 2), "date": date}
            if previous:
                item["chg"] = round(value - previous[col], 2)
            items.append(item)

    if jgb:
        date, value2, value10, value30 = jgb[-1]
        previous = jgb[-2] if len(jgb) > 1 else None
        for key, label, value, col in (("jp2y", "日本 2 年期公債", value2, 1),
                                       ("jp10y", "日本 10 年期公債", value10, 2),
                                       ("jp30y", "日本 30 年期公債", value30, 3)):
            item = {"key": key, "label": label, "unit": "%",
                    "value": round(value, 2), "date": date}
            if previous:
                item["chg"] = round(value - previous[col], 2)
            items.append(item)

    if cpi:
        latest_date, latest_value = cpi[-1]
        latest_dt = datetime.strptime(latest_date, "%Y-%m-%d")
        by_date = {date: value for date, value in cpi}
        prev_dec = "%04d-12-01" % (latest_dt.year - 1)
        five_year = "%04d-%02d-01" % (latest_dt.year - 5, latest_dt.month)
        ten_year = "%04d-%02d-01" % (latest_dt.year - 10, latest_dt.month)

        def cumulative(key, label, base_date):
            base = by_date.get(base_date)
            if base:
                value = (latest_value / base - 1) * 100
                items.append({"key": key, "label": label, "unit": "%",
                              "value": round(value, 2), "date": latest_date,
                              "base_date": base_date})

        # ⚠️⚠️ **五年是 2026-08-13 新增的，而且它不是裝飾。**
        #    五年窗口把 2021~2023 那波通膨算滿，十年窗口把它稀釋掉，
        #    兩者年化可以差快一個百分點 —— **同一筆投資會得到不同的實質報酬結論**。
        #    所以三個期間都給，讓使用者自己跟持有期間對齊。
        cumulative("cpi_ytd", "本年度累積 CPI", prev_dec)
        cumulative("cpi_5y", "近五年累積 CPI", five_year)
        cumulative("cpi_10y", "近十年累積 CPI", ten_year)

    try:
        broad_inflation = _us_broad_inflation_data(cpi)
    except Exception:
        broad_inflation = None

    history, conclusions = _yield_analysis(treasury)
    jp_history = [{"date": r[0], "jp2y": r[1], "jp10y": r[2], "jp30y": r[3]}
                  for r in jgb]
    # 單一來源暫時失敗時保留上一版；新抓回來的日期較舊時也不得讓畫面倒退。
    if previous_data:
        merged = {it.get("key"): it for it in previous_data.get("items", []) if it.get("key")}
        for item in items:
            old = merged.get(item.get("key"))
            if not old or str(item.get("date", "")) >= str(old.get("date", "")):
                merged[item.get("key")] = item
        items = list(merged.values())
        old_history = previous_data.get("yield_history", [])
        if old_history and (not history or history[-1].get("date", "") < old_history[-1].get("date", "")):
            history = old_history
            conclusions = previous_data.get("yield_conclusions", [])
        old_jp = previous_data.get("jp_yield_history", [])
        if old_jp and (not jp_history or jp_history[-1].get("date", "") < old_jp[-1].get("date", "")):
            jp_history = old_jp
        if not broad_inflation:
            broad_inflation = previous_data.get("broad_inflation")
    data = {"items": items, "yield_history": history, "jp_yield_history": jp_history,
            "yield_conclusions": conclusions, "broad_inflation": broad_inflation,
            "updated": now.strftime("%Y-%m-%d"),
            "fetched_at": _utcnow().strftime("%Y-%m-%d %H:%M UTC")}
    if items:
        _save_cache(MACRO_CACHE_FILE, data)
    return data


def _macro_updater():
    """美日公債、聯準會與財政部背景排程；落後時每小時重試。"""
    MACRO_STATE["enabled"] = True
    while True:
        try:
            # 首次部署先產生首頁直接顯示的聯準會／財政部快取；不要等較慢的
            # 美日殖利率與 CPI 更新完成，否則首頁會長時間停在「資料正在整理」。
            policy_cached = _load_cache(FED_POLICY_CACHE_FILE, None)
            if _fed_policy_refresh_due(policy_cached):
                policy_data = _fed_treasury_policy_data(force=True)
                MACRO_STATE["fed_policy_date"] = policy_data.get("as_of") or "—"
                MACRO_STATE["treasury_action_date"] = (
                    (policy_data.get("treasury") or {}).get("tga") or {}).get("date") or "—"
            cached = _load_cache(MACRO_CACHE_FILE, None)
            if _macro_refresh_due(cached):
                with _MACRO_REFRESH_LOCK:
                    data = _us_rate_inflation_data(force=True)
                us_items = {it.get("key"): it for it in data.get("items", [])
                            if it.get("key") in ("us2y", "us10y", "us30y")}
                dates = [it.get("date") for it in us_items.values() if it.get("date")]
                latest = min(dates) if len(dates) == 3 else "—"
                MACRO_STATE["latest_us_date"] = latest
                jp_items = {it.get("key"): it for it in data.get("items", [])
                            if it.get("key") in ("jp2y", "jp10y", "jp30y")}
                jp_dates = [it.get("date") for it in jp_items.values() if it.get("date")]
                MACRO_STATE["latest_jp_date"] = min(jp_dates) if len(jp_dates) == 3 else "—"
                MACRO_STATE["last_result"] = (
                    "更新完成" if _macro_bonds_are_current(data)
                    else "來源仍落後，1 小時後重試")
                MACRO_STATE["last_run"] = _utcnow().strftime("%Y-%m-%d %H:%M UTC")
        except Exception as exc:
            MACRO_STATE["last_result"] = "更新失敗，1 小時後重試：%s" % str(exc)[:100]
            MACRO_STATE["last_run"] = _utcnow().strftime("%Y-%m-%d %H:%M UTC")
        time.sleep(MACRO_REFRESH_HOURS * 3600)


def _idx_from_fred():
    """FRED NASDAQCOM：納斯達克綜合指數，免金鑰、回溯到 1971。
    ⚠️ 假日那幾列的值是 '.'，要跳過。"""
    out = {}
    r = _get(NASDAQ_FRED, timeout=60, tries=2)
    for ln in r.text.splitlines()[1:]:
        p = ln.split(",")
        if len(p) < 2:
            continue
        d, v = p[0].strip(), p[1].strip()
        if len(d) != 10 or v in (".", "", "NA"):
            continue
        try:
            out[d] = float(v)
        except ValueError:
            continue
    return out


def _idx_from_nasdaq(sym, asset):
    """Nasdaq API。COMP 走 assetclass=index，ONEQ 走 stocks。
    ⚠️ 只回得到近幾年，但我們只算 50MA，夠用。"""
    frm = (_utcnow() - timedelta(days=900)).strftime("%Y-%m-%d")
    to = _utcnow().strftime("%Y-%m-%d")
    url = ("https://api.nasdaq.com/api/quote/%s/historical"
           "?assetclass=%s&fromdate=%s&todate=%s&limit=9999" % (sym, asset, frm, to))
    j = _get(url, timeout=60, tries=2).json()
    rows = ((j or {}).get("data") or {}).get("tradesTable", {}).get("rows") or []
    out = {}
    for r in rows:
        d, c = (r.get("date") or "").strip(), _num(r.get("close"))
        if not d or c is None:
            continue
        mm, dd, yy = d.split("/")
        out["%s-%s-%s" % (yy, mm, dd)] = c
    return out


def _idx_latest_close():
    """Nasdaq COMP info：補 historical 尚未發布的最新正式收盤。

    `/historical` 實測可能在收盤翌日仍慢一個交易日，但 `/info` 已有
    `marketStatus=Closed`、正式日期與收盤值。只接受 Closed 且日期不晚於
    `_expected_last_session()`，避免把盤中價混進日線。
    """
    url = "https://api.nasdaq.com/api/quote/COMP/info?assetclass=index"
    j = _get(url, timeout=30, tries=2).json()
    data = (j or {}).get("data") or {}
    p = data.get("primaryData") or {}
    if str(data.get("marketStatus") or "").lower() != "closed":
        return None
    price = _num(p.get("lastSalePrice"))
    raw = str(p.get("lastTradeTimestamp") or "").strip()
    if price is None or not raw:
        return None
    d = None
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%m/%d/%Y"):
        try:
            d = datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
            break
        except ValueError:
            continue
    if not d or d > _expected_last_session():
        return None
    return d, price


# ⚠️ 診斷用：記下實際用了哪個來源、各來源為什麼失敗。
#    這個欄位存在的理由：FRED **會擋機房 IP**（Render 上實測 0 筆，本機正常），
#    跟 stooq / yahoo 是同一類問題，而那在本機測不出來。
INDEX_SOURCES = [
    ("FRED NASDAQCOM", lambda: _idx_from_fred()),
    ("Nasdaq COMP",    lambda: _idx_from_nasdaq("COMP", "index")),
    ("ONEQ (ETF 代理)", lambda: _idx_from_nasdaq("ONEQ", "stocks")),
]
_INDEX_SRC = {"name": None, "n": 0, "errs": []}


_IDX_TOPUP = {"at": 0, "note": "—"}
IDX_TOPUP_MIN_HOURS = 1.0
IDX_SCALE_TOL = 0.05      # 兩個來源在同一天的價差容忍度


def _idx_topup(idx):
    """FRED 落後時，用 Nasdaq COMP 把最新幾天補上。

    FRED 的 NASDAQCOM 通常慢一個交易日，個股卻已經有當日收盤 ——
    差一天對 50MA 幾乎沒影響，但會讓「指數日期」和「寬度日期」對不齊，
    最近 30 天裡少掉一天可判定。

    ⚠️ **合併兩個來源前一定要對帳。** 兩邊都該是納斯達克綜合指數，
       但只要哪天其中一邊換了口徑（除權、改成報酬指數、單位不同），
       混進來的值會安靜地扭曲 50MA。所以先比對重疊日期，
       差距超過 IDX_SCALE_TOL 就整批不採用。
    """
    if not idx:
        return idx
    last = max(idx)
    if last >= _expected_last_session():
        _IDX_TOPUP["note"] = "不需要（FRED 已是最新）"
        return idx
    now = time.time()
    if now - _IDX_TOPUP["at"] < IDX_TOPUP_MIN_HOURS * 3600:
        return idx
    _IDX_TOPUP["at"] = now
    try:
        comp = _idx_from_nasdaq("COMP", "index")
    except Exception as e:
        _IDX_TOPUP["note"] = "COMP 抓取失敗 %s" % type(e).__name__
        return idx
    if not comp:
        _IDX_TOPUP["note"] = "COMP 沒有資料"
        return idx
    # 對帳：找重疊日期比價
    both = [d for d in comp if d in idx]
    if not both:
        _IDX_TOPUP["note"] = "❌ 兩個來源沒有重疊日期，不敢合併"
        return idx
    ref = max(both)
    diff = abs(comp[ref] - idx[ref]) / max(idx[ref], 1e-9)
    if diff > IDX_SCALE_TOL:
        _IDX_TOPUP["note"] = ("❌ 口徑不符：%s FRED %.1f vs COMP %.1f（差 %.1f%%），不合併"
                              % (ref, idx[ref], comp[ref], diff * 100))
        return idx
    add = {d: v for d, v in comp.items() if d > last}
    # historical 可能仍慢一天；Closed 的 info 已是正式收盤，可安全補入。
    try:
        latest = _idx_latest_close()
        if latest and latest[0] > last:
            add[latest[0]] = latest[1]
    except Exception as e:
        if not add:
            _IDX_TOPUP["note"] = "COMP info 補抓失敗 %s" % type(e).__name__
    if not add:
        _IDX_TOPUP["note"] = "COMP historical / info 都沒有更新的交易日"
        return idx
    idx.update(add)
    _save_cache("nasdaq_index.json", idx)
    _IDX_TOPUP["note"] = ("✅ 用 COMP 補了 %d 天（%s → %s，對帳差 %.2f%%）"
                          % (len(add), last, max(add), diff * 100))
    return idx


def get_nasdaq_index():
    """納斯達克**綜合**指數日收盤 {date: close}。

    ⚠️ 不是 QQQ 的納斯達克 100。
    ⚠️ IXIC 是指數不是股票，`/historical?assetclass=stocks` 抓不到。
    ⚠️ **一定要有備援**：FRED 在 Render 上抓不到（機房 IP），
       本機卻正常 —— 只留單一來源等於線上永遠 unknown。
    """
    cached = _load_cache("nasdaq_index.json", 12)
    if cached is not None:
        # ⚠️ 命中快取要標記，否則診斷會誤報「全部失敗」——
        #    來源是上一個行程抓的，_INDEX_SRC 是行程內的變數。
        if not _INDEX_SRC["name"]:
            _INDEX_SRC.update({"name": "快取（上次成功的來源）", "n": len(cached)})
        return _idx_topup(cached)
    errs = []
    for name, fn in INDEX_SOURCES:
        try:
            out = fn()
        except Exception as e:
            errs.append("%s: %s" % (name, str(e)[:60]))
            continue
        if len(out) >= 300:          # 至少要能算 50MA 還有餘裕
            # ⚠️⚠️ **合併，不要覆寫。**
            #   2026-08-13 實際發生：備援來源只回 618 筆（2024 起），
            #   通過了「>= 300」這道門檻，然後把快取裡 **13,992 筆（1971 起）**
            #   整個蓋掉 —— **不報錯、不留痕跡，55 年歷史就這樣沒了。**
            #   「>= 300」只擋得住「太少」，擋不住「比原本少很多」。
            #   合併之後，新資料只會延長尾端，永遠不會砍掉頭部。
            # ⚠️ 這裡不能用上面的 `cached` —— 它只在快取**沒過期**時才有值，
            #    而覆寫正好發生在過期的時候。要讀「不限年齡」的那份才擋得住。
            merged = dict(_load_cache("nasdaq_index.json", None) or {})
            merged.update(out)
            if len(merged) > len(out):
                _INDEX_SRC["merged_from_cache"] = len(merged) - len(out)
            out = merged
            _save_cache("nasdaq_index.json", out)
            _INDEX_SRC.update({"name": name, "n": len(out), "errs": errs})
            return _idx_topup(out)
        errs.append("%s: 只有 %d 筆" % (name, len(out)))
    _INDEX_SRC.update({"name": None, "n": 0, "errs": errs})
    return cached or {}       # ⚠️ 抓不到別寫空的蓋掉舊資料


# 站上均線的家數（首頁「大盤詳細數據」用）
# ⚠️⚠️ **這裡是美股的線，不是台股的。**
#   首頁市場寬度採站內約定：50／150／200MA 對應季線／半年線／年線。
#   這是首頁橫斷面寬度的產品口徑，不改動其他頁面的趨勢模板或回測定義。
SNAP_MAS = ((50, "50MA"), (150, "150MA"), (200, "200MA"))
SNAP_NH_WINDOW = 60          # 創新高看幾個交易日
SNAP_NH_TOL = 0.02           # 2% 容差，與創新高篩選頁一致
SNAP_CACHE = "ma_breadth_snapshot_v4.json"  # v4: 首頁市場寬度改為 50／150／200MA


def build_ma_breadth_snapshot(universe=None, histories=None):
    """今天有多少家站上 50／150／200MA，以及多少家創 60 日新高。

    ⚠️ **只能在預抓流程裡呼叫**（同 `build_breadth()`）：要讀幾百個快取檔。
    ⚠️ **純 Python，不用 pandas** —— 這個專案沒裝（見 5.2）。

    ⚠️⚠️ **每條均線的分母不一樣，不可以共用一個總數。**
    新上市的股票湊不滿 200 天，算進 200MA 的分母會系統性低估比例。
    每條線各自回報「有足夠資料的家數」當分母。
    """
    above = {p: 0 for p, _ in SNAP_MAS}
    base = {p: 0 for p, _ in SNAP_MAS}
    nh_above = nh_base = 0
    last_date = None
    # 只算當前市值前 300 大。CACHE_DIR 會保留過去掉出榜外或曾經
    # 預抓前 500 大的 hist_ 檔，直接掃目錄會使家數超過 300。
    universe = universe or get_universe(300)
    histories = histories or {}
    for u in universe:
        sym = u["symbol"]
        try:
            rows = histories.get(sym) or _load_cache("hist_%s.json" % sym, 24 * 365) or []
        except Exception:
            continue
        closes = [r[1] for r in rows if r and len(r) >= 2 and r[1] is not None]
        if len(closes) < SNAP_NH_WINDOW:
            continue
        last = closes[-1]
        if rows and rows[-1] and rows[-1][0]:
            last_date = max(last_date or rows[-1][0], rows[-1][0])
        for period, _ in SNAP_MAS:
            if len(closes) < period:
                continue            # 資料不足 → 不列入分母（見上面的警告）
            base[period] += 1
            if last >= sum(closes[-period:]) / period:
                above[period] += 1
        nh_base += 1
        if last >= max(closes[-SNAP_NH_WINDOW:]) * (1 - SNAP_NH_TOL):
            nh_above += 1
    if not nh_base:
        return None
    data = {
        "universe": len(universe),
        "rows": [{"period": p, "label": lab, "above": above[p], "base": base[p],
                  "pct": round(above[p] / base[p] * 100, 1) if base[p] else None}
                 for p, lab in SNAP_MAS],
        "newhigh": {"window": SNAP_NH_WINDOW, "above": nh_above, "base": nh_base,
                    "tol": SNAP_NH_TOL * 100,
                    "pct": round(nh_above / nh_base * 100, 1)},
        "date": last_date,
    }
    _save_cache(SNAP_CACHE, data)
    return data


def get_ma_breadth_snapshot():
    """⚠️ 只讀快取，不計算、不連網。資料由預抓的 `build_ma_breadth_snapshot()` 產生。"""
    data = _load_cache(SNAP_CACHE, 24) or {}
    # 最後防線：即使持久化磁碟殘留了舊口徑快取，也不在首頁顯示
    # 不可能的 >300 家數。等背景預抓建好 v2 後再顯示正確數字。
    universe = data.get("universe")
    if universe != 300:
        return {}
    if any((r.get("base") or 0) > universe or (r.get("above") or 0) > universe
           for r in data.get("rows", [])):
        return {}
    return data


def build_breadth(universe=None, histories=None):
    """從 hist_ 快取算市場寬度，存成 breadth.json。

    ⚠️ **只能在預抓流程裡呼叫。** 要讀幾百個快取檔、每檔算 BREADTH_MA，
       首頁每個訪客都跑會出事。首頁只讀 breadth.json。
    """
    out = {}
    try:
        # 與選股器共用同一批當前市值前 300 大，不把殘留的 hist_
        # 快取（舊成分股／曾經的前 500 大）誤當成市場寬度成分股。
        universe = universe or get_universe(300)
        histories = histories or {}
        above, total = {}, {}
        for u in universe:
            sym = u["symbol"]
            try:
                rows = histories.get(sym) or _load_cache("hist_%s.json" % sym, 24 * 365) or []
            except Exception:
                continue
            if len(rows) < BREADTH_MA + 20:
                continue
            run = 0.0
            for i, r in enumerate(rows):
                if not r or len(r) < 2 or r[1] is None:
                    continue
                run += r[1]
                if i >= BREADTH_MA:
                    run -= rows[i - BREADTH_MA][1]
                if i >= BREADTH_MA - 1:
                    d = r[0]
                    total[d] = total.get(d, 0) + 1
                    if r[1] > run / BREADTH_MA:
                        above[d] = above.get(d, 0) + 1
        for d, n in total.items():
            if n >= 60:          # 樣本太少的日子不算，免得比例失真
                out[d] = round(above.get(d, 0) / n * 100, 1)
    except Exception:
        return None
    if out:
        # 5 年種子只負責 `hist_` 觸及不到的舊區段；當前 `out` 永遠優先，
        # 因此成分股或最新價格更新後，重疊日期會被正式環境的現值覆蓋。
        seed = {}
        try:
            with open(BREADTH_SEED_FILE, "r", encoding="utf-8") as f:
                seed = json.load(f) or {}
        except Exception:
            pass                 # 種子缺失時安全降級成現有 hist_ 能算出的長度
        seed.update(out)
        keep = dict(sorted(seed.items())[-BREADTH_KEEP:])
        _save_cache("breadth.json", keep)
        return keep
    return None


def _return_quartiles(values):
    """Return linearly interpolated Q1/Q3; empty input stays unavailable."""
    ordered = sorted(float(v) for v in values if v is not None)
    if not ordered:
        return None, None

    def pick(fraction):
        pos = (len(ordered) - 1) * fraction
        lo, hi = int(pos), min(int(pos) + 1, len(ordered) - 1)
        return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)

    return pick(.25), pick(.75)


def _return_mean(values):
    """Arithmetic mean of stock returns; empty input stays unavailable."""
    ordered = [float(v) for v in values if v is not None]
    if not ordered:
        return None
    return sum(ordered) / len(ordered)


def _return_stddev(values):
    """Sample standard deviation of stock returns; fewer than two stays unavailable."""
    ordered = [float(v) for v in values if v is not None]
    if len(ordered) < 2:
        return None
    avg = sum(ordered) / len(ordered)
    return math.sqrt(sum((x - avg) ** 2 for x in ordered) / (len(ordered) - 1))


def _return_skew_kurt(values):
    """Sample skewness and excess kurtosis (normal=0); fewer than 8 stays unavailable."""
    ordered = [float(v) for v in values if v is not None]
    n = len(ordered)
    if n < 8:
        return None, None
    avg = sum(ordered) / n
    m2 = sum((x - avg) ** 2 for x in ordered) / n
    if m2 <= 0:
        return None, None
    m3 = sum((x - avg) ** 3 for x in ordered) / n
    m4 = sum((x - avg) ** 4 for x in ordered) / n
    g1 = m3 / (m2 ** 1.5)
    g2 = m4 / (m2 * m2) - 3.0
    skew = math.sqrt(n * (n - 1)) / (n - 2) * g1
    kurt = ((n - 1) / ((n - 2) * (n - 3))) * ((n + 1) * g2 + 6.0)
    return skew, kurt


def _skew_reading(skew):
    """Skewness reading with ±0.3 / ±1.0 thresholds."""
    if skew is None:
        return "", ""
    mag = abs(float(skew))
    if mag < 0.3:
        return "大致對稱", "Roughly symmetric"
    strong = mag >= 1.0
    if skew > 0:
        return (("明顯偏暴漲" if strong else "偏暴漲"),
                ("Clearly upside-skewed" if strong else "Upside-skewed"))
    return (("明顯偏暴跌" if strong else "偏暴跌"),
            ("Clearly downside-skewed" if strong else "Downside-skewed"))


def _winsorize_bounds(values, lo_q=0.01, hi_q=0.99):
    """Clip to the 1%/99% range; fewer than 8 stays unavailable."""
    ordered = sorted(float(v) for v in values if v is not None)
    if len(ordered) < 8:
        return None, None, None

    def pick(fraction):
        pos = (len(ordered) - 1) * fraction
        lo, hi = int(pos), min(int(pos) + 1, len(ordered) - 1)
        return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)

    lo, hi = pick(lo_q), pick(hi_q)
    clipped = [min(hi, max(lo, float(v))) for v in values if v is not None]
    return clipped, lo, hi


def _named_return_outliers(pairs, name_by_code, lo, hi, limit=3):
    """pairs: (code, return). Count and name the largest absolute outliers."""
    outliers = []
    for code, ret in pairs:
        if ret < lo or ret > hi:
            outliers.append({
                "code": code,
                "name": name_by_code.get(code) or code,
                "ret": round(float(ret), 2),
            })
    outliers.sort(key=lambda row: abs(row["ret"]), reverse=True)
    return len(outliers), outliers[:limit]


def _attach_kurtosis_meta(row, pairs, name_by_code, returns):
    """Store winsorized kurtosis and named outliers while returns are in memory."""
    clipped, lo, hi = _winsorize_bounds(returns)
    if clipped is None or lo is None:
        return row
    _skew_w, kurt_w = _return_skew_kurt(clipped)
    if kurt_w is None:
        return row
    n_out, top = _named_return_outliers(pairs, name_by_code, lo, hi)
    row["kurt_winsor_return"] = round(kurt_w, 2)
    row["kurt_outlier_n"] = n_out
    row["kurt_outliers"] = top
    return row


def _kurtosis_moment_html(r):
    """Homepage kurtosis cell: prefer winsorized value and named outliers."""
    import html as _h
    kurt = float(r["kurt_return"])
    kurt_w = r.get("kurt_winsor_return")
    try:
        n_out = int(r.get("kurt_outlier_n") or 0)
    except (TypeError, ValueError):
        n_out = 0
    outliers = r.get("kurt_outliers") if isinstance(r.get("kurt_outliers"), list) else []
    use_w = isinstance(kurt_w, (int, float)) and (n_out > 0 or abs(kurt) >= 10)
    shown = float(kurt_w) if use_w else kurt
    sign = "+" if shown >= 0 else ""
    label_zh = "截尾峰度" if use_w else "峰度"
    label_en = "Winsorized kurtosis" if use_w else "Kurtosis"
    names_zh = "、".join(
        "%s（%+.1f%%）" % (_h.escape(str(item.get("name") or item.get("code") or "")),
                          float(item.get("ret") or 0))
        for item in outliers[:3] if isinstance(item, dict))
    names_en = ", ".join(
        "%s (%+.1f%%)" % (_h.escape(str(item.get("code") or item.get("name") or "")),
                          float(item.get("ret") or 0))
        for item in outliers[:3] if isinstance(item, dict))
    if use_w:
        extra_zh = "截尾後 %s%.2f（原始 %+.2f）。" % (sign, shown, kurt)
        extra_en = "Winsorized %s%.2f (raw %+.2f). " % (sign, shown, kurt)
        if names_zh:
            extra_zh += "極端股：" + names_zh + "。"
            extra_en += "Outliers: " + names_en + "."
        elif n_out:
            extra_zh += "共 %d 檔超出 1%%／99%%。" % n_out
            extra_en += "%d names outside the 1%%/99%% range." % n_out
    elif abs(kurt) >= 10:
        extra_zh = "此值可能被少數極端股拉高。點擊查看 Excess Kurtosis 判讀表"
        extra_en = "A few extreme names may dominate this reading. Tap for the guide"
    else:
        extra_zh = "點擊查看 Excess Kurtosis 判讀表"
        extra_en = "Tap for the Excess Kurtosis reading guide"
    return (
        '<span class="market-return-moment market-return-kurtosis" tabindex="0" '
        'role="button" aria-haspopup="dialog" data-kurtosis-guide="1">'
        '<em><span class="q-zh">%s</span><span class="q-en" style="display:none">%s</span>'
        '<small>%s</small></em><b>%s%.2f</b>'
        '<i class="market-return-tip"><span class="q-zh">%s</span>'
        '<span class="q-en" style="display:none">%s</span></i></span>'
        % (label_zh, label_en, "截尾" if use_w else "Kurtosis",
           sign, shown, extra_zh, extra_en)
    )


def build_market_count_history(universe=None, histories=None):
    """建立首頁三張「大盤家數」三年折線圖快取。

    三條序列固定使用同一批市值前 300 大股票與同一段交易日：
    ① 嚴格多頭排列（10>20>50>150）且收盤站上 10MA
    ② 收盤站上 100MA
    ③ 收盤站上 150MA

    只能由預抓／背景更新呼叫；首頁 API 只讀彙總快取。
    """
    universe = universe or get_universe(300)
    if histories is None:
        histories = {}
        for u in universe:
            sym = u["symbol"]
            h = _load_cache("hist_%s.json" % sym, None) or []
            if h:
                histories[sym] = h

    counts = {"strict10": {}, "above100": {}, "above150": {}}
    coverage = {}
    all_dates = set()
    for u in universe:
        rows = histories.get(u["symbol"]) or []
        clean = [(r[0], float(r[1])) for r in rows
                 if r and len(r) >= 2 and r[0] and r[1] is not None]
        if len(clean) < 100:
            continue
        dates = [r[0] for r in clean]
        closes = [r[1] for r in clean]
        sums = {p: 0.0 for p in (10, 20, 50, 100, 150)}
        for i, (d, close) in enumerate(clean):
            mas = {}
            for p in sums:
                sums[p] += close
                if i >= p:
                    sums[p] -= closes[i - p]
                if i >= p - 1:
                    mas[p] = sums[p] / p
            if i >= 99:
                all_dates.add(d)
                coverage[d] = coverage.get(d, 0) + 1
                if close > mas[100]:
                    counts["above100"][d] = counts["above100"].get(d, 0) + 1
            if i >= 149:
                if close > mas[150]:
                    counts["above150"][d] = counts["above150"].get(d, 0) + 1
                if (close > mas[10] and mas[10] > mas[20] > mas[50] > mas[150]):
                    counts["strict10"][d] = counts["strict10"].get(d, 0) + 1

    # 不把「只有少數股票已更新」的半成品交易日放進首頁。
    # 否則三條家數會在最後一天假性暴跌，近期報酬也只會算到少數檔。
    min_coverage = max(60, int(len(universe) * 0.8))
    days = [d for d in sorted(all_dates) if coverage.get(d, 0) >= min_coverage][-MARKET_COUNT_KEEP:]
    if not days:
        return None
    # 首頁評論只描述「已經發生」的選股環境：過去 20／60 日有多少檔
    # 上漲，以及全體個股報酬中位數。不把廣度寫成未來預測。
    recent_rows = []
    as_of = days[-1]
    name_by_code = {u["symbol"]: (u.get("name") or u["symbol"]) for u in universe}
    for horizon in (20, 60):
        pairs = []
        for u in universe:
            clean = [(r[0], float(r[1])) for r in (histories.get(u["symbol"]) or [])
                     if r and len(r) >= 2 and r[0] and r[1] is not None and r[0] <= as_of]
            if len(clean) <= horizon or clean[-1][1] <= 0 or clean[-1][0] != as_of:
                continue
            start, last = clean[-horizon - 1][1], clean[-1][1]
            if start > 0:
                pairs.append((u["symbol"], (last / start - 1) * 100))
        if pairs:
            returns = [ret for _code, ret in pairs]
            ordered = sorted(returns)
            n = len(ordered)
            median = (ordered[n // 2] if n % 2 else
                      (ordered[n // 2 - 1] + ordered[n // 2]) / 2)
            mean = _return_mean(ordered)
            q1, q3 = _return_quartiles(ordered)
            std = _return_stddev(ordered)
            skew, kurt = _return_skew_kurt(ordered)
            winners = sum(v > 0 for v in returns)
            row = {"days": horizon, "base": n, "winners": winners,
                   "win_pct": round(winners / n * 100, 1),
                   "median_return": round(median, 2),
                   "q1_return": round(q1, 2),
                   "q3_return": round(q3, 2)}
            if mean is not None:
                row["mean_return"] = round(mean, 2)
            if std is not None:
                row["std_return"] = round(std, 2)
            if (skew is not None and kurt is not None
                    and isinstance(q1, (int, float)) and isinstance(q3, (int, float))):
                row["iqr_return"] = round(float(q3) - float(q1), 2)
                row["skew_return"] = round(skew, 2)
                row["kurt_return"] = round(kurt, 2)
                _attach_kurtosis_meta(row, pairs, name_by_code, returns)
            recent_rows.append(row)

    out = {
        "years": 3,
        "universe": len(universe),
        "as_of": as_of,
        "recent_returns": {"as_of": as_of, "rows": recent_rows},
        "series": {key: [[d, values.get(d, 0)] for d in days]
                   for key, values in counts.items()},
    }
    _save_cache(MARKET_COUNT_CACHE, out)
    return out


INDUSTRY_CACHE = "industry_analysis_v3.json"  # v3: sub-industries, themes, reasons and overlaps
INDUSTRY_MIN_SAMPLE = 5
INDUSTRY_MA = 50
INDUSTRY_NEW_HIGH_WINDOW = 60
INDUSTRY_NEW_HIGH_TOL = 0.02


def _load_industry_taxonomy():
    """Read reviewed US theme labels. External candidates never enter production directly."""
    try:
        mtime = os.path.getmtime(INDUSTRY_TAXONOMY_FILE)
        if _INDUSTRY_TAXONOMY_MEMO["mtime"] == mtime:
            return _INDUSTRY_TAXONOMY_MEMO["data"]
        with open(INDUSTRY_TAXONOMY_FILE, encoding="utf-8") as f:
            payload = json.load(f)
        if payload.get("schema_version") != 1:
            raise ValueError("unsupported industry taxonomy schema")
        by_symbol = {}
        for group in payload.get("themes", []):
            name = str(group.get("name") or "").strip()
            if not name:
                continue
            reasons = group.get("reasons") or {}
            for symbol, relevance in (group.get("members") or {}).items():
                if relevance not in ("core", "important", "secondary"):
                    continue
                reason = reasons.get(symbol) or {}
                if isinstance(reason, str):
                    reason = {"en": reason}
                by_symbol.setdefault(symbol, []).append({
                    "name": name, "name_zh": group.get("name_zh") or name,
                    "relevance": relevance, "source": group.get("source", "curated"),
                    "reason_zh": str(reason.get("zh") or "").strip(),
                    "reason_en": str(reason.get("en") or "").strip(),
                })
        data = {**payload, "by_symbol": by_symbol}
        _INDUSTRY_TAXONOMY_MEMO.update(mtime=mtime, data=data)
        return data
    except Exception as exc:
        return {"schema_version": 1, "as_of": None, "by_symbol": {},
                "industry_names_zh": {},
                "error": "%s: %s" % (type(exc).__name__, exc)}


def _industry_median(values):
    ordered = sorted(float(v) for v in values)
    n = len(ordered)
    return ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2


def _build_industry_groups(raw, memberships, minimum_sample, kind):
    grouped, relation, localized = {}, {}, {}
    for row in raw:
        for item in memberships(row):
            if isinstance(item, str):
                name, name_zh, relevance, reason_zh, reason_en = item, item, "core", "", ""
            else:
                name = str(item.get("name") or "").strip()
                name_zh = str(item.get("name_zh") or name).strip()
                relevance = item.get("relevance", "core")
                reason_zh = str(item.get("reason_zh") or "").strip()
                reason_en = str(item.get("reason_en") or "").strip()
            if not name:
                continue
            grouped.setdefault(name, []).append(row)
            localized[name] = name_zh
            relation[(name, row["symbol"])] = {
                "relevance": relevance, "reason_zh": reason_zh, "reason_en": reason_en}
    groups = []
    for name, rows in grouped.items():
        if len(rows) < minimum_sample:
            continue
        med20 = _industry_median(r["ret20"] for r in rows)
        med60 = _industry_median(r["ret60"] for r in rows)
        old20 = [r["prev20"] for r in rows if r.get("prev20") is not None]
        old60 = [r["prev60"] for r in rows if r.get("prev60") is not None]
        prev_med20 = _industry_median(old20) if old20 else None
        prev_med60 = _industry_median(old60) if old60 else None
        positive = sorted((max(0.0, r["ret20"]) for r in rows), reverse=True)
        positive_total = sum(positive)
        concentration = sum(positive[:3]) / positive_total * 100 if positive_total > 0 else 0.0
        quadrant = ("strong" if med20 >= 0 and med60 >= 0 else
                    "recovery" if med20 >= 0 else
                    "cooling" if med60 >= 0 else "weak")
        leaders = sorted(rows, key=lambda r: (-r["rs60"], r["rank"]))[:5]

        def stock_payload(row):
            meta = relation.get((name, row["symbol"]), {})
            return {"rank": row["rank"], "symbol": row["symbol"],
                    "name": row["name"], "name_zh": row["name_zh"],
                    "ret20": round(row["ret20"], 2), "ret60": round(row["ret60"], 2),
                    "rs60": row["rs60"], "structure_status": row["structure_status"],
                    "relevance": meta.get("relevance", "core"),
                    "reason_zh": meta.get("reason_zh", ""),
                    "reason_en": meta.get("reason_en", "")}

        groups.append({
            "name": name, "name_zh": localized.get(name, name), "kind": kind,
            "count": len(rows), "median20": round(med20, 2), "median60": round(med60, 2),
            "previous20": round(prev_med20, 2) if prev_med20 is not None else None,
            "previous60": round(prev_med60, 2) if prev_med60 is not None else None,
            "change20": round(med20 - prev_med20, 2) if prev_med20 is not None else None,
            "change60": round(med60 - prev_med60, 2) if prev_med60 is not None else None,
            "leader_concentration_pct": round(concentration, 1),
            "winners20": sum(r["ret20"] > 0 for r in rows),
            "win20_pct": round(sum(r["ret20"] > 0 for r in rows) / len(rows) * 100, 1),
            "above50": sum(r["above50"] for r in rows),
            "above50_pct": round(sum(r["above50"] for r in rows) / len(rows) * 100, 1),
            "newhigh": sum(r["newhigh"] for r in rows),
            "newhigh_pct": round(sum(r["newhigh"] for r in rows) / len(rows) * 100, 1),
            "quadrant": quadrant,
            "leaders": [stock_payload(r) for r in leaders],
            "stocks": [stock_payload(r) for r in sorted(
                rows, key=lambda x: (-x["ret20"], x["rank"]))],
        })
    groups.sort(key=lambda row: (-row["median20"], -row["median60"], row["name"]))
    return groups


def _attach_theme_overlaps(groups, minimum_shared=2, limit=5):
    code_sets = {g["name"]: {s["symbol"] for s in g.get("stocks", [])} for g in groups}
    for group in groups:
        current, overlaps = code_sets[group["name"]], []
        for other in groups:
            if other is group:
                continue
            shared = sorted(current & code_sets[other["name"]])
            if len(shared) < minimum_shared:
                continue
            overlaps.append({"name": other["name"], "name_zh": other["name_zh"],
                             "count": len(shared),
                             "pct": round(len(shared) / len(current) * 100, 1),
                             "symbols": shared})
        group["overlaps"] = sorted(
            overlaps, key=lambda x: (-x["count"], -x["pct"], x["name"]))[:limit]
    return groups


def build_industry_analysis(universe=None, histories=None):
    """以目前市值前 300 大美股建立 Sector 強弱快取；只描述已實現報酬。"""
    universe = universe or get_universe(300)
    histories = histories or {
        u["symbol"]: (_load_cache("hist_%s.json" % u["symbol"], None) or [])
        for u in universe
    }
    coverage = {}
    for u in universe:
        seen = set()
        for row in histories.get(u["symbol"]) or []:
            if row and len(row) >= 2 and row[0] and row[1] is not None:
                seen.add(str(row[0]))
        for date in seen:
            coverage[date] = coverage.get(date, 0) + 1
    minimum_coverage = max(1, int(len(universe) * 0.8))
    complete = [date for date, count in coverage.items() if count >= minimum_coverage]
    if not complete:
        return None
    as_of = max(complete)

    raw = []
    for rank, u in enumerate(universe, 1):
        clean = [(str(row[0]), float(row[1])) for row in (histories.get(u["symbol"]) or [])
                 if row and len(row) >= 2 and row[0] and row[1] is not None
                 and str(row[0]) <= as_of]
        if len(clean) < 61 or clean[-1][0] != as_of:
            continue
        closes = [value for _date, value in clean]
        last = closes[-1]
        if last <= 0 or closes[-21] <= 0 or closes[-61] <= 0:
            continue
        sector = str(u.get("sector") or "").strip()
        if not sector or sector == "—":
            continue
        raw.append({
            "rank": rank, "symbol": u["symbol"], "name": u.get("name") or u["symbol"],
            "name_zh": zh_company(u["symbol"], u.get("name") or u["symbol"]),
            "sector": sector, "sector_zh": zh_sector(sector), "close": round(last, 2),
            "industry": str(u.get("industry") or "—").strip(),
            "ret20": (last / closes[-21] - 1) * 100,
            "ret60": (last / closes[-61] - 1) * 100,
            "prev20": ((closes[-21] / closes[-41] - 1) * 100
                       if len(closes) >= 41 and closes[-41] > 0 else None),
            "prev60": ((closes[-61] / closes[-121] - 1) * 100
                       if len(closes) >= 121 and closes[-121] > 0 else None),
            "above50": last >= sum(closes[-INDUSTRY_MA:]) / INDUSTRY_MA,
            "newhigh": last >= max(closes[-INDUSTRY_NEW_HIGH_WINDOW:]) *
                        (1 - INDUSTRY_NEW_HIGH_TOL),
        })
    if not raw:
        return None

    rs_scores = _percentile_scores({r["symbol"]: r["ret60"] for r in raw})
    for row in raw:
        row["rs60"] = int(rs_scores.get(row["symbol"], 1))
    structure_rows, structure_meta = _load_breakout_structure_seed()
    for row in raw:
        row["structure_status"] = breakout_structure_status(
            structure_rows.get(row["symbol"]))

    taxonomy = _load_industry_taxonomy()
    industry_names_zh = taxonomy.get("industry_names_zh", {})
    by_symbol = taxonomy.get("by_symbol", {})

    def subindustry_memberships(row):
        name = str(row.get("industry") or "").strip()
        if not name or name == "—":
            return []
        name_zh = industry_names_zh.get(name, name)
        return [{"name": name, "name_zh": name_zh, "relevance": "core",
                 "reason_zh": "Nasdaq 將公司主要業務分類於「%s」。" % name_zh,
                 "reason_en": "Nasdaq classifies the company’s primary business under “%s”." % name}]

    def theme_memberships(row):
        out = []
        relevance_zh = {"core": "核心", "important": "重要", "secondary": "關聯"}
        relevance_en = {"core": "core", "important": "material", "secondary": "related"}
        for source in by_symbol.get(row["symbol"], []):
            item = dict(source)
            industry = str(row.get("industry") or "approved business exposure")
            industry_zh = industry_names_zh.get(industry, industry)
            if not item.get("reason_zh"):
                item["reason_zh"] = "人工核准：透過「%s」業務與此題材具%s關聯。" % (
                    industry_zh, relevance_zh[item["relevance"]])
            if not item.get("reason_en"):
                item["reason_en"] = "Reviewed: linked to this theme through “%s” as %s exposure." % (
                    industry, relevance_en[item["relevance"]])
            out.append(item)
        return out

    industries = _build_industry_groups(
        raw, lambda row: [{"name": row["sector"], "name_zh": row["sector_zh"]}],
        INDUSTRY_MIN_SAMPLE, "official")
    subindustries = _build_industry_groups(raw, subindustry_memberships, 3, "subindustry")
    themes = _attach_theme_overlaps(
        _build_industry_groups(raw, theme_memberships, 3, "theme"))
    tagged_symbols = {r["symbol"] for r in raw if by_symbol.get(r["symbol"])}
    data = {
        "as_of": as_of, "universe": len(universe), "sample": len(raw),
        "minimum_industry_sample": INDUSTRY_MIN_SAMPLE,
        "minimum_topic_sample": 3, "grouping": "Nasdaq sector",
        "moving_average": INDUSTRY_MA, "industries": industries,
        "subindustries": subindustries, "themes": themes,
        "taxonomy_as_of": taxonomy.get("as_of"),
        "subindustry_coverage": len(raw), "theme_coverage": len(tagged_symbols),
        "taxonomy_error": taxonomy.get("error"),
        "structure_as_of": structure_meta.get("as_of"),
    }
    _save_cache(INDUSTRY_CACHE, data)
    return data


def get_industry_analysis():
    """只讀背景預先建立的美股產業分析快取。"""
    return _load_cache(INDUSTRY_CACHE, 24) or {}


# ---------------------------------------------------------------- 本日推薦
#
# 首頁的「本日推薦」＝ 市值前 300 大 ＋ 均線嚴格多頭 ＋ 站上 10 日線。
#
# ⚠️⚠️ **首頁絕對不能即時跑篩選。**
#    `screen_watchlist()` 會呼叫 `load_histories()`，遇到落後的股票就**連網去抓**。
#    首頁每個訪客都跑一次會直接把站打掛，而且會拖垮 Nasdaq 的額度。
#    所以這裡在**預抓流程裡算好存檔**，首頁只讀 `home_screen.json`。
#    （台股版踩過同樣的坑，見台股 PROJECT_CONTEXT 4.3-6。）
#
# ⚠️ 條件是**寫死的**，不吃使用者參數 —— 首頁要的是「今天有沒有東西可看」，
#    不是另一個篩選器。想調條件請到 /screener。

HOME_SCREEN_PARAMS = {"universe_n": 300, "ma": 10, "direction": "above",
                      "days": 1, "match": "any", "align": "strict_bull"}
HOME_SCREEN_MAX = 6         # 首頁只列前幾檔，其餘請到篩選器看
_HOME_REBUILD = {"at": 0, "running": False, "note": "—"}
_HOME_REBUILD_LOCK = threading.Lock()
HOME_REBUILD_MIN_HOURS = 1.0


def build_home_screen():
    """算「本日推薦」並存檔。**只能在預抓流程裡呼叫。**"""
    res = screen_watchlist(**HOME_SCREEN_PARAMS)
    rows = res.get("rows") or []
    sector_counts = {}
    for row in rows:
        sector = str(row.get("sector") or "").strip()
        if not sector or sector == "—":
            continue
        item = sector_counts.setdefault(sector, {
            "name": sector, "name_zh": row.get("sector_zh") or zh_sector(sector), "n": 0})
        item["n"] += 1
    sectors = sorted(sector_counts.values(), key=lambda x: (-x["n"], x["name"]))[:3]
    _save_cache("home_screen.json", {
        "n": len(rows),
        "as_of": res.get("as_of", ""),
        "result": res,
        # 產業速報只描述這批「嚴格多頭＋站上 10 日線」結果的集中度，
        # 並不是完整產業強弱排名；首頁文案必須把口徑說清楚。
        "sectors": sectors,
        # ⚠️ 只存顯示要用的欄位。整包 rows 存下來會讓檔案又肥又容易過期，
        #    而且首頁本來就只需要代號與名稱。
        "top": [{"symbol": r["symbol"], "name": r.get("name", ""),
                 "name_zh": r.get("name_zh", "")} for r in rows[:HOME_SCREEN_MAX]],
    })
    return rows


def _home_screen_target_date():
    """本日推薦應該追到哪一天：以已算好的市場寬度最新日為準。

    不直接用 `_expected_last_session()`：美股假日沒有寫死日曆，假日會指向
    不存在的交易日。breadth 是同一批前 300 大個股快取算出的，日期既便宜又可靠。
    """
    br = _load_cache("breadth.json", 24 * 365) or {}
    return max(br) if br else ""


def _maybe_rebuild_home_screen():
    """本日推薦落後就在背景重算；首頁請求本身不連網、不等待篩選。"""
    try:
        old = _load_cache("home_screen.json", 24 * 365) or {}
        have = str(old.get("as_of") or "")
        target = _home_screen_target_date()
        if not target or (have >= target and "sectors" in old):
            return False
        now = time.time()
        with _HOME_REBUILD_LOCK:
            if (_HOME_REBUILD["running"] or
                    now - _HOME_REBUILD["at"] < HOME_REBUILD_MIN_HOURS * 3600):
                return False
            _HOME_REBUILD.update(at=now, running=True,
                                 note="背景重算中（%s → %s）" % (have or "無", target))

        def job():
            try:
                build_home_screen()
                new = _load_cache("home_screen.json", 24 * 365) or {}
                _HOME_REBUILD["note"] = "完成（%s）" % (new.get("as_of") or "無日期")
            except Exception as e:
                _HOME_REBUILD["note"] = "失敗 %s: %s" % (type(e).__name__, str(e)[:80])
            finally:
                _HOME_REBUILD["running"] = False

        threading.Thread(target=job, daemon=True).start()
        return True
    except Exception as e:
        _HOME_REBUILD["note"] = "判斷失敗 %s" % type(e).__name__
        return False


def _home_rs_html():
    """首頁 RS60 島嶼只讀每日預抓快取。"""
    import html as _h
    cache = _load_cache(RS_CACHE_FILE, None) or {}
    date = str(cache.get("as_of") or "")
    target = _home_screen_target_date()
    summary = cache.get("home_rs60") or {}
    fresh = bool(date and (not target or date >= target) and "n" in summary)
    names_zh = "、".join(_h.escape("%s %s（RS %s）" % (
        r.get("symbol", ""), r.get("name_zh", ""), r.get("rs", "")))
        for r in summary.get("top", [])) if fresh else ""
    names_en = ", ".join(_h.escape("%s (RS %s)" % (
        r.get("symbol", ""), r.get("rs", "")))
        for r in summary.get("top", [])) if fresh else ""
    count = ('<span class="hs-n">%d</span>' % summary["n"]) if fresh else ""
    return (
        '<a class="hs-box" href="/pro/rs?rs=home">'
        '<span class="hs-head"><b class="q-zh">RS 指數</b>'
        '<b class="q-en" style="display:none">RS Ranking</b>' + count + '</span>'
        '<span class="hs-meta q-zh">60 日波段・RS &gt; 80 且跑贏那斯達克・市值前 300 大'
        + (('（' + _h.escape(date) + ' 收盤）') if fresh else '（排名更新中）') + '</span>'
        '<span class="hs-meta q-en" style="display:none">60 trading days · RS &gt; 80 &amp; beating Nasdaq · Top 300 by cap'
        + ((' (as of ' + _h.escape(date) + ')') if fresh else ' (ranking updating)') + '</span>'
        + (('<span class="hs-list q-zh">' + names_zh + '</span>') if names_zh else '')
        + (('<span class="hs-list q-en" style="display:none">' + names_en + '</span>') if names_en else '')
        + '<span class="hs-go q-zh">查看全部 →</span>'
        '<span class="hs-go q-en" style="display:none">See all →</span></a>')


def _home_screen_html():
    """首頁「本日推薦」區塊。**只讀快取**，讀不到就回空字串。

    ⚠️ 讀不到時回空字串（整塊不出現），**不要顯示「無法判斷」或「載入失敗」**——
       那看起來像壞掉。寧可少一塊。
    """
    import html as _h
    _maybe_rebuild_home_screen()
    d = _load_cache("home_screen.json", 24 * 365) or {}
    target = _home_screen_target_date()
    # 舊推薦比不顯示更誤導；背景已在上面啟動，下一次重新整理就會出現新結果。
    if target and str(d.get("as_of") or "") < target:
        return ""
    n = d.get("n")
    if n is None:
        return ""
    as_of = _h.escape(str(d.get("as_of") or ""))

    # ⚠️ **掛零是有意義的結論，不是故障。** 空頭市場裡「四線嚴格多頭又站上 10 日線」
    #    本來就可能一檔都沒有 —— 直接顯示「0 檔」會像壞掉，所以換一句話講清楚。
    if n == 0:
        return (
            '<a class="hs-box hs-zero" href="/screener?view=results">'
            '<span class="hs-head">'
            '<b class="q-zh">強勢股篩選</b>'
            '<b class="q-en" style="display:none">Strong Stock Screener</b>'
            '</span>'
            '<span class="hs-meta q-zh">今天沒有符合條件</span>'
            '<span class="hs-meta q-en" style="display:none">No matches today</span>'
            '<span class="hs-list q-zh">'
            '嚴格多頭排列又站上 10 日線的個股掛零，'
            '通常出現在跌深或趨勢轉折的時候。</span>'
            '<span class="hs-list q-en" style="display:none">'
            'No stock is in a strict bullish alignment and above its 10-day line — '
            'this usually happens after a sharp drop or at a turning point.</span>'
            '<span class="hs-go q-zh">查看篩選 →</span>'
            '<span class="hs-go q-en" style="display:none">Open screener →</span>'
            '</a>')

    names_zh = "、".join(_h.escape("%s %s" % (r["symbol"], r.get("name_zh") or ""))
                         .strip() for r in d.get("top", []))
    names_en = ", ".join(_h.escape("%s" % r["symbol"]) for r in d.get("top", []))
    more_zh = " 等" if n > len(d.get("top", [])) else ""
    return (
        '<a class="hs-box" href="/screener?view=results">'
        '<span class="hs-head">'
        '<b class="q-zh">強勢股篩選</b>'
        '<b class="q-en" style="display:none">Strong Stock Screener</b>'
        '<span class="hs-n">' + str(n) + '</span>'
        '<span class="hs-unit q-zh">檔</span>'
        '<span class="hs-unit q-en" style="display:none">stocks</span>'
        '</span>'
        '<span class="hs-meta q-zh">市值前 300 大・嚴格多頭排列・站上 10 日線'
        + ('（' + as_of + ' 收盤）' if as_of else '') + '</span>'
        '<span class="hs-meta q-en" style="display:none">Top 300 by cap · strict bullish '
        'alignment · above the 10-day line'
        + ((' (as of ' + as_of + ')') if as_of else '') + '</span>'
        '<span class="hs-list q-zh">' + names_zh + more_zh + '</span>'
        '<span class="hs-list q-en" style="display:none">' + names_en + '</span>'
        '<span class="hs-go q-zh">查看全部 →</span>'
        '<span class="hs-go q-en" style="display:none">See all →</span>'
        '</a>')


def _daily_menu_date(value):
    """將收盤資料日期轉成社群文案採用的 M/D。"""
    match = re.search(r"(?:^|[^0-9])(\d{4})[-/](\d{1,2})[-/](\d{1,2})", str(value or ""))
    if not match:
        return "—"
    return "%d/%d" % (int(match.group(2)), int(match.group(3)))


def _home_daily_menu_share_html():
    """美股首頁分享文案：只讀既有快取，分享不會觸發重新抓取或計算。"""
    import html as _h

    market_counts = _load_cache(MARKET_COUNT_CACHE, None) or {}
    recent = market_counts.get("recent_returns") or {}
    recent_rows = {int(row.get("days") or 0): row for row in (recent.get("rows") or [])}
    r20, r60 = recent_rows.get(20, {}), recent_rows.get(60, {})
    snapshot = get_ma_breadth_snapshot() or {}
    ma_rows = {int(row.get("period") or 0): row for row in (snapshot.get("rows") or [])}

    def pct(value, digits=1, signed=False):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return "—"
        return ("%+.*f%%" if signed else "%.*f%%") % (digits, number)

    def count(row):
        try:
            return "%d/%d" % (int(row.get("winners")), int(row.get("base")))
        except (AttributeError, TypeError, ValueError):
            return "—"

    # 嚴格多頭結果只使用與首頁相同、且沒有落後市場寬度的快取。
    screen = _load_cache("home_screen.json", None) or {}
    target = _home_screen_target_date()
    as_of_screen = str(screen.get("as_of") or "")
    screen_ready = bool(screen) and (not target or as_of_screen >= target)
    try:
        screen_n = int(screen.get("n")) if screen_ready else None
        screen_count_zh = "%d檔" % screen_n
        screen_count_en = "%d stocks" % screen_n
    except (TypeError, ValueError):
        screen_n = None
        screen_count_zh = "資料更新中"
        screen_count_en = "Updating"

    top = (screen.get("top") or []) if screen_ready else []
    leaders = "、".join(str(row.get("symbol") or "").strip() for row in top[:3]
                       if str(row.get("symbol") or "").strip())
    leaders_en = ", ".join(str(row.get("symbol") or "").strip() for row in top[:3]
                           if str(row.get("symbol") or "").strip())
    if not leaders:
        leaders = "無（今日無符合檔）" if screen_n == 0 else "資料更新中"
        leaders_en = "None (no matches today)" if screen_n == 0 else "Updating"

    sectors = (screen.get("sectors") or []) if screen_ready else []
    sector_names_zh = [str(row.get("name_zh") or row.get("name") or "").strip()
                       for row in sectors if str(row.get("name_zh") or row.get("name") or "").strip()]
    sector_names_en = [str(row.get("name") or row.get("name_zh") or "").strip()
                       for row in sectors if str(row.get("name") or row.get("name_zh") or "").strip()]
    sector_brief_zh = "、".join(sector_names_zh[:2])
    sector_brief_en = ", ".join(sector_names_en[:2])
    if not sector_brief_zh:
        sector_brief_zh = "無（今日無符合檔）" if screen_n == 0 else "資料更新中"
        sector_brief_en = "None (no matches today)" if screen_n == 0 else "Updating"
    leading_sector_zh = sector_names_zh[0] if sector_names_zh else sector_brief_zh
    leading_sector_en = sector_names_en[0] if sector_names_en else sector_brief_en

    data_date = recent.get("as_of") or snapshot.get("date") or screen.get("as_of")
    date = _daily_menu_date(data_date)
    share_short = _market_share_host_path()
    share_full = _market_share_url()
    win20, med20 = pct(r20.get("win_pct")), pct(r20.get("median_return"), 2, signed=True)
    win60, med60 = pct(r60.get("win_pct")), pct(r60.get("median_return"), 2, signed=True)
    ma50, ma150, ma200 = (pct(ma_rows.get(50, {}).get("pct")),
                          pct(ma_rows.get(150, {}).get("pct")),
                          pct(ma_rows.get(200, {}).get("pct")))
    template_one = """☕ 美股咖啡館・今日菜單（%s）

20日：上漲 %s、中位報酬 %s
60日：上漲 %s、中位報酬 %s

站上 50MA %s｜150MA %s｜200MA %s

今日符合「市值前300・嚴格多頭・站上10日」：%s
產業偏：%s

不是買點清單，是今天的盤面處境。
%s""" % (date, win20, med20, win60, med60, ma50, ma150, ma200,
         screen_count_zh, sector_brief_zh, share_short)
    template_one_en = """☕ US Stock Coffee · Today’s Menu (%s)

20 sessions: advancers %s, median return %s
60 sessions: advancers %s, median return %s

Above 50MA %s · 150MA %s · 200MA %s

Today matching “Top 300 · strict bullish · above 10-day”: %s
Sector tilt: %s

Not a buy list — today’s market setting.
%s""" % (date, win20, med20, win60, med60, ma50, ma150, ma200,
         screen_count_en, sector_brief_en, share_short)
    template_two = """盤後整理｜市場寬度與均線強勢股（%s）
先講限制：以下是市值前300大美股已實現收盤資料，只描述過去選股環境，不預測下一段。
【寬度】
過去20日：上漲家數 %s（%s），中位報酬 %s
過去60日：上漲家數 %s（%s），中位報酬 %s
站上 50MA %s／150MA %s／200MA %s
【今日篩選】
條件：市值前300 + 嚴格多頭排列（10＞20＞50＞150）+ 站上10日線
結果：%s
前幾名：%s
產業較集中：%s（這本身是訊息，不是保證續強）
【怎麼用】
均線看的是一段期間買方的平均成本處境，不是黃金交叉神器。
檔數多、產業集中，代表近期趨勢股擁擠；檔數少，代表能同時滿足條件的標的變窄。
工具：%s""" % (
        date, count(r20), win20, med20, count(r60), win60, med60,
        ma50, ma150, ma200, screen_count_zh, leaders, leading_sector_zh, share_full)
    template_two_en = """After the close｜Breadth & MA leaders (%s)
Limits first: realised closes for the current US top 300 — past selection environment only, not a forecast.
【Breadth】
Past 20 sessions: advancers %s (%s), median return %s
Past 60 sessions: advancers %s (%s), median return %s
Above 50MA %s / 150MA %s / 200MA %s
【Today’s screen】
Rules: Top 300 + strict bullish stack (10＞20＞50＞150) + above 10-day MA
Result: %s
Leaders: %s
Sector concentration: %s (a signal, not a guarantee of follow-through)
【How to use】
Moving averages describe average buyer cost over a stretch — not a golden-cross oracle.
Many names and tight sector clustering mean crowded trends; fewer names mean the set that clears all filters is thinning.
Tool: %s""" % (
        date, count(r20), win20, med20, count(r60), win60, med60,
        ma50, ma150, ma200, screen_count_en, leaders_en, leading_sector_en, share_full)

    # 特殊股名或產業名稱只能作為文字內容，不能改變 HTML attribute 結構。
    t1 = _h.escape(template_one, quote=True)
    t2 = _h.escape(template_two, quote=True)
    t1_en = _h.escape(template_one_en, quote=True)
    t2_en = _h.escape(template_two_en, quote=True)
    return '''<div class="daily-menu-share" id="dailyMenuShare" data-template-1="%s" data-template-2="%s" data-template-1-en="%s" data-template-2-en="%s">
  <section class="home-daily-share-card" aria-labelledby="homeDailyShareTitle">
    <div class="home-daily-share-copy"><b id="homeDailyShareTitle"><span class="q-zh">每日「今日菜單」文案</span><span class="q-en" style="display:none">Daily “Today’s Menu” copy</span></b><span><span class="q-zh">自動帶入盤後數據，可選短文或完整整理後分享。</span><span class="q-en" style="display:none">Auto-filled after the close — pick a short or full note to share.</span></span></div>
    <button class="home-daily-share-button" id="homeDailyShareBtn" type="button"><span class="q-zh">分享今日菜單</span><span class="q-en" style="display:none">Share today’s menu</span></button>
  </section>
  <div class="daily-menu-dialog" id="dailyMenuDialog" hidden role="dialog" aria-modal="true" aria-labelledby="dailyMenuDialogTitle">
    <div class="daily-menu-dialog-card">
      <div class="daily-menu-dialog-head"><div><h2 id="dailyMenuDialogTitle"><span class="q-zh">今日菜單文案</span><span class="q-en" style="display:none">Today’s Menu copy</span></h2><p><span class="q-zh">選擇模板後，可複製文字或開啟系統分享。</span><span class="q-en" style="display:none">Pick a template, then copy the text or open system share.</span></p></div><button class="daily-menu-close" id="dailyMenuClose" type="button" aria-label="Close">×</button></div>
      <div class="daily-menu-templates" role="group" aria-label="Copy templates"><button class="daily-menu-template" type="button" data-template="1" aria-pressed="true"><span class="q-zh">模板 1・短文</span><span class="q-en" style="display:none">Template 1 · Short</span></button><button class="daily-menu-template" type="button" data-template="2" aria-pressed="false"><span class="q-zh">模板 2・完整整理</span><span class="q-en" style="display:none">Template 2 · Full note</span></button></div>
      <textarea class="daily-menu-text" id="dailyMenuText" readonly aria-label="Today’s Menu share copy">%s</textarea>
      <div class="daily-menu-actions"><button id="dailyMenuNativeShare" type="button"><span class="q-zh">系統分享</span><span class="q-en" style="display:none">System share</span></button><button id="dailyMenuCopy" class="primary" type="button"><span class="q-zh">複製文案</span><span class="q-en" style="display:none">Copy text</span></button></div>
      <div class="daily-menu-status" id="dailyMenuStatus" aria-live="polite"></div>
    </div>
  </div>
</div>
<script>
(function(){
  var root=document.getElementById('dailyMenuShare'); if(!root) return;
  var dialog=document.getElementById('dailyMenuDialog');
  var openers=[document.getElementById('homeDailyShareBtn'),document.getElementById('menuDailyShareBtn')].filter(Boolean),lastOpener=null;
  var close=document.getElementById('dailyMenuClose'), text=document.getElementById('dailyMenuText');
  var copy=document.getElementById('dailyMenuCopy'), nativeShare=document.getElementById('dailyMenuNativeShare');
  var status=document.getElementById('dailyMenuStatus'), selected='1';
  function isEn(){return (typeof LANG!=='undefined'&&LANG==='en');}
  function templates(){var en=isEn();return{'1':root.getAttribute(en?'data-template-1-en':'data-template-1')||'','2':root.getAttribute(en?'data-template-2-en':'data-template-2')||''};}
  function statusMsg(ok){if(ok==='copied')return isEn()?'Copied — paste it into your social apps.':'已複製文案，現在可直接貼到社群平台。';if(ok==='manual')return isEn()?'Please select and copy the text manually.':'請手動選取並複製文案。';if(ok==='shared')return isEn()?'System share opened.':'已開啟系統分享。';if(ok==='share-fail')return isEn()?'System share did not finish — try Copy text.':'系統分享未完成，可改用複製文案。';return '';}
  function shareTitle(){return isEn()?"US Stock Coffee · Today’s Menu":"美股咖啡館・今日菜單";}
  function setTemplate(kind){selected=kind;text.value=templates()[kind]||'';status.textContent='';root.querySelectorAll('[data-template]').forEach(function(button){var active=button.dataset.template===kind;button.setAttribute('aria-pressed',active?'true':'false');});}
  function refreshLang(){setTemplate(selected);}
  function show(opener){lastOpener=opener||null;dialog.hidden=false;setTemplate(selected);close.focus();var sidebar=document.getElementById('sidebar'),overlay=document.getElementById('overlay');if(sidebar)sidebar.classList.remove('open');if(overlay)overlay.classList.remove('show');}
  function hide(){dialog.hidden=true;status.textContent='';if(lastOpener)lastOpener.focus();}
  async function copyText(){var value=text.value;try{if(navigator.clipboard&&window.isSecureContext)await navigator.clipboard.writeText(value);else{text.focus();text.select();if(!document.execCommand('copy'))throw new Error('copy failed');}status.textContent=statusMsg('copied');}catch(e){text.focus();text.select();status.textContent=statusMsg('manual');}}
  openers.forEach(function(opener){opener.addEventListener('click',function(e){e.preventDefault();show(opener);});});close.addEventListener('click',hide);dialog.addEventListener('click',function(e){if(e.target===dialog)hide();});document.addEventListener('keydown',function(e){if(e.key==='Escape'&&!dialog.hidden)hide();});root.querySelectorAll('[data-template]').forEach(function(button){button.addEventListener('click',function(){setTemplate(button.dataset.template);});});copy.addEventListener('click',copyText);nativeShare.addEventListener('click',async function(){if(!navigator.share){await copyText();return;}try{await navigator.share({title:shareTitle(),text:text.value});status.textContent=statusMsg('shared');}catch(e){if(e&&e.name!=='AbortError')status.textContent=statusMsg('share-fail');}});window.refreshDailyMenuShareLang=refreshLang;setTemplate('1');if(new URLSearchParams(window.location.search).get('share')==='1')show(openers[0]);
})();
</script>''' % (t1, t2, t1_en, t2_en, t1)


def _industry_rank_label(index, median, lang="zh"):
    try:
        value = float(median)
    except (TypeError, ValueError):
        value = 0.0
    rank = index + 1
    if value > 0:
        if lang == "en":
            return "Strongest recently" if index == 0 else "Strong %d" % rank
        return "近期最強" if index == 0 else "強勢 %d" % rank
    if lang == "en":
        return "#%d" % rank
    return "第%d" % rank


def _home_industry_brief_html():
    """首頁產業速報：顯示完整產業分析的近期 20 日前三名。只讀快取。"""
    import html as _h
    d = get_industry_analysis()
    sectors = sorted(d.get("industries") or [],
                     key=lambda row: -float(row.get("median20") or 0))[:3]
    if not sectors:
        return ('<span class="home-industry-empty q-zh">產業資料正在背景建立中。</span>'
                '<span class="home-industry-empty q-en" style="display:none">Sector data is being prepared.</span>')
    out = []
    for index, item in enumerate(sectors):
        value = float(item.get("median20") or 0)
        sign = "+" if value >= 0 else ""
        rank_zh = _industry_rank_label(index, value, "zh")
        rank_en = _industry_rank_label(index, value, "en")
        name_zh = _h.escape(str(item.get("name_zh") or item.get("name") or "—"))
        name_en = _h.escape(str(item.get("name") or "—"))
        out.append('<span class="home-industry-item q-zh"><b>%s</b><small>%s · %s%.2f%%</small></span>'
                   % (name_zh, rank_zh, sign, value))
        out.append('<span class="home-industry-item q-en" style="display:none"><b>%s</b><small>%s · %s%.2f%%</small></span>'
                   % (name_en, rank_en, sign, value))
    out.append('<span class="home-industry-asof q-zh">資料截至 %s</span>' % _h.escape(str(d.get("as_of") or "—")))
    out.append('<span class="home-industry-asof q-en" style="display:none">As of %s</span>' % _h.escape(str(d.get("as_of") or "—")))
    return "".join(out)


PHASE_UI = {
    "tailwind": {"dot": "🟢", "zh": "順風趨勢", "en": "Tailwind",
                 "zh_do": "大盤均線呈多頭排列，允許5日線低於10日線",
                 "en_do": "The index has a bullish MA alignment, allowing the 5-day MA below the 10-day MA"},
    "transition": {"dot": "🟠", "zh": "多頭回檔", "en": "Bull-market Pullback",
                   "zh_do": "均線非多頭排列，短期均線連續三日靠近季線，且季線高於半年線",
                   "en_do": "MAs are not bullish; short MAs stayed near the 60-day MA for three sessions while 60MA remains above 120MA"},
    "riskoff": {"dot": "🔴", "zh": "逆風市場", "en": "Headwind",
                "zh_do": "大盤連續三日低於半年線3%以上",
                "en_do": "The index has stayed more than 3% below its 120-day MA for three sessions"},
    "recovery_confirmed": {"dot": "🔵", "zh": "復甦確認", "en": "Recovery Confirmed",
                           "zh_do": "廣義空頭啟動觀察後，大盤連續三日站上半年線4%以上",
                           "en_do": "After a broad bearish alignment triggered observation, the index stayed more than 4% above its 120-day MA for three sessions"},
}

# 首頁四階段依均線排列與乖離判斷；順序依使用者指定的判斷表呈現。
MARKET_LIFECYCLE = [
    ("tailwind", "順風趨勢", "5MA與10MA可互換，但都高於20MA；20MA>60MA>120MA", "Tailwind", "5MA/10MA may swap; both above 20MA, with 20MA > 60MA > 120MA"),
    ("transition", "多頭回檔", "非多頭排列；至少兩條短均線與季線乖離<5%連3日；季線>半年線", "Bull-market Pullback", "Not bullish; two short MAs within 5% of 60MA for 3 sessions; 60MA above 120MA"),
    ("riskoff", "逆風市場", "連三日低於半年線3%以上", "Headwind", "More than 3% below the 120-day MA for three sessions"),
    ("recovery_confirmed", "復甦確認", "120MA>20MA或60MA後啟動觀察；連三日站上120MA逾4%", "Recovery Confirmed", "Watch after 120MA rises above 20MA or 60MA; then 3 closes over 4% above 120MA"),
]
LIFECYCLE_STAGE = {phase: i for i, (phase, *_rest) in enumerate(MARKET_LIFECYCLE, 1)}


_PHASE_MEMO = {"at": 0.0, "val": None}


def market_phase_cached():
    """首頁用：**只讀快取、絕不連網**。回傳 (phase, 說明, 資料日期, 寬度)。"""
    now = time.time()
    if _PHASE_MEMO["val"] is not None and now - _PHASE_MEMO["at"] < 300:
        return _PHASE_MEMO["val"]
    _maybe_rebuild_breadth()      # 落後的話在背景補算，這次先用舊的
    _maybe_topup_index()
    val = _phase_compute()
    _PHASE_MEMO.update(at=now, val=val)
    return val


# ⚠️ 為什麼是 unknown —— 這個欄位存在的理由：
#    `_phase_compute()` 整包在 except 裡，任何失敗都長得一模一樣（unknown）。
#    沒有這個就只能猜，而線上與本機的差異永遠猜不到。
_PHASE_WHY = {"why": "還沒算過", "steps": []}


# ⚠️ breadth.json 只在預抓流程裡算。但歷史資料是「落後就重抓」、
#    可能在預抓結束**很久之後**才補上新的交易日 —— 那時沒有任何東西
#    會回頭通知寬度重算，首頁就會卡在舊日期，而篩選結果卻是新的。
#    （2026-08-04 實測：篩選 8/3、首頁 7/31。）
_BREADTH_REBUILD = {"at": 0, "running": False}
_BREADTH_LOCK = threading.Lock()
BREADTH_REBUILD_MIN_HOURS = 1.0


def _maybe_rebuild_breadth():
    """寬度落後就在背景重算。**首頁只做一次日期比對，不會被拖慢。**

    ⚠️ 一定要背景執行：build_breadth() 要讀幾百個快取檔算 BREADTH_MA。
    ⚠️ 一定要壓最短間隔：國定假日時永遠追不上，否則每次請求都重算一輪。
    """
    try:
        br = _load_cache("breadth.json", 24 * 365) or {}
        snap = get_ma_breadth_snapshot()
        if br and max(br) >= _expected_last_session() and snap:
            return
        now = time.time()
        with _BREADTH_LOCK:
            if (_BREADTH_REBUILD["running"] or
                    now - _BREADTH_REBUILD["at"] < BREADTH_REBUILD_MIN_HOURS * 3600):
                return
            _BREADTH_REBUILD.update(at=now, running=True)

        def job():
            try:
                build_breadth()
                # ⚠️ 順便算，因為讀的是同一批 hist_ 快取檔 —— 分開跑等於讀兩次。
                build_ma_breadth_snapshot()
                build_market_count_history()
                _PHASE_MEMO.update(at=0, val=None)   # 讓下一次讀到新結果
            except Exception as e:
                _PHASE_WHY.update(why="背景重算寬度失敗 %s: %s"
                                      % (type(e).__name__, str(e)[:80]))
            finally:
                _BREADTH_REBUILD["running"] = False

        threading.Thread(target=job, daemon=True).start()
    except Exception:
        pass


def _maybe_topup_index():
    """指數落後就在背景補最新幾天。首頁只做一次日期比對，不會被拖慢。"""
    try:
        idx = _load_cache("nasdaq_index.json", 24 * 365) or {}
        if not idx or max(idx) >= _expected_last_session():
            return
        if time.time() - _IDX_TOPUP["at"] < IDX_TOPUP_MIN_HOURS * 3600:
            return

        def job():
            try:
                _idx_topup(_load_cache("nasdaq_index.json", 24 * 365) or {})
                _PHASE_MEMO.update(at=0, val=None)
            except Exception:
                pass
        threading.Thread(target=job, daemon=True).start()
    except Exception:
        pass


def _market_stage_from_index(index_data):
    """以大盤 5/10/20/60/120MA 排列、乖離與連續三日條件判斷四階段。"""
    try:
        points = sorted((str(date), float(value)) for date, value in (index_data or {}).items())
    except (TypeError, ValueError):
        return "unknown", "", {}
    if len(points) < max(MARKET_PHASE_MAS) + PHASE_CONFIRM_DAYS - 1:
        return "unknown", "", {}
    values = [value for _date, value in points]
    prefix = [0.0]
    for value in values:
        prefix.append(prefix[-1] + value)

    def snapshot(pos):
        mas = {days: (prefix[pos + 1] - prefix[pos + 1 - days]) / days
               for days in MARKET_PHASE_MAS}
        close = values[pos]
        near_season = sum(abs(mas[days] / mas[60] - 1) * 100 < PHASE_GAP_PCT
                          for days in (5, 10, 20)) >= 2
        return close, mas, near_season

    phase, trigger_date = None, ""
    recovery_watch = False
    latest_detail = {}
    start = max(MARKET_PHASE_MAS) - 1 + PHASE_CONFIRM_DAYS - 1
    for pos in range(start, len(points)):
        close, mas, near_season = snapshot(pos)
        recent = [snapshot(i) for i in range(pos - PHASE_CONFIRM_DAYS + 1, pos + 1)]
        bullish = (mas[5] > mas[20] and mas[10] > mas[20] > mas[60] > mas[120])
        broad_bear = mas[120] > mas[20] or mas[120] > mas[60]
        if bullish:
            recovery_watch = False
        elif broad_bear:
            recovery_watch = True
        compressed_3d = all(row[2] for row in recent)
        above_120_4pct_3d = all(row[0] > row[1][120] * (1 + PHASE_RECOVERY_PCT / 100)
                               for row in recent)
        below_120_3pct_3d = all(row[0] < row[1][120] * (1 - PHASE_RISKOFF_PCT / 100)
                               for row in recent)
        signal = None
        if bullish:
            signal = "tailwind"
        elif recovery_watch and above_120_4pct_3d:
            signal = "recovery_confirmed"
        elif compressed_3d and mas[60] > mas[120]:
            signal = "transition"
        elif below_120_3pct_3d:
            signal = "riskoff"
        if signal:
            phase, trigger_date = signal, points[pos][0]
        if pos == len(points) - 1:
            latest_detail = {"close": round(close, 2),
                             "mas": {str(k): round(v, 2) for k, v in mas.items()},
                             "trigger_date": trigger_date,
                             "recovery_watch": recovery_watch,
                             "broad_bear": broad_bear,
                             "carried": signal is None and phase is not None}
    return phase or "unknown", points[-1][0], latest_detail


def _phase_compute():
    """以納斯達克指數均線排列與乖離判斷四階段。"""
    try:
        snap = get_ma_breadth_snapshot() or {}
        long_rows = [r for r in snap.get("rows", [])
                     if int(r.get("period") or 0) in (150, 200)]
        long_breadth = (sum(float(r.get("pct") or 0) for r in long_rows) / len(long_rows)
                        if long_rows else None)
        phase, date, detail = _market_stage_from_index(
            _load_cache("nasdaq_index.json", None) or {})
        if phase == "unknown":
            _PHASE_WHY.update(why="指數資料不足，無法計算120日線", steps=[])
            return "unknown", "", "", None
        _PHASE_WHY.update(why="依大盤均線排列與乖離判斷", steps=[
            "5／10／20／60／120日均線",
            "3日確認；最近觸發 %s" % (detail.get("trigger_date") or "—"),
        ])
        conclusion = (PHASE_UI.get(phase) or {}).get("zh_do", "")
        if detail.get("carried"):
            conclusion += "（不合條件，沿用舊狀態）"
        return (phase, conclusion,
                str(date), long_breadth)
    except Exception as e:
        _PHASE_WHY.update(why="%s: %s" % (type(e).__name__, str(e)[:100]), steps=[])
        return "unknown", "", "", None


def _prefetch_impl(universe_n=300, force=False):
    """啟動時先把清單與歷史抓好，使用者才不用等。

    ⚠️ **force=True 表示「這次一定要真的去抓」**，給收盤後的每日更新用。
       平常的啟動預抓維持 force=False，才不會每次重啟都重抓 300 檔。
    """
    # 指數放最前面：首頁第一眼就會用到，不能排在 300 檔個股與基本面之後。
    PREFETCH_STATE.update(stage="納斯達克綜合指數", done=False)
    try:
        get_nasdaq_index()          # 內容日期落後時 `_idx_topup` 會補，不看 mtime
    except Exception:
        pass
    PREFETCH_STATE["stage"] = "取得股票清單"
    uni = get_universe(universe_n)

    # EPS 預估獨立於歷史股價與基本面。先做它，避免完整預抓前半段太久，
    # 導致部署後數分鐘甚至更久仍是 0/300。
    PREFETCH_STATE["stage"] = "更新分析師 EPS 預估"
    try:
        refresh_eps_forecasts(uni)
    except Exception:
        pass

    PREFETCH_STATE["stage"] = "讀取股價資料"

    def cb(i, total):
        PREFETCH_STATE["stage"] = "讀取股價資料 %d / %d" % (i, total)
    syms = [u["symbol"] for u in uni]
    histories = load_histories(syms, status_cb=cb, force=force)
    PREFETCH_STATE["stage"] = "重算飆股結構"
    try:
        _prefetch_breakout_structure(uni, histories, force=force)
    except Exception:
        pass
    # RS 最長需要 251 個收盤；hist 本來就保留 1,260 日。這裡一次算好四種
    # 百分位並寫快取，使用者開 RS 頁時不必再掃 300 檔 × 250 日。
    PREFETCH_STATE["stage"] = "計算 RS 排名"
    try:
        build_rs_cache(universe=uni, histories=histories)
    except Exception:
        pass
    PREFETCH_STATE["stage"] = "讀取基本面資料"

    def cb2(i, total):
        PREFETCH_STATE["stage"] = "讀取基本面資料 %d / %d" % (i, total)
    load_fundamentals(syms, status_cb=cb2, force=force)   # 預抓時不算本益比，篩選時才用當下價格重算
    # 個股頁走勢圖與 CAN SLIM 的 S 都讀 vol_*.json；使用者請求期間不連網。
    PREFETCH_STATE["stage"] = "讀取成交量"
    try:
        load_volume_histories(syms)
    except Exception:
        pass
    # ⚠️ 市場階段要用的兩份資料，都在這裡算好存檔 —— 首頁只讀快取、絕不自己算
    PREFETCH_STATE["stage"] = "計算市場寬度"
    try:
        build_breadth(universe=uni, histories=histories)
        # ⚠️ 順便算今日快照（50／100／150MA 家數 ＋ 創 60 日新高）——
        #    讀的是同一批 hist_ 快取檔，分開跑等於整批讀兩次。
        build_ma_breadth_snapshot(universe=uni, histories=histories)
        build_market_count_history(universe=uni, histories=histories)
        PREFETCH_STATE["stage"] = "計算產業分析"
        build_industry_analysis(universe=uni, histories=histories)
    except Exception:
        pass
    PREFETCH_STATE["stage"] = "本日推薦"
    try:
        build_home_screen()
    except Exception:
        pass                      # 算不出來就讓首頁少一塊，不能拖垮整個預抓
    # CAN SLIM 先算好，使用者打開頁面就不必等基本面與成交量。
    PREFETCH_STATE["stage"] = "CAN SLIM 成長股"
    try:
        _save_cache(US_CANSLIM_CACHE, _compute_us_canslim())
    except Exception:
        pass
    PREFETCH_STATE.update(stage="完成", done=True,
                          finished_at=_utcnow().strftime("%Y-%m-%d %H:%M UTC"))


def prefetch(universe_n=300, force=False):
    """完整預抓與互動式選股互斥，避免兩份歷史資料同時佔用記憶體。"""
    if not _HEAVY_GATE.acquire(blocking=False):
        PREFETCH_STATE.update(stage="已有選股或預抓任務進行中，這次跳過", done=False)
        return False
    _HEAVY_OWNER["kind"] = "prefetch"
    try:
        _prefetch_impl(universe_n, force=force)
        return True
    finally:
        _HEAVY_OWNER["kind"] = None
        _HEAVY_GATE.release()


# ---------------------------------------------------------------- 每日自動更新
#
# 為什麼需要這個：原本只有「程式啟動時預抓一次」。Render 不會每天重啟，
# 所以服務跑一週之後，使用者看到的還是一週前的收盤價。
#
# 時間怎麼定的：
#   美股 16:00 ET 收盤 → 台灣 04:00（夏令）／05:00（冬令）
#   但 Nasdaq historical API 的當日 K 線要等官方結算寫入，
#   收盤瞬間去抓常常只到前一交易日。實測穩定要收盤後約 1.5～2 小時。
#   因此固定用 **18:00 ET**（收盤後 2 小時），換算台灣時間是
#   夏令 06:00、冬令 07:00。留 2 小時緩衝，比壓在 05:00 安全得多。
#
# ⚠️ 不要把觸發時間改早到 16:00～17:00 ET。那時 API 常只回到前一交易日，
#    histmeta 的增量判斷會認定「今天沒有新資料」，要等隔天才補上，
#    等於整天資料都慢一天。這個坑不要踩。
#
# ⚠️ 刻意不裝 pytz / 不依賴系統 tzdata。美國 DST 規則是固定的
#    （3 月第 2 個週日 ～ 11 月第 1 個週日），自己算 15 行就好，
#    符合本專案「只用 flask/requests/gunicorn」的相依原則。

# ⚠️⚠️ **這是「開始嘗試」的時間，不是「一定會抓到」的時間。**
#
# 2026-08-07 從 18 提前到 17（收盤後 1 小時，台灣夏令 05:00／冬令 06:00）。
# 原本堅持 18:00 的理由是：Nasdaq 的當日 K 線要等官方結算寫入，
# 收盤瞬間去抓常常只回到前一交易日，而增量抓取會判定「今天沒有新資料」，
# **要等隔天才補上** —— 看起來有在更新，實際整天慢一天，比不排程更難察覺。
#
# 現在可以提前，是因為改成「**先探測、抓到才跑全量**」：
#   17:00 用單一檔股票探測今天的收盤有沒有出來（1 次請求，很便宜）
#   → 有：立刻跑全量 300 檔
#   → 沒有：每 UPDATE_RETRY_MINUTES 再探測一次，直到來源出現目標日收盤
#   → 有：跑全量更新；若全量更新失敗，一樣 20 分鐘後重試
#   國定假日不會有當日 K 線，排程會等到下個交易日出現較新日期後完成。
#
# 📌 所以提前的風險被吸收掉了：來源準備好就早一小時拿到，
#    來源還沒好也不會像以前那樣「錯過就等明天」。
UPDATE_HOUR_ET = int(os.environ.get("UPDATE_HOUR_ET", "17"))
UPDATE_RETRY_MINUTES = int(os.environ.get("UPDATE_RETRY_MINUTES", "20"))
PROBE_SYMBOL = os.environ.get("PROBE_SYMBOL", "AAPL")
# ⚠️ 行程啟動時刻。診斷要靠它判斷「是不是每次看都剛重啟」——
#    gunicorn 的 --timeout 太短時 worker 會被反覆砍掉，PID 每次都不同。
PROCESS_STARTED_TS = time.time()

# ⚠️⚠️ import 當下的 PID。**背景執行緒的存亡全看這一個數字。**
#    gunicorn 開 --preload 時，master 先 import（背景執行緒在 master 裡起來），
#    再 fork 出 worker —— 而 **fork 不會複製執行緒**。
#    worker 繼承了「執行緒跑過」的所有痕跡（enabled=True、心跳、entered_at），
#    執行緒本身卻留在 master。症狀是：旗標正常、心跳有值、但執行緒早就不在，
#    預抓永遠停在 fork 當下那一格，而且**不會有任何錯誤訊息**。
#    IMPORT_PID != os.getpid() 就是鐵證。
IMPORT_PID = os.getpid()

SCHED_STATE = {"enabled": False, "next_run": "—", "last_run": "—", "last_result": "—",
               "completed_session": "", "completed_at_et": "",
               "loop_error": "", "heartbeat": "—", "heartbeat_ts": 0,
               "probe": "—", "probe_error": ""}

# 上次更新紀錄寫在持久化磁碟，重啟後仍看得到。
# next_run 每次啟動都會重算，不寫入磁碟；完成的資料日與美東時間則要保留。
SCHED_FILE = os.path.join(CACHE_DIR, ".sched_state.json")


def _sched_load():
    try:
        with open(SCHED_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        for k in ("last_run", "last_result", "completed_session", "completed_at_et"):
            if d.get(k):
                SCHED_STATE[k] = d[k]
    except Exception:
        pass        # 檔案不存在或壞掉都不影響運作，維持預設的「—」


def _sched_save():
    """⚠️ 沿用專案慣例：uuid 暫存檔 + os.replace 原子寫入。

    不要改成固定的 .tmp 檔名 —— 快取寫入曾因此互相覆蓋，坑踩過（見變更紀錄）。
    """
    try:
        tmp = SCHED_FILE + "." + uuid.uuid4().hex + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"last_run": SCHED_STATE["last_run"],
                       "last_result": SCHED_STATE["last_result"],
                       "completed_session": SCHED_STATE["completed_session"],
                       "completed_at_et": SCHED_STATE["completed_at_et"]},
                      f, ensure_ascii=False)
        os.replace(tmp, SCHED_FILE)
    except Exception:
        pass        # 寫不進去頂多是紀錄不見，不能因此讓排程掛掉


def _nth_weekday_utc(year, month, weekday, n):
    """該月第 n 個 weekday（Monday=0 … Sunday=6）的 00:00。"""
    first = datetime(year, month, 1, tzinfo=timezone.utc)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _et_offset_hours(dt_utc):
    """美東相對 UTC 的時差（小時）。夏令 4、冬令 5。

    夏令起：3 月第 2 個週日 02:00 EST = 07:00 UTC
    夏令迄：11 月第 1 個週日 02:00 EDT = 06:00 UTC
    """
    y = dt_utc.year
    start = _nth_weekday_utc(y, 3, 6, 2) + timedelta(hours=7)
    end = _nth_weekday_utc(y, 11, 6, 1) + timedelta(hours=6)
    return 4 if start <= dt_utc < end else 5


def _next_update_utc(now_utc=None):
    """下一次該跑更新的 UTC 時間：最近一個「美東平日 UPDATE_HOUR_ET 整點」。

    週六、週日的美東日期直接跳過（沒有收盤）。
    美股國定假日不特別排除 —— 那天 API 只會回到前一交易日，
    增量抓取本來就會判定沒有新資料，多跑一次的成本很低。
    """
    now_utc = now_utc or _utcnow()
    et_today = (now_utc - timedelta(hours=_et_offset_hours(now_utc))).date()
    for d in range(0, 8):
        day = et_today + timedelta(days=d)
        if day.weekday() >= 5:          # 週六 / 週日
            continue
        # 美東牆上時間。標成 UTC 只是為了讓型別一致（aware），
        # 加上時差之後才是真正的 UTC 瞬間，數值完全相同。
        et_wall = datetime(day.year, day.month, day.day,
                           UPDATE_HOUR_ET, 0, tzinfo=timezone.utc)
        # 先用冬令時差估一次，再用估出來的 UTC 時間決定真正的時差
        guess = et_wall + timedelta(hours=5)
        run_utc = et_wall + timedelta(hours=_et_offset_hours(guess))
        if run_utc > now_utc:
            return run_utc
    return now_utc + timedelta(days=1)   # 理論上到不了


def _fmt_et(dt):
    off = _et_offset_hours(dt)
    tw = dt + timedelta(hours=8)
    return "%s UTC（台灣 %s・美東 %s）" % (
        dt.strftime("%Y-%m-%d %H:%M"),
        tw.strftime("%m-%d %H:%M"),
        (dt - timedelta(hours=off)).strftime("%m-%d %H:%M"))


def _completed_at_et(dt=None):
    """網站對外顯示的完成時間：美東日期與時分，含 EST/EDT。"""
    dt = dt or _utcnow()
    off = _et_offset_hours(dt)
    return "%s %s" % ((dt - timedelta(hours=off)).strftime("%Y-%m-%d %H:%M"),
                       "EDT" if off == 4 else "EST")


def _beat():
    """心跳。用來判斷執行緒還活著 —— 只靠 enabled 旗標看不出來，
    那個旗標設過一次就不會變，執行緒死掉了它還是顯示「是」。"""
    SCHED_STATE["heartbeat_ts"] = time.time()
    SCHED_STATE["heartbeat"] = _fmt_et(_utcnow())


def _sleep_beats(seconds):
    """分段睡眠並持續更新心跳。

    ⚠️ **背景執行緒裡不要一次睡很久。** 睡 20 分鐘期間心跳不會更新，
       診斷頁會顯示「有啟動但心跳停了 N 分鐘」—— 看起來像執行緒死了。
       把「等待」誤判成「死亡」會讓人去查一個根本不存在的問題。
    """
    end = time.time() + max(0.0, seconds)
    while True:
        remain = end - time.time()
        if remain <= 0:
            return
        time.sleep(min(60.0, remain))
        _beat()


def _target_session_et():
    """這次排程「應該要抓到」的交易日：美東今天（平日）。

    ⚠️ 不處理國定假日。假日時會持續等待，直到下個交易日的較新 K 線出現；
       這樣不需要在程式裡維護可能變動的美股休市表。
    """
    et = _utcnow() - timedelta(hours=_et_offset_hours(_utcnow()))
    return et.strftime("%Y-%m-%d") if et.weekday() < 5 else None


def _probe_last_session(symbol=None):
    """**單檔**探測：來源目前最新的交易日是哪一天。抓不到回 None。

    ⚠️ **只讀不寫，絕對不碰任何快取。** 這支的用途是「先問問看資料好了沒」，
       一次請求、只要最近幾天，成本大約是全量預抓的三百分之一。
    📌 有了它，排程才敢提前到收盤後一小時：探到才跑全量，
       探不到就等一下再探 —— 而不是像以前那樣「時間到就全量抓一次，錯過等明天」。
    """
    sym = symbol or PROBE_SYMBOL
    frm = (_utcnow() - timedelta(days=12)).strftime("%Y-%m-%d")
    try:
        rows = _hist_nasdaq(sym, frm)
    except Exception as e:
        SCHED_STATE["probe_error"] = "%s: %s" % (type(e).__name__, str(e)[:80])
        return None
    SCHED_STATE["probe_error"] = ""
    return max((d for d, _c in rows), default=None)


def _daily_updater():
    """外層只做一件事：**確保沒有任何例外能無聲逃走**。

    ⚠️ 執行緒裡的未捕捉例外只會印到 stderr 就消失，
       診斷頁看到的永遠只是「enabled 還是 False」，查不出原因。
    """
    try:
        _daily_updater_inner()
    except BaseException as e:      # ⚠️ 連 SystemExit / KeyboardInterrupt 都要留紀錄
        SCHED_STATE["loop_error"] = "執行緒死亡 %s: %s" % (type(e).__name__, str(e)[:100])
        raise


def _daily_updater_inner():
    """背景執行緒：每個美東交易日收盤後重跑一次 prefetch。

    ⚠️ **整個迴圈骨幹都必須包在 try 裡。**
    原本只有 prefetch() 有保護，時間計算（`_next_update_utc`／`_fmt_et`）
    與睡眠迴圈都是裸的。那幾行只要丟一次例外，執行緒就直接死掉 ——
    **每日更新永遠停止，而且沒有任何跡象**：`enabled` 旗標設過就不會變，
    診斷頁還是顯示「排程執行中：是」。
    這種「安靜地不做事」比直接壞掉難查得多，所以寧可無限重試。

    典型的觸發情境：naive 與 aware datetime 混用會丟 `TypeError`
    （例如日後把 `utcnow()` 換成 `now(timezone.utc)` 只換了一半）。
    """
    # 迴圈「之前」的準備動作也要保護 —— 它們在 try 外面的話，
    # 一樣會讓執行緒還沒進迴圈就死掉，症狀完全一樣（安靜地不更新）。
    # ⚠️ 這三個標記是為了分辨「執行緒沒進來」「進來但 _sched_load 卡住」
    #    「設好旗標後才死」—— 三種原因症狀都是 enabled=False。
    SCHED_STATE["entered_at"] = _utcnow().strftime("%H:%M:%S UTC")
    try:
        _sched_load()
        SCHED_STATE["loaded_at"] = _utcnow().strftime("%H:%M:%S UTC")
    except Exception as e:
        SCHED_STATE["loop_error"] = "_sched_load %s: %s" % (type(e).__name__, str(e)[:80])
    SCHED_STATE["enabled"] = True
    _beat()
    while True:
        try:
            nxt = _next_update_utc()
            SCHED_STATE["next_run"] = _fmt_et(nxt)
            # 分段睡眠：一次睡太久遇到系統時間調整會失準；順便定期更新心跳
            while True:
                remain = (nxt - _utcnow()).total_seconds()
                if remain <= 0:
                    break
                time.sleep(min(300.0, remain))
                _beat()
            # ---- 先探測：來源今天的收盤出來了沒 ----
            # ⚠️ 探測失敗不能讓這一輪結束。單檔請求可能剛好失敗，
            #    因此沒探到就繼續每 20 分鐘重試，不以一次失敗推論整個來源無資料。
            target = _target_session_et()
            probes, got = 0, None
            while target:
                got = _probe_last_session()
                probes += 1
                SCHED_STATE["probe"] = ("第 %d 次：來源最新 %s（目標 %s）"
                                        % (probes, got or "—", target))
                _beat()
                if got and got >= target:
                    break
                _sleep_beats(UPDATE_RETRY_MINUTES * 60)
            if target:
                SCHED_STATE["probe"] += "　✅ 探到當日收盤，開始全量更新"

            # 來源已就緒後，全量更新本身也要重試；不能因為一次網路錯誤
            # 就直接等到隔天。成功標準至少要求探測標的的本地快取到目標日。
            while True:
                try:
                    prefetch(300, force=True)   # ⚠️ 收盤後必須繞過 TTL
                    cached_probe = _load_cache("hist_%s.json" % PROBE_SYMBOL.upper(), None) or []
                    cached_last = cached_probe[-1][0] if cached_probe else None
                    if target and (not cached_last or cached_last < target):
                        raise RuntimeError("快取最新 %s，尚未到目標 %s"
                                           % (cached_last or "—", target))
                    break
                except Exception as e:
                    SCHED_STATE["last_result"] = "更新失敗，%d 分鐘後重試：%s" % (
                        UPDATE_RETRY_MINUTES, str(e)[:100])
                    SCHED_STATE["last_run"] = _fmt_et(_utcnow())
                    _sched_save()
                    _sleep_beats(UPDATE_RETRY_MINUTES * 60)

            try:
                # 「程式跑完」不等於「資料追到目標日」。以前這裡無條件寫成功，
                # 導致來源只到前一日卻顯示綠燈，使用者只能從頁面日期猜出有問題。
                completed_session = cached_last or got or target or ""
                SCHED_STATE["last_result"] = ("成功（無交易日目標）" if not target else
                                              "成功（資料到 %s）" % completed_session)
                SCHED_STATE["completed_session"] = completed_session
                SCHED_STATE["completed_at_et"] = _completed_at_et()
            except Exception as e:
                SCHED_STATE["last_result"] = "失敗：%s" % str(e)[:120]
            SCHED_STATE["last_run"] = _fmt_et(_utcnow())
            SCHED_STATE["loop_error"] = ""
            _beat()
            _sched_save()
            time.sleep(90)   # 跨過觸發點，避免同一分鐘內重複觸發
        except Exception as e:
            # 排程骨幹自己出錯。**絕對不能讓執行緒結束** —— 記下來、等一分鐘再試。
            SCHED_STATE["loop_error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
            SCHED_STATE["next_run"] = "計算失敗，60 秒後重試"
            _beat()
            time.sleep(60)



# ---------------------------------------------------------------- 股價走勢圖（共用）
#
# 美股主站（CAN SLIM）與獨立的個股頁共用同一份走勢圖程式。
# rows 每列 [日期, 收盤, 成交量(股)|null]；收盤折線在上、成交量柱在下。
# 繪圖與滑鼠判讀共用 usChartGeo，座標才不會錯位（同台股 stockChartGeo）。
# ⚠️ 這段會被插進 Jinja 模板（主站 PAGE）與 % 格式化字串之外的個股頁，
#    不可以出現大括號加井號或百分比格式符號的組合。
US_PRICE_CHART_CSS = (
    ".us-chart{position:relative}.us-chart svg{width:100%;height:auto;display:block;touch-action:none;cursor:crosshair}"
    ".us-chart-tip{display:none;position:absolute;z-index:6;pointer-events:none;padding:5px 9px;border-radius:var(--radius-element);"
    "background:var(--espresso);color:var(--foam);box-shadow:0 6px 16px rgba(31,42,34,.22);white-space:nowrap;"
    "line-height:1.25;text-align:center}"
    ".us-chart-tip b{display:block;font:700 14px ui-monospace,monospace}"
    ".us-chart-tip small{display:block;font:500 10.5px ui-monospace,monospace;opacity:.8}"
    ".us-chart-tip small.vol{font-weight:700;opacity:.95;margin:1px 0}"
    ".us-chart-read{min-height:20px;margin-top:6px;font:700 12px ui-monospace,monospace;color:var(--mocha)}"
)

US_PRICE_CHART_JS = r"""
function usChartEn(){return typeof LANG!=="undefined"&&LANG==="en";}
function usChartGeo(rows){
  const hasVol=rows.some(r=>r[2]!=null&&Number(r[2])>0);
  const W=560,L=46,R=8,T=10,B=22,VH=hasVol?46:0,GAP=hasVol?8:0,H=190+VH+GAP;
  const vals=rows.map(x=>Number(x[1])),lo=Math.min(...vals),hi=Math.max(...vals),span=Math.max(.01,hi-lo);
  const priceBottom=H-B-VH-GAP,volTop=H-B-VH,volMax=Math.max(1,...rows.map(r=>Number(r[2])||0));
  const x=i=>L+i/(rows.length-1)*(W-L-R),y=v=>T+(hi-v)/span*(priceBottom-T);
  return {W,H,L,R,T,B,VH,hasVol,lo,hi,priceBottom,volTop,volMax,x,y};
}
function usFmtVol(v){
  if(v==null)return "";
  v=Number(v);
  if(usChartEn())return "Volume "+(v>=1e6?(v/1e6).toFixed(1)+"M":Math.round(v/1e3)+"K")+" shares";
  return "成交量 "+(v>=1e8?(v/1e8).toFixed(2)+" 億股":Math.round(v/1e4).toLocaleString()+" 萬股");
}
function usPriceChart(rows){
  if(!rows||rows.length<2)return "";
  const g=usChartGeo(rows),{W,H,L,R,T,B,lo,hi,x,y}=g,en=usChartEn();
  const pts=rows.map((r,i)=>x(i).toFixed(1)+","+y(r[1]).toFixed(1)).join(" ");
  let vol="";
  if(g.hasVol){
    const bw=Math.max(1,(W-L-R)/rows.length*.7);
    vol=rows.map((r,i)=>{const v=Number(r[2])||0;if(!v)return "";const h=v/g.volMax*g.VH,up=i>0&&Number(r[1])>=Number(rows[i-1][1]);
      return '<rect x="'+(x(i)-bw/2).toFixed(1)+'" y="'+(g.volTop+g.VH-h).toFixed(1)+'" width="'+bw.toFixed(1)+'" height="'+h.toFixed(1)+'" fill="'+(up?"#278153":"#c84335")+'" opacity=".45"/>';}).join("")
      +'<text x="'+(L-5)+'" y="'+(g.volTop+8)+'" text-anchor="end" font-size="9" fill="#888">'+(en?"Vol":"量")+'</text>';
  }
  const base=g.hasVol?g.volTop+g.VH:H-B;
  return '<svg class="us-chart-svg" viewBox="0 0 '+W+' '+H+'" aria-label="'+(en?"Close and volume":"收盤走勢與成交量")+'">'
    +'<text x="'+(L-5)+'" y="15" text-anchor="end" font-size="9" fill="#888">'+hi.toFixed(hi<100?2:0)+'</text>'
    +'<text x="'+(L-5)+'" y="'+g.priceBottom+'" text-anchor="end" font-size="9" fill="#888">'+lo.toFixed(lo<100?2:0)+'</text>'
    +'<line x1="'+L+'" x2="'+(W-R)+'" y1="'+base+'" y2="'+base+'" stroke="#d9c9b3"/>'+vol
    +'<polyline points="'+pts+'" fill="none" stroke="var(--caramel-2)" stroke-width="2"/>'
    +'<line class="us-chart-guide" x1="0" x2="0" y1="'+T+'" y2="'+base+'" stroke="var(--mocha)" stroke-dasharray="3 3" opacity="0"/>'
    +'<circle class="us-chart-dot" cx="0" cy="0" r="4" fill="var(--caramel-2)" stroke="#fff" stroke-width="2" opacity="0"/>'
    +'<text x="'+L+'" y="'+(H-5)+'" font-size="9" fill="#888">'+rows[0][0]+'</text>'
    +'<text x="'+(W-R)+'" y="'+(H-5)+'" text-anchor="end" font-size="9" fill="#888">'+rows[rows.length-1][0]+'</text></svg>'
    +'<div class="us-chart-read">'+(en?"Hover or tap the chart to see date, close and volume.":"滑鼠移到圖上（手機點一下）即可在旁邊看到收盤價與成交量。")+'</div>';
}
function usInitChartHover(svg,rows){
  if(!svg||!rows||rows.length<2||svg.dataset.hoverReady==="1")return;
  svg.dataset.hoverReady="1";
  const g=usChartGeo(rows),{W,L,R,x,y}=g;
  const guide=svg.querySelector(".us-chart-guide"),dot=svg.querySelector(".us-chart-dot");
  const show=clientX=>{
    const rect=svg.getBoundingClientRect();
    let i=Math.round(((clientX-rect.left)/Math.max(1,rect.width)*W-L)/Math.max(1,W-L-R)*(rows.length-1));
    i=Math.max(0,Math.min(rows.length-1,i));
    const price=Number(rows[i][1]),xx=x(i),yy=y(price);
    guide.setAttribute("x1",xx);guide.setAttribute("x2",xx);guide.setAttribute("opacity",".55");
    dot.setAttribute("cx",xx);dot.setAttribute("cy",yy);dot.setAttribute("opacity","1");
    const host=svg.parentElement,m=svg.getScreenCTM();if(!host||!m)return;
    let tip=host.querySelector(".us-chart-tip");
    if(!tip){tip=document.createElement("div");tip.className="us-chart-tip";host.appendChild(tip);}
    const vol=usFmtVol(rows[i][2]);
    tip.innerHTML="<b>"+price.toLocaleString()+"</b>"+(vol?'<small class="vol">'+vol+"</small>":"")+"<small>"+rows[i][0]+"</small>";
    const hr=host.getBoundingClientRect(),px=m.a*xx+m.c*yy+m.e-hr.left,py=m.b*xx+m.d*yy+m.f-hr.top;
    tip.style.display="block";
    const tw=tip.offsetWidth,th=tip.offsetHeight;let left=px+12,top=py-th-10;
    if(left+tw>hr.width-4)left=px-tw-12;if(top<4)top=py+12;
    tip.style.left=Math.max(4,left)+"px";tip.style.top=top+"px";
  };
  const hide=()=>{guide.setAttribute("opacity","0");dot.setAttribute("opacity","0");const tip=svg.parentElement&&svg.parentElement.querySelector(".us-chart-tip");if(tip)tip.style.display="none";};
  svg.addEventListener("pointermove",e=>show(e.clientX));
  svg.addEventListener("pointerdown",e=>{e.preventDefault();show(e.clientX);});
  svg.addEventListener("mouseleave",hide);
}
function usDrawChart(box,rows){
  if(!box||box.dataset.drawn==="1"||!rows||rows.length<2)return;
  box.dataset.drawn="1";box.innerHTML=usPriceChart(rows);
  usInitChartHover(box.querySelector("svg"),rows);
}
"""


PAGE = r"""<!DOCTYPE html>
<html lang="zh-Hant-TW">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<script>
/* 主題必須在第一段 CSS 前套上，開 App 才不會先閃瀏覽器預設白底。 */
(function () {
  var choice = 'auto', root = document.documentElement;
  try {
    var savedTheme = localStorage.getItem('us-cafe-theme-v2');
    if (['auto', 'b', 'd', 'dark'].includes(savedTheme)) choice = savedTheme;
    else if (localStorage.getItem('us-cafe-theme') === 'd') choice = 'd';
  } catch (e) {}
  var dark = false;
  try { dark = matchMedia('(prefers-color-scheme: dark)').matches; } catch (e) {}
  root.dataset.themeMode = choice;
  root.dataset.theme = choice === 'auto' ? (dark ? 'dark' : 'b') : choice;
})();
</script>
<style>
  /* 與 manifest background_color 對齊；插在 Google Fonts／大段 CSS 之前，避免 PWA 啟動白畫面。 */
  html, body { background: #F1EAD9; }
  html[data-theme="d"], html[data-theme="d"] body { background: #E8D8D2; }
  html[data-theme="dark"], html[data-theme="dark"] body { background: #15100C; }
  /* 品牌啟動層：銜接系統 splash → 殼先出現（YouTube/Dcard 同思路） */
  #bootSplash{position:fixed;inset:0;z-index:2147483000;display:flex;align-items:center;justify-content:center;
    background:#F1EAD9;color:#33241A;transition:opacity .32s ease,visibility .32s ease}
  html[data-theme="d"] #bootSplash{background:#E8D8D2;color:#50302F}
  html[data-theme="dark"] #bootSplash{background:#15100C;color:#F1E7D6}
  #bootSplash.is-done{opacity:0;visibility:hidden;pointer-events:none}
  #bootSplash .boot-inner{display:flex;flex-direction:column;align-items:center;gap:14px;
    padding:24px;padding-bottom:max(24px,env(safe-area-inset-bottom))}
  #bootSplash img{width:72px;height:72px;border-radius:var(--radius-container);box-shadow:0 10px 28px rgba(51,36,26,.18);
    background:#fffdf7}
  #bootSplash .boot-title{font:800 20px/1.2 -apple-system,BlinkMacSystemFont,"PingFang TC","Noto Sans TC",sans-serif;
    letter-spacing:.06em}
  #bootSplash .boot-sub{font:600 12px/1.4 -apple-system,BlinkMacSystemFont,"PingFang TC",sans-serif;
    letter-spacing:.18em;opacity:.62;text-transform:uppercase}
  #bootSplash .boot-skel{width:min(220px,70vw);display:grid;gap:8px;margin-top:6px}
  #bootSplash .boot-skel i{display:block;height:10px;border-radius:var(--radius-full);background:rgba(51,36,26,.12);
    animation:bootShimmer 1.1s ease-in-out infinite alternate}
  #bootSplash .boot-skel i:nth-child(2){width:78%;animation-delay:.12s}
  #bootSplash .boot-skel i:nth-child(3){width:56%;animation-delay:.24s}
  @keyframes bootShimmer{from{opacity:.55}to{opacity:1}}
  @media (prefers-reduced-motion:reduce){
    #bootSplash{transition:none}
    #bootSplash .boot-skel i{animation:none}
  }
</style>
<link rel="preload" as="image" href="/icon.png?v=2">
__SEO_HEAD__
<meta name="theme-color" content="#33241A">
<link rel="icon" href="/icon.png?v=2" type="image/png" sizes="any">
<link rel="shortcut icon" href="/icon.png?v=2" type="image/png">
<link rel="apple-touch-icon" href="/icon.png?v=2">
<link rel="manifest" href="/manifest.json">
<meta name="apple-mobile-web-app-title" content="美股咖啡館">
<script>
/* 判斷是不是在 App（加入主畫面／TWA）裡開啟。
   台股切換鈕：只有連到「不同網域」時才隱藏。合併站的 /tw/ 與美股同來源，
   manifest scope 已涵蓋全站，App 內可直接切換且不會冒出網址列。
   在 <head> 就把 class 掛上去，CSS 才來得及在畫面出現前隱藏，不會閃一下才消失。 */
(function(){
  try {
    var inApp = window.matchMedia('(display-mode: standalone)').matches
             || window.matchMedia('(display-mode: fullscreen)').matches
             || window.navigator.standalone === true
             || document.referrer.indexOf('android-app://') === 0;
    if (inApp) {
      document.documentElement.classList.add('in-app');
      // <head> 時 #mktBtn 還沒進 DOM，改讀伺服器注入的同站／跨站網址。
      try {
        var dest = new URL('__MARKET_SWITCH_HREF__' || '', location.href);
        if (dest.origin !== location.origin) {
          document.documentElement.classList.add('in-app-cross-origin');
        }
      } catch (err) {
        document.documentElement.classList.add('in-app-cross-origin');
      }
    }
  } catch (e) {}
})();
</script>
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+TC:wght@400;500;700&family=Noto+Serif+TC:wght@600;700;900&family=Space+Mono:wght@400;700&display=swap" rel="stylesheet">
<style>

  /* 色票、字體、主題 C/D 定義在 static/tokens.css（由 gateway 注入 <head> 最前面）。 */
  html{min-height:100%;background:var(--page-edge);overscroll-behavior-y:none}
  * { box-sizing:border-box; font-family:var(--font-body); }
  body { margin:0; color:var(--espresso);
    background:var(--page-edge) radial-gradient(120% 80% at 50% -10%,var(--page-glow) 0%,var(--milk) 55%,var(--page-edge) 100%);
    min-height:100vh;            /* 舊瀏覽器 fallback */
    min-height:100svh;           /* 手機：網址列展開時的穩定可視高度 */
    min-height:100dvh;           /* 手機：跟著網址列伸縮的實際可視高度 */
    overflow-x:clip;
    overscroll-behavior-y:none;
    -webkit-font-smoothing:antialiased; }
  /* 咖啡館紙紋：登陸門後的首頁／篩選不要跳成一片平米色。 */
  body::before { content:""; position:fixed; inset:0; pointer-events:none; z-index:0;
    opacity:.045; mix-blend-mode:multiply;
    background-image:url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='160' height='160'><filter id='g'><feTurbulence type='fractalNoise' baseFrequency='.85' numOctaves='4' stitchTiles='stitch'/><feColorMatrix values='0 0 0 0 0.38  0 0 0 0 0.26  0 0 0 0 0.14  0 0 0 .5 0'/></filter><rect width='100%' height='100%' filter='url(%23g)'/></svg>"); }
  html[data-theme="d"] body::before { opacity:.04; }
  @media (prefers-reduced-motion:reduce){ body::before { opacity:.02; } }
  .wrap { position:relative; z-index:1; max-width:1440px; margin:0 auto; padding:16px; padding-top:70px;
          padding-bottom:calc(24px + env(safe-area-inset-bottom)); }
  h1, .ptitle { text-align:center; font-family:var(--font-head); font-weight:900; font-size:24px;
       color:var(--espresso); letter-spacing:.04em; margin:0 0 6px; }
  h1::after, .ptitle::after { content:"☕"; display:block; font-size:16px; margin-top:2px; opacity:.7; }
  .artbox .resfilter { margin:14px 0 4px; }
  .alinks { list-style:none; padding:0; margin:0; }
  .alinks li { border-top:1.5px solid var(--grounds); }
  .alinks li:first-child { border-top:none; }
  .alinks a { display:block; text-decoration:none; color:inherit; padding:13px 4px; }
  .alinks a:hover { background:var(--milk); border-radius:var(--radius-element); }
  .alinks .atag { display:inline-block; font-size:11px; font-weight:700; color:#fff;
                  background:var(--caramel); border-radius:var(--radius-full); padding:2px 10px; }
  .alinks .atitle { font-weight:800; font-size:16px; color:var(--espresso);
                    margin:6px 0 3px; line-height:1.5; }
  .alinks .asum { font-size:13.5px; color:var(--mocha); line-height:1.75; margin:0; }
  .alinks .adate { font-family:var(--font-num); font-size:11px; color:var(--caramel-2); }
  /* 功能頁的收合說明：預設收起，點一下展開。內容在 HTML 裡，爬蟲照樣讀得到 */
  .pgintro { max-width:560px; margin:0 auto 14px; background:var(--foam);
             border:1.5px solid var(--grounds); border-radius:var(--radius-container); overflow:hidden; }
  .pgintro > summary { list-style:none; cursor:pointer; padding:13px 44px 13px 18px;
             position:relative; font-family:var(--font-head); font-weight:700;
             font-size:14.5px; color:var(--espresso); line-height:1.6; }
  .pgintro > summary::-webkit-details-marker { display:none; }
  .pgintro > summary::after { content:"▸"; position:absolute; right:18px; top:50%;
             transform:translateY(-50%); color:var(--caramel); font-size:17px;
             transition:transform .18s; }
  .pgintro[open] > summary::after { transform:translateY(-50%) rotate(90deg); }
  .pgintro > summary:hover { background:var(--milk); }
  .pgintro-b { padding:2px 18px 16px; border-top:1px solid var(--grounds); }
  .pgintro-b p { margin:11px 0 0; font-size:14px; color:#555; line-height:1.95; }
  .pgintro-b b { color:var(--espresso); }
  .ui-state { max-width:560px; margin:12px auto; min-height:0; padding:12px 14px; border-radius:var(--radius-element); background:var(--milk); color:var(--mocha); text-align:left; }
  .ui-state::before { display:inline-block; width:20px; }
  .ui-state.ui-loading::before { content:"☕"; animation:uiPulse 1s ease-in-out infinite alternate; }
  .ui-state.ui-empty::before { content:"○"; }.ui-state.ui-error { background:rgba(203,75,58,.08); color:var(--up); }
  .ui-state.ui-error::before { content:"!"; font-weight:900; }.ui-state.ui-stale::before { content:"↻"; }
  @keyframes uiPulse { to { opacity:.35; transform:translateY(-1px); } }
  @media(prefers-reduced-motion:reduce){.ui-state.ui-loading::before{animation:none}}
  .screen-summary { max-width:560px; margin:0 auto 10px; padding:10px 13px; border-radius:var(--radius-element); background:var(--milk); color:var(--mocha); font-size:12.5px; line-height:1.65; display:flex; justify-content:space-between; gap:10px; align-items:center; }
  .screen-summary b { color:var(--espresso); }
  .card { background:var(--foam); border:1.5px solid var(--grounds); border-radius:var(--radius-page);
          padding:16px 18px; margin-bottom:14px; box-shadow:var(--shadow);
          max-width:560px; margin-left:auto; margin-right:auto; }
  .card h2 { font-family:var(--font-head); font-size:16px; font-weight:700; margin:0 0 12px;
             color:var(--espresso); border-left:4px solid var(--caramel); padding-left:10px; }
  /* 選項＝點餐票 chip（Round 3：再放大一點，比較好點） */
  label.opt { display:inline-flex; align-items:center; gap:6px; padding:12px 18px;
              margin:0 8px 8px 0; border-radius:var(--radius-full); cursor:pointer; font-size:14.5px;
              min-height:44px; color:var(--mocha); background:var(--milk); border:1.5px solid var(--grounds);
              transition:all .15s ease; }
  label.opt:hover { border-color:var(--caramel); }
  label.opt input[type=radio] { position:absolute; opacity:0; width:0; height:0; }
  label.opt:has(input:checked) { background:var(--caramel); border-color:var(--caramel);
              color:#fff; font-weight:500; box-shadow:0 6px 16px -8px rgba(165,108,36,.7); }
  label.opt:has(input:checked)::before { content:"✓"; font-size:11px; }
  /* 步驟編號徽章 */
  .stepno { font-family:var(--font-num); font-weight:700; font-size:12px; color:var(--caramel);
            border:1.5px solid var(--caramel); border-radius:var(--radius-inner); padding:1px 7px; margin-right:9px; }
  .screen-grid { max-width:560px; margin:0 auto 14px; display:grid; grid-template-columns:1fr 1fr; gap:10px; }
  .screen-grid .card { margin:0; min-width:0; }
  /* 拉回篩選：桌面版使用寬版雙欄，善用左右空間；手機維持單欄。 */
  #p3 .pullback-screen-grid { max-width:920px; gap:14px; }
  #p3 .pullback-screen-grid > .card { height:100%; }
  #p3 .screen-summary, #p3 .screen-tools { max-width:920px; }
  @media(max-width:760px){ #p3 .pullback-screen-grid { grid-template-columns:1fr; max-width:560px; } }
  .screen-advanced { max-width:560px; margin:0 auto 14px; }
  @media(max-width:600px){ .screen-grid { grid-template-columns:1fr; } }
  /* 豆子強度 */
  .beans { display:inline-flex; gap:3px; vertical-align:middle; }
  .beans i { width:7px; height:7px; border-radius:50%; background:var(--grounds); display:inline-block; }
  .beans i.on { background:var(--caramel); }
  /* 菜單首頁 */
  .brandhead { text-align:center; padding:8px 0 4px; }
  .brandhead .cup { font-size:34px; }
  .brandhead .btitle { font-family:var(--font-head); font-weight:900; font-size:26px;
                       text-align:center; letter-spacing:.02em; }
  .brandhead .btitle::after { content:none; }
  .brandhead .btitle {
            letter-spacing:.05em; margin-top:2px; }
  .brandhead .bsub { font-family:var(--font-num); font-size:11px; letter-spacing:.22em;
            text-transform:uppercase; color:var(--caramel-2); margin-top:4px; }
  .brandhead .bstatus { display:inline-flex; align-items:center; gap:8px; margin-top:10px;
            font-family:var(--font-num); font-size:12px; color:var(--mocha); }
  .brandhead .bstatus .dot { width:9px; height:9px; border-radius:50%; background:var(--down);
            box-shadow:0 0 0 3px rgba(74,124,100,.18); }
  .brandhead .bstatus .stat { font-weight:700; letter-spacing:.14em; color:var(--down); }
  .brandhead .bstatus .sep { color:var(--grounds); }
  .brandhead .bstatus.closed .dot { background:var(--caramel-2);
            box-shadow:0 0 0 3px rgba(165,108,36,.16); }
  .brandhead .bstatus.closed .stat { color:var(--caramel-2); }
  .menu-label { display:flex; align-items:center; gap:12px; max-width:560px; margin:22px auto 12px;
            font-family:var(--font-head); font-weight:700; font-size:13px; color:var(--mocha);
            letter-spacing:.16em; }
  .menu-label::after { content:""; flex:1; height:1px; background:var(--grounds); }
  .menu-item { display:flex; align-items:center; gap:14px; width:100%; max-width:560px;
            margin:0 auto 12px; text-align:left; background:var(--foam);
            border:1.5px solid var(--grounds); border-radius:var(--radius-page); padding:15px 16px; cursor:pointer;
            transition:transform .18s ease, border-color .18s ease, box-shadow .18s ease; }
  .menu-item:hover { transform:translateY(-2px); border-color:var(--caramel); box-shadow:var(--shadow); }
  .menu-item .ic { width:46px; height:46px; flex:0 0 46px; border-radius:var(--radius-container); display:grid;
            place-items:center; font-size:23px; background:rgba(198,138,62,.12); }
  .menu-item .body { flex:1; min-width:0; }
  .menu-item .nm { font-family:var(--font-head); font-weight:700; font-size:17px; letter-spacing:.02em; }
  .menu-item .ds { font-size:12.5px; color:var(--mocha); margin-top:2px; }
  .menu-item .mt { display:flex; align-items:center; gap:8px; margin-top:8px; }
  .menu-item .st { font-family:var(--font-num); font-size:10.5px; color:var(--mocha); letter-spacing:.06em; }
  .menu-item .chev { color:var(--caramel); font-size:22px; }
  /* 會員專區：Discord 按鈕與文章卡 */
  .dc-btn { display:inline-block; background:var(--caramel); color:#fff; font-family:var(--font-head);
            font-weight:700; font-size:16px; padding:12px 26px; border-radius:var(--radius-element); text-decoration:none; }
  .dc-btn:hover { background:var(--caramel-2); }
  .art { border:1px solid var(--grounds); border-radius:var(--radius-element); padding:12px 14px; margin-top:12px; background:var(--foam); }
  .art .atag { display:inline-block; font-family:var(--font-num); font-size:11px; color:var(--caramel-2);
            border:1px solid var(--caramel); border-radius:var(--radius-inner); padding:1px 8px; margin-bottom:7px; }
  .art h3 { margin:0 0 6px; font-size:16px; color:var(--espresso); }
  .art p { margin:0; font-size:14px; color:#555; line-height:1.85; }
  details.art > summary { list-style:none; cursor:pointer; position:relative; padding-right:22px; }
  details.art > summary::-webkit-details-marker { display:none; }
  details.art > summary::after { content:"▸"; position:absolute; right:2px; top:2px;
            color:var(--caramel); font-size:14px; transition:transform .15s; }
  details.art[open] > summary::after { transform:rotate(90deg); }
  .art .asum { color:var(--mocha); font-size:13.5px; }
  .art .adate { display:block; margin-top:6px; font-family:var(--font-num);
            font-size:11.5px; color:var(--mocha); }
  .artbody { margin-top:12px; padding-top:12px; border-top:1px solid var(--grounds); }
  .artbody h3 { font-size:16px; color:var(--caramel-2); margin:16px 0 8px; }
  .artbody h4 { font-size:14.5px; color:var(--espresso); margin:14px 0 6px; }
  .artbody p { margin:0 0 10px; font-size:14.5px; color:#555; line-height:1.9; }
  .artbody ul { margin:0 0 12px; padding-left:20px; }
  .artbody li { font-size:14.5px; color:#555; line-height:1.9; margin-bottom:4px; }
  .artbody b { color:var(--espresso); }
  .alinks { list-style:none; padding:0; margin:14px 0 0; }
  .alinks li { margin:0 0 12px; }
  .alinks a { display:block; padding:14px 16px; border:1.5px solid var(--grounds);
              border-radius:var(--radius-container); background:var(--foam); color:inherit; text-decoration:none;
              transition:border-color .15s,transform .15s; }
  .alinks a:hover { border-color:var(--caramel); transform:translateY(-1px); }
  .alinks .atag { display:inline-block; font-family:var(--font-num); font-size:11px;
                  color:var(--caramel-2); border:1px solid var(--caramel);
                  border-radius:var(--radius-full); padding:1px 8px; margin-bottom:7px; }
  .alinks .atitle { font-family:var(--font-head); font-weight:800; font-size:17px; }
  .alinks .asum { margin:6px 0 0; color:var(--mocha); font-size:13.5px; line-height:1.8; }
  .alinks .adate { display:block; margin-top:7px; color:var(--mocha);
                   font-family:var(--font-num); font-size:11.5px; }
  /* 總體經濟數據 */
  .macro-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; }
  .macro-countries,.macro-yields { display:contents; }
  .mstat { background:var(--milk); border:1px solid var(--grounds); border-radius:var(--radius-element); padding:12px 14px; }
  .mstat .ml { font-size:12.5px; color:var(--mocha); }
  .mstat .mv { font-family:var(--font-num); font-size:22px; font-weight:700; color:var(--espresso); margin-top:4px; }
  .mstat .mv small { font-size:12px; color:var(--mocha); font-weight:400; margin-left:3px; }
  .mstat .msub { font-family:var(--font-num); font-size:11.5px; color:var(--mocha); margin-top:5px; }
  .mstat .mnote { font-family:var(--font-head); font-weight:700; font-size:14px; margin-top:3px; }
  .yield-chart { width:100%; height:auto; display:block; overflow:visible; }
  .yield-chart-head { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }
  .yield-chart-head h2 { margin:0; }
  .yield-periods { display:flex; border:1px solid var(--grounds); border-radius:var(--radius-element); overflow:hidden; }
  .yield-periods button { border:0; border-right:1px solid var(--grounds); background:var(--cream); color:var(--mocha); font:inherit; font-size:12px; font-weight:700; padding:7px 12px; cursor:pointer; }
  .yield-periods button:last-child { border-right:0; }
  .yield-periods button:hover { background:var(--latte); }
  .yield-periods button.on { background:var(--espresso); color:#fff; }
  .yield-legend { display:flex; gap:16px; flex-wrap:wrap; margin:8px 0 2px; font-size:12px; color:var(--mocha); }
  .yield-legend i { display:inline-block; width:18px; height:3px; margin-right:5px; vertical-align:middle; border-radius:var(--radius-inner); }
  .yield-period-change { margin:10px 0 4px; padding:10px 12px; border:1px solid var(--grounds); border-radius:var(--radius-element); background:var(--milk); }
  .yield-period-change-title { font-size:11.5px; font-weight:800; color:var(--mocha); margin-bottom:7px; }
  .yield-change-grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; }
  .yield-change-item { min-width:0; }
  .yield-change-main { display:flex; align-items:baseline; gap:7px; flex-wrap:wrap; }
  .yield-change-key { font-size:12px; font-weight:800; color:var(--mocha); }
  .yield-change-value { font-family:var(--font-num); font-size:17px; color:var(--espresso); }
  .yield-change-range { display:block; margin-top:2px; font-family:var(--font-num); font-size:11px; color:var(--mocha); white-space:nowrap; }
  @media(max-width:520px){
    .yield-change-grid { grid-template-columns:1fr; gap:7px; }
    .yield-change-item { display:flex; justify-content:space-between; align-items:baseline; gap:10px; }
    .yield-change-range { margin-top:0; }
  }
  .broad-inflation-stat .mv { margin-bottom:10px; }
  .broad-source-line { display:block; margin-top:4px; font-size:13px; line-height:1.45; font-weight:800; color:var(--espresso); }
  .macro-yields>.yield-spread-card { grid-column:1/-1; }
  .yield-spread-note { margin:8px 0 0; color:var(--mocha); font-size:11px; line-height:1.6; }
  .yield-findings { margin:8px 0 0; padding-left:20px; }
  .yield-findings li { color:#555; line-height:1.7; margin:5px 0; }
  .yield-findings li.alert { color:#9b3f2d; font-weight:700; }
  .eps-half { margin-top:6px; }
  .eps-half summary { cursor:pointer; color:var(--caramel-2); font-size:11.5px; white-space:nowrap; }
  .eps-half-grid { display:grid; grid-template-columns:repeat(2,minmax(88px,1fr)); gap:5px; margin-top:6px; min-width:190px; }
  .eps-half-grid span { display:flex; justify-content:space-between; gap:8px; padding:5px 7px; border-radius:var(--radius-inner); background:var(--milk); color:var(--mocha); font-size:11.5px; }
  .eps-half-grid b { color:var(--espresso); font-family:var(--font-num); }
  /* 公司欄原本會裁切溢出內容；半年度面板改為撐開表格，外層可橫向捲動。 */
  .res-wide td:has(.eps-half) { max-width:none; overflow:visible; text-overflow:clip; }
  .res-wide .eps-half-grid { width:270px; min-width:270px; }
  .res-cards .eps-half-grid { width:100%; min-width:0; }
  /* 推播：股票搜尋選擇器 */
  .stockpick { position:relative; }
  .stockpick input { width:100%; padding:11px; font-size:15px; border:1.5px solid var(--grounds);
            border-radius:var(--radius-element); background:#fff; box-sizing:border-box; font-family:inherit; }
  .stockpick input:focus { outline:none; border-color:var(--caramel); }
  .suggest { display:none; position:absolute; z-index:30; left:0; right:0; top:100%;
            margin-top:4px; max-height:240px; overflow-y:auto; background:#fff;
            border:1.5px solid var(--grounds); border-radius:var(--radius-element); box-shadow:var(--shadow); }
  .suggest.show { display:block; }
  .suggest div { padding:10px 12px; cursor:pointer; font-size:14.5px; color:var(--espresso);
            border-bottom:1px solid var(--milk); }
  .suggest div:last-child { border-bottom:none; }
  .suggest div:hover, .suggest div.on { background:var(--milk); }
  .suggest div b { font-family:var(--font-num); margin-right:8px; color:var(--caramel-2); }
  .suggest .empty { color:var(--mocha); cursor:default; }
  .picked { margin-top:8px; padding:9px 12px; background:var(--milk); border-radius:var(--radius-element);
            font-size:14.5px; color:var(--espresso); display:flex; justify-content:space-between;
            align-items:center; }
  .picked .clr { color:var(--caramel-2); cursor:pointer; font-size:13px; }
  /* ---- 名言卡（與台股版同一套樣式）---- */
  .qcard { max-width:560px; margin:0 auto 16px; background:var(--foam);
           border:1.5px solid var(--grounds); border-radius:var(--radius-page);
           padding:22px 24px 20px; box-shadow:var(--shadow); position:relative;
           overflow:hidden; }
  .qcard::before { content:"\\201C"; position:absolute; top:-18px; right:14px;
           font-family:var(--font-head); font-size:110px; line-height:1;
           color:var(--grounds); opacity:.55; }
  .qcard .qtag { display:inline-block; font-size:11.5px; color:var(--caramel-2);
           border:1px solid var(--caramel); border-radius:var(--radius-inner); padding:2px 9px;
           margin-bottom:12px; position:relative; }
  .qcard .qtext { font-family:var(--font-head); font-weight:500; font-size:17.5px;
           line-height:2; color:var(--espresso); position:relative; }
  .qcard .qlist { position:relative; margin:0; padding:0; list-style:none; }
  .qcard .qlist li { font-family:var(--font-head); font-weight:500; font-size:16.5px;
           line-height:1.9; color:var(--espresso); padding-left:20px; position:relative;
           margin-bottom:10px; }
  .qcard .qlist li:last-child { margin-bottom:0; }
  .qcard .qlist li::before { content:"—"; position:absolute; left:0; top:0;
           color:var(--caramel); }
  .qcard .qfoot { display:flex; justify-content:space-between; align-items:center;
           margin-top:16px; padding-top:12px; border-top:1px solid var(--grounds);
           font-size:12px; color:var(--mocha); position:relative; }
  .qcard .qnum { font-family:var(--font-num); }
  .qmore-wrap { max-width:560px; margin:2px auto 18px; text-align:center; }
  .qmore { font-family:var(--font-head); font-weight:700; font-size:14.5px;
           color:var(--caramel-2); background:var(--milk);
           border:1.5px solid var(--grounds); border-radius:var(--radius-element);
           padding:10px 22px; cursor:pointer; transition:all .15s; }
  .qmore:hover { background:var(--caramel); color:#fff; border-color:var(--caramel); }
  .qmore:disabled { opacity:.5; cursor:default; background:var(--milk);
           color:var(--mocha); border-color:var(--grounds); }
  .qcard.qnew { animation:qFadeIn .45s ease-out; }
  @keyframes qFadeIn {
    from { opacity:0; transform:translateY(10px); }
    to   { opacity:1; transform:translateY(0); }
  }
  @media (prefers-reduced-motion: reduce){ .qcard.qnew { animation:none; } }
  .qsrc { max-width:560px; margin:4px auto 0; text-align:center; font-size:12.5px;
          color:var(--mocha); line-height:1.9; }
  @media (max-width:520px){
    .qcard { padding:18px 18px 16px; border-radius:var(--radius-container); }
    .qcard .qtext { font-size:16.5px; line-height:1.95; }
  }
  /* ---- 均線扣抵法 ---- */
  .ded-grid { display:grid; grid-template-columns:repeat(2,1fr); gap:10px; }
  .ded-i { background:var(--foam); border:1px solid var(--grounds);
           border-radius:var(--radius-element); padding:9px 11px; }
  .ded-i .k { font-size:11.5px; color:var(--mocha); font-weight:700; }
  .ded-i .v { font-size:18px; font-weight:700; font-family:var(--font-num);
           color:var(--espresso); margin:2px 0 1px; }
  .ded-i .n { font-size:11.5px; color:var(--mocha); line-height:1.5; }
  .ded-note { font-size:13px; color:var(--mocha); margin:10px 0; line-height:1.7; }
  .ded-note b { color:var(--espresso); font-family:var(--font-num); }
  .ded-rows { background:var(--milk); border-radius:var(--radius-element); padding:4px 12px; }
  .ded-rows div { display:flex; justify-content:space-between; align-items:baseline;
           gap:10px; padding:9px 0; border-bottom:1px solid rgba(107,85,64,.12);
           font-size:13.5px; color:var(--mocha); }
  .ded-rows div:last-child { border-bottom:none; }
  .ded-rows b { font-size:19px; color:var(--caramel-2); font-family:var(--font-num); }
  .ded-rows small.ded-pos { color:var(--up); font-weight:700; }
  .ded-rows small.ded-neg-v { color:var(--down); font-weight:700; }
  .ded-rows .ded-over { font-size:13.5px; color:var(--mocha); }
  .ded-rows b.ded-done { font-size:16px; color:var(--down); }
  .ded-neg { margin-top:9px; font-size:12px; color:var(--mocha); line-height:1.75;
           background:rgba(203,75,58,.07); border-radius:var(--radius-inner); padding:8px 11px; }
  .ded-warn { max-width:560px; margin:14px auto 0; font-size:12.5px; color:var(--mocha);
              line-height:1.8; background:var(--foam); border:1px solid var(--grounds);
              border-radius:var(--radius-element); padding:10px 13px; }
  .ded-backtest-kpis{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:10px 0}.ded-backtest-kpi{padding:10px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--milk);font-size:11px;color:var(--mocha)}.ded-backtest-kpi b{display:block;margin-top:4px;font:800 20px var(--font-num);color:var(--espresso)}.ded-backtest-table{width:100%;border-collapse:collapse;font-size:12px}.ded-backtest-table th,.ded-backtest-table td{padding:8px 7px;border-bottom:1px solid var(--grounds);text-align:left;vertical-align:top}.ded-backtest-table th{color:var(--mocha);font-size:11px}.ded-backtest-method{font-size:11.5px;color:var(--mocha);line-height:1.7;margin:10px 0}.ded-backtest-section-title{margin:18px 0 6px;font-size:14px;color:var(--espresso)}.ded-backtest-reading{margin:8px 0 10px;padding:9px 11px;border-left:4px solid var(--caramel);background:var(--foam);font-size:11.5px;line-height:1.7;color:var(--mocha)}
  @media (max-width:640px){ .ded-grid { grid-template-columns:1fr; } }
  @media (max-width:640px){.ded-backtest-kpis{grid-template-columns:1fr}.ded-backtest-table{font-size:11px}}
  /* ---- 風控管理 ---- */
  .chip { display:inline-flex; align-items:center; gap:6px; padding:6px 10px;
            background:var(--milk); border:1px solid var(--grounds); border-radius:var(--radius-full);
            font-family:var(--font-num); font-weight:700; font-size:14px; }
  .chip i { font-style:normal; cursor:pointer; color:var(--mocha); font-size:12px; }
  .chip i:hover { color:var(--up); }
  .rk-card { padding:16px 18px; }
  .rk-h { display:flex; align-items:baseline; gap:9px; }
  .rk-h b { font-family:var(--font-num); font-size:19px; color:var(--espresso); }
  .rk-h span { font-size:14px; color:var(--mocha); flex:1; }
  .rk-h i { font-style:normal; cursor:pointer; color:var(--mocha); font-size:13px; }
  .rk-sub { font-size:12.5px; color:var(--mocha); margin:3px 0 12px;
            font-family:var(--font-num); }
  .rk-grid { display:grid; grid-template-columns:repeat(2,1fr); gap:10px; }
  .rk-i { background:var(--foam); border:1px solid var(--grounds);
            border-radius:var(--radius-element); padding:9px 11px; }
  .rk-i .k { font-size:11.5px; color:var(--mocha); font-weight:700; }
  .rk-i .v { font-size:17px; font-weight:700; font-family:var(--font-num);
            color:var(--espresso); margin:2px 0 1px; }
  .rk-i .v small { font-family:var(--font-num); font-size:12px; color:var(--mocha); }
  .rk-i .n { font-size:11px; color:var(--mocha); line-height:1.5; }
  .rk-entry { display:flex; align-items:center; gap:9px; margin-top:12px; }
  .rk-entry span { font-size:13px; color:var(--mocha); font-weight:700; white-space:nowrap; }
  .rk-entry input { flex:1; padding:9px 11px; font-size:15px; font-family:var(--font-num);
            border:1.5px solid var(--grounds); border-radius:var(--radius-element); background:#fff;
            box-sizing:border-box; }
  .rk-entry input:focus { outline:none; border-color:var(--caramel); }
  .rk-stops { display:grid; grid-template-columns:repeat(2,1fr); gap:8px; margin-top:10px;
            background:var(--milk); border-radius:var(--radius-element); padding:10px 12px; }
  .rk-stops div { display:flex; justify-content:space-between; align-items:baseline; gap:8px; }
  .rk-stops span { font-size:12px; color:var(--mocha); }
  .rk-stops b { font-family:var(--font-num); font-size:15px; color:var(--espresso); }
  .rk-hint { margin-top:10px; font-size:12.5px; color:var(--mocha); line-height:1.7; }
  .rk-analysis{margin-top:12px;border-top:1px solid var(--grounds);padding-top:9px}.rk-analysis>summary{cursor:pointer;font-weight:800;color:var(--espresso)}
  .rk-rs-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:7px;margin:9px 0}.rk-rs-grid div{padding:9px;border-radius:var(--radius-element);background:var(--milk);text-align:center}.rk-rs-grid small{display:block;color:var(--mocha);font-size:10.5px}.rk-rs-grid b{font:700 18px var(--font-num)}
  @media (max-width:640px){
    .rk-grid, .rk-stops { grid-template-columns:1fr; }
  }
  /* 載入中：泡咖啡冒煙動畫 */
  .brewbox { position:relative; width:64px; height:60px; }
  .brewbox .steam { position:absolute; top:0; width:5px; height:20px; border-radius:var(--radius-inner);
             background:linear-gradient(to top, rgba(107,85,64,.42), rgba(107,85,64,0));
             animation:steamUp 2.4s ease-in-out infinite; }
  .brewbox .steam.s1 { left:17px; animation-delay:0s; }
  .brewbox .steam.s2 { left:29px; animation-delay:.5s; height:24px; }
  .brewbox .steam.s3 { left:41px; animation-delay:1s; }
  .brewbox .cup { position:absolute; bottom:6px; left:8px; width:40px; height:28px;
             background:var(--espresso); border-radius:0 0 var(--radius-container) var(--radius-container); }
  .brewbox .cup::before { content:""; position:absolute; top:-4px; left:0; width:40px; height:8px;
             border-radius:50%; background:var(--coffee, #6F4A2E); }
  .brewbox .handle { position:absolute; bottom:12px; left:47px; width:13px; height:14px;
             border:3.5px solid var(--espresso); border-left:none; border-radius:0 var(--radius-element) var(--radius-element) 0; }
  .brewbox .saucer { position:absolute; bottom:0; left:2px; width:52px; height:5px;
             border-radius:var(--radius-inner); background:var(--grounds); }
  @keyframes steamUp {
    0%   { opacity:0; transform:translateY(6px) scaleX(.8); }
    35%  { opacity:.9; }
    100% { opacity:0; transform:translateY(-14px) scaleX(1.3); }
  }
  @media (prefers-reduced-motion: reduce) {
    .brewbox .steam { animation:none; opacity:.5; }
  }
  /* 載入中彈窗 */
  #brewModal { display:none; position:fixed; inset:0; z-index:200;
            background:rgba(51,36,26,.45); align-items:center; justify-content:center;
            padding:24px; backdrop-filter:blur(2px); }
  #brewModal.show { display:flex; }
  #brewModal .bm-box { background:var(--foam); border:1.5px solid var(--grounds);
            border-radius:var(--radius-page); box-shadow:0 12px 40px rgba(51,36,26,.28);
            padding:22px 26px 20px; width:100%; max-width:330px; text-align:center; }
  #brewModal .bm-title { font-family:var(--font-head); font-weight:700; font-size:16px;
            color:var(--espresso); }
  #brewModal .bm-msg { font-size:14px; color:var(--mocha); line-height:1.7; margin-top:2px;
            min-height:44px; display:flex; align-items:center; justify-content:center; }
  #brewModal .bar { margin-top:12px; }
  #brewModal .bm-pct { font-family:var(--font-num); font-weight:700; font-size:13px;
            color:var(--caramel-2); margin-top:6px; }
  .menu-item.beta .nm::after { content:"測試中"; font-family:var(--font-body); font-weight:500;
            font-size:10px; color:var(--caramel-2); background:rgba(198,138,62,.14); border-radius:var(--radius-inner);
            padding:2px 6px; margin-left:8px; vertical-align:2px; }
  .gobtn { display:block; width:100%; max-width:560px; margin:0 auto; padding:15px; font-size:16px;
        font-family:var(--font-head); font-weight:700; letter-spacing:.08em; color:#fff;
        background:linear-gradient(135deg,var(--caramel),var(--caramel-2)); border:none;
        border-radius:var(--radius-container); cursor:pointer; box-shadow:0 12px 26px -12px rgba(165,108,36,.8);
        transition:transform .15s ease; }
  .gobtn:hover { transform:translateY(-1px); }
  .gobtn:disabled { background:#cbb18a; box-shadow:none; transform:none; }
  .status { text-align:center; margin:14px 0; color:var(--mocha); font-size:14px; min-height:20px; }
  #p1 > .status,#p3 > .status { max-width:560px; margin:14px auto; }
  table { width:100%; border-collapse:collapse; font-size:13px; background:var(--foam);
          border-radius:var(--radius-container); overflow:hidden; box-shadow:var(--shadow); }
  /* 長期成長股列表的排序切換鈕 */
  .segbar { display:flex; gap:8px; margin:0 0 12px; flex-wrap:wrap; }
  .segbtn { padding:8px 14px; border:1px solid var(--grounds); background:var(--foam);
            border-radius:var(--radius-full); font-size:13px; cursor:pointer; color:inherit;
            font-family:inherit; }
  .segbtn:hover { border-color:var(--caramel); }
  .segbtn.active { background:var(--caramel); border-color:var(--caramel); color:#fff; }
  /* ⚠️⚠️ 這裡**不用表格**。六欄的表格在手機上一定要左右橫拉，
     而 .res-wide 在 640px 以下是 display:none（要另外維護一套卡片版）。
     改用單列 grid：左邊名稱可省略號截斷、右邊數字靠右，
     **任何寬度都不需要橫向捲動**，桌機手機共用同一份版面。 */
  .growlist { display:flex; flex-direction:column; gap:6px; }
  .growrow { display:grid; grid-template-columns:30px minmax(0,1fr) auto;
             align-items:center; gap:10px; padding:10px 12px;
             background:var(--foam); border:1px solid var(--grounds);
             border-radius:var(--radius-element); }
  .growrow.top { border-color:var(--caramel); }
  /* 跑贏大盤 */
  .beatsum { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px; }
  .beattile { border:1px solid var(--grounds); border-radius:var(--radius-element); padding:10px 12px; background:var(--foam);
              cursor:pointer; text-align:left; font:inherit; color:inherit; min-width:0; }
  .beattile:hover { border-color:var(--caramel); }
  .beattile.active { border-color:var(--caramel); box-shadow:inset 0 0 0 1px var(--caramel); }
  .beattile .bt-k { display:block; font-size:12px; font-weight:800; color:var(--mocha); }
  .beattile .bt-n { display:block; font-family:var(--font-num); font-size:21px; color:var(--espresso); margin:2px 0; }
  .beattile .bt-s { display:block; font-size:11.5px; color:var(--mocha); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .beatopts { display:flex; flex-wrap:wrap; gap:8px 18px; align-items:center; margin:12px 0 0; font-size:14px; }
  .beatopts label { display:inline-flex; align-items:center; gap:6px; cursor:pointer; }
  .beatopts select { font:inherit; padding:5px 8px; border:1px solid var(--grounds); border-radius:var(--radius-inner); background:var(--foam); color:inherit; max-width:100%; }
  .beatlist { display:flex; flex-direction:column; gap:6px; }
  .beatrow { display:grid; grid-template-columns:34px minmax(0,1fr) auto; gap:4px 10px; align-items:center;
             padding:10px 12px; border:1px solid var(--grounds); border-radius:var(--radius-element); background:var(--foam);
             text-decoration:none; color:inherit; }
  .beatrow:hover { border-color:var(--caramel); }
  .beatrk { font-family:var(--font-num); font-size:12px; color:var(--mocha); text-align:center; }
  .beatmid { min-width:0; }
  .beatname { font-weight:800; color:var(--espresso); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .beatind { font-size:12px; color:var(--mocha); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .beatval { text-align:right; }
  .beatval b { display:block; font-family:var(--font-num); font-size:17px; }
  .beatval b.up { color:var(--up); } .beatval b.down { color:var(--down); }
  .beatval small { display:block; font-size:11.5px; color:var(--mocha); white-space:nowrap; }
  .beatpills { grid-column:2/4; display:flex; flex-wrap:wrap; gap:4px; }
  .beatpill { font-family:var(--font-num); font-size:11.5px; padding:2px 8px; border-radius:var(--radius-full);
              border:1px solid var(--grounds); color:var(--mocha); }
  .beatpill.win { border-color:var(--up); color:var(--up); }
  .beatpill.sel { font-weight:800; }
  .beatnote { font-size:12px; color:var(--mocha); line-height:1.6; margin:10px 0 0; }
  @media(max-width:560px){ .beatsum { grid-template-columns:repeat(2,minmax(0,1fr)); } }
  .growrk { font-size:12px; opacity:.5; text-align:right; font-variant-numeric:tabular-nums; }
  /* ⚠️ minmax(0,1fr) 不能寫成 1fr —— grid 項目的最小尺寸預設是內容寬度，
     寫 1fr 的話長公司名會把整列撐開，省略號永遠不會生效。 */
  .growmid { min-width:0; }
  .growsym { font-weight:700; font-size:14px; }
  .growsym a { color:inherit; text-decoration:underline; text-decoration-color:var(--grounds); text-underline-offset:3px; }
  .growsym a:hover { color:var(--caramel-2); text-decoration-color:currentColor; }
  .growname { font-size:12px; opacity:.6; overflow:hidden;
              text-overflow:ellipsis; white-space:nowrap; }
  .growval { text-align:right; font-variant-numeric:tabular-nums; }
  .growtot { font-weight:700; font-size:15px; }
  .growsub { font-size:11px; opacity:.6; margin-top:1px; }
  @media (max-width:420px){
    .growname { font-size:11px; }
    .growtot { font-size:14px; }
  }
  /* 結果版面：預設是咖啡館菜單卡，不是 10 欄試算表。窄屏改成可點開卡片。 */
  #p1 #result1, #p3 #result3 { min-width:0; max-width:100%; }
  .res-cafe { background:linear-gradient(180deg,color-mix(in srgb,var(--foam) 86%,#F6EAD6),var(--foam));
              border:1.5px solid var(--grounds); border-radius:var(--radius-page); padding:14px 14px 10px;
              box-shadow:var(--shadow), inset 0 1px 0 rgba(255,255,255,.55); }
  .res-wide { overflow-x:visible; max-width:100%; min-width:0; }
  .res-wide table { width:100%; min-width:0; table-layout:auto; border-collapse:separate; border-spacing:0; }
  .res-wide th, .res-wide td { overflow:visible; text-overflow:clip; }
  #p1 .res-wide th, #p3 .res-wide th {
    background:color-mix(in srgb,var(--milk) 70%,var(--foam)); color:var(--espresso);
    border-bottom:2px solid var(--caramel); font-size:12.5px; letter-spacing:.04em; }
  #p1 .res-wide td, #p3 .res-wide td { background:transparent; white-space:normal; }
  #p1 .res-wide .res-main td, #p3 .res-wide .res-main td { padding:14px 10px; border-bottom:1px solid color-mix(in srgb,var(--grounds) 55%,transparent); }
  .res-co { display:flex; flex-direction:column; gap:2px; text-decoration:none; color:inherit; }
  .res-co b { font-family:var(--font-num); font-size:15px; color:var(--espresso); }
  .res-co span { font-size:13px; color:var(--mocha); font-weight:600; }
  a.res-co:hover b, a.res-co:hover span { color:var(--caramel-2); text-decoration:underline; text-underline-offset:3px; }
  .res-why { font-size:12.5px; color:var(--mocha); font-weight:500; line-height:1.5; max-width:28ch; text-align:left; }
  .res-more { margin-left:8px; border:1px solid var(--grounds); background:var(--milk); color:var(--caramel-2);
              border-radius:var(--radius-full); padding:4px 10px; font:700 11px var(--font-body); cursor:pointer; white-space:nowrap; }
  .res-more:hover { border-color:var(--caramel); }
  .res-detail td { text-align:left; background:var(--milk); border-bottom:1px solid var(--grounds); }
  .res-detail .scard-body { padding:4px 2px 8px; }
  .res-cards { display:none; }
  @media (max-width:640px){
    .res-wide { display:none; }
    .res-cards { display:block; }
  }
  .scard { background:var(--foam); border:1px solid var(--grounds); border-radius:var(--radius-element);
           margin-bottom:8px; overflow:hidden; box-shadow:var(--shadow); }
  .scard > summary { list-style:none; cursor:pointer; padding:11px 12px; display:flex;
           justify-content:space-between; align-items:center; font-size:14px; color:var(--espresso); }
  .scard > summary::-webkit-details-marker { display:none; }
  .scard .sc-l b, .scard .sc-r { font-family:var(--font-num); }
  .scard .sc-r { color:var(--espresso); display:flex; align-items:center; gap:8px; }
  .scard .sc-l { min-width:0; }
  .scard .sc-l .res-why { display:block; max-width:none; margin-top:3px; }
  .scard .sc-r::after { content:"▸"; color:var(--caramel-2); font-size:12px; transition:transform .15s; }
  .scard[open] .sc-r::after { transform:rotate(90deg); }
  .scard[open] > summary { border-bottom:1px solid var(--grounds); }
  .scard-body { padding:10px 12px; display:grid; grid-template-columns:1fr 1fr; gap:6px 14px; }
  .scard-body .kv { font-size:12.5px; color:var(--mocha); display:flex; justify-content:space-between; gap:8px; }
  .scard-body .kv b { color:var(--espresso); font-family:var(--font-num); font-weight:700; }
  /* 手機卡片兩欄：標籤至少留 4.6 字寬、數值可換行；徽章類長值改佔整列，避免標籤被擠成一字一行。 */
  .scard-body .kv > :first-child { flex:0 1 auto; min-width:min(4.6em,48%); }
  .scard-body .kv > b, .scard-body .kv > :last-child:not(:first-child) { min-width:0; text-align:right; overflow-wrap:anywhere; }
  .scard-body .kv:has([class*="badge"]), .scard-body .kv:has(.res-why) { grid-column:1/-1; }
  .scard-body .kv:has(> span:empty) { grid-column:1/-1; }
  /* 表格的公司名稱可換行：一個特別長的名稱不能把整張表撐出外框。 */
  .res-wide td:has(a[href*="stock"]), .res-wide td .res-co { white-space:normal; overflow-wrap:anywhere; }
  .res-wide td:has(a[href*="stock"]) { max-width:18em; }
  /* 結果裡的股票名稱都可點進個股頁：沿用文字顏色，加淡底線提示可點。 */
  .scard .sc-l > a, .res-wide td a[href*="stock"], .rs-structure-company a, .cs-stock a {
    color:inherit; text-decoration:underline; text-decoration-color:var(--grounds); text-underline-offset:3px; }
  .scard .sc-l > a:hover, .res-wide td a[href*="stock"]:hover, .rs-structure-company a:hover, .cs-stock a:hover {
    color:var(--caramel-2); text-decoration-color:currentColor; }
  /* 正2 各年度卡（2025、2024…同一套）：展開後指數／倍數與月份表預設置中。
     篩選結果卡仍用上面的左右對齊；這裡把表格拉成全寬，避免落在兩欄 grid 的左格。 */
  #p11 .scard-body { text-align:center; justify-items:center; }
  #p11 .scard-body .kv { flex-direction:column; justify-content:center; gap:2px; width:100%; }
  #p11 .scard-body table { grid-column:1/-1; width:100%; }
  #p11 .scard-body th,#p11 .scard-body td { text-align:center; }
  /* 結果二次篩選：主條件用大顆 pill；進階收在「更多條件」。label 與控制仍包成 .rfgroup */
  .resfilter { display:flex; align-items:flex-start; gap:12px 16px; margin:0 0 14px; flex-wrap:wrap; }
  .resfilter-primary { display:flex; align-items:center; gap:12px 16px; flex-wrap:wrap; flex:1 1 auto; }
  .resfilter .rfgroup { display:flex; align-items:center; gap:8px; flex:0 1 auto; min-width:0; }
  .resfilter .rflabel { font-size:12px; color:var(--mocha); font-weight:800; white-space:nowrap; letter-spacing:.04em; }
  .resfilter select { font-family:var(--font-num); font-size:15px; padding:10px 16px; min-height:44px;
           border:1.5px solid var(--grounds); border-radius:var(--radius-full); background:var(--milk);
           color:var(--espresso); min-width:168px; max-width:100%; box-shadow:inset 0 1px 0 rgba(255,255,255,.6); }
  .resfilter select:focus { outline:none; border-color:var(--caramel); }
  .resfilter-more { flex:1 1 100%; border:1px dashed var(--grounds); border-radius:var(--radius-container); background:color-mix(in srgb,var(--foam) 70%,var(--milk)); }
  .resfilter-more > summary { list-style:none; cursor:pointer; padding:10px 14px; font:800 13px var(--font-body); color:var(--caramel-2); }
  .resfilter-more > summary::-webkit-details-marker { display:none; }
  .resfilter-more > summary::after { content:" ▾"; }
  .resfilter-more-body { display:flex; flex-wrap:wrap; gap:12px 16px; padding:0 12px 12px; }
  @media(max-width:760px){
    .resfilter, .resfilter-primary, .resfilter-more-body { gap:10px; }
    .resfilter .rfgroup { flex:1 1 100%; display:grid; grid-template-columns:auto minmax(0,1fr); align-items:center; gap:8px 10px; }
    .resfilter select { width:100%; min-width:0; }
  }
  .structure-details { min-width:112px; text-align:left; }
  .structure-details > summary { display:inline-flex; align-items:center; gap:5px; cursor:pointer;
    list-style:none; white-space:nowrap; border:1px solid var(--grounds); border-radius:var(--radius-full);
    padding:5px 9px; background:var(--milk); color:var(--mocha); font-size:12px; font-weight:700; }
  .structure-details > summary::-webkit-details-marker{display:none}
  .structure-details > summary::before{content:'▸';font-size:10px}.structure-details[open]>summary::before{content:'▾'}
  .structure-details > summary.structure-hit{background:rgba(61,139,103,.12);border-color:rgba(61,139,103,.42);color:#2f7657}
  .structure-details > summary.structure-near{background:rgba(211,154,44,.14);border-color:rgba(211,154,44,.48);color:#8a6200}
  .structure-details > summary.structure-developing{background:rgba(180,103,42,.11);border-color:rgba(180,103,42,.42);color:#9a5524}
  .structure-details > summary.structure-miss{background:rgba(190,66,49,.10);border-color:rgba(190,66,49,.35);color:var(--up)}
  .structure-panel { width:min(680px,82vw); margin-top:8px; padding:13px; border-radius:var(--radius-container);
    background:var(--foam); border:1px solid var(--grounds); box-shadow:var(--shadow); color:var(--espresso); }
  .structure-title { display:flex; justify-content:space-between; align-items:flex-start; gap:10px; margin-bottom:9px; }
  .structure-title b{font-family:var(--font-head);font-size:15px}.structure-title small{color:var(--mocha);line-height:1.5;text-align:right}
  .structure-tags{display:flex;gap:5px;flex-wrap:wrap;margin:0 0 9px}.structure-tags span{padding:3px 8px;border-radius:var(--radius-full);background:var(--milk);border:1px solid var(--grounds);font-size:11px;color:var(--mocha)}
  .structure-metrics { display:grid; grid-template-columns:repeat(3,1fr); gap:7px; margin-bottom:10px; }
  .structure-cycles{margin:10px 0;padding:10px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--foam)}
  .structure-cycles-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:7px}.structure-cycles-head b{font-size:13px}.structure-cycles-head small{color:var(--mocha)}
  .structure-cycle{display:grid;grid-template-columns:82px repeat(5,minmax(0,1fr));gap:7px;padding:8px 0;border-top:1px solid var(--grounds);font-size:11px}.structure-cycle:first-of-type{border-top:0}.structure-cycle>strong{color:var(--espresso)}.structure-cycle span{color:var(--mocha)}.structure-cycle span b{display:block;margin-top:2px;color:var(--espresso);font-family:var(--font-num);font-size:11.5px}.structure-cycle-status{display:inline-block;margin-top:4px;padding:2px 6px;border-radius:var(--radius-full);background:var(--grounds);font-size:10px}.structure-cycle-status.matched{background:#dcefe4;color:#236345}.structure-cycle-status.near{background:#fff0c7;color:#8a6317}.structure-cycle-status.developing{background:#f7dfca;color:#93521c}
  .structure-metric { min-width:0; padding:8px 9px; border-radius:var(--radius-element); background:var(--milk); }
  .structure-metric small{display:block;color:var(--mocha);font-size:10.5px}.structure-metric b{display:block;margin-top:3px;font:700 15px var(--font-num);overflow-wrap:anywhere}
  .structure-chart-head{display:flex;justify-content:space-between;align-items:center;gap:8px;margin:7px 0 2px}
  .structure-chart-range{font:11px var(--font-num);color:var(--mocha)}
  .structure-chart-buttons{display:flex}.structure-chart-buttons button{border:1px solid var(--grounds);border-right:0;background:var(--foam);color:var(--mocha);padding:4px 8px;cursor:pointer;font-size:11px}.structure-chart-buttons button:first-child{border-radius:var(--radius-inner) 0 0 var(--radius-inner)}.structure-chart-buttons button:last-child{border-right:1px solid var(--grounds);border-radius:0 var(--radius-inner) var(--radius-inner) 0}.structure-chart-buttons button.on{background:var(--espresso);color:#fff}
  .structure-chart svg{width:100%;height:auto;display:block;touch-action:none;cursor:grab;user-select:none}.structure-chart svg.dragging{cursor:grabbing}
  .structure-chart-read{min-height:18px;margin-left:42px;font:11px var(--font-num);color:var(--mocha)}
  .structure-note{font-size:10.5px;color:var(--mocha);line-height:1.55;margin-top:5px}
  .structure-reason{padding:8px 10px;border-radius:var(--radius-element);background:rgba(137,107,77,.08);color:var(--mocha);font-size:12px;line-height:1.6;margin-bottom:8px}
  /*
   * ╔══════════════════════════════════════════════════════════════════╗
   * ║ ⚠ 飆股結構頁（#pstructure）UI — 高敏感區，勿隨意改動          ║
   * ║                                                                  ║
   * ║ 必須與台股結構頁 chrome 對齊（四欄卡片＋產業分類＋價格口徑）： ║
   * ║ · .structure-screen-controls 預設四欄 980px（勿改回兩欄 760px） ║
   * ║ · select 必須帶 class="screen-select"                            ║
   * ║ · 產業標籤用「產業分類」；空／錯狀態用 ui-state                  ║
   * ║ · fetch 必須顯式帶 X-App-Token（AdSense 可能換掉 window.fetch） ║
   * ║ · 手機 RS：.res-wide.rs-structure-list{display:none} 規則位置勿移║
   * ║ 改前先對照 markets/tw/app.py 同區，並跑 structure 相關測試。    ║
   * ╚══════════════════════════════════════════════════════════════════╝
   */
  .screen-select { width:100%; max-width:360px; min-height:44px; padding:9px 12px;
           border:1.5px solid var(--grounds); background:var(--foam); color:var(--espresso);
           font:inherit; font-weight:700; }
  #pstructure>.pgintro{border:0;border-radius:var(--radius-page);box-shadow:var(--shadow)}
  .structure-screen-controls{max-width:980px;margin:0 auto 14px;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
  .structure-screen-controls label{min-width:0;padding:13px;background:var(--foam);border:1px solid var(--grounds);border-radius:var(--radius-container);box-shadow:var(--shadow)}
  .structure-screen-controls label>span{display:block;margin-bottom:7px;color:var(--mocha);font-size:12px;font-weight:800}
  .structure-screen-controls .screen-select{max-width:none;width:100%;box-sizing:border-box}
  @media(max-width:900px){.structure-screen-controls{grid-template-columns:repeat(2,minmax(0,1fr));max-width:760px}}
  .structure-screen-list{max-width:920px;margin:14px auto 0;display:grid;gap:11px}
  .structure-screen-item{min-width:0;padding:13px 15px;background:var(--foam);border:1px solid var(--grounds);border-radius:var(--radius-container);box-shadow:var(--shadow)}
  .structure-screen-head{display:grid;grid-template-columns:70px minmax(150px,1fr) minmax(100px,.7fr) auto;gap:10px;align-items:center;padding-bottom:10px;border-bottom:1px solid var(--grounds)}
  .structure-screen-head small{display:block;color:var(--mocha);font-size:10.5px}.structure-screen-head b{display:block;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--espresso)}
  .structure-screen-company b{font-family:var(--font-head);font-size:15px}.structure-screen-company span{margin-right:7px;color:var(--caramel-2);font-family:var(--font-num)}
  .structure-screen-item>.structure-details{margin-top:10px}.structure-screen-item .structure-panel{width:100%;box-sizing:border-box;box-shadow:none}
  .structure-screen-badge{padding:6px 10px;border-radius:var(--radius-full);font-size:12px;font-weight:800;white-space:nowrap}.structure-screen-badge.matched{background:rgba(61,139,103,.12);color:#2f7657}.structure-screen-badge.near{background:rgba(211,154,44,.16);color:#8a6200}.structure-screen-badge.developing{background:rgba(180,103,42,.13);color:#9a5524}
  @media(max-width:700px){.structure-screen-controls{grid-template-columns:1fr}.structure-screen-head{grid-template-columns:54px minmax(0,1fr) auto}.structure-screen-sector{display:none}.structure-screen-item{padding:11px}.structure-screen-badge{padding:5px 8px;font-size:11px}}
  .scard .structure-panel{width:100%;box-shadow:none}.scard .structure-details{grid-column:1/-1;margin-top:7px}
  /* RS 電腦版：股票摘要列搭配全寬結構面板，不把長期圖表塞進表格欄位。 */
  .rs-card{max-width:920px}.rs-structure-list{display:grid;gap:10px;overflow:visible}
  .rs-structure-item{min-width:0;padding:12px 14px;background:var(--foam);border:1px solid var(--grounds);border-radius:var(--radius-container);box-shadow:var(--shadow)}
  .rs-structure-head{display:grid;grid-template-columns:72px minmax(180px,1.5fr) minmax(110px,1fr) repeat(3,minmax(88px,.7fr));gap:10px;align-items:center;padding-bottom:10px;border-bottom:1px solid var(--grounds)}
  .rs-structure-cell{min-width:0}.rs-structure-cell small{display:block;margin-bottom:2px;color:var(--mocha);font-size:10.5px}.rs-structure-cell b{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font:700 14px var(--font-num);color:var(--espresso)}
  .rs-structure-company b{font-family:var(--font-head);font-size:15px}.rs-structure-company span{margin-right:7px;font-family:var(--font-num);color:var(--caramel-2)}
  .rs-structure-item>.structure-details{margin-top:10px}.rs-structure-item .structure-panel{width:100%;box-sizing:border-box;box-shadow:none}.rs-structure-item .structure-details>summary{font-size:13px;padding:6px 11px}
  @media(min-width:1000px){.rs-structure-item .structure-metrics{grid-template-columns:repeat(6,minmax(0,1fr))}}
  /* ⚠ 飆股結構／RS 手機：640px 以下只顯示既有手機卡片。
     此規則必須放在 .rs-structure-list 的桌機 display:grid 之後；
     若被後續規則蓋掉，桌機六欄摘要會在手機溢出。勿隨意移動或刪除。 */
  @media(max-width:640px){.res-wide.rs-structure-list{display:none}}
  @media(max-width:760px) and (min-width:641px){.rs-structure-head{grid-template-columns:62px minmax(160px,1.4fr) repeat(2,minmax(85px,.7fr))}.rs-structure-industry,.rs-structure-close{display:none}}
  @media(max-width:560px){.structure-panel{width:100%;padding:10px}.structure-metrics{grid-template-columns:1fr 1fr}.structure-title{display:block}.structure-title small{display:block;text-align:left;margin-top:3px}.structure-cycle{grid-template-columns:1fr 1fr}.structure-cycle>strong{grid-column:1/-1}.structure-cycles-head{align-items:flex-start;flex-direction:column}}
  .screen-tools { max-width:560px; margin:10px auto; padding:10px; border:1px solid var(--grounds); border-radius:var(--radius-element); background:var(--foam); display:flex; gap:7px; flex-wrap:wrap; align-items:center; }
  .screen-tools input,.screen-tools select { min-width:0; height:38px; padding:7px 10px; border:1px solid var(--grounds); border-radius:var(--radius-element); background:var(--milk); color:var(--espresso); font:inherit; }
  .screen-tools input { flex:1 1 145px; }.screen-tools select { flex:1 1 150px; }
  .screen-tools button { min-height:38px; padding:7px 11px; border:1px solid var(--grounds); border-radius:var(--radius-element); background:var(--milk); color:var(--espresso); font-weight:700; cursor:pointer; }
  .screen-tools button:hover { border-color:var(--caramel); color:var(--caramel-2); }
  .screen-tools .export { background:var(--caramel); color:#fff; border-color:var(--caramel); }
  .screen-tools-status { flex-basis:100%; min-height:16px; color:var(--mocha); font-size:12px; }
  /* 首頁入口直接開啟預設強勢股結果；一般 /screener 保留條件工作台。 */
  #p1.results-only > .pgintro,#p1.results-only > .card,#p1.results-only > .screen-tools,
  #p1.results-only > .gobtn,#p1.results-only > .screen-grid,#p1.results-only > .screen-advanced{display:none!important}
  .sort-th { cursor:pointer; user-select:none; text-decoration:underline dotted; text-underline-offset:3px; }
  .momentum-badge { display:inline-flex; align-items:center; padding:3px 8px; border:1px solid currentColor;
           border-radius:var(--radius-full); font-size:11px; font-weight:800; line-height:1.25; white-space:nowrap; }
  .momentum-badge.strong { color:var(--up); }
  .momentum-badge.consolidate { color:var(--caramel-2); }
  .momentum-badge.recovery { color:var(--primary); }
  .momentum-badge.weak { color:var(--down); }
  th,td { padding:9px 7px; text-align:right; border-bottom:1px solid var(--grounds); white-space:nowrap; }
  th { background:var(--espresso); color:var(--milk); font-family:var(--font-head); font-weight:700; }
  td { font-family:var(--font-num); color:var(--espresso); }
  td:nth-child(-n+4), th:nth-child(-n+4) { text-align:left; }
  .count { font-family:var(--font-num); font-weight:700; color:var(--caramel-2); }
  /* 行情紅綠：僅用於數字 */
  .pos { color:var(--up); font-family:var(--font-num); }
  .neg { color:var(--down); font-family:var(--font-num); }
  /* __US_PRICE_CHART_CSS__ */
  /* CAN SLIM：桌機／平板 8 欄表格（儲存格兩行可換行），手機改卡片逐列。 */
  .cs-chart-btn { display:inline-block; margin-top:5px; padding:2px 10px; border-radius:var(--radius-full); border:1.5px solid var(--grounds);
                  background:var(--foam); color:var(--caramel-2); font:700 12px var(--font-body); cursor:pointer; }
  .cs-chart-btn.on { background:var(--caramel-2); border-color:var(--caramel-2); color:var(--foam); }
  #canslimResult tr.cs-chart-row td { padding:6px 10px 14px; background:color-mix(in srgb,var(--milk) 45%,transparent); text-align:left; }
  .cs-chart { grid-column:1/-1; margin:4px 0 6px; max-width:760px; }
  #pcanslim > .card { max-width:min(1180px,100%); }
  .cs-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:8px; margin:0 0 14px; }
  .cs-rule { background:var(--milk); border-radius:var(--radius-element); padding:10px 12px; font-size:13px; line-height:1.6; color:var(--espresso); }
  .cs-rule b { display:block; font:900 18px var(--font-head); color:var(--caramel-2); }
  #canslimResult .concl { font-size:14px; font-weight:500; line-height:1.7; padding:12px 14px; }
  #canslimResult .concl b { font-weight:800; margin-right:4px; }
  .cs-views { display:flex; gap:8px; flex-wrap:wrap; margin:12px 0; }
  #canslimResult .cs-views button.opt { flex:0 0 auto; padding:8px 14px; border-radius:var(--radius-full); border:1.5px solid var(--grounds);
                                        background:var(--foam); color:var(--mocha); font:700 13px var(--font-body); }
  .cs-miss { display:inline-block; margin-left:6px; padding:1px 7px; border-radius:var(--radius-full); font-size:12px;
             background:var(--milk); color:var(--mocha); font-weight:700; }
  .cs-ok { color:var(--caramel-2); font-weight:800; }
  .cs-no { color:var(--mocha); opacity:.7; }
  .cs-cell { display:flex; flex-direction:column; align-items:flex-end; gap:1px; line-height:1.35; font-family:var(--font-num); }
  .cs-cell b { font:800 13px var(--font-num); white-space:nowrap; }
  .cs-cell small { font-size:11px; color:var(--mocha); font-weight:500; white-space:normal; overflow-wrap:anywhere; }
  .cs-cell.cs-no b { font-weight:600; }
  .cs-exit { font-size:12px; line-height:1.5; }
  .cs-exit.warn { color:#c0392b; font-weight:700; }
  #canslimResult .res-wide { overflow-x:auto; -webkit-overflow-scrolling:touch; }
  #canslimResult .res-wide table { width:100%; table-layout:auto; }
  #canslimResult .res-wide th, #canslimResult .res-wide td { white-space:normal; vertical-align:top; padding:9px 6px; }
  #canslimResult .res-wide th { font-size:12px; text-align:right; }
  #canslimResult .res-wide th:first-child, #canslimResult .res-wide td:first-child { text-align:left; min-width:110px; }
  #canslimResult .cs-stock b { display:block; font:800 14px var(--font-head); color:var(--espresso); }
  #canslimResult .cs-stock a { color:inherit; text-decoration:none; }
  #canslimResult .cs-stock small { display:block; font-size:11px; color:var(--mocha); }
  #canslimResult .res-wide td.cs-exit-col { min-width:84px; }
  .cs-card-meta { grid-column:1/-1; font-size:12px; color:var(--mocha); }
  .cs-card-rows { grid-column:1/-1; display:flex; flex-direction:column; }
  .cs-row { display:grid; grid-template-columns:26px auto minmax(0,1fr); gap:8px; align-items:start; padding:8px 0;
            border-top:1px dashed color-mix(in srgb,var(--grounds) 70%,transparent); font-size:13px; }
  .cs-row:first-child { border-top:0; }
  .cs-row > i { font:900 15px var(--font-head); font-style:normal; color:var(--caramel-2); text-align:center; }
  .cs-label { color:var(--mocha); white-space:nowrap; }
  .cs-row > .cs-cell { justify-self:end; text-align:right; }
  .cs-exit-row { padding:8px 0 2px 34px; border-top:1px dashed color-mix(in srgb,var(--grounds) 70%,transparent); font-size:13px; }
  .cs-exit-row .cs-label { display:block; margin-bottom:2px; }
  .cs-sig { list-style:none; margin:6px 0 0; padding:0; display:grid; gap:4px; font-size:12px; line-height:1.45; }
  .cs-sig li { display:flex; flex-wrap:wrap; align-items:baseline; gap:2px 8px; padding:4px 0; border-top:1px dotted color-mix(in srgb,var(--grounds) 70%,transparent); }
  .cs-sig li:first-child { border-top:0; }
  .cs-sig-in { font-weight:800; color:var(--espresso,#33241A); white-space:nowrap; }
  .cs-sig-out { white-space:nowrap; color:var(--mocha,#735943); }
  .cs-sig-out small { margin-left:4px; opacity:.75; }
  .cs-sig-hold { font-weight:700; color:var(--caramel-2,#8a4f2d); white-space:nowrap; }
  .cs-sig em { font-style:normal; font-weight:800; white-space:nowrap; }
  .cs-sig em.up { color:var(--up); } .cs-sig em.down { color:var(--down); }
  .cs-sig-empty { margin-top:6px; font-size:12px; color:#999; }
  @media (max-width:640px){ #canslimResult .cs-views { gap:6px; } #canslimResult .cs-views .opt { flex:1 1 auto; justify-content:center; } }
  .rs-score { display:inline-flex; min-width:40px; justify-content:center; padding:3px 8px;
             border-radius:var(--radius-full); background:var(--caramel); color:#fff; font-weight:800;
             font-family:var(--font-num); }

  /* ---- 側邊選單 ---- */
  #menuBtn { position:fixed; top:16px; left:16px; z-index:100; width:46px; height:46px;
             border-radius:50%; background:linear-gradient(135deg,var(--caramel),var(--caramel-2));
             border:none; cursor:pointer; box-shadow:0 6px 16px -6px rgba(51,36,26,.5);
             display:flex; flex-direction:column; justify-content:center; align-items:center; gap:5px; }
  #menuBtn span { display:block; width:20px; height:2.5px; background:#fff; border-radius:var(--radius-inner); }
  /* 公司名稱欄：限寬並在過長時省略，避免撐爆表格；title 屬性可看全名 */
  td.coname { max-width:180px; overflow:hidden; text-overflow:ellipsis;
              white-space:nowrap; font-family:var(--font-body); }
  td.coname:has(.eps-half) { max-width:none; overflow:visible; text-overflow:clip; }
  td.sector { max-width:120px; overflow:hidden; text-overflow:ellipsis;
              white-space:nowrap; font-family:var(--font-body); }
  @media (max-width:640px){
    td.coname { max-width:120px; }
    td.sector { max-width:84px; }
  }
  #langBtn { position:fixed; top:16px; right:16px; z-index:100; height:46px; min-width:52px;
             padding:0 14px; border-radius:var(--radius-full); background:var(--foam);
             border:1.5px solid var(--grounds); cursor:pointer;
             box-shadow:0 6px 16px -6px rgba(51,36,26,.35);
             font-family:var(--font-num); font-weight:700; font-size:14px;
             color:var(--caramel-2); letter-spacing:.06em; }
  #langBtn:hover { background:var(--caramel); color:#fff; border-color:var(--caramel); }
  #sidebar { position:fixed; top:0; left:-300px; width:280px; height:100%; background:var(--foam);
             z-index:99; box-shadow:2px 0 20px rgba(51,36,26,.2); transition:left .25s;
             padding-top:78px; border-right:1.5px solid var(--grounds); }
  #sidebar { overflow-y:auto; padding-bottom:calc(28px + env(safe-area-inset-bottom)); }
  .nav-section { padding:13px 22px 5px; font-size:10.5px; font-weight:700; letter-spacing:.14em; color:#9a8775; text-transform:uppercase; }
  #sidebar .sbTitle { position:absolute; top:24px; left:22px;
             font-family:var(--font-brand); font-weight:600; font-size:19px; color:var(--espresso); }
  #sidebar.open { left:0; }
  #overlay { position:fixed; inset:0; background:rgba(51,36,26,.4); z-index:98; display:none; }
  #overlay.show { display:block; }
  .navitem { display:block; padding:15px 22px; font-family:var(--font-head); font-size:16px;
             font-weight:700; color:var(--espresso); cursor:pointer; border-left:4px solid transparent; }
  .navitem:hover { background:var(--milk); }
  .navitem.active { border-left-color:var(--caramel); color:var(--caramel-2); background:var(--milk); }
  .navitem small { display:block; color:var(--mocha); font-size:12px; margin-top:2px;
             font-weight:400; font-family:var(--font-body); }
  .navitem i { font-style:normal; display:inline-block;
            width:22px; margin-right:8px; text-align:center; font-size:15px; }
  .navitem b { font-weight:inherit; font-family:inherit; }
  .navitem small { padding-left:30px; }
  .navitem.nav-lang{margin:8px 12px 12px;padding:10px 12px;border:1px solid #8A4F2D;border-radius:var(--radius-element);background:#F3EBDD;color:#2F4A3A}
  .navitem.nav-lang:hover{border-color:#2F4A3A;background:#E8DCC8;color:#2F4A3A}
  .navitem.nav-lang small{padding-left:30px;color:#2F4A3A;opacity:.8}
  /* 首頁：科斯托蘭尼名言卡 */
  .updnote { width:100%; max-width:920px; margin:0 auto 14px; padding:14px 18px;
            background:var(--foam); border:1px solid var(--grounds); border-radius:var(--radius-element);
            font-size:14px; color:var(--mocha); line-height:1.75; }
  .updnote b { color:var(--espresso); font-family:var(--font-num); }
  .updnote small { display:block; font-size:12.5px; color:var(--mocha);
            opacity:.85; margin-top:3px; line-height:1.6; }
  .data-health-line{display:block;margin-top:8px;padding:7px 10px;border-radius:var(--radius-element);font-size:12px;font-weight:700;line-height:1.55}
  .data-health-line.health-ok{color:#24734a;background:rgba(39,129,83,.10)}
  .data-health-line.health-stale{color:#9b3f2d;background:rgba(200,67,53,.10)}
  /* B／C／D 僅替換色票；版面、字級、間距及資訊層級固定共用。 */
  .data-quality-strip{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:0 0 14px}.data-quality-chip{display:inline-flex;align-items:center;gap:6px;min-height:30px;padding:5px 10px;border:1px solid var(--grounds);border-radius:var(--radius-full);background:var(--foam);color:var(--mocha);font-size:12px;font-weight:700;line-height:1.4}.data-quality-chip::before{content:"";width:8px;height:8px;border-radius:50%;background:var(--mocha)}.data-quality-chip.dq-ok::before{background:#278153}.data-quality-chip.dq-pending::before{background:#b8872e}.data-quality-chip.dq-warn::before{background:#d2782c}.data-quality-chip.dq-danger{border-color:#c84335;background:rgba(200,67,53,.13);color:#9b3026;font-weight:900}.data-quality-chip.dq-danger::before{background:#c84335;box-shadow:0 0 0 4px rgba(200,67,53,.14)}
  .page>.data-quality-strip{margin:18px 0 0;padding-top:14px;border-top:1px solid var(--grounds)}
  .reading-card{display:grid;gap:0;margin-top:14px;border:1px solid var(--grounds);border-radius:var(--radius-element);overflow:hidden;background:var(--foam)}.reading-row{display:grid;grid-template-columns:68px 1fr;gap:12px;padding:10px 12px;font-size:13px;line-height:1.65;color:var(--mocha)}.reading-row+.reading-row{border-top:1px solid var(--grounds)}.reading-row b{color:var(--espresso);font-family:var(--font-head)}
  .ind-change-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:10px 0}.ind-change{padding:9px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--milk);font-size:12px}.ind-change b{display:block;margin-top:3px;font-family:var(--font-num)}.ind-stock-list{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px;margin-top:10px}.ind-stock{display:grid;grid-template-columns:1fr auto;gap:6px 8px;padding:8px 9px;border:1px solid var(--grounds);border-radius:var(--radius-element);color:inherit;text-decoration:none;font-size:12px;background:var(--foam)}a.ind-stock:hover{border-color:var(--caramel);background:var(--milk)}
  .ind-stock-main{min-width:0}.ind-stock-reason{grid-column:1/-1;padding-top:5px;border-top:1px solid var(--grounds);color:var(--mocha);font-size:11px;line-height:1.55}.ind-overlaps{margin:12px 0;padding:10px 12px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--milk)}.ind-overlaps>b{display:block;margin-bottom:7px;font-size:12px}.ind-overlap-list{display:flex;flex-wrap:wrap;gap:6px}.ind-overlap-chip{appearance:none;border:1px solid var(--grounds);border-radius:var(--radius-full);padding:5px 9px;background:var(--foam);color:var(--espresso);font:700 11px var(--font-num);cursor:pointer}.ind-overlap-chip:hover{border-color:var(--caramel)}.ind-overlap-chip small{color:var(--mocha);font-weight:500}.ind-structure-badge,.ind-relevance-badge{display:inline-block;margin-left:5px;padding:2px 6px;border-radius:var(--radius-full);font-size:10px;font-weight:700;vertical-align:1px}.ind-relevance-badge{background:rgba(180,103,42,.12);color:var(--mocha)}.ind-structure-badge.matched{background:rgba(61,139,103,.14);color:#2f7657}.ind-structure-badge.near{background:rgba(211,154,44,.17);color:#8a6200}.ind-structure-badge.developing{background:rgba(180,103,42,.13);color:#9a5524}.ind-structure-empty{padding:18px;text-align:center;color:var(--mocha)}
  .qhead { display:flex; align-items:center; gap:12px; max-width:560px;
           margin:26px auto 14px; font-family:var(--font-head); font-weight:700;
           font-size:13px; color:var(--mocha); letter-spacing:.16em; }
  .qhead::after { content:""; flex:1; height:1px; background:var(--grounds); }
  .support-cafe-card{display:flex;align-items:center;justify-content:space-between;gap:18px;box-sizing:border-box;width:100%;margin:14px 0;padding:18px 20px;border:1px solid #8A4F2D;border-radius:var(--radius-container);background:#F3EBDD;color:#2F4A3A}
  .support-cafe-card h2{margin:0;color:#2F4A3A;font:800 18px/1.35 var(--font-head)}
  .support-cafe-card p{margin:6px 0 0;color:#4A3328;font:400 13px/1.65 var(--font-body)}
  .support-cafe-link{flex:0 0 auto;padding:10px 14px;border-radius:var(--radius-element);background:#2F4A3A;color:#fff;text-decoration:none;font:800 13px var(--font-head);white-space:nowrap}
  .support-cafe-link:hover{background:#8A4F2D;color:#fff}
  @media(max-width:600px){.support-cafe-card{align-items:flex-start;flex-direction:column}.support-cafe-link{width:100%;box-sizing:border-box;text-align:center}}
  /* 首頁新版市場儀表板：季線／半年線／年線使用 50／150／200MA。 */
  #home{max-width:1180px;margin:0 auto}
  #topBrand{position:fixed;z-index:97;top:19px;left:76px;display:block;color:var(--espresso);line-height:1.1;pointer-events:none}
  #topBrand b{display:block;font:800 20px var(--font-brand)}
  #topBrand small{display:block;margin-top:5px;color:var(--mocha);font:500 11px var(--font-body);letter-spacing:.04em}
  #home .brandhead{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}
  .bpromise{margin:0 0 14px 54px;padding:0;color:var(--mocha);font:500 14px/1.7 var(--font-head)}
  .market-view-toggle{margin:-6px 0 14px 54px}
  .market-view-toggle button{border:1px solid var(--grounds);border-radius:var(--radius-full);background:var(--foam);color:var(--mocha);padding:6px 12px;cursor:pointer;font:700 12px var(--font-body);box-shadow:var(--shadow)}
  .home-dashboard{display:grid;grid-template-columns:minmax(0,1.4fr) minmax(290px,.9fr);gap:14px;align-items:stretch}
  .home-dashboard .market-now-hero{grid-column:1/-1;grid-row:1;order:1}
  .home-dashboard .home-action-panel{grid-column:1/-1;grid-row:2;order:2}
  .home-dashboard .market-view-toggle{grid-column:1/-1;grid-row:3;order:3;margin:0}
  .home-dashboard .home-industry{grid-column:1/-1;grid-row:4;order:4}
  /* Desktop island panel: follow the strong-stock card's live content width.
     Never cap this panel with a fixed size; it must expand with the user's desktop viewport. */
  .home-dashboard .home-industry{box-sizing:border-box;width:100%;max-width:none;margin:0 0 14px;justify-self:stretch}
  .home-dashboard .market-now-hero,
  .home-dashboard .market-returns-card,
  .home-dashboard .market-breadth-card,
  .home-dashboard .market-chart-card,
  .home-dashboard .fed-policy-panel{grid-column:1/-1;width:100%;max-width:none;min-width:0;margin-left:0;margin-right:0}
  .home-dashboard .market-now,.home-dashboard .market-now-grid{display:contents}
  #marketDetails{display:contents}
  #home:not(.market-data-view) .market-returns-card,
  #home:not(.market-data-view) .market-breadth-card,
  #home:not(.market-data-view) .market-chart-card,
  #home:not(.market-data-view) #marketDetails{display:none!important}
  #home.market-data-view .fed-policy-fold{display:block;pointer-events:auto}
  #home.market-data-view .fed-policy-fold>summary{pointer-events:auto;cursor:pointer;position:relative;z-index:1}
  #home.market-data-view .fed-policy-fold>summary>*{pointer-events:none}
  #home.market-data-view .fed-policy-fold[open]>:not(summary){display:block}
  .market-now-read{margin:12px 0 0;color:var(--mocha);font:500 15px/1.7 var(--font-body)}
  .market-home-links{display:flex;flex-wrap:wrap;gap:10px 18px;margin:14px 0 0}
  .market-home-links a{color:var(--caramel-2);font:800 13px var(--font-body);text-decoration:none}
  .market-now-hero,.market-data-card,.fed-policy-panel,.hs-box,.home-industry,.island-shortcut{background:var(--foam);border:0;border-radius:var(--radius-page);box-shadow:var(--shadow);color:var(--espresso)}
  .market-chart-card,.market-now-hero,.market-data-card,.fed-policy-panel{padding:16px;margin:0;max-width:none}
  .market-chart-card{min-height:300px}
  .market-now-hero{background:linear-gradient(180deg,var(--foam),#F6EAD6)}
  .market-now-title{display:flex;align-items:center;gap:18px;flex-wrap:wrap}.market-now-title h1{margin:0;font:900 32px/1.2 var(--font-head);text-align:left;color:var(--espresso)}.market-now-title h1::after{display:none}
  .market-now-badge{display:inline-flex;padding:8px 20px;border-radius:var(--radius-full);background:linear-gradient(135deg,var(--caramel),var(--caramel-2));color:#fff;font-weight:700}.market-now-hero p{margin:12px 0 0;color:var(--mocha);font-size:15px;line-height:1.7}
  .market-scope-note{margin-top:7px;color:var(--mocha);font-size:12px;line-height:1.65;opacity:.9}
  .market-now-grid{display:grid;grid-template-columns:1fr;gap:14px}.market-data-card{padding:16px;min-width:0}.market-data-card h2{margin:0 0 12px;border:0;padding:0;font:800 22px/1.25 var(--font-head);letter-spacing:.02em;color:var(--espresso)}
  .market-return-sample{margin:10px 0 0;color:var(--mocha);font-size:12.5px;line-height:1.65}
  .market-return-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.market-return-card{min-width:0;overflow:hidden;border:1px solid var(--grounds);border-radius:var(--radius-element);background:color-mix(in srgb,var(--foam) 95%,var(--grounds))}.market-return-card>header{padding:11px 14px;border-bottom:1px solid var(--grounds);font-family:var(--font-head);font-weight:800}.market-return-stats{display:grid;grid-template-columns:minmax(0,1fr) 116px;align-items:stretch}.market-return-participation,.market-return-med{padding:14px}.market-return-participation small,.market-return-med small{display:block;margin-bottom:6px;color:var(--mocha);font-size:11px}.market-return-count{display:flex;align-items:baseline;gap:7px;white-space:nowrap;font-family:var(--font-num)}.market-return-count b{font-size:27px;color:var(--up)}.market-return-count span{font-size:13px}.market-return-rate{display:block;margin-top:5px;font:800 20px var(--font-num);color:var(--up)}.market-return-med{border-left:1px solid var(--grounds);text-align:right;display:flex;flex-direction:column;justify-content:center;gap:10px}.market-return-med-item>b{display:block;font:800 18px var(--font-num);white-space:nowrap}.market-return-med-item:first-child>b{font-size:20px}.market-return-quartiles{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px;padding:9px 12px 11px;border-top:1px solid var(--grounds);background:color-mix(in srgb,var(--grounds) 18%,var(--foam))}.market-return-quartiles>em{grid-column:1/-1;color:var(--mocha);font:700 10px/1.4 var(--font-head);font-style:normal}.market-return-quartile{min-width:0;padding:6px 4px;border-radius:var(--radius-inner);background:var(--foam);text-align:center}.market-return-quartile b,.market-return-quartile i{display:block}.market-return-quartile b{font:800 10px var(--font-num);color:var(--caramel-2)}.market-return-quartile i{margin-top:2px;font:650 9.5px/1.3 var(--font-num);font-style:normal;color:var(--espresso);white-space:nowrap}.market-return-stddev{position:relative;cursor:help;display:grid;grid-template-columns:minmax(0,1fr) auto;grid-template-areas:"label value" ". hint";gap:2px 12px;align-items:center;padding:10px 12px 12px;border-top:1px solid var(--grounds);background:color-mix(in srgb,var(--grounds) 12%,var(--foam))}.market-return-stddev>em{grid-area:label;color:var(--mocha);font:700 10px/1.4 var(--font-head);font-style:normal}.market-return-stddev>b{grid-area:value;text-align:right;font:800 18px/1.2 var(--font-num);color:var(--espresso);white-space:nowrap}.market-return-stddev>small{grid-area:hint;text-align:right;color:var(--mocha);font:500 10px/1.4 var(--font-body)}.market-return-moments{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px;padding:9px 12px 11px;border-top:1px solid var(--grounds);background:color-mix(in srgb,var(--grounds) 10%,var(--foam))}.market-return-moment{position:relative;min-width:0;padding:8px 6px;border-radius:var(--radius-element);background:var(--foam);text-align:center;cursor:help}.market-return-moment>em{display:block;color:var(--mocha);font:700 10px/1.35 var(--font-head);font-style:normal}.market-return-moment>em small{display:block;margin-top:2px;font:500 9.5px/1.3 var(--font-body);opacity:.9}.market-return-moment>b{display:block;margin-top:5px;font:800 15px/1.2 var(--font-num);color:var(--espresso);white-space:nowrap}.market-return-moment>u{display:block;margin-top:3px;color:var(--caramel-2);font:700 10px/1.3 var(--font-body);text-decoration:none}.market-return-tip{display:none;position:absolute;left:50%;bottom:calc(100% + 8px);z-index:5;width:min(220px,70vw);transform:translateX(-50%);padding:9px 11px;border-radius:var(--radius-element);background:var(--espresso);color:var(--foam);box-shadow:var(--shadow);font:500 11px/1.55 var(--font-body);font-style:normal;text-align:left;pointer-events:none}.market-return-moment:hover>.market-return-tip,.market-return-moment:focus>.market-return-tip,.market-return-moment:focus-within>.market-return-tip,.market-return-stddev:hover>.market-return-tip,.market-return-stddev:focus>.market-return-tip,.market-return-stddev:focus-within>.market-return-tip{display:block}
  .breadth-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}.breadth-row{display:grid;grid-template-columns:auto minmax(0,1fr);align-items:center;gap:10px;margin:0;padding:12px;border:1px solid var(--grounds);border-radius:var(--radius-element)}.breadth-row b{font-family:var(--font-head)}.breadth-bar{display:flex;height:12px;overflow:hidden;border-radius:var(--radius-inner);background:var(--grounds)}.breadth-above{background:var(--up)}.breadth-below{background:var(--down)}
  .breadth-num{grid-column:1/-1;text-align:right;font:700 13px var(--font-num)}.breadth-num .up{color:var(--up)}.breadth-num .down{color:var(--down)}.breadth-legend{display:flex;gap:16px;margin-top:14px;color:var(--mocha);font-size:12px}.breadth-legend i{display:inline-block;width:9px;height:9px;margin-right:5px}
  .market-chart-card{padding-bottom:10px}.market-chart-head{display:flex;justify-content:space-between;gap:12px;align-items:center;margin-bottom:6px}.market-chart-head h2{margin:0;border:0;padding:0;font:800 22px/1.25 var(--font-head);color:var(--espresso)}.market-periods{display:flex}.market-periods button{border:1px solid var(--grounds);border-right:0;background:var(--foam);padding:7px 14px;cursor:pointer;color:var(--mocha)}.market-periods button:first-child{border-radius:var(--radius-inner) 0 0 var(--radius-inner)}.market-periods button:last-child{border-right:1px solid var(--grounds);border-radius:0 var(--radius-inner) var(--radius-inner) 0}.market-periods button.on{background:var(--espresso);color:#fff}
  #homeIndexChart svg{width:100%;height:auto;display:block;touch-action:none;cursor:grab;user-select:none}#homeIndexChart svg.dragging{cursor:grabbing}.home-chart-read{min-height:20px;font:12px var(--font-num);color:var(--mocha);margin:2px 0 0 45px}.market-chart-note{font-size:11px;color:var(--mocha);text-align:right;margin-top:-3px}
  /* 「今日觀察」只是區段標題與內容容器，不另外鋪一層卡片底色。 */
  .home-action-panel{padding:0;background:transparent;border:0;box-shadow:none}
  .home-action-panel .qhead,.home-action-panel .home-section-note{display:none}
  .home-action-panel .home-actions{max-width:none;grid-template-columns:1fr;gap:14px}
  #home>.qhead{max-width:1180px}
  .home-section-note{max-width:560px;margin:-6px auto 12px;color:var(--mocha);font-size:12px;line-height:1.65}
  .home-actions{max-width:none;margin:0;display:grid;grid-template-columns:1fr;gap:14px}
  .home-actions .hs-box,.home-actions .home-industry{margin:0;min-width:0;max-width:none;border:0;border-radius:var(--radius-page)}
  .home-industry{display:block;text-decoration:none;color:inherit;background:linear-gradient(180deg,var(--foam),#F6EAD6)}
  .home-industry:hover{transform:translateY(-1px)}
  .hs-box{max-width:none}
  .home-actions .hs-n{font-size:38px;color:#24362C}
  .home-shortcuts{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:14px}
  .home-shortcuts>.island-shortcut:only-child{grid-column:1/-1}
  .island-shortcut{display:flex;min-height:150px;flex-direction:column;padding:20px;background:linear-gradient(180deg,var(--foam),#F6EAD6);color:var(--espresso);text-decoration:none}
  .island-shortcut>b{display:block;font:800 22px/1.3 var(--font-head);letter-spacing:.02em;color:var(--espresso)}
  .island-shortcut>b span{font:inherit;color:inherit;margin:0}
  .island-shortcut>span{display:block;margin:10px 0 12px;color:var(--mocha);font:400 13.5px/1.7 var(--font-body)}
  .island-shortcut>span span{font:inherit;color:inherit;margin:0}
  .island-shortcut>em{display:block;margin-top:auto;color:var(--caramel-2);font:800 13px var(--font-body);font-style:normal}
  .island-shortcut>em span{font:inherit;color:inherit;margin:0}
  .home-industry-head{display:flex;justify-content:space-between;align-items:baseline;gap:12px;margin-bottom:12px}
  .home-industry-head h2{margin:0;border:0;padding:0;font:800 22px/1.25 var(--font-head);letter-spacing:.02em;color:var(--espresso)}
  .home-industry-head h2 span{font:inherit;color:inherit}
  .home-industry-head>span{flex:0 0 auto;color:var(--caramel-2);font:800 13px var(--font-body)}
  .home-industry-head>span span{font:inherit;color:inherit}
  .home-industry-list{display:flex;flex-direction:column;gap:8px}
  .home-industry-item{display:flex;align-items:baseline;justify-content:space-between;gap:10px;width:100%;padding:9px 12px;border-radius:var(--radius-element);background:rgba(255,255,255,.72);box-sizing:border-box}
  .home-industry-item b{font:800 15px/1.35 var(--font-head);color:var(--espresso)}
  .home-industry-item small{color:var(--mocha);font:500 12px/1.4 var(--font-body)}
  .home-industry-asof,.home-industry-empty{width:100%;padding:2px 4px;color:var(--mocha);font:400 12px/1.6 var(--font-body)}
  /* 產業速報預設展開，仍可點收合；不要再藏進市場狀態裡。 */
  .home-industry>summary{cursor:pointer;list-style:none}
  .home-industry>summary::-webkit-details-marker{display:none}
  .home-industry:not([open])>:not(summary){display:none}
  .home-industry:not([open])>.home-industry-head{margin-bottom:0}
  .home-industry>summary h2{margin:0}
  .home-industry-toggle{display:inline-flex;align-items:center;gap:4px;border:1px solid var(--grounds);border-radius:var(--radius-full);background:var(--foam);color:var(--mocha)!important;padding:6px 12px;font:700 12px var(--font-body)!important;box-shadow:var(--shadow);white-space:nowrap}
  .home-industry .fold-open{display:none}
  .home-industry[open] .fold-closed{display:none}
  .home-industry[open] .fold-open.q-zh,.home-industry[open] .fold-open.q-en{display:inline}
  .home-industry-more{display:inline-block;margin-top:12px;color:var(--caramel-2);font:800 13px var(--font-body);text-decoration:none}
  .liquidity-dashboard{padding:0!important;margin:0 0 12px}
  .liquidity-chart-wrap{padding:0 16px 16px}.fed-policy-head{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;margin-bottom:14px}.fed-policy-head h2{margin:0 0 6px;border:0;padding:0;font:800 22px/1.25 var(--font-head);letter-spacing:.02em;color:var(--espresso)}.fed-policy-head h2 span{font:inherit;color:inherit}.fed-policy-head p{margin:0;color:var(--mocha);font:400 13px/1.6 var(--font-body)}.fed-policy-status{display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end}.policy-status{white-space:nowrap;border:1px solid var(--grounds);border-radius:var(--radius-full);padding:4px 8px;font-size:11px;color:var(--mocha);background:var(--foam)}.policy-status.ok{color:var(--up);border-color:color-mix(in srgb,var(--up) 45%,var(--grounds))}.policy-status.warn{color:var(--caramel-2)}.policy-status.danger{color:var(--down)}
  .fed-policy-fold{border:1px solid var(--grounds);border-radius:var(--radius-container);background:color-mix(in srgb,var(--foam) 92%,var(--grounds));overflow:hidden}.fed-policy-fold+.fed-policy-fold{margin-top:10px}.fed-policy-fold>summary{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px 16px;cursor:pointer;list-style:none;font-family:var(--font-head);font-weight:850;color:var(--espresso)}.fed-policy-fold>summary::-webkit-details-marker{display:none}.fed-policy-fold>summary:after{content:'›';font:700 24px/1 var(--font-num);color:var(--caramel-2);transform:rotate(90deg);transition:transform .18s}.fed-policy-fold[open]>summary:after{transform:rotate(-90deg)}.fed-policy-fold>summary small{margin-left:8px;font:500 11px var(--font-num);color:var(--mocha)}.policy-detail-fold>.policy-board{padding:0 16px 4px}.liquidity-dashboard{padding:0 16px 16px}.liquidity-hero{display:flex;align-items:center;justify-content:space-between;gap:14px;padding:16px 18px;border-radius:var(--radius-element);background:linear-gradient(135deg,color-mix(in srgb,var(--caramel) 22%,var(--foam)),color-mix(in srgb,var(--up) 10%,var(--foam)));border:1px solid color-mix(in srgb,var(--caramel) 45%,var(--grounds))}.liquidity-hero small{color:var(--mocha)}.liquidity-hero h3{margin:3px 0 2px;font:850 27px var(--font-num)}.liquidity-delta{white-space:nowrap;padding:6px 9px;border-radius:var(--radius-full);background:var(--foam);color:var(--up);font:700 12px var(--font-num)}.liquidity-metrics{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px;margin:10px 0 16px}.liquidity-metric{min-width:0;padding:12px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--foam)}.liquidity-metric-top{display:flex;align-items:flex-start;justify-content:space-between;gap:4px;font-size:11px;font-weight:800;color:var(--espresso)}.liquidity-metric code{font-size:9px;color:var(--mocha)}.liquidity-metric>b{display:block;margin:8px 0 1px;font:800 17px var(--font-num);overflow-wrap:anywhere}.liquidity-metric>small{display:block;color:var(--caramel-2);font:700 10px var(--font-num)}.liquidity-metric>p{margin:8px 0 0;color:var(--mocha);font-size:10.5px;line-height:1.45}.liquidity-chart-head{display:flex;align-items:flex-end;justify-content:space-between;gap:12px;margin-bottom:8px}.liquidity-chart-head h3{margin:0;font-size:16px}.liquidity-chart-formula{color:var(--mocha);font:600 10px/1.45 var(--font-num)}.liquidity-chart-head p{margin:2px 0 0;color:var(--mocha);font-size:10px}.liquidity-tabs{display:flex;gap:5px;flex-wrap:wrap;justify-content:flex-end}.liquidity-tabs button{border:1px solid var(--grounds);border-radius:var(--radius-full);background:var(--foam);color:var(--mocha);padding:5px 9px;font:700 10px var(--font-num);cursor:pointer}.liquidity-tabs button.on{background:var(--espresso);border-color:var(--espresso);color:var(--foam)}#liquidityChart{position:relative;min-height:220px;border:1px solid var(--grounds);border-radius:var(--radius-element);padding:7px;background:var(--foam)}#liquidityChart svg{display:block;width:100%;height:auto;touch-action:none}.liquidity-chart-read{min-height:18px;padding:2px 5px;color:var(--espresso);font:700 11px var(--font-num)}.liquidity-formula-note{margin:8px 2px 0;color:var(--mocha);font-size:10px;line-height:1.5}
  .policy-rate-history{margin-top:13px;padding-top:10px;border-top:1px dashed var(--grounds)}.policy-rate-history-head{display:flex;align-items:center;justify-content:space-between;gap:8px;color:var(--mocha);font-size:10px;font-weight:700}.policy-rate-history-head>span{white-space:nowrap;font:600 9px var(--font-num)}.policy-rate-history-head i{display:inline-block;width:7px;height:2px;margin:0 3px 2px 7px;vertical-align:middle}.policy-rate-history-head i.effr{background:var(--caramel-2)}.policy-rate-history-head i.iorb{background:var(--up)}#policyRateChart{min-height:145px;margin-top:5px}#policyRateChart svg{display:block;width:100%;height:auto;touch-action:none}.policy-rate-read{min-height:17px;color:var(--espresso);font:700 10px var(--font-num)}
  .fiscal-trend{margin-top:13px;padding-top:10px;border-top:1px dashed var(--grounds)}.fiscal-trend-head{display:flex;align-items:flex-start;justify-content:space-between;gap:8px;color:var(--mocha);font-size:10px;font-weight:700}.fiscal-trend-tabs{display:flex;justify-content:flex-end;gap:4px;flex-wrap:wrap}.fiscal-trend-tabs button{border:1px solid var(--grounds);border-radius:var(--radius-full);background:var(--foam);color:var(--mocha);padding:3px 6px;font:700 9px var(--font-num);cursor:pointer}.fiscal-trend-tabs button.on{background:var(--espresso);border-color:var(--espresso);color:var(--foam)}.fiscal-trend-chart{min-height:132px;margin-top:5px}.fiscal-trend-chart svg{display:block;width:100%;height:auto;touch-action:none}.fiscal-trend-read{min-height:17px;color:var(--espresso);font:700 10px var(--font-num)}
  .funding-content{padding:0 16px 16px}.funding-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.funding-card{min-width:0;padding:14px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--foam)}.funding-card h3{margin:0 0 8px;font-size:14px}.funding-card strong{font:800 26px var(--font-num)}.funding-card p{font-size:11px;color:var(--mocha);line-height:1.6;margin:6px 0}.funding-table-wrap{overflow-x:auto;margin:12px 0}.funding-table{width:100%;border-collapse:collapse;font:12px var(--font-num);text-align:right}.funding-table caption{text-align:left;font-weight:700;padding:8px 0}.funding-table td,.funding-table th{padding:10px 8px;border-bottom:1px solid var(--grounds)}.funding-table th:first-child{text-align:left}.funding-table th small{display:block;font-size:9px;font-weight:400}.funding-content>details>summary{cursor:pointer;color:var(--caramel-2);font-size:12px}@media(max-width:560px){.funding-content{padding:0 10px 12px}.funding-grid{grid-template-columns:1fr}.funding-table{font-size:10px}.funding-table td,.funding-table th{padding:8px 4px}.funding-table th small{font-size:8px}}
  .fed-policy-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.fed-policy-block{border:1px solid var(--grounds);border-radius:var(--radius-element);padding:13px 14px;background:color-mix(in srgb,var(--foam) 88%,var(--grounds))}.fed-policy-block h3{font-size:15px;margin:0 0 9px}.policy-kpis{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px}.policy-kpi{min-width:0}.policy-kpi small{display:block;color:var(--mocha);font-size:11px;line-height:1.35}.policy-kpi b{display:block;margin-top:2px;font:700 17px var(--font-num);overflow-wrap:anywhere}.policy-note{margin:9px 0 0;color:var(--mocha);font-size:11px;line-height:1.55}.auction-list{margin:8px 0 0;padding:0;list-style:none;color:var(--mocha);font-size:11px;line-height:1.55}.auction-list b{color:var(--espresso)}.fomc-line{margin-top:10px;padding:10px 13px;border-left:4px solid var(--caramel);background:color-mix(in srgb,var(--foam) 82%,var(--caramel) 18%);font-size:12px}.fed-reading{margin-top:12px}.fed-source{margin-top:10px;color:var(--mocha);font-size:10.5px;line-height:1.5}.fed-source a{color:var(--caramel-2)}.margin-debt-wrap{padding:0 16px 16px}.margin-debt-kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-bottom:10px}.margin-debt-kpis>div{padding:11px 12px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--foam)}.margin-debt-kpis small{display:block;color:var(--mocha);font-size:10.5px}.margin-debt-kpis b{display:block;margin-top:4px;font:800 18px var(--font-num)}.margin-debt-fallback{margin:0 0 10px;color:var(--caramel-2);font:700 12px/1.55 var(--font-body)}#marginDebtChart{border:1px solid var(--grounds);border-radius:var(--radius-element);padding:7px;background:var(--foam)}#marginDebtChart svg{display:block;width:100%;height:auto;touch-action:none}.margin-debt-read{min-height:18px;padding:2px 5px;color:var(--espresso);font:700 11px var(--font-num)}.margin-debt-note{margin:8px 2px 0;color:var(--mocha);font-size:10.5px;line-height:1.55}@media(max-width:560px){.margin-debt-wrap{padding:0 0 12px}.margin-debt-kpis{grid-template-columns:1fr 1fr}.margin-debt-kpis>div{padding:10px}.margin-debt-kpis b{font-size:16px}}
  .policy-indicator-board{padding:0 14px 16px}.indicator-section{padding:20px 0}.indicator-section+.indicator-section{border-top:1px solid var(--grounds)}.indicator-section-head{display:flex;align-items:flex-start;gap:12px;margin-bottom:10px}.indicator-section-no{display:grid;place-items:center;flex:0 0 38px;height:38px;border-radius:var(--radius-element);background:var(--espresso);color:var(--foam);font:800 12px var(--font-num)}.indicator-section-head h3{margin:0;font-size:22px;line-height:1.25}.indicator-section-head p{margin:4px 0 0;color:var(--mocha);font-size:12px;line-height:1.6}.indicator-summary{display:flex;gap:10px;align-items:flex-start;margin:0 0 12px;padding:11px 13px;border-radius:var(--radius-element);background:color-mix(in srgb,var(--caramel) 11%,var(--foam));color:var(--mocha);font-size:12px;line-height:1.6}.indicator-summary>b{flex:0 0 auto;color:var(--caramel-2)}.indicator-card-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.indicator-card{min-width:0;padding:17px 18px;border:1px solid var(--grounds);border-radius:var(--radius-container);background:var(--foam);box-shadow:0 3px 12px rgba(73,49,31,.04)}.indicator-card-wide{grid-column:1/-1}.indicator-card>header{display:flex;align-items:flex-start;justify-content:space-between;gap:10px}.indicator-card h4{margin:0;font-size:16px;line-height:1.35}.indicator-card header p{margin:3px 0 0;color:var(--mocha);font-size:11px;line-height:1.45}.indicator-model-badge{flex:0 0 auto;padding:4px 7px;border:1px solid color-mix(in srgb,var(--caramel-2) 45%,var(--grounds));border-radius:var(--radius-full);color:var(--caramel-2);font-size:9px;font-weight:800}.indicator-value{margin:15px 0 2px;font:850 27px/1.15 var(--font-num);white-space:nowrap;color:var(--espresso);overflow-x:auto;scrollbar-width:none}.indicator-value::-webkit-scrollbar{display:none}.indicator-change{margin-top:6px;color:var(--mocha);font:650 11px/1.45 var(--font-num)}.indicator-direction{display:inline-flex;align-items:center;gap:6px;margin-top:10px;padding:6px 9px;border:1px solid var(--grounds);border-radius:var(--radius-full);font-size:11px;font-weight:800}.indicator-direction>b{font-size:15px;line-height:1}.indicator-direction.positive{color:#2f7a53;background:color-mix(in srgb,#2f7a53 8%,var(--foam));border-color:color-mix(in srgb,#2f7a53 38%,var(--grounds))}.indicator-direction.negative{color:#b64034;background:color-mix(in srgb,#b64034 8%,var(--foam));border-color:color-mix(in srgb,#b64034 38%,var(--grounds))}.indicator-direction.neutral{color:#8a6514;background:color-mix(in srgb,#b98216 10%,var(--foam));border-color:color-mix(in srgb,#8a6514 35%,var(--grounds))}.indicator-explain{margin:12px 0 0;color:var(--mocha);font-size:12px;line-height:1.65}.indicator-detail-rows{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px;margin-top:10px}.indicator-detail-rows>div{padding:9px 10px;border-radius:var(--radius-element);background:color-mix(in srgb,var(--grounds) 25%,var(--foam))}.indicator-detail-rows span{display:block;color:var(--mocha);font-size:10px}.indicator-detail-rows b{display:block;margin-top:2px;font:800 15px var(--font-num);white-space:nowrap}.indicator-more{margin-top:12px;border-top:1px dashed var(--grounds);padding-top:9px}.indicator-more>summary{cursor:pointer;list-style:none;color:var(--caramel-2);font-size:11px;font-weight:800}.indicator-more>summary::-webkit-details-marker{display:none}.indicator-more>summary:after{content:' ＋';font-family:var(--font-num)}.indicator-more[open]>summary:after{content:' −'}.indicator-more>div{padding-top:9px;color:var(--mocha);font-size:10.5px;line-height:1.65}.policy-board-meta{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-top:11px}.policy-board-limit{margin:0;max-width:650px;color:var(--mocha);font-size:10.5px;line-height:1.55}.liquidity-periods{display:flex;justify-content:flex-end;margin:0 0 8px}.liquidity-periods button{border:1px solid var(--grounds);border-right:0;background:var(--foam);padding:6px 12px;cursor:pointer;color:var(--mocha);font:700 10px var(--font-num)}.liquidity-periods button:first-child{border-radius:var(--radius-inner) 0 0 var(--radius-inner)}.liquidity-periods button:last-child{border-right:1px solid var(--grounds);border-radius:0 var(--radius-inner) var(--radius-inner) 0}.liquidity-periods button.on{background:var(--espresso);color:var(--foam)}
  .policy-board{margin:0;padding:0;list-style:none;border-top:1px solid var(--grounds)}.policy-board li{display:grid;grid-template-columns:130px minmax(0,.9fr) minmax(0,1.3fr);align-items:center;gap:14px;padding:12px 2px;border-bottom:1px dashed var(--grounds)}.policy-board li.policy-board-section{display:block;padding:15px 2px 7px;border-bottom:1px solid var(--grounds);font-family:var(--font-head);font-weight:800;color:var(--caramel-2)}.policy-board-section small{margin-left:8px;font-family:var(--font-num);font-weight:500;color:var(--mocha)}.policy-board-label{font-weight:800;color:var(--espresso)}.policy-board-label small{display:block;margin-top:2px;font-size:10px;font-weight:500;color:var(--mocha)}.policy-board-data{font:700 13px/1.55 var(--font-num);color:var(--espresso)}.policy-board-read{font-size:12px;line-height:1.6;color:var(--mocha)}.policy-board-read b{color:var(--caramel-2)}.policy-board-meta{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-top:11px}.policy-board-limit{margin:0;max-width:650px;color:var(--mocha);font-size:10.5px;line-height:1.55}
  @media(max-width:900px){.liquidity-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.liquidity-metric:last-child{grid-column:1/-1}.liquidity-chart-head{align-items:flex-start;flex-direction:column}.liquidity-tabs{justify-content:flex-start}}
  @media(max-width:560px){.fed-policy-panel{padding:16px}.fed-policy-head{display:block}.fed-policy-head h2{font:800 22px/1.25 var(--font-head);color:var(--espresso)}.fed-policy-head p{color:var(--mocha);font:400 13px/1.6 var(--font-body)}.fed-policy-status{justify-content:flex-start;margin-top:10px}.fed-policy-grid{grid-template-columns:1fr}.policy-kpis{grid-template-columns:1fr 1fr}.fed-policy-fold{background:color-mix(in srgb,var(--foam) 92%,var(--grounds));border-color:var(--grounds)}.fed-policy-fold>summary{padding:13px 12px;color:var(--espresso);font-family:var(--font-head)}.fed-policy-fold>summary small{display:block;margin:3px 0 0;color:var(--mocha)}.liquidity-dashboard{padding:0 0 11px}.liquidity-hero{align-items:flex-start;flex-direction:column;padding:14px;background:linear-gradient(135deg,color-mix(in srgb,var(--caramel) 22%,var(--foam)),color-mix(in srgb,var(--up) 10%,var(--foam)));border-color:color-mix(in srgb,var(--caramel) 45%,var(--grounds))}.liquidity-hero h3{font:850 24px var(--font-num);color:var(--espresso)}.liquidity-metrics{grid-template-columns:1fr 1fr}.liquidity-metric{padding:10px;background:var(--foam);border-color:var(--grounds);color:var(--espresso)}.liquidity-metric:last-child{grid-column:1/-1}.liquidity-tabs{display:grid;grid-template-columns:repeat(3,1fr);width:100%}.liquidity-tabs button{padding:7px 4px;background:var(--foam);color:var(--mocha);border-color:var(--grounds)}.liquidity-tabs button.on{background:var(--espresso);border-color:var(--espresso);color:var(--foam)}#liquidityChart{min-height:0}#liquidityChart{background:var(--foam);border-color:var(--grounds)}.policy-indicator-board{padding:0 0 12px}.indicator-section{padding:18px 0}.indicator-section-head{gap:9px}.indicator-section-no{flex-basis:34px;height:34px;background:var(--espresso);color:var(--foam)}.indicator-section-head h3{font-size:19px;color:var(--espresso)}.indicator-summary{display:block;padding:10px 12px;background:color-mix(in srgb,var(--caramel) 11%,var(--foam));color:var(--mocha)}.indicator-summary>b{display:block;margin-bottom:3px;color:var(--caramel-2)}.indicator-card-grid{grid-template-columns:1fr;gap:10px}.indicator-card,.indicator-card-wide{grid-column:auto;padding:16px;background:var(--foam);border-color:var(--grounds);color:var(--espresso)}.indicator-card h4{font-size:15px;color:var(--espresso)}.indicator-value{font-size:24px;color:var(--espresso)}.indicator-explain{font-size:12px;line-height:1.6;color:var(--mocha)}.indicator-detail-rows{grid-template-columns:1fr 1fr}.indicator-direction{max-width:100%;box-sizing:border-box}.policy-board li{grid-template-columns:1fr;gap:3px;padding:12px 0}.policy-board-label{color:var(--caramel-2)}.policy-board-data{font-size:13px;color:var(--espresso)}.policy-board-read{font-size:11.5px;color:var(--mocha)}}
  @media(min-width:1024px){
    /* 桌機 100% 直接呈現原本瀏覽器 120% 的閱讀比例；平板與手機不套用。
       基準值改成 120%：瀏覽器縮放顯示 100% 時，畫面等同過去的 120%。 */
    body{zoom:1.2}
    .market-return-quartiles>em{font-size:11.5px;line-height:1.5}
    .market-return-quartile{padding:8px 5px}
    .market-return-quartile b{font-size:11.5px}
    .market-return-quartile i{font-size:11px;line-height:1.45}

    /* 桌機資料工作區：說明維持窄欄，篩選／比較／看圖的頁面展開。 */
    #p1,#p3,#pstructure,#pind,#pmac,#pm,#pgrow,#pbeat,#p5,#p9,#p8,#p10,#p7,#p11{
      max-width:1180px;margin-left:auto;margin-right:auto}
    #p1>.pgintro,#p3>.pgintro,#pstructure>.pgintro,#pind>.pgintro,#pmac>.pgintro,
    #p8>.pgintro,#p10>.pgintro,#p7>.pgintro,#p11>.pgintro,#pgrow>.pgintro,#pbeat>.pgintro{max-width:760px}

    #p1.page.show,#p3.page.show{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;align-items:start}
    #p1>.ptitle,#p1>.pgintro,#p1>#modeCard,#p1>.screen-tools,#p1>.gobtn,#p1>.status,#p1>#result1,#p1>.screen-grid,#p1>.screen-advanced,
    #p3>.ptitle,#p3>.pgintro,#p3>.screen-tools,#p3>.gobtn,#p3>.status,#p3>#result3{grid-column:1/-1}
    #p1>.card,#p3>.card{max-width:none;margin:0;min-height:168px}
    #p1>.screen-grid{max-width:none;margin-left:0;margin-right:0}
    #p1>.screen-grid .card{max-width:none;margin:0;min-height:168px}
    #p1>.screen-tools,#p3>.screen-tools,#p1>.status,#p3>.status,#p1>#result1,#p3>#result3{max-width:none}
    #p1>.gobtn,#p3>.gobtn{max-width:360px;justify-self:end}

    #pstructure>.card,.structure-screen-controls{max-width:none}
    /* ⚠ 飆股結構桌機四欄；勿改回兩欄。必須與台股 #pstructure 對齊。 */
    .structure-screen-controls{grid-template-columns:repeat(4,minmax(0,1fr))}
    #pstructure>.gobtn{max-width:360px;margin-left:auto}
    #pstructure>#structureScreenResult,#pstructure>.status{max-width:none}
    #pstructure>.screen-summary{max-width:560px}

    #pind>.card{max-width:none}
    #pind>.card:first-of-type{display:grid;grid-template-columns:minmax(270px,.72fr) minmax(0,1.28fr);gap:0 22px;align-items:start}
    #pind>.card:first-of-type .ind-kind-tabs{grid-column:1;grid-row:1}
    #pind>.card:first-of-type .ind-search{grid-column:1;grid-row:2}
    #pind>.card:first-of-type .ind-taxonomy-meta{grid-column:1;grid-row:3}
    #pind>.card:first-of-type>h2{grid-column:2;grid-row:1;margin-bottom:12px}
    #pind>.card:first-of-type .ind-quad{grid-column:2;grid-row:2 / span 2;grid-template-columns:repeat(2,minmax(0,1fr));align-self:stretch}
    /* Keep the default-open industry filters above, rather than beside, the rankings. */
    #pind>.card:nth-of-type(2){display:block}
    #pind>.card:nth-of-type(2) .ind-filter-tools{position:static;top:auto;width:100%;box-sizing:border-box}

    #pmac>.card{max-width:760px}
    #macroBox{max-width:none}
    #macroBox .macro-countries .card,#macroBox .macro-yields .card{max-width:none;margin:0}
    #macroBox>.card{max-width:none}
    #macroBox>.status{max-width:none;margin:8px 0 14px}
    .macro-countries,.macro-yields{display:grid;gap:14px;margin:0 0 14px}
    .macro-countries{grid-template-columns:repeat(auto-fit,minmax(240px,1fr))}
    .macro-countries .macro-grid{grid-template-columns:1fr}
    .macro-yields{grid-template-columns:repeat(2,minmax(0,1fr));align-items:stretch}
    .macro-yields>.yield-card{height:100%}

    #pm>.card{max-width:none}
    #pm .alinks{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
    #pm .alinks li{margin:0}

    #pgrow>#resultGrow,#p5>.card,#p9>.card{max-width:none}
    #pgrow>#resultGrow .card{max-width:none}
    #pgrow .growlist{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px 16px}
    #pbeat>#resultBeat,#pbeat>#resultBeat .card{max-width:none}
    #pbeat .beatlist{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px 16px}

    /* 我的績效：左欄基本設定＋逐月填寫、右欄挑戰大盤。
       用獨立 .tw-compare 兩欄（align-items:start），不要讓大盤結果跨列撐高左欄，否則逐月填寫會往下跑。 */
    #p7 .tw-compare{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(280px,.95fr);gap:14px;align-items:start}
    #p7 .tw-compose>.card,#p7 .tw-market-card{max-width:none;margin-left:0;margin-right:0}
    #p7 .tw-compose>.gobtn{max-width:360px;margin-left:auto}

    /* 正2 逐月績效：整頁閱讀欄置中，不要貼左吃滿 1440。 */
    #p11{max-width:720px;margin-left:auto;margin-right:auto}
    #p11>.pgintro,#p11>#resultLev,#p11 .scard,#p11>#resultLev>.card{max-width:720px;margin-left:auto;margin-right:auto}
    #p11 .pgintro-b p{text-align:center}

    #p8.page.show,#p10.page.show{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;align-items:start}
    #p8>.ptitle,#p8>.pgintro,#p8>.gobtn,#p8>.status,#p8>#rkResult,
    #p10>.ptitle,#p10>.pgintro,#p10>.gobtn,#p10>.status,#p10>#dedResult,#p10>.ded-warn{grid-column:1/-1}
    #p8>.card,#p10>.card{max-width:none;margin:0}
    #p8>.gobtn,#p10>.gobtn{max-width:360px;justify-self:end}
    #rkResult{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:14px}
    #rkResult .rk-card{max-width:none;margin:0}
  }
  @media(min-width:761px){
    .home-dashboard .market-chart-card{align-self:stretch;display:grid;grid-template-rows:auto minmax(0,1fr) auto;height:100%}
    .market-chart-card #homeIndexChart{display:grid;min-height:0}
    #homeIndexChart svg{height:100%;min-height:260px}
    /* 桌機品牌列：與主頁同色的 fixed 獨立區塊，避免捲動內容從控制項下方穿過。 */
    :root{--desktop-brand-bar-h:64px}
    #brandBar{
      position:fixed;z-index:110;top:0;left:0;right:0;display:flex;align-items:center;gap:14px;
      height:var(--desktop-brand-bar-h);padding:0 14px;background:var(--milk);border:0;box-shadow:none
    }
    #brandBar #menuBtn,#brandBar #topBrand,#brandBar #topBtns{position:static;top:auto;left:auto;right:auto;z-index:auto}
    #brandBar #menuBtn{order:0;flex:0 0 46px;width:46px;min-width:46px;height:46px;aspect-ratio:1}
    #brandBar #topBrand{order:1;flex:0 1 250px;min-width:180px}
    #desktopStockSearch{order:2;position:relative;display:block;flex:1 1 720px;max-width:1100px;min-width:260px}
    #desktopStockSearchInput{width:100%;height:42px;box-sizing:border-box;border:1.5px solid var(--grounds);border-radius:var(--radius-element);background:var(--foam);color:var(--espresso);padding:0 42px 0 14px;font:700 14px var(--font-body);outline:none}
    #desktopStockSearchInput:focus{border-color:var(--caramel-2);box-shadow:0 0 0 3px rgba(198,138,62,.12)}
    #desktopStockSearchIcon{position:absolute;right:13px;top:50%;transform:translateY(-50%);pointer-events:none;color:var(--mocha);font-size:16px}
    #desktopStockSearchResults{display:none;position:absolute;z-index:140;top:48px;left:0;right:0;max-height:420px;overflow:auto;padding:6px;background:var(--foam);border:1px solid var(--grounds);border-radius:var(--radius-container);box-shadow:0 14px 36px rgba(60,42,20,.18)}
    #desktopStockSearchResults.show{display:grid;gap:4px}
    .desktop-stock-hit{display:grid;grid-template-columns:54px minmax(0,1fr) auto;gap:10px;align-items:center;padding:10px 11px;border-radius:var(--radius-element);color:inherit;text-decoration:none}
    .desktop-stock-hit:hover,.desktop-stock-hit:focus{background:rgba(198,138,62,.12);outline:none}
    .desktop-stock-hit-rank{font:700 11px var(--font-num);color:var(--mocha)}
    .desktop-stock-hit-main{min-width:0}
    .desktop-stock-hit-main b{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font:800 14px var(--font-head)}
    .desktop-stock-hit-main small{display:block;margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--mocha);font-size:11px}
    .desktop-stock-hit-code{margin-right:7px;color:var(--caramel-2);font-family:var(--font-num)}
    .desktop-stock-hit-arrow{font-size:18px;color:var(--caramel-2)}
    .desktop-stock-empty{padding:11px 12px;color:var(--mocha);font-size:12px}
    #brandBar #topBtns{order:3;flex:0 0 auto;margin-left:auto}
    .wrap{padding-top:calc(var(--desktop-brand-bar-h) + 14px)}
  }
  @media(max-width:760px){
    /* 手機 Logo 列：與主頁同色的 fixed 獨立區塊；opaque 底色避免捲動內容透出重疊。 */
    :root{--brand-bar-h:52px}
    #brandBar{
      position:fixed;z-index:100;top:0;left:0;right:0;
      display:flex;align-items:center;gap:10px;
      height:calc(var(--brand-bar-h) + env(safe-area-inset-top));
      min-height:calc(var(--brand-bar-h) + env(safe-area-inset-top));
      padding:0 12px;
      padding-top:env(safe-area-inset-top);
      box-sizing:border-box;
      background:var(--milk);
      border-bottom:0;
      box-shadow:none;
    }
    #menuBtn,#topBrand,#topBtns{position:static;top:auto;left:auto;right:auto}
    #desktopStockSearch{display:none!important}
    #menuBtn{
      display:flex!important;flex:0 0 40px;width:40px;min-width:40px;height:40px;aspect-ratio:1;
      background:radial-gradient(circle at 30% 28%, #5A4030, #24362C);
      box-shadow:0 6px 14px rgba(36,54,44,.18)
    }
    #topBrand{flex:1 1 auto;min-width:0;margin:0;pointer-events:none}
    #topBrand b{font-size:18px;line-height:1.15}
    #topBrand small{display:none}
    #topBtns{flex:0 0 auto;margin:0;gap:6px}
    #topBtns #themeBtn,#topBtns #langBtn{display:none}
    #topArticlesLink,#topMenuLink{height:40px;padding:0 12px;box-shadow:none;font-size:13px}
    #mktBtn{width:42px;min-width:42px;padding:0;justify-content:center}
    #mktBtn span{display:none}
    /* 預留與頂欄等高的空間，內容從欄位下方開始，滑動時不會鑽進／重疊頂欄。 */
    .wrap{padding-top:calc(var(--brand-bar-h) + env(safe-area-inset-top) + 12px)}
    .bpromise,.market-view-toggle{margin-left:0}
    /* 手機首頁固定順序：今日市場 → 強勢股篩選 → 展開市場狀態 → 產業 → 選股環境 → 寬度 → 大盤 → 聯準會 */
    .home-dashboard{display:flex;flex-direction:column;gap:15px}
    .home-dashboard .market-now,.home-dashboard .market-now-grid{display:contents}
    .home-dashboard .market-chart-card,
    .home-dashboard .home-action-panel,
    .home-dashboard .market-now-hero,
    .home-dashboard .market-view-toggle,
    .home-dashboard .home-industry,
    .home-dashboard .market-returns-card,
    .home-dashboard .market-breadth-card,
    .home-dashboard .fed-policy-panel{grid-column:auto;grid-row:auto;width:100%}
    .home-dashboard .market-now-hero{order:1}
    .home-dashboard .home-action-panel{order:2}
    .home-dashboard .market-view-toggle{order:3}
    .home-dashboard .home-industry{order:4}
    .home-dashboard .market-returns-card{order:5}
    .home-dashboard .market-breadth-card{order:6}
    .home-dashboard .market-chart-card{order:7}
    .home-dashboard .fed-policy-panel{order:8}
    .home-action-panel .home-actions{gap:15px}
    .home-shortcuts{grid-template-columns:1fr;gap:15px;margin-top:15px}
    .island-shortcut>b,.hs-head b,.home-industry-head h2,.market-data-card h2,.fed-policy-head h2{font-size:22px;font-weight:800;line-height:1.25}
    .market-now-title h1{font-size:30px}
  }
  @media(max-width:560px){.reading-row{grid-template-columns:54px 1fr}.ind-change-grid,.ind-stock-list{grid-template-columns:1fr}}
  @media(max-width:560px){.market-now-grid,.market-return-grid,.breadth-grid{grid-template-columns:1fr}.market-now-hero{padding:17px 18px}.market-now-title h1{font-size:30px}.market-now-badge{padding:6px 13px}.market-return-stats{grid-template-columns:minmax(0,1fr) 108px}.market-return-participation,.market-return-med{padding:12px}.market-return-count b{font-size:24px}.market-return-quartiles{grid-template-columns:repeat(2,minmax(0,1fr))}.market-return-quartile i{font-size:10px}.market-return-stddev{grid-template-columns:1fr;grid-template-areas:"label" "value" "hint";justify-items:center;text-align:center;gap:4px}.market-return-stddev>b,.market-return-stddev>small{text-align:center}.market-return-moments{grid-template-columns:1fr;justify-items:stretch}.market-return-moment{text-align:center}.market-chart-head{align-items:flex-start;flex-direction:column}.market-periods,.liquidity-periods{width:100%}.market-periods button,.liquidity-periods button{flex:1;padding:7px 5px}}
  /* 今日市場：市場階段（可展開看說明） */
  /* 股票選擇器（均線扣抵等頁面共用） */
  .stockpick { position:relative; }
  .stockpick input { width:100%; padding:11px; font-size:15px; border:1.5px solid var(--grounds);
            border-radius:var(--radius-element); background:#fff; box-sizing:border-box; font-family:inherit; }
  .stockpick input:focus { outline:none; border-color:var(--caramel); }
  .suggest { display:none; position:absolute; z-index:30; left:0; right:0; top:100%;
            margin-top:4px; max-height:240px; overflow-y:auto; background:#fff;
            border:1.5px solid var(--grounds); border-radius:var(--radius-element); box-shadow:var(--shadow); }
  .suggest.show { display:block; }
  .suggest div { padding:10px 12px; cursor:pointer; font-size:14.5px; color:var(--espresso);
            border-bottom:1px solid var(--milk); }
  .suggest div:last-child { border-bottom:none; }
  .suggest div:hover, .suggest div.on { background:var(--milk); }
  .suggest div b { font-family:var(--font-num); margin-right:8px; color:var(--caramel-2); }
  .suggest .empty { color:var(--mocha); cursor:default; }
  .picked { margin-top:8px; padding:9px 12px; background:var(--milk); border-radius:var(--radius-element);
            font-size:14.5px; color:var(--espresso); display:flex; justify-content:space-between;
            align-items:center; }
  .picked .clr { color:var(--caramel-2); cursor:pointer; font-size:13px; }
  .mk-box { max-width:560px; margin:0 auto 16px; background:var(--foam);
           border:1.5px solid var(--grounds); border-radius:var(--radius-container); overflow:hidden; }
  .mk-box > summary { list-style:none; cursor:pointer; display:flex; align-items:center;
           gap:12px; padding:14px 42px 14px 16px; position:relative; }
  .mk-box > summary::-webkit-details-marker { display:none; }
  .mk-box > summary::after { content:"▸"; position:absolute; right:16px; top:50%;
           transform:translateY(-50%); color:var(--caramel); font-size:17px;
           transition:transform .18s; }
  .mk-box[open] > summary::after { transform:translateY(-50%) rotate(90deg); }
  .mk-box > summary:hover { background:var(--milk); }
  .mk-dot { font-size:17px; line-height:1; }
  .mk-main { display:flex; align-items:baseline; gap:10px; flex:1; min-width:0; }
  .mk-main b { font-family:var(--font-head); font-size:16px; font-weight:700;
           color:var(--espresso); }
  .mk-do { font-size:13px; color:var(--mocha); overflow:hidden;
           text-overflow:ellipsis; white-space:nowrap; }
  .mk-stage { flex-shrink:0; border:1px solid var(--grounds); border-radius:var(--radius-full);
             padding:3px 8px; font-family:var(--font-num); font-size:11px;
             font-weight:700; color:var(--caramel-2); background:var(--milk); }
  /* 本日推薦：沿用市場階段卡片的寬度與圓角，讓兩者看起來是同一組東西 */
  .hs-box { max-width:560px; margin:0 auto 16px; display:block;
           background:var(--foam); border:1.5px solid var(--grounds);
           border-radius:var(--radius-container); padding:14px 18px; box-shadow:var(--shadow);
           text-decoration:none; color:var(--espresso);
           transition:border-color .15s, transform .15s; }
  .hs-box:hover { border-color:var(--caramel); transform:translateY(-1px); }
  .hs-head { display:flex; align-items:baseline; gap:8px; }
  .hs-head b { font-family:var(--font-head); font-size:22px; font-weight:800; line-height:1.2; letter-spacing:.02em; color:var(--espresso); }
  .hs-n { font-family:var(--font-num); font-size:32px; color:var(--caramel-2);
           font-weight:800; margin-left:auto; line-height:1; }
  .hs-unit { font-size:16px; font-weight:800; color:var(--espresso); }
  .hs-meta { display:block; margin:8px 0 0; font-family:var(--font-head);
           font-size:16px; font-weight:700; line-height:1.45; color:var(--espresso); }
  .hs-list { display:block; margin-top:10px; font-size:13px; color:var(--mocha);
           line-height:1.7; overflow:hidden; text-overflow:ellipsis;
           display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; }
  .hs-sub { display:block; margin-top:8px; font-size:12px; color:var(--mocha); }
  .hs-zero .hs-head b { color:var(--espresso); }
  .hs-go { display:block; margin-top:10px; font-size:13px; font-weight:800; color:var(--caramel-2); }
  .mk-body { padding:2px 16px 14px; border-top:1px solid var(--grounds);
           font-size:14px; color:#555; line-height:1.9; }
  .mk-body b { color:var(--espresso); }
  .life-head { display:flex; align-items:baseline; justify-content:space-between;
              gap:10px; margin:14px 0 10px; }
  .life-head b { font-family:var(--font-head); color:var(--espresso); font-size:15px; }
  .life-head span { color:var(--mocha); font-size:12px; }
  .life-track { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; }
  .life-step { min-width:0; border:1.5px solid var(--grounds); border-radius:var(--radius-element);
               padding:10px; background:rgba(255,255,255,.46); color:var(--mocha); }
  .life-step.on { border-color:var(--caramel); background:var(--milk);
                  box-shadow:0 0 0 2px rgba(166,103,65,.09); color:var(--espresso); }
  .life-top { display:flex; align-items:center; gap:7px; }
  .life-no { width:22px; height:22px; border-radius:50%; display:inline-flex;
             align-items:center; justify-content:center; flex-shrink:0;
             background:var(--grounds); color:var(--espresso); font:700 11px var(--font-num); }
  .life-step.on .life-no { background:var(--caramel); color:#fff; }
  .life-name { font-family:var(--font-head); font-size:13px; font-weight:700; }
  .life-hint { display:block; margin:6px 0 0 29px; font-size:11.5px; line-height:1.45; }
  .life-now { display:inline-block; margin:7px 0 0 29px; padding:2px 7px;
              border-radius:var(--radius-full); background:var(--caramel); color:#fff;
              font-size:10.5px; font-weight:700; }
  .life-note { margin:11px 0 13px; color:var(--mocha); font-size:12px; line-height:1.7; }
  .life-intro { margin-top:12px; padding-top:12px; border-top:1px solid var(--grounds); }
  .mk-num { font-family:var(--font-num); font-size:12px; color:var(--mocha);
           flex-shrink:0; }
  @media(max-width:520px){
    .mk-main { flex-direction:column; align-items:flex-start; gap:2px; }
    .mk-stage { align-self:flex-start; }
    .mk-num { display:none; }
    .life-track { grid-template-columns:repeat(2,minmax(0,1fr)); }
    .life-step { padding:9px 8px; }
  }
  .qcard { max-width:560px; margin:0 auto 16px; background:var(--foam);
           border:1.5px solid var(--grounds); border-radius:var(--radius-page);
           padding:22px 24px 20px; box-shadow:var(--shadow); position:relative;
           overflow:hidden; }
  .qcard::before { content:"\\201C"; position:absolute; top:-18px; right:14px;
           font-family:var(--font-head); font-size:110px; line-height:1;
           color:var(--grounds); opacity:.55; }
  .qcard .qtag { display:inline-block; font-size:11.5px; color:var(--caramel-2);
           border:1px solid var(--caramel); border-radius:var(--radius-inner); padding:2px 9px;
           margin-bottom:12px; position:relative; }
  .qcard .qtext { font-family:var(--font-head); font-weight:500; font-size:17.5px;
           line-height:2; color:var(--espresso); position:relative; }
  .qcard .qlist { position:relative; margin:0; padding:0; list-style:none; }
  .qcard .qlist li { font-family:var(--font-head); font-weight:500; font-size:16.5px;
           line-height:1.9; color:var(--espresso); padding-left:20px; position:relative;
           margin-bottom:10px; }
  .qcard .qlist li:last-child { margin-bottom:0; }
  .qcard .qlist li::before { content:"—"; position:absolute; left:0; top:0;
           color:var(--caramel); }
  .qcard .qfoot { display:flex; justify-content:space-between; align-items:center;
           margin-top:16px; padding-top:12px; border-top:1px solid var(--grounds);
           font-size:12px; color:var(--mocha); position:relative; }
  .qcard .qnum { font-family:var(--font-num); }
  .qmore-wrap { max-width:560px; margin:2px auto 18px; text-align:center; }
  .qmore { font-family:var(--font-head); font-weight:700; font-size:14.5px;
           color:var(--caramel-2); background:var(--milk);
           border:1.5px solid var(--grounds); border-radius:var(--radius-element);
           padding:10px 22px; cursor:pointer; transition:all .15s; }
  .qmore:hover { background:var(--caramel); color:#fff; border-color:var(--caramel); }
  .qmore:disabled { opacity:.5; cursor:default; background:var(--milk);
           color:var(--mocha); border-color:var(--grounds); }
  .qcard.qnew { animation:qFadeIn .45s ease-out; }
  @keyframes qFadeIn {
    from { opacity:0; transform:translateY(10px); }
    to   { opacity:1; transform:translateY(0); }
  }
  @media (prefers-reduced-motion: reduce){ .qcard.qnew { animation:none; } }
  .qsrc { max-width:560px; margin:4px auto 0; text-align:center; font-size:12.5px;
          color:var(--mocha); line-height:1.9; }
  @media (max-width:520px){
    .qcard { padding:18px 18px 16px; border-radius:var(--radius-container); }
    .qcard .qtext { font-size:16.5px; line-height:1.95; }
  }
  .ind-tabs{display:flex;gap:7px;flex-wrap:wrap;margin:10px 0 14px}
  .ind-tabs button{border:1px solid var(--grounds);background:var(--milk);color:var(--mocha);border-radius:var(--radius-page);padding:7px 13px;cursor:pointer;font-weight:700}
  .ind-tabs button.on{background:var(--espresso);color:var(--milk);border-color:var(--espresso)}
  .ind-rank{display:grid;gap:8px}.ind-row{border:1px solid var(--grounds);border-radius:var(--radius-element);padding:11px 12px;background:rgba(255,255,255,.42)}
  .ind-row summary{display:grid;grid-template-columns:minmax(110px,1fr) repeat(4,minmax(68px,auto));gap:10px;align-items:center;cursor:pointer;list-style:none}
  .ind-row summary::-webkit-details-marker{display:none}.ind-name{font-weight:800;color:var(--espresso)}.ind-num{text-align:right;font-family:var(--font-num)}
  .ind-leaders{margin-top:10px;padding-top:9px;border-top:1px dashed var(--grounds)}.ind-leader{display:grid;grid-template-columns:1fr repeat(3,70px);gap:8px;padding:6px 0;font-size:12.5px}
  .ind-leader a{color:inherit;text-decoration:none}.ind-leader a:hover{color:var(--caramel-2)}
  .ind-quad{display:grid;grid-template-columns:1fr 1fr;gap:8px}.ind-q{min-height:120px;border-radius:var(--radius-element);padding:12px;background:rgba(255,255,255,.48);border:1px solid var(--grounds)}
  .ind-q b{display:block;margin-bottom:7px}.ind-chip{display:inline-block;margin:3px 3px 0 0;padding:4px 8px;border-radius:var(--radius-container);background:var(--milk);color:var(--mocha);font-size:12px}
  @media(max-width:600px){.ind-row summary{grid-template-columns:1fr 1fr}.ind-name{grid-column:1/-1}.ind-leader{grid-template-columns:1fr 64px}.ind-leader span:nth-child(n+3){text-align:right}.ind-quad{grid-template-columns:1fr}}
  .ind-kind-tabs{display:flex;gap:7px;flex-wrap:wrap;margin:0 0 12px}.ind-kind-tabs button{border:1px solid var(--grounds);background:var(--foam);color:var(--espresso);border-radius:var(--radius-full);padding:8px 13px;font-weight:800;cursor:pointer}.ind-kind-tabs button.on{background:var(--espresso);border-color:var(--espresso);color:#fff}.ind-taxonomy-meta{font-size:12px;color:var(--mocha);line-height:1.65;margin:8px 0 10px}.ind-search{position:relative}.ind-search input{width:100%;box-sizing:border-box;border:1.5px solid var(--grounds);border-radius:var(--radius-element);background:#fff;color:var(--espresso);padding:11px 42px 11px 38px;font:14px var(--font-body);outline:none}.ind-search input:focus{border-color:var(--caramel);box-shadow:0 0 0 3px rgba(166,103,65,.1)}.ind-search:before{content:'⌕';position:absolute;left:13px;top:7px;color:var(--mocha);font-size:22px}.ind-search-count{position:absolute;right:12px;top:11px;color:var(--mocha);font:700 11px var(--font-num)}
  .ind-filter-tools{position:sticky;top:8px;z-index:7;margin:8px 0 12px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:rgba(255,250,242,.96);box-shadow:0 5px 18px rgba(70,47,30,.08);backdrop-filter:blur(8px)}.ind-filter-tools>summary{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 12px;cursor:pointer;font-weight:800;list-style:none;color:var(--espresso)}.ind-filter-tools>summary::-webkit-details-marker{display:none}.ind-filter-summary{font-size:13px}.ind-filter-sort{color:var(--mocha);font:700 12px var(--font-num)}.ind-filter-body{padding:0 10px 10px;border-top:1px solid var(--grounds)}.ind-filter-body .ind-tabs{margin-bottom:0}.ind-filter-selects{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:10px}.ind-filter-selects select{padding:7px 9px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--foam);color:var(--espresso)}.ind-q-more{display:block;margin:8px 0 0;padding:5px 8px;border:0;background:transparent;color:var(--caramel-2);font-weight:800;cursor:pointer}.ind-reading-badge{display:inline-flex;align-items:center;margin-top:5px;padding:3px 8px;border-radius:var(--radius-full);font-size:10.5px;font-weight:800}.ind-reading-badge.broad{background:rgba(61,139,103,.14);color:#2f7657}.ind-reading-badge.early{background:rgba(211,154,44,.17);color:#8a6200}.ind-reading-badge.concentrated{background:rgba(180,103,42,.15);color:#9a5524}.ind-reading-badge.weak{background:rgba(125,111,101,.13);color:#6f6259}.ind-concentration{margin-top:7px}.ind-concentration-track{height:7px;border-radius:var(--radius-full);background:var(--grounds);overflow:hidden}.ind-concentration-fill{height:100%;border-radius:inherit;background:var(--caramel)}.ind-concentration-fill.high{background:#b8673d}.ind-concentration small{display:flex;justify-content:space-between;gap:8px;margin-top:4px;color:var(--mocha)}
  @media(max-width:560px){.ind-filter-tools{top:6px}.ind-filter-selects{display:grid;grid-template-columns:1fr}.ind-filter-selects select{width:100%}.ind-filter-body .ind-tabs{display:grid;grid-template-columns:1fr 1fr}.ind-filter-body .ind-tabs button:first-child{grid-column:1/-1}}

  .page { display:none; } .page.show { display:block; }

  /* ---- 晴雨表 ---- */
  .baro-num { font-family:var(--font-num); font-size:26px; font-weight:700; color:var(--caramel-2); }
  .baro-row { display:flex; justify-content:space-between; padding:8px 0; font-size:14px;
              border-bottom:1px dashed var(--grounds); }
  .badge { display:inline-block; padding:3px 10px; border-radius:var(--radius-page); font-size:13px;
           font-weight:700; background:rgba(198,138,62,.16); color:var(--caramel-2);
           font-family:var(--font-num); }
  .badge.off { background:var(--milk); color:var(--mocha); font-weight:400; }
  .bar { height:10px; background:var(--milk); border-radius:var(--radius-inner); overflow:hidden; margin:8px 0 4px;
         border:1px solid var(--grounds); }
  .bar > div { height:100%; background:linear-gradient(90deg,var(--caramel),var(--caramel-2)); border-radius:var(--radius-inner); }
  .concl { margin:12px 0; padding:14px 16px; border-radius:var(--radius-element); font-size:17px;
           font-weight:700; line-height:1.8; }
  .concl.red { background:rgba(203,75,58,.1); color:var(--up); border-left:5px solid var(--up); }
  .concl.blue { background:rgba(198,138,62,.12); color:var(--caramel-2); border-left:5px solid var(--caramel); }
  .concl.gray { background:var(--milk); color:var(--mocha); border-left:5px solid var(--grounds); }
  #langBtn { position:fixed; top:14px; right:14px; z-index:100; height:40px; min-width:46px;
             padding:0 14px; border-radius:var(--radius-page); border:1.5px solid var(--grounds);
             background:var(--foam); color:var(--espresso); cursor:pointer;
             font-family:var(--font-head); font-weight:700; font-size:13px;
             box-shadow:var(--shadow); }
  #langBtn:hover { border-color:var(--caramel); color:var(--caramel-2); }

  /* 右上角按鈕列：市場切換 ＋ 語言。用 flex 排，寬度變動不會互相蓋到 */
  #topBtns { position:fixed; top:14px; right:14px; z-index:100;
             display:flex; gap:8px; align-items:center; }
  #topArticlesLink,#topMenuLink { height:40px; padding:0 16px; border-radius:var(--radius-page);
             display:inline-flex; align-items:center; justify-content:center;
             border:1.5px solid var(--grounds); background:var(--foam);
             color:var(--caramel-2); text-decoration:none; white-space:nowrap;
             font-family:var(--font-head); font-weight:800; font-size:13px;
             box-shadow:var(--shadow); }
  #topArticlesLink:hover,#topMenuLink:hover { border-color:var(--caramel); color:var(--caramel-2); }
  #topBtns #langBtn, #topBtns #mktBtn { position:static; top:auto; right:auto; }
  #themeBtn{height:40px;padding:0 13px;border-radius:var(--radius-page);border:1.5px solid var(--grounds);background:var(--foam);color:var(--caramel-2);cursor:pointer;font-size:13px;font-weight:700;box-shadow:var(--shadow);white-space:nowrap}
  #themePicker{position:fixed;z-index:120;top:64px;right:14px;width:238px;padding:12px;background:var(--foam);border:1.5px solid var(--grounds);border-radius:var(--radius-container);box-shadow:var(--shadow);display:none}#themePicker.show{display:block}
  .theme-picker-title{font-weight:700;font-size:13px;margin:0 0 8px;color:var(--espresso)}.theme-choice{width:100%;display:grid;grid-template-columns:38px 1fr 20px;gap:9px;align-items:center;border:0;border-radius:var(--radius-element);padding:9px;background:transparent;color:var(--espresso);text-align:left;cursor:pointer}.theme-choice:hover,.theme-choice.on{background:var(--milk)}.theme-choice b{display:block;font-size:13px}.theme-choice small{display:block;color:var(--mocha);font-size:10.5px}.theme-check{font-weight:700;color:var(--caramel-2)}.theme-swatches{display:grid;grid-template-columns:repeat(2,15px);gap:3px}.theme-swatches i{height:15px;border-radius:50%;border:1px solid rgba(0,0,0,.12)}
  #mktBtn { height:40px; padding:0 14px; border-radius:var(--radius-page);
            border:1.5px solid var(--grounds); background:var(--foam);
            color:var(--espresso); cursor:pointer; display:inline-flex;
            align-items:center; gap:5px; text-decoration:none; white-space:nowrap;
            font-family:var(--font-head); font-weight:700; font-size:13px;
            box-shadow:var(--shadow); }
  #mktBtn:hover { border-color:var(--caramel); color:var(--caramel-2); }
  /* App 裡只隱藏「跨網域」台股入口；同站 /tw/ 可留在 standalone 內不跳出網址列 */
  html.in-app-cross-origin #mktBtn { display:none; }
  @media(max-width:420px){ #mktBtn, #topBtns #langBtn { padding:0 11px; font-size:12.5px; } }
  /* 本日菜單：與台股站共用同一套兩階層、字體、色彩與間距。 */
  #menuBtn{background:radial-gradient(circle at 30% 30%,#4A3A2A,#24362C);box-shadow:0 10px 24px rgba(36,54,44,.18)}
  #sidebar{top:16px;bottom:16px;left:-350px;width:320px;height:auto;padding:16px;background:var(--foam);border:0;border-radius:var(--radius-page);box-shadow:var(--shadow);z-index:150}
  #sidebar.open{left:16px}
  #overlay{z-index:140;background:rgba(36,54,44,.28);backdrop-filter:blur(2px)}
  .menu-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;margin-bottom:8px;padding:2px 4px 8px}
  #sidebar .sbTitle{position:static;font:800 21px var(--font-brand);color:var(--espresso)}
  .menu-head p{margin:6px 0 0;color:var(--mocha);font:500 12px/1.5 var(--font-body)}
  #menuCloseBtn{width:34px;height:34px;flex:0 0 34px;border:0;border-radius:50%;background:var(--milk);color:var(--espresso);font-size:20px;cursor:pointer}
  /* 2026-11 菜單改為獨立頁（/menu）：拿掉漢堡按鈕與抽屜，桌機與手機都用同一頁。 */
  #menuBtn,#overlay{display:none!important}
  #sidebar{display:none!important}
  #pmenu #sidebar{display:grid!important;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:10px;align-content:start;
    position:static!important;inset:auto!important;width:auto!important;height:auto!important;max-width:1180px;margin:0 auto;
    padding:0 0 12px!important;overflow:visible!important;background:transparent!important;border:0!important;
    border-radius:0!important;box-shadow:none!important;transform:none!important;z-index:auto!important}
  #pmenu .menu-head{grid-column:1/-1;display:block;margin:0 0 4px;padding:18px 20px;background:var(--foam);
    border:1px solid var(--grounds);border-radius:var(--radius-page)}
  #pmenu #sidebar .sbTitle{position:static;font:800 26px var(--font-brand)}
  #pmenu .menu-head p{font-size:13px}
  #pmenu #menuCloseBtn{display:none}
  #pmenu .member-status{max-width:420px}
  #pmenu .nav-section{grid-column:1/-1;padding:14px 4px 0}
  #pmenu .nav-more{display:contents}
  #pmenu .nav-more-body{display:contents!important}
  #pmenu .nav-more-toggle{grid-column:1/-1;pointer-events:none;padding:14px 4px 0;color:var(--mocha);
    font:800 11px var(--font-body);letter-spacing:.14em}
  #pmenu .nav-more-toggle::after{content:none}
  #pmenu .navitem{width:auto;min-height:64px;margin:0;padding:14px 14px;border:1px solid var(--grounds);
    border-radius:var(--radius-container);background:var(--foam);color:var(--espresso)}
  #pmenu .navitem:hover{background:#F4EAD8;border-color:var(--caramel)}
  #pmenu .navitem.active{background:var(--foam);color:var(--espresso)}
  #pmenu .navitem.active small{color:var(--mocha);opacity:1}
  #pmenu .navitem small{white-space:normal}
  #pmenu .navitem.nav-lang{margin:0}
  #pmenu .nav-home-row{min-width:0}
  #pmenu .nav-home-row>.navitem b,#pmenu .nav-home-row>.navitem small{white-space:normal}
  #topMenuLink{display:inline-flex;align-items:center;justify-content:center;text-decoration:none;white-space:nowrap}
  @media(max-width:760px){
    #topMenuLink{display:none!important}
    #pmenu #sidebar{grid-template-columns:1fr;gap:8px}
    #pmenu .menu-head{padding:14px 15px}
    #pmenu #sidebar .sbTitle{font-size:22px}
    #pmenu .navitem{min-height:0;padding:12px 12px}
  }
  .nav-section{padding:14px 8px 5px;color:var(--mocha);font:800 11px var(--font-body);letter-spacing:.14em;text-transform:none}
  .nav-more{margin:4px 0 0;padding:0;border:0;background:transparent}
  .nav-more>summary{list-style:none;cursor:pointer;padding:14px 8px 5px;color:var(--mocha);font:800 11px var(--font-body);letter-spacing:.14em}
  .nav-more>summary::-webkit-details-marker{display:none}
  .nav-more>summary::after{content:" ▾"}.nav-more-toggle{width:100%;appearance:none;border:0;background:transparent;text-align:left;cursor:pointer;padding:14px 8px 5px;color:var(--mocha);font:800 11px var(--font-body);letter-spacing:.14em}.nav-more-toggle::after{content:" ▾"}.nav-more.open>.nav-more-toggle::after{content:" ▴"}.nav-more-body{display:none}.nav-more.open>.nav-more-body{display:block}
  .navitem,.menu-action{display:block;width:100%;padding:10px 8px;border:0;border-left:0;border-radius:var(--radius-element);background:transparent;color:var(--espresso);text-align:left;text-decoration:none;font:inherit}
  .navitem:hover,.menu-action:hover{background:#F4EAD8}
  .navitem.active{background:#24362C;color:#F7F1E6;border-left:0}
  .navitem.active small{color:#F7F1E6;opacity:.78}
  .navitem i{width:28px;margin-right:10px;vertical-align:top;font-size:16px}
  .navitem b{font:800 14px var(--font-body)}
  .navitem small{padding-left:38px;margin-top:2px;color:var(--mocha);font:400 11px/1.4 var(--font-body)}
  /* 「今日市場」保留完整主標與副標；分享按鈕獨立在右側，避免硬切文字。 */
  .nav-home-row{display:grid;grid-template-columns:minmax(0,1fr) 58px;gap:6px;align-items:stretch}
  .nav-home-row>.navitem{width:auto;min-width:0}
  .nav-home-row>.navitem b,.nav-home-row>.navitem small{white-space:nowrap}
  .nav-home-share{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;
    min-width:0;padding:7px 4px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--milk);
    color:var(--espresso);text-align:center;text-decoration:none;font:800 11px/1.15 var(--font-body)}
  .nav-home-share i{width:auto;margin:0;font-style:normal;font-size:18px;line-height:1;color:var(--caramel-2)}
  .nav-home-share:hover{border-color:var(--caramel);background:#F4EAD8}
  /* 首頁底部與側欄共用同一個今日菜單文案視窗。 */
  .daily-menu-share{display:block;margin-top:16px}.home-daily-share-card{display:flex;align-items:center;justify-content:space-between;gap:18px;padding:18px 20px;border:1px solid var(--grounds);border-radius:var(--radius-container);background:var(--foam);box-shadow:var(--shadow)}.home-daily-share-copy b{display:block;color:var(--espresso);font:900 18px/1.35 var(--font-head)}.home-daily-share-copy span{display:block;margin-top:4px;color:var(--mocha);font-size:13px;line-height:1.6}.home-daily-share-button{appearance:none;flex:0 0 auto;min-height:44px;padding:0 18px;border:1px solid var(--caramel);border-radius:var(--radius-element);background:var(--caramel);color:#fff;cursor:pointer;font:800 14px var(--font-body);box-shadow:0 7px 18px rgba(117,76,42,.16)}.home-daily-share-button:hover{background:var(--caramel-2);border-color:var(--caramel-2)}.daily-menu-dialog[hidden]{display:none!important}
  .daily-menu-dialog{position:fixed;z-index:330;inset:0;display:grid;place-items:center;padding:20px;background:rgba(51,36,26,.56)}
  .daily-menu-dialog-card{width:min(100%,670px);max-height:min(760px,calc(100dvh - 40px));display:flex;flex-direction:column;padding:20px;overflow:hidden;border:1px solid var(--grounds);border-radius:var(--radius-page);background:var(--foam);box-shadow:0 28px 68px rgba(51,36,26,.34)}
  .daily-menu-dialog-head{display:flex;align-items:flex-start;justify-content:space-between;gap:16px}.daily-menu-dialog-head h2{margin:0;color:var(--espresso);font:900 22px/1.3 var(--font-head)}.daily-menu-dialog-head p{margin:5px 0 0;color:var(--mocha);font-size:13px;line-height:1.6}
  .daily-menu-close{appearance:none;flex:0 0 38px;width:38px;height:38px;border:1px solid var(--grounds);border-radius:50%;background:transparent;color:var(--mocha);cursor:pointer;font-size:24px;line-height:1}.daily-menu-close:hover{border-color:var(--caramel);color:var(--espresso)}
  .daily-menu-templates{display:flex;gap:8px;margin:18px 0 10px}.daily-menu-template{flex:1;min-height:42px;padding:0 12px;appearance:none;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--milk);color:var(--mocha);cursor:pointer;font:800 14px var(--font-body)}.daily-menu-template[aria-pressed="true"]{border-color:var(--caramel);background:var(--caramel);color:#fff}
  .daily-menu-text{width:100%;min-height:300px;box-sizing:border-box;resize:vertical;padding:14px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:#fffdf9;color:var(--espresso);font:14px/1.65 var(--font-body);white-space:pre-wrap}
  .daily-menu-actions{display:flex;align-items:center;justify-content:flex-end;gap:9px;margin-top:12px}.daily-menu-actions button{min-height:42px;padding:0 15px;appearance:none;border:1px solid var(--grounds);border-radius:var(--radius-element);background:transparent;color:var(--espresso);cursor:pointer;font:800 14px var(--font-body)}.daily-menu-actions button.primary{border-color:var(--caramel);background:var(--caramel);color:#fff}.daily-menu-actions button:hover{border-color:var(--caramel-2)}.daily-menu-status{min-height:20px;margin:10px 2px 0;color:var(--mocha);font-size:12px}
  @media(max-width:760px){
    #sidebar{top:12px;bottom:82px;left:-110%;width:calc(100% - 24px);border-radius:var(--radius-page)}
    #sidebar.open{left:12px}
  }
  @media(max-width:560px){.home-daily-share-card{align-items:stretch;flex-direction:column;padding:16px}.home-daily-share-button{width:100%}.daily-menu-dialog{padding:12px}.daily-menu-dialog-card{max-height:calc(100dvh - 24px);padding:16px;border-radius:var(--radius-page)}.daily-menu-dialog-head h2{font-size:20px}.daily-menu-text{min-height:275px;font-size:13px}.daily-menu-actions{display:grid;grid-template-columns:1fr 1fr}.daily-menu-actions button{width:100%;padding:0 8px}}
  .market-return-kurtosis{cursor:pointer}
  /* 峰度判讀對話框：跟首頁行情卡（market-return-*）同一套色票，避免夜間主題硬編色蓋掉文字 */
  .kurtosis-guide-dialog[hidden]{display:none!important}
  .kurtosis-guide-dialog{position:fixed;z-index:340;inset:0;display:grid;place-items:center;padding:20px;background:rgba(51,36,26,.56)}
  .kurtosis-guide-card{width:min(100%,420px);max-height:min(760px,calc(100dvh - 40px));display:flex;flex-direction:column;gap:12px;padding:18px;overflow:auto;border:1px solid var(--grounds);border-radius:var(--radius-container);background:#FFF;color:var(--espresso);box-shadow:0 28px 68px rgba(51,36,26,.34)}
  .kurtosis-guide-card h2{margin:0;color:var(--espresso);font:900 20px/1.3 var(--font-head)}
  .kurtosis-guide-card>p{margin:0;color:var(--mocha);font:700 12px/1.5 var(--font-head)}
  .kurtosis-guide-list{display:grid;gap:6px;padding:9px;border-radius:var(--radius-element);background:color-mix(in srgb,var(--grounds) 10%,var(--foam))}
  .kurtosis-guide-row{display:grid;grid-template-columns:64px minmax(0,1fr);gap:10px;align-items:start;padding:10px 12px;border-radius:var(--radius-element);background:var(--foam)}
  .kurtosis-guide-range{margin:0;color:var(--caramel-2);font:800 13px/1.35 var(--font-num);white-space:nowrap}
  .kurtosis-guide-copy{min-width:0}
  .kurtosis-guide-copy>strong{display:block;color:var(--espresso);font:800 13px/1.35 var(--font-head)}
  .kurtosis-guide-hint{display:block;margin-top:3px;color:var(--mocha);font:500 12px/1.5 var(--font-body)}
  .kurtosis-guide-actions{display:flex;justify-content:flex-end;margin-top:4px}
  .kurtosis-guide-actions button{appearance:none;min-height:44px;min-width:112px;padding:0 18px;border:1px solid #24362C;border-radius:var(--radius-element);background:#24362C;color:#F7F1E6;cursor:pointer;font:800 14px var(--font-body)}
  .kurtosis-guide-actions button:hover{background:var(--caramel);border-color:var(--caramel);color:#fff}
  @media(max-width:560px){.kurtosis-guide-dialog{padding:12px}.kurtosis-guide-card{padding:16px;border-radius:var(--radius-container)}.kurtosis-guide-actions button{width:100%}}
  .site-footer { max-width:1180px; margin:0 auto; padding:0 18px calc(28px + env(safe-area-inset-bottom)); text-align:center;
                 color:var(--mocha); font-size:12px; line-height:1.8; }
  .site-footer a { color:var(--caramel-2); text-decoration:none; font-weight:700; }
  .site-footer a:hover { text-decoration:underline; }
  .site-version { margin-top:6px; font-size:11px; opacity:.68; letter-spacing:.02em; }
  /* 手機下方快捷列：與台股咖啡館同一套四格導覽。 */
  .app-tabs { display:none; }
  .app-tab { appearance:none; border:0; background:transparent; color:var(--mocha);
             text-decoration:none; min-width:0; min-height:50px; padding:4px 2px; border-radius:var(--radius-element);
             display:flex; flex-direction:column; align-items:center; justify-content:center;
             gap:2px; font-size:11px; font-weight:700; cursor:pointer; font-family:var(--font-body); }
  .app-tab i { font-style:normal; font-size:20px; line-height:1; }
  .app-tab.active { color:var(--caramel-2); background:rgba(198,138,62,.12); }
  .app-tabs { background:rgba(255,250,242,.94); border:0; border-radius:var(--radius-page) var(--radius-page) 0 0;
              box-shadow:0 -8px 30px rgba(60,42,20,.1); }
  html[data-theme="d"] .app-tabs { background:rgba(255,249,245,.96); }
  .stock-lookup-card{max-width:760px;margin:0 auto}
  .stock-lookup-label{display:block;margin-bottom:8px;color:var(--mocha);font-size:12px;font-weight:800}
  .stock-lookup-input{width:100%;min-height:50px;box-sizing:border-box;border:1.5px solid var(--grounds);border-radius:var(--radius-container);background:var(--foam);color:var(--espresso);padding:12px 14px;font:700 16px var(--font-body);outline:none}
  .stock-lookup-input:focus{border-color:var(--caramel-2);box-shadow:0 0 0 3px rgba(198,138,62,.12)}
  .stock-lookup-status{min-height:22px;margin:9px 2px;color:var(--mocha);font-size:12px;line-height:1.6}
  .stock-lookup-results{display:grid;gap:8px}
  .stock-lookup-result{display:grid;grid-template-columns:58px minmax(0,1fr) auto;gap:10px;align-items:center;min-height:58px;padding:10px 12px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--foam);color:inherit;text-decoration:none}
  .stock-lookup-result:active{transform:translateY(1px)}
  .stock-lookup-rank{font:700 12px var(--font-num);color:var(--mocha)}
  .stock-lookup-company{min-width:0}.stock-lookup-company b{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font:800 15px var(--font-head);color:var(--espresso)}.stock-lookup-company small{display:block;margin-top:2px;color:var(--mocha);font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .stock-lookup-code{margin-right:7px;color:var(--caramel-2);font-family:var(--font-num)}
  .stock-lookup-arrow{color:var(--caramel-2);font-size:20px}
  .structure-stock-link{display:inline-block;max-width:100%;color:inherit;text-decoration:none}.structure-stock-link:hover{text-decoration:underline;text-underline-offset:3px}
  @media(max-width:760px){
    .app-tabs { display:grid; position:fixed; z-index:90; left:0; right:0; bottom:0;
                grid-template-columns:repeat(4,1fr); min-height:62px;
                padding:5px 8px calc(5px + env(safe-area-inset-bottom));
                border-top:1px solid var(--grounds); }
    .wrap { padding-bottom:calc(92px + env(safe-area-inset-bottom)); }
    .site-footer { padding-bottom:calc(82px + env(safe-area-inset-bottom)); }
  }
  /* 桌機咖啡館外觀：與台股「2026-09 島嶼式介面」同一套色票、卡片、控制項與首頁字級，
     讓 /tw 與 /us 在桌機上像同一家店。色票已集中到 static/tokens.css（手機與桌機同一組）；以下元件樣式改動時台股那份要一起改。 */
  @media(min-width:761px){
    /* 島嶼色票：static/tokens.css 的 [data-market="us"]（桌機）。 */
    body{background:radial-gradient(1200px 600px at 10% -10%,var(--page-glow) 0%,transparent 55%),radial-gradient(900px 500px at 100% 0%,var(--page-edge) 0%,transparent 50%),var(--milk)}
    .wrap{padding-left:24px;padding-right:24px}
    .card,.pgintro{border:0;border-radius:var(--radius-page);box-shadow:var(--shadow);background:var(--foam)}
    .home-industry{padding:18px;background:linear-gradient(180deg,var(--foam),#F6EAD6)}
    #home .home-industry-list{flex-direction:row;flex-wrap:wrap;gap:8px;font:400 13px/1.55 var(--font-body);color:var(--mocha)}
    #home .home-industry-list>span{width:auto;padding:7px 10px;border-radius:var(--radius-element);background:#FFF}
    #topArticlesLink,#topMenuLink{height:46px;padding:0 17px;border-radius:var(--radius-full);font-size:14px;box-shadow:0 6px 16px -6px rgba(51,36,26,.35)}
    #topArticlesLink:hover,#topMenuLink:hover{background:var(--caramel);color:#fff;border-color:var(--caramel)}
    .market-now-badge{background:#24362C;color:#F7F1E6}
    #home .market-now-title h1{font:900 24px/1.2 var(--font-head);letter-spacing:.02em}
    #home .market-chart-head h2,#home .market-data-card>h2,#home .home-industry-head h2{font:900 20px/1.25 var(--font-head);letter-spacing:.02em;color:var(--espresso)}
    .home-actions .hs-box{padding:18px}
    #home .hs-head>b{font:900 20px/1.2 var(--font-head);color:var(--espresso)}
    #home .hs-meta{display:block;margin:8px 0 0;font:500 13px/1.55 var(--font-body);color:var(--mocha)}
    #home .hs-list{margin-top:8px;font:400 13px/1.65 var(--font-body);color:var(--mocha)}
    #home .hs-go{margin-top:10px;font:800 13px var(--font-body);color:var(--caramel-2)}
    #home .island-shortcut{padding:18px}
    #home .island-shortcut>b{font:900 19px/1.25 var(--font-head);color:var(--espresso)}
    #home .island-shortcut>span{margin:10px 0;font:400 13px/1.7 var(--font-body);color:var(--mocha)}
    .support-cafe-link{display:inline-flex;align-items:center;justify-content:center;min-height:44px;padding:0 16px;border:1px solid #2F4A3A;border-radius:var(--radius-element);font-size:14px}
    .support-cafe-link:hover{border-color:#8A4F2D}
    #psearch>.pgintro{max-width:760px;margin:0 auto 14px;padding:0;background:transparent;box-shadow:none}
    #psearch>.pgintro p{margin:0;color:var(--mocha);font-size:14px;line-height:1.7;text-align:center}
    #pm .alinks li,#pm .alinks li:first-child{border:1.5px solid var(--grounds);border-radius:var(--radius-container);background:var(--milk)}
    #pm .alinks a{height:100%;box-sizing:border-box;border:0;border-radius:var(--radius-container);background:transparent}
    .alinks .atag{padding:2px 10px;border:0;background:var(--caramel);color:#fff;font:700 11px var(--font-body)}
  }
  @media(min-width:1024px){
    /* 拉回篩選與強勢股篩選共用同一個兩欄條件工作區，不要讓條件卡縮在左半邊。 */
    #p1>.pgintro{width:100%;max-width:none;margin-left:0;margin-right:0}
    #p3>.pgintro{width:100%;justify-self:center}
    #p1>.screen-grid .card{min-height:184px}
    #p3>.pullback-screen-grid{grid-column:1/-1;width:100%;max-width:none;margin:0 0 14px;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;align-items:stretch}
    #p3>.pullback-screen-grid>.card{max-width:none;min-width:0;min-height:184px;margin:0}
    #p8>:not(.card),#p10>:not(.card){grid-column:1/-1}
    #p8>.pgintro,#p10>.pgintro{width:100%;justify-self:center}
  }
</style>
</head>
<body>

<!-- 品牌啟動畫面：系統 splash 同色系 → 殼／骨架先出現，內容就緒後淡出 -->
<div id="bootSplash" role="status" aria-live="polite" aria-label="美股咖啡館載入中">
  <div class="boot-inner">
    <img src="/icon.png?v=2" width="72" height="72" alt="" decoding="async" fetchpriority="high">
    <div class="boot-title">美股咖啡館</div>
    <div class="boot-sub">Stock Coffee</div>
    <div class="boot-skel" aria-hidden="true"><i></i><i></i><i></i></div>
  </div>
</div>
<script>
(function(){
  var el = document.getElementById('bootSplash');
  if (!el) return;
  var done = false;
  var shownAt = Date.now();
  var minMs = 480;
  var maxMs = 2200;
  function hide(){
    if (done) return;
    done = true;
    var wait = Math.max(0, minMs - (Date.now() - shownAt));
    setTimeout(function(){
      el.classList.add('is-done');
      setTimeout(function(){ if (el && el.parentNode) el.parentNode.removeChild(el); }, 400);
    }, wait);
  }
  function whenShellReady(fn){
    if (document.readyState !== 'loading') fn();
    else document.addEventListener('DOMContentLoaded', fn, { once: true });
  }
  whenShellReady(function(){
    requestAnimationFrame(function(){ requestAnimationFrame(hide); });
  });
  setTimeout(hide, maxMs);
})();
</script>

<header id="brandBar" class="brand-bar" aria-label="品牌列">
<div id="topBrand"><b data-i18n="brand.name">美股咖啡館</b><small><span class="q-zh">全部功能都在「菜單」</span><span class="q-en" style="display:none">Every tool is on the Menu page</span></small></div>
<div id="desktopStockSearch" role="search">
  <input id="desktopStockSearchInput" type="search" autocomplete="off" inputmode="search" aria-label="搜尋股票代號或公司名稱" placeholder="搜尋 AAPL、Apple…">
  <span id="desktopStockSearchIcon" aria-hidden="true">⌕</span>
  <div id="desktopStockSearchResults" aria-live="polite"></div>
</div>
<div id="topBtns">
  <a id="topMenuLink" href="/menu" aria-label="本日菜單"><span class="q-zh">菜單</span><span class="q-en" style="display:none">Menu</span></a>
  <a id="topArticlesLink" href="/articles" aria-label="投資教學文章">
    <span class="q-zh">投資教學</span><span class="q-en" style="display:none">Articles</span>
  </a>
</div>
</header>
<div id="themePicker" role="dialog" aria-label="咖啡館外觀"><div class="theme-picker-title"><span class="q-zh">選擇咖啡館外觀</span><span class="q-en" style="display:none">Choose café theme</span></div>
<button class="theme-choice" data-theme-choice="auto"><span class="theme-swatches theme-swatches-auto"><i style="background:#EFE7D8"></i><i style="background:#3D5A45"></i><i style="background:#1A130E"></i><i style="background:#E8A468"></i></span><span><b>跟隨系統</b><small>Match system</small></span><span class="theme-check"></span></button>
<button class="theme-choice" data-theme-choice="b"><span class="theme-swatches"><i style="background:#F3EFE2"></i><i style="background:#42664C"></i><i style="background:#A45E2A"></i><i style="background:#FFFDF7"></i></span><span><b>B・京都喫茶</b><small>Kyoto Kissaten</small></span><span class="theme-check"></span></button>
<button class="theme-choice" data-theme-choice="d"><span class="theme-swatches"><i style="background:#F5EAE5"></i><i style="background:#98574C"></i><i style="background:#7B6752"></i><i style="background:#FFF9F5"></i></span><span><b>D・玫瑰摩卡</b><small>Rose Mocha</small></span><span class="theme-check"></span></button>
<button class="theme-choice" data-theme-choice="dark"><span class="theme-swatches"><i style="background:#1A130E"></i><i style="background:#8FC7A2"></i><i style="background:#E8A468"></i><i style="background:#2A1F18"></i></span><span><b>深夜烘焙</b><small>Dark Roast</small></span><span class="theme-check"></span></button></div>
<div id="overlay"></div>

<div class="kurtosis-guide-dialog" id="kurtosisGuideDialog" hidden role="dialog" aria-modal="true" aria-labelledby="kurtosisGuideTitle">
  <div class="kurtosis-guide-card" role="document">
    <h2 id="kurtosisGuideTitle">Excess Kurtosis</h2>
    <p><span class="q-zh">判讀意義</span><span class="q-en" style="display:none">Reading guide</span></p>
    <div class="kurtosis-guide-list">
      <div class="kurtosis-guide-row"><b class="kurtosis-guide-range">&lt; 1</b><div class="kurtosis-guide-copy"><strong><span class="q-zh">正常／不明顯</span><span class="q-en" style="display:none">Normal / mild</span></strong><span class="kurtosis-guide-hint"><span class="q-zh">尾部沒有特別突出</span><span class="q-en" style="display:none">Tails are not especially heavy</span></span></div></div>
      <div class="kurtosis-guide-row"><b class="kurtosis-guide-range">1～3</b><div class="kurtosis-guide-copy"><strong><span class="q-zh">偏高</span><span class="q-en" style="display:none">Elevated</span></strong><span class="kurtosis-guide-hint"><span class="q-zh">開始有厚尾</span><span class="q-en" style="display:none">Fat tails beginning to appear</span></span></div></div>
      <div class="kurtosis-guide-row"><b class="kurtosis-guide-range">3～5</b><div class="kurtosis-guide-copy"><strong><span class="q-zh">高</span><span class="q-en" style="display:none">High</span></strong><span class="kurtosis-guide-hint"><span class="q-zh">厚尾明顯</span><span class="q-en" style="display:none">Fat tails are clear</span></span></div></div>
      <div class="kurtosis-guide-row"><b class="kurtosis-guide-range">5～10</b><div class="kurtosis-guide-copy"><strong><span class="q-zh">很高</span><span class="q-en" style="display:none">Very high</span></strong><span class="kurtosis-guide-hint"><span class="q-zh">極端行情明顯</span><span class="q-en" style="display:none">Extreme moves stand out</span></span></div></div>
      <div class="kurtosis-guide-row"><b class="kurtosis-guide-range">&gt;10</b><div class="kurtosis-guide-copy"><strong><span class="q-zh">極高</span><span class="q-en" style="display:none">Extreme</span></strong><span class="kurtosis-guide-hint"><span class="q-zh">極端行情非常突出</span><span class="q-en" style="display:none">Extreme moves are very pronounced</span></span></div></div>
    </div>
    <div class="kurtosis-guide-actions">
      <button id="kurtosisGuideOk" type="button"><span class="q-zh">確定</span><span class="q-en" style="display:none">OK</span></button>
    </div>
  </div>
</div>
<script>
(function(){
  var dialog=document.getElementById('kurtosisGuideDialog');
  var ok=document.getElementById('kurtosisGuideOk');
  if(!dialog||!ok) return;
  var lastOpener=null;
  function show(opener){
    lastOpener=opener||null;
    dialog.hidden=false;
    ok.focus();
  }
  function hide(){
    dialog.hidden=true;
    if(lastOpener&&typeof lastOpener.focus==='function') lastOpener.focus();
  }
  document.addEventListener('click', function(e){
    var opener=e.target&&e.target.closest?e.target.closest('[data-kurtosis-guide]'):null;
    if(opener){ e.preventDefault(); show(opener); return; }
    if(e.target===dialog) hide();
  });
  document.addEventListener('keydown', function(e){
    if(e.key==='Escape'&&!dialog.hidden){ hide(); return; }
    if((e.key==='Enter'||e.key===' ')&&e.target&&e.target.closest&&e.target.closest('[data-kurtosis-guide]')){
      e.preventDefault(); show(e.target.closest('[data-kurtosis-guide]'));
    }
  });
  ok.addEventListener('click', hide);
})();
</script>

<div id="brewModal">
  <div class="bm-box">
    <div class="brewbox" style="margin:0 auto 10px">
      <span class="steam s1"></span><span class="steam s2"></span><span class="steam s3"></span>
      <span class="cup"></span><span class="handle"></span><span class="saucer"></span>
    </div>
    <div class="bm-title" data-i18n="brew.title">沖泡中，請稍候</div>
    <div class="bm-msg" id="bmMsg" data-i18n="brew.wait">準備中…</div>
    <div class="bar" id="bmBarWrap" style="display:none"><div id="bmBar" style="width:0%"></div></div>
    <div class="bm-pct" id="bmPct" style="display:none">0%</div>
  </div>
</div>

<nav id="sidebar">
  <header class="menu-head"><div><div class="sbTitle"><span class="q-zh">本日菜單</span><span class="q-en" style="display:none">Today's Menu</span></div><p><span class="q-zh">全部功能從這裡進出。首頁只是開胃菜。</span><span class="q-en" style="display:none">All tools live here. The home page is the daily starter.</span></p></div><button id="menuCloseBtn" type="button" aria-label="關閉選單">×</button></header>
  <div class="nav-section"><span class="q-zh">今天</span><span class="q-en" style="display:none">Today</span></div>
  <div class="nav-home-row">
    <a class="navitem active" data-page="home" href="__HOME_HREF__"><i>☀️</i><b data-i18n="nav.home">今日市場</b><small data-i18n="nav.home.sub">今天適合出手嗎</small></a>
    <a class="nav-home-share" id="menuDailyShareBtn" href="__HOME_HREF__?share=1" aria-label="分享今日菜單"><i aria-hidden="true">↗</i><span class="q-zh">分享</span><span class="q-en" style="display:none">Share</span></a>
  </div>
  <button class="navitem menu-action nav-lang" id="menuLangBtn" type="button"><i>EN</i><b>Language</b><small><span class="q-zh">中文 / English</span><span class="q-en" style="display:none">English / 中文</span></small></button>
  <a class="navitem" href="__TW_URL__"><i>🇹🇼</i><b><span class="q-zh">台股咖啡館</span><span class="q-en" style="display:none">Taiwan Stock Café</span></b><small><span class="q-zh">同一套菜單的另一間店</span><span class="q-en" style="display:none">The Taiwan-market sister café</span></small></a>
  <div class="nav-section"><span class="q-zh">選股</span><span class="q-en" style="display:none">Picks</span></div>
  <a class="navitem" data-page="p1" href="/screener"><i>🔥</i><b data-i18n="p1.title">強勢股篩選</b><small data-i18n="nav.screen.sub">市值前300、多頭排列、站上10日線</small></a>
  <a class="navitem" data-page="pind" href="/industries"><i>🧱</i><b data-i18n="nav.industry">產業分析</b><small data-i18n="nav.industry.sub">動能擴散・產業領先股</small></a>
  <a class="navitem" data-page="pstructure" href="/breakout-structure"><i>🏗️</i><b data-i18n="nav.structure">飆股結構</b><small data-i18n="nav.structure.sub">6個月～5年・U型底與杯柄</small></a>
  <a class="navitem" data-page="p3" href="/pullback"><i>⭐</i><b data-i18n="p3.title">拉回篩選</b><small data-i18n="nav.pull.sub">收盤回到均線 ±3%</small></a>
  <a class="navitem" data-page="p9" href="/pro/rs"><i>🏆</i><b data-i18n="nav.proRs">RS 指數</b><small data-i18n="nav.proRs.sub">市場相對強弱排名</small></a>
  <a class="navitem" data-page="pbeat" href="/outperform"><i>🏁</i><b><span class="q-zh">跑贏大盤</span><span class="q-en" style="display:none">Beating the Nasdaq</span></b><small><span class="q-zh">市值前300・5／10／20／60日</span><span class="q-en" style="display:none">Top 300 · 5/10/20/60 days</span></small></a>
  <a class="navitem" data-page="pcanslim" href="/canslim"><i>🌱</i><b data-i18n="nav.canslim">CAN SLIM</b><small data-i18n="nav.canslim.sub">歐尼爾成長股條件</small></a>
  <a class="navitem" href="/active-etfs"><i>📊</i><b><span class="q-zh">主動式 ETF 報酬</span><span class="q-en" style="display:none">Active ETF returns</span></b><small><span class="q-zh">前五名・價格走勢與持股</span><span class="q-en" style="display:none">Top five, price charts and holdings</span></small></a>
  <div class="nav-section"><span class="q-zh">教學</span><span class="q-en" style="display:none">Learn</span></div>
  <a class="navitem" data-page="pm" href="/articles"><i>📚</i><b data-i18n="pm.title">文章區</b><small data-i18n="pm.sub">美股大盤與動量交易教學</small></a>
  <div class="nav-more">
  <button class="nav-more-toggle" type="button" aria-expanded="false"><span class="q-zh">更多</span><span class="q-en" style="display:none">More</span></button>
  <div class="nav-more-body">
  <a class="navitem" data-page="p10" href="/deduction"><i>📐</i><b data-i18n="nav.deduct">均線扣抵法</b><small data-i18n="nav.deduct.sub">50／100／150MA 何時追上</small></a>
  <a class="navitem" data-page="pmac" href="/macro"><i>🏦</i><b data-i18n="pmac.title">利率與購買力</b><small data-i18n="nav.macro.sub">美債 2Y・10Y・CPI</small></a>
  <a class="navitem" data-page="p11" href="/consolidation"><i>🧭</i><b data-i18n="lev.title">正 2 逐月績效</b><small data-i18n="nav.lev.sub">QLD・實際倍數</small></a>
  <a class="navitem" data-page="p8" href="/risk"><i>🛡️</i><b data-i18n="p8.title">風控管理</b><small data-i18n="nav.risk.sub">ATR・波動率・趨勢・Beta</small></a>
  <a class="navitem" data-page="pgrow" href="/growth"><i>🌱</i><b data-i18n="grow.title">長期成長股</b><small data-i18n="nav.grow.sub">十年累計・年化報酬</small></a>
  <a class="navitem" data-page="p7" href="/twr"><i>📈</i><b data-i18n="p7.title">我的績效</b><small data-i18n="nav.twr.sub">TWR 報酬率試算</small></a>
  <button class="navitem menu-action" id="menuThemeBtn" type="button"><i>☕</i><b><span class="q-zh">外觀</span><span class="q-en" style="display:none">Theme</span></b><small><span class="q-zh">切換店面配色</span><span class="q-en" style="display:none">Change the café palette</span></small></button>
  </div>
  </div>
</nav>

<div class="wrap">

<!-- ============ 菜單首頁 ============ -->
<div class="page show" id="home">
  <div class="brandhead">
    <div class="cup">☕</div>
    <h1 class="btitle" data-i18n="brand.name">美股咖啡館</h1>
    <div class="bsub">US Stock Coffee</div>
    <div class="bstatus" id="bstatus">
      <span class="dot"></span><span class="stat" id="bstat">OPEN</span>
      <span class="sep">·</span><span id="bdate">—</span>
    </div>
  </div>
  <p class="bpromise"><span class="q-zh">不是告訴你買哪一檔，而是告訴你今天該怎麼打這場仗。</span><span class="q-en" style="display:none">Not which stock to buy — how to fight today’s battle.</span></p>

  <div class="home-dashboard">
__HOME_MARKET_DASHBOARD__

  <section class="home-action-panel">
  <div class="home-actions">
    __HOME_SCREEN__
  </div>
  </section>

  <p class="market-view-toggle"><button type="button" id="marketViewBtn"><span class="q-zh">展開市場狀態</span><span class="q-en" style="display:none">Show market status</span></button></p>

    <details class="card home-industry" id="homeIndustryFold" open>
      <summary class="home-industry-head">
        <h2><span class="q-zh">產業速報</span><span class="q-en" style="display:none">Sector brief</span></h2>
        <span class="home-industry-toggle"><span class="fold-closed q-zh">展開</span><span class="fold-open q-zh">收合</span><span class="fold-closed q-en" style="display:none">Show</span><span class="fold-open q-en" style="display:none">Hide</span></span>
      </summary>
      <div id="homeIndustryBrief" class="home-industry-list">__HOME_INDUSTRY_BRIEF__</div>
      <a class="home-industry-more" href="/industries"><span class="q-zh">完整分析 →</span><span class="q-en" style="display:none">Full analysis →</span></a>
    </details>

<div id="marketDetails">
__FED_POLICY_PANEL__
</div>
  </div>
  <div class="home-shortcuts">
    <a class="island-shortcut" href="/active-etfs">
      <b><span class="q-zh">主動式 ETF</span><span class="q-en" style="display:none">Active ETFs</span></b>
      <span><span class="q-zh">查看主動式基金報酬排名、價格走勢與最新持股。</span><span class="q-en" style="display:none">Explore active ETF returns, price trends and latest holdings.</span></span>
      <em><span class="q-zh">進主動式 ETF 頁 →</span><span class="q-en" style="display:none">Open active ETFs →</span></em>
    </a>
  </div>

  <section class="support-cafe-card" aria-label="支持這家咖啡館">
    <div>
      <h2><span class="q-zh">支持這家咖啡館</span><span class="q-en" style="display:none">Support this café</span></h2>
      <p><span class="q-zh">所有主要功能免費提供；支持完全自願，不影響任何功能、權限或投資建議。</span><span class="q-en" style="display:none">All core features are free. Support is optional and never changes access, privileges, or investment guidance.</span></p>
    </div>
    <a class="support-cafe-link" href="__BUY_ME_A_COFFEE_URL__" target="_blank" rel="noopener noreferrer"><span class="q-zh">☕ 支持本站</span><span class="q-en" style="display:none">☕ Support the site</span></a>
  </section>

  __HOME_DAILY_MENU_SHARE__

</div>

<!-- ============ 強勢股篩選 ============ -->
<div class="page" id="p1">
  <h2 class="ptitle" data-i18n="p1.title">強勢股篩選</h2>
  <details class="pgintro">
    <summary data-i18n="p1.introT">用均線找出「現在正在漲」的股票</summary>
    <div class="pgintro-b" data-i18n-html="p1.intro">
      <p>均線是一群人的平均成本。股價站上 50 日線，代表最近這一季買進的人平均在賺錢；
      跌破 150 日線，代表過去大半年的買方普遍套牢。所以均線不預測未來，
      它告訴你市場參與者現在的處境——而處境會影響他們的行為。</p>
      <p>這個功能從市值前 150 或 300 大的美股裡，篩出符合你設定的標的：
      可以指定站上或跌破 10、20、50、150 日均線，也可以直接用<b>均線排列</b>篩選——
      嚴格多頭（10&gt;20&gt;50&gt;150）代表越晚買的人成本越高卻還願意買，通常是趨勢正在走的股票。</p>
      <p>篩完如果檔數太多，可用<b>產業</b>與<b>近期漲幅</b>等條件繼續縮小範圍；
      季 EPS 年增、均線排列與創新高收在「更多條件」，條件是 AND 關係。
      <b>產業分布本身就是訊息</b>——如果三十檔裡有十二檔是同一個產業，
      那多半就是當下的主流題材，而族群行情的持續性遠高於單一個股。</p>
      <p><b>三種常用的組合</b>：
      ①「站上 50 日線 ＋ 嚴格多頭」找的是趨勢已經確立、還在走的股票；
      ②「站上 10 日線 ＋ 近三日完全符合」找的是短線剛轉強、連續站穩的股票；
      ③「跌破 150 日線 ＋ 嚴格空頭」則是反過來找轉弱的標的，
      可以拿來檢查手上的持股該不該減碼。</p>
      <p>每一列還會顯示<b>創新高等級</b>（3 個月到 5 年）與<b>季報營收／EPS 年增率</b>。
      前者告訴你這檔股票在自己的歷史裡站在什麼位置，後者是基本面有沒有跟上的粗略檢查——
      ⚠️ 美股只公布季報，所以那個數字可能已經是兩三個月前的事。</p>
      <p><b>什麼時候不要用這頁</b>：大盤處在逆風階段時，這裡照樣會篩出幾十檔
      「相對強勢」的股票，但那不代表可以進場。先看首頁的市場階段再決定要不要出手。</p>
      <p><b>適合誰</b>：持有數個月的動量交易者。這裡是收盤資料，做不了當沖。
      想找的是「回檔後的進場點」而不是「現在誰最強」的話，請改用<b>拉回找買點</b>。</p>
    </div>
  </details>

  <div class="screen-grid">
  <div class="card"><h2><span class="stepno">01</span><span data-i18n="step.universe">股票範圍</span></h2>
    <label class="opt"><input type="radio" name="universe" value="150" checked><span data-i18n="opt.u150">市值前150大</span></label>
    <label class="opt"><input type="radio" name="universe" value="300"><span data-i18n="opt.u300">市值前300大</span></label>
  </div>

  <div class="card"><h2><span class="stepno">02</span><span data-i18n="step.days">篩選日數</span></h2>
    <label class="opt"><input type="radio" name="days" value="1" checked><span data-i18n="opt.d1">近一日</span></label>
    <label class="opt"><input type="radio" name="days" value="3"><span data-i18n="opt.d3">近三日</span></label>
  </div>

  <div class="card"><h2><span class="stepno">03</span><span data-i18n="step.ma">均線條件</span></h2>
    <label class="opt"><input type="radio" name="ma" value="10"><span data-i18n="opt.ma10">10 日線 (10MA)</span></label>
    <label class="opt"><input type="radio" name="ma" value="20"><span data-i18n="opt.ma20">20 日線 (20MA)</span></label>
    <label class="opt"><input type="radio" name="ma" value="50" checked><span data-i18n="opt.ma50">50 日線 (50MA)</span></label>
    <label class="opt"><input type="radio" name="ma" value="150"><span data-i18n="opt.ma150">150 日線 (150MA)</span></label>
  </div>

  <div class="card"><h2><span class="stepno">04</span><span data-i18n="step.dir">方向</span></h2>
    <label class="opt"><input type="radio" name="direction" value="above" checked><span data-i18n="opt.above">站上</span></label>
    <label class="opt"><input type="radio" name="direction" value="below"><span data-i18n="opt.below">跌破</span></label>
  </div>
  </div>

  <div class="card" id="modeCard" style="display:none"><h2 data-i18n="step.mode">符合方式（近三日）</h2>
    <label class="opt"><input type="radio" name="mode" value="any" checked><span data-i18n="opt.any">部分符合（三日內任一日符合）</span></label>
    <label class="opt"><input type="radio" name="mode" value="all"><span data-i18n="opt.all">完全符合（三日每日都符合）</span></label>
  </div>

  <div class="card"><h2><span class="stepno">05</span><span data-i18n="step.align">均線排列</span></h2>
    <label class="opt"><input type="radio" name="align" value="strict_bull" checked><span data-i18n="opt.sbull1">嚴格多頭（10&gt;20&gt;50&gt;150）（用於強勢股）</span></label>
    <label class="opt"><input type="radio" name="align" value="strict_bear"><span data-i18n="opt.sbear1">嚴格空頭（10&lt;20&lt;50&lt;150）（用於長空）</span></label>
    <label class="opt"><input type="radio" name="align" value="loose_bull"><span data-i18n="opt.lbull">寬鬆多頭（10&gt;20&gt;50）</span></label>
    <label class="opt"><input type="radio" name="align" value="loose_bear"><span data-i18n="opt.lbear">寬鬆空頭（10&lt;20&lt;50）</span></label>
    <label class="opt"><input type="radio" name="align" value="squeeze"><span data-i18n="opt.squeeze">均線糾結（四線收斂於 5% 內）</span></label>
    <label class="opt"><input type="radio" name="align" value="none"><span data-i18n="opt.none">不限</span></label>
  </div>

  <details class="pgintro screen-advanced"><summary><span class="stepno">06</span><span data-i18n="screen.advanced">基本面與進階資料</span></summary><div class="pgintro-b">
    <label class="opt"><input type="checkbox" id="epsHalves1"><span data-i18n="screen.eps">追加近兩年 H1／H2 EPS</span></label>
    <label class="opt"><input type="checkbox" id="valuation1"><span data-i18n="screen.valuation">顯示本益比與殖利率</span></label>
    <label class="opt"><input type="checkbox" id="showEpsYoy1"><span data-i18n="screen.epsYoy">顯示季EPS年增</span></label>
    <label class="opt"><input type="checkbox" id="showRevYoy1"><span data-i18n="screen.revYoy">顯示季營收年增</span></label>
    <label class="opt"><input type="checkbox" id="structureHistory1"><span data-i18n="screen.structure">飆股前期結構回溯（1～5 年）</span></label>
    <div style="font-size:12px;color:var(--mocha);margin-top:7px;line-height:1.7" data-i18n="screen.epsNote">H1 是上半年兩季 EPS 合計，H2 是下半年兩季 EPS 合計；勾選後在公司名稱下方展開，不增加表格欄數。</div>
    <div style="font-size:12px;color:var(--mocha);margin-top:4px;line-height:1.7" data-i18n="screen.valuationNote">本益比與殖利率預設不顯示；勾選後才載入並增加兩欄。</div>
    <div style="font-size:12px;color:var(--mocha);margin-top:4px;line-height:1.7" data-i18n="screen.yoyNote">季EPS年增與季營收年增預設不顯示；勾選後才在結果中增加欄位。</div>
    <div style="font-size:12px;color:var(--mocha);margin-top:4px;line-height:1.7" data-i18n="screen.structureNote">回溯前高、最大回落、整理月數與突破時點，並顯示可拖曳平移的長期收盤價圖。美股使用既有五年收盤快取。</div>
  </div></details>

  <div class="screen-tools" id="screenTools1"></div>
  <button class="gobtn" id="go1" data-i18n="btn.screen">開始篩選</button>
  <div class="status" id="status1"></div>
  <div id="result1"></div>
</div>

<!-- ============ 拉回找買點 ============ -->
<div class="page" id="p3">
  <h2 class="ptitle" data-i18n="p3.title">拉回找買點</h2>
  <details class="pgintro">
    <summary data-i18n="p3.introT">等強勢股回頭，而不是追在最高點</summary>
    <div class="pgintro-b" data-i18n-html="p3.intro">
      <p>強勢股不會天天漲。上漲一段之後會有整理，而整理常常停在某條均線附近
      ——因為那是一群人的平均成本，形成心理上的支撐。</p>
      <p>這個功能找出<b>最近一日收盤價回到你指定均線 ±3% 範圍內</b>的股票。
      用意不是預測底部，是給你一個相對可控的進場位置：你不是追在最高點，
      萬一看錯，停損點也很明確（跌破那條均線）。</p>
      <p>均線怎麼選看你的操作週期——短線看 20 日線，波段看 50 或 150 日線。
      搭配<b>均線排列</b>條件，可以只找「趨勢還在、只是短暫休息」的股票。</p>
      <p>結果依<b>乖離的絕對值</b>排序（乖離＝收盤價距離均線幾 %），
      最上面的就是貼得最近的。正乖離代表還在均線上方、負乖離代表已經跌破一點點——
      同樣是 ±3% 以內，這兩種的意義並不一樣。</p>
      <p><b>⚠️ 這頁用的是收盤價，不是盤中現價。</b>
      理由是定義必須穩定：用現價算，同一檔股票在早上十點與下午三點會給出不同答案，
      清單會整天跳動。盤中現價只出現在結果表格裡當參考，不參與篩選。</p>
      <p><b>怎麼分辨「健康的回檔」與「趨勢正在轉弱」</b>：
      回檔到均線時，均線排列若仍是多頭、而且成交沒有異常放大，多半只是休息；
      如果同一段期間裡短均線已經跌破長均線（排列變成空頭或糾結），
      那就不是回檔，是趨勢在換方向。這也是為什麼建議搭配排列條件一起篩。</p>
      <p><b>這頁不會告訴你的事</b>：它只回答「現在誰站在均線附近」，
      不回答「這檔股票值不值得買」。要先有標的，才輪到談進場點——
      標的請用<b>強勢股篩選</b>先篩出來。</p>
    </div>
  </details>

  <div class="screen-grid pullback-screen-grid">
  <div class="card"><h2><span class="stepno">01</span><span data-i18n="step.universe">股票範圍</span></h2>
    <label class="opt"><input type="radio" name="universe3" value="150" checked><span data-i18n="opt.u150">市值前150大</span></label>
    <label class="opt"><input type="radio" name="universe3" value="300"><span data-i18n="opt.u300">市值前300大</span></label>
  </div>

  <div class="card"><h2><span class="stepno">02</span><span data-i18n="step.ma3">回測均線（收盤回到該線 ±3%）</span></h2>
    <label class="opt"><input type="radio" name="ma3" value="10"><span data-i18n="opt.ma10">10 日線 (10MA)</span></label>
    <label class="opt"><input type="radio" name="ma3" value="20"><span data-i18n="opt.ma20">20 日線 (20MA)</span></label>
    <label class="opt"><input type="radio" name="ma3" value="50" checked><span data-i18n="opt.ma50">50 日線 (50MA)</span></label>
    <label class="opt"><input type="radio" name="ma3" value="150"><span data-i18n="opt.ma150">150 日線 (150MA)</span></label>
  </div>

  <div class="card"><h2><span class="stepno">03</span><span data-i18n="step.align">均線排列</span></h2>
    <label class="opt"><input type="radio" name="align3" value="strict_bull" checked><span data-i18n="opt.sbull">嚴格多頭（10&gt;20&gt;50&gt;150）</span></label>
    <label class="opt"><input type="radio" name="align3" value="strict_bear"><span data-i18n="opt.sbear">嚴格空頭（10&lt;20&lt;50&lt;150）</span></label>
    <label class="opt"><input type="radio" name="align3" value="squeeze"><span data-i18n="opt.squeeze">均線糾結（四線收斂於 5% 內）</span></label>
    <label class="opt"><input type="radio" name="align3" value="none"><span data-i18n="opt.none">不限</span></label>
  </div>

  <div class="card"><h2><span class="stepno">04</span><span data-i18n="screen.advanced">基本面與進階資料</span></h2>
    <label class="opt"><input type="checkbox" id="epsHalves3"><span data-i18n="screen.eps">追加近兩年 H1／H2 EPS</span></label>
    <label class="opt"><input type="checkbox" id="valuation3"><span data-i18n="screen.valuation">顯示本益比與殖利率</span></label>
    <label class="opt"><input type="checkbox" id="showEpsYoy3"><span data-i18n="screen.epsYoy">顯示季EPS年增</span></label>
    <label class="opt"><input type="checkbox" id="showRevYoy3"><span data-i18n="screen.revYoy">顯示季營收年增</span></label>
    <label class="opt"><input type="checkbox" id="structureHistory3"><span data-i18n="screen.structure">飆股前期結構回溯（1～5 年）</span></label>
    <div style="font-size:12px;color:var(--mocha);margin-top:7px;line-height:1.7" data-i18n="screen.epsNote">H1 是上半年兩季 EPS 合計，H2 是下半年兩季 EPS 合計；勾選後在公司名稱下方展開，不增加表格欄數。</div>
    <div style="font-size:12px;color:var(--mocha);margin-top:4px;line-height:1.7" data-i18n="screen.valuationNote">本益比與殖利率預設不顯示；勾選後才載入並增加兩欄。</div>
    <div style="font-size:12px;color:var(--mocha);margin-top:4px;line-height:1.7" data-i18n="screen.yoyNote">季EPS年增與季營收年增預設不顯示；勾選後才在結果中增加欄位。</div>
    <div style="font-size:12px;color:var(--mocha);margin-top:4px;line-height:1.7" data-i18n="screen.structureNote">回溯前高、最大回落、整理月數與突破時點，並顯示可拖曳平移的長期收盤價圖。美股使用既有五年收盤快取。</div>
  </div>

  </div>
  <div class="screen-tools" id="screenTools3"></div>
  <button class="gobtn" id="go3" data-i18n="btn.screen">開始篩選</button>
  <div class="status" id="status3"></div>
  <div id="result3"></div>
</div>

<!-- ============ 飆股結構回測 ============ -->
<!-- ⚠ 高敏感區：必須與台股 #pstructure chrome 對齊（四欄、產業分類、價格口徑、ui-state、X-App-Token）。勿隨意改動。 -->
<div class="page" id="pstructure">
  <h2 class="ptitle" data-i18n="structureScreen.title">飆股結構回測</h2>
  <details class="pgintro" open>
    <summary data-i18n="structureScreen.introT">回看前高、深度整理與重新轉強的完整路徑</summary>
    <div class="pgintro-b" data-i18n-html="structureScreen.intro"><p>從目前市值前 300 大美股中，回看所選的最近 6 個月、1 年、2 年或 5 年。依序尋找重要前高、高點後至少 20% 回落、至少 3 個月整理，以及重新接近或突破前高。</p><p>回到前高 80%～90% 先列為橘色「結構發展中」，90%～98% 為黃色「結構接近完成」；到達前高 98% 且近 1～3 個月動能超過 30%，才轉為綠色「結構符合」。首次確認後仍會繼續追蹤；若再創波段高點、回落至少 20%，並隔至少 20 個交易日重新確認，就記為下一輪。</p><p>同時顯示右側低點、波動收縮及 20／60 日均線方向，日期可用逐日無未來資料回放驗證。</p></div>
  </details>
  <div class="screen-summary" style="display:block" data-i18n="price.basisNote">價格口徑：本頁前高、回落、整理與 20／60 日均線使用同一條已還原拆股、未還原配息的收盤價。</div>
  <div class="structure-screen-controls">
    <label><span data-i18n="structureScreen.period">回測期間</span><select id="structurePeriod" class="screen-select"><option value="6m" data-i18n="structureScreen.6m">6 個月</option><option value="1y" data-i18n="structureScreen.1y">1 年</option><option value="2y" data-i18n="structureScreen.2y">2 年</option><option value="5y" data-i18n="structureScreen.5y" selected>5 年</option></select></label>
    <label><span data-i18n="structureScreen.status">完成程度</span><select id="structureStatus" class="screen-select"><option value="developing" data-i18n="structureScreen.developing">結構發展中</option><option value="near" data-i18n="structureScreen.near">結構接近完成</option><option value="matched" data-i18n="structureScreen.matched">結構符合</option><option value="all_stages" data-i18n="structureScreen.allStages" selected>全部結構候選</option><option value="qualified" data-i18n="structureScreen.qualified">符合或接近完成</option></select></label>
    <label><span data-i18n="structureScreen.pattern">型態</span><select id="structurePattern" class="screen-select"><option value="u" data-i18n="structureScreen.u">U 型底</option><option value="cup" data-i18n="structureScreen.cup">杯柄</option><option value="u_or_cup" data-i18n="structureScreen.uOrCup" selected>U 型底或杯柄</option></select></label>
    <label><span data-i18n="structureScreen.sector">產業分類</span><select id="structureSector" class="screen-select"><option value="all" data-i18n="structureScreen.allSectors" selected>全部產業</option></select></label>
  </div>
  <button class="gobtn" id="structureRun" data-i18n="structureScreen.run">開始回測篩選</button>
  <div class="status" id="structureScreenStatus"></div>
  <div id="structureScreenResult" class="structure-screen-list"></div>
</div>

<!-- ============ 強勢股整理觀察 ============ -->
<div class="page" id="p11">
  <h2 class="ptitle" data-i18n="lev.title">正2 逐月績效</h2>
  <details class="pgintro" open>
    <summary data-i18n="lev.introT">槓桿的實際倍數，不會等於 2</summary>
    <div class="pgintro-b" data-i18n-html="lev.intro"><p>這裡列出 <b>QLD（ProShares Ultra QQQ，2 倍納斯達克100）</b>最近兩年的逐月報酬，對照納斯達克綜合指數，並算出每個月的<b>實際倍數</b>。</p><p><b>累積報酬的倍數不會剛好是 2。</b>槓桿 ETF 每日再平衡，趨勢順的時候大於 2、來回震盪的時候小於 2——這叫路徑依賴。連續兩個月 +10%／−10%，大盤累積 −1%，兩倍卻是 −4%。</p><p>⚠️ QLD 追蹤的是<b>納斯達克100</b>（非金融前 100 大）的單日正向兩倍，<b>不是綜合指數</b>（三千多檔）。所以「實際倍數」那一欄本來就不會乾淨；大盤月報酬接近 0 時分母太小，數字沒有意義，以「—」略過。</p></div>
  </details>
  <button class="gobtn" id="goLev" data-i18n="lev.run">查看逐月績效</button>
  <div class="status" id="statusLev"></div>
  <div id="resultLev"></div>
  <div id="privateSox2xEntry" style="display:none;margin-top:14px">
    <a href="/private/semiconductor-2x" style="display:block;padding:14px 16px;border:1px solid var(--grounds);border-radius:var(--radius-container);background:var(--foam);color:var(--caramel-2);font-weight:850;text-decoration:none">
      🔒 私人研究：SOX 100MA × 半導體正二策略 →
    </a>
  </div>
  <script type="module">
  import { initializeApp as initPrivateApp, getApps as getPrivateApps } from "https://www.gstatic.com/firebasejs/12.19.0/firebase-app.js";
  import { getAuth as getPrivateAuth, onAuthStateChanged as onPrivateAuthStateChanged } from "https://www.gstatic.com/firebasejs/12.19.0/firebase-auth.js";
  (async()=>{
    const entry=document.getElementById('privateSox2xEntry');
    if(!entry)return;
    try{
      const cfg=await (await fetch('/api/account/config',{cache:'no-store'})).json();
      if(!cfg?.enabled||!cfg.firebase)return;
      const fb=getPrivateApps().length?getPrivateApps()[0]:initPrivateApp(cfg.firebase);
      onPrivateAuthStateChanged(getPrivateAuth(fb),async user=>{
        entry.style.display='none';
        if(!user)return;
        const token=await user.getIdToken();
        const access=await fetch('/api/account/private-research-access',{headers:{Authorization:'Bearer '+token},cache:'no-store'});
        const body=await access.json().catch(()=>({}));
        if(access.ok&&body.allowed===true)entry.style.display='block';
      });
    }catch(_e){entry.style.display='none'}
  })();
  </script>
</div>

<!-- ============ 長期成長股列表 ============ -->
<div class="page" id="pgrow">
  <h2 class="ptitle" data-i18n="grow.title">長期成長股列表</h2>
  <details class="pgintro" open>
    <summary data-i18n="grow.introT">十年下來，誰真的漲上去了</summary>
    <div class="pgintro-b" data-i18n-html="grow.intro"><p>這裡列出<b>市值前 300 大</b>美股<b>固定回溯十年</b>的累計漲幅與年化報酬率，可以依兩者任一排序。所有個股用<b>同一個起跑點</b>，累計漲幅才能互相比較——若改用各自的上市日，期間長短不同，排名就沒有意義。</p><p><b>⚠️ 這份清單回答的是「現在的大公司過去十年漲了多少」，不是「十年前該買什麼」。</b>股票池是<b>今天</b>的前 300 大：十年前還很小、後來長大的公司被預先放進來，十年前很大、後來衰退掉出榜外的則完全看不到。這叫存活者偏誤加前視偏誤，會讓整份清單看起來比實際好很多。</p><p><b>⚠️ 未還原配息。</b>報價已還原拆股，但沒有還原股息，所以<b>高股息個股的報酬被系統性低估</b>——年配 6~7% 的十年下來可能少算五成以上。排名前段集中在科技股，有一部分是這個原因造成的。<b>台股站的同名頁面是含息的，兩邊的數字不能並排比較。</b></p><p><b>年數欄位要跟年化一起看。</b>標 ⚠️ 的多數是真的公開交易不滿十年（IPO 或分拆新上市）。少數是 Nasdaq 歷史在改掛代號後被截斷，這類已用 Yahoo 同一代號的連續收盤價補回十年——重疊日與 Nasdaq 一致，同樣不含息。不能把母公司或分拆前另一檔股票硬接進來。</p></div>
  </details>
  <div class="status" id="statusGrow"></div>
  <div id="resultGrow"></div>
</div>

<!-- ============ 跑贏大盤 ============ -->
<div class="page" id="pbeat">
  <h2 class="ptitle"><span class="q-zh">跑贏大盤美股</span><span class="q-en" style="display:none">US Stocks Beating the Nasdaq</span></h2>
  <details class="pgintro" open>
    <summary><span class="q-zh">同一段交易日，誰比那斯達克漲得多</span><span class="q-en" style="display:none">Same trading days — who did better than the Nasdaq</span></summary>
    <div class="pgintro-b"><div class="q-zh"><p>這裡把<b>市值前 300 大</b>美股近 <b>5、10、20、60 個交易日</b>的報酬，與<b>納斯達克綜合指數同一段交易日</b>的報酬相比，列出跑贏大盤的個股，並依<b>超額報酬</b>（個股報酬 − 指數報酬）排序。</p><p><b>短期與中期要一起看。</b>只在 5 日跑贏多半是短線反彈；勾選「5／10／20／60 日全部跑贏」可以只留下中期也同時強於大盤的股票。</p><p><b>口徑：</b>個股收盤已還原拆股、未還原配息，納斯達克綜合指數也是價格指數，兩邊都不含息。最後收盤日不是最新交易日的股票不列入比較。這是已實現報酬的整理，不是買進訊號。</p></div><div class="q-en" style="display:none"><p>This page compares the <b>5-, 10-, 20- and 60-trading-day</b> returns of the <b>300 largest US stocks</b> with the <b>Nasdaq Composite over the same trading days</b>, listing the names that beat the market sorted by <b>excess return</b> (stock return − index return).</p><p><b>Read short and medium periods together.</b> Beating the index over 5 days alone is often a bounce; tick “Beat in all of 5/10/20/60 days” to keep only stocks that are also stronger over the medium term.</p><p><b>Basis:</b> stock closes are split-adjusted but not dividend-adjusted, and the Nasdaq Composite is a price index, so neither includes dividends. Stocks without the latest close are excluded. Realised returns only — not a buy signal.</p></div></div>
  </details>
  <div class="status" id="statusBeat"></div>
  <div id="resultBeat"></div>
</div>

<div class="page" id="pmac">
  <h2 class="ptitle" data-i18n="pmac.title">利率與購買力</h2>
  <details class="pgintro" open>
    <summary data-i18n="pmac.introT">投資報酬要先跨過利率與通膨</summary>
    <div class="pgintro-b" data-i18n-html="pmac.intro">
      <p>投資賺 10%，不代表購買力增加 10%。美國公債殖利率代表美元資金在低信用風險下可取得的報酬門檻；投資報酬減去相近期間的公債利率，才是承擔市場風險換來的粗略超額報酬。</p>
      <p><b>本年度累積 CPI</b>比較最新 CPI 與去年 12 月，回答今年以來物價漲了多少；<b>近五年</b>與<b>近十年累積 CPI</b>比較最新月份與五年／十年前同月。<b>兩個期間都要看</b>：五年窗口把 2021～2023 那波通膨算滿，十年窗口把它稀釋掉，兩者年化可以差快一個百分點——<b>用哪一個當基準會得到不同的實質報酬結論</b>，請挑跟你持有期間相近的那一個。</p>
      <p>實質報酬應用「(1＋名目報酬) ÷ (1＋同期通膨率) − 1」計算。公債利率是機會成本，CPI 才是購買力調整，兩者不能混為一談。</p>
    </div>
  </details>
  <div class="card" style="padding:14px 16px">
    <div style="font-size:13px;color:#555;line-height:1.8" data-i18n="pmac.disc">殖利率為年率；CPI 為期間累積漲幅，並非年化數字。資料是最近可用值、非即時報價，不構成投資建議。</div>
  </div>
  <div id="macroBox"></div>
  <div class="card">
    <h2>為什麼要關注公債利率？</h2>
    <div class="artbody" style="border-top:0;padding-top:0;margin-top:0">
      <p>公債殖利率是資金的機會成本，也是股票、房貸、公司融資與信用市場估值的共同底座。殖利率上升，未來現金流折回今天的價值通常下降；殖利率下降，金融條件通常較寬鬆，但也可能反映市場對景氣轉弱的擔心。</p>
      <h3>2Y：市場看 Fed 接下來要怎麼做</h3><p>2 年期對未來幾次升降息與通膨預期特別敏感。快速上升常代表市場把利率「更高、更久」重新計價；快速下降則常代表降息預期升溫或經濟風險增加。</p>
      <h3>10Y：全球金融市場的重要定價基準</h3><p>10 年期是全球重要的長期折現率。股票估值、公司融資、房貸與信用市場都會受到它影響，因此突破或跌破長期區間往往不只是債市事件。</p>
      <h3>30Y：美國長期信用、財政與無風險資產回報</h3><p>30 年期反映長期通膨、財政赤字、債券供給與期限風險。30Y 突然上升，可能表示市場要求更高的長期補償；快速下降，則可能反映避險需求或長期成長預期轉弱。應和 2Y、10Y 及整條殖利率曲線一起判讀。</p>
    </div>
  </div>
  <div class="card">
    <h2 data-i18n="pmac.src">資料來源與算法</h2>
    <div style="font-size:13px;color:#555;line-height:1.85" data-i18n-html="pmac.source">
      美國 2 年期、10 年期與 30 年期使用美國財政部 Daily Treasury Par Yield Curve Rates；三年圖關鍵區間以期間內第 20／80 百分位估算。CPI 使用美國勞工統計局經季節調整的全城市消費者物價指數 CUSR0000SA0。<br><br>
      本年度累積 CPI＝最新指數 ÷ 去年 12 月指數 − 1；近五年／近十年累積 CPI＝最新指數 ÷ 五年／十年前同月指數 − 1。皆為期間累積漲幅，不是年化值。<br><br>
      Source: U.S. Department of the Treasury and U.S. Bureau of Labor Statistics
      （<a href="https://home.treasury.gov/resource-center/data-chart-center/interest-rates" target="_blank" rel="noopener" style="color:var(--primary)">U.S. Treasury</a>；
      <a href="https://www.bls.gov/cpi/" target="_blank" rel="noopener" style="color:var(--primary)">BLS CPI</a>）。
    </div>
  </div>
</div>

<!-- ============ 產業分析 ============ -->
<div class="page" id="pind">
  <h2 class="ptitle" data-i18n="industry.title">產業分析</h2>
  <details class="pgintro" open>
    <summary data-i18n="industry.introT">資金集中在哪些產業，漲勢有沒有擴散？</summary>
    <div class="pgintro-b" data-i18n-html="industry.intro"><p>這一頁把 Nasdaq Sector 拆成更精確的<b>細產業</b>與可一股多標籤的<b>概念題材</b>，並保留官方 Sector 供對照。每組使用 20／60 日報酬中位數、上漲家數、站上 50 日線比例及前三檔正報酬集中度。</p><p>展開群組可查看每檔股票的分類理由；概念題材也會列出常一起出現的題材與重疊比例。新分類只用在本頁，其他篩選頁維持原本 Sector。所有結論只回顧過去。</p></div>
  </details>
  <div class="card"><div class="ind-kind-tabs" id="indKindTabs"><button class="on" data-kind="subindustry">細產業</button><button data-kind="theme">概念題材</button><button data-kind="official">Nasdaq Sector</button></div><label class="ind-search"><input id="indSearch" type="search" autocomplete="off" placeholder="搜尋產業、題材、公司或代號" aria-label="搜尋產業、題材、公司或代號"><span class="ind-search-count" id="indSearchCount"></span></label><div class="ind-taxonomy-meta" id="indTaxonomyMeta"></div><h2 data-i18n="industry.quad">產業四象限</h2><div id="indQuad" class="ind-quad"><div class="status" data-i18n="industry.loading">載入中…</div></div></div>
  <div class="card"><h2 data-i18n="industry.rank">產業強弱排名</h2>
    <details class="ind-filter-tools" id="indFilterTools" open><summary><span class="ind-filter-summary" id="indFilterSummary">篩選 0 項</span><span class="ind-filter-sort" id="indFilterSort">20 日動能 ↓</span></summary><div class="ind-filter-body"><div class="ind-filter-selects"><label><span id="indStructureLabel">結構</span> <select id="indStructureFilter"><option value="">不限</option></select></label><label><span id="indRelevanceLabel">關聯程度</span> <select id="indRelevanceFilter"><option value="">全部</option></select></label></div><div class="ind-tabs" id="indTabs">
      <button class="on" data-sort="median20" data-i18n="industry.m20">20日動能</button>
      <button data-sort="median60" data-i18n="industry.m60">60日趨勢</button>
      <button data-sort="win20_pct" data-i18n="industry.win">上漲比例</button>
      <button data-sort="above50_pct" data-i18n="industry.above">站上50日線</button>
      <button data-sort="newhigh_pct" data-i18n="industry.high">創新高</button>
    </div></div></details>
    <div class="status" id="indStatus"></div>
    <div id="indRank" class="ind-rank"></div>
  </div>
</div>

<!-- ============ 我的績效（TWR）============ -->
<div class="page" id="p7">
  <h2 class="ptitle" data-i18n="p7.title">我的績效</h2>

  <details class="pgintro">
    <summary data-i18n="p7.introT">你的報酬率，很可能算錯了</summary>
    <div class="pgintro-b" data-i18n-html="p7.intro">
      <p>多數人算報酬率的方式是「現在總資產 ÷ 投入本金 − 1」。
      只要中途沒有存錢或提錢，這樣算沒問題；<b>但只要有一次不定期的匯入，這個數字就會失真</b>。</p>
      <p>舉個極端的例子：年初 100 萬，上半年賠掉 20% 剩 80 萬；
      七月你又匯入 100 萬，下半年賺 10%，年底變成 198 萬。
      用「總資產 ÷ 總投入」算是 −1%，看起來只是小虧；
      但你真正的操作結果是「先賠 20%、再賺 10%」，也就是 <b>−12%</b>。
      差別來自於：<b>你在賠錢之後才把大部分的錢投進來</b>，那不是操作能力，是時機的巧合。</p>
      <p><b>時間加權報酬率（TWR）</b>就是為了拆掉這個影響：把每個月當成一段獨立的期間，
      各自算出當月報酬，再連乘起來。存入與提出多少完全不影響結果——
      這也是基金與代操績效的標準算法，因為經理人無法決定客戶什麼時候匯錢進來。</p>
      <p><b>跟 IRR（金額加權）差在哪</b>：IRR 會把「你投入多少、什麼時候投入」一起算進去，
      回答的是「我這筆錢賺了多少」；TWR 回答的是「我的選股與進出場做得好不好」。
      想評估自己的操作能力，要看 TWR；想知道實際口袋裡多了多少，看 IRR。</p>
      <p><b>怎麼填</b>：只需要兩欄——當月<b>淨存入</b>（存入減提出，提領填負數）與
      <b>月底總資產</b>（現金＋所有持股市值）。未到的月份留白即可，
      系統只計算有填的區間，並同時給你累積報酬率與年化報酬率。</p>
      <p><b>資料只存在這台裝置的瀏覽器</b>（localStorage），不會上傳、伺服器也沒有帳號系統。
      好處是不必註冊，代價是換裝置或清除瀏覽資料就會不見——這點先講清楚，不假裝有同步。</p>
    </div>
  </details>

  <div class="tw-compare">
  <div class="tw-compose">
  <div class="card">
    <h2 data-i18n="twr.basic">基本設定</h2>
    <div style="display:flex;gap:10px;flex-wrap:wrap">
      <div style="flex:1;min-width:120px">
        <div style="font-size:13px;color:#666;margin-bottom:4px" data-i18n="twr.year">年度</div>
        <input id="twYear" type="number" value="2026"
          style="width:100%;padding:11px;font-size:15px;border:1px solid #ddd;border-radius:var(--radius-element);box-sizing:border-box">
      </div>
      <div style="flex:2;min-width:180px">
        <div style="font-size:13px;color:#666;margin-bottom:4px" data-i18n="twr.start">期初總資產（現金＋持股市值）</div>
        <input id="twStart" type="number" step="0.01" placeholder="例如 100000"
          style="width:100%;padding:11px;font-size:15px;border:1px solid #ddd;border-radius:var(--radius-element);box-sizing:border-box">
      </div>
    </div>
  </div>

  <div class="card">
    <h2 data-i18n="twr.monthly">逐月填寫</h2>
    <div style="font-size:12px;color:#888;line-height:1.7;margin-bottom:8px" data-i18n="twr.note">
      當月淨存入＝存入－提出（提出請填負數）；月底總資產＝現金加所有持股市值。尚未到的月份留白即可。
    </div>
    <div style="overflow-x:auto">
      <table id="twTable" style="font-size:13px">
        <tr><th data-i18n="twr.col.m">月份</th><th data-i18n="twr.col.in">當月淨存入</th><th data-i18n="twr.col.tot">月底總資產</th><th data-i18n="twr.col.ret">當月報酬</th><th data-i18n="twr.col.cum">累積報酬</th></tr>
      </table>
    </div>
  </div>

  <button class="gobtn" id="twCalc" data-i18n="twr.calc">計算績效</button>
  <div class="tw-savebar" style="text-align:center;margin-top:10px">
    <span id="twSaved" style="font-size:12px;color:#A56C24"></span>
    <a id="twClear" style="font-size:13px;color:#c0392b;cursor:pointer;margin-left:12px;text-decoration:underline" data-i18n="twr.clear">清空所有資料</a>
  </div>
  <div class="status" id="statusTw"></div>
  </div>
  <div class="card tw-market-card">
    <h2 data-i18n="twr.vs">挑戰大盤</h2>
    <div style="font-size:12px;color:#888;line-height:1.7;margin-bottom:10px" data-i18n="twr.vsNote">查看納斯達克綜合指數最近兩年的每月漲跌幅、年度報酬率與當年度 CPI，和你的績效放在同一尺度比較。</div>
    <button class="gobtn" id="twMarket" data-i18n="twr.vsBtn">查看大盤近兩年表現</button>
    <div class="status" id="statusMkt"></div>
    <div id="mktResult"></div>
  </div>
  </div>
  <div id="twResult"></div>
</div>

<!-- ============ 我的自選股：風控管理 ============ -->
<div class="page" id="p8">
  <h2 class="ptitle" data-i18n="p8.title">風控管理</h2>
  <details class="pgintro">
    <summary data-i18n="risk.introT">先想清楚會賠多少，再想能賺多少</summary>
    <div class="pgintro-b" data-i18n-html="risk.intro">
      <p>這頁把你持有的股票攤開來看四件事：<b>每天大概會動多少（ATR）</b>、
      <b>整體有多顛（波動率）</b>、<b>趨勢還在不在（均線排列）</b>、
      以及<b>跟大盤的連動程度（Beta）</b>。</p>
      <p>填進場價之後，會用 ATR 幫你算出<b>初始停損</b>與<b>移動停損</b>。
      重點不是那個數字有多精準，而是<b>逼你在買進之前就把出場條件寫下來</b>——
      套牢之後才想停損，通常就不會停了。</p>
      <p><b>為什麼用 ATR 而不是固定百分比</b>：同樣是 5%，對一檔日均波動 1% 的
      公用事業股來說是很遠的停損，對日均波動 6% 的高波動股卻是「今天就會被掃到」。
      ATR 是「這檔股票平常一天會動多少」，用它當單位，
      停損距離才會自動跟著標的的性格調整。</p>
      <p><b>資料只存在這台裝置的瀏覽器</b>，不會上傳、也沒有帳號系統。
      換裝置或清除瀏覽資料就會不見——這點先講清楚，不假裝有同步。</p>
    </div>
  </details>

  <div class="card">
    <h2><span class="stepno">01</span><span data-i18n="risk.pick">選擇持股（最多 5 檔）</span></h2>
    <div class="stockpick" style="position:relative">
      <input id="rkInput" type="text" autocomplete="off" data-i18n-ph="risk.ph"
             placeholder="輸入代號或公司名，例如 AAPL">
      <div id="rkSuggest" class="suggest"></div>
    </div>
    <div style="font-size:12px;color:#888;line-height:1.7;margin-top:8px"
         data-i18n="risk.pickNote">只提供市值前 300 大。選好後按下方按鈕計算。</div>
    <div id="rkChips" style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px"></div>
  </div>

  <div class="card">
    <h2><span class="stepno">02</span><span data-i18n="risk.mult">停損倍數</span></h2>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <label class="opt" style="margin:0"><input type="radio" name="rkMult" value="1.5"><span data-i18n="risk.m15">1.5 × ATR（短線）</span></label>
      <label class="opt" style="margin:0"><input type="radio" name="rkMult" value="2" checked><span data-i18n="risk.m2">2 × ATR（波段）</span></label>
      <label class="opt" style="margin:0"><input type="radio" name="rkMult" value="3"><span data-i18n="risk.m3">3 × ATR（長抱）</span></label>
    </div>
    <div style="font-size:12px;color:#888;line-height:1.8;margin-top:10px"
         data-i18n-html="risk.multNote">
      倍數越大，停損越遠、越不容易被洗掉，但每次認錯的代價也越大。
      <b>⚠️ 停損最常見的錯誤是設太遠</b>——如果你發現自己一直往上調倍數，
      通常代表部位開太大，該調的是張數不是停損。
    </div>
  </div>

  <button class="gobtn" id="rkBtn" data-i18n="risk.btn">計算風控指標</button>
  <div class="status" id="rkStatus"></div>
  <div id="rkResult"></div>
</div>

<!-- ============ 我的自選股：均線扣抵法 ============ -->
<div class="page" id="p10">
  <h2 class="ptitle" data-i18n="p10.title">均線扣抵法</h2>

  <details class="pgintro">
    <summary data-i18n="ded.introT">還有多少時間可以整理？</summary>
    <div class="pgintro-b" data-i18n-html="ded.intro">
      <p><b>扣抵不是預測，是算術。</b>50 日線是最近 50 個交易日的平均，
      所以明天算的時候，會把 50 天前的那一筆丟掉、換成明天的收盤。
      那根「即將被丟掉的 K 棒」就叫<b>扣抵值</b>。</p>
      <p>由此可以直接推出一件事：<b>扣抵值比現在的價格低，50 日線就一定會往上</b>——
      跟明天漲不漲完全無關。反過來，扣抵值比現價高，均線就會往下。</p>
      <p>這頁回答的是：<b>照這樣走下去，50、100、150 日線要幾個交易日才會追上這個價位？</b>
      均線追上來之後，原本在下方的支撐就貼到價格附近，行情通常得選邊——
      所以這個天數可以當成「<b>還有多少時間可以慢慢整理</b>」的粗估。</p>
      <p>現在只保留<b>盤整假設</b>：價格停在指定價位，估算均線還要多久才會追上。
      另外提供近十年 Nasdaq 大盤歷史事件回測：多頭行情首次回到 150MA ±4% 範圍後，
      統計第 3 至第 12 個月內跌破 150MA 的累積機率與跌破後最大跌幅；跌破定義為連續 3 天收盤低於各日 150MA 5% 以上。</p>
      <p>⚠️ <b>這是算術外推與歷史統計，不是預測。</b>天數與歷史比例都不是未來保證。</p>
    </div>
  </details>

  <div class="card">
    <h2><span class="stepno">01</span><span data-i18n="ded.pick">選擇標的</span></h2>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px">
      <label class="opt" style="margin:0"><input type="radio" name="dedKind" value="index" checked><span data-i18n="ded.index">大盤（納斯達克綜合指數）</span></label>
      <label class="opt" style="margin:0"><input type="radio" name="dedKind" value="stock"><span data-i18n="ded.stock">個股（前 300 大）</span></label>
    </div>
    <div class="stockpick" id="dedPickBox" style="display:none;position:relative">
      <input id="dedSearch" type="text" autocomplete="off" data-i18n-ph="ded.ph"
             placeholder="輸入代號或公司名，例如 AAPL">
      <div id="dedSuggest" class="suggest"></div>
      <div id="dedPicked" class="picked" style="display:none"></div>
    </div>
  </div>

  <div class="card">
    <h2><span class="stepno">02</span><span data-i18n="ded.price">要追上的價位</span></h2>
    <input id="dedPrice" type="number" step="0.01"
           style="width:100%;padding:11px;font-size:15px;border:1.5px solid var(--grounds);
                  border-radius:var(--radius-element);background:#fff;box-sizing:border-box;
                  font-family:var(--font-num)">
    <div style="font-size:12.5px;color:#888;line-height:1.75;margin-top:8px"
         data-i18n-html="ded.priceNote">留空就用<b>最新收盤價</b>。
      想估「如果撐在某個關卡要多久」，就把那個價位填進來。</div>
  </div>

  <button class="gobtn" id="dedBtn" data-i18n="ded.btn">試算</button>
  <div class="status" id="dedStatus"></div>
  <div id="dedResult"></div>
</div>

<!-- ============ 升級專業版：創新高 ============ -->
<div class="page" id="p5">
  <h2 class="ptitle" data-i18n="p5.title">專業版｜創新高</h2>
  <div class="card">
    <div style="display:flex;align-items:center;gap:9px;margin-bottom:8px">
      <h2 style="margin:0" data-i18n="pro.nhTitle">創新高股票篩選</h2>
      <span class="badge" data-i18n="pro.beta">功能試作</span>
    </div>
    <div style="font-size:14px;color:#666;line-height:1.8;margin-bottom:14px" data-i18n-html="pro.nhBody">
      從市值前 300 大美股中，找出最近指定期間任一天符合<b>3 個月、半年、1 年、2 年、3 年或 5 年新高</b>的股票。創新高採 2% 容差，避免只差一點就漏掉正在測試前高的股票。
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin:0 0 14px">
      <label class="opt" style="margin:0"><input type="radio" name="proHighDays" value="1" checked><span data-i18n="pro.nh1">近一日</span></label>
      <label class="opt" style="margin:0"><input type="radio" name="proHighDays" value="3"><span data-i18n="pro.nh3">近三日</span></label>
      <label class="opt" style="margin:0"><input type="radio" name="proHighDays" value="5"><span data-i18n="pro.nh5">近五日</span></label>
    </div>
    <button class="gobtn" id="proHighBtn" data-i18n="pro.nhBtn">篩選創新高</button>
    <div class="status" id="proHighStatus"></div><div id="proHighResult"></div>
  </div>
</div>

<!-- ============ 升級專業版：RS 指數 ============ -->
<div class="page" id="p9">
  <h2 class="ptitle" data-i18n="p9.title">專業版｜RS 指數</h2>
  <div class="card rs-card">
    <div style="display:flex;align-items:center;gap:9px;margin-bottom:8px">
      <h2 style="margin:0" data-i18n="rs.title">RS 相對強弱排名</h2>
      <span class="badge" data-i18n="pro.beta">功能試作</span>
    </div>
    <div style="font-size:14px;color:#666;line-height:1.85;margin-bottom:14px" data-i18n-html="rs.body">
      <b>RS 不是 RSI。</b>這裡比較市值前 300 大美股在指定期間的價格漲幅，換算為 1～99 分市場百分位。RS 90 代表表現約勝過九成可計算股票；這是本站價格百分位，不是 IBD 官方 RS Rating。
    </div>
    <div style="font-size:13px;color:var(--mocha);font-weight:700;margin-bottom:6px" data-i18n="rs.period">比較期間</div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin:0 0 14px">
      <label class="opt" style="margin:0"><input type="radio" name="proRsPeriod" value="20"><span data-i18n="rs.p20">20 日（短線）</span></label>
      <label class="opt" style="margin:0"><input type="radio" name="proRsPeriod" value="60" checked><span data-i18n="rs.p60">60 日（波段）</span></label>
      <label class="opt" style="margin:0"><input type="radio" name="proRsPeriod" value="120"><span data-i18n="rs.p120">120 日（中期）</span></label>
      <label class="opt" style="margin:0"><input type="radio" name="proRsPeriod" value="250"><span data-i18n="rs.p250">250 日（長期）</span></label>
    </div>
    <div style="font-size:13px;color:var(--mocha);font-weight:700;margin-bottom:6px" data-i18n="rs.threshold">最低 RS</div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin:0 0 14px">
      <label class="opt" style="margin:0"><input type="radio" name="proRsThreshold" value="80"><span>RS &gt; 80</span></label>
      <label class="opt" style="margin:0"><input type="radio" name="proRsThreshold" value="90" checked><span>RS ≥ 90</span></label>
      <label class="opt" style="margin:0"><input type="radio" name="proRsThreshold" value="95"><span>RS ≥ 95</span></label>
    </div>
    <div style="margin:0 0 14px">
      <label class="opt" style="margin:0"><input type="checkbox" id="structureHistoryRs"><span data-i18n="screen.structure">飆股前期結構回溯（1～5 年）</span></label>
      <div style="font-size:12px;color:var(--mocha);margin-top:4px;line-height:1.7" data-i18n="screen.structureNote">回溯前高、最大回落、整理月數與突破時點，並顯示可拖曳平移的長期收盤價圖。美股使用既有五年收盤快取。</div>
    </div>
    <button class="gobtn" id="proRsBtn" data-i18n="rs.btn">顯示 RS 排名</button>
    <div class="status" id="proRsStatus"></div><div id="proRsResult"></div>
  </div>
</div>

<!-- ============ CAN SLIM 成長股（歐尼爾，美股版） ============ -->
<div class="page" id="pcanslim">
  <h2 class="ptitle" data-i18n="cs.title">CAN SLIM 成長股篩選</h2>
  <div class="card">
    <div style="font-size:14px;color:#666;line-height:1.85;margin-bottom:12px" data-i18n-html="cs.body">威廉・歐尼爾的 <b>CAN SLIM</b> 把領導成長股拆成幾個字母：業績在加速、股價在新高附近、大盤順風。這裡用市值前 300 大美股逐條檢查，門檻採歐尼爾原書數字，列出<b>全部通過</b>與<b>只差一項</b>的股票。I（法人持股）本版不納入。</div>
    <div class="cs-grid">
      <div class="cs-rule"><b>C</b><span data-i18n="cs.c">最近一季 EPS 年增 ≥ 25%</span></div>
      <div class="cs-rule"><b>A</b><span data-i18n="cs.a">近四季 EPS 合計年增 ≥ 25%，最新一季營收年增 ≥ 20%</span></div>
      <div class="cs-rule"><b>N</b><span data-i18n="cs.n">收盤距 52 週最高收盤 15% 以內</span></div>
      <div class="cs-rule"><b>S</b><span data-i18n="cs.s">20 日平均成交量 ≥ 40 萬股</span></div>
      <div class="cs-rule"><b>L</b><span data-i18n="cs.l">250 日 RS ≥ 80（市值前 300 大百分位）</span></div>
      <div class="cs-rule"><b>M</b><span data-i18n="cs.m">納斯達克綜合指數站上 50 日均線才進場</span></div>
    </div>
    <div class="screen-summary" style="display:block;margin:0 0 14px" data-i18n="cs.exitRule">出場參考：收盤從近 20 日最高收盤回落 6%，或 8 日均線跌破 20 日均線。表格會標出目前已觸發的出場訊號，方便檢查手上持股。</div>
    <button class="gobtn" id="canslimBtn" data-i18n="cs.btn">開始檢查 CAN SLIM</button>
    <div class="status" id="canslimStatus"></div><div id="canslimResult"></div>
  </div>
</div>

<!-- ============ 文章區 ============ -->
<div class="page" id="pm">
  <h2 class="ptitle" data-i18n="pm.title">文章區</h2>
  <div class="card">
    <h2 data-i18n="pm.head">美股大盤・入門教學</h2>
    <div style="font-size:14px;color:var(--mocha);line-height:1.9" data-i18n="pm.note">
      免費公開，從市場環境開始理解本站的篩選邏輯。
    </div>
    <ul class="alinks">__ART_LINKS__</ul>
  </div>
</div>


<div class="page" id="pmenu">__MENU_PAGE_NAV__</div>

<div class="page" id="psearch">
  <div class="pgintro">
    <h1><span class="q-zh">股票查詢</span><span class="q-en" style="display:none">Stock Search</span></h1>
    <p><span class="q-zh">輸入股票代號或公司名稱，查詢目前市值前 300 大美股。點選結果可直接進入個股頁面。</span><span class="q-en" style="display:none">Search the current top 300 US stocks by ticker or company name, then open the stock page directly.</span></p>
  </div>
  <div class="card stock-lookup-card">
    <label class="stock-lookup-label" for="stockLookupInput"><span class="q-zh">代號或公司名稱</span><span class="q-en" style="display:none">Ticker or company name</span></label>
    <input id="stockLookupInput" class="stock-lookup-input" type="search" autocomplete="off" inputmode="search" placeholder="例如 AAPL 或 Apple">
    <div id="stockLookupStatus" class="stock-lookup-status" aria-live="polite">輸入關鍵字後，下方會列出符合的市值前 300 大個股。</div>
    <div id="privateCoverageEntry" style="margin:12px 0 2px"><a href="/eps-coverage" style="font-weight:850;color:var(--caramel);text-decoration:none">查看目前 EPS 覆蓋 →</a></div>
    <div id="stockLookupResults" class="stock-lookup-results"></div>
  </div>
</div>
</div><!-- /wrap -->

<footer class="site-footer">
  <div>本網站資料僅供投資研究與教育用途，不構成投資建議。</div>
  <div><a href="/privacy">隱私權政策 / Privacy Policy</a> ·
    <a href="__BUY_ME_A_COFFEE_URL__" target="_blank" rel="noopener noreferrer">☕ 支持本站 / Support</a> ·
    <a href="mailto:seer51000@gmail.com?subject=US%20Stock%20Coffee%20Feedback">聯絡我們 / Contact</a></div>
  __BUILD_INFO__
</footer>

<nav class="app-tabs" aria-label="App 快捷列">
  <a class="app-tab" data-tab="market" href="__HOME_HREF__"><i>☀️</i><span data-i18n="nav.tab.home">今天</span></a>
  <a class="app-tab" data-tab="screen" href="/screener"><i>🔥</i><span data-i18n="nav.tab.picks">選股</span></a>
  <a class="app-tab" data-tab="search" href="/search"><i>🔎</i><span class="q-zh">查詢</span><span class="q-en" style="display:none">Search</span></a>
  <a class="app-tab" id="appMoreBtn" data-tab="more" href="/menu"><i>📋</i><span data-i18n="nav.more">更多</span></a>
</nav>

<script>
const $ = s => document.querySelector(s);
const APP_TOKEN = "__APP_TOKEN__";
const START_PAGE = "__START_PAGE__";
const CAFE_THEMES=['auto','b','d','dark'];
const CAFE_DARK_MQ=window.matchMedia?matchMedia('(prefers-color-scheme: dark)'):null;
const CAFE_THEME_COLORS={b:'#263A2D',d:'#50302F',dark:'#15100C'};
function resolveCafeTheme(choice){return choice==='auto'?(CAFE_DARK_MQ&&CAFE_DARK_MQ.matches?'dark':'b'):choice}
function applyCafeTheme(name){
  const choice=CAFE_THEMES.includes(name)?name:'auto',theme=resolveCafeTheme(choice),root=document.documentElement;
  root.dataset.themeMode=choice;root.dataset.theme=theme;
  try{localStorage.setItem('us-cafe-theme-v2',choice)}catch(e){}
  document.querySelectorAll('[data-theme-choice]').forEach(el=>{const on=el.dataset.themeChoice===choice;el.classList.toggle('on',on);el.setAttribute('aria-pressed',on?'true':'false');const check=el.querySelector('.theme-check');if(check)check.textContent=on?'✓':''});
  const meta=document.querySelector('meta[name="theme-color"]');if(meta)meta.content=CAFE_THEME_COLORS[theme]||CAFE_THEME_COLORS.b;
}
if(CAFE_DARK_MQ&&CAFE_DARK_MQ.addEventListener)CAFE_DARK_MQ.addEventListener('change',()=>{if(document.documentElement.dataset.themeMode==='auto')applyCafeTheme('auto')});
function closeThemePicker(){const p=$("#themePicker");if(p)p.classList.remove('show')}
function openThemePicker(){const p=$("#themePicker");if(p)p.classList.add('show')}

/* ---- 顯示語言（機制與台股版相同）----
   data-i18n      → 換 textContent（中文原文自動備份在 data-zh，不會遺失）
   data-i18n-html → 換 innerHTML（保留 <b>/<p> 格式）
   JS 產生的字串   → 用 t(key, 中文預設)
   公司名稱與產業則由後端提供中英兩份，用 coName()/coSector() 挑。 */
/* ⚠️ 網址上的 ?lang=en 優先於 localStorage。
   伺服器是照 ?lang=en 決定 <title>／canonical 的，前端若還照舊值渲染，
   就會變成「head 說英文、內文是中文」—— 這種不一致 Google 看得到，使用者也看得到。
   分享出去的英文連結也必須真的開出英文畫面。 */
const _urlLang = new URLSearchParams(location.search).get("lang");
let LANG = (_urlLang === "en") ? "en"
         : (_urlLang === "zh") ? "zh"
         : (localStorage.getItem("us_lang") || "zh");
if (_urlLang === "en" || _urlLang === "zh") localStorage.setItem("us_lang", LANG);
/* 每頁的 title 由伺服器帶進來（兩種語言各一份），切語言時才不會被站名蓋掉。 */
const TITLE_ZH = "__TITLE_ZH__", TITLE_EN = "__TITLE_EN__";

const I18N = { en: {
  "ui.menu": "Menu",
  "brew.title": "Brewing, please wait", "brew.wait": "Getting ready…",
  "brand.name": "US Stock Coffee",
  "nav.home": "Menu", "nav.home.sub": "Is today a good day to act?",
  "nav.tab.home": "Today", "nav.tab.picks": "Picks", "nav.tab.learn": "Learn", "nav.more": "More",
  "nav.group": "Stock Screeners",
  "nav.group.sub": "Leaders · Pullbacks · Rates",
  "nav.screen.sub": "Top 300 · bullish stack · above 10MA",
  "nav.industry": "Sector Analysis", "nav.industry.sub": "Breadth · sector leaders",
  "nav.pull.sub": "Close back within ±3% of an MA",
  "nav.structure": "Breakout Structure Backtest", "nav.structure.sub": "6 months–5 years · U-base and cup",
  "nav.lev.sub": "QLD · realised multiple",
  "lev.title": "2x ETF Monthly Performance",
  "lev.introT": "The realised multiple is never exactly 2x",
  "lev.intro": "<p>Monthly returns for <b>QLD (ProShares Ultra QQQ, 2x Nasdaq-100)</b> over the past two years, against the Nasdaq Composite, with the <b>realised multiple</b> for each month.</p><p><b>Cumulative returns are never exactly 2x.</b> Leveraged ETFs rebalance daily: the multiple exceeds 2 in a smooth trend and falls below 2 in choppy markets. Two months of +10% then \u221210% leaves the index at \u22121% but the 2x fund at \u22124%.</p><p>\u26a0\ufe0f QLD tracks twice the <b>daily</b> move of the Nasdaq-100 (largest 100 non-financials), <b>not the Composite</b> (3,000+ names). Months where the index moved less than 0.2% show \u201c\u2014\u201d because the ratio is meaningless.</p>",
  "lev.run": "Show monthly performance",
  "nav.twr.sub": "TWR performance calculator",
  "nav.macro.sub": "US 2Y · 10Y · CPI",
  "nav.mine": "My Watchlist", "nav.mine.sub": "Performance · Risk",
  "nav.risk.sub": "ATR · Volatility · Trend · Beta",
  "nav.pro": "Upgrade to Pro", "nav.pro.sub": "New highs · RS ranking",
  "nav.proHigh": "New Highs", "nav.proHigh.sub": "Recent breakout leaders",
  "nav.proRs": "RS Ranking", "nav.proRs.sub": "Market relative-strength percentile",
  "nav.canslim": "CAN SLIM", "nav.canslim.sub": "O'Neil's growth-stock rules",
  "pm.title": "Articles", "pm.sub": "US market and momentum guides",
  "pm.head": "US Market · Beginner Guides",
  "pm.note": "Free to read. Start with the market environment behind this screener.",
  "nav.tw": "Taiwan Stock Coffee", "nav.tw.sub": "Stock Coffee · TW screener",
  "ui.mkt": "TW", "ui.mkt.aria": "Switch to Taiwan Stock Coffee",
  "home.mhead": "TODAY'S MARKET",
  "br.open": "Market detail", "br.loading": "Loading…",
  "home.about": "About this tool",
  "home.aboutBody": "The US edition of Stock Coffee. Screen the top 300 US companies by market cap using <b>moving averages</b> \u2014 crossing above or below a chosen MA, or matching a specific MA alignment.<br><br>The MA set follows US convention: <b>10 / 20 / 50 / 150-day</b>. The 50-day line plays the role Taiwan's 60-day line does; the 150-day tracks the intermediate trend.<br><br>Data is daily closing prices, not real-time quotes.",
  "home.c1": "Screen by moving average and MA alignment",
  "home.c2": "Close back within ±3% of a chosen MA",
  "home.c3": "The Taiwan edition — same logic, already live",
  "p1.title": "Strong Stock Screener", "p3.title": "Find Pullback Entries",
  "p7.title": "My Performance",
  "p7.introT": "Your return is probably wrong",
  "p7.intro": "<p>Most people compute return as \"current assets ÷ money put in − 1\". That is fine as long as you never added or withdrew funds midway — <b>but a single irregular transfer distorts it</b>.</p><p>An extreme example: you start the year with $1M and lose 20% in the first half, leaving $800k. In July you wire in another $1M and gain 10% in the second half, ending at $1.98M. Assets over contributions gives −1%, which looks like a small loss. But what you actually did was lose 20% and then gain 10% — that is <b>−12%</b>. The gap exists because <b>most of your money arrived after the loss</b>. That is timing, not skill.</p><p><b>Time-weighted return (TWR)</b> removes that effect: each month is treated as its own period, and the monthly returns are chained together. Deposits and withdrawals make no difference to the result. This is the standard for funds and managed accounts, precisely because a manager cannot control when clients wire money in.</p><p><b>How it differs from IRR (money-weighted)</b>: IRR accounts for how much you invested and when, answering \"how did this pot of money do?\" TWR answers \"how good were my picks and my timing of entries and exits?\" Use TWR to judge your process; use IRR to see what actually landed in your pocket.</p><p><b>What to enter</b>: just two columns per month — <b>net deposit</b> (deposits minus withdrawals; use a negative number for withdrawals) and <b>month-end total assets</b> (cash plus the market value of all holdings). Leave future months blank; only the months you fill are used, and you get both cumulative and annualised figures.</p><p><b>Everything stays in this browser</b> (localStorage). Nothing is uploaded and there is no account system. The upside is no sign-up; the cost is that changing device or clearing site data loses it — worth saying plainly rather than pretending there is sync.</p>",
  "p8.title": "Risk Dashboard",
  "home.qhead": "TODAY'S SERVING · QUOTES",
  "home.more": "Pour another ☕",
  "home.more.loading": "Brewing…",
  "home.more.done": "That's all for today ☕",
  /* --- 均線扣抵法 --- */
  "nav.deduct": "MA Deduction", "nav.deduct.sub": "When the 50/100/150MA catches up",
  "p10.title": "Moving-Average Deduction",
  "ded.introT": "How much time is left to consolidate?",
  "ded.intro": "<p><b>Deduction is arithmetic, not prediction.</b> The 50-day average drops the close from 50 sessions ago and adds the next close; the value being dropped is the <b>deduction value</b>.</p><p>This page keeps only the <b>flat-price assumption</b>: price stays at the selected level while we estimate when the 50MA, 100MA and 150MA catch up. Its ten-year Nasdaq Composite backtest measures 150MA breakdowns in months 3 through 12 after an established uptrend first pulls back into the 150MA ±4% zone, plus the maximum additional decline after each confirmed break. A breakdown requires three consecutive closes at least 5% below that day's 150MA.</p><p>⚠️ Arithmetic estimates and historical frequencies are not forecasts or guarantees.</p>",
  "ded.pick": "Choose a symbol", "ded.index": "Nasdaq Composite", "ded.stock": "Stock (top 300)",
  "ded.ph": "Ticker or company name, e.g. AAPL",
  "ded.price": "Price to reach",
  "ded.priceNote": "Leave blank to use the <b>latest close</b>. To estimate how long a specific level would take, enter it here.",
  "ded.btn": "Calculate", "ded.calc": "Calculating…",
  "ded.fail": "Calculation failed, please try again later",
  "ded.needStock": "Pick a stock first",
  "ded.last": "latest close", "ded.target": "target",
  "ded.useLast": " (blank — using latest close)",
  "ded.maUnit": "-day MA",
  "ded.now": "Current MA", "ded.dv": "Tomorrow's deduction bar",
  "ded.rise": "Below target → the MA will rise", "ded.fall": "Above target → the MA will fall",
  "ded.up": "MA is below price, rising toward it",
  "ded.down": "MA is above price, easing toward it",
  "ded.gap": "Price vs MA", "ded.flat": "Flat (price stays at ",
  "ded.sessions": " sessions", "ded.over": "more than ",
  "ded.done": "already deducted",
  "ded.noData": "Not enough history to compute this average",
  "ded.warn": "⚠️ The flat-price calculation is arithmetic and the backtest is historical frequency. Neither is a forecast or guarantee.",
  "grow.title": "Long-Term Growth List",
  "nav.grow.sub": "10-year total & annualised",
  "grow.introT": "Who actually went up over ten years",
  "grow.intro": "<p>This lists the <b>ten-year</b> cumulative and annualised returns for the <b>300 largest US stocks</b>, sortable by either. Every stock uses the <b>same starting date</b> so cumulative returns can be compared \u2014 using each stock's own listing date would make the periods different lengths and the ranking meaningless.</p><p><b>\u26a0\ufe0f This answers \"how much did today's large companies rise over the past ten years\", not \"what should you have bought ten years ago.\"</b> The universe is <b>today's</b> top 300: companies that were small then and grew are pre-loaded into the list, while companies that were large then and shrank out of the top 300 are invisible. That is survivorship plus look-ahead bias, and it makes the whole list look better than reality.</p><p><b>\u26a0\ufe0f Not dividend-adjusted.</b> Prices are split-adjusted but dividends are not added back, so <b>high-yield stocks are systematically understated</b> \u2014 a 6-7% yielder can be understated by more than half over ten years. The concentration of technology names at the top is partly caused by this.</p><p><b>Read the years column alongside the annualised figure.</b> Most \u26a0\ufe0f names are genuinely listed for less than ten years (IPO or spin-off). A few were truncated by Nasdaq after a ticker change; those are filled from Yahoo's continuous close for the same ticker \u2014 overlapping days match Nasdaq, still excluding dividends. Parent-company or other spin-off shares are not spliced in.</p>",
  "grow.loading": "Loading long-term growth data\u2026",
  "grow.fail": "Failed to load",
  "grow.bench": "Nasdaq Composite, same period",
  "grow.benchNote": "Index and stocks both exclude dividends",
  "grow.total": "Total return",
  "grow.cagr": "Annualised",
  "grow.beat": "Beat the index (annualised)",
  "grow.neg": "Negative over ten years:",
  "grow.cnt": "",
  "grow.med": "median",
  "grow.rank": "Ranking",
  "grow.asof": "Data as of",
  "grow.byTotal": "By total return",
  "grow.byCagr": "By annualised",
  "grow.sym": "Symbol",
  "grow.name": "Name",
  "grow.years": "Years",
  "grow.yr": "y",
  "grow.shortT": "Listed less than ten years \u2014 annualised figure is unstable",
  "grow.spinT": "A spin-off occurred in this period \u2014 return is understated",
  "industry.title": "Sector Analysis",
  "industry.introT": "Where is capital concentrating, and is the advance broadening?",
  "industry.intro": "<p>This page separates Nasdaq Sectors into more precise <b>sub-industries</b> and multi-label <b>investment themes</b>, while retaining official Sectors for comparison. Each group uses median 20/60-session returns, advancer share, above-50MA breadth, and top-three positive-return concentration.</p><p>Expand a group to see why each stock is classified there. Themes also show frequent overlaps and overlap ratios. The new labels are used only on this page; other screeners retain their original Sector classifications. All readings are backward-looking.</p>",
  "industry.quad": "Sector Quadrants", "industry.rank": "Sector Strength Ranking",
  "industry.loading": "Loading…", "industry.m20": "20D Momentum",
  "industry.m60": "60D Trend", "industry.win": "Advancer Share",
  "industry.above": "Above 50MA", "industry.high": "60D Highs",
  "risk.introT": "Work out what you can lose before what you can make",
  "risk.intro": "<p>This page lays out four things about the stocks you hold: <b>how much it typically moves in a day (ATR)</b>, <b>how choppy it is overall (volatility)</b>, <b>whether the trend is still intact (MA alignment)</b>, and <b>how tightly it tracks the market (Beta)</b>.</p><p>Enter your entry price and it computes an <b>initial stop</b> and a <b>trailing stop</b> from ATR. The value isn't in the precision of that number — it's in <b>forcing you to write down the exit before you buy</b>. Decide a stop after you're underwater and you usually won't take it.</p><p><b>Why ATR instead of a fixed percentage</b>: 5% is a distant stop for a utility that moves 1% a day, and a same-day stop-out for a name that moves 6%. ATR is \"how much this stock normally moves in a day\", so using it as the unit makes the stop distance adapt to the character of the stock.</p><p><b>Everything stays in this browser</b> — nothing is uploaded and there is no account system. Changing device or clearing site data loses it, which is worth saying plainly rather than pretending there is sync.</p>",
  "risk.pick": "Pick your holdings (up to 5)",
  "risk.ph": "Ticker or company name, e.g. AAPL",
  "risk.pickNote": "Top 300 by market cap only. Choose them, then press the button below.",
  "risk.mult": "Stop multiple",
  "risk.m15": "1.5 × ATR (short term)", "risk.m2": "2 × ATR (swing)", "risk.m3": "3 × ATR (long hold)",
  "risk.multNote": "A larger multiple means a wider stop that is harder to get shaken out of — but every time you are wrong it costs more. <b>⚠️ The most common mistake with stops is setting them too far away.</b> If you find yourself steadily raising the multiple, the position is usually too large: adjust the size, not the stop.",
  "risk.btn": "Calculate Risk Metrics",
  "risk.calc": "Calculating… (the first run fetches data, ~15 seconds)",
  "risk.none": "Pick at least one stock first",
  "risk.max": "Up to 5 at a time — remove one first",
  "risk.fail": "Calculation failed, please try again later",
  "risk.needEntry": "Enter your entry price and the initial and trailing stops will appear here",
  "risk.initStop": "Initial stop", "risk.trailStop": "Trailing stop",
  "risk.peak": "Peak since set", "risk.dist": "Distance to stop",
  "risk.entry": "Entry price",
  "risk.nAtr": "Typical daily range — the unit for stop distance",
  "risk.kVol": "Volatility (6m, annualised)",
  "risk.nVol": "Overall choppiness — use it to size the position",
  "risk.kAlign": "MA trend", "risk.nAlign": "Whether the trend is still intact",
  "risk.nBeta": "Sensitivity to the Nasdaq Composite; above 1 moves more than the market",
  "alert.preparing": "US close-price alerts are being prepared",
  "alert.preparingNote": "Alerts will check official US closing prices against your targets and notify this device. The feature will open after push keys, subscription storage and the US close schedule are ready.",
  "p5.title": "Pro｜New Highs", "p9.title": "Pro｜RS Ranking",
  "pro.beta": "Beta", "pro.nhTitle": "New-high stock screener",
  "pro.nhBody": "Find top-300 US stocks that reached a <b>3-month, 6-month, 1-year, 2-year, 3-year or 5-year high</b> on any day in the selected window. A 2% tolerance avoids missing stocks that are effectively retesting a prior high.",
  "pro.nh1": "Last day", "pro.nh3": "Last 3 days", "pro.nh5": "Last 5 days",
  "pro.nhBtn": "Screen new highs",
  "rs.title": "RS relative-strength ranking",
  "cs.title": "CAN SLIM Growth-Stock Screen",
  "cs.body": "William O'Neil's <b>CAN SLIM</b> breaks a leading growth stock into letters: accelerating earnings, price near new highs and a supportive market. This page checks every top-300 US stock rule by rule using O'Neil's original thresholds and lists the names that <b>pass all</b> or <b>miss only one</b>. I (institutional sponsorship) is not included.",
  "cs.c": "Latest quarterly EPS up ≥ 25% year over year",
  "cs.a": "Trailing-four-quarter EPS up ≥ 25% and latest quarterly revenue up ≥ 20%",
  "cs.n": "Close within 15% of the 52-week high close",
  "cs.s": "20-day average volume ≥ 400,000 shares",
  "cs.l": "250-day RS ≥ 80 (percentile within the top 300)",
  "cs.m": "Only buy when the Nasdaq Composite is above its 50-day MA",
  "cs.exitRule": "Exit reference: close falls 6% below the highest close of the last 20 sessions, or the 8-day MA drops below the 20-day MA. The table flags exit signals that are active now, so you can check stocks you already hold.",
  "cs.btn": "Run CAN SLIM check",
  "rs.body": "<b>RS is not RSI.</b> It compares price gains among the top 300 US stocks over the selected period and converts them to a 1–99 market percentile. RS 90 means the stock outperformed roughly 90% of calculable peers. This is Stock Coffee's price percentile, not IBD's proprietary RS Rating.",
  "rs.period": "Comparison period", "rs.p20": "20 days (short term)",
  "rs.p60": "60 days (swing)", "rs.p120": "120 days (intermediate)",
  "rs.p250": "250 days (long term)", "rs.threshold": "Minimum RS",
  "rs.btn": "Show RS ranking",
  "p1.introT": "Find stocks that are moving right now — using moving averages",
  "p1.intro": "<p>A moving average is the average cost of a group of buyers. Above the 50-day line, the people who bought this quarter are in profit; below the 150-day line, most buyers of the past half-year are underwater. Moving averages don't predict — they tell you where market participants stand, and that shapes what they do next.</p><p>This screener filters the top 150 or 300 US companies by market cap: crossing above or below the 10, 20, 50 or 150-day moving average, or screening directly by <b>MA alignment</b> — strict bullish (10&gt;20&gt;50&gt;150) means later buyers paid more and still bought, which usually marks a trend in progress.</p><p>If the screen returns too many names, <b>sector</b> and <b>recent return</b> chips narrow it further; quarterly EPS growth, MA alignment and new-high tier sit under More filters and combine with AND. <b>The sector distribution is itself a signal</b> — when twelve of thirty results share an industry, that is where money is going, and group moves persist far better than isolated ones.</p><p><b>Three common setups</b>: (1) above the 50-day plus strict bullish alignment finds trends already established and still running; (2) above the 10-day with \"all of the last 3 days\" finds names that have just turned up and held; (3) below the 150-day plus strict bearish alignment does the reverse — useful for checking whether something you already own should be trimmed.</p><p>Each row also shows the <b>new-high tier</b> (3 months to 5 years) and <b>quarterly revenue/EPS growth</b>. The first tells you where the stock sits within its own history; the second is a rough check on whether fundamentals are keeping up — note that US companies report quarterly, so that figure may already be two or three months old.</p><p><b>When not to use this page</b>: in a headwind market it will still return dozens of \"relatively strong\" names, and that does not make them tradable. Check the market stage on the home page first.</p><p><b>Who it's for</b>: momentum traders holding for several months. This is closing data — not built for day trading. If you want an entry after a pullback rather than a list of what is strongest right now, use <b>Pullback Buy Points</b> instead.</p>",
  "p3.introT": "Wait for a strong stock to come back, instead of chasing the high",
  "p3.intro": "<p>Leading stocks don't rise every day. After a run they consolidate, and that consolidation often stalls near a moving average — because that line is a group's average cost, which becomes psychological support.</p><p>This screen finds stocks whose <b>latest close has returned to within ±3% of the moving average you choose</b>. The point isn't to call the bottom; it's an entry with controlled risk — you're not buying the high, and if you're wrong the stop is obvious (a break of that line).</p><p>Which average to use depends on your holding period — the 20-day for shorter trades, the 50 or 150-day for swings. Combined with the <b>MA alignment</b> filter, you can look only for stocks whose trend is intact and merely resting.</p><p>Results are sorted by <b>absolute deviation</b> (how many percent the close sits from the line), so the top of the list pulled back the most precisely. A positive deviation means price is still above the line, negative means it has dipped slightly below — both can be within ±3%, but they do not mean the same thing.</p><p><b>This page uses closing prices, not intraday quotes.</b> The definition has to be stable: computed on live prices, the same stock would give different answers at 10am and 3pm and the list would churn all day. The intraday quote appears in the results table for reference only and never affects the screen.</p><p><b>Telling a healthy pullback from a failing trend</b>: if the MA alignment is still bullish when price reaches the line, it is usually just a rest. If the shorter average has already crossed below the longer one (alignment turned bearish or squeezed), that is not a pullback — the trend is changing direction. This is why pairing the alignment filter with this screen is worth the extra click.</p><p><b>What this page does not answer</b>: it tells you who is currently near a moving average, not whether a stock is worth owning. You need a candidate first and an entry second — find candidates with <b>Find Leading Stocks</b>.</p>",
  "twr.intro": "Time-weighted return (TWR) removes the effect of deposits and withdrawals, giving a clearer view of your investing performance. Enter each month's net cash flow and ending portfolio value. Data stays in this browser on this device.",
  "pmac.title": "Rates & Purchasing Power",
  "pmac.introT": "Returns must first clear interest rates and inflation",
  "pmac.intro": "<p>A 10% investment return does not mean 10% more purchasing power. US Treasury yields are the return hurdle available to dollar capital at low credit risk. Your return minus a similar-maturity Treasury yield is a rough estimate of the excess return earned for accepting market risk.</p><p><b>Year-to-date cumulative CPI</b> compares the latest CPI with last December; <b>10-year cumulative CPI</b> compares the latest month with the same month ten years earlier. They show how much prices have risen over each period.</p><p>Real return is calculated as “(1 + nominal return) ÷ (1 + inflation) − 1”. Treasury yields measure opportunity cost; CPI adjusts purchasing power. They are not interchangeable.</p>",
  "pmac.disc": "Yields are annualized; CPI figures are cumulative period changes, not annualized rates. Data is the latest available, not real-time, and is not investment advice.",
  "pmac.src": "Sources & Methodology",
  "pmac.loading": "Loading US rates and CPI…", "pmac.none": "Data is temporarily unavailable. Please try again later.",
  "pmac.bonds": "US Treasury Yields", "pmac.cpi": "Cumulative Price Increase",
  "pmac.source": "US 2-year and 10-year yields use the U.S. Treasury's Daily Treasury Par Yield Curve Rates. CPI uses the Bureau of Labor Statistics seasonally adjusted all-urban consumer price index, CUSR0000SA0.<br><br>YTD cumulative CPI = latest index ÷ prior December index − 1. Ten-year cumulative CPI = latest index ÷ the same month ten years earlier − 1.<br><br>Source: <a href=\"https://home.treasury.gov/resource-center/data-chart-center/interest-rates\" target=\"_blank\" rel=\"noopener\" style=\"color:var(--primary)\">U.S. Treasury</a> and <a href=\"https://www.bls.gov/cpi/\" target=\"_blank\" rel=\"noopener\" style=\"color:var(--primary)\">U.S. Bureau of Labor Statistics</a>.",
  "twr.basic": "Basic settings", "twr.year": "Year",
  "twr.start": "Starting portfolio value (cash + holdings)",
  "twr.monthly": "Monthly entries",
  "twr.note": "Net deposit = deposits minus withdrawals (enter withdrawals as negative). Ending value = cash plus all holdings. Leave future months blank.",
  "twr.col.m": "Month", "twr.col.in": "Net deposit", "twr.col.tot": "Ending value",
  "twr.col.ret": "Monthly return", "twr.col.cum": "Cumulative return",
  "twr.calc": "Calculate performance", "twr.clear": "Clear all data",
  "twr.vs": "Challenge the Market",
  "twr.vsNote": "Compare your performance with the Nasdaq Composite's monthly returns, annual return and CPI for each of the latest two years.",
  "twr.vsBtn": "View the market's latest two years",
  "step.universe": "Universe", "step.days": "Days checked",
  "step.mode": "Match mode (3 days)", "step.ma": "Moving average",
  "step.dir": "Direction", "step.align": "MA alignment",
  "step.ma3": "Moving average (close back within ±3%)",
  "opt.u150": "Top 150 by market cap", "opt.u300": "Top 300 by market cap",
  "opt.d1": "Latest day", "opt.d3": "Last 3 days",
  "opt.any": "Partial (any of the 3 days)", "opt.all": "Full (all 3 days)",
  "opt.ma10": "10-day (10MA)", "opt.ma20": "20-day (20MA)",
  "opt.ma50": "50-day (50MA)", "opt.ma150": "150-day (150MA)",
  "opt.above": "Above", "opt.below": "Below",
  "opt.sbull1": "Strict bullish (10&gt;20&gt;50&gt;150) — for leaders",
  "opt.sbear1": "Strict bearish (10&lt;20&lt;50&lt;150) — for downtrends",
  "opt.sbull": "Strict bullish (10&gt;20&gt;50&gt;150)",
  "opt.sbear": "Strict bearish (10&lt;20&lt;50&lt;150)",
  "opt.lbull": "Loose bullish (10&gt;20&gt;50)", "opt.lbear": "Loose bearish (10&lt;20&lt;50)",
  "opt.squeeze": "MA squeeze (within 5%)", "opt.none": "Any",
  "btn.screen": "Run screen",
  /* --- JS 產生的字串 --- */
  "st.asof": "Data as of", "st.quarter": "Fiscal quarter",
  "st.match": "matches", "st.unit": "",
  "st.above": "above", "st.below": "below",
  "st.backto": "close back within",
  "st.none": "No stocks match these conditions.",
  "st.send": "Submitting…", "st.nojob": "Could not start the job",
  "st.failed": "Screen failed: ", "st.conn": "Connection failed: ",
  "st.lost": "Connection lost: ",
  "th.company": "Company", "th.why": "Why selected",
  "th.rank": "Rank", "th.sym": "Symbol", "th.name": "Company", "th.sector": "Sector",
  "th.price": "Price", "th.ma": "MA", "th.gap": "MA Gap%",
  "th.close": "Close", "th.last": "Last", "th.lastgap": "vs Close%",
  "th.ret20": "20D Cumulative Return", "th.ret60": "60D Cumulative Return",
  "th.strength": "Recent Strength",
  "th.per": "P/E", "th.yield": "Dividend Yield",
  "q.last": "Last", "q.regular": "market hours",
  "q.extended": "pre/after-hours", "q.close": "at close",
  "q.closed": "Market closed — showing last close",
  "th.eps": "Q EPS YoY", "th.rev": "Q Rev YoY", "th.nh": "New high",
  "th.align": "MA alignment", "th.hit": "Match date", "th.asof": "Data date",
  "res.more": "Details", "why.screen": "Matches the screen",
  "screen.advanced": "Fundamentals & Advanced Data",
  "screen.eps": "Add the latest two years of H1/H2 EPS",
  "screen.epsNote": "H1 and H2 each combine two reported quarters. Results expand below the company name without adding four crowded columns.",
  "screen.valuation": "Show P/E and dividend yield",
  "screen.valuationNote": "P/E and dividend yield stay hidden by default; select this option to load and add both columns.",
  "screen.epsYoy": "Show Q EPS YoY",
  "screen.revYoy": "Show Q Rev YoY",
  "screen.yoyNote": "Quarterly EPS YoY and revenue YoY stay hidden by default; select these options to add the columns.",
  "screen.structure": "Trace pre-breakout structure (1–5 years)",
  "structureScreen.title": "Breakout Structure Backtest",
  "structureScreen.introT": "Trace the full path from prior high through a deep base and renewed strength",
  "structureScreen.intro": "<p>Review the 300 largest US stocks over six months, one year, two years or five years.</p><p>80–90% of the prior high is Structure Developing, 90–98% is Nearly Complete, and green Match requires 98% plus over 30% momentum. Tracking continues after confirmation: a later swing high, a drawdown of at least 20%, at least 20 sessions, and renewed confirmation create another recorded cycle.</p><p>Higher lows, volatility contraction and rising 20/60-day averages are shown as early diagnostics. Milestones can be verified by point-in-time replay without future data.</p>",
  "structureScreen.period": "Backtest period", "structureScreen.status": "Completion status",
  "structureScreen.pattern": "Pattern", "structureScreen.sector": "Industry classification",
  "structureScreen.run": "Run structure screen",
  "price.basisNote": "Price basis: prior highs, pullbacks, bases and 20/60-day averages on this page use the same split-adjusted, not dividend-adjusted closing-price series.",
  "structureScreen.6m": "6 months", "structureScreen.1y": "1 year",
  "structureScreen.2y": "2 years", "structureScreen.5y": "5 years",
  "structureScreen.matched": "Structure matched", "structureScreen.near": "Structure nearly complete",
  "structureScreen.developing": "Structure developing", "structureScreen.allStages": "All structure candidates",
  "structureScreen.qualified": "Matched or nearly complete",
  "structureScreen.u": "U-shaped base", "structureScreen.cup": "Cup",
  "structureScreen.uOrCup": "U-shaped base or cup",
  "structureScreen.allSectors": "All sectors",
  "screen.structureNote": "Trace the prior high, maximum drawdown, consolidation length and breakout date, with a draggable long-term closing-price chart. US stocks reuse the existing five-year price cache.",
  "screen.saveName": "Custom strategy name", "screen.save": "Save", "screen.saved": "Saved presets",
  "screen.apply": "Apply", "screen.delete": "Delete", "screen.export": "Export CSV",
  "screen.savedOk": "Preset saved on this device", "screen.appliedOk": "Preset applied",
  "screen.deletedOk": "Preset deleted", "screen.noPreset": "Choose a saved preset first",
  "screen.noResult": "Run the screen before exporting", "screen.exported": "CSV exported",
  "flt.sector": "Sector", "flt.allSector": "All sectors",
  "flt.eps": "Q EPS YoY", "flt.align": "MA alignment", "flt.nh": "New high",
  "flt.any": "Any", "flt.hasNH": "Made a new high",
  "flt.momentum": "Recent return", "flt.sort": "Sort", "flt.more": "More filters",
  "flt.bothPos": "20D & 60D both positive", "flt.ret20Pos": "20D above 0%",
  "flt.ret20Five": "20D above 5%", "flt.ret60Ten": "60D above 10%",
  "flt.recovery": "20D positive / 60D non-positive", "flt.consolidate": "60D positive / 20D non-positive",
  "flt.weak": "20D & 60D both non-positive", "flt.defaultSort": "Default order",
  "flt.ret20Desc": "20D: high to low", "flt.ret20Asc": "20D: low to high",
  "flt.ret60Desc": "60D: high to low", "flt.ret60Asc": "60D: low to high",
  "strength.strong": "Short & medium term strong", "strength.consolidate": "Medium-term strong · short-term consolidation",
  "strength.recovery": "Early recovery", "strength.weak": "Short & medium term weak",
  "yoy.neg": "Negative", "yoy.lo": "0–20%", "yoy.mid": "20–50%", "yoy.hi": "Over 50%",
  "nh.5y": "5-year high", "nh.3y": "3-year high", "nh.2y": "2-year high",
  "nh.1y": "1-year high", "nh.6m": "6-month high", "nh.3m": "3-month high",
  "al.strict_bull": "Strict bullish", "al.loose_bull": "Loose bullish",
  "al.squeeze": "MA squeeze", "al.loose_bear": "Loose bearish",
  "al.strict_bear": "Strict bearish", "al.none": "Unordered"
}};

function t(key, zh){
  if (LANG === "zh") return zh;
  const v = (I18N.en || {})[key];
  return (v === undefined) ? zh : v;
}

/* 套用語言到所有標記過的元素。
   中文原文第一次會備份到 data-zh / data-zh-html，切回中文時還原，不會遺失。 */
function applyLang(){
  document.querySelectorAll("[data-i18n]").forEach(el => {
    if (!el.dataset.zh) el.dataset.zh = el.textContent;
    el.textContent = t(el.dataset.i18n, el.dataset.zh);
  });
  document.querySelectorAll("[data-i18n-aria]").forEach(el => {
    if (!el.dataset.zhAria) el.dataset.zhAria = el.getAttribute("aria-label") || "";
    el.setAttribute("aria-label", t(el.dataset.i18nAria, el.dataset.zhAria));
  });
  document.querySelectorAll("[data-i18n-html]").forEach(el => {
    if (!el.dataset.zhHtml) el.dataset.zhHtml = el.innerHTML;
    el.innerHTML = t(el.dataset.i18nHtml, el.dataset.zhHtml);
  });
  /* 伺服器端已同時渲染中英文的區塊（市場階段、本日推薦、生命週期）。
     這些沒有 data-i18n，必須在切換語言時直接切顯示，否則英文介面仍會混入中文。 */
  document.querySelectorAll(".q-zh").forEach(el => {
    el.style.display = (LANG === "zh") ? "" : "none";
  });
  document.querySelectorAll(".q-en").forEach(el => {
    el.style.display = (LANG === "en") ? "" : "none";
  });
  document.documentElement.lang = (LANG === "zh") ? "zh-Hant-TW" : "en";
  const topArticlesLink = $("#topArticlesLink");
  if (topArticlesLink) {
    const path = (topArticlesLink.getAttribute("href") || "/articles").split("?")[0];
    topArticlesLink.href = (LANG === "zh") ? path : path + "?lang=en";
  }
  document.title = (LANG === "zh") ? TITLE_ZH : TITLE_EN;
  /* canonical 跟著語言走，與伺服器端注入的規則一致（英文＝?lang=en）。 */
  const can = document.querySelector('link[rel="canonical"]');
  if (can){
    const base = location.origin + location.pathname;
    can.href = (LANG === "en") ? base + "?lang=en" : base;
  }
  if (typeof syncStructureSectorOptions === "function" && STRUCTURE_SCREEN_DATA){
    syncStructureSectorOptions(STRUCTURE_SCREEN_DATA.sectors || []);
  }
  if (typeof window.refreshDailyMenuShareLang === "function") window.refreshDailyMenuShareLang();
}
/* Nasdaq 的英文名常是完整掛牌名稱（"… American Depositary Shares (each representing …)"、
   "… Class A Common Stock"），放進表格會把整欄撐到上千 px。顯示時去掉股份類別與存託憑證尾巴。 */
function shortCoName(n){
  if(!n) return n;
  const cut=String(n).replace(/\s*\(.*$/,"")
    .replace(/\s+(American Depositary (Shares|Receipts?)|ADSs?|Sponsored ADR|ADR)\b.*$/i,"")
    .replace(/\s+(Class [A-Z] )?(Common|Ordinary|Capital) (Stock|Shares)\b.*$/i,"")
    .replace(/\s+(Registered|Subordinate Voting|Voting) Shares\b.*$/i,"")
    .replace(/[\s,]+$/,"");
  return cut || n;
}
function coName(s){ return LANG === "zh" ? (s.name_zh || shortCoName(s.name)) : shortCoName(s.name); }
function coSector(s){ return LANG === "zh" ? (s.sector_zh || s.sector) : s.sector; }
function sectorKey(s){ return s.sector; }        /* 篩選一律用英文原值當 key，避免對不上 */

function toggleLang(){
    LANG = (LANG === "zh") ? "en" : "zh";
    localStorage.setItem("us_lang", LANG);
    /* 網址跟著語言改（不重新載入）。使用者複製網址分享時，對方才會看到同一種語言，
       也讓網址與 canonical／hreflang 說的是同一件事。 */
    try {
      const u = new URL(location.href);
      if (LANG === "en") u.searchParams.set("lang", "en");
      else u.searchParams.delete("lang");
      history.replaceState(null, "", u.pathname + u.search + u.hash);
    } catch(_){}
    applyLang();
    if (typeof setupScreenTool === "function"){ setupScreenTool("1"); setupScreenTool("3"); }
    document.querySelectorAll(".tw-month").forEach(el => {
      el.textContent = twMonth(parseInt(el.dataset.month, 10));
    });
    if (lastRows.length) render({rows:lastRows, as_of:lastMeta.as_of,
        ma_name_zh:lastMeta.ma_name_zh, ma_name:lastMeta.ma_name});
    if (lastRows3.length) render3({rows:lastRows3, as_of:lastMeta3.as_of, band:lastMeta3.band,
        ma_name_zh:lastMeta3.ma_name_zh, ma_name:lastMeta3.ma_name});
    if (lastProHigh) renderProHigh(lastProHigh);
    if (lastProRs) renderProRs(lastProRs);
    if (typeof IND_DATA !== "undefined" && IND_DATA) renderIndustries();
    if (typeof BEAT_DATA !== "undefined" && BEAT_DATA) beatRender();
    if (typeof DATA_HEALTH !== "undefined" && DATA_HEALTH) renderDataQuality();
    if (typeof loadHomeIndustryBrief === "function") loadHomeIndustryBrief();
    if (typeof drawHomeIndex === "function") {
      const active=document.querySelector('.market-periods button.on');
      drawHomeIndex(Number(active?.dataset.days||756));
    }
    if (typeof drawLiquidityChart === "function" && document.querySelector(".liquidity-fold")?.open) drawLiquidityChart();
}

/* ---- 側邊選單 ---- */
const sidebar = $("#sidebar"), overlay = $("#overlay");
overlay.onclick = () => { sidebar.classList.remove("open"); overlay.classList.remove("show"); };
if ($("#menuCloseBtn")) $("#menuCloseBtn").onclick = () => {
  sidebar.classList.remove("open"); overlay.classList.remove("show");
};
/* 桌面側欄「更多」：不用原生 details，直接切換 class，避免桌面瀏覽器事件衝突。 */
document.querySelectorAll("#sidebar .nav-more-toggle").forEach(btn => {
  btn.addEventListener("click", e => {
    e.preventDefault(); e.stopPropagation();
    const more=btn.closest(".nav-more"), open=!more.classList.contains("open");
    more.classList.toggle("open",open); btn.setAttribute("aria-expanded",String(open));
  });
});
if ($("#menuThemeBtn")) $("#menuThemeBtn").addEventListener("click", e => {
  e.preventDefault(); e.stopPropagation();
  sidebar.classList.remove("open"); overlay.classList.remove("show");
  openThemePicker();
});
if ($("#menuLangBtn")) $("#menuLangBtn").addEventListener("click", e => {
  e.preventDefault(); e.stopPropagation();
  toggleLang();
});
document.querySelectorAll(".navitem").forEach(i => i.onclick = () => {
  if (i.classList.contains("menu-action")) return;
  sidebar.classList.remove("open"); overlay.classList.remove("show");
});

/* ---- 美股開盤狀態（美東時間 9:30–16:00，週一至週五）---- */
(function(){
  function tick(){
    const el = $("#bstatus"); if (!el) return;
    const t = new Date(new Date().toLocaleString("en-US", {timeZone:"America/New_York"}));
    const wd = t.getDay(), mins = t.getHours()*60 + t.getMinutes();
    const open = wd >= 1 && wd <= 5 && mins >= 9*60+30 && mins < 16*60;
    el.classList.toggle("closed", !open);
    $("#bstat").textContent = open ? "OPEN" : "CLOSED";
    $("#bdate").textContent = t.toLocaleDateString("en-US",
      {month:"short", day:"numeric"}) + " 美東 " +
      String(t.getHours()).padStart(2,"0") + ":" + String(t.getMinutes()).padStart(2,"0");
  }
  tick(); setInterval(tick, 30000);
})();

/* ---- 沖泡中彈窗 ---- */
function brewOpen(msg){
  $("#bmMsg").textContent = msg || "準備中…";
  $("#bmBarWrap").style.display = "none";
  $("#bmPct").style.display = "none";
  $("#brewModal").classList.add("show");
  document.body.style.overflow = "hidden";
}
function brewProgress(pct, msg){
  if (msg) $("#bmMsg").textContent = msg;
  if (pct == null) return;
  $("#bmBarWrap").style.display = "";
  $("#bmPct").style.display = "";
  $("#bmBar").style.width = pct + "%";
  $("#bmPct").textContent = pct + "%";
}
function brewClose(){
  $("#brewModal").classList.remove("show");
  document.body.style.overflow = "";
}

/* 連線憑證過期時自動重新整理一次。
   會發生在：伺服器重啟換了密鑰，或分頁開太久（token 24 小時到期）。
   用 sessionStorage 記錄避免無限重整 —— 如果重整後還是失敗，就顯示訊息讓人知道。 */
function retryOnStaleToken(j){
  if (!j || !/憑證|token/i.test(j.error || "")) return false;
  if (sessionStorage.getItem("tokenRetry")) {
    sessionStorage.removeItem("tokenRetry");
    return false;                       /* 已經重整過還是不行 → 讓錯誤顯示出來 */
  }
  sessionStorage.setItem("tokenRetry", "1");
  location.reload();
  return true;
}

function val(name){
  const el = document.querySelector(`input[name=${name}]:checked`);
  return el ? el.value : "";
}
document.querySelectorAll("input[name=days]").forEach(r =>
  r.onchange = () => { const m = $("#modeCard"); if (m) m.style.display = val("days") === "3" ? "" : "none"; });

/* ---- 篩選條件儲存與目前結果 CSV ----
   只存在這台裝置；CSV 直接讀表格 DOM，因此會保留目前下拉篩選與排序。 */
const SCREEN_PRESET_KEY = 'us-screen-presets-v1';
const SCREEN_FIELDS = {
  '1': {names:['universe','days','mode','ma','direction','align'], checks:['epsHalves1','valuation1','showEpsYoy1','showRevYoy1','structureHistory1']},
  '3': {names:['universe3','ma3','align3'], checks:['epsHalves3','valuation3','showEpsYoy3','showRevYoy3','structureHistory3']}
};
function screenPresetsRead(){try{return JSON.parse(localStorage.getItem(SCREEN_PRESET_KEY)||'[]')||[]}catch(e){return []}}
function screenPresetsWrite(rows){try{localStorage.setItem(SCREEN_PRESET_KEY,JSON.stringify(rows.slice(-20)))}catch(e){}}
function screenEsc(s){return String(s||'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function screenToolStatus(slot,msg){const el=$('#screenToolStatus'+slot);if(el){el.textContent=msg;setTimeout(()=>{if(el.textContent===msg)el.textContent=''},2600)}}
function screenToolOptions(slot,selected){
  const rows=screenPresetsRead().filter(x=>String(x.slot)===String(slot));
  return '<option value="">'+t('screen.saved','已儲存條件')+'</option>'+rows.map(x=>'<option value="'+screenEsc(x.id)+'"'+(String(x.id)===String(selected)?' selected':'')+'>'+screenEsc(x.name)+'</option>').join('');
}
function refreshScreenTool(slot,selected){const sel=$('#screenSaved'+slot);if(sel)sel.innerHTML=screenToolOptions(slot,selected)}
function readScreenPreset(slot){
  const cfg=SCREEN_FIELDS[slot],values={},checks={};
  cfg.names.forEach(n=>values[n]=val(n));
  cfg.checks.forEach(id=>checks[id]=!!($('#'+id)&&$('#'+id).checked));
  return {values,checks};
}
function setScreenPreset(slot,preset){
  const cfg=SCREEN_FIELDS[slot];
  cfg.names.forEach(n=>{
    const wanted=String((preset.values||{})[n]||'');
    document.querySelectorAll('input[name="'+n+'"]').forEach(el=>{el.checked=el.value===wanted});
  });
  cfg.checks.forEach(id=>{if($('#'+id))$('#'+id).checked=!!(preset.checks||{})[id]});
  const changed=document.querySelector('#p'+slot+' input');
  if(changed)changed.dispatchEvent(new Event('change',{bubbles:true}));
  const mode=$('#modeCard');if(slot==='1'&&mode)mode.style.display=val('days')==='3'?'':'none';
  if(typeof screenSummary==='function'&&slot==='1')screenSummary();
}
function saveScreenPreset(slot){
  const input=$('#screenSaveName'+slot);
  let rows=screenPresetsRead(),name=(input.value||'').trim();
  if(!name)name=(LANG==='en'?'Preset ':'條件 ')+(rows.filter(x=>String(x.slot)===String(slot)).length+1);
  name=name.slice(0,40);
  const old=rows.find(x=>String(x.slot)===String(slot)&&x.name===name);
  const item=Object.assign({id:old?old.id:(Date.now().toString(36)+Math.random().toString(36).slice(2,6)),slot,name},readScreenPreset(slot));
  rows=rows.filter(x=>x.id!==item.id);rows.push(item);screenPresetsWrite(rows);
  input.value=name;refreshScreenTool(slot,item.id);screenToolStatus(slot,t('screen.savedOk','✓ 已儲存在本裝置'));
}
function applyScreenPreset(slot){
  const id=$('#screenSaved'+slot).value,p=screenPresetsRead().find(x=>String(x.id)===String(id));
  if(!p){screenToolStatus(slot,t('screen.noPreset','請先選擇已儲存條件'));return}
  setScreenPreset(slot,p);$('#screenSaveName'+slot).value=p.name;screenToolStatus(slot,t('screen.appliedOk','✓ 已套用條件'));
}
function deleteScreenPreset(slot){
  const id=$('#screenSaved'+slot).value;if(!id){screenToolStatus(slot,t('screen.noPreset','請先選擇已儲存條件'));return}
  screenPresetsWrite(screenPresetsRead().filter(x=>String(x.id)!==String(id)));refreshScreenTool(slot,'');screenToolStatus(slot,t('screen.deletedOk','已刪除條件'));
}
function csvCell(v){return '"'+String(v==null?'':v).replace(/"/g,'""')+'"'}
function exportScreenCsv(slot){
  const table=document.querySelector('#result'+slot+' .res-wide table');
  const bodies=table?Array.from(table.tBodies).filter(tb=>tb.style.display!=='none'):[];
  const rows=bodies.map(tb=>tb.querySelector('tr.res-main')||tb.rows[0]).filter(Boolean);
  if(!table||!rows.length){screenToolStatus(slot,t('screen.noResult','請先執行篩選，再匯出結果'));return}
  const clean=s=>String(s||'').replace(/↕/g,'').replace(/\s+/g,' ').trim();
  const lines=[Array.from(table.tHead.rows[0].cells).map(c=>csvCell(clean(c.innerText))).join(',')];
  rows.forEach(r=>lines.push(Array.from(r.cells).map(c=>csvCell(clean(c.innerText))).join(',')));
  const blob=new Blob(['\ufeff'+lines.join('\r\n')],{type:'text/csv;charset=utf-8'});
  const url=URL.createObjectURL(blob),a=document.createElement('a');
  a.href=url;a.download=(LANG==='en'?'us-stocks_':'美股_')+(slot==='1'?(LANG==='en'?'strong_':'強勢股_'):(LANG==='en'?'pullback_':'標股拉回_'))+new Date().toISOString().slice(0,10)+'.csv';
  document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  screenToolStatus(slot,t('screen.exported','✓ 已匯出 CSV')+'（'+rows.length+'）');
}
function setupScreenTool(slot){
  const box=$('#screenTools'+slot);if(!box)return;
  box.innerHTML='<input id="screenSaveName'+slot+'" maxlength="40" placeholder="'+screenEsc(t('screen.saveName','自訂策略名'))+'">'
    +'<button type="button" id="screenSave'+slot+'">'+t('screen.save','儲存')+'</button>'
    +'<select id="screenSaved'+slot+'">'+screenToolOptions(slot,'')+'</select>'
    +'<button type="button" id="screenApply'+slot+'">'+t('screen.apply','套用')+'</button>'
    +'<button type="button" id="screenDelete'+slot+'">'+t('screen.delete','刪除')+'</button>'
    +'<button type="button" class="export" id="screenExport'+slot+'">'+t('screen.export','匯出 CSV')+'</button>'
    +'<span class="screen-tools-status" id="screenToolStatus'+slot+'"></span>';
  $('#screenSave'+slot).onclick=()=>saveScreenPreset(slot);$('#screenApply'+slot).onclick=()=>applyScreenPreset(slot);
  $('#screenDelete'+slot).onclick=()=>deleteScreenPreset(slot);$('#screenExport'+slot).onclick=()=>exportScreenCsv(slot);
}
setupScreenTool('1');setupScreenTool('3');
/* ---- 篩選 ---- */
const ALIGN_ZH = {
  strict_bull:"嚴格多頭", loose_bull:"寬鬆多頭", squeeze:"均線糾結",
  loose_bear:"寬鬆空頭", strict_bear:"嚴格空頭", none:"無序"
};
function alignName(k){ return t("al." + k, ALIGN_ZH[k] || k); }
function nhName(k){ return t("nh." + k, NH_LABEL[k] || k); }
function yoyName(k){ return t("yoy." + k, YOY_LABEL[k] || k); }
let lastRows = [], lastMeta = {};

if ($("#go1")) $("#go1").onclick = () => {
  const params = {
    universe_n: parseInt(val("universe"), 10),
    ma: parseInt(val("ma"), 10),
    direction: val("direction"),
    days: parseInt(val("days"), 10),
    match: val("mode") || "any",
    align: val("align"),
    home_cache: new URLSearchParams(location.search).get("view") === "results",
    eps_halves: !!($("#epsHalves1") && $("#epsHalves1").checked),
    valuation: !!($("#valuation1") && $("#valuation1").checked),
    structure_history: !!($("#structureHistory1") && $("#structureHistory1").checked)
  };
  $("#go1").disabled = true;
  $("#result1").innerHTML = "";
  $("#status1").textContent = "";
  brewOpen(t("st.send","送出篩選條件…"));
  fetch("/api/screen", {
    method:"POST", headers:{"Content-Type":"application/json","X-App-Token":APP_TOKEN},
    body: JSON.stringify(params)
  }).then(r => r.json()).then(j => {
    if (!j.job){
      brewClose(); $("#go1").disabled = false;
      if (retryOnStaleToken(j)) return;
      $("#status1").textContent = j.error || t("st.nojob","無法建立工作"); return; }
    poll(j.job);
  }).catch(e => { brewClose(); $("#go1").disabled = false;
    $("#status1").textContent = t("st.conn","連線失敗：") + e; });
};

if (new URLSearchParams(location.search).get("view") === "results") {
  $("#p1")?.classList.add("results-only");
  setTimeout(() => $("#go1")?.click(), 0);
}

function poll(id){
  fetch("/api/job/" + id).then(r => r.json()).then(j => {
    if (!j.done){
      brewProgress(j.progress, j.status);
      setTimeout(() => poll(id), 900);
      return;
    }
    brewClose();
    $("#go1").disabled = false;
    sessionStorage.removeItem("tokenRetry");
    if (j.error){ $("#status1").textContent = t("st.failed","篩選失敗：") + j.error; return; }
    render(j.result);
  }).catch(e => { brewClose(); $("#go1").disabled = false;
    $("#status1").textContent = t("st.lost","連線中斷：") + e; });
}

function rfGroup(label, controlHtml){
  return "<span class='rfgroup'><span class='rflabel'>" + label + "</span>" + controlHtml + "</span>";
}
function structureHasValue(s){
  const d=s&&s.structure;
  return !!(d && typeof d==="object" && Object.keys(d).length);
}
function structureColumnWanted(rows, optedIn){
  if(optedIn===false)return false;
  return (rows||[]).some(structureHasValue);
}
function industryRankLabel(index, median){
  const n=Number(median), rank=index+1, positive=Number.isFinite(n)&&n>0;
  if(LANG==="en"){
    if(!positive) return "#"+rank;
    return index===0?"Strongest recently":("Strong "+rank);
  }
  if(!positive) return "第"+rank;
  return index===0?"近期最強":("強勢 "+rank);
}
function render(res){
  lastRows = res.rows || [];
  lastMeta = {as_of: res.as_of, ma_name_zh: res.ma_name_zh, ma_name: res.ma_name};
  const showAlign = val("align") === "none";
  const showQ = hasQuote(res.quote);
  const showHalves = !!($("#epsHalves1") && $("#epsHalves1").checked);
  const showValuation = !!($("#valuation1") && $("#valuation1").checked);
  const showEpsYoy = !!($("#showEpsYoy1") && $("#showEpsYoy1").checked);
  const showRevYoy = !!($("#showRevYoy1") && $("#showRevYoy1").checked);
  const showStructure = structureColumnWanted(lastRows, !!($("#structureHistory1") && $("#structureHistory1").checked));
  const per = lastRows.find(r => r.period);
  $("#status1").innerHTML = t("st.asof","資料日期") + " " + (res.as_of || "—")
    + (per ? "｜" + t("st.quarter","財報季") + " " + per.period : "")
    + "｜" + (LANG === "zh" ? res.ma_name_zh : res.ma_name)
    + "（" + (val("direction") === "above" ? t("st.above","站上") : t("st.below","跌破")) + "）"
    + "｜" + t("st.match","符合") + " <span class=\"count\">" + lastRows.length + "</span> "
    + t("st.unit","檔") + quoteNote(res.quote);
  if (!lastRows.length){ $("#result1").innerHTML = "<div class='status'>" + t("st.none","沒有符合條件的股票。") + "</div>"; return; }

  let h = "";
  {
    const c = {}, label = {};
    lastRows.forEach(s => {
      const k = sectorKey(s);
      c[k] = (c[k] || 0) + 1;
      label[k] = coSector(s);
    });
    const names = Object.keys(c).sort((a,b) => c[b] - c[a]);
    const extra = bucketSelect("epsFilter", t("flt.eps","季EPS年增"), lastRows, r => yoyBucket(r.eps_yoy), YOY_LABEL, "applyFilter()")
       + (showAlign ? alignSelect("alignFilter", lastRows, "applyFilter()") : "")
       + nhSelect("nhFilter", lastRows, "applyFilter()");
    h += "<div class='resfilter'><div class='resfilter-primary'>" + rfGroup(t("flt.sector","產業"), "<select id='secFilter' onchange='applyFilter()'>"
       + "<option value=''>" + t("flt.allSector","全部產業") + "（" + lastRows.length + "）</option>"
       + names.map(n => "<option value=\"" + n + "\">" + label[n] + "（" + c[n] + "）</option>").join("")
       + "</select>")
       + momentumControls("momentumFilter","sortFilter","applyFilter","tb1","cd1")
       + "</div>"
       + (extra ? "<details class='resfilter-more'><summary>" + t("flt.more","更多條件") + "</summary><div class='resfilter-more-body'>" + extra + "</div></details>" : "")
       + "</div>";
  }
  const ctx = whyCtx(lastRows, screenWhyText());
  h += "<div class='res-cafe'><div class='tblwrap res-wide'><table id='tb1'><thead><tr>"
     + "<th>" + t("th.company","公司") + "</th>"
     + "<th class='sort-th' onclick=\"toggleUsSort('tb1','cd1','ret20','sortFilter')\">" + t("th.ret20","20日累積漲幅") + " ↕</th>"
     + "<th class='sort-th' onclick=\"toggleUsSort('tb1','cd1','ret60','sortFilter')\">" + t("th.ret60","60日累積漲幅") + " ↕</th>"
     + "<th>" + t("th.why","為什麼入選") + "</th></tr></thead>"
     + rowsHtml(lastRows, showAlign, showQ, showHalves, showValuation, showStructure, showEpsYoy, showRevYoy, ctx)
     + "</table></div>";
  h += "<div id='cd1'>" + cardsHtml(lastRows, showAlign, t("th.hit","符合日期"), showQ, showHalves, showValuation, showStructure, showEpsYoy, showRevYoy, ctx) + "</div></div>";
  $("#result1").innerHTML = h;
  if(showStructure)setupStructureCharts($("#result1"));
}

/* ---- 創新高（與後端 NH_TIERS / NH_LABEL 對應）---- */
const NH_LABEL = {"5y": "5年新高", "3y": "3年新高", "2y": "2年新高", "1y": "1年新高",
                  "6m": "半年新高", "3m": "3個月新高"};
const NH_ORDER = ["5y", "3y", "2y", "1y", "6m", "3m"];
function fmtNH(v){
  if (!v) return "—";
  return "<b style='color:var(--caramel-2)'>" + nhName(v) + "</b>";
}

/* ---- 年增率級距（與後端 yoy_bucket 對應）---- */
const YOY_LABEL = {neg:"負成長", lo:"0～20%", mid:"20～50%", hi:"50% 以上"};
function yoyBucket(v){
  if (v == null) return null;
  return v < 0 ? "neg" : (v < 20 ? "lo" : (v < 50 ? "mid" : "hi"));
}

/* 均線排列下拉。只在「均線排列條件＝不限」時才出現 ——
   若使用者已經指定了排列，結果全都是同一種，再放一個選單沒有意義。
   選項依實際結果動態產生，排序固定為 多頭 → 糾結 → 空頭 → 無序。 */
const ALIGN_ORDER = ["strict_bull", "loose_bull", "squeeze", "loose_bear", "strict_bear", "none"];
function alignSelect(id, rows, handler){
  const c = {};
  rows.forEach(r => { c[r.align] = (c[r.align] || 0) + 1; });
  const keys = ALIGN_ORDER.filter(k => c[k]);
  if (keys.length <= 1) return "";          /* 只有一種就不必篩 */
  return rfGroup(t("flt.align","均線排列"), "<select id='" + id
       + "' onchange='" + handler + "'><option value=''>" + t("flt.any","不限")
       + "（" + rows.length + "）</option>"
       + keys.map(k => "<option value='" + k + "'>" + alignName(k)
                     + "（" + c[k] + "）</option>").join("")
       + "</select>");
}

/* 創新高下拉。選「1年新高」時只顯示創 1 年新高的；
   另外提供「有創新高」把三種級距一起看。 */
function nhSelect(id, rows, handler){
  const c = {};
  rows.forEach(r => { if (r.new_high) c[r.new_high] = (c[r.new_high] || 0) + 1; });
  const keys = NH_ORDER.filter(k => c[k]);
  if (!keys.length) return "";
  const any = keys.reduce((a, k) => a + c[k], 0);
  return rfGroup(t("flt.nh","創新高"), "<select id='" + id
       + "' onchange='" + handler + "'><option value=''>" + t("flt.any","不限")
       + "（" + rows.length + "）</option>"
       + "<option value='any'>" + t("flt.hasNH","有創新高") + "（" + any + "）</option>"
       + keys.map(k => "<option value='" + k + "'>" + nhName(k)
                     + "（" + c[k] + "）</option>").join("")
       + "</select>");
}

/* 產生一個級距下拉；該欄全部沒資料時回空字串（不要放一個沒用的選單） */
function bucketSelect(id, label, rows, fn, labels, handler){
  const c = {};
  rows.forEach(r => { const b = fn(r); if (b) c[b] = (c[b] || 0) + 1; });
  const keys = Object.keys(labels).filter(k => c[k]);
  if (!keys.length) return "";
  return rfGroup(label, "<select id='" + id
       + "' onchange='" + handler + "'><option value=''>" + t("flt.any","不限") + "</option>"
       + keys.map(k => "<option value='" + k + "'>" + yoyName(k) + "（" + c[k] + "）</option>").join("")
       + "</select>");
}

/* ---- 現價 ----
   資料來自另一個端點（/quote/info），與收盤價是兩條獨立的路。
   均線與創新高一律用收盤價算，這裡只是把「隔夜跳空」變成看得見的資訊。
   抓不到現價的個股顯示「—」，不影響其他欄位。 */
const GAP_WARN = 3.0;                    /* 差幅超過這個百分比就標紅提醒 */
function fmtLast(s){
  return (s.last == null) ? "—" : s.last.toFixed(2);
}
function fmtLastPct(s){
  if (s.last_pct == null) return "—";
  const big = Math.abs(s.last_pct) >= GAP_WARN;
  return "<span class='" + (s.last_pct >= 0 ? "pos" : "neg") + "'>"
       + (s.last_pct >= 0 ? "+" : "") + s.last_pct.toFixed(2) + "%"
       + (big ? " ⚠️" : "") + "</span>";
}
/* 報價狀態：讓使用者一眼知道這個價格是什麼時候、哪個時段的。
   不標「延遲」——實測 isRealTime=True，標錯反而誤導。 */
function quoteNote(q){
  if (q && q.open === false) return "｜" + t("q.closed","美股休市中，顯示收盤價");
  if (!q || !q.ts) return "";
  const kind = {regular:  t("q.regular","盤中"),
                extended: t("q.extended","盤前／盤後"),
                close:    t("q.close","已收盤")}[q.kind] || "";
  return "｜" + t("q.last","現價") + " " + kind + " " + q.ts;
}
/* 休市時整組現價欄位都不要出現 —— 全是「—」的兩欄只是白佔寬度。
   ⚠️ 表頭、資料列、卡片三個地方都吃這個旗標，改的時候要一起改。 */
function hasQuote(q){ return !!(q && q.ts); }

/* 基本面欄位的顯示：抓不到就顯示「—」，不要留空白讓人以為壞掉 */
function fmtYoY(v){ return (v == null) ? "—" : (v >= 0 ? "+" : "") + v.toFixed(1) + "%"; }
function yoyCls(v){ return (v == null) ? "" : (v >= 0 ? "pos" : "neg"); }
function momentumKey(ret20,ret60){
  if(ret20==null||ret60==null)return "";
  if(ret20>0&&ret60>0)return "strong";
  if(ret20<=0&&ret60>0)return "consolidate";
  if(ret20>0&&ret60<=0)return "recovery";
  return "weak";
}
function momentumName(key){
  const zh={strong:"短中期同步強勢",consolidate:"中期強勢・短線整理",recovery:"低檔開始復甦",weak:"短中期同步偏弱"};
  return t("strength."+key,zh[key]||"—");
}
function momentumBadge(ret20,ret60,commonKey){const key=momentumKey(ret20,ret60);if(!key||(commonKey&&key===commonKey))return "";return `<span class="momentum-badge ${key}">${momentumName(key)}</span>`;}
function commonPick(rows,pick){
  if(!rows||!rows.length)return "";
  const c={};rows.forEach(s=>{const k=pick(s);if(k)c[k]=(c[k]||0)+1;});
  let top="",n=0;Object.keys(c).forEach(k=>{if(c[k]>n){n=c[k];top=k;}});
  return (n/rows.length)>=0.7?top:"";
}
function momentumCommonKey(rows){return commonPick(rows,s=>momentumKey(s.ret20,s.ret60));}
function whySelected(s,ctx){
  ctx=ctx||{};
  const bits=[];
  const high=s.new_high?nhName(s.new_high):"";
  if(high && high!==ctx.commonHigh) bits.push(high);
  const d=s.structure, st=!d?"":d.matched?"matched":d.stage==="near"||(d.prior_high!=null&&!d.matched)?"near":"";
  if((st==="matched"||st==="near") && st!==ctx.commonStructure) bits.push(st==="matched"?(LANG==="en"?"Structure match":"結構符合"):(LANG==="en"?"Nearly complete":"結構接近完成"));
  const mk=momentumKey(s.ret20,s.ret60);
  if(mk && mk!==ctx.commonMomentum) bits.push(momentumName(mk));
  if(!bits.length) bits.push(ctx.screenWhy||t("why.screen","符合目前條件"));
  return bits.join(" · ");
}
function screenWhyText(){
  const ma={10:"10MA",20:"20MA",50:"50MA",150:"150MA"};
  return (val("direction")==="above"?(LANG==="en"?"Above ":"站上"):(LANG==="en"?"Below ":"跌破"))+(ma[val("ma")]||"")+" · "+alignName(val("align"));
}
function pullbackWhyText(){
  const ma={10:"10MA",20:"20MA",50:"50MA",150:"150MA"};
  return (LANG==="en"?"Close back to ":"收盤回到")+(ma[val("ma3")]||"")+" ±3%";
}
function whyCtx(rows,screenWhy){
  return {
    screenWhy,
    commonMomentum: momentumCommonKey(rows),
    commonHigh: commonPick(rows,s=>s.new_high?nhName(s.new_high):""),
    commonStructure: commonPick(rows,s=>{const d=s.structure; if(!d)return ""; if(d.matched)return "matched"; if(d.prior_high!=null)return "near"; return "";})
  };
}
/* JS 組出來的網址不會被閘道改寫加上 /us；根目錄 /stock 會 301 到台股，必須自己帶市場前綴。 */
const MARKET_BASE=(location.pathname.match(/^\/(tw|us)(?=\/|$)/)||[""])[0];
function stockDetailHref(s){return MARKET_BASE+"/stock?code="+encodeURIComponent(s.symbol);}
function companyCell(s){return `<a class="res-co" href="${stockDetailHref(s)}"><b>${s.symbol}</b><span>${coName(s)}</span></a>`;}
function toggleResDetail(btn){
  const tb=btn.closest("tbody"); if(!tb) return;
  const open=tb.classList.toggle("is-open");
  const det=tb.querySelector(".res-detail");
  if(det) det.hidden=!open;
  btn.setAttribute("aria-expanded", open?"true":"false");
}
function momentumPass(mode,ret20,ret60){
  if(!mode)return true;if(ret20==null||ret60==null)return false;
  if(mode==="both_pos")return ret20>0&&ret60>0;
  if(mode==="ret20_pos")return ret20>0;
  if(mode==="ret20_5")return ret20>5;
  if(mode==="ret60_10")return ret60>10;
  return momentumKey(ret20,ret60)===mode;
}
function momentumControls(momentId,sortId,filterFn,tbId,cdId){
  return rfGroup(t("flt.momentum","近期漲幅"), `<select id="${momentId}" onchange="${filterFn}()"><option value="">${t("flt.any","不限")}</option><option value="both_pos">${t("flt.bothPos","20日、60日同步上漲")}</option><option value="ret20_pos">${t("flt.ret20Pos","20日漲幅大於 0%")}</option><option value="ret20_5">${t("flt.ret20Five","20日漲幅大於 5%")}</option><option value="ret60_10">${t("flt.ret60Ten","60日漲幅大於 10%")}</option><option value="recovery">${t("flt.recovery","20日轉強、60日仍偏弱")}</option><option value="consolidate">${t("flt.consolidate","60日偏強、20日整理")}</option><option value="weak">${t("flt.weak","20日、60日同步偏弱")}</option></select>`)
    + rfGroup(t("flt.sort","排序"), `<select id="${sortId}" onchange="sortUsResult('${tbId}','${cdId}',this.value);${filterFn}()"><option value="default">${t("flt.defaultSort","預設排序")}</option><option value="ret20_desc">${t("flt.ret20Desc","20日：高至低")}</option><option value="ret20_asc">${t("flt.ret20Asc","20日：低至高")}</option><option value="ret60_desc">${t("flt.ret60Desc","60日：高至低")}</option><option value="ret60_asc">${t("flt.ret60Asc","60日：低至高")}</option></select>`);
}
function sortUsResult(tbId,cdId,value){
  const rows=tbId==="tb1"?lastRows:lastRows3,parts=(value||"default").split("_"),key=parts[0],dir=parts[1]||"asc";
  [["#"+tbId,"tbody.res-pair"],["#"+cdId+" .res-cards",".scard"]].forEach(pair=>{
    const parent=document.querySelector(pair[0]);if(!parent)return;
    const nodes=Array.from(parent.querySelectorAll(":scope > "+pair[1]));
    nodes.sort((a,b)=>{const ai=Number(a.dataset.i),bi=Number(b.dataset.i);if(key==="default")return ai-bi;const av=rows[ai]?.[key],bv=rows[bi]?.[key];return (dir==="desc"?bv-av:av-bv)||(ai-bi);});
    nodes.forEach(el=>parent.appendChild(el));
  });
}
function toggleUsSort(tbId,cdId,key,selectId){
  const sel=$("#"+selectId);if(!sel)return;sel.value=sel.value===key+"_desc"?key+"_asc":key+"_desc";sortUsResult(tbId,cdId,sel.value);(tbId==="tb1"?applyFilter:applyFilter3)();
}
function epsHalfPanel(s,show){
  if(!show || !s.eps_halves || !s.eps_halves.length) return "";
  const cells=s.eps_halves.slice(0,4).map(x=>`<span>${x.label}<b>${x.value==null?"—":Number(x.value).toFixed(2)}</b></span>`).join("");
  return `<details class="eps-half"><summary>${LANG==="en"?"2-year H1 / H2 EPS":"近兩年 H1／H2 EPS"}</summary><div class="eps-half-grid">${cells}</div></details>`;
}

const STRUCTURE_PATTERN_EN={"多重底":"Multiple bottom","VCP 波動收縮":"VCP contraction","U 型底":"U-shaped base","杯柄":"Cup with handle","長期橫盤":"Long base"};
function structurePatternName(v){return LANG==="en"?(STRUCTURE_PATTERN_EN[v]||v):v}
function structureNumber(v,prefix="",suffix=""){return v==null?"—":prefix+Number(v).toLocaleString(undefined,{maximumFractionDigits:1})+suffix}
function structurePanel(s){
  const d=s&&s.structure;if(!d)return "";
  const cycles=d.structure_cycles||[],matchCount=d.match_count==null?cycles.filter(x=>x.status==="matched").length:Number(d.match_count),activeCycle=cycles.length?cycles[cycles.length-1]:null;
  const activeLabel=!activeCycle?"":activeCycle.status==="matched"?(LANG==="en"?"matched":"符合"):activeCycle.status==="near"?(LANG==="en"?"nearly complete":"接近完成"):activeCycle.status==="developing"?(LANG==="en"?"developing":"發展中"):(LANG==="en"?"resetting":"整理中");
  const summary=!d.available?(LANG==="en"?"Unavailable":"無法回溯")
    :d.matched?(cycles.length>1&&activeCycle&&activeCycle.status!=="matched"
      ?(LANG==="en"?`✓ ${matchCount} confirmed · cycle ${cycles.length} ${activeLabel}`:`✓ 已確認 ${matchCount} 次・第 ${cycles.length} 輪${activeLabel}`)
      :(matchCount>1?(LANG==="en"?`✓ Structure match · ${matchCount} confirmations`:`✓ 結構符合・累計 ${matchCount} 次`):(LANG==="en"?"✓ Structure match":"✓ 結構符合")))
    :d.stage==="developing"?(LANG==="en"?"Structure developing":"結構發展中")
    :(d.prior_high!=null?(LANG==="en"?"Structure nearly complete":"結構接近完成"):(LANG==="en"?"Not formed":"未形成"));
  const summaryClass=!d.available?"":d.matched?"structure-hit":d.stage==="developing"?"structure-developing":d.prior_high!=null?"structure-near":"structure-miss";
  const reasonText=!d.reason?"":LANG==="en"
    ?(!d.available?"Long-term prices are unavailable or contain a suspected split discontinuity.":d.prior_high==null?"The 20% drawdown, three-month base and return to 80% of the prior high were not all found.":d.stage==="developing"?"Price is at 80–90% of the prior high: developing, but not yet nearly complete.":"Price is at 90–98% of the prior high, but has not yet combined 98% proximity with over 30% momentum.")
    :d.reason;
  const reason=reasonText?`<div class="structure-reason">${screenEsc(reasonText)}</div>`:"";
  if(!d.available)return `<details class="structure-details"><summary>${summary}</summary><div class="structure-panel">${reason}</div></details>`;
  const tags=(d.pattern_labels||[]).map(x=>`<span>${screenEsc(structurePatternName(x))}</span>`).join("");
  const gain=structureNumber(d.recent_gain_pct,d.recent_gain_pct>0?"+":"","%");
  const post=structureNumber(d.post_breakout_gain_pct,d.post_breakout_gain_pct>0?"+":"","%");
  const metrics=d.prior_high!=null?`<div class="structure-metrics">
    <div class="structure-metric"><small>${LANG==="en"?"Recent gain":"近期漲幅"} · ${d.recent_period_days}${LANG==="en"?"D":"日"}</small><b>${gain}</b></div>
    <div class="structure-metric"><small>${LANG==="en"?"Prior high":"前期高點"} · ${d.prior_high_date||""}</small><b>${structureNumber(d.prior_high,"$")}</b></div>
    <div class="structure-metric"><small>${LANG==="en"?"Max drawdown":"最大跌幅"} · ${d.trough_date||""}</small><b>${structureNumber(d.max_drawdown_pct,"","%")}</b></div>
    <div class="structure-metric"><small>${LANG==="en"?"Consolidation":"整理時間"}</small><b>${structureNumber(d.consolidation_months,"",LANG==="en"?" months":" 個月")}</b></div>
    <div class="structure-metric"><small>${LANG==="en"?"First developing":"首次發展中"}</small><b>${d.development_date||"—"}</b></div>
    <div class="structure-metric"><small>${LANG==="en"?"Earliest warning":"最早預警日"}</small><b>${d.early_warning_date||d.near_high_date||"—"}</b></div>
    <div class="structure-metric"><small>${LANG==="en"?"Confirmation":"確認日"}</small><b>${d.confirmation_date||(LANG==="en"?"Not yet":"尚未確認")}</b></div>
    <div class="structure-metric"><small>${LANG==="en"?"Developing lead":"發展中提前"}</small><b>${d.development_lead_days==null?"—":d.development_lead_days+(LANG==="en"?" days":" 天")}</b></div>
    <div class="structure-metric"><small>${LANG==="en"?"Progress to high":"距前高進度"}</small><b>${structureNumber(d.progress_to_prior_high_pct,"","%")}</b></div>
    <div class="structure-metric"><small>${LANG==="en"?"Early diagnostics":"早期診斷"}</small><b>${d.early_signal_score==null?"—":d.early_signal_score+" / "+d.early_signal_total}</b></div>
    <div class="structure-metric"><small>${LANG==="en"?"Breakout month":"突破時間"}</small><b>${d.breakout_date||(LANG==="en"?"Not yet":"尚未突破")}</b></div>
    <div class="structure-metric"><small>${LANG==="en"?"Vs prior high":"突破後漲幅"}</small><b>${post}</b></div>
  </div>`:`<div class="structure-metrics"><div class="structure-metric"><small>${LANG==="en"?"Best 1–3M gain":"近 1～3 月最大漲幅"}</small><b>${gain}</b></div><div class="structure-metric"><small>${LANG==="en"?"History available":"可回溯期間"}</small><b>${d.lookback_years||"—"} ${LANG==="en"?"years":"年"}</b></div></div>`;
  const cycleStatus=x=>x==="matched"?(LANG==="en"?"Confirmed":"已確認"):x==="near"?(LANG==="en"?"Nearly complete":"接近完成"):x==="developing"?(LANG==="en"?"Developing":"發展中"):(LANG==="en"?"Resetting":"整理中");
  const cyclesHtml=cycles.length?`<div class="structure-cycles"><div class="structure-cycles-head"><b>${LANG==="en"?"Structure cycle history":"結構週期紀錄"}</b><small>${LANG==="en"?`${matchCount} confirmed; a new high followed by a 20% pullback rearms tracking`:`已確認 ${matchCount} 次；新高後回落 20% 才重新武裝`}</small></div>${cycles.map(c=>`<div class="structure-cycle"><strong>${LANG==="en"?`Cycle ${c.cycle_no}`:`第 ${c.cycle_no} 輪`}<small class="structure-cycle-status ${c.status}">${cycleStatus(c.status)}</small></strong><span>${LANG==="en"?"Prior high":"前高"}<b>${structureNumber(c.prior_high,"$")}</b><small>${c.prior_high_date||"—"}</small></span><span>${LANG==="en"?"Trough / drawdown":"低點／跌幅"}<b>${structureNumber(c.trough,"$")} · ${structureNumber(c.max_drawdown_pct,"","%")}</b><small>${c.trough_date||"—"}</small></span><span>${LANG==="en"?"Developing":"發展中"}<b>${c.development_date||"—"}</b></span><span>${LANG==="en"?"Warning":"預警"}<b>${c.warning_date||"—"}</b></span><span>${LANG==="en"?"Confirmation":"確認"}<b>${c.confirmation_date||(LANG==="en"?"Tracking":"持續追蹤")}</b><small>${c.consolidation_sessions==null?"":c.consolidation_sessions+(LANG==="en"?" sessions":" 個交易日")}</small></span></div>`).join("")}<div class="structure-note">${LANG==="en"?"Repeat cycles require a post-confirmation high, a drawdown of at least 20%, at least 20 sessions, and a renewed 98% recovery with over 30% momentum. Consecutive qualifying days in the same cycle count only once.":"後續週期必須在前次確認後創下新波段高點、回落至少 20%、間隔至少 20 個交易日，再重新回到前高 98% 且具備超過 30% 動能；同一輪連續符合只記一次。"}</div></div>`:"";
  const encoded=encodeURIComponent(JSON.stringify(d.chart||[])),markers=encodeURIComponent(JSON.stringify(d.markers||{}));
  const chart=(d.chart||[]).length>1?`<div class="structure-chart-head"><span class="structure-chart-range"></span><span class="structure-chart-buttons"><button type="button" data-weeks="52">1Y</button><button type="button" data-weeks="156" class="on">3Y</button><button type="button" data-weeks="9999">5Y</button></span></div><div class="structure-chart" data-series="${encoded}" data-markers="${markers}" data-high="${d.prior_high==null?"":d.prior_high}"></div><div class="structure-chart-read"></div>`:"";
  const note=LANG==="en"?"Drag the line horizontally to pan; use the wheel or buttons to zoom. Weekly closing prices only. Pattern labels are heuristic outlines, not OHLCV confirmation.":"在折線圖上左右拖曳可平移；滾輪或 1Y／3Y／5Y 可縮放。圖為每週最後收盤價；型態標籤只是收盤輪廓候選，不是 OHLCV 確認。";
  return `<details class="structure-details"><summary class="${summaryClass}">${summary}</summary><div class="structure-panel"><div class="structure-title"><b>${LANG==="en"?"Pre-breakout structure":"飆股前期結構回溯"}</b><small>${LANG==="en"?"As of":"資料截至"} ${d.as_of||"—"} · ${d.lookback_years||"—"}${LANG==="en"?"Y":" 年"}</small></div>${tags?`<div class="structure-tags">${tags}</div>`:""}${reason}${metrics}${cyclesHtml}${chart}<div class="structure-note">${note}</div></div></details>`;
}
function initStructureChart(box){
  if(!box||box.dataset.ready==="1")return;box.dataset.ready="1";
  let rows=[],markers={};try{rows=JSON.parse(decodeURIComponent(box.dataset.series||""));markers=JSON.parse(decodeURIComponent(box.dataset.markers||""))}catch(e){}
  if(rows.length<2)return;
  const panel=box.closest(".structure-panel"),range=panel.querySelector(".structure-chart-range"),read=panel.querySelector(".structure-chart-read"),buttons=panel.querySelectorAll(".structure-chart-buttons button");
  const W=680,H=238,L=44,R=12,T=20,B=27,high=Number(box.dataset.high),maxWindow=rows.length;
  let win=Math.min(156,maxWindow),start=Math.max(0,maxWindow-win),drag=null;
  const clamp=()=>{win=Math.max(Math.min(52,maxWindow),Math.min(maxWindow,win));start=Math.max(0,Math.min(maxWindow-win,start))};
  const nearestDate=(date,a,b)=>{if(!date)return -1;const ts=Date.parse(date);let best=-1,dist=Infinity;for(let i=a;i<b;i++){const q=Math.abs(Date.parse(rows[i][0])-ts);if(q<dist){dist=q;best=i}}return best};
  function draw(){
    clamp();const visible=rows.slice(start,start+win),vals=visible.map(r=>Number(r[1]));let lo=Math.min(...vals),hi=Math.max(...vals);if(Number.isFinite(high)&&high>=lo*.92&&high<=hi*1.08){lo=Math.min(lo,high);hi=Math.max(hi,high)}let pad=Math.max((hi-lo)*.08,hi*.01,.01);lo-=pad;hi+=pad;const span=Math.max(.01,hi-lo),x=i=>L+(i-start)/Math.max(1,win-1)*(W-L-R),y=v=>T+(hi-v)/span*(H-T-B);
    const grid=[hi,(hi+lo)/2,lo].map(v=>`<line x1="${L}" x2="${W-R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--grounds)" stroke-dasharray="4 3"/><text x="${L-5}" y="${y(v)+3}" text-anchor="end" font-size="10" fill="var(--mocha)">${v.toFixed(v>=100?0:1)}</text>`).join("");
    const pts=visible.map((r,k)=>`${x(start+k).toFixed(1)},${y(Number(r[1])).toFixed(1)}`).join(" ");
    const highLine=Number.isFinite(high)&&high>=lo&&high<=hi?`<line x1="${L}" x2="${W-R}" y1="${y(high)}" y2="${y(high)}" stroke="#a66b45" stroke-width="1.2" stroke-dasharray="6 4"/><text x="${W-R-3}" y="${y(high)-4}" text-anchor="end" font-size="10" fill="#a66b45">${LANG==="en"?"Prior high":"前高"} ${high}</text>`:"";
    const markerSpec=[["peak","前高","#a66b45"],["trough","低點","#3d8b67"],["development","發展中","#b4672a"],["warning","預警","#d39a2c"],["confirmation","確認","#2f7657"]];let marks="";markerSpec.forEach(([key,zh,color])=>{const i=nearestDate(markers[key],start,start+win);if(i>=start&&i<start+win){const v=Number(rows[i][1]);marks+=`<circle cx="${x(i)}" cy="${y(v)}" r="4" fill="${color}" stroke="#fff" stroke-width="1.5"/><text x="${x(i)}" y="${Math.max(11,y(v)-7)}" text-anchor="middle" font-size="9.5" fill="${color}">${LANG==="en"?{peak:"High",trough:"Low",development:"Developing",warning:"Warning",confirmation:"Confirmed"}[key]:zh}</text>`}});
    box.innerHTML=`<svg viewBox="0 0 ${W} ${H}" aria-label="${LANG==="en"?"Draggable pre-breakout closing-price chart":"可拖曳的飆股前期收盤價圖"}">${grid}${highLine}<polyline points="${pts}" fill="none" stroke="var(--caramel-2)" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>${marks}<line class="structure-guide" y1="${T}" y2="${H-B}" stroke="var(--espresso)" opacity="0"/><circle class="structure-dot" r="4" fill="var(--caramel-2)" stroke="#fff" stroke-width="1.5" opacity="0"/><text x="${L}" y="${H-6}" font-size="10" fill="var(--mocha)">${visible[0][0].slice(0,7)}</text><text x="${W-R}" y="${H-6}" text-anchor="end" font-size="10" fill="var(--mocha)">${visible.at(-1)[0].slice(0,7)}</text></svg>`;
    range.textContent=`${visible[0][0].slice(0,7)} — ${visible.at(-1)[0].slice(0,7)}`;if(read&&!read.dataset.inspected)read.textContent=LANG==="en"?"Hover or tap the line to inspect date and close.":"滑鼠移到折線上，或手機點一下，即可查看日期與收盤價";wire();
  }
  function wire(){const svg=box.querySelector("svg"),guide=svg.querySelector(".structure-guide"),dot=svg.querySelector(".structure-dot");
    const inspect=clientX=>{const r=svg.getBoundingClientRect(),px=(clientX-r.left)/r.width*W;let i=Math.round(start+(px-L)/(W-L-R)*(win-1));i=Math.max(start,Math.min(start+win-1,i));const xx=L+(i-start)/Math.max(1,win-1)*(W-L-R),visible=rows.slice(start,start+win),vals=visible.map(q=>Number(q[1]));let lo=Math.min(...vals),hi=Math.max(...vals);const pad=Math.max((hi-lo)*.08,hi*.01,.01);lo-=pad;hi+=pad;if(Number.isFinite(high)&&high>=lo*.92&&high<=hi*1.08){lo=Math.min(lo,high-pad*.2);hi=Math.max(hi,high+pad*.2)}const yy=T+(hi-Number(rows[i][1]))/Math.max(.01,hi-lo)*(H-T-B);guide.setAttribute("x1",xx);guide.setAttribute("x2",xx);guide.setAttribute("opacity",".4");dot.setAttribute("cx",xx);dot.setAttribute("cy",yy);dot.setAttribute("opacity","1");read.dataset.inspected="1";read.textContent=`${rows[i][0]}  ${Number(rows[i][1]).toLocaleString()}`};
    const panTo=clientX=>{const r=box.getBoundingClientRect(),shift=Math.round((clientX-drag.x)/r.width*win);start=drag.start-shift;draw()};
    box.onpointerdown=e=>{e.preventDefault();drag={x:e.clientX,start};box.setPointerCapture(e.pointerId);svg.classList.add("dragging");inspect(e.clientX)};
    box.onpointermove=e=>{if(drag&&box.hasPointerCapture(e.pointerId))panTo(e.clientX);else inspect(e.clientX)};
    const release=e=>{drag=null;const current=box.querySelector("svg");if(current)current.classList.remove("dragging");if(box.hasPointerCapture(e.pointerId))box.releasePointerCapture(e.pointerId)};box.onpointerup=release;box.onpointercancel=release;
    box.onmousedown=e=>{if(e.button===0&&!drag){drag={x:e.clientX,start};const current=box.querySelector("svg");if(current)current.classList.add("dragging")}};
    box.onmousemove=e=>{if(drag&&e.buttons===1)panTo(e.clientX);else inspect(e.clientX)};box.onmouseup=()=>{drag=null;const current=box.querySelector("svg");if(current)current.classList.remove("dragging")};
    svg.addEventListener("wheel",e=>{e.preventDefault();const center=start+win/2;win=Math.round(win*(e.deltaY>0?1.22:.82));clamp();start=Math.round(center-win/2);draw()},{passive:false});
  }
  buttons.forEach(b=>b.onclick=e=>{e.preventDefault();win=Math.min(maxWindow,Number(b.dataset.weeks));start=maxWindow-win;buttons.forEach(q=>q.classList.toggle("on",q===b));draw()});draw();
}
function setupStructureCharts(root){if(!root)return;root.querySelectorAll(".structure-details").forEach(d=>d.addEventListener("toggle",()=>{if(d.open)d.querySelectorAll(".structure-chart").forEach(initStructureChart)}))}

let STRUCTURE_SCREEN_DATA=null,STRUCTURE_SCREEN_SIGNATURE="";
/* ⚠ 飆股結構產業下拉：只吃 API sectors 檔數；chrome 必須與台股對齊。勿隨意改動。 */
function syncStructureSectorOptions(sectors){
  const sel=$("#structureSector"); if(!sel) return;
  const list=Array.isArray(sectors)?sectors.filter(s=>(Number(s.n)||0)>0):[];
  const cur=sel.value||"all";
  const esc=v=>String(v||"").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/"/g,"&quot;");
  const total=list.reduce((sum,s)=>sum+(Number(s.n)||0),0);
  sel.innerHTML=`<option value="all">${LANG==="en"?"All sectors":"全部產業"}（${total}）</option>`
    +list.map(s=>{
      const id=s.id||s.name||"";
      const label=LANG==="en"?(s.name||id):(s.name_zh||s.name||id);
      return `<option value="${esc(id)}">${esc(label)}（${Number(s.n)||0}）</option>`;
    }).join("");
  sel.value=[...sel.options].some(o=>o.value===cur)?cur:"all";
}
function renderBreakoutStructureScreen(data){
  const box=$("#structureScreenResult"),status=$("#structureScreenStatus");if(!box)return;
  syncStructureSectorOptions(data.sectors||[]);
  const rows=data.results||[],periodNames={"6m":LANG==="en"?"6 months":"6 個月","1y":LANG==="en"?"1 year":"1 年","2y":LANG==="en"?"2 years":"2 年","5y":LANG==="en"?"5 years":"5 年"};
  const sectorLabel=(!data.sector_filter||data.sector_filter==="all")
    ?(LANG==="en"?"All sectors":"全部產業")
    :(LANG==="en"?data.sector_filter:((data.sectors||[]).find(s=>s.id===data.sector_filter)||{}).name_zh||data.sector_filter);
  const fresh=data.freshness||{},freshNote=fresh.status==="partial"?(LANG==="en"?` · ${fresh.stale_count||0} stocks still using older history`:`・${fresh.stale_count||0} 檔仍沿用較舊歷史`):fresh.status==="stale"?(LANG==="en"?" · structure cache is behind latest session":"・結構快取落後最新交易日"):"";
  status.textContent=(LANG==="en"?`${rows.length} candidates from ${data.universe||300} stocks · ${periodNames[data.period]||data.period} · ${sectorLabel} · as of ${data.as_of||"—"}`:`市值前 ${data.universe||300} 大中找到 ${rows.length} 檔候選・回測 ${periodNames[data.period]||data.period}・${sectorLabel}・資料截至 ${data.as_of||"—"}`)+freshNote;
  if(!rows.length){box.innerHTML=`<div class="ui-state ui-empty">${LANG==="en"?"No candidate matches all selected filters.":"沒有同時符合目前完成程度、型態與產業的候選。"}</div>`;return}
  box.innerHTML=rows.map(r=>{const state=r.structure_status,label=state==="matched"?(LANG==="en"?"Structure match":"結構符合"):state==="developing"?(LANG==="en"?"Structure developing":"結構發展中"):(LANG==="en"?"Nearly complete":"結構接近完成"),name=LANG==="en"?r.name:(r.name_zh||r.name),sector=LANG==="en"?r.sector:(r.sector_zh||r.sector);return `<article class="structure-screen-item"><div class="structure-screen-head"><div><small>${LANG==="en"?"Cap rank":"市值排名"}</small><b>#${r.rank||"—"}</b></div><div class="structure-screen-company"><small>${LANG==="en"?"Company":"公司名稱"}</small><a class="structure-stock-link" href="/stock?code=${encodeURIComponent(r.symbol)}"><b><span>${screenEsc(r.symbol)}</span>${screenEsc(name)}</b></a></div><div class="structure-screen-sector"><small>${LANG==="en"?"Sector":"產業"}</small><b>${screenEsc(sector)}</b></div><span class="structure-screen-badge ${state}">${label}</span></div>${structurePanel({structure:r.structure})}</article>`}).join("");
  setupStructureCharts(box);
}
async function loadBreakoutStructureScreen(force=false){
  const period=$("#structurePeriod")?.value||"5y",statusFilter=$("#structureStatus")?.value||"all_stages",pattern=$("#structurePattern")?.value||"u_or_cup",sector=$("#structureSector")?.value||"all",sig=[period,statusFilter,pattern,sector].join("|");
  if(!force&&STRUCTURE_SCREEN_DATA&&STRUCTURE_SCREEN_SIGNATURE===sig){renderBreakoutStructureScreen(STRUCTURE_SCREEN_DATA);return}
  const status=$("#structureScreenStatus"),box=$("#structureScreenResult");if(!status||!box)return;status.textContent=LANG==="en"?"Reading the offline structure backtest…":"讀取離線飆股結構回測…";box.innerHTML="";
  /* ⚠ 必須顯式帶 X-App-Token：AdSense 等腳本可能換掉 window.fetch，結構頁就會 401。 */
  try{const d=await readJson(await fetch(`/api/breakout-structure?period=${encodeURIComponent(period)}&status=${encodeURIComponent(statusFilter)}&pattern=${encodeURIComponent(pattern)}&sector=${encodeURIComponent(sector)}`,{headers:{"X-App-Token":APP_TOKEN}}));if(!d.ok)throw Error(d.error||"No data");STRUCTURE_SCREEN_DATA=d;STRUCTURE_SCREEN_SIGNATURE=sig;renderBreakoutStructureScreen(d)}catch(e){status.textContent="";box.innerHTML=`<div class="ui-state ui-error">${LANG==="en"?"Structure data is temporarily unavailable.":"飆股結構資料暫時無法使用。"}</div>`}
}
if($("#structureSector") && STRUCTURE_SCREEN_DATA)syncStructureSectorOptions(STRUCTURE_SCREEN_DATA.sectors||[]);
if($("#structureRun"))$("#structureRun").onclick=()=>loadBreakoutStructureScreen(true);

/* 符合日期：檢查多天時一併顯示「符合幾天」，否則看不出「部分符合」的差別 */
function fmtHit(s){
  const d = (s.hit_date || "").slice(5);           /* MM-DD */
  if (!s.days || s.days <= 1) return d;
  return d + " <small style='color:var(--mocha)'>(" + s.hit_days + "/" + s.days + ")</small>";
}

function rowsHtml(rows, showAlign, showQ, showHalves, showValuation, showStructure=false, showEpsYoy=false, showRevYoy=false, ctx, gapMode=false){
  ctx = ctx || whyCtx(rows, "");
  return rows.map((s,i) => {
    const why=whySelected(s,ctx), mom=momentumBadge(s.ret20,s.ret60,ctx.commonMomentum);
    const mid = gapMode
      ? ("<td class='" + (s.gap >= 0 ? "pos" : "neg") + "'>" + (s.gap >= 0 ? "+" : "") + s.gap.toFixed(2) + "%</td><td class='" + yoyCls(s.ret20) + "'>" + fmtYoY(s.ret20) + "</td>")
      : ("<td class='" + yoyCls(s.ret20) + "'>" + fmtYoY(s.ret20) + "</td><td class='" + yoyCls(s.ret60) + "'>" + fmtYoY(s.ret60) + "</td>");
    const detail = "<div class='kv'><span>" + t("th.close","收盤") + "</span><b>" + s.price.toFixed(2) + "</b></div>"
    + (showQ ? "<div class='kv'><span>" + t("th.lastgap","與收盤差%") + "</span><b>" + fmtLastPct(s) + "</b></div>" : "")
    + "<div class='kv'><span>" + t("th.rank","市值排名") + "</span><b>" + s.rank + "</b></div>"
    + "<div class='kv'><span>" + t("th.sector","產業") + "</span><b>" + coSector(s) + "</b></div>"
    + "<div class='kv'><span>" + t("th.gap","均線乖離%") + "</span><b class='"
      + (s.gap >= 0 ? "pos" : "neg") + "'>" + (s.gap >= 0 ? "+" : "") + s.gap.toFixed(2) + "%</b></div>"
    + (showValuation ? "<div class='kv'><span>" + t("th.per","本益比") + "</span><b>" + (s.per == null ? "—" : s.per.toFixed(2)) + "</b></div><div class='kv'><span>" + t("th.yield","殖利率") + "</span><b>" + (s.yield == null ? "—" : s.yield.toFixed(2) + "%") + "</b></div>" : "")
    + (showEpsYoy ? "<div class='kv'><span>" + t("th.eps","季EPS年增") + "</span><b class='" + yoyCls(s.eps_yoy) + "'>" + fmtYoY(s.eps_yoy) + "</b></div>" : "")
    + (showRevYoy ? "<div class='kv'><span>" + t("th.rev","季營收年增") + "</span><b class='" + yoyCls(s.rev_yoy) + "'>" + fmtYoY(s.rev_yoy) + "</b></div>" : "")
    + epsHalfPanel(s,showHalves)
    + "<div class='kv'><span>" + t("th.nh","創新高") + "</span><b>" + fmtNH(s.new_high) + "</b></div>"
    + (showAlign ? "<div class='kv'><span>" + t("th.align","均線排列") + "</span><b>" + alignName(s.align) + "</b></div>" : "")
    + "<div class='kv'><span>" + t("th.hit","符合日期") + "</span><b>" + fmtHit(s) + "</b></div>"
    + (mom ? "<div class='kv'><span>" + t("th.strength","近期強弱") + "</span><b>" + mom + "</b></div>" : "")
    + (showStructure ? structurePanel(s) : "");
    return "<tbody class='res-pair' data-i='"+i+"'><tr class='res-main'>"
    + "<td>" + companyCell(s) + epsHalfPanel(s,showHalves) + "</td>"
    + mid
    + "<td class='res-why'>" + why + " <button type='button' class='res-more' onclick='toggleResDetail(this)' aria-expanded='false'>" + t("res.more","詳情") + "</button></td></tr>"
    + "<tr class='res-detail' hidden><td colspan='4'><div class='scard-body'>" + detail + "</div></td></tr></tbody>";
  }).join("");
}

/* ---- 手機版卡片 ----
   ⚠️ CSS 的 @media(max-width:640px) 會把 .res-wide 整個 display:none、
   改顯示 .res-cards。**所以每個輸出表格的地方都必須同時輸出卡片**，
   否則手機上會只剩狀態列、下面一片空白（狀態列還會顯示「符合 N 檔」，
   看起來像資料抓不到，其實是版面問題）。這個坑踩過，見變更紀錄。 */
function cardsHtml(rows, showAlign, lastLabel, showQ, showHalves, showValuation, showStructure=false, showEpsYoy=false, showRevYoy=false, ctx, gapMode=false){
  ctx = ctx || whyCtx(rows, "");
  return "<div class='res-cards'>" + rows.map((s, i) => {
    const why=whySelected(s,ctx), mom=momentumBadge(s.ret20,s.ret60,ctx.commonMomentum);
    const lead = gapMode
      ? ((s.gap >= 0 ? "+" : "") + s.gap.toFixed(2) + "%")
      : fmtYoY(s.ret20);
    return "<details class='scard' data-i='" + i + "'>"
    + "<summary><span class='sc-l'><a href='" + stockDetailHref(s) + "'><b>" + s.symbol + "</b> " + coName(s) + "</a><small class='res-why'>" + why + "</small></span>"
    + "<span class='sc-r'>" + lead + "</span></summary>"
    + "<div class='scard-body'>"
    + "<div class='kv'><span>" + t("th.ret60","60日累積漲幅") + "</span><b class='" + yoyCls(s.ret60) + "'>" + fmtYoY(s.ret60) + "</b></div>"
    + "<div class='kv'><span>" + t("th.close","收盤") + "</span><b>" + s.price.toFixed(2) + "</b></div>"
    + (showQ ? "<div class='kv'><span>" + t("th.lastgap","與收盤差%")
             + "</span><b>" + fmtLastPct(s) + "</b></div>" : "")
    + "<div class='kv'><span>" + t("th.rank","市值排名") + "</span><b>" + s.rank + "</b></div>"
    + "<div class='kv'><span>" + t("th.sector","產業") + "</span><b>" + coSector(s) + "</b></div>"
    + "<div class='kv'><span>" + t("th.gap","均線乖離%") + "</span><b class='"
      + (s.gap >= 0 ? "pos" : "neg") + "'>" + (s.gap >= 0 ? "+" : "") + s.gap.toFixed(2) + "%</b></div>"
    + (showValuation ? "<div class='kv'><span>" + t("th.per","本益比") + "</span><b>" + (s.per == null ? "—" : s.per.toFixed(2)) + "</b></div><div class='kv'><span>" + t("th.yield","殖利率") + "</span><b>" + (s.yield == null ? "—" : s.yield.toFixed(2) + "%") + "</b></div>" : "")
    + (showEpsYoy ? "<div class='kv'><span>" + t("th.eps","季EPS年增") + "</span><b class='"
      + yoyCls(s.eps_yoy) + "'>" + fmtYoY(s.eps_yoy) + "</b></div>" : "")
    + (showRevYoy ? "<div class='kv'><span>" + t("th.rev","季營收年增") + "</span><b class='"
      + yoyCls(s.rev_yoy) + "'>" + fmtYoY(s.rev_yoy) + "</b></div>" : "")
    + epsHalfPanel(s,showHalves)
    + "<div class='kv'><span>" + t("th.nh","創新高") + "</span><b>" + fmtNH(s.new_high) + "</b></div>"
    + (showAlign ? "<div class='kv'><span>" + t("th.align","均線排列")
                 + "</span><b>" + alignName(s.align) + "</b></div>" : "")
    + "<div class='kv'><span>" + lastLabel + "</span><b>" + fmtHit(s) + "</b></div>"
    + (mom ? "<div class='kv'><span>" + t("th.strength","近期強弱") + "</span><b>" + mom + "</b></div>" : "")
    + (showStructure ? structurePanel(s) : "")
    + "</div></details>";
  }).join("") + "</div>";
}

function applyFilter(){ applyAll("tb1", "cd1", lastRows, "secFilter", "epsFilter", "alignFilter", "nhFilter", "momentumFilter"); }

/* ---- 飆股拉回找買點 ---- */
let lastRows3 = [], lastMeta3 = {};
if ($("#go3")) $("#go3").onclick = () => {
  const params = {
    universe_n: parseInt(val("universe3"), 10),
    ma: parseInt(val("ma3"), 10),
    align: val("align3"),
    eps_halves: !!($("#epsHalves3") && $("#epsHalves3").checked),
    valuation: !!($("#valuation3") && $("#valuation3").checked),
    structure_history: !!($("#structureHistory3") && $("#structureHistory3").checked)
  };
  $("#go3").disabled = true;
  $("#result3").innerHTML = "";
  $("#status3").textContent = "";
  brewOpen(t("st.send","送出篩選條件…"));
  fetch("/api/pullback", {
    method:"POST", headers:{"Content-Type":"application/json","X-App-Token":APP_TOKEN},
    body: JSON.stringify(params)
  }).then(r => r.json()).then(j => {
    if (!j.job){
      brewClose(); $("#go3").disabled = false;
      if (retryOnStaleToken(j)) return;
      $("#status3").textContent = j.error || t("st.nojob","無法建立工作"); return; }
    poll3(j.job);
  }).catch(e => { brewClose(); $("#go3").disabled = false;
    $("#status3").textContent = t("st.conn","連線失敗：") + e; });
};

function poll3(id){
  fetch("/api/job/" + id).then(r => r.json()).then(j => {
    if (!j.done){ brewProgress(j.progress, j.status); setTimeout(() => poll3(id), 900); return; }
    brewClose();
    $("#go3").disabled = false;
    sessionStorage.removeItem("tokenRetry");
    if (j.error){ $("#status3").textContent = t("st.failed","篩選失敗：") + j.error; return; }
    render3(j.result);
  }).catch(e => { brewClose(); $("#go3").disabled = false;
    $("#status3").textContent = t("st.lost","連線中斷：") + e; });
}

function render3(res){
  lastRows3 = res.rows || [];
  lastMeta3 = {as_of: res.as_of, band: res.band,
               ma_name_zh: res.ma_name_zh, ma_name: res.ma_name};
  const showAlign = val("align3") === "none";
  const showQ = hasQuote(res.quote);
  const showHalves3 = !!($("#epsHalves3") && $("#epsHalves3").checked);
  const showValuation3 = !!($("#valuation3") && $("#valuation3").checked);
  const showEpsYoy3 = !!($("#showEpsYoy3") && $("#showEpsYoy3").checked);
  const showRevYoy3 = !!($("#showRevYoy3") && $("#showRevYoy3").checked);
  const showStructure3 = structureColumnWanted(lastRows3, !!($("#structureHistory3") && $("#structureHistory3").checked));
  const per3 = lastRows3.find(r => r.period);
  $("#status3").innerHTML = t("st.asof","資料日期") + " " + (res.as_of || "—")
    + (per3 ? "｜" + t("st.quarter","財報季") + " " + per3.period : "")
    + "｜" + t("st.backto","收盤回到") + " "
    + (LANG === "zh" ? res.ma_name_zh : res.ma_name) + " ±" + res.band + "%"
    + "｜" + t("st.match","符合") + " <span class=\"count\">" + lastRows3.length + "</span> "
    + t("st.unit","檔") + quoteNote(res.quote);
  if (!lastRows3.length){
    $("#result3").innerHTML = "<div class='status'>" + t("st.none","沒有符合條件的股票。") + "</div>"; return; }

  let h = "";
  {
    const c = {}, label = {};
    lastRows3.forEach(s => {
      const k = sectorKey(s);
      c[k] = (c[k] || 0) + 1;
      label[k] = coSector(s);
    });
    const names = Object.keys(c).sort((a,b) => c[b] - c[a]);
    const extra3 = bucketSelect("epsFilter3", t("flt.eps","季EPS年增"), lastRows3, r => yoyBucket(r.eps_yoy), YOY_LABEL, "applyFilter3()")
       + (showAlign ? alignSelect("alignFilter3", lastRows3, "applyFilter3()") : "")
       + nhSelect("nhFilter3", lastRows3, "applyFilter3()");
    h += "<div class='resfilter'><div class='resfilter-primary'>" + rfGroup(t("flt.sector","產業"), "<select id='secFilter3' onchange='applyFilter3()'>"
       + "<option value=''>" + t("flt.allSector","全部產業") + "（" + lastRows3.length + "）</option>"
       + names.map(n => "<option value=\"" + n + "\">" + label[n] + "（" + c[n] + "）</option>").join("")
       + "</select>")
       + momentumControls("momentumFilter3","sortFilter3","applyFilter3","tb3","cd3")
       + "</div>"
       + (extra3 ? "<details class='resfilter-more'><summary>" + t("flt.more","更多條件") + "</summary><div class='resfilter-more-body'>" + extra3 + "</div></details>" : "")
       + "</div>";
  }
  const ctx3 = whyCtx(lastRows3, pullbackWhyText());
  h += "<div class='res-cafe'><div class='tblwrap res-wide'><table id='tb3'><thead><tr>"
     + "<th>" + t("th.company","公司") + "</th>"
     + "<th>" + t("th.gap","均線乖離%") + "</th>"
     + "<th class='sort-th' onclick=\"toggleUsSort('tb3','cd3','ret20','sortFilter3')\">" + t("th.ret20","20日累積漲幅") + " ↕</th>"
     + "<th>" + t("th.why","為什麼入選") + "</th></tr></thead>"
     + rowsHtml(lastRows3, showAlign, showQ, showHalves3, showValuation3, showStructure3, showEpsYoy3, showRevYoy3, ctx3, true)
     + "</table></div>";
  h += "<div id='cd3'>" + cardsHtml(lastRows3, showAlign, t("th.asof","資料日期"), showQ, showHalves3, showValuation3, showStructure3, showEpsYoy3, showRevYoy3, ctx3, true) + "</div></div>";
  $("#result3").innerHTML = h;
  if(showStructure3)setupStructureCharts($("#result3"));
}

function applyFilter3(){ applyAll("tb3", "cd3", lastRows3, "secFilter3", "epsFilter3", "alignFilter3", "nhFilter3", "momentumFilter3"); }

/* ---- 強勢股整理觀察 ---- */
if ($("#goLev")) $("#goLev").onclick = async () => {
  const btn=$("#goLev"), st=$("#statusLev");
  btn.disabled=true; st.textContent = LANG==="en" ? "Loading…" : "讀取中…";
  try{
    const r = await fetch("/api/leverage",{method:"POST",
      headers:{"Content-Type":"application/json","X-App-Token":APP_TOKEN},body:"{}"});
    const j = await r.json();
    if(r.status===403){ if(retryOnStaleToken(j)) return; }
    /* ⚠️ 還沒好的時候要說「在準備」，不要說「沒有資料」——後者聽起來像壞掉。 */
    if(!j.rows || !j.rows.length){
      st.textContent = j.error || (LANG==="en"?"No data":"目前沒有資料"); return;
    }
    st.innerHTML = (LANG==="en"
      ? `Complete months: <span class="count">${j.months}</span> · data through ${j.data_date}`
      : `完整月份 <span class="count">${j.months}</span> 個 · 資料截至 ${j.data_date}`);
    const pct = v => (v>0?"+":"") + v.toFixed(2) + "%";
    // ⚠️ 美股慣例：漲綠跌紅（跟台股相反，不要照抄台股配色）
    const col = v => v>0 ? 'style="color:#1e8e4e"' : (v<0 ? 'style="color:#c0392b"' : "");
    const mult = r => (r===null||r===undefined) ? "—" : r.toFixed(2)+"x";
    // ⚠️ 按年度分組，月份收在 <details> 裡。最新年度預設展開 ——
    //    24 個月一次攤開會讓人找不到重點，年度層才是第一眼該看的。
    let html="";
    (j.years||[]).forEach((yr,i)=>{
      const ytag = yr.partial ? ` <span class="badge">${LANG==="en"?yr.n+" mo":"僅 "+yr.n+" 個月"}</span>` : "";
      let trs="";
      for(const s of yr.months){
        const tag = s.partial ? ` <span class="badge">${LANG==="en"?"partial":"未完月"}</span>` : "";
        trs += `<tr><td>${s.m.slice(5)}${LANG==="en"?"":"月"}${tag}</td><td ${col(s.etf)}>${pct(s.etf)}</td><td ${col(s.idx)}>${pct(s.idx)}</td><td>${mult(s.ratio)}</td></tr>`;
      }
      /* 每年一張卡（2025、2024…）。內文預設置中，見 #p11 .scard-body。 */
      html += `<details class="scard"${i===0?" open":""}><summary><span class="sc-l"><b>${yr.y}</b>${ytag}</span>`+
        `<span class="sc-r" ${col(yr.etf)}>${pct(yr.etf)}</span></summary><div class="scard-body">`+
        `<div class="kv"><span>${LANG==="en"?"Nasdaq Composite":"納斯達克綜合"}</span><b>${pct(yr.idx)}</b></div>`+
        `<div class="kv"><span>${LANG==="en"?"Realised multiple":"實際倍數"}</span><b>${mult(yr.ratio)}</b></div>`+
        `<table style="margin-top:10px"><thead><tr><th>${LANG==="en"?"Month":"月份"}</th><th>${LANG==="en"?"2x":"正2"}</th>`+
        `<th>${LANG==="en"?"Index":"納斯達克"}</th><th>${LANG==="en"?"Mult.":"倍數"}</th></tr></thead><tbody>${trs}</tbody></table></div></details>`;
    });
    const sum = `<div class="card"><h2>${LANG==="en"?"Two-year summary":"兩年彙總"}</h2><div style="font-size:14px;line-height:2">`+
      `${LANG==="en"?"2x cumulative":"正2 累積"} <b>${pct(j.cum_etf)}</b> · ${LANG==="en"?"Nasdaq":"納斯達克"} <b>${pct(j.cum_idx)}</b> · `+
      `${LANG==="en"?"realised":"實際放大"} <b>${mult(j.cum_ratio)}</b><br>`+
      `${LANG==="en"?"Up":"上漲"} ${j.up} / ${LANG==="en"?"down":"下跌"} ${j.down} ${LANG==="en"?"months":"個月"} · `+
      `${LANG==="en"?"best":"最好"} ${pct(j.best)} · ${LANG==="en"?"worst":"最差"} ${pct(j.worst)}<br>`+
      `${LANG==="en"?"Monthly volatility":"月報酬標準差"}：${j.vol_etf.toFixed(2)}% vs ${j.vol_idx.toFixed(2)}% `+
      `(${(j.vol_etf/j.vol_idx).toFixed(2)}x)</div></div>`;
    /* ⚠️ 舊快取可能沒有 years（換欄位卻沒換快取檔名時會發生）。
       直接說出來，不要留一塊空白讓人以為壞掉。 */
    $("#resultLev").innerHTML = (html || '<div class="status">'+
      (LANG==="en" ? "Year grouping unavailable — cached data is in an older format."
                   : "年度分組尚未產生（快取為舊格式），請稍後再試。")+'</div>') + sum;
  }catch(e){ st.textContent=(LANG==="en"?"Failed: ":"讀取失敗：")+e; }
  finally{ btn.disabled=false; }
};

/* 三個條件同時成立才顯示（AND）。用列的索引對回原始資料，
   避免從 DOM 反推數值時被格式化字串（「—」「+12.3%」）搞混。

   ⚠️ **表格與卡片要一起篩**。只篩表格的話，手機上按下拉選單完全沒反應
   —— 因為手機看到的是卡片，表格早就被 CSS 隱藏了。 */
function applyAll(tbId, cdId, rows, secId, epsId, alignId, nhId, momentumId){
  const sec = $("#" + secId) ? $("#" + secId).value : "";
  const eps = $("#" + epsId) ? $("#" + epsId).value : "";
  const alg = (alignId && $("#" + alignId)) ? $("#" + alignId).value : "";
  const nh  = (nhId && $("#" + nhId)) ? $("#" + nhId).value : "";
  const momentum = (momentumId && $("#" + momentumId)) ? $("#" + momentumId).value : "";

  function pass(r){
    if (!r) return true;
    if (sec && r.sector !== sec) return false;
    if (eps && yoyBucket(r.eps_yoy) !== eps) return false;
    if (alg && r.align !== alg) return false;
    if (nh === "any" && !r.new_high) return false;
    if (nh && nh !== "any" && r.new_high !== nh) return false;
    if (!momentumPass(momentum,r.ret20,r.ret60)) return false;
    return true;
  }

  document.querySelectorAll("#" + tbId + " tbody.res-pair").forEach((tb) => {
    tb.style.display = pass(rows[Number(tb.dataset.i)]) ? "" : "none";
  });
  document.querySelectorAll("#" + cdId + " .scard").forEach((cd) => {
    cd.style.display = pass(rows[Number(cd.dataset.i)]) ? "" : "none";
  });
}

function drawHomeIndex(days=756){
  const box=$("#homeIndexChart");if(!box)return;let all=[];try{all=JSON.parse(box.dataset.series||"[]")}catch(e){}
  const rows=all.slice(-days);if(rows.length<2){box.innerHTML='<div class="status">No index data</div>';return}
  const prices=rows.map(r=>Number(r[1])).sort((a,b)=>a-b),n=prices.length,median=n%2?prices[(n-1)/2]:(prices[n/2-1]+prices[n/2])/2;
  const vals=rows.map(r=>(Number(r[1])/median-1)*100),W=900,H=190,L=45,R=72,T=12,B=25,lo=Math.min(0,...vals),hi=Math.max(0,...vals),span=Math.max(.01,hi-lo);
  const x=i=>L+i/(rows.length-1)*(W-L-R),y=v=>T+(hi-v)/span*(H-T-B),pct=v=>`${v>0?'+':''}${v.toFixed(0)}%`;
  const pts=vals.map((v,i)=>`${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' '),grid=[hi,0,lo].filter((v,i,a)=>i===0||Math.abs(v-a[i-1])>.5).map(v=>`<line x1="${L}" x2="${W-R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--grounds)" stroke-dasharray="4 3"/><text x="${L-6}" y="${y(v)+3}" text-anchor="end" font-size="10" fill="var(--mocha)">${pct(v)}</text>`).join('');
  box.innerHTML=`<div class="home-chart-read"></div><svg viewBox="0 0 ${W} ${H}" aria-label="Nasdaq versus period median">${grid}<polyline points="${pts}" fill="none" stroke="var(--caramel-2)" stroke-width="2"/><line class="home-chart-guide" y1="${T}" y2="${H-B}" stroke="var(--mocha)" opacity="0"/><circle class="home-chart-dot" r="4" fill="var(--caramel-2)" stroke="var(--foam)" stroke-width="1.5" opacity="0"/><text x="${L}" y="${H-5}" font-size="10" fill="var(--mocha)">${rows[0][0].slice(0,7)}</text><text x="${W-R}" y="${H-5}" text-anchor="end" font-size="10" fill="var(--mocha)">${rows.at(-1)[0].slice(0,7)}</text><text x="${W-4}" y="${y(0)+3}" text-anchor="end" font-size="10" fill="var(--mocha)">${LANG==='en'?'Period median · 0%':'期間中位數 · 0%'}</text></svg>`;
  const svg=box.querySelector('svg'),read=box.querySelector('.home-chart-read'),guide=box.querySelector('.home-chart-guide'),dot=box.querySelector('.home-chart-dot');
  if(!svg||!read||!guide||!dot)return;
  const show=clientX=>{const r=svg.getBoundingClientRect();if(!(r.width>=2))return;let i=Math.round((((clientX-r.left)/r.width*W)-L)/(W-L-R)*(rows.length-1));i=Math.max(0,Math.min(rows.length-1,i));const row=rows[i];if(!row)return;const gx=x(i),v=vals[i];read.textContent=LANG==='en'?`${row[0]} · Nasdaq ${Number(row[1]).toLocaleString()} · ${v>=0?'+':''}${v.toFixed(2)}% vs median`:`${row[0]}　納斯達克 ${Number(row[1]).toLocaleString()}　相對中位數 ${v>=0?'+':''}${v.toFixed(2)}%`;guide.setAttribute('x1',gx);guide.setAttribute('x2',gx);guide.setAttribute('opacity','.45');dot.setAttribute('cx',gx);dot.setAttribute('cy',y(v));dot.setAttribute('opacity','1')};
  svg.addEventListener('pointerdown',e=>{e.preventDefault();svg.classList.add('dragging');svg.setPointerCapture(e.pointerId);show(e.clientX)});svg.addEventListener('pointermove',e=>{if(e.pointerType==='mouse'||svg.hasPointerCapture(e.pointerId)){e.preventDefault();show(e.clientX)}});const release=e=>{svg.classList.remove('dragging');if(svg.hasPointerCapture(e.pointerId))svg.releasePointerCapture(e.pointerId)};svg.addEventListener('pointerup',release);svg.addEventListener('pointercancel',release);show(svg.getBoundingClientRect().right-(R/W)*svg.getBoundingClientRect().width);
}
document.querySelectorAll('.market-periods button').forEach(b=>b.onclick=()=>{document.querySelectorAll('.market-periods button').forEach(x=>x.classList.toggle('on',x===b));drawHomeIndex(Number(b.dataset.days))});
function revealHomeMarketCharts(){
  requestAnimationFrame(()=>{
    const active=document.querySelector(".market-periods button.on");
    try{if(typeof drawHomeIndex==="function") drawHomeIndex(Number(active?.dataset.days||756));}catch(e){}
    try{if(typeof drawLiquidityChart==="function" && document.querySelector(".liquidity-fold")?.open) drawLiquidityChart();}catch(e){}
    try{if(typeof drawMarginDebtChart==="function" && document.querySelector(".margin-debt-fold")?.open) drawMarginDebtChart();}catch(e){}
    try{if(typeof drawPolicyRateChart==="function") drawPolicyRateChart();}catch(e){}
  });
}
function arrangeUsHomeDashboard(){
  const dash=document.querySelector(".home-dashboard");
  if(!dash) return;
  let nest=dash.querySelector("#marketDetails");
  if(!nest){
    nest=document.createElement("div");
    nest.id="marketDetails";
  }
  const panel=dash.querySelector(".fed-policy-panel");
  if(panel) nest.appendChild(panel);
  dash.appendChild(nest);
}
arrangeUsHomeDashboard();
(function(){
  const home=$("#home"),btn=$("#marketViewBtn");if(!home)return;
  const apply=on=>{
    home.classList.toggle("market-data-view",on);
    if(on) revealHomeMarketCharts();
    if(!btn)return;
    const zh=btn.querySelector(".q-zh"),en=btn.querySelector(".q-en");
    if(zh)zh.textContent=on?"收合市場狀態":"展開市場狀態";
    if(en)en.textContent=on?"Hide market status":"Show market status";
  };
  apply(new URLSearchParams(location.search).get("view")==="market-data");
  if(btn)btn.onclick=()=>apply(!home.classList.contains("market-data-view"));
})();
try{drawHomeIndex();}catch(e){}

let liquidityKey='net_liquidity', liquidityDays=1096;
function drawLiquidityChart(key=liquidityKey,days=liquidityDays){
  const box=$("#liquidityChart");if(!box)return;let all={};try{all=JSON.parse(box.dataset.series||"{}")}catch(e){}
  const source=all[key]||[],end=source.length?new Date(source.at(-1)[0]+'T00:00:00Z'):null,cutoff=end?new Date(end.getTime()-days*86400000):null;
  const rows=cutoff?source.filter(r=>new Date(r[0]+'T00:00:00Z')>=cutoff):source, names={net_liquidity:['淨流動性','Net liquidity'],securities:['Fed 持有證券','Fed securities'],total_assets:['Fed 總資產','Fed total assets'],tga:['財政部現金','Treasury cash'],on_rrp:['隔夜逆回購','Overnight reverse repo'],bank_reserves:['銀行準備金','Bank reserves']};
  if(rows.length<2){box.innerHTML=`<div class="status">${LANG==='en'?'History is being prepared':'歷史資料正在整理'}</div>`;return}
  /* SVG 維持桌機與手機相同的 900×220 資料比例，避免手機把波動過度放大。
     手機端僅由 CSS 取消外層最小高度，讓容器跟著縮放後的 SVG 自然收合。 */
  const vals=rows.map(r=>Number(r[1])),W=900,H=220,L=72,R=22,T=12,B=27,
        lo=Math.min(...vals),hi=Math.max(...vals),pad=Math.max((hi-lo)*.08,1),ylo=lo-pad,yhi=hi+pad,span=yhi-ylo;
  const x=i=>L+i/(rows.length-1)*(W-L-R),y=v=>T+(yhi-v)/span*(H-T-B);
  const zhMoney=v=>{const neg=v<0?'−':'';v=Math.abs(v);if(v>=1e6)return neg+(v/1e6).toFixed(2).replace(/\.?0+$/,'')+'兆美元';return neg+(v/100).toFixed(1).replace(/\.0$/,'')+'億美元'};
  const enMoney=v=>'$'+(v/1e6).toFixed(2).replace(/\.?0+$/,'')+'T', money=v=>LANG==='en'?enMoney(v):zhMoney(v);
  const ticks=[yhi,(yhi+ylo)/2,ylo],grid=ticks.map(v=>`<line x1="${L}" x2="${W-R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--grounds)" stroke-dasharray="4 3"/><text x="${L-7}" y="${y(v)+3}" text-anchor="end" font-size="10" fill="var(--mocha)">${money(v)}</text>`).join('');
  const pts=vals.map((v,i)=>`${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' '),label=(names[key]||[key,key])[LANG==='en'?1:0];
  box.innerHTML=`<div class="liquidity-chart-read"></div><svg viewBox="0 0 ${W} ${H}" aria-label="${label}">${grid}<polyline points="${pts}" fill="none" stroke="var(--caramel-2)" stroke-width="2.5" stroke-linejoin="round"/><line class="liquidity-guide" y1="${T}" y2="${H-B}" stroke="var(--mocha)" opacity="0"/><circle class="liquidity-dot" r="4.5" fill="var(--caramel-2)" stroke="var(--foam)" stroke-width="2" opacity="0"/><text x="${L}" y="${H-6}" font-size="10" fill="var(--mocha)">${rows[0][0].slice(0,7)}</text><text x="${W-R}" y="${H-6}" text-anchor="end" font-size="10" fill="var(--mocha)">${rows.at(-1)[0].slice(0,7)}</text></svg>`;
  const svg=box.querySelector('svg'),read=box.querySelector('.liquidity-chart-read'),guide=box.querySelector('.liquidity-guide'),dot=box.querySelector('.liquidity-dot');
  if(!svg||!read||!guide||!dot)return;
  const show=clientX=>{const r=svg.getBoundingClientRect();if(!(r.width>=2))return;let i=Math.round((((clientX-r.left)/r.width*W)-L)/(W-L-R)*(rows.length-1));i=Math.max(0,Math.min(rows.length-1,i));const row=rows[i];if(!row)return;const gx=x(i),v=vals[i];read.textContent=`${row[0]}　${label}　${money(v)}`;guide.setAttribute('x1',gx);guide.setAttribute('x2',gx);guide.setAttribute('opacity','.45');dot.setAttribute('cx',gx);dot.setAttribute('cy',y(v));dot.setAttribute('opacity','1')};
  svg.addEventListener('pointerdown',e=>{e.preventDefault();svg.setPointerCapture(e.pointerId);show(e.clientX)});svg.addEventListener('pointermove',e=>{if(e.pointerType==='mouse'||svg.hasPointerCapture(e.pointerId))show(e.clientX)});svg.addEventListener('pointerup',e=>{if(svg.hasPointerCapture(e.pointerId))svg.releasePointerCapture(e.pointerId)});show(svg.getBoundingClientRect().right-(R/W)*svg.getBoundingClientRect().width);
}
document.querySelectorAll('[data-liquidity-days]').forEach(b=>b.onclick=()=>{liquidityDays=Number(b.dataset.liquidityDays);document.querySelectorAll('[data-liquidity-days]').forEach(x=>x.classList.toggle('on',x===b));drawLiquidityChart()});
document.querySelectorAll('.liquidity-fold').forEach(fold=>fold.addEventListener('toggle',()=>{if(fold.open)drawLiquidityChart()}));
try{if(document.querySelector('.liquidity-fold')?.open)drawLiquidityChart();}catch(e){}

let marginDebtMonths=0;
function selectMarginDebtRows(rows,months){
  if(!rows.length||!months)return rows;
  const monthIndex=p=>Number(p.slice(0,4))*12+Number(p.slice(5,7))-1;
  const cutoff=monthIndex(rows.at(-1)[0])-months;
  return rows.filter(r=>monthIndex(r[0])>=cutoff);
}
function drawMarginDebtChart(){
  const box=$("#marginDebtChart");if(!box)return;let rows=[];try{rows=JSON.parse(box.dataset.series||"[]")}catch(e){}
  rows=(rows||[]).map(r=>[String(r[0]||""),Number(r[1])]).filter(r=>r[0]&&Number.isFinite(r[1]));
  rows=selectMarginDebtRows(rows,marginDebtMonths);
  if(rows.length<2){box.innerHTML="<div class=\"status\">"+(LANG==="en"?"Margin history is being prepared":"融資歷史資料正在整理")+"</div>";return}
  const vals=rows.map(r=>r[1]),W=900,H=190,L=72,R=18,T=10,B=27,lo=Math.min(...vals),hi=Math.max(...vals),pad=Math.max((hi-lo)*.08,1000),ylo=lo-pad,yhi=hi+pad,span=Math.max(1,yhi-ylo);
  const x=i=>L+i/(rows.length-1)*(W-L-R),y=v=>T+(yhi-v)/span*(H-T-B);
  const money=v=>LANG==="en"?"$"+(v/1e6).toFixed(2)+"T":(v/1e6).toFixed(2)+"兆美元";
  const ticks=[yhi,(yhi+ylo)/2,ylo],grid=ticks.map(v=>"<line x1=\""+L+"\" x2=\""+(W-R)+"\" y1=\""+y(v)+"\" y2=\""+y(v)+"\" stroke=\"var(--grounds)\" stroke-dasharray=\"4 3\"/><text x=\""+(L-7)+"\" y=\""+(y(v)+3)+"\" text-anchor=\"end\" font-size=\"10\" fill=\"var(--mocha)\">"+money(v)+"</text>").join("");
  const pts=rows.map((r,i)=>x(i).toFixed(1)+","+y(r[1]).toFixed(1)).join(" ");
  box.innerHTML="<div class=\"margin-debt-read\"></div><svg viewBox=\"0 0 "+W+" "+H+"\" aria-label=\"FINRA US margin debt\">"+grid+"<polyline points=\""+pts+"\" fill=\"none\" stroke=\"var(--caramel-2)\" stroke-width=\"2.5\" stroke-linejoin=\"round\"/><line class=\"margin-debt-guide\" y1=\""+T+"\" y2=\""+(H-B)+"\" stroke=\"var(--mocha)\" opacity=\"0\"/><circle class=\"margin-debt-dot\" r=\"4.5\" fill=\"var(--caramel-2)\" stroke=\"var(--foam)\" stroke-width=\"2\" opacity=\"0\"/><text x=\""+L+"\" y=\""+(H-6)+"\" font-size=\"10\" fill=\"var(--mocha)\">"+rows[0][0]+"</text><text x=\""+(W-R)+"\" y=\""+(H-6)+"\" text-anchor=\"end\" font-size=\"10\" fill=\"var(--mocha)\">"+rows.at(-1)[0]+"</text></svg>";
  const svg=box.querySelector("svg"),read=box.querySelector(".margin-debt-read"),guide=box.querySelector(".margin-debt-guide"),dot=box.querySelector(".margin-debt-dot");
  if(!svg||!read||!guide||!dot)return;
  const show=clientX=>{const r=svg.getBoundingClientRect();if(!(r.width>=2))return;let i=Math.round((((clientX-r.left)/r.width*W)-L)/(W-L-R)*(rows.length-1));i=Math.max(0,Math.min(rows.length-1,i));const row=rows[i],gx=x(i);read.textContent=row[0]+"　"+(LANG==="en"?"Margin debt":"美股融資餘額")+"　"+money(row[1]);guide.setAttribute("x1",gx);guide.setAttribute("x2",gx);guide.setAttribute("opacity",".45");dot.setAttribute("cx",gx);dot.setAttribute("cy",y(row[1]));dot.setAttribute("opacity","1")};
  svg.addEventListener("pointerdown",e=>{e.preventDefault();svg.setPointerCapture(e.pointerId);show(e.clientX)});svg.addEventListener("pointermove",e=>{if(e.pointerType==="mouse"||svg.hasPointerCapture(e.pointerId))show(e.clientX)});svg.addEventListener("pointerup",e=>{if(svg.hasPointerCapture(e.pointerId))svg.releasePointerCapture(e.pointerId)});show(svg.getBoundingClientRect().right-(R/W)*svg.getBoundingClientRect().width);
}
document.querySelectorAll('[data-margin-months]').forEach(b=>b.onclick=()=>{marginDebtMonths=Number(b.dataset.marginMonths);document.querySelectorAll('[data-margin-months]').forEach(x=>{x.classList.toggle('on',x===b);x.setAttribute('aria-pressed',String(x===b))});drawMarginDebtChart()});
document.querySelectorAll(".margin-debt-fold").forEach(fold=>fold.addEventListener("toggle",()=>{if(fold.open)drawMarginDebtChart()}));
try{if(document.querySelector(".margin-debt-fold")?.open)drawMarginDebtChart();}catch(e){}


function drawPolicyRateChart(){
  const box=$("#policyRateChart");if(!box)return;let all={};try{all=JSON.parse(box.dataset.series||"{}")}catch(e){}
  const effr=all.effr||[],iorb=all.iorb||[],dates=[...new Set([...effr,...iorb].map(r=>r[0]))].sort();
  if(dates.length<2){box.innerHTML=`<div class="status">${LANG==='en'?'History is being prepared':'一年歷史資料正在整理'}</div>`;return}
  const byDate=rows=>Object.fromEntries(rows.map(r=>[r[0],Number(r[1])])),e=byDate(effr),i=byDate(iorb),vals=[...effr,...iorb].map(r=>Number(r[1]));
  const W=900,H=150,L=42,R=18,T=8,B=24,lo=Math.min(...vals),hi=Math.max(...vals),pad=Math.max((hi-lo)*.12,.08),ylo=lo-pad,yhi=hi+pad,span=Math.max(.01,yhi-ylo);
  const x=n=>L+n/(dates.length-1)*(W-L-R),y=v=>T+(yhi-v)/span*(H-T-B);
  // IORB 僅在利率設定生效日才可能有新觀察值；以最近一次有效值補到
  // 每個 EFFR 日期，讓「利率未變」的期間保持水平並延伸到圖表最後一天。
  const valueAt=(map,index)=>{for(let n=index;n>=0;n--){const v=map[dates[n]];if(Number.isFinite(v))return v}return null};
  const pointsFor=map=>dates.map((date,index)=>{const value=valueAt(map,index);return value===null?null:`${x(index).toFixed(1)},${y(value).toFixed(1)}`}).filter(Boolean).join(' ');
  const ticks=[yhi,(yhi+ylo)/2,ylo],grid=ticks.map(v=>`<line x1="${L}" x2="${W-R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--grounds)" stroke-dasharray="4 3"/><text x="${L-6}" y="${y(v)+3}" text-anchor="end" font-size="10" fill="var(--mocha)">${v.toFixed(2)}%</text>`).join('');
  box.innerHTML=`<div class="policy-rate-read"></div><svg viewBox="0 0 ${W} ${H}" aria-label="One-year EFFR and IORB history">${grid}<polyline points="${pointsFor(e)}" fill="none" stroke="var(--caramel-2)" stroke-width="2.4"/><polyline points="${pointsFor(i)}" fill="none" stroke="var(--up)" stroke-width="2.1"/><line class="policy-rate-guide" y1="${T}" y2="${H-B}" stroke="var(--mocha)" opacity="0"/><text x="${L}" y="${H-5}" font-size="10" fill="var(--mocha)">${dates[0].slice(0,7)}</text><text x="${W-R}" y="${H-5}" text-anchor="end" font-size="10" fill="var(--mocha)">${dates.at(-1).slice(0,7)}</text></svg>`;
  const svg=box.querySelector('svg'),read=box.querySelector('.policy-rate-read'),guide=box.querySelector('.policy-rate-guide');
  if(!svg||!read||!guide)return;
  const show=clientX=>{const r=svg.getBoundingClientRect();if(!(r.width>=2))return;let n=Math.round((((clientX-r.left)/r.width*W)-L)/(W-L-R)*(dates.length-1));n=Math.max(0,Math.min(dates.length-1,n));const ev=valueAt(e,n),iv=valueAt(i,n),gx=x(n);read.textContent=`${dates[n]}　EFFR ${ev===null?'—':ev.toFixed(2)+'%'}　IORB ${iv===null?'—':iv.toFixed(2)+'%'}`;guide.setAttribute('x1',gx);guide.setAttribute('x2',gx);guide.setAttribute('opacity','.45')};
  svg.addEventListener('pointerdown',e=>{e.preventDefault();svg.setPointerCapture(e.pointerId);show(e.clientX)});svg.addEventListener('pointermove',e=>{if(e.pointerType==='mouse'||svg.hasPointerCapture(e.pointerId))show(e.clientX)});svg.addEventListener('pointerup',e=>{if(svg.hasPointerCapture(e.pointerId))svg.releasePointerCapture(e.pointerId)});show(svg.getBoundingClientRect().right-(R/W)*svg.getBoundingClientRect().width);
}
try{drawPolicyRateChart();}catch(e){}

function drawFiscalTrend(trend,key,unit){
  const box=trend.querySelector('.fiscal-trend-chart');if(!box)return;let all={};try{all=JSON.parse(box.dataset.series||'{}')}catch(e){}
  const rows=(all[key]||[]).map(r=>[r[0],Number(r[1])]).filter(r=>r[0]&&Number.isFinite(r[1]));
  if(rows.length<2){box.innerHTML=`<div class="status">${LANG==='en'?'Released history is being prepared':'已公布歷史資料正在整理'}</div>`;return}
  const W=900,H=145,L=65,R=18,T=8,B=24,vals=rows.map(r=>r[1]),lo=Math.min(...vals),hi=Math.max(...vals),pad=Math.max((hi-lo)*.1,unit==='percent'?.12:unit==='money'?1e10:1),ylo=lo-pad,yhi=hi+pad,span=Math.max(.01,yhi-ylo);
  const x=n=>L+n/(rows.length-1)*(W-L-R),y=v=>T+(yhi-v)/span*(H-T-B),money=v=>{const sign=v<0?'−':'';const abs=Math.abs(v);return sign+(abs>=1e12?(abs/1e12).toFixed(2)+'T':(abs/1e9).toFixed(1)+'B')},format=v=>unit==='percent'?v.toFixed(2)+'%':money(v);
  const ticks=[yhi,(yhi+ylo)/2,ylo],grid=ticks.map(v=>`<line x1="${L}" x2="${W-R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--grounds)" stroke-dasharray="4 3"/><text x="${L-6}" y="${y(v)+3}" text-anchor="end" font-size="10" fill="var(--mocha)">${format(v)}</text>`).join('');
  const pts=rows.map((r,n)=>`${x(n).toFixed(1)},${y(r[1]).toFixed(1)}`).join(' ');
  box.innerHTML=`<div class="fiscal-trend-read"></div><svg viewBox="0 0 ${W} ${H}" aria-label="Fiscal trend">${grid}<polyline points="${pts}" fill="none" stroke="var(--caramel-2)" stroke-width="2.4" stroke-linejoin="round"/><line class="fiscal-trend-guide" y1="${T}" y2="${H-B}" stroke="var(--mocha)" opacity="0"/><circle class="fiscal-trend-dot" r="4" fill="var(--caramel-2)" stroke="var(--foam)" stroke-width="1.5" opacity="0"/><text x="${L}" y="${H-5}" font-size="10" fill="var(--mocha)">${rows[0][0].slice(0,7)}</text><text x="${W-R}" y="${H-5}" text-anchor="end" font-size="10" fill="var(--mocha)">${rows.at(-1)[0].slice(0,7)}</text></svg>`;
  const svg=box.querySelector('svg'),read=box.querySelector('.fiscal-trend-read'),guide=box.querySelector('.fiscal-trend-guide'),dot=box.querySelector('.fiscal-trend-dot');
  if(!svg||!read||!guide||!dot)return;
  const show=clientX=>{const r=svg.getBoundingClientRect();if(!(r.width>=2))return;let n=Math.round((((clientX-r.left)/r.width*W)-L)/(W-L-R)*(rows.length-1));n=Math.max(0,Math.min(rows.length-1,n));const row=rows[n];if(!row)return;const gx=x(n);read.textContent=`${row[0]}　${format(row[1])}`;guide.setAttribute('x1',gx);guide.setAttribute('x2',gx);guide.setAttribute('opacity','.45');dot.setAttribute('cx',gx);dot.setAttribute('cy',y(row[1]));dot.setAttribute('opacity','1')};
  svg.addEventListener('pointerdown',e=>{e.preventDefault();svg.setPointerCapture(e.pointerId);show(e.clientX)});svg.addEventListener('pointermove',e=>{if(e.pointerType==='mouse'||svg.hasPointerCapture(e.pointerId))show(e.clientX)});svg.addEventListener('pointerup',e=>{if(svg.hasPointerCapture(e.pointerId))svg.releasePointerCapture(e.pointerId)});show(svg.getBoundingClientRect().right-(R/W)*svg.getBoundingClientRect().width);
}
document.querySelectorAll('.fiscal-trend').forEach(trend=>{const buttons=[...trend.querySelectorAll('[data-fiscal-key]')],select=button=>{buttons.forEach(x=>x.classList.toggle('on',x===button));drawFiscalTrend(trend,button.dataset.fiscalKey,button.dataset.fiscalUnit)};buttons.forEach(button=>button.onclick=()=>select(button));if(buttons[0])select(buttons[0])});
document.querySelectorAll('.policy-detail-fold').forEach(fold=>fold.addEventListener('toggle',()=>{if(!fold.open)return;try{drawPolicyRateChart();}catch(e){}fold.querySelectorAll('.fiscal-trend').forEach(trend=>{const on=trend.querySelector('[data-fiscal-key].on')||trend.querySelector('[data-fiscal-key]');if(on)try{drawFiscalTrend(trend,on.dataset.fiscalKey,on.dataset.fiscalUnit);}catch(e){}});}));

/* ---- 大盤詳細數據：市場寬度的歷史折線圖 ----
   ⚠️ **展開才抓**，收合再展開不重複請求（照台股版 baro-box 的做法）。
      首頁每個訪客都會載入，不能一進來就打 API。
   ⚠️ 折線圖用**內嵌 SVG 自己畫**，不引外部圖表庫 ——
      這個專案刻意只有 flask/requests/gunicorn，前端也維持零依賴。 */
const brBox = $("#brBox");
brBox && brBox.addEventListener("toggle", () => {
  if (!brBox.open || brBox.dataset.loaded) return;
  brBox.dataset.loaded = "1";
  /* 新首頁已顯示市場寬度與指數中位數；收合區只保留市場階段，避免觀點二、三重複。 */
  $("#brStatus").textContent = "";
  return;
  $("#brStatus").textContent = t("br.loading", "載入中…");
  fetch("/api/breadth", { headers: { "X-App-Token": APP_TOKEN } })
    .then(r => r.json())
    .then(j => {
      if (!j.ok) throw new Error(j.error || "no data");
      $("#brStatus").textContent = "";
      $("#brBody").innerHTML = breadthHtml(j);
      wireBreadthHover(j);        /* ⚠️ innerHTML 之後才綁，元素這時才存在 */
    })
    .catch(() => {
      /* ⚠️ 讀不到就整塊收掉，**不要顯示「無法判斷」** —— 那看起來像壞掉。 */
      brBox.style.display = "none";
    });
});

/* 大盤折線圖的游標互動：顯示日期、指數與相對三年中位數的位置。
   ⚠️ 用 pointer 事件（滑鼠與觸控共用一套），不要分別綁 mouse/touch。
   ⚠️ SVG 是 width:100% 縮放的，**client 座標不等於 viewBox 座標**，
      一定要用 getBoundingClientRect() 換算，否則在手機上會整個對不準。 */
function wireBreadthHover(j){
  const svg = $("#brSvg"), read = $("#brRead"),
        guide = $("#brGuide"), dot = $("#brDot");
  if (!svg || !read) return;
  const S = j.market_series || [];
  if (!S.length) return;
  const PAD_L = +svg.dataset.padl, PAD_R = +svg.dataset.padr,
        PAD_T = +svg.dataset.padt, PAD_B = +svg.dataset.padb,
        W = +svg.dataset.w, H = +svg.dataset.h;
  const iw = W - PAD_L - PAD_R, ih = H - PAD_T - PAD_B;
  const ymin = +svg.dataset.ymin, ymax = +svg.dataset.ymax;
  const xOf = i => PAD_L + (S.length < 2 ? 0 : i / (S.length - 1) * iw);
  const yOf = v => PAD_T + (ymax - v) / Math.max(.01, ymax - ymin) * ih;

  const fmt = (d, close, pct) => (LANG === "en")
    ? `${d} · ${Number(close).toLocaleString()} · ${pct >= 0 ? "+" : ""}${pct.toFixed(1)}% vs 3y median`
    : `${d} · ${Number(close).toLocaleString()} · 相對三年中位數 ${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%`;
  /* 沒在指的時候顯示最新一天，不要留白 */
  const rest = () => {
    read.textContent = fmt(S[S.length - 1][0], S[S.length - 1][1], S[S.length - 1][2]);
    guide.setAttribute("opacity", "0");
    dot.setAttribute("opacity", "0");
  };
  rest();

  function at(clientX){
    const r = svg.getBoundingClientRect();
    const vx = (clientX - r.left) / r.width * W;          // client → viewBox
    let i = Math.round((vx - PAD_L) / iw * (S.length - 1));
    i = Math.max(0, Math.min(S.length - 1, i));
    const [d, close, pct] = S[i];
    read.textContent = fmt(d, close, pct);
    const gx = xOf(i).toFixed(1);
    guide.setAttribute("x1", gx); guide.setAttribute("x2", gx);
    guide.setAttribute("opacity", ".35");
    dot.setAttribute("cx", gx); dot.setAttribute("cy", yOf(pct).toFixed(1));
    dot.setAttribute("opacity", "1");
  }
  svg.addEventListener("pointermove", e => { e.preventDefault(); at(e.clientX); });
  svg.addEventListener("pointerdown", e => { e.preventDefault(); at(e.clientX); });
  svg.addEventListener("pointerleave", rest);
  svg.addEventListener("pointercancel", rest);
}

/* 今日快照：站上 50／150／200MA 的家數 ＋ 創 60 日新高家數。
   首頁標示為季線 50MA、半年線 150MA、年線 200MA。
   📌 折線圖看的是「150MA 寬度的歷史走勢」，這裡看的是「今天各條線的橫斷面」——
      兩者互補：一個回答「現在算高還是低」，一個回答「現在是誰在撐」。 */
function maSnapshotHtml(j){
  const s = j.snapshot || {}, recent = recentReturnHtml(j.market_counts);
  if ((!s.rows || !s.rows.length) && !recent) return "";
  /* 美股慣例：漲綠跌紅（跟台股相反，不要照抄台股配色） */
  const col = (v, mid) => v >= mid ? "#1e8e4e" : "#c0392b";
  let h = `<div class="card"><h2>${LANG==="en"?"View 2 · Market breadth":"觀點二：市場寬度分析"}</h2>`;
  h += `<div style="font-size:13px;color:#666;margin-bottom:8px">
    ${t("br.snapIntro","指數會被少數權值股撐住。這裡看的是「有多少家個股真的站在趨勢上」——指數與寬度背離時，通常是寬度先說實話。")}</div>`;
  h += recent;
  if (!s.rows || !s.rows.length) {
    return h + `<div style="font-size:13px;color:#999">${t("br.nodata","市場寬度更新中…")}</div></div>`;
  }
  h += `<div style="margin-top:4px;font-size:14px;color:#666">${LANG==="en"?"Top 300 by market cap: stocks above each average":"市值前 300 大：站上均線的家數"}</div>`;
  for (const r of s.rows) {
    if (r.pct === null || r.pct === undefined) {
      h += `<div class="baro-row"><span>${t("br.above","站上")} ${r.label}</span>
            <span style="color:#999">${t("br.nodata","資料不足")}</span></div>`;
      continue;
    }
    h += `<div class="baro-row"><span>${t("br.above","站上")} ${r.label}</span>`+
         `<b style="color:${col(r.pct,50)}">${r.above} / ${r.base}　${r.pct}%</b></div>`;
  }
  const nh = s.newhigh;
  if (nh && nh.pct !== null && nh.pct !== undefined) {
    /* ⚠️ 創新高的門檻用 20% 不是 50% —— 它本來就不會過半，
       用 50% 當分界會永遠是紅的。 */
    h += `<div class="baro-row"><span>${t("br.nh","創 "+nh.window+" 日新高")}</span>`+
         `<b style="color:${col(nh.pct,20)}">${nh.above} / ${nh.base}　${nh.pct}%</b></div>`;
  }
  /* ⚠️⚠️ 分母不一樣一定要講。新上市的股票湊不滿 200 天，
     不列入 200MA 的分母；不說明的話讀者會以為三條線可以直接互比。 */
  h += `<div style="font-size:12px;color:#999;line-height:1.7;margin-top:6px">
    ${t("br.snapNote","分母是「有足夠交易日可以計算該均線」的家數，所以三條線的分母可能不同（新上市股票可能湊不滿 200 天）。創新高採 2% 容差（收盤達 60 日高點的 98% 即算）。均線家數看「還站在趨勢上」，創新高家數看「正在突破」——後者通常掉得更早，因為它需要新的買盤。")}
    ${s.date ? "<br>" + t("br.snapAsOf","資料日期") + " " + s.date : ""}</div></div>`;
  return h;
}

/* 市值前 300 大的三年家數趨勢。三張圖共用日期範圍與 0~300 刻度，
   才能直接比較不同條件的擴散／收縮，而不會被各圖自動縮放誤導。 */
function recentReturnHtml(m){
  const q=m&&m.recent_returns, rows=q&&q.rows||[];
  if(!rows.length)return "";
  const sign=v=>`${Number(v)>=0?"+":""}${Number(v).toFixed(2)}%`;
  const ease=p=>p>=65
    ?(LANG==="en"?"Most stocks rose; stock selection was relatively easy.":"多數個股上漲，這段期間選股相對容易。")
    :p>=55?(LANG==="en"?"More than half rose; stock selection leaned easier.":"上漲家數過半，這段期間選股偏容易。")
    :p>=45?(LANG==="en"?"Advancers and decliners were balanced; results were mixed.":"漲跌家數接近，這段期間選股結果分化。")
    :(LANG==="en"?"Most stocks fell; stock selection was difficult.":"多數個股下跌，這段期間選股較困難。");
  const strength=v=>v>=5
    ?(LANG==="en"?"The median gain was strong.":"個股中位漲幅明顯。")
    :v>0?(LANG==="en"?"The median stock posted a moderate gain.":"個股中位報酬溫和上漲。")
    :v>-5?(LANG==="en"?"The median stock declined moderately.":"個股中位報酬溫和下跌。")
    :(LANG==="en"?"The median decline was pronounced.":"個股中位跌幅明顯。");
  const body=rows.map(r=>`<div style="padding:9px 0;border-top:1px solid rgba(120,90,65,.12)">
    <div style="display:flex;justify-content:space-between;gap:12px;align-items:baseline">
      <b>${LANG==="en"?`Past ${r.days} sessions`:`過去 ${r.days} 個交易日`}</b>
      <span style="font-family:var(--font-num);color:var(--mocha)">${r.winners} / ${r.base} ${LANG==="en"?"stocks up":"檔上漲"} · ${r.win_pct}%</span>
    </div>
    <div style="font-size:13px;line-height:1.7;margin-top:3px">${ease(Number(r.win_pct))} ${strength(Number(r.median_return))}</div>
    <div style="font-size:12px;color:#888">${LANG==="en"?"Median stock return":"個股報酬中位數"} <b style="color:${Number(r.median_return)>=0?'#1e8e4e':'#c0392b'}">${sign(r.median_return)}</b></div>
  </div>`).join("");
  return `<div style="margin:12px 0 16px;padding:12px 14px;border-radius:var(--radius-element);background:rgba(255,255,255,.48)">
    <b>${LANG==="en"?"Recent stock-selection environment (backward-looking)":"近期選股環境（回顧）"}</b>${body}
    <div style="font-size:11.5px;color:#999;line-height:1.6">${LANG==="en"?"Based on the current top 300 stocks. This summarizes realised returns and does not predict future performance.":`資料截至 ${q.as_of||"—"}，以目前市值前 300 大為樣本；只總結已實現的過去報酬，不預測未來。`}</div></div>`;
}

function marketCountHtml(j){
  const m = j.market_counts, series = m && m.series;
  if (!series) return "";
  const defs = [
    ["strict10", LANG === "en" ? "Strict bullish and above 10MA" : "嚴格多頭排列且站上 10 日線"],
    ["above100", LANG === "en" ? "Price above 100MA" : "股價站上 100 日線"],
    ["above150", LANG === "en" ? "Price above 150MA" : "股價站上 150 日線"]
  ];
  const W=560,H=132,L=30,R=8,T=8,B=18, max=Math.max(1,Number(m.universe)||300);
  const y=v=>T+(max-v)/max*(H-T-B);
  const chart=(key,title)=>{
    const S=series[key]||[];
    if(!S.length)return "";
    const x=i=>L+(S.length<2?0:i/(S.length-1)*(W-L-R));
    const pts=S.map((r,i)=>`${x(i).toFixed(1)},${y(r[1]).toFixed(1)}`).join(" ");
    const first=S[0][0],last=S[S.length-1][0],cur=S[S.length-1][1];
    return `<div style="margin:0 0 18px">
      <div style="display:flex;justify-content:space-between;gap:12px;font-size:13px;margin-bottom:3px">
        <b>${title}</b><span id="mcRead-${key}" style="font-family:var(--font-num);color:var(--mocha)">${last} · ${cur}</span>
      </div>
      <svg class="mcSvg" data-key="${key}" viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;touch-action:none">
        <text x="${L-4}" y="${y(max)+3}" text-anchor="end" font-size="9" fill="#aaa">${max}</text>
        <text x="${L-4}" y="${y(0)+3}" text-anchor="end" font-size="9" fill="#aaa">0</text>
        <line x1="${L}" x2="${W-R}" y1="${y(0)}" y2="${y(0)}" stroke="#ddd"/>
        <polyline points="${pts}" fill="none" stroke="var(--caramel-2)" stroke-width="1.7" stroke-linejoin="round"/>
        <line class="mcGuide" y1="${T}" y2="${H-B}" stroke="var(--mocha)" opacity="0"/>
        <circle class="mcDot" r="3.2" fill="var(--espresso)" opacity="0"/>
        <text x="${L}" y="${H-4}" font-size="9" fill="#aaa">${first}</text>
        <text x="${W-R}" y="${H-4}" text-anchor="end" font-size="9" fill="#aaa">${last}</text>
      </svg></div>`;
  };
  return `<div class="card"><h2>${LANG==="en"?"Market stock counts · 3 years":"大盤家數走勢 · 三年"}</h2>`+
    recentReturnHtml(m)+
    defs.map(d=>chart(d[0],d[1])).join("")+
    `<div style="font-size:12px;color:#999">${LANG==="en"?"Same top-300 universe, date range and vertical scale across all three charts.":"三張圖統一使用市值前 300 大、三年日期範圍與相同縱軸刻度。"}</div></div>`;
}

function wireMarketCountHover(j){
  const m=j.market_counts, all=m&&m.series;
  if(!all)return;
  document.querySelectorAll(".mcSvg").forEach(svg=>{
    const key=svg.dataset.key,S=all[key]||[],read=$("#mcRead-"+key);
    if(!S.length||!read)return;
    const W=560,H=132,L=30,R=8,T=8,B=18,max=Math.max(1,Number(m.universe)||300);
    const x=i=>L+(S.length<2?0:i/(S.length-1)*(W-L-R));
    const y=v=>T+(max-v)/max*(H-T-B),guide=svg.querySelector(".mcGuide"),dot=svg.querySelector(".mcDot");
    const rest=()=>{const r=S[S.length-1];read.textContent=`${r[0]} · ${r[1]}`;guide.setAttribute("opacity","0");dot.setAttribute("opacity","0");};
    const at=clientX=>{const r=svg.getBoundingClientRect(),vx=(clientX-r.left)/r.width*W;
      let i=Math.round((vx-L)/(W-L-R)*(S.length-1));i=Math.max(0,Math.min(S.length-1,i));
      const row=S[i],gx=x(i).toFixed(1);read.textContent=`${row[0]} · ${row[1]}`;
      guide.setAttribute("x1",gx);guide.setAttribute("x2",gx);guide.setAttribute("opacity",".35");
      dot.setAttribute("cx",gx);dot.setAttribute("cy",y(row[1]).toFixed(1));dot.setAttribute("opacity","1");};
    svg.addEventListener("pointermove",e=>{e.preventDefault();at(e.clientX)});
    svg.addEventListener("pointerdown",e=>{e.preventDefault();at(e.clientX)});
    svg.addEventListener("pointerleave",rest);svg.addEventListener("pointercancel",rest);rest();
  });
}

function breadthHtmlLegacy(j){
  const S = j.series || [];
  if (!S.length) return maSnapshotHtml(j);   /* 折線圖沒資料時，至少把快照顯示出來 */
  const W = 560, H = 150, PAD_L = 30, PAD_R = 8, PAD_T = 10, PAD_B = 18;
  const iw = W - PAD_L - PAD_R, ih = H - PAD_T - PAD_B;
  const x = i => PAD_L + (S.length < 2 ? 0 : i / (S.length - 1) * iw);
  const y = v => PAD_T + (100 - v) / 100 * ih;   /* 寬度固定 0~100%，不自動縮放 */
  const pts = S.map((r, i) => x(i).toFixed(1) + "," + y(r[1]).toFixed(1)).join(" ");
  /* 頂部／洗盤兩條門檻線：折線圖的重點是「現在離門檻多遠」，不是絕對值 */
  const line = (v, c, lb) =>
    `<line x1="${PAD_L}" x2="${W - PAD_R}" y1="${y(v).toFixed(1)}" y2="${y(v).toFixed(1)}"
       stroke="${c}" stroke-width="1" stroke-dasharray="4 3" opacity=".7"/>
     <text x="${PAD_L - 4}" y="${(y(v) + 3).toFixed(1)}" text-anchor="end"
       font-size="9" fill="${c}" font-family="var(--font-num)">${lb}</text>`;
  const yr = v =>
    `<text x="${PAD_L - 4}" y="${(y(v) + 3).toFixed(1)}" text-anchor="end"
       font-size="9" fill="#aaa" font-family="var(--font-num)">${v}</text>`;
  const first = S[0][0], last = S[S.length - 1][0];
  const cur = S[S.length - 1][1];

  /* ⚠️ 幾何參數要交給 hover 用，寫成 data-* 掛在 svg 上，
     不要在兩處各算一次 —— 那遲早會不一致。 */
  const svg = `<div id="brRead" style="font-family:var(--font-num);font-size:12px;
      color:var(--mocha);height:16px;margin-bottom:2px"></div>
    <svg id="brSvg" viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;
      touch-action:none"
      data-padl="${PAD_L}" data-padr="${PAD_R}" data-padt="${PAD_T}" data-padb="${PAD_B}"
      data-w="${W}" data-h="${H}">
    ${yr(0)}${yr(50)}${yr(100)}
    <line x1="${PAD_L}" x2="${W - PAD_R}" y1="${y(50)}" y2="${y(50)}"
      stroke="#ddd" stroke-width="1"/>
    ${line(j.top, "#CB4B3A", j.top + "%")}
    ${line(j.wash, "#4A7C64", j.wash + "%")}
    <polyline points="${pts}" fill="none" stroke="var(--caramel-2)"
      stroke-width="1.6" stroke-linejoin="round"/>
    <circle cx="${x(S.length - 1).toFixed(1)}" cy="${y(cur).toFixed(1)}" r="2.8"
      fill="var(--caramel-2)"/>
    <line id="brGuide" y1="${PAD_T}" y2="${H - PAD_B}" stroke="var(--mocha)"
      stroke-width="1" opacity="0"/>
    <circle id="brDot" r="3.2" fill="var(--espresso)" opacity="0"/>
    <text x="${PAD_L}" y="${H - 4}" font-size="9" fill="#aaa"
      font-family="var(--font-num)">${first}</text>
    <text x="${W - PAD_R}" y="${H - 4}" text-anchor="end" font-size="9" fill="#aaa"
      font-family="var(--font-num)">${last}</text>
  </svg>`;

  const kv = (k, v) =>
    `<div style="display:flex;justify-content:space-between;padding:3px 0;
       font-size:13px"><span style="color:var(--mocha)">${k}</span>
       <b style="font-family:var(--font-num)">${v}</b></div>`;

  const head = (LANG === "en")
    ? `% of constituents above their own ${j.breadth_ma}-day average`
    : `成分股站上自己 ${j.breadth_ma} 日均線的比例`;

  /* 指數收盤價。⚠️ 指數與寬度的日期常常差一天（FRED 慢一個交易日），
     所以**各自標各自的日期**，不要共用一個。 */
  let idxHtml = "";
  if (j.idx){
    const q = j.idx;
    const col = q.close > q.ma100 ? "#CB4B3A" : "#4A7C64";
    idxHtml =
      `<div style="font-size:12.5px;color:var(--mocha);margin:2px 0 6px">`
      + (LANG === "en" ? "Nasdaq Composite" : "納斯達克綜合指數")
      + ` <span style="font-family:var(--font-num)">${q.date}</span></div>`
      + `<div style="display:flex;align-items:baseline;gap:10px;margin-bottom:12px">`
      + `<b style="font-family:var(--font-num);font-size:24px;color:var(--espresso)">`
      + q.close.toLocaleString() + `</b>`
      + `<span style="font-size:12.5px;color:${col}">50MA ${q.ma50.toLocaleString()}`
      + ` (${q.gap50 > 0 ? "+" : ""}${q.gap50}%) · 100MA ${q.ma100.toLocaleString()}`
      + ` (${q.gap100 > 0 ? "+" : ""}${q.gap100}%)</span></div>`;
  }

  /* ⚠️ 分位數要一起顯示。單看「72%」不知道那是高是低。
     ⚠️⚠️ **但一定要把區間講出來。** 這裡的分位數只涵蓋圖上這 ${j.span_years} 年，
        而門檻 85%／30% 是用 **10 年回測**訂的 —— 母體不同。
        寫成「歷史中位數」會讓人拿短區間的分位數去比長區間的門檻，結論會錯。 */
  const span = (LANG === "en") ? `${j.span_years}y` : `近 ${j.span_years} 年`;
  const stats =
    kv(LANG === "en" ? "Current" : "目前寬度",
       j.cur + "%  (P" + j.cur_pct + " / " + span + ")") +
    kv(LANG === "en" ? `Lowest in ${j.wash_look} days` : `近 ${j.wash_look} 日最低`,
       j.wash_min + "%") +
    kv(LANG === "en" ? `Median (${span})` : `${span}中位數`, j.p["50"] + "%") +
    kv(LANG === "en" ? `P25 / P75 (${span})` : `${span} P25 ／ P75`,
       j.p["25"] + "% / " + j.p["75"] + "%");

  const note = (LANG === "en")
    ? `<p style="font-size:12px;color:var(--mocha);line-height:1.8;margin:10px 0 0">
       The red line is the <b>top threshold (${j.top}%)</b>; the green line is the
       <b>washout threshold (${j.wash}%)</b>. This breadth chart is independent of the
       five-stage label; the label uses the index's 5/10/20/60/120-day MA alignment and distance.<br>
       Percentiles above cover the ${j.span_years} years shown here; the
       ${j.top}%/${j.wash}% thresholds were set from a 10-year backtest.<br>
       Historical breadth is recalculated using today's constituents, so earlier
       values may be biased upward (survivorship bias).</p>`
    : `<p style="font-size:12px;color:var(--mocha);line-height:1.8;margin:10px 0 0">
       紅線是<b>頂部門檻 ${j.top}%</b>，綠線是<b>洗盤門檻 ${j.wash}%</b>。
       這張寬度圖與四階段標籤分開判讀；四階段改用大盤 5／10／20／60／120 日均線排列與乖離。
       150MA 寬度只描述有多少成分股仍站在中長期趨勢上。<br>
       ⚠️ 上面的分位數只涵蓋圖上這 ${j.span_years} 年；
       ${j.top}%／${j.wash}% 的門檻是用 10 年回測訂的，兩者母體不同。<br>
       歷史寬度以今日成分股回算，較早數值可能因存活者偏誤而偏高。</p>`;

  /* 今日快照放在折線圖之後：先看「歷史上算高還是低」，再看「今天是誰在撐」。 */
  return idxHtml
       + marketCountHtml(j)
       + `<div style="font-size:12.5px;color:var(--mocha);margin:2px 0 6px">${head}</div>`
       + svg + `<div style="margin-top:10px">${stats}</div>` + note
       + maSnapshotHtml(j);
}

/* 近三年納斯達克綜合指數。縱軸不是一般報酬率：三年價格中位數固定為 0%，
   每一天顯示相對該中位數的位置；圖頂就是三年最高點。 */
function breadthHtml(j){
  const S = j.market_series || [];
  let idxHtml = "";
  if (j.idx){
    const q=j.idx, col=q.close>q.ma100?"#CB4B3A":"#4A7C64";
    idxHtml=`<div style="font-size:12.5px;color:var(--mocha);margin:2px 0 6px">${LANG==="en"?"Nasdaq Composite":"納斯達克綜合指數"} <span style="font-family:var(--font-num)">${q.date}</span></div>
      <div style="display:flex;align-items:baseline;gap:10px;margin-bottom:12px;flex-wrap:wrap">
      <b style="font-family:var(--font-num);font-size:24px;color:var(--espresso)">${q.close.toLocaleString()}</b>
      <span style="font-size:12.5px;color:${col}">50MA ${q.ma50.toLocaleString()} (${q.gap50>0?"+":""}${q.gap50}%) · 100MA ${q.ma100.toLocaleString()} (${q.gap100>0?"+":""}${q.gap100}%)</span></div>`;
  }
  if (!S.length) return maSnapshotHtml(j);

  const W=560,H=178,L=46,R=10,T=14,B=22,iw=W-L-R,ih=H-T-B;
  const pcts=S.map(r=>Number(r[2]));
  const ymin=Math.min(0,...pcts), ymax=Math.max(0,...pcts);
  const span=Math.max(.01,ymax-ymin);
  const x=i=>L+(S.length<2?0:i/(S.length-1)*iw);
  const y=v=>T+(ymax-v)/span*ih;
  const pts=S.map((r,i)=>`${x(i).toFixed(1)},${y(r[2]).toFixed(1)}`).join(" ");
  const pct=v=>`${v>0?"+":""}${Number(v).toFixed(1)}%`;
  const first=S[0][0], last=S[S.length-1][0], cur=S[S.length-1];
  const axis=(v,label)=>`<text x="${L-5}" y="${(y(v)+3).toFixed(1)}" text-anchor="end" font-size="9" fill="#888" font-family="var(--font-num)">${label}</text>`;
  const chart=`<div class="card"><h2>${LANG==="en"?"View 3 · Nasdaq position over 3 years":"觀點三：大盤近三年位置"}</h2>
    ${idxHtml}
    <div id="brRead" style="font-family:var(--font-num);font-size:12px;color:var(--mocha);height:18px;margin-bottom:3px"></div>
    <svg id="brSvg" viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;touch-action:none"
      data-padl="${L}" data-padr="${R}" data-padt="${T}" data-padb="${B}" data-w="${W}" data-h="${H}" data-ymin="${ymin}" data-ymax="${ymax}">
      ${axis(ymax,pct(ymax))}${axis(0,"0%")}${ymin<0?axis(ymin,pct(ymin)):""}
      <line x1="${L}" x2="${W-R}" y1="${y(0)}" y2="${y(0)}" stroke="var(--mocha)" stroke-width="1.2" opacity=".55"/>
      <polyline points="${pts}" fill="none" stroke="var(--caramel-2)" stroke-width="1.8" stroke-linejoin="round"/>
      <circle cx="${x(S.length-1).toFixed(1)}" cy="${y(cur[2]).toFixed(1)}" r="2.8" fill="var(--caramel-2)"/>
      <line id="brGuide" y1="${T}" y2="${H-B}" stroke="var(--mocha)" stroke-width="1" opacity="0"/>
      <circle id="brDot" r="3.2" fill="var(--espresso)" opacity="0"/>
      <text x="${L}" y="${H-4}" font-size="9" fill="#aaa">${first}</text>
      <text x="${W-R}" y="${H-4}" text-anchor="end" font-size="9" fill="#aaa">${last}</text>
    </svg>
    <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:10px;font-size:12px;text-align:center">
      <div><span style="color:var(--mocha)">${LANG==="en"?"3y median · 0%":"三年中位數 · 0%"}</span><br><b>${Number(j.market_median).toLocaleString()}</b></div>
      <div><span style="color:var(--mocha)">${LANG==="en"?"3y high":"三年最高點"}</span><br><b>${Number(j.market_high).toLocaleString()} · ${pct(ymax)}</b></div>
      <div><span style="color:var(--mocha)">${LANG==="en"?"Latest":"最新"}</span><br><b>${Number(cur[1]).toLocaleString()} · ${pct(cur[2])}</b></div>
    </div>
    <p style="font-size:12px;color:var(--mocha);line-height:1.8;margin:10px 0 0">${LANG==="en"
      ?"The vertical-axis 0% is the median Nasdaq Composite close over the displayed three years. Values above or below show distance from that median; this is not a return from the first date."
      :"縱軸 0% 是圖中近三年納斯達克綜合指數收盤中位數；向上最高點就是三年最高點，向下則是低於中位數的位置。這不是從起始日計算的報酬率。"}</p></div>`;
  return maSnapshotHtml(j) + chart;
}

/* ---- 升級專業版：創新高／RS ---- */
let lastProHigh = null, lastProRs = null;
const proPct = v => `<span class="${Number(v) >= 0 ? 'pos' : 'neg'}">${Number(v) >= 0 ? '+' : ''}${Number(v).toFixed(2)}%</span>`;
const proKv = (k, v) => `<div class="kv"><span>${k}</span><b>${v}</b></div>`;

/* ⚠️⚠️ **不要直接 `r.json()`。**
   伺服器回 500／502 時給的是 HTML 錯誤頁，`r.json()` 會丟
   「SyntaxError: Unexpected token '<'」—— 那個訊息**把真正的原因整個蓋掉了**，
   使用者只看得到「連線失敗」，看不到是幾號錯誤、也看不到錯誤內容。
   2026-08-13 實際踩到：RS 篩選失敗時完全查不出原因。
   📌 通則：**解析回應之前先看 `r.status` 與 Content-Type。** */
async function readJson(r){
  const ct = r.headers.get("content-type") || "";
  if (!ct.includes("json")) {
    const body = (await r.text()).replace(/<[^>]*>/g, " ").trim().slice(0, 160);
    throw new Error("HTTP " + r.status + (body ? "：" + body : "（伺服器回了非 JSON 內容）"));
  }
  return r.json();
}

function runProJob(url, params, button, status, done){
  button.disabled = true; status.textContent = "";
  brewOpen(t("st.send","送出篩選條件…"));
  fetch(url, {method:"POST", headers:{"Content-Type":"application/json","X-App-Token":APP_TOKEN},
    body:JSON.stringify(params)}).then(readJson).then(j => {
      if (!j.job){ brewClose(); button.disabled=false; if (retryOnStaleToken(j)) return;
        status.textContent=j.error||t("st.nojob","無法建立工作"); return; }
      const pollPro = () => fetch("/api/job/"+j.job).then(readJson).then(x => {
        if (!x.done){ brewProgress(x.progress,x.status); setTimeout(pollPro,500); return; }
        brewClose(); button.disabled=false;
        if (x.error){ status.textContent=t("st.failed","篩選失敗：")+x.error; return; }
        done(x.result);
      }).catch(e=>{ brewClose(); button.disabled=false; status.textContent=t("st.conn","連線失敗：")+e.message; });
      pollPro();
  }).catch(e=>{ brewClose(); button.disabled=false; status.textContent=t("st.conn","連線失敗：")+e.message; });
}

function proHighFilter(){
  const box=$("#proHighResult"); if(!box) return;
  const sec=box.querySelector('[data-pro-filter="sector"]')?.value||"";
  const high=box.querySelector('[data-pro-filter="high"]')?.value||"";
  let shown=0;
  box.querySelectorAll("[data-pro-row]").forEach(el=>{
    const ok=(!sec||el.dataset.sector===sec)&&(!high||el.dataset.high===high);
    el.style.display=ok?"":"none"; if(ok&&el.tagName==="TR") shown++;
  });
  const count=box.querySelector("[data-pro-count]"); if(count) count.textContent=(LANG==="en"?"Filtered: ":"篩選後：")+shown;
}

function renderProHigh(j){
  lastProHigh=j; const rows=j.rows||[];
  $("#proHighStatus").innerHTML=(LANG==="en"
    ? `Top ${j.scanned}, any of last ${j.days} day(s): <span class="count">${rows.length}</span> new-high stocks`
    : `掃描市值前 ${j.scanned} 大（近 ${j.days} 日任一天）：<span class="count">${rows.length}</span> 檔創新高`) + ` · ${j.as_of||"—"}`;
  if(!rows.length){ $("#proHighResult").innerHTML=`<div class="concl gray">${LANG==="en"?"No stocks match.":"目前沒有股票符合創新高條件。"}</div>`; return; }
  const sectors={}, highs={}; rows.forEach(s=>{sectors[s.sector]=(sectors[s.sector]||0)+1;highs[s.new_high]=(highs[s.new_high]||0)+1;});
  let so=`<option value="">${LANG==="en"?"All sectors":"全部產業"}（${rows.length}）</option>`;
  Object.keys(sectors).sort((a,b)=>sectors[b]-sectors[a]).forEach(k=>so+=`<option value="${k}">${LANG==="en"?k:zhSectorFromRows(rows,k)}（${sectors[k]}）</option>`);
  let ho=`<option value="">${LANG==="en"?"All high levels":"全部新高程度"}（${rows.length}）</option>`;
  NH_ORDER.filter(k=>highs[k]).forEach(k=>ho+=`<option value="${k}">${nhName(k)}（${highs[k]}）</option>`);
  const filters=`<div class="resfilter">`+rfGroup(t("flt.sector","產業"),`<select data-pro-filter="sector" onchange="proHighFilter()">${so}</select>`)
    + rfGroup(t("flt.nh","新高程度"),`<select data-pro-filter="high" onchange="proHighFilter()">${ho}</select>`)
    + `<span class="rfgroup"><span class="rflabel" data-pro-count>${LANG==="en"?"Filtered: ":"篩選後："}${rows.length}</span></span></div>`;
  let trs="", cards=""; rows.forEach(s=>{const name=coName(s),sector=coSector(s),high=nhName(s.new_high);
    const href=stockDetailHref(s);
    trs+=`<tr data-pro-row data-sector="${s.sector}" data-high="${s.new_high}"><td>${s.rank}</td><td><b><a href="${href}">${s.symbol}</a></b></td><td><a href="${href}">${name}</a></td><td>${sector}</td><td><b>${high}</b></td><td>${s.hit_date}</td></tr>`;
    cards+=`<details class="scard" data-pro-row data-sector="${s.sector}" data-high="${s.new_high}"><summary><span class="sc-l"><a href="${href}"><b>${s.symbol}</b> ${name}</a></span><span class="sc-r">${high}</span></summary><div class="scard-body">${proKv(t("th.rank","市值排名"),s.rank)}${proKv(t("th.sector","產業"),sector)}${proKv(t("th.nh","創新高"),high)}${proKv(LANG==="en"?"Matched on":"符合日期",s.hit_date)}</div></details>`;
  });
  $("#proHighResult").innerHTML=filters+`<div class="res-wide"><table><tr><th>${t("th.rank","排名")}</th><th>${t("th.sym","代號")}</th><th>${t("th.name","公司")}</th><th>${t("th.sector","產業")}</th><th>${t("th.nh","創新高")}</th><th>${LANG==="en"?"Matched on":"符合日期"}</th></tr>${trs}</table></div><div class="res-cards">${cards}</div>`;
}
function zhSectorFromRows(rows,key){ const x=rows.find(r=>r.sector===key); return x?(x.sector_zh||key):key; }

function renderProRs(j){
  lastProRs=j; const rows=j.rows||[];
  const showStructureRs=structureColumnWanted(rows, !!($("#structureHistoryRs")&&$("#structureHistoryRs").checked));
  $("#proRsStatus").innerHTML=(LANG==="en"?`Compared ${j.scanned} stocks over ${j.period} days: `:`比較 ${j.scanned} 檔股票近 ${j.period} 日：`)+`<span class="count">${rows.length}</span> ${LANG==="en"?`scored RS ${j.threshold===80?"> 80":j.threshold+"+"}`:`檔 RS ${j.threshold===80?">":"≥"} ${j.threshold}`} · ${j.as_of||"—"}`;
  if(!rows.length){$("#proRsResult").innerHTML=`<div class="concl gray">${LANG==="en"?"No stocks match.":"目前沒有股票符合這個 RS 門檻。"}</div>`;return;}
  const sectors={};rows.forEach(s=>sectors[s.sector]=(sectors[s.sector]||0)+1);
  let opts=`<option value="">${LANG==="en"?"All sectors":"全部產業"}（${rows.length}）</option>`;
  Object.keys(sectors).sort((a,b)=>sectors[b]-sectors[a]).forEach(k=>opts+=`<option value="${k}">${LANG==="en"?k:zhSectorFromRows(rows,k)}（${sectors[k]}）</option>`);
  let trs="",structureRows="",cards="";rows.forEach((s,i)=>{const name=coName(s),sector=coSector(s),gain=proPct(s.gain);
    const match=s.structure&&s.structure.available?(s.structure.matched?2:s.structure.prior_high!=null?1:0):-1;
    const near=s.structure&&s.structure.available?(s.structure.matched?1:s.structure.prior_high!=null?2:0):-1;
    const href=stockDetailHref(s);
    trs+=`<tr data-rs-row data-rs-i="${i}" data-sector="${s.sector}"><td>${s.rank}</td><td><b><a href="${href}">${s.symbol}</a></b></td><td><a href="${href}">${name}</a></td><td>${sector}</td><td>${s.close}</td><td>${gain}</td><td><span class="rs-score">${s.rs}</span></td></tr>`;
    if(showStructureRs)structureRows+=`<article class="rs-structure-item" data-rs-row data-rs-i="${i}" data-structurematch="${match}" data-structurenear="${near}" data-sector="${s.sector}"><div class="rs-structure-head">`
      +`<div class="rs-structure-cell"><small>${t("th.rank","市值排名")}</small><b>#${s.rank}</b></div>`
      +`<div class="rs-structure-cell rs-structure-company"><small>${t("th.name","公司名稱")}</small><b><a href="${href}"><span>${s.symbol}</span>${name}</a></b></div>`
      +`<div class="rs-structure-cell rs-structure-industry"><small>${t("th.sector","產業")}</small><b>${sector}</b></div>`
      +`<div class="rs-structure-cell rs-structure-close"><small>${t("th.close","收盤")}</small><b>${s.close}</b></div>`
      +`<div class="rs-structure-cell"><small>${j.period}${LANG==="en"?"-day gain":" 日漲幅"}</small><b>${gain}</b></div>`
      +`<div class="rs-structure-cell"><small>RS</small><b><span class="rs-score">${s.rs}</span></b></div></div>${structurePanel(s)}</article>`;
    cards+=`<details class="scard" data-rs-row data-rs-i="${i}" data-structurematch="${match}" data-structurenear="${near}" data-sector="${s.sector}"><summary><span class="sc-l"><a href="${href}"><b>${s.symbol}</b> ${name}</a></span><span class="sc-r"><span class="rs-score">${s.rs}</span></span></summary><div class="scard-body">${proKv(t("th.rank","市值排名"),s.rank)}${proKv(t("th.sector","產業"),sector)}${proKv(t("th.close","收盤"),s.close)}${proKv(`${j.period}${LANG==="en"?"-day gain":" 日漲幅"}`,gain)}${proKv("RS",s.rs)}${showStructureRs?structurePanel(s):""}</div></details>`;
  });
  const sorting=showStructureRs?rfGroup(LANG==="en"?"Sort":"排序", `<select data-rs-sort onchange="sortProRs(this.value)"><option value="default">${LANG==="en"?"Default":"預設排序"}</option><option value="structurematch_desc">${LANG==="en"?"Structure match first":"結構符合優先"}</option><option value="structurenear_desc">${LANG==="en"?"Nearly complete first":"結構接近完成優先"}</option></select>`):"";
  const filters=`<div class="resfilter">`+rfGroup(t("flt.sector","產業"),`<select data-rs-sector onchange="filterProRs(this.value)">${opts}</select>`)+sorting+`</div>`;
  const desktop=showStructureRs?`<div class="res-wide rs-structure-list">${structureRows}</div>`:`<div class="res-wide"><table><thead><tr><th>${t("th.rank","排名")}</th><th>${t("th.sym","代號")}</th><th>${t("th.name","公司")}</th><th>${t("th.sector","產業")}</th><th>${t("th.close","收盤")}</th><th>${j.period}${LANG==="en"?"-day gain":" 日漲幅"}</th><th>RS</th></tr></thead><tbody>${trs}</tbody></table></div>`;
  $("#proRsResult").innerHTML=filters+desktop+`<div class="res-cards">${cards}</div>`;
  if(showStructureRs)setupStructureCharts($("#proRsResult"));
}
function filterProRs(sector){$("#proRsResult").querySelectorAll("[data-rs-row]").forEach(el=>el.style.display=(!sector||el.dataset.sector===sector)?"":"none");}
function sortProRs(value){
  const parts=(value||"default").split("_"),key=parts[0],dir=parts[1]||"asc";
  [".rs-structure-list",".res-cards"].forEach(sel=>{const parent=$("#proRsResult "+sel);if(!parent)return;const nodes=Array.from(parent.children).filter(el=>el.hasAttribute("data-rs-i"));nodes.sort((a,b)=>{const ai=Number(a.dataset.rsI),bi=Number(b.dataset.rsI);if(key==="default")return ai-bi;const av=Number(a.dataset[key]),bv=Number(b.dataset[key]);return (dir==="desc"?bv-av:av-bv)||(ai-bi)});nodes.forEach(el=>parent.appendChild(el))});
  filterProRs($("#proRsResult [data-rs-sector]")?.value||"");
}
if($("#proHighBtn")) $("#proHighBtn").onclick=()=>{ $("#proHighResult").innerHTML=""; runProJob("/api/pro/new-high",{days:Number(val("proHighDays")||1)},$("#proHighBtn"),$("#proHighStatus"),renderProHigh); };
/* __US_PRICE_CHART_JS__ */
/* ---- CAN SLIM：伺服器回傳全部通過（5/5）與只差一項（4/5）的股票 ---- */
let lastCanslim=null, canslimView="pass";
function runCanslim(force){
  $("#canslimResult").innerHTML="";
  runProJob("/api/canslim",{force:!!force},$("#canslimBtn"),$("#canslimStatus"),j=>{lastCanslim=j;renderCanslim();});
}
function canslimNum(v,suffix){return (v===null||v===undefined)?"—":`${v>0&&suffix==="%"?"+":""}${v}${suffix||""}`;}
function canslimExit(s){
  const en=LANG==="en",out=[];
  if(s.exit_trail)out.push(en?`Down ${s.drawdown}% from 20-day high`:`距 20 日高點 ${s.drawdown}%`);
  if(s.exit_ma)out.push(en?"8MA below 20MA":"8MA 在 20MA 之下");
  return out.length?`<span class="cs-exit warn">${en?"Exit signal: ":"出場訊號："}${out.join(en?"; ":"、")}</span>`
    :`<span class="cs-exit">${en?"No exit signal":"未觸發出場"}</span>`;
}
function canslimVol(v){
  if(v===null||v===undefined)return "—";
  return LANG==="en"?(v>=1e6?`${(v/1e6).toFixed(1)}M`:`${Math.round(v/1e3)}K`):(v>=1e8?`${(v/1e8).toFixed(2)} 億`:`${Math.round(v/1e4).toLocaleString()} 萬`);
}
/* 入場／出場紀錄：最近三次入場，新的在上；尚未出場顯示「持有中」。 */
function canslimSignals(s){
  const en=LANG==="en",list=s.signals||[];
  if(!list.length)return `<div class="cs-sig-empty">${en?"No entry in the available history":"近期無符合條件的入場日"}</div>`;
  const pct=v=>(v===null||v===undefined)?"":`<em class="${v>=0?"up":"down"}">${v>0?"+":""}${v}%</em>`;
  const why=r=>r==="trail"?(en?"trailing stop":"高點回落"):(en?"8MA<20MA":"8MA 跌破 20MA");
  return `<ol class="cs-sig">`+list.map(t=>`<li><span class="cs-sig-in">${en?"In":"入"} ${t.entry}</span>`
    +(t.exit?`<span class="cs-sig-out">${en?"Out":"出"} ${t.exit}<small>${why(t.exit_reason)}</small></span>`
            :`<span class="cs-sig-hold">${en?"Holding":"持有中"}</span>`)
    +pct(t.ret)+`</li>`).join("")+`</ol>`;
}
function renderCanslim(){
  const j=lastCanslim;if(!j)return;
  const en=LANG==="en",m=j.market||{},rules=j.rules||{},rows=j.results||[];
  const pass=rows.filter(r=>r.passed===5),near=rows.filter(r=>r.passed===4),list=canslimView==="near"?near:pass;
  $("#canslimStatus").innerHTML=(en
    ?`Checked the top ${j.universe}: <span class="count">${pass.length}</span> pass all five stock rules, <span class="count">${near.length}</span> miss one.`
    :`檢查市值前 ${j.universe} 大：<span class="count">${pass.length}</span> 檔個股條件全部通過，<span class="count">${near.length}</span> 檔只差一項。`)
    +`<div class="status" style="margin-top:4px;color:#888;font-size:12px">${en?"Closing data as of ":"收盤資料日期："}${j.as_of||"—"}</div>`;
  const mText=m.ok===null||m.ok===undefined?(en?"Nasdaq data unavailable":"納斯達克指數資料不足")
    :(en?`Nasdaq Composite ${Number(m.close).toLocaleString()} vs ${rules.m_ma}MA ${Number(m.ma).toLocaleString()} (${m.gap>0?"+":""}${m.gap}%)`
        :`納斯達克綜合指數 ${Number(m.close).toLocaleString()}，${rules.m_ma}MA ${Number(m.ma).toLocaleString()}（${m.gap>0?"+":""}${m.gap}%）`);
  const banner=m.ok?`<div class="concl blue"><b>M ✓</b> ${en?"Market filter passes. ":"大盤濾網通過。"}${mText}</div>`
    :`<div class="concl gray"><b>M ✕</b> ${en?"Market filter fails: O'Neil would hold off on new buys even if stocks pass. ":"大盤濾網未通過：依歐尼爾原則，即使個股符合也先不進場。"}${mText}</div>`;
  const views=`<div class="cs-views"><label class="opt" style="margin:0"><input type="radio" name="canslimView" value="pass" ${canslimView==="pass"?"checked":""} onchange="canslimView='pass';renderCanslim()"><span>${en?`All passed (${pass.length})`:`全部通過（${pass.length}）`}</span></label>`
    +`<label class="opt" style="margin:0"><input type="radio" name="canslimView" value="near" ${canslimView==="near"?"checked":""} onchange="canslimView='near';renderCanslim()"><span>${en?`Missing one (${near.length})`:`只差一項（${near.length}）`}</span></label>`
    +`<button class="opt" type="button" style="margin:0;cursor:pointer" onclick="runCanslim(true)">${en?"Recalculate":"重新計算"}</button></div>`;
  if(!list.length){$("#canslimResult").innerHTML=banner+views+`<div class="concl gray">${en?"No stock matches this view right now.":"目前沒有股票符合這個檢視。"}</div>`;return;}
  const cell=(ok,main,sub)=>`<div class="cs-cell ${ok?"cs-ok":"cs-no"}"><b>${ok?"✓":"✕"} ${main}</b>${sub?`<small>${sub}</small>`:""}</div>`;
  const cells=s=>{const c=s.checks||{};return{
    C:cell(c.C,canslimNum(s.q_yoy,"%"),s.q_label||""),
    A:cell(c.A,`EPS ${canslimNum(s.ttm_yoy,"%")}`,`${en?"Rev":"營收"} ${canslimNum(s.rev_yoy,"%")}`),
    N:cell(c.N,canslimNum(s.from_high,"%"),en?"from 52w high":"距 52 週高點"),
    S:cell(c.S,canslimVol(s.avg_volume),en?"shares/day":"股／日"),
    L:cell(c.L,s.rs==null?"—":`RS ${s.rs}`,s.ret==null?"":`${en?"250d":"250 日"} ${canslimNum(s.ret,"%")}`)}};
  const miss=s=>(s.missing&&s.missing.length)?`<span class="cs-miss">${en?"Missing":"缺"} ${s.missing.join("")}</span>`:"";
  const labels=en?{C:"Quarterly EPS YoY",A:"TTM EPS · revenue",N:"From 52-week high",S:"20-day avg volume",L:"250-day RS"}
    :{C:"單季 EPS 年增",A:"近四季 EPS・營收",N:"距 52 週高點",S:"20 日均量",L:"250 日 RS"};
  let trs="",cards="";
  list.forEach((s,i)=>{const c=cells(s),name=coName(s),sector=coSector(s),href=stockDetailHref(s);
    const btn=(s.chart||[]).length>1?`<button type="button" class="cs-chart-btn" data-cs-chart="${i}" aria-expanded="false">${en?"Chart":"走勢"}</button>`:"";
    const stock=`<div class="cs-stock"><b><a href="${href}">${s.symbol} ${name}</a></b><small>#${s.rank} · ${sector}</small>${miss(s)}${btn}</div>`;
    trs+=`<tr data-cs-row="${i}"><td>${stock}</td><td>${s.close}</td><td>${c.C}</td><td>${c.A}</td><td>${c.N}</td><td>${c.S}</td><td>${c.L}</td><td class="cs-exit-col">${canslimExit(s)}${canslimSignals(s)}</td></tr>`;
    cards+=`<details class="scard" data-cs-card="${i}"><summary><span class="sc-l"><a href="${href}"><b>${s.symbol}</b> ${name}</a>${miss(s)}</span><span class="sc-r">${s.passed}/5</span></summary><div class="scard-body">`
      +`<div class="cs-card-meta">#${s.rank} · ${sector} · ${t("th.close","收盤")} ${s.close}</div>`
      +`<div class="us-chart cs-chart" data-cs-chart-box="${i}"></div><div class="cs-card-rows">`
      +["C","A","N","S","L"].map(k=>`<div class="cs-row"><i>${k}</i><span class="cs-label">${labels[k]}</span>${c[k]}</div>`).join("")
      +`<div class="cs-exit-row"><span class="cs-label">${en?"Exit check":"出場檢查"}</span>${canslimExit(s)}</div>`
      +`<div class="cs-exit-row"><span class="cs-label">${en?"Recent entries (latest 3)":"入場紀錄（最近三次）"}</span>${canslimSignals(s)}</div></div>`
      +`<a href="${href}" style="grid-column:1/-1;font-size:12px;color:var(--caramel-2);font-weight:700">${en?"Open stock page →":"看個股頁 →"}</a></div></details>`;});
  const head=`<table><thead><tr><th>${en?"Stock":"股票"}</th><th>${t("th.close","收盤")}</th><th title="${labels.C}">C</th><th title="${labels.A}">A</th><th title="${labels.N}">N</th><th title="${labels.S}">S</th><th title="${labels.L}">L</th><th>${en?"Exit check · entries":"出場檢查・入場紀錄"}</th></tr></thead><tbody>`;
  $("#canslimResult").innerHTML=banner+views+`<div class="res-wide">${head}${trs}</tbody></table></div><div class="res-cards">${cards}</div>`
    +`<div style="font-size:12px;color:#999;line-height:1.7;margin-top:10px">${en
      ?"Entries: days when N (within 15% of the 52-week high), L (250-day RS ≥ 80) and M (Nasdaq Composite above 50MA) all held with no exit signal; exits are a 6% drop from the 20-day high or 8MA crossing below 20MA. C, A and S have no daily history, so the latest values are used.<br>EPS and revenue come from Nasdaq's quarterly table. Nasdaq lists only three fiscal years side by side, so A compares the last four reported quarters with the four before them instead of a 3-year annual CAGR. A non-positive base cannot produce a growth rate. This is a rule check, not a buy list or a forecast."
      :"入場紀錄：每日回推 N（距 52 週高點 15% 內）、L（250 日 RS ≥ 80）、M（納斯達克綜合指數站上 50MA）同時成立且未觸發出場條件的日子；出場為距 20 日高點回落 6% 或 8MA 跌破 20MA。C、A、S 沒有逐日歷史，沿用最新一期，僅供參考。<br>EPS 與營收取自 Nasdaq 季報表。它只並列三個會計年度，算不出三年年度複合成長，所以 A 改用「近四季合計 vs 前四季合計」。基期為負或零無法算成長率。這是條件檢查，不是買進清單，也不預測未來。"}</div>`;
  const root=$("#canslimResult");
  /* 走勢圖：桌機按「走勢」在該列下方展開；手機打開卡片時才畫。 */
  root.querySelectorAll("[data-cs-chart]").forEach(b=>b.onclick=()=>{
    const i=Number(b.dataset.csChart),tr=root.querySelector(`tr[data-cs-row="${i}"]`),next=tr&&tr.nextElementSibling;
    if(next&&next.classList.contains("cs-chart-row")){next.remove();b.classList.remove("on");b.setAttribute("aria-expanded","false");return;}
    const row=document.createElement("tr");row.className="cs-chart-row";
    row.innerHTML='<td colspan="8"><div class="us-chart cs-chart"></div></td>';tr.after(row);
    usDrawChart(row.querySelector(".cs-chart"),list[i].chart);b.classList.add("on");b.setAttribute("aria-expanded","true");});
  root.querySelectorAll("details[data-cs-card]").forEach(d=>d.addEventListener("toggle",()=>{
    if(d.open)usDrawChart(d.querySelector("[data-cs-chart-box]"),list[Number(d.dataset.csCard)].chart);}));
}
if($("#canslimBtn")) $("#canslimBtn").onclick=()=>runCanslim(false);
if($("#proRsBtn")) $("#proRsBtn").onclick=()=>{ $("#proRsResult").innerHTML=""; runProJob("/api/pro/rs",{period:Number(val("proRsPeriod")||60),threshold:Number(val("proRsThreshold")||90),structure_history:!!($("#structureHistoryRs")&&$("#structureHistoryRs").checked)},$("#proRsBtn"),$("#proRsStatus"),renderProRs); };

/* ---- 我的績效：時間加權報酬率（TWR）---- */
let twBuilt = false;
const US_TWR_KEY = "us_twr_data";
const twPct = v => `<span class="${v >= 0 ? 'pos' : 'neg'}">${v >= 0 ? '+' : ''}${v.toFixed(2)}%</span>`;
const twMonth = i => LANG === "en"
  ? ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"][i]
  : `${i + 1}月`;

function twSave(){
  if (!twBuilt) return;
  const d = {year: $("#twYear").value, start: $("#twStart").value, cf:[], ev:[]};
  for (let i=0;i<12;i++){
    d.cf[i] = $("#cf"+i).value;
    d.ev[i] = $("#ev"+i).value;
  }
  try { localStorage.setItem(US_TWR_KEY, JSON.stringify(d)); } catch(e){}
  const saved = $("#twSaved");
  saved.textContent = LANG === "en" ? "✓ Saved on this device" : "✓ 已自動儲存於本裝置";
  clearTimeout(window._usTwrSaved);
  window._usTwrSaved = setTimeout(() => { saved.textContent = ""; }, 2000);
}

function buildTwTable(){
  if (twBuilt || !$("#twTable")) return;
  const table = $("#twTable");
  for (let i=0;i<12;i++){
    const tr = document.createElement("tr");
    tr.innerHTML = `<td class="tw-month" data-month="${i}" style="text-align:left">${twMonth(i)}</td>
      <td><input id="cf${i}" type="number" step="0.01" placeholder="0" style="width:100px;padding:6px;border:1px solid #ddd;border-radius:var(--radius-inner)"></td>
      <td><input id="ev${i}" type="number" step="0.01" placeholder="—" style="width:110px;padding:6px;border:1px solid #ddd;border-radius:var(--radius-inner)"></td>
      <td id="mr${i}" style="text-align:right">—</td><td id="cr${i}" style="text-align:right">—</td>`;
    table.appendChild(tr);
  }
  twBuilt = true;
  $("#twYear").value = String(new Date().getFullYear());
  try {
    const d = JSON.parse(localStorage.getItem(US_TWR_KEY) || "null");
    if (d){
      if (d.year) $("#twYear").value = d.year;
      if (d.start) $("#twStart").value = d.start;
      for (let i=0;i<12;i++){
        if (d.cf && d.cf[i] != null) $("#cf"+i).value = d.cf[i];
        if (d.ev && d.ev[i] != null) $("#ev"+i).value = d.ev[i];
      }
    }
  } catch(e){}
  ["twYear","twStart"].forEach(id => $("#"+id).addEventListener("input", twSave));
  for (let i=0;i<12;i++){
    $("#cf"+i).addEventListener("input", twSave);
    $("#ev"+i).addEventListener("input", twSave);
  }
  $("#twClear").onclick = () => {
    const msg = LANG === "en" ? "Clear all saved performance data? This cannot be undone." : "確定清空所有已輸入的績效資料？此動作無法復原。";
    if (!confirm(msg)) return;
    try { localStorage.removeItem(US_TWR_KEY); } catch(e){}
    $("#twYear").value = String(new Date().getFullYear());
    $("#twStart").value = "";
    for (let i=0;i<12;i++){
      $("#cf"+i).value = ""; $("#ev"+i).value = "";
      $("#mr"+i).textContent = "—"; $("#cr"+i).textContent = "—";
    }
    $("#twResult").innerHTML = ""; $("#statusTw").textContent = "";
    $("#twSaved").textContent = LANG === "en" ? "Cleared" : "已清空";
  };
}

if ($("#twCalc")) $("#twCalc").onclick = () => {
  const start = parseFloat($("#twStart").value);
  if (!start || start <= 0){
    $("#statusTw").textContent = LANG === "en" ? "Enter a starting portfolio value first." : "請先填入期初總資產";
    return;
  }
  let beginning = start, product = 1, filled = 0;
  for (let i=0;i<12;i++){
    $("#mr"+i).textContent = "—"; $("#cr"+i).textContent = "—";
    const ending = parseFloat($("#ev"+i).value);
    if (isNaN(ending)) continue;
    const cashFlow = parseFloat($("#cf"+i).value) || 0;
    if (beginning <= 0){
      $("#statusTw").textContent = LANG === "en" ? `Month ${i+1} has no valid beginning value.` : `第 ${i+1} 月的期初資產為 0，無法計算`;
      return;
    }
    const monthly = (ending - cashFlow) / beginning - 1;
    product *= 1 + monthly; filled++; beginning = ending;
    $("#mr"+i).innerHTML = twPct(monthly * 100);
    $("#cr"+i).innerHTML = twPct((product - 1) * 100);
  }
  if (!filled){
    $("#statusTw").textContent = LANG === "en" ? "Enter at least one month-end portfolio value." : "請至少填入一個月的月底總資產";
    return;
  }
  const cumulative = product - 1;
  const annualized = Math.pow(1 + cumulative, 12 / filled) - 1;
  $("#statusTw").textContent = LANG === "en" ? `${filled} month(s) calculated` : `已統計 ${filled} 個月`;
  const estimated = filled < 12 ? (LANG === "en" ? " (estimated)" : "（依已填月份推估）") : "";
  $("#twResult").innerHTML = `<div class="card">
    <div class="baro-row"><span>${LANG === "en" ? "Cumulative TWR" : "累積報酬率（TWR）"}</span><b style="font-size:20px">${twPct(cumulative*100)}</b></div>
    <div class="baro-row"><span>${LANG === "en" ? "Annualized return" : "年化報酬率"}${estimated}</span><b style="font-size:24px">${twPct(annualized*100)}</b></div>
    <div style="font-size:12px;color:#888;margin-top:8px;line-height:1.7">${LANG === "en"
      ? "Monthly return = (ending value − net deposit) ÷ prior ending value − 1. Returns are geometrically linked; annualized results based on fewer than 12 months are estimates."
      : "每月報酬＝（月底總資產－當月淨存入）÷ 上月底總資產－1；各月以連乘串接。未滿 12 個月的年化數字為推估值。"}</div>
    </div>`;
};

if ($("#twMarket")) $("#twMarket").onclick = async () => {
  const status = $("#statusMkt"), out = $("#mktResult");
  status.textContent = LANG === "en" ? "Loading…" : "讀取大盤與 CPI 資料中…";
  out.innerHTML = "";
  try {
    const r = await fetch("/api/market-years");
    const data = await r.json();
    if (!r.ok) throw new Error(data.error || "request failed");
    out.innerHTML = (data.years || []).map(y => {
      const cpiPeriod = y.cpi_period || "";
      const cpiNote = y.cpi_full_year ? "" : (LANG === "en"
        ? ` (through ${cpiPeriod})` : `（截至 ${parseInt(cpiPeriod.slice(5), 10)} 月）`);
      const months = (y.monthly || []).map(m =>
        `<tr><td>${twMonth(m.month-1)}</td><td>${twPct(m.return)}</td></tr>`).join("");
      return `<div class="card" style="margin-top:12px">
        <h2>${y.year}</h2>
        <div class="baro-row"><span>${LANG === "en" ? "Nasdaq Composite annual return" : "納斯達克綜合指數年度報酬"}</span><b>${twPct(y.annual_return)}</b></div>
        <div class="baro-row"><span>${LANG === "en" ? "Annual CPI" : "當年度 CPI"}${cpiNote}</span><b>${y.cpi == null ? "—" : twPct(y.cpi)}</b></div>
        <div style="overflow-x:auto;margin-top:8px"><table style="font-size:13px"><tr><th>${LANG === "en" ? "Month" : "月份"}</th><th>${LANG === "en" ? "Nasdaq return" : "大盤漲跌幅"}</th></tr>${months}</table></div>
      </div>`;
    }).join("");
    status.textContent = LANG === "en" ? "Official Nasdaq and BLS data" : "納斯達克綜合指數與 BLS 官方 CPI";
  } catch (e) {
    status.textContent = (LANG === "en" ? "Unable to load: " : "讀取失敗：") + e.message;
  }
};

/* 使用者已打開 App，代表已看到通知：清掉 iPhone 主畫面 badge
   與 service worker 裡的未讀計數，下一則推播再從 1 開始。 */
async function clearUsPushBadge(){
  if (navigator.clearAppBadge){ try { await navigator.clearAppBadge(); } catch(_){} }
  if ("caches" in window){
    try {
      const c = await caches.open("us-push-state");
      await c.delete("/api/__us_badge");
      await c.delete("/__us_badge");        // 舊鍵（2026-08-07 前）順手清掉
    }
    catch(_){}
  }
}
clearUsPushBadge();

/* ---- 名言卡：再抽一張 ---- */
async function drawQuote(){
  const btn = $('#qmoreBtn'), box = $('#qbox');
  if (!btn || !box) return;
  /* ⚠️ 中英兩份卡都在 HTML 裡，要插進**目前顯示的那一份**，
        否則切語言之後抽出來的卡會看不到。 */
  const wrap = box.querySelector(LANG === 'en' ? '.q-en' : '.q-zh') || box;
  const seen = [...wrap.querySelectorAll('.qcard')]
    .map(c => c.getAttribute('data-no')).filter(Boolean).join(',');
  btn.disabled = true;
  const old = btn.textContent;
  btn.textContent = t('home.more.loading', '沖泡中…');
  try {
    const r = await fetch('/api/quote-more?lang=' + LANG + '&seen=' + seen,
                          {headers: {'X-App-Token': APP_TOKEN}});
    if (r.status === 403){ retryOnStaleToken(); return; }
    const j = await r.json();
    if (j.done){ btn.textContent = t('home.more.done', '今天的都喝完了 ☕'); return; }
    wrap.insertAdjacentHTML('beforeend', j.html);
    btn.textContent = old;
    btn.disabled = false;
    if (j.remain === 0){
      btn.textContent = t('home.more.done', '今天的都喝完了 ☕');
      btn.disabled = true;
    }
  } catch(e){
    btn.textContent = old;
    btn.disabled = false;
  }
}

/* ================= 均線扣抵法（/deduction）=================
   ⚠️ 與台股版同一套版面與說法（結論先行、三種結果三種說法、負斜率要另外解釋）。
      兩邊要改就一起改。 */
let dedCode = '', dedName = '', dedLoaded = false, dedStocks = [];
function dedKind(){
  const el = document.querySelector('input[name=dedKind]:checked');
  return el ? el.value : 'index';
}
function dedToggle(){
  const stock = dedKind() === 'stock';
  $('#dedPickBox').style.display = stock ? '' : 'none';
  if (!stock){ dedCode = ''; dedName = ''; $('#dedPicked').style.display = 'none'; }
}
async function dedLoadStocks(){
  if (dedLoaded) return;
  try {
    const r = await fetch('/api/stocklist', {headers: {'X-App-Token': APP_TOKEN}});
    if (!r.ok) throw new Error('stock list ' + r.status);
    dedStocks = await r.json(); dedLoaded = true;
  } catch(e){
    $('#dedSearch').placeholder = t('alert.loadFail', '股票清單載入失敗，請重新整理');
  }
}
async function dedSearch(){
  /* ⚠️ 這裡呼叫的每個函式都必須真的存在 —— 名字打錯只有在**使用者實際打字時**
        才會丟 ReferenceError，語法檢查與載入期執行都抓不到。
        台股版 2026-08-07 就是這樣讓「輸入代號沒反應」上線的。 */
  await dedLoadStocks();
  const raw = ($('#dedSearch').value || '').trim(), kw = raw.toUpperCase();
  const box = $('#dedSuggest');
  if (!raw){ box.classList.remove('show'); return; }
  const hit = dedStocks.filter(x => x.code.indexOf(kw) === 0
    || (x.name || '').toUpperCase().indexOf(kw) >= 0
    || (x.name_zh || '').indexOf(raw) >= 0).slice(0, 20);
  if (!hit.length){
    box.innerHTML = '<div class="empty">'
      + t('alert.notFound', '找不到符合的股票（僅限市值前 300 大）') + '</div>';
    box.classList.add('show'); return;
  }
  box.innerHTML = hit.map(x => {
    const nm = (LANG === 'en') ? x.name : (x.name_zh || x.name);
    return '<div onclick="dedPick(\'' + x.code + "','"
      + String(nm).replace(/'/g, '') + '\')"><b>' + x.code + '</b>' + nm + '</div>';
  }).join('');
  box.classList.add('show');
}
function dedPick(code, name){
  dedCode = code; dedName = name;
  $('#dedSearch').value = '';
  $('#dedSuggest').classList.remove('show');
  const p = $('#dedPicked');
  p.innerHTML = '<span>' + t('alert.picked', '已選擇') + '：<b>' + code + ' ' + name
    + '</b></span><span class="clr" onclick="dedClear()">'
    + t('alert.repick', '重新選擇 ✕') + '</span>';
  p.style.display = 'flex';
}
function dedClear(){
  dedCode = ''; dedName = '';
  $('#dedPicked').style.display = 'none';
  $('#dedSearch').value = '';
}
function dedDays(o, maxDays){
  /* ⚠️ 三種結果要用三種說法：追不上→「超過 N 個交易日」、已到位→「已扣抵」、其餘→天數。
        顯示 0 會讓人以為還有一天可以整理；空白看起來像壞掉。 */
  if (o.days == null) return '<span class="ded-over">' + t('ded.over', '超過 ')
    + maxDays + t('ded.sessions', ' 個交易日') + '</span>';
  if (o.days === 0) return '<b class="ded-done">' + t('ded.done', '已扣抵') + '</b>';
  return '<b>' + o.days + '</b>' + t('ded.sessions', ' 個交易日');
}
function dedCard(name, flat, maxDays, target){
  /* ⚠️ 閱讀順序＝結論先行：天數放最上面，「目前均線／明日扣抵 K 棒」是解釋，放後面。 */
  const dir = (flat.side === 'below')
    ? t('ded.up', '均線在價格下方，往上追')
    : t('ded.down', '均線在價格上方，往下貼近');
  const flatLabel = LANG === 'en'
    ? 'Flat (price stays at ' + target.toLocaleString() + ')'
    : '盤整（價格停在 ' + target.toLocaleString() + '）';
  return '<div class="card"><h2>' + name + '</h2>'
    + '<div class="ded-rows">'
    + '<div><span>' + flatLabel + '</span><span>'
    + dedDays(flat, maxDays) + '</span></div>'
    + '</div>'
    + '<div class="ded-note">' + dir + '　·　'
    + t('ded.gap', '目前價位距離均線') + ' <b>'
    + (flat.gap_pct == null ? '—' : (flat.gap_pct > 0 ? '+' : '') + flat.gap_pct + '%') + '</b></div>'
    + '<div class="ded-grid">'
    + '<div class="ded-i"><div class="k">' + t('ded.now', '目前均線') + '</div><div class="v">'
    + flat.ma.toLocaleString() + '</div></div>'
    + '<div class="ded-i"><div class="k">' + t('ded.dv', '明日扣抵 K 棒') + '</div><div class="v">'
    + flat.deduct_next.toLocaleString() + '</div><div class="n">'
    + (flat.rising ? t('ded.rise', '低於目標價 → 均線會往上')
                   : t('ded.fall', '高於目標價 → 均線會往下')) + '</div></div>'
    + '</div></div>';
}
function dedBacktestHtml(b){
  if (!b || b.error) return '<div class="card"><h2>'
    + (LANG === 'en' ? '10-year Nasdaq Composite backtest' : '近十年 Nasdaq 指數歷史回測')
    + '</h2><div style="color:#999">'
    + (LANG === 'en' ? 'Not enough index history for this backtest.' : '指數歷史資料不足，暫時無法回測。')
    + '</div></div>';
  const none = LANG === 'en' ? 'Not observed' : '未發生';
  const med = x => x == null ? none : x + (LANG === 'en' ? ' mo.' : ' 個月');
  const pct = x => x == null ? '—' : x + '%';
  const eventCell = (event, followup) => {
    if (event && event.date) return event.date + '<br><b>' + event.months
      + (LANG === 'en' ? ' mo.' : ' 個月') + '</b>';
    return followup >= b.horizon_sessions
      ? (LANG === 'en' ? 'Not observed in 12 months' : '12 個月內未發生')
      : (LANG === 'en' ? 'Still being observed' : '持續觀察中');
  };
  const horizonRows = ['3','4','5','6','7','8','9','10','11','12'].map(m => {
    const x = b.horizons[m] || {};
    return '<tr><td><b>' + m + (LANG === 'en' ? ' months' : ' 個月') + '</b></td><td>'
      + (x.half_breaks || 0) + '/' + (x.eligible || 0) + '</td><td><b>'
      + pct(x.half_pct) + '</b></td></tr>';
  }).join('');
  const rows = (b.events || []).map(e => '<tr><td>' + e.signal_date + '</td><td>'
    + eventCell(e.half_break, e.followup_sessions) + '</td><td>'
    + (e.max_drawdown_pct == null ? '—' : '<b>' + e.max_drawdown_pct + '%</b><br>'
       + (LANG === 'en' ? 'Low ' : '低點 ') + (e.low_date || '—')) + '</td></tr>').join('');
  const observed150 = (b.events || []).filter(e => e.half_break && e.half_break.date).length;
  const month3 = b.horizons['3'] || {}, month12 = b.horizons['12'] || {};
  const method = LANG === 'en'
    ? 'Signal: after 20 straight sessions with Nasdaq above the 50MA above the 150MA and at least 4% above the 150MA, record the first close entering the 150MA ±4% zone. Breakdown: three consecutive closes at least 5% below the 150MA. Maximum decline: the largest additional close-to-close drawdown from the confirmed break until three consecutive closes reclaim the 150MA; if no reclaim occurs, measure through the latest data. Observation window: months 3–12; periods beyond 12 months are excluded because their link to the original pullback becomes too weak.'
    : '訊號起點：Nasdaq 連續 20 個交易日維持「指數 > 50MA > 150MA」，且至少高於 150MA 4% 後，記錄首次收盤進入 150MA ±4% 範圍。跌破定義：連續 3 天收盤低於當日 150MA 5% 以上。最大跌幅：從正式跌破確認日，到連續 3 天重新站回 150MA 前的最大額外收盤跌幅；尚未站回則計算至最新資料日。觀察期間為第 3～12 個月；超過 12 個月後，與原始回檔的因果關聯已不足，因此不納入。';
  const reading = LANG === 'en'
    ? 'In this sample, the cumulative 150MA breakdown rate rises from ' + pct(month3.half_pct) + ' at month 3 to ' + pct(month12.half_pct) + ' at month 12. Later breakdowns are progressively counted; this does not prove that consolidation time itself causes a bear market.'
    : '從第 3～12 個月可見，150MA 歷史累積跌破比例由 ' + pct(month3.half_pct) + ' 上升至 ' + pct(month12.half_pct) + '。這表示較晚發生的轉空也被逐步計入，不代表盤整時間本身造成空頭。';
  return '<div class="card"><h2>'
    + (LANG === 'en' ? '10-year Nasdaq Composite backtest' : '近十年 Nasdaq 指數歷史回測') + '</h2>'
    + '<div class="ded-backtest-method"><b>' + (LANG === 'en' ? 'Backtest conditions' : '回測條件')
    + '</b><br>' + method + '</div>'
    + '<div class="ded-backtest-kpis"><div class="ded-backtest-kpi">'
    + (LANG === 'en' ? 'Signals' : '樣本事件') + '<b>' + b.event_count + '</b></div>'
    + '<div class="ded-backtest-kpi">' + (LANG === 'en' ? 'Observed 150MA breaks' : '已跌破 150MA')
    + '<b>' + observed150 + '</b></div><div class="ded-backtest-kpi">'
    + (LANG === 'en' ? 'Median maximum decline' : '跌破後最大跌幅中位數')
    + '<b>' + (b.max_drawdown_median_pct == null ? '—' : b.max_drawdown_median_pct + '%') + '</b></div></div>'
    + '<h3 class="ded-backtest-section-title">' + (LANG === 'en' ? 'First-pullback and first-break dates' : '首次回檔與首次跌破時間') + '</h3>'
    + '<div style="overflow-x:auto"><table class="ded-backtest-table"><thead><tr><th>'
    + (LANG === 'en' ? 'First pullback into 150MA ±4%' : '首次回到 150MA ±4%') + '</th><th>'
    + (LANG === 'en' ? '150MA break' : '跌破 150MA')
    + '</th><th>' + (LANG === 'en' ? 'Maximum decline after break' : '跌破後最大跌幅')
    + '</th></tr></thead><tbody>' + rows + '</tbody></table></div>'
    + '<h3 class="ded-backtest-section-title">' + (LANG === 'en' ? 'Cumulative breakdown rate over time' : '時間推移與累積跌破機率') + '</h3>'
    + '<div class="ded-backtest-reading">' + reading + '</div>'
    + '<div style="overflow-x:auto"><table class="ded-backtest-table"><thead><tr><th>'
    + (LANG === 'en' ? 'Window' : '觀察期間') + '</th><th>' + (LANG === 'en' ? 'Breaks / sample' : '跌破／樣本')
    + '</th><th>' + (LANG === 'en' ? '150MA cumulative rate' : '150MA 累積機率') + '</th></tr></thead><tbody>'
    + horizonRows + '</tbody></table></div>'
    + '<div class="ded-backtest-method">' + (LANG === 'en' ? 'Median observed 150MA breakdown time: ' : '已發生150MA跌破的中位時間：')
    + med(b.half_median_months)
    + '.<br>' + (LANG === 'en' ? 'Data through ' : '資料截至 ') + b.as_of + '</div></div>';
}
async function runDeduct(){
  const btn = $('#dedBtn');
  if (dedKind() === 'stock' && !dedCode){
    $('#dedStatus').textContent = t('ded.needStock', '請先選擇一檔股票');
    return;
  }
  btn.disabled = true;
  $('#dedStatus').textContent = t('ded.calc', '試算中…');
  try {
    const body = {code: dedKind() === 'stock' ? dedCode : 'COMP'};
    const pv = parseFloat($('#dedPrice').value);
    if (pv > 0) body.price = pv;
    const r = await fetch('/api/deduct', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-App-Token': APP_TOKEN},
      body: JSON.stringify(body)});
    if (r.status === 403){ retryOnStaleToken(); return; }
    const j = await r.json();
    if (j.error){ $('#dedStatus').textContent = j.error; $('#dedResult').innerHTML = ''; return; }
    $('#dedStatus').textContent = '';
    const label = (LANG === 'en')
      ? (j.code === 'COMP' ? 'Nasdaq Composite' : (j.name || j.code))
      : (j.name_zh || j.name || j.code);
    let h = '<div class="concl blue">' + label + '　'
      + t('ded.last', '最新收盤') + ' <b>' + j.last.toLocaleString() + '</b>　'
      + t('ded.target', '目標價') + ' <b>' + j.target.toLocaleString() + '</b>'
      + (j.custom_price ? '' : t('ded.useLast', '（未填，用最新收盤）'))
      + '</div>';
    h += dedBacktestHtml(j.backtest);
    for (const n of (j.mas || [50, 100, 150])){
      const key = String(n), f = j.flat[key];
      if (!f || f.ma == null){
        h += '<div class="card"><h2>' + n + 'MA</h2><div style="color:#999">'
          + t('ded.noData', '歷史收盤不足，算不出這條均線') + '</div></div>';
        continue;
      }
      h += dedCard(n + t('ded.maUnit', ' 日線'), f, j.max_days, j.target);
    }
    h += '<div class="ded-warn">' + t('ded.warn',
      '⚠️ 盤整扣抵是算術推估，回測是歷史頻率；兩者都不是預測，也不保證未來會重演。') + '</div>';
    $('#dedResult').innerHTML = h;
  } catch(e){
    $('#dedStatus').textContent = t('ded.fail', '試算失敗，請稍後再試');
  } finally { btn.disabled = false; }
}
if ($('#dedBtn')){
  $('#dedBtn').onclick = runDeduct;
  $('#dedSearch').oninput = dedSearch;
  document.querySelectorAll('input[name=dedKind]').forEach(el => { el.onchange = dedToggle; });
  document.addEventListener('click', e => {
    const p = $('#dedSearch') && $('#dedSearch').parentElement;
    if (p && !p.contains(e.target) && $('#dedSuggest')) $('#dedSuggest').classList.remove('show');
  });
}

/* ================= 風控管理（/risk）=================
   ⚠️ 進場價、追蹤最高價與停損只存在 localStorage（us_risk_positions），
      跟到價提醒的 us_push_cid 一樣不上傳。沒有帳號系統是刻意的取捨。 */
const RK_KEY = "us_risk_positions";
let rkList = [], rkStocks = [], rkLoaded = false, rkSugIdx = -1, rkLast = null;

function rkLoad(){
  try { return JSON.parse(localStorage.getItem(RK_KEY) || "{}") || {}; }
  catch(_){ return {}; }
}
function rkSave(o){ try { localStorage.setItem(RK_KEY, JSON.stringify(o)); } catch(_){} }
function rkMult(){ return parseFloat((document.querySelector("input[name=rkMult]:checked") || {}).value || "2"); }

async function rkLoadStocks(){
  if (rkLoaded) return;
  try {
    const r = await fetch("/api/stocklist", {headers: {"X-App-Token": APP_TOKEN}});
    if (!r.ok) throw new Error("stock list " + r.status);
    rkStocks = await r.json(); rkLoaded = true;
  } catch(e){
    $("#rkInput").placeholder = t("alert.loadFail", "股票清單載入失敗，請重新整理");
  }
}
async function rkSearch(){
  await rkLoadStocks();
  const raw = ($("#rkInput").value || "").trim(), kw = raw.toUpperCase();
  const box = $("#rkSuggest");
  if (!raw){ box.classList.remove("show"); return; }
  const hit = rkStocks.filter(s => s.code.indexOf(kw) === 0
    || (s.name || "").toUpperCase().indexOf(kw) >= 0
    || (s.name_zh || "").indexOf(raw) >= 0).slice(0, 20);
  rkSugIdx = -1;
  if (!hit.length){
    box.innerHTML = '<div class="empty">'
      + t("alert.notFound", "找不到符合的股票（僅限市值前 300 大）") + "</div>";
    box.classList.add("show"); return;
  }
  box.innerHTML = hit.map(s => {
    const nm = (LANG === "en") ? s.name : (s.name_zh || s.name);
    return '<div onclick="rkAdd(\'' + s.code + '\')"><b>' + s.code + "</b>" + nm + "</div>";
  }).join("");
  box.classList.add("show");
}
function rkAdd(code){
  $("#rkInput").value = "";
  $("#rkSuggest").classList.remove("show");
  if (rkList.indexOf(code) >= 0) return;
  if (rkList.length >= 5){
    $("#rkStatus").textContent = t("risk.max", "最多同時看 5 檔，請先移除一檔");
    return;
  }
  rkList.push(code); rkChips(); $("#rkStatus").textContent = "";
}
function rkDel(code){
  rkList = rkList.filter(x => x !== code);
  rkChips();
  if (rkLast) rkRender(rkLast);
}
function rkChips(){
  $("#rkChips").innerHTML = rkList.map(c =>
    '<span class="chip">' + c + '<i onclick="rkDel(\'' + c + '\')">✕</i></span>').join("");
}

/* ⚠️⚠️ 移動停損：**只上移、不下調**。
   前次停損當下限，避免 ATR 變大時停損反而往下跑（那等於自己放寬認錯的標準）。
   ⚠️ 但**使用者手動改倍數時要重算**，不受前次下限限制 ——
      下限的用意是擋住「指標波動造成的放寬」，不是把使用者的決定鎖死。 */
function rkStops(sym, price, atr, mult){
  const all = rkLoad(), p = all[sym] || {};
  const entry = parseFloat(p.entry || "");
  if (!(entry > 0) || !(atr > 0)) return null;
  const peak = Math.max(parseFloat(p.peak || 0) || 0, price || 0, entry);
  const initial = entry - mult * atr;
  let trail = peak - mult * atr;
  const sameMult = String(p.mult || "") === String(mult);
  if (sameMult && p.stop != null) trail = Math.max(trail, parseFloat(p.stop));
  if (trail < initial) trail = initial;
  all[sym] = {entry: entry, peak: peak, stop: trail, mult: mult};
  rkSave(all);
  return {entry: entry, peak: peak, initial: initial, trail: trail};
}
function rkSetEntry(sym, v){
  const all = rkLoad(), p = all[sym] || {};
  const n = parseFloat(v);
  if (!(n > 0)){ delete all[sym]; rkSave(all); if (rkLast) rkRender(rkLast); return; }
  /* 改進場價等於重新開始一個部位：追蹤最高價與停損都要歸零重算。 */
  all[sym] = {entry: n, peak: n, stop: null, mult: null};
  rkSave(all); if (rkLast) rkRender(rkLast);
}

function rkFmt(v, d){ return (v == null) ? "—" : Number(v).toFixed(d == null ? 2 : d); }
function rkRender(data){
  rkLast = data;
  const mult = rkMult();
  const rows = (data.rows || []).filter(r => rkList.indexOf(r.symbol) >= 0);
  if (!rows.length){ $("#rkResult").innerHTML = ""; return; }
  $("#rkResult").innerHTML = rows.map(r => {
    const nm = (LANG === "en") ? r.name : (r.name_zh || r.name);
    const s = rkStops(r.symbol, r.close, r.atr, mult);
    let stopHtml = '<div class="rk-hint">'
      + t("risk.needEntry", "填入進場價後，這裡會算出初始停損與移動停損") + "</div>";
    if (s){
      const dist = (r.close && s.trail) ? (r.close - s.trail) / r.close * 100 : null;
      const lamp = (dist == null) ? "" : (dist < 0 ? "🔴" : (dist <= 5 ? "🟡" : "🟢"));
      stopHtml = '<div class="rk-stops">'
        + '<div><span>' + t("risk.initStop", "初始停損") + "</span><b>"
        + rkFmt(s.initial) + "</b></div>"
        + '<div><span>' + t("risk.trailStop", "移動停損") + "</span><b>"
        + rkFmt(s.trail) + "</b></div>"
        + '<div><span>' + t("risk.peak", "設定後最高") + "</span><b>"
        + rkFmt(s.peak) + "</b></div>"
        + '<div><span>' + t("risk.dist", "距離停損") + "</span><b>" + lamp + " "
        + (dist == null ? "—" : (dist.toFixed(1) + "%")) + "</b></div></div>";
    }
    return '<div class="card rk-card">'
      + '<div class="rk-h"><b>' + r.symbol + "</b><span>" + nm + "</span>"
      + '<i onclick="rkDel(\'' + r.symbol + '\')">✕</i></div>'
      + '<div class="rk-sub">' + t("th.last", "收盤") + " " + rkFmt(r.close)
      + (r.as_of ? ("　" + r.as_of) : "") + "</div>"
      + '<div class="rk-grid">'
      + '<div class="rk-i"><div class="k">ATR（' + (data.atr_period || 14) + '）</div><div class="v">'
      + rkFmt(r.atr) + (r.atr_pct ? ('　<small>' + r.atr_pct + "%</small>") : "")
      + '</div><div class="n">' + t("risk.nAtr", "每日典型波動，停損距離的單位") + "</div></div>"
      + '<div class="rk-i"><div class="k">' + t("risk.kVol", "半年年化波動率") + '</div><div class="v">'
      + (r.vol == null ? "—" : (r.vol + "%"))
      + '</div><div class="n">' + t("risk.nVol", "整體顛簸程度，用來決定部位大小") + "</div></div>"
      + '<div class="rk-i"><div class="k">' + t("risk.kAlign", "均線趨勢") + '</div><div class="v">'
      + alignName(r.align)
      + '</div><div class="n">' + t("risk.nAlign", "趨勢還在不在") + "</div></div>"
      + '<div class="rk-i"><div class="k">Beta</div><div class="v">' + rkFmt(r.beta)
      + '</div><div class="n">' + t("risk.nBeta", "對納斯達克綜合指數的連動；>1 比大盤敏感") + "</div></div>"
      + "</div>"
      + '<div class="rk-entry"><span>' + t("risk.entry", "進場價") + "</span>"
      + '<input type="number" step="0.01" value="' + ((rkLoad()[r.symbol] || {}).entry || "")
      + '" onchange="rkSetEntry(\'' + r.symbol + '\', this.value)"></div>'
      + stopHtml
      + '<details class="rk-analysis"><summary>' + (LANG==="en"?"Stock analysis: RS & breakout structure":"個股分析：RS 與飆股結構") + '</summary>'
      + '<div class="rk-rs-grid"><div><small>20D RS</small><b>' + rkFmt(r.rs20,0) + '</b></div><div><small>60D RS</small><b>' + rkFmt(r.rs60,0) + '</b></div><div><small>120D RS</small><b>' + rkFmt(r.rs120,0) + '</b></div></div>'
      + structurePanel({structure:r.structure}) + '</details></div>';
  }).join("");
  setupStructureCharts($("#rkResult"));
}

async function runRisk(){
  if (!rkList.length){
    $("#rkStatus").textContent = t("risk.none", "請先選擇至少一檔股票");
    return;
  }
  const btn = $("#rkBtn");
  btn.disabled = true;
  $("#rkStatus").textContent = t("risk.calc", "計算中…（第一次會抓資料，約十幾秒）");
  try {
    const r = await fetch("/api/risk", {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-App-Token": APP_TOKEN},
      body: JSON.stringify({symbols: rkList})
    });
    if (r.status === 403){ retryOnStaleToken(); return; }
    const j = await r.json();
    if (j.error){ $("#rkStatus").textContent = j.error; return; }
    $("#rkStatus").textContent = "";
    rkRender(j);
  } catch(e){
    $("#rkStatus").textContent = t("risk.fail", "計算失敗，請稍後再試");
  } finally { btn.disabled = false; }
}

if ($("#rkBtn")){
  $("#rkBtn").onclick = runRisk;
  $("#rkInput").oninput = rkSearch;
  document.querySelectorAll("input[name=rkMult]").forEach(el => {
    el.onchange = () => { if (rkLast) rkRender(rkLast); };
  });
}

/* ---- 美國利率與購買力 ---- */
const MACRO_EN = {
  us2y:"US 2Y Treasury", us10y:"US 10Y Treasury", us30y:"US 30Y Treasury",
  jp2y:"Japan 2Y Government Bond", jp10y:"Japan 10Y Government Bond", jp30y:"Japan 30Y Government Bond",
  "br.snapTitle":"Today's Market Breadth",
  "br.snapIntro":"An index can be held up by a few heavyweights. This shows how many individual stocks are actually in trend — when the index and breadth diverge, breadth usually tells the truth first.",
  "br.above":"Above",
  "br.nh":"60-day new highs",
  "br.nodata":"insufficient data",
  "br.snapAsOf":"As of",
  "br.snapNote":"Denominators count only stocks with enough trading days for that average, so the three lines differ (newly listed names cannot fill 200 days). New highs use a 2% tolerance. Moving-average counts show how many remain in trend; new-high counts show how many are breaking out — the latter usually falls first, because it needs fresh buying.",
  cpi_ytd:"YTD Cumulative CPI", cpi_5y:"5-Year Cumulative CPI",
  cpi_10y:"10-Year Cumulative CPI"
};
function macroTile(it){
  const name = (LANG === "en" && MACRO_EN[it.key]) ? MACRO_EN[it.key] : it.label;
  const unit = it.unit ? `<small>${it.unit}</small>` : "";
  let sub = it.date || "";
  if (it.base_date){
    sub += (LANG === "en" ? " · base " : " · 基期 ") + it.base_date;
  } else if (it.chg !== undefined){
    const arrow = it.chg > 0 ? "▲ +" : (it.chg < 0 ? "▼ " : "・");
    sub += ` · ${arrow}${Math.abs(it.chg)}`;
  }
  return `<div class="mstat"><div class="ml">${name}</div><div class="mv">${it.value}${unit}</div><div class="msub">${sub}</div></div>`;
}
let US_YIELD_DAYS=756;
function yieldPeriodChange(rows,key){
  const valid=(rows||[]).filter(r=>Number.isFinite(Number(r[key])));
  if(valid.length<2)return null;
  const first=valid[0],last=valid[valid.length-1];
  const start=Number(first[key]),end=Number(last[key]);
  return {start,end,bp:(end-start)*100,startDate:first.date,endDate:last.date};
}
function yieldChart(rows,market="us",days=756){
  if (!rows || rows.length < 2) return "";
  rows=market==="us"?rows.slice(-Math.min(rows.length,Number(days)||756)):rows;
  const W=900,H=330,L=52,R=18,T=18,B=38,keys=[market+"2y",market+"10y",market+"30y"];
  const colors={[keys[0]]:"#c87533",[keys[1]]:"#3f718c",[keys[2]]:"#7a5b9e"};
  const vals=rows.flatMap(r=>keys.map(k=>Number(r[k])).filter(Number.isFinite));
  let min=Math.floor((Math.min(...vals)-.15)*2)/2,max=Math.ceil((Math.max(...vals)+.15)*2)/2;if(max<=min)max=min+1;
  const x=i=>L+i*(W-L-R)/(rows.length-1),y=v=>T+(max-v)*(H-T-B)/(max-min);
  let grid="";for(let i=0;i<=4;i++){const v=min+(max-min)*i/4,yy=y(v);grid+=`<line x1="${L}" y1="${yy}" x2="${W-R}" y2="${yy}" stroke="var(--grounds)"/><text x="${L-8}" y="${yy+4}" text-anchor="end" fill="var(--mocha)" font-size="11">${v.toFixed(1)}%</text>`;}
  const paths=keys.map(k=>{let d="";rows.forEach((r,i)=>{if(Number.isFinite(Number(r[k])))d+=(d?"L":"M")+x(i).toFixed(1)+" "+y(Number(r[k])).toFixed(1)+" ";});return `<path d="${d}" fill="none" stroke="${colors[k]}" stroke-width="2.2"/>`;}).join("");
  const ticks=[0,Math.floor((rows.length-1)/2),rows.length-1].map(i=>`<text x="${x(i)}" y="${H-10}" text-anchor="middle" fill="var(--mocha)" font-size="11">${rows[i].date.slice(0,7)}</text>`).join("");
  const period=Number(days)===63?(LANG==="en"?"3 months":"三個月"):(Number(days)===252?(LANG==="en"?"1 year":"一年"):(LANG==="en"?"3 years":"三年"));
  const title=market==="jp"?(LANG==="en"?"Japan government bond yields — 3 years":"日圓利率｜日債 2Y／10Y／30Y 三年走勢"):(LANG==="en"?`US Treasury yields — ${period}`:`美債 2Y／10Y／30Y ${period}走勢`);
  const controls=market==="us"?`<div class="yield-periods" role="group" aria-label="${LANG==="en"?"Chart period":"圖表週期"}">${[[63,LANG==="en"?"3M":"3個月"],[252,LANG==="en"?"1Y":"1年"],[756,LANG==="en"?"3Y":"3年"]].map(([value,label])=>`<button type="button" class="${Number(days)===value?"on":""}" data-yield-days="${value}">${label}</button>`).join("")}</div>`:"";
  const changeStrip=market==="us"?`<div class="yield-period-change"><div class="yield-period-change-title">${LANG==="en"?period+" change":period+"殖利率變化"}（${rows[0].date} → ${rows[rows.length-1].date}）</div><div class="yield-change-grid">${keys.map(k=>{const ch=yieldPeriodChange(rows,k);if(!ch)return"";const bp=(ch.bp>0?"+":"")+ch.bp.toFixed(0);return `<div class="yield-change-item"><div class="yield-change-main"><span class="yield-change-key">${k.slice(2).toUpperCase()}</span><b class="yield-change-value">${bp} bp</b></div><span class="yield-change-range">${ch.start.toFixed(2)}% → ${ch.end.toFixed(2)}%</span></div>`;}).join("")}</div></div>`:"";
  return `<div class="card yield-card" data-yield-card="${market}"><div class="yield-chart-head"><h2>${title}</h2>${controls}</div><div class="yield-legend"><span><i style="background:${colors[keys[0]]}"></i>2Y</span><span><i style="background:${colors[keys[1]]}"></i>10Y</span><span><i style="background:${colors[keys[2]]}"></i>30Y</span></div>${changeStrip}<svg class="yield-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="${market==='jp'?'Japan government bond':'US Treasury'} yield chart" data-market="${market}" data-min="${min}" data-max="${max}">${grid}${paths}${ticks}<g class="yield-hover" visibility="hidden" pointer-events="none"><line class="yield-cross" y1="${T}" y2="${H-B}" stroke="var(--espresso)" stroke-width="1" stroke-dasharray="4 3" opacity=".55"/>${keys.map(k=>`<circle data-key="${k}" r="5" fill="${colors[k]}" stroke="white" stroke-width="2"/>`).join("")}<g class="yield-tip"><rect width="240" height="136" rx="12" fill="var(--espresso)" stroke="var(--grounds)" stroke-width="2" opacity=".96"/><text x="16" y="29" fill="white" font-size="20" font-weight="700"></text><text data-key="${keys[0]}" x="16" y="60" fill="white" font-size="20"></text><text data-key="${keys[1]}" x="16" y="90" fill="white" font-size="20"></text><text data-key="${keys[2]}" x="16" y="120" fill="white" font-size="20"></text></g></g><rect class="yield-hit" x="${L}" y="${T}" width="${W-L-R}" height="${H-T-B}" fill="transparent" style="cursor:crosshair;touch-action:none"/></svg><div class="status">${LANG==="en"?"Hover or drag to inspect daily yields.":"將滑鼠移到圖上，或用手指拖曳，可查看每日利率。"}</div></div>`;
}
function setupYieldHover(svg,rows){
  if(!svg||!rows||rows.length<2)return;
  const W=900,H=330,L=52,R=18,T=18,B=38,min=Number(svg.dataset.min),max=Number(svg.dataset.max);
  const market=svg.dataset.market||"us",keys=[market+"2y",market+"10y",market+"30y"];
  const hover=svg.querySelector(".yield-hover"),cross=svg.querySelector(".yield-cross"),tip=svg.querySelector(".yield-tip");
  const x=i=>L+i*(W-L-R)/(rows.length-1),y=v=>T+(max-v)*(H-T-B)/(max-min);
  function show(ev){
    const rect=svg.getBoundingClientRect(),px=(ev.clientX-rect.left)*W/rect.width;
    const i=Math.max(0,Math.min(rows.length-1,Math.round((px-L)*(rows.length-1)/(W-L-R)))),row=rows[i],xx=x(i);
    hover.setAttribute("visibility","visible");cross.setAttribute("x1",xx);cross.setAttribute("x2",xx);
    keys.forEach(k=>{const c=hover.querySelector(`circle[data-key="${k}"]`);c.setAttribute("cx",xx);c.setAttribute("cy",y(Number(row[k])));hover.querySelector(`text[data-key="${k}"]`).textContent=`${k.slice(2).toUpperCase()}: ${Number(row[k]).toFixed(2)}%`;});
    hover.querySelector("text:not([data-key])").textContent=row.date;
    tip.setAttribute("transform",`translate(${xx>W-265?xx-250:xx+10} ${T+8})`);
  }
  svg.addEventListener("pointermove",show);svg.addEventListener("pointerdown",show);
  svg.addEventListener("pointerleave",()=>hover.setAttribute("visibility","hidden"));
}
function usJapanSpreadRows(usRows,jpRows){
  const jpByDate=new Map((jpRows||[]).map(r=>[r.date,r]));
  return (usRows||[]).map(us=>{
    const jp=jpByDate.get(us.date); if(!jp)return null;
    const row={date:us.date};
    for(const tenor of ['2y','10y','30y']){
      const a=Number(us['us'+tenor]),b=Number(jp['jp'+tenor]);
      if(!Number.isFinite(a)||!Number.isFinite(b))return null;
      row['spread'+tenor]=a-b;
    }
    return row;
  }).filter(Boolean);
}
let US_JP_SPREAD_DAYS=756;
function usJapanSpreadChart(usRows,jpRows,days=756){
  let rows=usJapanSpreadRows(usRows,jpRows);
  if(rows.length<2)return '';
  rows=rows.slice(-Math.min(rows.length,Number(days)||756));
  const W=900,H=330,L=58,R=18,T=18,B=38,keys=['spread2y','spread10y','spread30y'];
  const colors={spread2y:'#c87533',spread10y:'#3f718c',spread30y:'#7a5b9e'};
  const vals=rows.flatMap(r=>keys.map(k=>Number(r[k])).filter(Number.isFinite));
  let min=Math.floor((Math.min(...vals)-.10)*2)/2,max=Math.ceil((Math.max(...vals)+.10)*2)/2;
  if(min>0)min=0;if(max<0)max=0;if(max<=min)max=min+1;
  const x=i=>L+i*(W-L-R)/(rows.length-1),y=v=>T+(max-v)*(H-T-B)/(max-min);
  let grid='';for(let i=0;i<=4;i++){const v=min+(max-min)*i/4,yy=y(v);grid+=`<line x1="${L}" y1="${yy}" x2="${W-R}" y2="${yy}" stroke="var(--grounds)"/><text x="${L-8}" y="${yy+4}" text-anchor="end" fill="var(--mocha)" font-size="11">${v.toFixed(1)} pp</text>`;}
  if(min<0&&max>0){const zero=y(0);grid+=`<line x1="${L}" y1="${zero}" x2="${W-R}" y2="${zero}" stroke="var(--espresso)" stroke-width="1.2" opacity=".55"/>`;}
  const paths=keys.map(k=>{let d='';rows.forEach((r,i)=>{if(Number.isFinite(Number(r[k])))d+=(d?'L':'M')+x(i).toFixed(1)+' '+y(Number(r[k])).toFixed(1)+' ';});return `<path d="${d}" fill="none" stroke="${colors[k]}" stroke-width="2.2"/>`;}).join('');
  const ticks=[0,Math.floor((rows.length-1)/2),rows.length-1].map(i=>`<text x="${x(i)}" y="${H-10}" text-anchor="middle" fill="var(--mocha)" font-size="11">${rows[i].date.slice(0,7)}</text>`).join('');
  const period=Number(days)===63?(LANG==='en'?'3 months':'三個月'):(Number(days)===252?(LANG==='en'?'1 year':'一年'):(LANG==='en'?'3 years':'三年'));
  const controls=`<div class="yield-periods" role="group" aria-label="${LANG==='en'?'US-Japan spread chart period':'美日利差圖表週期'}">${[[63,LANG==='en'?'3M':'3個月'],[252,LANG==='en'?'1Y':'1年'],[756,LANG==='en'?'3Y':'3年']].map(([value,label])=>`<button type="button" class="${Number(days)===value?'on':''}" data-spread-days="${value}">${label}</button>`).join('')}</div>`;
  return `<div class="card yield-card yield-spread-card"><div class="yield-chart-head"><h2>${LANG==='en'?`US–Japan yield spread — ${period}`:`美日利差｜美債 − 日債・${period}`}</h2>${controls}</div><div class="yield-legend"><span><i style="background:${colors.spread2y}"></i>2Y</span><span><i style="background:${colors.spread10y}"></i>10Y</span><span><i style="background:${colors.spread30y}"></i>30Y</span></div><svg class="yield-chart spread-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="US minus Japan government bond yield spread chart" data-min="${min}" data-max="${max}">${grid}${paths}${ticks}<g class="yield-hover" visibility="hidden" pointer-events="none"><line class="yield-cross" y1="${T}" y2="${H-B}" stroke="var(--espresso)" stroke-width="1" stroke-dasharray="4 3" opacity=".55"/>${keys.map(k=>`<circle data-key="${k}" r="5" fill="${colors[k]}" stroke="white" stroke-width="2"/>`).join('')}<g class="yield-tip"><rect width="250" height="136" rx="12" fill="var(--espresso)" stroke="var(--grounds)" stroke-width="2" opacity=".96"/><text x="16" y="29" fill="white" font-size="20" font-weight="700"></text><text data-key="spread2y" x="16" y="60" fill="white" font-size="20"></text><text data-key="spread10y" x="16" y="90" fill="white" font-size="20"></text><text data-key="spread30y" x="16" y="120" fill="white" font-size="20"></text></g></g><rect class="yield-hit" x="${L}" y="${T}" width="${W-L-R}" height="${H-T-B}" fill="transparent" style="cursor:crosshair;touch-action:none"/></svg><div class="status">${LANG==='en'?'Hover or drag to inspect the date and US-minus-Japan spreads.':'將滑鼠移到圖上，或用手指拖曳，可查看日期與美日利差。'}</div><p class="yield-spread-note">${LANG==='en'?'Spread = US Treasury yield − Japan government-bond yield. 1 percentage point = 100 bp. Exact-date observations are used so both markets refer to the same calendar date.':'利差＝美債殖利率 − 日債殖利率；1 個百分點＝100 bp。僅使用美日兩邊同日期都有資料的觀察值，避免錯配交易日。'}</p></div>`;
}
function setupSpreadHover(svg,rows){
  if(!svg||!rows||rows.length<2)return;
  const W=900,H=330,L=58,R=18,T=18,B=38,min=Number(svg.dataset.min),max=Number(svg.dataset.max),keys=['spread2y','spread10y','spread30y'];
  const hover=svg.querySelector('.yield-hover'),cross=svg.querySelector('.yield-cross'),tip=svg.querySelector('.yield-tip');
  const x=i=>L+i*(W-L-R)/(rows.length-1),y=v=>T+(max-v)*(H-T-B)/(max-min);
  function show(ev){
    const rect=svg.getBoundingClientRect(),px=(ev.clientX-rect.left)*W/rect.width;
    const i=Math.max(0,Math.min(rows.length-1,Math.round((px-L)*(rows.length-1)/(W-L-R)))),row=rows[i],xx=x(i);
    hover.setAttribute('visibility','visible');cross.setAttribute('x1',xx);cross.setAttribute('x2',xx);
    keys.forEach(k=>{const v=Number(row[k]),c=hover.querySelector(`circle[data-key="${k}"]`);if(Number.isFinite(v)){c.setAttribute('visibility','visible');c.setAttribute('cx',xx);c.setAttribute('cy',y(v));hover.querySelector(`text[data-key="${k}"]`).textContent=`${k.replace('spread','').toUpperCase()}: ${v>=0?'+':''}${v.toFixed(2)} pp (${v>=0?'+':''}${(v*100).toFixed(0)} bp)`;}else{c.setAttribute('visibility','hidden');hover.querySelector(`text[data-key="${k}"]`).textContent=`${k.replace('spread','').toUpperCase()}: —`;}}); 
    hover.querySelector('text:not([data-key])').textContent=row.date;
    tip.setAttribute('transform',`translate(${xx>W-275?xx-260:xx+10} ${T+8})`);
  }
  svg.addEventListener('pointermove',show);svg.addEventListener('pointerdown',show);
  svg.addEventListener('pointerleave',()=>hover.setAttribute('visibility','hidden'));
}
function broadInflationCard(data){
  if(!data || !data.periods || !data.periods.length){
    return '<div class="card"><h2>廣義購買力通膨 <small style="font-size:.72em;font-weight:600;opacity:.72">推估值</small></h2><div class="status">推估通膨資料暫時無法完成計算；官方 CPI 仍可正常使用。</div></div>';
  }
  const labelEn={'近一年':'1 year','本年度':'YTD','近五年':'5 years','近十年':'10 years'};
  const rows=data.periods.map(p=>`<div class="mstat broad-inflation-stat"><div class="ml">${LANG==='en'?(labelEn[p.label]||p.label):p.label}</div><div class="mv">${Number(p.broad).toFixed(2)}%</div><div class="broad-source-line">CPI ${Number(p.cpi).toFixed(2)}%</div><div class="broad-source-line">${LANG==='en'?'Home prices':'住宅價格'} ${Number(p.housing).toFixed(2)}%</div></div>`).join('');
  return `<div class="card broad-inflation-card"><h2>${LANG==='en'?'Broad purchasing-power inflation':'廣義購買力通膨'} <small style="font-size:.72em;font-weight:600;opacity:.72">${LANG==='en'?'estimate':'推估值'}</small></h2><div class="macro-grid">${rows}</div><p style="margin:12px 0 0;font-size:12px;line-height:1.7;opacity:.78">${LANG==='en'?'CPI 75% + home prices 25%, geometrically weighted. This is a Stock Coffee research estimate, not the official CPI.':'CPI 75% + 住宅價格 25%，採幾何加權；這是 Stock Coffee 研究型購買力指標，不是官方 CPI。'}</p><div class="msub" style="margin-top:8px">${data.source_note||''} · ${LANG==='en'?'latest common period':'最新共同期間'} ${data.source_period||''}</div></div>`;
}
let MACRO_CACHE=null;
async function loadMacro(cachedData=null){
  const box = $("#macroBox");
  if (!box) return;
  box.innerHTML = `<div class="status">${t("pmac.loading", "讀取美國利率與 CPI…")}</div>`;
  try {
    const data = cachedData || await (await fetch("/api/macro")).json();
    MACRO_CACHE=data;
    const byKey = {};
    (data.items || []).forEach(it => byKey[it.key] = it);
    const groups = [
      [t("pmac.bonds", "美國公債殖利率"), ["us2y", "us10y", "us30y"]],
      [LANG==="en"?"Japan government bonds":"日本公債（日圓利率）", ["jp2y", "jp10y", "jp30y"]],
      [t("pmac.cpi", "累積物價漲幅"), ["cpi_ytd", "cpi_5y", "cpi_10y"]]
    ];
    const card = group => {
      const tiles = group[1].filter(k => byKey[k]).map(k => macroTile(byKey[k])).join("");
      return tiles ? `<div class="card"><h2>${group[0]}</h2><div class="macro-grid">${tiles}</div></div>` : "";
    };
    let html = `<div class="macro-countries">${groups.slice(0,2).map(card).join("")}</div>`;
    html += card(groups[2]);
    html += broadInflationCard(data.broad_inflation);
    html += `<div class="macro-yields">${yieldChart(data.yield_history,"us",US_YIELD_DAYS)}${yieldChart(data.jp_yield_history,"jp")}${usJapanSpreadChart(data.yield_history,data.jp_yield_history,US_JP_SPREAD_DAYS)}</div>`;
    if (data.yield_conclusions && data.yield_conclusions.length){
      html += `<div class="card"><h2>${LANG==="en"?"Yield curve reading":"殖利率判讀卡"}</h2><div class="reading-card"><div class="reading-row"><b>${LANG==="en"?"Data":"數據"}</b><span>${LANG==="en"?`Checked ${data.updated||"—"}; latest available closing yields.`:`資料檢查日 ${data.updated||"—"}；顯示最近可用收盤殖利率。`}</span></div><div class="reading-row"><b>${LANG==="en"?"Reading":"解讀"}</b><ul class="yield-findings">${data.yield_conclusions.map(c=>`<li class="${c.level||""}">${c.text}</li>`).join("")}</ul></div><div class="reading-row"><b>${LANG==="en"?"Limit":"限制"}</b><span>${LANG==="en"?"Rule-based review of past reversals, percentiles and curve spreads; it cannot predict the next rate move.":"依過去反轉、百分位與曲線利差整理，不能據此預測下一次利率方向。"}</span></div></div></div>`;
    }
    if (!html) html = `<div class="status">${t("pmac.none", "暫時無法取得資料，請稍後再試。")}</div>`;
    else html += `<div class="status">${LANG === "en" ? "Checked" : "資料檢查日"}：${data.updated || "—"}</div>`;
    box.innerHTML = html;
    setupYieldHover(box.querySelector('.yield-chart[data-market="us"]'),data.yield_history.slice(-Math.min(data.yield_history.length,US_YIELD_DAYS)));
    setupYieldHover(box.querySelector('.yield-chart[data-market="jp"]'),data.jp_yield_history);
    setupSpreadHover(box.querySelector('.spread-chart'),usJapanSpreadRows(data.yield_history,data.jp_yield_history).slice(-Math.min(usJapanSpreadRows(data.yield_history,data.jp_yield_history).length,US_JP_SPREAD_DAYS)));
    box.querySelectorAll('[data-spread-days]').forEach(button=>button.addEventListener('click',()=>{
      US_JP_SPREAD_DAYS=Number(button.dataset.spreadDays)||756;
      loadMacro(MACRO_CACHE);
    }));
    box.querySelectorAll('[data-yield-days]').forEach(button=>button.addEventListener('click',()=>{
      US_YIELD_DAYS=Number(button.dataset.yieldDays)||756;
      loadMacro(MACRO_CACHE);
    }));
  } catch(e){
    box.innerHTML = `<div class="status">${t("pmac.none", "暫時無法取得資料，請稍後再試。")}</div>`;
  }
}

/* ---- 全站資料品質提示：外觀切換不改變這個固定資訊層級。 ---- */
let DATA_HEALTH=null;
const PAGE_DATA_SOURCES={home:['market_returns','market_breadth','nasdaq_index','fed_policy','treasury_actions'],pind:['market_breadth'],pmac:['us_yields','jp_yields'],p1:['market_returns'],p3:['market_returns'],pstructure:['market_returns'],pgrow:['market_returns'],pbeat:['market_returns'],p11:['nasdaq_index'],p7:['nasdaq_index'],p8:['market_returns'],p10:['nasdaq_index'],p4:['market_returns'],p5:['market_returns'],p9:['market_returns']};
function qualityChip(item){const cls={ok:'dq-ok',pending:'dq-pending',warn:'dq-warn',danger:'dq-danger'}[item.severity]||'dq-danger';const zh=`${item.label_zh||'資料'}：${item.status_zh||'更新失敗，沿用舊資料'}`;const en=`${item.label_en||'Data'}: ${item.status_en||'Update failed; using older data'}`;return `<span class="data-quality-chip ${cls}" title="${item.actual||''}"><span class="q-zh"${LANG==='zh'?'':' style="display:none"'}>${zh}</span><span class="q-en"${LANG==='en'?'':' style="display:none"'}>${en}</span></span>`}
function renderDataQuality(){if(!DATA_HEALTH)return;Object.entries(PAGE_DATA_SOURCES).forEach(([pid,keys])=>{const page=document.getElementById(pid);if(!page)return;let strip=page.querySelector(':scope > .data-quality-strip');if(!strip){strip=document.createElement('div');strip.className='data-quality-strip'}page.append(strip);strip.innerHTML=keys.map(k=>qualityChip(DATA_HEALTH.items[k]||{})).join('')})}
async function loadDataQuality(){try{DATA_HEALTH=await readJson(await fetch('/api/data-health'));renderDataQuality()}catch(e){DATA_HEALTH={items:{market_returns:{severity:'danger',status_zh:'更新失敗，沿用舊資料',status_en:'Update failed; using older data',label_zh:'資料',label_en:'Data'}}};Object.keys(PAGE_DATA_SOURCES).forEach(k=>PAGE_DATA_SOURCES[k]=['market_returns']);renderDataQuality()}}
loadDataQuality();

/* ---- 產業分析 ---- */
let IND_DATA=null,IND_SORT="median20",IND_STRUCTURE="",IND_KIND="subindustry",IND_RELEVANCE="",IND_QUERY="";
const IND_QUAD_EXPANDED={};
const indPct=v=>`<span style="color:${Number(v)>=0?'#278153':'#c84335'}">${Number(v)>=0?'+':''}${Number(v).toFixed(2)}%</span>`;
const indDelta=v=>v==null?'—':`${Number(v)>=0?'▲':'▼'} ${Math.abs(Number(v)).toFixed(2)} ${LANG==='en'?'pp':'個百分點'}`;
function staleNote(date){const d=new Date(String(date).slice(0,10)+'T12:00:00'),today=new Date();if(!Number.isFinite(d.getTime()))return LANG==="en"?' · ⚠️ Data date unavailable':' · ⚠️ 缺少資料日期';d.setHours(12,0,0,0);today.setHours(12,0,0,0);let n=0;while(d<today){d.setDate(d.getDate()+1);if(d.getDay()>0&&d.getDay()<6)n++;}return n>1?(LANG==="en"?` · ⚠️ ${n} weekdays behind; updating`:` · ⚠️ 落後 ${n} 個平日，正在更新`):'';}
function indName(row){return LANG==="zh"?(row.name_zh||row.name):row.name}
function indEsc(v){const d=document.createElement("div");d.textContent=String(v||"");return d.innerHTML;}
function industryStructurePass(status){return !IND_STRUCTURE||status===IND_STRUCTURE||(IND_STRUCTURE==="qualified"&&(status==="matched"||status==="near"))||(IND_STRUCTURE==="all_stages"&&(status==="matched"||status==="near"||status==="developing"));}
function industryRelevancePass(level){return !IND_RELEVANCE||level==="core"||(IND_RELEVANCE==="important"&&level==="important");}
function industryRelevanceBadge(level){if(IND_KIND==="official"||!level)return "";const labels=LANG==="en"?{core:"Core",important:"Important",secondary:"Related"}:{core:"核心",important:"重要",secondary:"關聯"};return `<span class="ind-relevance-badge">${labels[level]||level}</span>`;}
function industryStructureBadge(status){if(status==="matched")return `<span class="ind-structure-badge matched">${LANG==="en"?"Match":"結構符合"}</span>`;if(status==="near")return `<span class="ind-structure-badge near">${LANG==="en"?"Nearly complete":"接近完成"}</span>`;if(status==="developing")return `<span class="ind-structure-badge developing">${LANG==="en"?"Developing":"發展中"}</span>`;return "";}
function industryReason(stock){if(IND_KIND==="official")return "";const reason=LANG==="en"?(stock.reason_en||stock.reason_zh):(stock.reason_zh||stock.reason_en);return reason?`<small class="ind-stock-reason"><b>${LANG==="en"?"Why:":"分類理由："}</b> ${indEsc(reason)}</small>`:"";}
function industryInsight(row){const concentration=Number(row.leader_concentration_pct||0),concentrated=concentration>=60;if(row.quadrant==="recovery")return {cls:"early",label:LANG==="en"?"Short-term recovery":"短線轉強、長線仍弱",reading:LANG==="en"?"The 60-day trend is still weak, but the latest 20 days have turned positive: an early recovery, not a confirmed uptrend.":"60 日仍弱、最近 20 日已轉正，屬於復甦初期，還不是已確認的上升趨勢。"};if(row.quadrant==="weak")return {cls:"weak",label:LANG==="en"?"Broad weakness":"全面偏弱",reading:LANG==="en"?"Both short- and medium-term median returns remain negative; wait for participation to improve.":"短中期中位報酬皆為負，需等待上漲家數與趨勢改善。"};if(row.quadrant==="cooling")return {cls:"early",label:LANG==="en"?"Cooling from strength":"高檔降溫",reading:LANG==="en"?"The 60-day trend remains positive, but the latest 20 days have cooled.":"60 日趨勢仍為正，但近 20 日已降溫。"};if(concentrated)return {cls:"concentrated",label:LANG==="en"?"Few leaders":"少數領先",reading:LANG==="en"?"Most positive performance is concentrated in the top three stocks; the group has not strengthened broadly.":"正報酬多集中在前三檔，群組尚未全面轉強。"};if(Number(row.win20_pct)>=60)return {cls:"broad",label:LANG==="en"?"Broad advance":"全面轉強",reading:LANG==="en"?"Strength is supported by broad participation rather than only a few leaders.":"上漲家數過半且領先股不過度集中，整體轉強的可信度較高。"};return {cls:"early",label:LANG==="en"?"Mixed participation":"動能分歧",reading:LANG==="en"?"Momentum is positive, but participation is not yet broad; read returns together with breadth.":"動能為正但參與度仍不足，需搭配上漲家數判讀。"};}
function renderIndustries(){
  if(!IND_DATA||!$("#indRank"))return;
  const kindButtons=document.querySelectorAll("#indKindTabs button");const kindLabels=LANG==="en"?["Sub-industries","Investment Themes","Nasdaq Sectors"]:["細產業","概念題材","Nasdaq Sector"];kindButtons.forEach((button,i)=>button.textContent=kindLabels[i]);
  if($("#indStructureLabel"))$("#indStructureLabel").textContent=LANG==="en"?"Structure":"結構";if($("#indRelevanceLabel"))$("#indRelevanceLabel").textContent=LANG==="en"?"Relevance":"關聯程度";
  const structureSelect=$("#indStructureFilter");if(structureSelect){structureSelect.innerHTML=LANG==="en"?'<option value="">Any structure</option><option value="developing">Developing</option><option value="near">Nearly complete</option><option value="matched">Structure match</option><option value="all_stages">All candidates</option><option value="qualified">Match or nearly complete</option>':'<option value="">不限結構</option><option value="developing">結構發展中</option><option value="near">接近完成</option><option value="matched">結構符合</option><option value="all_stages">全部結構候選</option><option value="qualified">符合或接近完成</option>';structureSelect.value=IND_STRUCTURE;}
  const relevanceSelect=$("#indRelevanceFilter");if(relevanceSelect){relevanceSelect.innerHTML=LANG==="en"?'<option value="">All relevance</option><option value="important">Core + important</option><option value="core">Core only</option>':'<option value="">全部關聯</option><option value="important">核心＋重要</option><option value="core">只看核心</option>';relevanceSelect.value=IND_RELEVANCE;relevanceSelect.disabled=IND_KIND==="official";}
  const sourceRows=IND_KIND==="theme"?(IND_DATA.themes||[]):IND_KIND==="official"?(IND_DATA.industries||[]):(IND_DATA.subindustries||[]),query=IND_QUERY.trim().toLocaleLowerCase();
  const rows=[...sourceRows].map(row=>{const groupText=`${row.name||""} ${row.name_zh||""}`.toLocaleLowerCase(),groupHit=!query||groupText.includes(query);let visible=(row.stocks||row.leaders||[]).filter(stock=>industryStructurePass(stock.structure_status)&&industryRelevancePass(stock.relevance));if(query&&!groupHit)visible=visible.filter(stock=>(`${stock.symbol} ${stock.name||""} ${stock.name_zh||""}`).toLocaleLowerCase().includes(query));return Object.assign({},row,{_visibleStocks:visible});}).filter(row=>row._visibleStocks.length).sort((a,b)=>Number(b[IND_SORT])-Number(a[IND_SORT]));
  const labels=LANG==="en"
    ?{median20:"20D median",median60:"60D median",win20_pct:"20D advancers",above50_pct:"Above 50MA",newhigh_pct:"60D highs"}
    :{median20:"20日中位",median60:"60日中位",win20_pct:"20日上漲",above50_pct:"站上50日線",newhigh_pct:"創60日新高"};
  const kindLabel=LANG==="en"?(IND_KIND==="theme"?"themes":IND_KIND==="official"?"Nasdaq sectors":"sub-industries"):(IND_KIND==="theme"?"概念題材":IND_KIND==="official"?"Nasdaq Sector":"細產業");
  $("#indStatus").textContent=LANG==="en"
    ?`As of ${IND_DATA.as_of} · ${rows.length} ranked ${kindLabel} · ${IND_DATA.sample} calculable stocks in the top ${IND_DATA.universe}${staleNote(IND_DATA.as_of)}`
    :`資料截至 ${IND_DATA.as_of} · ${rows.length} 組${kindLabel}參與排名 · 前 ${IND_DATA.universe} 大中 ${IND_DATA.sample} 檔可計算${staleNote(IND_DATA.as_of)}`;
  const meta=$("#indTaxonomyMeta");if(meta)meta.textContent=IND_KIND==="official"?(LANG==="en"?"Official Nasdaq Sector classifications; groups need at least five calculable stocks.":"Nasdaq 官方 Sector；可計算樣本少於 5 檔不排名。"):(LANG==="en"?`Labels reviewed as of ${IND_DATA.taxonomy_as_of||"—"} · ${IND_KIND==="theme"?(IND_DATA.theme_coverage||0)+" stocks carry a reviewed theme":"Nasdaq Industry provides sub-industry coverage for "+(IND_DATA.subindustry_coverage||0)+" stocks"} · minimum 3 stocks per group.`:`標籤截至 ${IND_DATA.taxonomy_as_of||"—"} · ${IND_KIND==="theme"?(IND_DATA.theme_coverage||0)+" 檔已有人工核准題材":"Nasdaq Industry 已涵蓋 "+(IND_DATA.subindustry_coverage||0)+" 檔"} · 每組至少 3 檔才排名。`);
  const search=$("#indSearch");if(search){const p=LANG==="en"?"Search industry, theme, company or ticker":"搜尋產業、題材、公司或代號";search.placeholder=p;search.setAttribute("aria-label",p);}const searchCount=$("#indSearchCount");if(searchCount)searchCount.textContent=query?(LANG==="en"?`${rows.length} groups`:`${rows.length} 組`):"";
  const activeFilters=Number(Boolean(IND_QUERY))+Number(Boolean(IND_STRUCTURE))+Number(Boolean(IND_RELEVANCE));if($("#indFilterSummary"))$("#indFilterSummary").textContent=LANG==="en"?`Filters ${activeFilters}`:`篩選 ${activeFilters} 項`;if($("#indFilterSort"))$("#indFilterSort").textContent=`${labels[IND_SORT]} ↓`;
  $("#indRank").innerHTML=rows.length?rows.map((r,i)=>{const concentration=Number(r.leader_concentration_pct||0),concentrated=concentration>=60,allStocks=r._visibleStocks,insight=industryInsight(r),overlaps=IND_KIND==="theme"?(r.overlaps||[]):[];const overlapHtml=overlaps.length?`<div class="ind-overlaps"><b>${LANG==="en"?"Frequently overlaps":"常一起出現的題材"}</b><div class="ind-overlap-list">${overlaps.map(x=>`<button type="button" class="ind-overlap-chip" data-overlap="${encodeURIComponent(indName(x))}">${indEsc(indName(x))} <small>· ${x.count} ${LANG==="en"?"shared":"檔重疊"} · ${Number(x.pct).toFixed(1)}%</small></button>`).join("")}</div></div>`:"";return `<details class="ind-row"><summary>
    <span class="ind-name">${i+1}. ${indEsc(indName(r))}<span class="ind-reading-badge ${insight.cls}">${insight.label}</span><small style="display:block;color:var(--mocha);font-weight:400">${IND_STRUCTURE||IND_RELEVANCE||IND_QUERY?allStocks.length+" / ":""}${r.count} ${LANG==="en"?"stocks · click for full list":"檔・點擊查看完整清單"}</small></span>
    <span class="ind-num"><small>${labels[IND_SORT]}</small><br><b>${IND_SORT.startsWith("median")?indPct(r[IND_SORT]):Number(r[IND_SORT]).toFixed(1)+"%"}</b></span>
    <span class="ind-num"><small>${LANG==="en"?"20D":"20日"}</small><br>${indPct(r.median20)}</span>
    <span class="ind-num"><small>${LANG==="en"?"60D":"60日"}</small><br>${indPct(r.median60)}</span>
    <span class="ind-num"><small>50MA</small><br>${r.above50_pct}%</span></summary>
    <div class="ind-change-grid"><div class="ind-change">${LANG==="en"?"20D vs prior 20D":"20 日較前 20 日"}<b>${indDelta(r.change20)}</b></div><div class="ind-change">${LANG==="en"?"60D vs prior 60D":"60 日較前 60 日"}<b>${indDelta(r.change60)}</b></div><div class="ind-change">${LANG==="en"?"Advance distribution":"漲勢分布"}<b>${concentrated?(LANG==="en"?"Concentrated":"偏集中"):(LANG==="en"?"Broad":"較分散")}</b><div class="ind-concentration"><div class="ind-concentration-track"><div class="ind-concentration-fill ${concentrated?"high":""}" style="width:${Math.min(100,concentration)}%"></div></div><small><span>${LANG==="en"?"Top 3":"前三檔"}</span><span>${concentration.toFixed(1)}%</span></small></div></div></div>
    <div class="reading-card"><div class="reading-row"><b>${LANG==="en"?"Data":"數據"}</b><span>${LANG==="en"?`20D median ${r.median20}%, 60D median ${r.median60}%, ${r.win20_pct}% advanced.`:`20 日中位報酬 ${r.median20}%，60 日中位報酬 ${r.median60}%，上漲家數比例 ${r.win20_pct}%。`}</span></div><div class="reading-row"><b>${LANG==="en"?"Reading":"解讀"}</b><span>${insight.reading}</span></div><div class="reading-row"><b>${LANG==="en"?"Limit":"限制"}</b><span>${LANG==="en"?"This is a current top-300, backward-looking sample and cannot predict whether group strength will continue.":"這是目前前 300 大的回顧樣本，不能據此預測群組強勢是否延續。"}</span></div></div>${overlapHtml}
    <div class="ind-leaders"><b>${LANG==="en"?"Group stock list (click a stock)":"群組股票清單（點擊查看個股）"}</b><div class="ind-stock-list">${allStocks.map(stock=>`<a class="ind-stock" href="/stock?code=${encodeURIComponent(stock.symbol)}"><span class="ind-stock-main"><b>${indEsc(stock.symbol)}</b> ${indEsc(LANG==="zh"?(stock.name_zh||stock.name):stock.name)}${industryRelevanceBadge(stock.relevance)}${industryStructureBadge(stock.structure_status)}</span><span>${indPct(stock.ret20)}</span>${industryReason(stock)}</a>`).join("")}</div></div></details>`}).join(""):`<div class="ind-structure-empty">${LANG==="en"?"No group contains stocks matching these filters.":"目前沒有群組含有符合篩選條件的個股。"}</div>`;
  const qs=LANG==="en"
    ?{strong:["Persistently Strong","Both 20D and 60D median returns are positive"],recovery:["Early Recovery","60D remains weak; 20D has turned positive"],cooling:["Cooling From Strength","60D remains positive; 20D has turned negative"],weak:["Persistently Weak","Both 20D and 60D median returns are negative"]}
    :{strong:["持續強勢","20日、60日中位報酬皆為正"],recovery:["低檔轉強","60日仍弱，20日已轉正"],cooling:["高檔降溫","60日仍強，20日轉負"],weak:["持續偏弱","20日、60日中位報酬皆為負"]};
  $("#indQuad").innerHTML=Object.entries(qs).map(([key,value])=>{const groupRows=rows.filter(r=>r.quadrant===key),expanded=Boolean(IND_QUAD_EXPANDED[IND_KIND+":"+key]),shown=expanded?groupRows:groupRows.slice(0,5),remaining=Math.max(0,groupRows.length-shown.length);return `<div class="ind-q"><b>${value[0]}</b><small style="color:var(--mocha)">${value[1]}</small><div>${shown.map(r=>`<span class="ind-chip">${indEsc(indName(r))} ${r.median20>=0?"+":""}${r.median20}%</span>`).join("")||`<span class="ind-chip">${LANG==="en"?"None":"目前無"}</span>`}</div>${groupRows.length>5?`<button class="ind-q-more" data-quad="${key}">${expanded?(LANG==="en"?"Show less":"收合"):(LANG==="en"?`Show all ${groupRows.length}`:`查看全部 ${groupRows.length} 組`)}${remaining?` · +${remaining}`:""}</button>`:""}</div>`;}).join("");
  document.querySelectorAll(".ind-q-more").forEach(button=>button.onclick=()=>{const key=IND_KIND+":"+button.dataset.quad;IND_QUAD_EXPANDED[key]=!IND_QUAD_EXPANDED[key];renderIndustries();});
  document.querySelectorAll(".ind-overlap-chip").forEach(button=>button.onclick=()=>{IND_QUERY=decodeURIComponent(button.dataset.overlap||"");const search=$("#indSearch");if(search)search.value=IND_QUERY;renderIndustries();$("#indRank")?.scrollIntoView({behavior:"smooth",block:"start"});});
}
async function loadIndustries(){
  if(IND_DATA||!$("#indRank"))return;
  $("#indStatus").textContent=LANG==="en"?"Loading sector data…":"讀取產業資料…";
  try{
    const data=await readJson(await fetch("/api/industries"));
    if(!data.ok)throw Error(data.error||(LANG==="en"?"No data":"無資料"));
    IND_DATA=data;renderIndustries();
  }catch(e){
    $("#indStatus").textContent=LANG==="en"
      ?"Sector analysis is being prepared. Please try again shortly."
      :"產業分析正在背景建立中，請稍後再試。";
  }
}
async function loadHomeIndustryBrief(){
  const box=$("#homeIndustryBrief");if(!box)return;
  try{
    const data=await readJson(await fetch("/api/industries"));
    if(!data.ok)throw Error();
    const top=[...(data.industries||[])].sort((a,b)=>Number(b.median20)-Number(a.median20)).slice(0,3);
    box.innerHTML=top.map((r,i)=>`<span>${industryRankLabel(i,r.median20)}・<b>${indEsc(indName(r))}</b> ${indPct(r.median20)}</span>`).join("")
      +`<span>${LANG==="en"?"As of":"資料截至"} ${data.as_of}</span>`;
  }catch(e){
    box.innerHTML=`<span>${LANG==="en"?"Sector data is updating; check again shortly":"產業資料正在更新，稍後再查看"}</span>`;
  }
}
document.querySelectorAll("#indTabs button").forEach(button=>button.onclick=()=>{
  IND_SORT=button.dataset.sort;
  document.querySelectorAll("#indTabs button").forEach(x=>x.classList.toggle("on",x===button));
  renderIndustries();if(window.matchMedia&&window.matchMedia("(max-width:560px)").matches&&$("#indFilterTools"))$("#indFilterTools").open=false;
});
document.querySelectorAll("#indKindTabs button").forEach(button=>button.onclick=()=>{IND_KIND=button.dataset.kind;IND_RELEVANCE="";document.querySelectorAll("#indKindTabs button").forEach(x=>x.classList.toggle("on",x===button));renderIndustries();});
if($("#indStructureFilter"))$("#indStructureFilter").onchange=event=>{IND_STRUCTURE=event.target.value;renderIndustries();};
if($("#indRelevanceFilter"))$("#indRelevanceFilter").onchange=event=>{IND_RELEVANCE=event.target.value;renderIndustries();};
if($("#indSearch"))$("#indSearch").oninput=event=>{IND_QUERY=event.target.value;renderIndustries();};
if($("#indFilterTools")&&window.matchMedia&&window.matchMedia("(max-width:560px)").matches)$("#indFilterTools").open=false;


/* ---- 長期成長股列表 ---- */
let GROW = null, GROW_SORT = "total";
function growNum(v, dp){
  return (v >= 0 ? "+" : "") + v.toLocaleString(undefined,
    {minimumFractionDigits: dp, maximumFractionDigits: dp}) + "%";
}
function growTable(){
  const rows = GROW.rows.slice().sort((a, b) =>
    GROW_SORT === "total" ? b.total_pct - a.total_pct : b.cagr_pct - a.cagr_pct);
  /* ⚠️ 分拆過的個股報酬被嚴重低估（Nasdaq 報價不還原分拆），要標出來 */
  const spun = new Set((GROW.jumps || []).filter(j => j.pct < -35).map(j => j.symbol));
  /* 主數字＝目前排序的那一個，副數字放另一個 —— 排序切換時兩者對調，
     使用者眼睛不用在欄位間找。 */
  const byTotal = GROW_SORT === "total";
  const pages = new Set((GROW.stock_pages || []).map(String));
  let h = `<div class="growlist">`;
  rows.forEach((r, i) => {
    const shortMark = r.full_period ? "" :
      ` <span title="${t("grow.shortT", "上市未滿十年，年化不穩")}">⚠️</span>`;
    const spinMark = spun.has(r.symbol) ?
      ` <span title="${t("grow.spinT", "期間有分拆，報酬被低估")}">✂️</span>` : "";
    const main = byTotal ? growNum(r.total_pct, 1) : growNum(r.cagr_pct, 2);
    const sub = byTotal
      ? `${t("grow.cagr", "年化")} ${growNum(r.cagr_pct, 2)}`
      : `${t("grow.total", "累計")} ${growNum(r.total_pct, 1)}`;
    h += `<div class="growrow${i < 3 ? " top" : ""}">`
       + `<div class="growrk">${i + 1}</div>`
       + `<div class="growmid"><div class="growsym">`
       + (pages.has(String(r.symbol).toUpperCase()) ? `<a href="/stock?code=${encodeURIComponent(r.symbol)}">${r.symbol}</a>` : r.symbol)
       + `${spinMark}</div>`
       + `<div class="growname">${r.name || ""}</div></div>`
       + `<div class="growval"><div class="growtot">${main}</div>`
       + `<div class="growsub">${sub} · ${r.years.toFixed(1)}${t("grow.yr", "年")}${shortMark}</div>`
       + `</div></div>`;
  });
  return h + "</div>";
}
function growRender(){
  const box = $("#resultGrow");
  if (!box || !GROW) return;
  const b = GROW.benchmark || {};
  const nBeat = GROW.rows.filter(r => r.cagr_pct > (b.cagr_pct || 0)).length;
  const nNeg = GROW.rows.filter(r => r.total_pct < 0).length;
  const sorted = GROW.rows.map(r => r.total_pct).sort((x, y) => x - y);
  const med = sorted[Math.floor(sorted.length / 2)];
  const on = s => GROW_SORT === s ? " active" : "";
  box.innerHTML =
    `<div class="card"><h2>${t("grow.bench", "同期納斯達克綜合指數")}</h2>`
    + `<div class="macro-grid">`
    + `<div class="mstat"><div class="ml">${t("grow.total", "累計漲幅")}</div>`
    + `<div class="mv">${growNum(b.total_pct || 0, 1)}</div>`
    + `<div class="msub">${b.start_date || ""} ~ ${b.end_date || ""}</div></div>`
    + `<div class="mstat"><div class="ml">${t("grow.cagr", "年化")}</div>`
    + `<div class="mv">${growNum(b.cagr_pct || 0, 2)}</div>`
    + `<div class="msub">${t("grow.benchNote", "指數與個股同為不含息口徑")}</div></div>`
    + `<div class="mstat"><div class="ml">${t("grow.beat", "年化贏過指數")}</div>`
    + `<div class="mv">${nBeat} / ${GROW.rows.length}</div>`
    + `<div class="msub">${t("grow.neg", "十年負報酬")} ${nNeg} ${t("grow.cnt", "檔")}`
    + ` · ${t("grow.med", "中位數")} ${growNum(med, 1)}</div></div>`
    + `</div></div>`
    + `<div class="card"><h2>${t("grow.rank", "排名")}`
    + ` <small style="font-weight:400;opacity:.7">${t("grow.asof", "資料截至")} ${GROW.as_of || "—"}</small></h2>`
    + `<div class="segbar">`
    + `<button class="segbtn${on("total")}" data-sort="total">${t("grow.byTotal", "依累計漲幅")}</button>`
    + `<button class="segbtn${on("cagr")}" data-sort="cagr">${t("grow.byCagr", "依年化報酬")}</button>`
    + `</div>`
    + growTable() + `</div>`;
  box.querySelectorAll(".segbtn").forEach(btn => btn.onclick = () => {
    GROW_SORT = btn.dataset.sort; growRender();
  });
}
async function loadGrowth(){
  const st = $("#statusGrow");
  if (!st) return;
  st.textContent = t("grow.loading", "讀取長期成長股資料…");
  try {
    /* ⚠️ 用 readJson：伺服器出錯時回的是 HTML，直接 .json() 只會看到
       「Unexpected token '<'」，查不出真正原因（2026-08-14 的教訓）。 */
    GROW = await readJson(await fetch("/api/growth"));
    st.textContent = "";
    growRender();
  } catch(e){
    st.textContent = t("grow.fail", "讀取失敗") + "：" + e.message;
  }
}

/* ---- 跑贏大盤：市值前 300 大近 5／10／20／60 日報酬 vs 大盤 ---- */
let BEAT_DATA = null, BEAT_PERIOD = '20', BEAT_ALL = false, BEAT_IND = '', BEAT_SORT = 'excess';
function beatL(zh, en){ return LANG === 'en' ? en : zh; }
function beatPct(v, dp){
  if (v == null || isNaN(v)) return '—';
  return (v >= 0 ? '+' : '') + Number(v).toFixed(dp == null ? 1 : dp) + '%';
}
function beatCls(v){ return v == null ? '' : (v > 0 ? 'up' : (v < 0 ? 'down' : '')); }
function beatWins(r, p){ const v = (r.excess || {})[p]; return v != null && v > 0; }
function beatRows(){
  const d = BEAT_DATA, p = BEAT_PERIOD;
  let rows = d.rows.filter(r => beatWins(r, p));
  if (BEAT_ALL) rows = rows.filter(r => d.periods.every(q => beatWins(r, String(q))));
  if (BEAT_IND) rows = rows.filter(r => beatIndustry(r) === BEAT_IND);
  return rows.sort((a, b) => BEAT_SORT === 'rank'
    ? a.rank - b.rank : (b.excess[p] - a.excess[p]) || (a.rank - b.rank));
}
function beatRender(){
  const box = $('#resultBeat'), d = BEAT_DATA;
  if (!box || !d) return;
  const p = BEAT_PERIOD, bench = beatL('那斯達克', 'Nasdaq');
  const tiles = d.periods.map(q => {
    const k = String(q), s = d.summary[k] || {};
    const n = s.benchmark == null ? '—' : `${s.beat} / ${s.total}`;
    const sub = s.benchmark == null ? beatL('指數日期未對齊', 'Index date mismatch')
      : `${bench} ${beatPct(s.benchmark)}`;
    return `<button type="button" class="beattile${k === p ? ' active' : ''}" data-p="${k}">`
      + `<span class="bt-k">${beatL(`近 ${q} 日跑贏`, `${q}-day winners`)}</span>`
      + `<span class="bt-n">${n}</span><span class="bt-s">${sub}</span></button>`;
  }).join('');
  /* 產業選單只列「目前期間跑贏」的產業，選項附檔數。 */
  const indCount = {};
  d.rows.filter(r => beatWins(r, p)
      && (!BEAT_ALL || d.periods.every(q => beatWins(r, String(q)))))
    .forEach(r => { const k = beatIndustry(r); if (k) indCount[k] = (indCount[k] || 0) + 1; });
  if (BEAT_IND && !indCount[BEAT_IND]) BEAT_IND = '';
  const indOpts = Object.entries(indCount).sort((a, b) => b[1] - a[1])
    .map(([k, n]) => `<option value="${screenEsc(k)}"${k === BEAT_IND ? ' selected' : ''}>${screenEsc(beatIndustryLabel(k))}（${n}）</option>`).join('');
  const rows = beatRows();
  const benchP = (d.summary[p] || {}).benchmark;
  const list = rows.map((r, i) => {
    const pills = d.periods.map(q => {
      const k = String(q), v = (r.returns || {})[k];
      return `<span class="beatpill${beatWins(r, k) ? ' win' : ''}${k === p ? ' sel' : ''}">${q}${beatL('日', 'D')} ${beatPct(v)}</span>`;
    }).join('');
    return `<a class="beatrow" href="/stock?code=${encodeURIComponent(r.code)}">`
      + `<div class="beatrk" title="${beatL('市值排名', 'Market-cap rank')}">#${r.rank}</div>`
      + `<div class="beatmid"><div class="beatname">${screenEsc(beatStockLabel(r))}</div>`
      + `<div class="beatind">${screenEsc(beatIndustryLabel(beatIndustry(r)))}</div></div>`
      + `<div class="beatval"><b class="${beatCls(r.excess[p])}">${beatPct(r.excess[p])}</b>`
      + `<small>${beatL('超額', 'Excess')} · ${beatL('個股', 'stock')} ${beatPct(r.returns[p])}</small></div>`
      + `<div class="beatpills">${pills}</div></a>`;
  }).join('');
  box.innerHTML = `<div class="card"><h2>${beatL('跑贏大盤家數', 'How many beat the index')}`
    + ` <small style="font-weight:400;opacity:.7">${beatL('資料截至', 'As of')} ${screenEsc(d.as_of || '—')}</small></h2>`
    + `<div class="beatsum">${tiles}</div>`
    + `<div class="beatopts">`
    + `<label><input type="checkbox" id="beatAll"${BEAT_ALL ? ' checked' : ''}> ${beatL('5／10／20／60 日全部跑贏', 'Beat in all of 5/10/20/60 days')}</label>`
    + `<label>${beatL('產業', 'Industry')} <select id="beatInd"><option value="">${beatL('全部', 'All')}</option>${indOpts}</select></label>`
    + `<label>${beatL('排序', 'Sort')} <select id="beatSort">`
    + `<option value="excess"${BEAT_SORT === 'excess' ? ' selected' : ''}>${beatL('超額報酬', 'Excess return')}</option>`
    + `<option value="rank"${BEAT_SORT === 'rank' ? ' selected' : ''}>${beatL('市值排名', 'Market-cap rank')}</option>`
    + `</select></label></div>`
    + `<p class="beatnote">${beatL(
        `超額報酬＝個股近 ${p} 日報酬 − ${bench}同期 ${beatPct(benchP)}。母體為市值前 ${d.universe} 大，`
        + (d.stale ? `${d.stale} 檔最後收盤不是 ${d.as_of}（停牌或資料未更新）未列入。` : '')
        + '個股已還原拆股、未含息，指數同樣不含息。',
        `Excess = stock's ${p}-day return − ${bench} ${beatPct(benchP)} over the same days. Universe: top ${d.universe} by market cap.`
        + (d.stale ? ` ${d.stale} stocks without a ${d.as_of} close (suspended or not updated) are excluded.` : '')
        + ' Stocks are split-adjusted without dividends; the index excludes dividends too.')}</p></div>`
    + `<div class="card"><h2>${beatL(`近 ${p} 日跑贏${bench}`, `Beating the ${bench} over ${p} days`)}`
    + ` <small style="font-weight:400;opacity:.7">${rows.length} ${beatL('檔', 'stocks')}</small></h2>`
    + (rows.length ? `<div class="beatlist">${list}</div>`
       : `<p style="color:var(--mocha)">${beatL('目前條件下沒有跑贏大盤的個股。', 'No stock beats the index under these filters.')}</p>`)
    + `</div>`;
  box.querySelectorAll('.beattile').forEach(b => b.onclick = () => { BEAT_PERIOD = b.dataset.p; beatRender(); });
  $('#beatAll').onchange = e => { BEAT_ALL = e.target.checked; beatRender(); };
  $('#beatInd').onchange = e => { BEAT_IND = e.target.value; beatRender(); };
  $('#beatSort').onchange = e => { BEAT_SORT = e.target.value; beatRender(); };
}
function beatIndustry(r){ return r.sector || ''; }
function beatIndustryLabel(k){
  if (LANG === 'en' || !BEAT_DATA) return k;
  const hit = BEAT_DATA.rows.find(r => r.sector === k);
  return (hit && hit.sector_zh) || k;
}
function beatStockLabel(r){ return r.code + ' ' + (LANG === 'en' ? r.name : (r.name_zh || r.name)); }
async function loadOutperform(){
  const st = $('#statusBeat');
  if (!st) return;
  st.textContent = beatL('讀取市值前 300 大報酬…', 'Loading top-300 returns…');
  try {
    BEAT_DATA = await readJson(await fetch('/api/outperform'));
    st.textContent = '';
    beatRender();
  } catch(e){
    st.textContent = beatL('讀取失敗', 'Failed to load') + '：' + e.message;
  }
}

/* ---- Mobile bottom tab: top-300 stock search ---- */
let stockLookupRows=[],stockLookupLoaded=false;
function stockLookupName(s){return LANG==='en'?(s.name||s.code):(s.name_zh||s.name||s.code)}
function stockLookupRender(){
  const input=$('#stockLookupInput'),box=$('#stockLookupResults'),status=$('#stockLookupStatus');if(!input||!box||!status)return;
  const raw=(input.value||'').trim(),kw=raw.toUpperCase();input.placeholder=LANG==='en'?'e.g. AAPL or Apple':'例如 AAPL 或 Apple';
  if(!stockLookupLoaded){status.textContent=LANG==='en'?'Loading the current top 300 stocks…':'正在載入目前市值前 300 大個股…';box.innerHTML='';return}
  if(!raw){status.textContent=LANG==='en'?'Type a ticker or company name. Results will appear below.':'輸入股票代號或公司名稱，查詢結果會列在下方。';box.innerHTML='';return}
  const hit=stockLookupRows.filter(s=>String(s.code||'').toUpperCase().startsWith(kw)||String(s.name||'').toUpperCase().includes(kw)||String(s.name_zh||'').includes(raw)).slice(0,50);
  status.textContent=hit.length?(LANG==='en'?(hit.length+' matches in the top 300'):('找到 '+hit.length+' 檔符合結果（市值前 300 大）')):(LANG==='en'?'No matching stock in the current top 300.':'目前市值前 300 大中找不到符合的股票。');
  box.innerHTML=hit.map(s=>'<a class="stock-lookup-result" href="/stock?code='+encodeURIComponent(s.code)+'"><span class="stock-lookup-rank">#'+s._rank+'</span><span class="stock-lookup-company"><b><span class="stock-lookup-code">'+screenEsc(s.code)+'</span>'+screenEsc(stockLookupName(s))+'</b><small>'+(LANG==='en'?'Open stock page':'進入個股頁面')+'</small></span><span class="stock-lookup-arrow">›</span></a>').join('');
}
async function initStockLookup(){
  const input=$('#stockLookupInput');if(!input)return;if(!input.dataset.bound){input.dataset.bound='1';input.addEventListener('input',stockLookupRender);input.addEventListener('search',stockLookupRender)}if(stockLookupLoaded){stockLookupRender();return}
  try{const r=await fetch('/api/stocklist',{headers:{'X-App-Token':APP_TOKEN}});if(!r.ok)throw new Error('stock list '+r.status);stockLookupRows=(await r.json()).map((s,i)=>Object.assign({_rank:i+1},s));stockLookupLoaded=true;stockLookupRender()}catch(e){const status=$('#stockLookupStatus');if(status)status.textContent=LANG==='en'?'Could not load the stock list. Please refresh and try again.':'股票清單載入失敗，請重新整理後再試。'}
}

async function initPrivateCoverageEntry(){
  // EPS 覆蓋已改為公開，入口固定顯示。
  const entry=$('#privateCoverageEntry');if(entry)entry.style.display='block';
}
async function ensureStockLookupRows(){
  if(stockLookupLoaded)return stockLookupRows;
  const r=await fetch('/api/stocklist',{headers:{'X-App-Token':APP_TOKEN}});
  if(!r.ok)throw new Error('stock list '+r.status);
  stockLookupRows=(await r.json()).map((s,i)=>Object.assign({_rank:i+1},s));
  stockLookupLoaded=true;
  return stockLookupRows;
}
function desktopStockSearchRender(){
  const input=$('#desktopStockSearchInput'),box=$('#desktopStockSearchResults');if(!input||!box)return;
  input.placeholder=LANG==='en'?'Search AAPL, Apple…':'搜尋 AAPL、Apple…';
  input.setAttribute('aria-label',LANG==='en'?'Search ticker or company name':'搜尋股票代號或公司名稱');
  const raw=(input.value||'').trim(),kw=raw.toUpperCase();
  if(!raw){box.classList.remove('show');box.innerHTML='';return}
  if(!stockLookupLoaded){box.innerHTML='<div class="desktop-stock-empty">'+(LANG==='en'?'Loading stocks…':'正在載入股票清單…')+'</div>';box.classList.add('show');return}
  const hit=stockLookupRows.filter(s=>String(s.code||'').toUpperCase().startsWith(kw)||String(s.name||'').toUpperCase().includes(kw)||String(s.name_zh||'').includes(raw)).slice(0,8);
  if(!hit.length){box.innerHTML='<div class="desktop-stock-empty">'+(LANG==='en'?'No match in the current top 300.':'目前市值前 300 大中找不到符合股票。')+'</div>';box.classList.add('show');return}
  box.innerHTML=hit.map(s=>'<a class="desktop-stock-hit" href="/stock?code='+encodeURIComponent(s.code)+'"><span class="desktop-stock-hit-rank">#'+s._rank+'</span><span class="desktop-stock-hit-main"><b><span class="desktop-stock-hit-code">'+screenEsc(s.code)+'</span>'+screenEsc(stockLookupName(s))+'</b><small>'+screenEsc(s.name||'')+'</small></span><span class="desktop-stock-hit-arrow">›</span></a>').join('');
  box.classList.add('show');
}
async function initDesktopStockSearch(){
  const root=$('#desktopStockSearch'),input=$('#desktopStockSearchInput'),box=$('#desktopStockSearchResults');if(!root||!input||!box)return;
  if(input.dataset.bound)return;input.dataset.bound='1';
  input.addEventListener('focus',async()=>{try{await ensureStockLookupRows();desktopStockSearchRender()}catch(e){box.innerHTML='<div class="desktop-stock-empty">'+(LANG==='en'?'Could not load stocks.':'股票清單載入失敗。')+'</div>';box.classList.add('show')}});
  input.addEventListener('input',async()=>{if(!stockLookupLoaded){try{await ensureStockLookupRows()}catch(e){}}desktopStockSearchRender()});
  input.addEventListener('keydown',e=>{if(e.key==='Escape'){box.classList.remove('show');input.blur()}else if(e.key==='Enter'){const first=box.querySelector('a.desktop-stock-hit');if(first){e.preventDefault();location.href=first.href}}});
  document.addEventListener('click',e=>{if(!root.contains(e.target))box.classList.remove('show')});
  desktopStockSearchRender();
}
/* ---- 依網址開對應分頁 ---- */
if (START_PAGE && $("#" + START_PAGE)){
  document.querySelectorAll(".page").forEach(p => p.classList.remove("show"));
  $("#" + START_PAGE).classList.add("show");
  document.querySelectorAll(".navitem").forEach(i =>
    i.classList.toggle("active", i.dataset.page === START_PAGE));
  const activeNav = document.querySelector(`.navitem[data-page="${START_PAGE}"]`);
  if (activeNav && activeNav.closest(".nav-more")) {
    const more=activeNav.closest(".nav-more"); more.classList.add("open");
    more.querySelector(".nav-more-toggle")?.setAttribute("aria-expanded","true");
  }
}
const activeTab = START_PAGE === "home" ? "market"
                : (START_PAGE === "p1" || START_PAGE === "pind"
                   || START_PAGE === "pstructure" || START_PAGE === "p3"
                   || START_PAGE === "p5" || START_PAGE === "p9"
                   || START_PAGE === "pbeat" || START_PAGE === "pcanslim") ? "screen"
                : START_PAGE === "psearch" ? "search" : "more";
document.querySelectorAll(".app-tab").forEach(el =>
  el.classList.toggle("active", el.dataset.tab === activeTab));
if (START_PAGE === "p7") buildTwTable();
if (START_PAGE === "pmac") loadMacro();
if (START_PAGE === "pgrow") loadGrowth();
if (START_PAGE === "pbeat") loadOutperform();
if (START_PAGE === "pind") loadIndustries();
if (START_PAGE === "pcanslim" && typeof runCanslim === "function") runCanslim(false);
if (START_PAGE === "pstructure") loadBreakoutStructureScreen();
if (START_PAGE === "psearch"){initStockLookup();initPrivateCoverageEntry()}
initDesktopStockSearch();
if(START_PAGE==='p9' && new URLSearchParams(location.search).get('rs')==='home'){
  const threshold80=document.querySelector('input[name="proRsThreshold"][value="80"]');
  if(threshold80)threshold80.checked=true;
  $('#proRsBtn')?.click();
}
loadHomeIndustryBrief();
applyCafeTheme(document.documentElement.dataset.themeMode||'auto');
const themePicker=$("#themePicker");if(themePicker){themePicker.onclick=e=>e.stopPropagation();document.querySelectorAll('[data-theme-choice]').forEach(el=>el.onclick=()=>{applyCafeTheme(el.dataset.themeChoice);closeThemePicker()});document.addEventListener('click',closeThemePicker);document.addEventListener('keydown',e=>{if(e.key==='Escape')closeThemePicker()})}
applyLang();
</script>
</body>
</html>
"""
# 共用走勢圖程式碼只維護一份（見 US_PRICE_CHART_JS）。
PAGE = (PAGE.replace("/* __US_PRICE_CHART_CSS__ */", US_PRICE_CHART_CSS, 1)
            .replace("/* __US_PRICE_CHART_JS__ */", US_PRICE_CHART_JS, 1))


PAGE = PAGE.replace("</style>", _leverage_module().CSS + "</style>", 1)


# ---------------------------------------------------------------- Flask

app = Flask(__name__)


def _visitor_stats_mod():
    import sys
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    if root not in sys.path:
        sys.path.insert(0, root)
    import visitor_stats
    return visitor_stats


_visitor_stats_mod().attach(app, market="us")
# ---- App token ----
# ⚠️ **不能用「每次啟動產生一組隨機值」**。Render 掛了磁碟就沒有零停機部署，
#    每次部署／重啟都是新 process；使用者開著的分頁裡是舊 token，
#    按下篩選就一律 403 —— 而且看起來像「網站壞了」，很難聯想到 token。
#    改用台股版那套：HMAC 簽發、帶到期時間，重啟後舊 token 依然有效。
#
# 密鑰存在快取目錄（有掛持久化磁碟就跨部署保留）。
# 沒有磁碟時會重新產生 —— 那種情況下 token 也只是防外站盜用，重簽即可。
def _app_secret():
    p = os.path.join(CACHE_DIR, ".app_secret")
    try:
        with open(p, "r") as f:
            v = f.read().strip()
            if v:
                return v
    except Exception:
        pass
    v = uuid.uuid4().hex
    try:
        with open(p, "w") as f:
            f.write(v)
    except Exception:
        pass
    return v


APP_SECRET = os.environ.get("APP_SECRET") or _app_secret()
TOKEN_TTL = 24 * 3600


def make_app_token():
    """簽發 24 小時有效的 token，隨頁面一起下發。"""
    exp = str(int(time.time()) + TOKEN_TTL)
    sig = hmac.new(APP_SECRET.encode(), exp.encode(), hashlib.sha256).hexdigest()[:32]
    return "%s.%s" % (exp, sig)


def _valid_app_token(tok):
    try:
        exp, sig = (tok or "").split(".", 1)
        if int(exp) < time.time():
            return False
        good = hmac.new(APP_SECRET.encode(), exp.encode(),
                        hashlib.sha256).hexdigest()[:32]
        return hmac.compare_digest(sig, good)
    except Exception:
        return False

# 網址 → 分頁 id（與台股版同一套：功能頁各有自己的網址）
# 姊妹站（台股咖啡館）。已經上線，所以直接給預設值；
# 要改網址時設環境變數 TW_URL 即可，不必動程式。
TW_URL = os.environ.get("TW_URL", "/tw/").strip()

# 網址 → 分頁 id ＋ 每頁專屬的 SEO 中繼資料（與台股版同一套結構）。
#
# ⚠️ `index: False` 的頁面**不會**進 sitemap，而且會送 noindex。
#    試作頁（/pro、/pro/rs）與準備頁（/risk、/alerts）內容太薄，
#    被收錄只會拉低整站的品質評價 —— 但網址仍然存在、可以直接連、可以分享。
#    功能做完之後把 index 改成 True 即可，不必改別的地方。
PAGE_ROUTES = {
    "menu": {
        "page": "pmenu", "index": False,
        "zh": ("本日菜單｜美股咖啡館全部功能", "美股咖啡館所有選股、分析、教學與設定功能的入口。"),
        "en": ("Menu｜All US Stock Coffee Tools", "Every screener, analysis page, lesson and setting in US Stock Coffee."),
    },
    "industries": {
        "page": "pind", "index": True,
        "zh": ("美股產業強弱分析｜20／60日動能、50MA寬度與領先股",
               "以市值前 300 大美股的 Sector 報酬中位數、上漲家數、站上 50 日線與創新高比例，"
               "觀察產業輪動、漲勢擴散與 RS60 領先股。"),
        "en": ("US Sector Strength｜20/60-Day Momentum, 50MA Breadth and Leaders",
               "Compare sectors within the top 300 US stocks using median returns, participation, "
               "50-day moving-average breadth, 60-day highs and RS60 leaders."),
    },
    "screener": {
        "page": "p1", "index": True,
        "zh": ("強勢股篩選｜美股均線篩選與均線排列",
               "從市值前 150／300 大美股中，篩出站上或跌破 10／20／50／150 日均線、"
               "並符合指定均線排列的股票，附季報營收與 EPS 年增率、創新高分級。免註冊。"),
        "en": ("Strong Stock Screener｜US Moving-Average Screener",
               "Screen the top 150/300 US stocks for those above or below the 10/20/50/150-day "
               "moving averages with a given MA alignment, plus quarterly revenue/EPS growth "
               "and new-high tiers. No sign-up."),
    },
    "pullback": {
        "page": "p3", "index": True,
        "zh": ("拉回找買點｜美股收盤回到均線 ±3%",
               "找出收盤價回到 10／20／50／150 日均線 ±3% 範圍內的美股，依乖離絕對值排序，"
               "用來等強勢股的回檔進場點。免註冊。"),
        "en": ("Pullback Buy Points｜US Stocks Back Within ±3% of an MA",
               "Find US stocks whose close has returned to within ±3% of the 10/20/50/150-day "
               "moving average, sorted by absolute deviation — for timing entries on pullbacks."),
    },
    "breakout-structure": {
        "page": "pstructure", "index": True,
        "zh": ("飆股結構回測｜美股 U 型底與杯柄候選篩選",
               "從市值前 300 大美股回測最近 6 個月、1 年、2 年或 5 年的長期整理，"
               "篩選結構符合或接近完成的 U 型底與杯柄候選。"),
        "en": ("Breakout Structure Backtest｜US U-Base and Cup-with-Handle Candidates",
               "Screen the 300 largest US stocks for matched or nearly complete U-shaped bases "
               "and cup-with-handle candidates over six months, one year, two years or five years."),
    },
    "consolidation": {
        "page": "p11", "index": True,
        "zh": ("正2 逐月績效｜QLD 對納斯達克的實際倍數",
               "ProShares Ultra QQQ（QLD）最近兩年的逐月報酬與納斯達克綜合指數對照，"
               "並算出每個月的實際倍數。槓桿每日再平衡，累積倍數不會等於 2。"),
        "en": ("2x ETF Monthly Performance｜QLD vs Nasdaq Realised Multiple",
               "Monthly returns for ProShares Ultra QQQ (QLD) against the Nasdaq Composite "
               "over two years, with the realised multiple. Daily rebalancing means "
               "cumulative leverage is never exactly 2x."),
    },
    "outperform": {
        "page": "pbeat", "index": True,
        "zh": ("跑贏大盤美股｜市值前 300 大近 5、10、20、60 日報酬",
               "比較市值前 300 大美股近 5、10、20、60 個交易日報酬與納斯達克綜合指數，"
               "列出跑贏大盤的個股與超額報酬，可同時要求多個期間都跑贏。"),
        "en": ("US Stocks Beating the Nasdaq｜5, 10, 20 and 60-Day Returns of the Top 300",
               "Compare 5-, 10-, 20- and 60-trading-day returns of the 300 largest US stocks with "
               "the Nasdaq Composite and list the names beating the market, with excess returns."),
    },
    "growth": {
        "page": "pgrow", "index": True,
        "zh": ("長期成長股列表｜美股市值前 300 大的十年報酬",
               "市值前 300 大美股近十年的累計漲幅與年化報酬率，可依兩者排序。"
               "⚠️ 未還原配息，且股票池是今天的前 300 大，含存活者偏誤。"),
        "en": ("Long-Term Growth List｜10-Year Returns of the Top 300 US Stocks",
               "Ten-year cumulative and annualised returns for the 300 largest US "
               "stocks, sortable by either. Note: not dividend-adjusted, and the "
               "universe is today's top 300 (survivorship bias)."),
    },
    "twr": {
        "page": "p7", "index": True,
        "zh": ("我的績效｜時間加權報酬率（TWR）計算機",
               "逐月輸入淨存入與月底資產，算出不受存提款干擾的累積與年化報酬率。"
               "資料只存在你的瀏覽器，免註冊。"),
        "en": ("My Performance｜Time-Weighted Return (TWR) Calculator",
               "Enter monthly net deposits and month-end balances to get cumulative and annualised "
               "returns unaffected by deposits and withdrawals. Stored only in your browser."),
    },
    "macro": {
        "page": "pmac", "index": True,
        "zh": ("美國利率與購買力｜2 年期、10 年期公債與累積 CPI",
               "查看美國 2 年期、10 年期公債殖利率，以及本年度、近五年與近十年累積 CPI 漲幅，"
               "比較投資報酬門檻、超額報酬與美元實質購買力。"),
        "en": ("US Rates & Purchasing Power｜2Y, 10Y Treasuries and Cumulative CPI",
               "View US 2-year and 10-year Treasury yields plus year-to-date and 10-year "
               "cumulative CPI changes to compare return hurdles and real purchasing power."),
    },
    "articles": {
        "page": "pm", "index": True,
        "zh": ("文章區｜美股大盤判讀與動量交易教學",
               "美股大盤怎麼看、均線與市場寬度怎麼用、美股與台股有什麼不同 —— "
               "美股咖啡館的教學文章索引。"),
        "en": ("Articles｜Reading the US Market and Momentum Trading",
               "How to read the US market, how to use moving averages and market breadth, and how "
               "US and Taiwan markets differ — the US Stock Coffee article index."),
    },
    # ⚠️ `risk` 在 2026-08-07 功能完成後改成 index=True。
    #    alerts 測試中；pro 兩頁仍是功能試作，全部 noindex。
    "search": {
        "page": "psearch", "index": False,
        "zh": ("股票查詢｜市值前 300 大美股", "輸入股票代號或公司名稱，查詢目前市值前 300 大美股並直接進入個股頁面。"),
        "en": ("Stock Search｜Top 300 US Stocks", "Search the current top 300 US stocks by ticker or company name and open the stock page directly."),
    },
    "risk": {
        "page": "p8", "index": True,
        "zh": ("風控管理｜自選股 ATR、波動率、均線趨勢與 Beta",
               "選最多 5 檔持股，一次看清 ATR、波動率、Beta、20／60／120 日 RS 與飆股結構，"
               "並用進場價算出初始停損與移動停損。資料只存在你的瀏覽器，免註冊。"),
        "en": ("Risk Dashboard｜ATR, Volatility, MA Trend and Beta",
               "Pick up to 5 holdings and see ATR, volatility, Nasdaq beta, 20/60/120-day RS "
               "and the pre-breakout structure, plus initial and trailing "
               "stops from your entry price. Stored only in your browser, no sign-up."),
    },
    "deduction": {
        "page": "p10", "index": True,
        "zh": ("均線扣抵法｜盤整推估與近十年 Nasdaq 回測",
               "用扣抵值推算納斯達克綜合指數或個股的 50、100、150 日線，"
               "估計盤整時還要幾個交易日才會追上指定價位，並查看近十年多頭首次回到 150MA ±4% 後，第 3 至第 12 個月跌破 150MA 的累積機率與跌破後最大跌幅。"),
        "en": ("Moving-Average Deduction｜Flat Estimate and 10-Year Nasdaq Backtest",
               "Project the 50-, 100- and 150-day moving averages for the Nasdaq Composite or any "
               "top-300 US stock under a flat-price assumption, plus month-3 through month-9 cumulative "
               "150MA-breakdown probabilities from ten years of first-pullback events in the Nasdaq Composite."),
    },
    "canslim": {
        "page": "pcanslim", "index": True,
        "zh": ("CAN SLIM 成長股篩選｜歐尼爾條件美股版",
               "用威廉・歐尼爾的 CAN SLIM 逐條檢查市值前 300 大美股：季度與近四季 EPS 成長、營收、"
               "接近 52 週新高、成交量、RS 與納斯達克均線濾網，並附出場訊號檢查。"),
        "en": ("CAN SLIM Growth-Stock Screen｜O'Neil's Rules for US Stocks",
               "Check the top 300 US stocks against William O'Neil's CAN SLIM rules: quarterly and "
               "trailing EPS growth, revenue, proximity to 52-week highs, volume, RS and a Nasdaq "
               "trend filter, plus an exit-signal check."),
    },
    "pro/rs": {
        "page": "p9", "index": False,
        "zh": ("RS 相對強弱排名｜美股市場百分位",
               "比較市值前 300 大美股 20／60／120／250 日的價格表現，篩出 RS 領先股。功能試作中。"),
        "en": ("RS Relative-Strength Ranking｜US Market Percentile",
               "Rank the top 300 US stocks by 20-, 60-, 120- or 250-day price strength. Prototype."),
    },
}

# 首頁沒有 slug，另外放一份。
HOME_SEO = {
    "zh": ("美股咖啡館 US Stock Coffee｜美股選股工具・均線篩選",
           "免費美股選股工具。用 10/20/50/150 日均線與均線排列篩選市值前 300 大美股，"
           "找出強勢股與拉回買點，附大盤生命週期、市場寬度與 TWR 報酬率計算機。免註冊、開啟即用。"),
    "en": ("US Stock Coffee｜US Stock Screener · Moving-Average Filter",
           "Free US stock screener. Filter the top 300 US stocks by 10/20/50/150-day moving "
           "averages and MA alignment to find leaders and pullback entries, with a market "
           "lifecycle view, market breadth and a TWR calculator. No sign-up."),
}

# 分頁 id → 網址路徑（反查用）
PAGE_PATHS = {v["page"]: k for k, v in PAGE_ROUTES.items()}

# ---------------------------------------------------------------- 文章

ARTICLES_DIR = os.path.join(BASE_DIR, "articles")
SITE_URL = "https://us.stock-coffee.com"


def _public_base_path():
    """Merged-gateway prefix for this market (`/us`). Empty when SITE_URL is the old apex."""
    path = (urlparse(SITE_URL).path or "").rstrip("/")
    return path if path in ("/tw", "/us") else ""


def _market_href(path="/"):
    """Root-relative link that stays on this café, not the brand landing at `/`."""
    if not path.startswith("/"):
        path = "/" + path
    query = ""
    if "?" in path:
        path, query = path.split("?", 1)
        query = "?" + query
    prefix = _public_base_path()
    if path == "/":
        return (prefix + "/" if prefix else "/") + query
    return prefix + path + query


def _market_home_href(lang="zh"):
    href = _market_href("/")
    if lang == "en":
        href += ("&" if "?" in href else "?") + "lang=en"
    return href


def _market_share_url():
    return SITE_URL.rstrip("/") + "/"


def _market_share_host_path():
    raw = SITE_URL.strip()
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    host_path = parsed.netloc + (parsed.path.rstrip("/") if parsed.path else "")
    return host_path or "us.stock-coffee.com"


def _apply_market_home_placeholders(html):
    return _prefix_rooted_market_urls(
        html.replace("__HOME_HREF__", _market_href("/")))


def _prefix_rooted_market_urls(text):
    """Keep US feature URLs under `/us` even if gzip hides PrefixMiddleware.

    Unprefixed `/screener` at the origin 301s to `/tw/screener`. The café
    switcher (`/tw/`) must stay. `/twr` is the TWR tool, not Taiwan.
    """
    prefix = _public_base_path()
    if not prefix or not text:
        return text
    skip = r"(?:tw|us)"

    def rooted(m):
        return "%s%s/" % (m.group("pre"), prefix)

    text = re.sub(
        r"(?P<pre>\b(?:href|src|action)=(?P<q>['\"]))/(?!/|%s(?:/|(?P=q)))" % skip,
        rooted, text, flags=re.I)
    text = re.sub(
        r"(?P<pre>\bfetch\(\s*(?P<q>['\"]))/(?!/|%s(?:/|(?P=q)))" % skip,
        rooted, text, flags=re.I)
    text = re.sub(
        r"(?P<pre>\bopenWindow\(\s*(?P<q>['\"]))/(?!/|%s(?:/|(?P=q)))" % skip,
        rooted, text, flags=re.I)
    text = re.sub(
        r"(['\"])(?!%s/|%s/)(/api/)" % (re.escape(prefix), skip),
        r"\1%s\2" % prefix, text)
    text = text.replace("register('/sw.js'", "register('%s/sw.js'" % prefix)
    text = text.replace('register("/sw.js"', 'register("%s/sw.js"' % prefix)
    return text


def _heading_id(text, used):
    slug = re.sub(r"<[^>]+>", "", text)
    slug = re.sub(r"[^\w]+", "-", slug, flags=re.UNICODE).strip("-") or "section"
    if slug[0].isdigit():
        slug = "s-" + slug
    base, n = slug, 2
    while slug in used:
        slug = "%s-%s" % (base, n)
        n += 1
    used.add(slug)
    return slug


def _md_to_html(md):
    """本站文章需要的輕量 Markdown：標題、粗體、清單、段落與連結。"""
    import html as _h
    out, list_kind, used_ids = [], None, set()

    def close_list():
        nonlocal list_kind
        if list_kind:
            out.append("</%s>" % list_kind)
            list_kind = None

    def _link(m):
        text, url = m.group(1), m.group(2)
        if url.startswith("/"):
            return '<a href="%s">%s</a>' % (url, text)      # 站內：同一個分頁
        return '<a href="%s" target="_blank" rel="noopener">%s</a>' % (url, text)

    def inline(s):
        s = _h.escape(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        # ⚠️⚠️ **站內與外部連結必須用同一條規則一次處理，而且標題不能含中括號。**
        #    2026-08-07 修：原本拆成兩條 re.sub，外部連結那條先跑。
        #    同一行裡「先站內、後外部」時（例：`[A](/)是[B](https://…)`），
        #    `\[(.+?)\]` 會回溯吃掉中間整段，把 `A](/)是[B` 當成連結文字 ——
        #    畫面上就會看到多出來的 `](/)是[` 符號。
        #    `[^\[\]]+` 讓標題不能跨過任何一組中括號，回溯就發生不了。
        s = re.sub(r"\[([^\[\]]+)\]\((https?://[^\s)]+|/[^\s)]*)\)", _link, s)
        return s

    for raw in md.splitlines():
        s = raw.rstrip()
        if s.startswith("### "):
            close_list(); out.append('<h3 id="%s">%s</h3>' % (_heading_id(s[4:], used_ids), inline(s[4:])))
        elif s.startswith("## "):
            close_list(); out.append('<h2 id="%s">%s</h2>' % (_heading_id(s[3:], used_ids), inline(s[3:])))
        elif s.startswith("- "):
            if list_kind != "ul":
                close_list(); out.append("<ul>"); list_kind = "ul"
            out.append("<li>%s</li>" % inline(s[2:]))
        elif re.match(r"^\d+\.\s+", s):
            if list_kind != "ol":
                close_list(); out.append("<ol>"); list_kind = "ol"
            out.append("<li>%s</li>" % inline(re.sub(r"^\d+\.\s+", "", s)))
        elif not s.strip():
            close_list()
        else:
            close_list(); out.append("<p>%s</p>" % inline(s))
    close_list()
    return "\n".join(out)


def _load_articles(lang="zh"):
    """讀文章並解析 front-matter。

    lang="zh" → `articles/*.md`；lang="en" → `articles/en/*.md`（**同檔名對應同一篇**）。

    ⚠️⚠️ **英文版缺檔時整批退回中文**，不會空白也不會半中半英。
    因為文章是靠「檔名」配對的，只補一半會讓兩種語言的清單長度不同 ——
    而 sitemap 的 hreflang 要求兩邊互指，數量對不上 Search Console 會整組忽略。
    📌 所以要嘛整批補齊，要嘛整批沒有，**不要只補幾篇**。
    """
    base = ARTICLES_DIR if lang == "zh" else os.path.join(ARTICLES_DIR, "en")
    if lang == "en" and not os.path.isdir(base):
        return _load_articles("zh")
    items = []
    if not os.path.isdir(base):
        return items
    for fn in sorted(os.listdir(base)):
        if not fn.endswith(".md"):
            continue
        try:
            with open(os.path.join(base, fn), "r", encoding="utf-8") as f:
                raw = f.read()
        except Exception:
            continue
        meta, body = {}, raw
        if raw.startswith("---"):
            parts = raw.split("---", 2)
            if len(parts) == 3:
                for line in parts[1].strip().splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        meta[k.strip()] = v.strip()
                body = parts[2].strip()
        aid = fn[:-3]
        items.append({"id": aid, "slug": meta.get("slug") or aid,
                      "title": meta.get("title") or aid,
                      "tag": meta.get("tag") or "文章",
                      "date": meta.get("date") or "",
                      "summary": meta.get("summary") or "",
                      "html": _md_to_html(body)})
    return items


def _art_links_html(lang="zh"):
    """⚠️ 這段會被塞進 `<ul class="alinks">` 裡，**只能產生 `<li>`**。

    語言切換的 class 必須掛在 `<li>` 自己身上，不可以在外面包一層 `<span>` ——
    `<ul>` 的合法子元素只有 `<li>`，包 span 會被瀏覽器搬出清單，版面直接垮掉，
    而且 Python 與 JS 的語法檢查都抓不到（見 5.5 的同類教訓）。
    """
    import html as _h
    pre = "/en" if lang == "en" else ""
    cls = 'q-en" style="display:none' if lang == "en" else "q-zh"
    rows = []
    for a in _load_articles(lang):
        rows.append(
            '<li class="%s"><a href="%s/article/%s"><span class="atag">%s</span>'
            '<div class="atitle">%s</div><p class="asum">%s</p>'
            '<span class="adate">%s</span></a></li>' %
            (cls, pre, quote(a["slug"]), _h.escape(a["tag"]), _h.escape(a["title"]),
             _h.escape(a["summary"]), _h.escape(a["date"])))
    return "".join(rows)


def _find_article(aid, lang="zh"):
    items = _load_articles(lang)
    for a in items:
        if aid in (a["id"], a["slug"]):
            return a, [x for x in items if x["id"] != a["id"]][:5]
    return None, items[:5]


ARTICLE_PAGE = r"""<!doctype html><html lang="__HTMLLANG__"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>__TITLE__｜美股咖啡館 US Stock Coffee</title>
<meta name="description" content="__DESC__"><link rel="canonical" href="__URL__">
<meta name="google-adsense-account" content="ca-pub-4558422800482658">
__ALTS__
<meta name="robots" content="index,follow,max-image-preview:large">
<meta property="og:type" content="article"><meta property="og:site_name" content="美股咖啡館 US Stock Coffee">
<meta property="og:title" content="__TITLE__"><meta property="og:description" content="__DESC__">
<meta property="og:url" content="__URL__"><meta property="og:image" content="__SITE__/icon.png">
<script type="application/ld+json">__JSONLD__</script>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+TC:wght@400;500;700&family=Noto+Serif+TC:wght@600;700;900&display=swap" rel="stylesheet" media="(min-width:761px)">
<style>
:root{--milk:#f1ead9;--foam:#fbf6ec;--grounds:#e4d7c1;--espresso:#33241a;--mocha:#6b5540;--caramel:#c68a3e;--caramel2:#a56c24}
*{box-sizing:border-box}html{min-height:100%;background:var(--milk);overscroll-behavior-y:none}body{margin:0;min-height:100vh;min-height:100dvh;background:var(--milk);color:var(--espresso);font-family:-apple-system,BlinkMacSystemFont,"PingFang TC","Noto Sans TC",sans-serif;line-height:1.95;overflow-x:clip;overscroll-behavior-y:none}
.top{background:var(--espresso);color:var(--foam);padding:calc(12px + env(safe-area-inset-top)) 18px 12px;display:flex;align-items:center;justify-content:space-between;gap:12px}.top a{color:var(--foam);text-decoration:none;font-weight:700}.top .go{border:1.5px solid var(--caramel);color:#F0C88A;border-radius:var(--radius-full);padding:5px 14px;font-size:13px;white-space:nowrap}
main{max-width:760px;margin:0 auto;padding:22px 18px calc(60px + env(safe-area-inset-bottom))}.crumb{font-size:12.5px;color:var(--mocha);margin-bottom:14px}.crumb a{color:var(--caramel2);text-decoration:none}.tag{display:inline-block;font-size:12px;font-weight:700;color:#fff;background:var(--caramel);border-radius:var(--radius-full);padding:3px 12px}
h1{font-size:27px;font-weight:900;letter-spacing:.02em;margin:14px 0 8px;line-height:1.45}.meta{font-size:12.5px;color:var(--mocha);margin-bottom:6px}.summary{font-size:15.5px;color:var(--mocha);background:var(--foam);border:1.5px solid var(--grounds);border-left:4px solid var(--caramel);border-radius:0 var(--radius-container) var(--radius-container) 0;padding:12px 16px;margin:16px 0 26px}
article{font-size:16.5px}article h2{font-size:19px;font-weight:800;margin:34px 0 10px;border-left:4px solid var(--caramel);padding-left:10px}article h3{font-size:16.5px;font-weight:800;margin:24px 0 8px;color:var(--caramel2)}article p{margin:12px 0}article ul{padding-left:22px}article li{margin:7px 0}article a{color:var(--caramel2)}article b,article strong{color:var(--espresso)}
.cta{display:block;text-align:center;margin-top:34px;background:var(--caramel);color:#fff;font-weight:800;text-decoration:none;border-radius:var(--radius-full);padding:14px}.more{margin-top:44px;border-top:1.5px solid var(--grounds);padding-top:22px}.more h2,.more b{font-size:16px;margin:0 0 12px}.more ul{list-style:none;padding:0;margin:0}.more li{margin:0 0 9px}.more a{color:var(--caramel2);text-decoration:none;font-weight:600}
footer{margin-top:30px;font-size:12px;color:var(--mocha);text-align:center;line-height:1.9}footer a{color:var(--caramel2)}
.art-main{min-width:0}.art-aside{display:none}
.art-toc,.art-tools{background:var(--foam);border:1.5px solid var(--grounds);border-radius:var(--radius-container);padding:14px 16px;margin:0 0 12px}
.art-toc h2,.art-tools h2{font-size:13px;font-weight:800;margin:0 0 10px;letter-spacing:.08em;color:var(--mocha);border:0;padding:0}
.art-toc ol{list-style:none;padding:0;margin:0}.art-toc li{margin:0 0 8px}.art-toc a{color:var(--espresso);text-decoration:none;font-size:13.5px;line-height:1.5}
.art-tools a{display:block;color:var(--caramel2);text-decoration:none;font-size:13.5px;font-weight:700;padding:6px 0}
@media(min-width:1024px){
  body.art-detail main{max-width:1100px;display:grid;grid-template-columns:minmax(0,760px) minmax(220px,280px);grid-template-areas:"main aside" "more aside" "foot foot";column-gap:28px;align-items:start}
  body.art-detail .art-main{grid-area:main;max-width:760px}
  body.art-detail .art-aside{display:block;grid-area:aside;position:sticky;top:18px;align-self:start}
  body.art-detail .more{grid-area:more}
  body.art-detail footer{grid-area:foot}
}
/* 桌機文章頁沿用主站桌機的咖啡館品牌列、島嶼色票與卡片（台股文章頁同一份）；手機維持深色頂欄。 */
@media(min-width:761px){
  :root{--milk:#EFE7D8;--foam:#FFFAF2;--grounds:rgba(47,62,48,.12);--espresso:#1F2A22;--mocha:#4A574D;--caramel:#7A4A2B;--caramel2:#3D5A45;--shadow:0 18px 40px rgba(60,42,20,.08)}
  body{background:radial-gradient(1200px 600px at 10% -10%,#F6EFE2 0%,transparent 55%),radial-gradient(900px 500px at 100% 0%,#E8DCC6 0%,transparent 50%),var(--milk);font-family:"Noto Sans TC",-apple-system,BlinkMacSystemFont,"PingFang TC",sans-serif}
  .top{height:64px;padding:0 14px;background:var(--milk);color:var(--espresso)}
  .top a{color:var(--espresso)}
  .top>a:first-child{font:800 20px/1.1 "Noto Serif TC",serif}
  .top .go{display:inline-flex;align-items:center;height:46px;padding:0 17px;border:1.5px solid var(--grounds);border-radius:var(--radius-full);background:var(--foam);color:var(--caramel2);font:800 14px "Noto Serif TC",serif;box-shadow:0 6px 16px -6px rgba(51,36,26,.35)}
  .top .go:hover{background:var(--caramel);border-color:var(--caramel);color:#fff}
  h1,article h2,.more b{font-family:"Noto Serif TC",serif}
  article h3{color:var(--caramel)}
  .summary{border:0;border-left:4px solid var(--caramel);box-shadow:var(--shadow)}
  .art-toc,.art-tools{border:0;border-radius:var(--radius-page);box-shadow:var(--shadow);background:var(--foam)}
  .cta{border-radius:var(--radius-container);background:linear-gradient(135deg,var(--caramel),var(--caramel2));box-shadow:0 12px 26px -12px rgba(122,74,43,.6);font-family:"Noto Serif TC",serif;letter-spacing:.08em}
}
@media(min-width:1024px){
  /* 品牌列與主站 #brandBar 同為 120% 桌機比例；正文維持原本閱讀字級。 */
  .top{zoom:1.2}
}
</style></head><body class="art-detail"><div class="top"><a href="__HOME__">☕ __BRAND__</a><a class="go" href="__HOME__">__CTA_TOP__</a></div>
<main><div class="art-main"><nav class="crumb"><a href="__HOME__">__S_HOME__</a> › <a href="__PRE__/articles">__S_ARTS__</a> › __TITLE__</nav>
<span class="tag">__TAG__</span><h1>__TITLE__</h1><div class="meta">__DATE__</div>
<div class="summary">__DESC__</div><article>__BODY__</article>
<a class="cta" href="__HOME__">__CTA__</a></div>
<aside class="art-aside">__ASIDE__</aside>
<div class="more"><b>__S_MORE__</b><ul>__MORE__</ul></div>
<footer>__FOOT__<br><a href="/privacy">__PRIV__</a> · <a href="mailto:seer51000@gmail.com?subject=US%20Stock%20Coffee%20Feedback">__CONTACT__</a></footer>
</main></body></html>"""

ARTICLE_STRINGS = {
    "zh": {"home": "首頁", "arts": "文章區", "more": "其他文章",
           "cta_top": "開啟選股工具", "cta": "免費使用美股選股工具，免註冊 →",
           "brand": "美股咖啡館",
           "foot": "美股咖啡館 US Stock Coffee · 免費美股選股工具。本站內容不構成任何投資建議。",
           "priv": "隱私權政策", "contact": "聯絡我們",
           "htmllang": "zh-Hant-TW"},
    "en": {"home": "Home", "arts": "Articles", "more": "More articles",
           "cta_top": "Open the screener", "cta": "Use the free US stock screener — no sign-up →",
           "brand": "US Stock Coffee",
           "foot": "US Stock Coffee · A free US stock screener. Nothing here is investment advice.",
           "priv": "Privacy Policy", "contact": "Contact",
           "htmllang": "en"},
}


ARTICLE_TOOL_LABELS = {
    "/": ("今日市場", "Today's market"),
    "/screener": ("強勢股篩選", "Screener"),
    "/pullback": ("拉回找買點", "Pullbacks"),
    "/breakout-structure": ("飆股結構", "Breakout structure"),
    "/industries": ("產業分析", "Sectors"),
    "/macro": ("利率與購買力", "Rates & purchasing power"),
    "/risk": ("風控管理", "Risk"),
    "/deduction": ("均線扣抵", "MA deduction"),
    "/twr": ("我的績效", "TWR calculator"),
    "/growth": ("長期成長股", "Growth list"),
    "/outperform": ("跑贏大盤", "Beating the market"),
    "/pro/rs": ("RS 指數", "RS ranking"),
    "/canslim": ("CAN SLIM", "CAN SLIM"),
}


def _article_aside(html, lang):
    import html as _h
    toc_title = "On this page" if lang == "en" else "本篇目錄"
    tools_title = "Related tools" if lang == "en" else "相關工具"
    parts = []
    heads = re.findall(r'<(h[23]) id="([^"]+)">(.*?)</\1>', html)
    if len(heads) >= 2:
        items = []
        for _tag, hid, text in heads:
            label = re.sub(r"<[^>]+>", "", text)
            items.append('<li><a href="#%s">%s</a></li>' % (
                _h.escape(hid, quote=True), _h.escape(label)))
        parts.append('<nav class="art-toc"><h2>%s</h2><ol>%s</ol></nav>'
                     % (toc_title, "".join(items)))
    seen, tools = set(), []
    for href in re.findall(r'href="(/[^"#?]*)', html):
        path = href.rstrip("/") or "/"
        if path in seen or path not in ARTICLE_TOOL_LABELS:
            continue
        seen.add(path)
        zh, en = ARTICLE_TOOL_LABELS[path]
        tools.append('<a href="%s">%s</a>' % (path, en if lang == "en" else zh))
    if tools:
        parts.append('<nav class="art-tools"><h2>%s</h2>%s</nav>'
                     % (tools_title, "".join(tools)))
    return "".join(parts)


def _render_article(a, lang, others):
    """單篇文章頁。中英各有自己的網址：`/article/<slug>` 與 `/en/article/<slug>`。

    ⚠️⚠️ **canonical 與 hreflang 必須互相對應**：中文頁要指到英文頁、英文頁也要指回
    中文頁，兩邊都要列出自己。少一邊 Search Console 會報「沒有回傳連結」，
    然後**整組忽略**（不是只忽略缺的那一邊）。
    """
    import html as _h
    S = ARTICLE_STRINGS[lang]
    pre = "/en" if lang == "en" else ""
    zh_url = SITE_URL + "/article/" + quote(a["slug"])
    en_url = SITE_URL + "/en/article/" + quote(a["slug"])
    url = en_url if lang == "en" else zh_url
    alts = ('<link rel="alternate" hreflang="zh-Hant" href="' + zh_url + '">\n'
            '<link rel="alternate" hreflang="en" href="' + en_url + '">\n'
            '<link rel="alternate" hreflang="x-default" href="' + zh_url + '">')
    ld = {"@context": "https://schema.org", "@type": "Article",
          "headline": a["title"], "description": a["summary"], "url": url,
          "datePublished": a["date"], "dateModified": a["date"],
          "inLanguage": S["htmllang"], "isAccessibleForFree": True,
          "author": {"@type": "Organization", "name": "美股咖啡館 US Stock Coffee"}}
    more = "".join('<li><a href="%s/article/%s">%s</a></li>' %
                   (pre, quote(x["slug"]), _h.escape(x["title"])) for x in others)
    out = ARTICLE_PAGE
    vals = {"__TITLE__": _h.escape(a["title"]), "__DESC__": _h.escape(a["summary"]),
            "__TAG__": _h.escape(a["tag"]), "__DATE__": _h.escape(a["date"]),
            "__BODY__": a["html"], "__MORE__": more, "__URL__": url,
            "__ALTS__": alts, "__HTMLLANG__": S["htmllang"], "__PRE__": pre,
            "__HOME__": _market_home_href(lang),
            "__S_HOME__": S["home"], "__S_ARTS__": S["arts"], "__S_MORE__": S["more"],
            "__CTA_TOP__": S["cta_top"], "__CTA__": S["cta"],
            "__BRAND__": S["brand"], "__FOOT__": S["foot"],
            "__PRIV__": S["priv"], "__CONTACT__": S["contact"],
            "__SITE__": SITE_URL, "__JSONLD__": json.dumps(ld, ensure_ascii=False),
            "__ASIDE__": _article_aside(a["html"], lang)}
    for k, v in vals.items():
        out = out.replace(k, v)
    return _prefix_rooted_market_urls(out)


def _article_slug_redirect(a, aid, pre):
    """用舊的檔名網址進來 → **301 導到 slug 版本**（正式網址只有一個）。

    ⚠️ 舊網址永遠保持有效（分享出去的連結不能變 404），只是會被導過去。
    ⚠️ 一定要 301 不能 302 —— 302 對搜尋引擎的意思是「原網址才是正式的」，正好相反。
    """
    if a["slug"] != aid:
        from flask import redirect
        return redirect(pre + "/article/" + quote(a["slug"]), code=301)
    return None


@app.route("/article/<path:aid>")
def article_page(aid):
    a, others = _find_article(aid, "zh")
    if not a:
        return _render("articles"), 404
    r = _article_slug_redirect(a, aid, "")
    return r if r else _render_article(a, "zh", others)


@app.route("/en/article/<path:aid>")
def article_page_en(aid):
    a, others = _find_article(aid, "en")
    if not a:
        return _render("articles"), 404
    r = _article_slug_redirect(a, aid, "/en")
    return r if r else _render_article(a, "en", others)


@app.route("/en/articles")
def articles_index_en():
    """`/en/articles` → 301 到 `/articles?lang=en`。

    ⚠️ **文章索引與單篇文章刻意用不同的網址形式**，這不是不一致，是遷就既有架構：
      ・索引頁是主站 PAGE 的一個分頁 → 沿用全站的 `?lang=en` 參數式（見 sitemap 的 `pair()`）
      ・單篇文章是獨立的 HTML 模板 → 用路徑式 `/en/article/<slug>`
    這裡只是給猜網址的人一個入口，並用 301 明確指向正式版本。
    """
    from flask import redirect
    return redirect("/articles?lang=en", code=301)


@app.after_request
def _compress(resp):
    """文字類回應做 gzip（HTML 約 70KB → 20KB），並禁止快取動態內容。"""
    try:
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0]
        if ctype not in ("text/html", "application/json", "text/plain"):
            return resp

        # ⚠️⚠️ **HTML 與 JSON 一律不快取。**
        #   HTML 是伺服器端渲染的，裡面烤著 `APP_TOKEN`，**效期只有 24 小時**。
        #   分頁被快取過夜 → token 過期 → 所有篩選 403，症狀是「網站突然壞了」。
        #   ⚠️ `retryOnStaleToken()` 的「重整一次」在這種情況下**救不回來** ——
        #      重整拿到的還是同一份快取 HTML、同一個過期 token。
        #   ⚠️ 沒設 Cache-Control ≠ 不會被快取：瀏覽器會用「啟發式快取」自行決定，
        #      Cloudflare 與 App 內的 WebView 也可能存。一定要明講。
        #   （台股版 2026-08-04 實際發生過，症狀是首頁名言天天一樣。）
        if ctype in ("text/html", "application/json"):
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            resp.headers["Pragma"] = "no-cache"

        # PrefixMiddleware must rewrite HTML. Gzip here made production /us/
        # keep href="/screener", and the origin 301s that to /tw/screener.
        # Cloudflare still gzips at the edge.
        if ctype == "text/html":
            return resp

        if "gzip" not in (request.headers.get("Accept-Encoding") or "").lower():
            return resp
        if resp.direct_passthrough or resp.headers.get("Content-Encoding"):
            return resp
        data = resp.get_data()
        if len(data) < 1024:
            return resp
        import gzip as _gzip
        packed = _gzip.compress(data, 6)
        resp.set_data(packed)
        resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Content-Length"] = str(len(packed))
        resp.headers.add("Vary", "Accept-Encoding")
    except Exception:
        pass
    return resp



def _quote_card_html(q, extra=False):
    """單張名言卡。extra=True 是「再抽一張」抽出來的，加淡入動畫。"""
    import html as _h
    if len(q["lines"]) > 1:            # 主題卡：多行條列
        body = ('<ul class="qlist">'
                + "".join("<li>" + _h.escape(x) + "</li>" for x in q["lines"])
                + '</ul>')
    else:                              # 單句卡
        body = '<div class="qtext">' + _h.escape(q["lines"][0]) + '</div>'
    return ('<div class="' + ("qcard qnew" if extra else "qcard")
            + '" data-no="' + str(q["no"]) + '">'
            '<span class="qtag">' + _h.escape(q["tag"]) + '</span>' + body
            + '<div class="qfoot"><span>' + _h.escape(q["author"]) + '</span>'
            '<span class="qnum">' + str(q["no"]) + ' / ' + str(q["total"]) + '</span>'
            '</div></div>')


def _quotes_html():
    """首頁名言卡（伺服器端渲染，開啟即顯示、不必等 API）。

    ⚠️ 中英兩份都輸出、用 `.q-zh` / `.q-en` 切換 —— 與市場階段、本日推薦同一套機制，
       切語言不必重新請求。
    ⚠️ **只讀市場階段的快取**（`market_phase_cached` 本來就不連網）。
    """
    try:
        phase, _s, _d, _b = market_phase_cached()
    except Exception:
        phase = ""
    zh = "\n".join("  " + _quote_card_html(q) for q in home_quotes("zh", phase))
    en = "\n".join("  " + _quote_card_html(q) for q in home_quotes("en", phase))
    return ('<div class="q-zh">\n' + zh + '\n</div>\n'
            '<div class="q-en" style="display:none">\n' + en + '\n</div>')


def _data_health_snapshot():
    """首頁與診斷端點共用的資料健康快照；允許一個平日的來源延遲。"""
    counts = _load_cache(MARKET_COUNT_CACHE, None) or {}
    breadth = _load_cache("breadth.json", None) or {}
    index_data = _load_cache("nasdaq_index.json", None) or {}
    actuals = {
        "market_returns": str((counts.get("recent_returns") or {}).get("as_of") or counts.get("as_of") or ""),
        "market_breadth": max(breadth) if breadth else "",
        "nasdaq_index": max(index_data) if index_data else "",
    }
    labels = {"market_returns": ("近期選股統計", "selection statistics"),
              "market_breadth": ("市場寬度", "market breadth"),
              "nasdaq_index": ("納斯達克指數", "Nasdaq index")}
    items, warnings_zh, warnings_en = {}, [], []
    et_now = _utcnow() - timedelta(hours=_et_offset_hours(_utcnow()))
    failed_hint = "%s %s" % (SCHED_STATE.get("last_result") or "", SCHED_STATE.get("loop_error") or "")

    def quality(lag, failed=False, market=None):
        if failed and lag > 0:
            return "failed", QUALITY_STATUS_ZH["failed"], "Update failed; using older data", "danger"
        if lag <= 0:
            return "fresh", QUALITY_STATUS_ZH["fresh"], "Data current", "ok"
        if lag == 1:
            market_now = (_utcnow() + timedelta(hours=9)) if market == "jp" else et_now
            publish_hour = 10 if market == "jp" else UPDATE_HOUR_ET
            if market_now.weekday() < 5 and market_now.hour < publish_hour:
                return "pending", QUALITY_STATUS_ZH["pending"], "Awaiting today’s release", "pending"
        if lag == 1:
            return "lag1", QUALITY_STATUS_ZH["lag1"], "One session behind", "warn"
        return "overdue", QUALITY_STATUS_ZH["overdue"], "Data exceeds allowed delay", "danger"

    for key, actual in actuals.items():
        lag = _business_days_behind(actual)
        status, zh_text, en_text, severity = quality(
            lag, "失敗" in failed_hint or "failed" in failed_hint.lower())
        items[key] = {"actual": actual, "business_days_behind": lag, "status": status,
                      "status_zh": zh_text, "status_en": en_text, "severity": severity,
                      "label_zh": labels[key][0], "label_en": labels[key][1]}
        if status in ("failed", "overdue"):
            zh, en = labels[key]
            warnings_zh.append("%s：%s（目前 %s）" % (zh, zh_text, actual or "無資料"))
            warnings_en.append("%s: %s (current %s)" % (en, en_text, actual or "missing"))
    macro = _load_cache(MACRO_CACHE_FILE, None) or {}
    macro_items = {x.get("key"): x for x in (macro.get("items") or [])}
    for health_key, keys, zh_label, en_label in (
            ("us_yields", ("us2y", "us10y", "us30y"), "美國公債利率", "US Treasury yields"),
            ("jp_yields", ("jp2y", "jp10y", "jp30y"), "日本公債利率", "Japan government-bond yields")):
        dates = [str((macro_items.get(key) or {}).get("date") or "") for key in keys]
        actual = min(dates) if all(dates) else ""
        market = "us" if health_key == "us_yields" else "jp"
        lag = _business_days_behind(actual, market=market)
        y_status, y_zh, y_en, y_severity = quality(
            lag, "失敗" in failed_hint or "failed" in failed_hint.lower(), market)
        items[health_key] = {"actual": actual, "business_days_behind": lag,
                             "status": y_status, "status_zh": y_zh, "status_en": y_en,
                             "severity": y_severity, "label_zh": zh_label, "label_en": en_label}
        if y_status in ("failed", "overdue"):
            warnings_zh.append(zh_label + "：" + y_zh)
            warnings_en.append(en_label + ": " + y_en)
    fed_data = _load_cache(FED_POLICY_CACHE_FILE, None) or {}
    fed_policy = fed_data.get("policy") or {}
    treasury_actions = fed_data.get("treasury") or {}
    for health_key, actual, zh_label, en_label in (
            ("fed_policy", str((fed_policy.get("dff") or {}).get("date") or ""),
             "聯準會政策資料", "Federal Reserve policy data"),
            ("treasury_actions", str((treasury_actions.get("tga") or {}).get("date") or ""),
             "美國財政部行動", "U.S. Treasury actions")):
        lag = _business_days_behind(actual, market="us")
        # EFFR 與 Daily Treasury Statement 都是下一營業日發布；這一日是正常發布差，
        # 不應標成資料落後。超過它才進入「待公布／落後」判斷。
        quality_lag = max(0, lag - 1)
        p_status, p_zh, p_en, p_severity = quality(
            quality_lag, bool(fed_data.get("errors")), "us")
        items[health_key] = {"actual": actual, "business_days_behind": lag,
                             "status": p_status, "status_zh": p_zh, "status_en": p_en,
                             "severity": p_severity, "label_zh": zh_label, "label_en": en_label}
        if p_status in ("failed", "overdue"):
            warnings_zh.append(zh_label + "：" + p_zh)
            warnings_en.append(en_label + ": " + p_en)
    heartbeat = SCHED_STATE.get("heartbeat_ts") or 0
    schedule_status = "running" if heartbeat and time.time() - heartbeat <= 360 else ("starting" if SCHED_STATE.get("thread_started") else "stopped")
    if schedule_status == "stopped":
        warnings_zh.append("背景排程未啟動")
        warnings_en.append("background scheduler is not running")
    return {"status": "ok" if not warnings_zh else "stale", "items": items,
            "schedule": {"status": schedule_status, "heartbeat_age_sec": round(time.time() - heartbeat) if heartbeat else None,
                         "last_result": SCHED_STATE.get("last_result"), "completed_session": SCHED_STATE.get("completed_session")},
            "warnings_zh": warnings_zh, "warnings_en": warnings_en,
            "checked_at": _fmt_et(_utcnow())}


def _fed_policy_panel_html():
    """首頁聯準會與財政部快照；只讀背景排程快取，不在頁面請求中連外。"""
    import html as _h
    data = _load_cache(FED_POLICY_CACHE_FILE, None) or {}
    margin_debt = get_finra_margin_debt()
    if not data:
        fold = _finra_margin_fold_html(margin_debt)
        return ('<section class="fed-policy-panel"><div class="fed-policy-head"><div>'
                '<h2><span class="q-zh">聯準會與財政部動向</span><span class="q-en" style="display:none">Fed &amp; Treasury watch</span></h2>'
                '<p><span class="q-zh">官方資料正在首次整理，完成後會自動顯示。</span><span class="q-en" style="display:none">Official data are being prepared for the first time.</span></p>'
                '</div><span class="policy-status warn"><span class="q-zh">資料整理中</span><span class="q-en" style="display:none">Updating</span></span></div>'
                + fold + '</section>')

    policy = data.get("policy") or {}; liquid = data.get("liquidity") or {}
    balance = data.get("balance_sheet") or {}; treasury = data.get("treasury") or {}
    fiscal = data.get("fiscal_health") or {}; debt = fiscal.get("debt") or {}
    interest = fiscal.get("interest") or {}; debt_gdp = fiscal.get("debt_to_gdp") or {}; real_gdp = fiscal.get("real_gdp") or {}
    nominal_gdp = fiscal.get("nominal_gdp") or {}; fiscal_history = fiscal.get("history") or {}
    qt_model = fiscal.get("qt_model") or {}
    dff, lower, upper, iorb = (policy.get(k) or {} for k in ("dff", "dfedtarl", "dfedtaru", "iorb"))
    rrp, repo = liquid.get("on_rrp") or {}, liquid.get("repo") or {}
    assets = balance.get("total_assets") or {}; treas = balance.get("treasury_holdings") or {}
    securities = balance.get("securities") or {}; mbs = balance.get("mbs_holdings") or {}
    reserves = balance.get("bank_reserves") or {}; tga = treasury.get("tga") or {}
    net_liquidity = liquid.get("net_liquidity") or {}
    history = data.get("liquidity_history") or {}
    policy_history_data = _h.escape(json.dumps(policy.get("history") or {}, ensure_ascii=False, separators=(",", ":")), quote=True)

    def number(item, scale=1, suffix=""):
        try:
            return ("{:,.2f}".format(float(item.get("value")) / scale).rstrip("0").rstrip(".") + suffix)
        except (TypeError, ValueError):
            return "—"

    def signed(value, scale=1, suffix=""):
        try:
            return "%+.1f%s" % (float(value) / scale, suffix)
        except (TypeError, ValueError):
            return "—"

    def amount(value, scale=1, suffix=""):
        try:
            return ("{:,.2f}".format(float(value) / scale).rstrip("0").rstrip(".") + suffix)
        except (TypeError, ValueError):
            return "—"

    def zh_usd_millions(value, signed_value=False):
        """輸入百萬美元，以中文「兆／億美元」顯示。"""
        try:
            value = float(value)
        except (TypeError, ValueError):
            return "—"
        sign = ("+" if value > 0 else "−" if value < 0 else "") if signed_value else ("−" if value < 0 else "")
        value = abs(value)
        if value >= 1e6:
            text, unit = "%.2f" % (value / 1e6), "兆美元"
        else:
            text, unit = "%.1f" % (value / 100), "億美元"
        return sign + text.rstrip("0").rstrip(".") + unit

    def zh_usd(value, signed_value=False):
        """輸入美元，以中文大數單位顯示。"""
        try:
            value = float(value)
        except (TypeError, ValueError):
            return "—"
        sign = ("+" if value > 0 else "−" if value < 0 else "") if signed_value else ("−" if value < 0 else "")
        value = abs(value)
        if value >= 1e12:
            text, unit = "%.2f" % (value / 1e12), "兆美元"
        else:
            text, unit = "%.1f" % (value / 1e8), "億美元"
        return sign + text.rstrip("0").rstrip(".") + unit

    def percent(value):
        try:
            return "%.1f%%" % float(value)
        except (TypeError, ValueError):
            return "—"

    def status(label_zh, label_en, date_text, weekly=False, expected_lag=0, publish_hour=17):
        if not date_text:
            return '<span class="policy-status danger"><span class="q-zh">%s：更新失敗</span><span class="q-en" style="display:none">%s: failed</span></span>' % (label_zh, label_en)
        if weekly:
            try:
                age = ((_utcnow() - timedelta(hours=_et_offset_hours(_utcnow()))).date()
                       - datetime.strptime(date_text[:10], "%Y-%m-%d").date()).days
            except ValueError:
                age = 99
            level, zh_state, en_state = (("ok", "資料最新", "current") if age <= 8 else
                                         ("danger", "資料落後", "delayed"))
        else:
            lag = _business_days_behind(date_text, market="us")
            adjusted = max(0, lag - expected_lag)
            et_now = _utcnow() - timedelta(hours=_et_offset_hours(_utcnow()))
            level, zh_state, en_state = (("ok", "資料最新", "current") if adjusted <= 0 else
                                         ("warn", "尚待今日公布", "awaiting today's release") if adjusted == 1 and et_now.hour < publish_hour else
                                         ("warn", "落後一個交易日", "one session behind") if adjusted == 1 else
                                         ("danger", "資料落後", "delayed"))
        return '<span class="policy-status %s"><span class="q-zh">%s：%s</span><span class="q-en" style="display:none">%s: %s</span></span>' % (level, label_zh, zh_state, label_en, en_state)

    within = False
    try:
        within = float(lower["value"]) <= float(dff["value"]) <= float(upper["value"])
    except (KeyError, TypeError, ValueError):
        pass
    policy_read_zh = ("有效聯邦基金利率仍在目標區間內。" if within else "有效聯邦基金利率與目標區間需要留意。")
    policy_read_en = ("The effective fed funds rate remains inside the target range." if within else
                      "The effective fed funds rate versus the target range needs attention.")
    rrp_change = rrp.get("change_20")
    liquid_zh = ("隔夜逆回購近20期下降，聯準會吸收的隔夜閒置現金減少。" if isinstance(rrp_change, (int, float)) and rrp_change < 0 else
                 "隔夜逆回購近20期增加，停放在聯準會的隔夜現金增加。" if isinstance(rrp_change, (int, float)) and rrp_change > 0 else
                 "隔夜逆回購近20期變化有限。")
    liquid_en = ("ON RRP has declined over 20 observations, so less overnight cash is being absorbed." if isinstance(rrp_change, (int, float)) and rrp_change < 0 else
                 "ON RRP has risen over 20 observations, so more overnight cash is parked at the Fed." if isinstance(rrp_change, (int, float)) and rrp_change > 0 else
                 "ON RRP has changed little over 20 observations.")
    holdings_4w = securities.get("change_4w")
    if not isinstance(holdings_4w, (int, float)):
        holdings_4w = sum(x for x in (treas.get("change_4w"), mbs.get("change_4w")) if isinstance(x, (int, float)))
    if holdings_4w < -5000:
        balance_zh, balance_en = "公債與MBS持有量近4週縮減，資產負債表仍在收縮。", "Treasury and MBS holdings fell over four weeks; the balance sheet is still contracting."
    elif holdings_4w > 5000:
        balance_zh, balance_en = "公債與MBS持有量近4週增加；這不自動等同QE。", "Treasury and MBS holdings rose over four weeks; this alone is not QE."
    else:
        balance_zh, balance_en = "公債與MBS持有量近4週大致持平。", "Treasury and MBS holdings were broadly stable over four weeks."
    tga_change = tga.get("change_4w")
    tga_zh = ("財政部現金近4週回補，通常會暫時從市場吸收現金。" if isinstance(tga_change, (int, float)) and tga_change > 0 else
              "財政部現金近4週下降，財政支出通常會把現金釋回市場。" if isinstance(tga_change, (int, float)) and tga_change < 0 else
              "財政部現金近4週變化有限。")
    tga_en = ("TGA rose over four weeks, which usually absorbs cash from markets." if isinstance(tga_change, (int, float)) and tga_change > 0 else
              "TGA fell over four weeks; Treasury outlays usually return cash to markets." if isinstance(tga_change, (int, float)) and tga_change < 0 else
              "TGA changed little over four weeks.")
    debt_gdp_change = debt_gdp.get("change_4q")
    debt_gdp_zh = ("比率一年上升，債務增速快於名目經濟規模。" if isinstance(debt_gdp_change, (int, float)) and debt_gdp_change > .2 else
                   "比率一年下降，名目經濟規模增速高於債務。" if isinstance(debt_gdp_change, (int, float)) and debt_gdp_change < -.2 else
                   "比率近一年大致持平。")
    debt_gdp_en = ("The ratio rose over one year, so debt grew faster than nominal output." if isinstance(debt_gdp_change, (int, float)) and debt_gdp_change > .2 else
                   "The ratio fell over one year, so nominal output grew faster than debt." if isinstance(debt_gdp_change, (int, float)) and debt_gdp_change < -.2 else
                   "The ratio was broadly stable over one year.")
    interest_share = interest.get("revenue_share_pct")
    burden_zh = ("利息占收入比重偏高，財政彈性受到明顯擠壓。" if isinstance(interest_share, (int, float)) and interest_share >= 25 else
                 "利息占收入比重上升時，其他支出與再借款壓力會增加。")
    burden_en = ("Interest consumes a high share of receipts, materially limiting fiscal flexibility." if isinstance(interest_share, (int, float)) and interest_share >= 25 else
                 "A rising interest share leaves less room for other spending and can increase borrowing pressure.")

    auctions = treasury.get("auctions") or []
    auction_zh = "、".join('%s %s %s' %
                          (_h.escape(str(x.get("auction_date") or "—")),
                           _h.escape(str(x.get("term") or x.get("type") or "")),
                           zh_usd_millions(float(x.get("offering_bn") or 0) * 1000)) for x in auctions[:3]) or "尚無已公告標售"
    auction_en = " · ".join('%s %s $%.1fB' %
                            (_h.escape(str(x.get("auction_date") or "—")),
                             _h.escape(str(x.get("term") or x.get("type") or "")),
                             float(x.get("offering_bn") or 0)) for x in auctions[:3]) or "No announced auctions"
    fomc = data.get("next_fomc") or {}
    fomc_date = _h.escape(str(fomc.get("decision_date") or "—"))
    auction_total = float(treasury.get("next_7d_offering_bn") or 0)
    as_of = _h.escape(str(data.get("as_of") or "—"))

    def bi(zh, en):
        return ('<span class="q-zh">%s</span><span class="q-en" style="display:none">%s</span>'
                % (zh, en))

    fiscal_year = _h.escape(str(interest.get("fiscal_year") or "—"))
    debt_date = _h.escape(str(debt.get("date") or "—"))
    interest_date = _h.escape(str(interest.get("date") or "—"))
    gdp_date = _h.escape(str(debt_gdp.get("date") or "—"))
    qt_bp = amount(qt_model.get("ten_year_term_premium_bp"), 1, "bp")
    chart_data = _h.escape(json.dumps({"net_liquidity": history.get("net_liquidity") or []},
                                      ensure_ascii=False, separators=(",", ":")), quote=True)

    def numeric(value):
        return value if isinstance(value, (int, float)) else None

    def direction(kind, zh, en):
        icon = {"positive": "↓", "negative": "↑", "neutral": "→"}.get(kind, "→")
        for marker in ("↓", "↑", "→"):
            if zh.startswith(marker + " "):
                icon, zh = marker, zh[2:]
                if en.startswith(marker + " "):
                    en = en[2:]
                break
        return '<span class="indicator-direction %s"><b>%s</b>%s</span>' % (
            kind, icon, bi(zh, en))

    def detail_rows(rows):
        return '<div class="indicator-detail-rows">' + ''.join(
            '<div><span>%s</span><b>%s</b></div>' % (bi(a, b), bi(c, d))
            for a, b, c, d in rows if c not in (None, "")) + '</div>'

    def indicator_card(title_zh, title_en, subtitle_zh, subtitle_en,
                       main_zh, main_en, compare_zh, compare_en,
                       kind, direction_zh, direction_en, explain_zh, explain_en,
                       detail_zh, detail_en, extra_html="", wide=False,
                       model=False):
        classes = "indicator-card" + (" indicator-card-wide" if wide else "")
        badge = ('<span class="indicator-model-badge">%s</span>' %
                 bi("情境試算", "Scenario estimate")) if model else ""
        compare = (bi(compare_zh, compare_en) if compare_zh or compare_en else
                   bi("比較資料尚未取得", "Comparison data unavailable"))
        return (
            '<article class="%s"><header><div><h4>%s</h4><p>%s</p></div>%s</header>'
            '<div class="indicator-value">%s</div>%s'
            '<div class="indicator-change">%s</div>%s'
            '<p class="indicator-explain">%s</p>'
            '<details class="indicator-more"><summary>%s</summary><div>%s</div></details></article>' % (
                classes, bi(title_zh, title_en), bi(subtitle_zh, subtitle_en), badge,
                bi(main_zh, main_en), extra_html, compare,
                direction(kind, direction_zh, direction_en), bi(explain_zh, explain_en),
                bi("查看說明", "Details"), bi(detail_zh, detail_en)))

    def fiscal_chart(chart_id, options, heading_zh="本財年已公布走勢", heading_en="Current fiscal-year released trend"):
        chart_series = {key: fiscal_history.get(key) or [] for key, _, _, _ in options}
        encoded = _h.escape(json.dumps(chart_series, ensure_ascii=False, separators=(",", ":")), quote=True)
        buttons = ''.join('<button data-fiscal-key="%s" data-fiscal-unit="%s"%s>%s</button>' % (
            key, unit, ' class="on"' if index == 0 else '', bi(zh, en))
            for index, (key, zh, en, unit) in enumerate(options))
        return ('<div class="fiscal-trend" id="%s"><div class="fiscal-trend-head">%s<div class="fiscal-trend-tabs">%s</div></div>'
                '<div class="fiscal-trend-chart" data-series="%s"></div></div>') % (
                    chart_id, bi(heading_zh, heading_en), buttons, encoded)

    def indicator_section(number, title_zh, title_en, intro_zh, intro_en,
                          summary_zh, summary_en, cards):
        return (
            '<section class="indicator-section"><div class="indicator-section-head">'
            '<span class="indicator-section-no">%s</span><div><h3>%s</h3><p>%s</p></div></div>'
            '<div class="indicator-summary"><b>%s</b>%s</div>'
            '<div class="indicator-card-grid">%s</div></section>' % (
                number, bi(title_zh, title_en), bi(intro_zh, intro_en),
                bi("本章摘要", "Summary"), bi(summary_zh, summary_en), ''.join(cards)))

    # ---- 二～五章的 UI 判讀：只使用已存在快取欄位 ----
    rrp_value = numeric(rrp.get("value"))                 # 十億美元
    rrp_history = [numeric(row[1]) for row in (history.get("on_rrp") or [])
                   if isinstance(row, (list, tuple)) and len(row) > 1 and numeric(row[1]) is not None]
    rrp_current_million = rrp_value * 1000 if rrp_value is not None else None
    rrp_low = bool(rrp_history and rrp_current_million is not None and
                   max(rrp_history) > 0 and rrp_current_million <= max(rrp_history) * .10)
    if rrp_value is None or numeric(rrp_change) is None:
        rrp_kind, rrp_dir_zh, rrp_dir_en = "neutral", "需要觀察｜資料不足", "Watch | insufficient data"
    elif rrp_low:
        arrow = "↓" if rrp_change < 0 else "↑" if rrp_change > 0 else "→"
        rrp_kind, rrp_dir_zh, rrp_dir_en = "neutral", arrow + " 已處低位，緩衝有限", arrow + " low level; limited buffer"
    elif rrp_change < 0:
        rrp_kind, rrp_dir_zh, rrp_dir_en = "positive", "資金回流市場", "Cash returning to markets"
    elif rrp_change > 0:
        rrp_kind, rrp_dir_zh, rrp_dir_en = "negative", "資金被聯準會吸收", "Cash absorbed by the Fed"
    else:
        rrp_kind, rrp_dir_zh, rrp_dir_en = "neutral", "影響中性／需要觀察", "Neutral / watch"

    if numeric(tga_change) is None:
        tga_kind, tga_dir_zh, tga_dir_en = "neutral", "需要觀察｜資料不足", "Watch | insufficient data"
    elif tga_change < 0:
        tga_kind, tga_dir_zh, tga_dir_en = "positive", "↓ TGA 金額下降，向市場釋放流動性", "↓ TGA balance fell, releasing liquidity to markets"
    elif tga_change > 0:
        tga_kind, tga_dir_zh, tga_dir_en = "negative", "↑ TGA 金額上升，從市場吸收流動性", "↑ TGA balance rose, draining liquidity from markets"
    else:
        tga_kind, tga_dir_zh, tga_dir_en = "neutral", "影響中性／需要觀察", "Neutral / watch"

    if numeric(holdings_4w) is None:
        securities_kind, securities_dir_zh, securities_dir_en = "neutral", "需要觀察｜資料不足", "Watch | insufficient data"
    elif holdings_4w < -5000:
        securities_kind, securities_dir_zh, securities_dir_en = "negative", "↓ QT／抽走流動性", "↓ QT / liquidity tightening"
    elif holdings_4w > 5000:
        securities_kind, securities_dir_zh, securities_dir_en = "positive", "↑ 資產負債表擴張", "↑ Balance-sheet expansion"
    else:
        securities_kind, securities_dir_zh, securities_dir_en = "neutral", "→ 持有量大致穩定", "→ Holdings broadly stable"

    if numeric(debt_gdp_change) is None:
        debt_gdp_kind, debt_gdp_dir_zh, debt_gdp_dir_en = "neutral", "需要觀察｜資料不足", "Watch | insufficient data"
    elif debt_gdp_change > .2:
        debt_gdp_kind, debt_gdp_dir_zh, debt_gdp_dir_en = "negative", "財政壓力增加", "Fiscal pressure rising"
    elif debt_gdp_change < -.2:
        debt_gdp_kind, debt_gdp_dir_zh, debt_gdp_dir_en = "positive", "財政壓力改善", "Fiscal pressure easing"
    else:
        debt_gdp_kind, debt_gdp_dir_zh, debt_gdp_dir_en = "neutral", "比率大致穩定", "Ratio broadly stable"

    if numeric(interest_share) is None:
        share_kind, share_dir_zh, share_dir_en = "neutral", "需要觀察｜資料不足", "Watch | insufficient data"
    else:
        share_kind, share_dir_zh, share_dir_en = "neutral", "→ 需追蹤前期變化", "→ Prior-period trend needed"

    target_value_zh = (("%.2f%%～%.2f%%" % (float(lower["value"]), float(upper["value"])))
                       if lower.get("value") is not None and upper.get("value") is not None else "資料尚未取得")
    target_value_en = (("%.2f%%–%.2f%%" % (float(lower["value"]), float(upper["value"])))
                       if lower.get("value") is not None and upper.get("value") is not None else "Data unavailable")
    rate_aux = detail_rows([
        ("有效聯邦基金利率（EFFR）", "Effective federal funds rate (EFFR)", number(dff, 1, "%") if dff.get("value") is not None else "資料尚未取得",
         number(dff, 1, "%") if dff.get("value") is not None else "Data unavailable"),
        ("準備金餘額利率（IORB）", "Interest on reserve balances (IORB)", number(iorb, 1, "%") if iorb.get("value") is not None else None,
         number(iorb, 1, "%") if iorb.get("value") is not None else None),
    ])
    rate_history_html = ('<div class="policy-rate-history"><div class="policy-rate-history-head">'
                         + bi("一年政策利率走勢", "One-year policy-rate history")
                         + '<span><i class="effr"></i>EFFR <i class="iorb"></i>IORB</span></div>'
                         + '<div id="policyRateChart" data-series="' + policy_history_data + '"></div></div>')
    policy_card = indicator_card(
        "政策利率", "Policy rate", "短期美元資金成本", "Short-term dollar funding cost",
        target_value_zh, target_value_en,
        "最近變動：現有快取未提供前次比較值", "Latest change: prior observation is not stored",
        "neutral", "影響中性／需要觀察", "Neutral / watch",
        "政策利率決定短期美元的基礎資金成本。下降通常有利估值與信用擴張；上升則提高各部門融資成本。",
        "Policy rates anchor short-term dollar funding. Cuts generally support valuation and credit expansion; hikes raise financing costs across the economy.",
        policy_read_zh + " 不能只靠目前高低判斷寬鬆或緊縮，還要比較最近變動與市場預期。下次FOMC：" + fomc_date + "；資料日：" + _h.escape(str(dff.get("date") or "資料尚未取得")) + "。",
        policy_read_en + " The current level alone does not define easing or tightening; the latest move and market expectations also matter. Next FOMC: " + fomc_date + "; data date: " + _h.escape(str(dff.get("date") or "unavailable")) + ".",
        extra_html=rate_aux, wide=True)

    rrp_main_zh = zh_usd_millions(rrp_current_million) if rrp_current_million is not None else "資料尚未取得"
    rrp_main_en = ("$" + number(rrp, 1, "B") if rrp_value is not None else "Data unavailable")
    rrp_compare_zh = ("20期 " + zh_usd_millions(rrp_change * 1000, True)
                      if numeric(rrp_change) is not None else "20期比較資料尚未取得")
    rrp_compare_en = ("20 obs " + signed(rrp_change, 1, "B")
                      if numeric(rrp_change) is not None else "20-observation comparison unavailable")
    rrp_card = indicator_card(
        "隔夜逆回購", "Overnight reverse repo",
        "暫存在聯準會的市場資金", "Market cash temporarily parked at the Fed",
        rrp_main_zh, rrp_main_en, rrp_compare_zh, rrp_compare_en,
        rrp_kind, rrp_dir_zh, rrp_dir_en,
        "隔夜逆回購是貨幣市場基金等機構暫存現金的工具。餘額下降通常表示資金離開聯準會；上升則表示更多資金被吸收。",
        "ON RRP lets money funds and others park cash at the Fed. A falling balance usually releases cash; a rise means more cash is being absorbed.",
        "低位判定：目前餘額不高於現有三年序列最高值的10%。若已處低位，即使單期下降也標示需要觀察，因為剩餘緩衝已有限。Repo：" + (zh_usd_millions(numeric(repo.get("value")) * 1000) if numeric(repo.get("value")) is not None else "資料尚未取得") + "；資料日：" + _h.escape(str(rrp.get("date") or "資料尚未取得")) + "。",
        "Low level means the current balance is no more than 10% of the maximum in the available three-year history. A low balance stays on watch even when falling because little buffer remains. Repo: " + ("$" + number(repo, 1, "B") if numeric(repo.get("value")) is not None else "unavailable") + "; data date: " + _h.escape(str(rrp.get("date") or "unavailable")) + ".")

    tga_compare_zh = ("近4週" + ("下降" if tga_change < 0 else "上升" if tga_change > 0 else "持平") +
                      zh_usd_millions(abs(tga_change), False)
                      if numeric(tga_change) is not None else "4週比較資料尚未取得")
    tga_compare_en = ("4w " + signed(tga_change, 1000, "B")
                      if numeric(tga_change) is not None else "4-week comparison unavailable")
    tga_card = indicator_card(
        "財政部現金", "Treasury General Account (TGA)",
        "美國政府存放在聯準會的現金", "U.S. government cash held at the Fed",
        zh_usd_millions(tga.get("value")) if numeric(tga.get("value")) is not None else "資料尚未取得",
        "$" + number(tga, 1e6, "T") if numeric(tga.get("value")) is not None else "Data unavailable",
        tga_compare_zh, tga_compare_en, tga_kind, tga_dir_zh, tga_dir_en,
        "財政部現金可理解為美國政府的銀行帳戶。餘額下降通常表示錢花回民間；上升通常表示從市場收回現金。",
        "TGA is effectively the U.S. government's bank account. A decline usually spends cash back into the economy; a rise usually withdraws cash from markets.",
        tga_zh + " 比較期間為4週；資料日：" + _h.escape(str(tga.get("date") or "資料尚未取得")) + "。",
        tga_en + " Comparison period: four weeks; data date: " + _h.escape(str(tga.get("date") or "unavailable")) + ".")

    securities_card = indicator_card(
        "聯準會持有證券", "Fed securities held outright", "判斷QE、QT的主要指標", "Primary QE/QT gauge",
        zh_usd_millions(securities.get("value")) if numeric(securities.get("value")) is not None else "資料尚未取得",
        "$" + number(securities, 1e6, "T") if numeric(securities.get("value")) is not None else "Data unavailable",
        "近4週 " + zh_usd_millions(holdings_4w, True) if numeric(holdings_4w) is not None else "4週比較資料尚未取得",
        "4w " + signed(holdings_4w, 1000, "B") if numeric(holdings_4w) is not None else "4-week comparison unavailable",
        securities_kind, securities_dir_zh, securities_dir_en,
        "這是聯準會持有的國債、Agency debt及Agency MBS合計。持續下降通常代表QT；增加可能來自QE、再投資或其他操作。",
        "This combines Treasuries, agency debt and agency MBS. Persistent declines usually indicate QT; increases may reflect QE, reinvestment or other operations.",
        "主卡只顯示Fed持有證券合計，不把合計誤寫成MBS。現有快取可另讀國債" + zh_usd_millions(treas.get("value")) + "與Agency MBS " + zh_usd_millions(mbs.get("value")) + "；Agency debt未獨立儲存。Fed總資產：" + zh_usd_millions(assets.get("value")) + "；資料日：" + _h.escape(str(securities.get("date") or "資料尚未取得")) + "。",
        "The main card shows only the WSHOSHO total. The cache separately holds Treasuries " + ("$" + number(treas, 1e6, "T")) + " and agency MBS " + ("$" + number(mbs, 1e6, "T")) + "; agency debt is not stored separately. Total Fed assets: $" + number(assets, 1e6, "T") + "; data date: " + _h.escape(str(securities.get("date") or "unavailable")) + ".",
        wide=True)

    auction_value_present = treasury.get("next_7d_offering_bn") is not None
    auction_terms_zh = auction_zh if auctions else "目前沒有可顯示的期限組成"
    auction_terms_en = auction_en if auctions else "No maturity composition is currently available"
    auction_card = indicator_card(
        "未來7日國債標售", "Treasury auctions in the next 7 days", "近期新增供給", "Near-term new supply",
        zh_usd_millions(auction_total * 1000) if auction_value_present else "資料尚未取得",
        "$%.1fB" % auction_total if auction_value_present else "Data unavailable",
        "目前僅能確認發行規模，尚無法判斷相對壓力。",
        "Only the announced size is available; relative pressure cannot yet be assessed.",
        "neutral", "影響中性／需要觀察", "Neutral / watch",
        "財政部發行國債會從市場募集資金。發債量高於近期平均時，可能提高承接壓力並暫時吸收流動性。",
        "Treasury issuance raises cash from markets. Supply above its recent average can increase absorption pressure, lift yields and temporarily drain liquidity.",
        "主要期限：" + auction_terms_zh + "。現有API快取沒有前一期或近期平均值，因此不顯示虛構比較。",
        "Maturity composition: " + auction_terms_en + ". The current cache has no prior-period or recent-average field, so no comparison is inferred.")

    gdp_value, gdp_prior = numeric(real_gdp.get("value")), numeric(real_gdp.get("prior_value"))
    if gdp_value is None:
        gdp_kind, gdp_direction_zh, gdp_direction_en = "neutral", "需要觀察｜資料不足", "Watch | insufficient data"
    elif gdp_value < 0:
        gdp_kind, gdp_direction_zh, gdp_direction_en = "negative", "經濟季變動為負", "Quarterly change is negative"
    else:
        gdp_kind, gdp_direction_zh, gdp_direction_en = "positive", "經濟維持擴張", "Economy remains in expansion"
    gdp_compare_zh = ("較前次公布 " + signed(gdp_value - gdp_prior, 1, " 個百分點")
                      if gdp_value is not None and gdp_prior is not None else "前次公布資料尚未取得")
    gdp_compare_en = ("vs prior release " + signed(gdp_value - gdp_prior, 1, " pp")
                      if gdp_value is not None and gdp_prior is not None else "Prior release unavailable")
    real_gdp_chart = fiscal_chart(
        "realGdpTrend", [("real_gdp_growth", "實質GDP季變動", "Real GDP quarterly change", "percent")],
        "近一年已公布走勢", "One-year released trend")
    gdp_card = indicator_card(
        "實體經濟／GDP", "Real economy / GDP", "經濟是否正在擴張", "Whether economic activity is expanding",
        (number(real_gdp, 1, "%") if gdp_value is not None else "資料尚未取得"),
        (number(real_gdp, 1, "%") if gdp_value is not None else "Data unavailable"),
        gdp_compare_zh, gdp_compare_en, gdp_kind, gdp_direction_zh, gdp_direction_en,
        "GDP用來確認經濟活動是擴張、放緩或收縮。單一季容易受短期因素影響，應搭配連續數季趨勢。",
        "GDP indicates whether activity is expanding, slowing or contracting. One quarter can be noisy, so several quarters should be read together.",
        "資料來源：FRED／BEA A191RL1Q225SBEA，實質GDP相較前期的季變動百分比（季調年率）；公布季：" + _h.escape(str(real_gdp.get("date") or "資料尚未取得")) + "。這不是「債務／GDP」財政比率。",
        "Source: FRED/BEA A191RL1Q225SBEA, real GDP percent change from the preceding period at a seasonally adjusted annual rate; release quarter: " + _h.escape(str(real_gdp.get("date") or "unavailable")) + ". This is not the debt-to-GDP fiscal ratio.",
        extra_html="")

    qt_main_zh = ("10年期限溢酬約 +" + qt_bp if qt_bp != "—" else "資料尚未取得")
    qt_main_en = ("10Y term premium about +" + qt_bp if qt_bp != "—" else "Data unavailable")
    qt_card = indicator_card(
        "縮表模型", "QT model", "依目前速度推估資產負債表變化", "Balance-sheet scenario",
        qt_main_zh, qt_main_en,
        "情境基準：SOMA減少GDP的1%", "Scenario basis: SOMA down 1% of GDP",
        "neutral", "情境試算／不是已公布結果", "Scenario / not an observed result",
        "這是情境推估，不是確定預測。結果會受聯準會政策、到期結構、再投資規則與金融壓力事件影響。",
        "This is a scenario, not a forecast. Policy, maturities, reinvestment rules and financial-stress events can materially change the outcome.",
        "預估縮減速度：現有快取尚未提供。假設條件：SOMA相對GDP減少1%時，聯準會模型參考的10年期限溢酬約增加" + qt_bp + "。",
        "Estimated runoff speed: not stored in the current cache. Assumption: when SOMA falls by 1% of GDP, the Fed model reference implies roughly " + qt_bp + " on the 10Y term premium.",
        model=True)

    debt_aux = detail_rows([
        ("公眾持有債務", "Debt held by the public", zh_usd(debt.get("held_public")) if numeric(debt.get("held_public")) is not None else "資料尚未取得",
         "$" + amount(debt.get("held_public"), 1e12, "T") if numeric(debt.get("held_public")) is not None else "Data unavailable"),
        ("政府內部持有債務", "Intragovernmental holdings", zh_usd(debt.get("intragov")) if numeric(debt.get("intragov")) is not None else "資料尚未取得",
         "$" + amount(debt.get("intragov"), 1e12, "T") if numeric(debt.get("intragov")) is not None else "Data unavailable"),
    ])
    debt_card = indicator_card(
        "美國聯邦債務", "U.S. federal debt", "公眾持有債務＋政府內部持有債務", "Debt held by the public + intragovernmental holdings",
        zh_usd(debt.get("total")) if numeric(debt.get("total")) is not None else "資料尚未取得",
        "$" + amount(debt.get("total"), 1e12, "T") if numeric(debt.get("total")) is not None else "Data unavailable",
        "資料日：" + debt_date, "Data date: " + debt_date,
        "neutral", "債務結構觀察", "Debt-structure watch",
        "公眾持有債務需由市場、銀行、基金、海外投資人及聯準會等持有；政府內部持有則主要是政府信託基金之間的債權。",
        "Debt held by the public is held by markets, banks, funds, foreign investors and the Fed; intragovernmental holdings are mainly claims among government trust funds.",
        "公眾持有：" + zh_usd(debt.get("held_public")) + "；政府內部：" + zh_usd(debt.get("intragov")) + "；資料日：" + debt_date + "。來源欄位為Fiscal Data debt_to_penny的tot_pub_debt_out_amt、debt_held_public_amt與intragov_hold_amt。",
        "Held by public: $" + amount(debt.get("held_public"), 1e12, "T") + "; intragovernmental: $" + amount(debt.get("intragov"), 1e12, "T") + "; data date: " + debt_date + ". Source fields: Fiscal Data debt_to_penny.",
        extra_html=debt_aux, wide=True)

    interest_aux = detail_rows([
        ("平均利率", "Average rate", percent(interest.get("avg_rate_pct")) if numeric(interest.get("avg_rate_pct")) is not None else "資料尚未取得",
         percent(interest.get("avg_rate_pct")) if numeric(interest.get("avg_rate_pct")) is not None else "Data unavailable"),
        ("依總債務×平均利率年化粗估", "Annualized estimate: total debt × average rate",
         zh_usd(interest.get("annualized_cost_estimate")) if numeric(interest.get("annualized_cost_estimate")) is not None else "資料尚未取得",
         "$" + amount(interest.get("annualized_cost_estimate"), 1e12, "T") if numeric(interest.get("annualized_cost_estimate")) is not None else "Data unavailable"),
    ])
    fiscal_cost_chart = fiscal_chart("fiscalCostTrend", [
        ("avg_rate", "平均利率", "Average rate", "percent"),
        ("annualized_cost", "年化粗估", "Annualized estimate", "money"),
        ("gross_interest", "國債毛利息", "Gross debt interest", "money"),
    ])
    gross_interest_history = fiscal_history.get("gross_interest") or []
    gross_interest_change = (_series_change(gross_interest_history, 1)
                             if len(gross_interest_history) >= 2 else None)
    interest_card = indicator_card(
        "聯邦政府利息支出", "Federal interest expense", "再融資成本", "Refinancing cost",
        ("FY" + fiscal_year + "累計 " + zh_usd(interest.get("gross_fytd"))) if numeric(interest.get("gross_fytd")) is not None else "資料尚未取得",
        ("FY" + fiscal_year + " YTD $" + amount(interest.get("gross_fytd"), 1e12, "T")) if numeric(interest.get("gross_fytd")) is not None else "Data unavailable",
        ("較前期公布 " + zh_usd(gross_interest_change, True) if numeric(gross_interest_change) is not None else "前期公布資料尚未取得"),
        ("vs prior release " + signed(gross_interest_change, 1e12, "T") if numeric(gross_interest_change) is not None else "Prior release unavailable"),
        "neutral", "需追蹤再融資壓力", "Refinancing pressure watch",
        "利率維持高檔越久，舊債到期後需以較高利率再融資，政府利息支出便可能繼續增加。",
        "The longer rates stay high, the more maturing debt may refinance at higher coupons, potentially raising government interest costs.",
        "FY" + fiscal_year + "累計毛利息是同財政年截至目前的實際累計，不是官方全年預估。年化粗估是依總債務與平均利率計算，不能用Fed利率直接乘總債務；兩種口徑分開標示。資料日：" + interest_date + "。",
        "FY" + fiscal_year + " gross interest is fiscal-year-to-date actual data, not an official full-year forecast. The annualized figure is a separate total-debt-times-average-rate estimate. Data date: " + interest_date + ".",
        extra_html=interest_aux, wide=True)

    share_chart = fiscal_chart("fiscalShareTrend", [
        ("gross_interest", "國債毛利息", "Gross debt interest", "money"),
        ("revenue", "聯邦收入", "Federal receipts", "money"),
        ("interest_share", "利息／收入", "Interest / receipts", "percent"),
    ])
    interest_share_history = fiscal_history.get("interest_share") or []
    interest_share_change = (_series_change(interest_share_history, 1)
                             if len(interest_share_history) >= 2 else None)
    share_card = indicator_card(
        "國債利息／聯邦收入", "Debt interest / federal receipts", "收入中用於支付毛利息的比例", "Share of receipts used for gross interest",
        percent(interest_share) if numeric(interest_share) is not None else "資料尚未取得",
        percent(interest_share) if numeric(interest_share) is not None else "Data unavailable",
        ("較前期公布 " + signed(interest_share_change, 1, " 個百分點") if numeric(interest_share_change) is not None else "前期公布資料尚未取得"),
        ("vs prior release " + signed(interest_share_change, 1, " pp") if numeric(interest_share_change) is not None else "Prior release unavailable"),
        share_kind, share_dir_zh, share_dir_en,
        (("代表聯邦政府每收到100美元，約有%.1f美元需用來支付毛利息。" % interest_share)
         if numeric(interest_share) is not None else "此比率衡量聯邦收入被毛利息支出占用的程度。"),
        (("About $%.1f of every $100 in federal receipts is used for gross interest." % interest_share)
         if numeric(interest_share) is not None else "This ratio measures how much of federal receipts is consumed by gross interest."),
        "公式：" + zh_usd(interest.get("gross_fytd")) + " ÷ " + zh_usd(interest.get("revenue_fytd")) + " ≈ " + percent(interest_share) + "。這是同期毛利息，不是扣除政府利息收入後的淨利息；折線圖以每月已公布的本財年累計資料呈現。",
        "Formula: $" + amount(interest.get("gross_fytd"), 1e12, "T") + " / $" + amount(interest.get("revenue_fytd"), 1e12, "T") + " ≈ " + percent(interest_share) + ". This is gross, not net, interest; the chart uses each released fiscal-year-to-date monthly observation.",
        extra_html="")

    debt_gdp_aux = detail_rows([
        ("名目 GDP", "Nominal GDP", zh_usd(numeric(nominal_gdp.get("value")) * 1e9) if numeric(nominal_gdp.get("value")) is not None else "資料尚未取得",
         "$" + amount(numeric(nominal_gdp.get("value")) * 1e9, 1e12, "T") if numeric(nominal_gdp.get("value")) is not None else "Data unavailable"),
    ])
    debt_gdp_chart = fiscal_chart("debtGdpTrend", [
        ("debt_gdp", "債務／GDP", "Debt / GDP", "percent"),
        ("nominal_gdp", "名目 GDP", "Nominal GDP", "money"),
    ])
    debt_gdp_card = indicator_card(
        "聯邦債務／GDP", "Federal debt / GDP", "債務相對經濟規模", "Debt relative to economic capacity",
        percent(debt_gdp.get("value")) if numeric(debt_gdp.get("value")) is not None else "資料尚未取得",
        percent(debt_gdp.get("value")) if numeric(debt_gdp.get("value")) is not None else "Data unavailable",
        "近1年 " + signed(debt_gdp_change, 1, "%") if numeric(debt_gdp_change) is not None else "1年比較資料尚未取得",
        "1y " + signed(debt_gdp_change, 1, "%") if numeric(debt_gdp_change) is not None else "1-year comparison unavailable",
        debt_gdp_kind, debt_gdp_dir_zh, debt_gdp_dir_en,
        "債務／GDP用經濟規模檢視債務承受能力。比率上升表示債務增速快於名目經濟；下降則相反。",
        "Debt/GDP compares debt with the economy's scale. A rising ratio means debt is growing faster than nominal output; a decline means the reverse.",
        "資料季：" + gdp_date + "。名目GDP取FRED／BEA GDP季資料；這是長期財政比率，不是實質GDP年化季增率，也不是短線買賣訊號。",
        "Data quarter: " + gdp_date + ". Nominal GDP uses FRED/BEA quarterly GDP data; this is a long-run fiscal ratio, not annualized real-GDP growth or a short-term trading signal.",
        extra_html=debt_gdp_aux)

    liquidity_summary_zh = (("財政部現金下降正在釋放資金" if numeric(tga_change) is not None and tga_change < 0 else
                             "財政部現金上升正在吸收資金" if numeric(tga_change) is not None and tga_change > 0 else
                             "財政部現金近4週方向不明") + "；" +
                            ("隔夜逆回購已處低位，未來緩衝能力有限。" if rrp_low else
                             "隔夜逆回購下降正釋放緩衝。" if numeric(rrp_change) is not None and rrp_change < 0 else
                             "隔夜逆回購上升正吸收更多現金。" if numeric(rrp_change) is not None and rrp_change > 0 else
                             "隔夜逆回購方向需要觀察。"))
    liquidity_summary_en = (("TGA is releasing cash" if numeric(tga_change) is not None and tga_change < 0 else
                             "TGA is absorbing cash" if numeric(tga_change) is not None and tga_change > 0 else
                             "TGA direction is unclear") + "; " +
                            ("ON RRP is already low, leaving limited future buffer." if rrp_low else
                             "falling ON RRP is releasing a buffer." if numeric(rrp_change) is not None and rrp_change < 0 else
                             "rising ON RRP is absorbing more cash." if numeric(rrp_change) is not None and rrp_change > 0 else
                             "ON RRP direction needs monitoring."))
    balance_summary_zh = ("持有證券近4週下降，目前仍屬縮表方向。" if numeric(holdings_4w) is not None and holdings_4w < -5000 else
                          "持有證券近4週增加，資產負債表呈擴張方向，但不自動等於QE。" if numeric(holdings_4w) is not None and holdings_4w > 5000 else
                          "持有證券近4週大致持平，目前需繼續觀察。")
    balance_summary_en = ("Fed securities declined over four weeks, indicating continued balance-sheet contraction." if numeric(holdings_4w) is not None and holdings_4w < -5000 else
                          "Fed securities rose over four weeks, indicating expansion, though this alone is not QE." if numeric(holdings_4w) is not None and holdings_4w > 5000 else
                          "Fed securities were broadly stable over four weeks and remain on watch.")
    fiscal_summary_zh = (("毛利息占同期收入%.1f%%" % interest_share)
                         if numeric(interest_share) is not None else
                         "利息占收入比率尚未取得") + "；本財年已公布的利率、利息、收入與GDP序列可切換查看。"
    fiscal_summary_en = (("Gross interest equals %.1f%% of same-period receipts" % interest_share)
                         if numeric(interest_share) is not None else
                         "The interest-to-receipts ratio is unavailable") + "; released fiscal-year rate, interest, receipts and GDP series are available in the charts."

    detail_sections = (
        '<div class="policy-indicator-board">'
        + indicator_section("02", "資金價格", "Price of money",
                            "利率是美元資金成本與股票估值的起點。",
                            "Rates anchor dollar funding costs and equity valuation.",
                            policy_read_zh + " 快取未儲存前次變動，因此方向標示需要觀察。",
                            policy_read_en + " The prior move is not stored, so direction remains on watch.", [policy_card])
        + indicator_section("03", "短期美元流動性", "Short-term dollar liquidity",
                            "觀察資金是流入市場，還是停留在聯準會與財政部帳戶。",
                            "Tracks whether cash is reaching markets or remaining at the Fed and Treasury.",
                            liquidity_summary_zh, liquidity_summary_en, [rrp_card, tga_card])
        + indicator_section("04", "國債供給與聯準會資產負債表", "Treasury supply & Fed balance sheet",
                            "區分已發生的資產負債表變化、國債供給與情境模型。",
                            "Separates observed balance-sheet changes, Treasury supply and scenario estimates.",
                            balance_summary_zh, balance_summary_en,
                            [securities_card, auction_card, gdp_card, qt_card, debt_card])
        + indicator_section("05", "財政承受力", "Fiscal capacity",
                            "衡量美國政府收入是否足以承擔不斷增加的利息成本。",
                            "Assesses whether federal receipts can absorb rising interest costs.",
                            fiscal_summary_zh, fiscal_summary_en,
                            [interest_card, share_card, debt_gdp_card])
        + '</div>')

    def metric_card(key, n, zh, en, code, item, change, read_zh, read_en, source_unit="million"):
        raw_value = item.get("value")
        # 缺值要能安全顯示；英文卡沿用 B/T，中文卡固定只用兆／億美元。
        try:
            raw_number = float(raw_value)
            value_million = raw_number * 1000 if source_unit == "billion" else raw_number
            zh_value = zh_usd_millions(value_million)
            if abs(value_million) >= 1e6:
                en_number = ("%.2f" % (value_million / 1e6)).rstrip("0").rstrip(".")
                en_value = "$" + en_number + "T"
            else:
                en_number = ("%.2f" % (value_million / 1000)).rstrip("0").rstrip(".")
                en_value = "$" + en_number + "B"
        except (TypeError, ValueError):
            zh_value = en_value = "—"
        change_million = (float(change) * 1000 if source_unit == "billion" and isinstance(change, (int, float)) else change)
        return ('<article class="liquidity-metric" data-metric="%s"><div class="liquidity-metric-top"><span>%s</span><code>%s</code></div>'
                '<b>%s</b><small>%s</small><p>%s</p></article>' % (
                    key, bi(str(n) + "　" + zh, str(n) + "  " + en), code,
                    bi(zh_value, en_value),
                    bi("近4週 " + zh_usd_millions(change_million, True),
                       "4w " + signed(change, 1000 if source_unit == "million" else 1, "B")),
                    bi(read_zh, read_en)))


    margin_debt_html = _finra_margin_fold_html(margin_debt)

    liquidity_dashboard = (
        '<div class="liquidity-dashboard"><div class="liquidity-hero"><div><small>'
        + bi("股市實際面對的美元流動性", "Dollar liquidity facing risk assets")
        + '</small><h3>' + bi(zh_usd_millions(net_liquidity.get("value")),
                              "$" + amount(net_liquidity.get("value"), 1e6, "T"))
        + '</h3></div><span class="liquidity-delta">'
        + bi("近4週 " + zh_usd_millions(net_liquidity.get("change_4w"), True),
             "4w " + signed(net_liquidity.get("change_4w"), 1000, "B"))
        + '</span></div><div class="liquidity-metrics">'
        + metric_card("total_assets", 1, "Fed 總資產", "Fed total assets", "WALCL", assets,
                      assets.get("change_4w"), "確認整體資產負債表最後是擴大或縮小。",
                      "Confirms whether the overall balance sheet ultimately expanded or contracted.")
        + metric_card("tga", 2, "財政部現金 TGA", "Treasury cash TGA", "WDTGAL", tga,
                      tga.get("change_4w"), "TGA 上升通常從市場吸錢；下降通常向市場放錢。",
                      "A rising TGA usually drains cash; a falling TGA usually releases it.")
        + metric_card("on_rrp", 3, "隔夜逆回購", "Overnight reverse repo", "RRPONTSYD", rrp,
                      rrp.get("change_20"), "隔夜逆回購下降通常釋放緩衝；上升代表更多現金停放聯準會。",
                      "A falling reverse repo usually releases a buffer; a rise parks more cash at the Fed.", "billion")
        + metric_card("securities", 4, "Fed 持有證券", "Fed securities", "WSHOSHO", securities,
                      securities.get("change_4w"), "國債、MBS 與 Agency securities 合計；直接判斷 QT 本身。",
                      "Treasuries, MBS and agency securities combined; the direct QT gauge.")
        + metric_card("bank_reserves", 5, "銀行準備金", "Bank reserves", "WRESBAL", reserves,
                      reserves.get("change_4w"), "最後確認銀行體系真正還剩多少流動性。",
                      "The final check on liquidity actually left in the banking system.")
        + '</div></div>')
    liquidity_chart = (
        '<details class="fed-policy-fold liquidity-fold"><summary>'
        + bi("流動性走勢<small>淨流動性・點擊展開</small>",
             "Liquidity trend<small>Net liquidity · tap to expand</small>")
        + '</summary><div class="liquidity-chart-wrap"><div class="liquidity-chart-head"><div><h3>'
        + bi("流動性走勢", "Liquidity trend")
        + ' <span class="liquidity-chart-formula">' + bi("（淨流動性＝Fed 總資產 − 財政部現金 − 隔夜逆回購）",
                                                            "(Net liquidity = Fed total assets − Treasury cash − overnight reverse repo)") + '</span>'
        + ' <small class="liquidity-fred-codes"><code>WALCL</code> − <code>WDTGAL</code> − <code>RRPONTSYD</code></small>'
        + '</h3><p>' + bi("只畫淨流動性；期間可切 3 個月～3 年，縱軸為兆／億美元", "Net liquidity only; switch 3 months to 3 years; y-axis uses USD")
        + '</p></div></div><div class="liquidity-periods">'
        + '<button data-liquidity-days="92">' + bi("3個月", "3M") + '</button>'
        + '<button data-liquidity-days="183">' + bi("6個月", "6M") + '</button>'
        + '<button data-liquidity-days="365">' + bi("1年", "1Y") + '</button>'
        + '<button class="on" data-liquidity-days="1096">' + bi("3年", "3Y") + '</button>'
        + '</div><div id="liquidityChart" data-series="' + chart_data + '"></div><p class="liquidity-formula-note">'
        + bi("淨流動性是常用市場代理值，不是聯準會官方會計項目；不含其他 Fed 負債，不應單獨當作買賣訊號。",
             "Net liquidity is a market proxy, not an official Fed accounting line; it excludes other Fed liabilities and is not a standalone trading signal.")
        + '</p></div></details>')
    return (
        '<section class="fed-policy-panel"><div class="fed-policy-head"><div><h2><span class="q-zh">聯準會與財政部・流動性</span><span class="q-en" style="display:none">Fed, Treasury &amp; liquidity</span></h2>'
        '<p><span class="q-zh">美股首頁的流動性島嶼。點開可看淨流動性走勢；政策與財政詳細數據另外收合。</span><span class="q-en" style="display:none">The US-home liquidity island. Expand for the net-liquidity trend; policy and fiscal detail stay folded.</span></p></div><div class="fed-policy-status">'
        + status("利率", "Rates", str(dff.get("date") or ""), expected_lag=1, publish_hour=10)
        + status("資產負債表", "Balance sheet", str(assets.get("date") or ""), True)
        + status("財政部", "Treasury", str(tga.get("date") or ""), expected_lag=1, publish_hour=16) + '</div></div>'
        + liquidity_dashboard + _funding_panel_html(data.get("funding") or {})
        + _leverage_module().render_panel(data.get("leverage_watch") or {}) + margin_debt_html + liquidity_chart
        + '<details class="fed-policy-fold policy-detail-fold"><summary>'
        + bi("政策與財政詳細數據<small>點擊展開</small>",
             "Policy and fiscal detail<small>Tap to expand</small>")
        + '</summary>' + detail_sections + '</details>'
        + '<div class="policy-board-meta"><p class="policy-board-limit">'
        + bi("資料截至 " + as_of + "。不同指標的時間尺度不同，任何單一數字都不能預測股市；只有官方明確啟動淨資產購買計畫才標示為QE。",
             "Data as of " + as_of + ". These indicators operate on different horizons and none can forecast stocks alone. QE is shown only for an officially announced net asset-purchase programme.")
        + '</p><div class="fed-source"><a class="q-zh" href="/article/how-fed-liquidity-debt-and-rates-affect-us-stocks">完整解讀</a><a class="q-en" style="display:none" href="/en/article/how-fed-liquidity-debt-and-rates-affect-us-stocks">Full guide</a> · <a href="https://fred.stlouisfed.org/" target="_blank" rel="noopener">Fed / FRED</a> · <a href="https://fiscaldata.treasury.gov/" target="_blank" rel="noopener">Treasury</a> · <a href="https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm" target="_blank" rel="noopener">FOMC</a> · <a href="https://www.finra.org/rules-guidance/key-topics/margin-accounts/margin-statistics" target="_blank" rel="noopener">FINRA Margin Statistics</a></div></div></section>')


def _update_note_html():
    """首頁的資料日期、實際完成時間與下次排程。只讀快取，不連網。

    排程從 17:00 ET 開始，來源還沒有當日 K 線就每 20 分鐘重試，因此不預告
    一個假的「完成區間」；改為顯示上次真正完成的美東時間。
    """
    try:
        nxt = _next_update_utc()
    except Exception:
        return ""
    as_of = _home_screen_target_date() or ""
    completed_session = str(SCHED_STATE.get("completed_session") or "")
    completed_at = str(SCHED_STATE.get("completed_at_et") or "")
    completed_zh = ("　·　當日更新完成 <b>%s</b>（美東時間）" % completed_at
                    if completed_at and completed_session == as_of else "")
    completed_en = ("　·　daily update completed <b>%s</b>" % completed_at
                    if completed_at and completed_session == as_of else "")
    et_start = nxt - timedelta(hours=_et_offset_hours(nxt))
    zh = ("資料日期 <b>%s</b>%s　·　下次於美東 <b>%s</b> 開始檢查"
          % (as_of.replace("-", "/") or "—", completed_zh,
             et_start.strftime("%m/%d %H:%M")))
    en = ("Data as of <b>%s</b>%s　·　next check starts <b>%s ET</b>"
          % (as_of or "—", completed_en, et_start.strftime("%m/%d %H:%M")))
    tip_zh = "美股 16:00 收盤後，自 17:00 ET 起每 %d 分鐘檢查，直到成功更新當日收盤價。" % UPDATE_RETRY_MINUTES
    tip_en = ("After the 16:00 ET close, we check every %d minutes from 17:00 ET "
              "until that session's closing prices are updated." % UPDATE_RETRY_MINUTES)
    health = _data_health_snapshot()
    health_zh = ("✓ 核心資料與排程正常" if health["status"] == "ok" else
                 "⚠ 資料更新中／落後：" + "、".join(health["warnings_zh"]))
    health_en = ("✓ Core data and schedules are healthy" if health["status"] == "ok" else
                 "⚠ Updating or delayed: " + ", ".join(health["warnings_en"]))
    health_cls = "health-ok" if health["status"] == "ok" else "health-stale"
    return ('<div class="updnote">'
            '<span class="q-zh">' + zh + '<small>' + tip_zh + '</small><span class="data-health-line ' + health_cls + '">' + health_zh + '</span></span>'
            '<span class="q-en" style="display:none">' + en
            + '<small>' + tip_en + '</small><span class="data-health-line ' + health_cls + '">' + health_en + '</span></span></div>')


def _phase_banner_html():
    """首頁的「今日市場」。**只讀快取**，讀不到就回空字串。

    ⚠️ 寧可少一塊，也不要顯示「無法判斷」—— 那看起來像壞掉。
    """
    import html as _h
    phase, do, date, breadth = market_phase_cached()
    ui = PHASE_UI.get(phase)
    if not ui:
        return ""
    b = ("%.0f%%" % breadth) if breadth is not None else "—"
    stage = LIFECYCLE_STAGE.get(phase)
    stage_html = ""
    if stage:
        stage_html = (
            '<span class="mk-stage q-zh">第 ' + str(stage) + ' / 4 階段</span>'
            '<span class="mk-stage q-en" style="display:none">Stage ' + str(stage) + ' of 4</span>')
    zh_rule = {
        "tailwind": "5日線與10日線可互換，但兩者都高於20日線，且20日線高於60日線、60日線高於120日線",
        "transition": "均線非多頭排列，至少兩條短期均線與60日線乖離小於5%並持續三日，且60日線高於120日線",
        "riskoff": "收盤價連續三日低於120日線3%以上",
        "recovery_confirmed": "120日線高於20日線或60日線後啟動觀察，接著收盤價連續三日站上120日線4%以上",
    }.get(phase, "")
    en_rule = {
        "tailwind": "the 5-day and 10-day MAs may swap order, but both stay above 20MA, with 20MA above 60MA and 60MA above 120MA",
        "transition": "MAs are not bullish, at least two short MAs stay within 5% of the 60-day MA for three sessions, and the 60-day MA remains above the 120-day MA",
        "riskoff": "the close stays more than 3% below the 120-day MA for three sessions",
        "recovery_confirmed": "observation starts after 120MA rises above 20MA or 60MA, followed by three closes more than 4% above 120MA",
    }.get(phase, "")
    return (
        '<details class="mk-box">'
        '<summary>'
        '<span class="mk-dot">' + ui["dot"] + '</span>'
        '<span class="mk-main">'
        '<b class="q-zh">' + _h.escape(ui["zh"]) + '</b>'
        '<b class="q-en" style="display:none">' + _h.escape(ui["en"]) + '</b>'
        '<span class="mk-do q-zh">' + _h.escape(do) + '</span>'
        '<span class="mk-do q-en" style="display:none">'
        + _h.escape(ui["en_do"] +
        (" (No condition matched; keeping the prior state.)" if "不合條件" in do else "")) + '</span>'
        '</span>'
        + stage_html +
        '<span class="mk-num">' + _h.escape(date) + '</span>'
        '</summary>'
        '<div class="mk-body">'
        + _lifecycle_html(phase) +
        '<div class="life-intro">'
        '<span class="q-zh"><b>怎麼閱讀：</b>大盤階段依收盤價、5／10／20／60／120日均線排列與乖離整理成五個位置。'
        '它不是下一站預測；階段可能跳過、退回，沒有新條件成立時會延續最近已確認階段。<br><br>'
        '目前屬於<b>' + _h.escape(ui["zh"])
        + '</b>；判定條件是：' + _h.escape(zh_rule) + '。<br><br>'
        '均線排列描述已發生的趨勢，乖離只表示收盤價離均線多遠，不能據此預測下一日漲跌。</span>'
        '<span class="q-en" style="display:none"><b>How to read it:</b> The market lifecycle '
        'uses the close and the 5/10/20/60/120-day MA alignment and distance to organize the market into five positions. '
        'It is not a forecast; stages can be skipped or reversed, and the latest confirmed stage remains until another condition is met.<br><br>The market is in '
        '<b>' + _h.escape(ui["en"]) + '</b>; this state is defined when '
        + _h.escape(en_rule) + '.<br><br>MA alignment describes an observed trend, while distance only shows how far the close sits from an MA; neither predicts the next session.</span>'
        '</div></div></details>')


def _complete_close_sample_copy(base20, base60):
    """Homepage universe copy: U.S. top 300 is the advancer denominator."""
    try:
        n20 = int(base20 or 0)
    except (TypeError, ValueError):
        n20 = 0
    try:
        n60 = int(base60 or 0)
    except (TypeError, ValueError):
        n60 = 0
    n = n20 or n60
    pool_zh = "股票池是美股市值前 300"
    pool_en = "The pool is the U.S. top 300 by market cap"
    miss_zh = "停牌或歷史不足才會少於 300"
    miss_en = "halts or short history can leave N slightly under 300"
    if n20 and n60 and n20 != n60:
        zh = ("%s；20 日分母 %d、60 日分母 %d（%s）"
              % (pool_zh, n20, n60, miss_zh))
        en = ("%s; the 20-session denominator is %d and the 60-session "
              "denominator is %d (%s)" % (pool_en, n20, n60, miss_en))
    elif n and n < 300:
        zh = "%s；上漲家數分母目前為 %d（%s）" % (pool_zh, n, miss_zh)
        en = ("%s; the advancer denominator is currently %d (%s)"
              % (pool_en, n, miss_en))
    else:
        zh = pool_zh + "；上漲家數分母就是這個 300"
        en = pool_en + "; the advancer denominator is this 300"
    return zh, en


def _home_market_dashboard_html():
    """首頁首屏：近期選股結果、今日市場寬度與納斯達克相對期間中位數。"""
    import html as _h
    counts = _load_cache(MARKET_COUNT_CACHE, None) or {}
    recent = (counts.get("recent_returns") or {}).get("rows") or []
    by_day = {int(r.get("days", 0)): r for r in recent}
    r20, r60 = by_day.get(20, {}), by_day.get(60, {})
    win20 = float(r20.get("win_pct") or 0)
    med20 = float(r20.get("median_return") or 0)
    med60 = float(r60.get("median_return") or 0)
    snap = get_ma_breadth_snapshot() or {}
    long_rows = [r for r in snap.get("rows", []) if int(r.get("period") or 0) in (150, 200)]
    long_breadth = (sum(float(r.get("pct") or 0) for r in long_rows) / len(long_rows)
                    if long_rows else None)
    if not r20:
        zh_badge, en_badge = "資料整理中", "Updating"
        zh, en = "近期選股資料正在更新。", "Recent stock-selection data is updating."
        sample_zh, sample_en = "", ""
    else:
        zh_badge = "20日中位報酬為正" if med20 >= 0 else "20日中位報酬為負"
        en_badge = "20-session median is positive" if med20 >= 0 else "20-session median is negative"
        sample_zh, sample_en = _complete_close_sample_copy(r20.get("base"), r60.get("base"))
        zh = "過去 20 個交易日，市值前 300 檔中位報酬 %+.2f%%，上漲家數 %.1f%%。" % (med20, win20)
        en = ("Over the past 20 sessions, the top-300 median return was "
              "%+.2f%% and %.1f%% advanced." % (med20, win20))

    def ret_row(days):
        r = by_day.get(days)
        if not r: return ""
        med = float(r.get("median_return") or 0); sign = "+" if med >= 0 else ""
        color = "#278153" if med >= 0 else "#c84335"
        med_cell = (
            '<span class="market-return-med-item">'
            '<small><span class="q-zh">中位報酬</span>'
            '<span class="q-en" style="display:none">Median return</span></small>'
            '<b style="color:%s">%s%.2f%%</b></span>' % (color, sign, med))
        if isinstance(r.get("mean_return"), (int, float)):
            mean = float(r["mean_return"])
            mean_sign = "+" if mean >= 0 else ""
            mean_color = "#278153" if mean >= 0 else "#c84335"
            med_cell += (
                '<span class="market-return-med-item">'
                '<small><span class="q-zh">平均報酬</span>'
                '<span class="q-en" style="display:none">Mean return</span></small>'
                '<b style="color:%s">%s%.2f%%</b></span>'
                % (mean_color, mean_sign, mean))
        quartiles = ""
        if isinstance(r.get("q1_return"), (int, float)) and isinstance(r.get("q3_return"), (int, float)):
            q1, q3 = float(r["q1_return"]), float(r["q3_return"])
            quartiles = ('<div class="market-return-quartiles"><em><span class="q-zh">報酬四分位區間</span><span class="q-en" style="display:none">Return quartile ranges</span></em>'
                         '<span class="market-return-quartile"><b>Q1</b><i>≤ %+.2f%%</i></span>'
                         '<span class="market-return-quartile"><b>Q2</b><i>%+.2f%%～%+.2f%%</i></span>'
                         '<span class="market-return-quartile"><b>Q3</b><i>%+.2f%%～%+.2f%%</i></span>'
                         '<span class="market-return-quartile"><b>Q4</b><i>≥ %+.2f%%</i></span></div>' % (q1, q1, med, med, q3, q3))
        stddev = ""
        if isinstance(r.get("std_return"), (int, float)):
            std = float(r["std_return"])
            std_tip_zh = "把 300 檔的報酬攤開，看大家離「平均那檔」有多遠。數字愈大，檔與檔之間愈不齊。"
            std_tip_en = ("Spread the 300 stocks' returns and see how far each is from "
                          "the average name. A larger number means names are less aligned.")
            stddev = (
                '<div class="market-return-stddev" tabindex="0" title="%s" aria-label="%s">'
                '<em><span class="q-zh">報酬標準差</span><span class="q-en" style="display:none">Return standard deviation</span></em>'
                '<b>σ %.2f%%</b><small><span class="q-zh">個股報酬離散程度</span><span class="q-en" style="display:none">Dispersion of stock returns</span></small>'
                '<i class="market-return-tip"><span class="q-zh">%s</span>'
                '<span class="q-en" style="display:none">%s</span></i></div>'
                % (std_tip_zh, std_tip_zh, std, std_tip_zh, std_tip_en))
        moments = ""
        if (isinstance(r.get("iqr_return"), (int, float))
                and isinstance(r.get("skew_return"), (int, float))
                and isinstance(r.get("kurt_return"), (int, float))):
            iqr = float(r["iqr_return"])
            skew = float(r["skew_return"])
            skew_zh, skew_en = _skew_reading(skew)
            skew_sign = "+" if skew >= 0 else ""
            moments = (
                ('<div class="market-return-moments">'
                 '<span class="market-return-moment" tabindex="0">'
                 '<em><span class="q-zh">IQR</span><span class="q-en" style="display:none">IQR</span>'
                 '<small><span class="q-zh">一般波動</span><span class="q-en" style="display:none">Typical range</span></small></em>'
                 '<b>%.2f%%</b>'
                 '<i class="market-return-tip"><span class="q-zh">IQR：中間 50%% 個股的報酬寬度（Q3−Q1），代表一般波動。</span>'
                 '<span class="q-en" style="display:none">IQR: width of the middle 50%% of stock returns (Q3−Q1); typical dispersion.</span></i></span>'
                 % iqr)
                + _kurtosis_moment_html(r)
                + ('<span class="market-return-moment" tabindex="0">'
                   '<em><span class="q-zh">偏態</span><span class="q-en" style="display:none">Skewness</span>'
                   '<small>Skewness</small></em>'
                   '<b>%s%.2f</b><u><span class="q-zh">%s</span><span class="q-en" style="display:none">%s</span></u>'
                   '<i class="market-return-tip"><span class="q-zh">偏態：極端行情比較偏向暴漲還是暴跌？</span>'
                   '<span class="q-en" style="display:none">Skewness: do extremes lean toward sharp rallies or sharp selloffs?</span></i></span>'
                   '</div>' % (skew_sign, skew, skew_zh, skew_en))
            )
        return ('<article class="market-return-card"><header><span class="q-zh">過去 %d 個交易日</span><span class="q-en" style="display:none">Past %d sessions</span></header>' % (days, days)
                + '<div class="market-return-stats"><div class="market-return-participation"><small><span class="q-zh">上漲家數</span><span class="q-en" style="display:none">Advancers</span></small><div class="market-return-count"><b>%s</b><span>/ %s <span class="q-zh">檔</span><span class="q-en" style="display:none">stocks</span></span></div><strong class="market-return-rate">%.1f%%</strong></div>' % (r.get("winners",0),r.get("base",0),float(r.get("win_pct") or 0))
                + '<div class="market-return-med">%s</div></div>%s%s%s</article>' % (med_cell,quartiles,stddev,moments))
    breadth_rows = ""
    labels = {50:("季線（50MA）","50MA"),150:("半年線（150MA）","150MA"),200:("年線（200MA）","200MA")}
    for r in snap.get("rows", []):
        p=int(r.get("period") or 0)
        if p not in labels or r.get("pct") is None: continue
        above=float(r["pct"]); below=max(0,100-above); zh_l,en_l=labels[p]
        breadth_rows += ('<div class="breadth-row"><b><span class="q-zh">%s</span><span class="q-en" style="display:none">%s</span></b>' % (zh_l,en_l)
                         + '<div class="breadth-bar"><span class="breadth-above" style="width:%.1f%%"></span><span class="breadth-below" style="width:%.1f%%"></span></div><span class="breadth-num"><span class="up">%.1f%%</span> ｜ <span class="down">%.1f%%</span></span></div>' % (above,below,above,below))
    idx = _load_cache("nasdaq_index.json", None) or {}
    series = [[str(k),round(float(v),2)] for k,v in sorted(idx.items()) if v is not None][-MARKET_INDEX_KEEP:]
    encoded = _h.escape(json.dumps(series,separators=(",",":")),quote=True)
    as_of = (counts.get("recent_returns") or {}).get("as_of") or snap.get("date") or "—"
    return ('<section class="market-now"><div class="market-now-hero"><div class="market-now-title"><h1><span class="q-zh">納斯達克</span><span class="q-en" style="display:none">Nasdaq</span></h1>'
            '<span class="market-now-badge"><span class="q-zh">'+zh_badge+'</span><span class="q-en" style="display:none">'+en_badge+'</span></span></div>'
            '<p class="market-now-read"><span class="q-zh">'+zh+'資料截至 '+_h.escape(str(as_of))+'。</span>'
            '<span class="q-en" style="display:none">'+en+' Data as of '+_h.escape(str(as_of))+'.</span></p>'
            '<p class="market-home-links"><a class="market-guide-link" href="/article/us-recent-stock-selection-market-guide"><span class="q-zh">怎麼讀這些數字</span><span class="q-en" style="display:none">How to read these numbers</span></a></p></div>'
            '<div class="market-now-grid"><div class="market-data-card market-returns-card"><h2><span class="q-zh">近期選股環境（回顧）</span><span class="q-en" style="display:none">Recent selection environment</span></h2><div class="market-return-grid">'+ret_row(20)+ret_row(60)+'</div>'
            + (('<p class="market-return-sample"><span class="q-zh">'+sample_zh+'。</span><span class="q-en" style="display:none">'+sample_en+'.</span></p>') if sample_zh else '')
            + '</div>'
            '<div class="market-data-card market-breadth-card"><h2><span class="q-zh">市場寬度</span><span class="q-en" style="display:none">Market breadth</span></h2><div class="breadth-grid">'+breadth_rows+'</div><div class="breadth-legend"><span><i style="background:#278153"></i><span class="q-zh">站上均線</span><span class="q-en" style="display:none">Above MA</span></span><span><i style="background:#c84335"></i><span class="q-zh">跌破均線</span><span class="q-en" style="display:none">Below MA</span></span></div></div></div>'
            '<div class="market-data-card market-chart-card"><div class="market-chart-head"><h2><span class="q-zh">納斯達克大盤</span><span class="q-en" style="display:none">Nasdaq Composite</span></h2><div class="market-periods"><button class="on" data-days="756"><span class="q-zh">3年</span><span class="q-en" style="display:none">3Y</span></button><button data-days="252"><span class="q-zh">1年</span><span class="q-en" style="display:none">1Y</span></button><button data-days="126"><span class="q-zh">6個月</span><span class="q-en" style="display:none">6M</span></button><button data-days="63"><span class="q-zh">3個月</span><span class="q-en" style="display:none">3M</span></button></div></div><div id="homeIndexChart" data-series="'+encoded+'"></div><div class="market-chart-note"><span class="q-zh">縱軸0%＝所選期間收盤中位數；只描述相對位置，不預測未來。</span><span class="q-en" style="display:none">0% is the selected period’s median close; this describes position, not the future.</span></div></div></section>')


def _lifecycle_html(phase):
    """首頁四階段市場地圖；中英文同時渲染，交由既有語言切換顯示。"""
    import html as _h

    def one(lang):
        rows = []
        for no, (key, zh, zh_hint, en, en_hint) in enumerate(MARKET_LIFECYCLE, 1):
            name, hint = (zh, zh_hint) if lang == "zh" else (en, en_hint)
            active = key == phase
            rows.append(
                '<div class="life-step' + (' on' if active else '') + '"'
                + (' aria-current="step"' if active else '') + '>'
                '<div class="life-top"><span class="life-no">' + str(no) + '</span>'
                '<span class="life-name">' + _h.escape(name) + '</span></div>'
                '<span class="life-hint">' + _h.escape(hint) + '</span>'
                + (('<span class="life-now">' + ('目前位置' if lang == "zh" else 'Current') + '</span>')
                   if active else '')
                + '</div>')
        title = "大盤生命週期" if lang == "zh" else "Market Lifecycle"
        sub = "目前位置，不是未來預測" if lang == "zh" else "Current position, not a forecast"
        note = ("階段不一定依序前進，也可能跳階或退回；請把它當作市場地圖，而不是買賣訊號。"
                if lang == "zh" else
                "Stages may be skipped or reversed. Treat this as a market map, not a trading signal.")
        return ('<div class="life-head"><b>' + title + '</b><span>' + sub + '</span></div>'
                '<div class="life-track">' + ''.join(rows) + '</div>'
                '<p class="life-note">' + note + '</p>')

    return ('<div class="q-zh">' + one("zh") + '</div>'
            '<div class="q-en" style="display:none">' + one("en") + '</div>')


def _only_page(html, keep):
    """只保留目標分頁的 `<div class="page" id="…">`，其餘整段移除。

    ⚠️⚠️ **這是這個站最重要的一項 SEO 設定。**
    九個網址如果都送出全部分頁的 HTML，Google 會看到九個內文幾乎一樣的頁面，
    判定為重複內容、只挑一個當代表，其餘八個等於白做。

    以 `<div>` 配對計數切割，不用正則硬拆巢狀結構（正則處理不了巢狀）。
    寫法與台股版完全相同 —— 兩邊要改就一起改。
    """
    out, i = [], 0
    while True:
        j = html.find('<div class="page', i)
        if j < 0:
            out.append(html[i:])
            break
        out.append(html[i:j])
        head_end = html.find(">", j)
        head = html[j:head_end + 1]
        m = re.search(r'id="(\w+)"', head)
        pid = m.group(1) if m else ""
        depth, k = 0, j
        while k < len(html):
            nd = html.find("<div", k)
            cd = html.find("</div>", k)
            if cd < 0:
                k = len(html)
                break
            if 0 <= nd < cd:
                depth += 1
                k = nd + 4
            else:
                depth -= 1
                k = cd + 6
                if depth == 0:
                    break
        if pid == keep:
            block = html[j:k]
            if 'class="page"' in head:      # 確保目標頁是顯示狀態
                block = block.replace('<div class="page"', '<div class="page show"', 1)
            out.append(block)
        i = k
    return "".join(out)


def _page_seo(slug, lang):
    """回傳 (title, description)。slug 為 None 代表首頁。"""
    cfg = PAGE_ROUTES.get(slug) if slug else None
    if cfg:
        t, d = cfg[lang]
        suffix = "｜美股咖啡館" if lang == "zh" else " | US Stock Coffee"
        return t + suffix, d
    return HOME_SEO[lang]


def _seo_head(slug, lang):
    """整個 <head> 的 SEO 區塊：title、description、canonical、hreflang、OG、JSON-LD。

    ⚠️ **canonical 與 hreflang 必須互相對應**：中文頁指到英文頁、英文頁也要指回中文頁，
       否則 Search Console 會報「沒有回傳連結」而整組忽略。
    ⚠️ 英文版是**參數**（`?lang=en`）不是路徑，沒有 `/en/screener` 這種網址。
    """
    import html as _h
    title, desc = _page_seo(slug, lang)
    path = "/" + slug if slug else "/"
    zh_url, en_url = SITE_URL + path, SITE_URL + path + "?lang=en"
    canon = en_url if lang == "en" else zh_url
    noindex = bool(slug) and not PAGE_ROUTES[slug]["index"]

    ld = {"@context": "https://schema.org", "@type": "WebApplication",
          "name": "US Stock Coffee", "url": SITE_URL,
          "applicationCategory": "FinanceApplication",
          "operatingSystem": "Any", "inLanguage": ["zh-Hant-TW", "en"],
          "isAccessibleForFree": True,
          "description": _page_seo(None, "zh")[1],
          "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
          "publisher": {"@type": "Organization", "name": "美股咖啡館 US Stock Coffee",
                        "url": SITE_URL, "logo": SITE_URL + "/icon.png"}}

    e = _h.escape
    lines = [
        "<title>" + e(title) + "</title>",
        '<meta name="description" content="' + e(desc) + '">',
        '<meta name="google-adsense-account" content="ca-pub-4558422800482658">',
        '<link rel="canonical" href="' + e(canon) + '">',
        '<link rel="alternate" hreflang="zh-Hant" href="' + e(zh_url) + '">',
        '<link rel="alternate" hreflang="en" href="' + e(en_url) + '">',
        '<link rel="alternate" hreflang="x-default" href="' + e(zh_url) + '">',
        '<meta name="robots" content="' +
        ("noindex,follow" if noindex else "index,follow,max-image-preview:large") + '">',
        '<meta property="og:type" content="website">',
        '<meta property="og:site_name" content="美股咖啡館 US Stock Coffee">',
        '<meta property="og:title" content="' + e(title) + '">',
        '<meta property="og:description" content="' + e(desc) + '">',
        '<meta property="og:url" content="' + e(canon) + '">',
        '<meta property="og:image" content="' + SITE_URL + '/icon.png">',
        '<meta property="og:locale" content="' +
        ("zh_TW" if lang == "zh" else "en_US") + '">',
        '<meta name="twitter:card" content="summary">',
        '<meta name="twitter:title" content="' + e(title) + '">',
        '<meta name="twitter:description" content="' + e(desc) + '">',
        '<script type="application/ld+json">'
        + json.dumps(ld, ensure_ascii=False) + '</script>',
    ]
    return "\n".join(lines)


def _menu_page_html(html):
    """/menu：把側欄選單整段搬進 #pmenu 頁面，菜單變成獨立頁，不再是抽屜。"""
    i = html.find('<nav id="sidebar">')
    j = html.find("</nav>", i)
    if i < 0 or j < 0 or "__MENU_PAGE_NAV__" not in html:
        return html.replace("__MENU_PAGE_NAV__", "", 1)
    nav = html[i:j + len("</nav>")]
    html = html[:i] + html[j + len("</nav>"):]
    return html.replace("__MENU_PAGE_NAV__", nav, 1)


def _render(slug=None):
    """送出頁面。slug 為 None 代表首頁。

    ⚠️ **每個網址只送自己那一頁**（`_only_page`），而且 head 是伺服器端注入的 ——
       爬蟲不執行 JS 也讀得到正確的 title 與 canonical。
    """
    start_page = PAGE_ROUTES[slug]["page"] if slug else "home"
    lang = "en" if request.args.get("lang") == "en" else "zh"
    title_zh, _ = _page_seo(slug, "zh")
    title_en, _ = _page_seo(slug, "en")

    html = PAGE.replace("__APP_TOKEN__", make_app_token())
    html = html.replace("__START_PAGE__", start_page, 1)
    html = (html.replace("__TW_URL__", TW_URL)
            .replace("__MARKET_SWITCH_HREF__", TW_URL))
    html = html.replace("__BUY_ME_A_COFFEE_URL__",
                        html_escape(BUY_ME_A_COFFEE_URL, quote=True))
    if slug in ("short-term", "half-kelly"):
        # This calculator does not need homepage feeds, which may refresh upstream.
        html = _only_page(html, PAGE_ROUTES[slug]["page"])
    else:
        html = html.replace("__HOME_MARKET_DASHBOARD__", _home_market_dashboard_html())
        html = html.replace("__UPDATE_NOTE__", _update_note_html())
        html = html.replace("__FED_POLICY_PANEL__", _fed_policy_panel_html())
        html = html.replace("__HOME_SCREEN__", _home_rs_html())
        html = html.replace("__HOME_DAILY_MENU_SHARE__", _home_daily_menu_share_html())
        html = html.replace("__HOME_INDUSTRY_BRIEF__", _home_industry_brief_html())
    html = html.replace("__BUILD_INFO__", _build_badge_html())
    # ⚠️ 中英兩份都送出，用 q-zh／q-en 包起來讓 applyLang() 能即時切換。
    #    只送當前語言的話，使用者在頁面上按語言鈕時文章清單不會跟著換
    #    （applyLang 是純前端，不會回頭跟伺服器要資料）。
    html = html.replace("__ART_LINKS__",
                        _art_links_html("zh") + _art_links_html("en"))
    html = html.replace("__SEO_HEAD__", _seo_head(slug, lang), 1)
    # ⚠️ 這兩個是 JS 字串常值，必須跳脫雙引號，否則標題含 " 就會把 <script> 打斷。
    html = html.replace("__TITLE_ZH__", title_zh.replace('"', '\\"'), 1)
    html = html.replace("__TITLE_EN__", title_en.replace('"', '\\"'), 1)
    if lang == "en":
        html = html.replace('<html lang="zh-Hant-TW">', '<html lang="en">', 1)
    html = _only_page(html, start_page)     # ⭐ 每個網址只送出自己那一頁
    if start_page == "pmenu":
        html = _menu_page_html(html)
    html = _apply_market_home_placeholders(html)
    return render_template_string(html)


@app.route("/api/breadth")
def api_breadth():
    """市場寬度的歷史序列 ＋ 分位數，給首頁「大盤詳細數據」的折線圖用。

    ⚠️ **只讀 `breadth.json`，絕不連網、也不重算。**
       重算要讀幾百個快取檔、每檔算 BREADTH_MA —— 那是預抓流程的工作。
       這支是使用者展開才呼叫的，必須便宜（台股版 5.4 的同一條原則）。

    ⚠️⚠️ **分位數只涵蓋 `breadth.json` 這段（約 5 年），不是 10 年。**
       門檻（85／30）是用**10 年回測**訂的，兩者的母體不一樣 ——
       所以回傳 `span_days` / `span_years`，前端**必須把區間講出來**。
       寫成「歷史中位數」會讓人以為那是 10 年的數字，
       然後拿它跟 85% 的門檻比，得到完全錯的結論。
       （這跟台股版把「現價」標成收盤價是同一類錯誤：數字對，標籤說謊。）

    ⚠️ 這支跟 `/api/screen` 一樣要驗 App token —— 這個專案沒有 `@guard` 裝飾器，
       慣例是**在函式開頭自己驗**。不要為了這一支引進新寫法。
    """
    if not _valid_app_token(request.headers.get("X-App-Token")):
        return jsonify(error="連線憑證已過期，請重新整理頁面"), 403
    br = _load_cache("breadth.json", 24 * 365) or {}
    if not br:
        return jsonify(ok=False, error="no breadth cache")
    days = sorted(br)
    vals = sorted(br[d] for d in days)

    def pct_of(v):
        """v 在歷史分布中的百分位。"""
        n = sum(1 for x in vals if x <= v)
        return round(n / len(vals) * 100)

    cur = br[days[-1]]
    look = days[-WASH_LOOKBACK:]

    # 納斯達克綜合指數的收盤價與 50MA／100MA。
    # ⚠️ 一樣**只讀快取**。算兩條均線只是對一串數字做滑動和，很便宜，
    #    但指數本身絕不在這裡連網補抓 —— 那是預抓流程的事。
    # ⚠️ 指數與寬度**日期未必對齊**（FRED 常慢一個交易日），
    #    所以回傳指數自己的日期，前端要照實顯示，不要沿用寬度的日期。
    idx_out = None
    idx_series = []
    idx_median = None
    idx_high = None
    idx_low = None
    try:
        idx = _load_cache("nasdaq_index.json", 24 * 365) or {}
        ids = sorted(idx)
        if len(ids) >= PHASE_SLOW_MA:
            d = ids[-1]
            ma50 = sum(idx[x] for x in ids[-PHASE_FAST_MA:]) / PHASE_FAST_MA
            ma100 = sum(idx[x] for x in ids[-PHASE_SLOW_MA:]) / PHASE_SLOW_MA
            idx_out = {"date": d, "close": round(idx[d], 2),
                       "ma50": round(ma50, 2), "ma100": round(ma100, 2),
                       "gap50": round((idx[d] - ma50) / ma50 * 100, 2),
                       "gap100": round((idx[d] - ma100) / ma100 * 100, 2)}

        # 近三年大盤走勢以「這段期間的指數中位數」為 0%。這不是報酬率，
        # 而是讓使用者直接看每一天位於三年價格分布的上方或下方多少。
        chart_days = ids[-MARKET_INDEX_KEEP:]
        chart_vals = [float(idx[d]) for d in chart_days]
        if chart_vals:
            ordered = sorted(chart_vals)
            n = len(ordered)
            idx_median = (ordered[n // 2] if n % 2 else
                          (ordered[n // 2 - 1] + ordered[n // 2]) / 2.0)
            idx_high = max(chart_vals)
            idx_low = min(chart_vals)
            idx_series = [[d, round(float(idx[d]), 2),
                           round((float(idx[d]) / idx_median - 1) * 100, 2)]
                          for d in chart_days]
    except Exception:
        idx_out = None            # ⚠️ 指數讀不到不能影響寬度那半邊
        idx_series = []

    return jsonify(
        idx=idx_out,
        market_series=idx_series,
        market_median=round(idx_median, 2) if idx_median is not None else None,
        market_high=round(idx_high, 2) if idx_high is not None else None,
        market_low=round(idx_low, 2) if idx_low is not None else None,
        market_span_years=3,
        ok=True,
        series=[[d, br[d]] for d in days],
        cur=cur, cur_pct=pct_of(cur), date=days[-1],
        wash_min=round(min(br[d] for d in look), 1),
        wash_look=WASH_LOOKBACK,
        top=BREADTH_TOP, wash=BREADTH_WASH,
        breadth_ma=BREADTH_MA,
        phase_fast_ma=PHASE_FAST_MA, phase_slow_ma=PHASE_SLOW_MA,
        span_days=len(days), span_years=round(len(days) / 252.0, 1),
        p={str(p): round(vals[max(0, min(len(vals) - 1, int(len(vals) * p / 100)))], 1)
           for p in (10, 25, 50, 75, 90)},
        # 今日快照：站上 50／100／150MA 的家數 ＋ 創 60 日新高家數
        # ⚠️ 一樣只讀快取，不重算（見上面的原則）。
        snapshot=get_ma_breadth_snapshot(),
        market_counts=_load_cache(MARKET_COUNT_CACHE, 24 * 365) or {},
    )


def _kline_assets():
    """台美股共用的 K 棒圖（repo 根目錄 kline_chart.py）。"""
    import sys as _sys
    root = os.path.abspath(os.path.join(BASE_DIR, "..", ".."))
    if root not in _sys.path:
        _sys.path.insert(0, root)
    from kline_chart import KLINE_CSS, KLINE_JS
    return KLINE_CSS, KLINE_JS


@app.route("/stock")
def stock_page():
    """US top-300 stock detail. Public history is visible to everyone; forecasts stay private."""
    symbol = str(request.args.get("code") or "").upper().strip()
    universe = _load_cache("universe.json", None) or []
    top = list(universe)[:300]
    meta = next((u for u in top if str(u.get("symbol") or "").upper() == symbol), None)
    if not meta:
        return "僅提供美股市值前 300 大個股頁面", 404
    rank = next((i + 1 for i, u in enumerate(top)
                 if str(u.get("symbol") or "").upper() == symbol), None)
    hist = _load_cache("hist_%s.json" % symbol, None) or []

    def num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def fmt(v):
        try:
            return ("%.2f" % float(v)).rstrip("0").rstrip(".")
        except (TypeError, ValueError):
            return "—"

    def signed(v):
        if num(v) is None:
            return "—"
        return ("+" if num(v) > 0 else "") + fmt(v) + "%"

    last_close = num(hist[-1][1]) if hist else None
    price_date = str(hist[-1][0]) if hist else "—"
    closes = [num(row[1]) for row in hist if len(row) > 1 and num(row[1]) is not None]
    ret20 = round((closes[-1] / closes[-21] - 1) * 100, 2) if len(closes) >= 21 else None
    ret60 = round((closes[-1] / closes[-61] - 1) * 100, 2) if len(closes) >= 61 else None
    ma50 = round(sum(closes[-50:]) / 50, 2) if len(closes) >= 50 else None
    ma150 = round(sum(closes[-150:]) / 150, 2) if len(closes) >= 150 else None
    ret120 = round((closes[-1] / closes[-121] - 1) * 100, 2) if len(closes) >= 121 else None
    ret250 = round((closes[-1] / closes[-251] - 1) * 100, 2) if len(closes) >= 251 else None
    high250 = max(closes[-250:]) if closes else None
    from_high = round((closes[-1] / high250 - 1) * 100, 2) if closes and high250 else None
    vs50 = round((closes[-1] / ma50 - 1) * 100, 2) if closes and ma50 else None
    vs150 = round((closes[-1] / ma150 - 1) * 100, 2) if closes and ma150 else None
    if ma50 and ma150 and closes:
        align = ("多頭排列" if closes[-1] > ma50 > ma150 else
                 "空頭排列" if closes[-1] < ma50 < ma150 else "整理中")
    else:
        align = "—"

    fund = (_load_cache("fund_v3_%s.json" % symbol, None)
            or _load_cache("fund_v2_%s.json" % symbol, None) or {})
    valuation = _load_cache("valuation_v2_%s.json" % symbol, None) or {}
    reported = _load_cache("reported_eps_v1_%s.json" % symbol, None) or {}
    quarter_rows = reported.get("quarters") or fund.get("eps_quarters") or []
    quarter_map = {(int(r.get("year")), int(r.get("quarter"))): r.get("eps")
                   for r in quarter_rows if r.get("year") and r.get("quarter")}
    quarter_metadata = {(int(r['year']), int(r['quarter'])): r for r in quarter_rows}
    current_year = _utcnow().year
    quarter_cards = []
    for year in (current_year, current_year - 1):
        for quarter in (1, 2, 3, 4):
            quarter_cards.append(
                "<article class='quarter-card'><small>%d Q%d</small><strong>%s</strong><small>%s</small></article>"
                % (year, quarter, html_escape(fmt(quarter_map.get((year, quarter)))),
                   html_escape(' '.join(str(quarter_metadata.get((year,quarter),{}).get(k) or '') for k in ('currency','period_end'))))
            )
    quarterly_html = "".join(quarter_cards) + ("<p class='note'>來源：%s · 抓取：%s</p>" %
        (html_escape(str(reported.get("source") or "Nasdaq revenue table EPS")),
         html_escape(str(reported.get("fetched_at") or fund.get("fetched_at") or "等待更新"))))

    title = zh_company(symbol, meta.get("name") or symbol)
    english_name = str(meta.get("name") or symbol)
    cap = num(meta.get("mktcap"))
    cap_text = ("$%.1fB" % cap) if cap is not None else "—"
    per = valuation.get("per")
    yld = valuation.get("yield")
    yield_text = (fmt(yld) + "%") if yld is not None else "—"
    from stock_outlook import get_outlook, render_outlook
    outlook_html = render_outlook(get_outlook("us", symbol, stocks=top), "us")
    html = """<!doctype html><html lang='zh-Hant'><head><meta charset='utf-8'>
<meta name='viewport' content='width=device-width,initial-scale=1,viewport-fit=cover'><meta name='robots' content='noindex,nofollow'>
<title>%s %s｜美股咖啡館</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+TC:wght@400;500;700;800&family=Noto+Serif+TC:wght@700;800;900&display=swap" rel="stylesheet">
<style>
:root{--milk:#EFE7D8;--foam:#FFFAF2;--grounds:rgba(47,62,48,.12);--espresso:#1F2A22;--mocha:#4A574D;--caramel:#7A4A2B;--caramel-2:#3D5A45;--shadow:0 18px 40px rgba(60,42,20,.08)}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(1200px 600px at 10%% -10%%,#F6EFE2 0%%,transparent 55%%),var(--milk);color:var(--espresso);font-family:"Noto Sans TC",-apple-system,BlinkMacSystemFont,"PingFang TC",sans-serif}
.cafe-bar{position:sticky;top:0;z-index:20;display:flex;align-items:center;gap:8px;min-height:56px;padding:calc(10px + env(safe-area-inset-top)) 14px 12px;background:var(--milk)}
.cafe-menu{appearance:none;display:flex;flex:0 0 40px;flex-direction:column;justify-content:center;align-items:center;gap:5px;width:40px;height:40px;margin:0;padding:0;border:0;border-radius:50%%;background:radial-gradient(circle at 30%% 28%%,#5A4030,#24362C);box-shadow:0 6px 14px rgba(36,54,44,.18);cursor:pointer}
.cafe-menu span{display:block;width:16px;height:2px;border-radius:var(--radius-inner);background:#F7F1E6}
.cafe-brand{flex:1;min-width:0;color:var(--espresso);font:800 21px/1.15 "Noto Serif TC",serif;letter-spacing:.04em;text-decoration:none;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.cafe-articles{display:inline-flex;align-items:center;height:40px;padding:0 12px;border:1px solid var(--grounds);border-radius:var(--radius-page);background:var(--foam);color:var(--espresso);text-decoration:none;font:800 13px "Noto Sans TC",sans-serif}
.wrap{max-width:1040px;margin:auto;padding:8px 14px calc(96px + env(safe-area-inset-bottom))}
.back{display:inline-block;margin:4px 0 10px;color:var(--caramel-2);font:800 13px "Noto Sans TC",sans-serif;text-decoration:none}
.panel{background:var(--foam);border:0;border-radius:var(--radius-page);box-shadow:var(--shadow);padding:18px;margin-top:14px;min-width:0}
/* 版面對齊台股個股頁：標題卡（左名右價）→ 未來展望 → 價格強弱 → 走勢圖＋右側趨勢／基本面／季度 EPS → 分析師 EPS 預估 */
.ptitle{margin:6px 0 4px;text-align:center;font:900 26px/1.3 "Noto Serif TC",serif;letter-spacing:.06em}
.stock-hero{display:flex;justify-content:space-between;gap:14px;align-items:center}
.stock-hero h2{margin:0;padding-left:12px;border-left:4px solid var(--caramel);font:900 25px/1.25 "Noto Serif TC",serif}
.stock-hero h2 span{font-weight:800}
.stock-hero small{display:block;margin-top:6px;padding-left:16px;color:var(--mocha);font-size:13px;line-height:1.6}
.stock-hero small.en-name{margin-top:0}
.price{flex:none;font:700 30px/1.1 "Space Mono",ui-monospace,monospace;text-align:right;color:var(--espresso)}
.price small{display:block;margin-top:4px;padding:0;color:var(--mocha);font:700 13px "Noto Sans TC",sans-serif}
.stock-metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-top:12px}
.stock-metric{padding:12px;border-radius:var(--radius-element);background:color-mix(in srgb,var(--milk) 72%%,white);text-align:center}
.stock-metric small{display:block;color:var(--mocha);font-weight:700;font-size:12px}
.stock-metric b{display:block;margin-top:4px;font:700 19px "Space Mono",ui-monospace,monospace}
.stock-facts{display:grid;grid-template-columns:1fr;gap:0;margin-top:6px}
.stock-facts div{display:flex;justify-content:space-between;gap:18px;padding:9px 0;border-bottom:1px solid var(--grounds);font-size:14px}
.stock-facts div:last-child{border-bottom:0}
.stock-facts span{color:var(--mocha)}.stock-facts b{font-family:"Space Mono",ui-monospace,monospace;text-align:right;overflow-wrap:anywhere}
.panel h2{margin:0 0 8px;padding-left:10px;border-left:4px solid var(--caramel);font:800 18px/1.3 "Noto Serif TC",serif}
.note{margin:0;color:var(--mocha);font-size:13px;line-height:1.7}
.quarter-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-top:14px}
.quarter-card{border:0;border-radius:var(--radius-element);padding:11px;background:color-mix(in srgb,var(--milk) 72%%,white);text-align:center}
.quarter-card small{display:block;color:var(--mocha);font-weight:700}
.quarter-card strong{display:block;margin-top:4px;font:700 18px "Space Mono",ui-monospace,monospace}
.eps-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin-top:16px}
.eps-card{border:0;border-radius:var(--radius-container);padding:16px;background:color-mix(in srgb,var(--milk) 72%%,white);box-shadow:none}
.eps-cagr-card{grid-column:1/-1;background:#F3EBDD}
.eps-card small,.eps-card span,.eps-card em{display:block}.eps-card small{font-weight:800;color:var(--caramel-2)}
.eps-card strong{display:block;font:700 28px "Space Mono",ui-monospace,monospace;margin:7px 0}
.eps-card span,.eps-card em{font-size:12px;color:var(--mocha);font-style:normal;line-height:1.6}
.source{margin-top:15px;padding-top:12px;border-top:1px solid var(--grounds);font-size:12px;color:var(--mocha)}
.source a{color:var(--caramel-2);font-weight:800}.empty{grid-column:1/-1;padding:18px;border:1px dashed var(--grounds);border-radius:var(--radius-container);color:var(--mocha)}
.app-tabs{display:none}
.app-tab{appearance:none;border:0;background:transparent;color:var(--mocha);text-decoration:none;min-width:0;min-height:50px;padding:4px 2px;border-radius:var(--radius-element);display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;font:700 11px "Noto Sans TC",sans-serif}
.app-tab i{font-style:normal;font-size:20px;line-height:1}
@media(max-width:760px){
  .app-tabs{display:grid;position:fixed;z-index:90;left:0;right:0;bottom:0;grid-template-columns:repeat(4,1fr);min-height:62px;padding:5px 8px calc(5px + env(safe-area-inset-bottom));background:rgba(255,250,242,.94);border-top:1px solid var(--grounds);border-radius:var(--radius-page) var(--radius-page) 0 0;box-shadow:0 -8px 30px rgba(60,42,20,.1)}
  .quarter-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.eps-grid{grid-template-columns:1fr}.stock-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.ptitle{font-size:22px}
}
@media(max-width:560px){.stock-hero{align-items:flex-start}.stock-hero h2{font-size:21px}.price{font-size:24px}}
</style></head><body>
<header class="cafe-bar" id="brandBar">
  <a class="cafe-brand" href="/">美股咖啡館<small>全部功能都在「菜單」</small></a>
  <a class="cafe-articles cafe-menu-page" href="/menu">菜單</a>
  <a class="cafe-articles" href="/articles">投資教學</a>
</header>
<main class='wrap'><a class='back' href='/search'>← 返回股票查詢</a>
<h1 class='ptitle'>個股分析</h1>
<div class='stock-detail' id='stockDetail'>
<section class='panel stock-hero-card'><div class='stock-hero'><div><h2>%s <span>%s</span></h2><small>市值排名 #%s · %s · 資料截至 %s</small><small class='en-name'>%s</small></div><div class='price' id='currentStockPrice'>%s<small>收盤價</small></div></div></section>
__STOCK_OUTLOOK__
<section class='panel stock-strength-card'><h2>價格強弱</h2><div class='stock-metrics'>
<div class='stock-metric'><small>20 日報酬</small><b>%s</b></div>
<div class='stock-metric'><small>60 日報酬</small><b>%s</b></div>
<div class='stock-metric'><small>120 日報酬</small><b>%s</b></div>
<div class='stock-metric'><small>250 日報酬</small><b>%s</b></div>
</div></section>
__STOCK_CHART__
<section class='panel stock-trend-card'><h2>目前趨勢與波動</h2><div class='stock-facts'>
<div><span>均線排列</span><b>%s</b></div>
<div><span>距 50 日均線</span><b>%s</b></div>
<div><span>距 150 日均線</span><b>%s</b></div>
<div><span>距 52 週高點</span><b>%s</b></div>
<div><span>50 日均線</span><b>%s</b></div>
<div><span>150 日均線</span><b>%s</b></div>
</div></section>
<section class='panel stock-fundamentals-card'><h2>基本面摘要</h2><div class='stock-facts'>
<div><span>產業</span><b>%s</b></div>
<div><span>市值</span><b>%s</b></div>
<div><span>本益比</span><b>%s</b></div>
<div><span>殖利率</span><b>%s</b></div>
<div><span>最近季度 EPS 年增</span><b>%s</b></div>
</div></section>
<section class='panel stock-quarter-card'><h2>今年與去年季度 EPS</h2><p class='note'>已公布的實際季度 EPS，依財報截止日期歸入自然年度季度（非公司財政年度季別）；尚未公布的季度顯示「—」，缺季由排程持續補抓。各格附來源報表幣別與截止日，外幣 EPS 不自動換算美元。</p><div class='quarter-grid'>%s</div><p><a href='/eps-data-status'>查看季度 EPS 完整度 →</a></p></section>
<section class='panel stock-eps-forecast-card' id='privateEpsPanel' data-symbol='%s'><h2>分析師 EPS 預估</h2>
<p class='note'>未來年度 EPS 為分析師共識預估，僅供參考，不是本站的預測。<br><a href='/eps-coverage' style='color:var(--caramel);font-weight:800'>查看目前 EPS 資料覆蓋 →</a></p>
<div class='eps-grid' id='privateEpsGrid'><div class='empty'>正在讀取 EPS 預估…</div></div>
<div class='source' id='privateEpsSource'>資料未載入</div></section>
</div></main>
<nav class="app-tabs" aria-label="App 快捷列">
  <a class="app-tab" href="/"><i>☀️</i><span>今天</span></a>
  <a class="app-tab" href="/screener"><i>🔥</i><span>選股</span></a>
  <a class="app-tab" href="/search"><i>🔎</i><span>查詢</span></a>
  <a class="app-tab" href="/menu"><i>📋</i><span>更多</span></a>
</nav>
<script type='module'>
const panel=document.getElementById('privateEpsPanel'),grid=document.getElementById('privateEpsGrid'),source=document.getElementById('privateEpsSource');const symbol=panel.dataset.symbol;
const esc=s=>String(s??'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));const fmt=v=>{const n=Number(v);return Number.isFinite(n)?n.toFixed(2).replace(/0+$/,'').replace(/\.$/,''):'—'};
function futureEpsSummary(rows,currentYear){
  const forecast=rows.map(r=>({year:Number(r.fiscal_year),eps:Number(r.eps)}))
    .filter(r=>Number.isInteger(r.year)&&r.year>=currentYear)
    .sort((a,b)=>a.year-b.year);
  const years=forecast.slice(0,3);
  const hasThree=years.length===3&&years[1].year===years[0].year+1&&years[2].year===years[1].year+1;
  const canCagr=hasThree&&years.every(r=>Number.isFinite(r.eps)&&r.eps>0);
  const cagr=canCagr?(Math.pow(years[2].eps/years[0].eps,1/(years[2].year-years[0].year))-1)*100:null;
  return {years,hasThree,canCagr,cagr};
}
async function renderEps(){try{const res=await fetch('/api/eps-forecast/'+encodeURIComponent(symbol),{cache:'no-store'});const body=await res.json().catch(()=>({}));if(!res.ok||!body.ok)throw new Error(body.error||'load failed');const d=body.data||{},rows=d.estimates||[];if(!rows.length){grid.innerHTML="<div class='empty'>這檔目前還沒有 EPS 預估資料，背景每日分批更新中。</div>"}else{const priceText=document.getElementById('currentStockPrice')?.textContent||'',priceMatch=priceText.match(/[-\d.]+/),price=priceMatch?Number(priceMatch[0]):NaN,epsSummary=futureEpsSummary(rows,new Date().getUTCFullYear()),years=epsSummary.years,hasThree=epsSummary.hasThree,canCagr=epsSummary.canCagr,cagr=epsSummary.cagr,period=hasThree?years[0].year+'E → '+years[2].year+'E':'—',note=!hasThree?'需要連續三個未來年度的 EPS 預估':!canCagr?'三個年度 EPS 均須大於 0 才能計算':'三個預估年度、跨 '+(years[2].year-years[0].year)+' 年計算',summary="<article class='eps-card eps-cagr-card'><small>未來三年 EPS CAGR</small><strong>"+(cagr==null?'—':esc(cagr.toFixed(1)+String.fromCharCode(37)))+"</strong><span>"+esc(period)+"</span><span>"+esc(note)+"</span></article>";grid.innerHTML=summary+rows.map(r=>{const fy=esc(String(r.fiscal_year||r.fiscal_end||'FY')+'E'),eps=Number(r.eps),forwardPe=Number.isFinite(price)&&price>0&&Number.isFinite(eps)&&eps>0?price/eps:null;const rev=(r.revisions_up!=null||r.revisions_down!=null)?' · 近四週上修 '+esc(r.revisions_up??0)+' / 下修 '+esc(r.revisions_down??0):'';return "<article class='eps-card'><small>"+fy+"</small><strong>"+esc(fmt(r.eps))+"</strong><span>低 "+esc(fmt(r.low))+" / 高 "+esc(fmt(r.high))+"</span><span>Forward P/E "+(forwardPe==null?'—':esc(forwardPe.toFixed(1)+'x'))+"</span><em>分析師 "+esc(r.analyst_count??'—')+" 家"+rev+"</em></article>"}).join('')}const when=esc(d.source_updated_at||d.fetched_at||'—'),url=esc(d.source_url||''),label=esc(d.source||'EPS consensus');source.innerHTML='Forward P/E 以目前收盤價 ÷ 該年度預估 EPS 計算。<br>資訊更新：'+when+' · 資料來源：'+(url?"<a href='"+url+"' target='_blank' rel='noopener'>"+label+"</a>":label)}catch(e){grid.innerHTML="<div class='empty'>EPS 預估目前無法載入，請稍後再試。</div>";source.textContent='請稍後再試'}}
renderEps();
</script></body></html>""" % (
        html_escape(symbol), html_escape(title),
        html_escape(symbol), html_escape(title), rank or "—", html_escape(str(meta.get("sector") or "—")),
        html_escape(price_date), html_escape(english_name), html_escape(fmt(last_close)),
        html_escape(signed(ret20)), html_escape(signed(ret60)), html_escape(signed(ret120)),
        html_escape(signed(ret250)),
        html_escape(align), html_escape(signed(vs50)), html_escape(signed(vs150)),
        html_escape(signed(from_high)), html_escape(fmt(ma50)), html_escape(fmt(ma150)),
        html_escape(str(meta.get("sector") or "—")), html_escape(cap_text), html_escape(fmt(per)),
        html_escape(yield_text),
        html_escape(signed(fund.get("eps_yoy"))),
        quarterly_html, html_escape(symbol, quote=True))
    # 近半年收盤走勢與成交量（只讀 hist_／vol_ 快取，不連網）
    vol = us_volume_history(symbol, fetch=False)
    opens = _load_cache("open_%s.json" % symbol, None) or {}
    chart_rows = [[str(row[0])[:10], round(float(row[1]), 2), vol.get(str(row[0])[:10]),
                   opens.get(str(row[0])[:10])]
                  for row in hist[-250:] if len(row) > 1 and num(row[1]) is not None]
    chart_html = ""
    if len(chart_rows) > 1:
        chart_html = ("<section class='panel stock-chart'><h2>股價 K 棒與成交量</h2>"
                      "<div class='us-chart' id='usStockChart' data-rows='%s'></div></section>"
                      % html_escape(json.dumps(chart_rows, separators=(",", ":")), quote=True))
    html = html.replace("__STOCK_OUTLOOK__", outlook_html, 1)
    html = html.replace("__STOCK_CHART__", chart_html, 1)
    if chart_html:
        html = html.replace(
            "</body></html>",
            "<script>" + _kline_assets()[1]
            + "(function(){var box=document.getElementById('usStockChart');if(!box)return;"
              "try{klineChart(box,JSON.parse(box.dataset.rows||'[]'),{up:'#CB4B3A',down:'#4A7C64',"
              "fmtVol:function(v){return Math.round(v/1e4).toLocaleString()+' 萬股';}});}catch(e){}})();"
            + "</script></body></html>", 1)
    html = _active_etf_module().add_cafe_navigation(html, "美股", _public_base_path())
    # The shared helper also injects a green top bar. This page already has the
    # milk café bar used by the main app, so keep only the drawer.
    html = re.sub(r'<header class="cafe-topbar">.*?</header>', "", html, count=1, flags=re.S)
    if chart_html:
        html = html.replace("</style>", _kline_assets()[0] + "</style>", 1)
    html = html.replace(
        "</style>",
        ".cafe-drawer{z-index:120}.cafe-overlay{z-index:110}" + STOCK_PAGE_DESKTOP_CSS + "</style>",
        1)
    resp = app.response_class(html, mimetype="text/html")
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


# 導覽 helper 的 .cafe-brand 是給綠色頂欄用的白字，放在奶油色品牌列上會看不見。
# 桌機品牌列、內容寬度與 120% 縮放要和主站 #brandBar 一致；內容格線與台股 #stockDetail 相同。
STOCK_PAGE_DESKTOP_CSS = (
    ".cafe-bar .cafe-brand{color:var(--espresso);font:800 21px/1.15 \"Noto Serif TC\",serif;letter-spacing:.04em}"
    ".cafe-brand small{display:none}"
    "@media(min-width:761px){"
    ".cafe-bar{position:fixed;left:0;right:0;top:0;height:64px;min-height:0;gap:14px;padding:0 14px}"
    ".cafe-menu{flex:0 0 46px;width:46px;height:46px;background:radial-gradient(circle at 30% 30%,#4A3A2A,#24362C);box-shadow:0 10px 24px rgba(36,54,44,.18)}"
    ".cafe-menu span{width:20px;height:2.5px}"
    ".cafe-bar .cafe-brand{flex:0 1 250px;font:800 20px/1.1 \"Noto Serif TC\",serif;letter-spacing:0}"
    ".cafe-brand small{display:block;margin-top:5px;color:var(--mocha);font:500 11px \"Noto Sans TC\",sans-serif;letter-spacing:.04em}"
    ".cafe-articles{margin-left:auto;height:46px;padding:0 17px;border:1.5px solid var(--grounds);border-radius:var(--radius-full);color:var(--caramel-2);font:800 14px \"Noto Serif TC\",serif;box-shadow:0 6px 16px -6px rgba(51,36,26,.35)}"
    ".cafe-articles:hover{background:var(--caramel);border-color:var(--caramel);color:#fff}"
    ".cafe-articles+.cafe-articles{margin-left:8px}"
    ".wrap{max-width:1180px;padding:78px 24px 40px}"
    "#stockDetail{display:grid;grid-template-columns:minmax(0,1.28fr) minmax(320px,.92fr);grid-template-areas:"
    "\"hero hero\" \"outlook outlook\" \"metrics metrics\" \"chart trend\" \"fundamentals quarters\" \"eps eps\";gap:14px}"
    "#stockDetail>.panel{margin:0}"
    "#stockDetail>.stock-hero-card{grid-area:hero}"
    "#stockDetail>.stock-outlook-card{grid-area:outlook}"
    "#stockDetail>.stock-strength-card{grid-area:metrics}"
    "#stockDetail>.stock-chart{grid-area:chart;align-self:stretch}"
    "#stockDetail>.stock-trend-card{grid-area:trend}"
    "#stockDetail>.stock-fundamentals-card{grid-area:fundamentals}"
    "#stockDetail>.stock-quarter-card{grid-area:quarters}"
    "#stockDetail>.stock-eps-forecast-card{grid-area:eps}"
    ".ptitle{margin:10px 0 18px}"
    "}"
    "@media(min-width:1024px){body{zoom:1.2}}"
)


@app.route("/private/semiconductor-2x")
def semiconductor_2x_private_page():
    """Noindex shell; strategy payload is only returned by the authenticated owner API."""
    html = r"""<!doctype html><html lang="zh-Hant-TW"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="robots" content="noindex,nofollow"><title>SOX 100MA × 半導體正二｜私人研究</title>
<style>
:root{--milk:#f3ebdd;--foam:#fffaf2;--grounds:#dfd0bd;--espresso:#33241a;--mocha:#735943;--caramel:#8a4f2d;--green:#2f4a3a;--red:#a0463c}
*{box-sizing:border-box}body{margin:0;background:var(--milk);color:var(--espresso);font-family:-apple-system,BlinkMacSystemFont,"PingFang TC","Noto Sans TC",sans-serif}
main{max-width:960px;margin:auto;padding:24px 18px 70px}.back{color:var(--caramel);font-weight:800;text-decoration:none}
.hero,.card{background:var(--foam);border:1px solid var(--grounds);border-radius:var(--radius-container);padding:18px;margin-top:14px;box-shadow:0 8px 24px rgba(60,42,20,.06)}
.hero h1{margin:0 0 8px;font-size:28px}.muted{color:var(--mocha);line-height:1.7}.status{font-size:24px;font-weight:900;margin-top:12px}
.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}.metric{padding:14px;border:1px solid var(--grounds);border-radius:var(--radius-container);background:#fff}
.metric small{display:block;color:var(--mocha);font-weight:700}.metric b{display:block;font-size:24px;margin-top:5px}.ok{color:var(--green)}.bad{color:var(--red)}
.rule{line-height:1.8}.locked{text-align:center;padding:28px}.chart{width:100%;height:250px;margin-top:12px}.chart svg{width:100%;height:100%;overflow:visible;touch-action:pan-y;cursor:crosshair}#chartRead{min-height:44px;margin-top:12px;font-size:13px;line-height:1.7;color:var(--mocha);overflow-wrap:anywhere}.chart text{font-size:11px;fill:var(--mocha)}
.monthly-summary{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:14px 0}.monthly-summary small,.monthly-summary b{display:block}.monthly-summary b{font-size:24px;margin-top:6px}.monthly-year{border:1px solid var(--grounds);border-radius:var(--radius-container);margin-top:12px;overflow:hidden}.monthly-year summary{cursor:pointer;padding:14px;background:var(--milk);font-weight:800}.monthly-year-body{padding:12px}.year-totals{display:flex;flex-wrap:wrap;gap:10px 20px;margin-bottom:10px;font-size:13px}.monthly-table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;font-size:13px}.monthly-table th,.monthly-table td{padding:10px 5px;border-bottom:1px solid var(--grounds);text-align:right}.monthly-table th:first-child,.monthly-table td:first-child{text-align:left}.monthly-table tr:last-child td{border-bottom:0}.monthly-badge{font-size:10px;color:var(--mocha);white-space:nowrap}.monthly-meta{font-size:13px;line-height:1.8;color:var(--mocha)}
@media(max-width:680px){.monthly-summary{grid-template-columns:1fr}.monthly-summary b{font-size:22px}.monthly-table{font-size:12px}.monthly-table th,.monthly-table td{padding:10px 3px}.grid{grid-template-columns:1fr}.hero h1{font-size:24px}}
</style></head><body><main>
<a class="back" href="/consolidation">← 返回正2 逐月績效</a>
<section class="hero"><div class="muted">僅限私人研究帳戶</div><h1>SOX 100MA × 半導體正二</h1><div id="headline" class="status">正在確認登入與權限…</div><div id="asof" class="muted"></div></section>
<div id="content" style="display:none">
<section class="card"><div class="grid">
<div class="metric"><small>費半 SOX</small><b id="soxClose">—</b></div>
<div class="metric"><small>100MA</small><b id="ma100">—</b></div>
<div class="metric"><small>距 100MA</small><b id="gap">—</b></div>
</div><div id="chartRead" aria-live="polite">移動滑鼠或拖曳折線圖，查看每日 SOX 與 100MA。</div><div id="chart" class="chart"></div><p class="muted" id="band"></p></section>
<section class="card"><h2>景氣衰退濾網</h2><div class="grid">
<div class="metric"><small>NBER / USREC</small><b id="usrec">—</b><span class="muted" id="usrecDate"></span></div>
<div class="metric"><small>Sahm Rule</small><b id="sahm">—</b><span class="muted" id="sahmDate"></span></div>
<div class="metric"><small>策略阻擋</small><b id="blocked">—</b></div>
</div></section>
<section class="card rule"><h2>固定規則</h2>
<p><b>價格條件：</b>SOX 收盤距 100MA 在 ±3% 內。</p>
<p><b>景氣條件：</b>NBER recession indicator（USREC）進入衰退，或 Sahm Rule 即時指標 ≥ 0.50，則暫停正二買入。</p>
<p><b>執行工具：</b>USD（ProShares Ultra Semiconductors）為半導體每日 2x；它追蹤 Dow Jones U.S. Semiconductors Index，並不是 SOX 本身的 2x。</p>
<p class="muted">這一頁只把既定策略機械化，不預測高低點；槓桿 ETF 為每日重設，長期報酬不等於標的區間報酬固定乘二。</p>
</section>
<section class="card"><h2>近兩年逐月報酬與實際倍數</h2>
<p class="monthly-meta">正1：SOX 費半指數 · 正2：USD 半導體每日 2x ETF。USD 追蹤 Dow Jones U.S. Semiconductors Index，與 SOX 成分及權重不同，這是兩者實際報酬的比較。</p>
<div id="monthlyStatus" class="monthly-meta"></div><div id="monthlySummary" class="monthly-summary"></div><div id="monthlyYears"></div>
<p class="monthly-meta">月報酬＝本月底收盤價 ÷ 上月底收盤價 − 1；實際倍數＝正2 月報酬 ÷ 正1 月報酬。採兩邊同日期的收盤價，已還原拆股、不含配息；倍數以未四捨五入的報酬計算。SOX 月報酬絕對值 ≤ 0.2% 時，倍數顯示「—」。彙總只計入 24 個完整月份，本月另標示「未完月」。</p>
</section></div>
<section id="locked" class="card locked">私人研究資料尚未解鎖。</section>
<script type="module">
import { initializeApp, getApps } from "https://www.gstatic.com/firebasejs/12.19.0/firebase-app.js";
import { getAuth, onAuthStateChanged } from "https://www.gstatic.com/firebasejs/12.19.0/firebase-auth.js";
const $=s=>document.querySelector(s);
const fmt=(v,d=2)=>Number.isFinite(Number(v))?Number(v).toFixed(d):'—';
function draw(rows){
 if(!Array.isArray(rows)||rows.length<2)return;
 const w=820,h=220,p=28,vals=rows.flatMap(r=>[Number(r.close),Number(r.ma100)]).filter(Number.isFinite);
 const lo=Math.min(...vals),hi=Math.max(...vals),span=Math.max(1,hi-lo),x=i=>p+i*(w-p*2)/(rows.length-1),y=v=>h-p-(v-lo)*(h-p*2)/span;
 const path=k=>rows.map((r,i)=>(i?'L':'M')+x(i).toFixed(1)+' '+y(Number(r[k])).toFixed(1)).join(' ');
 $('#chart').innerHTML='<svg viewBox="0 0 '+w+' '+h+'" role="img" tabindex="0" aria-label="SOX 與 100MA 走勢，可用左右方向鍵查看日期"><path d="'+path('close')+'" fill="none" stroke="currentColor" stroke-width="2.2"/><path d="'+path('ma100')+'" fill="none" stroke="#8a4f2d" stroke-width="2"/><line class="sox-guide" y1="'+p+'" y2="'+(h-p)+'" stroke="#735943" stroke-dasharray="4 3" opacity=".5"/><circle class="sox-dot" r="4" fill="currentColor"/><circle class="ma-dot" r="4" fill="#8a4f2d"/><text x="'+p+'" y="16">SOX</text><text x="'+(p+48)+'" y="16">100MA</text><text x="'+p+'" y="'+(h-3)+'">'+rows[0].date+'</text><text x="'+(w-p)+'" y="'+(h-3)+'" text-anchor="end">'+rows.at(-1).date+'</text></svg>';
 const svg=$('#chart svg'),guide=svg.querySelector('.sox-guide'),dot=svg.querySelector('.sox-dot'),maDot=svg.querySelector('.ma-dot');
 let selected=rows.length-1;
 const show=i=>{
  selected=Math.max(0,Math.min(rows.length-1,i));const r=rows[selected],gx=x(selected),gap=(Number(r.close)/Number(r.ma100)-1)*100;
  $('#chartRead').textContent=r.date+'　SOX '+fmt(r.close)+'　100MA '+fmt(r.ma100)+'　距 100MA '+(gap>=0?'+':'')+fmt(gap)+'%';
  guide.setAttribute('x1',gx);guide.setAttribute('x2',gx);dot.setAttribute('cx',gx);dot.setAttribute('cy',y(Number(r.close)));maDot.setAttribute('cx',gx);maDot.setAttribute('cy',y(Number(r.ma100)));
 };
 const inspect=e=>{
  const matrix=svg.getScreenCTM();if(!matrix)return;
  const point=svg.createSVGPoint();point.x=e.clientX;point.y=e.clientY;
  const local=point.matrixTransform(matrix.inverse());show(Math.round((local.x-p)/(w-p*2)*(rows.length-1)));
 };
 svg.addEventListener('pointermove',e=>{if(e.pointerType==='mouse'||svg.hasPointerCapture(e.pointerId))inspect(e)});
 svg.addEventListener('pointerdown',e=>{svg.setPointerCapture(e.pointerId);inspect(e)});
 const release=e=>{if(svg.hasPointerCapture(e.pointerId))svg.releasePointerCapture(e.pointerId)};
 svg.addEventListener('pointerup',release);svg.addEventListener('pointercancel',release);
 svg.addEventListener('mouseleave',()=>show(rows.length-1));
 svg.addEventListener('keydown',e=>{if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();show(selected+(e.key==='ArrowLeft'?-1:1))}});
 show(selected);
}
function renderMonthly(data){
 const status=$('#monthlyStatus'),summary=$('#monthlySummary'),years=$('#monthlyYears');summary.innerHTML='';years.innerHTML='';
 if(!data?.years?.length){status.textContent='月報酬資料正在背景更新，請稍後重新整理。';return}
 const pct=v=>v==null?'—':(Number(v)>0?'+':'')+fmt(v)+'%';
 const multiple=v=>v==null?'—':fmt(v)+'x';
 const color=v=>Number(v)>0?'ok':Number(v)<0?'bad':'';
 status.textContent='近 '+data.months+' 個完整月份 · '+data.from_date+' ～ '+data.data_date+(data.stale?' · 沿用最近成功月報酬資料':'')+'；未完月不列入彙總。';
 [['SOX 正1累積',data.cum_idx,pct],['USD 正2累積',data.cum_etf,pct],['累積實際倍數',data.cum_ratio,multiple]].forEach(([label,value,format])=>{
  const card=document.createElement('div');card.className='metric';const small=document.createElement('small'),big=document.createElement('b');small.textContent=label;big.textContent=format(value);big.className=color(value);card.append(small,big);summary.append(card);
 });
 data.years.forEach((year,i)=>{
  const details=document.createElement('details');details.className='monthly-year';details.open=i===0;
  const heading=document.createElement('summary');heading.textContent=year.y+' 年 · '+year.n+' 個完整月'+(year.partial?'（區間年度）':'');details.append(heading);
  const body=document.createElement('div');body.className='monthly-year-body';
  const totals=document.createElement('div');totals.className='year-totals';totals.textContent='SOX 正1 '+pct(year.idx)+'　USD 正2 '+pct(year.etf)+'　實際倍數 '+multiple(year.ratio);body.append(totals);
  const table=document.createElement('table');table.className='monthly-table';table.innerHTML='<thead><tr><th scope="col">月份</th><th scope="col">正1 SOX</th><th scope="col">正2 USD</th><th scope="col">實際倍數</th></tr></thead>';const tbody=document.createElement('tbody');
  year.months.forEach(row=>{const tr=document.createElement('tr');tr.title=row.from_date+' ～ '+row.to_date;
   [row.m.slice(5)+'月'+(row.partial?'（未完月）':''),pct(row.idx),pct(row.etf),multiple(row.ratio)].forEach((value,index)=>{const td=document.createElement('td');td.textContent=value;if(index===1||index===2)td.className=color(index===1?row.idx:row.etf);tr.append(td)});tbody.append(tr);
  });table.append(tbody);body.append(table);details.append(body);years.append(details);
 });
}

async function render(user){
 const locked=$('#locked'),content=$('#content'),headline=$('#headline');
 content.style.display='none';locked.style.display='block';
 if(!user){headline.textContent='請先登入你的 Stock Coffee 帳戶';locked.textContent='未登入，策略內容不顯示。';return}
 try{
  const token=await user.getIdToken();
  const res=await fetch('/api/account/semiconductor-2x-signal',{headers:{Authorization:'Bearer '+token},cache:'no-store'});
  const body=await res.json().catch(()=>({}));
  if(res.status===403){headline.textContent='已登入，但此帳戶未命中私人研究白名單';locked.textContent='請確認 Zeabur 的 PRIVATE_RESEARCH_EMAILS 或 PRIVATE_RESEARCH_UIDS 與目前 Google 帳戶一致。';return}
  if(res.status===503&&body.code==='private_research_not_configured'){headline.textContent='已登入，但私人研究白名單尚未設定';locked.textContent='Zeabur 尚未設定 PRIVATE_RESEARCH_EMAILS / PRIVATE_RESEARCH_UIDS。';return}
  if(res.status===503&&body.code==='semiconductor_2x_data_unavailable')throw new Error('策略資料正在背景更新，請稍後重新整理。');
  if(!res.ok||!body.ok)throw new Error(body.error||'讀取失敗');
  const d=body.data||{},s=d.sox||{},r=d.recession||{},st=d.strategy||{};
  headline.textContent=st.label_zh||'—';headline.className='status '+(st.status==='recession_block'?'bad':'ok');
  $('#asof').textContent='SOX 資料截至 '+(d.as_of||'—')+(d.data_source==='seed'?' · 使用部署時官方資料快照':d.stale?' · 目前沿用最近一次成功快取':'')+(d.refreshing?' · 背景更新中':'');
  $('#soxClose').textContent=fmt(s.close);$('#ma100').textContent=fmt(s.ma100);
  $('#gap').textContent=(Number(s.gap_pct)>=0?'+':'')+fmt(s.gap_pct)+'%';
  $('#band').textContent='100MA ±'+fmt(s.band_pct,1)+'% 區間：'+fmt(s.lower)+' ～ '+fmt(s.upper)+'；目前'+(s.near_100ma?'已進入':'尚未進入')+'買入觀察區。';
  const n=r.nber||{},sh=r.sahm||{};
  $('#usrec').textContent=n.triggered?'衰退期':'非衰退期';$('#usrec').className=n.triggered?'bad':'ok';$('#usrecDate').textContent=n.date||'';
  $('#sahm').textContent=fmt(sh.value,2)+' / 0.50';$('#sahm').className=sh.triggered?'bad':'ok';$('#sahmDate').textContent=sh.date||'';
  $('#blocked').textContent=r.blocked?'暫停':'未阻擋';$('#blocked').className=r.blocked?'bad':'ok';
  draw(d.history||[]);renderMonthly(d.monthly);locked.style.display='none';content.style.display='block';
 }catch(e){headline.textContent='私人策略資料目前無法載入';locked.textContent=String(e.message||e)}
}
try{
 const cfg=await (await fetch('/api/account/config',{cache:'no-store'})).json();
 if(!cfg?.enabled||!cfg.firebase)throw new Error('登入服務目前無法使用');
 const fb=getApps().length?getApps()[0]:initializeApp(cfg.firebase);
 onAuthStateChanged(getAuth(fb),u=>render(u||null));
}catch(e){$('#headline').textContent='登入服務目前無法使用';$('#locked').textContent=e.message}
</script></main></body></html>"""
    resp = app.response_class(html, mimetype="text/html")
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@app.route("/eps-coverage")
def eps_coverage_page():
    """Public EPS cache coverage dashboard (cache-only, no login)."""
    home_href = _market_home_href()
    search_href = _market_href("/search")
    html = r"""<!doctype html><html lang="zh-Hant-TW"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>EPS 資料覆蓋｜美股咖啡館</title><meta name="robots" content="noindex,nofollow">
<style>
:root{--milk:#f3ebdd;--foam:#fffaf2;--grounds:#dfd0bd;--espresso:#33241a;--mocha:#735943;--caramel:#8a4f2d;--green:#2f4a3a}
*{box-sizing:border-box}body{margin:0;background:var(--milk);color:var(--espresso);font-family:-apple-system,BlinkMacSystemFont,"PingFang TC","Noto Sans TC",sans-serif}
main{max-width:1100px;margin:auto;padding:24px 18px 70px}.top{display:flex;gap:12px;align-items:center;justify-content:space-between;margin-bottom:18px}
.top a{color:var(--caramel);font-weight:800;text-decoration:none}.hero,.panel{background:var(--foam);border:1px solid var(--grounds);border-radius:var(--radius-container);padding:18px;box-shadow:0 8px 24px rgba(60,42,20,.06)}
.hero h1{margin:0 0 8px;font-size:27px}.hero p{margin:0;color:var(--mocha);line-height:1.7}.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:14px 0 18px}
.stat{background:var(--foam);border:1px solid var(--grounds);border-radius:var(--radius-container);padding:14px}.stat small{display:block;color:var(--mocha);font-weight:700}.stat b{display:block;margin-top:4px;font-size:24px}
.controls{display:flex;gap:10px;flex-wrap:wrap;margin:0 0 12px}.controls input,.controls select{min-height:42px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:#fff;padding:0 12px;color:var(--espresso);font:inherit;font-weight:700;font-size:14px}.controls input{flex:1 1 260px}.controls label{font-size:13px;font-weight:700;color:var(--mocha)}
.status{color:var(--mocha);font-size:13px;margin:8px 0 12px}.table-wrap{overflow:auto;border:1px solid var(--grounds);border-radius:var(--radius-container)}
table{width:100%;border-collapse:collapse;min-width:780px;background:var(--foam)}th,td{padding:10px 12px;border-bottom:1px solid var(--grounds);text-align:left;font-size:13px;white-space:nowrap}th{position:sticky;top:0;background:#f7f0e3;z-index:1;color:var(--mocha)}
tr:last-child td{border-bottom:0}.ok{color:var(--green);font-weight:800}.miss{color:#9a574c;font-weight:800}.sym{font-weight:900}.sym a{color:var(--caramel);text-decoration:none}.sym a:hover{text-decoration:underline}.name{max-width:260px;overflow:hidden;text-overflow:ellipsis}
.badge{display:inline-block;border:1px solid var(--grounds);border-radius:var(--radius-full);padding:2px 8px;font-size:11px}.empty{padding:18px;color:var(--mocha)}
@media(max-width:700px){.stats{grid-template-columns:repeat(2,minmax(0,1fr))}.hero h1{font-size:23px}}
</style></head><body><main>
<div class="top"><a href="__HOME__">← 美股咖啡館</a><a href="__SEARCH__">股票查詢</a></div>
<section class="hero"><h1>EPS 資料覆蓋</h1><p>列出市值前 300 大美股的 EPS 預估覆蓋、資料來源與未來三年 EPS CAGR。EPS 預估為分析師共識，僅供參考。 每小時檢查缺漏與過期資料，已覆蓋的預估滿 24 小時重新排入更新；來源失敗保留舊值，月初全量重審（停機後補跑）。</p></section>
<div class="stats">
  <div class="stat"><small>已抓到</small><b id="covered">—</b></div>
  <div class="stat"><small>尚無資料</small><b id="missing">—</b></div>
  <div class="stat"><small>總股票數</small><b id="total">—</b></div>
  <div class="stat"><small>覆蓋率</small><b id="pct">—</b></div>
</div>
<section class="panel">
<div class="controls"><input id="q" type="search" placeholder="搜尋 NVDA、NVIDIA…"><select id="filter"><option value="all">全部</option><option value="covered">已有 EPS</option><option value="missing">尚無 EPS</option></select><label for="capScope">市值範圍 <select id="capScope"><option value="300">前 300 大市值</option><option value="100">前 100 大市值</option><option value="50">前 50 大市值</option></select></label><label for="epsSort">排序 <select id="epsSort"><option value="rank">市值排名</option><option value="cagr">CAGR 由高到低</option></select></label></div><p class="status">未來三年 EPS CAGR＝（末年 EPS ÷ 首年 EPS）^(1/2) − 1，採當年度起最早的連續三個預估年度；各年 EPS 均須大於 0。無法計算者在 CAGR 排序時置於最後。</p><div id="filterSummary" class="status" role="status" aria-live="polite"></div>
<p><a href="/eps-data-status">查看實際季度 EPS 完整度 →</a></p><div class="status" id="status">正在讀取 EPS 覆蓋…</div>
<div class="table-wrap"><table><thead><tr><th>市值排名</th><th>股票</th><th>公司</th><th>狀態</th><th>來源</th><th>年度</th><th>未來三年 EPS CAGR</th><th>來源更新</th><th>抓取時間</th></tr></thead><tbody id="rows"><tr><td colspan="9" class="empty">載入中…</td></tr></tbody></table></div>
</section>
</main>
<script type="module">
const $=s=>document.querySelector(s),esc=s=>String(s??'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
let DATA=[],LOAD_VERSION=0;
function coverageSelection(data,scope,sort){
 const rows=data.filter(r=>Number(r.rank)>0&&Number(r.rank)<=Number(scope));
 return rows.sort((a,b)=>{
  const av=typeof a.cagr_pct==='number'&&Number.isFinite(a.cagr_pct),bv=typeof b.cagr_pct==='number'&&Number.isFinite(b.cagr_pct);
  if(sort==='cagr'){
   if(av!==bv)return av?-1:1;
   if(av&&a.cagr_pct!==b.cagr_pct)return b.cagr_pct-a.cagr_pct;
  }
  return Number(a.rank)-Number(b.rank);
 });
}
function coverageCagrCell(r){
 const valid=typeof r.cagr_pct==='number'&&Number.isFinite(r.cagr_pct),years=r.cagr_years||[];
 const period=years.length===3?years[0]+'E → '+years[2]+'E':'';
 return valid?'<td><b>'+esc(r.cagr_pct.toFixed(2))+'%</b><br><small>'+esc(period)+'</small></td>':'<td title="'+esc(r.cagr_reason||'尚無可計算資料')+'">—<br><small>'+esc(r.cagr_reason||'尚無可計算資料')+'</small></td>';
}
function coverageStats(rows){
 const covered=rows.filter(r=>r.has_data).length,total=rows.length;
 document.getElementById('covered').textContent=covered;
 document.getElementById('missing').textContent=total-covered;
 document.getElementById('total').textContent=total;
 document.getElementById('pct').textContent=(total?covered/total*100:0).toFixed(1)+'%';
 const calculable=rows.filter(r=>typeof r.cagr_pct==='number'&&Number.isFinite(r.cagr_pct)).length;
 document.getElementById('filterSummary').textContent='目前顯示 '+total+' 檔，其中 '+calculable+' 檔可計算 CAGR。';
}
function render(){
 const raw=($('#q').value||'').trim().toUpperCase(),f=$('#filter').value;
 const rows=coverageSelection(DATA,$('#capScope').value,$('#epsSort').value).filter(r=>(!raw||String(r.symbol||'').toUpperCase().includes(raw)||String(r.name||'').toUpperCase().includes(raw)||String(r.name_zh||'').toUpperCase().includes(raw))&&(f==='all'||(f==='covered'&&r.has_data)||(f==='missing'&&!r.has_data)));
 coverageStats(rows);
 $('#rows').innerHTML=rows.length?rows.map(r=>{const sym=esc(r.symbol),stockLink=r.has_data?'<a href="/stock?code='+encodeURIComponent(r.symbol)+'" title="查看 '+sym+' EPS 預估">'+sym+'</a>':sym;return '<tr><td>#'+esc(r.rank)+'</td><td class="sym">'+stockLink+'</td><td class="name">'+esc(r.name_zh||r.name||'—')+'</td><td class="'+(r.has_data?'ok':'miss')+'">'+(r.has_data?'已有':'缺少')+'</td><td>'+(r.provider?'<span class="badge">'+esc(r.provider)+'</span>':'—')+'</td><td>'+esc((r.fiscal_years||[]).join(' / ')||'—')+'</td>'+coverageCagrCell(r)+'<td>'+esc(r.source_updated_at||'—')+'</td><td>'+esc(r.fetched_at||'—')+'</td></tr>'}).join(''):'<tr><td colspan="9" class="empty">沒有符合條件的股票。</td></tr>';
}
async function load(){
 const version=++LOAD_VERSION;DATA=[];$('#rows').innerHTML='<tr><td colspan="9" class="empty">正在讀取 EPS 覆蓋…</td></tr>';
 for(const id of ['covered','missing','total','pct'])document.getElementById(id).textContent='—';
 $('#filterSummary').textContent='';
 try{
  const res=await fetch('/api/eps-coverage',{cache:'no-store'});
  const body=await res.json().catch(()=>({}));
  if(!res.ok||!body.ok)throw new Error(body.error||'讀取失敗');
  if(version!==LOAD_VERSION)return;
  const d=body.data||{};DATA=d.rows||[];
  const providers=Object.entries(d.provider_counts||{}).map(([k,v])=>k+' '+v).join('、');
  $('#status').textContent='全 300 檔資料來源分布：'+(providers||'尚無 EPS 快取')+'。此頁只讀取伺服器快取，不會為 300 檔逐一觸發外部 API。';
  render();
 }catch(e){if(version!==LOAD_VERSION)return;DATA=[];$('#status').textContent=e.message;$('#rows').innerHTML='<tr><td colspan="9" class="empty">'+esc(e.message)+'</td></tr>'}
}
$('#q').addEventListener('input',render);$('#filter').addEventListener('change',render);$('#capScope').addEventListener('change',render);$('#epsSort').addEventListener('change',render);
load();
</script></body></html>"""
    html = html.replace("__HOME__", home_href).replace("__SEARCH__", search_href)
    html = _active_etf_module().add_cafe_navigation(html, "美股", _public_base_path())
    resp = app.response_class(html, mimetype="text/html")
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@app.route("/api/stocklist")
def api_stocklist():
    """給到價提醒的下拉選單用：市值前 300 大的代號與名稱。

    ⚠️ **只讀快取，不連網。** `get_universe()` 會打 Nasdaq，
       這支是使用者一進頁面就會呼叫的，不能讓它觸發外部請求。
       讀不到就回空陣列，前端會顯示「清單載入失敗」。
    """
    if not _valid_app_token(request.headers.get("X-App-Token")):
        return jsonify(error="連線憑證已過期，請重新整理頁面"), 403
    uni = _load_cache("universe.json", None) or []
    return jsonify([{"code": u.get("symbol", ""),
                     "name": u.get("name", ""),
                     "name_zh": zh_company(u.get("symbol", ""), u.get("name", ""))}
                    for u in uni[:300] if u.get("symbol")])


@app.route("/api/quote-more")
def api_quote_more():
    """再抽一張：從尚未出現過的名言中隨機挑一張，回傳渲染好的卡片 HTML。

    ⚠️⚠️ **抽卡範圍要跟著今天的市場階段**，只限「當前階段 ＋ 通用」。
       全庫隨機的話，逆風盤可能抽到「順勢而為」「持有贏家」，
       跟上方的市場階段直接打架 —— 首頁好不容易建立的一致性會破功。
    ⚠️ 池子一律用**中文**名言算索引（英文檔的主題是英文），否則中英會抽到不同卡。
    """
    if not _valid_app_token(request.headers.get("X-App-Token")):
        return jsonify(error="連線憑證已過期，請重新整理頁面"), 403
    import random
    seen = set()
    for x in (request.args.get("seen", "") or "").split(","):
        x = x.strip()
        if x.isdigit():
            seen.add(int(x))
    lang = "en" if request.args.get("lang") == "en" else "zh"
    cards, _ = _quote_set(lang)
    try:
        phase, _s, _d, _b = market_phase_cached()
    except Exception:
        phase = ""
    tags = list(REGIME_TAGS.get(phase or "", [])) + list(GENERIC_TAGS)
    pool = [i for i, c in enumerate(QUOTES)
            if c[1] in tags and i < len(cards) and (i + 1) not in seen]
    if not pool:                       # 這個階段抽完了，不再往全庫擴散
        return jsonify(done=True)
    idx = random.choice(pool)
    author, tag, lines = cards[idx]
    q = {"author": author, "tag": tag, "lines": lines,
         "no": idx + 1, "total": len(cards)}
    return jsonify(html=_quote_card_html(q, extra=True), no=q["no"],
                   remain=len(pool) - 1)


@app.route("/api/deduct", methods=["POST"])
def api_deduct():
    """均線扣抵法：50MA／150MA 要幾個交易日才追得上指定價位。

    ⚠️ **只讀既有快取，不連網。** 指數讀 `nasdaq_index.json`、
       個股讀既有的 `hist_` —— 這頁是使用者一按就跑的，不能觸發外部請求。
    只保留「價格停在目標價」的盤整假設；另附十年 Nasdaq 大盤歷史事件回測。
    """
    if not _valid_app_token(request.headers.get("X-App-Token")):
        return jsonify(error="連線憑證已過期，請重新整理頁面"), 403
    p = request.get_json(silent=True) or {}
    sym = str(p.get("code") or "").strip().upper()
    try:
        price = float(p.get("price")) if p.get("price") not in (None, "") else None
    except (TypeError, ValueError):
        return jsonify(error="價格格式錯誤"), 400
    if price is not None and price <= 0:
        return jsonify(error="價格要大於 0"), 400

    name, closes = "", []
    if not sym or sym in ("COMP", "IXIC", "INDEX", "NASDAQ"):
        sym, name = "COMP", "納斯達克綜合指數"
        idx = _load_cache("nasdaq_index.json", 24 * 365) or {}
        closes = [idx[d] for d in sorted(idx)][-400:]
    else:
        closes = [c for _d, c in (get_history(sym) or [])]
        for u in (_load_cache("universe.json", None) or []):
            if u.get("symbol") == sym:
                name = u.get("name") or sym
                break
    if len(closes) < max(DEDUCT_MAS):
        return jsonify(error="這檔的歷史收盤不足 %d 個交易日，算不出 %dMA 扣抵"
                             % (max(DEDUCT_MAS), max(DEDUCT_MAS))), 400

    last = float(closes[-1])
    target = price if price is not None else last
    try:
        with open(DEDUCTION_INDEX_SEED_FILE, encoding="utf-8") as f:
            index_history = json.load(f) or {}
    except Exception:
        index_history = _load_cache("nasdaq_index.json", None) or {}
    backtest = _deduction_index_backtest(sorted(index_history.items()))
    return jsonify(
        code=sym, name=name or sym, name_zh=(name if sym == "COMP"
                                             else zh_company(sym, name or sym)),
        last=round(last, 2), target=round(target, 2), custom_price=price is not None,
        flat=_ma_deduction(closes, target), backtest=backtest,
        mas=list(DEDUCT_MAS), max_days=DEDUCT_MAX_DAYS)


@app.route("/api/risk", methods=["POST"])
def api_risk():
    """風控頁：一次算最多 5 檔，並附 RS 與飆股結構。

    ⚠️ 會連網抓 OHLC（每檔 12 小時快取一次），所以**必須限制檔數**。
       上限 5 檔與台股版一致 —— 這不是效能考量而已，
       風控本來就該只放在你真的持有的部位上。
    """
    if not _valid_app_token(request.headers.get("X-App-Token")):
        return jsonify(error="連線憑證已過期，請重新整理頁面"), 403
    p = request.get_json(silent=True) or {}
    syms = [str(x).upper().strip() for x in (p.get("symbols") or []) if str(x).strip()]
    syms = list(dict.fromkeys(syms))            # 去重、保順序
    if not syms:
        return jsonify(rows=[])
    if len(syms) > RISK_MAX:
        return jsonify(error="最多只能同時看 %d 檔" % RISK_MAX), 400
    try:
        return jsonify(rows=risk_metrics(syms), atr_period=RISK_ATR_PERIOD,
                       vol_sessions=RISK_VOL_SESSIONS,
                       beta_sessions=RISK_BETA_SESSIONS)
    except Exception as e:
        return jsonify(error="風控資料計算失敗：%s" % str(e)[:80]), 500


@app.route("/alerts")
def retired_alerts_page():
    """到價提醒已下架；舊連結一律回美股首頁。"""
    return redirect(_market_href("/"), code=301)


@app.route("/sw.js")
def service_worker():
    """Service worker。到價推播已下架，這支只負責清掉舊的推播訂閱與未讀計數。

    ⚠️ 網址要保留：已安裝舊版 sw 的瀏覽器會來這裡更新，拿到新版後就會自行清乾淨。
    """
    js = """
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(Promise.all([
  self.clients.claim(),
  self.registration.pushManager && self.registration.pushManager.getSubscription()
    .then(sub => sub && sub.unsubscribe()).catch(() => {}),
  caches.delete('us-push-state')
])));
"""
    resp = app.response_class(js, mimetype="application/javascript")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Service-Worker-Allowed"] = _market_href("/")  # 與 SITE_URL 前綴／manifest.scope 一致
    return resp


@app.route("/")
def index():
    return _render(None)


def _active_etf_module():
    """Load the sibling module without relying on the process working directory."""
    import importlib.util
    import sys
    mod_name = "stock_coffee_us_active_etf"
    cached = sys.modules.get(mod_name)
    if cached is not None:
        return cached
    path = os.path.join(BASE_DIR, "active_etf.py")
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise ImportError("unable to load active_etf.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


@app.route("/active-etfs")
def active_etf_page():
    """US active ETF price-return ranking, chart and disclosed holdings."""
    period = request.args.get("period", "6m")
    if period not in {"1m", "3m", "6m", "1y"}:
        period = "6m"
    try:
        mod = _active_etf_module()
        payload = mod.page_payload(period)
        payload["base_path"] = _public_base_path()
        page = mod.render_page(payload)
    except Exception:
        import logging
        logging.exception("US active ETF page failed")
        page = """<!doctype html><html lang='zh-Hant-TW'><meta charset='utf-8'>
<meta name='viewport' content='width=device-width,initial-scale=1'><title>美股主動式 ETF</title>
<body style='font-family:sans-serif;padding:32px'><h1>美股主動式 ETF</h1><p>資料暫時無法取得，請稍後重試。</p></body></html>"""
    response = app.response_class(page, mimetype="text/html")
    response.headers["Cache-Control"] = "private, no-store"
    return response


try:
    _active_etf_module()._ensure_scheduler()
except Exception:
    pass  # ETF source failures must not prevent the rest of the US site from starting.


# ⚠️ 路由名要把 "/" 換掉（"pro/rs"），Flask 的 endpoint 名不能含斜線。
# Shared short-term view; register before the common page-routing loop.
import sys as _prophet_sys
_prophet_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _prophet_root not in _prophet_sys.path:
    _prophet_sys.path.insert(0, _prophet_root)
import prophet_exit as _prophet_exit
_prophet_exit.register(_prophet_sys.modules[__name__], "us")
import reported_eps as _reported_eps
_reported_eps.register(_prophet_sys.modules[__name__], "us")


for _slug in PAGE_ROUTES:
    app.add_url_rule("/" + _slug, "page_" + _slug.replace("/", "_"),
                     (lambda s=_slug: (lambda: _render(s)))())

@app.route("/pro")
def retired_new_high_page():
    return redirect(_market_href("/screener"), code=302)


@app.route("/robots.txt")
def robots_txt():
    """檢索規則。API、Service Worker 與診斷端點不需要被收錄。

    ⚠️ 不要擋 AI 爬蟲 —— 這個站的流量有一部分會從那裡來（台股版同一個決定）。
    """
    body = ("User-agent: *\n"
            "Allow: /\n"
            "Disallow: /api/\n"
            "Disallow: /sw.js\n"
            "\n"
            "Sitemap: " + SITE_URL + "/sitemap.xml\n")
    return app.response_class(body, mimetype="text/plain")


@app.route("/ads.txt")
def ads_txt():
    """AdSense 授權賣方宣告；由網站根目錄直接回傳純文字。"""
    return app.response_class(
        "google.com, pub-4558422800482658, DIRECT, f08c47fec0942fa0\\n",
        mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap_xml():
    """動態產生 sitemap：首頁、可索引功能頁、文章與隱私權政策。

    ⚠️ `index: False` 的頁面不放進來 —— 送 noindex 又列進 sitemap 是自相矛盾的訊號。
    ⚠️ hreflang 必須**互相對應**（每個網址都列出全部語言版本，含自己），
       否則 Search Console 會報「沒有回傳連結」而整組忽略。
    """
    import html as _h
    today = _utcnow().strftime("%Y-%m-%d")

    def url(loc, lastmod, prio, changefreq, alts=()):
        x = ["  <url>", "    <loc>" + _h.escape(loc) + "</loc>"]
        for hl, href in alts:
            x.append('    <xhtml:link rel="alternate" hreflang="' + hl
                     + '" href="' + _h.escape(href) + '"/>')
        x.append("    <lastmod>" + lastmod + "</lastmod>")
        x.append("    <changefreq>" + changefreq + "</changefreq>")
        x.append("    <priority>" + prio + "</priority>")
        x.append("  </url>")
        return "\n".join(x)

    def pair(loc):
        return [("zh-Hant", loc), ("en", loc + "?lang=en"), ("x-default", loc)]

    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'
             ' xmlns:xhtml="http://www.w3.org/1999/xhtml">']
    parts.append(url(SITE_URL + "/", today, "1.0", "daily", pair(SITE_URL + "/")))
    # 隱私權政策為獨立公開頁；目前沒有真正的英文版，不列 hreflang 以免送出重複內容。
    parts.append(url(SITE_URL + "/privacy", today, "0.3", "yearly"))
    for slug, cfg in PAGE_ROUTES.items():
        if not cfg["index"] or slug == "articles":
            continue
        loc = SITE_URL + "/" + slug
        parts.append(url(loc, today, "0.9", "weekly", pair(loc)))
    arts = _load_articles()
    en_dir = os.path.join(ARTICLES_DIR, "en")
    # 英文版必須每篇都實際存在才建立整組 hreflang；半套翻譯不能送進 sitemap。
    has_en = bool(arts) and os.path.isdir(en_dir) and all(
        os.path.isfile(os.path.join(en_dir, a["id"] + ".md")) for a in arts)
    if arts:
        loc = SITE_URL + "/articles"
        # 英文文章索引沿用 App 的參數網址；`/en/articles` 會 301 到這個正式網址。
        eloc_list = SITE_URL + "/articles?lang=en"
        list_alts = [("zh-Hant", loc), ("x-default", loc)]
        if has_en:
            list_alts.insert(1, ("en", eloc_list))
        parts.append(url(loc, today, "0.8", "weekly", list_alts))
        if has_en:
            parts.append(url(eloc_list, today, "0.6", "weekly", list_alts))
        for a in arts:
            aloc = SITE_URL + "/article/" + quote(a["slug"])
            if has_en:
                eloc = SITE_URL + "/en/article/" + quote(a["slug"])
                alts = [("zh-Hant", aloc), ("en", eloc), ("x-default", aloc)]
                parts.append(url(aloc, a.get("date") or today, "0.7", "monthly", alts))
                parts.append(url(eloc, a.get("date") or today, "0.6", "monthly", alts))
            else:
                parts.append(url(aloc, a.get("date") or today, "0.7", "monthly",
                                 [("zh-Hant", aloc), ("x-default", aloc)]))
    parts.append("</urlset>")
    return app.response_class("\n".join(parts), mimetype="application/xml")


@app.route("/privacy")
def privacy():
    """公開的隱私權政策，讓使用者與 AdSense 審查都能直接查閱。"""
    html = PRIVACY_PAGE.replace(
        "__PRIVACY_CANON__", SITE_URL.rstrip("/") + "/privacy")
    return render_template_string(_apply_market_home_placeholders(html))


PRIVACY_PAGE = r"""<!doctype html><html lang="zh-Hant-TW"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>隱私權政策｜美股咖啡館 US Stock Coffee</title>
<meta name="description" content="美股咖啡館的隱私權、Cookie、推播資料與投資免責聲明。">
<link rel="canonical" href="__PRIVACY_CANON__"><meta name="robots" content="index,follow">
<meta name="google-adsense-account" content="ca-pub-4558422800482658">
<style>:root{--milk:#f1ead9;--foam:#fbf6ec;--grounds:#e4d7c1;--espresso:#33241a;--caramel:#a56c24}*{box-sizing:border-box}html{min-height:100%;background:var(--milk);overscroll-behavior-y:none}body{margin:0;min-height:100vh;min-height:100dvh;background:var(--milk);color:var(--espresso);font-family:-apple-system,BlinkMacSystemFont,"PingFang TC","Noto Sans TC",sans-serif;line-height:1.9;overflow-x:clip;overscroll-behavior-y:none}main{max-width:760px;margin:auto;padding:28px 20px calc(56px + env(safe-area-inset-bottom))}.top{background:var(--espresso);padding:13px 20px}.top a{color:var(--foam);text-decoration:none;font-weight:800}h1{font-size:29px;line-height:1.45}h2{font-size:19px;margin:30px 0 8px;color:var(--caramel)}p,li{font-size:16px}a{color:var(--caramel);font-weight:700}.note{padding:12px 15px;border-radius:var(--radius-element);background:var(--foam);border:1px solid var(--grounds)}.updated{color:#6b5540;font-size:13px}</style>
</head><body><div class="top"><a href="__HOME_HREF__">☕ 美股咖啡館 US Stock Coffee</a></div><main>
<h1>隱私權政策 / Privacy Policy</h1><p class="updated">最後更新：2026 年 9 月 9 日</p>
<p class="note">美股咖啡館提供公開市場資料整理、選股與試算工具。本站不要求建立帳號，並以最少必要資料為原則。</p>
<h2>一、我們處理的資料</h2><p>你在績效試算、觀察清單等工具輸入的內容，原則上儲存在你的瀏覽器裝置中（例如 localStorage），不會因使用這些工具自動傳送給本站。若你主動啟用到價推播，推播訂閱識別碼、股票代號與目標價格會儲存於伺服器，僅用來發送你要求的通知；你可隨時在網站中刪除提醒。</p>
<p>本站使用一枚第一方 Cookie（名稱 <code>sc_vid</code>）統計全站獨立訪客，並分開計算台股與美股咖啡館的近 7 天訪客（只記下造訪的是哪一間咖啡館，不記錄看了哪些頁面）。Cookie 約保存 12 個月、僅限本站網域、設為 HttpOnly，不用於廣告、個人化行銷或轉售，也不與推播識別碼合併。伺服器只保存經過雜湊的識別值與每日彙總數字。你可在瀏覽器設定中刪除這枚 Cookie。</p>
<h2>二、Cookie、廣告與第三方服務</h2><p>本站可能使用 Google AdSense 顯示廣告。Google 與其他第三方廣告供應商可能使用 Cookie 或類似技術，依你造訪本站或其他網站的紀錄提供及衡量廣告。你可在 <a href="https://adssettings.google.com/" rel="noopener noreferrer">Google 廣告設定</a> 管理個人化廣告，並可參閱 <a href="https://policies.google.com/technologies/partner-sites" rel="noopener noreferrer">Google 如何使用合作夥伴網站資料</a>。</p><p>依法需要取得同意的地區，本站將透過適用的同意管理機制提供 Cookie 與個人化廣告選擇。</p>
<h2>三、資料來源與用途</h2><p>股價、公司基本面與總體資料取自公開市場資料與第三方資料服務，僅用於呈現網站功能與維護服務。我們不販售你的個人資料，也不會將推播資料或第一方訪客統計用於行銷目的。</p>
<h2>四、投資免責聲明</h2><p>本站的篩選條件、技術指標、財務數字與文章均為資料整理及教育用途，<strong>不構成投資建議、招攬或保證報酬</strong>。市場投資有風險，請依自己的判斷、投資經驗與風險承受度作出決定。</p>
<h2>五、聯絡與資料刪除</h2><p>如需協助刪除推播提醒，或對本政策有問題，請來信：<a href="mailto:seer51000@gmail.com">seer51000@gmail.com</a>。</p>
<p><a href="__HOME_HREF__">← 回到美股咖啡館</a></p></main></body></html>"""


@app.route("/api/diag")
def api_diag():
    """伺服器端診斷：一次查完「為什麼篩選不出來」的所有可能原因。

    回傳純文字（瀏覽器直接開得起來）。這比在本機猜有用得多 ——
    最關鍵的是**確認 Render 的機房 IP 能不能連上 Nasdaq**：
    Stooq 與 Yahoo 都擋機房 IP，Nasdaq 也可能一樣，
    而那在本機（家用 IP）測是測不出來的。
    """
    import io as _io
    import traceback
    out = _io.StringIO()

    def w(line=""):
        out.write(str(line) + "\n")

    w("=" * 60)
    w("  美股咖啡館 — 伺服器端診斷")
    w("  " + (_utcnow().strftime("%Y-%m-%d %H:%M UTC")))
    w("=" * 60)

    w("\n【環境】")
    w("  程式版本       : %s" % APP_VERSION)
    w("  commit / branch: %s / %s" % (BUILD_COMMIT, BUILD_BRANCH))
    w("  本次服務啟動    : %s" % BUILD_STARTED_AT)
    w("  CACHE_DIR      : %s" % CACHE_DIR)
    w("  磁碟已掛載      : %s" % ("是" if "/opt/render" in CACHE_DIR else
                                  "否 ← 快取每次部署會消失"))
    w("  TW_URL         : %s" % TW_URL)
    try:
        files = os.listdir(CACHE_DIR)
        w("  快取 hist_     : %d 檔" % len([f for f in files if f.startswith("hist_")]))
        w("  快取 fund_     : %d 檔" % len([f for f in files if f.startswith("fund_")]))
        w("  快取大小        : %.1f MB" % (sum(
            os.path.getsize(os.path.join(CACHE_DIR, f)) for f in files) / 1e6))
    except Exception as e:
        w("  快取讀取失敗    : %s" % e)

    w("\n【最近 30 次資料更新】—— 由新到舊，跨部署保留")
    _history = _load_cache(UPDATE_HISTORY_FILE, None) or []
    if not _history:
        w("  尚無紀錄（新版本部署後第一次實際抓取才會寫入）")
    for _row in reversed(_history[-UPDATE_HISTORY_LIMIT:]):
        w("  %(executed_at)s | %(source)s | 最新 %(latest_date)s | %(result)s | %(duration_sec)s 秒" % _row)
        if _row.get("detail"):
            w("    ↳ %s" % _row["detail"])

    w("\n【預抓狀態】")
    for k, v in PREFETCH_STATE.items():
        w("  %-14s : %s" % (k, v))
    w("  最近來源        : %s" % LAST_SOURCE)

    _pft = PREFETCH_STATE.get("thread_obj")
    w("  預抓執行緒      : %s" % ("執行中" if (_pft is not None and _pft.is_alive())
                                 else "已結束／不存在" if _pft is not None else "沒有物件"))

    w("\n【市場階段】")
    try:
        _ph, _do, _d, _b = market_phase_cached()
        _ui = PHASE_UI.get(_ph)
        w("  目前階段        : %s" % ("%s %s（%s）" % (_ui["dot"], _ui["zh"], _do)
                                      if _ui else "unknown ← 缺 breadth 或指數快取"))
        w("  市場寬度        : %s（%% 成分股站上自身 %dMA）"
          % (("%.1f%%" % _b if _b is not None else "—"), BREADTH_MA))
        w("  資料日期        : %s%s"
          % (_d or "—", "" if (_d or "") >= _expected_last_session()
             else "  ← ⚠️ 落後（背景重算中或等下次重試）"))
        _br = _load_cache("breadth.json", 24 * 365) or {}
        _ix = _load_cache("nasdaq_index.json", 24 * 365) or {}
        w("  breadth.json    : %d 天%s" % (len(_br), "" if _br else "  ← 還沒算過"))
        _hs = _load_cache("home_screen.json", 24 * 365) or {}
        _hst = max(_br) if _br else ""
        _hsd = str(_hs.get("as_of") or "")
        w("  本日推薦        : %s%s" %
          (_hsd or "—", "" if not _hst or _hsd >= _hst else "  ← 落後，背景重算中"))
        w("  推薦重算        : %s" % _HOME_REBUILD["note"])
        w("  納斯達克指數     : %d 天%s" % (len(_ix), "" if _ix else "  ← 抓不到"))
        _ixd = max(_ix) if _ix else ""
        w("  指數來源        : %s" % (_INDEX_SRC["name"] or "全部失敗"))
        w("  指數最新日期     : %s%s"
          % (_ixd or "—",
             "" if _ixd >= _expected_last_session()
             else "  ← 落後（FRED 更新有延遲）"))
        w("  COMP 補資料      : %s" % _IDX_TOPUP["note"])
        for _e in _INDEX_SRC["errs"]:
            w("     ✗ %s" % _e)
        w("  判定過程        : %s" % _PHASE_WHY["why"])
        for _st in _PHASE_WHY["steps"]:
            w("     · %s" % _st)
        w("  規則            : 5／10／20／60／120MA 排列；乖離條件連續 %d 日確認"
          % PHASE_CONFIRM_DAYS)
    except Exception as e:
        w("  ❌ %s: %s" % (type(e).__name__, str(e)[:80]))

    w("\n【每日自動更新】")
    # ⚠️ 不要只看 enabled —— 那個旗標設過一次就不會變，執行緒死了它還是「是」。
    #    要看心跳：正常情況每 5 分鐘內一定會更新一次。
    _hb_age = time.time() - (SCHED_STATE.get("heartbeat_ts") or 0)
    _raw = SCHED_STATE.get("env_raw")
    if not SCHED_STATE["enabled"]:
        if not SCHED_STATE.get("thread_started"):
            _health = ("否 ← 環境變數 ENABLE_DAILY_UPDATE=%r，執行緒沒有啟動" % _raw
                       if _raw is not None and _raw != "1"
                       else "否 ← 執行緒建立失敗（看下面骨幹錯誤）")
        else:
            _health = "否 ← 執行緒有啟動但還沒設旗標（剛重啟？或啟動時就死了）"
    elif _hb_age > 600:
        _health = "⚠️ 有啟動但心跳停了 %.0f 分鐘 ← 執行緒可能卡住" % (_hb_age / 60)
    else:
        _health = "是（心跳 %.0f 秒前）" % _hb_age
    w("  排程執行中      : %s" % _health)
    w("  環境變數原始值   : %s" % ("（未設定，預設開啟）" if _raw is None else repr(_raw)))
    w("  執行緒已建立     : %s" % ("是" if SCHED_STATE.get("thread_started") else "否"))
    _th = SCHED_STATE.get("thread_obj")
    w("  執行緒還活著     : %s" % ("是" if (_th is not None and _th.is_alive()) else
                                  "否 ← 已經死了" if _th is not None else "沒有物件"))
    w("  進入函式        : %s" % SCHED_STATE.get("entered_at", "❌ 從來沒進去"))
    w("  讀完紀錄檔      : %s" % SCHED_STATE.get("loaded_at", "❌ 沒讀完"))
    _now_pid = os.getpid()
    w("  import 時 PID   : %d" % IMPORT_PID)
    w("  現在的 PID      : %d（啟動至今 %.0f 秒）"
      % (_now_pid, time.time() - PROCESS_STARTED_TS))
    if _now_pid != IMPORT_PID:
        w("  ⚠️ PID 不一致 → import 之後發生過 fork。")
        w("     這本身沒關係：背景執行緒是在第一個請求時、於本行程啟動的。")
    else:
        w("  ✅ PID 一致（沒有 fork）")
    w("  背景執行緒行程   : %s" % (_BG_PID if _BG_PID else "❌ 還沒啟動"))
    if SCHED_STATE.get("loop_error"):
        w("  ⚠️ 骨幹錯誤     : %s" % SCHED_STATE["loop_error"])
    w("  開始嘗試時間     : 每個美東交易日 %02d:00 ET（收盤後 %d 小時）"
      % (UPDATE_HOUR_ET, UPDATE_HOUR_ET - 16))
    w("  探測策略        : 每 %d 分鐘用 %s 探一次，直到當日收盤出現並完成全量更新"
      % (UPDATE_RETRY_MINUTES, PROBE_SYMBOL))
    w("  下次更新        : %s" % SCHED_STATE["next_run"])
    w("  上次探測        : %s" % SCHED_STATE.get("probe", "—"))
    if SCHED_STATE.get("probe_error"):
        w("  ⚠️ 探測錯誤     : %s" % SCHED_STATE["probe_error"])
    w("  上次更新        : %s" % SCHED_STATE["last_run"])
    w("  上次結果        : %s" % SCHED_STATE["last_result"])
    w("  完成資料日     : %s" % (SCHED_STATE.get("completed_session") or "—"))
    w("  完成美東時間   : %s" % (SCHED_STATE.get("completed_at_et") or "—"))
    # 「成功」現在同時要求探測來源已到目標日；未到會明確顯示「來源延遲」。
    #    全部命中 TTL 快取也會回報成功。所以直接印資料本身有多新。
    try:
        _lat = {}
        for _sy in ("AAPL", "MSFT", "NVDA"):
            _h = _load_cache("hist_%s.json" % _sy, None) or []
            _lat[_sy] = _h[-1][0] if _h else "—"
        _fp = os.path.join(CACHE_DIR, "hist_AAPL.json")
        _age = (time.time() - os.path.getmtime(_fp)) / 3600 if os.path.exists(_fp) else -1
        _exp = _expected_last_session()
        w("  應該要有的交易日 : %s（美東 %02d:00 後才算）" % (_exp, UPDATE_HOUR_ET))
        # ⚠️ 只數「現在的股票池」。cache 裡會有以前抓過、現在已經跌出前 300 大的
        #    殘留檔案，它們永遠不會被更新 —— 一起算進來會虛報成「265 檔落後」。
        _uni = {u["symbol"].upper() for u in (get_universe(300) or [])}
        _behind, _orphan = [], 0
        for _f in os.listdir(CACHE_DIR):
            if not _f.startswith("hist_"):
                continue
            _sym = _f[5:-5]
            if _sym not in _uni:
                _orphan += 1
                continue
            _r = _load_cache(_f, None) or []
            if not _r or str(_r[-1][0]) < _exp:
                _behind.append(_sym)
        w("  股票池落後      : %d / %d 檔%s"
          % (len(_behind), len(_uni),
             ("　例如 " + "、".join(sorted(_behind)[:8])) if _behind else "  ✅ 全部到齊"))
        w("  池外殘留檔案     : %d 檔（已跌出前 300 大，不會更新也不影響篩選）" % _orphan)
        w("  等待重試        : %d 檔抓失敗（%.0f 分鐘後重試）"
          % (len(_HIST_FAILED), HIST_RETRY_FAIL_MINUTES))
        # ⚠️ 拆股護欄：只印「觀察到的事實」，不要替讀的人斷定是拆股還是崩盤（見 5.13）。
        if SPLIT_NOTES:
            w("  價格斷層        : %d 檔" % len(SPLIT_NOTES))
            for _k, _v in sorted(SPLIT_NOTES.items())[:8]:
                w("      %-18s %s" % (_k.replace("hist_", "").replace(".json", ""), _v))
        else:
            w("  價格斷層        : 無（沒有偵測到疑似拆股的價格跳動）")
        w("  快取最新交易日   : %s%s"
          % ("　".join("%s %s" % (k, v) for k, v in _lat.items()),
             "" if all(v >= _exp for v in _lat.values()) else "  ← ⚠️ 落後了"))
        # ⚠️ mtime 只是參考。新舊判斷已改成比對「最後一個交易日」，
        #    mtime 再新，只要日期落後一樣會重抓。
        w("  hist_AAPL 寫入   : %.1f 小時前（僅供參考，不是新舊判斷依據）" % _age)
    except Exception as _e:
        w("  快取新鮮度      : ❌ %s" % _e)
    w("  紀錄檔          : %s（%s）" % (
        SCHED_FILE,
        "已存在，重啟後仍看得到上次更新" if os.path.exists(SCHED_FILE)
        else "尚未產生 ← 還沒跑過第一次自動更新"))

    w("\n【對外連線】—— 這一段最關鍵")
    tests = [
        ("Nasdaq 股票清單", lambda: len(_get(NASDAQ_SCREENER, timeout=40, tries=1)
                                        .json().get("data", {}).get("rows", []))),
        # ⚠️ 印「最後三天」而不是筆數。筆數是 801 這種數字，看起來很健康，
        #    卻完全看不出資料停在哪一天 —— 資料卡在舊日期時筆數一樣正常。
        ("Nasdaq 歷史報價 AAPL（整段）",
         lambda: "…".join("%s %.2f" % r for r in _hist_nasdaq("AAPL")[-3:])),
        ("Nasdaq 歷史報價 AAPL（增量，從快取最後一天起）",
         lambda: (lambda _c: "…".join("%s %.2f" % r for r in
                                      _hist_nasdaq("AAPL", _c[-1][0])[-3:])
                  + "　（快取最後一天 %s）" % _c[-1][0]
                  if _c else "快取是空的")(_load_cache("hist_AAPL.json", None) or [])),
        # ⚠️ 伺服器是 UTC。UTC 的「今天」在美東還是昨天下午，
        #    抓資料時 todate 用哪一天會差一個交易日。
        ("伺服器現在時間",
         lambda: (lambda _u, _o: "UTC %s ／ 美東 %s（時差 %d 小時）"
                  % (_u.strftime("%Y-%m-%d %H:%M"),
                     (_u - timedelta(hours=_o)).strftime("%Y-%m-%d %H:%M"), _o))
                 (_utcnow(), _et_offset_hours(_utcnow()))),
        ("Nasdaq 季報 AAPL", lambda: str(get_fundamentals("AAPL", max_age_hours=0))[:90]),
    ]
    for name, fn in tests:
        t0 = time.time()
        try:
            r = fn()
            w("  ✅ %-22s %s（%.1f 秒）" % (name, r, time.time() - t0))
        except Exception as e:
            w("  ❌ %-22s %s: %s" % (name, type(e).__name__, str(e)[:120]))
            w("     %s" % traceback.format_exc().strip().split("\n")[-1][:120])

    w("\n【實跑一次小型篩選】市值前 150 大 / 50MA / 站上 / 不限排列")
    try:
        t0 = time.time()
        res = screen_watchlist(150, ma=50, direction="above", days=1, align="none")
        w("  耗時 %.0f 秒｜資料日期 %s｜符合 %d 檔"
          % (time.time() - t0, res.get("as_of"), len(res.get("rows", []))))
        w("  現價欄位        : %s"
          % ("已附加（盤中）" if res.get("quote", {}).get("ts")
             else "未附加（休市，符合預期）" if res.get("quote", {}).get("open") is False
             else "未附加 ← 盤中卻沒抓到，值得查"))
        w("    %-6s %-18.18s %8s %8s %7s  %s"
          % ("代號", "名稱", "收盤", "現價", "乖離", "創新高"))
        for r in res.get("rows", [])[:5]:
            w("    %-6s %-18.18s %8.2f %8s %+6.2f%%  %s"
              % (r["symbol"], r.get("name_zh") or r["name"], r["price"],
                 ("%.2f" % r["last"]) if r.get("last") is not None else "—",
                 r["gap"], r.get("new_high") or "-"))
        if not res.get("rows"):
            w("  ⚠️ 沒有任何結果 —— 多半是股價抓不到（看上面對外連線那段）")
    except Exception as e:
        w("  ❌ 篩選拋出例外: %s: %s" % (type(e).__name__, str(e)[:150]))
        w(traceback.format_exc()[-800:])

    try:
        w(_visitor_stats_mod().format_diag_report().rstrip("\n"))
    except Exception as e:
        w("\n【獨立訪客】讀取失敗：%s" % e)

    w("\n" + "=" * 60)
    w("  把整份輸出貼給 Claude")
    w("=" * 60)
    return app.response_class(out.getvalue(), mimetype="text/plain; charset=utf-8")


@app.route("/icon.png")
@app.route("/apple-touch-icon.png")
@app.route("/apple-touch-icon-precomposed.png")
@app.route("/icon-192.png")
@app.route("/icon-512.png")
def icon():
    """網站圖示。與台股版用同一張（咖啡杯 + 紅K笑臉）—— 同一個品牌家族。"""
    p = os.path.join(BASE_DIR, "icon.png")
    if not os.path.exists(p):
        return "", 404
    from flask import send_file
    resp = send_file(p, mimetype="image/png")
    # 長快取沒問題 —— 要換圖時把 head 裡的 ?v= 版本號加一即可。
    # ⚠️ Chrome 的 favicon 快取跟一般 HTTP 快取是分開的，強制重新整理清不掉，
    #    只有「換一個網址」才會讓它重抓，所以版本號是必要的。
    resp.headers["Cache-Control"] = "public, max-age=604800"
    return resp


@app.route("/.well-known/assetlinks.json")
def assetlinks():
    """Google Play TWA 的 Digital Asset Links 驗證檔。

    為什麼美股版也要有：TWA 只信任 assetlinks 驗證過的網域。
    us.stock-coffee.com 對 App 來說是**不同來源**，沒驗證過的話，
    從台股版點過來會被丟進 Custom Tab —— 那就是使用者看到的網址列。

    設定：Render → Environment 加上與台股版**完全相同**的
    TWA_PACKAGE 與 TWA_FINGERPRINT（同一個 App、同一組簽章）。
    另外 TWA 專案的 twa-manifest.json 要把本網域加進 additionalTrustedOrigins。
    """
    pkg = os.environ.get("TWA_PACKAGE", "")
    fps = []
    for k in sorted(os.environ):
        if k.startswith("TWA_FINGERPRINT"):
            fps += [f.strip() for f in os.environ[k].split(",") if f.strip()]
    seen = set()
    fps = [f for f in fps if not (f in seen or seen.add(f))]
    if not pkg or not fps:
        return jsonify([]), 200
    return jsonify([{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {"namespace": "android_app", "package_name": pkg,
                   "sha256_cert_fingerprints": fps},
    }])


@app.route("/manifest.json")
def manifest():
    return jsonify({
        "name": "美股咖啡館",
        "short_name": "美股咖啡館",
        "description": "美股選股工具：用 10/20/50/150 日均線與均線排列篩選市值前 300 大美股。",
        "start_url": _market_href("/"),
        "id": _market_href("/"),
        # 合併站後品牌首頁 / 與 /tw/ 同網域。scope 必須是 "/"，否則從美股
        # App 進首頁或台股會離開 PWA 範圍、冒出瀏覽器網址列。
        "scope": "/",
        "lang": "zh-Hant-TW",
        "display": "standalone",
        "orientation": "portrait",
        "categories": ["finance", "productivity"],
        "background_color": "#F1EAD9",
        "theme_color": "#33241A",
        "icons": [
            {"src": _market_href("/icon.png?v=2"), "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": _market_href("/icon.png?v=2"), "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": _market_href("/icon.png?v=2"), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    })


@app.route("/api/screen", methods=["POST"])
def api_screen():
    if not _valid_app_token(request.headers.get("X-App-Token")):
        return jsonify(error="連線憑證已過期，請重新整理頁面"), 403
    p = request.get_json(silent=True) or {}
    if p.get("home_cache"):
        cached = _load_cache("home_screen.json", None) or {}
        result = cached.get("result")
        if result:
            jid = uuid.uuid4().hex[:12]
            now = time.time()
            JOBS[jid] = {"status": "完成", "done": True, "progress": 100,
                         "result": result, "_created_ts": now, "_ended_ts": now}
            return jsonify(job=jid)
    params = {
        "universe_n": int(p.get("universe_n") or 150),
        "ma": int(p.get("ma") or 50),
        "direction": "below" if p.get("direction") == "below" else "above",
        "days": 3 if int(p.get("days") or 1) == 3 else 1,
        "match": "all" if p.get("match") == "all" else "any",
        "align": p.get("align") or "none",
        "eps_halves": bool(p.get("eps_halves")),
        "valuation": bool(p.get("valuation")),
        "structure_history": bool(p.get("structure_history")),
    }
    if params["universe_n"] not in (150, 300):
        return jsonify(error="股票範圍不支援"), 400
    if params["ma"] not in MA_SET:
        return jsonify(error="均線週期不支援"), 400
    if params["align"] not in ALIGN_NAMES:
        return jsonify(error="均線排列條件不支援"), 400
    return jsonify(job=start_job(screen_watchlist, params))


@app.route("/api/breakout-structure")
def api_breakout_structure():
    """六個月～五年的 U 型底／杯柄候選；只讀離線回測種子。"""
    data = get_breakout_structure_screen(
        request.args.get("period", "5y"), request.args.get("status", "all_stages"),
        request.args.get("pattern", "u_or_cup"), request.args.get("sector", "all"))
    if not data.get("universe"):
        return jsonify(ok=False, error="飆股結構資料尚未建立"), 503
    return jsonify(ok=True, **data)


@app.route("/api/pullback", methods=["POST"])
def api_pullback():
    if not _valid_app_token(request.headers.get("X-App-Token")):
        return jsonify(error="連線憑證已過期，請重新整理頁面"), 403
    p = request.get_json(silent=True) or {}
    params = {
        "universe_n": int(p.get("universe_n") or 150),
        "ma": int(p.get("ma") or 50),
        "band": 3.0,
        "align": p.get("align") or "none",
        "eps_halves": bool(p.get("eps_halves")),
        "valuation": bool(p.get("valuation")),
        "structure_history": bool(p.get("structure_history")),
    }
    if params["universe_n"] not in (150, 300):
        return jsonify(error="股票範圍不支援"), 400
    if params["ma"] not in MA_SET:
        return jsonify(error="均線週期不支援"), 400
    if params["align"] not in ALIGN_NAMES:
        return jsonify(error="均線排列條件不支援"), 400
    return jsonify(job=start_job(screen_pullback, params))


@app.route("/api/leverage", methods=["POST"])
def api_leverage():
    """QLD 逐月績效。⚠️ 只抓月資料、不跑篩選，所以直接回結果、不用背景工作。"""
    if not _valid_app_token(request.headers.get("X-App-Token")):
        return jsonify(error="連線憑證已過期，請重新整理頁面"), 403
    try:
        data = get_leverage_monthly()
    except Exception as e:
        return jsonify(error=str(e)), 500
    if not data.get("rows"):
        # ⚠️ 沒資料時說「在準備」並回 200，不要回 500 —— 後者看起來像壞掉。
        #    （雖然這裡只打 1 次 Nasdaq，風險比台股的 28 次低很多，
        #      但回應語意要一致，見 PROJECT_CONTEXT「外部 API 不能掛在請求上」。）
        return jsonify(pending=True, error="資料準備中，請稍後重新整理")
    return jsonify(data)


# ⚠️ 舊路由保留回 410，讓還開著舊頁面的瀏覽器拿到明確答案，而不是 404 或靜默失敗。
@app.route("/api/consolidation", methods=["POST"])
def api_consolidation_gone():
    return jsonify(error="此功能已由『正2 逐月績效』取代"), 410


@app.route("/api/pro/new-high", methods=["POST"])
def api_pro_new_high():
    if not _valid_app_token(request.headers.get("X-App-Token")):
        return jsonify(error="連線憑證已過期，請重新整理頁面"), 403
    p = request.get_json(silent=True) or {}
    try:
        days = int(p.get("days") or 1)
    except (TypeError, ValueError):
        return jsonify(error="篩選日數格式錯誤"), 400
    if days not in (1, 3, 5):
        return jsonify(error="篩選日數只支援近一日、近三日或近五日"), 400
    return jsonify(job=start_job(screen_pro_new_high, {"days": days}))


@app.route("/api/pro/rs", methods=["POST"])
def api_pro_rs():
    if not _valid_app_token(request.headers.get("X-App-Token")):
        return jsonify(error="連線憑證已過期，請重新整理頁面"), 403
    p = request.get_json(silent=True) or {}
    try:
        period, threshold = int(p.get("period") or 60), int(p.get("threshold") or 90)
    except (TypeError, ValueError):
        return jsonify(error="RS 參數格式錯誤"), 400
    if period not in RS_PERIODS:
        return jsonify(error="RS 期間只支援 20、60、120 或 250 日"), 400
    if threshold not in (80, 90, 95):
        return jsonify(error="RS 門檻只支援 80、90 或 95"), 400
    return jsonify(job=start_job(screen_pro_rs, {
        "period": period, "threshold": threshold,
        "structure_history": bool(p.get("structure_history"))}))


@app.route("/api/canslim", methods=["POST"])
def api_canslim():
    if not _valid_app_token(request.headers.get("X-App-Token")):
        return jsonify(error="連線憑證已過期，請重新整理頁面"), 403
    p = request.get_json(silent=True) or {}
    return jsonify(job=start_job(screen_canslim, {"force": bool(p.get("force"))}))


@app.route("/api/growth")
def api_growth():
    """長期成長股列表。公開唯讀，資料隨程式部署（見 `get_growth`）。"""
    d = get_growth()
    if d.get("error"):
        return jsonify(error=d["error"]), 503
    # 個股頁只涵蓋目前市值前 300 大；十年榜有已掉出的股票，只替有頁面的代號加連結。只讀快取。
    top = _load_cache("universe.json", None) or []
    return jsonify(dict(d, stock_pages=[str(u.get("symbol") or "").upper() for u in list(top)[:300]]))


@app.route("/api/outperform")
def api_outperform():
    """市值前 300 大近 5／10／20／60 日跑贏納斯達克的個股。只讀快取。"""
    try:
        return jsonify(get_outperform())
    except Exception as e:
        return jsonify(error=str(e)), 503


@app.route("/api/industries")
def api_industries():
    """產業強弱排名、四象限與 Sector 領先股；只讀背景快取。"""
    data = get_industry_analysis()
    if not data.get("industries"):
        return jsonify(ok=False, error="產業分析正在背景建立中"), 503
    return jsonify(ok=True, **data)


@app.route("/api/macro")
def api_macro():
    """美國公債殖利率與累積 CPI；落後超過一個平日時每小時重試。"""
    try:
        return jsonify(_us_rate_inflation_data())
    except Exception as exc:
        return jsonify(error=str(exc), items=[]), 503


@app.route("/api/fed-policy")
def api_fed_policy():
    """聯準會與財政部官方資料快照；公開唯讀且不在請求中連外。"""
    data = _load_cache(FED_POLICY_CACHE_FILE, None) or {}
    if not data:
        return jsonify(pending=True, error="官方政策資料正在背景整理"), 202
    return jsonify(data)


@app.route("/api/fed-funding")
def api_fed_funding():
    """Public cached diagnostics; no upstream calls on page/API requests."""
    cached = _load_cache(FED_POLICY_CACHE_FILE, None) or {}
    funding = cached.get("funding") or {}
    if not (funding.get("spread") or funding.get("tga_reserves")):
        return jsonify(pending=True, error="官方融資資料正在背景整理"), 202
    return jsonify(**funding, fetched_at=cached.get("fetched_at"), errors=cached.get("errors", []))


@app.route("/api/leverage-watch")
def api_leverage_watch():
    """Seven independently dated observations, from scheduler cache."""
    cached = _load_cache(FED_POLICY_CACHE_FILE, None) or {}
    payload = cached.get("leverage_watch") or {}
    if not payload:
        return jsonify(pending=True, recognized_count=7, skipped_count=0), 202
    return jsonify(**payload, fetched_at=cached.get("fetched_at"))


@app.route("/api/market-years")
def api_market_years():
    """我的績效：納斯達克綜合指數最近兩年報酬與同期 CPI。"""
    try:
        daily = get_nasdaq_index()
        points = sorted((date, float(value)) for date, value in daily.items())
        if not points:
            raise ValueError("查無納斯達克綜合指數資料")
        latest_year = int(points[-1][0][:4])
        years = [latest_year - 1, latest_year]
        month_end = {}
        for date, value in points:
            month_end[date[:7]] = (date, value)
        cpi = _us_cpi_for_years(years)
        output = []
        for year in years:
            prev = month_end.get("%04d-12" % (year - 1))
            monthly, prior = [], prev
            for month in range(1, 13):
                current = month_end.get("%04d-%02d" % (year, month))
                if current and prior:
                    monthly.append({"month": month,
                                    "return": round((current[1] / prior[1] - 1) * 100, 2)})
                if current:
                    prior = current
            year_points = [point for key, point in month_end.items()
                           if key.startswith("%04d-" % year)]
            if not prev or not year_points:
                continue
            last = year_points[-1]
            c = cpi.get(str(year), {})
            output.append({"year": year, "monthly": monthly,
                           "annual_return": round((last[1] / prev[1] - 1) * 100, 2),
                           "cpi": c.get("value"), "cpi_period": c.get("period"),
                           "cpi_full_year": c.get("full_year", False)})
        return jsonify(years=output, index="Nasdaq Composite")
    except Exception as exc:
        return jsonify(error=str(exc), years=[]), 503


@app.route("/api/job/<job_id>")
def api_job(job_id):
    _cleanup_jobs()
    with _JOBS_LOCK:
        j = JOBS.get(job_id)
    if not j:
        return jsonify(error="查無此工作"), 404
    return jsonify(j)


@app.route("/api/data-health")
def api_data_health():
    """前端與維運共用的唯讀資料健康端點。"""
    return jsonify(_data_health_snapshot())


@app.route("/healthz")
def healthz():
    """Render 與 CI 使用的輕量存活檢查；不連外、不啟動資料抓取。"""
    return jsonify(status="ok", build=_build_info())


@app.route("/api/version")
def api_version():
    return jsonify(_build_info())


@app.route("/api/prefetch-status")
def api_prefetch_status():
    st = dict(PREFETCH_STATE)
    st["build"] = _build_info()
    st["health"] = _data_health_snapshot()
    # 執行緒物件只供同一 process 的診斷，不能交給 jsonify；背景預抓啟動後若
    # 直接序列化會讓正式站這支端點固定回 500。
    st.pop("thread_obj", None)
    st["source"] = dict(LAST_SOURCE)
    st["memory"] = _memory_info()
    _cleanup_jobs()
    with _JOBS_LOCK:
        jobs = list(JOBS.values())
        peaks = [float(j["memory_peak_mb"]) for j in jobs
                 if j.get("memory_peak_mb") is not None]
        st["jobs"] = {
            "active": sum(1 for j in jobs if not j.get("done")),
            "retained": len(jobs),
            "heavy_running": _HEAVY_GATE.locked(),
            "heavy_owner": _HEAVY_OWNER.get("kind"),
            "highest_recent_peak_mb": max(peaks) if peaks else None,
        }
    # cache_dir 用來確認 Render 的持久化磁碟有沒有掛上 ——
    # 若顯示的是專案目錄而不是磁碟路徑，代表 CACHE_DIR 沒設，
    # 快取會在每次部署後消失，等於每次都要重新預抓 6 分鐘。
    st["cache_dir"] = CACHE_DIR
    st["disk_mounted"] = "/opt/render" in CACHE_DIR
    schedule = dict(SCHED_STATE)
    schedule.pop("thread_obj", None)
    st["schedule"] = schedule
    st["macro_schedule"] = dict(MACRO_STATE)
    st["eps_forecast_schedule"] = dict(EPS_FORECAST_MAINT_STATE)
    st["reported_eps_schedule"] = dict(REPORTED_EPS_STATE)
    try:
        files = os.listdir(CACHE_DIR)
        st["cached_symbols"] = len([f for f in files if f.startswith("hist_")])
        st["cached_fundamentals"] = len([f for f in files if f.startswith("fund_")])
        st["cache_mb"] = round(sum(
            os.path.getsize(os.path.join(CACHE_DIR, f)) for f in files) / 1e6, 1)
    except Exception:
        pass
    return jsonify(st)


# ---------------------------------------------------------------- 背景執行緒
#
# ⚠️⚠️ **不要在模組載入時直接 start()。**
#
# 實測（2026-08-04，Render）：`import 時 PID 40 / 現在的 PID 43`。
# 也就是 import 之後發生了 fork —— 而 **fork 不會複製執行緒**。
# 子行程繼承了「執行緒跑過」的所有痕跡（enabled=True、心跳、entered_at），
# 執行緒本身卻留在父行程。症狀極度誤導：
#   · 旗標與心跳看起來正常，執行緒早就不在
#   · 預抓永遠停在 fork 當下那一格，done 永遠 False
#   · **完全沒有錯誤訊息**，因為沒有任何東西出錯，它只是不存在
#
# gunicorn `--preload` 是最常見的原因，但**這個服務沒有開 preload、
# 也沒有 gunicorn.conf.py**，代表 fork 來自平台包裝或其他我們控制不到的地方。
# 所以不要去猜是誰 fork 的 —— 改成「**在真正服務請求的行程裡才啟動**」，
# 不管中間 fork 幾次都不會有事。
#
# 用 PID 當鍵而不是布林旗標：布林值會被 fork 一起複製過去，
# 子行程會以為自己已經啟動過。

_BG_LOCK = threading.Lock()
_BG_PID = None


def _ensure_background():
    """在當前行程啟動背景執行緒。可重複呼叫，每個行程只會真的做一次。"""
    global _BG_PID
    pid = os.getpid()
    if _BG_PID == pid:
        return
    with _BG_LOCK:
        if _BG_PID == pid:          # 雙重檢查：多執行緒同時進來
            return
        _BG_PID = pid
        if os.environ.get("ENABLE_PREFETCH", "1") == "1":
            try:
                t = threading.Thread(target=lambda: prefetch(300), daemon=True)
                t.start()
                PREFETCH_STATE["thread_obj"] = t
            except Exception as e:
                PREFETCH_STATE["stage"] = "❌ 執行緒建立失敗 %s" % e
        if (ENV_DAILY_RAW or "1") == "1":
            try:
                t2 = threading.Thread(target=_daily_updater, daemon=True)
                t2.start()
                SCHED_STATE["thread_started"] = True
                SCHED_STATE["thread_obj"] = t2
            except Exception as e:
                SCHED_STATE["loop_error"] = "執行緒建立失敗 %s: %s" % (type(e).__name__, e)
            try:
                t3 = threading.Thread(target=_macro_updater, name="macro-updater", daemon=True)
                t3.start()
                MACRO_STATE["thread_started"] = True
            except Exception as e:
                MACRO_STATE["last_result"] = "排程啟動失敗：%s" % str(e)[:100]
        if os.environ.get("ENABLE_EPS_FORECAST_MAINTENANCE", "1") == "1":
            try:
                t4 = threading.Thread(
                    target=_eps_forecast_maintenance,
                    name="eps-forecast-maintenance",
                    daemon=True,
                )
                t4.start()
                EPS_FORECAST_MAINT_STATE["thread_started"] = True
            except Exception as e:
                EPS_FORECAST_MAINT_STATE["last_result"] = (
                    "EPS 維護排程啟動失敗：%s" % str(e)[:100]
                )


@app.before_request
def _bg_boot():
    # ⚠️ 這裡要夠便宜：每個請求都會經過。命中時只是一次整數比較。
    if _BG_PID != os.getpid():
        _ensure_background()


ENV_DAILY_RAW = os.environ.get("ENABLE_DAILY_UPDATE")
SCHED_STATE["env_raw"] = ENV_DAILY_RAW
SCHED_STATE["thread_started"] = False

# 本機直接跑（python app.py）時沒有 fork，立刻啟動比等第一個請求好。
if __name__ == "__main__":
    _ensure_background()

# 每日自動更新。設 ENABLE_DAILY_UPDATE=0 可關閉（本機開發時通常會關）。
# ⚠️ 把「環境變數的原始值」與「執行緒有沒有真的啟動」分開記下來。
#    以前診斷只看得到 enabled 旗標，就自己推論成「一定是被設成 0」——
#    但旗標是 False 也可能是執行緒根本沒被建立、或建立了卻在設旗標前就死掉。
#    三種原因症狀一樣，不記錄就只能猜。



if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5002))
    print("美股咖啡館 → http://127.0.0.1:%d" % port)
    app.run(host="0.0.0.0", port=port, debug=False)
