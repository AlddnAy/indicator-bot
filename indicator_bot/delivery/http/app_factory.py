"""
Flask uygulamasını oluşturan bileşen kaynağı (composition root).

Clean Architecture'da "composition root": tüm kabloları burada bağlarsın;
domain/application kodu somut sınıf seçmez.

Neyi burada değiştirirsin:
    - Yeni use case eklendiğinde: import et, örneğini oluştur, register_routes'a geçir.
    - Farklı audit sink: LoggingAndJsonlAuditSink yerine başka sınıf instance'ı ver.
"""

from __future__ import annotations

import logging

from flask import Flask

from indicator_bot.application.settings import Settings
from indicator_bot.application.use_cases.process_incoming_signal import (
    ProcessIncomingSignalUseCase,
)
from indicator_bot.application.use_cases.system_health import GetSystemHealthUseCase
from indicator_bot.infrastructure.config import load_settings
from indicator_bot.infrastructure.binance.probe import BinanceApiProbe
from indicator_bot.infrastructure.binance.executor import BinanceOrderExecutor
from indicator_bot.infrastructure.binance.order_query import query_order
from indicator_bot.infrastructure.binance_futures.executor import (
    BinanceFuturesOrderExecutor,
)
from indicator_bot.infrastructure.binance_futures.probe import BinanceFuturesApiProbe
from indicator_bot.infrastructure.binance_futures.order_query import query_futures_order
from indicator_bot.infrastructure.binance_futures.position import get_futures_position_amt
from indicator_bot.infrastructure.commentary.post_signal import (
    BackgroundPostSignalCommentary,
)
from indicator_bot.infrastructure.audit.signal_sink import LoggingAndJsonlAuditSink
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory
from indicator_bot.infrastructure.persistence.position_repo import SqlitePositionRepository
from indicator_bot.infrastructure.persistence.signal_repo import SqliteSignalRepository
from indicator_bot.infrastructure.persistence.user_repo import SqliteUserRepository
from indicator_bot.delivery.http.auth import seed_initial_users
from indicator_bot.infrastructure.position_tracker.tracker import start_position_tracker
from indicator_bot.infrastructure.runtime_config import RuntimeConfig
from indicator_bot.infrastructure.singleton_lock import acquire_singleton
from indicator_bot.infrastructure.stub_executor import StubOrderExecutor
from indicator_bot.infrastructure.telegram.notify import send_telegram_message
from indicator_bot.infrastructure.telegram.position_summary import (
    start_position_summary_loop,
)
from indicator_bot.infrastructure.telegram.command_poller import (
    start_telegram_command_poller,
)
from indicator_bot.delivery.http.routes import register_routes

logger = logging.getLogger(__name__)

CONFIG_SETTINGS_KEY = "INDICATOR_SETTINGS"


