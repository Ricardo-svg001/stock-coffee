import unittest
from pathlib import Path


APP_SOURCE = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")


class SidebarMarketSwitchTests(unittest.TestCase):
    def test_language_toggle_occupies_former_support_slot_above_us_cafe(self):
        start = APP_SOURCE.index('<nav id="sidebar">')
        sidebar = APP_SOURCE[start:APP_SOURCE.index('</nav>', start)]
        lang = sidebar.index('id="menuLangBtn"')
        us_cafe = sidebar.index('href="__US_CAFE_URL__"')
        picks = sidebar.index('<div class="nav-section" data-i18n="nav.sec.picks">')
        more = sidebar.index('class="nav-more"')
        self.assertEqual(sidebar.count('id="menuLangBtn"'), 1)
        self.assertIn('class="navitem menu-action nav-lang"', sidebar)
        self.assertIn("中文 / English", sidebar)
        self.assertNotIn("nav-support", sidebar)
        self.assertNotIn("支持本站", sidebar)
        self.assertLess(lang, us_cafe)
        self.assertLess(us_cafe, picks)
        self.assertLess(lang, more)


if __name__ == "__main__":
    unittest.main()
