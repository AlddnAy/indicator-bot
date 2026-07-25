"""
Uygulama ayarları — saf veri (dataclass).

Değerleri kim üretir?
    infrastructure.config modülündeki load_settings() ortam değişkenlerini okuyup
    bu nesneyi doldurur. Böylece application katmanı os.environ bilmez.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    """
    frozen=True: yanlışlıkla use case içinde ayar değiştirmeyi zorlaştırır.

    Yeni bayrak eklemek için:
        1) Buraya alan ekle
        2) infrastructure/config.py içinde load_settings()'e okuma ekle
        3) İlgili use case veya factory'de kullan
    """

    enable_binance: bool = False
    """True ise gerçek emir gönderilir (Binance API anahtarları gerekir)."""

    webhook_token: str | None = None
    """
    Paylaşılan gizli token; doluysa /webhook isteklerinde aşağıdaki yerlerden
    birinde aynı değer gelmek zorunda — aksi halde 401:
        - HTTP header:  X-Webhook-Token: <token>
        - Query param:  ?token=<token>
        - JSON body:    {"token": "<value>", ...}
    Boş bırakılırsa kontrol yapılmaz (yerel geliştirme için geri uyumluluk).
    TradingView alarmında query param en kolay yol.
    """

    secret_key: str | None = None
    """
    Flask session (oturum) çerezlerini imzalamak için gizli anahtar.
    Panel giriş sistemi bunu kullanır; olmadan session çalışmaz.

    Kaynak: SECRET_KEY env değişkeni. Boş bırakılırsa app_factory rastgele bir
    değer üretir (os.urandom) ve UYARI loglar — bu yalnızca geliştirme içindir;
    üretimde SECRET_KEY mutlaka .env ile SABİT verilmeli, aksi halde her yeniden
    başlatmada tüm oturumlar düşer.
    """

    signal_log_path: str | None = None
    """Doluysa gelen sinyaller JSON Lines dosyasına eklenir."""

    db_path: str = "./data/indicator_bot.db"
    """
    SQLite veritabanı yolu — sinyaller, pozisyonlar ve olaylar burada saklanır.
    Üst dizin yoksa otomatik oluşturulur. ':memory:' verilirse RAM (test için).
    """

    symbol_map: dict[str, str] = field(default_factory=dict)
    """
    TradingView sembolü → Binance sembolü dönüşüm tablosu.

    Çoğu durumda gereksiz: TradingView 'BTCUSDT' yazıyorsa Binance'te de 'BTCUSDT'.
    Sadece şu durumlarda lazım:
        - TV'de farklı kısa kod kullanılıyor (ör. 'BTCUSDT.P' → 'BTCUSDT'; bu domain'de zaten temizleniyor)
        - Borsa hesaplı bir takma ad istiyorsun (ör. 'XBT' → 'BTC' wrapper kullanımı)

    Kaynak: önce SYMBOL_MAP_JSON env değişkeni (JSON nesnesi), yoksa
    SYMBOL_MAP_PATH ile gösterilen JSON dosyası, ikisi de yoksa boş dict.
    """

    binance_api_key: str | None = None
    binance_api_secret: str | None = None
    binance_base_url: str = "https://api.binance.com"
    """Global Binance REST kökü (private + public; aynı host)."""

    binance_recv_window_ms: int = 5000

    # ─────────────────────────────────────────────────────────────────────
    # İşlem modu — SPOT mu, FUTURES mu?
    # ─────────────────────────────────────────────────────────────────────
    trade_mode: str = "spot"
    """
    "spot"    → BinanceOrderExecutor (gerçek SHORT yok; sadece elindekini satar).
    "futures" → BinanceFuturesOrderExecutor (gerçek LONG **ve** SHORT açar).
    enable_binance=False ise bu ayar yok sayılır (dry-run stub).
    """

    futures_base_url: str = "https://fapi.binance.com"
    """
    USDⓈ-M Futures REST kökü.
    Gerçek: https://fapi.binance.com
    Testnet: https://testnet.binancefuture.com  (ayrı anahtar gerekir!)
    """

    futures_leverage: int = 3
    """
    Kaldıraç (x). Yüksek kaldıraç = daha az marj ama hızlı likidasyon riski.
    Risk hesabı (risk_yuzde) kaldıraçtan bağımsızdır; kaldıraç sadece pozisyonun
    cüzdana sığmasını sağlar. Muhafazakâr başlangıç: 3.
    """

    futures_margin_type: str = "ISOLATED"
    """ISOLATED (izole — önerilen) veya CROSSED (çapraz). İzole: bir pozisyon patlasa
    tüm cüzdanı değil sadece o pozisyonun marjını riske atar."""

    futures_position_mode: str = "oneway"
    """
    "oneway" (tek yön — varsayılan, en yaygın) destekleniyor.
    Binance hesabın 'Hedge Mode' ise emirler reddolur → hesabı One-way'e al.
    """

    # ── Slippage koruması (indikatör 'entry' verdiğinde) ──────────────────
    slippage_accept_pct: float = 0.1
    """Gerçek fiyat indikatör girişinden bu kadar (% ) saparsa HEMEN al (kabul)."""
    slippage_max_pct: float = 1.0
    """Bu sapmanın üstündeyse işlemi ATLA (fiyat çok kaçmış, risk/ödül bozulur)."""
    slippage_wait_seconds: int = 5
    """accept ile max arasındaki sapmada, gir çizgisine dönmesi için beklenecek süre (sn)."""

    oco_stop_limit_offset_pct: float = 0.5
    """
    OCO emirde stop tetiklendikten sonra LIMIT fiyatının tetik fiyatına
    göre ne kadar 'kötü' tarafta olacağı (% — fill garantisi için).
    Örnek: stop 100, offset %0.5 → LONG çıkışta stopLimit=99.5; SHORT çıkışta stopLimit=100.5.
    Çok düşük tutarsan stop tetiklendiğinde dolum olmayabilir; çok yüksek
    tutarsan beklediğinden daha kötü fiyattan çıkarsın.
    """

    # ─────────────────────────────────────────────────────────────────────
    # Faz C — Pozisyon yaşam döngüsü ve akıllı uyarılar
    # ─────────────────────────────────────────────────────────────────────
    position_tracker_interval_seconds: int = 15
    """
    Açık pozisyonların fiyat ve durum kontrol periyodu (saniye).
    0 = tracker tamamen kapalı. 15 sn iyi denge (Binance rate-limit'i yormaz).
    """

    approach_threshold_pct: float = 0.5
    """
    'Fiyat TP/SL'ye yaklaştı' uyarısı için yüzde eşiği.
    Örn. 0.5 → fiyat hedeften %0.5 uzaktayken uyarı tetiklenir.
    """

    stagnant_near_sl_minutes: int = 15
    """
    'Stop bölgesinde uzun süredir bekliyor' uyarısı için süre eşiği (dakika).
    Fiyat SL'ye yakın bölgeye girdikten sonra bu kadar dakika kalırsa uyarı.
    """

    alert_cooldown_minutes: int = 30
    """
    Aynı tür uyarının iki kez gönderilmesi arasındaki minimum süre (dakika).
    Spam'i engeller; fiyat sınırı geçtikten sonra tekrar tetiklenirse de
    cooldown süresi dolmuş olmalı.
    """

    alert_startup_grace_minutes: int = 10
    """
    Tracker başladıktan sonra TP/SL yakınlık uyarılarını sustur (dakika).
    Bot yeniden açılınca birikmiş pozisyonlar için Telegram spam'ini önler.
    0 = kapalı. Kapanış bildirimleri etkilenmez.
    """

    enable_post_signal_commentary: bool = False
    """True ise emir/dry-run tamamlandıktan sonra arka planda anlık veri + yorum çalışır."""

    openai_api_key: str | None = None
    """Doluysa yorum OpenAI Chat Completions ile üretilebilir."""

    openai_commentary_model: str = "gpt-4o-mini"

    anthropic_api_key: str | None = None
    """Doluysa yorum Anthropic Messages API (Claude) ile üretilebilir."""

    anthropic_commentary_model: str = "claude-haiku-4-5-20251001"
    """
    Anthropic Console'da geçerli model id; eski claude-3-5-haiku-20241022 404 verebilir.
    Güncel listeler: https://docs.anthropic.com/en/docs/about-claude/models
    """

    commentary_llm: str = "auto"
    """
    auto: önce Anthropic anahtarı varsa Claude, yoksa OpenAI, yoksa kural tabanlı özet.
    anthropic | openai | none — none yalnızca ticker + şablon (API çağrısı yok).
    """

    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    """İkisi de doluysa yorum metni sendMessage ile Telegram'a gider (webhook yanıtına eklenmez)."""

    position_summary_interval_seconds: int = 300
    """>0 ise Binance spot bakiye özeti bu aralıkla Telegram'a gider (saniye). 0 = kapalı."""

    position_summary_include_ai: bool = True
    """Özet mesajına LLM yorumu ekle (COMMENTARY_LLM=none ise yine bakiye metni gider)."""

    telegram_poll_commands: bool = True
    """True ise /sat ve /ozet için getUpdates ile komut dinlenir (yalnızca TELEGRAM_CHAT_ID)."""

    commentary_indicator_context: str | None = None
    """
    Başlangıçta dosyadan okunmuş sabit metin (indikatör / strateji özeti).
    LLM'e sistem talimatıyla birlikte verilir; ayrı model eğitimi (fine-tune) gerekmez.
    """

    # ─────────────────────────────────────────────────────────────────────
    # Fon broker — Breakout Terminal (Faz 33)
    # ─────────────────────────────────────────────────────────────────────
    breakout_mode: str = "paper"
    """
    "paper"  → simülasyon PENDING.
    "live"   → Playwright sunucuda (datacenter IP → Cloudflare riski).
    "remote" → kuyruk; PC worker (scripts/fund_local_worker.py) Playwright çalıştırır.
    """

    breakout_api_key: str | None = None
    breakout_api_secret: str | None = None
    breakout_base_url: str | None = None
    """
    Breakout REST kökü. Boşsa client varsayılanı: https://api.breakoutprop.com
    (Kraken Futures şeması; imza /api/v3/... path'i ile).
    """

    # Playwright oturum yenileme — Gmail IMAP (magic link)
    breakout_email: str | None = None
    """Portal'a yazılacak e-posta (genelde Gmail)."""

    breakout_imap_host: str = "imap.gmail.com"
    breakout_imap_port: int = 993
    breakout_imap_user: str | None = None
    """IMAP kullanıcı — boşsa breakout_email kullanılır."""

    breakout_imap_password: str | None = None
    """Gmail uygulama şifresi (normal şifre değil)."""

    breakout_proxy_url: str | None = None
    """
    Playwright residential proxy (Cloudflare bypass).
    Örn: http://user:pass@host:8080 veya socks5://user:pass@host:1080
    Env: BREAKOUT_PROXY_URL
    """

    fund_worker_token: str | None = None
    """PC fund worker API token (X-Fund-Worker-Token). Env: FUND_WORKER_TOKEN."""

    fund_paper_balance_usdt: float = 10_000.0
    """Paper / remote boyutlandırma için sanal bakiye (USDT). Panelden de ayarlanabilir."""
