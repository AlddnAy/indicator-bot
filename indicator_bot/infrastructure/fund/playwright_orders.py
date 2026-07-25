"""
Breakout Terminal — canlı LIMIT / iptal / kapat (Playwright).

Thread-safe: aynı anda tek browser oturumu (webhook + panel çakışmasın).
Oturum: data/breakout_storage_state.json (session_login ile üretilir).
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()


def _data_dir(settings: Any) -> Path:
    db = getattr(settings, "db_path", None) or "./data/bot.db"
    if db in (":memory:", ""):
        return Path("./data")
    return Path(db).resolve().parent


def _fmt_num(v: float | int | str) -> str:
    """UI input için sade sayı metni."""
    if isinstance(v, str):
        return v.strip()
    f = float(v)
    if abs(f - int(f)) < 1e-12:
        return str(int(f))
    s = f"{f:.10f}".rstrip("0").rstrip(".")
    return s or "0"


def _next_live_order_id() -> int:
    """UI'dan gerçek id alınamaz — pozitif sentetik id (paper negatif)."""
    return int(f"{int(time.time()) % 1_000_000_000}{int(time.time() * 1000) % 1000:03d}") % (10**9 - 1) + 1


def _headless(settings: Any) -> bool:
    env = (os.environ.get("BREAKOUT_PLAYWRIGHT_HEADLESS") or "true").strip().lower()
    return env not in ("0", "false", "no")


def _watch_headless(settings: Any) -> bool:
    """
    Canlı sync + watchlist — varsayılan arka plan (pencere yok).
    Emir basma ayrı: BREAKOUT_PLAYWRIGHT_HEADLESS.
    """
    env = (os.environ.get("BREAKOUT_WATCH_HEADLESS") or "true").strip().lower()
    return env not in ("0", "false", "no")


def _watch_headed_fallback_enabled() -> bool:
    """Headless Cloudflare'de takılırsa görünür tarayıcı dene (varsayılan kapalı)."""
    env = (os.environ.get("BREAKOUT_WATCH_HEADED_FALLBACK") or "false").strip().lower()
    return env in ("1", "true", "yes")


def _open_trade_page(page: Any, context: Any, settings: Any, symbol: str, shots: Path):
    from indicator_bot.infrastructure.fund.playwright_terminal import (
        _normalize_wallet_id,  # noqa: PLC2701 — wallet formatı
        ensure_terminal_open,
        goto_trade_pair,
        trade_url_for,
        wait_for_terminal_trade_ui,
        wait_through_cloudflare,
    )

    wallet = (os.environ.get("BREAKOUT_WALLET_ID") or "").strip()
    if not wallet:
        wallet = (getattr(settings, "breakout_wallet_id", None) or "").strip()

    def _open_via_url(wid: str) -> Any:
        url = trade_url_for(_normalize_wallet_id(wid), symbol)
        logger.info("Playwright trade URL: %s", url)
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        wait_through_cloudflare(page, timeout_ms=90_000)
        wait_for_terminal_trade_ui(page, timeout_ms=120_000)
        return page

    if wallet:
        try:
            return _open_via_url(wallet)
        except TimeoutError:
            logger.warning(
                "Trade URL emir formu yüklemedi (wallet=%s) — dashboard yolu denenecek",
                wallet,
            )

    page.goto(
        "https://portal.breakoutprop.com/app/dashboard",
        wait_until="domcontentloaded",
    )
    page.wait_for_timeout(2000)
    if "sign-in" in (page.url or "").lower():
        raise RuntimeError(
            "Breakout oturumu düşmüş (sign-in). "
            "python scripts/breakout_session_login.py --imap-auto"
        )
    trade = ensure_terminal_open(page, context, shots_dir=shots)
    goto_trade_pair(trade, symbol)
    wait_for_terminal_trade_ui(trade, timeout_ms=90_000)
    return trade


