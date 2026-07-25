"""
Günlük risk sayacı — broker başına UTC gün sınırları (Faz 31).

Fon broker kuralları (günlük zarar limiti bakiye yüzdesi olarak):
    - 1.0R modu: 2 ardışık SL VEYA günlük zarar ≥ %2.0  → UTC gece yarısına kadar dur.
    - 0.7R modu: 3 ardışık SL VEYA günlük zarar ≥ %2.1  → UTC gece yarısına kadar dur.
    - 0.5R modu: 4 ardışık SL VEYA günlük zarar ≥ %2.0  → UTC gece yarısına kadar dur.
    Kârlı işlem ardışık SL sayacını sıfırlar.
    Günlük zarar %'si = daily_pnl_r × fund_risk_r (kısmi stoplar da doğru toplanır).

Tüm gün sınırları UTC (00:00) ile hesaplanır.
Veri: data/daily_risk.json (thread-safe, atomik yazım).
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)


def _limits_for(fund_risk_r: float) -> tuple[int, float]:
    """
    Risk moduna göre (max ardışık SL, max günlük zarar % bakiye) limitleri.

    1.0R → (2, %2.0) | 0.7R → (3, %2.1) | 0.5R → (4, %2.0)
    """
    if fund_risk_r >= 0.99:
        return 2, 2.0
    if fund_risk_r >= 0.6:
        return 3, 2.1
    return 4, 2.0


def _utc_day_key() -> str:
    """Bugünün UTC tarih anahtarı (YYYY-MM-DD)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _next_utc_midnight_iso() -> str:
    """Bir sonraki UTC gece yarısı (engel bitiş zamanı gösterimi için)."""
    now = datetime.now(timezone.utc)
    from datetime import timedelta

    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return tomorrow.isoformat()


