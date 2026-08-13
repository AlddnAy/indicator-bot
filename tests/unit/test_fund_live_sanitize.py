"""Fund canlı sync doğrulama — saçma PnL / notional filtreleri."""

from indicator_bot.infrastructure.fund.open_sync import (
    is_plausible_fund_pnl,
    sanitize_fund_live_qty,
    valid_fund_entry_price,
)


def test_rejects_wallet_as_size_usd():
    """Cüzdan bakiyesi (10k) size sanılırsa qty reddedilir."""
    entry, qty = sanitize_fund_live_qty(
        "HYPEUSDT",
        entry=55.0,
        qty=None,
        size_usd=10_000.0,
        max_notional_usdt=5_000.0,
    )
    assert entry == 55.0
    assert qty is None


def test_accepts_reasonable_notional():
    entry, qty = sanitize_fund_live_qty(
        "HYPEUSDT",
        entry=55.0,
        qty=None,
        size_usd=500.0,
        max_notional_usdt=10_000.0,
    )
    assert entry == 55.0
    assert qty is not None
    assert abs(entry * qty - 500.0) < 0.01


def test_rejects_absurd_entry_altcoin():
    assert valid_fund_entry_price("HYPEUSDT", 605.0) is False
    assert valid_fund_entry_price("HYPEUSDT", 55.0) is True
    assert valid_fund_entry_price("ADAUSDT", 0.72) is True


def test_plausible_pnl_caps():
    assert is_plausible_fund_pnl(500.0, 2.0, max_notional_usdt=10_000.0) is True
    assert is_plausible_fund_pnl(27_794.0, 2566.0, max_notional_usdt=10_000.0) is False
    assert is_plausible_fund_pnl(100.0, 83.0, max_notional_usdt=10_000.0) is False
