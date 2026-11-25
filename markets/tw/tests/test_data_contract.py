import inspect
import json
import os
import pathlib
import sys
import time
import types
import unittest
from datetime import date, timedelta
from unittest import mock

import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
os.environ.setdefault("CACHE_DIR", "/tmp/stock-coffee-contract-test")
os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")

try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda country, **kwargs: (
            {date(2026, 2, 11): "National Foundation Day"}
            if country == "JP" else {}))

import app


class SharedDataContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        contract_path = pathlib.Path(__file__).resolve().parents[1] / "data_contract.json"
        cls.contract = json.loads(contract_path.read_text(encoding="utf-8"))

    def test_sources_match_shared_contract(self):
        sources = self.contract["sources"]
        self.assertEqual(app.TREASURY_XML, sources["us_treasury"]["url"])
        self.assertEqual(app.JGB_DAILY_CSV, sources["jgb_daily"]["url"])
        self.assertEqual(app.JGB_HISTORY_CSV, sources["jgb_history"]["url"])
        fn = getattr(app, "_jgb_yield_series_raw", None) or app._jgb_yields_raw
        source = inspect.getsource(fn)
        self.assertIn("JGB_DAILY_CSV", source)
        self.assertIn("JGB_HISTORY_CSV", source)
        self.assertLess(source.index("JGB_HISTORY_CSV"), source.index("JGB_DAILY_CSV"))

    def test_lag_calendar_and_status_contract(self):
        self.assertEqual(app.MAX_BOND_LAG_DAYS, 1)
        self.assertEqual(self.contract["allowed_lag_business_days"],
                         {"us_yields": app.MAX_BOND_LAG_DAYS,
                          "jp_yields": app.MAX_BOND_LAG_DAYS})
        self.assertEqual(app.HOLIDAY_CALENDAR_SPEC, self.contract["holiday_calendars"])
        self.assertEqual(app.QUALITY_STATUS_ZH, self.contract["quality_statuses_zh"])
        self.assertIn(date(2026, 4, 3), app._market_holidays("us", [2026]))
        with mock.patch.object(app.holidays, "country_holidays",
                               return_value={date(2026, 2, 11): "National Foundation Day"}):
            with mock.patch.dict(app._MARKET_HOLIDAY_CACHE, {}, clear=True):
                self.assertIn(date(2026, 2, 11), app._market_holidays("jp", [2026]))

    def test_stock_price_basis_contract(self):
        spec = self.contract["stock_prices"]
        self.assertEqual(spec["analysis_basis"], "adjusted_close")
        self.assertEqual(spec["display_basis"], "raw_close")
        seed = json.loads((pathlib.Path(__file__).resolve().parents[1]
                           / "corporate_actions_seed.json").read_text(encoding="utf-8"))
        self.assertEqual(spec["adjustment_source"], seed["source"])
        self.assertEqual(spec["adjustment_source"],
                         "TWSE TWT49U + TWTAUU + TWTB8U + issuer reduction notices"
                         " + TPEx ex-right results via FinMind TaiwanStockDividendResult")
        self.assertIn("rs", spec["adjusted_uses"])
        self.assertIn("breakout_structure", spec["adjusted_uses"])
        self.assertIn("current_close", spec["raw_uses"])
        self.assertTrue(spec["full_ohlc_adjustment"])
        self.assertEqual(spec["same_period_total_return"]["cash_dividends"],
                         "kept_as_cash_not_reinvested")

    def test_structure_and_risk_contract(self):
        structure = self.contract["breakout_structure"]
        risk = self.contract["risk_watchlist"]
        self.assertEqual(structure["universe"], 300)
        self.assertEqual(structure["screen_filters"],
                         ["matched", "near", "developing", "qualified", "all_stages"])
        self.assertEqual(structure["independent_page"], "/breakout-structure")
        self.assertEqual(structure["periods"], ["6m", "1y", "2y", "5y"])
        self.assertEqual(structure["pattern_filters"], ["u", "cup", "u_or_cup"])
        self.assertEqual(structure["industry_filters"],
                         "official_twse_industry_or_empty_for_all")
        self.assertTrue(structure["lifecycle"]["confirmed_does_not_revert_to_near"])
        self.assertEqual(structure["lifecycle"]["display_fields"],
                         ["development_date", "early_warning_date", "confirmation_date",
                          "development_lead_days", "signal_lead_days", "early_signal_score"])
        self.assertTrue(structure["lifecycle"]["point_in_time_replay"])
        self.assertTrue(structure["industry_filter_keeps_full_sample_statistics"])
        self.assertEqual(
            structure["daily_rebuild"],
            "prefetch_from_cached_long_close_and_official_day_overlay")
        self.assertEqual(risk["maximum_stocks"], 5)
        self.assertEqual(risk["rs_periods"], [20, 60, 120])
        self.assertTrue(risk["stock_analysis_default_collapsed"])

    def test_update_history_keeps_last_thirty(self):
        app._clear_cache(app.UPDATE_HISTORY_FILE)
        for index in range(35):
            app._record_update(f"source-{index}", "2026-08-25", "success",
                               time.perf_counter())
        history = app._load_cache(app.UPDATE_HISTORY_FILE, None)
        self.assertEqual(len(history), 30)
        self.assertEqual(history[0]["source"], "source-5")
        self.assertEqual(history[-1]["source"], "source-34")
        self.assertTrue({"executed_at", "source", "latest_date", "result",
                         "duration_sec"} <= set(history[-1]))

    def test_independent_full_market_breadth_contract(self):
        spec=self.contract["market_breadth"]
        self.assertEqual(spec["scope"],"all_twse_tpex_ordinary_stocks")
        self.assertEqual(spec["moving_averages"],[60,120,240])
        self.assertEqual(spec["cache"],app._all_market_breadth.CACHE)
        self.assertNotIn("market_phase",self.contract)
        self.assertEqual(self.contract["market_returns"]["universe"],300)

    def test_margin_three_year_chart_payload(self):
        dates = pd.date_range("2022-01-03", "2026-01-02", freq="B")
        values = pd.Series(range(len(dates)), index=dates)
        payload = app._margin_three_year_payload(values)
        self.assertGreater(len(payload["series"]), 700)
        self.assertGreaterEqual(payload["window_start"], "2023-01-02")
        self.assertEqual(payload["as_of"], "2026-01-02")
        self.assertEqual(payload["series"][-1][1], len(dates) - 1)


if __name__ == "__main__":
    unittest.main()
