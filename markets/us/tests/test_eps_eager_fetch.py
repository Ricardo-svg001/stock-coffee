from pathlib import Path

APP_SOURCE = Path(__file__).resolve().parents[1].joinpath("app.py").read_text()
MEMBER_SOURCE = Path(__file__).resolve().parents[3].joinpath("member_system.py").read_text()


def test_eps_background_fill_prioritizes_missing_and_uses_larger_batch():
    assert 'EPS_FORECAST_DAILY_BATCH = max(1, min(150, int(os.environ.get("EPS_FORECAST_DAILY_BATCH", "100"))))' in APP_SOURCE
    assert 'coverage = eps_forecast_coverage([{"symbol": s} for s in rotated])' in APP_SOURCE
    assert 'missing = coverage["missing"]' in APP_SOURCE
    assert 'selected = (missing + existing)[:batch_size]' in APP_SOURCE
    assert '"missing_before": len(missing)' in APP_SOURCE


def test_authorized_private_eps_request_fetches_when_cache_is_empty():
    assert 'payload = market_module.get_eps_forecast(symbol, allow_network=False) or {}' in MEMBER_SOURCE
    assert 'if not payload.get("estimates"):' in MEMBER_SOURCE
    assert 'max_age_hours=0, allow_network=True' in MEMBER_SOURCE
