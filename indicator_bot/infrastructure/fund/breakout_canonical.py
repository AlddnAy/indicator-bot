"""
Breakout fon doğrulanmış işlem kaynağı (JSON) ve dönem istatistikleri.

Tek kaynak: data/fund_breakout_trades.json
  - baseline: Tem 20–25 kullanıcı listesi (donmuş)
  - screenshot_20260808: 4–8 Ağu Breakout kapalı pozisyon ekran görüntüsü
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_TZ_TR = timezone(timedelta(hours=3))
_DEFAULT_PERIODS = (1, 3, 7, 15, 30)


def canonical_json_path() -> Path:
    """Repo kökünde data/fund_breakout_trades.json."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "data" / "fund_breakout_trades.json"
        if candidate.is_file():
            return candidate
    return Path("data/fund_breakout_trades.json")


def _parse_dt(value: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _sym(ticker: str) -> str:
    t = str(ticker or "").upper().replace(".P", "")
    return t if t.endswith("USDT") else f"{t}USDT"


def close_reason(net_pnl: float) -> str:
    if net_pnl > 0.5:
        return "TP"
    if net_pnl < -0.5:
        return "SL"
    return "MANUAL"


def load_canonical_payload(path: Path | None = None) -> dict[str, Any]:
    p = path or canonical_json_path()
    if not p.is_file():
        raise FileNotFoundError(f"Canonical trades JSON yok: {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def load_canonical_trades(path: Path | None = None) -> list[dict[str, Any]]:
    payload = load_canonical_payload(path)
    out: list[dict[str, Any]] = []
    for block in payload.get("sources") or {}:
        src = payload["sources"][block]
        for t in src.get("trades") or []:
            row = dict(t)
            row["source"] = block
            row["source_label"] = src.get("label") or block
            row["symbol"] = _sym(row.get("ticker") or row.get("symbol") or "")
            row["closed_utc"] = _parse_dt(str(row.get("closed_tr") or ""))
            row["opened_utc"] = _parse_dt(str(row.get("opened_tr") or ""))
            row["close_reason"] = close_reason(float(row.get("net_pnl") or 0))
            out.append(row)
    out.sort(key=lambda r: (r.get("closed_utc") or datetime.min.replace(tzinfo=timezone.utc)))
    return out


def stats_for_period(
    trades: list[dict[str, Any]],
    *,
    days: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=max(1, int(days)))

    filtered = [
        t for t in trades
        if t.get("closed_utc") and t["closed_utc"] >= since
    ]

    tp = sl = other = 0
    wins = losses = 0
    net_pnl = 0.0
    by_symbol: dict[str, dict[str, Any]] = {}

    for t in filtered:
        reason = str(t.get("close_reason") or "").upper()
        pnl = float(t.get("net_pnl") or 0)
        sym = str(t.get("symbol") or "")
        net_pnl += pnl
        if reason == "TP":
            tp += 1
        elif reason == "SL":
            sl += 1
        else:
            other += 1
        if pnl > 0:
            wins += 1
        elif pnl < 0:
            losses += 1

        g = by_symbol.setdefault(sym, {"symbol": sym, "total": 0, "tp": 0, "sl": 0, "pnl": 0.0})
        g["total"] += 1
        if reason == "TP":
            g["tp"] += 1
        elif reason == "SL":
            g["sl"] += 1
        g["pnl"] = round(g["pnl"] + pnl, 2)

    decided = tp + sl
    win_rate = round((tp / decided) * 100.0, 1) if decided else 0.0
    profit_rate = round((wins / (wins + losses)) * 100.0, 1) if (wins + losses) else 0.0

    sym_rows = sorted(by_symbol.values(), key=lambda x: (-x["total"], x["symbol"]))
    for row in sym_rows:
        d = row["tp"] + row["sl"]
        row["win_rate"] = round((row["tp"] / d) * 100.0, 1) if d else 0.0
        row["pnl"] = round(row["pnl"], 2)

    return {
        "days": days,
        "since": since.isoformat(),
        "total": len(filtered),
        "tp": tp,
        "sl": sl,
        "other": other,
        "decided": decided,
        "wins": wins,
        "losses": losses,
        "win_rate": win_rate,
        "profit_rate": profit_rate,
        "net_pnl": round(net_pnl, 2),
        "by_symbol": sym_rows,
    }


def breakout_stats_summary(
    *,
    periods: tuple[int, ...] = _DEFAULT_PERIODS,
    path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    payload = load_canonical_payload(path)
    trades = load_canonical_trades(path)
    baseline_n = sum(
        1 for t in trades if t.get("source") == "baseline"
    )
    screenshot_n = sum(
        1 for t in trades if t.get("source") == "screenshot_20260808"
    )
    period_map = {
        str(d): stats_for_period(trades, days=d, now=now)
        for d in periods
    }
    return {
        "source": "canonical_json",
        "json_path": str(path or canonical_json_path()),
        "version": payload.get("version"),
        "updated_at": payload.get("updated_at"),
        "trade_count": len(trades),
        "baseline_count": baseline_n,
        "screenshot_count": screenshot_n,
        "periods": period_map,
        "period_keys": [str(d) for d in periods],
    }
