import unittest
from pathlib import Path


APP_SOURCE = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")


class SupportAndIndustryLayoutTests(unittest.TestCase):
    def test_support_flow_stays_on_buy_me_a_coffee(self):
        self.assertIn('https://buymeacoffee.com/stock.coffee', APP_SOURCE)
        self.assertIn('BUY_ME_A_COFFEE_URL = _buy_me_a_coffee_url()', APP_SOURCE)
        self.assertIn('html_escape(BUY_ME_A_COFFEE_URL, quote=True)', APP_SOURCE)
        self.assertGreaterEqual(
            APP_SOURCE.count('target="_blank" rel="noopener noreferrer"'), 2
        )
        self.assertIn('class="support-cafe-link"', APP_SOURCE)
        self.assertIn('☕ 支持本站 / Support', APP_SOURCE)

    def test_homepage_support_copy_and_palette_remain(self):
        self.assertIn('所有主要功能免費提供；支持完全自願，不影響任何功能、權限或投資建議。', APP_SOURCE)
        for color in ('#F3EBDD', '#8A4F2D', '#2F4A3A'):
            self.assertIn(color, APP_SOURCE)

    def test_home_industry_summary_matches_the_dynamic_strong_stock_width(self):
        self.assertIn(
            '.home-dashboard .home-industry{box-sizing:border-box;'
            'width:100%;max-width:none;margin:0 0 14px;justify-self:stretch}',
            APP_SOURCE,
        )
        self.assertIn(
            "Never cap this panel with a fixed size; it must expand with the user's desktop viewport.",
            APP_SOURCE,
        )

    def test_language_toggle_occupies_former_support_slot_above_taiwan_cafe(self):
        start = APP_SOURCE.index('<nav id="sidebar">')
        sidebar = APP_SOURCE[start:APP_SOURCE.index('</nav>', start)]
        lang = sidebar.index('id="menuLangBtn"')
        taiwan_cafe = sidebar.index('href="__TW_URL__"')
        picks = sidebar.index('<div class="nav-section"><span class="q-zh">選股')
        more = sidebar.index('class="nav-more"')
        self.assertEqual(sidebar.count('id="menuLangBtn"'), 1)
        self.assertIn('class="navitem menu-action nav-lang"', sidebar)
        self.assertIn("中文 / English", sidebar)
        self.assertNotIn("nav-support", sidebar)
        self.assertNotIn("支持本站", sidebar)
        self.assertNotIn("支持這家咖啡館", sidebar)
        self.assertLess(lang, taiwan_cafe)
        self.assertLess(taiwan_cafe, picks)
        self.assertLess(lang, more)

    def test_industry_filters_open_above_rankings_on_desktop(self):
        self.assertIn(
            '<details class="ind-filter-tools" id="indFilterTools" open>',
            APP_SOURCE,
        )
        self.assertIn('#pind>.card:nth-of-type(2){display:block}', APP_SOURCE)
        self.assertIn(
            '#pind>.card:nth-of-type(2) .ind-filter-tools'
            '{position:static;top:auto;width:100%;box-sizing:border-box}',
            APP_SOURCE,
        )


    def test_us_eps_consensus_tracking_and_stock_page(self):
        self.assertIn('NASDAQ_EPS_FORECAST = "https://api.nasdaq.com/api/analyst/{sym}/earnings-forecast"', APP_SOURCE)
        self.assertIn('def _parse_nasdaq_eps_forecast(payload, symbol):', APP_SOURCE)
        self.assertIn('def refresh_eps_forecasts(universe, batch_size=EPS_FORECAST_DAILY_BATCH):', APP_SOURCE)
        self.assertIn('EPS_FORECAST_DAILY_BATCH', APP_SOURCE)
        self.assertIn('PREFETCH_STATE["stage"] = "更新分析師 EPS 預估"', APP_SOURCE)
        self.assertIn('@app.route("/stock")', APP_SOURCE)
        self.assertIn('分析師 EPS 預估', APP_SOURCE)
        self.assertIn('私人研究資料', APP_SOURCE)
        self.assertIn("getIdToken()", APP_SOURCE)
        self.assertIn("/api/account/eps-forecast/", APP_SOURCE)
        self.assertIn("fetch('/api/account/config'", APP_SOURCE)
        self.assertNotIn("prefix+'/api/account/", APP_SOURCE)
        self.assertNotIn("const prefix=location.pathname.startsWith('/us/')", APP_SOURCE)
        self.assertIn("meta name='robots' content='noindex,nofollow'", APP_SOURCE)
        self.assertIn('Nasdaq Analyst Earnings Forecast', APP_SOURCE)
        self.assertNotIn('estimates = eps.get("estimates")', APP_SOURCE)


    def test_us_japan_yield_spread_chart_has_period_controls_and_hover(self):
        self.assertIn('function usJapanSpreadRows(usRows,jpRows){', APP_SOURCE)
        self.assertIn("row['spread'+tenor]", APP_SOURCE)
        self.assertIn("data-spread-days", APP_SOURCE)
        self.assertIn("US_JP_SPREAD_DAYS=756", APP_SOURCE.replace(" ", ""))
        self.assertIn("3個月", APP_SOURCE)
        self.assertIn("一年", APP_SOURCE)
        self.assertIn("三年", APP_SOURCE)
        self.assertIn("function setupSpreadHover(svg,rows){", APP_SOURCE)
        self.assertIn("美日利差", APP_SOURCE)
        self.assertIn("美債殖利率 − 日債殖利率", APP_SOURCE)



if __name__ == "__main__":
    unittest.main()
