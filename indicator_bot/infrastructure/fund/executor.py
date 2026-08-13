"""
Breakout Terminal / Fon broker executor (Faz 33 → 34 Playwright live).

Modlar (.env BREAKOUT_MODE):
    paper  — kurallar OK ise PENDING (simülasyon); gerçek emir yok.
    live   — Playwright sunucuda (DO IP genelde Cloudflare'e takılır).
    remote — sunucu kuyruğa yazar; PC'deki fund_local_worker Playwright çalıştırır.

Kurallar: infrastructure.fund.rules (limit-only, max 3, günlük risk UTC).
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from indicator_bot.application.ports import OrderExecutionResult
from indicator_bot.domain.signal import Signal
from indicator_bot.infrastructure.binance.symbols import tradingview_to_binance_symbol
from indicator_bot.infrastructure.fund.rules import evaluate_fund_rules
from indicator_bot.infrastructure.fund.sizing import (
    planned_r_value,
    size_fund_position,
    timeframe_wait_seconds,
)

if TYPE_CHECKING:
    from indicator_bot.application.settings import Settings
    from indicator_bot.infrastructure.daily_risk_tracker import DailyRiskTracker
    from indicator_bot.infrastructure.persistence.position_repo import SqlitePositionRepository
    from indicator_bot.infrastructure.runtime_config import RuntimeConfig

logger = logging.getLogger(__name__)

_PAPER_ORDER_SEQ = 0
_VALID_MODES = frozenset({"paper", "live", "remote"})


def _next_paper_order_id() -> int:
    global _PAPER_ORDER_SEQ
    _PAPER_ORDER_SEQ -= 1
    return int(f"-{int(time.time()) % 1_000_000_000}{abs(_PAPER_ORDER_SEQ):03d}")


class BreakoutFundExecutor:
    """OrderExecutionPort uyumlu fon executor."""

    def __init__(
        self,
        settings: "Settings",
        *,
        runtime_config: "RuntimeConfig | None" = None,
        position_repo: "SqlitePositionRepository | None" = None,
        daily_risk: "DailyRiskTracker | None" = None,
        client: object | None = None,
        remote_jobs: object | None = None,
    ) -> None:
        self._settings = settings
        self._runtime = runtime_config
        self._position_repo = position_repo
        self._daily_risk = daily_risk
        self._client = client  # geri uyumluluk; live'da kullanılmaz
        self._remote_jobs = remote_jobs

    def _mode(self) -> str:
        m = (getattr(self._settings, "breakout_mode", None) or "paper").strip().lower()
        return m if m in _VALID_MODES else "paper"

    def _jobs(self):
        if self._remote_jobs is not None:
            return self._remote_jobs
        from indicator_bot.infrastructure.fund.remote_jobs import FundRemoteJobRepository

        db = getattr(self._settings, "db_path", None) or "./data/bot.db"
        self._remote_jobs = FundRemoteJobRepository(Path(db))
        return self._remote_jobs

    def _fund_risk_r(self) -> float:
        if self._runtime is not None:
            try:
                return float(self._runtime.get().get("fund_risk_r", 1.0))
            except Exception:  # noqa: BLE001
                pass
        return 1.0

    def _paper_balance(self) -> float:
        if self._runtime is not None:
            try:
                v = float(self._runtime.get().get("fund_paper_balance_usdt", 0) or 0)
                if v > 0:
                    return v
            except Exception:  # noqa: BLE001
                pass
        return float(getattr(self._settings, "fund_paper_balance_usdt", 10_000.0) or 10_000.0)

    def _default_risk_yuzde(self) -> float:
        if self._runtime is not None:
            try:
                return float(self._runtime.get().get("default_risk_yuzde", 1.0))
            except Exception:  # noqa: BLE001
                pass
        return 1.0

    def place_market_order(self, signal: Signal) -> OrderExecutionResult:
        return self.place_limit_order(signal)

    def place_limit_order(self, signal: Signal) -> OrderExecutionResult:
        symbol = tradingview_to_binance_symbol(signal.symbol_tv, self._settings)
        fund_r = self._fund_risk_r()
        allowed_syms = None
        if self._runtime is not None:
            raw = self._runtime.get().get("fund_symbols")
            if isinstance(raw, list) and raw:
                allowed_syms = [str(x) for x in raw]

        max_open = 3
        if self._runtime is not None:
            try:
                max_open = int(self._runtime.get().get("fund_max_open_positions", 3))
            except (TypeError, ValueError):
                max_open = 3
        max_open = max(1, min(10, max_open))

        rules = evaluate_fund_rules(
            signal,
            fund_risk_r=fund_r,
            daily_risk=self._daily_risk,
            position_repo=self._position_repo,
            allowed_symbols=allowed_syms,
            symbol_binance=symbol,
            max_positions=max_open,
        )
        if not rules.ok:
            logger.info("Fon kural engeli: %s — %s", symbol, rules.error)
            return OrderExecutionResult(
                ok=True,
                skipped=True,
                symbol_binance=symbol,
                error=rules.error,
            )

        qty, entry, stop, tp, size_err = size_fund_position(
            signal,
            balance_usdt=self._paper_balance(),
            fund_risk_r=fund_r,
            default_risk_yuzde=self._default_risk_yuzde(),
        )
        if size_err or qty is None or entry is None:
            return OrderExecutionResult(
                ok=True,
                skipped=True,
                symbol_binance=symbol,
                error=f"Fon boyutlandırma: {size_err}",
            )

        from indicator_bot.infrastructure.fund.sizing import cap_fund_qty, round_fund_qty

        bal = self._paper_balance()
        max_not = None
        if self._runtime is not None:
            try:
                max_not = float(self._runtime.get().get("fund_max_notional_usdt") or 0)
            except (TypeError, ValueError):
                max_not = None
            if max_not is not None and max_not <= 0:
                max_not = None
        qty = cap_fund_qty(
            float(qty), float(entry), balance_usdt=bal, max_notional_usdt=max_not
        )
        qty = round_fund_qty(qty, float(entry))

        wait_secs = timeframe_wait_seconds(signal.timeframe)
        expires = datetime.now(timezone.utc) + timedelta(seconds=wait_secs)
        expires_iso = expires.isoformat()
        planned = planned_r_value(entry, stop, tp)
        mode = self._mode()

        if mode == "live":
            from indicator_bot.infrastructure.fund.session_watch import (
                fund_session_allows_orders,
            )

            if not fund_session_allows_orders(self._settings):
                logger.info("Fon live atlandı — Breakout oturumu kapalı: %s", symbol)
                return OrderExecutionResult(
                    ok=True,
                    skipped=True,
                    symbol_binance=symbol,
                    error="Breakout oturumu kapalı — Telegram'daki ekran sayısını mailden işaretle",
                )
            return self._place_live(
                signal=signal,
                symbol=symbol,
                qty=qty,
                entry=entry,
                stop=stop,
                tp=tp,
                planned=planned,
                expires_iso=expires_iso,
            )

        if mode == "remote":
            return self._place_remote(
                signal=signal,
                symbol=symbol,
                qty=qty,
                entry=entry,
                stop=stop,
                tp=tp,
                planned=planned,
                expires_iso=expires_iso,
            )

        paper_oid = _next_paper_order_id()
        logger.info(
            "Fon PAPER limit: %s %s qty=%s @%s stop=%s tp=%s oid=%s expires=%s",
            symbol, signal.side.value, qty, entry, stop, tp, paper_oid, expires_iso,
        )
        return OrderExecutionResult(
            ok=True,
            order=paper_oid,
            volume=qty,
            symbol_binance=symbol,
            entry_price=entry,
            stop_price=stop,
            tp_price=tp,
            pending=True,
            entry_mode="limit",
            planned_r=planned,
            limit_expires_at=expires_iso,
        )

    def _place_remote(
        self,
        *,
        signal: Signal,
        symbol: str,
        qty: float,
        entry: float,
        stop: float | None,
        tp: float | None,
        planned: float | None,
        expires_iso: str,
    ) -> OrderExecutionResult:
        client_oid = _next_paper_order_id()
        job_id = self._jobs().enqueue(
            action="place_limit",
            payload={
                "symbol": symbol,
                "side": signal.side.value,
                "price": float(entry),
                "qty": float(qty),
                "stop": float(stop) if stop is not None else None,
                "tp": float(tp) if tp is not None else None,
                "client_order_id": client_oid,
                "timeframe": signal.timeframe,
                # Worker offline iken GTD sonrası job basılmasın (job #10 bug).
                "expires_at": expires_iso,
            },
        )
        logger.info(
            "Fon REMOTE kuyruk #%s: %s %s qty=%s @%s (PC worker bekleniyor)",
            job_id,
            symbol,
            signal.side.value,
            qty,
            entry,
        )
        return OrderExecutionResult(
            ok=True,
            order=client_oid,
            volume=qty,
            symbol_binance=symbol,
            entry_price=entry,
            stop_price=stop,
            tp_price=tp,
            pending=True,
            entry_mode="limit",
            planned_r=planned,
            limit_expires_at=expires_iso,
        )

    def _place_live(
        self,
        *,
        signal: Signal,
        symbol: str,
        qty: float,
        entry: float,
        stop: float | None,
        tp: float | None,
        planned: float | None,
        expires_iso: str,
    ) -> OrderExecutionResult:
        from indicator_bot.infrastructure.fund.playwright_orders import (
            place_limit_via_playwright,
        )

        try:
            oid = place_limit_via_playwright(
                self._settings,
                symbol=symbol,
                side=signal.side.value,
                price=float(entry),
                qty=float(qty),
                stop=float(stop) if stop is not None else None,
                tp=float(tp) if tp is not None else None,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Fon LIVE Playwright limit hatası")
            return OrderExecutionResult(
                ok=False,
                symbol_binance=symbol,
                error=f"Breakout Playwright limit: {exc}",
            )

        return OrderExecutionResult(
            ok=True,
            order=oid,
            volume=qty,
            symbol_binance=symbol,
            entry_price=entry,
            stop_price=stop,
            tp_price=tp,
            pending=True,
            entry_mode="limit",
            planned_r=planned,
            limit_expires_at=expires_iso,
        )

    def cancel_limit_entry(
        self, symbol: str, order_id: int
    ) -> tuple[bool, str | None]:
        mode = self._mode()
        if mode == "paper":
            return True, None
        if mode == "remote":
            try:
                self._jobs().enqueue(
                    action="cancel_limit",
                    payload={"symbol": symbol, "order_id": int(order_id)},
                )
                return True, None
            except Exception as exc:  # noqa: BLE001
                return False, str(exc)
        if int(order_id) < 0:
            return True, None
        try:
            from indicator_bot.infrastructure.fund.playwright_orders import (
                cancel_limits_via_playwright,
            )

            cancel_limits_via_playwright(self._settings, symbol=symbol)
            return True, None
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

    def close_open_position(
        self, symbol: str, *, side: str, qty: float | None = None
    ) -> tuple[bool, float | None, str | None]:
        mode = self._mode()
        if mode == "paper":
            return True, None, None
        if qty is None or qty <= 0:
            return False, None, "miktar gerekli"
        if mode == "remote":
            try:
                self._jobs().enqueue(
                    action="close_position",
                    payload={"symbol": symbol, "side": side, "qty": float(qty)},
                )
                return True, None, None
            except Exception as exc:  # noqa: BLE001
                return False, None, str(exc)
        try:
            from indicator_bot.infrastructure.fund.playwright_orders import (
                close_position_via_playwright,
            )

            close_position_via_playwright(
                self._settings, symbol=symbol, side=side, qty=float(qty)
            )
            return True, None, None
        except Exception as exc:  # noqa: BLE001
            return False, None, str(exc)


FundStubOrderExecutor = BreakoutFundExecutor
