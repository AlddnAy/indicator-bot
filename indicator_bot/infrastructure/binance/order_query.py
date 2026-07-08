"""
Binance emir durumu sorgusu — GET /api/v3/order (imzalı).

Pozisyon tracker (Faz C) bunu kullanır: açılışta kaydedilen TP/SL emir id'lerinin
güncel durumunu (NEW / FILLED / CANCELED / EXPIRED ...) sorgular. Bir leg FILLED
görünüyorsa pozisyon kapanmıştır → tracker repo.close() çağırır.

Neden ayrı modül (executor içine koymak yerine)?
    - Tracker, executor'a değil bu küçük SAF fonksiyona bağlanır → test'te
      kolayca sahte (fake) fonksiyonla değiştirilebilir.
    - HTTP + imza mantığı izole; tek sorumluluk, kolay okunur.
"""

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


def query_order(
    settings: Settings,
    symbol: str,
    order_id: int,
    *,
    timeout: int = 10,
) -> dict | None:
    """
    Tek bir emrin güncel durumunu Binance'ten çek.

    Args:
        settings: API anahtarları + base url + recv window buradan okunur.
        symbol:   Borsa sembolü (ör. "BTCUSDT").
        order_id: Sorgulanacak emrin orderId'si.

    Returns:
        Emir JSON sözlüğü (status, executedQty, cummulativeQuoteQty, price, side, type ...)
        veya anahtar yoksa / ağ-parse hatasında None.
    """
    # Anahtar yoksa sorgu yapılamaz (dry-run veya eksik yapılandırma).
    if not settings.binance_api_key or not settings.binance_api_secret:
        return None

    # İmzalı GET: tüm parametreler query string'e girer, sonuna HMAC imza eklenir.
    ts = str(int(time.time() * 1000))
    params = {
        "symbol": symbol,
        "orderId": str(order_id),
        "recvWindow": str(settings.binance_recv_window_ms),
        "timestamp": ts,
    }
    query = urllib.parse.urlencode(params)
    signature = hmac.new(
        settings.binance_api_secret.encode("utf-8"),
        query.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    url = (
        f"{settings.binance_base_url.rstrip('/')}"
        f"/api/v3/order?{query}&signature={signature}"
    )

    req = urllib.request.Request(
        url,
        method="GET",
        headers={"X-MBX-APIKEY": settings.binance_api_key},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # Binance 4xx ile gövdesinde "msg" döner — logla ama akışı kırma.
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        logger.warning(
            "Order sorgusu HTTP %s symbol=%s orderId=%s: %s",
            exc.code, symbol, order_id, body or exc.reason,
        )
        return None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        # Ağ / parse hatası → None; tracker bir sonraki turda tekrar dener.
        logger.warning(
            "Order sorgusu başarısız symbol=%s orderId=%s err=%s",
            symbol, order_id, exc,
        )
        return None

    if not isinstance(data, dict):
        return None
    return data
