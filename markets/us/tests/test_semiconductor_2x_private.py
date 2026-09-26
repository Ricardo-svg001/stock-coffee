import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP_PATH = ROOT / "markets/us/app.py"
MEMBER_PATH = ROOT / "member_system.py"
APP = APP_PATH.read_text()
MEMBER = MEMBER_PATH.read_text()


def test_modified_python_files_still_parse():
    ast.parse(APP)
    ast.parse(MEMBER)


def test_private_sox_strategy_uses_owner_rule():
    assert 'SEMICONDUCTOR_2X_BAND_PCT = 3.0' in APP
    assert '_fred_series_raw("NASDAQSOX", years=2)' in APP
    assert '_fred_series_raw("USREC", years=2)' in APP
    assert '_fred_series_raw("SAHMREALTIME", years=2)' in APP
    assert 'near_100ma = abs(gap_pct) <= float(band_pct)' in APP
    assert 'recession_block = nber_recession or sahm_triggered' in APP
    assert '"symbol": "USD"' in APP
    assert '"tracked_index": "Dow Jones U.S. Semiconductors Index"' in APP


def test_private_link_is_hidden_until_allowlist_access_succeeds():
    assert 'id="privateSox2xEntry" style="display:none' in APP
    assert "fetch('/api/account/private-research-access'" in APP
    assert "if(access.ok&&body.allowed===true)entry.style.display='block'" in APP
    assert 'href="/private/semiconductor-2x"' in APP


def test_private_strategy_api_is_server_side_allowlist_protected():
    assert '@app.get("/api/account/semiconductor-2x-signal")' in MEMBER
    assert '@_auth_required' in MEMBER
    block = MEMBER.split('@app.get("/api/account/semiconductor-2x-signal")', 1)[1]
    block = block.split('@app.get("/api/account/eps-forecast/<symbol>")', 1)[0]
    assert '_private_research_configured()' in block
    assert '_private_research_allowed(request.firebase_claims)' in block
    assert 'market_module.get_semiconductor_2x_signal()' in block


def test_private_strategy_page_never_embeds_signal_payload():
    assert '@app.route("/private/semiconductor-2x")' in APP
    assert 'meta name="robots" content="noindex,nofollow"' in APP
    assert "fetch('/api/account/semiconductor-2x-signal'" in APP
    assert "Authorization:'Bearer '+token" in APP
    assert 'Cache-Control' in APP
