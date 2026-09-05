from prefix import ApiMarketFallback, PrefixMiddleware, _rewrite_body, _rewrite_location


def test_location_and_html_prefix():
    assert _rewrite_location("/screener", "/tw") == "/tw/screener"
    assert _rewrite_location("/tw/screener", "/tw") == "/tw/screener"
    html = b'<a href="/screener">x</a><a href="/tw/screener">y</a>'
    out = _rewrite_body(html, "/tw", "https://stock-coffee.com", "").decode()
    assert 'href="/tw/screener"' in out
    assert 'href="/tw/tw/screener"' not in out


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
    assert "href='/us/api/screen'" in text or 'href="/us/api/screen"' in text
