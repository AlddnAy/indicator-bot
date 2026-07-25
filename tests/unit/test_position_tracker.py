"""
position_tracker/tracker.py için tek-tick davranış testleri.

Thread çalıştırmak yerine `_tick()`'i direkt çağırıyoruz — daha hızlı,
deterministic. Test'te:
    - DB'ye 1 açık pozisyon koyup
    - Fake price_fetcher ve fake notifier inject edip
    - _tick() çağırıp DB'deki event'leri ve notifier çağrılarını doğrularız.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from indicator_bot.application.settings import Settings
from indicator_bot.domain.signal import parse_signal_from_webhook_dict
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory
from indicator_bot.infrastructure.persistence.position_repo import (
    SqlitePositionRepository,
)
from indicator_bot.infrastructure.persistence.signal_repo import SqliteSignalRepository
from indicator_bot.application.ports import OpenPositionRow
from indicator_bot.infrastructure.position_tracker.tracker import (
    PositionTracker,
    _format_close_message,
    _is_cooldown_active,
)


@pytest.fixture
def db_setup():
    """In-memory DB + bir açık LONG BTCUSDT pozisyon hazırla."""
    factory = DbConnectionFactory(":memory:")
    factory.get()
    sig_repo = SqliteSignalRepository(factory)
    pos_repo = SqlitePositionRepository(factory)

    sig = parse_signal_from_webhook_dict(
        {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1, "risk_yuzde": 1}
    )
    sig_id = sig_repo.save_received(
        received_at_iso="2026-06-15T12:00:00+00:00",
        signal=sig, raw_payload=None, accepted=True,
        rejection_reason=None, mode="binance_live",
    )
    pos_id = pos_repo.save_opened(
        signal_id=sig_id,
        opened_at_iso="2026-06-15T12:00:01+00:00",
        symbol_binance="BTCUSDT",
        side="LONG",
        timeframe="5m",
        strategy=None,
        entry_order_id=100,
        entry_price=100.0,
        executed_qty=1.0,
        stop_price=99.0,
        tp_price=102.0,
        tp_order_id=101,
        sl_order_id=102,
    )
    return factory, pos_repo, pos_id


def _base_settings(**overrides) -> Settings:
    """
    Tracker testleri için makul varsayılan ayarlar.
    overrides aynı anahtarı taşıyorsa onun değeri kazanır (varsayılan üzerine yazar).
    """
    defaults = dict(
        enable_binance=True,
        binance_base_url="https://api.binance.com",
        position_tracker_interval_seconds=15,
        approach_threshold_pct=0.5,
        alert_cooldown_minutes=30,
        alert_startup_grace_minutes=0,
        telegram_bot_token=None,  # bilinçli kapalı → notifier çağrılmasın
        telegram_chat_id=None,
    )
    # overrides ile birleştir; aynı anahtar varsa overrides kazanır.
    defaults.update(overrides)
    return Settings(**defaults)


# ─────────────────────────────────────────────────────────────────────────────
# _is_cooldown_active yardımcısı
# ─────────────────────────────────────────────────────────────────────────────
class TestCooldown:
    def test_no_last_event_means_not_active(self):
        now = datetime.now(timezone.utc)
        assert _is_cooldown_active(None, 30, now) is False

    def test_recent_event_within_cooldown(self):
        now = datetime.now(timezone.utc)
        last = (now - timedelta(minutes=5)).isoformat()
        assert _is_cooldown_active(last, 30, now) is True

    def test_old_event_outside_cooldown(self):
        now = datetime.now(timezone.utc)
        last = (now - timedelta(minutes=60)).isoformat()
        assert _is_cooldown_active(last, 30, now) is False

    def test_invalid_iso_returns_false(self):
        """Bozuk format → güvenlik için False (uyarı geçer)."""
        now = datetime.now(timezone.utc)
        assert _is_cooldown_active("not-a-date", 30, now) is False


class TestStartupGrace:
    def test_grace_suppresses_proximity_alert(self, db_setup):
        factory, repo, pid = db_setup
        tracker = PositionTracker(
            _base_settings(alert_startup_grace_minutes=10),
            repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 99.3},
            notifier=lambda **kw: True,
        )
        tracker.start()
        tracker._tick()
        rows = factory.get().execute(
            "SELECT kind FROM position_events WHERE position_id=? AND kind='approaching_sl'",
            (pid,),
        ).fetchall()
        assert len(rows) == 0

    def test_grace_expired_allows_proximity_alert(self, db_setup):
        factory, repo, pid = db_setup
        tracker = PositionTracker(
            _base_settings(alert_startup_grace_minutes=10),
            repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 99.3},
            notifier=lambda **kw: True,
        )
        tracker.start()
        tracker._tracker_started_at = datetime.now(timezone.utc) - timedelta(minutes=11)
        tracker._tick()
        rows = factory.get().execute(
            "SELECT kind FROM position_events WHERE position_id=? AND kind='approaching_sl'",
            (pid,),
        ).fetchall()
        assert len(rows) == 1


# ─────────────────────────────────────────────────────────────────────────────
# Tek tick davranışı
# ─────────────────────────────────────────────────────────────────────────────
class TestTrackerTick:
    def test_no_open_positions_does_nothing(self):
        """Açık pozisyon yoksa fetcher çağrılmaz."""
        factory = DbConnectionFactory(":memory:")
        factory.get()
        repo = SqlitePositionRepository(factory)
        calls: list = []

        def fake_fetch(base, syms):
            calls.append(("fetch", list(syms)))
            return {}

        tracker = PositionTracker(
            _base_settings(), repo,
            price_fetcher=fake_fetch,
            notifier=lambda **kw: True,
        )
        tracker._tick()
        assert calls == [], "Açık pozisyon yokken fetch çağrılmamalı"

    def test_approaching_sl_triggers_event(self, db_setup):
        """SL yakın bir fiyat geldiğinde event yazılır."""
        factory, repo, pid = db_setup
        # Fiyat 99.3 → SL=99'a %0.3 yakın → approaching_sl
        tracker = PositionTracker(
            _base_settings(), repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 99.3},
            notifier=lambda **kw: True,
        )
        tracker._tick()
        # Event tablosunda 'approaching_sl' var mı?
        rows = factory.get().execute(
            "SELECT kind FROM position_events WHERE position_id=? AND kind='approaching_sl'",
            (pid,),
        ).fetchall()
        assert len(rows) == 1

    def test_cooldown_prevents_duplicate_event(self, db_setup):
        """Aynı tick'i iki kez çalıştırınca bölge-giriş mantığı tek event."""
        factory, repo, pid = db_setup
        tracker = PositionTracker(
            _base_settings(alert_cooldown_minutes=30), repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 99.3},
            notifier=lambda **kw: True,
        )
        tracker._tick()
        tracker._tick()  # hâlâ SL bölgesinde → ikinci uyarı yok
        rows = factory.get().execute(
            "SELECT id FROM position_events WHERE position_id=? AND kind='approaching_sl'",
            (pid,),
        ).fetchall()
        assert len(rows) == 1, "Bölgede kalırken ikinci approaching_sl gitmemeli"

    def test_safe_zone_no_event(self, db_setup):
        """Fiyat güvenli bölgede → event yazılmaz."""
        factory, repo, pid = db_setup
        tracker = PositionTracker(
            _base_settings(), repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 100.5},
            notifier=lambda **kw: True,
        )
        tracker._tick()
        rows = factory.get().execute(
            "SELECT kind FROM position_events WHERE position_id=? AND kind != 'opened'",
            (pid,),
        ).fetchall()
        assert len(rows) == 0

    def test_notifier_called_when_telegram_configured(self, db_setup):
        """Telegram token + chat varsa notifier çağrılır."""
        factory, repo, pid = db_setup
        sent: list = []

        def fake_notifier(*, bot_token, chat_id, text):
            sent.append((bot_token, chat_id, text))
            return True

        s = _base_settings(
            telegram_bot_token="TOKEN",
            telegram_chat_id="123",
        )
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 99.3},
            notifier=fake_notifier,
        )
        tracker._tick()
        assert len(sent) == 1
        assert "BTCUSDT" in sent[0][2]
        assert "stop bölgesinde" in sent[0][2]

    def test_price_fetch_failure_skipped(self, db_setup):
        """Fiyat fetcher boş dönerse tick atlanır."""
        factory, repo, pid = db_setup
        tracker = PositionTracker(
            _base_settings(), repo,
            price_fetcher=lambda base, syms: {},
            notifier=lambda **kw: True,
        )
        tracker._tick()
        # Açılış event'i hariç hiçbir event yok.
        rows = factory.get().execute(
            "SELECT kind FROM position_events WHERE position_id=? AND kind != 'opened'",
            (pid,),
        ).fetchall()
        assert len(rows) == 0