def _open_terminal_for_scan(
    page: Any, context: Any, settings: Any, symbol: str, shots: Path
):
    """
    Pozisyon / watchlist taraması — emir formu (Al/Limit) beklemez.
    Order form layout bozuk olsa bile açık pozisyon listesi okunabilir.
    """
    from indicator_bot.infrastructure.fund.playwright_terminal import (
        _normalize_wallet_id,  # noqa: PLC2701
        _wallet_from_trade_url,
        ensure_terminal_open,
        trade_url_for,
        wait_for_terminal_positions_ui,
        wait_through_cloudflare,
    )

    wallet = (os.environ.get("BREAKOUT_WALLET_ID") or "").strip()
    if not wallet:
        wallet = (getattr(settings, "breakout_wallet_id", None) or "").strip()

    def _open_via_url(wid: str) -> Any:
        url = trade_url_for(_normalize_wallet_id(wid), symbol)
        logger.info("Playwright scan URL: %s", url)
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(2000)
        wait_through_cloudflare(page, timeout_ms=90_000)
        wait_for_terminal_positions_ui(page, timeout_ms=60_000)
        return page

    if wallet:
        try:
            return _open_via_url(wallet)
        except TimeoutError:
            logger.warning(
                "Scan URL pozisyon UI yüklemedi (wallet=%s) — dashboard yolu denenecek",
                wallet,
            )

    page.goto(
        "https://portal.breakoutprop.com/app/dashboard",
        wait_until="domcontentloaded",
    )
    page.wait_for_timeout(2000)
    if "sign-in" in (page.url or "").lower():
        raise RuntimeError(
            "Breakout oturumu düşmüş (sign-in). "
            "python scripts/breakout_session_login.py --imap-auto"
        )
    trade = ensure_terminal_open(page, context, shots_dir=shots)
    w = _wallet_from_trade_url(trade.url or "") or _normalize_wallet_id(wallet)
    if not w:
        raise RuntimeError("Wallet ID yok — BREAKOUT_WALLET_ID gerekli.")
    target = trade_url_for(w, symbol)
    if (trade.url or "").rstrip("/").lower() != target.rstrip("/").lower():
        trade.goto(target, wait_until="domcontentloaded")
        trade.wait_for_timeout(2000)
    wait_through_cloudflare(trade, timeout_ms=60_000)
    wait_for_terminal_positions_ui(trade, timeout_ms=60_000)
    return trade


def run_panel_connectivity_test(
    settings: Any,
    *,
    symbol: str = "DOGEUSDT",
    side: str = "LONG",
    price: float = 0.01,
    qty: float = 10.0,
    cancel_after: bool = True,
) -> dict[str, Any]:
    """
    Panel 'Fund test' butonu: mini LIMIT at → (varsayılan) hemen iptal.

    Aynı browser oturumunda place+cancel — Cloudflare/UI açılışını bir kez yapar.
    Fiyat bilerek düşük (LONG @0.01) tutulur; dolmasın.
    """
    from playwright.sync_api import sync_playwright

    from indicator_bot.infrastructure.fund.playwright_terminal import (
        default_paths,
        ensure_dirs,
        launch_browser,
        place_test_limit,
        save_storage,
        shot,
        storage_exists,
    )

    data_dir = _data_dir(settings)
    paths = default_paths(data_dir)
    ensure_dirs(paths)
    if not storage_exists(paths["storage"]):
        raise RuntimeError(
            "Breakout oturumu yok — önce scripts/breakout_session_login.py "
            "--email-confirm ile giriş yap."
        )

    price_s = _fmt_num(price)
    qty_s = _fmt_num(qty)
    oid = _next_live_order_id()
    cancelled = 0

    with _LOCK:
        with sync_playwright() as p:
            browser, context, page = launch_browser(
                p,
                headless=_headless(settings),
                storage_path=paths["storage"],
                settings=settings,
            )
            try:
                trade = _open_trade_page(
                    page, context, settings, symbol, paths["shots"]
                )
                # place_test_limit sembol/side/limit/fill/submit(+cancel) yapar
                place_test_limit(
                    trade,
                    symbol=symbol,
                    side=side,
                    price=price_s,
                    qty=qty_s,
                    shots_dir=paths["shots"],
                    cancel_after=cancel_after,
                )
                if cancel_after:
                    cancelled = 1  # place_test_limit zaten cancel_open_orders çağırır
                save_storage(context, paths["storage"])
                logger.info(
                    "Panel Fund test OK %s %s qty=%s @%s cancel=%s",
                    symbol,
                    side,
                    qty_s,
                    price_s,
                    cancel_after,
                )
                return {
                    "ok": True,
                    "symbol": symbol,
                    "side": side,
                    "price": float(price),
                    "qty": float(qty),
                    "order_id": oid,
                    "cancelled": bool(cancel_after),
                    "cancelled_count": cancelled,
                    "message": (
                        f"LIMIT OK: {side} {symbol} {qty_s} @ {price_s}"
                        + (" — iptal edildi." if cancel_after else " — açık bırakıldı.")
                    ),
                }
            except Exception:
                try:
                    shot(page, paths["shots"], "panel_test_error")
                except Exception:  # noqa: BLE001
                    pass
                raise
            finally:
                browser.close()


