# -*- coding: utf-8 -*-
"""
台股策略選股器
選單一：強勢股篩選（均線篩選）
選單二：大盤晴雨表（籌碼面融資 + 技術面均線 + 危機入市）
選單三：飆股拉回找買點
啟動: python3 app.py  → 瀏覽器開 http://127.0.0.1:5001
資料來源：TWSE(主) + FinMind(備援) + MOPS(EPS)
"""
import csv
import hashlib
import hmac
import io
import json
import math
import os
import re
import uuid
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import wraps
from html import escape as html_escape, unescape as html_unescape
from urllib.parse import urlparse, quote, urljoin
from zoneinfo import ZoneInfo

import pandas as pd
import numpy as np
import requests
import holidays
from flask import Flask, jsonify, render_template_string, request, redirect

# FinMind 備援（可選）：申請免費 token 後填入，可提高流量上限
FINMIND_TOKEN = os.environ.get("FINMIND_TOKEN", "")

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
def _tpe_now():
    """台北時間的 naive datetime。

    ⚠️⚠️ **伺服器是 UTC，不要用 `_tpe_now()` 判斷台股的日期或時間。**
    2026-08-03 實測 Render 上 `_tpe_now()` 回傳 UTC 14:33，而台北是 22:33。
    後果例如：`_get_day_closes()` 用 `hour >= 15` 判斷「收盤後、資料已定案」，
    在 UTC 伺服器上會變成台北 23:00 —— 台北 15:00～23:00 之間每次預抓都會
    重抓當日全市場收盤（一次要 sleep 1.2 秒的重量級呼叫）。

    全檔統一用這個。唯一的例外是診斷頁刻意要顯示「伺服器本地時間」。
    """
    return datetime.utcnow() + timedelta(hours=8)


APP_VERSION = "2026.09.18.6"
BUILD_COMMIT = (os.environ.get("RENDER_GIT_COMMIT") or "local")[:12]
BUILD_BRANCH = os.environ.get("RENDER_GIT_BRANCH") or "local"
BUILD_STARTED_AT = _tpe_now().strftime("%Y-%m-%d %H:%M TPE")
CORPORATE_ACTIONS_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "corporate_actions_seed.json")
_CORPORATE_ACTIONS_MEMO = {"mtime": None, "events": {}, "meta": {}}
BREAKOUT_STRUCTURE_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "breakout_structure_seed.json")
BREAKOUT_STRUCTURE_CACHE = "breakout_structure_seed_v4.json"
_BREAKOUT_STRUCTURE_MEMO = {"mtime": None, "path": None, "rows": {}, "meta": {}}
INDUSTRY_TAXONOMY_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "industry_taxonomy_seed.json")
_INDUSTRY_TAXONOMY_MEMO = {"mtime": None, "data": {}}
DEDUCTION_INDEX_SEED_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "deduction_index_10y_seed.json")


def _build_info():
    return {"version": APP_VERSION, "commit": BUILD_COMMIT,
            "branch": BUILD_BRANCH, "started_at": BUILD_STARTED_AT}


def _build_badge_html():
    return ("<div class='site-version'>Version %s · commit %s · 本次服務啟動 %s</div>"
            % (APP_VERSION, BUILD_COMMIT, BUILD_STARTED_AT))

app = Flask(__name__)


def _visitor_stats_mod():
    import sys
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    if root not in sys.path:
        sys.path.insert(0, root)
    import visitor_stats
    return visitor_stats


_visitor_stats_mod().attach(app, market="tw")


@app.after_request
def _compress_and_cache(resp):
    """① 文字類回應做 gzip（HTML 68KB → 約 18KB）
    ② 靜態圖檔給長快取，回訪不用重抓"""
    try:
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0]
        if ctype in ("image/png", "image/x-icon", "image/jpeg", "image/svg+xml"):
            resp.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
            return resp
        # ⚠️⚠️ **HTML 與 JSON 一律不快取。**
        #   HTML 是伺服器端渲染的，裡面烤著兩個會過期的東西：
        #     ① 當日名言 → 被快取住就天天看到同一句（2026-08-04 使用者回報）
        #     ② APP_TOKEN → **只有 24 小時效期**，快取過夜就會 403、篩選整個失效
        #   沒設 Cache-Control 時瀏覽器會用「啟發式快取」自行決定存多久，
        #   Cloudflare 與 App 內的 WebView 也可能存 —— 一定要明講不要存。
        if ctype in ("text/html", "application/json"):
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            resp.headers["Pragma"] = "no-cache"
        if ctype in ("text/html", "application/json", "application/javascript",
                     "text/css", "text/plain"):
            if "gzip" not in (request.headers.get("Accept-Encoding") or "").lower():
                return resp
            if resp.direct_passthrough or resp.headers.get("Content-Encoding"):
                return resp
            data = resp.get_data()
            if len(data) < 1024:          # 太小不值得壓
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

# 可用環境變數 CACHE_DIR 指到 Render 的持久化磁碟，讓快取跨部署保留
CACHE_DIR = os.environ.get("CACHE_DIR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "cache")
os.makedirs(CACHE_DIR, exist_ok=True)

HEADERS = {"User-Agent": "Mozilla/5.0"}


def _get_json(url, timeout=30, tries=3, wait=1.5):
    """帶重試的 GET → JSON。TWSE 偶爾會 Connection reset by peer，
    重試並遞增等待可大幅降低失敗率。全部失敗才拋出。"""
    last = None
    for i in range(tries):
        try:
            r = requests.get(url, headers=HEADERS, timeout=timeout)
            return r.json()
        except Exception as e:
            last = e
            if i < tries - 1:
                time.sleep(wait * (i + 1))
    raise last

# ---------------- API 防護：App token + 來源檢查 + 流量限制 ----------------
# 建議在 Render 設 APP_SECRET（任意長字串）；ALLOWED_HOSTS 可留空自動用本站網域
APP_SECRET = os.environ.get("APP_SECRET", "tw-stock-change-this-secret")
ALLOWED_HOSTS = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()]
RATE_MAX_PER_MIN = int(os.environ.get("RATE_MAX_PER_MIN", "120"))
_RATE = {}


def make_app_token():
    """簽發 24 小時有效的 App token，隨頁面一起下發"""
    exp = str(int(time.time()) + 24 * 3600)
    sig = hmac.new(APP_SECRET.encode(), exp.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{exp}.{sig}"


def _valid_app_token(tok):
    try:
        exp, sig = tok.split(".", 1)
        if int(exp) < time.time():
            return False
        good = hmac.new(APP_SECRET.encode(), exp.encode(), hashlib.sha256).hexdigest()[:32]
        return hmac.compare_digest(sig, good)
    except Exception:
        return False


def _rate_ok(ip):
    now = time.time()
    q = _RATE.setdefault(ip, [])
    while q and q[0] < now - 60:
        q.pop(0)
    if len(q) >= RATE_MAX_PER_MIN:
        return False
    q.append(now)
    return True


def guard(f):
    """保護 API：流量限制 + 拒絕外站瀏覽器呼叫 + 驗證 App token"""
    @wraps(f)
    def wrapper(*args, **kwargs):
        ip = (request.headers.get("X-Forwarded-For", request.remote_addr or "")
              .split(",")[0].strip())
        if not _rate_ok(ip):
            return jsonify(error="too many requests"), 429
        origin = request.headers.get("Origin", "")
        if origin:  # 有帶 Origin 且非本站 → 擋掉（防其他網站直接用你的 API）
            oh = urlparse(origin).hostname or ""
            host = request.host.split(":")[0]
            allowed = set(ALLOWED_HOSTS) | {host, "localhost", "127.0.0.1"}
            if oh not in allowed:
                return jsonify(error="forbidden origin"), 403
        if not _valid_app_token(request.headers.get("X-App-Token", "")):
            return jsonify(error="invalid app token"), 401
        return f(*args, **kwargs)
    return wrapper

# ---------------- 名言（quotes/ 資料夾，新增作者只要丟 .md 檔） ----------------

QUOTES_DIR = os.environ.get("QUOTES_DIR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "quotes")


def _load_quotes(lang="zh"):
    """讀名言檔，回傳卡片清單 [(作者, 主題, [句子...]), ...]。
    lang="zh" → quotes/*.md；lang="en" → quotes/en/*.md（同檔名對應同一位作者）。
    front-matter：author（顯示名）、full（完整介紹）、mode（single=一句一卡／
    group=一主題一卡）。內文用 `## 主題` 分段，每行一句。
    依檔名排序，結果快取於記憶體（改檔案後重啟或重新部署即生效）。"""
    base = QUOTES_DIR if lang == "zh" else os.path.join(QUOTES_DIR, "en")
    cards, sources = [], []
    if not os.path.isdir(base):
        return cards, sources
    QUOTES_DIR_L = base
    for fn in sorted(os.listdir(QUOTES_DIR_L)):
        if not fn.endswith(".md"):
            continue
        try:
            with open(os.path.join(QUOTES_DIR_L, fn), "r", encoding="utf-8") as f:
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
            s = ln.strip()
            if s.startswith("## "):
                flush()
                tag, buf = s[3:].strip(), []
            elif s:
                buf.append(s)
        flush()
    return cards, sources


QUOTES, QUOTE_SOURCES = _load_quotes("zh")
QUOTES_EN, QUOTE_SOURCES_EN = _load_quotes("en")


def _quote_set(lang):
    """取得對應語言的名言卡；英文版缺檔時自動回退中文，不會空白。"""
    if lang == "en" and QUOTES_EN:
        return QUOTES_EN, QUOTE_SOURCES_EN
    return QUOTES, QUOTE_SOURCES


# ---------------------------------------------------------------- 市場狀態
#
# ⚠️ **這段是首頁與大盤晴雨表共用的唯一判斷來源。**
#    以前判斷邏輯寫死在晴雨表的背景工作裡，首頁拿不到。
#    抽出來之後兩邊一定一致 —— 若各寫一份，很容易出現
#    「首頁說順風、晴雨表說觀望」這種自打嘴巴的狀況。

def _ma_regime(mas):
    """由 5/10/20/60/120 日均線判斷市場狀態。

    回傳 (regime, analysis, conclusion)：
      regime      機器可讀的狀態碼，給首頁挑名言與配色用
      analysis    人看的排列描述（list）
      conclusion  人看的一句結論

    regime 只有五種：bull／bear／squeeze／mixed／unknown。
    ⚠️ 新增狀態時記得同步 `REGIME_TAGS` 與 `REGIME_UI`，否則首頁會退回隨機名言。
    """
    if len(mas) < 5:
        return "unknown", ["資料不足"], "無法判斷"
    m = mas
    vals = list(m.values())
    if (max(vals) - min(vals)) / min(vals) <= 0.03:
        return ("squeeze",
                ["均線糾結：5日線至半年線收斂糾結（短中）"],
                "均線糾結方向未明，建議等待突破方向再操作")
    if m[5] > m[10] > m[20] > m[60] > m[120]:
        return ("bull",
                ["多頭排列：5日線、10日線多頭排列（短）",
                 "多頭排列：月線、季線、半年線多頭排列（中）"],
                "短線回到10日線支撐時可以做多")
    if m[5] < m[10] < m[20] < m[60] < m[120]:
        return ("bear",
                ["空頭排列：5日線、10日線、月線、季線、半年線空頭排列（短中）"],
                "全面空頭排列，不建議做多，等待底部訊號")
    if m[5] < m[10] < m[20] < m[60] and m[60] > m[120]:
        return ("bear",
                ["多頭排列：半年線多頭排列（中）",
                 "空頭排列：5日線、10日線、月線、季線空頭排列（短中）"],
                "不建議短中線投資人做多")
    if m[5] < m[10] < m[20] and m[20] > m[60] > m[120]:
        return ("mixed",
                ["多頭排列：季線、半年線多頭排列（中）",
                 "空頭排列：5日線、10日線、月線空頭排列（短）"],
                "中線回到季線支撐時可以做多")
    if m[5] < m[10] and m[10] > m[20] > m[60] > m[120]:
        return ("mixed",
                ["多頭排列：月線、季線、半年線多頭排列（中）",
                 "空頭排列：5日線、10日線空頭排列（短）"],
                "短線回到月線支撐時可以做多")
    bulls, bears = [], []
    (bulls if m[5] > m[10] else bears).append("5日線、10日線（短）")
    mid_bull = m[20] > m[60] > m[120]
    mid_bear = m[20] < m[60] < m[120]
    if mid_bull:
        bulls.append("月線、季線、半年線（中）")
    elif mid_bear:
        bears.append("月線、季線、半年線（中）")
    analysis = [f"多頭排列：{b}多頭排列" for b in bulls]
    analysis += [f"空頭排列：{b}空頭排列" for b in bears]
    if not mid_bull and not mid_bear:
        analysis.append("均線交錯：月線、季線、半年線交錯（中）")
    return "mixed", analysis, "均線排列交錯，趨勢不明，建議觀望等排列明朗"


_REGIME_MEMO = {"at": 0.0, "val": None}


def market_regime_cached():
    """首頁用：**只讀快取、絕不連網**，回傳 (regime, conclusion, 資料日期)。

    ⚠️ 首頁是每個訪客都會打到的頁面，**不能為了一句名言去抓外部 API**。
    快取不存在（例如剛部署、磁碟被清）就回 unknown，
    首頁自動退回原本的每日輪替名言 —— 壞掉也只是少一個裝飾，不會白畫面。

    ⚠️ 另外做 5 分鐘的**記憶體記憶**。不加的話每個請求都要讀 765 筆 JSON
    再算五條均線，而首頁與名言區各會呼叫一次 —— 一次瀏覽就算兩遍。
    大盤狀態一天只變一次，5 分鐘綽綽有餘。
    """
    now = time.time()
    if _REGIME_MEMO["val"] is not None and now - _REGIME_MEMO["at"] < 300:
        return _REGIME_MEMO["val"]
    val = _market_regime_compute()
    _REGIME_MEMO.update(at=now, val=val)
    return val


MARGIN_TOP_PCT = 90.0      # 融資張數 ≥ 歷史最高的 90% → 詳細數據的高槓桿參考線
MARGIN_LOW_PCT = 75.0      # 融資張數 ≤ 歷史最高的 75% → 底部區
MARKET_PHASE_MAS = (5, 10, 20, 60, 120)
PHASE_GAP_PCT = 5.0
PHASE_RISKOFF_PCT = 3.0
PHASE_RECOVERY_PCT = 4.0
PHASE_CONFIRM_DAYS = 3


def _market_stage_from_index(index_data):
    """以大盤 5/10/20/60/120MA 排列、乖離與連續三日條件判斷四階段。

    多頭排列允許 5MA 與 10MA 互換順序，但兩者都必須高於 20MA，且
    20MA > 60MA > 120MA。120MA 高於 20MA 或 60MA 時啟動復甦觀察，
    重新形成順風多頭排列時重設觀察資格。
    當日沒有新條件成立時，延續最近一次已確認階段。
    """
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


def _market_regime_compute():
    """以加權指數均線排列與乖離判斷四階段。"""
    try:
        phase, date, detail = _market_stage_from_index(_load_cache("taiex.json", None) or {})
        if phase == "unknown":
            return "unknown", "", ""
        conclusion = (REGIME_UI.get(phase) or {}).get("zh_do", "")
        if detail.get("carried"):
            conclusion += "（不合條件，沿用舊狀態）"
        return (phase, conclusion,
                str(date).replace("-", "/"))
    except Exception:
        return "unknown", "", ""


# 各階段適合搭配的名言主題（對應 quotes/*.md 裡的 `## 主題`）。
# ⚠️ **一個主題只能屬於一個階段**，名言檔已依此重新分組。
#    主題字串必須跟名言檔完全一致 —— 跑 `檢查名言分類.command` 可以驗。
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

# 首頁的狀態卡片。文案是給一般人看的白話，不是專業術語。
REGIME_UI = {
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


def _daily_quotes(n=2, lang="zh", regime=None):
    """依台北日期挑當日名言卡，每天輪替、當天固定；輪完一圈自動從頭開始。
    中英文用同一組索引，所以切換語言時看到的是同一則的翻譯。

    `regime` 有給且對得上主題時，**只從該狀態適合的名言裡挑** ——
    名言就從「每日一句」變成「今天盤勢的註解」。

    ⚠️ 幾個刻意的設計：
      · 對不上主題（或 regime=unknown）→ **退回原本的全庫輪替**，不會沒東西可顯示
      · 中英仍共用同一組索引，切語言看到的是同一則的翻譯
      · 同一天固定不變 —— 每次重整都換一句會顯得很隨便，也不利於分享
    """
    cards, _ = _quote_set(lang)
    if not cards:
        return []
    tpe = _tpe_now()
    day_no = (tpe - datetime(2026, 1, 1)).days

    # 先算出「可選池」：狀態對得上就縮小到該主題，否則用全庫。
    # ⚠️ **池子一律用中文名言算**。英文檔的主題是英文（`## Discipline`），
    #    若各自比對，中英會挑到不同索引 —— 切換語言就變成另一則，
    #    破壞「切語言看到的是同一則的翻譯」這個既有保證。
    #    中英檔名一一對應且都依檔名排序，所以索引可以共用。
    pool = list(range(len(cards)))
    tags = REGIME_TAGS.get(regime or "")
    if tags:
        matched = [i for i, c in enumerate(QUOTES) if c[1] in tags]
        # 池子太小就不換，免得天天看到同一句；也要防英文庫比中文庫短
        if n <= len(matched) and all(i < len(cards) for i in matched):
            pool = matched

    total, out = len(pool), []
    for i in range(n):
        idx = pool[(day_no * n + i) % total]
        author, tag, lines = cards[idx]
        out.append({"author": author, "tag": tag, "lines": lines,
                    "no": idx + 1, "total": len(cards)})
    return out


def _pick_by_tags(lang, tags, offset=0):
    """從指定主題挑一張當日名言；主題對不上就回 None。

    ⚠️ 池子一律用**中文**名言算索引。英文檔的主題是英文，各自比對會挑到
    不同索引，切換語言就變成另一則，破壞「中英是同一則的翻譯」這個保證。
    """
    cards, _ = _quote_set(lang)
    if not cards:
        return None
    pool = [i for i, c in enumerate(QUOTES) if c[1] in tags and i < len(cards)]
    if not pool:
        return None
    tpe = _tpe_now()
    day_no = (tpe - datetime(2026, 1, 1)).days
    idx = pool[(day_no + offset) % len(pool)]
    author, tag, lines = cards[idx]
    return {"author": author, "tag": tag, "lines": lines,
            "no": idx + 1, "total": len(cards)}


def home_quotes(lang="zh", phase=None):
    """首頁的兩張卡：**第一張跟著今天的盤勢，第二張每天輪一張通用**。

    這樣名言就從「每日一句」變成「今天盤勢的註解」，
    而通用那組（市場本質、消息、心態）仍然天天有機會出現。

    ⚠️ 任何一張挑不到都會安全降級：
      · 盤勢挑不到（unknown 或主題名打錯）→ 用通用補上
      · 通用也挑不到 → 退回原本的全庫每日輪替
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
    if len(out) < 2:                       # 最後防線：全庫輪替補滿
        for q in _daily_quotes(2, lang):
            if all(q["no"] != o["no"] for o in out):
                out.append(q)
            if len(out) == 2:
                break
    return out[:2]


INDUSTRY = {
    "01": "水泥", "02": "食品", "03": "塑膠", "04": "紡織纖維", "05": "電機機械",
    "06": "電器電纜", "08": "玻璃陶瓷", "09": "造紙", "10": "鋼鐵", "11": "橡膠",
    "12": "汽車", "14": "建材營造", "15": "航運", "16": "觀光餐旅", "17": "金融保險",
    "18": "貿易百貨", "19": "綜合", "20": "其他", "21": "化學", "22": "生技醫療",
    "23": "油電燃氣", "24": "半導體", "25": "電腦及週邊", "26": "光電",
    "27": "通信網路", "28": "電子零組件", "29": "電子通路", "30": "資訊服務",
    "31": "其他電子", "32": "文化創意", "33": "農業科技", "34": "電子商務",
    "35": "綠能環保", "36": "數位雲端", "37": "運動休閒", "38": "居家生活",
}
INDUSTRY_EN = {
    "水泥": "Cement", "食品": "Food", "塑膠": "Plastics", "紡織纖維": "Textiles",
    "電機機械": "Electric Machinery", "電器電纜": "Electrical & Cable",
    "玻璃陶瓷": "Glass & Ceramic", "造紙": "Paper", "鋼鐵": "Iron & Steel",
    "橡膠": "Rubber", "汽車": "Automobile",
    "建材營造": "Building Material & Construction",
    "航運": "Shipping & Transportation", "觀光餐旅": "Tourism",
    "金融保險": "Finance & Insurance", "貿易百貨": "Trading & Consumers",
    "綜合": "Conglomerate", "其他": "Others", "化學": "Chemical",
    "生技醫療": "Biotech & Medical", "油電燃氣": "Oil, Gas & Electricity",
    "半導體": "Semiconductor", "電腦及週邊": "Computer & Peripheral",
    "光電": "Optoelectronics", "通信網路": "Communications",
    "電子零組件": "Electronic Parts",
    "電子通路": "Electronic Products Distribution",
    "資訊服務": "Information Service", "其他電子": "Other Electronics",
    "文化創意": "Cultural & Creative", "農業科技": "Agricultural Tech",
    "電子商務": "E-commerce", "綠能環保": "Green Energy & Environmental",
    "數位雲端": "Digital & Cloud", "運動休閒": "Sports & Leisure",
    "居家生活": "Household",
}

# ---------------- 快取 ----------------

def _load_cache(name, max_age_hours):
    """讀快取。`max_age_hours=None` ＝ 不限年齡，多舊都讀得回來。

    ⚠️ 「不限年齡」是判斷資料新鮮度的前提：要先讀得到舊資料，
       才問得出「它到哪一天」（見 `_cache_last_date`）。
       用 `24*365` 之類的大數字也能達到同樣效果，但那是在假裝有上限。
    """
    p = os.path.join(CACHE_DIR, name)
    if not os.path.exists(p):
        return None
    if max_age_hours is not None and \
            time.time() - os.path.getmtime(p) >= max_age_hours * 3600:
        return None
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


# 最近一次寫快取失敗的原因（給 /api/diag 用）。
# ⚠️ 以前 _save_cache 完全沒有錯誤處理，寫檔失敗會往上拋、被呼叫端的
#    `except: pass` 吞掉 —— **抓到資料也存不進去，而且沒有任何錯誤訊息**。
LAST_SAVE_ERROR = {"name": None, "error": None, "at": None}

# 這個行程是什麼時候起來的。⚠️ 用來判斷「是不是一直被重啟」——
# 判法是**連續看兩次** /api/diag：uptime 繼續累加＝正常，又歸零＝真的在重啟。
# 只看一次是分不出「剛部署」「平台重啟」「重啟迴圈」的，三者長得一模一樣。
PROCESS_STARTED = time.time()

# ⚠️ import 當下的 PID。跟「現在的 PID」不一樣 → import 之後發生過 fork，
#    而 **fork 不會複製執行緒**：模組載入時 start() 的背景執行緒會留在父行程，
#    子行程只繼承它跑過的痕跡（旗標、心跳）。
#    症狀極度誤導：旗標與心跳看起來正常、預抓永遠停在同一格、而且完全沒有錯誤訊息
#    —— 因為沒有任何東西出錯，那個執行緒只是不存在。
#    美股版 2026-08-04 在 Render 上實測到（PID 40 → 43）；台股版待驗證。
IMPORT_PID = os.getpid()


def _save_cache(name, data):
    try:
        with open(os.path.join(CACHE_DIR, name), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception as e:
        LAST_SAVE_ERROR.update(
            name=name, error="%s: %s" % (type(e).__name__, str(e)[:120]),
            at=(_tpe_now()).strftime("%Y-%m-%d %H:%M"))


_CLOSED_MEMO = {"at": 0, "val": None}
CLOSED_RETRY_MINUTES = 10.0


def _closed_dates():
    """讀 TWSE 官方休市日曆，回傳休市日集合（民國日期字串，如 '1150101'）。快取 7 天。
    清單裡的「開始交易日／最後交易日」是照常開盤的資訊列，需濾除。

    ⚠️ **抓失敗時一定要在記憶體裡記一下。** `_expected_last_session()` 會呼叫它，
       而那支現在每次判斷快取新舊都會跑到 —— 抓失敗不寫檔（本來就不該寫，
       免得把空清單當成「今年沒有休市日」存七天），所以下次又會再抓一次。
       沒有這層記憶體節流的話，日曆一掛，**每次請求都要等一次 8 秒逾時**。
    """
    if _CLOSED_MEMO["val"] is not None and \
            time.time() - _CLOSED_MEMO["at"] < CLOSED_RETRY_MINUTES * 60:
        return _CLOSED_MEMO["val"]
    cached = _load_cache("holidays.json", 24 * 7)
    if cached is not None:
        got = set(cached)
        _CLOSED_MEMO.update(at=time.time(), val=got)
        return got
    closed = []
    try:
        r = requests.get(
            "https://openapi.twse.com.tw/v1/holidaySchedule/holidaySchedule", timeout=8)
        for e in r.json():
            name = e.get("Name", "")
            if "開始交易" in name or "最後交易" in name:
                continue
            d = e.get("Date", "")
            if d:
                closed.append(d)
        _save_cache("holidays.json", closed)
    except Exception:
        pass
    got = set(closed)
    # ⚠️ 抓失敗（closed 是空的）也要記進記憶體 —— 那正是要節流的情況。
    #    但**不寫檔**：空清單存成「今年沒有休市日」會錯七天。
    _CLOSED_MEMO.update(at=time.time(), val=got)
    return got


def _market_status():
    """依台北時間＋官方休市日曆判斷今天是否開盤。台灣固定 UTC+8、無日光節約。"""
    tpe = _tpe_now()
    roc = "%03d%02d%02d" % (tpe.year - 1911, tpe.month, tpe.day)
    wd = tpe.weekday()  # 0=一 .. 6=日
    names = ["一", "二", "三", "四", "五", "六", "日"]
    weekend = wd >= 5
    holiday = roc in _closed_dates()
    trading = (not weekend) and (not holiday)
    mins = tpe.hour * 60 + tpe.minute
    is_open = trading and 540 <= mins <= 810  # 09:00~13:30
    date_txt = "%02d/%02d（%s）" % (tpe.month, tpe.day, names[wd])
    if is_open:
        return {"stat": "OPEN", "closed": False, "text": "今日營業 " + date_txt}
    if trading:
        return {"stat": "CLOSED", "closed": True, "text": "已收盤 " + date_txt}
    return {"stat": "CLOSED", "closed": True, "text": "今日休市 " + date_txt}


# ---------------- 資料新鮮度：問「資料到哪一天」，不要問「檔案多久沒寫」 ----------------
#
# ⚠️⚠️ **用 mtime（12 小時 TTL）判斷資料新不新，這件事本身就是錯的。**
#      `_load_cache` 問的是「檔案多久沒寫」，該問的是「資料有沒有到最新一個交易日」。
#      而**每次預抓都會重寫檔案** —— 只要 12 小時內有任何一次預抓
#      （重啟、部署、本機開一下都算），之後非強制的更新就會整批命中快取、
#      **一筆都不抓，然後回報成功**。
#
# ⚠️ 2026-08-04 已經看到這個症狀的長相：伺服器 `started_at 10:48` →
#    `finished_at 10:48`，啟動預抓不到一分鐘就回報「完成」。
#    照理要跑十分鐘以上。它不是變快，是一筆都沒抓。
#    當天資料剛好是對的，所以看不出災情 —— **「看起來正常」正是最危險的地方。**
#
# ⚠️ 15:00 排程的 `force=True` 只治了那一次，治不了其他時間的重啟與部署。
#
# 移植自美股版（2026-08-04），但**台股這裡多了一件美股做不到的事**：
# 證交所有官方休市日曆 API（`_closed_dates()`），所以
# `_expected_last_session()` **算得出真正的交易日**，不像美股版只能跳過週末、
# 遇到國定假日會指向一個不存在的交易日。
# 即使如此，**最短重試間隔還是要保留**（日曆抓不到時會退化成只看週末）。

TW_SETTLE_HOUR = 15        # 收盤 13:30，15:00 才算定案（沿用 _get_day_closes 的慣例）
MARGIN_SETTLE_HOUR = 22    # ⚠️ 證交所約 21:30 才公布融資，比收盤晚得多


def _expected_last_session(settle_hour=TW_SETTLE_HOUR):
    """理論上「應該已經有資料」的最後一個交易日（"YYYY-MM-DD"，台北時間）。

    ⚠️ 一律走 `_tpe_now()`。伺服器是 UTC，用 `datetime.now()` 會整整差 8 小時，
       在台北 15:00~23:00 之間算出來的答案會少一天（見 PROJECT_CONTEXT 5.8）。

    ⚠️ `settle_hour` 不是收盤時間，是**「資料公布時間」**。
       收盤價 15:00 就定案，融資要等 21:30 —— 用同一個小時數會讓融資
       整個下午都被判定成「落後」，然後每小時白白重抓一次同一份舊資料。
    """
    d = _tpe_now()
    if d.hour < settle_hour:          # 今天的資料還沒公布，往前一天
        d -= timedelta(days=1)
    closed = _closed_dates()
    for _ in range(15):               # 最長的連假也不會超過 15 天
        roc = "%03d%02d%02d" % (d.year - 1911, d.month, d.day)
        if d.weekday() < 5 and roc not in closed:
            return d.strftime("%Y-%m-%d")
        d -= timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def _cache_last_date(name):
    """date-keyed dict 快取（`taiex.json`、`margin.json`）實際到哪一天。

    ⚠️ 用 `max(keys)`，不是「最後一個 key」—— JSON 的 key 順序不保證是排序過的。
    """
    d = _load_cache(name, None)       # ⚠️ max_age 給 None：不管多舊都要讀得到
    if not isinstance(d, dict) or not d:
        return ""
    try:
        return max(str(k)[:10] for k in d)
    except Exception:
        return ""


def _dated_is_stale(name, settle_hour=TW_SETTLE_HOUR):
    """這份快取的最後一天，落後於「應該要有的最後一個交易日」了嗎？"""
    last = _cache_last_date(name)
    return (not last) or last < _expected_last_session(settle_hour)


STALE_RETRY_HOURS = 1.0        # 「抓成功但沒有新交易日」的退避
STALE_RETRY_FAIL_MINUTES = 5.0  # 「抓失敗」的退避

# ⚠️ 「上次嘗試時間」必須跟快取檔 mtime **分開記**。
#    用 mtime 當重試基準會連第一次都擋掉：抓回來若沒有新的交易日，
#    檔案還是會被重寫、mtime 立刻變新 → 永遠不到重試門檻 → 一次都不抓。
#    放記憶體就好，重啟後重試一次正是我們要的行為。
_STALE_TRY = {}
_STALE_LOCK = threading.Lock()

# ⚠️⚠️ 「抓失敗」與「抓成功但沒有新交易日」的退避**一定要分開**（美股版實測過）。
#      兩者症狀一模一樣（快取日期沒前進），成因卻相反：
#        · 休市／資料還沒公布 —— 本來就沒有新資料，一小時後再試很合理
#        · 抓失敗（限流、逾時）—— 應該幾分鐘後就重試
#      共用一小時的話，零星失敗的那幾檔會被鎖住整整一小時，
#      結果是**篩選結果同時混著新舊兩個日期**。
_STALE_FAILED = set()


def _stale_should_try(key):
    """資料落後時，這一次要不要真的去抓？（壓最短重試間隔）"""
    now = time.time()
    with _STALE_LOCK:
        gap = (STALE_RETRY_FAIL_MINUTES * 60 if key in _STALE_FAILED
               else STALE_RETRY_HOURS * 3600)
        if now - _STALE_TRY.get(key, 0) < gap:
            return False
        _STALE_TRY[key] = now
        _STALE_FAILED.discard(key)     # 這次的結果會重新決定退避長度
        return True


def _stale_age(name, hours, settle_hour=TW_SETTLE_HOUR):
    """算出這次 `_load_cache` 該用幾小時：落後且過了重試間隔就回 0（強制重抓）。"""
    if _dated_is_stale(name, settle_hour) and _stale_should_try(name):
        return 0
    return hours


# ---------------- 無風險利率（台灣櫃買中心＋美國財政部＋日本財務省） ----------------

FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"
TREASURY_XML = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
MACRO_CACHE_FILE = "risk_free_rates_v8.json"   # v8: macro payload 內建廣義購買力通膨
JGB_DAILY_CSV = "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/jgbcme.csv"
JGB_HISTORY_CSV = "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/historical/jgbcme_all.csv"
MACRO_REFRESH_HOURS = 1          # 日債每日檔 09:30 日本時間發布；落後時每小時重試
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


def _record_update(source, latest_date, outcome, started, detail=""):
    """將最近 30 次外部資料抓取結果保存到持久化快取，供診斷頁追查。"""
    labels = {"success": "成功", "source_not_published": "來源未公布",
              "parse_failed": "解析失敗"}
    record = {
        "executed_at": _tpe_now().strftime("%Y-%m-%d %H:%M:%S TPE"),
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


_MARKET_HOLIDAY_CACHE = {}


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
    if today is not None:
        target = today
    elif market == "us":
        target = datetime.now(ZoneInfo("America/New_York")).date()
    elif market == "jp":
        target = datetime.now(ZoneInfo("Asia/Tokyo")).date()
    else:
        target = _tpe_now().date()
    closed = _market_holidays(market, range(current.year, target.year + 1))
    behind = 0
    while current < target:
        current += timedelta(days=1)
        if current.weekday() < 5 and current not in closed:
            behind += 1
    return behind


def _macro_bonds_are_current(data):
    """每日發布的美、日公債皆不超過一個平日，才視為已更新。

    台灣公債只有當日有可用 EBTS 成交時才可能出現，不能因「當日無成交」
    讓排程整天誤判失敗並反覆重抓。
    """
    items = {it.get("key"): it for it in (data or {}).get("items", [])}
    for market, keys in (("us", ("us2y", "us10y", "us30y")),
                         ("jp", ("jp2y", "jp10y", "jp30y"))):
        dates = [items[k].get("date") for k in keys if k in items]
        if (len(dates) != len(keys) or
                max(_business_days_behind(d, market=market) for d in dates) > MAX_BOND_LAG_DAYS):
            return False
    return True


def _macro_refresh_due(data):
    """依實際資料日期判斷；抓取失敗或任一市場仍落後時，每小時再試。"""
    if not data or not _macro_bonds_are_current(data):
        return True
    fetched = data.get("fetched_at")
    try:
        age = _tpe_now() - datetime.strptime(fetched, "%Y-%m-%d %H:%M")
        return age.total_seconds() >= 24 * 3600
    except (TypeError, ValueError):
        return True


def _fred_series(code, cosd):
    """抓 FRED 序列，回傳 [(date, value)] 由舊到新，已濾掉缺值（'.'）。"""
    r = requests.get(FRED_CSV, params={"id": code, "cosd": cosd}, timeout=12)
    out = []
    for ln in r.text.strip().splitlines()[1:]:
        parts = ln.split(",")
        if len(parts) < 2:
            continue
        v = parts[1].strip()
        if v in ("", "."):
            continue
        try:
            out.append((parts[0], float(v)))
        except ValueError:
            continue
    return out


def _treasury_yield_series_raw(cosd):
    """直接抓美國財政部 Daily Treasury Par Yield Curve Rates。

    FRED 偶爾會比財政部晚一至數個交易日；首頁最新值與三年曲線都改以
    財政部官方 XML 為主。若官方端點暫時失敗，呼叫端才退回 FRED 舊路徑。
    """
    import xml.etree.ElementTree as ET
    merged = {"us2y": {}, "us10y": {}, "us30y": {}}
    columns = {"us2y": "BC_2YEAR", "us10y": "BC_10YEAR", "us30y": "BC_30YEAR"}
    start_year = int(cosd[:4])
    for target_year in range(start_year, datetime.utcnow().year + 1):
        r = requests.get(
            TREASURY_XML,
            params={"data": "daily_treasury_yield_curve",
                    "field_tdr_date_value": target_year,
                    "_": int(time.time() // 3600)},
            headers={**UA, "Cache-Control": "no-cache"}, timeout=30,
        )
        r.raise_for_status()
        root = ET.fromstring(r.content)
        for entry in root.findall("{http://www.w3.org/2005/Atom}entry"):
            values = {node.tag.split("}")[-1]: (node.text or "").strip()
                      for node in entry.iter()}
            date = values.get("NEW_DATE", "")[:10]
            if date < cosd:
                continue
            for key, column in columns.items():
                try:
                    merged[key][date] = float(values[column])
                except (KeyError, TypeError, ValueError):
                    pass
    return {key: sorted(values.items()) for key, values in merged.items()}


def _treasury_yield_series(cosd):
    started = time.perf_counter()
    try:
        result = _treasury_yield_series_raw(cosd)
        latest = min((rows[-1][0] for rows in result.values() if rows), default="")
        _record_update("美國財政部 Daily Treasury XML", latest,
                       _source_outcome(latest, "us"), started)
        return result
    except Exception as exc:
        _record_update("美國財政部 Daily Treasury XML", "", "parse_failed", started, exc)
        raise


def _jgb_yield_series_raw(cosd):
    """抓日本財務省 constant-maturity JGB。

    `historical/jgbcme_all.csv` 通常月底才更新，不能拿它當首頁最新值；
    `jgbcme.csv` 才是當月每日檔。兩者合併後，歷史檔提供三年走勢，
    每日檔覆蓋最新日期。加小時參數避免財務省/CDN 回傳瀏覽器舊快取。
    """
    merged = {"jp2y": {}, "jp10y": {}, "jp30y": {}}
    columns = {"jp2y": "2Y", "jp10y": "10Y", "jp30y": "30Y"}
    errors = []
    for url, bust_cache in ((JGB_HISTORY_CSV, False), (JGB_DAILY_CSV, True)):
        try:
            params = {"_": int(time.time() // 3600)} if bust_cache else None
            r = requests.get(url, headers={**UA, "Cache-Control": "no-cache"},
                             params=params, timeout=30)
            r.raise_for_status()
            try:
                text = r.content.decode("utf-8-sig")
            except UnicodeDecodeError:
                # 每日檔尾端的注意事項偶爾使用 Shift-JIS；數值列本身仍是 ASCII。
                text = r.content.decode("cp932", errors="replace")
            lines = text.splitlines()
            reader = csv.DictReader(lines[1:])  # 第一列資料名稱／單位，第二列欄名
        except Exception as exc:
            errors.append(exc)
            continue
        for row in reader:
            raw_date = (row.get("Date") or "").strip()
            try:
                date = datetime.strptime(raw_date, "%Y/%m/%d").strftime("%Y-%m-%d")
            except ValueError:
                continue
            if date < cosd:
                continue
            for key, column in columns.items():
                try:
                    merged[key][date] = float(row[column])
                except (KeyError, TypeError, ValueError):
                    pass
    out = {key: sorted(values.items()) for key, values in merged.items()}
    if not any(out.values()) and errors:
        raise errors[-1]
    return out


def _jgb_yield_series(cosd):
    started = time.perf_counter()
    try:
        result = _jgb_yield_series_raw(cosd)
        latest = min((rows[-1][0] for rows in result.values() if rows), default="")
        _record_update("日本財務省 JGB 每日檔＋歷史檔", latest,
                       _source_outcome(latest, "jp"), started)
        return result
    except Exception as exc:
        _record_update("日本財務省 JGB 每日檔＋歷史檔", "", "parse_failed", started, exc)
        raise


def _us_yield_analysis(series_by_key):
    """以近三年日資料產生殖利率曲線摘要；變動單位統一為基點（bp）。"""
    keys = ("us2y", "us10y", "us30y")
    maps = {key: dict(series_by_key.get(key) or []) for key in keys}
    dates = sorted(set.intersection(*(set(maps[key]) for key in keys))) if all(maps.values()) else []
    history = [{"date": d, **{key: round(maps[key][d], 3) for key in keys}} for d in dates]
    if len(history) < 21:
        return history, []

    conclusions = []
    label = {"us2y": "2Y", "us10y": "10Y", "us30y": "30Y"}
    for key in keys:
        values = [row[key] for row in history]
        d5 = (values[-1] - values[-6]) * 100 if len(values) >= 6 else 0
        recent = values[-1] - values[-11]
        previous = values[-11] - values[-21]
        if recent * previous < 0 and abs(recent - previous) >= .12:
            direction = "轉為上行" if recent > 0 else "轉為下行"
            conclusions.append({"level": "watch", "text": "%s 趨勢反轉：近 10 個交易日%s。" % (label[key], direction)})
        if key == "us30y" and abs(d5) >= 20:
            conclusions.append({"level": "alert", "text": "30Y 五個交易日%s %.0f bp，長端利率變動快速。" % ("上升" if d5 > 0 else "下降", abs(d5))})

    for key in ("us10y", "us30y"):
        values = sorted(row[key] for row in history[:-1])
        lo = values[max(0, int(len(values) * .20) - 1)]
        hi = values[min(len(values) - 1, int(len(values) * .80))]
        current = history[-1][key]
        if current > hi:
            conclusions.append({"level": "alert", "text": "%s %.2f%% 突破近三年關鍵高檔區 %.2f%%。" % (label[key], current, hi)})
        elif current < lo:
            conclusions.append({"level": "alert", "text": "%s %.2f%% 跌破近三年關鍵低檔區 %.2f%%。" % (label[key], current, lo)})

    def spread(row, long_key, short_key):
        return (row[long_key] - row[short_key]) * 100
    for name, long_key, short_key in (("10Y－2Y", "us10y", "us2y"), ("30Y－10Y", "us30y", "us10y")):
        now_spread = spread(history[-1], long_key, short_key)
        old_spread = spread(history[-21], long_key, short_key)
        change = now_spread - old_spread
        if now_spread * old_spread < 0:
            conclusions.append({"level": "alert", "text": "%s 利差跨越零軸：殖利率曲線由%s轉為%s。" % (name, "正斜率" if old_spread > 0 else "倒掛", "正斜率" if now_spread > 0 else "倒掛")})
        elif abs(change) >= 25:
            conclusions.append({"level": "watch", "text": "%s 近 20 個交易日%s %.0f bp，曲線明顯%s。" % (name, "擴大" if change > 0 else "縮小", abs(change), "陡峭化" if change > 0 else "平坦化／加深倒掛")})
    if not conclusions:
        conclusions.append({"level": "normal", "text": "目前未出現設定門檻內的重大反轉、區間突破或曲線急變。"})
    return history, conclusions[:6]


def _yoy_series(series, periods):
    """最新值 vs 約 periods 期前的值，回傳年增率 %。（總經序列用）"""
    if len(series) < 2:
        return None
    base = series[-(periods + 1)][1] if len(series) >= periods + 1 else series[0][1]
    if not base:
        return None
    return round((series[-1][1] / base - 1) * 100, 2)


UA = {"User-Agent": "Mozilla/5.0 (StockCafe)"}

# 台灣政府網站（主計總處/央行）憑證為政府自有 CA 簽發，標準憑證庫不含，
# 需跳過驗證（僅用於唯讀公開統計數據）。並抑制對應警告。
try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass


def _dgbas_records(dataset_id):
    """主計總處 XML（欄位 Item/TIME_PERIOD/FREQ/TYPE/Item_VALUE）。
    經 data.gov.tw 官方 API 取當前下載網址 → 解析為 dict 列表。"""
    import xml.etree.ElementTree as ET
    meta = requests.get("https://data.gov.tw/api/v2/rest/dataset/%s" % dataset_id,
                        timeout=15, headers=UA).json()
    url = meta["result"]["distribution"][0]["resourceDownloadUrl"]
    r = requests.get(url, timeout=60, headers=UA, verify=False)
    root = ET.fromstring(r.content)
    out = []
    for rec in root.iter():
        ch = {}
        for c in rec:
            tag = c.tag.split("}")[-1]
            if tag in ("Item", "TIME_PERIOD", "FREQ", "TYPE", "Item_VALUE"):
                ch[tag] = (c.text or "").strip()
        if "Item" in ch and "Item_VALUE" in ch:
            out.append(ch)
    return out


def _dgbas_latest(dataset_id, item_kw, type_kw=None):
    """取指定 Item(關鍵字) 最新一期的值。回傳 (time_period, value) 或 None。"""
    rows = [r for r in _dgbas_records(dataset_id)
            if item_kw in r.get("Item", "")
            and (type_kw is None or type_kw in r.get("TYPE", ""))]
    best = None
    for r in rows:
        v = r["Item_VALUE"].replace(",", "")
        try:
            val = float(v)
        except ValueError:
            continue
        tp = r.get("TIME_PERIOD", "")
        if best is None or tp > best[0]:
            best = (tp, val)
    return best


def _tw_gdp():
    """台灣經濟成長率（主計總處 6799 國民所得統計-常用資料-季）。快取 24h。"""
    cached = _load_cache("tw_gdp.json", 24)
    if cached:
        return tuple(cached)
    best = _dgbas_latest("6799", "經濟成長")
    if best:
        _save_cache("tw_gdp.json", list(best))
    return best


def _tw_cpi():
    """台灣 CPI 年增率（主計總處 6019 消費者物價基本分類指數）。快取 24h。
    先找 TYPE 含「年增」的總指數；沒有就以指數自算 12 期年增。"""
    cached = _load_cache("tw_cpi.json", 24)
    if cached:
        return tuple(cached)
    best = _dgbas_latest("6019", "總指數", "年增")
    if best is None:
        rows = [r for r in _dgbas_records("6019") if "總指數" in r.get("Item", "")]
        series = []
        for r in rows:
            try:
                series.append((r.get("TIME_PERIOD", ""), float(r["Item_VALUE"].replace(",", ""))))
            except ValueError:
                continue
        series.sort()
        if len(series) >= 13 and series[-13][1]:
            best = (series[-1][0], round((series[-1][1] / series[-13][1] - 1) * 100, 2))
    if best:
        _save_cache("tw_cpi.json", list(best))
    return best


def _tw_cpi_index_series():
    """主計總處月 CPI 總指數原始值，回傳 {YYYYMmm: index}。"""
    cached = _load_cache("tw_cpi_index_v1.json", 24)
    if cached is not None:
        return cached
    values = {}
    for row in _dgbas_records("6019"):
        if ("總指數" not in row.get("Item", "") or
                row.get("TYPE") != "原始值" or row.get("FREQ") != "M"):
            continue
        period = row.get("TIME_PERIOD", "")
        try:
            values[period] = float(row["Item_VALUE"].replace(",", ""))
        except (KeyError, TypeError, ValueError):
            continue
    if not values:
        return {}
    _save_cache("tw_cpi_index_v1.json", values)
    return values


def _tw_cpi_cumulative():
    """台灣本年度、近五年與近十年累積 CPI 漲幅。

    ⚠️⚠️ **十年是 2026-08-13 新增的，而且它不是裝飾。**
    近五年年化約 2.36%、近十年年化約 1.61% —— 差距快一個百分點，
    因為 2021~2023 那波通膨被算滿五年、卻被十年稀釋。
    **同一筆投資，用五年或十年當基準會得到不同的實質報酬結論**，
    所以兩個都要顯示，讓使用者自己選期間對齊。

    ⚠️ 快取檔名跟著改成 `_v2`：舊的 `_v1` 只有兩個 key，
    沿用會讓十年那格永遠讀到舊值而不自知（同 5.5 的教訓）。
    """
    cached = _load_cache("tw_cpi_cumulative_v2.json", 24)
    if cached is not None:
        return cached
    values = _tw_cpi_index_series()
    if not values:
        return {}
    latest_period = max(values)
    m = re.fullmatch(r"(\d{4})M(\d{2})", latest_period)
    if not m:
        return {}
    year, month = int(m.group(1)), int(m.group(2))
    bases = {"tw_cpi_ytd": "%04dM12" % (year - 1),
             "tw_cpi_5y": "%04dM%02d" % (year - 5, month),
             "tw_cpi_10y": "%04dM%02d" % (year - 10, month)}
    out = {}
    for key, base_period in bases.items():
        base = values.get(base_period)
        if base:
            out[key] = {"value": round((values[latest_period] / base - 1) * 100, 2),
                        "date": latest_period.replace("M", "-"),
                        "base_date": base_period.replace("M", "-")}
    if out:
        _save_cache("tw_cpi_cumulative_v2.json", out)
    return out


def _tw_cpi_for_years(years):
    """指定年度 CPI 漲幅；完整年度取 12 月，當年度取最新公布月份。"""
    values = _tw_cpi_index_series()
    out = {}
    for year in years:
        periods = sorted(p for p in values if p.startswith("%04dM" % year))
        base_period = "%04dM12" % (year - 1)
        if not periods or base_period not in values:
            continue
        period = periods[-1]
        out[year] = {"value": round((values[period] / values[base_period] - 1) * 100, 2),
                     "period": period.replace("M", "-"),
                     "full_year": period.endswith("M12")}
    return out


def _cbc_rate():
    """央行重貼現率（中央銀行 OpenData API set_id=6022，最新一筆在前）。快取 24h。"""
    import xml.etree.ElementTree as ET
    cached = _load_cache("tw_rate.json", 24)
    if cached:
        return tuple(cached)
    r = requests.get("https://cpx.cbc.gov.tw/api/OpenData/DataSet",
                     params={"set_id": "6022", "index": "0"}, timeout=15, headers=UA,
                     verify=False)
    root = ET.fromstring(r.content)
    best = None
    for rec in root:
        kv = {}
        for pair in rec:
            k = v = None
            for c in pair:
                tag = c.tag.split("}")[-1]
                if tag == "Key":
                    k = (c.text or "").strip()
                elif tag == "Value":
                    v = (c.text or "").strip()
            if k:
                kv[k] = v
        if "重貼現率" in kv:
            try:
                best = (kv.get("調整日期", ""), float(kv["重貼現率"]))
            except (ValueError, TypeError):
                best = None
            break
    if best:
        _save_cache("tw_rate.json", list(best))
    return best


CBC_POLICY_CACHE_FILE = "cbc_policy_v1.json"


def _cbc_policy_snapshot(force=False):
    """台灣央行政策利率歷史＋定期存單未到期餘額。

    政策利率優先直接讀央行「重貼現率」官方網頁表格，因為首頁本身就提供
    調整日期與三項利率，欄位結構也比舊 OpenData XML 穩定；OpenData 保留
    為後備。首頁仍只吃快取，背景總經排程負責更新。
    """
    cached = None if force else _load_cache(CBC_POLICY_CACHE_FILE, 6)
    if cached and cached.get("rate_history") and cached.get("cd_history"):
        return cached
    previous = _load_cache(CBC_POLICY_CACHE_FILE, None) or {}
    data = {
        "rates": dict(previous.get("rates") or {}),
        "rate_history": list(previous.get("rate_history") or []),
        "cd_balance": dict(previous.get("cd_balance") or {}),
        "cd_history": list(previous.get("cd_history") or []),
        "updated": _tpe_now().strftime("%Y-%m-%d %H:%M"),
    }

    # 1) 三項央行政策利率：直接抓官方歷史表格。
    try:
        rate_url = "https://www.cbc.gov.tw/tw/lp-640-1.html"
        r = requests.get(rate_url, timeout=18, headers=UA, verify=False)
        r.raise_for_status()
        history = []
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", r.text, flags=re.I | re.S):
            cells = []
            for td in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.I | re.S):
                txt = re.sub(r"<[^>]+>", " ", td)
                txt = re.sub(r"\s+", " ", txt).strip()
                cells.append(txt)
            if len(cells) < 4:
                continue
            dm = re.fullmatch(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", cells[0])
            if not dm:
                continue
            try:
                row = {
                    "date": "%04d-%02d-%02d" % (int(dm.group(1)), int(dm.group(2)), int(dm.group(3))),
                    "rediscount": float(cells[1]),
                    "secured": float(cells[2]),
                    "short_term": float(cells[3]),
                }
            except (TypeError, ValueError):
                continue
            history.append(row)
        history.sort(key=lambda x: x["date"])
        if history:
            data["rate_history"] = history
            data["rates"] = dict(history[-1])
    except Exception:
        pass

    # 官方網頁若暫時失敗，才回頭嘗試舊 OpenData。
    if not data.get("rate_history"):
        try:
            import xml.etree.ElementTree as ET
            r = requests.get(
                "https://cpx.cbc.gov.tw/api/OpenData/DataSet",
                params={"set_id": "6022", "index": "0"},
                timeout=15, headers=UA, verify=False,
            )
            r.raise_for_status()
            root = ET.fromstring(r.content)
            history = []
            for rec in root:
                kv = {}
                for pair in rec:
                    key = value = None
                    for node in pair:
                        tag = node.tag.split("}")[-1]
                        if tag == "Key":
                            key = (node.text or "").strip()
                        elif tag == "Value":
                            value = (node.text or "").strip()
                    if key:
                        kv[key] = value
                if "重貼現率" not in kv:
                    continue
                dm = re.search(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", kv.get("調整日期") or "")
                try:
                    history.append({
                        "date": ("%04d-%02d-%02d" % (int(dm.group(1)), int(dm.group(2)), int(dm.group(3)))) if dm else (kv.get("調整日期") or ""),
                        "rediscount": float(kv["重貼現率"]),
                        "secured": float(kv["擔保放款融通利率"]),
                        "short_term": float(kv["短期融通利率"]),
                    })
                except (TypeError, ValueError):
                    continue
            history.sort(key=lambda x: x["date"])
            if history:
                data["rate_history"] = history
                data["rates"] = dict(history[-1])
        except Exception:
            pass

    # 首次部署若兩個來源剛好都無法連線，至少保留央行官網目前公開的最新值；
    # 背景更新一成功就會被官方資料覆蓋。
    if not data.get("rates"):
        data["rates"] = {
            "date": "2024-03-22",
            "rediscount": 2.0,
            "secured": 2.375,
            "short_term": 4.25,
        }
    if not data.get("rate_history"):
        data["rate_history"] = [
            {"date": "2023-03-24", "rediscount": 1.875, "secured": 2.25, "short_term": 4.125},
            {"date": "2024-03-22", "rediscount": 2.0, "secured": 2.375, "short_term": 4.25},
        ]

    # 2) 定期存單未到期餘額：保留最新值，也建立 3 年歷史。
    # 首次部署只抓每月最後一個公開市場操作日，約 36 個歷史點；
    # 後續背景更新只抓最新一筆並增量寫入，避免每天重掃 3 年公告。
    try:
        listing_root = "https://www.cbc.gov.tw/tw/lp-1163-1.html"

        def parse_operation_links(page_html, page_url):
            rows = []
            for href, inner in re.findall(r'href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
                                          page_html, flags=re.I | re.S):
                text = re.sub(r"<[^>]+>", "", inner)
                text = re.sub(r"\s+", "", text)
                m = re.search(r"(\d{3})年(\d{1,2})月(\d{1,2})日中央銀行公開市場操作資訊", text)
                if not m:
                    continue
                date_text = "%04d-%02d-%02d" % (
                    int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3)))
                rows.append((date_text, urljoin(page_url, href)))
            return rows

        def fetch_cd_row(date_text, detail_url):
            detail = requests.get(detail_url, timeout=18, headers=UA, verify=False)
            detail.raise_for_status()
            balance = re.search(r"未到期餘額為\s*([0-9,]+(?:\.[0-9]+)?)\s*億元",
                                detail.text)
            if not balance:
                return None
            return {
                "date": date_text,
                "value_yi": float(balance.group(1).replace(",", "")),
                "source_url": detail_url,
            }

        first_page = requests.get(listing_root, timeout=18, headers=UA, verify=False)
        first_page.raise_for_status()
        latest_links = parse_operation_links(first_page.text, listing_root)

        existing = {}
        for row in data.get("cd_history") or []:
            if isinstance(row, dict) and row.get("date") and row.get("value_yi") is not None:
                existing[row["date"]] = row

        # 舊快取尚未有歷史時才 bootstrap。列表每頁 20 筆，其中約一半是
        # 「公開市場操作資訊」；先從列表找每月最後一日，再只打該日詳細頁。
        if len(existing) < 24:
            month_latest = {}
            cutoff_date = (_tpe_now() - timedelta(days=1120)).strftime("%Y-%m-%d")
            for page_no in range(1, 91):
                if page_no == 1:
                    page_url, page_html = listing_root, first_page.text
                else:
                    page_url = "https://www.cbc.gov.tw/tw/lp-1163-1-%d-20.html" % page_no
                    try:
                        page_resp = requests.get(page_url, timeout=18, headers=UA, verify=False)
                        page_resp.raise_for_status()
                        page_html = page_resp.text
                    except Exception:
                        # 歷史補建允許部分成功：某一頁暫時失敗時，仍保存前面已找到的月份。
                        break
                page_links = parse_operation_links(page_html, page_url)
                if not page_links:
                    continue
                for date_text, detail_url in page_links:
                    if date_text < cutoff_date:
                        continue
                    ym = date_text[:7]
                    old = month_latest.get(ym)
                    if old is None or date_text > old[0]:
                        month_latest[ym] = (date_text, detail_url)
                if min(d for d, _ in page_links) < cutoff_date and page_no > 3:
                    break
            for date_text, detail_url in sorted(month_latest.values()):
                if date_text in existing:
                    continue
                try:
                    row = fetch_cd_row(date_text, detail_url)
                except Exception:
                    continue
                if row:
                    existing[date_text] = row

        # 每次更新都補最新一筆；若單篇公告暫時失敗就嘗試下一篇，
        # 不讓一個網路錯誤把已建立的歷史全部丟掉。
        latest_row = None
        for date_text, detail_url in latest_links[:12]:
            try:
                latest_row = fetch_cd_row(date_text, detail_url)
            except Exception:
                continue
            if latest_row:
                existing[date_text] = latest_row
                break

        cutoff_keep = (_tpe_now() - timedelta(days=1120)).strftime("%Y-%m-%d")
        history = [existing[k] for k in sorted(existing) if k >= cutoff_keep]
        if history:
            data["cd_history"] = history
            data["cd_balance"] = latest_row or history[-1]
    except Exception:
        pass

    _save_cache(CBC_POLICY_CACHE_FILE, data)
    return data


def _cbc_policy_panel_html():
    """首頁央行政策：預設收合，展開後畫三項政策利率折線圖。"""
    import html as _h
    data = _load_cache(CBC_POLICY_CACHE_FILE, None) or _cbc_policy_snapshot(force=False) or {}
    rates = data.get("rates") or {}
    history = data.get("rate_history") or []
    cd = data.get("cd_balance") or {}
    cd_history = data.get("cd_history") or []

    def pct(value):
        try:
            return ("%.3f" % float(value)).rstrip("0").rstrip(".") + "%"
        except (TypeError, ValueError):
            return "—"

    def bi(zh, en):
        return ('<span class="q-zh">%s</span><span class="q-en" style="display:none">%s</span>'
                % (zh, en))

    cd_value = cd.get("value_yi")
    if isinstance(cd_value, (int, float)):
        cd_main = ("%.2f" % (float(cd_value) / 10000)).rstrip("0").rstrip(".") + " 兆元"
        cd_sub = "{:,.2f} 億元".format(float(cd_value))
    else:
        cd_main, cd_sub = "—", ""

    rate_date = _h.escape(str(rates.get("date") or "—"))
    cd_date = _h.escape(str(cd.get("date") or "—"))
    cd_url = _h.escape(str(cd.get("source_url") or "https://www.cbc.gov.tw/tw/lp-1163-1.html"), quote=True)
    history_json = json.dumps(history, ensure_ascii=False).replace("</", "<\\/")
    cd_history_json = json.dumps(cd_history, ensure_ascii=False).replace("</", "<\\/")

    return (
        '<details class="cbc-policy-panel" id="cbcPolicyPanel" ontoggle="if(this.open)setupCbcPolicyHome()">'
        '<summary class="cbc-policy-summary"><div>'
        '<p class="cbc-policy-kicker">' + bi("中央銀行政策", "Central bank policy") + '</p>'
        '<h2>' + bi("央行政策與流動性", "CBC policy & liquidity") + '</h2>'
        '<p>' + bi("政策利率、定存單餘額與資金價格；點擊展開查看。",
                   "Policy rates, outstanding CDs and the price of liquidity. Tap to expand.") + '</p>'
        '</div><span class="cbc-policy-chevron" aria-hidden="true">⌄</span></summary>'
        '<div class="cbc-policy-body">'
        '<div class="cbc-current-grid">'
        '<div><small>' + bi("重貼現率", "Rediscount") + '</small><b>' + pct(rates.get("rediscount")) + '</b></div>'
        '<div><small>' + bi("擔保放款融通利率", "Secured accommodation") + '</small><b>' + pct(rates.get("secured")) + '</b></div>'
        '<div><small>' + bi("短期融通利率", "Short-term accommodation") + '</small><b>' + pct(rates.get("short_term")) + '</b></div>'
        '</div>'
        '<div class="cbc-chart-head"><div><h3>' + bi("央行政策利率走勢", "CBC policy-rate history") + '</h3>'
        '<p>' + bi("同圖比較三項政策利率；政策未調整期間會維持水平。",
                   "All three policy rates on one chart; unchanged policy appears as a flat line.") + '</p></div>'
        '<div class="cbc-periods" role="group" aria-label="央行政策利率圖表期間">'
        '<button type="button" data-cbc-days="93">3個月</button>'
        '<button type="button" data-cbc-days="365">1年</button>'
        '<button type="button" class="on" data-cbc-days="1095">3年</button></div></div>'
        '<div class="cbc-chart-legend"><span><i class="r1"></i>' + bi("重貼現率", "Rediscount") + '</span>'
        '<span><i class="r2"></i>' + bi("擔保放款", "Secured") + '</span>'
        '<span><i class="r3"></i>' + bi("短期融通", "Short-term") + '</span></div>'
        '<div id="cbcPolicyChart" class="cbc-chart-shell"><div class="status">' + bi("展開後繪製圖表…", "Chart loads when expanded…") + '</div></div>'
        '<script type="application/json" id="cbcPolicyHistory">' + history_json + '</script>'
        '<article class="cbc-cd-card"><div><small>' + bi("定期存單未到期餘額", "Outstanding CBC certificates of deposit") + '</small>'
        '<strong>' + _h.escape(cd_main) + '</strong><em>' + _h.escape(cd_sub) + '</em></div>'
        '<p>' + bi("央行發行定存單會吸收金融體系資金；餘額變化可作為觀察市場流動性的其中一個量化指標。",
                   "CBC certificates of deposit absorb banking-system liquidity; the outstanding balance is one liquidity gauge.") + '</p></article>'
        '<div class="cbc-chart-head cbc-cd-chart-head"><div><h3>' + bi("定期存單未到期餘額走勢", "Outstanding CBC CD balance") + '</h3>'
        '<p>' + bi("以央行公開市場操作公告建立歷史，單位為億元。",
                   "History is built from CBC open-market-operation releases; values are in NT$100 million.") + '</p></div>'
        '<div class="cbc-periods" role="group" aria-label="定期存單未到期餘額圖表期間">'
        '<button type="button" data-cbc-cd-days="93">3個月</button>'
        '<button type="button" data-cbc-cd-days="365">1年</button>'
        '<button type="button" class="on" data-cbc-cd-days="1095">3年</button></div></div>'
        '<div id="cbcCdChart" class="cbc-chart-shell cbc-cd-chart-shell"><div class="status">' + bi("展開後繪製圖表…", "Chart loads when expanded…") + '</div></div>'
        '<script type="application/json" id="cbcCdHistory">' + cd_history_json + '</script>'
        '<div class="cbc-policy-meta"><span>' + bi("利率調整日", "Rate effective date") + '：' + rate_date
        + ' · ' + bi("定存單資料日", "CD balance date") + '：' + cd_date + '</span>'
        '<span>' + bi("資料來源", "Sources") + '：'
        '<a href="https://www.cbc.gov.tw/tw/lp-640-1.html" target="_blank" rel="noopener">CBC</a> · '
        '<a href="' + cd_url + '" target="_blank" rel="noopener">' + bi("公開市場操作", "Open-market operations") + '</a></span></div>'
        '</div></details>'
    )


def _cbc_loan_rate():
    """五大銀行新承做放款加權平均利率（合計-利率，dataset 6551 月資料，綠燈，每月更新）。
    CSV 期間格式 YYYYMmm，最後一列為最新。回傳 (YYYY-MM, rate) 或 None。快取 24h。"""
    cached = _load_cache("tw_loanrate.json", 24)
    if cached:
        return tuple(cached)
    url = ("https://www.cbc.gov.tw/public/data/OpenData/"
           "%E7%B6%93%E7%A0%94%E8%99%95/EH45M01.csv")   # 經研處
    r = requests.get(url, timeout=15, headers=UA, verify=False)
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig", errors="ignore"))))
    last = None
    if rows:
        try:
            ci = rows[0].index("合計-利率")
        except ValueError:
            ci = len(rows[0]) - 1
        for row in rows[1:]:
            if len(row) <= ci or not row[0].strip():
                continue
            try:
                val = float(row[ci])
            except ValueError:
                continue
            period = row[0].strip().replace("M", "-")   # 2026M05 → 2026-05
            last = [period, val]
    if last:
        _save_cache("tw_loanrate.json", last)
        return tuple(last)
    return None


def _cbc_usdtwd():
    """央行『銀行間市場新臺幣對美元收盤匯率』日資料（綠燈，每營業日更新）。
    CSV：日期(YYYYMMDD),NTD/USD，由舊到新。回傳 (YYYYMMDD, rate) 或 None。快取 12h。"""
    cached = _load_cache("tw_usdtwd.json", 12)
    if cached:
        return tuple(cached)
    url = ("https://www.cbc.gov.tw/public/data/OpenData/"
           "%E5%A4%96%E5%8C%AF%E5%B1%80/FTDOpenData015.csv")   # 外匯局
    r = requests.get(url, timeout=15, headers=UA, verify=False)
    last = None
    for ln in r.content.decode("utf-8-sig", errors="ignore").strip().splitlines()[1:]:
        parts = ln.split(",")
        if len(parts) < 2:
            continue
        try:
            last = [parts[0].strip(), float(parts[1])]
        except ValueError:
            continue
    if last:
        _save_cache("tw_usdtwd.json", last)
        return tuple(last)
    return None


def _tw_treasury_yields():
    """櫃買中心最近交易日的台灣 2Y／10Y 指標公債殖利率。

    櫃買中心先回傳當月每日殖利率曲線檔案，再由最新一份官方 XLS 的
    Treasury Yield Curve 工作表讀取 EBTS 成交量加權平均殖利率。
    """
    import xlrd

    now = datetime.now()
    months = []
    for offset in (0, 1):
        y, m = now.year, now.month - offset
        if m <= 0:
            y -= 1
            m += 12
        months.append("%04d/%02d/01" % (y, m))

    rows = []
    for month in months:
        r = requests.post(
            "https://www.tpex.org.tw/www/zh-tw/bond/govDaily2",
            data={"date": month, "fileCode": "Curve", "response": "json"},
            headers=UA, timeout=20,
        )
        r.raise_for_status()
        payload = r.json()
        tables = payload.get("tables") or []
        if payload.get("stat") == "ok" and tables:
            rows = tables[0].get("data") or []
        if rows:
            break
    if not rows:
        return {}

    roc_date, path = rows[0][0], rows[0][1]
    xls = requests.get("https://www.tpex.org.tw" + path, headers=UA, timeout=20)
    xls.raise_for_status()
    sheet = xlrd.open_workbook(file_contents=xls.content).sheet_by_index(0)
    values = {}
    for row in range(1, sheet.nrows):
        tenor = str(sheet.cell_value(row, 1))
        try:
            value = round(float(sheet.cell_value(row, 2)), 4)
        except (TypeError, ValueError):
            continue
        if tenor.startswith("2年"):
            values["tw2y"] = value
        elif tenor.startswith("10年"):
            values["tw10y"] = value

    parts = str(roc_date).split("/")
    if len(parts) == 3:
        date = "%04d-%s-%s" % (int(parts[0]) + 1911, parts[1], parts[2])
    else:
        date = str(roc_date)
    return {key: (date, value) for key, value in values.items()}


_TW_HPI_FALLBACK = {
    "2016Q1": 99.32,
    "2021Q1": 110.61,
    "2025Q1": 149.03,
    "2025Q4": 145.52,
    "2026Q1": 143.85,
}


def _tw_housing_index_series():
    """內政部全國住宅價格季指數；新資料失敗時沿用舊快取與官方錨點。"""
    cached = _load_cache("tw_housing_index_v1.json", 24)
    values = dict(cached) if isinstance(cached, dict) else {}
    if not values:
        try:
            r = requests.get(
                "https://pip.moi.gov.tw/Publicize/Info/E1060",
                timeout=15,
                headers={"User-Agent": "Mozilla/5.0 StockCoffee/1.0",
                         "Accept-Language": "zh-TW,zh;q=0.9"},
            )
            r.raise_for_status()
            text = re.sub(r"<[^>]+>", " ", r.text)
            text = re.sub(r"&nbsp;|&#160;", " ", text)
            text = re.sub(r"\s+", " ", text)
            for roc_year, quarter, raw in re.findall(
                    r"(?<!\d)(1\d{2})\s*年第\s*([1-4])\s*季\s+([0-9]+(?:\.[0-9]+)?)",
                    text):
                value = float(raw)
                if 50 <= value <= 250:
                    values["%04dQ%s" % (int(roc_year) + 1911, quarter)] = value
            if values:
                _save_cache("tw_housing_index_v1.json", values)
        except Exception:
            stale = _load_cache("tw_housing_index_v1.json", None)
            if isinstance(stale, dict):
                values.update(stale)
    for key, value in _TW_HPI_FALLBACK.items():
        values.setdefault(key, value)
    return values


def _broad_growth(series, latest, base):
    if latest not in series or base not in series or not series.get(base):
        return None
    return (float(series[latest]) / float(series[base]) - 1.0) * 100.0


def _broad_rate(cpi_rate, housing_rate):
    if cpi_rate is None or housing_rate is None:
        return None
    return ((1 + cpi_rate / 100.0) ** 0.75
            * (1 + housing_rate / 100.0) ** 0.25 - 1) * 100.0


def _tw_broad_inflation_data():
    cpi = {}
    for period, value in (_tw_cpi_index_series() or {}).items():
        m = re.fullmatch(r"(\d{4})M(\d{2})", str(period))
        if m:
            cpi["%s-%s" % (m.group(1), m.group(2))] = float(value)

    housing = {}
    usable = []
    for qkey, value in _tw_housing_index_series().items():
        m = re.fullmatch(r"(\d{4})Q([1-4])", str(qkey))
        if not m:
            continue
        month_key = "%04d-%02d" % (int(m.group(1)), int(m.group(2)) * 3)
        housing[month_key] = float(value)
        if month_key in cpi:
            usable.append((qkey, month_key))
    if not usable:
        return None

    latest_q, latest = max(usable)
    year, month = map(int, latest.split("-"))
    periods = []
    for label, base in (
        ("近一年", "%04d-%02d" % (year - 1, month)),
        ("本年度", "%04d-12" % (year - 1)),
        ("近五年", "%04d-%02d" % (year - 5, month)),
        ("近十年", "%04d-%02d" % (year - 10, month)),
    ):
        cpi_rate = _broad_growth(cpi, latest, base)
        housing_rate = _broad_growth(housing, latest, base)
        broad = _broad_rate(cpi_rate, housing_rate)
        if broad is not None:
            periods.append({"label": label, "latest": latest, "base": base,
                            "cpi": round(cpi_rate, 2),
                            "housing": round(housing_rate, 2),
                            "broad": round(broad, 2)})
    return {
        "source_period": latest_q,
        "source_note": "主計總處 CPI（月）+ 內政部全國住宅價格指數（季），以季末月份對齊",
        "periods": periods,
        "weights": {"cpi": 0.75, "housing": 0.25},
        "estimated": True,
    } if periods else None


def _macro_data(force=False):
    """組裝台美日公債殖利率、CPI 與美日近三年曲線。"""
    previous = _load_cache(MACRO_CACHE_FILE, None)
    if not force and previous is not None:
        return previous
    now = datetime.utcnow()
    d3y = (now - timedelta(days=365 * 3 + 10)).strftime("%Y-%m-%d")
    items = []

    def build_level(key, label, unit, s, freq=None):
        if not s:
            return
        d, v = s[-1]
        it = {"key": key, "label": label, "unit": unit, "value": round(v, 2),
              "date": _period_label(d, freq)}
        if len(s) >= 2:
            it["chg"] = round(v - s[-2][1], 2)
        items.append(it)

    def _period_label(d, freq):
        """FRED 用期間第一天當日期標籤，改成人看得懂的期間表示。
        季頻 2026-01-01 → 2026 Q1；月頻 2026-06-01 → 2026-06。"""
        try:
            y, m = int(d[:4]), int(d[5:7])
        except (ValueError, IndexError):
            return d
        if freq == "q":
            return "%d Q%d" % (y, (m - 1) // 3 + 1)
        if freq == "m":
            return "%d-%02d" % (y, m)
        return d

    # 各來源並行抓取；任何單一市場暫時失敗時，仍顯示其餘可用資料。
    us_series, tw_yields, jp_series = {}, {}, {}
    try:
        with ThreadPoolExecutor(max_workers=4) as ex:
            us_future = ex.submit(_treasury_yield_series, d3y)
            tw_future = ex.submit(_tw_treasury_yields)
            cpi_future = ex.submit(_tw_cpi_cumulative)
            jp_future = ex.submit(_jgb_yield_series, d3y)
            try:
                us_series = us_future.result(timeout=90)
            except Exception:
                # 財政部短暫不可用時保留 FRED 後援，不讓美債整組消失。
                us_series = {
                    "us2y": _fred_series("DGS2", d3y),
                    "us10y": _fred_series("DGS10", d3y),
                    "us30y": _fred_series("DGS30", d3y),
                }
            try:
                tw_yields = tw_future.result(timeout=45)
            except Exception:
                tw_yields = {}
            try:
                tw_cpi = cpi_future.result(timeout=80)
            except Exception:
                tw_cpi = {}
            try:
                jp_series = jp_future.result(timeout=40)
            except Exception:
                jp_series = {}
    except Exception:
        tw_cpi = {}

    dgs2 = us_series.get("us2y", [])
    dgs10 = us_series.get("us10y", [])
    dgs30 = us_series.get("us30y", [])
    for key, label in (("tw2y", "台灣 2 年期公債"), ("tw10y", "台灣 10 年期公債")):
        if key in tw_yields:
            d, value = tw_yields[key]
            items.append({"key": key, "label": label, "unit": "%",
                          "value": value, "date": d})
    build_level("us2y", "美債 2Y", "%", dgs2)
    build_level("us10y", "美債 10Y", "%", dgs10)
    build_level("us30y", "美債 30Y", "%", dgs30)
    for key, label in (("jp2y", "日債 2Y"), ("jp10y", "日債 10Y"), ("jp30y", "日債 30Y")):
        build_level(key, label, "%", jp_series.get(key, []))
    for key, label in (("tw_cpi_ytd", "台灣本年度累積 CPI"),
                       ("tw_cpi_5y", "台灣近五年累積 CPI"),
                       ("tw_cpi_10y", "台灣近十年累積 CPI")):
        value = tw_cpi.get(key) if isinstance(tw_cpi, dict) else None
        if value:
            items.append({"key": key, "label": label, "unit": "%",
                          "value": value["value"], "date": value["date"],
                          "base_date": value["base_date"]})
    history, conclusions = _us_yield_analysis({"us2y": dgs2, "us10y": dgs10, "us30y": dgs30})
    jp_history, _ = _us_yield_analysis({
        "us2y": jp_series.get("jp2y", []),
        "us10y": jp_series.get("jp10y", []),
        "us30y": jp_series.get("jp30y", []),
    })
    jp_history = [{"date": row["date"], "jp2y": row["us2y"],
                   "jp10y": row["us10y"], "jp30y": row["us30y"]}
                  for row in jp_history]
    try:
        broad_inflation = _tw_broad_inflation_data()
    except Exception:
        broad_inflation = None

    # 單一來源暫時失敗時保留上一版該市場，不讓一次網路錯誤清掉可用內容。
    if previous:
        fresh_keys = {it.get("key") for it in items}
        items.extend(it for it in previous.get("items", []) if it.get("key") not in fresh_keys)
        if not history:
            history = previous.get("yield_history", [])
            conclusions = previous.get("yield_conclusions", [])
        if not jp_history:
            jp_history = previous.get("jp_yield_history", [])
        if not broad_inflation:
            broad_inflation = previous.get("broad_inflation")
    data = {"items": items, "yield_history": history, "jp_yield_history": jp_history,
            "yield_conclusions": conclusions, "broad_inflation": broad_inflation,
            "updated": now.strftime("%Y-%m-%d"),
            "fetched_at": _tpe_now().strftime("%Y-%m-%d %H:%M")}
    if items:
        _save_cache(MACRO_CACHE_FILE, data)
    return data


# ---------------- 市值排名 ----------------

def _stock_parts(row):
    """市值列：(code, 中文名, 市值億, 產業[, 英文名])。缺英文時回退中文名。"""
    code, name = row[0], row[1]
    cap = row[2] if len(row) > 2 else 0
    industry = row[3] if len(row) > 3 else "-"
    name_en = str(row[4]).strip() if len(row) > 4 and row[4] else name
    return code, name, cap, industry, name_en


def _is_equity_code(code):
    """普通股四碼。ETF／權證／特別股代號不是四位純數字。"""
    code = str(code or "").strip()
    return len(code) == 4 and code.isdigit()


def _row_float(row, *keys):
    for key in keys:
        raw = row.get(key)
        if raw in (None, "", "-", "----", "－", "---"):
            continue
        try:
            return float(str(raw).replace(",", "").strip())
        except (TypeError, ValueError):
            continue
    return None


def _industry_label(code):
    return INDUSTRY.get(str(code or "").strip().zfill(2), "-")


def _stock_market(code):
    """回傳 tse／otc。查不到時預設上市，避免舊快取沒市場欄就整批沒報價。"""
    code = str(code or "").strip()
    markets = _load_cache("stock_markets_v1.json", None) or {}
    market = markets.get(code)
    if market in ("tse", "otc"):
        return market
    for name in ("top_stocks_v4.json", "top_stocks_v3.json"):
        for row in (_load_cache(name, None) or []):
            if str(row[0]) == code:
                if len(row) > 5 and row[5] in ("tse", "otc"):
                    return row[5]
                return "tse"
    return "tse"


def _mis_ex_ch(code):
    prefix = "otc" if _stock_market(code) == "otc" else "tse"
    return "%s_%s.tw" % (prefix, code)


def _stock_identity_lookup():
    """只讀市值快取，不連網。{code: {name, name_en, industry}}。"""
    for name in ("top_stocks_v4.json", "top_stocks_v3.json", "top_stocks_v2.json"):
        cached = _load_cache(name, None) or []
        if cached:
            out = {}
            for row in cached:
                code, zh, _cap, industry, name_en = _stock_parts(row)
                out[str(code)] = {"name": zh, "name_en": name_en,
                                  "industry": industry}
            return out
    return {}


def _name_en_lookup():
    """只讀市值快取，不連網。測試與離線種子頁都要能補英文名。"""
    return {code: meta["name_en"] for code, meta in _stock_identity_lookup().items()}


def _stamp_name_en_tree(obj, en=None, identities=None):
    """給帶 code 的股票物件補名稱。空的中文名／產業也一併從市值快取補上。"""
    if en is None:
        identities = _stock_identity_lookup()
        en = {code: meta["name_en"] for code, meta in identities.items()}
    if isinstance(obj, list):
        for item in obj:
            _stamp_name_en_tree(item, en, identities)
    elif isinstance(obj, dict):
        code = obj.get("code")
        if code:
            code = str(code)
            meta = (identities or {}).get(code) or {}
            if not str(obj.get("name") or "").strip() and meta.get("name"):
                obj["name"] = meta["name"]
            if not str(obj.get("industry") or "").strip() and meta.get("industry"):
                obj["industry"] = meta["industry"]
            obj["name_en"] = en.get(code, obj.get("name") or code)
        for value in obj.values():
            if isinstance(value, (list, dict)):
                _stamp_name_en_tree(value, en, identities)
    return obj


def _listed_company_profiles(rows):
    """TWSE t187ap03_L → {code: {shares, name, name_en, industry}}。不含 ETF／權證。"""
    out = {}
    for row in rows or []:
        code = str(row.get("公司代號") or "").strip()
        if not _is_equity_code(code):
            continue
        shares = _row_float(row, "已發行普通股數或TDR原股發行股數")
        if not shares or shares <= 0:
            continue
        zh = (row.get("公司簡稱") or code).strip()
        en = (row.get("英文簡稱") or row.get("英文名稱") or "").strip()
        out[code] = {
            "shares": shares,
            "name": zh,
            "name_en": en or zh,
            "industry": _industry_label(row.get("產業別")),
            "market": "tse",
        }
    return out


def _otc_company_profiles(rows):
    """TPEx mopsfin_t187ap03_O → 同上。上櫃公司基本資料，不含興櫃／ETF／權證。"""
    out = {}
    for row in rows or []:
        code = str(row.get("SecuritiesCompanyCode") or row.get("公司代號") or "").strip()
        if not _is_equity_code(code):
            continue
        shares = _row_float(row, "IssueShares", "已發行普通股數或TDR原股發行股數")
        if not shares or shares <= 0:
            continue
        zh = (row.get("CompanyAbbreviation") or row.get("公司簡稱") or code).strip()
        en = (row.get("Symbol") or row.get("CompanyEnglishAbbreviation") or
              row.get("英文簡稱") or "").strip().replace("\u3000", " ").strip()
        out[code] = {
            "shares": shares,
            "name": zh,
            "name_en": en or zh,
            "industry": _industry_label(row.get("SecuritiesIndustryCode") or
                                        row.get("產業別")),
            "market": "otc",
        }
    return out


def _listed_close_map(rows):
    out = {}
    for row in rows or []:
        code = str(row.get("Code") or row.get("證券代號") or "").strip()
        if not _is_equity_code(code):
            continue
        close = _row_float(row, "ClosingPrice", "收盤價")
        if close and close > 0:
            out[code] = close
    return out


def _otc_close_map(rows):
    out = {}
    for row in rows or []:
        code = str(row.get("SecuritiesCompanyCode") or row.get("Code") or "").strip()
        if not _is_equity_code(code):
            continue
        close = _row_float(row, "Close", "ClosingPrice", "收盤價")
        if close and close > 0:
            out[code] = close
    return out


def _rank_top_equities(profiles, closes, n=300):
    """只保留公司基本資料 ∩ 有收盤價的普通股，按市值排序。"""
    caps = []
    for code, meta in profiles.items():
        close = closes.get(code)
        if not close:
            continue
        zh = meta["name"]
        caps.append((code, zh, close * meta["shares"] / 1e8,
                     meta.get("industry") or "-",
                     meta.get("name_en") or zh,
                     meta.get("market") or "tse"))
    caps.sort(key=lambda x: -x[2])
    return caps[:n]


def get_top_stocks(n=150):
    """市值前 n 大上市＋上櫃普通股 [(code, name, 市值億, 產業, name_en, market), ...]

    股票池是上市與上櫃公司，不含 ETF、權證、興櫃。兩市場合併後再取前 n 大。
    """
    cached = _load_cache("top_stocks_v4.json", 12)
    if cached and any(len(x) < 5 for x in cached):
        cached = None  # 快取格式不符，重新抓取
    if cached is None:
        profiles, closes = {}, {}
        listed_ok = otc_ok = False
        try:
            profiles.update(_listed_company_profiles(
                _get_json("https://openapi.twse.com.tw/v1/opendata/t187ap03_L")))
            listed_ok = True
        except Exception:
            pass
        time.sleep(0.8)
        otc_profile_urls = (
            "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
        )
        for attempt in range(3):
            try:
                for code, meta in _otc_company_profiles(_get_json(
                        otc_profile_urls[0], timeout=60)).items():
                    profiles.setdefault(code, meta)  # 同一代號以上市為準
                otc_ok = True
                break
            except Exception:
                time.sleep(1.2 * (attempt + 1))
        shares = {code: meta["shares"] for code, meta in profiles.items()}
        markets = {code: meta["market"] for code, meta in profiles.items()}
        if shares:
            _save_cache("shares_v1.json", shares)
        if markets:
            _save_cache("stock_markets_v1.json", markets)
        time.sleep(0.8)
        try:
            closes.update(_listed_close_map(_get_json(
                "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")))
        except Exception:
            pass
        time.sleep(0.8)
        otc_close_urls = (
            "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes",
            "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
        )
        for url in otc_close_urls:
            try:
                closes.update(_otc_close_map(_get_json(url, timeout=60)))
                break
            except Exception:
                continue
        cached = _rank_top_equities(profiles, closes, 300)
        if cached and (listed_ok or otc_ok):
            _save_cache("top_stocks_v4.json", cached)
        elif not cached:
            cached = _load_cache("top_stocks_v3.json", None) or []
    return cached[:n]


def _ingest_revenue_rows(rows, out):
    for row in rows or []:
        code = str(row.get("公司代號") or row.get("SecuritiesCompanyCode") or "").strip()
        if not _is_equity_code(code):
            continue

        def _num(*keys):
            v = _row_float(row, *keys)
            return None if v is None else round(v, 1)
        ym = str(row.get("資料年月") or row.get("YearMonth") or
                 row.get("DataYearMonth") or "").strip()
        rec = {"m": _num("營業收入-去年同月增減(%)",
                         "MonthlyRevenueYoY", "OperatingRevenueYoY"),
               "acc": _num("累計營業收入-前期比較增減(%)",
                           "CumulativeRevenueYoY", "AccumulatedRevenueYoY"),
               "ym": ym}
        if rec["m"] is not None or rec["acc"] is not None:
            out[code] = rec


def get_revenue_yoy():
    """全市場月營收年增率 {code: {"m":本月YOY, "acc":累計YOY, "ym":資料年月}}
    來源上市 t187ap05_L 與上櫃 mopsfin_t187ap05_O，快取 12 小時。
    月營收於每月 10 日前公布，故一天更新一次即可。上櫃端點失敗時上市資料仍可用。"""
    cached = _load_cache("revenue_v2.json", 12)
    if cached is not None:
        return cached
    out = {}
    try:
        _ingest_revenue_rows(
            _get_json("https://openapi.twse.com.tw/v1/opendata/t187ap05_L", timeout=60),
            out)
    except Exception:
        pass
    time.sleep(0.8)
    for url in ("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O",
                "https://www.tpex.org.tw/openapi/v1/t187ap05_O"):
        try:
            _ingest_revenue_rows(_get_json(url, timeout=60), out)
            break
        except Exception:
            continue
    if out:
        _save_cache("revenue_v2.json", out)
    return out


def get_valuation():
    """全市場本益比(PER)與殖利率 {code: {"per":x, "yield":y}}
    來源上市 BWIBBU_ALL 與上櫃 tpex_mainboard_peratio_analysis，快取 12 小時。"""
    cached = _load_cache("valuation_v2.json", 12)
    if cached is None:
        cached = {}
        try:
            for row in _get_json("https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL"):
                code = str(row.get("Code", "")).strip()
                if not _is_equity_code(code):
                    continue
                cached[code] = {"per": _row_float(row, "PEratio", "本益比"),
                                "yield": _row_float(row, "DividendYield", "殖利率(%)", "殖利率")}
        except Exception:
            pass
        time.sleep(0.8)
        try:
            for row in _get_json(
                    "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis",
                    timeout=60):
                code = str(row.get("SecuritiesCompanyCode") or row.get("Code") or "").strip()
                if not _is_equity_code(code):
                    continue
                cached[code] = {
                    "per": _row_float(row, "PriceEarningRatio", "PEratio", "本益比"),
                    "yield": _row_float(row, "YieldRatio", "DividendYield",
                                        "殖利率(%)", "殖利率"),
                }
        except Exception:
            pass
        if cached:
            _save_cache("valuation_v2.json", cached)
    return cached


# ---------------- 歷史股價（TWSE 主 / FinMind 備援）----------------

def _load_corporate_actions():
    """讀取隨網站部署的公司行動因子（上市證交所 ＋ 上櫃櫃買／FinMind）。

    原始官方回應由研究腳本維護；網站只載入精簡種子。讀不到時不猜測、
    不以價格跳點自動修資料，而是回傳空事件並保留原始收盤。
    """
    try:
        mtime = os.path.getmtime(CORPORATE_ACTIONS_FILE)
    except OSError:
        return {}, {}
    if _CORPORATE_ACTIONS_MEMO["mtime"] == mtime:
        return (_CORPORATE_ACTIONS_MEMO["events"],
                _CORPORATE_ACTIONS_MEMO["meta"])
    try:
        with open(CORPORATE_ACTIONS_FILE, "r", encoding="utf-8") as f:
            payload = json.load(f)
        version = int(payload.get("version", 0))
        if version not in (1, 2):
            raise ValueError("unsupported corporate-action seed")
        events = {}
        for code, rows in (payload.get("events") or {}).items():
            parsed = []
            for row in rows:
                try:
                    dt, factor = pd.Timestamp(row[0]), float(row[1])
                    kind = str(row[2]) if len(row) > 2 else "unknown"
                    cash = float(row[3]) if len(row) > 3 else 0.0
                    share_multiplier = float(row[4]) if len(row) > 4 else 1.0
                    complete = bool(row[5]) if len(row) > 5 else False
                except (TypeError, ValueError, IndexError):
                    continue
                if factor > 0 and share_multiplier > 0:
                    parsed.append({"date": dt, "factor": factor, "kind": kind,
                                   "cash_per_share": max(0.0, cash),
                                   "share_multiplier": share_multiplier,
                                   "detail_complete": complete})
            if parsed:
                events[str(code)] = sorted(parsed, key=lambda x: x["date"])
        meta = {k: payload.get(k) for k in
                ("version", "generated_at", "last_event_date", "event_count",
                 "code_count", "source")}
    except Exception:
        return {}, {}
    _CORPORATE_ACTIONS_MEMO.update(mtime=mtime, events=events, meta=meta)
    return events, meta


def _corporate_event_values(event):
    """同時相容新版 dict 與舊測試使用的 tuple 事件。"""
    if isinstance(event, dict):
        return (pd.Timestamp(event["date"]), float(event["factor"]),
                str(event.get("kind", "unknown")),
                float(event.get("cash_per_share", 0.0)),
                float(event.get("share_multiplier", 1.0)),
                bool(event.get("detail_complete", False)))
    return (pd.Timestamp(event[0]), float(event[1]),
            str(event[2]) if len(event) > 2 else "unknown",
            float(event[3]) if len(event) > 3 else 0.0,
            float(event[4]) if len(event) > 4 else 1.0,
            bool(event[5]) if len(event) > 5 else False)


def adjust_close_series(series, code):
    """由 ``close_raw`` 產生向後還原 ``close_adj``；不修改傳入序列。

    事件日已是新價格基準，因此只把事件日之前的收盤乘上
    ``參考價 ÷ 前收盤``。未發生的未來事件不套用，確保最新還原價永遠與
    最新原始收盤一致。
    """
    try:
        raw = pd.Series(series).dropna().astype(float).copy()
        raw.index = pd.to_datetime(raw.index)
        raw = raw[~raw.index.duplicated(keep="last")].sort_index()
    except Exception:
        raw = pd.Series(dtype=float)
    if raw.empty:
        raw.attrs.update(price_basis="adjusted_close", adjustment_source="none")
        return raw
    events, meta = _load_corporate_actions()
    if not meta or not events:
        raise RuntimeError("找不到 corporate_actions_seed.json，不能安全計算還原收盤")
    adj = raw.copy()
    last = adj.index[-1]
    applied = 0
    for event in events.get(str(code), []):
        event_date, factor, _kind, _cash, _share_multiplier, _complete = \
            _corporate_event_values(event)
        if event_date > last:
            continue
        mask = adj.index < event_date
        if bool(mask.any()):
            adj.loc[mask] *= factor
            applied += 1
    adj.attrs.update(
        price_basis="adjusted_close",
        adjustment_source=meta.get("source") or "unavailable",
        adjustment_events=applied,
        adjustment_seed_date=meta.get("generated_at"),
    )
    return adj


def adjust_ohlcv_frame(frame, code):
    """向後還原 OHLCV，不修改原始 DataFrame。

    價格欄位使用證交所事件價格因子。成交量只在股數真的發生變化時，
    以新股數基準放大事件前成交量；純現金股利不改成交量。
    """
    try:
        raw = pd.DataFrame(frame).copy()
        raw.index = pd.to_datetime(raw.index)
        raw = raw[~raw.index.duplicated(keep="last")].sort_index()
    except Exception:
        raw = pd.DataFrame()
    if raw.empty:
        raw.attrs.update(price_basis="adjusted_ohlcv", adjustment_source="none")
        return raw
    events, meta = _load_corporate_actions()
    if not meta or not events:
        raise RuntimeError("找不到 corporate_actions_seed.json，不能安全還原 OHLCV")
    adjusted = raw.copy()
    last, applied = adjusted.index[-1], 0
    price_cols = [c for c in ("open", "high", "low", "close") if c in adjusted]
    for event in events.get(str(code), []):
        dt, factor, _kind, _cash, share_multiplier, _complete = \
            _corporate_event_values(event)
        if dt > last:
            continue
        mask = adjusted.index < dt
        if not bool(mask.any()):
            continue
        for col in price_cols:
            adjusted.loc[mask, col] = pd.to_numeric(
                adjusted.loc[mask, col], errors="coerce") * factor
        if "volume" in adjusted and share_multiplier != 1.0:
            if _complete:
                adjusted.loc[mask, "volume"] = pd.to_numeric(
                    adjusted.loc[mask, "volume"], errors="coerce") * share_multiplier
            else:
                # 價格因子無法拆出現金與換股率時，寧可把事件前成交量標成
                # 缺值，也不能用價格跳動猜股數而產生假的換手率。
                adjusted.loc[mask, "volume"] = float("nan")
        applied += 1
    adjusted.attrs.update(
        price_basis="adjusted_ohlcv",
        volume_basis="current_share_equivalent",
        adjustment_source=meta.get("source") or "unavailable",
        adjustment_events=applied,
        volume_adjustment_complete=not bool(
            "volume" in adjusted and adjusted["volume"].isna().any()),
        adjustment_seed_date=meta.get("generated_at"),
    )
    return adjusted


def _raw_close_series(series):
    """正規化原始收盤並標明口徑；供交易參考與雙軌測試使用。"""
    try:
        raw = pd.Series(series).dropna().astype(float).copy()
        raw.index = pd.to_datetime(raw.index)
        raw = raw[~raw.index.duplicated(keep="last")].sort_index()
    except Exception:
        raw = pd.Series(dtype=float)
    raw.attrs["price_basis"] = "raw_close"
    return raw


def _naive_session_index(index):
    """收盤序列日期一律落到台北日曆日，避免上櫃長期檔與上市日檔比對失敗。"""
    idx = pd.to_datetime(index)
    tz = getattr(idx, "tz", None)
    if tz is not None:
        idx = idx.tz_convert("Asia/Taipei").tz_localize(None)
    return idx.normalize()


def _twse_day_closes(date_str):
    url = ("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
           f"?date={date_str}&type=ALLBUT0999&response=json")
    r = requests.get(url, headers=HEADERS, timeout=30)
    j = r.json()
    if j.get("stat") != "OK":
        return None
    for tbl in j.get("tables", []):
        fields = tbl.get("fields", [])
        if "證券代號" in fields and "收盤價" in fields:
            ic, ip = fields.index("證券代號"), fields.index("收盤價")
            out = {}
            for row in tbl.get("data", []):
                code = str(row[ic]).strip()
                if not _is_equity_code(code):
                    continue
                try:
                    out[code] = float(str(row[ip]).replace(",", ""))
                except ValueError:
                    continue
            return out or None
    return None


def _tpex_roc_to_iso(s):
    s = str(s or "").strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    if len(s) == 7 and s.isdigit():
        return "%04d-%02d-%02d" % (int(s[:3]) + 1911, int(s[3:5]), int(s[5:7]))
    if len(s) == 8 and s.isdigit():
        return "%s-%s-%s" % (s[:4], s[4:6], s[6:8])
    return ""


def _tpex_keep_otc_closes(closes):
    """TPEX 主板已是上櫃。只排除已知上市代號；市場對照缺檔時不能整批丟掉。"""
    out = dict(closes or {})
    markets = _load_cache("stock_markets_v1.json", None) or {}
    if not markets:
        return out
    return {code: price for code, price in out.items()
            if markets.get(code) != "tse"}


def _tpex_cache_covers_session(payload, expected=None):
    expected = expected or _expected_last_session()
    return bool(isinstance(payload, dict) and payload.get("closes")
                and str(payload.get("date") or "") >= expected)


_TPEX_FETCH_MEMO = {"expected": None, "tried": False}


def _tpex_latest_equity_closes(force=False):
    """上櫃最新交易日普通股收盤。官方快照沒有歷史日期參數。

    ⚠️ 不能用 12 小時 mtime。盤前寫入的快照日期還是上一交易日，
       收盤後 overlay 對不上今天的 ``day_*.json``，上漲家數分母就只剩上市。
    """
    cached = _load_cache("tpex_latest_closes_v1.json", None)
    expected = _expected_last_session()
    if not force and _tpex_cache_covers_session(cached, expected):
        return cached.get("date") or "", cached["closes"]
    if not force and _TPEX_FETCH_MEMO["tried"] and _TPEX_FETCH_MEMO["expected"] == expected:
        if isinstance(cached, dict) and cached.get("closes"):
            return cached.get("date") or "", cached["closes"]
        return "", {}
    _TPEX_FETCH_MEMO["expected"] = expected
    _TPEX_FETCH_MEMO["tried"] = True
    rows = None
    for url in ("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes",
                "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"):
        try:
            rows = _get_json(url, timeout=60)
            if rows:
                break
        except Exception:
            continue
    if rows:
        date = _tpex_roc_to_iso((rows[0] or {}).get("Date"))
        closes = _tpex_keep_otc_closes(_otc_close_map(rows))
        if closes:
            _save_cache("tpex_latest_closes_v1.json",
                        {"date": date, "closes": closes})
            return date, closes
    if isinstance(cached, dict) and cached.get("closes"):
        return cached.get("date") or "", cached["closes"]
    return "", {}


def _persist_otc_into_day_file(date_iso, extra):
    """把上櫃收盤寫進當天 day 檔，之後讀歷史不再依賴最新快照。"""
    if not date_iso or not extra:
        return
    name = "day_%s.json" % str(date_iso).replace("-", "")
    cached = _load_cache(name, None)
    closes = dict((cached or {}).get("closes") or {})
    before = len(closes)
    for code, price in extra.items():
        try:
            px = float(price)
        except (TypeError, ValueError):
            continue
        if px > 0:
            closes[str(code)] = px
    if len(closes) > before:
        _save_cache(name, {"closes": closes})


def _overlay_otc_closes(dt, listed_closes):
    """舊的 day_*.json 只有上市；同一天若上櫃快照對得上日期就併進去。"""
    merged = dict(listed_closes or {})
    iso = dt.strftime("%Y-%m-%d")
    try:
        snap_date, snap = _tpex_latest_equity_closes()
    except Exception:
        return merged
    if snap and snap_date == iso:
        merged.update(snap)
        try:
            _persist_otc_into_day_file(iso, snap)
        except Exception:
            pass
    return merged


def _finmind_day_closes(date_iso):
    params = {"dataset": "TaiwanStockPrice",
              "start_date": date_iso, "end_date": date_iso}
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    r = requests.get("https://api.finmindtrade.com/api/v4/data",
                     params=params, timeout=30)
    data = r.json().get("data", [])
    if not data:
        return None
    out = {}
    for row in data:
        code = str(row.get("stock_id", "")).strip()
        if _is_equity_code(code):
            out[code] = float(row["close"])
    return out or None


def _get_day_closes(dt):
    name = f"day_{dt.strftime('%Y%m%d')}.json"
    # 歷史收盤與休市日一旦確定就不會改；RS 250 日最舊資料常超過 365 個日曆日，
    # 若設一年 TTL，預抓每天都會反覆下載尾端日期。異常檔由手動 clear=day 處理。
    cached = _load_cache(name, None)
    if cached is not None:
        closes = cached.get("closes")
        if closes:
            return _overlay_otc_closes(dt, closes)
        return closes
    closes, source_answered = None, False
    try:
        closes = _twse_day_closes(dt.strftime("%Y%m%d"))
        source_answered = True     # 沒拋例外＝證交所有正常回答（回 None 就是那天沒開盤）
        time.sleep(1.2)
    except Exception:
        pass
    if closes is None:
        try:
            closes = _finmind_day_closes(dt.strftime("%Y-%m-%d"))
            source_answered = True
        except Exception:
            pass

    # ⚠️⚠️ **「休市日」與「抓取失敗」必須分開。兩者的 closes 都是 None。**
    #   · 休市日：來源正常回應但說沒有資料 → **要快取 null**，
    #     否則每次預抓都要重試十幾個國定假日（每次 sleep 1.2 秒，白白浪費）。
    #     這是刻意的設計，不要「順手修掉」。
    #   · 抓取失敗：連線斷、逾時、5xx → **絕對不能快取**。
    #     這個檔的 TTL 是一年，存下去等於**把那天永久誤記成休市**，再也不會重抓。
    #     行程被砍或網路瞬斷時最容易發生。
    if source_answered and (dt.date() != _tpe_now().date()
                            or _tpe_now().hour >= 15):
        if closes:
            closes = _overlay_otc_closes(dt, closes)
        _save_cache(name, {"closes": closes})
    elif closes:
        closes = _overlay_otc_closes(dt, closes)
    return closes


# ---------------- 個股逐日成交量 ----------------
#
# ``day_*.json`` 只存收盤價，而且有十幾個地方在讀它，所以成交量另外存一份
# ``dayvol_YYYYMMDD.json``：``{"volumes": {code: 成交股數}, "otc": bool}``。
#   · 上市：證交所 MI_INDEX（與逐日收盤同一張表，多讀「成交股數」欄）
#   · 上櫃：櫃買中心每日收盤行情（新版 dailyQ → 舊版 stk_quote_result 備援）
#   · 兩者缺一 → FinMind 當日全市場 TaiwanStockPrice 的 Trading_Volume 補齊
# ⚠️ **只在預抓流程抓。** 個股頁只讀檔，不在使用者請求期間連網。
# ⚠️ 與 ``_get_day_closes`` 相同：休市（來源正常回答但沒資料）要快取 null，
#    抓取失敗絕不能快取；上櫃缺資料的那天只暫存，下次預抓再補。

DAY_VOLUME_SESSIONS = 250          # 個股頁 K 棒最長顯示近一年
# 同一次下載的「開盤價」順手存進 dayvol 檔（"opens"）；舊檔沒有這欄時預抓會重抓一次。
# 只在預抓的單一執行緒裡用，抓每一天之前清空。
_DAY_OPENS_SCRATCH = {}
DAY_VOLUME_RETRY_HOURS = 6         # 上櫃缺漏的檔多久後重試


def _volume_map_from_json(j):
    """從證交所／櫃買中心的 JSON 找出「代號 → 成交股數」。

    欄位用表頭名稱比對（含「代號」與「成交股數」），不寫死欄位位置；
    櫃買中心改版過好幾次，舊版沒有表頭的 ``aaData`` 才退回固定位置。
    """
    out = {}

    def ingest(fields, rows):
        fields = [str(f) for f in (fields or [])]
        ic = next((i for i, f in enumerate(fields) if "代號" in f), None)
        iv = next((i for i, f in enumerate(fields) if "成交股數" in f), None)
        if ic is None or iv is None:
            return False
        for row in rows or []:
            try:
                code = str(row[ic]).strip()
                raw = str(row[iv]).replace(",", "").strip()
            except (IndexError, TypeError):
                continue
            if not _is_equity_code(code) or not raw:
                continue
            try:
                out[code] = int(float(raw))
            except ValueError:
                continue
        return True

    if not isinstance(j, dict):
        return out
    for tbl in j.get("tables") or []:
        if isinstance(tbl, dict) and ingest(tbl.get("fields"), tbl.get("data")):
            if out:
                return out
    if j.get("fields") and ingest(j.get("fields"), j.get("data")) and out:
        return out
    # 櫃買舊版：aaData 每列 [代號, 名稱, 收盤, 漲跌, 開盤, 最高, 最低, 均價, 成交股數, ...]
    if j.get("aaData"):
        ingest(["代號", "名稱", "收盤", "漲跌", "開盤", "最高", "最低", "均價", "成交股數"],
               j.get("aaData"))
    return out


def _open_map_from_json(j):
    """從證交所／櫃買中心的 JSON 找出「代號 → 開盤價」（給個股頁 K 棒用）。"""
    out = {}

    def ingest(fields, rows):
        fields = [str(f) for f in (fields or [])]
        ic = next((i for i, f in enumerate(fields) if "代號" in f), None)
        io = next((i for i, f in enumerate(fields) if f.strip() in ("開盤價", "開盤")), None)
        if ic is None or io is None:
            return False
        for row in rows or []:
            try:
                code = str(row[ic]).strip()
                raw = str(row[io]).replace(",", "").strip()
            except (IndexError, TypeError):
                continue
            if not _is_equity_code(code) or not raw:
                continue
            try:
                px = float(raw)
            except ValueError:
                continue
            if px > 0:
                out[code] = px
        return True

    if not isinstance(j, dict):
        return out
    for tbl in j.get("tables") or []:
        if isinstance(tbl, dict) and ingest(tbl.get("fields"), tbl.get("data")) and out:
            return out
    if j.get("fields") and ingest(j.get("fields"), j.get("data")) and out:
        return out
    if j.get("aaData"):
        ingest(["代號", "名稱", "收盤", "漲跌", "開盤"], j.get("aaData"))
    return out


def _twse_day_volumes(date_str):
    """上市當日成交股數；休市回 None，連線失敗拋例外。"""
    url = ("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
           f"?date={date_str}&type=ALLBUT0999&response=json")
    j = requests.get(url, headers=HEADERS, timeout=30).json()
    if j.get("stat") != "OK":
        return None
    vols = _volume_map_from_json(j) or None
    if vols is not None:
        _DAY_OPENS_SCRATCH.update(_open_map_from_json(j))
    return vols


def _tpex_day_volumes(dt):
    """上櫃當日成交股數。兩個官方端點都失敗回空 dict。"""
    roc = "%d/%02d/%02d" % (dt.year - 1911, dt.month, dt.day)
    urls = (
        "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQ"
        "?date=%s&type=EW&response=json" % dt.strftime("%Y/%m/%d"),
        "https://www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/"
        "stk_quote_result.php?l=zh-tw&d=%s&o=json" % roc,
    )
    for url in urls:
        try:
            j = requests.get(url, headers=HEADERS, timeout=30).json()
            got = _volume_map_from_json(j)
        except Exception:
            continue
        got = _tpex_keep_otc_closes(got)      # 只排除已知的上市代號
        if got:
            opens = _open_map_from_json(j)
            _DAY_OPENS_SCRATCH.update({c: v for c, v in opens.items() if c in got})
            return got
    return {}


def _finmind_day_volumes(date_iso):
    params = {"dataset": "TaiwanStockPrice",
              "start_date": date_iso, "end_date": date_iso}
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    r = requests.get("https://api.finmindtrade.com/api/v4/data",
                     params=params, timeout=30)
    out = {}
    for row in r.json().get("data", []) or []:
        code = str(row.get("stock_id", "")).strip()
        if _is_equity_code(code) and row.get("Trading_Volume") is not None:
            try:
                out[code] = int(float(row["Trading_Volume"]))
            except (TypeError, ValueError):
                continue
            try:
                if float(row.get("open") or 0) > 0:
                    _DAY_OPENS_SCRATCH.setdefault(code, float(row["open"]))
            except (TypeError, ValueError):
                pass
    return out


def _get_day_volumes(dt, fetch=True):
    """某交易日全市場成交股數 ``{code: shares}``；休市回 None。

    ``fetch=False`` 只讀檔（個股頁用）。
    """
    name = "dayvol_%s.json" % dt.strftime("%Y%m%d")
    cached = _load_cache(name, None)
    if cached is not None:
        if cached.get("volumes") is None:
            return None                      # 已確認休市
        stale_partial = (not cached.get("otc")) and fetch and \
            _load_cache(name, DAY_VOLUME_RETRY_HOURS) is None
        no_opens = fetch and "opens" not in cached     # 舊檔：補抓一次開盤價
        if not stale_partial and not no_opens:
            return cached.get("volumes") or {}
    if not fetch:
        return {}
    _DAY_OPENS_SCRATCH.clear()
    listed, answered = None, False
    try:
        listed = _twse_day_volumes(dt.strftime("%Y%m%d"))
        answered = True
        time.sleep(1.2)
    except Exception:
        pass
    otc = {}
    if listed is not None or not answered:
        otc = _tpex_day_volumes(dt)
        time.sleep(0.8)
    volumes = dict(listed or {})
    volumes.update(otc)
    if (listed is None and answered is False) or not otc:
        try:
            fm = _finmind_day_volumes(dt.strftime("%Y-%m-%d"))
        except Exception:
            fm = {}
        if fm:
            answered = True
            for code, v in fm.items():
                volumes.setdefault(code, v)
            otc = otc or {c: v for c, v in fm.items() if c not in (listed or {})}
    settled = dt.date() != _tpe_now().date() or _tpe_now().hour >= TW_SETTLE_HOUR
    if answered and settled:
        if listed is None and not volumes:
            _save_cache(name, {"volumes": None})          # 證交所說當天沒開盤
            return None
        if volumes:
            _save_cache(name, {"volumes": volumes, "otc": bool(otc),
                               "opens": dict(_DAY_OPENS_SCRATCH)})
    if not volumes and cached and cached.get("volumes"):
        return cached["volumes"]          # 為補開盤價重抓失敗：沿用舊檔的成交量
    return volumes


def _prefetch_day_volumes(sessions=DAY_VOLUME_SESSIONS, status_cb=None):
    """依已存在的 ``day_*.json``（交易日）補齊近 N 個交易日的成交量檔。"""
    days = []
    for fn in sorted(f for f in os.listdir(CACHE_DIR)
                     if f.startswith("day_") and f.endswith(".json")):
        payload = _load_cache(fn, None) or {}
        if payload.get("closes"):
            days.append(fn[4:12])
    days = days[-sessions:]
    done = 0
    for i, ymd in enumerate(days):
        dt = datetime.strptime(ymd, "%Y%m%d")
        try:
            if _get_day_volumes(dt) is not None:
                done += 1
        except Exception:
            pass
        if status_cb and (i % 10 == 0 or i + 1 == len(days)):
            status_cb("個股成交量 %d/%d 個交易日" % (i + 1, len(days)))
    return done


def get_volume_bulk(codes, dates):
    """只讀檔：``{code: {date_iso: 成交張數}}``。每個 dayvol 檔只讀一次。

    先讀全市場的 ``dayvol_*.json``；某天沒有時退回 FinMind 逐檔下載時存的
    ``long_vol_{code}.json``（股價下載本來就附成交量）。兩者都不連網。
    """
    by_day = {}
    for d in dates:
        key = str(d)[:10]
        try:
            dt = datetime.strptime(key, "%Y-%m-%d")
        except ValueError:
            continue
        by_day[key] = _get_day_volumes(dt, fetch=False) or {}
    out = {}
    for code in codes:
        code = str(code)
        backup = _load_cache("long_vol_%s.json" % code, None) or {}
        one = {}
        for key, vols in by_day.items():
            v = vols.get(code)
            if v is not None:
                one[key] = round(v / 1000)
            elif backup.get(key) is not None:
                one[key] = int(backup[key])
        out[code] = one
    return out


def get_open_series(code, dates):
    """只讀檔：``{date_iso: 原始開盤價}``。dayvol 檔沒有時退回 FinMind 長期下載存的 long_open。"""
    code = str(code)
    backup = _load_cache("long_open_%s.json" % code, None) or {}
    out = {}
    for d in dates:
        key = str(d)[:10]
        try:
            dt = datetime.strptime(key, "%Y-%m-%d")
        except ValueError:
            continue
        cached = _load_cache("dayvol_%s.json" % dt.strftime("%Y%m%d"), None) or {}
        v = (cached.get("opens") or {}).get(code)
        if v is None:
            v = backup.get(key)
        if v is not None:
            out[key] = float(v)
    return out


def get_volume_series(code, dates):
    """只讀檔：``{date_iso: 成交張數}``，給個股頁走勢圖用。"""
    return get_volume_bulk([code], dates).get(str(code), {})


def _long_close_raw_from_disk(code):
    """只讀已落地的長期收盤，不打 FinMind。"""
    cached = _load_cache("long_close_%s_v2.json" % code, None)
    if isinstance(cached, dict) and len(cached.get("rows") or []) >= 60:
        try:
            return _raw_close_series(pd.Series(
                {pd.Timestamp(row[0]): float(row[1])
                 for row in cached["rows"] if len(row) > 1}))
        except (TypeError, ValueError, IndexError):
            pass
    old = _load_cache("long_close_%s_v1.json" % code, None)
    if isinstance(old, dict) and len(old.get("rows") or []) >= 60:
        try:
            return _raw_close_series(pd.Series(
                {pd.Timestamp(d): float(v) for d, v in old["rows"]}))
        except (TypeError, ValueError):
            pass
    return pd.Series(dtype=float)


def _overlay_cached_day_closes(code, raw):
    """用已快取的官方逐日收盤補上 FinMind 長期檔可能落後的最近交易日。"""
    series = raw.copy() if len(raw) else pd.Series(dtype=float)
    dt = _tpe_now()
    for _ in range(21):
        if dt.weekday() < 5:
            cached = _load_cache("day_%s.json" % dt.strftime("%Y%m%d"), None)
            closes = cached.get("closes") if isinstance(cached, dict) else None
            if closes and code in closes:
                try:
                    series.loc[pd.Timestamp(dt.date())] = float(closes[code])
                except (TypeError, ValueError):
                    pass
        dt -= timedelta(days=1)
    if not len(series):
        return series
    return _raw_close_series(series.sort_index())


def _price_history_backfill(code, sessions, adjusted, day_points=None):
    """上櫃（及日檔不足的上市）用長期收盤補歷史，再用官方逐日收盤對齊最新交易日。

    ``day_*.json`` 主檔是上市；上櫃多半只有「當天 overlay」那一點。
    若直接改用 FinMind 長期檔、不把官方日收盤併回去，最後一天會對不齊，
    首頁上漲家數分母就只剩上市（約 250／300）。
    """
    raw = _long_close_raw_from_disk(code)
    fetched = False
    if len(raw) < 60:
        try:
            long_s, from_cache = _stock_long_close_cached(code, adjusted=False)
        except Exception:
            long_s, from_cache = None, True
        if long_s is not None and len(long_s) >= 60:
            raw = _raw_close_series(long_s)
            fetched = not from_cache
    raw = _overlay_cached_day_closes(code, raw)
    if day_points:
        extra = _raw_close_series(pd.Series(day_points).sort_index())
        if len(extra):
            raw = extra.combine_first(raw) if len(raw) else extra
            raw = _raw_close_series(raw)
    if len(raw) < 65:
        return None, fetched
    if len(raw):
        raw = raw.copy()
        raw.index = _naive_session_index(raw.index)
        raw = raw[~raw.index.duplicated(keep="last")].sort_index()
    s = adjust_close_series(raw, code) if adjusted else raw
    return s.sort_index().tail(sessions), fetched


def _stitch_latest_otc_closes(hist, codes=None):
    """把上櫃最新收盤縫進既有序列，讓 as_of 當天有上櫃，而不是只數上市。"""
    hist = dict(hist or {})
    try:
        snap_date, snap = _tpex_latest_equity_closes()
    except Exception:
        return hist
    if not snap or not snap_date:
        return hist
    ts = pd.Timestamp(snap_date).normalize()
    targets = set(hist) | {str(c) for c in (codes or [])}
    for code in targets:
        price = snap.get(code)
        if price is None:
            continue
        try:
            px = float(price)
        except (TypeError, ValueError):
            continue
        s = hist.get(code)
        if s is None or not len(s):
            filled, _fetched = _price_history_backfill(
                code, 80, True, day_points={ts: px})
            if filled is not None:
                hist[code] = filled
            continue
        s = s.copy()
        s.index = _naive_session_index(s.index)
        s.loc[ts] = px
        hist[code] = s[~s.index.duplicated(keep="last")].sort_index()
    try:
        _persist_otc_into_day_file(snap_date, snap)
    except Exception:
        pass
    return hist


def get_price_history(codes, status_cb=None, sessions=130, adjusted=True):
    """近 sessions 個交易日收盤價 ``{code: pd.Series}``。

    ``day_*.json`` 永遠保存官方原始收盤；預設在讀取時套用公司行動因子，
    回傳 ``close_adj`` 給均線、報酬、RS 與型態分析。只有交易參考流程才應明確
    傳入 ``adjusted=False`` 取得 ``close_raw``。

    市值前 300 是上市＋上櫃合併。上櫃不走「日檔湊滿 65 天才算有資料」這條路，
    否則首頁上漲家數會只剩上市約 250 檔。
    """
    sessions = max(65, min(int(sessions), 260))
    codes = set(codes)
    series = {c: {} for c in codes}
    got, dt, scanned = 0, _tpe_now(), 0
    while got < sessions and scanned < int(sessions * 1.8):
        if dt.weekday() < 5:
            closes = _get_day_closes(dt)
            if closes:
                d = pd.Timestamp(dt.date())
                for c in codes:
                    if c in closes:
                        series[c][d] = closes[c]
                got += 1
                if status_cb:
                    status_cb(f"整理歷史股價中... {got}/{sessions} 個交易日",
                              int(got / sessions * 100))
        dt -= timedelta(days=1)
        scanned += 1
    out = {}
    backfill = []
    for c, d in series.items():
        raw = _raw_close_series(pd.Series(d).sort_index()) if d else pd.Series(dtype=float)
        s = adjust_close_series(raw, c) if adjusted and len(raw) else raw
        if _stock_market(c) == "otc" or len(s) < 65:
            backfill.append(c)
        elif len(s) >= 65:
            out[c] = s
    for i, c in enumerate(backfill):
        filled, fetched = _price_history_backfill(
            c, sessions, adjusted, day_points=series.get(c))
        if filled is not None:
            out[c] = filled
        if fetched and i + 1 < len(backfill):
            time.sleep(0.25)
    return out


# ---------------- EPS（MOPS 主 / FinMind 備援）----------------

MOPS_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/126.0 Safari/537.36"),
    "Referer": "https://mops.twse.com.tw/mops/web/t163sb04",
    "Origin": "https://mops.twse.com.tw",
}


def _fetch_mops_eps(roc_year, season, timeout=60):
    out = {}
    for typek in ("sii", "otc"):
        data = {"encodeURIComponent": "1", "step": "1", "firstin": "1",
                "off": "1", "isQuery": "Y", "TYPEK": typek,
                "year": str(roc_year), "season": f"{season:02d}"}
        got = {}
        for host in ("mopsov.twse.com.tw", "mops.twse.com.tw"):
            try:
                r = requests.post(f"https://{host}/mops/web/ajax_t163sb04",
                                  data=data, headers=MOPS_HEADERS, timeout=timeout)
                r.encoding = "utf-8"
                tables = pd.read_html(io.StringIO(r.text))
            except Exception:
                continue
            for t in tables:
                cols = [str(c) for c in t.columns]
                code_col = next((c for c in cols if "公司代號" in c), None)
                eps_col = next((c for c in cols if "基本每股盈餘" in c), None)
                if not code_col or not eps_col:
                    continue
                for _, row in t.iterrows():
                    code = str(row[code_col]).strip()
                    if not _is_equity_code(code):
                        continue
                    try:
                        got[code] = float(row[eps_col])
                    except (ValueError, TypeError):
                        continue
            if got:
                break
            time.sleep(2)
        out.update(got)
        if typek == "sii":
            time.sleep(1)
    return out


def _finmind_quarter_eps(code):
    now = _tpe_now()
    params = {"dataset": "TaiwanStockFinancialStatements",
              "data_id": code, "start_date": "%d-01-01" % (now.year - 3),
              "end_date": now.strftime("%Y-%m-%d")}
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    r = requests.get("https://api.finmindtrade.com/api/v4/data",
                     params=params, timeout=30)
    out = {}
    for row in r.json().get("data", []):
        if row.get("type") != "EPS":
            continue
        dt = row.get("date", "")
        try:
            y, m = int(dt[:4]), int(dt[5:7])
            out[(y, (m + 2) // 3)] = float(row["value"])
        except (ValueError, TypeError):
            continue
    return out


# ---------------- 長期歷史 / 新高判斷 ----------------

def _finmind_stock_long_close(code):
    """FinMind 抓單一股票近 ~6 年原始日收盤；還原統一由本站因子處理。"""
    params = {"dataset": "TaiwanStockPrice", "data_id": code,
              "start_date": (_tpe_now() - timedelta(days=2200)).strftime("%Y-%m-%d")}
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    r = requests.get("https://api.finmindtrade.com/api/v4/data",
                     params=params, timeout=30)
    r.raise_for_status()
    payload = r.json()
    if payload.get("status") not in (None, 200):
        raise RuntimeError("FinMind: %s" % payload.get("msg", "request failed"))
    d, lots, opens = {}, {}, {}
    for row in payload.get("data", []):
        try:
            d[row["date"]] = float(row["close"])
        except (ValueError, TypeError, KeyError):
            continue
        try:
            lots[row["date"]] = round(float(row["Trading_Volume"]) / 1000)
        except (ValueError, TypeError, KeyError):
            pass
        try:
            if float(row["open"]) > 0:
                opens[row["date"]] = float(row["open"])
        except (ValueError, TypeError, KeyError):
            pass
    # 同一次下載順便留成交張數與開盤價，個股頁在 dayvol_*.json 缺漏時用它補。
    if lots:
        _save_cache("long_vol_%s.json" % code, {k: lots[k] for k in sorted(lots)[-400:]})
    if opens:
        _save_cache("long_open_%s.json" % code, {k: opens[k] for k in sorted(opens)[-400:]})
    return pd.Series(d).sort_index()


LONG_CLOSE_CACHE_HOURS = 12
STRUCTURE_VERSION = 4
STRUCTURE_REBASE_MIN_SESSIONS = 20


def _stock_long_close_cached(code, adjusted=True):
    """讀取單檔近六年 raw／adjusted 雙軌收盤。

    v2 每列保存 ``[date, close_raw, close_adj]``。舊 v1 快取可在本機直接
    遷移，不必為了格式升級重新打 FinMind。
    """
    name = "long_close_%s_v2.json" % code
    cached = _load_cache(name, LONG_CLOSE_CACHE_HOURS)
    _events, meta = _load_corporate_actions()
    revision = "%s:%s:%s" % (meta.get("generated_at"), meta.get("event_count"),
                              meta.get("last_event_date"))
    raw, from_cache = pd.Series(dtype=float), False
    if isinstance(cached, dict) and len(cached.get("rows", [])) >= 60:
        try:
            # 因子種子沒變就直接讀雙軌快取；種子更新時保留其中的 raw 欄，
            # 在本機重算 adjusted，不重新請求 FinMind。
            if cached.get("adjustment_revision") == revision:
                col = 2 if adjusted else 1
                s = pd.Series({pd.Timestamp(row[0]): float(row[col])
                               for row in cached["rows"] if len(row) > col}).sort_index()
                s.attrs.update(price_basis="adjusted_close" if adjusted else "raw_close",
                               adjustment_source=cached.get("adjustment_source"))
                return s, True
            raw = _raw_close_series(pd.Series(
                {pd.Timestamp(row[0]): float(row[1])
                 for row in cached["rows"] if len(row) > 1}))
            from_cache = len(raw) >= 60
        except (TypeError, ValueError, IndexError):
            pass
    old = (_load_cache("long_close_%s_v1.json" % code, LONG_CLOSE_CACHE_HOURS)
           if len(raw) < 60 else None)
    if isinstance(old, dict) and len(old.get("rows", [])) >= 60:
        try:
            raw = _raw_close_series(pd.Series(
                {pd.Timestamp(d): float(v) for d, v in old["rows"]}))
            from_cache = True
        except (TypeError, ValueError):
            raw, from_cache = pd.Series(dtype=float), False
    if len(raw) < 60:
        raw = _raw_close_series(_finmind_stock_long_close(code))
    adj = adjust_close_series(raw, code)
    if len(raw) >= 60:
        rows = [[str(d)[:10], round(float(v), 4), round(float(adj.loc[d]), 4)]
                for d, v in raw.items()]
        _save_cache(name, {"as_of": rows[-1][0], "price_fields": ["date", "close_raw", "close_adj"],
                           "adjustment_source": meta.get("source"),
                           "adjustment_revision": revision, "rows": rows})
    return (adj if adjusted else raw), from_cache


def _structure_shape_labels(prices, allow_short=False):
    """只用收盤價輪廓做啟發式分類；不冒充 OHLCV 型態確認。"""
    if len(prices) < 30:
        return []
    vals = prices.astype(float)
    n = len(vals)
    lo = float(vals.min())
    trough = int(vals.values.argmin())
    labels = []

    # 只數「左右各 10 日的局部低點」，避免把一個扁平 U 底
    # 連續很多天都當成獨立底部。
    low_points = [i for i in range(10, n - 10)
                  if float(vals.iloc[i]) <= lo * 1.10 and
                  float(vals.iloc[i]) <= float(vals.iloc[i - 10:i + 11].min())]
    separated = []
    for i in low_points:
        if not separated or i - separated[-1] >= 25:
            separated.append(i)
    has_two_bottoms = any(
        float(vals.iloc[a:b + 1].max()) >=
        max(float(vals.iloc[a]), float(vals.iloc[b])) * 1.12
        for a, b in zip(separated, separated[1:]))
    if has_two_bottoms:
        labels.append("多重底")

    # 最後 120 日分三段，收盤價波幅逐段收縮才標示 VCP。
    recent = vals.tail(min(120, n))
    thirds = [x for x in np.array_split(recent.values, 3) if len(x)]
    amps = [(float(x.max()) / float(x.min()) - 1) for x in thirds
            if float(x.min()) > 0]
    if len(amps) == 3 and amps[0] > amps[1] > amps[2] and amps[2] <= amps[0] * .72:
        labels.append("VCP 波動收縮")

    central_trough = .18 <= trough / max(1, n - 1) <= .78
    if n >= (60 if allow_short else 120) and central_trough:
        labels.append("U 型底")
    if n >= (60 if allow_short else 90) and central_trough:
        last = vals.tail(min(35, n // 4))
        ceiling = max(float(vals.iloc[0]), float(vals.iloc[-1]))
        handle_dd = float(last.min()) / ceiling - 1 if ceiling else 0
        if -.20 <= handle_dd <= -.04:
            labels.append("杯柄")
    if n >= 240:
        middle = vals.iloc[int(n * .15):max(int(n * .85), int(n * .15) + 1)]
        if len(middle) and float(middle.min()) > 0 and \
                float(middle.max()) / float(middle.min()) - 1 <= .50:
            labels.append("長期橫盤")
    return labels[:3]


def _structure_progress_metrics(s, peak_i, trough_i):
    """用當下以前的價格衡量右側修復，不讀取未來資料。"""
    current = float(s.iloc[-1])
    peak = float(s.iloc[peak_i])
    right = s.iloc[trough_i:].astype(float)
    thirds = [x for x in np.array_split(right.values, 3) if len(x)]
    lows = [float(x.min()) for x in thirds]
    higher_lows = (len(lows) == 3 and lows[1] >= lows[0] * 1.01 and
                   lows[2] >= lows[1] * .995)

    recent = s.tail(min(60, len(s))).astype(float)
    blocks = [x for x in np.array_split(recent.values, 3) if len(x)]
    amplitudes = [(float(x.max()) / float(x.min()) - 1) * 100
                  for x in blocks if float(x.min()) > 0]
    contraction = (len(amplitudes) == 3 and
                   amplitudes[0] > amplitudes[1] > amplitudes[2])

    ma20 = s.rolling(20).mean()
    ma60 = s.rolling(60).mean()
    ma20_rising = bool(len(ma20.dropna()) > 10 and ma20.iloc[-1] > ma20.iloc[-11])
    ma60_rising = bool(len(ma60.dropna()) > 10 and ma60.iloc[-1] > ma60.iloc[-11])
    signals = [higher_lows, contraction, ma20_rising, ma60_rising]
    return {
        "progress_to_prior_high_pct": round(current / peak * 100, 1),
        "right_side_higher_lows": higher_lows,
        "volatility_contracting": contraction,
        "ma20_rising": ma20_rising,
        "ma60_rising": ma60_rising,
        "early_signal_score": sum(bool(x) for x in signals),
        "early_signal_total": len(signals),
        # 長期種子目前只有收盤與成交量研究快取；沒有一致的美股成交量口徑，
        # 因此成交量確認不列入必要門檻，避免兩市場標準不一致。
        "volume_contraction": None,
        "breakout_volume_expansion": None,
    }


def _structure_cycle_history(s, primary):
    """保留第一次長底確認，並尋找確認後可重新武裝的後續整理週期。

    後續週期必須先創下新的波段高點、再回落至少 20%，且高點到重新確認至少
    20 個交易日。重新站回 80%／90%／98% 分別對應發展中、預警與確認；確認
    仍須同時具備 20／40／60 日任一段超過 30% 的動能。同一輪確認後不會逐日
    重複計次，只有再出現「新高→20% 回落」才會重新武裝。
    """
    if not primary.get("available") or primary.get("prior_high") is None:
        return []
    values = s.astype(float).values
    dates = s.index

    def locate(text):
        if not text:
            return None
        stamp = pd.Timestamp(str(text).replace("/", "-"))
        hits = np.flatnonzero(dates == stamp)
        return int(hits[0]) if len(hits) else None

    def gain_at(pos):
        gains = []
        for days in (20, 40, 60):
            if pos > days and float(values[pos - days]) > 0:
                gains.append((float(values[pos]) / float(values[pos - days]) - 1) * 100)
        return max(gains) if gains else float("-inf")

    def date_at(pos):
        return dates[pos].strftime("%Y/%m/%d") if pos is not None else None

    first_confirmation = locate(primary.get("confirmation_date"))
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
        "consolidation_sessions": (first_confirmation - locate(primary.get("prior_high_date"))
                                    if first_confirmation is not None and
                                    locate(primary.get("prior_high_date")) is not None else None),
    }]
    if first_confirmation is None:
        return cycles

    cursor = first_confirmation
    while cursor + 2 < len(values):
        peak_i = cursor + 1
        peak = float(values[peak_i])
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


def analyze_breakout_structure(series, lookback_sessions=None):
    """辨識「前高→回落→長期整理→重回前高」的收盤價結構。

    這是可解釋的候選條件，不是對 U 型底／杯柄的型態學認證。
    """
    try:
        s = pd.Series(series).dropna().astype(float)
        s.index = pd.to_datetime(s.index)
        s = s[~s.index.duplicated(keep="last")].sort_index()
        s = s.tail(int(lookback_sessions or 1260))
    except Exception:
        s = pd.Series(dtype=float)
    min_required = 110 if lookback_sessions and int(lookback_sessions) <= 126 else 252
    if len(s) < min_required:
        return {"available": False, "matched": False,
                "reason": "所選期間的長期資料不足", "chart": []}

    # 官方還原後仍超過 15% 代表公司行動種子未涵蓋或來源序列異常。
    # 台股一般日限 10%，寧可不判也不畫錯結構。
    jumps = s.pct_change().abs()
    if bool((jumps > .15).any()):
        bad = jumps[jumps > .15].index[-1].strftime("%Y/%m/%d")
        return {"available": False, "matched": False,
                "reason": "還原後收盤在 %s 仍有異常跳點，暫不判讀" % bad,
                "price_basis": "adjusted_close", "chart": []}

    n = len(s)
    current = float(s.iloc[-1])
    recent_options = {}
    for days in (20, 40, 60):
        if n > days and float(s.iloc[-days - 1]) > 0:
            recent_options[days] = (current / float(s.iloc[-days - 1]) - 1) * 100
    recent_days, recent_gain = max(recent_options.items(), key=lambda x: x[1])

    candidates = []
    values = s.values
    # 前高需是過去 40 日的局部高點，並留出至少 60 日整理。
    for i in range(40, n - 60):
        peak = float(values[i])
        if peak <= 0 or peak < float(np.max(values[i - 40:i + 1])) * .995:
            continue
        if current < peak * .80:
            continue
        after = values[i + 1:]
        if not len(after):
            continue
        trough_rel = int(np.argmin(after))
        trough_i = i + 1 + trough_rel
        trough = float(values[trough_i])
        drawdown = (trough / peak - 1) * 100
        if drawdown > -20:
            continue
        eligible = max(i + 60, trough_i + 1)
        developing_starts = [j for j in range(eligible, n)
                             if float(values[j]) >= peak * .80 and
                             (j == eligible or float(values[j - 1]) < peak * .80)]
        if not developing_starts:
            continue
        # 只看「目前這一輪」重返 80% 的起點，避免數年前已突破、後來又
        # 深跌的舊生命週期被當成今天仍然符合。
        developing_i = developing_starts[-1]
        near = [j for j in range(developing_i, n)
                if float(values[j]) >= peak * .90]
        near_i = near[0] if near else None
        # 長期醞釀可以超過一年；若最近才進入前高 90%，仍是有效型態。
        if developing_i < n - 252 and (near_i is None or near_i < n - 120):
            continue
        if current >= peak * .90 and (near_i is None or near_i < n - 120):
            continue
        months = (s.index[developing_i] - s.index[i]).days / 30.4375
        if months < 3:
            continue
        breakout = next((j for j in range(eligible, n)
                         if float(values[j]) >= peak * .98), None)
        # 優先使用更接近現價的重要前高，同分再取整理較久者。
        closeness = min(current / peak, peak / current) if current > 0 else 0
        candidates.append((closeness, months, peak, i, trough_i, developing_i, near_i,
                           breakout, drawdown))

    weekly = s.resample("W-FRI").last().dropna()
    if weekly.index[-1] != s.index[-1]:
        weekly.loc[s.index[-1]] = current
        weekly = weekly.sort_index()
    chart = [[d.strftime("%Y-%m-%d"), round(float(v), 2)]
             for d, v in weekly.items()]
    base = {"available": True, "matched": False,
            "price_basis": "adjusted_close",
            "as_of": s.index[-1].strftime("%Y/%m/%d"),
            "recent_gain_pct": round(recent_gain, 1),
            "recent_period_days": recent_days, "chart": chart,
            "lookback_years": round((s.index[-1] - s.index[0]).days / 365.25, 1)}
    if not candidates:
        base["stage"] = "none"
        base["reason"] = "未同時找到「回落 20%、整理 3 個月、目前回到前高 80%」"
        return base

    _closeness, months, peak, peak_i, trough_i, developing_i, near_i, breakout_i, drawdown = \
        max(candidates, key=lambda x: (x[0], x[1]))
    # 訊號採「生命週期」而不是只看今天：首次回到前高 90% 是黃色預警；
    # 之後第一次同時到前高 98% 且 1～3 月最大漲幅 >30% 才轉綠。
    # 一旦曾確認就維持綠色，不會因幾個月後動能降溫又退回黃色。
    def gain_at(pos):
        gains = []
        for days in (20, 40, 60):
            if pos > days and float(values[pos - days]) > 0:
                gains.append((float(values[pos]) / float(values[pos - days]) - 1) * 100)
        return max(gains) if gains else float("-inf")

    confirmation_i = next((j for j in range(near_i or developing_i, n)
                           if float(values[j]) >= peak * .98 and gain_at(j) > 30), None)
    segment_end = confirmation_i if confirmation_i is not None else (near_i or developing_i)
    segment = s.iloc[peak_i:segment_end + 1]
    labels = _structure_shape_labels(
        segment, allow_short=bool(lookback_sessions and int(lookback_sessions) <= 252))
    current_progress = current / peak
    stage = ("matched" if confirmation_i is not None else
             "near" if current_progress >= .90 else "developing")
    progress = _structure_progress_metrics(s, peak_i, trough_i)
    base.update({
        "matched": confirmation_i is not None,
        "stage": stage,
        "prior_high": round(peak, 2),
        "prior_high_date": s.index[peak_i].strftime("%Y/%m/%d"),
        "trough": round(float(s.iloc[trough_i]), 2),
        "trough_date": s.index[trough_i].strftime("%Y/%m/%d"),
        "max_drawdown_pct": round(drawdown, 1),
        "consolidation_months": max(3, int(round(months))),
        "development_date": s.index[developing_i].strftime("%Y/%m/%d"),
        "near_high_date": (s.index[near_i].strftime("%Y/%m/%d")
                           if near_i is not None else None),
        "early_warning_date": (s.index[near_i].strftime("%Y/%m/%d")
                               if near_i is not None else None),
        "confirmation_date": (s.index[confirmation_i].strftime("%Y/%m/%d")
                              if confirmation_i is not None else None),
        "signal_lead_days": ((s.index[confirmation_i] - s.index[near_i]).days
                             if confirmation_i is not None and near_i is not None else None),
        "development_lead_days": ((s.index[confirmation_i] -
                                    s.index[developing_i]).days
                                   if confirmation_i is not None else None),
        "breakout_date": (s.index[breakout_i].strftime("%Y/%m")
                          if breakout_i is not None else None),
        "post_breakout_gain_pct": round((current / peak - 1) * 100, 1),
        "pattern_labels": labels,
        "markers": {"peak": s.index[peak_i].strftime("%Y-%m-%d"),
                    "trough": s.index[trough_i].strftime("%Y-%m-%d"),
                    "development": s.index[developing_i].strftime("%Y-%m-%d"),
                    "warning": (s.index[near_i].strftime("%Y-%m-%d")
                                if near_i is not None else None),
                    "confirmation": (s.index[confirmation_i].strftime("%Y-%m-%d")
                                     if confirmation_i is not None else None),
                    "breakout": (s.index[breakout_i].strftime("%Y-%m-%d")
                                 if breakout_i is not None else None)},
        **progress,
    })
    cycles = _structure_cycle_history(s, base)
    base["structure_cycles"] = cycles
    base["match_count"] = sum(cycle.get("status") == "matched" for cycle in cycles)
    base["repeat_match_count"] = max(0, base["match_count"] - 1)
    base["active_cycle_status"] = cycles[-1]["status"] if cycles else stage
    if stage == "developing":
        base["reason"] = "已回到前高 80%～90% 的結構發展區，尚未進入 90% 接近完成區"
    elif confirmation_i is None:
        base["reason"] = "已進入前高 90% 的提早觀察區，尚未同時達成前高 98% 與 30% 動能確認"
    return base


def replay_breakout_structure(series, lookback_sessions=None,
                              target_prior_high_date=None, start_date=None):
    """逐日只餵入當天以前資料，回傳目前這一段結構的首次可見日期。"""
    s = pd.Series(series).dropna().astype(float).copy()
    s.index = pd.to_datetime(s.index)
    s = s[~s.index.duplicated(keep="last")].sort_index()
    target = str(target_prior_high_date or "").replace("-", "/")
    start_at = pd.Timestamp(start_date) if start_date else None
    min_required = 110 if lookback_sessions and int(lookback_sessions) <= 126 else 252
    milestones, timeline = {}, []
    for end in range(min_required - 1, len(s)):
        result = analyze_breakout_structure(s.iloc[:end + 1], lookback_sessions)
        stage = breakout_structure_status(result)
        if start_at is not None and s.index[end] < start_at:
            continue
        same_structure = not target or result.get("prior_high_date") == target
        timeline.append({"date": s.index[end].strftime("%Y-%m-%d"),
                         "stage": stage, "same_structure": same_structure})
        if not same_structure:
            continue
        day_text = s.index[end].strftime("%Y-%m-%d")
        if stage in ("developing", "near", "matched"):
            milestones.setdefault("developing", day_text)
        if stage in ("near", "matched"):
            milestones.setdefault("near", day_text)
        if stage == "matched":
            milestones.setdefault("matched", day_text)
        if stage == "matched":
            break
    return {"target_prior_high_date": target or None,
            "start_date": (start_at.strftime("%Y-%m-%d") if start_at is not None else None),
            "milestones": milestones, "timeline": timeline,
            "no_future_data": True}


def breakout_structure_status(data):
    """統一為 matched／near／developing／none／unavailable。"""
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


def breakout_structure_filter_pass(data, mode):
    """選股與其他頁面共用的結構下拉篩選規則。"""
    mode = str(mode or "")
    status = breakout_structure_status(data)
    if not mode:
        return True
    if mode == "qualified":
        return status in ("matched", "near")
    if mode == "all_stages":
        return status in ("matched", "near", "developing")
    return status == mode


STRUCTURE_PERIODS = {"6m": 126, "1y": 252, "2y": 504, "5y": 1260}


def breakout_pattern_filter_pass(data, mode):
    """圖形型態是附加分類；all 不影響核心結構階段的入選。"""
    mode = str(mode or "all")
    if mode == "all":
        return True
    labels = set((data or {}).get("pattern_labels") or [])
    if mode == "u":
        return "U 型底" in labels
    if mode == "cup":
        return "杯柄" in labels
    if mode == "u_or_cup":
        return bool(labels.intersection(("U 型底", "杯柄")))
    return True


def breakout_structure_period_result(row, period):
    """兼容舊種子：5 年可回退到原本的頂層結果。"""
    row = row or {}
    value = (row.get("periods") or {}).get(period)
    if isinstance(value, dict):
        return value
    return row if period == "5y" else {}


def breakout_industry_filter_pass(source, industry):
    """獨立回測頁的證交所產業篩選；空值＝全部產業。"""
    industry = str(industry or "").strip()
    if not industry:
        return True
    return (source or {}).get("industry") == industry


def get_breakout_structure_screen(period="5y", status="all_stages",
                                  pattern="all", industry=""):
    """獨立飆股結構回測頁；純讀種子（部署檔或每日預抓重算），不在 HTTP 請求中批次抓價。"""
    period = period if period in STRUCTURE_PERIODS else "5y"
    status = status if status in ("matched", "near", "developing", "qualified",
                                  "all_stages") else "all_stages"
    pattern = pattern if pattern in ("all", "u", "cup", "u_or_cup") else "all"
    industry = str(industry or "").strip()
    seeded, meta = _load_breakout_structure_seed()
    results = []
    counts = {"matched": 0, "near": 0, "developing": 0,
              "none": 0, "unavailable": 0}
    industry_counts = {}
    for code, source in seeded.items():
        value = breakout_structure_period_result(source, period)
        state = breakout_structure_status(value)
        counts[state] = counts.get(state, 0) + 1
        if not breakout_structure_filter_pass(value, status):
            continue
        if not breakout_pattern_filter_pass(value, pattern):
            continue
        industry_name = source.get("industry") or "-"
        industry_counts[industry_name] = industry_counts.get(industry_name, 0) + 1
        if not breakout_industry_filter_pass(source, industry):
            continue
        results.append({
            "rank": source.get("rank"), "code": code,
            "name": source.get("name") or code,
            "industry": industry_name,
            "structure_status": state, "structure": value,
        })
    results.sort(key=lambda r: (
        {"matched": 0, "near": 1, "developing": 2}.get(r["structure_status"], 3),
        r["rank"] if isinstance(r.get("rank"), int) else 9999,
        r["code"],
    ))
    industries = [{"id": name, "n": n} for name, n in sorted(
        industry_counts.items(), key=lambda item: (-item[1], item[0]))]
    payload = {"as_of": meta.get("as_of"), "universe": meta.get("universe") or len(seeded),
            "period": period, "status_filter": status, "pattern_filter": pattern,
            "industry_filter": industry, "status_counts": counts,
            "industries": industries, "results": results,
            "freshness": _breakout_structure_freshness(meta)}
    return _stamp_name_en_tree(payload)


def get_breakout_structure_diagnostic(code, period="5y", status="all_stages",
                                      pattern="all"):
    """Explain why one top-300 stock is or is not visible under current filters."""
    code = str(code or "").strip()
    period = period if period in STRUCTURE_PERIODS else "5y"
    status = status if status in ("matched", "near", "developing", "qualified",
                                  "all_stages") else "all_stages"
    pattern = pattern if pattern in ("all", "u", "cup", "u_or_cup") else "all"
    seeded, meta = _load_breakout_structure_seed()
    freshness = _breakout_structure_freshness(meta)
    source = seeded.get(code)
    base = {
        "code": code,
        "period": period,
        "status_filter": status,
        "pattern_filter": pattern,
        "seed_as_of": str(meta.get("as_of") or "").replace("/", "-")[:10],
        "target_as_of": freshness.get("target_as_of"),
        "freshness": freshness,
    }
    if not source:
        return dict(base, in_universe=False, included=False,
                    explanation=["目前飆股結構種子沒有這檔股票；可能已不在市值前 300 大，或種子建立不完整。"])

    value = breakout_structure_period_result(source, period)
    state = breakout_structure_status(value)
    labels = list(value.get("pattern_labels") or [])
    status_pass = breakout_structure_filter_pass(value, status)
    pattern_pass = breakout_pattern_filter_pass(value, pattern)
    stock_as_of = str(value.get("as_of") or source.get("_input_as_of") or "")
    stock_as_of = stock_as_of.replace("/", "-")[:10]
    explanation = []
    if source.get("_reused_previous"):
        explanation.append("本檔沿用前一次結構結果：%s" %
                           (source.get("_source_note") or "最新長期股價不足"))
    if (freshness.get("target_as_of") and stock_as_of and
            stock_as_of < freshness["target_as_of"]):
        explanation.append("本檔股價只到 %s，落後目前應到的 %s。" %
                           (stock_as_of, freshness["target_as_of"]))
    if not status_pass:
        explanation.append("完成程度為 %s，不符合目前完成程度篩選 %s。" %
                           (state, status))
    if not pattern_pass:
        explanation.append("型態標籤為 %s，未通過目前型態篩選 %s。" %
                           ("、".join(labels) if labels else "未辨識到 U 型底／杯柄", pattern))
    if value.get("reason"):
        explanation.append(str(value.get("reason")))
    included = bool(status_pass and pattern_pass)
    if included and not explanation:
        if pattern == "all":
            explanation.append("符合目前結構階段條件；圖形型態僅為附加分類，應出現在候選清單。")
        else:
            explanation.append("符合目前結構階段與型態篩選，應出現在候選清單。")
    return dict(base, in_universe=True, included=included,
                name=source.get("name") or code, rank=source.get("rank"),
                industry=source.get("industry") or "-",
                structure_status=state, pattern_labels=labels,
                status_filter_pass=status_pass, pattern_filter_pass=pattern_pass,
                stock_as_of=stock_as_of,
                reused_previous=bool(source.get("_reused_previous")),
                source_note=source.get("_source_note") or "",
                reason=value.get("reason") or "",
                explanation=explanation)


def _breakout_structure_seed_paths():
    """每日預抓寫入快取目錄；部署內建種子當後備。"""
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
    """讀取前 300 大結構結果；優先用每日預抓快取，網站請求期間不批次抓價。"""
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
        _BREAKOUT_STRUCTURE_MEMO.update(mtime=mtime, path=path, rows=rows,
                                        meta=meta)
        return rows, meta
    return {}, {}


def _breakout_structure_freshness(meta=None):
    """Compare the structure seed with the latest locally cached market session."""
    if meta is None:
        _rows, meta = _load_breakout_structure_seed()
    meta = meta or {}
    actual = str(meta.get("as_of") or "").replace("/", "-")[:10]
    target = str(_structure_session_as_of() or "").replace("/", "-")[:10]
    missing = [str(code) for code in (meta.get("missing") or [])]
    stale_codes = [str(code) for code in (meta.get("stale_codes") or [])]
    if not actual:
        status = "missing"
    elif target and actual < target:
        status = "stale"
    elif stale_codes:
        status = "partial"
    else:
        status = "fresh"
    return {
        "status": status,
        "as_of": actual,
        "target_as_of": target,
        "missing_count": len(missing),
        "stale_count": len(stale_codes),
        "missing": missing[:30],
        "stale_codes": stale_codes[:30],
        "generated_at": meta.get("generated_at"),
        "source": meta.get("source"),
    }


def _structure_session_as_of():
    """結構回測應對齊的最後交易日：先看加權指數，再看已落地的逐日收盤。"""
    last = str(_cache_last_date("taiex.json") or "")[:10]
    if last:
        return last
    newest = ""
    try:
        for fn in os.listdir(CACHE_DIR):
            if not (fn.startswith("day_") and fn.endswith(".json")
                    and len(fn) == 17):
                continue
            ymd = fn[4:12]
            if not ymd.isdigit():
                continue
            iso = "%s-%s-%s" % (ymd[:4], ymd[4:6], ymd[6:8])
            if iso <= newest:
                continue
            cached = _load_cache(fn, None) or {}
            if cached.get("closes"):
                newest = iso
    except OSError:
        pass
    return newest


def _long_close_raw_from_disk(code):
    """只讀已落地的長期收盤，不打 FinMind。"""
    cached = _load_cache("long_close_%s_v2.json" % code, None)
    if isinstance(cached, dict) and len(cached.get("rows") or []) >= 60:
        try:
            return _raw_close_series(pd.Series(
                {pd.Timestamp(row[0]): float(row[1])
                 for row in cached["rows"] if len(row) > 1}))
        except (TypeError, ValueError, IndexError):
            pass
    old = _load_cache("long_close_%s_v1.json" % code, None)
    if isinstance(old, dict) and len(old.get("rows") or []) >= 60:
        try:
            return _raw_close_series(pd.Series(
                {pd.Timestamp(d): float(v) for d, v in old["rows"]}))
        except (TypeError, ValueError):
            pass
    return pd.Series(dtype=float)


def _overlay_cached_day_closes(code, raw):
    """用已快取的官方逐日收盤補上 FinMind 長期檔可能落後的最近交易日。"""
    series = raw.copy() if len(raw) else pd.Series(dtype=float)
    dt = _tpe_now()
    for _ in range(21):
        if dt.weekday() < 5:
            cached = _load_cache("day_%s.json" % dt.strftime("%Y%m%d"), None)
            closes = cached.get("closes") if isinstance(cached, dict) else None
            if closes and code in closes:
                try:
                    series.loc[pd.Timestamp(dt.date())] = float(closes[code])
                except (TypeError, ValueError):
                    pass
        dt -= timedelta(days=1)
    if not len(series):
        return series
    return _raw_close_series(series.sort_index())


def _structure_payload_row(series, rank, name, industry):
    """四個回測期間都用同一份還原收盤；頂層與 5 年結果對齊。"""
    periods = {}
    for key, sessions in STRUCTURE_PERIODS.items():
        result = analyze_breakout_structure(series, lookback_sessions=sessions)
        result["status"] = breakout_structure_status(result)
        periods[key] = result
    row = dict(periods.get("5y") or next(iter(periods.values()), {}))
    row.update(rank=rank, name=name, industry=industry or "-",
               periods=periods, status=breakout_structure_status(row),
               _input_as_of=str(series.index[-1])[:10] if len(series) else "",
               _reused_previous=False, _source_note="")
    return row


def _unavailable_structure_row(rank, name, industry, reason="長期股價快取不足"):
    empty = {"available": False, "matched": False, "reason": reason,
             "chart": [], "status": "unavailable"}
    periods = {key: dict(empty) for key in STRUCTURE_PERIODS}
    row = dict(empty)
    row.update(rank=rank, name=name, industry=industry or "-", periods=periods)
    return row


def _jsonable_structure(obj):
    if isinstance(obj, dict):
        return {k: _jsonable_structure(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable_structure(v) for v in obj]
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return float(obj)
    return obj


def _write_breakout_structure_cache(payload):
    name = BREAKOUT_STRUCTURE_CACHE
    path = os.path.join(CACHE_DIR, name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(_jsonable_structure(payload), f, ensure_ascii=False)
    os.replace(tmp, path)
    _invalidate_breakout_structure_memo()


def _prefetch_breakout_structure(stocks=None, status_cb=None, force=False):
    """Rebuild the structure seed from local long-close/day caches only.

    A seed-level as_of is not enough: each stock must also reach the target session.
    Stocks whose input is stale are explicitly marked/reused and listed in
    payload["stale_codes"] instead of silently masquerading as current.
    """
    target = _structure_session_as_of()
    prev_rows, prev_meta = _load_breakout_structure_seed()
    prev_missing = list(prev_meta.get("missing") or [])
    prev_stale = list(prev_meta.get("stale_codes") or [])
    if (not force and target and prev_meta.get("as_of") == target and
            int(prev_meta.get("version") or 0) == STRUCTURE_VERSION
            and prev_rows and not prev_stale):
        return {"as_of": target, "rebuilt": False, "universe": len(prev_rows),
                "missing": prev_missing, "stale_codes": []}
    try:
        stocks = list(stocks if stocks is not None else get_top_stocks(300))
    except Exception as exc:
        stocks = []
        stock_error = "%s: %s" % (type(exc).__name__, str(exc)[:100])
    else:
        stock_error = ""
    if not stocks:
        return {"as_of": prev_meta.get("as_of"), "rebuilt": False,
                "universe": len(prev_rows), "missing": prev_missing,
                "stale_codes": prev_stale,
                "reason": "top-stock universe unavailable" +
                          (": " + stock_error if stock_error else "")}

    rows, missing, stale_codes, rebuilt_n = {}, [], [], 0
    total = len(stocks)

    def keep_previous(code, rank, name, industry, reason, input_as_of=""):
        if code in prev_rows:
            kept = dict(prev_rows[code], rank=rank, name=name,
                        industry=industry or "-")
            reused = True
        else:
            kept = _unavailable_structure_row(rank, name, industry, reason)
            reused = False
        kept["_reused_previous"] = reused
        kept["_source_note"] = reason
        kept["_input_as_of"] = (input_as_of or kept.get("_input_as_of") or
                                  str(kept.get("as_of") or "").replace("/", "-")[:10])
        return kept

    for i, row in enumerate(stocks):
        code, name, _cap, industry, _en = _stock_parts(row)
        code = str(code)
        if status_cb:
            status_cb("重算飆股結構... %d/%d" % (i + 1, total),
                      int((i + 1) / total * 100) if total else None)
        raw = _overlay_cached_day_closes(code, _long_close_raw_from_disk(code))
        input_as_of = str(raw.index[-1])[:10] if len(raw) else ""
        if len(raw) < 60:
            missing.append(code)
            if code in prev_rows:
                stale_codes.append(code)
            rows[code] = keep_previous(
                code, i + 1, name, industry, "長期股價快取不足", input_as_of)
            continue
        if target and (not input_as_of or input_as_of < target):
            missing.append(code)
            stale_codes.append(code)
            rows[code] = keep_previous(
                code, i + 1, name, industry,
                "個股股價只到 %s，最新交易日應到 %s" %
                (input_as_of or "無日期", target), input_as_of)
            continue
        try:
            series = adjust_close_series(raw, code)
            rows[code] = _structure_payload_row(series, i + 1, name, industry)
            rebuilt_n += 1
        except Exception as exc:
            missing.append(code)
            stale_codes.append(code)
            rows[code] = keep_previous(
                code, i + 1, name, industry,
                "結構重算失敗：%s" % type(exc).__name__, input_as_of)

    if rebuilt_n < max(1, int(total * 0.2)):
        return {"as_of": prev_meta.get("as_of"), "rebuilt": False,
                "universe": len(prev_rows), "missing": sorted(set(missing)),
                "stale_codes": sorted(set(stale_codes)),
                "reason": "long-close cache too thin to rebuild"}

    counts = {"matched": 0, "near": 0, "developing": 0,
              "none": 0, "unavailable": 0}
    for source in rows.values():
        state = breakout_structure_status(
            breakout_structure_period_result(source, "5y"))
        counts[state] = counts.get(state, 0) + 1
    as_of = target or max(
        (str(v.get("_input_as_of") or v.get("as_of") or "")
         .replace("/", "-")[:10] for v in rows.values()), default="")
    missing = sorted(set(missing))
    stale_codes = sorted(set(stale_codes))
    payload = {
        "version": STRUCTURE_VERSION,
        "generated_at": _tpe_now().strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "as_of": as_of,
        "universe": len(rows),
        "source": ("cached long close + official TWSE day overlay"
                   " + corporate-action factors"),
        "period_sessions": dict(STRUCTURE_PERIODS),
        "missing": missing,
        "stale_codes": stale_codes,
        "counts": counts,
        "rows": rows,
    }
    _write_breakout_structure_cache(payload)
    return {"as_of": as_of, "rebuilt": True, "universe": len(rows),
            "missing": missing, "stale_codes": stale_codes, "counts": counts}

def get_breakout_structures(codes, status_cb=None):
    """只在使用者勾選時取得長期收盤，避免拖慢預設篩選。"""
    out = {}
    seeded, _meta = _load_breakout_structure_seed()
    failures = 0
    for i, code in enumerate(codes):
        code = str(code)
        if status_cb:
            status_cb("回溯飆股前期結構中... %d/%d" % (i + 1, len(codes)), None)
        if code in seeded:
            out[code] = seeded[code]
            continue
        try:
            s, cached = _stock_long_close_cached(code)
            out[code] = analyze_breakout_structure(s)
            failures = 0
            if not cached:
                time.sleep(.5)
        except Exception:
            failures += 1
            out[code] = {"available": False, "matched": False,
                         "reason": "長期股價來源暫時無法使用", "chart": []}
            if failures >= 3:
                for rest in codes[i + 1:]:
                    out[rest] = {"available": False, "matched": False,
                                 "reason": "長期股價來源暫時受限", "chart": []}
                break
    return out


NEW_HIGH_LEVELS = [("歷史新高", None), ("5年新高", 1200), ("3年新高", 720),
                   ("1年新高", 240), ("半年新高", 120)]
NEW_HIGH_ORDER = {name: len(NEW_HIGH_LEVELS) - i for i, (name, _w) in enumerate(NEW_HIGH_LEVELS)}


def _new_high_event(s, days=1):
    """最近 days 個交易日內任一天符合就回最高等級與日期。"""
    best = {"label": "", "date": ""}
    if len(s) < 60:
        return best
    for offset in range(min(days, len(s))):
        end = len(s) - offset
        hist = s.iloc[:end]
        cur = float(hist.iloc[-1])
        threshold = cur * 1.02
        label = ""
        for name, win in NEW_HIGH_LEVELS:
            seg = hist if win is None else hist.tail(win)
            if len(seg) >= min(60, len(hist)) and float(seg.max()) <= threshold:
                label = name
                break
        if label and NEW_HIGH_ORDER[label] > NEW_HIGH_ORDER.get(best["label"], 0):
            best = {"label": label, "date": str(hist.index[-1])[:10]}
    return best


def get_recent_new_high_labels(codes, days, status_cb=None):
    """付費試作用：最近 3／5 個交易日任一天創新高，回傳 label＋符合日期。"""
    if days not in (3, 5):
        raise ValueError("創新高篩選日數只支援 3 或 5 日")
    cache = _load_cache("newhigh_recent_v2.json", 12) or {}
    # 舊格式以及抓取失敗產生的空資料都要重試，不能把 API 錯誤快取成「未創高」。
    missing = [c for c in codes if not (cache.get(c) or {}).get("_ok")]
    consecutive_failures = 0
    for i, code in enumerate(missing):
        if status_cb:
            status_cb("判斷近%d日創新高中... %d/%d" % (days, i + 1, len(missing)), None)
        try:
            s, _cached = _stock_long_close_cached(code)
        except Exception:
            s = pd.Series(dtype=float)
            _cached = False
        if len(s) >= 60:
            consecutive_failures = 0
            cache[code] = {str(n): _new_high_event(s, n) for n in (3, 5)}
            cache[code]["_ok"] = True
        else:
            consecutive_failures += 1
            # 資料源被限流時繼續打 300 次只會延長封鎖；先用最新一日快取保底。
            if consecutive_failures >= 3:
                if status_cb:
                    status_cb("長期股價來源暫時受限，先以最新一日結果顯示", None)
                break
        if not _cached:
            time.sleep(0.5)
    if missing:
        _save_cache("newhigh_recent_v2.json", cache)
    out = {code: dict((cache.get(code) or {}).get(
        str(days), {"label": "", "date": ""})) for code in codes}

    # 近三／五日一定包含最新一日。即使長期資料來源暫時限流，也不能出現
    # 「近一日有 16 檔、近五日反而只有 1 檔」這種不可能的結果。
    current = _load_cache("newhigh_v2.json", 12) or {}
    current_date = _cache_last_date("taiex.json")
    for code in codes:
        label = current.get(code, "")
        if label and NEW_HIGH_ORDER.get(label, 0) > NEW_HIGH_ORDER.get(
                out[code].get("label", ""), 0):
            out[code] = {"label": label, "date": current_date}
    return out


def get_new_high_labels(codes, status_cb=None):
    """回傳 {code: (label, since)} 判斷是否創新高。
    等級：歷史新高 > 5年新高 > 3年新高 > 1年新高 > 半年新高 > (空字串)
    以收盤價判斷，容忍 2% 誤差（接近前高即視為創高）。逐檔快取 12 小時。"""
    cache = _load_cache("newhigh_v2.json", 12) or {}
    missing = [c for c in codes if c not in cache]
    recent_cache = _load_cache("newhigh_recent_v2.json", 12) or {}
    for i, c in enumerate(missing):
        if status_cb:
            status_cb(f"判斷創新高中... {i+1}/{len(missing)}", None)
        try:
            s, _cached = _stock_long_close_cached(c)
        except Exception:
            s = pd.Series(dtype=float)
            _cached = False
        if len(s) >= 60:
            cache[c] = _new_high_event(s, 1)["label"]
            # 同一份長期股價順手準備付費區近 3／5 日，避免每日預抓重複下載。
            recent_cache[c] = {str(n): _new_high_event(s, n) for n in (3, 5)}
            recent_cache[c]["_ok"] = True
        if not _cached:
            time.sleep(0.5)
    if missing:
        _save_cache("newhigh_v2.json", cache)
        _save_cache("newhigh_recent_v2.json", recent_cache)
    return cache


def _yoy(cur, prev):
    if cur is None or prev is None:
        return "-"
    if prev == 0:
        return "-"
    if prev < 0:
        return "轉盈" if cur > 0 else "持續虧損" if cur < 0 else "-"
    return round((cur - prev) / prev * 100, 1)


def _eps_label(y, h):
    return "%d H%d" % (y + 1911, h)


def get_eps_growth(codes, status_cb=None):
    """回傳 {code: 最近半年EPS年增(%)}，另含特殊鍵 '__label__' 存期間標籤。
    期間隨財報公布自動前進（25H2 → 26H1 → …），不需改程式。
    MOPS 為主、FinMind 為備援；每個季報只抓一次並共用。"""
    cache = _load_cache("eps_v3.json", 24 * 7) or {}
    # 舊版標籤是 `25 H2`；畫面需要完整年份 `2025 H2`。
    # 命中舊快取時就地升級，不必為了改顯示重新抓整批 MOPS。
    old_label = str(cache.get("__label__") or "")
    m = re.fullmatch(r"(\d{2}) H([12])", old_label)
    if m:
        cache["__label__"] = "20%s H%s" % (m.group(1), m.group(2))
        _save_cache("eps_v3.json", cache)
    missing = [c for c in codes if c not in cache]
    # ⚠️ 數值齊全但 `__label__` 遺失時不能直接返回：這正是表頭退回
    # 「最近半年 EPS年增」的原因。繼續探測 MOPS 期間，補回標籤。
    if not missing and cache.get("__label__"):
        return cache

    roc = _tpe_now().year - 1911
    q = {}

    def fetch(y, s):
        """抓某年某季的累計 EPS，同一組只抓一次。"""
        key = (y, s)
        if key not in q:
            if status_cb:
                status_cb(f"向 MOPS 抓取 EPS 財報...（民國{y}年 Q{s}）")
            q[key] = _fetch_mops_eps(y, s)
            time.sleep(2)
        return q[key]

    # 由新到舊找出「今年與去年都有資料」的最近半年度
    period = None
    for y, h in [(roc, 1), (roc - 1, 2), (roc - 1, 1), (roc - 2, 2)]:
        season = 2 if h == 1 else 4
        if not (fetch(y, season) and fetch(y - 1, season)):
            continue
        if h == 2 and not (fetch(y, 2) and fetch(y - 1, 2)):
            continue
        period = (y, h)
        break

    if period:
        y, h = period
        for c in missing:
            def half(src_y):
                if h == 1:
                    return q[(src_y, 2)].get(c)
                a, b = q[(src_y, 4)].get(c), q[(src_y, 2)].get(c)
                return (a - b) if (a is not None and b is not None) else None
            cache[c] = _yoy(half(y), half(y - 1))
        cache["__label__"] = _eps_label(y, h)
        _save_cache("eps_v3.json", cache)
        return cache

    # ---- MOPS 全失敗 → FinMind 備援 ----
    y, h = roc - 1, 2          # 預設抓去年下半年，若當年 H1 有資料則改用
    got_any = False
    for i, c in enumerate(missing):
        if status_cb:
            status_cb(f"MOPS 無回應，改用 FinMind 抓 EPS... {i+1}/{len(missing)}")
        try:
            qe = _finmind_quarter_eps(c)
        except Exception:
            continue

        def half(yy, hh):
            q1, q2 = (1, 2) if hh == 1 else (3, 4)
            if (yy, q1) in qe and (yy, q2) in qe:
                return qe[(yy, q1)] + qe[(yy, q2)]
            return None
        if not got_any and half(roc + 1911, 1) is not None \
                and half(roc + 1911 - 1, 1) is not None:
            y, h = roc, 1      # 當年上半年已公布
        cur, prv = half(y + 1911, h), half(y + 1911 - 1, h)
        if cur is not None:
            got_any = True
        cache[c] = _yoy(cur, prv)
        time.sleep(0.8)
    if got_any:
        cache["__label__"] = _eps_label(y, h)
        _save_cache("eps_v3.json", cache)
    return cache


def get_eps_half_history(codes, status_cb=None):
    """最近四個已公布半年度的 EPS 絕對值（約兩年），MOPS 抓上市＋上櫃。"""
    cached = _load_cache("eps_halves_v1.json", 24 * 7)
    if cached and len(cached.get("periods", [])) >= 4:
        return {"periods": cached["periods"],
                "values": {c: (cached.get("values") or {}).get(c, []) for c in codes}}
    roc = _tpe_now().year - 1911
    periods, values = [], {}
    candidates = [(y, h) for y in range(roc, roc - 4, -1) for h in (2, 1)]
    candidates.sort(reverse=True)
    for y, h in candidates:
        if len(periods) >= 4:
            break
        season = 2 if h == 1 else 4
        if status_cb:
            status_cb("整理近兩年 H1／H2 EPS…（民國%d年 H%d）" % (y, h))
        cumulative = _fetch_mops_eps(y, season)
        if not cumulative:
            continue
        first_half = _fetch_mops_eps(y, 2) if h == 2 else {}
        half_values = {}
        for code, amount in cumulative.items():
            if h == 1:
                half_values[code] = round(amount, 2)
            elif code in first_half:
                half_values[code] = round(amount - first_half[code], 2)
        if not half_values:
            continue
        label = _eps_label(y, h)
        periods.append(label)
        values[label] = half_values
        time.sleep(1)
    out = {"periods": periods,
           "values": {code: [values[p].get(code) for p in periods] for code in
                      set().union(*(set(v) for v in values.values()))}}
    # MOPS 可能依來源 IP 啟用安全阻擋；改以 FinMind 逐檔季度 EPS 加總備援。
    if len(periods) < 4 and codes:
        by_code, done, lock = {}, [0], threading.Lock()
        def work(code):
            key = "eps_halves_finmind_%s.json" % code
            cached_one = _load_cache(key, 24 * 7)
            if cached_one is None:
                try:
                    quarters = _finmind_quarter_eps(code)
                    one = []
                    for year in sorted({y for y, _q in quarters}, reverse=True):
                        for half in (2, 1):
                            qs = (1, 2) if half == 1 else (3, 4)
                            if all((year, q) in quarters for q in qs):
                                one.append({"label": "%d H%d" % (year, half),
                                            "value": round(sum(quarters[(year, q)] for q in qs), 2)})
                    cached_one = one[:4]
                    if cached_one:
                        _save_cache(key, cached_one)
                except Exception:
                    cached_one = []
            with lock:
                by_code[code] = cached_one or []
                done[0] += 1
                if status_cb and (done[0] % 10 == 0 or done[0] == len(codes)):
                    status_cb("FinMind 備援整理 H1／H2 EPS… %d/%d" % (done[0], len(codes)))
        with ThreadPoolExecutor(max_workers=6) as ex:
            list(ex.map(work, codes))
        labels = []
        for rows in by_code.values():
            for row in rows:
                if row["label"] not in labels:
                    labels.append(row["label"])
        labels = sorted(labels, reverse=True)[:4]
        return {"periods": labels,
                "values": {code: [next((r["value"] for r in by_code.get(code, [])
                                        if r["label"] == label), None) for label in labels]
                           for code in codes}}
    if len(periods) >= 4:
        _save_cache("eps_halves_v1.json", out)
    return {"periods": periods,
            "values": {c: (out.get("values") or {}).get(c, []) for c in codes}}


# ---------------- 大盤資料（加權指數 / 融資）----------------

def get_taiex_history():
    """加權指數收盤 pd.Series（近3年）。FinMind 主、TWSE FMTQIK 備援。

    ⚠️ 快取新舊看的是「資料到哪一天」，不是 mtime（見「資料新鮮度」那一節）。
    """
    cached = _load_cache("taiex.json", _stale_age("taiex.json", 12))
    if cached is None:
        data = {}
        try:
            params = {"dataset": "TaiwanStockPrice", "data_id": "TAIEX",
                      "start_date": (_tpe_now() - timedelta(days=1150)).strftime("%Y-%m-%d")}
            if FINMIND_TOKEN:
                params["token"] = FINMIND_TOKEN
            r = requests.get("https://api.finmindtrade.com/api/v4/data",
                             params=params, timeout=60)
            for row in r.json().get("data", []):
                data[row["date"]] = float(row["close"])
        except Exception:
            pass
        # 備援：TWSE 每月市場成交資訊（含加權指數收盤）
        if len(data) < 500:
            data = {}
            dt = _tpe_now()
            for _ in range(38):
                try:
                    url = ("https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK"
                           f"?date={dt.strftime('%Y%m')}01&response=json")
                    j = requests.get(url, headers=HEADERS, timeout=30).json()
                    fields = j.get("fields", [])
                    if "日期" in fields and "發行量加權股價指數" in fields:
                        di, ci = fields.index("日期"), fields.index("發行量加權股價指數")
                        for row in j.get("data", []):
                            y, m, d = str(row[di]).split("/")
                            iso = f"{int(y) + 1911}-{int(m):02d}-{int(d):02d}"
                            data[iso] = float(str(row[ci]).replace(",", ""))
                    time.sleep(1.2)
                except Exception:
                    pass
                dt = dt.replace(day=1) - timedelta(days=1)
        cached = data
        if data:
            _save_cache("taiex.json", cached)
        else:
            # ⚠️ 抓失敗 → 退避縮短成幾分鐘，不要跟「休市沒新資料」共用一小時。
            _STALE_FAILED.add("taiex.json")
            cached = _load_cache("taiex.json", None) or {}   # 退回舊資料，別讓首頁整塊消失
    return pd.Series({pd.Timestamp(k): v for k, v in cached.items()}).sort_index()


TAIEX_OHLCV_CACHE = "taiex_ohlcv_v1.json"   # {date: [開盤, 收盤, 成交金額（億元）]}
TAIEX_OHLCV_KEEP = 400


def _twse_month_rows(path, dt):
    url = "https://www.twse.com.tw/rwd/zh/%s?date=%s01&response=json" % (path, dt.strftime("%Y%m"))
    j = requests.get(url, headers=HEADERS, timeout=30).json()
    fields = [str(f) for f in j.get("fields") or []]
    out = []
    for row in j.get("data") or []:
        try:
            y, m, d = str(row[fields.index("日期")]).split("/")
            out.append(("%d-%02d-%02d" % (int(y) + 1911, int(m), int(d)), fields, row))
        except (ValueError, IndexError):
            continue
    return out


def _taiex_ohlcv_from_twse(months):
    """證交所：MI_5MINS_HIST（開盤／收盤指數）＋ FMTQIK（成交金額），逐月抓。"""
    out, dt = {}, _tpe_now()
    num = lambda v: float(str(v).replace(",", ""))
    for _ in range(max(1, months)):
        try:
            for iso, fields, row in _twse_month_rows("TAIEX/MI_5MINS_HIST", dt):
                out.setdefault(iso, [None, None, None])
                out[iso][0] = num(row[fields.index("開盤指數")])
                out[iso][1] = num(row[fields.index("收盤指數")])
            time.sleep(1.2)
            for iso, fields, row in _twse_month_rows("afterTrading/FMTQIK", dt):
                out.setdefault(iso, [None, None, None])
                out[iso][2] = round(num(row[fields.index("成交金額")]) / 1e8, 1)
            time.sleep(1.2)
        except Exception:
            pass
        dt = dt.replace(day=1) - timedelta(days=1)
    return {k: v for k, v in out.items() if v[0] and v[1]}


def _taiex_ohlcv_from_finmind(days):
    params = {"dataset": "TaiwanStockPrice", "data_id": "TAIEX",
              "start_date": (_tpe_now() - timedelta(days=days)).strftime("%Y-%m-%d")}
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    r = requests.get("https://api.finmindtrade.com/api/v4/data", params=params, timeout=60)
    out = {}
    for row in r.json().get("data", []) or []:
        try:
            o, c, money = float(row["open"]), float(row["close"]), float(row["Trading_money"])
        except (KeyError, TypeError, ValueError):
            continue
        # 大盤單日成交金額是千億元等級；數字不合理就當作沒有，改走證交所。
        if o > 0 and c > 0 and money >= 1e10:
            out[row["date"]] = [o, c, round(money / 1e8, 1)]
    return out


def refresh_taiex_ohlcv():
    """補齊加權指數的開盤價與成交金額（首頁大盤 K 棒用）。**只在預抓流程呼叫。**"""
    cached = _load_cache(TAIEX_OHLCV_CACHE, None) or {}
    closes = _load_cache("taiex.json", None) or {}
    target = max(closes) if closes else ""
    if cached and target and max(cached) >= target and len(cached) >= 240:
        return cached
    got = {}
    try:
        got = _taiex_ohlcv_from_finmind(600 if len(cached) < 240 else 45)
    except Exception:
        got = {}
    if (not got) or (target and max(got) < target and _tpe_now().hour >= TW_SETTLE_HOUR):
        try:
            got.update(_taiex_ohlcv_from_twse(14 if len(cached) + len(got) < 240 else 2))
        except Exception:
            pass
    if not got:
        return cached
    merged = dict(cached)
    merged.update(got)
    merged = {k: merged[k] for k in sorted(merged)[-TAIEX_OHLCV_KEEP:]}
    _save_cache(TAIEX_OHLCV_CACHE, merged)
    return merged


def taiex_kline_rows(sessions=260):
    """只讀檔：``[[date, close, 成交金額（億元）, open], …]``；沒有開盤／成交金額的日子為 None。"""
    closes = _load_cache("taiex.json", None) or {}
    extra = _load_cache(TAIEX_OHLCV_CACHE, None) or {}
    rows = []
    for d in sorted(closes)[-sessions:]:
        if closes[d] is None:
            continue
        e = extra.get(d) or [None, None, None]
        rows.append([str(d), round(float(closes[d]), 2), e[2], e[0]])
    return rows


MARGIN_FIVE_YEAR_CACHE = "margin_5y.json"


def _margin_three_year_payload(series):
    """首頁融資折線圖使用的三年滾動資料。"""
    s = pd.Series(series).dropna().sort_index()
    if not len(s):
        return {}
    s.index = pd.to_datetime(s.index)
    s = s[s.index >= s.index[-1] - pd.DateOffset(years=3)]
    if not len(s):
        return {}
    return {
        "series": [[d.strftime("%Y-%m-%d"), round(float(v))] for d, v in s.items()],
        "low": round(float(s.min())),
        "median": round(float(s.median())),
        "high": round(float(s.max())),
        "window_start": s.index[0].strftime("%Y-%m-%d"),
        "as_of": s.index[-1].strftime("%Y-%m-%d"),
    }


def _margin_five_year_payload(series):
    """把融資歷史裁成以最新資料日為終點的五年滾動視窗。"""
    s = pd.Series(series).dropna().sort_index()
    if not len(s):
        return {}
    s.index = pd.to_datetime(s.index)
    latest = s.index[-1]
    cutoff = latest - pd.DateOffset(years=5)
    s = s[s.index >= cutoff]
    if not len(s):
        return {}
    lo_i, hi_i = s.idxmin(), s.idxmax()
    return {
        "as_of": latest.strftime("%Y-%m-%d"),
        "window_start": s.index[0].strftime("%Y-%m-%d"),
        "count": int(len(s)),
        "values": {d.strftime("%Y-%m-%d"): float(v) for d, v in s.items()},
        "stats": {
            "low": round(float(s.loc[lo_i])),
            "low_date": lo_i.strftime("%Y-%m-%d"),
            "median": round(float(s.median())),
            "high": round(float(s.loc[hi_i])),
            "high_date": hi_i.strftime("%Y-%m-%d"),
        },
    }


def _update_margin_five_year_cache(series):
    """更新五年滾動快取；每天加入新值時，同時淘汰五年前舊值。"""
    payload = _margin_five_year_payload(series)
    if not payload:
        return {}
    old = _load_cache(MARGIN_FIVE_YEAR_CACHE, None) or {}
    if (old.get("as_of"), old.get("window_start"), old.get("count")) != (
            payload.get("as_of"), payload.get("window_start"), payload.get("count")):
        _save_cache(MARGIN_FIVE_YEAR_CACHE, payload)
    return payload


def get_margin_history(force=False):
    """全市場融資餘額(張) pd.Series。FinMind 主、TWSE MI_MARGN 補當日。

    ⚠️ 用 `MARGIN_SETTLE_HOUR`（22:00）判斷新舊，不是收盤的 15:00 ——
       證交所約 21:30 才公布融資。用 15:00 的話，整個下午都會被判成「落後」，
       然後每小時白白重抓一次同一份舊資料。
    """
    existing = _load_cache("margin.json", None) or {}
    cached = (None if force else
              _load_cache("margin.json",
                          _stale_age("margin.json", 12, MARGIN_SETTLE_HOUR)))
    if cached is None:
        # 有歷史快取時只往後補抓；保留少量重疊日，讓資料源修訂也能覆蓋。
        data = dict(existing)
        # 舊版可能在 TWSE 備援時只把「當日一筆」寫回，導致歷史被洗掉。
        # 至少約兩年交易日才可視為可增量的完整底稿；不足就從 2018 自動修復。
        if len(existing) >= 450:
            try:
                last = pd.Timestamp(max(existing)) - pd.Timedelta(days=7)
                start_date = last.strftime("%Y-%m-%d")
            except Exception:
                start_date = "2018-01-01"
        else:
            start_date = "2018-01-01"
        try:
            params = {"dataset": "TaiwanStockTotalMarginPurchaseShortSale",
                      "start_date": start_date}
            if FINMIND_TOKEN:
                params["token"] = FINMIND_TOKEN
            r = requests.get("https://api.finmindtrade.com/api/v4/data",
                             params=params, timeout=60)
            for row in r.json().get("data", []):
                nm = str(row.get("name", ""))
                if "Money" in nm or "金額" in nm:
                    continue  # 只要張數
                if "Short" in nm or "融券" in nm:
                    continue
                bal = row.get("TodayBalance") or row.get("today_balance")
                if bal is not None:
                    data[row["date"]] = float(bal)
        except Exception:
            pass
        # TWSE 補當日：不論 FinMind 是否已有歷史，都嘗試合併最新公布值。
        try:
            url = ("https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN"
                   f"?date={_tpe_now().strftime('%Y%m%d')}"
                   "&selectType=MS&response=json")
            j = requests.get(url, headers=HEADERS, timeout=30).json()
            for tbl in j.get("tables", []):
                fields = tbl.get("fields", [])
                if "項目" in fields and "今日餘額" in fields:
                    ii, bi = fields.index("項目"), fields.index("今日餘額")
                    for row in tbl.get("data", []):
                        if "融資" in str(row[ii]) and "單位" in str(row[ii]):
                            data[_tpe_now().strftime("%Y-%m-%d")] = \
                                float(str(row[bi]).replace(",", ""))
        except Exception:
            pass
        cached = data
        if data:
            _save_cache("margin.json", cached)
        else:
            _STALE_FAILED.add("margin.json")
            cached = existing
    series = pd.Series({pd.Timestamp(k): v for k, v in cached.items()}).sort_index()
    if len(series):
        _update_margin_five_year_cache(series)
    return series


def get_margin_maintenance():
    """全市場融資維持率（%），自己算，不依賴第三方網站。

    定義：維持率 = 所有融資買進股票的市值 ÷ 融資金額
      · 分子：逐檔「融資今日餘額(張) × 1000 × 收盤價」加總
      · 分母：融資金額(仟元) × 1000
    兩者都來自證交所每日的「信用交易統計」(MI_MARGN)，收盤價用 STOCK_DAY_ALL。
    僅涵蓋上市（不含上櫃），與財經網站的口徑一致。

    回傳 {"ratio": 165.4, "date": "2026/07/29"}；抓不到就回 None（前端會退回只顯示外部連結）。
    """
    cached = _load_cache("margin_maint.json", 12)
    if cached is not None:
        return cached or None

    def _num(x):
        try:
            return float(str(x).replace(",", "").strip())
        except (ValueError, AttributeError):
            return None

    result = None
    try:
        day = _tpe_now()
        # 收盤後才有當日資料；太早或遇假日就往前找，最多回推 7 天
        for back in range(0, 8):
            d = (day - timedelta(days=back)).strftime("%Y%m%d")
            url = ("https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN"
                   f"?date={d}&selectType=ALL&response=json")
            j = _get_json(url, timeout=30, tries=2)
            tables = j.get("tables") or []
            if not tables:
                continue

            # (1) 融資金額（仟元）：在「信用交易統計」那張表，項目含「融資金額」
            amount = None
            for tbl in tables:
                fields = [str(x) for x in tbl.get("fields", [])]
                if "項目" not in fields or "今日餘額" not in fields:
                    continue
                ii, bi = fields.index("項目"), fields.index("今日餘額")
                for row in tbl.get("data", []):
                    if "融資金額" in str(row[ii]):
                        amount = _num(row[bi])
                        break
                if amount:
                    break

            # (2) 逐檔融資今日餘額（張）：欄位第一組「融資」的「今日餘額」
            per_stock = {}
            for tbl in tables:
                fields = [str(x) for x in tbl.get("fields", [])]
                if "股票代號" not in fields:
                    continue
                ci = fields.index("股票代號")
                # 融資區塊在前、融券在後；取第一個「今日餘額」
                try:
                    bi = fields.index("今日餘額")
                except ValueError:
                    continue
                for row in tbl.get("data", []):
                    code = str(row[ci]).strip()
                    v = _num(row[bi])
                    if len(code) == 4 and code.isdigit() and v:
                        per_stock[code] = v
                if per_stock:
                    break

            if not amount or not per_stock:
                continue

            # (3) 收盤價
            closes = {}
            for row in _get_json(
                    "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"):
                code = str(row.get("Code", "")).strip()
                c = _num(row.get("ClosingPrice"))
                if len(code) == 4 and c:
                    closes[code] = c

            value = sum(sh * 1000 * closes[c] for c, sh in per_stock.items() if c in closes)
            debt = amount * 1000
            if value > 0 and debt > 0:
                result = {"ratio": round(value / debt * 100, 1),
                          "date": f"{d[:4]}/{d[4:6]}/{d[6:]}",
                          "covered": len([c for c in per_stock if c in closes]),
                          "total": len(per_stock)}
            break
    except Exception:
        result = None

    _save_cache("margin_maint.json", result or {})
    return result


# ---------------- 篩選邏輯 ----------------

def compute_mas(close):
    return {p: close.rolling(p).mean() for p in (5, 10, 20, 60)}


def check_stock(close, params):
    mas = compute_mas(close)
    days = 1 if params["days"] == "1" else 3
    ma_p = int(params["ma"])
    direction = params["direction"]
    align = params["align"]

    def cond_at(i):
        c = close.iloc[i]
        m = {p: mas[p].iloc[i] for p in (5, 10, 20, 60)}
        if any(math.isnan(v) for v in m.values()):
            return False
        if direction == "above":
            if not c > m[ma_p]:
                return False
        else:
            if not c < m[ma_p]:
                return False
        if align == "bull":
            if not (m[5] > m[10] > m[20] > m[60]):
                return False
        elif align == "bear":
            if not (m[5] < m[10] < m[20] < m[60]):
                return False
        elif align == "lbull":  # 寬鬆多頭
            if not (m[5] > m[10] > m[20]):
                return False
        elif align == "lbear":  # 寬鬆空頭
            if not (m[5] < m[10] < m[20]):
                return False
        elif align == "tangle":
            vals = list(m.values())
            if (max(vals) - min(vals)) / min(vals) > 0.05:
                return False
        return True

    flags = {i: cond_at(-i) for i in range(1, days + 1)}
    if days == 1:
        hit = flags[1]
    elif params.get("mode") == "all":
        hit = all(flags.values())
    else:
        hit = any(flags.values())

    hit_dates = [close.index[-i].strftime("%m/%d")
                 for i in range(days, 0, -1) if flags[i]]
    detail = {
        "close": round(float(close.iloc[-1]), 2),
        "ma60": round(float(mas[60].iloc[-1]), 2),
        "align": _align_label(mas),
    }
    return hit, hit_dates, detail


def _align_label_from_values(m):
    """由 {5,10,20,60: 均線值} 判定實際均線排列。"""
    try:
        m = {p: float(m[p]) for p in (5, 10, 20, 60)}
    except Exception:
        return "—"
    if any(math.isnan(v) for v in m.values()):
        return "—"
    vals = list(m.values())
    lo = min(vals)
    if lo > 0 and (max(vals) - lo) / lo <= 0.05:
        return "糾結"
    if m[5] > m[10] > m[20] > m[60]:
        return "嚴格多頭"
    if m[5] < m[10] < m[20] < m[60]:
        return "嚴格空頭"
    if m[5] > m[10] > m[20]:
        return "寬鬆多頭"
    if m[5] < m[10] < m[20]:
        return "寬鬆空頭"
    return "無序"


def _align_label(mas):
    """回傳最新一日的實際均線排列（傳入 pandas Series 的 dict）。"""
    try:
        return _align_label_from_values({p: mas[p].iloc[-1] for p in (5, 10, 20, 60)})
    except Exception:
        return "—"


# ---------------- 盤中即時報價（TWSE MIS）----------------
#
# 2026-08-04 盤中實測，本機（台灣家用 IP）與 Render（美國機房 IP）**都打得通**：
# `rtcode 0000`、0.03～0.2 秒、**可批次**（一次帶多檔，比美股版一檔一請求好得多）。
#
# ⚠️⚠️ **「落後 N 秒」不是資料延遲，是「最後一筆成交的時間」。**
#   實測 2330 落後 8 秒、2317 落後 28 秒、2454 落後 32 秒 —— 不是三種延遲，
#   是三種成交頻率。**冷門股可能好幾分鐘沒成交，落後看起來會很誇張，那不是壞掉。**
#   📌 所以欄位**絕對不能標「即時」**，一定要把時間戳一起顯示。
#   這跟同一天剛修好的「現價其實是昨收」是同一個錯誤的不同版本。
#
# ⚠️⚠️ **盤中價絕對不可以寫進 `day_*.json`，也不可以參與篩選計算。**
#   均線、乖離、創新高都必須建立在**完整收盤價**之上，定義才穩定、結果才可重現。
#   混入盤中價會讓同一組條件在不同時間篩出不同結果，創新高也會被盤中衝高誤判。
#   盤中價**只是附加在結果上的一欄顯示**，是兩條分開的資料路。
#
# ⚠️ MIS 是**未公開端點、沒有服務承諾**，隨時可能改或擋。
#   所以任何失敗都必須安靜降級回「只有收盤價」，不能讓篩選整個壞掉。
#
# ⚠️ 探測時發現：先開首頁拿 cookie 那一步是多餘的（實測首頁 404、cookie 0 個，
#   API 照樣回）。所以這裡不做那一步。
#
# 成本：只對**篩選結果**抓，不是全部 300 大。可批次 → 50 檔約 1 次請求。

MIS_URL = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp"

# ⚠️⚠️ **MIS 回傳的檔數少於你要的時候，它不會報錯。**
#   一次帶太多檔會被安靜截斷 —— 程式若照單全收，症狀是
#   **「盤中價一檔一檔出現，重篩幾次才會全部到齊」**：
#   第一次只回一部分，已抓到的進快取，下次只重送缺的、數量變少就成功了。
#   看起來像「慢慢載入」，實際上是每次都少抓一批。（2026-08-04 使用者回報）
#
#   兩個對策一起上：
#     1. 批次改小（實測 10 檔穩定，取 20 留一點餘裕）
#     2. **補抓**：同一次篩選內，對「沒回來的」再要幾輪（見 load_quotes）
MIS_BATCH = 20
MIS_BATCH_PAUSE = 0.25     # 批次之間喘一下，連續猛打容易被限流
MIS_ROUNDS = 3             # 同一次篩選內最多補抓幾輪

QUOTE_TTL_SEC = 300        # 5 分鐘。報價變動快，但也不必每次篩選都重抓
# ⚠️ 「有回應但當天還沒成交」(`z` 是 "-") 要用**短很多**的 TTL。
#    它跟「沒回來」症狀一樣（那一格都是空的），成因卻相反：
#      · 沒回來      → 被截斷或失敗，**補抓有用**
#      · 還沒成交    → API 本來就沒有價格，**補抓沒用**，只能等它成交
#    混在一起的話，不是白白重試整輪，就是把剛成交的股票鎖住五分鐘。
QUOTE_EMPTY_TTL_SEC = 45

# ⚠️ 報價快取**只放記憶體，不寫檔**。
#    它 5 分鐘就過期，寫進持久化磁碟只是浪費 IO；重啟後重抓一次正是我們要的。
_QUOTE_CACHE = {}          # {code: (抓取時間, quote dict)}
_QUOTE_LOCK = threading.Lock()

# ⚠️ 上一次 load_quotes() 的完整經過，只給 /api/diag 看。
#    「盤中價沒有全滿」有好幾個成因，症狀在畫面上一模一樣：
#      · MIS 單次截斷        → 每輪都拿到一些，缺的愈來愈少
#      · 被限流              → 某一輪整批回 0（前面幾輪正常）
#      · 某些股票 MIS 沒有   → **每輪都缺同樣那幾檔**，數量不會變
#      · 當天還沒成交        → 有回應、只是沒價格（不算缺）
#    📌 只印「抓到幾檔」是分不出來的，**要印每一輪的經過與最後缺哪幾檔**。
_QUOTE_LAST = {}

# ⚠️ 「有回應卻沒有 z」的前幾筆原始欄位，只給 /api/diag 看。
#    2026-08-04：一度以為批次被截斷，實測是**全部有回應、只是沒有 z**，
#    連台積電都沒有。沒有原始欄位就只能猜該讀哪一個欄位 —— 這次不猜。
_QUOTE_RAW = []


def _quotes_enabled():
    return os.environ.get("ENABLE_QUOTES", "1") == "1"


def _num(v):
    """MIS 的數字欄位轉 float；"-"、空字串、None 一律回 None。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def _best(s):
    """委買／委賣字串 → 第一個有效正數價位。

    MIS 在漲跌停時可能回 `0.0000_172.5000_172.0000_...`：第一格是 0，
    第二格才是有效的限價委託。只讀第一格會把漲停股誤判成沒有買價。
    """
    if not s:
        return None
    for raw in str(s).split("_"):
        v = _num(raw)
        if v:
            return v
    return None


def _pick_price(it):
    """從 MIS 的一筆回應挑出「現在的價位」。回傳 (價格, 種類) 或 (None, None)。

    ⚠️⚠️ **`z` 幾乎永遠是 "-"，這是實測結論，不是推測。**
       2026-08-04 盤中（11:44）對市值前 12 大實測：
         · `z` 與 `pz` 都是 "-"，連台積電也是；`v` 卻有 22,631 張、`o/h/l` 都有值
         · `tv`（**當盤**成交量）只有鴻海是 4，其餘都是 "-"
         → **`z` 是「這一盤撮合的成交價」，不是「最後成交價」。**
       試過 `delay=0/1/60`、不給 delay，以及連打 6 次取聯集（間隔 1.2 秒），
       **12 檔全部 0 檔有 z**。所以「多問幾次」也救不了。

    ⚠️ 因此盤中價改用**最佳買賣價的中價**。它是真正的即時市場價位，
       但**不是成交價** —— 欄位與說明一定要照實講（`kind` 就是為此存在）。

    ⚠️⚠️ **任何情況都不可以退回 `y`（昨收）。**
       那正是 2026-08-04 上午修掉的「現價其實是昨收」，換個地方犯而已。

    ⚠️ 漲停時委賣會空、跌停時委買會空 —— 這時用還在的那一邊，並標明種類，
       不要因為少一邊就整格放棄（漲跌停正是最想看到價位的時候）。
    """
    z = _num(it.get("z"))
    if z:
        return z, "deal"                     # 真的撮合到了，最理想
    bid, ask = _best(it.get("b")), _best(it.get("a"))
    if bid and ask:
        return round((bid + ask) / 2, 2), "mid"
    if bid:
        return bid, "bid"                    # 只剩買方 → 多半是漲停
    if ask:
        return ask, "ask"                    # 只剩賣方 → 多半是跌停
    return None, None


def _mis_fetch(codes):
    """向 MIS 批次要報價。回傳 (報價 dict, **有回應的代號集合**)。

    ⚠️ **第二個回傳值是重點。** 「有回應但沒有成交價」與「整檔沒回來」
       在畫面上都是一格空的，但**前者補抓沒用、後者補抓有用**。
       只回報價的話，呼叫端分不出這兩者（見 load_quotes）。

    ⚠️ 上市用 `tse_`、上櫃用 `otc_`。代號來自市值前 300 大的 market 欄；
       若誤用 `tse_` 去問上櫃股，MIS 會安靜地不回報價。

    任何失敗都回 ({}, set())，不拋例外。
    """
    out, seen = {}, set()
    if not codes:
        return out, seen
    ex_ch = "|".join(_mis_ex_ch(c) for c in codes)
    try:
        r = requests.get(MIS_URL, params={"ex_ch": ex_ch, "json": "1", "delay": "0"},
                         headers={**HEADERS,
                                  "Referer": "https://mis.twse.com.tw/stock/index.jsp"},
                         timeout=15)
        arr = (r.json() or {}).get("msgArray") or []
    except Exception:
        return out, seen
    for it in arr:
        code = str(it.get("c") or "").strip()
        if not code:
            continue
        seen.add(code)                 # 有回應就算數，即使沒有成交價
        # ⚠️ 只留最近幾筆「有回應卻沒有 z」的原始欄位，給 /api/diag 用。
        #    2026-08-04：一度以為是批次被截斷，實際上是**全部有回應、只是沒有 z**。
        #    沒有原始欄位就只能猜是哪個欄位該讀。
        if it.get("z") in (None, "", "-") and len(_QUOTE_RAW) < 5:
            _QUOTE_RAW.append({k: it.get(k) for k in
                               ("c", "n", "z", "pz", "o", "h", "l", "y",
                                "v", "tv", "t", "b", "a")})
        price, kind = _pick_price(it)
        if price is None:
            continue
        q = {"price": price, "kind": kind, "ts": str(it.get("t") or "")}
        try:
            q["vol"] = int(it.get("v") or 0)      # 累積成交量（張）
        except (TypeError, ValueError):
            pass
        out[code] = q
    return out, seen


def load_quotes(codes):
    """取得多檔報價。回傳 {code: quote}。

    ⚠️ **要在這裡就抓齊**，不要讓使用者靠「重篩好幾次」慢慢把價格湊出來。
       MIS 一次帶太多檔會被安靜截斷，所以對「整檔沒回來」的再要幾輪。

    ⚠️ 補抓**只針對整檔沒回來的**。「有回應但還沒成交」補抓沒用（API 本來就
       沒有那個價格），重試只是白等 —— 那種記成 None、給短 TTL，
       過幾十秒後自然會再問一次。
    """
    now, need, out = time.time(), [], {}
    with _QUOTE_LOCK:
        for c in codes:
            hit = _QUOTE_CACHE.get(c)
            if not hit:
                need.append(c)
                continue
            # hit[1] 是 None 代表「問過了，當天還沒成交」→ 用短 TTL
            ttl = QUOTE_TTL_SEC if hit[1] else QUOTE_EMPTY_TTL_SEC
            if now - hit[0] >= ttl:
                need.append(c)
            elif hit[1]:
                out[c] = hit[1]

    t0 = time.time()
    rounds_log = []
    pending, batch = list(need), MIS_BATCH
    for rnd in range(MIS_ROUNDS):
        if not pending:
            break
        missing = []
        no_trade = 0
        for i in range(0, len(pending), batch):
            chunk = pending[i:i + batch]
            got, seen = _mis_fetch(chunk)
            no_trade += len(seen) - len(set(got) & seen)
            with _QUOTE_LOCK:
                for c in chunk:
                    if c in got:
                        _QUOTE_CACHE[c] = (time.time(), got[c])
                    elif c in seen:
                        _QUOTE_CACHE[c] = (time.time(), None)   # 有回應，還沒成交
            out.update(got)
            missing += [c for c in chunk if c not in seen]      # 只有這些值得補抓
            if i + batch < len(pending):
                time.sleep(MIS_BATCH_PAUSE)
        rounds_log.append({"round": rnd + 1, "batch": batch,
                           "asked": len(pending), "no_trade": no_trade,
                           "missing": len(missing)})
        pending = missing
        # ⚠️ **每輪把批次減半。** 固定大小遇到「一次只回 N 檔」的截斷時收斂很慢：
        #    每輪都固定漏掉一樣的比例，補抓三輪還是湊不齊。
        #    減半可以保證逼近真正的上限（實測 10 檔是穩的）。
        batch = max(1, batch // 2)
        if pending and rnd + 1 < MIS_ROUNDS:
            time.sleep(0.5 * (rnd + 1))      # 若是被限流，愈後面等愈久

    _QUOTE_LAST.clear()
    _QUOTE_LAST.update(
        at=_tpe_now().strftime("%H:%M:%S"),
        want=len(codes), from_cache=len(codes) - len(need),
        asked=len(need), got=len(out),
        still_missing=sorted(pending)[:20],   # 只留前 20 個，夠看出是不是固定那幾檔
        still_missing_n=len(pending),
        rounds=rounds_log, secs=round(time.time() - t0, 2))
    return out


def attach_quotes(rows):
    """把盤中價附加到篩選結果上。就地修改並回傳 (rows, 中繼資料)。

    ⚠️ 漲跌幅用**我們自己表格上那個收盤價**當基準算，不是用 MIS 的 `y`（昨收）。
       兩者未必是同一天：我們的資料可能還沒更新到最新交易日，
       那時用 MIS 的基準算出來的百分比，跟旁邊那一欄收盤價對不起來，
       使用者自己減一下會發現數字兜不攏。
    """
    if not rows or not _quotes_enabled():
        return rows, {}
    # ⚠️ 只在**盤中**抓。純時間判斷，不花任何網路請求。
    #    收盤後抓到的是最後成交價，跟收盤價幾乎一樣，卻要付出等待成本。
    #    `_market_status()` 已經包含官方休市日曆，連假不會白抓。
    if _market_status()["stat"] != "OPEN":
        return rows, {"open": False}
    try:
        quotes = load_quotes([r["code"] for r in rows])
    except Exception:
        return rows, {}            # ⚠️ 報價掛掉不能拖垮整個篩選結果
    meta = {}
    for r in rows:
        q = quotes.get(r["code"])
        if not q:
            continue
        r["last"] = q["price"]
        r["last_kind"] = q.get("kind")     # deal / mid / bid / ask —— 前端要照實標示
        r["last_ts"] = q.get("ts")
        base = r.get("close")
        if base:
            try:
                r["last_pct"] = round((q["price"] - float(base)) / float(base) * 100, 2)
            except (TypeError, ValueError, ZeroDivisionError):
                pass
        if not meta:
            meta = {"open": True, "ts": q.get("ts")}
    return rows, (meta or {"open": True})


# ---------------- 背景任務 ----------------

def _history_last_date(history):
    """回傳這批收盤價實際到哪一天（"YYYY/MM/DD"），拿不到就回空字串。

    ⚠️ 存在的理由：表格那一欄以前標「現價」，值其實是**最後一個交易日的收盤價**。
       台股沒有任何盤中資料來源（見 PROJECT_CONTEXT 4.3-4），
       所以欄位改標「收盤價」，而且**一定要把日期一起講出來**——
       只寫「收盤價」，使用者還是會預設那是今天的。

    ⚠️ 取所有個股的最大日期，不是取第一檔。個別股票可能停牌或缺資料。
    """
    try:
        last = max(s.index[-1] for s in history.values() if len(s))
        return last.strftime("%Y/%m/%d")
    except Exception:
        return ""


JOBS = {}


def run_screen(job_id, params):
    """選單一：強勢股篩選"""
    job = JOBS[job_id]
    try:
        n = 150 if params["universe"] == "150" else 300
        job["status"] = f"取得市值前{n}大股票清單..."
        stocks = get_top_stocks(n)
        info = {}
        for i, row in enumerate(stocks):
            c, nm, cap = row[0], row[1], row[2]
            ind = row[3] if len(row) > 3 else "-"
            info[c] = (i + 1, nm, cap, ind)

        job["status"] = "下載歷史股價（首次約 3 分鐘，之後有快取只需數秒）..."

        def cb(msg, pct=None):
            job["status"] = msg
            job["progress"] = pct
        history = get_price_history(list(info), status_cb=cb)

        # 結果卡順手顯示近期強弱；沿用已下載的同一份價格，不增加任何外部請求。
        momentum = {}
        for code, close in history.items():
            clean = close.dropna()
            if len(clean) >= 61:
                momentum[code] = {
                    "ret20": (float(clean.iloc[-1]) / float(clean.iloc[-21]) - 1) * 100,
                    "ret60": (float(clean.iloc[-1]) / float(clean.iloc[-61]) - 1) * 100,
                }
        rs_values = pd.Series({c: v["ret60"] for c, v in momentum.items()})
        rs_ranks = rs_values.rank(method="average", ascending=True)
        rs_total = len(rs_values)
        for code, v in momentum.items():
            v["rs60"] = int(round(99 if rs_total == 1 else
                              1 + (float(rs_ranks.loc[code]) - 1) / (rs_total - 1) * 98))

        job["progress"] = None
        job["status"] = "計算均線與篩選中..."
        results = []
        for code, close in history.items():
            try:
                hit, dates, d = check_stock(close, params)
            except Exception:
                continue
            if hit:
                rank, name, cap, ind = info[code]
                d.update(rank=rank, code=code, name=name, industry=ind,
                         cap=round(cap, 0), dates="、".join(dates))
                strength = momentum.get(code) or {}
                d.update(ret20=round(strength.get("ret20"), 2) if strength else None,
                         ret60=round(strength.get("ret60"), 2) if strength else None,
                         rs60=strength.get("rs60"))
                results.append(d)
        results.sort(key=lambda x: x["rank"])

        try:
            eps = get_eps_growth([r["code"] for r in results], status_cb=cb)
        except Exception:
            eps = {}
        for r in results:
            r["eps_half"] = eps.get(r["code"], "-")
        job["eps_label"] = eps.get("__label__", "")

        if params.get("eps_halves"):
            try:
                half = get_eps_half_history([r["code"] for r in results], status_cb=cb)
            except Exception:
                half = {"periods": [], "values": {}}
            job["eps_half_periods"] = half.get("periods", [])
            for r in results:
                r["eps_halves"] = half.get("values", {}).get(r["code"], [])

        # 選股頁把前期結構當成獨立篩選條件。線上優先讀離線前 300 大種子，
        # 種子沒有的代號才走逐檔長期快取。
        if params.get("structure_history"):
            structures = get_breakout_structures([r["code"] for r in results],
                                                  status_cb=cb)
            for r in results:
                r["structure"] = structures.get(r["code"], {})
            structure_filter = str(params.get("structure_filter") or "")
            if structure_filter in ("matched", "near", "developing", "qualified",
                                     "all_stages"):
                results = [r for r in results if breakout_structure_filter_pass(
                    r.get("structure"), structure_filter)]

        # 創新高判斷
        try:
            labels = get_new_high_labels([r["code"] for r in results], status_cb=cb)
        except Exception:
            labels = {}
        for r in results:
            r["highlabel"] = labels.get(r["code"], "")

        # 月營收年增率（本月／年度至今累計）
        try:
            rev = get_revenue_yoy()
        except Exception:
            rev = {}
        for r in results:
            v = rev.get(r["code"], {})
            r["rev_m"] = v.get("m")
            r["rev_acc"] = v.get("acc")

        job["rev_ym"] = next((v.get("ym") for v in rev.values() if v.get("ym")), "")

        # 估值欄位只在使用者明確勾選時取得；預設結果專注近期價格表現。
        if params.get("valuation"):
            try:
                val = get_valuation()
            except Exception:
                val = {}
            for r in results:
                v = val.get(r["code"], {})
                r["per"] = v.get("per")
                r["yield"] = v.get("yield")

        # ⚠️ 盤中價**最後才附加**，而且只附加在結果那幾檔上。
        #    篩選本身完全用收盤價算完了 —— 這兩條資料路不能混。
        # ⚠️ 首頁的「今日符合條件」也走這支，但它只存代號與名稱、不顯示價格，
        #    所以用 no_quotes 跳過，不要為了一份用不到的資料去打 MIS。
        qmeta = {}
        if not params.get("no_quotes"):
            results, qmeta = attach_quotes(results)

        job["progress"] = None
        _stamp_name_en_tree(results)
        job.update(status="done", results=results, data_date=_history_last_date(history),
                   quote=qmeta, scanned=len(history), universe=n,
                   price_basis="adjusted_close",
                   structure_filter=params.get("structure_filter") or "")
    except Exception as e:
        job.update(status="error", error=str(e))


# 站上季線／半年線／年線的家數（首頁「觀點二：大盤技術面分析」用）
BREADTH_MAS = ((60, "季線"), (120, "半年線"), (240, "年線"))
NH_WINDOW = 60             # 創新高看幾個交易日
NH_TOLERANCE = 0.02        # 收盤達區間高點的 98% 就算（與創新高篩選頁同一個容差）


def _return_quartiles(values):
    """回傳線性插值的第一、第三四分位數；空序列不製造數值。"""
    ordered = sorted(float(v) for v in values if v is not None)
    if not ordered:
        return None, None

    def pick(fraction):
        pos = (len(ordered) - 1) * fraction
        lo, hi = int(pos), min(int(pos) + 1, len(ordered) - 1)
        return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)

    return pick(.25), pick(.75)


def _return_mean(values):
    """回傳個股報酬算術平均；空序列不製造數值。"""
    ordered = [float(v) for v in values if v is not None]
    if not ordered:
        return None
    return sum(ordered) / len(ordered)


def _return_stddev(values):
    """回傳個股報酬樣本標準差；少於兩筆不製造數值。"""
    ordered = [float(v) for v in values if v is not None]
    if len(ordered) < 2:
        return None
    avg = sum(ordered) / len(ordered)
    return math.sqrt(sum((x - avg) ** 2 for x in ordered) / (len(ordered) - 1))


def _return_skew_kurt(values):
    """樣本偏態與 excess kurtosis（常態＝0）；少於 8 筆不製造數值（比四分位更嚴）。"""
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
    # 偏誤修正（與常見樣本偏態／峰度一致）
    skew = math.sqrt(n * (n - 1)) / (n - 2) * g1
    kurt = ((n - 1) / ((n - 2) * (n - 3))) * ((n + 1) * g2 + 6.0)
    return skew, kurt


def _skew_reading(skew):
    """偏態讀法：±0.3／±1.0 門檻。"""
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
    """1%／99% 截尾；少於 8 筆不製造數值。"""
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
    """pairs: (code, return). 回傳超出截尾界的檔數與絕對報酬最大的幾檔。"""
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
    """在報酬列寫入截尾峰度與極端股名單（資料已在記憶體）。"""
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
    """首頁峰度格：有極端股時改顯示截尾峰度並點名。"""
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


def _compute_ma_breadth():
    """市值前 300 大裡，各有多少家股價站上季線／半年線／年線。

    ⚠️⚠️ **只給背景預抓呼叫，不要放在使用者請求上。**
    要 300 檔 × 241 個交易日，即使全部命中 `day_*.json` 也不快。
    （見 PROJECT_CONTEXT「外部 API 絕對不能掛在使用者的請求上」。）

    ⚠️ **年線需要 240 個交易日**，而首頁本身只抓 130 日。
    這裡能算是因為 RS 預抓階段已經把 `day_*.json` 補到 251 個交易日 ——
    **順序不能顛倒**：這一步一定要排在「RS 歷史收盤」之後。

    ⚠️⚠️ **每條均線的分母不一樣，不可以都用 300。**
    新上市的股票根本湊不滿 240 天，把它們算進年線的分母會系統性低估比例。
    所以每條線各自回報「有足夠資料的家數」當分母。

    上漲家數的股票池是**上市＋上櫃合併後的市值前 300**。上櫃歷史走長期收盤，
    再與官方日檔對齊 ``as_of``，不能只數 ``day_*.json`` 裡的上市股。
    """
    stocks = get_top_stocks(300)
    codes = [row[0] for row in stocks]
    need = max(p for p, _ in BREADTH_MAS) + 1
    hist = get_price_history(codes, sessions=need)
    hist = _stitch_latest_otc_closes(hist, codes)
    out, last_date = [], None

    # 只用至少 80% 股票都已有收盤價的最新日期，避免盤後部分快取
    # 先更新時，把少數樣本誤當成前 300 大的選股環境。
    coverage = {}
    for s in hist.values():
        if s is None:
            continue
        for d in s.dropna().index:
            key = pd.Timestamp(d).strftime("%Y-%m-%d")
            coverage[key] = coverage.get(key, 0) + 1
    min_coverage = max(min(60, len(codes)), int(len(codes) * 0.8)) if codes else 0
    complete_days = [d for d, n in coverage.items() if n >= min_coverage]
    as_of = max(complete_days) if complete_days else None

    recent_rows = []
    name_by_code = {row[0]: row[1] for row in stocks}
    if as_of:
        cutoff = pd.Timestamp(as_of).normalize()
        for horizon in (20, 60):
            pairs = []
            for code, s in hist.items():
                if s is None:
                    continue
                clean = s.dropna()
                if not len(clean):
                    continue
                clean = clean.copy()
                clean.index = _naive_session_index(clean.index)
                clean = clean.loc[:cutoff]
                if len(clean) <= horizon or clean.index[-1] != cutoff:
                    continue
                start, last = float(clean.iloc[-horizon - 1]), float(clean.iloc[-1])
                if start > 0:
                    pairs.append((code, (last / start - 1) * 100))
            if pairs:
                returns = [ret for _code, ret in pairs]
                med = float(pd.Series(returns).median())
                mean = _return_mean(returns)
                q1, q3 = _return_quartiles(returns)
                std = _return_stddev(returns)
                skew, kurt = _return_skew_kurt(returns)
                winners = sum(v > 0 for v in returns)
                row = {"days": horizon, "base": len(returns),
                       "winners": winners,
                       "win_pct": round(winners / len(returns) * 100, 1),
                       "median_return": round(med, 2),
                       "q1_return": round(q1, 2),
                       "q3_return": round(q3, 2)}
                if mean is not None:
                    row["mean_return"] = round(mean, 2)
                if std is not None:
                    row["std_return"] = round(std, 2)
                # IQR／偏態／峰度比四分位更嚴：樣本不足或不齊時整組不寫入。
                if (skew is not None and kurt is not None
                        and isinstance(q1, (int, float)) and isinstance(q3, (int, float))):
                    row["iqr_return"] = round(float(q3) - float(q1), 2)
                    row["skew_return"] = round(skew, 2)
                    row["kurt_return"] = round(kurt, 2)
                    _attach_kurtosis_meta(row, pairs, name_by_code, returns)
                recent_rows.append(row)

    # 創 60 日新高的家數。⚠️ 沿用站上既有的 2% 容差（NH_TOL 的概念）——
    #    完全突破的那一天很難抓，「貼近前高」才是有用的訊號，
    #    而且**這裡的容差要跟創新高篩選頁一致**，否則同一個概念兩個數字。
    nh_above = nh_base = 0
    for code, s in hist.items():
        if s is None or len(s) < NH_WINDOW:
            continue
        nh_base += 1
        if float(s.iloc[-1]) >= float(s.tail(NH_WINDOW).max()) * (1 - NH_TOLERANCE):
            nh_above += 1
    for period, label in BREADTH_MAS:
        above = base = 0
        for code, s in hist.items():
            if s is None or len(s) < period:
                continue            # 資料不足 → 不列入分母（見上面的警告）
            base += 1
            if float(s.iloc[-1]) >= float(s.rolling(period).mean().iloc[-1]):
                above += 1
            if last_date is None:
                last_date = s.index[-1]
        out.append({"period": period, "label": label, "above": above, "base": base,
                    "pct": round(above / base * 100, 1) if base else None})
    data = {"rows": out, "universe": len(codes),
            "recent_returns": {"as_of": as_of, "rows": recent_rows},
            "newhigh": {"window": NH_WINDOW, "above": nh_above, "base": nh_base,
                        "tol": NH_TOLERANCE * 100,
                        "pct": round(nh_above / nh_base * 100, 1) if nh_base else None},
            "date": last_date.strftime("%Y/%m/%d") if last_date is not None else None,
            "price_basis": "adjusted_close"}
    _save_cache("breadth_ma_v3.json", data)      # v3: 公司行動還原收盤
    try:
        _compute_industry_analysis(stocks=stocks, hist=hist)
    except Exception:
        pass                    # 產業分析失敗不能拖垮首頁寬度
    return data


def get_ma_breadth():
    """⚠️ 只讀快取，不計算、不連網。資料由背景預抓的 `_compute_ma_breadth()` 產生。"""
    return _load_cache("breadth_ma_v3.json", 24) or {}


INDUSTRY_CACHE = "industry_analysis_v6.json"  # v6: 分類理由／題材重疊


def _load_industry_taxonomy():
    """讀取人工核准的產業標籤；外部爬取候選不得直接進正式頁面。"""
    try:
        mtime = os.path.getmtime(INDUSTRY_TAXONOMY_FILE)
        if _INDUSTRY_TAXONOMY_MEMO["mtime"] == mtime:
            return _INDUSTRY_TAXONOMY_MEMO["data"]
        with open(INDUSTRY_TAXONOMY_FILE, encoding="utf-8") as f:
            payload = json.load(f)
        if payload.get("schema_version") != 1:
            raise ValueError("unsupported industry taxonomy schema")
        by_code = {}
        for kind in ("subindustries", "themes"):
            for group in payload.get(kind, []):
                name = str(group.get("name") or "").strip()
                if not name:
                    continue
                reasons = group.get("reasons") or {}
                for code, relevance in (group.get("members") or {}).items():
                    if relevance not in ("core", "important", "secondary"):
                        continue
                    reason = reasons.get(str(code)) or {}
                    if isinstance(reason, str):
                        reason = {"zh": reason}
                    by_code.setdefault(str(code), {}).setdefault(kind, []).append({
                        "name": name, "relevance": relevance,
                        "source": group.get("source", "curated"),
                        "reason_zh": str(reason.get("zh") or "").strip(),
                        "reason_en": str(reason.get("en") or "").strip(),
                    })
        relevance_zh = {"core": "核心業務", "important": "重要業務",
                        "secondary": "關聯業務"}
        relevance_en = {"core": "core operations", "important": "material operations",
                        "secondary": "related operations"}
        for code, kinds in by_code.items():
            sub_names = [x["name"] for x in kinds.get("subindustries", [])]
            for item in kinds.get("subindustries", []):
                if not item["reason_zh"]:
                    item["reason_zh"] = "人工核准：%s歸於「%s」。" % (
                        relevance_zh[item["relevance"]], item["name"])
                if not item["reason_en"]:
                    item["reason_en"] = "Reviewed: %s are classified under “%s”." % (
                        relevance_en[item["relevance"]].capitalize(), item["name"])
            for item in kinds.get("themes", []):
                bridge_zh = "、".join("「%s」" % x for x in sub_names[:2])
                bridge_en = ", ".join("“%s”" % x for x in sub_names[:2])
                if not item["reason_zh"]:
                    item["reason_zh"] = ("人工核准：透過%s與此題材具%s關聯。" % (
                        bridge_zh or "已核准業務標籤", relevance_zh[item["relevance"]]))
                if not item["reason_en"]:
                    item["reason_en"] = ("Reviewed: linked to this theme through %s as %s." % (
                        bridge_en or "approved business labels", relevance_en[item["relevance"]]))
        data = {**payload, "by_code": by_code}
        _INDUSTRY_TAXONOMY_MEMO.update(mtime=mtime, data=data)
        return data
    except Exception as exc:
        return {"schema_version": 1, "as_of": None, "by_code": {},
                "error": "%s: %s" % (type(exc).__name__, exc)}


def _build_industry_groups(raw, memberships, minimum_sample, kind):
    """同一套統計同時供官方產業、細產業與概念題材使用。"""
    grouped = {}
    relation = {}
    for row in raw:
        for item in memberships(row):
            if isinstance(item, str):
                name, relevance, reason_zh, reason_en = item, "core", "", ""
            else:
                name = str(item.get("name") or "").strip()
                relevance = item.get("relevance", "core")
                reason_zh = str(item.get("reason_zh") or "").strip()
                reason_en = str(item.get("reason_en") or "").strip()
            if not name:
                continue
            grouped.setdefault(name, []).append(row)
            relation[(name, row["code"])] = {
                "relevance": relevance, "reason_zh": reason_zh,
                "reason_en": reason_en}
    groups = []
    for name, rows in grouped.items():
        if len(rows) < minimum_sample:
            continue
        med20 = float(pd.Series([r["ret20"] for r in rows]).median())
        med60 = float(pd.Series([r["ret60"] for r in rows]).median())
        old20 = [r["prev20"] for r in rows if r.get("prev20") is not None]
        old60 = [r["prev60"] for r in rows if r.get("prev60") is not None]
        prev_med20 = float(pd.Series(old20).median()) if old20 else None
        prev_med60 = float(pd.Series(old60).median()) if old60 else None
        positive = sorted((max(0.0, r["ret20"]) for r in rows), reverse=True)
        positive_total = sum(positive)
        concentration = (sum(positive[:3]) / positive_total * 100
                         if positive_total > 0 else 0.0)
        quadrant = ("strong" if med20 >= 0 and med60 >= 0 else
                    "recovery" if med20 >= 0 else
                    "cooling" if med60 >= 0 else "weak")
        leaders = sorted(rows, key=lambda r: (-r["rs60"], r["rank"]))[:5]

        def stock_payload(r):
            meta = relation.get((name, r["code"]), {})
            return {"rank": r["rank"], "code": r["code"], "name": r["name"],
                    "name_en": r.get("name_en") or r["name"],
                    "ret20": round(r["ret20"], 2), "ret60": round(r["ret60"], 2),
                    "rs60": r["rs60"], "structure_status": r["structure_status"],
                    "relevance": meta.get("relevance", "core"),
                    "reason_zh": meta.get("reason_zh", ""),
                    "reason_en": meta.get("reason_en", "")}

        groups.append({
            "name": name, "kind": kind, "count": len(rows),
            "median20": round(med20, 2), "median60": round(med60, 2),
            "previous20": round(prev_med20, 2) if prev_med20 is not None else None,
            "previous60": round(prev_med60, 2) if prev_med60 is not None else None,
            "change20": round(med20 - prev_med20, 2) if prev_med20 is not None else None,
            "change60": round(med60 - prev_med60, 2) if prev_med60 is not None else None,
            "leader_concentration_pct": round(concentration, 1),
            "winners20": sum(r["ret20"] > 0 for r in rows),
            "win20_pct": round(sum(r["ret20"] > 0 for r in rows) / len(rows) * 100, 1),
            "above60": sum(r["above60"] for r in rows),
            "above60_pct": round(sum(r["above60"] for r in rows) / len(rows) * 100, 1),
            "newhigh": sum(r["newhigh"] for r in rows),
            "newhigh_pct": round(sum(r["newhigh"] for r in rows) / len(rows) * 100, 1),
            "quadrant": quadrant,
            "leaders": [stock_payload(r) for r in leaders],
            "stocks": [stock_payload(r) for r in sorted(
                rows, key=lambda x: (-x["ret20"], x["rank"]))],
        })
    groups.sort(key=lambda r: (-r["median20"], -r["median60"], r["name"]))
    return groups


def _attach_theme_overlaps(groups, minimum_shared=2, limit=5):
    """加入同一批人工核准成員的題材交集；比例以目前題材為分母。"""
    code_sets = {g["name"]: {s["code"] for s in g.get("stocks", [])}
                 for g in groups}
    for group in groups:
        current = code_sets[group["name"]]
        overlaps = []
        for other in groups:
            if other is group:
                continue
            shared = sorted(current & code_sets[other["name"]])
            if len(shared) < minimum_shared:
                continue
            overlaps.append({"name": other["name"], "count": len(shared),
                             "pct": round(len(shared) / len(current) * 100, 1),
                             "codes": shared})
        group["overlaps"] = sorted(
            overlaps, key=lambda x: (-x["count"], -x["pct"], x["name"]))[:limit]
    return groups


def _compute_industry_analysis(stocks=None, hist=None):
    """以目前市值前 300 大建立產業強弱快取；只描述已實現報酬。"""
    stocks = stocks or get_top_stocks(300)
    codes = [r[0] for r in stocks]
    hist = hist or get_price_history(codes, sessions=130)
    coverage = {}
    for s in hist.values():
        if s is None:
            continue
        for d in s.dropna().index:
            key = pd.Timestamp(d).strftime("%Y-%m-%d")
            coverage[key] = coverage.get(key, 0) + 1
    complete = [d for d, n in coverage.items()
                if n >= max(min(60, len(codes)), int(len(codes) * 0.8))]
    if not complete:
        return None
    as_of = max(complete)
    cutoff = pd.Timestamp(as_of).normalize()
    info = {r[0]: {"rank": i + 1, "code": r[0], "name": _stock_parts(r)[1],
                    "name_en": _stock_parts(r)[4],
                    "industry": r[3] if len(r) > 3 else "-"}
            for i, r in enumerate(stocks)}
    raw = []
    for code, meta in info.items():
        s = hist.get(code)
        if s is None:
            continue
        clean = s.dropna()
        if not len(clean):
            continue
        clean = clean.copy()
        clean.index = _naive_session_index(clean.index)
        clean = clean.loc[:cutoff]
        if len(clean) < 61 or clean.index[-1] != cutoff:
            continue
        last = float(clean.iloc[-1])
        r20 = (last / float(clean.iloc[-21]) - 1) * 100
        r60 = (last / float(clean.iloc[-61]) - 1) * 100
        prev20 = ((float(clean.iloc[-21]) / float(clean.iloc[-41]) - 1) * 100
                  if len(clean) >= 41 and float(clean.iloc[-41]) > 0 else None)
        prev60 = ((float(clean.iloc[-61]) / float(clean.iloc[-121]) - 1) * 100
                  if len(clean) >= 121 and float(clean.iloc[-121]) > 0 else None)
        raw.append(dict(meta, close=round(last, 2), ret20=r20, ret60=r60,
                        prev20=prev20, prev60=prev60,
                        above60=last >= float(clean.tail(60).mean()),
                        newhigh=last >= float(clean.tail(60).max()) * (1 - NH_TOLERANCE)))
    if not raw:
        return None
    vals = pd.Series({r["code"]: r["ret60"] for r in raw})
    ranks = vals.rank(method="average", ascending=True)
    total = len(vals)
    for r in raw:
        r["rs60"] = int(round(99 if total == 1 else
                         1 + (float(ranks.loc[r["code"]]) - 1) / (total - 1) * 98))
    structure_rows, structure_meta = _load_breakout_structure_seed()
    for r in raw:
        r["structure_status"] = breakout_structure_status(
            structure_rows.get(r["code"]))

    taxonomy = _load_industry_taxonomy()
    by_code = taxonomy.get("by_code", {})
    industries = _build_industry_groups(
        raw, lambda r: [r["industry"]] if r["industry"] not in ("", "-") else [],
        5, "official")
    subindustries = _build_industry_groups(
        raw, lambda r: by_code.get(r["code"], {}).get("subindustries", []),
        3, "subindustry")
    themes = _attach_theme_overlaps(_build_industry_groups(
        raw, lambda r: by_code.get(r["code"], {}).get("themes", []),
        3, "theme"))
    tagged_codes = {r["code"] for r in raw if by_code.get(r["code"])}
    data = {"as_of": as_of, "universe": len(codes), "sample": len(raw),
            "minimum_industry_sample": 5, "industries": industries,
            "minimum_topic_sample": 3, "subindustries": subindustries,
            "themes": themes, "taxonomy_as_of": taxonomy.get("as_of"),
            "taxonomy_coverage": len(tagged_codes),
            "taxonomy_error": taxonomy.get("error"),
            "price_basis": "adjusted_close",
            "structure_as_of": structure_meta.get("as_of"),
            "structure_source": structure_meta.get("source")}
    _save_cache(INDUSTRY_CACHE, data)
    return data


def get_industry_analysis():
    """只讀背景預先建立的產業分析快取。"""
    return _load_cache(INDUSTRY_CACHE, 24) or {}



TW_EPS_FORECAST_SEARCH_URL = "https://api.cnyes.com/media/api/v1/search/news"
TW_EPS_FORECAST_PREFIX = "tw_eps_forecast_v1_"
TW_EPS_FORECAST_NEG_PREFIX = "tw_eps_forecast_negative_v4_"
TW_EPS_FORECAST_MONTHLY_KEY = "tw_eps_forecast_monthly_refresh_v1.json"
TW_EPS_FORECAST_BATCH = max(1, min(60, int(os.environ.get("TW_EPS_FORECAST_BATCH", "30"))))
TW_EPS_FORECAST_RETRY_HOURS = max(1, int(os.environ.get("TW_EPS_FORECAST_RETRY_HOURS", "1")))
TW_EPS_FORECAST_NEG_HOURS = max(1, int(os.environ.get("TW_EPS_FORECAST_NEG_HOURS", "24")))
TW_EPS_FORECAST_STATE = {
    "enabled": False, "thread_started": False, "last_run": "—",
    "last_result": "—", "covered": 0, "missing": 0, "monthly": "—",
}
TW_EPS_FORECAST_SOURCE_DIAG = {
    "api_ok": 0, "api_error": 0, "api_items": 0, "api_candidates": 0,
    "html_ok": 0, "html_error": 0, "html_candidates": 0,
    "parsed": 0, "last_error": "", "last_query": "",
}


def _tw_eps_forecast_key(code):
    return TW_EPS_FORECAST_PREFIX + str(code) + ".json"


def _tw_eps_forecast_negative_key(code):
    return TW_EPS_FORECAST_NEG_PREFIX + str(code) + ".json"


_TW_EPS_SEED = None


def get_tw_eps_forecast(code):
    global _TW_EPS_SEED
    cached = _load_cache(_tw_eps_forecast_key(code), None) or {}
    if _TW_EPS_SEED is None:
        try:
            with open(os.path.join(os.path.dirname(__file__), "eps_forecast_seed.json")) as f:
                _TW_EPS_SEED = json.load(f).get("rows", {})
        except (OSError, ValueError):
            _TW_EPS_SEED = {}
    seed = _TW_EPS_SEED.get(str(code), {})
    # Compare source dates, not fetch dates: a newer deployment must not
    # overwrite a more recent forecast already fetched by the server.
    return max((cached, seed), key=lambda row: row.get("source_published_at") or "")


def _html_text(raw):
    raw = html_unescape(str(raw or ""))
    raw = re.sub(r"<(script|style)\b[^>]*>[\s\S]*?</\1>", "", raw, flags=re.I)
    raw = re.sub(r"<td\b[^>]*>\s*</td>", "—\n", raw, flags=re.I)
    raw = re.sub(r"</(?:td|th|tr|p|div|li|br)>", "\n", str(raw or ""), flags=re.I)
    raw = re.sub(r"<[^>]+>", "", raw)
    raw = html_unescape(raw)
    return re.sub(r"[ \t]+", " ", raw)


def _parse_cnyes_eps_forecast(title, body, code, url, publish_at=None):
    """Parse annual EPS consensus facts from a public Cnyes/FactSet article."""
    plain = _html_text(body)
    estimates = {}
    analyst_count = None
    m = re.search(r"共\s*(\d+)\s*位分析師", title + " " + plain)
    if m:
        analyst_count = int(m.group(1))

    # Current-year median is reliably stated in the headline/sentence.
    patterns = [
        r"(20\d{2})年EPS預估[：:，,\s\S]{0,80}?中位數(?:由\s*[-\d.]+\s*元)?(?:上修至|下修至|為)?\s*([-\d.]+)\s*元",
        r"(20\d{2})年EPS預估[：:，,\s\S]{0,80}?平均值(?:由\s*[-\d.]+\s*元)?(?:上修至|下修至|為)?\s*([-\d.]+)\s*元",
    ]
    for pat in patterns:
        for year, value in re.findall(pat, title + " " + plain):
            try:
                estimates.setdefault(int(year), {}).setdefault("eps", float(value))
            except ValueError:
                pass

    # FactSet articles often contain a "市場預估EPS" table. Preserve cell
    # boundaries as lines and parse median/average rows for future years too.
    section = plain
    if "市場預估EPS" in section:
        section = section.split("市場預估EPS", 1)[1]
        if "市場預估營收" in section:
            section = section.split("市場預估營收", 1)[0]
        years = []
        for y in re.findall(r"(20\d{2})年", section[:1200]):
            iy = int(y)
            if iy not in years:
                years.append(iy)
        lines = [x.strip() for x in section.splitlines() if x.strip()]
        for label in ("中位數", "平均值", "最高值", "最低值"):
            idx = next((i for i, x in enumerate(lines) if x.startswith(label)), None)
            if idx is None or not years:
                continue
            field = {"中位數": "eps", "平均值": "average", "最高值": "high", "最低值": "low"}[label]
            # Keep missing cells in place; never borrow numbers from the next row.
            for year, cell in zip(years, lines[idx + 1:idx + 1 + len(years)]):
                if cell in ("中位數", "平均值", "最高值", "最低值"):
                    break
                mnum = re.match(r"^\s*(-?\d+(?:\.\d+)?)(?:\s*\([^)]*\))?\s*$", cell.replace(",", ""))
                if mnum:
                    estimates.setdefault(year, {})[field] = float(mnum.group(1))

    rows = []
    for year in sorted(estimates):
        row = {"fiscal_year": year, **estimates[year]}
        if "eps" not in row and "average" in row:
            row["eps"] = row["average"]
        if "eps" in row:
            rows.append(row)
    if not rows:
        return None
    return {
        "code": str(code),
        "estimates": rows[:4],
        "analyst_count": analyst_count,
        "source": "鉅亨網公開報導（FactSet 調查）",
        "source_url": url,
        "source_title": re.sub(r"<[^>]+>", "", title),
        "source_published_at": publish_at,
        "fetched_at": _tpe_now().strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "note": "公開報導整理；預估值可能隨分析師更新而變動。",
    }


def _cnyes_article_parse_from_url(url, code, publish_at=None):
    """Fetch one public Cnyes article and parse FactSet EPS estimates."""
    try:
        page = requests.get(url, headers=HEADERS, timeout=20)
        page.raise_for_status()
        raw = page.text
    except Exception as exc:
        TW_EPS_FORECAST_SOURCE_DIAG["last_error"] = (
            "article %s: %s" % (type(exc).__name__, str(exc)[:120])
        )
        return None
    title_match = re.search(r"<h1[^>]*>(.*?)</h1>", raw, flags=re.I | re.S)
    if not title_match:
        title_match = re.search(r"<title[^>]*>(.*?)</title>", raw, flags=re.I | re.S)
    title = _html_text(title_match.group(1) if title_match else "")
    article = re.search(r'<main\b[^>]*id="article-container"[^>]*>(.*?)</main>', raw, re.I | re.S)
    if not article:
        return None
    body = article.group(1)
    hay = title + " " + _html_text(body)
    if publish_at is None:
        published = re.search(r'<time\b[^>]*datetime="([^"]+)"', raw, re.I)
        if published:
            publish_at = published.group(1)
    if "EPS預估" not in hay:
        return None
    if not re.search(r"\(%s-TW\)" % re.escape(str(code)), hay):
        return None
    return _parse_cnyes_eps_forecast(title, body, code, url, publish_at)


def _cnyes_html_search_candidates(query, code, limit=12):
    """Fallback for hosts where api.cnyes.com is blocked but news.cnyes.com works."""
    url = "https://news.cnyes.com/search?q=" + quote(str(query))
    TW_EPS_FORECAST_SOURCE_DIAG["last_query"] = str(query)
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        r.raise_for_status()
        TW_EPS_FORECAST_SOURCE_DIAG["html_ok"] += 1
    except Exception as exc:
        TW_EPS_FORECAST_SOURCE_DIAG["html_error"] += 1
        TW_EPS_FORECAST_SOURCE_DIAG["last_error"] = (
            "html search %s: %s" % (type(exc).__name__, str(exc)[:120])
        )
        return []
    ids = []
    for nid in re.findall(r"/news/(?:id/)?(\d+)", r.text):
        if nid not in ids:
            ids.append(nid)
        if len(ids) >= limit:
            break
    TW_EPS_FORECAST_SOURCE_DIAG["html_candidates"] += len(ids)
    return ["https://news.cnyes.com/news/id/%s" % nid for nid in ids]


def _fetch_tw_eps_forecast_cnyes(code, name=""):
    """Find the newest public Cnyes/FactSet EPS article.

    Primary path uses Cnyes' public JSON search API and walks a few pages.
    If api.cnyes.com is unreachable from the deployment network, fall back to
    the SSR search page on news.cnyes.com and dereference matching article URLs.
    """
    queries = ["%s EPS預估" % code]
    if name:
        queries.append("%s EPS預估" % name)

    seen = set()
    candidates = []
    for q in queries:
        TW_EPS_FORECAST_SOURCE_DIAG["last_query"] = q
        # Search API ranking is not strict; one page can miss an older FactSet
        # article even for an exact ticker query. Walk up to three pages.
        for page_no in (1, 2, 3):
            try:
                r = requests.get(
                    TW_EPS_FORECAST_SEARCH_URL,
                    params={"q": q, "page": page_no},
                    headers=HEADERS,
                    timeout=20,
                )
                r.raise_for_status()
                payload = r.json() or {}
                items = ((payload.get("items") or {}).get("data") or [])
                TW_EPS_FORECAST_SOURCE_DIAG["api_ok"] += 1
                TW_EPS_FORECAST_SOURCE_DIAG["api_items"] += len(items)
            except Exception as exc:
                TW_EPS_FORECAST_SOURCE_DIAG["api_error"] += 1
                TW_EPS_FORECAST_SOURCE_DIAG["last_error"] = (
                    "api search %s: %s" % (type(exc).__name__, str(exc)[:120])
                )
                break

            if not items:
                break
            for item in items:
                nid = item.get("newsId")
                if not nid or nid in seen:
                    continue
                seen.add(nid)
                title = _html_text(item.get("title") or "")
                content = _html_text(
                    item.get("content") or item.get("summary") or ""
                )
                hay = title + " " + content
                if "EPS預估" not in hay:
                    continue
                if not re.search(r"\(%s-TW\)" % re.escape(str(code)), hay):
                    continue
                clean_item = dict(item)
                clean_item["title"] = title
                clean_item["content"] = content
                candidates.append(clean_item)

    TW_EPS_FORECAST_SOURCE_DIAG["api_candidates"] += len(candidates)
    candidates.sort(key=lambda x: int(x.get("publishAt") or 0), reverse=True)

    for item in candidates[:8]:
        nid = item.get("newsId")
        url = "https://news.cnyes.com/news/id/%s" % nid
        title = str(item.get("title") or "")
        body = str(item.get("content") or item.get("summary") or "")
        publish_at = None
        try:
            publish_at = datetime.fromtimestamp(
                int(item.get("publishAt")), ZoneInfo("Asia/Taipei")
            ).isoformat()
        except Exception:
            pass

        # Prefer the article table; use the snippet only if the article is unavailable.
        parsed = _cnyes_article_parse_from_url(url, code, publish_at)
        if not parsed:
            parsed = _parse_cnyes_eps_forecast(title, body, code, url, publish_at)
        if parsed:
            TW_EPS_FORECAST_SOURCE_DIAG["parsed"] += 1
            return parsed

    # API may be blocked from Zeabur, or its first pages may not surface the
    # article. Fall back to the server-rendered search page on another host.
    html_seen = set()
    for q in queries:
        for url in _cnyes_html_search_candidates(q, code):
            if url in html_seen:
                continue
            html_seen.add(url)
            parsed = _cnyes_article_parse_from_url(url, code)
            if parsed:
                TW_EPS_FORECAST_SOURCE_DIAG["parsed"] += 1
                return parsed
    return None


def _fetch_tw_eps_forecast_feed(codes, now=None, days=30):
    """Scan the Taiwan-only feed once; search treats space-separated terms as OR."""
    now = now or _tpe_now()
    wanted = {str(code) for code in codes}
    found = {}
    if now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo("Asia/Taipei"))
    end = int(now.timestamp())
    for page in range(1, 101):
        response = requests.get(
            "https://api.cnyes.com/media/api/v1/newslist/category/tw_forecast",
            params={"page": page, "limit": 30, "startAt": end - days * 86400, "endAt": end},
            headers=HEADERS, timeout=20,
        )
        response.raise_for_status()
        items = response.json()["items"]
        for item in items.get("data", []):
            title = _html_text(item.get("title", ""))
            match = re.search(r"\((\d{4,6})-TW\)", title)
            if not match or "EPS預估" not in title:
                continue
            code = match.group(1)
            if code not in wanted:
                continue
            published = datetime.fromtimestamp(int(item["publishAt"]), ZoneInfo("Asia/Taipei")).isoformat()
            if code in found and found[code]["source_published_at"] >= published:
                continue
            url = "https://news.cnyes.com/news/id/%s" % item["newsId"]
            parsed = _parse_cnyes_eps_forecast(title, item.get("content", ""), code, url, published)
            if parsed:
                found[code] = parsed
        if page >= int(items.get("last_page", page)):
            return found
    raise RuntimeError("Taiwan EPS feed exceeded 100 pages; scan incomplete")


def refresh_tw_eps_forecast(code, name="", force=False):
    code = str(code)
    if not force:
        cached = get_tw_eps_forecast(code)
        if cached.get("estimates"):
            return cached
        if _load_cache(_tw_eps_forecast_negative_key(code), TW_EPS_FORECAST_NEG_HOURS) is not None:
            return {}
    parsed = _fetch_tw_eps_forecast_cnyes(code, name)
    if parsed:
        existing = get_tw_eps_forecast(code)
        if (existing.get("source_published_at") or "") > (parsed.get("source_published_at") or ""):
            return existing
        _save_cache(_tw_eps_forecast_key(code), parsed)
        try:
            os.remove(os.path.join(CACHE_DIR, _tw_eps_forecast_negative_key(code)))
        except OSError:
            pass
        return parsed
    _save_cache(_tw_eps_forecast_negative_key(code), {
        "checked_at": _tpe_now().isoformat(), "reason": "no public forecast found"
    })
    return {}


def tw_eps_forecast_coverage(stocks=None):
    from eps_forecast_metrics import future_eps_cagr

    current_year = _tpe_now().year
    stocks = list(stocks or get_top_stocks(300))[:300]
    rows = []
    covered = 0
    for i, stock in enumerate(stocks):
        code, name, _cap, _industry, _name_en = _stock_parts(stock)
        data = get_tw_eps_forecast(code)
        has_data = bool(data.get("estimates"))
        covered += 1 if has_data else 0
        rows.append({
            "rank": i + 1, "code": code, "name": name, "has_data": has_data,
            "source": data.get("source"), "source_url": data.get("source_url"),
            "fetched_at": data.get("fetched_at"),
            "years": [r.get("fiscal_year") for r in data.get("estimates", []) if r.get("fiscal_year")],
            **future_eps_cagr(data.get("estimates"), current_year),
        })
    return {"covered": covered, "missing": len(rows) - covered,
            "total": len(rows), "rows": rows}


def _tw_eps_forecast_maintenance_once(now=None):
    stocks = list(get_top_stocks(300))[:300]
    now = now or _tpe_now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo("Asia/Taipei"))
    month_key = now.strftime("%Y-%m")
    monthly_state = _load_cache(TW_EPS_FORECAST_MONTHLY_KEY, None) or {}
    monthly_due = monthly_state.get("month") != month_key
    # A single paginated request series fills many names, including all table years.
    # A source outage must not prevent normal per-stock retries.
    try:
        feed = _fetch_tw_eps_forecast_feed([_stock_parts(s)[0] for s in stocks], now)
        for code, row in feed.items():
            existing = get_tw_eps_forecast(code)
            if (row.get("source_published_at") or "") >= (existing.get("source_published_at") or ""):
                _save_cache(_tw_eps_forecast_key(code), row)
        TW_EPS_FORECAST_SOURCE_DIAG["feed_covered"] = len(feed)
    except Exception as exc:
        TW_EPS_FORECAST_SOURCE_DIAG["last_error"] = "feed %s: %s" % (type(exc).__name__, str(exc)[:120])
    coverage = tw_eps_forecast_coverage(stocks)

    if monthly_due:
        targets = stocks
    else:
        attempts = _load_cache("tw_eps_forecast_attempts_v2.json", None) or {}
        targets = []
        for stock in sorted(stocks, key=lambda s: attempts.get(_stock_parts(s)[0], "")):
            code = _stock_parts(stock)[0]
            data = get_tw_eps_forecast(code)
            if _reported_eps.age_hours(data.get("fetched_at"), now) < 24:
                continue
            if _reported_eps.age_hours(attempts.get(code), now) < 1:
                continue
            if _load_cache(_tw_eps_forecast_negative_key(code), TW_EPS_FORECAST_NEG_HOURS) is not None:
                continue
            targets.append(stock)
            if len(targets) >= TW_EPS_FORECAST_BATCH:
                break

    attempts = _load_cache("tw_eps_forecast_attempts_v2.json", None) or {}
    attempted = updated = 0
    for stock in targets:
        code, name, _cap, _industry, _name_en = _stock_parts(stock)
        before = bool(get_tw_eps_forecast(code).get("estimates"))
        attempted += 1
        result = refresh_tw_eps_forecast(code, name, force=True)
        attempts[code] = now.isoformat()
        if result.get("estimates") and not before:
            updated += 1
        time.sleep(0.15)

    if monthly_due:
        _save_cache(TW_EPS_FORECAST_MONTHLY_KEY, {
            "month": month_key, "attempted": attempted,
            "completed_at": now.isoformat(),
        })
    _save_cache("tw_eps_forecast_attempts_v2.json", attempts)
    after = tw_eps_forecast_coverage(stocks)
    return {**after, "attempted": attempted, "updated": updated, "monthly": monthly_due}


def _tw_eps_forecast_maintenance():
    TW_EPS_FORECAST_STATE["enabled"] = True
    while True:
        try:
            result = _tw_eps_forecast_maintenance_once()
            TW_EPS_FORECAST_STATE.update(
                last_run=_tpe_now().strftime("%Y-%m-%d %H:%M TPE"),
                covered=result["covered"], missing=result["missing"],
                monthly=("本月已重新審查" if result["monthly"]
                         else TW_EPS_FORECAST_STATE.get("monthly", "—")),
                last_result=("每月全量重審" if result["monthly"] else "缺漏／過期更新")
                            + "：嘗試 %d、首次補到 %d；覆蓋 %d/%d" %
                            (result["attempted"], result["updated"],
                             result["covered"], result["total"]),
            )
        except Exception as exc:
            TW_EPS_FORECAST_STATE.update(
                last_run=_tpe_now().strftime("%Y-%m-%d %H:%M TPE"),
                last_result="台股 EPS forecast 維護失敗：%s" % str(exc)[:100],
            )
        time.sleep(TW_EPS_FORECAST_RETRY_HOURS * 3600)


def get_stock_detail(code):
    """以現有 day_*.json 組裝個股頁；使用者請求期間不連外。"""
    requested_code = str(code or "").strip()
    stocks = get_top_stocks(300)
    info = {}
    for i, r in enumerate(stocks):
        stock_code, name, _cap, industry, name_en = _stock_parts(r)
        info[stock_code] = {"rank": i + 1, "name": name, "name_en": name_en,
                            "industry": industry}
    if requested_code not in info:
        return None
    codes = set(info)
    values = {c: {} for c in codes}
    for fn in sorted(f for f in os.listdir(CACHE_DIR)
                     if f.startswith("day_") and f.endswith(".json"))[-260:]:
        payload = _load_cache(fn, None) or {}
        closes = payload.get("closes") or {}
        if not closes:
            continue
        day = pd.Timestamp(fn[4:12])
        for c, price in closes.items():
            if c in codes and price is not None:
                values[c][day] = float(price)
    hist = {c: adjust_close_series(pd.Series(v, dtype=float).sort_index(), c)
            for c, v in values.items() if v}
    s = hist.get(requested_code)
    if s is None or len(s) < 61:
        # 上櫃股的歷史收盤多由個股長期快取補齊；篩選器會使用這份資料，
        # 個股頁也必須走同一路徑，否則篩選結果點進去會回 404。
        s, _fetched = _price_history_backfill(
            requested_code, 260, True, day_points=values.get(requested_code))
        if s is None or len(s) < 61:
            return None
        hist[requested_code] = s

    periods = (20, 60, 120, 250)
    returns = {}
    rs = {}
    for p in periods:
        if len(s) > p:
            returns[str(p)] = round((float(s.iloc[-1]) / float(s.iloc[-p - 1]) - 1) * 100, 2)
        universe_returns = {c: (float(x.iloc[-1]) / float(x.iloc[-p - 1]) - 1) * 100
                            for c, x in hist.items() if len(x) > p}
        if requested_code in universe_returns:
            ranks = pd.Series(universe_returns).rank(method="average")
            n = len(ranks)
            rs[str(p)] = int(round(99 if n == 1 else
                              1 + (float(ranks.loc[requested_code]) - 1) / (n - 1) * 98))
    mas = {str(p): round(float(s.tail(p).mean()), 2) for p in (5, 10, 20, 60, 120) if len(s) >= p}
    m = {int(k): v for k, v in mas.items() if int(k) <= 60}
    trend = _align_label_from_values(m) if len(m) == 4 else "—"
    daily = s.pct_change().dropna().tail(130)
    vol = round(float(daily.std()) * math.sqrt(TRADING_DAYS) * 100, 1) if len(daily) >= 30 else None
    meta = info[requested_code]
    peers = []
    for c, x in hist.items():
        if c == requested_code or info[c]["industry"] != meta["industry"] or len(x) <= 60:
            continue
        r60 = (float(x.iloc[-1]) / float(x.iloc[-61]) - 1) * 100
        peers.append({"code": c, "name": info[c]["name"],
                      "name_en": info[c].get("name_en", info[c]["name"]),
                      "ret60": round(r60, 2)})
    peers.sort(key=lambda x: -x["ret60"])
    valuation = (_load_cache("valuation.json", None) or {}).get(requested_code, {})
    revenue = (_load_cache("revenue_v1.json", None) or {}).get(requested_code, {})
    eps = _load_cache("eps_v3.json", None) or {}
    industry = next((r for r in (get_industry_analysis().get("industries") or [])
                     if r["name"] == meta["industry"]), None)
    chart = [[d.strftime("%Y-%m-%d"), round(float(v), 2)] for d, v in s.tail(250).items()]
    # 第三欄：當日成交張數；第四欄：開盤價（只讀檔；尚未預抓的日期為 None）。
    # 收盤是還原價，開盤用同一天的「還原收盤÷原始收盤」換算，K 棒才不會在除權息日跳格。
    chart_dates = [row[0] for row in chart]
    lots = get_volume_series(requested_code, chart_dates)
    opens = get_open_series(requested_code, chart_dates)
    raw_close = values.get(requested_code) or {}
    for row in chart:
        row.append(lots.get(row[0]))
        o, rc = opens.get(row[0]), raw_close.get(pd.Timestamp(row[0]))
        row.append(round(o * row[1] / rc, 2) if o and rc else (o if o and not rc else None))
    from stock_outlook import get_outlook, render_outlook
    outlook = get_outlook("tw", requested_code, stocks=stocks)
    return {"outlook_html": render_outlook(outlook, "tw"),
            "code": requested_code, **meta, "as_of": s.index[-1].strftime("%Y-%m-%d"),
            "close": round(float(s.iloc[-1]), 2), "returns": returns, "rs": rs,
            "mas": mas, "trend": trend, "volatility": vol, "chart": chart,
            "price_basis": "adjusted_close",
            "industry_stats": industry, "peers": peers[:8],
            "fundamentals": {"per": valuation.get("per"), "yield": valuation.get("yield"),
                             "revenue_m": revenue.get("m"), "revenue_acc": revenue.get("acc"),
                             "eps_half": eps.get(requested_code), "eps_label": eps.get("__label__", ""),
                             "reported_eps": _reported_eps.read(_prophet_sys.modules[__name__], requested_code)}}


def run_baro(job_id, params):
    """選單二：大盤晴雨表"""
    job = JOBS[job_id]
    try:
        job["status"] = "取得加權指數歷史資料..."
        taiex = get_taiex_history()
        if len(taiex) < 65:
            raise RuntimeError("加權指數資料不足，請稍後重試")
        close = float(taiex.iloc[-1])
        date = taiex.index[-1].strftime("%Y/%m/%d")

        # --- 觀點一：技術面多方 ---
        job["status"] = "取得融資餘額資料..."
        margin_view = None
        try:
            margin = get_margin_history()
            if len(margin):
                cur = float(margin.iloc[-1])
                hi = float(margin.max())
                pct = cur / hi * 100
                margin_view = {
                    "current": round(cur),
                    "date": margin.index[-1].strftime("%Y/%m/%d"),
                    "high": round(hi),
                    "high_date": margin.idxmax().strftime("%Y/%m/%d"),
                    "pct_of_high": round(pct, 1),
                    "level": ("high" if pct >= MARGIN_TOP_PCT else
                              "washed" if pct <= MARGIN_LOW_PCT else "normal"),
                    "top_pct": MARGIN_TOP_PCT,
                    "low_pct": MARGIN_LOW_PCT,
                }
                margin3 = _margin_three_year_payload(margin)
                if margin3:
                    margin_view["three_year"] = margin3
                five = _margin_five_year_payload(margin)
                if five:
                    stats5 = five.get("stats") or {}
                    lo5, hi5 = stats5.get("low"), stats5.get("high")
                    range_pos = ((cur - lo5) / (hi5 - lo5) * 100
                                 if lo5 is not None and hi5 is not None and hi5 > lo5
                                 else 50.0)
                    margin_view["five_year"] = {
                        **stats5,
                        "window_start": five.get("window_start"),
                        "as_of": five.get("as_of"),
                        "count": five.get("count"),
                        "range_position_pct": round(max(0, min(100, range_pos)), 1),
                    }
        except Exception:
            pass
        try:
            mm = get_margin_maintenance()
            if mm and margin_view is not None:
                margin_view["maint"] = mm["ratio"]
                margin_view["maint_date"] = mm["date"]
        except Exception:
            pass

        mas = {p: float(taiex.rolling(p).mean().iloc[-1])
               for p in (5, 10, 20, 60, 120) if len(taiex) >= p}
        _regime, analysis, conclusion = _ma_regime(mas)

        # 觀點三：近三年加權指數以期間收盤中位數為 0%。
        # 這是價格相對位置，不是從第一天開始計算的報酬率。
        market = taiex.dropna().tail(252 * 3)
        market_median = float(market.median()) if len(market) else None
        market_series = (
            [[d.strftime("%Y-%m-%d"), round(float(v), 2),
              round((float(v) / market_median - 1) * 100, 2)]
             for d, v in market.items()]
            if market_median else [])

        # --- 觀點二：危機入市 ---
        CRISIS_ADVICE = {
            120: ("初步符合危機入市情況", "可以計畫建倉"),
            240: ("符合危機入市情況", "可以建倉 2~3 成資金"),
            480: ("符合危機入市情況", "可以建倉 4~6 成資金"),
        }
        crisis, advices = [], []
        for period, label in [(120, "半年線"), (240, "年線"), (480, "2年線")]:
            if len(taiex) >= period:
                ma = float(taiex.rolling(period).mean().iloc[-1])
                dist = (close - ma) / ma * 100
                hit = abs(dist) <= 2
                crisis.append({"label": label, "period": period,
                               "ma": round(ma), "dist": round(dist, 2),
                               "hit": hit})
                if hit:
                    a1, a2 = CRISIS_ADVICE[period]
                    advices.append({"label": label,
                                    "text": f"目前大盤價格已至{label} ±2% 範圍",
                                    "level": a1, "action": a2})
            else:
                crisis.append({"label": label, "period": period,
                               "ma": None, "dist": None, "hit": False})

        job.update(status="done", close=round(close), date=date,
                   margin=margin_view,
                   mas={str(k): round(v) for k, v in mas.items()},
                   analysis=analysis, conclusion=conclusion,
                   crisis=crisis, advices=advices,
                   market_series=market_series,
                   market_median=round(market_median, 2) if market_median else None,
                   market_high=round(float(market.max()), 2) if len(market) else None,
                   market_low=round(float(market.min()), 2) if len(market) else None,
                   market_span_years=3,
                   breadth=get_ma_breadth())      # ⚠️ 只讀快取，見 _compute_ma_breadth
    except Exception as e:
        job.update(status="error", error=str(e))


def run_pullback(job_id, params):
    """選單三：飆股拉回找買點（收盤回到指定均線 ±3%）"""
    job = JOBS[job_id]
    try:
        n = 150 if params["universe"] == "150" else 300
        ma_p = int(params["ma"])
        job["status"] = f"取得市值前{n}大股票清單..."
        stocks = get_top_stocks(n)
        info = {}
        for i, row in enumerate(stocks):
            c, nm, cap = row[0], row[1], row[2]
            ind = row[3] if len(row) > 3 else "-"
            info[c] = (i + 1, nm, cap, ind)

        job["status"] = ("整理歷史股價中：首次使用需向證交所逐日下載約130個交易日的"
                         "全市場收盤價（官方API有頻率限制，約需3分鐘）；"
                         "之後會使用快取，只需數秒...")

        def cb(msg, pct=None):
            job["status"] = msg
            job["progress"] = pct
        history = get_price_history(list(info), status_cb=cb)

        align = params.get("align", "none")
        job["progress"] = None
        job["status"] = "篩選中..."
        results = []
        for code, close in history.items():
            if len(close) < 65:
                continue
            m = {p: float(close.rolling(p).mean().iloc[-1])
                 for p in (5, 10, 20, 60)}
            if any(math.isnan(v) for v in m.values()):
                continue
            # 均線排列條件
            if align == "bull" and not (m[5] > m[10] > m[20] > m[60]):
                continue
            if align == "bear" and not (m[5] < m[10] < m[20] < m[60]):
                continue
            if align == "tangle":
                vals = list(m.values())
                if (max(vals) - min(vals)) / min(vals) > 0.05:
                    continue
            ma = m[ma_p]
            if ma == 0:
                continue
            c = float(close.iloc[-1])
            dist = (c - ma) / ma * 100
            if abs(dist) <= 3:
                rank, name, cap, ind = info[code]
                results.append({"rank": rank, "code": code, "name": name,
                                "industry": ind, "cap": round(cap, 0),
                                "close": round(c, 2), "ma": round(ma, 2),
                                "dist": round(dist, 2),
                                "ret20": round((c / float(close.iloc[-21]) - 1) * 100, 2),
                                "ret60": round((c / float(close.iloc[-61]) - 1) * 100, 2),
                                "align": _align_label_from_values(m)})
        results.sort(key=lambda x: x["rank"])

        if params.get("structure_history"):
            structures = get_breakout_structures([r["code"] for r in results],
                                                  status_cb=cb)
            for r in results:
                r["structure"] = structures.get(r["code"], {})

        # 判斷命中股票是否創新高（半年/1年/3年/5年/歷史）
        try:
            labels = get_new_high_labels([r["code"] for r in results], status_cb=cb)
        except Exception:
            labels = {}
        for r in results:
            r["highlabel"] = labels.get(r["code"], "")

        if params.get("valuation"):
            try:
                val = get_valuation()
            except Exception:
                val = {}
            for r in results:
                v = val.get(r["code"], {})
                r["per"] = v.get("per")
                r["yield"] = v.get("yield")

        # 月營收年增率（本月／年度至今累計）
        try:
            rev = get_revenue_yoy()
        except Exception:
            rev = {}
        for r in results:
            v = rev.get(r["code"], {})
            r["rev_m"] = v.get("m")
            r["rev_acc"] = v.get("acc")

        if params.get("eps_halves"):
            try:
                half = get_eps_half_history([r["code"] for r in results], status_cb=cb)
            except Exception:
                half = {"periods": [], "values": {}}
            job["eps_half_periods"] = half.get("periods", [])
            for r in results:
                r["eps_halves"] = half.get("values", {}).get(r["code"], [])

        results, qmeta = attach_quotes(results)   # 同上：篩選算完才附加

        job["progress"] = None
        _stamp_name_en_tree(results)
        job.update(status="done", results=results, data_date=_history_last_date(history),
                   quote=qmeta, scanned=len(history), universe=n, ma=ma_p,
                   price_basis="adjusted_close")
    except Exception as e:
        job.update(status="error", error=str(e))


LEV_CODE = "00631L"
LEV_NAME = "元大台灣50正2"
# ⚠️⚠️ **分割／反分割表：日後再有分割一定要加進來。**
#   不加的話那個月會出現 −95% 的假崩盤，而且**不會報錯**，只會安靜地畫錯。
#   格式：分割日（含當日起為新價） -> 換股比例（舊價要除以它）
LEV_SPLITS = {"2026-03-31": 22.0}


def _lev_fetch_months(months=24):
    """⚠️⚠️ **只給背景預抓呼叫，絕對不要放在網頁請求裡。**

    第一版把這 28 次證交所請求直接放在 `/api/leverage` 中，線上回 **500**：
    證交所對 Render 機房 IP 可能拖很久甚至掛住，28 次逾時累加下來
    請求被 proxy 砍掉，**回應不是 JSON，所以連錯誤訊息都是空的**。

    📌 這正是 5.4 那條「首頁只讀快取、絕不連網」的同一個道理 ——
    **任何會打外部 API 的東西都不該掛在使用者的請求上。**

    已結束的月份資料不會再變 → 永久快取；只有當月會重抓。
    """
    dt = _tpe_now()
    cur_ym = dt.strftime("%Y%m")
    fetched = 0
    for _ in range(months + 4):
        ym = dt.strftime("%Y%m")
        name = "lev_%s_%s.json" % (LEV_CODE, ym)
        if _load_cache(name, None if ym != cur_ym else 6) is None:
            try:
                if fetched:
                    time.sleep(0.7)      # ⚠️ 證交所會對短時間大量月查詢回空白頁
                fetched += 1
                r = requests.get("https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY",
                                 params={"date": ym + "01", "stockNo": LEV_CODE,
                                         "response": "json"},
                                 headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
                payload = r.json()
                if payload.get("stat") == "OK" and payload.get("data"):
                    _save_cache(name, payload)
            except Exception:
                pass
        dt = (dt.replace(day=1) - timedelta(days=1))
    _clear_cache("leverage_monthly_v2.json")   # 逼下次重算
    return fetched


def get_leverage_monthly(months=24):
    """00631L 與加權指數的逐月報酬（近 N 個月）。

    ⚠️ **正2 追蹤的是臺灣50指數的單日正向兩倍，不是加權指數兩倍**，成分也不同。
    表中的「實際倍數」本來就不會等於 2，這不是資料錯誤。

    📌 累積倍數不等於 2 的真正原因是**路徑依賴**：每日再平衡之下，
    趨勢順的時候大於 2、來回震盪的時候小於 2。
    """
    cached = _load_cache("leverage_monthly_v2.json", 12)   # ⚠️ v2: 新增 years 年度分組
    if cached is not None:
        return cached

    # --- 00631L 逐日收盤 ---
    # ⚠️⚠️ **每個月一個永久快取檔，只補「還沒抓過」的月份。**
    #   ① 已結束的月份資料不會再變 → 永久快取（同 day_*.json 的做法）。
    #   ② 證交所會對「短時間大量月查詢」暫時回空白頁 ——
    #      我第一版連打 28 次、中間沒有 sleep，結果整批拿到空的、頁面一片空白。
    #      現在冷啟動時每次請求間隔 0.7 秒（同歷史回測腳本的限速）。
    #   ③ 只有**當月**會重抓（它還在變），其餘命中快取，所以平時幾乎不連網。
    # ⚠️ **只讀快取，不連網。** 抓取是 `_lev_fetch_months()` 的事（背景預抓呼叫）。
    closes = {}
    dt = _tpe_now()
    for _ in range(months + 4):
        ym = dt.strftime("%Y%m")
        payload = _load_cache("lev_%s_%s.json" % (LEV_CODE, ym), None)
        if payload and payload.get("stat") == "OK":
            f = payload.get("fields", [])
            try:
                di, ci = f.index("日期"), f.index("收盤價")
            except ValueError:
                di = ci = None
            if di is not None:
                for row in payload.get("data", []):
                    try:
                        y, m, d = row[di].split("/")
                        closes["%04d-%02d-%02d" % (int(y) + 1911, int(m), int(d))] = \
                            float(row[ci].replace(",", ""))
                    except (ValueError, IndexError):
                        continue
        dt = (dt.replace(day=1) - timedelta(days=1))
    if not closes:
        return {}

    # --- 分割還原：分割日之前的價格全部除以比例 ---
    for sd, ratio in LEV_SPLITS.items():
        for d in list(closes):
            if d < sd:
                closes[d] /= ratio

    s = pd.Series(closes, dtype=float).sort_index()
    s.index = pd.to_datetime(s.index)
    try:
        idx = get_taiex_history()
        idx.index = pd.to_datetime(idx.index)
    except Exception:
        return {}

    end = min(s.index.max(), idx.index.max())
    me = s.loc[:end].resample("ME").last().dropna()
    mi = idx.loc[:end].resample("ME").last().dropna()
    df = pd.DataFrame({"etf": me, "idx": mi}).dropna().tail(months + 1)
    df["er"] = df.etf.pct_change()
    df["ir"] = df.idx.pct_change()
    df = df.dropna()
    if df.empty:
        return {}

    # ⚠️ 最後一個月幾乎一定沒過完 —— 半個月的報酬跟整月放在同一欄最容易被誤讀。
    last_full = df.index[-1] <= pd.Timestamp(end)
    rows = [{"m": d.strftime("%Y-%m"), "etf": round(r.er * 100, 2),
             "idx": round(r.ir * 100, 2),
             "ratio": (round(r.er / r.ir, 2) if abs(r.ir) > 0.002 else None),
             "partial": (not last_full) and d == df.index[-1]}
            for d, r in df.iterrows()]

    # ---- 按年度分組：每年一個彙總，月份收在底下 ----
    # ⚠️ 年度彙總只用**完整月份**算。把未完月混進年度報酬，
    #    會讓「今年到目前為止」看起來像一個完整年度，是最容易誤讀的呈現。
    years = []
    for y, g in df.groupby(df.index.year):
        gm = [r for r in rows if r["m"].startswith(str(y))]
        gf = g[[not ((not last_full) and d == df.index[-1]) for d in g.index]]
        ye = float((1 + gf.er).prod() - 1) if len(gf) else None
        yi = float((1 + gf.ir).prod() - 1) if len(gf) else None
        years.append({
            "y": int(y), "months": gm,
            "etf": round(ye * 100, 2) if ye is not None else None,
            "idx": round(yi * 100, 2) if yi is not None else None,
            "ratio": (round(ye / yi, 2) if (ye is not None and yi and abs(yi) > 0.002) else None),
            "n": int(len(gf)),
            # 不足 12 個完整月 → 標成「未完整年度」，不要跟完整年度直接比
            "partial": int(len(gf)) < 12,
        })
    years.reverse()          # 最新年度排最前面
    full = df.iloc[:-1] if not last_full else df
    ce = float((1 + full.er).prod() - 1)
    ci = float((1 + full.ir).prod() - 1)
    out = {"rows": rows, "years": years, "code": LEV_CODE, "name": LEV_NAME,
           "data_date": end.strftime("%Y-%m-%d"),
           "cum_etf": round(ce * 100, 1), "cum_idx": round(ci * 100, 1),
           "cum_ratio": round(ce / ci, 2) if ci else None,
           "up": int((full.er > 0).sum()), "down": int((full.er <= 0).sum()),
           "best": round(float(full.er.max()) * 100, 2),
           "worst": round(float(full.er.min()) * 100, 2),
           "vol_etf": round(float(full.er.std()) * 100, 2),
           "vol_idx": round(float(full.ir.std()) * 100, 2),
           "months": int(len(full))}
    _save_cache("leverage_monthly_v2.json", out)
    return out


def run_pro_new_high(job_id, params):
    """付費區試作：市值前 300 大，只用「是否創新高」這一個條件篩選。"""
    job = JOBS[job_id]
    try:
        days = int((params or {}).get("days", 1))
        if days not in (1, 3, 5):
            raise ValueError("篩選日數只支援近一日、近三日或近五日")
        job["status"] = "取得市值前300大股票清單..."
        stocks = get_top_stocks(300)
        info = {}
        for i, row in enumerate(stocks):
            code, name = row[0], row[1]
            industry = row[3] if len(row) > 3 else "-"
            info[code] = {"rank": i + 1, "code": code, "name": name,
                          "industry": industry}

        def cb(msg, pct=None):
            job["status"], job["progress"] = msg, pct

        if days == 1:
            labels = {code: {"label": label, "date": _cache_last_date("taiex.json")}
                      for code, label in get_new_high_labels(list(info), status_cb=cb).items()
                      if code in info}
        else:
            labels = get_recent_new_high_labels(list(info), days, status_cb=cb)
        order = {"歷史新高": 5, "5年新高": 4, "3年新高": 3,
                 "1年新高": 2, "半年新高": 1}
        rows = []
        for code, row in info.items():
            event = labels.get(code) or {}
            label = event.get("label", "")
            if label:
                rows.append(dict(row, highlabel=label, hit_date=event.get("date", "")))
        rows.sort(key=lambda r: (-order.get(r["highlabel"], 0), r["rank"]))
        _stamp_name_en_tree(rows)
        job.update(status="done", progress=None, results=rows, scanned=len(info), days=days,
                   data_date=_cache_last_date("taiex.json").replace("-", "/"),
                   price_basis="adjusted_close")
    except Exception as e:
        job.update(status="error", error=str(e))


# ---------------------------------------------------------------- 均線扣抵法
#
# 「扣抵」是移動平均的算術性質，不是預測：
#   明日 MA = 今日 MA + (明日收盤 − 扣抵值) / N
#   扣抵值 = N 天前的那一筆收盤（明天會被移出視窗的那個數字）
#
# 所以**扣抵值比現價低 → 均線必定上揚**，跟明天漲不漲沒有關係。
# 這一頁在回答的是：「照這樣走下去，季線／半年線要幾個交易日才會追上這個價位？」
# 用途是估「**還有多少時間可以整理**」—— 均線追上來之後，
# 原本的支撐位置就到了價格附近，行情要嘛選邊、要嘛支撐失效。
#
# ⚠️⚠️ **這是算術外推，不是預測。** 它假設未來每天的收盤是一個固定值（或固定斜率），
#    真實市場不會這樣走。畫面上一定要講清楚，否則使用者會把天數當成「保證還有幾天」。
DEDUCT_MAS = (60, 120)          # 季線、半年線
# ⚠️⚠️ **這個值必須 >= 最長的均線天數。**
#    盤整情境下，N 日均線要「整個視窗都換成目標價」才會等於目標價 —— 也就是**剛好 N 天**。
#    往後推的天數若小於 N，那條均線的「盤整」那一列就會**永遠顯示「超過 N 個交易日」**，
#    而正確答案其實算得出來。使用者會以為那條線追不上，實際上只是我們沒算完。
#    （目前 120 == max(60,120) 剛好滿足；日後加更長的均線一定要一起調。）
DEDUCT_MAX_DAYS = max(DEDUCT_MAS)
def _ma_deduction(closes, target, days_ahead=DEDUCT_MAX_DAYS, periods=DEDUCT_MAS):
    """均線扣抵試算。

    closes：由舊到新的收盤價串列（至少要有 max(periods) 筆）
    target：要追上的價位（通常是現價，可自訂）
    未來價格固定在 target，只估算盤整時均線追上所需時間。

    回傳每條均線的：現值、明日扣抵值、方向、追上目標所需交易日、以及路徑。

    ⚠️ **「追上」要分兩個方向講清楚**：
       均線在價格下方時，是均線往上追價格（常見的多頭整理）；
       均線在價格上方時，是均線往下貼近價格（跌破後的反彈壓力）。
       兩者的意義完全相反，不能只回一個天數就算了。
    """
    out = {}
    for n in periods:
        if len(closes) < n:
            out[str(n)] = {"period": n, "ma": None, "error": "not_enough"}
            continue
        window = [float(x) for x in closes[-n:]]
        ma_now = sum(window) / n
        # 明天會被移出視窗的那一筆（今天的視窗最前面那個）
        deduct_next = window[0]
        below = ma_now < target
        price = float(target)
        w = list(window)
        days, path, crossed = 0, [], None
        # ⚠️ 均線**現在就已經在目標價上**（或剛好等於）→ 天數是 0，不是 1。
        #    這不是吹毛求疵：使用者看到「1 個交易日」會以為還有一天可以整理，
        #    實際上均線已經貼上來了。邊界要講對。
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
            # 扣抵值低於目標價 → 這一筆被換掉之後均線會往上
            "rising": deduct_next < target,
            "side": "below" if below else "above",
            "days": crossed,
            "days_scanned": days,
            "path": path,
        }
    return out


def _deduction_index_backtest(rows, short_ma=60, long_ma=120, years=10):
    """多頭首次回到半年線附近後的逐日事件回測；訊號當下不使用未來資料。"""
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

    short_values, long_values = rolling_ma(short_ma), rolling_ma(long_ma)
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
                if (future >= index + 3 and all(
                        closes[pos] <= long_values[pos] * 0.95
                        for pos in (future - 2, future - 1, future))):
                    half_break = future
                    break

            def event_value(position):
                if position is None:
                    return {"date": None, "sessions": None, "months": None}
                return {"date": dates[position].isoformat(),
                        "sessions": position - index,
                        "months": round((dates[position] - dates[index]).days / 30.44, 1)}

            events.append({"signal_date": dates[index].isoformat(),
                           "followup_sessions": len(closes) - 1 - index,
                           "half_break": event_value(half_break)})
            # 不跳過整段九個月觀察期。若期間內重新累積 20 個交易日的多頭確認，
            # 後續再次回到半年線附近應是新的可追蹤事件；舊寫法直接跳到觀察期
            # 結尾，會漏掉 2021-07-26 訊號及其後 2022-04-27 的有效跌破。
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
            "half_median_months": median([event["half_break"]["months"] for event in events
                                          if event["half_break"]["months"] is not None])}


def run_pro_rs(job_id, params):
    """付費區試作：市值前 300 大依指定期間價格報酬做 RS 百分位排名。"""
    job = JOBS[job_id]
    try:
        period = int((params or {}).get("period", 60))
        threshold = int((params or {}).get("threshold", 90))
        if period not in (20, 60, 120, 250):
            raise ValueError("RS 期間只支援 20、60、120 或 250 日")
        if threshold not in (80, 90, 95):
            raise ValueError("RS 門檻只支援 80、90 或 95")

        job["status"] = "取得市值前300大股票清單..."
        stocks = get_top_stocks(300)
        info = {row[0]: {"rank": i + 1, "code": row[0], "name": row[1],
                         "industry": row[3] if len(row) > 3 else "-"}
                for i, row in enumerate(stocks)}

        def cb(msg, pct=None):
            job["status"], job["progress"] = msg, pct

        # 計算 N 日報酬需要 N+1 個收盤；短中期沿用既有 130 日快取。
        history = get_price_history(list(info), status_cb=cb,
                                    sessions=max(130, period + 1))
        returns = {}
        for code, s in history.items():
            if len(s) >= period + 1:
                base, close = float(s.iloc[-period - 1]), float(s.iloc[-1])
                if base > 0:
                    returns[code] = (close / base - 1) * 100
        if not returns:
            raise RuntimeError("沒有足夠股價資料可計算 RS")

        values = pd.Series(returns)
        ranks = values.rank(method="average", ascending=True)
        total = len(values)
        if total == 1:
            scores = pd.Series({values.index[0]: 99})
        else:
            # 最弱 1、最強 99；代表在同一批可計算股票中的價格強度百分位。
            scores = (1 + (ranks - 1) / (total - 1) * 98).round().clip(1, 99)

        rows = []
        for code, ret in returns.items():
            score = int(scores.loc[code])
            if score < threshold or (threshold == 80 and score == 80):
                continue
            s = history[code]
            rows.append(dict(info[code], rs=score, gain=round(float(ret), 1),
                             close=round(float(s.iloc[-1]), 2)))
        rows.sort(key=lambda r: (-r["rs"], r["rank"]))
        if (params or {}).get("structure_history"):
            structures = get_breakout_structures(
                [r["code"] for r in rows], status_cb=cb)
            for row in rows:
                row["structure"] = structures.get(row["code"], {})
        _stamp_name_en_tree(rows)
        job.update(status="done", progress=None, results=rows, scanned=len(returns),
                   universe=len(info), period=period, threshold=threshold,
                   data_date=_history_last_date(history), method="price_percentile",
                   price_basis="adjusted_close")
    except Exception as e:
        job.update(status="error", error=str(e))


# ---------------------------------------------------------------- 跑贏大盤
#
# 市值前 300 大近 5／10／20／60 個交易日報酬，與加權指數同一段交易日比較。
# 一次算完四個期間，前端切換期間不必重跑；結果依資料日快取，
# 同一個收盤日的第二位訪客直接讀快取。
#
# ⚠️ 個股用還原收盤（含息），加權指數是價格指數（不含息）。除息旺季時，
#    「跑贏」有一小部分來自配息，頁面上要講清楚。
# ⚠️ 指數與個股的最後交易日必須相同，否則比較期間錯位；不同時不判定勝負。
OUTPERFORM_PERIODS = (5, 10, 20, 60)
OUTPERFORM_CACHE = "outperform_v2.json"   # v2：縫入上櫃最新收盤


def _taiex_aligned_return(as_of, period):
    """(報酬 %, 指數最後日)；指數最後日必須等於 as_of 才有意義。"""
    try:
        taiex = get_taiex_history()
        taiex = taiex[taiex.index <= pd.Timestamp(as_of)].dropna()
        if len(taiex) < period + 1 or float(taiex.iloc[-period - 1]) <= 0:
            return None, None
        last = taiex.index[-1].strftime("%Y-%m-%d")
        return (float(taiex.iloc[-1]) / float(taiex.iloc[-period - 1]) - 1) * 100, last
    except Exception:
        return None, None


def build_outperform(status_cb=None):
    """計算市值前 300 大各期間報酬與相對加權指數的超額報酬。"""
    stocks = get_top_stocks(300)
    info = {row[0]: {"rank": i + 1, "code": row[0], "name": row[1],
                     "industry": row[3] if len(row) > 3 else "-"}
            for i, row in enumerate(stocks)}
    history = get_price_history(list(info), status_cb=status_cb, sessions=130)
    # ⚠️ 上櫃日檔多半只有歷史長檔，最後一天會比上市少一天；不縫進上櫃最新收盤，
    #    約 50 檔上櫃全被當成「資料未更新」，分母只剩上市約 250 檔（同首頁上漲家數）。
    history = _stitch_latest_otc_closes(history, list(info))
    # 比較日取「至少 80% 股票都有收盤」的最新日期（同首頁），
    # 避免上櫃快照或部分快取先更新時，把多數股票誤判成過期。
    coverage = {}
    for s in history.values():
        if s is None:
            continue
        for d in s.dropna().index:
            coverage[d] = coverage.get(d, 0) + 1
    need = max(1, int(len(history) * 0.8))
    covered = [d for d, n in coverage.items() if n >= need]
    last_ts = max(covered) if covered else (max(coverage) if coverage else None)
    if last_ts is None:
        raise RuntimeError("沒有足夠股價資料可比較大盤")
    last_ts = pd.Timestamp(last_ts).normalize()
    data_date = last_ts.strftime("%Y-%m-%d")

    benches = {}
    for p in OUTPERFORM_PERIODS:
        pct, idx_last = _taiex_aligned_return(data_date, p)
        benches[p] = pct if idx_last == data_date else None

    rows, stale = [], 0
    for code, meta in info.items():
        s = history.get(code)
        if s is not None:
            s = s.dropna().copy()
            s.index = _naive_session_index(s.index)
            s = s[s.index <= last_ts]
        if s is None or not len(s):
            stale += 1
            continue
        if s.index[-1] != last_ts:          # 停牌或資料未更新，不拿舊收盤比
            stale += 1
            continue
        returns, excess = {}, {}
        for p in OUTPERFORM_PERIODS:
            if len(s) >= p + 1 and float(s.iloc[-p - 1]) > 0:
                ret = (float(s.iloc[-1]) / float(s.iloc[-p - 1]) - 1) * 100
                returns[str(p)] = round(ret, 2)
                if benches[p] is not None:
                    excess[str(p)] = round(ret - benches[p], 2)
        if not returns:
            continue
        rows.append(dict(meta, close=round(float(s.iloc[-1]), 2),
                         returns=returns, excess=excess))
    _stamp_name_en_tree(rows)

    summary = {}
    for p in OUTPERFORM_PERIODS:
        k = str(p)
        sample = [r for r in rows if k in r["excess"]]
        summary[k] = {"benchmark": None if benches[p] is None else round(benches[p], 2),
                      "total": len(sample),
                      "beat": sum(1 for r in sample if r["excess"][k] > 0)}
    return {"as_of": data_date, "universe": len(info), "stale": stale,
            "periods": list(OUTPERFORM_PERIODS), "benchmark": "TAIEX",
            "summary": summary, "rows": rows, "price_basis": "adjusted_close"}


def run_outperform(job_id, params):
    job = JOBS[job_id]
    try:
        cached = _load_cache(OUTPERFORM_CACHE, None) or {}
        target = _home_screen_target_date()
        if (cached.get("rows") and target and str(cached.get("as_of") or "") >= target
                and not (params or {}).get("force")):
            job.update(cached, status="done", progress=None)
            return

        def cb(msg, pct=None):
            job["status"], job["progress"] = msg, pct

        job["status"] = "取得市值前300大股票清單..."
        payload = build_outperform(status_cb=cb)
        _save_cache(OUTPERFORM_CACHE, payload)
        job.update(payload, status="done", progress=None)
    except Exception as e:
        job.update(status="error", error=str(e))


# ---------------------------------------------------------------- CAN SLIM
#
# 威廉・歐尼爾（William O'Neil）的 CAN SLIM 成長股選股法，台股改編版。
# 股票池同其他選股頁：當前市值前 300 大上市＋上櫃普通股。
#
#   C  最近一季單季 EPS 年增 ≥ 18%（去年同季 EPS 必須 > 0，轉盈不算成長率）
#   A  年度 EPS 三年複合成長 ≥ 15%，且近 3 個月月營收年增平均 ≥ 20%
#   N  收盤距 240 日最高收盤 10% 以內（接近一年新高）
#   S  20 日平均成交量 ≥ 500 張（台股以量能代替歐尼爾的「流通股數少」）
#   L  120 日漲幅 > 0 且贏過加權指數同期漲幅（代替 IBD RS Rating）
#   I  法人持股：台股欄位與美股不同，本版不納入
#   M  加權指數收盤站上 60 日均線（大盤濾網，市場層級）
#
# ⚠️⚠️ **漏斗順序是效能設計，不要改成逐檔全抓。**
#    價格、EPS、月營收都是「一次抓全市場」的批次資料；只有成交量要逐檔打
#    證交所個股月報，所以只替「C／A／N／L 最多差一項」的候選股抓量。
#
# ⚠️ EPS 來自 MOPS 綜合損益表彙總（ajax_t163sb04），欄位是**累計**基本每股盈餘：
#    單季 = 本季累計 − 上季累計（Q1 直接用）。全年 = Q4 累計。
#    每一季的全市場結果各存一份快取；財報申報期內每天重抓一次，
#    申報期過後就不再變動，永久沿用。

CANSLIM_CACHE = "canslim_v3.json"   # v3: 結果附入場／出場日期
CANSLIM_CACHE_HOURS = 6
CANSLIM_RULES = {
    "c_eps_q_yoy": 18.0,     # C：單季 EPS 年增 %
    "a_eps_cagr": 15.0,      # A：年度 EPS 三年複合成長 %
    "a_rev_yoy": 20.0,       # A：近 3 月營收年增平均 %
    "n_from_high": 10.0,     # N：距 240 日高點 %
    "n_window": 240,
    "s_min_lots": 500.0,     # S：20 日均量（張）
    "s_window": 20,
    "l_days": 120,           # L：相對大盤的比較期間
    "m_ma": 60,              # M：加權指數均線
    "exit_trail_pct": 6.0,   # 出場：從近 20 日最高收盤回落 %
    "exit_trail_days": 20,
    "exit_fast_ma": 8,
    "exit_slow_ma": 20,
}
CANSLIM_REV_HISTORY = "canslim_revenue_history_v1.json"
CANSLIM_REV_KEEP = 6
# 各季財報申報截止日（月, 日）；Q4 是隔年 3/31。過了截止日再 30 天就視為定案。
_MOPS_SEASON_DEADLINE = {1: (5, 15), 2: (8, 14), 3: (11, 14), 4: (3, 31)}


def _mops_season_final(roc_year, season, now=None):
    now = now or _tpe_now()
    month, day = _MOPS_SEASON_DEADLINE[season]
    year = roc_year + 1911 + (1 if season == 4 else 0)
    deadline = datetime(year, month, day)
    return now.replace(tzinfo=None) >= deadline + timedelta(days=30)


def _mops_season_available(roc_year, season, now=None):
    """該季財報是否可能已開始公布（季末之後才會有人申報）。"""
    now = (now or _tpe_now()).replace(tzinfo=None)
    year = roc_year + 1911
    end_month = season * 3
    if end_month == 12:
        return now >= datetime(year + 1, 1, 1)
    return now >= datetime(year, end_month + 1, 1)


CANSLIM_MOPS_TIMEOUT = 15            # 秒；MOPS 擋 IP 時常常整整卡滿逾時
CANSLIM_MOPS_DOWN = "canslim_mops_down_v1.json"
CANSLIM_MOPS_DOWN_HOURS = 6


def _canslim_mops_fetch(roc_year, season, status_cb=None):
    if status_cb:
        status_cb("向 MOPS 抓取 EPS 財報…（民國%d年 Q%d）" % (roc_year, season))
    try:
        return _fetch_mops_eps(roc_year, season, timeout=CANSLIM_MOPS_TIMEOUT) or {}
    except Exception:
        return {}


def _canslim_mops_ok(now=None, status_cb=None, memo=None):
    """MOPS 這次能不能用。

    ⚠️⚠️ **一定要先探測，不能逐季試到底。** MOPS 會依來源 IP 啟用安全阻擋，
       被擋時每一季都要等滿逾時（上市＋上櫃 × 兩個主機），十季就是十幾分鐘，
       頁面會一直停在「向 MOPS 抓取 EPS 財報」。
    探測用一季「必定已公布」的年報；抓不到就判定 MOPS 不可用 6 小時，改走 FinMind。
    季別抓回空集合不能拿來判斷 —— 申報期初本來就還沒有公司公布。
    """
    if memo is not None and "__mops_ok__" in memo:
        return memo["__mops_ok__"]
    ok = True
    if _load_cache(CANSLIM_MOPS_DOWN, CANSLIM_MOPS_DOWN_HOURS) is not None:
        ok = False
    else:
        now = now or _tpe_now()
        roc = now.year - 1911
        probe = (roc - 1, 4) if _mops_season_final(roc - 1, 4, now) else (roc - 2, 4)
        name = "canslim_mops_eps_%d_%d.json" % probe
        if not _load_cache(name, None):
            got = _canslim_mops_fetch(probe[0], probe[1], status_cb)
            if got:
                _save_cache(name, got)
            else:
                ok = False
                _save_cache(CANSLIM_MOPS_DOWN, {"at": _tpe_now().strftime("%Y-%m-%d %H:%M"),
                                                "probe": "%d_%d" % probe})
    if memo is not None:
        memo["__mops_ok__"] = ok
    return ok


def _mops_cum_eps_cached(roc_year, season, status_cb=None, memo=None):
    """全市場某一季的累計基本 EPS ``{code: eps}``，逐季快取。

    MOPS 不可用時只讀既有快取（即使過期），不再連線。
    """
    key = (roc_year, season)
    if memo is not None and key in memo:
        return memo[key]
    out = {}
    if _mops_season_available(roc_year, season):
        name = "canslim_mops_eps_%d_%d.json" % (roc_year, season)
        final = _mops_season_final(roc_year, season)
        cached = _load_cache(name, None if final else 24)
        if cached is not None:
            out = cached
        elif _canslim_mops_ok(status_cb=status_cb, memo=memo):
            out = _canslim_mops_fetch(roc_year, season, status_cb)
            if out:
                _save_cache(name, out)
            else:
                out = _load_cache(name, None) or {}
            time.sleep(1)
        else:
            out = _load_cache(name, None) or {}
    if memo is not None:
        memo[key] = out
    return out


def _canslim_finmind_quarters(code):
    """FinMind 單檔近 5 年單季 EPS ``{(西元年, 季): eps}``，逐檔快取 24 小時。"""
    key = "canslim_fm_eps_%s.json" % code
    cached = _load_cache(key, 24)
    if cached is None:
        now = _tpe_now()
        params = {"dataset": "TaiwanStockFinancialStatements", "data_id": code,
                  "start_date": "%d-01-01" % (now.year - 5),
                  "end_date": now.strftime("%Y-%m-%d")}
        if FINMIND_TOKEN:
            params["token"] = FINMIND_TOKEN
        cached = {}
        try:
            r = requests.get("https://api.finmindtrade.com/api/v4/data",
                             params=params, timeout=20)
            for row in r.json().get("data", []) or []:
                if row.get("type") != "EPS":
                    continue
                dt = str(row.get("date", ""))
                try:
                    cached["%dQ%d" % (int(dt[:4]), (int(dt[5:7]) + 2) // 3)] = float(row["value"])
                except (TypeError, ValueError):
                    continue
        except Exception:
            cached = {}
        if cached:
            _save_cache(key, cached)
    out = {}
    for k, v in (cached or {}).items():
        try:
            out[(int(k[:4]), int(k[5]))] = float(v)
        except (TypeError, ValueError, IndexError):
            continue
    return out


def _canslim_eps_from_quarters(q):
    """由單季 EPS 算出 C（最新一季年增）與 A（年度三年複合成長）。"""
    row = {"q_label": None, "q_eps": None, "q_eps_prev": None, "q_yoy": None,
           "y_label": None, "y_eps": None, "y_eps_base": None, "y_cagr": None}
    if not q:
        return row
    y, s = max(q)
    cur, prev = q[(y, s)], q.get((y - 1, s))
    yoy = _canslim_growth_pct(cur, prev)
    row.update(q_label="%dQ%d" % (y, s), q_eps=round(cur, 2),
               q_eps_prev=None if prev is None else round(prev, 2),
               q_yoy=None if yoy is None else round(yoy, 1))
    full = sorted({yy for yy, _ in q if all((yy, k) in q for k in (1, 2, 3, 4))},
                  reverse=True)
    if full:
        yy = full[0]
        cur_y = sum(q[(yy, k)] for k in (1, 2, 3, 4))
        base = (sum(q[(yy - 3, k)] for k in (1, 2, 3, 4))
                if all((yy - 3, k) in q for k in (1, 2, 3, 4)) else None)
        cagr = None
        if base is not None and base > 0 and cur_y > 0:
            cagr = ((cur_y / base) ** (1 / 3) - 1) * 100
        row.update(y_label="%d vs %d" % (yy, yy - 3), y_eps=round(cur_y, 2),
                   y_eps_base=None if base is None else round(base, 2),
                   y_cagr=None if cagr is None else round(cagr, 1))
    return row


def _canslim_eps_finmind(codes, status_cb=None):
    """MOPS 不可用時逐檔改抓 FinMind；只給可能入選的候選股，數量有限。"""
    out, done, lock = {}, [0], threading.Lock()

    def work(code):
        row = _canslim_eps_from_quarters(_canslim_finmind_quarters(code))
        with lock:
            out[code] = row
            done[0] += 1
            if status_cb and (done[0] % 5 == 0 or done[0] == len(codes)):
                status_cb("MOPS 無回應，改用 FinMind 抓 EPS… %d/%d" % (done[0], len(codes)),
                          int(done[0] / max(1, len(codes)) * 100))

    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(work, list(codes)))
    return out


def _single_quarter_eps(cum, code, roc_year, season):
    cur = (cum(roc_year, season) or {}).get(code)
    if cur is None:
        return None
    if season == 1:
        return cur
    prev = (cum(roc_year, season - 1) or {}).get(code)
    return None if prev is None else cur - prev


def _canslim_growth_pct(cur, prev):
    if cur is None or prev is None or prev <= 0:
        return None
    return (cur / prev - 1) * 100


def get_canslim_eps(codes, status_cb=None, now=None):
    """每檔最近一季單季 EPS 年增與年度 EPS 三年複合成長。

    回傳 ``{code: {"q_label", "q_eps", "q_eps_prev", "q_yoy",
    "y_label", "y_eps", "y_eps_base", "y_cagr"}}``；資料不足的欄位為 None。
    """
    now = now or _tpe_now()
    roc = now.year - 1911
    memo = {}
    if not _canslim_mops_ok(now=now, status_cb=status_cb, memo=memo):
        return _canslim_eps_finmind(codes, status_cb=status_cb)

    def cum(y, s):
        return _mops_cum_eps_cached(y, s, status_cb=status_cb, memo=memo)

    # 由新到舊列出可能已公布的季別；每檔取「自己有申報」的最新一季。
    seasons = [(y, s) for y in (roc, roc - 1, roc - 2) for s in (4, 3, 2, 1)
               if _mops_season_available(y, s, now)][:5]
    years = [y for y in (roc - 1, roc - 2) if _mops_season_available(y, 4, now)]
    out = {}
    for code in codes:
        row = {"q_label": None, "q_eps": None, "q_eps_prev": None, "q_yoy": None,
               "y_label": None, "y_eps": None, "y_eps_base": None, "y_cagr": None}
        for y, s in seasons:
            q = _single_quarter_eps(cum, code, y, s)
            if q is None:
                continue
            prev = _single_quarter_eps(cum, code, y - 1, s)
            yoy = _canslim_growth_pct(q, prev)
            row.update(q_label="%dQ%d" % (y + 1911, s), q_eps=round(q, 2),
                       q_eps_prev=None if prev is None else round(prev, 2),
                       q_yoy=None if yoy is None else round(yoy, 1))
            break
        for y in years:
            cur = (cum(y, 4) or {}).get(code)
            if cur is None:
                continue
            base = (cum(y - 3, 4) or {}).get(code)
            cagr = None
            if base is not None and base > 0 and cur > 0:
                cagr = ((cur / base) ** (1 / 3) - 1) * 100
            row.update(y_label="%d vs %d" % (y + 1911, y - 3 + 1911),
                       y_eps=round(cur, 2),
                       y_eps_base=None if base is None else round(base, 2),
                       y_cagr=None if cagr is None else round(cagr, 1))
            break
        out[code] = row
    return out


def _canslim_revenue_history(revenue=None):
    """累積每月的全市場月營收年增率，算「近 3 個月平均」。

    官方開放資料只給最新一個月，所以每次讀到新月份就存進歷史檔；
    剛上線時只有 1 個月，之後每月自動多一個月，最多保留 6 個月。
    """
    revenue = revenue if revenue is not None else (get_revenue_yoy() or {})
    hist = _load_cache(CANSLIM_REV_HISTORY, None) or {}
    changed = False
    for code, rec in revenue.items():
        ym = str((rec or {}).get("ym") or "").strip()
        m = (rec or {}).get("m")
        if not ym or m is None:
            continue
        one = hist.setdefault(code, {})
        if one.get(ym) != m:
            one[ym] = m
            changed = True
        if len(one) > CANSLIM_REV_KEEP:
            for old in sorted(one)[:-CANSLIM_REV_KEEP]:
                one.pop(old, None)
            changed = True
    if changed:
        _save_cache(CANSLIM_REV_HISTORY, hist)
    return hist


def _canslim_revenue_avg(hist_one, months=3):
    """回傳 (平均年增, 採用月數, 最新年月)。"""
    if not hist_one:
        return None, 0, ""
    keys = sorted(hist_one)[-months:]
    vals = [hist_one[k] for k in keys if hist_one[k] is not None]
    if not vals:
        return None, 0, ""
    return round(sum(vals) / len(vals), 1), len(vals), keys[-1]


def _canslim_avg_lots(code, window=20):
    """近 window 個交易日平均成交量（張）。資料不足回 None。"""
    try:
        daily = _stock_risk_daily(code) or {}
    except Exception:
        return None
    vols = [row.get("volume") for _d, row in sorted(daily.items())
            if row.get("volume") is not None]
    if len(vols) < window:
        return None
    return round(sum(vols[-window:]) / window / 1000.0, 0)


def _canslim_price_metrics(closes, rules=CANSLIM_RULES):
    """單檔價格面：N、L 的原始數字與出場狀態。closes 為還原收盤 list。"""
    n_win, l_days = rules["n_window"], rules["l_days"]
    out = {"close": None, "from_high": None, "ret": None,
           "exit_trail": None, "exit_ma": None, "drawdown": None}
    if not closes:
        return out
    last = float(closes[-1])
    out["close"] = round(last, 2)
    if len(closes) >= n_win:
        high = max(closes[-n_win:])
        if high > 0:
            out["from_high"] = round((last / high - 1) * 100, 1)
    if len(closes) > l_days and closes[-l_days - 1] > 0:
        out["ret"] = round((last / closes[-l_days - 1] - 1) * 100, 1)
    td = rules["exit_trail_days"]
    if len(closes) >= td:
        top = max(closes[-td:])
        if top > 0:
            dd = (last / top - 1) * 100
            out["drawdown"] = round(dd, 1)
            out["exit_trail"] = dd <= -rules["exit_trail_pct"]
    fast, slow = rules["exit_fast_ma"], rules["exit_slow_ma"]
    if len(closes) >= slow:
        out["exit_ma"] = (sum(closes[-fast:]) / fast) < (sum(closes[-slow:]) / slow)
    return out


def _canslim_market(taiex_closes, rules=CANSLIM_RULES):
    """M：加權指數收盤站上 60MA；另回傳 L 要比較的大盤同期漲幅。"""
    n, l_days = rules["m_ma"], rules["l_days"]
    vals = [float(v) for v in taiex_closes if v is not None]
    res = {"close": None, "ma": None, "ok": None, "ret": None, "gap": None}
    if len(vals) >= n:
        close, ma = vals[-1], sum(vals[-n:]) / n
        res.update(close=round(close, 2), ma=round(ma, 2), ok=close > ma,
                   gap=round((close / ma - 1) * 100, 2))
    if len(vals) > l_days and vals[-l_days - 1] > 0:
        res["ret"] = round((vals[-1] / vals[-l_days - 1] - 1) * 100, 1)
    return res


def _canslim_evaluate(row, market, rules=CANSLIM_RULES):
    """依各欄位判斷 C／A／N／S／L 是否通過；None 代表資料不足（視為未通過）。"""
    q_yoy, cagr, rev = row.get("q_yoy"), row.get("y_cagr"), row.get("rev_avg")
    checks = {
        "C": q_yoy is not None and (row.get("q_eps") or 0) > 0
             and q_yoy >= rules["c_eps_q_yoy"],
        "A": cagr is not None and cagr >= rules["a_eps_cagr"]
             and rev is not None and rev >= rules["a_rev_yoy"],
        "N": row.get("from_high") is not None
             and row["from_high"] >= -rules["n_from_high"],
        "S": row.get("avg_lots") is not None
             and row["avg_lots"] >= rules["s_min_lots"],
        "L": row.get("ret") is not None and row["ret"] > 0
             and market.get("ret") is not None and row["ret"] > market["ret"],
    }
    return checks


CANSLIM_SIGNAL_KEEP = 3   # 只列最近三次入場


def _canslim_trade_signals(dates, closes, l_flags, m_flags, rules=CANSLIM_RULES,
                           keep=CANSLIM_SIGNAL_KEEP):
    """依每日收盤回推 CAN SLIM 入場／出場日期，回傳最近 ``keep`` 筆（新到舊）。

    入場：未持有時，當日 N（距 n_window 日高點在 n_from_high% 內）、
    L（l_flags）、M（m_flags）同時成立，且當日沒有觸發出場條件。
    出場：持有中，當日收盤距近 exit_trail_days 日最高收盤回落達 exit_trail_pct%，
    或 exit_fast_ma 日均線跌破 exit_slow_ma 日均線。尚未出場的那筆 exit 為 None。
    C、A、S 為財報／成交量條件，歷史逐日資料不足，沿用最新一期判斷（由呼叫端篩選）。
    """
    n = len(closes)
    if n < 2 or len(dates) != n:
        return []
    s = pd.Series([float(v) for v in closes])
    high = s.rolling(rules["n_window"]).max()
    top = s.rolling(rules["exit_trail_days"]).max()
    fast = s.rolling(rules["exit_fast_ma"]).mean()
    slow = s.rolling(rules["exit_slow_ma"]).mean()
    trades, pos = [], None
    for i in range(n):
        c = float(s.iat[i])
        if pd.isna(slow.iat[i]) or pd.isna(top.iat[i]) or top.iat[i] <= 0:
            continue
        trail = c <= top.iat[i] * (1 - rules["exit_trail_pct"] / 100)
        cross = fast.iat[i] < slow.iat[i]
        if pos is None:
            near_high = (not pd.isna(high.iat[i]) and high.iat[i] > 0
                         and c >= high.iat[i] * (1 - rules["n_from_high"] / 100))
            if near_high and l_flags[i] and m_flags[i] and not (trail or cross):
                pos = {"entry": str(dates[i])[:10], "entry_price": round(c, 2)}
        elif trail or cross:
            pos.update(exit=str(dates[i])[:10], exit_price=round(c, 2),
                       exit_reason="trail" if trail else "ma",
                       ret=round((c / pos["entry_price"] - 1) * 100, 1))
            trades.append(pos)
            pos = None
    if pos is not None:
        last = float(s.iat[-1])
        pos.update(exit=None, exit_price=None, exit_reason=None,
                   ret=round((last / pos["entry_price"] - 1) * 100, 1))
        trades.append(pos)
    return trades[-keep:][::-1]


def _canslim_tw_signals(series, taiex, rules=CANSLIM_RULES):
    """台股：L＝個股 l_days 日漲幅為正且勝過加權指數同期；M＝加權指數站上 m_ma。"""
    if series is None or len(series) < 2:
        return []
    series = series.dropna().sort_index()
    idx = taiex.dropna().sort_index() if taiex is not None and len(taiex) else pd.Series(dtype=float)
    idx.index = pd.to_datetime(idx.index)
    mkt = idx.reindex(pd.to_datetime(series.index))
    mma = idx.rolling(rules["m_ma"]).mean().reindex(pd.to_datetime(series.index))
    vals = series.tolist()
    ld = rules["l_days"]
    l_flags, m_flags = [], []
    for i in range(len(vals)):
        m_ok = (not pd.isna(mkt.iat[i]) and not pd.isna(mma.iat[i])
                and mkt.iat[i] > mma.iat[i])
        m_flags.append(bool(m_ok))
        if i < ld or vals[i - ld] <= 0:
            l_flags.append(False)
            continue
        ret = vals[i] / vals[i - ld] - 1
        m0, m1 = mkt.iat[i - ld], mkt.iat[i]
        l_flags.append(bool(ret > 0 and not pd.isna(m0) and not pd.isna(m1) and m0 > 0
                            and ret > m1 / m0 - 1))
    return _canslim_trade_signals(list(series.index), vals, l_flags, m_flags, rules)


def _canslim_signal_series(code, recent):
    """入場回推用的長收盤：六年還原收盤快取，再用本次的近期收盤補到最新。"""
    try:
        long_s, _cached = _stock_long_close_cached(code)
    except Exception:
        long_s = pd.Series(dtype=float)
    parts = [x for x in (long_s, recent) if x is not None and len(x)]
    if not parts:
        return pd.Series(dtype=float)
    merged = pd.concat(parts)
    merged.index = pd.to_datetime(merged.index)
    return merged[~merged.index.duplicated(keep="last")].sort_index()


def _compute_canslim(status_cb=None):
    cb = status_cb or (lambda *_a, **_k: None)
    rules = CANSLIM_RULES
    cb("取得市值前300大股票清單...")
    stocks = get_top_stocks(300)
    info = {row[0]: {"rank": i + 1, "code": row[0], "name": row[1],
                     "industry": row[3] if len(row) > 3 else "-"}
            for i, row in enumerate(stocks)}
    history = get_price_history(list(info), status_cb=cb,
                                sessions=max(rules["n_window"], rules["l_days"] + 1) + 5)
    taiex = get_taiex_history()
    market = _canslim_market(list(taiex.values) if len(taiex) else [], rules)
    market["date"] = str(taiex.index[-1])[:10] if len(taiex) else ""

    rows = {}
    for code, base in info.items():
        s = history.get(code)
        closes = [float(x) for x in s.tolist()] if s is not None else []
        rows[code] = dict(base, **_canslim_price_metrics(closes, rules))

    # RS（120 日價格百分位）只做顯示，與 RS 指數頁同一種算法。
    rets = {c: r["ret"] for c, r in rows.items() if r.get("ret") is not None}
    if len(rets) > 1:
        ranks = pd.Series(rets).rank(method="average", ascending=True)
        total = len(rets)
        for c, rk in ranks.items():
            rows[c]["rs"] = int(round(1 + (rk - 1) / (total - 1) * 98))

    cb("整理月營收年增率...")
    rev_hist = _canslim_revenue_history()
    for code, r in rows.items():
        avg, n, ym = _canslim_revenue_avg(rev_hist.get(code) or {})
        r.update(rev_avg=avg, rev_months=n, rev_ym=ym)

    # N、L 都不過的股票最多 3/5，不可能進「只差一項」，不必查 EPS。
    eps_codes = []
    for c, r in rows.items():
        price_checks = _canslim_evaluate(r, market, rules)
        if price_checks["N"] or price_checks["L"]:
            eps_codes.append(c)
    eps = get_canslim_eps(eps_codes, status_cb=cb)
    for code, r in rows.items():
        r.update(eps.get(code) or {})

    # 成交量只替「C／A／N／L 最多差一項」的候選股抓（逐檔 API，見開頭說明）。
    for r in rows.values():
        r["avg_lots"] = None
    pre = [c for c, r in rows.items()
           if sum(not v for k, v in _canslim_evaluate(r, market, rules).items()
                  if k != "S") <= 1]
    done = [0]
    lock = threading.Lock()

    def vol(code):
        lots = _canslim_avg_lots(code, rules["s_window"])
        with lock:
            rows[code]["avg_lots"] = lots
            done[0] += 1
            cb("確認候選股成交量… %d/%d" % (done[0], len(pre)),
               int(done[0] / max(1, len(pre)) * 100))

    if pre:
        with ThreadPoolExecutor(max_workers=3) as ex:
            list(ex.map(vol, pre))

    results = []
    for code in pre:
        r = rows[code]
        checks = _canslim_evaluate(r, market, rules)
        passed = sum(1 for v in checks.values() if v)
        if passed < 4:
            continue
        r["checks"] = checks
        r["passed"] = passed
        r["missing"] = [k for k, v in checks.items() if not v]
        results.append(r)
    results.sort(key=lambda r: (-r["passed"], -(r.get("rs") or 0), r["rank"]))
    cb("回推入場／出場日期...")
    for r in results:
        try:
            r["signals"] = _canslim_tw_signals(
                _canslim_signal_series(r["code"], history.get(r["code"])), taiex, rules)
        except Exception:
            r["signals"] = []
    # 走勢圖：近 130 個交易日還原收盤 ＋ 成交張數（只讀檔）。
    chart_dates = set()
    for r in results:
        s = history.get(r["code"])
        if s is not None and len(s):
            r["chart"] = [[d.strftime("%Y-%m-%d"), round(float(v), 2)] for d, v in s.tail(130).items()]
            chart_dates.update(row[0] for row in r["chart"])
    lots = get_volume_bulk([r["code"] for r in results], sorted(chart_dates)) if results else {}
    for r in results:
        vol = lots.get(r["code"], {})
        for row in r.get("chart") or []:
            row.append(vol.get(row[0]))
    _stamp_name_en_tree(results)
    rev_months = max([r.get("rev_months") or 0 for r in rows.values()] or [0])
    q_labels = sorted({r.get("q_label") for r in rows.values() if r.get("q_label")},
                      reverse=True)
    return {"results": results, "market": market, "rules": rules,
            "universe": len(info), "priced": sum(1 for s in history.values() if len(s)),
            "volume_checked": len(pre),
            "rev_months": rev_months,
            "q_labels": q_labels[:2],
            "data_date": _history_last_date(history),
            "price_basis": "adjusted_close",
            "computed_at": _tpe_now().strftime("%Y-%m-%d %H:%M")}


def run_canslim(job_id, params):
    """CAN SLIM 台股版：市值前 300 大逐條檢查，回傳全部通過與只差一項的股票。"""
    job = JOBS[job_id]
    try:
        def cb(msg, pct=None):
            job["status"], job["progress"] = msg, pct

        force = bool((params or {}).get("force"))
        data = None if force else _load_cache(CANSLIM_CACHE, CANSLIM_CACHE_HOURS)
        expected = _cache_last_date("taiex.json").replace("-", "/")
        if data and expected and data.get("data_date") and data["data_date"] < expected:
            data = None
        if not data:
            data = _compute_canslim(status_cb=cb)
            _save_cache(CANSLIM_CACHE, data)
        job.update(status="done", progress=None, **data)
    except Exception as e:
        job.update(status="error", error=str(e))


# ---------------- Web ----------------

PAGE = r"""
<!DOCTYPE html>
<html lang="zh-TW">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<script>
/* 主題必須在第一段 CSS 前套上，開 App 才不會先閃瀏覽器預設白底。 */
(function () {
  var choice = 'auto', root = document.documentElement;
  try {
    var savedTheme = localStorage.getItem('cafe-theme-v2');
    if (['auto', 'b', 'd', 'dark'].includes(savedTheme)) choice = savedTheme;
    else if (localStorage.getItem('cafe-theme') === 'd') choice = 'd';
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
<link rel="preload" as="image" href="/icon-192.png?v=3">
<title>台股咖啡館 Stock Coffee｜大盤晴雨表・均線選股・飆股拉回找買點</title>
<meta name="description" content="免費台股選股工具。用 5/10/20/60 均線與均線排列篩選市值前 300 大個股，找出強勢主流題材股與拉回買點，附大盤晴雨表、年化報酬率（TWR）計算機與台美日公債利率。免註冊、開啟即用。">
<link rel="canonical" href="https://stock-coffee.com/">
<link rel="alternate" hreflang="zh-Hant" href="https://stock-coffee.com/">
<link rel="alternate" hreflang="en" href="https://stock-coffee.com/?lang=en">
<link rel="alternate" hreflang="x-default" href="https://stock-coffee.com/">
<meta name="robots" content="index, follow, max-image-preview:large">
<meta property="og:type" content="website">
<meta property="og:site_name" content="台股咖啡館 Stock Coffee">
<meta property="og:locale" content="zh_TW">
<meta property="og:url" content="https://stock-coffee.com/">
<meta property="og:title" content="台股咖啡館 Stock Coffee｜大盤晴雨表・均線選股・飆股拉回找買點">
<meta property="og:description" content="免費台股選股工具。用均線與均線排列篩選市值前 300 大個股，找出強勢股與拉回買點，附大盤晴雨表與年化報酬率計算機。免註冊、開啟即用。">
<meta property="og:image" content="https://stock-coffee.com/icon.png">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="台股咖啡館 Stock Coffee｜大盤晴雨表・台股選股工具">
<meta name="twitter:description" content="用均線與均線排列篩選台股強勢股與拉回買點，免註冊、開啟即用。">
<meta name="twitter:image" content="https://stock-coffee.com/icon.png">
<meta name="google-adsense-account" content="ca-pub-4558422800482658">
<link rel="icon" href="/icon.png?v=4" type="image/png" sizes="any">
<link rel="shortcut icon" href="/icon.png?v=4" type="image/png">
<link rel="manifest" href="/manifest.json">
<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png?v=3">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="台股咖啡館">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="theme-color" content="#33241A">
<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@graph": [
    {
      "@type": "WebSite",
      "@id": "https://stock-coffee.com/#website",
      "url": "https://stock-coffee.com/",
      "name": "台股咖啡館 Stock Coffee",
      "alternateName": "Stock Coffee",
      "description": "免費台股選股工具：今日市場數據、強勢股與產業篩選、創新高、RS 指數、飆股結構、ATR 風控與績效計算。",
      "inLanguage": ["zh-Hant-TW", "en"],
      "publisher": { "@id": "https://stock-coffee.com/#org" }
    },
    {
      "@type": "Organization",
      "@id": "https://stock-coffee.com/#org",
      "name": "台股咖啡館 Stock Coffee",
      "url": "https://stock-coffee.com/",
      "logo": {
        "@type": "ImageObject",
        "url": "https://stock-coffee.com/icon.png",
        "width": 512,
        "height": 512
      }
    },
    {
      "@type": "WebApplication",
      "@id": "https://stock-coffee.com/#app",
      "name": "台股咖啡館 Stock Coffee",
      "url": "https://stock-coffee.com/",
      "applicationCategory": "FinanceApplication",
      "operatingSystem": "Web, Android",
      "browserRequirements": "需支援 JavaScript 的現代瀏覽器",
      "inLanguage": ["zh-Hant-TW", "en"],
      "description": "以市場寬度、均線、產業強弱、創新高與 RS 指數分析台股市值前 300 大個股，並提供飆股結構、ATR 風控、時間加權報酬率與購買力工具。",
      "featureList": [
        "今日市場（20／60 日中位報酬、四分位、市場寬度與指數相對中位數）",
        "強勢股篩選（5/10/20/60 日站上或跌破）",
        "均線排列篩選（嚴格多頭・寬鬆多頭・糾結・空頭）",
        "產業強弱地圖與 RS 相對強弱排名",
        "創新高與 U 型底、杯柄、長期整理候選",
        "飆股拉回找買點（收盤回到均線 ±3%）",
        "ATR、波動率、Beta 與部位風控管理",
        "年化投報率計算機（時間加權報酬率 TWR）",
        "月營收年增率（YoY）篩選",
        "台美日公債殖利率與台灣本年度、近五年、近十年累積 CPI"
      ],
      "offers": {
        "@type": "Offer",
        "price": "0",
        "priceCurrency": "TWD"
      },
      "isAccessibleForFree": true,
      "publisher": { "@id": "https://stock-coffee.com/#org" }
    }
  ]
}
</script>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+TC:wght@400;500;700&family=Noto+Serif+TC:wght@500;700;900&family=Space+Mono:wght@400;700&display=swap" rel="stylesheet">
<style>
  /* 色票、字體、主題 C/D 定義在 static/tokens.css（由 gateway 注入 <head> 最前面）。 */
  html { min-height:100%; background:var(--page-edge); overscroll-behavior-y:none; }
  * { box-sizing:border-box; font-family:var(--font-body); }
  :focus-visible { outline:3px solid rgba(198,138,62,.42); outline-offset:2px; }
  a { color:var(--caramel-2); text-underline-offset:2px; }
  body { margin:0; color:var(--espresso);
    background:var(--page-edge) radial-gradient(120% 80% at 50% -10%, var(--page-glow) 0%, var(--milk) 55%, var(--page-edge) 100%);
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
  .wrap { position:relative; z-index:1; }
  .wrap { max-width:960px; margin:0 auto; padding:16px; padding-top:70px;
          padding-bottom:calc(24px + env(safe-area-inset-bottom)); }
  .pwa-notice { position:fixed; z-index:260; left:50%; bottom:calc(14px + env(safe-area-inset-bottom));
                transform:translateX(-50%); width:min(92vw,520px); padding:11px 14px;
                border-radius:var(--radius-container); background:var(--espresso); color:#fff; box-shadow:var(--shadow);
                display:none; align-items:center; gap:10px; font-size:13px; line-height:1.5; }
  .pwa-notice.show { display:flex; }
  .pwa-notice span { flex:1; }
  .pwa-notice button { min-height:40px; border:0; border-radius:var(--radius-element); padding:0 14px;
                       background:var(--caramel); color:#fff; font-weight:700; cursor:pointer; }
  #installPwaNav { display:none; width:100%; border:0; background:transparent; text-align:left;
                   cursor:pointer; color:inherit; }
  #installPwaNav.ready { display:block; }
  #installModal[hidden] { display:none; }
  #installModal { position:fixed; z-index:300; inset:0; display:grid; place-items:center;
                  padding:20px; background:rgba(51,36,26,.52); }
  .install-card { width:min(100%,430px); padding:24px; border-radius:var(--radius-page); background:var(--foam);
                  border:1px solid var(--grounds); box-shadow:0 24px 60px rgba(51,36,26,.3); }
  .install-card h2 { margin:0 0 10px; font-family:var(--font-head); font-size:21px; }
  .install-card p { color:var(--mocha); line-height:1.8; margin:8px 0 18px; }
  .install-actions { display:flex; gap:10px; justify-content:flex-end; }
  .install-actions button { min-height:44px; border-radius:var(--radius-element); padding:0 16px; font-weight:700;
                            cursor:pointer; border:1px solid var(--grounds); background:#fff;
                            color:var(--espresso); }
  .install-actions .primary { border:0; background:var(--caramel); color:#fff; }
  .app-tabs { display:none; }
  @media(max-width:760px){ .app-tabs { position:fixed; z-index:90; left:0; right:0; bottom:0;
                          min-height:62px; padding:5px 8px calc(5px + env(safe-area-inset-bottom));
                          background:rgba(251,246,236,.97); border-top:1px solid var(--grounds);
                          box-shadow:0 -8px 24px rgba(51,36,26,.1); grid-template-columns:repeat(4,1fr); }
  .app-tabs { display:grid; }
  .wrap { padding-bottom:calc(92px + env(safe-area-inset-bottom)); }
  .site-footer { padding-bottom:calc(82px + env(safe-area-inset-bottom)); }
  #menuBtn { display:none; } }
  .app-tab { appearance:none; border:0; background:transparent; color:var(--mocha);
             text-decoration:none; min-width:0; min-height:50px; padding:4px 2px; border-radius:var(--radius-element);
             display:flex; flex-direction:column; align-items:center; justify-content:center;
             gap:2px; font-size:11px; font-weight:700; cursor:pointer; }
  .app-tab i { font-style:normal; font-size:20px; line-height:1; }
  .app-tab.active { color:var(--caramel-2); background:rgba(198,138,62,.12); }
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
  .card { background:var(--foam); border:1.5px solid var(--grounds); border-radius:var(--radius-page);
          padding:16px 18px; margin-bottom:14px; box-shadow:var(--shadow);
          max-width:560px; margin-left:auto; margin-right:auto; }
  .card h2 { font-family:var(--font-head); font-size:16px; font-weight:700; margin:0 0 12px;
             color:var(--espresso); border-left:4px solid var(--caramel); padding-left:10px; }
  .card,.pgintro,.home-screen { border-radius:var(--radius-card); }
  button,input,select { border-radius:var(--radius-control); }
  .ui-state { max-width:var(--content); margin:12px auto; min-height:0; padding:12px 14px; border-radius:var(--radius-control); background:var(--milk); color:var(--mocha); text-align:left; }
  .ui-state::before { display:inline-block; width:20px; }
  .ui-state.ui-loading::before { content:"☕"; animation:uiPulse 1s ease-in-out infinite alternate; }
  .ui-state.ui-empty::before { content:"○"; }.ui-state.ui-error { background:rgba(203,75,58,.08); color:var(--up); }
  .ui-state.ui-error::before { content:"!"; font-weight:900; }.ui-state.ui-stale::before { content:"↻"; }
  @keyframes uiPulse { to { opacity:.35; transform:translateY(-1px); } }
  @media(prefers-reduced-motion:reduce){.ui-state.ui-loading::before{animation:none}}
  /* 選項＝點餐票 chip（Round 3：再放大一點，比較好點） */
  label.opt { display:inline-flex; align-items:center; gap:6px; padding:12px 18px;
              margin:0 8px 8px 0; border-radius:var(--radius-full); cursor:pointer; font-size:14.5px;
              min-height:44px; max-width:100%; box-sizing:border-box; color:var(--mocha); background:var(--milk); border:1.5px solid var(--grounds);
              transition:all .15s ease; }
  label.opt span { min-width:0; white-space:normal; }
  label.opt:hover { border-color:var(--caramel); }
  label.opt input[type=radio] { position:absolute; opacity:0; width:0; height:0; }
  label.opt:has(input:checked) { background:var(--caramel); border-color:var(--caramel);
              color:#fff; font-weight:500; box-shadow:0 6px 16px -8px rgba(165,108,36,.7); }
  label.opt:has(input:checked)::before { content:"✓"; font-size:11px; }
  /* 步驟編號徽章 */
  .stepno { font-family:var(--font-num); font-weight:700; font-size:12px; color:var(--caramel);
            border:1.5px solid var(--caramel); border-radius:var(--radius-inner); padding:1px 7px; margin-right:9px; }
  .screen-presets { max-width:560px; margin:0 auto 12px; display:flex; gap:7px; flex-wrap:wrap; }
  .screen-presets button,.screen-clear { border:1px solid var(--grounds); background:var(--foam); color:var(--mocha); border-radius:var(--radius-full); padding:8px 12px; cursor:pointer; font:700 12px var(--font-body); }
  .screen-presets button:hover,.screen-presets button.on { border-color:var(--caramel); background:var(--milk); color:var(--espresso); }
  .screen-grid { max-width:560px; margin:0 auto 14px; display:grid; grid-template-columns:1fr 1fr; gap:10px; }
  .screen-grid .card { margin:0; min-width:0; }
  /* 拉回篩選：桌面版使用寬版雙欄，善用左右空間；手機維持單欄。 */
  #p3 .pullback-screen-grid { max-width:920px; gap:14px; }
  #p3 .pullback-screen-grid > .card { height:100%; }
  #p3 .screen-summary, #p3 .screen-tools { max-width:920px; }
  @media(max-width:760px){ #p3 .pullback-screen-grid { grid-template-columns:1fr; max-width:560px; } }
  .screen-sub { margin:12px 0 6px; font-size:12px; color:var(--mocha); font-weight:700; }
  .screen-select { width:100%; max-width:360px; min-height:44px; padding:9px 12px;
           border:1.5px solid var(--grounds); background:var(--foam); color:var(--espresso);
           font:inherit; font-weight:700; }
  .screen-advanced { max-width:560px; margin:0 auto 14px; }
  .screen-summary { max-width:560px; margin:0 auto 10px; padding:10px 13px; border-radius:var(--radius-element); background:var(--milk); color:var(--mocha); font-size:12.5px; line-height:1.65; display:flex; justify-content:space-between; gap:10px; align-items:center; }
  .screen-summary b { color:var(--espresso); }
  .screen-runbar { max-width:560px; margin:0 auto; display:flex; gap:8px; align-items:center; }
  .screen-runbar .gobtn { flex:1; margin:0; }
  .screen-tools { max-width:560px; margin:10px auto; padding:10px; border:1px solid var(--grounds); border-radius:var(--radius-element); background:var(--foam); display:flex; gap:7px; flex-wrap:wrap; align-items:center; }
  .screen-tools input,.screen-tools select { min-width:0; height:38px; padding:7px 10px; border:1px solid var(--grounds); border-radius:var(--radius-element); background:var(--milk); color:var(--espresso); font:inherit; }
  .screen-tools input { flex:1 1 145px; }.screen-tools select { flex:1 1 150px; }
  .screen-tools button { min-height:38px; padding:7px 11px; border:1px solid var(--grounds); border-radius:var(--radius-element); background:var(--milk); color:var(--espresso); font-weight:700; cursor:pointer; }
  .screen-tools button:hover { border-color:var(--caramel); color:var(--caramel-2); }
  .screen-tools .export { background:var(--caramel); color:#fff; border-color:var(--caramel); }
  .screen-tools-status { flex-basis:100%; min-height:16px; color:var(--mocha); font-size:12px; }
  .gobtn.screen-mobile-run { display:none; }
  /* 從首頁進來時直接呈現預設篩選結果；側欄的 /screener 仍是完整工作台。 */
  #p1.results-only .pgintro,#p1.results-only .screen-presets,#p1.results-only .screen-grid,
  #p1.results-only #modeCard,#p1.results-only .screen-advanced,#p1.results-only .screen-summary,
  #p1.results-only .screen-tools,#p1.results-only .screen-runbar,#p1.results-only .screen-mobile-run{display:none!important}
  @media(max-width:600px){
    .screen-grid { grid-template-columns:1fr; }
    .screen-runbar { display:none; }
    /* ⚠️ .gobtn 本身是 width:100%，再加 left/right 會比視窗寬 24px；固定定位要改回 auto。 */
    .gobtn.screen-mobile-run { display:block; position:fixed; left:12px; right:12px; width:auto; bottom:calc(72px + env(safe-area-inset-bottom)); z-index:45; max-width:none; box-shadow:0 10px 28px rgba(51,36,26,.28); transition:opacity .2s,transform .2s; }
    /* 結果已經在畫面上時收起浮動鈕，不要蓋住最後幾張卡片。 */
    .gobtn.screen-mobile-run.away { opacity:0; transform:translateY(16px); pointer-events:none; }
    #p1:not(.show) .screen-mobile-run { display:none; }
    #p1 #result1 { padding-bottom:8px; }
  }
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
  /* 文章區：文章卡 */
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
  /* 無風險利率 */
  .macro-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; }
  .macro-countries,.macro-yields { display:contents; }
  .mstat { background:var(--milk); border:1px solid var(--grounds); border-radius:var(--radius-element); padding:12px 14px; }
  .mstat .ml { font-size:12.5px; color:var(--mocha); }
  .mstat .mv { font-family:var(--font-num); font-size:22px; font-weight:700; color:var(--espresso); margin-top:4px; }
  .mstat .mv small { font-size:12px; color:var(--mocha); font-weight:400; margin-left:3px; }
  .mstat .msub { font-family:var(--font-num); font-size:11.5px; color:var(--mocha); margin-top:5px; }
  .mstat .mnote { font-family:var(--font-head); font-weight:700; font-size:14px; margin-top:3px; }
  .eps-half { margin-top:6px; }
  .eps-half summary { cursor:pointer; color:var(--caramel-2); font-size:11.5px; white-space:nowrap; }
  .eps-half-grid { display:grid; grid-template-columns:repeat(2,minmax(88px,1fr)); gap:5px; margin-top:6px; min-width:190px; }
  .eps-half-grid span { display:flex; justify-content:space-between; gap:8px; padding:5px 7px; border-radius:var(--radius-inner); background:var(--milk); color:var(--mocha); font-size:11.5px; }
  .eps-half-grid b { color:var(--espresso); font-family:var(--font-num); }
  .res-wide td:has(.eps-half) { max-width:none; overflow:visible; text-overflow:clip; }
  .res-wide .eps-half-grid { width:270px; min-width:270px; }
  .res-cards .eps-half-grid { width:100%; min-width:0; }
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
  /* ⚠️⚠️ 這裡**不用表格**。多欄表格在手機上一定要左右橫拉，
     而 .res-wide 在 640px 以下是 display:none（要另外維護一套卡片版）。
     改用單列 grid：左邊名稱可省略號截斷、右邊數字靠右，
     **任何寬度都不需要橫向捲動**，桌機手機共用同一份版面。
     📌 與美股站同一套（class 名也相同），兩邊要改就一起改。 */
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
  /* 寬表（≥641px）：稀疏 4 欄不要均分全寬。公司／漲幅／為什麼入選各有固定角色，數字靠右對齊。 */
  @media(min-width:641px){
    #p1 .res-wide table,#p3 .res-wide table{table-layout:fixed}
    #p1 .res-wide th,#p3 .res-wide th{white-space:normal}
    #p1 .res-wide th:nth-child(1),#p1 .res-wide .res-main td:nth-child(1),
    #p3 .res-wide th:nth-child(1),#p3 .res-wide .res-main td:nth-child(1){width:24%;text-align:left}
    #p1 .res-wide th:nth-child(2),#p1 .res-wide .res-main td:nth-child(2),
    #p1 .res-wide th:nth-child(3),#p1 .res-wide .res-main td:nth-child(3),
    #p3 .res-wide th:nth-child(2),#p3 .res-wide .res-main td:nth-child(2),
    #p3 .res-wide th:nth-child(3),#p3 .res-wide .res-main td:nth-child(3){width:9.75rem;text-align:right;font-variant-numeric:tabular-nums}
    #p1 .res-wide th:nth-child(4),#p1 .res-wide .res-main td:nth-child(4),
    #p3 .res-wide th:nth-child(4),#p3 .res-wide .res-main td:nth-child(4){width:auto;text-align:left}
    #p1 .res-wide .res-why,#p3 .res-wide .res-why{max-width:none}
  }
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
  /* 正2 各年度卡（2025、2024…同一套）：展開後「加權指數／實際倍數」與月份表預設置中。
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

  /* ---- 側邊選單 ---- */
  #menuBtn { position:fixed; top:16px; left:16px; z-index:100; width:46px; height:46px;
             border-radius:50%; background:linear-gradient(135deg,var(--caramel),var(--caramel-2));
             border:none; cursor:pointer; box-shadow:0 6px 16px -6px rgba(51,36,26,.5);
             display:flex; flex-direction:column; justify-content:center; align-items:center; gap:5px; }
  #menuBtn span { display:block; width:20px; height:2.5px; background:#fff; border-radius:var(--radius-inner); }
  #langBtn { position:fixed; top:16px; right:16px; z-index:100; height:46px; min-width:52px;
             padding:0 14px; border-radius:var(--radius-full); background:var(--foam);
             border:1.5px solid var(--grounds); cursor:pointer;
             box-shadow:0 6px 16px -6px rgba(51,36,26,.35);
             font-family:var(--font-num); font-weight:700; font-size:14px;
             color:var(--caramel-2); letter-spacing:.06em; }
  #langBtn:hover { background:var(--caramel); color:#fff; border-color:var(--caramel); }

  /* 右上角按鈕列：市場切換 ＋ 語言。flex 排，兩顆鈕寬度變動不會互相蓋到 */
  #topBtns { position:fixed; top:16px; right:16px; z-index:100;
             display:flex; gap:8px; align-items:center; }
  #topArticlesLink,#topMenuLink { height:46px; padding:0 17px; border-radius:var(--radius-full);
             display:inline-flex; align-items:center; justify-content:center;
             background:var(--foam); border:1.5px solid var(--grounds);
             color:var(--caramel-2); text-decoration:none; white-space:nowrap;
             box-shadow:0 6px 16px -6px rgba(51,36,26,.35);
             font-family:var(--font-head); font-size:14px; font-weight:800; }
  #topArticlesLink:hover,#topMenuLink:hover { background:var(--caramel); color:#fff; border-color:var(--caramel); }
  #topBtns #langBtn, #topBtns #mktBtn { position:static; top:auto; right:auto; }
  #themeBtn{height:46px;padding:0 14px;border-radius:var(--radius-full);background:var(--foam);border:1.5px solid var(--grounds);cursor:pointer;box-shadow:0 6px 16px -6px rgba(51,36,26,.35);font-size:14px;font-weight:700;color:var(--caramel-2);white-space:nowrap}
  #themePicker{position:fixed;z-index:130;top:70px;right:16px;width:238px;padding:12px;background:var(--foam);border:1.5px solid var(--grounds);border-radius:var(--radius-container);box-shadow:var(--shadow);display:none}
  #themePicker.show{display:block}.theme-picker-title{font-weight:700;font-size:13px;margin:0 0 8px;color:var(--espresso)}
  .theme-choice{width:100%;display:grid;grid-template-columns:38px 1fr 20px;gap:9px;align-items:center;border:0;border-radius:var(--radius-element);padding:9px;background:transparent;color:var(--espresso);text-align:left;cursor:pointer}
  .theme-choice:hover,.theme-choice.on{background:var(--milk)}.theme-choice b{display:block;font-size:13px}.theme-choice small{display:block;color:var(--mocha);font-size:10.5px;margin-top:1px}.theme-choice .theme-check{font-weight:700;color:var(--caramel-2)}
  .theme-swatches{display:grid;grid-template-columns:repeat(2,15px);gap:3px}.theme-swatches i{height:15px;border-radius:50%;border:1px solid rgba(0,0,0,.12)}
  #mktBtn { height:46px; padding:0 14px; border-radius:var(--radius-full);
            background:var(--foam); border:1.5px solid var(--grounds);
            cursor:pointer; display:inline-flex; align-items:center; gap:5px;
            text-decoration:none; white-space:nowrap;
            box-shadow:0 6px 16px -6px rgba(51,36,26,.35);
            font-family:var(--font-num); font-weight:700; font-size:14px;
            color:var(--caramel-2); letter-spacing:.04em; }
  #mktBtn:hover { background:var(--caramel); color:#fff; border-color:var(--caramel); }
  /* App 裡只隱藏「跨網域」美股入口；同站 /us/ 可留在 standalone 內不跳出網址列 */
  html.in-app-cross-origin #mktBtn { display:none; }
  @media(max-width:420px){ #mktBtn, #topBtns #langBtn { height:42px; padding:0 11px; font-size:13px; } #themeBtn{height:42px;padding:0 10px;font-size:12px} }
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
  .navitem.nav-lang { margin:8px 14px 12px; padding:10px 12px; border:1px solid #8A4F2D;
             border-radius:var(--radius-container); background:#F3EBDD; color:#2F4A3A; }
  .navitem.nav-lang:hover { background:#E8DCC8; border-color:#2F4A3A; color:#2F4A3A; }
  .navitem.nav-lang small { color:#2F4A3A; opacity:.78; }
  .navitem small { display:block; color:var(--mocha); font-size:12px; margin-top:2px;
             font-weight:400; font-family:var(--font-body); }
  /* 選股菜單群組（可收合） */
  .navgroup summary { display:block; padding:15px 22px; font-family:var(--font-head);
             font-size:16px; font-weight:700; color:var(--espresso); cursor:pointer; list-style:none;
             border-left:3px solid transparent; position:relative; }
  .navgroup summary::-webkit-details-marker { display:none; }
  .navgroup summary:hover { background:var(--milk); }
  .navgroup summary::after { content:"▸"; position:absolute; right:20px; top:16px;
             color:var(--caramel); font-size:14px; transition:transform .15s; }
  .navgroup[open] summary::after { transform:rotate(90deg); }
  .navgroup summary small { display:block; color:var(--mocha); font-size:12px; margin-top:2px;
             font-weight:400; font-family:var(--font-body); }
  .navgroup .navitem.sub { padding-left:34px; }
  .navitem i, .navgroup summary i { font-style:normal; display:inline-block;
            width:22px; margin-right:8px; text-align:center; font-size:15px; }
  .navitem b, .navgroup summary b { font-weight:inherit; font-family:inherit; }
  .navitem small, .navgroup summary small { padding-left:30px; }
  .navgroup .navitem.sub small { padding-left:30px; }
  /* 首頁：科斯托蘭尼名言卡 */
  /* ---- 均線扣抵法 ---- */
  .ded-grid { display:grid; grid-template-columns:repeat(2,1fr); gap:10px; margin-bottom:12px; }
  .ded-i { background:var(--foam); border:1px solid var(--grounds);
           border-radius:var(--radius-element); padding:10px 12px; }
  .ded-i .k { font-size:11.5px; color:var(--mocha); font-weight:700; }
  .ded-i .v { font-size:19px; font-weight:700; font-family:var(--font-num);
           color:var(--espresso); margin:2px 0 1px; }
  .ded-i .n { font-size:11.5px; color:var(--mocha); line-height:1.5; }
  .ded-note { font-size:13px; color:var(--mocha); margin-bottom:10px; line-height:1.7; }
  .ded-note b { color:var(--espresso); font-family:var(--font-num); }
  .ded-rows { background:var(--milk); border-radius:var(--radius-element); padding:4px 12px; }
  .ded-rows div { display:flex; justify-content:space-between; align-items:baseline;
           gap:10px; padding:9px 0; border-bottom:1px solid rgba(107,85,64,.12);
           font-size:13.5px; color:var(--mocha); }
  .ded-rows div:last-child { border-bottom:none; }
  .ded-rows b { font-size:19px; color:var(--primary); font-family:var(--font-num); }
  .ded-rows small.ded-pos { color:var(--up); font-weight:700; }
  .ded-rows small.ded-neg-v { color:var(--down); font-weight:700; }
  .ded-rows .ded-over { font-size:13.5px; color:var(--mocha); }
  .ded-rows b.ded-done { font-size:16px; color:var(--down); }
  .ded-neg { margin-top:9px; font-size:12px; color:var(--mocha); line-height:1.75;
           background:rgba(203,75,58,.07); border-radius:var(--radius-inner); padding:8px 11px; }
  .ded-warn { max-width:560px; margin:14px auto 0; font-size:12.5px; color:var(--mocha);
              line-height:1.8; background:var(--foam); border:1px solid var(--grounds);
              border-radius:var(--radius-element); padding:10px 13px; }
  .ded-backtest-kpis{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:10px 0}.ded-backtest-kpi{padding:10px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--milk);font-size:11px;color:var(--mocha)}.ded-backtest-kpi b{display:block;margin-top:4px;font:800 20px var(--font-num);color:var(--espresso)}.ded-backtest-table{width:100%;border-collapse:collapse;font-size:12px}.ded-backtest-table th,.ded-backtest-table td{padding:8px 7px;border-bottom:1px solid var(--grounds);text-align:left;vertical-align:top}.ded-backtest-table th{color:var(--mocha);font-size:11px}.ded-backtest-method{font-size:11.5px;color:var(--mocha);line-height:1.7;margin:10px 0}.ded-backtest-section-title{margin:18px 0 6px;font-size:14px;color:var(--espresso)}.ded-backtest-reading{margin:8px 0 10px;padding:9px 11px;border-left:4px solid var(--primary);background:var(--foam);font-size:11.5px;line-height:1.7;color:var(--mocha)}
  @media (max-width:640px){ .ded-grid { grid-template-columns:1fr; } }
  @media (max-width:640px){.ded-backtest-kpis{grid-template-columns:1fr}.ded-backtest-table{font-size:11px}}
  .updnote { width:100%; max-width:920px; margin:0 auto 14px; padding:14px 18px;
            background:var(--foam); border:1px solid var(--grounds); border-radius:var(--radius-element);
            font-size:14px; color:var(--mocha); line-height:1.75; }
  .updnote b { color:var(--espresso); font-family:var(--font-num); }
  .updnote small { display:block; font-size:12.5px; color:var(--mocha);
            opacity:.85; margin-top:4px; line-height:1.6; }
  .data-health-line { display:block; margin-top:8px; padding:7px 10px; border-radius:var(--radius-element); font-size:12px; font-weight:700; line-height:1.55; }
  .data-health-line.health-ok { color:#24734a; background:rgba(39,129,83,.10); }
  .data-health-line.health-stale { color:#9b3f2d; background:rgba(200,67,53,.10); }
  /* B／C／D 只換色票；以下元件的字級、間距與欄寬是全站固定規格。 */
  .data-quality-strip{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:0 0 14px}
  .data-quality-chip{display:inline-flex;align-items:center;gap:6px;min-height:30px;padding:5px 10px;border:1px solid var(--grounds);border-radius:var(--radius-full);background:var(--foam);color:var(--mocha);font-size:12px;font-weight:700;line-height:1.4}
  .data-quality-chip::before{content:"";width:8px;height:8px;border-radius:50%;background:var(--mocha)}
  .data-quality-chip.dq-ok::before{background:#278153}.data-quality-chip.dq-pending::before{background:#b8872e}.data-quality-chip.dq-warn::before{background:#d2782c}
  .data-quality-chip.dq-danger{border-color:#c84335;background:rgba(200,67,53,.13);color:#9b3026;font-weight:900}.data-quality-chip.dq-danger::before{background:#c84335;box-shadow:0 0 0 4px rgba(200,67,53,.14)}
  .page>.data-quality-strip{margin:18px 0 0;padding-top:14px;border-top:1px solid var(--grounds)}
  .reading-card{display:grid;gap:0;margin-top:14px;border:1px solid var(--grounds);border-radius:var(--radius-element);overflow:hidden;background:var(--foam)}
  .reading-row{display:grid;grid-template-columns:68px 1fr;gap:12px;padding:10px 12px;font-size:13px;line-height:1.65;color:var(--mocha)}
  .reading-row+.reading-row{border-top:1px solid var(--grounds)}.reading-row b{color:var(--espresso);font-family:var(--font-head)}
  .ind-change-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:10px 0}.ind-change{padding:9px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--milk);font-size:12px}.ind-change b{display:block;margin-top:3px;font-family:var(--font-num)}
  .ind-stock-list{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px;margin-top:10px}.ind-stock{display:grid;grid-template-columns:1fr auto;gap:6px 8px;padding:8px 9px;border:1px solid var(--grounds);border-radius:var(--radius-element);color:inherit;text-decoration:none;font-size:12px;background:var(--foam)}a.ind-stock:hover{border-color:var(--caramel);background:var(--milk)}
  .ind-stock-main{min-width:0}.ind-stock-reason{grid-column:1/-1;padding-top:5px;border-top:1px solid var(--grounds);color:var(--mocha);font-size:11px;line-height:1.55}.ind-overlaps{margin:12px 0;padding:10px 12px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--milk)}.ind-overlaps>b{display:block;margin-bottom:7px;font-size:12px}.ind-overlap-list{display:flex;flex-wrap:wrap;gap:6px}.ind-overlap-chip{appearance:none;border:1px solid var(--grounds);border-radius:var(--radius-full);padding:5px 9px;background:var(--foam);color:var(--espresso);font:700 11px var(--font-num);cursor:pointer}.ind-overlap-chip:hover{border-color:var(--caramel)}.ind-overlap-chip small{color:var(--mocha);font-weight:500}.ind-structure-badge{display:inline-block;margin-left:5px;padding:2px 6px;border-radius:var(--radius-full);font-size:10px;font-weight:700;vertical-align:1px}.ind-structure-badge.matched{background:rgba(61,139,103,.14);color:#2f7657}.ind-structure-badge.near{background:rgba(211,154,44,.17);color:#8a6200}.ind-structure-badge.developing{background:rgba(180,103,42,.13);color:#9a5524}.ind-structure-empty{padding:18px;text-align:center;color:var(--mocha)}
  .qhead { display:flex; align-items:center; gap:12px; max-width:560px;
           margin:26px auto 14px; font-family:var(--font-head); font-weight:700;
           font-size:13px; color:var(--mocha); letter-spacing:.16em; }
  .qhead::after { content:""; flex:1; height:1px; background:var(--grounds); }
  /* 今日市場狀態列：名言的前情提要。點進去是大盤晴雨表。
     沿用名言卡的寬度與圓角，讓兩者看起來是同一組東西。 */
  .regime-bar { max-width:560px; margin:0 auto 14px; display:flex; align-items:center;
           gap:12px; background:var(--foam); border:1.5px solid var(--grounds);
           border-radius:var(--radius-container); padding:12px 16px; box-shadow:var(--shadow);
           text-decoration:none; color:var(--espresso);
           transition:border-color .15s, transform .15s; }
  .regime-bar:hover { border-color:var(--caramel); transform:translateY(-1px); }
  .rg-dot { font-size:17px; line-height:1; }
  .rg-main { display:flex; align-items:baseline; gap:10px; flex:1; min-width:0; }
  .rg-main b { font-family:var(--font-head); font-size:16px; font-weight:700; }
  .rg-do { font-size:13px; color:var(--mocha); overflow:hidden;
           text-overflow:ellipsis; white-space:nowrap; }
  .rg-date { font-family:var(--font-num); font-size:11.5px; color:var(--mocha);
           flex-shrink:0; }
  @media(max-width:520px){
    .rg-main { flex-direction:column; align-items:flex-start; gap:2px; }
    .rg-date { display:none; }        /* 手機空間小，日期進晴雨表再看 */
  }
  /* 今日市場：市場階段當 <summary>，說明收在裡面 */
  .regime-box > summary { display:flex; align-items:center; gap:12px;
             padding:14px 44px 14px 16px; }
  .regime-box > summary::marker { content:""; }
  .regime-box .rg-main b { font-size:16px; }
  .rg-stage { flex-shrink:0; border:1px solid var(--grounds); border-radius:var(--radius-full);
             padding:3px 8px; font-family:var(--font-num); font-size:11px;
             font-weight:700; color:var(--caramel-2); background:var(--milk); }
  .rg-lead { font-family:var(--font-head); font-weight:700; color:var(--espresso);
             font-size:14px; margin:12px 0 0; }
  .life-head { display:flex; align-items:baseline; justify-content:space-between;
              gap:10px; margin:16px 0 10px; }
  .life-head b { font-family:var(--font-head); color:var(--espresso); font-size:15px; }
  .life-head span { color:var(--mocha); font-size:12px; }
  .life-track { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px;
                counter-reset:life; }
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
  .life-note { margin:11px 0 0; color:var(--mocha); font-size:12px; line-height:1.7; }
  @media(max-width:520px){
    .rg-stage { align-self:flex-start; }
    .life-track { grid-template-columns:repeat(2,minmax(0,1fr)); }
    .life-step { padding:9px 8px; }
  }
  /* 首頁承諾：整個產品的定位，放在品牌名下方 */
  .bpromise { max-width:520px; margin:14px auto 0; font-family:var(--font-head);
           font-size:15px; line-height:1.85; color:var(--espresso); opacity:.92; }
  @media(max-width:520px){ .bpromise { font-size:14px; padding:0 6px; } }
  /* 首頁強勢股篩選 */
  .home-screen { max-width:560px; margin:0 auto 14px; display:block;
           background:var(--foam); border:1.5px solid var(--grounds);
           border-radius:var(--radius-container); padding:14px 18px; box-shadow:var(--shadow);
           text-decoration:none; color:var(--espresso);
           transition:border-color .15s, transform .15s; }
  .home-screen:hover { border-color:var(--caramel); transform:translateY(-1px); }
  .hs-head { display:flex; align-items:baseline; gap:8px; }
  .hs-head b { font-family:var(--font-head); font-size:22px; font-weight:800; line-height:1.2; }
  .hs-n { font-family:var(--font-num); font-size:32px; color:var(--caramel-2);
           font-weight:800; margin-left:auto; line-height:1; }
  .hs-unit { font-size:18px; font-weight:800; color:var(--espresso); }
  .hs-meta { display:block; margin:8px 0 0; font-family:var(--font-head);
           font-size:17px; font-weight:700; line-height:1.45; color:var(--espresso); }
  .hs-list { display:block; margin-top:10px; font-size:13px; color:var(--mocha);
           line-height:1.7; overflow:hidden; text-overflow:ellipsis;
           display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; }
  .hs-zero .hs-head b { color:var(--mocha); }
  .hs-go { display:block; margin-top:8px; font-size:13px; color:var(--caramel-2); }
  /* 關於我 */
  .ab-avatar { display:block; width:112px; height:112px; border-radius:50%;
           object-fit:cover; margin:2px auto 16px; border:3px solid var(--caramel);
           background:var(--milk); }
  @media(max-width:520px){ .ab-avatar { width:96px; height:96px; } }
  .ab-b { font-size:15px; color:#555; line-height:1.95; }
  .ab-l { margin:10px 0 0; padding-left:20px; }
  .ab-l li { margin-bottom:12px; line-height:1.9; }
  .ab-l b { color:var(--espresso); }
  .ab-t { width:100%; border-collapse:collapse; margin:12px 0; font-size:14.5px; }
  .ab-t td { padding:9px 4px; border-bottom:1px solid var(--grounds); }
  .ab-t td:last-child { text-align:right; font-family:var(--font-num);
           color:var(--mocha); white-space:nowrap; }
  .ab-t tr.hi td { background:var(--milk); color:var(--espresso); font-weight:700; }
  .ab-sponsor { margin-top:18px; padding:18px; border:1px solid #8A4F2D; border-radius:var(--radius-container);
           background:#F3EBDD; color:#2F4A3A; }
  .ab-sponsor-kicker { margin:0 0 8px; color:#2F4A3A; font:800 16px/1.4 var(--font-head); }
  .ab-sponsor-body { margin:0; color:#2F4A3A; font:400 14px/1.75 var(--font-body); }
  .ab-support-link { display:inline-flex; align-items:center; justify-content:center; min-height:44px;
           margin-top:14px; padding:0 16px; border:1px solid #2F4A3A; border-radius:var(--radius-element);
           background:#2F4A3A; color:#F3EBDD; text-decoration:none; font:800 14px var(--font-head); }
  .ab-support-link:hover { background:#8A4F2D; border-color:#8A4F2D; color:#fff; }
  .ab-sponsor-note { margin:10px 0 0; color:#2F4A3A; font-size:12.5px; line-height:1.6; opacity:.82; }
  .support-cafe-card { display:flex; align-items:center; justify-content:space-between; gap:20px;
           margin:22px 0 0; padding:20px; border:1px solid #8A4F2D; border-radius:var(--radius-container);
           background:#F3EBDD; color:#2F4A3A; }
  .support-cafe-card p { margin:0; }
  .support-cafe-kicker { margin-bottom:4px!important; font:800 13px var(--font-head); }
  .support-cafe-copy { max-width:640px; font:400 14px/1.7 var(--font-body); }
  .support-cafe-link { display:inline-flex; flex:0 0 auto; align-items:center; justify-content:center;
           min-height:44px; padding:0 16px; border:1px solid #2F4A3A; border-radius:var(--radius-element);
           background:#2F4A3A; color:#F3EBDD; text-decoration:none; font:800 14px var(--font-head); white-space:nowrap; }
  .support-cafe-link:hover { background:#8A4F2D; border-color:#8A4F2D; color:#fff; }
  @media(max-width:560px){
    .support-cafe-card { align-items:flex-start; flex-direction:column; gap:14px; padding:18px; }
    .support-cafe-link { width:100%; }
  }
  /* 風控管理 */
  .rk-row { display:flex; gap:8px; align-items:flex-start; }
  .rk-add { flex-shrink:0; width:auto; padding:0 20px; height:44px; margin:0; }
  .rk-list { display:flex; flex-wrap:wrap; gap:8px; margin-top:10px; }
  .rk-chip { display:flex; align-items:center; gap:8px; background:var(--milk);
           border:1px solid var(--grounds); border-radius:var(--radius-full); padding:7px 12px;
           font-size:14px; color:var(--espresso); }
  .rk-chip b { font-family:var(--font-num); color:var(--caramel-2); }
  .rk-chip .x { cursor:pointer; color:var(--mocha); font-size:15px; line-height:1; }
  .rk-chip .x:hover { color:var(--up); }
  .rk-tip { margin-top:12px; font-size:12.5px; color:var(--mocha); line-height:1.8; }
  .rk-card { background:var(--foam); border:1.5px solid var(--grounds);
           border-radius:var(--radius-container); padding:16px 18px; margin-bottom:12px;
           box-shadow:var(--shadow); max-width:560px; margin-left:auto; margin-right:auto; }
  .rk-h { display:flex; align-items:baseline; gap:8px; margin-bottom:12px; }
  .rk-h b { font-family:var(--font-num); font-size:17px; color:var(--caramel-2); }
  .rk-h span { font-size:15px; font-weight:700; color:var(--espresso); }
  .rk-h small { margin-left:auto; font-size:12.5px; color:var(--mocha); }
  .rk-g { display:grid; grid-template-columns:1fr 1fr; gap:10px 14px; }
  .rk-i { border-top:1px solid var(--grounds); padding-top:8px; }
  .rk-i .k { font-size:12px; color:var(--mocha); }
  .rk-i .v { font-family:var(--font-num); font-size:19px; color:var(--espresso);
           font-weight:700; line-height:1.4; }
  .rk-i .v small { font-size:12px; color:var(--mocha); font-weight:600; }
  .rk-i .n { font-size:11.5px; color:var(--mocha); line-height:1.6; }
  .rk-analysis { margin-top:14px; border:1px solid var(--grounds); border-radius:var(--radius-element);
           background:var(--foam); overflow:hidden; }
  .rk-analysis > summary { cursor:pointer; padding:11px 13px; color:var(--espresso);
           font-weight:700; font-size:13px; list-style:none; }
  .rk-analysis > summary::-webkit-details-marker { display:none; }
  .rk-analysis > summary::after { content:'＋'; float:right; color:var(--caramel-2); }
  .rk-analysis[open] > summary::after { content:'－'; }
  .rk-analysis-body { border-top:1px solid var(--grounds); padding:12px; }
  .rk-rs-grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px;
           margin-bottom:9px; }
  .rk-rs { background:var(--milk); border-radius:var(--radius-element); padding:9px; text-align:center; }
  .rk-rs small { display:block; color:var(--mocha); font-size:11px; }
  .rk-rs b { display:block; color:var(--caramel-2); font-family:var(--font-num);
           font-size:20px; }
  .rk-rs-note { color:var(--mocha); font-size:11px; line-height:1.6; margin-bottom:10px; }
  .rk-stop { margin-top:14px; padding:13px 14px; background:var(--milk);
           border:1px solid var(--grounds); border-radius:var(--radius-element); }
  .rk-stop-in { display:flex; align-items:center; gap:9px; flex-wrap:wrap; margin-bottom:10px; }
  .rk-stop-in label { font-size:12.5px; color:var(--mocha); font-weight:700; }
  .rk-stop-in input { width:128px; padding:7px 9px; border:1px solid var(--grounds);
           border-radius:var(--radius-inner); background:var(--foam); color:var(--espresso);
           font-family:var(--font-num); font-size:14px; }
  .rk-entry-save { border:0; border-radius:var(--radius-inner); padding:8px 13px; cursor:pointer;
           background:var(--caramel); color:#fff; font-weight:700; font-size:12.5px; }
  .rk-stop-grid { display:grid; grid-template-columns:1fr 1fr; gap:8px 14px; }
  .rk-stop-row { font-size:12px; color:var(--mocha); line-height:1.65; }
  .rk-stop-row b { display:block; color:var(--espresso); font-family:var(--font-num);
           font-size:15px; }
  .rk-stop-row.status b { font-family:var(--font-body); }
  .rk-stop-note { margin-top:8px; font-size:11px; color:var(--mocha); line-height:1.6; }
  @media(max-width:420px){ .rk-stop-grid { grid-template-columns:1fr; } }
  .cs-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:8px; margin:0 0 14px; }
  .cs-rule { background:var(--milk); border-radius:var(--radius-element); padding:10px 12px; font-size:13px; line-height:1.6; color:var(--espresso); }
  .cs-rule b { display:block; font:900 18px var(--font-head); color:var(--caramel-2); }
  .cs-rule.off { opacity:.6; }
  /* CAN SLIM 結果：桌機／平板 8 欄表格（儲存格兩行可換行），手機改卡片逐列。 */
  /* 預設 .card 在中寬度只有 560px，8 欄表格放不下；這頁放寬到與首頁同寬。 */
  #pcanslim > .card { max-width:min(1180px,100%); }
  .cs-chart-btn { display:inline-block; margin-top:5px; padding:2px 10px; border-radius:var(--radius-full); border:1.5px solid var(--grounds);
                  background:var(--foam); color:var(--caramel-2); font:700 12px var(--font-body); cursor:pointer; }
  .cs-chart-btn.on { background:var(--caramel-2); border-color:var(--caramel-2); color:var(--foam); }
  #canslimResult tr.cs-chart-row td { padding:6px 10px 14px; background:color-mix(in srgb,var(--milk) 45%,transparent); text-align:left; }
  .cs-chart { position:relative; grid-column:1/-1; margin:4px 0 6px; max-width:760px; }
  .cs-chart svg { width:100%; height:auto; display:block; }
  .cs-chart .stock-chart-hover-read { font-size:11px !important; }
  #canslimResult .concl { font-size:14px; font-weight:500; line-height:1.7; padding:12px 14px; }
  #canslimResult .concl b { font-weight:800; margin-right:4px; }
  .cs-ok, .cs-no { font-family:var(--font-num); }
  .cs-ok { color:var(--caramel-2); font-weight:800; }
  .cs-no { color:var(--mocha); opacity:.7; }
  .cs-cell { display:flex; flex-direction:column; align-items:flex-end; gap:1px; line-height:1.35; }
  .cs-cell b { font:800 13px var(--font-num); white-space:nowrap; }
  .cs-cell small { font-size:11px; color:var(--mocha); font-weight:500; white-space:normal; overflow-wrap:anywhere; }
  .cs-cell.cs-no b { font-weight:600; }
  #canslimResult .res-wide { overflow-x:auto; -webkit-overflow-scrolling:touch; }
  #canslimResult .res-wide table { width:100%; table-layout:auto; }
  #canslimResult .res-wide th, #canslimResult .res-wide td { white-space:normal; vertical-align:top; padding:9px 6px; }
  #canslimResult .res-wide th { font-size:12px; }
  #canslimResult .res-wide th:first-child, #canslimResult .res-wide td:first-child { text-align:left; min-width:96px; }
  #canslimResult .cs-stock b { display:block; font:800 14px var(--font-head); color:var(--espresso); }
  #canslimResult .cs-stock a { color:inherit; text-decoration:none; }
  #canslimResult .cs-stock small { display:block; font-size:11px; color:var(--mocha); }
  #canslimResult .res-wide td.cs-exit-col { min-width:84px; }
  .cs-card-rows { grid-column:1/-1; display:flex; flex-direction:column; gap:0; }
  .cs-row { display:grid; grid-template-columns:26px auto minmax(0,1fr); gap:8px; align-items:start; padding:8px 0;
            border-top:1px dashed color-mix(in srgb,var(--grounds) 70%,transparent); font-size:13px; }
  .cs-row:first-child { border-top:0; }
  .cs-row > i { font:900 15px var(--font-head); font-style:normal; color:var(--caramel-2); text-align:center; }
  .cs-label { color:var(--mocha); white-space:nowrap; }
  .cs-row > .cs-cell { justify-self:end; align-items:flex-end; text-align:right; }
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
  #canslimResult .cs-views button.opt { flex:0 0 auto; }
  .cs-card-meta { grid-column:1/-1; font-size:12px; color:var(--mocha); }
  @media (max-width:640px){ #canslimResult .cs-views { gap:6px; } #canslimResult .cs-views .opt { flex:1 1 auto; justify-content:center; } }
  .cs-miss { display:inline-block; margin-left:6px; padding:1px 7px; border-radius:var(--radius-full); font-size:12px;
             background:var(--milk); color:var(--mocha); font-weight:700; }
  .cs-exit { font-size:12px; line-height:1.5; }
  .cs-exit.warn { color:var(--up); font-weight:700; }
  .cs-views { display:flex; gap:8px; flex-wrap:wrap; margin:12px 0; }
  .rs-score { display:inline-flex; min-width:40px; justify-content:center; padding:3px 8px;
           border-radius:var(--radius-full); background:var(--caramel); color:#fff; font-weight:800;
           font-family:var(--font-num); }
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
  .page { display:none; } .page.show { display:block; }
  .ind-tabs { display:flex; gap:7px; flex-wrap:wrap; margin:10px 0 14px; }
  .ind-tabs button { border:1px solid var(--grounds); background:var(--milk); color:var(--mocha);
    border-radius:var(--radius-page); padding:7px 13px; cursor:pointer; font-weight:700; }
  .ind-tabs button.on { background:var(--espresso); color:#fff; border-color:var(--espresso); }
  .ind-rank { display:grid; gap:8px; }
  .ind-row { border:1px solid var(--grounds); border-radius:var(--radius-element); padding:11px 12px; background:rgba(255,255,255,.42); }
  .ind-row summary { display:grid; grid-template-columns:minmax(110px,1fr) repeat(4,minmax(68px,auto));
    gap:10px; align-items:center; cursor:pointer; list-style:none; }
  .ind-row summary::-webkit-details-marker { display:none; }
  .ind-name { font-weight:800; color:var(--espresso); }
  .ind-num { text-align:right; font-family:var(--font-num); }
  .ind-leaders { margin-top:10px; padding-top:9px; border-top:1px dashed var(--grounds); }
  .ind-leader { display:grid; grid-template-columns:1fr repeat(3,70px); gap:8px; padding:6px 0; font-size:12.5px; }
  .ind-quad { display:grid; grid-template-columns:1fr 1fr; gap:8px; }
  .ind-q { min-height:120px; border-radius:var(--radius-element); padding:12px; background:rgba(255,255,255,.48); border:1px solid var(--grounds); }
  .ind-q b { display:block; margin-bottom:7px; }
  .ind-chip { display:inline-block; margin:3px 3px 0 0; padding:4px 8px; border-radius:var(--radius-container);
    background:var(--milk); color:var(--mocha); font-size:12px; }
  .stock-hero { display:flex; justify-content:space-between; gap:14px; align-items:flex-end; }
  .stock-hero h2 { margin:0; font-size:25px; }.stock-hero small{color:var(--mocha)}
  .stock-price { font:700 30px var(--font-num); color:var(--espresso); text-align:right; }
  .stock-metrics { display:grid; grid-template-columns:repeat(4,1fr); gap:8px; }
  .stock-metric { background:var(--milk); border-radius:var(--radius-element); padding:11px; text-align:center; }
  .stock-metric b { display:block; font:700 20px var(--font-num); margin:4px 0; }
  .stock-metric small { color:var(--mocha); }.stock-chart svg{width:100%;height:auto;display:block}.stock-chart{position:relative}.stock-chart-tip{display:none;position:absolute;z-index:6;pointer-events:none;padding:5px 9px;border-radius:var(--radius-element);background:var(--espresso);color:var(--foam);box-shadow:0 6px 16px rgba(31,42,34,.22);white-space:nowrap;line-height:1.25;text-align:center}.stock-chart-tip b{display:block;font:700 14px var(--font-num)}.stock-chart-tip small{display:block;font:500 10.5px var(--font-num);opacity:.78}.stock-chart-tip small.stock-chart-tip-vol{font:700 11.5px var(--font-num);opacity:.95;margin:1px 0}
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
   * ║ 這區 CSS／HTML／JS 與 prefix token 包裝經常被「順手優化」弄壞： ║
   * ║ · 四欄 .structure-screen-controls（≤900→2欄、≤700→1欄）         ║
   * ║ · 手機 RS：@media(max-width:640px){.res-wide.rs-structure-list   ║
   * ║   {display:none}} 必須在桌機 display:grid 之後                   ║
   * ║ · fetch 必須顯式帶 X-App-Token；探測用 /\/api\// 勿改回 indexOf ║
   * ║ · 產業下拉依 API industries/sectors 檔數，勿改回靜態 INDUSTRY_EN║
   * ║ 美股必須對齊這套台股結構頁 chrome。改前先跑 structure 相關測試。║
   * ╚══════════════════════════════════════════════════════════════════╝
   */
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
  .scard .structure-panel{width:100%;box-shadow:none}.scard .structure-details{grid-column:1/-1;margin-top:7px}
  /* RS 桌面結構回溯：不要把 680px 圖表塞進表格欄位，改用一檔一列的全寬閱讀區。 */
  .rs-structure-list{display:grid;gap:10px;overflow:visible}
  .rs-card{max-width:920px}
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
  .stock-peer { display:grid; grid-template-columns:1fr auto; gap:10px; padding:9px 0; border-bottom:1px solid var(--grounds); text-decoration:none; color:inherit; }
  .stock-peer:last-child{border-bottom:0}.stock-peer span:last-child{font-family:var(--font-num)}
  .stock-facts { display:grid; grid-template-columns:1fr 1fr; gap:8px 18px; }
  .stock-facts div { display:flex; justify-content:space-between; padding:8px 0; border-bottom:1px solid var(--grounds); }
  @media(max-width:760px) and (min-width:641px){.rs-structure-head{grid-template-columns:62px minmax(160px,1.4fr) repeat(2,minmax(85px,.7fr))}.rs-structure-industry,.rs-structure-close{display:none}}
  @media(max-width:700px){.structure-screen-controls{grid-template-columns:1fr}.structure-screen-head{grid-template-columns:54px minmax(0,1fr) auto}.structure-screen-industry{display:none}.structure-screen-item{padding:11px}.structure-screen-badge{padding:5px 8px;font-size:11px}}
  @media(max-width:560px){.stock-metrics{grid-template-columns:1fr 1fr}.stock-hero{align-items:flex-start}.stock-facts{grid-template-columns:1fr}.structure-panel{width:100%;padding:10px}.structure-metrics{grid-template-columns:1fr 1fr}.structure-title{display:block}.structure-title small{display:block;text-align:left;margin-top:3px}.structure-cycle{grid-template-columns:1fr 1fr}.structure-cycle>strong{grid-column:1/-1}.structure-cycles-head{align-items:flex-start;flex-direction:column}}
  @media(max-width:560px){.reading-row{grid-template-columns:54px 1fr}.ind-change-grid,.ind-stock-list{grid-template-columns:1fr}}
  .ind-kind-tabs{display:flex;gap:7px;flex-wrap:wrap;margin:0 0 12px}.ind-kind-tabs button{border:1px solid var(--grounds);background:var(--foam);color:var(--espresso);border-radius:var(--radius-full);padding:8px 13px;font-weight:800;cursor:pointer}.ind-kind-tabs button.on{background:var(--espresso);border-color:var(--espresso);color:#fff}.ind-taxonomy-meta{font-size:12px;color:var(--mocha);line-height:1.65;margin:8px 0 10px}.ind-relevance-badge{display:inline-block;margin-left:5px;padding:2px 6px;border-radius:var(--radius-full);background:rgba(180,103,42,.12);color:var(--mocha);font-size:10px;font-weight:700}
  .ind-search{position:relative}.ind-search input{width:100%;box-sizing:border-box;border:1.5px solid var(--grounds);border-radius:var(--radius-element);background:#fff;color:var(--espresso);padding:11px 38px 11px 38px;font:14px var(--font-body);outline:none}.ind-search input:focus{border-color:var(--caramel);box-shadow:0 0 0 3px rgba(166,103,65,.1)}.ind-search:before{content:'⌕';position:absolute;left:13px;top:7px;color:var(--mocha);font-size:22px}.ind-search-count{position:absolute;right:12px;top:11px;color:var(--mocha);font:700 11px var(--font-num)}
  .ind-filter-tools{position:sticky;top:8px;z-index:7;margin:8px 0 12px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:rgba(255,250,242,.96);box-shadow:0 5px 18px rgba(70,47,30,.08);backdrop-filter:blur(8px)}.ind-filter-tools>summary{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 12px;cursor:pointer;font-weight:800;list-style:none;color:var(--espresso)}.ind-filter-tools>summary::-webkit-details-marker{display:none}.ind-filter-summary{font-size:13px}.ind-filter-sort{color:var(--mocha);font:700 12px var(--font-num)}.ind-filter-body{padding:0 10px 10px;border-top:1px solid var(--grounds)}.ind-filter-body .resfilter{margin-top:10px}.ind-filter-body .ind-tabs{margin-bottom:0}
  .ind-q-more{display:block;margin:8px 0 0;padding:5px 8px;border:0;background:transparent;color:var(--caramel-2);font-weight:800;cursor:pointer}.ind-reading-badge{display:inline-flex;align-items:center;margin-top:5px;padding:3px 8px;border-radius:var(--radius-full);font-size:10.5px;font-weight:800}.ind-reading-badge.broad{background:rgba(61,139,103,.14);color:#2f7657}.ind-reading-badge.early{background:rgba(211,154,44,.17);color:#8a6200}.ind-reading-badge.concentrated{background:rgba(180,103,42,.15);color:#9a5524}.ind-reading-badge.weak{background:rgba(125,111,101,.13);color:#6f6259}.ind-concentration{margin-top:7px}.ind-concentration-track{height:7px;border-radius:var(--radius-full);background:var(--grounds);overflow:hidden}.ind-concentration-fill{height:100%;border-radius:inherit;background:var(--caramel)}.ind-concentration-fill.high{background:#b8673d}.ind-concentration small{display:flex;justify-content:space-between;gap:8px;margin-top:4px;color:var(--mocha)}
  @media(max-width:560px){.ind-filter-tools{top:6px}.ind-filter-body .resfilter{display:grid;grid-template-columns:1fr}.ind-filter-body select{width:100%}.ind-filter-body .rflabel{margin-top:3px}.ind-filter-body .ind-tabs{display:grid;grid-template-columns:1fr 1fr}.ind-filter-body .ind-tabs button:first-child{grid-column:1/-1}}
  .home-industry { display:block; text-decoration:none; color:inherit; background:linear-gradient(135deg,#fffaf2,#f3e6d3); border:1px solid #e4d2b6; }
  .home-industry:hover { transform:translateY(-1px); box-shadow:0 8px 22px rgba(91,63,39,.09); }
  .home-industry-head { display:flex; justify-content:space-between; align-items:center; gap:12px; margin-bottom:10px; }
  .home-industry-head h2 { margin:0; } .home-industry-head span { color:var(--mocha); font-weight:700; font-size:14px; }
  .home-industry-list { display:flex; gap:8px; flex-wrap:wrap; }
  .home-industry-list span { padding:7px 10px; border-radius:var(--radius-element); background:rgba(255,255,255,.72); font-size:14px; }
  .home-overview { max-width:560px; margin:0 auto 14px; display:grid; grid-template-columns:1fr 1fr; gap:10px; }
  .home-env { border:1px solid var(--grounds); border-radius:var(--radius-container); padding:14px; background:var(--foam); box-shadow:var(--shadow); }
  .home-env-head { display:flex; align-items:baseline; justify-content:space-between; gap:8px; margin-bottom:8px; }
  .home-env-head b { font-family:var(--font-head); font-size:15px; }
  .home-env-head span { font:700 12px var(--font-num); color:var(--mocha); }
  .home-env-main { display:flex; align-items:baseline; justify-content:space-between; gap:10px; }
  .home-env-main strong { font:700 22px var(--font-num); }
  .home-env-main small { font-size:12px; color:var(--mocha); text-align:right; }
  .home-env-note { margin-top:7px; font-size:12px; color:var(--mocha); line-height:1.55; }
  .home-section-note { max-width:560px; margin:-6px auto 12px; color:var(--mocha); font-size:12px; line-height:1.65; }
  .home-actions { max-width:560px; margin:0 auto; display:grid; grid-template-columns:1fr 1fr; gap:10px; }
  .home-actions .home-screen,.home-actions .home-industry { margin:0; min-width:0; }
  .home-actions .home-industry-list span { width:100%; }
  #home { max-width:920px; margin:0 auto; }
  #home .brandhead { display:none; }
  #home .brandhead .cup { font-size:28px; }
  #home .brandhead .btitle { font-size:30px; margin:5px 0 1px; }

  .cbc-policy-panel{grid-column:1/-1;order:9;background:var(--foam);border:1px solid var(--grounds);border-radius:var(--radius-page);box-shadow:var(--shadow);overflow:hidden}
  .cbc-policy-summary{display:flex;justify-content:space-between;align-items:center;gap:16px;padding:18px 20px;cursor:pointer;list-style:none}
  .cbc-policy-summary::-webkit-details-marker{display:none}
  .cbc-policy-summary h2{margin:2px 0 5px;font:800 24px/1.25 var(--font-head);color:var(--espresso)}
  .cbc-policy-summary p:last-child{margin:0;color:var(--mocha);font-size:13px;line-height:1.65}
  .cbc-policy-kicker{margin:0!important;color:var(--caramel-2)!important;font-size:11px!important;font-weight:900;letter-spacing:.12em;text-transform:uppercase}
  .cbc-policy-chevron{flex:0 0 auto;width:34px;height:34px;border:1px solid var(--grounds);border-radius:50%;display:grid;place-items:center;color:var(--mocha);font-size:22px;transition:transform .2s ease}
  .cbc-policy-panel[open] .cbc-policy-chevron{transform:rotate(180deg)}
  .cbc-policy-body{padding:0 20px 20px;border-top:1px solid var(--grounds)}
  .cbc-current-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin:16px 0}
  .cbc-current-grid>div{padding:12px 14px;border:1px solid var(--grounds);border-radius:var(--radius-container);background:color-mix(in srgb,var(--milk) 58%,var(--foam))}
  .cbc-current-grid small{display:block;color:var(--mocha);font-size:11px;font-weight:800;line-height:1.4}
  .cbc-current-grid b{display:block;margin-top:6px;color:var(--espresso);font:850 24px/1 var(--font-num)}
  .cbc-chart-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-top:12px}
  .cbc-chart-head h3{margin:0;font:800 18px var(--font-head);color:var(--espresso)}
  .cbc-chart-head p{margin:5px 0 0;color:var(--mocha);font-size:11.5px;line-height:1.55}
  .cbc-periods{display:flex;border:1px solid var(--grounds);border-radius:var(--radius-element);overflow:hidden}
  .cbc-periods button{border:0;border-right:1px solid var(--grounds);background:var(--cream);color:var(--mocha);font:inherit;font-size:12px;font-weight:800;padding:7px 11px;cursor:pointer}
  .cbc-periods button:last-child{border-right:0}.cbc-periods button.on{background:var(--espresso);color:#fff}
  .cbc-chart-legend{display:flex;gap:14px;flex-wrap:wrap;margin:10px 0 4px;font-size:11px;color:var(--mocha)}
  .cbc-chart-legend i{display:inline-block;width:17px;height:3px;margin-right:5px;vertical-align:middle;border-radius:var(--radius-inner)}
  .cbc-chart-legend .r1{background:#c87533}.cbc-chart-legend .r2{background:#3f718c}.cbc-chart-legend .r3{background:#7a5b9e}
  .cbc-chart-shell svg{width:100%;height:auto;display:block;overflow:visible}
  .cbc-cd-card{display:grid;grid-template-columns:minmax(180px,.7fr) minmax(0,1.3fr);gap:18px;align-items:center;margin-top:12px;padding:14px 16px;border:1px solid var(--grounds);border-radius:var(--radius-container);background:color-mix(in srgb,var(--milk) 55%,var(--foam))}
  .cbc-cd-chart-head{margin-top:18px;padding-top:16px;border-top:1px solid var(--grounds)}
  .cbc-cd-card small{display:block;color:var(--mocha);font-size:11px;font-weight:800}.cbc-cd-card strong{display:block;margin-top:5px;color:var(--espresso);font:850 25px/1 var(--font-num)}.cbc-cd-card em{display:block;margin-top:5px;color:var(--mocha);font:700 11px var(--font-num);font-style:normal}.cbc-cd-card p{margin:0;color:var(--mocha);font-size:11px;line-height:1.6}
  .cbc-policy-meta{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-top:12px;color:var(--mocha);font-size:10.5px;line-height:1.55}.cbc-policy-meta a{color:var(--caramel-2);font-weight:800}
  @media(max-width:560px){.cbc-policy-summary{padding:16px}.cbc-policy-summary h2{font-size:22px}.cbc-policy-body{padding:0 16px 16px}.cbc-current-grid{grid-template-columns:1fr}.cbc-cd-card{grid-template-columns:1fr}.cbc-periods{width:100%}.cbc-periods button{flex:1}}


  .home-dashboard { display:grid; gap:16px; }
  /* 首頁閱讀順序：今日市場 → 強勢股 → 展開 → 產業 →（展開後）回顧 → 寬度 → 指數 → 融資。 */
  .home-dashboard .market-now,.home-dashboard .market-now-grid{display:contents}
  /* 2026-11：今日市場（收合）→ 展開鈕 →（展開後）回顧 → 寬度 → 融資 → 大盤 K 棒 → 產業速報 → RS 指數。 */
  .home-dashboard .market-now-hero{order:1}.home-dashboard .market-view-toggle{order:2}
  .home-dashboard .market-returns-card{order:3}.home-dashboard .market-breadth-card{order:4}
  .home-dashboard #baroBox{order:5}.home-dashboard .market-chart-card{order:6}
  .home-dashboard .home-industry{order:7}.home-dashboard .home-action-panel{order:8}
  #marketDetails{display:contents}
  .market-now { display:grid; gap:14px; }
  .market-now-hero { background:linear-gradient(135deg,#fffdf9,#f8f0e4); border:1px solid var(--grounds); border-radius:var(--radius-container); padding:22px 28px; box-shadow:var(--shadow); }
  .market-now-title { display:flex; align-items:center; gap:18px; flex-wrap:wrap; }
  .market-now-title h1 { margin:0; font:900 32px var(--font-head); }
  .market-now-badge { display:inline-flex; padding:8px 20px; border-radius:var(--radius-full); color:#fff; background:linear-gradient(135deg,var(--caramel),var(--caramel-2)); font-weight:700; }
  .market-now-hero p { margin:12px 0 0; color:var(--mocha); font-size:15px; line-height:1.7; }
  .market-scope-note { margin-top:7px; color:var(--mocha); font-size:12px; line-height:1.65; opacity:.9; }
  .market-now-grid { display:grid; grid-template-columns:1fr; gap:14px; }
  .market-data-card { background:var(--foam); border:1px solid var(--grounds); border-radius:var(--radius-container); padding:16px; box-shadow:var(--shadow); min-width:0; }
  .market-data-card h2 { margin:0 0 12px; font:700 18px var(--font-head); }
  .market-return-sample{margin:10px 0 0;color:var(--mocha);font-size:12.5px;line-height:1.65}
  .market-return-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.market-return-card{min-width:0;overflow:hidden;border:1px solid var(--grounds);border-radius:var(--radius-element);background:color-mix(in srgb,var(--foam) 95%,var(--grounds))}.market-return-card>header{padding:11px 14px;border-bottom:1px solid var(--grounds);font-family:var(--font-head);font-weight:800}.market-return-stats{display:grid;grid-template-columns:minmax(0,1fr) 116px;align-items:stretch}.market-return-participation,.market-return-med{padding:14px}.market-return-participation small,.market-return-med small{display:block;margin-bottom:6px;color:var(--mocha);font-size:11px}.market-return-count{display:flex;align-items:baseline;gap:7px;white-space:nowrap;font-family:var(--font-num)}.market-return-count b{font-size:27px;color:var(--up)}.market-return-count span{font-size:13px}.market-return-rate{display:block;margin-top:5px;font:800 20px var(--font-num);color:var(--up)}.market-return-med{border-left:1px solid var(--grounds);text-align:right;display:flex;flex-direction:column;justify-content:center;gap:10px}.market-return-med-item>b{display:block;font:800 18px var(--font-num);white-space:nowrap}.market-return-med-item:first-child>b{font-size:20px}.market-return-quartiles{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px;padding:9px 12px 11px;border-top:1px solid var(--grounds);background:color-mix(in srgb,var(--grounds) 18%,var(--foam))}.market-return-quartiles>em{grid-column:1/-1;color:var(--mocha);font:700 10px/1.4 var(--font-head);font-style:normal}.market-return-quartile{min-width:0;padding:6px 4px;border-radius:var(--radius-inner);background:var(--foam);text-align:center}.market-return-quartile b,.market-return-quartile i{display:block}.market-return-quartile b{font:800 10px var(--font-num);color:var(--caramel-2)}.market-return-quartile i{margin-top:2px;font:650 9.5px/1.3 var(--font-num);font-style:normal;color:var(--espresso);white-space:nowrap}.market-return-stddev{position:relative;cursor:help;display:grid;grid-template-columns:minmax(0,1fr) auto;grid-template-areas:"label value" ". hint";gap:2px 12px;align-items:center;padding:10px 12px 12px;border-top:1px solid var(--grounds);background:color-mix(in srgb,var(--grounds) 12%,var(--foam))}.market-return-stddev>em{grid-area:label;color:var(--mocha);font:700 10px/1.4 var(--font-head);font-style:normal}.market-return-stddev>b{grid-area:value;text-align:right;font:800 18px/1.2 var(--font-num);color:var(--espresso);white-space:nowrap}.market-return-stddev>small{grid-area:hint;text-align:right;color:var(--mocha);font:500 10px/1.4 var(--font-body)}.market-return-moments{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px;padding:9px 12px 11px;border-top:1px solid var(--grounds);background:color-mix(in srgb,var(--grounds) 10%,var(--foam))}.market-return-moment{position:relative;min-width:0;padding:8px 6px;border-radius:var(--radius-element);background:var(--foam);text-align:center;cursor:help}.market-return-moment>em{display:block;color:var(--mocha);font:700 10px/1.35 var(--font-head);font-style:normal}.market-return-moment>em small{display:block;margin-top:2px;font:500 9.5px/1.3 var(--font-body);opacity:.9}.market-return-moment>b{display:block;margin-top:5px;font:800 15px/1.2 var(--font-num);color:var(--espresso);white-space:nowrap}.market-return-moment>u{display:block;margin-top:3px;color:var(--caramel-2);font:700 10px/1.3 var(--font-body);text-decoration:none}.market-return-tip{display:none;position:absolute;left:50%;bottom:calc(100% + 8px);z-index:5;width:min(220px,70vw);transform:translateX(-50%);padding:9px 11px;border-radius:var(--radius-element);background:var(--espresso);color:var(--foam);box-shadow:var(--shadow);font:500 11px/1.55 var(--font-body);font-style:normal;text-align:left;pointer-events:none}.market-return-moment:hover>.market-return-tip,.market-return-moment:focus>.market-return-tip,.market-return-moment:focus-within>.market-return-tip,.market-return-stddev:hover>.market-return-tip,.market-return-stddev:focus>.market-return-tip,.market-return-stddev:focus-within>.market-return-tip{display:block}
  .breadth-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}.breadth-row { display:grid; grid-template-columns:auto minmax(0,1fr); align-items:center; gap:10px; margin:0; padding:12px; border:1px solid var(--grounds); border-radius:var(--radius-element); }
  .breadth-row b { font-family:var(--font-head); }.breadth-bar { display:flex; height:12px; overflow:hidden; border-radius:var(--radius-inner); background:var(--grounds); }
  .breadth-above { background:var(--up); }.breadth-below { background:var(--down); }
  .breadth-num { grid-column:1/-1; text-align:right; font:700 13px var(--font-num); }.breadth-num .up{color:var(--up)}.breadth-num .down{color:var(--down)}
  .breadth-legend { display:flex; gap:16px; margin-top:14px; color:var(--mocha); font-size:12px; }.breadth-legend i{display:inline-block;width:9px;height:9px;margin-right:5px}
  .market-chart-card { padding-bottom:10px; }.market-chart-head { display:flex; justify-content:space-between; gap:12px; align-items:center; margin-bottom:6px; }
  .market-chart-head h2 { margin:0; }.market-periods { display:flex; }.market-periods button { border:1px solid var(--grounds); border-right:0; background:var(--foam); padding:7px 14px; cursor:pointer; color:var(--mocha); }
  .market-periods button:first-child{border-radius:var(--radius-inner) 0 0 var(--radius-inner)}.market-periods button:last-child{border-right:1px solid var(--grounds);border-radius:0 var(--radius-inner) var(--radius-inner) 0}.market-periods button.on{background:var(--espresso);color:#fff}
  #homeIndexChart svg { width:100%; height:auto; display:block; touch-action:none; user-select:none; }
  #homeIndexChart svg.dragging{cursor:grabbing}.home-chart-read{min-height:20px;font:12px var(--font-num);color:var(--mocha);margin:2px 0 0 45px}
  .market-chart-note{font-size:11px;color:var(--mocha);text-align:right;margin-top:-3px}
  .home-market-grid { display:grid; grid-template-columns:minmax(0,1.15fr) minmax(300px,.85fr); gap:16px; align-items:start; }
  .home-panel { min-width:0; background:rgba(251,246,236,.58); border:1px solid var(--grounds); border-radius:var(--radius-page); padding:16px; box-shadow:var(--shadow); }
  .home-panel .qhead { max-width:none; margin:0 0 12px; }
  .home-panel .regime-box,.home-panel .home-overview,.home-panel .home-section-note,.home-panel .updnote { max-width:none; }
  .home-panel .home-overview { grid-template-columns:1fr; margin-bottom:10px; }
  .home-panel .home-env { box-shadow:none; background:rgba(255,255,255,.52); }
  .home-panel .home-section-note { margin:0 2px; }
  .home-action-panel { padding:0; border:0; border-radius:0; background:transparent; box-shadow:none; }
  .home-action-panel .qhead { max-width:none; margin:14px 0 8px; }
  .home-action-panel .home-section-note { max-width:none; margin:0 0 12px; }
  .home-action-panel .home-actions { max-width:none; grid-template-columns:1fr 1fr; }
  #home .baro-box { max-width:none; margin:0; }
  #home > .qhead { max-width:920px; }
  @media(max-width:560px){
    .home-overview,.home-actions { grid-template-columns:1fr; }
    .home-env { padding:12px 14px; }
    .market-now-hero { padding:17px 18px; }.market-now-title h1{font-size:27px}.market-now-badge{padding:6px 13px}
    .market-now-grid,.market-return-grid,.breadth-grid { grid-template-columns:1fr; }.market-return-stats{grid-template-columns:minmax(0,1fr) 108px}.market-return-participation,.market-return-med{padding:12px}.market-return-count b{font-size:24px}.market-return-quartiles{grid-template-columns:repeat(2,minmax(0,1fr))}.market-return-quartile i{font-size:10px}.market-return-stddev{grid-template-columns:1fr;grid-template-areas:"label" "value" "hint";justify-items:center;text-align:center;gap:4px}.market-return-stddev>b,.market-return-stddev>small{text-align:center}.market-return-moments{grid-template-columns:1fr;justify-items:stretch}.market-return-moment{text-align:center}
    .market-chart-head{align-items:flex-start;flex-direction:column}.market-periods{width:100%}.market-periods button{flex:1;padding:7px 5px}
    .home-market-grid { grid-template-columns:1fr; gap:12px; }
    .home-panel { padding:12px; border-radius:var(--radius-container); }
    .home-action-panel { padding:0; border-radius:0; }
    .home-action-panel .home-actions { grid-template-columns:1fr; }
  }
  @media(max-width:620px){
    .ind-row summary { grid-template-columns:1fr auto; }
    .ind-row summary .ind-num:nth-of-type(n+3) { display:none; }
    .ind-leader { grid-template-columns:1fr repeat(2,62px); }
    .ind-leader span:nth-child(3) { display:none; }
    .ind-quad { grid-template-columns:1fr; }
  }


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
  .margin-5y-grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; margin-top:14px; }
  .margin-5y-stat { min-width:0; padding:10px 11px; border:1px solid var(--grounds); border-radius:var(--radius-element); background:var(--milk); }
  .margin-5y-stat span { display:block; color:var(--mocha); font-size:12px; }
  .margin-5y-stat b { display:block; margin-top:3px; color:var(--espresso); font:700 18px var(--font-num); }
  .margin-5y-stat small { display:block; margin-top:2px; color:var(--mocha); font:11px var(--font-num); }
  .margin-5y-note { margin-top:8px; color:var(--mocha); font-size:11.5px; line-height:1.65; }
  @media(max-width:480px){.margin-5y-grid{grid-template-columns:1fr}.margin-5y-stat{display:grid;grid-template-columns:1fr auto;align-items:center;gap:2px 10px}.margin-5y-stat b{grid-row:1 / span 2;grid-column:2}.margin-5y-stat small{grid-column:1}}
  .concl { margin:12px 0; padding:14px 16px; border-radius:var(--radius-element); font-size:17px;
           font-weight:700; line-height:1.8; }
  .concl.red { background:rgba(203,75,58,.1); color:var(--up); border-left:5px solid var(--up); }
  .concl.blue { background:rgba(198,138,62,.12); color:var(--caramel-2); border-left:5px solid var(--caramel); }
  .concl.gray { background:var(--milk); color:var(--mocha); border-left:5px solid var(--grounds); }
  .site-footer { max-width:1180px; margin:0 auto; padding:0 18px calc(28px + env(safe-area-inset-bottom)); text-align:center;
                 color:var(--mocha); font-size:12px; line-height:1.8; }
  .site-footer a { color:var(--caramel-2); text-decoration:none; font-weight:700; }
  .site-footer a:hover { text-decoration:underline; }
  .site-version { margin-top:6px; font-size:11px; opacity:.68; letter-spacing:.02em; }

  /* 2026-09 島嶼式介面：依 tw-stock-cafe-islands.html 重整首頁與本日菜單。 */
  /* 島嶼色票：static/tokens.css 的 [data-market="tw"]。 */
  body{background:radial-gradient(1200px 600px at 10% -10%,var(--page-glow) 0%,transparent 55%),radial-gradient(900px 500px at 100% 0%,var(--page-edge) 0%,transparent 50%),var(--milk)}
  .wrap{max-width:1440px;padding:92px 24px 40px}
  /* 桌機頂欄：與主頁同色的 fixed 獨立區塊，內容需在其下方保留空間。 */
  @media(min-width:761px){
    #appTopbar{
      position:fixed;z-index:110;top:0;left:0;right:0;display:flex;align-items:center;gap:14px;
      height:72px;padding:0 16px;background:var(--milk);border:0;box-shadow:none
    }
    #appTopbar #menuBtn,#appTopbar #topBrand,#appTopbar #topBtns{position:static;top:auto;left:auto;right:auto;z-index:auto}
    #appTopbar #menuBtn{order:0;flex:0 0 46px}
    #appTopbar #topBrand{order:1;flex:0 1 250px;min-width:180px}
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
    #appTopbar #topBtns{order:3;flex:0 0 auto;margin-left:auto}
    .wrap{padding-top:92px}
  }
  #topBrand{position:fixed;z-index:97;top:19px;left:76px;display:block;color:var(--espresso);line-height:1.1}
  #topBrand b{display:block;font:800 20px var(--font-brand)}
  #topBrand small{display:block;margin-top:5px;color:var(--mocha);font:500 11px var(--font-body);letter-spacing:.04em}
  #menuBtn{background:radial-gradient(circle at 30% 30%,#4A3A2A,#24362C);box-shadow:0 10px 24px rgba(36,54,44,.18)}
  #sidebar{top:16px;bottom:16px;left:-350px;width:320px;height:auto;padding:16px;background:var(--foam);border:0;border-radius:var(--radius-page);box-shadow:var(--shadow);z-index:150}
  #sidebar.open{left:16px}
  #overlay{z-index:140;background:rgba(36,54,44,.28);backdrop-filter:blur(2px)}
  .menu-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;margin-bottom:8px;padding:2px 4px 8px}
  #sidebar .sbTitle{position:static;font:800 21px var(--font-brand)}
  .menu-head p{margin:6px 0 0;color:var(--mocha);font-size:12px;line-height:1.5}
  /* 帳號狀態只用於確認入口首頁的登入結果；不是第二個登入入口。 */
  .member-status{display:flex;align-items:center;gap:9px;margin:10px 0 0;padding:8px 9px;
    border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--milk);color:var(--espresso)}
  .member-status-avatar{position:relative;display:grid;place-items:center;flex:0 0 32px;width:32px;height:32px;
    overflow:hidden;border-radius:50%;background:#E6D4B9;color:var(--caramel-2);font-size:15px;font-style:normal}
  .member-status-avatar img{display:block;width:100%;height:100%;object-fit:cover}
  .member-status-copy{display:grid;min-width:0;gap:1px;line-height:1.3}
  .member-status-copy b{overflow:hidden;color:var(--espresso);font:800 12px var(--font-body);text-overflow:ellipsis;white-space:nowrap}
  .member-status-copy small{overflow:hidden;color:var(--mocha);font:400 10.5px/1.35 var(--font-body);text-overflow:ellipsis;white-space:nowrap}
  .member-status[data-signed="1"]{background:#EDF2E9;border-color:rgba(61,90,69,.22)}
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
  .nav-section{padding:14px 8px 5px;color:var(--mocha);font:800 11px var(--font-body);letter-spacing:.14em}
  .nav-more{margin:4px 0 0;padding:0;border:0;background:transparent}
  .nav-more>summary{list-style:none;cursor:pointer;padding:14px 8px 5px;color:var(--mocha);font:800 11px var(--font-body);letter-spacing:.14em}
  .nav-more>summary::-webkit-details-marker{display:none}
  .nav-more>summary::after{content:" ▾"}
  .nav-more[open]>summary{margin-bottom:2px}
  .nav-more-toggle{width:100%;appearance:none;border:0;background:transparent;text-align:left;cursor:pointer;padding:14px 8px 5px;color:var(--mocha);font:800 11px var(--font-body);letter-spacing:.14em}
  .nav-more-toggle::after{content:" ▾"}
  .nav-more.open>.nav-more-toggle::after{content:" ▴"}
  .nav-more-body{display:none}
  .nav-more.open>.nav-more-body{display:block}
  .navitem,.menu-action{width:100%;padding:10px 8px;border:0;border-left:0;border-radius:var(--radius-element);background:transparent;text-align:left;text-decoration:none;font:inherit}
  .navitem:hover{background:#F4EAD8}.navitem.active{background:#24362C;color:#F7F1E6;border-left:0}
  .navitem.active small{color:#F7F1E6;opacity:.78}
  .navitem i{width:28px;margin-right:10px;vertical-align:top;font-size:16px}
  .navitem b{font:800 14px var(--font-body)}
  .navitem small{padding-left:38px;margin-top:2px;color:var(--mocha);font:400 11px/1.4 var(--font-body)}
  /* 「今日市場」和分享各有自己的可點區；文字保留完整，不把副標硬切成省略號。 */
  .nav-home-row{display:grid;grid-template-columns:minmax(0,1fr) 58px;gap:6px;align-items:stretch}
  .nav-home-row>.navitem{width:auto;min-width:0}
  .nav-home-row>.navitem b,.nav-home-row>.navitem small{white-space:nowrap}
  .nav-home-share{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;
    min-width:0;padding:7px 4px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--milk);
    color:var(--espresso);text-align:center;text-decoration:none;font:800 11px/1.15 var(--font-body)}
  .nav-home-share i{font-style:normal;font-size:18px;line-height:1;color:var(--caramel-2)}
  .nav-home-share:hover{border-color:var(--caramel);background:#F4EAD8}
  #home{max-width:1180px}
  #home .brandhead{display:block;padding:0 0 14px;text-align:left}
  #home .brandhead .cup,#home .brandhead .btitle,#home .brandhead .bsub,#home .brandhead .bstatus{display:none}
  #home .brandhead .bpromise{max-width:none;margin:0 0 0 54px;padding:0;color:var(--mocha);font:500 14px/1.7 var(--font-head)}
  .home-dashboard{grid-template-columns:minmax(0,1.4fr) minmax(290px,.9fr);gap:14px;align-items:stretch}
  .home-dashboard .market-now-hero{grid-column:1/-1;order:1}
  .home-dashboard .market-view-toggle{grid-column:1/-1;order:2;margin:0}
  .home-dashboard .home-industry{grid-column:1/-1;order:7}
  .home-dashboard .home-action-panel{grid-column:1/-1;order:8}
  /* Desktop island panel: follow the strong-stock card's live content width.
     Never cap this panel with a fixed size; it must expand with the user's desktop viewport. */
  .home-dashboard .home-industry{box-sizing:border-box;width:100%;max-width:none;margin:0 0 14px;justify-self:stretch}
  .home-dashboard .market-returns-card,.home-dashboard .market-breadth-card,.home-dashboard .market-chart-card,.home-dashboard .home-industry,.home-dashboard #baroBox{grid-column:1/-1}
  #home:not(.market-data-view) .market-now-read,#home:not(.market-data-view) .market-home-links,#home:not(.market-data-view) .market-returns-card,#home:not(.market-data-view) .market-breadth-card,#home:not(.market-data-view) #marketDetails{display:none!important}
  #home.market-data-view #baroBox{display:block;pointer-events:auto}
  #home.market-data-view #baroBox>summary{pointer-events:auto;cursor:pointer;position:relative;z-index:1}
  #home.market-data-view #baroBox>summary>*{pointer-events:none}
  #home.market-data-view #baroBox[open]>.pgintro-b{display:block}
  .market-view-toggle{margin:0}
  .market-view-toggle button{border:1px solid var(--grounds);border-radius:var(--radius-full);background:var(--foam);color:var(--mocha);padding:6px 12px;cursor:pointer;font:700 12px var(--font-body);box-shadow:var(--shadow)}
  .market-now-read{margin:12px 0 0;color:var(--mocha);font:500 15px/1.7 var(--font-body)}
  .market-home-links{display:flex;flex-wrap:wrap;gap:10px 18px;margin:14px 0 0}
  .market-home-links a{color:var(--caramel-2);font:800 13px var(--font-body);text-decoration:none}
  .home-actions,.home-action-panel .home-actions{grid-template-columns:1fr;gap:14px}
  /* Keep the strong-stock card full-width on desktop; the mobile 560px limit is not a desktop layout rule. */
  .home-action-panel .home-screen{box-sizing:border-box;width:100%;max-width:none;margin:0}
  .card,.market-data-card,.market-now-hero,.home-screen,.pgintro{border:0;border-radius:var(--radius-page);box-shadow:var(--shadow);background:var(--foam)}
  .market-chart-card,.market-now-hero,.market-data-card{padding:18px}
  .market-chart-card{min-height:300px}.market-chart-card #homeIndexChart{margin-top:12px}
  /* 首頁大標：放大加粗，與內文明顯分層 */
  #home .market-chart-head h2,#home .market-data-card>h2,#home .home-industry-head h2{
    margin:0 0 12px;padding-left:0;border-left:0;font:900 20px/1.25 var(--font-head);color:var(--espresso);letter-spacing:.02em}
  #home .market-chart-head{margin-bottom:10px;align-items:flex-start}
  #home .market-chart-head h2{margin-bottom:0;flex:1;min-width:0}
  #home .market-now-title h1{font:900 24px/1.2 var(--font-head);letter-spacing:.02em}
  #home .hs-head>b{font:900 20px/1.2 var(--font-head);color:var(--espresso)}
  #home .hs-meta{display:block;margin:8px 0 0;font:500 13px/1.55 var(--font-body);color:var(--mocha)}
  #home .hs-list{margin-top:8px;font:400 13px/1.65 var(--font-body);color:var(--mocha)}
  #home .hs-go{margin-top:10px;font:800 13px var(--font-body);color:var(--caramel-2)}
  #home .home-industry-head{margin-bottom:12px;align-items:baseline}
  #home .home-industry-head>span{font:700 12px var(--font-body);color:var(--caramel-2);white-space:nowrap}
  #home .home-industry-list{font:400 13px/1.55 var(--font-body);color:var(--mocha)}
  #home .island-shortcut>b{font:900 19px/1.25 var(--font-head);color:var(--espresso)}
  #home .island-shortcut>span{margin:10px 0;font:400 13px/1.7 var(--font-body);color:var(--mocha)}
  #home .market-return-card>header{font:800 13px/1.4 var(--font-head);color:var(--espresso)}
  #home .market-chart-note,#home .market-scope-note,#home .breadth-legend{font-weight:400;color:var(--mocha)}
  #home .baro-box>summary{font:900 18px/1.35 var(--font-head);color:var(--espresso)}
  #home .brandhead .bpromise{font:500 14px/1.7 var(--font-body);color:var(--mocha)}
  .home-screen{padding:18px}.hs-n{font-size:38px;color:#24362C}
  .home-industry{padding:18px;background:linear-gradient(180deg,var(--foam),#F6EAD6);border:0!important;border-radius:var(--radius-page);box-shadow:var(--shadow)}
  /* 產業速報預設展開，仍可點收合；不要再藏進市場狀態裡。 */
  .home-industry>summary{cursor:pointer;list-style:none}
  .home-industry>summary::-webkit-details-marker{display:none}
  .home-industry:not([open])>:not(summary){display:none}
  .home-industry:not([open])>.home-industry-head{margin-bottom:0}
  #home .home-industry>summary h2{margin:0}
  .home-industry-toggle{display:inline-flex;align-items:center;gap:4px;border:1px solid var(--grounds);border-radius:var(--radius-full);background:var(--foam);color:var(--mocha)!important;padding:6px 12px;font:700 12px var(--font-body)!important;box-shadow:var(--shadow);white-space:nowrap}
  .home-industry .fold-open{display:none}
  .home-industry[open] .fold-closed{display:none}
  .home-industry[open] .fold-open.q-zh,.home-industry[open] .fold-open.q-en{display:inline}
  .home-industry-more{display:inline-block;margin-top:12px;color:var(--caramel-2);font:800 13px var(--font-body);text-decoration:none}
  .home-industry-list span{background:#FFF;border-radius:var(--radius-element)}
  .market-now-hero{background:linear-gradient(180deg,var(--foam),#F6EAD6)}
  .market-now-title h1::after{display:none}
  .market-now-badge{background:#24362C;color:#F7F1E6}
  .market-return-card,.breadth-row{border:0;background:#FFF}
  /* 夜間主題不要被上面的日間白色卡片覆蓋：整個市場回顧區統一深綠底。 */
  .home-shortcuts{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:14px}
  .island-shortcut{display:flex;min-height:150px;flex-direction:column;padding:18px;border-radius:var(--radius-page);background:linear-gradient(180deg,var(--foam),#F6EAD6);box-shadow:var(--shadow);color:var(--espresso);text-decoration:none}
  .island-shortcut em{margin-top:auto;color:var(--caramel-2);font:800 13px var(--font-body);font-style:normal}
  .app-tabs{background:rgba(255,250,242,.94);border:0;border-radius:var(--radius-page) var(--radius-page) 0 0;box-shadow:0 -8px 30px rgba(60,42,20,.1)}
  @media(min-width:1024px){
    /* 桌機 100% 直接呈現原本瀏覽器 125% 的閱讀比例；平板與手機不套用。 */
    body{zoom:1.25}
    .market-return-quartiles>em{font-size:11.5px;line-height:1.5}
    .market-return-quartile{padding:8px 5px}
    .market-return-quartile b{font-size:11.5px}
    .market-return-quartile i{font-size:11px;line-height:1.45}
  }
  @media(min-width:761px){
    /* 展開後指數圖才需要吃滿高度；預設第一屏不顯示圖表。 */
  }
  /* 桌機資料工作區：保留文字說明的閱讀寬度，只有需要比較、篩選與看圖的頁面展開。 */
  @media(min-width:1024px){
    #p1,#pstructure,#pind,#pstock{max-width:1180px;margin-left:auto;margin-right:auto}
    #p1>.pgintro,#pstructure>.pgintro,#pind>.pgintro,#pstock>.pgintro{max-width:760px}

    /* 強勢股篩選：四組條件並列成可掃讀的兩欄工作區，結果表格吃滿整個可用寬度。
       標題／說明／篩選／結果共用同一條工作區左緣，避免 760 與 1180 兩套寬度錯位。 */
    #p1>.ptitle,#p1>.pgintro,#p1>.screen-summary,#p1>.screen-presets,#p1>.screen-grid,#p1>.screen-advanced,
    #p1>.screen-tools,#p1>.screen-runbar,#p1>.status,#p1>#result1{max-width:none;margin-left:0;margin-right:0}
    #p1>.screen-summary[style]{display:block!important}
    #p1>.screen-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;align-items:stretch}
    #p1>.screen-grid>.card{max-width:none;min-width:0;min-height:184px}
    #p1>.screen-grid>.card label.opt{max-width:100%}
    #p1>.screen-grid .screen-select{width:100%;max-width:none}
    #p1>#modeCard{grid-column:1/-1}
    /* 進階條件：不要用 2 欄 grid 把 Round 3 大 pill 拉成半寬長條。 */
    #p1>.screen-advanced .pgintro-b{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:flex-start}
    #p1>.screen-advanced .pgintro-b>.opt{max-width:100%}
    #p1>.screen-advanced .pgintro-b>div{flex:1 1 100%}
    #p1>.screen-runbar{justify-content:flex-end}
    #p1>.screen-runbar .gobtn{flex:0 1 360px}
    #p1>#result1 .resfilter{padding:0}
    #p1>#result1 .resfilter-primary{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px 16px;align-items:center}
    #p1>#result1 .resfilter .rfgroup{display:grid;grid-template-columns:auto minmax(0,1fr);align-items:center;gap:8px 10px;min-width:0}
    #p1>#result1 .resfilter select{width:100%;min-width:0;max-width:none}

    /* ⚠ 飆股結構桌機：控制列四欄、主按鈕靠右、結果全寬；價格口徑維持窄欄閱讀。勿改回窄欄。 */
    #pstructure>.card,.structure-screen-controls{max-width:none}
    .structure-screen-controls{grid-template-columns:repeat(4,minmax(0,1fr))}
    #pstructure>.gobtn{max-width:360px;margin-left:auto}
    #pstructure>#structureScreenResult,#pstructure>.status{max-width:none}
    #pstructure>.screen-summary{max-width:560px}

    /* 產業：左側保留篩選脈絡，右側給四象限與排名充分的比較寬度。 */
    #pind>.card{max-width:none}
    #pind>.card:first-of-type{display:grid;grid-template-columns:minmax(270px,.72fr) minmax(0,1.28fr);gap:0 22px;align-items:start}
    #pind>.card:first-of-type .ind-kind-tabs{grid-column:1;grid-row:1}
    #pind>.card:first-of-type .ind-search{grid-column:1;grid-row:2}
    #pind>.card:first-of-type .ind-taxonomy-meta{grid-column:1;grid-row:3}
    #pind>.card:first-of-type>h2{grid-column:2;grid-row:1;margin-bottom:12px}
    #pind>.card:first-of-type .ind-quad{grid-column:2;grid-row:2 / span 2;grid-template-columns:repeat(2,minmax(0,1fr));align-self:stretch}
    /* 與美股 /industries 相同：預設展開的篩選列放在排名上方、吃滿卡片寬度；勿改回左側篩選欄。 */
    #pind>.card:nth-of-type(2){display:block}
    #pind>.card:nth-of-type(2) .ind-filter-tools{position:static;top:auto;width:100%;box-sizing:border-box}
    #pind .ind-row summary{grid-template-columns:minmax(190px,1.55fr) repeat(4,minmax(86px,.72fr))}
    #pind .ind-leader{grid-template-columns:minmax(0,1fr) repeat(3,minmax(78px,96px))}

    /* 個股：價格強弱先橫向比較，圖表與趨勢／產業／基本面在同一個工作面完成閱讀。 */
    #pstock>#stockStatus{max-width:1180px}
    #stockDetail{max-width:1180px;margin:0 auto;display:grid;grid-template-columns:minmax(0,1.28fr) minmax(320px,.92fr);grid-template-areas:
      "hero hero"
      "outlook outlook"
      "metrics metrics"
      "chart trend"
      "chart industry"
      "chart fundamentals"
      "quarters quarters"
      "eps eps"
      "peers peers";gap:14px}
    #stockDetail>.card{max-width:none;min-width:0;margin:0}
    #stockDetail>.card:first-child{grid-area:hero}
    /* 未來展望插在標題卡後面；價格強弱用 class 指定，不能用 nth-child，否則會被擠到最底下。 */
    #stockDetail>.stock-outlook-card{grid-area:outlook}
    #stockDetail>.stock-strength-card{grid-area:metrics}
    #stockDetail>.stock-chart{grid-area:chart;display:flex;flex-direction:column;min-height:540px;position:relative;overflow:visible}
    #stockDetail>.stock-chart svg{flex:1;min-height:0;height:100%}
    /* 保留原行情列的空間，避免上移 tooltip 後改變折線圖高度。 */
    #stockDetail>.stock-chart::after{content:"";display:block;min-height:22px;margin-top:6px}
    #stockDetail>.stock-chart>.stock-chart-hover-read{position:absolute;top:16px;right:18px;bottom:auto;left:auto;transform:none;margin-top:0!important;width:max-content;max-width:calc(100% - 220px);text-align:right;overflow-wrap:anywhere;pointer-events:none;z-index:5}
    #stockDetail>.stock-trend-card{grid-area:trend}
    #stockDetail>.stock-industry-card{grid-area:industry}
    #stockDetail>.stock-fundamentals-card{grid-area:fundamentals}
    #stockDetail>.stock-quarter-card{grid-area:quarters}
    #stockDetail>.stock-eps-forecast-card{grid-area:eps}
    #stockDetail>.stock-eps-forecast-card .stock-metrics{grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}
    #stockDetail>.stock-peers-card{grid-area:peers}
    #pstock .stock-facts{grid-template-columns:1fr}
    #pstock .stock-facts div{gap:18px}

    /* 利率與購買力：三國摘要同列、兩張殖利率圖並排；教學文字維持窄欄。 */
    #pmac{max-width:1180px;margin-left:auto;margin-right:auto}
    #pmac>.pgintro,#pmac>.card{max-width:760px}
    #macroBox{max-width:none}
    #macroBox .macro-countries .card,#macroBox .macro-yields .card{max-width:none;margin:0}
    #macroBox>.card{max-width:none}
    #macroBox>.status{max-width:none;margin:8px 0 14px}
    .macro-countries,.macro-yields{display:grid;gap:14px;margin:0 0 14px}
    .macro-countries{grid-template-columns:repeat(auto-fit,minmax(240px,1fr))}
    .macro-countries .macro-grid{grid-template-columns:1fr}
    .macro-yields{grid-template-columns:repeat(2,minmax(0,1fr));align-items:stretch}
    .macro-yields>.yield-card{height:100%}

    /* 文章區：桌機改兩欄卡片，單篇正文仍走獨立頁的閱讀寬度。 */
    #pm{max-width:1180px;margin-left:auto;margin-right:auto}
    #pm>.card{max-width:none}
    #pm .alinks{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
    #pm .alinks li{border:1.5px solid var(--grounds);border-radius:var(--radius-container);background:var(--milk);margin:0}
    #pm .alinks li:first-child{border-top:1.5px solid var(--grounds)}
    #pm .alinks a{padding:14px 16px;height:100%;box-sizing:border-box}

    /* 我的績效：左欄基本設定＋逐月填寫、右欄挑戰大盤。
       用獨立 .tw-compare 兩欄（align-items:start），不要讓大盤結果跨列撐高左欄，否則逐月填寫會往下跑。 */
    #p7{max-width:1180px;margin-left:auto;margin-right:auto}
    #p7>.card:first-of-type{max-width:760px}
    #p7 .tw-compare{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(280px,.95fr);gap:14px;align-items:start}
    #p7 .tw-compose>.card,#p7 .tw-market-card{max-width:none;margin-left:0;margin-right:0}
    #p7 .tw-compose>.gobtn{max-width:360px;margin-left:auto}

    /* 長期成長股：基準卡與排名列表展開，名單兩欄掃讀。 */
    #pgrow{max-width:1180px;margin-left:auto;margin-right:auto}
    #pgrow>.pgintro{max-width:760px}
    #pgrow>#resultGrow,#pgrow>#resultGrow .card{max-width:none}
    #pgrow .growlist{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px 16px}
    #pbeat{max-width:1180px;margin-left:auto;margin-right:auto}
    #pbeat>.pgintro{max-width:760px}
    #pbeat>#resultBeat,#pbeat>#resultBeat .card{max-width:none}
    #pbeat .beatlist{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px 16px}

    /* 風控管理：自選區全寬，結果卡兩欄並列。 */
    #p8{max-width:1180px;margin-left:auto;margin-right:auto}
    #p8>.pgintro{max-width:760px}
    #p8>.card,#p8>#rkResult{max-width:none}
    #rkResult{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:14px}
    #rkResult .rk-card{max-width:none;margin:0}

    /* 正2 逐月績效：整頁閱讀欄置中，不要貼左吃滿 1440。 */
    #p11{max-width:720px;margin-left:auto;margin-right:auto}
    #p11>.pgintro,#p11>#resultLev,#p11 .scard,#p11>#resultLev>.card{max-width:720px;margin-left:auto;margin-right:auto}
    #p11 .pgintro-b p{text-align:center}
  }
  @media(max-width:760px){
    /* 手機頂欄：與主頁同色的獨立 logo 列，fixed 避免內容滑動重疊 */
    #appTopbar{
      position:fixed;z-index:110;top:0;left:0;right:0;display:flex;align-items:center;gap:8px;
      min-height:56px;padding:calc(10px + env(safe-area-inset-top)) 14px 12px;
      background:var(--milk);border:0;border-bottom:0;box-shadow:none
    }
    #desktopStockSearch{display:none!important}
    .wrap{padding:calc(74px + env(safe-area-inset-top)) 12px calc(96px + env(safe-area-inset-bottom))}
    #pm .alinks{display:grid;grid-template-columns:1fr;gap:12px;margin-top:14px}
    #pm .alinks li{border:1.5px solid var(--grounds);border-radius:var(--radius-container);background:var(--foam);margin:0}
    #pm .alinks li:first-child{border-top:1.5px solid var(--grounds)}
    #pm .alinks a{padding:14px 16px;border-radius:var(--radius-container)}
    #topBrand{position:static;top:auto;left:auto;z-index:auto;flex:1;min-width:0;order:1}
    #topBrand b{
      font:800 21px/1.15 var(--font-brand);letter-spacing:.04em;color:var(--espresso);
      white-space:nowrap;overflow:hidden;text-overflow:ellipsis
    }
    #topBrand small{display:none!important}
    #topBtns{position:static;top:auto;right:auto;z-index:auto;order:2;gap:6px}
    #topBtns #themeBtn,#topBtns #langBtn{display:none}
    #topArticlesLink,#topMenuLink{height:40px;padding:0 12px;box-shadow:none;font-size:13px}
    #mktBtn{
      width:40px;min-width:40px;height:40px;padding:0;justify-content:center;box-shadow:none;
      background:transparent;border-color:var(--grounds)
    }
    #mktBtn span{display:none}
    #menuBtn{
      position:static;top:auto;left:auto;z-index:auto;order:0;display:flex!important;flex:0 0 40px;
      width:40px;height:40px;margin:0;
      background:radial-gradient(circle at 30% 28%, #5A4030, #24362C);
      box-shadow:0 6px 14px rgba(36,54,44,.18)
    }
    #themePicker{top:50%;right:auto;left:50%;width:min(260px,calc(100% - 40px));transform:translate(-50%,-50%);z-index:140}
    #sidebar{top:12px;bottom:82px;left:-110%;width:calc(100% - 24px);border-radius:var(--radius-page)}#sidebar.open{left:12px}
    #home .brandhead{padding:4px 0 12px}#home .brandhead .bpromise{margin:0;font-size:13px;line-height:1.65}
    #home .market-chart-head h2,#home .market-data-card>h2,#home .home-industry-head h2{font-size:21px;margin-bottom:12px}
    #home .hs-head>b,#home .island-shortcut>b{font-size:20px}
    #home .market-now-title h1{font-size:23px}
    #home .baro-box>summary{font-size:18px}
    #home .hs-meta,#home .hs-list,#home .island-shortcut>span,#home .home-industry-list{font-size:12.5px}
    .home-dashboard{grid-template-columns:1fr;gap:12px}
    .home-dashboard .market-chart-card,.home-dashboard .home-action-panel,.home-dashboard .market-now-hero,.home-dashboard .market-view-toggle,.home-dashboard .home-industry,.home-dashboard .market-returns-card,.home-dashboard .market-breadth-card,.home-dashboard #baroBox{grid-column:1;grid-row:auto}
    .market-chart-card{min-height:0}.market-chart-card,.market-now-hero,.market-data-card{padding:16px}
    .home-actions,.home-action-panel .home-actions{gap:12px}
    .home-shortcuts{grid-template-columns:1fr;gap:12px;margin-top:12px}.island-shortcut{min-height:0;padding:16px}
    /* 近二十／六十日行情卡：手機布局交給上方 max-width:560px（與美股同：單欄卡片＋左右統計），
       勿在 ≤760 覆寫成兩欄並排或把上漲家數／中位報酬改直向堆疊。 */
  }

  /* 首頁底部與側欄共用同一個今日菜單文案視窗。 */
  .daily-menu-share { display:block; margin-top:16px; }
  .home-daily-share-card { display:flex; align-items:center; justify-content:space-between; gap:18px;
      padding:18px 20px; border:1px solid var(--grounds); border-radius:var(--radius-container);
      background:var(--foam); box-shadow:var(--shadow); }
  .home-daily-share-copy b { display:block; color:var(--espresso); font:900 18px/1.35 var(--font-head); }
  .home-daily-share-copy span { display:block; margin-top:4px; color:var(--mocha); font-size:13px; line-height:1.6; }
  .home-daily-share-button { appearance:none; flex:0 0 auto; min-height:44px; padding:0 18px;
      border:1px solid var(--caramel); border-radius:var(--radius-element); background:var(--caramel); color:#fff;
      cursor:pointer; font:800 14px var(--font-body); box-shadow:0 7px 18px rgba(117,76,42,.16); }
  .home-daily-share-button:hover { background:var(--caramel-2); border-color:var(--caramel-2); }
  .daily-menu-template,.daily-menu-actions button { appearance:none; border:0;
      cursor:pointer; font:800 14px var(--font-body); }
  .daily-menu-dialog[hidden] { display:none !important; }
  .daily-menu-dialog { position:fixed; z-index:330; inset:0; display:grid; place-items:center; padding:20px;
      background:rgba(51,36,26,.56); }
  .daily-menu-dialog-card { width:min(100%,670px); max-height:min(760px,calc(100dvh - 40px)); display:flex;
      flex-direction:column; padding:20px; overflow:hidden; border:1px solid var(--grounds); border-radius:var(--radius-page);
      background:var(--foam); box-shadow:0 28px 68px rgba(51,36,26,.34); }
  .daily-menu-dialog-head { display:flex; align-items:flex-start; justify-content:space-between; gap:16px; }
  .daily-menu-dialog-head h2 { margin:0; color:var(--espresso); font:900 22px/1.3 var(--font-head); }
  .daily-menu-dialog-head p { margin:5px 0 0; color:var(--mocha); font-size:13px; line-height:1.6; }
  .daily-menu-close { appearance:none; flex:0 0 38px; width:38px; height:38px; border:1px solid var(--grounds);
      border-radius:50%; background:transparent; color:var(--mocha); cursor:pointer; font-size:24px; line-height:1; }
  .daily-menu-close:hover { border-color:var(--caramel); color:var(--espresso); }
  .daily-menu-templates { display:flex; gap:8px; margin:18px 0 10px; }
  .daily-menu-template { flex:1; min-height:42px; padding:0 12px; border:1px solid var(--grounds); border-radius:var(--radius-element);
      background:var(--milk); color:var(--mocha); }
  .daily-menu-template[aria-pressed="true"] { border-color:var(--caramel); background:var(--caramel); color:#fff; }
  .daily-menu-text { width:100%; min-height:300px; resize:vertical; box-sizing:border-box; padding:14px;
      border:1px solid var(--grounds); border-radius:var(--radius-element); background:#fffdf9; color:var(--espresso);
      font:14px/1.65 var(--font-body); white-space:pre-wrap; }
  .daily-menu-actions { display:flex; align-items:center; justify-content:flex-end; gap:9px; margin-top:12px; }
  .daily-menu-actions button { min-height:42px; padding:0 15px; border:1px solid var(--grounds); border-radius:var(--radius-element);
      background:transparent; color:var(--espresso); }
  .daily-menu-actions button.primary { border-color:var(--caramel); background:var(--caramel); color:#fff; }
  .daily-menu-actions button:hover { border-color:var(--caramel-2); }
  .daily-menu-status { min-height:20px; margin:10px 2px 0; color:var(--mocha); font-size:12px; }
  @media(max-width:560px){
    .home-daily-share-card { align-items:stretch; flex-direction:column; padding:16px; }
    .home-daily-share-button { width:100%; }
    .daily-menu-dialog { padding:12px; }
    .daily-menu-dialog-card { max-height:calc(100dvh - 24px); padding:16px; border-radius:var(--radius-page); }
    .daily-menu-dialog-head h2 { font-size:20px; }
    .daily-menu-text { min-height:275px; font-size:13px; }
    .daily-menu-actions { display:grid; grid-template-columns:1fr 1fr; }
    .daily-menu-actions button { width:100%; padding:0 8px; }
  }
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
  @media(max-width:560px){
    .kurtosis-guide-dialog{padding:12px}
    .kurtosis-guide-card{padding:16px;border-radius:var(--radius-container)}
    .kurtosis-guide-actions button{width:100%}
  }
  /* 桌機咖啡館外觀：與美股同名區塊共用版面，/tw 與 /us 在桌機上要像同一家店。手機維持原樣。 */
  @media(min-width:761px){
    #home .home-industry-head h2 span{font:inherit;color:inherit}
    #psearch>.pgintro{max-width:760px;margin:0 auto 14px;padding:0;background:transparent;box-shadow:none}
    #psearch>.pgintro p{margin:0;color:var(--mocha);font-size:14px;line-height:1.7;text-align:center}
  }
  @media(min-width:1024px){
    /* 拉回篩選與強勢股篩選共用同一個 1180 兩欄條件工作區。 */
    #p3{max-width:1180px;margin-left:auto;margin-right:auto}
    #p3>.pgintro{max-width:760px}
    #p3>.pullback-screen-grid,#p3>.screen-summary,#p3>.screen-tools,#p3>.status,#p3>#result3{max-width:none;margin-left:0;margin-right:0}
    #p3>.pullback-screen-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;margin-bottom:14px;align-items:stretch}
    #p3>.pullback-screen-grid>.card{max-width:none;min-width:0;min-height:184px;margin:0}
    #p3>.gobtn{max-width:360px;margin-right:0}
    /* RS 指數與均線扣抵法：和美股同一個 1180 工作區；扣抵的兩張條件卡並排。 */
    #p9{max-width:1180px;margin-left:auto;margin-right:auto}
    #p9>.card{max-width:none}
    #p10{max-width:1180px;margin-left:auto;margin-right:auto}
    #p10.page.show{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;align-items:start}
    #p10>:not(.card){grid-column:1/-1}
    #p10>.card{max-width:none;margin:0}
    #p10>.pgintro{width:100%;max-width:760px;justify-self:center}
    #p10>.gobtn{width:100%;max-width:360px}
  }
</style>
<script>
/* 判斷是不是在 App（TWA／加入主畫面）裡開啟。兩個地方要用：
   1. AdSense：政策不允許廣告出現在 App 內（App 內廣告須用 AdMob）
   2. 美股切換鈕：只有連到「不同網域」時才隱藏。合併站的 /us/ 與台股同來源，
      manifest scope 已涵蓋全站，App 內可直接切換且不會冒出網址列。
   在 <head> 就把 class 掛到 <html>，CSS 才來得及在畫面出現前隱藏，
   不會閃一下才消失。 */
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
      return;
    }
    var s = document.createElement('script');
    s.async = true;
    s.src = 'https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=ca-pub-4558422800482658';
    s.crossOrigin = 'anonymous';
    document.head.appendChild(s);
  } catch (e) {}
})();
</script>
</head>
<body>

<!-- 品牌啟動畫面：系統 splash 同色系 → 殼／骨架先出現，內容就緒後淡出 -->
<div id="bootSplash" role="status" aria-live="polite" aria-label="台股咖啡館載入中">
  <div class="boot-inner">
    <img src="/icon-192.png?v=3" width="72" height="72" alt="" decoding="async" fetchpriority="high">
    <div class="boot-title">台股咖啡館</div>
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
  var minMs = 480;   // 至少留一點品牌啟動時間，銜接系統 splash
  var maxMs = 2200;  // 最長不擋操作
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

<!-- 離線文字只有在健康檢查連續失敗後才由 JavaScript 放入，避免誤判與爬蟲誤讀。 -->
<div id="networkNotice" class="pwa-notice" role="status" aria-live="polite"></div>
<div id="updateNotice" class="pwa-notice" role="status" aria-live="polite">
  <span>台股咖啡館已有新版本。</span><button id="updateAppBtn">立即更新</button>
</div>

<header id="appTopbar">
<div id="topBrand" aria-label="台股咖啡館">
  <b data-i18n="brand.name">台股咖啡館</b>
  <small><span class="q-zh">全部功能都在「菜單」</span><span class="q-en" style="display:none">Every tool is on the Menu page</span></small>
</div>
<div id="desktopStockSearch" role="search">
  <input id="desktopStockSearchInput" type="search" autocomplete="off" inputmode="search" aria-label="搜尋股票代號或公司名稱" placeholder="搜尋 2330、台積電…">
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
<div id="themePicker" role="dialog" aria-label="咖啡館外觀">
  <div class="theme-picker-title"><span class="q-zh">選擇咖啡館外觀</span><span class="q-en" style="display:none">Choose café theme</span></div>
  <button class="theme-choice" data-theme-choice="auto"><span class="theme-swatches theme-swatches-auto"><i style="background:#EFE7D8"></i><i style="background:#3D5A45"></i><i style="background:#1A130E"></i><i style="background:#E8A468"></i></span><span><b><span class="q-zh">跟隨系統</span><span class="q-en" style="display:none">Match system</span></b><small><span class="q-zh">白天京都喫茶、晚上深夜烘焙</span><span class="q-en" style="display:none">Kyoto by day, dark roast at night</span></small></span><span class="theme-check"></span></button>
  <button class="theme-choice" data-theme-choice="b"><span class="theme-swatches"><i style="background:#F3EFE2"></i><i style="background:#42664C"></i><i style="background:#A45E2A"></i><i style="background:#FFFDF7"></i></span><span><b><span class="q-zh">B・京都喫茶</span><span class="q-en" style="display:none">B · Kyoto Kissaten</span></b><small><span class="q-zh">茶綠・奶油・銅色</span><span class="q-en" style="display:none">Tea green, cream, copper</span></small></span><span class="theme-check"></span></button>
  <button class="theme-choice" data-theme-choice="d"><span class="theme-swatches"><i style="background:#F5EAE5"></i><i style="background:#98574C"></i><i style="background:#7B6752"></i><i style="background:#FFF9F5"></i></span><span><b><span class="q-zh">D・玫瑰摩卡</span><span class="q-en" style="display:none">D · Rose Mocha</span></b><small><span class="q-zh">玫瑰・可可・柔和暖色</span><span class="q-en" style="display:none">Rose, cocoa, warm tones</span></small></span><span class="theme-check"></span></button>
  <button class="theme-choice" data-theme-choice="dark"><span class="theme-swatches"><i style="background:#1A130E"></i><i style="background:#8FC7A2"></i><i style="background:#E8A468"></i><i style="background:#2A1F18"></i></span><span><b><span class="q-zh">深夜烘焙</span><span class="q-en" style="display:none">Dark Roast</span></b><small><span class="q-zh">深焙咖啡・暖光・護眼深色</span><span class="q-en" style="display:none">Deep roast, warm light, easy on the eyes</span></small></span><span class="theme-check"></span></button>
</div>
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
    <div class="bm-msg" id="bmMsg">準備中…</div>
    <div class="bar" id="bmBarWrap" style="display:none"><div id="bmBar" style="width:0%"></div></div>
    <div class="bm-pct" id="bmPct" style="display:none">0%</div>
  </div>
</div>
<nav id="sidebar">
  <header class="menu-head"><div><div class="sbTitle" data-i18n="nav.menu">本日菜單</div><p data-i18n="nav.menu.sub">全部功能從這裡進出。首頁只是開胃菜。</p><div class="member-status" id="scMemberStatus" data-signed="0" role="status" aria-live="polite"><span class="member-status-avatar" aria-hidden="true"><img id="scMemberAvatar" alt="" hidden><span id="scMemberAvatarFallback">☕</span></span><span class="member-status-copy"><b id="scMemberName">尚未登入</b><small id="scMemberDetail">請從入口首頁使用 Google 登入</small></span></div></div><button id="menuCloseBtn" type="button" aria-label="關閉選單" data-i18n-aria="nav.close">×</button></header>
  <div class="nav-section" data-i18n="nav.sec.today">今天</div>
  <div class="nav-home-row">
    <a class="navitem active" data-page="home" href="__HOME_HREF__"><i>☀️</i><b data-i18n="nav.baro">今日市場</b><small data-i18n="nav.baro.sub">大盤、寬度、相對中位數</small></a>
    <a class="nav-home-share" id="menuDailyShareBtn" href="__HOME_HREF__?share=1" aria-label="分享今日菜單"><i aria-hidden="true">↗</i><span class="q-zh">分享</span><span class="q-en" style="display:none">Share</span></a>
  </div>
  <button class="navitem menu-action nav-lang" id="menuLangBtn" type="button"><i>EN</i><b data-i18n="nav.lang">Language</b><small data-i18n="nav.lang.sub">中文 / English</small></button>
  <a class="navitem" href="__US_CAFE_URL__"><i>🇺🇸</i><b data-i18n="nav.us">美股咖啡館</b><small data-i18n="nav.us.sub">同一套菜單的另一間店</small></a>
  <div class="nav-section" data-i18n="nav.sec.picks">選股</div>
  <a class="navitem" data-page="p1" href="/screener"><i>🔥</i><b data-i18n="nav.screen">強勢股篩選</b><small data-i18n="nav.screen.sub">市值前300、多頭排列、站上10日線</small></a>
  <a class="navitem" data-page="pind" href="/industries"><i>🧱</i><b data-i18n="nav.industry">產業分析</b><small data-i18n="nav.industry.sub">動能擴散・產業領先股</small></a>
  <a class="navitem" data-page="pstructure" href="/breakout-structure"><i>🏗️</i><b data-i18n="nav.structure">飆股結構</b><small data-i18n="nav.structure.sub">6個月～5年・U型底與杯柄</small></a>
  <a class="navitem" data-page="p3" href="/pullback"><i>⭐</i><b data-i18n="nav.pull">拉回篩選</b><small data-i18n="nav.pull.sub">收盤回到均線 ±3%</small></a>
  <a class="navitem" data-page="p9" href="/pro/rs"><i>🏆</i><b data-i18n="nav.proRs">RS 指數</b><small data-i18n="nav.proRs.sub">市場相對強弱排名</small></a>
  <a class="navitem" data-page="pbeat" href="/outperform"><i>🏁</i><b><span class="q-zh">跑贏大盤</span><span class="q-en" style="display:none">Beating the TAIEX</span></b><small><span class="q-zh">市值前300・5／10／20／60日</span><span class="q-en" style="display:none">Top 300 · 5/10/20/60 days</span></small></a>
  <a class="navitem" data-page="pcanslim" href="/canslim"><i>🌱</i><b data-i18n="nav.canslim">CAN SLIM</b><small data-i18n="nav.canslim.sub">歐尼爾成長股七條件</small></a>
  <a class="navitem" href="/active-etfs"><i>📊</i><b><span class="q-zh">主動式 ETF 報酬</span><span class="q-en" style="display:none">Active ETF returns</span></b><small><span class="q-zh">前五名・淨值・持股</span><span class="q-en" style="display:none">Top five, NAV and holdings</span></small></a>
  <div class="nav-section" data-i18n="nav.sec.learn">教學</div>
  <a class="navitem" data-page="pm" href="/member"><i>📚</i><b data-i18n="nav.member">文章區</b><small data-i18n="nav.member.sub">投資教學與交流</small></a>
  <div class="nav-more">
  <button class="nav-more-toggle" type="button" aria-expanded="false" data-i18n="nav.more">更多</button>
  <div class="nav-more-body">
  <a class="navitem" data-page="p10" href="/deduction"><i>📐</i><b data-i18n="nav.deduct">均線扣抵法</b><small data-i18n="nav.deduct.sub">季線與半年線何時追上</small></a>
  <a class="navitem" data-page="pmac" href="/macro"><i>🏦</i><b data-i18n="nav.macro">利率與購買力</b><small data-i18n="nav.macro.sub">台美日公債・台灣 CPI</small></a>
  <a class="navitem" data-page="p11" href="/consolidation"><i>🧭</i><b data-i18n="nav.lev">正 2 逐月績效</b><small data-i18n="nav.lev.sub">00631L・實際倍數</small></a>
  <a class="navitem" data-page="p8" href="/risk"><i>🛡️</i><b data-i18n="nav.risk">風控管理</b><small data-i18n="nav.risk.sub">ATR・波動・換手・Beta</small></a>
  <a class="navitem" data-page="pgrow" href="/growth"><i>🌱</i><b data-i18n="nav.grow">長期成長股</b><small data-i18n="nav.grow.sub">十年累計・年化報酬</small></a>
  <a class="navitem" data-page="p7" href="/twr"><i>📈</i><b data-i18n="nav.twr">我的績效</b><small data-i18n="nav.twr.sub">年化報酬與大盤對比</small></a>
  <button class="navitem menu-action" id="menuThemeBtn" type="button"><i>☕</i><b data-i18n="nav.theme">外觀</b><small data-i18n="nav.theme.sub">切換店面配色</small></button>
  <a class="navitem" data-page="p6" href="/about"><i>📖</i><b data-i18n="nav.help">關於我</b><small data-i18n="nav.help.sub">理念與工具說明</small></a>
  <button id="installPwaNav" class="navitem" type="button"><i>📲</i><b data-i18n="nav.install">安裝手機 App</b><small data-i18n="nav.install.sub">加入主畫面，像 App 一樣開啟</small></button>
  </div>
  </div>
</nav>

<div id="installModal" hidden role="dialog" aria-modal="true" aria-labelledby="installTitle">
  <div class="install-card">
    <h2 id="installTitle">安裝台股咖啡館</h2>
    <p id="installHelp">安裝後可從手機主畫面直接開啟。</p>
    <div class="install-actions">
      <button id="installCancel" type="button">稍後再說</button>
      <button id="installConfirm" class="primary" type="button">安裝</button>
    </div>
  </div>
</div>

<div class="wrap">

<!-- ============ 菜單首頁 ============ -->
<div class="page show" id="home">
  <div class="brandhead">
    <div class="cup">☕</div>
    <h1 class="btitle" data-i18n="brand.name">台股咖啡館</h1>
    <div class="bsub" data-i18n="home.sub">Stock Coffee · 本日供應</div>
    <p class="bpromise" data-i18n="home.promise">不是告訴你買哪一檔，而是告訴你今天該怎麼打這場仗。</p>
    <div class="bstatus" id="bstatus">
      <span class="dot"></span>
      <span class="stat" id="bstat">OPEN</span>
      <span class="sep">·</span>
      <span id="bdate">今日營業</span>
    </div>
  </div>
  <script>
  (function(){
    var W=['日','一','二','三','四','五','六'];
    function pad(n){return (n<10?'0':'')+n;}
    function local(){
      var t=new Date(new Date().toLocaleString('en-US',{timeZone:'Asia/Taipei'}));
      var wd=t.getDay(), mins=t.getHours()*60+t.getMinutes();
      var d=pad(t.getMonth()+1)+'/'+pad(t.getDate())+'（'+W[wd]+'）';
      var weekday=(wd>=1&&wd<=5), open=weekday&&mins>=540&&mins<=810;
      var L=(localStorage.getItem('lang')||'zh')==='en';
      if(open) return {stat:'OPEN',closed:false,text:(L?'Open today ':'今日營業 ')+d};
      if(weekday) return {stat:'CLOSED',closed:true,text:(L?'Market closed ':'已收盤 ')+d};
      return {stat:'CLOSED',closed:true,text:(L?'Holiday ':'今日休市 ')+d};
    }
    function apply(o){
      var box=document.getElementById('bstatus'); if(!box) return;
      document.getElementById('bstat').textContent=o.stat;
      document.getElementById('bdate').textContent=o.text;
      box.classList.toggle('closed', !!o.closed);
    }
    function en(o){
      /* 後端回傳中文，英文模式下轉換前綴（日期部分保留） */
      if((localStorage.getItem('lang')||'zh')!=='en') return o;
      var map={'今日營業':'Open today','已收盤':'Market closed','今日休市':'Holiday'};
      var txt=o.text||'';
      for(var k in map){ if(txt.indexOf(k)===0){ txt=map[k]+txt.slice(k.length); break; } }
      return {stat:o.stat, closed:o.closed, text:txt};
    }
    function upd(){
      fetch('/api/market-status').then(function(r){return r.json();})
        .then(function(o){ apply(en(o&&o.stat?o:local())); })
        .catch(function(){ apply(en(local())); });
    }
    window.refreshMarketStatus = upd;   /* 切換語言時重新渲染 */
    if(document.readyState!=='loading') upd();
    else document.addEventListener('DOMContentLoaded', upd);
    setInterval(upd,60000);
  })();
  </script>

  <!-- ============ 今日市場（原「大盤晴雨表」，2026-08 併入首頁）============
       第一屏只放戰況＋今日強勢股；σ／IQR／峰度／寬度／指數要按鈕才展開。 -->
  <div class="home-dashboard">
  __HOME_MARKET_DASHBOARD__

  <section class="home-action-panel">
  <div class="home-actions">
    __HOME_SCREEN__
  </div>
  </section>

  <p class="market-view-toggle"><button type="button" id="marketViewBtn"><span class="q-zh">展開今日市場</span><span class="q-en" style="display:none">Show today's market</span></button></p>

  <details class="card home-industry" id="homeIndustryFold" open>
    <summary class="home-industry-head">
      <h2><span class="q-zh">產業速報</span><span class="q-en" style="display:none">Sector brief</span></h2>
      <span class="home-industry-toggle"><span class="fold-closed q-zh">展開</span><span class="fold-open q-zh">收合</span><span class="fold-closed q-en" style="display:none">Show</span><span class="fold-open q-en" style="display:none">Hide</span></span>
    </summary>
    <div id="homeIndustryBrief" class="home-industry-list"><span>整理產業強弱與領先股中…</span></div>
    <a class="home-industry-more" href="/industries"><span class="q-zh">完整分析 →</span><span class="q-en" style="display:none">Full analysis →</span></a>
  </details>

  <!-- 融資 details 不能自己 display:none：收合層揭開後 native <details> 會點不開。 -->
  <div id="marketDetails">
  <details class="pgintro baro-box" id="baroBox">
    <summary data-i18n="baro.open">大盤融資張數</summary>
    <div class="pgintro-b"><div class="status" id="status2"></div><div id="result2"></div></div>
  </details>
  </div>

  __CBC_POLICY_PANEL__
  </div>

  <div class="home-shortcuts">
    <a class="island-shortcut" href="/pullback"><b><span class="q-zh">飆股拉回找買點</span><span class="q-en" style="display:none">Pullback entries</span></b><span><span class="q-zh">收盤回到均線 ±3%；等強勢股回頭，而不是追在最高點。</span><span class="q-en" style="display:none">Close back within ±3% of a moving average — wait for leaders to come back, instead of chasing highs.</span></span><em><span class="q-zh">進拉回頁 →</span><span class="q-en" style="display:none">Open pullback →</span></em></a>
    <a class="island-shortcut" href="/active-etfs"><b><span class="q-zh">主動式 ETF</span><span class="q-en" style="display:none">Active ETFs</span></b><span><span class="q-zh">查看主動式基金報酬排名、淨值走勢與最新持股。</span><span class="q-en" style="display:none">Explore active ETF returns, NAV trends and latest holdings.</span></span><em><span class="q-zh">進主動式 ETF 頁 →</span><span class="q-en" style="display:none">Open active ETFs →</span></em></a>
  </div>

  <section class="support-cafe-card" aria-label="支持這家咖啡館">
    <div>
      <p class="support-cafe-kicker"><span class="q-zh">支持這家咖啡館</span><span class="q-en" style="display:none">Support the café</span></p>
      <p class="support-cafe-copy"><span class="q-zh">所有主要功能都會維持免費。若工具或內容對你有幫助，歡迎請我喝杯咖啡；支持完全自願，不影響任何功能、權限或投資建議。</span><span class="q-en" style="display:none">All core features stay free. If the tools or research have helped, you are welcome to buy the café a coffee. Support is optional and never changes features, access, or investment guidance.</span></p>
    </div>
    <a class="support-cafe-link" href="__BUY_ME_A_COFFEE_URL__" target="_blank" rel="noopener noreferrer"><span class="q-zh">☕ 支持這家咖啡館</span><span class="q-en" style="display:none">☕ Support the café</span></a>
  </section>

  __HOME_DAILY_MENU_SHARE__

</div>

<!-- ============ 文章區 ============ -->
<div class="page" id="pm">
  <h2 class="ptitle" data-i18n="pm.title">文章區</h2>

  <div class="card">
    <h2 data-i18n="pm.art">投資看法・入門教學</h2>
    <div style="font-size:15px;color:#555;line-height:1.9">
      <span data-i18n="pm.artNote">免費公開，內容陸續補上。</span>
    </div>
    <div id="artList">__ART_LINKS__</div>
  </div>
</div>

<!-- ============ 長期成長股列表 ============ -->
<div class="page" id="pgrow">
  <h2 class="ptitle" data-i18n="grow.title">長期成長股列表</h2>
  <details class="pgintro">
    <summary data-i18n="grow.introT">十年下來，誰真的漲上去了</summary>
    <div class="pgintro-b" data-i18n-html="grow.intro"><p>這裡列出<b>市值前 300 大上市與上櫃</b>普通股<b>固定回溯十年</b>的累計漲幅與年化報酬率，可以依兩者任一排序。所有個股用<b>同一個起跑點</b>，累計漲幅才能互相比較——若改用各自的上市日，期間長短不同，排名就沒有意義。</p><p><b>價格採證交所與櫃買除權息結果還原</b>，把除權息、減資、面額變更造成的價格斷點都調整回去，等同於「配息立刻以除息參考價再投入」。這件事影響很大：台積電未還原是十年 +1,231%，還原後是 <b>+1,598%</b>，差了 367 個百分點——<b>用原始收盤價算長期漲幅會嚴重低估</b>。</p><p><b>⚠️ 這份清單回答的是「現在的大公司過去十年漲了多少」，不是「十年前該買什麼」。</b>股票池是<b>今天</b>的前 300 大：十年前還很小、後來長大的公司被預先放進來，十年前很大、後來衰退掉出榜外的則完全看不到。這叫存活者偏誤加前視偏誤，會讓整份清單看起來比實際好很多。</p><p><b>⚠️ 個股含息、加權指數不含息</b>，這個口徑差異對個股有利——贏過大盤的部分有一塊來自這裡，不全是選股。</p><p><b>年數欄位要跟年化一起看。</b>上市不滿十年的個股會標示實際年數；短期間內一段暴漲會被年化放大成很誇張的數字。</p></div>
  </details>
  <div class="status" id="statusGrow"></div>
  <div id="resultGrow"></div>
</div>

<!-- ============ 跑贏大盤 ============ -->
<div class="page" id="pbeat">
  <h2 class="ptitle"><span class="q-zh">跑贏大盤個股</span><span class="q-en" style="display:none">Stocks Beating the TAIEX</span></h2>
  <details class="pgintro">
    <summary><span class="q-zh">同一段交易日，誰比加權指數漲得多</span><span class="q-en" style="display:none">Same trading days — who did better than the TAIEX</span></summary>
    <div class="pgintro-b"><div class="q-zh"><p>這裡把<b>市值前 300 大上市與上櫃</b>普通股近 <b>5、10、20、60 個交易日</b>的報酬，與<b>加權指數同一段交易日</b>的報酬相比，列出跑贏大盤的個股，並依<b>超額報酬</b>（個股報酬 − 指數報酬）排序。</p><p><b>短期與中期要一起看。</b>只在 5 日跑贏多半是短線反彈；勾選「多個期間都跑贏」可以只留下 20 日與 60 日也同時強於大盤的股票，篩出持續強勢的名單。</p><p><b>⚠️ 個股採還原收盤（含息），加權指數是價格指數（不含息）。</b>除息旺季時，跑贏的一小部分來自配息。停牌或最後收盤日不是最新交易日的股票不列入比較。這是已實現報酬的整理，不是買進訊號。</p></div><div class="q-en" style="display:none"><p>This page compares the <b>5-, 10-, 20- and 60-trading-day</b> returns of Taiwan's <b>300 largest listed and OTC</b> common stocks with the <b>TAIEX over the same trading days</b>, listing the names that beat the market sorted by <b>excess return</b> (stock return − index return).</p><p><b>Read short and medium periods together.</b> Beating the index over 5 days alone is often a bounce; tick “all selected periods” to keep only stocks that also beat it over 20 and 60 days.</p><p><b>⚠️ Stocks use adjusted closes (dividends included); the TAIEX is a price index.</b> During dividend season part of the edge comes from dividends. Suspended stocks or stocks without the latest close are excluded. Realised returns only — not a buy signal.</p></div></div>
  </details>
  <div class="status" id="statusBeat"></div>
  <div id="resultBeat"></div>
</div>

<!-- ============ 無風險利率 ============ -->
<div class="page" id="pmac">
  <h2 class="ptitle" data-i18n="pmac.title">利率與購買力</h2>
  <details class="pgintro">
    <summary data-i18n="pmac.introT">投資賺 10%，購買力不一定增加 10%</summary>
    <div class="pgintro-b" data-i18n-html="pmac.intro"><p>帳面上的報酬是<b>名目報酬</b>。真正能多買多少東西，還要考慮通膨；而承擔股票波動之前，也應先問：同一筆錢放在低風險公債，可以得到多少報酬？</p><p>公債殖利率提供一條比較基準。投資報酬減去相同幣別、相近期間的公債利率，才是承擔額外風險換來的<b>超額報酬</b>。例如股票賺 10%，同期無風險利率若為 4%，風險溢酬粗估約為 6%，不是完整的 10%。</p><p><b>台灣本年度累積 CPI</b>比較最新 CPI 與去年 12 月；<b>近五年</b>與<b>近十年累積 CPI</b>則比較最新月份與五年／十年前同月。<b>兩個期間都要看</b>：近五年年化約 2.4%、近十年約 1.6%，因為 2021～2023 那波通膨被算滿五年、卻被十年稀釋——<b>用哪一個當基準，會得到不同的實質報酬結論</b>，請挑跟你持有期間相近的那一個。實質購買力應使用「(1＋名目報酬) ÷ (1＋同期通膨率) − 1」計算。</p></div>
  </details>
  <div class="card" style="padding:14px 16px">
    <div style="font-size:13px;color:#555;line-height:1.8">
      <span data-i18n="pmac.disc">殖利率為年率；CPI 是期間累積漲幅、不是年化數字。跨幣別比較還包含匯率風險；資料不代表保本，也不構成投資建議。</span>
    </div>
  </div>

  <div id="macroBox"></div>

  <div class="card">
    <h2 data-i18n="pmac.why">為什麼要關注公債利率？</h2>
    <div class="artbody" style="border-top:0;padding-top:0;margin-top:0" data-i18n-html="pmac.whyBody">
      <p>公債殖利率不是只屬於債券投資人的數字。它是資金的機會成本，也是股票、房貸、公司融資與信用市場估值的共同底座。殖利率上升，未來現金流折回今天的價值通常下降；殖利率下降，金融條件通常較寬鬆，但也可能反映市場正在擔心景氣。</p>
      <h3>2Y：市場看 Fed 接下來要怎麼做</h3>
      <p>2 年期對未來幾次升降息與通膨預期特別敏感。它快速上升，常代表市場把利率「更高、更久」重新計價；快速下降，則常代表降息預期升溫或經濟風險增加。</p>
      <h3>10Y：全球金融市場的重要定價基準</h3>
      <p>10 年期是全球最重要的長期折現率之一。股票估值、公司融資、房貸與信用利差都會受到它影響，因此 10Y 突破或跌破長期區間，往往不只是債市事件。</p>
      <h3>30Y：美國長期信用、財政與無風險資產回報</h3>
      <p>30 年期把視線拉到長期通膨、財政赤字、債券供給與期限風險。30Y 突然上升，可能表示市場要求更高的長期補償；快速下降，則可能反映避險需求或長期成長預期轉弱。單一訊號不能直接等同買賣建議，應和 2Y、10Y 及殖利率曲線一起看。</p>
    </div>
  </div>

  <div class="card">
    <h2 data-i18n="pmac.src">資料來源與授權</h2>
    <div style="font-size:13px;color:#555;line-height:1.85" data-i18n-html="pmac.sources">
      台灣 2 年期與 10 年期資料取自證券櫃檯買賣中心「公債殖利率曲線」，為債券等殖
      成交系統（EBTS）的成交量加權平均殖利率；若該年期當日沒有可用資料，頁面可能暫不顯示。<br><br>
      台灣 CPI 取自行政院主計總處「消費者物價基本分類指數」總指數原始值（民國 110 年＝100）。
      本年度累積 CPI＝最新指數 ÷ 去年 12 月指數 − 1；近五年／近十年累積 CPI＝最新指數 ÷ 五年／十年前同月指數 − 1。皆為期間累積漲幅，不是年化值。<br><br>
      美國 2 年期、10 年期與 30 年期資料直接取自美國財政部 Daily Treasury Par Yield Curve Rates。
      三年圖的關鍵區間以期間內第 20／80 百分位估算，僅供辨識相對位置。
      （<a href="https://home.treasury.gov/resource-center/data-chart-center/interest-rates" target="_blank" rel="noopener" style="color:var(--primary)">U.S. Treasury</a>）。
    </div>
  </div>
</div>

<!-- ============ 產業分析 ============ -->
<div class="page" id="pind">
  <h2 class="ptitle" data-i18n="industry.title">產業分析</h2>
  <details class="pgintro" open>
    <summary data-i18n="industry.introT">資金集中在哪裡，漲勢有沒有擴散？</summary>
    <div class="pgintro-b" data-i18n-html="industry.intro"><p>這一頁把證交所的大分類拆成<b>細產業</b>與可一股多標籤的<b>概念題材</b>，並保留官方產業供對照。每組使用<b>20／60 日報酬中位數</b>、上漲家數、站上季線比例及前三檔正報酬集中度，確認強勢是否擴散，而不是只看一兩檔領先股。</p><p>展開群組可查看每檔股票的<b>分類理由</b>；概念題材也會列出常一起出現的題材與重疊比例。細產業與題材是人工核准的研究標籤，只用在本頁；其他篩選與個股頁仍維持證交所分類。題材至少 3 檔才排名，股票池是今日前 300 大，含存活者偏誤，所有結論只回顧過去。</p></div>
  </details>
  <div class="card">
    <div class="ind-kind-tabs" id="indKindTabs"><button class="on" data-kind="subindustry" data-i18n="industry.subindustry">細產業</button><button data-kind="theme" data-i18n="industry.theme">概念題材</button><button data-kind="official" data-i18n="industry.official">證交所產業</button></div>
    <label class="ind-search"><input id="indSearch" type="search" autocomplete="off" placeholder="搜尋產業、題材、股票名稱或代號" aria-label="搜尋產業、題材或股票"><span class="ind-search-count" id="indSearchCount"></span></label>
    <div class="ind-taxonomy-meta" id="indTaxonomyMeta"></div>
    <h2 data-i18n="industry.quad">強弱四象限</h2><div id="indQuad" class="ind-quad"><div class="status" data-i18n="industry.loading">載入中…</div></div>
  </div>
  <div class="card"><h2 data-i18n="industry.rank">產業強弱排名</h2>
    <details class="ind-filter-tools" id="indFilterTools" open><summary><span class="ind-filter-summary" id="indFilterSummary">篩選 0 項</span><span class="ind-filter-sort" id="indFilterSort">20 日動能 ↓</span></summary><div class="ind-filter-body">
      <div class="resfilter ind-structure-filter"><span class="rflabel" data-i18n="flt.structure">飆股結構</span>
        <select id="indStructureFilter"><option value="">不限</option><option value="developing">結構發展中</option><option value="near">結構接近完成</option><option value="matched">結構符合</option><option value="all_stages">全部結構候選</option><option value="qualified">符合或接近完成</option></select>
        <span class="rflabel" data-i18n="industry.relevance">關聯程度</span><select id="indRelevanceFilter"><option value="">全部關聯</option><option value="important">核心＋重要</option><option value="core">只看核心</option></select>
        <span class="rflabel" data-i18n="industry.structureNote">只篩群組與股票清單；動能統計仍以完整樣本計算。</span>
      </div>
      <div class="ind-tabs" id="indTabs">
        <button class="on" data-sort="median20" data-i18n="industry.m20">20日動能</button><button data-sort="median60" data-i18n="industry.m60">60日趨勢</button>
        <button data-sort="win20_pct" data-i18n="industry.win">上漲比例</button><button data-sort="above60_pct" data-i18n="industry.above">站上季線</button><button data-sort="newhigh_pct" data-i18n="industry.high">創新高</button>
      </div>
    </div></details>
    <div class="status" id="indStatus"></div><div id="indRank" class="ind-rank"></div>
  </div>
</div>

<!-- ============ 個股分析 ============ -->
<div class="page" id="pstock">
  <h2 class="ptitle" data-i18n="stock.title">個股分析</h2>
  <details class="pgintro"><summary data-i18n="stock.introT">把價格、趨勢、產業與基本面放在同一頁</summary><div class="pgintro-b" data-i18n-html="stock.intro"><p>所有內容都來自已發生的收盤資料，用來理解個股目前的位置，不構成買賣建議，也不預測未來。</p></div></details>
  <div class="status" id="stockStatus" data-i18n="stock.loading">讀取個股資料…</div><div id="stockDetail"></div>
</div>

<!-- ============ 選單一：強勢股篩選 ============ -->
<div class="page" id="p1">
  <h2 class="ptitle" data-i18n="p1.title">強勢股篩選</h2>
  <details class="pgintro">
    <summary data-i18n="p1.introT">用均線找出「現在正在漲」的股票</summary>
    <div class="pgintro-b" data-i18n-html="p1.intro"><p>均線是一群人的平均成本。股價站上月線，代表這一個月買進的人平均在賺錢；跌破季線，代表這一季的買方普遍套牢。所以均線不預測未來，它告訴你市場參與者現在的處境——而處境會影響他們的行為。</p><p>這個功能從<b>上市與上櫃普通股</b>（不含 ETF、權證）市值前 150 或 300 大裡，篩出符合你設定的標的：可以指定站上或跌破 5、10、20、60 日均線，也可以直接用<b>均線排列</b>篩選——嚴格多頭（5MA＞10MA＞月線＞季線）代表越晚買的人成本越高卻還願意買，通常是趨勢正在走的股票。</p><p>篩完如果檔數太多，可用<b>產業</b>與<b>近期漲幅</b>等條件繼續縮小範圍；進階條件收在「更多條件」。<b>產業分布本身就是訊息</b>——如果三十檔裡有十二檔是同一個產業，那多半就是當下的主流題材。</p><p><b>適合誰</b>：持有數個月的動量交易者。如果你做當沖或隔日沖，這裡的收盤資料幫不上忙；如果你做長期價值投資，均線也不是你該看的東西。</p></div>
  </details>
  <div class="screen-summary" style="display:block" data-i18n="price.basisNote">價格口徑：目前收盤價保留證交所原始值；均線、近期報酬與 RS 使用官方公司行動因子還原後的收盤價。</div>

  <div class="screen-presets" id="screenPresets"><button data-preset="trend" data-i18n="screen.trend">🔥 趨勢強勢</button><button data-preset="early" data-i18n="screen.early">🌱 初步轉強</button><button data-preset="weak" data-i18n="screen.weak">🧊 弱勢觀察</button></div>
  <div class="screen-grid">
  <div class="card"><h2><span class="stepno">01</span><span data-i18n="step.universe">股票範圍</span></h2>
    <label class="opt"><input type="radio" name="universe" value="150"><span data-i18n="opt.u150">市值前150大</span></label>
    <label class="opt"><input type="radio" name="universe" value="300" checked><span data-i18n="opt.u300">市值前300大</span></label>
    <div class="screen-sub" data-i18n="step.days">篩選日數</div>
    <label class="opt"><input type="radio" name="days" value="1" checked><span data-i18n="opt.d1">近一日</span></label>
    <label class="opt"><input type="radio" name="days" value="3"><span data-i18n="opt.d3">近三日</span></label>
  </div>

  <div class="card"><h2><span class="stepno">02</span><span data-i18n="screen.trendCond">趨勢條件</span></h2>
    <div class="screen-sub" style="margin-top:0" data-i18n="step.ma">均線條件</div>
    <label class="opt"><input type="radio" name="ma" value="5"><span data-i18n="opt.ma5">五日線 (5MA)</span></label>
    <label class="opt"><input type="radio" name="ma" value="10" checked><span data-i18n="opt.ma10">十日線 (10MA)</span></label>
    <label class="opt"><input type="radio" name="ma" value="20"><span data-i18n="opt.ma20">月線 (20MA)</span></label>
    <label class="opt"><input type="radio" name="ma" value="60"><span data-i18n="opt.ma60">季線 (60MA)</span></label>
    <div class="screen-sub" data-i18n="step.dir">方向</div>
    <label class="opt"><input type="radio" name="direction" value="above" checked><span data-i18n="opt.above">站上</span></label>
    <label class="opt"><input type="radio" name="direction" value="below"><span data-i18n="opt.below">跌破</span></label>
  </div>

  <div class="card" id="modeCard" style="display:none"><h2 data-i18n="step.mode">符合方式（近三日）</h2>
    <label class="opt"><input type="radio" name="mode" value="any" checked><span data-i18n="opt.any">部分符合（三日內任一日符合）</span></label>
    <label class="opt"><input type="radio" name="mode" value="all"><span data-i18n="opt.all">完全符合（三日每日都符合）</span></label>
  </div>

  <div class="card"><h2><span class="stepno">03</span><span data-i18n="step.align">均線排列</span></h2>
    <label class="opt"><input type="radio" name="align" value="bull" checked><span data-i18n="opt.bull">嚴格多頭（5MA＞10MA＞月線＞季線）（用於飆股）</span></label>
    <label class="opt"><input type="radio" name="align" value="bear"><span data-i18n="opt.bear">嚴格空頭（5MA＜10MA＜月線＜季線）（用於長空）</span></label>
    <label class="opt"><input type="radio" name="align" value="lbull"><span data-i18n="opt.lbull">寬鬆多頭（5MA＞10MA＞月線）（用於長空短多）</span></label>
    <label class="opt"><input type="radio" name="align" value="lbear"><span data-i18n="opt.lbear">寬鬆空頭（5MA＜10MA＜月線）（用於短空長多）</span></label>
    <label class="opt"><input type="radio" name="align" value="tangle"><span data-i18n="opt.tangle">均線糾結（四線收斂於 5% 內）</span></label>
    <label class="opt"><input type="radio" name="align" value="none"><span data-i18n="opt.none">不限</span></label>
  </div>

  <div class="card"><h2><span class="stepno">04</span><span data-i18n="screen.structureFilter">飆股結構篩選</span></h2>
    <label class="screen-sub" for="structureFilter1" data-i18n="screen.structureFilterNote">獨立回溯 1～5 年長期整理，篩選符合或接近完成的股票</label>
    <select id="structureFilter1" class="screen-select"><option value="">不限</option><option value="developing">結構發展中</option><option value="near">結構接近完成</option><option value="matched">結構符合</option><option value="all_stages">全部結構候選</option><option value="qualified">符合或接近完成</option></select>
    <div style="font-size:12px;color:var(--mocha);margin-top:7px;line-height:1.7" data-i18n="screen.structureNote">回溯前高、最大回落、整理月數與突破時點，並顯示可拖曳平移的官方因子還原收盤價圖。</div>
  </div>
  </div>

  <details class="pgintro screen-advanced"><summary><span class="stepno">05</span><span data-i18n="screen.advanced">基本面與進階資料</span></summary><div class="pgintro-b">
    <label class="opt"><input type="checkbox" id="epsHalves1"><span data-i18n="screen.eps">追加近兩年 H1／H2 EPS</span></label>
    <label class="opt"><input type="checkbox" id="valuation1"><span data-i18n="screen.valuation">顯示本益比與殖利率</span></label>
    <label class="opt"><input type="checkbox" id="showRevM1"><span data-i18n="screen.revM">顯示本月YOY</span></label>
    <label class="opt"><input type="checkbox" id="showRevAcc1"><span data-i18n="screen.revAcc">顯示本年累積YOY</span></label>
    <div style="font-size:12px;color:var(--mocha);margin-top:7px;line-height:1.7" data-i18n="screen.epsNote">勾選後，每家公司名稱下方會出現可展開的半年度 EPS。</div>
    <div style="font-size:12px;color:var(--mocha);margin-top:4px;line-height:1.7" data-i18n="screen.valuationNote">本益比與殖利率預設不顯示；勾選後才載入並增加兩欄。</div>
    <div style="font-size:12px;color:var(--mocha);margin-top:4px;line-height:1.7" data-i18n="screen.revYoyNote">本月YOY與本年累積YOY預設不顯示；勾選後才在結果中增加欄位。</div>
  </div></details>

  <div class="screen-summary"><span><span data-i18n="screen.current">目前條件：</span><b id="screenSummary">市值前300大・近一日・站上10日線・嚴格多頭</b></span><button class="screen-clear" id="screenClear" data-i18n="screen.clear">清除</button></div>
  <div class="screen-tools" id="screenTools1"></div>
  <div class="screen-runbar"><button class="gobtn" id="go1" data-i18n="btn.screen">查看篩選結果</button></div>
  <button class="gobtn screen-mobile-run" id="go1Mobile" data-i18n="btn.screen">查看篩選結果</button>
  <div class="status" id="status1"></div>
  <div id="result1"></div>
</div>

<!-- ============ 選單三：飆股拉回找買點 ============ -->
<div class="page" id="p3">
  <h2 class="ptitle" data-i18n="p3.title">飆股拉回找買點</h2>
  <details class="pgintro">
    <summary data-i18n="p3.introT">等強勢股回頭，而不是追在最高點</summary>
    <div class="pgintro-b" data-i18n-html="p3.intro"><p>強勢股不會天天漲。上漲一段之後會有整理，而整理常常停在某條均線附近——因為那是一群人的平均成本，形成心理上的支撐。</p><p>這個功能找出<b>收盤價回到你指定均線 ±3% 範圍內</b>的個股。用意不是預測底部，是給你一個相對可控的進場位置：你不是追在最高點，萬一看錯，停損點也很明確（跌破那條均線）。</p><p>均線怎麼選看你的操作週期——短線看 10 日線，中線看月線或季線。搭配均線排列條件，可以只找「趨勢還在、只是短暫休息」的股票。</p></div>
  </details>
  <div class="screen-summary" style="display:block" data-i18n="price.basisNote">價格口徑：目前收盤價保留證交所原始值；均線、近期報酬與 RS 使用官方公司行動因子還原後的收盤價。</div>

  <div class="screen-grid pullback-screen-grid">
  <div class="card"><h2><span class="stepno">01</span><span data-i18n="step.universe">股票範圍</span></h2>
    <label class="opt"><input type="radio" name="universe3" value="150" checked><span data-i18n="opt.u150">市值前150大</span></label>
    <label class="opt"><input type="radio" name="universe3" value="300"><span data-i18n="opt.u300">市值前300大</span></label>
  </div>

  <div class="card"><h2><span class="stepno">02</span><span data-i18n="step.pullma">回測均線（近一日收盤回到該線 ±3%）</span></h2>
    <label class="opt"><input type="radio" name="ma3" value="5"><span data-i18n="opt.ma5">五日線 (5MA)</span></label>
    <label class="opt"><input type="radio" name="ma3" value="10"><span data-i18n="opt.ma10">十日線 (10MA)</span></label>
    <label class="opt"><input type="radio" name="ma3" value="20" checked><span data-i18n="opt.ma20">月線 (20MA)</span></label>
    <label class="opt"><input type="radio" name="ma3" value="60"><span data-i18n="opt.ma60">季線 (60MA)</span></label>
  </div>

  <div class="card"><h2><span class="stepno">03</span><span data-i18n="step.align3">均線排列</span></h2>
    <label class="opt"><input type="radio" name="align3" value="bull"><span data-i18n="opt.bull3">嚴格多頭（5MA＞10MA＞月線＞季線）</span></label>
    <label class="opt"><input type="radio" name="align3" value="bear"><span data-i18n="opt.bear3">嚴格空頭（5MA＜10MA＜月線＜季線）</span></label>
    <label class="opt"><input type="radio" name="align3" value="tangle"><span data-i18n="opt.tangle">均線糾結（四線收斂於 5% 內）</span></label>
    <label class="opt"><input type="radio" name="align3" value="none" checked><span data-i18n="opt.none">不限</span></label>
  </div>

  <div class="card"><h2><span class="stepno">04</span><span data-i18n="screen.advanced">基本面與進階資料</span></h2>
    <label class="opt"><input type="checkbox" id="epsHalves3"><span data-i18n="screen.eps">追加近兩年 H1／H2 EPS</span></label>
    <label class="opt"><input type="checkbox" id="valuation3"><span data-i18n="screen.valuation">顯示本益比與殖利率</span></label>
    <label class="opt"><input type="checkbox" id="showRevM3"><span data-i18n="screen.revM">顯示本月YOY</span></label>
    <label class="opt"><input type="checkbox" id="showRevAcc3"><span data-i18n="screen.revAcc">顯示本年累積YOY</span></label>
    <label class="opt"><input type="checkbox" id="structureHistory3"><span data-i18n="screen.structure">飆股前期結構回溯（1～5 年）</span></label>
    <div style="font-size:12px;color:var(--mocha);margin-top:7px;line-height:1.7" data-i18n="screen.epsExplain">H1 是上半年（Q1＋Q2），H2 是下半年（Q3＋Q4）。勾選後以可展開區塊呈現，手機與桌面都不會多出四個擁擠欄位。</div>
    <div style="font-size:12px;color:var(--mocha);margin-top:4px;line-height:1.7" data-i18n="screen.valuationNote">本益比與殖利率預設不顯示；勾選後才載入並增加兩欄。</div>
    <div style="font-size:12px;color:var(--mocha);margin-top:4px;line-height:1.7" data-i18n="screen.revYoyNote">本月YOY與本年累積YOY預設不顯示；勾選後才在結果中增加欄位。</div>
    <div style="font-size:12px;color:var(--mocha);margin-top:4px;line-height:1.7" data-i18n="screen.structureNote">回溯前高、最大回落、整理月數與突破時點，並顯示可拖曳平移的官方因子還原收盤價圖。長期資料只在勾選後載入。</div>
  </div>

  </div>
  <div class="screen-tools" id="screenTools3"></div>
  <button class="gobtn" id="go3" data-i18n="btn.screen">開始篩選</button>
  <div class="status" id="status3"></div>
  <div id="result3"></div>
</div>

<!-- ============ 飆股結構回測 ============ -->
<!-- ⚠ 高敏感區：#pstructure 篩選列／產業下拉／token fetch 經常被弄壞，改前對照美股同區並跑測試。 -->
<div class="page" id="pstructure">
  <h2 class="ptitle" data-i18n="structureScreen.title">飆股結構回測</h2>
  <details class="pgintro" open>
    <summary data-i18n="structureScreen.introT">回看前高、深度整理與重新轉強的完整路徑</summary>
    <div class="pgintro-b" data-i18n-html="structureScreen.intro"><p>從目前市值前 300 大台股中，以證交所公司行動因子還原後的收盤價，回看所選的最近 6 個月、1 年、2 年或 5 年。條件依序尋找重要前高、高點後至少 20% 回落、至少 3 個月整理，以及目前重新接近或突破前高。</p><p><b>結構階段是核心判斷：</b>回到前高 80%～90% 先列為橘色「結構發展中」，90%～98% 為黃色「結構接近完成」；到達前高 98% 且近 1～3 個月動能超過 30%，才轉為綠色「結構符合」。首次確認後仍會繼續追蹤；若再創波段高點、回落至少 20%，並隔至少 20 個交易日重新確認，就記為下一輪，不會只保留第一次。</p><p><b>圖形型態是附加分類：</b>預設「全部型態」不會因未辨識成 U 型底或杯柄而排除股票；只有主動選擇 U 型底、杯柄或兩者時，才套用型態篩選。</p><p>同時顯示右側低點、波動收縮及 20／60 日均線方向，所有日期都能用逐日無未來資料回放驗證。</p></div>
  </details>
  <div class="screen-summary" style="display:block" data-i18n="price.basisNote">價格口徑：目前收盤價保留證交所原始值；均線、近期報酬與 RS 使用官方公司行動因子還原後的收盤價。</div>
  <div class="structure-screen-controls">
    <label><span data-i18n="structureScreen.period">回測期間</span><select id="structurePeriod" class="screen-select"><option value="6m" data-i18n="structureScreen.6m">6 個月</option><option value="1y" data-i18n="structureScreen.1y">1 年</option><option value="2y" data-i18n="structureScreen.2y">2 年</option><option value="5y" selected data-i18n="structureScreen.5y">5 年</option></select></label>
    <label><span data-i18n="structureScreen.status">完成程度</span><select id="structureStatus" class="screen-select"><option value="developing" data-i18n="structureScreen.developing">結構發展中</option><option value="near" data-i18n="structureScreen.near">結構接近完成</option><option value="matched" data-i18n="structureScreen.matched">結構符合</option><option value="all_stages" selected data-i18n="structureScreen.allStages">全部結構候選</option><option value="qualified" data-i18n="structureScreen.qualified">符合或接近完成</option></select></label>
    <label><span data-i18n="structureScreen.pattern">型態（附加分類）</span><select id="structurePattern" class="screen-select"><option value="all" selected data-i18n="structureScreen.allPatterns">全部型態</option><option value="u" data-i18n="structureScreen.u">U 型底</option><option value="cup" data-i18n="structureScreen.cup">杯柄</option><option value="u_or_cup" data-i18n="structureScreen.both">U 型底或杯柄</option></select></label>
    <label><span data-i18n="structureScreen.industry">產業分類</span><select id="structureIndustry" class="screen-select"><option value="" selected data-i18n="structureScreen.allIndustries">全部產業</option></select></label>
  </div>
  <div class="card" id="structureDiagnoseCard" style="margin-top:12px">
    <div style="font-size:13px;line-height:1.7;margin-bottom:8px">
      <span class="q-zh"><b>查單股未入選原因</b>：輸入股票代號，直接檢查這檔的資料日期、結構階段與型態標籤，不會重新抓行情。</span>
      <span class="q-en" style="display:none"><b>Explain one stock</b>: enter a ticker to inspect its data date, structure stage and pattern labels without fetching market data.</span>
    </div>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <input id="structureDiagnoseCode" inputmode="numeric" maxlength="6" autocomplete="off"
             placeholder="例如 2303" style="flex:1;min-width:140px;padding:11px 12px;border:1px solid #d8cbbb;border-radius:var(--radius-element);font-size:15px">
      <button type="button" class="gobtn" id="structureDiagnoseRun" style="width:auto;margin:0;padding:10px 16px">
        <span class="q-zh">檢查未入選原因</span><span class="q-en" style="display:none">Explain</span>
      </button>
    </div>
    <div id="structureDiagnoseResult" style="font-size:13px;line-height:1.75;margin-top:8px;color:var(--mocha)"></div>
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
    <div class="pgintro-b q-zh"><p>這裡列出<b>元大台灣50正2（00631L）</b>最近兩年的逐月報酬，對照加權指數，並算出每個月的<b>實際倍數</b>。</p><p><b>累積報酬的倍數不會剛好是 2。</b>槓桿 ETF 每日再平衡，趨勢順的時候大於 2、來回震盪的時候小於 2——這叫路徑依賴。連續兩個月 +10%／−10%，大盤累積 −1%，兩倍卻是 −4%。</p><p>⚠️ 正2 追蹤的是<b>臺灣50指數</b>的單日正向兩倍，<b>不是加權指數兩倍</b>，成分也不同。所以「實際倍數」那一欄本來就不會乾淨；大盤月報酬接近 0 時分母太小，數字沒有意義，以「—」略過。</p></div>
    <div class="pgintro-b q-en" style="display:none"><p>Monthly returns for <b>Yuanta Taiwan 50 Bull 2X (00631L)</b> over the past two years, against the TAIEX, with the <b>realised multiple</b> for each month.</p><p><b>Cumulative returns are never exactly 2x.</b> Leveraged ETFs rebalance daily: the multiple exceeds 2 in a smooth trend and falls below 2 in choppy markets. Two months of +10% then −10% leaves the index at −1% but the 2x fund at −4%.</p><p>⚠️ The fund tracks twice the <b>daily</b> move of the Taiwan 50 Index, <b>not the TAIEX</b>, and holds different constituents. Months where the index moved less than 0.2% show "—" because the ratio is meaningless.</p></div>
  </details>
  <button class="gobtn" id="goLev" data-i18n="lev.run">查看逐月績效</button>
  <div class="status" id="statusLev"></div>
  <div id="resultLev"></div>
</div>

<!-- ============ 選單四：年化投報率計算機（TWR）============ -->
<div class="page" id="p7">
  <h2 class="ptitle" data-i18n="p7.title">年化投報率計算機</h2>

  <div class="card" style="background:#eef4fc">
    <div style="font-size:14px;color:#333;line-height:1.9">
      <span data-i18n="twr.intro">採用時間加權報酬率（TWR），把每次資金存入/提出切成不同區間分別計算再串接，不會因中途加碼或提款而扭曲績效，較能反映你的操作本身表現。計算期間為當年 1/1～12/31，每月統計一次並累積。你只需逐月填入兩個數字即可。</span>
    </div>
  </div>

  <div class="tw-compare">
  <div class="tw-compose">
  <div class="card">
    <h2 data-i18n="twr.basic">基本設定</h2>
    <div style="display:flex;gap:10px;flex-wrap:wrap">
      <div style="flex:1;min-width:120px">
        <div style="font-size:13px;color:#666;margin-bottom:4px" data-i18n="twr.year">年度</div>
        <input id="twYear" type="number" placeholder="2026" value="2026"
          style="width:100%;padding:11px;font-size:15px;border:1px solid #ddd;border-radius:var(--radius-element);box-sizing:border-box">
      </div>
      <div style="flex:2;min-width:160px">
        <div style="font-size:13px;color:#666;margin-bottom:4px" data-i18n="twr.start">期初總資產（1/1，現金＋持股市值）</div>
        <input id="twStart" type="number" step="0.01" placeholder="例如 1000000"
          style="width:100%;padding:11px;font-size:15px;border:1px solid #ddd;border-radius:var(--radius-element);box-sizing:border-box">
      </div>
    </div>
  </div>

  <div class="card">
    <h2 data-i18n="twr.monthly">逐月填寫</h2>
    <div style="font-size:12px;color:#888;line-height:1.7;margin-bottom:8px">
      <span data-i18n="twr.note">「當月淨存入」＝當月存入資金－提出資金（提出填負數，沒有就填 0）。「月底總資產」＝當月最後一個交易日的現金＋所有持股市值。尚未到的月份留白即可，系統只計算已填「月底總資產」的月份。</span>
    </div>
    <div style="overflow-x:auto">
      <table id="twTable" style="font-size:13px">
        <tr><th data-i18n="twr.col.m">月份</th><th data-i18n="twr.col.in">當月淨存入</th><th data-i18n="twr.col.tot">月底總資產</th><th data-i18n="twr.col.ret">當月報酬</th><th data-i18n="twr.col.cum">累積報酬</th></tr>
      </table>
    </div>
  </div>

  <button class="gobtn" id="twCalc" data-i18n="twr.calc">計算</button>
  <div class="tw-savebar" style="text-align:center;margin-top:10px">
    <span id="twSaved" style="font-size:12px;color:#A56C24"></span>
    <a id="twClear" style="font-size:13px;color:#c0392b;cursor:pointer;margin-left:12px;text-decoration:underline"data-i18n="twr.clear">清空所有資料</a>
  </div>
  <div class="status" id="statusTw"></div>
  </div>
  <div class="card tw-market-card">
    <h2 data-i18n="twr.vs">挑戰大盤</h2>
    <div style="font-size:13px;color:#666;margin-bottom:10px">
      <span data-i18n="twr.vsNote">查看大盤（加權指數）最近兩年的每月漲跌幅、年度報酬率與當年度 CPI，對照名目績效和物價漲幅。</span>
    </div>
    <button class="gobtn" id="twMarket" style="background:#6B5540" data-i18n="twr.vsBtn">查看大盤近兩年表現</button>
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
    <summary data-i18n="risk.introT">先知道自己拿的是什麼，再談賺賠</summary>
    <div class="pgintro-b">
      <p data-i18n-html="risk.intro">同樣是「賺 10%」，波動率 20% 的股票跟 60% 的股票，風險完全不同。
      這頁把你關注的股票攤開來看五件事：<b>每天真實波幅多大、半年波動率多高、
      趨勢在哪個方向、籌碼換手快不快、跟大盤的連動有多強</b>。<br><br>
      這些數字不告訴你買什麼，它們告訴你<b>如果買了，要準備承受什麼</b>。</p>
    </div>
  </details>

  <div class="card">
    <h2 data-i18n="risk.pick">選擇自選股（最多 10 檔）</h2>
    <div style="font-size:13px;color:#666;margin-bottom:6px" data-i18n="risk.pickNote">限市值前 300 大。</div>
    <div class="rk-row">
      <div class="stockpick" style="flex:1">
        <input id="rkSearch" type="text" autocomplete="off"
               placeholder="輸入代號或名稱，例如 2330 或 台積電" data-i18n-ph="alert.ph">
        <div id="rkSuggest" class="suggest"></div>
      </div>
      <button class="gobtn rk-add" id="rkAddBtn" data-i18n="risk.add">加入</button>
    </div>
    <div id="rkList" class="rk-list"></div>
    <div class="rk-tip" data-i18n-html="risk.local">
      ⚠️ 自選股<b>只存在這台裝置的瀏覽器</b>裡，不會上傳、也沒有帳號。
      換裝置或清除瀏覽資料就會消失。</div>
  </div>

  <div id="rkResult"></div>
</div>

<!-- ============ 我的自選股：均線扣抵法 ============ -->
<div class="page" id="p10">
  <h2 class="ptitle" data-i18n="p10.title">均線扣抵法</h2>

  <details class="pgintro">
    <summary data-i18n="ded.introT">還有多少時間可以整理？</summary>
    <div class="pgintro-b">
      <div data-i18n-html="ded.intro"><p><b>扣抵不是預測，是算術。</b>
      季線是最近 60 個交易日的平均，所以明天算季線時，會把 60 天前的那一筆丟掉、
      換成明天的收盤。那個「即將被丟掉的數字」就叫<b>扣抵值</b>。</p>
      <p>由此可以直接推出一件事：<b>扣抵值比現在的價格低，季線就一定會往上</b>——
      跟明天漲不漲完全無關。反過來，扣抵值比現價高，季線就會往下。</p>
      <p>這頁回答的是：<b>照這樣走下去，季線與半年線要幾個交易日才會追上這個價位？</b>
      均線追上來之後，原本在下方的支撐就貼到價格附近，行情通常得選邊——
      所以這個天數可以當成「<b>還有多少時間可以慢慢整理</b>」的粗估。</p>
      <p>現在只保留<b>盤整假設</b>：價格停在指定價位，估算均線還要多久才會追上。
      另外提供近十年大盤歷史事件回測，檢查多頭首次回到半年線 ±4% 後，第 3～12 個月跌破半年線的累積機率；跌破定義為連續三天收盤低於半年線 5%。</p>
      <p>⚠️ <b>這是算術外推與歷史統計，不是預測。</b>天數與歷史比例都不是未來保證。</p></div>
    </div>
  </details>

  <div class="card">
    <h2><span class="stepno">01</span><span data-i18n="ded.pick">選擇標的</span></h2>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px">
      <label class="opt" style="margin:0"><input type="radio" name="dedKind" value="index" checked><span data-i18n="ded.index">大盤（加權指數）</span></label>
      <label class="opt" style="margin:0"><input type="radio" name="dedKind" value="stock"><span data-i18n="ded.stock">個股（前 300 大）</span></label>
    </div>
    <div class="stockpick" id="dedPickBox" style="display:none">
      <input id="dedSearch" type="text" autocomplete="off"
             placeholder="輸入代號或名稱，例如 2330 或 台積電" data-i18n-ph="alert.ph">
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

<!-- ============ 選單五：升級專業版 ============ -->
<div class="page" id="p5">
  <h2 class="ptitle" data-i18n="p5.title">專業版｜創新高</h2>
  <div class="card" style="text-align:center;padding:28px 20px">
    <div style="font-size:44px;margin-bottom:10px">🚀</div>
    <div style="font-size:18px;font-weight:bold;margin-bottom:12px" data-i18n="pro.head">付費規劃中</div>
    <div style="font-size:15px;color:#555;line-height:1.9">
      <span data-i18n="pro.body">目前是內測版，付費方案規劃中。您的支持將用於：支持開發團隊的伺服器費用、購買更好的資料庫來源，加速載入資料。</span>
    </div>
  </div>
  <div class="card">
    <div style="display:flex;align-items:center;gap:9px;margin-bottom:8px">
      <h2 style="margin:0" data-i18n="pro.nhTitle">創新高股票篩選</h2>
      <span class="badge" data-i18n="pro.beta">功能試作</span>
    </div>
    <div style="font-size:14px;color:#666;line-height:1.8;margin-bottom:14px"
         data-i18n-html="pro.nhBody">只使用創新高這一個條件：從市值前 300 大上市與上櫃公司中，找出最近指定期間內任一天符合<b>半年、1年、3年、5年或歷史新高</b>的股票。這是未來付費功能的試作版，目前尚未接訂閱權限。</div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin:0 0 14px">
      <label class="opt" style="margin:0"><input type="radio" name="proHighDays" value="1" checked><span data-i18n="pro.nh1">近一日</span></label>
      <label class="opt" style="margin:0"><input type="radio" name="proHighDays" value="3"><span data-i18n="pro.nh3">近三日</span></label>
      <label class="opt" style="margin:0"><input type="radio" name="proHighDays" value="5"><span data-i18n="pro.nh5">近五日</span></label>
    </div>
    <button class="gobtn" id="proHighBtn" data-i18n="pro.nhBtn">篩選創新高</button>
    <div class="status" id="proHighStatus"></div>
    <div id="proHighResult"></div>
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
    <div style="font-size:14px;color:#666;line-height:1.85;margin-bottom:14px"
         data-i18n-html="rs.body"><b>RS 不是 RSI。</b>這裡比較市值前 300 大股票在指定期間的價格漲幅，並換算成 1～99 分的市場百分位。RS 90 代表近期價格表現大約勝過九成可計算股票；分數越高，代表相對強勢越集中。這是本站的價格百分位，不是 IBD 官方專有 RS Rating。</div>
    <div class="screen-summary" style="display:block;margin:0 0 14px" data-i18n="price.basisNote">價格口徑：目前收盤價保留證交所原始值；均線、近期報酬與 RS 使用官方公司行動因子還原後的收盤價。</div>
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
      <div style="font-size:12px;color:var(--mocha);margin-top:4px;line-height:1.7" data-i18n="screen.structureNote">回溯前高、最大回落、整理月數與突破時點，並顯示可拖曳平移的官方因子還原收盤價圖。長期資料只在勾選後載入。</div>
    </div>
    <button class="gobtn" id="proRsBtn" onclick="runProRs()" data-i18n="rs.btn">計算 RS 排名</button>
    <div class="status" id="proRsStatus"></div>
    <div id="proRsResult"></div>
  </div>
</div>

<!-- ============ CAN SLIM 成長股（歐尼爾） ============ -->
<div class="page" id="pcanslim">
  <h2 class="ptitle" data-i18n="cs.title">CAN SLIM 成長股篩選</h2>
  <div class="card">
    <div style="font-size:14px;color:#666;line-height:1.85;margin-bottom:12px" data-i18n-html="cs.body">威廉・歐尼爾的 <b>CAN SLIM</b> 把領導成長股拆成七個字母：業績在加速、股價在新高附近、大盤順風。這裡用市值前 300 大台股逐條檢查，列出<b>全部通過</b>與<b>只差一項</b>的股票。台股沒有 IBD 的 RS Rating 與相同的法人持股欄位，所以 S、L 改用台股可取得的資料，I 暫不納入。</div>
    <div class="cs-grid">
      <div class="cs-rule"><b>C</b><span data-i18n="cs.c">最近一季單季 EPS 年增 ≥ 18%</span></div>
      <div class="cs-rule"><b>A</b><span data-i18n="cs.a">年度 EPS 三年複合成長 ≥ 15%，近 3 月營收年增平均 ≥ 20%</span></div>
      <div class="cs-rule"><b>N</b><span data-i18n="cs.n">收盤距 240 日最高收盤 10% 以內</span></div>
      <div class="cs-rule"><b>S</b><span data-i18n="cs.s">20 日均量 ≥ 500 張（台股改用量能）</span></div>
      <div class="cs-rule"><b>L</b><span data-i18n="cs.l">120 日漲幅為正且贏過加權指數</span></div>
      <div class="cs-rule off"><b>I</b><span data-i18n="cs.i">法人持股：台股欄位不同，本版未納入</span></div>
      <div class="cs-rule"><b>M</b><span data-i18n="cs.m">加權指數站上 60 日均線才進場</span></div>
    </div>
    <div class="screen-summary" style="display:block;margin:0 0 14px" data-i18n="cs.exitRule">出場參考（簡報中的賣出規則）：收盤從近 20 日最高收盤回落 6%，或 8 日均線跌破 20 日均線。表格會標出目前已觸發的出場訊號，方便檢查手上持股。</div>
    <div class="screen-summary" style="display:block;margin:0 0 14px" data-i18n="price.basisNote">價格口徑：目前收盤價保留證交所原始值；均線、近期報酬與 RS 使用官方公司行動因子還原後的收盤價。</div>
    <button class="gobtn" id="canslimBtn" onclick="runCanslim()" data-i18n="cs.btn">開始檢查 CAN SLIM</button>
    <div class="status" id="canslimStatus"></div>
    <div id="canslimResult"></div>
  </div>
</div>

<!-- ============ 選單六：說明 ============ -->
<div class="page" id="p6">
  <h2 class="ptitle" data-i18n="p6.title">關於我</h2>

  <div class="card">
    <img class="ab-avatar" src="/me.jpg?v=1" width="112" height="112"
         alt="開發者本人" loading="lazy" decoding="async">
    <h2 data-i18n="ab.who">這個工具為什麼存在</h2>
    <div class="ab-b">
      <span data-i18n-html="ab.whoBody">這是一個做<b>動量交易</b>的人，做給自己用、也分享給同好的軟體。<br><br>
      它把收盤後的選股流程整理成一份好讀的菜單——先看今天的大盤環境與產業趨勢，
      再用均線篩選找出值得研究的股票，最後算自己真實的報酬率。
      所有設計都繞著「<b>持有數個月</b>」的節奏在思考。<br><br>
      網站所有主要功能都維持免費。若工具或內容對你有幫助，歡迎請我喝杯咖啡，支持伺服器、資料與持續開發。</span>
    </div>
    <div class="ab-sponsor">
      <div class="ab-sponsor-kicker" data-i18n="ab.sponsorKicker">支持這家咖啡館</div>
      <p class="ab-sponsor-body" data-i18n="ab.sponsorBody">所有主要功能都維持免費。若工具或內容對你有幫助，歡迎請我喝杯咖啡，支持伺服器、資料與持續開發。</p>
      <a class="ab-support-link" href="__BUY_ME_A_COFFEE_URL__" target="_blank" rel="noopener noreferrer" data-i18n="ab.sponsorCta">☕ 支持這家咖啡館</a>
      <p class="ab-sponsor-note" data-i18n="ab.sponsorNote">支持完全自願，不影響任何功能、權限，也不提供額外投資建議或會員權益。</p>
    </div>
  </div>

  <div class="card">
    <h2 data-i18n="ab.ratio">先說清楚：大多數人不這樣投資</h2>
    <div class="ab-b">
      <span data-i18n-html="ab.ratioIntro">市場上的投資人大致可以這樣分（粗略估計）：</span>
      <table class="ab-t">
        <tr><td data-i18n="ab.r1">長期買進持有（ETF、退休投資）</td><td>40–60%</td></tr>
        <tr><td data-i18n="ab.r2">基本面／價值投資</td><td>15–25%</td></tr>
        <tr class="hi"><td data-i18n="ab.r3">動量／趨勢交易</td><td>10–20%</td></tr>
        <tr class="hi"><td data-i18n="ab.r4">技術分析</td><td>10–20%</td></tr>
        <tr><td data-i18n="ab.r5">量化、多因子</td><td>5–15%</td></tr>
      </table>
      <span data-i18n-html="ab.ratioNote"><b>我在的是那 10–20%。</b>
      這代表這個工具不會適合所有人——如果你買 ETF 長抱，它幫不上什麼忙。
      我沒有要說服誰改變流派，只是把自己那一套做得順手一點。</span>
    </div>
  </div>

  <div class="card">
    <h2 data-i18n="ab.philo">我的投資哲學來自四個人</h2>
    <div class="ab-b">
      <ul class="ab-l">
        <li data-i18n-html="ab.p1"><b>科斯托蘭尼</b>——資金與市場心理。
          錢從哪裡來、群眾在想什麼，比任何指標都先發生。</li>
        <li data-i18n-html="ab.p2"><b>傑西・李佛摩</b>——順勢而為。
          買上升中的股票，賣下跌中的股票；真正賺大錢的是坐得住。</li>
        <li data-i18n-html="ab.p3"><b>威廉・歐尼爾</b>——找領導股。
          從最強的股票裡挑，而不是撿便宜。</li>
        <li data-i18n-html="ab.p4"><b>孫子兵法</b>——先勝而後求戰。
          進場前就讓勝率站在自己這邊，沒有優勢就不交易。</li>
      </ul>
    </div>
  </div>

  <div class="card">
    <h2 data-i18n="ab.multi">但這其實不是純動量交易</h2>
    <div class="ab-b">
      <span data-i18n-html="ab.multiIntro">實際跑起來，它更接近專業機構常用的
      <b>多因子（Multi-Factor）</b>做法，同時看五件事：</span>
      <ul class="ab-l">
        <li data-i18n-html="ab.m1"><b>動量</b>——市值規模、創新高程度、均線多頭排列、相對強弱。</li>
        <li data-i18n-html="ab.m2"><b>趨勢</b>——大盤強弱、個股是否站上重要均線。</li>
        <li data-i18n-html="ab.m3"><b>市場環境</b>——融資水位、槓桿高低、漲跌家數。</li>
        <li data-i18n-html="ab.m4"><b>主題輪動</b>——AI、半導體等產業題材的流動。</li>
        <li data-i18n-html="ab.m5"><b>資金管理</b>——分批進場，不一次重壓。</li>
      </ul>
    </div>
  </div>

  <div class="card">
    <h2 data-i18n="ab.fix">動量交易有三個老毛病，我這樣處理</h2>
    <div class="ab-b">
      <ul class="ab-l">
        <li data-i18n-html="ab.f1"><b>追高被套</b> → <b>市場濾網</b>。
          先判斷大盤還在不在上升趨勢，確認資金、情緒與槓桿水位，
          再決定今天要不要積極出手。這就是首頁「今日市場」那一塊在做的事。</li>
        <li data-i18n-html="ab.f2"><b>抱到一半題材熄火</b> → <b>主題輪動</b>。
          追蹤 AI、半導體這些強勢產業的流動，而不是只盯著單一個股。</li>
        <li data-i18n-html="ab.f3"><b>一次重壓、看錯就重傷</b> → <b>三等分進場</b>。
          把資金切成三份分批投入，讓判斷有修正的空間。</li>
      </ul>
    </div>
  </div>

  <div class="card">
    <div class="ab-b" style="font-size:13.5px;color:var(--mocha)">
      <span data-i18n-html="ab.disc">建議依照自己的投資經驗來使用本軟體。
      本軟體提供之方法<b>不構成任何投資建議</b>。</span>
    </div>
    <div style="font-size:15px;margin-top:10px"><a href="/privacy" target="_blank"
       style="color:var(--primary)" data-i18n="help.privacyLink">開啟隱私權政策頁面 →</a></div>
  </div>
</div>


<div class="page" id="pmenu">__MENU_PAGE_NAV__</div>

<div class="page" id="psearch">
  <div class="pgintro">
    <h1><span class="q-zh">股票查詢</span><span class="q-en" style="display:none">Stock Search</span></h1>
    <p><span class="q-zh">輸入股票代號或公司名稱，查詢目前市值前 300 大台股。點選結果可直接進入個股頁面。</span><span class="q-en" style="display:none">Search the current top 300 Taiwan stocks by ticker or company name, then open the stock page directly.</span></p>
  </div>
  <div class="card stock-lookup-card">
    <label class="stock-lookup-label" for="stockLookupInput"><span class="q-zh">代號或公司名稱</span><span class="q-en" style="display:none">Ticker or company name</span></label>
    <input id="stockLookupInput" class="stock-lookup-input" type="search" autocomplete="off" inputmode="search" placeholder="例如 2330 或 台積電">
    <div id="stockLookupStatus" class="stock-lookup-status" aria-live="polite">輸入關鍵字後，下方會列出符合的市值前 300 大個股。</div>
    <div style="margin:12px 0 2px"><a href="/eps-forecast-coverage" style="font-weight:850;color:var(--primary);text-decoration:none">📊 查看台股 EPS 預估覆蓋</a></div>
    <div id="stockLookupResults" class="stock-lookup-results"></div>
  </div>
</div>
</div><!-- /wrap -->

<footer class="site-footer">
  <div><span class="q-zh">本網站資料僅供投資研究與教育用途，不構成投資建議。</span>
    <span class="q-en" style="display:none">This site is for investment research and education only, not investment advice.</span></div>
  <div><a href="/privacy"><span class="q-zh">隱私權政策</span><span class="q-en" style="display:none">Privacy Policy</span></a> ·
    <a href="__BUY_ME_A_COFFEE_URL__" target="_blank" rel="noopener noreferrer"><span class="q-zh">☕ 支持本站</span><span class="q-en" style="display:none">☕ Support the café</span></a> ·
    <a href="mailto:seer51000@gmail.com?subject=Stock%20Coffee%20Feedback"><span class="q-zh">聯絡我們</span><span class="q-en" style="display:none">Contact</span></a></div>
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
function normalizeStatus(el){
  if(!el||!el.classList.contains('status'))return;
  el.classList.remove('ui-state','ui-loading','ui-empty','ui-error','ui-stale');
  const s=(el.textContent||'').trim();if(!s)return;
  el.classList.add('ui-state');
  if(/超過 7 日|過期|stale/i.test(s))el.classList.add('ui-stale');
  else if(/失敗|錯誤|無法|逾時|error|failed/i.test(s))el.classList.add('ui-error');
  else if(/無資料|找不到|沒有符合|不足|no data|nothing/i.test(s))el.classList.add('ui-empty');
  else if(/載入|讀取|準備|計算|篩選|整理|下載|沖泡|processing|loading/i.test(s))el.classList.add('ui-loading');
}
const statusObserver=new MutationObserver(ms=>ms.forEach(m=>normalizeStatus(m.target.nodeType===3?m.target.parentElement:m.target)));
document.querySelectorAll('.status').forEach(el=>{normalizeStatus(el);statusObserver.observe(el,{childList:true,subtree:true,characterData:true});});

/* ============ 語言切換（中文預設 / 英文） ============
   作法：所有要翻譯的文字加 data-i18n="key"，切換時查表替換。
   不翻譯：產業名稱、股票與公司名稱（用代號辨識）、文章與名言內容。 */
const I18N = {
  en: {
    /* --- 側邊選單 --- */
    "nav.home": "Home", "nav.home.sub": "Is today a good day to act?",
    "nav.more": "More",
    "nav.menu": "Today's Menu", "nav.menu.sub": "Every tool starts here. Home is just the appetizer.",
    "nav.close": "Close menu",
    "nav.tab.home": "Today", "nav.tab.picks": "Picks", "nav.tab.learn": "Learn",
    "nav.tab.structure": "Structure",
    "nav.sec.today": "Today", "nav.sec.picks": "Picks", "nav.sec.learn": "Learn",
    "nav.sec.entry": "Find entries",
    "nav.sec.money": "Market & money", "nav.sec.out": "Front of house",
    "nav.theme": "Theme", "nav.theme.sub": "Switch café colors",
    "nav.lang": "Language", "nav.lang.sub": "中文 / English",
    "nav.install": "Install the app", "nav.install.sub": "Add to the home screen",
    "nav.group": "Screeners", "nav.group.sub": "Strong stocks · Pullbacks · Purchasing power",
    "nav.baro": "Today's Market", "nav.baro.sub": "Index, breadth, relative median",
    "nav.screen": "Strong Stock Screener", "nav.screen.sub": "Top 300 · bullish stack · above 10MA",
    "nav.industry": "Industry Analysis", "nav.industry.sub": "Momentum diffusion · industry leaders",
    "nav.pull": "Pullback Entries", "nav.pull.sub": "Close back to MA ±3%",
    "nav.structure": "Breakout Structure", "nav.structure.sub": "6 months–5 years · U-base and cup",
    "nav.lev": "2x ETF Monthly", "nav.lev.sub": "00631L · realised multiple",
    "nav.macro": "Rates & Purchasing Power", "nav.macro.sub": "TW/US/JP bonds · Taiwan CPI",
    "nav.twr": "My Performance", "nav.twr.sub": "Annualized return vs the index",
    /* --- 我的自選股 / 風控管理 --- */
    "nav.mine": "My Watchlist", "nav.mine.sub": "Performance · risk · alerts",
    /* --- 均線扣抵法 --- */
    "nav.deduct": "MA Deduction", "nav.deduct.sub": "When the 60/120MA catches up",
    "p10.title": "Moving-Average Deduction",
    "ded.introT": "How much time is left to consolidate?",
    "ded.intro": "<p><b>Deduction is arithmetic, not prediction.</b> The 60-day average drops the close from 60 sessions ago and adds the next close; the value being dropped is the <b>deduction value</b>.</p><p>This page keeps only the <b>flat-price assumption</b>. Its ten-year TAIEX backtest starts at the first bull-market pullback into the 120MA ±4% zone and shows cumulative breakdown probabilities for months 3 through 12. A breakdown means three consecutive index closes at least 5% below each day’s 120MA.</p><p>⚠️ Arithmetic estimates and historical frequencies are not forecasts or guarantees.</p>",
    "ded.pick": "Choose a symbol", "ded.index": "TAIEX index", "ded.stock": "Stock (top 300)",
    "ded.price": "Price to reach",
    "ded.priceNote": "Leave blank to use the <b>latest close</b>. To estimate how long a specific level would take, enter it here.",
    "ded.btn": "Calculate", "ded.calc": "Calculating…", "ded.fail": "Calculation failed, please try again later",
    "ded.needStock": "Pick a stock first",
    "ded.last": "latest close", "ded.target": "target", "ded.useLast": " (blank — using latest close)",
    "ded.ma60": "60-day MA", "ded.ma120": "120-day MA",
    "ded.now": "Current MA", "ded.dv": "Tomorrow's deduction bar",
    "ded.rise": "Below target → the MA will rise", "ded.fall": "Above target → the MA will fall",
    "ded.up": "MA is below price, rising toward it", "ded.down": "MA is above price, easing toward it",
    "ded.gap": "Price vs MA", "ded.flat": "Flat (price stays at ",
    "ded.sessions": " sessions", "ded.over": "more than ",
    "ded.done": "already deducted",
    "ded.noData": "Not enough history to compute this average",
    "ded.warn": "⚠️ The flat-price calculation is arithmetic and the backtest is historical frequency. Neither is a forecast or guarantee.",
    "nav.risk": "Risk Dashboard", "nav.risk.sub": "ATR · Volatility · Trend · Turnover · Beta",
    "p8.title": "Risk Dashboard",
    "risk.introT": "Know what you are holding before talking about profit",
    "risk.intro": "A 10% gain on a stock with 20% volatility is nothing like the same gain on one with 60%. This page lays out five things about the stocks you follow: <b>its true daily range, half-year volatility, trend, turnover, and how tightly it tracks the index</b>.<br><br>These numbers do not tell you what to buy. They tell you <b>what you would have to sit through if you did</b>.",
    "risk.pick": "Pick your watchlist (up to 10)",
    "risk.pickNote": "Limited to the top 300 by market cap.",
    "risk.local": "⚠️ Your watchlist is stored <b>only in this browser</b>. It is never uploaded and there is no account. Switching devices or clearing site data will lose it.",
    "risk.add": "Add", "risk.nohit": "No match — check the code or name.",
    "risk.empty": "Nothing yet — use the search box above to add.",
    "risk.max": "Watchlist limit is 10. Remove one first.",
    "risk.analysis": "Stock analysis: RS and breakout structure",
    "risk.rsNote": "RS is the 1–99 percentile rank among the current top 300 stocks over the same period.",
    "risk.loading": "Calculating…", "risk.fail": "Could not calculate, please try again.",
    "risk.k1": "Half-year volatility (annualised)", "risk.n1": "Higher means wilder swings — size down",
    "risk.k5": "ATR (14 days)", "risk.n5": "Typical daily true range; useful for stop distance and position sizing",
    "risk.k2": "Moving-average trend", "risk.n2": "Alignment of the 5/10/20/60-day averages",
    "risk.k3": "Turnover (20-day avg)", "risk.n3": "How fast shares change hands; very high often means violent moves",
    "risk.k4": "Beta (vs index)", "risk.n4": "1 tracks the index, >1 amplifies, <1 cushions",
    "risk.entry": "Entry price", "risk.entryPh": "Enter your actual entry price",
    "risk.apply": "Apply",
    "risk.initialStop": "Suggested initial stop", "risk.trailingStop": "Current trailing stop",
    "risk.stopDistance": "Room before stop", "risk.riskLevel": "Current risk level",
    "risk.safe": "🟢 Safe", "risk.near": "🟡 Near stop", "risk.broken": "🔴 Stop breached",
    "risk.stopHelp": "Initial stop = entry − 2 × ATR. The trailing stop follows the highest price observed after setup and never moves down. Yellow means within 5% of the stop.",
    "risk.needEntry": "Enter an entry price to start stop tracking",
    "risk.t1": "Strong uptrend", "risk.t2": "Leaning bullish", "risk.t3": "Mixed",
    "risk.t4": "Leaning bearish", "risk.t5": "Strong downtrend",
    "nav.fb": "Send Feedback", "nav.fb.sub": "Email the developer",
    "nav.member": "Articles", "nav.member.sub": "Guides & community",
    "nav.pro": "Go Pro", "nav.pro.sub": "New highs · RS ranking",
    "nav.proHigh": "New Highs", "nav.proHigh.sub": "Recent breakout leaders",
    "nav.proRs": "RS Ranking", "nav.proRs.sub": "Market relative-strength percentile",
    "nav.canslim": "CAN SLIM", "nav.canslim.sub": "O'Neil's seven growth-stock rules",
    "nav.help": "About Me", "nav.help.sub": "Philosophy & this tool",
    "nav.support": "Support the café", "nav.support.sub": "Core features stay free · fully optional",
    /* --- 關於我 --- */
    "p6.title": "About Me",
    "ab.who": "Why this tool exists",
    "ab.whoBody": "This is software built by a <b>momentum trader</b> — for himself, and shared with fellow traders.<br><br>It turns the after-close routine into an easy-to-read menu: check today's market environment and sector trend first, then use a moving-average screen to find stocks worth studying, and finally measure your real return. Everything is designed around a holding period of <b>several months</b>.<br><br>All core features stay free. If the tools or research have helped, you are welcome to buy the café a coffee to support server, data, and ongoing development costs.",
    "ab.sponsorKicker": "Support the café",
    "ab.sponsorBody": "All core features stay free. If the tools or research have helped, you are welcome to buy the café a coffee to support server, data, and ongoing development costs.",
    "ab.sponsorCta": "☕ Support the café",
    "ab.sponsorNote": "Support is completely optional. It does not change features or access, and does not provide extra investment guidance or membership benefits.",
    "ab.ratio": "Let's be clear: most people don't invest this way",
    "ab.ratioIntro": "Roughly how investors split (rough estimates):",
    "ab.r1": "Long-term buy & hold (ETFs, retirement)",
    "ab.r2": "Fundamental / value investing",
    "ab.r3": "Momentum / trend trading",
    "ab.r4": "Technical analysis",
    "ab.r5": "Quant / multi-factor",
    "ab.ratioNote": "<b>I'm in that 10–20%.</b> Which means this tool won't suit everyone — if you buy ETFs and hold, it won't help much. I'm not trying to convert anyone; I just made my own approach easier to run.",
    "ab.philo": "My philosophy comes from four people",
    "ab.p1": "<b>André Kostolany</b> — money and market psychology. Where the money comes from and what the crowd is thinking happens before any indicator.",
    "ab.p2": "<b>Jesse Livermore</b> — go with the trend. Buy stocks that are rising, sell those that are falling; the big money is made by sitting tight.",
    "ab.p3": "<b>William O'Neil</b> — find the leaders. Pick from the strongest stocks, not the cheapest.",
    "ab.p4": "<b>Sun Tzu</b> — win first, then fight. Put the odds on your side before entering; no edge, no trade.",
    "ab.multi": "But this isn't pure momentum trading",
    "ab.multiIntro": "In practice it's closer to the <b>multi-factor</b> approach used by professional desks, watching five things at once:",
    "ab.m1": "<b>Momentum</b> — market cap, how close to new highs, bullish MA alignment, relative strength.",
    "ab.m2": "<b>Trend</b> — index strength, whether a stock holds key moving averages.",
    "ab.m3": "<b>Market environment</b> — margin levels, leverage, advance/decline breadth.",
    "ab.m4": "<b>Theme rotation</b> — where money flows among AI, semiconductors and other sectors.",
    "ab.m5": "<b>Position sizing</b> — scale in; never bet it all at once.",
    "ab.fix": "Momentum trading has three old problems. Here's how I handle them",
    "ab.f1": "<b>Buying the top</b> → <b>market filter</b>. Check whether the index is still trending up, and read money flow, sentiment and leverage before deciding how aggressive to be. That's what \"Today's Market\" on the home page does.",
    "ab.f2": "<b>The theme dies mid-hold</b> → <b>theme rotation</b>. Track strong sectors like AI and semiconductors, not just a single stock.",
    "ab.f3": "<b>All-in, then wrong</b> → <b>enter in thirds</b>. Split capital into three parts so a wrong call still leaves room to adjust.",
    "ab.disc": "Please use this software according to your own investing experience. Nothing here <b>constitutes investment advice</b>.",

    /* --- 首頁 --- */
    "p1.introT": "Find stocks that are moving right now — using moving averages",
    "p1.intro": "<p>A moving average is the average cost of a group of buyers. When price sits above the 20-day line, the people who bought this month are, on average, in profit. Below the 60-day line, this quarter's buyers are underwater. Moving averages don't predict — they tell you where market participants stand, and that shapes what they do next.</p><p>This screener filters the top 150 or 300 TWSE and TPEx common stocks by market cap (ETFs and warrants excluded). Set it to find stocks crossing above or below the 5, 10, 20 or 60-day moving average, or screen directly by <b>MA alignment</b> — strict bullish (5MA &gt; 10MA &gt; 20MA &gt; 60MA) means later buyers paid more and still bought, which usually marks a trend in progress.</p><p>If the screen returns too many names, the sector and recent-return chips narrow it further; extra conditions sit under More filters. <b>The sector distribution is itself a signal</b> — when twelve of thirty results share an industry, that's where money is going.</p><p><b>Who it's for</b>: momentum traders holding for several months. Not built for day trading, and moving averages aren't what a long-term value investor should be looking at.</p>",
    "p2.introT": "Identify the market's position before choosing how to trade",
    "p2.intro": "<p>The market map uses four stages based on the index close and the 5/10/20/60/120-day moving-average alignment and distance. It <b>does not predict the next stop</b>: stages may be skipped or reversed.</p><p>Tailwind allows the 5MA and 10MA to swap, but both must remain above 20MA, with 20MA above 60MA and 60MA above 120MA. Bull-market Pullback requires a non-bullish alignment, at least two short MAs within 5% of 60MA for three sessions, and 60MA above 120MA. Headwind requires three closes more than 3% below 120MA. Recovery observation starts once 120MA is above either 20MA or 60MA; Recovery Confirmed then requires three closes more than 4% above 120MA. A new Tailwind resets the observation.</p><p>If no new condition is met, the latest confirmed stage remains. Moving averages describe observed trend and distance, not the next session.</p>",
    "p3.introT": "Wait for a strong stock to come back, instead of chasing the high",
    "p3.intro": "<p>Leading stocks don't rise every day. After a run they consolidate, and that consolidation often stalls near a moving average — because that line is a group's average cost, which becomes psychological support.</p><p>This screen finds stocks whose <b>close has returned to within ±3% of the moving average you choose</b>. The point isn't to call the bottom; it's to give you an entry with controlled risk — you're not buying the high, and if you're wrong, the stop is obvious (a break of that line).</p><p>Which average to use depends on your holding period — the 10-day line for shorter trades, the 20 or 60-day for swings. Combined with the MA alignment filter, you can look only for stocks whose trend is intact and merely resting.</p>",
    "pmac.introT": "A 10% investment return does not mean 10% more purchasing power",
    "pmac.intro": "<p>The return on your statement is a <b>nominal return</b>. How much more you can actually buy also depends on inflation. Before accepting equity risk, ask what the same money could earn in lower-risk government bonds.</p><p>Government yields provide that hurdle rate. Your return minus the yield on a similar-maturity bond in the same currency is a rough estimate of the <b>excess return</b> earned for taking additional risk. A 10% stock return against a 4% risk-free rate is roughly a 6% risk premium, not the full 10%.</p><p><b>Taiwan YTD cumulative CPI</b> compares the latest CPI with last December; <b>five-year cumulative CPI</b> compares the latest month with the same month five years earlier. Real purchasing power is measured by “(1 + nominal return) ÷ (1 + inflation) − 1”.</p>",
    "nav.us": "US Stock Coffee", "nav.us.sub": "The same menu, another café",
    "ui.mkt": "US", "ui.mkt.aria": "Switch to US Stock Coffee",
    "brand.name": "Stock Coffee",
    "home.sub": "Taiwan Stocks · Today's Serving",
    "home.mhead": "TODAY'S MARKET",
    "home.promise": "Not which stock to buy — how to play today's market.",
    "home.qhead": "TODAY'S SERVING · QUOTES",
    "home.more": "Draw another ☕",
    "home.more.done": "That's all for today ☕",
    "home.more.loading": "Brewing…",
    "home.src.tail": "Two quotes daily, on rotation",
    "status.open": "OPEN", "status.closed": "CLOSED",
    "status.trading": "Open today", "status.aftermarket": "Market closed",
    "status.holiday": "Holiday",
    /* --- 選股頁：標題與步驟 --- */
    "p1.title": "Strong Stock Screener", "p3.title": "Pullback Buy Points",
    "structureScreen.title": "Breakout Structure Backtest",
    "structureScreen.introT": "Trace the full path from a prior high through a deep base and renewed strength",
  "structureScreen.intro": "<p>Within today’s top 300 Taiwan stocks, use closes adjusted with official TWSE corporate-action factors and inspect the latest 6 months, 1 year, 2 years or 5 years.</p><p><b>Structure stage is the core decision:</b> 80–90% of the prior high is Structure Developing, 90–98% is Nearly Complete, and green Match requires 98% plus over 30% momentum. Tracking continues after confirmation: a later swing high, a drawdown of at least 20%, at least 20 sessions, and renewed confirmation create another recorded cycle instead of leaving only the first match.</p><p><b>Chart pattern is an optional classification:</b> the default All patterns view does not exclude a stock just because it is not labelled as a U-base or cup. Pattern filtering is applied only when you choose one.</p><p>Higher lows, volatility contraction and rising 20/60-day averages are shown as early diagnostics. Every milestone can be verified by point-in-time replay without future data.</p>",
    "structureScreen.period": "Backtest window", "structureScreen.status": "Completion", "structureScreen.pattern": "Pattern (optional)", "structureScreen.industry": "Industry",
    "structureScreen.6m": "6 months", "structureScreen.1y": "1 year", "structureScreen.2y": "2 years", "structureScreen.5y": "5 years",
  "structureScreen.matched": "Structure match", "structureScreen.near": "Nearly complete", "structureScreen.developing": "Structure developing", "structureScreen.allStages": "All structure candidates", "structureScreen.qualified": "Match or nearly complete",
    "structureScreen.allPatterns": "All patterns", "structureScreen.u": "U-base", "structureScreen.cup": "Cup with handle", "structureScreen.both": "U-base or cup",
    "structureScreen.allIndustries": "All industries",
    "structureScreen.run": "Run Structure Screen",
    "lev.title": "2x ETF Monthly Performance", "lev.introT": "The realised multiple is never exactly 2x",
    "lev.run": "Show monthly performance",
    "step.universe": "Universe", "step.days": "Lookback",
    "step.ma": "Moving Average", "step.dir": "Direction",
    "step.align": "MA Alignment", "step.align3": "MA Alignment",
    "step.mode": "Match rule (3-day)",
    "step.pullma": "Pullback MA (last close within ±3%)",
    "btn.screen": "Run Screener",
    /* --- 選股頁：選項 --- */
    "opt.u150": "Top 150 by market cap", "opt.u300": "Top 300 by market cap",
    "opt.d1": "Last 1 day", "opt.d3": "Last 3 days",
    "opt.any": "Partial (any of the 3 days)", "opt.all": "Strict (all 3 days)",
    "opt.ma5": "5-day MA", "opt.ma10": "10-day MA",
    "opt.ma20": "20-day MA (monthly)", "opt.ma60": "60-day MA (quarterly)",
    "opt.above": "Above", "opt.below": "Below",
    "opt.bull": "Strict bullish (5>10>20>60) — momentum",
    "opt.bear": "Strict bearish (5<10<20<60) — downtrend",
    "opt.lbull": "Loose bullish (5>10>20)",
    "opt.lbear": "Loose bearish (5<10<20)",
    "opt.tangle": "Converging (all 4 within 5%)",
    "opt.none": "Any",
    "opt.bull3": "Strict bullish (5>10>20>60)",
    "opt.bear3": "Strict bearish (5<10<20<60)",
    /* --- 結果表格欄位 --- */
    "col.rank": "Cap Rank", "col.code": "Code", "col.name": "Name",
    "col.company": "Company", "col.why": "Why selected",
    "col.industry": "Industry", "col.close": "Close", "col.align": "MA Alignment",
    "col.last": "Intraday",
    "col.dates": "Match Dates", "col.per": "P/E", "col.yield": "Dividend Yield",
    "col.ret20": "20D Cumulative Return", "col.ret60": "60D Cumulative Return",
    "col.strength": "Recent Strength",
    "col.revm": "Rev YoY (M)", "col.revacc": "Rev YoY (YTD)",
    "col.eps": "EPS YoY", "col.high": "New High", "col.dist": "Deviation %",
    /* --- 結果篩選列 --- */
    "flt.ind": "Industry", "flt.rev": "Rev YoY (M)", "flt.align": "MA Alignment",
    "flt.high": "New-high level", "flt.structure": "Breakout structure",
    "flt.allInd": "All industries", "flt.any": "Any", "flt.allAlign": "All alignments",
    "flt.allHigh": "All new-high levels", "flt.after": "Filtered",
    "flt.lo": "Below 20%", "flt.mid": "20%–50%", "flt.hi": "Above 50%",
    "flt.momentum": "Recent return", "flt.sort": "Sort", "flt.more": "More filters",
    "flt.bothPos": "20D & 60D both positive", "flt.ret20Pos": "20D above 0%",
    "flt.ret20Five": "20D above 5%", "flt.ret60Ten": "60D above 10%",
    "flt.recovery": "20D positive / 60D non-positive", "flt.consolidate": "60D positive / 20D non-positive",
    "flt.weak": "20D & 60D both non-positive", "flt.defaultSort": "Default order",
    "flt.ret20Desc": "20D: high to low", "flt.ret20Asc": "20D: low to high",
    "flt.ret60Desc": "60D: high to low", "flt.ret60Asc": "60D: low to high",
    "strength.strong": "Short & medium term strong", "strength.consolidate": "Medium-term strong · short-term consolidation",
    "strength.recovery": "Early recovery", "strength.weak": "Short & medium term weak",
    /* --- 結果狀態列 --- */
    "res.scanned": "Scanned", "res.stocks": "stocks",
    "res.matched": "matched", "res.pullback": "close back to",
    "res.more": "Details", "res.stock": "Stock page", "why.screen": "Matches the screen",
    /* --- 大盤晴雨表 --- */
    "p2.title": "Market Barometer", "btn.baro": "Load Market Status",
    "baro.open": "Market Margin Financing (Shares)",
    "baro.v1": "View 1 · Positioning (Margin Debt)",
    "baro.v1b": "View 2 · Market Breadth",
    "baro.breadthIntro": "An index can be held up by a few heavyweights. This section shows how many individual stocks are actually in trend — when the index and breadth diverge, breadth usually tells the truth first.",
    "baro.breadth": "Top 300 by market cap: how many are above each average",
    "baro.nh": "60-day new highs",
    "baro.nhNote": "New highs use a 2% tolerance (a close within 98% of the 60-day high counts). Moving-average counts show how many remain in trend; new-high counts show how many are breaking out — the latter usually falls first, because it requires fresh buying.",
    "baro.breadthNote": "The denominator counts only stocks with enough trading days to compute that average, so the three lines have different denominators (newly listed stocks cannot fill 240 days). A high share means the advance is broad, not just a few heavyweights.",
    "baro.breadthPending": "Breadth statistics are being prepared (shown after the background update finishes)",
    "baro.v2": "View 3 · TAIEX vs. 3-year median",
    "baro.margin": "Margin Balance",
    "baro.vsHigh": "Current margin vs. all-time high",
    "baro.maint": "Margin maintenance ratio",
    "baro.macromicro": "See the historical chart on MacroMicro →",
    "baro.maintSrc": "  Source: TWSE, calculated by this site",
    "baro.maintNA": "Maintenance ratio temporarily unavailable",
    "baro.maintNote": "Around 166% is healthy; below 140% watch for margin-call pressure.",
    "baro.noMargin": "Margin data temporarily unavailable",
    "baro.maJudge": "Moving-average assessment",
    "baro.concl": "Market Outlook",
    "baro.v2note": "The vertical-axis 0% is the median TAIEX close over the displayed three years. Values show distance from that median, not return from the first date.",
    "baro.nodata": "Insufficient data", "baro.near": "Near",
    "baro.noCrisis": "Outlook: no long-term MA is within ±2%<br>Crisis-entry condition not met yet",
    /* --- 總經頁 --- */
    "grow.title": "Long-Term Growth List",
    "nav.grow": "Long-Term Growth",
    "nav.grow.sub": "10-year total & annualised",
    "grow.introT": "Who actually went up over ten years",
    "grow.loading": "Loading long-term growth data…",
    "grow.fail": "Failed to load",
    "grow.bench": "TAIEX, same period",
    "grow.benchNote": "Index excludes dividends; stocks include them",
    "grow.total": "Total return", "grow.cagr": "Annualised",
    "grow.beat": "Beat the index (annualised)",
    "grow.neg": "Negative over ten years:", "grow.med": "median",
    "grow.rank": "Ranking", "grow.asof": "Data as of",
    "grow.byTotal": "By total return", "grow.byCagr": "By annualised",
    "grow.code": "Code", "grow.name": "Name", "grow.years": "Years",
    "grow.yr": "y",
    "grow.shortT": "Listed less than ten years — annualised figure is unstable",
    /* ⚠️ 這一段在 JS 物件字面量裡，**不能用 Python 的隱式字串接續**
       （"a" "b" 在 JS 是語法錯誤，而且會讓整頁的 script 全部不執行）。 */
    "grow.excl": "Excluded", "grow.exclNote": "stocks: still showing single-day moves beyond ±11% after adjustment. Taiwan has a 10% daily limit, so anything larger means the data itself is wrong.",
    "pmac.title": "Rates & Purchasing Power", "pmac.src": "Sources & Methodology",
    "pmac.disc": "Yields are annualized; CPI figures are cumulative period changes, not annualized rates. Cross-currency comparisons include FX risk. Not a principal guarantee or investment advice.",
    "pmac.why": "Why government-bond yields matter",
    "pmac.whyBody": "<p>Government-bond yields are not just numbers for bond investors. They are the opportunity cost of capital and a common foundation for pricing equities, mortgages, corporate funding and credit markets. Higher yields usually reduce the present value of future cash flows. Lower yields usually ease financial conditions, although they can also reflect concern about the economy.</p><h3>2Y: what the market expects the Fed to do next</h3><p>The two-year yield is especially sensitive to expectations for the next few rate decisions and inflation. A rapid rise often means the market is repricing rates as higher for longer; a rapid fall can mean stronger rate-cut expectations or rising economic risk.</p><h3>10Y: a key global pricing benchmark</h3><p>The ten-year yield is one of the world's most important long-term discount rates. Equity valuations, corporate funding, mortgages and credit spreads all respond to it, so a break out of a long-term range is rarely only a bond-market event.</p><h3>30Y: long-term US credit, fiscal risk and risk-free return</h3><p>The thirty-year yield reflects long-run inflation, fiscal deficits, bond supply and term premium. A sudden rise may mean investors demand more long-term compensation; a rapid fall may reflect safe-haven demand or weaker long-term growth expectations. No single signal is a trading instruction—read it together with the 2Y, 10Y and the full yield curve.</p>",
    "pmac.sources": "Taiwan 2Y and 10Y data come from the Taipei Exchange government-bond yield curve and are volume-weighted average yields from EBTS. A maturity may be temporarily omitted when no usable transaction is available that day.<br><br>Taiwan CPI uses the DGBAS consumer-price all-items index (2021 = 100). YTD cumulative CPI equals the latest index divided by last December's index minus one; five- and ten-year cumulative CPI compare with the same month five or ten years earlier. These are cumulative changes, not annualized rates.<br><br>US 2Y, 10Y and 30Y data come directly from the U.S. Treasury Daily Treasury Par Yield Curve Rates. Japan 2Y, 10Y and 30Y constant-maturity yields come from Japan's Ministry of Finance daily file. Three-year reference zones use the 20th and 80th percentiles only to show relative position. Sources: <a href=\"https://home.treasury.gov/resource-center/data-chart-center/interest-rates\" target=\"_blank\" rel=\"noopener\" style=\"color:var(--primary)\">U.S. Treasury</a> and Ministry of Finance Japan.",
    "mg.tw": "Taiwan Government Bonds", "mg.usrate": "US Treasuries", "mg.cpi": "Taiwan Cumulative CPI",
    "industry.title": "Industry Analysis", "industry.introT": "Where is capital concentrating, and is the advance broadening?",
    "industry.intro": "<p>This page separates the exchange’s broad sectors into <b>sub-industries</b> and multi-label <b>investment themes</b>, while retaining official sectors for comparison. Each group uses median 20/60-session returns, advancer share, above-60MA breadth and top-three contribution concentration.</p><p>Expand a group to see <b>why each stock is classified there</b>. Themes also show their frequent overlaps and overlap ratios. Sub-industries and themes are reviewed research labels used only on this page. Other screeners and stock pages retain official TWSE sectors. A theme needs at least three calculable stocks to rank; all readings are backward-looking and the current top-300 universe has survivorship bias.</p>",
    "industry.quad": "Strength Quadrants", "industry.rank": "Group Strength Ranking", "industry.loading": "Loading…",
    "industry.subindustry": "Sub-industries", "industry.theme": "Investment Themes", "industry.official": "TWSE Sectors", "industry.relevance": "Relevance",
    "industry.m20": "20D Momentum", "industry.m60": "60D Trend", "industry.win": "Advancer Share", "industry.above": "Above 60MA", "industry.high": "New Highs",
    "industry.structureNote": "Filters groups and stock lists only; momentum statistics still use the full approved sample.",
    "stock.title": "Stock Analysis", "stock.introT": "Price, trend, industry and fundamentals on one page",
    "stock.intro": "<p>Everything here comes from completed closing data. It helps explain the stock's current position, is not investment advice and does not predict the future.</p>", "stock.loading": "Loading stock data…",
    "stock.needCode": "Pick a stock from the screener results.",
    "stock.rank": "Cap rank", "stock.asof": "As of", "stock.close": "Close",
    "stock.strength": "Price strength", "stock.retDay": "-day return",
    "stock.chart": "Six-month close and volume", "stock.trendVol": "Trend and volatility",
    "stock.align": "MA alignment", "stock.vol": "Half-year annualised volatility",
    "stock.sectorPos": "Industry position", "stock.industry": "Industry",
    "stock.ind20": "Industry 20-day median", "stock.ind60": "Industry 60-day median",
    "stock.above60": "Share above 60MA", "stock.fund": "Fundamentals snapshot",
    "stock.per": "P/E", "stock.yield": "Dividend yield",
    "stock.revM": "Monthly revenue YoY", "stock.revAcc": "YTD revenue YoY",
    "stock.epsYoY": "EPS YoY", "stock.peers": "Same-industry 60-day comparison",
    "stock.noPeers": "Not enough same-industry names",
    "stock.fail": "Could not load this stock",
    "screen.trend": "🔥 Strong Trend", "screen.early": "🌱 Early Turn", "screen.weak": "🧊 Weak Watch",
    "screen.trendCond": "Trend Conditions", "screen.advanced": "Fundamentals & Advanced Data",
    "screen.eps": "Add the latest two years of H1/H2 EPS", "screen.epsNote": "An expandable half-year EPS section will appear below each company name.",
    "screen.valuation": "Show P/E and dividend yield",
    "screen.valuationNote": "P/E and dividend yield stay hidden by default; select this option to load and add both columns.",
    "screen.revM": "Show monthly YoY",
    "screen.revAcc": "Show YTD YoY",
    "screen.revYoyNote": "Monthly YoY and YTD YoY stay hidden by default; select these options to add the columns.",
    "screen.structure": "Trace pre-breakout structure (1–5 years)",
    "screen.structureFilter": "Breakout-structure filter",
    "screen.structureFilterNote": "Independently trace 1–5 years of consolidation and screen for matched or nearly complete structures.",
    "screen.structureNote": "Trace the prior high, maximum drawdown, consolidation length and breakout date, with a draggable chart of officially adjusted closing prices.",
    "price.basisNote": "Price basis: the displayed current close remains the official raw close; moving averages, recent returns and RS use closes adjusted with official corporate-action factors.",
    "screen.epsTitle": "H1/H2 Financial EPS", "screen.epsExplain": "H1 is Q1 + Q2 and H2 is Q3 + Q4. Results appear in an expandable section so four extra columns do not crowd desktop or mobile screens.",
    "screen.current": "Current filters: ", "screen.clear": "Reset",
    "screen.saveName": "Custom strategy name", "screen.save": "Save", "screen.saved": "Saved presets",
    "screen.apply": "Apply", "screen.delete": "Delete", "screen.export": "Export CSV",
    "screen.savedOk": "Preset saved on this device", "screen.appliedOk": "Preset applied",
    "screen.deletedOk": "Preset deleted", "screen.noPreset": "Choose a saved preset first",
    "screen.noResult": "Run the screen before exporting", "screen.exported": "CSV exported",
    /* --- 年化投報率 --- */
    "p7.title": "Annualized Return (TWR)",
    "twr.intro": "Uses Time-Weighted Return (TWR): each deposit/withdrawal splits the period into segments that are calculated separately and chained. Mid-year contributions or withdrawals will not distort the figure, so it reflects your actual trading performance. The period runs 1 Jan – 31 Dec; just fill in two numbers each month.",
    "twr.basic": "Setup", "twr.year": "Year",
    "twr.start": "Starting assets (1 Jan: cash + holdings)",
    "twr.monthly": "Monthly Entries",
    "twr.note": "“Net deposit” = money in minus money out (use a negative number for withdrawals, 0 if none). “Month-end assets” = cash + market value of all holdings on the last trading day. Leave future months blank — only months with month-end assets are calculated.",
    "twr.col.m": "Month", "twr.col.in": "Net Deposit", "twr.col.tot": "Month-End Assets",
    "twr.col.ret": "Monthly Return", "twr.col.cum": "Cumulative",
    "twr.calc": "Calculate", "twr.clear": "Clear all data",
    "twr.vs": "Beat the Market",
    "twr.vsNote": "See the TAIEX monthly moves, annual returns and each year's CPI change over the past two years, comparing nominal performance with price inflation.",
    "twr.vsBtn": "View TAIEX (last 2 years)",
    /* --- 共用股票選擇器 --- */
    "alert.ph": "Enter a ticker or name, e.g. 2330",
    "alert.notFound": "No match found (top 300 by market cap only)",
    "alert.picked": "Selected", "alert.repick": "Change ✕",
    /* --- 升級專業版 --- */
    "p5.title": "Pro｜New Highs", "p9.title": "Pro｜RS Ranking",
    "pro.head": "Paid plans in the works",
    "pro.body": "This is currently an internal beta; paid plans are being planned. Your support will go toward server costs and better data sources for faster loading.",
    "pro.nhTitle": "New-high Stock Screener", "pro.beta": "Prototype",
    "pro.nhBody": "One condition only: scan the top 300 TWSE and TPEx companies by market cap and find stocks that reached a <b>6-month, 1-year, 3-year, 5-year or all-time high</b> on any day in the selected period. This prototypes a future paid feature; subscription access is not enabled yet.",
    "pro.nh1": "Last day", "pro.nh3": "Last 3 days", "pro.nh5": "Last 5 days",
    "pro.nhBtn": "Screen New Highs",
    "rs.title": "RS Relative-Strength Ranking",
    "cs.title": "CAN SLIM Growth-Stock Screen",
    "cs.body": "William O'Neil's <b>CAN SLIM</b> breaks a leading growth stock into seven letters: accelerating earnings, price near new highs and a supportive market. This page checks every top-300 Taiwan stock rule by rule and lists the names that <b>pass all</b> or <b>miss only one</b>. Taiwan has no IBD RS Rating and different institutional-holding data, so S and L use Taiwan-available data and I is not included yet.",
    "cs.c": "Latest single-quarter EPS up ≥ 18% year over year",
    "cs.a": "3-year annual EPS CAGR ≥ 15% and 3-month average revenue growth ≥ 20%",
    "cs.n": "Close within 10% of the 240-day high close",
    "cs.s": "20-day average volume ≥ 500 lots (volume replaces float size)",
    "cs.l": "Positive 120-day gain that beats the TAIEX",
    "cs.i": "Institutional sponsorship: Taiwan data differs, not included",
    "cs.m": "Only buy when the TAIEX is above its 60-day MA",
    "cs.exitRule": "Exit reference (from the presentation's sell rules): close falls 6% below the highest close of the last 20 sessions, or the 8-day MA drops below the 20-day MA. The table flags exit signals that are active now, so you can check stocks you already hold.",
    "cs.btn": "Run CAN SLIM check",
    "rs.body": "<b>RS is not RSI.</b> This screen compares price gains among the top 300 companies over the selected period and converts them to a 1–99 market percentile. RS 90 means the stock performed better than roughly 90% of calculable peers. This is Stock Coffee's price percentile, not IBD's proprietary RS Rating.",
    "rs.period": "Comparison period", "rs.threshold": "Minimum RS",
    "rs.p20": "20 days (short term)", "rs.p60": "60 days (swing)",
    "rs.p120": "120 days (medium term)", "rs.p250": "250 days (long term)",
    "rs.btn": "Calculate RS Ranking",
    /* --- 說明頁 --- */
    "p6.title": "About", "help.about": "About this tool",
    "help.privacy": "Privacy Policy", "help.privacyLink": "Open privacy policy →",
    "help.body": "This is a tool built by someone who loves swing trading — for himself, and shared with fellow traders. It turns the after-close screening routine into an easy-to-read menu: find strong stocks with moving averages, check the market environment, spot pullback entries, and measure your real return. Everything is designed around a holding period of several months. Because of that, it does not yet serve day traders or overnight scalpers (which need real-time intraday data), nor is it well suited to long-term value investors (which needs deeper fundamental and industry research). That is not a limitation of ability — it is a choice. Doing one thing well beats doing everything halfway. The Articles section explains the features, use cases, limitations and risk controls. Please use this software according to your own investing experience. Nothing here constitutes investment advice.",
    /* --- 文章區 --- */
    "pm.title": "Articles",
    "pm.art": "Notes & Guides", "pm.artNote": "Free to read. More coming soon.",
    "pm.artLoading": "Fetching articles…", "pm.artEmpty": "Articles coming soon.",
    "pm.artFail": "Failed to load articles. Please try again later.",
    /* --- 載入彈窗與共用訊息 --- */
    "brew.title": "Brewing, please wait", "brew.connect": "Connecting…",
    "brew.macro": "Brewing macro data…",
    "msg.fail": "Failed to load. Please try again later.",
    "msg.timeout": "Timed out. Please try again later.",
    "msg.noData": "Data temporarily unavailable. Please try again later.",
    "msg.netFail": "Connection failed. Please try again later.",
    "msg.error": "Error",
  }
};
// 語言：網址帶 ?lang=en 優先（從英文文章頁回到 App 時用），否則沿用上次選擇
let LANG = (new URLSearchParams(location.search).get('lang') === 'en') ? 'en'
         : (localStorage.getItem('lang') || 'zh');
localStorage.setItem('lang', LANG);

const CAFE_THEMES=['auto','b','d','dark'];
const CAFE_DARK_MQ=window.matchMedia?matchMedia('(prefers-color-scheme: dark)'):null;
const CAFE_THEME_COLORS={b:'#263A2D',d:'#50302F',dark:'#15100C'};
function resolveCafeTheme(choice){return choice==='auto'?(CAFE_DARK_MQ&&CAFE_DARK_MQ.matches?'dark':'b'):choice}
function applyCafeTheme(name){
  const choice=CAFE_THEMES.includes(name)?name:'auto',theme=resolveCafeTheme(choice),root=document.documentElement;
  root.dataset.themeMode=choice;root.dataset.theme=theme;
  try{localStorage.setItem('cafe-theme-v2',choice)}catch(e){}
  document.querySelectorAll('[data-theme-choice]').forEach(el=>{const on=el.dataset.themeChoice===choice;el.classList.toggle('on',on);el.setAttribute('aria-pressed',on?'true':'false');const check=el.querySelector('.theme-check');if(check)check.textContent=on?'✓':''});
  const meta=document.querySelector('meta[name="theme-color"]');if(meta)meta.content=CAFE_THEME_COLORS[theme]||CAFE_THEME_COLORS.b;
}
if(CAFE_DARK_MQ&&CAFE_DARK_MQ.addEventListener)CAFE_DARK_MQ.addEventListener('change',()=>{if(document.documentElement.dataset.themeMode==='auto')applyCafeTheme('auto')});
function closeThemePicker(){const p=$('#themePicker');if(p)p.classList.remove('show')}
function openThemePicker(){
  const p=$('#themePicker');
  if(!p)return;
  p.classList.add('show');
}
function toggleThemePicker(e){
  if(e){e.preventDefault();e.stopPropagation();}
  const p=$('#themePicker');
  if(!p)return;
  if(p.classList.contains('show')) closeThemePicker();
  else openThemePicker();
}

function t(key, fallback){
  if (LANG === 'zh') return fallback;
  const v = (I18N[LANG] || {})[key];
  return v === undefined ? fallback : v;
}
function applyLang(){
  document.querySelectorAll('[data-i18n]').forEach(function(el){
    const key = el.getAttribute('data-i18n');
    if (!el.hasAttribute('data-zh')) el.setAttribute('data-zh', el.textContent);
    el.textContent = t(key, el.getAttribute('data-zh'));
  });
  document.querySelectorAll('[data-i18n-html]').forEach(function(el){
    /* 內含 <b>/<br> 等格式的段落：換 innerHTML，並保留中文原始 HTML */
    const key = el.getAttribute('data-i18n-html');
    if (!el.hasAttribute('data-zh-html')) el.setAttribute('data-zh-html', el.innerHTML);
    const zhHtml = el.getAttribute('data-zh-html');
    el.innerHTML = (LANG === 'zh') ? zhHtml : t(key, zhHtml);
  });
  document.querySelectorAll('[data-i18n-aria]').forEach(function(el){
    /* 只換 aria-label（螢幕閱讀器用），不動看得見的內容 */
    const key = el.getAttribute('data-i18n-aria');
    if (!el.hasAttribute('data-zh-aria')) el.setAttribute('data-zh-aria', el.getAttribute('aria-label') || '');
    el.setAttribute('aria-label', t(key, el.getAttribute('data-zh-aria')));
  });
  document.querySelectorAll('[data-i18n-ph]').forEach(function(el){
    const key = el.getAttribute('data-i18n-ph');
    if (!el.hasAttribute('data-zh-ph')) el.setAttribute('data-zh-ph', el.placeholder);
    el.placeholder = t(key, el.getAttribute('data-zh-ph'));
  });
  document.querySelectorAll('.q-zh').forEach(function(el){
    el.style.display = (LANG === 'zh') ? '' : 'none';
  });
  document.querySelectorAll('.q-en').forEach(function(el){
    el.style.display = (LANG === 'en') ? '' : 'none';
  });
  if (typeof window.refreshDailyMenuShareLang === 'function') window.refreshDailyMenuShareLang();
  const topArticlesLink = $('#topArticlesLink');
  if (topArticlesLink) topArticlesLink.href = (LANG === 'zh') ? '/articles' : '/en/articles';
  document.documentElement.lang = (LANG === 'zh') ? 'zh-Hant-TW' : 'en';
  const networkNotice = document.getElementById('networkNotice');
  if (networkNotice && networkNotice.classList.contains('show') &&
      typeof renderNetworkNotice === 'function') {
    networkNotice.replaceChildren();
    renderNetworkNotice(true);
  }

  // SEO：標題／canonical／og 隨「語言＋目前分頁」更新。
  // description 由伺服器端注入（爬蟲讀的是那一份），前端只需顧好標題與網址。
  const HOME_SEO = {
    zh: { t: '台股咖啡館 Stock Coffee｜大盤晴雨表・均線選股・飆股拉回找買點',
          d: '免費台股選股工具。用 5/10/20/60 均線與均線排列篩選市值前 300 大個股，找出強勢主流題材股與拉回買點，附大盤晴雨表、年化報酬率（TWR）計算機與台美日公債利率。免註冊、開啟即用。' },
    en: { t: 'Stock Coffee｜Market Barometer & Taiwan Stock Screener · Moving-Average Filter · Pullback Entry',
          d: 'Free Taiwan stock screener. Filter the top 300 companies by 5/10/20/60-day moving averages and MA alignment to find leading stocks and pullback entries. Includes a market barometer, TWR annualized-return calculator and US/Taiwan macro data. No sign-up needed.' }
  };
  const PAGE_SEO = {
    /* p2（大盤晴雨表）已於 2026-08 併入首頁，網址 301 導向 /，
       關鍵字改由首頁 title 承接。這裡不要再留 p2，否則切分頁時會抓到不存在的頁。 */
    p1:  { zh:'台股強勢股篩選｜站上跌破與均線排列條件',
           en:'Taiwan Stock Screener｜Moving-Average and MA-Alignment Filters' },
    p3:  { zh:'飆股拉回找買點｜收盤回到均線 ±3% 的台股清單',
           en:'Pullback Entry Screener｜Taiwan Stocks Back Within ±3% of a Moving Average' },
    pstructure:{ zh:'飆股結構回測｜台股結構階段與圖形型態篩選',
           en:'Breakout Structure Backtest｜Structure Stages & Optional Pattern Filters' },
    psearch:{ zh:'股票查詢｜市值前 300 大台股', en:'Stock Search｜Top 300 Taiwan Stocks' },
    p11: { zh:'強勢股整理觀察｜整理、轉強與突破候選清單',
           en:'Strong-stock Consolidation Watch｜Turning and Breakout Candidates' },
    pmac:{ zh:'利率與購買力｜台美日公債、台灣本年度／近五年／近十年累積 CPI',
           en:'Rates & Purchasing Power｜TW/US Bonds and Taiwan Cumulative CPI' },
    p7:  { zh:'年化投報率計算機｜時間加權報酬率（TWR）逐月試算',
           en:'Annualized Return Calculator｜Time-Weighted Return (TWR), Month by Month' },
    pm:  { zh:'投資教學文章｜台股動量交易、工具情境與風控',
           en:'Articles｜Taiwan Swing-Trading Guides and Risk Management' },
    p6:  { zh:'關於台股咖啡館｜這個選股工具適合誰、不適合誰',
           en:'About Stock Coffee｜Who This Screener Is (and Isn\'t) For' },
    p8:  { zh:'風控管理｜自選股 ATR、波動率、均線趨勢、換手率與 Beta',
           en:'Risk Dashboard｜ATR, Volatility, Trend, Turnover and Beta' },
    p5:  { zh:'專業版創新高股票篩選', en:'Pro New-high Stock Screener' },
    p9:  { zh:'RS 相對強弱排名｜台股市場百分位',
           en:'RS Relative-Strength Ranking｜Taiwan Stock Percentile' }
  };
  const shown = document.querySelector('.page.show');
  const pid = shown ? shown.id : 'home';
  const home = HOME_SEO[LANG];
  const brand = (LANG === 'zh') ? '台股咖啡館' : 'Stock Coffee';
  let title = home.t;
  if (pid !== 'home' && PAGE_SEO[pid]){
    title = PAGE_SEO[pid][LANG];
    if (title.indexOf(brand) < 0) title += '｜' + brand;   // 已含品牌名就不重複加
  }
  const path = (typeof PAGE_PATH !== 'undefined' && PAGE_PATH[pid]) ? PAGE_PATH[pid] : '/';
  const base = '__SITE_ORIGIN__';
  const zhU = base + path, enU = base + path + '?lang=en';
  const url = (LANG === 'en') ? enU : zhU;

  document.title = title;
  function setMeta(sel, val){ const m = document.querySelector(sel); if (m) m.setAttribute('content', val); }
  setMeta('meta[property="og:title"]', title);
  setMeta('meta[name="twitter:title"]', title);
  setMeta('meta[property="og:url"]', url);
  setMeta('meta[property="og:locale"]', (LANG === 'zh') ? 'zh_TW' : 'en_US');
  if (pid === 'home'){
    setMeta('meta[name="description"]', home.d);
    setMeta('meta[property="og:description"]', home.d);
    setMeta('meta[name="twitter:description"]', home.d);
  }
  const cn = document.querySelector('link[rel="canonical"]');
  if (cn) cn.setAttribute('href', url);
  const az = document.querySelector('link[hreflang="zh-Hant"]');
  if (az) az.setAttribute('href', zhU);
  const ae = document.querySelector('link[hreflang="en"]');
  if (ae) ae.setAttribute('href', enU);
  const ax = document.querySelector('link[hreflang="x-default"]');
  if (ax) ax.setAttribute('href', zhU);
}
function toggleLang(){
  LANG = (LANG === 'zh') ? 'en' : 'zh';
  localStorage.setItem('lang', LANG);
  try {
    const u = new URL(location.href);
    if (LANG === 'en') u.searchParams.set('lang', 'en');
    else u.searchParams.delete('lang');
    history.replaceState(null, '', u.pathname + u.search + u.hash);
  } catch(e) {}
  applyLang();
  if (typeof setupScreenTool === 'function'){ setupScreenTool('1'); setupScreenTool('3'); }
  if (typeof window.refreshMarketStatus === 'function') window.refreshMarketStatus();
  /* 動態資料卡不是 data-i18n 節點，切換語言時也必須重新繪製。 */
  if (typeof screenSummary === 'function') screenSummary();
  if (typeof IND_DATA !== 'undefined' && IND_DATA) renderIndustries();
  if (typeof STRUCTURE_SCREEN_DATA !== 'undefined' && STRUCTURE_SCREEN_DATA) renderBreakoutStructureScreen(STRUCTURE_SCREEN_DATA);
  if (typeof DATA_HEALTH !== 'undefined' && DATA_HEALTH) renderDataQuality();
  if (typeof GROW !== 'undefined' && GROW) growRender();
  if (typeof BEAT_DATA !== 'undefined' && BEAT_DATA) beatRender();
  if (typeof MACRO_DATA !== 'undefined' && MACRO_DATA && $('#macroBox')) renderMacro(MACRO_DATA, $('#macroBox'));
  if (typeof rkRender === 'function' && $('#rkList')) rkRender();
  if (typeof drawHomeIndex === 'function') {
    drawHomeIndex();
  }
  if (typeof loadStockDetail === 'function' && document.getElementById('pstock')?.classList.contains('show')) loadStockDetail();
  if (typeof desktopStockSearchRender === 'function') desktopStockSearchRender();
  /* 文章清單中英兩版都已在 HTML 內，applyLang 的 .q-zh/.q-en 會自動切換 */
}
function val(name){ const el = document.querySelector(`input[name=${name}]:checked`); return el ? el.value : ''; }

/* ---- API 防護：所有 /api 呼叫自動帶上 App token ---- */
/* ⚠ 飆股結構相關：探測必須用 /\/api\//，不可改回 indexOf('/api/')（prefix 會改寫字面量導致 401）。 */
const APP_TOKEN = "__APP_TOKEN__";
const _origFetch = window.fetch.bind(window);
window.fetch = (url, opts) => {
  opts = opts || {};
  /* /\/api\// 同時涵蓋 /api/、/tw/api/、/us/api/；且不會被 prefix 中介層
     把字面 '/api/' 改寫成 '/tw/api/' 後誤判。 */
  const isApi = typeof url === 'string' && /\/api\//.test(url);
  if (isApi) {
    opts.headers = Object.assign({}, opts.headers, {'X-App-Token': APP_TOKEN});
  }
  return _origFetch(url, opts).then(response => {
    /* HTTP 錯誤仍代表本站可達；離線提示只處理真正的網路連線失敗。 */
    if (isApi) markNetworkReachable();
    return response;
  }, error => {
    if (isApi) scheduleNetworkProbe(0);
    throw error;
  });
};

/* ---- PWA 基礎：以本站健康檢查判斷連線，不直接相信 navigator.onLine ---- */
let _pwaRefreshing = false;
let _networkFailures = 0;
let _networkProbeTimer = null;
let _networkProbeRunning = false;
function renderNetworkNotice(show){
  const el = document.getElementById('networkNotice');
  if (!el) return;
  if (show) {
    if (!el.firstChild) {
      const span = document.createElement('span');
      span.textContent = (typeof LANG !== 'undefined' && LANG === 'en')
        ? 'The site cannot be reached right now; quotes and screening results cannot update.'
        : '目前無法連上網站；行情與篩選結果暫時無法更新。';
      el.appendChild(span);
    }
    el.classList.add('show');
  } else {
    el.classList.remove('show');
    el.replaceChildren();
  }
}
function markNetworkReachable(){
  _networkFailures = 0;
  renderNetworkNotice(false);
}
function markNetworkFailure(){
  _networkFailures += 1;
  if (_networkFailures >= 2) renderNetworkNotice(true);
}
async function probeNetwork(){
  if (_networkProbeRunning) return;
  _networkProbeRunning = true;
  try {
    const response = await _origFetch('/healthz?_=' + Date.now(), {
      cache:'no-store', credentials:'same-origin'
    });
    if (response.ok) markNetworkReachable();
    else markNetworkFailure();
  } catch(e) {
    markNetworkFailure();
  } finally {
    _networkProbeRunning = false;
    if (_networkFailures === 1) scheduleNetworkProbe(1500);
  }
}
function scheduleNetworkProbe(delay){
  if (_networkProbeTimer) clearTimeout(_networkProbeTimer);
  _networkProbeTimer = setTimeout(() => {
    _networkProbeTimer = null;
    probeNetwork();
  }, Math.max(0, Number(delay) || 0));
}
async function registerPwa(){
  scheduleNetworkProbe(0);
  if (!('serviceWorker' in navigator)) return;
  try {
    const reg = await navigator.serviceWorker.register('/sw.js', {scope:'/'});
    function offerUpdate(worker){
      const box = document.getElementById('updateNotice');
      const btn = document.getElementById('updateAppBtn');
      if (!box || !btn || !worker) return;
      box.classList.add('show');
      btn.onclick = () => {
        _pwaRefreshing = true;
        btn.disabled = true;
        btn.textContent = '更新中…';
        worker.postMessage({type:'SKIP_WAITING'});
      };
    }
    if (reg.waiting && navigator.serviceWorker.controller) offerUpdate(reg.waiting);
    reg.addEventListener('updatefound', () => {
      const worker = reg.installing;
      if (!worker) return;
      worker.addEventListener('statechange', () => {
        if (worker.state === 'installed' && navigator.serviceWorker.controller) offerUpdate(worker);
      });
    });
    navigator.serviceWorker.addEventListener('controllerchange', () => {
      if (_pwaRefreshing) location.reload();
    });
  } catch(e) { /* PWA 不可用時仍維持一般網站功能 */ }
}
window.addEventListener('online', () => scheduleNetworkProbe(0));
window.addEventListener('offline', () => scheduleNetworkProbe(0));
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) scheduleNetworkProbe(0);
});
window.addEventListener('load', registerPwa);

/* ---- 安裝入口：Android/桌面用原生 prompt；iPhone 顯示加入主畫面步驟 ---- */
let _installPrompt = null;
const _installNav = document.getElementById('installPwaNav');
const _installModal = document.getElementById('installModal');
function isStandalone(){
  return window.matchMedia('(display-mode: standalone)').matches
      || window.matchMedia('(display-mode: fullscreen)').matches
      || navigator.standalone === true
      || (document.referrer || '').indexOf('android-app://') === 0;
}
function isIos(){
  return /iphone|ipad|ipod/i.test(navigator.userAgent)
      || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
}
function setInstallCopy(){
  const en = (typeof LANG !== 'undefined' && LANG === 'en');
  const title = document.getElementById('installTitle');
  const help = document.getElementById('installHelp');
  const cancel = document.getElementById('installCancel');
  const confirm = document.getElementById('installConfirm');
  if (title) title.textContent = en ? 'Install Stock Coffee' : '安裝台股咖啡館';
  if (cancel) cancel.textContent = en ? 'Maybe later' : '稍後再說';
  if (isIos()) {
    if (help) help.textContent = en
      ? 'Tap the Share button in your browser, then choose “Add to Home Screen”.'
      : '請點瀏覽器的「分享」按鈕，再選擇「加入主畫面」。';
    if (confirm) { confirm.textContent = en ? 'Got it' : '我知道了'; confirm.hidden = false; }
  } else {
    if (help) help.textContent = en
      ? 'Install it on your home screen and open it like an app.'
      : '安裝後可從手機主畫面直接開啟，使用方式就像一般 App。';
    if (confirm) { confirm.textContent = en ? 'Install' : '安裝'; confirm.hidden = false; }
  }
}
function showInstallEntry(){
  if (!_installNav || isStandalone()) return;
  if (isIos() || _installPrompt) _installNav.classList.add('ready');
}
function closeInstallModal(){ if (_installModal) _installModal.hidden = true; }
window.addEventListener('beforeinstallprompt', function(e){
  e.preventDefault();
  _installPrompt = e;
  showInstallEntry();
});
window.addEventListener('appinstalled', function(){
  _installPrompt = null;
  if (_installNav) _installNav.classList.remove('ready');
  closeInstallModal();
});
if (_installNav) _installNav.addEventListener('click', function(){
  setInstallCopy();
  if (_installModal) _installModal.hidden = false;
});
document.getElementById('installCancel').addEventListener('click', closeInstallModal);
document.getElementById('installConfirm').addEventListener('click', async function(){
  if (isIos() || !_installPrompt) { closeInstallModal(); return; }
  const prompt = _installPrompt;
  _installPrompt = null;
  closeInstallModal();
  await prompt.prompt();
  const result = await prompt.userChoice;
  if (!result || result.outcome !== 'accepted') showInstallEntry();
});
if (_installModal) _installModal.addEventListener('click', function(e){
  if (e.target === _installModal) closeInstallModal();
});
document.addEventListener('keydown', function(e){
  if (e.key === 'Escape' && _installModal && !_installModal.hidden) closeInstallModal();
});
showInstallEntry();


/* ---- 側邊選單 ---- */
const sidebar = $('#sidebar'), overlay = $('#overlay');
overlay.onclick = () => { sidebar.classList.remove('open'); overlay.classList.remove('show'); };
if ($('#menuCloseBtn')) $('#menuCloseBtn').onclick = () => {
  sidebar.classList.remove('open'); overlay.classList.remove('show');
};
/* 桌面側欄「更多」：不用原生 details，直接切換 class，避免桌面瀏覽器事件衝突。 */
document.querySelectorAll('#sidebar .nav-more-toggle').forEach(btn => {
  btn.addEventListener('click', e => {
    e.preventDefault(); e.stopPropagation();
    const more=btn.closest('.nav-more'), open=!more.classList.contains('open');
    more.classList.toggle('open',open); btn.setAttribute('aria-expanded',String(open));
  });
});
/* 分頁 id ↔ 網址路徑。每個功能頁都有自己的網址，伺服器只送出該頁的 HTML（各網址內容獨立，
   避免所有網址內文重複、被搜尋引擎判定為同一頁）。選單是真實連結，直接導覽。 */
const PAGE_PATH = { home:'/', p1:'/screener', p3:'/pullback', pstructure:'/breakout-structure', p11:'/consolidation',
                    pmac:'/macro', pind:'/industries', pstock:'/stock', psearch:'/search', p7:'/twr', p8:'/risk', pm:'/member',
                    p5:'/pro', p9:'/pro/rs', pbeat:'/outperform', pcanslim:'/canslim', p6:'/about', pmenu:'/menu' };

/* 載入後啟動該頁需要的資料（頁面本身已由伺服器標成 show） */
function goPage(pageId){
  if (pageId === 'p8') rkInit();
  document.querySelectorAll('.navitem').forEach(i =>
    i.classList.toggle('active', i.dataset.page === pageId));
  const el = $('#' + pageId);
  if (el && !el.classList.contains('show')){
    document.querySelectorAll('.page').forEach(p => p.classList.remove('show'));
    el.classList.add('show');
  }
  sidebar.classList.remove('open'); overlay.classList.remove('show');
  if (pageId === 'p7'){ buildTwTable(); }
  if (pageId === 'pmac'){ loadMacro(); }
  if (pageId === 'pind'){ loadIndustries(); }
  if (pageId === 'pstructure'){ loadBreakoutStructureScreen(); }
  if (pageId === 'pstock'){ loadStockDetail(); }
  if (pageId === 'psearch'){ initStockLookup(); }
  if (pageId === 'pgrow'){ loadGrowth(); }
  if (pageId === 'pbeat'){ loadOutperform(); }
  if (pageId === 'pm'){ loadArticles(); }
}
/* 目前這個網址對應的分頁（由伺服器端注入）。初始化放在整段 script 的最後執行，
   因為 goPage() 會用到 twBuilt / macroLoaded / alStocksLoaded 這些 let 變數，
   在它們宣告之前呼叫會踩到 TDZ（ReferenceError）。 */
const START_PAGE = '__START_PAGE__';
function revealHomeMarketCharts(){
  requestAnimationFrame(()=>{
    try{if(typeof drawHomeIndex==='function') drawHomeIndex();}catch(e){}
  });
}
(function(){
  const home=document.querySelector('#home'),btn=document.querySelector('#marketViewBtn');
  if(!home)return;
  const apply=on=>{
    home.classList.toggle('market-data-view',on);
    if(on) revealHomeMarketCharts();
    if(!btn)return;
    const zh=btn.querySelector('.q-zh'),en=btn.querySelector('.q-en');
    if(zh)zh.textContent=on?'收合今日市場':'展開今日市場';
    if(en)en.textContent=on?"Hide today's market":"Show today's market";
  };
  apply(new URLSearchParams(location.search).get('view')==='market-data');
  if(btn)btn.onclick=()=>apply(!home.classList.contains('market-data-view'));
})();
/* 首頁必須是實際 DOM 順序，不只靠 CSS order：
   今日市場（收合）→ 展開鈕 → 回顧 → 寬度 → 融資 → 大盤 K 棒 → 產業速報 → RS 指數。 */
function arrangeTwHomeDashboard(){
  const dash = document.querySelector('.home-dashboard');
  if (!dash) return;
  let nest = dash.querySelector('#marketDetails');
  if (!nest) {
    nest = document.createElement('div');
    nest.id = 'marketDetails';
  }
  const baro = dash.querySelector('#baroBox');
  if (baro) nest.appendChild(baro);
  const parts = [
    dash.querySelector('.market-now-hero'),
    dash.querySelector('.market-view-toggle'),
    dash.querySelector('.market-returns-card'),
    dash.querySelector('.market-breadth-card'),
    nest,
    dash.querySelector('.market-chart-card'),
    dash.querySelector('.home-industry'),
    dash.querySelector('.home-action-panel')
  ];
  parts.forEach(part => { if (part) dash.appendChild(part); });
  const oldMarket = dash.querySelector('.market-now');
  if (oldMarket && !oldMarket.children.length) oldMarket.remove();
  const oldGrid = dash.querySelector('.market-now-grid');
  if (oldGrid && !oldGrid.children.length) oldGrid.remove();
}
arrangeTwHomeDashboard();
applyCafeTheme(document.documentElement.dataset.themeMode||'auto');
const themePicker=$('#themePicker');
if(themePicker){
  themePicker.onclick=e=>e.stopPropagation();
  document.querySelectorAll('[data-theme-choice]').forEach(el=>el.onclick=e=>{e.stopPropagation();applyCafeTheme(el.dataset.themeChoice);closeThemePicker()});
  document.addEventListener('click',closeThemePicker);document.addEventListener('keydown',e=>{if(e.key==='Escape')closeThemePicker()});
}
applyLang();   /* 依上次選擇的語言與目前分頁初始化介面 */
fetch('/api/stocklist').then(r=>r.json()).then(list=>{rememberStocks(list);if(LANG==='en'){if(typeof GROW!=='undefined'&&GROW)growRender();if(typeof IND_DATA!=='undefined'&&IND_DATA)renderIndustries();}}).catch(()=>{});
const activeTab = START_PAGE === 'home' ? 'market'
                : (START_PAGE === 'p1' || START_PAGE === 'pind'
                   || START_PAGE === 'pstructure' || START_PAGE === 'p3'
                   || START_PAGE === 'p9' || START_PAGE === 'pbeat' || START_PAGE === 'pcanslim') ? 'screen'
                : START_PAGE === 'psearch' ? 'search' : 'more';
document.querySelectorAll('.app-tab').forEach(el =>
  el.classList.toggle('active', el.dataset.tab === activeTab));

/* 選單是真實連結，交給瀏覽器導覽即可；切語言時把 ?lang=en 帶過去 */
document.querySelectorAll('.navitem').forEach(item => item.onclick = (e) => {
  if (item.classList.contains('menu-action')) return;
  sidebar.classList.remove('open'); overlay.classList.remove('show');
  if (LANG === 'en' && item.dataset.page && item.getAttribute('href')){
    const h = item.getAttribute('href');
    if (h.indexOf('lang=') < 0) item.setAttribute('href', h + '?lang=en');
  }
});
if ($('#menuThemeBtn')) $('#menuThemeBtn').addEventListener('click', (e) => {
  e.preventDefault(); e.stopPropagation();
  sidebar.classList.remove('open'); overlay.classList.remove('show');
  openThemePicker();
});
if ($('#menuLangBtn')) $('#menuLangBtn').addEventListener('click', (e) => {
  e.preventDefault(); e.stopPropagation();
  toggleLang();
});

document.querySelectorAll('input[name=days]').forEach(r =>
  r.onchange = () => { const m = $('#modeCard'); if (m) m.style.display = val('days') === '3' ? '' : 'none'; });

/* ---- 共用：輪詢 job ---- */
function brewOpen(msg){
  $('#bmMsg').textContent = msg || '準備中…';
  $('#bmBarWrap').style.display = 'none';
  $('#bmPct').style.display = 'none';
  $('#brewModal').classList.add('show');
  document.body.style.overflow = 'hidden';
}
function brewUpdate(msg, pct){
  $('#bmMsg').textContent = msg || '處理中…';
  if (pct == null){
    $('#bmBarWrap').style.display = 'none';
    $('#bmPct').style.display = 'none';
  } else {
    $('#bmBarWrap').style.display = '';
    $('#bmPct').style.display = '';
    $('#bmBar').style.width = pct + '%';
    $('#bmPct').textContent = pct + '%';
  }
}
function brewClose(){
  $('#brewModal').classList.remove('show');
  document.body.style.overflow = '';
}

/* ⚠️⚠️ 伺服器出錯時回的是 HTML 錯誤頁，直接 r.json() 只會丟
   「SyntaxError: Unexpected token '<'」—— 真正的原因（幾號錯誤、錯誤內容）整個被蓋掉。
   2026-08-14 美股站就因此多花一整輪才查到是 NameError。先驗 Content-Type，把狀態碼跟內容帶出來。 */
async function readJson(r){
  const ct = r.headers.get("content-type") || "";
  if (!ct.includes("json")) {
    const body = (await r.text()).replace(/<[^>]*>/g, " ").trim().slice(0, 160);
    throw new Error("HTTP " + r.status + (body ? "：" + body : "（伺服器回了非 JSON 內容）"));
  }
  return r.json();
}

function runJob(url, params, btn, statusEl, onDone){
  /* btn 可以是 null —— 有些區塊改用展開觸發，沒有按鈕可以 disable */
  if (btn) btn.disabled = true;
  brewOpen(t('brew.connect','連線中…'));
  fetch(url, {method:'POST', headers:{'Content-Type':'application/json'},
              body:JSON.stringify(params)})
    .then(readJson)
    .then(({job_id}) => {
      const timer = setInterval(async () => {
        /* ⚠️ 這裡一定要 try/catch：setInterval 的 async callback 丟出例外不會被外層
           .catch 接到，會變成 unhandled rejection，而且計時器**永遠停不下來**
           —— 畫面就一直卡在「沖泡中」，看不出發生什麼事。 */
        let j;
        try {
          j = await readJson(await fetch('/api/job/' + job_id));
        } catch (e) {
          clearInterval(timer); if (btn) btn.disabled = false; brewClose();
          statusEl.textContent = t('msg.netFail','連線失敗') + '：' + e.message;
          return;
        }
        if (j.status === 'done') {
          clearInterval(timer); if (btn) btn.disabled = false; brewClose(); onDone(j);
        } else if (j.status === 'error') {
          clearInterval(timer); if (btn) btn.disabled = false; brewClose();
          statusEl.textContent = t('msg.error','錯誤') + '：' + j.error;
        } else {
          brewUpdate(j.status, j.progress != null ? j.progress : null);
        }
      }, 1500);
    })
    .catch(e => { if (btn) btn.disabled = false; brewClose();
                  statusEl.textContent = t('msg.netFail','連線失敗') + '：' + e.message; });
}

function kv(k, v){ return '<div class="kv"><span>' + k + '</span><b>' + v + '</b></div>'; }
/* 「收盤價」欄的資料日期。⚠️ 只寫「收盤價」使用者仍會以為是今天的，日期一定要講出來。
   盤中另有一欄「盤中價」，兩者是分開的：**篩選一律用收盤價算**。 */
function dataDateNote(j){
  if (!j || !j.data_date) return '';
  const q = j.quote || {};
  /* ⚠️ 盤中價多數是「買賣中價」，這句話必須講明白，不能只寫「盤中價」。 */
  const zh = `篩選以 ${j.data_date} 收盤價計算。`
    + (q.open ? `盤中價多為最佳買賣價的<b>中價</b>（證交所盤中不提供最後成交價），`
              + `每列標示種類與時間。` : '');
  const en = `Screening is based on closing prices as of ${j.data_date}.`
    + (q.open ? ` Intraday figures are mostly the <b>mid-price</b> of best bid/ask `
              + `(TWSE does not provide a last-trade price intraday); `
              + `each row shows its type and timestamp.` : '');
  return `<div class="status" style="margin-top:4px;color:#888;font-size:12px">`
    + (LANG==='en' ? en : zh) + `</div>`;
}

/* 盤中價那一格。
   ⚠️⚠️ **大部分數字是「買賣中價」，不是成交價。** 實測 MIS 的 z（成交價）
      幾乎永遠是 "-"（它只給「這一盤撮合到的」），所以改用最佳買賣價的中價。
      那是真正的即時價位，但**不是成交價** —— 每一格都要標出種類，
      否則就是換個地方重犯「現價其實是昨收」那個錯。
   ⚠️ 時間戳也要顯示。抓不到就「—」，不要拿收盤價充數。 */
const QKIND = {
  deal: {zh:'成交',   en:'Last'},
  mid:  {zh:'買賣中價', en:'Mid'},
  bid:  {zh:'最佳買價', en:'Bid'},   /* 委賣掛空，多半是漲停 */
  ask:  {zh:'最佳賣價', en:'Ask'},   /* 委買掛空，多半是跌停 */
};
function qkind(k){
  const o = QKIND[k]; if (!o) return '';
  return (LANG==='en') ? o.en : o.zh;
}
function quoteCell(s){
  if (s.last == null) return '<td style="color:#bbb">—</td>';
  const pct = (s.last_pct == null) ? '' :
    `<div style="font-family:var(--font-num);font-size:10px;color:${
      s.last_pct > 0 ? '#c0392b' : s.last_pct < 0 ? '#27713b' : '#888'}">${
      s.last_pct > 0 ? '+' : ''}${s.last_pct}%</div>`;
  const tag = [qkind(s.last_kind), s.last_ts].filter(Boolean).join(' ');
  const sub = tag ? `<div style="font-size:9px;color:#aaa">${tag}</div>` : '';
  return `<td>${s.last}${pct}${sub}</td>`;
}
function quoteKv(s){
  if (s.last == null) return '';
  const p = (s.last_pct == null) ? '' :
    ` (${s.last_pct > 0 ? '+' : ''}${s.last_pct}%)`;
  const tag = [qkind(s.last_kind), s.last_ts].filter(Boolean).join(' ');
  return kv(t('col.last','盤中價') + (tag ? ' ' + tag : ''), s.last + p);
}
async function drawQuote(){
  const btn = $('#qmoreBtn'), box = $('#qbox');
  if (!btn || !box) return;
  const wrap = box.querySelector(LANG === 'en' ? '.q-en' : '.q-zh') || box;
  const seen = [...wrap.querySelectorAll('.qcard')]
    .map(c => c.getAttribute('data-no')).filter(Boolean).join(',');
  btn.disabled = true;
  const old = btn.textContent;
  btn.textContent = t('home.more.loading', '沖泡中…');
  try {
    const j = await (await fetch('/api/quote-more?lang=' + LANG + '&seen=' + seen)).json();
    if (j.done){
      btn.textContent = t('home.more.done', '今天的都喝完了 ☕');
      return;                      // 保持 disabled
    }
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
let artLoaded = true;
function loadArticles(){ /* 文章清單已由伺服器渲染在 HTML 內（SEO 需要），不必再打 API */ }
/* 文章分類篩選：只隱藏不符合的項目，內容仍在 HTML 裡，搜尋引擎照樣讀得到。
   中英各有一份清單，用 .artbox 限定範圍，兩邊互不干擾。 */
function filterArt(sel){
  const box = sel.closest('.artbox') || document;
  const v = sel.value;
  box.querySelectorAll('.alinks li[data-tag]').forEach(li => {
    li.style.display = (!v || li.getAttribute('data-tag') === v) ? '' : 'none';
  });
}
let macroLoaded = false, MACRO_DATA = null;
/* 總經指標名稱（後端回傳中文）→ 英文，用 key 對照最穩 */
const MACRO_EN = {
  tw2y:"Taiwan 2Y Government Bond", tw10y:"Taiwan 10Y Government Bond",
  us2y:"US 2Y Treasury", us10y:"US 10Y Treasury", us30y:"US 30Y Treasury",
  jp2y:"Japan 2Y Government Bond", jp10y:"Japan 10Y Government Bond", jp30y:"Japan 30Y Government Bond",
  tw_cpi_ytd:"Taiwan YTD Cumulative CPI", tw_cpi_5y:"Taiwan 5-Year Cumulative CPI",
  tw_cpi_10y:"Taiwan 10-Year Cumulative CPI",
};
function macroName(key, zh){
  return (LANG === 'en' && MACRO_EN[key]) ? MACRO_EN[key] : zh;
}
function macroConclusion(text){
  if(LANG!=='en')return text;
  let m;
  if((m=text.match(/^(2Y|10Y|30Y) 趨勢反轉：近 10 個交易日轉為(上行|下行)。$/)))
    return `${m[1]} trend reversal: the latest 10 sessions turned ${m[2]==='上行'?'upward':'downward'}.`;
  if((m=text.match(/^30Y 五個交易日(上升|下降) ([\d.]+) bp，長端利率變動快速。$/)))
    return `30Y ${m[1]==='上升'?'rose':'fell'} ${m[2]} bp in five sessions; long-end yields moved rapidly.`;
  if((m=text.match(/^(10Y|30Y) ([\d.]+)% (突破|跌破)近三年關鍵(高檔|低檔)區 ([\d.]+)%.*$/)))
    return `${m[1]} at ${m[2]}% ${m[3]==='突破'?'broke above':'fell below'} the three-year ${m[4]==='高檔'?'upper':'lower'} reference zone at ${m[5]}%.`;
  if((m=text.match(/^(10Y－2Y|30Y－10Y) 利差跨越零軸：殖利率曲線由(正斜率|倒掛)轉為(正斜率|倒掛)。$/)))
    return `${m[1]} spread crossed zero: the curve shifted from ${m[2]==='正斜率'?'positive slope':'inversion'} to ${m[3]==='正斜率'?'positive slope':'inversion'}.`;
  if((m=text.match(/^(10Y－2Y|30Y－10Y) 近 20 個交易日(擴大|縮小) ([\d.]+) bp，曲線明顯(陡峭化|平坦化／加深倒掛)。$/)))
    return `${m[1]} spread ${m[2]==='擴大'?'widened':'narrowed'} ${m[3]} bp in 20 sessions; the curve ${m[4]==='陡峭化'?'steepened':'flattened or became more inverted'}.`;
  if(text==='目前未出現設定門檻內的重大反轉、區間突破或曲線急變。')
    return 'No major reversal, range break or abrupt curve move crossed the configured thresholds.';
  return text;
}
function macroTile(it){
  const unit = it.unit ? `<small>${it.unit}</small>` : '';
  let sub = it.date || '';
  if (it.base_date){
    sub += (LANG === 'en' ? ' · base ' : ' · 基期 ') + it.base_date;
  } else if (it.chg !== undefined){
    const arrow = it.chg > 0 ? '▲ +' : (it.chg < 0 ? '▼ ' : '・');
    sub += `　${arrow}${Math.abs(it.chg)}`;
  }
  const note = it.note ? `<div class="mnote" style="color:${it.color || 'var(--mocha)'}">${it.note}</div>` : '';
  return `<div class="mstat"><div class="ml">${macroName(it.key, it.label)}</div><div class="mv">${it.value}${unit}</div>${note}<div class="msub">${sub}</div></div>`;
}
let US_YIELD_DAYS = 756;
function yieldPeriodChange(rows,key){
  const valid=(rows||[]).filter(r=>Number.isFinite(Number(r[key])));
  if(valid.length<2)return null;
  const first=valid[0],last=valid[valid.length-1];
  const start=Number(first[key]),end=Number(last[key]);
  return {start,end,bp:(end-start)*100,startDate:first.date,endDate:last.date};
}
function yieldChart(rows, market='us', days=756){
  if (!rows || rows.length < 2) return '';
  rows = market==='us' ? rows.slice(-Math.min(rows.length, Number(days)||756)) : rows;
  const W=900,H=330,L=52,R=18,T=18,B=38, keys=[market+'2y',market+'10y',market+'30y'];
  const colors={[keys[0]]:'#c87533',[keys[1]]:'#3f718c',[keys[2]]:'#7a5b9e'};
  const vals=rows.flatMap(r=>keys.map(k=>Number(r[k])).filter(Number.isFinite));
  let min=Math.floor((Math.min(...vals)-.15)*2)/2, max=Math.ceil((Math.max(...vals)+.15)*2)/2;
  if(max<=min) max=min+1;
  const x=i=>L+i*(W-L-R)/(rows.length-1), y=v=>T+(max-v)*(H-T-B)/(max-min);
  let grid=''; for(let i=0;i<=4;i++){ const v=min+(max-min)*i/4, yy=y(v); grid+=`<line x1="${L}" y1="${yy}" x2="${W-R}" y2="${yy}" stroke="var(--grounds)"/><text x="${L-8}" y="${yy+4}" text-anchor="end" fill="var(--mocha)" font-size="11">${v.toFixed(1)}%</text>`; }
  const paths=keys.map(k=>{let d=''; rows.forEach((r,i)=>{if(Number.isFinite(Number(r[k]))) d+=(d?'L':'M')+x(i).toFixed(1)+' '+y(Number(r[k])).toFixed(1)+' ';}); return `<path d="${d}" fill="none" stroke="${colors[k]}" stroke-width="2.2"/>`;}).join('');
  const ticks=[0,Math.floor((rows.length-1)/2),rows.length-1].map(i=>`<text x="${x(i)}" y="${H-10}" text-anchor="middle" fill="var(--mocha)" font-size="11">${rows[i].date.slice(0,7)}</text>`).join('');
  const period=Number(days)===63 ? (LANG==='en'?'3 months':'三個月') : (Number(days)===252 ? (LANG==='en'?'1 year':'一年') : (LANG==='en'?'3 years':'三年'));
  const country=market==='jp'?(LANG==='en'?'Japan government bond yields — 3 years':'日圓利率｜日債 2Y／10Y／30Y 三年走勢'):(LANG==='en'?`US Treasury yields — ${period}`:`美債 2Y／10Y／30Y ${period}走勢`);
  const aria=market==='jp'?'Japan government bond 2, 10 and 30 year yield chart':'US Treasury 2, 10 and 30 year yield chart';
  const controls=market==='us'?`<div class="yield-periods" role="group" aria-label="${LANG==='en'?'Chart period':'圖表週期'}">${[[63,LANG==='en'?'3M':'3個月'],[252,LANG==='en'?'1Y':'1年'],[756,LANG==='en'?'3Y':'3年']].map(([value,label])=>`<button type="button" class="${Number(days)===value?'on':''}" data-yield-days="${value}">${label}</button>`).join('')}</div>`:'';
  const changeStrip=market==='us'?`<div class="yield-period-change"><div class="yield-period-change-title">${LANG==='en'?period+' change':period+'殖利率變化'}（${rows[0].date} → ${rows[rows.length-1].date}）</div><div class="yield-change-grid">${keys.map(k=>{const ch=yieldPeriodChange(rows,k);if(!ch)return'';const bp=(ch.bp>0?'+':'')+ch.bp.toFixed(0);return `<div class="yield-change-item"><div class="yield-change-main"><span class="yield-change-key">${k.slice(2).toUpperCase()}</span><b class="yield-change-value">${bp} bp</b></div><span class="yield-change-range">${ch.start.toFixed(2)}% → ${ch.end.toFixed(2)}%</span></div>`;}).join('')}</div></div>`:'';
  return `<div class="card yield-card" data-yield-card="${market}"><div class="yield-chart-head"><h2>${country}</h2>${controls}</div><div class="yield-legend"><span><i style="background:${colors[keys[0]]}"></i>2Y</span><span><i style="background:${colors[keys[1]]}"></i>10Y</span><span><i style="background:${colors[keys[2]]}"></i>30Y</span></div>${changeStrip}<svg class="yield-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="${aria}" data-market="${market}" data-min="${min}" data-max="${max}">${grid}${paths}${ticks}<g class="yield-hover" visibility="hidden" pointer-events="none"><line class="yield-cross" y1="${T}" y2="${H-B}" stroke="var(--espresso)" stroke-width="1" stroke-dasharray="4 3" opacity=".55"/>${keys.map(k=>`<circle data-key="${k}" r="5" fill="${colors[k]}" stroke="white" stroke-width="2"/>`).join('')}<g class="yield-tip"><rect width="220" height="124" rx="10" fill="var(--espresso)" opacity=".96"/><text x="15" y="27" fill="white" font-size="18" font-weight="700"></text><text data-key="${keys[0]}" x="15" y="56" fill="white" font-size="18"></text><text data-key="${keys[1]}" x="15" y="84" fill="white" font-size="18"></text><text data-key="${keys[2]}" x="15" y="112" fill="white" font-size="18"></text></g></g><rect class="yield-hit" x="${L}" y="${T}" width="${W-L-R}" height="${H-T-B}" fill="transparent" style="cursor:crosshair;touch-action:none"/></svg><div class="status">${LANG==='en'?'Hover or drag to inspect daily yields.':'將滑鼠移到圖上，或用手指拖曳，可查看每日利率。'}</div></div>`;
}
function setupYieldHover(svg, rows){
  if(!svg || !rows || rows.length<2) return;
  const W=900,H=330,L=52,R=18,T=18,B=38,min=Number(svg.dataset.min),max=Number(svg.dataset.max);
  const market=svg.dataset.market||'us',keys=[market+'2y',market+'10y',market+'30y'];
  const hover=svg.querySelector('.yield-hover'),cross=svg.querySelector('.yield-cross'),tip=svg.querySelector('.yield-tip');
  const x=i=>L+i*(W-L-R)/(rows.length-1), y=v=>T+(max-v)*(H-T-B)/(max-min);
  function show(ev){
    const rect=svg.getBoundingClientRect(),px=(ev.clientX-rect.left)*W/rect.width;
    const i=Math.max(0,Math.min(rows.length-1,Math.round((px-L)*(rows.length-1)/(W-L-R)))),row=rows[i],xx=x(i);
    hover.setAttribute('visibility','visible'); cross.setAttribute('x1',xx); cross.setAttribute('x2',xx);
    keys.forEach(k=>{const c=hover.querySelector(`circle[data-key="${k}"]`);c.setAttribute('cx',xx);c.setAttribute('cy',y(Number(row[k])));hover.querySelector(`text[data-key="${k}"]`).textContent=`${k.slice(2).toUpperCase()}: ${Number(row[k]).toFixed(2)}%`;});
    hover.querySelector('text:not([data-key])').textContent=row.date;
    tip.setAttribute('transform',`translate(${xx>W-245?xx-230:xx+10} ${T+8})`);
  }
  svg.addEventListener('pointermove',show); svg.addEventListener('pointerdown',show);
  svg.addEventListener('pointerleave',()=>hover.setAttribute('visibility','hidden'));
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
function setupCbcPolicyHome(){
  const panel=document.getElementById('cbcPolicyPanel');
  const rateBox=document.getElementById('cbcPolicyChart'),rateSrc=document.getElementById('cbcPolicyHistory');
  const cdBox=document.getElementById('cbcCdChart'),cdSrc=document.getElementById('cbcCdHistory');
  if(!panel)return;
  let history=[],cdHistory=[];
  try{history=JSON.parse(rateSrc?.textContent||'[]')}catch(e){}
  try{cdHistory=JSON.parse(cdSrc?.textContent||'[]')}catch(e){}
  if(!panel.dataset.cbcBound){
    panel.dataset.cbcBound='1';
    panel.querySelectorAll('[data-cbc-days]').forEach(btn=>btn.addEventListener('click',ev=>{
      ev.preventDefault();ev.stopPropagation();
      panel.querySelectorAll('[data-cbc-days]').forEach(b=>b.classList.toggle('on',b===btn));
      drawCbcPolicyChart(Number(btn.dataset.cbcDays)||1095,history);
    }));
    panel.querySelectorAll('[data-cbc-cd-days]').forEach(btn=>btn.addEventListener('click',ev=>{
      ev.preventDefault();ev.stopPropagation();
      panel.querySelectorAll('[data-cbc-cd-days]').forEach(b=>b.classList.toggle('on',b===btn));
      drawCbcCdChart(Number(btn.dataset.cbcCdDays)||1095,cdHistory);
    }));
  }
  if(history.length){
    const active=panel.querySelector('[data-cbc-days].on');
    drawCbcPolicyChart(Number(active?.dataset.cbcDays)||1095,history);
  }else if(rateBox){
    rateBox.innerHTML='<div class="status">央行政策利率資料暫時無法顯示。</div>';
  }
  if(cdHistory.length){
    const activeCd=panel.querySelector('[data-cbc-cd-days].on');
    drawCbcCdChart(Number(activeCd?.dataset.cbcCdDays)||1095,cdHistory);
  }else if(cdBox){
    cdBox.innerHTML='<div class="status">定期存單歷史正在建立，取得足夠資料後會自動顯示。</div>';
  }
}
function drawCbcPolicyChart(days,history){
  const box=document.getElementById('cbcPolicyChart');if(!box||!history.length)return;
  const now=new Date(),cut=new Date(now.getTime()-days*86400000);
  const sorted=[...history].sort((a,b)=>String(a.date).localeCompare(String(b.date)));
  let base=sorted[0];
  sorted.forEach(r=>{if(new Date(r.date+'T00:00:00')<=cut)base=r;});
  const rows=[{...base,date:cut.toISOString().slice(0,10)},...sorted.filter(r=>{const d=new Date(r.date+'T00:00:00');return d>cut&&d<=now;})];
  const latest=sorted[sorted.length-1];
  if(rows[rows.length-1]?.date!==now.toISOString().slice(0,10))rows.push({...latest,date:now.toISOString().slice(0,10)});
  const keys=['rediscount','secured','short_term'],labels={rediscount:'重貼現率',secured:'擔保放款',short_term:'短期融通'},colors={rediscount:'#c87533',secured:'#3f718c',short_term:'#7a5b9e'};
  const W=900,H=310,L=52,R=18,T=18,B=38,vals=rows.flatMap(r=>keys.map(k=>Number(r[k])).filter(Number.isFinite));
  let min=Math.floor((Math.min(...vals)-.15)*4)/4,max=Math.ceil((Math.max(...vals)+.15)*4)/4;if(max<=min)max=min+1;
  const times=rows.map(r=>new Date(r.date+'T00:00:00').getTime()),t0=times[0],t1=times[times.length-1]||t0+1;
  const x=i=>L+(times[i]-t0)*(W-L-R)/Math.max(1,t1-t0),y=v=>T+(max-v)*(H-T-B)/(max-min);
  let grid='';for(let i=0;i<=4;i++){const v=min+(max-min)*i/4,yy=y(v);grid+=`<line x1="${L}" y1="${yy}" x2="${W-R}" y2="${yy}" stroke="var(--grounds)"/><text x="${L-8}" y="${yy+4}" text-anchor="end" fill="var(--mocha)" font-size="11">${v.toFixed(2)}%</text>`;}
  const paths=keys.map(k=>{let d='';rows.forEach((r,i)=>{const xx=x(i),yy=y(Number(r[k]));if(!d)d=`M${xx.toFixed(1)} ${yy.toFixed(1)}`;else{const prevY=y(Number(rows[i-1][k]));d+=` L${xx.toFixed(1)} ${prevY.toFixed(1)} L${xx.toFixed(1)} ${yy.toFixed(1)}`;}});return `<path d="${d}" fill="none" stroke="${colors[k]}" stroke-width="2.4"/>`;}).join('');
  const ticks=[0,Math.floor((rows.length-1)/2),rows.length-1].map(i=>`<text x="${x(i)}" y="${H-10}" text-anchor="middle" fill="var(--mocha)" font-size="11">${rows[i].date.slice(0,7)}</text>`).join('');
  box.innerHTML=`<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="央行政策利率走勢圖">${grid}${paths}${ticks}<g class="cbc-hover" visibility="hidden" pointer-events="none"><line class="cbc-cross" y1="${T}" y2="${H-B}" stroke="var(--espresso)" stroke-width="1" stroke-dasharray="4 3" opacity=".55"/>${keys.map(k=>`<circle data-key="${k}" r="5" fill="${colors[k]}" stroke="white" stroke-width="2"/>`).join('')}<g class="cbc-tip"><rect width="245" height="136" rx="12" fill="var(--espresso)" opacity=".96"/><text x="16" y="29" fill="white" font-size="20" font-weight="700"></text>${keys.map((k,i)=>`<text data-key="${k}" x="16" y="${60+i*30}" fill="white" font-size="18"></text>`).join('')}</g></g><rect class="cbc-hit" x="${L}" y="${T}" width="${W-L-R}" height="${H-T-B}" fill="transparent" style="cursor:crosshair;touch-action:none"/></svg><div class="status">滑鼠移到圖上，或用手指拖曳，可查看日期與政策利率。</div>`;
  const svg=box.querySelector('svg'),hover=svg.querySelector('.cbc-hover'),cross=svg.querySelector('.cbc-cross'),tip=svg.querySelector('.cbc-tip');
  function show(ev){const rect=svg.getBoundingClientRect(),px=(ev.clientX-rect.left)*W/rect.width;let i=0,best=Infinity;rows.forEach((r,n)=>{const d=Math.abs(x(n)-px);if(d<best){best=d;i=n;}});const row=rows[i],xx=x(i);hover.setAttribute('visibility','visible');cross.setAttribute('x1',xx);cross.setAttribute('x2',xx);keys.forEach(k=>{const v=Number(row[k]),cy=y(v),circle=hover.querySelector(`circle[data-key="${k}"]`);circle.setAttribute('cx',xx);circle.setAttribute('cy',cy);hover.querySelector(`text[data-key="${k}"]`).textContent=`${labels[k]}：${v.toFixed(3).replace(/0+$/,'').replace(/\.$/,'')}%`;});hover.querySelector('text:not([data-key])').textContent=row.date;tip.setAttribute('transform',`translate(${xx>W-180?xx-155:xx+10} ${T+8}) scale(.6)`);}
  svg.addEventListener('pointermove',show);svg.addEventListener('pointerdown',show);svg.addEventListener('pointerleave',()=>hover.setAttribute('visibility','hidden'));
}
function drawCbcCdChart(days,history){
  const box=document.getElementById('cbcCdChart');if(!box||!history.length)return;
  const latestDate=new Date(history[history.length-1].date+'T00:00:00'),cut=new Date(latestDate.getTime()-days*86400000);
  let rows=[...history].filter(r=>new Date(r.date+'T00:00:00')>=cut).sort((a,b)=>String(a.date).localeCompare(String(b.date)));
  if(rows.length<2){box.innerHTML='<div class="status">這個期間的歷史資料仍在累積。</div>';return;}
  const W=900,H=280,L=68,R=18,T=18,B=38,vals=rows.map(r=>Number(r.value_yi)).filter(Number.isFinite);
  let min=Math.floor((Math.min(...vals)-500)/1000)*1000,max=Math.ceil((Math.max(...vals)+500)/1000)*1000;if(max<=min)max=min+1000;
  const times=rows.map(r=>new Date(r.date+'T00:00:00').getTime()),t0=times[0],t1=times[times.length-1]||t0+1;
  const x=i=>L+(times[i]-t0)*(W-L-R)/Math.max(1,t1-t0),y=v=>T+(max-v)*(H-T-B)/(max-min);
  let grid='';for(let i=0;i<=4;i++){const v=min+(max-min)*i/4,yy=y(v);grid+=`<line x1="${L}" y1="${yy}" x2="${W-R}" y2="${yy}" stroke="var(--grounds)"/><text x="${L-8}" y="${yy+4}" text-anchor="end" fill="var(--mocha)" font-size="11">${(v/10000).toFixed(1)}兆</text>`;}
  let d='';rows.forEach((r,i)=>{const xx=x(i),yy=y(Number(r.value_yi));d+=(d?' L':'M')+`${xx.toFixed(1)} ${yy.toFixed(1)}`;});
  const ticks=[0,Math.floor((rows.length-1)/2),rows.length-1].map(i=>`<text x="${x(i)}" y="${H-10}" text-anchor="middle" fill="var(--mocha)" font-size="11">${rows[i].date.slice(0,7)}</text>`).join('');
  box.innerHTML=`<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="定期存單未到期餘額走勢圖">${grid}<path d="${d}" fill="none" stroke="#3f718c" stroke-width="2.5"/>${ticks}<g class="cbc-cd-hover" visibility="hidden" pointer-events="none"><line class="cbc-cd-cross" y1="${T}" y2="${H-B}" stroke="var(--espresso)" stroke-width="1" stroke-dasharray="4 3" opacity=".55"/><circle r="5" fill="#3f718c" stroke="white" stroke-width="2"/><g class="cbc-cd-tip"><rect width="190" height="72" rx="10" fill="var(--espresso)" opacity=".96"/><text x="14" y="27" fill="white" font-size="16" font-weight="700"></text><text data-value x="14" y="55" fill="white" font-size="15"></text></g></g><rect x="${L}" y="${T}" width="${W-L-R}" height="${H-T-B}" fill="transparent" style="cursor:crosshair;touch-action:none"/></svg><div class="status">滑鼠移到圖上，或用手指拖曳，可查看日期與未到期餘額。</div>`;
  const svg=box.querySelector('svg'),hover=svg.querySelector('.cbc-cd-hover'),cross=svg.querySelector('.cbc-cd-cross'),circle=svg.querySelector('.cbc-cd-hover circle'),tip=svg.querySelector('.cbc-cd-tip');
  function show(ev){const rect=svg.getBoundingClientRect(),px=(ev.clientX-rect.left)*W/rect.width;let i=0,best=Infinity;rows.forEach((r,n)=>{const dist=Math.abs(x(n)-px);if(dist<best){best=dist;i=n;}});const row=rows[i],xx=x(i),v=Number(row.value_yi);hover.setAttribute('visibility','visible');cross.setAttribute('x1',xx);cross.setAttribute('x2',xx);circle.setAttribute('cx',xx);circle.setAttribute('cy',y(v));tip.querySelector('text:not([data-value])').textContent=row.date;tip.querySelector('[data-value]').textContent=`${(v/10000).toFixed(2)} 兆元｜${v.toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2})} 億元`;tip.setAttribute('transform',`translate(${xx>W-215?xx-200:xx+10} ${T+8})`);}
  svg.addEventListener('pointermove',show);svg.addEventListener('pointerdown',show);svg.addEventListener('pointerleave',()=>hover.setAttribute('visibility','hidden'));
}
function broadInflationCard(data){
  if(!data || !data.periods || !data.periods.length){
    return '<div class="card"><h2>廣義購買力通膨 <small style="font-size:.72em;font-weight:600;opacity:.72">推估值</small></h2><div class="status">推估通膨資料暫時無法完成計算；官方 CPI 仍可正常使用。</div></div>';
  }
  const rows=data.periods.map(p=>`<div class="mstat broad-inflation-stat"><div class="ml">${p.label}</div><div class="mv">${Number(p.broad).toFixed(2)}%</div><div class="broad-source-line">CPI ${Number(p.cpi).toFixed(2)}%</div><div class="broad-source-line">住宅價格 ${Number(p.housing).toFixed(2)}%</div></div>`).join('');
  return `<div class="card broad-inflation-card"><h2>${LANG==='en'?'Broad purchasing-power inflation':'廣義購買力通膨'} <small style="font-size:.72em;font-weight:600;opacity:.72">${LANG==='en'?'estimate':'推估值'}</small></h2><div class="macro-grid">${rows}</div><p style="margin:12px 0 0;font-size:12px;line-height:1.7;opacity:.78">CPI 75% + 住宅價格 25%，採幾何加權；這是 Stock Coffee 研究型購買力指標，不是官方 CPI。</p><div class="msub" style="margin-top:8px">${data.source_note||''} · 最新共同期間 ${data.source_period||''}</div></div>`;
}
function renderMacro(d, box){
  if (!d.items || !d.items.length){ box.innerHTML = '<div class="status">' + t('msg.noData','暫時無法取得資料，稍後再試。') + '</div>'; return; }
  macroLoaded = true; MACRO_DATA = d;
  const groups = [[t('mg.tw','台灣公債'), ['tw2y','tw10y']],
                  [t('mg.usrate','美國公債'), ['us2y','us10y','us30y']],
                  [LANG==='en'?'Japan government bonds':'日本公債（日圓利率）', ['jp2y','jp10y','jp30y']],
                  [t('mg.cpi','台灣累積 CPI'), ['tw_cpi_ytd','tw_cpi_5y','tw_cpi_10y']]];
  const byKey = {}; d.items.forEach(it => byKey[it.key] = it);
  const card = g => {
    const tiles = g[1].filter(k => byKey[k]).map(k => macroTile(byKey[k])).join('');
    return tiles ? `<div class="card"><h2>${g[0]}</h2><div class="macro-grid">${tiles}</div></div>` : '';
  };
  let html = `<div class="macro-countries">${groups.slice(0,3).map(card).join('')}</div>`;
  html += card(groups[3]);
  html += broadInflationCard(d.broad_inflation);
  html += `<div class="macro-yields">${yieldChart(d.yield_history, 'us', US_YIELD_DAYS)}${yieldChart(d.jp_yield_history, 'jp')}${usJapanSpreadChart(d.yield_history,d.jp_yield_history,US_JP_SPREAD_DAYS)}</div>`;
  if (d.yield_conclusions && d.yield_conclusions.length){
    html += `<div class="card"><h2>${LANG==='en'?'Yield curve reading':'殖利率判讀卡'}</h2><div class="reading-card"><div class="reading-row"><b>${LANG==='en'?'Data':'數據'}</b><span>${LANG==='en'?`Checked ${d.updated}; latest available closing yields.`:`資料檢查日 ${d.updated}；顯示最近可用收盤殖利率。`}</span></div><div class="reading-row"><b>${LANG==='en'?'Reading':'解讀'}</b><ul class="yield-findings">${d.yield_conclusions.map(c=>`<li class="${c.level||''}">${macroConclusion(c.text)}</li>`).join('')}</ul></div><div class="reading-row"><b>${LANG==='en'?'Limit':'限制'}</b><span>${LANG==='en'?'Rule-based review of past reversals, percentiles and curve spreads; it cannot predict the next rate move.':'依過去反轉、百分位與曲線利差整理，不能據此預測下一次利率方向。'}</span></div></div></div>`;
  }
  html += (LANG==='en')
    ? `<div class="status">Checked ${d.updated} · latest available close, not real-time</div>`
    : `<div class="status">資料檢查日：${d.updated}（顯示最近可用收盤值，非即時）</div>`;
  box.innerHTML = html;
  setupYieldHover(box.querySelector('.yield-chart[data-market="us"]'), d.yield_history.slice(-Math.min(d.yield_history.length, US_YIELD_DAYS)));
  setupYieldHover(box.querySelector('.yield-chart[data-market="jp"]'), d.jp_yield_history);
  setupSpreadHover(box.querySelector('.spread-chart'),usJapanSpreadRows(d.yield_history,d.jp_yield_history).slice(-Math.min(usJapanSpreadRows(d.yield_history,d.jp_yield_history).length,US_JP_SPREAD_DAYS)));
  box.querySelectorAll('[data-spread-days]').forEach(button=>button.addEventListener('click',()=>{
    US_JP_SPREAD_DAYS=Number(button.dataset.spreadDays)||756;
    renderMacro(d, box);
  }));
  box.querySelectorAll('[data-yield-days]').forEach(button=>button.addEventListener('click',()=>{
    US_YIELD_DAYS=Number(button.dataset.yieldDays)||756;
    renderMacro(d, box);
  }));
}
/* ---- 長期成長股列表 ---- */
let GROW = null, GROW_SORT = 'total';
function growNum(v, dp){
  return (v >= 0 ? '+' : '') + v.toLocaleString(undefined,
    {minimumFractionDigits: dp, maximumFractionDigits: dp}) + '%';
}
function growTable(){
  const rows = GROW.rows.slice().sort((a, b) =>
    GROW_SORT === 'total' ? b.total_pct - a.total_pct : b.cagr_pct - a.cagr_pct);
  /* 主數字＝目前排序的那一個，副數字放另一個 —— 排序切換時兩者對調，
     使用者眼睛不用在欄位間找。 */
  const byTotal = GROW_SORT === 'total';
  const pages = new Set((GROW.stock_pages || []).map(String));
  let h = `<div class="growlist">`;
  rows.forEach((r, i) => {
    const mark = r.full_period ? '' :
      ` <span title="${t('grow.shortT','上市未滿十年，年化不穩')}">⚠️</span>`;
    const main = byTotal ? growNum(r.total_pct, 1) : growNum(r.cagr_pct, 2);
    const sub = byTotal
      ? `${t('grow.cagr','年化')} ${growNum(r.cagr_pct, 2)}`
      : `${t('grow.total','累計')} ${growNum(r.total_pct, 1)}`;
    /* 台股用「代號 名稱」當主標，產業放第二行 —— 代號本身資訊量低，
       但使用者是用代號記股票的，兩個都要。 */
    const label = `${r.code}${(r.name||r.name_en) ? ' ' + stockName(r) : ''}`;
    h += `<div class="growrow${i < 3 ? ' top' : ''}">`
       + `<div class="growrk">${i + 1}</div>`
       + `<div class="growmid"><div class="growsym">`
       + (pages.has(String(r.code)) ? `<a href="/stock?code=${encodeURIComponent(r.code)}">${label}</a>` : label)
       + `</div>`
       + `<div class="growname">${industryName(r.industry || '')}</div></div>`
       + `<div class="growval"><div class="growtot">${main}</div>`
       + `<div class="growsub">${sub} · ${r.years.toFixed(1)}${t('grow.yr','年')}${mark}</div>`
       + `</div></div>`;
  });
  return h + '</div>';
}
function growRender(){
  const box = $('#resultGrow');
  if (!box || !GROW) return;
  const b = GROW.benchmark || {};
  const nBeat = GROW.rows.filter(r => r.cagr_pct > (b.cagr_pct || 0)).length;
  const nNeg = GROW.rows.filter(r => r.total_pct < 0).length;
  const sorted = GROW.rows.map(r => r.total_pct).sort((x, y) => x - y);
  const med = sorted[Math.floor(sorted.length / 2)];
  const on = s => GROW_SORT === s ? ' active' : '';
  const nEx = (GROW.excluded || []).length;
  box.innerHTML =
    `<div class="card"><h2>${t('grow.bench','同期加權指數')}</h2>`
    + `<div class="macro-grid">`
    + `<div class="mstat"><div class="ml">${t('grow.total','累計漲幅')}</div>`
    + `<div class="mv">${growNum(b.total_pct || 0, 1)}</div>`
    + `<div class="msub">${b.start_date || ''} ~ ${b.end_date || ''}</div></div>`
    + `<div class="mstat"><div class="ml">${t('grow.cagr','年化')}</div>`
    + `<div class="mv">${growNum(b.cagr_pct || 0, 2)}</div>`
    + `<div class="msub">${t('grow.benchNote','指數不含息，個股含息')}</div></div>`
    + `<div class="mstat"><div class="ml">${t('grow.beat','年化贏過大盤')}</div>`
    + `<div class="mv">${nBeat} / ${GROW.rows.length}</div>`
    + `<div class="msub">${t('grow.neg','十年負報酬')} ${nNeg}`
    + ` · ${t('grow.med','中位數')} ${growNum(med, 1)}</div></div>`
    + `</div></div>`
    + `<div class="card"><h2>${t('grow.rank','排名')}`
    + ` <small style="font-weight:400;opacity:.7">${t('grow.asof','資料截至')} ${GROW.as_of || '—'}</small></h2>`
    + `<div class="segbar">`
    + `<button class="segbtn${on('total')}" data-sort="total">${t('grow.byTotal','依累計漲幅')}</button>`
    + `<button class="segbtn${on('cagr')}" data-sort="cagr">${t('grow.byCagr','依年化報酬')}</button>`
    + `</div>` + growTable()
    + (nEx ? `<div class="status">${t('grow.excl','已剔除')} ${nEx} ${t('grow.exclNote','檔：還原後單日仍超過 ±11%，台股有漲跌幅限制，超過代表資料本身有問題')}</div>` : '')
    + `</div>`;
  box.querySelectorAll('.segbtn').forEach(btn => btn.onclick = () => {
    GROW_SORT = btn.dataset.sort; growRender();
  });
}
async function loadGrowth(){
  const st = $('#statusGrow');
  if (!st) return;
  st.textContent = t('grow.loading','讀取長期成長股資料…');
  try {
    /* ⚠️ 用 readJson：伺服器出錯時回的是 HTML，直接 .json() 只會看到
       「Unexpected token '<'」，查不出真正原因（2026-08-14 的教訓）。 */
    GROW = await readJson(await fetch('/api/growth'));
    st.textContent = '';
    growRender();
  } catch(e){
    st.textContent = t('grow.fail','讀取失敗') + '：' + e.message;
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
  const p = BEAT_PERIOD, bench = beatL('加權指數', 'TAIEX');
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
        + '個股採還原收盤（含息），加權指數不含息。',
        `Excess = stock's ${p}-day return − ${bench} ${beatPct(benchP)} over the same days. Universe: top ${d.universe} by market cap.`
        + (d.stale ? ` ${d.stale} stocks without a ${d.as_of} close (suspended or not updated) are excluded.` : '')
        + ' Stocks use adjusted closes (dividends included); the TAIEX does not.')}</p></div>`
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
function beatIndustry(r){ return r.industry || ''; }
function beatIndustryLabel(k){ return industryName(k); }
function beatStockLabel(r){ return r.code + ' ' + stockName(r); }
function loadOutperform(){
  const st = $('#statusBeat');
  if (!st || BEAT_DATA) return;
  st.textContent = '';
  runJob('/api/outperform', {}, null, st, j => { BEAT_DATA = j; beatRender(); });
}

/* ---- 全站資料品質提示：每個功能只顯示它真正依賴的資料來源。 ---- */
let DATA_HEALTH=null;
const PAGE_DATA_SOURCES={home:['market_close','market_breadth','margin','tw_yields','us_yields','jp_yields'],pind:['market_breadth'],pmac:['tw_yields','us_yields','jp_yields'],p1:['market_close'],p3:['market_close'],pstructure:['market_close'],pgrow:['market_close'],pbeat:['market_close'],p11:['market_close'],p7:['market_close'],p8:['market_close'],p10:['market_close'],p4:['market_close'],p5:['market_close'],p9:['market_close'],pstock:['market_close']};
function qualityChip(item){const cls={ok:'dq-ok',pending:'dq-pending',warn:'dq-warn',danger:'dq-danger'}[item.severity]||'dq-danger';const zh=`${item.label_zh||'資料'}：${item.status_zh||'更新失敗，沿用舊資料'}`;const en=`${item.label_en||'Data'}: ${item.status_en||'Update failed; using older data'}`;return `<span class="data-quality-chip ${cls}" title="${item.actual||''}"><span class="q-zh"${LANG==='zh'?'':' style="display:none"'}>${zh}</span><span class="q-en"${LANG==='en'?'':' style="display:none"'}>${en}</span></span>`}
function renderDataQuality(){if(!DATA_HEALTH)return;Object.entries(PAGE_DATA_SOURCES).forEach(([pid,keys])=>{const page=document.getElementById(pid);if(!page)return;let strip=page.querySelector(':scope > .data-quality-strip');if(!strip){strip=document.createElement('div');strip.className='data-quality-strip'}page.append(strip);strip.innerHTML=keys.map(k=>qualityChip(DATA_HEALTH.items[k]||{})).join('')})}
async function loadDataQuality(){try{DATA_HEALTH=await readJson(await fetch('/api/data-health'));renderDataQuality()}catch(e){DATA_HEALTH={items:{market_close:{severity:'danger',status_zh:'更新失敗，沿用舊資料',status_en:'Update failed; using older data',label_zh:'資料',label_en:'Data'}}};Object.keys(PAGE_DATA_SOURCES).forEach(k=>PAGE_DATA_SOURCES[k]=['market_close']);renderDataQuality()}}
loadDataQuality();

let IND_DATA=null, IND_SORT='median20', IND_STRUCTURE='', IND_KIND='subindustry', IND_RELEVANCE='', IND_QUERY='';
const IND_QUAD_EXPANDED={};
const indPct=v=>`<span style="color:${Number(v)>=0?'#c0392b':'#27ae60'}">${Number(v)>=0?'+':''}${Number(v).toFixed(2)}%</span>`;
const indDelta=v=>v==null?'—':`${Number(v)>=0?'▲':'▼'} ${Math.abs(Number(v)).toFixed(2)} ${LANG==='en'?'pp':'個百分點'}`;
function industryStructurePass(status){return !IND_STRUCTURE||status===IND_STRUCTURE||(IND_STRUCTURE==='qualified'&&(status==='matched'||status==='near'))||(IND_STRUCTURE==='all_stages'&&(status==='matched'||status==='near'||status==='developing'));}
function industryRelevancePass(level){return !IND_RELEVANCE||level==='core'||(IND_RELEVANCE==='important'&&level==='important');}
function industryRelevanceBadge(level){if(IND_KIND==='official'||!level)return '';const labels=LANG==='en'?{core:'Core',important:'Important',secondary:'Related'}:{core:'核心',important:'重要',secondary:'關聯'};return `<span class="ind-relevance-badge">${labels[level]||level}</span>`;}
function industryReason(s){if(IND_KIND==='official')return '';const reason=LANG==='en'?(s.reason_en||s.reason_zh):(s.reason_zh||s.reason_en);return reason?`<small class="ind-stock-reason"><b>${LANG==='en'?'Why:':'分類理由：'}</b>${screenEsc(reason)}</small>`:'';}
function industryInsight(r){
  const concentration=Number(r.leader_concentration_pct||0),concentrated=concentration>=60;
  if(r.quadrant==='recovery')return {cls:'early',label:LANG==='en'?'Short-term recovery':'短線轉強、長線仍弱',reading:LANG==='en'?'The 60-day trend is still weak, but the latest 20 days have turned positive: an early recovery, not a confirmed uptrend.':'60 日仍弱、最近 20 日已轉正，屬於復甦初期，還不是已確認的上升趨勢。'};
  if(r.quadrant==='weak')return {cls:'weak',label:LANG==='en'?'Broad weakness':'全面偏弱',reading:LANG==='en'?'Both short- and medium-term median returns remain negative; wait for participation to improve.':'短中期中位報酬皆為負，需等待上漲家數與趨勢改善。'};
  if(r.quadrant==='cooling')return {cls:'early',label:LANG==='en'?'Cooling from strength':'高檔降溫',reading:LANG==='en'?'The 60-day trend remains positive, but the latest 20 days have cooled.':'60 日趨勢仍為正，但近 20 日已降溫。'};
  if(concentrated)return {cls:'concentrated',label:LANG==='en'?'Few leaders':'少數領先',reading:LANG==='en'?'Most positive performance is concentrated in the top three stocks; the group has not strengthened broadly.':'正報酬多集中在前三檔，群組尚未全面轉強。'};
  if(Number(r.win20_pct)>=60)return {cls:'broad',label:LANG==='en'?'Broad advance':'全面轉強',reading:LANG==='en'?'Strength is supported by broad participation rather than only a few leaders.':'上漲家數過半且領先股不過度集中，整體轉強的可信度較高。'};
  return {cls:'early',label:LANG==='en'?'Mixed participation':'動能分歧',reading:LANG==='en'?'Momentum is positive, but participation is not yet broad; read returns together with breadth.':'動能為正但參與度仍不足，需搭配上漲家數判讀。'};
}
function industryStructureBadge(status){
  if(status==='matched')return `<span class="ind-structure-badge matched">${LANG==='en'?'Match':'結構符合'}</span>`;
  if(status==='near')return `<span class="ind-structure-badge near">${LANG==='en'?'Nearly complete':'接近完成'}</span>`;
  if(status==='developing')return `<span class="ind-structure-badge developing">${LANG==='en'?'Developing':'發展中'}</span>`;
  return '';
}
function staleNote(date){const d=new Date(String(date).slice(0,10)+'T12:00:00'),today=new Date();if(!Number.isFinite(d.getTime()))return LANG==='en'?' · ⚠️ Data date unavailable':' · ⚠️ 缺少資料日期';d.setHours(12,0,0,0);today.setHours(12,0,0,0);let n=0;while(d<today){d.setDate(d.getDate()+1);if(d.getDay()>0&&d.getDay()<6)n++;}return n>1?(LANG==='en'?` · ⚠️ ${n} weekdays behind; updating`:` · ⚠️ 落後 ${n} 個平日，正在更新`):'';}
function renderIndustries(){
  if(!IND_DATA)return;
  ['industries','subindustries','themes'].forEach(k=>(IND_DATA[k]||[]).forEach(g=>rememberStocks(g.stocks||g.leaders||[])));
  const structureSelect=$('#indStructureFilter');
  if(structureSelect){structureSelect.innerHTML=LANG==='en'?'<option value="">Any</option><option value="developing">Structure developing</option><option value="near">Nearly complete</option><option value="matched">Structure match</option><option value="all_stages">All structure candidates</option><option value="qualified">Match or nearly complete</option>':'<option value="">不限</option><option value="developing">結構發展中</option><option value="near">結構接近完成</option><option value="matched">結構符合</option><option value="all_stages">全部結構候選</option><option value="qualified">符合或接近完成</option>';structureSelect.value=IND_STRUCTURE;}
  const relevanceSelect=$('#indRelevanceFilter');
  if(relevanceSelect){relevanceSelect.innerHTML=LANG==='en'?'<option value="">All relevance</option><option value="important">Core + important</option><option value="core">Core only</option>':'<option value="">全部關聯</option><option value="important">核心＋重要</option><option value="core">只看核心</option>';relevanceSelect.value=IND_RELEVANCE;relevanceSelect.disabled=IND_KIND==='official';}
  const sourceRows=IND_KIND==='theme'?(IND_DATA.themes||[]):IND_KIND==='official'?(IND_DATA.industries||[]):(IND_DATA.subindustries||[]),query=IND_QUERY.trim().toLocaleLowerCase();
  const rows=[...sourceRows].map(r=>{const groupHit=!query||String(r.name).toLocaleLowerCase().includes(query);let visible=(r.stocks||r.leaders||[]).filter(s=>industryStructurePass(s.structure_status)&&industryRelevancePass(s.relevance));if(query&&!groupHit)visible=visible.filter(s=>(`${s.code} ${s.name} ${s.name_en||''}`).toLocaleLowerCase().includes(query));return Object.assign({},r,{_visibleStocks:visible});}).filter(r=>r._visibleStocks.length).sort((a,b)=>Number(b[IND_SORT])-Number(a[IND_SORT]));
  const labels=LANG==='en'?{median20:'20D median',median60:'60D median',win20_pct:'20D advancers',above60_pct:'Above 60MA',newhigh_pct:'60D highs'}:{median20:'20日中位',median60:'60日中位',win20_pct:'20日上漲',above60_pct:'站上季線',newhigh_pct:'創60日新高'};
  const structureDate=IND_DATA.structure_as_of?` · ${LANG==='en'?'structure':'結構'} ${IND_DATA.structure_as_of}`:'';
  const kindLabel=LANG==='en'?(IND_KIND==='theme'?'themes':IND_KIND==='official'?'TWSE sectors':'sub-industries'):(IND_KIND==='theme'?'概念題材':IND_KIND==='official'?'證交所產業':'細產業');
  $('#indStatus').textContent=(LANG==='en'?`As of ${IND_DATA.as_of} · ${rows.length} ranked ${kindLabel} · ${IND_DATA.sample} calculable stocks in the top ${IND_DATA.universe}${staleNote(IND_DATA.as_of)}`:`資料截至 ${IND_DATA.as_of} · ${rows.length} 組${kindLabel}參與排名 · 前 ${IND_DATA.universe} 大中 ${IND_DATA.sample} 檔可計算${staleNote(IND_DATA.as_of)}`)+structureDate;
  const meta=$('#indTaxonomyMeta');if(meta)meta.textContent=IND_KIND==='official'?(LANG==='en'?'Official TWSE classifications; groups with fewer than five calculable stocks are excluded.':'證交所官方分類；可計算樣本少於 5 檔不排名。'):(LANG==='en'?`Reviewed labels as of ${IND_DATA.taxonomy_as_of||'—'} · ${IND_DATA.taxonomy_coverage||0} of ${IND_DATA.sample} calculable stocks carry a reviewed sub-industry or theme label · minimum 3 stocks per group.`:`人工核准標籤截至 ${IND_DATA.taxonomy_as_of||'—'} · ${IND_DATA.sample} 檔可計算股票中 ${IND_DATA.taxonomy_coverage||0} 檔已有細產業或題材標籤 · 每組至少 3 檔才排名。`);
  const search=$('#indSearch');if(search){const searchLabel=LANG==='en'?'Search industry, theme, stock name or code':'搜尋產業、題材、股票名稱或代號';search.placeholder=searchLabel;search.setAttribute('aria-label',searchLabel);}const searchCount=$('#indSearchCount');if(searchCount)searchCount.textContent=query?(LANG==='en'?`${rows.length} groups`:`${rows.length} 組`):'';
  const activeFilters=Number(Boolean(IND_QUERY))+Number(Boolean(IND_STRUCTURE))+Number(Boolean(IND_RELEVANCE));const filterSummary=$('#indFilterSummary');if(filterSummary)filterSummary.textContent=LANG==='en'?`Filters ${activeFilters}`:`篩選 ${activeFilters} 項`;const sortSummary=$('#indFilterSort');if(sortSummary)sortSummary.textContent=`${labels[IND_SORT]} ↓`;
  $('#indRank').innerHTML=rows.length?rows.map((r,i)=>{const concentration=Number(r.leader_concentration_pct||0);const concentrated=concentration>=60;const allStocks=r._visibleStocks,insight=industryInsight(r);const overlaps=IND_KIND==='theme'?(r.overlaps||[]):[];const overlapHtml=overlaps.length?`<div class="ind-overlaps"><b>${LANG==='en'?'Frequently overlaps':'常一起出現的題材'}</b><div class="ind-overlap-list">${overlaps.map(x=>`<button type="button" class="ind-overlap-chip" data-overlap="${encodeURIComponent(x.name)}">${screenEsc(x.name)} <small>· ${x.count} ${LANG==='en'?'shared':'檔重疊'} · ${Number(x.pct).toFixed(1)}%</small></button>`).join('')}</div></div>`:'';return `<details class="ind-row"><summary>
    <span class="ind-name">${i+1}. ${r.name}<span class="ind-reading-badge ${insight.cls}">${insight.label}</span><small style="display:block;color:#999;font-weight:400">${IND_STRUCTURE||IND_RELEVANCE||IND_QUERY?allStocks.length+' / ':''}${r.count} ${LANG==='en'?'stocks · click for full list':'檔・點擊查看完整清單'}</small></span>
    <span class="ind-num"><small>${labels[IND_SORT]}</small><br><b>${IND_SORT.startsWith('median')?indPct(r[IND_SORT]):Number(r[IND_SORT]).toFixed(1)+'%'}</b></span>
    <span class="ind-num"><small>${LANG==='en'?'20D':'20日'}</small><br>${indPct(r.median20)}</span>
    <span class="ind-num"><small>${LANG==='en'?'60D':'60日'}</small><br>${indPct(r.median60)}</span>
    <span class="ind-num"><small>${LANG==='en'?'60MA':'季線'}</small><br>${r.above60_pct}%</span></summary>
    <div class="ind-change-grid"><div class="ind-change">${LANG==='en'?'20D vs prior 20D':'20 日較前 20 日'}<b>${indDelta(r.change20)}</b></div><div class="ind-change">${LANG==='en'?'60D vs prior 60D':'60 日較前 60 日'}<b>${indDelta(r.change60)}</b></div><div class="ind-change">${LANG==='en'?'Advance distribution':'漲勢分布'}<b>${concentrated?(LANG==='en'?'Concentrated':'偏集中'):(LANG==='en'?'Broad':'較分散')}</b><div class="ind-concentration"><div class="ind-concentration-track"><div class="ind-concentration-fill ${concentrated?'high':''}" style="width:${Math.min(100,concentration)}%"></div></div><small><span>${LANG==='en'?'Top 3':'前三檔'}</span><span>${concentration.toFixed(1)}%</span></small></div></div></div>
    <div class="reading-card"><div class="reading-row"><b>${LANG==='en'?'Data':'數據'}</b><span>${LANG==='en'?`20D median ${r.median20}%, 60D median ${r.median60}%, ${r.win20_pct}% advanced.`:`20 日中位報酬 ${r.median20}%，60 日中位報酬 ${r.median60}%，上漲家數比例 ${r.win20_pct}%。`}</span></div><div class="reading-row"><b>${LANG==='en'?'Reading':'解讀'}</b><span>${insight.reading}</span></div><div class="reading-row"><b>${LANG==='en'?'Limit':'限制'}</b><span>${LANG==='en'?'This is a current top-300, backward-looking sample and cannot predict whether sector strength will continue.':'這是目前前 300 大的回顧樣本，不能據此預測產業強勢是否延續。'}</span></div></div>${overlapHtml}
    <div class="ind-leaders"><b>${LANG==='en'?'Group stock list (click a stock)':'群組股票清單（點擊查看個股）'}</b><div class="ind-stock-list">${allStocks.map(s=>`<a class="ind-stock" href="/stock?code=${s.code}"><span class="ind-stock-main"><b>${s.code}</b> ${screenEsc(stockName(s))}${industryRelevanceBadge(s.relevance)}${industryStructureBadge(s.structure_status)}</span><span>${indPct(s.ret20)}</span>${industryReason(s)}</a>`).join('')}</div></div></details>`}).join(''):`<div class="ind-structure-empty">${LANG==='en'?'No group contains stocks matching these filters.':'目前沒有群組含有符合篩選條件的個股。'}</div>`;
  const qs=LANG==='en'?{strong:['Persistently Strong','Both 20D and 60D median returns are positive'],recovery:['Early Recovery','60D remains weak; 20D has turned positive'],cooling:['Cooling From Strength','60D remains positive; 20D has turned negative'],weak:['Persistently Weak','Both 20D and 60D median returns are negative']}:{strong:['持續強勢','20日、60日中位報酬皆為正'],recovery:['低檔轉強','60日仍弱，20日已轉正'],cooling:['高檔降溫','60日仍強，20日轉負'],weak:['持續偏弱','20日、60日中位報酬皆為負']};
  $('#indQuad').innerHTML=Object.entries(qs).map(([k,v])=>{const groupRows=rows.filter(r=>r.quadrant===k),expanded=Boolean(IND_QUAD_EXPANDED[IND_KIND+':'+k]),shown=expanded?groupRows:groupRows.slice(0,5),remaining=Math.max(0,groupRows.length-shown.length);return `<div class="ind-q"><b>${v[0]}</b><small style="color:#888">${v[1]}</small><div>${shown.map(r=>`<span class="ind-chip">${r.name} ${r.median20>=0?'+':''}${r.median20}%</span>`).join('')||`<span class="ind-chip">${LANG==='en'?'None':'目前無'}</span>`}</div>${groupRows.length>5?`<button class="ind-q-more" data-quad="${k}">${expanded?(LANG==='en'?'Show less':'收合'):(LANG==='en'?`Show all ${groupRows.length}`:`查看全部 ${groupRows.length} 組`)}${remaining?` · +${remaining}`:''}</button>`:''}</div>`}).join('');
  document.querySelectorAll('.ind-q-more').forEach(b=>b.onclick=()=>{const key=IND_KIND+':'+b.dataset.quad;IND_QUAD_EXPANDED[key]=!IND_QUAD_EXPANDED[key];renderIndustries();});
  document.querySelectorAll('.ind-overlap-chip').forEach(b=>b.onclick=()=>{IND_QUERY=decodeURIComponent(b.dataset.overlap||'');const search=$('#indSearch');if(search)search.value=IND_QUERY;renderIndustries();$('#indRank')?.scrollIntoView({behavior:'smooth',block:'start'});});
}
async function loadIndustries(){
  if(IND_DATA||!$('#indRank'))return;
  $('#indStatus').textContent=LANG==='en'?'Loading industry data…':'讀取產業資料…';
  try{const d=await readJson(await fetch('/api/industries'));if(!d.ok)throw Error(d.error||(LANG==='en'?'No data':'無資料'));IND_DATA=d;renderIndustries();}
  catch(e){$('#indStatus').textContent=LANG==='en'?'Industry analysis is being prepared. Please try again shortly.':'產業分析正在背景建立中，請稍後再試。';}
}
function industryRankLabel(index, median){
  const n=Number(median), rank=index+1, positive=Number.isFinite(n)&&n>0;
  if(LANG==='en'){
    if(!positive) return '#'+rank;
    return index===0?'Strongest recently':('Strong '+rank);
  }
  if(!positive) return '第'+rank;
  return index===0?'近期最強':('強勢 '+rank);
}
async function loadHomeIndustryBrief(){
  const box=$('#homeIndustryBrief');if(!box)return;
  try{
    const d=await readJson(await fetch('/api/industries'));if(!d.ok)throw Error();
    const top=[...(d.industries||[])].sort((a,b)=>Number(b.median20)-Number(a.median20)).slice(0,3);
    box.innerHTML=top.map((r,i)=>`<span>${industryRankLabel(i,r.median20)}・<b>${r.name}</b> ${indPct(r.median20)}</span>`).join('')
      +`<span>${LANG==='en'?'As of':'資料截至'} ${d.as_of}</span>`;
  }catch(e){box.innerHTML=`<span>${LANG==='en'?'Industry data is updating; check again shortly':'產業資料正在更新，點此稍後查看'}</span>`;}
}
document.querySelectorAll('#indTabs button').forEach(b=>b.onclick=()=>{IND_SORT=b.dataset.sort;document.querySelectorAll('#indTabs button').forEach(x=>x.classList.toggle('on',x===b));renderIndustries();if(window.matchMedia&&window.matchMedia('(max-width:560px)').matches&&$('#indFilterTools'))$('#indFilterTools').open=false;});
if($('#indStructureFilter'))$('#indStructureFilter').onchange=e=>{IND_STRUCTURE=e.target.value;renderIndustries();};
if($('#indRelevanceFilter'))$('#indRelevanceFilter').onchange=e=>{IND_RELEVANCE=e.target.value;renderIndustries();};
document.querySelectorAll('#indKindTabs button').forEach(b=>b.onclick=()=>{IND_KIND=b.dataset.kind;IND_RELEVANCE='';document.querySelectorAll('#indKindTabs button').forEach(x=>x.classList.toggle('on',x===b));renderIndustries();});
if($('#indSearch'))$('#indSearch').oninput=e=>{IND_QUERY=e.target.value;renderIndustries();};
if($('#indFilterTools')&&window.matchMedia&&window.matchMedia('(max-width:560px)').matches)$('#indFilterTools').open=false;
loadHomeIndustryBrief();

var HOME_INDEX_DAYS=63;   /* var：applyLang() 會在這行之前呼叫 drawHomeIndex，let 會踩 TDZ */
function drawHomeIndex(days){
  const box=$('#homeIndexChart');if(!box)return;
  if(days)HOME_INDEX_DAYS=days;
  let all=[];try{all=JSON.parse(box.dataset.series||'[]');}catch(e){}
  if(all.length<2){box.innerHTML=`<div class="status">${LANG==='en'?'Insufficient index data':'指數資料不足'}</div>`;return;}
  const en=LANG==='en';
  klineChart(box,all,{en,up:'#CB4B3A',down:'#4A7C64',range:HOME_INDEX_DAYS||63,avgVolume:true,median:true,
    ranges:[[21,en?'1M':'1 個月'],[63,en?'3M':'3 個月'],[126,en?'6M':'半年'],[250,en?'1Y':'1 年']],
    onRange:n=>{HOME_INDEX_DAYS=n;},
    fmtVol:v=>Math.round(v).toLocaleString()+(en?' ×NT$100M':' 億')});
}
try{drawHomeIndex();}catch(e){}

function stockPct(v){return v==null?'—':`<span class="${Number(v)>=0?'pos':'neg'}">${Number(v)>0?'+':''}${Number(v).toFixed(2)}%</span>`;}
/* 個股走勢圖：上方收盤折線，有成交量時下方加一條量柱。
   rows 每列 [日期, 收盤, 成交張數|null]；繪圖與滑鼠判讀共用 stockChartGeo，座標才不會錯位。 */
function stockChartGeo(rows){
  const hasVol=rows.some(r=>r[2]!=null&&Number(r[2])>0);
  const W=560,L=42,R=8,T=10,B=22,VH=hasVol?46:0,GAP=hasVol?8:0,H=190+VH+GAP;
  const vals=rows.map(x=>Number(x[1])),lo=Math.min(...vals),hi=Math.max(...vals),span=Math.max(.01,hi-lo);
  const priceBottom=H-B-VH-GAP,volTop=H-B-VH,volMax=Math.max(1,...rows.map(r=>Number(r[2])||0));
  const x=i=>L+i/(rows.length-1)*(W-L-R),y=v=>T+(hi-v)/span*(priceBottom-T);
  return {W,H,L,R,T,B,VH,hasVol,lo,hi,priceBottom,volTop,volMax,x,y};
}
function stockLots(v){
  if(v==null)return '';
  return LANG==='en'?`Volume ${Number(v).toLocaleString()} lots`:`成交量 ${Number(v).toLocaleString()} 張`;
}
function stockChart(rows){
  if(!rows||rows.length<2)return '';
  const g=stockChartGeo(rows),{W,H,L,R,T,B,lo,hi,x,y}=g;
  const pts=rows.map((r,i)=>`${x(i).toFixed(1)},${y(r[1]).toFixed(1)}`).join(' ');
  let vol='';
  if(g.hasVol){
    const bw=Math.max(1,(W-L-R)/rows.length*.7);
    vol=rows.map((r,i)=>{
      const v=Number(r[2])||0;if(!v)return '';
      const h=v/g.volMax*g.VH,up=i>0&&Number(r[1])>=Number(rows[i-1][1]);
      return `<rect x="${(x(i)-bw/2).toFixed(1)}" y="${(g.volTop+g.VH-h).toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" fill="${up?'var(--up)':'var(--down)'}" opacity=".45"/>`;
    }).join('')
    +`<text x="${L-5}" y="${g.volTop+8}" text-anchor="end" font-size="9" fill="#888">${LANG==='en'?'Vol':'量'}</text>`;
  }
  const yTop=g.hasVol?g.volTop+g.VH:H-B;
  return `<svg class="stock-detail-price-chart" viewBox="0 0 ${W} ${H}" aria-label="${LANG==='en'?'Six-month close and volume':'近半年收盤走勢與成交量'}" style="touch-action:none;cursor:crosshair"><text x="${L-5}" y="15" text-anchor="end" font-size="9" fill="#888">${hi.toFixed(0)}</text><text x="${L-5}" y="${g.priceBottom}" text-anchor="end" font-size="9" fill="#888">${lo.toFixed(0)}</text><line x1="${L}" x2="${W-R}" y1="${yTop}" y2="${yTop}" stroke="#d9c9b3"/>${vol}<polyline points="${pts}" fill="none" stroke="var(--caramel-2)" stroke-width="2"/><line class="stock-chart-guide" x1="0" x2="0" y1="${T}" y2="${yTop}" stroke="var(--mocha)" stroke-dasharray="3 3" opacity="0"/><circle class="stock-chart-dot" cx="0" cy="0" r="4" fill="var(--caramel-2)" stroke="var(--milk)" stroke-width="2" opacity="0"/><text x="${L}" y="${H-5}" font-size="9" fill="#888">${rows[0][0]}</text><text x="${W-R}" y="${H-5}" text-anchor="end" font-size="9" fill="#888">${rows.at(-1)[0]}</text></svg><div class="stock-chart-hover-read" style="min-height:22px;margin-top:6px;font:700 12px var(--font-num);color:var(--mocha)">${LANG==='en'?(g.hasVol?'Hover or tap the chart to see date, close and volume.':'Hover or tap the line to see date and close.'):(g.hasVol?'滑鼠移到圖上（手機點一下）即可在旁邊看到收盤價與成交量。':'滑鼠移到折線上（手機點一下）即可在旁邊看到收盤價。')}</div>`;
}
function initStockChartHover(svg,rows){
  if(!svg||!rows||rows.length<2||svg.dataset.hoverReady==='1')return;
  svg.dataset.hoverReady='1';
  const g=stockChartGeo(rows),{W,L,R,x,y}=g;
  const guide=svg.querySelector('.stock-chart-guide'),dot=svg.querySelector('.stock-chart-dot'),read=svg.nextElementSibling;
  const show=clientX=>{
    const rect=svg.getBoundingClientRect();
    const local=(clientX-rect.left)/Math.max(1,rect.width)*W;
    let i=Math.round((local-L)/Math.max(1,W-L-R)*(rows.length-1));
    i=Math.max(0,Math.min(rows.length-1,i));
    const price=Number(rows[i][1]),xx=x(i),yy=y(price);
    guide.setAttribute('x1',xx);guide.setAttribute('x2',xx);guide.setAttribute('opacity','.55');
    dot.setAttribute('cx',xx);dot.setAttribute('cy',yy);dot.setAttribute('opacity','1');
    // 價格與成交量直接標在游標（圓點）旁邊；用 getScreenCTM 換算，SVG 被拉伸留白時位置也正確。
    const host=svg.parentElement,m=svg.getScreenCTM();
    if(host&&m){
      if(getComputedStyle(host).position==='static')host.style.position='relative';
      let tip=host.querySelector('.stock-chart-tip');
      if(!tip){tip=document.createElement('div');tip.className='stock-chart-tip';host.appendChild(tip);}
      const lots=stockLots(rows[i][2]);
      tip.innerHTML=`<b>${price.toLocaleString()}</b>${lots?`<small class="stock-chart-tip-vol">${lots}</small>`:''}<small>${rows[i][0]}</small>`;
      const hr=host.getBoundingClientRect(),px=m.a*xx+m.c*yy+m.e-hr.left,py=m.b*xx+m.d*yy+m.f-hr.top;
      tip.style.display='block';
      const tw=tip.offsetWidth,th=tip.offsetHeight;
      let left=px+12,top=py-th-10;
      if(left+tw>hr.width-4)left=px-tw-12;
      if(top<4)top=py+12;
      tip.style.left=Math.max(4,left)+'px';tip.style.top=top+'px';
    }
  };
  const hide=()=>{guide.setAttribute('opacity','0');dot.setAttribute('opacity','0');const tip=svg.parentElement&&svg.parentElement.querySelector('.stock-chart-tip');if(tip)tip.style.display='none'};
  svg.addEventListener('pointermove',e=>show(e.clientX));
  svg.addEventListener('pointerdown',e=>{e.preventDefault();show(e.clientX)});
  svg.addEventListener('mouseleave',e=>{if(e.pointerType!=='touch')hide()});
}
async function loadStockDetail(){
  const box=$('#stockDetail'),st=$('#stockStatus');if(!box)return;
  const code=new URLSearchParams(location.search).get('code')||'';
  if(!/^\d{4}$/.test(code)){st.textContent=t('stock.needCode','請從選股結果選擇一檔股票。');return;}
  try{
    const d=await readJson(await fetch('/api/stock-detail?code='+encodeURIComponent(code)));if(!d.ok)throw Error(d.error||'無資料');
    rememberStocks([d].concat(d.peers||[]));
    st.textContent=staleNote(d.as_of).replace(' · ','');if(st.textContent)st.classList.add('ui-state','ui-stale');const f=d.fundamentals||{},ind=d.industry_stats||{};
    const metric=p=>`<div class="stock-metric"><small>${p}${t('stock.retDay','日報酬')}</small><b>${stockPct(d.returns[p])}</b><small>RS ${d.rs[p]??'—'}</small></div>`;
    box.innerHTML=`<div class="card"><div class="stock-hero"><div><h2>${d.code} ${stockName(d)}</h2><small>${t('stock.rank','市值排名')} ${d.rank} · ${industryName(d.industry)} · ${t('stock.asof','資料截至')} ${d.as_of}</small></div><div class="stock-price">${d.close}<small style="display:block">${t('stock.close','收盤價')}</small></div></div></div>
      ${d.outlook_html||''}
      <div class="card stock-strength-card"><h2>${t('stock.strength','價格強弱')}</h2><div class="stock-metrics">${['20','60','120','250'].map(metric).join('')}</div></div>
      <div class="card stock-chart"><h2>${LANG==='en'?'Price (candles) and volume':'股價 K 棒與成交量'}</h2><div class="kline-box"></div></div>
      <div class="card stock-trend-card"><h2>${t('stock.trendVol','目前趨勢與波動')}</h2><div class="stock-facts"><div><span>${t('stock.align','均線排列')}</span><b>${alignName(d.trend)}</b></div><div><span>${t('stock.vol','近半年年化波動率')}</span><b>${d.volatility==null?'—':d.volatility+'%'}</b></div>${Object.entries(d.mas||{}).map(([p,v])=>`<div><span>${p}MA</span><b>${v}</b></div>`).join('')}</div></div>
      <div class="card stock-industry-card"><h2>${t('stock.sectorPos','所屬產業位置')}</h2><div class="stock-facts"><div><span>${t('stock.industry','產業')}</span><b>${industryName(d.industry)}</b></div><div><span>${t('stock.ind20','產業 20 日中位')}</span><b>${stockPct(ind.median20)}</b></div><div><span>${t('stock.ind60','產業 60 日中位')}</span><b>${stockPct(ind.median60)}</b></div><div><span>${t('stock.above60','站上季線比例')}</span><b>${ind.above60_pct==null?'—':ind.above60_pct+'%'}</b></div></div></div>
      <div class="card stock-fundamentals-card"><h2>${t('stock.fund','基本面摘要')}</h2><div class="stock-facts"><div><span>${t('stock.per','本益比')}</span><b>${f.per??'—'}</b></div><div><span>${t('stock.yield','殖利率')}</span><b>${f.yield==null?'—':f.yield+'%'}</b></div><div><span>${t('stock.revM','月營收年增')}</span><b>${stockPct(f.revenue_m)}</b></div><div><span>${t('stock.revAcc','累計營收年增')}</span><b>${stockPct(f.revenue_acc)}</b></div><div><span>${f.eps_label||'最近半年'} ${t('stock.epsYoY','EPS 年增')}</span><b>${stockPct(f.eps_half)}</b></div></div></div>
      <div class="card stock-quarter-card"><h2>${LANG==='en'?'This and last year quarterly EPS':'今年與去年季度 EPS'}</h2><p class="note">${LANG==='en'?'Reported single-quarter EPS; missing reports are retried automatically.':'已公布的單季實際 EPS；尚缺的季度由排程持續補抓。'}</p><div class="stock-metrics">${[new Date().getFullYear(),new Date().getFullYear()-1].flatMap(y=>[1,2,3,4].map(q=>{const r=(f.reported_eps?.quarters||[]).find(r=>r.year===y&&r.quarter===q);return `<div class="stock-metric"><small>${y} Q${q}</small><b>${r?.eps??'—'}</b><small>${r?.currency||''} ${r?.period_end||''}</small></div>`})).join('')}</div><p><a href="/eps-data-status">${LANG==='en'?'Quarterly EPS coverage':'查看季度 EPS 完整度'}</a></p><p class="note">${f.reported_eps?.source||'FinMind / MOPS'} · ${f.reported_eps?.fetched_at||'等待更新'}</p></div>
      <div class="card stock-eps-forecast-card" data-eps-code="${d.code}" data-eps-price="${d.close}"><h2>市場 EPS 預估</h2><div class="tw-eps-private-status status">登入後可查看未來 EPS 預估。</div></div>
      <div class="card stock-peers-card"><h2>${t('stock.peers','同產業 60 日比較')}</h2>${(d.peers||[]).map(p=>`<a class="stock-peer" href="/stock?code=${p.code}"><span><b>${p.code}</b> ${stockName(p)}</span><span>${stockPct(p.ret60)}</span></a>`).join('')||'<div class="status">'+t('stock.noPeers','同產業樣本不足')+'</div>'}</div>`;
    klineChart(box.querySelector('.kline-box'), d.chart, {en:LANG==='en', up:'#CB4B3A', down:'#4A7C64',
      fmtVol:v=>LANG==='en'?Number(v).toLocaleString()+' lots':Number(v).toLocaleString()+' 張'});
    loadPrivateTwEpsForecast(d.code, d.close);
  }catch(e){st.textContent=e.message||t('stock.fail','個股資料讀取失敗');}
}

function renderPrivateTwEpsForecast(card, data, price){
  if(!card)return;
  const x=data||{},rows=x.estimates||[];
  if(!rows.length){
    card.innerHTML='<h2>市場 EPS 預估</h2><div class="status">目前尚未找到公開 EPS 預估資料。背景排程會定期重新搜尋。</div><div style="margin-top:8px"><a href="/eps-forecast-coverage" style="color:var(--primary);font-weight:800">查看 EPS 預估覆蓋 →</a></div>';
    return;
  }
  const byYear=new Map(rows.map(r=>[Number(r.fiscal_year),Number(r.eps)]));
  const firstYear=new Date().getFullYear(),targets=[firstYear,firstYear+1,firstYear+2],targetEps=targets.map(y=>byYear.get(y));
  const hasThree=targetEps.every(Number.isFinite),canCagr=hasThree&&targetEps.every(v=>v>0);
  const cagr=canCagr?(Math.pow(targetEps[2]/targetEps[0],1/2)-1)*100:null;
  const cagrHtml=hasThree?`<div class="status" style="margin:0 0 12px"><b>${targets[0]}→${targets[2]} EPS CAGR：</b>${cagr==null?'EPS 含非正值，無法計算':cagr.toFixed(1)+String.fromCharCode(37)}</div>`:'';
  const cards=rows.map(r=>{const eps=Number(r.eps),forwardPe=Number.isFinite(Number(price))&&Number(price)>0&&Number.isFinite(eps)&&eps>0?Number(price)/eps:null;return `<div class="stock-metric"><small>${r.fiscal_year||'—'}E</small><b>${r.eps==null?'—':eps.toFixed(2).replace(/0+$/,'').replace(/\.$/,'')}</b><small>${r.low!=null||r.high!=null?'低 '+(r.low??'—')+' / 高 '+(r.high??'—'):''}</small><small>Forward P/E ${forwardPe==null?'—':forwardPe.toFixed(1)+'x'}</small></div>`}).join('');
  card.innerHTML=`<h2>市場 EPS 預估</h2>${cagrHtml}<div class="stock-metrics">${cards}</div><div style="font-size:12px;color:var(--mocha);margin-top:10px;line-height:1.7">Forward P/E 以目前收盤價 ÷ 該年度預估 EPS 計算。<br>資料來源：${x.source_url?`<a href="${x.source_url}" target="_blank" rel="noopener" style="color:var(--primary);font-weight:800">${x.source||'公開來源'}</a>`:(x.source||'公開來源')}<br>${x.note||'預估值可能隨分析師更新而變動。'}</div><div style="margin-top:8px"><a href="/eps-forecast-coverage" style="color:var(--primary);font-weight:800">查看 EPS 預估覆蓋 →</a></div>`;
}

async function loadPrivateTwEpsForecast(code, price){
  const card=document.querySelector('.stock-eps-forecast-card[data-eps-code="'+String(code)+'"]');
  if(!card)return;
  const client=window.StockCoffeeAccount;
  if(!client||!client.isSignedIn()){
    const st=card.querySelector('.tw-eps-private-status');
    if(st)st.textContent='登入後可查看未來 EPS 預估。';
    return;
  }
  try{
    const body=await client.api('/tw-eps-forecast/'+encodeURIComponent(code));
    renderPrivateTwEpsForecast(card, body.data||{}, price);
  }catch(e){
    const st=card.querySelector('.tw-eps-private-status')||card;
    st.textContent=(e&&e.message)||'EPS 預估目前無法載入。';
  }
}
window.addEventListener('stockcoffee-auth-changed',()=>{
  const card=document.querySelector('.stock-eps-forecast-card[data-eps-code]');
  if(card)loadPrivateTwEpsForecast(card.dataset.epsCode, card.dataset.epsPrice);
});

function loadMacro(){
  const box = document.getElementById('macroBox');
  if (macroLoaded || !box) return;
  brewOpen(t('brew.macro','沖泡總經數據中…'));
  fetch('/api/macro').then(readJson).then(d => {
    if (d.items){ brewClose(); renderMacro(d, box); return; }
    if (!d.job_id){ brewClose(); box.innerHTML = '<div class="status">' + t('msg.noData','暫時無法取得資料，稍後再試。') + '</div>'; return; }
    let n = 0;
    const timer = setInterval(async () => {
      n++;
      if (n > 60){ clearInterval(timer); brewClose();
        box.innerHTML = '<div class="status">' + t('msg.timeout','載入逾時，請稍後再試。') + '</div>'; return; }
      try {
        const j = await (await fetch('/api/job/' + d.job_id)).json();
        if (j.status === 'done'){ clearInterval(timer); brewClose(); renderMacro(j, box); }
        else if (j.status === 'error'){ clearInterval(timer); brewClose();
          box.innerHTML = '<div class="status">' + t('msg.fail','載入失敗') + '：' + (j.error || '') + '</div>'; }
        else { brewUpdate(j.status || '處理中…', j.progress != null ? j.progress : null); }
      } catch(e){}
    }, 2000);
  }).catch(() => { brewClose(); box.innerHTML = '<div class="status">' + t('msg.fail','載入失敗，稍後再試。') + '</div>'; });
}
/* 後端回傳的分析文字（大盤晴雨表）→ 英文。
   先查整句對照，查不到再逐詞替換，確保有變數插值的句子也能翻。 */
const BARO_SENT = {
  "均線糾結方向未明，建議等待突破方向再操作": "MAs are converging with no clear direction — wait for a breakout.",
  "短線回到10日線支撐時可以做多": "Consider long entries on pullbacks to the 10MA (short term).",
  "全面空頭排列，不建議做多，等待底部訊號": "Fully bearish alignment — avoid longs; wait for a bottoming signal.",
  "不建議短中線投資人做多": "Not advisable for short/medium-term traders to go long.",
  "中線回到季線支撐時可以做多": "Consider long entries on pullbacks to the 60MA (medium term).",
  "短線回到月線支撐時可以做多": "Consider long entries on pullbacks to the 20MA (short term).",
  "均線排列交錯，趨勢不明，建議觀望等排列明朗": "MAs are mixed and the trend is unclear — stay on the sidelines.",
  "無法判斷": "Not determinable", "資料不足": "Insufficient data",
  "符合危機入市情況": "Crisis-entry condition met",
  "初步符合危機入市情況": "Crisis-entry condition partially met",
  "可以計畫建倉": "Consider planning an entry",
  "可以建倉 2~3 成資金": "Consider deploying 20–30% of capital",
  "可以建倉 4~6 成資金": "Consider deploying 40–60% of capital",
};
const BARO_TERMS = [
  ["多頭排列", "Bullish alignment"], ["空頭排列", "Bearish alignment"],
  ["均線糾結", "MA convergence"], ["均線交錯", "MA crossover"],
  ["5日線", "5MA"], ["10日線", "10MA"], ["月線", "20MA"], ["季線", "60MA"],
  ["半年線", "120MA"], ["年線", "240MA"], ["2年線", "480MA"],
  ["短中", "short/medium"], ["中", "medium"], ["短", "short"],
  ["收斂糾結", "converging"], ["資料不足", "insufficient data"],
  ["目前大盤價格已至", "Index is now within ±2% of "], ["±2% 範圍", ""],
  ["、", ", "], ["：", ": "], ["（", " ("], ["）", ")"],
];
function baroTxt(zh){
  if (LANG !== 'en' || !zh) return zh;
  if (BARO_SENT[zh]) return BARO_SENT[zh];
  let out = zh;
  for (const [a, b] of BARO_TERMS) out = out.split(a).join(b);
  return out;
}

/* 均線排列標籤（後端回傳中文）→ 英文 */
const ALIGN_EN = {'嚴格多頭':'Strict bullish', '寬鬆多頭':'Loose bullish',
                  '糾結':'Converging', '寬鬆空頭':'Loose bearish',
                  '嚴格空頭':'Strict bearish', '無序':'Mixed', '—':'—'};
const INDUSTRY_EN = {"水泥":"Cement","食品":"Food","塑膠":"Plastics","紡織纖維":"Textiles","電機機械":"Electric Machinery","電器電纜":"Electrical & Cable","玻璃陶瓷":"Glass & Ceramic","造紙":"Paper","鋼鐵":"Iron & Steel","橡膠":"Rubber","汽車":"Automobile","建材營造":"Building Material & Construction","航運":"Shipping & Transportation","觀光餐旅":"Tourism","金融保險":"Finance & Insurance","貿易百貨":"Trading & Consumers","綜合":"Conglomerate","其他":"Others","化學":"Chemical","生技醫療":"Biotech & Medical","油電燃氣":"Oil, Gas & Electricity","半導體":"Semiconductor","電腦及週邊":"Computer & Peripheral","光電":"Optoelectronics","通信網路":"Communications","電子零組件":"Electronic Parts","電子通路":"Electronic Products Distribution","資訊服務":"Information Service","其他電子":"Other Electronics","文化創意":"Cultural & Creative","農業科技":"Agricultural Tech","電子商務":"E-commerce","綠能環保":"Green Energy & Environmental","數位雲端":"Digital & Cloud","運動休閒":"Sports & Leisure","居家生活":"Household"};
let STOCK_NAMES = {};
function rememberStocks(list){
  (list||[]).forEach(s=>{
    if(s&&s.code) STOCK_NAMES[s.code]={name:s.name, name_en:s.name_en||s.name};
  });
}
function stockName(s){
  if(!s) return '';
  if(typeof s==='string'){
    const m=STOCK_NAMES[s];
    if(LANG==='en') return (m&&(m.name_en||m.name))||s;
    return (m&&m.name)||s;
  }
  const code=s.code||'';
  const m=STOCK_NAMES[code]||{};
  const zh=s.name||m.name||code;
  const en=String(s.name_en||m.name_en||'').trim();
  return LANG==='en' ? (en||zh) : zh;
}
function industryName(zh){
  if(!zh) return '';
  return (LANG==='en' && INDUSTRY_EN[zh]) ? INDUSTRY_EN[zh] : zh;
}
function stockMatches(s, kw){
  kw=String(kw||'').toLowerCase();
  if(!kw) return true;
  const en=String(s.name_en||(STOCK_NAMES[s.code]||{}).name_en||'').toLowerCase();
  return String(s.code).toLowerCase().indexOf(kw)===0
    || String(s.name||'').toLowerCase().indexOf(kw)>=0
    || (en && en.indexOf(kw)>=0);
}
function alignName(zh){
  return (LANG === 'en' && ALIGN_EN[zh]) ? ALIGN_EN[zh] : zh;
}
function revBucket(v){
  if (v === null || v === undefined) return '';
  if (v > 50) return 'hi';
  if (v >= 20) return 'mid';
  return 'lo';
}
function momentumKey(ret20, ret60){
  if (ret20 == null || ret60 == null) return '';
  if (ret20 > 0 && ret60 > 0) return 'strong';
  if (ret20 <= 0 && ret60 > 0) return 'consolidate';
  if (ret20 > 0 && ret60 <= 0) return 'recovery';
  return 'weak';
}
function momentumName(key){
  const zh={strong:'短中期同步強勢',consolidate:'中期強勢・短線整理',recovery:'低檔開始復甦',weak:'短中期同步偏弱'};
  return t('strength.'+key,zh[key]||'—');
}
function momentumBadge(ret20,ret60,commonKey){
  const key=momentumKey(ret20,ret60);
  if(!key || (commonKey && key===commonKey)) return '';
  return `<span class="momentum-badge ${key}">${momentumName(key)}</span>`;
}
function commonPick(rows, pick){
  if(!rows||!rows.length) return '';
  const c={};
  rows.forEach(function(s){ const k=pick(s); if(k) c[k]=(c[k]||0)+1; });
  let top='', n=0;
  Object.keys(c).forEach(function(k){ if(c[k]>n){ n=c[k]; top=k; } });
  return (n/rows.length)>=0.7 ? top : '';
}
function momentumCommonKey(rows){ return commonPick(rows, function(s){ return momentumKey(s.ret20,s.ret60); }); }
function whySelected(s, ctx){
  ctx=ctx||{};
  const bits=[];
  const high=s.highlabel||'';
  if(high && high!==ctx.commonHigh) bits.push(high);
  const st=structureState(s);
  if((st==='matched'||st==='near') && st!==ctx.commonStructure){
    bits.push(st==='matched'?(LANG==='en'?'Structure match':'結構符合'):(LANG==='en'?'Nearly complete':'結構接近完成'));
  }
  const mk=momentumKey(s.ret20,s.ret60);
  if(mk && mk!==ctx.commonMomentum) bits.push(momentumName(mk));
  if(!bits.length) bits.push(ctx.screenWhy||t('why.screen','符合目前條件'));
  return bits.join(' · ');
}
function screenWhyText(){
  const ma=LANG==='en'?{5:'5MA',10:'10MA',20:'20MA',60:'60MA'}:{5:'5日線',10:'10日線',20:'月線',60:'季線'};
  const align=LANG==='en'?{bull:'strict bullish',bear:'strict bearish',lbull:'loose bullish',lbear:'loose bearish',tangle:'converging MAs',none:'any alignment'}:{bull:'嚴格多頭',bear:'嚴格空頭',lbull:'寬鬆多頭',lbear:'寬鬆空頭',tangle:'均線糾結',none:'不限排列'};
  return (val('direction')==='above'?(LANG==='en'?'Above ':'站上'):(LANG==='en'?'Below ':'跌破'))+(ma[val('ma')]||'')+' · '+(align[val('align')]||'');
}
function pullbackWhyText(){
  const ma=LANG==='en'?{5:'5MA',10:'10MA',20:'20MA',60:'60MA'}:{5:'5日線',10:'10日線',20:'月線',60:'季線'};
  return (LANG==='en'?'Close back to ':'收盤回到')+(ma[val('ma3')]||'')+' ±3%';
}
function companyCell(s){
  return '<a class="res-co" href="'+stockDetailHref(s)+'"><b>'+screenEsc(s.code)+'</b><span>'+screenEsc(stockName(s))+'</span></a>';
}
/* JS 組出來的網址不會被閘道改寫加上 /tw，必須自己帶市場前綴。 */
const MARKET_BASE=(location.pathname.match(/^\/(tw|us)(?=\/|$)/)||[''])[0];
function stockDetailHref(s){return MARKET_BASE+'/stock?code='+encodeURIComponent(s.code);}
function toggleResDetail(btn){
  const tb=btn.closest('tbody'); if(!tb) return;
  const open=tb.classList.toggle('is-open');
  const det=tb.querySelector('.res-detail');
  if(det) det.hidden=!open;
  btn.setAttribute('aria-expanded', open?'true':'false');
}
function whyCtx(rows, screenWhy){
  return {
    screenWhy: screenWhy,
    commonMomentum: momentumCommonKey(rows),
    commonHigh: commonPick(rows, function(s){ return s.highlabel||''; }),
    commonStructure: commonPick(rows, function(s){ const st=structureState(s); return (st==='matched'||st==='near')?st:''; })
  };
}
function momentumPass(mode,ret20,ret60){
  if (!mode) return true;
  if (ret20 == null || ret60 == null) return false;
  if (mode==='both_pos') return ret20>0 && ret60>0;
  if (mode==='ret20_pos') return ret20>0;
  if (mode==='ret20_5') return ret20>5;
  if (mode==='ret60_10') return ret60>10;
  return momentumKey(ret20,ret60)===mode;
}
function momentumFilterOptions(){
  return '<option value="">'+t('flt.any','不限')+'</option>'
    +'<option value="both_pos">'+t('flt.bothPos','20日、60日同步上漲')+'</option>'
    +'<option value="ret20_pos">'+t('flt.ret20Pos','20日漲幅大於 0%')+'</option>'
    +'<option value="ret20_5">'+t('flt.ret20Five','20日漲幅大於 5%')+'</option>'
    +'<option value="ret60_10">'+t('flt.ret60Ten','60日漲幅大於 10%')+'</option>'
    +'<option value="recovery">'+t('flt.recovery','20日轉強、60日仍偏弱')+'</option>'
    +'<option value="consolidate">'+t('flt.consolidate','60日偏強、20日整理')+'</option>'
    +'<option value="weak">'+t('flt.weak','20日、60日同步偏弱')+'</option>';
}
function rfGroup(label, controlHtml){
  return '<span class="rfgroup"><span class="rflabel">'+label+'</span>'+controlHtml+'</span>';
}
function sortOptions(withStructure){
  return '<option value="default">'+t('flt.defaultSort','預設排序')+'</option>'
    +(withStructure?'<option value="structurematch_desc">'+(LANG==='en'?'Structure match first':'結構符合優先')+'</option><option value="structurenear_desc">'+(LANG==='en'?'Nearly complete first':'結構接近完成優先')+'</option>':'')
    +'<option value="ret20_desc">'+t('flt.ret20Desc','20日：高至低')+'</option><option value="ret20_asc">'+t('flt.ret20Asc','20日：低至高')+'</option>'
    +'<option value="ret60_desc">'+t('flt.ret60Desc','60日：高至低')+'</option><option value="ret60_asc">'+t('flt.ret60Asc','60日：低至高')+'</option>';
}
function indFilter(rows, cid, withRev, withAlign, withStructure=false){
  const counts = {};
  rows.forEach(function(s){ counts[s.industry] = (counts[s.industry] || 0) + 1; });
  const names = Object.keys(counts).sort(function(a, b){ return counts[b] - counts[a]; });
  let opts = '<option value="">' + t('flt.allInd','全部產業') + '（' + rows.length + '）</option>';
  names.forEach(function(n){ opts += '<option value="' + n + '">' + industryName(n) + '（' + counts[n] + '）</option>'; });
  let html = '<div class="resfilter"><div class="resfilter-primary">'
    + rfGroup(t('flt.ind','產業'), '<select data-f="ind" onchange="filterRes(\'' + cid + '\')">' + opts + '</select>')
    + rfGroup(t('flt.momentum','近期漲幅'), '<select data-f="momentum" onchange="filterRes(\''+cid+'\')">'+momentumFilterOptions()+'</select>')
    + rfGroup(t('flt.sort','排序'), '<select data-f="sort" onchange="sortRes(\''+cid+'\',this.value)">'+sortOptions(withStructure)+'</select>')
    + '</div>';
  let extra = '';
  if (withRev){
    const rc = {lo:0, mid:0, hi:0};
    rows.forEach(function(s){ const b = revBucket(s.rev_m); if (b) rc[b]++; });
    extra += rfGroup(t('flt.rev','本月營收YOY'),
      '<select data-f="rev" onchange="filterRes(\'' + cid + '\')">'
      + '<option value="">' + t('flt.any','不限') + '</option>'
      + '<option value="lo">' + t('flt.lo','20% 以下') + '（' + rc.lo + '）</option>'
      + '<option value="mid">' + t('flt.mid','20%～50%') + '（' + rc.mid + '）</option>'
      + '<option value="hi">' + t('flt.hi','超過 50%') + '（' + rc.hi + '）</option>'
      + '</select>');
  }
  if (withAlign){
    const ac = {};
    rows.forEach(function(s){ const a = s.align || '—'; ac[a] = (ac[a] || 0) + 1; });
    const order = ['嚴格多頭','寬鬆多頭','糾結','寬鬆空頭','嚴格空頭','無序','—'];
    const keys = order.filter(function(k){ return ac[k]; });
    let aopts = '<option value="">' + t('flt.allAlign','全部排列') + '</option>';
    keys.forEach(function(k){ aopts += '<option value="' + k + '">' + alignName(k) + '（' + ac[k] + '）</option>'; });
    extra += rfGroup(t('flt.align','均線排列'),
      '<select data-f="align" onchange="filterRes(\'' + cid + '\')">' + aopts + '</select>');
  }
  if (withStructure){
    const sc={matched:0,near:0,developing:0,none:0,unavailable:0};
    rows.forEach(function(s){const k=structureState(s);sc[k]=(sc[k]||0)+1;});
    extra += rfGroup(t('flt.structure','飆股結構'),
      '<select data-f="structure" onchange="filterRes(\''+cid+'\')">'
      + '<option value="">'+t('flt.any','不限')+'（'+rows.length+'）</option>'
      + '<option value="developing">'+(LANG==='en'?'Structure developing':'結構發展中')+'（'+sc.developing+'）</option>'
      + '<option value="near">'+(LANG==='en'?'Nearly complete':'結構接近完成')+'（'+sc.near+'）</option>'
      + '<option value="matched">'+(LANG==='en'?'Structure match':'結構符合')+'（'+sc.matched+'）</option>'
      + '<option value="all_stages">'+(LANG==='en'?'All structure candidates':'全部結構候選')+'（'+(sc.matched+sc.near+sc.developing)+'）</option>'
      + '<option value="qualified">'+(LANG==='en'?'Match or nearly complete':'符合或接近完成')+'（'+(sc.matched+sc.near)+'）</option>'
      + '</select>');
  }
  if (extra) html += '<details class="resfilter-more"><summary>'+t('flt.more','更多條件')+'</summary><div class="resfilter-more-body">'+extra+'</div></details>';
  return html + '</div>';
}
function filterRes(cid){
  const box = document.getElementById(cid);
  if (!box) return;
  const sels = box.querySelectorAll('.resfilter select');
  let vInd = '', vRev = '', vAlign = '', vMomentum = '', vStructure = '';
  sels.forEach(function(s){
    const f = s.getAttribute('data-f');
    if (f === 'ind') vInd = s.value;
    if (f === 'rev') vRev = s.value;
    if (f === 'align') vAlign = s.value;
    if (f === 'momentum') vMomentum = s.value;
    if (f === 'structure') vStructure = s.value;
  });
  box.querySelectorAll('[data-ind]').forEach(function(el){
    const okInd = !vInd || el.getAttribute('data-ind') === vInd;
    const okRev = !vRev || el.getAttribute('data-rev') === vRev;
    const okAli = !vAlign || el.getAttribute('data-align') === vAlign;
    const raw20=el.getAttribute('data-ret20'),raw60=el.getAttribute('data-ret60');
    const ret20=raw20===''?null:Number(raw20),ret60=raw60===''?null:Number(raw60);
    const okMom = momentumPass(vMomentum,ret20,ret60);
    const state=el.getAttribute('data-structure')||'';
    const okStructure=!vStructure||state===vStructure||(vStructure==='qualified'&&(state==='matched'||state==='near'))||(vStructure==='all_stages'&&(state==='matched'||state==='near'||state==='developing'));
    el.style.display = (okInd && okRev && okAli && okMom && okStructure) ? '' : 'none';
  });
}
function sortRes(cid,value){
  const box=document.getElementById(cid);if(!box)return;
  const parts=(value||'default').split('_'),key=parts[0],dir=parts[1]||'asc';
  ['.res-wide table','.rs-structure-list','.res-cards'].forEach(sel=>{
    const parent=box.querySelector(sel);if(!parent)return;
    const nodes=Array.from(parent.children).filter(el=>el.hasAttribute('data-order'));
    nodes.sort((a,b)=>{
      if(key==='default')return Number(a.dataset.order)-Number(b.dataset.order);
      const av=Number(a.dataset[key]),bv=Number(b.dataset[key]);
      if(!Number.isFinite(av))return 1;if(!Number.isFinite(bv))return -1;
      return (dir==='desc'?bv-av:av-bv)||(Number(a.dataset.order)-Number(b.dataset.order));
    });
    nodes.forEach(el=>parent.appendChild(el));
  });
  filterRes(cid);
}
function toggleSort(cid,key){
  const sel=document.querySelector('#'+cid+' select[data-f="sort"]');if(!sel)return;
  sel.value=sel.value===key+'_desc'?key+'_asc':key+'_desc';sortRes(cid,sel.value);
}
function fmtPct(v){
  if (typeof v !== 'number') return v;
  const cls = v >= 0 ? 'pos' : 'neg';
  return `<span class="${cls}">${v > 0 ? '+' : ''}${v}%</span>`;
}
function epsHalfPanel(s, periods){
  if (!periods || !periods.length || !s.eps_halves) return '';
  const cells=periods.map((p,i)=>`<span>${p}<b>${s.eps_halves[i]==null?'—':Number(s.eps_halves[i]).toFixed(2)}</b></span>`).join('');
  return `<details class="eps-half"><summary>${LANG==='en'?'2-year H1 / H2 EPS':'近兩年 H1／H2 EPS'}</summary><div class="eps-half-grid">${cells}</div></details>`;
}

const STRUCTURE_PATTERN_EN={'多重底':'Multiple bottom','VCP 波動收縮':'VCP contraction','U 型底':'U-shaped base','杯柄':'Cup with handle','長期橫盤':'Long base'};
function structurePatternName(v){return LANG==='en'?(STRUCTURE_PATTERN_EN[v]||v):v}
function structureHasValue(s){
  const d=s&&s.structure;
  return !!(d && typeof d==='object' && Object.keys(d).length);
}
function structureColumnWanted(rows, optedIn){
  if(optedIn===false)return false;
  return (rows||[]).some(structureHasValue);
}
function structureState(s){
  const d=s&&s.structure;
  if(!d||!d.available)return 'unavailable';
  if(d.matched)return 'matched';
  if(d.stage==='developing'||d.stage==='near'||d.stage==='none')return d.stage;
  return d.prior_high!=null?'near':'none';
}
function structureSortValue(s,preferNear=false){
  const state=structureState(s);
  if(preferNear)return state==='near'?3:state==='developing'?2:state==='matched'?1:state==='none'?0:-1;
  return state==='matched'?3:state==='near'?2:state==='developing'?1:state==='none'?0:-1;
}
function structureNumber(v,prefix='',suffix=''){
  return v==null?'—':prefix+Number(v).toLocaleString(undefined,{maximumFractionDigits:1})+suffix;
}
function structurePanel(s){
  const d=s&&s.structure;if(!d)return '';
  const cycles=d.structure_cycles||[],matchCount=d.match_count==null?cycles.filter(x=>x.status==='matched').length:Number(d.match_count),activeCycle=cycles.length?cycles[cycles.length-1]:null;
  const activeLabel=!activeCycle?'':activeCycle.status==='matched'?(LANG==='en'?'matched':'符合'):activeCycle.status==='near'?(LANG==='en'?'nearly complete':'接近完成'):activeCycle.status==='developing'?(LANG==='en'?'developing':'發展中'):(LANG==='en'?'resetting':'整理中');
  const summary=!d.available?(LANG==='en'?'Unavailable':'無法回溯')
    :d.matched?(cycles.length>1&&activeCycle&&activeCycle.status!=='matched'
      ?(LANG==='en'?`✓ ${matchCount} confirmed · cycle ${cycles.length} ${activeLabel}`:`✓ 已確認 ${matchCount} 次・第 ${cycles.length} 輪${activeLabel}`)
      :(matchCount>1?(LANG==='en'?`✓ Structure match · ${matchCount} confirmations`:`✓ 結構符合・累計 ${matchCount} 次`):(LANG==='en'?'✓ Structure match':'✓ 結構符合')))
    :d.stage==='developing'?(LANG==='en'?'Structure developing':'結構發展中')
    :(d.prior_high!=null?(LANG==='en'?'Structure nearly complete':'結構接近完成'):(LANG==='en'?'Not formed':'未形成'));
  const summaryClass=!d.available?'':d.matched?'structure-hit':d.stage==='developing'?'structure-developing':d.prior_high!=null?'structure-near':'structure-miss';
  const reasonText=!d.reason?'':LANG==='en'
    ?(!d.available?'Long-term prices are unavailable or contain a suspected corporate-action jump.':d.prior_high==null?'The 20% drawdown, three-month base and return to 80% of the prior high were not all found.':d.stage==='developing'?'Price is at 80–90% of the prior high: developing, but not yet nearly complete.':'Price is at 90–98% of the prior high, but has not yet combined 98% proximity with over 30% momentum.')
    :d.reason;
  const reason=reasonText?`<div class="structure-reason">${screenEsc(reasonText)}</div>`:'';
  if(!d.available)return `<details class="structure-details"><summary>${summary}</summary><div class="structure-panel">${reason}</div></details>`;
  const tags=(d.pattern_labels||[]).map(x=>`<span>${screenEsc(structurePatternName(x))}</span>`).join('');
  const gain=structureNumber(d.recent_gain_pct,d.recent_gain_pct>0?'+':'','%');
  const post=structureNumber(d.post_breakout_gain_pct,d.post_breakout_gain_pct>0?'+':'','%');
  const metrics=d.prior_high!=null?`<div class="structure-metrics">
    <div class="structure-metric"><small>${LANG==='en'?'Recent gain':'近期漲幅'} · ${d.recent_period_days}${LANG==='en'?'D':'日'}</small><b>${gain}</b></div>
    <div class="structure-metric"><small>${LANG==='en'?'Prior high':'前期高點'} · ${d.prior_high_date||''}</small><b>${structureNumber(d.prior_high,'$')}</b></div>
    <div class="structure-metric"><small>${LANG==='en'?'Max drawdown':'最大跌幅'} · ${d.trough_date||''}</small><b>${structureNumber(d.max_drawdown_pct,'','%')}</b></div>
    <div class="structure-metric"><small>${LANG==='en'?'Consolidation':'整理時間'}</small><b>${structureNumber(d.consolidation_months,'',LANG==='en'?' months':' 個月')}</b></div>
    <div class="structure-metric"><small>${LANG==='en'?'First developing':'首次發展中'}</small><b>${d.development_date||'—'}</b></div>
    <div class="structure-metric"><small>${LANG==='en'?'Earliest warning':'最早預警日'}</small><b>${d.early_warning_date||d.near_high_date||'—'}</b></div>
    <div class="structure-metric"><small>${LANG==='en'?'Confirmation date':'確認日'}</small><b>${d.confirmation_date||(LANG==='en'?'Not yet':'尚未確認')}</b></div>
    <div class="structure-metric"><small>${LANG==='en'?'Advance notice':'提前天數'}</small><b>${d.signal_lead_days==null?'—':d.signal_lead_days+(LANG==='en'?' days':' 天')}</b></div>
    <div class="structure-metric"><small>${LANG==='en'?'Developing lead':'發展中提前'}</small><b>${d.development_lead_days==null?'—':d.development_lead_days+(LANG==='en'?' days':' 天')}</b></div>
    <div class="structure-metric"><small>${LANG==='en'?'Progress to high':'距前高進度'}</small><b>${structureNumber(d.progress_to_prior_high_pct,'','%')}</b></div>
    <div class="structure-metric"><small>${LANG==='en'?'Early diagnostics':'早期診斷'}</small><b>${d.early_signal_score==null?'—':d.early_signal_score+' / '+d.early_signal_total}</b></div>
    <div class="structure-metric"><small>${LANG==='en'?'Breakout month':'突破時間'}</small><b>${d.breakout_date||(LANG==='en'?'Not yet':'尚未突破')}</b></div>
    <div class="structure-metric"><small>${LANG==='en'?'Vs prior high':'突破後漲幅'}</small><b>${post}</b></div>
  </div>`:`<div class="structure-metrics"><div class="structure-metric"><small>${LANG==='en'?'Best 1–3M gain':'近 1～3 月最大漲幅'}</small><b>${gain}</b></div><div class="structure-metric"><small>${LANG==='en'?'History available':'可回溯期間'}</small><b>${d.lookback_years||'—'} ${LANG==='en'?'years':'年'}</b></div></div>`;
  const cycleStatus=x=>x==='matched'?(LANG==='en'?'Confirmed':'已確認'):x==='near'?(LANG==='en'?'Nearly complete':'接近完成'):x==='developing'?(LANG==='en'?'Developing':'發展中'):(LANG==='en'?'Resetting':'整理中');
  const cyclesHtml=cycles.length?`<div class="structure-cycles"><div class="structure-cycles-head"><b>${LANG==='en'?'Structure cycle history':'結構週期紀錄'}</b><small>${LANG==='en'?`${matchCount} confirmed; a new high followed by a 20% pullback rearms tracking`:`已確認 ${matchCount} 次；新高後回落 20% 才重新武裝`}</small></div>${cycles.map(c=>`<div class="structure-cycle"><strong>${LANG==='en'?`Cycle ${c.cycle_no}`:`第 ${c.cycle_no} 輪`}<small class="structure-cycle-status ${c.status}">${cycleStatus(c.status)}</small></strong><span>${LANG==='en'?'Prior high':'前高'}<b>${structureNumber(c.prior_high,'$')}</b><small>${c.prior_high_date||'—'}</small></span><span>${LANG==='en'?'Trough / drawdown':'低點／跌幅'}<b>${structureNumber(c.trough,'$')} · ${structureNumber(c.max_drawdown_pct,'','%')}</b><small>${c.trough_date||'—'}</small></span><span>${LANG==='en'?'Developing':'發展中'}<b>${c.development_date||'—'}</b></span><span>${LANG==='en'?'Warning':'預警'}<b>${c.warning_date||'—'}</b></span><span>${LANG==='en'?'Confirmation':'確認'}<b>${c.confirmation_date||(LANG==='en'?'Tracking':'持續追蹤')}</b><small>${c.consolidation_sessions==null?'':c.consolidation_sessions+(LANG==='en'?' sessions':' 個交易日')}</small></span></div>`).join('')}<div class="structure-note">${LANG==='en'?'Repeat cycles require a post-confirmation high, a drawdown of at least 20%, at least 20 sessions, and a renewed 98% recovery with over 30% momentum. Consecutive qualifying days in the same cycle count only once.':'後續週期必須在前次確認後創下新波段高點、回落至少 20%、間隔至少 20 個交易日，再重新回到前高 98% 且具備超過 30% 動能；同一輪連續符合只記一次。'}</div></div>`:'';
  const encoded=encodeURIComponent(JSON.stringify(d.chart||[]));
  const markers=encodeURIComponent(JSON.stringify(d.markers||{}));
  const chart=(d.chart||[]).length>1?`<div class="structure-chart-head"><span class="structure-chart-range"></span><span class="structure-chart-buttons"><button type="button" data-weeks="52">1Y</button><button type="button" data-weeks="156" class="on">3Y</button><button type="button" data-weeks="9999">5Y</button></span></div><div class="structure-chart" data-series="${encoded}" data-markers="${markers}" data-high="${d.prior_high==null?'':d.prior_high}"></div><div class="structure-chart-read"></div>`:'';
  const note=LANG==='en'?'Drag the line horizontally to pan; use the wheel or buttons to zoom. Weekly officially adjusted closes only. Pattern labels are heuristic outlines, not OHLCV confirmation.':'在折線圖上左右拖曳可平移；滾輪或 1Y／3Y／5Y 可縮放。圖為官方因子還原後的每週最後收盤價；型態標籤只是收盤輪廓候選，不是 OHLCV 確認。';
  return `<details class="structure-details"><summary class="${summaryClass}">${summary}</summary><div class="structure-panel"><div class="structure-title"><b>${LANG==='en'?'Pre-breakout structure':'飆股前期結構回溯'}</b><small>${LANG==='en'?'As of':'資料截至'} ${d.as_of||'—'} · ${d.lookback_years||'—'}${LANG==='en'?'Y':' 年'}</small></div>${tags?`<div class="structure-tags">${tags}</div>`:''}${reason}${metrics}${cyclesHtml}${chart}<div class="structure-note">${note}</div></div></details>`;
}
function initStructureChart(box){
  if(!box||box.dataset.ready==='1')return;box.dataset.ready='1';
  let rows=[],markers={};try{rows=JSON.parse(decodeURIComponent(box.dataset.series||''));markers=JSON.parse(decodeURIComponent(box.dataset.markers||''));}catch(e){}
  if(rows.length<2)return;
  const panel=box.closest('.structure-panel'),range=panel.querySelector('.structure-chart-range'),read=panel.querySelector('.structure-chart-read'),buttons=panel.querySelectorAll('.structure-chart-buttons button');
  const W=680,H=238,L=44,R=12,T=20,B=27,high=Number(box.dataset.high),maxWindow=rows.length;
  let win=Math.min(156,maxWindow),start=Math.max(0,maxWindow-win),drag=null;
  const clamp=()=>{win=Math.max(Math.min(52,maxWindow),Math.min(maxWindow,win));start=Math.max(0,Math.min(maxWindow-win,start));};
  const nearestDate=(date,a,b)=>{if(!date)return -1;const ts=Date.parse(date);let best=-1,dist=Infinity;for(let i=a;i<b;i++){const q=Math.abs(Date.parse(rows[i][0])-ts);if(q<dist){dist=q;best=i}}return best};
  function draw(){
    clamp();const visible=rows.slice(start,start+win),vals=visible.map(r=>Number(r[1]));let lo=Math.min(...vals),hi=Math.max(...vals);if(Number.isFinite(high)&&high>=lo*.92&&high<=hi*1.08){lo=Math.min(lo,high);hi=Math.max(hi,high)}let pad=Math.max((hi-lo)*.08,hi*.01,.01);lo-=pad;hi+=pad;const span=Math.max(.01,hi-lo),x=i=>L+(i-start)/Math.max(1,win-1)*(W-L-R),y=v=>T+(hi-v)/span*(H-T-B);
    const grid=[hi,(hi+lo)/2,lo].map(v=>`<line x1="${L}" x2="${W-R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--grounds)" stroke-dasharray="4 3"/><text x="${L-5}" y="${y(v)+3}" text-anchor="end" font-size="10" fill="var(--mocha)">${v.toFixed(v>=100?0:1)}</text>`).join('');
    const pts=visible.map((r,k)=>`${x(start+k).toFixed(1)},${y(Number(r[1])).toFixed(1)}`).join(' ');
    const highLine=Number.isFinite(high)&&high>=lo&&high<=hi?`<line x1="${L}" x2="${W-R}" y1="${y(high)}" y2="${y(high)}" stroke="#a66b45" stroke-width="1.2" stroke-dasharray="6 4"/><text x="${W-R-3}" y="${y(high)-4}" text-anchor="end" font-size="10" fill="#a66b45">${LANG==='en'?'Prior high':'前高'} ${high}</text>`:'';
    const markerSpec=[['peak','前高','#a66b45'],['trough','低點','#3d8b67'],['development','發展中','#b4672a'],['warning','預警','#d39a2c'],['confirmation','確認','#2f7657']];let marks='';markerSpec.forEach(([key,zh,color])=>{const i=nearestDate(markers[key],start,start+win);if(i>=start&&i<start+win){const v=Number(rows[i][1]);marks+=`<circle cx="${x(i)}" cy="${y(v)}" r="4" fill="${color}" stroke="#fff" stroke-width="1.5"/><text x="${x(i)}" y="${Math.max(11,y(v)-7)}" text-anchor="middle" font-size="9.5" fill="${color}">${LANG==='en'?{peak:'High',trough:'Low',development:'Developing',warning:'Warning',confirmation:'Confirmed'}[key]:zh}</text>`}});
    box.innerHTML=`<svg viewBox="0 0 ${W} ${H}" aria-label="${LANG==='en'?'Draggable pre-breakout closing-price chart':'可拖曳的飆股前期收盤價圖'}">${grid}${highLine}<polyline points="${pts}" fill="none" stroke="var(--caramel-2)" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>${marks}<line class="structure-guide" y1="${T}" y2="${H-B}" stroke="var(--espresso)" opacity="0"/><circle class="structure-dot" r="4" fill="var(--caramel-2)" stroke="#fff" stroke-width="1.5" opacity="0"/><text x="${L}" y="${H-6}" font-size="10" fill="var(--mocha)">${visible[0][0].slice(0,7)}</text><text x="${W-R}" y="${H-6}" text-anchor="end" font-size="10" fill="var(--mocha)">${visible.at(-1)[0].slice(0,7)}</text></svg>`;
    range.textContent=`${visible[0][0].slice(0,7)} — ${visible.at(-1)[0].slice(0,7)}`;if(read&&!read.dataset.inspected)read.textContent=LANG==='en'?'Hover or tap the line to inspect date and close.':'滑鼠移到折線上，或手機點一下，即可查看日期與收盤價';wire();
  }
  function wire(){const svg=box.querySelector('svg'),guide=svg.querySelector('.structure-guide'),dot=svg.querySelector('.structure-dot');
    const inspect=clientX=>{const r=svg.getBoundingClientRect(),px=(clientX-r.left)/r.width*W;let i=Math.round(start+(px-L)/(W-L-R)*(win-1));i=Math.max(start,Math.min(start+win-1,i));const xx=L+(i-start)/Math.max(1,win-1)*(W-L-R),visible=rows.slice(start,start+win),vals=visible.map(q=>Number(q[1]));let lo=Math.min(...vals),hi=Math.max(...vals);const pad=Math.max((hi-lo)*.08,hi*.01,.01);lo-=pad;hi+=pad;if(Number.isFinite(high)&&high>=lo*.92&&high<=hi*1.08){lo=Math.min(lo,high-pad*.2);hi=Math.max(hi,high+pad*.2)}const yy=T+(hi-Number(rows[i][1]))/Math.max(.01,hi-lo)*(H-T-B);guide.setAttribute('x1',xx);guide.setAttribute('x2',xx);guide.setAttribute('opacity','.4');dot.setAttribute('cx',xx);dot.setAttribute('cy',yy);dot.setAttribute('opacity','1');read.dataset.inspected='1';read.textContent=`${rows[i][0]}  ${Number(rows[i][1]).toLocaleString()}`};
    const panTo=clientX=>{const r=box.getBoundingClientRect(),shift=Math.round((clientX-drag.x)/r.width*win);start=drag.start-shift;draw()};
    box.onpointerdown=e=>{e.preventDefault();drag={x:e.clientX,start};box.setPointerCapture(e.pointerId);svg.classList.add('dragging');inspect(e.clientX)};
    box.onpointermove=e=>{if(drag&&box.hasPointerCapture(e.pointerId))panTo(e.clientX);else inspect(e.clientX)};
    const release=e=>{drag=null;const current=box.querySelector('svg');if(current)current.classList.remove('dragging');if(box.hasPointerCapture(e.pointerId))box.releasePointerCapture(e.pointerId)};box.onpointerup=release;box.onpointercancel=release;
    // 部分 WebView／自動化環境只發 mouse event；桌面滑鼠保留一條後備路徑。
    box.onmousedown=e=>{if(e.button===0&&!drag){drag={x:e.clientX,start};const current=box.querySelector('svg');if(current)current.classList.add('dragging')}};
    box.onmousemove=e=>{if(drag&&e.buttons===1)panTo(e.clientX);else inspect(e.clientX)};
    box.onmouseup=()=>{drag=null;const current=box.querySelector('svg');if(current)current.classList.remove('dragging')};
    svg.addEventListener('wheel',e=>{e.preventDefault();const center=start+win/2;win=Math.round(win*(e.deltaY>0?1.22:.82));clamp();start=Math.round(center-win/2);draw()},{passive:false});
  }
  buttons.forEach(b=>b.onclick=e=>{e.preventDefault();win=Math.min(maxWindow,Number(b.dataset.weeks));start=maxWindow-win;buttons.forEach(q=>q.classList.toggle('on',q===b));draw()});draw();
}
function setupStructureCharts(root){
  if(!root)return;root.querySelectorAll('.structure-details').forEach(d=>d.addEventListener('toggle',()=>{if(d.open)d.querySelectorAll('.structure-chart').forEach(initStructureChart)}));
}

let STRUCTURE_SCREEN_DATA=null,STRUCTURE_SCREEN_SIGNATURE='';
/* ⚠ 飆股結構產業下拉：只吃 API industries 檔數，勿改回 INDUSTRY_EN／dataset.filled。 */
function fillStructureIndustryOptions(data){
  const sel=$('#structureIndustry');if(!sel)return;
  if(!data||!Array.isArray(data.industries))return;
  const keep=sel.value||'';
  const rows=data.industries.filter(row=>(Number(row.n)||0)>0);
  const total=rows.reduce((sum,row)=>sum+(Number(row.n)||0),0);
  const esc=v=>String(v||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;');
  sel.innerHTML='<option value="">'+t('flt.allInd','全部產業')+'（'+total+'）</option>'
    +rows.map(row=>{
      const id=row.id||'';
      return '<option value="'+esc(id)+'">'+esc(industryName(id))+'（'+(Number(row.n)||0)+'）</option>';
    }).join('');
  if([...sel.options].some(o=>o.value===keep))sel.value=keep;
}
function renderBreakoutStructureScreen(data){
  fillStructureIndustryOptions(data);
  const box=$('#structureScreenResult'),status=$('#structureScreenStatus');if(!box)return;
  const rows=data.results||[],periodNames={"6m":LANG==='en'?'6 months':'6 個月',"1y":LANG==='en'?'1 year':'1 年',"2y":LANG==='en'?'2 years':'2 年',"5y":LANG==='en'?'5 years':'5 年'};
  const industryLabel=data.industry_filter?industryName(data.industry_filter):(LANG==='en'?'all industries':'全部產業');
  const fresh=data.freshness||{},freshState=fresh.status||'';
  const freshNote=freshState==='stale'
    ?(LANG==='en'? ` · ⚠ structure should reach ${fresh.target_as_of||'—'}` : `・⚠ 應更新至 ${fresh.target_as_of||'—'}`)
    :freshState==='partial'
      ?(LANG==='en'? ` · ⚠ ${fresh.stale_count||0} stocks using older data` : `・⚠ ${fresh.stale_count||0} 檔資料落後／沿用舊結果`)
      :'';
  status.textContent=(LANG==='en'
    ?`${rows.length} candidates from ${data.universe||300} stocks · ${periodNames[data.period]||data.period} · ${industryLabel} · as of ${data.as_of||'—'}`
    :`市值前 ${data.universe||300} 大中找到 ${rows.length} 檔候選・回測 ${periodNames[data.period]||data.period}・${industryLabel}・資料截至 ${data.as_of||'—'}`)+freshNote;
  if(!rows.length){box.innerHTML=`<div class="ui-state ui-empty">${LANG==='en'?'No candidate matches all selected filters.':'沒有同時符合目前完成程度、型態與產業的候選。'}</div>`;return}
  box.innerHTML=rows.map(r=>{
    const state=r.structure_status||structureState(r),label=state==='matched'?(LANG==='en'?'Structure match':'結構符合'):state==='developing'?(LANG==='en'?'Structure developing':'結構發展中'):(LANG==='en'?'Nearly complete':'結構接近完成');
    return `<article class="structure-screen-item" data-code="${screenEsc(r.code)}" data-status="${state}" data-industry="${screenEsc(r.industry||'')}" data-patterns="${screenEsc((r.structure.pattern_labels||[]).join(','))}"><div class="structure-screen-head"><div><small>${LANG==='en'?'Cap rank':'市值排名'}</small><b>#${r.rank||'—'}</b></div><div class="structure-screen-company"><small>${LANG==='en'?'Company':'公司名稱'}</small><a class="structure-stock-link" href="/stock?code=${encodeURIComponent(r.code)}"><b><span>${screenEsc(r.code)}</span>${screenEsc(stockName(r))}</b></a></div><div class="structure-screen-industry"><small>${LANG==='en'?'Industry':'產業'}</small><b>${screenEsc(industryName(r.industry))}</b></div><span class="structure-screen-badge ${state}">${label}</span></div>${structurePanel(r)}</article>`;
  }).join('');
  setupStructureCharts(box);
}
async function loadBreakoutStructureScreen(force=false){
  fillStructureIndustryOptions(STRUCTURE_SCREEN_DATA);
  const period=$('#structurePeriod')?.value||'5y',statusFilter=$('#structureStatus')?.value||'all_stages',pattern=$('#structurePattern')?.value||'all',industry=$('#structureIndustry')?.value||'',sig=[period,statusFilter,pattern,industry].join('|');
  if(!force&&STRUCTURE_SCREEN_DATA&&STRUCTURE_SCREEN_SIGNATURE===sig){renderBreakoutStructureScreen(STRUCTURE_SCREEN_DATA);return}
  const status=$('#structureScreenStatus'),box=$('#structureScreenResult');if(!status||!box)return;
  status.textContent=LANG==='en'?'Reading the offline structure backtest…':'讀取離線飆股結構回測…';box.innerHTML='';
  /* ⚠ 必須顯式帶 X-App-Token：AdSense 等腳本可能換掉 window.fetch，結構頁就會 401。 */
  try{const d=await readJson(await fetch(`/api/breakout-structure?period=${encodeURIComponent(period)}&status=${encodeURIComponent(statusFilter)}&pattern=${encodeURIComponent(pattern)}&industry=${encodeURIComponent(industry)}`,{headers:{'X-App-Token':APP_TOKEN}}));if(!d.ok)throw Error(d.error||'No data');STRUCTURE_SCREEN_DATA=d;STRUCTURE_SCREEN_SIGNATURE=sig;renderBreakoutStructureScreen(d)}
  catch(e){status.textContent='';box.innerHTML=`<div class="ui-state ui-error">${LANG==='en'?'Structure data is temporarily unavailable.':'飆股結構資料暫時無法使用。'}</div>`}
}
async function diagnoseBreakoutStructure(){
  const input=$('#structureDiagnoseCode'),box=$('#structureDiagnoseResult');if(!input||!box)return;
  const code=(input.value||'').trim(),period=$('#structurePeriod')?.value||'5y',statusFilter=$('#structureStatus')?.value||'all_stages',pattern=$('#structurePattern')?.value||'all';
  if(!/^\d{4,6}$/.test(code)){box.textContent=LANG==='en'?'Enter a valid Taiwan stock code.':'請輸入有效股票代號。';return}
  box.textContent=LANG==='en'?'Checking cached structure data…':'檢查目前結構快取中…';
  try{
    const d=await readJson(await fetch(`/api/breakout-structure/diagnose?code=${encodeURIComponent(code)}&period=${encodeURIComponent(period)}&status=${encodeURIComponent(statusFilter)}&pattern=${encodeURIComponent(pattern)}`,{headers:{'X-App-Token':APP_TOKEN}}));
    if(!d.ok)throw Error(d.error||'No data');
    if(!d.in_universe){
      box.innerHTML='<b>'+screenEsc(code)+'</b> · '+screenEsc((d.explanation||[]).join(' '));
      return;
    }
    const labels=(d.pattern_labels||[]).length?(d.pattern_labels||[]).join('、'):(LANG==='en'?'none':'未辨識');
    const stateMap={matched:LANG==='en'?'matched':'結構符合',near:LANG==='en'?'near':'接近完成',developing:LANG==='en'?'developing':'發展中',none:LANG==='en'?'none':'未形成',unavailable:LANG==='en'?'unavailable':'資料不足'};
    const verdict=d.included?(LANG==='en'?'✓ Included by current filters':'✓ 依目前篩選條件應列出'):(LANG==='en'?'✕ Excluded by current filters':'✕ 依目前篩選條件未入選');
    const freshness=(d.stock_as_of||'—')+(d.target_as_of&&d.stock_as_of&&d.stock_as_of<d.target_as_of?(LANG==='en'? ` (target ${d.target_as_of})`:`（應到 ${d.target_as_of}）`):'');
    box.innerHTML='<div><b>'+screenEsc(d.code)+' '+screenEsc(stockName(d))+'</b> · #'+screenEsc(d.rank||'—')+' · '+screenEsc(industryName(d.industry||'-'))+'</div>'
      +'<div>'+screenEsc(verdict)+' · '+(LANG==='en'?'stage ':'階段 ')+screenEsc(stateMap[d.structure_status]||d.structure_status||'—')+' · '+(LANG==='en'?'patterns ':'型態 ')+screenEsc(labels)+'</div>'
      +'<div>'+(LANG==='en'?'Stock data ':'個股資料 ')+screenEsc(freshness)+' · '+(LANG==='en'?'seed ':'整體種子 ')+screenEsc(d.seed_as_of||'—')+'</div>'
      +((d.explanation||[]).length?'<div style="margin-top:4px">→ '+(d.explanation||[]).map(screenEsc).join('<br>→ ')+'</div>':'');
  }catch(e){box.textContent=LANG==='en'?'Unable to read the diagnostic right now.':'目前無法讀取單股診斷。'}
}
if($('#structureIndustry') && STRUCTURE_SCREEN_DATA)fillStructureIndustryOptions(STRUCTURE_SCREEN_DATA);
if($('#structureRun'))$('#structureRun').onclick=()=>loadBreakoutStructureScreen(true);
if($('#structureDiagnoseRun'))$('#structureDiagnoseRun').onclick=diagnoseBreakoutStructure;
if($('#structureDiagnoseCode'))$('#structureDiagnoseCode').addEventListener('keydown',e=>{if(e.key==='Enter')diagnoseBreakoutStructure()});

/* 創新高 → 豆子強度（濃/中/淡） */
function beansHigh(label){
  if (!label) return '<span style="color:#ccc">—</span>';
  const lv = {'半年新高':1,'1年新高':2,'3年新高':3,'5年新高':4,'歷史新高':4}[label] || 1;
  let b = '';
  for (let i=0;i<4;i++) b += `<i class="${i<lv?'on':''}"></i>`;
  const tone = lv>=4 ? '濃' : lv>=2 ? '中' : '淡';
  return `<span class="beans">${b}</span>` +
    `<div style="font-family:var(--font-num);font-size:9.5px;color:var(--mocha);margin-top:2px">${tone}·${label}</div>`;
}

/* ---- 篩選條件儲存與目前結果 CSV ----
   只存在這台裝置；CSV 直接讀表格 DOM，因此會保留目前下拉篩選與排序。 */
const SCREEN_PRESET_KEY = 'tw-screen-presets-v1';
const SCREEN_FIELDS = {
  '1': {names:['universe','days','mode','ma','direction','align'], checks:['epsHalves1','valuation1','showRevM1','showRevAcc1'], selects:['structureFilter1']},
  '3': {names:['universe3','ma3','align3'], checks:['epsHalves3','valuation3','showRevM3','showRevAcc3','structureHistory3'], selects:[]}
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
  const cfg=SCREEN_FIELDS[slot],values={},checks={},selects={};
  cfg.names.forEach(n=>values[n]=val(n));
  cfg.checks.forEach(id=>checks[id]=!!($('#'+id)&&$('#'+id).checked));
  (cfg.selects||[]).forEach(id=>selects[id]=$('#'+id)?$('#'+id).value:'');
  return {values,checks,selects};
}
function setScreenPreset(slot,preset){
  const cfg=SCREEN_FIELDS[slot];
  cfg.names.forEach(n=>{
    const wanted=String((preset.values||{})[n]||'');
    document.querySelectorAll('input[name="'+n+'"]').forEach(el=>{el.checked=el.value===wanted});
  });
  cfg.checks.forEach(id=>{if($('#'+id))$('#'+id).checked=!!(preset.checks||{})[id]});
  (cfg.selects||[]).forEach(id=>{if($('#'+id))$('#'+id).value=String((preset.selects||{})[id]||'')});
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
  a.href=url;a.download=(LANG==='en'?'taiwan-stocks_':'台股_')+(slot==='1'?(LANG==='en'?'strong_':'強勢股_'):(LANG==='en'?'pullback_':'標股拉回_'))+new Date().toISOString().slice(0,10)+'.csv';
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
/* ---- 選單一 ---- */
function screenSet(name,value){const el=document.querySelector(`input[name="${name}"][value="${value}"]`);if(el)el.checked=true;}
function screenSummary(){
  const box=$('#screenSummary');if(!box)return;
  const structureSelect=$('#structureFilter1'),selectedStructure=structureSelect?structureSelect.value:'';
  if(structureSelect){structureSelect.innerHTML=LANG==='en'?'<option value="">Any</option><option value="developing">Structure developing</option><option value="near">Nearly complete</option><option value="matched">Structure match</option><option value="all_stages">All structure candidates</option><option value="qualified">Match or nearly complete</option>':'<option value="">不限</option><option value="developing">結構發展中</option><option value="near">結構接近完成</option><option value="matched">結構符合</option><option value="all_stages">全部結構候選</option><option value="qualified">符合或接近完成</option>';structureSelect.value=selectedStructure;}
  const ma=LANG==='en'?{5:'5MA',10:'10MA',20:'20MA',60:'60MA'}:{5:'5日線',10:'10日線',20:'月線',60:'季線'};
  const align=LANG==='en'?{bull:'strict bullish',bear:'strict bearish',lbull:'loose bullish',lbear:'loose bearish',tangle:'converging MAs',none:'any alignment'}:{bull:'嚴格多頭',bear:'嚴格空頭',lbull:'寬鬆多頭',lbear:'寬鬆空頭',tangle:'均線糾結',none:'不限排列'};
  const structureName=LANG==='en'?{developing:'developing structure',near:'nearly complete structure',matched:'structure match',all_stages:'all structure candidates',qualified:'matched or nearly complete structure'}:{developing:'結構發展中',near:'結構接近完成',matched:'結構符合',all_stages:'全部結構候選',qualified:'結構符合或接近完成'};
  box.textContent=(LANG==='en'?`Top ${val('universe')} by cap · Last ${val('days')} session${val('days')==='1'?'':'s'} · ${val('direction')==='above'?'Above ':'Below '}${ma[val('ma')]} · ${align[val('align')]}`:`市值前${val('universe')}大・近${val('days')==='3'?'三':'一'}日・${val('direction')==='above'?'站上':'跌破'}${ma[val('ma')]}・${align[val('align')]}`)+(selectedStructure?' · '+structureName[selectedStructure]:'');
  const mode=$('#modeCard');if(mode)mode.style.display=val('days')==='3'?'':'none';
}
function screenPreset(kind){
  const p={trend:['300','1','10','above','bull'],early:['300','3','20','above','lbull'],weak:['300','3','60','below','bear']}[kind];if(!p)return;
  ['universe','days','ma','direction','align'].forEach((n,i)=>screenSet(n,p[i]));screenSet('mode','any');screenSummary();
  document.querySelectorAll('#screenPresets button').forEach(b=>b.classList.toggle('on',b.dataset.preset===kind));
}
document.querySelectorAll('#p1 input').forEach(el=>el.addEventListener('change',()=>{document.querySelectorAll('#screenPresets button').forEach(b=>b.classList.remove('on'));screenSummary();}));
if($('#structureFilter1'))$('#structureFilter1').addEventListener('change',()=>{document.querySelectorAll('#screenPresets button').forEach(b=>b.classList.remove('on'));screenSummary();});
document.querySelectorAll('#screenPresets button').forEach(b=>b.onclick=()=>screenPreset(b.dataset.preset));
if($('#screenClear'))$('#screenClear').onclick=()=>{screenPreset('trend');if($('#epsHalves1'))$('#epsHalves1').checked=false;if($('#valuation1'))$('#valuation1').checked=false;if($('#showRevM1'))$('#showRevM1').checked=false;if($('#showRevAcc1'))$('#showRevAcc1').checked=false;if($('#structureFilter1'))$('#structureFilter1').value='';screenSummary();};
screenSummary();
$('#go1') && ($('#go1').onclick = () => {
  $('#result1').innerHTML = '';
  runJob('/api/screen',
    { universe:val('universe'), days:val('days'), mode:val('mode'),
      ma:val('ma'), direction:val('direction'), align:val('align'),
      home_cache:new URLSearchParams(location.search).get('view') === 'results',
      eps_halves:!!($('#epsHalves1') && $('#epsHalves1').checked),
      valuation:!!($('#valuation1') && $('#valuation1').checked),
      structure_history:true, structure_filter:($('#structureFilter1')?$('#structureFilter1').value:'') },
    $('#go1'), $('#status1'), j => {
      $('#status1').innerHTML = (LANG==='en')
        ? `Scanned ${j.scanned} stocks (top ${j.universe} by cap) — <span class="count">${j.results.length}</span> matched`
        : `掃描 ${j.scanned} 檔（市值前${j.universe}大），符合 <span class="count">${j.results.length}</span> 檔`;
      $('#status1').innerHTML += dataDateNote(j);
      if (!j.results.length) return;
      const showAlign = val('align') === 'none';
      const showValuation = !!($('#valuation1') && $('#valuation1').checked);
      const showRevM = !!($('#showRevM1') && $('#showRevM1').checked);
      const showRevAcc = !!($('#showRevAcc1') && $('#showRevAcc1').checked);
      const showStructure = structureColumnWanted(j.results, true);
      /* 盤中才多一欄。收盤後這一欄整個不出現，不留一排「—」讓人以為壞了。 */
      const showLast = !!(j.quote && j.quote.open);
      const epsName = (j.eps_label ? j.eps_label + ' ' : (LANG==='en'?'Latest half ':'最近半年'))
        + (LANG==='en' ? 'EPS YoY' : 'EPS年增');
      const ctx = whyCtx(j.results, screenWhyText());
      let head = `<table><thead><tr><th>${t('col.company','公司')}</th><th class="sort-th" onclick="toggleSort('result1','ret20')">${t('col.ret20','20日累積漲幅')} ↕</th><th class="sort-th" onclick="toggleSort('result1','ret60')">${t('col.ret60','60日累積漲幅')} ↕</th><th>${t('col.why','為什麼入選')}</th></tr></thead>`;
      let rows = '', cards = '';
      const halfPeriods = j.eps_half_periods || [];
      for (const [idx,s] of j.results.entries()) {
        const hl = beansHigh(s.highlabel);
        const per = (s.per==null)?'—':s.per;
        const yld = (s.yield==null)?'—':s.yield+'%';
        const rm = (s.rev_m==null)?'—':fmtPct(s.rev_m);
        const ra = (s.rev_acc==null)?'—':fmtPct(s.rev_acc);
        const al = s.align || '—';
        const structureState1=structureState(s),structureMatch1=structureSortValue(s),structureNear1=structureSortValue(s,true);
        const why = whySelected(s, ctx);
        const mom = momentumBadge(s.ret20,s.ret60,ctx.commonMomentum);
        const attrs = `data-ret20="${s.ret20==null?'':s.ret20}" data-ret60="${s.ret60==null?'':s.ret60}" data-structure="${structureState1}" data-structurematch="${structureMatch1}" data-structurenear="${structureNear1}" data-ind="${s.industry}" data-rev="${revBucket(s.rev_m)}" data-align="${al}"`;
        const detail = quoteKv(s)
          + kv(t('col.rank','市值排名'), s.rank) + kv(t('col.industry','產業'), industryName(s.industry))
          + kv('RS60', s.rs60==null?'—':s.rs60) + kv(t('col.close','收盤價'), s.close)
          + (showAlign ? kv(t('col.align','均線排列'), alignName(al)) : '')
          + kv(t('col.dates','符合日期'), s.dates) + (showValuation ? kv(t('col.per','本益比'), per) + kv(t('col.yield','殖利率'), yld) : '')
          + (showRevM ? kv(t('col.revm','本月營收YOY'), rm) : '') + (showRevAcc ? kv(t('col.revacc','累計營收YOY'), ra) : '')
          + kv(epsName, fmtPct(s.eps_half))
          + epsHalfPanel(s, halfPeriods)
          + kv(t('col.high','創新高'), hl)
          + (mom ? kv(t('col.strength','近期強弱'), mom) : '')
          + (showStructure?structurePanel(s):'')
          + `<div class="kv"><span></span><b><a href="${stockDetailHref(s)}">${t('res.stock','個股頁')} →</a></b></div>`;
        rows += `<tbody class="res-pair" data-order="${idx}" ${attrs}><tr class="res-main"><td>${companyCell(s)}${epsHalfPanel(s,halfPeriods)}</td><td>${s.ret20==null?'—':fmtPct(s.ret20)}</td><td>${s.ret60==null?'—':fmtPct(s.ret60)}</td><td class="res-why">${why} <button type="button" class="res-more" onclick="toggleResDetail(this)" aria-expanded="false">${t('res.more','詳情')}</button></td></tr><tr class="res-detail" hidden><td colspan="4"><div class="scard-body">${detail}</div></td></tr></tbody>`;
        cards += `<details class="scard" data-order="${idx}" ${attrs}><summary><span class="sc-l"><a href="${stockDetailHref(s)}"><b>${screenEsc(s.code)}</b> ${screenEsc(stockName(s))}</a><small class="res-why">${why}</small></span><span class="sc-r">${s.ret20==null?'—':fmtPct(s.ret20)}</span></summary><div class="scard-body">`
          + kv(t('col.ret60','60日累積漲幅'), s.ret60==null?'—':fmtPct(s.ret60))
          + detail + `</div></details>`;
      }
      rememberStocks(j.results);
      $('#result1').innerHTML = '<div class="res-cafe">' + indFilter(j.results,'result1',true,showAlign,showStructure) + `<div class="res-wide">${head}${rows}</table></div><div class="res-cards">${cards}</div></div>`;
      if(showStructure)setupStructureCharts($('#result1'));
    });
});
if($('#go1Mobile')){
  $('#go1Mobile').onclick=()=>{ $('#go1').click(); setTimeout(()=>$('#status1').scrollIntoView({behavior:'smooth',block:'center'}),100); };
  if('IntersectionObserver' in window){
    const watch=[$('#status1'),$('#result1')].filter(Boolean), seen=new Set();
    const io=new IntersectionObserver(es=>{
      es.forEach(e=>e.isIntersecting&&e.target.innerHTML.trim()?seen.add(e.target):seen.delete(e.target));
      $('#go1Mobile').classList.toggle('away',seen.size>0);
    },{rootMargin:'0px 0px -120px 0px'});
    watch.forEach(el=>io.observe(el));
  }
}
if (new URLSearchParams(location.search).get('view') === 'results') {
  $('#p1')?.classList.add('results-only');
  setTimeout(() => $('#go1')?.click(), 0);
}

/* ---- 選單二 ---- */
const baroBox = $('#baroBox');

function baroRecentReturnHtml(b){
  const q=b&&b.recent_returns,rows=q&&q.rows||[];
  if(!rows.length)return '';
  const signed=v=>`${Number(v)>=0?'+':''}${Number(v).toFixed(2)}%`;
  const ease=p=>p>=65
    ?(LANG==='en'?'Most stocks rose; stock selection was relatively easy.':'多數個股上漲，這段期間選股相對容易。')
    :p>=55?(LANG==='en'?'More than half rose; stock selection leaned easier.':'上漲家數過半，這段期間選股偏容易。')
    :p>=45?(LANG==='en'?'Advancers and decliners were balanced; results were mixed.':'漲跌家數接近，這段期間選股結果分化。')
    :(LANG==='en'?'Most stocks fell; stock selection was difficult.':'多數個股下跌，這段期間選股較困難。');
  const strength=v=>v>=5
    ?(LANG==='en'?'The median gain was strong.':'個股中位漲幅明顯。')
    :v>0?(LANG==='en'?'The median stock posted a moderate gain.':'個股中位報酬溫和上漲。')
    :v>-5?(LANG==='en'?'The median stock declined moderately.':'個股中位報酬溫和下跌。')
    :(LANG==='en'?'The median decline was pronounced.':'個股中位跌幅明顯。');
  const body=rows.map(r=>`<div style="padding:9px 0;border-top:1px solid rgba(120,90,65,.12)">
    <div style="display:flex;justify-content:space-between;gap:12px;align-items:baseline">
      <b>${LANG==='en'?`Past ${r.days} sessions`:`過去 ${r.days} 個交易日`}</b>
      <span style="font-family:var(--font-num);color:var(--mocha)">${r.winners} / ${r.base} ${LANG==='en'?'stocks up':'檔上漲'} · ${r.win_pct}%</span>
    </div>
    <div style="font-size:13px;line-height:1.7;margin-top:3px">${ease(Number(r.win_pct))} ${strength(Number(r.median_return))}</div>
    <div style="font-size:12px;color:#888">${LANG==='en'?'Median stock return':'個股報酬中位數'} <b style="color:${Number(r.median_return)>=0?'#c0392b':'#27ae60'}">${signed(r.median_return)}</b></div>
  </div>`).join('');
  return `<div style="margin:4px 0 16px;padding:10px 12px;border-radius:var(--radius-element);background:rgba(255,255,255,.48)">
    <b>${LANG==='en'?'Recent stock-selection environment (backward-looking)':'近期選股環境（回顧）'}</b>${body}
    <div style="font-size:11.5px;color:#999;line-height:1.6">${LANG==='en'?`The pool is the combined listed plus OTC top 300 by market cap; the advancer denominator is this 300. Missing data (new listings, halts, or short history) can leave N slightly under 300. Realised returns only; this does not predict the next move.`: `資料截至 ${q.as_of||'—'}。股票池是上市＋上櫃合併後的市值前 300；上漲家數分母就是這個 300。新上市、停牌或歷史不足才會少於 300。只總結已實現的過去報酬，不預測未來。`}</div></div>`;
}

/* 觀點三：近三年加權指數。縱軸 0% 固定是這段期間的收盤中位數。 */
function baroMarketMedianHtml(j){
  const S=j.market_series||[];
  if(!S.length) return `<div class="card"><h2>${t('baro.v2','觀點三：大盤近三年中位數')}</h2><div style="color:#999">${t('baro.nodata','資料不足')}</div></div>`;
  const W=560,H=178,L=46,R=10,T=14,B=22,iw=W-L-R,ih=H-T-B;
  const vals=S.map(r=>Number(r[2])), ymin=Math.min(0,...vals), ymax=Math.max(0,...vals);
  const span=Math.max(.01,ymax-ymin), x=i=>L+(S.length<2?0:i/(S.length-1)*iw);
  const y=v=>T+(ymax-v)/span*ih, pct=v=>`${v>0?'+':''}${Number(v).toFixed(1)}%`;
  const pts=S.map((r,i)=>`${x(i).toFixed(1)},${y(r[2]).toFixed(1)}`).join(' ');
  const first=S[0][0],last=S[S.length-1][0],cur=S[S.length-1];
  const axis=(v,label)=>`<text x="${L-5}" y="${(y(v)+3).toFixed(1)}" text-anchor="end" font-size="9" fill="#888" font-family="var(--font-num)">${label}</text>`;
  return `<div class="card"><h2>${t('baro.v2','觀點三：大盤近三年中位數')}</h2>
    <div id="baroMarketRead" style="font-family:var(--font-num);font-size:12px;color:var(--mocha);height:18px;margin-bottom:3px"></div>
    <svg id="baroMarketSvg" viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;touch-action:none"
      data-padl="${L}" data-padr="${R}" data-padt="${T}" data-padb="${B}" data-w="${W}" data-h="${H}" data-ymin="${ymin}" data-ymax="${ymax}">
      ${axis(ymax,pct(ymax))}${axis(0,'0%')}${ymin<0?axis(ymin,pct(ymin)):''}
      <line x1="${L}" x2="${W-R}" y1="${y(0)}" y2="${y(0)}" stroke="var(--mocha)" stroke-width="1.2" opacity=".55"/>
      <polyline points="${pts}" fill="none" stroke="var(--caramel-2)" stroke-width="1.8" stroke-linejoin="round"/>
      <circle cx="${x(S.length-1).toFixed(1)}" cy="${y(cur[2]).toFixed(1)}" r="2.8" fill="var(--caramel-2)"/>
      <line id="baroMarketGuide" y1="${T}" y2="${H-B}" stroke="var(--mocha)" stroke-width="1" opacity="0"/>
      <circle id="baroMarketDot" r="3.2" fill="var(--espresso)" opacity="0"/>
      <text x="${L}" y="${H-4}" font-size="9" fill="#aaa">${first}</text>
      <text x="${W-R}" y="${H-4}" text-anchor="end" font-size="9" fill="#aaa">${last}</text>
    </svg>
    <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:10px;font-size:12px;text-align:center">
      <div><span style="color:var(--mocha)">${LANG==='en'?'3y median · 0%':'三年中位數 · 0%'}</span><br><b>${Number(j.market_median).toLocaleString()}</b></div>
      <div><span style="color:var(--mocha)">${LANG==='en'?'3y high':'三年最高點'}</span><br><b>${Number(j.market_high).toLocaleString()} · ${pct(ymax)}</b></div>
      <div><span style="color:var(--mocha)">${LANG==='en'?'Latest':'最新'}</span><br><b>${Number(cur[1]).toLocaleString()} · ${pct(cur[2])}</b></div>
    </div>
    <p style="font-size:12px;color:var(--mocha);line-height:1.8;margin:10px 0 0">${t('baro.v2note','縱軸 0% 是圖中近三年加權指數收盤中位數；向上最高點就是三年最高點，向下則是低於中位數的位置。這不是從起始日計算的報酬率。')}</p></div>`;
}

function wireBaroMarketHover(j){
  const svg=$('#baroMarketSvg'),read=$('#baroMarketRead'),guide=$('#baroMarketGuide'),dot=$('#baroMarketDot');
  const S=j.market_series||[]; if(!svg||!read||!S.length)return;
  const L=+svg.dataset.padl,R=+svg.dataset.padr,T=+svg.dataset.padt,B=+svg.dataset.padb,W=+svg.dataset.w,H=+svg.dataset.h;
  const iw=W-L-R,ih=H-T-B,ymin=+svg.dataset.ymin,ymax=+svg.dataset.ymax;
  const x=i=>L+(S.length<2?0:i/(S.length-1)*iw),y=v=>T+(ymax-v)/Math.max(.01,ymax-ymin)*ih;
  const fmt=r=>LANG==='en'?`${r[0]} · ${Number(r[1]).toLocaleString()} · ${r[2]>=0?'+':''}${Number(r[2]).toFixed(1)}% vs 3y median`:`${r[0]} · ${Number(r[1]).toLocaleString()} · 相對三年中位數 ${r[2]>=0?'+':''}${Number(r[2]).toFixed(1)}%`;
  const show=i=>{const r=S[i],gx=x(i).toFixed(1);read.textContent=fmt(r);guide.setAttribute('x1',gx);guide.setAttribute('x2',gx);guide.setAttribute('opacity','.35');dot.setAttribute('cx',gx);dot.setAttribute('cy',y(r[2]).toFixed(1));dot.setAttribute('opacity','1');};
  const rest=()=>{read.textContent=fmt(S[S.length-1]);guide.setAttribute('opacity','0');dot.setAttribute('opacity','0');};
  const at=clientX=>{const r=svg.getBoundingClientRect();let i=Math.round((((clientX-r.left)/r.width*W)-L)/iw*(S.length-1));show(Math.max(0,Math.min(S.length-1,i)));};
  svg.addEventListener('pointermove',e=>{e.preventDefault();at(e.clientX)});svg.addEventListener('pointerdown',e=>{e.preventDefault();at(e.clientX)});svg.addEventListener('pointerleave',rest);svg.addEventListener('pointercancel',rest);rest();
}

function baroMarginChartHtml(margin){
  const d=margin&&margin.three_year,S=d&&d.series||[];
  if(S.length<2)return '';
  const W=560,H=196,L=58,R=12,T=15,B=24,iw=W-L-R,ih=H-T-B;
  const raw=S.map(r=>Number(r[1])),lo=Math.min(...raw),hi=Math.max(...raw),pad=Math.max(1,(hi-lo)*.08);
  const ymin=lo-pad,ymax=hi+pad,x=i=>L+i/(S.length-1)*iw,y=v=>T+(ymax-v)/(ymax-ymin)*ih;
  const pts=S.map((r,i)=>`${x(i).toFixed(1)},${y(Number(r[1])).toFixed(1)}`).join(' ');
  const fmt=v=>Math.round(Number(v)).toLocaleString();
  const ticks=[ymin,(ymin+ymax)/2,ymax].map(v=>`<line x1="${L}" x2="${W-R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--grounds)"/><text x="${L-6}" y="${y(v)+3}" text-anchor="end" font-size="9" fill="var(--mocha)">${fmt(v)}</text>`).join('');
  const my=y(Number(d.median));
  return `<div style="margin-top:18px"><h3 style="font-family:var(--font-head);font-size:16px;margin:0 0 7px">${LANG==='en'?'Margin balance · 3-year level':'近三年融資張數水位'}</h3>
    <div id="baroMarginRead" style="font-family:var(--font-num);font-size:13px;color:var(--mocha);min-height:20px;margin:0 0 4px"></div>
    <svg id="baroMarginSvg" viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;touch-action:none;cursor:crosshair" data-w="${W}" data-l="${L}" data-r="${R}" data-t="${T}" data-b="${B}" data-ymin="${ymin}" data-ymax="${ymax}">
      ${ticks}<line x1="${L}" x2="${W-R}" y1="${my}" y2="${my}" stroke="var(--caramel)" stroke-width="1.2" stroke-dasharray="5 4" opacity=".7"/>
      <polyline points="${pts}" fill="none" stroke="var(--caramel-2)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
      <line id="baroMarginGuide" y1="${T}" y2="${H-B}" stroke="var(--espresso)" stroke-width="1" opacity="0"/>
      <circle id="baroMarginDot" r="4" fill="var(--caramel-2)" stroke="var(--foam)" stroke-width="2" opacity="0"/>
      <text x="${L}" y="${H-5}" font-size="9" fill="var(--mocha)">${S[0][0]}</text><text x="${W-R}" y="${H-5}" text-anchor="end" font-size="9" fill="var(--mocha)">${S[S.length-1][0]}</text>
    </svg>
    <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:8px;text-align:center;font-size:12px"><div><span style="color:var(--mocha)">${LANG==='en'?'3-year low':'三年最低'}</span><br><b>${fmt(d.low)}</b></div><div><span style="color:var(--mocha)">${LANG==='en'?'3-year median':'三年中位數'}</span><br><b>${fmt(d.median)}</b></div><div><span style="color:var(--mocha)">${LANG==='en'?'Latest':'最新'}</span><br><b>${fmt(S[S.length-1][1])}</b></div></div>
    <p style="font-size:12px;color:var(--mocha);line-height:1.7;margin:9px 0 0">${LANG==='en'?'Hover or drag across the chart to inspect each session. The dashed line is the three-year median.':'將滑鼠移到圖上，或用手指拖曳，可查看每個交易日的融資張數；虛線為近三年中位數。'}</p></div>`;
}

function wireBaroMarginHover(margin){
  const d=margin&&margin.three_year,S=d&&d.series||[],svg=$('#baroMarginSvg'),read=$('#baroMarginRead'),guide=$('#baroMarginGuide'),dot=$('#baroMarginDot');
  if(!svg||!read||S.length<2)return;
  const W=+svg.dataset.w,L=+svg.dataset.l,R=+svg.dataset.r,T=+svg.dataset.t,B=+svg.dataset.b,ymin=+svg.dataset.ymin,ymax=+svg.dataset.ymax,iw=W-L-R,ih=(+svg.getAttribute('viewBox').split(' ')[3])-T-B;
  const x=i=>L+i/(S.length-1)*iw,y=v=>T+(ymax-v)/(ymax-ymin)*ih,fmt=r=>`${r[0]} · ${Number(r[1]).toLocaleString()}${LANG==='en'?' shares':' 張'}`;
  const show=i=>{const r=S[i],xx=x(i);read.textContent=fmt(r);guide.setAttribute('x1',xx);guide.setAttribute('x2',xx);guide.setAttribute('opacity','.42');dot.setAttribute('cx',xx);dot.setAttribute('cy',y(Number(r[1])));dot.setAttribute('opacity','1')};
  const at=clientX=>{const b=svg.getBoundingClientRect(),px=(clientX-b.left)/b.width*W,i=Math.max(0,Math.min(S.length-1,Math.round((px-L)/iw*(S.length-1))));show(i)};
  const rest=()=>{read.textContent=fmt(S[S.length-1]);guide.setAttribute('opacity','0');dot.setAttribute('opacity','0')};
  svg.addEventListener('pointermove',e=>{e.preventDefault();at(e.clientX)});svg.addEventListener('pointerdown',e=>{e.preventDefault();at(e.clientX)});svg.addEventListener('pointerleave',rest);svg.addEventListener('pointercancel',rest);rest();
}

/* 第一次展開才抓資料；收合再展開不重複請求。
   toggle 是主路徑；click+rAF 是備援（展開後若 toggle 沒發、內容會空白）。 */
function loadBaroDetails(){
  if (!baroBox || !baroBox.open || baroBox.dataset.loaded) return;
  baroBox.dataset.loaded = '1';
  $('#result2').innerHTML = '';
  runJob('/api/baro', {}, null, $('#status2'), j => {
    $('#status2').textContent = (LANG==='en')
      ? `TAIEX ${j.close.toLocaleString()} (close ${j.date})`
      : `加權指數 ${j.close.toLocaleString()}（${j.date} 收盤）`;
    let h = '';

    // ⚠️ 這裡原本是一張叫「觀點一：大盤技術面分析」的卡，裡面同時裝了
    //    融資餘額（籌碼面）與均線（技術面）—— 而且**融資才是主角**。
    //    2026-08-07 拆成兩張：標題說的東西要跟卡片裡的內容一致，
    //    否則使用者會以為融資是某種技術指標。
    // 觀點一：大盤籌碼面分析（融資張數）
    h += `<div class="card"><h2>${t('baro.v1','觀點一：大盤籌碼面分析')}</h2>`;
    if (j.margin) {
      const y5 = j.margin.five_year;
      const rangePos = y5 ? Number(y5.range_position_pct||0) : 0;
      h += `<div style="font-size:14px;color:#666">${t('baro.margin','大盤融資餘額')}（${j.margin.date}）</div>
        <div class="baro-num">${j.margin.current.toLocaleString()}${LANG==='en'?'':' 張'}</div>
        <div class="bar"><div style="width:${Math.min(rangePos,100)}%"></div></div>
        <div style="font-size:17px;font-weight:bold;margin-top:6px;line-height:1.6">
          ${LANG==='en'?'Position within the 5-year low-to-high range':'目前位於近五年最低～最高區間的'}
          <span style="font-size:26px;color:var(--primary)">${rangePos.toFixed(1)}%</span>
          <small style="display:block;font-weight:normal;color:#999;font-size:12px">${LANG==='en'?'0% = 5-year low; 100% = 5-year high':'0%＝近五年最低，100%＝近五年最高'}</small></div>`;
      if (y5) {
        const unit = LANG==='en' ? '' : ' 張';
        h += `<div class="margin-5y-grid">
          <div class="margin-5y-stat"><span>${LANG==='en'?'5-year low':'近五年最低'}</span><b>${Number(y5.low).toLocaleString()}${unit}</b><small>${y5.low_date||''}</small></div>
          <div class="margin-5y-stat"><span>${LANG==='en'?'5-year median':'近五年中位數'}</span><b>${Number(y5.median).toLocaleString()}${unit}</b><small>${LANG==='en'?'Middle value of daily observations':'每日資料的中間值'}</small></div>
          <div class="margin-5y-stat"><span>${LANG==='en'?'5-year high':'近五年最高'}</span><b>${Number(y5.high).toLocaleString()}${unit}</b><small>${y5.high_date||''}</small></div>
        </div><div class="margin-5y-note">${LANG==='en'
          ? `Rolling five-year window ${y5.window_start}–${y5.as_of}; new sessions are added daily and observations older than five years are removed.`
          : `五年滾動區間 ${y5.window_start}～${y5.as_of}；每日補入新交易日，並自動淘汰超過五年的舊資料。`}</div>`;
      }
      h += baroMarginChartHtml(j.margin);
      const marginNote = LANG==='en'
        ? 'Margin balance describes leverage, not market direction by itself. Read it together with the 60MA and 120MA.'
        : '融資張數只描述市場槓桿水位，不單獨代表多空；方向仍需搭配季線／半年線判斷。';
      h += `<div style="font-size:13px;color:#777;margin-top:8px">${marginNote}</div>`;
      /* 融資維持率暫時隱藏：資料來源的統計方式即將更新，等確認後把 SHOW_MAINT 改回 true */
      const SHOW_MAINT = false;
      const mt = j.margin.maint;
      if (SHOW_MAINT){
        h += `<div class="concl blue" style="margin-top:14px">
          ${t('baro.maint','當前大盤融資維持率')}` +
          (mt
            ? `<div style="font-size:30px;color:var(--primary);line-height:1.3">${mt}%</div>
               <div style="font-size:12px;font-weight:normal;color:#888">
               ${j.margin.maint_date}${t('baro.maintSrc','　資料來源：證交所，本站自行計算')}</div>`
            : `<div style="font-size:13px;font-weight:normal;color:#999;margin-top:4px">
               ${t('baro.maintNA','維持率暫時無法計算')}</div>`) +
          `<div style="font-size:12px;font-weight:normal;color:#888;margin-top:6px">
          ${t('baro.maintNote','一般 166% 附近偏健康，低於 140% 需留意追繳賣壓')}</div>
          <a href="https://www.macromicro.me/charts/53117/taiwan-taiex-maintenance-margin"
             target="_blank" rel="noopener"
             style="display:inline-block;margin-top:8px;font-size:13px;color:var(--primary);
                    text-decoration:underline">${t('baro.macromicro','到財經M平方看歷史走勢 →')}</a>
          </div>`;
      }
    } else {
      h += `<div style="color:#999">${t('baro.noMargin','融資資料暫時無法取得')}</div>`;
    }
    h += `</div>`;   // ← 籌碼面這張卡到此結束

    /* 新版首頁已直接顯示市場寬度與中位數圖，收合區只保留觀點一，避免重複。 */
    if (false) {
    /* 觀點二：市場寬度分析
       ⚠️⚠️ 2026-08-13 由「大盤技術面分析」改名。
       原本這裡放的是**指數自己**的 5/10/20/60/120 均線數值與排列判斷，
       已全部移除 —— 那是指數層面的資訊，跟「市場寬度」不是同一件事。
       📌 這是 08-07 拆三張卡時記下的同一條原則：**標題要跟卡片裡的內容一致**，
          否則使用者會用錯的框架去解讀這些數字。
       ⚠️ 移除後，`j.mas`／`j.analysis`／`j.conclusion` 在**前端已經完全沒有人用**
          （後端 run_baro 仍照算照回傳）。刻意不動後端：
          ① 資料留著，日後要加回來或做別的卡片不必重寫；
          ② 那幾個欄位算起來幾乎不花時間（只是指數的 rolling mean）。
          📌 但**別忘了它們現在是死資料** —— 之後若要精簡 API，這裡是可以下手的地方。 */
    h += `<div class="card"><h2>${t('baro.v1b','觀點二：市場寬度分析')}</h2>`;
    h += `<div style="font-size:13px;color:#666;margin-bottom:8px">
      ${t('baro.breadthIntro','指數會被少數權值股撐住。這裡看的是「有多少家個股真的站在趨勢上」——指數與寬度背離時，通常是寬度先說實話。')}</div>`;
    h += baroRecentReturnHtml(j.breadth);
    if (j.breadth && j.breadth.rows && j.breadth.rows.length) {
      h += `<div style="margin-top:4px;font-size:14px;color:#666">
        ${t('baro.breadth','市值前 300 大：站上均線的家數')}</div>`;
      for (const b of j.breadth.rows) {
        if (b.pct === null) {
          h += `<div class="baro-row"><span>${baroTxt(b.label)} (${b.period}MA)</span>
                <span style="color:#999">${t('baro.nodata','資料不足')}</span></div>`;
          continue;
        }
        /* 台股慣例：多數站上＝偏多用紅、多數跌破＝偏空用綠 */
        const c = b.pct >= 50 ? '#c0392b' : '#27ae60';
        h += `<div class="baro-row"><span>${baroTxt(b.label)} (${b.period}MA)</span>`+
             `<b style="color:${c}">${b.above} / ${b.base}　${b.pct}%</b></div>`;
      }
      /* 創 60 日新高家數 —— 跟均線家數是**兩種不同的訊號**：
         均線家數看「有多少還站在趨勢上」（守勢），
         創新高家數看「有多少正在突破」（攻勢）。
         ⚠️ 兩者常同時下滑，但創新高通常**掉得更早**，因為它要求的是新的買盤。 */
      const nh = j.breadth.newhigh;
      if (nh && nh.pct !== null && nh.pct !== undefined) {
        const nc = nh.pct >= 20 ? '#c0392b' : '#27ae60';
        h += `<div class="baro-row"><span>${t('baro.nh','創 '+nh.window+' 日新高')}</span>`+
             `<b style="color:${nc}">${nh.above} / ${nh.base}　${nh.pct}%</b></div>`;
      }
      /* ⚠️⚠️ 分母不一樣一定要講。新上市的股票湊不滿 240 天，
         不列入年線的分母；不說明的話讀者會以為三條線可以直接互比。 */
      h += `<div style="font-size:12px;color:#999;line-height:1.7;margin-top:6px">
        ${t('baro.breadthNote','分母是「有足夠交易日可以計算該均線」的家數，所以三條線的分母不同（新上市股票湊不滿年線的 240 天）。比例高代表上漲是普遍的，不是只有少數權值股在撐。')}<br>
        ${t('baro.nhNote','創新高採 2% 容差（收盤達 60 日高點的 98% 即算）。均線家數看「還站在趨勢上」，創新高家數看「正在突破」——後者通常掉得更早，因為它需要新的買盤。')}</div>`;
    } else {
      h += `<div style="margin-top:14px;font-size:13px;color:#999">
        ${t('baro.breadthPending','均線家數統計準備中（背景更新完成後顯示）')}</div>`;
    }
    h += `</div>`;

    h += baroMarketMedianHtml(j);
    }

    $('#result2').innerHTML = h;
    wireBaroMarginHover(j.margin);
    wireBaroMarketHover(j);
  });
}
if(baroBox){
  baroBox.addEventListener('toggle', loadBaroDetails);
  baroBox.addEventListener('click', ()=>{requestAnimationFrame(loadBaroDetails)});
}

/* ---- 選單三 ---- */
$('#go3') && ($('#go3').onclick = () => {
  $('#result3').innerHTML = '';
  runJob('/api/pullback',
    { universe:val('universe3'), ma:val('ma3'), align:val('align3'),
      eps_halves:!!($('#epsHalves3') && $('#epsHalves3').checked),
      valuation:!!($('#valuation3') && $('#valuation3').checked),
      structure_history:!!($('#structureHistory3') && $('#structureHistory3').checked) },
    $('#go3'), $('#status3'), j => {
      const maName = (LANG==='en') ? {5:'5MA',10:'10MA',20:'20MA',60:'60MA'}[j.ma]
                                    : {5:'5MA',10:'10MA',20:'月線',60:'季線'}[j.ma];
      $('#status3').innerHTML = (LANG==='en')
        ? `Scanned ${j.scanned} stocks (top ${j.universe} by cap) — close back to ${maName} ±3%: <span class="count">${j.results.length}</span> matched`
        : `掃描 ${j.scanned} 檔（市值前${j.universe}大），收盤回到${maName}±3%：<span class="count">${j.results.length}</span> 檔`;
      $('#status3').innerHTML += dataDateNote(j);
      if (!j.results.length) return;
      const showAlign3 = val('align3') === 'none';
      const showValuation3 = !!($('#valuation3') && $('#valuation3').checked);
      const showRevM3 = !!($('#showRevM3') && $('#showRevM3').checked);
      const showRevAcc3 = !!($('#showRevAcc3') && $('#showRevAcc3').checked);
      const showStructure3 = structureColumnWanted(j.results, !!($('#structureHistory3') && $('#structureHistory3').checked));
      const showLast3 = !!(j.quote && j.quote.open);
      const ctx3 = whyCtx(j.results, pullbackWhyText());
      let head = `<table><thead><tr><th>${t('col.company','公司')}</th><th>${t('col.dist','乖離%')}</th><th class="sort-th" onclick="toggleSort('result3','ret20')">${t('col.ret20','20日累積漲幅')} ↕</th><th>${t('col.why','為什麼入選')}</th></tr></thead>`;
      let rows = '', cards = '';
      const halfPeriods3 = j.eps_half_periods || [];
      for (const [idx,s] of j.results.entries()) {
        const hl = beansHigh(s.highlabel);
        const per = (s.per==null)?'—':s.per;
        const yld = (s.yield==null)?'—':s.yield+'%';
        const rm = (s.rev_m==null)?'—':fmtPct(s.rev_m);
        const ra = (s.rev_acc==null)?'—':fmtPct(s.rev_acc);
        const al = s.align || '—';
        const structureState3=structureState(s),structureMatch3=structureSortValue(s),structureNear3=structureSortValue(s,true);
        const why = whySelected(s, ctx3);
        const mom = momentumBadge(s.ret20,s.ret60,ctx3.commonMomentum);
        const attrs = `data-ret20="${s.ret20==null?'':s.ret20}" data-ret60="${s.ret60==null?'':s.ret60}" data-structure="${structureState3}" data-structurematch="${structureMatch3}" data-structurenear="${structureNear3}" data-ind="${s.industry}" data-rev="${revBucket(s.rev_m)}" data-align="${al}"`;
        const detail = quoteKv(s)
          + kv(t('col.rank','市值排名'), s.rank) + kv(t('col.industry','產業'), industryName(s.industry))
          + kv(t('col.close','收盤價'), s.close) + kv(t('col.ret60','60日累積漲幅'), fmtPct(s.ret60))
          + (showAlign3 ? kv(t('col.align','均線排列'), alignName(al)) : '')
          + (showValuation3 ? kv(t('col.per','本益比'), per) + kv(t('col.yield','殖利率'), yld) : '')
          + (showRevM3 ? kv(t('col.revm','本月營收YOY'), rm) : '') + (showRevAcc3 ? kv(t('col.revacc','累計營收YOY'), ra) : '')
          + epsHalfPanel(s, halfPeriods3)
          + kv(t('col.high','創新高'), hl)
          + (mom ? kv(t('col.strength','近期強弱'), mom) : '')
          + (showStructure3?structurePanel(s):'')
          + `<div class="kv"><span></span><b><a href="${stockDetailHref(s)}">${t('res.stock','個股頁')} →</a></b></div>`;
        rows += `<tbody class="res-pair" data-order="${idx}" ${attrs}><tr class="res-main"><td>${companyCell(s)}${epsHalfPanel(s,halfPeriods3)}</td><td>${fmtPct(s.dist)}</td><td>${fmtPct(s.ret20)}</td><td class="res-why">${why} <button type="button" class="res-more" onclick="toggleResDetail(this)" aria-expanded="false">${t('res.more','詳情')}</button></td></tr><tr class="res-detail" hidden><td colspan="4"><div class="scard-body">${detail}</div></td></tr></tbody>`;
        cards += `<details class="scard" data-order="${idx}" ${attrs}><summary><span class="sc-l"><a href="${stockDetailHref(s)}"><b>${screenEsc(s.code)}</b> ${screenEsc(stockName(s))}</a><small class="res-why">${why}</small></span><span class="sc-r">${fmtPct(s.dist)}</span></summary><div class="scard-body">`
          + kv(t('col.ret20','20日累積漲幅'), fmtPct(s.ret20))
          + detail + `</div></details>`;
      }
      rememberStocks(j.results);
      $('#result3').innerHTML = '<div class="res-cafe">' + indFilter(j.results,'result3',true,showAlign3,showStructure3) + `<div class="res-wide">${head}${rows}</table></div><div class="res-cards">${cards}</div></div>`;
      if(showStructure3)setupStructureCharts($('#result3'));
    });
});

/* ---- 強勢股整理觀察 ---- */
  /* ⚠️ 一定要 null 保護：`_only_page()` 會把其他頁面整段移除，
     在非 /consolidation 的頁面上 $('#goLev') 是 null，
     直接 .onclick 會丟 TypeError 並把整份 JS 打掛。 */
  $('#goLev') && ($('#goLev').onclick = async () => {
    const btn=$('#goLev'), st=$('#statusLev');
    btn.disabled=true; st.textContent = LANG==='en' ? 'Loading…' : '讀取中…';
    try{
      const r = await fetch('/api/leverage', {method:'POST'});
      const j = await r.json().catch(() => ({}));
      /* ⚠️ guard 回的是 401（不是 403）。把狀態碼印出來，
         不要靜默失敗 —— 上一版就是錯在這裡，按了完全沒反應。 */
      if(!r.ok){ st.textContent = (LANG==='en'?'Failed ':'讀取失敗 ') + r.status
                 + (j.error ? '：'+j.error : ''); return; }
      /* ⚠️ 資料由背景預抓建立。還沒好的時候要說「在準備」，不要說「沒有資料」——
         後者聽起來像壞掉，前者才是事實。 */
      if(!j.rows || !j.rows.length){
        st.textContent = j.error || (LANG==='en'?'No data':'目前沒有資料');
        return;
      }
      st.innerHTML = (LANG==='en'
        ? `Complete months: <span class="count">${j.months}</span> · data through ${j.data_date}`
        : `完整月份 <span class="count">${j.months}</span> 個 · 資料截至 ${j.data_date}`);
      const pct = v => (v>0?'+':'') + v.toFixed(2) + '%';
      // 台股慣例：漲紅跌綠
      const col = v => v>0 ? 'style="color:#c0392b"' : (v<0 ? 'style="color:#27ae60"' : '');
      const mult = r => (r===null||r===undefined) ? '—' : r.toFixed(2)+'x';
      // ⚠️ 按年度分組，月份收在 <details> 裡。最新年度預設展開，其餘收合 ——
      //    24 個月一次攤開會讓人找不到重點，年度層才是第一眼該看的。
      let html='';
      (j.years||[]).forEach((yr, i) => {
        const ytag = yr.partial ? ` <span class="badge">${LANG==='en'?yr.n+' mo':'僅 '+yr.n+' 個月'}</span>` : '';
        let trs='';
        for(const s of yr.months){
          const tag = s.partial ? ` <span class="badge">${LANG==='en'?'partial':'未完月'}</span>` : '';
          trs += `<tr><td>${s.m.slice(5)}${LANG==='en'?'':'月'}${tag}</td><td ${col(s.etf)}>${pct(s.etf)}</td><td ${col(s.idx)}>${pct(s.idx)}</td><td>${mult(s.ratio)}</td></tr>`;
        }
        /* 每年一張卡（2025、2024…）。內文預設置中，見 #p11 .scard-body。 */
        html += `<details class="scard"${i===0?' open':''}><summary><span class="sc-l"><b>${yr.y}</b>${ytag}</span>`+
          `<span class="sc-r" ${col(yr.etf)}>${pct(yr.etf)}</span></summary><div class="scard-body">`+
          `<div class="kv"><span>${LANG==='en'?'Index':'加權指數'}</span><b>${pct(yr.idx)}</b></div>`+
          `<div class="kv"><span>${LANG==='en'?'Realised multiple':'實際倍數'}</span><b>${mult(yr.ratio)}</b></div>`+
          `<table style="margin-top:10px"><tr><th>${LANG==='en'?'Month':'月份'}</th><th>${LANG==='en'?'2x':'正2'}</th>`+
          `<th>${LANG==='en'?'Index':'加權'}</th><th>${LANG==='en'?'Mult.':'倍數'}</th></tr>${trs}</table></div></details>`;
      });
      const sum = `<div class="card"><h2>${LANG==='en'?'Two-year summary':'兩年彙總'}</h2><div style="font-size:14px;line-height:2">`+
        `${LANG==='en'?'2x cumulative':'正2 累積'} <b>${pct(j.cum_etf)}</b> · ${LANG==='en'?'TAIEX':'加權指數'} <b>${pct(j.cum_idx)}</b> · `+
        `${LANG==='en'?'realised':'實際放大'} <b>${mult(j.cum_ratio)}</b><br>`+
        `${LANG==='en'?'Up':'上漲'} ${j.up} / ${LANG==='en'?'down':'下跌'} ${j.down} ${LANG==='en'?'months':'個月'} · `+
        `${LANG==='en'?'best':'最好'} ${pct(j.best)} · ${LANG==='en'?'worst':'最差'} ${pct(j.worst)}<br>`+
        `${LANG==='en'?'Monthly volatility':'月報酬標準差'}：${j.vol_etf.toFixed(2)}% vs ${j.vol_idx.toFixed(2)}% `+
        `(${(j.vol_etf/j.vol_idx).toFixed(2)}x)</div></div>`;
      /* ⚠️ 舊快取可能沒有 years（換欄位卻沒換快取檔名時會發生）。
         直接說出來，不要留一塊空白讓人以為壞掉。 */
      $('#resultLev').innerHTML = (html || '<div class="status">'+
        (LANG==='en' ? 'Year grouping unavailable — cached data is in an older format.'
                     : '年度分組尚未產生（快取為舊格式），請稍後再試。')+'</div>') + sum;
    }catch(e){ st.textContent = (LANG==='en'?'Failed: ':'讀取失敗：') + e; }
    finally{ btn.disabled=false; }
  });

/* ---- 付費區試作：單一條件創新高篩選 ---- */
function proHighName(label){
  if (LANG !== 'en') return label;
  return {'半年新高':'6-month high','1年新高':'1-year high','3年新高':'3-year high',
          '5年新高':'5-year high','歷史新高':'All-time high'}[label] || label;
}
function proHighFilters(rows){
  const inds = {}, highs = {};
  rows.forEach(function(s){
    inds[s.industry] = (inds[s.industry] || 0) + 1;
    highs[s.highlabel] = (highs[s.highlabel] || 0) + 1;
  });
  const indNames = Object.keys(inds).sort(function(a,b){ return inds[b] - inds[a]; });
  let indOpts = `<option value="">${t('flt.allInd','全部產業')}（${rows.length}）</option>`;
  indNames.forEach(function(n){
    indOpts += `<option value="${n}">${n}（${inds[n]}）</option>`;
  });
  const highOrder = ['歷史新高','5年新高','3年新高','1年新高','半年新高'];
  let highOpts = `<option value="">${t('flt.allHigh','全部新高程度')}（${rows.length}）</option>`;
  highOrder.filter(function(k){ return highs[k]; }).forEach(function(k){
    highOpts += `<option value="${k}">${proHighName(k)}（${highs[k]}）</option>`;
  });
  return `<div class="resfilter">`
    + rfGroup(t('flt.ind','產業'), `<select data-f="ind" onchange="filterProHigh()">${indOpts}</select>`)
    + rfGroup(t('flt.high','新高程度'), `<select data-f="high" onchange="filterProHigh()">${highOpts}</select>`)
    + `<span class="rfgroup"><span class="rflabel" id="proHighFiltered">${t('flt.after','篩選後')}：${rows.length}</span></span></div>`
    + `<div class="concl gray" id="proHighFilterEmpty" style="display:none">${LANG==='en'
        ? 'No stocks match these dropdown filters.' : '沒有股票符合這組下拉篩選。'}</div>`;
}
function filterProHigh(){
  const box = $('#proHighResult');
  if (!box) return;
  let ind = '', high = '';
  box.querySelectorAll('.resfilter select').forEach(function(s){
    if (s.getAttribute('data-f') === 'ind') ind = s.value;
    if (s.getAttribute('data-f') === 'high') high = s.value;
  });
  let shown = 0;
  box.querySelectorAll('[data-pro-high]').forEach(function(el){
    const ok = (!ind || el.getAttribute('data-ind') === ind)
      && (!high || el.getAttribute('data-high') === high);
    el.style.display = ok ? '' : 'none';
    if (ok && el.tagName === 'TR') shown++;
  });
  const count = $('#proHighFiltered');
  if (count) count.textContent = `${t('flt.after','篩選後')}：${shown}`;
  const empty = $('#proHighFilterEmpty');
  if (empty) empty.style.display = shown ? 'none' : '';
}
$('#proHighBtn') && ($('#proHighBtn').onclick = () => {
  $('#proHighResult').innerHTML = '';
  const days = Number(val('proHighDays') || 1);
  runJob('/api/pro/new-high', {days}, $('#proHighBtn'), $('#proHighStatus'), j => {
    const period = LANG === 'en' ? `last ${j.days} day${j.days>1?'s':''}` : `近 ${j.days} 日`;
    $('#proHighStatus').innerHTML = (LANG === 'en')
      ? `Scanned ${j.scanned} top-cap stocks over the ${period}: <span class="count">${j.results.length}</span> reached a new high`
      : `掃描市值前 ${j.scanned} 大（${period}任一天）：<span class="count">${j.results.length}</span> 檔符合創新高`;
    $('#proHighStatus').innerHTML += dataDateNote(j);
    if (!j.results.length) {
      $('#proHighResult').innerHTML = `<div class="concl gray">${LANG==='en'
        ? 'No top-300 stock currently meets the new-high rule.'
        : '目前市值前 300 大沒有股票符合創新高條件。'}</div>`;
      return;
    }
    let rows = '', cards = '';
    for (const s of j.results) {
      const high = proHighName(s.highlabel);
      rows += `<tr data-pro-high data-ind="${s.industry}" data-high="${s.highlabel}"><td>${s.rank}</td><td>${s.code}</td><td>${stockName(s)}</td>`
        + `<td>${industryName(s.industry)}</td><td><b>${high}</b></td><td>${s.hit_date||'—'}</td></tr>`;
      cards += `<details class="scard" data-pro-high data-ind="${s.industry}" data-high="${s.highlabel}"><summary><span class="sc-l"><b>${s.code}</b> ${stockName(s)}</span>`
        + `<span class="sc-r">${high}</span></summary><div class="scard-body">`
        + kv(t('col.rank','市值排名'), s.rank) + kv(t('col.industry','產業'), industryName(s.industry))
        + kv(t('col.high','創新高'), high) + kv(LANG==='en'?'Matched on':'符合日期', s.hit_date||'—')
        + `</div></details>`;
    }
    const head = `<table><tr><th>${t('col.rank','市值排名')}</th><th>${t('col.code','代號')}</th>`
      + `<th>${t('col.name','公司名稱')}</th><th>${t('col.industry','產業')}</th>`
      + `<th>${t('col.high','創新高')}</th><th>${LANG==='en'?'Matched on':'符合日期'}</th></tr>`;
    $('#proHighResult').innerHTML = proHighFilters(j.results)
      + `<div class="res-wide">${head}${rows}</table></div>`
      + `<div class="res-cards">${cards}</div>`;
  });
});

/* ---- 付費區試作：RS 市場百分位 ---- */
function runProRs(){
  $('#proRsResult').innerHTML = '';
  const period = Number(val('proRsPeriod') || 60);
  const threshold = Number(val('proRsThreshold') || 90);
  const wantStructureRs = !!($('#structureHistoryRs') && $('#structureHistoryRs').checked);
  runJob('/api/pro/rs', {period, threshold, structure_history:wantStructureRs}, $('#proRsBtn'), $('#proRsStatus'), j => {
    const showStructureRs = structureColumnWanted(j.results, wantStructureRs);
    $('#proRsStatus').innerHTML = (LANG === 'en')
      ? `Compared ${j.scanned} calculable stocks over ${j.period} trading days: <span class="count">${j.results.length}</span> scored RS ${j.threshold === 80 ? "> 80" : j.threshold+"+"}`
      : `比較 ${j.scanned} 檔可計算股票的近 ${j.period} 個交易日：<span class="count">${j.results.length}</span> 檔 RS ${j.threshold === 80 ? ">" : "≥"} ${j.threshold}`;
    $('#proRsStatus').innerHTML += dataDateNote(j);
    if (!j.results.length){
      $('#proRsResult').innerHTML = `<div class="concl gray">${LANG==='en'
        ? 'No stock meets this RS threshold.' : '目前沒有股票符合這個 RS 門檻。'}</div>`;
      return;
    }
    let rows = '', structureRows = '', cards = '';
    for (const [idx,s] of j.results.entries()){
      const gain = fmtPct(s.gain);
      const structureStateRs=structureState(s);
      const structureMatch = structureSortValue(s);
      const structureNear = structureSortValue(s,true);
      rows += `<tr data-ind="${s.industry}"><td>${s.rank}</td><td><a href="${stockDetailHref(s)}">${s.code}</a></td><td><a href="${stockDetailHref(s)}">${stockName(s)}</a></td>`
        + `<td>${industryName(s.industry)}</td><td>${s.close}</td><td>${gain}</td>`
        + `<td><span class="rs-score">${s.rs}</span></td></tr>`;
      if(showStructureRs)structureRows += `<article class="rs-structure-item" data-order="${idx}" data-structure="${structureStateRs}" data-structurematch="${structureMatch}" data-structurenear="${structureNear}" data-ind="${s.industry}">`
        + `<div class="rs-structure-head">`
        + `<div class="rs-structure-cell"><small>${t('col.rank','市值排名')}</small><b>#${s.rank}</b></div>`
        + `<div class="rs-structure-cell rs-structure-company"><small>${t('col.name','公司名稱')}</small><b><a href="${stockDetailHref(s)}"><span>${s.code}</span>${stockName(s)}</a></b></div>`
        + `<div class="rs-structure-cell rs-structure-industry"><small>${t('col.industry','產業')}</small><b>${s.industry}</b></div>`
        + `<div class="rs-structure-cell rs-structure-close"><small>${t('col.close','收盤價')}</small><b>${s.close}</b></div>`
        + `<div class="rs-structure-cell"><small>${LANG==='en'?`${j.period}-day gain`:`${j.period} 日漲幅`}</small><b>${gain}</b></div>`
        + `<div class="rs-structure-cell"><small>RS</small><b><span class="rs-score">${s.rs}</span></b></div></div>`
        + structurePanel(s) + `</article>`;
      cards += `<details class="scard" data-order="${idx}" data-structure="${structureStateRs}" data-structurematch="${structureMatch}" data-structurenear="${structureNear}" data-ind="${s.industry}"><summary><span class="sc-l"><a href="${stockDetailHref(s)}"><b>${s.code}</b> ${stockName(s)}</a></span>`
        + `<span class="sc-r"><span class="rs-score">${s.rs}</span></span></summary><div class="scard-body">`
        + kv(t('col.rank','市值排名'), s.rank) + kv(t('col.industry','產業'), industryName(s.industry))
        + kv(t('col.close','收盤價'), s.close) + kv(LANG==='en'?`${j.period}-day gain`:`${j.period} 日漲幅`, gain)
        + kv('RS', s.rs) + (showStructureRs?structurePanel(s):'') + `</div></details>`;
    }
    const head = `<table><thead><tr><th>${t('col.rank','市值排名')}</th><th>${t('col.code','代號')}</th>`
      + `<th>${t('col.name','公司名稱')}</th><th>${t('col.industry','產業')}</th><th>${t('col.close','收盤價')}</th>`
      + `<th>${LANG==='en'?`${j.period}-day gain`:`${j.period} 日漲幅`}</th><th>RS</th></tr></thead><tbody>`;
    const desktopRs = showStructureRs
      ? `<div class="res-wide rs-structure-list">${structureRows}</div>`
      : `<div class="res-wide">${head}${rows}</tbody></table></div>`;
    $('#proRsResult').innerHTML = indFilter(j.results, 'proRsResult', false, false, showStructureRs)
      + desktopRs + `<div class="res-cards">${cards}</div>`;
    if(showStructureRs)setupStructureCharts($('#proRsResult'));
  });
}

/* ---- CAN SLIM：伺服器回傳全部通過（5/5）與只差一項（4/5）的股票 ---- */
let CANSLIM_DATA = null, CANSLIM_VIEW = 'pass';
function runCanslim(force){
  $('#canslimResult').innerHTML = '';
  runJob('/api/canslim', {force: !!force}, $('#canslimBtn'), $('#canslimStatus'), j => {
    CANSLIM_DATA = j; renderCanslim();
  });
}
function canslimNum(v, suffix){
  return (v === null || v === undefined) ? '—' : `${v > 0 && suffix === '%' ? '+' : ''}${v}${suffix||''}`;
}
function canslimExit(s){
  const en = LANG === 'en', out = [];
  if (s.exit_trail) out.push(en ? `Down ${s.drawdown}% from 20-day high` : `距 20 日高點 ${s.drawdown}%`);
  if (s.exit_ma) out.push(en ? '8MA below 20MA' : '8MA 在 20MA 之下');
  return out.length
    ? `<span class="cs-exit warn">${en ? 'Exit signal: ' : '出場訊號：'}${out.join(en ? '; ' : '、')}</span>`
    : `<span class="cs-exit">${en ? 'No exit signal' : '未觸發出場'}</span>`;
}
/* 入場／出場紀錄：最近三次入場，新的在上；尚未出場顯示「持有中」。 */
function canslimSignals(s){
  const en = LANG === 'en', list = s.signals || [];
  if (!list.length) return `<div class="cs-sig-empty">${en ? 'No entry in the available history' : '近期無符合條件的入場日'}</div>`;
  const pct = v => (v === null || v === undefined) ? '' : `<em class="${v >= 0 ? 'up' : 'down'}">${v > 0 ? '+' : ''}${v}%</em>`;
  const why = r => r === 'trail' ? (en ? 'trailing stop' : '高點回落') : (en ? '8MA<20MA' : '8MA 跌破 20MA');
  return `<ol class="cs-sig">` + list.map(t => `<li><span class="cs-sig-in">${en ? 'In' : '入'} ${t.entry}</span>`
    + (t.exit ? `<span class="cs-sig-out">${en ? 'Out' : '出'} ${t.exit}<small>${why(t.exit_reason)}</small></span>`
              : `<span class="cs-sig-hold">${en ? 'Holding' : '持有中'}</span>`)
    + pct(t.ret) + `</li>`).join('') + `</ol>`;
}
function renderCanslim(){
  const j = CANSLIM_DATA; if (!j) return;
  const en = LANG === 'en', m = j.market || {}, rules = j.rules || {};
  const pass = j.results.filter(r => r.passed === 5), near = j.results.filter(r => r.passed === 4);
  const list = CANSLIM_VIEW === 'near' ? near : pass;
  let st = en
    ? `Checked ${j.universe} stocks: <span class="count">${pass.length}</span> pass all five stock rules, <span class="count">${near.length}</span> miss one.`
    : `檢查市值前 ${j.universe} 大：<span class="count">${pass.length}</span> 檔個股條件全部通過，<span class="count">${near.length}</span> 檔只差一項。`;
  st += dataDateNote(j);
  if ((j.rev_months || 0) < 3) st += `<div class="status" style="margin-top:4px;color:#888;font-size:12px">${en
    ? `Revenue growth currently averages the ${j.rev_months || 0} month(s) collected so far; it becomes a full 3-month average as new monthly data arrives.`
    : `月營收年增目前用已累積的 ${j.rev_months || 0} 個月平均；之後每月公布新資料會自動補到 3 個月。`}</div>`;
  $('#canslimStatus').innerHTML = st;
  const mText = m.ok === null || m.ok === undefined
    ? (en ? 'TAIEX data unavailable' : '加權指數資料不足')
    : (en ? `TAIEX ${m.close} vs ${rules.m_ma}MA ${m.ma} (${m.gap > 0 ? '+' : ''}${m.gap}%), ${rules.l_days}-day TAIEX gain ${canslimNum(m.ret, '%')}`
          : `加權指數 ${m.close}，${rules.m_ma}MA ${m.ma}（${m.gap > 0 ? '+' : ''}${m.gap}%）；大盤 ${rules.l_days} 日漲幅 ${canslimNum(m.ret, '%')}`);
  const banner = m.ok
    ? `<div class="concl red"><b>M ✓</b> ${en ? 'Market filter passes. ' : '大盤濾網通過。'}${mText}</div>`
    : `<div class="concl gray"><b>M ✕</b> ${en ? 'Market filter fails: O\'Neil would hold off on new buys even if stocks pass. ' : '大盤濾網未通過：依歐尼爾原則，即使個股符合也先不進場。'}${mText}</div>`;
  const views = `<div class="cs-views">`
    + `<label class="opt" style="margin:0"><input type="radio" name="canslimView" value="pass" ${CANSLIM_VIEW==='pass'?'checked':''} onchange="CANSLIM_VIEW='pass';renderCanslim()"><span>${en ? `All passed (${pass.length})` : `全部通過（${pass.length}）`}</span></label>`
    + `<label class="opt" style="margin:0"><input type="radio" name="canslimView" value="near" ${CANSLIM_VIEW==='near'?'checked':''} onchange="CANSLIM_VIEW='near';renderCanslim()"><span>${en ? `Missing one (${near.length})` : `只差一項（${near.length}）`}</span></label>`
    + `<button class="opt" style="margin:0;cursor:pointer" onclick="runCanslim(true)">${en ? 'Recalculate' : '重新計算'}</button></div>`;
  if (!list.length){
    $('#canslimResult').innerHTML = banner + views + `<div class="concl gray">${en
      ? 'No stock matches this view right now.' : '目前沒有股票符合這個檢視。'}</div>`;
    return;
  }
  const cell = (ok, main, sub) => `<div class="cs-cell ${ok ? 'cs-ok' : 'cs-no'}"><b>${ok ? '✓' : '✕'} ${main}</b>${sub ? `<small>${sub}</small>` : ''}</div>`;
  const cells = s => {
    const c = s.checks || {};
    return {
      C: cell(c.C, canslimNum(s.q_yoy, '%'), s.q_label || ''),
      A: cell(c.A, `EPS ${canslimNum(s.y_cagr, '%')}`, `${en ? 'Rev' : '營收'} ${canslimNum(s.rev_avg, '%')}`),
      N: cell(c.N, canslimNum(s.from_high, '%'), en ? 'from high' : '距高點'),
      S: cell(c.S, s.avg_lots === null || s.avg_lots === undefined ? '—' : Number(s.avg_lots).toLocaleString(), en ? 'lots/day' : '張／日'),
      L: cell(c.L, canslimNum(s.ret, '%'), s.rs ? `RS ${s.rs}` : ''),
    };
  };
  const miss = s => (s.missing && s.missing.length) ? `<span class="cs-miss">${en ? 'Missing' : '缺'} ${s.missing.join('')}</span>` : '';
  const labels = en
    ? {C:'Quarterly EPS YoY', A:'3Y EPS CAGR · revenue', N:'From 240-day high', S:'20-day avg volume', L:'120-day gain'}
    : {C:'單季 EPS 年增', A:'EPS 三年複合・營收', N:'距 240 日高點', S:'20 日均量', L:'120 日漲幅'};
  let rows = '', cards = '';
  const chartBtn = i => `<button type="button" class="cs-chart-btn" data-cs-chart="${i}" aria-expanded="false">${en ? 'Chart' : '走勢'}</button>`;
  for (const [i, s] of list.entries()){
    const c = cells(s);
    const stock = `<div class="cs-stock"><b><a href="/stock?code=${encodeURIComponent(s.code)}">${s.code} ${stockName(s)}</a></b><small>#${s.rank} · ${industryName(s.industry)}</small>${miss(s)}${(s.chart||[]).length > 1 ? chartBtn(i) : ''}</div>`;
    rows += `<tr data-ind="${s.industry}" data-cs-row="${i}"><td>${stock}</td><td>${s.close}</td>`
      + `<td>${c.C}</td><td>${c.A}</td><td>${c.N}</td><td>${c.S}</td><td>${c.L}</td><td class="cs-exit-col">${canslimExit(s)}${canslimSignals(s)}</td></tr>`;
    cards += `<details class="scard" data-ind="${s.industry}" data-cs-card="${i}"><summary><span class="sc-l"><a href="/stock?code=${encodeURIComponent(s.code)}"><b>${s.code}</b> ${stockName(s)}</a>${miss(s)}</span>`
      + `<span class="sc-r">${s.passed}/5</span></summary><div class="scard-body">`
      + `<div class="cs-card-meta">#${s.rank} · ${industryName(s.industry)} · ${t('col.close','收盤價')} ${s.close}</div>`
      + `<div class="stock-chart cs-chart" data-cs-chart-box="${i}"></div>`
      + `<div class="cs-card-rows">`
      + ['C','A','N','S','L'].map(k => `<div class="cs-row"><i>${k}</i><span class="cs-label">${labels[k]}</span>${c[k]}</div>`).join('')
      + `<div class="cs-exit-row"><span class="cs-label">${en ? 'Exit check' : '出場檢查'}</span>${canslimExit(s)}</div>`
      + `<div class="cs-exit-row"><span class="cs-label">${en ? 'Recent entries (latest 3)' : '入場紀錄（最近三次）'}</span>${canslimSignals(s)}</div>`
      + `</div><a href="/stock?code=${encodeURIComponent(s.code)}" style="grid-column:1/-1;font-size:12px;color:var(--caramel-2);font-weight:700">${en ? 'Open stock page →' : '看個股頁 →'}</a></div></details>`;
  }
  const head = `<table><thead><tr><th>${en ? 'Stock' : '股票'}</th><th>${t('col.close','收盤價')}</th>`
    + `<th title="${labels.C}">C</th><th title="${labels.A}">A</th><th title="${labels.N}">N</th><th title="${labels.S}">S</th><th title="${labels.L}">L</th><th>${en ? 'Exit check · entries' : '出場檢查・入場紀錄'}</th></tr></thead><tbody>`;
  $('#canslimResult').innerHTML = banner + views
    + `<div class="res-wide">${head}${rows}</tbody></table></div><div class="res-cards">${cards}</div>`
    + `<div style="font-size:12px;color:#999;line-height:1.7;margin-top:10px">${en
      ? 'Entries: days when N (within 10% of the 240-day high), L (120-day gain beats TAIEX) and M (TAIEX above 60MA) all held with no exit signal; exits are a 6% drop from the 20-day high or 8MA crossing below 20MA. C, A and S have no daily history, so the latest values are used. For reference only.<br>'+'C uses the latest quarter each company has filed (single quarter = cumulative minus prior cumulative, from MOPS, or FinMind when MOPS is unreachable). A compares the latest full-year EPS with three years earlier; a non-positive base year cannot produce a growth rate. RS is a 1–99 percentile of 120-day gains among the top 300, shown for reference only. This is a rule check, not a buy list or a forecast.'
      : '入場紀錄：每日回推 N（距 240 日高點 10% 內）、L（120 日漲幅勝過大盤）、M（加權指數站上 60MA）同時成立且未觸發出場條件的日子；出場為距 20 日高點回落 6% 或 8MA 跌破 20MA。C、A、S 沒有逐日歷史，沿用最新一期，僅供參考。<br>'+'C 採各公司已申報的最新一季（單季＝本季累計減上季累計，資料來源 MOPS，無法連線時改用 FinMind）；A 比較最近完整年度與三年前的 EPS，基期為負或零無法算成長率。RS 是前 300 大 120 日漲幅的 1～99 百分位，僅供參考。這是條件檢查，不是買進清單，也不預測未來。'}</div>`;
  canslimWireCharts(list);
}
/* 走勢圖：桌機按「走勢」在該列下方展開；手機打開卡片時才畫，避免一次畫幾十張。 */
function canslimDrawChart(box, rows){
  if(!box || box.dataset.drawn === '1' || !rows || rows.length < 2) return;
  box.dataset.drawn = '1';
  box.innerHTML = stockChart(rows);
  initStockChartHover(box.querySelector('.stock-detail-price-chart'), rows);
}
function canslimWireCharts(list){
  const root = $('#canslimResult'); if(!root) return;
  root.querySelectorAll('[data-cs-chart]').forEach(btn => btn.onclick = () => {
    const i = Number(btn.dataset.csChart), tr = root.querySelector(`tr[data-cs-row="${i}"]`);
    const next = tr && tr.nextElementSibling;
    if(next && next.classList.contains('cs-chart-row')){
      next.remove(); btn.setAttribute('aria-expanded','false'); btn.classList.remove('on'); return;
    }
    const row = document.createElement('tr');
    row.className = 'cs-chart-row';
    row.innerHTML = `<td colspan="8"><div class="stock-chart cs-chart"></div></td>`;
    tr.after(row);
    canslimDrawChart(row.querySelector('.cs-chart'), list[i].chart);
    btn.setAttribute('aria-expanded','true'); btn.classList.add('on');
  });
  root.querySelectorAll('details[data-cs-card]').forEach(d => d.addEventListener('toggle', () => {
    if(d.open) canslimDrawChart(d.querySelector('[data-cs-chart-box]'), list[Number(d.dataset.csCard)].chart);
  }));
}

/* ---- 選單四：年化投報率計算機（TWR）---- */
let twBuilt = false;
const TW_KEY = 'twr_data';
function twSave(){
  const d = {year: $('#twYear').value, start: $('#twStart').value, cf:[], ev:[]};
  for (let i=0;i<12;i++){ d.cf[i] = $('#cf'+i).value; d.ev[i] = $('#ev'+i).value; }
  try { localStorage.setItem(TW_KEY, JSON.stringify(d)); } catch(e){}
  const el = $('#twSaved'); el.textContent = '✓ 已自動儲存於本裝置';
  clearTimeout(window._twt); window._twt = setTimeout(()=>{ el.textContent=''; }, 2000);
}
function buildTwTable(){
  if (twBuilt) return;
  const months = LANG==='en'?['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']:['1月','2月','3月','4月','5月','6月','7月','8月','9月','10月','11月','12月'];
  const t = $('#twTable');
  for (let i=0;i<12;i++){
    const tr = document.createElement('tr');
    tr.innerHTML = `<td style="text-align:left">${months[i]}</td>
      <td><input id="cf${i}" type="number" step="0.01" placeholder="0"
        style="width:100px;padding:6px;border:1px solid #ddd;border-radius:var(--radius-inner)"></td>
      <td><input id="ev${i}" type="number" step="0.01" placeholder="${LANG==='en'?'Blank':'留白'}"
        style="width:110px;padding:6px;border:1px solid #ddd;border-radius:var(--radius-inner)"></td>
      <td id="mr${i}" style="text-align:right">—</td>
      <td id="cr${i}" style="text-align:right">—</td>`;
    t.appendChild(tr);
  }
  twBuilt = true;
  // 讀回本裝置先前存的資料
  try {
    const d = JSON.parse(localStorage.getItem(TW_KEY) || 'null');
    if (d){
      if (d.year) $('#twYear').value = d.year;
      if (d.start) $('#twStart').value = d.start;
      for (let i=0;i<12;i++){
        if (d.cf && d.cf[i] != null) $('#cf'+i).value = d.cf[i];
        if (d.ev && d.ev[i] != null) $('#ev'+i).value = d.ev[i];
      }
    }
  } catch(e){}
  // 綁定自動儲存（任一欄位變動即存）
  ['twYear','twStart'].forEach(id => $('#'+id).addEventListener('input', twSave));
  for (let i=0;i<12;i++){
    $('#cf'+i).addEventListener('input', twSave);
    $('#ev'+i).addEventListener('input', twSave);
  }
  $('#twClear').onclick = () => {
    if (!confirm('確定清空所有已輸入的資料？此動作無法復原。')) return;
    try { localStorage.removeItem(TW_KEY); } catch(e){}
    $('#twYear').value = '2026'; $('#twStart').value = '';
    for (let i=0;i<12;i++){ $('#cf'+i).value=''; $('#ev'+i).value='';
      $('#mr'+i).textContent='—'; $('#cr'+i).textContent='—'; }
    $('#twResult').innerHTML=''; $('#statusTw').textContent=''; $('#twSaved').textContent='已清空';
  };
}
function refreshTwLanguage(){
  if(!twBuilt)return;
  const months=LANG==='en'?['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']:['1月','2月','3月','4月','5月','6月','7月','8月','9月','10月','11月','12月'];
  for(let i=0;i<12;i++){
    const row=$('#cf'+i)?.closest('tr');if(row)row.cells[0].textContent=months[i];
    const ev=$('#ev'+i);if(ev)ev.placeholder=LANG==='en'?'Blank':'留白';
  }
}

$('#twCalc') && ($('#twCalc').onclick = () => {
  const start = parseFloat($('#twStart').value);
  if (!start || start <= 0){ $('#statusTw').textContent = '請先填入期初總資產'; return; }
  let bv = start, prod = 1, filled = 0, lastCum = 0;
  for (let i=0;i<12;i++){
    const evEl = $('#ev'+i), cfEl = $('#cf'+i);
    $('#mr'+i).textContent = '—'; $('#cr'+i).textContent = '—';
    const ev = parseFloat(evEl.value);
    if (isNaN(ev)) continue;                 // 該月留白 → 跳過
    const cf = parseFloat(cfEl.value) || 0;
    if (bv <= 0){ $('#statusTw').textContent = '第 '+(i+1)+' 月的期初資產為 0，無法計算'; return; }
    const r = (ev - cf) / bv - 1;            // TWR 子區間報酬（外部現金流已扣除）
    prod *= (1 + r);
    filled++; lastCum = prod - 1; bv = ev;
    $('#mr'+i).innerHTML = fmtPct(+(r*100).toFixed(2));
    $('#cr'+i).innerHTML = fmtPct(+((prod-1)*100).toFixed(2));
  }
  if (filled === 0){ $('#statusTw').textContent = '請至少填入一個月的「月底總資產」'; return; }
  const cum = lastCum;
  const annual = Math.pow(1+cum, 12/filled) - 1;   // 年化（推估）
  $('#statusTw').textContent = `已統計 ${filled} 個月`;
  $('#twResult').innerHTML = `
    <div class="card">
      <div class="baro-row"><span>累積報酬率（TWR，已填 ${filled} 個月）</span>
        <b style="font-size:20px">${fmtPct(+(cum*100).toFixed(2))}</b></div>
      <div class="baro-row"><span>年化報酬率${filled<12?'（依已填月份推估）':''}</span>
        <b style="font-size:24px;color:var(--primary)">${fmtPct(+(annual*100).toFixed(2))}</b></div>
      <div style="font-size:12px;color:#888;margin-top:8px;line-height:1.7">
        計算方式：每月報酬 =（月底總資產 − 當月淨存入）÷ 上月底總資產 − 1，
        各月報酬以連乘串接即為 TWR，存入/提出不影響報酬率。
        ${filled<12?'未滿一年的年化為推估值，僅供參考。':''}
      </div>
    </div>`;
});

/* ---- 挑戰大盤：大盤近兩年每月漲跌與年度報酬 ---- */
$('#twMarket') && ($('#twMarket').onclick = async () => {
  $('#twMarket').disabled = true;
  $('#statusMkt').textContent = '取得大盤資料中...';
  $('#mktResult').innerHTML = '';
  try {
    const j = await (await fetch('/api/market-years')).json();
    if (!j.ok){ $('#statusMkt').textContent = '錯誤：' + (j.error||'無法取得'); $('#twMarket').disabled=false; return; }
    $('#statusMkt').textContent = '';
    const mNames = LANG==='en'?['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']:['1月','2月','3月','4月','5月','6月','7月','8月','9月','10月','11月','12月'];
    let html = '';
    for (const yr of j.years){
      const cpiLabel = LANG === 'en' ? 'CPI' : '當年度 CPI';
      const returnLabel = LANG === 'en' ? 'TAIEX return' : '大盤年度報酬';
      const cpiPeriod = yr.cpi_period
        ? (yr.cpi_full_year ? '' : (LANG === 'en' ? ` (through ${yr.cpi_period})` : `（截至 ${yr.cpi_period.slice(5)} 月）`))
        : '';
      html += `<div class="card" style="margin-top:12px">
        <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:14px;flex-wrap:wrap">
          <b style="font-size:16px">${yr.year}${LANG === 'en' ? '' : ' 年'}</b>
          <div style="display:flex;gap:16px;flex-wrap:wrap;text-align:right">
            <span>${returnLabel} <b style="font-size:20px">${fmtPct(yr.annual)}</b></span>
            <span>${cpiLabel}${cpiPeriod} <b style="font-size:20px">${yr.cpi==null?'—':fmtPct(yr.cpi)}</b></span>
          </div>
        </div>
        <table style="margin-top:8px;font-size:13px"><tr><th>${LANG==='en'?'Month':'月份'}</th><th>${LANG==='en'?'Monthly return':'月漲跌幅'}</th></tr>`;
      for (const m of yr.months)
        html += `<tr><td style="text-align:left">${mNames[m.m-1]}</td><td style="text-align:right">${m.r==null?'—':fmtPct(m.r)}</td></tr>`;
      html += `</table></div>`;
    }
    $('#mktResult').innerHTML = html;
  } catch(e){ $('#statusMkt').textContent = '連線失敗'; }
  $('#twMarket').disabled = false;
});

/* ---- 共用股票清單（均線扣抵的股票選擇器會用到） ---- */
let alStocksLoaded = false;
let alStockList = [];
async function loadAlertStocks(){
  if (alStocksLoaded) return;
  try {
    alStockList = await (await fetch('/api/stocklist')).json();
    rememberStocks(alStockList);
    alStocksLoaded = true;
  } catch(e){}
}

/* ========== 我的自選股：風控管理 ==========
   ⚠️ 自選股只存 localStorage（純代號），沒有帳號、不上傳。
      換裝置就沒了 —— 這是「免註冊」的代價，介面上要老實講。 */
const RK_KEY = 'tw_watch';
const RK_POS_KEY = 'tw_risk_positions';
let rkList = [], rkStocks = [], rkSugIdx = -1, rkPositions = {};

function rkLoad(){
  try { rkList = JSON.parse(localStorage.getItem(RK_KEY) || '[]').slice(0, 5); }
  catch(e){ rkList = []; }
  try { rkPositions = JSON.parse(localStorage.getItem(RK_POS_KEY) || '{}') || {}; }
  catch(e){ rkPositions = {}; }
}
function rkSave(){
  try { localStorage.setItem(RK_KEY, JSON.stringify(rkList)); } catch(e){}
}
function rkPosSave(){
  try { localStorage.setItem(RK_POS_KEY, JSON.stringify(rkPositions)); } catch(e){}
}
function rkName(code){
  const s = rkStocks.find(x => x.code === code);
  return s ? s.name : '';
}
function rkRender(){
  const box = $('#rkList');
  if (!box) return;
  box.innerHTML = rkList.length ? rkList.map(c =>
      '<span class="rk-chip"><b>' + c + '</b>' + rkName(c)
      + '<span class="x" onclick="rkDel(\'' + c + '\')">✕</span></span>').join('')
    : '<span style="font-size:13.5px;color:var(--mocha)">'
      + t('risk.empty', '還沒有自選股，用上面的搜尋框加入。') + '</span>';
  rkFetch();
}
function rkDel(code){
  rkList = rkList.filter(c => c !== code);
  delete rkPositions[code];
  rkSave(); rkPosSave(); rkRender();
}
function rkAdd(code){
  if (rkList.includes(code)) return;
  if (rkList.length >= 10){ alert(t('risk.max', '已達 10 檔上限，請先移除一檔。')); return; }
  rkList.push(code); rkSave(); rkRender();
}
function rkTrendTxt(v){
  return {strong_bull: t('risk.t1','強勢多頭'), bull: t('risk.t2','偏多'),
          mixed: t('risk.t3','交錯'), bear: t('risk.t4','偏空'),
          strong_bear: t('risk.t5','強勢空頭')}[v] || '—';
}
function rkSetEntry(code, value){
  const entry = Number(value);
  if (!(entry > 0)) delete rkPositions[code];
  else {
    const row = (window._rkRows || []).find(function(r){ return r.code === code; }) || {};
    rkPositions[code] = {entry:entry, started:row.price_date || '',
                         peak:Math.max(entry, Number(row.close) || entry), stop:null};
  }
  rkPosSave(); rkFetch();
}
function rkStopData(r){
  const p = rkPositions[r.code];
  if (!p || !(p.entry > 0) || !(r.atr > 0) || !(r.close > 0)) return null;
  let peak = Math.max(Number(p.peak) || 0, Number(p.entry), Number(r.close));
  (r.highs || []).forEach(function(h){
    if ((!p.started || h.date > p.started) && Number(h.high) > peak) peak = Number(h.high);
  });
  const initial = Math.max(0, Number(p.entry) - 2 * Number(r.atr));
  const candidate = Math.max(0, peak - 2 * Number(r.atr));
  const trailing = Math.max(initial, candidate, Number(p.stop) || 0);
  const distance = (Number(r.close) - trailing) / Number(r.close) * 100;
  p.peak = peak; p.stop = trailing;
  const level = Number(r.close) <= trailing ? 'broken' : distance <= 5 ? 'near' : 'safe';
  return {initial:initial, trailing:trailing, distance:distance, peak:peak, level:level};
}
function rkStopHtml(r){
  const p = rkPositions[r.code] || {};
  const d = rkStopData(r);
  const money = v => (v === null || v === undefined) ? '—' : Number(v).toFixed(2);
  const level = d ? {safe:t('risk.safe','🟢 安全'), near:t('risk.near','🟡 接近停損'),
                     broken:t('risk.broken','🔴 已跌破停損')}[d.level] : '—';
  const distance = d ? (d.distance >= 0 ? '+' : '') + d.distance.toFixed(1) + '%' : '—';
  return '<div class="rk-stop"><div class="rk-stop-in"><label>'
    + t('risk.entry','進場價') + '</label><input id="rkEntry-' + r.code + '" type="number" min="0" step="0.01" value="'
    + (p.entry || '') + '" placeholder="' + t('risk.entryPh','輸入實際進場價')
    + '" onchange="rkSetEntry(\'' + r.code + '\',this.value)"><button type="button" class="rk-entry-save" onclick="rkSetEntry(\''
    + r.code + '\',document.getElementById(\'rkEntry-' + r.code + '\').value)">'
    + t('risk.apply','套用') + '</button></div>'
    + '<div class="rk-stop-grid">'
    + '<div class="rk-stop-row">' + t('risk.initialStop','建議初始停損') + '<b>' + (d ? money(d.initial) : '—') + '</b></div>'
    + '<div class="rk-stop-row">' + t('risk.trailingStop','目前移動停損價') + '<b>' + (d ? money(d.trailing) : '—') + '</b></div>'
    + '<div class="rk-stop-row">' + t('risk.stopDistance','距離停損還有') + '<b>' + distance + '</b></div>'
    + '<div class="rk-stop-row status">' + t('risk.riskLevel','目前風險等級') + '<b>' + level + '</b></div>'
    + '</div><div class="rk-stop-note">' + (d ? (LANG==='en' ? 'Tracked high: ' : '追蹤最高價：') + money(d.peak) + '。' : t('risk.needEntry','輸入進場價後開始追蹤停損。'))
    + ' ' + t('risk.stopHelp','初始停損＝進場價 − 2 × ATR；移動停損依設定後最高價更新且只升不降，距離 5% 內為黃燈。')
    + '</div></div>';
}
function rkAnalysisHtml(r){
  const n=v=>(v===null||v===undefined)?'—':v;
  return '<details class="rk-analysis"><summary>'
    + t('risk.analysis','個股分析：RS 與飆股結構') + '</summary><div class="rk-analysis-body">'
    + '<div class="rk-rs-grid"><div class="rk-rs"><small>20 日 RS</small><b>' + n(r.rs20)
    + '</b></div><div class="rk-rs"><small>60 日 RS</small><b>' + n(r.rs60)
    + '</b></div><div class="rk-rs"><small>120 日 RS</small><b>' + n(r.rs120)
    + '</b></div></div><div class="rk-rs-note">'
    + t('risk.rsNote','RS 為相同期間內，目前市值前 300 大股票的 1～99 百分位排名。')
    + '</div>' + structurePanel(r) + '</div></details>';
}
async function rkFetch(){
  const box = $('#rkResult');
  if (!box) return;
  if (!rkList.length){ box.innerHTML = ''; return; }
  box.innerHTML = '<div class="status">' + t('risk.loading','計算中…') + '</div>';
  try {
    const j = await (await fetch('/api/watchlist?codes=' + rkList.join(','))).json();
    if (!j.ok || !j.rows || !j.rows.length){
      box.innerHTML = '<div class="status">' + t('risk.fail','算不出來，請稍後再試。') + '</div>';
      return;
    }
    window._rkRows = j.rows;
    box.innerHTML = j.rows.map(r => {
      const n = v => (v === null || v === undefined) ? '—' : v;
      return '<div class="rk-card"><div class="rk-h"><b>' + r.code + '</b><span>'
        + stockName(r) + '</span><small>' + industryName(r.industry || '') + '　'
        + (r.close != null ? r.close : '') + '</small></div><div class="rk-g">'
        + '<div class="rk-i"><div class="k">' + t('risk.k1','近半年波動率（年化）')
        + '</div><div class="v">' + n(r.vol) + (r.vol != null ? '%' : '')
        + '</div><div class="n">' + t('risk.n1','越高代表震盪越劇烈，部位要更小') + '</div></div>'
        + '<div class="rk-i"><div class="k">' + t('risk.k5','ATR（14 日）')
        + '</div><div class="v">' + n(r.atr) + (r.atr != null ? (LANG==='en' ? ' TWD' : ' 元') : '')
        + (r.atr_pct != null ? ' <small>（' + r.atr_pct + '%）</small>' : '')
        + '</div><div class="n">' + t('risk.n5','每日典型真實波幅，可估停損距離與部位大小') + '</div></div>'
        + '<div class="rk-i"><div class="k">' + t('risk.k2','均線趨勢')
        + '</div><div class="v">' + rkTrendTxt(r.trend)
        + '</div><div class="n">' + t('risk.n2','5/10/20/60 日均線的排列') + '</div></div>'
        + '<div class="rk-i"><div class="k">' + t('risk.k3','換手率（20 日均）')
        + '</div><div class="v">' + n(r.turnover) + (r.turnover != null ? '%' : '')
        + '</div><div class="n">' + t('risk.n3','籌碼流動速度，過高常伴隨劇烈波動') + '</div></div>'
        + '<div class="rk-i"><div class="k">' + t('risk.k4','Beta（對大盤）')
        + '</div><div class="v">' + n(r.beta)
        + '</div><div class="n">' + t('risk.n4','1 代表跟大盤同步，>1 放大、<1 抗跌') + '</div></div>'
        + '</div>' + rkStopHtml(r) + rkAnalysisHtml(r) + '</div>';
    }).join('');
    setupStructureCharts(box);
    rkPosSave();
  } catch(e){
    box.innerHTML = '<div class="status">' + t('risk.fail','算不出來，請稍後再試。') + '</div>';
  }
}
async function rkInit(){
  if (!$('#rkSearch')) return;
  rkLoad();
  if (!rkStocks.length){
    try { rkStocks = await (await fetch('/api/stocklist')).json(); rememberStocks(rkStocks); } catch(e){ rkStocks = []; }
  }
  rkRender();
}
function rkHits(){
  const kw = ($('#rkSearch').value || '').trim().toLowerCase();
  if (!kw) return [];
  return rkStocks.filter(s => stockMatches(s, kw)).slice(0, 30);
}
function rkDrawSug(){
  const box = $('#rkSuggest'), hit = rkHits();
  if (!hit.length){ box.classList.remove('show'); rkSugIdx = -1; return; }
  box.innerHTML = hit.map((s, i) =>
    '<div class="' + (i === rkSugIdx ? 'on' : '') + '" onclick="rkPick(\'' + s.code
    + '\')"><b>' + s.code + '</b>' + stockName(s) + '</div>').join('');
  box.classList.add('show');
}
if ($('#rkSearch')){
  $('#rkSearch').addEventListener('input', () => { rkSugIdx = -1; rkDrawSug(); });
  /* Enter 直接加入：優先用鍵盤選到的，其次第一筆。
     ⚠️ 沒有這段的話，打完整代號按 Enter 會完全沒反應 —— 很容易以為壞了。 */
  $('#rkSearch').addEventListener('keydown', e => {
    const hit = rkHits();
    if (e.key === 'ArrowDown' && hit.length){
      e.preventDefault(); rkSugIdx = Math.min(rkSugIdx + 1, hit.length - 1); rkDrawSug();
    } else if (e.key === 'ArrowUp' && hit.length){
      e.preventDefault(); rkSugIdx = Math.max(rkSugIdx - 1, 0); rkDrawSug();
    } else if (e.key === 'Enter'){
      e.preventDefault();
      if (hit.length) rkPick(hit[rkSugIdx >= 0 ? rkSugIdx : 0].code);
    } else if (e.key === 'Escape'){
      $('#rkSuggest').classList.remove('show'); rkSugIdx = -1;
    }
  });
}
if ($('#rkAddBtn')){
  $('#rkAddBtn').onclick = () => {
    const hit = rkHits();
    if (!hit.length){
      alert(t('risk.nohit', '找不到符合的股票，請確認代號或名稱。')); return;
    }
    rkPick(hit[rkSugIdx >= 0 ? rkSugIdx : 0].code);
  };
}
function rkPick(code){
  rkAdd(code);
  $('#rkSearch').value = '';
  $('#rkSuggest').classList.remove('show');
  rkSugIdx = -1;
}
document.addEventListener('click', e => {
  const p = $('#rkSearch') && $('#rkSearch').parentElement;
  if (p && !p.contains(e.target) && $('#rkSuggest')) $('#rkSuggest').classList.remove('show');
});

/* ================= 均線扣抵法（/deduction）=================
   ⚠️ 扣抵是移動平均的算術性質，不是預測。畫面上每一處都要維持這個說法，
      否則使用者會把「天數」當成「保證還有幾天」。 */
let dedCode = '', dedName = '';
function dedKind(){
  const el = document.querySelector('input[name=dedKind]:checked');
  return el ? el.value : 'index';
}
function dedToggle(){
  const stock = dedKind() === 'stock';
  $('#dedPickBox').style.display = stock ? '' : 'none';
  if (!stock){ dedCode = ''; dedName = ''; $('#dedPicked').style.display = 'none'; }
}
function dedRenderSug(items){
  const box = $('#dedSuggest');
  if (!items.length){
    box.innerHTML = '<div class="empty">'
      + t('alert.notFound','找不到符合的股票（僅限市值前300大）') + '</div>';
    box.classList.add('show'); return;
  }
  box.innerHTML = items.map(x =>
    '<div onclick="dedPick(\'' + x.code + '\',\'' + x.name + '\')">'
    + '<b>' + x.code + '</b>' + stockName(x) + '</div>').join('');
  box.classList.add('show');
}
async function dedSearch(){
  /* ⚠️ 函式名是 loadAlertStocks（不是 loadAlStocks）。
        叫錯只會在**使用者實際打字時**丟 ReferenceError ——
        node --check 與逐頁執行都抓不到，因為那時 oninput 還沒被觸發。
        2026-08-07 就是這樣讓「個股輸入代號沒反應」上線的。 */
  await loadAlertStocks();
  const kw = $('#dedSearch').value.trim().toLowerCase();
  if (!kw){ $('#dedSuggest').classList.remove('show'); return; }
  dedRenderSug(alStockList.filter(x =>
    x.code.indexOf(kw) === 0 || stockMatches(x, kw)).slice(0, 30));
}
function dedPick(code, name){
  dedCode = code; dedName = name;
  $('#dedSearch').value = '';
  $('#dedSuggest').classList.remove('show');
  const p = $('#dedPicked');
  p.innerHTML = '<span>' + t('alert.picked','已選擇') + '：<b>' + code + ' ' + name
    + '</b></span><span class="clr" onclick="dedClear()">'
    + t('alert.repick','重新選擇 ✕') + '</span>';
  p.style.display = 'flex';
}
function dedClear(){
  dedCode = ''; dedName = '';
  $('#dedPicked').style.display = 'none';
  $('#dedSearch').value = '';
}
function dedDays(o, maxDays){
  /* ⚠️ 三種結果要用三種說法，不能混在一起：
       ① 期間內追不上 → 「超過 N 個交易日」（不是空白、也不是 0）
       ② 已經到位     → 「已扣抵」（顯示 0 會讓人以為還有一天可以整理）
       ③ 其餘         → 天數 */
  if (o.days == null) return '<span class="ded-over">' + t('ded.over','超過 ')
    + maxDays + t('ded.sessions',' 個交易日') + '</span>';
  if (o.days === 0) return '<b class="ded-done">' + t('ded.done','已扣抵') + '</b>';
  return '<b>' + o.days + '</b>' + t('ded.sessions',' 個交易日');
}
function dedCard(name, flat, maxDays, target){
  /* ⚠️ 閱讀順序＝結論先行。
       使用者要的是「還有幾天」，那就放最上面；
       「目前均線／明日扣抵 K 棒」是**解釋這個天數怎麼來的**，屬於明細，放後面。
       原本把明細放前面，等於逼每個人先讀完推導過程才看得到答案。 */
  const dir = (flat.side === 'below')
    ? t('ded.up','均線在價格下方，往上追')
    : t('ded.down','均線在價格上方，往下貼近');
  const flatLabel = LANG === 'en'
    ? 'Flat (price stays at ' + target.toLocaleString() + ')'
    : '盤整（價格停在 ' + target.toLocaleString() + '）';
  return '<div class="card"><h2>' + name + '</h2>'
    + '<div class="ded-rows">'
    + '<div><span>' + flatLabel + '</span><span>'
    + dedDays(flat, maxDays) + '</span></div>'
    + '</div>'
    + '<div class="ded-note">' + dir + '　·　'
    + t('ded.gap','目前價位距離均線') + ' <b>'
    + (flat.gap_pct == null ? '—' : (flat.gap_pct > 0 ? '+' : '') + flat.gap_pct + '%') + '</b></div>'
    + '<div class="ded-grid">'
    + '<div class="ded-i"><div class="k">' + t('ded.now','目前均線') + '</div><div class="v">'
    + flat.ma.toLocaleString() + '</div></div>'
    + '<div class="ded-i"><div class="k">' + t('ded.dv','明日扣抵 K 棒') + '</div><div class="v">'
    + flat.deduct_next.toLocaleString() + '</div><div class="n">'
    + (flat.rising ? t('ded.rise','低於目標價 → 均線會往上')
                   : t('ded.fall','高於目標價 → 均線會往下')) + '</div></div>'
    + '</div></div>';
}

function dedBacktestHtml(b){
  if (!b || b.error) return '<div class="card"><h2>'
    + (LANG === 'en' ? '10-year TAIEX backtest' : '近十年加權指數歷史回測')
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
    + eventCell(e.half_break, e.followup_sessions) + '</td></tr>').join('');
  const completedBreaks = (b.events || []).filter(e => e.half_break && e.half_break.date).length;
  const month3 = b.horizons['3'] || {};
  const month12 = b.horizons['12'] || {};
  const method = LANG === 'en'
    ? 'Signal: after 20 straight sessions with TAIEX above the 60MA above the 120MA and at least 4% above the 120MA, record the first close entering the 120MA ±4% zone. Breakdown: three consecutive closes at least 5% below each day’s 120MA. A renewed 20-session bull confirmation can start another event. Observation window: months 3–12; periods beyond 12 months are excluded because their link to the original pullback becomes too weak.'
    : '訊號起點：加權指數連續 20 個交易日維持「指數 > 季線 > 半年線」，且至少高於半年線 4% 後，記錄第一次收盤進入半年線 ±4% 範圍。跌破定義：連續 3 個交易日收盤都低於當日半年線 5% 以上。重新連續 20 日確認多頭後可開始下一筆事件。觀察期間為第 3～12 個月；超過 12 個月後，與原始回檔的因果關聯已不足，因此不納入。';
  const reading = LANG === 'en'
    ? 'In this sample, the cumulative breakdown rate rises from ' + pct(month3.half_pct) + ' at month 3 to ' + pct(month12.half_pct) + ' at month 12. Later breakdowns are progressively counted; this does not prove that consolidation time itself causes a bear market.'
    : '從第 3～12 個月可見，歷史累積跌破比例由 ' + pct(month3.half_pct) + ' 上升至 ' + pct(month12.half_pct) + '。這表示較晚發生的轉空也被逐步計入，不代表盤整時間本身造成空頭。';
  return '<div class="card"><h2>'
    + (LANG === 'en' ? '10-year TAIEX backtest' : '近十年加權指數歷史回測') + '</h2>'
    + '<div class="ded-backtest-method"><b>' + (LANG === 'en' ? 'Backtest conditions' : '回測條件')
    + '</b><br>' + method + '</div>'
    + '<div class="ded-backtest-kpis"><div class="ded-backtest-kpi">'
    + (LANG === 'en' ? 'Signals' : '樣本事件') + '<b>' + b.event_count + '</b></div>'
    + '<div class="ded-backtest-kpi">' + (LANG === 'en' ? 'Observed breakdowns' : '已觀察到跌破')
    + '<b>' + completedBreaks + '</b></div><div class="ded-backtest-kpi">'
    + (LANG === 'en' ? '12-month breakdown rate' : '12 個月累積跌破機率')
    + '<b>' + pct(month12.half_pct) + '</b></div></div>'
    + '<h3 class="ded-backtest-section-title">' + (LANG === 'en' ? 'First-pullback and first-break dates' : '首次回檔與首次跌破時間') + '</h3>'
    + '<div style="overflow-x:auto"><table class="ded-backtest-table"><thead><tr><th>'
    + (LANG === 'en' ? 'First pullback into ±4%' : '首次回檔進入 ±4%') + '</th><th>'
    + (LANG === 'en' ? 'Half-year MA breakdown' : '跌破半年線')
    + '</th></tr></thead><tbody>' + rows + '</tbody></table></div>'
    + '<h3 class="ded-backtest-section-title">' + (LANG === 'en' ? 'Cumulative breakdown rate over time' : '時間推移與累積跌破機率') + '</h3>'
    + '<div class="ded-backtest-reading">' + reading + '</div>'
    + '<div style="overflow-x:auto"><table class="ded-backtest-table"><thead><tr><th>'
    + (LANG === 'en' ? 'Window' : '觀察期間') + '</th><th>' + (LANG === 'en' ? 'Breaks / sample' : '跌破／樣本')
    + '</th><th>' + (LANG === 'en' ? 'Cumulative rate' : '累積機率') + '</th></tr></thead><tbody>'
    + horizonRows + '</tbody></table></div>'
    + '<div class="ded-backtest-method">' + (LANG === 'en' ? 'Median observed breakdown time: ' : '已發生跌破的中位時間：')
    + '<b>' + med(b.half_median_months) + '</b><br>'
    + (LANG === 'en' ? 'Data through ' : '資料截至 ') + b.as_of + '</div></div>';
}

async function runDeduct(){
  const btn = $('#dedBtn');
  if (dedKind() === 'stock' && !dedCode){
    $('#dedStatus').textContent = t('ded.needStock','請先選擇一檔股票');
    return;
  }
  btn.disabled = true;
  $('#dedStatus').textContent = t('ded.calc','試算中…');
  try {
    const body = {code: dedKind() === 'stock' ? dedCode : 'TAIEX'};
    const pv = parseFloat($('#dedPrice').value);
    if (pv > 0) body.price = pv;
    const r = await fetch('/api/deduct', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body)});
    const j = await r.json();
    if (j.error){ $('#dedStatus').textContent = j.error; $('#dedResult').innerHTML = ''; return; }
    $('#dedStatus').textContent = '';
    const label = stockName(j);
    let h = '<div class="concl blue">' + label + '　'
      + t('ded.last','最新收盤') + ' <b>' + j.last.toLocaleString() + '</b>　'
      + t('ded.target','目標價') + ' <b>' + j.target.toLocaleString() + '</b>'
      + (j.custom_price ? '' : t('ded.useLast','（未填，用最新收盤）'))
      + '</div>';
    h += dedBacktestHtml(j.backtest);
    for (const n of ['60', '120']){
      const f = j.flat[n];
      if (!f || f.ma == null){
        h += '<div class="card"><h2>' + n + 'MA</h2><div style="color:#999">'
          + t('ded.noData','歷史收盤不足，算不出這條均線') + '</div></div>';
        continue;
      }
      const nm = (n === '60') ? t('ded.ma60','季線（60MA）') : t('ded.ma120','半年線（120MA）');
      h += dedCard(nm, f, j.max_days, j.target);
    }
    h += '<div class="ded-warn" >' + t('ded.warn',
      '⚠️ 盤整扣抵是算術推估，回測是歷史頻率；兩者都不是預測，也不保證未來會重演。') + '</div>';
    $('#dedResult').innerHTML = h;
  } catch(e){
    $('#dedStatus').textContent = t('ded.fail','試算失敗，請稍後再試');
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

/* ---- 手機底欄：市值前 300 大個股查詢 ---- */
let stockLookupRows=[],stockLookupLoaded=false;
function stockLookupName(s){return stockName(s)}
function stockLookupRender(){
  const input=$('#stockLookupInput'),box=$('#stockLookupResults'),status=$('#stockLookupStatus');if(!input||!box||!status)return;
  const raw=(input.value||'').trim(),kw=raw.toLowerCase();input.placeholder=LANG==='en'?'e.g. 2330 or TSMC':'例如 2330 或 台積電';
  if(!stockLookupLoaded){status.textContent=LANG==='en'?'Loading the current top 300 stocks…':'正在載入目前市值前 300 大個股…';box.innerHTML='';return}
  if(!raw){status.textContent=LANG==='en'?'Type a ticker or company name. Results will appear below.':'輸入股票代號或公司名稱，查詢結果會列在下方。';box.innerHTML='';return}
  const hit=stockLookupRows.filter(s=>stockMatches(s,kw)).slice(0,50);
  status.textContent=hit.length?(LANG==='en'?(hit.length+' matches in the top 300'):('找到 '+hit.length+' 檔符合結果（市值前 300 大）')):(LANG==='en'?'No matching stock in the current top 300.':'目前市值前 300 大中找不到符合的股票。');
  box.innerHTML=hit.map(s=>'<a class="stock-lookup-result" href="/stock?code='+encodeURIComponent(s.code)+'"><span class="stock-lookup-rank">#'+s._rank+'</span><span class="stock-lookup-company"><b><span class="stock-lookup-code">'+screenEsc(s.code)+'</span>'+screenEsc(stockLookupName(s))+'</b><small>'+screenEsc(industryName(s.industry||''))+'</small></span><span class="stock-lookup-arrow">›</span></a>').join('');
}
async function initStockLookup(){
  const input=$('#stockLookupInput');if(!input)return;if(!input.dataset.bound){input.dataset.bound='1';input.addEventListener('input',stockLookupRender);input.addEventListener('search',stockLookupRender)}if(stockLookupLoaded){stockLookupRender();return}
  try{await ensureStockLookupRows();stockLookupRender()}catch(e){const status=$('#stockLookupStatus');if(status)status.textContent=LANG==='en'?'Could not load the stock list. Please refresh and try again.':'股票清單載入失敗，請重新整理後再試。'}
}

async function ensureStockLookupRows(){
  if(stockLookupLoaded)return stockLookupRows;
  const r=await fetch('/api/stocklist',{headers:{'X-App-Token':APP_TOKEN}});
  if(!r.ok)throw new Error('stock list '+r.status);
  stockLookupRows=(await r.json()).map((s,i)=>Object.assign({_rank:i+1},s));
  rememberStocks(stockLookupRows);
  stockLookupLoaded=true;
  return stockLookupRows;
}
function desktopStockSearchRender(){
  const input=$('#desktopStockSearchInput'),box=$('#desktopStockSearchResults');if(!input||!box)return;
  input.placeholder=LANG==='en'?'Search 2330, TSMC…':'搜尋 2330、台積電…';
  input.setAttribute('aria-label',LANG==='en'?'Search stock code or company name':'搜尋股票代號或公司名稱');
  const raw=(input.value||'').trim();
  if(!raw){box.classList.remove('show');box.innerHTML='';return}
  if(!stockLookupLoaded){box.innerHTML='<div class="desktop-stock-empty">'+(LANG==='en'?'Loading stocks…':'正在載入股票清單…')+'</div>';box.classList.add('show');return}
  const hit=stockLookupRows.filter(s=>stockMatches(s,raw)).slice(0,8);
  if(!hit.length){box.innerHTML='<div class="desktop-stock-empty">'+(LANG==='en'?'No match in the current top 300.':'目前市值前 300 大中找不到符合股票。')+'</div>';box.classList.add('show');return}
  box.innerHTML=hit.map(s=>'<a class="desktop-stock-hit" href="/stock?code='+encodeURIComponent(s.code)+'"><span class="desktop-stock-hit-rank">#'+s._rank+'</span><span class="desktop-stock-hit-main"><b><span class="desktop-stock-hit-code">'+screenEsc(s.code)+'</span>'+screenEsc(stockLookupName(s))+'</b><small>'+screenEsc(industryName(s.industry||''))+'</small></span><span class="desktop-stock-hit-arrow">›</span></a>').join('');
  box.classList.add('show');
}
function initDesktopStockSearch(){
  const root=$('#desktopStockSearch'),input=$('#desktopStockSearchInput'),box=$('#desktopStockSearchResults');if(!root||!input||!box)return;
  if(input.dataset.bound)return;input.dataset.bound='1';
  input.addEventListener('focus',async()=>{try{await ensureStockLookupRows();desktopStockSearchRender()}catch(e){box.innerHTML='<div class="desktop-stock-empty">'+(LANG==='en'?'Could not load stocks.':'股票清單載入失敗。')+'</div>';box.classList.add('show')}});
  input.addEventListener('input',async()=>{if(!stockLookupLoaded){try{await ensureStockLookupRows()}catch(e){}}desktopStockSearchRender()});
  input.addEventListener('keydown',e=>{if(e.key==='Escape'){box.classList.remove('show');input.blur()}else if(e.key==='Enter'){const first=box.querySelector('a.desktop-stock-hit');if(first){e.preventDefault();location.href=first.href}}});
  document.addEventListener('click',e=>{if(!root.contains(e.target))box.classList.remove('show')});
  desktopStockSearchRender();
}
/* ---- 全部宣告都就緒後，才啟動目前這一頁 ---- */
if (START_PAGE && $('#' + START_PAGE)) goPage(START_PAGE);
if (START_PAGE === 'pcanslim') runCanslim();
if (START_PAGE === 'p9' && new URLSearchParams(location.search).get('rs') === 'home') {
  const threshold80 = document.querySelector('input[name="proRsThreshold"][value="80"]');
  if (threshold80) threshold80.checked = true;
  runProRs();
}
initDesktopStockSearch();
document.querySelectorAll('#sidebar details.nav-more').forEach(d=>{
  if(d.querySelector('.navitem.active')) d.open=true;
});
</script>
</body>
</html>
"""


def _tag_counts(items):
    """統計各分類的篇數，回傳 [(tag, 篇數), …]，篇數多的排前面。
    純粹用來產生下拉選單的選項，跟檔名編號無關。"""
    counts = {}
    for a in items:
        t = a.get("tag") or "其他"
        counts[t] = counts.get(t, 0) + 1
    return sorted(counts.items(), key=lambda kv: -kv[1])

def _art_links_html():
    """文章區的文章清單：伺服器端渲染成真正的 <a> 連結，
    讓搜尋引擎能從首頁爬到每一篇文章頁（JS 產生的清單爬蟲看不到）。
    中英兩份都輸出，用 .q-zh / .q-en 切換，與名言卡同一套機制。"""
    import html as _h

    def one(lang):
        pre = "/en" if lang == "en" else ""
        items = _load_articles(lang)
        all_label = "全部" if lang == "zh" else "All"
        cat_label = "分類" if lang == "zh" else "Category"

        opts = ('<option value="">' + all_label + "（" + str(len(items)) + "）</option>")
        for tag, n in _tag_counts(items):
            opts += ('<option value="' + _h.escape(tag, quote=True) + '">'
                     + _h.escape(tag) + "（" + str(n) + "）</option>")

        rows = ""
        for a in items:
            rows += ('<li data-tag="' + _h.escape(a.get("tag", ""), quote=True) + '">'
                     '<a href="' + pre + "/article/" + quote(a["slug"]) + '">'
                     '<span class="atag">' + _h.escape(a.get("tag", "")) + '</span>'
                     '<div class="atitle">' + _h.escape(a["title"]) + '</div>'
                     + ('<p class="asum">' + _h.escape(a["summary"]) + '</p>'
                        if a.get("summary") else "")
                     + ('<span class="adate">' + _h.escape(a["date"]) + '</span>'
                        if a.get("date") else "")
                     + "</a></li>")

        return ('<div class="artbox">'
                '<div class="resfilter"><span class="rfgroup"><span class="rflabel">' + cat_label + "</span>"
                '<select onchange="filterArt(this)">' + opts + "</select></span></div>"
                '<ul class="alinks">' + rows + "</ul></div>")

    return ('<div class="q-zh">' + one("zh") + "</div>"
            '<div class="q-en" style="display:none">' + one("en") + "</div>")


# 姊妹站（美股咖啡館）的網址。
# ⚠️ **沒設環境變數就不顯示這個選單項目** —— 美股版還沒部署，
#    寫死連結會讓線上出現一個連不到的入口。等美股版上線後，
#    在 Render 的 Environment 加 US_URL 即可，不必改程式。
US_URL = os.environ.get("US_URL", "").strip()


def _us_link_html():
    # 姊妹站入口。放在右上角語言鈕旁邊（不在左側選單裡）。
    # US_URL 沒設時回傳空字串 —— 寧可沒有入口，也不要有連不到的入口。
    if not US_URL:
        return ""
    return ('  <a id="mktBtn" href="' + US_URL + '" title="切換到美股咖啡館" '
            'aria-label="切換到美股咖啡館" data-i18n-aria="ui.mkt.aria">'
            '🇺🇸 <span data-i18n="ui.mkt">美股</span></a>\n')


# ---------------- SEO：選單頁的獨立網址 ----------------
# App 本體仍是單頁式的（切換分頁不重新載入），但每個功能頁有自己的網址：
# 直接開 /screener 會由伺服器注入該頁專屬的 title/description，
# 前端載入後自動切到對應分頁。選單點擊則用 History API 換網址、不重新載入。
# key = 網址路徑；page = 前端分頁 id；index=False 表示內容太薄、不送去收錄。
PAGE_ROUTES = {
    "menu": {
        "page": "pmenu", "index": False,
        "zh": ("本日菜單｜台股咖啡館全部功能", "台股咖啡館所有選股、分析、教學與設定功能的入口。"),
        "en": ("Menu｜All Stock Coffee Tools", "Every screener, analysis page, lesson and setting in Stock Coffee."),
    },
    "stock": {
        "page": "pstock", "index": False,
        "zh": ("台股個股分析｜趨勢、RS、產業與基本面", "整合個股近期報酬、RS、市場趨勢、產業位置與基本面資料。"),
        "en": ("Taiwan Stock Analysis｜Trend, RS, Industry and Fundamentals", "Review realised returns, relative strength, industry position and fundamentals."),
    },
    "industries": {
        "page": "pind", "index": True,
        "zh": ("台股產業強弱分析｜20／60日動能、市場寬度與領先股",
               "以市值前 300 大台股的產業報酬中位數、上漲家數、站上季線與創新高比例，"
               "觀察產業輪動、漲勢擴散與 RS60 領先股。"),
        "en": ("Taiwan Industry Strength｜20/60-Day Momentum, Breadth and Leaders",
               "Compare industries within Taiwan's top 300 stocks using median returns, participation, "
               "60-day moving-average breadth, new highs and RS60 leaders."),
    },
    "screener": {
        "page": "p1", "index": True,
        "zh": ("台股強勢股篩選｜站上跌破與均線排列條件",
               "從市值前 150／300 大個股中，用 5、10、20、60 日均線的站上或跌破、"
               "以及均線排列（多頭・空頭・糾結）篩選，再用產業與月營收年增率縮小範圍。"),
        "en": ("Taiwan Stock Screener｜Moving-Average and MA-Alignment Filters",
               "Screen the top 150/300 Taiwan companies by 5/10/20/60-day moving-average "
               "crossovers and MA alignment, then narrow by sector and monthly revenue YoY."),
    },
    "pullback": {
        "page": "p3", "index": True,
        "zh": ("飆股拉回找買點｜收盤回到均線 ±3% 的台股清單",
               "強勢股不會天天漲。這裡列出收盤價回到指定均線 ±3% 範圍內的個股，"
               "幫你在回檔整理時找進場點，而不是追在最高點。"),
        "en": ("Pullback Entry Screener｜Taiwan Stocks Back Within ±3% of a Moving Average",
               "Find leading stocks that have pulled back to within ±3% of your chosen "
               "moving average, so you enter on a retracement instead of chasing highs."),
    },
    "breakout-structure": {
        "page": "pstructure", "index": True,
        "zh": ("飆股結構回測｜台股結構階段與圖形型態篩選",
               "以官方因子還原收盤價回測市值前 300 大台股最近 6 個月、1 年、2 年與 5 年；以結構發展中、接近完成、結構符合為核心判斷，U 型底與杯柄只作附加分類。"),
        "en": ("Breakout Structure Backtest｜Structure Stages & Optional Pattern Filters",
               "Backtest the latest 6 months, 1 year, 2 years or 5 years among Taiwan's top 300 stocks. Structure stage determines inclusion by default, while U-base and cup labels are optional filters."),
    },
    "growth": {
        "page": "pgrow", "index": True,
        "zh": ("長期成長股列表｜台股市值前 300 大的十年報酬",
               "市值前 300 大上市與上櫃普通股近十年的累計漲幅與年化報酬率，可依兩者排序。"
               "價格採證交所與櫃買除權息結果還原。"
               "⚠️ 股票池是今天的前 300 大，含存活者偏誤。"),
        "en": ("Long-Term Growth List｜10-Year Returns of Taiwan's Top 300",
               "Ten-year cumulative and annualised returns for the 300 largest "
               "TWSE and TPEx common stocks, sortable by either. Prices are adjusted "
               "with official ex-right factors. Note: today's top 300, "
               "so survivorship bias applies."),
    },
    "consolidation": {
        "page": "p11", "index": True,
        "zh": ("正2 逐月績效｜00631L 對加權指數的實際倍數",
               "元大台灣50正2（00631L）最近兩年的逐月報酬與加權指數對照，"
               "並算出每個月的實際倍數。槓桿每日再平衡，累積倍數不會等於 2。"),
        "en": ("2x ETF Monthly Performance｜00631L vs TAIEX Realised Multiple",
               "Monthly returns for Yuanta Taiwan 50 Bull 2X (00631L) against the TAIEX "
               "over two years, with the realised multiple. Daily rebalancing means "
               "cumulative leverage is never exactly 2x."),
    },
    "macro": {
        "page": "pmac", "index": True,
        "zh": ("利率與購買力｜台美日公債、台灣本年度／近五年／近十年累積 CPI",
               "比較台灣與美國 2 年期、10 年期公債殖利率，以及台灣本年度、近五年、近十年累積 CPI，"
               "分清名目報酬、超額報酬與實質購買力。"),
        "en": ("Rates & Purchasing Power｜TW/US Bonds and Taiwan Cumulative CPI",
               "Compare Taiwan and US 2-year and 10-year government bond yields plus Taiwan's "
               "YTD and five-year cumulative CPI changes as return and purchasing-power benchmarks."),
    },
    "twr": {
        "page": "p7", "index": True,
        "zh": ("年化投報率計算機｜時間加權報酬率（TWR）逐月試算",
               "中途加碼或提款會讓報酬率失真。用時間加權報酬率把每次資金進出切成區間"
               "分別計算再串接，算出真正反映你操作績效的年化報酬率，並可對照大盤表現。"),
        "en": ("Annualized Return Calculator｜Time-Weighted Return (TWR), Month by Month",
               "Deposits and withdrawals distort your return. TWR splits each cash flow into "
               "separate periods and links them, giving a figure that reflects your own results."),
    },
    "member": {
        "page": "pm", "index": True,
        "zh": ("投資教學文章｜台股動量交易、工具情境與風控",
               "免費公開的台股動量交易與波段操作教學，涵蓋網站工具使用情境、限制與風險管理。"),
        "en": ("Articles｜Taiwan Swing-Trading Guides and Risk Management",
               "Free Taiwan swing-trading guides covering feature workflows, limitations and risk management."),
    },
    "about": {
        "page": "p6", "index": True,
        "zh": ("關於台股咖啡館｜這個選股工具適合誰、不適合誰",
               "一個做動量交易的人做給自己用、也分享給同好的免費工具。"
               # ⚠️ 「波段」是刻意保留的次要關鍵字（搜尋量遠高於「動量」），
               #    但**持有期間必須寫實際的**——2026-08-04 從「數天到數週」
               #    改成「數個月」。描述與站上的說明文字要一致，
               #    不然使用者點進來會發現對不上。
               "服務持有數個月的動量／波段交易者，暫時不適合當沖、隔日沖與長期價值投資。"),
        "en": ("About Stock Coffee｜Who This Screener Is (and Isn't) For",
               "A free tool built by and for swing traders holding for several months. "
               "Not built for day trading or long-term value investing."),
    },
    # ⚠️ 註解位置曾經與程式不符（寫「以下兩頁」，實際是後面多頁）。
    #    noindex 的是 alerts／pro／pro-rs：個人操作頁或測試／試作頁，
    #    被收錄會拉低整站品質評價，但一樣有網址可以直接連過去、也可以分享。
    #    ⚠️ risk 是 index=True，它有完整的 ATR／波動率／Beta 內容，不在此列。
    "search": {
        "page": "psearch", "index": False,
        "zh": ("股票查詢｜市值前 300 大台股", "輸入股票代號或公司名稱，查詢目前市值前 300 大台股並直接進入個股頁面。"),
        "en": ("Stock Search｜Top 300 Taiwan Stocks", "Search the current top 300 Taiwan stocks by ticker or company name and open the stock page directly."),
    },
    "risk": {
        "page": "p8", "index": True,
        "zh": ("風控管理｜自選股 ATR、波動率、均線趨勢、換手率與 Beta",
               "選最多 3 檔自選股，一次看清 14 日 ATR、近半年波動率、均線趨勢、換手率與對大盤的 Beta。"
               "資料只存在你的瀏覽器，免註冊。"),
        "en": ("Risk Dashboard｜ATR, Volatility, Trend, Turnover and Beta",
               "Pick up to 3 stocks and see 14-day ATR, half-year volatility, moving-average trend, "
               "turnover and beta. Stored only in your browser, no sign-up."),
    },
    "deduction": {
        "page": "p10", "index": True,
        "zh": ("均線扣抵法｜盤整推估與近十年大盤回測",
               "用扣抵值推算加權指數或個股的季線（60MA）與半年線（120MA），"
               "估計盤整時還要幾個交易日才會追上指定價位，並查看近十年多頭首次回到半年線 ±4% 後，第 3～12 個月跌破半年線的累積機率。"),
        "en": ("Moving-Average Deduction｜Flat Estimate and 10-Year Backtest",
               "Project the 60-day and 120-day moving averages for the TAIEX or any top-300 "
               "stock under a flat-price assumption, plus monthly breakdown probabilities from "
               "months 3 through 12 after first-pullback events in the TAIEX."),
    },
    "canslim": {
        "page": "pcanslim", "index": True,
        "zh": ("CAN SLIM 成長股篩選｜歐尼爾七條件台股版",
               "用威廉・歐尼爾的 CAN SLIM 逐條檢查市值前 300 大台股：單季與年度 EPS 成長、"
               "月營收年增、接近一年新高、成交量、相對大盤強勢與加權指數均線濾網，並附出場訊號檢查。"),
        "en": ("CAN SLIM Growth-Stock Screen｜O'Neil's Rules for Taiwan",
               "Check the top 300 Taiwan stocks against William O'Neil's CAN SLIM rules: quarterly and "
               "annual EPS growth, revenue growth, proximity to new highs, volume, relative strength "
               "and a TAIEX trend filter, plus an exit-signal check."),
    },
    "pro/rs": {
        "page": "p9", "index": False,
        "zh": ("RS 相對強弱排名｜台股市場百分位",
               "比較市值前 300 大股票的 20、60、120 或 250 日價格表現，篩選 RS 80、90、95 以上的市場領先股。"),
        "en": ("RS Relative-Strength Ranking｜Taiwan Stock Percentile",
               "Rank the top 300 companies by 20-, 60-, 120- or 250-day price strength and filter RS 80, 90 or 95+."),
    },
    "outperform": {
        "page": "pbeat", "index": True,
        "zh": ("跑贏大盤個股｜市值前 300 大近 5、10、20、60 日報酬",
               "比較市值前 300 大上市櫃股票近 5、10、20、60 個交易日報酬與加權指數，"
               "列出跑贏大盤的個股與超額報酬，可同時要求多個期間都跑贏。"),
        "en": ("Stocks Beating the TAIEX｜5, 10, 20 and 60-Day Returns of the Top 300",
               "Compare 5-, 10-, 20- and 60-trading-day returns of Taiwan's 300 largest stocks with "
               "the TAIEX and list the names beating the market, with excess returns."),
    },
}
# 前端分頁 id → 網址路徑（給 History API 用）
PAGE_PATHS = {v["page"]: k for k, v in PAGE_ROUTES.items()}

# 這三頁是測試／試作中的操作畫面，內容不足以成為獨立的廣告內容頁。
# `noindex` 只控制搜尋收錄，不會阻止 AdSense 審查或 Auto ads，因此伺服器端也要
# 移除 publisher meta 與 loader，避免廣告出現在低內容／提醒用途的畫面。
ADSENSE_EXCLUDED_SLUGS = {"alerts", "comparison", "pro/rs"}


def _without_adsense(html):
    """移除主 PAGE 模板的 AdSense 識別與 loader，保留 App/TWA 偵測。"""
    html = html.replace(
        '<meta name="google-adsense-account" content="ca-pub-4558422800482658">\n',
        "", 1)
    loader = (
        "    var s = document.createElement('script');\n"
        "    s.async = true;\n"
        "    s.src = 'https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=ca-pub-4558422800482658';\n"
        "    s.crossOrigin = 'anonymous';\n"
        "    document.head.appendChild(s);\n"
    )
    return html.replace(loader, "", 1)


# 個股頁 K 棒（台美股共用 kline_chart.py）：樣式併進主樣式表，函式放在 loadStockDetail 前。
def _with_kline(page):
    import sys as _sys
    _root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    if _root not in _sys.path:
        _sys.path.insert(0, _root)
    from kline_chart import KLINE_CSS, KLINE_JS
    page = page.replace("</style>", KLINE_CSS + "</style>", 1)
    return page.replace("async function loadStockDetail(){", KLINE_JS + "\nasync function loadStockDetail(){", 1)


PAGE = _with_kline(PAGE)


def _only_page(html, keep):
    """只保留目標分頁的 HTML，其餘 <div class="page" id="…"> 區塊整段移除。

    這樣每個網址的內容才是獨立的。若把 9 個分頁都塞進每個網址，
    Google 會看到 8 個內文幾乎一樣的頁面，判定為重複內容、只挑一個代表，
    其餘網址等於白做。以 <div> 配對計數切割，不用正則硬拆巢狀結構。
    """
    out, i = [], 0
    while True:
        j = html.find('<div class="page', i)
        if j < 0:
            out.append(html[i:])
            break
        out.append(html[i:j])
        # 找出這個 page 區塊的 id 與結束位置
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
    """回傳 (title, description, canonical_path)。slug 為 None 代表首頁。"""
    if slug and slug in PAGE_ROUTES:
        t, d = PAGE_ROUTES[slug][lang]
        brand = "台股咖啡館" if lang == "zh" else "Stock Coffee"
        if brand not in t:                     # 標題已含品牌名就不重複加
            t += "｜" + brand
        return t, d, "/" + slug
    if lang == "en":
        return ("Stock Coffee｜Market Barometer & Taiwan Stock Screener · Moving-Average Filter · Pullback Entry",
                "Free Taiwan stock screener. Filter the top 300 companies by 5/10/20/60-day "
                "moving averages and MA alignment to find leading stocks and pullback entries. "
                "Includes a market barometer, TWR annualized-return calculator and US/Taiwan "
                "macro data. No sign-up needed.", "/")
    return ("台股咖啡館 Stock Coffee｜大盤晴雨表・均線選股・飆股拉回找買點",
            "免費台股選股工具。用 5/10/20/60 均線與均線排列篩選市值前 300 大個股，"
            "找出強勢主流題材股與拉回買點，附大盤晴雨表、年化報酬率（TWR）計算機"
            "與台美日公債利率。免註冊、開啟即用。", "/")


def _menu_page_html(html):
    """/menu：把側欄選單整段搬進 #pmenu 頁面，菜單變成獨立頁，不再是抽屜。"""
    i = html.find('<nav id="sidebar">')
    j = html.find("</nav>", i)
    if i < 0 or j < 0 or "__MENU_PAGE_NAV__" not in html:
        return html.replace("__MENU_PAGE_NAV__", "", 1)
    nav = html[i:j + len("</nav>")]
    html = html[:i] + html[j + len("</nav>"):]
    return html.replace("__MENU_PAGE_NAV__", nav, 1)


@app.route("/")
def index(slug=None):
    html = PAGE.replace("__APP_TOKEN__", make_app_token())
    if slug in ("short-term", "half-kelly"):
        # This calculator does not need homepage feeds, which may refresh upstream.
        html = _only_page(html, PAGE_ROUTES[slug]["page"])
    else:
        html = html.replace("__HOME_SCREEN__", _home_rs_html())
        html = html.replace("__HOME_DAILY_MENU_SHARE__", _home_daily_menu_share_html())
        html = html.replace("__HOME_ENVIRONMENT__", _home_environment_html())
        html = html.replace("__HOME_MARKET_DASHBOARD__", _home_market_dashboard_html())
        html = html.replace("__CBC_POLICY_PANEL__", _cbc_policy_panel_html())
        html = html.replace("__REGIME_SUMMARY__",
                            _regime_summary_html()
                            or '<span data-i18n="p2.introT">先看天氣，再決定要不要出門</span>')
        html = html.replace("__UPDATE_NOTE__", _update_note_html())
    html = html.replace("__ART_LINKS__", _art_links_html())
    html = html.replace("__US_LINK__", _us_link_html())
    html = html.replace("__MARKET_SWITCH_HREF__", US_URL or "/us/")
    html = html.replace("__BUILD_INFO__", _build_badge_html())
    import html as _h

    # ---- 每頁專屬的 SEO 中繼資料（伺服器端注入，爬蟲讀得到；前端切頁再用 JS 更新）----
    lang = "en" if request.args.get("lang") == "en" else "zh"
    title, desc, path = _page_seo(slug, lang)
    zh_url, en_url = SITE_URL + path, SITE_URL + path + "?lang=en"
    canon = en_url if lang == "en" else zh_url
    noindex = bool(slug) and not PAGE_ROUTES[slug]["index"]

    html = html.replace(
        "<title>台股咖啡館 Stock Coffee｜大盤晴雨表・均線選股・飆股拉回找買點</title>",
        "<title>" + _h.escape(title) + "</title>", 1)
    for tag, val in [
        ('<meta name="description" content="', desc),
        ('<meta property="og:title" content="', title),
        ('<meta property="og:description" content="', desc),
        ('<meta name="twitter:title" content="', title),
        ('<meta name="twitter:description" content="', desc),
    ]:
        i = html.find(tag)
        if i >= 0:
            j = html.find('">', i + len(tag))
            html = html[:i + len(tag)] + _h.escape(val, quote=True) + html[j:]
    html = html.replace('<link rel="canonical" href="https://stock-coffee.com/">',
                        '<link rel="canonical" href="' + canon + '">', 1)
    html = html.replace(
        '<link rel="alternate" hreflang="zh-Hant" href="https://stock-coffee.com/">\n'
        '<link rel="alternate" hreflang="en" href="https://stock-coffee.com/?lang=en">\n'
        '<link rel="alternate" hreflang="x-default" href="https://stock-coffee.com/">',
        '<link rel="alternate" hreflang="zh-Hant" href="' + zh_url + '">\n'
        '<link rel="alternate" hreflang="en" href="' + en_url + '">\n'
        '<link rel="alternate" hreflang="x-default" href="' + zh_url + '">', 1)
    html = html.replace('<meta property="og:url" content="https://stock-coffee.com/">',
                        '<meta property="og:url" content="' + canon + '">', 1)
    if noindex:
        html = html.replace('<meta name="robots" content="index, follow, max-image-preview:large">',
                            '<meta name="robots" content="noindex, follow">', 1)
    if slug in ADSENSE_EXCLUDED_SLUGS:
        html = _without_adsense(html)
    # 讓前端知道要開哪一頁
    start = PAGE_ROUTES[slug]["page"] if slug else "home"
    html = _only_page(html, start)          # 每個網址只送出自己那一頁
    if start == "pmenu":
        html = _menu_page_html(html)
    html = html.replace("__START_PAGE__", start, 1)
    html = _apply_market_home_placeholders(html)
    return render_template_string(html)


def _active_etf_module():
    """Load the sibling active_etf.py without depending on the process working directory."""
    import importlib.util
    import sys
    mod_name = "stock_coffee_tw_active_etf"
    cached = sys.modules.get(mod_name)
    if cached is not None:
        return cached
    mod_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "active_etf.py")
    spec = importlib.util.spec_from_file_location(mod_name, mod_path)
    if spec is None or spec.loader is None:
        raise ImportError("unable to load active_etf.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


@app.route("/active-etfs")
def active_etf_page():
    """Top-five Taiwan active ETF ranking with NAV trend and latest holdings."""
    period = request.args.get("period", "6m")
    if period not in {"1m", "3m", "6m", "1y"}:
        period = "6m"
    try:
        mod = _active_etf_module()
        payload = mod.page_payload(period)
        html = mod.render_page(payload)
    except Exception:
        try:
            mod = _active_etf_module()
            html = mod.render_page({"period": period, "leaders": [], "universe_count": 0,
                                    "error": True})
        except Exception:
            html = """<!doctype html><html lang='zh-Hant-TW'><head><meta charset='utf-8'>
<meta name='viewport' content='width=device-width,initial-scale=1'><title>主動式 ETF</title></head>
<body><main style='max-width:760px;margin:40px auto;padding:0 18px;font-family:-apple-system,BlinkMacSystemFont,sans-serif'>
<a href='/' style='color:#2f4a3a;font-weight:800;text-decoration:none'>← 台股咖啡館</a>
<h1>主動式 ETF 報酬率統計</h1><p>基金資料目前無法更新，請稍後重新整理。</p></main></body></html>"""
    resp = app.response_class(html, mimetype="text/html")
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


try:
    _active_etf_module()._ensure_scheduler()
except Exception:
    pass  # An ETF source failure must not prevent the rest of the Taiwan site from starting.


# ---- 舊網址 301 ----
# 「大盤晴雨表」原本是獨立頁（/market-barometer），2026-08 內容併入首頁。
# ⚠️ **不能直接刪路由**：那個網址是有排名的，刪掉會 404，
#    既有排名與外部連結全斷。用 301 把權重導到首頁，
#    並把「大盤晴雨表」這幾個字寫進首頁的 title/description，關鍵字才有落腳處。
@app.route("/market-barometer")
def _moved_market_barometer():
    return redirect(_market_href("/"), code=301)


# 每個功能頁註冊一條明確的路由，共用 index()，只是帶不同的 slug
# Shared short-term view; register before the common page-routing loop.
import sys as _prophet_sys
_prophet_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _prophet_root not in _prophet_sys.path:
    _prophet_sys.path.insert(0, _prophet_root)
import prophet_exit as _prophet_exit
_prophet_exit.register(_prophet_sys.modules[__name__], "tw")
import reported_eps as _reported_eps
_reported_eps.register(_prophet_sys.modules[__name__], "tw")


for _slug in PAGE_ROUTES:
    app.add_url_rule("/" + _slug, "page_" + _slug.replace("/", "_"),
                     index, defaults={"slug": _slug})

@app.route("/pro")
def retired_new_high_page():
    return redirect(_market_href("/screener"), code=302)


def _quote_card_html(q, extra=False):
    """單張名言卡 HTML。extra=True 表示是「再抽一張」抽出來的，加淡入動畫。"""
    import html as _h
    if len(q["lines"]) > 1:          # 主題卡：多行條列
        body = ('<ul class="qlist">'
                + "".join("<li>" + _h.escape(x) + "</li>" for x in q["lines"])
                + '</ul>')
    else:                             # 單句卡
        body = '<div class="qtext">' + _h.escape(q["lines"][0]) + '</div>'
    cls = "qcard qnew" if extra else "qcard"
    return ('<div class="' + cls + '" data-no="' + str(q["no"]) + '">'
            '<span class="qtag">' + _h.escape(q["tag"]) + '</span>'
            + body +
            '<div class="qfoot"><span>' + _h.escape(q["author"]) + '</span>'
            '<span class="qnum">' + str(q["no"]) + ' / ' + str(q["total"]) + '</span>'
            '</div></div>')


def _quotes_html():
    """把當日名言渲染成卡片 HTML（伺服器端產生，開啟即顯示、不必等 API）。
    中英兩份都輸出，用 class 控制顯示，切換語言不必重新請求。"""
    # 名言依「今天的盤勢」挑主題：多頭配順勢、空頭配停損、盤整配等待。
    # 讀不到快取時 regime="unknown"，_daily_quotes 會自動退回全庫輪替。
    regime, _c, _d = market_regime_cached()
    zh = "\n".join("  " + _quote_card_html(q) for q in home_quotes("zh", regime))
    en = "\n".join("  " + _quote_card_html(q) for q in home_quotes("en", regime))
    return ('<div class="q-zh">\n' + zh + '\n</div>\n'
            '<div class="q-en" style="display:none">\n' + en + '\n</div>')


def _data_health_snapshot():
    """首頁與診斷端點共用的資料健康快照；只讀快取，不觸發連網。"""
    def last_key(name):
        try:
            data = _load_cache(name, None) or {}
            return max(data) if isinstance(data, dict) and data else ""
        except Exception:
            return ""

    expected_close = _expected_last_session(TW_SETTLE_HOUR)
    expected_margin = _expected_last_session(MARGIN_SETTLE_HOUR)
    breadth = _load_cache("breadth_ma_v3.json", None) or {}
    breadth_date = str((breadth.get("recent_returns") or {}).get("as_of") or
                       breadth.get("date") or "").replace("/", "-")
    try:
        _structure_rows, structure_meta = _load_breakout_structure_seed()
    except Exception:
        structure_meta = {}
    structure_actual = str(structure_meta.get("as_of") or "").replace("/", "-")[:10]
    structure_missing = list(structure_meta.get("missing") or [])
    structure_stale = list(structure_meta.get("stale_codes") or [])
    items = {
        "market_close": {"actual": last_key("taiex.json"), "expected": expected_close},
        "market_breadth": {"actual": breadth_date, "expected": expected_close},
        "breakout_structure": {"actual": structure_actual, "expected": expected_close,
                               "missing_count": len(structure_missing),
                               "stale_count": len(structure_stale)},
        "margin": {"actual": last_key("margin.json"), "expected": expected_margin},
    }
    warnings_zh, warnings_en = [], []
    labels = {"market_close": ("大盤收盤", "market close"),
              "market_breadth": ("市場寬度", "market breadth"),
              "breakout_structure": ("飆股結構", "breakout structure"),
              "margin": ("融資張數", "margin balance")}
    now = _tpe_now()
    prefetch_state = globals().get("PREFETCH_STATE") or {}
    failed_hint = str(prefetch_state.get("stage") or "")
    breakout_failed = bool(prefetch_state.get("breakout_structure_error"))

    def quality(actual, expected, publish_hour, failed=False):
        expected_day = datetime.strptime(expected, "%Y-%m-%d").date()
        lag = _business_days_behind(actual, today=expected_day) if actual else 999
        waiting_today = now.weekday() < 5 and now.hour < publish_hour
        if failed and lag > 0:
            return "failed", QUALITY_STATUS_ZH["failed"], "Update failed; using older data", "danger", lag
        if waiting_today and lag <= 0:
            return "pending", QUALITY_STATUS_ZH["pending"], "Awaiting today’s release", "pending", lag
        if lag <= 0:
            return "fresh", QUALITY_STATUS_ZH["fresh"], "Data current", "ok", lag
        if lag == 1:
            return "lag1", QUALITY_STATUS_ZH["lag1"], "One session behind", "warn", lag
        return "overdue", QUALITY_STATUS_ZH["overdue"], "Data exceeds allowed delay", "danger", lag

    for key, row in items.items():
        publish_hour = 22 if key == "margin" else 15
        failed = (breakout_failed if key == "breakout_structure" else
                  ("失敗" in failed_hint or "failed" in failed_hint.lower()))
        status, zh_text, en_text, severity, lag = quality(
            row["actual"], row["expected"], publish_hour, failed)
        if key == "breakout_structure" and row.get("stale_count") and status in ("fresh", "pending"):
            status, zh_text, en_text, severity = (
                "partial", "部分個股沿用舊結構", "Some stocks are using older structure data", "warn")
        row.update(status=status, status_zh=zh_text, status_en=en_text,
                   severity=severity, business_days_behind=lag,
                   label_zh=labels[key][0], label_en=labels[key][1])
        if status in ("failed", "overdue", "partial"):
            zh, en = labels[key]
            extra_zh = ("，%d 檔沿用舊結果" % row.get("stale_count", 0)) if row.get("stale_count") else ""
            extra_en = (", %d stocks using older results" % row.get("stale_count", 0)) if row.get("stale_count") else ""
            warnings_zh.append("%s：%s（目前 %s，應至 %s%s）" % (zh, zh_text, row["actual"] or "無資料", row["expected"], extra_zh))
            warnings_en.append("%s: %s (current %s, expected %s%s)" % (en, en_text, row["actual"] or "missing", row["expected"], extra_en))
    macro = _load_cache(MACRO_CACHE_FILE, None) or {}
    macro_items = {x.get("key"): x for x in (macro.get("items") or [])}
    bond_failed = "失敗" in failed_hint or "failed" in failed_hint.lower()
    for health_key, market, keys, zh_label, en_label in (
            ("tw_yields", "tw", ("tw2y", "tw10y"), "台灣公債利率", "Taiwan government-bond yields"),
            ("us_yields", "us", ("us2y", "us10y", "us30y"), "美國公債利率", "US Treasury yields"),
            ("jp_yields", "jp", ("jp2y", "jp10y", "jp30y"), "日本公債利率", "Japan government-bond yields")):
        dates = [str((macro_items.get(key) or {}).get("date") or "") for key in keys]
        actual = min(dates) if all(dates) else ""
        if market == "tw" and not actual:
            status, zh_text, en_text, severity, lag = (
                "pending", "尚待可用成交資料", "Awaiting usable trade data", "pending", None)
        else:
            lag = _business_days_behind(actual, market=market)
            status = ("failed" if bond_failed and lag > 0 else "fresh" if lag <= 0
                      else "lag1" if lag == 1 else "overdue")
            zh_text = QUALITY_STATUS_ZH[status]
            en_text = ("Update failed; using older data" if status == "failed" else "Data current" if status == "fresh"
                       else "One session behind" if status == "lag1" else "Data exceeds allowed delay")
            severity = "danger" if status in ("failed", "overdue") else "warn" if status == "lag1" else "ok"
        items[health_key] = {"actual": actual, "status": status, "status_zh": zh_text,
                             "status_en": en_text, "severity": severity,
                             "business_days_behind": lag, "label_zh": zh_label,
                             "label_en": en_label}
        if status in ("failed", "overdue"):
            warnings_zh.append(zh_label + "：" + zh_text)
            warnings_en.append(en_label + ": " + en_text)
    heartbeat = (globals().get("PREFETCH_STATE") or {}).get("heartbeat_ts") or 0
    schedule_status = "running" if heartbeat and time.time() - heartbeat <= 360 else ("starting" if globals().get("_BG_PID") == os.getpid() else "stopped")
    if schedule_status == "stopped":
        warnings_zh.append("背景排程未啟動")
        warnings_en.append("background scheduler is not running")
    return {"status": "ok" if not warnings_zh else "stale", "items": items,
            "schedule": {"status": schedule_status, "heartbeat_age_sec": round(time.time() - heartbeat) if heartbeat else None},
            "warnings_zh": warnings_zh, "warnings_en": warnings_en,
            "checked_at": _tpe_now().strftime("%Y-%m-%d %H:%M")}


def _update_note_html():
    """首頁的「資料日期 ＋ 各項資料的更新時間」。**只讀快取與時間，不連網。**

    ⚠️⚠️ **台股的三種資料是三個不同的時間，不能寫成一句「每天更新」。**
       首頁的市場階段同時吃「收盤價」與「融資餘額」，而這兩者差了七個小時 ——
       使用者晚上八點看到「階段沒變」，可能只是**融資還沒公布**，不是市場沒動。
       講清楚才不會讓人以為網站壞了。

    ⚠️ 融資寫「約 22:00 起」而不是「22:00」：證交所自己的說明是
       「須待各授信機構整體作業結束並傳輸完成」，實務上約 21:30 但**不保證**，
       所以排程是「到點開始試、抓到當天資料才收工，最晚 23:40」。
       畫面上寫死一個時間點，等於承諾一件我們控制不了的事。
    """
    try:
        tpe = _tpe_now()
    except Exception:
        return ""
    day = _load_cache("taiex.json", None) or {}
    as_of = ""
    try:
        as_of = max(day) if isinstance(day, dict) and day else ""
    except Exception:
        as_of = ""
    margin_at = (MARGIN_STATE.get("latest") or "").replace("-", "/")
    zh = ("收盤資料 <b>平日 15:00 起</b>　·　融資餘額 <b>平日約 22:00 起</b>"
          "　·　台美日公債利率 <b>08:00 起每小時檢查</b>（台灣時間）")
    en = ("Closing data <b>from 15:00 on weekdays</b>　·　margin balance "
          "<b>from about 22:00</b>　·　Taiwan/US/Japan bond yields <b>checked hourly from 08:00</b> (Taipei time)")
    tip_zh = ("融資餘額由證交所於各授信機構作業完成後公布（實務上約 21:30，不保證），"
              "抓不到會每 20 分鐘重試到 23:40。所以晚上以前看到的市場階段，"
              "融資部分用的是前一交易日的數字。")
    tip_en = ("Margin balance is published once clearing houses finish (typically around "
              "21:30, not guaranteed); we retry every 20 minutes until 23:40. Before that, "
              "the market-stage call uses the previous session's margin figure.")
    head_zh = ("資料日期 <b>%s</b>" % (as_of.replace("-", "/") if as_of else "—"))
    head_en = ("Data as of <b>%s</b>" % (as_of or "—"))
    if margin_at:
        head_zh += "　·　融資最新 <b>%s</b>" % margin_at
        head_en += "　·　margin <b>%s</b>" % margin_at
    health = _data_health_snapshot()
    health_zh = ("✓ 核心資料與排程正常" if health["status"] == "ok" else
                 "⚠ 資料更新中／落後：" + "、".join(health["warnings_zh"]))
    health_en = ("✓ Core data and schedules are healthy" if health["status"] == "ok" else
                 "⚠ Updating or delayed: " + ", ".join(health["warnings_en"]))
    health_cls = "health-ok" if health["status"] == "ok" else "health-stale"
    return ('<div class="updnote">'
            '<span class="q-zh">' + head_zh + "<br>" + zh
            + '<small>' + tip_zh + '</small><span class="data-health-line ' + health_cls + '">' + health_zh + '</span></span>'
            '<span class="q-en" style="display:none">' + head_en + "<br>" + en
            + '<small>' + tip_en + '</small><span class="data-health-line ' + health_cls + '">' + health_en + '</span></span></div>')


def _regime_summary_html():
    """今日市場那塊的 `<summary>` 內容：目前的市場階段。

    ⚠️ 這是放在 `<summary>` 裡的，**不能用 `<a>`**（點擊會跟展開/收合打架）。
    ⚠️ 讀不到快取就回 None，呼叫端會退回原本的「先看天氣」當標題 ——
       首頁**寧可少一塊，也不要顯示「無法判斷」**，那看起來像壞掉。
    """
    import html as _h
    regime, conclusion, date = market_regime_cached()
    ui = REGIME_UI.get(regime)
    if not ui:
        return None
    stage = LIFECYCLE_STAGE.get(regime)
    stage_html = ""
    if stage:
        stage_html = (
            '<span class="rg-stage q-zh">第 ' + str(stage) + ' / 4 階段</span>'
            '<span class="rg-stage q-en" style="display:none">Stage ' + str(stage) + ' of 4</span>')
    return (
        '<span class="rg-dot">' + ui["dot"] + '</span>'
        # 中英切換沿用既有的 .q-zh / .q-en 機制（applyLang 只認這兩個 class）
        '<span class="rg-main">'
        '<b class="q-zh">' + _h.escape(ui["zh"]) + '</b>'
        '<b class="q-en" style="display:none">' + _h.escape(ui["en"]) + '</b>'
        '<span class="rg-do q-zh">' + _h.escape(conclusion) + '</span>'
        '<span class="rg-do q-en" style="display:none">' + _h.escape(ui["en_do"] +
        (" (No condition matched; keeping the prior state.)" if "不合條件" in conclusion else "")) + '</span>'
        '</span>'
        + stage_html +
        '<span class="rg-date">' + _h.escape(date) + '</span>')


def _phase_banner_html():
    """今日供應中的四階段卡；摘要顯示目前狀態，展開後顯示全部條件。"""
    summary = _regime_summary_html()
    if not summary:
        return ""
    return ('<details class="pgintro regime-box"><summary>' + summary + '</summary>'
            '<div class="pgintro-b">' + _lifecycle_html() + '</div></details>')


def _lifecycle_html():
    """首頁四階段輪廓；只標示目前位置，不把排序包裝成必然的預測路徑。"""
    import html as _h
    regime, _conclusion, _date = market_regime_cached()

    def one(lang):
        rows = []
        for no, (phase, zh, zh_hint, en, en_hint) in enumerate(MARKET_LIFECYCLE, 1):
            name, hint = (zh, zh_hint) if lang == "zh" else (en, en_hint)
            active = phase == regime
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


@app.route("/api/market-years")
@guard
def api_market_years():
    """大盤最近兩年每月／年度報酬，並附各年度累積 CPI。"""
    try:
        taiex = get_taiex_history()
        if len(taiex) < 30:
            return jsonify(ok=False, error="加權指數資料不足")
        # 每月最後一個交易日收盤
        s = taiex.copy()
        s.index = pd.to_datetime(s.index)
        monthly = s.resample("ME").last().dropna()
        this_year = _tpe_now().year
        target_years = (this_year - 1, this_year)
        cpi_by_year = _tw_cpi_for_years(target_years)
        years = []
        for yr in target_years:
            ym = monthly[monthly.index.year == yr]
            if len(ym) == 0:
                continue
            # 前一年年底收盤（作為當年1月漲跌的基準）
            prev = monthly[monthly.index < pd.Timestamp(f"{yr}-01-01")]
            base = float(prev.iloc[-1]) if len(prev) else None
            months, prev_close = [], base
            for m in range(1, 13):
                mv = ym[ym.index.month == m]
                if len(mv) == 0:
                    months.append({"m": m, "r": None})
                    continue
                cur = float(mv.iloc[-1])
                r = None if prev_close in (None, 0) else round((cur - prev_close) / prev_close * 100, 2)
                months.append({"m": m, "r": r})
                prev_close = cur
            # 年度報酬：年底收盤 vs 前一年底收盤（資料不足則用年內首末）
            year_close = float(ym.iloc[-1])
            if base:
                annual = round((year_close - base) / base * 100, 2)
            else:
                first = float(ym.iloc[0])
                annual = round((year_close - first) / first * 100, 2)
            cpi = cpi_by_year.get(yr)
            years.append({"year": yr, "annual": annual, "months": months,
                          "cpi": cpi["value"] if cpi else None,
                          "cpi_period": cpi["period"] if cpi else None,
                          "cpi_full_year": cpi["full_year"] if cpi else False})
        return jsonify(ok=True, years=years)
    except Exception as e:
        return jsonify(ok=False, error=str(e))


@app.route("/api/market-status")
@guard
def api_market_status():
    """首頁狀態列：今天是否開盤（讀官方休市日曆）＋現在是否盤中。"""
    return jsonify(_market_status())


def _run_macro_job(job_id, params):
    job = JOBS[job_id]
    try:
        job["status"] = "沖泡總經數據中...（首次約需半分鐘）"
        data = _macro_data()
        job.update(status="done", **data)
    except Exception as e:
        job.update(status="error", error=str(e))


# ---- 長期成長股列表 ----------------------------------------------------
# ⚠️⚠️ 這份資料**不在線上計算**，由本機 `長期成長股列表.py` 算好、隨程式部署。
#      原因：線上沒有 `cache/backtest/` 的十年資料，也沒有公司行為資料庫 ——
#      官方因子還原只能在本機做。而且十年報酬變動極慢，每天重算沒有意義。
#      📌 更新流程：本機重跑腳本 → `growth_seed.json` 更新 → 部署。
#      **忘了重跑，網站顯示的就是舊數字**，所以頁面一定要顯示 as_of。
GROWTH_SEED_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "growth_seed.json")
_GROWTH_CACHE = None


def get_growth():
    """讀取長期成長股種子檔。⚠️ 純讀檔 —— 不連網、不計算、不寫入。"""
    global _GROWTH_CACHE
    if _GROWTH_CACHE is None:
        try:
            with open(GROWTH_SEED_FILE, encoding="utf-8") as f:
                _GROWTH_CACHE = json.load(f)
        except Exception as exc:
            # ⚠️ 不要回空清單假裝沒事 —— 那會顯示成「查無資料」，
            #    看起來像正常結果，實際上是檔案沒部署上去。
            _GROWTH_CACHE = {"error": "找不到 growth_seed.json（%s）"
                                      % type(exc).__name__}
    return _GROWTH_CACHE


@app.route("/api/growth")
def api_growth():
    """長期成長股列表。公開唯讀，資料隨程式部署（見 `get_growth`）。"""
    d = get_growth()
    if d.get("error"):
        return jsonify(error=d["error"]), 503
    # 個股頁只涵蓋目前市值前 300 大；十年榜有已掉出的股票，只替有頁面的代號加連結。
    # ⚠️ 只讀快取（過期也用），不能為了加連結在使用者請求裡連網。
    top = _load_cache("top_stocks_v4.json", None) or []
    d = dict(d, stock_pages=[str(row[0]) for row in top[:300]])
    return jsonify(_stamp_name_en_tree(d))


@app.route("/api/industries")
@guard
def api_industries():
    """產業強弱排名、四象限與產業內領先股；只讀背景快取。"""
    data = get_industry_analysis()
    if not data.get("industries"):
        return jsonify(ok=False, error="產業分析正在背景建立中"), 503
    return jsonify(ok=True, **_stamp_name_en_tree(data))


@app.route("/api/breakout-structure")
@guard
def api_breakout_structure():
    """六個月～五年的飆股結構候選；型態僅為附加分類，唯讀離線回測種子。"""
    data = get_breakout_structure_screen(
        request.args.get("period", "5y"),
        request.args.get("status", "all_stages"),
        request.args.get("pattern", "all"),
        request.args.get("industry", ""),
    )
    if not data.get("universe"):
        return jsonify(ok=False, error="飆股結構資料尚未建立"), 503
    return jsonify(ok=True, **data)


@app.route("/api/breakout-structure/diagnose")
@guard
def api_breakout_structure_diagnose():
    """Explain one stock's structure/filter decision without fetching the network."""
    code = str(request.args.get("code") or "").strip()
    if not re.fullmatch(r"\d{4,6}", code):
        return jsonify(ok=False, error="請輸入有效股票代號"), 400
    data = get_breakout_structure_diagnostic(
        code,
        request.args.get("period", "5y"),
        request.args.get("status", "all_stages"),
        request.args.get("pattern", "all"),
    )
    return jsonify(ok=True, **_stamp_name_en_tree(data))


@app.route("/api/eps-forecast-coverage")
@guard
def api_eps_forecast_coverage():
    return jsonify(ok=False, error="authentication required"), 401


@app.route("/eps-forecast-coverage")
def eps_forecast_coverage_page():
    html = r"""<!doctype html><html lang="zh-Hant-TW"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>台股 EPS 預估覆蓋｜Stock Coffee</title>
<style>
:root{--milk:#f3ebdd;--foam:#fffaf2;--grounds:#dfd0bd;--espresso:#33241a;--mocha:#735943;--caramel:#8a4f2d;--green:#2f4a3a}
*{box-sizing:border-box}body{margin:0;background:var(--milk);color:var(--espresso);font-family:-apple-system,BlinkMacSystemFont,"PingFang TC","Noto Sans TC",sans-serif}
main{max-width:1180px;margin:auto;padding:24px 18px 70px}.top{display:flex;justify-content:space-between;gap:12px}.top a,.sym a,td a{color:var(--caramel);font-weight:800;text-decoration:none}
.hero,.panel,.stat{background:var(--foam);border:1px solid var(--grounds);border-radius:var(--radius-container)}.hero,.panel{padding:18px;margin-top:16px}.hero h1{margin:0 0 8px}.hero p{color:var(--mocha);line-height:1.7}
.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:14px 0}.stat{padding:14px}.stat small{display:block;color:var(--mocha);font-weight:700}.stat b{display:block;font-size:24px;margin-top:4px}
.table-wrap{overflow:auto;border:1px solid var(--grounds);border-radius:var(--radius-container)}table{width:100%;border-collapse:collapse;min-width:820px;background:var(--foam)}th,td{padding:10px 12px;border-bottom:1px solid var(--grounds);font-size:13px;text-align:left;white-space:nowrap}th{background:#f7f0e3;color:var(--mocha);position:sticky;top:0}.ok{color:var(--green);font-weight:800}.miss{color:#9a574c;font-weight:800}.sym{font-weight:900}.locked{padding:22px;text-align:center;color:var(--mocha)}
.controls{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin-bottom:12px}.controls label{font-size:13px;font-weight:700;color:var(--mocha)}.controls select{min-height:42px;max-width:100%;padding:0 12px;border:1px solid var(--grounds);border-radius:var(--radius-element);background:var(--foam);color:var(--espresso);font:inherit}.status{font-size:13px;color:var(--mocha);line-height:1.7;margin:8px 0 12px}
@media(max-width:700px){.stats{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style></head><body><main>
<div class="top"><a href="/search">← 股票查詢</a><a href="/">台股咖啡館</a></div>
<section class="hero"><h1>台股 EPS 預估覆蓋</h1><p>登入後才可查看市值前 300 大台股的未來年度 EPS 預估覆蓋與來源。 每小時檢查缺漏與過期資料，已覆蓋的預估滿 24 小時重新排入更新；來源失敗保留舊值，月初全量重審（停機後補跑）。</p></section>
<p><a href="/eps-data-status">查看實際季度 EPS 完整度 →</a></p>
<div id="locked" class="panel locked">正在確認登入狀態…</div>
<div id="privateContent" hidden>
<div class="stats"><div class="stat"><small>已抓到</small><b id="covered">—</b></div><div class="stat"><small>尚無資料</small><b id="missing">—</b></div><div class="stat"><small>總股票數</small><b id="total">—</b></div><div class="stat"><small>覆蓋率</small><b id="pct">—</b></div></div>
<section class="panel"><div class="controls"><label for="capScope">市值範圍 <select id="capScope"><option value="300">前 300 大市值</option><option value="100">前 100 大市值</option><option value="50">前 50 大市值</option></select></label><label for="epsSort">排序 <select id="epsSort"><option value="rank">市值排名</option><option value="cagr">CAGR 由高到低</option></select></label></div><p class="status">未來三年 EPS CAGR＝（末年 EPS ÷ 首年 EPS）^(1/2) − 1，採當年度起最早的連續三個預估年度；各年 EPS 均須大於 0。無法計算者在 CAGR 排序時置於最後。</p><div id="filterSummary" class="status" role="status" aria-live="polite"></div><div class="table-wrap"><table><thead><tr><th>市值排名</th><th>股票</th><th>公司</th><th>狀態</th><th>預估年度</th><th>未來三年 EPS CAGR</th><th>來源</th><th>抓取時間</th></tr></thead><tbody id="rows"><tr><td colspan="8">載入中…</td></tr></tbody></table></div></section>
</div>
</main>
<script>
(function(){
 const esc=s=>String(s??'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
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
  const rows=coverageSelection(DATA,document.getElementById('capScope').value,document.getElementById('epsSort').value);
  coverageStats(rows);
  document.getElementById('rows').innerHTML=rows.map(r=>{const code=esc(r.code),name=esc(r.name),years=esc((r.years||[]).join(' / ')||'—'),state=r.has_data?'<span class="ok">已有預估</span>':'<span class="miss">尚無資料</span>',codeHtml=r.has_data?'<a href="/stock?code='+encodeURIComponent(r.code)+'">'+code+'</a>':code,source=r.source_url?'<a href="'+esc(r.source_url)+'" target="_blank" rel="noopener">'+esc(r.source||'公開來源')+'</a>':esc(r.source||'—');return '<tr><td>#'+esc(r.rank)+'</td><td class="sym">'+codeHtml+'</td><td>'+name+'</td><td>'+state+'</td><td>'+years+'</td>'+coverageCagrCell(r)+'<td>'+source+'</td><td>'+esc(r.fetched_at||'—')+'</td></tr>'}).join('')||'<tr><td colspan="8">目前沒有資料。</td></tr>';
 }
 document.getElementById('capScope').addEventListener('change',render);
 document.getElementById('epsSort').addEventListener('change',render);
 async function load(){
  const version=++LOAD_VERSION;DATA=[];
  const locked=document.getElementById('locked'),content=document.getElementById('privateContent');
  content.hidden=true;locked.hidden=false;
  const client=window.StockCoffeeAccount;
  if(!client){locked.textContent='帳號模組載入中…';return}
  if(!client.isSignedIn()){locked.textContent='請先登入 Stock Coffee 帳戶後再查看台股 EPS 預估。';content.hidden=true;return}
  try{
   const body=await client.api('/tw-eps-coverage'),d=body.data||{};
   if(version!==LOAD_VERSION)return;
   DATA=d.rows||[];render();
   locked.hidden=true;content.hidden=false;
  }catch(e){if(version!==LOAD_VERSION)return;DATA=[];locked.hidden=false;content.hidden=true;locked.textContent=(e&&e.message)||'EPS 預估資料目前無法載入。'}
 }
 window.addEventListener('stockcoffee-auth-changed',load);
 document.addEventListener('DOMContentLoaded',()=>setTimeout(load,0));
 setTimeout(load,600);
})();
</script></body></html>"""
    html = _active_etf_module().add_cafe_navigation(html, "台股")
    return app.response_class(html, mimetype="text/html")


@app.route("/api/stock-detail")
@guard
def api_stock_detail():
    data = get_stock_detail(request.args.get("code"))
    if not data:
        return jsonify(ok=False, error="找不到個股，或歷史價格不足"), 404
    return jsonify(ok=True, **data)


@app.route("/api/macro")
@guard
def api_macro():
    """有資料立即回傳；資料落後則在背景補抓，不讓開頁者久候。"""
    cached = _load_cache(MACRO_CACHE_FILE, None)
    if cached is not None:
        if _macro_refresh_due(cached) and _MACRO_REFRESH_LOCK.acquire(blocking=False):
            def refresh():
                try:
                    _macro_data(force=True)
                finally:
                    _MACRO_REFRESH_LOCK.release()
            threading.Thread(target=refresh, name="macro-on-demand", daemon=True).start()
        return jsonify(cached)
    return _start_job(_run_macro_job, {})


# ---------------- 我的自選股：風控指標 ----------------
#
# ⚠️ 自選股**只存在使用者瀏覽器的 localStorage**（純代號，最多 10 檔）。
#    沒有帳號系統、伺服器不留任何個人資料 —— 這是刻意的取捨：
#    「免註冊、開啟即用」是這個站的賣點，蓋帳號系統等於改變產品性質。
#    代價是換裝置就沒了，這點要誠實告訴使用者，不要假裝有同步。
#
# ⚠️ 只開放**市值前 300 大**。那 300 檔的 130 天收盤本來就有快取，
#    所以波動率／均線／beta 都是純計算、不必額外連網。
#    ATR 與換手率需要高低價／成交量，兩者共用證交所個股月報（最多 10 檔），
#    官方資料不足才改用 FinMind，不會為兩個指標重複下載。

TRADING_DAYS = 252          # 年化用的交易日數


def get_shares_outstanding():
    """{code: 流通股數}。get_top_stocks() 本來就抓了這份資料卻只用來算市值，
    順手存一份給換手率用。"""
    return _load_cache("shares_v1.json", 24 * 7) or {}


def _stock_risk_daily(code):
    """近三個月 OHLCV，供自選股 ATR 與換手率共用，逐檔快取 12 小時。

    證交所個股月報為主；FinMind 備援。抓不到時不寫空快取。
    """
    key = "risk_daily_%s_v2.json" % code
    cached = _load_cache(key, 12)
    if cached is not None:
        return cached
    out = {}

    # 官方月報一次只回一個月；抓本月與前兩月，足夠 ATR14 及 20 日平均換手率。
    now = _tpe_now()
    for back in range(3):
        month_no = now.year * 12 + now.month - 1 - back
        year, month0 = divmod(month_no, 12)
        month = month0 + 1
        try:
            r = requests.get(
                "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY",
                params={"date": "%04d%02d01" % (year, month),
                        "stockNo": code, "response": "json"},
                headers=HEADERS, timeout=30)
            j = r.json()
            fields = j.get("fields", [])
            indexes = {name: fields.index(name) for name in
                       ("日期", "成交股數", "開盤價", "最高價", "最低價", "收盤價")}
            for values in j.get("data", []):
                roc = str(values[indexes["日期"]]).split("/")
                date = "%04d-%02d-%02d" % (int(roc[0]) + 1911,
                                             int(roc[1]), int(roc[2]))

                def num(field):
                    return float(str(values[indexes[field]]).replace(",", ""))

                out[date] = {"open": num("開盤價"),
                             "high": num("最高價"), "low": num("最低價"),
                             "close": num("收盤價"),
                             "volume": num("成交股數")}
        except Exception:
            continue
        time.sleep(0.3)

    # 官方資料不足才走備援，避免同一檔為 ATR 與換手率重複下載。
    if len(out) < 20:
        params = {"dataset": "TaiwanStockPrice", "data_id": code,
                  "start_date": (now - timedelta(days=120)).strftime("%Y-%m-%d")}
        if FINMIND_TOKEN:
            params["token"] = FINMIND_TOKEN
        try:
            r = requests.get("https://api.finmindtrade.com/api/v4/data",
                             params=params, timeout=30)
            r.raise_for_status()
            for row in r.json().get("data", []):
                out[row["date"]] = {
                    "open": float(row["open"]),
                    "high": float(row["max"]), "low": float(row["min"]),
                    "close": float(row["close"]),
                    "volume": float(row["Trading_Volume"]),
                }
        except Exception:
            pass
    if len(out) >= 14:
        out = {k: out[k] for k in sorted(out)}
        _save_cache(key, out)
    return out


def _atr(records, period=14):
    """Wilder ATR。records 為依日期排序的 high/low/close 字典串列。"""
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


def _stock_volume(code):
    """相容舊呼叫：由自選股共用 OHLCV 投影出成交股數。"""
    daily = _stock_risk_daily(code)
    return {date: row.get("volume") for date, row in daily.items()
            if row.get("volume") is not None}


def _relative_strength_scores(history, periods=(20, 60, 120)):
    """以同一股票池計算 1～99 百分位 RS，供風控與後續頁面共用。"""
    result = {str(code): {} for code in history}
    for period in periods:
        returns = {}
        for code, series in history.items():
            clean = pd.Series(series).dropna()
            if len(clean) > period and float(clean.iloc[-period - 1]) > 0:
                returns[str(code)] = (float(clean.iloc[-1]) /
                                      float(clean.iloc[-period - 1]) - 1) * 100
        ranks = pd.Series(returns).rank(method="average", ascending=True)
        total = len(ranks)
        for code, rank in ranks.items():
            result.setdefault(code, {})["rs%d" % period] = int(round(
                99 if total == 1 else 1 + (float(rank) - 1) / (total - 1) * 98))
    return result


def analyze_watchlist(codes):
    """算自選股的五個風險指標。任何一項算不出來就給 None，不影響其他項。"""
    codes = [c for c in codes if c][:5]
    if not codes:
        return []
    info = {s[0]: (s[1], s[3]) for s in get_top_stocks(300)}
    codes = [c for c in codes if c in info]        # 只收前 300 大
    if not codes:
        return []

    # RS 必須和同一個股票池比較，不能只拿使用者選的五檔互相比。
    full_history = get_price_history(list(info), sessions=130)
    hist = {c: full_history.get(c) for c in codes}
    rs_scores = _relative_strength_scores(full_history)
    structures = get_breakout_structures(codes)
    shares = get_shares_outstanding()
    taiex = get_taiex_history()
    tx_ret = taiex.pct_change().dropna() if len(taiex) else None

    out = []
    for c in codes:
        name, ind = info[c]
        s = hist.get(c)
        try:
            daily = _stock_risk_daily(c)
        except Exception:
            daily = {}
        raw_daily_frame = pd.DataFrame.from_dict(daily, orient="index") if daily else pd.DataFrame()
        adjusted_daily = adjust_ohlcv_frame(raw_daily_frame, c) if len(raw_daily_frame) else raw_daily_frame
        records = adjusted_daily.to_dict("records") if len(adjusted_daily) else []
        # 官方 OHLC 可能比全市場收盤快取新一天；合併後讓卡片價格、均線與 ATR 同日。
        if daily:
            extra_close = pd.Series({pd.Timestamp(k): float(v["close"])
                                     for k, v in daily.items() if v.get("close") is not None})
            if len(extra_close):
                extra_close = adjust_close_series(extra_close, c)
                s = pd.concat([s, extra_close]) if s is not None else extra_close
                s = s.groupby(level=0).last().sort_index()
        row = {"code": c, "name": name, "industry": ind,
               "vol": None, "trend": None, "turnover": None, "beta": None,
               "atr": None, "atr_pct": None, "close": None,
               "price_date": max(daily) if daily else "",
               "highs": [{"date": pd.Timestamp(k).strftime("%Y-%m-%d"),
                           "high": (None if pd.isna(v) else float(v))}
                          for k, v in (adjusted_daily["high"].items()
                                      if "high" in adjusted_daily else [])]}
        row.update(rs20=rs_scores.get(c, {}).get("rs20"),
                   rs60=rs_scores.get(c, {}).get("rs60"),
                   rs120=rs_scores.get(c, {}).get("rs120"),
                   structure=structures.get(c, {}))
        if s is not None and len(s) >= 60:
            row["close"] = round(float(s.iloc[-1]), 2)
            ret = s.pct_change().dropna()
            half = ret.tail(130)                    # 近半年 ≈ 130 個交易日
            if len(half) >= 30:
                row["vol"] = round(float(half.std()) * (TRADING_DAYS ** 0.5) * 100, 1)
            mas = compute_mas(s)
            try:
                m = {p: float(mas[p].iloc[-1]) for p in (5, 10, 20, 60)}
                if not any(math.isnan(v) for v in m.values()):
                    if m[5] > m[10] > m[20] > m[60]:
                        row["trend"] = "strong_bull"
                    elif m[5] > m[10] > m[20]:
                        row["trend"] = "bull"
                    elif m[5] < m[10] < m[20] < m[60]:
                        row["trend"] = "strong_bear"
                    elif m[5] < m[10] < m[20]:
                        row["trend"] = "bear"
                    else:
                        row["trend"] = "mixed"
            except Exception:
                pass
            if tx_ret is not None and len(tx_ret):
                try:
                    j = ret.tail(130).to_frame("s").join(
                        tx_ret.tail(130).to_frame("m"), how="inner").dropna()
                    if len(j) >= 30 and float(j["m"].var()) > 0:
                        row["beta"] = round(float(j["s"].cov(j["m"]) / j["m"].var()), 2)
                except Exception:
                    pass
        # ATR 與換手率共用同一份官方 OHLCV；失敗不能影響其他三項指標。
        try:
            atr = _atr(records, 14)
            if atr is not None:
                row["atr"] = round(float(atr), 2)
                last_close = float(records[-1]["close"])
                if last_close > 0:
                    row["atr_pct"] = round(float(atr) / last_close * 100, 2)
            sh = shares.get(c)
            if sh and records:
                recent = [r.get("volume") for r in records[-20:]
                          if r.get("volume") is not None]
                if recent:
                    row["turnover"] = round(
                        sum(recent) / len(recent) / sh * 100, 2)
        except Exception:
            pass
        out.append(row)
    _stamp_name_en_tree(out)
    return out


@app.route("/api/watchlist")
@guard
def api_watchlist():
    """自選股風控指標。最多 10 檔，限市值前 300 大。"""
    codes = [c.strip() for c in (request.args.get("codes", "") or "").split(",")
             if c.strip()][:5]
    if not codes:
        return jsonify(ok=True, rows=[])
    try:
        return jsonify(ok=True, rows=analyze_watchlist(codes))
    except Exception as e:
        return jsonify(ok=False, error=str(e)[:150]), 200


@app.route("/api/stocklist")
@guard
def api_stocklist():
    """前300大股票清單供推播下拉選單"""
    try:
        stocks = get_top_stocks(300)
        return jsonify([{"code": s[0], "name": s[1], "name_en": _stock_parts(s)[4],
                         "industry": s[3] if len(s) > 3 else "-"}
                        for s in stocks])
    except Exception as e:
        return jsonify([]), 200


@app.route("/alerts")
def retired_alerts_page():
    """到價提醒已下架；舊連結與 PWA 捷徑一律回台股首頁。"""
    return redirect(_market_href("/"), code=301)


@app.route("/sw.js")
def service_worker():
    js = """
const STATIC_CACHE = 'stock-coffee-static-v1';
const STATIC_FILES = ['/offline', '/icon-192.png?v=3', '/icon-512.png?v=3',
                      '/icon-maskable-512.png?v=1', '/apple-touch-icon.png?v=3'];

self.addEventListener('install', function(e){
  e.waitUntil(caches.open(STATIC_CACHE).then(function(c){ return c.addAll(STATIC_FILES); }));
});
self.addEventListener('activate', function(e){
  e.waitUntil(Promise.all([
    caches.keys().then(function(keys){
      return Promise.all(keys.filter(function(k){
        return k.indexOf('stock-coffee-static-') === 0 && k !== STATIC_CACHE;
      }).map(function(k){ return caches.delete(k); }));
    }),
    self.clients.claim(),
    /* 到價推播已下架：移除舊的推播訂閱與未讀暫存 */
    self.registration.pushManager && self.registration.pushManager.getSubscription()
      .then(function(sub){ return sub && sub.unsubscribe(); }).catch(function(){}),
    caches.delete('push-msgs')
  ]));
});
self.addEventListener('message', function(e){
  if (e.data && e.data.type === 'SKIP_WAITING') self.skipWaiting();
});

/* HTML 與所有 /api/ 都先走網路，避免過期行情、過期 App token 或舊篩選結果。
   只有整個網路失敗時，頁面導覽才退回不含任何行情的離線說明頁。 */
self.addEventListener('fetch', function(e){
  if (e.request.method !== 'GET') return;
  const u = new URL(e.request.url);
  if (u.origin !== self.location.origin) return;
  if (e.request.mode === 'navigate') {
    e.respondWith(fetch(e.request).catch(function(){ return caches.match('/offline'); }));
    return;
  }
  if (STATIC_FILES.some(function(p){ return u.pathname === p.split('?')[0]; })) {
    e.respondWith(caches.match(e.request, {ignoreSearch:true}).then(function(hit){
      return hit || fetch(e.request);
    }));
  }
});

"""
    r = app.response_class(js, mimetype="application/javascript")
    # Service Worker 自己不可被長快取，否則瀏覽器無法及時發現新版本。
    r.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    r.headers["Service-Worker-Allowed"] = "/"  # 全站 PWA scope；與 manifest.scope 一致
    return r


@app.route("/offline")
def offline_page():
    """只顯示連線狀態，不呈現舊行情，避免使用者把離線資料誤認為即時資料。"""
    return """<!doctype html><html lang="zh-Hant-TW"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#33241A"><title>目前離線｜台股咖啡館</title>
<style>*{box-sizing:border-box}html{min-height:100%;background:#F1EAD9;overscroll-behavior-y:none}body{margin:0;min-height:100dvh;display:grid;place-items:center;
padding:24px;background:#F1EAD9;color:#33241A;font-family:-apple-system,BlinkMacSystemFont,
'Noto Sans TC',sans-serif}.card{width:min(100%,430px);padding:32px 24px;text-align:center;
background:#FBF6EC;border:1px solid #E4D7C1;border-radius:var(--radius-page);box-shadow:0 14px 34px -20px
rgba(51,36,26,.45)}.cup{font-size:54px}h1{font-size:22px;margin:12px 0}p{color:#6B5540;
line-height:1.8}button{min-height:48px;padding:0 22px;border:0;border-radius:var(--radius-element);background:#C68A3E;
color:white;font-weight:700;font-size:16px}</style></head><body><main class="card"><div class="cup">☕</div>
<h1>目前沒有網路連線</h1><p>為避免把舊資料誤認成即時行情，離線時不顯示股價與篩選結果。恢復連線後請重新載入。</p>
<button onclick="location.reload()">重新連線</button></main></body></html>"""


@app.route("/api/diag")
def api_diag():
    """伺服器端診斷：一次查完「為什麼雲端跟本機不一樣」。

    ⚠️ **最關鍵的是「對外連線」那段。**
    台灣的資料源（證交所、FinMind）很可能**擋機房 IP 或對機房 IP 限流**，
    而那在本機（台灣家用 IP）測是測不出來的 ——
    「本機可以、雲端不行」十之八九就是這個。
    回傳純文字，瀏覽器直接開得起來。
    """
    import io as _io
    import traceback
    out = _io.StringIO()

    def w(line=""):
        out.write(str(line) + "\n")

    tpe = _tpe_now()
    w("=" * 62)
    w("  台股咖啡館 — 伺服器端診斷")
    w("  台北時間 %s   （UTC %s）"
      % (tpe.strftime("%Y-%m-%d %H:%M"), datetime.utcnow().strftime("%H:%M")))
    w("=" * 62)

    w("\n【環境】")
    w("  程式版本         : %s" % APP_VERSION)
    w("  Git commit       : %s（%s）" % (BUILD_COMMIT, BUILD_BRANCH))
    w("  本次服務啟動     : %s" % BUILD_STARTED_AT)
    w("  CACHE_DIR       : %s" % CACHE_DIR)
    w("  磁碟已掛載       : %s" % ("是" if "/opt/render" in CACHE_DIR else
                                   "否 ← 快取每次部署會消失"))
    w("  FINMIND_TOKEN   : %s" % ("已設定" if FINMIND_TOKEN else
                                  "❌ 未設定 ← 免費額度很低，機房 IP 更容易被限流"))
    w("  記憶體           : %s" % (_memory_info() or "讀不到"))
    # ⚠️ 這一段刻意**只印觀察到的事實，不下結論**。
    #    「uptime 很短」可以是剛部署、平台重啟、或 gunicorn --timeout 太短的
    #    重啟迴圈 —— 三者長得一模一樣，靠單次觀察分不出來。
    #    以前這裡直接寫「⚠️ 太短了，可能還在重啟迴圈」，那是替讀的人下了
    #    它根本沒觀察到的結論，會讓人往錯的方向查很久。
    _up = (time.time() - PROCESS_STARTED) / 60
    _now_pid = os.getpid()
    w("  本行程已執行     : %.0f 分鐘（起於台北 %s）"
      % (_up, (tpe - timedelta(minutes=_up)).strftime("%m-%d %H:%M")))
    w("    ↳ 判法：隔 5~10 分鐘再開一次這頁。繼續累加＝正常；又歸零＝真的在重啟，")
    w("      這時比對「歸零的間隔」與 gunicorn --timeout（2026-08-03 那次是 600 對 600）。")
    w("  import 時 PID    : %s" % IMPORT_PID)
    w("  現在的 PID       : %s%s"
      % (_now_pid, "" if _now_pid == IMPORT_PID
         else "  ← 與 import 時不同：import 之後 fork 過，執行緒不會被複製"))
    # ⚠️ 看的是「scheduler」在不在（跑起來之後還會有 startup-prefetch）。
    #    只有 MainThread ＝ 背景執行緒沒跟到這個行程，預抓會安靜地永遠不動。
    w("  背景執行緒       : %s"
      % (", ".join(sorted(t.name for t in threading.enumerate())) or "（讀不到）"))
    w("  背景啟動於 PID   : %s%s"
      % (_BG_PID, "" if _BG_PID == _now_pid
         else "  ← 不等於現在的 PID，背景排程沒有在這個行程裡"))
    w("  ⚠️ 伺服器本地時間 : %s（若不是 UTC，時區相關邏輯要重新檢查）"
      % datetime.now().strftime("%Y-%m-%d %H:%M"))

    w("\n【最近 30 次資料更新】—— 由新到舊，跨部署保留")
    _history = _load_cache(UPDATE_HISTORY_FILE, None) or []
    if not _history:
        w("  尚無紀錄（新版本部署後第一次實際抓取才會寫入）")
    for _row in reversed(_history[-UPDATE_HISTORY_LIMIT:]):
        w("  %(executed_at)s | %(source)s | 最新 %(latest_date)s | %(result)s | %(duration_sec)s 秒" % _row)
        if _row.get("detail"):
            w("    ↳ %s" % _row["detail"])

    w("\n【寫入快取】—— 抓得到卻存不進去也會造成資料不更新")
    try:
        _save_cache("_diag_write_test.json", {"ok": True})
        p = os.path.join(CACHE_DIR, "_diag_write_test.json")
        w("  寫入測試        : %s" % ("✅ 成功" if os.path.exists(p) else "❌ 檔案不存在"))
        _clear_cache("_diag_write_test.json")
    except Exception as e:
        w("  寫入測試        : ❌ %s" % e)
    w("  最近一次寫檔失敗 : %s" % (LAST_SAVE_ERROR["error"] or "無"))
    if LAST_SAVE_ERROR["error"]:
        w("                   檔案 %s，時間 %s"
          % (LAST_SAVE_ERROR["name"], LAST_SAVE_ERROR["at"]))

    # ⚠️ 這一段的重點是「**應該要有的交易日** vs **實際到哪一天**」的比對。
    #    光看「最新 08-03」是看不出有沒有問題的 —— 08-03 是對是錯，
    #    取決於今天幾號、幾點、有沒有休市。要並排才看得出來。
    w("\n【資料現況】—— ⭐ 看的是「該有的」與「實際有的」差多少，不是檔案多新")
    for key, name, sh in (("加權指數", "taiex.json", TW_SETTLE_HOUR),
                          ("融資張數", "margin.json", MARGIN_SETTLE_HOUR)):
        try:
            d = _load_cache(name, 24 * 365) or {}
            exp, got = _expected_last_session(sh), (max(d) if d else "無")
            w("  %-14s : 該有 %s ／ 實際 %s%s（快取 %d 筆，資料公布時間 %02d:00）"
              % (key, exp, got,
                 "" if got >= exp else "  ← ⚠️ 落後", len(d), sh))
        except Exception as e:
            w("  %-14s : 讀取失敗 %s" % (key, e))
    w("  重試退避中       : %s"
      % (", ".join("%s（上次嘗試 %.0f 分鐘前%s）"
                   % (k, (time.time() - v) / 60,
                      "，上次是失敗" if k in _STALE_FAILED else "")
                   for k, v in sorted(_STALE_TRY.items())) or "無"))
    w("    ↳ 落後但沒在抓，多半是還在退避間隔內（失敗 %.0f 分鐘／沒新資料 %.0f 小時）。"
      % (STALE_RETRY_FAIL_MINUTES, STALE_RETRY_HOURS))

    w("\n【對外連線】—— ⭐ 這一段最關鍵，本機測不出來的就是這個")
    tests = [
        ("FinMind 加權指數", lambda: "%d 筆" % len(_finmind_taiex_probe())),
        ("FinMind 融資餘額", lambda: "%d 筆" % len(_finmind_margin_probe())),
        ("證交所 全市場收盤", _probe_twse_day),
        ("證交所 本益比", lambda: "%d 筆" % len(
            _get_json("https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL"))),
        ("證交所 市值清單", lambda: "%d 筆" % len(
            _get_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"))),
    ]
    for label, fn in tests:
        t0 = time.time()
        try:
            w("  ✅ %-20s %-12s（%.1f 秒）" % (label, fn(), time.time() - t0))
        except Exception as e:
            w("  ❌ %-20s %s: %s（%.1f 秒）"
              % (label, type(e).__name__, str(e)[:70], time.time() - t0))

    w("\n【盤中即時報價】—— ⭐ 決定「能不能做盤中功能」的關鍵")
    w("  ⚠️ 本機（台灣家用 IP）打得通，不代表這台伺服器（美國機房 IP）打得通。")
    _mins = tpe.hour * 60 + tpe.minute
    _trading = tpe.weekday() < 5 and 9 * 60 <= _mins <= 13 * 60 + 30
    w("  目前是否盤中     : %s" % ("是" if _trading else "否（延遲數字僅供參考）"))
    try:
        got, lag, took = _mis_probe()
        w("  ✅ 證交所 MIS    : 回 %d 筆（%.1f 秒）" % (got, took))
        w("  ⭐ 資料落後      : %s"
          % ("%.1f 秒" % lag if lag is not None else "拿不到時間戳"))
    except Exception as e:
        w("  ❌ 證交所 MIS    : %s: %s" % (type(e).__name__, str(e)[:90]))
        w("     → 伺服器打不通這個端點，盤中報價會安靜降級成只有收盤價。")
    w("  ⚠️ 「落後」是**最後一筆成交的時間**，不是資料延遲。")
    w("     熱門股幾秒、冷門股可能好幾分鐘沒成交 —— 那不是壞掉，所以欄位標時間戳不標「即時」。")
    w("  ENABLE_QUOTES   : %s（原始值 %r）"
      % ("開" if _quotes_enabled() else "關",
         os.environ.get("ENABLE_QUOTES")))
    # ⚠️ 只印總數是看不出東西的：「有價格」與「問過了但還沒成交」混在一起，
    #    而那正是要分辨的兩種狀態。分開印才能一眼看出補抓有沒有奏效。
    _qok = sum(1 for v in _QUOTE_CACHE.values() if v[1])
    _qno = len(_QUOTE_CACHE) - _qok
    _kinds = {}
    for v in _QUOTE_CACHE.values():
        if v[1]:
            _kinds[v[1].get("kind")] = _kinds.get(v[1].get("kind"), 0) + 1
    w("  報價記憶體快取   : 有價格 %d 檔／連買賣掛單都沒有 %d 檔" % (_qok, _qno))
    w("     價格種類       : %s"
      % (", ".join("%s %d 檔" % (k, n) for k, n in sorted(_kinds.items())) or "無"))
    w("     ⚠️ 幾乎都是 mid（買賣中價）是**正常的**：實測 MIS 的 z 只給「這一盤")
    w("        撮合到的」，連台積電多數時候都是 '-'。deal 很少不代表壞掉。")
    w("     （TTL：有價格 %d 秒、無報價 %d 秒；只放記憶體不寫檔）"
      % (QUOTE_TTL_SEC, QUOTE_EMPTY_TTL_SEC))
    w("  批次設定         : 一次 %d 檔、最多補抓 %d 輪（每輪批次減半）"
      % (MIS_BATCH, MIS_ROUNDS))

    # ⚠️ 這一段是用來分辨「盤中價沒全滿」的幾種成因的。**只印事實，不下結論。**
    if _QUOTE_LAST:
        q = _QUOTE_LAST
        w("\n  ── 上一次抓報價的經過（%s，耗時 %.2f 秒）──" % (q["at"], q["secs"]))
        w("     要 %d 檔：快取命中 %d、實際去問 %d、拿到價格 %d"
          % (q["want"], q["from_cache"], q["asked"], q["got"]))
        for r in q["rounds"]:
            w("     第 %d 輪：批次 %2d、問 %3d 檔 → 有回應但尚無成交 %d、完全沒回 %d"
              % (r["round"], r["batch"], r["asked"], r["no_trade"], r["missing"]))
        w("     跑完仍沒回應 : %d 檔 %s"
          % (q["still_missing_n"], q["still_missing"] or ""))
        w("     ↳ 怎麼讀：**每輪都缺同樣那幾檔、數量不變** → 那些股票 MIS 可能沒有；")
        w("       **缺的數量一輪比一輪少** → 是單次上限，調小 MIS_BATCH；")
        w("       **某一輪整批沒回** → 比較像被限流，調大 MIS_BATCH_PAUSE；")
        w("       **完全沒回 0、卻大量「尚無成交」** → 抓取沒問題，是欄位讀錯了，看下面。")
    if _QUOTE_RAW:
        w("\n  ── 有回應卻沒有 z 的原始欄位（最多 5 筆）──")
        w("     ⚠️ 用來確認價格到底在哪個欄位。z=最近成交、pz=前一盤成交、")
        w("        b=委買、a=委賣、y=昨收（**y 不能拿來當盤中價**）。")
        for it in _QUOTE_RAW:
            w("     %s %s" % (it.get("c"), it.get("n")))
            w("        z=%r pz=%r o=%r h=%r l=%r y=%r"
              % (it.get("z"), it.get("pz"), it.get("o"),
                 it.get("h"), it.get("l"), it.get("y")))
            w("        v=%r tv=%r t=%r" % (it.get("v"), it.get("tv"), it.get("t")))
            w("        b=%r" % (str(it.get("b"))[:60],))
            w("        a=%r" % (str(it.get("a"))[:60],))

    w("\n【預抓狀態】")
    for k, v in PREFETCH_STATE.items():
        w("  %-14s : %s" % (k, v))
    w("  預抓進行中       : %s" % _PREFETCH_LOCK.locked())

    try:
        w(_visitor_stats_mod().format_diag_report().rstrip("\n"))
    except Exception as e:
        w("\n【獨立訪客】讀取失敗：%s" % e)

    w("\n" + "=" * 62)
    w("  把整份輸出貼給 Claude")
    w("=" * 62)
    return app.response_class(out.getvalue(), mimetype="text/plain; charset=utf-8")


def _probe_twse_day():
    """探測最近一個交易日的全市場收盤。

    ⚠️ 不能固定探「昨天」—— 週末或連假會回 0 檔，卻顯示成功，很容易誤判。
    往回找最多 7 天，找到有資料的就回報是哪一天。
    """
    d = _tpe_now()
    for _ in range(7):
        d -= timedelta(days=1)
        if d.weekday() >= 5:
            continue
        got = _twse_day_closes(d.strftime("%Y%m%d"))
        if got:
            return "%d 檔（%s）" % (len(got), d.strftime("%m/%d"))
    raise RuntimeError("往回找 7 天都沒有資料")


def _mis_probe():
    """探測證交所 MIS 即時報價。回傳 (筆數, 落後秒數, 耗時)。

    ⚠️ **只是探測，不是功能。** 台股目前完全沒有盤中資料，
       這支存在的目的是回答一個問題：**這台伺服器打不打得通？**
       美股版能做盤中現價，是因為 Nasdaq 對機房 IP 寬鬆；
       證交所的態度嚴格得多，而且 MIS 是未公開端點、沒有服務承諾。

    ⚠️ MIS 沒有 Referer／cookie 常常回空，所以先開一次首頁拿 session。
    """
    s = requests.Session()
    s.headers.update({**HEADERS, "Referer": "https://mis.twse.com.tw/stock/index.jsp"})
    try:
        s.get("https://mis.twse.com.tw/stock/index.jsp", timeout=10)
    except Exception:
        pass                      # 拿不到 cookie 也照樣試
    t0 = time.time()
    r = s.get("https://mis.twse.com.tw/stock/api/getStockInfo.jsp"
              "?ex_ch=tse_2330.tw|tse_2317.tw&json=1&delay=0", timeout=15)
    took = time.time() - t0
    j = r.json()
    arr = j.get("msgArray") or []
    if not arr:
        raise RuntimeError("回應沒有 msgArray（rtcode=%s）" % j.get("rtcode"))
    lag = None
    try:
        tl = int(arr[0].get("tlong", "0")) / 1000.0
        if tl:
            lag = time.time() - tl
    except Exception:
        pass
    return len(arr), lag, took


def _finmind_taiex_probe():
    """只探測連線，不寫快取。"""
    params = {"dataset": "TaiwanStockPrice", "data_id": "TAIEX",
              "start_date": (_tpe_now() - timedelta(days=10)).strftime("%Y-%m-%d")}
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    r = requests.get("https://api.finmindtrade.com/api/v4/data",
                     params=params, timeout=30)
    j = r.json()
    if not j.get("data"):
        raise RuntimeError("回應沒有 data：%s" % str(j)[:110])
    return j["data"]


def _finmind_margin_probe():
    params = {"dataset": "TaiwanStockTotalMarginPurchaseShortSale",
              "start_date": (_tpe_now() - timedelta(days=10)).strftime("%Y-%m-%d")}
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    r = requests.get("https://api.finmindtrade.com/api/v4/data",
                     params=params, timeout=30)
    j = r.json()
    if not j.get("data"):
        raise RuntimeError("回應沒有 data：%s" % str(j)[:110])
    return j["data"]


@app.route("/api/prefetch")
def api_prefetch():
    """手動觸發預抓（測試、外部 cron 備援、或資料卡住時用）。

    參數：
      ?which=all|stocks|macro    要跑哪些（預設 all）
      ?clear=day|core|all        先清哪些快取再抓（預設不清）
      ?token=                    有設 CRON_TOKEN 時必填

    **資料卡住時的建議用法**：`/api/prefetch?clear=day`
    —— 清掉最近幾天的逐日收盤（最容易被毒化的東西）再重抓。

    | clear | 清掉什麼 | 什麼時候用 |
    |---|---|---|
    | `day`  | 最近 10 天的 `day_*.json` | 個股資料怪怪的、某天缺資料 |
    | `core` | 加權指數／市值清單／本益比 | 大盤停在舊日期 |
    | `all`  | 上面兩者 ＋ 融資／創新高／EPS／營收 | 全面重來（最慢） |

    ⚠️ 清掉的東西都要重抓，`all` 可能要跑十幾分鐘。不確定就先用 `day`。
    """
    token = os.environ.get("CRON_TOKEN", "")
    if token and request.args.get("token") != token:
        return jsonify(ok=False, error="unauthorized"), 401
    which = request.args.get("which", "all")
    clear = (request.args.get("clear") or "").lower()

    cleared = []
    if clear in ("day", "all"):
        # 只清最近 10 天 —— 更早的資料不會變，全清只是白白重抓 130 天
        try:
            for f in sorted(os.listdir(CACHE_DIR))[::-1]:
                if f.startswith("day_") and f.endswith(".json") and len(cleared) < 10:
                    _clear_cache(f)
                    cleared.append(f)
        except Exception:
            pass
    if clear in ("core", "all"):
        for n in FORCE_REFRESH_AT_CLOSE:
            _clear_cache(n)
            cleared.append(n)
    if clear == "all":
        for n in ("margin.json", "newhigh_v2.json", "eps_v3.json",
                  "revenue_v1.json", "home_screen_v2.json", "rs_history_v1.json"):
            _clear_cache(n)
            cleared.append(n)

    def run():
        if which == "macro":
            _prefetch_macro(force=True)   # 手動觸發＝想要最新，強制更新
        else:
            _prefetch_stocks(force=(clear in ("core", "all")))
    threading.Thread(target=run, daemon=True).start()
    return jsonify(ok=True, started=which, cleared=cleared,
                   note="開 /api/prefetch-status 看進度（stage 會一路往下走）")


def _start_job(target, params):
    job_id = str(int(time.time() * 1000))
    JOBS[job_id] = {"status": "啟動中..."}
    threading.Thread(target=target, args=(job_id, params), daemon=True).start()
    return jsonify(job_id=job_id)


@app.route("/api/screen", methods=["POST"])
@guard
def api_screen():
    params = request.get_json() or {}
    if params.get("home_cache"):
        cached = _load_cache("home_screen_v2.json", None) or {}
        result = cached.get("result")
        if result and result.get("status") == "done":
            jid = "home-cache-" + uuid.uuid4().hex[:8]
            JOBS[jid] = dict(result)
            return jsonify(job_id=jid)
    return _start_job(run_screen, params)


@app.route("/api/baro", methods=["POST"])
@guard
def api_baro():
    return _start_job(run_baro, request.get_json() or {})


@app.route("/api/pullback", methods=["POST"])
@guard
def api_pullback():
    return _start_job(run_pullback, request.get_json())


@app.route("/api/leverage", methods=["POST"])
@guard
def api_leverage():
    """00631L 逐月績效。⚠️⚠️ **只讀快取、絕不連網**（抓取在背景預抓 `_lev_fetch_months`）。"""
    try:
        data = get_leverage_monthly()
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    if not data.get("rows"):
        # ⚠️ 資料由背景預抓建立。還沒好的時候要說清楚「在準備」，
        #    不要回 500 或空白 —— 那看起來像壞掉（同 5.4 的原則）。
        return jsonify({"pending": True,
                        "error": "資料準備中，請稍後重新整理"}), 200
    return jsonify(data)


# ⚠️ 舊的 /api/consolidation 已移除（強勢股整理觀察 2026-08-13 下架）。
#    保留這個路由回 410，讓還開著舊頁面的瀏覽器拿到明確答案，而不是 404 或靜默失敗。
@app.route("/api/consolidation", methods=["POST"])
@guard
def api_consolidation_gone():
    return jsonify({"error": "此功能已由『正2 逐月績效』取代"}), 410


@app.route("/api/pro/new-high", methods=["POST"])
@guard
def api_pro_new_high():
    """付費區功能試作；目前只驗證產品價值，尚未接訂閱權限。"""
    return _start_job(run_pro_new_high, request.get_json() or {})


@app.route("/api/deduct", methods=["POST"])
@guard
def api_deduct():
    """均線扣抵法：季線／半年線要幾個交易日才追得上指定價位。

    ⚠️ **只讀既有快取，不連網。** 大盤讀 `taiex.json`，個股讀本來就有的
       130 日全市場收盤 —— 這頁是使用者一按就跑的，不能觸發外部請求。
    只保留「價格停在目標價」的盤整假設；另附十年大盤歷史事件回測。
    """
    p = request.get_json(silent=True) or {}
    code = str(p.get("code") or "").strip().upper()
    try:
        price = float(p.get("price")) if p.get("price") not in (None, "") else None
    except (TypeError, ValueError):
        return jsonify(error="價格格式錯誤"), 400
    if price is not None and price <= 0:
        return jsonify(error="價格要大於 0"), 400

    name, name_en, closes = "", "", []
    if not code or code in ("TAIEX", "INDEX", "大盤"):
        code, name, name_en = "TAIEX", "加權指數", "TAIEX"
        idx = _load_cache("taiex.json", None) or {}
        closes = [idx[d] for d in sorted(idx)][-260:]
    else:
        try:
            hist = get_price_history([code], sessions=130)
        except Exception:
            hist = {}
        s = hist.get(code)
        if s is not None and len(s):
            closes = [float(x) for x in s.tolist()]
        for row in (get_top_stocks(300) or []):
            if row[0] == code:
                name = row[1]
                name_en = _stock_parts(row)[4]
                break
    if len(closes) < max(DEDUCT_MAS):
        return jsonify(error="這檔的歷史收盤不足 %d 個交易日，算不出半年線扣抵"
                             % max(DEDUCT_MAS)), 400

    last = float(closes[-1])
    target = price if price is not None else last
    try:
        with open(DEDUCTION_INDEX_SEED_FILE, encoding="utf-8") as f:
            index_history = json.load(f) or {}
    except Exception:
        index_history = _load_cache("taiex.json", None) or {}
    backtest = _deduction_index_backtest(sorted(index_history.items()))
    return jsonify(
        code=code, name=name or code, name_en=name_en or name or code,
        last=round(last, 2), target=round(target, 2),
        custom_price=price is not None,
        flat=_ma_deduction(closes, target), backtest=backtest,
        max_days=DEDUCT_MAX_DAYS)


@app.route("/api/pro/rs", methods=["POST"])
@guard
def api_pro_rs():
    """付費區 RS 百分位試作；目前尚未接訂閱權限。"""
    return _start_job(run_pro_rs, request.get_json() or {})


@app.route("/api/outperform", methods=["POST"])
@guard
def api_outperform():
    """市值前 300 大近 5／10／20／60 日報酬跑贏加權指數的個股。"""
    return _start_job(run_outperform, {})


@app.route("/api/canslim", methods=["POST"])
@guard
def api_canslim():
    """CAN SLIM 台股版選股；結果快取 6 小時，按「重新計算」才強制重算。"""
    return _start_job(run_canslim, request.get_json() or {})


@app.route("/api/job/<job_id>")
@guard
def api_job(job_id):
    return jsonify(JOBS.get(job_id, {"status": "error", "error": "job not found"}))


@app.route("/me.jpg")
def me_photo():
    """關於我的頭像。⚠️ 換照片時把 <img> 的 ?v= 版本號加一，否則長快取不會更新。"""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "me.jpg")
    if not os.path.exists(p):
        return "", 404
    from flask import send_file
    r = send_file(p, mimetype="image/jpeg")
    r.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return r


@app.route("/icon.png")
def icon():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.png")
    if os.path.exists(p):
        from flask import send_file
        return send_file(p, mimetype="image/png")
    return "", 404


@app.route("/apple-touch-icon.png")
@app.route("/icon-192.png")
@app.route("/icon-512.png")
@app.route("/icon-maskable-512.png")
def pwa_icon():
    """PWA 規格圖示：8-bit RGB、無透明，避免 iPhone 主畫面縮放／底色異常。"""
    name = request.path.rsplit("/", 1)[-1]
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), name)
    if not os.path.exists(p):
        return "", 404
    from flask import send_file
    r = send_file(p, mimetype="image/png")
    r.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return r


@app.route("/manifest.json")
def manifest():
    return jsonify({
        "name": "台股咖啡館",
        "short_name": "台股咖啡館",
        "description": "台股咖啡館：今日市場、強勢股與產業篩選、RS 指數、飆股結構、"
                       "ATR 風控與年化投報率。",
        "start_url": _market_href("/"),
        "id": _market_href("/"),
        # 合併站後品牌首頁 / 與 /us/ 同網域。scope 必須是 "/"，否則從台股
        # App 進首頁或美股會離開 PWA 範圍、冒出瀏覽器網址列。
        "scope": "/",
        "display": "standalone",
        "display_override": ["window-controls-overlay", "standalone"],
        "orientation": "portrait",
        "lang": "zh-Hant-TW",
        "dir": "ltr",
        "categories": ["finance", "productivity"],
        "background_color": "#F1EAD9",
        "theme_color": "#33241A",
        "icons": [
            {"src": _market_href("/icon-192.png?v=3"), "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": _market_href("/icon-512.png?v=3"), "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": _market_href("/icon-maskable-512.png?v=1"), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
            {"src": _market_href("/icon.png"), "sizes": "1024x1024", "type": "image/png", "purpose": "any"},
        ],
        "shortcuts": [
            {"name": "強勢股篩選", "short_name": "強勢股", "url": _market_href("/screener?source=pwa-shortcut"),
             "icons": [{"src": _market_href("/icon-192.png?v=3"), "sizes": "192x192", "type": "image/png"}]},
            {"name": "大盤晴雨表", "short_name": "大盤", "url": _market_href("/?source=pwa-shortcut"),
             "icons": [{"src": _market_href("/icon-192.png?v=3"), "sizes": "192x192", "type": "image/png"}]},
        ],
        "prefer_related_applications": False,
    })


# ---------------- 文章（articles/ 資料夾，新增文章只要丟 .md 檔） ----------------

ARTICLES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "articles")


def _heading_id(text, used):
    import re as _re
    slug = _re.sub(r"<[^>]+>", "", text)
    slug = _re.sub(r"[^\w]+", "-", slug, flags=_re.UNICODE).strip("-") or "section"
    if slug[0].isdigit():
        slug = "s-" + slug
    base, n = slug, 2
    while slug in used:
        slug = "%s-%s" % (base, n)
        n += 1
    used.add(slug)
    return slug


def _md_to_html(md):
    """極簡 Markdown 轉 HTML：## 標題、**粗體**、- 清單、段落、連結。"""
    import html as _html
    import re as _re
    out, in_ul, used_ids = [], False, set()
    for raw in md.split("\n"):
        line = _html.escape(raw.rstrip())
        line = _re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", line)
        # 外部連結另開分頁；站內連結（/ 開頭）留在同一個分頁。
        # ⚠️⚠️ **兩者必須用同一條規則一次處理，而且連結文字不能含中括號。**
        #    2026-08-07 修：原本拆成兩條 sub，外部連結那條先跑。
        #    同一行裡「先站內、後外部」時（例：`[A](/)是[B](https://…)`），
        #    `\[(.+?)\]` 會回溯吃掉中間整段，把 `A](/)是[B` 當成連結文字 ——
        #    畫面上就會看到多出來的 `](/)是[` 符號。美股版同一個 bug 一起修。
        def _link(m):
            text, url = m.group(1), m.group(2)
            if url.startswith("/"):
                return '<a href="%s">%s</a>' % (url, text)
            return '<a href="%s" target="_blank" rel="noopener">%s</a>' % (url, text)

        line = _re.sub(r"\[([^\[\]]+)\]\((https?://[^\s)]+|/[^\s)]*)\)", _link, line)
        if line.startswith("### "):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            out.append('<h4 id="%s">%s</h4>' % (_heading_id(line[4:], used_ids), line[4:]))
        elif line.startswith("## "):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            out.append('<h3 id="%s">%s</h3>' % (_heading_id(line[3:], used_ids), line[3:]))
        elif line.startswith("- "):
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append("<li>" + line[2:] + "</li>")
        elif not line.strip():
            if in_ul:
                out.append("</ul>")
                in_ul = False
        else:
            if in_ul:
                out.append("</ul>")
                in_ul = False
            out.append("<p>" + line + "</p>")
    if in_ul:
        out.append("</ul>")
    return "\n".join(out)


def _load_articles(lang="zh"):
    """讀文章並解析 front-matter（title/tag/date/summary）。
    lang="zh" → articles/*.md；lang="en" → articles/en/*.md（同檔名對應同一篇）。
    依檔名編號「由小到大」排序：010 在最上面，數字越大越後面。
    建議編號間隔 10（010/020/030…），日後要插隊只需用 015 這種中間值。
    英文版缺檔時自動回退中文，不會空白。"""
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
            if len(parts) >= 3:
                for ln in parts[1].strip().split("\n"):
                    if ":" in ln:
                        k, v = ln.split(":", 1)
                        meta[k.strip()] = v.strip()
                body = parts[2]
        # ⚠️⚠️ **`slug` 是對外的正式網址，`id` 只是檔名。**
        #    2026-08-07 之前 canonical、hreflang 與 sitemap 全都用 id
        #    （百分比編碼的中文），所以 front-matter 設了 slug 也等於沒設 ——
        #    乾淨網址開得起來，但 canonical 指回中文網址，等於自己宣告那不是正式網址。
        #    現在一律用 slug；沒設 slug 的自動退回 id，**舊網址照樣連得到**
        #    （`_find_article` 兩種都比對），只是 canonical 會指向 slug 版本。
        items.append({
            "id": fn[:-3],
            "slug": meta.get("slug", "") or fn[:-3],
            "title": meta.get("title", fn[:-3]),
            "tag": meta.get("tag", "文章"),
            "date": meta.get("date", ""),
            "updated": meta.get("updated", "") or meta.get("date", ""),
            "summary": meta.get("summary", ""),
            "html": _md_to_html(body.strip()),
        })
    return items


@app.route("/api/quote-more")
@guard
def api_quote_more():
    """再抽一張：從尚未出現過的名言中隨機挑一張，回傳渲染好的卡片 HTML。
    ?seen=3,4,12 為已顯示的編號（1-based）。

    ⚠️ **抽卡範圍要跟著今天的盤勢**，只限「當前階段 ＋ 通用」。
       全庫隨機的話，下跌盤可能抽到「順勢而為」「持有贏家」，
       跟上方的市場狀態直接打架 —— 首頁好不容易建立的一致性會破功。

    ⚠️ 池子一律用**中文**名言算索引（英文檔的主題是英文），
       否則中英會挑到不同的卡。
    """
    import random
    seen = set()
    for s in (request.args.get("seen", "") or "").split(","):
        s = s.strip()
        if s.isdigit():
            seen.add(int(s))
    lang = "en" if request.args.get("lang") == "en" else "zh"
    cards, _ = _quote_set(lang)

    phase, _c, _d = market_regime_cached()
    tags = list(REGIME_TAGS.get(phase or "", [])) + list(GENERIC_TAGS)
    pool = [i for i, c in enumerate(QUOTES)
            if c[1] in tags and i < len(cards) and (i + 1) not in seen]
    if not pool:                      # 該階段抽完了，就不再往全庫擴散
        return jsonify(done=True)
    idx = random.choice(pool)
    author, tag, lines = cards[idx]
    q = {"author": author, "tag": tag, "lines": lines,
         "no": idx + 1, "total": len(cards)}
    return jsonify(html=_quote_card_html(q, extra=True), no=q["no"],
                   remain=len(pool) - 1)


@app.route("/api/articles")
@guard
def api_articles():
    """文章清單＋內容（量小，一次回傳；前端點開即顯示）。?lang=en 取英文版。"""
    lang = "en" if request.args.get("lang") == "en" else "zh"
    return jsonify(_load_articles(lang))


SITE_URL = "https://stock-coffee.com"


def _public_base_path():
    """Merged-gateway prefix for this market (`/tw`). Empty when SITE_URL is the old apex."""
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
    return host_path or "stock-coffee.com"


def _apply_market_home_placeholders(html):
    return (html
            .replace("__HOME_HREF__", _market_href("/"))
            .replace("__SITE_ORIGIN__", SITE_URL.rstrip("/"))
            .replace("__US_CAFE_URL__", US_URL or "/us/")
            .replace("__BUY_ME_A_COFFEE_URL__", html_escape(BUY_ME_A_COFFEE_URL, quote=True))
            .replace("__MARKET_SWITCH_HREF__", US_URL or "/us/"))


# ---------------- SEO：文章獨立網址（伺服器端渲染，讓搜尋引擎讀得到） ----------------
# App 本體是單頁式的（只有 "/"），爬蟲看不到藏在 JS 裡的文章。
# 這裡另外提供純 HTML 的文章頁：/article/<id>（中）與 /en/article/<id>（英），
# 內容與文章區完全相同，但每篇有自己的網址、標題、描述與結構化資料。
ARTICLE_PAGE = r"""<!DOCTYPE html>
<html lang="__LANG__">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>__TITLE__</title>
<meta name="description" content="__DESC__">
<link rel="canonical" href="__URL__">
__ALTS__
<meta name="robots" content="index, follow, max-image-preview:large">
<meta property="og:type" content="article">
<meta property="og:site_name" content="台股咖啡館 Stock Coffee">
<meta property="og:url" content="__URL__">
<meta property="og:title" content="__TITLE__">
<meta property="og:description" content="__DESC__">
<meta property="og:image" content="__SITE__/icon.png">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="__TITLE__">
<meta name="twitter:description" content="__DESC__">
<meta name="twitter:image" content="__SITE__/icon.png">
<meta name="google-adsense-account" content="ca-pub-4558422800482658">
<meta name="theme-color" content="#33241A">
<link rel="icon" href="__SITE__/icon.png?v=4" type="image/png" sizes="any">
<link rel="shortcut icon" href="__SITE__/icon.png?v=4" type="image/png">
<link rel="apple-touch-icon" href="__SITE__/icon.png">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+TC:wght@400;500;700&family=Noto+Serif+TC:wght@500;700;900&display=swap" rel="stylesheet" media="(min-width:761px)">
<script>
/* 文章頁與文章索引頁也要有 AdSense 網站程式碼。
   但 iPhone 主畫面 PWA／TWA 仍刻意不載入，與主 App 的政策一致。 */
(function(){
  try {
    var inApp = window.matchMedia('(display-mode: standalone)').matches
             || window.matchMedia('(display-mode: fullscreen)').matches
             || window.navigator.standalone === true
             || document.referrer.indexOf('android-app://') === 0;
    if (inApp) return;
    var s = document.createElement('script');
    s.async = true;
    s.src = 'https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=ca-pub-4558422800482658';
    s.crossOrigin = 'anonymous';
    document.head.appendChild(s);
  } catch (e) {}
})();
</script>
<script type="application/ld+json">__JSONLD__</script>
<style>
  :root{ --milk:#F1EAD9; --foam:#FBF6EC; --grounds:#E4D7C1;
         --espresso:#33241A; --mocha:#6B5540; --caramel:#C68A3E; --caramel-2:#A56C24; }
  *{ box-sizing:border-box; }
  html{ min-height:100%; background:var(--milk); overscroll-behavior-y:none; }
  body{ margin:0; min-height:100vh; min-height:100dvh; background:var(--milk); color:var(--espresso);
        font-family:-apple-system,BlinkMacSystemFont,"PingFang TC","Noto Sans TC",
                    "Microsoft JhengHei",sans-serif; line-height:1.95; }
  .top{ background:var(--espresso); color:var(--foam);
        padding:calc(12px + env(safe-area-inset-top)) 18px 12px;
        display:flex; align-items:center; justify-content:space-between; gap:12px; }
  .top a{ color:var(--foam); text-decoration:none; font-weight:700; }
  .top .go{ border:1.5px solid var(--caramel); color:#F0C88A; border-radius:var(--radius-full);
            padding:5px 14px; font-size:13px; white-space:nowrap; }
  main{ max-width:760px; margin:0 auto; padding:22px 18px calc(60px + env(safe-area-inset-bottom)); }
  .art-main{ min-width:0; }
  .art-aside{ display:none; }
  .crumb{ font-size:12.5px; color:var(--mocha); margin-bottom:14px; }
  .crumb a{ color:var(--caramel-2); text-decoration:none; }
  .tag{ display:inline-block; font-size:12px; font-weight:700; color:#fff;
        background:var(--caramel); border-radius:var(--radius-full); padding:3px 12px; }
  h1{ font-size:27px; font-weight:900; letter-spacing:.02em; margin:14px 0 8px; line-height:1.45; }
  .meta{ font-size:12.5px; color:var(--mocha); margin-bottom:6px; }
  .summary{ font-size:15.5px; color:var(--mocha); background:var(--foam);
            border:1.5px solid var(--grounds); border-left:4px solid var(--caramel);
            border-radius:0 var(--radius-container) var(--radius-container) 0; padding:12px 16px; margin:16px 0 26px; }
  article{ font-size:16.5px; }
  article h2{ font-size:19px; font-weight:800; margin:34px 0 10px;
              border-left:4px solid var(--caramel); padding-left:10px; }
  article h3{ font-size:16.5px; font-weight:800; margin:24px 0 8px; color:var(--caramel-2); }
  article p{ margin:12px 0; }
  article ul{ padding-left:22px; }
  article li{ margin:7px 0; }
  article a{ color:var(--caramel-2); }
  article b,article strong{ color:var(--espresso); }
  .more{ margin-top:44px; border-top:1.5px solid var(--grounds); padding-top:22px; }
  .more h2{ font-size:16px; margin:0 0 12px; }
  .more ul{ list-style:none; padding:0; margin:0; }
  .more li{ margin:0 0 9px; }
  .more a{ color:var(--caramel-2); text-decoration:none; font-weight:600; }
  .cta{ display:block; text-align:center; margin-top:34px; background:var(--caramel);
        color:#fff; font-weight:800; text-decoration:none; border-radius:var(--radius-full); padding:14px; }
  footer{ margin-top:30px; font-size:12px; color:var(--mocha); text-align:center; line-height:1.9; }
  footer a{ color:var(--caramel-2); }
  .art-toc,.art-tools{ background:var(--foam); border:1.5px solid var(--grounds);
        border-radius:var(--radius-container); padding:14px 16px; margin:0 0 12px; }
  .art-toc h2,.art-tools h2{ font-size:13px; font-weight:800; margin:0 0 10px;
        letter-spacing:.08em; color:var(--mocha); border:0; padding:0; }
  .art-toc ol{ list-style:none; padding:0; margin:0; }
  .art-toc li{ margin:0 0 8px; }
  .art-toc a{ color:var(--espresso); text-decoration:none; font-size:13.5px; line-height:1.5; }
  .art-toc a:hover{ color:var(--caramel-2); }
  .art-tools a{ display:block; color:var(--caramel-2); text-decoration:none;
        font-size:13.5px; font-weight:700; padding:6px 0; }
  @media(min-width:1024px){
    body.art-detail main{
      max-width:1100px; display:grid;
      grid-template-columns:minmax(0,760px) minmax(220px,280px);
      grid-template-areas:"main aside" "more aside" "foot foot";
      column-gap:28px; align-items:start;
    }
    body.art-detail .art-main{ grid-area:main; max-width:760px; }
    body.art-detail .art-aside{
      display:block; grid-area:aside; position:sticky; top:18px; align-self:start;
    }
    body.art-detail .more{ grid-area:more; }
    body.art-detail footer{ grid-area:foot; }
    body.art-list main{ max-width:1180px; }
    body.art-list .alist{
      display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; padding:0;
    }
    body.art-list .alist li{ margin:0; height:100%; }
  }
  /* 桌機文章頁沿用主站桌機的咖啡館品牌列、島嶼色票與卡片（美股文章頁同一份）；手機維持深色頂欄。 */
  @media(min-width:761px){
    :root{ --milk:#EFE7D8; --foam:#FFFAF2; --grounds:rgba(47,62,48,.12); --espresso:#1F2A22;
           --mocha:#4A574D; --caramel:#7A4A2B; --caramel-2:#3D5A45; --shadow:0 18px 40px rgba(60,42,20,.08); }
    body{ background:radial-gradient(1200px 600px at 10% -10%,#F6EFE2 0%,transparent 55%),
                     radial-gradient(900px 500px at 100% 0%,#E8DCC6 0%,transparent 50%),var(--milk);
          font-family:"Noto Sans TC",-apple-system,BlinkMacSystemFont,"PingFang TC","Microsoft JhengHei",sans-serif; }
    .top{ height:72px; padding:0 16px; background:var(--milk); color:var(--espresso); }
    .top a{ color:var(--espresso); }
    .top>a:first-child{ font:800 20px/1.1 "Noto Serif TC",serif; }
    .top .go{ display:inline-flex; align-items:center; height:46px; padding:0 17px; border:1.5px solid var(--grounds);
              border-radius:var(--radius-full); background:var(--foam); color:var(--caramel-2);
              font:800 14px "Noto Serif TC",serif; box-shadow:0 6px 16px -6px rgba(51,36,26,.35); }
    .top .go:hover{ background:var(--caramel); border-color:var(--caramel); color:#fff; }
    h1,article h2,.more h2{ font-family:"Noto Serif TC",serif; }
    article h3{ color:var(--caramel); }
    .summary{ border:0; border-left:4px solid var(--caramel); box-shadow:var(--shadow); }
    .art-toc,.art-tools,body.art-list .alist li{ border:0; border-radius:var(--radius-page); box-shadow:var(--shadow); background:var(--foam); }
    body.art-list .alist .t{ margin-right:8px; }
    .cta{ border-radius:var(--radius-container); background:linear-gradient(135deg,var(--caramel),var(--caramel-2));
          box-shadow:0 12px 26px -12px rgba(122,74,43,.6); font-family:"Noto Serif TC",serif; letter-spacing:.08em; }
  }
  @media(min-width:1024px){
    /* 品牌列與主站 #appTopbar 同為 125% 桌機比例；正文維持原本閱讀字級。 */
    .top{ zoom:1.25; }
  }
</style>
</head>
<body class="__BODYCLASS__">
<div class="top">
  <a href="__HOME__">☕ __BRAND__</a>
  <a class="go" href="__HOME__">__CTA__</a>
</div>
<main>
  <div class="art-main">
  <nav class="crumb"><a href="__HOME__">__BRAND__</a> › <a href="__LIST__">__LISTNAME__</a> › __CRUMB__</nav>
  <span class="tag">__TAG__</span>
  <h1>__H1__</h1>
  <div class="meta">__DATE__</div>
  <div class="summary">__SUMMARY__</div>
  <article>__BODY__</article>
  <a class="cta" href="__HOME__">__CTA2__</a>
  </div>
  <aside class="art-aside">__ASIDE__</aside>
  <div class="more">
    <h2>__MORE__</h2>
    <ul>__MORELIST__</ul>
  </div>
  <footer>
    __FOOT__<br>
    <a href="/privacy">__PRIV__</a> · <a href="mailto:seer51000@gmail.com?subject=Stock%20Coffee%20Feedback">__CONTACT__</a>
  </footer>
</main>
<script>
/* 分類篩選：只是隱藏不符合的項目，內容仍在 HTML 裡（搜尋引擎照樣讀得到） */
function filterArt(sel){
  var v = sel.value;
  var list = sel.closest('main') || document;
  list.querySelectorAll('li[data-tag]').forEach(function(li){
    li.style.display = (!v || li.getAttribute('data-tag') === v) ? '' : 'none';
  });
}

</script>
</body>
</html>"""


def _article_strings(lang):
    if lang == "en":
        return dict(brand="Stock Coffee", listname="Articles", more="More articles",
                    cta="Open the app", cta2="Try the screener — free, no sign-up →",
                    priv="Privacy Policy", contact="Contact",
                    foot="Stock Coffee · A free Taiwan stock screener. "
                         "Nothing here is investment advice.",
                    site="Stock Coffee")
    return dict(brand="台股咖啡館", listname="投資教學", more="其他文章",
                cta="開啟選股工具", cta2="免費試用選股工具，免註冊 →",
                priv="隱私權政策", contact="聯絡我們",
                foot="台股咖啡館 Stock Coffee · 免費台股選股工具。本站內容不構成任何投資建議。",
                site="台股咖啡館")


ARTICLE_TOOL_LABELS = {
    "/": ("今日市場", "Today's market"),
    "/screener": ("強勢股篩選", "Screener"),
    "/pullback": ("飆股拉回", "Pullbacks"),
    "/breakout-structure": ("飆股結構", "Breakout structure"),
    "/industries": ("產業分析", "Industries"),
    "/stock": ("個股分析", "Stock page"),
    "/macro": ("利率與購買力", "Rates & purchasing power"),
    "/risk": ("風控管理", "Risk"),
    "/deduction": ("均線扣抵", "MA deduction"),
    "/twr": ("年化報酬", "TWR calculator"),
    "/growth": ("長期成長股", "Growth list"),
    "/pro/rs": ("RS 指數", "RS ranking"),
    "/outperform": ("跑贏大盤", "Beating the market"),
    "/canslim": ("CAN SLIM", "CAN SLIM"),
}


def _article_aside(html, lang):
    import html as _h
    import re as _re
    toc_title = "On this page" if lang == "en" else "本篇目錄"
    tools_title = "Related tools" if lang == "en" else "相關工具"
    parts = []
    heads = _re.findall(r'<(h[34]) id="([^"]+)">(.*?)</\1>', html)
    if len(heads) >= 2:
        items = []
        for tag, hid, text in heads:
            label = _re.sub(r"<[^>]+>", "", text)
            items.append('<li><a href="#%s">%s</a></li>' % (
                _h.escape(hid, quote=True), _h.escape(label)))
        parts.append('<nav class="art-toc"><h2>%s</h2><ol>%s</ol></nav>'
                     % (toc_title, "".join(items)))
    seen, tools = set(), []
    for href in _re.findall(r'href="(/[^"#?]*)', html):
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
    """把一篇文章渲染成完整 HTML 頁。a 來自 _load_articles()。"""
    import html as _h
    import json as _json
    import re as _re
    S = _article_strings(lang)
    pre = "/en" if lang == "en" else ""
    path = pre + "/article/" + quote(a["slug"])
    url = SITE_URL + path                       # 絕對網址：canonical／og／JSON-LD 用
    home = "/?lang=en" if lang == "en" else "/"  # SITE_URL 已含 /tw 時，這裡仍用 /
    home_href = _market_home_href(lang)          # 頁內「今日市場」不能連到品牌首頁 /
    lst = pre + "/articles"                      # 本機測試與正式站才會都連對地方

    title = a["title"]
    full_title = title + "｜" + S["site"]
    desc = a.get("summary") or _re.sub(r"<[^>]+>", "", a["html"])[:150]

    alts = ['<link rel="alternate" hreflang="zh-Hant" href="'
            + SITE_URL + "/article/" + quote(a["slug"]) + '">']
    if os.path.isdir(os.path.join(ARTICLES_DIR, "en")):
        alts.append('<link rel="alternate" hreflang="en" href="'
                    + SITE_URL + "/en/article/" + quote(a["slug"]) + '">')
    alts.append('<link rel="alternate" hreflang="x-default" href="'
                + SITE_URL + "/article/" + quote(a["slug"]) + '">')

    ld = {
        "@context": "https://schema.org",
        "@graph": [
            {"@type": "Article", "@id": url + "#article",
             "headline": title[:110], "description": desc,
             "inLanguage": "en" if lang == "en" else "zh-Hant-TW",
             "url": url,
             "mainEntityOfPage": {"@type": "WebPage", "@id": url},
             "image": SITE_URL + "/icon.png",
             "articleSection": a.get("tag", ""),
             "datePublished": a.get("date", ""),
             "dateModified": a.get("updated") or a.get("date", ""),
             "author": {"@type": "Organization", "name": "台股咖啡館 Stock Coffee",
                        "url": SITE_URL + "/"},
             "publisher": {"@type": "Organization", "name": "台股咖啡館 Stock Coffee",
                           "url": SITE_URL + "/",
                           "logo": {"@type": "ImageObject",
                                    "url": SITE_URL + "/icon.png"}},
             "isAccessibleForFree": True},
            {"@type": "BreadcrumbList", "@id": url + "#crumb",
             "itemListElement": [
                 {"@type": "ListItem", "position": 1, "name": S["brand"],
                  "item": SITE_URL + home},
                 {"@type": "ListItem", "position": 2, "name": S["listname"],
                  "item": SITE_URL + lst},
                 {"@type": "ListItem", "position": 3, "name": title}]},
        ],
    }

    more = "".join(
        '<li><a href="' + pre + "/article/" + quote(o["slug"]) + '">'
        + _h.escape(o["title"]) + "</a></li>" for o in others)

    out = ARTICLE_PAGE
    for k, v in [
        ("__LANG__", "en" if lang == "en" else "zh-Hant-TW"),
        ("__TITLE__", _h.escape(full_title, quote=True)),
        ("__DESC__", _h.escape(desc, quote=True)),
        ("__URL__", url), ("__SITE__", SITE_URL), ("__HOME__", home_href), ("__LIST__", lst),
        ("__ALTS__", "\n".join(alts)),
        ("__JSONLD__", _json.dumps(ld, ensure_ascii=False)),
        ("__BRAND__", _h.escape(S["brand"])), ("__LISTNAME__", _h.escape(S["listname"])),
        ("__CRUMB__", _h.escape(title)), ("__H1__", _h.escape(title)),
        ("__TAG__", _h.escape(a.get("tag", ""))),
        ("__DATE__", _h.escape(a.get("date", ""))),
        ("__SUMMARY__", _h.escape(a.get("summary", ""))),
        ("__BODY__", a["html"]),
        ("__MORE__", _h.escape(S["more"])), ("__MORELIST__", more),
        ("__CTA__", _h.escape(S["cta"])), ("__CTA2__", _h.escape(S["cta2"])),
        ("__FOOT__", _h.escape(S["foot"])), ("__PRIV__", _h.escape(S["priv"])),
        ("__CONTACT__", _h.escape(S["contact"])),
        ("__BODYCLASS__", "art-detail"),
        ("__ASIDE__", _article_aside(a["html"], lang)),
    ]:
        out = out.replace(k, v)
    return out


def _slug_redirect(a, aid, pre):
    """用舊的檔名網址進來 → **301 導到 slug 版本**；已經是 slug 就回 None。

    ⚠️ 只靠 canonical 也可以，但 301 是更強的訊號，能更快把既有的索引與外部連結
       整併到新網址。舊網址仍然有效（永遠不要讓分享出去的連結變 404），
       只是會被導到正式網址。
    ⚠️ **導向要用 301（永久），不要用 302。** 302 對搜尋引擎的意思是
       「原網址才是正式的」—— 那正好跟我們想做的事情相反。
    """
    if a["slug"] == aid:
        return None
    from flask import redirect
    return redirect(pre + "/article/" + quote(a["slug"]), code=301)


LEGACY_ARTICLE_SLUGS = {
    "how-to-short-with-moving-averages": "risk-management-atr-position-sizing",
    "smart-money-concepts-explained": "breakout-structure-guide",
    "100-聰明錢理論": "breakout-structure-guide",
}


def _find_article(aid, lang):
    resolved_aid = LEGACY_ARTICLE_SLUGS.get(aid, aid)
    items = _load_articles(lang)
    for a in items:
        if a["id"] == resolved_aid or a.get("slug") == resolved_aid:
            return a, [x for x in items if x["id"] != a["id"]][:5]
    return None, items[:5]


def _render_article_list(lang):
    """文章索引頁 /articles：給搜尋引擎一個能一次找到所有文章的入口。"""
    import html as _h
    import json as _json
    S = _article_strings(lang)
    pre = "/en" if lang == "en" else ""
    path = pre + "/articles"
    url = SITE_URL + path
    home = "/?lang=en" if lang == "en" else "/"
    home_href = _market_home_href(lang)
    items = _load_articles(lang)

    if lang == "en":
        title = "Investing Guides｜Stock Coffee"
        desc = ("Taiwan swing-trading guides covering moving averages, sector strength, "
                "new highs, RS rankings, breakout structures, EPS, TWR, purchasing power "
                "and ATR-based risk management.")
        h1, lead = "Investing Guides", "Thirteen free guides, updated for the current tools."
    else:
        title = "投資教學文章｜台股咖啡館 Stock Coffee"
        desc = ("13 篇免費台股動量交易教學：首頁市場數據、均線與產業強弱、創新高、"
                "RS 指數、飆股結構、EPS、TWR、購買力與 ATR 風控管理。")
        h1, lead = "投資教學文章", "13 篇免費教學，內容已依目前網站工具更新。"

    ld = {"@context": "https://schema.org", "@type": "CollectionPage",
          "@id": url, "url": url, "name": h1, "description": desc,
          "inLanguage": "en" if lang == "en" else "zh-Hant-TW",
          "mainEntity": {"@type": "ItemList", "itemListElement": [
              {"@type": "ListItem", "position": i + 1, "name": a["title"],
               "url": SITE_URL + pre + "/article/" + quote(a["slug"])}
              for i, a in enumerate(items)]}}

    all_label = "全部" if lang == "zh" else "All"
    cat_label = "分類" if lang == "zh" else "Category"
    opts = '<option value="">' + all_label + "（" + str(len(items)) + "）</option>"
    for tag, n in _tag_counts(items):
        opts += ('<option value="' + _h.escape(tag, quote=True) + '">'
                 + _h.escape(tag) + "（" + str(n) + "）</option>")
    rows = ('<div class="afilter"><span>' + cat_label + "</span>"
            '<select onchange="filterArt(this)">' + opts + "</select></div>")
    rows += '<ul class="alist">' + "".join(
        '<li data-tag="' + _h.escape(a.get("tag", ""), quote=True) + '">'
        '<span class="t">' + _h.escape(a.get("tag", "")) + "</span>"
        '<a href="' + pre + "/article/" + quote(a["slug"]) + '">'
        + _h.escape(a["title"]) + "</a>"
        + ('<div class="s">' + _h.escape(a.get("summary", "")) + "</div>"
           if a.get("summary") else "")
        + "</li>" for a in items) + "</ul>"

    alts = ['<link rel="alternate" hreflang="zh-Hant" href="' + SITE_URL + '/articles">']
    if os.path.isdir(os.path.join(ARTICLES_DIR, "en")):
        alts.append('<link rel="alternate" hreflang="en" href="' + SITE_URL + '/en/articles">')
    alts.append('<link rel="alternate" hreflang="x-default" href="' + SITE_URL + '/articles">')

    fake = {"id": "", "title": h1, "tag": S["listname"], "date": "",
            "summary": lead, "html": rows}
    out = ARTICLE_PAGE
    for k, v in [
        ("__LANG__", "en" if lang == "en" else "zh-Hant-TW"),
        ("__TITLE__", _h.escape(title, quote=True)),
        ("__DESC__", _h.escape(desc, quote=True)),
        ("__URL__", url), ("__SITE__", SITE_URL), ("__HOME__", home_href), ("__LIST__", path),
        ("__ALTS__", "\n".join(alts)),
        ("__JSONLD__", _json.dumps(ld, ensure_ascii=False)),
        ("__BRAND__", _h.escape(S["brand"])), ("__LISTNAME__", _h.escape(S["listname"])),
        ("__CRUMB__", _h.escape(h1)), ("__H1__", _h.escape(h1)),
        ("__TAG__", _h.escape(S["listname"])), ("__DATE__", ""),
        ("__SUMMARY__", _h.escape(lead)),
        ("__BODY__", fake["html"]),
        ("__MORE__", ""), ("__MORELIST__", ""),
        ("__CTA__", _h.escape(S["cta"])), ("__CTA2__", _h.escape(S["cta2"])),
        ("__FOOT__", _h.escape(S["foot"])), ("__PRIV__", _h.escape(S["priv"])),
        ("__CONTACT__", _h.escape(S["contact"])),
        ("__BODYCLASS__", "art-list"),
        ("__ASIDE__", ""),
    ]:
        out = out.replace(k, v)
    # 索引頁不需要「其他文章」區塊
    out = out.replace('<div class="more">', '<div class="more" hidden>')
    out = out.replace("</style>",
                      "  .afilter{ display:flex; align-items:center; gap:10px; margin:0 0 16px; }\n"
                      "  .afilter span{ font-size:13px; color:var(--mocha); font-weight:700; }\n"
                      "  .afilter select{ font-size:15px; padding:9px 13px; border-radius:var(--radius-element);\n"
                      "            border:1.5px solid var(--grounds); background:var(--foam);\n"
                      "            color:var(--espresso); min-width:180px; }\n"
                      "  .afilter select:focus{ outline:none; border-color:var(--caramel); }\n"
                      "  .alist .t{ display:inline-block; font-size:11px; font-weight:700; color:#fff;\n"
                      "            background:var(--caramel); border-radius:var(--radius-full); padding:2px 10px;\n"
                      "            margin-bottom:7px; }\n"
                      "  .alist{ list-style:none; padding:0; }\n"
                      "  .alist li{ background:var(--foam); border:1.5px solid var(--grounds);\n"
                      "             border-radius:var(--radius-container); padding:14px 18px; margin:0 0 12px; }\n"
                      "  .alist a{ font-weight:800; font-size:17px; text-decoration:none; }\n"
                      "  .alist .s{ font-size:14px; color:var(--mocha); margin-top:5px; }\n"
                      "</style>", 1)
    return out


@app.route("/articles")
def articles_zh():
    return _render_article_list("zh")


@app.route("/en/articles")
def articles_en():
    return _render_article_list("en")


@app.route("/article/<path:aid>")
def article_zh(aid):
    a, others = _find_article(aid, "zh")
    if not a:
        return _render_article_list("zh"), 404
    r = _slug_redirect(a, aid, "")
    return r if r else _render_article(a, "zh", others)


@app.route("/en/article/<path:aid>")
def article_en(aid):
    a, others = _find_article(aid, "en")
    if not a:
        return _render_article_list("en"), 404
    r = _slug_redirect(a, aid, "/en")
    return r if r else _render_article(a, "en", others)



@app.route("/robots.txt")
def robots_txt():
    """給搜尋引擎的檢索規則。API 與工作查詢不需要被收錄，
    但 / 、/articles 與各篇文章頁要開放。"""
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /api/\n"
        "Disallow: /sw.js\n"
        "\n"
        "Sitemap: " + SITE_URL + "/sitemap.xml\n"
    )
    return app.response_class(body, mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap_xml():
    """動態產生 sitemap：首頁、可索引功能頁、文章與隱私權政策，
    新增文章丟進 articles/ 重新部署後會自動出現，不必手動維護。"""
    import html as _h
    today = (_tpe_now()).strftime("%Y-%m-%d")
    zh = _load_articles("zh")
    en_dir = os.path.join(ARTICLES_DIR, "en")
    has_en = os.path.isdir(en_dir)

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

    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'
             ' xmlns:xhtml="http://www.w3.org/1999/xhtml">']
    home_alts = [("zh-Hant", SITE_URL + "/"), ("en", SITE_URL + "/?lang=en"),
                 ("x-default", SITE_URL + "/")]
    parts.append(url(SITE_URL + "/", today, "1.0", "daily", home_alts))
    # 隱私權政策是獨立、可索引的公開頁；沒有實際英文版，不加 hreflang 避免重複內容。
    parts.append(url(SITE_URL + "/privacy", today, "0.3", "yearly"))
    # 選單功能頁（noindex 的不放進 sitemap）
    for slug, cfg in PAGE_ROUTES.items():
        if not cfg["index"]:
            continue
        loc = SITE_URL + "/" + slug
        parts.append(url(loc, today, "0.9", "weekly",
                         [("zh-Hant", loc), ("en", loc + "?lang=en"),
                          ("x-default", loc)]))
    list_alts = [("zh-Hant", SITE_URL + "/articles"),
                 ("en", SITE_URL + "/en/articles"),
                 ("x-default", SITE_URL + "/articles")]
    parts.append(url(SITE_URL + "/articles", today, "0.8", "weekly", list_alts))
    if has_en:
        parts.append(url(SITE_URL + "/en/articles", today, "0.6", "weekly", list_alts))
    # hreflang 必須「互相對應」：同一組語言的每個網址都要列出全部版本（含自己），
    # 否則 Search Console 會報「沒有回傳連結」。中英兩邊共用同一份 alts。
    for a in zh:
        loc = SITE_URL + "/article/" + quote(a["slug"])
        en_loc = SITE_URL + "/en/article/" + quote(a["slug"])
        pair = has_en and os.path.isfile(os.path.join(en_dir, a["id"] + ".md"))
        alts = [("zh-Hant", loc), ("x-default", loc)]
        if pair:
            alts.insert(1, ("en", en_loc))
        lastmod = a.get("updated") or a.get("date") or today
        parts.append(url(loc, lastmod, "0.7", "monthly", alts))
        if pair:
            parts.append(url(en_loc, lastmod, "0.5", "monthly", alts))
    parts.append("</urlset>")
    return app.response_class("\n".join(parts), mimetype="application/xml")


@app.route("/ads.txt")
def ads_txt():
    """Google AdSense 網站驗證／授權賣方宣告（純靜態，檢索器可直接讀取）。"""
    return app.response_class(
        "google.com, pub-4558422800482658, DIRECT, f08c47fec0942fa0\n",
        mimetype="text/plain")


@app.route("/.well-known/assetlinks.json")
def assetlinks():
    """Google Play TWA 用的 Digital Asset Links 驗證檔。
    上架時 PWABuilder 會給你 package 名稱與簽章 SHA256 指紋，
    設成環境變數 TWA_PACKAGE 與 TWA_FINGERPRINT 即可（多個指紋用逗號分隔）。"""
    pkg = os.environ.get("TWA_PACKAGE", "")
    # 支援兩種填法：單一 TWA_FINGERPRINT（逗號分隔多組），或 TWA_FINGERPRINT1/2/3…
    fps = []
    for k in sorted(os.environ):
        if k.startswith("TWA_FINGERPRINT"):
            fps += [f.strip() for f in os.environ[k].split(",") if f.strip()]
    seen = set()
    fps = [f for f in fps if not (f in seen or seen.add(f))]  # 去重、保留順序
    if not pkg or not fps:
        return jsonify([]), 200
    return jsonify([{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {"namespace": "android_app", "package_name": pkg,
                   "sha256_cert_fingerprints": fps},
    }])


@app.route("/privacy")
def privacy():
    return render_template_string(PRIVACY_PAGE)


PRIVACY_PAGE = r"""<!DOCTYPE html>
<html lang="zh-TW"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>隱私權政策 - 台股咖啡館 Stock Coffee</title>
<meta name="description" content="台股咖啡館的隱私權政策：本站不需註冊、投報率與自選股資料只存在你的瀏覽器，不會上傳。">
<!-- ⚠️⚠️ canonical 一定要有。這頁沒有語言版本，但 `?lang=en`（以及任何
     `?utm_source=…` 之類的追蹤參數）都會回 200 且內容完全相同 ——
     Google 會判定「重複網頁；使用者未選取標準網頁」，
     兩個網址都不收錄。Search Console 2026-08-07 實際回報過這一項。 -->
<link rel="canonical" href="https://stock-coffee.com/privacy">
<meta name="robots" content="index,follow">
<style>html{min-height:100%;background:#f7f4ee;overscroll-behavior-y:none}body{font-family:-apple-system,"PingFang TC",sans-serif;max-width:720px;min-height:100vh;min-height:100dvh;margin:0 auto;
padding:24px;line-height:1.9;color:#222}h1{color:#0a5cb8}h2{font-size:17px;margin-top:24px}
a{color:#0a5cb8}</style></head><body>
<h1>隱私權政策</h1>
<p>最後更新日期：2026 年 9 月</p>

<h2>一、我們蒐集的資料</h2>
<p>本應用程式（台股策略選股器）以協助使用者進行台股資料試算為目的，
盡量減少資料蒐集：</p>
<p>1. <b>投報率試算資料</b>：你在「年化投報率計算機」輸入的年度、資金與交易數字，
僅儲存在你自己的裝置瀏覽器（localStorage），不會上傳到我們的伺服器。</p>
<p>2. <b>推播訂閱資料</b>：若你開啟「到價推播提醒」，瀏覽器會產生一組推播訂閱識別碼，
連同你設定的股票代號與目標價儲存於我們的伺服器，僅用於在收盤後發送你要求的到價通知。
你可隨時在應用程式內刪除提醒，資料即一併移除。</p>
<p>3. <b>第一方訪客統計 Cookie</b>：本站會在瀏覽器寫入一枚第一方 Cookie（名稱
<code>sc_vid</code>），用來統計全站有多少不同的瀏覽器造訪過，並分開計算台股與美股咖啡館的
近 7 天訪客（只記下造訪的是哪一間咖啡館，不記錄看了哪些頁面）。這枚 Cookie 約保存 12 個月、僅限本站網域、設為 HttpOnly，不以廣告、
個人化行銷或轉售為目的，也不與推播識別碼合併。伺服器只保存經過雜湊的識別值與每日
彙總數字；本站沒有帳號，也不蒐集姓名或聯絡資料來對應這枚 Cookie。你可在瀏覽器
設定中刪除 Cookie。</p>
<p>本應用程式不會蒐集你的姓名、電話、電子郵件、地理位置或聯絡人等個人身分資訊，
也不需要註冊帳號。</p>

<h2>二、資料用途</h2>
<p>蒐集的推播訂閱資料僅用於發送你主動設定的股價到價通知。第一方訪客統計僅用於瞭解
全站造訪規模，兩者都不作廣告、不販售、不轉讓給第三方。</p>

<h2>三、第三方服務</h2>
<p>股價與財報資料來源為台灣證券交易所、公開資訊觀測站、FinMind 等公開資料平台。
推播通知透過瀏覽器供應商（Google、Apple、Mozilla）的推播服務傳送。</p>
<p>本網站的瀏覽器網頁可能使用 Google AdSense 刊登廣告。Google 及其他第三方廣告
供應商可能使用 Cookie，根據你先前造訪本網站或其他網站的紀錄提供及衡量廣告。
Google 使用廣告 Cookie，可讓 Google 與合作夥伴依據你造訪本站及網際網路上其他網站的
情況放送廣告。你可前往
<a href="https://adssettings.google.com/" rel="noopener noreferrer">Google 廣告設定</a>
管理或停用個人化廣告，也可閱讀
<a href="https://policies.google.com/technologies/partner-sites" rel="noopener noreferrer">Google
使用合作夥伴網站資料的方式</a>。</p>
<p>若向歐洲經濟區、英國與瑞士等依法需要取得同意地區的使用者提供廣告，本站將透過
Google 認證的同意管理機制詢問 Cookie、個人化廣告及相關資料處理的選擇；使用者可依該
訊息管理或撤回同意。</p>

<h2>四、投資免責聲明</h2>
<p>本應用程式提供之篩選、指標與計算僅為資料整理與試算工具，
<b>不構成任何投資建議</b>。請依自身投資經驗與風險承受度自行判斷，
投資一切後果由使用者自負。</p>

<h2>五、資料刪除</h2>
<p>試算資料可在應用程式內按「清空所有資料」移除；推播提醒可在列表中以刪除鈕移除。
如需協助，請來信 <a href="mailto:seer51000@gmail.com">seer51000@gmail.com</a>。</p>

<h2>六、聯絡方式</h2>
<p>如對本隱私權政策有任何疑問，請聯絡：
<a href="mailto:seer51000@gmail.com">seer51000@gmail.com</a></p>
</body></html>"""


# ---------------- 自動預抓（Starter 常駐方案，讓使用者秒開） ----------------

def _clear_cache(name):
    try:
        p = os.path.join(CACHE_DIR, name)
        if os.path.exists(p):
            os.remove(p)
    except Exception:
        pass


def _prefetch_macro(force=False):
    """預抓台、美、日公債殖利率。
    force=True（08:00 後每小時的新鮮度排程）才強制更新；
    部署觸發時預設不強制，快取夠新就沿用，避免頻繁部署重複打外部 API。"""
    try:
        with _MACRO_REFRESH_LOCK:
            _macro_data(force=force)
    except Exception:
        pass
    try:
        _cbc_policy_snapshot(force=force)
    except Exception:
        pass


RS_HISTORY_SESSIONS = 251       # 250 日報酬需要 251 個收盤價


def _prefetch_rs_history(status_cb=None):
    """只暖 `day_*.json`，不建立 300 檔 DataFrame，降低 512MB 主機記憶體壓力。"""
    got, dt, scanned = 0, _tpe_now(), 0
    oldest = newest = ""
    while got < RS_HISTORY_SESSIONS and scanned < 460:
        if dt.weekday() < 5:
            closes = _get_day_closes(dt)
            if closes:
                date = dt.strftime("%Y-%m-%d")
                newest = newest or date
                oldest = date
                got += 1
                if status_cb:
                    status_cb("RS 歷史收盤預抓... %d/%d 個交易日"
                              % (got, RS_HISTORY_SESSIONS),
                              int(got / RS_HISTORY_SESSIONS * 100))
        dt -= timedelta(days=1)
        scanned += 1
    meta = {"sessions": got, "target": RS_HISTORY_SESSIONS,
            "oldest": oldest, "newest": newest,
            "ready": got >= RS_HISTORY_SESSIONS,
            "updated": _tpe_now().strftime("%Y-%m-%d %H:%M")}
    if got:
        _save_cache("rs_history_v1.json", meta)
    return meta


def _cleanup_cache(keep_days=400):
    """清掉太舊的逐日收盤快取。
    App 的 RS 最長用 251 個交易日，保留 400 個日曆日（約 270 個交易日）已很寬裕。
    每天約新增 15KB，一年約 4MB，1GB 磁碟其實用不完，此清理只是保持整潔。"""
    try:
        cutoff = (_tpe_now() - timedelta(days=keep_days)).strftime("%Y%m%d")
        removed = 0
        for fn in os.listdir(CACHE_DIR):
            if fn.startswith("day_") and fn.endswith(".json"):
                ymd = fn[4:12]
            elif fn.startswith("dayvol_") and fn.endswith(".json"):
                ymd = fn[7:15]
            else:
                continue
            if ymd < cutoff:
                try:
                    os.remove(os.path.join(CACHE_DIR, fn))
                    removed += 1
                except OSError:
                    pass
        return removed
    except Exception:
        return 0


# 15:00 收盤後強制重抓的快取。
# ⚠️ **不含 margin.json** —— 證交所約 21:30 才公布融資，
#    15:00 清掉只會抓到同一份舊資料，而且會蓋掉 22:00 專屬重試的成果。
# ⚠️ **不含 day_*.json** —— 那是「一天一個檔、永久保存」，
#    找不到當天的檔案本來就會去抓，不需要清。
FORCE_REFRESH_AT_CLOSE = ("taiex.json", "top_stocks_v4.json", "valuation_v2.json",
                          "tpex_latest_closes_v1.json", "revenue_v2.json")


# ⚠️ 同時只允許一份預抓在跑。
#    啟動預抓改成獨立執行緒之後，15:00 的排程可能在它還沒跑完時就觸發，
#    兩份同時抓會重複打外部 API、更容易被限流，反而更慢。
_PREFETCH_LOCK = threading.Lock()


def _memory_info():
    """目前記憶體用量與容器上限（MB）。**用來判斷是不是被 OOM kill。**

    Render Starter 只有 512MB，而這個專案有 pandas ＋ 300 檔歷史資料。
    若 `used_mb` 逼近 `limit_mb`，啟動預抓很可能是**跑到一半被 kill、
    重啟後又從頭開始，永遠跑不完**——症狀就是「一直卡在啟動預抓」。

    ⚠️ 只用標準函式庫，不要為了這個裝 psutil。
       讀不到就回 None，不能讓診斷端點本身出錯。
    """
    out = {}
    try:                                   # 本行程實際佔用
        with open("/proc/self/status") as f:
            for ln in f:
                if ln.startswith("VmRSS:"):
                    out["used_mb"] = round(int(ln.split()[1]) / 1024, 1)
                    break
    except Exception:
        pass
    for path in ("/sys/fs/cgroup/memory.max",                  # cgroup v2
                 "/sys/fs/cgroup/memory/memory.limit_in_bytes"):  # cgroup v1
        try:
            with open(path) as f:
                v = f.read().strip()
            if v.isdigit() and int(v) < (1 << 60):   # v1 沒設限時是個天文數字
                out["limit_mb"] = round(int(v) / 1024 / 1024)
                break
        except Exception:
            pass
    if out.get("used_mb") and out.get("limit_mb"):
        pct = out["used_mb"] / out["limit_mb"] * 100
        out["used_pct"] = round(pct)
        if pct >= 80:
            out["warning"] = "記憶體已用 %d%%，接近上限就會被 OOM kill" % pct
    return out or None


def _stage(msg):
    """更新預抓進度。**每個步驟都要報**，否則卡住時完全看不出卡在哪 ——
    這次「啟動預抓卡 22 小時」就是因為 stage 只有一個籠統的字串。"""
    PREFETCH_STATE["stage"] = msg
    PREFETCH_STATE["stage_at"] = (datetime.utcnow()
                                 + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")


def _prefetch_stocks(force=False):
    """收盤後預抓當日資料，warm 所有選股快取（市值清單、逐日收盤、估值、EPS、
    創新高、加權指數、融資），並順帶更新總經。

    ⚠️ **force=True 才會真的更新當日大盤資料。**
    `get_taiex_history()` 等函式都有 12 小時 TTL，快取夠新就直接回傳、不連網。
    所以如果伺服器在當天 03:00～15:00 之間重啟過（部署或平台重啟），
    啟動預抓會寫入「上一個交易日」的資料，等 15:00 排程真正要更新時，
    快取才幾小時「還很新」→ **整天卡在舊資料**。
    症狀是「個股是新的、大盤停在上一個交易日」，因為逐日收盤走的是另一條路。

    融資改由 `_refresh_margin()` 走增量強制更新；總經仍由
    `_prefetch_macro(force=True)` 清除對應快取後重抓。這裡補上收盤資料的同類處理。
    """
    # ⚠️ 已經有一份在跑就直接跳過，不要疊上去（見 _PREFETCH_LOCK 的說明）
    if not _PREFETCH_LOCK.acquire(blocking=False):
        _stage("已有預抓進行中，這次跳過")
        return
    try:
        if force:
            for name in FORCE_REFRESH_AT_CLOSE:
                _clear_cache(name)
        # ⚠️ **順序是刻意的：首頁需要的先抓。**
        #    首頁的市場階段只吃 taiex + margin，兩者都很便宜（各一次 API）。
        #    以前它們排在「本益比」「月營收」後面，只要前面任何一步慢，
        #    首頁就整天顯示舊資料 —— 2026-08-03 就是卡在本益比那步。
        #    現在即使後面的步驟卡住或行程被砍，首頁至少已經是對的。
        for label, fn in (("加權指數（首頁要用）", get_taiex_history),
                          ("融資餘額（首頁要用）", get_margin_history)):
            _stage(label)
            try:
                fn()
            except Exception:
                pass

        _stage("市值前 300 大清單")
        try:
            stocks = get_top_stocks(300)
            codes = [row[0] for row in stocks]
        except Exception:
            codes = []

        if codes:
            _stage("逐日收盤價（篩選要用）")
            try:
                get_price_history(codes)
            except Exception:
                pass

        # 首頁「今日符合條件」只需要上面這些，先算好再去抓附加欄位
        _stage("首頁今日符合條件")
        _build_home_screen()

        # RS 250 日需要 251 個交易日。刻意排在首頁之後，冷快取時不阻塞首頁就緒；
        # 只把逐日全市場收盤寫入永久快取，不在預抓執行緒保留 300 檔 DataFrame。
        _stage("RS 歷史收盤（251 個交易日）")
        try:
            _prefetch_rs_history(status_cb=lambda msg, pct=None: _stage(msg))
            _stage("首頁 RS60 強勢股")
            _build_home_rs()
        except Exception:
            pass

        # 個股頁走勢圖的成交量。冷啟動要補 130 個交易日（每天上市＋上櫃各一次請求），
        # 之後每天只多抓一天；排在首頁之後，不阻塞首頁就緒。
        _stage("加權指數開盤與成交金額（首頁大盤 K 棒）")
        try:
            refresh_taiex_ohlcv()
        except Exception:
            pass
        _stage("個股成交量（個股頁走勢圖）")
        try:
            _prefetch_day_volumes(status_cb=lambda msg, pct=None: _stage(msg))
        except Exception:
            pass

        # 以下都是**篩選結果的附加欄位**，慢一點沒關係，卡住也不影響首頁
        for label, fn in (("本益比與殖利率", get_valuation),
                          ("月營收年增", get_revenue_yoy)):
            _stage(label)
            try:
                fn()
            except Exception:
                pass
        if codes:
            for label, fn in (("EPS 半年增率", get_eps_growth),
                              ("創新高判斷（每檔都要打 API，很久）", get_new_high_labels)):
                _stage(label)
                try:
                    fn(codes)
                except Exception:
                    pass
            # 必須在創新高之後：那一步會寫入 long_close_*_v2.json。
            # 必須在均線／產業之前：產業頁要讀同一份結構種子的 as_of。
            # HTTP 請求路徑仍然只讀檔，不在這裡連網重抓 300 檔。
            _stage("飆股結構回測（依最新收盤重算）")
            try:
                structure_result = _prefetch_breakout_structure(
                    stocks=stocks,
                    status_cb=lambda msg, pct=None: _stage(msg))
                PREFETCH_STATE["breakout_structure"] = structure_result
                PREFETCH_STATE["breakout_structure_missing"] = len(
                    structure_result.get("missing") or [])
                PREFETCH_STATE["breakout_structure_stale"] = len(
                    structure_result.get("stale_codes") or [])
                if structure_result.get("reason"):
                    PREFETCH_STATE["breakout_structure_error"] = structure_result["reason"]
                else:
                    PREFETCH_STATE.pop("breakout_structure_error", None)
            except Exception as exc:
                PREFETCH_STATE["breakout_structure_error"] = (
                    "%s: %s" % (type(exc).__name__, str(exc)[:160]))
                _stage("飆股結構回測失敗：%s" % str(exc)[:80])
        # ⚠️ 必須排在「RS 歷史收盤（251 個交易日）」之後 ——
        #    年線要 240 天，而首頁本身只抓 130 天。順序顛倒會算不出年線。
        _stage("均線家數統計（季線／半年線／年線）")
        try:
            _compute_ma_breadth()
        except Exception as e:
            PREFETCH_STATE["breadth_error"] = str(e)[:160]
            _stage("均線家數統計失敗：%s" % str(e)[:80])
        # CAN SLIM 結果先算好，使用者打開頁面就不用等 MOPS／FinMind。
        _stage("CAN SLIM 成長股")
        try:
            _save_cache(CANSLIM_CACHE, _compute_canslim(
                status_cb=lambda msg, pct=None: _stage("CAN SLIM：%s" % msg)))
        except Exception as e:
            _stage("CAN SLIM 失敗：%s" % str(e)[:80])
        _stage("總體經濟")
        _prefetch_macro()
        # ⚠️ 正2 逐月績效要打 28 次證交所，只能放背景，不能掛在使用者請求上（見 _lev_fetch_months）
        _stage("正2 逐月績效")
        try:
            _lev_fetch_months()
        except Exception:
            pass
        _stage("清理過舊快取")
        _cleanup_cache()      # 順手清掉過舊的逐日快取
        _stage("完成")
    finally:
        _PREFETCH_LOCK.release()


# 首頁那塊用的預設條件：市值前 300 大／10 日線／站上／近一日／嚴格多頭。
# ⚠️ 改這裡的話，首頁「看全部」帶過去的參數也要一起改，否則點進去看到的結果會不一樣。
HOME_SCREEN_PARAMS = {"universe": "300", "ma": "10", "days": "1",
                      "direction": "above", "align": "bull"}
HOME_SCREEN_KEY = "|".join(HOME_SCREEN_PARAMS[k]
                           for k in ("universe", "ma", "days", "direction", "align"))

_HOME_REBUILD = {"at": 0.0, "running": False, "note": "—"}
_HOME_REBUILD_LOCK = threading.Lock()
HOME_REBUILD_MIN_MINUTES = 15.0


def _build_home_screen():
    """跑一次預設篩選，把「幾檔＋前幾名」存進快取供首頁讀取。

    ⚠️ **只能在收盤後的預抓流程裡呼叫。**
       篩選本身在快取熱的時候只要 0.2 秒，但 `get_price_history()`
       遇到缺漏的日期會**連網去抓**——首頁每個訪客都跑會出事。
       所以首頁只讀 `home_screen_v2.json`，絕不自己算。
    """
    # ⚠️ **job id 必須唯一**。用固定字串的話，兩個執行緒同時跑
    #    （啟動預抓與排程預抓會重疊）會互相覆蓋 JOBS，
    #    而且 finally 的 pop 會把對方的結果一起清掉 → 存進去變 0 檔。
    #    跟快取暫存檔要加 uuid 是同一個道理。
    jid = "__home_screen__%s" % uuid.uuid4().hex[:8]
    JOBS[jid] = {}
    try:
        run_screen(jid, dict(HOME_SCREEN_PARAMS, no_quotes=True))
        job = JOBS[jid]
        # run_screen 會自己接住錯誤；不能把失敗誤存成「今天 0 檔」。
        if job.get("status") != "done" or not job.get("data_date"):
            return False
        rows = job.get("results") or []
        data_date = str(job["data_date"]).replace("/", "-")[:10]
        _save_cache("home_screen_v2.json", {
            "n": len(rows),
            "top": [{"code": r.get("code"), "name": r.get("name"),
                     "name_en": r.get("name_en") or r.get("name")}
                    for r in rows[:6]],
            "result": job,
            # ⚠️ 一定要存篩選實際使用的收盤日，不能存「執行當天」。
            # 用今天日期會讓舊股價算出的清單冒充新資料。
            "date": data_date,
            "params_key": HOME_SCREEN_KEY,
            "price_basis": "adjusted_close",
        })
        return True
    except Exception:
        return False              # 算不出來就讓首頁少一塊，不能拖垮整個預抓
    finally:
        JOBS.pop(jid, None)


def _home_screen_target_date():
    """首頁清單應追到哪一天：以加權指數快取最新日為準，絕不連網。

    加權指數與個股收盤都在預抓流程最前段更新；若指數已到新交易日而個股尚未到，
    清單會保持隱藏並重試，不會拿舊結果冒充今天。
    """
    try:
        taiex = _load_cache("taiex.json", None) or {}
        return max(str(d)[:10] for d in taiex) if taiex else ""
    except Exception:
        return ""


def _maybe_rebuild_home_screen():
    """首頁清單落後就在背景重算；請求本身不等待、不連網。"""
    try:
        old = _load_cache("home_screen_v2.json", None) or {}
        have = str(old.get("date") or "").replace("/", "-")[:10]
        same_params = old.get("params_key") == HOME_SCREEN_KEY
        target = _home_screen_target_date()
        if not target or (have >= target and same_params):
            return False
        now = time.time()
        with _HOME_REBUILD_LOCK:
            if (_HOME_REBUILD["running"] or
                    now - _HOME_REBUILD["at"] < HOME_REBUILD_MIN_MINUTES * 60):
                return False
            _HOME_REBUILD.update(at=now, running=True,
                                 note="背景重算中（%s → %s%s）"
                                      % (have or "無", target,
                                         "，條件已變更" if not same_params else ""))

        def job():
            try:
                ok = _build_home_screen()
                new = _load_cache("home_screen_v2.json", None) or {}
                _HOME_REBUILD["note"] = ("完成（%s）" % (new.get("date") or "無日期")
                                          if ok else "失敗：沒有可用的最新收盤資料")
            except Exception as e:
                _HOME_REBUILD["note"] = "失敗 %s: %s" % (type(e).__name__, str(e)[:80])
            finally:
                _HOME_REBUILD["running"] = False

        threading.Thread(target=job, daemon=True).start()
        return True
    except Exception as e:
        _HOME_REBUILD["note"] = "判斷失敗 %s" % type(e).__name__
        return False


def _complete_close_sample_copy(base20, base60):
    """Homepage universe copy: listed+OTC top 300 is the advancer denominator."""
    try:
        n20 = int(base20 or 0)
    except (TypeError, ValueError):
        n20 = 0
    try:
        n60 = int(base60 or 0)
    except (TypeError, ValueError):
        n60 = 0
    n = n20 or n60
    pool_zh = "股票池是上市＋上櫃合併後的市值前 300"
    pool_en = ("The pool is the combined listed plus OTC top 300 by market cap")
    miss_zh = "新上市、停牌或歷史不足才會少於 300"
    miss_en = "new listings, halts, or short history can leave N slightly under 300"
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
    """首頁第一屏：回顧報酬、市場寬度與加權指數相對中位數。"""
    import html as _h
    breadth = _load_cache("breadth_ma_v3.json", None) or {}
    recent = (breadth.get("recent_returns") or {}).get("rows") or []
    recent_by_day = {int(r.get("days", 0)): r for r in recent}
    r20 = recent_by_day.get(20, {})
    r60 = recent_by_day.get(60, {})
    win20 = float(r20.get("win_pct") or 0)
    med20 = float(r20.get("median_return") or 0)
    med60 = float(r60.get("median_return") or 0)
    long_rows = [r for r in (breadth.get("rows") or []) if int(r.get("period") or 0) in (120, 240)]
    long_breadth = (sum(float(r.get("pct") or 0) for r in long_rows) / len(long_rows)
                    if long_rows else None)
    if not r20:
        badge, sentence = "資料整理中", "近期選股資料正在更新。"
        badge_en, sentence_en = "Data Updating", "Recent stock-selection data is updating."
        sample_zh, sample_en = "", ""
    else:
        badge = "20日中位報酬為正" if med20 >= 0 else "20日中位報酬為負"
        badge_en = "20-session median return is positive" if med20 >= 0 else "20-session median return is negative"
        sample_zh, sample_en = _complete_close_sample_copy(r20.get("base"), r60.get("base"))
        sentence = "過去 20 個交易日，市值前 300 檔中位報酬 %+.2f%%，上漲家數 %.1f%%。" % (med20, win20)
        sentence_en = ("Over the past 20 sessions, the top-300 median return was "
                       "%+.2f%% and %.1f%% advanced." % (med20, win20))

    def ret_row(days):
        r = recent_by_day.get(days)
        if not r:
            return ""
        med = float(r.get("median_return") or 0)
        sign = "+" if med >= 0 else ""
        color = "var(--up)" if med >= 0 else "var(--down)"
        med_cell = (
            '<span class="market-return-med-item">'
            '<small><span class="q-zh">中位報酬</span>'
            '<span class="q-en" style="display:none">Median return</span></small>'
            '<b style="color:%s">%s%.2f%%</b></span>' % (color, sign, med))
        if isinstance(r.get("mean_return"), (int, float)):
            mean = float(r["mean_return"])
            mean_sign = "+" if mean >= 0 else ""
            mean_color = "var(--up)" if mean >= 0 else "var(--down)"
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
        return ('<article class="market-return-card"><header><span class="q-zh">過去 ' + str(days) + ' 個交易日</span><span class="q-en" style="display:none">Past ' + str(days) + ' sessions</span></header>'
                '<div class="market-return-stats"><div class="market-return-participation"><small><span class="q-zh">上漲家數</span><span class="q-en" style="display:none">Advancers</span></small><div class="market-return-count"><b>' + str(r.get("winners", 0)) + '</b><span>/ '
                + str(r.get("base", 0)) + ' <span class="q-zh">檔</span><span class="q-en" style="display:none">stocks</span></span></div><strong class="market-return-rate">' + ('%.1f%%' % float(r.get("win_pct") or 0))
                + '</strong></div><div class="market-return-med">' + med_cell + '</div></div>' + quartiles + stddev + moments + '</article>')

    breadth_rows = ""
    for r in breadth.get("rows") or []:
        above = float(r.get("pct") or 0)
        below = max(0, 100 - above)
        label_zh = _h.escape(str(r.get("label") or ""))
        label_en = {60: "60MA", 120: "120MA", 240: "240MA"}.get(int(r.get("period") or 0), label_zh)
        breadth_rows += ('<div class="breadth-row"><b><span class="q-zh">' + label_zh + '</span><span class="q-en" style="display:none">' + label_en + '</span>'
                         + '</b><div class="breadth-bar"><span class="breadth-above" style="width:'
                         + ('%.1f' % above) + '%"></span><span class="breadth-below" style="width:'
                         + ('%.1f' % below) + '%"></span></div><span class="breadth-num"><span class="up">'
                         + ('%.1f%%' % above) + '</span> ｜ <span class="down">' + ('%.1f%%' % below)
                         + '</span></span></div>')
    series = taiex_kline_rows(260)
    encoded = _h.escape(json.dumps(series, ensure_ascii=False, separators=(",", ":")), quote=True)
    as_of = (breadth.get("recent_returns") or {}).get("as_of") or breadth.get("date") or "—"
    return ('<section class="market-now"><div class="market-now-hero"><div class="market-now-title">'
            '<h1><span class="q-zh">今日市場</span><span class="q-en" style="display:none">Today\'s Market</span></h1><span class="market-now-badge"><span class="q-zh">' + badge + '</span><span class="q-en" style="display:none">' + badge_en + '</span></span></div>'
            '<p class="market-now-read"><span class="q-zh">' + sentence + '資料截至 ' + _h.escape(str(as_of)) + '。</span>'
            '<span class="q-en" style="display:none">' + sentence_en + ' Data as of ' + _h.escape(str(as_of)) + '.</span></p>'
            '<p class="market-home-links"><a class="market-guide-link" href="/article/recent-stock-selection-market-guide"><span class="q-zh">怎麼讀這些數字</span><span class="q-en" style="display:none">How to read these numbers</span></a></p></div>'
            '<div class="market-now-grid"><div class="market-data-card market-returns-card"><h2><span class="q-zh">近期選股環境（回顧）</span><span class="q-en" style="display:none">Recent Stock-Selection Environment (Review)</span></h2><div class="market-return-grid">'
            + ret_row(20) + ret_row(60) + '</div>'
            + (('<p class="market-return-sample"><span class="q-zh">' + sample_zh + '。</span><span class="q-en" style="display:none">' + sample_en + '.</span></p>') if sample_zh else '')
            + '</div><div class="market-data-card market-breadth-card"><h2><span class="q-zh">市場寬度</span><span class="q-en" style="display:none">Market Breadth</span></h2><div class="breadth-grid">'
            + breadth_rows + '</div><div class="breadth-legend"><span><i style="background:var(--up)"></i><span class="q-zh">站上均線</span><span class="q-en" style="display:none">Above MA</span></span>'
            '<span><i style="background:var(--down)"></i><span class="q-zh">跌破均線</span><span class="q-en" style="display:none">Below MA</span></span></div></div></div>'
            '<div class="market-data-card market-chart-card"><div class="market-chart-head"><h2><span class="q-zh">加權指數</span><span class="q-en" style="display:none">TAIEX</span></h2></div>'
            '<div id="homeIndexChart" data-series="' + encoded + '"></div><div class="market-chart-note"><span class="q-zh">K 棒為開盤到收盤；成交量為成交金額（億元），均量依所選期間計算；虛線為期間收盤中位數。只描述現況，不預測未來。</span><span class="q-en" style="display:none">Bodies span open to close. Volume is turnover (NT$100M); the average covers the selected range; the dotted line is the period median close. Descriptive only, no forecast.</span></div></div></section>')


def _home_environment_html():
    """首頁 20／60 日選股環境摘要；完全使用已完成的歷史報酬。"""
    d = _load_cache("breadth_ma_v3.json", None) or {}
    recent = d.get("recent_returns") or {}
    rows = {int(r.get("days", 0)): r for r in (recent.get("rows") or [])}
    if not rows:
        return ""

    def judgement(pct, lang):
        if pct >= 65:
            return "容易" if lang == "zh" else "Easier"
        if pct >= 55:
            return "偏容易" if lang == "zh" else "Leaning easier"
        if pct >= 45:
            return "分化" if lang == "zh" else "Mixed"
        return "較困難" if lang == "zh" else "Difficult"

    def card(days, lang):
        r = rows.get(days)
        if not r:
            return ""
        pct = float(r.get("win_pct") or 0)
        med = float(r.get("median_return") or 0)
        sign = "+" if med >= 0 else ""
        title = ("過去 %d 個交易日" % days) if lang == "zh" else ("Past %d sessions" % days)
        breadth = (("%s / %s 檔上漲" % (r.get("winners", 0), r.get("base", 0))) if lang == "zh"
                   else ("%s / %s stocks rose" % (r.get("winners", 0), r.get("base", 0))))
        metric = "個股中位報酬" if lang == "zh" else "Median stock return"
        note = (("選股環境：%s · 上漲比例 %.1f%%" % (judgement(pct, lang), pct)) if lang == "zh"
                else ("Selection environment: %s · %.1f%% rose" % (judgement(pct, lang), pct)))
        color = "#c0392b" if med >= 0 else "#27ae60"
        return ('<div class="home-env"><div class="home-env-head"><b>' + title + '</b>'
                '<span>' + breadth + '</span></div><div class="home-env-main"><strong style="color:'
                + color + '">' + sign + ('%.2f%%' % med) + '</strong><small>'
                + metric + '</small></div><div class="home-env-note">'
                + note + '</div></div>')

    as_of = recent.get("as_of") or "—"
    sample_zh, sample_en = _complete_close_sample_copy(
        (rows.get(20) or {}).get("base"), (rows.get(60) or {}).get("base"))
    return ('<div class="home-overview q-zh">' + card(20, "zh") + card(60, "zh") + '</div>'
            '<div class="home-overview q-en" style="display:none">' + card(20, "en") + card(60, "en") + '</div>'
            '<div class="home-section-note"><span class="q-zh">資料截至 ' + str(as_of)
            + '。' + sample_zh + '；數字只描述已實現報酬。</span>'
            '<span class="q-en" style="display:none">As of ' + str(as_of)
            + '. ' + sample_en + '. Realised returns only.</span></div>')


def _taiex_period_return(as_of, period):
    """加權指數截至 as_of（含）的 period 日報酬 %；資料不足回 None。"""
    try:
        taiex = get_taiex_history()
        taiex = taiex[taiex.index <= pd.Timestamp(as_of)].dropna()
        if len(taiex) < period + 1 or float(taiex.iloc[-period - 1]) <= 0:
            return None
        return (float(taiex.iloc[-1]) / float(taiex.iloc[-period - 1]) - 1) * 100
    except Exception:
        return None


def _build_home_rs():
    """收盤後建立首頁 RS60 預覽；訪客請求只讀這份快取。"""
    jid = "__home_rs__%s" % uuid.uuid4().hex[:8]
    JOBS[jid] = {}
    try:
        run_pro_rs(jid, {"period": 60, "threshold": 80})
        result = JOBS[jid]
        if result.get("status") != "done" or not result.get("data_date"):
            return False
        # ⚠️ RS 是同一母體的百分位，「RS > 80」永遠約佔母體 19%（300 檔恆為 57 檔），
        #    不會隨行情變動。首頁檔數另外要求 60 日漲幅跑贏加權指數，數字才有意義。
        data_date = str(result["data_date"]).replace("/", "-")[:10]
        bench = _taiex_period_return(data_date, 60)
        rows = [r for r in result.get("results", []) if int(r.get("rs") or 0) > 80
                and (bench is None or float(r.get("gain") or 0) > bench)]
        _save_cache("home_rs60.json", {
            "date": data_date,
            "n": len(rows),
            "benchmark_gain": None if bench is None else round(bench, 2),
            "top": [{"code": r["code"], "name": r["name"],
                     "name_en": r.get("name_en") or r["name"], "rs": r["rs"]}
                    for r in rows[:6]],
        })
        return True
    finally:
        JOBS.pop(jid, None)


def _home_rs_html():
    """首頁 RS60 島嶼：資料日期過舊時保留入口，但不顯示舊名單。"""
    import html as _h
    d = _load_cache("home_rs60.json", None) or {}
    date = str(d.get("date") or "")
    target = _home_screen_target_date()
    fresh = bool(date and (not target or date >= target) and d.get("n") is not None)
    names_zh = "・".join(_h.escape("%s %s（RS %s）" % (
        r.get("code", ""), r.get("name", ""), r.get("rs", "")))
        for r in d.get("top", [])) if fresh else ""
    names_en = " · ".join(_h.escape("%s %s (RS %s)" % (
        r.get("code", ""), r.get("name_en", ""), r.get("rs", "")))
        for r in d.get("top", [])) if fresh else ""
    count = ('<span class="hs-n">%d</span>' % d["n"]) if fresh else ""
    return (
        '<a class="home-screen" href="/pro/rs?rs=home">'
        '<span class="hs-head"><b class="q-zh">RS 指數</b>'
        '<b class="q-en" style="display:none">RS Ranking</b>' + count + '</span>'
        '<span class="hs-meta q-zh">60 日波段・RS &gt; 80 且跑贏加權指數・市值前 300 大'
        + (('（' + _h.escape(date) + ' 收盤）') if fresh else '（排名更新中）') + '</span>'
        '<span class="hs-meta q-en" style="display:none">60 trading days · RS &gt; 80 &amp; beating TAIEX · Top 300 by cap'
        + ((' (as of ' + _h.escape(date) + ')') if fresh else ' (ranking updating)') + '</span>'
        + (('<span class="hs-list q-zh">' + names_zh + '</span>') if names_zh else '')
        + (('<span class="hs-list q-en" style="display:none">' + names_en + '</span>') if names_en else '')
        + '<span class="hs-go q-zh">查看全部 →</span>'
        '<span class="hs-go q-en" style="display:none">See all →</span></a>')


def _home_screen_html():
    """首頁「今日符合條件」區塊。**只讀快取**，讀不到就回空字串。"""
    import html as _h
    _maybe_rebuild_home_screen()
    d = _load_cache("home_screen_v2.json", None) or {}
    target = _home_screen_target_date()
    have = str(d.get("date") or "").replace("/", "-")[:10]
    # 舊清單比不顯示更誤導；背景已啟動，資料追上後重新整理就會出現。
    if (target and have < target) or d.get("params_key") != HOME_SCREEN_KEY:
        return ""
    n = d.get("n")
    if n is None:
        return ""
    # ⚠️ 掛零是**有意義的結論**，不是壞掉。空頭市場裡「四條均線全多頭」本來就可能
    #    一檔都沒有 —— 直接顯示「0 檔」會像故障，所以換一句話講清楚。
    if n == 0:
        return (
            '<a class="home-screen hs-zero" href="/screener?view=results">'
            '<span class="hs-head">'
            '<b class="q-zh">今天沒有符合條件的股票</b>'
            '<b class="q-en" style="display:none">Nothing matches today</b>'
            '</span>'
            '<span class="hs-meta q-zh">市值前 300 大・嚴格多頭排列・站上 10 日線'
            + (('（' + _h.escape(have) + ' 收盤）') if have else '') + '</span>'
            '<span class="hs-meta q-en" style="display:none">Top 300 by cap · strict bullish '
            'alignment · above 10MA' + ((' (as of ' + _h.escape(have) + ' close)') if have else '')
            + '</span>'
            '<span class="hs-list q-zh">'
            '四條均線全多頭且站上 10 日線的個股掛零，通常出現在跌深或趨勢轉折的時候。</span>'
            '<span class="hs-list q-en" style="display:none">'
            'No stock has all four moving averages stacked bullishly and closes above '
            '10MA — typical of a deep pullback or a turning point.</span>'
            '<span class="hs-go q-zh">自己調條件 →</span>'
            '<span class="hs-go q-en" style="display:none">Adjust the filters →</span>'
            '</a>')

    names_zh = "・".join(
        _h.escape("%s %s" % (x.get("code", ""), x.get("name", "")))
        for x in (d.get("top") or []))
    names_en = "・".join(
        _h.escape("%s %s" % (x.get("code", ""),
                             x.get("name_en") or x.get("name", "")))
        for x in (d.get("top") or []))
    more = ("<span class='hs-more'>…</span>" if n > len(d.get("top") or []) else "")
    return (
        '<a class="home-screen" href="/screener?view=results">'
        '<span class="hs-head">'
        '<b class="q-zh">強勢股篩選</b>'
        '<b class="q-en" style="display:none">Strong Stock Screener</b>'
        '<span class="hs-n">' + str(n) + '</span>'
        '<span class="hs-unit q-zh">檔</span>'
        '<span class="hs-unit q-en" style="display:none">stocks</span>'
        '</span>'
        + '<span class="hs-meta q-zh">市值前 300 大・嚴格多頭排列・站上 10 日線'
        + (('（' + _h.escape(have) + ' 收盤）') if have else '') + '</span>'
        + '<span class="hs-meta q-en" style="display:none">Top 300 by cap · strict bullish '
          'alignment · above 10MA' + ((' (as of ' + _h.escape(have) + ' close)') if have else '')
          + '</span>'
        + ('<span class="hs-list q-zh">' + names_zh + more + '</span>' if names_zh else '')
        + ('<span class="hs-list q-en" style="display:none">' + names_en + more + '</span>' if names_en else '')
        + '<span class="hs-go q-zh">看全部 →</span>'
          '<span class="hs-go q-en" style="display:none">See all →</span>'
        '</a>')


def _daily_menu_date(value):
    """將收盤資料日期轉成社群文案採用的 M/D。"""
    match = re.search(r"(?:^|[^0-9])(\d{4})[-/](\d{1,2})[-/](\d{1,2})", str(value or ""))
    if not match:
        return "—"
    return "%d/%d" % (int(match.group(2)), int(match.group(3)))


def _home_daily_menu_share_html():
    """首頁分享面板：只讀已完成快取，絕不因分享而重新計算市場資料。"""
    import html as _h

    breadth = _load_cache("breadth_ma_v3.json", None) or {}
    recent = breadth.get("recent_returns") or {}
    recent_rows = {int(r.get("days") or 0): r for r in (recent.get("rows") or [])}
    r20, r60 = recent_rows.get(20, {}), recent_rows.get(60, {})
    ma_rows = {int(r.get("period") or 0): r for r in (breadth.get("rows") or [])}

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

    # 嚴格多頭名單和產業分布必須跟首頁卡片一樣：資料落後時不拿舊結果假裝最新。
    screen = _load_cache("home_screen_v2.json", None) or {}
    have = str(screen.get("date") or "").replace("/", "-")[:10]
    target = _home_screen_target_date()
    screen_ready = (screen.get("params_key") == HOME_SCREEN_KEY
                    and (not target or have >= target))
    screen_n = screen.get("n") if screen_ready else None
    try:
        screen_result = int(screen_n)
        screen_count_zh = "%d檔" % screen_result
        screen_count_en = "%d stocks" % screen_result
    except (TypeError, ValueError):
        screen_result = None
        screen_count_zh = "資料更新中"
        screen_count_en = "Updating"

    top_rows = (screen.get("top") or []) if screen_ready else []
    top_names = [str(row.get("name") or "").strip() for row in top_rows[:3]
                 if str(row.get("name") or "").strip()]
    leaders = "、".join(top_names) or ("無（今日無符合檔）" if screen_result == 0 else "資料更新中")
    leaders_en = ", ".join(top_names) or (
        "None (no matches today)" if screen_result == 0 else "Updating")

    industry_counts = {}
    if screen_ready:
        result = (screen.get("result") or {}).get("results") or []
        for row in result:
            industry = str(row.get("industry") or "").strip()
            if industry and industry != "-":
                industry_counts[industry] = industry_counts.get(industry, 0) + 1
    industries = [name for name, _ in sorted(industry_counts.items(),
                                              key=lambda item: (-item[1], item[0]))]
    industry_brief = "、".join(industries[:2])
    industry_brief_en = ", ".join(industries[:2])
    if not industry_brief:
        industry_brief = "無（今日無符合檔）" if screen_result == 0 else "資料更新中"
        industry_brief_en = "None (no matches today)" if screen_result == 0 else "Updating"
    leading_industry = industries[0] if industries else industry_brief
    leading_industry_en = industries[0] if industries else industry_brief_en

    data_date = recent.get("as_of") or breadth.get("date") or screen.get("date")
    date = _daily_menu_date(data_date)
    share_short = _market_share_host_path()
    share_full = _market_share_url()
    win20, med20 = pct(r20.get("win_pct")), pct(r20.get("median_return"), 2, signed=True)
    win60, med60 = pct(r60.get("win_pct")), pct(r60.get("median_return"), 2, signed=True)
    ma60, ma120, ma240 = (pct(ma_rows.get(60, {}).get("pct")),
                          pct(ma_rows.get(120, {}).get("pct")),
                          pct(ma_rows.get(240, {}).get("pct")))
    template_one = """☕ 台股咖啡館・今日菜單（%s）

20日：上漲 %s、中位報酬 %s
60日：上漲 %s、中位報酬 %s

站上季線 %s｜半年線 %s｜年線 %s

今日符合「市值前300・嚴格多頭・站上10日」：%s
產業偏：%s

不是買點清單，是今天的盤面處境。
%s""" % (date, win20, med20, win60, med60, ma60, ma120, ma240,
         screen_count_zh, industry_brief, share_short)
    template_one_en = """☕ Taiwan Stock Coffee · Today’s Menu (%s)

20 sessions: advancers %s, median return %s
60 sessions: advancers %s, median return %s

Above quarterly MA %s · half-year MA %s · yearly MA %s

Today matching “Top 300 · strict bullish · above 10-day”: %s
Sector tilt: %s

Not a buy list — today’s market setting.
%s""" % (date, win20, med20, win60, med60, ma60, ma120, ma240,
         screen_count_en, industry_brief_en, share_short)
    template_two = """盤後整理｜市場寬度與均線強勢股（%s）
先講限制：以下是市值前300大已實現收盤資料，只描述過去選股環境，不預測下一段。
【寬度】
過去20日：上漲家數 %s（%s），中位報酬 %s
過去60日：上漲家數 %s（%s），中位報酬 %s
站上季線 %s／半年線 %s／年線 %s
【今日篩選】
條件：市值前300 + 嚴格多頭排列 + 站上10日線
結果：%s
前幾名：%s
產業較集中：%s（這本身是訊息，不是保證續強）
【怎麼用】
均線看的是一段期間買方的平均成本處境，不是黃金交叉神器。
檔數多、產業集中，代表近期趨勢股擁擠；檔數少，代表能同時滿足條件的標的變窄。
工具：%s""" % (
        date, count(r20), win20, med20, count(r60), win60, med60,
        ma60, ma120, ma240, screen_count_zh, leaders, leading_industry, share_full)
    template_two_en = """After the close｜Breadth & MA leaders (%s)
Limits first: realised closes for the current top 300 — past selection environment only, not a forecast.
【Breadth】
Past 20 sessions: advancers %s (%s), median return %s
Past 60 sessions: advancers %s (%s), median return %s
Above quarterly MA %s / half-year MA %s / yearly MA %s
【Today’s screen】
Rules: Top 300 + strict bullish stack + above 10-day MA
Result: %s
Leaders: %s
Sector concentration: %s (a signal, not a guarantee of follow-through)
【How to use】
Moving averages describe average buyer cost over a stretch — not a golden-cross oracle.
Many names and tight sector clustering mean crowded trends; fewer names mean the set that clears all filters is thinning.
Tool: %s""" % (
        date, count(r20), win20, med20, count(r60), win60, med60,
        ma60, ma120, ma240, screen_count_en, leaders_en, leading_industry_en, share_full)

    # 放進 data-* attribute 前先 escape，股名或產業名稱的特殊字元不能改變 HTML 結構。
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
  var openers=[document.getElementById('homeDailyShareBtn'),document.getElementById('menuDailyShareBtn')].filter(Boolean), lastOpener=null;
  var close=document.getElementById('dailyMenuClose'), text=document.getElementById('dailyMenuText');
  var copy=document.getElementById('dailyMenuCopy'), nativeShare=document.getElementById('dailyMenuNativeShare');
  var status=document.getElementById('dailyMenuStatus'), selected='1';
  function isEn(){ return (typeof LANG!=='undefined' && LANG==='en'); }
  function templates(){
    var en=isEn();
    return {
      '1':root.getAttribute(en?'data-template-1-en':'data-template-1')||'',
      '2':root.getAttribute(en?'data-template-2-en':'data-template-2')||''
    };
  }
  function statusMsg(ok){
    if(ok==='copied') return isEn()?'Copied — paste it into your social apps.':'已複製文案，現在可直接貼到社群平台。';
    if(ok==='manual') return isEn()?'Please select and copy the text manually.':'請手動選取並複製文案。';
    if(ok==='shared') return isEn()?'System share opened.':'已開啟系統分享。';
    if(ok==='share-fail') return isEn()?'System share did not finish — try Copy text.':'系統分享未完成，可改用複製文案。';
    return '';
  }
  function shareTitle(){ return isEn()?"Taiwan Stock Coffee · Today’s Menu":"台股咖啡館・今日菜單"; }
  function setTemplate(kind){
    selected=kind; text.value=templates()[kind]||''; status.textContent='';
    root.querySelectorAll('[data-template]').forEach(function(button){
      var active=button.dataset.template===kind; button.setAttribute('aria-pressed',active?'true':'false');
    });
  }
  function refreshLang(){ setTemplate(selected); }
  function show(opener){
    lastOpener=opener||null;
    dialog.hidden=false; setTemplate(selected); close.focus();
    var sidebar=document.getElementById('sidebar'), overlay=document.getElementById('overlay');
    if(sidebar) sidebar.classList.remove('open'); if(overlay) overlay.classList.remove('show');
  }
  function hide(){ dialog.hidden=true; status.textContent=''; if(lastOpener) lastOpener.focus(); }
  async function copyText(){
    var value=text.value;
    try {
      if(navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(value);
      else { text.focus(); text.select(); if(!document.execCommand('copy')) throw new Error('copy failed'); }
      status.textContent=statusMsg('copied');
    } catch(e) { text.focus(); text.select(); status.textContent=statusMsg('manual'); }
  }
  openers.forEach(function(opener){opener.addEventListener('click',function(e){e.preventDefault();show(opener);});});
  close.addEventListener('click',hide);
  dialog.addEventListener('click',function(e){ if(e.target===dialog) hide(); });
  document.addEventListener('keydown',function(e){ if(e.key==='Escape'&&!dialog.hidden) hide(); });
  root.querySelectorAll('[data-template]').forEach(function(button){ button.addEventListener('click',function(){ setTemplate(button.dataset.template); }); });
  copy.addEventListener('click',copyText);
  nativeShare.addEventListener('click',async function(){
    if(!navigator.share){ await copyText(); return; }
    try { await navigator.share({title:shareTitle(),text:text.value}); status.textContent=statusMsg('shared'); }
    catch(e) { if(e && e.name!=='AbortError') status.textContent=statusMsg('share-fail'); }
  });
  window.refreshDailyMenuShareLang=refreshLang;
  setTemplate('1');
  if(new URLSearchParams(window.location.search).get('share')==='1') show(openers[0]);
})();
</script>''' % (t1, t2, t1_en, t2_en, t1)


PREFETCH_STATE = {"stage": "尚未開始", "done": False, "started_at": None,
                  "finished_at": None, "heartbeat": None, "heartbeat_ts": 0}

# 融資餘額的更新狀態（證交所約 21:30 才公布當日資券餘額，且會因傳輸狀況更晚）
MARGIN_STATE = {"latest": None, "fetched_at": None, "tries": 0,
                "five_year_as_of": None, "five_year_start": None,
                "five_year_count": 0}


def _refresh_margin():
    """重抓融資餘額，回傳最新一筆的日期字串（YYYY-MM-DD）；失敗回 None。

    證交所說明：市場融資融券餘額須待各授信機構整體作業結束並傳輸完成後才公布，
    「會因當日成交量值、各授信機構傳輸是否順遂、更帳次數及作業時間長短而影響完成時間」。
    實務上約 21:30，但不保證 —— 所以排程採「到點開始試，抓到當天資料才收工」。
    """
    try:
        # 不刪歷史快取：只抓最後資料日前後的重疊區間並合併，避免每天重抓 2018 至今。
        m = get_margin_history(force=True)
        if len(m):
            latest = m.index[-1].strftime("%Y-%m-%d")
            five = _update_margin_five_year_cache(m)
            MARGIN_STATE.update(
                latest=latest,
                fetched_at=(_tpe_now()).strftime("%Y-%m-%d %H:%M"),
                five_year_as_of=five.get("as_of"),
                five_year_start=five.get("window_start"),
                five_year_count=five.get("count"))
            return latest
    except Exception:
        pass
    return None


# ---------------- 當沖模擬器：近 60 日日K資料包 ----------------
# 模擬器（/daytrade）用市值前 300 大的真實日K合成盤中走勢。證交所沒有歷史分K，
# 所以只存日K；分K之後另外接。資料包存成 daytrade_real_v1.json，
# 由獨立執行緒背景建立（逐檔抓、拉開間隔），**不佔用 _PREFETCH_LOCK、也不擋排程迴圈**。
DT_REAL_FILE = "daytrade_real_v1.json"
_DT_REAL_LOCK = threading.Lock()
DT_REAL_STATE = {"building": False, "done": 0, "total": 0, "started_at": None,
                 "finished_at": None, "error": None, "next_try": 0.0}


def _daytrade_real_module():
    import importlib.util
    import sys
    mod_name = "stock_coffee_tw_daytrade_real"
    cached = sys.modules.get(mod_name)
    if cached is not None:
        return cached
    mod_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "daytrade_real.py")
    spec = importlib.util.spec_from_file_location(mod_name, mod_path)
    if spec is None or spec.loader is None:
        raise ImportError("unable to load daytrade_real.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _daytrade_real_build():
    """建立資料包。已有人在建就直接跳過。"""
    if not _DT_REAL_LOCK.acquire(blocking=False):
        return
    try:
        DT_REAL_STATE.update(building=True, done=0, error=None,
                             started_at=_tpe_now().strftime("%Y-%m-%d %H:%M"))
        mod = _daytrade_real_module()
        rows = get_top_stocks(300)
        DT_REAL_STATE["total"] = len(rows)

        def fetch(code):
            time.sleep(0.2)
            return _stock_risk_daily(code)

        def progress(done, total):
            DT_REAL_STATE["done"] = done

        bundle = mod.build_bundle(rows, fetch, progress=progress)
        if bundle["stocks"]:
            _save_cache(DT_REAL_FILE, bundle)
            DT_REAL_STATE["finished_at"] = _tpe_now().strftime("%Y-%m-%d %H:%M")
        else:
            DT_REAL_STATE["error"] = "沒有抓到任何日K"
    except Exception as e:
        DT_REAL_STATE["error"] = "%s: %s" % (type(e).__name__, str(e)[:100])
    finally:
        DT_REAL_STATE["building"] = False
        DT_REAL_STATE["next_try"] = time.time() + 30 * 60
        _DT_REAL_LOCK.release()


def _daytrade_real_maybe_refresh():
    """資料包沒涵蓋應有的最後交易日，就在背景重建（失敗至少隔 30 分鐘再試）。"""
    if DT_REAL_STATE["building"] or time.time() < DT_REAL_STATE["next_try"]:
        return
    try:
        mod = _daytrade_real_module()
        cached = _load_cache(DT_REAL_FILE, None)
        if mod.bundle_covers(cached, _expected_last_session()):
            return
        threading.Thread(target=_daytrade_real_build, name="daytrade-real",
                         daemon=True).start()
    except Exception:
        pass


@app.route("/api/daytrade/real")
def api_daytrade_real():
    """當沖模擬器的真實日K資料包。尚未建好時回 building，前端會退回虛構股票。"""
    bundle = _load_cache(DT_REAL_FILE, None)
    if not bundle or not bundle.get("stocks"):
        _daytrade_real_maybe_refresh()
        resp = jsonify(ok=False, building=True, done=DT_REAL_STATE["done"],
                       total=DT_REAL_STATE["total"], error=DT_REAL_STATE["error"])
        resp.headers["Cache-Control"] = "no-store"
        return resp
    mod = _daytrade_real_module()
    resp = jsonify(ok=True, today=_tpe_now().strftime("%Y-%m-%d"),
                   default_date=mod.default_sim_date(
                       bundle["dates"], _tpe_now().strftime("%Y-%m-%d")),
                   **bundle)
    resp.headers["Cache-Control"] = "public, max-age=600"
    return resp


def _scheduler_loop():
    """常駐排程（台北時間）。
    ① 啟動（每次部署／重啟）立刻完整預抓一次 —— Render 無持久化磁碟，
       部署後 cache/ 會清空，不先抓好的話第一位使用者要等很久。
    ② 之後每天 08:00 起檢查台美日公債殖利率；來源仍落後就每小時重試。
       平日 15:00 收盤後更新當日全套。"""
    tpe0 = _tpe_now()
    done = {tpe0.strftime("%Y-%m-%d"): set()}
    # ⚠️⚠️ **啟動預抓必須開自己的執行緒，絕對不能擋住下面的 while 迴圈。**
    #      原本是直接呼叫 `_prefetch_stocks()`，它一旦跑很久（創新高要逐檔打 API、
    #      被限流時更慢），`while True` 就永遠不會開始執行 ——
    #      **08:00 與 15:00 的排程等於完全沒作用**。
    #      2026-08-03 實際發生過：啟動預抓從週日 23:20 卡到週一 21:00 還沒跑完，
    #      整整 22 小時沒有任何排程更新，症狀是網站資料停在上一個交易日。
    #      注意這不是例外（有 try 也擋不住），是「跑太久」，所以一定要拆執行緒。
    def _startup():
        try:
            PREFETCH_STATE.update(done=False,
                                  started_at=tpe0.strftime("%Y-%m-%d %H:%M"))
            _stage("啟動預抓：股票資料")
            _prefetch_stocks()      # 內含首頁 130 日、RS 251 日、估值、EPS、創新高、營收、總經
            PREFETCH_STATE.update(stage="完成", done=True,
                                  finished_at=(_tpe_now())
                                  .strftime("%Y-%m-%d %H:%M"))
        except Exception as e:
            PREFETCH_STATE.update(stage="啟動預抓失敗：%s" % str(e)[:80], done=False)

    threading.Thread(target=_startup, name="startup-prefetch", daemon=True).start()

    # ⚠️ 啟動預抓改成非同步之後，**不再標記當天的 am/pm 已完成**。
    #    因為它可能還沒跑完，甚至可能失敗。讓 15:00 照常觸發一次即可 ——
    #    `_PREFETCH_LOCK` 會擋掉重疊，重複觸發的成本只是「跳過」。

    margin_next_try = 0        # 當日下一次可嘗試抓融資的時間（分鐘），避免每 2 分鐘狂打
    while True:
        try:
            tpe = _tpe_now()
            PREFETCH_STATE["heartbeat_ts"] = time.time()
            PREFETCH_STATE["heartbeat"] = tpe.strftime("%Y-%m-%d %H:%M")
            day = tpe.strftime("%Y-%m-%d")
            hm = tpe.hour * 60 + tpe.minute
            slot = done.setdefault(day, set())
            for k in sorted(done)[:-3]:   # 只保留最近幾天，避免記憶體增長
                done.pop(k, None)
            # ⚠️ `done` 是記憶體變數，重啟就清空 → 每次重啟都會重跑 am 時段。
            #    服務若處在重啟迴圈裡，總經會被反覆強制重抓。用快取新鮮度擋一下。
            # 08:00 起每小時檢查一次。日本財務省每日檔約日本時間 09:30 發布；
            # 來源尚未更新或抓取失敗會在同一天持續重試，
            # 不再因為「剛寫入舊數字」就等到隔天。
            if 8 * 60 <= hm <= 23 * 60 + 59:
                macro_slot = "macro-%02d" % ((hm - 8 * 60) // (MACRO_REFRESH_HOURS * 60))
                macro = _load_cache(MACRO_CACHE_FILE, None)
                if macro_slot not in slot and _macro_refresh_due(macro):
                    slot.add(macro_slot)
                    _stage("更新債券利率與總經")
                    _prefetch_macro(force=True)
                    _stage("完成")
            if time.time() - PROCESS_STARTED > 120:    # 先讓主預抓開跑，再建模擬器資料包
                _daytrade_real_maybe_refresh()
            if hm >= 15 * 60 and tpe.weekday() < 5 and "pm" not in slot:
                slot.add("pm")
                _stage("每日 15:00 更新收盤資料")
                _prefetch_stocks(force=True)   # ⚠️ 一定要 force，否則會讀到舊快取
                PREFETCH_STATE.update(stage="完成",
                                      finished_at=tpe.strftime("%Y-%m-%d %H:%M"))
            # 融資餘額：證交所約 21:30 公布，22:00 開始抓（公布時間 +30 分鐘）。
            # 公布可能延後，所以抓不到當天資料就每 20 分鐘再試，最晚試到 23:40。
            if (tpe.weekday() < 5 and 22 * 60 <= hm <= 23 * 60 + 40
                    and "margin" not in slot
                    and hm >= margin_next_try):
                margin_next_try = hm + 20
                _stage("更新融資餘額")
                latest = _refresh_margin()
                MARGIN_STATE["tries"] += 1
                if latest == day:
                    slot.add("margin")          # 拿到當天資料，今天收工
                _stage("完成")
            if hm < 22 * 60:
                margin_next_try = 0
                MARGIN_STATE["tries"] = 0
        except Exception:
            pass
        time.sleep(120)


@app.route("/api/data-health")
def api_data_health():
    """前端與維運共用的唯讀資料健康端點。"""
    return jsonify(_data_health_snapshot())


@app.route("/healthz")
def healthz():
    """Render 與 CI 使用的輕量存活檢查；不連外、不啟動資料抓取。"""
    response = jsonify(status="ok", build=_build_info())
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.route("/api/version")
def api_version():
    return jsonify(_build_info())



@app.route("/api/prefetch-status")
def api_prefetch_status():
    """查看預抓進度（部署後可開這個網址確認資料是否備妥）。"""
    st = dict(PREFETCH_STATE)
    st["build"] = _build_info()
    st["health"] = _data_health_snapshot()
    st["margin"] = dict(MARGIN_STATE)      # 融資餘額最新日期與抓取時間（可用來觀察實際公布時間）

    # ⭐ 資料實際到哪一天 —— 「排程有沒有真的更新」光看 stage 是看不出來的，
    #    stage 只說「跑完了」，不代表抓到新資料（快取夠新時會直接沿用）。
    #    這幾個欄位是為了下次再遇到「大盤停在上個交易日」時能直接查。
    tpe = _tpe_now()
    st["now_tpe"] = tpe.strftime("%Y-%m-%d %H:%M")
    # ⭐ 卡住多久 —— 只看 stage 看不出「是在跑還是掛了」
    try:
        if st.get("stage_at"):
            mins = (tpe - datetime.strptime(st["stage_at"], "%Y-%m-%d %H:%M")).total_seconds() / 60
            st["stage_stuck_min"] = round(mins)
            if mins > 90:
                st["warning"] = "同一步驟已 %d 分鐘沒動，可能卡住了" % mins
    except Exception:
        pass
    st["prefetch_running"] = _PREFETCH_LOCK.locked()
    st["memory"] = _memory_info()
    data_dates = {}
    for key, name in (("taiex", "taiex.json"), ("margin", "margin.json")):
        try:
            d = _load_cache(name, 24 * 365) or {}
            data_dates[key] = max(d) if d else None
        except Exception:
            data_dates[key] = None
    try:
        margin5 = _load_cache(MARGIN_FIVE_YEAR_CACHE, None) or {}
        data_dates["margin_5y"] = margin5.get("as_of")
        st["margin_5y"] = {
            "window_start": margin5.get("window_start"),
            "as_of": margin5.get("as_of"),
            "count": margin5.get("count"),
            "stats": margin5.get("stats"),
        }
    except Exception:
        st["margin_5y"] = {}
    try:
        hs = _load_cache("home_screen_v2.json", 24 * 365) or {}
        data_dates["home_screen"] = hs.get("date")
        st["home_screen_n"] = hs.get("n")
        st["home_screen_target"] = _home_screen_target_date()
        st["home_screen_rebuild"] = dict(_HOME_REBUILD)
    except Exception:
        pass
    try:
        rs = _load_cache("rs_history_v1.json", None) or {}
        expected = _expected_last_session(TW_SETTLE_HOUR)
        rs["expected_latest"] = expected
        rs["fresh"] = bool(rs.get("ready") and rs.get("newest", "") >= expected)
        st["rs_history"] = rs
        data_dates["rs_history"] = rs.get("newest")
    except Exception:
        st["rs_history"] = {"ready": False, "target": RS_HISTORY_SESSIONS}
    try:
        _seed_rows, seed_meta = _load_breakout_structure_seed()
        data_dates["breakout_structure"] = seed_meta.get("as_of")
        st["breakout_structure"] = {
            "as_of": seed_meta.get("as_of"),
            "universe": seed_meta.get("universe"),
            "source": seed_meta.get("source"),
            "generated_at": seed_meta.get("generated_at"),
        }
    except Exception:
        pass
    st["data_dates"] = data_dates
    try:
        st["cache_written"] = {
            n: time.strftime("%Y-%m-%d %H:%M",
                             time.localtime(os.path.getmtime(os.path.join(CACHE_DIR, n))))
            for n in FORCE_REFRESH_AT_CLOSE + ("margin.json", MARGIN_FIVE_YEAR_CACHE,
                                              "breadth_ma_v3.json")
            if os.path.exists(os.path.join(CACHE_DIR, n))}
    except Exception:
        pass
    st["tw_eps_forecast_schedule"] = dict(TW_EPS_FORECAST_STATE)
    st["tw_eps_forecast_source"] = dict(TW_EPS_FORECAST_SOURCE_DIAG)
    st["reported_eps_schedule"] = dict(REPORTED_EPS_STATE)
    try:
        files = os.listdir(CACHE_DIR)
        st["cached_days"] = len([f for f in files if f.startswith("day_")])
        total = 0
        for f in files:
            p = os.path.join(CACHE_DIR, f)
            if os.path.isfile(p):
                total += os.path.getsize(p)
        st["cache_size_mb"] = round(total / 1024 / 1024, 2)
        st["cache_dir"] = CACHE_DIR
    except Exception:
        st["cached_days"] = 0
    return jsonify(st)


# ---------------- 背景執行緒：第一個請求進來才啟動 ----------------
#
# ⚠️⚠️ **不要在模組載入時 start()。** 2026-08-04 在 Render 實測：
#      `import 時 PID 60 / 現在的 PID 79`，`背景執行緒` 只剩 `MainThread`。
#      import 之後平台做了 fork，而 **fork 不會複製執行緒** ——
#      執行緒留在父行程，對外服務的子行程裡它根本不存在。
#
# ⚠️ 症狀極度誤導：**旗標與心跳看起來完全正常**（`started_at` 有值、
#    `預抓進行中: True`），**預抓永遠停在同一格**（`stage_at` 一直是啟動那一刻），
#    **而且沒有任何錯誤訊息** —— 因為沒有東西出錯，那個執行緒只是不存在。
#    子行程繼承的是 fork 前父行程留下的痕跡。
#
# ⚠️ 不是 `--preload` 造成的（沒開）。fork 來自平台包裝，控制不到。
#
# ⚠️⚠️ **守衛一定要用 PID，不能用布林旗標。**
#      布林值會被 fork 一起複製，子行程會以為自己已經啟動過了 ——
#      那等於把這個 bug 原封不動地搬進「修好的」版本裡。

_BG_PID = None                    # ⚠️ 記「哪個行程啟動過」，不是「有沒有啟動過」
_BG_LOCK = threading.Lock()


def _ensure_background():
    """確保背景排程在**當前這個行程**裡是活的。冪等，可以每個請求都呼叫。"""
    global _BG_PID
    if os.environ.get("ENABLE_PREFETCH", "1") != "1":
        return
    pid = os.getpid()
    if _BG_PID == pid:            # 快路徑：絕大多數請求走到這裡就結束
        return
    with _BG_LOCK:
        if _BG_PID == pid:        # double-check：多執行緒同時進來只能啟動一次
            return
        _BG_PID = pid
        threading.Thread(target=_scheduler_loop, name="scheduler",
                         daemon=True).start()
        if os.environ.get("ENABLE_TW_EPS_FORECAST", "1") == "1":
            try:
                t = threading.Thread(target=_tw_eps_forecast_maintenance,
                                     name="tw-eps-forecast", daemon=True)
                t.start()
                TW_EPS_FORECAST_STATE["thread_started"] = True
            except Exception as exc:
                TW_EPS_FORECAST_STATE["last_result"] = (
                    "台股 EPS forecast 排程啟動失敗：%s" % str(exc)[:100]
                )


@app.before_request
def _bg_boot():
    _ensure_background()


# ⚠️ **刻意不在這裡補一句 `_ensure_background()`。**
#    在模組載入時先起一次看似「早一點開始預抓」，實際上是讓**父行程也跑一份**：
#    兩個行程對同一顆持久化磁碟各抓各的、互相覆蓋快取，
#    而且 `/api/diag` 會看到父行程的痕跡，把這個 bug 藏得更深。
#    代價只是「預抓要等第一個請求進來才開始」——Render 有健康檢查，秒級的事。


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5001))
    print(f"台股策略選股器 → http://127.0.0.1:{port}")
    app.run(host="0.0.0.0", port=port, debug=False)
