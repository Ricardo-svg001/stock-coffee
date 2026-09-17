"""Production bootstrap for the optional Stock Coffee account layer.

The original ``app:app`` remains untouched.  This module imports it, attaches
Firebase-backed APIs to the Taiwan Flask child app, then wraps the final WSGI
application to add the Taiwan-only cloud-sync client to its HTML responses.
"""
from __future__ import annotations

import gzip
import re
import sys

import app as base
from member_system import attach_member_api
from firebase_auth_proxy import attach_firebase_auth_proxy

attach_firebase_auth_proxy(base.gateway)


_tw_module = sys.modules.get("stockcoffee_tw")
if _tw_module is None or not hasattr(_tw_module, "app"):
    raise RuntimeError("Taiwan market app is not loaded")

attach_member_api(_tw_module.app, market="tw", market_module=_tw_module)


class MemberClientInjector:
    """Add the Taiwan cloud-sync clients after prefix rewriting/compression.

    The Taiwan app currently returns a large, server-rendered HTML document and
    may gzip it before the gateway sees it.  Wrapping the final WSGI app keeps
    member code isolated from that file and makes this feature easy to roll
    back by switching Gunicorn back to ``app:app``.
    """

    # Keep an explicit version on the member clients.  These scripts changed
    # from a legacy floating account control to menu-only status rendering;
    # a cache-busting query prevents desktop/PWA caches from continuing to run
    # the old floating UI after a deployment.
    SCRIPTS = (
        b'<script type="module" src="/static/account.js?v=20260917-menu-status-2"></script>'
        b'<script type="module" src="/static/account-alerts.js?v=20260917-menu-status-2"></script>'
    )

    def __init__(self, wrapped):
        self.wrapped = wrapped

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO") or ""
        if not (path == "/tw" or path.startswith("/tw/")):
            return self.wrapped(environ, start_response)

        captured = []
        streamed = []

        def capture_start(status, headers, exc_info=None):
            captured[:] = [status, list(headers), exc_info]
            return streamed.append

        app_iter = self.wrapped(environ, capture_start)
        try:
            body = b"".join(streamed) + b"".join(app_iter)
        finally:
            close = getattr(app_iter, "close", None)
            if close:
                close()

        status, headers, exc_info = captured or ["200 OK", [], None]
        content_type = ""
        content_encoding = ""
        cleaned = []
        for key, value in headers:
            low = key.lower()
            if low == "content-type":
                content_type = value
            elif low == "content-encoding":
                content_encoding = value
            elif low == "content-length":
                continue
            cleaned.append((key, value))

        is_html = "text/html" in content_type.lower()
        status_code = int(status.split(" ", 1)[0]) if status else 200
        if is_html and status_code < 500:
            zipped = "gzip" in content_encoding.lower()
            plain = body
            decompressed = True
            if zipped:
                try:
                    plain = gzip.decompress(body)
                except Exception:
                    decompressed = False

            if decompressed and self.SCRIPTS not in plain:
                if re.search(br"</head\s*>", plain, flags=re.I):
                    plain = re.sub(
                        br"</head\s*>", self.SCRIPTS + b"</head>",
                        plain, count=1, flags=re.I,
                    )
                elif re.search(br"</body\s*>", plain, flags=re.I):
                    plain = re.sub(
                        br"</body\s*>", self.SCRIPTS + b"</body>",
                        plain, count=1, flags=re.I,
                    )
                body = gzip.compress(plain, 6) if zipped else plain

        cleaned.append(("Content-Length", str(len(body))))
        start_response(status, cleaned, exc_info)
        return [body]


app = MemberClientInjector(base.app)