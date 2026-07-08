"""
Global Binance spot: yüzde risk ile pozisyon boyutlandırma ve stop/TP fiyat hesabı.

Burada saf matematik var — broker'a istek atmaz, dolayısıyla unit test'i kolaydır.
Tüm fonksiyonlar deterministik (aynı girdi → aynı çıktı).
"""

from __future__ import annotations

from indicator_bot.domain.signal import Signal, TradeSide


# ─────────────────────────────────────────────────────────────────────────────
# Stop fiyatı çözümü
# ─────────────────────────────────────────────────────────────────────────────
def resolve_stop_price(entry: float, side: TradeSide, signal: Signal) -> float | None:
    """
    Stop fiyatını hesapla.
        - signal.stop_loss verilmişse: mutlak fiyat olarak kullan (en güvenli).
        - signal.stop_yuzde verilmişse: giriş fiyatına göre % mesafe.
          * LONG  → stop = entry × (1 − p/100)   (girişin altında)
          * SHORT → stop = entry × (1 + p/100)   (girişin üstünde)
        - İkisi de yoksa: None (risk modu kullanılamaz).
    """
    # Mutlak stop fiyatı doğrudan kullanılır; daha öngörülebilir.
    if signal.stop_loss is not None:
        return float(signal.stop_loss)

    # Yüzde modu: yön bilgisine göre yukarı/aşağı doğru kaydır.
    if signal.stop_yuzde is not None and signal.stop_yuzde > 0:
        p = float(signal.stop_yuzde)
        if side == TradeSide.LONG:
            return entry * (1.0 - p / 100.0)
        return entry * (1.0 + p / 100.0)

    return None


# ─────────────────────────────────────────────────────────────────────────────
# Stop / entry mantık doğrulaması
# ─────────────────────────────────────────────────────────────────────────────
def validate_stop_vs_entry(entry: float, stop: float, side: TradeSide) -> str | None:
    """
    Stop fiyatı giriş fiyatıyla mantıklı bir konumda mı?
        - LONG:  stop entry'nin altında olmalı (zarar kesimi).
        - SHORT: stop entry'nin üstünde olmalı.
    Hatalıysa kısa açıklama döner; geçerliyse None.
    """
    if stop <= 0 or entry <= 0:
        return "Geçersiz entry veya stop fiyatı."

    if side == TradeSide.LONG:
        # LONG → fiyat düşerse zarar; stop entry'nin altında olmalı.
        if stop >= entry:
            return "LONG için stop, giriş fiyatının altında olmalı."
    else:
        # SHORT → fiyat çıkarsa zarar; stop entry'nin üstünde olmalı.
        if stop <= entry:
            return "SHORT için stop, giriş fiyatının üstünde olmalı."

    return None


# ─────────────────────────────────────────────────────────────────────────────
# Kâr al (TP) fiyatı — risk:reward (R) oranıyla
# ─────────────────────────────────────────────────────────────────────────────
def take_profit_price(entry: float, stop: float, side: TradeSide, tp_r: float) -> float:
    """
    R = |entry − stop|  → 1R kazanç, |stop − entry| kadar para demek.
    TP fiyatı = entry'den tp_r × R uzaklıkta, yön doğrultusunda.
        - LONG:  TP yukarıda → entry + tp_r × R
        - SHORT: TP aşağıda  → entry − tp_r × R
    """
    r = abs(entry - stop)
    if side == TradeSide.LONG:
        return entry + tp_r * r
    return entry - tp_r * r


def resolve_take_profit_price(
    entry: float, stop: float, side: TradeSide, signal: Signal
) -> float | None:
    """
    TP fiyatını çöz — öncelik sırası:
        1) signal.take_profit (mutlak fiyat — indikatörün "Optimal Gain"/yeşil çizgisi).
           Yön doğrulaması yapılır: LONG'da TP girişin üstünde, SHORT'ta altında olmalı;
           mantıksızsa None (TP kurulmaz, ama SL yine kurulur).
        2) tp_r > 0 ise R katıyla hesapla.
        3) tp_r == 0 → None (TP istenmiyor).
    """
    # 1) Mutlak TP — indikatör hedefi.
    if signal.take_profit is not None:
        tp = float(signal.take_profit)
        # Yön tutarlılığı: ters taraftaysa kurmaktansa atla (borsa zaten reddeder).
        if side == TradeSide.LONG and tp <= entry:
            return None
        if side == TradeSide.SHORT and tp >= entry:
            return None
        return tp

    # 2) R katı.
    if float(signal.tp_r) > 0:
        return take_profit_price(entry, stop, side, float(signal.tp_r))

    # 3) TP yok.
    return None


# ─────────────────────────────────────────────────────────────────────────────
# OCO için stop-limit fiyatı
# ─────────────────────────────────────────────────────────────────────────────
def stop_limit_price(
    stop_price: float,
    entry_side: TradeSide,
    offset_pct: float,
) -> float:
    """
    Stop tetiklendikten sonra gönderilecek LIMIT emrinin fiyatı.

    Mantık: tetik fiyatından biraz daha 'kötü' tarafa kaydır ki LIMIT mutlaka dolsun.
    Eğer offset 0 olursa LIMIT tam tetik fiyatına gider — likidite az olduğunda
    dolmama riski büyür. Varsayılan %0.5 makul bir denge.

        - LONG entry  → çıkış SELL → fiyat aşağı düşmüş, LIMIT < stopPrice (aşağıda kesin satar)
        - SHORT entry → çıkış BUY  → fiyat yukarı çıkmış, LIMIT > stopPrice (yukarıda kesin alır)
    """
    # Negatif offset'i 0'a kırp; mantıksız değerle çağıran kod kıramasın.
    factor = max(offset_pct, 0.0) / 100.0

    if entry_side == TradeSide.LONG:
        return stop_price * (1.0 - factor)
    return stop_price * (1.0 + factor)
