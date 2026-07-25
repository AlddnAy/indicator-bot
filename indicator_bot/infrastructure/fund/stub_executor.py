"""
Geri uyumluluk — eski import yolu.

Yeni kod: from indicator_bot.infrastructure.fund.executor import BreakoutFundExecutor
"""

from indicator_bot.infrastructure.fund.executor import (  # noqa: F401
    BreakoutFundExecutor,
    FundStubOrderExecutor,
)
