#!/usr/bin/env bash
# 在「新伺服器」執行（由 migrate_export.sh 隨壓縮檔附上，解開後就是 ~/stock-coffee/import.sh）：
#   mkdir -p ~/stock-coffee && tar -xzf ~/stock-coffee-migrate-*.tar.gz -C ~/stock-coffee --strip-components=1
#   cd ~/stock-coffee && bash import.sh
# 前置：新主機使用者是 ubuntu、已安裝 Docker（騰訊雲 Ubuntu 24.04 + Docker 映像已內建）、有 sudo。
# autodeploy.sh 內寫死 /home/ubuntu/stock-coffee，所以資料夾位置與名稱請照上面。
set -euo pipefail

[ -f meta.txt ] || { echo "找不到 meta.txt：請先把壓縮檔解到 ~/stock-coffee 再執行（見檔頭說明）" >&2; exit 1; }
# shellcheck disable=SC1091
. ./meta.txt
REPO="${REPO:-git@github.com:Ricardo-svg001/stock-coffee.git}"
SSH_DIR="${SSH_DIR:-/root/.ssh}"
KEY="$SSH_DIR/stock_coffee_deploy"

command -v docker >/dev/null || { echo "找不到 docker" >&2; exit 1; }
[ "$(id -u)" != 0 ] || echo "警告：目前是 root。建議用 ubuntu 使用者執行，檔案擁有者與 cron 才會和舊主機一致；每日備份的 cron 仍會加到 ubuntu 的 crontab。" >&2
[ "$(basename "$PWD")" = "$PROJECT" ] || echo "警告：資料夾名稱 $(basename "$PWD") 與舊主機的 $PROJECT 不同，volume 名稱會對不上。" >&2
[ "$PWD" = "/home/ubuntu/stock-coffee" ] || echo "警告：autodeploy.sh 寫死 /home/ubuntu/stock-coffee，目前在 $PWD。" >&2

# 1) 設定檔（既有檔案先備份成 .bak）
for f in config/* config/.[!.]*; do
  [ -e "$f" ] || continue
  name="$(basename "$f")"
  [ -f "$name" ] && cp -p "$name" "$name.bak.$(date +%s)"
  cp -p "$f" "$name"; echo "還原設定檔：$name"
done
[ -f .env ] && chmod 600 .env
chmod +x ./*.sh 2>/dev/null || true

# 2) 部署金鑰：autodeploy 以 root 的 cron 執行，所以放在 root 的 ~/.ssh
if [ -f ssh/stock_coffee_deploy ]; then
  sudo mkdir -p "$SSH_DIR" && sudo chmod 700 "$SSH_DIR"
  sudo install -m 600 ssh/stock_coffee_deploy "$KEY"
  sudo grep -qs github.com "$SSH_DIR/known_hosts" || { ssh-keyscan -t ed25519,rsa github.com 2>/dev/null | sudo tee -a "$SSH_DIR/known_hosts" >/dev/null; }
  echo "已安裝部署金鑰"
else
  echo "警告：壓縮檔沒有部署金鑰。請到 GitHub repo → Settings → Deploy keys 新增新主機的公鑰，並放到 $KEY" >&2
fi

# 3) 取得程式碼
if [ ! -d app/.git ]; then
  sudo env GIT_SSH_COMMAND="ssh -i $KEY -o BatchMode=yes" git clone --depth 1 "$REPO" app
fi

# 4) 建置映像並建立容器與 volume（先不啟動）
docker compose build app
docker compose create
IMG="$(docker compose config --images 2>/dev/null | head -n1 || true)"; [ -n "$IMG" ] || IMG="caddy:2"

# 5) 還原 volume
for v in $VOLS; do
  if [ -f "volumes/$v.tar.gz" ]; then
    docker run --rm --entrypoint sh -v "${PROJECT}_$v":/data -v "$PWD/volumes":/in "$IMG" \
      -c "rm -rf /data/* /data/.[!.]* 2>/dev/null; tar -C /data -xzf /in/$v.tar.gz"
    echo "volume ${PROJECT}_$v 已還原"
  fi
done

# 6) 還原資料庫
if [ "${HAS_DB:-0}" = "1" ] && [ -f db.dump ]; then
  docker compose up -d db
  for _ in $(seq 1 30); do docker compose exec -T db pg_isready -U stockcoffee -d stockcoffee >/dev/null 2>&1 && break; sleep 2; done
  docker compose exec -T db pg_restore -U stockcoffee -d stockcoffee --no-owner --no-privileges --clean --if-exists < db.dump \
    || echo "提示：pg_restore 回報了警告（空資料庫常見），請之後確認資料是否都在。" >&2
  echo "資料庫已還原"
fi

# 7) 啟動並檢查（用本機 127.0.0.1 解析，不依賴 DNS）
docker compose up -d
OK=0
for _ in $(seq 1 30); do
  if curl -skf -o /dev/null https://stock-coffee.com/tw/ --resolve stock-coffee.com:443:127.0.0.1; then OK=1; break; fi
  sleep 3
done
if [ "$OK" = 1 ]; then git -C app rev-parse HEAD > .deployed; echo "新主機本機測試通過"; else echo "警告：本機測試沒有回應，請看 docker compose logs --tail=80 app caddy" >&2; fi

# 8) cron：自動部署（root）、每日資料庫備份（ubuntu）。已存在就不重複加。
AUTO="*/5 * * * * $PWD/autodeploy.sh >> $PWD/deploy.log 2>&1"
if ! sudo crontab -l 2>/dev/null | grep -qF "$PWD/autodeploy.sh"; then
  { sudo crontab -l 2>/dev/null || true; echo "$AUTO"; } | sudo crontab -; echo "已加入自動部署 cron（root）"
fi
# backup_db.sh 用 $HOME/stock-coffee，一定要放在 ubuntu 的 crontab（放 root 的會失敗）
BAK="30 3 * * * sh $PWD/backup_db.sh >> $PWD/backups/backup.log 2>&1"
if [ "$(id -u)" = 0 ]; then CRON_USER=(-u ubuntu); else CRON_USER=(); fi
if ! crontab "${CRON_USER[@]}" -l 2>/dev/null | grep -qF "$PWD/backup_db.sh"; then
  mkdir -p backups
  { crontab "${CRON_USER[@]}" -l 2>/dev/null || true; echo "$BAK"; } | crontab "${CRON_USER[@]}" -; echo "已加入每日資料庫備份 cron（ubuntu）"
fi

cat <<MSG

完成。接著：
  1) 到 Cloudflare → DNS，把 stock-coffee.com、www、us 三筆 A 記錄的內容改成這台的 IP（保持橘色雲朵）。
     Cloudflare 代理會讓切換幾乎立刻生效，不用等 TTL。
  2) 用瀏覽器開 https://stock-coffee.com/、/study/、/tw/、/us/ 檢查。
  3) 確認新站正常後，把舊主機的服務停掉：cd ~/stock-coffee && docker compose stop
     （避免兩台同時自動部署、各自寫資料庫），舊主機再保留幾天才退訂。
  4) 刪掉兩台主機上的 stock-coffee-migrate-*.tar.gz 與 ~/stock-coffee/{config,ssh,volumes,db.dump,import.sh,meta.txt}。
MSG
