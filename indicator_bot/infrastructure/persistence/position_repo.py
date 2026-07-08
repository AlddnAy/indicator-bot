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
    ) -> int:
        """
        Yeni pozisyon satırı yaz; id döner.

        status başlangıçta 'OPEN' — tracker veya manuel kapatma değiştirir.
        """
        conn = self._cf.get()
        with conn:
            cur = conn.execute(
                """
                INSERT INTO positions (
                    signal_id, opened_at, symbol_binance, side, timeframe, strategy,
                    entry_order_id, entry_price, executed_qty,
                    stop_price, tp_price, tp_order_id, sl_order_id,
                    status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN')
                """,
                (
                    signal_id, opened_at_iso, symbol_binance, side, timeframe, strategy,
                    entry_order_id, entry_price, executed_qty,
                    stop_price, tp_price, tp_order_id, sl_order_id,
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
            },
        )
        logger.debug("positions.insert id=%s symbol=%s side=%s", pid, symbol_binance, side)
        return int(pid)

    # ─────────────────────────────────────────────────────────────────────────
    # OKUMA
    # ─────────────────────────────────────────────────────────────────────────
    def list_open(self) -> list[OpenPositionRow]:
        """
        Status='OPEN' tüm pozisyonları döner. Tracker thread bunu periyodik okur.
        """
        conn = self._cf.get()
        rows = conn.execute(
            """
            SELECT id, symbol_binance, side, timeframe, strategy,
                   entry_price, executed_qty, stop_price, tp_price,
                   tp_order_id, sl_order_id, opened_at
            FROM positions
            WHERE status = 'OPEN'
            ORDER BY opened_at ASC
            """
        ).fetchall()
        # sqlite3.Row → OpenPositionRow dataclass'a dönüşüm.
        return [
            OpenPositionRow(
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
            )
            for r in rows
        ]

    def list_closed(self, limit: int = 100) -> list[dict]:
        """
        Kapanmış (status LIKE 'CLOSED%') pozisyonları en yeni kapananlar başta
        olacak şekilde döner. Web panel "geçmiş işlemler" tablosu bunu okur.

        Her satır dict olarak döner; alan adları panelin beklediği sade isimlerdir
        (symbol/entry/exit/qty/reason ...).
        """
        conn = self._cf.get()
        rows = conn.execute(
            """
            SELECT symbol_binance, side, entry_price, close_price, executed_qty,
                   pnl_quote, pnl_r, close_reason, status, opened_at, closed_at
            FROM positions
            WHERE status LIKE 'CLOSED%'
            ORDER BY closed_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        # sqlite3.Row → panel dostu sözlük. Anahtarları panelin beklediği isimlere çeviriyoruz.
        return [
            {
                "symbol": r["symbol_binance"],
                "side": r["side"],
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

    def pnl_summary(self) -> dict:
        """
        Kapanmış işlemlerin PnL özeti — panel üstündeki kart için.

        Rolling window'ları (24s / 7g / 30g) Python tarafında hesaplıyoruz:
        closed_at ISO-8601 TEXT olduğundan SQLite datetime() ile uyum riskine
        girmeden datetime.fromisoformat ile güvenli parse ediyoruz.
        """
        from datetime import datetime, timedelta, timezone

        conn = self._cf.get()
        rows = conn.execute(
            """
            SELECT pnl_quote, closed_at
            FROM positions
            WHERE status LIKE 'CLOSED%' AND pnl_quote IS NOT NULL
            """
        ).fetchall()

        # Şu anki zaman (UTC) — pencere sınırlarını buradan geri sayarız.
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

            # closed_at'i parse et; bozuk/eksikse pencere toplamlarına katma.
            closed_at = self._parse_dt(r["closed_at"])
            if closed_at is None:
                continue
            if closed_at >= win_24h:
                last_24h += pnl
            if closed_at >= win_7d:
                last_7d += pnl
            if closed_at >= win_30d:
                last_30d += pnl

        # win_rate: yalnızca kâr/zarar net olan işlemler üzerinden yüzde (payda 0 → 0.0).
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

    def close_open_by_symbol(
        self,
        symbol_binance: str,
        *,
        closed_at_iso: str,
        close_reason: str,
    ) -> int:
        """
        Bir sembolün TÜM açık (status='OPEN') pozisyonlarını kapat (reverse için).
        PnL hesaplanmaz (ters sinyalle erken kapatma); sadece status güncellenir.
        Returns: kapatılan pozisyon sayısı.
        """
        conn = self._cf.get()
        rows = conn.execute(
            "SELECT id FROM positions WHERE symbol_binance=? AND status='OPEN'",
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
            logger.debug("close_open_by_symbol %s → %s pozisyon kapatıldı", symbol_binance, count)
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
