#!/usr/bin/env python3
"""Açık Fund pozisyonlarına Breakout TP/SL ekle (DOGE LONG + XRP SHORT)."""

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
    os.environ.setdefault(
        "PLAYWRIGHT_BROWSERS_PATH",
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"),
    )

    jobs = [
        # DOGE LONG
        {"symbol": "DOGEUSDT", "stop": 0.0736, "tp": 0.0752},
        # XRP SHORT
        {"symbol": "XRPUSDT", "stop": 1.1224, "tp": 1.0962},
    ]

    from indicator_bot.infrastructure.config import load_settings
    from indicator_bot.infrastructure.fund.playwright_orders import (
        set_position_tpsl_via_playwright,
    )

    settings = load_settings()
    print("=== Breakout TP/SL ekle ===")
    for j in jobs:
        print(f"\n{j['symbol']} SL={j['stop']} TP={j['tp']} ...")
        try:
            r = set_position_tpsl_via_playwright(
                settings,
                symbol=j["symbol"],
                stop=j["stop"],
                tp=j["tp"],
            )
            print(" ", r)
        except Exception as exc:  # noqa: BLE001
            print(f"  HATA: {exc}")
            return 1
    print("\nBitti. Breakout Pozisyonlar'da TP/SL kontrol et.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