# ─────────────────────────────────────────────────────────────────────────────
# FUTURES kapanış algılama — pozisyon miktarı 0 olunca kapanır (pozisyon-bazlı)
# ─────────────────────────────────────────────────────────────────────────────
class TestFuturesClosureDetection:
    def test_position_zero_closes_as_tp(self, db_setup):
        """Pozisyon 0 + fiyat TP'ye yakın → CLOSED_TP."""
        factory, repo, pid = db_setup  # pozisyon: entry=100, stop=99, tp=102
        s = _base_settings(binance_api_key="K", binance_api_secret="S")
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 102.0},  # TP'ye yakın
            notifier=lambda **kw: True,
            position_amt_fn=lambda settings, sym: 0.0,  # pozisyon kapalı
        )
        tracker._tick()
        row = factory.get().execute(
            "SELECT status, close_reason FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["status"] == "CLOSED_TP"
        assert repo.list_open() == []

    def test_position_zero_closes_as_sl(self, db_setup):
        """Pozisyon 0 + fiyat SL'ye yakın → CLOSED_SL."""
        factory, repo, pid = db_setup
        s = _base_settings(binance_api_key="K", binance_api_secret="S")
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 99.0},  # SL'ye yakın
            notifier=lambda **kw: True,
            position_amt_fn=lambda settings, sym: 0.0,
        )
        tracker._tick()
        row = factory.get().execute(
            "SELECT status, close_reason FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["status"] == "CLOSED_SL"

    def test_position_still_open_no_closure(self, db_setup):
        """Pozisyon miktarı != 0 → açık kalır."""
        factory, repo, pid = db_setup
        s = _base_settings(binance_api_key="K", binance_api_secret="S")
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 100.5},
            notifier=lambda **kw: True,
            position_amt_fn=lambda settings, sym: 0.001,  # hâlâ açık
        )
        tracker._tick()
        row = factory.get().execute(
            "SELECT status FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["status"] == "OPEN"

    def test_closure_detected_even_when_price_unavailable(self, db_setup):
        """
        KRİTİK: Fiyat çekilemese bile (price_fetcher boş) futures kapanışı
        algılanmalı. Eskiden 'if not prices: return' tüm tick'i atlıyordu →
        kapanış bildirimi hiç gitmiyordu.
        """
        factory, repo, pid = db_setup
        s = _base_settings(binance_api_key="K", binance_api_secret="S")
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {},  # fiyat YOK (price_poller hatası)
            notifier=lambda **kw: True,
            position_amt_fn=lambda settings, sym: 0.0,  # pozisyon kapanmış
        )
        tracker._tick()
        row = factory.get().execute(
            "SELECT status FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["status"].startswith("CLOSED"), "fiyat olmasa da kapanış algılanmalı"

    def test_position_query_error_skips(self, db_setup):
        """Pozisyon sorgusu None (hata) → bu turu atla, açık kalır."""
        factory, repo, pid = db_setup
        s = _base_settings(binance_api_key="K", binance_api_secret="S")
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 100.5},
            notifier=lambda **kw: True,
            position_amt_fn=lambda settings, sym: None,  # sorgu hatası
        )
        tracker._tick()
        row = factory.get().execute(
            "SELECT status FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["status"] == "OPEN"


# ─────────────────────────────────────────────────────────────────────────────
# Kapanış algılama — TP/SL emirleri FILLED olunca pozisyon kapanır
# ─────────────────────────────────────────────────────────────────────────────
class TestClosureDetection:
    def test_tp_filled_closes_position_with_pnl(self, db_setup):
        """TP leg (101) FILLED → CLOSED_TP + doğru PnL."""
        factory, repo, pid = db_setup

        def fake_query(settings, symbol, order_id):
            # TP leg dolmuş (102 USDT'den 1 birim), SL leg iptal olmuş.
            if order_id == 101:
                return {"status": "FILLED", "executedQty": "1.0",
                        "cummulativeQuoteQty": "102.0"}
            return {"status": "EXPIRED"}

        s = _base_settings(binance_api_key="K", binance_api_secret="S")
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 102.0},
            notifier=lambda **kw: True,
            order_query=fake_query,
        )
        tracker._tick()

        row = factory.get().execute(
            "SELECT status, close_reason, close_price, pnl_quote, pnl_r "
            "FROM positions WHERE id=?", (pid,),
        ).fetchone()
        assert row["status"] == "CLOSED_TP"
        assert row["close_reason"] == "TP"
        assert row["close_price"] == pytest.approx(102.0)
        assert row["pnl_quote"] == pytest.approx(2.0)   # (102-100)*1
        assert row["pnl_r"] == pytest.approx(2.0)        # (102-100)/(100-99)
        # Artık açık pozisyon listesinde yok.
        assert repo.list_open() == []

    def test_sl_filled_closes_position_negative_pnl(self, db_setup):
        """SL leg (102) FILLED → CLOSED_SL + negatif PnL."""
        factory, repo, pid = db_setup

        def fake_query(settings, symbol, order_id):
            if order_id == 101:
                return {"status": "EXPIRED"}     # TP iptal
            if order_id == 102:
                return {"status": "FILLED", "executedQty": "1.0",
                        "cummulativeQuoteQty": "99.0"}
            return None

        s = _base_settings(binance_api_key="K", binance_api_secret="S")
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 99.0},
            notifier=lambda **kw: True,
            order_query=fake_query,
        )
        tracker._tick()

        row = factory.get().execute(
            "SELECT status, close_reason, close_price, pnl_quote, pnl_r "
            "FROM positions WHERE id=?", (pid,),
        ).fetchone()
        assert row["status"] == "CLOSED_SL"
        assert row["close_price"] == pytest.approx(99.0)
        assert row["pnl_quote"] == pytest.approx(-1.0)   # (99-100)*1
        assert row["pnl_r"] == pytest.approx(-1.0)        # (99-100)/(100-99)

    def test_orders_not_filled_keeps_open(self, db_setup):
        """İki leg de NEW → pozisyon açık kalır, kapanış event'i yok."""
        factory, repo, pid = db_setup

        def fake_query(settings, symbol, order_id):
            return {"status": "NEW"}

        s = _base_settings(binance_api_key="K", binance_api_secret="S")
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 100.5},  # güvenli bölge
            notifier=lambda **kw: True,
            order_query=fake_query,
        )
        tracker._tick()

        row = factory.get().execute(
            "SELECT status FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["status"] == "OPEN"
        assert len(repo.list_open()) == 1

    def test_no_query_when_keys_absent(self, db_setup):
        """API anahtarı yoksa order_query HİÇ çağrılmaz (dry-run güvenliği)."""
        factory, repo, pid = db_setup
        calls: list = []

        def fake_query(settings, symbol, order_id):
            calls.append(order_id)
            return {"status": "FILLED"}

        # _base_settings anahtar koymaz → sorgu atlanmalı.
        s = _base_settings()
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 100.5},
            notifier=lambda **kw: True,
            order_query=fake_query,
        )
        tracker._tick()
        assert calls == [], "Anahtar yokken order sorgusu yapılmamalı"


