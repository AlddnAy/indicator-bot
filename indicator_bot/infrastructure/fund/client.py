"""
Breakout Terminal HTTP istemcisi — Kraken Futures API şeması (Faz 33.1).

Breakout, Kraken satın alımı sonrası Futures/Derivatives altyapısına taşındı.
Doküman: https://docs.kraken.com/exchange/guides/futures/rest
Destek: https://support.kraken.com/articles/206548387-where-can-i-find-documentation-for-the-api-

Kimlik:
    BREAKOUT_API_KEY    → Kraken header APIKey
                          (Breakout tarafında Terminal username olabilir — doğrulanacak)
    BREAKOUT_API_SECRET → Base64 API secret (Terminal password olabilir — doğrulanacak)
    BREAKOUT_API_BASE_URL → varsayılan https://api.breakoutprop.com

İmza (Authent):
    1) postData + nonce + endpointPath   (path = /api/v3/...  — /derivatives ÖNİKSİZ)
    2) SHA-256
    3) secret Base64-decode
    4) HMAC-SHA512(secret, sha256)
    5) Base64-encode → Authent header
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from indicator_bot.infrastructure.fund.symbols import to_breakout_symbol

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.breakoutprop.com"

# URL'de /derivatives/api/v3/... ; imzada /api/v3/... (Kraken dokümanı).
_API_PREFIX = "/derivatives/api/v3"
_SIGN_PREFIX = "/api/v3"


class BreakoutNotConfiguredError(RuntimeError):
    """API key/secret/base_url eksik."""


@dataclass(frozen=True)
class BreakoutOrderAck:
    """Emir kabul yanıtı (normalize)."""
    order_id: int | str
    status: str
    symbol: str
    side: str
    price: float | None = None
    qty: float | None = None
    raw: dict | None = None


def kraken_futures_authent(
    *,
    post_data: str,
    nonce: str,
    endpoint_path: str,
    api_secret_b64: str,
) -> str:
    """
    Kraken Futures Authent string üret.

    endpoint_path örn: /api/v3/sendorder  (derivatives öneki YOK)
    """
    # 1-2) SHA-256(postData + nonce + endpointPath)
    msg = (post_data + nonce + endpoint_path).encode("utf-8")
    digest = hashlib.sha256(msg).digest()
    # 3-4) HMAC-SHA512(base64decode(secret), sha256)
    try:
        secret = base64.b64decode(api_secret_b64)
    except Exception as exc:  # noqa: BLE001
        # Secret Base64 değilse (düz şifre denemesi) ham UTF-8 kullan.
        logger.debug("API secret Base64 değil, ham bytes kullanılacak: %s", exc)
        secret = api_secret_b64.encode("utf-8")
    mac = hmac.new(secret, digest, hashlib.sha512).digest()
    # 5) Base64
    return base64.b64encode(mac).decode("utf-8")


class BreakoutApiClient:
    """
    Breakout / Kraken Futures REST istemcisi.

    configured: key + secret + base_url
    endpoints_ready: her zaman True (path'ler Kraken Futures ile sabit)
    """

    PATH_SENDORDER = f"{_API_PREFIX}/sendorder"
    PATH_CANCELORDER = f"{_API_PREFIX}/cancelorder"
    PATH_OPENORDERS = f"{_API_PREFIX}/openorders"
    PATH_OPENPOSITIONS = f"{_API_PREFIX}/openpositions"
    PATH_ACCOUNTS = f"{_API_PREFIX}/accounts"
    PATH_INSTRUMENTS = f"{_API_PREFIX}/instruments"

    def __init__(
        self,
        *,
        api_key: str | None,
        api_secret: str | None,
        base_url: str | None = None,
        timeout_sec: float = 15.0,
    ) -> None:
        self.api_key = (api_key or "").strip() or None
        self.api_secret = (api_secret or "").strip() or None
        bu = (base_url or "").strip().rstrip("/") or DEFAULT_BASE_URL
        self.base_url = bu
        self.timeout_sec = timeout_sec

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.api_secret and self.base_url)

    @property
    def endpoints_ready(self) -> bool:
        return True

    def status_summary(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "endpoints_ready": self.endpoints_ready,
            "base_url": self.base_url,
            "has_api_key": bool(self.api_key),
            "auth_scheme": "kraken_futures_authent",
            "note": (
                "APIKey=Terminal username, Secret=Terminal password olabilir "
                "(Breakout/Kraken; canlı test ile doğrulanmalı)."
                if self.configured
                else "BREAKOUT_API_KEY + BREAKOUT_API_SECRET gerekli."
            ),
        }

    @staticmethod
    def _sign_path(url_path: str) -> str:
        """
        URL path → imza path.
        /derivatives/api/v3/sendorder → /api/v3/sendorder
        """
        if url_path.startswith(_API_PREFIX):
            return _SIGN_PREFIX + url_path[len(_API_PREFIX) :]
        if url_path.startswith(_SIGN_PREFIX):
            return url_path
        return url_path

    def _request(
        self,
        method: str,
        url_path: str,
        params: dict[str, Any] | None = None,
        *,
        signed: bool = True,
    ) -> tuple[int, dict | list | str]:
        params = dict(params or {})
        # Kraken form: değerleri str yap, bool → true/false
        enc: dict[str, str] = {}
        for k, v in params.items():
            if v is None:
                continue
            if isinstance(v, bool):
                enc[k] = "true" if v else "false"
            else:
                enc[k] = str(v)
        post_data = urllib.parse.urlencode(enc)

        headers: dict[str, str] = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "indicator-bot/breakout",
        }

        if signed:
            if not self.configured:
                raise BreakoutNotConfiguredError(
                    "Breakout API yapılandırılmamış "
                    "(BREAKOUT_API_KEY / BREAKOUT_API_SECRET)."
                )
            nonce = str(int(time.time() * 1000))
            sign_path = self._sign_path(url_path)
            authent = kraken_futures_authent(
                post_data=post_data,
                nonce=nonce,
                endpoint_path=sign_path,
                api_secret_b64=self.api_secret or "",
            )
            headers["APIKey"] = self.api_key or ""
            headers["Authent"] = authent
            headers["Nonce"] = nonce

        url = f"{self.base_url}{url_path}"
        method_u = method.upper()
        # Kraken: state-changing → POST body; okuma → GET query
        if method_u == "GET":
            full = f"{url}?{post_data}" if post_data else url
            req = urllib.request.Request(full, method="GET", headers=headers)
        else:
            req = urllib.request.Request(
                url,
                data=post_data.encode("utf-8") if post_data else None,
                method="POST",
                headers=headers,
            )

        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                code = getattr(resp, "status", 200) or 200
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                body = str(exc.reason)
            code = int(exc.code)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            logger.warning("Breakout istek hatası %s %s: %s", method_u, url_path, exc)
            return 0, {"msg": str(exc)}

        try:
            parsed: Any = json.loads(body) if body else {}
        except json.JSONDecodeError:
            parsed = {"msg": body}
        return code, parsed

    # ─────────────────────────────────────────────────────────────────────
    # Hesap / keşif
    # ─────────────────────────────────────────────────────────────────────
    def get_accounts(self) -> tuple[int, dict | list | str]:
        """Kimlik doğrulama testi — emir yok."""
        return self._request("GET", self.PATH_ACCOUNTS, signed=True)

    def get_open_positions(self) -> tuple[int, dict | list | str]:
        return self._request("GET", self.PATH_OPENPOSITIONS, signed=True)

    def get_open_orders(self) -> tuple[int, dict | list | str]:
        return self._request("GET", self.PATH_OPENORDERS, signed=True)

    # ─────────────────────────────────────────────────────────────────────
    # Emirler
    # ─────────────────────────────────────────────────────────────────────
    def place_limit_order(
        self,
        *,
        symbol: str,
        side: str,
        qty: float,
        price: float,
        good_till_ms: int | None = None,
    ) -> BreakoutOrderAck:
        """
        LIMIT emir (orderType=lmt).

        symbol: Binance (BTCUSDT) veya Kraken (PF_XBTUSD) — otomatik map.
        good_till_ms: Kraken GTD alanı yoksa yok sayılır (log).
        """
        kf_sym = to_breakout_symbol(symbol)
        kf_side = "buy" if str(side).upper() in ("LONG", "BUY") else "sell"
        params: dict[str, Any] = {
            "orderType": "lmt",
            "symbol": kf_sym,
            "side": kf_side,
            "size": qty,
            "limitPrice": price,
        }
        if good_till_ms:
            # Kraken Futures'ta GTD alanı sürüme göre değişir; şimdilik log.
            logger.info(
                "Breakout limit GTD istenmiş (%s) — Kraken lmt'de yok sayılabilir.",
                good_till_ms,
            )

        code, data = self._request("POST", self.PATH_SENDORDER, params, signed=True)
        if not isinstance(data, dict):
            raise RuntimeError(f"Breakout limit emir başarısız HTTP {code}: {data}")

        # Kraken: result=success + sendStatus.status=placed
        result = str(data.get("result") or "").lower()
        send = data.get("sendStatus") if isinstance(data.get("sendStatus"), dict) else {}
        status = str(send.get("status") or data.get("status") or "")
        oid = send.get("order_id") or send.get("orderId") or data.get("order_id")

        if code != 200 or result not in ("success", "") or status.lower() not in (
            "placed", "untouched", "partiallyFilled", "filled", ""
        ):
            # placed dışı: insufficientAvailableFunds vb.
            if status and status.lower() != "placed":
                raise RuntimeError(f"Breakout limit reddi: {status} | {data}")
            if code != 200 or result == "error":
                raise RuntimeError(f"Breakout limit emir başarısız HTTP {code}: {data}")

        if oid is None:
            raise RuntimeError(f"Breakout yanıtında order_id yok: {data}")

        return BreakoutOrderAck(
            order_id=oid,
            status=status or "placed",
            symbol=kf_sym,
            side=side,
            price=price,
            qty=qty,
            raw=data,
        )

    def cancel_order(self, *, symbol: str, order_id: int | str) -> bool:
        params = {"order_id": str(order_id)}
        code, data = self._request("POST", self.PATH_CANCELORDER, params, signed=True)
        if code != 200 or not isinstance(data, dict):
            return False
        if str(data.get("result") or "").lower() == "error":
            return False
        return True

    def get_order(self, *, symbol: str, order_id: int | str) -> dict | None:
        """
        Tek emir sorgusu — openorders listesinden filtrele.
        (Kraken'de her zaman ayrı getorder yok; open + geçmiş gerekebilir.)
        """
        code, data = self.get_open_orders()
        if code != 200 or not isinstance(data, dict):
            return None
        orders = data.get("openOrders") or data.get("orders") or []
        if not isinstance(orders, list):
            return None
        want = str(order_id)
        for o in orders:
            if not isinstance(o, dict):
                continue
            oid = str(o.get("order_id") or o.get("orderId") or "")
            if oid == want:
                return o
        return None

    def close_position(self, *, symbol: str, side: str, qty: float) -> bool:
        """Ters yön market (mkt) reduceOnly."""
        kf_sym = to_breakout_symbol(symbol)
        # LONG kapat → sell; SHORT kapat → buy
        kf_side = "sell" if str(side).upper() in ("LONG", "BUY") else "buy"
        params = {
            "orderType": "mkt",
            "symbol": kf_sym,
            "side": kf_side,
            "size": qty,
            "reduceOnly": True,
        }
        code, data = self._request("POST", self.PATH_SENDORDER, params, signed=True)
        if code != 200 or not isinstance(data, dict):
            return False
        send = data.get("sendStatus") if isinstance(data.get("sendStatus"), dict) else {}
        status = str(send.get("status") or "").lower()
        return status in ("placed", "filled", "partiallyfilled", "untouched")
