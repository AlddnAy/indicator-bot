"""
Futures REST için ortak HTTP istemcisi — imzalı (signed) ve açık (public) çağrılar.

Neden tek modül? executor / account / order_query / exchange_info hepsi aynı
imza + header + hata yakalama mantığını kullanıyor; burada bir kez yazılır.

Tüm fonksiyonlar (status_code, parsed_json) döndürür ve ASLA exception fırlatmaz:
    - Ağ / parse hatası      → (0, {"msg": "..."})
    - Binance 4xx/5xx hatası → (kod, {"code": -xxxx, "msg": "..."})
    - Başarılı               → (200, {...} veya [...])
Çağıran kod status'a ve "msg"/"code" alanlarına bakarak karar verir.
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


def _base(settings: Settings) -> str:
    """Futures REST kök adresi (sondaki / temizlenmiş)."""
    return settings.futures_base_url.rstrip("/")


def signed_request(
    settings: Settings,
    method: str,
    path: str,
    params: dict | None = None,
    *,
    timeout: int = 15,
) -> tuple[int, object]:
    """
    İmzalı istek (timestamp + recvWindow + HMAC-SHA256 imza + X-MBX-APIKEY).

    GET'te parametreler query string'e, POST/DELETE'te gövdeye (form-urlencoded) gider.
    """
    if not settings.binance_api_key or not settings.binance_api_secret:
        return 0, {"msg": "Futures API key/secret eksik (BINANCE_API_KEY/SECRET)."}

    p: dict = dict(params or {})
    p["timestamp"] = str(int(time.time() * 1000))
    p.setdefault("recvWindow", str(settings.binance_recv_window_ms))

    query = urllib.parse.urlencode(p)
    signature = hmac.new(
        settings.binance_api_secret.encode("utf-8"),
        query.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    qs = f"{query}&signature={signature}"

    base = _base(settings)
    headers = {
        "X-MBX-APIKEY": settings.binance_api_key,
        "Content-Type": "application/x-www-form-urlencoded",
    }
    if method.upper() == "GET":
        url = f"{base}{path}?{qs}"
        data = None
    else:
        url = f"{base}{path}"
        data = qs.encode("utf-8")

    req = urllib.request.Request(url, data=data, method=method.upper(), headers=headers)
    return _send(req, timeout)


def public_get(
    settings: Settings,
    path: str,
    params: dict | None = None,
    *,
    timeout: int = 10,
) -> tuple[int, object]:
    """İmzasız GET (fiyat, exchangeInfo gibi public uçlar — anahtar gerekmez)."""
    base = _base(settings)
    q = urllib.parse.urlencode(params or {})
    url = f"{base}{path}?{q}" if q else f"{base}{path}"
    req = urllib.request.Request(url, method="GET")
    return _send(req, timeout)


def _send(req: urllib.request.Request, timeout: int) -> tuple[int, object]:
    """Ortak gönderim + hata yakalama. (status, parsed) döner; exception fırlatmaz."""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, _safe_json(body)
    except urllib.error.HTTPError as exc:
        # Binance hata gövdesi genelde {"code":-xxxx,"msg":"..."} JSON'u.
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""
        parsed = _safe_json(body)
        if isinstance(parsed, dict):
            return exc.code, parsed
        return exc.code, {"msg": body or exc.reason}
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        logger.warning("Futures istek hatası %s: %s", req.full_url.split("?")[0], exc)
        return 0, {"msg": str(exc)}


def _safe_json(text: str) -> object:
    """Metni JSON'a çevir; başarısızsa ham metni 'msg' altında sözlükle."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"msg": text}
