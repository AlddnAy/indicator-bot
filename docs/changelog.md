# Changelog — Fund / Breakout Geliştirmeleri

## 2026-08 — İstatistikler, geçmiş, sync

- **Doğrulanmış Fund istatistik kaynağı:** `data/fund_breakout_trades.json` (Tem baseline + Ağu Breakout SS)
- **`breakout_canonical.py`** + `/api/fund/breakout-stats` + `/api/stats/periods`
- **Panel:** ayrı **İstatistikler** sekmesi — Fund + Binance yan yana, broker bağımsız; 1/3/7/15/30 gün
- **Geçmiş:** açılış saati, R, TP/SL sonucu sütunları
- **Import:** `import_fund_breakout_canonical.py` JSON kaynak; `--replace` / `--merge`
- **Sync / PnL:** live qty sanitize, saçma PnL reddi, duplicate SL Telegram önleme
- **Fund proximity alert** (stop zone / stagnant) kapatıldı — yalnızca Binance
- Tracker remote/live modda Fund pozisyonunu fiyatla kapatmaz (worker mark-closed)

## Panel & DB (2026-07)

- **Fund coin havuzu genişletildi:** NEAR, HBAR, FIL, CRV, ADA (+ mevcut coinler)
- **Breakout tarzı fund geçmişi** panel UI'da (open/close, ref, pnl%)
- **`import_fund_breakout_canonical.py`** — Breakout kapalı işlemleri DB'ye import
- **`fund_panel_since`** — panel tarih filtresi (2026-07-20)
- Hayalet CANCELLED kayıtları panelde gizlenir

## Fund worker (PC)

- **`fund_local_worker.py`** — sunucu kuyruğundan job alır, Breakout'ta limit basar
- Limit **hızlı basılır** (`wait_for_fill=False`); fill + TP/SL **watchlist** ile izlenir (30 sn)
- **Watchlist headed mod** — `BREAKOUT_PLAYWRIGHT_HEADLESS=false` ise watchlist de görünür tarayıcı
- Open sync: DB OPEN ↔ Breakout pozisyon eşitleme
- GTD dolunca limit iptal + DB CANCELLED

## Breakout Playwright (yeni UI)

- **Buy/Sell + Limit + Order form** algılama (`wait_for_terminal_trade_ui`)
- **`fill_order_form_tpsl()`** — emir formunda TP/SL checkbox + Take profit / Stop loss
- **`Short (sell) TICKER` / `Long (buy) TICKER`** submit butonları
- Dashboard → **Open Terminal** yedek yolu
- **`BREAKOUT_WALLET_ID`** düzeltmesi (Dashboard Wallet ID)
- Watchlist taraması **`_open_terminal_for_scan`** — emir formu beklemez, Positions UI yeterli

## IMAP otomatik login

- **`email_inbox.py`** — Gmail IMAP ile onay maili bekle + link tıkla
- **`login_imap_email_confirm_flow`** — tam otomatik oturum
- **`breakout_session_login.py --imap-auto`** — varsayılan mod (IMAP yapılandırılmışsa)
- **`session_watch.py`** — oturum düşünce otomatik IMAP yenileme

## TP/SL & tracker

- Mesdicator fiyatları öncelikli; yoksa ±1.2% yedek
- Sunucu **±1% fund tracker** — açık pozisyonları fiyatla kapatma
- Watchlist: GTD önce Breakout tara, doluysa iptal etme
- API: fill activate + CANCELLED geri aç + stop/tp sync

## Bug fix'ler

- **FIL open sync:** pozisyon tarayıcısına FIL, CRV, HBAR, ADA eklendi (`FUND_SYMBOL_POOL`)
- Watchlist headless Cloudflare takılması → headed inherit
- Yanlış wallet ID ile trade URL açılamaması

## Canlı panel sync (2026-07-25)

- **Breakout canlı snapshot:** worker 30 sn'de terminal tarar → `/api/fund/live/push`
- **DB upsert:** Breakout'taki açık pozisyonlar otomatik DB'ye eklenir/güncellenir
- **Panel:** cüzdan, equity, canlı PnL, TP/SL durumu (FON durum kartı + Canlı İşlemler)
- **Binance:** borsa `positionRisk` ile DB'de olmayan açık pozisyonlar da gösterilir

## Sunucu altyapı

- DigitalOcean `164.92.163.222` — Docker indicator-bot :5001
- XFCE + XRDP + Chromium + Playwright (proxy gelene kadar worker PC'de)
- `scripts/deploy_to_server.sh` — hızlı container deploy

## Bekleyen / planlanan

- [ ] Residential proxy (`BREAKOUT_PROXY_URL`) — sunucuda worker
- [ ] Worker → systemd service (sunucuya taşıma)
- [ ] Breakout API doğrudan emir (Playwright yerine — araştırma aşamasında)
