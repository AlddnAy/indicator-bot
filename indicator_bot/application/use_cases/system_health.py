"""
Sistem sağlık bilgisi — /health için use case.

HTTP framework'ü bilmez; sadece JSON'a dökülebilir bir sözlük üretir.
Status kodu her zaman 200 bırakılabilir (şu anki davranış); ileride degraded için
ayrı alanlar eklenebilir.
"""

from __future__ import annotations

from indicator_bot.application.ports import BrokerProbePort
from indicator_bot.application.settings import Settings


class GetSystemHealthUseCase:
    """
    Binance kapalıyken bile "webhook_only" modunu raporlar.
    """

    def __init__(self, settings: Settings, probe: BrokerProbePort) -> None:
        self._settings = settings
        self._probe = probe

    def execute(self) -> dict:
        exec_on = self._settings.enable_binance
        broker_ready: bool | None = None
        broker_detail: str | None = None

        if exec_on:
            ok, msg = self._probe.probe()
            broker_ready = ok
            broker_detail = msg

        mode = "binance_live" if exec_on and broker_ready else "webhook_only"

        body: dict = {
            "ok": True,
            "mode": mode,
            "enable_binance": exec_on,
            "broker": "binance",
            "broker_ready": broker_ready,
            "broker_detail": broker_detail,
            "binance_base_url": self._settings.binance_base_url,
        }
        if exec_on and (not self._settings.binance_api_key or not self._settings.binance_api_secret):
            body["binance_setup"] = "BINANCE_API_KEY ve BINANCE_API_SECRET ortam değişkenlerini tanımlayın."
        return body
