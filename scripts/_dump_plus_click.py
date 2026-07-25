#!/usr/bin/env python3
from __future__ import annotations
import os, re, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

def _load():
    p = ROOT / ".env"
    if not p.is_file(): return
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line=line.strip()
        if not line or line.startswith("#") or "=" not in line: continue
        k,v=line.split("=",1); os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

def main():
    _load()
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(Path(os.environ["LOCALAPPDATA"])/"ms-playwright")
    from playwright.sync_api import sync_playwright
    from indicator_bot.infrastructure.config import load_settings
    from indicator_bot.infrastructure.fund.playwright_orders import _open_trade_page
    from indicator_bot.infrastructure.fund.playwright_terminal import (
        default_paths, ensure_dirs, launch_browser, select_symbol, shot
    )
    settings = load_settings()
    paths = default_paths(Path(settings.db_path).resolve().parent)
    ensure_dirs(paths)
    with sync_playwright() as p:
        browser, context, page = launch_browser(p, headless=False, storage_path=paths["storage"], settings=settings)
        try:
            trade = _open_trade_page(page, context, settings, "XRPUSDT", paths["shots"])
            select_symbol(trade, "XRPUSDT")
            trade.get_by_text(re.compile("Pozisyonlar", re.I)).first.click()
            trade.wait_for_timeout(800)
            shot(trade, paths["shots"], "dump_pos")
            # Dump every button near XRP text
            for i, el in enumerate(trade.locator("button").all()[:100]):
                try:
                    box = el.bounding_box()
                    if not box or box["y"] < 500:  # bottom panel roughly
                        continue
                    t = (el.inner_text() or "").replace("\n"," ")[:40]
                    aria = el.get_attribute("aria-label") or ""
                    title = el.get_attribute("title") or ""
                    cls = (el.get_attribute("class") or "")[:60]
                    print(f"y={box['y']:.0f} x={box['x']:.0f} txt={t!r} aria={aria!r} title={title!r} cls={cls}")
                except Exception:
                    pass
            # Try click last few high-y plus-like buttons
            cands = []
            for el in trade.locator("button").all():
                try:
                    box = el.bounding_box()
                    if not box or box["y"] < 550: continue
                    t = (el.inner_text() or "").strip()
                    aria = (el.get_attribute("aria-label") or "").lower()
                    if t in ("+", "E", "") or "add" in aria or "tp" in aria or "sl" in aria:
                        cands.append((box["y"], box["x"], el, t, aria))
                except Exception:
                    pass
            cands.sort()
            print("CANDS", len(cands))
            for y,x,el,t,aria in cands[:12]:
                print(" try", y, x, t, aria)
                el.click(force=True)
                trade.wait_for_timeout(600)
                if trade.get_by_text(re.compile(r"Kar al / Zarar kes", re.I)).count():
                    print("OPENED modal at", y, x, t)
                    shot(trade, paths["shots"], "dump_modal_open")
                    # fill tetikleme
                    root = trade.locator("[role='dialog']").last
                    if root.count()==0:
                        root = trade.locator("text=Kar al / Zarar kes").locator("xpath=ancestor::div[contains(@class,'')][1]")
                    # fill by label Kar al / Zarar kes sections
                    # all inputs in dialog
                    inps = trade.locator("[role='dialog'] input, [data-portaled-element] input")
                    print("dialog inputs", inps.count())
                    for j in range(inps.count()):
                        e=inps.nth(j)
                        print(j, e.get_attribute("name"), e.get_attribute("placeholder"), e.is_visible())
                    # TP=1.0962 SL=1.1224 for XRP short
                    # find Tetikleme under Kar al then Zarar kes
                    # Strategy: fill placeholders Tetikleme in order
                    tetiks = trade.get_by_placeholder(re.compile("Tetikleme|Trigger", re.I))
                    print("tetik placeholders", tetiks.count())
                    if tetiks.count()>=2:
                        tetiks.nth(0).fill("1.0962")
                        tetiks.nth(1).fill("1.1224")
                    else:
                        # visible text inputs excluding amount
                        filled=0
                        for j in range(inps.count()):
                            e=inps.nth(j)
                            if not e.is_visible(): continue
                            nm=(e.get_attribute("name") or "")+(e.get_attribute("placeholder") or "")
                            if "volume" in nm.lower() or "miktar" in nm.lower(): continue
                            if "percent" in nm.lower() or "%" in nm: continue
                            if filled==0:
                                e.fill("1.0962"); filled=1
                            elif filled==1:
                                e.fill("1.1224"); filled=2; break
                    trade.get_by_role("button", name=re.compile(r"^Onayla$", re.I)).first.click(force=True)
                    trade.wait_for_timeout(1500)
                    shot(trade, paths["shots"], "dump_after_onay")
                    print("DONE XRP attempt")
                    break
                else:
                    trade.keyboard.press("Escape")
                    trade.wait_for_timeout(200)
        finally:
            browser.close()
    return 0

if __name__=="__main__":
    raise SystemExit(main())
