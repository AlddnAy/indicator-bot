# Indicator Bot

TradingView webhook → **Binance Futures** + **Breakout Fund (Playwright)** botu.

- **Sunucu:** webhook, panel, DB, Binance emirleri, fund kuyruğu
- **PC worker:** Playwright ile Breakout Terminal’de limit + TP/SL basar

> **Uyarı:** `.env`, API anahtarları, Gmail uygulama şifresi ve `data/breakout_storage_state.json` **asla** GitHub’a push edilmez.

---

## Son dönemde yapılanlar (özet)

| Konu | Ne değişti |
|------|------------|
| Fund istatistikleri | Breakout kapalı işlemler JSON kaynağı (`data/fund_breakout_trades.json`); hayalet/sync satırları ayrıldı |
| Panel · İstatistikler | Ayrı **İstatistikler** sekmesi — Fund + Binance yan yana, broker seçiminden bağımsız |
| Dönemler | 1 / 3 / 7 / 15 / 30 gün özet + sembol tablosu |
| Geçmiş tablosu | Açılış saati, R, TP/SL sonucu (Fund + Binance) |
| Fund sync / PnL | Canlı qty sanitize, saçma PnL koruması, duplicate Telegram SL önleme |
| Fund uyarıları | Stop-zone / stagnant proximity alert’ler Fund’da kapalı (yalnız Binance) |
| Import | `scripts/import_fund_breakout_canonical.py` — JSON → DB (`--replace` / `--merge`) |

Detaylı changelog: [docs/changelog.md](docs/changelog.md)

---

## Mimari (kısa)

```
TradingView alarm
       ↓
Sunucu bot (Docker, örn. :5001)
  ├── Binance Futures
  ├── Fund job kuyruğu (BREAKOUT_MODE=remote)
  ├── Panel + SQLite
  └── İstatistik API’leri

PC Worker (scripts/fund_local_worker.py)
  ├── Kuyruktan iş alır
  ├── Playwright → Breakout Terminal (LIMIT + TP/SL)
  ├── Watchlist: fill + koruma
  └── Open sync: Breakout’ta yoksa DB’yi kapatır
```

---

## Dokümantasyon

| Rehber | İçerik |
|--------|--------|
| **Bu README** | Kurulum + **başka PC’de Playwright worker** |
| [docs/fund-worker-setup.md](docs/fund-worker-setup.md) | Worker adım adım |
| [docs/breakout-playwright.md](docs/breakout-playwright.md) | Emir formu, watchlist, open sync |
| [docs/environment-variables.md](docs/environment-variables.md) | Tüm `.env` değişkenleri |
| [docs/deployment.md](docs/deployment.md) | Sunucu Docker deploy |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Cloudflare, oturum, sync sorunları |
| [docs/architecture.md](docs/architecture.md) | Mimari |
| [docs/changelog.md](docs/changelog.md) | Değişiklik günlüğü |

---

## Gereksinimler

- **Python 3.10+** (3.11 önerilir)
- Windows 10/11, macOS veya Linux
- Fund worker için: Chromium (Playwright) + Breakout hesabı + Gmail IMAP uygulama şifresi

---

## Hızlı kurulum (bot — herhangi bir PC / sunucu)

```bash
git clone https://github.com/AlddnAy/indicator-bot.git
cd indicator-bot

python -m venv .venv
# Windows:
.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -U pip
pip install -r requirements.txt

copy .env.example .env    # Windows
# cp .env.example .env    # macOS/Linux
# .env içini kendi token / API anahtarlarınla doldur

python app.py
```

Panel: `http://127.0.0.1:5001/`  
Health: `curl -s http://127.0.0.1:5001/health`

Unit test:

```bash
pip install -r requirements-dev.txt
python -m pytest
```

---

## Başka PC’de Playwright (Fund worker) nasıl çalıştırılır?

Sunucu zaten ayaktaysa (webhook + Binance + kuyruk), **yeni PC’de sadece worker** yeter.

### 1) Repoyu al

```powershell
git clone https://github.com/AlddnAy/indicator-bot.git
cd indicator-bot
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -U pip
pip install -r requirements.txt
pip install -r requirements-breakout.txt
playwright install chromium
```

### 2) `.env` oluştur (PC worker)

`.env.example` dosyasını kopyala, **PC için** şu alanları doldur:

