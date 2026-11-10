import os
import sys
import tempfile
import types
import unittest
from unittest import mock

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


def _hist(values):
    return [("2025-%03d" % i, float(v)) for i, v in enumerate(values, 1)]


class UsCanslimRuleTests(unittest.TestCase):
    def test_ttm_eps_growth_needs_eight_quarters(self):
        pts = [["2026-%02d-01" % m, 2.0] for m in (1, 4, 7, 10)]
        pts += [["2025-%02d-01" % m, 1.5] for m in (1, 4, 7, 10)]
        self.assertEqual(app._ttm_eps_growth(pts), (8.0, 6.0, 33.3))
        self.assertEqual(app._ttm_eps_growth(pts[:7]), (None, None, None))
        neg = [["2026-%02d-01" % m, 1.0] for m in (1, 4, 7, 10)]
        neg += [["2025-%02d-01" % m, -0.5] for m in (1, 4, 7, 10)]
        self.assertEqual(app._ttm_eps_growth(neg)[2], None)     # 前四季虧損

    def test_price_metrics_52_week_high_and_exits(self):
        closes = [100.0] * 230 + [100 + i for i in range(1, 21)] + [112.0]
        m = app._us_canslim_price(_hist(closes))
        self.assertEqual(m["from_high"], -6.7)
        self.assertTrue(m["exit_trail"])
        self.assertFalse(m["exit_ma"])

    def test_market_filter_uses_50ma(self):
        up = {"2025-%03d" % i: 1000.0 + i for i in range(1, 80)}
        self.assertTrue(app._us_canslim_market(up)["ok"])
        down = {"2025-%03d" % i: 1000.0 - i for i in range(1, 80)}
        self.assertFalse(app._us_canslim_market(down)["ok"])

    def test_evaluate_uses_oneil_thresholds(self):
        row = {"q_eps": 1.2, "q_yoy": 30.0, "ttm_yoy": 26.0, "rev_yoy": 22.0,
               "from_high": -12.0, "avg_volume": 500000, "rs": 85}
        self.assertTrue(all(app._us_canslim_evaluate(row).values()))
        row.update(q_yoy=20.0, from_high=-16.0)
        checks = app._us_canslim_evaluate(row)
        self.assertFalse(checks["C"])
        self.assertFalse(checks["N"])


class UsCanslimJobTests(unittest.TestCase):
    def setUp(self):
        self.old_cache_dir = app.CACHE_DIR
        self.tmp = tempfile.TemporaryDirectory()
        app.CACHE_DIR = self.tmp.name

    def tearDown(self):
        app.CACHE_DIR = self.old_cache_dir
        self.tmp.cleanup()

    def test_compute_returns_pass_and_near_only_fetching_needed_volume(self):
        universe = [{"symbol": s, "name": s, "sector": "Technology"}
                    for s in ("AAA", "BBB", "CCC", "DDD")]
        rising = _hist([100 + i * 0.5 for i in range(260)])
        flat = _hist([100.0] * 260)
        falling = _hist([300 - i * 0.5 for i in range(260)])
        histories = {"AAA": rising, "BBB": rising, "CCC": flat, "DDD": falling}
        points = [["2026-%02d-01" % m, 2.0] for m in (1, 4, 7, 10)]
        points += [["2025-%02d-01" % m, 1.0] for m in (1, 4, 7, 10)]
        good = {"eps": 2.0, "eps_yoy": 100.0, "rev_yoy": 30.0, "period": "Sep 2026",
                "eps_points": points}
        weak_rev = dict(good, rev_yoy=5.0)
        funds = {"AAA": good, "BBB": weak_rev, "CCC": good, "DDD": good}
        index = {"2025-%03d" % i: 10000.0 + i for i in range(1, 80)}
        with mock.patch.object(app, "get_universe", return_value=universe), \
                mock.patch.object(app, "load_histories", return_value=histories), \
                mock.patch.object(app, "get_nasdaq_index", return_value=index), \
                mock.patch.object(app, "get_fundamentals",
                                  side_effect=lambda s, max_age_hours=24: funds[s]) as fund, \
                mock.patch.object(app, "_us_avg_volume", return_value=900000) as vol, \
                mock.patch.object(app, "_home_screen_target_date", return_value=""):
            data = app.screen_canslim(force=True)
        by = {r["symbol"]: r for r in data["results"]}
        self.assertEqual(by["AAA"]["passed"], 5)
        self.assertEqual(by["BBB"]["missing"], ["A"])
        self.assertNotIn("DDD", by)                      # N、L 都不過
        fetched = sorted(c.args[0] for c in fund.call_args_list)
        self.assertNotIn("DDD", fetched)                 # 不浪費基本面請求
        self.assertTrue(set(c.args[0] for c in vol.call_args_list) <= {"AAA", "BBB", "CCC"})
        self.assertTrue(data["market"]["ok"])

    def test_fundamentals_keep_raw_eps_points(self):
        payload = {"data": {"revenueTable": {"rows": [
            {"value1": "March", "value2": "", "value3": "", "value4": ""},
            {"value1": "Revenue", "value2": "$100(m)", "value3": "$80(m)", "value4": "$70(m)"},
            {"value1": "EPS", "value2": "$2.01 (03/28/2026)", "value3": "$1.65 (03/29/2025)",
             "value4": "$1.50 (03/30/2024)"},
        ]}}}
        resp = mock.Mock()
        resp.json.return_value = payload
        with mock.patch.object(app, "_get", return_value=resp):
            out = app._get_fundamentals_now("TEST", "fund_v3_TEST.json")
        self.assertEqual(out["eps_points"], [["2024-03-30", 1.5], ["2025-03-29", 1.65],
                                             ["2026-03-28", 2.01]])


