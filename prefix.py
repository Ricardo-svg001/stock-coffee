"""Mount a Flask app under /tw or /us without rewriting every route by hand."""
from __future__ import annotations

import gzip
import re
from urllib.parse import urlparse

# Both cafés live under the same origin. Never turn /tw into /us/tw or vice versa.
_MARKET_ROOTS = ("/tw", "/us")
_MARKET_ROOT_SKIP = r"(?:tw|us)"


def _is_market_path(path: str) -> bool:
    path = path or ""
    return any(path == root or path.startswith(root + "/") for root in _MARKET_ROOTS)


def pwa_market(referer: str = "", cookie: str = "") -> str:
    """Which café owns a root-level PWA fetch (manifest / icon / sw).

    iOS and some Androids still request ``/manifest.json`` and
    ``/apple-touch-icon.png`` on the origin, ignoring ``<link rel=manifest>``.
    A permanent redirect of those URLs to Taiwan made “Add to Home Screen”
    from ``/us/`` install the TW app.
    """
    path = urlparse(referer or "").path or ""
    if path == "/us" or path.startswith("/us/"):
        return "us"
    if path == "/tw" or path.startswith("/tw/"):
        return "tw"
    if cookie in ("tw", "us"):
        return cookie
    return "tw"


_US_ICON_ALIASES = frozenset({
    "apple-touch-icon.png",
    "apple-touch-icon-precomposed.png",
    "icon-192.png",
    "icon-512.png",
})


def pwa_root_target(filename: str, market: str) -> str:
    """Where a root-level PWA asset should 302.

    The US café only serves ``/icon.png`` today; iOS still asks for
    ``/apple-touch-icon.png`` and the sized icon names on the origin.
    """
    if market == "us" and filename in _US_ICON_ALIASES:
        return "/us/icon.png"
    return f"/{market}/{filename}"


def _rooted_url_re(prefix: str) -> re.Pattern:
    # Optional backslash covers JS string concatenation inside <script>:
    #   "<a href=\"/stock?symbol=" + encodeURIComponent(s.symbol) + "\">"
    # A bare href="/…" regex misses those, so US screener rows stayed on
    # /stock and the apex legacy route sent them to the Taiwan café.
    return re.compile(
        rf"""(?P<pre>\b(?:href|src|action|poster)=\\?(?P<q>['"]))/(?!/|{_MARKET_ROOT_SKIP}(?:/|(?P=q)))""",
        re.I,
    )


def _fetch_re(prefix: str) -> re.Pattern:
    # Quote or backtick: template-literal fetch(`/api/...`) must be rooted too.
    return re.compile(
        rf"""(?P<pre>\bfetch\(\s*(?P<q>['"`]))/(?!/|{_MARKET_ROOT_SKIP}(?:/|(?P=q)))""",
        re.I,
    )


def _open_window_re(prefix: str) -> re.Pattern:
    return re.compile(
        rf"""(?P<pre>\bopenWindow\(\s*(?P<q>['"]))/(?!/|{_MARKET_ROOT_SKIP}(?:/|(?P=q)))""",
        re.I,
    )


def _icon_badge_re(prefix: str) -> re.Pattern:
    return re.compile(
        rf"""(?P<pre>\b(?:icon|badge)\s*:\s*(?P<q>['"]))/(?!/|{_MARKET_ROOT_SKIP}(?:/|(?P=q)))""",
        re.I,
    )


def _unzip_body(body: bytes, encoding: str):
    """Flask gzips HTML before this middleware; rewrite needs the plaintext."""
    enc = (encoding or "").lower()
    if "gzip" in enc:
        try:
            return gzip.decompress(body), "gzip"
        except Exception:
            return body, None
    return body, None


def _zip_body(body: bytes, kind: str) -> bytes:
    if kind == "gzip":
        return gzip.compress(body, 6)
    return body


def _json_root_re() -> re.Pattern:
    return re.compile(
        rf"""(?P<pre>"(?:start_url|id|scope|src|url)"\s*:\s*")/(?!/|{_MARKET_ROOT_SKIP}(?:/|"))""",
        re.I,
    )


