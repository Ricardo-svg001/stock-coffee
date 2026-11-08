"""桌機版台股與美股要像同一家咖啡館：色票、卡片、控制項與獨立頁面的品牌列一致。"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TW = (ROOT / "markets/tw/app.py").read_text(encoding="utf-8")
US = (ROOT / "markets/us/app.py").read_text(encoding="utf-8")
TOKENS = (ROOT / "static/tokens.css").read_text(encoding="utf-8")

ISLAND_TOKENS = {
    "--milk": "#EFE7D8", "--foam": "#FFFAF2", "--espresso": "#1F2A22", "--mocha": "#4A574D",
    "--grounds": "rgba(47,62,48,.12)", "--caramel": "#7A4A2B", "--caramel-2": "#3D5A45",
    "--shadow": "0 18px 40px rgba(60,42,20,.08)",
}


def _tokens(block):
    return dict(re.findall(r"(--[\w-]+):\s*([^;}]+?)\s*(?=[;}])", block))


def _block_after(source, marker):
    start = source.index(marker)
    return source[start:source.index("}", start) + 1]


class DesktopCafeChromeTests(unittest.TestCase):
    def test_both_markets_share_the_island_palette_on_desktop(self):
        # 色票集中在 static/tokens.css：台股全寬、美股桌機，兩者同一組值。
        tw = _tokens(_block_after(TOKENS, '[data-market="tw"]'))
        us_media = TOKENS[TOKENS.index("@media(min-width:761px)"):]
        us = _tokens(_block_after(us_media, '[data-market="us"]'))
        for name, value in ISLAND_TOKENS.items():
            self.assertEqual(tw.get(name), value, name)
            self.assertEqual(us.get(name), value, name)

    def test_cards_and_controls_use_the_same_island_surfaces(self):
        self.assertIn(".card,.pgintro{border:0;border-radius:22px;box-shadow:var(--shadow);background:var(--foam)}", US)
        self.assertIn(".card,.market-data-card,.market-now-hero,.home-screen,.pgintro{border:0;border-radius:22px;box-shadow:var(--shadow);background:var(--foam)}", TW)
        for source in (TW, US):
            self.assertIn(".market-now-badge{background:#24362C;color:#F7F1E6}", source)
            self.assertIn("#home .hs-meta{display:block;margin:8px 0 0;font:500 13px/1.55 var(--font-body);color:var(--mocha)}", source)
        self.assertIn("#topArticlesLink{height:46px;padding:0 17px;border-radius:23px;font-size:14px", US)

    def test_pullback_conditions_span_the_desktop_workspace(self):
        self.assertIn("#p3>.pullback-screen-grid{grid-column:1/-1;width:100%;max-width:none", US)
        self.assertIn("#p3{max-width:1180px;margin-left:auto;margin-right:auto}", TW)
        self.assertIn("#p3>.pullback-screen-grid>.card{max-width:none;min-width:0;min-height:184px;margin:0}", TW)
        self.assertIn("#p3>.pullback-screen-grid>.card{max-width:none;min-width:0;min-height:184px;margin:0}", US)

    def test_tool_pages_share_the_desktop_workspace(self):
        self.assertIn("#p9{max-width:1180px;margin-left:auto;margin-right:auto}", TW)
        self.assertIn("#p10.page.show{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;align-items:start}", TW)
        self.assertIn("#p10.page.show{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;align-items:start}", US.replace("#p8.page.show,#p10.page.show", "#p10.page.show"))
        self.assertIn("#p8>:not(.card),#p10>:not(.card){grid-column:1/-1}", US)
        for source in (TW, US):
            self.assertNotIn(".alert-compose", source)

    def test_home_industry_brief_stays_open_with_matching_chips(self):
        for source in (TW, US):
            self.assertIn('id="homeIndustryFold" open>', source)
        self.assertIn(".home-industry-list span{background:#FFF;border-radius:12px}", TW)
        self.assertIn("#home .home-industry-list>span{width:auto;padding:7px 10px;border-radius:12px;background:#FFF}", US)

    def test_standalone_pages_use_the_milk_cafe_bar_on_desktop(self):
        helpers = [(ROOT / m / "active_etf.py").read_text(encoding="utf-8") for m in ("markets/tw", "markets/us")]
        blocks = [h[h.index("NAV_DESKTOP_CSS = "):h.index('NAV_HTML = """')] for h in helpers]
        self.assertEqual(blocks[0], blocks[1])
        self.assertIn("background:#EFE7D8;color:#1F2A22", blocks[0])
        for helper in helpers:
            self.assertIn('NAV_CSS + desktop + "</style>"', helper)
            self.assertIn('"1.25" if market == "台股" else "1.2"', helper)

    def test_taiwan_industry_filters_sit_above_rankings_like_us(self):
        for source in (TW, US):
            self.assertIn("#pind>.card:nth-of-type(2){display:block}", source)
            self.assertIn(
                "#pind>.card:nth-of-type(2) .ind-filter-tools{position:static;top:auto;width:100%;box-sizing:border-box}",
                source,
            )
        self.assertNotIn("#pind>.card:nth-of-type(2){display:grid", TW)

    def test_every_spa_page_lives_inside_the_wrap(self):
        for source in (TW, US):
            start = source.index('<div class="wrap">')
            end = source.index("</div><!-- /wrap -->") + len("</div>")
            tags = re.findall(r"<div\b[^>]*>|</div>", source[start:end])
            depth, pages = 0, []
            for i, tag in enumerate(tags):
                if tag == "</div>":
                    depth -= 1
                    if i < len(tags) - 1:
                        self.assertGreater(depth, 0, "wrap closed before the last page")
                else:
                    if 'class="page' in tag:
                        pages.append((depth, re.search(r'id="(\w+)"', tag).group(1)))
                    depth += 1
            self.assertEqual(depth, 0)
            self.assertIn((1, "psearch"), pages)
            self.assertTrue(all(d == 1 for d, _ in pages), pages)

    def test_us_stock_page_brand_bar_matches_the_main_site(self):
        self.assertIn(".cafe-bar .cafe-brand{color:var(--espresso)", US)
        self.assertIn("點左上角看全部功能</small></a>", US)
        self.assertIn('" + STOCK_PAGE_DESKTOP_CSS + "</style>"', US)
        self.assertIn("@media(min-width:1024px){body{zoom:1.2}}", US)

    def test_article_pages_use_the_milk_cafe_bar_on_desktop(self):
        for source in (TW, US):
            self.assertIn("桌機文章頁沿用主站桌機的咖啡館品牌列", source)
            self.assertRegex(
                source,
                r'fonts\.googleapis\.com/css2\?family=Noto\+Sans\+TC[^"]*" rel="stylesheet" media="\(min-width:761px\)"',
            )
        self.assertIn(".top{ height:72px; padding:0 16px; background:var(--milk); color:var(--espresso); }", TW)
        self.assertIn(".top{ zoom:1.25; }", TW)
        self.assertIn(".top{height:64px;padding:0 14px;background:var(--milk);color:var(--espresso)}", US)
        self.assertIn(".top{zoom:1.2}", US)


if __name__ == "__main__":
    unittest.main()
