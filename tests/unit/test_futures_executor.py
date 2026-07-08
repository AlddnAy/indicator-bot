"""
BinanceFuturesOrderExecutor için birim testleri.

Gerçek HTTP yok: client.signed_request / public_get ve account.get_futures_available_balance
monkeypatch ile sahteleştirilir; exchangeInfo cache constructor'dan fake verilir.
Böylece risk boyutlama + emir parametreleri + TP/SL akışı gerçek kod yolundan geçer.
"""

from __future__ import annotations

import pytest

from indicator_bot.application.settings import Settings
from indicator_bot.domain.signal import parse_signal_from_webhook_dict
from indicator_bot.infrastructure.binance.exchange_info import SymbolFilters
from indicator_bot.infrastructure.binance_futures import executor as fx


class _FakeInfo:
    """Sabit filtre döndüren sahte exchangeInfo cache."""

    def get(self, symbol):
        return SymbolFilters(
            symbol=symbol, step_size=0.001, tick_size=0.1,
            min_qty=0.001, min_notional=5.0,
        )


def _settings(**ov) -> Settings:
    base = dict(
        enable_binance=True,
        trade_mode="futures",
        binance_api_key="K",
        binance_api_secret="S",
        futures_base_url="https://testnet.binancefuture.com",
        futures_leverage=3,
    )
    base.update(ov)
    return Settings(**base)


@pytest.fixture
def patched(monkeypatch):
    """
    Tüm dış çağrıları sahteleştir. Dönüş: çağrıları gözlemlemek için 'calls' listesi.
    MARKET emri 0.5 birim 100 USDT'den dolmuş gibi yanıtlar.
    """
    calls: list = []

    def fake_signed(settings, method, path, params=None, *, timeout=15):
        calls.append((path, dict(params or {})))
        if path == "/fapi/v1/leverage":
            return 200, {"leverage": settings.futures_leverage}
        if path == "/fapi/v1/marginType":
            return 200, {"code": 200, "msg": "success"}
        if path == "/fapi/v1/order":
            # Sadece MARKET giriş emri eski endpoint'te kalıyor.
            t = (params or {}).get("type")
            if t == "MARKET":
                return 200, {
                    "orderId": 5001, "status": "FILLED",
                    "executedQty": "0.5", "avgPrice": "100.0", "cumQuote": "50.0",
                }
        if path == "/fapi/v1/algoOrder":
            # Koşullu TP/SL emirleri yeni algo endpoint'inde — algoId döner.
            t = (params or {}).get("type")
            if t == "STOP_MARKET":
                return 200, {"algoId": 5002}
            if t == "TAKE_PROFIT_MARKET":
                return 200, {"algoId": 5003}
        return 200, {}

    def fake_public(settings, path, params=None, *, timeout=10):
        if path == "/fapi/v1/ticker/price":
            return 200, {"price": "100.0"}
        return 200, {}

    monkeypatch.setattr(fx, "signed_request", fake_signed)
    monkeypatch.setattr(fx, "public_get", fake_public)
    monkeypatch.setattr(fx, "get_futures_available_balance", lambda s, a="USDT": 1000.0)
    return calls


