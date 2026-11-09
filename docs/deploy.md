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

## 待補（尚未記錄）

- HTTPS 憑證與反向代理怎麼處理（Nginx、Caddy 或其他）。
- 網域 DNS 服務商與 TTL。
- `DATABASE_URL` 指向哪裡：是同一份 compose 內的資料庫容器，還是外部服務（Zeabur 已停止服務，若原本放在那裡要確認資料已搬出）。`migrate_export.sh` 目前只打包 `/data` volume，**不含 PostgreSQL**。
- compose 檔目前只在伺服器上，不在 repo 裡。