def place_market_via_playwright(
    settings: Any,
    *,
    symbol: str,
    side: str,
    qty: float,
) -> int:
    """
    Terminal UI üzerinden MARKET emir.
    Returns: sentetik order id (>0).
    """
    from playwright.sync_api import sync_playwright

    from indicator_bot.infrastructure.fund.playwright_terminal import (
        default_paths,
        dismiss_blocking_overlays,
        ensure_dirs,
        launch_browser,
        select_symbol,
        set_side,
        shot,
        storage_exists,
        submit_order,
    )

    data_dir = _data_dir(settings)
    paths = default_paths(data_dir)
    ensure_dirs(paths)
    if not storage_exists(paths["storage"]):
        raise RuntimeError(
            "Breakout storage yok — scripts/breakout_session_login.py --email-confirm"
        )

    qty_s = _fmt_num(qty)
    oid = _next_live_order_id()

    with _LOCK:
        with sync_playwright() as p:
            browser, context, page = launch_browser(
                p,
                headless=_headless(settings),
                storage_path=paths["storage"],
                settings=settings,
            )
            try:
                trade = _open_trade_page(
                    page, context, settings, symbol, paths["shots"]
                )
                dismiss_blocking_overlays(trade)
                select_symbol(trade, symbol)
                dismiss_blocking_overlays(trade)
                set_side(trade, side)
                _try_set_market(trade)
                dismiss_blocking_overlays(trade)
                _fill_qty_only(trade, qty_s)
                shot(trade, paths["shots"], "live_mkt_filled")
                dismiss_blocking_overlays(trade)
                submit_order(trade, side)
                shot(trade, paths["shots"], "live_mkt_submitted")
                from indicator_bot.infrastructure.fund.playwright_terminal import (
                    save_storage,
                )

                save_storage(context, paths["storage"])
                logger.info(
                    "Playwright MARKET OK %s %s qty=%s oid=%s",
                    symbol,
                    side,
                    qty_s,
                    oid,
                )
                return oid
            except Exception:
                try:
                    shot(page, paths["shots"], "live_mkt_error")
                except Exception:  # noqa: BLE001
                    pass
                raise
            finally:
                browser.close()


