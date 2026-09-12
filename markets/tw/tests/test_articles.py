import os
import pathlib
import re
import sys
import types
import unittest
import json

TW_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(TW_ROOT) not in sys.path:
    sys.path.insert(0, str(TW_ROOT))

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


class ArticleContentTest(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()

    def test_chinese_article_average_is_at_least_one_and_a_half_times_baseline(self):
        root = pathlib.Path(app.ARTICLES_DIR)
        articles = sorted(root.glob("*.md"))
        total = 0
        for path in articles:
            body = path.read_text(encoding="utf-8").split("---", 2)[-1]
            total += len(re.findall(r"[\u3400-\u9fff]", body))
        self.assertEqual(len(articles), 13)
        self.assertGreaterEqual(total, 32675)

    def test_retired_article_slugs_redirect_to_replacements(self):
        expected = {
            "how-to-short-with-moving-averages": "risk-management-atr-position-sizing",
            "smart-money-concepts-explained": "breakout-structure-guide",
            "100-聰明錢理論": "breakout-structure-guide",
        }
        for prefix in ("", "/en"):
            for old, new in expected.items():
                response = self.client.get(f"{prefix}/article/{old}")
                self.assertEqual(response.status_code, 301)
                self.assertTrue(response.headers["Location"].endswith(
                    f"{prefix}/article/{new}"))

    def test_all_current_article_slugs_render_in_both_languages(self):
        for lang, prefix in (("zh", ""), ("en", "/en")):
            items = app._load_articles(lang)
            self.assertEqual(len(items), 13)
            self.assertEqual(len({item["slug"] for item in items}), 13)
            for item in items:
                response = self.client.get(f"{prefix}/article/{item['slug']}")
                self.assertEqual(response.status_code, 200, item["slug"])

    def test_discord_is_removed_from_visible_article_and_about_content(self):
        self.assertNotIn("discord.com", app.PAGE.lower())
        self.assertNotIn("discord.com", app.ARTICLE_PAGE.lower())
        self.assertNotIn("discord community", app.PAGE.lower())

    def test_homepage_article_describes_raw_data_instead_of_five_labels(self):
        root = pathlib.Path(app.ARTICLES_DIR)
        zh = (root / "010-新手上路.md").read_text(encoding="utf-8")
        en = (root / "en" / "010-新手上路.md").read_text(encoding="utf-8")
        self.assertNotIn("## 首頁的五種結論", zh)
        self.assertIn("## 首頁實際顯示什麼", zh)
        self.assertNotIn("## The five homepage labels", en)
        self.assertIn("## What the homepage actually shows", en)

    def test_sitemap_and_article_metadata_expose_the_updated_index(self):
        sitemap = self.client.get("/sitemap.xml").get_data(as_text=True)
        for slug in ("risk-management-atr-position-sizing", "breakout-structure-guide"):
            self.assertIn(f"https://stock-coffee.com/article/{slug}", sitemap)
            self.assertIn(f"https://stock-coffee.com/en/article/{slug}", sitemap)
        self.assertNotIn("/article/how-to-short-with-moving-averages", sitemap)
        self.assertNotIn("/article/smart-money-concepts-explained", sitemap)
        self.assertEqual(sitemap.count("<lastmod>"), 42)
        self.assertIn("<lastmod>2026-09-04</lastmod>", sitemap)

        response = self.client.get("/article/recent-stock-selection-market-guide")
        html = response.get_data(as_text=True)
        match = re.search(
            r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
        self.assertIsNotNone(match)
        graph = json.loads(match.group(1))["@graph"]
        article = next(item for item in graph if item["@type"] == "Article")
        self.assertEqual(article["datePublished"], "2026-08-25")
        self.assertEqual(article["dateModified"], "2026-09-04")

    def test_topbar_uses_one_crawlable_article_link_and_sidebar_actions_are_direct(self):
        html = self.client.get("/").get_data(as_text=True)
        start = html.find('<header id="appTopbar"')
        end = html.find("</header>", start)
        topbar = html[start:end]
        self.assertIn('id="topArticlesLink" href="/articles"', topbar)
        self.assertIn("投資教學", topbar)
        self.assertLess(topbar.find('id="menuBtn"'), topbar.find('id="topBrand"'))
        self.assertIn("#menuBtn{\n      position:static;top:auto;left:auto;z-index:auto;order:0;", html)
        self.assertNotIn('id="mktBtn"', topbar)
        self.assertNotIn('id="themeBtn"', topbar)
        self.assertNotIn('id="langBtn"', topbar)
        self.assertIn("openThemePicker();", html)
        self.assertIn("toggleLang();", html)

    def test_desktop_article_pages_use_two_column_cards_and_sticky_aside(self):
        listing = self.client.get("/articles").get_data(as_text=True)
        self.assertIn('class="art-list"', listing)
        self.assertIn("grid-template-columns:repeat(2,minmax(0,1fr))", listing)
        article = self.client.get(
            "/article/recent-stock-selection-market-guide").get_data(as_text=True)
        self.assertIn('class="art-detail"', article)
        self.assertIn('class="art-aside"', article)
        self.assertIn('class="art-toc"', article)
        self.assertIn('class="art-tools"', article)
        self.assertIn("position:sticky", article)
        self.assertIn('max-width:760px', article)

    def test_macro_and_alerts_desktop_layout_classes_are_wired(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("macro-countries", html)
        self.assertIn("macro-yields", html)
        self.assertIn('.macro-yields>.yield-card[data-yield-card="sp"]{grid-column:1/-1}', html)
        self.assertIn("alert-layout", html)
        self.assertIn("alert-compose", html)
        self.assertIn("grid-template-columns:minmax(0,2fr) minmax(280px,1fr)", html)
        self.assertIn("#pm .alinks{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))", html)


if __name__ == "__main__":
    unittest.main()