```env
BREAKOUT_MODE=remote
BREAKOUT_WALLET_ID=<Breakout Dashboard → Wallet ID>
BREAKOUT_PLAYWRIGHT_HEADLESS=false
BREAKOUT_WATCH_HEADLESS=false

FUND_WORKER_SERVER=http://<SUNUCU_IP>:5001
FUND_WORKER_TOKEN=<sunucu .env ile AYNI token>

BREAKOUT_EMAIL=<gmail>
BREAKOUT_IMAP_HOST=imap.gmail.com
BREAKOUT_IMAP_PORT=993
BREAKOUT_IMAP_PASSWORD=<Gmail UYGULAMA şifresi — normal şifre olmaz>
```

Gmail uygulama şifresi: Google Hesap → Güvenlik → 2FA açık → Uygulama şifreleri → Mail.

### 3) Breakout oturumu (Playwright cookie)

**Seçenek A — hızlı:** Eski PC’den `data/breakout_storage_state.json` kopyala → yeni PC `data/` altına koy.

**Seçenek B — sıfırdan:**

```powershell
python scripts/breakout_session_login.py --imap-auto
```

Tarayıcı açılır; IMAP ile onay maili alınır, oturum kaydedilir.

IMAP testi:

```powershell
python scripts/breakout_session_login.py --imap-test
```

### 4) Worker’ı başlat

```powershell
python scripts/fund_local_worker.py
```

Beklenen:

```
=== Fund local worker ===
server=http://...
Watchlist taraması headed (görünür tarayıcı).
Ctrl+C ile dur.
```

### 5) Kontrol listesi

| Kontrol | Nasıl |
|---------|-------|
| Sunucu erişimi | Tarayıcıda `http://<SUNUCU_IP>:5001/health` |
| Token | 401 → `FUND_WORKER_TOKEN` sunucu ile aynı mı? |
| Oturum | Worker sign-in’e düşmemeli |
| Cloudflare | İlk açılışta headed tarayıcıda bir kez doğrula |
| Tek worker | **Aynı anda iki PC’de worker çalıştırma** |

### Taşırken

1. Eski PC’de worker’ı `Ctrl+C` ile durdur  
2. Yeni PC’de `.env` + oturum dosyasını hazırla  
3. `playwright install chromium` unutma  
4. Wallet ID aktif Breakout hesabıyla eşleşmeli  

Daha ayrıntılı: [docs/fund-worker-setup.md](docs/fund-worker-setup.md) · Playwright detay: [docs/breakout-playwright.md](docs/breakout-playwright.md)

---

## Webhook (TradingView)

- Endpoint: `POST /webhook`
- Token: `?token=<WEBHOOK_TOKEN>` veya header `X-Webhook-Token`
- Örnek risk gövdesi:

```json
{
  "islem": "LONG",
  "sembol": "{{ticker}}",
  "stop_yuzde": 1.5,
  "risk_yuzde": 1,
  "tp_r": 2
}
```

Fund sadece panelde seçili coinlerde işlem açar; Binance tüm alarmları alır.

---

## Proje yapısı (özet)

| Yol | Rol |
|-----|-----|
| `app.py` | Giriş noktası |
| `indicator_bot/delivery/http/` | Panel + API |
| `indicator_bot/infrastructure/binance*` | Binance Futures |
| `indicator_bot/infrastructure/fund/` | Playwright, sync, canonical stats |
| `scripts/fund_local_worker.py` | **PC Playwright worker** |
| `scripts/breakout_session_login.py` | Oturum kur |
| `scripts/import_fund_breakout_canonical.py` | Breakout geçmiş → DB |
| `data/fund_breakout_trades.json` | Doğrulanmış Fund istatistik kaynağı |

---

## Sık sorunlar

- **401 worker:** `FUND_WORKER_TOKEN` / sunucu URL yanlış  
- **Cloudflare takılı:** `BREAKOUT_PLAYWRIGHT_HEADLESS=false`  
- **IMAP login yok:** Gmail **uygulama şifresi** kullan  
- **Çift SL Telegram:** eski worker + yeni worker aynı anda → birini kapat  
- **Binance 401/-2015:** API key / IP whitelist  

Daha fazla: [docs/troubleshooting.md](docs/troubleshooting.md)
