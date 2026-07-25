"""
Fon / Breakout executor + kural motoru testleri (Faz 33).
"""

from __future__ import annotations

import tempfile
import os

from indicator_bot.application.settings import Settings
from indicator_bot.domain.signal import parse_signal_from_webhook_dict
from indicator_bot.infrastructure.daily_risk_tracker import DailyRiskTracker
from indicator_bot.infrastructure.fund.executor import BreakoutFundExecutor
from indicator_bot.infrastructure.fund.rules import evaluate_fund_rules
from indicator_bot.infrastructure.fund.sizing import size_fund_position
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory
from indicator_bot.infrastructure.persistence.position_repo import SqlitePositionRepository
from indicator_bot.infrastructure.persistence.signal_repo import SqliteSignalRepository
from indicator_bot.infrastructure.runtime_config import RuntimeConfig


def _sig(**extra):
    body = {
        "islem": "LONG",
        "sembol": "BTCUSDT",
        "entry": 100,
        "stop_loss": 99,
        "take_profit": 102,
        "risk_yuzde": 1,
        "timeframe": "15",
    }
    body.update(extra)
    return parse_signal_from_webhook_dict(body)


class TestFundRules:
    def test_entry_required(self):
        sig2 = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "DOGEUSDT", "stop_loss": 0.09, "risk_yuzde": 1}
        )
        r = evaluate_fund_rules(
            sig2,
            allowed_symbols=["DOGEUSDT", "XRPUSDT"],
            symbol_binance="DOGEUSDT",
        )
        assert r.ok is False
        assert "entry" in (r.error or "").lower()

    def test_max_two_positions(self, tmp_path):
        f = DbConnectionFactory(":memory:")
        f.get()
        sig_repo = SqliteSignalRepository(f)
        pos = SqlitePositionRepository(f)
        sid = sig_repo.save_received(
            received_at_iso="2026-07-10T00:00:00+00:00",
            signal=_sig(), raw_payload=None, accepted=True,
            rejection_reason=None, mode="fund_paper", broker="fund",
        )
        for i in range(3):
            pos.save_opened(
                signal_id=sid, opened_at_iso="2026-07-10T00:00:00+00:00",
                symbol_binance="BTCUSDT", side="LONG", timeframe="15", strategy=None,
                entry_order_id=-(i + 1), entry_price=100, executed_qty=1,
                stop_price=99, tp_price=102, tp_order_id=None, sl_order_id=None,
                broker="fund", status="PENDING",
            )
        r = evaluate_fund_rules(
            _sig(),
            position_repo=pos,
            allowed_symbols=["BTCUSDT", "DOGEUSDT"],
            symbol_binance="BTCUSDT",
        )
        assert r.ok is False
        assert "max 3" in (r.error or "").lower()

    def test_symbol_allowlist_blocks(self):
        r = evaluate_fund_rules(
            _sig(sembol="BTCUSDT"),
            allowed_symbols=["DOGEUSDT", "XRPUSDT"],
            symbol_binance="BTCUSDT",
        )
        assert r.ok is False
        assert "allowlist" in (r.error or "").lower()

    def test_symbol_allowlist_accepts_doge_p(self):
        r = evaluate_fund_rules(
            _sig(sembol="DOGEUSDT.P", entry=0.1, stop_loss=0.09, take_profit=0.12),
            allowed_symbols=["DOGEUSDT", "XRPUSDT"],
            symbol_binance="DOGEUSDT.P",
        )
        assert r.ok is True


class TestFundSizing:
    def test_qty_scales_with_fund_risk_r(self):
        sig = _sig()
        q1, *_ = size_fund_position(sig, balance_usdt=10_000, fund_risk_r=1.0)
        q07, *_ = size_fund_position(sig, balance_usdt=10_000, fund_risk_r=0.7)
        assert q1 and q07
        assert abs(q07 / q1 - 0.7) < 1e-6

    def test_ignores_signal_risk_yuzde_uses_panel_pct(self):
        # Sinyalde risk_yuzde=3 olsa bile 0.5 → bakiyenin %0.5'i
        sig = _sig(risk_yuzde=3, entry=100.0, stop_loss=99.0, take_profit=110.0)
        qty, entry, stop, tp, err = size_fund_position(
            sig, balance_usdt=100_000, fund_risk_r=0.5
        )
        assert err is None
        assert qty is not None
        # risk$ = 100000 * 0.5% = 500; stop_dist=1 → qty=500
        assert abs(qty - 500.0) < 1e-6
        # Her zaman 1R TP (sinyal take_profit=110 yok sayılır)
        assert tp == 101.0
        assert entry == 100.0
        assert stop == 99.0