def place_limit_via_playwright(
    settings: Any,
    *,
    symbol: str,
    side: str,
    price: float,
    qty: float,
    stop: float | None = None,
    tp: float | None = None,
    wait_fill_seconds: float = 90.0,
    wait_for_fill: bool = True,
) -> int:
    """
    Terminal UI üzerinden LIMIT aç.
    wait_for_fill=True iken fill sonrası TP/SL zorunlu (doğrulanamazsa hata).
    wait_for_fill=False → sadece limit bas, hemen dön (fill/TP-SL ayrı izlenir).
    Returns: sentetik order id (>0).
    """
    from playwright.sync_api import sync_playwright

    from indicator_bot.infrastructure.fund.playwright_terminal import (
        default_paths,
        dismiss_blocking_overlays,
        ensure_dirs,
        fill_limit_price_qty,
        fill_order_form_tpsl,
        launch_browser,
        save_storage,
        select_symbol,
        set_order_type_limit,
        set_side,
        shot,
        storage_exists,
        submit_order,
        wait_for_terminal_trade_ui,
    )
    from indicator_bot.infrastructure.fund.tpsl_ui import (
        dismiss_position_detail,
        ensure_position_protected,
        wait_position_row,
    )

    data_dir = _data_dir(settings)
    paths = default_paths(data_dir)
    ensure_dirs(paths)
    if not storage_exists(paths["storage"]):
        raise RuntimeError(
            "Breakout storage yok — scripts/breakout_session_login.py --email-confirm"
        )

    price_s = _fmt_num(price)
    qty_s = _fmt_num(qty)
    oid = _next_live_order_id()
    need_protect = wait_for_fill and (stop is not None or tp is not None)

    with _LOCK:
        with sync_playwright() as p:
            browser, context, page = launch_browser(
                p,
                headless=_headless(settings),
                storage_path=paths["storage"],
                settings=settings,
            )
            try:
                trade = _open_trade_page(
                    page, context, settings, symbol, paths["shots"]
                )
                dismiss_blocking_overlays(trade)
                dismiss_position_detail(trade)
                select_symbol(trade, symbol)
                dismiss_blocking_overlays(trade)
                set_side(trade, side)
                set_order_type_limit(trade)
                fill_limit_price_qty(trade, price=price_s, qty=qty_s)
                if stop is not None or tp is not None:
                    fill_order_form_tpsl(trade, stop=stop, tp=tp)
                shot(trade, paths["shots"], "live_filled")
                dismiss_blocking_overlays(trade)
                dismiss_position_detail(trade)
                submit_order(trade, side)
                shot(trade, paths["shots"], "live_submitted")

                tpsl_out: dict[str, Any] | None = None
                if need_protect:
                    filled = wait_position_row(
                        trade,
                        symbol=symbol,
                        side=side,
                        timeout_s=wait_fill_seconds,
                    )
                    if not filled:
                        save_storage(context, paths["storage"])
                        raise RuntimeError(
                            f"LIMIT fill olmadı / TP-SL konamadı ({symbol} {side}). "
                            "Açık limit Breakout'ta kontrol et."
                        )
                    tpsl_out = ensure_position_protected(
                        trade,
                        symbol=symbol,
                        side=side,
                        stop=stop,
                        tp=tp,
                        attempts=3,
                    )
                    logger.info(
                        "Playwright TP/SL after fill %s: %s", symbol, tpsl_out
                    )
                    if not tpsl_out.get("verified"):
                        try:
                            close_side = (
                                "SHORT"
                                if str(side).upper() in ("LONG", "BUY", "AL")
                                else "LONG"
                            )
                            dismiss_position_detail(trade)
                            set_side(trade, close_side)
                            _try_set_market(trade)
                            _fill_qty_only(trade, qty_s)
                            submit_order(trade, close_side)
                            logger.error(
                                "TP/SL yok — acil close denendi %s %s",
                                symbol,
                                close_side,
                            )
                        except Exception as close_exc:  # noqa: BLE001
                            logger.exception(
                                "Acil close da başarısız: %s", close_exc
                            )
                        save_storage(context, paths["storage"])
                        raise RuntimeError(
                            f"TP/SL Breakout'ta doğrulanamadı ({symbol}): "
                            f"{tpsl_out.get('note')}. Kapatma denendi."
                        )

                save_storage(context, paths["storage"])
                logger.info(
                    "Playwright LIMIT OK %s %s qty=%s @%s oid=%s tpsl=%s",
                    symbol,
                    side,
                    qty_s,
                    price_s,
                    oid,
                    tpsl_out,
                )
                return oid
            except Exception:
                try:
                    shot(page, paths["shots"], "live_error")
                except Exception:  # noqa: BLE001
                    pass
                raise
            finally:
                browser.close()

