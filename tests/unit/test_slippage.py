"""
Slippage koruması (hibrit) testleri — _slippage_gate.
"""
import pytest
from indicator_bot.application.settings import Settings
from indicator_bot.infrastructure.binance_futures import executor as fx
from indicator_bot.infrastructure.binance.exchange_info import SymbolFilters


def _settings(**ov):
    base = dict(enable_binance=True, trade_mode="futures", binance_api_key="K",
                binance_api_secret="S", slippage_accept_pct=0.4, slippage_max_pct=1.0,
                slippage_wait_seconds=0)  # bekleme 0 → test hızlı
    base.update(ov)
    return Settings(**base)


class _Info:
    def get(self, sym):
        return SymbolFilters(symbol=sym, step_size=0.001, tick_size=0.1, min_qty=0.001, min_notional=5.0)


def _ex(monkeypatch, price):
    monkeypatch.setattr(fx, "public_get",
                        lambda s, p, params=None, *, timeout=10: (200, {"price": str(price)}))
    return fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_Info())


def test_within_accept_proceeds(monkeypatch):
    """Sapma %0.4 içinde → hemen al."""
    ex = _ex(monkeypatch, price=100.2)  # giriş 100, sapma %0.2
    ok, reason = ex._slippage_gate("BNBUSDT", 100.0)
    assert ok is True

def test_above_max_skips(monkeypatch):
    """Sapma %1 üstünde → atla."""
    ex = _ex(monkeypatch, price=102.0)  # giriş 100, sapma %2
    ok, reason = ex._slippage_gate("BNBUSDT", 100.0)
    assert ok is False and "slippage" in reason.lower()

def test_between_waits_then_skips(monkeypatch):
    """accept-max arası, dönmezse atla (wait=0 → hemen atlar)."""
    ex = _ex(monkeypatch, price=100.7)  # giriş 100, sapma %0.7 (accept 0.4 < 0.7 < max 1.0)
    ok, reason = ex._slippage_gate("BNBUSDT", 100.0)
    assert ok is False and "dönmedi" in reason

def test_no_entry_skips_check(monkeypatch):
    """entry yok/0 → kontrol atlanır, devam."""
    ex = _ex(monkeypatch, price=999)
    ok, reason = ex._slippage_gate("BNBUSDT", 0.0)
    assert ok is True


class TestCandleSweep:
    """Sinyal mumu TP/SL'yi süpürdüyse işlem atlanmalı."""

    def _sig(self, **ov):
        from indicator_bot.domain.signal import parse_signal_from_webhook_dict
        base = {"islem": "LONG", "sembol": "AVAXUSDT", "stop_loss": 6.0,
                "take_profit": 6.5}
        base.update(ov)
        return parse_signal_from_webhook_dict(base)

    def test_long_candle_sweeps_tp_skips(self):
        # Mum tepesi 6.6, TP 6.5 → TP süpürüldü → atla
        sig = self._sig(candle_high=6.6, candle_low=6.2)
        swept, reason = fx.BinanceFuturesOrderExecutor._candle_swept_target(sig)
        assert swept is True and "TP" in reason

    def test_long_candle_sweeps_sl_skips(self):
        # Mum dibi 5.9, SL 6.0 → SL süpürüldü → atla
        sig = self._sig(candle_high=6.3, candle_low=5.9)
        swept, reason = fx.BinanceFuturesOrderExecutor._candle_swept_target(sig)
        assert swept is True and "SL" in reason

    def test_normal_candle_proceeds(self):
        # Mum [6.2, 6.4], TP 6.5, SL 6.0 → ne TP ne SL süpürüldü → devam
        sig = self._sig(candle_high=6.4, candle_low=6.2)
        swept, reason = fx.BinanceFuturesOrderExecutor._candle_swept_target(sig)
        assert swept is False

    def test_short_candle_sweeps_tp(self):
        from indicator_bot.domain.signal import parse_signal_from_webhook_dict
        # SHORT: TP altta (6.0), mum dibi 5.9 → TP süpürüldü
        sig = parse_signal_from_webhook_dict(
            {"islem": "SHORT", "sembol": "AVAXUSDT", "stop_loss": 6.5,
             "take_profit": 6.0, "candle_high": 6.3, "candle_low": 5.9})
        swept, reason = fx.BinanceFuturesOrderExecutor._candle_swept_target(sig)
        assert swept is True

    def test_no_candle_data_proceeds(self):
        sig = self._sig()  # candle yok
        swept, reason = fx.BinanceFuturesOrderExecutor._candle_swept_target(sig)
        assert swept is False


