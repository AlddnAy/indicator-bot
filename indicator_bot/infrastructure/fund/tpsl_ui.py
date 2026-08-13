"""Breakout Pozisyonlar — Kar al / Zarar kes TP/SL (Playwright)."""

from __future__ import annotations

import logging
import re
import time
from typing import Any

logger = logging.getLogger(__name__)


def symbol_needle(symbol: str) -> str:
    return (
        (symbol or "")
        .upper()
        .replace(".P", "")
        .replace("USDT", "")
        .replace("USD", "")
        .strip()
    )


def side_tr(side: str | None) -> str:
    side_u = (side or "").upper()
    if side_u in ("LONG", "BUY", "AL"):
        return "Uzun"
    if side_u in ("SHORT", "SELL", "SAT"):
        return "Kısa"
    return ""


def dismiss_position_detail(page: Any) -> None:
    """Pozisyon detay popup emir/CTA'yı engellemesin."""
    try:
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
    except Exception:  # noqa: BLE001
        pass
    for _ in range(2):
        try:
            page.keyboard.press("Escape")
            page.wait_for_timeout(80)
        except Exception:  # noqa: BLE001
            break


def open_positions_tab(page: Any) -> None:
    """Alt panel / sekme — Pozisyonlar sekmesine geç."""
    for name in ("Pozisyonlar", "Positions", "Open Positions", "Open positions"):
        for factory in (
            lambda n=name: page.get_by_role("tab", name=re.compile(re.escape(n), re.I)),
            lambda n=name: page.get_by_role("button", name=re.compile(re.escape(n), re.I)),
            lambda n=name: page.get_by_text(re.compile(rf"^{re.escape(n)}$", re.I)),
            lambda n=name: page.locator(f'[aria-label*="{name}" i]'),
        ):
            try:
                tab = factory()
                if tab.count() > 0 and tab.first.is_visible():
                    tab.first.click(force=True, timeout=2500)
                    page.wait_for_timeout(450)
                    return
            except Exception:  # noqa: BLE001
                continue


def position_row_visible(page: Any, *, symbol: str, side: str | None) -> bool:
    """Pozisyonlar sekmesinde sembol+yön satırı şu an görünüyor mu?"""
    needle = symbol_needle(symbol)
    tr = side_tr(side)
    side_u = (side or "").upper()
    side_en = (
        "Long"
        if side_u in ("LONG", "BUY", "AL")
        else ("Short" if side_u in ("SHORT", "SELL", "SAT") else "")
    )
    dismiss_position_detail(page)
    open_positions_tab(page)
    page.wait_for_timeout(350)
    return bool(
        page.evaluate(
            """({ needle, sideTr, sideEn }) => {
              for (const el of document.querySelectorAll('div,tr')) {
                const t = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                if (t.length < 20 || t.length > 240) continue;
                if (!new RegExp(needle, 'i').test(t)) continue;
                if (sideTr && !t.includes(sideTr) && !(sideEn && t.includes(sideEn)))
                  continue;
                if (!/USD|USDT/i.test(t)) continue;
                const r = el.getBoundingClientRect();
                if (r.y < 350) continue;
                if (/Ekle|Add|TP\\s*\\/\\s*SL|\\d\\s*TP/i.test(t) || /2x/.test(t))
                  return true;
              }
              return false;
            }""",
            {"needle": needle, "sideTr": tr, "sideEn": side_en},
        )
    )


def _position_scan_tickers() -> list[str]:
    """Breakout pozisyon listesinde aranacak ticker kısaltmaları."""
    from indicator_bot.infrastructure.fund.symbol_allowlist import FUND_SYMBOL_POOL

    tickers: list[str] = []
    seen: set[str] = set()
    for sym in FUND_SYMBOL_POOL:
        base = symbol_needle(sym)
        if base and base not in seen:
            seen.add(base)
            tickers.append(base)
    for extra in ("BTC", "ETH"):
        if extra not in seen:
            tickers.append(extra)
    return tickers


