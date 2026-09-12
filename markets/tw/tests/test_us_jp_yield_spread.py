import os
import pathlib
import sys
import types
import unittest

TW_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(TW_ROOT) not in sys.path:
    sys.path.insert(0, str(TW_ROOT))

os.environ.setdefault("CACHE_DIR", "/tmp/stock-coffee-usjp-spread-tw")
os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


class UsJpYieldSpreadTests(unittest.TestCase):
    def test_spread_aligns_us_dates_and_carries_jp_holidays(self):
        us = [
            {"date": "2026-01-05", "us2y": 4.0, "us10y": 4.2, "us30y": 4.5},
            {"date": "2026-01-06", "us2y": 4.1, "us10y": 4.3, "us30y": 4.6},
            {"date": "2026-01-07", "us2y": 4.2, "us10y": 4.4, "us30y": 4.7},
        ]
        jp = [
            {"date": "2026-01-05", "jp2y": 0.5, "jp10y": 1.0, "jp30y": 2.0},
            {"date": "2026-01-07", "jp2y": 0.6, "jp10y": 1.1, "jp30y": 2.1},
        ]
        rows = app._us_jp_spread_history(us, jp)
        self.assertEqual([row["date"] for row in rows],
                         ["2026-01-05", "2026-01-06", "2026-01-07"])
        self.assertEqual(rows[0]["sp2y"], 3.5)
        self.assertEqual(rows[0]["sp10y"], 3.2)
        self.assertEqual(rows[0]["sp30y"], 2.5)
        self.assertEqual(rows[1]["sp2y"], 3.6)
        self.assertEqual(rows[2]["sp2y"], 3.6)

    def test_spread_drops_stale_jp_prints(self):
        us = [{"date": "2026-01-20", "us2y": 4.0, "us10y": 4.2, "us30y": 4.5}]
        jp = [{"date": "2026-01-01", "jp2y": 0.5, "jp10y": 1.0, "jp30y": 2.0}]
        self.assertEqual(app._us_jp_spread_history(us, jp), [])

    def test_spread_items_round_latest_and_session_change(self):
        rows = [
            {"date": "2026-01-05", "sp2y": 3.501, "sp10y": 3.2, "sp30y": 2.5},
            {"date": "2026-01-06", "sp2y": 3.611, "sp10y": 3.3, "sp30y": 2.6},
        ]
        items = {it["key"]: it for it in app._us_jp_spread_items(rows)}
        self.assertEqual(items["usjp2y"]["value"], 3.61)
        self.assertEqual(items["usjp2y"]["chg"], 0.11)
        self.assertEqual(items["usjp2y"]["date"], "2026-01-06")
        self.assertEqual(items["usjp10y"]["label"], "美日 10Y 利差")

    def test_macro_page_wires_spread_chart_and_full_width_desktop_card(self):
        html = app.app.test_client().get("/").get_data(as_text=True)
        self.assertIn("function spreadHistory(", html)
        self.assertIn("yieldChart(spreads, 'sp', US_YIELD_DAYS)", html)
        self.assertIn('data-market="sp"', html)
        self.assertIn("美日公債利差 2Y／10Y／30Y", html)
        self.assertIn('.macro-yields>.yield-card[data-yield-card="sp"]{grid-column:1/-1}', html)
        self.assertIn("usjp2y", html)
        self.assertIn("mg.usjp", html)


if __name__ == "__main__":
    unittest.main()
