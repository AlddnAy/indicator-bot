"""Breakout terminal UI algılama (ağ yok)."""

from __future__ import annotations

import re


def _text_has_order_form(body: str) -> bool:
    t = body or ""
    has_side = bool(re.search(r"\b(Buy|Sell|Uzun|Kısa|Long|Short)\b", t, re.I))
    has_limit = bool(re.search(r"\bLimit\b", t, re.I))
    has_qty = bool(re.search(r"\b(Quantity|Miktar|Amount|Size)\b", t, re.I))
    has_price = bool(re.search(r"Limit price|Limit fiyatı|Fiyat|Price", t, re.I))
    return has_side and has_limit and (has_qty or has_price)


def test_order_form_en_ui():
    body = """
    Order form
    Buy Sell Limit
    Limit price 0.7178 USD
    Quantity 0.1 FIL
    TP/SL Take profit Stop loss
    Short (sell) FIL
    """
    assert _text_has_order_form(body)


def test_order_form_rejects_positions_only():
    body = "Positions XRP Short 1 TP / 1 SL"
    assert not _text_has_order_form(body)
