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


if __name__ == "__main__":
    unittest.main()
