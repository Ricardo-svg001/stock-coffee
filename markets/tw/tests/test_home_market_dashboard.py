import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


class HomeMarketDashboardTest(unittest.TestCase):
    def setUp(self):
        self.old_cache_dir = app.CACHE_DIR
        self.tmp = tempfile.TemporaryDirectory()
        app.CACHE_DIR = self.tmp.name

    def tearDown(self):
        app.CACHE_DIR = self.old_cache_dir
        self.tmp.cleanup()

    def test_mean_uses_arithmetic_average(self):
        self.assertEqual(app._return_mean([1, 2, 3, 4]), 2.5)
        self.assertIsNone(app._return_mean([]))

    def test_quartiles_use_linear_interpolation(self):
        self.assertEqual(app._return_quartiles([1, 2, 3, 4]), (1.75, 3.25))
        self.assertEqual(app._return_quartiles([]), (None, None))

    def test_stddev_uses_sample_formula(self):
        self.assertAlmostEqual(app._return_stddev([1, 2, 3, 4]), (5 / 3) ** 0.5)
        self.assertIsNone(app._return_stddev([1]))
        self.assertIsNone(app._return_stddev([]))

    def test_skew_kurt_require_eight_samples(self):
        self.assertEqual(app._return_skew_kurt([1, 2, 3, 4, 5, 6, 7]), (None, None))
        skew, kurt = app._return_skew_kurt([1, 2, 3, 4, 5, 6, 7, 20])
        self.assertIsNotNone(skew)
        self.assertIsNotNone(kurt)
        self.assertGreater(skew, 0)
        self.assertEqual(app._skew_reading(0.1), ("大致對稱", "Roughly symmetric"))
        self.assertEqual(app._skew_reading(0.5)[0], "偏暴漲")
        self.assertEqual(app._skew_reading(-1.2)[0], "明顯偏暴跌")

    def test_dashboard_shows_quartiles_only_when_cached(self):
        app._save_cache("breadth_ma_v3.json", {
            "recent_returns": {"as_of": "2026-09-01", "rows": [
                {"days": 20, "base": 4, "winners": 2, "win_pct": 50,
                 "median_return": 2.5, "mean_return": 4.1,
                 "q1_return": -1.25, "q3_return": 6.75,
                 "std_return": 4.25, "iqr_return": 8.0,
                 "skew_return": 0.68, "kurt_return": 2.41},
                {"days": 60, "base": 4, "winners": 3, "win_pct": 75,
                 "median_return": 8.5},
            ]},
        })
        html = app._home_market_dashboard_html()
        self.assertIn("中位報酬", html)
        self.assertIn("+2.50%", html)
        self.assertIn("平均報酬", html)
        self.assertIn("Mean return", html)
        self.assertIn("+4.10%", html)
        self.assertEqual(html.count("平均報酬"), 1)
        self.assertEqual(html.count("market-return-med-item"), 3)
        self.assertIn("market-return-med-item", app.PAGE)
        self.assertIn(
            ".market-return-med{border-left:1px solid var(--grounds);text-align:right;"
            "display:flex;flex-direction:column;justify-content:center;gap:10px}",
            app.PAGE)
        self.assertIn("報酬四分位區間", html)
        for quartile in ("Q1", "Q2", "Q3", "Q4"):
            self.assertIn(quartile, html)
        for boundary in ("≤ -1.25%", "-1.25%～+2.50%", "+2.50%～+6.75%", "≥ +6.75%"):
            self.assertIn(boundary, html)
        self.assertEqual(html.count("market-return-quartiles"), 1)
        self.assertIn("報酬標準差", html)
        self.assertIn("σ 4.25%", html)
        self.assertIn("個股報酬離散程度", html)
        self.assertEqual(html.count("market-return-stddev"), 1)
        std_tip = "把 300 檔的報酬攤開，看大家離「平均那檔」有多遠。數字愈大，檔與檔之間愈不齊。"
        self.assertIn(std_tip, html)
        self.assertIn(
            'class="market-return-stddev" tabindex="0" title="%s" aria-label="%s"'
            % (std_tip, std_tip),
            html)
        self.assertIn(".market-return-stddev:hover>.market-return-tip", app.PAGE)
        self.assertIn(".market-return-stddev:focus>.market-return-tip", app.PAGE)
        self.assertIn(".market-return-stddev:focus-within>.market-return-tip", app.PAGE)
        self.assertIn(".market-return-stddev{position:relative;cursor:help;display:grid;", app.PAGE)
        self.assertIn("market-return-moments", html)
        self.assertIn("一般波動", html)
        self.assertIn("8.00%", html)
        self.assertIn("峰度", html)
        self.assertIn("+2.41", html)
        self.assertIn('data-kurtosis-guide="1"', html)
        self.assertIn("偏態", html)
        self.assertIn("偏暴漲", html)
        self.assertIn("點擊查看 Excess Kurtosis 判讀表", html)
        self.assertIn("極端行情比較偏向暴漲還是暴跌", html)
        self.assertEqual(html.count("market-return-moments"), 1)
        self.assertIn("market-return-grid", html)
        self.assertIn("market-breadth-card", html)
        # 期間按鈕改由 K 棒元件在前端產生（1 個月／3 個月／半年／1 年），3 年已移除。
        self.assertNotIn("3年", html)
        self.assertIn('id="homeIndexChart"', html)

    def test_mobile_stddev_text_is_centered(self):
        self.assertIn(
            '.market-return-stddev{grid-template-columns:1fr;grid-template-areas:"label" "value" "hint";justify-items:center;text-align:center',
            app.PAGE)

    def test_mobile_return_cards_match_us_layout(self):
        """≤560 與美股同：單欄卡片、統計列維持左右；勿被 ≤760 覆寫成兩欄／直向堆疊。"""
        self.assertIn(
            ".market-now-grid,.market-return-grid,.breadth-grid { grid-template-columns:1fr; }"
            ".market-return-stats{grid-template-columns:minmax(0,1fr) 108px}",
            app.PAGE,
        )
        self.assertNotIn(
            ".market-return-grid{grid-template-columns:1fr 1fr}"
            ".market-return-stats{grid-template-columns:1fr}",
            app.PAGE,
        )
        self.assertNotIn(".market-return-quartiles{display:none}", app.PAGE)

    def test_kurtosis_guide_dialog_is_wired(self):
        self.assertIn('id="kurtosisGuideDialog"', app.PAGE)
        self.assertIn("Excess Kurtosis", app.PAGE)
        self.assertIn("kurtosis-guide-list", app.PAGE)
        self.assertIn("kurtosis-guide-row", app.PAGE)
        self.assertIn("正常／不明顯", app.PAGE)
        self.assertIn("尾部沒有特別突出", app.PAGE)
        self.assertIn("開始有厚尾", app.PAGE)
        self.assertIn("厚尾明顯", app.PAGE)
        self.assertIn("極端行情明顯", app.PAGE)
        self.assertIn("極端行情非常突出", app.PAGE)
        self.assertIn('id="kurtosisGuideOk"', app.PAGE)
        self.assertIn("[data-kurtosis-guide]", app.PAGE)
        # 對齊首頁行情卡：白底卡片＋泡沫色列
        self.assertIn("background:#FFF;color:var(--espresso)", app.PAGE)
        self.assertNotIn(".kurtosis-guide-table td span{display:block", app.PAGE)


    def test_sample_copy_uses_listed_plus_otc_top_300_not_incomplete_closes(self):
        app._save_cache("breadth_ma_v3.json", {
            "recent_returns": {"as_of": "2026-09-01", "rows": [
                {"days": 20, "base": 300, "winners": 125, "win_pct": 41.7,
                 "median_return": -1.1},
                {"days": 60, "base": 300, "winners": 104, "win_pct": 34.7,
                 "median_return": 2.0},
            ]},
        })
        html = app._home_market_dashboard_html()
        self.assertIn("上市＋上櫃合併後的市值前 300", html)
        self.assertIn("上漲家數分母就是這個 300", html)
        self.assertIn("市值前 300 檔中位報酬", html)
        self.assertNotIn("完整 20／60 日收盤", html)
        self.assertIn("market-return-sample", html)
        self.assertIn("展開今日市場", app.PAGE)
        self.assertIn("/article/recent-stock-selection-market-guide", html)
        zh, en = app._complete_close_sample_copy(300, 300)
        self.assertEqual(zh, "股票池是上市＋上櫃合併後的市值前 300；上漲家數分母就是這個 300")
        self.assertIn("listed plus OTC top 300", en)
        zh2, _en2 = app._complete_close_sample_copy(249, 249)
        self.assertIn("上漲家數分母目前為 249", zh2)
        self.assertIn("新上市、停牌或歷史不足", zh2)
        zh3, _en3 = app._complete_close_sample_copy(249, 240)
        self.assertIn("20 日分母 249", zh3)
        self.assertIn("60 日分母 240", zh3)
        self.assertNotIn("完整 20 日收盤", zh3)


    def test_first_fold_hides_deeper_stats_until_expanded(self):
        page = app.PAGE
        self.assertIn(
            "#home:not(.market-data-view) .market-now-read,#home:not(.market-data-view) .market-home-links,#home:not(.market-data-view) .market-returns-card,#home:not(.market-data-view) .market-breadth-card,#home:not(.market-data-view) #marketDetails{display:none!important}",
            page,
        )
        self.assertNotIn(
            "#home:not(.market-data-view) .market-now-hero,#home:not(.market-data-view) .market-breadth-card,#home:not(.market-data-view) #baroBox{display:none!important}",
            page,
        )
        self.assertIn('id="marketViewBtn"', page)
        self.assertIn('data-i18n="nav.sec.picks">選股</div>', page)
        self.assertIn('data-i18n="nav.sec.learn">教學</div>', page)
        self.assertIn('class="nav-more"', page)
        self.assertIn('data-i18n="nav.tab.picks">選股</span>', page)
        self.assertIn('data-tab="search" href="/search"', page)
        self.assertIn('id="appMoreBtn" data-tab="more"', page)
        self.assertIn("market-now-read", page)
        self.assertNotIn("#home:not(.market-data-view) .home-action-panel .home-actions{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}", page)
        self.assertLess(page.find("home-action-panel"), page.find('id="marketViewBtn"'))
        self.assertLess(page.find('id="marketViewBtn"'), page.find('class="card home-industry"'))


    def test_winsorized_kurtosis_names_outliers(self):
        values = [1.0] * 97 + [80.0, 90.0, 100.0]
        clipped, lo, hi = app._winsorize_bounds(values)
        self.assertIsNotNone(clipped)
        self.assertLess(hi, 100)
        _skew, raw = app._return_skew_kurt(values)
        _sw, winsor = app._return_skew_kurt(clipped)
        self.assertGreater(raw, winsor)
        n_out, top = app._named_return_outliers(
            [("2330", 1.0)] * 97 + [("6488", 80.0), ("2454", 90.0), ("6669", 100.0)],
            {"6488": "環球晶", "2454": "聯發科", "6669": "緯穎"}, lo, hi)
        self.assertGreaterEqual(n_out, 1)
        self.assertEqual(top[0]["code"], "6669")
        html = app._kurtosis_moment_html({
            "kurt_return": 42.0,
            "kurt_winsor_return": 3.2,
            "kurt_outlier_n": 3,
            "kurt_outliers": [{"code": "6669", "name": "緯穎", "ret": 100.0}],
        })
        self.assertIn("截尾峰度", html)
        self.assertIn("緯穎", html)
        self.assertIn("+3.20", html)


    def test_screener_titles_toolbar_and_empty_structure_column(self):
        page = app.PAGE
        self.assertIn('data-i18n="p1.title">強勢股篩選</h2>', page)
        self.assertIn('data-i18n="nav.screen">強勢股篩選</b>', page)
        self.assertIn('data-i18n="nav.tab.picks">選股</span>', page)
        self.assertNotIn("觀察清單策略", page)
        self.assertNotIn(">找強勢股<", page)
        self.assertIn("function rfGroup(", page)
        self.assertIn('.resfilter .rfgroup', page)
        self.assertIn("function structureColumnWanted(", page)
        self.assertIn("const showStructure = structureColumnWanted(j.results, true);", page)
        self.assertIn("function industryRankLabel(", page)
        self.assertIn("if(!positive) return '第'+rank;", page)
        self.assertIn(".res-wide table { width:100%; min-width:0;", page)
        self.assertNotIn(".res-wide table { width:max-content; min-width:100%; }", page)
        self.assertIn("#p1 .res-wide table,#p3 .res-wide table{table-layout:fixed}", page)
        self.assertIn(
            "width:9.75rem;text-align:right;font-variant-numeric:tabular-nums",
            page,
        )
        self.assertIn("function whySelected(", page)
        self.assertIn("function momentumCommonKey(", page)
        self.assertIn("resfilter-more", page)
        self.assertIn("t('col.why','為什麼入選')", page)
        self.assertIn("t('flt.more','更多條件')", page)
        self.assertIn("tbody class=\"res-pair\"", page)
        self.assertIn("body::before", page)
        self.assertIn(".res-cafe", page)
        self.assertNotIn("<th>RS60</th>", page)


