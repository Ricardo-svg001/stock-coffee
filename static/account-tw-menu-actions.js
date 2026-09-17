import { initializeApp, getApps } from "https://www.gstatic.com/firebasejs/12.19.0/firebase-app.js";
import { getAuth, onAuthStateChanged } from "https://www.gstatic.com/firebasejs/12.19.0/firebase-auth.js";

const CONFIG_URL = "/tw/api/account/config";
const LANDING_URL = "/?account=login";

function ensureDialog() {
  let dialog = document.getElementById("scTwMemberBenefitsDialog");
  if (dialog) return dialog;

  const style = document.createElement("style");
  style.textContent = `
    #scMemberStatus{cursor:pointer}
    #scMemberStatus:focus-visible{outline:2px solid var(--caramel);outline-offset:3px}
    .sc-tw-member-dialog[hidden]{display:none!important}.sc-tw-member-dialog{position:fixed;inset:0;z-index:10000;display:grid;place-items:center;padding:18px;background:rgba(26,18,12,.48);backdrop-filter:blur(3px)}
    .sc-tw-member-card{width:min(430px,calc(100vw - 36px));max-height:calc(100dvh - 36px);overflow:auto;box-sizing:border-box;padding:20px;border:1px solid var(--grounds);border-radius:22px;background:var(--foam);box-shadow:var(--shadow);color:var(--espresso)}
    .sc-tw-member-card h2{margin:0 0 8px;font:800 22px var(--font-head)}.sc-tw-member-card p{margin:0 0 12px;color:var(--mocha);font:13px/1.7 var(--font-body)}.sc-tw-member-card ul{margin:10px 0 18px;padding-left:20px;color:var(--espresso);font:13px/1.8 var(--font-body)}.sc-tw-member-card button{width:100%;min-height:42px;border:0;border-radius:12px;background:var(--caramel);color:#fff;font:800 14px var(--font-body);cursor:pointer}
    html[data-theme="c"] .sc-tw-member-card{background:#21343A;border-color:#466068;color:#F5EAD7}html[data-theme="c"] .sc-tw-member-card p,html[data-theme="c"] .sc-tw-member-card ul{color:#D5DED9}
  `;
  document.head.appendChild(style);

  dialog = document.createElement("div");
  dialog.id = "scTwMemberBenefitsDialog";
  dialog.className = "sc-tw-member-dialog";
  dialog.hidden = true;
  dialog.innerHTML = '<section class="sc-tw-member-card" role="dialog" aria-modal="true" aria-labelledby="scTwMemberBenefitsTitle"><h2 id="scTwMemberBenefitsTitle">會員權益</h2><p>你的 Stock Coffee 會員身份已啟用。目前會員功能以台股工具的雲端同步為主，美股會員功能會逐步擴充。</p><ul><li>台股自選股與風控資料跨裝置同步</li><li>台股已儲存篩選條件雲端同步</li><li>台股價格提醒綁定會員帳號</li><li>公開研究與核心功能仍維持免費使用</li></ul><button id="scTwMemberBenefitsClose" type="button">關閉</button></section>';
  document.body.appendChild(dialog);
  dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.hidden = true; });
  dialog.querySelector("#scTwMemberBenefitsClose").addEventListener("click", () => {
    dialog.hidden = true;
    document.getElementById("scMemberStatus")?.focus();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !dialog.hidden) dialog.hidden = true;
  });
  return dialog;
}

function bindStatus(user) {
  const root = document.getElementById("scMemberStatus");
  if (!root) return;
  const dialog = ensureDialog();
  root.setAttribute("role", "button");
  root.setAttribute("tabindex", "0");
  root.setAttribute("aria-label", user ? "查看會員權益" : "回入口首頁登入");

  const activate = () => {
    if (!user) {
      location.href = LANDING_URL;
      return;
    }
    dialog.hidden = false;
    dialog.querySelector("button")?.focus();
  };

  root.onclick = activate;
  root.onkeydown = (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      activate();
    }
  };

  const detail = document.getElementById("scMemberDetail");
  if (detail) detail.textContent = user ? "已登入・點此查看會員權益" : "點此回入口首頁登入";
}

async function start() {
  bindStatus(null);
  let cfg;
  try {
    const response = await fetch(CONFIG_URL, { cache: "no-store" });
    cfg = await response.json();
  } catch (_) { return; }
  if (!cfg?.enabled || !cfg.firebase) return;

  const app = getApps().length ? getApps()[0] : initializeApp(cfg.firebase);
  const auth = getAuth(app);
  onAuthStateChanged(auth, (user) => bindStatus(user || null));
}

start().catch(() => {});
