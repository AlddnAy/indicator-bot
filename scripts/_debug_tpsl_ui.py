#!/usr/bin/env python3
"""Debug: Pozisyonlar sekmesindeki butonlari dump + TP/SL dene."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _load_dotenv() -> None:
    p = ROOT / ".env"
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main() -> int:
    _load_dotenv()
    os.environ.setdefault(
        "PLAYWRIGHT_BROWSERS_PATH",
        str(Path(os.environ["LOCALAPPDATA"]) / "ms-playwright"),
    )

    from playwright.sync_api import sync_playwright

    from indicator_bot.infrastructure.config import load_settings
    from indicator_bot.infrastructure.fund.playwright_orders import (
        _open_trade_page,
        _fmt_num,
    )
    from indicator_bot.infrastructure.fund.playwright_terminal import (
        confirm_order_dialog,
        default_paths,
        dismiss_blocking_overlays,
        ensure_dirs,
        launch_browser,
        save_storage,
        select_symbol,
        shot,
        storage_exists,
    )

    settings = load_settings()
    paths = default_paths(Path(settings.db_path).resolve().parent)
    ensure_dirs(paths)

    symbol = "DOGEUSDT"
    stop = 0.0736
    tp = 0.0752

    with sync_playwright() as p:
        browser, context, page = launch_browser(
            p, headless=False, storage_path=paths["storage"], settings=settings
        )
        try:
            trade = _open_trade_page(page, context, settings, symbol, paths["shots"])
            dismiss_blocking_overlays(trade)
            select_symbol(trade, symbol)
            for name in ("Pozisyonlar", "Positions"):
                loc = trade.get_by_text(re.compile(name, re.I))
                if loc.count():
                    loc.first.click()
                    trade.wait_for_timeout(800)
                    break
            shot(trade, paths["shots"], "debug_pos_tab")
            # Buton metinleri
            btns = trade.locator("button")
            n = min(btns.count(), 80)
            print(f"buttons={n}")
            for i in range(n):
                try:
                    t = (btns.nth(i).inner_text() or "").strip().replace("\n", " | ")
                    if t:
                        print(f"  [{i}] {t[:80]}")
                except Exception:
                    pass
            # Ekle deney
            ekle = trade.get_by_text("Ekle", exact=True)
            print("Ekle count", ekle.count())
            if ekle.count():
                ekle.first.click(force=True)
                trade.wait_for_timeout(1000)
                shot(trade, paths["shots"], "debug_after_ekle")
                print("--- after Ekle ---")
                inputs = trade.locator("input")
                print("inputs", inputs.count())
                for i in range(min(inputs.count(), 10)):
                    try:
                        el = inputs.nth(i)
                        print(
                            i,
                            el.get_attribute("placeholder"),
                            el.get_attribute("type"),
                            el.get_attribute("name"),
                            "vis",
                            el.is_visible(),
                        )
                    except Exception as e:
                        print(i, e)
                # fill first visible number-ish
                price_s = _fmt_num(stop)
                for i in range(min(inputs.count(), 10)):
                    el = inputs.nth(i)
                    if not el.is_visible():
                        continue
                    el.fill("")
                    el.fill(price_s)
                    print("filled", price_s, "into", i)
                    break
                confirm_order_dialog(trade, skip_future=True)
                for name in ("Onayla", "Confirm", "Kaydet", "Ekle"):
                    b = trade.get_by_role("button", name=re.compile(rf"^{name}$", re.I))
                    if b.count():
                        print("click", name)
                        b.first.click(force=True)
                        trade.wait_for_timeout(1000)
                        break
                shot(trade, paths["shots"], "debug_after_confirm")
            save_storage(context, paths["storage"])
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
