"""
Ortam değişkenlerinden Settings üretimi.

Bu modül "framework" sayılır; tek görevi konfigürasyon okumak.
Yeni env ekleyeceksen: önce application/settings.py alanı, sonra burası.
"""

from __future__ import annotations

import json
import logging
import os

from indicator_bot.application.settings import Settings

logger = logging.getLogger(__name__)


def _truthy(name: str, default: str = "") -> bool:
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


def _load_symbol_map() -> dict[str, str]:
    """
    TradingView → Binance sembol eşleştirmeleri.

    Öncelik sırası:
        1) SYMBOL_MAP_JSON env değişkeni — JSON nesnesi (tek satır, escape edilmiş)
           Örnek: SYMBOL_MAP_JSON='{"BTCUSDT":"BTCUSDT","XBTUSDT":"BTCUSDT"}'
        2) SYMBOL_MAP_PATH env'i — dosya yolu; dosya JSON nesnesi içermeli
           Örnek: SYMBOL_MAP_PATH=./config/symbols.json
        3) Hiçbiri yoksa: boş dict (executor zaten girdiyi olduğu gibi kullanır)

    Tüm değerler büyük harfe çevrilir. Geçersiz JSON / değer ise boş dict
    dönülür ve hata loglanır — uygulama yine başlar.
    """
    # 1) Inline env JSON — en hızlı yol.
    raw_inline = os.environ.get("SYMBOL_MAP_JSON", "").strip()
    if raw_inline:
        parsed = _parse_symbol_map_string(raw_inline, source="SYMBOL_MAP_JSON")
        if parsed is not None:
            return parsed

    # 2) Dosya yolu — büyük listeler için daha pratik.
    raw_path = os.environ.get("SYMBOL_MAP_PATH", "").strip()
    if raw_path:
        path = os.path.abspath(os.path.expanduser(raw_path))
        if not os.path.isfile(path):
            logger.warning("SYMBOL_MAP_PATH dosya bulunamadı: %s", path)
            return {}
        try:
            with open(path, encoding="utf-8") as fh:
                content = fh.read()
        except OSError as exc:
            logger.warning("symbol_map dosyası okunamadı %s: %s", path, exc)
            return {}
        parsed = _parse_symbol_map_string(content, source=f"SYMBOL_MAP_PATH={path}")
        if parsed is not None:
            return parsed

    # 3) Hiçbir kaynak yok → boş.
    return {}


def _parse_symbol_map_string(raw: str, *, source: str) -> dict[str, str] | None:
    """
    Ham JSON metnini {str: str} dict'e çevir.
    Hatalı format → log + None döner; çağıran kod boş dict ile devam eder.
    """
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.warning("%s JSON parse hatası: %s", source, exc)
        return None

    if not isinstance(obj, dict):
        logger.warning("%s bir JSON nesnesi (dict) olmalı, aldık: %s", source, type(obj).__name__)
        return None

    out: dict[str, str] = {}
    for k, v in obj.items():
        # Hem anahtar hem değer string olmalı; aksi halde sessizce atla.
        if not isinstance(k, str) or not isinstance(v, str):
            logger.warning("%s içinde string olmayan eşleşme atlandı: %r → %r", source, k, v)
            continue
        out[k.strip().upper()] = v.strip().upper()
    return out


