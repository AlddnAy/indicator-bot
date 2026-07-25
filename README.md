# Indicator Bot

TradingView (veya benzeri) HTTP webhook ile gelen JSON sinyallerini alan Flask uygulaması. **Global Binance** spot üzerinden piyasa emri gönderir; risk/stop parametreleriyle pozisyon boyutu ve limit kâr al (TP) denemesi yapar. **Telegram** bildirimi, arka planda **LLM (Claude / OpenAI)** yorumu ve periyodik pozisyon özeti desteklenir.

**Fund (Breakout Prop)** modu: sunucu kuyruk yazar, PC'de Playwright worker Breakout Terminal'de limit + TP/SL basar. Detaylı kurulum: **[docs/](docs/README.md)**.

> **Uyarı:** Gerçek API anahtarlarını repoya veya paylaşılan ekran görüntülerine koymayın. `.env` dosyasını `.gitignore` ile takip dışı bırakın.

---

## Dokümantasyon

| Rehber | İçerik |
|--------|--------|
| [docs/README.md](docs/README.md) | Dokümantasyon indeksi |
| [docs/fund-worker-setup.md](docs/fund-worker-setup.md) | **Yeni PC'den worker kurulumu** |
| [docs/architecture.md](docs/architecture.md) | Sunucu + PC worker mimarisi |
| [docs/breakout-playwright.md](docs/breakout-playwright.md) | Breakout otomasyon detayları |
| [docs/environment-variables.md](docs/environment-variables.md) | `.env` değişkenleri |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Cloudflare, emir formu, open sync |
| [docs/deployment.md](docs/deployment.md) | Sunucu deploy |
| [docs/changelog.md](docs/changelog.md) | Son geliştirmeler |

---

## Gereksinimler

- **Python 3.9+** (3.10+ önerilir)
- İşletim sistemi: macOS / Linux / Windows

---

## Kurulum

### 1. Depoyu klonlayın ve sanal ortam oluşturun

```bash
cd indicator-bot
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -U pip
pip install -r requirements.txt
```

### 2. Ortam değişkenleri

```bash
cp .env.example .env
```

`.env` içini düzenleyin. Özet tablo:

| Değişken | Açıklama |
|----------|-----------|
| `PORT` | HTTP portu (örn. `5001`). |
| `WEBHOOK_TOKEN` | Paylaşılan gizli token. Doluysa `/webhook` çağrılarında `X-Webhook-Token` header, `?token=` query veya body `"token"` alanında aynı değer gelmek zorunda; aksi 401. Tünel açıkken **mutlaka** doldurun. |
| `ENABLE_BINANCE` | `true` = gerçek emir; `false` veya boş = sadece sinyal kabul (dry-run). |
| `BINANCE_API_KEY` / `BINANCE_API_SECRET` | İmzalı REST için gerekli (`ENABLE_BINANCE=true` iken). |
| `BINANCE_BASE_URL` | Genelde boş bırakın (`https://api.binance.com`). |
| `BINANCE_RECV_WINDOW_MS` | İsteğe bağlı (örn. `5000`). |
| `SIGNAL_LOG_PATH` | Gelen sinyalleri JSON Lines dosyasına yazmak için (isteğe bağlı). |
| `POST_SIGNAL_COMMENTARY` | `true` = sinyal sonrası arka planda ticker + yorum. |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | Telegram bildirimi için. **Chat ID kullanıcı ID’si olmalı** (bot token içindeki sayı değil). |
| `COMMENTARY_LLM` | `auto` \| `anthropic` \| `openai` \| `none`. |
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | LLM için (en az biri; `none` ise API yok). |
| `ANTHROPIC_COMMENTARY_MODEL` / `OPENAI_COMMENTARY_MODEL` | Model id. |
| `COMMENTARY_INDICATOR_CONTEXT_PATH` | İndikatör/strateji notu dosyası (.md/.txt); LLM bağlamı (isteğe bağlı). |
| `COMMENTARY_INDICATOR_CONTEXT_MAX_CHARS` | Bağlam üst sınırı (varsayılan `24000`). |
| `POSITION_SUMMARY_INTERVAL_SECONDS` | Telegram açıkken periyodik özet (saniye); `0` = sadece `/ozet`. |
| `POSITION_SUMMARY_INCLUDE_AI` | `true` / `false` — özete LLM eklenip eklenmeyeceği. |
| `TELEGRAM_POLL_COMMANDS` | `true` = `/sat`, `/ozet` için `getUpdates` dinleyici. Başka bir süreç aynı bota polling yapıyorsa `false` yapın veya çakışmayı giderin (409). |

