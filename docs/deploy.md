# 部署與更新（騰訊雲 Lighthouse）

最後更新：2026-11-09，依伺服器實際檔案整理。搬遷到新主機見 `docs/server-migration.md`。

## 一句話

合併到 GitHub `main` 之後，**不用做任何事**：伺服器每 5 分鐘自動檢查，有新版就重建並重啟 app，通常 5 到 10 分鐘內上線。

## 架構

```
使用者 ─▶ Cloudflare（DNS＋代理，HTTPS）─▶ 主機 80/443 ─▶ Caddy ─▶ app:8080（gunicorn）─▶ db（PostgreSQL）
```

| 項目 | 內容 |
|---|---|
| 主機 | 騰訊雲國際站 Lighthouse，東京一區，Starter Type：2 核、4GB、60GB SSD 系統碟（沒有獨立資料碟）、每月 1536GB 流量、峰值 30Mbps |
| 系統 | Ubuntu 24.04 + Docker 29 |
| 到期 | 2026-12-04（一個月方案；到期未續會被回收，所有 volume 一起消失） |
| 防火牆 | 80、443、22（TCP，來源全部 IPv4） |
| DNS | Cloudflare（NS：`ryan.ns.cloudflare.com`、`kristina.ns.cloudflare.com`），A 記錄走 Cloudflare 代理（橘色雲朵）。網域：`stock-coffee.com`、`www`、`us` |
| HTTPS | Caddy 自動向 Let's Encrypt 申請並續期憑證（憑證存在 volume `caddy_data`）；Cloudflare 到 Caddy 之間也是 HTTPS |
| 容器 | `stock-coffee-app-1`（Flask／gunicorn，單一 worker）、`stock-coffee-caddy-1`（caddy:2，唯一對外的容器）、`stock-coffee-db-1`（postgres:17，不開對外埠） |
| Volume | `pgdata`（資料庫）、`pricecache`（app 的 `/data`，行情快取、`study/notes.db` 等）、`caddy_data`、`caddy_config`，Docker 實際名稱前面加 `stock-coffee_` |

## 伺服器上的檔案（`/home/ubuntu/stock-coffee/`）

| 檔案 | 用途 |
|---|---|
| `docker-compose.yml`、`Caddyfile` | 服務與反向代理設定（只在伺服器，不在 repo） |
| `.env` | 環境變數與金鑰（含 `POSTGRES_PASSWORD`、`PG_MAJOR`、Firebase 等），權限 600，不進 git |
| `app/` | repo 的淺層 clone（`--depth 1`），compose 以 `./app` 建置映像 |
| `autodeploy.sh` | 自動部署，由 cron 每 5 分鐘執行 |
| `update.sh` | 手動更新（`sh update.sh`，加 `--force` 強制重建） |
| `backup_db.sh` | 資料庫備份，輸出 `backups/daily/*.dump`，保留 14 天 |
| `deploy.log`、`.deployed`、`.attempted` | 自動部署的紀錄與狀態（內容是 commit SHA） |
| `.env.bak-*`、`.env.save*` | 舊的 `.env` 備份，內含金鑰；確認不需要後請刪除 |
| 外層的 `api/`、`docs/`、`games/`、`markets/`…… | 11/5 的舊副本，compose 不使用它們（只用 `app/`），可在確認後清除 |

## 自動部署怎麼運作（`autodeploy.sh`）

1. cron 每 5 分鐘執行；上一次還沒結束就跳過（`flock`）。
2. 用部署金鑰 `/root/.ssh/stock_coffee_deploy` 對 GitHub 取得 `main` 最新 commit。
3. 和 `.deployed` 相同就結束；和 `.attempted` 相同（同一版建置失敗過）也結束，**不會重試**。
4. `git reset --hard` 到新版 → `docker compose up -d --build app` → 等 20 秒 → 檢查 `/tw/` 有回應。
5. 有回應就把 SHA 寫進 `.deployed`；沒有就在 `deploy.log` 留警告。

### 確認新版已上線
```
cd /home/ubuntu/stock-coffee
tail -5 deploy.log          # 最後應有「部署完成」
cat .deployed               # 應等於 GitHub main 最新 commit 的 SHA
```

### 部署失敗時
```
docker compose logs --tail=80 app     # 看錯誤
```
修好後在 GitHub 推新的 commit 就會自動再試。想用同一版重試：`rm .attempted`。

### 手動更新或回復
- 立刻更新：`sh update.sh`（或 `sh update.sh --force`）。
- 回復：在 GitHub 開 revert PR 合併，等自動部署。緊急時：`git -C app reset --hard <好的 SHA> && docker compose up -d --build app`。這種手動回復會停留到下一次 `main` 有新 commit 為止。

## 設定變更

- 改 `.env` 後要 `docker compose up -d`（`restart` 不會重讀環境變數）。步驟見下一節。
- 改 `Caddyfile` 後：`docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile`。
- 程式讀取的環境變數清單見 `MEMBER_SETUP.md` 與各 `app.py`；值只放 `.env`，不要寫進 repo。

