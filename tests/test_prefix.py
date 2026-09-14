from prefix import (
    ApiMarketFallback, HostRedirect, PrefixMiddleware,
    _rewrite_body, _rewrite_location,
    pwa_market, pwa_root_target,
)


def test_location_and_html_prefix():
    assert _rewrite_location("/screener", "/tw") == "/tw/screener"
    assert _rewrite_location("/tw/screener", "/tw") == "/tw/screener"
    html = b'<a href="/screener">x</a><a href="/tw/screener">y</a>'
    out = _rewrite_body(html, "/tw", "https://stock-coffee.com", "").decode()
    assert 'href="/tw/screener"' in out
    assert 'href="/tw/tw/screener"' not in out


def test_home_slash_becomes_market_cafe_root():
    html = (
        b'<a class="navitem" data-page="home" href="/">home</a>'
        b'<a href="/?share=1">share</a>'
        b'<a class="app-tab" data-tab="market" href="/">tab</a>'
    )
    out = _rewrite_body(html, "/tw", "https://stock-coffee.com", "").decode()
    assert 'href="/tw/"' in out
    assert 'href="/tw/?share=1"' in out
    assert 'data-page="home" href="/"' not in out
    assert 'data-tab="market" href="/"' not in out


def test_sibling_market_href_is_not_double_prefixed():
    html = b'<a href="/tw/">tw</a><a href="/us/">us</a>'
    out = _rewrite_body(html, "/us", "https://stock-coffee.com", "").decode()
    assert 'href="/tw/"' in out
    assert 'href="/us/"' in out
    assert "/us/tw/" not in out
    assert "/us/us/" not in out
    assert _rewrite_location("/", "/tw") == "/tw/"
    assert _rewrite_location("/us/", "/tw") == "/us/"


def test_manifest_json_start_url_is_prefixed():
    body = b'{"start_url": "/", "id": "/", "scope": "/", "url": "/screener"}'
    out = _rewrite_body(body, "/tw", "https://stock-coffee.com", "").decode()
    assert '"start_url": "/tw/"' in out
    assert '"id": "/tw/"' in out
    assert '"scope": "/tw/"' in out
    assert '"url": "/tw/screener"' in out
    assert '"start_url": "/"' not in out


def test_open_window_home_is_prefixed():
    js = b"clients.openWindow('/');"
    out = _rewrite_body(js, "/us", "https://stock-coffee.com", "").decode()
    assert "openWindow('/us/')" in out
    assert "openWindow('/')" not in out


def test_open_window_and_sw_icon_are_prefixed():
    js = (
        b"clients.openWindow('/alerts');"
        b"showNotification('x', {icon: '/icon.png', badge: '/icon.png'});"
    )
    out = _rewrite_body(js, "/us", "https://stock-coffee.com", "").decode()
    assert "openWindow('/us/alerts')" in out
    assert "icon: '/us/icon.png'" in out
    assert "badge: '/us/icon.png'" in out
    assert "openWindow('/alerts')" not in out
    assert "icon: '/icon.png'" not in out


def test_absolute_twr_is_not_treated_as_taiwan_root():
    html = (
        b'<a href="https://stock-coffee.com/twr">twr</a>'
        b'<a href="https://stock-coffee.com/tw/">tw cafe</a>'
        b'<a href="https://us.stock-coffee.com/screener">screen</a>'
    )
    out = _rewrite_body(html, "/us", "https://stock-coffee.com", "").decode()
    assert "https://stock-coffee.com/us/twr" in out
    assert "https://stock-coffee.com/tw/" in out
    assert "https://stock-coffee.com/us/screener" in out
    assert "https://stock-coffee.com/us/tw/" not in out
    assert "https://stock-coffee.com/twr\"" not in out


def test_gzip_html_is_rewritten_and_sibling_tw_stays():
    import gzip

    class GzipDummy:
        def __call__(self, environ, start_response):
            raw = (
                b"<html><head></head><body>"
                b"<a href='/screener'>screen</a>"
                b"<a href='/articles'>arts</a>"
                b"<a href='/comparison'>cmp</a>"
                b"<a href='/industries'>ind</a>"
                b"<a href='/privacy'>priv</a>"
                b"<a href='/tw/'>tw cafe</a>"
                b"<a href='/twr'>twr</a>"
                b"</body></html>"
            )
            packed = gzip.compress(raw)
            start_response("200 OK", [
                ("Content-Type", "text/html; charset=utf-8"),
                ("Content-Encoding", "gzip"),
                ("Content-Length", str(len(packed))),
            ])
            return [packed]

    wrapped = PrefixMiddleware(GzipDummy(), "/us", "https://stock-coffee.com")
    captured = {}

    def start(status, headers, exc_info=None):
        captured["status"] = status
        captured["headers"] = headers
        return lambda c: None

    body = b"".join(wrapped({"PATH_INFO": "/", "REQUEST_METHOD": "GET"}, start))
    encoding = " ".join(
        v for k, v in captured["headers"] if k.lower() == "content-encoding"
    )
    assert "gzip" in encoding.lower()
    text = gzip.decompress(body).decode()
    assert "href='/us/screener'" in text or 'href="/us/screener"' in text
    assert "href='/us/articles'" in text or 'href="/us/articles"' in text
    assert "href='/us/comparison'" in text or 'href="/us/comparison"' in text
    assert "href='/us/industries'" in text or 'href="/us/industries"' in text
    assert "href='/us/privacy'" in text or 'href="/us/privacy"' in text
    assert "href='/us/twr'" in text or 'href="/us/twr"' in text
    assert "href='/tw/'" in text or 'href="/tw/"' in text
    assert "href='/screener'" not in text and 'href="/screener"' not in text
    assert 'href="/tw/screener"' not in text
    assert "/us/tw/" not in text
    assert "var P='/us'" in text or 'var P="/us"' in text


