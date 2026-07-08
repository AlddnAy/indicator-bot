"""
audit/signal_sink.py testleri.

LoggingAndJsonlAuditSink iki şey yapar:
    1. Python logger'a INFO yazar.
    2. signal_log_path doluysa JSONL dosyasına 'append' eder.

tmp_path fixture'ı ile geçici dizinde dosya yazıp doğrulayacağız.
"""

from __future__ import annotations

import json

from indicator_bot.domain.signal import parse_signal_from_webhook_dict
from indicator_bot.infrastructure.audit.signal_sink import LoggingAndJsonlAuditSink


def _signal_long_fixed():
    return parse_signal_from_webhook_dict(
        {"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01}
    )


def _signal_long_risk():
    return parse_signal_from_webhook_dict(
        {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1.5}
    )


class TestAuditSink:
    def test_no_path_only_logs(self, caplog):
        """Path yoksa: dosya yazımı yok, logger çağrılır."""
        sink = LoggingAndJsonlAuditSink(None)
        sig = _signal_long_fixed()
        with caplog.at_level("INFO"):
            sink.record_received(
                received_at_iso="2026-06-12T12:00:00+00:00",
                signal=sig,
                raw_payload_keys=["islem", "sembol", "hacim"],
            )
        # Logger INFO'da bir kayıt olmalı.
        assert any("webhook alındı" in r.message for r in caplog.records)

    def test_writes_jsonl_line(self, tmp_path):
        """Path doluysa: dosyaya bir JSON satırı eklenir."""
        log_file = tmp_path / "signals.jsonl"
        sink = LoggingAndJsonlAuditSink(str(log_file))
        sig = _signal_long_fixed()
        sink.record_received(
            received_at_iso="2026-06-12T12:00:00+00:00",
            signal=sig,
            raw_payload_keys=["islem", "sembol", "hacim"],
        )
        assert log_file.exists()
        line = log_file.read_text(encoding="utf-8").strip()
        record = json.loads(line)
        assert record["received_at"] == "2026-06-12T12:00:00+00:00"
        assert record["payload"]["islem"] == "LONG"
        assert record["payload"]["sembol"] == "BTCUSDT"
        assert record["payload"]["hacim"] == 0.01
        assert record["payload"]["risk_modu"] is False
        assert record["raw_keys"] == ["islem", "sembol", "hacim"]

    def test_appends_multiple_records(self, tmp_path):
        """Aynı dosyaya iki kez yazınca iki satır olmalı (truncate değil append)."""
        log_file = tmp_path / "signals.jsonl"
        sink = LoggingAndJsonlAuditSink(str(log_file))
        sig = _signal_long_fixed()
        for _ in range(3):
            sink.record_received(
                received_at_iso="2026-06-12T12:00:00+00:00",
                signal=sig,
                raw_payload_keys=["islem"],
            )
        lines = log_file.read_text(encoding="utf-8").strip().split("\n")
        assert len(lines) == 3

    def test_risk_mode_fields_included(self, tmp_path):
        """Risk modunda stop_yuzde de payload'da olmalı."""
        log_file = tmp_path / "signals.jsonl"
        sink = LoggingAndJsonlAuditSink(str(log_file))
        sig = _signal_long_risk()
        sink.record_received(
            received_at_iso="2026-06-12T12:00:00+00:00",
            signal=sig,
            raw_payload_keys=["islem", "sembol", "stop_yuzde"],
        )
        record = json.loads(log_file.read_text(encoding="utf-8").strip())
        assert record["payload"]["risk_modu"] is True
        assert record["payload"]["stop_yuzde"] == 1.5

    def test_creates_parent_directory(self, tmp_path):
        """Path'in üst klasörü yoksa otomatik oluşturulmalı."""
        nested = tmp_path / "deep" / "nested" / "signals.jsonl"
        sink = LoggingAndJsonlAuditSink(str(nested))
        sig = _signal_long_fixed()
        sink.record_received(
            received_at_iso="2026-06-12T12:00:00+00:00",
            signal=sig,
            raw_payload_keys=["islem"],
        )
        assert nested.exists()
