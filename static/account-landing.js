import { initializeApp } from "https://www.gstatic.com/firebasejs/12.19.0/firebase-app.js";
import {
  getAuth,
  getRedirectResult,
  GoogleAuthProvider,
  onAuthStateChanged,
  signInWithPopup,
  signInWithRedirect,
  signOut,
} from "https://www.gstatic.com/firebasejs/12.19.0/firebase-auth.js";

// Firebase persists its session for this origin.  The Taiwan client can use the
// same session after the visitor selects the Taiwan market and starts syncing.
const ACCOUNT_CONFIG_URL = "/tw/api/account/config";
const button = document.getElementById("scLandingAccountButton");
const status = document.getElementById("scLandingAccountStatus");
let auth = null;
let user = null;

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
    if (isIOSLike()) {
      await signInWithRedirect(auth, provider);
      return;
    }
    await signInWithPopup(auth, provider);
  } catch (error) {
    if (["auth/popup-blocked", "auth/cancelled-popup-request"].includes(error.code)) {
      await signInWithRedirect(auth, provider);
      return;
    }
    setStatus(`Google 登入失敗：${error.message}`, true);
  }
}

async function initialize() {
  if (!button) return;

  let config;
  try {
    const response = await fetch(ACCOUNT_CONFIG_URL, { cache: "no-store" });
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
  const provider = new GoogleAuthProvider();
  provider.setCustomParameters({ prompt: "select_account" });

  button.addEventListener("click", async () => {
    if (!user) {
      await continueWithGoogle(provider);
      return;
    }
    try {
      await signOut(auth);
      setStatus("已登出");
    } catch (error) {
      setStatus(`登出失敗：${error.message}`, true);
    }
  });

  try {
    await getRedirectResult(auth);
  } catch (error) {
    setStatus(`登入失敗：${error.message}`, true);
  }

  onAuthStateChanged(auth, (nextUser) => {
    user = nextUser || null;
    render();
  });
}

initialize().catch((error) => {
  if (button) button.disabled = true;
  setStatus(`登入模組載入失敗：${error.message}`, true);
});
