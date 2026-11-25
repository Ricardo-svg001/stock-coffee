import os
import re
import sys
import types
import unittest
from unittest import mock

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


class DailyMenuShareTests(unittest.TestCase):
    def _render_share(self):
        breadth = {
            "date": "2026-09-04",
            "recent_returns": {
                "as_of": "2026-09-04",
                "rows": [
                    {"days": 20, "base": 300, "winners": 198,
                     "win_pct": 66.0, "median_return": 3.93},
                    {"days": 60, "base": 300, "winners": 190,
                     "win_pct": 63.3, "median_return": 4.70},
                ],
            },
            "rows": [
                {"period": 60, "pct": 56.7},
                {"period": 120, "pct": 73.2},
                {"period": 240, "pct": 81.0},
            ],
        }
        screen = {
            "date": "2026-09-04", "params_key": app.HOME_SCREEN_KEY,
            "n": 74,
            "top": [{"name": "台積電"}, {"name": "聯發科"}, {"name": "富邦金"}],
            "result": {"results": [
                {"industry": "半導體"}, {"industry": "半導體"},
                {"industry": "金融"},
            ]},
        }

        def fake_cache(name, _max_age):
            if name in (app.TOP300_STATS_CACHE, "breadth_ma_v3.json"):
                return breadth
            if name == app._all_market_breadth.CACHE:
                return dict(as_of="2026-09-04", universe=1900, rows=breadth["rows"])
            return screen

        with mock.patch.object(app, "_load_cache", side_effect=fake_cache), \
                mock.patch.object(app, "_home_screen_target_date",
                                  return_value="2026-09-04"):
            return app._home_daily_menu_share_html()

    def test_homepage_button_and_both_templates_are_rendered(self):
        html = self._render_share()
        self.assertIn('id="homeDailyShareBtn"', html)
        self.assertIn("每日「今日菜單」文案", html)
        self.assertIn("Daily “Today’s Menu” copy", html)
        self.assertIn("☕ 台股咖啡館・今日菜單（9/4）", html)
        self.assertIn("Taiwan Stock Coffee · Today’s Menu (9/4)", html)
        self.assertIn("20日：上漲 66.0%、中位報酬 +3.93%", html)
        self.assertIn("20 sessions: advancers 66.0%, median return +3.93%", html)
        self.assertIn("結果：74檔", html)
        self.assertIn("Result: 74 stocks", html)
        self.assertIn("前幾名：台積電、聯發科、富邦金", html)
        self.assertIn("Leaders: 台積電, 聯發科, 富邦金", html)
        self.assertIn("產業較集中：半導體", html)
        self.assertIn("Sector concentration: 半導體", html)
        self.assertIn('data-template-1-en="', html)
        self.assertIn("refreshDailyMenuShareLang", html)

    def test_javascript_reads_numbered_data_attributes_without_blank_output(self):
        html = self._render_share()
        self.assertIn("root.getAttribute(en?'data-template-1-en':'data-template-1')", html)
        self.assertIn("root.getAttribute(en?'data-template-2-en':'data-template-2')", html)
        self.assertNotIn("root.dataset.template1", html)
        self.assertNotIn("root.dataset.template2", html)
        textarea = re.search(
            r'<textarea[^>]+id="dailyMenuText"[^>]*>(.*?)</textarea>',
            html, re.S)
        self.assertIsNotNone(textarea)
        self.assertIn("台股咖啡館・今日菜單", textarea.group(1))

    def test_share_urls_use_market_path_when_site_url_is_prefixed(self):
        old = app.SITE_URL
        app.SITE_URL = "https://stock-coffee.com/tw"
        try:
            self.assertEqual(app._market_href("/"), "/tw/")
            html = self._render_share()
            self.assertIn("stock-coffee.com/tw", html)
            self.assertIn("https://stock-coffee.com/tw/", html)
            self.assertNotIn("工具：https://stock-coffee.com<", html)
        finally:
            app.SITE_URL = old

    def test_standalone_share_url_stays_on_apex(self):
        self.assertEqual(app._market_href("/"), "/")
        html = self._render_share()
        self.assertIn("stock-coffee.com", html)

    def test_home_placeholders_point_at_tw_cafe_root(self):
        old = app.SITE_URL
        app.SITE_URL = "https://stock-coffee.com/tw"
        try:
            html = app._apply_market_home_placeholders(
                '<a data-page="home" href="__HOME_HREF__">'
                '<a href="__HOME_HREF__?share=1">')
            self.assertIn('href="/tw/"', html)
            self.assertIn('href="/tw/?share=1"', html)
        finally:
            app.SITE_URL = old


if __name__ == "__main__":
    unittest.main()