# ─────────────────────────────────────────────────────────────────────────────
# Stagnant (uzun süredir stop bölgesinde) + SL bölgesi giriş/çıkış takibi
# ─────────────────────────────────────────────────────────────────────────────
class TestStagnantNearSl:
    def test_stagnant_emitted_after_threshold(self, db_setup):
        """20 dk önce bölgeye girilmişse (eşik 15) → stagnant_near_sl uyarısı."""
        factory, repo, pid = db_setup
        past = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
        repo.add_event(pid, at_iso=past, kind="sl_zone_enter", detail=None)

        s = _base_settings(stagnant_near_sl_minutes=15)
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 99.3},  # SL bölgesi
            notifier=lambda **kw: True,
        )
        tracker._tick()
        rows = factory.get().execute(
            "SELECT kind FROM position_events WHERE position_id=? AND kind='stagnant_near_sl'",
            (pid,),
        ).fetchall()
        assert len(rows) == 1

    def test_stagnant_not_emitted_before_threshold(self, db_setup):
        """5 dk önce girilmiş (eşik 15) → stagnant henüz tetiklenmez."""
        factory, repo, pid = db_setup
        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        repo.add_event(pid, at_iso=past, kind="sl_zone_enter", detail=None)

        s = _base_settings(stagnant_near_sl_minutes=15)
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 99.3},
            notifier=lambda **kw: True,
        )
        tracker._tick()
        rows = factory.get().execute(
            "SELECT kind FROM position_events WHERE position_id=? AND kind='stagnant_near_sl'",
            (pid,),
        ).fetchall()
        assert len(rows) == 0

    def test_zone_enter_then_exit_recorded(self, db_setup):
        """Bölgeye girip çıkınca sl_zone_enter + sl_zone_exit işaretlenir."""
        factory, repo, pid = db_setup
        price = {"v": 99.3}  # önce SL bölgesi

        tracker = PositionTracker(
            _base_settings(), repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": price["v"]},
            notifier=lambda **kw: True,
        )
        tracker._tick()         # bölgeye giriş
        price["v"] = 100.5      # güvenli bölgeye çık
        tracker._tick()         # bölgeden çıkış

        enters = factory.get().execute(
            "SELECT id FROM position_events WHERE position_id=? AND kind='sl_zone_enter'",
            (pid,),
        ).fetchall()
        exits = factory.get().execute(
            "SELECT id FROM position_events WHERE position_id=? AND kind='sl_zone_exit'",
            (pid,),
        ).fetchall()
        assert len(enters) == 1
        assert len(exits) == 1