class TestTimeframeAccept:
    """Slippage kabul eşiği zaman dilimine göre."""

    def test_1m_strict(self):
        assert fx.BinanceFuturesOrderExecutor._accept_pct_for_timeframe("1", 0.4) == 0.4

    def test_45m_and_1h_wider(self):
        assert fx.BinanceFuturesOrderExecutor._accept_pct_for_timeframe("45", 0.4) == 0.6
        assert fx.BinanceFuturesOrderExecutor._accept_pct_for_timeframe("60", 0.4) == 0.6
        assert fx.BinanceFuturesOrderExecutor._accept_pct_for_timeframe("1h", 0.4) == 0.6

    def test_daily_widest(self):
        assert fx.BinanceFuturesOrderExecutor._accept_pct_for_timeframe("D", 0.4) == 0.8

    def test_unknown_uses_default(self):
        assert fx.BinanceFuturesOrderExecutor._accept_pct_for_timeframe("xyz", 0.4) == 0.4

    def test_45m_signal_with_05pct_now_accepted(self, monkeypatch):
        """45dk sinyalde %0.5 sapma artık kabul (eşik 0.6) — TAO senaryosu."""
        monkeypatch.setattr(fx, "public_get",
                            lambda s, p, params=None, *, timeout=10: (200, {"price": "100.5"}))
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_Info())
        ok, _ = ex._slippage_gate("TAOUSDT", 100.0, timeframe="45")  # %0.5 sapma, 45dk
        assert ok is True  # 0.5 ≤ 0.6 → kabul


class TestProtectionImmediateTriggerRetry:
    """TP/SL 'immediately trigger' (spike) alınca bekleyip tekrar denemeli."""

    def test_retries_then_succeeds(self, monkeypatch):
        calls = {"n": 0}
        def fake_signed(s, m, path, params=None, *, timeout=15):
            calls["n"] += 1
            if calls["n"] < 2:  # ilk deneme spike → red
                return 400, {"msg": "Order would immediately trigger."}
            return 200, {"algoId": 999}
        monkeypatch.setattr(fx, "signed_request", fake_signed)
        monkeypatch.setattr(fx.time, "sleep", lambda s: None)  # testte bekleme
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_Info())
        oid, err = ex._place_protection(
            symbol="XRPUSDT", exit_side="SELL", order_type="TAKE_PROFIT_MARKET", stop_price=1.0634)
        assert oid == 999 and err is None
        assert calls["n"] >= 2  # retry yapıldı

    def test_non_trigger_error_no_retry(self, monkeypatch):
        calls = {"n": 0}
        def fake_signed(s, m, path, params=None, *, timeout=15):
            calls["n"] += 1
            return 400, {"msg": "Some other error"}
        monkeypatch.setattr(fx, "signed_request", fake_signed)
        ex = fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_Info())
        oid, err = ex._place_protection(
            symbol="BNBUSDT", exit_side="SELL", order_type="STOP_MARKET", stop_price=100.0)
        assert oid is None and "Some other error" in err
        assert calls["n"] == 1  # kalıcı hata → retry YOK


