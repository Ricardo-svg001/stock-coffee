import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1].joinpath("app.py").read_text()


class TaiwanEpsForecastTest(unittest.TestCase):
    def test_provider_uses_public_cnyes_search_and_exact_ticker(self):
        self.assertIn('TW_EPS_FORECAST_SEARCH_URL = "https://api.cnyes.com/media/api/v1/search/news"', APP)
        self.assertIn('if "EPS預估" not in hay', APP)
        self.assertIn('re.search(r"\\(%s-TW\\)"', APP)
        self.assertIn('"source": "鉅亨網公開報導（FactSet 調查）"', APP)

    def test_parser_reads_factset_headline_median(self):
        self.assertIn('中位數(?:由', APP)
        self.assertIn('"analyst_count": analyst_count', APP)
        self.assertIn('"estimates": rows[:4]', APP)

    def test_stock_detail_and_coverage_page_include_forecast(self):
        self.assertIn('"eps_forecast": get_tw_eps_forecast(requested_code)', APP)
        self.assertIn('<h2>市場 EPS 預估</h2>', APP)
        self.assertIn('@app.route("/eps-forecast-coverage")', APP)
        self.assertIn('@app.route("/api/eps-forecast-coverage")', APP)
        self.assertIn('查看台股 EPS 預估覆蓋', APP)

    def test_scheduler_retries_missing_and_monthly_refreshes(self):
        self.assertIn('TW_EPS_FORECAST_RETRY_HOURS = max(1, int(os.environ.get("TW_EPS_FORECAST_RETRY_HOURS", "1")))', APP)
        self.assertIn('monthly_due = now.day == 1 and monthly_state.get("month") != month_key', APP)
        self.assertIn('TW_EPS_FORECAST_NEG_HOURS', APP)
        self.assertIn('name="tw-eps-forecast"', APP)
        self.assertIn('st["tw_eps_forecast_schedule"] = dict(TW_EPS_FORECAST_STATE)', APP)


if __name__ == "__main__":
    unittest.main()
