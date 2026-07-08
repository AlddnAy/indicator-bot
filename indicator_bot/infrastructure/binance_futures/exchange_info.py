"""
Futures sembol filtreleri — GET /fapi/v1/exchangeInfo (public) + TTL cache.

Spot ile aynı SymbolFilters yapısını kullanır ama futures filtre adları farklıdır:
    - LOT_SIZE.stepSize / minQty        → limit emir miktar adımı
    - MARKET_LOT_SIZE.stepSize          → MARKET emir miktar adımı (bunu tercih ederiz)
    - PRICE_FILTER.tickSize             → fiyat adımı
    - MIN_NOTIONAL.notional             → minimum işlem tutarı (spot'ta 'minNotional', futures'ta 'notional')
"""

from __future__ import annotations

import logging
import threading
import time

from indicator_bot.application.settings import Settings
from indicator_bot.infrastructure.binance.exchange_info import SymbolFilters, _to_float
from indicator_bot.infrastructure.binance_futures.client import public_get

logger = logging.getLogger(__name__)

_FALLBACK_MIN_NOTIONAL_USDT = 5.0  # Futures min notional genelde ~5 USDT


class FuturesExchangeInfoCache:
    """Sembol bazında SymbolFilters önbelleği (futures). Spot cache ile aynı arayüz."""

    def __init__(self, settings: Settings, ttl_seconds: int = 300) -> None:
        self._settings = settings
        self._ttl = ttl_seconds
        self._cache: dict[str, tuple[SymbolFilters, float]] = {}
        self._lock = threading.Lock()

    def get(self, symbol: str) -> SymbolFilters | None:
        """Filtreleri ver; cache miss/bayatsa Binance'ten çek. Hata olursa None."""
        symbol = symbol.strip().upper()
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(symbol)
            if cached is not None:
                filt, fetched_at = cached
                if (now - fetched_at) < self._ttl:
                    return filt

        fresh = self._fetch_one(symbol)
        if fresh is None:
            return None
        with self._lock:
            self._cache[symbol] = (fresh, time.monotonic())
        return fresh

    def _fetch_one(self, symbol: str) -> SymbolFilters | None:
        status, payload = public_get(
            self._settings, "/fapi/v1/exchangeInfo", {"symbol": symbol}
        )
        if status != 200 or not isinstance(payload, dict):
            logger.warning(
                "Futures exchangeInfo alınamadı symbol=%s status=%s", symbol, status
            )
            return None
        syms = payload.get("symbols")
        if not isinstance(syms, list) or not syms:
            return None
        # KRİTİK: Futures exchangeInfo bazen 'symbol' parametresini yok sayıp TÜM
        # sembolleri döndürür. syms[0] almak YANLIŞ sembolün filtrelerini (tick/step)
        # verir → fiyat/miktar yuvarlama bozulur. Bu yüzden listede istenen sembolü ara.
        sym_obj = next(
            (x for x in syms
             if isinstance(x, dict) and str(x.get("symbol", "")).upper() == symbol.upper()),
            None,
        )
        if sym_obj is None:
            # Tek sembol döndüyse (filtre çalışmışsa) onu kullan; yoksa bulunamadı.
            sym_obj = syms[0] if len(syms) == 1 and isinstance(syms[0], dict) else None
        if not isinstance(sym_obj, dict):
            return None
        return parse_futures_filters(symbol, sym_obj)


def parse_futures_filters(symbol: str, sym_obj: dict) -> SymbolFilters:
    """
    Futures symbol objesinden 4 alanı çıkar. Eksik değerler fallback'e düşer.

    MARKET emir kullandığımız için miktar adımını öncelikle MARKET_LOT_SIZE'dan,
    yoksa LOT_SIZE'dan alırız.
    """
    step_size = 0.0
    market_step = 0.0
    tick_size = 0.0
    min_qty = 0.0
    min_notional = _FALLBACK_MIN_NOTIONAL_USDT

    filters = sym_obj.get("filters")
    if isinstance(filters, list):
        for f in filters:
            if not isinstance(f, dict):
                continue
            ftype = str(f.get("filterType", "")).upper()
            if ftype == "LOT_SIZE":
                step_size = _to_float(f.get("stepSize"), step_size)
                min_qty = _to_float(f.get("minQty"), min_qty)
            elif ftype == "MARKET_LOT_SIZE":
                market_step = _to_float(f.get("stepSize"), market_step)
            elif ftype == "PRICE_FILTER":
                tick_size = _to_float(f.get("tickSize"), tick_size)
            elif ftype == "MIN_NOTIONAL":
                # Futures'ta alan adı 'notional' (spot'taki 'minNotional' değil).
                min_notional = _to_float(
                    f.get("notional", f.get("minNotional")), min_notional
                )

    # MARKET emir adımı varsa onu tercih et (MARKET emir filtresi bağlayıcı).
    effective_step = market_step if market_step > 0 else step_size

    return SymbolFilters(
        symbol=symbol.upper(),
        step_size=effective_step,
        tick_size=tick_size,
        min_qty=min_qty,
        min_notional=min_notional,
    )
