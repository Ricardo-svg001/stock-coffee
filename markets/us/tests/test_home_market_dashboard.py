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






    def test_home_breadth_link_does_not_require_snapshot(self):
        with mock.patch.object(app, "get_ma_breadth_snapshot", side_effect=AssertionError("homepage should not read old breadth snapshot")):
            html = app._home_market_dashboard_html()
        self.assertIn("https://www.thetrading.tools/stocks-above-moving-average", html)
        self.assertIn("美股全市場寬度", html)
        self.assertNotIn('class="breadth-bar"', html)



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
        self.assertIn("更多市場數據", html)
        self.assertNotIn("market-now-read", html)
        self.assertNotIn("#home:not(.market-data-view) .market-chart-card", html)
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
