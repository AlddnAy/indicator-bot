"""Fund qty cap."""

from indicator_bot.infrastructure.fund.sizing import cap_fund_qty, round_fund_qty


def test_cap_fund_qty_ada():
    # 10k balance, 2% cap = 200 USD max notional
    qty_raw = 26135.0
    entry = 0.162127
    capped = cap_fund_qty(qty_raw, entry, balance_usdt=10_000, max_notional_usdt=200)
    assert capped * entry <= 200.01
    assert capped < 1500
    rounded = round_fund_qty(capped, entry)
    assert rounded <= 1234.0
