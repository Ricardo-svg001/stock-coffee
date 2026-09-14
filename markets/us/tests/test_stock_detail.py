"""US individual stock page: cache-only detail, screener links, chart hover."""
import os
import shutil
import sys
import tempfile
import types
import unittest
from datetime import date, timedelta
from unittest import mock

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


def _hist(n=260, start=100.0, step=0.25, start_date="2025-01-02"):
    day = date.fromisoformat(start_date)
    rows, price = [], float(start)
    while len(rows) < n:
        if day.weekday() < 5:
            rows.append([day.isoformat(), round(price, 2)])
            price += step
        day += timedelta(days=1)
    return rows


def _uni(symbol, name, sector, industry, rank_cap=400.0):
    return {"symbol": symbol, "name": name, "mktcap": rank_cap,
            "sector": sector, "industry": industry, "price": 100}


class UsStockDetailTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="us-stock-detail-")
        self._old_cache = app.CACHE_DIR
        app.CACHE_DIR = self.tmp
        app._save_cache("universe.json", [
            _uni("AAPL", "Apple Inc", "Technology", "Computer Manufacturing", 3800),
            _uni("MSFT", "Microsoft Corp", "Technology", "Software", 3500),
            _uni("JPM", "JPMorgan Chase", "Finance", "Banks", 800),
        ])
        app._save_cache("hist_AAPL.json", _hist(260, 100, 0.2))
        app._save_cache("hist_MSFT.json", _hist(260, 80, 0.4))
        app._save_cache("hist_JPM.json", _hist(260, 120, 0.05))
        app._save_cache("valuation_v2_AAPL.json", {"per": 28.5, "yield": 0.5})
        app._save_cache("fund_v2_AAPL.json", {
            "eps_yoy": 12.3, "rev_yoy": 8.1, "period": "March 2026",
            "eps": 2.01, "rev": 111184,
        })
        app._save_cache(app.INDUSTRY_CACHE, {
            "as_of": "2026-09-11",
            "industries": [{"name": "Technology", "name_zh": "科技",
                            "median20": 3.2, "median60": 7.5, "above50_pct": 64.0}],
        })

    def tearDown(self):
        app.CACHE_DIR = self._old_cache
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_chart_rows_keep_about_one_year(self):
        rows = app._stock_chart_rows(_hist(260, 100, 0.1))
        self.assertEqual(len(rows), 260)
        self.assertEqual(rows[0][0], "2025-01-02")
        self.assertEqual(rows[-1][1], round(100 + 259 * 0.1, 2))

    def test_window_return_uses_first_and_last_close(self):
        rows = [["2025-01-02", 100], ["2025-06-02", 110], ["2026-01-02", 125]]
        self.assertEqual(app._stock_window_return(rows), 25.0)
        self.assertEqual(app._stock_window_return(rows[-2:]), 13.64)
        self.assertIsNone(app._stock_window_return(rows[:1]))
        self.assertIsNone(app._stock_window_return([["2025-01-02", 0], ["2025-06-02", 10]]))

    def test_detail_assembles_from_cache_without_fetching(self):
        with mock.patch.object(app, "get_history", side_effect=AssertionError("must stay cache-only")):
            with mock.patch.object(app, "get_universe", side_effect=AssertionError("must stay cache-only")):
                with mock.patch.object(app, "get_valuation", side_effect=AssertionError("must stay cache-only")):
                    with mock.patch.object(app, "get_fundamentals", side_effect=AssertionError("must stay cache-only")):
                        d = app.get_stock_detail("aapl")
        self.assertEqual(d["symbol"], "AAPL")
        self.assertEqual(d["sector"], "Technology")
        self.assertEqual(d["price_basis"], "split_adjusted")
        self.assertEqual(len(d["chart"]), 260)
        self.assertEqual(d["close"], d["chart"][-1][1])
        self.assertIn("20", d["returns"])
        self.assertIn("60", d["returns"])
        self.assertEqual(set(d["mas"]), {"10", "20", "50", "150"})
        self.assertEqual(d["trend"], "strict_bull")
        self.assertEqual(d["fundamentals"]["per"], 28.5)
        self.assertEqual(d["fundamentals"]["rev_yoy"], 8.1)
        self.assertEqual(d["industry_stats"]["above50_pct"], 64.0)
        self.assertEqual([p["symbol"] for p in d["peers"]], ["MSFT"])
        self.assertGreater(d["peers"][0]["ret60"], d["returns"]["60"])
        self.assertIsNone(app.get_stock_detail("ZZZZ"))
        self.assertIsNone(app.get_stock_detail("2330"))

    def test_short_history_is_rejected(self):
        app._save_cache("hist_AAPL.json", _hist(40, 100, 0.2))
        self.assertIsNone(app.get_stock_detail("AAPL"))

    def test_api_requires_token_and_returns_payload(self):
        client = app.app.test_client()
        denied = client.get("/api/stock-detail?symbol=AAPL")
        self.assertEqual(denied.status_code, 403)
        token = app.make_app_token()
        ok = client.get("/api/stock-detail?symbol=AAPL",
                        headers={"X-App-Token": token})
        self.assertEqual(ok.status_code, 200)
        payload = ok.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["symbol"], "AAPL")
        missing = client.get("/api/stock-detail?symbol=ZZZZ",
                             headers={"X-App-Token": token})
        self.assertEqual(missing.status_code, 404)

    def test_pages_wire_stock_links_and_chart_hover(self):
        client = app.app.test_client()
        stock = client.get("/stock?symbol=AAPL").get_data(as_text=True)
        self.assertIn('id="pstock"', stock)
        self.assertIn("function setupStockChartHover(", stock)
        self.assertIn("function stockChartCard(", stock)
        self.assertIn("STOCK_CHART_DAYS", stock)
        self.assertIn("data-stock-days", stock)
        self.assertIn("這段期間累積漲幅", stock)
        self.assertIn('class="stock-price-chart"', stock)
        self.assertIn("stock-tip-date", stock)
        self.assertIn("/api/stock-detail?symbol=", stock)
        screener = client.get("/screener").get_data(as_text=True)
        self.assertIn('href="/stock?symbol=', screener)
        industries = client.get("/industries").get_data(as_text=True)
        self.assertIn('href="/stock?symbol=', industries)


if __name__ == "__main__":
    unittest.main()
