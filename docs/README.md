# Indicator Bot — Dokümantasyon

Bu klasör, özellikle **Fund (Breakout) + Playwright worker** geliştirmelerinin kurulum, mimari ve sorun giderme rehberlerini içerir.

## Hızlı başlangıç (yeni PC)

Başka bir bilgisayardan devam edeceksen önce şunu oku:

→ **[Fund Worker Kurulumu](fund-worker-setup.md)**

## İçindekiler

| Dosya | Konu |
|-------|------|
| [architecture.md](architecture.md) | Sistem mimarisi — sunucu bot, PC worker, Breakout |
| [fund-worker-setup.md](fund-worker-setup.md) | Yeni PC kurulumu, oturum, worker başlatma |
| [breakout-playwright.md](breakout-playwright.md) | Playwright otomasyonu — emir formu, TP/SL, watchlist |
| [environment-variables.md](environment-variables.md) | Tüm `.env` değişkenleri |
| [deployment.md](deployment.md) | Sunucuya deploy, Docker, import scriptleri |
| [troubleshooting.md](troubleshooting.md) | Cloudflare, emir formu, open sync, sık hatalar |
| [changelog.md](changelog.md) | Son geliştirmeler özeti |

## Bileşen özeti

```
TradingView webhook
       ↓
Sunucu bot (164.92.163.222:5001)
  ├── Binance Futures emirleri
  ├── Fund job kuyruğu (BREAKOUT_MODE=remote)
  ├── Panel + DB
  └── ±1% TP/SL tracker (sunucu tarafı)

PC Worker (fund_local_worker.py)
  ├── Kuyruktan iş alır
  ├── Breakout Terminal'de LIMIT + TP/SL basar
  ├── Watchlist: fill + koruma izler
  └── Open sync: DB ↔ Breakout pozisyon eşitleme
```

## Önemli dosyalar (kod)

| Dosya | Rol |
|-------|-----|
| `scripts/fund_local_worker.py` | PC worker ana döngüsü |
| `scripts/breakout_session_login.py` | Breakout oturum kurulumu (IMAP) |
| `indicator_bot/infrastructure/fund/playwright_terminal.py` | Terminal UI — login, emir formu |
| `indicator_bot/infrastructure/fund/playwright_orders.py` | Limit/market emir, watchlist tarama |
| `indicator_bot/infrastructure/fund/tpsl_ui.py` | Pozisyonlar sekmesi, TP/SL UI |
| `indicator_bot/infrastructure/fund/email_inbox.py` | Gmail IMAP otomatik login |
| `data/breakout_storage_state.json` | Playwright oturum çerezleri |
| `data/fund_worker_watchlist.json` | Bekleyen limit + fill izleme listesi |
