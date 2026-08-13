"""
HTTP route'ları — ince katman.

Kural: burada iş kuralı yazma; sadece JSON al/ver ve use case çağır.
Böylece aynı use case'i başka bir framework'te (FastAPI vb.) yeniden kullanabilirsin.

Güvenlik:
    settings.webhook_token doluysa /webhook çağrılarında token kontrolü zorunlu.
    Token şu üç yerden okunur (sırasıyla):
        1) HTTP header → X-Webhook-Token
        2) Query param → ?token=...
        3) JSON body içinde "token" alanı
    Karşılaştırma sabit zamanda (hmac.compare_digest) yapılır — timing attack koruması.
"""

from __future__ import annotations

import hmac
import json
import os
import time
from datetime import datetime
from pathlib import Path

from flask import (
    Flask,
    jsonify,
    redirect,
    request,
    send_from_directory,
    session,
)
from werkzeug.security import check_password_hash, generate_password_hash

from indicator_bot.application.use_cases.process_incoming_signal import (
    ProcessIncomingSignalUseCase,
)
from indicator_bot.domain.signal_coherence import extract_alert_side_hint
from indicator_bot.application.use_cases.system_health import GetSystemHealthUseCase
from indicator_bot.delivery.http.auth import (
    login_required,
    validate_password,
    validate_username,
)

_HTTP_DIR = Path(__file__).resolve().parent


# ─────────────────────────────────────────────────────────────────────────────
# Gövde parse yardımcısı — TradingView'in esnek Content-Type davranışına dayanır
# ─────────────────────────────────────────────────────────────────────────────
def _parse_webhook_json_body() -> dict | None:
    """
    TradingView webhook gövdesi çoğu zaman ham JSON metnidir; Content-Type bazen
    application/json değildir. Gövdeyi önce cache'leyip metinden parse ederiz (BOM dahil).

    Flask'in request.get_json'ı silent + force ile çağrılınca tip kontrolü gevşek
    olabilir, bu yüzden önce manuel decode deniyoruz; hata olursa Flask'a düşeriz.
    """
    raw_bytes = request.get_data(cache=True)
    if not raw_bytes:
        return None

    # Charset bilinmiyorsa UTF-8 güvenli varsayım; BOM gelirse de aynı işleyiş.
    enc = getattr(request, "charset", None) or "utf-8"
    text = raw_bytes.decode(enc, errors="replace").strip()

    # BOM (﻿) bazı TV alarm gövdelerinin başında bulunuyor — soyup geç.
    if text.startswith("﻿"):
        text = text.lstrip("﻿").strip()

    # JSON nesnesi mi başlatıyor? Hızlı sınama.
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            # Parse başarısız → Flask'ın daha gevşek parse'ına düş.
            pass

    # ESNEK ÇIKARIM: Mesaj saf JSON değil de önünde/etrafında metin varsa
    # (ör. "BNB-mesdicator-bullish. {\"islem\":\"LONG\",...}") metnin içindeki
    # ilk '{' ile son '}' arasını JSON olarak çıkarmayı dene. TradingView alarm
    # mesajına etiket eklemek yaygın; bu sayede etiket bozmadan çalışır.
    extracted = _extract_json_object(text)
    if extracted is not None:
        return extracted

    # Flask fallback: zorla parse et, başarısız olursa None döner.
    data = request.get_json(silent=True, force=True)
    return data if isinstance(data, dict) else None


def _extract_json_object(text: str) -> dict | None:
    """
    Metnin içinden ilk dengeli JSON nesnesini ({...}) çıkar. Etiket önekli
    alarm mesajlarını ("XRP-bullish. {...}") desteklemek için.
    Bulamazsa veya geçersizse None.
    """
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    candidate = text[start : end + 1]
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _raw_body_text_stripped() -> str:
    """Hata mesajında kullanıcıya 'ne gönderdiğini' göstermek için ham metin."""
    raw = (request.get_data(cache=True, as_text=True) or "").strip()
    if raw.startswith("﻿"):
        raw = raw.lstrip("﻿").strip()
    return raw


# ─────────────────────────────────────────────────────────────────────────────
# Webhook token doğrulaması
# ─────────────────────────────────────────────────────────────────────────────
def _extract_token_candidate(body: dict | None) -> str:
    """
    Token'ı header / query / body sırasında ara. Hiçbir yerde yoksa boş string döner.

    Sıra önemi:
        - Header en güvenli yer (TLS altında loglara düşmez genelde).
        - Query loglarda görünebilir ama TradingView için en kolay yol.
        - Body, TV mesaj kutusuna doğrudan eklenebilir.
    """
    # 1) Header
    h = (request.headers.get("X-Webhook-Token") or "").strip()
    if h:
        return h

    # 2) Query
    q = (request.args.get("token") or "").strip()
    if q:
        return q

    # 3) Body
    if isinstance(body, dict):
        b = body.get("token")
        if b is not None:
            return str(b).strip()

    return ""


def _token_ok(expected: str | None, given: str) -> bool:
    """
    Sabit zamanlı karşılaştırma.
    expected None / boşsa: kontrol devre dışı → daima True.
    """
    if not expected:
        return True
    # hmac.compare_digest: aynı uzunluk değilse de zaman sızdırmıyor; güvenli.
    return hmac.compare_digest(str(expected), str(given))


def _panel_since_iso(runtime_config, key: str) -> str | None:
    """runtime_config panel_since alanı (YYYY-MM-DD) → UTC gün başlangıcı ISO."""
    if runtime_config is None:
        return None
    raw = str(runtime_config.get().get(key) or "").strip()
    if not raw:
        return None
    try:
        day = datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None
    return f"{day.isoformat()}T00:00:00+00:00"


def _fund_panel_since_iso(runtime_config) -> str | None:
    return _panel_since_iso(runtime_config, "fund_panel_since")


def _binance_panel_since_iso(runtime_config) -> str | None:
    return _panel_since_iso(runtime_config, "binance_panel_since")


def _fund_panel_opened_ok(opened_at: str | None, since_iso: str | None) -> bool:
    if not since_iso:
        return True
    from indicator_bot.infrastructure.persistence.position_repo import SqlitePositionRepository

    opened_dt = SqlitePositionRepository._parse_dt(opened_at)  # noqa: SLF001
    since_dt = SqlitePositionRepository._parse_dt(since_iso)  # noqa: SLF001
    if opened_dt is None or since_dt is None:
        return True
    return opened_dt >= since_dt


def _fund_live_snapshot_path(settings) -> Path:
    from pathlib import Path

    db = getattr(settings, "db_path", None) or "data/indicator_bot.db"
    return Path(db).parent / "fund_live_snapshot.json"


def _read_fund_live_snapshot(settings) -> dict:
    from indicator_bot.infrastructure.fund.live_cache import read_snapshot

    try:
        return read_snapshot(_fund_live_snapshot_path(settings))
    except Exception:  # noqa: BLE001
        return {}


def _pos_key(symbol: str, side: str) -> tuple[str, str]:
    return (str(symbol or "").upper(), str(side or "").upper())


def _merge_fund_live_into_positions(
    positions: list[dict],
    live: dict,
    *,
    fallback_pct: float = 1.2,
) -> list[dict]:
    """DB fund pozisyonları + Breakout canlı snapshot birleştir."""
    live_items = live.get("positions") or []
    if not isinstance(live_items, list):
        return positions
    fund_rows = [p for p in positions if (p.get("broker") or "binance") == "fund"]
    other_rows = [p for p in positions if (p.get("broker") or "binance") != "fund"]
    by_key = {_pos_key(p.get("symbol", ""), p.get("side", "")): p for p in fund_rows}

    for idx, it in enumerate(live_items):
        if not isinstance(it, dict):
            continue
        sym = str(it.get("symbol") or "").upper()
        side = str(it.get("side") or "").upper()
        if not sym or side not in ("LONG", "SHORT"):
            continue
        key = _pos_key(sym, side)
        mark = it.get("mark")
        pnl_q = it.get("pnl_quote")
        pnl_pct = it.get("pnl_pct")
        entry = it.get("entry")
        qty = it.get("qty")

        stop_f = tp_f = None
        if entry is not None:
            try:
                from indicator_bot.infrastructure.fund.open_sync import fund_effective_stop_tp

                stop_f, tp_f = fund_effective_stop_tp(
                    float(entry), side, None, None, pct=fallback_pct
                )
            except (TypeError, ValueError):
                pass

        if key in by_key:
            row = by_key[key]
            if mark is not None:
                row["current"] = float(mark)
            if pnl_q is not None:
                row["pnl_quote"] = float(pnl_q)
            if pnl_pct is not None:
                row["pnl_pct"] = float(pnl_pct)
            if entry is not None and (row.get("entry") is None or row.get("live_only")):
                row["entry"] = entry
            if qty is not None and (row.get("qty") is None or row.get("live_only")):
                row["qty"] = qty
            had_stop = row.get("stop") is not None
            had_tp = row.get("tp") is not None
            if stop_f is not None and row.get("stop") is None:
                row["stop"] = stop_f
                row["stop_tp_source"] = "estimated"
            if tp_f is not None and row.get("tp") is None:
                row["tp"] = tp_f
                row["stop_tp_source"] = "estimated"
            if had_stop or had_tp:
                row["stop_tp_source"] = "webhook"
            row["live_sync"] = True
            row["has_tpsl"] = bool(it.get("has_tpsl"))
            continue

        by_key[key] = {
            "id": -(idx + 1),
            "symbol": sym,
            "side": side,
            "broker": "fund",
            "status": "OPEN",
            "entry": entry,
            "current": mark,
            "qty": qty,
            "notional": (float(entry) * float(qty)) if entry and qty else it.get("size_usd"),
            "pnl_quote": pnl_q,
            "pnl_pct": pnl_pct,
            "pnl_r": None,
            "planned_r": 1.0,
            "expected_pnl_quote": None,
            "stop": stop_f,
            "tp": tp_f,
            "stop_tp_source": "estimated" if stop_f is not None else None,
            "opened_at": live.get("updated_at"),
            "limit_expires_at": None,
            "live_only": True,
            "live_sync": True,
            "has_tpsl": bool(it.get("has_tpsl")),
        }

    return other_rows + list(by_key.values())