def list_open_positions_on_page(page: Any) -> set[tuple[str, str]]:
    """
    Pozisyonlar sekmesindeki açık işlemler: {(XRPUSDT, LONG), ...}.
    Emir formu gerekmez; tüm semboller tek listede.
    """
    dismiss_position_detail(page)
    open_positions_tab(page)
    page.wait_for_timeout(400)
    tickers = _position_scan_tickers()
    raw = page.evaluate(
        """({ tickers }) => {
          const out = [];
          for (const el of document.querySelectorAll('div,tr,[role="row"]')) {
            const t = (el.innerText || '').replace(/\\s+/g, ' ').trim();
            if (t.length < 15 || t.length > 320) continue;
            if (!/USD|USDT/i.test(t)) continue;
            let tick = null;
            for (const k of tickers) {
              if (new RegExp('\\\\b' + k + '\\\\b', 'i').test(t)) { tick = k; break; }
            }
            if (!tick) continue;
            let side = null;
            if (/\\bLong\\b|\\bUzun\\b/i.test(t)) side = 'LONG';
            else if (/\\bShort\\b|\\bKısa\\b|\\bSat\\b/i.test(t) && !/\\bLong\\b|\\bUzun\\b/i.test(t))
              side = 'SHORT';
            if (!side) continue;
            const r = el.getBoundingClientRect();
            if (r.y < 280) continue;
            out.push([tick + 'USDT', side]);
          }
          return out;
        }""",
        {"tickers": tickers},
    )
    return {(str(a).upper(), str(b).upper()) for a, b in (raw or [])}


def read_terminal_wallet_summary(page: Any) -> dict[str, Any]:
    """Breakout terminal üst çubuğu — cüzdan / equity."""
    try:
        return page.evaluate(
            """() => {
              const text = (document.body && document.body.innerText) || '';
              const out = { wallet_usd: null, equity_usd: null, account_balance: null };
              const walletMatches = text.match(/([\\d,]+\\.\\d{2})\\s*USD/g) || [];
              if (walletMatches.length) {
                const v = parseFloat(walletMatches[0].replace(/,/g, ''));
                if (!isNaN(v)) out.wallet_usd = v;
              }
              const bal = text.match(/Account Balance[:\\s]*\\$?([\\d,]+(?:\\.\\d+)?)/i);
              if (bal) out.account_balance = parseFloat(bal[1].replace(/,/g, ''));
              const eq = text.match(/Current Equity[:\\s]*\\$?([\\d,]+(?:\\.\\d+)?)/i);
              if (eq) out.equity_usd = parseFloat(eq[1].replace(/,/g, ''));
              if (out.equity_usd == null && out.wallet_usd != null) out.equity_usd = out.wallet_usd;
              return out;
            }"""
        ) or {}
    except Exception:  # noqa: BLE001
        return {}


