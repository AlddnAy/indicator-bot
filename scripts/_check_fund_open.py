import sqlite3
c = sqlite3.connect("/app/data/indicator_bot.db")
c.row_factory = sqlite3.Row
print("OPEN/PENDING FUND:")
for r in c.execute(
    "select id,symbol_binance,side,status from positions "
    "where broker='fund' and status in ('OPEN','PENDING') order by id"
):
    print(dict(r))