def _merge_binance_live_into_positions(
    positions: list[dict],
    exchange_rows: list[dict],
) -> list[dict]:
    """DB binance pozisyonları + borsa canlı pozisyon birleştir."""
    by_key = {
        _pos_key(p.get("symbol", ""), p.get("side", "")): p
        for p in positions
        if (p.get("broker") or "binance") == "binance"
    }
    for idx, it in enumerate(exchange_rows):
        sym = str(it.get("symbol") or "").upper()
        side = str(it.get("side") or "").upper()
        if not sym:
            continue
        key = _pos_key(sym, side)
        mark = it.get("mark")
        entry = it.get("entry")
        qty = it.get("qty")
        pnl_q = it.get("pnl_quote")

        if key in by_key:
            row = by_key[key]
            if mark is not None:
                row["current"] = float(mark)
            if pnl_q is not None:
                row["pnl_quote"] = float(pnl_q)
            row["live_sync"] = True
            continue

        pnl_pct = None
        if pnl_q is not None and entry and qty:
            base = float(entry) * float(qty)
            if base:
                pnl_pct = round((float(pnl_q) / base) * 100.0, 4)

        positions.append({
            "id": -(1000 + idx),
            "symbol": sym,
            "side": side,
            "broker": "binance",
            "status": "OPEN",
            "entry": entry,
            "current": mark,
            "qty": qty,
            "notional": (float(entry) * float(qty)) if entry and qty else None,
            "pnl_quote": pnl_q,
            "pnl_pct": pnl_pct,
            "pnl_r": None,
            "planned_r": None,
            "expected_pnl_quote": None,
            "stop": None,
            "tp": None,
            "opened_at": None,
            "limit_expires_at": None,
            "live_only": True,
            "live_sync": True,
        })
    return positions