class TestMinStopGuard:
    """Stop girişe çok yakınsa (dar stop) işlem atlanmalı."""

    def _ex(self, monkeypatch, price="100.0"):
        monkeypatch.setattr(fx, "public_get",
                            lambda s, p, params=None, *, timeout=10: (200, {"price": price}))
        monkeypatch.setattr(fx, "signed_request",
                            lambda s, m, p, params=None, *, timeout=15: (200, {"leverage":10} if p=="/fapi/v1/leverage" else {}))
        monkeypatch.setattr(fx, "get_futures_available_balance", lambda s, a="USDT": 1000.0)
        return fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_Info())

    def test_narrow_stop_skipped(self, monkeypatch):
        from indicator_bot.domain.signal import parse_signal_from_webhook_dict
        ex=self._ex(monkeypatch, price="100.0")
        # stop_loss 99.8 → mesafe %0.2 < min %0.4 → atla
        sig=parse_signal_from_webhook_dict(
            {"islem":"LONG","sembol":"XRPUSDT","stop_loss":99.8,"risk_yuzde":3})
        res=ex.place_market_order(sig)
        assert res.skipped is True and "dar" in (res.error or "").lower()

    def test_normal_stop_proceeds(self, monkeypatch):
        from indicator_bot.domain.signal import parse_signal_from_webhook_dict
        ex=self._ex(monkeypatch, price="100.0")
        # stop_loss 98.0 → mesafe %2.0 > min %0.4 → devam (skipped değil)
        sig=parse_signal_from_webhook_dict(
            {"islem":"LONG","sembol":"XRPUSDT","stop_loss":98.0,"risk_yuzde":3})
        res=ex.place_market_order(sig)
        assert not getattr(res,"skipped",False)


class TestAyniYonEkleme:
    """Aynı yönde ikinci sinyal: toggle kapalı→atla, açık→ekle."""

    class _RC:
        def __init__(self, ekle): self._e=ekle
        def get(self): return {"ayni_yon_ekleme":self._e,"futures_leverage":10}

    def _ex(self, monkeypatch, ekle, calls):
        def fake_signed(s,m,p,params=None,*,timeout=15):
            calls.append((m,p,dict(params or {})))
            if p=="/fapi/v2/positionRisk": return 200,[{"symbol":"XRPUSDT","positionAmt":"-100"}]  # SHORT açık
            if p=="/fapi/v1/openAlgoOrders": return 200,{"orders":[{"algoId":111,"orderType":"STOP_MARKET"}]}
            if p=="/fapi/v1/order" and (params or {}).get("type")=="MARKET":
                return 200,{"orderId":9,"status":"FILLED","executedQty":"100","avgPrice":"1.0","cumQuote":"100"}
            if p=="/fapi/v1/algoOrder": return 200,{"algoId":222}
            return 200,{}
        monkeypatch.setattr(fx,"signed_request",fake_signed)
        monkeypatch.setattr(fx,"public_get",lambda s,p,params=None,*,timeout=10:(200,{"price":"1.0"}))
        monkeypatch.setattr(fx,"get_futures_available_balance",lambda s,a="USDT":1000.0)
        monkeypatch.setattr(fx.time,"sleep",lambda s:None)
        return fx.BinanceFuturesOrderExecutor(_settings(), exchange_info=_Info(), runtime_config=self._RC(ekle))

    def test_same_dir_skipped_when_off(self, monkeypatch):
        from indicator_bot.domain.signal import parse_signal_from_webhook_dict
        ex=self._ex(monkeypatch, False, [])
        sig=parse_signal_from_webhook_dict({"islem":"SHORT","sembol":"XRPUSDT","stop_loss":1.05,"risk_yuzde":3})
        res=ex.place_market_order(sig)
        assert res.skipped is True

    def test_same_dir_added_when_on(self, monkeypatch):
        from indicator_bot.domain.signal import parse_signal_from_webhook_dict
        calls=[]
        ex=self._ex(monkeypatch, True, calls)
        sig=parse_signal_from_webhook_dict({"islem":"SHORT","sembol":"XRPUSDT","stop_loss":1.05,"risk_yuzde":3})
        res=ex.place_market_order(sig)
        assert res.ok is True and res.added_to_existing is True and not res.skipped
        # Eski algo iptal edildi mi?
        assert any(m=="DELETE" and p=="/fapi/v1/algoOrder" for m,p,_ in calls)
