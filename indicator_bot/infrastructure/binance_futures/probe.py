"""
Futures bağlantı sağlık kontrolü (/health için) — BrokerProbePort uyumlu.

Anahtar var mı + futures sunucusuna erişiliyor mu (imzalı bakiye çağrısı) bakar.
"""

from __future__ import annotations

from indicator_bot.application.settings import Settings
from indicator_bot.infrastructure.binance_futures.client import public_get, signed_request


class BinanceFuturesApiProbe:
    """enable_binance + TRADE_MODE=futures iken /health bunu kullanır."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def probe(self) -> tuple[bool, str]:
        """(True, "ok") veya (False, kısa hata metni)."""
        s = self._settings
        if not s.binance_api_key or not s.binance_api_secret:
            return False, "Futures API key/secret eksik."

        # 1) Sunucuya erişim (public ping).
        status, _ = public_get(s, "/fapi/v1/ping")
        if status != 200:
            return False, f"Futures sunucusuna erişilemiyor (ping status={status})."

        # 2) İmza + yetki kontrolü (bakiye çağrısı imzalı).
        bstatus, bdata = signed_request(s, "GET", "/fapi/v2/balance")
        if bstatus != 200:
            msg = bdata.get("msg") if isinstance(bdata, dict) else bdata
            return False, f"Futures kimlik/yetki hatası: {msg}"
        return True, "ok"
