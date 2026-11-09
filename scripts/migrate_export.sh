#!/usr/bin/env bash
# 在「舊伺服器」的專案資料夾（~/stock-coffee，docker-compose.yml 所在處）執行：
#   cd ~/stock-coffee && bash app/scripts/migrate_export.sh
# 把整個站打包成一個壓縮檔：compose／Caddyfile／.env／自動部署腳本／部署金鑰、
# 三個 volume（pricecache、caddy_data、caddy_config）、資料庫 pg_dump。
# 產生：~/stock-coffee-migrate-YYYYmmdd-HHMMSS.tar.gz
#
# 環境變數：
#   WITH_DB=0   不備份資料庫（預設備份）
#   NO_STOP=1   不暫停 app（拿來做定期備份；遷移請不要設，才能取得一致的資料）
#   OUT_DIR     輸出資料夾（預設 $HOME）
#   VOLS        要打包的 volume 簡稱（預設 "pricecache caddy_data caddy_config"）
#   DEPLOY_KEY  部署金鑰路徑（預設 /root/.ssh/stock_coffee_deploy）
#
# 注意：壓縮檔內有 .env 與部署金鑰，等同密碼。只在「舊主機 → 新主機」之間傳，用完刪除，不要放進 git。
set -euo pipefail

command -v docker >/dev/null || { echo "找不到 docker" >&2; exit 1; }
[ -f docker-compose.yml ] || { echo "這裡沒有 docker-compose.yml，請先 cd ~/stock-coffee" >&2; exit 1; }

PROJECT="${COMPOSE_PROJECT_NAME:-$(basename "$PWD" | tr '[:upper:]' '[:lower:]')}"
VOLS="${VOLS:-pricecache caddy_data caddy_config}"
DEPLOY_KEY="${DEPLOY_KEY:-/root/.ssh/stock_coffee_deploy}"
OUT_DIR="${OUT_DIR:-$HOME}"
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="$OUT_DIR/stock-coffee-migrate-$STAMP.tar.gz"
WORK="$(mktemp -d)"
B="$WORK/bundle"
mkdir -p "$B/config" "$B/ssh" "$B/volumes"

STOPPED=0
restart_app() { if [ "$STOPPED" = 1 ]; then docker compose start app >/dev/null && echo "app 已重新啟動"; STOPPED=0; fi; }
trap 'restart_app; rm -rf "$WORK"' EXIT

# 1) 設定檔
for f in docker-compose.yml docker-compose.yaml compose.yml compose.yaml Caddyfile .env autodeploy.sh update.sh backup_db.sh; do
  if [ -f "$f" ]; then cp -p "$f" "$B/config/$f"; echo "收入設定檔：$f"; fi
done

# 2) 還原腳本（新主機一開始還沒有 repo，所以隨包附上）
SELF_DIR="$(cd "$(dirname "$0")" && pwd)"
cp "$SELF_DIR/migrate_import.sh" "$B/import.sh"

# 3) 部署金鑰（autodeploy.sh 用它向 GitHub 取得 main）
if [ -r "$DEPLOY_KEY" ]; then cp "$DEPLOY_KEY" "$B/ssh/stock_coffee_deploy"
elif sudo -n true 2>/dev/null && sudo test -r "$DEPLOY_KEY"; then sudo cat "$DEPLOY_KEY" > "$B/ssh/stock_coffee_deploy"
else echo "警告：讀不到部署金鑰 $DEPLOY_KEY；新主機要另外到 GitHub 新增 Deploy key，或用 sudo 重跑。" >&2; fi
[ -f "$B/ssh/stock_coffee_deploy" ] && { chmod 600 "$B/ssh/stock_coffee_deploy"; echo "收入部署金鑰"; }

# 4) 暫停 app，讓快取與資料庫保持一致（db、caddy 照常運作）
if [ "${NO_STOP:-0}" != "1" ] && [ -n "$(docker compose ps -q app 2>/dev/null)" ]; then
  echo "暫停 app…（完成後自動啟動）"
  docker compose stop app >/dev/null
  STOPPED=1
fi

# 5) 資料庫
HAS_DB=0
if [ "${WITH_DB:-1}" != "0" ]; then
  if docker compose exec -T db pg_dump -U stockcoffee -d stockcoffee -Fc --no-owner --no-privileges > "$B/db.dump" 2>/dev/null \
     && docker compose exec -T db pg_restore --list < "$B/db.dump" >/dev/null 2>&1; then
    HAS_DB=1; echo "資料庫已匯出（$(du -h "$B/db.dump" | cut -f1)）"
  else
    rm -f "$B/db.dump"; echo "警告：資料庫匯出失敗，壓縮檔不含資料庫。" >&2
  fi
fi

# 6) volume（用 compose 裡已有的映像打包，不需要另外下載）
IMG="$(docker compose config --images 2>/dev/null | head -n1 || true)"; [ -n "$IMG" ] || IMG="caddy:2"
for v in $VOLS; do
  name="${PROJECT}_$v"
  if docker volume inspect "$name" >/dev/null 2>&1; then
    docker run --rm --entrypoint tar -v "$name":/data:ro -v "$B/volumes":/out "$IMG" -C /data -czf "/out/$v.tar.gz" .
    echo "volume $name 已打包（$(du -h "$B/volumes/$v.tar.gz" | cut -f1)）"
  else
    echo "略過：找不到 volume $name" >&2
  fi
done

# 7) 合併成單一檔案
{ echo "PROJECT=$PROJECT"; echo "VOLS=\"$VOLS\""; echo "HAS_DB=$HAS_DB"; echo "CREATED=$(date -Is)"; } > "$B/meta.txt"
tar -C "$WORK" -czf "$OUT" bundle
chmod 600 "$OUT"
restart_app
echo
echo "完成：$OUT（$(du -h "$OUT" | cut -f1)）"
echo "下一步：複製到新主機，例如：scp \"$OUT\" ubuntu@新IP:~/"
echo "新主機請看 docs/server-migration.md 的「方式 B」。"
