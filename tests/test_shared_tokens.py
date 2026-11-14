"""台股與美股主頁的色票、字體與主題只在 static/tokens.css 定義一次，並由 gateway 注入。"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOKENS = (ROOT / "static/tokens.css").read_text(encoding="utf-8")
GATEWAY = (ROOT / "app.py").read_text(encoding="utf-8")
HOME_CSS = (ROOT / "static/cafe-home.css").read_text(encoding="utf-8")
PREFIX = (ROOT / "prefix.py").read_text(encoding="utf-8")
MARKETS = {m: (ROOT / f"markets/{m}/app.py").read_text(encoding="utf-8") for m in ("tw", "us")}


def _main_template(source):
    # 主頁模板的 <style> 從字型連結後開始，到第一個 </style> 為止。
    start = source.index("family=Space+Mono:wght@400;700&display=swap")
    return source[start:source.index("</style>", start)]


class SharedTokensTests(unittest.TestCase):
    def test_tokens_define_palette_fonts_themes_and_radius_scale(self):
        for name in ("--milk", "--foam", "--espresso", "--mocha", "--caramel-2", "--up", "--down",
                     "--font-head", "--font-body", "--font-num",
                     "--color-bg-card", "--color-text-primary", "--color-accent", "--color-up",
                     "--radius-inner", "--radius-element", "--radius-container", "--radius-page", "--radius-full"):
            self.assertRegex(TOKENS, re.escape(name) + r"\s*:", name)
        self.assertIn(':root:where([data-theme="d"])', TOKENS)

    def test_themes_come_after_island_so_dark_mode_still_wins(self):
        self.assertLess(TOKENS.index('[data-market="us"]'), TOKENS.index('[data-theme="d"]'))

    def test_island_palette_covers_us_mobile_too(self):
        island = TOKENS.index('[data-market="tw"],[data-market="us"]')
        media = TOKENS.rfind("@media", 0, island)
        self.assertTrue(media == -1 or TOKENS.index("}", media) < island, "island palette must not sit inside a media query")

    def test_mobile_shrinks_only_the_large_radii(self):
        block = TOKENS[TOKENS.index("@media(max-width:760px)"):]
        block = block[:block.index("}") + 1]
        self.assertIn("--radius-container:", block)
        self.assertIn("--radius-page:", block)
        self.assertNotIn("--radius-element", block)

    def test_market_pages_use_only_the_radius_scale(self):
        for market, source in MARKETS.items():
            self.assertNotRegex(source, r"border(?:-[a-z]+)*-radius\s*:\s*\d+(?:\.\d+)?px", market)

    def test_token_selectors_keep_root_specificity(self):
        # 個別頁面內嵌的 :root 排在後面，必須能覆寫本檔。
        self.assertNotRegex(TOKENS, r"(?m)^\s*html\[")

    def test_main_templates_no_longer_duplicate_the_palette(self):
        for market, source in MARKETS.items():
            css = _main_template(source)
            self.assertNotIn("--espresso:", css, market)
            self.assertNotIn('html[data-theme="c"]{--milk', css, market)

    def test_gateway_injects_tokens_for_both_markets(self):
        self.assertIn('extra_head=_tokens_head("tw")', GATEWAY)
        self.assertIn('extra_head=_tokens_head("us")', GATEWAY)
        self.assertIn("setAttribute('data-market','{market}')", GATEWAY)
        self.assertIn('/static/tokens.css?v=', GATEWAY)


    def test_themes_are_auto_b_d_and_dark(self):
        for market, source in MARKETS.items():
            self.assertIn("const CAFE_THEMES=['auto','b','d','dark'];", source, market)
            # 開機腳本在任何 CSS 前解析「跟隨系統」，避免深色模式先閃淺色。
            self.assertIn("['auto', 'b', 'd', 'dark'].includes(savedTheme)", source, market)
            self.assertIn("root.dataset.theme = choice === 'auto' ? (dark ? 'dark' : 'b') : choice;", source, market)
            self.assertIn("CAFE_DARK_MQ.addEventListener('change'", source, market)
            for choice in ("auto", "b", "d", "dark"):
                self.assertIn(f'data-theme-choice="{choice}"', source, (market, choice))
            self.assertNotIn('data-theme-choice="c"', source, market)
            self.assertNotRegex(source, r"data-theme=[\"']?c[\"']?\]", market)
        self.assertIn(':root:where([data-theme="dark"])', TOKENS)
        self.assertIn("color-scheme:dark", TOKENS)
        self.assertLess(TOKENS.index('[data-theme="d"]'), TOKENS.index('[data-theme="dark"]'))
        self.assertNotRegex(TOKENS, r'data-theme="c"')
        self.assertNotIn("data-theme=c", PREFIX)
        self.assertIn("html[data-theme=dark],html[data-theme=dark] body{background:#15100C}", PREFIX)

    def test_mobile_home_headings_share_one_scale(self):
        self.assertIn("@media(max-width:760px)", HOME_CSS)
        for token in ("--fs-hero", "--fs-section", "--fs-card", "--fs-meta", "--fs-lede"):
            self.assertRegex(TOKENS, re.escape(token) + r"\s*:", token)
            self.assertIn(f"var({token})", HOME_CSS, token)
        self.assertIn("#home .hs-meta{", HOME_CSS)

    def test_gateway_appends_home_css_after_page_styles(self):
        self.assertEqual(GATEWAY.count("extra_tail=_shared_tail()"), 2)
        self.assertIn('for name in ("cafe-home.css", "market-ui.css"):', GATEWAY)
        self.assertIn("/static/{name}?v={ver}", GATEWAY)
        self.assertIn("extra_tail + m.group(1)", PREFIX)


if __name__ == "__main__":
    unittest.main()
