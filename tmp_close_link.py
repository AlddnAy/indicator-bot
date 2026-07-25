"""LINK SHORT #328 — Breakout'ta SL olmuş, DB'de kapat."""
from datetime import datetime, timezone

from indicator_bot.infrastructure.fund.open_sync import (
    compute_fund_pnl,
    infer_fund_close_reason,
)
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory
from indicator_bot.infrastructure.persistence.position_repo import SqlitePositionRepository

repo = SqlitePositionRepository(DbConnectionFactory("/app/data/indicator_bot.db"))
row = repo.get_active_by_id(328)
if row is None:
    # sembol ile bul
    for r in repo.list_open(broker="fund"):
        if r.symbol_binance == "LINKUSDT" and str(r.side).upper() == "SHORT":
            row = r
            break
if row is None:
    print("LINK OPEN yok — zaten kapanmış")
    raise SystemExit(0)

close_price = 8.551  # Breakout SL civarı
reason = infer_fund_close_reason(
    row.side, row.entry_price, row.stop_price, row.tp_price, close_price
)
pnl_q, pnl_r = compute_fund_pnl(
    row.side, row.entry_price, row.stop_price, row.executed_qty, close_price
)
now = datetime.now(timezone.utc).isoformat()
repo.close(
    row.id,
    closed_at_iso=now,
    close_price=close_price,
    close_reason=reason,
    pnl_quote=pnl_q,
    pnl_r=pnl_r,
)
print(f"closed #{row.id} LINK {reason} pnl={pnl_q} r={pnl_r}")