class DailyRiskTracker:
    """
    Broker başına günlük risk durumunu tutar ve işlem açılışına izin verir mi kontrol eder.
    """

    def __init__(self, path: str = "./data/daily_risk.json") -> None:
        self._path = path
        self._lock = threading.Lock()

    # ─────────────────────────────────────────────────────────────────────────
    # Okuma / yazma
    # ─────────────────────────────────────────────────────────────────────────
    def _read_unlocked(self) -> dict[str, Any]:
        if not os.path.isfile(self._path):
            return {}
        try:
            with open(self._path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("daily_risk okunamadı %s: %s", self._path, exc)
            return {}

    def _write_unlocked(self, data: dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self._path)) or ".", exist_ok=True)
        tmp = f"{self._path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self._path)

    def _broker_state(self, broker: str) -> dict[str, Any]:
        """Broker kaydını getir; UTC günü değiştiyse sayaçları sıfırla."""
        with self._lock:
            all_data = self._read_unlocked()
            today = _utc_day_key()
            st = all_data.get(broker) or {}
            if st.get("utc_day") != today:
                # Yeni UTC günü → ardışık SL ve günlük R sıfırlanır.
                st = {
                    "utc_day": today,
                    "consecutive_sl": 0,
                    "daily_pnl_r": 0.0,
                    "blocked": False,
                    "blocked_reason": None,
                }
                all_data[broker] = st
                self._write_unlocked(all_data)
            return dict(st)

    def get_status(self, broker: str) -> dict[str, Any]:
        """Panel için broker risk özeti."""
        st = self._broker_state(broker)
        return {
            "utc_day": st.get("utc_day"),
            "consecutive_sl": int(st.get("consecutive_sl") or 0),
            "daily_pnl_r": float(st.get("daily_pnl_r") or 0.0),
            "blocked": bool(st.get("blocked")),
            "blocked_reason": st.get("blocked_reason"),
            "next_reset_utc": _next_utc_midnight_iso(),
        }

    # ─────────────────────────────────────────────────────────────────────────
    # İşlem açma kontrolü
    # ─────────────────────────────────────────────────────────────────────────
    def can_open(
        self,
        broker: str,
        *,
        fund_risk_r: float = 1.0,
    ) -> tuple[bool, str | None]:
        """
        Bu broker'da yeni işlem açılabilir mi?

        fund_risk_r: 1.0, 0.7 veya 0.5 (fon risk modu, bakiye yüzdesi).
        Returns: (izin_var, red_sebebi)
        """
        st = self._broker_state(broker)
        if st.get("blocked"):
            reason = st.get("blocked_reason") or "Günlük risk limiti — UTC gece yarısına kadar dur."
            return False, str(reason)

        cons = int(st.get("consecutive_sl") or 0)
        daily_r = float(st.get("daily_pnl_r") or 0.0)
        max_sl, max_loss_pct = _limits_for(fund_risk_r)
        daily_loss_pct = daily_r * fund_risk_r  # negatif = zarar (% bakiye)

        if cons >= max_sl:
            return False, (
                f"Fon {fund_risk_r:g}R: {cons} ardışık SL (limit {max_sl}) — "
                f"UTC gece yarısına kadar dur."
            )
        if daily_loss_pct <= -max_loss_pct + 1e-9:
            return False, (
                f"Fon {fund_risk_r:g}R: günlük zarar %{-daily_loss_pct:.2f} "
                f"(limit %{max_loss_pct:g}) — UTC gece yarısına kadar dur."
            )

        return True, None

    # ─────────────────────────────────────────────────────────────────────────
    # Kapanış kaydı
    # ─────────────────────────────────────────────────────────────────────────
    def record_close(
        self,
        broker: str,
        *,
        close_reason: str,
        pnl_r: float | None,
        fund_risk_r: float = 1.0,
    ) -> None:
        """
        Pozisyon kapandığında sayaçları güncelle.

        - SL: ardışık SL +1; günlük R'ye pnl_r ekle.
        - Kârlı kapanış (TP veya pnl_r > 0): ardışık SL sıfırla.
        - Limit aşılırsa blocked=True yap (aynı gün içinde tekrar denemesin).
        """
        with self._lock:
            all_data = self._read_unlocked()
            today = _utc_day_key()
            st = all_data.get(broker) or {}
            if st.get("utc_day") != today:
                st = {"utc_day": today, "consecutive_sl": 0, "daily_pnl_r": 0.0,
                      "blocked": False, "blocked_reason": None}

            reason_u = (close_reason or "").upper()
            pr = float(pnl_r) if pnl_r is not None else 0.0

            if reason_u == "SL" or pr < 0:
                st["consecutive_sl"] = int(st.get("consecutive_sl") or 0) + 1
            elif reason_u == "TP" or pr > 0:
                # Kârlı işlem ardışık SL sayacını sıfırlar (kullanıcı talebi).
                st["consecutive_sl"] = 0

            if pnl_r is not None:
                st["daily_pnl_r"] = float(st.get("daily_pnl_r") or 0.0) + pr

            # Limit kontrolü → blocked işaretle
            cons = int(st.get("consecutive_sl") or 0)
            daily_r = float(st.get("daily_pnl_r") or 0.0)
            max_sl, max_loss_pct = _limits_for(fund_risk_r)
            daily_loss_pct = daily_r * fund_risk_r
            blocked = False
            block_reason = None

            if cons >= max_sl:
                blocked = True
                block_reason = (
                    f"{cons} ardışık SL ({fund_risk_r:g}R modu, limit {max_sl}) — "
                    f"UTC gece yarısına kadar dur."
                )
            elif daily_loss_pct <= -max_loss_pct + 1e-9:
                blocked = True
                block_reason = (
                    f"Günlük zarar %{-daily_loss_pct:.2f} "
                    f"({fund_risk_r:g}R modu, limit %{max_loss_pct:g})."
                )

            st["blocked"] = blocked
            st["blocked_reason"] = block_reason
            all_data[broker] = st
            self._write_unlocked(all_data)

            if blocked:
                logger.info("DailyRiskTracker %s blocked: %s", broker, block_reason)
