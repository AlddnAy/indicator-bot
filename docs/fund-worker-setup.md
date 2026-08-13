# Fund Worker — Yeni PC Kurulumu

Bu rehber, Breakout Playwright worker'ını **başka bir bilgisayardan** çalıştırmak içindir.

Ana özet de [README.md](../README.md) içinde var; burada adım adım detay.

## Gereksinimler

- Windows 10/11 veya macOS/Linux
- Python 3.10+
- İnternet (ev/residential IP önerilir — Cloudflare için)
- Breakout hesabı + Gmail IMAP **uygulama şifresi**

## 1. Projeyi al

```bash
git clone https://github.com/AlddnAy/indicator-bot.git
cd indicator-bot
```

## 2. Python + Playwright

**Windows (PowerShell):**

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -U pip
pip install -r requirements.txt
pip install -r requirements-breakout.txt
playwright install chromium
```

**macOS/Linux:**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install -r requirements.txt
pip install -r requirements-breakout.txt
playwright install chromium
```

## 3. `.env` dosyası

```powershell
copy .env.example .env
```

PC worker için doldurulacaklar (sunucu ile **aynı** `FUND_WORKER_TOKEN`):

```env
BREAKOUT_MODE=remote
BREAKOUT_WALLET_ID=<Dashboard → Wallet ID>
BREAKOUT_PLAYWRIGHT_HEADLESS=false
BREAKOUT_WATCH_HEADLESS=false

FUND_WORKER_SERVER=http://<SUNUCU_IP>:5001
FUND_WORKER_TOKEN=<sunucu ile aynı>

BREAKOUT_EMAIL=<gmail>
BREAKOUT_IMAP_HOST=imap.gmail.com
BREAKOUT_IMAP_PORT=993
BREAKOUT_IMAP_PASSWORD=<gmail uygulama şifresi>
```

> **Gizli dosyalar:** `.env` ve `data/breakout_storage_state.json` repoya push edilmez. Yeni PC'ye elle taşı.

## 4. Oturum kurulumu

### Seçenek A — Oturum dosyasını kopyala (hızlı)

Eski PC'den:

```
data/breakout_storage_state.json
```

Yeni PC'de `data/` klasörüne koy.

### Seçenek B — IMAP ile sıfırdan login

```powershell
python scripts/breakout_session_login.py --imap-auto
```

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
server=http://...
worker_id=...
Watchlist taraması headed (görünür tarayıcı).
Ctrl+C ile dur.
```

## 6. Doğrulama

| Kontrol | Nasıl |
|---------|-------|
| Sunucu erişimi | `http://<SUNUCU_IP>:5001/health` |
| Worker token | 401 → token sunucu ile aynı mı? |
| Breakout oturum | Worker sign-in'e düşmemeli |
| Emir testi | Panelden fund test / kuyruk job |

## Taşırken dikkat

1. **Tek worker:** Aynı anda iki PC'de worker çalıştırma
2. **Eski PC'yi durdur:** `Ctrl+C`, sonra yeni PC'de başlat
3. **Wallet ID:** Aktif Breakout hesabıyla eşleşmeli
4. **Cloudflare:** İlk açılışta headed tarayıcıda bir kez doğrula
5. **`data/`:** DB sunucuda; PC'de oturum + watchlist + screenshot yeterli

## Yararlı scriptler

| Script | Amaç |
|--------|------|
| `scripts/fund_local_worker.py` | Ana worker döngüsü |
| `scripts/breakout_session_login.py` | Oturum kur / yenile |
| `scripts/breakout_test_limit.py` | Tek limit emir testi |
| `scripts/import_fund_breakout_canonical.py` | Breakout geçmişini DB'ye import (sunucu) |
