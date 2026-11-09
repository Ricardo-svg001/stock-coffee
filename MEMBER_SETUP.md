# Stock Coffee 會員系統設定

這個分支加入第一版會員層，保留未登入使用者原本的免費功能，同時讓登入會員可以把個人資料同步到 PostgreSQL。

## 已實作

- Firebase Authentication：Google（入口首頁登入）
- Cloud Watchlist：同步 `tw_watch` 與風控 `tw_risk_positions`
- Saved Screener：同步 `tw-screen-presets-v1`
- Price Alerts：登入後改用帳號綁定的 PostgreSQL 提醒資料
- Subscription schema：先建立資料模型，尚未接金流

## 1. 建立 Firebase 專案

1. 到 Firebase Console 建立專案。
2. 新增 Web App。
3. Authentication -> Sign-in method：開啟 Google；Email/Password 不需要啟用。
4. Authentication -> Settings -> Authorized domains：加入 `stock-coffee.com`。
5. Project settings -> General -> Your apps：取得 Web App config。
6. Project settings -> Service accounts：建立私鑰 JSON，完整 JSON 內容放到伺服器專案資料夾的 `.env`（見 `docs/deploy.md`），不要 commit 到 GitHub。

## 2. 環境變數（伺服器 `.env`）

本站目前跑在騰訊雲 Lighthouse（東京），環境變數寫在 `/home/ubuntu/stock-coffee/.env`，改完用 `docker compose up -d` 重新建立容器才會生效。2026-11 之前這份文件寫的是 Zeabur，Zeabur 已停止服務。

至少設定：

```text
DATABASE_URL=postgresql://...

FIREBASE_API_KEY=...
FIREBASE_AUTH_DOMAIN=<project-id>.firebaseapp.com
FIREBASE_PROJECT_ID=...
FIREBASE_APP_ID=...
FIREBASE_MESSAGING_SENDER_ID=...
FIREBASE_SERVICE_ACCOUNT_JSON={...完整 service account JSON...}
```

其他會員相關設定：

```text
# 私人研究資料（例如美股 EPS consensus）只允許這些 Firebase 帳戶。
# 可填 email、UID，或兩者同時設定；未設定時一律拒絕存取（fail closed）。
PRIVATE_RESEARCH_EMAILS=<你的 Firebase 登入 email>
# PRIVATE_RESEARCH_UIDS=<你的 Firebase UID>

# 美股 EPS 預估資料源。設定後優先使用 Finnhub，失敗再回退 Nasdaq。
FINNHUB_API_KEY=<Finnhub API key>
# 可選；預設 finnhub,nasdaq
# EPS_FORECAST_PROVIDER_ORDER=finnhub,nasdaq
```

## 3. 資料表

程式第一次收到已登入會員 API 時會用 `CREATE TABLE IF NOT EXISTS` 建立：

- `member_users`
- `member_subscriptions`
- `watchlist_items`
- `member_state`
- `saved_screeners`

舊版建立過的 `price_alerts` 表已不再使用（到價提醒於 2026-11-04 下架），留著不影響運作。

目前免費方案預設限制：

- 自選股 10 檔
- Saved Screener 20 組

非 free / guest 方案的暫定上限為 100，之後接訂閱系統時再改成正式 entitlement。

## 5. 第一次登入的資料遷移

登入後會自動把這台裝置原本的資料與雲端資料合併：

- `tw_watch`
- `tw_risk_positions`
- `tw-screen-presets-v1`

因此既有使用者不需要手動重新建立自選股或篩選條件。

未登入時仍維持原本 LocalStorage 行為。

## 6. iPhone 登入修正：同網域回呼

`account_bootstrap:app` 現在提供 `/__/auth/handler`、`iframe` 及其 JS 的反向代理，
固定轉送至 `FIREBASE_PROJECT_ID` 對應的 Firebase Hosting 網域。
不需要另外架設代理，也不要把這個路徑設成 302 轉址。

請依序啟用（Google 控制台的設定無法只靠 GitHub 部署完成）：

1. 先部署本次程式碼；保留現有 `FIREBASE_AUTH_DOMAIN`。這時 iPhone 改用
   popup 登入，不再強制使用跨網域 redirect。若彈窗被封鎖，介面會明確提示。
2. Firebase Authentication → Settings → Authorized domains，確認包含
   `stock-coffee.com`。
3. 在 Firebase Google 登入所使用的 **同一個 Web OAuth client** 設定
   Authorized redirect URIs，保留原值並新增：
   `https://stock-coffee.com/__/auth/handler`。
4. 確認 `/__/auth/iframe` 和 `/__/auth/handler.js` 由代理提供，沒有被
   CDN、WAF 或 Service Worker 改為入口 HTML；Cloudflare 對 `/__/auth/*`
   必須略過快取。回呼請求的 query/body 不應記錄到存取日誌。
5. 在伺服器 `.env` 設定 `FIREBASE_AUTH_DOMAIN=stock-coffee.com`，保留
   `FIREBASE_PROJECT_ID=stock-coffee`，執行 `docker compose up -d` 重新建立容器。
6. 確認 `/tw/api/account/config` 的 `firebase.authDomain` 變為
   `stock-coffee.com`。iPhone 會自動使用同網域 redirect；桌面維持 popup。

驗收必須在實機分別執行 iPhone Chrome 與主畫面 App：登入返回後顯示姓名和
「登出」，進入台股頁仍顯示帳號，重新開啟仍保留登入，登出後回復未登入。
瀏覽器與主畫面 App 可能各自保存登入狀態，不以兩者共享登入作為驗收條件。
若從登入流程返回但沒有使用者，現在會顯示「登入未完成」而非靜默失敗。
前端只保存非敏感的流程旗標，不自行保存 OAuth token。

回退此修正：將 `FIREBASE_AUTH_DOMAIN` 改回原本的
`stock-coffee.firebaseapp.com` 後重啟，會回到 popup 模式；不必刪除會員資料。

參考：https://firebase.google.com/docs/auth/web/redirect-best-practices#option-3-proxy-auth-requests-to-firebaseappcom

## 7. 回退整個會員層

會員層是獨立 bootstrap。若需要緊急回退，不必移除資料表，只要把 Gunicorn 入口從：

```text
account_bootstrap:app
```

切回：

```text
app:app
```

即可回到原本網站行為。
