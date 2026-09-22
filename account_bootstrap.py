"""Production bootstrap for the optional Stock Coffee account layer.

The original ``app:app`` remains untouched. This module imports it, attaches
Firebase-backed APIs to the Taiwan Flask child app, exposes the Firebase auth
proxy, and wraps the final WSGI application to add small production clients to
market HTML responses.
"""
from __future__ import annotations

import gzip
import re
import sys

import app as base
from member_system import attach_member_api
from firebase_auth_proxy import attach_firebase_auth_proxy
from privacy_policy import PRIVACY_PAGE as CURRENT_PRIVACY_PAGE

attach_firebase_auth_proxy(base.gateway)


_tw_module = sys.modules.get("stockcoffee_tw")
if _tw_module is None or not hasattr(_tw_module, "app"):
    raise RuntimeError("Taiwan market app is not loaded")

# The legacy market modules own their /privacy routes. Keep those URLs stable
# while replacing the page body with the current account-aware policy.
_tw_module.PRIVACY_PAGE = CURRENT_PRIVACY_PAGE
_us_module = sys.modules.get("stockcoffee_us")
if _us_module is not None and hasattr(_us_module, "PRIVACY_PAGE"):
    _us_module.PRIVACY_PAGE = CURRENT_PRIVACY_PAGE

attach_member_api(_tw_module.app, market="tw", market_module=_tw_module)
if _us_module is not None and hasattr(_us_module, "app"):
    attach_member_api(_us_module.app, market="us", market_module=_us_module)


class MemberClientInjector:
    """Inject small market clients after prefix rewriting/compression.

    Taiwan keeps the account/cloud-sync clients and receives menu actions for
    signed-in benefits / signed-out return-to-login behavior. Both Taiwan and
    US receive the PR #35 return-shape enhancer. US also receives a lightweight
    member-status client so the sidebar can show the same Firebase session
    without adding a second login entry point on the market page.
    """

    TW_SCRIPTS = (
        b'<script type="module" src="/static/account.js?v=20260917-menu-status-2"></script>'
        b'<script type="module" src="/static/account-alerts.js?v=20260917-menu-status-2"></script>'
        b'<script type="module" src="/static/account-tw-menu-actions.js?v=20260917-tw-menu-actions-1"></script>'
    )
    US_SCRIPTS = (
        b'<script type="module" src="/static/account-us-menu.js?v=20260917-us-menu-1"></script>'
    )
    MARKET_SCRIPTS = (
        b'<script defer src="/static/daily-menu-shape.js?v=20260917-pr35-port1"></script>'
    )

    def __init__(self, wrapped):
        self.wrapped = wrapped

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO") or ""
        is_tw = path == "/tw" or path.startswith("/tw/")
        is_us = path == "/us" or path.startswith("/us/")
        if not (is_tw or is_us):
            return self.wrapped(environ, start_response)

        market_specific = self.TW_SCRIPTS if is_tw else self.US_SCRIPTS
        scripts = self.MARKET_SCRIPTS + market_specific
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

            if decompressed and scripts not in plain:
                if re.search(br"</head\s*>", plain, flags=re.I):
                    plain = re.sub(
                        br"</head\s*>", scripts + b"</head>",
                        plain, count=1, flags=re.I,
                    )
                elif re.search(br"</body\s*>", plain, flags=re.I):
                    plain = re.sub(
                        br"</body\s*>", scripts + b"</body>",
                        plain, count=1, flags=re.I,
                    )
                body = gzip.compress(plain, 6) if zipped else plain

        cleaned.append(("Content-Length", str(len(body))))
        start_response(status, cleaned, exc_info)
        return [body]


app = MemberClientInjector(base.app)