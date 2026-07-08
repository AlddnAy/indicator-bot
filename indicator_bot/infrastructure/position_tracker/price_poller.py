"""
Binance toplu fiyat çekici — birden fazla sembolün anlık fiyatını tek HTTP çağrıyla alır.

Endpoint: GET /api/v3/ticker/price?symbols=["BTCUSDT","ETHUSDT"]
Yanıt: [{"symbol":"BTCUSDT","price":"67000.00"}, ...]

Tek tek çağırmak yerine batch kullanmak rate-limit dostu (Binance ağırlığı=2 vs N×1).
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Iterable

logger = logging.getLogger(__name__)


def fetch_batch_prices(
    base_url: str,
    symbols: Iterable[str],
    path: str = "/api/v3/ticker/price",
) -> dict[str, float]:
    """
    Birden fazla sembolün anlık fiyatını döner: {"BTCUSDT": 67000.0, ...}

    Boş liste verilirse boş dict döner (HTTP çağrısı yok).
    Hata olursa boş dict döner + warning log (üst katman silently fail eder).

    path: spot için /api/v3/ticker/price (varsayılan), futures için
          /fapi/v1/ticker/price geçilir (app_factory karar verir).
    """
    syms = list({s.strip().upper() for s in symbols if s and s.strip()})
    if not syms:
        return {}

    # Binance: symbols parametresi JSON dizisi. ÖNEMLİ: boşluksuz olmalı
    # (json.dumps varsayılanı ', ' boşluk koyar → Binance "Illegal characters"
    # ile reddeder). separators ile boşluğu kaldırıyoruz: ["BTCUSDT","ETHUSDT"]
    symbols_param = json.dumps(syms, separators=(",", ":"))
    q = urllib.parse.urlencode({"symbols": symbols_param})
    url = f"{base_url.rstrip('/')}{path}?{q}"

    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # Sıklıkla 400 (geçersiz sembol) — sembollerden biri yanlışsa Binance hepsini reddeder.
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            pass
        logger.warning("Toplu fiyat HTTP %s: %s", exc.code, body or exc.reason)
        return {}
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        logger.warning("Toplu fiyat ağ/parse hata: %s", exc)
        return {}

    # Yanıt liste değilse beklenmedik şekil.
    if not isinstance(data, list):
        logger.warning("Toplu fiyat beklenmedik yanıt: %r", data)
        return {}

    # İstenen sembolleri client-side filtrele. Futures /fapi/v1/ticker/price
    # 'symbols' parametresini YOK SAYIP tüm sembolleri (yüzlerce) döndürür;
    # sadece ihtiyacımız olanları alırız.
    wanted = set(syms)
    out: dict[str, float] = {}
    for row in data:
        if not isinstance(row, dict):
            continue
        sym = str(row.get("symbol", "")).strip().upper()
        if sym not in wanted:
            continue
        try:
            px = float(row.get("price", 0))
        except (TypeError, ValueError):
            continue
        if sym and px > 0:
            out[sym] = px
    return out
