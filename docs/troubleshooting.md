# Sorun Giderme

## Cloudflare — "doğrulama sayfası görüldü"

**Belirti:** Worker log'unda `Cloudflare doğrulama sayfası görüldü — bekleniyor…`

**Neden:** Headless tarayıcı veya sunucu IP'si Cloudflare tarafından engellenir.

**Çözüm:**

1. `.env` → `BREAKOUT_PLAYWRIGHT_HEADLESS=false`
2. Worker'ı yeniden başlat; tarayıcıda bir kez Cloudflare'i geç
3. Oturum yenile: `python scripts/breakout_session_login.py --imap-auto`
4. Sunucu IP'sinde: `BREAKOUT_PROXY_URL` residential proxy gerekir

---

## "Terminal emir formu yüklenmedi"

**Belirti:** `Buy/Sell/Limit yok` veya eski mesaj `Al/Buy/Limit yok`

**Neden:** Yanlış wallet, oturum düşmüş, veya trade sayfası açılmamış.

**Çözüm:**

1. `BREAKOUT_WALLET_ID` doğru mu? (Dashboard → Wallet ID)
2. Oturum: `python scripts/breakout_session_login.py --imap-auto`
3. `data/breakout_shots/` screenshot'larına bak
4. Watchlist için emir formu **gerekmez** — `_open_terminal_for_scan` kullanır

---

## Worker "✓ job done" ama Breakout'ta emir yok

**Neden:** Eski wallet ID, sentetik order id (gerçek Breakout id değil), veya submit başarısız.

**Kontrol:**

1. Wallet ID güncel mi?
2. `data/breakout_shots/live_submitted.png` var mı?
3. Breakout Open orders sekmesi

---

## Open sync yanlış kapattı (terminalde hâlâ açık)

**Belirti:** `open sync kapandı FILUSDT SHORT #363 → SL` ama Breakout'ta pozisyon açık.

**Neden (düzeltildi):** Pozisyon tarayıcısında FIL/CRV/HBAR/ADA coin listesinde yoktu.

**Çözüm:** Güncel kodu çek; `list_open_positions_on_page` artık `FUND_SYMBOL_POOL` kullanır.

Panel kaydı yanlış kapandıysa bir sonraki sync düzeltebilir veya manuel DB düzeltmesi gerekir.

---

## "DB geri açıldı"

**Anlam:** Watchlist Breakout'ta dolu pozisyon + TP/SL gördü; panelde kayıt CANCELLED/kapalıydı → tekrar OPEN yapıldı.

Breakout'ta bir şey kapatılmadı; sadece panel senkronu.

---

## Watchlist: "limit henüz dolmadı"

**Normal.** Limit emir Breakout'ta bekliyor; fiyat gelince fill olur.

---

## 401 unauthorized (worker)

`FUND_WORKER_TOKEN` PC `.env` ile sunucu `.env` **aynı** olmalı.

---

## WinError 10061

PC'den sunucuya `:5001` bağlantı hatası — geçici ağ veya sunucu down. Birkaç saniye sonra tekrar dener.

---

## IMAP login çalışmıyor

```powershell
python scripts/breakout_session_login.py --imap-test
```

- Gmail uygulama şifresi (normal şifre değil)
- 2FA açık olmalı
- `BREAKOUT_EMAIL` doğru

---

## İki worker aynı anda

**Yapma.** Playwright kilidi ve çift emir riski. Bir PC'de worker çalışsın.

---

## Log mesajları özeti

| Log | Anlam |
|-----|-------|
| `↻ watchlist tarama (N): SYM` | Bekleyen limitler taranıyor |
| `✓ watchlist TP/SL OK` | Fill + TP/SL doğrulandı, DB OPEN |
| `… limit henüz dolmadı` | Normal — bekliyor |
| `✓ open sync kapandı` | Breakout'ta yok → DB kapandı |
| `✓ job #N done` | Kuyruk işi tamamlandı |
| `Trade URL … dashboard yolu denenecek` | Direkt URL açılmadı, yedek yol |
