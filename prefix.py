"""Mount a Flask app under /tw or /us without rewriting every route by hand."""
from __future__ import annotations

import re
from urllib.parse import urlparse


def _rooted_url_re(prefix: str) -> re.Pattern:
    slug = re.escape(prefix.lstrip("/"))
    return re.compile(
        rf"""(?P<pre>\b(?:href|src|action|poster)=(?P<q>['"]))/(?!/|{slug}(?:/|(?P=q)))""",
        re.I,
    )


def _fetch_re(prefix: str) -> re.Pattern:
    slug = re.escape(prefix.lstrip("/"))
    return re.compile(
        rf"""(?P<pre>\bfetch\(\s*(?P<q>['"]))/(?!/|{slug}(?:/|(?P=q)))""",
    )


def _rewrite_location(value: str, prefix: str) -> str:
    if not value:
        return value
    if value.startswith(prefix + "/") or value == prefix:
        return value
    if value.startswith("/"):
        return prefix + value
    parsed = urlparse(value)
    if parsed.scheme and parsed.netloc:
        path = parsed.path or "/"
        if path == prefix or path.startswith(prefix + "/"):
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
    # runJob('/api/screen') 等字串不會經過 fetch(，必須整段改寫
    text = re.sub(
        rf"""(['"])(?!{re.escape(prefix)}/)(/api/)""",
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
        if rest.startswith("/tw") or rest.startswith("/us"):
            return origin + rest
        return origin + prefix + rest

    text = re.sub(r"https://(?:us\.)?stock-coffee\.com(/[^\"'\s<]*)?", abs_market, text)

    shim = (
        "<script>(function(){var P=" + repr(prefix) + ";"
        "function fix(u){if(typeof u!=='string')return u;"
        "if(u.charAt(0)==='/'&&u!==P&&u.indexOf(P+'/')!==0)return P+u;return u;}"
        "var _f=window.fetch;window.fetch=function(i,n){"
        "if(typeof i==='string')i=fix(i);"
        "return _f.call(this,i,n);};"
        "var ps=history.pushState.bind(history),rs=history.replaceState.bind(history);"
        "history.pushState=function(s,t,u){return ps(s,t,u==null?u:fix(u));};"
        "history.replaceState=function(s,t,u){return rs(s,t,u==null?u:fix(u));};"
        "})();</script>\n"
    )
    inject = shim + extra_head
    if inject and re.search(r"<head", text, re.I):
        text = re.sub(r"(<head[^>]*>)", r"\1" + inject, text, count=1, flags=re.I)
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
        hdrs = []
        for key, value in headers:
            low = key.lower()
            if low == "location":
                value = _rewrite_location(value, self.prefix)
            elif low == "content-type":
                ctype = value
            elif low == "content-length":
                continue
            hdrs.append((key, value))

        low_type = ctype.lower()
        if any(kind in low_type for kind in ("text/html", "text/javascript", "application/javascript", "text/xml", "application/xml", "text/css")):
            extra = self.extra_head if "html" in low_type else ""
            body = _rewrite_body(body, self.prefix, self.public_origin, extra)

        hdrs.append(("Content-Length", str(len(body))))
        start_response(status, hdrs, exc_info)
        return [body]
