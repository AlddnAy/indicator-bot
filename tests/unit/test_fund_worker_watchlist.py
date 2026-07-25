"""Fund worker watchlist + DB sync tests."""

from datetime import datetime, timezone
from pathlib import Path

from indicator_bot.infrastructure.fund.worker_watchlist import (
    add_watch_item,
    clear_expires,
    is_expired,
    load_watchlist,
    save_watchlist,
    split_expired,
)
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory
from indicator_bot.infrastructure.persistence.position_repo import SqlitePositionRepository


def _repo(tmp_path):
    db = tmp_path / "t.db"
    factory = DbConnectionFactory(str(db))
    return SqlitePositionRepository(factory), factory


def test_add_and_split_expired(tmp_path: Path):
    path = tmp_path / "watch.json"
    items = add_watch_item(
        [],
        client_order_id=-123,
        symbol="XRPUSDT",
        side="LONG",
        price=1.1,
        qty=100,
        stop=1.0,
        tp=1.2,
        expires_at="2020-01-01T00:00:00+00:00",
    )
    save_watchlist(items, path)
    loaded = load_watchlist(path)
    assert len(loaded) == 1
    active, expired = split_expired(loaded)
    assert len(active) == 0
    assert len(expired) == 1
    assert is_expired(expired[0])
    cleared = clear_expires(expired[0])
    assert cleared.get("expires_at") is None
    assert not is_expired(cleared)


def _seed_signal(conn) -> int:
    cur = conn.execute(
        "INSERT INTO signals (received_at, accepted) VALUES ('2026-07-21T20:00:00+00:00', 1)"
    )
    return int(cur.lastrowid)


def test_activate_fund_fill_reopens_cancelled(tmp_path: Path):
    repo, factory = _repo(tmp_path)
    conn = factory.get()
    sid1 = _seed_signal(conn)
    conn.execute(
        """
        INSERT INTO positions (
            signal_id, opened_at, symbol_binance, side, entry_order_id,
            entry_price, executed_qty, stop_price, tp_price, status,
            broker, closed_at, close_reason
        ) VALUES (?, '2026-07-21T20:00:00+00:00', 'XRPUSDT', 'LONG', -999,
                  1.15, 100, 1.14, 1.16, 'CLOSED_MANUAL', 'fund',
                  '2026-07-21T20:15:00+00:00', 'CANCELLED')
        """,
        (sid1,),
    )
    conn.commit()
    row = repo.find_by_entry_order(-999, broker="fund")
    assert row is not None
    ok = repo.activate_fund_fill(
        row.id,
        entry_price=1.1551,
        executed_qty=3666.0,
        stop_price=1.142,
        tp_price=1.169,
    )
    assert ok
    again = repo.find_by_entry_order(-999, broker="fund")
    assert again is not None
    assert again.status == "OPEN"
    assert again.stop_price == 1.142
    assert again.tp_price == 1.169


def test_list_closed_includes_fund_cancelled_without_close_price(tmp_path: Path):
    """Fund CANCELLED kayıtları panel geçmişinde gizlenmez (include_cancelled=True)."""
    repo, factory = _repo(tmp_path)
    conn = factory.get()
    sid1 = _seed_signal(conn)
    conn.execute(
        """
        INSERT INTO positions (
            signal_id, opened_at, closed_at, symbol_binance, side,
            entry_price, executed_qty, stop_price, tp_price, status,
            close_reason, close_price, broker
        ) VALUES (?, '2026-07-21T20:00:00+00:00', '2026-07-21T20:15:00+00:00',
         'XRPUSDT', 'LONG', 1.15, 100, 1.14, 1.16, 'CLOSED_MANUAL',
         'CANCELLED', NULL, 'fund')
        """,
        (sid1,),
    )
    conn.commit()
    rows = repo.list_closed(broker="fund", include_cancelled=True)
    assert any(r["symbol"] == "XRPUSDT" for r in rows)
