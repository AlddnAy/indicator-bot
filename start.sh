#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────
# Indicator-Bot — TEK TUŞ BAŞLATMA (yerel / Docker'sız)
# ─────────────────────────────────────────────────────────────────────────
# Ne yapar (sırayla, hepsi idempotent — tekrar tekrar çalıştırabilirsin):
#   1) Proje köküne geçer (script nerede olursa olsun doğru dizinde çalışır)
#   2) .venv yoksa oluşturur
#   3) requirements.txt bağımlılıklarını kurar (Flask + dotenv)
#   4) .env yoksa .env.example'dan kopyalar (ilk kurulum kolaylığı)
#   5) Botu başlatır → http://127.0.0.1:5001
#
# Kullanım:
#   ./start.sh            # normal başlat
#   ./start.sh --dev      # bağımlılıkları her seferinde tazele (geliştirme)
#
# Durdurmak için: Ctrl+C
# ─────────────────────────────────────────────────────────────────────────

set -euo pipefail  # hata olursa dur, tanımsız değişkende dur, pipe hatasını yakala

# Script'in bulunduğu dizin = proje kökü. Nereden çağrılırsa çağrılsın buraya geç.
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_ROOT"

VENV_DIR=".venv"
PY="$VENV_DIR/bin/python"

echo "🤖 Indicator-Bot başlatılıyor — $PROJECT_ROOT"

# ── 1) Sanal ortam (venv) ─────────────────────────────────────────────────
if [ ! -x "$PY" ]; then
  echo "📦 .venv bulunamadı, oluşturuluyor..."
  python3 -m venv "$VENV_DIR"
fi

# ── 2) Bağımlılıklar ──────────────────────────────────────────────────────
# Normalde sadece ilk kurulumda kurar. --dev verirsen her seferinde tazeler.
if [ ! -f "$VENV_DIR/.deps_installed" ] || [ "${1:-}" = "--dev" ]; then
  echo "📥 Bağımlılıklar kuruluyor (requirements.txt)..."
  "$PY" -m pip install --quiet --upgrade pip
  "$PY" -m pip install --quiet -r requirements.txt
  touch "$VENV_DIR/.deps_installed"  # bir daha kurma işareti
fi

# ── 3) .env kontrolü ──────────────────────────────────────────────────────
if [ ! -f ".env" ]; then
  echo "⚙️  .env bulunamadı, .env.example'dan kopyalanıyor..."
  cp .env.example .env
  echo "   ⚠️  .env'i düzenleyip gerçek anahtarları girmeyi unutma!"
fi

# ── 4) Başlat ─────────────────────────────────────────────────────────────
PORT="$(grep -E '^PORT=' .env 2>/dev/null | cut -d= -f2 || echo 5001)"
PORT="${PORT:-5001}"
echo "🚀 Bot çalışıyor → http://127.0.0.1:${PORT}  (durdurmak için Ctrl+C)"
echo "─────────────────────────────────────────────────────────────────"
exec "$PY" app.py
