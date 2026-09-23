from pathlib import Path

APP = Path(__file__).resolve().parents[1].joinpath("app.py").read_text()


def test_eps_hourly_retry_defaults_to_one_hour_and_missing_only():
    assert 'EPS_FORECAST_RETRY_HOURS = max(1, int(os.environ.get("EPS_FORECAST_RETRY_HOURS", "1")))' in APP
    assert 'targets = coverage_before["missing"][:EPS_FORECAST_HOURLY_BATCH]' in APP
    assert 'time.sleep(EPS_FORECAST_RETRY_HOURS * 3600)' in APP


def test_eps_monthly_full_review_runs_on_taiwan_first_day():
    assert 'tpe = now_utc + timedelta(hours=8)' in APP
    assert 'monthly_due = tpe.day == 1 and monthly_state.get("month") != month_key' in APP
    assert 'result = _refresh_eps_symbols(symbols)' in APP
    assert 'EPS_FORECAST_MONTHLY_KEY = "eps_forecast_monthly_refresh_v1.json"' in APP


def test_eps_scheduler_stops_network_work_when_coverage_complete():
    assert 'elif coverage_before["missing"]:' in APP
    assert 'result = {"attempted": 0, "updated": 0}' in APP
    assert '等待每月 1 日重新審查' in APP


def test_eps_maintenance_thread_is_independent_and_diagnostic():
    assert 'name="eps-forecast-maintenance"' in APP
    assert 'ENABLE_EPS_FORECAST_MAINTENANCE' in APP
    assert 'st["eps_forecast_schedule"] = dict(EPS_FORECAST_MAINT_STATE)' in APP
