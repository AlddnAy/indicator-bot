"""
TradingView sinyal tutarlılığı — Mesdicator yön koruması + düzelt modu.

Modlar (runtime signal_coherence_mode):
    off    — kontrol yok
    strict — uyuşmazlıkta reddet (eski davranış)
    repair — entry/stop/tp seviyelerine güven; yanlış islem düzeltilir
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Literal

from indicator_bot.domain.signal import Signal, TradeSide
from indicator_bot.infrastructure.binance.risk_sizing import validate_stop_vs_entry

CoherenceMode = Literal["off", "strict", "repair"]
COHERENCE_MODES: frozenset[str] = frozenset({"off", "strict", "repair"})


@dataclass(frozen=True)
class CoherenceOutcome:
    """Tutarlılık kapısı sonucu."""

    signal: Signal
    blocked: bool
    reason: str | None = None
    repaired: bool = False
    repair_note: str | None = None
    original_side: str | None = None


def extract_alert_side_hint(raw_text: str) -> TradeSide | None:
    """
    TradingView alarm gövdesinin JSON öncesindeki metinden yön ipucu çıkar.
    Örn: 'LINK-mesdicator-bearish. {"islem":"SHORT",...}'
    """
    if not raw_text or not str(raw_text).strip():
        return None
    prefix = str(raw_text).split("{", 1)[0].lower()
    if not prefix.strip():
        return None
    bearish = (
        "mesdicator-bearish" in prefix
        or re.search(r"\bbearish\b", prefix)
        or re.search(r"\bshort\b", prefix)
    )
    bullish = (
        "mesdicator-bullish" in prefix
        or re.search(r"\bbullish\b", prefix)
        or re.search(r"\blong\b", prefix)
    )
    if bearish and not bullish:
        return TradeSide.SHORT
    if bullish and not bearish:
        return TradeSide.LONG
    return None


def side_hint_from_payload(data: dict[str, Any]) -> TradeSide | None:
    """Opsiyonel JSON alanları: yon / direction / signal."""
    for key in ("yon", "direction", "signal"):
        raw = data.get(key)
        if raw is None or str(raw).strip() == "":
            continue
        s = str(raw).strip().lower()
        if s in ("bearish", "short", "sat", "satış", "satis", "sell"):
            return TradeSide.SHORT
        if s in ("bullish", "long", "al", "alış", "alis", "buy"):
            return TradeSide.LONG
    return None


def infer_side_from_levels(
    entry: float | None,
    stop: float | None,
    tp: float | None,
) -> TradeSide | None:
    """
    Mesdicator seviyelerinden yön çıkarımı.
    LONG:  stop < entry < tp
    SHORT: tp < entry < stop
    """
    if entry is None or stop is None or tp is None:
        return None
    try:
        e, s, t = float(entry), float(stop), float(tp)
    except (TypeError, ValueError):
        return None
    if e <= 0 or s <= 0 or t <= 0:
        return None
    long_geom = s < e < t
    short_geom = t < e < s
    if long_geom and not short_geom:
        return TradeSide.LONG
    if short_geom and not long_geom:
        return TradeSide.SHORT
    return None


def _validate_tp_vs_entry(entry: float, tp: float, side: TradeSide) -> str | None:
    if side == TradeSide.LONG and tp <= entry:
        return "LONG için take_profit giriş fiyatının üstünde olmalı."
    if side == TradeSide.SHORT and tp >= entry:
        return "SHORT için take_profit giriş fiyatının altında olmalı."
    return None


def _levels_valid_for_side(signal: Signal, side: TradeSide) -> str | None:
    entry = signal.entry
    stop = signal.stop_loss
    tp = signal.take_profit
    if entry is None or stop is None or tp is None:
        return "entry, stop_loss ve take_profit gerekli (Mesdicator seviyeleri)."
    err = validate_stop_vs_entry(float(entry), float(stop), side)
    if err:
        return err
    err = _validate_tp_vs_entry(float(entry), float(tp), side)
    if err:
        return err
    inferred = infer_side_from_levels(entry, stop, tp)
    if inferred is None:
        return "entry/stop/tp seviyeleri belirsiz (yön çıkarılamadı)."
    if inferred != side:
        return (
            f"Seviyeler {inferred.value} yönünü gösteriyor; "
            f"beklenen {side.value} ile uyuşmuyor."
        )
    return None


def validate_signal_coherence(
    signal: Signal,
    *,
    alert_side_hint: TradeSide | None = None,
    payload_side_hint: TradeSide | None = None,
) -> str | None:
    """
    Katı mod: tutarsızlıkta Türkçe hata metni; geçerliyse None.
    """
    hints: list[tuple[str, TradeSide]] = []
    if alert_side_hint is not None:
        hints.append(("alarm adı", alert_side_hint))
    if payload_side_hint is not None:
        hints.append(("JSON yon/direction", payload_side_hint))

    for label, hint in hints:
        if hint != signal.side:
            return (
                f"Sinyal tutarsız: {label} {hint.value} gösteriyor "
                f"ama islem={signal.side.value}. İşlem açılmadı (TV alarm koşulunu kontrol et)."
            )

    err = _levels_valid_for_side(signal, signal.side)
    if err:
        if "Seviyeler" in err or "belirsiz" in err:
            return f"Sinyal tutarsız: islem={signal.side.value} ama {err}"
        return f"Sinyal tutarsız: {err} (islem={signal.side.value})."

    return None


def resolve_signal_coherence(
    signal: Signal,
    *,
    mode: CoherenceMode = "repair",
    alert_side_hint: TradeSide | None = None,
    payload_side_hint: TradeSide | None = None,
) -> CoherenceOutcome:
    """
    Tutarlılık kapısı — strict veya repair modunda sinyali geçir / düzelt / reddet.
    """
    if mode == "off":
        return CoherenceOutcome(signal=signal, blocked=False)

    if mode == "strict":
        err = validate_signal_coherence(
            signal,
            alert_side_hint=alert_side_hint,
            payload_side_hint=payload_side_hint,
        )
        if err:
            return CoherenceOutcome(signal=signal, blocked=True, reason=err)
        return CoherenceOutcome(signal=signal, blocked=False)

    # ── repair: seviye geometrisi chart yönü ───────────────────────────────
    inferred = infer_side_from_levels(
        signal.entry, signal.stop_loss, signal.take_profit
    )
    if inferred is None:
        return CoherenceOutcome(
            signal=signal,
            blocked=True,
            reason=(
                "Sinyal reddedildi: entry/stop/tp ile yön çıkarılamadı "
                "(Mesdicator seviyeleri eksik veya belirsiz)."
            ),
        )

    for label, hint in (
        ("alarm adı", alert_side_hint),
        ("JSON yon/direction", payload_side_hint),
    ):
        if hint is not None and hint != inferred:
            return CoherenceOutcome(
                signal=signal,
                blocked=True,
                reason=(
                    f"Sinyal tutarsız: {label} {hint.value} ama seviyeler "
                    f"{inferred.value} gösteriyor — ikisi çelişiyor, işlem açılmadı."
                ),
            )

    level_err = _levels_valid_for_side(signal, inferred)
    if level_err:
        return CoherenceOutcome(
            signal=signal,
            blocked=True,
            reason=f"Sinyal reddedildi: {level_err}",
        )

    if signal.side == inferred:
        return CoherenceOutcome(signal=signal, blocked=False)

    original = signal.side.value
    fixed = replace(signal, side=inferred)
    note = (
        f"Webhook islem={original} yazıyordu; entry/stop/tp {inferred.value} "
        f"gösteriyor → {inferred.value} ile devam edildi."
    )
    return CoherenceOutcome(
        signal=fixed,
        blocked=False,
        repaired=True,
        repair_note=note,
        original_side=original,
    )
