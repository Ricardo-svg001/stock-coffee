# 伺服器搬遷（騰訊雲 Lighthouse → 新主機）

目標：換一台主機（例如改買一年期方案）時，不重新輸入任何金鑰，約 15 分鐘完成。

> ⚠️ **PostgreSQL 不在打包範圍內。** 會員資料（`DATABASE_URL`）如果放在另一個資料庫容器或外部服務，`migrate_export.sh` 不會備份它。搬遷前先確認：在伺服器執行 `docker compose config --services` 與 `grep -c DATABASE_URL .env`，查出資料庫放在哪，再另外用 `pg_dump` 備份與還原。方式 A（整台映像）若資料庫在同一台主機上，會連同一起帶走。

## 資料都放在哪裡

| 東西 | 位置 | 搬遷方式 |
|---|---|---|
| 程式碼 | GitHub `main` | 新主機 `git clone` |
| 金鑰與環境變數 | 舊主機專案資料夾的 `.env`（及 compose 檔） | `migrate_export.sh` 一起打包 |
| 行情快取、`notes.db`、訪客統計等 | Docker volume `stock-coffee_pricecache`（容器內 `/data`） | `migrate_export.sh` 一起打包 |
| 網域 | DNS 的 A 記錄 | 最後把它改指向新 IP |

`.env` 內含機密，壓縮檔請只在「舊主機 → 新主機」之間傳，用完刪除，不要放進 git。

## 方式 A：快照 → 自訂映像 → 新主機（最快，騰訊雲內部搬）

Lighthouse 可以對舊實例做快照，再用快照建立自訂映像，買新實例時選這個映像，整台主機（含 Docker、volume、`.env`）原樣複製。需要的是同一個地域（東京）。實際選項請在主控台確認，介面可能與下面描述略有出入。

1. 主控台 → 舊實例 → 快照 → 建立快照，等狀態完成。
2. 用快照建立自訂映像。
3. 購買新實例時，映像選「自訂映像」。
4. 新實例開機後 SSH 進去：`cd ~/stock-coffee && docker compose up -d`，確認容器都在跑。
5. 進入「DNS 切換」。

## 方式 B：腳本搬遷（任何主機、任何雲都能用）

**舊主機**
```
cd ~/stock-coffee
git pull                          # 取得這兩支腳本（PR 合併後）
bash scripts/migrate_export.sh    # 暫停服務幾秒 → 打包 → 自動重啟
```
產生 `~/stock-coffee-migrate-日期.tar.gz`。

**把檔案送到新主機**（在你的電腦上執行；或在舊主機上直接 `scp`）
```
scp ubuntu@舊IP:~/stock-coffee-migrate-*.tar.gz .
scp stock-coffee-migrate-*.tar.gz ubuntu@新IP:~/
```

**新主機**（選有 Docker 的映像，例如 Ubuntu 24.04 + Docker）
```
git clone https://github.com/Ricardo-svg001/stock-coffee.git
cd stock-coffee
bash scripts/migrate_import.sh ~/stock-coffee-migrate-*.tar.gz
curl -sI http://127.0.0.1:8080/ | head -n1      # 本機測試
```
資料夾名稱請維持 `stock-coffee`，compose 專案名稱和 volume 名稱才會跟舊主機一致。

## DNS 切換與收尾

1. 搬遷前一天，把網域 A 記錄的 TTL 調到最低（例如 60 秒），切換會更快。
2. 防火牆：新主機開 80、443；22 建議只允許自己的 IP。
3. 新主機本機測試正常後，把 A 記錄改成新 IP。
4. 用瀏覽器開 `https://網域/`、`/study/`、`/tw/`、`/us/` 各檢查一次，學習索引的註解有保留。
5. 舊主機先保留幾天，確認無誤再退訂或讓它到期。
6. 刪掉兩台主機上的 `stock-coffee-migrate-*.tar.gz`。

## 定期備份

同一支腳本可以當備份用：`NO_STOP=1 bash scripts/migrate_export.sh`（不暫停服務，小機率抓到寫入到一半的檔案）。
備份檔仍在同一台主機上，請定期用 `scp` 複製到自己的電腦，或在騰訊雲主控台設定自動快照。
