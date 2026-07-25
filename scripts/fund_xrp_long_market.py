#!/usr/bin/env python3
"""XRP LONG market — overlay temizle, CTA+Onayla, TP/SL."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ENTRY_REF = 1.111
STOP_DIST = 0.0131
BALANCE = 10_000.0
FUND_RISK_R = 0.5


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
    return f"{v:.8f}".rstrip("0").rstrip(".") or "0"


def _nuke_overlays(page) -> None:
    """Pozisyon detay vb. portaled overlay'leri kapat (emir onayina dokunma)."""
    for _ in range(6):
        info = page.evaluate(
            """() => {
              const ports = [...document.querySelectorAll('[data-portaled-element="true"]')];
              if (!ports.length) return {n:0, texts:[]};
              const texts = ports.map(p => (p.innerText||'').slice(0,80).replace(/\\s+/g,' '));
              // Pozisyon detay: Pozisyonu kapat var, Onayla yok
              for (const p of ports) {
                const t = p.innerText || '';
                if (/Pozisyonu kapat/i.test(t) && !/Onayla/i.test(t)) {
                  // X / close button
                  const btns = [...p.querySelectorAll('button')];
                  for (const b of btns) {
                    const bt = (b.innerText||'').trim();
                    if (!bt || bt === '×' || bt === 'X' || /kapat|close/i.test(bt)) {
                      if (!/Pozisyonu kapat/i.test(bt)) { b.click(); return {n:1, texts, closed: bt||'x'}; }
                    }
                  }
                  // ustteki ikon button
                  if (btns.length) { btns[btns.length-1].click(); return {n:1, texts, closed:'last'}; }
                }
              }
              return {n: ports.length, texts};
            }"""
        )
        print(f"  overlay: {info}")
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        if not info or info.get("n", 0) == 0:
            break
    # kaldiysa DOM'dan pointer-events kapat (son care)
    page.evaluate(
        """() => {
          for (const p of document.querySelectorAll('[data-portaled-element="true"]')) {
            const t = p.innerText || '';
            if (/Pozisyonu kapat/i.test(t) && !/Onayla/i.test(t)) {
              p.style.display = 'none';
            }
          }
        }"""
    )


def _force_market_and_qty(page, qty_s: str) -> None:
    from indicator_bot.infrastructure.fund.playwright_terminal import (
        dismiss_blocking_overlays,
        set_side,
    )

    dismiss_blocking_overlays(page)
    set_side(page, "LONG")
    # Piyasa sec
    for label in ("Emir tipi", "Limit", "Piyasa", "Market"):
        loc = page.get_by_text(label, exact=True)
        for i in range(min(loc.count(), 5)):
            box = loc.nth(i).bounding_box()
            if box and box["x"] < 480 and box["y"] < 420:
                loc.nth(i).click(force=True)
                page.wait_for_timeout(250)
                break
    for name in ("Piyasa", "Market"):
        opt = page.get_by_role("option", name=re.compile(rf"^{name}$", re.I))
        if opt.count():
            opt.first.click(force=True)
            break
        t = page.get_by_text(name, exact=True)
        for i in range(min(t.count(), 6)):
            box = t.nth(i).bounding_box()
            if box and box["x"] < 500:
                t.nth(i).click(force=True)
                break

    page.evaluate(
        """(qty) => {
          const inputs = [...document.querySelectorAll('input')].filter(i => {
            const r = i.getBoundingClientRect();
            const ty = (i.type||'').toLowerCase();
            if (['checkbox','radio','hidden'].includes(ty)) return false;
            return r.x < 480 && r.y > 200 && r.y < 520 && r.width > 50;
          });
          const target = inputs.length >= 2 ? inputs[inputs.length-1] : inputs[0];
          if (!target) return false;
          const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;
          setter.call(target, qty);
          target.dispatchEvent(new Event('input', {bubbles:true}));
          target.dispatchEvent(new Event('change', {bubbles:true}));
          return true;
        }""",
        qty_s,
    )
    page.wait_for_timeout(300)


def _click_uzun_cta(page) -> bool:
    clicked = page.evaluate(
        """() => {
          const btns = [...document.querySelectorAll('button, [role="button"]')];
          for (const b of btns) {
            const t = (b.innerText||'').replace(/\\s+/g,' ').trim();
            if (/^Uzun\\s*\\(alış\\)\\s*XRP$/i.test(t) || /^Uzun\\s*\\(.*\\)\\s*XRP$/i.test(t)) {
              b.click();
              return t;
            }
          }
          for (const b of btns) {
            const t = (b.innerText||'').replace(/\\s+/g,' ').trim();
            if (/Uzun.*XRP/i.test(t) && t.length < 40) { b.click(); return t; }
          }
          return null;
        }"""
    )
    print(f"  CTA click: {clicked!r}")
    return bool(clicked)


def _click_onayla(page) -> bool:
    page.wait_for_timeout(400)
    ok = page.evaluate(
        """() => {
          const btns = [...document.querySelectorAll('button, [role="button"]')];
          for (const b of btns) {
            const t = (b.innerText||'').trim();
            if (t === 'Onayla' || t === 'Confirm') { b.click(); return t; }
          }
          return null;
        }"""
    )
    print(f"  Onayla: {ok!r}")
    page.wait_for_timeout(1200)
    return bool(ok)


