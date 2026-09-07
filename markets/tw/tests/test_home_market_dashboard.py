import os
import sys
import tempfile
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


class HomeMarketDashboardTest(unittest.TestCase):
    def setUp(self):
        self.old_cache_dir = app.CACHE_DIR
        self.tmp = tempfile.TemporaryDirectory()
        app.CACHE_DIR = self.tmp.name

    def tearDown(self):
        app.CACHE_DIR = self.old_cache_dir
        self.tmp.cleanup()

    def test_quartiles_use_linear_interpolation(self):
        self.assertEqual(app._return_quartiles([1, 2, 3, 4]), (1.75, 3.25))
        self.assertEqual(app._return_quartiles([]), (None, None))

    def test_dashboard_shows_quartiles_only_when_cached(self):
        app._save_cache("breadth_ma_v3.json", {
            "recent_returns": {"as_of": "2026-09-01", "rows": [
                {"days": 20, "base": 4, "winners": 2, "win_pct": 50,
                 "median_return": 2.5, "q1_return": -1.25, "q3_return": 6.75},
                {"days": 60, "base": 4, "winners": 3, "win_pct": 75,
                 "median_return": 8.5},
            ]},
        })
        html = app._home_market_dashboard_html()
        self.assertIn("報酬四分位區間", html)
        for quartile in ("Q1", "Q2", "Q3", "Q4"):
            self.assertIn(quartile, html)
        for boundary in ("≤ -1.25%", "-1.25%～+2.50%", "+2.50%～+6.75%", "≥ +6.75%"):
            self.assertIn(boundary, html)
        self.assertEqual(html.count("market-return-quartiles"), 1)
        self.assertIn("market-return-grid", html)
        self.assertIn("market-breadth-card", html)
        for label in ("3個月", "6個月", "1年", "3年"):
            self.assertIn(label, html)

    def test_midnight_jazz_keeps_market_review_on_one_deep_green_background(self):
        selectors = (
            'html[data-theme="c"] #home .market-return-card,\n'
            '  html[data-theme="c"] #home .market-return-quartiles,\n'
            '  html[data-theme="c"] #home .market-return-quartile,\n'
            '  html[data-theme="c"] #home .breadth-row'
        )
        self.assertIn(selectors, app.PAGE)
        self.assertIn("background:var(--foam);", app.PAGE[app.PAGE.index(selectors):])
        self.assertIn("深綠・黃銅・夜間風格", app.PAGE)

    def test_midnight_jazz_strong_stock_count_uses_mint_like_us_home(self):
        """日間 .hs-n 是深綠；午夜爵士必須另設高對比色，對照美股 #8fc5a5。"""
        self.assertIn(".hs-n{font-size:38px;color:#24362C}", app.PAGE)
        self.assertIn('html[data-theme="c"] #home .hs-n{color:#8fc5a5}', app.PAGE)
        self.assertIn('html[data-theme="c"] #home .hs-unit{color:#f5ead7}', app.PAGE)


if __name__ == "__main__":
    unittest.main()