def list_open_positions_detailed(page: Any) -> list[dict[str, Any]]:
    """
    Pozisyonlar sekmesi — sembol, yön, giriş, mark, boyut, PnL, TP/SL durumu.
    Panel canlı gösterimi ve DB upsert için.
    """
    dismiss_position_detail(page)
    open_positions_tab(page)
    page.wait_for_timeout(500)
    tickers = _position_scan_tickers()
    raw = page.evaluate(
        """({ tickers }) => {
          const out = [];
          const seen = new Set();
          const parseNum = (s) => {
            if (s == null) return null;
            const v = parseFloat(String(s).replace(/,/g, ''));
            return isNaN(v) ? null : v;
          };
          for (const el of document.querySelectorAll('div,tr,[role="row"]')) {
            const t = (el.innerText || '').replace(/\\s+/g, ' ').trim();
            if (t.length < 20 || t.length > 420) continue;
            if (!/USD|USDT/i.test(t)) continue;
            let tick = null;
            for (const k of tickers) {
              if (new RegExp('\\\\b' + k + '\\\\b', 'i').test(t)) { tick = k; break; }
            }
            if (!tick) continue;
            let side = null;
            if (/\\bLong\\b|\\bUzun\\b/i.test(t)) side = 'LONG';
            else if (/\\bShort\\b|\\bKısa\\b/i.test(t) && !/\\bLong\\b|\\bUzun\\b/i.test(t))
              side = 'SHORT';
            if (!side) continue;
            const r = el.getBoundingClientRect();
            if (r.y < 280) continue;
            const key = tick + ':' + side;
            if (seen.has(key)) continue;
            seen.add(key);
            const allFloats = (t.match(/\\d+\\.\\d{2,8}/g) || []).map(parseNum).filter(v => v != null);
            let pnl_quote = null, pnl_pct = null;
            const pnlMatch = t.match(/([+-]\\d+\\.\\d+)\\s*USD\\s*\\/\\s*([+-]?\\d+\\.?\\d*)\\s*%/);
            if (pnlMatch) {
              pnl_quote = parseNum(pnlMatch[1]);
              pnl_pct = parseNum(pnlMatch[2]);
            } else {
              const pnlUsd = t.match(/([+-]\\d+\\.?\\d*)\\s*USD(?!\\s*\\d)/);
              const pnlPct = t.match(/([+-]\\d+\\.?\\d*)\\s*%/);
              if (pnlUsd) pnl_quote = parseNum(pnlUsd[1]);
              if (pnlPct) pnl_pct = parseNum(pnlPct[1]);
            }
            let size_usd = null;
            const sizeM = t.match(/(\\d+(?:\\.\\d+)?)\\s*USD\\s+(?:\\d|Opening|Mark|Short|Long)/i)
              || t.match(/Size[^\\d]*(\\d+(?:\\.\\d+)?)\\s*USD/i);
            if (sizeM) size_usd = parseNum(sizeM[1]);
            if (!size_usd) {
              const usdNums = (t.match(/(\\d+(?:\\.\\d+)?)\\s*USD/g) || [])
                .map(s => parseNum(s.replace(/\\s*USD/i, '')))
                .filter(v => v != null && v >= 1 && v <= 25000);
              if (usdNums.length) {
                const pnlAbs = pnl_quote != null ? Math.abs(pnl_quote) : 0;
                const filtered = usdNums.filter(v =>
                  (pnlAbs <= 0 || Math.abs(v - pnlAbs) > 0.05) && v <= 25000
                );
                if (filtered.length) size_usd = filtered[0];
              }
            }
            const priceCandidates = allFloats.filter(n => {
              if (size_usd != null && Math.abs(n - size_usd) < 0.01) return false;
              if (pnl_quote != null && Math.abs(Math.abs(n) - Math.abs(pnl_quote)) < 0.01) return false;
              return n > 0 && n < 5000;
            });
            let entry = null, mark = null;
            if (priceCandidates.length >= 2) {
              entry = priceCandidates[0];
              mark = priceCandidates[1];
            } else if (priceCandidates.length === 1) {
              entry = mark = priceCandidates[0];
            }
            out.push({
              symbol: tick + 'USDT',
              side,
              entry,
              mark,
              size_usd,
              pnl_quote,
              pnl_pct,
              has_tpsl: /\\d\\s*TP\\s*\\/\\s*\\d\\s*SL|TP\\s*\\/\\s*SL/i.test(t),
            });
          }
          return out;
        }""",
        {"tickers": tickers},
    )
    results: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        sym = str(item.get("symbol") or "").upper()
        side = str(item.get("side") or "").upper()
        if sym and side in ("LONG", "SHORT"):
            entry = item.get("entry")
            mark = item.get("mark")
            size_usd = item.get("size_usd")
            qty = item.get("qty")
            if (qty is None or (isinstance(qty, (int, float)) and float(qty) <= 1.0)) and entry and size_usd:
                try:
                    e = float(entry)
                    if e > 0:
                        qty = float(size_usd) / e
                except (TypeError, ValueError, ZeroDivisionError):
                    qty = None
            results.append({
                "symbol": sym,
                "side": side,
                "entry": entry,
                "mark": mark,
                "size_usd": size_usd,
                "qty": qty,
                "pnl_quote": item.get("pnl_quote"),
                "pnl_pct": item.get("pnl_pct"),
                "has_tpsl": bool(item.get("has_tpsl")),
            })
    return results


