"""
Breakout oturum nöbetçisi — IMAP ile tam otomatik veya manuel mail onayı.

Akış (oturum düşünce, IMAP yapılandırılmışsa):
  1) Portal'a BREAKOUT_EMAIL yazılır
  2) Ekrandaki sayı okunur
  3) Gmail IMAP ile mailde aynı sayının linkine otomatik tıklanır
  4) Dashboard gelince storage kaydedilir

IMAP yoksa: ekran sayısı Telegram'a gider, kullanıcı mailden işaretler.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

NotifyFn = Callable[[str], None]

_STATUS_NAME = "breakout_session_status.json"
_lock = threading.Lock()
_watcher_started = False


def _data_dir_from_settings(settings: Any) -> Path:
    db = getattr(settings, "db_path", None) or "./data/bot.db"
    if db in (":memory:", ""):
        return Path("./data")
    return Path(db).resolve().parent


def status_path(settings: Any) -> Path:
    return _data_dir_from_settings(settings) / _STATUS_NAME


def read_session_status(settings: Any) -> dict[str, Any]:
    path = status_path(settings)
    if not path.is_file():
        return {
            "ok": False,
            "state": "unknown",
            "checked_at": None,
            "note": "Henüz kontrol edilmedi",
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:  # noqa: BLE001
        pass
    return {"ok": False, "state": "error", "note": "status dosyası okunamadı"}


def write_session_status(settings: Any, data: dict[str, Any]) -> None:
    path = status_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(data)
    payload["checked_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def fund_session_allows_orders(settings: Any) -> bool:
    """
    Fon emir kapısı.
    paper/remote: oturum sunucuda şart değil (remote'da PC worker oturumu kullanır).
    live'da ok=True veya henüz hiç probe yokken (unknown) izin ver —
    ilk expire'dan sonra false olur.
    """
    mode = (getattr(settings, "breakout_mode", "paper") or "paper").strip().lower()
    if mode in ("paper", "remote"):
        return True
    st = read_session_status(settings)
    state = st.get("state")
    if state in (None, "unknown"):
        # İlk boot: storage varsa geçici izin; yoksa bekle
        from indicator_bot.infrastructure.fund.playwright_terminal import (
            default_paths,
            storage_exists,
        )

        paths = default_paths(_data_dir_from_settings(settings))
        return storage_exists(paths["storage"])
    return bool(st.get("ok"))


def probe_breakout_session(
    settings: Any, *, use_browser: bool = True, strict: bool = False
) -> dict[str, Any]:
    """
    Oturum durumu.
    use_browser=False → sadece storage dosyası (hafif).
    strict=True → dashboard/terminal görülmeden ok sayma (reauth sonrası).
    """
    from indicator_bot.infrastructure.fund.playwright_terminal import (
        default_paths,
        page_looks_like_dashboard,
        page_looks_like_terminal,
        storage_exists,
    )

    data_dir = _data_dir_from_settings(settings)
    paths = default_paths(data_dir)
    storage = paths["storage"]

    if not storage_exists(storage):
        return {
            "ok": False,
            "state": "missing",
            "note": "storage_state yok — scripts/breakout_session_login.py çalıştır",
            "storage_path": str(storage),
        }

    if not use_browser:
        return {
            "ok": True,
            "state": "storage_present",
            "note": "Dosya var (canlı doğrulama yok)",
            "storage_path": str(storage),
        }

    try:
        from indicator_bot.infrastructure.fund.playwright_orders import (
            _close_watch_session,
        )

        _close_watch_session()
    except Exception:  # noqa: BLE001
        pass

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {
            "ok": True,
            "state": "storage_present",
            "note": "Playwright yok — sadece dosya kontrolü",
            "storage_path": str(storage),
        }

    try:
        with sync_playwright() as p:
            from indicator_bot.infrastructure.fund.playwright_terminal import (
                launch_browser,
            )

            browser, context, page = launch_browser(
                p,
                headless=True,
                storage_path=storage,
                settings=settings,
            )
            try:
                page.goto(
                    "https://portal.breakoutprop.com/app/dashboard",
                    wait_until="domcontentloaded",
                    timeout=45_000,
                )
                page.wait_for_timeout(2000)
                url = (page.url or "").lower()
                if "sign-in" in url or "login" in url:
                    return {
                        "ok": False,
                        "state": "expired",
                        "note": "Oturum düşmüş (sign-in)",
                        "storage_path": str(storage),
                        "url": page.url,
                    }
                if page_looks_like_dashboard(page) or page_looks_like_terminal(page):
                    return {
                        "ok": True,
                        "state": "ok",
                        "note": "Dashboard/terminal görünür",
                        "storage_path": str(storage),
                        "url": page.url,
                    }
                if strict:
                    return {
                        "ok": False,
                        "state": "probe_error",
                        "note": "Dashboard/terminal görünmedi (oturum geçersiz)",
                        "storage_path": str(storage),
                        "url": page.url,
                    }
                # Belirsiz ama sign-in değil (hafif probe)
                return {
                    "ok": True,
                    "state": "ok",
                    "note": "sign-in değil — oturum kabul",
                    "storage_path": str(storage),
                    "url": page.url,
                }
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Breakout session probe hata: %s", exc)
        return {
            "ok": False,
            "state": "probe_error",
            "note": str(exc)[:200],
            "storage_path": str(storage),
        }


def _tg(notify: NotifyFn | None, text: str) -> None:
    if not notify:
        return
    try:
        notify(text)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Session notify başarısız: %s", exc)


_reauth_lock = threading.Lock()
_reauth_in_progress = False


def _run_email_confirm_reauth(
    settings: Any, notify: NotifyFn | None, log: Callable[[str], None] | None = None
) -> bool:
    """
    Oturum düşünce yeniden giriş.
    IMAP şifresi varsa tam otomatik; yoksa Telegram + manuel mail onayı.
    Returns: True = giriş tamamlandı ve storage kaydedildi.
    """
    global _reauth_in_progress
    out = log or (lambda _m: None)
    email_addr = (
        getattr(settings, "breakout_email", None)
        or os.environ.get("BREAKOUT_EMAIL")
        or ""
    ).strip()
    if not email_addr:
        _tg(
            notify,
            "Breakout oturumu kapalı.\n"
            ".env'e BREAKOUT_EMAIL=... ekle.\n"
            "Sonra: python scripts/breakout_session_login.py",
        )
        write_session_status(
            settings,
            {"ok": False, "state": "reauth_failed", "note": "BREAKOUT_EMAIL yok"},
        )
        return False

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        _tg(
            notify,
            "Breakout oturumu kapalı — Playwright yok.\n"
            "pip install playwright && playwright install chromium",
        )
        write_session_status(
            settings,
            {"ok": False, "state": "reauth_failed", "note": "Playwright yok"},
        )
        return False

    from indicator_bot.infrastructure.fund.email_inbox import (
        BreakoutImapInbox,
        imap_config_from_settings,
        imap_configured,
    )
    from indicator_bot.infrastructure.fund.playwright_terminal import (
        DEFAULT_DASHBOARD_URL,
        DEFAULT_PORTAL_URL,
        click_open_terminal,
        default_paths,
        login_email_confirm_flow,
        login_imap_email_confirm_flow,
        page_looks_like_sign_in,
        page_looks_like_terminal,
        save_storage,
        wait_through_cloudflare,
    )
    from indicator_bot.infrastructure.fund.playwright_orders import (
        ensure_watch_context_for_login,
    )

    data_dir = _data_dir_from_settings(settings)
    paths = default_paths(data_dir)
    use_imap = imap_configured(settings)
    # Oturum yenileme: varsayılan headed (Cloudflare + Privy iframe)
    headless_env = (os.environ.get("BREAKOUT_REAUTH_HEADLESS") or "false").strip().lower()
    use_headless = headless_env in ("1", "true", "yes")
    out(f"  → Tarayıcı: {'headless' if use_headless else 'headed (kalıcı profil)'}")

    def on_number(num: str) -> None:
        _tg(
            notify,
            "🔐 Breakout giriş onayı\n"
            f"Ekrandaki sayı: {num}\n\n"
            f"Gmail ({email_addr}) kutusuna git.\n"
            f"Maildeki {num} sayısını işaretle / tıkla.\n"
            "Ben dashboard gelene kadar bekliyorum…",
        )

    try:
        context, page = ensure_watch_context_for_login(settings, headless=use_headless)
        try:
            cur = (page.url or "").lower()
            if "sign-in" not in cur:
                page.goto(DEFAULT_PORTAL_URL, wait_until="domcontentloaded", timeout=60_000)
                page.wait_for_timeout(1500)

            if use_imap:
                inbox = BreakoutImapInbox(imap_config_from_settings(settings))
                out(f"  → IMAP: e-posta yazılıyor ({email_addr})…")
                _tg(
                    notify,
                    "⚠️ Breakout oturumu DÜŞTÜ — IMAP ile otomatik yeniden giriş…\n"
                    f"E-posta: {email_addr}",
                )
                state = login_imap_email_confirm_flow(
                    page,
                    context,
                    email_addr=email_addr,
                    inbox=inbox,
                    timeout_ms=600_000,
                    shots_dir=paths["shots"],
                    log=out,
                )
                note = f"imap-auto reauth ({state})"
                out(f"  → IMAP giriş tamam: {state}")
            else:
                out(f"  → Email-confirm: {email_addr} — ekran sayısı bekleniyor…")
                _tg(
                    notify,
                    "⚠️ Breakout oturumu DÜŞTÜ — yeniden giriş başlıyor.\n"
                    f"E-posta: {email_addr}\n"
                    "Ekran sayısı gelince Telegram'dan yazacağım.\n"
                    "(Tam otomatik için BREAKOUT_IMAP_PASSWORD ekle)",
                )
                state = login_email_confirm_flow(
                    page,
                    context,
                    email_addr=email_addr,
                    on_number=on_number,
                    timeout_ms=600_000,
                    shots_dir=paths["shots"],
                )
                note = f"email-confirm reauth ({state})"

            save_storage(context, paths["storage"])
            try:
                if not page_looks_like_terminal(page):
                    click_open_terminal(page, context)
                save_storage(context, paths["storage"])
            except Exception:  # noqa: BLE001
                pass

            page.goto(
                DEFAULT_DASHBOARD_URL,
                wait_until="domcontentloaded",
                timeout=60_000,
            )
            wait_through_cloudflare(page, timeout_ms=60_000)
            page.wait_for_timeout(1500)
            if page_looks_like_sign_in(page):
                raise RuntimeError(
                    "Giriş doğrulanamadı — dashboard yerine sign-in görünüyor"
                )
            save_storage(context, paths["storage"])

            write_session_status(
                settings,
                {
                    "ok": True,
                    "state": "ok",
                    "note": note,
                    "storage_path": str(paths["storage"]),
                },
            )
            _tg(
                notify,
                "✅ Breakout oturumu AÇILDI.\n"
                "Fon emirleri kaldığı yerden devam edebilir.",
            )
            return True
        except Exception:
            raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("reauth hata: %s", exc)
        out(f"✗ reauth hata: {exc}")
        write_session_status(
            settings,
            {
                "ok": False,
                "state": "reauth_failed",
                "note": str(exc)[:200],
            },
        )
        _tg(
            notify,
            "❌ Breakout yeniden giriş başarısız.\n"
            f"{exc}\n"
            "Elle dene: python scripts/breakout_session_login.py",
        )
        return False
    return False


def run_breakout_session_reauth_sync(
    settings: Any,
    notify: NotifyFn | None = None,
    log: Callable[[str], None] | None = None,
) -> tuple[bool, dict[str, Any]]:
    """
    Senkron oturum yenileme (breakout_session_login ile aynı IMAP/email-confirm akışı).
    Worker ana döngüsü bitene kadar bekler.
    Returns: (reauth_ok, status_dict)
    """
    global _reauth_in_progress
    with _reauth_lock:
        if _reauth_in_progress:
            return False, read_session_status(settings)
        _reauth_in_progress = True
    try:
        reauth_ok = _run_email_confirm_reauth(settings, notify, log=log)
    finally:
        with _reauth_lock:
            _reauth_in_progress = False
    return reauth_ok, read_session_status(settings)


def is_breakout_session_error(text: str) -> bool:
    """Worker / Playwright hata metninde oturum düşmesi var mı."""
    low = (text or "").lower()
    return any(
        k in low
        for k in (
            "sign-in",
            "oturum düşmüş",
            "oturum dusmus",
            "oturum kapalı",
            "oturum kapali",
            "storage yok",
            "breakout oturumu",
            "session expired",
            "login",
        )
    )


def ensure_breakout_session_for_worker(
    settings: Any,
    *,
    log: Callable[[str], None] | None = None,
    force: bool = False,
) -> bool:
    """
    Oturum OK değilse otomatik reauth dene (IMAP varsa tam otomatik).
    True → sync/emir devam edebilir.
    """
    from indicator_bot.infrastructure.fund.email_inbox import imap_configured
    from indicator_bot.infrastructure.fund.playwright_orders import (
        _close_watch_session,
        try_refresh_storage_from_watch,
        try_validate_session_via_watch_profile,
        watch_context_on_sign_in,
    )

    out = log or (lambda _m: None)
    on_sign_in = False

    try:
        if try_refresh_storage_from_watch(settings):
            out("✓ Açık terminal oturumu geçerli — storage güncellendi (reauth yok)")
            write_session_status(
                settings,
                {
                    "ok": True,
                    "state": "ok",
                    "note": "watch terminal oturumu",
                },
            )
            return True

        out("  → Kalıcı Chrome profili kontrol ediliyor…")
        if try_validate_session_via_watch_profile(settings):
            out("✓ Chrome profilinde oturum geçerli — IMAP reauth atlandı")
            write_session_status(
                settings,
                {
                    "ok": True,
                    "state": "ok",
                    "note": "watch profile oturumu",
                },
            )
            return True

        on_sign_in = watch_context_on_sign_in()
        if on_sign_in:
            out("  → Profil oturumu düşmüş (sign-in) — IMAP girişi başlatılıyor…")
        else:
            _close_watch_session()
    except Exception:  # noqa: BLE001
        on_sign_in = watch_context_on_sign_in()

    if not on_sign_in:
        try:
            _close_watch_session()
        except Exception:  # noqa: BLE001
            pass
        probe = probe_breakout_session(settings, use_browser=True)
        write_session_status(settings, probe)
        if probe.get("ok"):
            return True
        state = str(probe.get("state") or "")
        if not force and state not in ("expired", "missing", "probe_error"):
            out(f"! Oturum probe: {probe.get('note')}")
            return False

    out("⚠ Breakout oturumu kapalı — otomatik giriş scripti çalıştırılıyor…")
    if imap_configured(settings):
        out("  → Mod: IMAP otomatik (breakout_session_login --imap-auto)")
    else:
        out(
            "  → Mod: email-confirm — Telegram/mailde ekran sayısını işaretle "
            "(BREAKOUT_IMAP_PASSWORD ile tam otomatik olur)"
        )

    reauth_ok, st = run_breakout_session_reauth_sync(settings, log=out)
    if not reauth_ok or not st.get("ok") or st.get("state") in (
        "reauth_failed",
        "expired",
        "missing",
    ):
        note = st.get("note") or "reauth başarısız"
        out(f"✗ Oturum yenileme başarısız: {note}")
        out("  → Elle dene: python scripts/breakout_session_login.py --imap-auto")
        return False

    try:
        from indicator_bot.infrastructure.fund.playwright_orders import (
            _close_watch_session,
        )

        _close_watch_session()
    except Exception:  # noqa: BLE001
        pass

    probe2 = probe_breakout_session(settings, use_browser=True, strict=True)
    write_session_status(settings, probe2)

    if probe2.get("ok"):
        out("✓ Breakout oturumu yenilendi — worker devam ediyor")
        try:
            from indicator_bot.infrastructure.fund.playwright_orders import (
                _close_watch_session,
            )

            _close_watch_session()
        except Exception:  # noqa: BLE001
            pass
        return True

    note = probe2.get("note") or st.get("note") or "bilinmeyen hata"
    out(f"✗ Oturum yenileme başarısız: {note}")
    return False


def start_email_confirm_reauth(settings: Any, notify: NotifyFn | None) -> bool:
    """Tek seferlik arka plan yeniden giriş. True = başlatıldı."""
    global _reauth_in_progress
    with _reauth_lock:
        if _reauth_in_progress:
            return False
        _reauth_in_progress = True
    t = threading.Thread(
        target=_thread_reauth_wrapper,
        args=(settings, notify),
        name="breakout-email-confirm-reauth",
        daemon=True,
    )
    t.start()
    return True


def _thread_reauth_wrapper(settings: Any, notify: NotifyFn | None) -> None:
    global _reauth_in_progress
    try:
        _run_email_confirm_reauth(settings, notify)
    finally:
        with _reauth_lock:
            _reauth_in_progress = False


def _on_expired(settings: Any, notify: NotifyFn | None, prev_ok: bool | None) -> None:
    if prev_ok is False:
        return  # zaten expired — spam yok
    # Ekrandaki sayıyı oku → Telegram → kullanıcı mailden işaretler
    if not start_email_confirm_reauth(settings, notify):
        _tg(
            notify,
            "⚠️ Breakout oturumu kapalı (yeniden giriş zaten sürüyor).\n"
            "Telegram'daki ekran sayısını mailden işaretle.",
        )


def _on_restored(settings: Any, notify: NotifyFn | None, prev_ok: bool | None) -> None:
    if prev_ok is True:
        return
    # Reauth thread zaten "açıldı" yazdıysa tekrar spam etme
    if _reauth_in_progress:
        return
    _tg(
        notify,
        "✅ Breakout oturumu AÇILDI.\n"
        "Fon emirleri kaldığı yerden devam edebilir.",
    )


def run_watch_once(
    settings: Any,
    *,
    notify: NotifyFn | None = None,
    use_browser: bool = True,
) -> dict[str, Any]:
    prev = read_session_status(settings)
    prev_ok = prev.get("ok") if prev.get("state") not in (None, "unknown") else None

    result = probe_breakout_session(settings, use_browser=use_browser)
    write_session_status(settings, result)

    if result.get("ok"):
        _on_restored(settings, notify, prev_ok)
    else:
        if result.get("state") in ("expired", "missing"):
            _on_expired(settings, notify, prev_ok)
    return result


def start_breakout_session_watch(
    settings: Any,
    *,
    notify: NotifyFn | None = None,
    interval_sec: float = 300.0,
    use_browser: bool = True,
) -> bool:
    """Arka plan thread. Bir kez başlat."""
    global _watcher_started
    with _lock:
        if _watcher_started:
            return False
        _watcher_started = True

    def _loop() -> None:
        # İlk kontrol biraz gecikmeli (boot)
        time.sleep(8)
        while True:
            try:
                run_watch_once(settings, notify=notify, use_browser=use_browser)
            except Exception as exc:  # noqa: BLE001
                logger.warning("session_watch loop: %s", exc)
            time.sleep(max(60.0, float(interval_sec)))

    t = threading.Thread(target=_loop, name="breakout-session-watch", daemon=True)
    t.start()
    logger.info("Breakout session watch başladı (her %ss)", interval_sec)
    return True
