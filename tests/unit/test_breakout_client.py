"""
Breakout / Kraken Futures client birim testleri (imza + sembol).
"""

from __future__ import annotations

import base64
import hashlib
import hmac

from indicator_bot.infrastructure.fund.client import (
    BreakoutApiClient,
    DEFAULT_BASE_URL,
    kraken_futures_authent,
)
from indicator_bot.infrastructure.fund.symbols import to_breakout_symbol


class TestSymbols:
    def test_btc_maps_to_xbt(self):
        assert to_breakout_symbol("BTCUSDT") == "PF_XBTUSD"

    def test_xrp(self):
        assert to_breakout_symbol("XRPUSDT") == "PF_XRPUSD"

    def test_already_pf(self):
        assert to_breakout_symbol("PF_ETHUSD") == "PF_ETHUSD"


class TestAuthent:
    def test_matches_manual_hmac(self):
        # Bilinen girdi ile Authent üretiminin formülünü doğrula.
        secret_raw = b"test-secret-bytes-123456789012"
        secret_b64 = base64.b64encode(secret_raw).decode()
        post = "orderType=lmt&symbol=PF_XBTUSD&side=buy&size=1&limitPrice=100"
        nonce = "1710000000000"
        path = "/api/v3/sendorder"
        got = kraken_futures_authent(
            post_data=post, nonce=nonce, endpoint_path=path, api_secret_b64=secret_b64
        )
        digest = hashlib.sha256((post + nonce + path).encode()).digest()
        expect = base64.b64encode(
            hmac.new(secret_raw, digest, hashlib.sha512).digest()
        ).decode()
        assert got == expect

    def test_sign_path_strips_derivatives(self):
        assert (
            BreakoutApiClient._sign_path("/derivatives/api/v3/sendorder")
            == "/api/v3/sendorder"
        )

    def test_default_base_url(self):
        c = BreakoutApiClient(api_key="u", api_secret="s", base_url=None)
        assert c.base_url == DEFAULT_BASE_URL
        assert c.configured is True
        assert c.endpoints_ready is True
