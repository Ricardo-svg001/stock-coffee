#!/bin/sh
# Volume 掛上 /data 會是空的。第一次啟動從映像裡的 tar 解進 /data。
set -e
DATA_ROOT="${DATA_ROOT:-}"
if [ -z "$DATA_ROOT" ]; then
  DATA_ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)/data"
fi
mkdir -p "$DATA_ROOT/tw" "$DATA_ROOT/us"

if [ -f "$DATA_ROOT/.seeded" ]; then
  echo "volume already seeded: $DATA_ROOT"
  exit 0
fi

ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
TW_TAR=$(ls -1 "$ROOT"/backups/tw-cache-*.tar.gz 2>/dev/null | tail -n 1)
US_TAR=$(ls -1 "$ROOT"/backups/us-cache-*.tar.gz 2>/dev/null | tail -n 1)

if [ -z "$TW_TAR" ] || [ -z "$US_TAR" ]; then
  echo "missing cache archives under $ROOT/backups" >&2
  exit 1
fi

echo "seeding $DATA_ROOT from $TW_TAR and $US_TAR"
tar -C "$DATA_ROOT" -xzf "$TW_TAR"
tar -C "$DATA_ROOT" -xzf "$US_TAR"
touch "$DATA_ROOT/.seeded"
echo "seed done"