def cancel_limits_via_playwright(settings: Any, *, symbol: str | None = None) -> int:
    """Açık limit emirlerini UI'dan iptal et. Returns: iptal sayısı (tahmini)."""
    from playwright.sync_api import sync_playwright

    from indicator_bot.infrastructure.fund.playwright_terminal import (
        cancel_open_orders,
        default_paths,
        ensure_dirs,
        launch_browser,
        save_storage,
        select_symbol,
        storage_exists,
    )

    data_dir = _data_dir(settings)
    paths = default_paths(data_dir)
    ensure_dirs(paths)
    if not storage_exists(paths["storage"]):
        raise RuntimeError("Breakout storage yok — iptal edilemedi")

    with _LOCK:
        with sync_playwright() as p:
            browser, context, page = launch_browser(
                p,
                headless=_headless(settings),
                storage_path=paths["storage"],
                settings=settings,
            )
            try:
                trade = _open_trade_page(
                    page, context, settings, symbol or "DOGE", paths["shots"]
                )
                if symbol:
                    select_symbol(trade, symbol)
                n = cancel_open_orders(trade)
                save_storage(context, paths["storage"])
                return n
            finally:
                browser.close()


def close_position_via_playwright(
    settings: Any,
    *,
    symbol: str,
    side: str,
    qty: float,
) -> None:
    """
    Açık pozisyonu ters LIMIT/market ile kapatmaya çalış.
    Breakout UI: ters yön + miktar — mümkünse Market.
    Basit yol: ters side LIMIT çok agresif fiyat yerine emir formu Market.
    """
    from playwright.sync_api import sync_playwright

    from indicator_bot.infrastructure.fund.playwright_terminal import (
        default_paths,
        ensure_dirs,
        fill_limit_price_qty,
        launch_browser,
        save_storage,
        select_symbol,
        set_side,
        storage_exists,
        submit_order,
    )

    data_dir = _data_dir(settings)
    paths = default_paths(data_dir)
    ensure_dirs(paths)
    if not storage_exists(paths["storage"]):
        raise RuntimeError("Breakout storage yok — kapatılamadı")

    # Ters yön: LONG pozisyon → Sat/SHORT ile kapat
    side_u = side.upper()
    close_side = "SHORT" if side_u in ("LONG", "BUY", "AL") else "LONG"

    with _LOCK:
        with sync_playwright() as p:
            browser, context, page = launch_browser(
                p,
                headless=_headless(settings),
                storage_path=paths["storage"],
                settings=settings,
            )
            try:
                trade = _open_trade_page(
                    page, context, settings, symbol, paths["shots"]
                )
                select_symbol(trade, symbol)
                # Market tercih
                _try_set_market(trade)
                set_side(trade, close_side)
                # Miktar — market'te fiyat gerekmeyebilir; yine de doldur
                _fill_qty_only(trade, _fmt_num(qty))
                submit_order(trade, close_side)
                save_storage(context, paths["storage"])
                logger.info(
                    "Playwright close %s open_side=%s close_side=%s qty=%s",
                    symbol,
                    side,
                    close_side,
                    qty,
                )
            finally:
                browser.close()


