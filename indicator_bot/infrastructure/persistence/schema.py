"""
SQLite şeması — tablolar, indexler ve bootstrap fonksiyonu.

Tasarım kararları:
    - Tek dosyada (indicator_bot.db) tüm tablolar tutulur — yedek alması kolay.
    - Migration framework yok (greenfield); sürüm ilerlerse `ALTER TABLE` manuel yapılır.
    - JSON serbest detay (`raw_payload`, `event.detail`) `TEXT` olarak yazılır;
      sorgulamak gerekirse SQLite'ın json1 extension'ı kullanılır.
    - Tarih alanları ISO-8601 string olarak (UTC) — int timestamp yerine human-readable.

Tablolar:
    signals          — gelen ham sinyallerin tamamı (kabul edilen + reddedilen)
    positions        — açılan pozisyonların yaşam döngüsü
    position_events  — pozisyon olayları (uyarı, durum değişimi, kapanış)
    users            — panel giriş kullanıcıları (kullanıcı adı + şifre hash'i)
"""

from __future__ import annotations

import sqlite3
import logging

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# CREATE TABLE ifadeleri
# ─────────────────────────────────────────────────────────────────────────────

# signals: hem kabul edilen hem reddedilen sinyaller burada.
# accepted=1 → parse başarılı; accepted=0 → reddedildi (rejection_reason dolu)
# order_attempted=1 → bot emir göndermeyi denedi; sonucu order_succeeded
SIGNALS_TABLE = """
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at TEXT NOT NULL,             -- UTC ISO-8601
    symbol_tv TEXT,                        -- normalize edilmiş TV sembolü
    side TEXT,                             -- LONG / SHORT
    timeframe TEXT,                        -- 5m, 1h, vs (Faz B)
    strategy TEXT,                         -- strateji etiketi (opsiyonel)
    volume REAL,                           -- sabit hacim modu için
    stop_loss REAL,                        -- mutlak stop
    stop_yuzde REAL,                       -- yüzde stop
    risk_yuzde REAL,                       -- bakiye risk %
    tp_r REAL,                             -- TP = R × tp_r
    raw_payload TEXT,                      -- orjinal JSON gövdesi (debug + backtest)
    accepted INTEGER NOT NULL,             -- 1 parse OK, 0 reddedildi
    rejection_reason TEXT,                 -- accepted=0 ise sebep
    mode TEXT,                             -- dry_run / binance_live / fund_live
    broker TEXT DEFAULT 'binance',         -- hangi broker için kayıt (Faz 31)
    order_attempted INTEGER NOT NULL DEFAULT 0,
    order_succeeded INTEGER,               -- 1/0; bot emir denediyse sonuç
    order_error TEXT                       -- başarısızsa kısa hata metni
);
"""

# positions: açılan veya bekleyen pozisyonlar.
# status: PENDING (limit bekliyor) | OPEN | CLOSED_* | FAILED | CANCELLED
# broker: binance | fund (Faz 31 çoklu-broker)
POSITIONS_TABLE = """
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id INTEGER NOT NULL REFERENCES signals(id),
    opened_at TEXT NOT NULL,
    symbol_binance TEXT NOT NULL,          -- BTCUSDT (Binance formatı)
    side TEXT NOT NULL,                    -- LONG / SHORT
    timeframe TEXT,
    strategy TEXT,
    broker TEXT NOT NULL DEFAULT 'binance', -- hangi broker (binance / fund)
    entry_order_id INTEGER,                -- Binance MARKET/LIMIT orderId
    entry_price REAL,                      -- ortalama dolum fiyatı veya limit fiyatı
    executed_qty REAL,                     -- gerçekten dolan miktar (taban coin)
    stop_price REAL,                       -- planlanmış SL tetik fiyatı
    tp_price REAL,                         -- planlanmış TP fiyatı
    tp_order_id INTEGER,                   -- OCO TP veya tek TP order id
    sl_order_id INTEGER,                   -- OCO SL veya tek SL order id
    planned_r REAL,                        -- hedef R (TP mesafesi / stop mesafesi)
    limit_expires_at TEXT,                 -- LIMIT GTD bitiş (UTC ISO-8601)
    status TEXT NOT NULL,
    closed_at TEXT,
    close_price REAL,                      -- kapanış fiyatı (varsa)
    close_reason TEXT,                     -- TP / SL / MANUAL / vs.
    pnl_quote REAL,                        -- quote birimi cinsi PnL (örn. USDT)
    pnl_r REAL                             -- R cinsi PnL (kazanım sınıflandırma için)
);
"""

