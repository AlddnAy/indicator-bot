"""
binance/risk_sizing.py testleri — saf matematik fonksiyonları.

Test edilenler:
    - resolve_stop_price (mutlak + yüzde, LONG/SHORT)
    - validate_stop_vs_entry (yön/mantık doğrulaması)
    - take_profit_price (R çarpanı + yön)
    - stop_limit_price (OCO için offset)
"""

from __future__ import annotations

import math

import pytest

from indicator_bot.domain.signal import (
    TradeSide,
    parse_signal_from_webhook_dict,
)
from indicator_bot.infrastructure.binance.risk_sizing import (
    resolve_stop_price,
    resolve_take_profit_price,
    stop_limit_price,
    take_profit_price,
    validate_stop_vs_entry,
)


def _signal(**overrides):
    """Helper: minimum geçerli Signal üretir (overrides ile alanları değiştir)."""
    base = {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1.0}
    base.update(overrides)
    return parse_signal_from_webhook_dict(base)


# ─────────────────────────────────────────────────────────────────────────────
# resolve_stop_price
# ─────────────────────────────────────────────────────────────────────────────
class TestResolveStopPrice:
    def test_absolute_stop_loss_returned_directly(self):
        """signal.stop_loss varsa entry ne olursa olsun aynı değer döner."""
        sig = _signal(stop_loss=60000)
        assert resolve_stop_price(entry=70000, side=TradeSide.LONG, signal=sig) == 60000.0

    def test_long_percent_below_entry(self):
        """LONG: stop_yuzde 1.5 → stop = entry × (1 − 0.015)."""
        sig = _signal(stop_yuzde=1.5)
        stop = resolve_stop_price(entry=100.0, side=TradeSide.LONG, signal=sig)
        assert math.isclose(stop, 98.5)

    def test_short_percent_above_entry(self):
        """SHORT: stop_yuzde 1.5 → stop = entry × (1 + 0.015)."""
        sig = _signal(islem="SHORT", stop_yuzde=1.5)
        stop = resolve_stop_price(entry=100.0, side=TradeSide.SHORT, signal=sig)
        assert math.isclose(stop, 101.5)

    def test_no_stop_returns_none(self):
        """Hem stop_loss hem stop_yuzde yoksa None — uses_risk_sizing() False olur zaten."""
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01}
        )
        assert resolve_stop_price(entry=100, side=TradeSide.LONG, signal=sig) is None

    def test_absolute_wins_over_percent(self):
        """signal parse aşamasında stop_yuzde silindiği için zaten stop_loss kazanır."""
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_loss": 60000, "stop_yuzde": 1}
        )
        assert sig.stop_yuzde is None
        assert resolve_stop_price(entry=70000, side=TradeSide.LONG, signal=sig) == 60000.0


# ─────────────────────────────────────────────────────────────────────────────
# validate_stop_vs_entry
# ─────────────────────────────────────────────────────────────────────────────
class TestValidateStopVsEntry:
    def test_long_stop_below_entry_ok(self):
        assert validate_stop_vs_entry(entry=100, stop=98, side=TradeSide.LONG) is None

    def test_long_stop_at_entry_rejected(self):
        msg = validate_stop_vs_entry(entry=100, stop=100, side=TradeSide.LONG)
        assert msg is not None and "altında" in msg

    def test_long_stop_above_entry_rejected(self):
        msg = validate_stop_vs_entry(entry=100, stop=101, side=TradeSide.LONG)
        assert msg is not None

    def test_short_stop_above_entry_ok(self):
        assert validate_stop_vs_entry(entry=100, stop=102, side=TradeSide.SHORT) is None

    def test_short_stop_at_entry_rejected(self):
        msg = validate_stop_vs_entry(entry=100, stop=100, side=TradeSide.SHORT)
        assert msg is not None and "üstünde" in msg

    def test_zero_entry_rejected(self):
        msg = validate_stop_vs_entry(entry=0, stop=98, side=TradeSide.LONG)
        assert msg is not None and "Geçersiz" in msg

    def test_negative_stop_rejected(self):
        msg = validate_stop_vs_entry(entry=100, stop=-1, side=TradeSide.LONG)
        assert msg is not None


# ─────────────────────────────────────────────────────────────────────────────
# take_profit_price
# ─────────────────────────────────────────────────────────────────────────────
class TestTakeProfitPrice:
    def test_long_tp_above_entry(self):
        """LONG: entry=100, stop=98, tp_r=2 → 1R=2 → TP=100+2*2=104."""
        tp = take_profit_price(entry=100, stop=98, side=TradeSide.LONG, tp_r=2)
        assert math.isclose(tp, 104.0)

    def test_short_tp_below_entry(self):
        """SHORT: entry=100, stop=102, tp_r=2 → 1R=2 → TP=100-2*2=96."""
        tp = take_profit_price(entry=100, stop=102, side=TradeSide.SHORT, tp_r=2)
        assert math.isclose(tp, 96.0)

    def test_tp_r_zero_returns_entry(self):
        """tp_r=0: TP = entry (executor zaten 0'ı koruma istemiyor olarak okur)."""
        tp = take_profit_price(entry=100, stop=98, side=TradeSide.LONG, tp_r=0)
        assert tp == 100.0

    def test_tp_r_fractional(self):
        """tp_r=1.5 → kısmen R."""
        tp = take_profit_price(entry=100, stop=98, side=TradeSide.LONG, tp_r=1.5)
        assert math.isclose(tp, 103.0)


