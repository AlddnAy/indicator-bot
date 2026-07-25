"""
Fon broker (Breakout) kural motoru — saf kontroller, HTTP yok.

Kurallar (kullanıcı tanımı):
    1) Yalnızca LIMIT emir (MARKET yok).
    2) Aynı anda max 3 OPEN+PENDING pozisyon.
    3) Günlük risk (UTC):
         - fund_risk_r ≈ 1.0 → 2 ardışık SL VEYA günlük zarar ≥ %2.0 → gün sonuna kadar dur
         - fund_risk_r ≈ 0.7 → 3 ardışık SL VEYA günlük zarar ≥ %2.1 → gün sonuna kadar dur
         - fund_risk_r ≈ 0.5 → 4 ardışık SL VEYA günlük zarar ≥ %2.0 → gün sonuna kadar dur
    4) Webhook'ta entry (limit fiyatı) zorunlu.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from indicator_bot.domain.broker import BROKER_FUND
from indicator_bot.domain.signal import Signal
from indicator_bot.infrastructure.fund.symbol_allowlist import (
    DEFAULT_FUND_SYMBOLS,
    symbol_allowed_for_fund,
)

if TYPE_CHECKING:
    from indicator_bot.infrastructure.daily_risk_tracker import DailyRiskTracker
    from indicator_bot.infrastructure.persistence.position_repo import SqlitePositionRepository


# Eşzamanlı açık/pending üst sınırı (fon hesabı kuralı).
MAX_CONCURRENT_POSITIONS = 3


@dataclass(frozen=True)
class FundRuleResult:
    """Kural değerlendirme sonucu."""
    ok: bool
    error: str | None = None


def evaluate_fund_rules(
    signal: Signal,
    *,
    fund_risk_r: float = 1.0,
    daily_risk: "DailyRiskTracker | None" = None,
    position_repo: "SqlitePositionRepository | None" = None,
    max_positions: int = MAX_CONCURRENT_POSITIONS,
    allowed_symbols: list[str] | None = None,
    symbol_binance: str | None = None,
) -> FundRuleResult:
    """
    Emir göndermeden önce tüm fon kapılarını kontrol et.

    Returns:
        FundRuleResult(ok=True)  → devam edilebilir
        FundRuleResult(ok=False, error=...) → atla / reddet
    """
    # ── Sembol allowlist (panel seçimleri) ──────────────────────────────────
    sym = symbol_binance or getattr(signal, "symbol_tv", None) or ""
    allowed = allowed_symbols if allowed_symbols is not None else list(DEFAULT_FUND_SYMBOLS)
    if not symbol_allowed_for_fund(str(sym), allowed):
        return FundRuleResult(
            ok=False,
            error=(
                f"Fon: sembol allowlist dışı ({sym}). "
                f"Aktif: {', '.join(allowed)}. Panel → Ayarlar."
            ),
        )

    # ── Günlük risk / ardışık SL (UTC) ────────────────────────────────────
    if daily_risk is not None:
        allowed_risk, reason = daily_risk.can_open(BROKER_FUND, fund_risk_r=fund_risk_r)
        if not allowed_risk:
            return FundRuleResult(ok=False, error=f"Fon risk: {reason}")

    # ── Max eşzamanlı pozisyon ────────────────────────────────────────────
    if position_repo is not None:
        open_n = position_repo.count_active_by_broker(BROKER_FUND)
        if open_n >= max_positions:
            return FundRuleResult(
                ok=False,
                error=(
                    f"Fon: max {max_positions} eşzamanlı işlem "
                    f"({open_n} açık/bekleyen) — atlandı."
                ),
            )

    # ── Limit için entry zorunlu ──────────────────────────────────────────
    if signal.entry is None or float(signal.entry) <= 0:
        return FundRuleResult(
            ok=False,
            error="Fon: limit emir için webhook'ta 'entry' (giriş fiyatı) gerekli.",
        )

    return FundRuleResult(ok=True)