def try_protect_watch_items(
    settings: Any,
    items: list[dict[str, Any]],
    *,
    row_timeout_s: float = 8.0,
) -> list[dict[str, Any]]:
    """
    Watchlist maddelerini tek Playwright oturumunda tara.
    Fill + TP/SL doğrulandıysa item'a ``done=True`` ekler.
    """
    if not items:
        return []

    from playwright.sync_api import sync_playwright

    from indicator_bot.infrastructure.fund.playwright_terminal import (
        default_paths,
        dismiss_blocking_overlays,
        ensure_dirs,
        launch_browser,
        save_storage,
        select_symbol,
        shot,
        storage_exists,
    )
    from indicator_bot.infrastructure.fund.tpsl_ui import (
        dismiss_position_detail,
        ensure_position_protected,
        position_has_full_tpsl,
        wait_position_row,
    )

    data_dir = _data_dir(settings)
    paths = default_paths(data_dir)
    ensure_dirs(paths)
    if not storage_exists(paths["storage"]):
        raise RuntimeError("Breakout storage yok")

    results: list[dict[str, Any]] = [dict(it) for it in items]
    first_sym = str(results[0].get("symbol") or "DOGEUSDT")

    with _LOCK:
        with sync_playwright() as p:
            browser, context, page = launch_browser(
                p,
                headless=_watch_headless(settings),
                storage_path=paths["storage"],
                settings=settings,
            )
            try:
                trade = _open_terminal_for_scan(
                    page, context, settings, first_sym, paths["shots"]
                )
                dismiss_blocking_overlays(trade)
                dismiss_position_detail(trade)

                for idx, it in enumerate(results):
                    sym = str(it.get("symbol") or "")
                    side = str(it.get("side") or "LONG")
                    stop = float(it["stop"])
                    tp = float(it["tp"])
                    if idx > 0 or sym != first_sym:
                        select_symbol(trade, sym)
                        dismiss_blocking_overlays(trade)
                        dismiss_position_detail(trade)
                    if position_has_full_tpsl(trade, symbol=sym, side=side):
                        it["filled"] = True
                        it["done"] = True
                        it["tpsl_verified"] = True
                        it["note"] = "already protected"
                        continue
                    filled = wait_position_row(
                        trade,
                        symbol=sym,
                        side=side,
                        timeout_s=row_timeout_s,
                    )
                    if not filled:
                        it["filled"] = False
                        it["done"] = False
                        it["note"] = "limit not filled yet"
                        continue
                    it["filled"] = True
                    logger.info("Watchlist fill detected %s %s — TP/SL", sym, side)
                    tpsl = ensure_position_protected(
                        trade,
                        symbol=sym,
                        side=side,
                        stop=stop,
                        tp=tp,
                        attempts=3,
                    )
                    verified = bool(
                        tpsl.get("verified")
                        or position_has_full_tpsl(trade, symbol=sym, side=side)
                    )
                    it["done"] = verified
                    it["tpsl_verified"] = verified
                    it["tpsl"] = tpsl
                    it["note"] = tpsl.get("note") or ""
                    if verified:
                        shot(trade, paths["shots"], f"watch_ok_{sym}")
                    else:
                        shot(trade, paths["shots"], f"watch_fail_{sym}")

                save_storage(context, paths["storage"])
                return results
            except Exception:
                try:
                    shot(page, paths["shots"], "watch_error")
                except Exception:  # noqa: BLE001
                    pass
                raise
            finally:
                browser.close()


