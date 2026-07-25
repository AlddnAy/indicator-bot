#!/usr/bin/env python3
"""Fund limit job — sunucu kuyruğuna manuel ekle (PC worker işler)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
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
    parser = argparse.ArgumentParser(description="Fund limit job kuyruğa ekle")
    parser.add_argument("--symbol", default="ADAUSDT")
    parser.add_argument("--side", default="SHORT", choices=["LONG", "SHORT"])
    parser.add_argument("--price", type=float, required=True)
    parser.add_argument("--stop", type=float, required=True)
    parser.add_argument("--tp", type=float, required=True)
    parser.add_argument("--qty", type=float, help="Boşsa fund_risk_r ile hesaplanır")
    parser.add_argument("--timeframe", default="60")
    parser.add_argument(
        "--server",
        default=os.environ.get("FUND_WORKER_SERVER", "").strip(),
    )
    parser.add_argument(
        "--token",
        default=(
            os.environ.get("FUND_WORKER_TOKEN")
            or os.environ.get("WEBHOOK_TOKEN")
            or ""
        ).strip(),
    )
    args = parser.parse_args()

    if not args.server or not args.token:
        print("✗ --server / FUND_WORKER_SERVER ve --token / FUND_WORKER_TOKEN gerekli")
        return 1

    qty = args.qty
    if qty is None:
        from indicator_bot.infrastructure.runtime_config import RuntimeConfig
        from indicator_bot.infrastructure.fund.sizing import cap_fund_qty, round_fund_qty

        rc = RuntimeConfig(str(ROOT / "data" / "runtime_config.json"))
        cfg = rc.get()
        bal = float(cfg.get("fund_paper_balance_usdt") or 10_000)
        risk_r = float(cfg.get("fund_risk_r") or 0.5)
        risk_usd = bal * (risk_r / 100.0)
        qty = risk_usd / abs(float(args.price) - float(args.stop))
        max_not = float(cfg.get("fund_max_notional_usdt") or 0) or None
        qty = cap_fund_qty(qty, float(args.price), balance_usdt=bal, max_notional_usdt=max_not)
        qty = round_fund_qty(qty, float(args.price))

    from indicator_bot.infrastructure.fund.sizing import timeframe_wait_seconds

    expires = datetime.now(timezone.utc) + timedelta(
        seconds=timeframe_wait_seconds(args.timeframe)
    )
    client_oid = int(time.time() * 1000) % 1_000_000_000

    payload = {
        "symbol": args.symbol.upper().replace(".P", ""),
        "side": args.side.upper(),
        "price": float(args.price),
        "qty": float(qty),
        "stop": float(args.stop),
        "tp": float(args.tp),
        "client_order_id": client_oid,
        "timeframe": args.timeframe,
        "expires_at": expires.isoformat(),
    }

    url = args.server.rstrip("/") + "/api/fund/jobs/enqueue"
    data = json.dumps({"action": "place_limit", "payload": payload}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "X-Fund-Worker-Token": args.token,
            "Accept": "application/json",
        },
        method="POST",
    )
    print(
        f"Kuyruk: {payload['symbol']} {payload['side']} "
        f"@{payload['price']:.6f} qty={payload['qty']:.4f} "
        f"SL={payload['stop']:.6f} TP={payload['tp']:.6f}"
    )
    try:
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            out = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"✗ HTTP {exc.code}: {body}")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"✗ {exc}")
        return 1

    if not out.get("ok"):
        print(f"✗ {out}")
        return 1
    print(f"OK job #{out.get('job_id')} kuyruga alindi — worker isleyecek")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