def _fill_tpsl(page, tp: float, stop: float) -> bool:
    def fill(heading: str, exclude: str, value: float) -> bool:
        cands = page.evaluate(
            """({ heading, exclude }) => {
              const h = heading.toLowerCase(), ex=(exclude||'').toLowerCase();
              const out=[];
              for (const el of document.querySelectorAll('div,section,form')) {
                const t=(el.innerText||'').trim(), tl=t.toLowerCase();
                if (!tl.includes(h) || (ex && tl.includes(ex))) continue;
                if (t.length<3||t.length>280) continue;
                const inputs=[...el.querySelectorAll(
                  "input:not([type='checkbox']):not([type='radio']):not([type='hidden'])"
                )].filter(i=>i.getBoundingClientRect().width>30);
                if (!inputs.length) continue;
                let input=inputs[0];
                const labs=[...el.querySelectorAll('*')].filter(
                  n=>n.childElementCount===0 && (n.innerText||'').trim()==='Tetikleme');
                if (labs.length){
                  const lb=labs[0].getBoundingClientRect();
                  let best=null,bestD=1e9;
                  for (const inp of inputs){
                    const d=Math.abs(inp.getBoundingClientRect().y-lb.y);
                    if(d<bestD){bestD=d;best=inp;}
                  }
                  if(best) input=best;
                }
                const id='pw-'+Math.random().toString(36).slice(2);
                input.setAttribute('data-pw-fill', id);
                out.push({id,len:t.length});
              }
              out.sort((a,b)=>a.len-b.len);
              return out.slice(0,3);
            }""",
            {"heading": heading, "exclude": exclude},
        )
        if not cands:
            return False
        loc = page.locator(f"input[data-pw-fill='{cands[0]['id']}']")
        s = _fmt(value)
        loc.first.click()
        page.keyboard.press("Control+a")
        page.keyboard.press("Backspace")
        loc.first.fill(s)
        print(f"    {heading}={s}")
        return True

    a = fill("Kar al", "Zarar", tp)
    b = fill("Zarar kes", "Kar al", stop)
    _click_onayla(page)
    return a and b


def main() -> int:
    _load_dotenv()
    os.environ.setdefault(
        "PLAYWRIGHT_BROWSERS_PATH",
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"),
    )

    risk_quote = BALANCE * (FUND_RISK_R / 100.0)
    qty = risk_quote / STOP_DIST
    stop = ENTRY_REF - STOP_DIST
    tp = ENTRY_REF + STOP_DIST
    qty_s = f"{qty:.4f}".rstrip("0").rstrip(".")

    print(f"=== XRP LONG MARKET qty={qty_s} SL={stop:g} TP={tp:g} ===")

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
    )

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
            _nuke_overlays(trade)
            select_symbol(trade, "XRPUSDT")
            _nuke_overlays(trade)

            _force_market_and_qty(trade, qty_s)
            margin = trade.evaluate(
                """() => {
                  const t = document.body.innerText || '';
                  const m = t.match(/Marjin etkisi\\s*([\\d.,]+)/i);
                  return m ? m[1] : '?';
                }"""
            )
            print(f"  marjin etkisi: {margin}")
            trade.screenshot(path=str(ROOT / "tmp_xrp_before_submit.png"))

            _nuke_overlays(trade)
            if not _click_uzun_cta(trade):
                print("FAIL: CTA yok")
                return 1
            if not _click_onayla(trade):
                trade.wait_for_timeout(800)
                _click_onayla(trade)
            trade.wait_for_timeout(2000)
            _nuke_overlays(trade)
            trade.screenshot(path=str(ROOT / "tmp_xrp_after_submit.png"))

            # satirlar
            rows = trade.evaluate(
                """() => {
                  const out=[];
                  for (const el of document.querySelectorAll('div,tr')) {
                    const t=(el.innerText||'').replace(/\\s+/g,' ').trim();
                    if (t.length<20||t.length>200) continue;
                    if (!/XRP/.test(t)) continue;
                    if (!/(Uzun|Kısa)/.test(t)) continue;
                    out.push(t.slice(0,180));
                  }
                  return [...new Set(out)].slice(0,8);
                }"""
            )
            print(f"  rows: {rows}")
            if not any("Uzun" in r for r in rows):
                print("FAIL: XRP LONG yok — kullanilan marjin / toast kontrol")
                toast = trade.evaluate(
                    """() => [...document.querySelectorAll('*')]
                      .map(e=>(e.innerText||'').trim())
                      .filter(t=>/Emir gönderildi|hata|başarısız|error/i.test(t) && t.length<120)
                      .slice(0,5)"""
                )
                print(f"  toast: {toast}")
                save_storage(context, paths["storage"])
                return 1

            # TP/SL
            for el in trade.get_by_role("button", name=re.compile(r"^Ekle$", re.I)).all():
                box = el.bounding_box()
                if not box or box["y"] < 500:
                    continue
                near = trade.evaluate(
                    """(y)=>{
                      for (const el of document.querySelectorAll('*')){
                        const t=(el.innerText||'').replace(/\\s+/g,' ').trim();
                        if(t.length>120) continue;
                        const r=el.getBoundingClientRect();
                        if(Math.abs(r.y-y)>28) continue;
                        if(/XRP/i.test(t)&&/Uzun/i.test(t)) return true;
                      }
                      return false;
                    }""",
                    box["y"],
                )
                if near:
                    el.click(force=True)
                    trade.wait_for_timeout(900)
                    _fill_tpsl(trade, tp=tp, stop=stop)
                    break

            trade.wait_for_timeout(700)
            final = trade.evaluate(
                """() => {
                  for (const el of document.querySelectorAll('div,tr')) {
                    const t=(el.innerText||'').replace(/\\s+/g,' ').trim();
                    if (/XRP/.test(t) && /Uzun/.test(t) && t.length<220) return t.slice(0,200);
                  }
                  return '';
                }"""
            )
            print(f"  final: {final}")
            trade.screenshot(path=str(ROOT / "tmp_xrp_long_done.png"))
            save_storage(context, paths["storage"])
            print("OK")
            return 0
        finally:
            context.close()
            browser.close()


if __name__ == "__main__":
    raise SystemExit(main())