def _load_commentary_indicator_context() -> str | None:
    """
    COMMENTARY_INDICATOR_CONTEXT_PATH: .md / .txt strateji notu.
    Uygulama başlarken bir kez okunur; güncelleme için süreci yeniden başlat.
    """
    raw_path = os.environ.get("COMMENTARY_INDICATOR_CONTEXT_PATH", "").strip()
    if not raw_path:
        return None
    path = os.path.abspath(os.path.expanduser(raw_path))
    if not os.path.isfile(path):
        logger.warning("COMMENTARY_INDICATOR_CONTEXT_PATH dosya bulunamadı: %s", path)
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read().strip()
    except OSError as exc:
        logger.warning("İndikatör bağlam dosyası okunamadı %s: %s", path, exc)
        return None
    if not text:
        return None
    max_chars = int(os.environ.get("COMMENTARY_INDICATOR_CONTEXT_MAX_CHARS", "24000"))
    if len(text) > max_chars:
        logger.info(
            "İndikatör bağlamı %s karakter; ilk %s karakter kullanılacak.",
            len(text),
            max_chars,
        )
        return text[: max_chars - 3] + "..."
    logger.info("İndikatör yorum bağlamı yüklendi: %s karakter (%s)", len(text), path)
    return text


def load_settings() -> Settings:
    """
    PROCESS'teki ortamdan Settings oluşturur.

    symbol_map kaynakları (sırasıyla):
        - SYMBOL_MAP_JSON  → inline JSON nesnesi
        - SYMBOL_MAP_PATH  → JSON dosyası
        - hiçbiri yoksa boş dict (executor key.upper() değerini olduğu gibi kullanır)
    """
    # Sembol eşleştirmesi — dış kaynaktan; yoksa boş.
    symbol_map = _load_symbol_map()

    log_path = os.environ.get("SIGNAL_LOG_PATH", "").strip() or None
    # SQLite veritabanı yolu — varsayılan: ./data/indicator_bot.db
    db_path = os.environ.get("DB_PATH", "").strip() or "./data/indicator_bot.db"
    # Webhook token: boş veya tanımsızsa None (kontrol devre dışı).
    # Doluysa gelen istek X-Webhook-Token header / ?token= / JSON body içinde aynı değeri taşımalı.
    webhook_token = os.environ.get("WEBHOOK_TOKEN", "").strip() or None
    # Session imzalama anahtarı — panel giriş sistemi için. Boşsa app_factory
    # rastgele üretir (dev). Üretimde .env'de SABİT verilmeli.
    secret_key = os.environ.get("SECRET_KEY", "").strip() or None
    api_key = os.environ.get("BINANCE_API_KEY", "").strip() or None
    api_secret = os.environ.get("BINANCE_API_SECRET", "").strip() or None
    base_url = (
        os.environ.get("BINANCE_BASE_URL", "").strip() or "https://api.binance.com"
    )
    model = os.environ.get("OPENAI_COMMENTARY_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip() or None
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "").strip() or None
    anthropic_model = (
        os.environ.get("ANTHROPIC_COMMENTARY_MODEL", "claude-haiku-4-5-20251001").strip()
        or "claude-haiku-4-5-20251001"
    )
    commentary_llm = os.environ.get("COMMENTARY_LLM", "auto").strip().lower() or "auto"
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip() or None
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip() or None
    indicator_ctx = _load_commentary_indicator_context()
    pos_interval = int(os.environ.get("POSITION_SUMMARY_INTERVAL_SECONDS", "300"))
    pos_ai = _truthy("POSITION_SUMMARY_INCLUDE_AI", "true")
    tg_poll = _truthy("TELEGRAM_POLL_COMMANDS", "true")

    return Settings(
        enable_binance=_truthy("ENABLE_BINANCE"),
        webhook_token=webhook_token,
        secret_key=secret_key,
        signal_log_path=log_path,
        db_path=db_path,
        symbol_map=symbol_map,
        binance_api_key=api_key,
        binance_api_secret=api_secret,
        binance_base_url=base_url,
        binance_recv_window_ms=int(os.environ.get("BINANCE_RECV_WINDOW_MS", "5000")),
        # ── İşlem modu (spot / futures) ──────────────────────────────────
        trade_mode=(os.environ.get("TRADE_MODE", "spot").strip().lower() or "spot"),
        futures_base_url=(
            os.environ.get("FUTURES_BASE_URL", "").strip()
            or "https://fapi.binance.com"
        ),
        futures_leverage=int(os.environ.get("FUTURES_LEVERAGE", "3")),
        futures_margin_type=(
            os.environ.get("FUTURES_MARGIN_TYPE", "ISOLATED").strip().upper()
            or "ISOLATED"
        ),
        futures_position_mode=(
            os.environ.get("FUTURES_POSITION_MODE", "oneway").strip().lower()
            or "oneway"
        ),
        slippage_accept_pct=float(os.environ.get("SLIPPAGE_ACCEPT_PCT", "0.4")),
        slippage_max_pct=float(os.environ.get("SLIPPAGE_MAX_PCT", "1.0")),
        slippage_wait_seconds=int(os.environ.get("SLIPPAGE_WAIT_SECONDS", "5")),
        # OCO stop-limit offset: stop tetiklendiğinde LIMIT fiyatının
        # ne kadar 'kötü' tarafta olacağı (yüzde). Varsayılan %0.5 — fill garantisi.
        oco_stop_limit_offset_pct=float(
            os.environ.get("OCO_STOP_LIMIT_OFFSET_PCT", "0.5")
        ),
        # Faz C — Pozisyon tracker ayarları
        position_tracker_interval_seconds=int(
            os.environ.get("POSITION_TRACKER_INTERVAL_SECONDS", "15")
        ),
        approach_threshold_pct=float(
            os.environ.get("APPROACH_THRESHOLD_PCT", "0.5")
        ),
        stagnant_near_sl_minutes=int(
            os.environ.get("STAGNANT_NEAR_SL_MINUTES", "15")
        ),
        alert_cooldown_minutes=int(
            os.environ.get("ALERT_COOLDOWN_MINUTES", "30")
        ),
        alert_startup_grace_minutes=int(
            os.environ.get("ALERT_STARTUP_GRACE_MINUTES", "10")
        ),
        enable_post_signal_commentary=_truthy("POST_SIGNAL_COMMENTARY"),
        openai_api_key=openai_key,
        openai_commentary_model=model,
        anthropic_api_key=anthropic_key,
        anthropic_commentary_model=anthropic_model,
        commentary_llm=commentary_llm,
        telegram_bot_token=tg_token,
        telegram_chat_id=tg_chat,
        position_summary_interval_seconds=pos_interval,
        position_summary_include_ai=pos_ai,
        telegram_poll_commands=tg_poll,
        commentary_indicator_context=indicator_ctx,
        # ── Breakout / fon broker (Faz 33) ────────────────────────────────
        breakout_mode=(
            os.environ.get("BREAKOUT_MODE", "paper").strip().lower() or "paper"
        ),
        breakout_api_key=os.environ.get("BREAKOUT_API_KEY", "").strip() or None,
        breakout_api_secret=os.environ.get("BREAKOUT_API_SECRET", "").strip() or None,
        breakout_base_url=(
            os.environ.get("BREAKOUT_API_BASE_URL", "").strip()
            or "https://api.breakoutprop.com"
        ),
        breakout_email=os.environ.get("BREAKOUT_EMAIL", "").strip() or None,
        breakout_imap_host=(
            os.environ.get("BREAKOUT_IMAP_HOST", "imap.gmail.com").strip()
            or "imap.gmail.com"
        ),
        breakout_imap_port=int(
            os.environ.get("BREAKOUT_IMAP_PORT", "993") or "993"
        ),
        breakout_imap_user=os.environ.get("BREAKOUT_IMAP_USER", "").strip() or None,
        breakout_imap_password=(
            os.environ.get("BREAKOUT_IMAP_PASSWORD", "").strip() or None
        ),
        breakout_proxy_url=(
            os.environ.get("BREAKOUT_PROXY_URL", "").strip() or None
        ),
        fund_worker_token=(
            os.environ.get("FUND_WORKER_TOKEN", "").strip() or None
        ),
        fund_paper_balance_usdt=float(
            os.environ.get("FUND_PAPER_BALANCE_USDT", "10000") or "10000"
        ),
    )
