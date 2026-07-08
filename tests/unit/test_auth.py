"""
Panel kimlik doğrulama (authentication) testleri.

Kapsam:
    1. SqliteUserRepository — create + get_by_username + list_users (hash sızmaz)
       + count + duplicate username.
    2. Auth akışı (Flask test client) — login yanlış/doğru, korumalı uçlar,
       kullanıcı oluşturma, logout, /health açık, /webhook token ile (login'siz).
    3. Seed — boş DB'de create_app sonrası başlangıç kullanıcıları + login.

Test izolasyonu: her test kendi :memory: DB'sini / kendi create_app'ini kullanır.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from werkzeug.security import generate_password_hash

from indicator_bot.application.settings import Settings
from indicator_bot.delivery.http.app_factory import create_app
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory
from indicator_bot.infrastructure.persistence.user_repo import SqliteUserRepository


# ─────────────────────────────────────────────────────────────────────────────
# 1. UserRepo
# ─────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def user_repo():
    """Temiz in-memory DB + user repo."""
    f = DbConnectionFactory(":memory:")
    f.get()  # bootstrap
    yield SqliteUserRepository(f)
    f.close()


class TestUserRepo:
    def test_create_and_get(self, user_repo):
        pw = generate_password_hash("gizli123", method="pbkdf2:sha256")
        uid = user_repo.create_user("ali", pw, created_by="system")
        assert isinstance(uid, int) and uid > 0

        got = user_repo.get_by_username("ali")
        assert got is not None
        assert got["username"] == "ali"
        assert got["password_hash"] == pw
        assert "created_at" in got

    def test_get_missing_returns_none(self, user_repo):
        assert user_repo.get_by_username("yok") is None

    def test_list_users_hides_hash(self, user_repo):
        pw = generate_password_hash("gizli123", method="pbkdf2:sha256")
        user_repo.create_user("ali", pw, created_by="system")
        user_repo.create_user("veli", pw, created_by="ali")

        users = user_repo.list_users()
        assert len(users) == 2
        for u in users:
            # HASH ASLA sızmamalı.
            assert "password_hash" not in u
            assert set(u.keys()) == {"id", "username", "created_at", "created_by"}
        names = {u["username"] for u in users}
        assert names == {"ali", "veli"}

    def test_count(self, user_repo):
        assert user_repo.count() == 0
        pw = generate_password_hash("gizli123", method="pbkdf2:sha256")
        user_repo.create_user("ali", pw)
        assert user_repo.count() == 1

    def test_duplicate_username_returns_none(self, user_repo):
        pw = generate_password_hash("gizli123", method="pbkdf2:sha256")
        assert user_repo.create_user("ali", pw) is not None
        # Aynı kullanıcı adı ikinci kez → None (çakışma).
        assert user_repo.create_user("ali", pw) is None
        assert user_repo.count() == 1


# ─────────────────────────────────────────────────────────────────────────────
# 2 + 3. Auth akışı + seed (Flask test client)
# ─────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def safe_settings():
    """Gerçek emir/Telegram/AI kapalı; in-memory DB; sabit secret_key."""
    return Settings(
        enable_binance=False,
        enable_post_signal_commentary=False,
        position_summary_interval_seconds=0,
        telegram_poll_commands=False,
        db_path=":memory:",
        secret_key="test-secret-key-sabit",
    )


class TestSeed:
    def test_initial_users_seeded(self, safe_settings):
        """Boş DB'de create_app sonrası iki başlangıç kullanıcısı olmalı."""
        create_app(safe_settings)  # seed create_app içinde çalışır
        # Aynı in-memory factory'i test edemeyiz (app içindeki); onun yerine
        # login ile doğrularız: AlddnAy/Kepler10B* çalışmalı.
        app = create_app(safe_settings)
        cl = app.test_client()
        resp = cl.post("/login", json={"username": "AlddnAy", "password": "Kepler10B*"})
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True

    def test_second_initial_user_login(self, safe_settings):
        app = create_app(safe_settings)
        cl = app.test_client()
        resp = cl.post(
            "/login", json={"username": "d.luffy91", "password": "sifreniunutma123!"}
        )
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True


class TestLoginFlow:
    def test_wrong_password_401(self, safe_settings):
        app = create_app(safe_settings)
        cl = app.test_client()
        resp = cl.post("/login", json={"username": "AlddnAy", "password": "yanlis"})
        assert resp.status_code == 401
        assert resp.get_json()["ok"] is False

    def test_unknown_user_401_same_message(self, safe_settings):
        """Bilinmeyen kullanıcı da yanlış şifre ile AYNI mesajı almalı (sızıntı yok)."""
        app = create_app(safe_settings)
        cl = app.test_client()
        r1 = cl.post("/login", json={"username": "yokboyle", "password": "x"})
        r2 = cl.post("/login", json={"username": "AlddnAy", "password": "yanlis"})
        assert r1.status_code == 401 and r2.status_code == 401
        assert r1.get_json()["error"] == r2.get_json()["error"]

    def test_correct_login_sets_session(self, safe_settings):
        app = create_app(safe_settings)
        cl = app.test_client()
        resp = cl.post("/login", json={"username": "AlddnAy", "password": "Kepler10B*"})
        assert resp.status_code == 200
        # /api/me artık giriş yapmış olmalı.
        me = cl.get("/api/me")
        assert me.status_code == 200
        assert me.get_json()["username"] == "AlddnAy"