# ─────────────────────────────────────────────────────────────────────────────
# LONG / SHORT risk modu — pozisyon + TP/SL
# ─────────────────────────────────────────────────────────────────────────────
class TestFuturesRiskMode:
    def test_long_opens_with_tp_sl(self, patched):
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_FakeInfo())
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1,
             "risk_yuzde": 1, "tp_r": 2}
        )
        res = ex.place_market_order(sig)

        assert res.ok is True
        assert res.order == 5001
        assert res.sl_order == 5002
        assert res.tp_order == 5003
        assert res.symbol_binance == "BTCUSDT"
        assert res.entry_price == pytest.approx(100.0)
        assert res.stop_price == pytest.approx(99.0)    # LONG: 100*(1-0.01)
        assert res.tp_price == pytest.approx(102.0)      # 100 + 2*(100-99)

        # MARKET emri BUY yönünde mi?
        market = [p for path, p in patched if path == "/fapi/v1/order" and p.get("type") == "MARKET"]
        assert market and market[0]["side"] == "BUY"
        # SL emri çıkış yönünde (SELL), algo endpoint'inde, closePosition + triggerPrice.
        sl_calls = [(path, p) for path, p in patched if p.get("type") == "STOP_MARKET"]
        assert sl_calls
        sl_path, sl_p = sl_calls[0]
        assert sl_path == "/fapi/v1/algoOrder"          # yeni algo endpoint
        assert sl_p["algoType"] == "CONDITIONAL"
        assert sl_p["side"] == "SELL" and sl_p["closePosition"] == "true"
        assert "triggerPrice" in sl_p                    # eski stopPrice değil

    def test_short_opens_real(self, patched):
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_FakeInfo())
        sig = parse_signal_from_webhook_dict(
            {"islem": "SHORT", "sembol": "BTCUSDT", "stop_yuzde": 1,
             "risk_yuzde": 1, "tp_r": 2}
        )
        res = ex.place_market_order(sig)

        assert res.ok is True
        assert res.stop_price == pytest.approx(101.0)    # SHORT: 100*(1+0.01)
        assert res.tp_price == pytest.approx(98.0)        # 100 - 2*(101-100)
        # MARKET SELL (gerçek short), koruma BUY yönünde.
        market = [p for path, p in patched if path == "/fapi/v1/order" and p.get("type") == "MARKET"]
        assert market and market[0]["side"] == "SELL"
        sl = [p for path, p in patched if p.get("type") == "STOP_MARKET"]
        assert sl and sl[0]["side"] == "BUY"

    def test_leverage_set_once(self, patched):
        ex = fx.BinanceFuturesOrderExecutor(_settings(futures_leverage=5), exchange_info=_FakeInfo())
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1, "risk_yuzde": 1}
        )
        ex.place_market_order(sig)
        ex.place_market_order(sig)  # ikinci kez — kaldıraç tekrar set edilmemeli
        lev_calls = [p for path, p in patched if path == "/fapi/v1/leverage"]
        assert len(lev_calls) == 1
        assert lev_calls[0]["leverage"] == "5"


# ─────────────────────────────────────────────────────────────────────────────
# Hata yolları
# ─────────────────────────────────────────────────────────────────────────────
class TestFuturesErrors:
    def test_missing_keys(self):
        ex = fx.BinanceFuturesOrderExecutor(
            _settings(binance_api_key=None), exchange_info=_FakeInfo()
        )
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1}
        )
        res = ex.place_market_order(sig)
        assert res.ok is False and "key" in res.error.lower()

    def test_zero_balance(self, monkeypatch):
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_FakeInfo())
        monkeypatch.setattr(fx, "public_get",
                            lambda s, p, params=None, *, timeout=10: (200, {"price": "100.0"}))
        monkeypatch.setattr(fx, "signed_request",
                            lambda s, m, p, params=None, *, timeout=15: (200, {}))
        monkeypatch.setattr(fx, "get_futures_available_balance", lambda s, a="USDT": 0.0)
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1, "risk_yuzde": 1}
        )
        res = ex.place_market_order(sig)
        assert res.ok is False and "bakiye" in res.error.lower()

    def test_market_order_http_error(self, monkeypatch):
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_FakeInfo())
        monkeypatch.setattr(fx, "public_get",
                            lambda s, p, params=None, *, timeout=10: (200, {"price": "100.0"}))
        monkeypatch.setattr(fx, "get_futures_available_balance", lambda s, a="USDT": 1000.0)

        def fake_signed(s, m, path, params=None, *, timeout=15):
            if path == "/fapi/v1/order" and (params or {}).get("type") == "MARKET":
                return 400, {"code": -2019, "msg": "Margin is insufficient."}
            return 200, {}

        monkeypatch.setattr(fx, "signed_request", fake_signed)
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1, "risk_yuzde": 1}
        )
        res = ex.place_market_order(sig)
        assert res.ok is False and "MARKET" in res.error


