from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT.joinpath("markets/us/app.py").read_text()
MEMBER = ROOT.joinpath("member_system.py").read_text()


def test_eps_coverage_api_is_public_cache_only():
    assert '@app.get("/api/eps-coverage")' in MEMBER
    assert '@app.get("/api/account/eps-coverage")' in MEMBER
    assert '"coverage_pct"' in MEMBER
    assert '"provider_counts"' in MEMBER
    assert '"rows": rows' in MEMBER
    block = MEMBER.split("def us_eps_coverage_payload", 1)[1].split("\ndef ", 1)[0]
    assert "allow_network=False" in block


def test_eps_coverage_page_uses_public_api():
    assert '@app.route("/eps-coverage")' in APP
    assert 'meta name="robots" content="noindex,nofollow"' in APP
    assert "fetch('/api/eps-coverage'" in APP
    assert "此頁只讀取伺服器快取" in APP
    assert "查看目前 EPS 資料覆蓋" in APP
