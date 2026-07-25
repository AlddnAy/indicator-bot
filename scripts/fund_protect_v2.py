"""Pozisyon Ekle -> Kar al (TP) / Zarar kes (SL) dogru alanlara yaz."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# sirali: tipik UI XRP, DOGE, DOGE
LEVELS = [
    ("XRPUSDT", "SHORT", 1.1224, 1.0962),  # sl, tp
    ("DOGEUSDT", "LONG", 0.0736, 0.0752),
    ("DOGEUSDT", "LONG", 0.0736, 0.0752),
]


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


def _close_modals(page) -> None:
    for _ in range(4):
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        page.wait_for_timeout(100)


def _find_ekle_buttons(page) -> list:
    """Alt panel Pozisyonlar satirlarindaki Ekle / + butonlari."""
    found = []
    # 1) role=button name Ekle
    for el in page.get_by_role("button", name=re.compile(r"^Ekle$", re.I)).all():
        try:
            box = el.bounding_box()
            if not box or box["width"] < 10:
                continue
            # alt panel: y genellikle buyuk
            if box["y"] < 500:
                continue
            found.append((box["y"], box["x"], el, "btn-Ekle"))
        except Exception:
            continue
    # 2) text Ekle
    if len(found) < 1:
        for el in page.get_by_text(re.compile(r"^Ekle$", re.I)).all():
            try:
                box = el.bounding_box()
                if not box or box["y"] < 500:
                    continue
                found.append((box["y"], box["x"], el, "txt-Ekle"))
            except Exception:
                continue
    # 3) JS dump all Ekle-like
    if len(found) < 1:
        coords = page.evaluate(
            """() => {
              const out = [];
              for (const el of document.querySelectorAll('button, a, div, span')) {
                const t = (el.innerText || '').replace(/\\s+/g,' ').trim();
                if (t !== 'Ekle' && t !== '+ Ekle' && t !== '+') continue;
                const r = el.getBoundingClientRect();
                if (r.width < 8 || r.height < 8 || r.y < 500) continue;
                // TP/SL sutunu sagda
                if (r.x < 900) continue;
                out.push({x: r.x+r.width/2, y: r.y+r.height/2, t});
              }
              out.sort((a,b)=>a.y-b.y);
              return out;
            }"""
        )
        print(f"  js Ekle coords={coords}")
        return [("js", c) for c in coords]

    found.sort(key=lambda t: (t[0], t[1]))
    # dedupe by y proximity
    uniq = []
    for item in found:
        if any(abs(item[0] - u[0]) < 12 for u in uniq):
            continue
        uniq.append(item)
    return uniq


def _row_symbol_near(page, y: float) -> str:
    return page.evaluate(
        """(y) => {
          let best = '', bestD = 1e9;
          for (const el of document.querySelectorAll('*')) {
            const t = (el.innerText || '').replace(/\\s+/g,' ').trim();
            if (!/(DOGE|XRP).*USDT|DOGE|XRP/i.test(t)) continue;
            if (t.length > 80) continue;
            const r = el.getBoundingClientRect();
            if (Math.abs(r.y - y) > 30) continue;
            const d = Math.abs(r.y - y);
            if (d < bestD) { bestD = d; best = t; }
          }
          if (/XRP/i.test(best)) return 'XRPUSDT';
          if (/DOGE/i.test(best)) return 'DOGEUSDT';
          return '?';
        }""",
        y,
    )


def _fill_by_heading(page, heading: str, exclude: str, value: float) -> bool:
    candidates = page.evaluate(
        """({ heading, exclude }) => {
          const h = heading.toLowerCase();
          const ex = (exclude || '').toLowerCase();
          const out = [];
          for (const el of document.querySelectorAll('div,section,form,label')) {
            const t = (el.innerText || '').trim();
            if (!t) continue;
            const tl = t.toLowerCase();
            if (!tl.includes(h)) continue;
            if (ex && tl.includes(ex)) continue;
            if (t.length < 3 || t.length > 280) continue;
            const inputs = [...el.querySelectorAll(
              "input:not([type='checkbox']):not([type='radio']):not([type='hidden'])"
            )].filter(i => {
              const r = i.getBoundingClientRect();
              return r.width > 30 && r.height > 10;
            });
            if (!inputs.length) continue;
            const r = el.getBoundingClientRect();
            if (r.width < 40 || r.height < 20) continue;
            let input = inputs[0];
            const labs = [...el.querySelectorAll('*')].filter(
              n => (n.childElementCount === 0) && (n.innerText || '').trim() === 'Tetikleme'
            );
            if (labs.length) {
              const lb = labs[0].getBoundingClientRect();
              let best = null, bestD = 1e9;
              for (const inp of inputs) {
                const ib = inp.getBoundingClientRect();
                const d = Math.abs(ib.y - lb.y) + Math.max(0, ib.x - lb.x) * 0.2;
                if (d < bestD) { bestD = d; best = inp; }
              }
              if (best) input = best;
            }
            const id = 'pw-' + Math.random().toString(36).slice(2);
            input.setAttribute('data-pw-fill', id);
            out.push({ id, len: t.length, preview: t.slice(0, 70) });
          }
          out.sort((a,b) => a.len - b.len);
          return out.slice(0, 6);
        }""",
        {"heading": heading, "exclude": exclude},
    )
    if not candidates:
        # fallback: modal Tetikleme placeholders order TP then SL
        print(f"    no section {heading!r}, try placeholder fallback later")
        return False
    pick = candidates[0]
    print(f"    {heading!r} -> {pick['preview']!r} len={pick['len']}")
    loc = page.locator(f"input[data-pw-fill='{pick['id']}']")
    if loc.count() == 0:
        return False
    s = _fmt(value)
    try:
        loc.first.click(timeout=1500)
        page.keyboard.press("Control+a")
        page.keyboard.press("Backspace")
        loc.first.fill(s, timeout=1500)
        page.wait_for_timeout(120)
        got = loc.first.input_value(timeout=800)
        print(f"    wrote {s} got={got!r}")
        # tick yuvarlama: 1.0962 -> 1.096
        g = got.replace(",", ".")
        return bool(g) and (g == s or s.startswith(g) or g.startswith(s[: max(1, len(g) - 1)]))
    except Exception as e:
        print(f"    fill fail: {e}")
        return False


def _fill_placeholders(page, tp: float, sl: float) -> bool:
    tetik = page.get_by_placeholder(re.compile(r"Tetikleme|Trigger", re.I))
    n = tetik.count()
    print(f"    placeholder Tetikleme count={n}")
    if n < 2:
        return False
    try:
        tetik.nth(0).click()
        tetik.nth(0).fill(_fmt(tp))
        tetik.nth(1).click()
        tetik.nth(1).fill(_fmt(sl))
        page.wait_for_timeout(200)
        return True
    except Exception as e:
        print(f"    placeholder fill fail: {e}")
        return False


def _modal_errors(page) -> list[str]:
    return page.evaluate(
        """() => {
          const out = [];
          for (const el of document.querySelectorAll('div,span,p,li')) {
            const t = (el.innerText || '').trim();
            if (t.length < 8 || t.length > 140) continue;
            if (/olmalıdır|gerek|hata|geçersiz|düşük|yüksek/i.test(t)) out.push(t.slice(0,110));
          }
          return [...new Set(out)].slice(0, 8);
        }"""
    )


def _confirm(page) -> bool:
    btn = page.get_by_role("button", name=re.compile(r"^Onayla$", re.I))
    if btn.count() == 0:
        btn = page.get_by_text(re.compile(r"^Onayla$", re.I))
    if btn.count() == 0:
        return False
    b = btn.first
    try:
        b.click(timeout=2500)
        page.wait_for_timeout(1000)
        return True
    except Exception:
        try:
            b.click(force=True, timeout=2500)
            page.wait_for_timeout(1000)
            return True
        except Exception:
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
                page, context, settings, "DOGEUSDT", paths["shots"]
            )
            dismiss_blocking_overlays(trade)
            trade.set_viewport_size({"width": 1600, "height": 1000})
            trade.wait_for_timeout(400)
            trade.get_by_text(re.compile(r"Pozisyonlar", re.I)).first.click()
            trade.wait_for_timeout(1000)

            # debug all Ekle-like
            dbg = trade.query_selector_all("button, a, span, div")
            print("viewport + Pozisyonlar acik")
            ekles = _find_ekle_buttons(trade)
            print(f"Ekle bulundu: {len(ekles)}")
            for i, item in enumerate(ekles):
                if item[0] == "js":
                    print(f"  {i}: js {item[1]}")
                else:
                    print(f"  {i}: y={item[0]:.0f} x={item[1]:.0f} via={item[3]}")

            by_sym = {
                "XRPUSDT": ("SHORT", 1.1224, 1.0962),
                "DOGEUSDT": ("LONG", 0.0736, 0.0752),
            }
            if not ekles:
                trade.screenshot(
                    path=str(ROOT / "tmp_protect_final.png"), full_page=False
                )
                print("Ekle yok — tmp_protect_final.png")
                return 1

            # Her basaridan sonra Ekle kaybolur -> hep listedeki ILK Ekle'ye tikla
            for i in range(8):
                _close_modals(trade)
                trade.get_by_text(re.compile(r"Pozisyonlar", re.I)).first.click()
                trade.wait_for_timeout(500)
                ekles = _find_ekle_buttons(trade)
                print(f"\n--- tur {i} kalan Ekle={len(ekles)} ---")
                if not ekles:
                    break
                item = ekles[0]
                if item[0] == "js":
                    c = item[1]
                    trade.mouse.click(c["x"], c["y"])
                    y = c["y"]
                else:
                    y = item[0]
                    try:
                        item[2].click(force=True, timeout=2500)
                    except Exception:
                        box = item[2].bounding_box()
                        if not box:
                            print("  box yok")
                            break
                        trade.mouse.click(
                            box["x"] + box["width"] / 2,
                            box["y"] + box["height"] / 2,
                        )
                detected = _row_symbol_near(trade, y)
                cfg = by_sym.get(detected)
                if not cfg:
                    print(f"  bilinmeyen satir detected={detected} y={y:.0f}")
                    break
                side, sl, tp = cfg
                print(f"=== {detected} {side} TP={tp} SL={sl} (y~{y:.0f}) ===")
                trade.wait_for_timeout(1100)

                if trade.get_by_text(re.compile(r"Kar al\s*/\s*Zarar kes", re.I)).count() == 0:
                    print("  modal yok — yakin + ikonuna dene")
                    if item[0] == "js":
                        trade.mouse.click(item[1]["x"] - 36, item[1]["y"])
                    else:
                        trade.mouse.click(float(item[1]) - 36, float(item[0]))
                    trade.wait_for_timeout(900)
                if trade.get_by_text(re.compile(r"Kar al\s*/\s*Zarar kes", re.I)).count() == 0:
                    print("  modal hala yok")
                    trade.screenshot(
                        path=str(ROOT / f"tmp_protect_{i}_nomodal.png"),
                        full_page=False,
                    )
                    break

                ok_tp = _fill_by_heading(trade, "Kar al", "Zarar", tp)
                ok_sl = _fill_by_heading(trade, "Zarar kes", "Kar al", sl)
                # truncate tick OK say
                if not (ok_tp and ok_sl):
                    # deger yazildiysa truncation'i kabul et
                    if ok_tp is False and ok_sl is False:
                        print("  heading fill fail -> placeholder")
                        _fill_placeholders(trade, tp, sl)

                errs = _modal_errors(trade)
                if errs:
                    print("  HATA:", errs)
                trade.screenshot(
                    path=str(ROOT / f"tmp_protect_{i}_filled.png"), full_page=False
                )

                if _confirm(trade):
                    trade.wait_for_timeout(700)
                    still = trade.get_by_text(
                        re.compile(r"Kar al\s*/\s*Zarar kes", re.I)
                    ).count()
                    print(f"  Onayla; modal_still={still > 0}")
                    if still:
                        print("  HATA after:", _modal_errors(trade))
                        _close_modals(trade)
                        break
                else:
                    print("  Onayla FAIL")
                    _close_modals(trade)
                    break

            trade.get_by_text(re.compile(r"Pozisyonlar", re.I)).first.click()
            trade.wait_for_timeout(600)
            trade.screenshot(path=str(ROOT / "tmp_protect_final.png"), full_page=False)
            save_storage(context, paths["storage"])
            print("\nBitti -> tmp_protect_final.png")
        finally:
            context.close()
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
