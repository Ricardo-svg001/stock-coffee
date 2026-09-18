from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_us_yield_period_buttons_show_matching_period_change_values():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "function yieldPeriodChange(rows,key)" in source
    assert "bp:(end-start)*100" in source
    assert "class=\"yield-period-change\"" in source
    assert "class=\"yield-change-value\"" in source
    assert "class=\"yield-change-range\"" in source
    assert "3個月" in source
    assert "1年" in source
    assert "3年" in source
    assert "US_YIELD_DAYS=Number(button.dataset.yieldDays)||756" in source


def test_yield_period_change_uses_bp_and_endpoint_yields():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "ch.bp.toFixed(0)" in source
    assert "ch.start.toFixed(2)" in source
    assert "ch.end.toFixed(2)" in source
    assert "% → " in source
