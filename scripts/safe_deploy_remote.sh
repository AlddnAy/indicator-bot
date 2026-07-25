#!/bin/bash
# Güvenli deploy — .env + data/ korunur, runtime_config ezilmez.
set -euo pipefail
STAMP=$(date -u +%Y%m%d-%H%M)
TAR="${1:-/root/indicator-bot-deploy-live.tar.gz}"
APP=/root/indicator-bot

if [ ! -f "$TAR" ]; then
  echo "missing tar: $TAR"
  exit 1
fi

echo "SAFE DEPLOY $STAMP"

# Tam yedek (kod + data + env)
if [ -d "$APP" ]; then
  cp -a "$APP" "/root/indicator-bot-offline-${STAMP}"
  echo "backup -> /root/indicator-bot-offline-${STAMP}"
  cd "$APP"
  docker compose --profile tunnel down || true
  cd /root
fi

cp -a "$APP/.env" /tmp/safe-deploy.env.bak
cp -a "$APP/data" /tmp/safe-deploy.data.bak

mkdir -p "$APP"
tar -xzf "$TAR" -C "$APP"

cp -a /tmp/safe-deploy.env.bak "$APP/.env"
mkdir -p "$APP/data"
cp -a /tmp/safe-deploy.data.bak/. "$APP/data/"
# DB: nested data/data/ daha güncelse onu kullan (deploy çift klasör hatası)
GOOD_DB=""
if [ -f /tmp/safe-deploy.data.bak/data/indicator_bot.db ]; then
  GOOD_DB="/tmp/safe-deploy.data.bak/data/indicator_bot.db"
elif [ -f /tmp/safe-deploy.data.bak/indicator_bot.db ]; then
  GOOD_DB="/tmp/safe-deploy.data.bak/indicator_bot.db"
fi
if [ -n "$GOOD_DB" ]; then
  cp -a "$GOOD_DB" "$APP/data/indicator_bot.db"
fi
rm -f "$APP/data/indicator_bot.db-wal" "$APP/data/indicator_bot.db-shm"
# Çift data/ klasörünü temizle (yanlış yola yazmayı önler)
if [ -d "$APP/data/data" ]; then
  rm -rf "$APP/data/data"
fi

# runtime_config: SADECE eksik anahtarları ekle, mevcut ayarlara dokunma
python3 - <<'PY'
import json
from pathlib import Path
p = Path("/root/indicator-bot/data/runtime_config.json")
data = {}
if p.is_file():
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        pass
# Yeni özellikler — yoksa ekle, var olanı EZME
data.setdefault("signal_coherence_check", True)
data.setdefault("signal_coherence_mode", "repair")
data.setdefault("fund_panel_since", "2026-07-20")
p.parent.mkdir(parents=True, exist_ok=True)
p.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print("runtime_config merge OK (existing settings kept)")
PY

grep -q '^BREAKOUT_MODE=' "$APP/.env" || echo 'BREAKOUT_MODE=remote' >> "$APP/.env"

cd "$APP"
docker compose --profile tunnel up -d --build
sleep 12
docker compose ps
curl -sf http://127.0.0.1:5001/health && echo
python3 - <<'PY'
import sqlite3
c = sqlite3.connect("/root/indicator-bot/data/indicator_bot.db")
print("positions", c.execute("select count(*) from positions").fetchone()[0])
print("signals", c.execute("select count(*) from signals").fetchone()[0])
PY
echo "SAFE_DEPLOY_OK $STAMP"
