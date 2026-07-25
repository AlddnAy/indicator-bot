"""Breakout açık pozisyon senkronu — DB OPEN vs Terminal gerçeği."""

from __future__ import annotations


def fund_effective_stop_tp(
    entry: float | None,
    side: str,
    stop: float | None,
    tp: float | None,
    *,
    pct: float = 1.0,
) -> tuple[float | None, float | None]:
    """DB'de stop/tp yoksa girişten ±pct% türet (panel + tracker ile aynı)."""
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
