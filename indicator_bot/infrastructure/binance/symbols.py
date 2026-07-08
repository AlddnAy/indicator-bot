"""Global Binance — sembol dönüşümleri ve quote/base ayrımı."""

from __future__ import annotations

from indicator_bot.application.settings import Settings


def tradingview_to_binance_symbol(tv: str, settings: Settings) -> str:
    """TV sembolünü Binance sembolüne çevirir (alt çizgisiz, büyük harf)."""
    key = tv.strip().upper()
    return settings.symbol_map.get(key, key)


def pair_quote_and_base(symbol: str) -> tuple[str, str]:
    """BTCUSDT -> (quote, base) = ("USDT", "BTC"). Sondan eşler."""
    u = symbol.strip().upper()
    for quote in ("USDT", "USDC", "FDUSD", "BUSD", "TUSD", "BTC", "ETH", "BNB"):
        if u.endswith(quote) and len(u) > len(quote):
            return quote, u[: -len(quote)]
    return "USDT", u
