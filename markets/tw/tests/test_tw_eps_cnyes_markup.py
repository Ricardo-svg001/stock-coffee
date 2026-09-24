from pathlib import Path

APP = Path(__file__).resolve().parents[1].joinpath("app.py").read_text()


def test_cnyes_search_markup_is_normalized_before_exact_ticker_match():
    assert 'title = _html_text(item.get("title") or "")' in APP
    assert 'content = _html_text(item.get("content") or item.get("summary") or "")' in APP
    assert 're.search(r"\\(%s-TW\\)" % re.escape(str(code)), hay)' in APP


def test_false_negative_cache_namespace_is_bumped_for_immediate_retry():
    assert 'TW_EPS_FORECAST_NEG_PREFIX = "tw_eps_forecast_negative_v2_"' in APP