def wait_position_row(
    page: Any,
    *,
    symbol: str,
    side: str | None,
    timeout_s: float,
) -> bool:
    needle = symbol_needle(symbol)
    tr = side_tr(side)
    side_u = (side or "").upper()
    side_en = (
        "Long"
        if side_u in ("LONG", "BUY", "AL")
        else ("Short" if side_u in ("SHORT", "SELL", "SAT") else "")
    )
    deadline = time.time() + max(0.0, float(timeout_s))
    while time.time() < deadline:
        dismiss_position_detail(page)
        open_positions_tab(page)
        found = page.evaluate(
            """({ needle, sideTr, sideEn }) => {
              for (const el of document.querySelectorAll('div,tr')) {
                const t = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                if (t.length < 20 || t.length > 240) continue;
                if (!new RegExp(needle, 'i').test(t)) continue;
                if (sideTr && !t.includes(sideTr) && !(sideEn && t.includes(sideEn)))
                  continue;
                if (!/USD|USDT/i.test(t)) continue;
                const r = el.getBoundingClientRect();
                if (r.y < 350) continue;
                if (/Ekle|Add|TP\\s*\\/\\s*SL|\\d\\s*TP/i.test(t) || /2x/.test(t))
                  return true;
              }
              return false;
            }""",
            {"needle": needle, "sideTr": tr, "sideEn": side_en},
        )
        if found:
            return True
        page.wait_for_timeout(1500)
    return False


def position_has_full_tpsl(
    page: Any, *, symbol: str, side: str | None
) -> bool:
    """Satırda gerçekten 1TP/1SL görünüyor mu?"""
    needle = symbol_needle(symbol)
    tr = side_tr(side)
    side_u = (side or "").upper()
    side_en = (
        "Long"
        if side_u in ("LONG", "BUY", "AL")
        else ("Short" if side_u in ("SHORT", "SELL", "SAT") else "")
    )
    dismiss_position_detail(page)
    open_positions_tab(page)
    page.wait_for_timeout(350)
    return bool(
        page.evaluate(
            """({ needle, sideTr, sideEn }) => {
              for (const el of document.querySelectorAll('div,tr')) {
                const t = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                if (t.length < 20 || t.length > 260) continue;
                if (!new RegExp(needle, 'i').test(t)) continue;
                if (sideTr && !t.includes(sideTr) && !(sideEn && t.includes(sideEn)))
                  continue;
                if (/1\\s*TP\\s*\\/\\s*1\\s*SL|1TP\\/1SL/i.test(t)) return true;
              }
              return false;
            }""",
            {"needle": needle, "sideTr": tr, "sideEn": side_en},
        )
    )


def _fmt_num(v: float | int | str) -> str:
    if isinstance(v, str):
        return v
    s = f"{float(v):.10f}".rstrip("0").rstrip(".")
    return s or "0"


