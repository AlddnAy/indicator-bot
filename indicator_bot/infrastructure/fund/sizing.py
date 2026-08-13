"""
Fon broker pozisyon boyutlandırma (Breakout).

Panel fund_risk_r = bakiyenin yüzde riski (sinyaldeki risk_yuzde YOK SAYILIR):
    1.0 → %1
    0.7 → %0.7
    0.5 → %0.5

Her Fund işlemi:
    risk_quote = balance × (fund_risk_r / 100)
    qty        = risk_quote / |entry − stop|
    TP         = webhook take_profit varsa onu; yoksa 1R
"""

from __future__ import annotations

from indicator_bot.domain.signal import Signal
from indicator_bot.infrastructure.binance.risk_sizing import (
    resolve_stop_price,
    resolve_take_profit_price,
    validate_stop_vs_entry,
)


def timeframe_wait_seconds(timeframe: str | None) -> int:
    """
    Limit GTD bekleme — Binance executor ile aynı tablo.
    1m→15dk, 2m→20dk, 3m→25dk, 45m→45dk, 1h→60dk.
    """
    tf = (timeframe or "15").strip().lower()
    explicit = {
        "1": 15 * 60, "1m": 15 * 60,
        "2": 20 * 60, "2m": 20 * 60,
        "3": 25 * 60, "3m": 25 * 60,
        "45": 45 * 60, "45m": 45 * 60,
        "60": 60 * 60, "1h": 60 * 60, "60m": 60 * 60,
    }
    if tf in explicit:
        return explicit[tf]
    minutes_map = {
        "5": 5, "5m": 5,
        "15": 15, "15m": 15,
        "30": 30, "30m": 30,
        "120": 120, "2h": 120,
        "240": 240, "4h": 240,
        "d": 1440, "1d": 1440, "day": 1440,
    }
    mins = minutes_map.get(tf, 15)
    return max(660, int(mins * 60 * 0.25))


def planned_r_value(
    entry: float | None, stop: float | None, tp: float | None
) -> float | None:
    """Hedef R = |TP−entry| / |entry−stop|."""
    if entry is None or stop is None or tp is None:
        return None
    r_dist = abs(entry - stop)
    if r_dist <= 0:
        return None
    return round(abs(tp - entry) / r_dist, 4)


def size_fund_position(
    signal: Signal,
    *,
    balance_usdt: float,
    fund_risk_r: float = 1.0,
    default_risk_yuzde: float = 1.0,  # geri uyumluluk; Fund'da kullanılmaz
) -> tuple[float | None, float | None, float | None, float | None, str | None]:
    """
    Limit giriş için miktar + stop + TP.

    risk_$ = balance × fund_risk_r%  (1.0→%1, 0.5→%0.5).
    Stop: webhook stop_loss; TP: webhook take_profit veya 1R fallback.

    Returns:
        (qty, entry, stop, tp, error)
    """
    del default_risk_yuzde  # Fund risk sadece panel fund_risk_r

    if signal.entry is None or float(signal.entry) <= 0:
        return None, None, None, None, "entry gerekli"
    entry = float(signal.entry)
    side = signal.side

    stop = resolve_stop_price(entry, side, signal)
    if stop is None:
        return None, entry, None, None, "stop_loss veya stop_yuzde gerekli"
    err = validate_stop_vs_entry(entry, stop, side)
    if err:
        return None, entry, stop, None, err

    # TP: indikatör take_profit verdiyse onu kullan; yoksa 1R.
    tp = resolve_take_profit_price(entry, stop, side, signal)
    if tp is None:
        from indicator_bot.infrastructure.binance.risk_sizing import take_profit_price

        tp = take_profit_price(entry, stop, side, 1.0)

    risk_pct = float(fund_risk_r)
    if balance_usdt <= 0 or risk_pct <= 0:
        return None, entry, stop, tp, "bakiye veya fund_risk_r geçersiz"

    risk_quote = balance_usdt * (risk_pct / 100.0)
    stop_dist = abs(entry - stop)
    if stop_dist <= 0:
        return None, entry, stop, tp, "stop mesafesi sıfır"
    qty = risk_quote / stop_dist
    if qty <= 0:
        return None, entry, stop, tp, "miktar sıfır"
    return qty, entry, stop, tp, None


def cap_fund_qty(
    qty: float,
    entry: float,
    *,
    balance_usdt: float,
    max_notional_usdt: float | None = None,
) -> float:
    """
    Breakout terminal max pozisyon boyutu — notional tavanı.
    Varsayılan: bakiyenin %2'si (10k → ~200 USD).
    """
    if qty <= 0 or entry <= 0:
        return qty
    cap = max_notional_usdt
    if cap is None or cap <= 0:
        cap = balance_usdt * 0.02
    cap = max(float(cap), 10.0)
    notional = qty * entry
    if notional <= cap:
        return qty
    return cap / entry


def round_fund_qty(qty: float, entry: float) -> float:
    """Breakout formu için makul ondalık."""
    if qty <= 0:
        return qty
    if entry >= 100:
        return round(qty, 5)
    if entry >= 1:
        return round(qty, 3)
    if entry >= 0.1:
        return round(qty, 2)
    return round(qty, 1)
