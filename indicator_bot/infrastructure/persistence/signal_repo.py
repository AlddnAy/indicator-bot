"""
SignalRepositoryPort'un SQLite implementasyonu.

Sorumluluk:
    - Her gelen sinyal için bir satır yazmak (kabul + reddedilen).
    - Emir denemesi sonrasında aynı satırı güncellemek.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from indicator_bot.application.ports import SignalRepositoryPort  # noqa: F401 (port import)
from indicator_bot.domain.signal import Signal
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory

logger = logging.getLogger(__name__)


class SqliteSignalRepository:
    """
    SQLite tabanlı sinyal depolama.

    Thread güvenliği: DbConnectionFactory thread başına connection veriyor;
    bu sınıf stateless çağırılır (her metot kendi cursor'ını açar).
    """

    def __init__(self, conn_factory: DbConnectionFactory) -> None:
        self._cf = conn_factory

    def save_received(
        self,
        *,
        received_at_iso: str,
        signal: Signal | None,
        raw_payload: dict | None,
        accepted: bool,
        rejection_reason: str | None,
        mode: str | None,
        broker: str = "binance",
    ) -> int:
        """
        Yeni sinyal satırı yaz, lastrowid döner.

        - Parse başarılı (accepted=True): signal alanları doldurulur.
        - Parse başarısız (accepted=False): sadece raw_payload + rejection_reason.
        """
        # Signal nesnesinden veritabanı alanlarını çıkar (varsa).
        symbol_tv = signal.symbol_tv if signal else None
        side = signal.side.value if signal else None
        timeframe = signal.timeframe if signal else None
        strategy = signal.strategy if signal else None
        volume = signal.volume if signal else None
        stop_loss = signal.stop_loss if signal else None
        stop_yuzde = signal.stop_yuzde if signal else None
        risk_yuzde = signal.risk_yuzde if signal else None
        tp_r = signal.tp_r if signal else None

        # raw_payload'ı JSON string olarak sakla (debug + backtest için).
        # ensure_ascii=False → Türkçe karakterler okunaklı kalır.
        raw_json = json.dumps(raw_payload, ensure_ascii=False) if raw_payload else None

        conn = self._cf.get()
        with conn:
            cur = conn.execute(
                """
                INSERT INTO signals (
                    received_at, symbol_tv, side, timeframe, strategy,
                    volume, stop_loss, stop_yuzde, risk_yuzde, tp_r,
                    raw_payload, accepted, rejection_reason, mode, broker
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    received_at_iso, symbol_tv, side, timeframe, strategy,
                    volume, stop_loss, stop_yuzde, risk_yuzde, tp_r,
                    raw_json, 1 if accepted else 0, rejection_reason, mode, broker,
                ),
            )
            sid = cur.lastrowid
        logger.debug("signals.insert id=%s symbol=%s side=%s accepted=%s",
                     sid, symbol_tv, side, accepted)
        return int(sid)

    def mark_order_attempt(
        self,
        signal_id: int,
        *,
        succeeded: bool,
        error: str | None,
    ) -> None:
        """
        Mevcut sinyal satırını emir denemesi sonucu ile günceller.

        Bu metod use case içinde, broker'a emir gönderildikten hemen sonra çağrılır.
        Order_succeeded NULL kalırsa bot emir denememiş demektir (dry_run).
        """
        conn = self._cf.get()
        with conn:
            conn.execute(
                """
                UPDATE signals
                SET order_attempted = 1,
                    order_succeeded = ?,
                    order_error = ?
                WHERE id = ?
                """,
                (1 if succeeded else 0, error, signal_id),
            )
        logger.debug("signals.mark_order_attempt id=%s succeeded=%s error=%r",
                     signal_id, succeeded, error)
