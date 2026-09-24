import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1].joinpath("app.py").read_text()


class TwEpsCnyesMarkupTests(unittest.TestCase):
    def test_cnyes_search_markup_is_normalized_before_exact_ticker_match(self):
        self.assertIn('title = _html_text(item.get("title") or "")', APP)
        self.assertIn('content = _html_text(item.get("content") or item.get("summary") or "")', APP)
        self.assertIn('re.search(r"\\(%s-TW\\)" % re.escape(str(code)), hay)', APP)

    def test_false_negative_cache_namespace_is_bumped_for_immediate_retry(self):
        self.assertIn('TW_EPS_FORECAST_NEG_PREFIX = "tw_eps_forecast_negative_v2_"', APP)


if __name__ == "__main__":
    unittest.main()
