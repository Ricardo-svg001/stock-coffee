from pathlib import Path

APP = Path(__file__).resolve().parents[1].joinpath("app.py").read_text()


def test_tw_eps_forecast_provider_uses_public_cnyes_search_and_exact_ticker():
    assert 'TW_EPS_FORECAST_SEARCH_URL = "https://api.cnyes.com/media/api/v1/search/news"' in APP
    assert 'if "EPS預估" not in hay' in APP
    assert 're.search(r"\\(%s-TW\\)"' in APP
    assert '"source": "鉅亨網公開報導（FactSet 調查）"' in APP


def test_tw_eps_forecast_parser_reads_factset_headline_median():
    assert '中位數(?:由' in APP
    assert '"analyst_count": analyst_count' in APP
    assert '"estimates": rows[:4]' in APP


def test_tw_stock_detail_and_coverage_page_include_forecast():
    assert '"eps_forecast": get_tw_eps_forecast(requested_code)' in APP
    assert '<h2>市場 EPS 預估</h2>' in APP
    assert '@app.route("/eps-forecast-coverage")' in APP
    assert '@app.route("/api/eps-forecast-coverage")' in APP
    assert '查看台股 EPS 預估覆蓋' in APP


def test_tw_eps_forecast_scheduler_retries_missing_and_monthly_refreshes():
    assert 'TW_EPS_FORECAST_RETRY_HOURS = max(1, int(os.environ.get("TW_EPS_FORECAST_RETRY_HOURS", "1")))' in APP
    assert 'monthly_due = now.day == 1 and monthly_state.get("month") != month_key' in APP
    assert 'TW_EPS_FORECAST_NEG_HOURS' in APP
    assert 'name="tw-eps-forecast"' in APP
    assert 'st["tw_eps_forecast_schedule"] = dict(TW_EPS_FORECAST_STATE)' in APP
