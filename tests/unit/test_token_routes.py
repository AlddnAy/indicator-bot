"""
delivery/http/routes.py token kontrolü testleri.

Smoke test bunu zaten kapsıyor ama daha izole, daha hızlı, edge case'leri içeren
bir set burada — yeni token davranışı eklerken regresyonu hemen yakalayalım.

Yaklaşım: Flask test_client kullan; gerçek HTTP açma yok.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from indicator_bot.application.settings import Settings
from indicator_bot.delivery.http.app_factory import create_app


@pytest.fixture
def safe_settings():
    """Test fixture: gerçek emir/Telegram/AI kapalı, sadece HTTP akışı sınanır."""
    return Settings(
        enable_binance=False,
        enable_post_signal_commentary=False,
        position_summary_interval_seconds=0,
        telegram_poll_commands=False,
    )


@pytest.fixture
def valid_signal_body():
    """Sık kullanılan geçerli gövde."""
    return {"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.001}


# ─────────────────────────────────────────────────────────────────────────────
# Token kapalı → eski davranış (geri uyumluluk)
# ─────────────────────────────────────────────────────────────────────────────
class TestTokenDisabled:
    def test_no_token_required_when_none(self, safe_settings, valid_signal_body):
        """webhook_token=None → token kontrol yok."""
        app = create_app(replace(safe_settings, webhook_token=None))
        cl = app.test_client()
        resp = cl.post("/webhook", json=valid_signal_body)
        assert resp.status_code == 200

    def test_empty_string_token_also_disabled(self, safe_settings, valid_signal_body):
        """Boş string token de None gibi davranmalı."""
        app = create_app(replace(safe_settings, webhook_token=""))
        cl = app.test_client()
        resp = cl.post("/webhook", json=valid_signal_body)
        assert resp.status_code == 200


# ─────────────────────────────────────────────────────────────────────────────
# Token açık → header / query / body üçü de kabul
# ─────────────────────────────────────────────────────────────────────────────
class TestTokenAccepted:
    TOKEN = "test-secret-abc"

    @pytest.fixture
    def app_with_token(self, safe_settings):
        return create_app(replace(safe_settings, webhook_token=self.TOKEN))

    def test_header_accepts(self, app_with_token, valid_signal_body):
        cl = app_with_token.test_client()
        resp = cl.post(
            "/webhook",
            json=valid_signal_body,
            headers={"X-Webhook-Token": self.TOKEN},
        )
        assert resp.status_code == 200

    def test_query_accepts(self, app_with_token, valid_signal_body):
        cl = app_with_token.test_client()
        resp = cl.post(f"/webhook?token={self.TOKEN}", json=valid_signal_body)
        assert resp.status_code == 200

    def test_body_accepts(self, app_with_token, valid_signal_body):
        cl = app_with_token.test_client()
        body_with_token = {**valid_signal_body, "token": self.TOKEN}
        resp = cl.post("/webhook", json=body_with_token)
        assert resp.status_code == 200

    def test_body_token_not_leaked_to_signal(self, app_with_token, valid_signal_body):
        """Body içindeki 'token' use case'e ulaşmamalı; signal sözlüğünde yok."""
        cl = app_with_token.test_client()
        body_with_token = {**valid_signal_body, "token": self.TOKEN}
        resp = cl.post("/webhook", json=body_with_token)
        assert resp.status_code == 200
        out = resp.get_json()
        assert "token" not in (out.get("signal") or {})


# ─────────────────────────────────────────────────────────────────────────────
# Token açık → yanlış / eksik → 401
# ─────────────────────────────────────────────────────────────────────────────
class TestTokenRejected:
    TOKEN = "test-secret-abc"

    @pytest.fixture
    def app_with_token(self, safe_settings):
        return create_app(replace(safe_settings, webhook_token=self.TOKEN))

    def test_no_token_at_all_rejected(self, app_with_token, valid_signal_body):
        cl = app_with_token.test_client()
        resp = cl.post("/webhook", json=valid_signal_body)
        assert resp.status_code == 401

    def test_wrong_header_token_rejected(self, app_with_token, valid_signal_body):
        cl = app_with_token.test_client()
        resp = cl.post(
            "/webhook",
            json=valid_signal_body,
            headers={"X-Webhook-Token": "WRONG"},
        )
        assert resp.status_code == 401

    def test_wrong_query_token_rejected(self, app_with_token, valid_signal_body):
        cl = app_with_token.test_client()
        resp = cl.post("/webhook?token=WRONG", json=valid_signal_body)
        assert resp.status_code == 401

    def test_wrong_body_token_rejected(self, app_with_token, valid_signal_body):
        cl = app_with_token.test_client()
        body_wrong = {**valid_signal_body, "token": "WRONG"}
        resp = cl.post("/webhook", json=body_wrong)
        assert resp.status_code == 401

    def test_partial_match_rejected(self, app_with_token, valid_signal_body):
        """Token'ın bir kısmı doğruysa bile geçmemeli."""
        cl = app_with_token.test_client()
        resp = cl.post(
            "/webhook",
            json=valid_signal_body,
            headers={"X-Webhook-Token": self.TOKEN[:5]},
        )
        assert resp.status_code == 401

    def test_401_body_has_hint(self, app_with_token, valid_signal_body):
        """401 yanıtında kullanıcıya ipucu var (hangi yerlerden token gönderebileceği)."""
        cl = app_with_token.test_client()
        resp = cl.post("/webhook", json=valid_signal_body)
        out = resp.get_json()
        assert out["ok"] is False
        assert "hint" in out


# ─────────────────────────────────────────────────────────────────────────────
# /health her zaman açık (token aranmaz)
# ─────────────────────────────────────────────────────────────────────────────
class TestHealthOpen:
    def test_health_no_token_required(self, safe_settings):
        """Token açık olsa bile /health serbest — yerel monitoring için."""
        app = create_app(replace(safe_settings, webhook_token="abc"))
        cl = app.test_client()
        resp = cl.get("/health")
        assert resp.status_code == 200