def check_fund_open_on_breakout(
    settings: Any,
    checks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    DB'deki fund OPEN kayıtları Breakout'ta hâlâ açık mı?

    checks: [{position_id, symbol, side}, ...]
    Returns: aynı liste + still_open: bool
    """
    if not checks:
        return []

    from playwright.sync_api import sync_playwright

    from indicator_bot.infrastructure.fund.playwright_terminal import (
        default_paths,
        dismiss_blocking_overlays,
        ensure_dirs,
        launch_browser,
        save_storage,
        storage_exists,
    )
    from indicator_bot.infrastructure.fund.tpsl_ui import (
        dismiss_position_detail,
        list_open_positions_on_page,
    )

    data_dir = _data_dir(settings)
    paths = default_paths(data_dir)
    ensure_dirs(paths)
    if not storage_exists(paths["storage"]):
        raise RuntimeError("Breakout storage yok")

    results = [dict(c) for c in checks]
    first_sym = str(results[0].get("symbol") or "DOGEUSDT")

    with _LOCK:
        with sync_playwright() as p:
            browser, context, page = launch_browser(
                p,
                headless=_watch_headless(settings),
                storage_path=paths["storage"],
                settings=settings,
            )
            try:
                trade = _open_terminal_for_scan(
                    page, context, settings, first_sym, paths["shots"]
                )
                dismiss_blocking_overlays(trade)
                dismiss_position_detail(trade)
                visible = list_open_positions_on_page(trade)

                for it in results:
                    sym = str(it.get("symbol") or "")
                    side = str(it.get("side") or "LONG").upper()
                    it["still_open"] = (sym, side) in visible

                save_storage(context, paths["storage"])
                return results
            finally:
                browser.close()


def scan_breakout_live_snapshot(settings: Any) -> dict[str, Any]:
    """
    Breakout Terminal canlı özet: cüzdan + açık pozisyon detayları.
    Worker → sunucu panel senkronu için.
    Headless Cloudflare'de takılırsa BREAKOUT_WATCH_HEADED_FALLBACK=1 ise bir kez headed dener.
    """
    from datetime import datetime, timezone

    last_err: Exception | None = None
    headless_modes = [_watch_headless(settings)]
    if headless_modes[0] and _watch_headed_fallback_enabled():
        headless_modes.append(False)
    for headless in headless_modes:
        try:
            snap = _scan_breakout_live_snapshot_once(settings, headless=headless)
            if not headless and _watch_headless(settings):
                logger.info("Canlı sync headed modda başarılı (headless Cloudflare)")
            return snap
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            low = str(exc).lower()
            if headless and any(k in low for k in ("cloudflare", "bot koruması")):
                logger.warning(
                    "Headless canlı sync Cloudflare — headed ile tekrar denenecek"
                )
                continue
            raise
    if last_err is not None:
        raise last_err
    raise RuntimeError("Breakout canlı sync başarısız")


def _scan_breakout_live_snapshot_once(
    settings: Any,
    *,
    headless: bool,
) -> dict[str, Any]:
    from datetime import datetime, timezone

    from playwright.sync_api import sync_playwright

    from indicator_bot.infrastructure.fund.playwright_terminal import (
        default_paths,
        dismiss_blocking_overlays,
        ensure_dirs,
        launch_browser,
        save_storage,
        storage_exists,
    )
    from indicator_bot.infrastructure.fund.tpsl_ui import (
        dismiss_position_detail,
        list_open_positions_detailed,
        read_terminal_wallet_summary,
    )

    data_dir = _data_dir(settings)
    paths = default_paths(data_dir)
    ensure_dirs(paths)
    if not storage_exists(paths["storage"]):
        raise RuntimeError("Breakout storage yok")

    with _LOCK:
        with sync_playwright() as p:
            browser, context, page = launch_browser(
                p,
                headless=headless,
                storage_path=paths["storage"],
                settings=settings,
            )
            try:
                trade = _open_terminal_for_scan(
                    page, context, settings, "DOGEUSDT", paths["shots"]
                )
                dismiss_blocking_overlays(trade)
                dismiss_position_detail(trade)
                wallet = read_terminal_wallet_summary(trade)
                positions = list_open_positions_detailed(trade)
                save_storage(context, paths["storage"])
                return {
                    "ok": True,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "wallet": wallet,
                    "positions": positions,
                    "open_count": len(positions),
                }
            finally:
                browser.close()


def set_position_tpsl_via_playwright(
    settings: Any,
    *,
    symbol: str,
    stop: float | None = None,
    tp: float | None = None,
    side: str | None = None,
) -> dict[str, Any]:
    """Açık pozisyon: Ekle → Kar al (TP) / Zarar kes (SL) → Onayla."""
    from playwright.sync_api import sync_playwright

    from indicator_bot.infrastructure.fund.playwright_terminal import (
        default_paths,
        dismiss_blocking_overlays,
        ensure_dirs,
        launch_browser,
        save_storage,
        select_symbol,
        shot,
        storage_exists,
    )
    from indicator_bot.infrastructure.fund.tpsl_ui import (
        dismiss_position_detail,
        ensure_position_protected,
        set_tpsl_on_page,
        symbol_needle,
    )

    if stop is None and tp is None:
        raise ValueError("stop veya tp gerekli")

    data_dir = _data_dir(settings)
    paths = default_paths(data_dir)
    ensure_dirs(paths)
    if not storage_exists(paths["storage"]):
        raise RuntimeError("Breakout storage yok")

    needle = symbol_needle(symbol)

    with _LOCK:
        with sync_playwright() as p:
            browser, context, page = launch_browser(
                p,
                headless=_headless(settings),
                storage_path=paths["storage"],
                settings=settings,
            )
            try:
                trade = _open_trade_page(
                    page, context, settings, symbol, paths["shots"]
                )
                dismiss_blocking_overlays(trade)
                dismiss_position_detail(trade)
                select_symbol(trade, symbol)
                dismiss_blocking_overlays(trade)
                shot(trade, paths["shots"], f"tpsl_01_{needle}")
                out = set_tpsl_on_page(
                    trade, symbol=symbol, side=side, stop=stop, tp=tp, pct=None
                )
                if not out.get("verified"):
                    out = ensure_position_protected(
                        trade,
                        symbol=symbol,
                        side=side,
                        stop=stop,
                        tp=tp,
                        attempts=2,
                    )
                save_storage(context, paths["storage"])
                shot(trade, paths["shots"], f"tpsl_done_{needle}")
                logger.info("TP/SL set %s -> %s", symbol, out)
                return out
            except Exception:
                try:
                    shot(page, paths["shots"], f"tpsl_err_{needle}")
                except Exception:  # noqa: BLE001
                    pass
                raise
            finally:
                browser.close()


def _try_set_market(page: Any) -> None:
    """Emir tipi = Market/Piyasa."""
    from indicator_bot.infrastructure.fund.playwright_terminal import (
        dismiss_blocking_overlays,
    )

    dismiss_blocking_overlays(page)

    try:
        selected = page.locator(
            "[aria-selected='true'], [data-state='checked'], [data-state='on'], "
            "[class*='selected' i], [class*='active' i]"
        ).filter(has_text=re.compile(r"^(Market|Piyasa)$", re.I))
        if selected.count() > 0 and selected.first.is_visible():
            logger.info("Emir tipi zaten Market/Piyasa")
            return
    except Exception:  # noqa: BLE001
        pass

    for label in ("Emir tipi", "Order type", "Order Type", "Limit", "Market", "Piyasa"):
        loc = page.get_by_text(label, exact=False)
        try:
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click(timeout=2500)
                page.wait_for_timeout(250)
                break
        except Exception:  # noqa: BLE001
            continue

    dismiss_blocking_overlays(page)
    for name in ("Market", "Piyasa"):
        opt = page.get_by_role("option", name=re.compile(rf"^{name}$", re.I))
        try:
            if opt.count() > 0:
                opt.first.click(force=True)
                logger.info("Emir tipi %s (option)", name)
                return
        except Exception:  # noqa: BLE001
            pass
        txt = page.get_by_text(name, exact=True)
        try:
            if txt.count() > 0 and txt.first.is_visible():
                txt.first.click(force=True, timeout=3000)
                logger.info("Emir tipi %s", name)
                return
        except Exception:  # noqa: BLE001
            continue

    logger.warning("Market/Piyasa seçilemedi — form hâlâ Limit olabilir")


def _fill_qty_only(page: Any, qty: str) -> None:
    from indicator_bot.infrastructure.fund.playwright_terminal import (
        _fill_labeled_number,
    )

    if _fill_labeled_number(page, ("Miktar", "Amount", "Size", "Quantity"), qty):
        return
    inputs = page.locator(
        'form input[type="text"], form input[type="number"], '
        '[class*="order"] input, [class*="Order"] input'
    )
    if inputs.count() >= 1:
        # Market: genelde tek miktar kutusu veya 2. input
        idx = 1 if inputs.count() >= 2 else 0
        inputs.nth(idx).fill(str(qty))
