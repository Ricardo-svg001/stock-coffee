import json
import os
import sys
import types
import unittest
from unittest.mock import patch

os.environ.setdefault("CACHE_DIR", "/tmp/stock-coffee-screen-presets-test")
os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


class ScreenPresetCacheTest(unittest.TestCase):
    def setUp(self):
        os.makedirs(app.CACHE_DIR, exist_ok=True)
        app._clear_cache(app.SCREEN_PRESET_CACHE)
        for key in list(app.JOBS):
            if str(key).startswith(("preset-cache-", "__screen_preset__")):
                app.JOBS.pop(key, None)

    def tearDown(self):
        app._clear_cache(app.SCREEN_PRESET_CACHE)

    def test_preset_defs_are_exactly_eight_slim_combos(self):
        defs = app._screen_preset_defs()
        self.assertEqual(len(defs), 8)
        screens = [d for d in defs if d["kind"] == "screen"]
        pulls = [d for d in defs if d["kind"] == "pullback"]
        self.assertEqual([d["ma"] for d in screens], ["5", "10", "20", "60"])
        self.assertEqual([d["ma"] for d in pulls], ["5", "10", "20", "60"])
        self.assertTrue(all(d["universe"] == "300" and d["align"] == "none"
                            for d in defs))
        self.assertTrue(all(d["direction"] == "above" and d["days"] == "1"
                            for d in screens))

    def test_build_and_serve_screen_preset_without_structure_charts(self):
        def fake_screen(job_id, params):
            self.assertTrue(params.get("no_quotes"))
            self.assertFalse(params.get("structure_history"))
            app.JOBS[job_id] = {
                "status": "done",
                "results": [{
                    "code": "2330", "name": "台積電", "rank": 1,
                    "structure": {"chart": [[1, 2]], "markers": {"peak": "2026-01-01"}},
                }],
                "data_date": "2026/09/04",
                "scanned": 300,
                "universe": 300,
                "price_basis": "adjusted_close",
                "eps_label": "",
                "rev_ym": "2026/08",
            }

        def fake_pullback(job_id, params):
            self.assertTrue(params.get("no_quotes"))
            app.JOBS[job_id] = {
                "status": "done",
                "results": [{"code": "2317", "name": "鴻海", "rank": 4,
                             "dist": 1.2, "ma": 100}],
                "data_date": "2026/09/04",
                "scanned": 300,
                "universe": 300,
                "ma": int(params["ma"]),
                "price_basis": "adjusted_close",
            }

        with patch.object(app, "run_screen", side_effect=fake_screen), \
             patch.object(app, "run_pullback", side_effect=fake_pullback):
            self.assertTrue(app._build_screen_presets())

        cached = app._load_cache(app.SCREEN_PRESET_CACHE, None)
        self.assertEqual(cached["as_of"], "2026-09-04")
        self.assertEqual(len(cached["presets"]), 8)
        key = app._screen_preset_key("screen", {
            "universe": "300", "days": "1", "mode": "any", "ma": "10",
            "direction": "above", "align": "none",
        })
        row = cached["presets"][key]["results"][0]
        self.assertNotIn("structure", row)

        with patch.object(app, "attach_quotes",
                          side_effect=lambda rows: (rows, {"source": "test"})), \
             patch.object(app, "_structure_summary_from_seed",
                          return_value={"available": True, "matched": True,
                                        "stage": "matched", "chart": []}):
            hit = app._load_screen_preset("screen", {
                "universe": "300", "days": "1", "mode": "any", "ma": "10",
                "direction": "above", "align": "none",
                "structure_history": True,
            })
        self.assertEqual(hit["status"], "done")
        self.assertTrue(hit["from_preset_cache"])
        self.assertEqual(hit["results"][0]["structure"]["matched"], True)
        self.assertEqual(hit["results"][0]["structure"]["chart"], [])

    def test_non_matching_params_miss_cache(self):
        app._save_cache(app.SCREEN_PRESET_CACHE, {
            "version": 1, "as_of": "2026-09-04", "presets": {
                app._screen_preset_key("screen", {
                    "universe": "300", "days": "1", "mode": "any", "ma": "10",
                    "direction": "above", "align": "none",
                }): {"status": "done", "results": [], "data_date": "2026/09/04"},
            }})
        miss = app._load_screen_preset("screen", {
            "universe": "300", "days": "1", "mode": "any", "ma": "10",
            "direction": "above", "align": "bull",
        })
        self.assertIsNone(miss)
        miss_eps = app._load_screen_preset("screen", {
            "universe": "300", "days": "1", "mode": "any", "ma": "10",
            "direction": "above", "align": "none", "eps_halves": True,
        })
        self.assertIsNone(miss_eps)


if __name__ == "__main__":
    unittest.main()
