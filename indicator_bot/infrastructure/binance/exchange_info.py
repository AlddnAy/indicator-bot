"""
Binance exchangeInfo cache — sembol başına filtre değerlerini önbellekler.

Neden gerekli?
    Binance her sembol için kendi minimumlarını ve adım büyüklüklerini saklar:
        - LOT_SIZE.stepSize     → miktar adımı (ör. BTCUSDT: 0.00001)
        - PRICE_FILTER.tickSize → fiyat adımı (ör. BTCUSDT: 0.01)
        - NOTIONAL / MIN_NOTIONAL.minNotional → minimum işlem tutarı (USDT vb.)
        - LOT_SIZE.minQty       → minimum miktar
    Bunları her emir öncesi çağırırsak ağ gecikmesi + rate-limit baskısı olur.
    Bu yüzden:
        - İlk istek anında çekilir (lazy),
        - Bellekte tutulur,
        - TTL (varsayılan 5 dk) ile bayatlayınca yenilenir.

Thread güvenliği:
    Webhook + Telegram komut polleri farklı thread'lerden okuma/yazma yapabilir,
    bu yüzden cache'i threading.Lock ile koruyoruz.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from indicator_bot.application.settings import Settings

logger = logging.getLogger(__name__)

# Public uç; imzasız.
_PATH = "/api/v3/exchangeInfo"

# Yedek değerler — Binance'e erişilemediğinde / bilinmeyen sembolde kullanılır.
# Tutucu (kabaca makul) değerler; gerçek borsa reddederse zaten hata logla.
_FALLBACK_MIN_NOTIONAL_USDT = 10.0
_FALLBACK_STEP = 0.0  # quantize'a 0 verince yuvarlama uygulanmaz
_FALLBACK_TICK = 0.0


@dataclass(frozen=True)
class SymbolFilters:
    """
    Bir sembol için Binance'in dayattığı temel filtreler.

    step_size = 0 ise yuvarlama uygulanmaz (bilinmiyor); min_notional = 0
    olduğunda da kontrol atlanır.
    """

    symbol: str
    step_size: float       # LOT_SIZE.stepSize — quantity adımı
    tick_size: float       # PRICE_FILTER.tickSize — fiyat adımı
    min_qty: float         # LOT_SIZE.minQty — minimum miktar
    min_notional: float    # NOTIONAL.minNotional — minimum işlem tutarı (quote cinsi)


class ExchangeInfoCache:
    """
    Sembol bazında SymbolFilters önbelleği. Tek instance app boyunca paylaşılır.

    Kullanım:
        cache = ExchangeInfoCache(settings)
        f = cache.get("BTCUSDT")  # SymbolFilters
        if f is not None:
            qty = quantize_down_to_step(qty, f.step_size)
    """

    def __init__(self, settings: Settings, ttl_seconds: int = 300) -> None:
        self._settings = settings
        # TTL: 5 dk varsayılan. exchangeInfo nadiren değişir; ama tamamen statik de değil.
        self._ttl = ttl_seconds
        # Cache yapısı: { "BTCUSDT": (SymbolFilters, fetched_at_monotonic_seconds) }
        self._cache: dict[str, tuple[SymbolFilters, float]] = {}
        # Çok thread'li webhook + telegram poller için kilit.
        self._lock = threading.Lock()

    # ─────────────────────────────────────────────────────────────────────────
    # Dış arayüz
    # ─────────────────────────────────────────────────────────────────────────
    def get(self, symbol: str) -> SymbolFilters | None:
        """
        Sembolün filtrelerini ver. Cache'te yoksa veya bayatsa Binance'ten çek.
        Hata olursa None döner — çağıran kod None'a karşı gracefully davranmalı
        (eski sabit davranışa düşmek vb.).
        """
        symbol = symbol.strip().upper()
        now = time.monotonic()

        # Hızlı yol: cache hit + taze.
        with self._lock:
            cached = self._cache.get(symbol)
            if cached is not None:
                filt, fetched_at = cached
                if (now - fetched_at) < self._ttl:
                    return filt

        # Cache miss / bayat → ağa git (lock dışında).
        fresh = self._fetch_one(symbol)
        if fresh is None:
            return None

        # Sonucu cache'e yaz.
        with self._lock:
            self._cache[symbol] = (fresh, time.monotonic())
        return fresh

    # ─────────────────────────────────────────────────────────────────────────
    # İç implementasyon
    # ─────────────────────────────────────────────────────────────────────────
    def _fetch_one(self, symbol: str) -> SymbolFilters | None:
        """Binance'ten tek sembolün exchangeInfo'sunu çek + filtrelere parse et."""
        base = self._settings.binance_base_url.rstrip("/")
        # symbols=["BTCUSDT"] formu — tek sembol için bant genişliği tasarrufu.
        # Binance bunu hem ?symbol=... hem ?symbols=["..."] olarak kabul ediyor.
        q = urllib.parse.urlencode({"symbol": symbol})
        url = f"{base}{_PATH}?{q}"

        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # Geçersiz sembol → 400 verir. Logla, None dön.
            try:
                body = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                body = ""
            logger.warning(
                "exchangeInfo HTTP %s symbol=%s detay=%s",
                exc.code,
                symbol,
                body or exc.reason,
            )
            return None
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            logger.warning("exchangeInfo hata symbol=%s err=%s", symbol, exc)
            return None

        # Yanıt yapısı:
        # { "symbols": [ { "symbol":"BTCUSDT", "filters":[ {filterType,...}, ... ] } ] }
        if not isinstance(payload, dict):
            return None
        syms = payload.get("symbols")
        if not isinstance(syms, list) or not syms:
            return None

        # symbol parametre verdiğimiz için tek eleman dönmeli; defansif al.
        sym_obj = syms[0]
        if not isinstance(sym_obj, dict):
            return None

        return _parse_filters(symbol, sym_obj)


# ─────────────────────────────────────────────────────────────────────────────
# Parse yardımcısı (modül seviyesi — test'i kolay olsun diye dışarıda)
# ─────────────────────────────────────────────────────────────────────────────
def _parse_filters(symbol: str, sym_obj: dict) -> SymbolFilters:
    """
    Binance symbol objesinden ihtiyaç duyduğumuz 4 alanı çıkar.

    Eksik / parse edilemeyen değerler fallback'lere düşer:
        - step_size, tick_size: 0.0 → yuvarlama uygulanmaz
        - min_qty: 0.0          → kontrol atlanır
        - min_notional: 10.0    → makul USDT default'u
    """
    step_size = _FALLBACK_STEP
    tick_size = _FALLBACK_TICK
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
            elif ftype == "PRICE_FILTER":
                tick_size = _to_float(f.get("tickSize"), tick_size)
            elif ftype in ("NOTIONAL", "MIN_NOTIONAL"):
                # Yeni "NOTIONAL" daha yeni sembollerde; eski "MIN_NOTIONAL" geçişte.
                # İkisi de minNotional alanını içerir.
                min_notional = _to_float(f.get("minNotional"), min_notional)

    return SymbolFilters(
        symbol=symbol.upper(),
        step_size=step_size,
        tick_size=tick_size,
        min_qty=min_qty,
        min_notional=min_notional,
    )


def _to_float(raw: object, default: float) -> float:
    """str veya float'tan güvenli float; başarısızsa default."""
    if raw is None:
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default
