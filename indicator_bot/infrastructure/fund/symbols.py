"""
Breakout / Kraken Futures sembol eşlemesi.

TradingView / Binance: BTCUSDT
Kraken linear perp:    PF_XBTUSD  (XBT = BTC)
Kraken inverse perp:   PI_XBTUSD

Breakout Terminal Kraken Futures altyapısı kullandığı için PF_* tercih edilir.
"""

from __future__ import annotations

# Binance USDT-M → Kraken PF (linear perpetual) tahmini eşleme.
# Canlıda instruments listesi ile doğrulanmalı.
_BINANCE_TO_PF: dict[str, str] = {
    "BTCUSDT": "PF_XBTUSD",
    "XBTUSDT": "PF_XBTUSD",
    "ETHUSDT": "PF_ETHUSD",
    "XRPUSDT": "PF_XRPUSD",
    "SOLUSDT": "PF_SOLUSD",
    "BNBUSDT": "PF_BNBUSD",
    "DOGEUSDT": "PF_DOGEUSD",
    "ADAUSDT": "PF_ADAUSD",
    "AVAXUSDT": "PF_AVAXUSD",
    "LINKUSDT": "PF_LINKUSD",
    "LTCUSDT": "PF_LTCUSD",
    "DOTUSDT": "PF_DOTUSD",
    "MATICUSDT": "PF_MATICUSD",
    "ATOMUSDT": "PF_ATOMUSD",
    "NEARUSDT": "PF_NEARUSD",
    "UNIUSDT": "PF_UNIUSD",
    "AAVEUSDT": "PF_AAVEUSD",
    "INJUSDT": "PF_INJUSD",
    "FARTCOINUSDT": "PF_FARTCOINUSD",
}


def to_breakout_symbol(symbol: str) -> str:
    """
    Binance veya ham sembolü Breakout/Kraken Futures sembolüne çevir.

    Zaten PF_/PI_/FF_ ile başlıyorsa olduğu gibi bırak.
    """
    s = (symbol or "").strip().upper().replace(".P", "").replace(":", "")
    if not s:
        return s
    if s.startswith(("PF_", "PI_", "FF_", "FI_")):
        return s
    mapped = _BINANCE_TO_PF.get(s)
    if mapped:
        return mapped
    # Son çare: BTCUSDT → PF_BTCUSD (XBT özel durumu yukarıda)
    if s.endswith("USDT") and len(s) > 4:
        base = s[:-4]
        if base == "BTC":
            base = "XBT"
        return f"PF_{base}USD"
    return s
