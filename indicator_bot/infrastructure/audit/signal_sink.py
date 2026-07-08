"""
SignalAuditPort implementasyonu: Python logging + isteğe bağlı JSON Lines dosyası.

Neyi burada değiştirirsin:
    - Veritabanına yazmak için aynı port'u başka bir sınıfta implement et
      (ör. PostgresSignalAuditSink) ve factory'de değiştir.
"""

from __future__ import annotations

import json
import logging
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from indicator_bot.domain.signal import Signal

logger = logging.getLogger(__name__)


class LoggingAndJsonlAuditSink:
    """
    record_received:
        1) INFO seviyesinde konsola yazar
        2) Settings.signal_log_path doluysa satır satır JSON ekler
    """

    def __init__(self, signal_log_path: str | None) -> None:
        self._path = signal_log_path

    def record_received(
        self,
        *,
        received_at_iso: str,
        signal: "Signal",
        raw_payload_keys: list[str],
    ) -> None:
        payload: dict = {
            "islem": signal.side.value,
            "sembol": signal.symbol_tv,
            "hacim": signal.volume,
            "risk_modu": signal.uses_risk_sizing(),
        }
        if signal.stop_loss is not None:
            payload["stop_loss"] = signal.stop_loss
        if signal.stop_yuzde is not None:
            payload["stop_yuzde"] = signal.stop_yuzde
        logger.info("webhook alındı: %s", payload)

        if not self._path:
            return

        record = {
            "received_at": received_at_iso,
            "payload": payload,
            "raw_keys": raw_payload_keys,
        }
        line = json.dumps(record, ensure_ascii=False) + "\n"
        parent = os.path.dirname(os.path.abspath(self._path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(self._path, "a", encoding="utf-8") as fh:
            fh.write(line)
