"""Breakout açık pozisyon senkronu — DB OPEN vs Terminal gerçeği."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_FUND_MAJOR_SYMBOLS = frozenset({"BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT"})

# Makul fund pozisyon tavanı (USDT notional) — panel max'ının üstü sync reddedilir.
_DEFAULT_MAX_NOTIONAL_USDT = 10_000.0
# Telegram / DB için üst R sınırı (gerçek işlemler genelde < 5R).
MAX_PLAUSIBLE_FUND_PNL_R = 25.0


def valid_fund_entry_price(symbol: str, entry: float | None) -> bool:
    """Canlı sync giriş fiyatı — size_usd yanlış parse edilirse reddet."""
    if entry is None or entry <= 0:
        return False
    sym = str(symbol or "").upper()
    # Altcoinde 500+ genelde size_usd yanlış parse (ör. ADA 605); HYPE ~55 geçer.
    if sym not in _FUND_MAJOR_SYMBOLS and entry > 500:
        return False
    return True


def sanitize_fund_live_qty(
    symbol: str,
    *,
    entry: float | None,
    qty: float | None,
    size_usd: float | None,
    max_notional_usdt: float = _DEFAULT_MAX_NOTIONAL_USDT,
) -> tuple[float | None, float | None]:
    """
    Breakout DOM parse → güvenli (entry, qty).

    Cüzdan bakiyesi size_usd sanılırsa notional tavanı reddeder.
    """
    if entry is None:
        return None, None
    try:
        en = float(entry)
    except (TypeError, ValueError):
        return None, None
    if not valid_fund_entry_price(symbol, en):
        return None, None

    cap = max(100.0, float(max_notional_usdt))
    q: float | None = None
    if qty is not None:
        try:
            q = float(qty)
        except (TypeError, ValueError):
            q = None
    if (q is None or q <= 0) and size_usd is not None:
        try:
            su = float(size_usd)
            if 0 < su <= cap and en > 0:
                q = su / en
        except (TypeError, ValueError, ZeroDivisionError):
            q = None

    if q is None or q <= 0:
        return en, None

    notional = en * q
    if notional > cap:
        logger.warning(
            "fund live sync reddedildi %s entry=%s qty=%s notional=%.2f > cap=%.2f",
            symbol, en, q, notional, cap,
        )
        return None, None
    return en, q


def is_plausible_fund_pnl(
    pnl_quote: float | None,
    pnl_r: float | None,
    *,
    max_notional_usdt: float = _DEFAULT_MAX_NOTIONAL_USDT,
) -> bool:
    """Saçma Telegram/DB kapanışlarını filtrele."""
    cap = max(100.0, float(max_notional_usdt)) * 3.0
    if pnl_quote is not None and abs(float(pnl_quote)) > cap:
        return False
    if pnl_r is not None and abs(float(pnl_r)) > MAX_PLAUSIBLE_FUND_PNL_R:
        return False
    return True


def fund_effective_stop_tp(
    entry: float | None,
    side: str,
    stop: float | None,
    tp: float | None,
    *,
    pct: float = 1.2,
) -> tuple[float | None, float | None]:
    """DB'de stop/tp yoksa girişten ±pct% türet (panel fallback; webhook tercih edilir)."""
    if entry is None:
        return stop, tp
    if stop is not None and tp is not None:
        return float(stop), float(tp)
    p = pct / 100.0
    en = float(entry)
    is_long = str(side).upper() == "LONG"
    if is_long:
        sl = float(stop) if stop is not None else en * (1.0 - p)
        tpv = float(tp) if tp is not None else en * (1.0 + p)
    else:
        sl = float(stop) if stop is not None else en * (1.0 + p)
        tpv = float(tp) if tp is not None else en * (1.0 - p)
    return sl, tpv


def infer_fund_close_reason(
    side: str,
    entry: float | None,
    stop: float | None,
    tp: float | None,
    close_price: float | None,
) -> str:
    """
    Kapanış fiyatına göre TP / SL / MANUAL.

    stop/tp yoksa PnL işaretinden türet.
    """
    if close_price is None or entry is None:
        return "MANUAL"
    is_long = str(side).upper() == "LONG"
    cp = float(close_price)
    en = float(entry)

    if stop is not None:
        sp = float(stop)
        if is_long and cp <= sp * 1.002:
            return "SL"
        if not is_long and cp >= sp * 0.998:
            return "SL"

    if tp is not None:
        tpv = float(tp)
        if is_long and cp >= tpv * 0.998:
            return "TP"
        if not is_long and cp <= tpv * 1.002:
            return "TP"

    diff = (cp - en) if is_long else (en - cp)
    if diff > 0:
        return "TP"
    if diff < 0:
        return "SL"
    return "MANUAL"


def compute_fund_pnl(
    side: str,
    entry: float | None,
    stop: float | None,
    qty: float | None,
    close_price: float | None,
) -> tuple[float | None, float | None]:
    """(pnl_quote, pnl_r)"""
    if close_price is None or entry is None or qty is None:
        return None, None
    is_long = str(side).upper() == "LONG"
    diff = (float(close_price) - float(entry)) if is_long else (float(entry) - float(close_price))
    pnl_quote = round(diff * float(qty), 8)
    pnl_r = None
    if stop is not None:
        risk = (float(entry) - float(stop)) if is_long else (float(stop) - float(entry))
        if risk and abs(risk) > 0:
            pnl_r = round(diff / risk, 4)
    return pnl_quote, pnl_r
