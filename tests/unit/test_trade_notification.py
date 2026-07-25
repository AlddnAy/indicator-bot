"""
İşlem açılış bildirimi (Telegram mesaj formatı) testleri.
_format_trade_open_message + use case'in trade_notifier'ı çağırması.
"""

from __future__ import annotations

from indicator_bot.application.ports import OrderExecutionResult
from indicator_bot.application.settings import Settings
from indicator_bot.application.use_cases.process_incoming_signal import (
    ProcessIncomingSignalUseCase,
    _format_trade_open_message,
)
from indicator_bot.domain.signal import parse_signal_from_webhook_dict
from indicator_bot.infrastructure.stub_executor import StubOrderExecutor


def _sig():
    return parse_signal_from_webhook_dict(
        {"islem": "LONG", "sembol": "BTCUSDT", "stop_loss": 62400,
         "take_profit": 63500, "risk_yuzde": 0.5}
    )


class TestOpenMessage:
    def test_success_has_levels(self):
        r = OrderExecutionResult(
            ok=True, order=1, volume=0.0001, symbol_binance="BTCUSDT",
            entry_price=62800, stop_price=62400, tp_price=63500,
        )
        msg = _format_trade_open_message(_sig(), r)
        assert "🟢 [BINANCE] LONG BTCUSDT açıldı" in msg
        assert "Stop 62400" in msg and "TP 63500" in msg

    def test_protection_warning_shown(self):
        """STOP kurulamazsa kullanıcı kesinlikle görmeli (kritik)."""
        r = OrderExecutionResult(
            ok=True, order=1, volume=0.0001, symbol_binance="BTCUSDT",
            entry_price=62800, stop_price=62400, sl_error="min notional altında",
        )
        msg = _format_trade_open_message(_sig(), r)
        assert "⚠️ STOP kurulamadı" in msg

    def test_failure_message(self):
        r = OrderExecutionResult(ok=False, error="Yetersiz bakiye")
        msg = _format_trade_open_message(_sig(), r)
        assert msg.startswith("❌") and "Yetersiz bakiye" in msg


class _FakeAudit:
    def record_received(self, **kw):
        pass


class TestNotifierCalled:
    def test_dry_run_does_not_notify(self):
        """Dry-run'da emir yok → açılış bildirimi de yok."""
        sent = []
        uc = ProcessIncomingSignalUseCase(
            settings=Settings(enable_binance=False),
            audit=_FakeAudit(),
            order_executor=StubOrderExecutor(),
            trade_notifier=lambda t: sent.append(t),
        )
        uc.execute({"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01})
        assert sent == []  # canlı emir akışına girmedi
