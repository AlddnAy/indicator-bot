"""
Panel giriş kullanıcıları için SQLite deposu (repository).

Sorumluluk:
    - Yeni kullanıcı oluştur (şifre hash'i ile — düz şifre ASLA buraya gelmez).
    - Kullanıcı adına göre kullanıcı getir (login doğrulaması için; hash dahil).
    - Kullanıcıları listele (şifre hash'i HARİÇ — dışarı asla sızmaz).
    - Toplam kullanıcı sayısı (seed kararı için).

GÜVENLİK NOTU:
    - password_hash yalnızca get_by_username ile (sunucu içi login akışında) döner.
    - list_users password_hash döndürmez; panele/API'ye giden veri hash içermez.
    - Şifreleri hashlemek çağıranın (route katmanı) sorumluluğudur; burada
      generate_password_hash edilmiş metin beklenir.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone

from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory

logger = logging.getLogger(__name__)


class SqliteUserRepository:
    """SQLite tabanlı kullanıcı depolama — position_repo desenini izler."""

    def __init__(self, conn_factory: DbConnectionFactory) -> None:
        # Bağlantı üreticisini enjekte ediyoruz (DI) — testte :memory: verilebilir.
        self._cf = conn_factory

    # ─────────────────────────────────────────────────────────────────────────
    # OLUŞTURMA
    # ─────────────────────────────────────────────────────────────────────────
    def create_user(
        self,
        username: str,
        password_hash: str,
        created_by: str | None = None,
    ) -> int | None:
        """
        Yeni kullanıcı satırı yaz; yeni id döner.

        username UNIQUE ihlalinde (aynı kullanıcı adı zaten varsa) None döner —
        çağıran bunu "bu kullanıcı adı zaten var" olarak yorumlar.
        password_hash zaten hashlenmiş metindir (düz şifre değil!).
        """
        # created_at: her zaman UTC ISO-8601 (diğer tablolarla tutarlı).
        created_at = datetime.now(timezone.utc).isoformat()
        conn = self._cf.get()
        try:
            with conn:
                cur = conn.execute(
                    """
                    INSERT INTO users (username, password_hash, created_at, created_by)
                    VALUES (?, ?, ?, ?)
                    """,
                    (username, password_hash, created_at, created_by),
                )
                logger.info("users.insert username=%s created_by=%s", username, created_by)
                return int(cur.lastrowid)
        except sqlite3.IntegrityError:
            # UNIQUE(username) ihlali → çakışma; çağıran None'ı çakışma olarak ele alır.
            logger.warning("users.insert çakışma: '%s' zaten var", username)
            return None

    # ─────────────────────────────────────────────────────────────────────────
    # OKUMA
    # ─────────────────────────────────────────────────────────────────────────
    def get_by_username(self, username: str) -> dict | None:
        """
        Kullanıcı adına göre tek kullanıcı döner (login doğrulaması için).

        Dönen dict: id, username, password_hash, created_at.
        password_hash BURADA döner çünkü login akışı check_password_hash için
        ona ihtiyaç duyar — bu metot yalnızca sunucu içinde kullanılmalı,
        API yanıtına konmamalı.
        Kullanıcı yoksa None.
        """
        conn = self._cf.get()
        row = conn.execute(
            """
            SELECT id, username, password_hash, created_at
            FROM users
            WHERE username = ?
            """,
            (username,),
        ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "username": row["username"],
            "password_hash": row["password_hash"],
            "created_at": row["created_at"],
        }

    def list_users(self) -> list[dict]:
        """
        Tüm kullanıcıları döner — password_hash HARİÇ (asla dışarı verme).

        Panelin "Kullanıcılar" sekmesi bunu okur; hassas hash sızmaz.
        En yeni oluşturulan en sonda (created_at ASC).
        """
        conn = self._cf.get()
        rows = conn.execute(
            """
            SELECT id, username, created_at, created_by
            FROM users
            ORDER BY created_at ASC, id ASC
            """
        ).fetchall()
        return [
            {
                "id": r["id"],
                "username": r["username"],
                "created_at": r["created_at"],
                "created_by": r["created_by"],
            }
            for r in rows
        ]

    def count(self) -> int:
        """Toplam kullanıcı sayısı — seed kararı için (0 ise başlangıç kullanıcıları eklenir)."""
        conn = self._cf.get()
        row = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()
        return int(row["n"]) if row else 0
