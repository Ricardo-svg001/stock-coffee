import { initializeApp } from "https://www.gstatic.com/firebasejs/12.19.0/firebase-app.js";
import {
  createUserWithEmailAndPassword,
  getAuth,
  getRedirectResult,
  GoogleAuthProvider,
  onAuthStateChanged,
  sendPasswordResetEmail,
  signInWithEmailAndPassword,
  signInWithPopup,
  signInWithRedirect,
  signOut,
} from "https://www.gstatic.com/firebasejs/12.19.0/firebase-auth.js";

const PREFIX = "/tw";
const WATCH_KEY = "tw_watch";
const RISK_KEY = "tw_risk_positions";
const SCREEN_KEY = "tw-screen-presets-v1";

const rawFetch = window.fetch.bind(window);
const state = {
  auth: null,
  user: null,
  profile: null,
  ready: false,
  syncing: false,
  lastWatch: "",
  lastScreen: "",
};

function readJSON(key, fallback) {
  try {
    const value = JSON.parse(localStorage.getItem(key) || "null");
    return value == null ? fallback : value;
  } catch (_) {
    return fallback;
  }
}

function writeJSON(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch (_) {}
}

function uniqueSymbols(rows, max = 10) {
  const seen = new Set();
  const out = [];
  for (const raw of Array.isArray(rows) ? rows : []) {
    const symbol = String(raw || "").trim().toUpperCase();
    if (!symbol || seen.has(symbol)) continue;
    seen.add(symbol);
    out.push(symbol);
    if (out.length >= max) break;
  }
  return out;
}

function snapshotWatch() {
  return JSON.stringify({
    symbols: uniqueSymbols(readJSON(WATCH_KEY, []), 100),
    risk_positions: readJSON(RISK_KEY, {}),
  });
}

function snapshotScreen() {
  const rows = readJSON(SCREEN_KEY, []);
  return JSON.stringify(Array.isArray(rows) ? rows : []);
}

async function authHeaders(extra = {}) {
  if (!state.auth || !state.auth.currentUser) return extra;
  const token = await state.auth.currentUser.getIdToken();
  return { ...extra, Authorization: `Bearer ${token}` };
}