class TestProtectedEndpoints:
    def test_settings_requires_login(self, safe_settings):
        app = create_app(safe_settings)
        cl = app.test_client()
        resp = cl.get("/api/settings")
        assert resp.status_code == 401
        assert resp.get_json()["ok"] is False

    def test_settings_ok_after_login(self, safe_settings):
        app = create_app(safe_settings)
        cl = app.test_client()
        cl.post("/login", json={"username": "AlddnAy", "password": "Kepler10B*"})
        resp = cl.get("/api/settings")
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True

    def test_positions_requires_login(self, safe_settings):
        app = create_app(safe_settings)
        cl = app.test_client()
        assert cl.get("/api/positions").status_code == 401

    def test_dashboard_redirects_when_anonymous(self, safe_settings):
        """Panel HTML'i giriş yoksa /login'e yönlendirmeli (302)."""
        app = create_app(safe_settings)
        cl = app.test_client()
        resp = cl.get("/")
        assert resp.status_code in (301, 302)
        assert "/login" in resp.headers.get("Location", "")

    def test_logout_clears_session(self, safe_settings):
        app = create_app(safe_settings)
        cl = app.test_client()
        cl.post("/login", json={"username": "AlddnAy", "password": "Kepler10B*"})
        assert cl.get("/api/settings").status_code == 200
        out = cl.post("/logout")
        assert out.status_code == 200
        # Logout sonrası tekrar 401.
        assert cl.get("/api/settings").status_code == 401


class TestUserManagementEndpoints:
    def _login(self, cl):
        cl.post("/login", json={"username": "AlddnAy", "password": "Kepler10B*"})

    def test_list_users_no_hash(self, safe_settings):
        app = create_app(safe_settings)
        cl = app.test_client()
        self._login(cl)
        resp = cl.get("/api/users")
        assert resp.status_code == 200
        users = resp.get_json()["users"]
        assert len(users) >= 2
        for u in users:
            assert "password_hash" not in u

    def test_create_user_then_login(self, safe_settings):
        app = create_app(safe_settings)
        cl = app.test_client()
        self._login(cl)
        resp = cl.post(
            "/api/users", json={"username": "yeni.kul", "password": "sifre123"}
        )
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True
        # Yeni kullanıcı ile giriş yapılabilmeli.
        cl2 = app.test_client()
        r = cl2.post("/login", json={"username": "yeni.kul", "password": "sifre123"})
        assert r.status_code == 200

    def test_create_user_duplicate_409(self, safe_settings):
        app = create_app(safe_settings)
        cl = app.test_client()
        self._login(cl)
        cl.post("/api/users", json={"username": "tekrar", "password": "sifre123"})
        resp = cl.post("/api/users", json={"username": "tekrar", "password": "sifre123"})
        assert resp.status_code == 409
        assert resp.get_json()["ok"] is False

    def test_create_user_short_password_400(self, safe_settings):
        app = create_app(safe_settings)
        cl = app.test_client()
        self._login(cl)
        resp = cl.post("/api/users", json={"username": "kisa", "password": "12"})
        assert resp.status_code == 400

    def test_create_user_bad_username_400(self, safe_settings):
        app = create_app(safe_settings)
        cl = app.test_client()
        self._login(cl)
        resp = cl.post("/api/users", json={"username": "a b!", "password": "sifre123"})
        assert resp.status_code == 400

    def test_create_user_requires_login(self, safe_settings):
        app = create_app(safe_settings)
        cl = app.test_client()
        resp = cl.post("/api/users", json={"username": "x", "password": "sifre123"})
        assert resp.status_code == 401


class TestOpenEndpoints:
    def test_health_open_without_login(self, safe_settings):
        """/health giriş olmadan erişilebilir olmalı (probe)."""
        app = create_app(safe_settings)
        cl = app.test_client()
        assert cl.get("/health").status_code == 200

    def test_webhook_no_login_required(self, safe_settings):
        """/webhook login gerektirmemeli (TradingView oturum açamaz; kendi token'ı)."""
        app = create_app(safe_settings)
        cl = app.test_client()
        resp = cl.post(
            "/webhook", json={"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.001}
        )
        # Token yok (safe_settings.webhook_token None) → işleme geçer, 401 DEĞİL.
        assert resp.status_code == 200

    def test_webhook_with_token_still_works(self, safe_settings):
        """webhook_token varsa /webhook login değil token ile korunur."""
        app = create_app(replace(safe_settings, webhook_token="abc"))
        cl = app.test_client()
        # Login yok ama doğru token → 200 (login_required eklenmedi).
        resp = cl.post(
            "/webhook?token=abc",
            json={"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.001},
        )
        assert resp.status_code == 200
