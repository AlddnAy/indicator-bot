#!/usr/bin/env python3
"""
Breakout fon işlem geçmişini DB'ye yazar; eski fund kayıtlarını yedekler.

Kullanım (sunucu):
  docker exec -e PYTHONPATH=/app -w /app indicator-bot \\
    python scripts/import_fund_breakout_canonical.py --db /app/data/indicator_bot.db

Yerel:
  python scripts/import_fund_breakout_canonical.py --db data/indicator_bot.db
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Breakout referans + işlem verisi (kullanıcı listesi 2026-07-20 — 2026-07-25).
# Saatler TR (UTC+3) → UTC ISO olarak saklanır.
_TZ_TR = timezone(timedelta(hours=3))


def _tr_to_utc_iso(month: int, day: int, year: int, hour: int, minute: int, ampm: str) -> str:
    h = hour % 12
    if ampm.upper() == "PM":
        h += 12
    if hour == 12 and ampm.upper() == "AM":
        h = 0
    dt = datetime(year, month, day, h, minute, tzinfo=_TZ_TR)
    return dt.astimezone(timezone.utc).isoformat()


def _sym(ticker: str) -> str:
    t = ticker.upper().replace(".P", "")
    return t if t.endswith("USDT") else f"{t}USDT"


# (ref, open_m,d,y, open_h,m,ap, close_m,d,y, close_h,m,ap, side, ticker, entry, qty, exit, net_pnl)
_CLOSED = [
    ("XT26K4E", 7, 25, 2026, 3, 8, "AM", 7, 25, 2026, 8, 44, "AM", "SHORT", "NEAR", 1.808, 2479.3, 1.800, 16.25),
    ("XTHRVYF", 7, 25, 2026, 3, 5, "AM", 7, 25, 2026, 6, 50, "AM", "SHORT", "FARTCOIN", 0.1251, 38191.0, 0.1236, 53.48),
    ("XT4WFEL", 7, 24, 2026, 6, 45, "PM", 7, 24, 2026, 8, 10, "PM", "SHORT", "INJ", 5.230, 812.9, 5.150, 60.87),
    ("XTXYX6C", 7, 24, 2026, 9, 31, "AM", 7, 24, 2026, 10, 21, "AM", "LONG", "INJ", 5.376, 809.8, 5.432, 41.87),
    ("XTWZ6QL", 7, 24, 2026, 7, 2, "AM", 7, 24, 2026, 4, 5, "PM", "LONG", "XRP", 1.1096, 3990.0, 1.0963, -56.59),
    ("XTXAF6A", 7, 24, 2026, 7, 1, "AM", 7, 24, 2026, 10, 11, "AM", "SHORT", "LINK", 8.447, 520.6, 8.547, -55.60),
    ("XTDGEXR", 7, 24, 2026, 6, 59, "AM", 7, 24, 2026, 7, 23, "AM", "SHORT", "HYPE", 58.16, 78.4, 58.51, -30.91),
    ("XTXE35G", 7, 23, 2026, 5, 11, "PM", 7, 23, 2026, 7, 32, "PM", "SHORT", "HYPE", 59.34, 71.3, 58.63, 47.59),
    ("XT6D6OE", 7, 23, 2026, 11, 17, "AM", 7, 23, 2026, 1, 56, "PM", "SHORT", "NEAR", 1.868, 2485.4, 1.890, -58.42),
    ("XTS5KPA", 7, 23, 2026, 9, 33, "AM", 7, 23, 2026, 10, 37, "AM", "SHORT", "HYPE", 59.08, 78.1, 58.50, 41.86),
    ("XTM7XK5", 7, 23, 2026, 9, 29, "AM", 7, 23, 2026, 9, 30, "AM", "SHORT", "HYPE", 59.07, 78.1, 59.01, 0.98),
    ("XTSVH3N", 7, 23, 2026, 12, 50, "AM", 7, 23, 2026, 4, 59, "AM", "SHORT", "INJ", 5.183, 882.0, 5.122, 49.80),
    ("XTZSNNE", 7, 23, 2026, 12, 17, "AM", 7, 23, 2026, 3, 34, "PM", "SHORT", "XRP", 1.1391, 3720.0, 1.1255, 47.22),
    ("XTIQPJQ", 7, 22, 2026, 9, 37, "PM", 7, 22, 2026, 11, 6, "PM", "LONG", "XRP", 1.1389, 4250.0, 1.1341, -23.86),
    ("XT4FJZY", 7, 22, 2026, 9, 27, "PM", 7, 22, 2026, 9, 28, "PM", "LONG", "XRP", 1.1437, 3402.0, 1.1431, -5.16),
    ("XTHGHD5", 7, 22, 2026, 2, 12, "PM", 7, 22, 2026, 6, 57, "PM", "LONG", "HYPE", 58.81, 72.0, 58.10, -54.80),
    ("XTM6E3W", 7, 22, 2026, 12, 4, "PM", 7, 22, 2026, 5, 5, "PM", "SHORT", "LINK", 8.622, 491.5, 8.726, -54.53),
    ("XTW47WG", 7, 22, 2026, 11, 51, "AM", 7, 22, 2026, 5, 5, "PM", "LONG", "XRP", 1.1338, 3737.0, 1.1474, 47.41),
    ("XTHMMRS", 7, 21, 2026, 11, 36, "PM", 7, 22, 2026, 7, 20, "AM", "SHORT", "LINK", 8.630, 491.0, 8.734, -54.48),
    ("XTP4Q6Z", 7, 21, 2026, 10, 56, "PM", 7, 22, 2026, 1, 1, "AM", "LONG", "XRP", 1.1551, 3666.0, 1.1410, -54.94),
    ("XTVPBIC", 7, 21, 2026, 11, 55, "AM", 7, 21, 2026, 8, 46, "PM", "LONG", "LINK", 8.707, 486.6, 8.602, -54.47),
    ("XTDH3ZX", 7, 21, 2026, 1, 0, "AM", 7, 21, 2026, 7, 43, "AM", "LONG", "XRP", 1.1120, 3809.0, 1.1244, 43.82),
    ("XTL5L6Z", 7, 20, 2026, 4, 28, "PM", 7, 20, 2026, 6, 46, "PM", "SHORT", "DOGE", 0.07242, 58502.0, 0.07329, -54.31),
    ("XTFUTRY", 7, 20, 2026, 4, 25, "PM", 7, 20, 2026, 6, 43, "PM", "LONG", "HYPE", 60.94, 69.5, 61.67, 47.30),
    ("XTVNP7I", 7, 20, 2026, 1, 20, "PM", 7, 20, 2026, 2, 34, "PM", "SHORT", "HYPE", 60.78, 71.5, 61.10, -25.83),
]

# Tüm işlemler kapalı — canlı açık pozisyon yok.
_OPEN: list[tuple] = []


def _close_reason(net_pnl: float) -> tuple[str, str]:
    if net_pnl > 0.5:
        return "TP", "CLOSED_TP"
    if net_pnl < -0.5:
        return "SL", "CLOSED_SL"
    return "MANUAL", "CLOSED_MANUAL"


def _estimate_pnl_r(side: str, entry: float, exit_p: float, qty: float, net_pnl: float) -> float | None:
    """~50$ risk varsayımı yoksa fiyat hareketinden R türet."""
    if not entry or not qty:
        return None
    is_long = side.upper() == "LONG"
    move = (exit_p - entry) if is_long else (entry - exit_p)
    if abs(move) < 1e-12:
        return 0.0
    if abs(net_pnl) > 1:
        return round(net_pnl / 50.0, 4)
    return round(move / (entry * 0.01), 4)


def backup_fund_rows(conn: sqlite3.Connection, out_path: Path) -> int:
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM positions WHERE broker = 'fund' ORDER BY id"
    ).fetchall()
    payload = [dict(r) for r in rows]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return len(payload)


def purge_fund(conn: sqlite3.Connection) -> None:
    ids = [r[0] for r in conn.execute(
        "SELECT id FROM positions WHERE broker = 'fund'"
    ).fetchall()]
    if ids:
        placeholders = ",".join("?" * len(ids))
        conn.execute(
            f"DELETE FROM position_events WHERE position_id IN ({placeholders})", ids
        )
        conn.execute("DELETE FROM positions WHERE broker = 'fund'")


def _insert_signal(conn: sqlite3.Connection, *, at_iso: str, symbol: str, side: str, ref: str) -> int:
    cur = conn.execute(
        """
        INSERT INTO signals (
            received_at, symbol_tv, side, accepted, mode, broker, raw_payload
        ) VALUES (?, ?, ?, 1, 'fund_live', 'fund', ?)
        """,
        (at_iso, symbol, side, json.dumps({"breakout_ref": ref, "source": "import_fund_breakout_canonical"})),
    )
    return int(cur.lastrowid)


def import_canonical(conn: sqlite3.Connection) -> dict:
    inserted_closed = 0
    inserted_open = 0

    for row in _CLOSED:
        (ref, om, od, oy, oh, omn, oap, cm, cd, cy, ch, cmn, cap,
         side, ticker, entry, qty, exit_p, net_pnl) = row
        opened = _tr_to_utc_iso(om, od, oy, oh, omn, oap)
        closed = _tr_to_utc_iso(cm, cd, cy, ch, cmn, cap)
        symbol = _sym(ticker)
        reason, status = _close_reason(net_pnl)
        pnl_r = _estimate_pnl_r(side, entry, exit_p, qty, net_pnl)
        sig_id = _insert_signal(conn, at_iso=opened, symbol=symbol, side=side, ref=ref)
        conn.execute(
            """
            INSERT INTO positions (
                signal_id, opened_at, symbol_binance, side, timeframe, strategy,
                broker, entry_price, executed_qty, status, closed_at, close_price,
                close_reason, pnl_quote, pnl_r, planned_r
            ) VALUES (?, ?, ?, ?, ?, ?, 'fund', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sig_id, opened, symbol, side, None, ref,
                entry, qty, status, closed, exit_p, reason, net_pnl, pnl_r, 1.0,
            ),
        )
        inserted_closed += 1

    for row in _OPEN:
        ref, om, od, oy, oh, omn, oap, side, ticker, entry, qty = row
        opened = _tr_to_utc_iso(om, od, oy, oh, omn, oap)
        symbol = _sym(ticker)
        is_long = side.upper() == "LONG"
        pct = 0.01
        stop = entry * (1 - pct) if is_long else entry * (1 + pct)
        tp = entry * (1 + pct) if is_long else entry * (1 - pct)
        sig_id = _insert_signal(conn, at_iso=opened, symbol=symbol, side=side, ref=ref)
        conn.execute(
            """
            INSERT INTO positions (
                signal_id, opened_at, symbol_binance, side, timeframe, strategy,
                broker, entry_price, executed_qty, stop_price, tp_price,
                status, planned_r
            ) VALUES (?, ?, ?, ?, ?, ?, 'fund', ?, ?, ?, ?, 'OPEN', ?)
            """,
            (sig_id, opened, symbol, side, None, ref, entry, qty, stop, tp, 1.0),
        )
        inserted_open += 1

    return {"closed": inserted_closed, "open": inserted_open}


def main() -> None:
    parser = argparse.ArgumentParser(description="Breakout fon canonical import")
    parser.add_argument("--db", default="data/indicator_bot.db")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        raise SystemExit(f"DB yok: {db_path}")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
    backup_path = db_path.parent / f"fund_positions_backup_{stamp}.json"

    conn = sqlite3.connect(str(db_path))
    try:
        n_backup = backup_fund_rows(conn, backup_path)
        print(f"backup: {n_backup} fund rows -> {backup_path}")
        if args.dry_run:
            print("dry-run — DB değiştirilmedi")
            return
        with conn:
            purge_fund(conn)
            stats = import_canonical(conn)
        print("import OK:", stats)
        open_rows = conn.execute(
            "SELECT id, symbol_binance, side, status, entry_price, executed_qty "
            "FROM positions WHERE broker='fund' ORDER BY id"
        ).fetchall()
        print("fund positions now:", len(open_rows))
        for r in open_rows:
            print(" ", r)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
