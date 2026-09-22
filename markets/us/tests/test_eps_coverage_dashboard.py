from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT.joinpath("markets/us/app.py").read_text()
MEMBER = ROOT.joinpath("member_system.py").read_text()


def test_private_eps_coverage_api_is_allowlist_protected():
    assert '@app.get("/api/account/eps-coverage")' in MEMBER
    assert '_private_research_configured()' in MEMBER
    assert '_private_research_allowed(request.firebase_claims)' in MEMBER
    assert '"coverage_pct"' in MEMBER
    assert '"provider_counts"' in MEMBER
    assert '"rows": rows' in MEMBER


def test_private_eps_coverage_page_uses_authenticated_api_only():
    assert '@app.route("/eps-coverage")' in APP
    assert 'meta name="robots" content="noindex,nofollow"' in APP
    assert "fetch('/api/account/eps-coverage'" in APP
    assert "Authorization:'Bearer '+token" in APP
    assert '此頁只讀取目前 Zeabur 快取' in APP
    assert "查看目前 EPS 資料覆蓋" in APP
