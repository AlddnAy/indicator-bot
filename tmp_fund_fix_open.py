"""Fund OPEN: stop/tp backfill + INJ TP kapat (Breakout'ta kapandı)."""
from datetime import datetime, timezone

from indicator_bot.infrastructure.fund.open_sync import (
    compute_fund_pnl,
    fund_effective_stop_tp,
    infer_fund_close_reason,
)
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory
from indicator_bot.infrastructure.persistence.position_repo import SqlitePositionRepository

repo = SqlitePositionRepository(DbConnectionFactory("/app/data/indicator_bot.db"))
conn = repo._cf.get()  # noqa: SLF001
now = datetime.now(timezone.utc).isoformat()

for row in repo.list_open(broker="fund"):
    sl, tp = fund_effective_stop_tp(
        row.entry_price, row.side, row.stop_price, row.tp_price
    )
    conn.execute(
        "UPDATE positions SET stop_price=?, tp_price=? WHERE id=?",
        (sl, tp, row.id),
    )
    print(f"backfill #{row.id} {row.symbol_binance} stop={sl:.4f} tp={tp:.4f}")

conn.commit()

# INJ LONG — kullanıcı TP dedi, Breakout'ta kapalı
for row in repo.list_open(broker="fund"):
    if row.symbol_binance != "INJUSDT":
        continue
    close_price = row.tp_price or (float(row.entry_price) * 1.01)
    reason = infer_fund_close_reason(
        row.side, row.entry_price, row.stop_price, row.tp_price, close_price
    )
    pnl_q, pnl_r = compute_fund_pnl(
        row.side, row.entry_price, row.stop_price, row.executed_qty, close_price
    )
    repo.close(
        row.id,
        closed_at_iso=now,
        close_price=close_price,
        close_reason=reason,
        pnl_quote=pnl_q,
        pnl_r=pnl_r,
    )
    print(f"closed INJ #{row.id} {reason} pnl={pnl_q}")

print("open fund:", [(r.id, r.symbol_binance) for r in repo.list_open(broker="fund")])
