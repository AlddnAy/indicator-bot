"""
Web panel veri uçları + repo metotlarının testleri.

Kapsam:
    1. SqlitePositionRepository.list_closed / pnl_summary (in-memory SQLite).
    2. /api/positions, /api/history, /api/changelog endpoint'leri (Flask test client).

Test izolasyonu: her test kendi :memory: DB'sini / kendi create_app'ini kullanır.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from indicator_bot.application.settings import Settings
from indicator_bot.delivery.http.app_factory import create_app
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory
from indicator_bot.infrastructure.persistence.position_repo import (
    SqlitePositionRepository,
)


# ─────────────────────────────────────────────────────────────────────────────
# Yardımcılar
# ─────────────────────────────────────────────────────────────────────────────
def _iso(dt: datetime) -> str:
    """datetime → ISO-8601 UTC string (repo'nun beklediği TEXT formatı)."""
    return dt.astimezone(timezone.utc).isoformat()


def _insert_closed(
    conn,
    *,
    symbol: str,
    side: str,
    entry: float,
    close: float,
    qty: float,
    pnl_quote: float | None,
    pnl_r: float | None,
    reason: str,
    status: str,
    opened_at: str,
    closed_at: str,
) -> None:
    """Doğrudan kapalı pozisyon satırı ekler — closed_at'i tam kontrol için ham INSERT."""
    with conn:
        # positions.signal_id NOT NULL + FK; önce iliştirilecek bir signal satırı aç.
        cur = conn.execute(
            "INSERT INTO signals (received_at, accepted) VALUES (?, 1)",
            (opened_at,),
        )
        signal_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO positions (
                signal_id, opened_at, symbol_binance, side, timeframe, strategy,
                entry_order_id, entry_price, executed_qty,
                stop_price, tp_price, tp_order_id, sl_order_id,
                status, closed_at, close_price, close_reason, pnl_quote, pnl_r
            ) VALUES (?, ?, ?, ?, NULL, NULL, NULL, ?, ?, NULL, NULL, NULL, NULL,
                      ?, ?, ?, ?, ?, ?)
            """,
            (signal_id, opened_at, symbol, side, entry, qty,
             status, closed_at, close, reason, pnl_quote, pnl_r),
        )


@pytest.fixture
def repo():
    """Temiz in-memory DB + repo."""
    f = DbConnectionFactory(":memory:")
    f.get()
    yield SqlitePositionRepository(f), f
    f.close()


# ─────────────────────────────────────────────────────────────────────────────
# 1. Repo: list_closed + pnl_summary
# ─────────────────────────────────────────────────────────────────────────────
class TestPnlSummaryAndClosed:
    def test_summary_and_listing(self, repo):
        position_repo, f = repo
        conn = f.get()
        now = datetime.now(timezone.utc)

        # 3 kapalı işlem: 2 kazanç (+7, +3), 1 zarar (-2).
        # Zamanlamalar: biri 2 saat önce (24s içinde), biri 3 gün önce (7g içinde),
        # biri 20 gün önce (30g içinde ama 7g dışında).
        _insert_closed(
            conn, symbol="BTCUSDT", side="LONG", entry=100.0, close=107.0, qty=1.0,
            pnl_quote=7.0, pnl_r=2.0, reason="TP", status="CLOSED_TP",
            opened_at=_iso(now - timedelta(hours=3)),
            closed_at=_iso(now - timedelta(hours=2)),
        )
        _insert_closed(
            conn, symbol="ETHUSDT", side="SHORT", entry=50.0, close=47.0, qty=1.0,
            pnl_quote=3.0, pnl_r=1.0, reason="MANUAL", status="CLOSED_MANUAL",
            opened_at=_iso(now - timedelta(days=3, hours=1)),
            closed_at=_iso(now - timedelta(days=3)),
        )
        _insert_closed(
            conn, symbol="BNBUSDT", side="LONG", entry=10.0, close=8.0, qty=1.0,
            pnl_quote=-2.0, pnl_r=-1.0, reason="SL", status="CLOSED_SL",
            opened_at=_iso(now - timedelta(days=20, hours=1)),
            closed_at=_iso(now - timedelta(days=20)),
        )

        summary = position_repo.pnl_summary()
        assert summary["total_pnl"] == pytest.approx(8.0)
        assert summary["last_24h"] == pytest.approx(7.0)
        assert summary["last_7d"] == pytest.approx(10.0)   # 7 + 3
        assert summary["last_30d"] == pytest.approx(8.0)   # 7 + 3 - 2
        assert summary["wins"] == 2
        assert summary["losses"] == 1
        assert summary["total_trades"] == 3
        assert summary["win_rate"] == pytest.approx(66.7)

        closed = position_repo.list_closed(limit=10)
        assert len(closed) == 3
        # En yeni kapanan başta (closed_at DESC) → BTCUSDT.
        assert closed[0]["symbol"] == "BTCUSDT"
        assert closed[0]["entry"] == 100.0
        assert closed[0]["exit"] == 107.0
        assert closed[0]["reason"] == "TP"
        assert closed[0]["status"] == "CLOSED_TP"
        # Limit uygulanıyor mu?
        assert len(position_repo.list_closed(limit=1)) == 1

    def test_empty_summary_is_zero(self, repo):
        """Hiç kapalı işlem yoksa tüm değerler 0; win_rate 0.0 (payda koruması)."""
        position_repo, _ = repo
        summary = position_repo.pnl_summary()
        assert summary["total_pnl"] == 0
        assert summary["wins"] == 0
        assert summary["losses"] == 0
        assert summary["total_trades"] == 0
        assert summary["win_rate"] == 0.0
        assert position_repo.list_closed() == []


# ─────────────────────────────────────────────────────────────────────────────
# 2. Endpoint'ler
# ─────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def safe_settings():
    """Gerçek emir/Telegram/AI kapalı — sadece HTTP akışı sınanır."""
    return Settings(
        enable_binance=False,
        enable_post_signal_commentary=False,
        position_summary_interval_seconds=0,
        telegram_poll_commands=False,
        db_path=":memory:",
    )


# Panel veri uçları artık login_required — testte önce giriş yaparız.
# Seed başlangıç kullanıcısı (AlddnAy/Kepler10B*) create_app ile eklenir.
def _authed_client(app):
    """Giriş yapılmış bir test client döndür (korumalı /api/* uçları için)."""
    cl = app.test_client()
    cl.post("/login", json={"username": "AlddnAy", "password": "Kepler10B*"})
    return cl


class TestEndpoints:
    def test_positions_ok_empty(self, safe_settings):
        app = create_app(safe_settings)
        resp = _authed_client(app).get("/api/positions")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["positions"] == []

    def test_history_ok_shape(self, safe_settings):
        app = create_app(safe_settings)
        resp = _authed_client(app).get("/api/history?limit=50")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        # Özet alanları tam ve doğru tipte.
        s = data["summary"]
        for key in ("total_pnl", "last_24h", "last_7d", "last_30d",
                    "wins", "losses", "total_trades", "win_rate"):
            assert key in s
        assert isinstance(data["trades"], list)

    def test_changelog_missing_file_returns_empty(self, safe_settings, tmp_path, monkeypatch):
        """changelog.json yoksa hata değil, boş liste dönmeli."""
        # cwd'yi boş bir dizine al ki ./data/changelog.json fallback'i de bulunmasın.
        monkeypatch.chdir(tmp_path)
        app = create_app(replace(safe_settings, db_path=str(tmp_path / "x.db")))
        resp = _authed_client(app).get("/api/changelog")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["entries"] == []

    def test_changelog_reads_file(self, tmp_path, safe_settings):
        """db_path dizinindeki changelog.json okunmalı."""
        # db_path'i geçici bir dosyaya çek; changelog.json'ı yanına koy.
        db_file = tmp_path / "indicator_bot.db"
        changelog = tmp_path / "changelog.json"
        changelog.write_text(
            json.dumps([
                {"version": "Faz 24", "date": "2026-06-29",
                 "title": "Panel veri uçları", "body": "3 yeni endpoint."}
            ]),
            encoding="utf-8",
        )
        app = create_app(replace(safe_settings, db_path=str(db_file)))
        resp = _authed_client(app).get("/api/changelog")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert len(data["entries"]) == 1
        assert data["entries"][0]["version"] == "Faz 24"
