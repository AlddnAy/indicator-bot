"""
persistence/ paketinin testleri — in-memory SQLite ile.

Test izolasyonu için her test kendi DbConnectionFactory'sini yaratır
(yeni :memory: → boş RAM DB).

Test grupları:
    1. Schema bootstrap (tablolar oluşur mu, foreign_keys aktif mi)
    2. SignalRepository (save_received + mark_order_attempt)
    3. PositionRepository (save_opened + list_open + close + add_event + last_event_at)
"""

from __future__ import annotations

import pytest

from indicator_bot.domain.signal import parse_signal_from_webhook_dict
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory
from indicator_bot.infrastructure.persistence.position_repo import (
    SqlitePositionRepository,
)
from indicator_bot.infrastructure.persistence.signal_repo import SqliteSignalRepository


@pytest.fixture
def factory():
    """Her test için temiz in-memory DB."""
    f = DbConnectionFactory(":memory:")
    f.get()  # bootstrap
    yield f
    f.close()


# ─────────────────────────────────────────────────────────────────────────────
# 1. Schema bootstrap
# ─────────────────────────────────────────────────────────────────────────────
class TestSchemaBootstrap:
    def test_tables_exist(self, factory):
        """Üç tablo da oluşturulmuş olmalı."""
        conn = factory.get()
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        names = {r["name"] for r in rows}
        assert "signals" in names
        assert "positions" in names
        assert "position_events" in names

    def test_foreign_keys_enabled(self, factory):
        """PRAGMA foreign_keys ON olmalı."""
        conn = factory.get()
        r = conn.execute("PRAGMA foreign_keys").fetchone()
        assert r[0] == 1

    def test_idempotent_bootstrap(self, factory):
        """get() iki kez → hata yok, aynı connection döner (disk DB için thread-local)."""
        # In-memory'de aynı shared connection.
        c1 = factory.get()
        c2 = factory.get()
        assert c1 is c2


# ─────────────────────────────────────────────────────────────────────────────
# 2. SqliteSignalRepository
# ─────────────────────────────────────────────────────────────────────────────
class TestSignalRepository:
    @pytest.fixture
    def repo(self, factory):
        return SqliteSignalRepository(factory)

    def test_save_accepted_signal_returns_id(self, repo):
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01}
        )
        sid = repo.save_received(
            received_at_iso="2026-06-15T12:00:00+00:00",
            signal=sig,
            raw_payload={"islem": "LONG"},
            accepted=True,
            rejection_reason=None,
            mode="dry_run",
        )
        assert sid > 0

    def test_save_rejected_signal(self, repo, factory):
        """Reddedilen sinyalin signal alanları None, rejection_reason dolu."""
        sid = repo.save_received(
            received_at_iso="2026-06-15T12:00:00+00:00",
            signal=None,
            raw_payload={"islem": "BAD"},
            accepted=False,
            rejection_reason="islem LONG veya SHORT olmalı",
            mode=None,
        )
        # DB'yi kontrol et.
        row = factory.get().execute(
            "SELECT accepted, rejection_reason, symbol_tv FROM signals WHERE id=?", (sid,)
        ).fetchone()
        assert row["accepted"] == 0
        assert "LONG veya SHORT" in row["rejection_reason"]
        assert row["symbol_tv"] is None

    def test_timeframe_and_strategy_stored(self, repo, factory):
        sig = parse_signal_from_webhook_dict(
            {
                "islem": "SHORT", "sembol": "ETHUSDT",
                "stop_yuzde": 1.5, "risk_yuzde": 0.5, "tp_r": 2,
                "timeframe": "5m", "strategy": "RSI-divergence",
            }
        )
        sid = repo.save_received(
            received_at_iso="2026-06-15T12:00:00+00:00",
            signal=sig,
            raw_payload=None,
            accepted=True,
            rejection_reason=None,
            mode="binance_live",
        )
        row = factory.get().execute(
            "SELECT timeframe, strategy, side FROM signals WHERE id=?", (sid,)
        ).fetchone()
        assert row["timeframe"] == "5m"
        assert row["strategy"] == "RSI-divergence"
        assert row["side"] == "SHORT"

    def test_mark_order_attempt_success(self, repo, factory):
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01}
        )
        sid = repo.save_received(
            received_at_iso="2026-06-15T12:00:00+00:00",
            signal=sig, raw_payload=None, accepted=True,
            rejection_reason=None, mode="binance_live",
        )
        repo.mark_order_attempt(sid, succeeded=True, error=None)
        row = factory.get().execute(
            "SELECT order_attempted, order_succeeded, order_error FROM signals WHERE id=?",
            (sid,),
        ).fetchone()
        assert row["order_attempted"] == 1
        assert row["order_succeeded"] == 1
        assert row["order_error"] is None

    def test_mark_order_attempt_failure(self, repo, factory):
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01}
        )
        sid = repo.save_received(
            received_at_iso="2026-06-15T12:00:00+00:00",
            signal=sig, raw_payload=None, accepted=True,
            rejection_reason=None, mode="binance_live",
        )
        repo.mark_order_attempt(sid, succeeded=False, error="Bakiye yetersiz")
        row = factory.get().execute(
            "SELECT order_attempted, order_succeeded, order_error FROM signals WHERE id=?",
            (sid,),
        ).fetchone()
        assert row["order_attempted"] == 1
        assert row["order_succeeded"] == 0
        assert row["order_error"] == "Bakiye yetersiz"


