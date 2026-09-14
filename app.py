#!/usr/bin/env python3
"""Stock Coffee 合併閘道：/ 品牌留白，/tw 台股主頁，/us 美股主頁。"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

from flask import Flask, Response, redirect, request, send_from_directory
from werkzeug.middleware.dispatcher import DispatcherMiddleware
from werkzeug.middleware.proxy_fix import ProxyFix

from prefix import (
    ApiMarketFallback, HostRedirect, PrefixMiddleware, pwa_market, pwa_root_target,
)
import visitor_stats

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

tw_app = PrefixMiddleware(
    _load_flask_app(ROOT / "markets/tw/app.py", "stockcoffee_tw", TW_CACHE),
    "/tw",
    PUBLIC_ORIGIN,
)
us_app = PrefixMiddleware(
    _load_flask_app(ROOT / "markets/us/app.py", "stockcoffee_us", US_CACHE),
    "/us",
    PUBLIC_ORIGIN,
    extra_head=US_HEAD,
)

# static_folder=None: Flask's built-in /static uses no-cache and would
# shadow our versioned landing-image headers.
gateway = Flask(__name__, static_folder=None)
gateway.wsgi_app = ProxyFix(gateway.wsgi_app, x_for=1, x_proto=1, x_host=1)
visitor_stats.attach(gateway)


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


_LANDING_IMAGE_EXTS = {".gif", ".jpg", ".jpeg", ".png", ".webp"}
_LANDING_IMAGE_CACHE = "public, max-age=31536000, immutable"


def _is_versioned_landing_image(name):
    base = Path(name).name.lower()
    if not base.startswith("landing-"):
        return False
    return Path(base).suffix in _LANDING_IMAGE_EXTS


@gateway.get("/static/<path:name>")
def static_file(name):
    if _is_versioned_landing_image(name):
        resp = send_from_directory(ROOT / "static", name, max_age=31536000)
        resp.headers["Cache-Control"] = _LANDING_IMAGE_CACHE
        return resp
    return send_from_directory(ROOT / "static", name)


@gateway.after_request
def _cache_versioned_landing_images(resp):
    path = (request.path or "").split("?", 1)[0]
    name = path.rsplit("/", 1)[-1]
    if path.startswith("/static/") and _is_versioned_landing_image(name):
        resp.headers["Cache-Control"] = _LANDING_IMAGE_CACHE
    return resp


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
        if slug == "stock":
            continue
        endpoint = "legacy_" + slug.replace("/", "_").replace("<path:aid>", "aid")
        app.add_url_rule("/" + slug, endpoint, make(slug))

    def legacy_stock():
        """Apex /stock is ambiguous now that both cafés have a stock page.

        US screener rows were built as JS `href=\"/stock?symbol=…\"`, which
        the HTML rewriter used to miss, so the browser hit this route and a
        blanket 301 sent Apple etc. to /tw/stock. Route by query: `symbol`
        is US, `code` (or neither) stays Taiwan. 302 so a cached 301 to TW
        can be replaced after the link fix.
        """
        qs = request.query_string.decode("utf-8", "ignore")
        suffix = ("?" + qs) if qs else ""
        if request.args.get("symbol"):
            return redirect("/us/stock" + suffix, code=302)
        return redirect("/tw/stock" + suffix, code=302)

    app.add_url_rule("/stock", "legacy_stock", legacy_stock)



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
})), PUBLIC_ORIGIN)


if __name__ == "__main__":
    from werkzeug.serving import run_simple
    port = int(os.environ.get("PORT", "5001"))
    run_simple("0.0.0.0", port, app, use_debugger=False, use_reloader=False, threaded=True)
