#!/usr/bin/env python3
"""Pozisyon satirindaki + ikonuna basarak TP/SL ekle (DOGE + XRP)."""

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
    s = f"{v:.10f}".rstrip("0").rstrip(".")
    return s or "0"


def _set_one(trade, symbol: str, stop: float, tp: float, shots: Path) -> dict:
    from indicator_bot.infrastructure.fund.playwright_terminal import (
        confirm_order_dialog,
        dismiss_blocking_overlays,
        select_symbol,
        shot,
    )

    needle = symbol.upper().replace("USDT", "").replace("USD", "").strip()
    out = {"symbol": symbol, "ok": False, "detail": ""}

    dismiss_blocking_overlays(trade)
    try:
        trade.keyboard.press("Escape")
        trade.wait_for_timeout(300)
    except Exception:
        pass

    select_symbol(trade, symbol)
    for name in ("Pozisyonlar", "Positions"):
        loc = trade.get_by_text(re.compile(rf"{name}", re.I))
        if loc.count():
            loc.first.click()
            trade.wait_for_timeout(700)
            break

    # Satir: DOGE / XRP metni iceren pozisyon satiri
    # Icon butonlar: +, veya title/aria
    row = trade.locator(
        f"xpath=//*[contains(@class,'row') or self::tr or contains(@class,'position')]"
        f"[.//text()[contains(., '{needle}')]]"
    )
    if row.count() == 0:
        # genis: en yakin container
        hit = trade.get_by_text(re.compile(rf"^{needle}$", re.I))
        if hit.count() == 0:
            hit = trade.get_by_text(re.compile(rf"\b{needle}\b", re.I))
        if hit.count() == 0:
            out["detail"] = "satir yok"
            shot(trade, shots, f"tpsl2_nosym_{needle}")
            return out
        row = hit.first.locator("xpath=ancestor::*[self::tr or contains(@class,'row')][1]")

    r0 = row.first
    shot(trade, shots, f"tpsl2_row_{needle}")

    # Once + butonlarini row icinde dene
    plus = r0.locator(
        "button:has-text('+'), [role='button']:has-text('+'), "
        "button[aria-label*='TP' i], button[aria-label*='SL' i], "
        "button[aria-label*='stop' i], button[aria-label*='take' i], "
        "button[title*='TP' i], button[title*='SL' i]"
    )
    clicked = False
    if plus.count() > 0:
        try:
            plus.first.click(force=True, timeout=3000)
            clicked = True
        except Exception as e:
            out["detail"] += f"plus click fail:{e}; "

    if not clicked:
        # Row icindeki tum icon butonlar (metinsiz)
        buttons = r0.locator("button")
        for i in range(buttons.count()):
            b = buttons.nth(i)
            try:
                txt = (b.inner_text() or "").strip()
                if txt and txt not in ("+", "E", ""):
                    continue
                if not b.is_visible():
                    continue
                b.click(force=True, timeout=2000)
                clicked = True
                out["detail"] += f"iconbtn[{i}]; "
                break
            except Exception:
                continue

    if not clicked:
        # Fallback: ekrandaki tum + (pozisyon alaninda)
        all_plus = trade.get_by_role("button", name=re.compile(r"^\+$"))
        if all_plus.count() == 0:
            all_plus = trade.locator("button").filter(has_text=re.compile(r"^\+$"))
        # symbol satirina yakin olan: DOGE icin index 0/1, XRP once
        idx = 0
        if needle == "DOGE" and all_plus.count() >= 3:
            idx = 2  # XRP sonra DOGE (+,+)
        if all_plus.count() > idx:
            try:
                all_plus.nth(idx).click(force=True)
                clicked = True
                out["detail"] += f"global+[{idx}]; "
            except Exception as e:
                out["detail"] += f"global+ fail:{e}; "

    trade.wait_for_timeout(800)
    shot(trade, shots, f"tpsl2_after_plus_{needle}")
    if not clicked:
        out["detail"] += "plus yok"
        return out

    # Dialog / inline form: fiyat inputlari
    dismiss_blocking_overlays(trade)
    # TP/SL toggle aciksa leave
    for label in ("TP/SL", "Stop Loss", "Take Profit", "Zarar Durdur", "Kar Al"):
        t = trade.get_by_text(label, exact=False)
        if t.count() and t.first.is_visible():
            out["detail"] += f"see:{label}; "

    # Checkbox/toggle TP/SL
    toggle = trade.locator(
        "input[name='withProtectionOrders'], "
        "[role='switch'], input[type='checkbox']"
    )
    try:
        if toggle.count() and toggle.first.is_visible():
            if not toggle.first.is_checked():
                toggle.first.check(force=True)
                out["detail"] += "toggle on; "
    except Exception:
        try:
            trade.get_by_text("TP/SL", exact=False).first.click(force=True)
            out["detail"] += "tpsl text click; "
        except Exception:
            pass

    trade.wait_for_timeout(400)
    # Fill SL then TP into visible inputs (order: stop, tp)
    inputs = trade.locator(
        "input[name='price'], input[name*='stop' i], input[name*='tp' i], "
        "input[name*='take' i], input[type='text'], input[type='number']"
    )
    visibles = []
    for i in range(min(inputs.count(), 12)):
        el = inputs.nth(i)
        try:
            if el.is_visible():
                name = (el.get_attribute("name") or "") + " " + (
                    el.get_attribute("placeholder") or ""
                )
                visibles.append((i, el, name.lower()))
        except Exception:
            continue
    out["detail"] += f"inputs={len(visibles)}; "

    # Prefer named
    stop_el = tp_el = None
    for i, el, name in visibles:
        if stop_el is None and any(k in name for k in ("stop", "sl", "zarar")):
            stop_el = el
        if tp_el is None and any(k in name for k in ("take", "tp", "profit", "kar")):
            tp_el = el
    numbered = [el for _, el, _ in visibles if el != stop_el and el != tp_el]
    if stop_el is None and numbered:
        stop_el = numbered[0]
    if tp_el is None and len(numbered) > 1:
        tp_el = numbered[1]
    elif tp_el is None and numbered:
        # tek input kaldıysa once stop yazilmis olabilir; ikinci deneme ayri
        pass

    filled = 0
    if stop_el is not None:
        stop_el.fill("")
        stop_el.fill(_fmt(stop))
        filled += 1
    if tp_el is not None:
        tp_el.fill("")
        tp_el.fill(_fmt(tp))
        filled += 1
    # sadece bir alan acildiysa ayri ayri
    if filled == 0 and visibles:
        visibles[0][1].fill("")
        visibles[0][1].fill(_fmt(stop))
        filled = 1

    # Confirm
    if confirm_order_dialog(trade, skip_future=True):
        out["ok"] = True
        out["detail"] += "confirm dialog; "
    else:
        for name in ("Onayla", "Confirm", "Kaydet", "Save", "Uygula", "Ekle"):
            b = trade.get_by_role("button", name=re.compile(rf"^{name}$", re.I))
            if b.count() and b.first.is_visible():
                b.first.click(force=True)
                trade.wait_for_timeout(900)
                out["ok"] = True
                out["detail"] += f"btn:{name}; "
                break

    # TP ayri + gerekirse
    if filled < 2:
        trade.wait_for_timeout(500)
        # tekrar + ikinci
        plus2 = r0.locator("button:has-text('+'), [role='button']:has-text('+')")
        if plus2.count() >= 1:
            try:
                plus2.first.click(force=True)
                trade.wait_for_timeout(500)
                inputs2 = trade.locator("input[type='text'], input[type='number']")
                for i in range(min(inputs2.count(), 6)):
                    el = inputs2.nth(i)
                    if el.is_visible():
                        el.fill("")
                        el.fill(_fmt(tp))
                        break
                confirm_order_dialog(trade, skip_future=True)
                for name in ("Onayla", "Confirm", "Kaydet", "Ekle"):
                    b = trade.get_by_role("button", name=re.compile(rf"^{name}$", re.I))
                    if b.count() and b.first.is_visible():
                        b.first.click(force=True)
                        break
                out["detail"] += "second+; "
            except Exception as e:
                out["detail"] += f"second fail:{e}; "

    shot(trade, shots, f"tpsl2_done_{needle}")
    try:
        trade.keyboard.press("Escape")
    except Exception:
        pass
    return out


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
        ensure_dirs,
        launch_browser,
        save_storage,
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
                print(f"\n=== {sym} SL={stop} TP={tp} ===")
                r = _set_one(trade, sym, stop, tp, paths["shots"])
                print(r)
            save_storage(context, paths["storage"])
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