### 3. Uygulamayı çalıştırma

Proje kökünden:

```bash
source .venv/bin/activate
python app.py
```

Tarayıcı: `http://127.0.0.1:5001/` (veya seçtiğiniz `PORT`) — basit kontrol paneli ve test webhook alanı.

Sağlık kontrolü:

```bash
curl -s http://127.0.0.1:5001/health | python -m json.tool
```

---

## Webhook ve TradingView

- **Endpoint:** `POST /webhook` — gövde **JSON nesnesi** olmalı (ham `{...}` metni desteklenir).
- TradingView genelde **HTTPS** ister; yerelde `ngrok http 5001` gibi bir tünel ile `https://....../webhook` kullanın.
- **Güvenlik:** Tünel public ise `.env` dosyasında `WEBHOOK_TOKEN` ayarlayın. TradingView için en kolay yol query param:
  ```
  https://<tünel-adresi>/webhook?token=<WEBHOOK_TOKEN_değerin>
  ```
  Alternatif: JSON gövdesine `"token":"<değer>"` ekleyin (TV alarm mesaj kutusunda).

### Örnek gövdeler

Sabit hacim:

```json
{"islem":"LONG","sembol":"BINANCE:BTCUSDT","hacim":0.001}
```

Risk modu (`stop_loss` veya `stop_yuzde` gerekli):

```json
{
  "islem": "LONG",
  "sembol": "{{ticker}}",
  "stop_yuzde": 1.5,
  "risk_yuzde": 1,
  "tp_r": 2
}
```

`islem`: `LONG` veya `SHORT`. Risk modunda bot quote bakiyesinin `risk_yuzde` kadarını 1R zarar olarak hedefler ve `tp_r * R` mesafede TP LIMIT emri açar.

### TradingView alarm yapılandırması

1. TV'de indikatörünü seç → **Alarm oluştur**.
2. **Webhook URL:** `https://<tünel-adresi>/webhook` (yerelde `ngrok http 5001`).
3. **Webhook mesajı** kutusuna yukarıdaki örnek JSON'lardan birini yapıştır (TV `{{ticker}}` gibi placeholder'ları çözer).
4. Token kullanıyorsan URL'e `?token=<değer>` ekle veya JSON'a `"token":"<değer>"` koy.

---

## Test

### Unit testler (pytest)

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

135+ test; domain doğrulama, risk hesabı, sembol dönüşümü, sayı yuvarlama,
exchangeInfo cache, audit sink, webhook token route'larını kapsar.

### Yerel duman testi (emir göndermez, gerçek HTTP açar)

```bash
.venv/bin/python scripts/smoke_test_webhook.py
```

Test, `ENABLE_BINANCE` kapalı güvenli ayarlarla `/health` ve `/webhook` çağırır.

---

## Proje yapısı (özet)

| Yol | Rol |
|-----|-----|
| `app.py` | Giriş noktası, `load_dotenv`, Flask `run`. |
| `indicator_bot/domain/` | `Signal`, doğrulama; framework’ten bağımsız. |
| `indicator_bot/application/` | Ayarlar, port tanımları, use case’ler. |
| `indicator_bot/delivery/http/` | Flask rotaları, `app_factory`, statik panel. |
| `indicator_bot/infrastructure/binance/` | Global Binance executor + probe + account + symbols + risk_sizing. |
| `indicator_bot/infrastructure/telegram/` | Telegram bildirim, komut dinleyici, pozisyon özeti döngüsü. |
| `indicator_bot/infrastructure/commentary/` | LLM yorum (Anthropic / OpenAI) + ticker. |
| `indicator_bot/infrastructure/audit/` | Sinyal log + JSONL sink. |
| `scripts/smoke_test_webhook.py` | Yerel smoke test. |

---

## Sık karşılaşılan sorunlar

- **401 / -2015 (Binance):** API anahtarı, imza veya IP whitelist; spot işlem izni açık olmalı.
- **-1121 invalid symbol:** Sembol borsada listelenmiyor veya `symbol_map` ile uyuşmuyor.
- **-1013 / NOTIONAL:** Emir tutarı minimum işlem büyüklüğünün altında.
- **Telegram 403:** `TELEGRAM_CHAT_ID` kullanıcı ID’si olmalı.
- **Telegram 409:** Aynı bota birden fazla `getUpdates` (ikinci süreç veya BotFather webhook); tek süreç veya `TELEGRAM_POLL_COMMANDS=false`.
- **Webhook 400 “JSON bekliyor”:** TradingView mesaj kutusuna düz metin yerine geçerli JSON yapıştırın.
