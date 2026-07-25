#!/usr/bin/env python3
"""Mirror Binance DOGE SHORT → Fund LIMIT + TP/SL."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ENTRY = 0.0738
STOP = 0.0747
TP = 0.0730
BALANCE = 10_000.0
FUND_RISK_R = 0.5
# SHORT: biraz agresif (fill için mid civarı)
LIMIT_PX = 0.0737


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
    os.environ.setdefault(
        "PLAYWRIGHT_BROWSERS_PATH",
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"),
    )

    risk = BALANCE * (FUND_RISK_R / 100.0)
    qty = risk / abs(ENTRY - STOP)

    print("=== Fund DOGE SHORT (Binance mirror) ===")
    print(f"LIMIT @{LIMIT_PX}  qty={qty:.4f}  SL={STOP}  TP={TP}  risk_=${risk:g}")

    from indicator_bot.infrastructure.config import load_settings
    from indicator_bot.infrastructure.fund.playwright_orders import (
        place_limit_via_playwright,
    )

    settings = load_settings()
    oid = place_limit_via_playwright(
        settings,
        symbol="DOGEUSDT",
        side="SHORT",
        price=LIMIT_PX,
        qty=qty,
        stop=STOP,
        tp=TP,
        wait_fill_seconds=60.0,
    )
    print(f"OK order_id={oid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