## 改 `.env` 新增或修改環境變數

`.env` 只在伺服器上，不在 repo 裡，所以一定要連進主機改。

### 為什麼只改 `.env` 就夠

`docker-compose.yml` 的 app 服務寫了 `env_file: .env`，**整份 `.env` 都會進容器**，新增變數不必動 compose 檔。
底下那段 `environment:` 只是另外指定 `TZ`、`PORT`、`DATA_ROOT`、`DATABASE_URL`；同名時以 `environment:` 為準，
所以不要在 `.env` 裡覆寫這四個。

### 步驟

1. **連進伺服器**：`ssh root@43.153.143.52`，或在騰訊雲 Lighthouse 實例頁面按「登入」開網頁終端機。

2. **進到專案目錄**（compose 必須在這裡執行）：
   ```sh
   cd /home/ubuntu/stock-coffee
   ```

3. **先備份**（內含金鑰，確認新設定沒問題後要刪掉）：
   ```sh
   cp -a .env .env.bak-$(date +%F)
   ```

4. **編輯**：
   ```sh
   nano .env
   ```
   存檔是 `Ctrl+O` → `Enter` → `Ctrl+X`。沒有 nano 就 `apt update && apt install -y nano`，
   或用 `vi .env`（`i` 編輯、`Esc` 後 `:wq` 存檔）。

   寫法：一行一個 `NAME=value`，**等號前後不要空格，值不要加引號**；值裡含空白或 `#` 時才用雙引號包住。
   要產生隨機值時，可以直接產生並附加到檔尾，避免複製貼上出錯：
   ```sh
   echo "STUDY_SESSION_SECRET=$(openssl rand -hex 32)" >> .env
   ```

5. **檢查有沒有貼歪**（只列變數名稱，不會印出值）：
   ```sh
   grep -oE '^[A-Za-z_][A-Za-z0-9_]*=' .env | tail -8
   ```
   每一行開頭都不該有空白；名稱重複時以**最後一行**為準。

6. **套用**：
   ```sh
   docker compose up -d
   ```
   `docker compose restart` 不會重讀環境變數，一定要用 `up -d`。

7. **驗證**：
   ```sh
   docker compose exec app sh -c 'test -n "$GOOGLE_CLIENT_ID" && echo set || echo missing'
   curl -s https://stock-coffee.com/api/study/me
   ```
   第一行只回報有沒有設到，不會把金鑰印在畫面上；要看實際值才用 `docker compose exec app printenv NAME`。

### 注意

- `.env` 權限是 600、不進 git。`.env.bak-*` 與 `migrate_export.sh` 產出的壓縮檔都含金鑰，視為機密。
- 自動部署只動 `app/`（repo 的 clone），**不會覆蓋 `.env`**，所以設定不會被部署洗掉。
- 要刪掉一個變數就整行移除再 `up -d`；只留 `NAME=` 會變成空字串，程式可能當成「有設定但值是空的」。
- 搬到新主機時 `.env` 會跟著 `migrate_export.sh` 一起打包，見 `docs/server-migration.md`。
- 講義編輯功能用到的四個變數（`GOOGLE_CLIENT_ID`、`STUDY_OWNER_EMAIL`、`GITHUB_TOKEN`、
  `STUDY_SESSION_SECRET`）的意義與申請方式見 `docs/study-editing.md`。

## 備份

- 資料庫：`backup_db.sh` 每天 03:30 自動執行，`~/stock-coffee/backups/daily/` 已有 2026-11-04 起每天的 `.dump`（保留 14 天）。排程在 **ubuntu** 使用者的 crontab，查看用 `crontab -u ubuntu -l`。
  - 用 root 登入時，`crontab -l` 和 `sudo crontab -l` 看到的是同一份（root 的），**看不到 ubuntu 的排程**。root 的 crontab 只放 `autodeploy.sh`。
  - 不要把 `backup_db.sh` 加進 root 的 crontab：腳本用 `$HOME/stock-coffee`，root 的 `$HOME` 是 `/root`，會失敗（`can't cd to /root/stock-coffee`）。
  - 手動備份請用 ubuntu 執行：`sh /home/ubuntu/stock-coffee/backup_db.sh`。
- 全部資料（volume、設定、金鑰、資料庫）：`bash app/scripts/migrate_export.sh`，產出的壓縮檔含 `.env` 與部署金鑰，視為機密。
- 這些備份都和 volume 在同一顆系統碟上。請在騰訊雲主控台設定自動快照，並偶爾把備份檔用 `scp` 複製回自己的電腦。

## 還沒確認的事

- Cloudflare 的 SSL/TLS 模式（建議 Full (strict)）。
- `.env` 的完整變數名稱清單。
- `gen_env.sh`、`setenv.sh` 的用途（看起來是 11/4 初次設定時的輔助腳本）。
