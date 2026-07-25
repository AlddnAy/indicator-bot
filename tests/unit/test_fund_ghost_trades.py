"""Fund ghost trade detection and cleanup."""

from indicator_bot.infrastructure.persistence.position_repo import (
    SqlitePositionRepository,
    _is_fund_ghost_close_row,
    _valid_fund_live_entry,
)
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory


def test_ghost_breakout_live_sync_closed():
    row = {
        "broker": "fund",
        "strategy": "breakout_live_sync",
        "symbol_binance": "ADAUSDT",
        "entry_price": 605.23,
        "executed_qty": 1,
        "pnl_quote": 605.07,
    }
    assert _is_fund_ghost_close_row(row) is True


def test_ghost_absurd_entry_altcoin():
    row = {
        "broker": "fund",
        "strategy": None,
        "symbol_binance": "CRVUSDT",
        "entry_price": 546.49,
        "executed_qty": 1,
        "pnl_quote": 546.29,
    }
    assert _is_fund_ghost_close_row(row) is True


def test_valid_fund_entry_rejects_size_as_price():
    assert _valid_fund_live_entry("ADAUSDT", 605.0) is False
    assert _valid_fund_live_entry("ADAUSDT", 0.72) is True
    assert _valid_fund_live_entry("BTCUSDT", 95000.0) is True


def test_cleanup_deletes_ghost_and_superseded(tmp_path):
    db_path = tmp_path / "t.db"
    factory = DbConnectionFactory(str(db_path))
    repo = SqlitePositionRepository(factory)
    conn = factory.get()

    conn.execute(
        """
        INSERT INTO signals (received_at, symbol_tv, side, accepted, mode, broker)
        VALUES ('2026-07-25T10:00:00+00:00', 'ADAUSDT', 'SHORT', 1, 'fund', 'fund')
        """
    )
    sig_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        """
        INSERT INTO positions (
            signal_id, opened_at, symbol_binance, side, broker, strategy,
            entry_price, executed_qty, status, closed_at, close_price,
            close_reason, pnl_quote
        ) VALUES (?, '2026-07-25T10:00:00+00:00', 'ADAUSDT', 'SHORT', 'fund',
                  'breakout_live_sync', 605, 1, 'CLOSED_SL', '2026-07-25T11:00:00+00:00',
                  0.16, 'SL', 605)
        """,
        (sig_id,),
    )
    conn.execute(
        """
        INSERT INTO positions (
            signal_id, opened_at, symbol_binance, side, broker,
            entry_price, executed_qty, status
        ) VALUES (?, '2026-07-25T12:00:00+00:00', 'FILUSDT', 'SHORT', 'fund',
                  0.72, 100, 'OPEN')
        """,
        (sig_id,),
    )
    conn.execute(
        """
        INSERT INTO positions (
            signal_id, opened_at, symbol_binance, side, broker,
            entry_price, executed_qty, status, closed_at, close_price,
            close_reason, pnl_quote
        ) VALUES (?, '2026-07-25T12:35:00+00:00', 'FILUSDT', 'SHORT', 'fund',
                  0.72, 100, 'CLOSED_SL', '2026-07-25T13:16:00+00:00',
                  0.718, 'SL', -4.73)
        """,
        (sig_id,),
    )
    conn.commit()

    result = repo.cleanup_fund_ghost_closes()
    assert result["deleted_count"] >= 2
    closed = repo.list_closed(broker="fund", limit=50)
    symbols = {t["symbol"] for t in closed}
    assert "ADAUSDT" not in symbols
    assert "FILUSDT" not in symbols
