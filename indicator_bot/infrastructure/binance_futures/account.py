"""
Futures cüzdan bakiyesi — GET /fapi/v2/balance (imzalı).

Risk modunda pozisyon boyutu bu bakiyenin risk_yuzde'sine göre hesaplanır.
"""

from __future__ import annotations

import logging

from indicator_bot.application.settings import Settings
from indicator_bot.infrastructure.binance_futures.client import signed_request

logger = logging.getLogger(__name__)


def get_futures_available_balance(
    settings: Settings, asset: str = "USDT"
) -> float | None:
    """
    Verilen varlığın (varsayılan USDT) kullanılabilir futures bakiyesi.

    /fapi/v2/balance yanıtı: [{"asset":"USDT","balance":"..","availableBalance":".."}, ...]
    availableBalance = açık emir/pozisyon marjı düşülmüş, yeni emir için kullanılabilir kısım.

    Returns:
        float bakiye veya hata durumunda None.
    """
    status, data = signed_request(settings, "GET", "/fapi/v2/balance")
    if status != 200 or not isinstance(data, list):
        logger.warning("Futures bakiye okunamadı: status=%s data=%s", status, data)
        return None

    asset_u = asset.upper()
    for row in data:
        if not isinstance(row, dict):
            continue
        if str(row.get("asset", "")).upper() == asset_u:
            try:
                return float(row.get("availableBalance") or 0.0)
            except (TypeError, ValueError):
                return None
    # Varlık listede yoksa 0 sayalım (bakiye yok) — None değil ki "okunamadı" ile karışmasın.
    return 0.0
