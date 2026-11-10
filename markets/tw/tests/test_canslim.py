import os
import sys
import tempfile
import types
import unittest
from datetime import datetime
from unittest import mock

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.modules.setdefault(
    "holidays", types.SimpleNamespace(country_holidays=lambda *args, **kwargs: {}))
import app


class CanslimRuleTests(unittest.TestCase):
    def test_single_quarter_eps_is_cumulative_difference(self):
        data = {(115, 1): {"A": 2.0}, (115, 2): {"A": 5.0}, (115, 3): {"A": 9.0}}
        cum = lambda y, s: data.get((y, s), {})
        self.assertEqual(app._single_quarter_eps(cum, "A", 115, 1), 2.0)
        self.assertEqual(app._single_quarter_eps(cum, "A", 115, 3), 4.0)
        self.assertIsNone(app._single_quarter_eps(cum, "A", 114, 3))

    def test_eps_uses_latest_filed_quarter_and_three_year_cagr(self):
        cum = {
            (115, 1): {"A": 1.0, "B": 1.0}, (115, 2): {"A": 2.5, "B": 2.0},
            (115, 3): {"A": 4.5},                       # B 尚未申報 Q3
            (114, 1): {"A": 1.0, "B": 0.8}, (114, 2): {"A": 2.0, "B": 1.6},
            (114, 3): {"A": 3.6, "B": 2.5}, (114, 4): {"A": 8.0, "B": -1.0},
            (111, 4): {"A": 4.0, "B": 2.0},
        }

        def fake(y, s, status_cb=None, memo=None):
            return cum.get((y, s), {})

        now = datetime(2026, 11, 5, tzinfo=app.ZoneInfo("Asia/Taipei"))
        with mock.patch.object(app, "_mops_cum_eps_cached", side_effect=fake), \
                mock.patch.object(app, "_canslim_mops_ok", return_value=True):
            eps = app.get_canslim_eps(["A", "B"], now=now)
        self.assertEqual(eps["A"]["q_label"], "2026Q3")
        self.assertEqual(eps["A"]["q_eps"], 2.0)          # 4.5 − 2.5
        self.assertEqual(eps["A"]["q_eps_prev"], 1.6)     # 3.6 − 2.0
        self.assertEqual(eps["A"]["q_yoy"], 25.0)
        self.assertEqual(eps["A"]["y_cagr"], 26.0)        # (8/4)^(1/3)−1
        self.assertEqual(eps["B"]["q_label"], "2026Q2")
        self.assertEqual(eps["B"]["q_yoy"], 25.0)         # 1.0 vs 0.8
        self.assertIsNone(eps["B"]["y_cagr"])             # 最新年度虧損

    def test_growth_needs_positive_base(self):
        self.assertIsNone(app._canslim_growth_pct(1.0, -0.5))
        self.assertIsNone(app._canslim_growth_pct(1.0, 0))
        self.assertAlmostEqual(app._canslim_growth_pct(1.2, 1.0), 20.0)

    def test_price_metrics_and_exit_signals(self):
        closes = [100.0] * 220 + [100 + i for i in range(1, 21)] + [112.0]
        m = app._canslim_price_metrics(closes)
        self.assertEqual(m["close"], 112.0)
        self.assertEqual(m["from_high"], -6.7)            # 112 / 120
        self.assertTrue(m["exit_trail"])                  # 回落超過 6%
        self.assertFalse(m["exit_ma"])

    def test_market_filter(self):
        up = [100.0 + i for i in range(200)]
        res = app._canslim_market(up)
        self.assertTrue(res["ok"])
        self.assertEqual(res["ret"], round((299 / 179 - 1) * 100, 1))
        self.assertFalse(app._canslim_market(list(reversed(up)))["ok"])

    def test_evaluate_marks_missing_data_as_fail(self):
        market = {"ret": 10.0}
        row = {"q_yoy": 30.0, "q_eps": 2.0, "y_cagr": 20.0, "rev_avg": 25.0,
               "from_high": -3.0, "avg_lots": 800, "ret": 40.0}
        self.assertTrue(all(app._canslim_evaluate(row, market).values()))
        row.update(avg_lots=None, ret=5.0)
        checks = app._canslim_evaluate(row, market)
        self.assertFalse(checks["S"])
        self.assertFalse(checks["L"])

    def test_revenue_history_accumulates_months(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(app, "CACHE_DIR", tmp):
            app._canslim_revenue_history({"A": {"m": 10.0, "ym": "11508"}})
            hist = app._canslim_revenue_history({"A": {"m": 30.0, "ym": "11509"}})
        self.assertEqual(app._canslim_revenue_avg(hist["A"]), (20.0, 2, "11509"))


class CanslimMopsFallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [mock.patch.object(app, "CACHE_DIR", self.tmp.name),
                        mock.patch.object(app.time, "sleep")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def test_quarters_to_c_and_a(self):
        q = {(2022, k): 1.0 for k in (1, 2, 3, 4)}
        q.update({(2025, k): 2.0 for k in (1, 2, 3, 4)})
        q.update({(2025, 3): 2.0, (2026, 1): 2.5, (2026, 2): 3.0, (2026, 3): 3.0})
        row = app._canslim_eps_from_quarters(q)
        self.assertEqual(row["q_label"], "2026Q3")
        self.assertEqual(row["q_yoy"], 50.0)           # 3.0 vs 2.0
        self.assertEqual(row["y_label"], "2025 vs 2022")
        self.assertEqual(row["y_cagr"], 26.0)          # 8 vs 4 over 3 years

    def test_blocked_mops_is_probed_once_then_finmind_is_used(self):
        now = datetime(2026, 11, 5)
        with mock.patch.object(app, "_fetch_mops_eps", return_value={}) as mops, \
                mock.patch.object(app, "_canslim_finmind_quarters",
                                  return_value={(2026, 3): 2.0, (2025, 3): 1.0}) as fm:
            eps = app.get_canslim_eps(["1111", "2222"], now=now)
            self.assertEqual(mops.call_count, 1)        # 只探測一次
            self.assertEqual(eps["1111"]["q_yoy"], 100.0)
            self.assertEqual(fm.call_count, 2)
            # 6 小時內不再碰 MOPS
            app.get_canslim_eps(["1111"], now=now)
            self.assertEqual(mops.call_count, 1)

    def test_working_mops_keeps_bulk_path(self):
        now = datetime(2026, 11, 5)
        with mock.patch.object(app, "_fetch_mops_eps", return_value={"1111": 8.0}), \
                mock.patch.object(app, "_canslim_eps_finmind") as fm:
            app.get_canslim_eps(["1111"], now=now)
        fm.assert_not_called()


class CanslimJobTests(unittest.TestCase):
    def test_job_returns_pass_and_near_rows(self):
        dates = pd.bdate_range("2025-01-01", periods=245)
        strong = pd.Series([100 + i * 0.5 for i in range(245)], index=dates)
        weak = pd.Series([200 - i * 0.3 for i in range(245)], index=dates)
        taiex = pd.Series([20000 + i for i in range(245)], index=dates)
        stocks = [("1111", "強勢", 100, "半導體", "Strong", "twse"),
                  ("2222", "差一項", 90, "電子零組件", "Near", "twse"),
                  ("3333", "弱勢", 80, "航運", "Weak", "twse")]
        eps = {c: {"q_label": "2026Q3", "q_eps": 3.0, "q_yoy": 40.0,
                   "y_label": "2025 vs 2022", "y_eps": 10.0, "y_cagr": 25.0} for c in
               ("1111", "2222", "3333")}
        rev = {"1111": {"11509": 30.0}, "2222": {"11509": 5.0}, "3333": {"11509": 30.0}}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(app, "CACHE_DIR", tmp), \
                mock.patch.object(app, "get_top_stocks", return_value=stocks), \
                mock.patch.object(app, "get_price_history",
                                  return_value={"1111": strong, "2222": strong.copy(),
                                                "3333": weak}), \
                mock.patch.object(app, "get_taiex_history", return_value=taiex), \
                mock.patch.object(app, "_canslim_revenue_history", return_value=rev), \
                mock.patch.object(app, "get_canslim_eps", return_value=eps), \
                mock.patch.object(app, "_canslim_avg_lots", return_value=1200.0) as lots:
            app.JOBS["cs"] = {"status": "start"}
            app.run_canslim("cs", {})
            job = app.JOBS.pop("cs")
        self.assertEqual(job["status"], "done", job.get("error"))
        by_code = {r["code"]: r for r in job["results"]}
        self.assertEqual(by_code["1111"]["passed"], 5)
        self.assertEqual(by_code["2222"]["missing"], ["A"])
        self.assertNotIn("3333", by_code)
        # 弱勢股 N、L 都不過，不應浪費一次逐檔成交量請求。
        self.assertEqual(sorted(c.args[0] for c in lots.call_args_list), ["1111", "2222"])
        self.assertTrue(job["market"]["ok"])


class CanslimPageTests(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()

    def test_page_route_renders_only_canslim_page(self):
        with mock.patch.object(app, "_home_rs_html", return_value=""), \
                mock.patch.object(app, "_home_daily_menu_share_html", return_value=""), \
                mock.patch.object(app, "_home_environment_html", return_value=""), \
                mock.patch.object(app, "_home_market_dashboard_html", return_value=""), \
                mock.patch.object(app, "_cbc_policy_panel_html", return_value=""), \
                mock.patch.object(app, "_regime_summary_html", return_value=""), \
                mock.patch.object(app, "_update_note_html", return_value=""):
            res = self.client.get("/canslim")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn('id="pcanslim"', html)
        self.assertIn("CAN SLIM 成長股篩選", html)
        self.assertIn('id="canslimBtn"', html)
        self.assertNotIn('<div class="page show" id="p9"', html)

    def test_page_is_wired_into_nav_and_routes(self):
        self.assertEqual(app.PAGE_ROUTES["canslim"]["page"], "pcanslim")
        self.assertIn('href="/canslim"', app.PAGE)
        self.assertIn("pcanslim:'/canslim'", app.PAGE)
        self.assertIn("function runCanslim", app.PAGE)
        self.assertNotIn("{#", app.PAGE[app.PAGE.index("function runCanslim"):
                                         app.PAGE.index("function renderCanslim")])


if __name__ == "__main__":
    unittest.main()


class TwLayoutLinkTests(unittest.TestCase):
    def test_result_names_link_to_stock_page_and_mobile_button_fits(self):
        self.assertIn('<td><a href="${stockDetailHref(s)}">${s.code}</a></td>', app.PAGE)
        self.assertIn("pages.has(String(r.code))", app.PAGE)
        self.assertIn('<summary><span class="sc-l"><a href="/stock?code=${encodeURIComponent(s.code)}">', app.PAGE)
        self.assertIn("left:12px; right:12px; width:auto;", app.PAGE)
        self.assertIn(".scard-body .kv > :first-child { flex:0 1 auto; min-width:min(4.6em,48%); }", app.PAGE)


class CanslimSignalTests(unittest.TestCase):
    RULES = dict(app.CANSLIM_RULES, n_window=5, l_days=3, m_ma=3,
                 exit_trail_days=5, exit_fast_ma=2, exit_slow_ma=3)

    def test_entry_exit_pairs_and_open_position(self):
        # 上漲進場 → 回落 >6% 出場 → 再上漲進場且仍持有
        closes = [10, 10, 10, 11, 12, 13, 14, 12.5, 12, 12, 13, 14, 15, 16]
        dates = ["2026-01-%02d" % (i + 1) for i in range(len(closes))]
        flags = [True] * len(closes)
        trades = app._canslim_trade_signals(dates, closes, flags, flags, self.RULES)
        self.assertEqual(len(trades), 2)
        latest, first = trades
        self.assertIsNone(latest["exit"])                      # 持有中
        self.assertGreater(latest["entry"], first["exit"])
        self.assertEqual(first["exit_reason"], "trail")
        self.assertEqual(first["exit"], "2026-01-08")
        self.assertLess(first["ret"], 0 + 100)

    def test_market_or_l_failing_blocks_entry_and_keep_three(self):
        closes = [10, 10, 10, 11, 12, 13, 14]
        dates = ["2026-01-%02d" % (i + 1) for i in range(len(closes))]
        ok = [True] * len(closes)
        self.assertEqual(app._canslim_trade_signals(dates, closes, ok, [False] * 7, self.RULES), [])
        self.assertEqual(app._canslim_trade_signals(dates, closes, [False] * 7, ok, self.RULES), [])
        # 反覆進出場超過三次只留最近三次（新到舊）
        wave = [10, 10, 10] + [11, 12, 13, 11.5, 11, 11] * 5
        d = ["d%03d" % i for i in range(len(wave))]
        f = [True] * len(wave)
        trades = app._canslim_trade_signals(d, wave, f, f, self.RULES)
        self.assertEqual(len(trades), 3)
        self.assertEqual(trades, sorted(trades, key=lambda t: t["entry"], reverse=True))

    def test_page_renders_entry_history(self):
        self.assertIn("function canslimSignals", app.PAGE)
        self.assertIn("${canslimExit(s)}${canslimSignals(s)}", app.PAGE)
        self.assertIn("入場紀錄（最近三次）", app.PAGE)