def fill_section_heading(
    page: Any, heading: str, exclude: str, value: float
) -> bool:
    """En küçük 'Kar al' / 'Zarar kes' kartındaki Tetikleme'yi doldur."""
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
            let input = inputs[0];
            const labs = [...el.querySelectorAll('*')].filter(
              n => {
                if (n.childElementCount !== 0) return false;
                const s = (n.innerText || '').trim().toLowerCase();
                return s === 'tetikleme' || s.startsWith('trigger');
              }
            );
            if (labs.length) {
              const lb = labs[0].getBoundingClientRect();
              let best = null, bestD = 1e9;
              for (const inp of inputs) {
                const ib = inp.getBoundingClientRect();
                const d = Math.abs(ib.y - lb.y);
                if (d < bestD) { bestD = d; best = inp; }
              }
              if (best) input = best;
            }
            const id = 'pw-' + Math.random().toString(36).slice(2);
            input.setAttribute('data-pw-fill', id);
            out.push({ id, len: t.length });
          }
          out.sort((a, b) => a.len - b.len);
          return out.slice(0, 4);
        }""",
        {"heading": heading, "exclude": exclude},
    )
    if not candidates:
        return False
    loc = page.locator(f"input[data-pw-fill='{candidates[0]['id']}']")
    if loc.count() == 0:
        return False
    s = _fmt_num(value)
    try:
        loc.first.click(timeout=1500)
        page.keyboard.press("Control+a")
        page.keyboard.press("Backspace")
        loc.first.fill(s, timeout=1500)
        page.wait_for_timeout(120)
        got = (loc.first.input_value(timeout=800) or "").replace(",", ".")
        # tick yuvarlama tolere
        return bool(got) and (
            got == s or s.startswith(got) or got.startswith(s[: max(1, len(got) - 1)])
        )
    except Exception:  # noqa: BLE001
        return False


def fill_section_pct(
    page: Any, heading: str, exclude: str, pct: float
) -> bool:
    """
    TP/SL kartındaki 'Giriş mesafesi (%)' / 'Entry distance (%)' alanını doldur.
    Breakout tick kısıtında (HYPE 1 basamak) fiyat yazmaktan daha güvenilir.
    """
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
            if (t.length < 3 || t.length > 400) continue;
            const inputs = [...el.querySelectorAll(
              "input:not([type='checkbox']):not([type='radio']):not([type='hidden'])"
            )].filter(i => {
              const r = i.getBoundingClientRect();
              return r.width > 24 && r.height > 10;
            });
            if (!inputs.length) continue;
            let input = null;
            const labs = [...el.querySelectorAll('*')].filter(n => {
              if (n.childElementCount !== 0) return false;
              const s = (n.innerText || '').trim().toLowerCase();
              return s.includes('giriş mesafesi')
                || s.includes('giris mesafesi')
                || s.includes('entry distance');
            });
            if (labs.length) {
              const lb = labs[0].getBoundingClientRect();
              let best = null, bestD = 1e9;
              for (const inp of inputs) {
                const ib = inp.getBoundingClientRect();
                const d = Math.abs(ib.y - lb.y) + Math.abs(ib.x - lb.x) * 0.15;
                if (d < bestD) { bestD = d; best = inp; }
              }
              if (best) input = best;
            }
            // lab yoksa: miktar/qty dışı, genelde 2. veya 3. input = % alanı
            if (!input && inputs.length >= 2) {
              // Trigger genelde 2., % genelde son veya 'Entry distance' yanındaki
              input = inputs[inputs.length - 1];
            }
            if (!input) continue;
            const id = 'pw-pct-' + Math.random().toString(36).slice(2);
            input.setAttribute('data-pw-fill', id);
            out.push({ id, len: t.length });
          }
          out.sort((a, b) => a.len - b.len);
          return out.slice(0, 4);
        }""",
        {"heading": heading, "exclude": exclude},
    )
    if not candidates:
        return False
    loc = page.locator(f"input[data-pw-fill='{candidates[0]['id']}']")
    if loc.count() == 0:
        return False
    # Modal % alanına mutlak değer (1.2); işaret UI'da zaten +/- 
    s = f"{abs(float(pct)):.2f}".rstrip("0").rstrip(".") or "0"
    try:
        loc.first.click(timeout=1500)
        page.keyboard.press("Control+a")
        page.keyboard.press("Backspace")
        loc.first.fill(s, timeout=1500)
        page.wait_for_timeout(150)
        got = (loc.first.input_value(timeout=800) or "").replace(",", ".")
        return bool(got) and (
            abs(float(got) - abs(float(pct))) < 0.05
            or got == s
            or s.startswith(got)
        )
    except Exception:  # noqa: BLE001
        return False


def _modal_open(page: Any) -> bool:
    return (
        page.get_by_text(
            re.compile(
                r"Kar al\s*/\s*Zarar kes|Add Take profit\s*/\s*Stop loss|"
                r"Take profit.*Stop loss",
                re.I,
            )
        ).count()
        > 0
    )


def _click_confirm(page: Any) -> bool:
    for pat in (r"^Onayla$", r"^Confirm$", r"^Onayla$|^Confirm$"):
        btn = page.get_by_role("button", name=re.compile(pat, re.I))
        if btn.count() == 0:
            btn = page.get_by_text(re.compile(pat, re.I))
        if btn.count():
            try:
                btn.first.click(force=True, timeout=2500)
                page.wait_for_timeout(1100)
                return True
            except Exception:  # noqa: BLE001
                continue
    return False


