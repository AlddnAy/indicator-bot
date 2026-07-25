"""Fund panel filtresi ve hayalet temizliği."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from indicator_bot.delivery.http.routes import (
    _fund_panel_opened_ok,
    _fund_panel_since_iso,
)
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory
from indicator_bot.infrastructure.persistence.position_repo import SqlitePositionRepository
from indicator_bot.infrastructure.runtime_config import RuntimeConfig


class _Cfg:
    def __init__(self, data: dict):
        self._data = data

    def get(self):
        return self._data


def _repo(tmp_path: Path):
    db = tmp_path / "t.db"
    factory = DbConnectionFactory(str(db))
    return SqlitePositionRepository(factory), factory


def _seed_signal(conn) -> int:
    cur = conn.execute(
        "INSERT INTO signals (received_at, accepted) VALUES ('2026-07-22T10:00:00+00:00', 1)"
    )
    return int(cur.lastrowid)


def _open_fund(
    repo: SqlitePositionRepository,
    factory: DbConnectionFactory,
    *,
    symbol: str,
    opened_at: str,
) -> int:
    sid = _seed_signal(factory.get())
    return repo.save_opened(
        signal_id=sid,
        opened_at_iso=opened_at,
        symbol_binance=symbol,
        side="SHORT",
        timeframe="15",
        strategy="test",
        entry_order_id=None,
        entry_price=1.0,
        executed_qty=10.0,
        stop_price=1.1,
        tp_price=0.9,
        tp_order_id=None,
        sl_order_id=None,
        broker="fund",
    )


def test_fund_panel_since_iso_parses_day():
    cfg = _Cfg({"fund_panel_since": "2026-07-23"})
    assert _fund_panel_since_iso(cfg) == "2026-07-23T00:00:00+00:00"


def test_fund_panel_opened_ok_filters_old():
    since = "2026-07-23T00:00:00+00:00"
    assert _fund_panel_opened_ok("2026-07-22T21:11:02+00:00", since) is False
    assert _fund_panel_opened_ok("2026-07-23T02:00:06+00:00", since) is True


def test_close_broker_stale_open_before_date(tmp_path: Path):
    repo, factory = _repo(tmp_path)
    now = datetime.now(timezone.utc).isoformat()
    old_id = _open_fund(
        repo, factory, symbol="XRPUSDT", opened_at="2026-07-22T10:00:00+00:00"
    )
    new_id = _open_fund(
        repo, factory, symbol="HYPEUSDT", opened_at="2026-07-23T10:00:00+00:00"
    )
    closed = repo.close_broker_stale_open(
        "fund",
        before_iso="2026-07-23T00:00:00+00:00",
        closed_at_iso=now,
        close_reason="STALE_PANEL",
    )
    assert old_id in closed
    assert new_id not in closed
    open_rows = repo.list_open(broker="fund")
    assert len(open_rows) == 1
    assert open_rows[0].id == new_id


def test_list_closed_opened_since_filters_fund_history(tmp_path: Path):
    repo, factory = _repo(tmp_path)
    now = datetime.now(timezone.utc).isoformat()
    old = _open_fund(
        repo, factory, symbol="LINKUSDT", opened_at="2026-07-22T10:00:00+00:00"
    )
    repo.close(old, closed_at_iso=now, close_price=10.0, close_reason="MANUAL", pnl_quote=0.0, pnl_r=0.0)
    new = _open_fund(
        repo, factory, symbol="INJUSDT", opened_at="2026-07-23T10:00:00+00:00"
    )
    repo.close(new, closed_at_iso=now, close_price=21.0, close_reason="TP", pnl_quote=2.0, pnl_r=1.0)

    rows = repo.list_closed(
        50,
        broker="fund",
        include_cancelled=False,
        opened_since="2026-07-23T00:00:00+00:00",
    )
    symbols = {r["symbol"] for r in rows}
    assert "LINKUSDT" not in symbols
    assert "INJUSDT" in symbols


def test_runtime_config_has_fund_panel_since():
    cfg = RuntimeConfig(path=":memory:")
    assert cfg.get()["fund_panel_since"] == "2026-07-21"
