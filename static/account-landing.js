import { initializeApp } from "https://www.gstatic.com/firebasejs/12.19.0/firebase-app.js";
import {
  getAuth,
  getRedirectResult,
  GoogleAuthProvider,
  onAuthStateChanged,
  signInWithPopup,
  signInWithRedirect,
  signOut,
  setPersistence,
  browserLocalPersistence,
} from "https://www.gstatic.com/firebasejs/12.19.0/firebase-auth.js";

// Firebase persists its session for this origin.  The Taiwan client can use the
// same session after the visitor selects the Taiwan market and starts syncing.
const ACCOUNT_CONFIG_URL = "/tw/api/account/config";
const button = document.getElementById("scLandingAccountButton");
const status = document.getElementById("scLandingAccountStatus");
let auth = null;
let user = null;
let redirectReady = false;
let busy = false;
const PENDING_KEY = "sc-google-redirect-started";

function pendingRedirect(value) {
  try {
    if (value === true) sessionStorage.setItem(PENDING_KEY, "1");
    if (value === false) sessionStorage.removeItem(PENDING_KEY);
    return sessionStorage.getItem(PENDING_KEY) === "1";
  } catch (_) { return false; }
}

function setStatus(message, isError = false) {
  if (!status) return;
  status.textContent = message || "";
  status.dataset.error = isError ? "1" : "0";
}

function labelFor(currentUser) {
  return currentUser?.displayName || currentUser?.email || "Google 帳號";
}

function render() {
  if (!button) return;
  if (!user) {
    button.textContent = "使用 Google 登入";
    button.setAttribute("aria-label", "使用 Google 登入 Stock Coffee");
    return;
  }
  button.textContent = "登出";
  button.setAttribute("aria-label", `登出 ${labelFor(user)}`);
  setStatus(`已使用 ${labelFor(user)} 登入；進入台股咖啡館後會自動同步。`);
}

function isIOSLike() {
  return /iPad|iPhone|iPod/.test(navigator.userAgent)
    || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
}

async function continueWithGoogle(provider) {
  setStatus("開啟 Google 登入…");
  try {
    // Same-origin Firebase redirect is now the primary path on every device.
    // It avoids desktop popup blockers and the storage-partitioning issue that
    // previously affected iPhone. Popup remains only as a fallback when the
    // deployment has not enabled the same-origin auth helper yet.
    if (redirectReady) {
      pendingRedirect(true);
      await signInWithRedirect(auth, provider);
      return;
    }
    await signInWithPopup(auth, provider);
  } catch (error) {
    if (error.code === "auth/popup-blocked" && redirectReady) {
      try {
        pendingRedirect(true);
        await signInWithRedirect(auth, provider);
      } catch (redirectError) {
        pendingRedirect(false);
        setStatus(`Google 登入失敗（${redirectError.code || "unknown"}），請再試一次。`, true);
      }
      return;
    }
    pendingRedirect(false);
    if (error.code === "auth/popup-blocked") {
      setStatus("登入視窗被封鎖，請允許此網站開啟彈出視窗後重試。", true);
    } else if (error.code === "auth/popup-closed-by-user") {
      setStatus("登入尚未完成，請再次點選 Google 登入。", true);
    } else {
      setStatus(`Google 登入失敗（${error.code || "unknown"}），請再試一次。`, true);
    }
  }
}

async function initialize() {
  if (!button) return;
  button.disabled = true;
  setStatus("確認登入狀態…");

  let config;
  try {
    const response = await fetch(ACCOUNT_CONFIG_URL, { cache: "no-store" });
    if (!response.ok) throw new Error("config unavailable");
    config = await response.json();
  } catch (_) {
    button.disabled = true;
    setStatus("登入服務暫時無法連線", true);
    return;
  }

  if (!config.enabled) {
    button.disabled = true;
    setStatus("登入功能尚未完成設定", true);
    return;
  }

  const firebaseApp = initializeApp(config.firebase);
  auth = getAuth(firebaseApp);
  // Enable redirect only after deployment has configured the same-origin helper.
  redirectReady = config.firebase.authDomain === location.host;
  await setPersistence(auth, browserLocalPersistence);
  const provider = new GoogleAuthProvider();
  provider.setCustomParameters({ prompt: "select_account" });

  button.addEventListener("click", async () => {
    if (busy) return;
    busy = true;
    button.disabled = true;
    try {
      if (!user) {
        await continueWithGoogle(provider);
      } else {
        await signOut(auth);
        setStatus("已登出");
      }
    } catch (error) {
      setStatus(`帳號操作失敗（${error.code || "unknown"}），請再試一次。`, true);
    } finally {
      busy = false;
      button.disabled = false;
    }
  });

  const wasRedirecting = pendingRedirect();
  let redirectFailed = false;
  try {
    await getRedirectResult(auth);
  } catch (error) {
    redirectFailed = true;
    setStatus(`登入失敗（${error.code || "unknown"}），請再試一次。`, true);
  }

  let firstState = true;
  onAuthStateChanged(auth, (nextUser) => {
    user = nextUser || null;
    render();
    if (firstState) {
      if (!user && !redirectFailed) {
        setStatus(wasRedirecting
          ? "登入未完成：返回網站後未取得登入狀態，請重新登入。"
          : "", wasRedirecting);
      }
      pendingRedirect(false);
      firstState = false;
    }
    button.disabled = busy;
  });
}

initialize().catch((error) => {
  if (button) button.disabled = true;
  setStatus(`登入模組載入失敗（${error.code || "unknown"}），請確認瀏覽器允許儲存網站資料。`, true);
});
