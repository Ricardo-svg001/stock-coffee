import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { test } from 'node:test';
import assert from 'node:assert/strict';

// Exercise the shipped controller with mocked Firebase boundaries, not real credentials.
const source = readFileSync(new URL('../static/account-landing.js', import.meta.url), 'utf8')
  .replace(/import\s+[\s\S]*?from\s+"[^"]+";/g, '');
const flush = () => new Promise(resolve => setImmediate(resolve));
async function setup({ domain = 'stock-coffee.firebaseapp.com', pending = false,
                       popupError, redirectError, initialUser = null,
                       desktop = false } = {}) {
  const button = { disabled: false, setAttribute() {}, addEventListener(_, fn) { this.click = fn; } };
  const status = { textContent: '', dataset: {} };
  const saved = new Map(pending ? [['sc-google-redirect-started', '1']] : []);
  const calls = { popup: 0, redirect: 0, persistence: 0 };
  let observer;
  const context = {
    document: { getElementById: id => id.endsWith('Button') ? button : status },
    navigator: desktop
      ? { userAgent: 'Mozilla/5.0 Macintosh Chrome', platform: 'MacIntel', maxTouchPoints: 0 }
      : { userAgent: 'iPhone', platform: 'iPhone', maxTouchPoints: 5 },
    location: { host: 'stock-coffee.com' },
    sessionStorage: { getItem: key => saved.get(key), setItem: (k,v) => saved.set(k,v), removeItem: k => saved.delete(k) },
    fetch: async () => ({ ok: true, json: async () => ({ enabled: true, firebase: { authDomain: domain } }) }),
    initializeApp: () => ({}), getAuth: () => ({}),
    GoogleAuthProvider: class { setCustomParameters() {} },
    browserLocalPersistence: {},
    setPersistence: async () => { calls.persistence++; },
    getRedirectResult: async () => null,
    onAuthStateChanged: (_, fn) => { observer = fn; fn(initialUser); },
    signInWithPopup: async () => { calls.popup++; if (popupError) throw { code: popupError }; observer({displayName:'Test member'}); },
    signInWithRedirect: async () => { calls.redirect++; if (redirectError) throw {code:redirectError}; },
    signOut: async () => observer(null),
  };
  runInNewContext(source, context);
  await flush();
  return { button, status, calls, saved };
}

test('iPhone uses popup while auth helper remains cross-origin', async () => {
  const s = await setup(); await s.button.click();
  assert.equal(s.calls.popup, 1); assert.equal(s.calls.redirect, 0);
  assert.equal(s.calls.persistence, 1); assert.equal(s.button.textContent, '登出');
  await s.button.click(); assert.equal(s.button.textContent, '使用 Google 登入');
});
test('iPhone uses redirect once auth domain matches this origin', async () => {
  const s = await setup({domain:'stock-coffee.com'}); await s.button.click();
  assert.equal(s.calls.redirect, 1); assert.equal(s.calls.popup, 0);
  assert.equal(s.saved.get('sc-google-redirect-started'), '1');
});
test('desktop also uses same-origin redirect instead of popup', async () => {
  const s = await setup({domain:'stock-coffee.com', desktop:true}); await s.button.click();
  assert.equal(s.calls.redirect, 1); assert.equal(s.calls.popup, 0);
  assert.equal(s.saved.get('sc-google-redirect-started'), '1');
});
test('blocked popup never falls back to broken cross-origin redirect', async () => {
  const s = await setup({popupError:'auth/popup-blocked'}); await s.button.click();
  assert.equal(s.calls.redirect, 0); assert.match(s.status.textContent, /封鎖/);
  assert.equal(s.button.disabled, false);
});
test('redirect return without user displays explicit failure', async () => {
  const s = await setup({pending:true});
  assert.match(s.status.textContent, /登入未完成/); assert.equal(s.status.dataset.error, '1');
  assert.equal(s.saved.size, 0);
});
test('successful restored user clears pending failure and shows identity', async () => {
  const s = await setup({pending:true, initialUser:{displayName:'Test member'}});
  assert.equal(s.button.textContent, '登出'); assert.match(s.status.textContent, /Test member/);
  assert.equal(s.saved.size, 0);
});
test('failed redirect initiation cleans marker and permits retry', async () => {
  const s = await setup({domain:'stock-coffee.com', redirectError:'auth/network-request-failed'});
  await s.button.click(); assert.equal(s.saved.size, 0);
  assert.match(s.status.textContent, /network-request-failed/); assert.equal(s.button.disabled, false);
});
