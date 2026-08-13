#!/usr/bin/env python3
"""Binance Futures Trade History PDF → toplam PnL + 2 Temmuz sonrası PnL."""

from __future__ import annotations

import re
import sys
from datetime import datetime
from pathlib import Path

try:
    import pypdf
except ImportError:
    pypdf = None

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
DEFAULT_PDF = SCRIPTS_DIR / "Binance-Futures-Trade-History-202607251448(UTC+3)_caabb311.pdf"

# Binance Futures Trade History PDF satırı
_ROW_RE = re.compile(
    r"^\d+\s+"
    r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+"
    r"(\S+)\s+"
    r"(BUY|SELL)\s+"
    r"([\d.]+)\s+"
    r"([\d.]+)\s+"
    r"([\d.]+)\s+"
    r"([\d.]+)\s*USDT\s+"
    r"([+-]?[\d.]+)\s+"
    r"(true|false)\s+"
    r"(true|false)",
    re.I,
)


def _resolve_pdf(path: str | None) -> Path:
    """PDF yolu: arg > scripts/ > proje kökü > cwd."""
    if not path:
        if DEFAULT_PDF.is_file():
            return DEFAULT_PDF
        raise SystemExit(
            f"PDF verilmedi ve varsayılan bulunamadı: {DEFAULT_PDF.name}\n"
            "  Dosyayı scripts/ içine koy veya yol ver."
        )
    p = Path(path)
    if p.is_file():
        return p
    for base in (SCRIPTS_DIR, ROOT, Path.cwd()):
        candidate = base / path
        if candidate.is_file():
            return candidate
    raise SystemExit(f"PDF bulunamadı: {path}\n  scripts/ içinde mi? {SCRIPTS_DIR}")


def _parse_pdf_text(path: Path) -> str:
    if pypdf is None:
        raise SystemExit("pip install pypdf gerekli")
    reader = pypdf.PdfReader(str(path))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def _parse_trades(text: str) -> list[dict]:
    """Binance PDF fill satırları — Realized Profit sütunu."""
    trades: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("www.binance") or "Uid Time Symbol" in line:
            continue
        if not re.match(r"^\d+\s+\d{4}-\d{2}-\d{2}", line):
            continue
        m = _ROW_RE.match(line)
        if not m:
            continue
        ts_s, symbol, side, _price, _qty, _amt, fee_s, pnl_s = m.groups()
        try:
            pnl = float(pnl_s)
            fee = float(fee_s)
        except ValueError:
            continue
        closed_at = datetime.strptime(ts_s, "%Y-%m-%d %H:%M:%S")
        trades.append({
            "time": closed_at,
            "symbol": symbol,
            "side": side.upper(),
            "pnl": pnl,
            "fee": fee,
        })
    return trades


def summarize(
    trades: list[dict],
    *,
    since: datetime | None,
    start_balance: float,
    only_realized: bool = True,
) -> dict:
    rows = trades
    if since is not None:
        rows = [t for t in rows if t["time"] >= since]
    if only_realized:
        rows = [t for t in rows if abs(t["pnl"]) > 1e-12]

    total_pnl = sum(t["pnl"] for t in rows)
    total_fee = sum(t["fee"] for t in trades if since is None or t["time"] >= since)
    wins = sum(1 for t in rows if t["pnl"] > 0)
    losses = sum(1 for t in rows if t["pnl"] < 0)
    return {
        "fills": len(rows),
        "wins": wins,
        "losses": losses,
        "total_pnl": round(total_pnl, 2),
        "total_fee": round(total_fee, 2),
        "net_after_fee": round(total_pnl - total_fee, 2),
        "balance_if_start": round(start_balance + total_pnl, 2),
    }


def main() -> None:
    pdf_arg: str | None = None
    start = 269.0
    for arg in sys.argv[1:]:
        try:
            start = float(arg)
        except ValueError:
            pdf_arg = arg

    path = _resolve_pdf(pdf_arg)
    text = _parse_pdf_text(path)
    trades = _parse_trades(text)
    if not trades:
        print("PDF'den işlem okunamadı.")
        print(text[:2500])
        raise SystemExit(2)

    since_j2 = datetime(2026, 7, 2, 0, 0, 0)
    all_s = summarize(trades, since=None, start_balance=start)
    j2_s = summarize(trades, since=since_j2, start_balance=start)

    period_m = re.search(
        r"Period\(UTC\+3\):\s*(\d{4}-\d{2}-\d{2})\s+to\s+(\d{4}-\d{2}-\d{2})",
        text,
    )
    period = f"{period_m.group(1)} - {period_m.group(2)}" if period_m else "?"

    print(f"PDF: {path}")
    print(f"Dönem (UTC+3): {period}")
    print(f"Toplam fill satırı: {len(trades)}")
    print(f"Başlangıç bakiye (referans): {start} USDT\n")

    print("=== 1) Tüm geçmiş (Realized Profit toplamı) ===")
    print(f"  Realized PnL olan fill: {all_s['fills']}  (K:{all_s['wins']} / Z:{all_s['losses']})")
    print(f"  Toplam Realized PnL: {all_s['total_pnl']:+.2f} USDT")
    print(f"  Toplam Fee (tüm fill): {all_s['total_fee']:.2f} USDT")
    print(f"  PnL - Fee (net): {all_s['net_after_fee']:+.2f} USDT")
    print(f"  {start} + Realized PnL = {all_s['balance_if_start']:.2f} USDT\n")

    print("=== 2) 2 Temmuz 2026 sonrası (00:00 UTC+3) ===")
    print(f"  Realized PnL olan fill: {j2_s['fills']}  (K:{j2_s['wins']} / Z:{j2_s['losses']})")
    print(f"  Toplam Realized PnL: {j2_s['total_pnl']:+.2f} USDT")
    j2_fee = sum(t["fee"] for t in trades if t["time"] >= since_j2)
    print(f"  Toplam Fee: {j2_fee:.2f} USDT")
    print(f"  PnL - Fee (net): {j2_s['total_pnl'] - j2_fee:+.2f} USDT")
    print(f"  {start} + Realized PnL = {j2_s['balance_if_start']:.2f} USDT")


if __name__ == "__main__":
    main()