# ─────────────────────────────────────────────────────────────────────────────
# Precision fallback — exchangeInfo alınamadığında qty yine yuvarlanmalı
# (gerçek bug: cache None dönünce ham qty → "Precision over maximum")
# ─────────────────────────────────────────────────────────────────────────────
class TestPrecisionFallback:
    def test_qty_rounded_when_exchange_info_none(self, patched):
        """exchangeInfo None → MARKET quantity yine ≤3 ondalığa yuvarlanır."""
        class NoneInfo:
            def get(self, sym):
                return None  # ağ/Binance gecikmesi

        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=NoneInfo())
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BNBUSDT", "stop_yuzde": 1, "risk_yuzde": 10}
        )
        ex.place_market_order(sig)
        market = [p for path, p in patched
                  if path == "/fapi/v1/order" and p.get("type") == "MARKET"]
        assert market, "MARKET emri gönderilmeli"
        q = market[0]["quantity"]
        ondalik = len(q.split(".")[1]) if "." in q else 0
        assert ondalik <= 3, f"qty {q} fazla ondalıklı (precision riski)"

    def test_same_direction_skips(self, monkeypatch):
        """Aynı yönde açık pozisyon varken yeni sinyal → atlanır (skipped)."""
        # positionRisk: -0.5 (SHORT açık). Yeni sinyal de SHORT → skip.
        def fake_signed(s, m, path, params=None, *, timeout=15):
            if path == "/fapi/v2/positionRisk":
                return 200, [{"symbol": "BNBUSDT", "positionAmt": "-0.5"}]
            return 200, {}
        monkeypatch.setattr(fx, "signed_request", fake_signed)
        monkeypatch.setattr(fx, "public_get",
                            lambda s, p, params=None, *, timeout=10: (200, {"price": "100"}))
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_FakeInfo())
        sig = parse_signal_from_webhook_dict(
            {"islem": "SHORT", "sembol": "BNBUSDT", "stop_yuzde": 1, "risk_yuzde": 10}
        )
        res = ex.place_market_order(sig)
        assert res.ok is True and res.skipped is True
        assert res.order is None  # yeni emir açılmadı

    def test_opposite_direction_reverses(self, monkeypatch):
        """SHORT açıkken LONG sinyali → eski kapatılır, yeni açılır (reversed_from)."""
        calls = []
        def fake_signed(s, m, path, params=None, *, timeout=15):
            calls.append((path, dict(params or {})))
            if path == "/fapi/v2/positionRisk":
                return 200, [{"symbol": "BNBUSDT", "positionAmt": "-0.5"}]  # SHORT açık
            if path == "/fapi/v1/order" and (params or {}).get("type") == "MARKET":
                return 200, {"orderId": 1, "status": "FILLED",
                             "executedQty": params["quantity"], "avgPrice": "100", "cumQuote": "50"}
            if path in ("/fapi/v1/leverage", "/fapi/v1/marginType"):
                return 200, {"code": -4046}
            if path == "/fapi/v1/algoOrder":
                return 200, {"algoId": 7}
            return 200, {}
        monkeypatch.setattr(fx, "signed_request", fake_signed)
        monkeypatch.setattr(fx, "public_get",
                            lambda s, p, params=None, *, timeout=10: (200, {"price": "100"}))
        monkeypatch.setattr(fx, "get_futures_available_balance", lambda s, a="USDT": 1000.0)
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_FakeInfo())
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BNBUSDT", "stop_yuzde": 1, "risk_yuzde": 10}
        )
        res = ex.place_market_order(sig)
        assert res.ok is True and res.reversed_from == "SHORT"
        # Kapatma emri (reduceOnly BUY) + yeni açılış (BUY) gönderildi.
        reduce_calls = [p for path, p in calls
                        if path == "/fapi/v1/order" and p.get("reduceOnly") == "true"]
        assert reduce_calls and reduce_calls[0]["side"] == "BUY"  # short kapatma = BUY

    def test_close_position_precision_retry(self, monkeypatch):
        """KRİTİK: pozisyon kapatma da precision-retry yapmalı (XRP gibi).
        Eskiden kapatma düz emirdi → 'Precision over' alıp kapatamıyor, pozisyon
        korumasız kalıyordu (gerçek zarara yol açtı)."""
        sent = []
        def fake_signed(s, m, path, params=None, *, timeout=15):
            q = (params or {}).get("quantity", "")
            sent.append(q)
            ondalik = len(q.split(".")[1]) if "." in q else 0
            if ondalik > 1:  # XRP gerçek davranışı: >1 ondalık reddedilir
                return 400, {"msg": "Precision is over the maximum defined for this asset."}
            return 200, {"orderId": 1}
        monkeypatch.setattr(fx, "signed_request", fake_signed)
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_FakeInfo())
        ok = ex._close_position("XRPUSDT", -422.169)  # SHORT kapat
        assert ok is True, "precision-retry ile kapatma başarılı olmalı"
        assert len(sent) >= 2  # birden fazla deneme (ondalık azaltıldı)

    def test_sl_fail_closes_position(self, monkeypatch):
        """SL kurulamazsa (immediately trigger) → pozisyon güvenlik için kapatılır."""
        closed = []
        def fake_signed(s, m, path, params=None, *, timeout=15):
            if path == "/fapi/v2/positionRisk":
                return 200, []  # açık pozisyon yok (reverse devreye girmesin)
            if path == "/fapi/v1/order" and (params or {}).get("type") == "MARKET":
                if (params or {}).get("reduceOnly") == "true":
                    closed.append(params)  # güvenlik kapatma emri
                    return 200, {"orderId": 9}
                return 200, {"orderId": 1, "status": "FILLED",
                             "executedQty": "10", "avgPrice": "100", "cumQuote": "1000"}
            if path == "/fapi/v1/algoOrder":
                # SL (STOP_MARKET) immediately trigger ile reddedilsin.
                if (params or {}).get("type") == "STOP_MARKET":
                    return 400, {"code": -2021, "msg": "Order would immediately trigger."}
                return 200, {"algoId": 5}
            return 200, {"code": -4046}
        monkeypatch.setattr(fx, "signed_request", fake_signed)
        monkeypatch.setattr(fx, "public_get",
                            lambda s, p, params=None, *, timeout=10: (200, {"price": "100"}))
        monkeypatch.setattr(fx, "get_futures_available_balance", lambda s, a="USDT": 1000.0)
        monkeypatch.setattr(fx.time, "sleep", lambda s: None)  # immediately-trigger retry beklemesi testte atlanır
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_FakeInfo())
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BNBUSDT", "stop_yuzde": 1, "risk_yuzde": 10}
        )
        res = ex.place_market_order(sig)
        assert res.ok is False, "SL kurulamazsa emir başarısız sayılmalı"
        assert "güvenlik" in res.error.lower()
        assert closed, "pozisyon kapatma (reduceOnly) emri gönderilmeli"

    def test_precision_retry_reduces_decimals(self, monkeypatch):
        """'Precision over' hatasında ondalık azaltılarak tekrar denenir (XRP gibi)."""
        sent_quantities = []

        def fake_signed(settings, method, path, params=None, *, timeout=15):
            if path == "/fapi/v1/order" and (params or {}).get("type") == "MARKET":
                q = params["quantity"]
                sent_quantities.append(q)
                # 1 ondalıktan fazlasını reddet (XRPUSDT gerçek davranışı taklidi).
                ondalik = len(q.split(".")[1]) if "." in q else 0
                if ondalik > 1:
                    return 400, {"code": -1111,
                                 "msg": "Precision is over the maximum defined for this asset."}
                return 200, {"orderId": 1, "status": "FILLED",
                             "executedQty": q, "avgPrice": "1.08", "cumQuote": "94"}
            if path in ("/fapi/v1/leverage", "/fapi/v1/marginType"):
                return 200, {"code": -4046}
            if path == "/fapi/v1/algoOrder":
                return 200, {"algoId": 9}
            return 200, {}

        monkeypatch.setattr(fx, "signed_request", fake_signed)
        monkeypatch.setattr(fx, "public_get",
                            lambda s, p, params=None, *, timeout=10: (200, {"price": "1.08"}))
        monkeypatch.setattr(fx, "get_futures_available_balance", lambda s, a="USDT": 1000.0)

        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_FakeInfo())
        sig = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "XRPUSDT", "stop_yuzde": 1, "risk_yuzde": 10}
        )
        res = ex.place_market_order(sig)
        assert res.ok is True, "retry sonrası emir başarılı olmalı"
        # En az 2 deneme yapılmış (önce fazla ondalık reddedildi, sonra azaltıldı).
        assert len(sent_quantities) >= 2
        # Son (başarılı) miktar ≤1 ondalık.
        last = sent_quantities[-1]
        assert (len(last.split(".")[1]) if "." in last else 0) <= 1


