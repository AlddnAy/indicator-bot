"""
binance/exchange_info.py testleri.

İki bölüm:
    1. _parse_filters — saf JSON parse; HTTP gerekmez.
    2. ExchangeInfoCache — TTL ve thread-safe davranış (fetch'i mock'layarak).
"""

from __future__ import annotations

import time

import pytest

from indicator_bot.application.settings import Settings
from indicator_bot.infrastructure.binance.exchange_info import (
    ExchangeInfoCache,
    SymbolFilters,
    _parse_filters,
)


# ─────────────────────────────────────────────────────────────────────────────
# _parse_filters — Binance JSON yanıtından SymbolFilters'a
# ─────────────────────────────────────────────────────────────────────────────
class TestParseFilters:
    def test_full_filter_set(self):
        """LOT_SIZE + PRICE_FILTER + NOTIONAL üçlüsünü doğru parse et."""
        fake = {
            "symbol": "BTCUSDT",
            "filters": [
                {"filterType": "LOT_SIZE", "stepSize": "0.00001", "minQty": "0.00001"},
                {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                {"filterType": "NOTIONAL", "minNotional": "10"},
            ],
        }
        f = _parse_filters("BTCUSDT", fake)
        assert f == SymbolFilters(
            symbol="BTCUSDT",
            step_size=0.00001,
            tick_size=0.01,
            min_qty=0.00001,
            min_notional=10.0,
        )

    def test_legacy_min_notional_filter(self):
        """Eski 'MIN_NOTIONAL' filter tipini de tanımalı (geçişte olan semboller)."""
        fake = {
            "symbol": "BTCUSDT",
            "filters": [
                {"filterType": "MIN_NOTIONAL", "minNotional": "5"},
            ],
        }
        f = _parse_filters("BTCUSDT", fake)
        assert f.min_notional == 5.0

    def test_missing_filters_use_fallback(self):
        """Hiç filtre yoksa: step=0, tick=0, min_notional=10 (fallback)."""
        f = _parse_filters("BTCUSDT", {"symbol": "BTCUSDT", "filters": []})
        assert f.step_size == 0.0
        assert f.tick_size == 0.0
        assert f.min_qty == 0.0
        assert f.min_notional == 10.0  # _FALLBACK_MIN_NOTIONAL_USDT

    def test_partial_lot_size_only(self):
        """Sadece LOT_SIZE varsa diğerleri fallback."""
        fake = {
            "symbol": "BTCUSDT",
            "filters": [
                {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
            ],
        }
        f = _parse_filters("BTCUSDT", fake)
        assert f.step_size == 0.001
        assert f.min_qty == 0.001
        assert f.tick_size == 0.0
        assert f.min_notional == 10.0

    def test_invalid_filter_values_skipped(self):
        """Bozuk değerler fallback'e düşer; fonksiyon exception fırlatmamalı."""
        fake = {
            "symbol": "BTCUSDT",
            "filters": [
                {"filterType": "LOT_SIZE", "stepSize": "abc", "minQty": None},
                {"filterType": "PRICE_FILTER", "tickSize": ""},
                {"filterType": "NOTIONAL"},  # minNotional yok
            ],
        }
        f = _parse_filters("BTCUSDT", fake)
        # tüm değerler default'a düşmeli.
        assert f.step_size == 0.0
        assert f.min_qty == 0.0
        assert f.tick_size == 0.0
        assert f.min_notional == 10.0

    def test_filter_type_case_insensitive(self):
        """'lot_size' lowercase da kabul edilmeli (parser üst harfe çeviriyor)."""
        fake = {
            "symbol": "BTCUSDT",
            "filters": [{"filterType": "lot_size", "stepSize": "0.001"}],
        }
        f = _parse_filters("BTCUSDT", fake)
        assert f.step_size == 0.001

    def test_symbol_uppercased(self):
        """Sembol parse sonunda büyük harfe çevriliyor."""
        f = _parse_filters("btcusdt", {"symbol": "btcusdt", "filters": []})
        assert f.symbol == "BTCUSDT"


# ─────────────────────────────────────────────────────────────────────────────
# ExchangeInfoCache — TTL davranışı (HTTP'yi monkeypatch ile mock'la)
# ─────────────────────────────────────────────────────────────────────────────
def _make_cache(ttl=1) -> ExchangeInfoCache:
    """Test için: kısa TTL ile cache; Settings boş yeter."""
    return ExchangeInfoCache(Settings(), ttl_seconds=ttl)


def _stub_fetch(monkeypatch, cache, returns: SymbolFilters | None, call_counter: list[int]):
    """
    `_fetch_one`'ı sabit yanıt veren bir mock ile değiştir.
    Çağrı sayısını call_counter[0] üzerinden takip ederiz.
    """
    def fake_fetch(self, symbol):
        call_counter[0] += 1
        return returns
    monkeypatch.setattr(ExchangeInfoCache, "_fetch_one", fake_fetch)


class TestExchangeInfoCacheBehavior:
    def test_cache_hit_within_ttl_does_not_refetch(self, monkeypatch):
        """İki ardışık get() → tek fetch çağrısı."""
        cache = _make_cache(ttl=10)
        calls = [0]
        sample = SymbolFilters("BTCUSDT", 0.001, 0.01, 0.001, 10.0)
        _stub_fetch(monkeypatch, cache, sample, calls)

        r1 = cache.get("BTCUSDT")
        r2 = cache.get("BTCUSDT")
        assert r1 == r2 == sample
        assert calls[0] == 1, "Cache hit'te tekrar fetch yapılmamalı"

    def test_cache_miss_refetches_after_ttl(self, monkeypatch):
        """TTL geçince yeniden fetch."""
        cache = _make_cache(ttl=0.05)  # 50 ms — testte hızlı
        calls = [0]
        sample = SymbolFilters("BTCUSDT", 0.001, 0.01, 0.001, 10.0)
        _stub_fetch(monkeypatch, cache, sample, calls)

        cache.get("BTCUSDT")
        time.sleep(0.1)  # TTL kesin geçsin
        cache.get("BTCUSDT")
        assert calls[0] == 2, "TTL sonrası yeniden fetch beklenir"

    def test_different_symbols_cached_independently(self, monkeypatch):
        """BTC ve ETH ayrı ayrı cache'lenir; biri diğerinin TTL'inden etkilenmez."""
        cache = _make_cache(ttl=10)
        calls = [0]
        sample = SymbolFilters("X", 0.001, 0.01, 0.001, 10.0)
        _stub_fetch(monkeypatch, cache, sample, calls)

        cache.get("BTCUSDT")
        cache.get("ETHUSDT")
        cache.get("BTCUSDT")  # cache hit
        cache.get("ETHUSDT")  # cache hit
        assert calls[0] == 2

    def test_fetch_failure_returns_none(self, monkeypatch):
        """_fetch_one None dönerse cache.get() de None döner."""
        cache = _make_cache(ttl=10)
        calls = [0]
        _stub_fetch(monkeypatch, cache, None, calls)

        assert cache.get("BADSYM") is None
        # Hiç None cache'lenmediği için tekrar denemede yine fetch yapılır.
        assert cache.get("BADSYM") is None
        assert calls[0] == 2

    def test_symbol_normalization_in_get(self):
        """'btcusdt' küçük harfle gelse de cache anahtarı BTCUSDT olarak normalize edilir."""
        cache = _make_cache(ttl=10)
        # cache'i elle dolduralım (fetch'siz)
        sample = SymbolFilters("BTCUSDT", 0.001, 0.01, 0.001, 10.0)
        cache._cache["BTCUSDT"] = (sample, time.monotonic())
        assert cache.get("btcusdt") == sample


def test_fetch_one_picks_correct_symbol_when_all_returned(monkeypatch):
    """Futures exchangeInfo 'symbol' paramını yok sayıp TÜM sembolleri döndürse bile
    doğru sembolün filtreleri seçilmeli (syms[0] YANLIŞ sembol olabilir)."""
    from indicator_bot.infrastructure.binance_futures import exchange_info as ei
    from indicator_bot.application.settings import Settings
    payload={"symbols":[
        {"symbol":"AAAUSDT","filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"},
                                        {"filterType":"LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]},
        {"symbol":"DOGEUSDT","filters":[{"filterType":"PRICE_FILTER","tickSize":"0.00001"},
                                         {"filterType":"LOT_SIZE","stepSize":"1","minQty":"1"},
                                         {"filterType":"MIN_NOTIONAL","notional":"5"}]},
    ]}
    monkeypatch.setattr(ei,"public_get",lambda s,p,params=None,*,timeout=10:(200,payload))
    cache=ei.FuturesExchangeInfoCache(Settings())
    f=cache._fetch_one("DOGEUSDT")
    assert f.tick_size==0.00001, "AAAUSDT'nin 0.1 tick'i DEĞİL, DOGE'nin 0.00001'i seçilmeli"
    assert f.step_size==1.0
    assert f.min_notional==5.0