class UsVolumeAndChartTests(unittest.TestCase):
    def setUp(self):
        self.old_cache_dir = app.CACHE_DIR
        self.tmp = tempfile.TemporaryDirectory()
        app.CACHE_DIR = self.tmp.name

    def tearDown(self):
        app.CACHE_DIR = self.old_cache_dir
        self.tmp.cleanup()

    def test_volume_history_parses_nasdaq_and_caches(self):
        resp = mock.Mock()
        resp.json.return_value = {"data": {"tradesTable": {"rows": [
            {"date": "11/04/2026", "close": "$10", "volume": "1,234,567"},
            {"date": "11/03/2026", "close": "$9", "volume": "N/A"}]}}}
        with mock.patch.object(app, "_get", return_value=resp) as get:
            self.assertEqual(app.us_volume_history("abc"), {"2026-11-04": 1234567})
            self.assertEqual(app.us_volume_history("abc"), {"2026-11-04": 1234567})
        self.assertEqual(get.call_count, 1)
        self.assertEqual(app.us_volume_history("zzz", fetch=False), {})

    def test_stock_page_has_hover_chart_with_volume(self):
        app._save_cache("universe.json", [{"symbol": "ABC", "name": "Abc Inc", "sector": "Technology",
                                           "mktcap": 100}])
        app._save_cache("hist_ABC.json", [["2026-10-%02d" % d, 10 + d] for d in range(1, 29)])
        app._save_cache("vol_ABC.json", {"2026-10-28": 500000})
        with mock.patch("stock_outlook.get_outlook", return_value={}), \
                mock.patch("stock_outlook.render_outlook", return_value=""):
            res = app.app.test_client().get("/stock?code=ABC")
        html = res.get_data(as_text=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn("id='usStockChart'", html)
        self.assertIn("function klineChart", html)
        self.assertIn("500000,null]", html.replace("&quot;", '"'))   # [date, close, volume, open]
        self.assertIn(".kline-tip", html)

    def test_stock_page_kline_rows_carry_open(self):
        app._save_cache("universe.json", [{"symbol": "ABC", "name": "Abc Inc", "sector": "Technology",
                                           "mktcap": 100}])
        app._save_cache("hist_ABC.json", [["2026-10-%02d" % d, 10 + d] for d in range(1, 29)])
        app._save_cache("open_ABC.json", {"2026-10-28": 37.5})
        with mock.patch("stock_outlook.get_outlook", return_value={}), \
                mock.patch("stock_outlook.render_outlook", return_value=""):
            html = app.app.test_client().get("/stock?code=ABC").get_data(as_text=True)
        self.assertIn('["2026-10-28",38.0,null,37.5]', html.replace("&quot;", '"'))


class UsCanslimPageTests(unittest.TestCase):
    def test_page_is_wired(self):
        self.assertEqual(app.PAGE_ROUTES["canslim"]["page"], "pcanslim")
        self.assertIn('href="/canslim"', app.PAGE)
        self.assertIn('id="pcanslim"', app.PAGE)
        self.assertIn("function renderCanslim", app.PAGE)
        self.assertIn('START_PAGE === "pcanslim"', app.PAGE)
        self.assertIn("cs-card-rows", app.PAGE)
        self.assertIn("function usDrawChart", app.PAGE)
        self.assertNotIn("__US_PRICE_CHART_JS__", app.PAGE)
        self.assertNotIn("{#", app.PAGE[app.PAGE.index("function runCanslim"):
                                         app.PAGE.index("function renderCanslim")])

    def test_canslim_route_renders(self):
        client = app.app.test_client()
        res = client.get("/canslim")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("CAN SLIM 成長股篩選", html)
        self.assertIn('id="canslimBtn"', html)


if __name__ == "__main__":
    unittest.main()


class UsLayoutLinkTests(unittest.TestCase):
    def test_short_company_name_strips_listing_suffixes(self):
        self.assertEqual(app.short_company_name(
            "Takeda Pharmaceutical Company Limited American Depositary Shares "
            "(each representing 1/2 of a share of Common Stock)"),
            "Takeda Pharmaceutical Company Limited")
        self.assertEqual(app.short_company_name("Alphabet Inc. Class A Common Stock"), "Alphabet Inc.")
        self.assertEqual(app.short_company_name("Strategy"), "Strategy")

    def test_result_names_link_to_stock_page(self):
        self.assertIn('function companyCell(s){return `<a class="res-co" href="${stockDetailHref(s)}">', app.PAGE)
        self.assertIn("<span class='sc-l'><a href='\" + stockDetailHref(s)", app.PAGE)
        self.assertIn('<a class="ind-stock" href="/stock?code=${encodeURIComponent(stock.symbol)}">', app.PAGE)
        self.assertIn("pages.has(String(r.symbol).toUpperCase())", app.PAGE)
        self.assertIn(".res-wide td:has(a[href*=\"stock\"])", app.PAGE)


class UsCanslimSignalTests(unittest.TestCase):
    def test_signals_use_daily_rs_and_market_filter(self):
        rules = dict(app.US_CANSLIM_RULES, n_window=5, l_days=3, l_rs_min=60, m_ma=3,
                     exit_trail_days=5, exit_fast_ma=2, exit_slow_ma=3)
        dates = ["2026-01-%02d" % (i + 1) for i in range(14)]
        strong = [10, 10, 10, 11, 12, 13, 14, 12.5, 12, 12, 13, 14, 15, 16]
        weak = [20 - i * 0.2 for i in range(14)]
        hist = {"AAA": list(zip(dates, strong)), "BBB": list(zip(dates, weak)),
                "CCC": list(zip(dates, [15] * 14))}
        up_index = {d: 100 + i for i, d in enumerate(dates)}
        out = app._us_canslim_signals(["AAA", "BBB"], hist, up_index, rules)
        self.assertTrue(out["AAA"])
        self.assertIsNone(out["AAA"][0]["exit"])
        self.assertEqual(out["BBB"], [])                       # RS 低，不會入場
        down_index = {d: 100 - i for i, d in enumerate(dates)}
        self.assertEqual(app._us_canslim_signals(["AAA"], hist, down_index, rules)["AAA"], [])

    def test_page_renders_entry_history(self):
        self.assertIn("function canslimSignals", app.PAGE)
        self.assertIn("${canslimExit(s)}${canslimSignals(s)}", app.PAGE)
        self.assertIn("入場紀錄（最近三次）", app.PAGE)


class UsStockLinkPrefixTests(unittest.TestCase):
    def test_js_stock_links_keep_us_prefix(self):
        # 根目錄 /stock 會 301 到台股；JS 組的連結不會被閘道改寫，必須自帶 /us。
        self.assertIn('MARKET_BASE+"/stock?code="', app.PAGE)
        self.assertNotIn('`/stock?code=${encodeURIComponent(s.symbol)}`', app.PAGE)
        self.assertIn("const href=stockDetailHref(s);", app.PAGE)