def _rewrite_location(value: str, prefix: str) -> str:
    if not value:
        return value
    if value.startswith(prefix + "/") or value == prefix:
        return value
    if value.startswith("/"):
        if _is_market_path(value.split("?", 1)[0]):
            return value
        return prefix + value
    parsed = urlparse(value)
    if parsed.scheme and parsed.netloc:
        path = parsed.path or "/"
        if path == prefix or path.startswith(prefix + "/") or _is_market_path(path):
            return value
        path = prefix + (path if path.startswith("/") else "/" + path)
        return parsed._replace(path=path).geturl()
    return value


def _rewrite_body(body: bytes, prefix: str, public_origin: str, extra_head: str) -> bytes:
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return body

    attr_re = _rooted_url_re(prefix)
    fetch_re = _fetch_re(prefix)

    def rooted(m):
        return f"{m.group('pre')}{prefix}/"

    text = attr_re.sub(rooted, text)
    text = fetch_re.sub(rooted, text)
    text = _open_window_re(prefix).sub(rooted, text)
    text = _icon_badge_re(prefix).sub(rooted, text)
    text = _json_root_re().sub(rooted, text)
    # runJob('/api/screen') 等字串不會經過 fetch(，必須整段改寫。
    # ⚠ 飆股結構高敏感：只改「真正的 API 路徑」——/api/ 後面還有路徑字元。
    # 不要動 indexOf('/api/') 這種探測字串，否則 token 包裝會改成只認 /tw/api/，
    # 而尚未被改寫的 fetch(`/api/...`) 就帶不上 X-App-Token → 結構頁 401。
    # 這區常被順手改壞，勿隨意動。
    text = re.sub(
        rf"""(['"])(?!{re.escape(prefix)}/|{_MARKET_ROOT_SKIP}/)(/api/)(?=[\w?#-])""",
        rf"\1{prefix}\2",
        text,
    )
    text = text.replace("register('/sw.js'", f"register('{prefix}/sw.js'")
    text = text.replace('register("/sw.js"', f'register("{prefix}/sw.js"')
    text = text.replace("{scope:'/'}", "{scope:'" + prefix + "/'}")
    text = text.replace('{scope:"/"}', '{scope:"' + prefix + '/"}')

    origin = public_origin.rstrip("/")

    def abs_market(m):
        rest = m.group(1) or "/"
        path = rest.split("?", 1)[0]
        if _is_market_path(path):
            return origin + rest
        return origin + prefix + rest

    text = re.sub(r"https://(?:us\.)?stock-coffee\.com(/[^\"'\s<]*)?", abs_market, text)

    # Paint café cream the instant <head> opens — before the path shim runs.
    # Otherwise the injected script sits ahead of page CSS and the WebView stays
    # on the browser default white until hundreds of KB later.
    paint = (
        "<style>html,body{background:#F1EAD9}"
        "html[data-theme=c],html[data-theme=c] body{background:#101B20}"
        "html[data-theme=d],html[data-theme=d] body{background:#E8D8D2}</style>"
    )
    shim = (
        "<script>(function(){var P=" + repr(prefix) + ";"
        "function fix(u){if(typeof u!=='string')return u;"
        "if(u.charAt(0)!=='/')return u;"
        "if(u===P||u.indexOf(P+'/')===0)return u;"
        "if(u==='/tw'||u.indexOf('/tw/')===0||u==='/us'||u.indexOf('/us/')===0)return u;"
        "return P+u;}"
        "var _f=window.fetch;window.fetch=function(i,n){"
        "if(typeof i==='string')i=fix(i);"
        "return _f.call(this,i,n);};"
        "var ps=history.pushState.bind(history),rs=history.replaceState.bind(history);"
        "history.pushState=function(s,t,u){return ps(s,t,u==null?u:fix(u));};"
        "history.replaceState=function(s,t,u){return rs(s,t,u==null?u:fix(u));};"
        "document.addEventListener('click',function(e){"
        "var a=e.target&&e.target.closest?e.target.closest('a'):null;"
        "if(!a)return;var h=a.getAttribute('href');if(!h)return;"
        "var f=fix(h);if(f!==h)a.setAttribute('href',f);"
        "},true);"
        "})();</script>\n"
    )
    inject = paint + shim + extra_head
    if inject and re.search(r"<head", text, re.I):
        text = re.sub(r"(<head[^>]*>)", r"\1" + inject, text, count=1, flags=re.I)
    # Also stamp the <html> tag so the first parsed token already carries the bg.
    if re.search(r"<html\b", text, re.I) and "background:" not in (re.search(r"<html[^>]*>", text, re.I).group(0) if re.search(r"<html\b", text, re.I) else ""):
        text = re.sub(
            r"(<html\b)([^>]*>)",
            r'\1 style="background:#F1EAD9"\2',
            text,
            count=1,
            flags=re.I,
        )
    return text.encode("utf-8")


