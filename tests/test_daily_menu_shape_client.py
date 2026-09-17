from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = (ROOT / "account_bootstrap.py").read_text(encoding="utf-8")
CLIENT = (ROOT / "static" / "daily-menu-shape.js").read_text(encoding="utf-8")


def test_shape_client_is_injected_for_both_market_prefixes():
    assert 'path == "/tw"' in BOOTSTRAP
    assert 'path == "/us"' in BOOTSTRAP
    assert "/static/daily-menu-shape.js?v=20260917-pr35-port1" in BOOTSTRAP
    assert "TW_SCRIPTS" in BOOTSTRAP
    assert "MARKET_SCRIPTS" in BOOTSTRAP


def test_pr35_copy_rules_are_preserved_in_client():
    assert "std_return" in CLIENT
    assert "iqr_return" in CLIENT
    assert "kurt_return" in CLIENT
    assert "skew_return" in CLIENT
    assert "median_return" in CLIENT
    assert "mean_return" in CLIENT
    assert "【報酬分布】" in CLIENT
    assert "【Return shape】" in CLIENT
    assert "數字只描述已實現的報酬形狀，不是預測。" in CLIENT
    assert "These figures describe the realised return shape only — not a forecast." in CLIENT
    assert "平均被左尾往下拉" in CLIENT
    assert "平均被右尾往上拉" in CLIENT


def test_missing_return_shape_data_is_a_noop():
    # The enhancer must leave legacy share copy untouched when the rendered
    # homepage lacks the full σ/IQR/kurtosis/skewness set.
    assert "some((value) => !Number.isFinite(value))" in CLIENT
    assert "if (!primary) return;" in CLIENT
