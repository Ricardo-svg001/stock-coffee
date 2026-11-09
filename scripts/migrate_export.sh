#!/usr/bin/env bash
# 在「舊伺服器」的專案資料夾執行：把 /data volume + compose 設定 + .env 打成一個壓縮檔。
# 用法：  cd ~/stock-coffee && bash scripts/migrate_export.sh
# 產生：  ~/stock-coffee-migrate-YYYYmmdd-HHMMSS.tar.gz
# 環境變數：
#   VOLUME   要備份的 volume 名稱（預設 stock-coffee_pricecache）
#   NO_STOP  設成 1 就不暫停服務（拿來做定期備份用；遷移請不要設，才能拿到一致的資料）
# 注意：壓縮檔內含 .env（密碼與金鑰），請當成機密處理，不要放進 git 或公開空間。
set -euo pipefail

VOLUME="${VOLUME:-stock-coffee_pricecache}"
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT_DIR="${OUT_DIR:-$HOME}"
OUT="$OUT_DIR/stock-coffee-migrate-$STAMP.tar.gz"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

command -v docker >/dev/null || { echo "找不到 docker" >&2; exit 1; }
docker volume inspect "$VOLUME" >/dev/null 2>&1 || {
  echo "找不到 volume：$VOLUME。用 docker volume ls 查名稱，再以 VOLUME=名稱 重跑。" >&2; exit 1; }

# 1) 設定檔：compose 與 .env（存在才收）
mkdir -p "$WORK/config"
for f in docker-compose.yml docker-compose.yaml compose.yml compose.yaml .env; do
  [ -f "$f" ] && cp -p "$f" "$WORK/config/$f" && echo "收入設定檔：$f"
done
ls "$WORK/config" | grep -q . || echo "警告：這個資料夾沒有 compose 或 .env，請確認是不是在專案資料夾執行" >&2

# 2) 暫停服務，讓 SQLite 與快取檔案保持一致
STOPPED=0
if [ "${NO_STOP:-0}" != "1" ] && docker compose ps -q >/dev/null 2>&1 && [ -n "$(docker compose ps -q)" ]; then
  echo "暫停服務…（約幾秒，完成後自動啟動）"
  docker compose stop
  STOPPED=1
fi
restart() { if [ "$STOPPED" = 1 ]; then docker compose start >/dev/null && echo "服務已重新啟動"; fi; }
trap 'restart; rm -rf "$WORK"' EXIT

# 3) 用本機已有的 python 映像打包 volume（不需要另外下載映像）
IMG="$(docker compose config --images 2>/dev/null | head -n1 || true)"
[ -n "$IMG" ] || IMG="python:3.12.7-slim"
docker run --rm --entrypoint tar -v "$VOLUME":/data:ro -v "$WORK":/out "$IMG" -C /data -czf /out/data.tar.gz .

# 4) 合併成單一檔案
echo "$VOLUME" > "$WORK/volume-name.txt"
date -Is > "$WORK/created-at.txt"
tar -C "$WORK" -czf "$OUT" config data.tar.gz volume-name.txt created-at.txt
chmod 600 "$OUT"
restart; STOPPED=0
echo
echo "完成：$OUT（$(du -h "$OUT" | cut -f1)）"
echo "下一步：把它複製到新伺服器，例如：scp \"$OUT\" ubuntu@新IP:~/"