class TestBreakoutPaperExecutor:
    def test_paper_returns_pending(self, tmp_path):
        rc = RuntimeConfig(str(tmp_path / "rc.json"))
        rc.update({
            "fund_paper_balance_usdt": 10000,
            "fund_risk_r": 1.0,
            "fund_symbols": ["DOGEUSDT", "XRPUSDT"],
        })
        s = Settings(breakout_mode="paper", enable_binance=False)
        ex = BreakoutFundExecutor(s, runtime_config=rc)
        result = ex.place_limit_order(_sig(
            sembol="DOGEUSDT", entry=0.1, stop_loss=0.09, take_profit=0.12,
        ))
        assert result.ok is True
        assert result.skipped is False
        assert result.pending is True
        assert result.entry_mode == "limit"
        assert result.entry_price == 0.1
        assert result.stop_price == 0.09
        # Fund: sinyal TP yok sayılır → her zaman 1R (0.1 + 0.01)
        assert abs(result.tp_price - 0.11) < 1e-9
        assert result.planned_r == 1.0
        assert result.volume and result.volume > 0
        assert result.order is not None and int(result.order) < 0  # paper id

    def test_live_calls_playwright(self, tmp_path, monkeypatch):
        rc = RuntimeConfig(str(tmp_path / "rc.json"))
        rc.update({"fund_symbols": ["DOGEUSDT", "XRPUSDT"]})
        s = Settings(breakout_mode="live", enable_binance=False, db_path=str(tmp_path / "x.db"))

        monkeypatch.setattr(
            "indicator_bot.infrastructure.fund.session_watch.fund_session_allows_orders",
            lambda _s: True,
        )

        called: dict = {}

        def fake_place(settings, *, symbol, side, price, qty, stop=None, tp=None,
                       wait_fill_seconds=90.0):
            called["symbol"] = symbol
            called["side"] = side
            called["price"] = price
            called["qty"] = qty
            called["stop"] = stop
            called["tp"] = tp
            return 424242

        monkeypatch.setattr(
            "indicator_bot.infrastructure.fund.playwright_orders.place_limit_via_playwright",
            fake_place,
        )
        # Import path used inside _place_live
        import indicator_bot.infrastructure.fund.playwright_orders as po

        monkeypatch.setattr(po, "place_limit_via_playwright", fake_place)

        ex = BreakoutFundExecutor(s, runtime_config=rc)
        result = ex.place_limit_order(_sig(
            sembol="DOGEUSDT", entry=0.1, stop_loss=0.09, take_profit=0.12,
        ))
        assert result.ok is True
        assert result.skipped is False
        assert result.pending is True
        assert result.order == 424242
        assert called["symbol"] == "DOGEUSDT"
        assert called["side"] == "LONG"

    def test_live_blocked_without_session(self, tmp_path, monkeypatch):
        rc = RuntimeConfig(str(tmp_path / "rc.json"))
        rc.update({"fund_symbols": ["DOGEUSDT"]})
        s = Settings(breakout_mode="live", enable_binance=False, db_path=str(tmp_path / "x.db"))
        monkeypatch.setattr(
            "indicator_bot.infrastructure.fund.session_watch.fund_session_allows_orders",
            lambda _s: False,
        )
        ex = BreakoutFundExecutor(s, runtime_config=rc)
        result = ex.place_limit_order(_sig(
            sembol="DOGEUSDT", entry=0.1, stop_loss=0.09, take_profit=0.12,
        ))
        assert result.ok is True
        assert result.skipped is True
        assert "oturum" in (result.error or "").lower()

    def test_daily_risk_blocks(self, tmp_path):
        risk = DailyRiskTracker(str(tmp_path / "risk.json"))
        # 2 ardışık SL ile engelle (1R modu)
        risk.record_close("fund", close_reason="SL", pnl_r=-1.0, fund_risk_r=1.0)
        risk.record_close("fund", close_reason="SL", pnl_r=-1.0, fund_risk_r=1.0)
        rc = RuntimeConfig(str(tmp_path / "rc.json"))
        rc.update({"fund_symbols": ["DOGEUSDT", "XRPUSDT"]})
        s = Settings(breakout_mode="paper")
        ex = BreakoutFundExecutor(s, daily_risk=risk, runtime_config=rc)
        result = ex.place_limit_order(_sig(
            sembol="DOGEUSDT", entry=0.1, stop_loss=0.09, take_profit=0.12,
        ))
        assert result.ok is True
        assert result.skipped is True
        assert "risk" in (result.error or "").lower() or "sl" in (result.error or "").lower()

    def test_daily_risk_05_mode(self, tmp_path):
        """0.5R modu: 3 SL sonrası devam, 4. SL (%2 zarar) ile gün kapanır."""
        risk = DailyRiskTracker(str(tmp_path / "risk.json"))
        for _ in range(3):
            risk.record_close("fund", close_reason="SL", pnl_r=-1.0, fund_risk_r=0.5)
        ok, _reason = risk.can_open("fund", fund_risk_r=0.5)
        assert ok is True  # 3 SL = -%1.5, henüz limit değil

        risk.record_close("fund", close_reason="SL", pnl_r=-1.0, fund_risk_r=0.5)
        ok, reason = risk.can_open("fund", fund_risk_r=0.5)
        assert ok is False  # 4 SL = -%2.0 → blok
        assert reason is not None