# ─────────────────────────────────────────────────────────────────────────────
# Route kayıtları
# ─────────────────────────────────────────────────────────────────────────────
def register_routes(
    app: Flask,
    *,
    process_signal: ProcessIncomingSignalUseCase,
    system_health: GetSystemHealthUseCase,
    runtime_config=None,
    position_repo=None,
    price_fetcher=None,
    settings=None,
    user_repo=None,
    order_executor=None,
    daily_risk=None,
    fund_executor=None,
    fund_remote_jobs=None,
) -> None:
    """
    Tüm endpoint'leri uygulamaya bağlar.

    Composition root'tan (app_factory.create_app) çağrılır.
    use case nesneleri parametre olarak gelir — burada da DI kuralı.

    Yeni (web panel veri uçları) opsiyonel bağımlılıklar:
        position_repo: açık/kapalı pozisyon ve PnL özeti okuması için.
        price_fetcher: callable(symbols: list[str]) -> dict[str, float]; anlık fiyat.
                       None ise current/pnl alanları None bırakılır (panel tolere eder).
        settings:      changelog.json yolunu db_path dizininden türetmek için.
        user_repo:     panel giriş kullanıcıları deposu (login + kullanıcı yönetimi).
        order_executor: panel manuel kapatma (Binance futures close / limit iptal).
        fund_executor:  Breakout/fon manuel kapatma + limit iptal.
        fund_remote_jobs: PC worker kuyruğu (BREAKOUT_MODE=remote).
        daily_risk:    fon broker kapanışında UTC günlük risk sayacı.
    """

    def _fund_worker_token_ok() -> bool:
        """PC worker: X-Fund-Worker-Token == FUND_WORKER_TOKEN (yoksa WEBHOOK_TOKEN)."""
        expected = (
            (getattr(settings, "fund_worker_token", None) if settings else None)
            or (getattr(settings, "webhook_token", None) if settings else None)
            or ""
        ).strip()
        if not expected:
            return False
        got = (
            request.headers.get("X-Fund-Worker-Token")
            or request.args.get("token")
            or ""
        ).strip()
        if not got:
            return False
        return hmac.compare_digest(got, expected)

    # ─────────────────────────────────────────────────────────────────────
    # KİMLİK DOĞRULAMA (authentication) uçları
    # Panel internete açık deploy edileceği için tüm panel + /api/* korunur.
    # Açık kalanlar: /health (probe), /webhook (kendi token'ı), /login, /api/me.
    # ─────────────────────────────────────────────────────────────────────
    @app.get("/login")
    def login_page():
        """Giriş sayfası (statik HTML). Zaten giriş yapılmışsa panele yönlendir."""
        if session.get("user"):
            return redirect("/")
        return send_from_directory(_HTTP_DIR / "static", "login.html")

    @app.post("/login")
    def login_submit():
        """
        Kullanıcı adı + şifre ile giriş. Form veya JSON kabul eder.

        Doğruysa session'a yaz + kalıcı yap. Yanlışsa 401 — kullanıcı adının var
        olup olmadığını SIZDIRMA (aynı mesaj) + brute-force'a karşı küçük gecikme.
        """
        if user_repo is None:
            return jsonify({"ok": False, "error": "kullanıcı deposu yok"}), 503

        # Gövdeyi esnek al: JSON ya da form.
        data = request.get_json(silent=True) or request.form or {}
        username = (data.get("username") or "").strip()
        password = data.get("password") or ""

        user = user_repo.get_by_username(username) if username else None
        # Kullanıcı yoksa da check_password_hash çağrısına benzer maliyet için
        # doğrudan başarısızlığa düşeriz; mesaj her iki durumda AYNI (sızıntı yok).
        if user and check_password_hash(user["password_hash"], password):
            session["user"] = user["username"]
            session.permanent = True  # PERMANENT_SESSION_LIFETIME kadar açık kalır.
            return jsonify({"ok": True}), 200

        # Brute-force yavaşlatma — hatalı denemede küçük sabit gecikme.
        time.sleep(0.5)
        return jsonify({"ok": False, "error": "kullanıcı adı veya şifre hatalı"}), 401

    @app.post("/logout")
    def logout():
        """Oturumu tamamen temizle."""
        session.clear()
        return jsonify({"ok": True}), 200

    @app.get("/api/me")
    def api_me():
        """Giriş durumu — panel açılışta bunu sorar. Giriş yoksa 401 (açık uç)."""
        u = session.get("user")
        if u:
            return jsonify({"ok": True, "username": u}), 200
        return jsonify({"ok": False, "error": "giriş gerekli"}), 401

    @app.get("/api/users")
    @login_required
    def api_list_users():
        """Kullanıcı listesi (şifre hash'i HARİÇ). Yalnızca giriş yapmış kullanıcı."""
        if user_repo is None:
            return jsonify({"ok": False, "error": "kullanıcı deposu yok"}), 503
        return jsonify({"ok": True, "users": user_repo.list_users()}), 200

    @app.post("/api/users")
    @login_required
    def api_create_user():
        """
        Yeni kullanıcı oluştur (giriş yapmış kullanıcı yetkilidir).

        Doğrulama: kullanıcı adı 3+ karakter alfanumerik+.+_, şifre 6+ karakter.
        Şifre generate_password_hash ile hash'lenir; düz metin saklanmaz.
        Çakışmada 409.
        """
        if user_repo is None:
            return jsonify({"ok": False, "error": "kullanıcı deposu yok"}), 503

        data = request.get_json(silent=True) or request.form or {}
        username = (data.get("username") or "").strip()
        password = data.get("password") or ""

        # Girdi doğrulama — hatalıysa 400 net mesaj.
        err = validate_username(username) or validate_password(password)
        if err:
            return jsonify({"ok": False, "error": err}), 400

        pw_hash = generate_password_hash(password, method="pbkdf2:sha256")
        new_id = user_repo.create_user(
            username, pw_hash, created_by=session.get("user")
        )
        if new_id is None:
            # UNIQUE ihlali → kullanıcı adı zaten var.
            return jsonify({"ok": False, "error": "bu kullanıcı adı zaten var"}), 409
        return jsonify({"ok": True}), 200

    @app.get("/")
    @login_required
    def dashboard():
        """Basit kontrol paneli (statik HTML; iş kuralı yok). Giriş gerekir."""
        return send_from_directory(_HTTP_DIR / "static", "index.html")

    @app.get("/health")
    def health():
        """Sağlık ucu — broker probe + mod bilgisi. Token/giriş aranmaz (probe için açık)."""
        return jsonify(system_health.execute()), 200

    # ─────────────────────────────────────────────────────────────────────
    # Canlı ayarlar — panel buradan okur/yazar (yeniden başlatma gerekmez).
    # GET açık (sadece okuma); POST token korumalı (varsa) — ayar değiştirmek hassas.
    # ─────────────────────────────────────────────────────────────────────
    @app.get("/api/settings")
    @login_required
    def get_settings():
        """
        Panel canlı ayarları + .env bağlantı durumu.

        İki ayrı kapı vardır (karıştırılmamalı):
            1) settings.binance_enabled  → panel şalteri (anında aç/kapa)
            2) connection.enable_binance → .env ENABLE_BINANCE (yeniden başlatma gerekir)
        Emir ancak İKİSİ de açıkken gider.
        """
        if runtime_config is None:
            return jsonify({"ok": False, "error": "runtime config yok"}), 404

        from indicator_bot.delivery.http.app_factory import CONFIG_SETTINGS_KEY

        app_settings = app.config.get(CONFIG_SETTINGS_KEY)
        # .env / Settings katmanı — panel şalterinden bağımsız "gerçek bağlantı" durumu.
        connection = {
            "enable_binance": bool(getattr(app_settings, "enable_binance", False)),
            "has_api_keys": bool(
                getattr(app_settings, "binance_api_key", None)
                and getattr(app_settings, "binance_api_secret", None)
            ),
            "trade_mode": getattr(app_settings, "trade_mode", "futures"),
            # Breakout / fon (Faz 33–34) — live = Playwright oturum
            "breakout_mode": getattr(app_settings, "breakout_mode", "paper"),
            "breakout_configured": False,
            "breakout_proxy_configured": bool(
                getattr(app_settings, "breakout_proxy_url", None)
            ),
            "fund_worker_token_configured": bool(
                getattr(app_settings, "fund_worker_token", None)
                or getattr(app_settings, "webhook_token", None)
            ),
            "fund_remote_pending": 0,
            # ngrok istek inspector — docker-compose'ta 4040 (4001 değil).
            "ngrok_inspector_url": os.environ.get(
                "NGROK_INSPECTOR_URL", "http://localhost:4040"
            ),
        }
        if fund_remote_jobs is not None:
            try:
                connection["fund_remote_pending"] = int(
                    fund_remote_jobs.pending_count()
                )
            except Exception:  # noqa: BLE001
                pass
        try:
            from indicator_bot.infrastructure.fund.playwright_terminal import (
                default_paths,
                storage_exists,
            )
            from pathlib import Path

            db = getattr(app_settings, "db_path", None) or "./data/bot.db"
            data_dir = (
                Path("./data")
                if db in (":memory:", "")
                else Path(db).resolve().parent
            )
            paths = default_paths(data_dir)
            connection["breakout_configured"] = storage_exists(paths["storage"])
        except Exception:  # noqa: BLE001
            connection["breakout_configured"] = bool(
                getattr(app_settings, "breakout_api_key", None)
                and getattr(app_settings, "breakout_api_secret", None)
            )
        try:
            from indicator_bot.infrastructure.fund.session_watch import (
                read_session_status,
            )

            connection["breakout_session"] = read_session_status(app_settings)
        except Exception:  # noqa: BLE001
            connection["breakout_session"] = {
                "ok": False,
                "state": "unknown",
                "note": "session status okunamadı",
            }
        try:
            from indicator_bot.infrastructure.fund.symbol_allowlist import FUND_SYMBOL_POOL

            connection["fund_symbol_pool"] = list(FUND_SYMBOL_POOL)
        except Exception:  # noqa: BLE001
            connection["fund_symbol_pool"] = []
        return jsonify({
            "ok": True,
            "settings": runtime_config.get(),
            "connection": connection,
            "fund_symbol_pool": connection.get("fund_symbol_pool") or [],
        }), 200

    @app.post("/api/settings")
    @login_required
    def post_settings():
        if runtime_config is None:
            return jsonify({"ok": False, "error": "runtime config yok"}), 404

        body = _parse_webhook_json_body()
        if not isinstance(body, dict):
            return jsonify({"ok": False, "error": "JSON gövde bekleniyor"}), 400

        # Panel oturumu (@login_required) yeterli; token yalnızca /webhook için.
        body = {k: v for k, v in body.items() if k != "token"}

        updated = runtime_config.update(body)
        return jsonify({"ok": True, "settings": updated}), 200

    # ─────────────────────────────────────────────────────────────────────
    # Web panel veri uçları (salt-okuma) — token aranmaz; yerel panel kullanımı.
    # ─────────────────────────────────────────────────────────────────────
    @app.get("/api/positions")
    @login_required
    def get_positions():
        """
        Açık pozisyonlar + (mümkünse) anlık fiyat ve anlık PnL.

        current/pnl_quote/pnl_pct yalnızca price_fetcher varsa ve sembolün anlık
        fiyatı çekilebildiyse doldurulur; aksi halde None (panel tolere eder).
        """
        if position_repo is None:
            return jsonify({"ok": False, "error": "position repo yok"}), 404

        fund_since_iso = _fund_panel_since_iso(runtime_config)
        binance_since_iso = _binance_panel_since_iso(runtime_config)
        runtime_cfg = runtime_config.get() if runtime_config is not None else {}
        fund_enabled = bool(runtime_cfg.get("fund_enabled"))
        binance_enabled = bool(runtime_cfg.get("binance_enabled", True))
        fund_fallback_pct = float(runtime_cfg.get("fund_fallback_stop_pct") or 1.2)

        open_rows = list(position_repo.list_open())
        try:
            open_rows.extend(position_repo.list_pending())
        except Exception:  # noqa: BLE001
            pass

        if fund_since_iso or binance_since_iso:
            filtered_rows = []
            for r in open_rows:
                broker = getattr(r, "broker", "binance") or "binance"
                opened_at = getattr(r, "opened_at", None)
                if broker == "fund" and fund_since_iso:
                    if not _fund_panel_opened_ok(opened_at, fund_since_iso):
                        continue
                if broker == "binance" and binance_since_iso:
                    if not _fund_panel_opened_ok(opened_at, binance_since_iso):
                        continue
                filtered_rows.append(r)
            open_rows = filtered_rows

        # Anlık fiyatları tek seferde çekmeyi dene (varsa). Hata olursa sessizce
        # boş sözlüğe düş — pozisyon listesi yine de dönsün.
        prices: dict = {}
        if price_fetcher is not None and open_rows:
            try:
                symbols = [r.symbol_binance for r in open_rows]
                fetched = price_fetcher(symbols)
                if isinstance(fetched, dict):
                    prices = fetched
            except Exception:  # noqa: BLE001 — fiyat çekimi panel için kritik değil
                prices = {}

        positions = []
        for r in open_rows:
            entry = r.entry_price
            qty = r.executed_qty
            current = prices.get(r.symbol_binance)
            # current float'a normalize et (fetcher str dönebilir).
            if current is not None:
                try:
                    current = float(current)
                except (TypeError, ValueError):
                    current = None

            # Anlık PnL — yalnızca OPEN (dolmuş) pozisyonlarda.
            # PENDING limitte qty/entry plan; piyasa PnL yanıltıcı yeşil/kırmızı gösterir.
            pnl_quote = None
            pnl_pct = None
            pnl_r = None
            expected_pnl_quote = None
            notional = None
            status = getattr(r, "status", "OPEN") or "OPEN"
            if entry is not None and qty is not None:
                notional = round(float(entry) * float(qty), 8)
            if (
                status != "PENDING"
                and current is not None
                and entry is not None
                and qty is not None
            ):
                if str(r.side).upper() == "LONG":
                    pnl_quote = (current - float(entry)) * float(qty)
                else:  # SHORT
                    pnl_quote = (float(entry) - current) * float(qty)
                pnl_quote = round(pnl_quote, 8)
                # Yüzde: giriş notional'ına göre (entry*qty), payda 0 değilse.
                base = float(entry) * float(qty)
                pnl_pct = round((pnl_quote / base) * 100.0, 4) if base else None

            # Anlık R + TP'de beklenen kazanç (Faz 32).
            stop = r.stop_price
            tp = r.tp_price
            stop_tp_source = "webhook" if (stop is not None or tp is not None) else None
            broker_id = getattr(r, "broker", "binance") or "binance"
            if broker_id == "fund" and entry is not None and fund_enabled:
                from indicator_bot.infrastructure.fund.open_sync import fund_effective_stop_tp

                prev_stop, prev_tp = stop, tp
                stop, tp = fund_effective_stop_tp(
                    entry, r.side, stop, tp, pct=fund_fallback_pct
                )
                if (prev_stop is None or prev_tp is None) and stop is not None and tp is not None:
                    stop_tp_source = "estimated" if (prev_stop is None and prev_tp is None) else "webhook"
            planned = getattr(r, "planned_r", None)
            if entry is not None and stop is not None:
                is_long = str(r.side).upper() == "LONG"
                risk = (float(entry) - float(stop)) if is_long else (float(stop) - float(entry))
                if risk and abs(risk) > 0:
                    if status != "PENDING" and current is not None:
                        diff = (current - float(entry)) if is_long else (float(entry) - current)
                        pnl_r = round(diff / risk, 4)
                    # Beklenen quote kazanç @ TP: planned_r × risk × qty
                    # planned_r yoksa TP fiyatından türet.
                    r_target = planned
                    if r_target is None and tp is not None:
                        tp_diff = (float(tp) - float(entry)) if is_long else (float(entry) - float(tp))
                        r_target = tp_diff / risk if abs(risk) > 0 else None
                    if r_target is not None and qty is not None:
                        expected_pnl_quote = round(float(r_target) * abs(risk) * float(qty), 8)

            positions.append(
                {
                    "id": r.id,
                    "symbol": r.symbol_binance,
                    "side": r.side,
                    "broker": getattr(r, "broker", "binance"),
                    "status": status,
                    "entry": entry,
                    "current": current,
                    "qty": qty,
                    "notional": notional,
                    "pnl_quote": pnl_quote,
                    "pnl_pct": pnl_pct,
                    "pnl_r": pnl_r,
                    "planned_r": planned,
                    "expected_pnl_quote": expected_pnl_quote,
                    "stop": stop,
                    "tp": tp,
                    "stop_tp_source": stop_tp_source,
                    "opened_at": r.opened_at,
                    "limit_expires_at": getattr(r, "limit_expires_at", None),
                }
            )

        if not fund_enabled:
            positions = [p for p in positions if (p.get("broker") or "binance") != "fund"]

        live_snapshot: dict = {}
        fund_live_count = 0
        if fund_enabled:
            live_snapshot = _read_fund_live_snapshot(settings) if settings else {}
            if live_snapshot.get("positions"):
                positions = _merge_fund_live_into_positions(
                    positions, live_snapshot, fallback_pct=fund_fallback_pct
                )
            fund_live_count = len(live_snapshot.get("positions") or [])

        if binance_enabled and settings is not None:
            try:
                from indicator_bot.infrastructure.binance_futures.position import (
                    list_futures_open_positions,
                )

                fx_rows = list_futures_open_positions(settings)
                if fx_rows:
                    positions = _merge_binance_live_into_positions(positions, fx_rows)
            except Exception:  # noqa: BLE001
                pass

        return jsonify({
            "ok": True,
            "positions": positions,
            "brokers": {
                "fund_enabled": fund_enabled,
                "binance_enabled": binance_enabled,
            },
            "fund_live": {
                "updated_at": live_snapshot.get("updated_at"),
                "wallet": live_snapshot.get("wallet"),
                "open_count": live_snapshot.get("open_count") or fund_live_count,
                "positions": (live_snapshot.get("positions") or []) if fund_enabled else [],
            },
            "fund_panel_since": (
                runtime_config.get().get("fund_panel_since")
                if runtime_config is not None else None
            ),
            "counts": {
                "all": len(positions),
                "binance": sum(
                    1 for p in positions
                    if (p.get("broker") or "binance") == "binance"
                ),
                "fund": sum(
                    1 for p in positions
                    if (p.get("broker") or "") == "fund"
                ),
            },
        }), 200

    @app.post("/api/positions/<int:position_id>/close")
    @login_required
    def close_position(position_id: int):
        """
        Panelden manuel pozisyon kapatma (Faz 32).

        - Binance OPEN  → reduceOnly MARKET + DB MANUAL
        - Binance PENDING → limit emir iptal + DB CANCELLED
        - Fund (stub)   → yalnızca DB (API yok)
        """
        from datetime import datetime, timezone

        if position_repo is None:
            return jsonify({"ok": False, "error": "position repo yok"}), 404

        row = None
        try:
            row = position_repo.get_active_by_id(position_id)
        except Exception:  # noqa: BLE001
            # Eski repo sürümü: listeden bul.
            for cand in list(position_repo.list_open()) + list(
                getattr(position_repo, "list_pending", lambda: [])()
            ):
                if cand.id == position_id:
                    row = cand
                    break
        if row is None:
            return jsonify({"ok": False, "error": "açık/pending pozisyon bulunamadı"}), 404

        broker = getattr(row, "broker", "binance") or "binance"
        status = getattr(row, "status", "OPEN") or "OPEN"
        now_iso = datetime.now(timezone.utc).isoformat()
        close_price = None
        close_reason = "MANUAL"
        exchange_ok = True
        exchange_err = None

        # ── Borsada kapat / iptal ─────────────────────────────────────────
        if broker == "binance" and order_executor is not None:
            close_fn = getattr(order_executor, "close_open_position", None)
            cancel_fn = getattr(order_executor, "cancel_limit_entry", None)
            if status == "PENDING":
                close_reason = "CANCELLED"
                oid = getattr(row, "entry_order_id", None)
                if cancel_fn is not None and oid:
                    exchange_ok, exchange_err = cancel_fn(row.symbol_binance, int(oid))
                    if not exchange_ok:
                        return jsonify({
                            "ok": False,
                            "error": exchange_err or "limit iptal başarısız",
                        }), 502
            elif close_fn is not None:
                exchange_ok, close_price, exchange_err = close_fn(
                    row.symbol_binance,
                    side=row.side,
                    qty=row.executed_qty,
                )
                if not exchange_ok:
                    return jsonify({
                        "ok": False,
                        "error": exchange_err or "borsa kapatma başarısız",
                    }), 502
            # close_fn yok (StubOrderExecutor / dry-run) → sadece DB kapanışı.
        elif broker == "fund":
            # Breakout fund executor (paper: DB; live: API).
            ex = fund_executor
            if status == "PENDING":
                close_reason = "CANCELLED"
                oid = getattr(row, "entry_order_id", None)
                cancel_fn = getattr(ex, "cancel_limit_entry", None) if ex else None
                if cancel_fn is not None and oid:
                    exchange_ok, exchange_err = cancel_fn(row.symbol_binance, int(oid))
                    if not exchange_ok:
                        return jsonify({
                            "ok": False,
                            "error": exchange_err or "fon limit iptal başarısız",
                        }), 502
            else:
                close_fn = getattr(ex, "close_open_position", None) if ex else None
                if close_fn is not None:
                    exchange_ok, close_price, exchange_err = close_fn(
                        row.symbol_binance,
                        side=row.side,
                        qty=row.executed_qty,
                    )
                    if not exchange_ok:
                        return jsonify({
                            "ok": False,
                            "error": exchange_err or "fon kapatma başarısız",
                        }), 502
        elif broker == "binance":
            if status == "PENDING":
                close_reason = "CANCELLED"

        # Anlık fiyat yoksa price_fetcher'dan dene (PnL için).
        if close_price is None and price_fetcher is not None and status == "OPEN":
            try:
                prices = price_fetcher([row.symbol_binance]) or {}
                p = prices.get(row.symbol_binance)
                if p is not None:
                    close_price = float(p)
            except Exception:  # noqa: BLE001
                pass

        # PnL (tracker ile aynı formül).
        pnl_quote = None
        pnl_r = None
        entry = row.entry_price
        stop = row.stop_price
        qty = row.executed_qty
        if close_price is not None and entry is not None:
            is_long = str(row.side).upper() == "LONG"
            diff = (close_price - float(entry)) if is_long else (float(entry) - close_price)
            if qty is not None:
                pnl_quote = round(diff * float(qty), 8)
            if stop is not None:
                risk = (float(entry) - float(stop)) if is_long else (float(stop) - float(entry))
                if risk and abs(risk) > 0:
                    pnl_r = round(diff / risk, 4)

        try:
            position_repo.close(
                row.id,
                closed_at_iso=now_iso,
                close_price=close_price,
                close_reason=close_reason,
                pnl_quote=pnl_quote,
                pnl_r=pnl_r,
            )
        except Exception as exc:  # noqa: BLE001
            return jsonify({"ok": False, "error": f"DB kapatma hatası: {exc}"}), 500

        # Fon günlük risk sayacı.
        if daily_risk is not None and broker == "fund" and close_reason == "MANUAL":
            try:
                fund_r = 1.0
                if runtime_config is not None:
                    fund_r = float(runtime_config.get().get("fund_risk_r", 1.0))
                daily_risk.record_close(
                    broker,
                    close_reason=close_reason,
                    pnl_r=pnl_r,
                    fund_risk_r=fund_r,
                )
            except Exception:  # noqa: BLE001
                pass

        return jsonify({
            "ok": True,
            "position_id": row.id,
            "close_reason": close_reason,
            "close_price": close_price,
            "pnl_quote": pnl_quote,
            "pnl_r": pnl_r,
        }), 200

    @app.post("/api/fund/test-limit")
    @login_required
    def fund_test_limit():
        """
        Panel Fund bağlantı testi: Playwright ile mini DOGE LIMIT atıp iptal eder.

        Body (opsiyonel JSON):
          symbol (default DOGEUSDT), side (LONG), price (0.01), qty (10),
          cancel (true) — dolmasın diye düşük fiyat + iptal.
        Cloudflare/oturum sorununda ok=false + hata metni.
        90–180 sn sürebilir.
        """
        if settings is None:
            return jsonify({"ok": False, "error": "settings yok"}), 500

        body = request.get_json(silent=True) or {}
        symbol = str(body.get("symbol") or "DOGEUSDT").strip().upper()
        if not symbol.endswith("USDT"):
            symbol = f"{symbol}USDT"
        side = str(body.get("side") or "LONG").strip().upper()
        if side not in ("LONG", "SHORT"):
            return jsonify({"ok": False, "error": "side LONG|SHORT olmalı"}), 400
        try:
            price = float(body.get("price", 0.01))
            qty = float(body.get("qty", 10))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "price/qty sayı olmalı"}), 400
        if price <= 0 or qty <= 0:
            return jsonify({"ok": False, "error": "price ve qty > 0 olmalı"}), 400
        cancel_after = body.get("cancel", True)
        if isinstance(cancel_after, str):
            cancel_after = cancel_after.strip().lower() not in ("0", "false", "no")

        mode = (getattr(settings, "breakout_mode", None) or "paper").strip().lower()
        if mode == "remote":
            if fund_remote_jobs is None:
                return jsonify({"ok": False, "error": "remote jobs repo yok"}), 500
            job_id = fund_remote_jobs.enqueue(
                action="place_limit",
                payload={
                    "symbol": symbol,
                    "side": side,
                    "price": price,
                    "qty": qty,
                    "cancel_after": bool(cancel_after),
                    "test": True,
                },
            )
            return jsonify({
                "ok": True,
                "mode": "remote",
                "job_id": job_id,
                "message": (
                    f"Test işi #{job_id} kuyruğa alındı — "
                    "PC'de fund_local_worker çalışıyorsa DOGE mini LIMIT atar."
                ),
            }), 200
        if mode != "live":
            return jsonify({
                "ok": False,
                "error": (
                    f"BREAKOUT_MODE={mode} — test için live (sunucu) veya "
                    "remote (PC worker) gerekir."
                ),
            }), 400

        try:
            from indicator_bot.infrastructure.fund.playwright_orders import (
                run_panel_connectivity_test,
            )

            t0 = time.time()
            result = run_panel_connectivity_test(
                settings,
                symbol=symbol,
                side=side,
                price=price,
                qty=qty,
                cancel_after=bool(cancel_after),
            )
            result["elapsed_s"] = round(time.time() - t0, 1)
            return jsonify(result), 200
        except Exception as exc:  # noqa: BLE001
            return jsonify({
                "ok": False,
                "error": str(exc),
                "hint": (
                    "Cloudflare / oturum / UI yüklenemedi olabilir. "
                    "data/breakout_shots/panel_test_error*.png kontrol et."
                ),
            }), 200

    @app.post("/api/fund/jobs/enqueue")
    def fund_jobs_enqueue():
        """
        Worker/script: place_limit job kuyruğa ekle.
        Auth: X-Fund-Worker-Token.
        Body: { action, payload } veya doğrudan place_limit alanları.
        """
        if not _fund_worker_token_ok():
            return jsonify({"ok": False, "error": "unauthorized"}), 401
        if fund_remote_jobs is None:
            return jsonify({"ok": False, "error": "remote jobs yok"}), 500
        body = request.get_json(silent=True) or {}
        action = str(body.get("action") or "place_limit").strip()
        payload = body.get("payload")
        if not isinstance(payload, dict):
            payload = {
                k: body[k]
                for k in (
                    "symbol", "side", "price", "qty", "stop", "tp",
                    "client_order_id", "timeframe", "expires_at",
                )
                if k in body
            }
        if action == "place_limit":
            for req_key in ("symbol", "side", "price", "qty", "stop", "tp"):
                if payload.get(req_key) is None:
                    return jsonify({
                        "ok": False,
                        "error": f"place_limit için {req_key} gerekli",
                    }), 400
        job_id = fund_remote_jobs.enqueue(action=action, payload=payload)
        return jsonify({"ok": True, "job_id": job_id, "action": action}), 200

    @app.post("/api/fund/jobs/claim")
    def fund_jobs_claim():
        """PC worker: sıradaki pending işi claim et. Auth: X-Fund-Worker-Token."""
        if not _fund_worker_token_ok():
            return jsonify({"ok": False, "error": "unauthorized"}), 401
        if fund_remote_jobs is None:
            return jsonify({"ok": False, "error": "remote jobs yok"}), 500
        body = request.get_json(silent=True) or {}
        worker_id = str(body.get("worker_id") or "pc").strip() or "pc"
        job = fund_remote_jobs.claim_next(worker_id)
        if job is None:
            return jsonify({"ok": True, "job": None}), 200
        return jsonify({"ok": True, "job": job}), 200

    @app.post("/api/fund/jobs/<int:job_id>/complete")
    def fund_jobs_complete(job_id: int):
        """PC worker: iş sonucu bildir."""
        if not _fund_worker_token_ok():
            return jsonify({"ok": False, "error": "unauthorized"}), 401
        if fund_remote_jobs is None:
            return jsonify({"ok": False, "error": "remote jobs yok"}), 500
        body = request.get_json(silent=True) or {}
        ok = bool(body.get("ok", False))
        result = body.get("result") if isinstance(body.get("result"), dict) else {}
        error = body.get("error")
        if error is not None:
            error = str(error)[:500]
        done = fund_remote_jobs.complete(
            job_id, ok=ok, result=result, error=error
        )
        if not done:
            return jsonify({
                "ok": False,
                "error": "job bulunamadı veya claimed değil",
            }), 404

        # PENDING pozisyonu worker sonucuna bağla (sahte paper fill olmasın).
        sync = None
        if position_repo is not None:
            try:
                sync = _sync_fund_pending_from_job(
                    position_repo,
                    job_id=job_id,
                    jobs=fund_remote_jobs,
                    ok=ok,
                    result=result or {},
                )
            except Exception as exc:  # noqa: BLE001
                sync = {"ok": False, "error": str(exc)[:200]}

        return jsonify({"ok": True, "job_id": job_id, "position_sync": sync}), 200

    def _sync_fund_pending_from_job(
        repo,
        *,
        job_id: int,
        jobs,
        ok: bool,
        result: dict,
    ) -> dict:
        """
        place_limit job:
          ok + pending → PENDING kalır (limit Breakout'ta, fill/TP-SL watchlist).
          ok + tpsl_verified → OPEN.
          fail → PENDING CANCELLED.
        """
        job = jobs.get(job_id) if jobs is not None else None
        if not job:
            return {"ok": False, "error": "job yok"}
        action = (job.get("action") or "").strip()
        payload = job.get("payload") or {}
        if not isinstance(payload, dict):
            payload = {}
        if action != "place_limit":
            return {"ok": True, "skipped": True, "reason": "not place_limit"}
        if payload.get("test"):
            return {"ok": True, "skipped": True, "reason": "test job"}

        client_oid = payload.get("client_order_id")
        row = None
        if client_oid is not None:
            try:
                row = repo.find_pending_by_entry_order(int(client_oid), broker="fund")
            except (TypeError, ValueError):
                row = None
        if row is None:
            # Yedek: sembol+side ile en son PENDING
            sym = str(payload.get("symbol") or "").upper()
            side = str(payload.get("side") or "").upper()
            for p in repo.list_pending(broker="fund"):
                if sym and p.symbol_binance != sym:
                    continue
                if side and str(p.side).upper() != side:
                    continue
                row = p
                break
        if row is None:
            return {"ok": False, "error": "eşleşen PENDING yok"}

        from datetime import datetime, timezone

        now_iso = datetime.now(timezone.utc).isoformat()
        if ok:
            if result.get("pending") and not result.get("tpsl_verified"):
                return {
                    "ok": True,
                    "action": "limit_placed",
                    "position_id": row.id,
                }
            fill_px = float(
                result.get("price") or row.entry_price or payload.get("price") or 0
            )
            qty = float(
                result.get("qty") or row.executed_qty or payload.get("qty") or 0
            )
            oid = result.get("order_id")
            repo.activate_pending(
                row.id,
                entry_price=fill_px or float(row.entry_price or 0),
                executed_qty=qty or float(row.executed_qty or 0),
                tp_order_id=int(oid) if oid else None,
                sl_order_id=None,
            )
            return {"ok": True, "action": "activated", "position_id": row.id}

        repo.close(
            row.id,
            closed_at_iso=now_iso,
            close_price=None,
            close_reason="CANCELLED",
            pnl_quote=None,
            pnl_r=None,
        )
        return {"ok": True, "action": "cancelled", "position_id": row.id}

    @app.post("/api/fund/pending/activate")
    def fund_pending_activate():
        """Worker: limit doldu (+ opsiyonel TP/SL) → PENDING'i OPEN yap."""
        if not _fund_worker_token_ok():
            return jsonify({"ok": False, "error": "unauthorized"}), 401
        if position_repo is None:
            return jsonify({"ok": False, "error": "position repo yok"}), 500
        body = request.get_json(silent=True) or {}
        client_oid = body.get("client_order_id")
        if client_oid is None:
            return jsonify({"ok": False, "error": "client_order_id gerekli"}), 400
        try:
            oid_int = int(client_oid)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "client_order_id geçersiz"}), 400

        row = position_repo.find_pending_by_entry_order(oid_int, broker="fund")
        reactivated = False
        if row is None:
            row = position_repo.find_by_entry_order(oid_int, broker="fund")
            if row is None:
                return jsonify({"ok": False, "error": "pozisyon bulunamadı"}), 404
            reactivated = True

        fill_px = float(body.get("price") or row.entry_price or 0)
        qty = float(body.get("qty") or row.executed_qty or 0)
        stop_px = body.get("stop")
        tp_px = body.get("tp")
        stop_f = float(stop_px) if stop_px is not None else row.stop_price
        tp_f = float(tp_px) if tp_px is not None else row.tp_price

        ok = position_repo.activate_fund_fill(
            row.id,
            entry_price=fill_px or float(row.entry_price or 0),
            executed_qty=qty or float(row.executed_qty or 0),
            stop_price=stop_f,
            tp_price=tp_f,
        )
        if not ok:
            return jsonify({"ok": False, "error": "OPEN yapılamadı (durum uygun değil)"}), 409
        return jsonify({
            "ok": True,
            "position_id": row.id,
            "reactivated": reactivated,
            "tpsl_verified": bool(body.get("tpsl_verified")),
        }), 200

    @app.post("/api/fund/pending/cancel")
    def fund_pending_cancel():
        """Worker: GTD doldu → PENDING kapat."""
        if not _fund_worker_token_ok():
            return jsonify({"ok": False, "error": "unauthorized"}), 401
        if position_repo is None:
            return jsonify({"ok": False, "error": "position repo yok"}), 500
        body = request.get_json(silent=True) or {}
        client_oid = body.get("client_order_id")
        if client_oid is None:
            return jsonify({"ok": False, "error": "client_order_id gerekli"}), 400
        try:
            row = position_repo.find_pending_by_entry_order(
                int(client_oid), broker="fund"
            )
        except (TypeError, ValueError):
            row = None
        if row is None:
            return jsonify({"ok": True, "skipped": True, "reason": "zaten yok"}), 200
        from datetime import datetime, timezone

        position_repo.close(
            row.id,
            closed_at_iso=datetime.now(timezone.utc).isoformat(),
            close_price=None,
            close_reason="CANCELLED",
            pnl_quote=None,
            pnl_r=None,
        )
        return jsonify({"ok": True, "position_id": row.id}), 200

    @app.get("/api/fund/open/list")
    def fund_open_list():
        """Worker: DB'deki fund OPEN pozisyonları (Breakout senkronu)."""
        if not _fund_worker_token_ok():
            return jsonify({"ok": False, "error": "unauthorized"}), 401
        if position_repo is None:
            return jsonify({"ok": False, "error": "position repo yok"}), 500
        rows = list(position_repo.list_open(broker="fund"))
        return jsonify({
            "ok": True,
            "positions": [
                {
                    "id": r.id,
                    "symbol": r.symbol_binance,
                    "side": r.side,
                    "entry": r.entry_price,
                    "qty": r.executed_qty,
                    "stop": r.stop_price,
                    "tp": r.tp_price,
                }
                for r in rows
            ],
        }), 200

    @app.post("/api/fund/open/mark-closed")
    def fund_open_mark_closed():
        """
        Worker: Breakout'ta artık yok → DB'de kapat (TP/SL/MANUAL otomatik).
        Body: position_id, close_price (opsiyonel)
        """
        if not _fund_worker_token_ok():
            return jsonify({"ok": False, "error": "unauthorized"}), 401
        if position_repo is None:
            return jsonify({"ok": False, "error": "position repo yok"}), 500

        from datetime import datetime, timezone

        from indicator_bot.infrastructure.fund.open_sync import (
            compute_fund_pnl,
            infer_fund_close_reason,
            is_plausible_fund_pnl,
        )
        from indicator_bot.infrastructure.position_tracker.tracker import (
            _format_close_message,
        )
        from indicator_bot.infrastructure.telegram.notify import send_telegram_message

        body = request.get_json(silent=True) or {}
        try:
            pid = int(body.get("position_id"))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "position_id gerekli"}), 400

        notify_q = body.get("notify", True)
        send_notify = str(notify_q).strip().lower() not in ("0", "false", "no")

        row = position_repo.get_active_by_id(pid)
        if row is None or getattr(row, "broker", "") != "fund":
            return jsonify({"ok": True, "skipped": True, "reason": "zaten kapalı"}), 200

        close_price = body.get("close_price")
        if close_price is not None:
            try:
                close_price = float(close_price)
            except (TypeError, ValueError):
                close_price = None

        if close_price is None and price_fetcher is not None:
            try:
                prices = price_fetcher([row.symbol_binance]) or {}
                p = prices.get(row.symbol_binance)
                if p is not None:
                    close_price = float(p)
            except Exception:  # noqa: BLE001
                pass

        close_reason = infer_fund_close_reason(
            row.side,
            row.entry_price,
            row.stop_price,
            row.tp_price,
            close_price,
        )
        pnl_quote, pnl_r = compute_fund_pnl(
            row.side,
            row.entry_price,
            row.stop_price,
            row.executed_qty,
            close_price,
        )
        max_notional = 10_000.0
        alerts_ok = True
        if runtime_config is not None:
            try:
                cfg = runtime_config.get()
                max_notional = float(cfg.get("fund_max_notional_usdt", max_notional))
                alerts_ok = bool(cfg.get("alerts_enabled", True))
            except (TypeError, ValueError):
                pass
        if not is_plausible_fund_pnl(
            pnl_quote, pnl_r, max_notional_usdt=max_notional
        ):
            pnl_quote = None
            pnl_r = None
            if close_reason in ("TP", "SL"):
                close_reason = "MANUAL"
        now_iso = datetime.now(timezone.utc).isoformat()
        position_repo.close(
            pid,
            closed_at_iso=now_iso,
            close_price=close_price,
            close_reason=close_reason,
            pnl_quote=pnl_quote,
            pnl_r=pnl_r,
        )

        telegram_sent = False
        if (
            send_notify
            and alerts_ok
            and settings is not None
            and settings.telegram_bot_token
            and settings.telegram_chat_id
            and pnl_quote is not None
            and not position_repo.fund_close_notify_recent(
                row.symbol_binance, row.side
            )
        ):
            msg = _format_close_message(
                symbol=row.symbol_binance,
                side=row.side,
                reason=close_reason,
                close_price=close_price,
                pnl_quote=pnl_quote,
                pnl_r=pnl_r,
            )
            telegram_sent = False
            try:
                telegram_sent = send_telegram_message(
                    bot_token=settings.telegram_bot_token,
                    chat_id=settings.telegram_chat_id,
                    text=msg,
                )
                if telegram_sent:
                    position_repo.add_event(
                        pid,
                        at_iso=now_iso,
                        kind="close_notified",
                        detail={"message": msg, "reason": close_reason},
                        sent_to_telegram=True,
                    )
            except Exception:  # noqa: BLE001
                pass

        if daily_risk is not None and close_reason in ("SL", "TP", "MANUAL"):
            try:
                fund_r = 1.0
                if runtime_config is not None:
                    fund_r = float(runtime_config.get().get("fund_risk_r", 1.0))
                daily_risk.record_close(
                    "fund",
                    close_reason=close_reason,
                    pnl_r=pnl_r,
                    fund_risk_r=fund_r,
                )
            except Exception:  # noqa: BLE001
                pass

        return jsonify({
            "ok": True,
            "position_id": pid,
            "symbol": row.symbol_binance,
            "close_reason": close_reason,
            "close_price": close_price,
            "pnl_quote": pnl_quote,
            "pnl_r": pnl_r,
            "telegram_sent": bool(telegram_sent),
        }), 200

    @app.get("/api/fund/jobs")
    @login_required
    def fund_jobs_list():
        """Panel: son remote job'lar."""
        if fund_remote_jobs is None:
            return jsonify({"ok": False, "error": "remote jobs yok"}), 404
        try:
            limit = int(request.args.get("limit", 20))
        except (TypeError, ValueError):
            limit = 20
        return jsonify({
            "ok": True,
            "pending": fund_remote_jobs.pending_count(),
            "jobs": fund_remote_jobs.list_recent(limit),
        }), 200

    @app.post("/api/fund/jobs/<int:job_id>/cancel")
    @login_required
    def fund_jobs_cancel(job_id: int):
        """Panel: bekleyen (pending) işi iptal et. claimed/done iptal edilemez."""
        if fund_remote_jobs is None:
            return jsonify({"ok": False, "error": "remote jobs yok"}), 404
        job = fund_remote_jobs.get(job_id)
        if job is None:
            return jsonify({"ok": False, "error": "job yok"}), 404
        status = job.get("status")
        if status != "pending":
            return jsonify({
                "ok": False,
                "error": (
                    f"status={status} — sadece pending iptal edilir. "
                    "claimed ise PC worker zaten çalışıyor (Ctrl+C ile durdur)."
                ),
                "job": job,
            }), 400
        if not fund_remote_jobs.cancel_pending(job_id):
            return jsonify({"ok": False, "error": "iptal başarısız (artık pending değil)"}), 409
        return jsonify({"ok": True, "job_id": job_id, "status": "cancelled"}), 200

    @app.post("/api/fund/live/push")
    def fund_live_push():
        """
        PC worker: Breakout canlı snapshot → önbellek + DB upsert.
        Body: { wallet, positions, open_count, updated_at }
        """
        if not _fund_worker_token_ok():
            return jsonify({"ok": False, "error": "unauthorized"}), 401
        if position_repo is None:
            return jsonify({"ok": False, "error": "position repo yok"}), 500

        from datetime import datetime, timezone

        from indicator_bot.infrastructure.fund.live_cache import write_snapshot

        body = request.get_json(silent=True) or {}
        now_iso = str(body.get("updated_at") or datetime.now(timezone.utc).isoformat())
        snapshot = {
            "ok": True,
            "updated_at": now_iso,
            "wallet": body.get("wallet") or {},
            "positions": body.get("positions") or [],
            "open_count": body.get("open_count") or len(body.get("positions") or []),
        }
        if settings is not None:
            write_snapshot(snapshot, _fund_live_snapshot_path(settings))

        sync_stats = {"inserted": 0, "updated": 0, "reactivated": 0}
        items = snapshot.get("positions") or []
        if items:
            sync_stats = position_repo.sync_fund_opens_from_breakout(
                items, opened_at_iso=now_iso
            )

        return jsonify({
            "ok": True,
            "snapshot": {
                "open_count": snapshot.get("open_count"),
                "updated_at": now_iso,
            },
            "db_sync": sync_stats,
        }), 200

    @app.get("/api/fund/live")
    @login_required
    def fund_live_get():
        """Panel: son Breakout canlı snapshot."""
        snap = _read_fund_live_snapshot(settings) if settings else {}
        return jsonify({"ok": True, "live": snap}), 200

    @app.get("/api/fund/status")
    @login_required
    def fund_status():
        """Fon paneli: mod, oturum, kuyruk, açık pozisyonlar, son işler."""
        from indicator_bot.delivery.http.app_factory import CONFIG_SETTINGS_KEY

        if position_repo is None:
            return jsonify({"ok": False, "error": "position repo yok"}), 404

        fund_since_iso = _fund_panel_since_iso(runtime_config)
        cfg = runtime_config.get() if runtime_config is not None else {}
        app_settings = app.config.get(CONFIG_SETTINGS_KEY)

        open_rows = list(position_repo.list_open(broker="fund"))
        try:
            open_rows.extend(position_repo.list_pending(broker="fund"))
        except Exception:  # noqa: BLE001
            pass
        if fund_since_iso:
            open_rows = [
                r for r in open_rows
                if _fund_panel_opened_ok(getattr(r, "opened_at", None), fund_since_iso)
            ]

        include_cancelled = bool(cfg.get("include_cancelled_in_pnl", False))

        summary = position_repo.pnl_summary(
            broker="fund",
            include_cancelled=include_cancelled,
            opened_since=fund_since_iso,
        )
        recent_trades = position_repo.list_closed(
            8,
            broker="fund",
            include_cancelled=include_cancelled,
            opened_since=fund_since_iso,
        )

        pending_jobs = 0
        recent_jobs: list = []
        if fund_remote_jobs is not None:
            pending_jobs = fund_remote_jobs.pending_count()
            recent_jobs = fund_remote_jobs.list_recent(8)

        breakout_mode = getattr(app_settings, "breakout_mode", "paper") if app_settings else "paper"
        session = {"ok": False, "state": "unknown"}
        try:
            from indicator_bot.infrastructure.fund.session_watch import read_session_status

            session = read_session_status(app_settings)
        except Exception:  # noqa: BLE001
            pass

        positions = []
        for r in open_rows:
            positions.append({
                "id": r.id,
                "symbol": r.symbol_binance,
                "side": r.side,
                "status": getattr(r, "status", "OPEN") or "OPEN",
                "entry": r.entry_price,
                "qty": r.executed_qty,
                "stop": r.stop_price,
                "tp": r.tp_price,
                "opened_at": r.opened_at,
            })

        live_snapshot = _read_fund_live_snapshot(app_settings) if app_settings else {}
        live_positions = live_snapshot.get("positions") or []
        wallet = live_snapshot.get("wallet") or {}
        live_count = len(live_positions) if live_positions else 0
        display_count = max(len(positions), live_count)

        merged_positions = positions
        if bool(cfg.get("fund_enabled")):
            merged_positions = _merge_fund_live_into_positions(
                [dict(p) for p in positions],
                live_snapshot,
                fallback_pct=float(cfg.get("fund_fallback_stop_pct") or 1.2),
            )

        return jsonify({
            "ok": True,
            "breakout_mode": breakout_mode,
            "fund_enabled": bool(cfg.get("fund_enabled")),
            "fund_panel_since": cfg.get("fund_panel_since"),
            "fund_symbols": cfg.get("fund_symbols") or [],
            "fund_risk_r": cfg.get("fund_risk_r"),
            "session": session,
            "pending_jobs": pending_jobs,
            "open_count": display_count,
            "open_positions": merged_positions,
            "live": {
                "updated_at": live_snapshot.get("updated_at"),
                "wallet_usd": wallet.get("wallet_usd"),
                "equity_usd": wallet.get("equity_usd"),
                "account_balance": wallet.get("account_balance"),
                "positions": live_positions,
                "open_count": live_count,
            },
            "recent_jobs": recent_jobs,
            "recent_trades": recent_trades,
            "summary": summary,
        }), 200

    @app.post("/api/fund/panel/cleanup-stale")
    @login_required
    def fund_panel_cleanup_stale():
        """
        fund_panel_since öncesindeki fund OPEN/PENDING kayıtlarını DB'de kapatır.
        Breakout'ta hâlâ açık pozisyon varsa panelden manuel kapatın.
        """
        from datetime import datetime, timezone

        if position_repo is None:
            return jsonify({"ok": False, "error": "position repo yok"}), 404

        fund_since_iso = _fund_panel_since_iso(runtime_config)
        if not fund_since_iso:
            return jsonify({"ok": False, "error": "fund_panel_since tanımlı değil"}), 400

        now_iso = datetime.now(timezone.utc).isoformat()
        closed_ids = position_repo.close_broker_stale_open(
            "fund",
            before_iso=fund_since_iso,
            closed_at_iso=now_iso,
            close_reason="STALE_PANEL",
        )
        return jsonify({
            "ok": True,
            "closed_ids": closed_ids,
            "fund_panel_since": (
                runtime_config.get().get("fund_panel_since")
                if runtime_config is not None else None
            ),
        }), 200

    @app.post("/api/fund/panel/cleanup-ghost-trades")
    @login_required
    def fund_panel_cleanup_ghost_trades():
        """
        Yanlış parser / open_sync kaynaklı sahte fund kapanışlarını DB'den siler.
        Kar raporu anında güncellenir.
        """
        if position_repo is None:
            return jsonify({"ok": False, "error": "position repo yok"}), 404
        result = position_repo.cleanup_fund_ghost_closes()
        return jsonify({"ok": True, **result}), 200

    @app.get("/api/history")
    @login_required
    def get_history():
        """
        Kapanmış işlemler + PnL özeti.
        ?broker=binance|fund → yalnızca o broker
        ?page=1&per_page=50&since=2026-07-02 → sayfalı tarih filtresi
        Yoksa: tüm trades + summary + summary_by_broker (panel özerk kartlar).
        """
        if position_repo is None:
            return jsonify({"ok": False, "error": "position repo yok"}), 404

        try:
            per_page = int(request.args.get("per_page", request.args.get("limit", 100)))
        except (TypeError, ValueError):
            per_page = 100
        per_page = max(1, min(per_page, 500))
        try:
            page = max(1, int(request.args.get("page", 1)))
        except (TypeError, ValueError):
            page = 1
        offset = (page - 1) * per_page

        since_q = (request.args.get("since") or "").strip()
        closed_since = None
        if since_q:
            try:
                since_day = datetime.strptime(since_q, "%Y-%m-%d").date()
            except ValueError:
                return jsonify({"ok": False, "error": "since YYYY-MM-DD olmalı"}), 400
            closed_since = f"{since_day.isoformat()}T00:00:00+00:00"

        broker_q = (request.args.get("broker") or "").strip().lower() or None
        if broker_q and broker_q not in ("binance", "fund"):
            return jsonify({"ok": False, "error": "broker binance|fund olmalı"}), 400

        include_cancelled = True
        if runtime_config is not None:
            try:
                include_cancelled = bool(
                    runtime_config.get().get("include_cancelled_in_pnl", False)
                )
            except Exception:  # noqa: BLE001
                include_cancelled = False
        # Query override: ?include_cancelled=0|1
        q_inc = request.args.get("include_cancelled")
        if q_inc is not None:
            include_cancelled = str(q_inc).strip().lower() in ("1", "true", "yes")

        opened_since_filter = None
        if broker_q == "fund":
            opened_since_filter = _fund_panel_since_iso(runtime_config)
        elif broker_q == "binance":
            opened_since_filter = _binance_panel_since_iso(runtime_config)

        if broker_q:
            trades = position_repo.list_closed(
                per_page,
                broker=broker_q,
                include_cancelled=include_cancelled,
                offset=offset,
                closed_since=closed_since,
                opened_since=opened_since_filter,
            )
            total = position_repo.count_closed(
                broker=broker_q,
                include_cancelled=include_cancelled,
                closed_since=closed_since,
                opened_since=opened_since_filter,
            )
            summary = position_repo.pnl_summary(
                broker=broker_q,
                include_cancelled=include_cancelled,
                closed_since=closed_since,
                opened_since=opened_since_filter,
            )
            panel_since_raw = None
            if runtime_config is not None:
                if broker_q == "fund":
                    panel_since_raw = runtime_config.get().get("fund_panel_since")
                elif broker_q == "binance":
                    panel_since_raw = runtime_config.get().get("binance_panel_since")
            return jsonify({
                "ok": True,
                "broker": broker_q,
                "include_cancelled": include_cancelled,
                "since": since_q or None,
                "fund_panel_since": (
                    panel_since_raw if broker_q == "fund" else None
                ),
                "binance_panel_since": (
                    panel_since_raw if broker_q == "binance" else None
                ),
                "panel_since": panel_since_raw,
                "summary": summary,
                "trades": trades,
                "pagination": {
                    "page": page,
                    "per_page": per_page,
                    "total": total,
                    "total_pages": max(1, (total + per_page - 1) // per_page),
                },
            }), 200

        trades = position_repo.list_closed(
            per_page,
            include_cancelled=include_cancelled,
            offset=offset,
            closed_since=closed_since,
        )
        total = position_repo.count_closed(
            include_cancelled=include_cancelled,
            closed_since=closed_since,
        )
        summary = position_repo.pnl_summary(
            include_cancelled=include_cancelled,
            closed_since=closed_since,
        )
        summary_by_broker = {
            "binance": position_repo.pnl_summary(
                broker="binance",
                include_cancelled=include_cancelled,
                opened_since=_binance_panel_since_iso(runtime_config),
            ),
            "fund": position_repo.pnl_summary(
                broker="fund",
                include_cancelled=include_cancelled,
                opened_since=_fund_panel_since_iso(runtime_config),
            ),
        }
        return jsonify({
            "ok": True,
            "include_cancelled": include_cancelled,
            "since": since_q or None,
            "summary": summary,
            "summary_by_broker": summary_by_broker,
            "trades": trades,
            "pagination": {
                "page": page,
                "per_page": per_page,
                "total": total,
                "total_pages": max(1, (total + per_page - 1) // per_page),
            },
        }), 200

    @app.get("/api/stats")
    @login_required
    def get_stats():
        """
        Sembol + timeframe bazında TP/SL/winrate özeti.
        ?days=7|10|30&broker=binance|fund&symbol=DOGEUSDT&timeframe=15
        """
        if position_repo is None:
            return jsonify({"ok": False, "error": "position repo yok"}), 404

        try:
            days = int(request.args.get("days", 7))
        except (TypeError, ValueError):
            days = 7
        if days not in (1, 3, 7, 15, 30):
            days = 7 if days < 3 else (3 if days < 7 else (7 if days < 15 else (15 if days < 30 else 30)))

        broker_q = (request.args.get("broker") or "").strip().lower() or None
        if broker_q and broker_q not in ("binance", "fund"):
            return jsonify({"ok": False, "error": "broker binance|fund olmalı"}), 400

        symbol_q = (request.args.get("symbol") or "").strip().upper() or None
        timeframe_q = request.args.get("timeframe")
        if timeframe_q is not None:
            timeframe_q = str(timeframe_q).strip()

        include_cancelled = True
        if runtime_config is not None:
            try:
                include_cancelled = bool(
                    runtime_config.get().get("include_cancelled_in_pnl", False)
                )
            except Exception:  # noqa: BLE001
                include_cancelled = False
        q_inc = request.args.get("include_cancelled")
        if q_inc is not None:
            include_cancelled = str(q_inc).strip().lower() in ("1", "true", "yes")

        opened_since_filter = None
        if broker_q == "fund":
            opened_since_filter = _fund_panel_since_iso(runtime_config)
        elif broker_q == "binance":
            opened_since_filter = _binance_panel_since_iso(runtime_config)

        result = position_repo.stats_by_symbol_timeframe(
            days=days,
            broker=broker_q,
            symbol=symbol_q,
            timeframe=timeframe_q,
            include_cancelled=include_cancelled,
            opened_since=opened_since_filter,
        )

        stats_watch: list[str] = []
        if runtime_config is not None:
            try:
                stats_watch = list(runtime_config.get().get("stats_watch_symbols") or [])
            except Exception:  # noqa: BLE001
                stats_watch = []

        return jsonify({
            "ok": True,
            "stats_watch_symbols": stats_watch,
            **result,
        }), 200

    @app.get("/api/fund/breakout-stats")
    @login_required
    def get_fund_breakout_stats():
        """
        Breakout doğrulanmış fon istatistikleri (JSON kaynak).
        Dönemler: 1, 3, 7, 15, 30 gün — kapalı işlem kapanış tarihine göre.
        """
        from indicator_bot.infrastructure.fund.breakout_canonical import (
            breakout_stats_summary,
            canonical_json_path,
        )

        try:
            summary = breakout_stats_summary()
        except FileNotFoundError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 404
        except Exception as exc:  # noqa: BLE001
            return jsonify({"ok": False, "error": str(exc)}), 500

        return jsonify({
            "ok": True,
            **summary,
            "labels": {
                "baseline": "Doğrulanmış geçmiş (Tem 20–25)",
                "screenshot_20260808": "Breakout SS (4–8 Ağu)",
            },
            "json_exists": canonical_json_path().is_file(),
        }), 200

    @app.get("/api/stats/periods")
    @login_required
    def get_stats_periods():
        """
        Broker DB istatistikleri — 1/3/7/15/30 gün (Binance webhook kayıtları).
        ?broker=binance (varsayılan)
        """
        if position_repo is None:
            return jsonify({"ok": False, "error": "position repo yok"}), 404

        broker_q = (request.args.get("broker") or "binance").strip().lower()
        if broker_q not in ("binance", "fund"):
            return jsonify({"ok": False, "error": "broker binance|fund olmalı"}), 400

        include_cancelled = True
        if runtime_config is not None:
            try:
                include_cancelled = bool(
                    runtime_config.get().get("include_cancelled_in_pnl", False)
                )
            except Exception:  # noqa: BLE001
                include_cancelled = False
        q_inc = request.args.get("include_cancelled")
        if q_inc is not None:
            include_cancelled = str(q_inc).strip().lower() in ("1", "true", "yes")

        opened_since_filter = None
        if broker_q == "fund":
            opened_since_filter = _fund_panel_since_iso(runtime_config)
        elif broker_q == "binance":
            opened_since_filter = _binance_panel_since_iso(runtime_config)

        def _period_block(days: int) -> dict[str, Any]:
            raw = position_repo.stats_by_symbol_timeframe(
                days=days,
                broker=broker_q,
                include_cancelled=include_cancelled,
                opened_since=opened_since_filter,
            )
            s = raw["summary"]
            decided = s["decided"]
            wins = s["wins"]
            losses = s["losses"]
            return {
                "days": days,
                "since": raw["since"],
                "total": s["total"],
                "tp": s["tp"],
                "sl": s["sl"],
                "other": s["other"],
                "decided": decided,
                "wins": wins,
                "losses": losses,
                "win_rate": s["win_rate"],
                "profit_rate": round((wins / (wins + losses)) * 100.0, 1)
                if (wins + losses) else 0.0,
                "net_pnl": round(float(s["pnl"]), 2),
                "by_symbol": [
                    {
                        "symbol": r["symbol"],
                        "total": r["total"],
                        "tp": r["tp"],
                        "sl": r["sl"],
                        "win_rate": r["win_rate"],
                        "pnl": round(float(r["pnl"]), 2),
                    }
                    for r in raw["rows"]
                ],
            }

        periods = {str(d): _period_block(d) for d in (1, 3, 7, 15, 30)}

        stats_watch: list[str] = []
        if runtime_config is not None:
            try:
                stats_watch = list(runtime_config.get().get("stats_watch_symbols") or [])
            except Exception:  # noqa: BLE001
                stats_watch = []

        panel_since = None
        if runtime_config is not None:
            try:
                key = "fund_panel_since" if broker_q == "fund" else "binance_panel_since"
                panel_since = runtime_config.get().get(key)
            except Exception:  # noqa: BLE001
                panel_since = None

        return jsonify({
            "ok": True,
            "broker": broker_q,
            "source": "db",
            "panel_since": panel_since,
            "stats_watch_symbols": stats_watch,
            "periods": periods,
            "period_keys": ["1", "3", "7", "15", "30"],
        }), 200

    @app.get("/api/changelog")
    @login_required
    def get_changelog():
        """
        Değişiklik günlüğü — data/changelog.json içeriğini döner.

        Dosya yolu: settings.db_path'in dizini (yoksa ./data) altında changelog.json.
        Dosya yoksa/okunamazsa hata vermeden boş liste döner.
        """
        # changelog.json'ı db_path dizininde ara; yoksa ./data altına bak.
        candidates = []
        db_path = getattr(settings, "db_path", None) if settings else None
        if db_path and db_path not in (":memory:", ""):
            candidates.append(Path(db_path).resolve().parent / "changelog.json")
        candidates.append(Path("./data/changelog.json"))

        for path in candidates:
            try:
                if path.is_file():
                    with path.open("r", encoding="utf-8") as fh:
                        data = json.load(fh)
                    entries = data if isinstance(data, list) else []
                    return jsonify({"ok": True, "entries": entries}), 200
            except (OSError, json.JSONDecodeError):
                # Bozuk/okunamaz dosya → boş liste ile devam (panel kırılmasın).
                continue

        return jsonify({"ok": True, "entries": []}), 200

    @app.post("/webhook")
    def webhook():
        """
        TradingView (veya benzeri) alarm hedefi.
        Akış:
            1) Gövdeyi JSON olarak ayrıştır (None ise düz metin uyarısı dön).
            2) Token kontrolü (settings.webhook_token doluysa).
            3) Use case'e devret; (body, status) döndür.
        """
        # 1) JSON gövdesini ayrıştır.
        data = _parse_webhook_json_body()
        if data is None:
            raw = _raw_body_text_stripped()
            # Boş gövde değil ama '{' ile başlamıyorsa kullanıcıya net hata ver.
            if raw and not raw.startswith("{"):
                return jsonify(
                    {
                        "ok": False,
                        "error": "TradingView varsayılan metin gönderdi; bot JSON bekliyor.",
                        "detail": "Alarm düzenle → Message kutusuna tek satır JSON yapıştırın (aşağıdaki örnek).",
                        "example": '{"islem":"LONG","sembol":"BTCUSDT","hacim":0.001}',
                        "received_preview": raw[:200],
                    }
                ), 400

        # 2) Token kontrolü — settings içindeki beklenen değeri al.
        # app.config'e create_app içinde koymuştuk (CONFIG_SETTINGS_KEY).
        from indicator_bot.delivery.http.app_factory import CONFIG_SETTINGS_KEY

        settings = app.config.get(CONFIG_SETTINGS_KEY)
        expected_token = getattr(settings, "webhook_token", None) if settings else None

        if expected_token:
            # Sadece settings dolduğunda kontrole geçeriz; aksi halde geri uyumlu.
            given = _extract_token_candidate(data)
            if not _token_ok(expected_token, given):
                # 401 — Unauthorized. Detayı kasıtlı olarak az veriyoruz (info disclosure).
                return jsonify(
                    {
                        "ok": False,
                        "error": "Geçersiz veya eksik webhook token.",
                        "hint": (
                            "X-Webhook-Token header, ?token=... query veya body içinde "
                            "'token' alanı ile beklenen değeri gönderin."
                        ),
                    }
                ), 401

            # Body'de token vardıysa use case'i kirletme — token'ı kopya body'den at.
            if isinstance(data, dict) and "token" in data:
                data = {k: v for k, v in data.items() if k != "token"}

        raw_webhook_text = _raw_body_text_stripped()
        alert_side_hint = extract_alert_side_hint(raw_webhook_text)

        # 3) Use case'e devret; (json_body, http_status) döndür.
        body, status = process_signal.execute(
            data,
            alert_side_hint=alert_side_hint,
        )
        return jsonify(body), status
