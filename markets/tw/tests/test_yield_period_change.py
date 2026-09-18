from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_tw_us_treasury_chart_matches_us_period_change_behavior():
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


def test_tw_period_change_uses_same_visible_range_as_chart():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "rows = market==='us' ? rows.slice(-Math.min(rows.length, Number(days)||756)) : rows;" in source
    assert "yieldPeriodChange(rows,k)" in source
    assert "ch.bp.toFixed(0)" in source
    assert "ch.start.toFixed(2)" in source
    assert "ch.end.toFixed(2)" in source
