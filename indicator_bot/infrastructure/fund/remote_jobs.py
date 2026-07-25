"""
Fon remote job kuyruğu — sunucu yazar, PC worker Playwright ile işler.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _parse_job_expires(payload: dict[str, Any], created_at: str | None) -> datetime | None:
    """
    Job geçerlilik bitişi.
    Öncelik: payload.expires_at → created_at + timeframe GTD.
    """
    raw = payload.get("expires_at")
    if raw:
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            pass

    if not created_at:
        return None
    try:
        created = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
    except ValueError:
        return None

    try:
        from indicator_bot.infrastructure.fund.sizing import timeframe_wait_seconds

        wait = timeframe_wait_seconds(payload.get("timeframe"))
    except Exception:  # noqa: BLE001
        wait = 15 * 60
    from datetime import timedelta

    return created + timedelta(seconds=int(wait))


class FundRemoteJobRepository:
    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        self._lock = threading.Lock()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def enqueue(
        self,
        *,
        action: str,
        payload: dict[str, Any],
        position_id: int | None = None,
    ) -> int:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO fund_remote_jobs
                        (created_at, action, status, payload, position_id)
                    VALUES (?, ?, 'pending', ?, ?)
                    """,
                    (
                        _utc_now(),
                        action,
                        json.dumps(payload, ensure_ascii=False),
                        position_id,
                    ),
                )
                conn.commit()
                return int(cur.lastrowid)
            finally:
                conn.close()

    def pending_count(self) -> int:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM fund_remote_jobs WHERE status = 'pending'"
            ).fetchone()
            return int(row["n"] if row else 0)
        finally:
            conn.close()

    def expire_stale(self, *, claimed_max_age_sec: int = 1800) -> int:
        """
        Süresi dolmuş pending + uzun süredir claimed kalan işleri error yap.
        Returns: iptal edilen adet.
        """
        now = datetime.now(timezone.utc)
        n = 0
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT id, status, created_at, claimed_at, payload
                    FROM fund_remote_jobs
                    WHERE status IN ('pending', 'claimed')
                    ORDER BY id ASC
                    """
                ).fetchall()
                for row in rows:
                    payload_raw = row["payload"]
                    try:
                        payload = (
                            json.loads(payload_raw)
                            if isinstance(payload_raw, str)
                            else (payload_raw or {})
                        )
                    except json.JSONDecodeError:
                        payload = {}
                    if not isinstance(payload, dict):
                        payload = {}

                    reason = None
                    if row["status"] == "pending":
                        # Test job'ları GTD ile öldürme
                        if payload.get("test"):
                            continue
                        exp = _parse_job_expires(payload, row["created_at"])
                        if exp is not None and now >= exp:
                            reason = (
                                f"GTD/süresi doldu (expires={exp.isoformat()}) "
                                "— worker gelmeden geçti; Breakout'a basılmadı"
                            )
                    elif row["status"] == "claimed":
                        claimed_raw = row["claimed_at"]
                        try:
                            claimed = datetime.fromisoformat(
                                str(claimed_raw).replace("Z", "+00:00")
                            )
                            if claimed.tzinfo is None:
                                claimed = claimed.replace(tzinfo=timezone.utc)
                            age = (now - claimed).total_seconds()
                            if age >= claimed_max_age_sec:
                                reason = (
                                    f"claimed {int(age)}s takılı kaldı "
                                    f"(>{claimed_max_age_sec}s) — orphan"
                                )
                        except (TypeError, ValueError):
                            # claimed_at bozuk → güvenli taraf: expire
                            reason = "claimed_at okunamadı — orphan"

                    if not reason:
                        continue
                    conn.execute(
                        """
                        UPDATE fund_remote_jobs
                        SET status = 'error', error = ?
                        WHERE id = ? AND status = ?
                        """,
                        (reason[:500], int(row["id"]), row["status"]),
                    )
                    n += 1
                    logger.info("Fund job #%s stale → error: %s", row["id"], reason[:120])
                conn.commit()
            finally:
                conn.close()
        return n

    def cancel_pending_by_client_order_id(
        self, client_order_id: int | str, *, reason: str = "PENDING GTD iptal"
    ) -> int:
        """Pozisyon GTD dolunca eşleşen pending job'ı iptal et."""
        needle = str(client_order_id)
        n = 0
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT id, payload FROM fund_remote_jobs
                    WHERE status = 'pending'
                    """
                ).fetchall()
                for row in rows:
                    try:
                        payload = json.loads(row["payload"] or "{}")
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(payload, dict):
                        continue
                    if str(payload.get("client_order_id")) != needle:
                        continue
                    conn.execute(
                        """
                        UPDATE fund_remote_jobs
                        SET status = 'error', error = ?
                        WHERE id = ? AND status = 'pending'
                        """,
                        (reason[:500], int(row["id"])),
                    )
                    n += 1
                conn.commit()
            finally:
                conn.close()
        return n

    def claim_next(self, worker_id: str) -> dict[str, Any] | None:
        """Atomik claim: pending → claimed. Süresi dolmuşlar önce error olur."""
        self.expire_stale()
        with self._lock:
            conn = self._connect()
            try:
                # expire_stale lock içinde değil; çift kontrol: alınmadan önce tekrar bak
                while True:
                    row = conn.execute(
                        """
                        SELECT * FROM fund_remote_jobs
                        WHERE status = 'pending'
                        ORDER BY id ASC
                        LIMIT 1
                        """
                    ).fetchone()
                    if row is None:
                        return None

                    job_id = int(row["id"])
                    try:
                        payload = json.loads(row["payload"] or "{}")
                    except json.JSONDecodeError:
                        payload = {}
                    if not isinstance(payload, dict):
                        payload = {}

                    if not payload.get("test"):
                        exp = _parse_job_expires(payload, row["created_at"])
                        now = datetime.now(timezone.utc)
                        if exp is not None and now >= exp:
                            conn.execute(
                                """
                                UPDATE fund_remote_jobs
                                SET status = 'error', error = ?
                                WHERE id = ? AND status = 'pending'
                                """,
                                (
                                    f"GTD/süresi doldu (expires={exp.isoformat()}) "
                                    "— claim anında reddedildi",
                                    job_id,
                                ),
                            )
                            conn.commit()
                            logger.info(
                                "Fund job #%s claim reddedildi (stale)", job_id
                            )
                            continue

                    cur = conn.execute(
                        """
                        UPDATE fund_remote_jobs
                        SET status = 'claimed', claimed_at = ?, claimed_by = ?
                        WHERE id = ? AND status = 'pending'
                        """,
                        (_utc_now(), worker_id[:80], job_id),
                    )
                    if cur.rowcount != 1:
                        conn.rollback()
                        continue
                    conn.commit()
                    return self._row_to_dict(row)
            finally:
                conn.close()

    def complete(
        self,
        job_id: int,
        *,
        ok: bool,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    UPDATE fund_remote_jobs
                    SET status = ?, result = ?, error = ?
                    WHERE id = ? AND status = 'claimed'
                    """,
                    (
                        "done" if ok else "error",
                        json.dumps(result or {}, ensure_ascii=False),
                        (error or None),
                        int(job_id),
                    ),
                )
                conn.commit()
                return cur.rowcount == 1
            finally:
                conn.close()

    def cancel_pending(self, job_id: int) -> bool:
        """Sadece pending işleri iptal et (claimed/done dokunulmaz)."""
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    UPDATE fund_remote_jobs
                    SET status = 'error', error = ?
                    WHERE id = ? AND status = 'pending'
                    """,
                    ("panelden iptal edildi", int(job_id)),
                )
                conn.commit()
                return cur.rowcount == 1
            finally:
                conn.close()

    def get(self, job_id: int) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM fund_remote_jobs WHERE id = ?", (int(job_id),)
            ).fetchone()
            return self._row_to_dict(row) if row else None
        finally:
            conn.close()

    def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            # Liste öncesi stale temizliği (panel görünümü)
            try:
                self.expire_stale()
            except Exception:  # noqa: BLE001
                logger.exception("expire_stale list sırasında")
            rows = conn.execute(
                """
                SELECT * FROM fund_remote_jobs
                ORDER BY id DESC
                LIMIT ?
                """,
                (max(1, min(int(limit), 100)),),
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]
        finally:
            conn.close()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        raw = d.get("payload")
        try:
            d["payload"] = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except json.JSONDecodeError:
            d["payload"] = {}
        res = d.get("result")
        if isinstance(res, str) and res:
            try:
                d["result"] = json.loads(res)
            except json.JSONDecodeError:
                pass
        return d
