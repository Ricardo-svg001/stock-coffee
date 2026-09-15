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
    def _render_share(self, with_moments=False):
        r20 = {"days": 20, "base": 300, "winners": 198,
               "win_pct": 66.0, "median_return": 3.93}
        r60 = {"days": 60, "base": 300, "winners": 190,
               "win_pct": 63.3, "median_return": 4.70}
        if with_moments:
            r20.update({"std_return": 11.55, "iqr_return": 9.75,
                        "kurt_return": 20.44, "skew_return": -2.36,
                        "mean_return": 2.10})
            r60.update({"std_return": 21.56, "iqr_return": 23.97,
                        "kurt_return": 2.00, "skew_return": 0.28})
        breadth = {
            "date": "2026-09-04",
            "recent_returns": {
                "as_of": "2026-09-04",
                "rows": [r20, r60],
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
            return breadth if name == "breadth_ma_v3.json" else screen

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

    def test_missing_moments_omit_shape_copy(self):
        html = self._render_share()
        self.assertNotIn("報酬分布", html)
        self.assertNotIn("近20日報酬形狀", html)
        self.assertNotIn("Return shape", html)

    def test_live_homepage_numbers_make_a_short_essay(self):
        r20 = {"days": 20, "std_return": 11.55, "iqr_return": 9.75,
               "kurt_return": 20.44, "skew_return": -2.36,
               "median_return": -1.12, "mean_return": -2.40}
        r60 = {"days": 60, "std_return": 21.56, "iqr_return": 23.97,
               "kurt_return": 2.00, "skew_return": 0.28}
        self.assertEqual(app._kurt_reading(20.44)[0], "極高")
        self.assertEqual(app._kurt_reading(2.00)[0], "偏高")
        short_zh, short_en = app._return_shape_short(r20, 20)
        full_zh, _full_en = app._return_shape_full(r20, 20)
        self.assertIn("σ 11.55%", short_zh)
        self.assertIn("IQR 9.75%", short_zh)
        self.assertIn("峰度 +20.44（極高）", short_zh)
        self.assertIn("偏態 -2.36（明顯偏暴跌）", short_zh)
        self.assertIn("極端行情非常突出", short_zh)
        self.assertIn("這些極端比較偏向大跌而不是大漲", short_zh)
        self.assertIn("Clearly downside-skewed", short_en)
        self.assertIn("左尾一旦出現，會把畫面拉開", full_zh)
        self.assertIn("平均被左尾往下拉", full_zh)
        self.assertIn("不是預測", full_zh)
        copy = app._daily_menu_shape_copy(r20, r60)
        self.assertIn("【報酬分布】", copy["section_zh"])
        self.assertIn("近60日：σ 21.56%、IQR 23.97%", copy["section_zh"])
        self.assertIn("偏態 +0.28（大致對稱）", copy["section_zh"])
        self.assertEqual(app._daily_menu_shape_copy({}, {})["short_zh"], "")

    def test_share_templates_include_shape_essay(self):
        html = self._render_share(with_moments=True)
        self.assertIn("近20日報酬形狀：σ 11.55%", html)
        self.assertIn("峰度 +20.44（極高）", html)
        self.assertIn("【報酬分布】", html)
        self.assertIn("近60日：σ 21.56%", html)
        self.assertIn("20-session return shape: σ 11.55%", html)
        self.assertIn("【Return shape】", html)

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
