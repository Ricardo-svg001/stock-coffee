import unittest
from pathlib import Path


APP_SOURCE = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")


class HomeIslandLayoutTests(unittest.TestCase):
    def test_industry_panel_matches_dynamic_strong_stock_width(self):
        self.assertIn(
            '.home-dashboard .home-industry{box-sizing:border-box;'
            'width:100%;max-width:none;margin:0 0 14px;justify-self:stretch}',
            APP_SOURCE,
        )
        self.assertIn(
            "Never cap this panel with a fixed size; it must expand with the user's desktop viewport.",
            APP_SOURCE,
        )
        self.assertIn('<details class="card home-industry" id="homeIndustryFold">', APP_SOURCE)
        self.assertNotIn('id="homeIndustryFold" open', APP_SOURCE)
        self.assertIn("產業速報", APP_SOURCE)
        self.assertNotIn(
            "#home:not(.market-data-view) .home-industry",
            APP_SOURCE,
        )
        shortcuts = APP_SOURCE[
            APP_SOURCE.find('class="home-shortcuts"'):APP_SOURCE.find("support-cafe-card")
        ]
        self.assertNotIn("飆股結構", shortcuts)

    def test_cbc_policy_panel_is_collapsed_chart_with_official_data_fallback(self):
        self.assertIn('__CBC_POLICY_PANEL__', APP_SOURCE)
        self.assertIn('def _cbc_policy_panel_html():', APP_SOURCE)
        self.assertIn('def _cbc_policy_snapshot(force=False):', APP_SOURCE)
        self.assertIn('<details class="cbc-policy-panel"', APP_SOURCE)
        self.assertNotIn('<details class="cbc-policy-panel" open', APP_SOURCE)
        self.assertIn('rate_history', APP_SOURCE)
        self.assertIn('https://www.cbc.gov.tw/tw/lp-640-1.html', APP_SOURCE)
        self.assertIn('function setupCbcPolicyHome(){', APP_SOURCE)
        self.assertIn('function drawCbcPolicyChart(days,history){', APP_SOURCE)
        self.assertIn('data-cbc-days="93"', APP_SOURCE)
        self.assertIn('data-cbc-days="365"', APP_SOURCE)
        self.assertIn('data-cbc-days="1095"', APP_SOURCE)
        self.assertIn('央行政策利率走勢', APP_SOURCE)
        self.assertIn('重貼現率', APP_SOURCE)
        self.assertIn('擔保放款融通利率', APP_SOURCE)
        self.assertIn('短期融通利率', APP_SOURCE)
        self.assertIn('定期存單未到期餘額', APP_SOURCE)
        self.assertIn('cd_history', APP_SOURCE)
        self.assertIn('function drawCbcCdChart(days,history){', APP_SOURCE)
        self.assertIn('data-cbc-cd-days="93"', APP_SOURCE)
        self.assertIn('data-cbc-cd-days="365"', APP_SOURCE)
        self.assertIn('data-cbc-cd-days="1095"', APP_SOURCE)
        self.assertIn('定期存單未到期餘額走勢', APP_SOURCE)
        self.assertIn('lp-1163-1-%d-20.html', APP_SOURCE)
        self.assertIn('cached.get("rate_history") and cached.get("cd_history")', APP_SOURCE)
        self.assertIn('歷史補建允許部分成功', APP_SOURCE)
        self.assertIn('不讓一個網路錯誤把已建立的歷史全部丟掉', APP_SOURCE)
        self.assertIn("scale(.6)", APP_SOURCE)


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
