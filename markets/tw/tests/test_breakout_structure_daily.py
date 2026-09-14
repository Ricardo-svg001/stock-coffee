import inspect
import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
from datetime import datetime
from unittest.mock import patch

import numpy as np
import pandas as pd

TW_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(TW_ROOT) not in sys.path:
    sys.path.insert(0, str(TW_ROOT))

os.environ.setdefault("CACHE_DIR", "/tmp/stock-coffee-structure-daily-test")
os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


def _rounded_base(end="2026-08-27", final_price=153):
    dates = pd.bdate_range(end=end, periods=900)
    prices = np.concatenate([
        np.linspace(82, 100, 80),
        np.linspace(100, 64, 170),
        np.linspace(64, 72, 280),
        np.linspace(72, 89, 310),
        np.linspace(89, final_price, 60),
    ])
    return pd.Series(prices, index=dates)


class BreakoutStructureDailyRebuildTest(unittest.TestCase):
    def setUp(self):
        self.old_cache_dir = app.CACHE_DIR
        self.tmp = tempfile.TemporaryDirectory()
        app.CACHE_DIR = self.tmp.name
        app._invalidate_breakout_structure_memo()

    def tearDown(self):
        app._invalidate_breakout_structure_memo()
        app.CACHE_DIR = self.old_cache_dir
        self.tmp.cleanup()

    def _write_long_close(self, code, series):
        rows = [[str(d)[:10], round(float(v), 4), round(float(v), 4)]
                for d, v in series.items()]
        app._save_cache("long_close_%s_v2.json" % code, {
            "as_of": rows[-1][0],
            "price_fields": ["date", "close_raw", "close_adj"],
            "rows": rows,
        })

    def test_rebuild_uses_cached_closes_and_updates_as_of(self):
        series = _rounded_base()
        self._write_long_close("1111", series)
        self._write_long_close("2222", _rounded_base(final_price=100))
        latest = float(series.iloc[-1]) * 1.01
        app._save_cache("day_20260914.json", {
            "closes": {"1111": latest, "2222": 101.0}})
        app._save_cache("taiex.json", {"2026-09-11": 1, "2026-09-14": 2})
        stocks = [
            ["1111", "甲", 100, "半導體", "Aaa"],
            ["2222", "乙", 90, "金融保險", "Bbb"],
        ]
        with patch.object(app, "_tpe_now",
                          return_value=datetime(2026, 9, 14, 16, 0, 0)), \
             patch.object(app.requests, "get",
                          side_effect=AssertionError("HTTP must not run")):
            result = app._prefetch_breakout_structure(stocks=stocks)
            screen = app.get_breakout_structure_screen("5y", "all_stages")
        self.assertTrue(result["rebuilt"])
        self.assertEqual(result["as_of"], "2026-09-14")
        self.assertEqual(result["universe"], 2)
        cache_path = os.path.join(app.CACHE_DIR, app.BREAKOUT_STRUCTURE_CACHE)
        payload = json.loads(pathlib.Path(cache_path).read_text(encoding="utf-8"))
        self.assertEqual(payload["version"], app.STRUCTURE_VERSION)
        self.assertEqual(payload["as_of"], "2026-09-14")
        self.assertEqual(set(payload["rows"]["1111"]["periods"]),
                         {"6m", "1y", "2y", "5y"})
        self.assertEqual(payload["rows"]["1111"]["name"], "甲")
        self.assertEqual(payload["rows"]["1111"]["industry"], "半導體")
        self.assertEqual(payload["rows"]["1111"]["periods"]["5y"]["as_of"],
                         "2026/09/14")
        self.assertEqual(screen["as_of"], "2026-09-14")
        self.assertEqual(screen["universe"], 2)
        rows, meta = app._load_breakout_structure_seed()
        self.assertEqual(meta["as_of"], "2026-09-14")
        self.assertEqual(set(rows), {"1111", "2222"})

    def test_loader_prefers_cache_over_baked_seed(self):
        app._write_breakout_structure_cache({
            "version": app.STRUCTURE_VERSION,
            "generated_at": "2026-09-14T16:00:00+08:00",
            "as_of": "2026-09-14",
            "universe": 1,
            "source": "test-cache",
            "period_sessions": dict(app.STRUCTURE_PERIODS),
            "rows": {"9999": {"rank": 1, "name": "快取", "industry": "半導體",
                              "available": True, "matched": True,
                              "periods": {"5y": {"available": True,
                                                 "matched": True,
                                                 "pattern_labels": ["U 型底"]}}}},
        })
        rows, meta = app._load_breakout_structure_seed()
        self.assertEqual(meta["as_of"], "2026-09-14")
        self.assertEqual(meta["source"], "test-cache")
        self.assertIn("9999", rows)
        baked = json.loads(pathlib.Path(app.BREAKOUT_STRUCTURE_FILE)
                           .read_text(encoding="utf-8"))
        self.assertEqual(baked["as_of"], "2026-08-27")
        self.assertNotEqual(baked["as_of"], meta["as_of"])

    def test_invalid_cache_falls_back_to_baked_seed(self):
        pathlib.Path(app.CACHE_DIR, app.BREAKOUT_STRUCTURE_CACHE).write_text(
            '{"version": 3, "as_of": "2099-01-01", "rows": {"1": {}}}',
            encoding="utf-8")
        _rows, meta = app._load_breakout_structure_seed()
        self.assertEqual(meta.get("as_of"), "2026-08-27")

    def test_skip_when_as_of_already_current(self):
        app._write_breakout_structure_cache({
            "version": app.STRUCTURE_VERSION,
            "generated_at": "keep-me",
            "as_of": "2026-09-14",
            "universe": 1,
            "source": "already-fresh",
            "period_sessions": dict(app.STRUCTURE_PERIODS),
            "rows": {"1111": {"rank": 1, "name": "甲", "industry": "半導體",
                              "available": True, "matched": False,
                              "periods": {"5y": {"available": True,
                                                 "matched": False}}}},
        })
        app._save_cache("taiex.json", {"2026-09-14": 23000})
        stocks = [["1111", "甲", 100, "半導體", "Aaa"]]
        with patch.object(app, "analyze_breakout_structure",
                          side_effect=AssertionError("should skip")):
            result = app._prefetch_breakout_structure(stocks=stocks)
        self.assertFalse(result["rebuilt"])
        self.assertEqual(result["as_of"], "2026-09-14")
        payload = json.loads(
            pathlib.Path(app.CACHE_DIR, app.BREAKOUT_STRUCTURE_CACHE)
            .read_text(encoding="utf-8"))
        self.assertEqual(payload["generated_at"], "keep-me")

    def test_prefetch_rebuilds_after_new_highs_before_breadth(self):
        src = inspect.getsource(app._prefetch_stocks)
        self.assertLess(src.index("get_new_high_labels"),
                        src.index("_prefetch_breakout_structure"))
        self.assertLess(src.index("_prefetch_breakout_structure"),
                        src.index("_compute_ma_breadth"))

    def test_standalone_page_stays_cache_only(self):
        with patch.object(app.requests, "get",
                          side_effect=AssertionError("HTTP must not run")):
            data = app.get_breakout_structure_screen()
        self.assertEqual(data["as_of"], "2026-08-27")
        self.assertEqual(data["universe"], 300)


if __name__ == "__main__":
    unittest.main()
