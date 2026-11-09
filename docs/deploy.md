# 部署與更新（騰訊雲 Lighthouse）

最後更新：2026-11-09。搬遷到新主機見 `docs/server-migration.md`。

## 目前架構

| 項目 | 內容 |
|---|---|
| 主機 | 騰訊雲國際站 Lighthouse（輕量應用伺服器），東京一區，Starter Type |
| 規格 | 2 核、4GB 記憶體、60GB SSD 系統碟（沒有獨立資料碟）、每月 1536GB 流量、峰值頻寬 30Mbps |
| 系統 | Ubuntu 24.04 + Docker 29 |
| 防火牆 | 80、443、22（TCP） |
| 服務 | Docker Compose 專案 `stock-coffee`，服務 `app`，容器 `stock-coffee-app-1` |
| 專案資料夾 | `/home/ubuntu/stock-coffee`（使用者 `ubuntu`） |
| 資料 | 具名 volume `stock-coffee_pricecache`，掛在容器內 `/data`（`DATA_ROOT=/data`） |
| 環境變數 | 專案資料夾的 `.env`（含金鑰，不進 git） |
| 啟動 | `docker/Dockerfile`：先跑 `scripts/seed_volume.sh`（空 volume 才會從 `backups/` 解壓快取），再 `gunicorn account_bootstrap:app --workers 1 --threads 8` |
| 到期 | 2026-12-04（一個月方案，需續費；到期未續會被回收，volume 一起消失） |

單一 gunicorn worker：背景預抓、快取與頻率限制都在同一個 process 內，不要隨意加 worker。

## 日常更新

```
cd /home/ubuntu/stock-coffee
git pull
docker compose up -d --build
docker compose logs -f --tail=50 app     # 看啟動有沒有錯，Ctrl+C 離開
```

- `--build` 一定要加：程式與 `static/` 都是包在映像裡的。
- 單純改 `.env` 不需要 `--build`，但要 `docker compose up -d`（`restart` 不會重讀環境變數）。
- 部署後重新預抓行情，狀態看 `/api/prefetch-status` 與 `/api/diag`。

## 回復上一版

```
git log --oneline -5
git checkout <上一個好的 commit>
docker compose up -d --build
```
確認沒問題後，再到 GitHub 處理問題 commit，伺服器回到 `git checkout main`。

## 環境變數

程式會讀的變數（實際值只放在伺服器 `.env`，不要寫進 repo）：

| 用途 | 變數 |
|---|---|
| 資料位置 | `DATA_ROOT`（映像內已設 `/data`） |
| 服務 | `PORT`、`PUBLIC_ORIGIN`、`ALLOWED_HOSTS`、`APP_SECRET`、`VISITOR_HMAC_SECRET`、`CRON_TOKEN` |
| 行情資料 | `FINMIND_TOKEN`、`FINNHUB_API_KEY`、`ENABLE_PREFETCH`、`ENABLE_DAILY_UPDATE`、`ENABLE_QUOTES` 與 `EPS_FORECAST_*` 系列 |
| 會員 | `DATABASE_URL`（PostgreSQL）、`FIREBASE_*`（見 `MEMBER_SETUP.md`） |
| 版本更新頁 | `GITHUB_TOKEN`（repo 是私有的，需有讀取權限，見 `docs/version-updates.md`） |
| 外觀／連結 | `BUY_ME_A_COFFEE_URL`、`TW_URL`、`US_URL` |

## 備份

- 資料：`NO_STOP=1 bash scripts/migrate_export.sh`（詳見 `docs/server-migration.md`），產生的壓縮檔含 `.env`，當機密處理。
- 在騰訊雲主控台為實例設定自動快照。備份檔與 volume 在同一顆系統碟，只靠它擋不住實例被回收。

## 如何查出尚未記錄的項目

在伺服器上（SSH 或 OrcaTerm）：

```
# compose 檔放哪（容器的 label 會記錄）
docker inspect stock-coffee-app-1 --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}'
docker inspect stock-coffee-app-1 --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}'
ls -la /home/ubuntu/stock-coffee

# 有哪些服務、哪些 volume、對外開哪些埠
cd /home/ubuntu/stock-coffee && docker compose config --services && docker compose config --volumes
docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Ports}}'
docker port stock-coffee-app-1

# 誰在聽 80 / 443（反向代理或 HTTPS 終止在哪）
sudo ss -tlnp | grep -E ':(80|443|8080)\b'
systemctl list-units --type=service | grep -iE 'nginx|caddy|apache|traefik'
sudo ls /etc/letsencrypt/live 2>/dev/null
```

不要把 `docker compose config` 的完整輸出貼出去（會展開環境變數的值）。

在你自己的電腦上：

```
dig +short NS stock-coffee.com        # 網域的 DNS 服務商（例如 cloudflare.com、domaincontrol.com）
dig +short A stock-coffee.com         # 等於 43.153.143.52 表示直連主機；是別的 IP 多半有 Cloudflare 在前面
curl -sI https://stock-coffee.com | grep -iE '^(server|cf-ray|via)'    # server: cloudflare 表示 Cloudflare 在前面
echo | openssl s_client -connect stock-coffee.com:443 -servername stock-coffee.com 2>/dev/null | openssl x509 -noout -issuer -dates   # 憑證是誰簽的、何時到期
whois stock-coffee.com | grep -iE 'registrar:|name server'
```

判讀：
- A 記錄是 Cloudflare 的 IP：HTTPS 由 Cloudflare 處理，主機只需要回應 Cloudflare。
- A 記錄是 `43.153.143.52`：HTTPS 由主機自己處理，要有 Nginx、Caddy 或 Traefik 之類的程式在聽 443，並有憑證自動更新。

## 待補（尚未記錄）

- HTTPS 憑證與反向代理實際怎麼處理（用上面的指令查出後填入）。
- 網域 DNS 服務商與 TTL。
- compose 檔目前只在伺服器上，不在 repo 裡。
- 舊會員資料（PostgreSQL）已決定不保留。會員功能是否繼續提供、`DATABASE_URL` 要不要保留，另外決定。
