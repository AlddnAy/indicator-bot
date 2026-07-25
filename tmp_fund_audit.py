import sqlite3

conn = sqlite3.connect("/app/data/indicator_bot.db")
conn.row_factory = sqlite3.Row

print("=== FUND OPEN/PENDING ===")
for r in conn.execute(
    "SELECT id, status, side, symbol_binance, opened_at, entry_price, broker "
    "FROM positions WHERE broker='fund' AND status IN ('OPEN','PENDING') ORDER BY id"
):
    print(dict(r))

print("\n=== FUND CLOSED last 15 ===")
for r in conn.execute(
    "SELECT id, status, side, symbol_binance, opened_at, closed_at, close_reason "
    "FROM positions WHERE broker='fund' AND status LIKE 'CLOSED%' ORDER BY id DESC LIMIT 15"
):
    print(dict(r))

print("\n=== counts ===")
for r in conn.execute(
    "SELECT status, count(*) c FROM positions WHERE broker='fund' GROUP BY status"
):
    print(dict(r))
