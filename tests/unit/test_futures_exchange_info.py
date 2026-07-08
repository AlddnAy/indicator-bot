"""
parse_futures_filters için testler — futures filtre adları spot'tan farklı.
"""

from __future__ import annotations

from indicator_bot.infrastructure.binance_futures.exchange_info import (
    parse_futures_filters,
)


def test_parses_market_lot_size_and_notional():
    """MARKET_LOT_SIZE adımı tercih edilir; MIN_NOTIONAL.notional okunur."""
    sym_obj = {
        "symbol": "BTCUSDT",
        "filters": [
            {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
            {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
            {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.002"},
            {"filterType": "MIN_NOTIONAL", "notional": "5"},
        ],
    }
    f = parse_futures_filters("BTCUSDT", sym_obj)
    assert f.tick_size == 0.10
    assert f.step_size == 0.002      # MARKET_LOT_SIZE öncelikli
    assert f.min_qty == 0.001
    assert f.min_notional == 5.0


def test_falls_back_to_lot_size_when_no_market_lot():
    """MARKET_LOT_SIZE yoksa LOT_SIZE adımı kullanılır."""
    sym_obj = {
        "symbol": "ETHUSDT",
        "filters": [
            {"filterType": "LOT_SIZE", "stepSize": "0.01", "minQty": "0.01"},
            {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
        ],
    }
    f = parse_futures_filters("ETHUSDT", sym_obj)
    assert f.step_size == 0.01


def test_missing_filters_use_fallbacks():
    """Filtre yoksa güvenli fallback'ler (yuvarlama atlanır, min_notional 5)."""
    f = parse_futures_filters("XYZUSDT", {"symbol": "XYZUSDT", "filters": []})
    assert f.step_size == 0.0
    assert f.tick_size == 0.0
    assert f.min_notional == 5.0
