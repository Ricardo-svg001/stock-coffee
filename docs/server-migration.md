# 伺服器搬遷（騰訊雲 Lighthouse → 新主機）

目標：換一台主機（例如改買一年期方案）時，不重新輸入任何金鑰，約 15 到 30 分鐘完成。架構與檔案說明見 `docs/deploy.md`。

## 要搬的東西

| 東西 | 位置 | 方式 A（快照） | 方式 B（腳本） |
|---|---|---|---|
| 程式碼 | GitHub `main`，伺服器的 `~/stock-coffee/app` | 一起帶走 | 新主機 `git clone` |
| compose、Caddyfile、`.env`、自動部署腳本 | `~/stock-coffee/` | 一起帶走 | 打包 |
| 部署金鑰（autodeploy 用） | `/root/.ssh/stock_coffee_deploy` | 一起帶走 | 打包 |
| cron（自動部署、DB 備份） | root／ubuntu 的 crontab | 一起帶走 | 還原時自動加 |
| 行情快取、`study/notes.db` | volume `pricecache` | 一起帶走 | 打包 |
| HTTPS 憑證 | volume `caddy_data` | 一起帶走 | 打包 |
| 會員資料庫 | volume `pgdata` | 一起帶走 | `pg_dump` 匯出匯入 |
| DNS | Cloudflare 的 A 記錄 | 最後改 IP | 最後改 IP |

壓縮檔與快照都含 `.env`、部署金鑰，等同密碼，不要放進 git 或公開空間。

## 方式 A：快照 → 自訂映像 → 新主機（最簡單）

整台主機原樣複製，連 cron、金鑰、憑證都帶著，不用重新設定任何東西。需要新主機在同一個地域（東京）。實際選項請在主控台確認，介面可能與這裡描述略有不同。

1. 主控台 → 舊實例 → 快照 → 建立快照，等狀態完成。
2. 用快照建立自訂映像。
3. 購買新實例，映像選「自訂映像」。防火牆開 80、443，22 建議只允許自己的 IP。
4. 新實例開機後 SSH 登入，確認三個容器都在：`docker compose ps`（在 `~/stock-coffee`）。
5. 切換 DNS（見下方）。

快照是某個時間點的複本，快照之後寫進舊主機的資料（新會員、註解）不會帶過去。切換前不要拖太久。

## 方式 B：腳本（任何主機、任何雲）

**舊主機**
```
cd ~/stock-coffee
bash app/scripts/migrate_export.sh
```
會暫停 app 幾秒（db 與 Caddy 照常運作）、打包後自動重啟，產生 `~/stock-coffee-migrate-日期.tar.gz`。不想備份資料庫可加 `WITH_DB=0`。部署金鑰在 root 的資料夾，腳本會用 `sudo` 讀取。

**送到新主機**（在你的電腦上，或直接在舊主機 `scp`）
```
scp ubuntu@舊IP:~/stock-coffee-migrate-*.tar.gz .
scp stock-coffee-migrate-*.tar.gz ubuntu@新IP:~/
```

**新主機**（選 Ubuntu 24.04 + Docker 映像，使用者 `ubuntu`；資料夾位置與名稱請照下面做，`autodeploy.sh` 寫死 `/home/ubuntu/stock-coffee`）
```
mkdir -p ~/stock-coffee
tar -xzf ~/stock-coffee-migrate-*.tar.gz -C ~/stock-coffee --strip-components=1
cd ~/stock-coffee
bash import.sh
```
`import.sh` 會依序：還原設定檔 → 安裝部署金鑰 → `git clone` 程式碼 → 建置映像 → 還原三個 volume 與資料庫 → 啟動 → 用本機測試 → 加入自動部署與每日備份的 cron。結束時會印出後續步驟。

## 切換 DNS（Cloudflare）

網域由 Cloudflare 管理且走代理，所以不用等 TTL，改完幾乎立刻生效。

1. 先在新主機本機測試：`curl -skI https://stock-coffee.com/tw/ --resolve stock-coffee.com:443:127.0.0.1`（`import.sh` 已經做過一次）。
2. Cloudflare → DNS → 把 `stock-coffee.com`、`www`、`us` 三筆 A 記錄的內容改成新 IP，保持橘色雲朵。
3. 用瀏覽器檢查 `https://stock-coffee.com/`、`/study/`、`/tw/`、`/us/`。
4. 確認正常後，**停掉舊主機的服務**：`cd ~/stock-coffee && docker compose stop`，避免兩台同時自動部署、各自寫資料庫。舊主機再保留幾天才退訂。
5. 刪掉兩台主機上的壓縮檔，以及新主機 `~/stock-coffee` 裡解壓出來的 `config/`、`ssh/`、`volumes/`、`db.dump`、`import.sh`、`meta.txt`。

HTTPS 憑證：兩種方式都會帶著 `caddy_data`，新主機的 Caddy 會直接使用既有憑證。如果沒帶（例如重新安裝），Caddy 會在第一個請求到達時自己申請，Cloudflare 可能短暫顯示 525／526 錯誤，通常一兩分鐘內恢復。

## 驗證狀態

`migrate_export.sh` 與 `import.sh` 目前只在模擬的 docker／sudo／git／crontab 指令下驗證過流程（檔案、volume、資料庫與 cron 都有還原），**還沒有在真正的 Docker 與騰訊雲主機上跑過**。第一次實際搬遷前，建議先在舊主機執行一次 `migrate_export.sh`，看輸出有沒有警告。

## 定期備份

`NO_STOP=1 bash app/scripts/migrate_export.sh` 不暫停 app，可當全站備份用（資料庫匯出是一致的，快取檔有極小機率抓到寫到一半）。備份檔仍在同一台主機上，請定期用 `scp` 複製到自己的電腦，或在騰訊雲主控台設定自動快照。
