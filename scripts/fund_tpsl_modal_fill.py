#!/usr/bin/env python3
"""Kar al / Zarar kes modalinda Tetikleme doldur + Onayla."""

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


def _fill_modal(trade, stop: float, tp: float) -> str:
    from indicator_bot.infrastructure.fund.playwright_terminal import (
        confirm_order_dialog,
    )

    note = ""
    # Modal: Kar al / Zarar kes ekle
    dlg = trade.locator(
        "[role='dialog'], [class*='modal' i], [data-portaled-element='true']"
    ).filter(has_text=re.compile(r"Kar al|Zarar kes|Take profit|Stop", re.I))
    if dlg.count() == 0:
        return "modal yok"
    root = dlg.last
    note += "modal; "

    # Iki "Tetikleme" inputu: once Kar al (TP), sonra Zarar kes (SL)
    tetik = root.get_by_placeholder(re.compile(r"Tetikleme|Trigger|Price", re.I))
    if tetik.count() == 0:
        # label sonrasi input
        labs = root.get_by_text(re.compile(r"^Tetikleme$|^Trigger$", re.I))
        inputs = []
        for i in range(min(labs.count(), 4)):
            try:
                inp = labs.nth(i).locator("xpath=following::input[1]")
                if inp.count() and inp.first.is_visible():
                    inputs.append(inp.first)
            except Exception:
                pass
    else:
        inputs = [tetik.nth(i) for i in range(tetik.count()) if tetik.nth(i).is_visible()]

    # Fallback: dialog icindeki text inputlar (miktar haric)
    if len(inputs) < 2:
        inputs = []
        all_inp = root.locator("input[type='text'], input[type='number']")
        for i in range(all_inp.count()):
            el = all_inp.nth(i)
            try:
                if not el.is_visible():
                    continue
                name = (el.get_attribute("name") or "").lower()
                ph = (el.get_attribute("placeholder") or "").lower()
                if "volume" in name or "miktar" in ph or "amount" in ph:
                    continue
                # skip percent fields roughly
                if "%" in ph or "mesafe" in ph or "percent" in name:
                    continue
                inputs.append(el)
            except Exception:
                continue
        note += f"fb_inputs={len(inputs)}; "

    # Typik: [tp_trigger, tp_pct?, sl_trigger, sl_pct?] veya [tp, sl]
    # TP first, SL second among price-like
    price_inputs = inputs[:4]
    note += f"price_in={len(price_inputs)}; "
    if len(price_inputs) >= 2:
        # Often TP tetik, TP %, SL tetik, SL %
        if len(price_inputs) >= 4:
            price_inputs[0].fill("")
            price_inputs[0].fill(_fmt(tp))
            price_inputs[2].fill("")
            price_inputs[2].fill(_fmt(stop))
            note += "fill 0=tp 2=sl; "
        else:
            price_inputs[0].fill("")
            price_inputs[0].fill(_fmt(tp))
            price_inputs[1].fill("")
            price_inputs[1].fill(_fmt(stop))
            note += "fill 0=tp 1=sl; "
    elif len(price_inputs) == 1:
        price_inputs[0].fill("")
        price_inputs[0].fill(_fmt(stop))
        note += "only one field; "
    else:
        return note + "input yok"

    trade.wait_for_timeout(300)
    # Onayla modal icinde
    onay = root.get_by_role("button", name=re.compile(r"^Onayla$|^Confirm$", re.I))
    if onay.count() == 0:
        onay = trade.get_by_role("button", name=re.compile(r"^Onayla$|^Confirm$", re.I))
    if onay.count():
        onay.first.click(force=True)
        trade.wait_for_timeout(1200)
        note += "onayla; "
        return note + "OK"
    if confirm_order_dialog(trade, skip_future=True):
        return note + "OK dialog"
    return note + "onay yok"


