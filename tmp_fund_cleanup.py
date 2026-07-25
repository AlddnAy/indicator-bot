from datetime import datetime, timezone

from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory
from indicator_bot.infrastructure.persistence.position_repo import SqlitePositionRepository
from indicator_bot.infrastructure.runtime_config import RuntimeConfig

rc = RuntimeConfig(path="/app/data/runtime_config.json")
since_day = rc.get().get("fund_panel_since", "2026-07-23")
since = f"{since_day}T00:00:00+00:00"
repo = SqlitePositionRepository(DbConnectionFactory("/app/data/indicator_bot.db"))
ids = repo.close_broker_stale_open(
    "fund",
    before_iso=since,
    closed_at_iso=datetime.now(timezone.utc).isoformat(),
    close_reason="STALE_PANEL",
)
print("closed", ids)
for r in repo.list_open(broker="fund"):
    print("open", r.id, r.symbol_binance, r.side, r.opened_at)
