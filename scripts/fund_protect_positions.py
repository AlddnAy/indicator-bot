#!/usr/bin/env python3
"""Pozisyon satirindaki Ekle (y>700) -> Kar al/Zarar kes modal doldur."""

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


def _fmt(v: float) -> str:
    return f"{v:.10f}".rstrip("0").rstrip(".") or "0"


def main() -> int:
    _load_dotenv()
    os.environ.setdefault(
        "PLAYWRIGHT_BROWSERS_PATH",
        str(Path(os.environ["LOCALAPPDATA"]) / "ms-playwright"),
    )

    from playwright.sync_api import sync_playwright

    from indicator_bot.infrastructure.config import load_settings
    from indicator_bot.infrastructure.fund.playwright_orders import _open_trade_page
    from indicator_bot.infrastructure.fund.playwright_terminal import (
        default_paths,
        dismiss_blocking_overlays,
        ensure_dirs,
        launch_browser,
        save_storage,
        shot,
    )  # noqa: F401 — shot/save_storage used below

    # Satir sirasi tipik: XRP, DOGE, DOGE — seviyeler
    levels = [
        ("XRP", 1.1224, 1.0962),  # SL, TP for SHORT
        ("DOGE", 0.0736, 0.0752),
        ("DOGE", 0.0736, 0.0752),
    ]

    settings = load_settings()
    paths = default_paths(Path(settings.db_path).resolve().parent)
    ensure_dirs(paths)

    with sync_playwright() as p:
        browser, context, page = launch_browser(
            p, headless=False, storage_path=paths["storage"], settings=settings
        )
        try:
            trade = _open_trade_page(
                page, context, settings, "XRPUSDT", paths["shots"]
            )
            dismiss_blocking_overlays(trade)
            trade.get_by_text(re.compile(r"Pozisyonlar", re.I)).first.click()
            trade.wait_for_timeout(800)

            # Pozisyon Ekle butonlari (alt panel)
            ekle_btns = []
            for el in trade.get_by_role("button", name=re.compile(r"^Ekle$")).all():
                try:
                    box = el.bounding_box()
                    if not box:
                        continue
                    if box["y"] >= 700 and box["x"] >= 1200:
                        ekle_btns.append((box["y"], el))
                except Exception:
                    continue
            ekle_btns.sort(key=lambda t: t[0])
            print(f"pozisyon Ekle sayisi={len(ekle_btns)}")

            n = min(len(ekle_btns), len(levels))
            for i in range(n):
                name, stop, tp = levels[i]
                print(f"\n=== row {i} {name} SL={stop} TP={tp} ===")
                try:
                    trade.keyboard.press("Escape")
                    trade.wait_for_timeout(250)
                except Exception:
                    pass
                trade.get_by_text(re.compile(r"Pozisyonlar", re.I)).first.click()
                trade.wait_for_timeout(400)

                # liste tazelenmis olabilir — tekrar topla
                ekle_btns = []
                for el in trade.get_by_role("button", name=re.compile(r"^Ekle$")).all():
                    try:
                        box = el.bounding_box()
                        if box and box["y"] >= 700 and box["x"] >= 1200:
                            ekle_btns.append((box["y"], el))
                    except Exception:
                        continue
                ekle_btns.sort(key=lambda t: t[0])
                if i >= len(ekle_btns):
                    print("  Ekle yok")
                    continue

                ekle_btns[i][1].click(force=True)
                trade.wait_for_timeout(800)
                shot(trade, paths["shots"], f"prot_modal_{i}_{name}")

                if trade.get_by_text(re.compile(r"Kar al / Zarar kes", re.I)).count() == 0:
                    print("  modal acilmadi")
                    continue

                # Tetikleme placeholder'lari: 0=TP, 1=SL (modal sirasi)
                tetik = trade.get_by_placeholder(re.compile(r"Tetikleme|Trigger", re.I))
                print(f"  tetik count={tetik.count()}")
                if tetik.count() >= 2:
                    tetik.nth(0).click()
                    tetik.nth(0).fill(_fmt(tp))
                    tetik.nth(1).click()
                    tetik.nth(1).fill(_fmt(stop))
                else:
                    # Dialog inputlari
                    dlg = trade.locator("[role='dialog']")
                    inps = dlg.locator("input[type='text'], input[type='number']")
                    filled = 0
                    for j in range(inps.count()):
                        e = inps.nth(j)
                        if not e.is_visible():
                            continue
                        nm = (
                            (e.get_attribute("name") or "")
                            + (e.get_attribute("placeholder") or "")
                        ).lower()
                        if "volume" in nm or "miktar" in nm or "amount" in nm:
                            continue
                        if "percent" in nm or "mesafe" in nm or "%" in nm:
                            continue
                        if filled == 0:
                            e.fill(_fmt(tp))
                            filled = 1
                        elif filled == 1:
                            e.fill(_fmt(stop))
                            filled = 2
                            break
                    print(f"  filled={filled}")

                onay = trade.get_by_role("button", name=re.compile(r"^Onayla$", re.I))
                if onay.count():
                    onay.first.click(force=True)
                    trade.wait_for_timeout(1500)
                    print("  Onayla OK")
                else:
                    print("  Onayla yok")
                shot(trade, paths["shots"], f"prot_done_{i}_{name}")

            save_storage(context, paths["storage"])
        finally:
            browser.close()
    print("\nBitti — Pozisyonlar'da TP/SL degerlerini kontrol et.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
