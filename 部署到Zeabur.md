# 合併站部署到 Zeabur

兩個市場同一個服務。`stock-coffee.com/` 目前是品牌頁留白（之後再做形象）。篩選主頁在 `/tw`（台股）與 `/us`（美股）。

## 目前狀態（2026-09-05）

- GitHub（private）：https://github.com/Ricardo-svg001/stock-coffee
- Zeabur 專案 `stock-project`（東京 2C 4GB）：https://zeabur.com/projects/6a9c067d73ae037aa4de2a78/services/6a9c075265581f9cf63cf1eb?envID=6a9c067dd995a4aa968786da
- 服務已用 Dockerfile（Python 3.12.7 + gunicorn timeout 1800）部署且 **RUNNING**
- 容器內已解過股價：`/data/tw`、`/data/us`（有 `/data/.seeded`）
- 這次是 CLI 上傳，**還沒接 GitHub 自動部署**。之後在 Zeabur 服務設定把 repo `Ricardo-svg001/stock-coffee` 連上，push `main` 才會自動更新。
- **Volume 請你在畫面掛**：服務 → Volumes → Volume ID `cache`、Mount Directory `/data`。掛上會清空 `/data`，接著重啟，啟動腳本會再從映像裡的 tar 解一次。

## 股價備份

本機已從目前快取打好備份：

- `backups/tw-cache-*.tar.gz`（約 20MB，1429 檔）
- `backups/us-cache-*.tar.gz`（約 10MB，2572 檔）
- 解壓位置：`data/tw`、`data/us`

再打一份：

```
python3 scripts/backup_cache.py
```

Render 持久磁碟若比本機新，上線前請從 Render shell 把 `/opt/render/project/src/cache` 再下載一次覆蓋 `data/`。

## Zeabur

1. 把這個資料夾建成 Git repo 並連到 Zeabur。
2. Python 3.12，start command 見 `zbpack.json`（gunicorn timeout 1800，1 worker）。
3. **Volumes** 掛 `/data`。掛上當下該目錄會被清空。映像裡帶了 `backups/*-cache-*.tar.gz`，服務啟動時會自動執行：

```
mkdir -p /data/tw /data/us
tar -C /data -xzf tw-cache-XXXX.tar.gz
tar -C /data -xzf us-cache-XXXX.tar.gz
```

已經解過的 volume 會留下 `/data/.seeded`，之後重啟不會覆蓋新抓的股價。

4. 環境變數：

| 變數 | 值 |
|---|---|
| `DATA_ROOT` | `/data` |
| `PUBLIC_ORIGIN` | `https://stock-coffee.com` |
| `US_URL` | `/us/` |
| `TW_URL` | `/tw/` |
| `PORT` | Zeabur 會給 |
| `DATABASE_URL` | 推播提醒用 Postgres（可沿用 Render／改 Zeabur Postgres） |
| `VAPID_*` / `APP_SECRET` / `CRON_TOKEN` | 從 Render 複製 |

5. **先不要改網域。** 現在 `stock-coffee.com`、`us.stock-coffee.com` 仍指向 Render 沒關係，舊站繼續給訪客用。同一個網址不能同時給兩家主機；等 Zeabur 用它自己的預覽網址測完 `/tw`、`/us`、資料還原，再在 Cloudflare 把 CNAME 從 Render 改成 Zeabur。改完後 Render 先暫停、觀察一兩天，沒問題再刪服務。`us.stock-coffee.com` 建議 301 到 `https://stock-coffee.com/us/`。

6. 記憶體請至少 **2 GB**。先前 Render Starter 512MB 不夠同時跑兩個市場的預抓。

7. Android TWA 若仍指向 `*.onrender.com`，網域更換後才需要重出 AAB。

## API

- 瀏覽：`/api`
- JSON：`/api/catalog.json`
- 台股介面：`/tw/api/...`（與舊站相同路徑，只是多了前綴）
- 美股介面：`/us/api/...`
- 美股獨有：`/us/api/fed-policy`、`/us/api/breadth`、`/us/api/risk`

本機：

```
python3 app.py
# http://127.0.0.1:5001/
```