# ─────────────────────────────────────────────────────────────────────────────
# KORUMA NÖBETÇİSİ — ensure_protection: açık pozisyonun eksik TP/SL'sini kur
# ─────────────────────────────────────────────────────────────────────────────
class TestEnsureProtection:
    def test_tp_immediately_trigger_then_success(self, monkeypatch):
        """
        TP önce 'immediately trigger' (spike) ile reddedilir, retry'da başarılı olur.
        Sonuç: tp_done=True ve gerçek algoId döner.
        """
        attempts = {"tp": 0}

        def fake_signed(s, m, path, params=None, *, timeout=15):
            if path == "/fapi/v1/algoOrder" and (params or {}).get("type") == "TAKE_PROFIT_MARKET":
                attempts["tp"] += 1
                if attempts["tp"] == 1:
                    # İlk deneme spike → reddet.
                    return 400, {"code": -2021, "msg": "Order would immediately trigger."}
                return 200, {"algoId": 8888}  # ikinci deneme başarılı
            return 200, {}

        monkeypatch.setattr(fx, "signed_request", fake_signed)
        monkeypatch.setattr(fx.time, "sleep", lambda s: None)  # retry beklemesini atla
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_FakeInfo())

        res = ex.ensure_protection(
            symbol="XRPUSDT", side="LONG",
            tp_price=2.5, stop_price=None,
            need_tp=True, need_sl=False,
        )
        assert res["tp_done"] is True
        assert res["tp_id"] == 8888
        assert res["sl_done"] is True   # need_sl False → tamam kabul
        assert attempts["tp"] == 2      # bir kez reddedilip retry yapıldı

    def test_minus_4130_means_already_protected(self, monkeypatch):
        """-4130 ('zaten var') → tp_done=True ama id None (kurulmadı, zaten vardı)."""
        def fake_signed(s, m, path, params=None, *, timeout=15):
            if path == "/fapi/v1/algoOrder":
                return 400, {"code": -4130, "msg": "Some existing order."}
            return 200, {}

        monkeypatch.setattr(fx, "signed_request", fake_signed)
        monkeypatch.setattr(fx.time, "sleep", lambda s: None)
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_FakeInfo())

        res = ex.ensure_protection(
            symbol="XRPUSDT", side="LONG",
            tp_price=2.5, stop_price=None,
            need_tp=True, need_sl=False,
        )
        assert res["tp_done"] is True   # zaten korumalı sayılır
        assert res["tp_id"] is None     # yeni id yok

    def test_sl_persistent_error_not_done(self, monkeypatch):
        """Kalıcı (4130/existing olmayan) hata → sl_done=False (sonra tekrar denenir)."""
        def fake_signed(s, m, path, params=None, *, timeout=15):
            if path == "/fapi/v1/algoOrder":
                return 400, {"code": -1102, "msg": "Mandatory parameter was not sent."}
            return 200, {}

        monkeypatch.setattr(fx, "signed_request", fake_signed)
        monkeypatch.setattr(fx.time, "sleep", lambda s: None)
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_FakeInfo())

        res = ex.ensure_protection(
            symbol="XRPUSDT", side="SHORT",
            tp_price=None, stop_price=2.5,
            need_tp=False, need_sl=True,
        )
        assert res["sl_done"] is False
        assert res["sl_id"] is None
        assert res["tp_done"] is True   # need_tp False → tamam

    def test_short_exit_side_is_buy(self, monkeypatch):
        """SHORT pozisyon çıkışı BUY yönünde olmalı."""
        captured = []

        def fake_signed(s, m, path, params=None, *, timeout=15):
            if path == "/fapi/v1/algoOrder":
                captured.append(dict(params or {}))
                return 200, {"algoId": 1}
            return 200, {}

        monkeypatch.setattr(fx, "signed_request", fake_signed)
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_FakeInfo())
        ex.ensure_protection(
            symbol="BTCUSDT", side="SHORT",
            tp_price=98.0, stop_price=101.0,
            need_tp=True, need_sl=True,
        )
        assert captured, "algo emri gönderilmeli"
        assert all(p["side"] == "BUY" for p in captured)
