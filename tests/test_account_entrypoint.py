"""Account entry stays on the gateway landing page; market pages only sync/status."""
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


def test_taiwan_menu_status_opens_benefits_or_returns_to_landing():
    source = (ROOT / "static" / "account-tw-menu-actions.js").read_text(encoding="utf-8")

    assert 'CONFIG_URL = "/tw/api/account/config"' in source
    assert 'LANDING_URL = "/?account=login"' in source
    assert "scMemberStatus" in source
    assert "已登入・點此查看會員權益" in source
    assert "台股自選股與風控資料跨裝置同步" in source
    assert "台股已儲存篩選條件雲端同步" in source
    assert "價格提醒" not in source
    assert "公開研究與核心功能仍維持免費使用" in source
    assert "GoogleAuthProvider" not in source
    assert "signInWithPopup" not in source
    assert "signInWithRedirect" not in source


def test_us_menu_reads_same_firebase_session_and_has_no_second_login_flow():
    source = (ROOT / "static" / "account-us-menu.js").read_text(encoding="utf-8")

    assert 'CONFIG_URL = "/tw/api/account/config"' in source
    assert "onAuthStateChanged" in source
    assert "scUsMemberStatus" in source
    assert "已登入・點此查看會員權益" in source
    assert "台股自選股與風控資料跨裝置同步" in source
    assert 'LANDING_URL = "/?account=login"' in source
    assert "GoogleAuthProvider" not in source
    assert "signInWithPopup" not in source
    assert "signInWithRedirect" not in source


def test_market_html_receives_only_the_clients_it_needs():
    source = (ROOT / "account_bootstrap.py").read_text(encoding="utf-8")

    assert 'src="/static/account.js' in source
    assert 'src="/static/account-tw-menu-actions.js' in source
    assert 'src="/static/account-us-menu.js' in source
    assert 'src="/static/daily-menu-shape.js' in source
    assert 'path == "/tw" or path.startswith("/tw/")' in source
    assert 'path == "/us" or path.startswith("/us/")' in source
    assert "market_specific = self.TW_SCRIPTS if is_tw else self.US_SCRIPTS" in source
    assert "self.MARKET_SCRIPTS + market_specific" in source
    assert "account-ui-fix.js" not in source


def test_privacy_policy_covers_google_sign_in_and_member_data():
    policy = (ROOT / "privacy_policy.py").read_text(encoding="utf-8")
    bootstrap = (ROOT / "account_bootstrap.py").read_text(encoding="utf-8")

    assert "Firebase Authentication" in policy
    assert "Firebase UID" in policy
    assert "Google 帳號電子郵件地址" in policy
    assert "Google 顯示名稱" in policy
    assert "Google 個人頭像網址" in policy
    assert "不會取得或保存你的 Google 密碼" in policy
    assert "台股自選股清單與風控狀態" in policy
    assert "已儲存的篩選條件" in policy
    assert "價格提醒" not in policy
    assert "推播" not in policy
    assert "核心工具可在不登入的情況下使用" in policy
    assert "2026 年 9 月 18 日" in policy
    assert "policies.google.com/privacy" in policy
    assert "firebase.google.com/support/privacy" in policy
    assert "_tw_module.PRIVACY_PAGE = CURRENT_PRIVACY_PAGE" in bootstrap
    assert 'sys.modules.get("stockcoffee_us")' in bootstrap
    assert "_us_module.PRIVACY_PAGE = CURRENT_PRIVACY_PAGE" in bootstrap
