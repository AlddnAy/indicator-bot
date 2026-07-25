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
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory

logger = logging.getLogger(__name__)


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
                   broker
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
        return [
            {
                "id": r["id"],
                "symbol": r["symbol_binance"],
                "side": r["side"],
                "broker": r["broker"] or "binance",
                "entry": r["entry_price"],
                "exit": r["close_price"],
                "qty": r["executed_qty"],
                "pnl_quote": r["pnl_quote"],
                "pnl_r": r["pnl_r"],
                "reason": r["close_reason"],
                "status": r["status"],
                "opened_at": r["opened_at"],
                "closed_at": r["closed_at"],
            }
            for r in rows
        ]

    def count_closed(
        self,
        broker: str | None = None,
        *,
        include_cancelled: bool = True,
        closed_since: str | None = None,
        opened_since: str | None = None,
    ) -> int:
        """Filtrelere uyan kapanmış işlem sayısı."""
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
            SELECT pnl_quote, closed_at, close_reason, status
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
