"""首頁手機排版：區塊順序與標題字級。"""
import re
import unittest

import app


class HomeMobileOrderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = app.app.test_client()
        cls.html = cls.client.get("/").get_data(as_text=True)

    def test_mobile_css_orders_index_industry_rs_then_more_data(self):
        """手機：指數 → 產業 → RS → 更多數據 → 聯準會。"""
        mobile = re.search(
            r"/\* 手機首頁：[^*]+\*/\s*"
            r"\.home-dashboard\{display:flex;flex-direction:column;gap:15px\}(.*?)(?=@media\(max-width:560px\))",
            self.html,
            re.S,
        )
        self.assertIsNotNone(mobile, "missing mobile home order CSS")
        block = mobile.group(0)
        self.assertIn("display:flex", block)
        self.assertIn("flex-direction:column", block)
        for selector, order in (
            (".home-dashboard .market-chart-card", "1"),
            (".home-dashboard .home-action-panel", "3"),
            (".home-dashboard .home-industry", "2"),
            (".home-dashboard .fed-policy-panel", "8"),
        ):
            self.assertRegex(
                block,
                re.escape(selector) + r"\{[^}]*order:" + order,
                msg=f"{selector} should be order:{order}",
            )

    def test_home_section_titles_are_bold_and_larger(self):
        self.assertIn("納斯達克指數", self.html)
        self.assertIn("產業速報", self.html)
        self.assertNotIn("近期選股環境", self.html)
        self.assertRegex(self.html, r"\.island-shortcut>b\{display:block;font:800 22px")
        self.assertRegex(self.html, r"\.hs-head b \{[^}]*font-size:22px[^}]*font-weight:800")
        self.assertRegex(self.html, r"\.market-data-card h2\{[^}]*font:800 22px")
        self.assertRegex(self.html, r"\.home-industry-head h2\{[^}]*font:800 22px")
        self.assertRegex(self.html, r"\.fed-policy-head h2\{[^}]*font:800 22px")
        self.assertIn(".island-shortcut>span{", self.html)
        self.assertIn("hs-meta", self.html)
        self.assertNotIn("強勢股篩選：今天沒有符合條件", self.html)

    def test_fed_panel_matches_nearby_island_shell(self):
        """聯準會區塊外殼需與附近 market-data-card 同色、同圓角、無 .card 邊框。"""
        self.assertIn('class="fed-policy-panel"', self.html)
        self.assertNotIn('class="card fed-policy-panel"', self.html)
        self.assertRegex(
            self.html,
            r"\.market-data-card,\.fed-policy-panel,[^\{]*\{[^}]*background:var\(--foam\)",
        )
        self.assertRegex(
            self.html,
            r"\.market-chart-card,\.market-data-card,\.fed-policy-panel\{[^}]*padding:16px",
        )


if __name__ == "__main__":
    unittest.main()
