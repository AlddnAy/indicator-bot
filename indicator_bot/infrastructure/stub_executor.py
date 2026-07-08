"""
Canlı emir kapalıyken OrderExecutionPort için yedek implementasyon.
"""

from __future__ import annotations

from indicator_bot.application.ports import OrderExecutionResult
from indicator_bot.domain.signal import Signal


class StubOrderExecutor:
    def place_market_order(self, signal: Signal) -> OrderExecutionResult:
        _ = signal
        return OrderExecutionResult(
            ok=False, error="Canlı broker executor devre dışı"
        )
