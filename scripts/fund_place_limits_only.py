#!/usr/bin/env python3
"""Breakout'a sadece LIMIT (TP/SL yok, fill bekleme yok)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ORDERS = [
    {
        "symbol": "LINKUSDT",
        "side": "LONG",
        "price": 8.548,
        "qty": 495.7052100600348,
    },
    {
        "symbol": "XRPUSDT",
        "side": "LONG",
        "price": 1.1122209956747973,
        "qty": 3809.75377381939,
    },
]


def _load_dotenv() -> None:
    p = ROOT / ".env"
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main() -> int:
    _load_dotenv()
    from indicator_bot.infrastructure.config import load_settings
    from indicator_bot.infrastructure.fund.playwright_orders import (
        place_limit_via_playwright,
    )

    settings = load_settings()
    ok_n = 0
    for o in ORDERS:
        sym = o["symbol"]
        print(
            f"LIMIT {sym} {o['side']} @{o['price']} qty={o['qty']:.4f}",
            flush=True,
        )
        try:
            oid = place_limit_via_playwright(
                settings,
                symbol=sym,
                side=o["side"],
                price=float(o["price"]),
                qty=float(o["qty"]),
                stop=None,
                tp=None,
            )
            print(f"  OK order_id={oid}", flush=True)
            ok_n += 1
        except Exception as exc:  # noqa: BLE001
            print(f"  HATA: {exc}", flush=True)
    print(f"Bitti: {ok_n}/{len(ORDERS)} limit gonderildi.", flush=True)
    return 0 if ok_n == len(ORDERS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
