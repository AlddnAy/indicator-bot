#!/usr/bin/env python3
"""
Yerel smoke test: Flask test client ile /health ve /webhook.
Gerçek emir, Telegram veya arka plan thread açmaz (dry-run ayarları).

Test edilen senaryolar:
    1) /health 200 döner mi
    2) Geçerli sabit-hacim sinyali → 200 + mode=dry_run
    3) Risk modu sinyali → 200 + risk_modu=true
    4) Eksik alan → 400
    5) Token YOK + token kontrolsüz app: 200 (geri uyumluluk)
    6) Token VAR + doğru token (header): 200
    7) Token VAR + doğru token (query): 200
    8) Token VAR + doğru token (body): 200
    9) Token VAR + yanlış token: 401
    10) Token VAR + token hiç gönderilmemiş: 401

Çalıştırma (proje kökünden):
    .venv/bin/python scripts/smoke_test_webhook.py
"""

from __future__ import annotations

import sys
from pathlib import Path

# Repo kökünü PYTHONPATH'e ekle ki indicator_bot import edilebilsin.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# .env varsa yükle (yerel hayata uyum). Yoksa atla.
try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except ImportError:
    pass

from dataclasses import replace

from indicator_bot.delivery.http.app_factory import create_app
from indicator_bot.infrastructure.config import load_settings


def _safe_settings(**overrides):
    """
    Yerel .env'den okunmuş ayarları al, gerçek emir/Telegram/AI'ı kapat.
    Test yalnızca HTTP akışını sınar.

    db_path=":memory:" → smoke test diske dosya yazmaz, izole kalır.
    """
    base = load_settings()
    return replace(
        base,
        enable_binance=False,
        enable_post_signal_commentary=False,
        position_summary_interval_seconds=0,
        telegram_poll_commands=False,
        db_path=":memory:",
        **overrides,
    )


def _expect(cond: bool, label: str) -> None:
    """Basit yardımcı — fail edersek anlamlı çıktıyla sys.exit."""
    if not cond:
        print(f"BAŞARISIZ: {label}", file=sys.stderr)
        sys.exit(1)


def main() -> int:
    # ─────────────────────────────────────────────────────────────────────
    # Bölüm A: token KAPALI (eski davranış)
    # ─────────────────────────────────────────────────────────────────────
    app = create_app(_safe_settings(webhook_token=None))
    cl = app.test_client()

    # 1) /health
    h = cl.get("/health")
    print("GET /health", h.status_code)
    _expect(h.status_code == 200, "/health 200 dönmedi")

    # 2) Sabit hacim — dry-run
    w = cl.post(
        "/webhook",
        json={"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.001},
    )
    print("POST /webhook (sabit hacim)", w.status_code)
    _expect(w.status_code == 200, "geçerli sinyal 200 değil")
    body = w.get_json(silent=True) or {}
    _expect(body.get("mode") == "dry_run", "mode dry_run değil")

    # 3) Risk modu
    w2 = cl.post(
        "/webhook",
        json={
            "islem": "LONG",
            "sembol": "BTCUSDT",
            "stop_yuzde": 1.5,
            "risk_yuzde": 1,
            "tp_r": 2,
        },
    )
    print("POST /webhook (risk modu)", w2.status_code)
    _expect(w2.status_code == 200, "risk modu 200 değil")
    b2 = w2.get_json(silent=True) or {}
    _expect(b2.get("signal", {}).get("risk_modu") is True, "risk_modu true değil")

    # 4) Eksik alan
    bad = cl.post("/webhook", json={"islem": "LONG"})
    print("POST /webhook (eksik alan)", bad.status_code)
    _expect(bad.status_code == 400, "eksik alan 400 değil")

    # ─────────────────────────────────────────────────────────────────────
    # Bölüm B: token AÇIK — header, query, body üçü de denenir
    # ─────────────────────────────────────────────────────────────────────
    TOKEN = "abc-secret-123"
    app2 = create_app(_safe_settings(webhook_token=TOKEN))
    cl2 = app2.test_client()

    # 5) Token doğru, header üzerinden
    ok_h = cl2.post(
        "/webhook",
        json={"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.001},
        headers={"X-Webhook-Token": TOKEN},
    )
    print("POST /webhook (token header)", ok_h.status_code)
    _expect(ok_h.status_code == 200, "header token ile 200 dönmedi")

    # 6) Token doğru, query üzerinden
    ok_q = cl2.post(
        f"/webhook?token={TOKEN}",
        json={"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.001},
    )
    print("POST /webhook (token query)", ok_q.status_code)
    _expect(ok_q.status_code == 200, "query token ile 200 dönmedi")

    # 7) Token doğru, body üzerinden (TradingView'in en yaygın yolu)
    ok_b = cl2.post(
        "/webhook",
        json={
            "islem": "LONG",
            "sembol": "BTCUSDT",
            "hacim": 0.001,
            "token": TOKEN,
        },
    )
    print("POST /webhook (token body)", ok_b.status_code)
    _expect(ok_b.status_code == 200, "body token ile 200 dönmedi")
    # Body token use case'e sızdırılmadığını doğrula: signal sözlüğünde "token" olmamalı.
    bb = ok_b.get_json(silent=True) or {}
    _expect("token" not in (bb.get("signal") or {}), "token use case'e sızmış")

    # 8) Yanlış token → 401
    nope = cl2.post(
        "/webhook",
        json={"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.001},
        headers={"X-Webhook-Token": "wrong"},
    )
    print("POST /webhook (yanlış token)", nope.status_code)
    _expect(nope.status_code == 401, "yanlış token 401 değil")

    # 9) Token hiç gönderilmemiş → 401
    none = cl2.post(
        "/webhook",
        json={"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.001},
    )
    print("POST /webhook (token yok)", none.status_code)
    _expect(none.status_code == 401, "token yokken 401 değil")

    print("OK — tüm webhook senaryoları geçti.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
