import { getAuth } from "https://www.gstatic.com/firebasejs/12.19.0/firebase-auth.js";

// The legacy Taiwan page calls /api/alerts before PrefixMiddleware rewrites it
// to /tw/api/alerts.  Keep both spellings so a signed-in user always reaches
// the account-owned alert records while anonymous users keep the old cid flow.
const previousFetch = window.fetch.bind(window);

function matchLegacyAlert(pathname) {
  const roots = ["/api/alerts", "/tw/api/alerts"];
  for (const root of roots) {
    if (pathname === root || pathname.startsWith(root + "/")) {
      return { root, suffix: pathname.slice(root.length) };
    }
  }
  return null;
}

window.fetch = async function memberAlertFetch(input, init = {}) {
  if (typeof input !== "string") return previousFetch(input, init);
  let url;
  try { url = new URL(input, location.origin); }
  catch (_) { return previousFetch(input, init); }

  const matched = matchLegacyAlert(url.pathname);
  if (!matched) return previousFetch(input, init);

  let auth;
  try { auth = getAuth(); }
  catch (_) { return previousFetch(input, init); }
  if (!auth.currentUser) return previousFetch(input, init);

  const token = await auth.currentUser.getIdToken();
  const headers = new Headers(init.headers || {});
  headers.set("Authorization", `Bearer ${token}`);
  return previousFetch(`/tw/api/account/alerts${matched.suffix}`, { ...init, headers });
};
