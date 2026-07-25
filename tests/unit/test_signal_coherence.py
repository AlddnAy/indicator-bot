"""Sinyal tutarlılık (Mesdicator yön koruması + düzelt modu) testleri."""

from __future__ import annotations

from indicator_bot.domain.signal import TradeSide, parse_signal_from_webhook_dict
from indicator_bot.domain.signal_coherence import (
    extract_alert_side_hint,
    infer_side_from_levels,
    resolve_signal_coherence,
    validate_signal_coherence,
)


def test_infer_long_from_mesdicator_levels():
    side = infer_side_from_levels(8.708, 8.605, 8.811)
    assert side == TradeSide.LONG


def test_infer_short_from_mesdicator_levels():
    side = infer_side_from_levels(8.703, 8.806, 8.600)
    assert side == TradeSide.SHORT


def test_strict_reject_long_with_bearish_geometry():
    sig = parse_signal_from_webhook_dict(
        {
            "islem": "LONG",
            "sembol": "LINKUSDT",
            "entry": 8.703,
            "stop_loss": 8.806,
            "take_profit": 8.600,
        }
    )
    out = resolve_signal_coherence(sig, mode="strict")
    assert out.blocked
    assert out.reason


def test_repair_long_islem_with_short_levels():
    sig = parse_signal_from_webhook_dict(
        {
            "islem": "LONG",
            "sembol": "LINKUSDT",
            "entry": 8.703,
            "stop_loss": 8.806,
            "take_profit": 8.600,
        }
    )
    out = resolve_signal_coherence(sig, mode="repair")
    assert not out.blocked
    assert out.repaired
    assert out.signal.side == TradeSide.SHORT
    assert out.original_side == "LONG"


def test_repair_with_matching_bearish_alert():
    sig = parse_signal_from_webhook_dict(
        {
            "islem": "LONG",
            "sembol": "LINKUSDT",
            "entry": 8.703,
            "stop_loss": 8.806,
            "take_profit": 8.600,
        }
    )
    hint = extract_alert_side_hint('LINK-mesdicator-bearish. {"islem":"LONG"}')
    out = resolve_signal_coherence(sig, mode="repair", alert_side_hint=hint)
    assert not out.blocked
    assert out.signal.side == TradeSide.SHORT


def test_repair_blocks_alert_vs_levels_conflict():
    sig = parse_signal_from_webhook_dict(
        {
            "islem": "LONG",
            "sembol": "LINKUSDT",
            "entry": 8.703,
            "stop_loss": 8.806,
            "take_profit": 8.600,
        }
    )
    hint = extract_alert_side_hint('LINK-mesdicator-bullish. {"islem":"LONG"}')
    out = resolve_signal_coherence(sig, mode="repair", alert_side_hint=hint)
    assert out.blocked
    assert "alarm adı" in (out.reason or "")


def test_accept_long_with_matching_geometry():
    sig = parse_signal_from_webhook_dict(
        {
            "islem": "LONG",
            "sembol": "LINKUSDT",
            "entry": 8.708,
            "stop_loss": 8.605,
            "take_profit": 8.811,
        }
    )
    assert validate_signal_coherence(sig) is None
    out = resolve_signal_coherence(sig, mode="repair")
    assert not out.blocked
    assert not out.repaired


def test_alert_name_hint_mismatch_strict():
    sig = parse_signal_from_webhook_dict(
        {
            "islem": "LONG",
            "sembol": "LINKUSDT",
            "entry": 8.708,
            "stop_loss": 8.605,
            "take_profit": 8.811,
        }
    )
    hint = extract_alert_side_hint('LINK-mesdicator-bearish. {"islem":"LONG"}')
    err = validate_signal_coherence(sig, alert_side_hint=hint)
    assert err is not None
    assert "alarm adı" in err
