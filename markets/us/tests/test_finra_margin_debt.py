from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "app.py").read_text(encoding="utf-8")


def test_finra_margin_source_and_cache_are_wired():
    assert 'FINRA_MARGIN_URL = "https://www.finra.org/rules-guidance/key-topics/margin-accounts/margin-statistics"' in SOURCE
    assert "def _parse_finra_margin_html(text):" in SOURCE
    assert "def _finra_margin_statistics_raw():" in SOURCE
    assert '"margin_debt": margin_debt' in SOURCE
    assert 'FED_POLICY_CACHE_FILE = "fed_treasury_policy_v10.json"' in SOURCE


def test_finra_margin_ui_shows_level_changes_and_source():
    assert "美股融資水位" in SOURCE
    assert "US margin debt" in SOURCE
    assert "近13月區間位置" in SOURCE
    assert "drawMarginDebtChart" in SOURCE
    assert "FINRA Rule 4521(d)" in SOURCE
    assert "FINRA Margin Statistics" in SOURCE
    assert "不能單獨當作買賣訊號" in SOURCE


def test_finra_margin_keeps_official_units_and_monthly_period():
    assert '"debit_million": nums[0]' in SOURCE
    assert '"cash_credit_million": nums[1]' in SOURCE
    assert '"margin_credit_million": nums[2]' in SOURCE
    assert '"period": dt.strftime("%Y-%m")' in SOURCE