def set_tpsl_on_page(
    page: Any,
    *,
    symbol: str,
    side: str | None,
    stop: float | None,
    tp: float | None,
    pct: float | None = 1.2,
) -> dict[str, Any]:
    """
    Pozisyonlar → Ekle → Kar al/Take profit + Zarar kes/Stop loss → Onayla/Confirm.

    Varsayılan: Giriş mesafesi %1.2 (tick sorununu aşar).
    pct=None ise stop/tp mutlak fiyat ile doldurulur.
    """
    out: dict[str, Any] = {
        "ok": False,
        "verified": False,
        "stop_set": False,
        "tp_set": False,
        "symbol": symbol,
        "note": "",
        "mode": "pct" if pct is not None else "price",
    }
    needle = symbol_needle(symbol)
    tr = side_tr(side)

    dismiss_position_detail(page)
    open_positions_tab(page)
    page.wait_for_timeout(400)

    if position_has_full_tpsl(page, symbol=symbol, side=side):
        out["ok"] = True
        out["verified"] = True
        out["stop_set"] = True
        out["tp_set"] = True
        out["note"] = "zaten 1TP/1SL"
        return out

    ekle = None
    ekle_re = re.compile(r"^(\+\s*)?(Ekle|Add)$", re.I)
    candidates = list(page.get_by_role("button", name=ekle_re).all())
    if not candidates:
        candidates = list(page.get_by_text(ekle_re).all())
    for el in candidates:
        try:
            box = el.bounding_box()
            if not box or box["y"] < 350:
                continue
            near = page.evaluate(
                """({ y, needle, sideTr }) => {
                  for (const el of document.querySelectorAll('*')) {
                    const t = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                    if (t.length > 140) continue;
                    const r = el.getBoundingClientRect();
                    if (Math.abs(r.y - y) > 36) continue;
                    if (!new RegExp(needle, 'i').test(t)) continue;
                    if (sideTr && !t.includes(sideTr)
                        && !/Long|Short|Uzun|K[ıi]sa/i.test(t)) continue;
                    return true;
                  }
                  return false;
                }""",
                {"y": box["y"], "needle": needle, "sideTr": tr},
            )
            if near:
                ekle = el
                break
        except Exception:  # noqa: BLE001
            continue

    if ekle is None:
        for el in candidates:
            try:
                box = el.bounding_box()
                if box and box["y"] >= 600 and box["x"] >= 900:
                    ekle = el
                    break
            except Exception:  # noqa: BLE001
                continue

    if ekle is None:
        hit = page.evaluate(
            """({ needle, sideTr }) => {
              for (const el of document.querySelectorAll('button, a, span, div')) {
                const t = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                if (!/^(\\+\\s*)?(Ekle|Add)$/i.test(t)) continue;
                const r = el.getBoundingClientRect();
                if (r.width < 8 || r.height < 8 || r.y < 350) continue;
                let row = el;
                for (let i = 0; i < 10 && row; i++) {
                  const rt = (row.innerText || '').replace(/\\s+/g, ' ').trim();
                  if (rt.length > 20 && rt.length < 320
                      && new RegExp(needle, 'i').test(rt)) {
                    const sideOk = !sideTr
                      || rt.includes(sideTr)
                      || /Long|Short|Uzun|K[ıi]sa/i.test(rt);
                    if (sideOk) {
                      return { x: r.x + r.width/2, y: r.y + r.height/2 };
                    }
                  }
                  row = row.parentElement;
                }
              }
              return null;
            }""",
            {"needle": needle, "sideTr": tr},
        )
        if hit:
            try:
                page.mouse.click(float(hit["x"]), float(hit["y"]))
                page.wait_for_timeout(1000)
                if _modal_open(page):
                    ekle = "clicked"
                else:
                    out["note"] = "Ekle tiklandi ama modal yok"
                    return out
            except Exception as exc:  # noqa: BLE001
                out["note"] = f"Ekle mouse click fail: {exc}"
                return out

    if ekle is None:
        out["note"] = "Ekle butonu yok (fill bekleniyor veya koruma var)"
        if position_has_full_tpsl(page, symbol=symbol, side=side):
            out["ok"] = True
            out["verified"] = True
            out["note"] = "Ekle yok ama 1TP/1SL var"
        return out

    if ekle != "clicked":
        try:
            ekle.click(force=True, timeout=2500)
        except Exception as exc:  # noqa: BLE001
            out["note"] = f"Ekle click fail: {exc}"
            return out
        page.wait_for_timeout(1000)

    if not _modal_open(page):
        out["note"] = "Kar al/TP modal yok"
        return out

    # Önce %1.2 (veya verilen pct); olmazsa mutlak fiyat.
    if pct is not None:
        out["tp_set"] = (
            fill_section_pct(page, "Kar al", "Zarar", float(pct))
            or fill_section_pct(page, "Take profit", "Stop loss", float(pct))
        )
        out["stop_set"] = (
            fill_section_pct(page, "Zarar kes", "Kar al", float(pct))
            or fill_section_pct(page, "Stop loss", "Take profit", float(pct))
        )
        out["note"] += f" pct={pct:g};"
    if not (out["tp_set"] and out["stop_set"]) and (
        tp is not None or stop is not None
    ):
        out["mode"] = "price_fallback"
        if tp is not None and not out["tp_set"]:
            out["tp_set"] = (
                fill_section_heading(page, "Kar al", "Zarar", float(tp))
                or fill_section_heading(page, "Take profit", "Stop loss", float(tp))
            )
        if stop is not None and not out["stop_set"]:
            out["stop_set"] = (
                fill_section_heading(page, "Zarar kes", "Kar al", float(stop))
                or fill_section_heading(page, "Stop loss", "Take profit", float(stop))
            )

    if not (out["tp_set"] and out["stop_set"]):
        out["note"] += " doldurma eksik;"
        try:
            page.keyboard.press("Escape")
        except Exception:  # noqa: BLE001
            pass
        return out

    if not _click_confirm(page):
        out["note"] += " Onayla/Confirm yok veya fail"
        return out

    dismiss_position_detail(page)
    page.wait_for_timeout(500)
    out["verified"] = position_has_full_tpsl(page, symbol=symbol, side=side)
    out["ok"] = bool(out["verified"] and out["stop_set"] and out["tp_set"])
    if not out["verified"]:
        out["note"] += " Onay sonrası 1TP/1SL doğrulanamadı"
    logger.info("set_tpsl_on_page %s -> %s", symbol, out)
    return out


