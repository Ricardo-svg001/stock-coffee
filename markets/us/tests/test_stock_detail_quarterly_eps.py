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
    assert "eps_quarters" in APP
    assert "for year in (current_year, current_year - 1)" in APP
    assert "for quarter in (1, 2, 3, 4)" in APP
    assert "未登入也可查看" in APP


def test_future_eps_forecast_remains_private():
    assert "fetch('/api/account/eps-forecast/'" in APP
    assert "Authorization:'Bearer '+token" in APP
    assert "未來 EPS consensus 為私人研究資料" in APP


def test_private_forecast_shows_three_year_cagr_and_forward_pe():
    assert "targets=[2026,2027,2028]" in APP
    assert "Math.pow(targetEps[2]/targetEps[0],1/2)-1" in APP
    assert "price/eps" in APP
    assert "Forward P/E" in APP
    assert "id='currentStockPrice'" in APP


def test_fundamental_cache_version_bumped_for_quarterly_eps():
    assert '"fund_v3_%s.json" % symbol.upper()' in APP
