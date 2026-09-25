import importlib.util
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


PATH = Path(__file__).resolve().parents[1] / "active_etf.py"
SPEC = importlib.util.spec_from_file_location("us_active_etf_test", PATH)
etf = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(etf)


class ActiveEtfTests(unittest.TestCase):
    def test_bulk_scanner_intersects_active_universe_and_keeps_four_periods(self):
        stamp = int(datetime.now(etf._NY).timestamp())
        scanner = {"totalCount": 2, "data": [
            {"s": "AMEX:DYNF", "d": ["DYNF", "Active ETF", 1, 2, 3, 4, 10, stamp]},
            {"s": "AMEX:SPY", "d": ["SPY", "Passive ETF", 8, 9, 10, 11, 500, stamp]},
        ]}
        response = type("Response", (), {"raise_for_status": lambda self: None,
                                         "json": lambda self: scanner})()
        with patch.object(etf.requests, "post", return_value=response) as post:
            profiles = etf._scanner_profiles({"DYNF": "Active ETF"})
        self.assertEqual(post.call_count, 1)
        self.assertEqual(list(profiles), ["DYNF"])
        self.assertEqual(profiles["DYNF"]["returns"], {"1m": 1, "3m": 2, "6m": 3, "1y": 4})

    def test_holdings_preserve_disclosure_date_and_weight(self):
        payload = {"data": [{"name": "NVIDIA & Co", "holding_symbol": "NVDA",
                             "weight_pct": 8.26, "as_of": "2026-09-22T03:00:00+00:00"}]}
        with patch.object(etf, "_get", return_value=type("Response", (), {"json": lambda self: payload})()):
            result = etf._holdings("DYNF")
        self.assertEqual(result["as_of"], "2026/09/22")
        self.assertEqual(result["rows"][0]["weight"], 8.26)

    def test_page_has_four_windows_hover_and_us_prefix(self):
        payload = {"period": "6m", "base_path": "/us", "captured_at": "2026-09-25T08:00:00-04:00",
                   "universe_count": 100, "priced_count": 95,
                   "leaders": [{"symbol": "DYNF", "name": "Test ETF", "rank": 1,
                                "returns": {"6m": 12.5}, "as_of": "2026-09-24",
                                "prices": [{"date": "2026-09-23", "price": 10},
                                           {"date": "2026-09-24", "price": 11}],
                                "holdings": {"as_of": "2026/09/22", "rows": []}}]}
        page = etf.render_page(payload)
        for period in ("1m", "3m", "6m", "1y"):
            self.assertIn("data-chart-period='%s'" % period, page)
        self.assertIn("/us/active-etfs?period=6m", page)
        self.assertIn('"prices":', page)
        self.assertIn("pointermove", page)
        self.assertIn("chartTooltip", page)
        self.assertIn("2026/09/22", page)

    def test_build_skips_leverage_single_asset_and_concentrated_holdings(self):
        names = {
            "AMDW": "Roundhill AMD WeeklyPay ETF",
            "MRNY": "YieldMax MRNA Option Income Strategy ETF",
            "CRDD": "Cardano ETF",
            "QIS": "Alternative Strategy ETF",
            "BIG": "Concentrated Active ETF",
            "NOHD": "Undisclosed Active ETF",
            **{"GOOD%d" % i: "Diversified Active ETF %d" % i for i in range(1, 6)},
        }
        profiles = {
            symbol: {"symbol": symbol, "name": name,
                     "returns": {period: 100 - rank for period in etf._PERIODS},
                     "as_of": "2026-09-24", "source": "TradingView"}
            for rank, (symbol, name) in enumerate(names.items())
        }
        ordinary = {"rows": [
            {"name": "Company A", "weight": 40},
            {"name": "Company B", "weight": 35},
            {"name": "Company C", "weight": 25},
        ]}
        holdings = {
            "QIS": {"rows": [
                {"name": "Swap A", "weight": 55},
                {"name": "Swap B", "weight": 50},
                {"name": "Treasury", "weight": 20},
            ]},
            "BIG": {"rows": [
                {"name": "Company A", "weight": 61},
                {"name": "Company B", "weight": 39},
            ]},
            "NOHD": {"rows": []},
            **{"GOOD%d" % i: ordinary for i in range(1, 6)},
        }
        with patch.object(etf, "_universe", return_value=names), \
             patch.object(etf, "_scanner_profiles", return_value=profiles), \
             patch.object(etf, "_holdings", side_effect=lambda symbol: holdings[symbol]) as fetch_holdings, \
             patch.object(etf, "_history", return_value=([{"date": "2026-09-24", "price": 10}], "test")) as fetch_history:
            snapshot = etf._build()
        expected = ["GOOD%d" % i for i in range(1, 6)]
        for period in etf._PERIODS:
            self.assertEqual(snapshot["rankings"][period], expected)
        self.assertEqual(fetch_history.call_count, 5)
        self.assertEqual(fetch_holdings.call_count, 8)
        self.assertEqual(snapshot["schema_version"], etf._VERSION)

    def test_sixty_percent_is_allowed_but_single_position_is_not(self):
        self.assertTrue(etf._ordinary_holdings({"rows": [
            {"name": "Company A", "weight": 60},
            {"name": "Company B", "weight": 40},
        ]}))
        self.assertFalse(etf._ordinary_holdings({"rows": [
            {"name": "XRP future", "weight": 50},
            {"name": "Cash & Other", "weight": 50},
        ]}))



if __name__ == "__main__":
    unittest.main()
