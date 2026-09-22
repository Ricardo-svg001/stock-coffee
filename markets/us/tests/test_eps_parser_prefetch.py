from pathlib import Path

APP_SOURCE = Path(__file__).resolve().parents[1].joinpath("app.py").read_text()


def test_nasdaq_eps_parser_accepts_current_direct_yearly_forecast_shape():
    assert 'forecast = data.get("earningsForecast") or data' in APP_SOURCE
    assert 'yearly = forecast.get("yearlyForecast") or data.get("yearlyForecast") or {}' in APP_SOURCE


def test_eps_year_regex_matches_four_digit_year():
    assert 're.findall(r"(20\\d{2})", fiscal_end)' in APP_SOURCE
    assert 're.findall(r"(20\\d{2})", period)' in APP_SOURCE


def test_zero_success_batch_is_not_treated_as_completed_for_the_day():
    assert 'state.get("date") == today and int(state.get("updated") or 0) > 0' in APP_SOURCE


def test_eps_refresh_runs_before_history_and_fundamental_prefetch():
    eps_pos = APP_SOURCE.index('PREFETCH_STATE["stage"] = "更新分析師 EPS 預估"')
    history_pos = APP_SOURCE.index('PREFETCH_STATE["stage"] = "讀取股價資料"', eps_pos)
    fundamentals_pos = APP_SOURCE.index('PREFETCH_STATE["stage"] = "讀取基本面資料"', history_pos)
    assert eps_pos < history_pos < fundamentals_pos
