#!/usr/bin/env python3
"""DOGE LONG + XRP SHORT Fund LIMIT (0.5R risk, 1R TP). Panel balance 10k."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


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
    # Playwright: Cursor sandbox degil, lokal browser
    os.environ.setdefault(
        "PLAYWRIGHT_BROWSERS_PATH",
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"),
    )

    balance = 10_000.0
    fund_risk_r = 0.5
    risk_quote = balance * (fund_risk_r / 100.0)

    # Binance OPEN mirror (LINK yok)
    orders = [
        {
            "symbol": "DOGEUSDT",
            "side": "LONG",
            "entry": 0.0744,
            "stop": 0.0736,
        },
        {
            "symbol": "XRPUSDT",
            "side": "SHORT",
            "entry": 1.1093,
            "stop": 1.1224,
        },
    ]

    from indicator_bot.infrastructure.config import load_settings
    from indicator_bot.infrastructure.fund.playwright_orders import (
        cancel_limits_via_playwright,
        place_limit_via_playwright,
    )

    settings = load_settings()
    print("=== Fund LIMIT mirror (0.5R / 1R) ===")
    print(f"risk_$={risk_quote:g}  balance={balance:g}")

    for o in orders:
        dist = abs(o["entry"] - o["stop"])
        qty = risk_quote / dist
        if o["side"] == "LONG":
            tp = o["entry"] + dist
        else:
            tp = o["entry"] - dist
        o["qty"] = qty
        o["tp"] = tp
        print(
            f"  {o['symbol']} {o['side']} LIMIT @{o['entry']} "
            f"qty={qty:.4f} stop={o['stop']} tp={tp:g}"
        )

    for o in orders:
        print(f"\nIptal acik limit: {o['symbol']}...")
        try:
            n = cancel_limits_via_playwright(settings, symbol=o["symbol"])
            print(f"  iptal ~{n}")
        except Exception as exc:  # noqa: BLE001
            print(f"  iptal atlandi: {exc}")

        print(f"LIMIT {o['side']} {o['symbol']}...")
        oid = place_limit_via_playwright(
            settings,
            symbol=o["symbol"],
            side=o["side"],
            price=float(o["entry"]),
            qty=float(o["qty"]),
        )
        print(f"  OK order_id={oid}  (SL≈{o['stop']} TP≈{o['tp']:g})")

    print("\nBitti. Worker ile dinlemeye devam.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
