#!/usr/bin/env python3
"""
Breakout mini LIMIT testi (manuel oturum) — Faz 34b.

Adımlar:
  1) Bir kez oturum aç (mail linkini sen tıklarsın):
       python scripts/breakout_session_login.py

  2) Mini DOGE LIMIT (varsayılan: hemen iptal):
       python scripts/breakout_test_limit.py

Güvenli varsayılan: fiyat bilerek düşük (dolmasın) + cancel_after=True.
Gerçek dolum istersen: --no-cancel --price <piyasa>
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(description="Breakout LIMIT mini test")
    parser.add_argument("--data-dir", default=str(ROOT / "data"))
    parser.add_argument("--symbol", default="DOGE")
    parser.add_argument("--side", default="LONG", choices=["LONG", "SHORT"])
    parser.add_argument(
        "--price",
        default="0.01",
        help="Limit fiyat (düşük tut → dolmasın; test için)",
    )
    parser.add_argument("--qty", default="10", help="Miktar (DOGE adet)")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument(
        "--no-cancel",
        action="store_true",
        help="Emri iptal etme (dikkat: açık kalır)",
    )
    parser.add_argument(
        "--portal-url",
        default="https://portal.breakoutprop.com/sign-in",
    )
    parser.add_argument(
        "--keep-open",
        action="store_true",
        help="Hata olsa bile pencereyi kapatma (Enter bekle)",
    )
    args = parser.parse_args()

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("pip install -r requirements-breakout.txt && playwright install chromium")
        return 1

    # .env yükle (wallet id)
    env_path = ROOT / ".env"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

    from indicator_bot.infrastructure.fund.playwright_terminal import (
        default_paths,
        ensure_dirs,
        ensure_terminal_open,
        launch_browser,
        place_test_limit,
        shot,
        storage_exists,
    )

    paths = default_paths(args.data_dir)
    ensure_dirs(paths)
    if not storage_exists(paths["storage"]):
        print(
            "Oturum yok.\n"
            "Önce manuel giriş:\n"
            "  python scripts/breakout_session_login.py\n"
            "(Mail linkini sen tıkla; Open Terminal gelsin.)"
        )
        return 1

    print("=== Breakout LIMIT test ===")
    print(f"symbol={args.symbol} side={args.side} price={args.price} qty={args.qty}")
    print(f"cancel_after={not args.no_cancel}")
    print(f"storage={paths['storage']}")

    with sync_playwright() as p:
        browser, context, page = launch_browser(
            p,
            headless=args.headless,
            storage_path=paths["storage"],
        )
        try:
            # Kayıtlı oturumla dashboard
            page.goto(
                "https://portal.breakoutprop.com/app/dashboard",
                wait_until="domcontentloaded",
            )
            page.wait_for_timeout(2500)
            if "sign-in" in (page.url or "").lower():
                print("✗ Oturum düşmüş. Tekrar: python scripts/breakout_session_login.py")
                shot(page, paths["shots"], "session_expired")
                return 2

            trade = ensure_terminal_open(page, context, shots_dir=paths["shots"])
            print("Terminal:", trade.url)
            place_test_limit(
                trade,
                symbol=args.symbol,
                side=args.side,
                price=args.price,
                qty=args.qty,
                shots_dir=paths["shots"],
                cancel_after=not args.no_cancel,
            )
            print("✓ Test tamam. Screenshot:", paths["shots"])
            if not args.headless:
                print("Kapatmak için Enter…")
                try:
                    input()
                except EOFError:
                    pass
            return 0
        except Exception as exc:  # noqa: BLE001
            try:
                shot(page, paths["shots"], "test_error")
            except Exception:
                pass
            print(f"✗ Hata: {exc}")
            print("  Screenshot:", paths["shots"])
            print("  İpucu: .env'e ekle → BREAKOUT_WALLET_ID=W65V-NKZP-4J26-MZL8")
            if args.keep_open or not args.headless:
                print("Pencere açık — incele, Enter ile kapat…")
                try:
                    input()
                except EOFError:
                    pass
            return 2
        finally:
            browser.close()


if __name__ == "__main__":
    raise SystemExit(main())
