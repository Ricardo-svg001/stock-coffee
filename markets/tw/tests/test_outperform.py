"""跑贏大盤頁：市值前 300 大近 5／10／20／60 日報酬 vs 加權指數。"""
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import pandas as pd

import app


class OutperformTests(unittest.TestCase):
    def setUp(self):
        self.idx = pd.bdate_range("2026-07-01", periods=80)
        self.as_of = self.idx[-1].strftime("%Y-%m-%d")
        n = len(self.idx)
        self.taiex = pd.Series([100 * 1.001 ** i for i in range(n)], index=self.idx)
        self.history = {
            "2330": pd.Series([50 * 1.01 ** i for i in range(n)], index=self.idx),
            "2317": pd.Series([50 * 0.995 ** i for i in range(n)], index=self.idx),
            "1101": pd.Series([10.0 + i for i in range(n - 1)], index=self.idx[:-1]),
        }
        self.patches = [
            mock.patch.object(app, "get_top_stocks", return_value=[
                ("2330", "台積電", 1, "半導體業", "TSMC", "twse"),
                ("2317", "鴻海", 1, "其他電子業", "Hon Hai", "twse"),
                ("1101", "台泥", 1, "水泥工業", "TCC", "twse"),
            ]),
            mock.patch.object(app, "get_price_history", return_value=self.history),
            mock.patch.object(app, "get_taiex_history", side_effect=lambda: self.taiex),
            mock.patch.object(app, "_stamp_name_en_tree", lambda rows: rows),
            mock.patch.object(app, "_stitch_latest_otc_closes",
                              side_effect=lambda hist, codes=None: self.stitch(hist)),
        ]
        self.stitch = lambda hist: hist
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_compares_each_period_with_the_same_taiex_window(self):
        d = app.build_outperform()
        self.assertEqual(d["as_of"], self.as_of)
        self.assertEqual(d["stale"], 1)
        rows = {r["code"]: r for r in d["rows"]}
        self.assertEqual(set(rows), {"2330", "2317"})
        for p in (5, 10, 20, 60):
            k = str(p)
            bench = (1.001 ** p - 1) * 100
            self.assertAlmostEqual(d["summary"][k]["benchmark"], bench, places=2)
            self.assertEqual((d["summary"][k]["beat"], d["summary"][k]["total"]), (1, 2))
            self.assertAlmostEqual(rows["2330"]["excess"][k],
                                   (1.01 ** p - 1) * 100 - bench, places=1)
            self.assertLess(rows["2317"]["excess"][k], 0)

    def test_otc_stocks_missing_last_day_are_stitched_into_the_denominator(self):
        """上櫃少最後一天時要縫入最新收盤，不能讓分母只剩上市（300 → 251 的 bug）。"""
        last = self.idx[-1]

        def stitch(hist):
            hist = dict(hist)
            s = hist["1101"].copy()
            s.loc[last] = float(s.iloc[-1]) * 1.2
            hist["1101"] = s
            return hist
        self.stitch = stitch
        d = app.build_outperform()
        self.assertEqual(d["stale"], 0)
        self.assertEqual(d["summary"]["20"]["total"], 3)
        self.assertIn("1101", {r["code"] for r in d["rows"]})

    def test_one_stock_ahead_does_not_make_the_rest_stale(self):
        """少數股票先有隔日收盤時，比較日仍取八成股票都有資料的那天。"""
        nxt = self.idx[-1] + pd.offsets.BDay(1)
        s = self.history["2330"].copy()
        s.loc[nxt] = float(s.iloc[-1])
        self.history["2330"] = s
        d = app.build_outperform()
        self.assertEqual(d["as_of"], self.as_of)
        self.assertEqual(d["summary"]["20"]["total"], 2)

    def test_lagging_taiex_does_not_declare_winners(self):
        self.taiex = self.taiex.iloc[:-1]
        d = app.build_outperform()
        self.assertTrue(all(s["benchmark"] is None and s["beat"] == 0
                            for s in d["summary"].values()))

    def test_job_reuses_cache_for_the_latest_session(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(app, "CACHE_DIR", tmp), \
                mock.patch.object(app, "_home_screen_target_date", return_value=self.as_of):
            app.JOBS["t1"] = {}
            app.run_outperform("t1", {})
            self.assertEqual(app.JOBS["t1"]["status"], "done")
            with mock.patch.object(app, "build_outperform",
                                   side_effect=AssertionError("should use cache")):
                app.JOBS["t2"] = {}
                app.run_outperform("t2", {})
            self.assertEqual(app.JOBS["t2"]["status"], "done")
            self.assertEqual(app.JOBS["t2"]["summary"]["20"]["beat"], 1)
            app.JOBS.pop("t1", None)
            app.JOBS.pop("t2", None)


class OutperformPageTests(unittest.TestCase):
    def test_page_route_nav_and_loader(self):
        html = app.app.test_client().get("/outperform").get_data(as_text=True)
        self.assertIn('<div class="page show" id="pbeat">', html)
        self.assertIn("if (pageId === 'pbeat'){ loadOutperform(); }", html)
        self.assertIn("pbeat:'/outperform'", html)
        sidebar = html[html.index('<nav id="sidebar">'):html.index("</nav>")]
        self.assertLess(sidebar.index('href="/pro/rs"'), sidebar.index('href="/outperform"'))
        self.assertLess(sidebar.index('href="/outperform"'), sidebar.index('href="/canslim"'))


if __name__ == "__main__":
    unittest.main()
