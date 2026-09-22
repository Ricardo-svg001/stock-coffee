from pathlib import Path

APP_SOURCE = Path(__file__).resolve().parents[1].joinpath("app.py").read_text()


def test_finnhub_eps_provider_is_server_side_and_fallback_safe():
    assert 'FINNHUB_EPS_ESTIMATE = "https://finnhub.io/api/v1/stock/eps-estimate"' in APP_SOURCE
    assert 'os.environ.get("FINNHUB_API_KEY")' in APP_SOURCE
    assert '"X-Finnhub-Token": api_key' in APP_SOURCE
    assert 'EPS_FORECAST_PROVIDER_ORDER' in APP_SOURCE
    assert '"finnhub,nasdaq"' in APP_SOURCE
    assert 'def _parse_finnhub_eps_forecast(payload, symbol):' in APP_SOURCE
    assert 'def _fetch_finnhub_eps_forecast(symbol):' in APP_SOURCE
    assert 'def _fetch_eps_forecast_provider(symbol, provider):' in APP_SOURCE
    assert 'parsed["provider"] = provider' in APP_SOURCE
    assert 'label=esc(d.source||\'EPS consensus\')' in APP_SOURCE
