from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from indicator_bot.application.settings import Settings


class BinanceApiProbe:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _signed_get(self, path: str, params: dict[str, str]) -> tuple[int, dict]:
        query = urllib.parse.urlencode(params)
        signature = hmac.new(
            self._settings.binance_api_secret.encode("utf-8"),
            query.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        full_query = f"{query}&signature={signature}"
        url = f"{self._settings.binance_base_url.rstrip('/')}{path}?{full_query}"
        req = urllib.request.Request(
            url=url,
            method="GET",
            headers={"X-MBX-APIKEY": self._settings.binance_api_key},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = resp.read().decode("utf-8")
            return resp.status, json.loads(payload)

    def probe(self) -> tuple[bool, str]:
        if not self._settings.binance_api_key or not self._settings.binance_api_secret:
            return False, "Binance API key/secret eksik."

        try:
            status, data = self._signed_get(
                "/api/v3/account",
                {
                    "recvWindow": str(self._settings.binance_recv_window_ms),
                    "timestamp": str(int(time.time() * 1000)),
                },
            )
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            detail = body.strip() or exc.reason
            try:
                err = json.loads(body) if body else {}
                if isinstance(err, dict) and err.get("msg"):
                    code = err.get("code")
                    suffix = f" (code={code})" if code is not None else ""
                    detail = f"{err.get('msg')}{suffix}"
            except json.JSONDecodeError:
                pass
            return False, f"Binance HTTP {exc.code}: {detail}"
        except urllib.error.URLError as exc:
            return False, f"Binance ağ hatası: {exc}"
        except Exception as exc:
            return False, f"Binance bağlantı hatası: {exc}"

        if status != 200:
            return False, f"Binance HTTP {status}: {data}"
        return True, "ok"
