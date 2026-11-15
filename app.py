#!/usr/bin/env python3
"""Stock Coffee 合併閘道：/ 品牌留白，/tw 台股主頁，/us 美股主頁。"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import requests
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from flask import Flask, Response, jsonify, redirect, request, send_from_directory
from werkzeug.middleware.dispatcher import DispatcherMiddleware
from werkzeug.middleware.proxy_fix import ProxyFix

from prefix import (
    ApiMarketFallback, HostRedirect, PrefixMiddleware, pwa_market, pwa_root_target,
)
import visitor_stats
import game_rooms
import study_edits
import study_notes
from version_history import VersionHistory

ROOT = Path(__file__).resolve().parent
PUBLIC_ORIGIN = os.environ.get("PUBLIC_ORIGIN", "https://stock-coffee.com").rstrip("/")
DATA_ROOT = Path(os.environ.get("DATA_ROOT") or ROOT / "data")
os.environ.setdefault("DATA_ROOT", str(DATA_ROOT))
TW_CACHE = Path(os.environ.get("TW_CACHE_DIR") or DATA_ROOT / "tw")
US_CACHE = Path(os.environ.get("US_CACHE_DIR") or DATA_ROOT / "us")
TW_CACHE.mkdir(parents=True, exist_ok=True)
US_CACHE.mkdir(parents=True, exist_ok=True)

# 子應用在 import 時讀這些環境變數
def _same_site_market_path(raw: str, fallback: str) -> str:
    """Collapse absolute sister-café URLs onto this host's /tw or /us path.

    Legacy env values like https://us.stock-coffee.com still open a different
    origin inside the installed app and force a Custom Tab URL bar. Prefer the
    merged-site paths so standalone display stays chrome-free.
    """
    value = (raw or "").strip() or fallback
    if value.startswith("/"):
        return value if value.endswith("/") else value + "/"
    try:
        from urllib.parse import urlparse
        parsed = urlparse(value if "://" in value else "https://" + value)
    except Exception:
        return fallback
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "/").rstrip("/") + "/"
    ours = urlparse(PUBLIC_ORIGIN).hostname or ""
    if host in {ours.lower(), "stock-coffee.com", "www.stock-coffee.com",
                "us.stock-coffee.com", "tw.stock-coffee.com"}:
        if path.startswith("/us"):
            return "/us/"
        if path.startswith("/tw"):
            return "/tw/"
        if host.startswith("us."):
            return "/us/"
        if host.startswith("tw."):
            return "/tw/"
        return fallback
    return value


os.environ["US_URL"] = _same_site_market_path(os.environ.get("US_URL", ""), "/us/")
os.environ["TW_URL"] = _same_site_market_path(os.environ.get("TW_URL", ""), "/tw/")


def _load_flask_app(py_file: Path, module_name: str, cache_dir: Path):
    os.environ["CACHE_DIR"] = str(cache_dir)
    spec = importlib.util.spec_from_file_location(module_name, py_file)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"無法載入 {py_file}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    if hasattr(mod, "SITE_URL"):
        if module_name.endswith("tw"):
            mod.SITE_URL = PUBLIC_ORIGIN + "/tw"
        else:
            mod.SITE_URL = PUBLIC_ORIGIN + "/us"
    return mod.app


TW_PAGES = [
    "stock", "industries", "screener", "pullback", "breakout-structure",
    "growth", "consolidation", "macro", "twr", "member", "about",
    "comparison", "risk", "alerts", "deduction", "pro", "pro/rs",
    "articles", "privacy", "offline", "market-barometer",
]
US_HEAD = '<link rel="stylesheet" href="/static/us-unique.css">\n'


def _tokens_head(market):
    """共用設計 token：標記市場後載入 static/tokens.css，排在頁面內嵌樣式之前。"""
    css = ROOT / "static" / "tokens.css"
    ver = int(css.stat().st_mtime) if css.exists() else 0
    return (
        f"<script>document.documentElement.setAttribute('data-market','{market}')</script>"
        f'<link rel="stylesheet" href="/static/tokens.css?v={ver}">\n'
    )


def _shared_tail():
    """台美股共用樣式（首頁元件＋共用介面層），排在頁面內嵌 CSS 之後。"""
    links = []
    for name in ("cafe-home.css", "market-ui.css"):
        css = ROOT / "static" / name
        ver = int(css.stat().st_mtime) if css.exists() else 0
        links.append(f'<link rel="stylesheet" href="/static/{name}?v={ver}">\n')
    return "".join(links)

BROAD_INFLATION_HEAD = r"""
<style>
#broadInflationCard .broad-inflation-stat .mv{margin-bottom:10px}
#broadInflationCard .broad-source-line{
  display:block;
  margin-top:4px;
  font-size:13px;
  line-height:1.45;
  font-weight:800;
  letter-spacing:.01em;
  color:var(--espresso,#33241a);
}
</style>
<script>
(function(){
  const MARKET = location.pathname.startsWith('/us') ? 'us' : 'tw';
  let loading = false;
  function pct(v){ return Number.isFinite(Number(v)) ? Number(v).toFixed(2) + '%' : '—'; }
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch])); }
  async function renderBroadInflation(){
    const box=document.getElementById('macroBox');
    if(!box || loading || box.querySelector('#broadInflationCard')) return;
    if(!box.querySelector('.card')) return;
    loading=true;
    try{
      const res=await fetch(location.origin+'/api/broad-inflation?market='+MARKET,{cache:'no-store'});
      if(!res.ok) throw new Error('broad inflation unavailable');
      const d=await res.json();
      const rows=(d.periods||[]).map(p =>
        '<div class="mstat broad-inflation-stat">'+
          '<div class="ml">'+esc(p.label)+'</div>'+
          '<div class="mv">'+pct(p.broad)+'</div>'+
          '<div class="broad-source-line">CPI '+pct(p.cpi)+'</div>'+
          '<div class="broad-source-line">住宅價格 '+pct(p.housing)+'</div>'+
        '</div>'
      ).join('');
      if(!rows) return;
      const card=document.createElement('div');
      card.className='card';
      card.id='broadInflationCard';
      card.innerHTML =
        '<h2>廣義購買力通膨 <small style="font-size:.72em;font-weight:600;opacity:.72">推估值</small></h2>'+
        '<div class="macro-grid">'+rows+'</div>'+
        '<p style="margin:12px 0 0;font-size:12px;line-height:1.7;opacity:.78">'+
          'CPI 75% + 住宅價格 25%，採幾何加權：[(1+CPI)<sup>0.75</sup> × (1+住宅價格)<sup>0.25</sup>] − 1。'+
          '資料以 CPI 與住宅價格都有的最新共同期間對齊；這是 Stock Coffee 研究型購買力指標，不是官方 CPI。'+
          '住宅價格已反映土地與建物成交價，不另加土地價格。'+
        '</p>'+
        '<div class="msub" style="margin-top:8px">'+esc(d.source_note||'')+' · 最新共同期間 '+esc(d.source_period||'')+'</div>';
      const status=box.querySelector(':scope > .status:last-child');
      box.insertBefore(card,status||null);
    }catch(e){
      const box=document.getElementById('macroBox');
      if(box && !box.querySelector('#broadInflationError')){
        const note=document.createElement('div');
        note.className='card';note.id='broadInflationError';
        note.innerHTML='<h2>廣義購買力通膨 <small style="font-size:.72em;font-weight:600;opacity:.72">推估值</small></h2>'+
          '<div class="status">推估通膨資料暫時無法完成計算；官方 CPI 仍可正常使用。</div>';
        const status=box.querySelector(':scope > .status:last-child');
        box.insertBefore(note,status||null);
      }
    }finally{ loading=false; }
  }
  function arm(){
    const box=document.getElementById('macroBox');
    if(!box) return;
    new MutationObserver(renderBroadInflation).observe(box,{childList:true,subtree:false});
    renderBroadInflation();
  }
  if(document.readyState==='loading') document.addEventListener('DOMContentLoaded',arm);
  else arm();
})();
</script>
"""

VERSION_UPDATES_HEAD = r"""
<style>
.sc-version-modal[hidden]{display:none}
.sc-version-modal{position:fixed;inset:0;z-index:10000;display:grid;place-items:center;padding:18px;background:rgba(27,18,12,.58);backdrop-filter:blur(3px)}
.sc-version-panel{width:min(760px,100%);max-height:min(82vh,760px);overflow:auto;border:1px solid var(--grounds,#e4d7c1);border-radius:18px;background:var(--foam,#fbf6ec);color:var(--espresso,#33241a);box-shadow:0 24px 70px rgba(0,0,0,.28)}
.sc-version-head{position:sticky;top:0;z-index:1;display:flex;align-items:center;justify-content:space-between;gap:16px;padding:16px 18px;border-bottom:1px solid var(--grounds,#e4d7c1);background:var(--foam,#fbf6ec)}
.sc-version-head h2{margin:0;font-size:20px}
.sc-version-close{border:1px solid var(--grounds,#e4d7c1);border-radius:999px;background:transparent;color:inherit;width:36px;height:36px;font-size:22px;cursor:pointer}
.sc-version-list{padding:6px 18px 18px}
.sc-version-item{padding:16px 0;border-bottom:1px solid var(--grounds,#e4d7c1)}
.sc-version-item:last-child{border-bottom:0}
.sc-version-meta{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;font-size:12px;opacity:.72;margin-bottom:6px}
.sc-version-title{font-weight:800;font-size:16px;line-height:1.5}
.sc-version-body{margin-top:7px;white-space:pre-wrap;font-size:13px;line-height:1.7;opacity:.9}
.sc-version-pr{font-weight:700;color:var(--caramel,#a56c24);text-decoration:none}
.sc-version-status{padding:24px 0;text-align:center;opacity:.75}
.sc-visitors{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;margin:14px 0 4px}
.sc-visitor-card{border:1px solid var(--grounds,#e4d7c1);border-radius:12px;padding:10px 12px;background:color-mix(in srgb,var(--foam,#fbf6ec) 70%,#fff)}
.sc-visitor-card small{display:block;font-size:12px;opacity:.72}
.sc-visitor-card b{display:block;font-size:24px;line-height:1.25;margin-top:2px}
.sc-visitor-card span{display:block;font-size:12px;opacity:.7}
@media(max-width:600px){.sc-version-modal{padding:0;align-items:end}.sc-version-panel{max-height:88vh;border-radius:18px 18px 0 0}.sc-version-list{padding-left:15px;padding-right:15px}}
</style>
<script>
(function(){
  function escText(value){ return String(value == null ? '' : value); }
  /* 近 7 天訪客：台股、美股各自去重；在哪間咖啡館開就只顯示那間，入口頁兩間都顯示。 */
  function renderVisitors(v){
    const box=document.getElementById('scVisitors');
    if(!box) return;
    box.innerHTML='';
    if(!v) return;
    const path=location.pathname, only=path.startsWith('/us')?['us']:path.startsWith('/tw')?['tw']:['tw','us'];
    const fmtDay=d=>String(d||'').slice(5).replace('-','/');
    only.forEach(m=>{
      const w=v[m]; if(!w) return;
      const card=document.createElement('div');card.className='sc-visitor-card';
      const label=document.createElement('small');label.textContent=(m==='us'?'美股咖啡館':'台股咖啡館')+'・近 7 天訪客';
      const num=document.createElement('b');num.textContent=Number(w.uv||0).toLocaleString()+' 人';
      const range=document.createElement('span');range.textContent=fmtDay(w.from)+'～'+fmtDay(w.to)+'（台北時間，每天滾動更新）';
      card.append(label,num,range);box.append(card);
    });
  }
  function ensureUi(){
    const footer=document.querySelector('footer.site-footer');
    if(!footer || document.getElementById('scVersionLink')) return;
    const rows=footer.querySelectorAll(':scope > div');
    const linksRow=rows.length>1?rows[1]:footer.querySelector('div');
    if(!linksRow) return;
    linksRow.append(document.createTextNode(' · '));
    const btn=document.createElement('a');
    btn.href='#version-updates';btn.id='scVersionLink';
    btn.innerHTML='<span class="q-zh">版本更新</span><span class="q-en" style="display:none">Updates</span>';
    linksRow.append(btn);

    const modal=document.createElement('div');
    modal.className='sc-version-modal';modal.id='scVersionModal';modal.hidden=true;
    modal.setAttribute('role','dialog');modal.setAttribute('aria-modal','true');modal.setAttribute('aria-labelledby','scVersionTitle');
    modal.innerHTML='<section class="sc-version-panel"><div class="sc-version-head"><h2 id="scVersionTitle"><span class="q-zh">版本更新</span><span class="q-en" style="display:none">Version updates</span></h2><button type="button" class="sc-version-close" aria-label="關閉">×</button></div><div class="sc-version-list"><div class="sc-visitors" id="scVisitors"></div><div id="scVersionList"><div class="sc-version-status">讀取更新紀錄…</div></div></div></section>';
    document.body.append(modal);
    const close=()=>{modal.hidden=true;document.body.style.overflow='';btn.focus();};
    modal.querySelector('.sc-version-close').addEventListener('click',close);
    modal.addEventListener('click',e=>{if(e.target===modal)close();});
    document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!modal.hidden)close();});
    btn.addEventListener('click',async(e)=>{
      e.preventDefault();
      modal.hidden=false;document.body.style.overflow='hidden';
      const list=document.getElementById('scVersionList');
      list.innerHTML='<div class="sc-version-status">讀取更新紀錄…</div>';
      try{
        const res=await fetch(location.origin+'/api/version-updates',{cache:'no-store'});
        if(!res.ok) throw new Error('site changelog request failed');
        const data=await res.json();
        renderVisitors(data.visitors);
        const items=data.items||[];
        if(!items.length){list.innerHTML='<div class="sc-version-status">目前沒有可顯示的更新紀錄。</div>';return;}
        list.innerHTML='';
        items.forEach(it=>{
          const article=document.createElement('article');article.className='sc-version-item';
          const meta=document.createElement('div');meta.className='sc-version-meta';
          const date=document.createElement('span');date.textContent=escText(it.date||'');
          const pr=document.createElement('a');pr.className='sc-version-pr';pr.target='_blank';pr.rel='noopener noreferrer';pr.href=it.url||'#';pr.textContent='PR #'+escText(it.number||'');
          meta.append(date,pr);
          const title=document.createElement('div');title.className='sc-version-title';title.textContent=escText(it.title||'');
          const body=document.createElement('div');body.className='sc-version-body';body.textContent=escText(it.body||'沒有補充說明。');
          article.append(meta,title,body);list.append(article);
        });
      }catch(e){
        list.innerHTML='<div class="sc-version-status">暫時無法取得版本更新，請稍後再試。</div>';
      }
    });
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',ensureUi);else ensureUi();
})();
</script>
"""



tw_app = PrefixMiddleware(
    _load_flask_app(ROOT / "markets/tw/app.py", "stockcoffee_tw", TW_CACHE),
    "/tw",
    PUBLIC_ORIGIN,
    extra_head=_tokens_head("tw") + VERSION_UPDATES_HEAD,
    extra_tail=_shared_tail(),
)
us_app = PrefixMiddleware(
    _load_flask_app(ROOT / "markets/us/app.py", "stockcoffee_us", US_CACHE),
    "/us",
    PUBLIC_ORIGIN,
    extra_head=_tokens_head("us") + US_HEAD + VERSION_UPDATES_HEAD,
    extra_tail=_shared_tail(),
)

# static_folder=None: Flask's built-in /static uses no-cache and would
# shadow our versioned landing-image headers.
gateway = Flask(__name__, static_folder=None)
gateway.wsgi_app = ProxyFix(gateway.wsgi_app, x_for=1, x_proto=1, x_host=1)
visitor_stats.attach(gateway)
gateway.register_blueprint(game_rooms.bp)
study_notes.register(gateway, DATA_ROOT)
study_edits.register(gateway, DATA_ROOT,
                     Path(os.environ.get("STUDY_HANDOUT_DIR") or ROOT / "static" / "study" / "handouts"),
                     ROOT / "static" / "study" / "index.html")


def _landing_asset(stem, still=False):
    """Prefer a GIF when present; still=True keeps a static jpg/png for reduced motion."""
    static = ROOT / "static"
    motion = (".gif", ".webp", ".jpg", ".jpeg", ".png")
    stills = (".jpg", ".jpeg", ".png", ".webp")
    for ext in stills if still else motion:
        path = static / f"{stem}{ext}"
        if path.exists():
            return f"/static/{stem}{ext}?v={int(path.stat().st_mtime)}"
    return f"/static/{stem}.jpg"


@gateway.get("/")
def landing():
    html = (ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    landscape = _landing_asset("landing-landscape")
    og = PUBLIC_ORIGIN + _landing_asset("landing-landscape", still=True).split("?")[0]
    html = (html
            .replace("__OG_IMAGE__", og)
            .replace("__LANDSCAPE_MOTION__", landscape)
            .replace("__LANDSCAPE_STILL__", _landing_asset("landing-landscape", still=True))
            .replace("__PORTRAIT_MOTION__", _landing_asset("landing-portrait"))
            .replace("__PORTRAIT_STILL__", _landing_asset("landing-portrait", still=True)))
    resp = Response(html, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _games_ui(html):
    """牌桌遊戲共用外框（頂欄、按鈕、大廳排版與分頁、滑動破版修正），排在遊戲內嵌樣式之後。"""
    def ver(name):
        f = ROOT / "static" / name
        return int(f.stat().st_mtime) if f.exists() else 0
    html = html.replace("</head>", f'<link rel="stylesheet" href="/static/games-ui.css?v={ver("games-ui.css")}">\n</head>', 1)
    # 大廳分頁：手機一次只顯示一組設定（玩家／規則／背景／連線）
    html = html.replace("</body>", f'<script src="/static/games-lobby.js?v={ver("games-lobby.js")}" defer></script>\n</body>', 1)
    return _games_music(html)


def _games_music(html):
    """桌遊背景音樂：兩首 Web Audio 合成的原創小曲，預設小音量，頂欄 ♪ 可開關。"""
    f = ROOT / "static" / "games-music.js"
    ver = int(f.stat().st_mtime) if f.exists() else 0
    return html.replace("</body>", f'<script src="/static/games-music.js?v={ver}" defer></script>\n</body>', 1)


@gateway.get("/game")
@gateway.get("/game/")
def stock_monopoly_game():
    """股市大富翁：單一 HTML 遊戲頁（同機輪流或與電腦對戰）。"""
    html = (ROOT / "static" / "game.html").read_text(encoding="utf-8")
    canonical = PUBLIC_ORIGIN + "/game"
    head = (
        '<meta name="description" content="大富翁玩法的股市投資遊戲：台股、美股、日股三國棋盤，收購公司、競標股份、打出手牌，和電腦或朋友同機對戰。">\n'
        f'<link rel="canonical" href="{canonical}">\n'
        '<meta property="og:title" content="股市大富翁｜Stock Coffee">\n'
        f'<meta property="og:url" content="{canonical}">\n'
        # 啟用本站的線上對戰（HTTP 輪詢房間中繼，見 game_rooms.py）
        '<script>window.SC_GAME_API="/api/game";</script>\n'
    )
    html = html.replace("<title>股市大富翁</title>", "<title>股市大富翁｜Stock Coffee</title>\n" + head, 1)
    html = html.replace(
        "<!--home-->",
        '<a href="/" class="nav-btn">← 回 Stock Coffee</a>',
        1,
    )
    html = _games_music(html)
    resp = Response(html, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@gateway.get("/uno")
@gateway.get("/uno/")
def uno_card_table():
    """UNO 牌桌：2–4 人 UNO，真人與電腦混搭，依剩餘手牌累計失分；肖像取自股市物語。"""
    html = (ROOT / "static" / "uno.html").read_text(encoding="utf-8")
    canonical = PUBLIC_ORIGIN + "/uno"
    head = (
        '<meta name="description" content="UNO 牌桌：2 到 4 人同機或和電腦對戰，股市物語角色當對手，可切換桌遊館、夏日海灘、鬧區夜市等牌桌背景，結束時依剩餘手牌計算失分。">\n'
        f'<link rel="canonical" href="{canonical}">\n'
        '<meta property="og:title" content="UNO 牌桌｜Stock Coffee">\n'
        f'<meta property="og:url" content="{canonical}">\n'
        # 選單「離開」直接回網站首頁；SC_GAME_API 啟用和好友連線（與股市大富翁共用 game_rooms.py 的房間中繼）
        '<script>window.SC_HOME="/";window.SC_GAME_API="/api/game";</script>\n'
    )
    html = html.replace("<title>UNO 牌桌</title>", "<title>UNO 牌桌｜Stock Coffee</title>\n" + head, 1)
    html = html.replace("<!--home-->", '<a href="/" class="home-link">← 回 Stock Coffee</a>', 1)
    html = _games_ui(html)
    resp = Response(html, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@gateway.get("/rummi")
@gateway.get("/rummi/")
def rummi_card_table():
    """拉密牌桌：2–4 人拉密（Rummikub 玩法），破冰 30 分、可拆組重排，依剩餘手牌累計失分。"""
    html = (ROOT / "static" / "rummi.html").read_text(encoding="utf-8")
    canonical = PUBLIC_ORIGIN + "/rummi"
    head = (
        '<meta name="description" content="拉密牌桌：2 到 4 人同機或和電腦對戰的數字牌遊戲，組成群組與順子、拆開桌上牌組重排，最先出完的人獲勝，其他人依剩餘手牌計算失分。">\n'
        f'<link rel="canonical" href="{canonical}">\n'
        '<meta property="og:title" content="拉密牌桌｜Stock Coffee">\n'
        f'<meta property="og:url" content="{canonical}">\n'
        # 選單「離開」直接回網站首頁；SC_GAME_API 啟用和好友連線（與股市大富翁共用 game_rooms.py 的房間中繼）
        '<script>window.SC_HOME="/";window.SC_GAME_API="/api/game";</script>\n'
    )
    html = html.replace("<title>拉密牌桌</title>", "<title>拉密牌桌｜Stock Coffee</title>\n" + head, 1)
    html = html.replace("<!--home-->", '<a href="/" class="home-link">← 回 Stock Coffee</a>', 1)
    html = _games_ui(html)
    resp = Response(html, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@gateway.get("/dominion")
@gateway.get("/dominion/")
def dominion_card_table():
    """皇輿爭霸：2–4 人牌庫構築遊戲（基本版、陰謀、海國、繁榮第二版），可和好友連線。"""
    html = (ROOT / "static" / "dominion.html").read_text(encoding="utf-8")
    canonical = PUBLIC_ORIGIN + "/dominion"
    head = (
        '<meta name="description" content="皇輿爭霸：2 到 4 人的牌庫構築卡牌遊戲，收錄基本版、陰謀、海國、繁榮共 103 種王國牌，可自選王國牌、和電腦對戰或與好友線上連線。">\n'
        f'<link rel="canonical" href="{canonical}">\n'
        '<meta property="og:title" content="皇輿爭霸｜Stock Coffee">\n'
        f'<meta property="og:url" content="{canonical}">\n'
        # 選單「離開」直接回網站首頁；SC_GAME_API 啟用和好友連線（與股市大富翁共用 game_rooms.py 的房間中繼）
        '<script>window.SC_HOME="/";window.SC_GAME_API="/api/game";</script>\n'
    )
    html = html.replace("<title>皇輿爭霸</title>", "<title>皇輿爭霸｜Stock Coffee</title>\n" + head, 1)
    html = html.replace("<!--home-->", '<a href="/" class="home-link">← 回 Stock Coffee</a>', 1)
    html = _games_ui(html)
    resp = Response(html, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@gateway.get("/joraku")
@gateway.get("/joraku/")
def joraku_board_game():
    """上洛：3–4 人戰國吃墩區域控制遊戲，含原版 6 張變體規則，可和好友連線。"""
    html = (ROOT / "static" / "joraku.html").read_text(encoding="utf-8")
    canonical = PUBLIC_ORIGIN + "/joraku"
    head = (
        '<meta name="description" content="上洛：3 到 4 人的戰國吃墩區域控制桌遊，打牌布陣武士、調動大名爭奪各國，三輪論功行賞；可選原版變體規則、和電腦對戰或與好友線上連線。">\n'
        f'<link rel="canonical" href="{canonical}">\n'
        '<meta property="og:title" content="上洛｜Stock Coffee">\n'
        f'<meta property="og:url" content="{canonical}">\n'
        # 選單「離開」直接回網站首頁；SC_GAME_API 啟用和好友連線（與股市大富翁共用 game_rooms.py 的房間中繼）
        '<script>window.SC_HOME="/";window.SC_GAME_API="/api/game";</script>\n'
    )
    html = html.replace("<title>上洛</title>", "<title>上洛｜Stock Coffee</title>\n" + head, 1)
    html = html.replace("<!--home-->", '<a href="/" class="home-link">← 回 Stock Coffee</a>', 1)
    html = _games_ui(html)
    resp = Response(html, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@gateway.get("/loveletter")
@gateway.get("/loveletter/")
def loveletter_card_game():
    """情書：2–6 人推理小品卡牌遊戲，可選經典版或 2019 新版牌組，可和好友連線。"""
    html = (ROOT / "static" / "loveletter.html").read_text(encoding="utf-8")
    canonical = PUBLIC_ORIGIN + "/loveletter"
    head = (
        '<meta name="description" content="情書：2 到 6 人的推理卡牌小品，每回合抽一張打一張，用宮中人物的能力淘汰對手、把情書送到公主手上；可選經典版或 2019 新版（間諜、宰相）牌組，和電腦對戰或與好友線上連線。">\n'
        f'<link rel="canonical" href="{canonical}">\n'
        '<meta property="og:title" content="情書｜Stock Coffee">\n'
        f'<meta property="og:url" content="{canonical}">\n'
        # 選單「離開」直接回網站首頁；SC_GAME_API 啟用和好友連線（與股市大富翁共用 game_rooms.py 的房間中繼）
        '<script>window.SC_HOME="/";window.SC_GAME_API="/api/game";</script>\n'
    )
    html = html.replace("<title>情書</title>", "<title>情書｜Stock Coffee</title>\n" + head, 1)
    html = html.replace("<!--home-->", '<a href="/" class="home-link">← 回 Stock Coffee</a>', 1)
    html = _games_ui(html)
    resp = Response(html, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@gateway.get("/life")
@gateway.get("/life/")
def life_quality_calculator():
    """生活品質計算器：依家庭型態與年收分配食衣住行育樂，反推房價、車價與各地可買坪數。"""
    html = (ROOT / "static" / "life.html").read_text(encoding="utf-8")
    canonical = PUBLIC_ORIGIN + "/life"
    head = (
        '<meta name="description" content="輸入稅前或實領年收，依家庭型態算出每月食衣住行育樂與投資預算，反推買得起的房價、車價，以及各縣市行政區可買或可租的坪數。">\n'
        f'<link rel="canonical" href="{canonical}">\n'
        '<meta property="og:title" content="生活品質計算器｜Stock Coffee">\n'
        f'<meta property="og:url" content="{canonical}">\n'
    )
    html = html.replace("<title>生活品質計算器</title>", "<title>生活品質計算器｜Stock Coffee</title>\n" + head, 1)
    html = html.replace("<!--home-->", '<a href="/" class="home-link">← 回 Stock Coffee</a>', 1)
    resp = Response(html, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


PANDA_NEXT_DIR = ROOT / "static" / "panda-next"


@gateway.get("/panda")
@gateway.get("/panda/")
def panda_park():
    """熊貓樂園 2.0（PixiJS／WebGL 2.5D 版）。建置結果在 static/panda-next/，原始碼在 games/panda-park/。"""
    index = PANDA_NEXT_DIR / "index.html"
    if not index.is_file():
        return panda_classic()
    html = index.read_text(encoding="utf-8")
    canonical = PUBLIC_ORIGIN + "/panda"
    head = (
        '<meta name="description" content="熊貓樂園：在竹林小島上養熊貓寶寶和小動物，倒飼料、買玩具、蓋涼亭竹屋、種櫻花挖池塘，可旋轉縮放島嶼，有晴天、日落、月夜、銀河、雷雨天氣與 lofi 背景音樂。">\n'
        f'<link rel="canonical" href="{canonical}">\n'
        '<meta property="og:title" content="熊貓樂園｜Stock Coffee">\n'
        f'<meta property="og:url" content="{canonical}">\n'
    )
    html = html.replace("<title>熊貓樂園 2.0</title>", "<title>熊貓樂園｜Stock Coffee</title>\n" + head, 1)
    resp = Response(html, mimetype="text/html; charset=utf-8")
    # 頁面每次都抓最新版；它引用的程式檔名帶雜湊，新版一定是新檔名，不會新舊混用
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


@gateway.get("/panda/assets/<path:name>")
def panda_asset(name):
    resp = send_from_directory(PANDA_NEXT_DIR / "assets", name, max_age=31536000)
    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return resp


@gateway.get("/panda/next")
@gateway.get("/panda/next/")
def panda_next_moved():
    """2.0 測試期間的網址，正式上線後導回 /panda。"""
    return redirect("/panda", code=301)


@gateway.get("/panda/classic")
@gateway.get("/panda/classic/")
def panda_classic():
    """原版熊貓樂園（1.0，單一 HTML Canvas 版）保留在這裡，存檔與 2.0 分開。"""
    html = (ROOT / "static" / "panda.html").read_text(encoding="utf-8")
    canonical = PUBLIC_ORIGIN + "/panda/classic"
    head = (
        '<meta name="description" content="原版熊貓樂園：畫圈召喚熊貓寶寶，買玩具、倒飼料照顧牠們。">\n'
        f'<link rel="canonical" href="{canonical}">\n'
        '<meta property="og:title" content="熊貓樂園 原版｜Stock Coffee">\n'
        f'<meta property="og:url" content="{canonical}">\n'
    )
    html = html.replace("<title>熊貓樂園</title>", "<title>熊貓樂園 原版｜Stock Coffee</title>\n" + head, 1)
    html = html.replace("<!--home-->", '<a href="/panda" class="home-link">← 熊貓樂園 2.0</a>', 1)
    resp = Response(html, mimetype="text/html; charset=utf-8")
    # 每次進入都重新下載，不讓瀏覽器或 bfcache 沿用舊頁面與舊畫布
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


@gateway.get("/daytrade")
@gateway.get("/daytrade/")
def daytrade_simulator():
    """當沖模擬器：股票現股當沖、台指期貨、外匯保證金的高槓桿警示練習（單一 HTML）。"""
    html = (ROOT / "static" / "daytrade.html").read_text(encoding="utf-8")
    canonical = PUBLIC_ORIGIN + "/daytrade"
    head = (
        '<meta name="description" content="模擬台股現股當沖、台指期貨與外匯保證金交易：隨機走勢搭配真實手續費、稅、保證金與強制平倉規則，親身體會高槓桿的快速致富與快速破產。">\n'
        f'<link rel="canonical" href="{canonical}">\n'
        '<meta property="og:title" content="當沖模擬器｜Stock Coffee">\n'
        f'<meta property="og:url" content="{canonical}">\n'
    )
    html = html.replace("<title>當沖模擬器</title>", "<title>當沖模擬器｜Stock Coffee</title>\n" + head, 1)
    html = html.replace("<!--home-->", '<a href="/" class="home-link">← 回 Stock Coffee</a>', 1)
    html = _DAYTRADE_ASSET_RE.sub(_daytrade_asset_versioned, html)
    resp = Response(html, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@gateway.get("/story")
@gateway.get("/story/")
def stock_story():
    """股市物語：在虛構上市公司上班 30 天的戀愛＋職場劇情遊戲，交易與劇情共用帳戶。"""
    html = (ROOT / "static" / "story.html").read_text(encoding="utf-8")
    canonical = PUBLIC_ORIGIN + "/story"
    head = (
        '<meta name="description" content="股市物語：在虛構上市公司雲杉電子上班 30 天，經歷內線誘惑、三天股災、融資斷頭與職場大反轉。戀愛＋職場劇情，交易與人生共用一個帳戶。">\n'
        f'<link rel="canonical" href="{canonical}">\n'
        '<meta property="og:title" content="股市物語｜Stock Coffee">\n'
        f'<meta property="og:url" content="{canonical}">\n'
    )
    html = html.replace("<title>股市物語</title>", "<title>股市物語｜Stock Coffee</title>\n" + head, 1)
    resp = Response(html, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


STUDY_DIR = ROOT / "static" / "study"


@gateway.get("/study")
def study_index_redirect():
    # 頁面內用相對路徑讀附件，網址必須以 / 結尾才會對到 /study/ 底下。
    return redirect("/study/", code=301)


@gateway.get("/study/")
def study_index():
    """六科學習提問索引：檢察事務官六科講義、歷屆題詳解與學習提問；註解不需登入即可新增。"""
    resp = send_from_directory(STUDY_DIR, "index.html", mimetype="text/html", conditional=True, max_age=0)
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@gateway.get("/study/<path:name>")
def study_asset(name):
    if name == "index.html":
        return redirect("/study/", code=301)
    resp = send_from_directory(STUDY_DIR, name, conditional=True, max_age=3600)
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@gateway.get("/story2")
@gateway.get("/story2/")
def stock_story_ch2():
    """股市物語第二章「夜盤的燈」：期貨教學 × 技術分析（第 1 週先行開放），承接第一章存檔。"""
    html = (ROOT / "static" / "story2.html").read_text(encoding="utf-8")
    canonical = PUBLIC_ORIGIN + "/story2"
    head = (
        '<meta name="description" content="股市物語第二章：夜盤的燈。從微台指期、保證金、逐日結算學起，在咖啡館樓上的夜盤研究室練習 5 分 K 與停損。所有公司與人物皆為虛構。">\n'
        f'<link rel="canonical" href="{canonical}">\n'
        '<meta property="og:title" content="股市物語・第二章｜Stock Coffee">\n'
        f'<meta property="og:url" content="{canonical}">\n'
    )
    html = html.replace("<title>股市物語・第二章</title>", "<title>股市物語・第二章｜Stock Coffee</title>\n" + head, 1)
    resp = Response(html, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


_DAYTRADE_ASSET_RE = re.compile(r'"/static/(daytrade/[\w./-]+\.(?:js|css))"')


def _daytrade_asset_versioned(m):
    """拆分後的當沖模擬器檔案加上修改時間版本號，部署後瀏覽器會抓新版。"""
    name = m.group(1)
    path = ROOT / "static" / name
    ver = int(path.stat().st_mtime) if path.exists() else 0
    return f'"/static/{name}?v={ver}"'


_CLAW_BUNDLE_RE = re.compile(r"^claw\.[0-9a-f]{8,}\.js$")


def _claw_bundle():
    """tools/claw 打包出的 static/claw/claw.<hash>.js（檔名含內容雜湊，可永久快取）。"""
    found = sorted((ROOT / "static" / "claw").glob("claw.*.js"), key=lambda p: p.stat().st_mtime)
    found = [p for p in found if _CLAW_BUNDLE_RE.match(p.name)]
    if not found:
        raise FileNotFoundError("static/claw/claw.<hash>.js missing; run: cd tools/claw && npm run build")
    return found[-1]


def _is_hashed_claw_bundle(name):
    parts = Path(name).parts
    return len(parts) == 2 and parts[0] == "claw" and bool(_CLAW_BUNDLE_RE.match(parts[1]))


@gateway.get("/claw")
@gateway.get("/claw/")
def claw_simulator():
    """娃娃機模擬器：3D 零食場、選物場、兌換場，台主參數與一鍵擺槍口（單一 HTML）。"""
    html = (ROOT / "static" / "claw.html").read_text(encoding="utf-8")
    bundle = _claw_bundle()
    html = (html.replace("__CLAW_BUNDLE__", f"/static/claw/{bundle.name}")
                .replace("__CLAW_BUNDLE_BYTES__", str(bundle.stat().st_size)))
    canonical = PUBLIC_ORIGIN + "/claw"
    head = (
        f'<link rel="canonical" href="{canonical}">\n'
        f'<meta property="og:url" content="{canonical}">\n'
    )
    html = html.replace("<title>娃娃機模擬器</title>", "<title>娃娃機模擬器｜Stock Coffee</title>\n" + head, 1)
    html = html.replace("<!--home-->", '<a href="/" class="home-link">← 回 Stock Coffee</a>', 1)
    resp = Response(html, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@gateway.get("/reef")
@gateway.get("/reef/")
def kenting_reef():
    """墾丁海底世界：WebGPU 即時渲染的墾丁珊瑚礁（單一 HTML，全部程序化生成，無圖片與外部函式庫）。"""
    html = (ROOT / "static" / "reef.html").read_text(encoding="utf-8")
    canonical = PUBLIC_ORIGIN + "/reef"
    head = (
        '<meta name="description" content="墾丁海底世界：用 WebGPU 即時渲染的墾丁珊瑚礁，自由潛水看枝狀珊瑚、海扇、沉船、梭魚風暴與 20 種墾丁海洋生物，靠近就跳出生物說明卡，還能探頭出水看衝浪客與香蕉船。">\n'
        f'<link rel="canonical" href="{canonical}">\n'
        '<meta property="og:title" content="墾丁海底世界">\n'
        f'<meta property="og:url" content="{canonical}">\n'
    )
    html = html.replace("<title>墾丁海底 · WebGPU</title>", "<title>墾丁海底世界｜Stock Coffee</title>\n" + head, 1)
    html = html.replace("<!--home-->", '<a href="/" class="home-link">← 回 Stock Coffee</a>', 1)
    resp = Response(html, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


_LANDING_IMAGE_EXTS = {".gif", ".jpg", ".jpeg", ".png", ".webp"}
_LANDING_IMAGE_CACHE = "public, max-age=31536000, immutable"


def _is_versioned_landing_image(name):
    base = Path(name).name.lower()
    if not base.startswith("landing-"):
        return False
    return Path(base).suffix in _LANDING_IMAGE_EXTS


@gateway.get("/static/<path:name>")
def static_file(name):
    if _is_hashed_claw_bundle(name):
        resp = send_from_directory(ROOT / "static", name, max_age=31536000,
                                   mimetype="text/javascript; charset=utf-8")
        resp.headers["Cache-Control"] = _LANDING_IMAGE_CACHE
        return resp
    if _is_versioned_landing_image(name):
        resp = send_from_directory(ROOT / "static", name, max_age=31536000)
        resp.headers["Cache-Control"] = _LANDING_IMAGE_CACHE
        return resp
    resp = send_from_directory(ROOT / "static", name)
    if name.startswith("study/"):
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    if name.startswith("story/"):
        # 股市物語素材：每次以 ETag 重新驗證，換圖後玩家不會一直看到舊圖
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@gateway.get("/api/story-img-list")
def story_img_list():
    """股市物語圖檔清單，供「清除快取」按鈕逐一強制重抓。"""
    d = ROOT / "static" / "story" / "img"
    names = sorted(f.name for f in d.iterdir() if f.suffix.lower() in _LANDING_IMAGE_EXTS)
    resp = jsonify([f"/static/story/img/{n}" for n in names])
    resp.headers["Cache-Control"] = "no-store"
    return resp


@gateway.after_request
def _cache_versioned_landing_images(resp):
    path = (request.path or "").split("?", 1)[0]
    name = path.rsplit("/", 1)[-1]
    if path.startswith("/static/") and (_is_versioned_landing_image(name)
                                        or _is_hashed_claw_bundle(path[len("/static/"):])):
        resp.headers["Cache-Control"] = _LANDING_IMAGE_CACHE
    return resp



_BROAD_INFLATION_FALLBACK_TW = {
    # 內政部住宅價格指數（基期 105 年=100）的必要比較錨點。
    # Zeabur 若暫時被 pip.moi.gov.tw 擋住，仍可算近一年／本年度／5 年／10 年，
    # 而不是只保底最新一期、導致所有比較都缺基期。
    "2016Q1": 99.32,
    "2021Q1": 110.61,
    "2025Q1": 149.03,
    "2025Q4": 145.52,
    "2026Q1": 143.85,
}


def _quarter_month(quarter):
    return int(quarter) * 3


def _growth_between(series, latest_key, base_key):
    latest = series.get(latest_key)
    base = series.get(base_key)
    if latest in (None, 0) or base in (None, 0):
        return None
    return (float(latest) / float(base) - 1.0) * 100.0


def _fred_monthly_series(mod, series_id, years=12):
    rows = mod._fred_series_raw(series_id, years=years)
    return {str(date)[:7]: float(value) for date, value in rows}


def _latest_common_month(*series):
    common = set(series[0])
    for values in series[1:]:
        common &= set(values)
    return max(common) if common else None


def _tw_housing_index_series():
    """內政部全國住宅價格季指數，key=YYYYQn。

    官網的「表2 全國及六都住宅價格指數」自 2012Q3 起提供完整歷史。
    只抓每列第一個數字（全國），不把六都或土地價格再加一次。
    """
    url = "https://pip.moi.gov.tw/Publicize/Info/E1060"
    values = {}
    try:
        r = requests.get(url, timeout=15, headers={
            "User-Agent": "Mozilla/5.0 StockCoffee/1.0",
            "Accept-Language": "zh-TW,zh;q=0.9",
        })
        r.raise_for_status()
        text = re.sub(r"<[^>]+>", " ", r.text)
        text = re.sub(r"&nbsp;|&#160;", " ", text)
        text = re.sub(r"\s+", " ", text)
        # 網頁表格列展平後會是「114年第4季 145.52 ...」。
        for roc_year, quarter, raw in re.findall(
                r"(?<!\d)(1\d{2})\s*年第\s*([1-4])\s*季\s+([0-9]+(?:\.[0-9]+)?)", text):
            year = int(roc_year) + 1911
            value = float(raw)
            # 排除摘要文字中的季變動率等百分比；住宅價格指數目前合理落在 50~250。
            if 50 <= value <= 250:
                values[f"{year}Q{quarter}"] = value
    except Exception:
        pass
    values.update({k: v for k, v in _BROAD_INFLATION_FALLBACK_TW.items()
                   if k not in values})
    return values


def _tw_cpi_monthly_series():
    mod = sys.modules.get("stockcoffee_tw")
    if mod is None or not hasattr(mod, "_tw_cpi_index_series"):
        return {}
    raw = mod._tw_cpi_index_series()
    out = {}
    for period, value in raw.items():
        m = re.fullmatch(r"(\d{4})M(\d{2})", str(period))
        if m:
            out[f"{m.group(1)}-{m.group(2)}"] = float(value)
    return out


def _broad_rate(cpi_rate, housing_rate):
    if cpi_rate is None or housing_rate is None:
        return None
    return ((1.0 + float(cpi_rate) / 100.0) ** 0.75
            * (1.0 + float(housing_rate) / 100.0) ** 0.25 - 1.0) * 100.0


def _period_result(label, cpi_series, housing_series, latest_key, base_key):
    cpi = _growth_between(cpi_series, latest_key, base_key)
    housing = _growth_between(housing_series, latest_key, base_key)
    broad = _broad_rate(cpi, housing)
    if broad is None:
        return None
    return {
        "label": label,
        "latest": latest_key,
        "base": base_key,
        "cpi": round(cpi, 2),
        "housing": round(housing, 2),
        "broad": round(broad, 2),
    }


def _us_broad_inflation_payload():
    mod = sys.modules.get("stockcoffee_us")
    if mod is None or not hasattr(mod, "_fred_series_raw"):
        raise RuntimeError("US macro source unavailable")
    cpi = _fred_monthly_series(mod, "CPIAUCSL", years=12)
    housing = _fred_monthly_series(mod, "HPIPONM226S", years=12)
    latest = _latest_common_month(cpi, housing)
    if not latest:
        raise RuntimeError("US CPI/HPI common period unavailable")
    year, month = map(int, latest.split("-"))
    periods = []

    def add(label, base):
        row = _period_result(label, cpi, housing, latest, base)
        if row:
            periods.append(row)

    add("近一年", f"{year - 1:04d}-{month:02d}")
    # 本年度以最新共同月份對上一年 12 月；若最新恰為 12 月，本年度就是完整一年。
    add("本年度", f"{year - 1:04d}-12")
    add("近五年", f"{year - 5:04d}-{month:02d}")
    add("近十年", f"{year - 10:04d}-{month:02d}")
    if not periods:
        raise RuntimeError("US broad inflation periods incomplete")
    return {
        "market": "us",
        "source_period": latest,
        "source_note": "BLS CPI + FHFA Purchase-Only HPI（FRED 月資料）",
        "periods": periods,
    }


def _tw_broad_inflation_payload():
    cpi_month = _tw_cpi_monthly_series()
    housing_q = _tw_housing_index_series()
    if not cpi_month or not housing_q:
        raise RuntimeError("TW CPI/HPI source unavailable")

    # 以房價最新季為上限，再確認同一季末 CPI 已發布，避免混用不同日期。
    usable = []
    for qkey in housing_q:
        m = re.fullmatch(r"(\d{4})Q([1-4])", qkey)
        if not m:
            continue
        year, quarter = int(m.group(1)), int(m.group(2))
        month_key = f"{year:04d}-{_quarter_month(quarter):02d}"
        if month_key in cpi_month:
            usable.append((qkey, month_key))
    if not usable:
        raise RuntimeError("TW CPI/HPI common quarter unavailable")
    latest_q, latest_m = max(usable)
    year = int(latest_q[:4])
    quarter = int(latest_q[-1])

    # 把季 HPI 投影成季末月 key，讓共用的期間計算函式可直接使用。
    housing_month = {}
    for qkey, value in housing_q.items():
        m = re.fullmatch(r"(\d{4})Q([1-4])", qkey)
        if m:
            housing_month[f"{int(m.group(1)):04d}-{_quarter_month(int(m.group(2))):02d}"] = value

    periods = []
    def add(label, base_month):
        row = _period_result(label, cpi_month, housing_month, latest_m, base_month)
        if row:
            periods.append(row)

    add("近一年", f"{year - 1:04d}-{_quarter_month(quarter):02d}")
    # 季資料無法精確表達 1/1 至當下，採前一年 Q4 作本年度基期。
    add("本年度", f"{year - 1:04d}-12")
    add("近五年", f"{year - 5:04d}-{_quarter_month(quarter):02d}")
    add("近十年", f"{year - 10:04d}-{_quarter_month(quarter):02d}")
    if not periods:
        raise RuntimeError("TW broad inflation periods incomplete")
    return {
        "market": "tw",
        "source_period": latest_q,
        "source_note": "主計總處 CPI（月）+ 內政部全國住宅價格指數（季），以季末月份對齊",
        "periods": periods,
    }


def _broad_inflation_payload(market):
    data = _us_broad_inflation_payload() if market == "us" else _tw_broad_inflation_payload()
    # 相容第一版前端欄位：主畫面取「近一年」。
    current = next((row for row in data["periods"] if row["label"] == "近一年"), data["periods"][0])
    data.update({
        "cpi_yoy": current["cpi"],
        "housing_yoy": current["housing"],
        "broad_yoy": current["broad"],
        "cpi_period": current["latest"],
        "housing_period": data["source_period"],
        "weights": {"cpi": 0.75, "housing": 0.25},
        "method": "[(1+CPI)^0.75 * (1+HPI)^0.25] - 1",
        "estimated": True,
    })
    return data


@gateway.get("/api/broad-inflation")
def broad_inflation():
    market = (request.args.get("market") or "tw").lower()
    if market not in ("tw", "us"):
        return {"error": "market must be tw or us"}, 400
    try:
        return _broad_inflation_payload(market)
    except Exception as exc:
        return {"error": str(exc), "market": market}, 503



VERSION_UPDATES_FILE = ROOT / "version_updates.json"
VERSION_HISTORY = VersionHistory(VERSION_UPDATES_FILE)


@gateway.get("/api/version-updates")
def version_updates():
    """Serve recent merged PRs, falling back to the bundled release notes."""
    try:
        payload = dict(VERSION_HISTORY.get())
        try:
            payload["visitors"] = visitor_stats.weekly_by_market()
        except Exception:
            gateway.logger.exception("Weekly visitor stats unavailable")
        resp = Response(
            json.dumps(payload, ensure_ascii=False),
            mimetype="application/json",
        )
        resp.headers["Cache-Control"] = "no-store"
        return resp
    except Exception as exc:
        gateway.logger.exception("Version history unavailable")
        return {"error": "Version history unavailable", "items": []}, 503


@gateway.get("/healthz")
def healthz():
    return {
        "ok": True,
        "markets": ["tw", "us"],
        "tw_cache": str(TW_CACHE),
        "us_cache": str(US_CACHE),
    }


@gateway.get("/api/catalog.json")
def catalog_json():
    path = ROOT / "api/catalog.json"
    return Response(path.read_text(encoding="utf-8"), mimetype="application/json")


@gateway.get("/api")
def catalog_html():
    data = json.loads((ROOT / "api/catalog.json").read_text(encoding="utf-8"))
    rows = []
    for market, info in data["markets"].items():
        rows.append(f"<h2>/{market}</h2><ul>")
        for ep in info["endpoints"]:
            if ep["kind"] != "api":
                continue
            methods = ",".join(ep["methods"])
            rows.append(f"<li><code>{methods}</code> {ep['path']}</li>")
        rows.append("</ul>")
    body = (
        "<!DOCTYPE html><html lang='zh-Hant'><head><meta charset='utf-8'>"
        "<title>Stock Coffee API</title>"
        "<style>body{font:16px/1.6 sans-serif;max-width:860px;margin:32px auto;padding:0 16px;"
        "background:#EFE6D6;color:#33241A}code{background:#F7F1E6;padding:2px 6px;border-radius:6px}</style>"
        "</head><body><h1>API 目錄</h1>"
        "<p>機器可讀：<a href='/api/catalog.json'>/api/catalog.json</a></p>"
        + "".join(rows)
        + "</body></html>"
    )
    return Response(body, mimetype="text/html")


def _market_sitemap_xml(module_name: str) -> str:
    mod = sys.modules[module_name]
    with mod.app.app_context():
        resp = mod.sitemap_xml()
        return resp.get_data(as_text=True)


def _url_blocks(xml: str) -> str:
    return "\n".join(re.findall(r"  <url>.*?</url>", xml, flags=re.S))


@gateway.get("/robots.txt")
def robots_txt():
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /api/\n"
        "Disallow: /tw/api/\n"
        "Disallow: /us/api/\n"
        "Disallow: /sw.js\n"
        "Disallow: /tw/sw.js\n"
        "Disallow: /us/sw.js\n"
        "\n"
        f"Sitemap: {PUBLIC_ORIGIN}/sitemap.xml\n"
    )
    return Response(body, mimetype="text/plain; charset=utf-8")


@gateway.get("/sitemap.xml")
def sitemap_xml():
    """Canonical sitemap for the apex domain: brand `/` plus `/tw` and `/us` URLs."""
    import html as _h
    today = date.today().isoformat()
    loc = _h.escape(PUBLIC_ORIGIN + "/")
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'
        ' xmlns:xhtml="http://www.w3.org/1999/xhtml">',
        "  <url>",
        f"    <loc>{loc}</loc>",
        f"    <lastmod>{today}</lastmod>",
        "    <changefreq>weekly</changefreq>",
        "    <priority>1.0</priority>",
        "  </url>",
        _url_blocks(_market_sitemap_xml("stockcoffee_tw")),
        _url_blocks(_market_sitemap_xml("stockcoffee_us")),
        "</urlset>",
    ]
    return Response("\n".join(parts) + "\n", mimetype="application/xml")


_PWA_ROOT_FILES = (
    "manifest.json",
    "sw.js",
    "apple-touch-icon.png",
    "apple-touch-icon-precomposed.png",
    "icon.png",
    "icon-192.png",
    "icon-512.png",
)


def _pwa_root_redirects(app):
    """302 origin PWA files to /tw or /us. Never 301 — browsers cache that."""

    def make(filename):
        def _go():
            market = pwa_market(
                request.headers.get("Referer", ""),
                request.cookies.get("sc_market", ""),
            )
            dest = pwa_root_target(filename, market)
            resp = redirect(dest, code=302)
            resp.headers["Cache-Control"] = "private, no-store"
            resp.headers["Set-Cookie"] = (
                f"sc_market={market}; Path=/; Max-Age=31536000; SameSite=Lax"
            )
            return resp
        return _go

    for name in _PWA_ROOT_FILES:
        endpoint = "pwa_root_" + name.replace(".", "_").replace("-", "_")
        app.add_url_rule("/" + name, endpoint, make(name))


def _legacy_redirects(app):
    extra = [
        "article/<path:aid>",
        "en/article/<path:aid>",
        "en/articles",
        "ads.txt",
        "me.jpg",
    ]
    slugs = list(dict.fromkeys(TW_PAGES + extra))

    def make(slug):
        def _go(**kwargs):
            rest = slug
            if "aid" in kwargs:
                rest = slug.replace("<path:aid>", kwargs["aid"])
            return redirect("/tw/" + rest.lstrip("/"), code=301)
        return _go

    for slug in slugs:
        endpoint = "legacy_" + slug.replace("/", "_").replace("<path:aid>", "aid")
        app.add_url_rule("/" + slug, endpoint, make(slug))



def _twa_assetlinks_payload():
    """Apex Digital Asset Links for the Play Store TWA.

    Verification only accepts https://<host>/.well-known/assetlinks.json —
    /tw/... and /us/... copies are invisible to Android. Without this apex
    file, opening / or /us/ from the installed TW app falls into a Custom Tab
    with a URL bar.
    """
    pkg = os.environ.get("TWA_PACKAGE", "")
    fps = []
    for key in sorted(os.environ):
        if key.startswith("TWA_FINGERPRINT"):
            fps.extend(part.strip() for part in os.environ[key].split(",") if part.strip())
    # de-dupe, keep order
    seen = set()
    fps = [f for f in fps if not (f in seen or seen.add(f))]
    if not pkg or not fps:
        return []
    return [{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {
            "namespace": "android_app",
            "package_name": pkg,
            "sha256_cert_fingerprints": fps,
        },
    }]


@gateway.get("/.well-known/assetlinks.json")
def assetlinks():
    return Response(
        json.dumps(_twa_assetlinks_payload(), ensure_ascii=False),
        mimetype="application/json",
        headers={"Cache-Control": "public, max-age=300"},
    )


_pwa_root_redirects(gateway)
_legacy_redirects(gateway)

app = HostRedirect(ApiMarketFallback(DispatcherMiddleware(gateway, {
    "/tw": tw_app,
    "/us": us_app,
}), skip_prefixes=("/api/catalog", "/api/broad-inflation", "/api/version-updates", "/api/game/", "/api/study/")), PUBLIC_ORIGIN)


if __name__ == "__main__":
    from werkzeug.serving import run_simple
    port = int(os.environ.get("PORT", "5001"))
    run_simple("0.0.0.0", port, app, use_debugger=False, use_reloader=False, threaded=True)