class Dummy:
    def __init__(self):
        self.status = "200 OK"
        self.headers = [("Content-Type", "text/html; charset=utf-8")]
        self.body = b"<html><head></head><body><a href='/api/screen'>ok</a></body></html>"

    def __call__(self, environ, start_response):
        start_response(self.status, self.headers)
        return [self.body]


def test_runjob_api_string_is_prefixed():
    html = b"<html><head></head><script>runJob('/api/screen', {})</script>"
    out = _rewrite_body(html, "/tw", "https://stock-coffee.com", "").decode()
    assert "runJob('/tw/api/screen'" in out
    assert "runJob('/api/screen'" not in out


def test_api_token_probe_string_is_not_rewritten():
    """Bare '/api/' probes must stay bare so fetch wrappers still match.

    Historically the blanket /api/ rewriter turned
    ``url.indexOf('/api/')`` into ``url.indexOf('/tw/api/')``. Template-literal
    calls like ``fetch(`/api/breakout-structure?...`)`` then skipped the
    X-App-Token header and the structure screen showed 401 →「暫時無法使用」.
    """
    html = (
        b"<html><head></head><script>"
        b"const isApi = typeof url === 'string' && url.indexOf('/api/') !== -1;"
        b"const also = /\\/api\\//.test(url);"
        b"fetch(`/api/breakout-structure?period=${p}`);"
        b"runJob('/api/screen', {});"
        b"</script>"
    )
    out = _rewrite_body(html, "/tw", "https://stock-coffee.com", "").decode()
    assert "indexOf('/api/')" in out
    assert "indexOf('/tw/api/')" not in out
    assert "fetch(`/tw/api/breakout-structure?period=${p}`)" in out
    assert "fetch(`/api/breakout-structure?period=${p}`)" not in out
    assert "runJob('/tw/api/screen'" in out


def test_escaped_js_href_stock_links_are_prefixed():
    """US screener rows concatenate href=\\\"/stock?symbol= inside <script>."""
    html = (
        b"<html><head></head><script>"
        b'rows = "<a href=\\"/stock?symbol=" + encodeURIComponent(s.symbol) + "\\">";'
        b'also = `<a href="/stock?symbol=${s.symbol}">`;'
        b'keep = "<a href=\\"/us/stock?symbol=AAPL\\">";'
        b"</script>"
    )
    out = _rewrite_body(html, "/us", "https://stock-coffee.com", "").decode()
    assert 'href=\\"/us/stock?symbol=" + encodeURIComponent' in out
    assert 'href=\\"/stock?symbol=" + encodeURIComponent' not in out
    assert 'href="/us/stock?symbol=${s.symbol}"' in out
    assert 'href=\\"/us/stock?symbol=AAPL\\"' in out
    assert 'href=\\"/us/us/stock' not in out


def test_backtick_fetch_root_paths_are_prefixed():
    html = b"<html><head></head><script>fetch(`/screener`);fetch('/pullback');</script>"
    out = _rewrite_body(html, "/us", "https://stock-coffee.com", "").decode()
    assert "fetch(`/us/screener`)" in out
    assert "fetch('/us/pullback')" in out
    assert "fetch(`/screener`)" not in out


def test_api_fallback_uses_referer():
    seen = {}

    def inner(environ, start_response):
        seen["path"] = environ["PATH_INFO"]
        start_response("401 UNAUTHORIZED", [("Content-Type", "application/json")])
        return [b'{"error":"invalid app token"}']

    wrapped = ApiMarketFallback(inner)
    captured = {}

    def start(status, headers, exc_info=None):
        captured["status"] = status
        return lambda c: None

    body = b"".join(wrapped({
        "PATH_INFO": "/api/screen",
        "REQUEST_METHOD": "POST",
        "HTTP_REFERER": "https://stock-coffee-jinghimself.zeabur.app/tw/screener",
    }, start))
    assert seen["path"] == "/tw/api/screen"
    assert b"invalid app token" in body


