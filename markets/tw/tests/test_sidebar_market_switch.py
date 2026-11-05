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

    def test_member_status_sits_under_the_daily_menu_copy(self):
        start = APP_SOURCE.index('<nav id="sidebar">')
        sidebar = APP_SOURCE[start:APP_SOURCE.index('</nav>', start)]
        status = sidebar.index('id="scMemberStatus"')
        today = sidebar.index('data-i18n="nav.sec.today"')

        self.assertIn('id="scMemberAvatar"', sidebar)
        self.assertIn('id="scMemberName"', sidebar)
        self.assertIn('id="scMemberDetail"', sidebar)
        self.assertIn('class="member-status"', sidebar)
        self.assertLess(sidebar.index('data-i18n="nav.menu.sub"'), status)
        self.assertLess(status, today)

    def test_menu_items_follow_the_us_cafe_order(self):
        start = APP_SOURCE.index('<nav id="sidebar">')
        sidebar = APP_SOURCE[start:APP_SOURCE.index('</nav>', start)]
        labels = [
            "今日市場",
            "美股咖啡館",
            "強勢股篩選",
            "產業分析",
            "飆股結構",
            "拉回篩選",
            "RS 指數",
            "CAN SLIM",
            "主動式 ETF 報酬",
            "文章區",
            "均線扣抵法",
            "利率與購買力",
            "正 2 逐月績效",
            "風控管理",
            "長期成長股",
            "我的績效",
            "外觀",
            "關於我",
            "安裝手機 App",
        ]
        positions = [sidebar.index(label) for label in labels]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn('href="/alerts"', sidebar)
        self.assertLess(sidebar.index('href="/pullback"'), sidebar.index('href="/pro/rs"'))
        self.assertLess(sidebar.index('href="/pro/rs"'), sidebar.index('href="/active-etfs"'))
        self.assertLess(sidebar.index('href="/active-etfs"'), sidebar.index('data-i18n="nav.sec.learn"'))
        self.assertLess(sidebar.index('id="menuThemeBtn"'), sidebar.index('href="/about"'))
        self.assertNotIn("支持本站", sidebar)


if __name__ == "__main__":
    unittest.main()
