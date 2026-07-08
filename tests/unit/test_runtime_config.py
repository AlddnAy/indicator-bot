"""
RuntimeConfig (canlı ayar deposu) + use case kapıları/varsayılan doldurma testleri.
"""

from __future__ import annotations

import os

import pytest

from indicator_bot.application.settings import Settings
from indicator_bot.application.use_cases.process_incoming_signal import (
    ProcessIncomingSignalUseCase,
)
from indicator_bot.infrastructure.runtime_config import DEFAULTS, RuntimeConfig
from indicator_bot.infrastructure.stub_executor import StubOrderExecutor


# ─────────────────────────────────────────────────────────────────────────────
# RuntimeConfig
# ─────────────────────────────────────────────────────────────────────────────
class TestRuntimeConfig:
    def test_defaults_when_no_file(self, tmp_path):
        rc = RuntimeConfig(str(tmp_path / "rc.json"))
        cfg = rc.get()
        assert cfg["trading_enabled"] is True
        assert cfg["futures_leverage"] == DEFAULTS["futures_leverage"]
        # get() dosya OLUŞTURMAMALI (test yan etkisi yok).
        assert not os.path.exists(tmp_path / "rc.json")

    def test_seed_overrides_default(self, tmp_path):
        rc = RuntimeConfig(str(tmp_path / "rc.json"), seed={"futures_leverage": 10})
        assert rc.get()["futures_leverage"] == 10

    def test_update_persists_and_reloads(self, tmp_path):
        path = str(tmp_path / "rc.json")
        rc = RuntimeConfig(path)
        rc.update({"futures_leverage": 7, "default_risk_yuzde": 5})
        assert os.path.exists(path)
        # Yeni instance dosyadan okumalı.
        rc2 = RuntimeConfig(path)
        assert rc2.get()["futures_leverage"] == 7
        assert rc2.get()["default_risk_yuzde"] == 5

    def test_update_clamps_bounds(self, tmp_path):
        rc = RuntimeConfig(str(tmp_path / "rc.json"))
        out = rc.update({"futures_leverage": 999, "default_risk_yuzde": 500})
        assert out["futures_leverage"] == 125     # üst sınır
        assert out["default_risk_yuzde"] == 100.0  # üst sınır

    def test_update_bool_coercion(self, tmp_path):
        rc = RuntimeConfig(str(tmp_path / "rc.json"))
        out = rc.update({"trading_enabled": "false", "allow_short": "on"})
        assert out["trading_enabled"] is False
        assert out["allow_short"] is True

    def test_unknown_keys_ignored(self, tmp_path):
        rc = RuntimeConfig(str(tmp_path / "rc.json"))
        out = rc.update({"hacker": "x", "futures_leverage": 3})
        assert "hacker" not in out
        assert out["futures_leverage"] == 3


# ─────────────────────────────────────────────────────────────────────────────
# Use case kapıları (gate) + varsayılan doldurma
# ─────────────────────────────────────────────────────────────────────────────
class _FakeAudit:
    def record_received(self, **kw):
        pass


def _uc(rc: RuntimeConfig) -> ProcessIncomingSignalUseCase:
    """Dry-run modunda use case (gerçek emir yok)."""
    return ProcessIncomingSignalUseCase(
        settings=Settings(enable_binance=False),
        audit=_FakeAudit(),
        order_executor=StubOrderExecutor(),
        runtime_config=rc,
    )


class TestRuntimeGating:
    def test_trading_disabled_blocks(self, tmp_path):
        rc = RuntimeConfig(str(tmp_path / "rc.json"))
        rc.update({"trading_enabled": False})
        body, status = _uc(rc).execute({"islem": "LONG", "sembol": "BTCUSDT"})
        assert status == 200
        assert body["ok"] is False and body["blocked"] is True

    def test_short_blocked_when_disabled(self, tmp_path):
        rc = RuntimeConfig(str(tmp_path / "rc.json"))
        rc.update({"allow_short": False})
        body, _ = _uc(rc).execute({"islem": "SHORT", "sembol": "BTCUSDT"})
        assert body.get("blocked") is True
        # LONG ise geçmeli.
        body2, _ = _uc(rc).execute({"islem": "LONG", "sembol": "BTCUSDT"})
        assert body2["ok"] is True

    def test_minimal_signal_filled_with_defaults(self, tmp_path):
        """Sadece {islem, sembol} → panel varsayılanları ile risk modu."""
        rc = RuntimeConfig(str(tmp_path / "rc.json"))
        rc.update({"default_stop_yuzde": 2, "default_risk_yuzde": 10, "default_tp_r": 3})
        body, status = _uc(rc).execute({"islem": "LONG", "sembol": "BTCUSDT"})
        assert status == 200 and body["ok"] is True
        sig = body["signal"]
        assert sig["risk_modu"] is True
        assert sig["stop_yuzde"] == 2
        assert sig["risk_yuzde"] == 10
        assert sig["tp_r"] == 3

    def test_explicit_volume_not_overridden(self, tmp_path):
        """Sabit hacim gelirse panel varsayılanları KARIŞMAZ (risk moduna çevirmez)."""
        rc = RuntimeConfig(str(tmp_path / "rc.json"))
        body, _ = _uc(rc).execute({"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01})
        assert body["signal"]["risk_modu"] is False


class TestRiskFromPanelWithStop:
    """İndikatör stop_loss verse bile risk_yuzde panel'den gelmeli (alarm'dan silinince)."""

    def test_stop_loss_signal_uses_panel_risk(self, tmp_path):
        from indicator_bot.infrastructure.runtime_config import RuntimeConfig
        rc = RuntimeConfig(str(tmp_path / "rc.json"))
        rc.update({"default_risk_yuzde": 5})
        # Alarm: stop_loss + take_profit var ama risk_yuzde YOK (kullanıcı sildi)
        body, st = _uc(rc).execute(
            {"islem": "LONG", "sembol": "BNBUSDT", "stop_loss": 500, "take_profit": 520}
        )
        assert st == 200 and body["ok"] is True
        assert body["signal"]["risk_yuzde"] == 5  # panel %5, domain %1 değil

    def test_explicit_risk_in_webhook_still_wins(self, tmp_path):
        """Webhook'ta risk_yuzde açıkça varsa o kullanılır (panel'i ezmez)."""
        from indicator_bot.infrastructure.runtime_config import RuntimeConfig
        rc = RuntimeConfig(str(tmp_path / "rc.json"))
        rc.update({"default_risk_yuzde": 5})
        body, _ = _uc(rc).execute(
            {"islem": "LONG", "sembol": "BNBUSDT", "stop_loss": 500, "risk_yuzde": 8}
        )
        assert body["signal"]["risk_yuzde"] == 8
