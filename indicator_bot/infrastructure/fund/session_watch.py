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


def probe_breakout_session(settings: Any, *, use_browser: bool = True) -> dict[str, Any]:
    """
    Oturum durumu.
    use_browser=False → sadece storage dosyası (hafif).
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
                # Belirsiz ama sign-in değil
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


def _run_email_confirm_reauth(settings: Any, notify: NotifyFn | None) -> None:
    """
    Oturum düşünce yeniden giriş.
    IMAP şifresi varsa tam otomatik; yoksa Telegram + manuel mail onayı.
    """
    global _reauth_in_progress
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
        return

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        _tg(
            notify,
            "Breakout oturumu kapalı — Playwright yok.\n"
            "pip install playwright && playwright install chromium",
        )
        return

    from indicator_bot.infrastructure.fund.email_inbox import (
        BreakoutImapInbox,
        imap_config_from_settings,
        imap_configured,
    )
    from indicator_bot.infrastructure.fund.playwright_terminal import (
        click_open_terminal,
        default_paths,
        launch_browser,
        login_email_confirm_flow,
        login_imap_email_confirm_flow,
        page_looks_like_terminal,
        save_storage,
    )

    data_dir = _data_dir_from_settings(settings)
    paths = default_paths(data_dir)
    use_imap = imap_configured(settings)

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
        with sync_playwright() as p:
            browser, context, page = launch_browser(
                p, headless=True, storage_path=None, settings=settings
            )
            try:
                if use_imap:
                    inbox = BreakoutImapInbox(imap_config_from_settings(settings))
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
                    )
                    note = f"imap-auto reauth ({state})"
                else:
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
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("reauth hata: %s", exc)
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
    finally:
        with _reauth_lock:
            _reauth_in_progress = False


def start_email_confirm_reauth(settings: Any, notify: NotifyFn | None) -> bool:
    """Tek seferlik arka plan yeniden giriş. True = başlatıldı."""
    global _reauth_in_progress
    with _reauth_lock:
        if _reauth_in_progress:
            return False
        _reauth_in_progress = True
    t = threading.Thread(
        target=_run_email_confirm_reauth,
        args=(settings, notify),
        name="breakout-email-confirm-reauth",
        daemon=True,
    )
    t.start()
    return True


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
