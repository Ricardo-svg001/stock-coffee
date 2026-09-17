import unittest
from pathlib import Path


APP_SOURCE = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")


class SupportAndIndustryLayoutTests(unittest.TestCase):
    def test_support_flow_stays_on_buy_me_a_coffee(self):
        self.assertIn('https://buymeacoffee.com/stock.coffee', APP_SOURCE)
        self.assertIn('BUY_ME_A_COFFEE_URL = _buy_me_a_coffee_url()', APP_SOURCE)
        self.assertIn('html_escape(BUY_ME_A_COFFEE_URL, quote=True)', APP_SOURCE)
        self.assertGreaterEqual(
            APP_SOURCE.count('target="_blank" rel="noopener noreferrer"'), 3
        )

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

    def test_taiwan_cafe_link_is_directly_below_support(self):
        sidebar = APP_SOURCE[
            APP_SOURCE.index('<nav id="sidebar">'):APP_SOURCE.index('</nav>')
        ]
        support = sidebar.index('class="navitem nav-support"')
        taiwan_cafe = sidebar.index('href="__TW_URL__"')
        picks = sidebar.index('<div class="nav-section"><span class="q-zh">選股')
        self.assertLess(support, taiwan_cafe)
        self.assertLess(taiwan_cafe, picks)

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


if __name__ == "__main__":
    unittest.main()