def test_middleware_injects_shim():
    wrapped = PrefixMiddleware(Dummy(), "/us", "https://stock-coffee.com")
    captured = {}

    def start(status, headers, exc_info=None):
        captured["status"] = status
        captured["headers"] = headers
        return lambda c: None

    body = b"".join(wrapped({"PATH_INFO": "", "REQUEST_METHOD": "GET"}, start))
    text = body.decode()
    assert captured["status"] == "200 OK"
    assert "var P='/us'" in text or 'var P="/us"' in text
    assert "closest('a')" in text
    assert "addEventListener('click'" in text
    assert "href='/us/api/screen'" in text or 'href="/us/api/screen"' in text
    # Cream must paint before the path shim, or the WebView stays white.
    assert 'style="background:#F1EAD9"' in text
    assert text.index("background:#F1EAD9") < text.index("var P='/us'") or \
           text.index("background:#F1EAD9") < text.index('var P="/us"')
    cookie = " ".join(
        v for k, v in captured["headers"] if k.lower() == "set-cookie"
    )
    assert "sc_market=us" in cookie


def _host_client(host, path="/", query=""):
    inner_calls = []

    def inner(environ, start_response):
        inner_calls.append(environ.get("PATH_INFO"))
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [b"ok"]

    wrapped = HostRedirect(inner, "https://stock-coffee.com")
    captured = {}

    def start(status, headers, exc_info=None):
        captured["status"] = status
        captured["headers"] = dict(headers)
        return lambda c: None

    body = b"".join(wrapped({
        "PATH_INFO": path,
        "QUERY_STRING": query,
        "REQUEST_METHOD": "GET",
        "HTTP_HOST": host,
    }, start))
    return captured, body, inner_calls


def test_us_host_redirects_to_merged_us_path():
    captured, body, inner = _host_client("us.stock-coffee.com", "/")
    assert captured["status"].startswith("301")
    assert captured["headers"]["Location"] == "https://stock-coffee.com/us/"
    assert inner == []
    assert body == b""

    captured, _, _ = _host_client("us.stock-coffee.com", "/screener", "lang=en")
    assert captured["headers"]["Location"] == (
        "https://stock-coffee.com/us/screener?lang=en")

    captured, _, _ = _host_client("www.us.stock-coffee.com", "/us/privacy")
    assert captured["headers"]["Location"] == "https://stock-coffee.com/us/privacy"


def test_www_host_redirects_to_apex():
    captured, _, inner = _host_client("www.stock-coffee.com", "/tw/")
    assert captured["status"].startswith("301")
    assert captured["headers"]["Location"] == "https://stock-coffee.com/tw/"
    assert inner == []


def test_pwa_market_from_referer_and_cookie():
    assert pwa_market("https://stock-coffee.com/us/", "") == "us"
    assert pwa_market("https://stock-coffee.com/us/screener", "") == "us"
    assert pwa_market("/us/screener", "") == "us"
    assert pwa_market("/tw/screener", "") == "tw"
    assert pwa_market("", "us") == "us"
    assert pwa_market("", "") == "tw"
    assert pwa_market("https://stock-coffee.com/us/", "tw") == "us"


def test_pwa_root_target():
    assert pwa_root_target("manifest.json", "us") == "/us/manifest.json"
    assert pwa_root_target("sw.js", "us") == "/us/sw.js"
    assert pwa_root_target("icon.png", "us") == "/us/icon.png"
    assert pwa_root_target("apple-touch-icon.png", "us") == "/us/icon.png"
    assert pwa_root_target("apple-touch-icon-precomposed.png", "us") == "/us/icon.png"
    assert pwa_root_target("icon-192.png", "us") == "/us/icon.png"
    assert pwa_root_target("icon-512.png", "us") == "/us/icon.png"
    assert pwa_root_target("manifest.json", "tw") == "/tw/manifest.json"
    assert pwa_root_target("apple-touch-icon.png", "tw") == "/tw/apple-touch-icon.png"
    assert pwa_root_target("icon-192.png", "tw") == "/tw/icon-192.png"


def test_middleware_skips_market_cookie_on_json():
    class JsonDummy:
        def __init__(self):
            self.status = "200 OK"
            self.headers = [("Content-Type", "application/json")]
            self.body = b'{"ok":true}'

        def __call__(self, environ, start_response):
            start_response(self.status, self.headers)
            return [self.body]

    wrapped = PrefixMiddleware(JsonDummy(), "/us", "https://stock-coffee.com")
    captured = {}

    def start(status, headers, exc_info=None):
        captured["headers"] = headers
        return lambda c: None

    b"".join(wrapped({"PATH_INFO": "/api/screen", "REQUEST_METHOD": "GET"}, start))
    cookie = " ".join(
        v for k, v in captured["headers"] if k.lower() == "set-cookie"
    )
    assert "sc_market=" not in cookie


def test_preview_and_apex_hosts_are_not_redirected():
    captured, body, inner = _host_client("stock-coffee.com", "/")
    assert captured["status"].startswith("200")
    assert inner == ["/"]
    assert body == b"ok"

    captured, _, inner = _host_client(
        "stock-coffee-jinghimself.zeabur.app", "/tw/")
    assert captured["status"].startswith("200")
    assert inner == ["/tw/"]
