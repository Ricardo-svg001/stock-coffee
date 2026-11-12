# 六科講義的公開編輯與版本

/study/ 的講義開放任何人編輯，但編輯只是「待審」。站長用自己的 Google 帳號登入核准後，
才會成為下一版，並提交到 GitHub。這份文件說明資料流與伺服器要設定什麼。

## 資料流

```
訪客按「編輯」改內容並送出
    → 存進 DATA_ROOT/study/edits.db 的 edits 表，狀態 pending（講義不變）
    → 站長用 Google 帳號登入 /study/，在該份講義的「待審」看 diff
    → 核准：寫入 versions 表，並把 static/study/handouts/<id>.md 提交到 GitHub
    → 頁面立刻以 /api/study/overrides 顯示新內容
    → 之後有人跑 scripts/build_study_page.py 並提交，index.html 內嵌的內容才跟上，
      override 隨即自動消失
```

- **講義的原始檔**是 `static/study/handouts/<id>.md`，一份一個檔案，開頭是 JSON frontmatter。
  GitHub 的提交歷史就是版本歷史。
- **index.html** 內嵌一份相同內容，讓頁面不連網也能讀。它由 `scripts/build_study_page.py`
  從那些 .md 檔重建；`--check` 只比對不寫入，可放進 CI。
- **還原**只開放最近兩個版本，而且還原本身會再產生一個新版本（不會刪掉舊版）。
  更舊的版本請在 GitHub 上 revert 該次提交。

## 伺服器要設定的環境變數

寫在 `/home/ubuntu/stock-coffee/.env`，改完 `docker compose up -d` 重啟。

| 變數 | 作用 | 沒設會怎樣 |
| --- | --- | --- |
| `STUDY_OWNER_EMAIL` | 可以核准的 Google 帳號，可用逗號分隔多個 | 沒有人能核准，編輯只會堆在待審 |
| `GOOGLE_CLIENT_ID` | Google Identity Services 的用戶端 ID | 站長登入按鈕會說尚未設定 |
| `GITHUB_TOKEN` | 有本 repo 內容寫入權的權杖 | 核准後版本只存在資料庫，API 回 `synced:false` |
| `GITHUB_REPO` | 預設 `Ricardo-svg001/stock-coffee` | 用預設值 |
| `GITHUB_BRANCH` | 預設 `main` | 用預設值 |
| `STUDY_SESSION_SECRET` | 登入憑證的簽章金鑰 | 每次啟動隨機產生，伺服器重啟後要重新登入 |

### 申請 Google 用戶端 ID

1. 到 Google Cloud Console → API 和服務 → 憑證 → 建立憑證 → OAuth 用戶端 ID。
2. 應用程式類型選「網頁應用程式」。
3. 「已授權的 JavaScript 來源」填 `https://stock-coffee.com`（要在本機試就再加 `http://127.0.0.1:5111`）。
4. 不需要填重新導向 URI，也**不需要用戶端密鑰**：頁面用 Google Identity Services 取得 ID token，
   伺服器再向 Google 的 tokeninfo 驗證，只需要用戶端 ID。
5. 把產生的用戶端 ID 填進 `GOOGLE_CLIENT_ID`。

### GitHub 權杖

用 fine-grained personal access token，只授權這一個 repo 的 **Contents: Read and write**。
填進 `GITHUB_TOKEN`。權杖只放在伺服器的 .env，不要進 repo。

## 維運

- **核准後要記得重建頁面**：在工作電腦上 `git pull`，跑 `python3 scripts/build_study_page.py`，
  提交 index.html。不做也不會壞，只是每次載入會多一次 override 請求。
- **檢查一致性**：`python3 scripts/build_study_page.py --check`。
- **濫用防護**：送出編輯、收回、登入都受每個 IP 十分鐘十次的頻率限制；單份講義最多 20 筆待審、
  全站最多 300 筆；單份講義內容上限 20 萬字。沒有登入的人不能核准，也看不到誰核准的。
- **資料庫**：`DATA_ROOT/study/edits.db`，與註解的 `notes.db` 同一個 volume，會被
  `app/scripts/migrate_export.sh` 一起備份。

## API

| 方法 | 路徑 | 誰可以用 |
| --- | --- | --- |
| GET | `/api/study/me` | 任何人；回傳是否為站長、是否已接 GitHub |
| POST | `/api/study/auth/google` | 任何人；帶 Google ID token，通過才發 cookie |
| POST | `/api/study/auth/logout` | 任何人 |
| GET | `/api/study/overrides` | 任何人；已核准但頁面還沒重建的內容 |
| GET | `/api/study/handouts/<hid>/source` | 任何人；目前生效的內容與 sha |
| POST | `/api/study/handouts/<hid>/edits` | 任何人（要 X-Study-Token） |
| GET | `/api/study/edits`、`/api/study/edits/<id>` | 任何人；後者含 diff |
| DELETE | `/api/study/edits/<id>` | 送出的瀏覽器或站長 |
| POST | `/api/study/edits/<id>/approve`、`/reject` | 只有站長 |
| GET | `/api/study/handouts/<hid>/versions` | 任何人 |
| POST | `/api/study/handouts/<hid>/restore` | 只有站長，且只限最近兩版 |