def create_app(settings: Settings | None = None) -> Flask:
    """
    Args:
        settings: Testlerde sabit ayar enjekte etmek için; None ise load_settings().
    """
    if settings is None:
        settings = load_settings()

    audit = LoggingAndJsonlAuditSink(settings.signal_log_path)

    # ─────────────────────────────────────────────────────────────────────
    # Kalıcı depolama (Faz A) — SQLite tabanlı sinyal + pozisyon repository.
    # Connection factory uygulama ömrü boyunca tek instance; her thread kendi
    # bağlantısını alır (DbConnectionFactory thread-local kullanıyor).
    # Üretimde dosya yolu .env üzerinden ayarlanır; test'te ":memory:" verilebilir.
    # ─────────────────────────────────────────────────────────────────────
    db_factory = DbConnectionFactory(settings.db_path)
    # İlk get() çağrısı şemayı bootstrap eder.
    db_factory.get()
    signal_repo = SqliteSignalRepository(db_factory)
    position_repo = SqlitePositionRepository(db_factory)
    # Panel giriş kullanıcıları deposu — login + kullanıcı yönetimi için.
    user_repo = SqliteUserRepository(db_factory)
    # DB boşsa (ilk kurulum) başlangıç kullanıcılarını hash'leyerek ekle.
    # Idempotent: tablo doluysa hiçbir şey yapmaz.
    seed_initial_users(user_repo)

    # ─────────────────────────────────────────────────────────────────────
    # İşlem modu seçimi (composition root):
    #   enable_binance=False → dry-run stub
    #   TRADE_MODE=futures   → Futures executor (gerçek LONG + SHORT, kaldıraç)
    #   TRADE_MODE=spot      → Spot executor (LONG al / elindekini sat)
    # Kapanış algılaması için tracker'a uygun order sorgu fonksiyonu da seçilir.
    # ─────────────────────────────────────────────────────────────────────
    # Canlı ayar deposu (panelden değişen kaldıraç/risk/stop/long-short/aç-kapa).
    # JSON dosyası DB ile aynı dizinde tutulur; başlangıç değeri .env'den seed'lenir.
    import os as _os
    _rc_path = _os.path.join(
        _os.path.dirname(settings.db_path) or ".", "runtime_config.json"
    ) if settings.db_path not in (":memory:", "") else "./data/runtime_config.json"
    runtime_config = RuntimeConfig(
        path=_rc_path,
        seed={
            "futures_leverage": settings.futures_leverage,
        },
    )

    # Günlük risk sayacı (UTC gün sınırları — fon broker kuralları).
    from indicator_bot.infrastructure.daily_risk_tracker import DailyRiskTracker

    _dr_path = _os.path.join(
        _os.path.dirname(settings.db_path) or ".", "daily_risk.json"
    ) if settings.db_path not in (":memory:", "") else "./data/daily_risk.json"
    daily_risk = DailyRiskTracker(path=_dr_path)

    is_futures = settings.trade_mode == "futures"
    if settings.enable_binance:
        if is_futures:
            order_executor = BinanceFuturesOrderExecutor(settings, runtime_config=runtime_config)
            terminal_probe = BinanceFuturesApiProbe(settings)
        else:
            order_executor = BinanceOrderExecutor(settings)
            terminal_probe = BinanceApiProbe(settings)
    else:
        order_executor = StubOrderExecutor()
        terminal_probe = BinanceApiProbe(settings)

    # Fon broker (Breakout) — paper/live executor (Faz 33).
    from indicator_bot.infrastructure.fund.executor import BreakoutFundExecutor

    fund_executor = BreakoutFundExecutor(
        settings,
        runtime_config=runtime_config,
        position_repo=position_repo,
        daily_risk=daily_risk,
    )

    from indicator_bot.infrastructure.fund.remote_jobs import FundRemoteJobRepository

    fund_remote_jobs = FundRemoteJobRepository(settings.db_path)
    fund_executor._remote_jobs = fund_remote_jobs  # noqa: SLF001 — composition root

    # Tracker kapanış sorgusu: futures ise futures order query.
    tracker_order_query = query_futures_order if is_futures else query_order

    commentary = (
        BackgroundPostSignalCommentary(settings)
        if settings.enable_post_signal_commentary
        else None
    )

    # İşlem açılış bildirimi (Telegram) — Telegram ayarlıysa her sinyalde
    # "işlem açıldı / açılamadı" mesajı gönderir. Kapanış (TP/SL) bildirimini
    # position tracker ayrıca yapar. AI yorumundan (commentary) bağımsızdır.
    def _trade_notifier(text: str) -> None:
        if settings.telegram_bot_token and settings.telegram_chat_id:
            send_telegram_message(
                bot_token=settings.telegram_bot_token,
                chat_id=settings.telegram_chat_id,
                text=text,
            )

    process_uc = ProcessIncomingSignalUseCase(
        settings=settings,
        audit=audit,
        order_executor=order_executor,
        signal_repo=signal_repo,
        position_repo=position_repo,
        commentary=commentary,
        runtime_config=runtime_config,
        trade_notifier=_trade_notifier,
        fund_executor=fund_executor,
        daily_risk=daily_risk,
    )
    health_uc = GetSystemHealthUseCase(settings, terminal_probe)

    app = Flask(__name__)
    app.config[CONFIG_SETTINGS_KEY] = settings

    # ─────────────────────────────────────────────────────────────────────
    # Oturum (session) güvenliği — panel giriş sistemi buna dayanır.
    # secret_key session çerezini imzalar (kurcalanamaz). Boşsa rastgele üret
    # (yalnızca dev; üretimde SECRET_KEY .env ile SABİT verilmeli — aksi halde
    # her yeniden başlatmada oturumlar düşer).
    # ─────────────────────────────────────────────────────────────────────
    secret_key = settings.secret_key
    if not secret_key:
        secret_key = _os.urandom(32).hex()
        logger.warning(
            "SECRET_KEY tanımlı değil — geçici rastgele anahtar üretildi. "
            "Üretimde .env içine SABİT bir SECRET_KEY ekleyin (yoksa her yeniden "
            "başlatmada tüm oturumlar düşer)."
        )
    app.secret_key = secret_key

    # Çerez sertleştirme: JS erişemesin (HTTPONLY), CSRF'i kıs (SameSite=Lax).
    # HTTPS arkasında SESSION_COOKIE_SECURE=True de eklenebilir; ngrok/http için
    # Lax yeterli. Oturum ömrü 7 gün (session.permanent ile).
    from datetime import timedelta as _timedelta

    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=_timedelta(days=7),
    )

    # ─────────────────────────────────────────────────────────────────────
    # Web panel anlık fiyat fetcher'ı (opsiyonel) — /api/positions endpoint'i
    # açık pozisyonlara anlık fiyat/PnL eklemek için kullanır.
    # Binance kapalıysa None bırakırız; panel current=None'ı tolere eder.
    # Trade moduna uygun base_url + path seçilir (tracker ile aynı mantık).
    # ─────────────────────────────────────────────────────────────────────
    panel_price_fetcher = None
    if settings.enable_binance:
        from indicator_bot.infrastructure.position_tracker.price_poller import (
            fetch_batch_prices as _panel_fbp,
        )
        if is_futures:
            _panel_base = settings.futures_base_url
            _panel_path = "/fapi/v1/ticker/price"
        else:
            _panel_base = settings.binance_base_url
            _panel_path = "/api/v3/ticker/price"

        def panel_price_fetcher(symbols):  # noqa: F811 — closure; üstteki None'ı geçersiz kılar
            # callable(symbols) -> {"BTCUSDT": 67000.0, ...}; hata → boş dict.
            return _panel_fbp(_panel_base, symbols, _panel_path)

    register_routes(
        app,
        process_signal=process_uc,
        system_health=health_uc,
        runtime_config=runtime_config,
        position_repo=position_repo,
        price_fetcher=panel_price_fetcher,
        settings=settings,
        user_repo=user_repo,
        order_executor=order_executor,
        daily_risk=daily_risk,
        fund_executor=fund_executor,
        fund_remote_jobs=fund_remote_jobs,
    )

    if settings.enable_binance:
        ok, msg = terminal_probe.probe()
        if ok:
            logger.info("Binance bağlantısı hazır.")
        else:
            logger.error("Binance bağlantısı hazır değil: %s", msg)
    else:
        logger.info("Sadece webhook modu (dry-run). Binance için ENABLE_BINANCE=true")

    if settings.enable_post_signal_commentary:
        llm = settings.commentary_llm
        tg_ok = bool(settings.telegram_bot_token and settings.telegram_chat_id)
        logger.info(
            "Sinyal sonrası yorum arka planda (POST_SIGNAL_COMMENTARY). "
            "LLM modu=%s Anthropic=%s OpenAI=%s Telegram=%s.",
            llm,
            "var" if settings.anthropic_api_key else "yok",
            "var" if settings.openai_api_key else "yok",
            "açık" if tg_ok else "kapalı",
        )

    # ─────────────────────────────────────────────────────────────────────
    # Arka plan görevleri — gunicorn vb. ile birden fazla worker açıldığında
    # yalnızca kilidi alabilen worker bu döngüleri başlatır. Diğer worker'lar
    # sessizce çekilir. Tek-process çalıştırmada (python app.py) kilit her
    # zaman ilk denemede alınır.
    # ─────────────────────────────────────────────────────────────────────
    if (
        settings.enable_binance
        and settings.telegram_bot_token
        and settings.telegram_chat_id
    ):
        # Position summary döngüsü: periyodik bakiye özeti → Telegram.
        if settings.position_summary_interval_seconds > 0:
            if acquire_singleton("position-summary"):
                start_position_summary_loop(settings)
                logger.info(
                    "Pozisyon özeti aktif: her %s sn (POSITION_SUMMARY_INTERVAL_SECONDS).",
                    settings.position_summary_interval_seconds,
                )
            else:
                # Başka worker zaten çalıştırıyor; duplike mesaj engelle.
                logger.info("Pozisyon özeti başka bir worker'da; bu worker'da başlatılmadı.")

        # Telegram komut polleri (/sat, /ozet) — getUpdates 409 önlenir.
        if settings.telegram_poll_commands and isinstance(
            order_executor, BinanceOrderExecutor
        ):
            if acquire_singleton("telegram-poller"):
                start_telegram_command_poller(settings, order_executor)
            else:
                logger.info(
                    "Telegram komut dinleyici başka bir worker'da; bu worker'da başlatılmadı."
                )

    # ─────────────────────────────────────────────────────────────────────
    # Pozisyon tracker (Faz C) — açık pozisyonları izleyip "stop bölgesinde",
    # "TP'ye yaklaştı" gibi akıllı uyarılar gönderir.
    # Telegram ayarlanmamışsa da çalışır (sadece log yazar).
    # Tek worker'da çalışsın diye singleton kilit.
    # ─────────────────────────────────────────────────────────────────────
    if (
        settings.enable_binance
        and settings.position_tracker_interval_seconds > 0
    ):
        if acquire_singleton("position-tracker"):
            # Futures'ta kapanış pozisyon-bazlı algılanır (algo emirler order
            # endpoint'inde görünmüyor); spot'ta order-bazlı.
            # Fiyat çekimi de futures'ta futures endpoint'ine bağlanır (uyarılar için).
            from indicator_bot.infrastructure.position_tracker.price_poller import (
                fetch_batch_prices as _fbp,
            )
            if is_futures:
                _price_base = settings.futures_base_url
                _price_path = "/fapi/v1/ticker/price"
            else:
                _price_base = settings.binance_base_url
                _price_path = "/api/v3/ticker/price"

            def _tracker_price_fetcher(_base_ignored, symbols):
                # Tracker base_url'i geçer ama biz trade moduna uygun base+path kullanırız.
                return _fbp(_price_base, symbols, _price_path)

            # ── KORUMA NÖBETÇİSİ closure'ı ────────────────────────────────
            # Sadece futures executor'da anlamlı (gerçek TP/SL emirleri). Spot/
            # dry-run'da None → özellik kapalı, tracker eskisi gibi çalışır.
            _ensure_protection_fn = None
            if is_futures and isinstance(order_executor, BinanceFuturesOrderExecutor):
                def _ensure_protection_fn(row, need_tp, need_sl):  # noqa: F811
                    # Açık pozisyonun eksik TP/SL emirlerini executor üzerinden kur.
                    return order_executor.ensure_protection(
                        symbol=row.symbol_binance, side=row.side,
                        tp_price=row.tp_price, stop_price=row.stop_price,
                        need_tp=need_tp, need_sl=need_sl,
                    )

            start_position_tracker(
                settings, position_repo,
                order_query=tracker_order_query,
                position_amt_fn=(get_futures_position_amt if is_futures else None),
                price_fetcher=_tracker_price_fetcher,
                ensure_protection_fn=_ensure_protection_fn,
                daily_risk_tracker=daily_risk,
                runtime_config=runtime_config,
            )
        else:
            logger.info("Pozisyon tracker başka bir worker'da; bu worker'da başlatılmadı.")

    # Breakout oturum nöbetçisi — yalnız live (sunucu Playwright).
    # remote/paper: PC worker veya simülasyon; sunucu Chromium gerekmez.
    _bm = (getattr(settings, "breakout_mode", "paper") or "paper").strip().lower()
    if _bm == "live" and acquire_singleton("breakout-session-watch"):
        import os as _os_sess

        from indicator_bot.infrastructure.fund.session_watch import (
            start_breakout_session_watch,
        )

        def _sess_notify(text: str) -> None:
            if settings.telegram_bot_token and settings.telegram_chat_id:
                send_telegram_message(
                    bot_token=settings.telegram_bot_token,
                    chat_id=settings.telegram_chat_id,
                    text=text,
                )

        # Sunucuda Chromium yoksa BREAKOUT_SESSION_BROWSER_PROBE=false
        use_browser = (
            _os_sess.environ.get("BREAKOUT_SESSION_WATCH_BROWSER", "true")
            .strip()
            .lower()
            not in ("0", "false", "no")
        )
        start_breakout_session_watch(
            settings,
            notify=_sess_notify,
            interval_sec=float(
                _os_sess.environ.get("BREAKOUT_SESSION_WATCH_SEC", "300") or "300"
            ),
            use_browser=use_browser,
        )
    elif _bm == "live":
        logger.info("Breakout session watch başka worker'da.")
    else:
        logger.info(
            "Breakout session watch atlandı (BREAKOUT_MODE=%s).", _bm
        )

    return app
