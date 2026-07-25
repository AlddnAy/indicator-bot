#!/usr/bin/env python3
"""Manuel XRP SHORT limit — TV Educational Simulation seviyeleri."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ENTRY = 1.0978
STOP = 1.1108
TP = 1.0849
SIDE = "SHORT"
SYMBOL = "XRPUSDT"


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
    from indicator_bot.infrastructure.runtime_config import RuntimeConfig

    settings = load_settings()
    rc = RuntimeConfig(str(ROOT / "data" / "runtime_config.json"))
    cfg = rc.get()
    bal = float(cfg.get("fund_paper_balance_usdt") or 10_000)
    risk_r = float(cfg.get("fund_risk_r") or 0.5)
    risk_usd = bal * (risk_r / 100.0)
    qty = risk_usd / abs(ENTRY - STOP)
    print(
        f"XRP {SIDE} LIMIT @{ENTRY} qty={qty:.4f} "
        f"SL={STOP} TP={TP} risk=${risk_usd:.2f} ({risk_r}R)",
        flush=True,
    )
    try:
        oid = place_limit_via_playwright(
            settings,
            symbol=SYMBOL,
            side=SIDE,
            price=ENTRY,
            qty=qty,
            stop=STOP,
            tp=TP,
            wait_fill_seconds=90.0,
        )
        print(f"OK order_id={oid}", flush=True)
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"SONUC/HATA: {exc}", flush=True)
        print(
            "Limit Breakout'ta kalmis olabilir (Açık emirler). "
            "Fill olursa + Ekle ile %1.2 veya SL/TP fiyatlarini koy.",
            flush=True,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
