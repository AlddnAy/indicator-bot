import sqlite3
conn = sqlite3.connect("/app/data/indicator_bot.db")
conn.row_factory = sqlite3.Row
print("=== ALL OPEN/PENDING ===")
for r in conn.execute(
    "SELECT id, broker, status, side, symbol_binance, opened_at FROM positions "
    "WHERE status IN ('OPEN','PENDING') ORDER BY broker, id"
):
    print(dict(r))
