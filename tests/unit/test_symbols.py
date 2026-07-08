"""
binance/symbols.py testleri — TV→Binance dönüşüm ve quote/base ayrımı.
"""

from __future__ import annotations

from indicator_bot.application.settings import Settings
from indicator_bot.infrastructure.binance.symbols import (
    pair_quote_and_base,
    tradingview_to_binance_symbol,
)


def _settings(symbol_map=None) -> Settings:
    """Test fixture: minimum bir Settings nesnesi (default'larla)."""
    return Settings(symbol_map=symbol_map or {})


# ─────────────────────────────────────────────────────────────────────────────
# tradingview_to_binance_symbol
# ─────────────────────────────────────────────────────────────────────────────
class TestTradingViewToBinance:
    def test_identity_passthrough(self):
        """Sembol zaten Binance formatındaysa olduğu gibi (büyük harfle) döner."""
        assert tradingview_to_binance_symbol("BTCUSDT", _settings()) == "BTCUSDT"

    def test_lowercase_to_upper(self):
        assert tradingview_to_binance_symbol("btcusdt", _settings()) == "BTCUSDT"

    def test_whitespace_stripped(self):
        assert tradingview_to_binance_symbol("  btcusdt  ", _settings()) == "BTCUSDT"

    def test_symbol_map_override(self):
        """symbol_map ile takma ad → gerçek sembol."""
        s = _settings(symbol_map={"XBTUSDT": "BTCUSDT"})
        assert tradingview_to_binance_symbol("XBTUSDT", s) == "BTCUSDT"

    def test_symbol_map_key_lookup_uppercase(self):
        """Anahtar büyük harfle kullanılır — küçük harfli girdi de override'ı tetikler."""
        s = _settings(symbol_map={"XBTUSDT": "BTCUSDT"})
        assert tradingview_to_binance_symbol("xbtusdt", s) == "BTCUSDT"

    def test_no_match_returns_input(self):
        """Map'te yoksa girdi olduğu gibi döner."""
        s = _settings(symbol_map={"XBTUSDT": "BTCUSDT"})
        assert tradingview_to_binance_symbol("ETHUSDT", s) == "ETHUSDT"


# ─────────────────────────────────────────────────────────────────────────────
# pair_quote_and_base
# ─────────────────────────────────────────────────────────────────────────────
class TestPairQuoteAndBase:
    def test_btcusdt_split(self):
        assert pair_quote_and_base("BTCUSDT") == ("USDT", "BTC")

    def test_ethusdt_split(self):
        assert pair_quote_and_base("ETHUSDT") == ("USDT", "ETH")

    def test_btcusdc_split(self):
        assert pair_quote_and_base("BTCUSDC") == ("USDC", "BTC")

    def test_btcfdusd_split(self):
        assert pair_quote_and_base("BTCFDUSD") == ("FDUSD", "BTC")

    def test_ethbtc_split(self):
        """ETHBTC → quote BTC, base ETH."""
        assert pair_quote_and_base("ETHBTC") == ("BTC", "ETH")

    def test_bnbeth_split(self):
        assert pair_quote_and_base("BNBETH") == ("ETH", "BNB")

    def test_lowercase_normalized(self):
        assert pair_quote_and_base("btcusdt") == ("USDT", "BTC")

    def test_whitespace_stripped(self):
        assert pair_quote_and_base("  BTCUSDT  ") == ("USDT", "BTC")

    def test_unknown_quote_default_usdt(self):
        """Bilinen quote'ların hiçbiriyle bitmiyorsa fallback ('USDT', input)."""
        # XYZ — bilinmiyor; quote='USDT' fallback, base = input.
        q, b = pair_quote_and_base("XYZ")
        assert q == "USDT"
        assert b == "XYZ"
