import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT.joinpath("markets/tw/app.py").read_text()
MEMBER = ROOT.joinpath("member_system.py").read_text()
ACCOUNT = ROOT.joinpath("static/account.js").read_text()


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

    def test_eps_forecast_is_not_embedded_in_public_stock_detail(self):
        self.assertNotIn('"eps_forecast": get_tw_eps_forecast(requested_code)', APP)
        self.assertIn('data-eps-code="', APP)
        self.assertIn("loadPrivateTwEpsForecast(d.code, d.close)", APP)
        self.assertIn("client.api('/tw-eps-forecast/'", APP)

    def test_coverage_page_requires_authenticated_account_api(self):
        self.assertIn('@app.route("/eps-forecast-coverage")', APP)
        self.assertIn('請先登入 Stock Coffee 帳戶後再查看台股 EPS 預估', APP)
        self.assertIn("client.api('/tw-eps-coverage')", APP)
        self.assertIn('return jsonify(ok=False, error="authentication required"), 401', APP)

    def test_member_api_protects_taiwan_eps_with_firebase_login(self):
        self.assertIn('@app.get("/api/account/tw-eps-forecast/<symbol>")', MEMBER)
        self.assertIn('@app.get("/api/account/tw-eps-coverage")', MEMBER)
        block = MEMBER.split('@app.get("/api/account/tw-eps-forecast/<symbol>")', 1)[1]
        block = block.split('if market == "us"', 1)[0]
        self.assertGreaterEqual(block.count('@_auth_required'), 2)
        self.assertIn('market_module.get_tw_eps_forecast(symbol)', block)
        self.assertIn('market_module.tw_eps_forecast_coverage()', block)

    def test_account_client_exposes_safe_authenticated_fetch(self):
        self.assertIn('window.StockCoffeeAccount = {', ACCOUNT)
        self.assertIn('isSignedIn: () => Boolean(state.auth?.currentUser)', ACCOUNT)
        self.assertIn('window.dispatchEvent(new CustomEvent("stockcoffee-auth-changed"', ACCOUNT)

    def test_stock_detail_calculates_three_year_cagr_and_forward_pe(self):
        self.assertIn("targets=[firstYear,firstYear+1,firstYear+2]", APP)
        self.assertIn("Math.pow(targetEps[2]/targetEps[0],1/2)-1", APP)
        self.assertIn("Number(price)/eps", APP)
        self.assertIn("Forward P/E", APP)
        self.assertIn("EPS 含非正值，無法計算", APP)

    def test_scheduler_retries_missing_and_monthly_refreshes(self):
        self.assertIn('TW_EPS_FORECAST_RETRY_HOURS = max(1, int(os.environ.get("TW_EPS_FORECAST_RETRY_HOURS", "1")))', APP)
        self.assertIn('monthly_due = monthly_state.get("month") != month_key', APP)
        self.assertIn('TW_EPS_FORECAST_NEG_HOURS', APP)
        self.assertIn('name="tw-eps-forecast"', APP)
        self.assertIn('st["tw_eps_forecast_schedule"] = dict(TW_EPS_FORECAST_STATE)', APP)


if __name__ == "__main__":
    unittest.main()
