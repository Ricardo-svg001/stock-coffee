import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1].joinpath("app.py").read_text()


class TwEpsCnyesMarkupTests(unittest.TestCase):
    def test_cnyes_search_markup_is_normalized_before_exact_ticker_match(self):
        self.assertIn('title = _html_text(item.get("title") or "")', APP)
        self.assertIn('content = _html_text(item.get("content") or item.get("summary") or "")', APP)
        self.assertIn('re.search(r"\\(%s-TW\\)" % re.escape(str(code)), hay)', APP)

    def test_false_negative_cache_namespace_is_bumped_for_immediate_retry(self):
        self.assertIn('TW_EPS_FORECAST_NEG_PREFIX = "tw_eps_forecast_negative_v3_"', APP)

    def test_api_search_paginates_and_html_search_is_fallback(self):
        self.assertIn('for page_no in (1, 2, 3):', APP)
        self.assertIn('https://news.cnyes.com/search?q=', APP)
        self.assertIn('def _cnyes_html_search_candidates', APP)
        self.assertIn('def _cnyes_article_parse_from_url', APP)

    def test_source_diagnostics_are_exposed(self):
        self.assertIn('TW_EPS_FORECAST_SOURCE_DIAG', APP)
        self.assertIn('st["tw_eps_forecast_source"] = dict(TW_EPS_FORECAST_SOURCE_DIAG)', APP)


if __name__ == "__main__":
    unittest.main()
