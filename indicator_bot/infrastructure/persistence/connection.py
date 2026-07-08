"""
SQLite bağlantı yönetimi — thread-safe.

Tasarım:
    - Her thread kendi bağlantısını alır (threading.local) — SQLite varsayılan olarak
      tek-thread'lik bağlantıları sever; check_same_thread=True ile koruma var.
    - DbConnectionFactory uygulama boyunca tek instance; settings'ten path okur.
    - get() çağrısı bağlantıyı oluşturur (lazy) + şemayı bootstrap eder.
    - in-memory mod (":memory:") test için: her test kendi connection'ını alır.

Neden global instance değil de factory?
    Test edilebilirlik. ConnectionFactory'yi dışarıdan veriyoruz → testte fake/in-memory
    factory verilebilir. Clean Arch'in DI ilkesine uyar.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from typing import Optional

from indicator_bot.infrastructure.persistence.schema import bootstrap_schema

logger = logging.getLogger(__name__)


class DbConnectionFactory:
    """
    SQLite bağlantı üreticisi — thread başına bir bağlantı verir.

    Kullanım:
        factory = DbConnectionFactory("./data/indicator_bot.db")
        conn = factory.get()  # current thread için connection (lazy + schema bootstrap)
        with conn:            # context manager → commit/rollback yönetimi
            conn.execute(...)
    """

    def __init__(self, db_path: str) -> None:
        # ":memory:" özel — disk dosyası yok, sadece RAM (test'te kullanılır).
        self._path = db_path
        # Her thread'e özel bağlantı; thread-safe erişim için zorunlu.
        self._local = threading.local()
        # In-memory bayraq: özel davranış (paylaşılan connection).
        self._is_memory = db_path == ":memory:"
        # In-memory için tek bir connection paylaşılır (her thread aynı RAM'i görmek için).
        self._memory_conn: Optional[sqlite3.Connection] = None
        self._memory_lock = threading.Lock()

    def get(self) -> sqlite3.Connection:
        """
        Mevcut thread için connection döndür. Yoksa oluştur + şemayı bootstrap et.

        in-memory modunda: tek connection tüm thread'lerce paylaşılır
        (check_same_thread=False + lock ile thread güvenliği).
        """
        if self._is_memory:
            # In-memory için tek shared connection — test izolasyonu fixture seviyesinde sağlanır.
            with self._memory_lock:
                if self._memory_conn is None:
                    self._memory_conn = sqlite3.connect(
                        ":memory:", check_same_thread=False
                    )
                    self._configure(self._memory_conn)
                    bootstrap_schema(self._memory_conn)
                return self._memory_conn

        # Normal disk DB: thread başına connection.
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn

        # Üst dizin yoksa oluştur (örn. ./data/indicator_bot.db için ./data/).
        parent = os.path.dirname(os.path.abspath(self._path))
        if parent:
            os.makedirs(parent, exist_ok=True)

        conn = sqlite3.connect(self._path)
        self._configure(conn)
        # İlk thread şemayı kurar; diğer thread'ler 'IF NOT EXISTS' sayesinde sorunsuz.
        bootstrap_schema(conn)
        self._local.conn = conn
        logger.debug("SQLite connection açıldı thread=%s path=%s",
                     threading.current_thread().name, self._path)
        return conn

    @staticmethod
    def _configure(conn: sqlite3.Connection) -> None:
        """
        Bağlantı ayarları:
            - row_factory = sqlite3.Row → satırlar sözlük gibi erişilebilir (row["id"]).
            - foreign_keys=ON → FK kısıtlarını uygula (varsayılan kapalı SQLite'ta).
            - journal_mode=WAL → çoklu okuma + tek yazma performansı; üretim için iyi.
        """
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        # WAL: in-memory'de anlamsız; disk'te performans artışı.
        # WAL ne yapar: yazımlar ayrı dosyaya gider, okuma kilitleri azalır.
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
        except sqlite3.OperationalError:
            # Bazı ortamlarda WAL desteklenmeyebilir (örn. read-only fs); sessizce geç.
            pass

    def close(self) -> None:
        """Mevcut thread'in connection'ını kapat (cleanup için)."""
        if self._is_memory:
            with self._memory_lock:
                if self._memory_conn is not None:
                    self._memory_conn.close()
                    self._memory_conn = None
            return
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None
