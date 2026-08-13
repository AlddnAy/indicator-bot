#!/usr/bin/env python3
"""
Breakout fon işlem geçmişini DB'ye yazar (tek kaynak: data/fund_breakout_trades.json).

Kullanım (sunucu):
  docker exec -e PYTHONPATH=/app -w /app indicator-bot \\
    python scripts/import_fund_breakout_canonical.py --db /app/data/indicator_bot.db --replace
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from indicator_bot.infrastructure.fund.breakout_canonical import (  # noqa: E402
    close_reason,
    _sym,
    breakout_stats_summary,
    canonical_json_path,
    load_canonical_trades,
)


def _estimate_pnl_r(side: str, entry: float, exit_p: float, qty: float, net_pnl: float) -> float | None:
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


def _insert_signal(conn: sqlite3.Connection, *, at_iso: str, symbol: str, side: str, ref: str, source: str) -> int:
    cur = conn.execute(
        """
        INSERT INTO signals (
            received_at, symbol_tv, side, accepted, mode, broker, raw_payload
        ) VALUES (?, ?, ?, 1, 'fund_live', 'fund', ?)
        """,
        (
            at_iso,
            symbol,
            side,
            json.dumps({
                "breakout_ref": ref,
                "source": "import_fund_breakout_canonical",
                "canonical_source": source,
            }),
        ),
    )
    return int(cur.lastrowid)


def _existing_refs(conn: sqlite3.Connection) -> set[str]:
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT strategy FROM positions WHERE broker = 'fund' AND strategy IS NOT NULL"
    ).fetchall()
    return {str(r["strategy"]) for r in rows if r["strategy"]}


def import_canonical(
    conn: sqlite3.Connection,
    trades: list[dict],
    *,
    merge: bool = False,
) -> dict:
    inserted_closed = 0
    skipped = 0
    existing = _existing_refs(conn) if merge else set()

    for t in trades:
        ref = str(t.get("ref") or "")
        if not ref:
            continue
        if merge and ref in existing:
            skipped += 1
            continue

        opened = str(t.get("opened_tr") or "")
        closed = str(t.get("closed_tr") or "")
        side = str(t.get("side") or "").upper()
        symbol = _sym(str(t.get("ticker") or t.get("symbol") or ""))
        entry = float(t.get("entry") or 0)
        qty = float(t.get("qty") or 0)
        exit_p = float(t.get("exit") or 0)
        net_pnl = float(t.get("net_pnl") or 0)
        reason = close_reason(net_pnl)
        status = {
            "TP": "CLOSED_TP",
            "SL": "CLOSED_SL",
        }.get(reason, "CLOSED_MANUAL")
        pnl_r = _estimate_pnl_r(side, entry, exit_p, qty, net_pnl)
        source = str(t.get("source") or "canonical")

        sig_id = _insert_signal(
            conn, at_iso=opened, symbol=symbol, side=side, ref=ref, source=source,
        )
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
        existing.add(ref)

    return {"closed": inserted_closed, "open": 0, "skipped": skipped}


def save_stats_snapshot(db_path: Path) -> Path:
    summary = breakout_stats_summary()
    out = db_path.parent / "fund_breakout_stats_snapshot.json"
    out.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Breakout fon canonical import (JSON kaynak)")
    parser.add_argument("--db", default="data/indicator_bot.db")
    parser.add_argument("--json", default="", help="fund_breakout_trades.json yolu")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--merge",
        action="store_true",
        help="Mevcut fund kayıtlarını silme; yalnızca yeni ref ekle",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Tüm fund kayıtlarını silip JSON listesini baştan yaz (önerilen)",
    )
    args = parser.parse_args()
    merge = not args.replace

    db_path = Path(args.db)
    if not db_path.is_file():
        raise SystemExit(f"DB yok: {db_path}")

    json_path = Path(args.json) if args.json else canonical_json_path()
    trades = load_canonical_trades(json_path)
    print(f"canonical JSON: {json_path} ({len(trades)} kapalı işlem)")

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
            if not merge:
                purge_fund(conn)
            stats = import_canonical(conn, trades, merge=merge)
        print("import OK:", stats)
        snap = save_stats_snapshot(db_path)
        print(f"stats snapshot -> {snap}")
        count = conn.execute(
            "SELECT COUNT(*) FROM positions WHERE broker='fund'"
        ).fetchone()[0]
        print("fund positions now:", count)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