def ensure_position_protected(
    page: Any,
    *,
    symbol: str,
    side: str | None,
    stop: float | None,
    tp: float | None,
    attempts: int = 3,
    pct_fallback: float | None = 1.2,
) -> dict[str, Any]:
    """
    TP/SL'yi birkaç kez dene.
    Önce Mesdicator mutlak fiyat (stop/tp); olmazsa pct_fallback (%1.2).
    """
    last: dict[str, Any] = {
        "ok": False,
        "verified": False,
        "note": "no attempt",
        "symbol": symbol,
    }
    for i in range(max(1, attempts)):
        if stop is not None or tp is not None:
            last = set_tpsl_on_page(
                page,
                symbol=symbol,
                side=side,
                stop=stop,
                tp=tp,
                pct=None,
            )
            last["attempt"] = i + 1
            last["mode"] = "price"
            if last.get("verified") or last.get("ok"):
                if position_has_full_tpsl(page, symbol=symbol, side=side):
                    last["verified"] = True
                    last["ok"] = True
                    return last
        if pct_fallback is not None:
            last = set_tpsl_on_page(
                page,
                symbol=symbol,
                side=side,
                stop=stop,
                tp=tp,
                pct=pct_fallback,
            )
            last["attempt"] = i + 1
            last["mode"] = "pct_fallback"
            if last.get("verified") or last.get("ok"):
                if position_has_full_tpsl(page, symbol=symbol, side=side):
                    last["verified"] = True
                    last["ok"] = True
                    return last
        dismiss_position_detail(page)
        page.wait_for_timeout(700)
    last["ok"] = False
    last["verified"] = position_has_full_tpsl(page, symbol=symbol, side=side)
    if last["verified"]:
        last["ok"] = True
    return last
