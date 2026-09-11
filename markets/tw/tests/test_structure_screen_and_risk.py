import json
import os
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

import pandas as pd

TW_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(TW_ROOT) not in sys.path:
    sys.path.insert(0, str(TW_ROOT))

os.environ.setdefault("CACHE_DIR", "/tmp/stock-coffee-structure-risk-test")
os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


class StructureScreenAndRiskTest(unittest.TestCase):
    def test_deployed_structure_seed_covers_top_300(self):
        path = pathlib.Path(app.__file__).with_name("breakout_structure_seed.json")
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["universe"], 300)
        self.assertEqual(sum(payload["counts"].values()), 300)
        self.assertEqual(payload["as_of"], "2026-08-27")
        self.assertEqual(payload["period_sessions"],
                         {"6m": 126, "1y": 252, "2y": 504, "5y": 1260})
        self.assertEqual(len(payload["rows"]), 300)
        self.assertTrue(all(set(row["periods"]) == {"6m", "1y", "2y", "5y"}
                            for row in payload["rows"].values()))

    def test_largan_current_u_base_is_warned_before_confirmation(self):
        path = pathlib.Path(app.__file__).with_name("breakout_structure_seed.json")
        structure = json.loads(path.read_text(encoding="utf-8"))["rows"]["3008"]["periods"]["5y"]
        self.assertEqual(structure["pattern_labels"], ["U 型底"])
        self.assertEqual(structure["early_warning_date"], "2026/04/15")
        self.assertEqual(structure["confirmation_date"], "2026/05/14")
        self.assertEqual(structure["signal_lead_days"], 29)
        self.assertEqual(structure["match_count"], 2)
        self.assertEqual(len(structure["structure_cycles"]), 2)
        second = structure["structure_cycles"][1]
        self.assertEqual(second["prior_high_date"], "2026/06/18")
        self.assertEqual(second["trough_date"], "2026/07/30")
        self.assertEqual(second["confirmation_date"], "2026/08/17")
        self.assertLessEqual(second["max_drawdown_pct"], -20)

    def test_repeat_cycle_rearms_once_after_new_high_and_twenty_percent_pullback(self):
        dates = pd.date_range("2025-01-01", periods=180, freq="B")
        values = ([100.0] * 80
                  + [100 + 50 * i / 19 for i in range(20)]
                  + [150 - 50 * i / 19 for i in range(20)]
                  + [100 + 55 * i / 19 for i in range(20)]
                  + [155.0] * 40)
        values = values[:len(dates)] + [155.0] * max(0, len(dates) - len(values))
        series = pd.Series(values[:len(dates)], index=dates)
        primary = {"available": True, "matched": True, "stage": "matched",
                   "prior_high": 100, "prior_high_date": dates[20].strftime("%Y/%m/%d"),
                   "trough": 70, "trough_date": dates[50].strftime("%Y/%m/%d"),
                   "max_drawdown_pct": -30, "development_date": dates[65].strftime("%Y/%m/%d"),
                   "early_warning_date": dates[70].strftime("%Y/%m/%d"),
                   "confirmation_date": dates[79].strftime("%Y/%m/%d")}
        cycles = app._structure_cycle_history(series, primary)
        self.assertEqual(len(cycles), 2)
        self.assertEqual([cycle["status"] for cycle in cycles], ["matched", "matched"])
        self.assertGreaterEqual(cycles[1]["consolidation_sessions"], 20)
        self.assertLessEqual(cycles[1]["max_drawdown_pct"], -20)

    def test_structure_status_is_shared(self):
        self.assertEqual(app.breakout_structure_status({"available": True, "matched": True}),
                         "matched")
        self.assertEqual(app.breakout_structure_status(
            {"available": True, "matched": False, "prior_high": 100}), "near")
        self.assertEqual(app.breakout_structure_status(
            {"available": True, "matched": False, "stage": "developing",
             "prior_high": 100}), "developing")
        self.assertEqual(app.breakout_structure_status(
            {"available": True, "matched": False}), "none")
        self.assertEqual(app.breakout_structure_status({"available": False}),
                         "unavailable")

    def test_structure_is_an_independent_screen_condition(self):
        matched = {"available": True, "matched": True}
        near = {"available": True, "matched": False, "prior_high": 100}
        developing = {"available": True, "matched": False,
                      "stage": "developing", "prior_high": 100}
        none = {"available": True, "matched": False}
        self.assertTrue(app.breakout_structure_filter_pass(matched, "matched"))
        self.assertFalse(app.breakout_structure_filter_pass(near, "matched"))
        self.assertTrue(app.breakout_structure_filter_pass(near, "near"))
        self.assertTrue(app.breakout_structure_filter_pass(developing, "developing"))
        self.assertTrue(app.breakout_structure_filter_pass(developing, "all_stages"))
        self.assertTrue(app.breakout_structure_filter_pass(matched, "qualified"))
        self.assertTrue(app.breakout_structure_filter_pass(near, "qualified"))
        self.assertFalse(app.breakout_structure_filter_pass(none, "qualified"))

    def test_point_in_time_replay_reaches_developing_before_near_and_match(self):
        dates = pd.date_range("2021-01-01", periods=760, freq="B")
        values = (list(pd.Series(range(100, 180)).astype(float)) +
                  list(pd.Series(range(180, 100, -1)).astype(float)) +
                  [100.0] * 420 +
                  list(pd.Series(range(100, 280)).astype(float)))
        series = pd.Series(values[:len(dates)], index=dates[:len(values)])
        replay = app.replay_breakout_structure(series)
        milestones = replay["milestones"]
        self.assertTrue(replay["no_future_data"])
        self.assertLess(milestones["developing"], milestones["near"])
        self.assertLess(milestones["near"], milestones["matched"])

    def test_pattern_filter_only_accepts_u_or_cup_labels(self):
        u = {"pattern_labels": ["U 型底", "多重底"]}
        cup = {"pattern_labels": ["杯柄"]}
        other = {"pattern_labels": ["長期橫盤"]}
        self.assertTrue(app.breakout_pattern_filter_pass(u, "u"))
        self.assertFalse(app.breakout_pattern_filter_pass(u, "cup"))
        self.assertTrue(app.breakout_pattern_filter_pass(cup, "cup"))
        self.assertTrue(app.breakout_pattern_filter_pass(cup, "u_or_cup"))
        self.assertFalse(app.breakout_pattern_filter_pass(other, "u_or_cup"))

    def test_standalone_structure_screen_filters_period_status_and_pattern(self):
        matched_u = {"available": True, "matched": True,
                     "pattern_labels": ["U 型底"]}
        near_cup = {"available": True, "matched": False, "prior_high": 100,
                    "pattern_labels": ["杯柄"]}
        seed = {
            "1111": {"rank": 1, "name": "甲", "industry": "半導體",
                     "periods": {"1y": matched_u}},
            "2222": {"rank": 2, "name": "乙", "industry": "金融保險",
                     "periods": {"1y": near_cup}},
        }
        with patch.object(app, "_load_breakout_structure_seed",
                          return_value=(seed, {"as_of": "2026-08-27", "universe": 2})):
            u_rows = app.get_breakout_structure_screen("1y", "matched", "u")["results"]
            cup_rows = app.get_breakout_structure_screen("1y", "near", "cup")["results"]
            semi = app.get_breakout_structure_screen(
                "1y", "all_stages", "u_or_cup", "半導體")
            finance = app.get_breakout_structure_screen(
                "1y", "all_stages", "u_or_cup", "金融保險")["results"]
            all_ind = app.get_breakout_structure_screen(
                "1y", "all_stages", "u_or_cup")
        self.assertEqual([r["code"] for r in u_rows], ["1111"])
        self.assertEqual([r["code"] for r in cup_rows], ["2222"])
        self.assertEqual([r["code"] for r in semi["results"]], ["1111"])
        self.assertEqual(semi["industry_filter"], "半導體")
        self.assertEqual(semi["status_counts"]["matched"], 1)
        self.assertEqual(semi["status_counts"]["near"], 1)
        self.assertEqual({row["id"]: row["n"] for row in semi["industries"]},
                         {"半導體": 1, "金融保險": 1})
        self.assertEqual(sum(row["n"] for row in all_ind["industries"]),
                         len(all_ind["results"]))
        self.assertEqual([r["code"] for r in finance], ["2222"])
        self.assertTrue(app.breakout_industry_filter_pass(
            {"industry": "半導體"}, ""))
        self.assertFalse(app.breakout_industry_filter_pass(
            {"industry": "半導體"}, "金融保險"))

    def test_structure_industry_dropdown_js_shows_counts(self):
        source = pathlib.Path(app.__file__).read_text(encoding="utf-8")
        fn = source.split("function fillStructureIndustryOptions(data)", 1)[-1]
        fn = fn.split("function renderBreakoutStructureScreen", 1)[0]
        self.assertIn("t('flt.allInd','全部產業')", fn)
        self.assertIn("（'+total+'）", fn)
        self.assertIn("industryName(id)", fn)
        self.assertIn("(Number(row.n)||0)", fn)
        self.assertNotIn("INDUSTRY_EN", fn)
        self.assertIn("X-App-Token", source)
        self.assertNotIn("dataset.filled", fn)

    def test_rs_scores_compare_the_same_universe(self):
        dates = pd.date_range("2026-01-01", periods=130, freq="B")
        history = {
            str(i): pd.Series([100 + day * i for day in range(130)], index=dates)
            for i in range(1, 6)
        }
        scores = app._relative_strength_scores(history)
        for period in (20, 60, 120):
            self.assertEqual(scores["5"][f"rs{period}"], 99)
            self.assertEqual(scores["1"][f"rs{period}"], 1)

    def test_watchlist_is_capped_at_five(self):
        codes = [str(i) for i in range(1, 7)]
        stocks = [[code, "N" + code, 1, "I"] for code in codes]
        dates = pd.date_range("2026-01-01", periods=130, freq="B")
        history = {code: pd.Series(range(100, 230), index=dates, dtype=float)
                   for code in codes}
        with patch.object(app, "get_top_stocks", return_value=stocks), \
             patch.object(app, "get_price_history", return_value=history), \
             patch.object(app, "get_shares_outstanding", return_value={}), \
             patch.object(app, "get_taiex_history", return_value=pd.Series(dtype=float)), \
             patch.object(app, "_stock_risk_daily", return_value={}), \
             patch.object(app, "get_breakout_structures", return_value={}):
            rows = app.analyze_watchlist(codes)
        self.assertEqual([row["code"] for row in rows], codes[:5])
        self.assertTrue(all({"rs20", "rs60", "rs120", "structure"} <= set(row)
                            for row in rows))

    def test_desktop_widens_twr_growth_risk_and_leverage(self):
        client = app.app.test_client()
        home = client.get("/").get_data(as_text=True)
        self.assertIn("#p7 .tw-compare{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(280px,.95fr);gap:14px;align-items:start}", home)
        self.assertIn("#pgrow .growlist{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))", home)
        self.assertIn("#rkResult{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr))", home)
        self.assertIn("#p11{max-width:1180px;margin-left:auto;margin-right:auto}", home)
        self.assertIn("#p11>#resultLev{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))", home)
        self.assertIn("#p11 .pgintro-b{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr)", home)
        self.assertIn("#p11 .pgintro-b p{text-align:left}", home)
        self.assertIn("#p11>#statusLev{text-align:left}", home)
        self.assertIn("i<2?", home)
        self.assertIn("#p11 .scard-body th,#p11 .scard-body td { text-align:center; }", home)
        twr = client.get("/twr").get_data(as_text=True)
        self.assertIn('class="tw-savebar"', twr)
        self.assertIn("tw-market-card", twr)
        self.assertIn("tw-compare", twr)
        self.assertIn("tw-compose", twr)


if __name__ == "__main__":
    unittest.main()