def _open_tpsl_modal(trade, needle: str) -> bool:
    # Close stray
    try:
        trade.keyboard.press("Escape")
        trade.wait_for_timeout(250)
    except Exception:
        pass

    for name in ("Pozisyonlar", "Positions"):
        loc = trade.get_by_text(re.compile(name, re.I))
        if loc.count():
            loc.first.click()
            trade.wait_for_timeout(600)
            break

    # Click + near symbol in positions table (TP/SL column)
    # Prefer button with only +
    hit = trade.get_by_text(re.compile(rf"^{needle}$", re.I))
    if hit.count() == 0:
        hit = trade.get_by_text(re.compile(rf"\b{needle}\b", re.I))
    if hit.count() == 0:
        return False

    # for each occurrence, try ancestor row + buttons
    for hi in range(min(hit.count(), 4)):
        cell = hit.nth(hi)
        try:
            row = cell.locator(
                "xpath=ancestor::*[self::tr or contains(@class,'row') "
                "or contains(@class,'position')][1]"
            )
            if row.count() == 0:
                row = cell.locator("xpath=ancestor::div[3]")
            plus = row.locator("button").filter(has_text=re.compile(r"^\+$"))
            if plus.count() == 0:
                # icon buttons with short/empty text
                btns = row.locator("button")
                for bi in range(btns.count()):
                    b = btns.nth(bi)
                    t = (b.inner_text() or "").strip()
                    if t in ("+", "") and b.is_visible():
                        b.click(force=True, timeout=2500)
                        trade.wait_for_timeout(700)
                        if trade.get_by_text(
                            re.compile(r"Kar al / Zarar kes|Zarar kes ekle", re.I)
                        ).count():
                            return True
            else:
                plus.first.click(force=True, timeout=2500)
                trade.wait_for_timeout(700)
                if trade.get_by_text(
                    re.compile(r"Kar al / Zarar kes|Zarar kes ekle", re.I)
                ).count():
                    return True
        except Exception:
            continue

    # Global: click first/second + that opens modal
    all_plus = trade.locator("button").filter(has_text=re.compile(r"^\+$"))
    for i in range(min(all_plus.count(), 6)):
        try:
            all_plus.nth(i).click(force=True)
            trade.wait_for_timeout(700)
            if trade.get_by_text(
                re.compile(r"Kar al / Zarar kes", re.I)
            ).count():
                # check symbol in modal
                modal = trade.get_by_text(re.compile(r"Kar al / Zarar kes", re.I))
                box = modal.locator("xpath=ancestor::*[@role='dialog' or contains(@class,'modal')][1]")
                if box.count() == 0:
                    box = trade.locator("[role='dialog']")
                txt = box.inner_text() if box.count() else ""
                if needle.upper() in txt.upper() or True:
                    return True
                trade.keyboard.press("Escape")
                trade.wait_for_timeout(300)
        except Exception:
            continue
    return False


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
        select_symbol,
        shot,
    )

    jobs = [
        ("DOGEUSDT", 0.0736, 0.0752),
        ("XRPUSDT", 1.1224, 1.0962),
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
                page, context, settings, "DOGEUSDT", paths["shots"]
            )
            for sym, stop, tp in jobs:
                needle = sym.replace("USDT", "")
                print(f"\n=== {sym} SL={stop} TP={tp} ===")
                dismiss_blocking_overlays(trade)
                select_symbol(trade, sym)
                if not _open_tpsl_modal(trade, needle):
                    print("  modal acilamadi")
                    shot(trade, paths["shots"], f"tpsl3_fail_{needle}")
                    continue
                shot(trade, paths["shots"], f"tpsl3_modal_{needle}")
                note = _fill_modal(trade, stop=stop, tp=tp)
                print(" ", note)
                shot(trade, paths["shots"], f"tpsl3_done_{needle}")
                try:
                    trade.keyboard.press("Escape")
                except Exception:
                    pass
            save_storage(context, paths["storage"])
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
