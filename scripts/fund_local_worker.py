#!/usr/bin/env python3
"""
Fon local worker — Breakout Playwright PC'de çalışır.

Sunucu (DigitalOcean): Binance + BREAKOUT_MODE=remote (kuyruk yazar).
Bu script (ev PC): kuyruktan iş alır → Breakout Terminal'de LIMIT,
fill olunca TP/SL (Mesdicator fiyatları; gerekirse %1.2 yedek). Limit hızlı basılır; fill/koruma
watchlist ile arka planda izlenir (kuyruk tıkanmaz).
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

WATCHLIST_PATH = ROOT / "data" / "fund_worker_watchlist.json"
WATCH_POLL_SEC = 30.0
CF_BACKOFF_SEC = 90.0
SESSION_PROBE_SEC = 180.0
SESSION_RETRY_SEC = 45.0
REAUTH_COOLDOWN_SEC = 300.0
_last_cf_backoff_until = 0.0
_last_session_probe = 0.0
_last_reauth_attempt = 0.0
_session_ok = True
WORKER_BUILD = "2026-03-24-positions"


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _http_json(
    method: str,
    url: str,
    *,
    token: str,
    body: dict[str, Any] | None = None,
    timeout: float = 60.0,
    retries: int = 3,
) -> dict[str, Any]:
    data = None
    headers = {
        "Accept": "application/json",
        "User-Agent": "indicator-bot-fund-worker/1.0",
        "ngrok-skip-browser-warning": "true",
        "X-Fund-Worker-Token": token,
    }
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    last_err: Exception | None = None
    for attempt in range(max(1, retries)):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(err_body) if err_body else {}
            except json.JSONDecodeError:
                parsed = {"error": err_body or str(exc)}
            parsed.setdefault("ok", False)
            parsed["_http_status"] = exc.code
            return parsed
        except (urllib.error.URLError, ConnectionResetError, OSError) as exc:
            last_err = exc
            if attempt + 1 < retries:
                time.sleep(min(2.0 * (attempt + 1), 6.0))
                continue
            break
    err_msg = str(last_err) if last_err else "bağlantı hatası"
    return {"ok": False, "error": err_msg, "_http_status": 0}


def _ensure_breakout_session(settings: Any, *, force: bool = False) -> bool:
    """Oturum düşmüşse breakout_session_login akışını senkron çalıştır."""
    global _last_session_probe, _session_ok

    now = time.time()
    if not force and _session_ok and now - _last_session_probe < SESSION_PROBE_SEC:
        return True

    from indicator_bot.infrastructure.fund.session_watch import (
        ensure_breakout_session_for_worker,
        is_breakout_session_error,
        read_session_status,
    )

    _last_session_probe = now
    ok = ensure_breakout_session_for_worker(settings, log=print, force=force)
    _session_ok = ok
    if not ok and not force:
        st = read_session_status(settings)
        if is_breakout_session_error(str(st.get("note") or "")):
            ok = ensure_breakout_session_for_worker(settings, log=print, force=True)
            _session_ok = ok
    return ok


def _is_true_session_drop(exc: BaseException | str) -> bool:
    """UI/CF geçici hatası değil, gerçek oturum düşmesi mi."""
    from indicator_bot.infrastructure.fund.session_watch import is_breakout_session_error

    low = str(exc).lower()
    if any(
        k in low
        for k in (
            "pozisyonlar sekmesi",
            "pozisyonlar/open positions",
            "emir formu",
            "buy/sell/limit",
            "cloudflare",
            "bot koruması",
            "asyncio loop",
        )
    ):
        return False
    return is_breakout_session_error(low)


def _maybe_reauth_from_error(settings: Any, exc: BaseException | str) -> bool:
    global _last_reauth_attempt, _session_ok

    if not _is_true_session_drop(exc):
        return False

    now = time.time()
    if now - _last_reauth_attempt < REAUTH_COOLDOWN_SEC:
        remain = int(REAUTH_COOLDOWN_SEC - (now - _last_reauth_attempt))
        print(f"… Reauth bekleme ({remain} sn) — terminal açıksa dokunulmuyor")
        return False

    print(f"! Oturum hatası algılandı: {exc}")
    _last_reauth_attempt = now
    ok = _ensure_breakout_session(settings, force=True)
    _session_ok = ok
    return ok


def _job_expired(payload: dict[str, Any], *, grace_sec: float = 120.0) -> str | None:
    """GTD dolmuş mu? grace_sec: biraz gecikmeyle gelen worker için tolerans."""
    from datetime import datetime, timezone

    exp_raw = payload.get("expires_at")
    if not exp_raw:
        return None
    try:
        exp = datetime.fromisoformat(str(exp_raw).replace("Z", "+00:00"))
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        if now >= exp:
            late = (now - exp).total_seconds()
            if late > grace_sec:
                return f"GTD/süresi dolmuş job — Breakout'a basılmadı (expires={exp.isoformat()})"
    except ValueError:
        pass
    return None


def _notify_pending_activate(
    server: str, token: str, item: dict[str, Any], *, tpsl_verified: bool
) -> dict[str, Any]:
    return _http_json(
        "POST",
        f"{server}/api/fund/pending/activate",
        token=token,
        body={
            "client_order_id": item.get("client_order_id"),
            "price": item.get("fill_price") or item.get("price"),
            "qty": item.get("qty"),
            "stop": item.get("stop"),
            "tp": item.get("tp"),
            "tpsl_verified": tpsl_verified,
        },
        timeout=30.0,
    )


def _notify_pending_cancel(
    server: str, token: str, item: dict[str, Any], *, reason: str
) -> dict[str, Any]:
    return _http_json(
        "POST",
        f"{server}/api/fund/pending/cancel",
        token=token,
        body={
            "client_order_id": item.get("client_order_id"),
            "reason": reason[:400],
        },
        timeout=30.0,
    )


def _process_watchlist(
    settings: Any,
    *,
    server: str,
    token: str,
) -> None:
    from indicator_bot.infrastructure.fund.playwright_orders import (
        cancel_limits_via_playwright,
        try_protect_watch_items,
    )
    from indicator_bot.infrastructure.fund.worker_watchlist import (
        clear_expires,
        is_expired,
        load_watchlist,
        save_watchlist,
    )

    items = load_watchlist(WATCHLIST_PATH)
    if not items:
        return

    syms = ", ".join(str(it.get("symbol", "?")) for it in items)
    print(f"↻ watchlist tarama ({len(items)}): {syms}")
    try:
        checked = try_protect_watch_items(settings, items, row_timeout_s=8.0)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        low = msg.lower()
        if any(
            k in low
            for k in (
                "emir formu",
                "buy/sell/limit",
                "pozisyonlar sekmesi",
                "cloudflare",
            )
        ):
            if _is_true_session_drop(exc):
                _maybe_reauth_from_error(settings, exc)
            else:
                print(f"! watchlist UI hatası (reauth yok): {exc}")
            return
        if _maybe_reauth_from_error(settings, exc):
            return
        print(f"! watchlist tarama hatası: {exc}")
        save_watchlist(items, WATCHLIST_PATH)
        return

    remaining: list[dict[str, Any]] = []
    for it in checked:
        sym = it.get("symbol", "?")
        note = str(it.get("note") or "")
        filled = bool(it.get("filled"))

        if filled:
            act = _notify_pending_activate(
                server, token, it, tpsl_verified=bool(it.get("tpsl_verified"))
            )
            if act.get("ok"):
                tag = " (DB geri açıldı)" if act.get("reactivated") else ""
                if it.get("tpsl_verified"):
                    print(f"✓ watchlist TP/SL OK {sym} → pozisyon OPEN{tag}")
                else:
                    print(f"◐ watchlist fill {sym} → OPEN (TP/SL bekleniyor){tag}")
            elif act.get("_http_status") != 404:
                print(f"! watchlist activate hata {sym}: {act}")

        if it.get("done") and it.get("tpsl_verified"):
            continue

        if is_expired(it) and not filled:
            print(f"⏱ watchlist GTD doldu {sym} — limit dolmadı, iptal")
            try:
                cancel_limits_via_playwright(settings, symbol=str(sym))
            except Exception as exc:  # noqa: BLE001
                print(f"  ! Breakout limit iptal hatası {sym}: {exc}")
            _notify_pending_cancel(
                server,
                token,
                it,
                reason=f"watchlist GTD doldu, limit dolmadı (expires={it.get('expires_at')})",
            )
            continue

        if is_expired(it) and filled:
            print(f"! {sym} GTD geçti ama pozisyon dolu — izlemeye devam")
            it = clear_expires(it)

        if note == "limit not filled yet":
            print(f"  … {sym} limit henüz dolmadı")
        elif filled and not it.get("tpsl_verified"):
            print(f"  … {sym} fill var, TP/SL henüz yok — tekrar denenecek")

        remaining.append(it)

    save_watchlist(remaining, WATCHLIST_PATH)


def _push_breakout_live_sync(
    settings: Any,
    *,
    server: str,
    token: str,
) -> list[dict[str, Any]] | None:
    """Breakout Terminal canlı özet → sunucu panel + DB upsert. Başarılıysa pozisyon listesi döner."""
    global _last_cf_backoff_until

    now = time.time()
    if now < _last_cf_backoff_until:
        remain = int(_last_cf_backoff_until - now)
        print(f"… CF bekleme ({remain} sn) — spam önleme")
        return None

    from indicator_bot.infrastructure.fund.playwright_orders import (
        scan_breakout_live_snapshot,
    )

    try:
        snap = scan_breakout_live_snapshot(settings)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        if any(k in msg.lower() for k in ("cloudflare", "emir formu", "pozisyonlar", "storage yok")):
            _last_cf_backoff_until = time.time() + CF_BACKOFF_SEC
            print(f"! Breakout canlı sync atlandı (Cloudflare/oturum): {exc}")
            if _is_true_session_drop(exc):
                _maybe_reauth_from_error(settings, exc)
                print(
                    f"  → {CF_BACKOFF_SEC:.0f} sn sonra tekrar. "
                    "Oturum otomatik yenileniyor (IMAP/email-confirm)."
                )
            else:
                print(f"  → {CF_BACKOFF_SEC:.0f} sn sonra tekrar (UI/CF — reauth yok).")
            return None
        if _maybe_reauth_from_error(settings, exc):
            return None
        print(f"! Breakout canlı sync hatası: {exc}")
        return None

    _last_cf_backoff_until = 0.0
    global _session_ok
    _session_ok = True

    positions = snap.get("positions") or []
    resp = _http_json(
        "POST",
        f"{server}/api/fund/live/push",
        token=token,
        body=snap,
        timeout=60.0,
    )
    if not resp.get("ok"):
        print(f"! Breakout live push hata: {resp}")
        return None
    db = resp.get("db_sync") or {}
    n = len(positions)
    ins = db.get("inserted", 0)
    rea = db.get("reactivated", 0)
    if ins or rea:
        print(f"↻ Breakout canlı sync: {n} pozisyon (DB +{ins} geri_aç:{rea})")
    elif n:
        print(f"↻ Breakout canlı sync: {n} açık pozisyon")
    return positions


def _sync_fund_open_positions_from_live(
    live_positions: list[dict[str, Any]],
    *,
    server: str,
    token: str,
) -> None:
    """Canlı sync sonucuna göre DB'de artık Breakout'ta olmayan fund OPEN kayıtlarını kapat."""
    resp = _http_json(
        "GET",
        f"{server}/api/fund/open/list",
        token=token,
        timeout=30.0,
    )
    if not resp.get("ok"):
        if resp.get("_http_status") not in (None, 404):
            print(f"! open sync list hata: {resp}")
        return

    db_opens = resp.get("positions") or []
    if not db_opens:
        return

    visible = {
        (str(p.get("symbol") or "").upper(), str(p.get("side") or "").upper())
        for p in live_positions
        if p.get("symbol") and p.get("side")
    }

    from collections import defaultdict

    groups: dict[tuple[str, str], list[int]] = defaultdict(list)
    for it in db_opens:
        sym = str(it.get("symbol") or "").upper()
        side = str(it.get("side") or "").upper()
        pid = it.get("id") or it.get("position_id")
        if not sym or not side or pid is None:
            continue
        if (sym, side) in visible:
            continue
        groups[(sym, side)].append(int(pid))

    for (sym, side), pids in groups.items():
        pids.sort(reverse=True)
        for i, pid in enumerate(pids):
            notify = i == 0
            close_resp = _http_json(
                "POST",
                f"{server}/api/fund/open/mark-closed",
                token=token,
                body={"position_id": pid, "notify": notify},
                timeout=30.0,
            )
            if close_resp.get("ok") and not close_resp.get("skipped"):
                reason = close_resp.get("close_reason", "?")
                pnl = close_resp.get("pnl_quote")
                tg = " 📱" if close_resp.get("telegram_sent") else ""
                print(
                    f"✓ open sync kapandı {sym} {side} #{pid} → {reason} "
                    f"pnl={pnl}{tg}"
                )
            elif not close_resp.get("ok"):
                print(f"! open sync kapatma hata {sym} #{pid}: {close_resp}")


def _sync_fund_open_positions(
    settings: Any,
    *,
    server: str,
    token: str,
) -> None:
    """Breakout'ta kapanmış fund OPEN kayıtlarını DB'de kapat."""
    resp = _http_json(
        "GET",
        f"{server}/api/fund/open/list",
        token=token,
        timeout=30.0,
    )
    if not resp.get("ok"):
        if resp.get("_http_status") not in (None, 404):
            print(f"! open sync list hata: {resp}")
        return

    positions = resp.get("positions") or []
    if not positions:
        return

    from indicator_bot.infrastructure.fund.playwright_orders import (
        check_fund_open_on_breakout,
    )

    try:
        checked = check_fund_open_on_breakout(settings, positions)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        low = msg.lower()
        if any(
            k in low
            for k in (
                "emir formu",
                "pozisyonlar sekmesi",
                "buy/sell/limit",
                "cloudflare",
            )
        ):
            _maybe_reauth_from_error(settings, exc)
            return
        if _maybe_reauth_from_error(settings, exc):
            return
        print(f"! open sync Breakout tarama hatası: {exc}")
        return

    for it in checked:
        if it.get("still_open"):
            continue
        sym = it.get("symbol", "?")
        side = it.get("side", "?")
        pid = it.get("id")
        close_resp = _http_json(
            "POST",
            f"{server}/api/fund/open/mark-closed",
            token=token,
            body={"position_id": pid},
            timeout=30.0,
        )
        if close_resp.get("ok"):
            reason = close_resp.get("close_reason", "?")
            pnl = close_resp.get("pnl_quote")
            print(f"✓ open sync kapandı {sym} {side} #{pid} → {reason} pnl={pnl}")
        else:
            print(f"! open sync kapatma hata {sym} #{pid}: {close_resp}")


def _run_job(
    settings: Any,
    job: dict[str, Any],
    *,
    server: str,
    token: str,
) -> tuple[bool, dict[str, Any], str | None]:
    from indicator_bot.infrastructure.fund.playwright_orders import (
        cancel_limits_via_playwright,
        close_position_via_playwright,
        place_limit_via_playwright,
        run_panel_connectivity_test,
    )
    from indicator_bot.infrastructure.fund.worker_watchlist import (
        add_watch_item,
        load_watchlist,
        save_watchlist,
    )

    action = (job.get("action") or "").strip()
    payload = job.get("payload") or {}
    if not isinstance(payload, dict):
        payload = {}

    if action == "place_limit":
        if not _ensure_breakout_session(settings):
            return (
                False,
                {},
                "Breakout oturumu kapalı — otomatik giriş denendi, başarısız. "
                "BREAKOUT_IMAP_PASSWORD veya mail onayı gerekli.",
            )
        symbol = str(payload.get("symbol") or "DOGEUSDT")
        side = str(payload.get("side") or "LONG")
        price = float(payload["price"])
        qty = float(payload["qty"])
        if not payload.get("test"):
            exp_err = _job_expired(payload)
            if exp_err:
                return False, {}, exp_err
        if payload.get("test") or payload.get("cancel_after"):
            result = run_panel_connectivity_test(
                settings,
                symbol=symbol,
                side=side,
                price=price,
                qty=qty,
                cancel_after=bool(payload.get("cancel_after", True)),
            )
            return True, result, None
        stop = payload.get("stop")
        tp = payload.get("tp")
        stop_f = float(stop) if stop is not None else None
        tp_f = float(tp) if tp is not None else None
        if stop_f is None or tp_f is None:
            return (
                False,
                {},
                "place_limit için stop ve tp zorunlu — korumasız emir basılmadı",
            )
        # Miktar sunucuda fund_risk_r + max_notional ile hesaplandı — PC'de yeniden kırpma.
        from indicator_bot.infrastructure.fund.sizing import round_fund_qty

        qty = round_fund_qty(float(qty), price)
        try:
            cancel_limits_via_playwright(settings, symbol=symbol)
        except Exception as exc:  # noqa: BLE001
            print(f"  ! mevcut limit iptal hatası {symbol}: {exc}")
        oid = place_limit_via_playwright(
            settings,
            symbol=symbol,
            side=side,
            price=price,
            qty=qty,
            stop=stop_f,
            tp=tp_f,
            wait_for_fill=False,
        )
        client_oid = payload.get("client_order_id", oid)
        items = load_watchlist(WATCHLIST_PATH)
        items = add_watch_item(
            items,
            client_order_id=client_oid,
            symbol=symbol,
            side=side,
            price=price,
            qty=qty,
            stop=stop_f,
            tp=tp_f,
            expires_at=str(payload.get("expires_at") or ""),
        )
        save_watchlist(items, WATCHLIST_PATH)
        return True, {
            "order_id": oid,
            "client_order_id": client_oid,
            "symbol": symbol,
            "side": side,
            "price": price,
            "qty": qty,
            "stop": stop_f,
            "tp": tp_f,
            "pending": True,
            "limit_placed": True,
            "tpsl_verified": False,
        }, None

    if action == "cancel_limit":
        symbol = str(payload.get("symbol") or "DOGEUSDT")
        n = cancel_limits_via_playwright(settings, symbol=symbol)
        return True, {"cancelled": n, "symbol": symbol}, None

    if action == "close_position":
        symbol = str(payload.get("symbol") or "")
        side = str(payload.get("side") or "LONG")
        qty = float(payload.get("qty") or 0)
        close_position_via_playwright(
            settings, symbol=symbol, side=side, qty=qty
        )
        return True, {"symbol": symbol, "side": side, "qty": qty}, None

    return False, {}, f"bilinmeyen action: {action}"


def main() -> int:
    _load_dotenv(ROOT / ".env")

    parser = argparse.ArgumentParser(description="Fund Playwright PC worker")
    parser.add_argument(
        "--server",
        default=os.environ.get("FUND_WORKER_SERVER", "").strip(),
        help="Bot public URL",
    )
    parser.add_argument(
        "--token",
        default=(
            os.environ.get("FUND_WORKER_TOKEN", "").strip()
            or os.environ.get("WEBHOOK_TOKEN", "").strip()
        ),
    )
    parser.add_argument("--poll", type=float, default=3.0, help="Saniye arası poll")
    parser.add_argument(
        "--worker-id",
        default=f"{socket.gethostname()}-{os.getpid()}",
    )
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    server = (args.server or "").rstrip("/")
    token = (args.token or "").strip()
    if not server:
        print("✗ --server veya FUND_WORKER_SERVER gerekli")
        return 1
    if not token:
        print("✗ --token veya FUND_WORKER_TOKEN gerekli")
        return 1

    from indicator_bot.infrastructure.config import load_settings

    settings = load_settings()

    import atexit
    from indicator_bot.infrastructure.fund.playwright_orders import _close_watch_session

    atexit.register(_close_watch_session)

    print("=== Fund local worker ===")
    print(f"build={WORKER_BUILD}")
    print(f"server={server}")
    print(f"worker_id={args.worker_id}")
    print(f"poll={args.poll}s")
    print("Limit hızlı basılır; fill+TP/SL watchlist ile izlenir (30 sn).")
    wh = (os.environ.get("BREAKOUT_WATCH_HEADLESS") or "false").strip().lower()
    ph = (os.environ.get("BREAKOUT_PLAYWRIGHT_HEADLESS") or "true").strip().lower()
    watch_headless = wh not in ("0", "false", "no")
    order_headless = ph not in ("0", "false", "no")
    print(
        "Canli sync: "
        + (
            "headless arka plan"
            if watch_headless
            else "headed kalici Chrome (tek pencere, CF icin onerilen)"
        )
    )
    print(
        "Emir basma (place_limit): "
        + ("headless" if order_headless else "headed (gorunur tarayici)")
    )
    print("Oturum düşerse otomatik: breakout_session_login (IMAP veya email-confirm)")
    print("Ctrl+C ile dur.\n")

    if not _ensure_breakout_session(settings, force=False):
        print("! Başlangıç oturumu yok — döngüde otomatik giriş denenecek")

    claim_url = f"{server}/api/fund/jobs/claim"
    last_watch = 0.0

    while True:
        try:
            if not _ensure_breakout_session(settings):
                print(f"… Oturum bekleniyor ({SESSION_RETRY_SEC:.0f} sn)")
                time.sleep(SESSION_RETRY_SEC)
                continue

            now = time.time()
            if now - last_watch >= WATCH_POLL_SEC:
                live_positions = _push_breakout_live_sync(
                    settings, server=server, token=token
                )
                _process_watchlist(settings, server=server, token=token)
                if live_positions is not None:
                    _sync_fund_open_positions_from_live(
                        live_positions, server=server, token=token
                    )
                else:
                    _sync_fund_open_positions(
                        settings, server=server, token=token
                    )
                last_watch = time.time()

            resp = _http_json(
                "POST",
                claim_url,
                token=token,
                body={"worker_id": args.worker_id},
                timeout=30.0,
            )
            if resp.get("_http_status") == 401:
                print("✗ 401 unauthorized — FUND_WORKER_TOKEN sunucu ile aynı mı?")
                return 2
            if not resp.get("ok"):
                print(f"! claim hata: {resp}")
                time.sleep(args.poll)
                continue

            job = resp.get("job")
            if not job:
                if args.once:
                    print("(kuyruk boş)")
                    return 0
                time.sleep(args.poll)
                continue

            job_id = int(job["id"])
            action = job.get("action")
            print(f"→ job #{job_id} {action} {job.get('payload')}")
            t0 = time.time()
            try:
                ok, result, err = _run_job(
                    settings, job, server=server, token=token
                )
            except Exception as exc:  # noqa: BLE001
                ok, result, err = False, {}, str(exc)
                print(f"✗ job #{job_id} exception: {exc}")
                if _maybe_reauth_from_error(settings, exc):
                    err = f"{err} (oturum yenileme denendi — sonraki job tekrar dener)"

            complete_url = f"{server}/api/fund/jobs/{job_id}/complete"
            done = _http_json(
                "POST",
                complete_url,
                token=token,
                body={"ok": ok, "result": result, "error": err},
                timeout=30.0,
            )
            elapsed = round(time.time() - t0, 1)
            if ok:
                print(f"✓ job #{job_id} done ({elapsed}s) {result}")
            else:
                print(f"✗ job #{job_id} failed ({elapsed}s): {err}")
            if not done.get("ok"):
                print(f"! complete yanıtı: {done}")

            if args.once:
                return 0 if ok else 3
        except KeyboardInterrupt:
            print("\nDurdu.")
            _close_watch_session()
            return 0
        except Exception as exc:  # noqa: BLE001
            print(f"! döngü hata: {exc}")
            time.sleep(max(args.poll, 5.0))


if __name__ == "__main__":
    raise SystemExit(main())
