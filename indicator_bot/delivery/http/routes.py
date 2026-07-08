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
import time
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
    """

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
        if runtime_config is None:
            return jsonify({"ok": False, "error": "runtime config yok"}), 404
        return jsonify({"ok": True, "settings": runtime_config.get()}), 200

    @app.post("/api/settings")
    @login_required
    def post_settings():
        if runtime_config is None:
            return jsonify({"ok": False, "error": "runtime config yok"}), 404

        body = _parse_webhook_json_body()
        if not isinstance(body, dict):
            return jsonify({"ok": False, "error": "JSON gövde bekleniyor"}), 400

        # Token kontrolü — webhook ile aynı gizli değer (ayar değiştirmek yetkili iş).
        from indicator_bot.delivery.http.app_factory import CONFIG_SETTINGS_KEY

        settings = app.config.get(CONFIG_SETTINGS_KEY)
        expected_token = getattr(settings, "webhook_token", None) if settings else None
        if expected_token:
            given = _extract_token_candidate(body)
            if not _token_ok(expected_token, given):
                return jsonify({"ok": False, "error": "Geçersiz veya eksik token."}), 401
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

        open_rows = position_repo.list_open()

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

            # Anlık PnL — yalnızca gerekli değerlerin hepsi varsa hesapla.
            pnl_quote = None
            pnl_pct = None
            notional = None
            if entry is not None and qty is not None:
                notional = round(float(entry) * float(qty), 8)
            if current is not None and entry is not None and qty is not None:
                if str(r.side).upper() == "LONG":
                    pnl_quote = (current - float(entry)) * float(qty)
                else:  # SHORT
                    pnl_quote = (float(entry) - current) * float(qty)
                pnl_quote = round(pnl_quote, 8)
                # Yüzde: giriş notional'ına göre (entry*qty), payda 0 değilse.
                base = float(entry) * float(qty)
                pnl_pct = round((pnl_quote / base) * 100.0, 4) if base else None

            positions.append(
                {
                    "id": r.id,
                    "symbol": r.symbol_binance,
                    "side": r.side,
                    "entry": entry,
                    "current": current,
                    "qty": qty,
                    "notional": notional,
                    "pnl_quote": pnl_quote,
                    "pnl_pct": pnl_pct,
                    "stop": r.stop_price,
                    "tp": r.tp_price,
                    "opened_at": r.opened_at,
                }
            )

        return jsonify({"ok": True, "positions": positions}), 200

    @app.get("/api/history")
    @login_required
    def get_history():
        """
        Kapanmış işlemler + PnL özeti. limit query param (default 100, max 500).
        """
        if position_repo is None:
            return jsonify({"ok": False, "error": "position repo yok"}), 404

        # limit'i güvenli aralığa sıkıştır (kötü/eksik girdiye karşı).
        try:
            limit = int(request.args.get("limit", 100))
        except (TypeError, ValueError):
            limit = 100
        limit = max(1, min(limit, 500))

        trades = position_repo.list_closed(limit)
        summary = position_repo.pnl_summary()
        return jsonify({"ok": True, "summary": summary, "trades": trades}), 200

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

        # 3) Use case'e devret; (json_body, http_status) döndür.
        body, status = process_signal.execute(data)
        return jsonify(body), status
