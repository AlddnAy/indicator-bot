"""
PositionRepositoryPort'un SQLite implementasyonu.

Sorumluluk:
    - Pozisyon açılışını kaydet.
    - Açık pozisyonları listele (Faz C tracker bunu okur).
    - Pozisyon kapanışı / olay ekleme / cooldown sorgulama.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from indicator_bot.application.ports import OpenPositionRow
from indicator_bot.infrastructure.fund.open_sync import (
    MAX_PLAUSIBLE_FUND_PNL_R,
    is_plausible_fund_pnl,
    sanitize_fund_live_qty,
    valid_fund_entry_price,
)
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory

logger = logging.getLogger(__name__)

_FUND_MAJOR_SYMBOLS = frozenset({"BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT"})


def _is_fund_ghost_close_row(row: dict[str, Any]) -> bool:
    """
    Yanlış parser / open_sync kaynaklı sahte fund kapanışları.
    Kar raporundan hariç tutulur ve cleanup ile silinebilir.
    """
    if (row.get("broker") or "") != "fund":
        return False
    strategy = str(row.get("strategy") or "")
    if strategy == "breakout_live_sync":
        return True
    sym = str(row.get("symbol_binance") or row.get("symbol") or "").upper()
    try:
        entry = float(row.get("entry_price") if row.get("entry_price") is not None else row.get("entry") or 0)
        qty = float(row.get("executed_qty") if row.get("executed_qty") is not None else row.get("qty") or 0)
        pnl = float(row.get("pnl_quote") if row.get("pnl_quote") is not None else 0)
    except (TypeError, ValueError):
        return False
    if sym not in _FUND_MAJOR_SYMBOLS and entry > 50:
        return True
    notional = entry * qty
    if notional > 0 and entry > 1 and (pnl / notional) > 0.5:
        return True
    try:
        pnl_r = float(row.get("pnl_r") if row.get("pnl_r") is not None else 0)
        if abs(pnl_r) > MAX_PLAUSIBLE_FUND_PNL_R:
            return True
    except (TypeError, ValueError):
        pass
    if not is_plausible_fund_pnl(pnl, None):
        return True
    return False


def _valid_fund_live_entry(symbol: str, entry: float | None) -> bool:
    """Canlı sync giriş fiyatı doğrulama — size_usd yanlış parse edilirse reddet."""
    return valid_fund_entry_price(symbol, entry)


class SqlitePositionRepository:
    """SQLite tabanlı pozisyon ve olay depolama."""

    def __init__(self, conn_factory: DbConnectionFactory) -> None:
        self._cf = conn_factory

    # ─────────────────────────────────────────────────────────────────────────
    # AÇILIŞ
    # ─────────────────────────────────────────────────────────────────────────
    def save_opened(
        self,
        *,
        signal_id: int,
        opened_at_iso: str,
        symbol_binance: str,
        side: str,
        timeframe: str | None,
        strategy: str | None,
        entry_order_id: int | None,
        entry_price: float | None,
        executed_qty: float | None,
        stop_price: float | None,
        tp_price: float | None,
        tp_order_id: int | None,
        sl_order_id: int | None,
        broker: str = "binance",
        status: str = "OPEN",
        planned_r: float | None = None,
        limit_expires_at: str | None = None,
    ) -> int:
        """
        Yeni pozisyon satırı yaz; id döner.

        status başlangıçta 'OPEN' veya 'PENDING' (limit bekliyor).
        """
        conn = self._cf.get()
        with conn:
            cur = conn.execute(
                """
                INSERT INTO positions (
                    signal_id, opened_at, symbol_binance, side, timeframe, strategy,
                    broker, entry_order_id, entry_price, executed_qty,
                    stop_price, tp_price, tp_order_id, sl_order_id,
                    planned_r, limit_expires_at, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    signal_id, opened_at_iso, symbol_binance, side, timeframe, strategy,
                    broker, entry_order_id, entry_price, executed_qty,
                    stop_price, tp_price, tp_order_id, sl_order_id,
                    planned_r, limit_expires_at, status,
                ),
            )
            pid = cur.lastrowid

        # Açılış olayını da ekle (audit + cooldown sorguları için).
        self.add_event(
            int(pid),
            at_iso=opened_at_iso,
            kind="opened",
            detail={
                "entry_price": entry_price,
                "executed_qty": executed_qty,
                "stop_price": stop_price,
                "tp_price": tp_price,
                "broker": broker,
                "status": status,
            },
        )
        logger.debug(
            "positions.insert id=%s symbol=%s side=%s broker=%s status=%s",
            pid, symbol_binance, side, broker, status,
        )
        return int(pid)

    # ─────────────────────────────────────────────────────────────────────────
    # OKUMA
    # ─────────────────────────────────────────────────────────────────────────
    def _row_to_open_position(self, r) -> OpenPositionRow:
        """sqlite3.Row → OpenPositionRow."""
        return OpenPositionRow(
            id=r["id"],
            symbol_binance=r["symbol_binance"],
            side=r["side"],
            timeframe=r["timeframe"],
            strategy=r["strategy"],
            entry_price=r["entry_price"],
            executed_qty=r["executed_qty"],
            stop_price=r["stop_price"],
            tp_price=r["tp_price"],
            tp_order_id=r["tp_order_id"],
            sl_order_id=r["sl_order_id"],
            opened_at=r["opened_at"],
            broker=r["broker"] if "broker" in r.keys() else "binance",
            status=r["status"],
            planned_r=r["planned_r"] if "planned_r" in r.keys() else None,
            limit_expires_at=r["limit_expires_at"] if "limit_expires_at" in r.keys() else None,
            entry_order_id=r["entry_order_id"],
        )

    def get_active_by_id(self, position_id: int) -> OpenPositionRow | None:
        """
        OPEN veya PENDING pozisyonu id ile getir (panel manuel kapatma).
        Yoksa / zaten kapalıysa None.
        """
        conn = self._cf.get()
        r = conn.execute(
            """
            SELECT id, symbol_binance, side, timeframe, strategy,
                   entry_price, executed_qty, stop_price, tp_price,
                   tp_order_id, sl_order_id, opened_at, broker, status,
                   planned_r, limit_expires_at, entry_order_id
            FROM positions
            WHERE id = ? AND status IN ('OPEN', 'PENDING')
            """,
            (position_id,),
        ).fetchone()
        return self._row_to_open_position(r) if r else None

    def list_open(self, broker: str | None = None) -> list[OpenPositionRow]:
        """
        Status='OPEN' pozisyonlar. broker verilirse yalnızca o broker.
        Tracker thread broker=None ile tümünü okur.
        """
        conn = self._cf.get()
        sql = """
            SELECT id, symbol_binance, side, timeframe, strategy,
                   entry_price, executed_qty, stop_price, tp_price,
                   tp_order_id, sl_order_id, opened_at, broker, status,
                   planned_r, limit_expires_at, entry_order_id
            FROM positions
            WHERE status = 'OPEN'
        """
        params: list = []
        if broker:
            sql += " AND broker = ?"
            params.append(broker)
        sql += " ORDER BY opened_at ASC"
        rows = conn.execute(sql, params).fetchall()
        return [self._row_to_open_position(r) for r in rows]

    def list_pending(self, broker: str | None = None) -> list[OpenPositionRow]:
        """LIMIT emir bekleyen pozisyonlar (PENDING)."""
        conn = self._cf.get()
        sql = """
            SELECT id, symbol_binance, side, timeframe, strategy,
                   entry_price, executed_qty, stop_price, tp_price,
                   tp_order_id, sl_order_id, opened_at, broker, status,
                   planned_r, limit_expires_at, entry_order_id
            FROM positions
            WHERE status = 'PENDING'
        """
        params: list = []
        if broker:
            sql += " AND broker = ?"
            params.append(broker)
        sql += " ORDER BY opened_at ASC"
        rows = conn.execute(sql, params).fetchall()
        return [self._row_to_open_position(r) for r in rows]

    def find_pending_by_entry_order(
        self,
        entry_order_id: int,
        *,
        broker: str | None = "fund",
    ) -> OpenPositionRow | None:
        """PENDING pozisyonu entry_order_id (client oid) ile bul."""
        conn = self._cf.get()
        sql = """
            SELECT id, symbol_binance, side, timeframe, strategy,
                   entry_price, executed_qty, stop_price, tp_price,
                   tp_order_id, sl_order_id, opened_at, broker, status,
                   planned_r, limit_expires_at, entry_order_id
            FROM positions
            WHERE status = 'PENDING' AND entry_order_id = ?
        """
        params: list = [int(entry_order_id)]
        if broker:
            sql += " AND broker = ?"
            params.append(broker)
        sql += " ORDER BY id DESC LIMIT 1"
        row = conn.execute(sql, params).fetchone()
        return self._row_to_open_position(row) if row else None

    def find_by_entry_order(
        self,
        entry_order_id: int,
        *,
        broker: str | None = "fund",
    ) -> OpenPositionRow | None:
        """entry_order_id ile son pozisyon (PENDING veya yanlışlıkla CANCELLED)."""
        conn = self._cf.get()
        sql = """
            SELECT id, symbol_binance, side, timeframe, strategy,
                   entry_price, executed_qty, stop_price, tp_price,
                   tp_order_id, sl_order_id, opened_at, broker, status,
                   planned_r, limit_expires_at, entry_order_id
            FROM positions
            WHERE entry_order_id = ?
        """
        params: list = [int(entry_order_id)]
        if broker:
            sql += " AND broker = ?"
            params.append(broker)
        sql += " ORDER BY id DESC LIMIT 1"
        row = conn.execute(sql, params).fetchone()
        return self._row_to_open_position(row) if row else None

    def activate_fund_fill(
        self,
        position_id: int,
        *,
        entry_price: float,
        executed_qty: float,
        stop_price: float | None = None,
        tp_price: float | None = None,
        tp_order_id: int | None = None,
        sl_order_id: int | None = None,
    ) -> bool:
        """
        PENDING → OPEN veya yanlışlıkla CANCELLED kapanmış fund pozisyonunu geri aç.
        Returns: güncellendi mi.
        """
        conn = self._cf.get()
        with conn:
            cur = conn.execute(
                """
                UPDATE positions
                SET status = 'OPEN',
                    entry_price = ?,
                    executed_qty = ?,
                    stop_price = COALESCE(?, stop_price),
                    tp_price = COALESCE(?, tp_price),
                    tp_order_id = COALESCE(?, tp_order_id),
                    sl_order_id = COALESCE(?, sl_order_id),
                    closed_at = NULL,
                    close_price = NULL,
                    close_reason = NULL,
                    pnl_quote = NULL,
                    pnl_r = NULL
                WHERE id = ?
                  AND (
                    status = 'PENDING'
                    OR (
                      status LIKE 'CLOSED%'
                      AND UPPER(COALESCE(close_reason, '')) IN ('CANCELLED', 'CANCELED')
                    )
                  )
                """,
                (
                    entry_price,
                    executed_qty,
                    stop_price,
                    tp_price,
                    tp_order_id,
                    sl_order_id,
                    position_id,
                ),
            )
            updated = cur.rowcount > 0
        if updated:
            logger.info(
                "positions.activate_fund_fill id=%s entry=%s qty=%s stop=%s tp=%s",
                position_id,
                entry_price,
                executed_qty,
                stop_price,
                tp_price,
            )
        return updated

    def count_active_by_broker(self, broker: str) -> int:
        """OPEN + PENDING pozisyon sayısı."""
        conn = self._cf.get()
        row = conn.execute(
            """
            SELECT COUNT(*) AS c FROM positions
            WHERE broker = ? AND status IN ('OPEN', 'PENDING')
            """,
            (broker,),
        ).fetchone()
        return int(row["c"]) if row else 0

    def activate_pending(
        self,
        position_id: int,
        *,
        entry_price: float,
        executed_qty: float,
        tp_order_id: int | None = None,
        sl_order_id: int | None = None,
    ) -> None:
        """Limit emir doldu → PENDING'den OPEN'a geç."""
        conn = self._cf.get()
        with conn:
            conn.execute(
                """
                UPDATE positions
                SET status = 'OPEN',
                    entry_price = ?,
                    executed_qty = ?,
                    tp_order_id = COALESCE(?, tp_order_id),
                    sl_order_id = COALESCE(?, sl_order_id)
                WHERE id = ? AND status = 'PENDING'
                """,
                (entry_price, executed_qty, tp_order_id, sl_order_id, position_id),
            )
        logger.info(
            "positions.activate_pending id=%s entry=%s qty=%s",
            position_id, entry_price, executed_qty,
        )

    def list_closed(
        self,
        limit: int = 100,
        broker: str | None = None,
        *,
        include_cancelled: bool = True,
        offset: int = 0,
        closed_since: str | None = None,
        opened_since: str | None = None,
    ) -> list[dict]:
        """
        Kapanmış pozisyonlar (en yeni önce). broker verilirse yalnızca o broker.
        include_cancelled=False → CANCELLED / dolmamış limitleri hariç tut.
        """
        conn = self._cf.get()
        sql = """
            SELECT id, symbol_binance, side, entry_price, close_price, executed_qty,
                   pnl_quote, pnl_r, close_reason, status, opened_at, closed_at,
                   broker, strategy
            FROM positions
            WHERE status LIKE 'CLOSED%'
        """
        params: list = []
        if broker:
            sql += " AND broker = ?"
            params.append(broker)
        if closed_since:
            sql += " AND closed_at >= ?"
            params.append(closed_since)
        if opened_since:
            sql += " AND opened_at >= ?"
            params.append(opened_since)
        if not include_cancelled:
            sql += """
                AND UPPER(COALESCE(close_reason, '')) NOT IN ('CANCELLED', 'CANCELED')
                AND UPPER(COALESCE(status, '')) NOT LIKE '%CANCEL%'
            """
        sql += " ORDER BY closed_at DESC LIMIT ? OFFSET ?"
        params.extend((limit, max(0, offset)))
        rows = conn.execute(sql, params).fetchall()
        out: list[dict] = []
        for r in rows:
            if broker == "fund" and _is_fund_ghost_close_row(dict(r)):
                continue
            entry = r["entry_price"]
            qty = r["executed_qty"]
            pnl = r["pnl_quote"]
            pnl_pct = None
            if entry and qty and pnl is not None:
                notional = float(entry) * float(qty)
                if notional > 0:
                    pnl_pct = round(float(pnl) / notional * 100, 2)
            out.append({
                "id": r["id"],
                "symbol": r["symbol_binance"],
                "side": r["side"],
                "broker": r["broker"] or "binance",
                "entry": entry,
                "exit": r["close_price"],
                "qty": qty,
                "pnl_quote": pnl,
                "pnl_pct": pnl_pct,
                "pnl_r": r["pnl_r"],
                "reason": r["close_reason"],
                "status": r["status"],
                "opened_at": r["opened_at"],
                "closed_at": r["closed_at"],
                "ref": r["strategy"],
            })
        return out

    def count_closed(
        self,
        broker: str | None = None,
        *,
        include_cancelled: bool = True,
        closed_since: str | None = None,
        opened_since: str | None = None,
    ) -> int:
        """Filtrelere uyan kapanmış işlem sayısı (fund hayalet kayıtları hariç)."""
        if broker != "fund":
            return self._count_closed_raw(
                broker=broker,
                include_cancelled=include_cancelled,
                closed_since=closed_since,
                opened_since=opened_since,
            )
        return len(
            self.list_closed(
                limit=10000,
                broker="fund",
                include_cancelled=include_cancelled,
                offset=0,
                closed_since=closed_since,
                opened_since=opened_since,
            )
        )

    def pnl_summary(
        self,
        broker: str | None = None,
        *,
        include_cancelled: bool = True,
        closed_since: str | None = None,
        opened_since: str | None = None,
    ) -> dict:
        """
        Kapanmış işlemlerin PnL özeti. broker verilirse yalnızca o broker.
        include_cancelled=False → CANCELLED satırları sayma.
        """
        from datetime import datetime, timedelta, timezone

        conn = self._cf.get()
        sql = """
            SELECT pnl_quote, closed_at, close_reason, status, broker, strategy,
                   symbol_binance, entry_price, executed_qty
            FROM positions
            WHERE status LIKE 'CLOSED%' AND pnl_quote IS NOT NULL
        """
        params: list = []
        if broker:
            sql += " AND broker = ?"
            params.append(broker)
        if closed_since:
            sql += " AND closed_at >= ?"
            params.append(closed_since)
        if opened_since:
            sql += " AND opened_at >= ?"
            params.append(opened_since)
        if not include_cancelled:
            sql += """
                AND UPPER(COALESCE(close_reason, '')) NOT IN ('CANCELLED', 'CANCELED')
                AND UPPER(COALESCE(status, '')) NOT LIKE '%CANCEL%'
            """
        rows = conn.execute(sql, params).fetchall()

        now = datetime.now(timezone.utc)
        win_24h = now - timedelta(days=1)
        win_7d = now - timedelta(days=7)
        win_30d = now - timedelta(days=30)

        total_pnl = 0.0
        last_24h = 0.0
        last_7d = 0.0
        last_30d = 0.0
        wins = 0
        losses = 0
        total_trades = 0

        for r in rows:
            if broker == "fund" and _is_fund_ghost_close_row(dict(r)):
                continue
            pnl = r["pnl_quote"]
            if pnl is None:
                continue
            pnl = float(pnl)
            total_trades += 1
            total_pnl += pnl
            if pnl > 0:
                wins += 1
            elif pnl < 0:
                losses += 1

            closed_at = self._parse_dt(r["closed_at"])
            if closed_at is None:
                continue
            if closed_at >= win_24h:
                last_24h += pnl
            if closed_at >= win_7d:
                last_7d += pnl
            if closed_at >= win_30d:
                last_30d += pnl

        decided = wins + losses
        win_rate = round((wins / decided) * 100.0, 1) if decided else 0.0

        return {
            "total_pnl": round(total_pnl, 8),
            "last_24h": round(last_24h, 8),
            "last_7d": round(last_7d, 8),
            "last_30d": round(last_30d, 8),
            "wins": wins,
            "losses": losses,
            "total_trades": total_trades,
            "win_rate": win_rate,
            "broker": broker or "all",
            "include_cancelled": include_cancelled,
        }

    def stats_by_symbol_timeframe(
        self,
        *,
        days: int = 7,
        broker: str | None = None,
        symbol: str | None = None,
        timeframe: str | None = None,
        include_cancelled: bool = True,
        opened_since: str | None = None,
    ) -> dict[str, Any]:
        """
        Kapalı işlemleri sembol + timeframe bazında grupla (TP/SL/winrate).

        TradingView benzeri özet: tp_count, sl_count, decided=tp+sl, win_rate.
        """
        from collections import defaultdict
        from datetime import datetime, timedelta, timezone

        days = max(1, min(int(days), 365))
        since_iso = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

        conn = self._cf.get()
        sql = """
            SELECT symbol_binance, timeframe, close_reason, pnl_quote, status, broker,
                   strategy, entry_price, executed_qty, closed_at
            FROM positions
            WHERE status LIKE 'CLOSED%'
              AND closed_at >= ?
        """
        params: list = [since_iso]
        if broker:
            sql += " AND broker = ?"
            params.append(broker)
        if symbol:
            sql += " AND UPPER(symbol_binance) = ?"
            params.append(symbol.strip().upper())
        if timeframe is not None and str(timeframe).strip() != "":
            sql += " AND COALESCE(timeframe, '') = ?"
            params.append(str(timeframe).strip())
        if opened_since:
            sql += " AND opened_at >= ?"
            params.append(opened_since)
        if not include_cancelled:
            sql += """
                AND UPPER(COALESCE(close_reason, '')) NOT IN ('CANCELLED', 'CANCELED')
                AND UPPER(COALESCE(status, '')) NOT LIKE '%CANCEL%'
            """
        rows = conn.execute(sql, params).fetchall()

        sym_filter = symbol.strip().upper() if symbol else None
        tf_filter = str(timeframe).strip() if timeframe is not None and str(timeframe).strip() else None

        Group = dict[str, Any]
        groups: dict[tuple[str, str], Group] = defaultdict(
            lambda: {
                "tp": 0,
                "sl": 0,
                "other": 0,
                "wins": 0,
                "losses": 0,
                "pnl": 0.0,
                "total": 0,
            }
        )
        all_symbols: set[str] = set()
        all_timeframes: set[str] = set()

        for r in rows:
            row = dict(r)
            if broker == "fund" and _is_fund_ghost_close_row(row):
                continue
            sym = str(row["symbol_binance"] or "").upper()
            tf = str(row["timeframe"] or "").strip()
            if sym_filter and sym != sym_filter:
                continue
            if tf_filter is not None and tf != tf_filter:
                continue

            all_symbols.add(sym)
            if tf:
                all_timeframes.add(tf)

            key = (sym, tf)
            g = groups[key]
            g["total"] += 1

            reason = str(row["close_reason"] or "").upper()
            if reason == "TP":
                g["tp"] += 1
            elif reason == "SL":
                g["sl"] += 1
            else:
                g["other"] += 1

            pnl = row["pnl_quote"]
            if pnl is not None:
                pnl_f = float(pnl)
                g["pnl"] += pnl_f
                if pnl_f > 0:
                    g["wins"] += 1
                elif pnl_f < 0:
                    g["losses"] += 1

        def _row_stats(sym: str, tf: str, g: Group) -> dict[str, Any]:
            decided = g["tp"] + g["sl"]
            win_rate = round((g["tp"] / decided) * 100.0, 1) if decided else 0.0
            return {
                "symbol": sym,
                "timeframe": tf or "—",
                "tp": g["tp"],
                "sl": g["sl"],
                "other": g["other"],
                "total": g["total"],
                "decided": decided,
                "win_rate": win_rate,
                "wins": g["wins"],
                "losses": g["losses"],
                "pnl": round(g["pnl"], 8),
            }

        out_rows = [
            _row_stats(sym, tf, g)
            for (sym, tf), g in groups.items()
        ]
        out_rows.sort(key=lambda x: (-x["total"], x["symbol"], x["timeframe"]))

        sum_tp = sum(r["tp"] for r in out_rows)
        sum_sl = sum(r["sl"] for r in out_rows)
        sum_other = sum(r["other"] for r in out_rows)
        sum_total = sum(r["total"] for r in out_rows)
        sum_decided = sum_tp + sum_sl
        sum_pnl = round(sum(r["pnl"] for r in out_rows), 8)
        sum_wins = sum(r["wins"] for r in out_rows)
        sum_losses = sum(r["losses"] for r in out_rows)

        return {
            "days": days,
            "since": since_iso,
            "broker": broker or "all",
            "include_cancelled": include_cancelled,
            "filter_symbol": sym_filter,
            "filter_timeframe": tf_filter,
            "summary": {
                "tp": sum_tp,
                "sl": sum_sl,
                "other": sum_other,
                "total": sum_total,
                "decided": sum_decided,
                "win_rate": round((sum_tp / sum_decided) * 100.0, 1) if sum_decided else 0.0,
                "wins": sum_wins,
                "losses": sum_losses,
                "pnl": sum_pnl,
            },
            "rows": out_rows,
            "available_symbols": sorted(all_symbols),
            "available_timeframes": sorted(all_timeframes),
        }

    def _count_closed_raw(
        self,
        broker: str | None = None,
        *,
        include_cancelled: bool = True,
        closed_since: str | None = None,
        opened_since: str | None = None,
    ) -> int:
        conn = self._cf.get()
        sql = "SELECT COUNT(*) AS n FROM positions WHERE status LIKE 'CLOSED%'"
        params: list = []
        if broker:
            sql += " AND broker = ?"
            params.append(broker)
        if closed_since:
            sql += " AND closed_at >= ?"
            params.append(closed_since)
        if opened_since:
            sql += " AND opened_at >= ?"
            params.append(opened_since)
        if not include_cancelled:
            sql += """
                AND UPPER(COALESCE(close_reason, '')) NOT IN ('CANCELLED', 'CANCELED')
                AND UPPER(COALESCE(status, '')) NOT LIKE '%CANCEL%'
            """
        row = conn.execute(sql, params).fetchone()
        return int(row["n"] if row else 0)

    def _delete_position_cascade(self, position_id: int) -> None:
        conn = self._cf.get()
        with conn:
            conn.execute(
                "DELETE FROM position_events WHERE position_id = ?",
                (position_id,),
            )
            conn.execute("DELETE FROM positions WHERE id = ?", (position_id,))

    def cleanup_fund_ghost_closes(self) -> dict[str, Any]:
        """
        Sahte fund kapanışlarını sil + açık pozisyonla çakışan eski kapalı kayıtları temizle.
        """
        conn = self._cf.get()
        deleted: list[int] = []

        rows = conn.execute(
            """
            SELECT id, symbol_binance, side, entry_price, executed_qty, pnl_quote,
                   strategy, broker, status
            FROM positions
            WHERE broker = 'fund' AND status LIKE 'CLOSED%'
            """
        ).fetchall()
        for r in rows:
            if _is_fund_ghost_close_row(dict(r)):
                self._delete_position_cascade(int(r["id"]))
                deleted.append(int(r["id"]))

        opens = conn.execute(
            "SELECT symbol_binance, side FROM positions WHERE broker='fund' AND status='OPEN'"
        ).fetchall()
        for o in opens:
            dupes = conn.execute(
                """
                SELECT id FROM positions
                WHERE broker='fund' AND status LIKE 'CLOSED%'
                  AND symbol_binance=? AND side=?
                """,
                (o["symbol_binance"], o["side"]),
            ).fetchall()
            for d in dupes:
                pid = int(d["id"])
                if pid not in deleted:
                    self._delete_position_cascade(pid)
                    deleted.append(pid)

        return {"deleted_ids": deleted, "deleted_count": len(deleted)}

    @staticmethod
    def _parse_dt(value: str | None):
        """
        ISO-8601 TEXT → timezone-aware datetime (UTC). Parse edilemezse None.

        'Z' soneki (Zulu/UTC) fromisoformat'ın eski sürümlerinde desteklenmediği
        için '+00:00' ile değiştiriyoruz. Saat dilimi yoksa UTC varsayıyoruz.
        """
        from datetime import datetime, timezone

        if not value:
            return None
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
        # Naive (tz yoksa) ise UTC kabul et — karşılaştırma için aware'a çevir.
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt

    # ─────────────────────────────────────────────────────────────────────────
    # KAPANIŞ
    # ─────────────────────────────────────────────────────────────────────────
    def close(
        self,
        position_id: int,
        *,
        closed_at_iso: str,
        close_price: float | None,
        close_reason: str,
        pnl_quote: float | None,
        pnl_r: float | None,
    ) -> None:
        """
        Pozisyonun status'unu uygun CLOSED_* değerine çek; PnL bilgilerini doldur.
        close_reason kombinasyonu → status:
            "TP"     → CLOSED_TP
            "SL"     → CLOSED_SL
            "MANUAL" → CLOSED_MANUAL
            diğer   → CLOSED_MANUAL (varsayılan)
        """
        reason_upper = close_reason.upper()
        status_map = {
            "TP": "CLOSED_TP",
            "SL": "CLOSED_SL",
            "MANUAL": "CLOSED_MANUAL",
            "REVERSED": "CLOSED_REVERSED",  # ters sinyalle erken kapatma
        }
        status = status_map.get(reason_upper, "CLOSED_MANUAL")

        conn = self._cf.get()
        with conn:
            conn.execute(
                """
                UPDATE positions
                SET status = ?,
                    closed_at = ?,
                    close_price = ?,
                    close_reason = ?,
                    pnl_quote = ?,
                    pnl_r = ?
                WHERE id = ?
                """,
                (status, closed_at_iso, close_price, close_reason,
                 pnl_quote, pnl_r, position_id),
            )
        # Kapanış olayı da event tablosuna düşsün.
        self.add_event(
            position_id,
            at_iso=closed_at_iso,
            kind=f"closed_{reason_upper.lower()}",
            detail={
                "close_price": close_price,
                "pnl_quote": pnl_quote,
                "pnl_r": pnl_r,
            },
        )
        logger.debug("positions.close id=%s reason=%s pnl_r=%s",
                     position_id, reason_upper, pnl_r)

    def close_broker_stale_open(
        self,
        broker: str,
        *,
        before_iso: str | None,
        closed_at_iso: str,
        close_reason: str = "STALE_PANEL",
    ) -> list[int]:
        """
        broker için OPEN/PENDING pozisyonları kapat (panel hayalet temizliği).

        before_iso verilirse yalnızca opened_at < before_iso olanlar kapanır.
        Returns: kapatılan position id listesi.
        """
        conn = self._cf.get()
        sql = (
            "SELECT id FROM positions WHERE broker = ? "
            "AND status IN ('OPEN', 'PENDING')"
        )
        params: list = [broker]
        if before_iso:
            sql += " AND opened_at < ?"
            params.append(before_iso)
        rows = conn.execute(sql, params).fetchall()
        closed_ids: list[int] = []
        for row in rows:
            pid = int(row["id"])
            self.close(
                pid,
                closed_at_iso=closed_at_iso,
                close_price=None,
                close_reason=close_reason,
                pnl_quote=None,
                pnl_r=None,
            )
            closed_ids.append(pid)
        return closed_ids

    def close_open_by_symbol(
        self,
        symbol_binance: str,
        *,
        closed_at_iso: str,
        close_reason: str,
        broker: str | None = None,
    ) -> int:
        """
        Sembolün açık/pending pozisyonlarını kapat (reverse / merge için).

        broker verilirse yalnızca o broker satırları kapanır (Faz 32).
        PnL hesaplanmaz (ters sinyalle erken kapatma); sadece status güncellenir.
        Returns: kapatılan pozisyon sayısı.
        """
        conn = self._cf.get()
        if broker:
            rows = conn.execute(
                "SELECT id FROM positions WHERE symbol_binance=? AND broker=? "
                "AND status IN ('OPEN', 'PENDING')",
                (symbol_binance, broker),
            ).fetchall()
        else:
            # Geri uyumluluk: broker yoksa tüm broker'lar (eski davranış).
            rows = conn.execute(
                "SELECT id FROM positions WHERE symbol_binance=? "
                "AND status IN ('OPEN', 'PENDING')",
                (symbol_binance,),
            ).fetchall()
        count = 0
        for r in rows:
            self.close(
                int(r["id"]),
                closed_at_iso=closed_at_iso,
                close_price=None,
                close_reason=close_reason,
                pnl_quote=None,
                pnl_r=None,
            )
            count += 1
        if count:
            logger.debug(
                "close_open_by_symbol %s broker=%s → %s pozisyon kapatıldı",
                symbol_binance, broker or "*", count,
            )
        return count

    def update_protection_ids(
        self,
        position_id: int,
        tp_order_id: int | None = None,
        sl_order_id: int | None = None,
    ) -> None:
        """
        Pozisyonun TP/SL emir id'lerini güncelle (None olanlara dokunma).

        Koruma nöbetçisi eksik koruma kurunca çağrılır; bir daha denemesin diye.
        Sadece None OLMAYAN kolonları UPDATE ederiz (dinamik SET listesi).
        """
        sets: list[str] = []
        params: list[Any] = []
        if tp_order_id is not None:
            sets.append("tp_order_id = ?")
            params.append(tp_order_id)
        if sl_order_id is not None:
            sets.append("sl_order_id = ?")
            params.append(sl_order_id)
        if not sets:
            return  # Güncellenecek bir şey yok.

        params.append(position_id)
        conn = self._cf.get()
        with conn:
            conn.execute(
                f"UPDATE positions SET {', '.join(sets)} WHERE id = ?",
                params,
            )
        logger.debug(
            "positions.update_protection_ids id=%s tp=%s sl=%s",
            position_id, tp_order_id, sl_order_id,
        )

    # ─────────────────────────────────────────────────────────────────────────
    # OLAY (event) yönetimi
    # ─────────────────────────────────────────────────────────────────────────
    def add_event(
        self,
        position_id: int,
        *,
        at_iso: str,
        kind: str,
        detail: dict[str, Any] | None,
        sent_to_telegram: bool = False,
    ) -> int:
        """
        Pozisyona bağlı yeni olay ekle (uyarı, durum değişimi vb.).
        Returns: yeni event id.
        """
        detail_json = json.dumps(detail, ensure_ascii=False) if detail else None
        conn = self._cf.get()
        with conn:
            cur = conn.execute(
                """
                INSERT INTO position_events (position_id, at, kind, detail, sent_to_telegram)
                VALUES (?, ?, ?, ?, ?)
                """,
                (position_id, at_iso, kind, detail_json, 1 if sent_to_telegram else 0),
            )
            return int(cur.lastrowid)

    def last_event_at(self, position_id: int, kind: str) -> str | None:
        """
        Belirli bir kind'in en son ne zaman atıldığı — cooldown kontrolü için.
        ISO-8601 string veya None.
        """
        conn = self._cf.get()
        row = conn.execute(
            """
            SELECT at FROM position_events
            WHERE position_id = ? AND kind = ?
            ORDER BY at DESC LIMIT 1
            """,
            (position_id, kind),
        ).fetchone()
        return row["at"] if row else None

    def last_fund_symbol_event_at(
        self,
        symbol_binance: str,
        side: str,
        kind: str,
    ) -> str | None:
        """Fund sembol+yön genelinde son olay (çift OPEN satırı spam'ini keser)."""
        conn = self._cf.get()
        row = conn.execute(
            """
            SELECT e.at FROM position_events e
            JOIN positions p ON p.id = e.position_id
            WHERE p.broker = 'fund'
              AND p.symbol_binance = ? AND p.side = ?
              AND e.kind = ?
            ORDER BY e.at DESC LIMIT 1
            """,
            (symbol_binance.upper(), side.upper(), kind),
        ).fetchone()
        return row["at"] if row else None

    def fund_close_notify_recent(
        self,
        symbol_binance: str,
        side: str,
        *,
        within_minutes: int = 45,
    ) -> bool:
        """Aynı coin+yön için yakın zamanda kapanış Telegram'ı gittiyse True."""
        from datetime import datetime, timedelta, timezone

        since = (datetime.now(timezone.utc) - timedelta(minutes=within_minutes)).isoformat()
        conn = self._cf.get()
        row = conn.execute(
            """
            SELECT 1 FROM position_events e
            JOIN positions p ON p.id = e.position_id
            WHERE p.broker = 'fund'
              AND p.symbol_binance = ? AND p.side = ?
              AND e.kind = 'close_notified'
              AND e.at >= ?
            LIMIT 1
            """,
            (symbol_binance.upper(), side.upper(), since),
        ).fetchone()
        return row is not None

    def dedupe_fund_open_symbol_side(
        self,
        symbol_binance: str,
        side: str,
    ) -> int:
        """Aynı fund sembol+yön için birden fazla OPEN/PENDING varsa en yenisini tut."""
        from datetime import datetime, timezone

        sym = symbol_binance.upper()
        sd = side.upper()
        conn = self._cf.get()
        rows = conn.execute(
            """
            SELECT id FROM positions
            WHERE broker = 'fund' AND symbol_binance = ? AND side = ?
              AND status IN ('OPEN', 'PENDING')
            ORDER BY id DESC
            """,
            (sym, sd),
        ).fetchall()
        if len(rows) <= 1:
            return 0
        now_iso = datetime.now(timezone.utc).isoformat()
        merged = 0
        for r in rows[1:]:
            pid = int(r["id"])
            self.close(
                pid,
                closed_at_iso=now_iso,
                close_price=None,
                close_reason="MERGED",
                pnl_quote=None,
                pnl_r=None,
            )
            merged += 1
            logger.info("fund dedupe MERGED duplicate OPEN id=%s %s %s", pid, sym, sd)
        return merged

    # ─────────────────────────────────────────────────────────────────────────
    # Breakout canlı senkron
    # ─────────────────────────────────────────────────────────────────────────

    def find_fund_active_by_symbol_side(
        self, symbol_binance: str, side: str
    ) -> OpenPositionRow | None:
        """Fund OPEN/PENDING — sembol + yön."""
        conn = self._cf.get()
        row = conn.execute(
            """
            SELECT id, symbol_binance, side, timeframe, strategy,
                   entry_price, executed_qty, stop_price, tp_price,
                   tp_order_id, sl_order_id, opened_at, broker, status,
                   planned_r, limit_expires_at, entry_order_id
            FROM positions
            WHERE broker = 'fund' AND symbol_binance = ? AND side = ?
              AND status IN ('OPEN', 'PENDING')
            ORDER BY id DESC LIMIT 1
            """,
            (symbol_binance.upper(), side.upper()),
        ).fetchone()
        return self._row_to_open_position(row) if row else None

    def find_last_fund_by_symbol_side(
        self, symbol_binance: str, side: str
    ) -> OpenPositionRow | None:
        """Fund son kayıt — sembol + yön (CLOSED dahil)."""
        conn = self._cf.get()
        row = conn.execute(
            """
            SELECT id, symbol_binance, side, timeframe, strategy,
                   entry_price, executed_qty, stop_price, tp_price,
                   tp_order_id, sl_order_id, opened_at, broker, status,
                   planned_r, limit_expires_at, entry_order_id
            FROM positions
            WHERE broker = 'fund' AND symbol_binance = ? AND side = ?
            ORDER BY id DESC LIMIT 1
            """,
            (symbol_binance.upper(), side.upper()),
        ).fetchone()
        return self._row_to_open_position(row) if row else None

    def update_fund_live_fields(
        self,
        position_id: int,
        *,
        entry_price: float | None = None,
        executed_qty: float | None = None,
        stop_price: float | None = None,
        tp_price: float | None = None,
    ) -> None:
        """Breakout taramasından gelen güncel entry/qty/stop/tp."""
        sets: list[str] = []
        params: list[Any] = []
        if entry_price is not None:
            sets.append("entry_price = ?")
            params.append(float(entry_price))
        if executed_qty is not None:
            sets.append("executed_qty = ?")
            params.append(float(executed_qty))
        if stop_price is not None:
            sets.append("stop_price = ?")
            params.append(float(stop_price))
        if tp_price is not None:
            sets.append("tp_price = ?")
            params.append(float(tp_price))
        if not sets:
            return
        params.append(int(position_id))
        conn = self._cf.get()
        with conn:
            conn.execute(
                f"UPDATE positions SET {', '.join(sets)} WHERE id = ?",
                params,
            )

    def sync_fund_opens_from_breakout(
        self,
        items: list[dict[str, Any]],
        *,
        opened_at_iso: str,
    ) -> dict[str, int]:
        """
        Breakout Terminal'deki açık pozisyonları DB ile eşitle.
        Eksik olanları OPEN olarak ekler; mevcutları günceller; yanlış kapanmışları açar.
        """
        from indicator_bot.infrastructure.fund.open_sync import fund_effective_stop_tp

        inserted = updated = reactivated = 0
        conn = self._cf.get()
        max_notional = 10_000.0

        for raw in items:
            sym = str(raw.get("symbol") or "").upper()
            side = str(raw.get("side") or "").upper()
            if not sym or side not in ("LONG", "SHORT"):
                continue

            self.dedupe_fund_open_symbol_side(sym, side)

            entry_f, qty_f = sanitize_fund_live_qty(
                sym,
                entry=raw.get("entry"),
                qty=raw.get("qty"),
                size_usd=raw.get("size_usd"),
                max_notional_usdt=max_notional,
            )

            stop_f = tp_f = None
            if entry_f is not None:
                stop_f, tp_f = fund_effective_stop_tp(entry_f, side, None, None)

            active = self.find_fund_active_by_symbol_side(sym, side)
            if active is not None:
                if entry_f is None and qty_f is None:
                    continue
                strat = str(getattr(active, "strategy", None) or "")
                has_webhook_levels = (
                    strat != "breakout_live_sync"
                    and active.stop_price is not None
                    and active.tp_price is not None
                )
                self.update_fund_live_fields(
                    active.id,
                    entry_price=entry_f,
                    executed_qty=qty_f,
                    stop_price=None if has_webhook_levels else stop_f,
                    tp_price=None if has_webhook_levels else tp_f,
                )
                updated += 1
                continue

            last = self.find_last_fund_by_symbol_side(sym, side)
            if last is not None and last.status not in ("OPEN", "PENDING"):
                ok = self.activate_fund_fill(
                    last.id,
                    entry_price=entry_f or float(last.entry_price or 0),
                    executed_qty=qty_f or float(last.executed_qty or 0),
                    stop_price=stop_f or last.stop_price,
                    tp_price=tp_f or last.tp_price,
                )
                if ok:
                    reactivated += 1
                continue

            if entry_f is None or qty_f is None:
                continue
            if not _valid_fund_live_entry(sym, entry_f):
                logger.warning(
                    "sync_fund_opens skip invalid entry sym=%s entry=%s",
                    sym, entry_f,
                )
                continue

            with conn:
                cur = conn.execute(
                    """
                    INSERT INTO signals (
                        received_at, symbol_tv, side, timeframe, strategy,
                        raw_payload, accepted, rejection_reason, mode, broker
                    ) VALUES (?, ?, ?, ?, ?, ?, 1, NULL, 'fund_live_sync', 'fund')
                    """,
                    (
                        opened_at_iso,
                        sym,
                        side,
                        None,
                        "breakout_live_sync",
                        json.dumps({"source": "breakout_live_sync"}, ensure_ascii=False),
                    ),
                )
                sig_id = int(cur.lastrowid)
                conn.execute(
                    """
                    INSERT INTO positions (
                        signal_id, opened_at, symbol_binance, side, timeframe, strategy,
                        broker, entry_price, executed_qty, stop_price, tp_price,
                        status, planned_r
                    ) VALUES (?, ?, ?, ?, ?, ?, 'fund', ?, ?, ?, ?, 'OPEN', 1.0)
                    """,
                    (
                        sig_id,
                        opened_at_iso,
                        sym,
                        side,
                        None,
                        "breakout_live_sync",
                        entry_f,
                        qty_f,
                        stop_f,
                        tp_f,
                    ),
                )
            inserted += 1

        return {
            "inserted": inserted,
            "updated": updated,
            "reactivated": reactivated,
        }
