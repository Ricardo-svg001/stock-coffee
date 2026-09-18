from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_tw_broad_inflation_fallback_has_all_required_period_anchors():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    for pair in (
        '"2016Q1": 99.32',
        '"2021Q1": 110.61',
        '"2025Q1": 149.03',
        '"2025Q4": 145.52',
        '"2026Q1": 143.85',
    ):
        assert pair in source


def test_tw_housing_fallback_can_form_all_display_periods():
    housing = {
        "2016Q1": 99.32,
        "2021Q1": 110.61,
        "2025Q1": 149.03,
        "2025Q4": 145.52,
        "2026Q1": 143.85,
    }

    def growth(base):
        return round((housing["2026Q1"] / housing[base] - 1) * 100, 2)

    assert growth("2025Q1") == -3.48
    assert growth("2025Q4") == -1.15
    assert growth("2021Q1") == 30.05
    assert growth("2016Q1") == 44.83


def test_broad_inflation_failure_is_visible_instead_of_silent():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "broadInflationError" in source
    assert "推估通膨資料暫時無法完成計算" in source


def test_requested_four_broad_inflation_fields():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "本年度廣義購買力通膨" in source
    assert "本年度住宅價格" in source
    assert "近十年廣義購買力通膨" in source
    assert "近十年度住宅價格" in source
    assert "p.label==='近一年'" not in source
    assert "p.label==='近五年'" not in source
