import os
import pathlib
import sys
import types
import unittest

import pandas as pd

TW_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(TW_ROOT) not in sys.path:
    sys.path.insert(0, str(TW_ROOT))

os.environ.setdefault("CACHE_DIR", "/tmp/stock-coffee-stock-chart-test")
os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


class StockChartWindowTests(unittest.TestCase):
    def test_chart_rows_keep_about_one_year(self):
        idx = pd.bdate_range("2025-01-02", periods=260)
        series = pd.Series([100 + i * 0.1 for i in range(260)], index=idx)
        rows = app._stock_chart_rows(series)
        self.assertEqual(len(rows), 260)
        self.assertEqual(rows[0][0], idx[0].strftime("%Y-%m-%d"))
        self.assertEqual(rows[-1][0], idx[-1].strftime("%Y-%m-%d"))
        self.assertEqual(rows[-1][1], round(100 + 259 * 0.1, 2))

    def test_window_return_uses_first_and_last_close(self):
        rows = [["2025-01-02", 100], ["2025-06-02", 110], ["2026-01-02", 125]]
        self.assertEqual(app._stock_window_return(rows), 25.0)
        self.assertEqual(app._stock_window_return(rows[-2:]), 13.64)
        self.assertIsNone(app._stock_window_return(rows[:1]))
        self.assertIsNone(app._stock_window_return([["2025-01-02", 0], ["2025-06-02", 10]]))

    def test_stock_page_wires_hover_period_toggle_and_cumulative_return(self):
        html = app.app.test_client().get("/").get_data(as_text=True)
        self.assertIn("function setupStockChartHover(", html)
        self.assertIn("function stockChartCard(", html)
        self.assertIn("STOCK_CHART_DAYS", html)
        self.assertIn('data-stock-days', html)
        self.assertIn("這段期間累積漲幅", html)
        self.assertIn("class=\"stock-price-chart\"", html)
        self.assertIn("class=\"stock-hover\"", html)
        self.assertIn("stock-tip-date", html)
        self.assertIn("stock-tip-close", html)
        self.assertIn("_stock_chart_rows", pathlib.Path(app.__file__).read_text(encoding="utf-8"))
        self.assertNotIn("s.tail(130).items()", pathlib.Path(app.__file__).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
