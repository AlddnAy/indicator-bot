#!/usr/bin/env python3
"""
Breakout oturum kurulumu.

Tam otomatik (IMAP — önerilen):
  python scripts/breakout_session_login.py --imap-auto
  (.env: BREAKOUT_EMAIL + BREAKOUT_IMAP_PASSWORD)

Manuel (ekran sayısı → mailden işaretle):
  python scripts/breakout_session_login.py --email-confirm
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_dotenv() -> None:
    env_path = ROOT / ".env"
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _mark_session_ok(storage: Path, note: str) -> None:
    try:
        from indicator_bot.infrastructure.config import load_settings
        from indicator_bot.infrastructure.fund.session_watch import write_session_status

        write_session_status(
            load_settings(),
            {
                "ok": True,
                "state": "ok",
                "note": note,
                "storage_path": str(storage),
            },
        )
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    _load_dotenv()
    parser = argparse.ArgumentParser(description="Breakout Playwright oturum")
    parser.add_argument("--data-dir", default=str(ROOT / "data"))
    parser.add_argument(
        "--portal-url", default="https://portal.breakoutprop.com/sign-in"
    )
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--skip-terminal", action="store_true")
    parser.add_argument("--timeout-min", type=int, default=15)
    parser.add_argument(
        "--email-confirm",
        action="store_true",
        help="E-posta yaz → ekran sayısını göster → mailden elle işaretle",
    )
    parser.add_argument(
        "--imap-auto",
        action="store_true",
        help="IMAP ile tam otomatik (ekran sayısı + mail linki)",
    )
    parser.add_argument("--auto-email", action="store_true", help="Eski magic-link IMAP modu")
    parser.add_argument("--imap-test", action="store_true")
    parser.add_argument("--mail-timeout", type=int, default=180)
    parser.add_argument(
        "--telegram",
        action="store_true",
        help="Ekran sayısını Telegram'a da gönder",
    )
    args = parser.parse_args()

    from indicator_bot.infrastructure.config import load_settings
    from indicator_bot.infrastructure.fund.email_inbox import (
        BreakoutImapInbox,
        imap_config_from_settings,
        imap_configured,
    )

    settings = load_settings()

    if args.imap_test or args.imap_auto or args.auto_email:
        cfg = imap_config_from_settings(settings)
        if not cfg.user or not cfg.password:
            print(
                "IMAP eksik (.env):\n"
                "  BREAKOUT_EMAIL=...\n"
                "  BREAKOUT_IMAP_PASSWORD=...  # Gmail uygulama şifresi"
            )
            return 1
        inbox = BreakoutImapInbox(cfg)
        if args.imap_test:
            print("IMAP test:", inbox.test_connection())
            return 0

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("pip install -r requirements-breakout.txt && playwright install chromium")
        return 1

    from indicator_bot.infrastructure.fund.playwright_terminal import (
        auto_login_via_imap,
        click_open_terminal,
        default_paths,
        ensure_dirs,
        launch_browser,
        login_email_confirm_flow,
        login_imap_email_confirm_flow,
        page_looks_like_terminal,
        save_storage,
        shot,
        wait_for_login_success,
        wait_for_terminal_trade_ui,
    )
    from indicator_bot.infrastructure.telegram.notify import send_telegram_message

    paths = default_paths(args.data_dir)
    ensure_dirs(paths)
    timeout_ms = max(1, args.timeout_min) * 60_000
    email_addr = (settings.breakout_email or os.environ.get("BREAKOUT_EMAIL") or "").strip()

    # Varsayılan: IMAP şifresi varsa tam otomatik; yoksa email-confirm
    use_imap = args.imap_auto or (
        imap_configured(settings)
        and not args.email_confirm
        and not args.auto_email
        and not args.imap_test
    )
    use_confirm = args.email_confirm or (
        bool(email_addr)
        and not use_imap
        and not args.auto_email
        and not args.imap_test
    )

    print("=== Breakout oturum kurulumu ===")
    print(f"Portal:  {args.portal_url}")
    print(f"Storage: {paths['storage']}")
    if use_imap:
        print("Mod:     IMAP-AUTO (ekran sayısı + mail linki)")
        print(f"E-posta: {email_addr or '(eksik!)'}")
    elif use_confirm:
        print("Mod:     EMAIL-CONFIRM (ekran sayısı → mailden elle işaretle)")
        print(f"E-posta: {email_addr or '(eksik!)'}")
    elif args.auto_email:
        print("Mod:     AUTO-EMAIL (eski magic-link IMAP)")
    else:
        print("Mod:     MANUEL")
    print()

    if use_imap and not imap_configured(settings):
        print(
            "IMAP eksik (.env):\n"
            "  BREAKOUT_EMAIL=aldnn.ay@gmail.com\n"
            "  BREAKOUT_IMAP_PASSWORD=xxxx xxxx xxxx xxxx  # Gmail uygulama şifresi\n"
            "Test: python scripts/breakout_session_login.py --imap-test"
        )
        return 1

    if (use_confirm or use_imap) and not email_addr:
        print("BREAKOUT_EMAIL .env'de yok. Örnek:")
        print("  BREAKOUT_EMAIL=kgndz22@gmail.com")
        return 1

    def notify_number(num: str) -> None:
        msg = (
            f"🔐 Breakout giriş onayı\n"
            f"Ekrandaki sayı: {num}\n\n"
            f"Gmail'de bu sayıyı işaretle / tıkla.\n"
            f"({email_addr})"
        )
        print()
        print("=" * 40)
        print(f"  EKRAN SAYISI: {num}")
        print("  → Gmail'de bu sayıyı işaretle")
        print("=" * 40)
        print()
        if args.telegram or (
            settings.telegram_bot_token and settings.telegram_chat_id
        ):
            if settings.telegram_bot_token and settings.telegram_chat_id:
                send_telegram_message(
                    bot_token=settings.telegram_bot_token,
                    chat_id=settings.telegram_chat_id,
                    text=msg,
                )
                print("(Telegram'a da gönderildi)")

    if not use_confirm and not args.auto_email:
        print("1) Açılan pencerede e-posta ile giriş yap")
        print("2) Ekrandaki sayıyı not al → mailden aynı sayıyı işaretle")
        print("3) Dashboard gelsin — script algılar")
        print(f"   (en fazla {args.timeout_min} dk)")
        print()
        print("İpucu: --email-confirm ile sayı otomatik okunur.")
        print()

    with sync_playwright() as p:
        browser, context, page = launch_browser(
            p, headless=args.headless, storage_path=None
        )
        try:
            if use_imap:
                inbox = BreakoutImapInbox(imap_config_from_settings(settings))
                print(f"E-posta: {email_addr} — IMAP otomatik onay…")
                state = login_imap_email_confirm_flow(
                    page,
                    context,
                    email_addr=email_addr,
                    inbox=inbox,
                    mail_timeout_sec=float(args.mail_timeout),
                    timeout_ms=timeout_ms,
                    shots_dir=paths["shots"],
                )
                print(f"✓ IMAP otomatik giriş: {state}")
            elif use_confirm:
                print(f"E-posta yazılıyor: {email_addr}")
                print("Ekran sayısı bekleniyor…")
                state = login_email_confirm_flow(
                    page,
                    context,
                    email_addr=email_addr,
                    portal_url=args.portal_url,
                    on_number=notify_number,
                    timeout_ms=timeout_ms,
                    shots_dir=paths["shots"],
                )
                print(f"✓ Algılandı: {state}")
            elif args.auto_email:
                cfg = imap_config_from_settings(settings)
                inbox = BreakoutImapInbox(cfg)
                print(f"E-posta: {email_addr} — IMAP bekleniyor…")
                magic = auto_login_via_imap(
                    page,
                    context,
                    email_addr=email_addr,
                    inbox=inbox,
                    portal_url=args.portal_url,
                    mail_timeout_sec=float(args.mail_timeout),
                    shots_dir=paths["shots"],
                )
                print(f"✓ Mail OK: {magic.subject!r}")
                print("Giriş tamamlanması bekleniyor…")
                state = wait_for_login_success(page, timeout_ms=timeout_ms)
                print(f"✓ Algılandı: {state}")
            else:
                page.goto(args.portal_url, wait_until="domcontentloaded")
                shot(page, paths["shots"], "01_portal")
                print("Giriş tamamlanması bekleniyor (dashboard veya terminal)…")
                state = wait_for_login_success(page, timeout_ms=timeout_ms)
                print(f"✓ Algılandı: {state}")

            shot(page, paths["shots"], "02_logged_in")
            save_storage(context, paths["storage"])
            print(f"✓ Oturum kaydedildi: {paths['storage']}")
            _mark_session_ok(paths["storage"], "login script")

            if args.skip_terminal:
                return 0

            trade = page
            if not page_looks_like_terminal(page) and "trade.breakoutprop.com" not in (
                page.url or ""
            ).lower():
                print("Open Terminal tıklanıyor…")
                try:
                    trade = click_open_terminal(page, context)
                except Exception as exc:  # noqa: BLE001
                    print(f"  (Open Terminal tıklanamadı: {exc})")
                    for pg in context.pages:
                        if "trade.breakoutprop.com" in (pg.url or "").lower():
                            trade = pg
                            break
                    else:
                        trade = context.pages[-1] if context.pages else page
            else:
                trade = page

            trade.bring_to_front()
            if page_looks_like_terminal(trade):
                print("✓ Terminal UI açık:", trade.url)
            else:
                print("Terminal emir formu bekleniyor…", trade.url)
                wait_for_terminal_trade_ui(trade, timeout_ms=120_000)
            shot(trade, paths["shots"], "03_terminal")
            save_storage(context, paths["storage"])
            _mark_session_ok(paths["storage"], "login script + terminal")
            print("✓ Hazır. Test: python scripts\\breakout_test_limit.py")
            print()
            print("ÖNEMLİ: Girişi script'in açtığı pencerede yap / mailde işaretle.")
            if not args.headless:
                print("Kapatmak için Enter…")
                try:
                    input()
                except EOFError:
                    pass
            return 0
        except Exception as exc:  # noqa: BLE001
            try:
                shot(page, paths["shots"], "error")
            except Exception:
                pass
            print(f"✗ Hata: {exc}")
            print(f"  Screenshot: {paths['shots']}")
            return 2
        finally:
            browser.close()


if __name__ == "__main__":
    raise SystemExit(main())
