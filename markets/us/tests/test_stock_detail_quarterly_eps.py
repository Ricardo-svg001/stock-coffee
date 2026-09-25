import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT.joinpath("markets/us/app.py").read_text()
MEMBER = ROOT.joinpath("member_system.py").read_text()


def test_search_page_shows_private_coverage_link_only_after_access_check():
    assert 'id="privateCoverageEntry"' in APP
    assert "initPrivateCoverageEntry()" in APP
    assert "fetch('/api/account/private-research-access'" in APP
    assert "body.ok&&body.allowed" in APP
    assert '@app.get("/api/account/private-research-access")' in MEMBER


def test_public_stock_page_contains_history_and_quarterly_eps():
    assert "<h2>個股資訊</h2>" in APP
    assert "<h2>今年與去年季度 EPS</h2>" in APP
    assert 'class="cafe-bar" id="brandBar"' in APP
    assert 'class="app-tabs" aria-label="App 快捷列"' in APP
    assert 'id="cafeMenuButton"' in APP
    assert "eps_quarters" in APP
    assert "for year in (current_year, current_year - 1)" in APP
    assert "for quarter in (1, 2, 3, 4)" in APP
    assert "未登入也可查看" in APP


def test_future_eps_forecast_remains_private():
    assert "fetch('/api/account/eps-forecast/'" in APP
    assert "Authorization:'Bearer '+token" in APP
    assert "未來 EPS consensus 為私人研究資料" in APP


def test_private_forecast_shows_three_year_cagr_and_forward_pe():
    assert "未來三年 EPS CAGR" in APP
    assert "price/eps" in APP
    assert "Forward P/E" in APP
    assert "id='currentStockPrice'" in APP


def test_future_eps_cagr_follows_available_fiscal_years():
    helper = re.search(
        r"function futureEpsSummary\(rows,currentYear\)\{.*?\n\}",
        APP,
        re.DOTALL,
    )
    assert helper is not None
    scenarios = [
        {"currentYear": 2026, "rows": [
            {"fiscal_year": 2028, "eps": 9},
            {"fiscal_year": 2025, "eps": 20},
            {"fiscal_year": 2026, "eps": 4},
            {"fiscal_year": 2029, "eps": 12},
            {"fiscal_year": 2027, "eps": 6},
        ]},
        {"currentYear": 2027, "rows": [
            {"fiscal_year": 2026, "eps": 4},
            {"fiscal_year": 2027, "eps": 6},
            {"fiscal_year": 2028, "eps": 9},
            {"fiscal_year": 2029, "eps": 12},
        ]},
        {"currentYear": 2026, "rows": [
            {"fiscal_year": 2028, "eps": 4},
            {"fiscal_year": 2029, "eps": 6},
            {"fiscal_year": 2030, "eps": 9},
        ]},
        {"currentYear": 2026, "rows": [
            {"fiscal_year": 2026, "eps": 4},
            {"fiscal_year": 2028, "eps": 9},
            {"fiscal_year": 2029, "eps": 12},
        ]},
        {"currentYear": 2026, "rows": [
            {"fiscal_year": 2026, "eps": 0},
            {"fiscal_year": 2027, "eps": 6},
            {"fiscal_year": 2028, "eps": 9},
        ]},
    ]
    script = helper.group(0) + """
const fs=require('fs');
const cases=JSON.parse(fs.readFileSync(0,'utf8'));
process.stdout.write(JSON.stringify(cases.map(c=>futureEpsSummary(c.rows,c.currentYear))));
"""
    result = subprocess.run(
        ["node", "-e", script], input=json.dumps(scenarios),
        text=True, capture_output=True, check=True,
    )
    results = json.loads(result.stdout)
    assert [row["year"] for row in results[0]["years"]] == [2026, 2027, 2028]
    assert abs(results[0]["cagr"] - 50) < 1e-9
    assert [row["year"] for row in results[1]["years"]] == [2027, 2028, 2029]
    assert abs(results[1]["cagr"] - ((2 ** 0.5 - 1) * 100)) < 1e-9
    assert [row["year"] for row in results[2]["years"]] == [2028, 2029, 2030]
    assert abs(results[2]["cagr"] - 50) < 1e-9
    assert results[3]["hasThree"] is False
    assert results[3]["cagr"] is None
    assert results[4]["hasThree"] is True
    assert results[4]["cagr"] is None


def test_fundamental_cache_version_bumped_for_quarterly_eps():
    assert '"fund_v3_%s.json" % symbol.upper()' in APP
