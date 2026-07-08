"""Global Binance spot bakiye okuma — GET /api/v3/account."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

from indicator_bot.application.settings import Settings

logger = logging.getLogger(__name__)


def fetch_spot_balances(settings: Settings) -> list[tuple[str, float, float]] | None:
    """[(asset, free, locked), ...] veya API hatasında None."""
    if not settings.binance_api_key or not settings.binance_api_secret:
        return None

    params = {
        "recvWindow": str(settings.binance_recv_window_ms),
        "timestamp": str(int(time.time() * 1000)),
    }
    query = urllib.parse.urlencode(params)
    signature = hmac.new(
        settings.binance_api_secret.encode("utf-8"),
        query.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    full_query = f"{query}&signature={signature}"
    url = f"{settings.binance_base_url.rstrip('/')}/api/v3/account?{full_query}"
    req = urllib.request.Request(
        url=url,
        method="GET",
        headers={"X-MBX-APIKEY": settings.binance_api_key},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""
        logger.warning("Binance account HTTP %s: %s", exc.code, body[:500])
        return None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        logger.warning("Binance account hata: %s", exc)
        return None

    if not isinstance(payload, dict):
        return None
    balances = payload.get("balances")
    if not isinstance(balances, list):
        return []
    out: list[tuple[str, float, float]] = []
    for row in balances:
        if not isinstance(row, dict):
            continue
        asset = str(row.get("asset", "")).strip().upper()
        if not asset:
            continue
        try:
            free = float(row.get("free") or 0)
            locked = float(row.get("locked") or 0)
        except (TypeError, ValueError):
            continue
        out.append((asset, free, locked))
    return out


def get_spot_asset_free(settings: Settings, asset: str) -> float | None:
    """asset serbest bakiye; hesap okunamazsa None."""
    rows = fetch_spot_balances(settings)
    if rows is None:
        return None
    a_up = asset.strip().upper()
    for a, free, _ in rows:
        if a.upper() == a_up:
            return float(free)
    return 0.0
