#!/usr/bin/env python3
"""LINK LONG limit — tek emir, TP/SL yok."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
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
    from indicator_bot.infrastructure.config import load_settings
    from indicator_bot.infrastructure.fund.playwright_orders import (
        place_limit_via_playwright,
    )

    settings = load_settings()
    sym, side, price, qty = "LINKUSDT", "LONG", 8.548, 495.7052100600348
    print(f"LIMIT {sym} {side} @{price} qty={qty:.4f}", flush=True)
    try:
        oid = place_limit_via_playwright(
            settings,
            symbol=sym,
            side=side,
            price=price,
            qty=qty,
            stop=None,
            tp=None,
        )
        print(f"OK order_id={oid}", flush=True)
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"HATA: {exc}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