# ─────────────────────────────────────────────────────────────────────────────
# PnL hesabı (saf static method) + kapanış mesajı formatı
# ─────────────────────────────────────────────────────────────────────────────
def _row(side, entry, stop, qty):
    """Test için minimal OpenPositionRow üret."""
    return OpenPositionRow(
        id=1, symbol_binance="BTCUSDT", side=side, timeframe=None, strategy=None,
        entry_price=entry, executed_qty=qty, stop_price=stop, tp_price=None,
        tp_order_id=1, sl_order_id=2, opened_at="2026-06-15T12:00:00+00:00",
    )


class TestComputePnl:
    def test_long_profit(self):
        q, r = PositionTracker._compute_pnl(_row("LONG", 100.0, 98.0, 2.0), 104.0, "TP")
        assert q == pytest.approx(8.0)   # (104-100)*2
        assert r == pytest.approx(2.0)   # (104-100)/(100-98)

    def test_short_profit(self):
        q, r = PositionTracker._compute_pnl(_row("SHORT", 100.0, 102.0, 2.0), 96.0, "TP")
        assert q == pytest.approx(8.0)   # (100-96)*2
        assert r == pytest.approx(2.0)   # (100-96)/(102-100)

    def test_missing_close_price_returns_none(self):
        q, r = PositionTracker._compute_pnl(_row("LONG", 100.0, 98.0, 2.0), None, "TP")
        assert q is None and r is None

    def test_missing_stop_no_r(self):
        q, r = PositionTracker._compute_pnl(_row("LONG", 100.0, None, 2.0), 104.0, "TP")
        assert q == pytest.approx(8.0)
        assert r is None


