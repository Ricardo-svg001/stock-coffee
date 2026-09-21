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

    def test_cbc_policy_panel_is_wired_into_homepage(self):
        self.assertIn('__CBC_POLICY_PANEL__', APP_SOURCE)
        self.assertIn('def _cbc_policy_panel_html():', APP_SOURCE)
        self.assertIn('def _cbc_policy_snapshot(force=False):', APP_SOURCE)
        self.assertIn('重貼現率', APP_SOURCE)
        self.assertIn('擔保放款融通利率', APP_SOURCE)
        self.assertIn('短期融通利率', APP_SOURCE)
        self.assertIn('定期存單未到期餘額', APP_SOURCE)
        self.assertIn('.cbc-policy-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}', APP_SOURCE)
        self.assertIn('@media(max-width:560px){.cbc-policy-panel{padding:16px}', APP_SOURCE)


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
