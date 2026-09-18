from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_tw_macro_ports_us_treasury_period_change_display():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "function yieldPeriodChange(rows,key)" in source
    assert "bp:(end-start)*100" in source
    assert 'class="yield-period-change"' in source
    assert 'class="yield-change-value"' in source
    assert 'class="yield-change-range"' in source
    assert "3個月" in source
    assert "1年" in source
    assert "3年" in source


def test_tw_macro_period_buttons_re_render_same_data_window():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "US_YIELD_DAYS=Number(button.dataset.yieldDays)||756" in source
    assert "renderMacro(d, box);" in source
    assert "ch.bp.toFixed(0)" in source
    assert "ch.start.toFixed(2)" in source
    assert "ch.end.toFixed(2)" in source
