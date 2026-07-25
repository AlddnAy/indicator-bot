"""Fund live merge helpers."""

from indicator_bot.delivery.http.routes import (
    _merge_binance_live_into_positions,
    _merge_fund_live_into_positions,
    _pos_key,
)


def test_merge_fund_adds_missing_live_position():
    db = []
    live = {
        "updated_at": "2026-07-25T10:00:00+00:00",
        "positions": [
            {
                "symbol": "FILUSDT",
                "side": "SHORT",
                "entry": 0.7178,
                "mark": 0.715,
                "qty": 0.1,
                "pnl_quote": 0.00028,
                "pnl_pct": 0.39,
                "has_tpsl": True,
            }
        ],
    }
    out = _merge_fund_live_into_positions(db, live)
    assert len(out) == 1
    assert out[0]["symbol"] == "FILUSDT"
    assert out[0]["live_only"] is True
    assert out[0]["has_tpsl"] is True


def test_merge_fund_does_not_block_on_binance_same_symbol():
    db = [{"id": 9, "symbol": "HYPEUSDT", "side": "SHORT", "broker": "binance"}]
    live = {
        "updated_at": "2026-07-25T10:00:00+00:00",
        "positions": [
            {"symbol": "HYPEUSDT", "side": "SHORT", "entry": 57.4, "mark": 57.5, "qty": 9.7}
        ],
    }
    out = _merge_fund_live_into_positions(db, live)
    fund = [p for p in out if p.get("broker") == "fund"]
    assert len(fund) == 1
    assert fund[0]["live_only"] is True


def test_merge_fund_overlays_existing_row():
    db = [{"id": 1, "symbol": "XRPUSDT", "side": "LONG", "broker": "fund"}]
    live = {
        "positions": [
            {"symbol": "XRPUSDT", "side": "LONG", "mark": 1.12, "pnl_quote": 5.0, "pnl_pct": 1.2}
        ]
    }
    out = _merge_fund_live_into_positions(db, live)
    assert out[0]["current"] == 1.12
    assert out[0]["live_sync"] is True


def test_pos_key():
    assert _pos_key("filusdt", "short") == ("FILUSDT", "SHORT")


def test_merge_binance_adds_exchange_row():
    db = []
    ex = [{"symbol": "BTCUSDT", "side": "LONG", "entry": 100, "mark": 101, "qty": 0.01, "pnl_quote": 0.01}]
    out = _merge_binance_live_into_positions(db, ex)
    assert len(out) == 1
    assert out[0]["live_only"] is True
