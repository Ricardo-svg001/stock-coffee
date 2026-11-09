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

- 改 `.env` 後要 `docker compose up -d`（`restart` 不會重讀環境變數）。
- 改 `Caddyfile` 後：`docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile`。
- 程式讀取的環境變數清單見 `MEMBER_SETUP.md` 與各 `app.py`；值只放 `.env`，不要寫進 repo。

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
