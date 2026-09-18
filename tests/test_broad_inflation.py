from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TW = ROOT / "markets" / "tw" / "app.py"
US = ROOT / "markets" / "us" / "app.py"


def test_gateway_no_longer_injects_broad_inflation_client():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "extra_head=VERSION_UPDATES_HEAD" in source
    assert "extra_head=US_HEAD + VERSION_UPDATES_HEAD" in source
    assert "extra_head=BROAD_INFLATION_HEAD + VERSION_UPDATES_HEAD" not in source
    assert "US_HEAD + BROAD_INFLATION_HEAD + VERSION_UPDATES_HEAD" not in source


def test_tw_macro_owns_broad_inflation_and_required_housing_anchors():
    source = TW.read_text(encoding="utf-8")
    assert "def _tw_broad_inflation_data():" in source
    assert '"broad_inflation": broad_inflation' in source
    assert "html += broadInflationCard(d.broad_inflation);" in source
    assert 'MACRO_CACHE_FILE = "risk_free_rates_v8.json"' in source
    for pair in (
        '"2016Q1": 99.32',
        '"2021Q1": 110.61',
        '"2025Q1": 149.03',
        '"2025Q4": 145.52',
        '"2026Q1": 143.85',
    ):
        assert pair in source


def test_us_macro_owns_broad_inflation_with_cache_and_deploy_fallback():
    source = US.read_text(encoding="utf-8")
    assert "def _cached_us_hpi_series():" in source
    assert "def _us_broad_inflation_data(cpi_rows, hpi_rows):" in source
    assert '"broad_inflation": broad_inflation' in source
    assert "html += broadInflationCard(data.broad_inflation);" in source
    assert 'MACRO_CACHE_FILE = "us_rate_inflation_v7.json"' in source
    assert '"2016-06": 226.57' in source
    assert '"2021-06": 336.42' in source
    assert '"2025-06": 432.56' in source
    assert '"2025-12": 439.97' in source
    assert '"2026-06": 442.53' in source


def test_broad_inflation_card_keeps_four_periods_and_two_bold_source_lines():
    for path in (TW, US):
        source = path.read_text(encoding="utf-8")
        assert "近一年" in source
        assert "本年度" in source
        assert "近五年" in source
        assert "近十年" in source
        assert "broad-source-line" in source
        assert "font-weight:800" in source
        assert "CPI 75% + 住宅價格 25%" in source
        assert "推估通膨資料暫時無法完成計算" in source
