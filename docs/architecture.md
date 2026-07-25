# Mimari

## Genel akış

```mermaid
flowchart TB
  subgraph Server["Sunucu (DigitalOcean)"]
    Flask[Flask app :5001]
    Queue[fund_remote_jobs kuyruğu]
    DB[(SQLite DB)]
    Tracker[±1% fund tracker]
    Binance[Binance Futures API]
  end

  subgraph PC["Ev PC — Playwright Worker"]
    Worker[fund_local_worker.py]
    PW[Chromium + Playwright]
    Storage[breakout_storage_state.json]
  end

  subgraph Breakout["Breakout Prop"]
    Portal[portal.breakoutprop.com]
    Terminal[trade.breakoutprop.com]
  end

  TV[TradingView webhook] --> Flask
  Flask --> Binance
  Flask --> Queue
  Flask --> DB
  Flask --> Tracker

  Worker -->|claim job| Queue
  Worker --> PW
  PW --> Storage
  PW --> Portal
  PW --> Terminal
  Worker -->|activate / mark-closed| Flask
```

## Roller

### Sunucu bot

- **Konum:** `164.92.163.222:5001` (Docker `indicator-bot`)
- **Görevler:**
  - TradingView webhook → Binance Futures emirleri
  - Fund sinyalleri → `fund_remote_jobs` kuyruğuna yazar (`BREAKOUT_MODE=remote`)
  - Web paneli (`/`) — fund geçmişi, coin seçimi, açık pozisyonlar
  - Sunucu tarafı ±1% fiyat tracker (fund açık pozisyonları kapatma)
- **Chromium yok** — Breakout emirleri sunucuda basılmaz

### PC worker

- **Script:** `scripts/fund_local_worker.py`
- **Görevler:**
  1. Sunucudan job claim (`place_limit`, `cancel_limit`, `close_position`)
  2. Breakout Terminal'de LIMIT emir + TP/SL
  3. Watchlist: dolmuş limitleri izle, TP/SL doğrula
  4. Open sync: DB'deki OPEN kayıtları Breakout ile karşılaştır
- **Neden PC'de:** Cloudflare ev/residential IP'de geçer; sunucu IP'si engellenir

## Fund işlem yaşam döngüsü

```
1. Webhook sinyali → sunucu fund kuralı geçerse job kuyruğa
2. PC worker job alır → Breakout'ta LIMIT + TP/SL basar
3. DB: PENDING kayıt
4. Watchlist (30 sn): fill + TP/SL doğrulanınca → DB OPEN
5. Open sync: Breakout'ta kapandıysa → DB SL/TP/MANUAL
6. Sunucu tracker: fiyat ±1% → DB kapatma (yedek)
```

## Breakout oturum

- Playwright `storage_state` ile çerezler `data/breakout_storage_state.json`'da saklanır
- Oturum düşerse IMAP ile otomatik yenileme (`email_inbox.py` + `session_watch.py`)
- Wallet ID: `.env` → `BREAKOUT_WALLET_ID` (ör. `W8SF-SV3T-R2K7-6A77` — Turbo Eval 1)

## Veri dosyaları

| Dosya | Açıklama |
|-------|----------|
| `data/indicator_bot.db` | Pozisyonlar, fund geçmişi, job kuyruğu |
| `data/breakout_storage_state.json` | Breakout login çerezleri |
| `data/fund_worker_watchlist.json` | Worker'ın izlediği bekleyen limitler |
| `data/breakout_shots/` | Playwright ekran görüntüleri (debug) |

## Modlar

| `BREAKOUT_MODE` | Davranış |
|-----------------|----------|
| `paper` | Fund emir simülasyonu (Breakout'a gitmez) |
| `remote` | Job kuyruğa yazar; PC worker işler |
| `live` | Sunucuda doğrudan Breakout (Chromium gerekir — önerilmez) |
