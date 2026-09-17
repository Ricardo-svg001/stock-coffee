# Stock Coffee 會員系統設定

這個分支加入第一版會員層，保留未登入使用者原本的免費功能，同時讓登入會員可以把個人資料同步到 PostgreSQL。

## 已實作

- Firebase Authentication：Google + Email/Password
- Cloud Watchlist：同步 `tw_watch` 與風控 `tw_risk_positions`
- Saved Screener：同步 `tw-screen-presets-v1`
- Price Alerts：登入後改用帳號綁定的 PostgreSQL 提醒資料
- Subscription schema：先建立資料模型，尚未接金流

## 1. 建立 Firebase 專案

1. 到 Firebase Console 建立專案。
2. 新增 Web App。
3. Authentication -> Sign-in method：開啟 Google 與 Email/Password。
4. Authentication -> Settings -> Authorized domains：加入 `stock-coffee.com`。
5. Project settings -> General -> Your apps：取得 Web App config。
6. Project settings -> Service accounts：建立私鑰 JSON，完整 JSON 內容放到 Zeabur Secret，不要 commit 到 GitHub。

## 2. Zeabur 環境變數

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

價格推播沿用既有 VAPID：

```text
VAPID_PUBLIC=...
VAPID_PRIVATE=...
VAPID_EMAIL=...
```

會員版價格提醒檢查另外設定：

```text
ALERT_CRON_SECRET=<至少 32 bytes 隨機字串>
```

## 3. 價格提醒排程

收盤資料完成後呼叫：

```http
POST /tw/api/account/alerts/check
X-Cron-Secret: <ALERT_CRON_SECRET>
```

目前邏輯：

- 僅檢查 active 且未過期的提醒
- 目標價預設 ±2%
- 同一提醒同一個台北日最多送一次
- 推播仍使用既有 Web Push / VAPID

可以由 Zeabur 排程功能或其他可信任 scheduler 呼叫；不要把 `ALERT_CRON_SECRET` 放在前端。

## 4. 資料表

程式第一次收到已登入會員 API 時會用 `CREATE TABLE IF NOT EXISTS` 建立：

- `member_users`
- `member_subscriptions`
- `watchlist_items`
- `member_state`
- `saved_screeners`
- `price_alerts`

目前免費方案預設限制：

- 自選股 10 檔
- Saved Screener 20 組
- 價格提醒 3 組

非 free / guest 方案的暫定上限為 100，之後接訂閱系統時再改成正式 entitlement。

## 5. 第一次登入的資料遷移

登入後會自動把這台裝置原本的資料與雲端資料合併：

- `tw_watch`
- `tw_risk_positions`
- `tw-screen-presets-v1`

因此既有使用者不需要手動重新建立自選股或篩選條件。

未登入時仍維持原本 LocalStorage 行為。

## 6. 回退

會員層是獨立 bootstrap。若需要緊急回退，不必移除資料表，只要把 Gunicorn 入口從：

```text
account_bootstrap:app
```

切回：

```text
app:app
```

即可回到原本網站行為。
