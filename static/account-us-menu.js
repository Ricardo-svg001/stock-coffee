import { initializeApp, getApps } from "https://www.gstatic.com/firebasejs/12.19.0/firebase-app.js";
import { getAuth, onAuthStateChanged } from "https://www.gstatic.com/firebasejs/12.19.0/firebase-auth.js";

const CONFIG_URL = "/tw/api/account/config";
const LANDING_URL = "/?account=login";

function ensureUI() {
  const menuHead = document.querySelector("#sidebar .menu-head > div");
  if (!menuHead || document.getElementById("scUsMemberStatus")) return null;

  const style = document.createElement("style");
  style.textContent = `
    .sc-us-member{display:flex;align-items:center;gap:9px;width:100%;margin:10px 0 0;padding:8px 9px;box-sizing:border-box;border:1px solid var(--grounds);border-radius:13px;background:var(--milk);color:var(--espresso);cursor:pointer;text-align:left;font:inherit}
    .sc-us-member:hover,.sc-us-member:focus-visible{border-color:var(--caramel);outline:none}
    .sc-us-member[data-signed="1"]{background:#EDF2E9;border-color:rgba(61,90,69,.22)}
    .sc-us-avatar{display:grid;place-items:center;flex:0 0 32px;width:32px;height:32px;overflow:hidden;border-radius:50%;background:#E6D4B9;color:var(--caramel-2);font-size:15px}
    .sc-us-avatar img{display:block;width:100%;height:100%;object-fit:cover}
    .sc-us-copy{display:grid;min-width:0;gap:1px;line-height:1.3}.sc-us-copy b,.sc-us-copy small{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.sc-us-copy b{color:var(--espresso);font:800 12px var(--font-body)}.sc-us-copy small{color:var(--mocha);font:400 10.5px/1.35 var(--font-body)}
    html[data-theme="c"] .sc-us-member{background:#192C32;border-color:#466068}html[data-theme="c"] .sc-us-member[data-signed="1"]{background:#21343A}html[data-theme="c"] .sc-us-copy b{color:#F5EAD7}html[data-theme="c"] .sc-us-copy small{color:#B9C8C2}
    .sc-member-dialog[hidden]{display:none!important}.sc-member-dialog{position:fixed;inset:0;z-index:10000;display:grid;place-items:center;padding:18px;background:rgba(26,18,12,.48);backdrop-filter:blur(3px)}
    .sc-member-card{width:min(430px,calc(100vw - 36px));max-height:calc(100dvh - 36px);overflow:auto;box-sizing:border-box;padding:20px;border:1px solid var(--grounds);border-radius:22px;background:var(--foam);box-shadow:var(--shadow);color:var(--espresso)}
    .sc-member-card h2{margin:0 0 8px;font:800 22px var(--font-head)}.sc-member-card p{margin:0 0 12px;color:var(--mocha);font:13px/1.7 var(--font-body)}.sc-member-card ul{margin:10px 0 18px;padding-left:20px;color:var(--espresso);font:13px/1.8 var(--font-body)}.sc-member-card button{width:100%;min-height:42px;border:0;border-radius:12px;background:var(--caramel);color:#fff;font:800 14px var(--font-body);cursor:pointer}
    html[data-theme="c"] .sc-member-card{background:#21343A;border-color:#466068;color:#F5EAD7}html[data-theme="c"] .sc-member-card p,html[data-theme="c"] .sc-member-card ul{color:#D5DED9}
  `;
  document.head.appendChild(style);

  const button = document.createElement("button");
  button.type = "button";
  button.id = "scUsMemberStatus";
  button.className = "sc-us-member";
  button.dataset.signed = "0";
  button.innerHTML = '<span class="sc-us-avatar" aria-hidden="true"><img id="scUsMemberAvatar" alt="" hidden><span id="scUsMemberFallback">☕</span></span><span class="sc-us-copy"><b id="scUsMemberName">尚未登入</b><small id="scUsMemberDetail">點此回入口首頁登入</small></span>';
  menuHead.appendChild(button);

  const dialog = document.createElement("div");
  dialog.id = "scMemberBenefitsDialog";
  dialog.className = "sc-member-dialog";
  dialog.hidden = true;
  dialog.innerHTML = '<section class="sc-member-card" role="dialog" aria-modal="true" aria-labelledby="scMemberBenefitsTitle"><h2 id="scMemberBenefitsTitle">會員權益</h2><p>你的 Stock Coffee 會員身份已啟用。目前會員功能以台股工具的雲端同步為主，美股會員功能會逐步擴充。</p><ul><li>台股自選股與風控資料跨裝置同步</li><li>台股已儲存篩選條件雲端同步</li><li>台股價格提醒綁定會員帳號</li><li>公開研究與核心功能仍維持免費使用</li></ul><button id="scMemberBenefitsClose" type="button">關閉</button></section>';
  document.body.appendChild(dialog);
  dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.hidden = true; });
  dialog.querySelector("#scMemberBenefitsClose").addEventListener("click", () => { dialog.hidden = true; button.focus(); });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape" && !dialog.hidden) dialog.hidden = true; });
  return { button, dialog };
}

function render(user, ui) {
  if (!ui) return;
  const name = document.getElementById("scUsMemberName");
  const detail = document.getElementById("scUsMemberDetail");
  const avatar = document.getElementById("scUsMemberAvatar");
  const fallback = document.getElementById("scUsMemberFallback");
  ui.button.dataset.signed = user ? "1" : "0";
  if (!user) {
    name.textContent = "尚未登入";
    detail.textContent = "點此回入口首頁登入";
    avatar.hidden = true; avatar.removeAttribute("src"); fallback.hidden = false;
    ui.button.onclick = () => { location.href = LANDING_URL; };
    return;
  }
  name.textContent = user.displayName || user.email || "Stock Coffee 會員";
  detail.textContent = "已登入・點此查看會員權益";
  if (user.photoURL) {
    avatar.src = user.photoURL; avatar.hidden = false; fallback.hidden = true;
    avatar.onerror = () => { avatar.hidden = true; avatar.removeAttribute("src"); fallback.hidden = false; };
  } else {
    avatar.hidden = true; avatar.removeAttribute("src"); fallback.hidden = false;
  }
  ui.button.onclick = () => { ui.dialog.hidden = false; ui.dialog.querySelector("button")?.focus(); };
}

async function start() {
  const ui = ensureUI();
  if (!ui) return;
  let cfg;
  try {
    const response = await fetch(CONFIG_URL, { cache: "no-store" });
    cfg = await response.json();
  } catch (_) { return; }
  if (!cfg?.enabled || !cfg.firebase) return;
  const app = getApps().length ? getApps()[0] : initializeApp(cfg.firebase);
  const auth = getAuth(app);
  onAuthStateChanged(auth, (user) => render(user || null, ui));
}

start().catch(() => {});