class ApiMarketFallback:
    """舊前端仍會打 /api/screen。依 Referer 轉進 /tw 或 /us，POST 本體才不會丟。"""

    def __init__(self, app, skip_prefixes=("/api/catalog",)):
        self.app = app
        self.skip_prefixes = skip_prefixes

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO") or ""
        if path.startswith("/api/") and not any(path.startswith(s) for s in self.skip_prefixes):
            referer = environ.get("HTTP_REFERER") or ""
            parsed = urlparse(referer)
            ref_path = parsed.path or ""
            market = "/us" if "/us" in ref_path else "/tw"
            environ["PATH_INFO"] = market + path
        return self.app(environ, start_response)


class PrefixMiddleware:
    def __init__(self, app, prefix: str, public_origin: str, extra_head: str = ""):
        self.app = app
        self.prefix = prefix.rstrip("/") or prefix
        self.public_origin = public_origin.rstrip("/")
        self.extra_head = extra_head

    def __call__(self, environ, start_response):
        if not environ.get("PATH_INFO"):
            environ["PATH_INFO"] = "/"

        captured = []
        streamed = []

        def dummy_start(status, headers, exc_info=None):
            captured[:] = [status, list(headers), exc_info]
            return streamed.append

        app_iter = self.app(environ, dummy_start)
        try:
            body = b"".join(streamed) + b"".join(app_iter)
        finally:
            close = getattr(app_iter, "close", None)
            if close:
                close()

        status, headers, exc_info = captured or ["200 OK", [], None]
        ctype = ""
        encoding = ""
        hdrs = []
        for key, value in headers:
            low = key.lower()
            if low == "location":
                value = _rewrite_location(value, self.prefix)
            elif low == "content-type":
                ctype = value
            elif low == "content-length":
                continue
            elif low == "content-encoding":
                encoding = value
                continue
            hdrs.append((key, value))

        low_type = ctype.lower()
        rewritable = any(kind in low_type for kind in (
            "text/html", "text/javascript", "application/javascript",
            "text/xml", "application/xml", "text/css",
            "application/json", "application/manifest+json",
        ))
        unzipped, zip_kind = _unzip_body(body, encoding)
        if rewritable and (zip_kind or not encoding):
            extra = self.extra_head if "html" in low_type else ""
            body = _rewrite_body(unzipped, self.prefix, self.public_origin, extra)
            if zip_kind:
                body = _zip_body(body, zip_kind)
        if encoding:
            hdrs.append(("Content-Encoding", encoding))

        hdrs.append(("Content-Length", str(len(body))))
        if "html" in low_type:
            market = "us" if self.prefix == "/us" else "tw"
            hdrs.append((
                "Set-Cookie",
                f"sc_market={market}; Path=/; Max-Age=31536000; SameSite=Lax",
            ))
        start_response(status, hdrs, exc_info)
        return [body]


class HostRedirect:
    """Send legacy hosts to the merged origin. us.* → /us/; www → apex."""

    US_HOSTS = frozenset({"us.stock-coffee.com", "www.us.stock-coffee.com"})
    WWW_HOSTS = frozenset({"www.stock-coffee.com"})

    def __init__(self, app, origin: str):
        self.app = app
        self.origin = origin.rstrip("/")

    def __call__(self, environ, start_response):
        host = (environ.get("HTTP_HOST") or "").split(":")[0].lower()
        path = environ.get("PATH_INFO") or "/"
        qs = environ.get("QUERY_STRING") or ""
        dest = None
        if host in self.US_HOSTS:
            if path == "/us" or path.startswith("/us/"):
                dest_path = path
            else:
                dest_path = "/us" + (path if path.startswith("/") else "/" + path)
            dest = self.origin + dest_path
        elif host in self.WWW_HOSTS:
            dest = self.origin + (path if path.startswith("/") else "/" + path)
        if dest:
            if qs:
                dest = dest + "?" + qs
            start_response("301 Moved Permanently", [
                ("Location", dest),
                ("Content-Type", "text/plain; charset=utf-8"),
                ("Content-Length", "0"),
            ])
            return [b""]
        return self.app(environ, start_response)
