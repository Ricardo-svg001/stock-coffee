"""手機下方快捷列：對應美股四個入口。"""
import os
import re
import sys
import types
import unittest

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


class MobileBottomNavTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = app.app.test_client()

    def test_home_has_four_app_tabs_mapped_to_us_routes(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('class="app-tabs"', html)
        self.assertIn('data-tab="market" href="/"', html)
        self.assertIn('data-tab="screen" href="/screener"', html)
        self.assertIn('data-tab="search" href="/search"', html)
        self.assertIn('id="appMoreBtn"', html)
        self.assertIn("今天", html)
        self.assertIn("選股", html)
        self.assertIn("教學", html)
        self.assertIn("強勢股篩選", html)
        self.assertNotIn("找強勢股", html)
        self.assertIn("飆股結構", html)
        self.assertIn("更多", html)
        self.assertRegex(
            html,
            r"@media\(max-width:760px\)\{[^}]*\.app-tabs \{[^}]*display:grid",
        )
        self.assertNotIn("#menuBtn { display:none; }", html)
        self.assertIn("#menuBtn{\n      display:flex!important", html)
        self.assertIn('el.dataset.tab === activeTab', html)

    def test_home_tab_uses_us_path_when_site_url_is_prefixed(self):
        old = app.SITE_URL
        app.SITE_URL = "https://stock-coffee.com/us"
        try:
            html = self.client.get("/").get_data(as_text=True)
            self.assertIn('data-tab="market" href="/us/"', html)
            self.assertIn('data-page="home" href="/us/"', html)
            self.assertIn('href="/us/?share=1"', html)
            self.assertNotIn('data-page="home" href="/"', html)
            self.assertIn('data-tab="screen" href="/us/screener"', html)
            self.assertIn('href="/us/articles"', html)
            self.assertIn('href="/us/industries"', html)
            self.assertNotIn('href="/us/comparison"', html)
            self.assertIn('href="/us/privacy"', html)
            self.assertIn('href="/tw/"', html)
            self.assertNotIn('href="/screener"', html)
            self.assertNotIn('href="/tw/screener"', html)
        finally:
            app.SITE_URL = old

    def test_sw_and_privacy_use_us_paths_when_site_url_is_prefixed(self):
        old = app.SITE_URL
        app.SITE_URL = "https://stock-coffee.com/us"
        try:
            js = self.client.get("/sw.js").get_data(as_text=True)
            # 到價推播已下架：sw 只負責取消舊訂閱，不再開提醒頁或顯示通知。
            self.assertNotIn("alerts", js)
            self.assertNotIn("showNotification", js)
            self.assertIn("unsubscribe", js)
            resp = self.client.get("/sw.js")
            self.assertEqual(resp.headers.get("Service-Worker-Allowed"), "/us/")
            html = self.client.get("/privacy").get_data(as_text=True)
            self.assertIn("https://stock-coffee.com/us/privacy", html)
            self.assertNotIn("us.stock-coffee.com/privacy", html)
            self.assertIn('href="/us/"', html)
        finally:
            app.SITE_URL = old

    def test_screener_marks_screen_tab_active(self):
        html = self.client.get("/screener").get_data(as_text=True)
        self.assertIn('const START_PAGE = "p1"', html)
        self.assertIn('START_PAGE === "p1" || START_PAGE === "pind"', html)
        self.assertIn("嚴格多頭（10&gt;20&gt;50&gt;150）", html)
        self.assertNotIn("5MA＞10MA＞月線＞季線", html)
        self.assertNotIn("上市與上櫃普通股", html)

    def test_structure_page_marks_picks_tab_active(self):
        html = self.client.get("/breakout-structure").get_data(as_text=True)
        self.assertIn('const START_PAGE = "pstructure"', html)
        self.assertIn('START_PAGE === "pstructure" || START_PAGE === "p3"', html)

    def test_sidebar_puts_language_toggle_in_former_support_slot(self):
        html = self.client.get("/").get_data(as_text=True)
        start = html.index('<nav id="sidebar">')
        sidebar = html[start:html.index('</nav>', start)]
        self.assertIn('id="menuLangBtn"', sidebar)
        self.assertIn('class="navitem menu-action nav-lang"', sidebar)
        self.assertIn("中文 / English", sidebar)
        self.assertIn("function toggleLang()", html)
        self.assertEqual(sidebar.count('id="menuLangBtn"'), 1)
        self.assertNotIn("nav-support", sidebar)
        self.assertNotIn("支持本站", sidebar)
        self.assertLess(sidebar.index('id="menuLangBtn"'), sidebar.index("選股"))
        self.assertLess(sidebar.index('id="menuLangBtn"'), sidebar.index("更多"))


if __name__ == "__main__":
    unittest.main()
