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
        app._save_cache(app.MARKET_COUNT_CACHE, {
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
        breadth = {"date": "2026-09-01", "rows": [
            {"period": 50, "pct": 55},
            {"period": 150, "pct": 60},
            {"period": 200, "pct": 65},
        ]}
        with mock.patch.object(app, "get_ma_breadth_snapshot", return_value=breadth):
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
        self.assertEqual(html.count("market-return-moments"), 1)
        self.assertIn("market-return-grid", html)
        self.assertIn("market-breadth-card", html)
        self.assertIn("半年線", html)
        self.assertNotIn("中長期", html)
        self.assertIn("https://www.thetrading.tools/stocks-above-moving-average", html)
        self.assertIn('class="market-breadth-button"', html)
        self.assertIn(".market-breadth-card .market-breadth-button{display:flex", app.PAGE)
        self.assertIn(".market-breadth-card .market-breadth-button:visited{color:#fff", app.PAGE)
        self.assertIn('rel="noopener noreferrer"', html)
        self.assertNotIn("半年線（150MA）", html)
        for label in ("季線（50MA）", "半年線（100MA）", "年線（200MA）"):
            self.assertIn(label, html)

    def test_home_breadth_link_does_not_require_snapshot(self):
        with mock.patch.object(app, "get_ma_breadth_snapshot", side_effect=AssertionError("homepage should not read old breadth snapshot")):
            html = app._home_market_dashboard_html()
        self.assertIn("https://www.thetrading.tools/stocks-above-moving-average", html)
        self.assertIn("美股全市場寬度", html)
        self.assertNotIn('class="breadth-bar"', html)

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
        self.assertIn("background:#FFF;color:var(--espresso)", app.PAGE)
        self.assertNotIn(".kurtosis-guide-table td span{display:block", app.PAGE)

    def test_sample_copy_uses_top_300_universe_not_incomplete_closes(self):
        app._save_cache(app.MARKET_COUNT_CACHE, {
            "recent_returns": {"as_of": "2026-09-01", "rows": [
                {"days": 20, "base": 300, "winners": 150, "win_pct": 50.0,
                 "median_return": 1.2},
                {"days": 60, "base": 300, "winners": 160, "win_pct": 53.3,
                 "median_return": 3.1},
            ]},
        })
        breadth = {"date": "2026-09-01", "rows": [
            {"period": 50, "pct": 55},
            {"period": 150, "pct": 60},
            {"period": 200, "pct": 65},
        ]}
        with mock.patch.object(app, "get_ma_breadth_snapshot", return_value=breadth):
            html = app._home_market_dashboard_html()
        self.assertIn("股票池是美股市值前 300", html)
        self.assertIn("上漲家數分母就是這個 300", html)
        self.assertIn("市值前 300 檔中位報酬", html)
        self.assertNotIn("完整 20／60 日收盤", html)
        self.assertIn("market-return-sample", html)
        self.assertIn("/article/us-recent-stock-selection-market-guide", html)
        zh, en = app._complete_close_sample_copy(300, 300)
        self.assertEqual(zh, "股票池是美股市值前 300；上漲家數分母就是這個 300")
        self.assertIn("U.S. top 300", en)
        zh2, _en2 = app._complete_close_sample_copy(298, 298)
        self.assertIn("上漲家數分母目前為 298", zh2)
        self.assertIn("停牌或歷史不足", zh2)

    def test_industry_rank_label_is_neutral_when_return_not_positive(self):
        self.assertEqual(app._industry_rank_label(0, 1.2, "zh"), "近期最強")
        self.assertEqual(app._industry_rank_label(2, -0.36, "zh"), "第3")
        self.assertEqual(app._industry_rank_label(2, 0, "zh"), "第3")
        self.assertEqual(app._industry_rank_label(2, -0.36, "en"), "#3")
        self.assertIn("function industryRankLabel(", app.PAGE)
        self.assertIn('if(!positive) return "第"+rank;', app.PAGE)

    def test_screener_titles_toolbar_and_empty_structure_column(self):
        page = app.PAGE
        self.assertIn('data-i18n="p1.title">強勢股篩選</h2>', page)
        self.assertIn('data-i18n="p1.title">強勢股篩選</b>', page)
        self.assertIn('data-i18n="nav.tab.picks">選股</span>', page)
        self.assertNotIn(">找強勢股<", page)
        self.assertIn("function rfGroup(", page)
        self.assertIn(".resfilter .rfgroup", page)
        self.assertIn("function structureColumnWanted(", page)
        self.assertIn("structureColumnWanted(lastRows, !!($(\"#structureHistory1\")", page)
        self.assertIn(".res-wide table { width:100%; min-width:0;", page)
        self.assertNotIn(".res-wide table { width:max-content; min-width:100%; }", page)
        self.assertIn("function whySelected(", page)
        self.assertIn("function momentumCommonKey(", page)
        self.assertIn("resfilter-more", page)
        self.assertIn('t("th.why","為什麼入選")', page)
        self.assertIn('t("flt.more","更多條件")', page)
        self.assertIn("tbody class='res-pair'", page)
        self.assertIn("body::before", page)
        self.assertIn(".res-cafe", page)
        self.assertIn("class=\"screen-grid\"", page)

    def test_mobile_stddev_text_is_centered(self):
        self.assertIn(
            '.market-return-stddev{grid-template-columns:1fr;grid-template-areas:"label" "value" "hint";justify-items:center;text-align:center',
            app.PAGE)

    def test_home_breadth_uses_50_150_200_moving_averages(self):
        self.assertEqual(app.SNAP_MAS, ((50, "50MA"), (150, "150MA"), (200, "200MA")))
        history = [["2026-%03d" % day, float(day)] for day in range(1, 201)]
        result = app.build_ma_breadth_snapshot(
            universe=[{"symbol": "TEST"}], histories={"TEST": history})
        self.assertEqual([row["period"] for row in result["rows"]], [50, 150, 200])
        self.assertEqual([row["base"] for row in result["rows"]], [1, 1, 1])

    def test_liquidity_chart_has_four_period_buttons(self):
        app._save_cache(app.FED_POLICY_CACHE_FILE, {"liquidity_history": {}})
        html = app._fed_policy_panel_html()
        for days in (92, 183, 365, 1096):
            self.assertIn('data-liquidity-days="%d"' % days, html)
        self.assertIn("3個月", html)
        self.assertIn("6個月", html)
        self.assertIn("1年", html)
        self.assertIn("3年", html)

    def test_liquidity_chart_preserves_ratio_and_removes_mobile_blank_space(self):
        with open(app.__file__, encoding="utf-8") as source_file:
            source = source_file.read()
        self.assertIn("W=900,H=220,L=72,R=22", source)
        self.assertNotIn("H=compact?180:220", source)
        self.assertIn("#liquidityChart{min-height:0}", source)
        self.assertNotIn("data-liquidity-key", source)

    def test_home_islands_keep_full_menu_and_liquidity_fold(self):
        html = app.PAGE
        self.assertIn('id="topBrand"', html)
        self.assertIn("home-shortcuts", html)
        self.assertIn("island-shortcut", html)
        self.assertIn("bpromise", html)
        self.assertIn('href="/pro/rs"', html)
        self.assertIn('data-page="p7"', html)
        self.assertIn('id="marketViewBtn"', html)
        self.assertIn("展開市場狀態", html)
        self.assertIn("market-now-read", html)
        self.assertIn("#home:not(.market-data-view) .market-chart-card", html)
        self.assertNotIn("#home:not(.market-data-view) .home-industry", html)
        self.assertIn('<details class="card home-industry" id="homeIndustryFold" open>', html)
        shortcuts = html[html.find('class="home-shortcuts"'):html.find("support-cafe-card")]
        self.assertNotIn("飆股結構", shortcuts)
        self.assertNotIn("/breakout-structure", shortcuts)
        self.assertIn("#home:not(.market-data-view) #marketDetails", html)
        self.assertNotIn("#home:not(.market-data-view) .fed-policy-panel{display:none!important}", html)
        self.assertIn("class=\"nav-more\"", html)
        self.assertLess(html.find("home-action-panel"), html.find('id="marketViewBtn"'))
        self.assertLess(html.find('id="marketViewBtn"'), html.find('class="card home-industry"'))


if __name__ == "__main__":
    unittest.main()