async function api(path, options = {}) {
  const opts = { ...options };
  opts.headers = await authHeaders(opts.headers || {});
  if (opts.body && !opts.headers["Content-Type"]) opts.headers["Content-Type"] = "application/json";
  const response = await rawFetch(`${PREFIX}/api/account${path}`, opts);
  let data = {};
  try { data = await response.json(); } catch (_) {}
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function isIOSLike() {
  return /iPad|iPhone|iPod/.test(navigator.userAgent)
    || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
}

function escapeHTML(value) {
  return String(value == null ? "" : value).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function injectUI() {
  if (document.getElementById("scAccountBtn")) return;
  const style = document.createElement("style");
  style.textContent = `
#scAccountBtn{position:fixed;right:12px;top:max(12px,env(safe-area-inset-top));z-index:2147483000;border:1px solid #8A4F2D;background:#F3EBDD;color:#2F4A3A;border-radius:999px;padding:8px 12px;font:700 13px/1.2 system-ui,-apple-system,sans-serif;box-shadow:0 4px 18px #0002;cursor:pointer;max-width:180px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#scAccountBtn[data-signed="1"]{background:#2F4A3A;color:#F3EBDD;border-color:#2F4A3A}
#scAccountModal{position:fixed;inset:0;z-index:2147483100;background:#0008;display:none;align-items:center;justify-content:center;padding:18px}
#scAccountModal.open{display:flex}
#scAccountCard{width:min(430px,100%);max-height:min(760px,92vh);overflow:auto;background:#F7F1E6;color:#2F3028;border-radius:20px;padding:22px;box-shadow:0 20px 80px #0006;font:14px/1.55 system-ui,-apple-system,sans-serif}
#scAccountCard h2{margin:0 0 6px;color:#2F4A3A}#scAccountCard p{margin:6px 0 14px;color:#6D6257}
#scAccountCard input{box-sizing:border-box;width:100%;padding:11px 12px;margin:5px 0;border:1px solid #CDBFAE;border-radius:10px;background:#fff;color:#222;font-size:16px}
#scAccountCard button{border:0;border-radius:10px;padding:10px 12px;cursor:pointer;font-weight:700}
.sc-ac-primary{width:100%;background:#2F4A3A;color:#fff;margin-top:7px}.sc-ac-google{width:100%;background:#fff;color:#333;border:1px solid #CDBFAE!important;margin:8px 0 12px}
.sc-ac-row{display:flex;gap:8px}.sc-ac-row button{flex:1;background:#E9DFD0;color:#4A392E}.sc-ac-meta{border-top:1px solid #D8CCBC;margin-top:15px;padding-top:12px;font-size:13px}
.sc-ac-close{float:right;background:transparent!important;color:#6D6257!important;font-size:18px;padding:2px 6px!important}.sc-ac-status{min-height:20px;margin-top:8px;color:#8A4F2D;font-size:13px}
.sc-ac-user{display:flex;gap:10px;align-items:center;margin:8px 0 14px}.sc-ac-user img{width:38px;height:38px;border-radius:50%;object-fit:cover}.sc-ac-note{background:#EFE6D6;border-radius:12px;padding:10px;margin:10px 0}
@media(max-width:600px){#scAccountBtn{right:8px;top:max(8px,env(safe-area-inset-top));padding:7px 10px}}
`;
  document.head.appendChild(style);

  const button = document.createElement("button");
  button.id = "scAccountBtn";
  button.type = "button";
  button.textContent = "登入";
  button.setAttribute("aria-label", "Stock Coffee 帳號");
  document.body.appendChild(button);

  const modal = document.createElement("div");
  modal.id = "scAccountModal";
  modal.innerHTML = `
<div id="scAccountCard" role="dialog" aria-modal="true" aria-labelledby="scAccountTitle">
  <button class="sc-ac-close" id="scAccountClose" aria-label="關閉">✕</button>
  <h2 id="scAccountTitle">Stock Coffee 帳號</h2>
  <p>登入後可同步自選股、風控設定、篩選條件與到價提醒。</p>
  <div id="scAccountSignedOut">
    <button class="sc-ac-google" id="scGoogleLogin">使用 Google 登入</button>
    <input id="scEmail" type="email" autocomplete="email" placeholder="Email">
    <input id="scPassword" type="password" autocomplete="current-password" placeholder="密碼（至少 6 碼）">
    <button class="sc-ac-primary" id="scEmailLogin">Email 登入</button>
    <div class="sc-ac-row"><button id="scEmailSignup">建立帳號</button><button id="scResetPassword">忘記密碼</button></div>
  </div>
  <div id="scAccountSignedIn" style="display:none">
    <div class="sc-ac-user" id="scAccountUser"></div>
    <div class="sc-ac-note">✓ 已啟用跨裝置同步。原本存在這台裝置的自選股與篩選條件會自動合併到帳號。</div>
    <button class="sc-ac-primary" id="scSyncNow">立即同步</button>
    <button class="sc-ac-google" id="scLogout">登出</button>
  </div>
  <div class="sc-ac-status" id="scAccountStatus"></div>
  <div class="sc-ac-meta">核心研究功能仍可免登入使用；帳號主要用來保存與同步個人資料。</div>
</div>`;
  document.body.appendChild(modal);

  const close = () => modal.classList.remove("open");
  button.addEventListener("click", () => modal.classList.add("open"));
  modal.addEventListener("click", (event) => { if (event.target === modal) close(); });
  document.getElementById("scAccountClose").addEventListener("click", close);
}

function setStatus(message, isError = false) {
  const el = document.getElementById("scAccountStatus");
  if (!el) return;
  el.textContent = message || "";
  el.style.color = isError ? "#A33A2B" : "#8A4F2D";
}

function renderAccount() {
  const button = document.getElementById("scAccountBtn");
  const signedOut = document.getElementById("scAccountSignedOut");
  const signedIn = document.getElementById("scAccountSignedIn");
  const box = document.getElementById("scAccountUser");
  if (!button || !signedOut || !signedIn || !box) return;
  if (!state.user) {
    button.textContent = "登入"; button.dataset.signed = "0";
    signedOut.style.display = ""; signedIn.style.display = "none"; box.innerHTML = ""; return;
  }
  const label = state.user.displayName || state.user.email || "我的帳號";
  button.textContent = label; button.dataset.signed = "1";
  signedOut.style.display = "none"; signedIn.style.display = "";
  const photo = state.user.photoURL ? `<img src="${escapeHTML(state.user.photoURL)}" alt="">` : "";
  const plan = state.profile?.plan || "free";
  box.innerHTML = `${photo}<div><b>${escapeHTML(label)}</b><br><small>${escapeHTML(state.user.email || "")} · ${escapeHTML(plan)}</small></div>`;
}

async function syncWatchlist() {
  const remote = await api("/watchlist");
  const localSymbols = uniqueSymbols(readJSON(WATCH_KEY, []), 100);
  const remoteSymbols = uniqueSymbols(remote.symbols || [], 100);
  const limit = Number(state.profile?.limits?.watchlist || 10);
  const mergedSymbols = uniqueSymbols([...remoteSymbols, ...localSymbols], limit);
  const remotePositions = (remote.risk_positions && typeof remote.risk_positions === "object") ? remote.risk_positions : {};
  const localPositions = readJSON(RISK_KEY, {});
  const mergedPositions = { ...remotePositions, ...(localPositions || {}) };
  Object.keys(mergedPositions).forEach((key) => {
    if (!mergedSymbols.includes(String(key).toUpperCase())) delete mergedPositions[key];
  });
  writeJSON(WATCH_KEY, mergedSymbols); writeJSON(RISK_KEY, mergedPositions);
  await api("/watchlist", { method: "PUT", body: JSON.stringify({ symbols: mergedSymbols, risk_positions: mergedPositions }) });
  state.lastWatch = snapshotWatch();
  try { if (typeof window.rkLoad === "function") window.rkLoad(); if (typeof window.rkRender === "function") window.rkRender(); } catch (_) {}
}

function mergePresets(remoteRows, localRows, max) {
  const map = new Map();
  for (const row of Array.isArray(remoteRows) ? remoteRows : []) if (row && row.id != null) map.set(String(row.id), row);
  for (const row of Array.isArray(localRows) ? localRows : []) if (row && row.id != null) map.set(String(row.id), row);
  return Array.from(map.values()).slice(-max);
}

async function syncScreeners() {
  const remote = await api("/screeners");
  const local = readJSON(SCREEN_KEY, []);
  const limit = Number(state.profile?.limits?.screeners || 20);
  const merged = mergePresets(remote.presets || [], local, limit);
  writeJSON(SCREEN_KEY, merged);
  await api("/screeners", { method: "PUT", body: JSON.stringify({ presets: merged }) });
  state.lastScreen = snapshotScreen();
  try { if (typeof window.refreshScreenTool === "function") { window.refreshScreenTool("1", ""); window.refreshScreenTool("3", ""); } } catch (_) {}
}

async function syncAll(showMessage = false) {
  if (!state.user || state.syncing) return;
  state.syncing = true;
  if (showMessage) setStatus("同步中…");
  try {
    await Promise.all([syncWatchlist(), syncScreeners()]);
    state.ready = true;
    if (showMessage) setStatus("✓ 同步完成");
    if (typeof window.loadAlerts === "function") { try { window.loadAlerts(); } catch (_) {} }
  } catch (error) {
    state.ready = false; setStatus(`同步失敗：${error.message}`, true);
  } finally { state.syncing = false; }
}

async function pushWatchlistIfChanged() {
  if (!state.ready || !state.user || state.syncing) return;
  const now = snapshotWatch();
  if (now === state.lastWatch) return;
  state.lastWatch = now;
  try { await api("/watchlist", { method: "PUT", body: now }); }
  catch (error) { setStatus(`自選股同步失敗：${error.message}`, true); }
}

async function pushScreenersIfChanged() {
  if (!state.ready || !state.user || state.syncing) return;
  const now = snapshotScreen();
  if (now === state.lastScreen) return;
  state.lastScreen = now;
  try { await api("/screeners", { method: "PUT", body: JSON.stringify({ presets: JSON.parse(now) }) }); }
  catch (error) { setStatus(`篩選條件同步失敗：${error.message}`, true); }
}

function installAlertFetchBridge() {
  window.fetch = async function accountAwareFetch(input, init = {}) {
    if (!state.auth?.currentUser || typeof input !== "string") return rawFetch(input, init);
    let url;
    try { url = new URL(input, location.origin); } catch (_) { return rawFetch(input, init); }
    const base = `${PREFIX}/api/alerts`;
    if (!(url.pathname === base || url.pathname.startsWith(`${base}/`))) return rawFetch(input, init);
    const suffix = url.pathname.slice(base.length);
    const accountURL = `${PREFIX}/api/account/alerts${suffix}`;
    const headers = await authHeaders(init.headers || {});
    return rawFetch(accountURL, { ...init, headers });
  };
}

async function initializeAuth() {
  injectUI(); installAlertFetchBridge();
  let cfgResponse;
  try {
    const response = await rawFetch(`${PREFIX}/api/account/config`, { cache: "no-store" });
    cfgResponse = await response.json();
  } catch (_) { setStatus("登入服務暫時無法連線", true); return; }
  if (!cfgResponse.enabled) { setStatus("登入功能尚未完成 Firebase 環境設定"); return; }

  const app = initializeApp(cfgResponse.firebase);
  state.auth = getAuth(app);
  const provider = new GoogleAuthProvider();
  provider.setCustomParameters({ prompt: "select_account" });
  const email = () => document.getElementById("scEmail").value.trim();
  const password = () => document.getElementById("scPassword").value;

  document.getElementById("scGoogleLogin").addEventListener("click", async () => {
    setStatus("開啟 Google 登入…");
    try {
      if (isIOSLike()) { await signInWithRedirect(state.auth, provider); return; }
      await signInWithPopup(state.auth, provider);
    } catch (error) {
      if (["auth/popup-blocked", "auth/cancelled-popup-request"].includes(error.code)) { await signInWithRedirect(state.auth, provider); return; }
      setStatus(`Google 登入失敗：${error.message}`, true);
    }
  });
  document.getElementById("scEmailLogin").addEventListener("click", async () => {
    try { setStatus("登入中…"); await signInWithEmailAndPassword(state.auth, email(), password()); }
    catch (error) { setStatus(`登入失敗：${error.message}`, true); }
  });
  document.getElementById("scEmailSignup").addEventListener("click", async () => {
    try { setStatus("建立帳號中…"); await createUserWithEmailAndPassword(state.auth, email(), password()); }
    catch (error) { setStatus(`建立帳號失敗：${error.message}`, true); }
  });
  document.getElementById("scResetPassword").addEventListener("click", async () => {
    if (!email()) { setStatus("請先輸入 Email", true); return; }
    try { await sendPasswordResetEmail(state.auth, email()); setStatus("✓ 密碼重設信已寄出"); }
    catch (error) { setStatus(`無法寄送重設信：${error.message}`, true); }
  });
  document.getElementById("scLogout").addEventListener("click", async () => {
    await signOut(state.auth); document.getElementById("scAccountModal").classList.remove("open");
  });
  document.getElementById("scSyncNow").addEventListener("click", () => syncAll(true));

  try { await getRedirectResult(state.auth); }
  catch (error) { setStatus(`登入失敗：${error.message}`, true); }

  onAuthStateChanged(state.auth, async (user) => {
    state.user = user || null; state.profile = null; state.ready = false; renderAccount();
    if (!user) { setStatus(""); return; }
    try {
      const me = await api("/me");
      state.profile = { ...(me.user || {}), limits: me.limits || {} };
      renderAccount(); await syncAll(false); setStatus("✓ 已登入並啟用雲端同步");
    } catch (error) { setStatus(`帳號初始化失敗：${error.message}`, true); }
  });

  setInterval(() => { pushWatchlistIfChanged(); pushScreenersIfChanged(); }, 1800);
}

initializeAuth().catch((error) => { injectUI(); setStatus(`登入模組載入失敗：${error.message}`, true); });