if __name__ == "__main__":
    unittest.main()


class TaiexKlineDataTest(unittest.TestCase):
    def test_rows_merge_close_with_open_and_turnover(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(app, "CACHE_DIR", tmp):
            app._save_cache("taiex.json", {"2026-11-09": 28000.0, "2026-11-10": 28100.5})
            app._save_cache(app.TAIEX_OHLCV_CACHE, {"2026-11-10": [27950.0, 28100.5, 4321.5]})
            rows = app.taiex_kline_rows()
        self.assertEqual(rows, [["2026-11-09", 28000.0, None, None],
                                ["2026-11-10", 28100.5, 4321.5, 27950.0]])

    def test_refresh_falls_back_to_twse_and_rejects_implausible_turnover(self):
        import tempfile
        from unittest import mock

        class R:
            def json(self):
                return {"data": [{"date": "2026-11-10", "open": 1, "close": 2, "Trading_money": 5}]}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(app, "CACHE_DIR", tmp), \
                mock.patch.object(app.requests, "get", return_value=R()), \
                mock.patch.object(app, "_taiex_ohlcv_from_twse",
                                  return_value={"2026-11-10": [27950.0, 28100.5, 4321.5]}) as twse:
            app._save_cache("taiex.json", {"2026-11-10": 28100.5})
            got = app.refresh_taiex_ohlcv()
        twse.assert_called_once()
        self.assertEqual(got["2026-11-10"], [27950.0, 28100.5, 4321.5])

    def test_home_order_and_volume_reading(self):
        page = app.PAGE
        self.assertIn(".home-dashboard .market-chart-card{order:6}", page)
        self.assertIn(".home-dashboard .home-industry{order:7}.home-dashboard .home-action-panel{order:8}", page)
        self.assertIn("[21,en?'1M':'1 個月']", page)
        self.assertIn("可推測成交量萎縮", page)
        self.assertIn("可確認成交量放大", page)
