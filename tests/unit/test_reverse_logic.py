"""
Reverse + skip mantığı — use case düzeyinde:
  - skipped sonucu → pozisyon kaydedilmez
  - reversed_from → eski sembol pozisyonları kapatılır
"""
from indicator_bot.application.ports import OrderExecutionResult
from indicator_bot.application.settings import Settings
from indicator_bot.application.use_cases.process_incoming_signal import (
    ProcessIncomingSignalUseCase, _format_trade_open_message,
)
from indicator_bot.domain.signal import parse_signal_from_webhook_dict
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory
from indicator_bot.infrastructure.persistence.position_repo import SqlitePositionRepository
from indicator_bot.infrastructure.persistence.signal_repo import SqliteSignalRepository


class _Audit:
    def record_received(self, **kw): pass


class _Executor:
    """Sabit result döndüren sahte executor."""
    def __init__(self, result): self._r = result
    def place_market_order(self, signal): return self._r


def _db():
    f = DbConnectionFactory(":memory:"); f.get()
    return f, SqliteSignalRepository(f), SqlitePositionRepository(f)


def test_close_open_by_symbol():
    """close_open_by_symbol bir sembolün tüm açıklarını kapatır (broker filtresi yok)."""
    f, sig_repo, pos_repo = _db()
    sid = sig_repo.save_received(received_at_iso="2026-06-26T00:00:00+00:00",
        signal=parse_signal_from_webhook_dict({"islem":"SHORT","sembol":"BNBUSDT","stop_yuzde":1}),
        raw_payload=None, accepted=True, rejection_reason=None, mode="live")
    for _ in range(2):  # aynı sembolde 2 açık (eski kirli durum)
        pos_repo.save_opened(signal_id=sid, opened_at_iso="2026-06-26T00:00:00+00:00",
            symbol_binance="BNBUSDT", side="SHORT", timeframe=None, strategy=None,
            entry_order_id=1, entry_price=100, executed_qty=1, stop_price=101,
            tp_price=99, tp_order_id=1, sl_order_id=2)
    assert len(pos_repo.list_open()) == 2
    n = pos_repo.close_open_by_symbol("BNBUSDT", closed_at_iso="2026-06-26T01:00:00+00:00", close_reason="REVERSED")
    assert n == 2
    assert pos_repo.list_open() == []


def test_close_open_by_symbol_broker_scoped():
    """Faz 32: broker filtresi yalnızca o broker'ın satırlarını kapatır."""
    f, sig_repo, pos_repo = _db()
    sid = sig_repo.save_received(received_at_iso="2026-06-26T00:00:00+00:00",
        signal=parse_signal_from_webhook_dict({"islem":"SHORT","sembol":"BNBUSDT","stop_yuzde":1}),
        raw_payload=None, accepted=True, rejection_reason=None, mode="live")
    pos_repo.save_opened(signal_id=sid, opened_at_iso="2026-06-26T00:00:00+00:00",
        symbol_binance="BNBUSDT", side="SHORT", timeframe=None, strategy=None,
        entry_order_id=1, entry_price=100, executed_qty=1, stop_price=101,
        tp_price=99, tp_order_id=1, sl_order_id=2, broker="binance")
    pos_repo.save_opened(signal_id=sid, opened_at_iso="2026-06-26T00:00:00+00:00",
        symbol_binance="BNBUSDT", side="SHORT", timeframe=None, strategy=None,
        entry_order_id=2, entry_price=100, executed_qty=1, stop_price=101,
        tp_price=99, tp_order_id=3, sl_order_id=4, broker="fund")
    assert len(pos_repo.list_open()) == 2
    n = pos_repo.close_open_by_symbol(
        "BNBUSDT", closed_at_iso="2026-06-26T01:00:00+00:00",
        close_reason="REVERSED", broker="binance",
    )
    assert n == 1
    remaining = pos_repo.list_open()
    assert len(remaining) == 1
    assert remaining[0].broker == "fund"


def test_get_active_by_id():
    f, sig_repo, pos_repo = _db()
    sid = sig_repo.save_received(received_at_iso="2026-06-26T00:00:00+00:00",
        signal=parse_signal_from_webhook_dict({"islem":"LONG","sembol":"BTCUSDT","stop_yuzde":1}),
        raw_payload=None, accepted=True, rejection_reason=None, mode="live")
    pid = pos_repo.save_opened(signal_id=sid, opened_at_iso="2026-06-26T00:00:00+00:00",
        symbol_binance="BTCUSDT", side="LONG", timeframe=None, strategy=None,
        entry_order_id=1, entry_price=100, executed_qty=0.01, stop_price=99,
        tp_price=102, tp_order_id=1, sl_order_id=2)
    row = pos_repo.get_active_by_id(pid)
    assert row is not None and row.symbol_binance == "BTCUSDT"
    pos_repo.close(pid, closed_at_iso="2026-06-26T01:00:00+00:00",
                   close_price=101, close_reason="MANUAL", pnl_quote=0.01, pnl_r=0.5)
    assert pos_repo.get_active_by_id(pid) is None


def test_skipped_does_not_save_position():
    """skipped sonucu → pozisyon kaydedilmez."""
    f, sig_repo, pos_repo = _db()
    uc = ProcessIncomingSignalUseCase(
        settings=Settings(enable_binance=True), audit=_Audit(),
        order_executor=_Executor(OrderExecutionResult(ok=True, skipped=True,
            symbol_binance="BNBUSDT", error="zaten SHORT açık")),
        signal_repo=sig_repo, position_repo=pos_repo)
    body, st = uc.execute({"islem":"SHORT","sembol":"BNBUSDT","stop_yuzde":1,"risk_yuzde":10})
    assert st == 200
    assert pos_repo.list_open() == []  # pozisyon kaydedilmedi


def test_skipped_message():
    sig = parse_signal_from_webhook_dict({"islem":"SHORT","sembol":"BNBUSDT","stop_yuzde":1})
    r = OrderExecutionResult(ok=True, skipped=True, symbol_binance="BNBUSDT", error="zaten SHORT açık")
    assert "ℹ️" in _format_trade_open_message(sig, r)


def test_reversed_message():
    sig = parse_signal_from_webhook_dict({"islem":"LONG","sembol":"BNBUSDT","stop_yuzde":1})
    r = OrderExecutionResult(ok=True, symbol_binance="BNBUSDT", reversed_from="SHORT",
                             entry_price=100, stop_price=99, tp_price=102)
    msg = _format_trade_open_message(sig, r)
    assert "🔄" in msg and "SHORT kapatıldı" in msg and "LONG açıldı" in msg
