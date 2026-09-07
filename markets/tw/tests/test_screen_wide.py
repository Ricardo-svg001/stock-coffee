import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

TW_ROOT = Path(__file__).resolve().parents[1]
if str(TW_ROOT) not in sys.path:
    sys.path.insert(0, str(TW_ROOT))

os.environ.setdefault("CACHE_DIR", "/tmp/stock-coffee-screen-wide-test")
os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


def _fake_wide():
    return {
        "version": 1,
        "as_of": "2026-09-04",
        "data_date": "2026/09/04",
        "built_at": "2026-09-07 13:00",
        "universe": 300,
        "scanned": 300,
        "price_basis": "adjusted_close",
        "eps_label": "",
        "rev_ym": "2026/08",
        "rows": [
            {
                "rank": 1, "code": "2330", "name": "台積電", "industry": "半導體",
                "cap": 1, "close": 100.0,
                "ma": {"5": 90.0, "10": 95.0, "20": 98.0, "60": 80.0},
                "dist": {"5": 11.1, "10": 5.3, "20": 2.0, "60": 25.0},
                "above": {"5": [True, True, False], "10": [True, True, True],
                          "20": [True, False, False], "60": [True, True, True]},
                "below": {"5": [False, False, True], "10": [False, False, False],
                          "20": [False, True, True], "60": [False, False, False]},
                "dates3": ["09/04", "09/03", "09/02"],
                "align": "嚴格多頭", "is_bull": True, "is_bear": False,
                "is_lbull": True, "is_lbear": False, "is_tangle": False,
                "ret20": 3.0, "ret60": 8.0, "rs60": 90,
                "eps_half": "+", "highlabel": "1年新高",
                "rev_m": 10.0, "rev_acc": 12.0,
            },
            {
                "rank": 200, "code": "9999", "name": "邊緣股", "industry": "其他",
                "cap": 1, "close": 50.0,
                "ma": {"5": 50.5, "10": 50.0, "20": 49.5, "60": 48.0},
                "dist": {"5": -1.0, "10": 0.0, "20": 1.0, "60": 4.2},
                "above": {"5": [False, False, False], "10": [False, False, False],
                          "20": [True, True, True], "60": [True, True, True]},
                "below": {"5": [True, True, True], "10": [False, False, False],
                          "20": [False, False, False], "60": [False, False, False]},
                "dates3": ["09/04", "09/03", "09/02"],
                "align": "無序", "is_bull": False, "is_bear": False,
                "is_lbull": False, "is_lbear": False, "is_tangle": False,
                "ret20": 1.0, "ret60": 2.0, "rs60": 40,
                "eps_half": "-", "highlabel": "",
                "rev_m": None, "rev_acc": None,
            },
        ],
    }


class ScreenWideTableTest(unittest.TestCase):
    def setUp(self):
        os.makedirs(app.CACHE_DIR, exist_ok=True)
        app._clear_cache(app.SCREEN_WIDE_CACHE)
        for key in list(app.JOBS):
            if str(key).startswith("wide-cache-"):
                app.JOBS.pop(key, None)

    def tearDown(self):
        app._clear_cache(app.SCREEN_WIDE_CACHE)

    def test_filter_screen_universe_and_align(self):
        wide = _fake_wide()
        bull = app._filter_wide_screen(wide, {
            "universe": "300", "days": "1", "mode": "any", "ma": "10",
            "direction": "above", "align": "bull",
        })
        self.assertEqual([r["code"] for r in bull], ["2330"])
        top150 = app._filter_wide_screen(wide, {
            "universe": "150", "days": "1", "mode": "any", "ma": "20",
            "direction": "above", "align": "none",
        })
        self.assertEqual([r["code"] for r in top150], ["2330"])
        all300 = app._filter_wide_screen(wide, {
            "universe": "300", "days": "1", "mode": "any", "ma": "20",
            "direction": "above", "align": "none",
        })
        self.assertEqual([r["code"] for r in all300], ["2330", "9999"])

    def test_filter_screen_three_day_modes(self):
        wide = _fake_wide()
        any_hit = app._filter_wide_screen(wide, {
            "universe": "300", "days": "3", "mode": "any", "ma": "5",
            "direction": "above", "align": "none",
        })
        self.assertEqual(any_hit[0]["code"], "2330")
        self.assertIn("09/03", any_hit[0]["dates"])
        all_hit = app._filter_wide_screen(wide, {
            "universe": "300", "days": "3", "mode": "all", "ma": "5",
            "direction": "above", "align": "none",
        })
        self.assertEqual(all_hit, [])

    def test_filter_pullback_distance_and_universe(self):
        wide = _fake_wide()
        rows300 = app._filter_wide_pullback(wide, {
            "universe": "300", "ma": "5", "align": "none",
        })
        self.assertEqual([r["code"] for r in rows300], ["9999"])
        self.assertAlmostEqual(rows300[0]["dist"], -1.0)
        rows150 = app._filter_wide_pullback(wide, {
            "universe": "150", "ma": "5", "align": "none",
        })
        self.assertEqual(rows150, [])

    def test_serve_wide_attaches_structure_summary_without_chart(self):
        app._save_cache(app.SCREEN_WIDE_CACHE, _fake_wide())
        with patch.object(app, "attach_quotes",
                          side_effect=lambda rows: (rows, {"source": "test"})), \
             patch.object(app, "_structure_summary_from_seed",
                          return_value={"available": True, "matched": True,
                                        "chart": []}):
            hit = app._load_screen_wide("screen", {
                "universe": "300", "days": "1", "mode": "any", "ma": "10",
                "direction": "above", "align": "bull",
                "structure_history": True, "valuation": True,
            })
        self.assertTrue(hit["from_wide_cache"])
        self.assertEqual(hit["results"][0]["structure"]["matched"], True)
        self.assertEqual(hit["results"][0]["structure"]["chart"], [])

    def test_home_screen_builds_from_wide(self):
        app._save_cache(app.SCREEN_WIDE_CACHE, _fake_wide())
        with patch.object(app, "attach_quotes",
                          side_effect=lambda rows: (rows, {})):
            self.assertTrue(app._build_home_screen())
        home = app._load_cache("home_screen_v2.json", None)
        self.assertTrue(home["from_wide_cache"])
        self.assertEqual(home["n"], 1)
        self.assertEqual(home["top"][0]["code"], "2330")

    def test_wide_row_from_close_flags(self):
        dates = pd.date_range("2026-01-01", periods=80, freq="B")
        # Rising staircase so latest close is above short MAs and bullish stack.
        values = [50 + i * 0.4 for i in range(80)]
        series = pd.Series(values, index=dates)
        row = app._wide_row_from_close(
            "2330", series, (1, "台積電", 100.0, "半導體"),
            {"eps_half": "+", "highlabel": "", "rev_m": None, "rev_acc": None})
        self.assertIsNotNone(row)
        self.assertEqual(len(row["above"]["10"]), 3)
        self.assertEqual(len(row["dates3"]), 3)
        self.assertIn("is_bull", row)
        self.assertIn("dist", row)


if __name__ == "__main__":
    unittest.main()
