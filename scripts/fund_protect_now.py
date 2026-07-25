#!/usr/bin/env python3
"""Acil: Breakout'taki acik HYPE LONG + DOGE SHORT icin TP/SL koy."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TARGETS = [
    ("HYPEUSDT", "LONG", 60.23891855056365, 61.67753267502562),
    ("DOGEUSDT", "SHORT", 0.0732841939522591, 0.07157485714926129),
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
        set_position_tpsl_via_playwright,
    )

    settings = load_settings()
    for symbol, side, stop, tp in TARGETS:
        print(f"koruma: {symbol} {side} SL={stop} TP={tp}", flush=True)
        try:
            out = set_position_tpsl_via_playwright(
                settings, symbol=symbol, side=side, stop=stop, tp=tp
            )
            print(f"  sonuc: {out}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"  HATA: {exc}", flush=True)
    print("Bitti.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
