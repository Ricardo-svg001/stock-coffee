import { initializeApp } from "https://www.gstatic.com/firebasejs/12.19.0/firebase-app.js";
import {
  getAuth,
  onAuthStateChanged,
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

window.StockCoffeeAccount = {
  api,
  isSignedIn: () => Boolean(state.auth?.currentUser),
};

function setStatus(message, isError = false) {
  if (message) console[isError ? "warn" : "info"](`[Stock Coffee] ${message}`);
}

function menuCopy() {
  const english = document.documentElement.lang.toLowerCase().startsWith("en");
  return english ? {
    signedOutName: "Not signed in",
    signedOutDetail: "Sign in with Google from the Stock Coffee home page.",
    signedInDetail: "Signed in · cloud sync is active",
    fallbackName: "Stock Coffee member",
  } : {
    signedOutName: "尚未登入",
    signedOutDetail: "請從入口首頁使用 Google 登入",
    signedInDetail: "已登入・雲端同步已啟用",
    fallbackName: "Stock Coffee 會員",
  };
}

function renderMemberStatus() {
  const root = document.getElementById("scMemberStatus");
  const avatar = document.getElementById("scMemberAvatar");
  const fallback = document.getElementById("scMemberAvatarFallback");
  const name = document.getElementById("scMemberName");
  const detail = document.getElementById("scMemberDetail");
  if (!root || !avatar || !fallback || !name || !detail) return;

  const copy = menuCopy();
  if (!state.user) {
    root.dataset.signed = "0";
    avatar.hidden = true;
    avatar.removeAttribute("src");
    fallback.hidden = false;
    name.textContent = copy.signedOutName;
    detail.textContent = copy.signedOutDetail;
    return;
  }

  root.dataset.signed = "1";
  name.textContent = state.user.displayName || state.user.email || copy.fallbackName;
  detail.textContent = copy.signedInDetail;
  if (!state.user.photoURL) {
    avatar.hidden = true;
    avatar.removeAttribute("src");
    fallback.hidden = false;
    return;
  }

  avatar.onerror = () => {
    avatar.hidden = true;
    avatar.removeAttribute("src");
    fallback.hidden = false;
  };
  avatar.src = state.user.photoURL;
  avatar.hidden = false;
  fallback.hidden = true;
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
  installAlertFetchBridge();
  renderMemberStatus();
  new MutationObserver(renderMemberStatus).observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["lang"],
  });
  let cfgResponse;
  try {
    const response = await rawFetch(`${PREFIX}/api/account/config`, { cache: "no-store" });
    cfgResponse = await response.json();
  } catch (_) { setStatus("帳號服務暫時無法連線", true); return; }
  if (!cfgResponse.enabled) return;

  const app = initializeApp(cfgResponse.firebase);
  state.auth = getAuth(app);

  onAuthStateChanged(state.auth, async (user) => {
    state.user = user || null; state.profile = null; state.ready = false;
    renderMemberStatus();
    window.dispatchEvent(new CustomEvent("stockcoffee-auth-changed", {
      detail: { signedIn: Boolean(user) },
    }));
    if (!user) return;
    try {
      const me = await api("/me");
      state.profile = { ...(me.user || {}), limits: me.limits || {} };
      await syncAll(false); setStatus("已登入並啟用雲端同步");
    } catch (error) { setStatus(`帳號初始化失敗：${error.message}`, true); }
  });

  setInterval(() => { pushWatchlistIfChanged(); pushScreenersIfChanged(); }, 1800);
}

initializeAuth().catch((error) => { setStatus(`帳號模組載入失敗：${error.message}`, true); });
