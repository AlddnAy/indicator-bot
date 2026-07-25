"""
Broker kimlikleri — çoklu-broker mimarisi (Faz 31).

Her işlem ve sinyal kaydı hangi broker üzerinden gittiğini taşır.
İleride Binance + Fon (Breakout Terminal) aynı webhook'tan paralel çalışabilir.
"""

from __future__ import annotations

# Desteklenen broker sabitleri (DB ve panelde string olarak saklanır).
BROKER_BINANCE = "binance"
BROKER_FUND = "fund"

ALL_BROKERS = (BROKER_BINANCE, BROKER_FUND)
