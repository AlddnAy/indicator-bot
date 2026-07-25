import sqlite3
conn = sqlite3.connect("/app/data/indicator_bot.db")
conn.row_factory = sqlite3.Row
print("=== FUND OPEN ===")
for r in conn.execute("SELECT id, side, symbol_binance, entry_price, executed_qty, strategy FROM positions WHERE broker='fund' AND status='OPEN'"):
    print(dict(r))
print("\n=== FUND CLOSED count ===", conn.execute("SELECT count(*) FROM positions WHERE broker='fund' AND status LIKE 'CLOSED%'").fetchone()[0])
print("=== last 5 closed ===")
for r in conn.execute("SELECT strategy, symbol_binance, side, pnl_quote, close_reason FROM positions WHERE broker='fund' AND status LIKE 'CLOSED%' ORDER BY closed_at DESC LIMIT 5"):
    print(dict(r))
