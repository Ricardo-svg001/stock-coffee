from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TW = ROOT / "markets" / "tw" / "app.py"
US = ROOT / "markets" / "us" / "app.py"


def test_gateway_no_longer_injects_broad_inflation_ui():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert 'extra_head=_tokens_head("tw") + VERSION_UPDATES_HEAD' in source
    assert 'extra_head=_tokens_head("us") + US_HEAD + VERSION_UPDATES_HEAD' in source
    assert "extra_head=BROAD_INFLATION_HEAD + VERSION_UPDATES_HEAD" not in source
    assert "US_HEAD + BROAD_INFLATION_HEAD + VERSION_UPDATES_HEAD" not in source


def test_tw_macro_owns_broad_inflation_data_and_rendering():
    source = TW.read_text(encoding="utf-8")
    for pair in (
        '"2016Q1": 99.32',
        '"2021Q1": 110.61',
        '"2025Q1": 149.03',
        '"2025Q4": 145.52',
        '"2026Q1": 143.85',
    ):
        assert pair in source
    assert "def _tw_broad_inflation_data():" in source
    assert '"broad_inflation": broad_inflation' in source
    assert "broadInflationCard(d.broad_inflation)" in source
    assert "risk_free_rates_v8.json" in source


def test_us_macro_owns_broad_inflation_with_hpi_cache_and_seed_fallback():
    source = US.read_text(encoding="utf-8")
    for pair in (
        '"2016-06-01": 226.57',
        '"2021-06-01": 336.42',
        '"2025-06-01": 432.56',
        '"2025-12-01": 439.97',
        '"2026-06-01": 442.53',
    ):
        assert pair in source
    assert "def _cached_us_hpi_series():" in source
    assert 'us_hpi_index_v1.json' in source
    assert 'HPIPONM226S' in source
    assert "def _us_broad_inflation_data(cpi_rows):" in source
    assert '"broad_inflation": broad_inflation' in source
    assert "broadInflationCard(data.broad_inflation)" in source
    assert "us_rate_inflation_v7.json" in source


def test_native_cards_keep_four_periods_and_two_bold_source_lines():
    tw = TW.read_text(encoding="utf-8")
    us = US.read_text(encoding="utf-8")
    for source in (tw, us):
        for label in ("近一年", "本年度", "近五年", "近十年"):
            assert label in source
        assert "broad-source-line" in source
        assert "font-weight:800" in source
        assert "CPI 75%" in source
        assert "住宅價格" in source
