import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import pandas as pd

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app


class PriceAdjustmentTest(unittest.TestCase):
    def test_deployed_seed_has_expected_metadata(self):
        payload = json.loads(Path(app.CORPORATE_ACTIONS_FILE).read_text(encoding="utf-8"))
        self.assertEqual(payload["version"], 2)
        self.assertGreater(payload["event_count"], 10000)
        self.assertGreater(payload["code_count"], 1000)
        self.assertIn("2330", payload["events"])
        self.assertIn("5274", payload["events"])
        self.assertIn("6488", payload["events"])
        self.assertTrue(all(len(row) == 6 for row in payload["events"]["2330"][-4:]))
        self.assertTrue(any(abs(row[1] - 0.909090965) < 1e-8
                            for row in payload["events"]["5274"]))
        self.assertIn("TPEx", payload["source"])

    def test_backward_adjustment_keeps_event_day_and_latest_raw(self):
        raw = pd.Series([100.0, 102.0, 55.0, 58.0],
                        index=pd.to_datetime(["2024-01-01", "2024-01-02",
                                              "2024-01-03", "2024-01-04"]))
        original = raw.copy()
        events = {"TEST": [(pd.Timestamp("2024-01-03"), 0.5, "reduction")]}
        with mock.patch.object(app, "_load_corporate_actions",
                               return_value=(events, {"source": "test"})):
            adjusted = app.adjust_close_series(raw, "TEST")
        self.assertEqual(adjusted.tolist(), [50.0, 51.0, 55.0, 58.0])
        self.assertEqual(raw.tolist(), original.tolist())
        self.assertEqual(adjusted.iloc[-1], raw.iloc[-1])
        self.assertEqual(adjusted.attrs["price_basis"], "adjusted_close")

    def test_future_event_is_not_applied(self):
        raw = pd.Series([100.0, 101.0],
                        index=pd.to_datetime(["2024-01-01", "2024-01-02"]))
        events = {"TEST": [(pd.Timestamp("2024-02-01"), 0.5, "exright")]}
        with mock.patch.object(app, "_load_corporate_actions",
                               return_value=(events, {"source": "test"})):
            adjusted = app.adjust_close_series(raw, "TEST")
        self.assertEqual(adjusted.tolist(), raw.tolist())
        self.assertEqual(adjusted.attrs["adjustment_events"], 0)

    def test_full_ohlcv_adjusts_prices_and_only_share_events_adjust_volume(self):
        raw = pd.DataFrame({
            "open": [99.0, 95.0, 50.0, 52.0],
            "high": [101.0, 97.0, 52.0, 54.0],
            "low": [98.0, 94.0, 49.0, 51.0],
            "close": [100.0, 96.0, 51.0, 53.0],
            "volume": [1000.0, 1200.0, 2400.0, 2600.0],
        }, index=pd.to_datetime(["2024-01-01", "2024-01-02",
                                 "2024-01-03", "2024-01-04"]))
        events = {"TEST": [
            {"date": pd.Timestamp("2024-01-02"), "factor": 0.95,
             "kind": "exright", "cash_per_share": 5.0,
             "share_multiplier": 1.0, "detail_complete": True},
            {"date": pd.Timestamp("2024-01-03"), "factor": 0.5,
             "kind": "parvalue", "cash_per_share": 0.0,
             "share_multiplier": 2.0, "detail_complete": True},
        ]}
        with mock.patch.object(app, "_load_corporate_actions",
                               return_value=(events, {"source": "test"})):
            adjusted = app.adjust_ohlcv_frame(raw, "TEST")
        self.assertAlmostEqual(adjusted.iloc[0]["close"], 47.5)
        self.assertAlmostEqual(adjusted.iloc[1]["close"], 48.0)
        self.assertEqual(adjusted.iloc[0]["volume"], 2000.0)
        self.assertEqual(adjusted.iloc[1]["volume"], 2400.0)
        self.assertEqual(adjusted.iloc[2]["volume"], 2400.0)
        self.assertEqual(raw.iloc[0]["close"], 100.0)
        self.assertEqual(adjusted.attrs["volume_basis"], "current_share_equivalent")

    def test_same_period_total_return_adds_dividend_and_share_change(self):
        dates = pd.to_datetime(["2026-01-02", "2026-01-05", "2026-01-06"])
        history = {
            "A": pd.Series([100.0, 95.0, 100.0], index=dates),
            "B": pd.Series([50.0, 50.0, 50.0], index=dates),
        }
        events = {"A": [{
            "date": dates[1], "factor": 0.95, "kind": "exright",
            "cash_per_share": 5.0, "share_multiplier": 1.1,
            "detail_complete": True,
        }]}
        with mock.patch.object(app, "get_top_stocks", return_value=[
                ("A", "Alpha", 0, "x"), ("B", "Beta", 0, "x")]), \
                mock.patch.object(app, "get_price_history", return_value=history), \
                mock.patch.object(app, "_load_corporate_actions",
                                  return_value=(events, {"source": "test"})):
            result = app._same_period_comparison(
                "A", ["B"], "2026-01-02", 100.0, 10)
        a, b = result["rows"]
        self.assertEqual(a["cash_dividends"], 50.0)
        self.assertEqual(a["shares"], 11.0)
        self.assertEqual(a["current_value"], 1150.0)
        self.assertEqual(a["return_pct"], 15.0)
        self.assertEqual(b["current_value"], 1000.0)
        self.assertEqual(b["difference_vs_a"], -150.0)
        self.assertFalse(result["price_return_only"])

    def test_cash_reduction_returns_cash_and_reduces_shares(self):
        dates = pd.to_datetime(["2026-08-12", "2026-08-24", "2026-08-25"])
        history = {
            "A": pd.Series([81.3, 105.0, 106.0], index=dates),
            "B": pd.Series([50.0, 50.0, 50.0], index=dates),
        }
        events = {"A": [{
            "date": dates[1], "factor": 105.06 / 81.3,
            "kind": "reduction", "cash_per_share": 2.5,
            "share_multiplier": 0.75, "detail_complete": True,
        }]}
        with mock.patch.object(app, "get_top_stocks", return_value=[
                ("A", "Alpha", 0, "x"), ("B", "Beta", 0, "x")]), \
                mock.patch.object(app, "get_price_history", return_value=history), \
                mock.patch.object(app, "_load_corporate_actions",
                                  return_value=(events, {"source": "test"})):
            result = app._same_period_comparison(
                "A", ["B"], "2026-08-12", 81.3, 1000)
        actual = result["rows"][0]
        self.assertEqual(actual["cash_dividends"], 2500.0)
        self.assertEqual(actual["shares"], 750.0)
        self.assertEqual(actual["current_value"], 82000.0)

    def test_incomplete_share_event_never_guesses_volume(self):
        raw = pd.DataFrame({
            "open": [100.0, 120.0], "high": [101.0, 121.0],
            "low": [99.0, 119.0], "close": [100.0, 120.0],
            "volume": [1000.0, 900.0],
        }, index=pd.to_datetime(["2026-01-02", "2026-01-05"]))
        events = {"TEST": [{
            "date": pd.Timestamp("2026-01-05"), "factor": 1.2,
            "kind": "reduction", "cash_per_share": 0.0,
            "share_multiplier": 0.8, "detail_complete": False,
        }]}
        with mock.patch.object(app, "_load_corporate_actions",
                               return_value=(events, {"source": "test"})):
            adjusted = app.adjust_ohlcv_frame(raw, "TEST")
        self.assertTrue(pd.isna(adjusted.iloc[0]["volume"]))
        self.assertFalse(adjusted.attrs["volume_adjustment_complete"])

    def test_entry_on_ex_date_does_not_receive_prior_dividend(self):
        dates = pd.to_datetime(["2026-01-02", "2026-01-05", "2026-01-06"])
        history = {
            "A": pd.Series([100.0, 95.0, 96.0], index=dates),
            "B": pd.Series([50.0, 50.0, 50.0], index=dates),
        }
        events = {"A": [{
            "date": dates[1], "factor": 0.95, "kind": "exright",
            "cash_per_share": 5.0, "share_multiplier": 1.0,
            "detail_complete": True,
        }]}
        with mock.patch.object(app, "get_top_stocks", return_value=[
                ("A", "Alpha", 0, "x"), ("B", "Beta", 0, "x")]), \
                mock.patch.object(app, "get_price_history", return_value=history), \
                mock.patch.object(app, "_load_corporate_actions",
                                  return_value=(events, {"source": "test"})):
            result = app._same_period_comparison(
                "A", ["B"], "2026-01-05", 95.0, 10)
        self.assertEqual(result["rows"][0]["cash_dividends"], 0.0)

    def test_missing_seed_fails_instead_of_silently_using_raw(self):
        raw = pd.Series([100.0, 101.0],
                        index=pd.to_datetime(["2024-01-01", "2024-01-02"]))
        with mock.patch.object(app, "_load_corporate_actions", return_value=({}, {})):
            with self.assertRaisesRegex(RuntimeError, "不能安全計算還原收盤"):
                app.adjust_close_series(raw, "TEST")

    def test_history_defaults_to_adjusted_but_can_return_raw(self):
        event_date = pd.Timestamp("2026-07-15")
        events = {"TEST": [(event_date, 0.5, "exright")]}

        def fake_day(dt):
            return {"TEST": 100.0}

        patches = [
            mock.patch.object(app, "_get_day_closes", side_effect=fake_day),
            mock.patch.object(app, "_tpe_now", return_value=datetime(2026, 8, 28, 16, 0)),
            mock.patch.object(app, "_load_corporate_actions",
                              return_value=(events, {"source": "test"})),
        ]
        for patcher in patches:
            patcher.start()
        try:
            adjusted = app.get_price_history(["TEST"], sessions=65)["TEST"]
            raw = app.get_price_history(["TEST"], sessions=65, adjusted=False)["TEST"]
        finally:
            for patcher in reversed(patches):
                patcher.stop()
        self.assertEqual(raw.attrs["price_basis"], "raw_close")
        self.assertEqual(adjusted.attrs["price_basis"], "adjusted_close")
        self.assertEqual(raw.iloc[-1], adjusted.iloc[-1])
        self.assertEqual(adjusted.loc[:event_date - pd.Timedelta(days=1)].iloc[-1], 50.0)
        self.assertEqual(raw.loc[:event_date - pd.Timedelta(days=1)].iloc[-1], 100.0)

    def test_long_cache_stores_raw_and_adjusted_columns(self):
        dates = pd.bdate_range("2024-01-01", periods=70)
        source = pd.Series([100.0] * 70, index=dates)
        event_date = dates[35]
        events = {"TEST": [(event_date, 0.5, "exright")]}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(app, "CACHE_DIR", tmp), \
                mock.patch.object(app, "_finmind_stock_long_close", return_value=source), \
                mock.patch.object(app, "_load_corporate_actions",
                                  return_value=(events, {"source": "test"})):
            adjusted, cached = app._stock_long_close_cached("TEST")
            raw, cached_second = app._stock_long_close_cached("TEST", adjusted=False)
            payload = json.loads(Path(tmp, "long_close_TEST_v2.json").read_text())
        self.assertFalse(cached)
        self.assertTrue(cached_second)
        self.assertEqual(payload["price_fields"], ["date", "close_raw", "close_adj"])
        self.assertTrue(all(len(row) == 3 for row in payload["rows"]))
        self.assertEqual(raw.iloc[-1], adjusted.iloc[-1])
        self.assertEqual(raw.iloc[0], 100.0)
        self.assertEqual(adjusted.iloc[0], 50.0)


if __name__ == "__main__":
    unittest.main()
