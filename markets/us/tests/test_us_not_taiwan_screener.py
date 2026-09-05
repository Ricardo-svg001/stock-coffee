"""Merged US café must keep the old US screener, not Taiwan's 5/10/20/60 rules."""
import os
import sys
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


class UsScreenerIsNotTaiwanTests(unittest.TestCase):
    def test_moving_averages_match_old_us_not_taiwan(self):
        self.assertEqual(app.MA_SET, (10, 20, 50, 150))
        self.assertEqual(app.DEDUCT_MAS, (50, 100, 150))
        self.assertEqual(app.BREADTH_MA, 150)
        self.assertEqual(app.HOME_SCREEN_PARAMS["align"], "strict_bull")
        self.assertEqual(app.HOME_SCREEN_PARAMS["universe_n"], 300)
        self.assertEqual(app.HOME_SCREEN_PARAMS["ma"], 10)
        self.assertEqual(app.align_label({10: 4, 20: 3, 50: 2, 150: 1}),
                         "strict_bull")
        self.assertNotEqual(app.MA_SET, (5, 10, 20, 60))
        self.assertNotEqual(app.DEDUCT_MAS, (60, 120))

    def test_universe_and_calendar_are_us(self):
        self.assertIn("Nasdaq", app.get_universe.__doc__)
        self.assertIn("NYSE", app.get_universe.__doc__)
        with open(app.__file__, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("America/New_York", src)
        html = app.app.test_client().get("/screener").get_data(as_text=True)
        self.assertIn('name="ma" value="10"', html)
        self.assertIn('name="ma" value="150"', html)
        self.assertIn('name="align" value="strict_bull"', html)
        self.assertIn("10／20／50／150", html)
        self.assertNotIn("季線 (60MA)", html)
        self.assertNotIn("上市與上櫃", html)
        self.assertNotIn('name="align" value="bull"', html)


if __name__ == "__main__":
    unittest.main()