# ─────────────────────────────────────────────────────────────────────────────
# 3. SqlitePositionRepository
# ─────────────────────────────────────────────────────────────────────────────
class TestPositionRepository:
    @pytest.fixture
    def repos(self, factory):
        return SqliteSignalRepository(factory), SqlitePositionRepository(factory)

    def _make_signal(self, sig_repo):
        """Yardımcı: pozisyon için bir sinyal kaydı oluştur, id döndür."""
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01}
        )
        return sig_repo.save_received(
            received_at_iso="2026-06-15T12:00:00+00:00",
            signal=sig, raw_payload=None, accepted=True,
            rejection_reason=None, mode="binance_live",
        )

    def test_save_opened_returns_id_and_opens_event(self, repos, factory):
        sig_repo, pos_repo = repos
        sig_id = self._make_signal(sig_repo)
        pid = pos_repo.save_opened(
            signal_id=sig_id,
            opened_at_iso="2026-06-15T12:00:01+00:00",
            symbol_binance="BTCUSDT",
            side="LONG",
            timeframe="5m",
            strategy="RSI-div",
            entry_order_id=100,
            entry_price=67000.0,
            executed_qty=0.001,
            stop_price=66000.0,
            tp_price=68000.0,
            tp_order_id=101,
            sl_order_id=102,
        )
        assert pid > 0
        # Açılış olayı da düşmüş olmalı.
        events = factory.get().execute(
            "SELECT kind FROM position_events WHERE position_id=?", (pid,)
        ).fetchall()
        assert len(events) == 1
        assert events[0]["kind"] == "opened"

    def test_list_open_returns_only_open(self, repos):
        sig_repo, pos_repo = repos
        sig_id = self._make_signal(sig_repo)
        # 2 açık + 1 kapanmış pozisyon
        p1 = pos_repo.save_opened(
            signal_id=sig_id, opened_at_iso="2026-06-15T12:00:01+00:00",
            symbol_binance="BTCUSDT", side="LONG",
            timeframe="5m", strategy=None,
            entry_order_id=1, entry_price=100, executed_qty=1,
            stop_price=99, tp_price=102, tp_order_id=None, sl_order_id=None,
        )
        p2 = pos_repo.save_opened(
            signal_id=sig_id, opened_at_iso="2026-06-15T12:00:02+00:00",
            symbol_binance="ETHUSDT", side="SHORT",
            timeframe="1h", strategy="EMA",
            entry_order_id=2, entry_price=200, executed_qty=0.5,
            stop_price=205, tp_price=190, tp_order_id=None, sl_order_id=None,
        )
        # p1'i kapat.
        pos_repo.close(
            p1, closed_at_iso="2026-06-15T13:00:00+00:00",
            close_price=102.0, close_reason="TP", pnl_quote=2.0, pnl_r=2.0,
        )

        rows = pos_repo.list_open()
        ids = {r.id for r in rows}
        assert p1 not in ids
        assert p2 in ids
        # OpenPositionRow alanları doğru taşınmış mı.
        eth = [r for r in rows if r.symbol_binance == "ETHUSDT"][0]
        assert eth.side == "SHORT"
        assert eth.timeframe == "1h"
        assert eth.strategy == "EMA"
        assert eth.entry_price == 200

    def test_close_updates_status_and_writes_event(self, repos, factory):
        sig_repo, pos_repo = repos
        sig_id = self._make_signal(sig_repo)
        pid = pos_repo.save_opened(
            signal_id=sig_id, opened_at_iso="2026-06-15T12:00:01+00:00",
            symbol_binance="BTCUSDT", side="LONG",
            timeframe=None, strategy=None,
            entry_order_id=None, entry_price=100, executed_qty=1,
            stop_price=99, tp_price=102, tp_order_id=None, sl_order_id=None,
        )
        pos_repo.close(
            pid, closed_at_iso="2026-06-15T13:00:00+00:00",
            close_price=99.0, close_reason="SL", pnl_quote=-1.0, pnl_r=-1.0,
        )
        row = factory.get().execute(
            "SELECT status, close_price, pnl_r FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["status"] == "CLOSED_SL"
        assert row["close_price"] == 99.0
        assert row["pnl_r"] == -1.0
        # Kapanış event'i de var.
        events = factory.get().execute(
            "SELECT kind FROM position_events WHERE position_id=? AND kind LIKE 'closed_%'",
            (pid,),
        ).fetchall()
        assert len(events) == 1

    def test_add_event_and_last_event_at(self, repos):
        sig_repo, pos_repo = repos
        sig_id = self._make_signal(sig_repo)
        pid = pos_repo.save_opened(
            signal_id=sig_id, opened_at_iso="2026-06-15T12:00:01+00:00",
            symbol_binance="BTCUSDT", side="LONG",
            timeframe=None, strategy=None,
            entry_order_id=None, entry_price=100, executed_qty=1,
            stop_price=99, tp_price=102, tp_order_id=None, sl_order_id=None,
        )
        # Birden fazla approaching_sl event ekle.
        pos_repo.add_event(pid, at_iso="2026-06-15T12:05:00+00:00",
                           kind="approaching_sl", detail={"now": 99.3})
        pos_repo.add_event(pid, at_iso="2026-06-15T12:10:00+00:00",
                           kind="approaching_sl", detail={"now": 99.2})

        # En son uyarı 12:10 olmalı.
        last = pos_repo.last_event_at(pid, "approaching_sl")
        assert last == "2026-06-15T12:10:00+00:00"

        # Hiç gönderilmemiş kind için None döner.
        assert pos_repo.last_event_at(pid, "approaching_tp") is None

    def test_update_protection_ids_only_touches_given(self, repos):
        """Koruma nöbetçisi: sadece None olmayan kolon güncellenir, diğeri korunur."""
        sig_repo, pos_repo = repos
        sig_id = self._make_signal(sig_repo)
        pid = pos_repo.save_opened(
            signal_id=sig_id, opened_at_iso="2026-06-15T12:00:01+00:00",
            symbol_binance="XRPUSDT", side="LONG",
            timeframe=None, strategy=None,
            entry_order_id=None, entry_price=2.0, executed_qty=10,
            stop_price=1.9, tp_price=2.2,
            tp_order_id=None, sl_order_id=555,  # SL var, TP eksik
        )
        # Sadece TP id'sini güncelle → SL'ye dokunulmamalı.
        pos_repo.update_protection_ids(pid, tp_order_id=999)
        row = pos_repo.list_open()[0]
        assert row.tp_order_id == 999
        assert row.sl_order_id == 555  # değişmedi

        # Sentinel (-1) ile 'zaten korumalı' işaretle (id bilinmiyor).
        pos_repo.update_protection_ids(pid, tp_order_id=-1)
        row = pos_repo.list_open()[0]
        assert row.tp_order_id == -1

        # İkisi de None → hiçbir şey değişmemeli (no-op).
        pos_repo.update_protection_ids(pid)
        row = pos_repo.list_open()[0]
        assert row.tp_order_id == -1 and row.sl_order_id == 555