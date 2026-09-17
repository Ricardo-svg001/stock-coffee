import unittest
from pathlib import Path


APP_SOURCE = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")


class SidebarMarketSwitchTests(unittest.TestCase):
    def test_us_cafe_link_is_directly_below_support(self):
        sidebar = APP_SOURCE[
            APP_SOURCE.index('<nav id="sidebar">'):APP_SOURCE.index('</nav>')
        ]
        support = sidebar.index('class="navitem nav-support"')
        us_cafe = sidebar.index('href="__US_CAFE_URL__"')
        picks = sidebar.index('<div class="nav-section" data-i18n="nav.sec.picks">')
        self.assertLess(support, us_cafe)
        self.assertLess(us_cafe, picks)


if __name__ == "__main__":
    unittest.main()
