#!/usr/bin/env python3
"""
Binance'teki açık DOGE LONG'u Fund matematiğiyle Breakout'ta MARKET dene.

  risk_$ = fund_balance × (fund_risk_r / 100)   # 0.5 → %0.5
  qty    = risk_$ / |entry − stop|
  TP     = entry + 1R

Kullanım (worker kısa süreliğine durdurulabilir):
  python scripts/fund_market_mirror_doge.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_dotenv() -> None:
    env_path = ROOT / ".env"
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main() -> int:
    import argparse

    _load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Onay sormadan MARKET LONG bas",
    )
    args = parser.parse_args()

    # Binance OPEN DOGE LONG (panel) — aynı seviye
    entry = 0.0744
    stop = 0.0736
    fund_risk_r = 0.5
    balance = 10_000.0

    r_dist = abs(entry - stop)
    risk_quote = balance * (fund_risk_r / 100.0)
    qty = risk_quote / r_dist
    tp = entry + r_dist  # LONG 1R

    print("=== Fund MARKET mirror DOGE LONG ===")
    print(f"balance={balance:g}  fund_risk_r={fund_risk_r} -> risk_${risk_quote:g}")
    print(f"entry={entry}  stop={stop}  tp(1R)={tp:g}")
    print(f"qty={qty:.4f} DOGE")
    print()
    print("NOT: Breakout UI'da SL/TP otomatik kurulmayabilir — emir sonrası kontrol et.")
    print("Worker açıksa Chromium çakışmasın diye idle kalsın / kısa durdur.")
    if not args.yes:
        ans = input("Breakout MARKET LONG basılsın mı? [y/N] ").strip().lower()
        if ans not in ("y", "yes", "e", "evet"):
            print("İptal.")
            return 0

    from indicator_bot.infrastructure.config import load_settings
    from indicator_bot.infrastructure.fund.playwright_orders import (
        cancel_limits_via_playwright,
        place_market_via_playwright,
    )

    settings = load_settings()
    print("Eski DOGE açık limit varsa iptal…")
    try:
        n = cancel_limits_via_playwright(settings, symbol="DOGEUSDT")
        print(f"  iptal ~{n}")
    except Exception as exc:  # noqa: BLE001
        print(f"  iptal atlandı: {exc}")

    print("MARKET LONG gönderiliyor…")
    oid = place_market_via_playwright(
        settings,
        symbol="DOGEUSDT",
        side="LONG",
        qty=qty,
    )
    print(f"✓ MARKET OK order_id={oid}")
    print(f"  Elle SL≈{stop}  TP≈{tp:g}  (risk ~${risk_quote:g} / 1R)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
