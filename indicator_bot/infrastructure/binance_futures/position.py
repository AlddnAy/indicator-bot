"""
Futures pozisyon miktarı sorgusu — GET /fapi/v2/positionRisk (imzalı).

Tracker'ın futures kapanış algılaması bunu kullanır: bir sembolün net pozisyon
miktarı (positionAmt) 0 ise pozisyon kapanmıştır. Algo emirler (TP/SL) eski order
endpoint'inde görünmediği için kapanışı emirden değil POZİSYONDAN anlarız.

İmza: get_futures_position_amt(settings, symbol) -> float | None
    float  → net pozisyon miktarı (LONG +, SHORT -, kapalı 0.0)
    None   → sorgu hatası (tracker bu turu atlar, sonra tekrar dener)
"""

from __future__ import annotations

import logging

from indicator_bot.application.settings import Settings
from indicator_bot.infrastructure.binance_futures.client import signed_request

logger = logging.getLogger(__name__)


def get_futures_position_amt(settings: Settings, symbol: str) -> float | None:
    """Sembolün net açık pozisyon miktarı (one-way mode). Hata olursa None."""
    if not settings.binance_api_key or not settings.binance_api_secret:
        return None
    status, data = signed_request(
        settings, "GET", "/fapi/v2/positionRisk", {"symbol": symbol}
    )
    if status != 200 or not isinstance(data, list):
        logger.warning(
            "Futures pozisyon sorgusu symbol=%s status=%s", symbol, status
        )
        return None
    # positionRisk bir sembol için liste döner (one-way'de tek eleman).
    for p in data:
        if not isinstance(p, dict):
            continue
        if str(p.get("symbol", "")).upper() == symbol.upper():
            try:
                return float(p.get("positionAmt") or 0.0)
            except (TypeError, ValueError):
                return None
    # Sembol listede yoksa pozisyon yok demektir (0).
    return 0.0


def list_futures_open_positions(settings: Settings) -> list[dict]:
    """
    Binance Futures tüm açık pozisyonlar (positionAmt != 0).
    Panel canlı gösterim — DB'de olmayanları tamamlar.
    """
    if not settings.binance_api_key or not settings.binance_api_secret:
        return []
    status, data = signed_request(settings, "GET", "/fapi/v2/positionRisk", {})
    if status != 200 or not isinstance(data, list):
        logger.warning("Futures positionRisk list status=%s", status)
        return []
    out: list[dict] = []
    for p in data:
        if not isinstance(p, dict):
            continue
        try:
            amt = float(p.get("positionAmt") or 0.0)
        except (TypeError, ValueError):
            continue
        if abs(amt) < 1e-12:
            continue
        sym = str(p.get("symbol") or "").upper()
        if not sym:
            continue
        side = "LONG" if amt > 0 else "SHORT"
        try:
            entry = float(p.get("entryPrice") or 0.0)
        except (TypeError, ValueError):
            entry = None
        try:
            mark = float(p.get("markPrice") or 0.0)
        except (TypeError, ValueError):
            mark = None
        try:
            pnl = float(p.get("unRealizedProfit") or 0.0)
        except (TypeError, ValueError):
            pnl = None
        out.append({
            "symbol": sym,
            "side": side,
            "entry": entry,
            "mark": mark,
            "qty": abs(amt),
            "pnl_quote": pnl,
            "leverage": p.get("leverage"),
        })
    return out
