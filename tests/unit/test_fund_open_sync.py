"""open_sync unit tests."""

from indicator_bot.infrastructure.fund.open_sync import (
    compute_fund_pnl,
    infer_fund_close_reason,
)


def test_infer_sl_short_loss():
    # LINK SHORT entry 8.447, stop ~8.543, closed 8.551
    assert infer_fund_close_reason("SHORT", 8.447, 8.543, 8.351, 8.551) == "SL"


def test_infer_tp_short_profit():
    assert infer_fund_close_reason("SHORT", 8.447, 8.543, 8.351, 8.351) == "TP"


def test_compute_pnl_short():
    q, r = compute_fund_pnl("SHORT", 8.447, 8.543, 523.0, 8.551)
    assert q is not None and q < 0
