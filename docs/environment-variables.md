# Ortam Değişkenleri (.env)

## Ana bot (sunucu + yerel)

| Değişken | Açıklama | Örnek |
|----------|----------|-------|
| `PORT` | HTTP portu | `5001` |
| `WEBHOOK_TOKEN` | Webhook + panel güvenlik token'ı | `Mx_...` |
| `ENABLE_BINANCE` | Gerçek Binance emirleri | `true` |
| `BINANCE_API_KEY` | Binance API key | |
| `BINANCE_API_SECRET` | Binance API secret | |
| `TRADE_MODE` | `futures` veya `spot` | `futures` |

## Fund / Breakout

| Değişken | Açıklama | Örnek |
|----------|----------|-------|
| `BREAKOUT_MODE` | `paper` / `remote` / `live` | `remote` (sunucu), PC worker işler |
| `BREAKOUT_WALLET_ID` | Aktif Breakout wallet | `W8SF-SV3T-R2K7-6A77` |
| `BREAKOUT_EMAIL` | Breakout giriş e-postası | `aldnn.ay@gmail.com` |
| `BREAKOUT_IMAP_HOST` | IMAP sunucusu | `imap.gmail.com` |
| `BREAKOUT_IMAP_PORT` | IMAP port | `993` |
| `BREAKOUT_IMAP_USER` | Boşsa BREAKOUT_EMAIL | |
| `BREAKOUT_IMAP_PASSWORD` | Gmail **uygulama şifresi** | |
| `BREAKOUT_PROXY_URL` | Residential proxy (opsiyonel) | `http://user:pass@host:port` |
| `BREAKOUT_PLAYWRIGHT_HEADLESS` | Emir basarken headless | `false` (PC önerilir) |
| `BREAKOUT_WATCH_HEADLESS` | Sync/watchlist headless | `true` (arka plan, pencere yok) |
| `BREAKOUT_API_KEY` | Kraken-style API (deneysel) | |
| `BREAKOUT_API_SECRET` | API secret | |
| `BREAKOUT_SESSION_WATCH_BROWSER` | Sunucuda oturum izleme | `true` |
| `BREAKOUT_SESSION_WATCH_SEC` | Oturum kontrol aralığı (sn) | `300` |

## Fund worker (PC)

| Değişken | Açıklama | Örnek |
|----------|----------|-------|
| `FUND_WORKER_SERVER` | Sunucu bot URL | `http://164.92.163.222:5001` |
| `FUND_WORKER_TOKEN` | Worker auth token | Sunucu `.env` ile **aynı** |
| `FUND_PAPER_BALANCE_USDT` | Paper mod bakiye | `10000` |

## Sunucu `.env` örneği (Fund kısmı)

```env
BREAKOUT_MODE=remote
FUND_WORKER_TOKEN=HnKbNfFhQjhWp0LZreFj8OaXydy98MmM
BREAKOUT_WALLET_ID=W8SF-SV3T-R2K7-6A77
BREAKOUT_EMAIL=aldnn.ay@gmail.com
BREAKOUT_IMAP_PASSWORD=...
```

## PC worker `.env` örneği

```env
BREAKOUT_MODE=remote
BREAKOUT_WALLET_ID=W8SF-SV3T-R2K7-6A77
BREAKOUT_PLAYWRIGHT_HEADLESS=false
FUND_WORKER_SERVER=http://164.92.163.222:5001
FUND_WORKER_TOKEN=HnKbNfFhQjhWp0LZreFj8OaXydy98MmM
BREAKOUT_EMAIL=aldnn.ay@gmail.com
BREAKOUT_IMAP_PASSWORD=...
```

> `FUND_WORKER_TOKEN` yoksa `WEBHOOK_TOKEN` fallback olarak kullanılır.

## Gmail uygulama şifresi

1. Google Hesap → Güvenlik → 2 Adımlı Doğrulama (açık)
2. Uygulama şifreleri → Mail → cihaz adı
3. 16 haneli şifreyi `BREAKOUT_IMAP_PASSWORD`'a yaz

Normal Gmail şifresi **çalışmaz**.
