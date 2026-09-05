# 合併站部署到 Zeabur

兩個市場同一個服務。`stock-coffee.com/` 是品牌咖啡館首頁。篩選主頁在 `/tw/`（台股）與 `/us/`（美股）。apex `/sitemap.xml` 會列出品牌頁加上兩個市場的網址。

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

儀表板「作業系統與 K3s」那張卡是**整台主機系統碟**（約 60GB），不是 `/data` Volume。裡面包含 Ubuntu、K3s、containerd 映像。多次 CLI 部署會留下舊映像；Zeabur 的 `crictl-image-prune` 一天才跑一次。磁碟變大時不要先申請擴容，先 SSH／`server exec` 清未使用映像：

```
sudo k3s crictl images
sudo k3s crictl rmi --prune
```

這只刪**沒在跑**的映像，不會動 `/data` 股價快取。應用映像本身約 160MB；`/data` 快取約 150MB。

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

5. **網域切換進行中（2026-09-05）。** Zeabur 已綁好自訂網域，但 Cloudflare DNS **還沒改**，所以狀態是 `INVALID_DNS`。現在訪客仍走 Render；請你在 Cloudflare 改 CNAME 之後，Zeabur 才會發憑證、apex 才會指到合併站。同一筆網址不能同時給兩家主機。

   Zeabur 已建立（服務 stock-coffee）：

   | 網域 | Zeabur 狀態 | 用途 |
   |---|---|---|
   | `stock-coffee-jinghimself.zeabur.app` | PROVISIONED | 預覽（可先測 `/`、`/tw/`、`/us/`） |
   | `stock-coffee.com` | INVALID_DNS | 正式 apex，等你改 Cloudflare |
   | `www.stock-coffee.com` | INVALID_DNS | www → 程式 301 到 apex |
   | `us.stock-coffee.com` | INVALID_DNS | 舊美股子網域；程式 301 到 `https://stock-coffee.com/us/` |

   **Cloudflare 你要改的 DNS（DNS → Records）。** 目標請以 Zeabur 服務 → Domains 畫面上顯示的 CNAME 為準；若畫面只寫 generated domain，用：

   `stock-coffee-jinghimself.zeabur.app`

   | Type | Name | Target | Proxy |
   |---|---|---|---|
   | CNAME | `@` | `stock-coffee-jinghimself.zeabur.app` | 橘色雲 **開**（CNAME Flattening） |
   | CNAME | `www` | `stock-coffee-jinghimself.zeabur.app` | 橘色雲 **開** |
   | CNAME | `us` | `stock-coffee-jinghimself.zeabur.app` | 橘色雲 **開**（把現有指向 `us-stock-screener.onrender.com` 的那筆改掉） |

   - SSL/TLS → Overview → encryption mode 選 **Full**，**不要** Full (Strict)（Zeabur 文件：自簽憑證會讓 Strict 失敗）。
   - 若已有 Page Rule `www.stock-coffee.com/*` → `https://stock-coffee.com/$1`，可留著；沒有的話 www 會由程式 301。
   - `us.stock-coffee.com/screener` 會 301 到 `https://stock-coffee.com/us/screener`（不是獨立美股站）。
   - 改完等 Zeabur 網域變綠（PROVISIONED）再測 apex。

   **Render 暫停（先不要刪）：** 只有在 Cloudflare 已切、且你親自確認 `https://stock-coffee.com/`、`/tw/`、`/us/`、`/sitemap.xml` 都是 Zeabur 合併站之後，才到 Render 把 **台股** `tw-stock-screener-q888` 與 **美股** `us-stock-screener` 兩個 Web Service 按 Suspend。觀察一兩天沒問題再考慮刪。Android TWA 若仍指向 `*.onrender.com`，這次不要重出 AAB。

6. 記憶體請至少 **2 GB**。先前 Render Starter 512MB 不夠同時跑兩個市場的預抓。

7. Android TWA 若仍指向 `*.onrender.com`，網域更換並確認 apex 後才需要重出 AAB。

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
