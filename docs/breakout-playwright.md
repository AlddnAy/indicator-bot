# Breakout Playwright Otomasyonu

Breakout Prop terminal arayüzü (trade.breakoutprop.com) Playwright ile otomatikleştirilir.

## Terminal akışı

```
portal.breakoutprop.com/app/dashboard
        ↓ Open Terminal
trade.breakoutprop.com/.../trade
        ↓
Order form (Buy/Sell, Limit, Quantity, TP/SL)
        ↓
Positions sekmesi (açık pozisyonlar, TP/SL durumu)
```

## Modüller

| Modül | Dosya | Görev |
|-------|-------|-------|
| Terminal UI | `playwright_terminal.py` | Login, Cloudflare, Open Terminal, emir formu |
| Emirler | `playwright_orders.py` | Limit/market, watchlist, open sync |
| TP/SL UI | `tpsl_ui.py` | Pozisyonlar sekmesi, koruma ekleme |
| IMAP | `email_inbox.py` | Gmail'den onay linki |
| Oturum | `session_watch.py` | Oturum düşünce otomatik yenileme |

## Emir formu (yeni UI)

Breakout EN arayüzü:

- **Buy / Sell** — yön seçimi
- **Limit** — emir tipi
- **Limit price / Quantity** — fiyat ve miktar
- **TP/SL checkbox** — işaretlenince Take profit / Stop loss alanları açılır
- **Short (sell) FIL** / **Long (buy) XRP** — gönder butonu

Kod bunları şu fonksiyonlarla doldurur:

```
set_side()           → Buy/Sell veya Uzun/Kısa
set_order_type_limit() → Limit
fill_limit_price_qty() → fiyat + miktar
fill_order_form_tpsl() → TP/SL checkbox + alanlar
submit_order()       → Short (sell) TICKER / Long (buy) TICKER
confirm_order_dialog() → Onayla modalı
```

## Emir basma akışı (`place_limit_via_playwright`)

```
1. launch_browser (storage_state ile)
2. _open_trade_page → trade URL veya dashboard → Open Terminal
3. wait_for_terminal_trade_ui → Buy/Sell + Limit + Quantity algıla
4. select_symbol, set_side, set_order_type_limit
5. fill_limit_price_qty
6. fill_order_form_tpsl (stop/tp varsa)
7. submit_order + confirm_order_dialog
8. wait_for_fill=True ise: pozisyon satırı bekle → ensure_position_protected
```

Worker `wait_for_fill=False` kullanır — limit hızlı basılır, fill watchlist'te izlenir.

## Watchlist taraması

`try_protect_watch_items()` — 30 saniyede bir:

1. `_open_terminal_for_scan()` — **emir formu beklemez**, sadece Positions UI
2. Her watchlist maddesi için:
   - Pozisyon doldu mu? (`wait_position_row`)
   - TP/SL tam mı? (`position_has_full_tpsl` / `ensure_position_protected`)
3. Dolu + korumalı → sunucuya `/api/fund/pending/activate`

Watchlist dosyası: `data/fund_worker_watchlist.json`

## Open sync

`check_fund_open_on_breakout()`:

1. Sunucudan OPEN fund pozisyonları listele
2. Breakout Positions sekmesini tara (`list_open_positions_on_page`)
3. DB'de OPEN ama Breakout'ta yok → `/api/fund/open/mark-closed` (SL/TP/MANUAL)

**Önemli:** Tarama coin listesi `FUND_SYMBOL_POOL`'dan gelir (FIL, CRV, HBAR, ADA dahil).

## Headless vs headed

| Değişken | Varsayılan | Etki |
|----------|------------|------|
| `BREAKOUT_PLAYWRIGHT_HEADLESS` | `true` | Emir basma |
| `BREAKOUT_WATCH_HEADLESS` | PLAYWRIGHT ile aynı | Watchlist tarama |

PC'de önerilen: `BREAKOUT_PLAYWRIGHT_HEADLESS=false` (Cloudflare geçişi kolay).

## Wallet ID

Trade URL: `https://trade.breakoutprop.com/trade/{WALLET_ID}/{pair}`

Örnek wallet: `W8SF-SV3T-R2K7-6A77` (Turbo Eval 1)

Dashboard → Terminal Details → Wallet ID kopyala → `.env`

## Screenshot debug

Emir ve hata anlarında:

```
data/breakout_shots/live_filled.png
data/breakout_shots/live_submitted.png
```

## Desteklenen coin havuzu

`FUND_SYMBOL_POOL` (`symbol_allowlist.py`):

DOGE, XRP, NEAR, HBAR, FIL, CRV, ADA, AVAX, HYPE, LINK, INJ, AAVE, FARTCOIN, GRAM, TAO, ZEC

Panelden seçilen coinler bu havuzdan gelir; eşzamanlı açık+pending limit **2** (`rules.py`).