class TestCloseMessage:
    def test_tp_message(self):
        msg = _format_close_message(
            symbol="BTCUSDT", side="LONG", reason="TP",
            close_price=102.0, pnl_quote=2.0, pnl_r=2.0,
        )
        assert "✅" in msg and "TP ile kapandı" in msg and "+2.00R" in msg

    def test_sl_message(self):
        msg = _format_close_message(
            symbol="ETHUSDT", side="SHORT", reason="SL",
            close_price=3550.0, pnl_quote=-5.1, pnl_r=-1.0,
        )
        assert "🛑" in msg and "SL ile kapandı" in msg and "-1.00R" in msg


# ─────────────────────────────────────────────────────────────────────────────
# KORUMA NÖBETÇİSİ — eksik TP/SL emirlerini her tick'te kurmaya çalış
# ─────────────────────────────────────────────────────────────────────────────
class TestProtectionGuard:
    @pytest.fixture
    def db_missing_tp(self):
        """In-memory DB + TP'si EKSİK (tp_order_id=None) bir açık LONG pozisyon."""
        factory = DbConnectionFactory(":memory:")
        factory.get()
        sig_repo = SqliteSignalRepository(factory)
        pos_repo = SqlitePositionRepository(factory)
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "XRPUSDT", "stop_yuzde": 1, "risk_yuzde": 1}
        )
        sig_id = sig_repo.save_received(
            received_at_iso="2026-06-15T12:00:00+00:00",
            signal=sig, raw_payload=None, accepted=True,
            rejection_reason=None, mode="binance_live",
        )
        pid = pos_repo.save_opened(
            signal_id=sig_id, opened_at_iso="2026-06-15T12:00:01+00:00",
            symbol_binance="XRPUSDT", side="LONG",
            timeframe="5m", strategy=None,
            entry_order_id=100, entry_price=2.0, executed_qty=10.0,
            stop_price=1.9, tp_price=2.2,
            tp_order_id=None, sl_order_id=502,  # TP eksik, SL var
        )
        return factory, pos_repo, pid

    def test_guard_fills_missing_tp(self, db_missing_tp):
        """TP eksik → ensure_protection_fn çağrılır, dönen id DB'ye yazılır."""
        factory, repo, pid = db_missing_tp
        calls: list = []

        def fake_ensure(row, need_tp, need_sl):
            calls.append((row.id, need_tp, need_sl))
            return {"tp_id": 7777, "sl_id": None, "tp_done": True, "sl_done": True}

        s = _base_settings(binance_api_key="K", binance_api_secret="S")
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"XRPUSDT": 2.05},  # güvenli bölge
            notifier=lambda **kw: True,
            position_amt_fn=lambda settings, sym: 10.0,  # hâlâ açık
            ensure_protection_fn=fake_ensure,
        )
        tracker._tick()
        # fn yalnızca TP için çağrıldı (need_tp=True, need_sl=False).
        assert calls == [(pid, True, False)]
        # DB'ye yeni TP id yazıldı.
        row = factory.get().execute(
            "SELECT tp_order_id, sl_order_id FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["tp_order_id"] == 7777
        assert row["sl_order_id"] == 502  # değişmedi

    def test_guard_sentinel_when_already_protected(self, db_missing_tp):
        """tp_done=True ama id None ('zaten var') → -1 sentinel yazılır (tekrar denenmez)."""
        factory, repo, pid = db_missing_tp

        def fake_ensure(row, need_tp, need_sl):
            return {"tp_id": None, "sl_id": None, "tp_done": True, "sl_done": True}

        s = _base_settings(binance_api_key="K", binance_api_secret="S")
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"XRPUSDT": 2.05},
            notifier=lambda **kw: True,
            position_amt_fn=lambda settings, sym: 10.0,
            ensure_protection_fn=fake_ensure,
        )
        tracker._tick()
        row = factory.get().execute(
            "SELECT tp_order_id FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["tp_order_id"] == -1  # 'zaten korumalı, id bilinmiyor'

    def test_guard_not_called_when_protection_complete(self, db_setup):
        """TP+SL id'leri zaten dolu → ensure_protection_fn HİÇ çağrılmaz."""
        factory, repo, pid = db_setup  # tp_order_id=101, sl_order_id=102
        calls: list = []

        def fake_ensure(row, need_tp, need_sl):
            calls.append(row.id)
            return {}

        s = _base_settings(binance_api_key="K", binance_api_secret="S")
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"BTCUSDT": 100.5},
            notifier=lambda **kw: True,
            position_amt_fn=lambda settings, sym: 1.0,  # açık
            ensure_protection_fn=fake_ensure,
        )
        tracker._tick()
        assert calls == [], "Koruma tamsa nöbetçi çağrılmamalı"

    def test_guard_does_not_break_closure(self, db_missing_tp):
        """Pozisyon kapanmışsa (amt=0) önce kapanış işlenir; nöbetçi tetiklenmez."""
        factory, repo, pid = db_missing_tp
        calls: list = []

        def fake_ensure(row, need_tp, need_sl):
            calls.append(row.id)
            return {}

        s = _base_settings(binance_api_key="K", binance_api_secret="S")
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"XRPUSDT": 2.2},
            notifier=lambda **kw: True,
            position_amt_fn=lambda settings, sym: 0.0,  # kapanmış
            ensure_protection_fn=fake_ensure,
        )
        tracker._tick()
        row = factory.get().execute(
            "SELECT status FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["status"].startswith("CLOSED")
        assert calls == [], "Kapanan pozisyon için nöbetçi çağrılmamalı"

    def test_guard_survives_fn_exception(self, db_missing_tp):
        """ensure_protection_fn patlasa bile tracker çökmez, pozisyon açık kalır."""
        factory, repo, pid = db_missing_tp

        def boom(row, need_tp, need_sl):
            raise RuntimeError("borsa hatası")

        s = _base_settings(binance_api_key="K", binance_api_secret="S")
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"XRPUSDT": 2.05},
            notifier=lambda **kw: True,
            position_amt_fn=lambda settings, sym: 10.0,
            ensure_protection_fn=boom,
        )
        tracker._tick()  # exception yutulmalı
        row = factory.get().execute(
            "SELECT status, tp_order_id FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["status"] == "OPEN"
        assert row["tp_order_id"] is None  # yazılmadı

    def test_guard_disabled_when_fn_none(self, db_missing_tp):
        """ensure_protection_fn=None → özellik kapalı, DB değişmez (mevcut davranış)."""
        factory, repo, pid = db_missing_tp
        s = _base_settings(binance_api_key="K", binance_api_secret="S")
        tracker = PositionTracker(
            s, repo,
            price_fetcher=lambda base, syms: {"XRPUSDT": 2.05},
            notifier=lambda **kw: True,
            position_amt_fn=lambda settings, sym: 10.0,
            ensure_protection_fn=None,
        )
        tracker._tick()
        row = factory.get().execute(
            "SELECT tp_order_id FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["tp_order_id"] is None


class TestFundRemoteClosure:
    def test_fund_remote_closes_at_one_pct_tp(self, db_setup):
        factory, repo, pid = db_setup
        conn = factory.get()
        conn.execute(
            "UPDATE positions SET broker='fund', stop_price=NULL, tp_price=NULL, "
            "entry_price=5.376, executed_qty=812.66, side='LONG', symbol_binance='INJUSDT' "
            "WHERE id=?",
            (pid,),
        )
        conn.commit()
        s = _base_settings(breakout_mode="remote")
        tracker = PositionTracker(
            s,
            repo,
            price_fetcher=lambda base, syms: {"INJUSDT": 5.430},
            notifier=lambda **kw: True,
        )
        tracker._tick()
        row = conn.execute(
            "SELECT status, close_reason FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["status"] == "CLOSED_TP"
        assert row["close_reason"] == "TP"

    def test_fund_remote_closes_at_one_pct_sl(self, db_setup):
        factory, repo, pid = db_setup
        conn = factory.get()
        conn.execute(
            "UPDATE positions SET broker='fund', stop_price=NULL, tp_price=NULL, "
            "entry_price=1.1096, executed_qty=4009, side='LONG', symbol_binance='XRPUSDT' "
            "WHERE id=?",
            (pid,),
        )
        conn.commit()
        s = _base_settings(breakout_mode="remote")
        tracker = PositionTracker(
            s,
            repo,
            price_fetcher=lambda base, syms: {"XRPUSDT": 1.098},
            notifier=lambda **kw: True,
        )
        tracker._tick()
        row = conn.execute(
            "SELECT status, close_reason FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["status"] == "CLOSED_SL"
        assert row["close_reason"] == "SL"


class TestFundRemoteClosure:
    def test_fund_remote_closes_at_one_pct_tp(self, db_setup):
        factory, repo, pid = db_setup
        conn = factory.get()
        conn.execute(
            "UPDATE positions SET broker='fund', stop_price=NULL, tp_price=NULL, "
            "entry_price=5.376, executed_qty=812.66, side='LONG', symbol_binance='INJUSDT' "
            "WHERE id=?",
            (pid,),
        )
        conn.commit()
        s = _base_settings(breakout_mode="remote")
        tracker = PositionTracker(
            s,
            repo,
            price_fetcher=lambda base, syms: {"INJUSDT": 5.430},
            notifier=lambda **kw: True,
        )
        tracker._tick()
        row = conn.execute(
            "SELECT status, close_reason FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["status"] == "CLOSED_TP"
        assert row["close_reason"] == "TP"

    def test_fund_remote_closes_at_one_pct_sl(self, db_setup):
        factory, repo, pid = db_setup
        conn = factory.get()
        conn.execute(
            "UPDATE positions SET broker='fund', stop_price=NULL, tp_price=NULL, "
            "entry_price=1.1096, executed_qty=4009, side='LONG', symbol_binance='XRPUSDT' "
            "WHERE id=?",
            (pid,),
        )
        conn.commit()
        s = _base_settings(breakout_mode="remote")
        tracker = PositionTracker(
            s,
            repo,
            price_fetcher=lambda base, syms: {"XRPUSDT": 1.098},
            notifier=lambda **kw: True,
        )
        tracker._tick()
        row = conn.execute(
            "SELECT status, close_reason FROM positions WHERE id=?", (pid,)
        ).fetchone()
        assert row["status"] == "CLOSED_SL"
        assert row["close_reason"] == "SL"
