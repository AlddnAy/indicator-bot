# Fund Worker — Yeni PC Kurulumu

Bu rehber, Breakout Playwright worker'ını **başka bir bilgisayardan** çalıştırmak içindir.

## Gereksinimler

- Windows 10/11 veya macOS/Linux
- Python 3.10+
- İnternet (ev/residential IP önerilir — Cloudflare için)
- Breakout hesabı + Gmail IMAP uygulama şifresi

## 1. Projeyi al

```bash
git clone <repo-url> indicator-bot
cd indicator-bot
```

Veya mevcut klasörü USB/cloud ile kopyala.

## 2. Python ortamı

**Windows (PowerShell):**

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -U pip
pip install -r requirements.txt
playwright install chromium
```

**macOS/Linux:**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install -r requirements.txt
playwright install chromium
```

## 3. `.env` dosyası

Proje kökünde `.env` oluştur. **Sunucu ile aynı token'lar** kullanılmalı.

```env
# ─── Fund worker (PC) ───────────────────────────────────────
BREAKOUT_MODE=remote
BREAKOUT_WALLET_ID=W8SF-SV3T-R2K7-6A77
BREAKOUT_PLAYWRIGHT_HEADLESS=false

FUND_WORKER_SERVER=http://164.92.163.222:5001
FUND_WORKER_TOKEN=<sunucu .env ile aynı>

# ─── Breakout IMAP oturum ───────────────────────────────────
BREAKOUT_EMAIL=aldnn.ay@gmail.com
BREAKOUT_IMAP_HOST=imap.gmail.com
BREAKOUT_IMAP_PORT=993
BREAKOUT_IMAP_PASSWORD=<gmail uygulama şifresi>

# İsteğe bağlı: watchlist de headed olsun (varsayılan: PLAYWRIGHT_HEADLESS ile aynı)
# BREAKOUT_WATCH_HEADLESS=false

# İsteğe bağlı: residential proxy (sunucu IP için)
# BREAKOUT_PROXY_URL=http://user:pass@host:port
```

> **Gizli dosyalar:** `.env` ve `data/breakout_storage_state.json` repoya push edilmemeli. Yeni PC'ye elle veya güvenli kanalla taşı.

## 4. Oturum kurulumu

### Seçenek A — Oturum dosyasını kopyala (hızlı)

Eski PC'den şunu kopyala:

```
data/breakout_storage_state.json
```

Yeni PC'de `data/` klasörüne koy.

### Seçenek B — IMAP ile sıfırdan login

```powershell
python scripts/breakout_session_login.py --imap-auto
```

Tarayıcı açılır; IMAP mail linkini otomatik tıklar. Bittiğinde `data/breakout_storage_state.json` oluşur.

IMAP test:

```powershell
python scripts/breakout_session_login.py --imap-test
```

## 5. Worker'ı başlat

```powershell
python scripts/fund_local_worker.py
```

Beklenen çıktı:

```
=== Fund local worker ===
server=http://164.92.163.222:5001
worker_id=...
Watchlist taraması headed (görünür tarayıcı).
Ctrl+C ile dur.
```

## 6. Doğrulama

| Kontrol | Nasıl |
|---------|-------|
| Sunucu erişimi | Tarayıcı: `http://164.92.163.222:5001/health` |
| Worker token | 401 alıyorsan `FUND_WORKER_TOKEN` sunucu ile aynı mı? |
| Breakout oturum | Worker başlarken sign-in'e düşmemeli |
| Emir testi | Panelden fund test veya sunucu kuyruğundan job |

## Taşırken dikkat

1. **Tek worker:** Aynı anda iki PC'de worker çalıştırma (Playwright kilit + çift emir riski)
2. **Eski PC'yi durdur:** `Ctrl+C` ile worker'ı kapat, sonra yeni PC'de başlat
3. **Wallet ID:** Aktif Breakout hesabıyla eşleşmeli (Dashboard → Wallet ID)
4. **Cloudflare:** İlk açılışta tarayıcıda bir kez doğrulama gerekebilir (`HEADLESS=false` ile)
5. **`data/` klasörü:** DB sunucuda; PC'de sadece oturum + watchlist + screenshot gerekir

## Yararlı scriptler

| Script | Amaç |
|--------|------|
| `scripts/fund_local_worker.py` | Ana worker döngüsü |
| `scripts/breakout_session_login.py` | Oturum kur / yenile |
| `scripts/breakout_test_limit.py` | Tek limit emir testi |
| `scripts/fund_xrp_short_manual.py` | Manuel limit örneği |
| `scripts/import_fund_breakout_canonical.py` | Breakout geçmişini DB'ye import (sunucu) |
