import unittest
import sys
import types
from datetime import date

import numpy as np
import pandas as pd

try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda country, **kwargs: (
            {date(2026, 2, 11): "National Foundation Day"}
            if country == "JP" else {}))

import app


class BreakoutStructureTest(unittest.TestCase):
    @staticmethod
    def rounded_base(final_price=153):
        dates = pd.bdate_range("2021-08-02", periods=900)
        prices = np.concatenate([
            np.linspace(82, 100, 80),
            np.linspace(100, 64, 170),
            np.linspace(64, 72, 280),
            np.linspace(72, 89, 310),
            np.linspace(89, final_price, 60),
        ])
        return pd.Series(prices, index=dates)

    def test_long_base_with_recent_acceleration_matches(self):
        result = app.analyze_breakout_structure(self.rounded_base())
        self.assertTrue(result["available"])
        self.assertTrue(result["matched"])
        self.assertLessEqual(result["max_drawdown_pct"], -20)
        self.assertGreaterEqual(result["consolidation_months"], 3)
        self.assertGreater(result["recent_gain_pct"], 30)
        self.assertIsNotNone(result["early_warning_date"])
        self.assertIsNotNone(result["confirmation_date"])
        self.assertGreaterEqual(result["signal_lead_days"], 0)
        self.assertGreater(len(result["chart"]), 100)

    def test_confirmed_structure_does_not_fall_back_to_near_when_momentum_cools(self):
        prices = self.rounded_base()
        dates = pd.bdate_range(prices.index[-1] + pd.offsets.BDay(), periods=40)
        cooled = pd.concat([prices, pd.Series(float(prices.iloc[-1]), index=dates)])
        result = app.analyze_breakout_structure(cooled)
        self.assertLess(result["recent_gain_pct"], 30)
        self.assertTrue(result["matched"])
        self.assertIsNotNone(result["confirmation_date"])

    def test_structure_without_thirty_percent_gain_is_watch_only(self):
        result = app.analyze_breakout_structure(self.rounded_base(final_price=100))
        self.assertTrue(result["available"])
        self.assertFalse(result["matched"])
        self.assertIn("30%", result["reason"])

    def test_suspected_corporate_action_is_not_classified(self):
        prices = self.rounded_base()
        prices.iloc[400:] *= .5
        result = app.analyze_breakout_structure(prices)
        self.assertFalse(result["available"])
        self.assertIn("跳點", result["reason"])


if __name__ == "__main__":
    unittest.main()
