"""Pozisyon tarama ticker listesi."""

from indicator_bot.infrastructure.fund.tpsl_ui import _position_scan_tickers


def test_position_scan_includes_new_pool_coins():
    tickers = _position_scan_tickers()
    for coin in ("FIL", "CRV", "HBAR", "ADA", "NEAR"):
        assert coin in tickers
