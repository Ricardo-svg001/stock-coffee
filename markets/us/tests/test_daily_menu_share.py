import os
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
        market_counts = {
            "as_of": "2026-09-03",
            "recent_returns": {
                "as_of": "2026-09-03",
                "rows": [
                    {"days": 20, "base": 298, "winners": 169,
                     "win_pct": 56.7, "median_return": 1.15},
                    {"days": 60, "base": 298, "winners": 202,
                     "win_pct": 67.8, "median_return": 6.40},
                ],
            },
        }
        screen = {
            "as_of": "2026-09-03", "n": 54,
            "top": [{"symbol": "NVDA"}, {"symbol": "MSFT"}, {"symbol": "META"}],
            "sectors": [
                {"name": "Finance", "name_zh": "金融", "n": 14},
                {"name": "Energy", "name_zh": "能源", "n": 12},
            ],
        }
        breadth = {
            "date": "2026-09-03",
            "rows": [
                {"period": 50, "pct": 60.7},
                {"period": 100, "pct": 68.8},
                {"period": 150, "pct": 73.5},
            ],
        }

        def fake_cache(name, _max_age):
            return market_counts if name == app.MARKET_COUNT_CACHE else screen

        with mock.patch.object(app, "_load_cache", side_effect=fake_cache), \
                mock.patch.object(app, "get_ma_breadth_snapshot",
                                  return_value=breadth), \
                mock.patch.object(app, "_home_screen_target_date",
                                  return_value="2026-09-03"):
            return app._home_daily_menu_share_html()

    def test_homepage_button_and_both_templates_are_rendered(self):
        html = self._render_share()
        self.assertIn('id="homeDailyShareBtn"', html)
        self.assertIn("每日「今日菜單」文案", html)
        self.assertIn("Daily “Today’s Menu” copy", html)
        self.assertIn("☕ 美股咖啡館・今日菜單（9/3）", html)
        self.assertIn("US Stock Coffee · Today’s Menu (9/3)", html)
        self.assertIn("20日：上漲 56.7%、中位報酬 +1.15%", html)
        self.assertIn("20 sessions: advancers 56.7%, median return +1.15%", html)
        self.assertIn("結果：54檔", html)
        self.assertIn("Result: 54 stocks", html)
        self.assertIn("前幾名：NVDA、MSFT、META", html)
        self.assertIn("Leaders: NVDA, MSFT, META", html)
        self.assertIn("產業較集中：金融", html)
        self.assertIn("Sector concentration: Finance", html)
        self.assertIn('data-template-1-en="', html)
        self.assertIn('data-template-2-en="', html)
        self.assertIn("refreshDailyMenuShareLang", html)
        self.assertIn('class="q-en"', html)

    def test_javascript_reads_numbered_attributes_without_blank_output(self):
        html = self._render_share()
        self.assertIn("root.getAttribute(en?'data-template-1-en':'data-template-1')", html)
        self.assertIn("root.getAttribute(en?'data-template-2-en':'data-template-2')", html)
        self.assertNotIn("root.dataset.template1", html)
        self.assertNotIn("root.dataset.template2", html)

    def test_share_urls_use_market_path_when_site_url_is_prefixed(self):
        old = app.SITE_URL
        app.SITE_URL = "https://stock-coffee.com/us"
        try:
            self.assertEqual(app._market_href("/"), "/us/")
            html = self._render_share()
            self.assertIn("stock-coffee.com/us", html)
            self.assertIn("https://stock-coffee.com/us/", html)
        finally:
            app.SITE_URL = old

    def test_home_placeholders_point_at_us_cafe_root(self):
        old = app.SITE_URL
        app.SITE_URL = "https://stock-coffee.com/us"
        try:
            html = app._apply_market_home_placeholders(
                '<a data-page="home" href="__HOME_HREF__">'
                '<a href="__HOME_HREF__?share=1">')
            self.assertIn('href="/us/"', html)
            self.assertIn('href="/us/?share=1"', html)
            self.assertNotIn('href="/"', html.replace('href="/us/"', "").replace(
                'href="/us/?share=1"', ""))
        finally:
            app.SITE_URL = old


if __name__ == "__main__":
    unittest.main()
