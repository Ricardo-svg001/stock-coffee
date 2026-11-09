#!/usr/bin/env bash
# 在「新伺服器」執行：還原 migrate_export.sh 產生的壓縮檔並啟動服務。
# 前置：已安裝 docker（騰訊雲 Docker 映像已內建），且專案已 git clone 到 ~/stock-coffee。
# 用法：  cd ~/stock-coffee && bash scripts/migrate_import.sh ~/stock-coffee-migrate-XXXX.tar.gz
set -euo pipefail

BUNDLE="${1:-}"
[ -f "$BUNDLE" ] || { echo "用法：bash scripts/migrate_import.sh <migrate 壓縮檔>" >&2; exit 1; }
command -v docker >/dev/null || { echo "找不到 docker" >&2; exit 1; }

WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
tar -C "$WORK" -xzf "$BUNDLE"
VOLUME="$(cat "$WORK/volume-name.txt")"
echo "來源建立時間：$(cat "$WORK/created-at.txt")；volume：$VOLUME"

# 1) 還原設定檔（不覆蓋既有檔案，先備份成 .bak）
for f in "$WORK"/config/* "$WORK"/config/.[!.]*; do
  [ -e "$f" ] || continue
  name="$(basename "$f")"
  [ -f "$name" ] && cp -p "$name" "$name.bak.$(date +%s)"
  cp -p "$f" "$name"; echo "還原設定檔：$name"
done
[ -f .env ] && chmod 600 .env

# 2) 讓 compose 先建立 volume 與映像（不啟動），volume 名稱會自動對上
docker compose build
docker compose up --no-start
docker volume inspect "$VOLUME" >/dev/null 2>&1 || {
  echo "compose 沒有建立 $VOLUME。請檢查 compose 檔的 volume 名稱與資料夾名稱（專案名稱預設取資料夾名）。" >&2; exit 1; }

# 3) 把資料放回 volume
IMG="$(docker compose config --images 2>/dev/null | head -n1 || true)"
[ -n "$IMG" ] || IMG="python:3.12.7-slim"
docker run --rm --entrypoint sh -v "$VOLUME":/data -v "$WORK":/in "$IMG" -c 'rm -rf /data/* /data/.[!.]* 2>/dev/null; tar -C /data -xzf /in/data.tar.gz'

# 4) 啟動並檢查
docker compose up -d
sleep 5
docker compose ps
echo
echo "完成。接著："
echo "  1) curl -sI http://127.0.0.1:8080/ | head -n1     # 確認本機有回應"
echo "  2) 到網域 DNS 把 A 記錄改成這台的 IP"
echo "  3) 確認新站正常後，再處理舊伺服器（先別急著退訂）"
