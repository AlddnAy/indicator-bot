"""
Futures emir durumu sorgusu — GET /fapi/v1/order (imzalı).

Tracker'a (Faz C) spot query_order ile AYNI imzayla verilir:
    query_futures_order(settings, symbol, order_id) -> dict | None
Böylece tracker spot/futures farkını bilmeden kapanış algılayabilir.

Dönen sözlük tracker._fill_price tarafından okunur; futures ortalama dolum
fiyatı 'avgPrice' alanındadır (spot'taki cummulativeQuoteQty/executedQty yerine).
"""

from __future__ import annotations

import logging

from indicator_bot.application.settings import Settings
from indicator_bot.infrastructure.binance_futures.client import signed_request

logger = logging.getLogger(__name__)


def query_futures_order(
    settings: Settings, symbol: str, order_id: int
) -> dict | None:
    """
    Tek bir futures emrinin durumunu çek.

    Returns:
        Emir JSON sözlüğü (status, executedQty, avgPrice, side, type ...) veya None.
    """
    if not settings.binance_api_key or not settings.binance_api_secret:
        return None
    status, data = signed_request(
        settings, "GET", "/fapi/v1/order",
        {"symbol": symbol, "orderId": str(order_id)},
    )
    if status != 200 or not isinstance(data, dict):
        # -2013 "Order does not exist" gibi durumlar burada None döner.
        if status not in (0, 200):
            logger.warning(
                "Futures order sorgusu symbol=%s orderId=%s status=%s msg=%s",
                symbol, order_id, status,
                data.get("msg") if isinstance(data, dict) else data,
            )
        return None
    return data
