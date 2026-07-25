"""
position_tracker/state_machine.py testleri — saf mantık.

Test edilen:
    - signed_distance_pct (yön bilgisi taşır)
    - evaluate(): TP/SL yakınlığı → kind veya None
    - LONG ve SHORT yön mantığı doğru mu
"""

from __future__ import annotations

import math

from indicator_bot.infrastructure.position_tracker.state_machine import (
    Side,
    TrackedPosition,
    evaluate,
    signed_distance_pct,
)


def _pos(side: Side, *, entry=100.0, stop=98.0, tp=104.0) -> TrackedPosition:
    """Yardımcı: tipik bir pozisyon üret."""
    return TrackedPosition(
        id=1, symbol="BTCUSDT", side=side,
        entry_price=entry, stop_price=stop, tp_price=tp,
    )


# ─────────────────────────────────────────────────────────────────────────────
# signed_distance_pct
# ─────────────────────────────────────────────────────────────────────────────
class TestSignedDistance:
    def test_positive_when_now_above(self):
        # 105 vs 100 → +5%
        assert math.isclose(signed_distance_pct(105, 100), 5.0)

    def test_negative_when_now_below(self):
        assert math.isclose(signed_distance_pct(95, 100), -5.0)

    def test_zero_target_returns_zero(self):
        """target=0 → 0 (division by zero koruma)."""
        assert signed_distance_pct(50, 0) == 0.0

    def test_same_returns_zero(self):
        assert signed_distance_pct(100, 100) == 0.0


# ─────────────────────────────────────────────────────────────────────────────
# evaluate — LONG
# ─────────────────────────────────────────────────────────────────────────────
class TestEvaluateLong:
    """LONG: stop entry'nin altında, TP üstünde. Fiyat aşağı → SL yakın; yukarı → TP yakın."""

    def test_safe_zone_no_alert(self):
        """Fiyat entry civarı, ne SL ne TP yakın → None."""
        pos = _pos(Side.LONG, entry=100, stop=98, tp=104)
        assert evaluate(pos, 100.5, approach_threshold_pct=0.5) is None

    def test_approaching_sl_below_threshold(self):
        """Fiyat SL'ye %0.5 yakın → approaching_sl."""
        pos = _pos(Side.LONG, entry=100, stop=98, tp=104)
        # 98 × 1.005 = 98.49 — yani 98.49'a kadar 'yakın' sayılır.
        assert evaluate(pos, 98.4, approach_threshold_pct=0.5) == "approaching_sl"

    def test_stop_breached_returns_approaching_sl(self):
        """Fiyat stop'un altına geçti — yine approaching_sl (kapanış doğrulamasını tracker yapacak)."""
        pos = _pos(Side.LONG, entry=100, stop=98, tp=104)
        assert evaluate(pos, 97.5, approach_threshold_pct=0.5) == "approaching_sl"

    def test_approaching_tp_below_threshold(self):
        """Fiyat TP'ye %0.5 yakın → approaching_tp."""
        pos = _pos(Side.LONG, entry=100, stop=98, tp=104)
        # TP=104, %0.5 = 103.48
        assert evaluate(pos, 103.5, approach_threshold_pct=0.5) == "approaching_tp"

    def test_tp_breached_returns_none_not_spam(self):
        """TP geçildi — yakınlık uyarısı yok (kapanış tracker'da)."""
        pos = _pos(Side.LONG, entry=100, stop=98, tp=104)
        assert evaluate(pos, 104.5, approach_threshold_pct=0.5) is None

    def test_sl_takes_precedence_over_tp(self):
        """SL ve TP eşik içindeyse SL önceliklidir (daha kritik)."""
        # Bu pozisyonda hem TP hem SL eşiğinde olmak için entry yakınlığı dar olmalı.
        pos = _pos(Side.LONG, entry=100, stop=99.5, tp=100.5)
        # 99.6 → SL'ye %0.1 yakın, TP'ye %0.9 uzak.
        assert evaluate(pos, 99.6, approach_threshold_pct=1.0) == "approaching_sl"


# ─────────────────────────────────────────────────────────────────────────────
# evaluate — SHORT
# ─────────────────────────────────────────────────────────────────────────────
class TestEvaluateShort:
    """SHORT: stop entry'nin üstünde, TP altında."""

    def test_safe_zone_no_alert(self):
        pos = _pos(Side.SHORT, entry=100, stop=102, tp=96)
        assert evaluate(pos, 100.0, approach_threshold_pct=0.5) is None

    def test_approaching_sl_above_threshold(self):
        pos = _pos(Side.SHORT, entry=100, stop=102, tp=96)
        # Stop 102, %0.5 = 101.49 → 101.6 eşikte
        assert evaluate(pos, 101.6, approach_threshold_pct=0.5) == "approaching_sl"

    def test_stop_breached_above(self):
        pos = _pos(Side.SHORT, entry=100, stop=102, tp=96)
        assert evaluate(pos, 103.0, approach_threshold_pct=0.5) == "approaching_sl"

    def test_approaching_tp_below_threshold(self):
        pos = _pos(Side.SHORT, entry=100, stop=102, tp=96)
        # TP 96, %0.5 = 96.48 — 96.3 eşikte
        assert evaluate(pos, 96.3, approach_threshold_pct=0.5) == "approaching_tp"

    def test_tp_breached_below_returns_none_not_spam(self):
        """SHORT TP'nin altında (hedef geçildi) — yakınlık uyarısı yok."""
        pos = _pos(Side.SHORT, entry=100, stop=102, tp=96)
        assert evaluate(pos, 95.0, approach_threshold_pct=0.5) is None

    def test_short_tp_far_below_no_alert(self):
        """XRP benzeri: fiyat TP'nin çok altında ama %0.5 dışında → None."""
        pos = TrackedPosition(
            id=1,
            symbol="XRPUSDT",
            side=Side.SHORT,
            entry_price=1.12,
            stop_price=1.152,
            tp_price=1.12556,
        )
        assert evaluate(pos, 1.1092, approach_threshold_pct=0.5) is None


# ─────────────────────────────────────────────────────────────────────────────
# Edge: stop veya TP None ise hata vermesin
# ─────────────────────────────────────────────────────────────────────────────
class TestEvaluateMissingTargets:
    def test_no_stop_only_tp_evaluated(self):
        pos = TrackedPosition(id=1, symbol="X", side=Side.LONG,
                              entry_price=100, stop_price=None, tp_price=104)
        # Sadece TP eşiği değerlendirilir.
        assert evaluate(pos, 103.5, approach_threshold_pct=0.5) == "approaching_tp"
        assert evaluate(pos, 99.0, approach_threshold_pct=0.5) is None

    def test_no_tp_only_sl_evaluated(self):
        pos = TrackedPosition(id=1, symbol="X", side=Side.LONG,
                              entry_price=100, stop_price=98, tp_price=None)
        assert evaluate(pos, 98.4, approach_threshold_pct=0.5) == "approaching_sl"
        assert evaluate(pos, 102.0, approach_threshold_pct=0.5) is None

    def test_no_targets_returns_none(self):
        pos = TrackedPosition(id=1, symbol="X", side=Side.LONG,
                              entry_price=100, stop_price=None, tp_price=None)
        assert evaluate(pos, 100.5, approach_threshold_pct=0.5) is None
