"""
Fund worker watchlist — limit basıldıktan sonra fill + TP/SL izleme.

PC worker limiti hızlı basar; dolum ve koruma bu kuyruk dosyasında takip edilir.
Böylece tek job 15 dk bekleyip diğer sinyallerin GTD'sini kaçırmaz.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_PATH = Path("data/fund_worker_watchlist.json")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_expires(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def load_watchlist(path: Path | str = DEFAULT_PATH) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for it in items:
        if isinstance(it, dict) and it.get("symbol"):
            out.append(dict(it))
    return out


def save_watchlist(items: list[dict[str, Any]], path: Path | str = DEFAULT_PATH) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"items": items}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    tmp.replace(p)


def add_watch_item(
    items: list[dict[str, Any]],
    *,
    client_order_id: int | str,
    symbol: str,
    side: str,
    price: float,
    qty: float,
    stop: float,
    tp: float,
    expires_at: str | None = None,
) -> list[dict[str, Any]]:
    key = str(client_order_id)
    sym_u = symbol.upper()
    side_u = side.upper()
    # Aynı sembol+yön için eski bekleyen kayıtları kaldır (çift limit önleme).
    out = [
        it for it in items
        if str(it.get("client_order_id")) != key
        and not (
            str(it.get("symbol", "")).upper() == sym_u
            and str(it.get("side", "")).upper() == side_u
            and not it.get("filled")
        )
    ]
    out.append(
        {
            "client_order_id": key,
            "symbol": symbol.upper(),
            "side": side.upper(),
            "price": float(price),
            "qty": float(qty),
            "stop": float(stop),
            "tp": float(tp),
            "expires_at": expires_at,
            "added_at": _utc_now().isoformat(),
        }
    )
    return out


def split_expired(items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    now = _utc_now()
    active: list[dict[str, Any]] = []
    expired: list[dict[str, Any]] = []
    for it in items:
        exp = _parse_expires(it.get("expires_at"))
        if exp is not None and now >= exp:
            expired.append(it)
        else:
            active.append(it)
    return active, expired


def is_expired(item: dict[str, Any], *, now: datetime | None = None) -> bool:
    """Watchlist maddesi GTD süresini geçti mi?"""
    exp = _parse_expires(item.get("expires_at"))
    if exp is None:
        return False
    ref = now or _utc_now()
    return ref >= exp


def clear_expires(item: dict[str, Any]) -> dict[str, Any]:
    """Fill sonrası GTD tavanını kaldır — pozisyon izlenmeye devam."""
    out = dict(item)
    out["expires_at"] = None
    return out