# ─────────────────────────────────────────────────────────────────────────────
# stop_limit_price (OCO sonrası dolum garantisi)
# ─────────────────────────────────────────────────────────────────────────────
class TestStopLimitPrice:
    def test_long_exit_stop_limit_below_trigger(self):
        """LONG → çıkış SELL → stopLimit < stopPrice."""
        sl = stop_limit_price(stop_price=100, entry_side=TradeSide.LONG, offset_pct=0.5)
        assert math.isclose(sl, 99.5)

    def test_short_exit_stop_limit_above_trigger(self):
        """SHORT → çıkış BUY → stopLimit > stopPrice."""
        sl = stop_limit_price(stop_price=100, entry_side=TradeSide.SHORT, offset_pct=0.5)
        assert math.isclose(sl, 100.5)

    def test_zero_offset_returns_trigger(self):
        """offset=0: stopLimit = stopPrice — yine de fonksiyon çalışmalı."""
        sl = stop_limit_price(stop_price=100, entry_side=TradeSide.LONG, offset_pct=0)
        assert sl == 100.0

    def test_negative_offset_clamped_to_zero(self):
        """Negatif offset → 0'a kırpılır; kazara yanlış geçmesin."""
        sl = stop_limit_price(stop_price=100, entry_side=TradeSide.LONG, offset_pct=-1)
        assert sl == 100.0

    def test_large_offset(self):
        """offset=5% → LONG'da %5 aşağı."""
        sl = stop_limit_price(stop_price=100, entry_side=TradeSide.LONG, offset_pct=5)
        assert math.isclose(sl, 95.0)


# ─────────────────────────────────────────────────────────────────────────────
# resolve_take_profit_price — mutlak TP (indikatör hedefi) vs tp_r
# ─────────────────────────────────────────────────────────────────────────────
class TestResolveTakeProfit:
    def test_absolute_tp_long_used_directly(self):
        """take_profit verilince tp_r yok sayılır; tam o fiyat döner (LONG)."""
        sig = _signal(stop_yuzde=None, stop_loss=99, take_profit=105, tp_r=2)
        tp = resolve_take_profit_price(100, 99, TradeSide.LONG, sig)
        assert tp == 105.0

    def test_absolute_tp_short_used_directly(self):
        sig = parse_signal_from_webhook_dict(
            {"islem": "SHORT", "sembol": "BTCUSDT", "stop_loss": 101,
             "take_profit": 95, "tp_r": 2}
        )
        tp = resolve_take_profit_price(100, 101, TradeSide.SHORT, sig)
        assert tp == 95.0

    def test_absolute_tp_wrong_side_long_rejected(self):
        """LONG'da TP girişin ALTINDA verilirse mantıksız → None (TP kurulmaz)."""
        sig = _signal(stop_yuzde=None, stop_loss=99, take_profit=98)
        tp = resolve_take_profit_price(100, 99, TradeSide.LONG, sig)
        assert tp is None

    def test_falls_back_to_tp_r_when_no_absolute(self):
        """take_profit yoksa tp_r ile hesaplanır."""
        sig = _signal(stop_yuzde=None, stop_loss=99, tp_r=2)
        tp = resolve_take_profit_price(100, 99, TradeSide.LONG, sig)
        assert tp == 102.0   # 100 + 2*(100-99)

    def test_tp_r_zero_no_absolute_returns_none(self):
        """tp_r=0 ve take_profit yok → TP istenmedi → None."""
        sig = _signal(stop_yuzde=None, stop_loss=99, tp_r=0)
        tp = resolve_take_profit_price(100, 99, TradeSide.LONG, sig)
        assert tp is None


# ─────────────────────────────────────────────────────────────────────────────
# parse: take_profit alanı
# ─────────────────────────────────────────────────────────────────────────────
class TestParseTakeProfit:
    def test_take_profit_parsed(self):
        sig = _signal(stop_loss=99, take_profit=105)
        assert sig.take_profit == 105.0

    def test_take_profit_absent_is_none(self):
        sig = _signal(stop_loss=99)
        assert sig.take_profit is None

    def test_take_profit_must_be_positive(self):
        with pytest.raises(Exception):
            _signal(stop_loss=99, take_profit=-5)
