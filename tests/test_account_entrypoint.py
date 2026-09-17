"""Account entry stays on the gateway landing page; market pages only sync."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_google_only_login_is_a_landing_client():
    source = (ROOT / "static" / "account-landing.js").read_text(encoding="utf-8")

    assert 'from "https://www.gstatic.com/firebasejs/12.19.0/firebase-auth.js"' in source
    assert "GoogleAuthProvider" in source
    assert "signInWithPopup" in source
    assert "signInWithRedirect" in source
    assert "signOut" in source
    assert 'ACCOUNT_CONFIG_URL = "/tw/api/account/config"' in source
    assert "createUserWithEmailAndPassword" not in source
    assert "signInWithEmailAndPassword" not in source
    assert "sendPasswordResetEmail" not in source


def test_taiwan_client_keeps_session_sync_without_a_login_control():
    source = (ROOT / "static" / "account.js").read_text(encoding="utf-8")

    assert "onAuthStateChanged" in source
    assert "syncAll(false)" in source
    assert 'PREFIX = "/tw"' in source
    assert "scAccountBtn" not in source
    assert "position:fixed" not in source
    assert "createUserWithEmailAndPassword" not in source
    assert "signInWithEmailAndPassword" not in source
    assert "renderMemberStatus" in source
    assert "state.user.photoURL" in source
    assert "state.user.displayName || state.user.email" in source


def test_only_taiwan_html_receives_the_cloud_sync_client():
    source = (ROOT / "account_bootstrap.py").read_text(encoding="utf-8")

    assert 'src="/static/account.js"' in source
    assert 'path == "/tw" or path.startswith("/tw/")' in source
    assert "account-ui-fix.js" not in source
