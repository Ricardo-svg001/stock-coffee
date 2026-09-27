import os
import pathlib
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

import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import app


class StockDetailLinksTest(unittest.TestCase):
    def test_screener_and_pullback_link_desktop_and_mobile_results(self):
        page = app.PAGE
        self.assertIn('function companyCell(s){', page)
        self.assertIn('href="'+"${stockDetailHref(s)}"+'"', page)
        screen = page[page.index("$('#go1') &&"):page.index("/* ---- 選單二 ---- */")]
        pullback = page[page.index("$('#go3') &&"):page.index("/* ---- 強勢股整理觀察 ---- */")]
        for section in (screen, pullback):
            self.assertIn('${companyCell(s)}', section)
            self.assertIn('<a href="${stockDetailHref(s)}"><b>', section)
            self.assertIn("t('res.stock','個股頁')", section)

    def test_otc_stock_detail_uses_the_same_long_price_backfill_as_screener(self):
        dates = pd.bdate_range("2026-04-01", periods=80)
        history = pd.Series(range(100, 180), index=dates, dtype=float)
        stock = ("6510", "精測", 600.0, "半導體", "Chunghwa Precision Test", "otc")
        with mock.patch.object(app, "get_top_stocks", return_value=[stock]), \
             mock.patch.object(app.os, "listdir", return_value=[]), \
             mock.patch.object(app, "_price_history_backfill",
                               return_value=(history, False)) as backfill, \
             mock.patch.object(app, "_load_cache", return_value={}), \
             mock.patch.object(app, "get_industry_analysis",
                               return_value={"industries": []}):
            detail = app.get_stock_detail("6510")
        backfill.assert_called_once_with("6510", 260, True, day_points={})
        self.assertEqual(detail["code"], "6510")
        self.assertEqual(detail["name"], "精測")
        self.assertEqual(detail["rank"], 1)
        self.assertEqual(len(detail["chart"]), 80)


if __name__ == "__main__":
    unittest.main()
