"""Breakout canonical fund stats tests."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from indicator_bot.infrastructure.fund.breakout_canonical import (
    breakout_stats_summary,
    canonical_json_path,
    load_canonical_trades,
    stats_for_period,
)


def test_canonical_json_exists():
    p = canonical_json_path()
    assert p.is_file(), f"missing {p}"


def test_load_trades_count():
    trades = load_canonical_trades()
    assert len(trades) == 38
    baseline = sum(1 for t in trades if t["source"] == "baseline")
    ss = sum(1 for t in trades if t["source"] == "screenshot_20260808")
    assert baseline == 25
    assert ss == 13


def test_screenshot_hype_sl_ref():
    trades = load_canonical_trades()
    hype_sl = [t for t in trades if t.get("ref") == "XT258VR"]
    assert len(hype_sl) == 1
    assert hype_sl[0]["net_pnl"] == pytest.approx(-74.75)
    assert hype_sl[0]["close_reason"] == "SL"


def test_stats_periods_shape():
    # Sabit "şimdi": 2026-08-08 öğlen UTC+3 civarı
    now = datetime(2026, 8, 8, 10, 0, tzinfo=timezone.utc)
    summary = breakout_stats_summary(now=now)
    assert summary["trade_count"] == 38
    for key in ("1", "3", "7", "15", "30"):
        assert key in summary["periods"]
        p = summary["periods"][key]
        assert "win_rate" in p
        assert "net_pnl" in p
        assert "by_symbol" in p


def test_7d_includes_aug_trades_only():
    now = datetime(2026, 8, 8, 10, 0, tzinfo=timezone.utc)
    trades = load_canonical_trades()
    p7 = stats_for_period(trades, days=7, now=now)
    # 4-8 Ağu SS = 13 işlem; Tem baseline 7 gün penceresine girmez
    assert p7["total"] == 13
    assert p7["tp"] + p7["sl"] == 13
