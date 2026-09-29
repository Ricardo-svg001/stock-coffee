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

    def test_four_stage_market_contract(self):
        spec = self.contract["market_phase"]
        self.assertEqual(tuple(spec["moving_averages"]), app.MARKET_PHASE_MAS)
        self.assertEqual(spec["stage_count"], len(app.MARKET_LIFECYCLE))
        self.assertEqual(spec["stage_keys"], [row[0] for row in app.MARKET_LIFECYCLE])
        self.assertEqual(app.PHASE_GAP_PCT, 5.0)
        self.assertEqual(app.PHASE_RISKOFF_PCT, 3.0)
        self.assertEqual(app.PHASE_RECOVERY_PCT, 4.0)
        self.assertEqual(app.PHASE_CONFIRM_DAYS, 3)
        self.assertTrue(spec["carry_forward_when_unmatched"])
        self.assertEqual(spec["recovery_watch_trigger_any"],
                         ["120ma_gt_20ma", "120ma_gt_60ma"])
        self.assertTrue(spec["recovery_watch_reset_on_tailwind"])

        def series(values):
            start = date(2025, 1, 1)
            return {str(start + timedelta(days=i)): value for i, value in enumerate(values)}

        rising = [100 * (1.01 ** i) for i in range(145)]
        tailwind = rising + [rising[-1] * .98] * 5  # 最後形成 5MA < 10MA，仍屬多頭
        self.assertEqual(app._market_stage_from_index(series(tailwind))[0], "tailwind")
        base = [100 * (1.002 ** i) for i in range(140)]
        consolidation = base + [base[-1] * .98] * 10
        self.assertEqual(app._market_stage_from_index(series(consolidation))[0], "transition")
        self.assertEqual(app._market_stage_from_index(
            series([200 * (.995 ** i) for i in range(150)]))[0], "riskoff")
        confirmed = [200 * (.995 ** i) for i in range(147)] + [140] * 3
        confirmed_result = app._market_stage_from_index(series(confirmed))
        self.assertEqual(confirmed_result[0], "recovery_confirmed")
        self.assertTrue(confirmed_result[2]["recovery_watch"])
        self.assertTrue(confirmed_result[2]["broad_bear"])
        unmatched = consolidation + [126.8973, 127.2110, 113.1703, 138.3940, 111.2081,
                                     111.4505, 118.1711, 115.9632, 124.4106, 110.7484]
        carried = app._market_stage_from_index(series(unmatched))
        self.assertEqual(carried[0], "transition")
        self.assertTrue(carried[2]["carried"])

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