# position_events: pozisyon yolculuğunda olan her şey.
# kind: opened | approaching_tp | approaching_sl | stagnant_near_sl | stagnant_breakeven
#       big_profit_unreal | closed_tp | closed_sl | closed_manual | other
# detail: serbest JSON (anlık fiyat, uzaklık vs.)
POSITION_EVENTS_TABLE = """
CREATE TABLE IF NOT EXISTS position_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    position_id INTEGER NOT NULL REFERENCES positions(id),
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT,                           -- JSON
    sent_to_telegram INTEGER NOT NULL DEFAULT 0
);
"""

# users: panel giriş kullanıcıları.
# Şifre ASLA düz metin tutulmaz — sadece werkzeug pbkdf2:sha256 hash'i saklanır.
# username UNIQUE → aynı kullanıcı adı iki kez oluşturulamaz.
# created_by: kullanıcıyı kimin oluşturduğu (ilk seed'de "system").
USERS_TABLE = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT
);
"""

# fund_remote_jobs: sunucu kuyruğu — PC worker Playwright ile işler (BREAKOUT_MODE=remote).
FUND_REMOTE_JOBS_TABLE = """
CREATE TABLE IF NOT EXISTS fund_remote_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    action TEXT NOT NULL,                  -- place_limit | cancel_limit | close_position
    status TEXT NOT NULL,                  -- pending | claimed | done | error
    claimed_at TEXT,
    claimed_by TEXT,
    payload TEXT NOT NULL,                 -- JSON
    result TEXT,                           -- JSON
    error TEXT,
    position_id INTEGER
);
"""

# Performans index'leri — yaygın sorguları hızlandırır.
INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_signals_received_at ON signals(received_at);",
    "CREATE INDEX IF NOT EXISTS idx_signals_symbol_tf ON signals(symbol_tv, timeframe);",
    "CREATE INDEX IF NOT EXISTS idx_signals_broker ON signals(broker);",
    "CREATE INDEX IF NOT EXISTS idx_positions_status ON positions(status);",
    "CREATE INDEX IF NOT EXISTS idx_positions_broker_status ON positions(broker, status);",
    "CREATE INDEX IF NOT EXISTS idx_positions_opened_at ON positions(opened_at);",
    "CREATE INDEX IF NOT EXISTS idx_positions_symbol_tf ON positions(symbol_binance, timeframe);",
    "CREATE INDEX IF NOT EXISTS idx_events_position_id ON position_events(position_id);",
    "CREATE INDEX IF NOT EXISTS idx_events_kind_at ON position_events(kind, at);",
    "CREATE INDEX IF NOT EXISTS idx_fund_jobs_status ON fund_remote_jobs(status, id);",
]

# Mevcut DB'lere yeni kolon eklemek için (Faz 31 migration).
# CREATE TABLE IF NOT EXISTS yeni kolonları eski tablolara eklemez → ALTER TABLE.
_MIGRATIONS: list[tuple[str, str, str]] = [
    ("signals", "broker", "TEXT DEFAULT 'binance'"),
    ("positions", "broker", "TEXT NOT NULL DEFAULT 'binance'"),
    ("positions", "planned_r", "REAL"),
    ("positions", "limit_expires_at", "TEXT"),
]


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    """Tablodaki mevcut kolon adlarını döndür (migration için)."""
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(r[1]) for r in rows}


def migrate_schema(conn: sqlite3.Connection) -> None:
    """
    Eski veritabanlarına yeni kolonları ekle (ALTER TABLE).

    Her kolon için PRAGMA ile kontrol — zaten varsa atlanır (idempotent).
    """
    for table, col, col_def in _MIGRATIONS:
        existing = _column_names(conn, table)
        if col in existing:
            continue
        sql = f"ALTER TABLE {table} ADD COLUMN {col} {col_def}"
        conn.execute(sql)
        logger.info("SQLite migration: %s.%s eklendi.", table, col)


def bootstrap_schema(conn: sqlite3.Connection) -> None:
    """
    Verilen bağlantı üzerinde şemayı kurar (tablolar yoksa).

    Idempotent: kaç kez çağrılırsa çağrılsın hiçbir veri kaybı olmaz; tablolar
    sadece yoksa yaratılır. Test'lerde in-memory DB ile de çalışır.
    """
    cur = conn.cursor()
    cur.executescript(
        SIGNALS_TABLE
        + POSITIONS_TABLE
        + POSITION_EVENTS_TABLE
        + USERS_TABLE
        + FUND_REMOTE_JOBS_TABLE
    )
    # Eski tablolara yeni kolonları ekle — index'ler broker vb. kolonlara bağlı.
    migrate_schema(conn)
    for idx_sql in INDEXES:
        cur.execute(idx_sql)
    conn.commit()
    logger.info("SQLite şema hazır (tablolar + indexler + migration).")
