#!/usr/bin/env python3
"""Generate data/fund_breakout_trades.json from frozen baseline + SS rows."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=3))
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "fund_breakout_trades.json"


def tr_iso(m, d, y, h, mi, ap):
    hh = h % 12
    if ap.upper() == "PM":
        hh += 12
    if h == 12 and ap.upper() == "AM":
        hh = 0
    dt = datetime(y, m, d, hh, mi, tzinfo=TZ)
    return dt.isoformat()


BASELINE = [
    ("XT26K4E", 7, 25, 2026, 3, 8, "AM", 7, 25, 2026, 8, 44, "AM", "SHORT", "NEAR", 1.808, 2479.3, 1.800, 16.25),
    ("XTHRVYF", 7, 25, 2026, 3, 5, "AM", 7, 25, 2026, 6, 50, "AM", "SHORT", "FARTCOIN", 0.1251, 38191.0, 0.1236, 53.48),
    ("XT4WFEL", 7, 24, 2026, 6, 45, "PM", 7, 24, 2026, 8, 10, "PM", "SHORT", "INJ", 5.230, 812.9, 5.150, 60.87),
    ("XTXYX6C", 7, 24, 2026, 9, 31, "AM", 7, 24, 2026, 10, 21, "AM", "LONG", "INJ", 5.376, 809.8, 5.432, 41.87),
    ("XTWZ6QL", 7, 24, 2026, 7, 2, "AM", 7, 24, 2026, 4, 5, "PM", "LONG", "XRP", 1.1096, 3990.0, 1.0963, -56.59),
    ("XTXAF6A", 7, 24, 2026, 7, 1, "AM", 7, 24, 2026, 10, 11, "AM", "SHORT", "LINK", 8.447, 520.6, 8.547, -55.60),
    ("XTDGEXR", 7, 24, 2026, 6, 59, "AM", 7, 24, 2026, 7, 23, "AM", "SHORT", "HYPE", 58.16, 78.4, 58.51, -30.91),
    ("XTXE35G", 7, 23, 2026, 5, 11, "PM", 7, 23, 2026, 7, 32, "PM", "SHORT", "HYPE", 59.34, 71.3, 58.63, 47.59),
    ("XT6D6OE", 7, 23, 2026, 11, 17, "AM", 7, 23, 2026, 1, 56, "PM", "SHORT", "NEAR", 1.868, 2485.4, 1.890, -58.42),
    ("XTS5KPA", 7, 23, 2026, 9, 33, "AM", 7, 23, 2026, 10, 37, "AM", "SHORT", "HYPE", 59.08, 78.1, 58.50, 41.86),
    ("XTM7XK5", 7, 23, 2026, 9, 29, "AM", 7, 23, 2026, 9, 30, "AM", "SHORT", "HYPE", 59.07, 78.1, 59.01, 0.98),
    ("XTSVH3N", 7, 23, 2026, 12, 50, "AM", 7, 23, 2026, 4, 59, "AM", "SHORT", "INJ", 5.183, 882.0, 5.122, 49.80),
    ("XTZSNNE", 7, 23, 2026, 12, 17, "AM", 7, 23, 2026, 3, 34, "PM", "SHORT", "XRP", 1.1391, 3720.0, 1.1255, 47.22),
    ("XTIQPJQ", 7, 22, 2026, 9, 37, "PM", 7, 22, 2026, 11, 6, "PM", "LONG", "XRP", 1.1389, 4250.0, 1.1341, -23.86),
    ("XT4FJZY", 7, 22, 2026, 9, 27, "PM", 7, 22, 2026, 9, 28, "PM", "LONG", "XRP", 1.1437, 3402.0, 1.1431, -5.16),
    ("XTHGHD5", 7, 22, 2026, 2, 12, "PM", 7, 22, 2026, 6, 57, "PM", "LONG", "HYPE", 58.81, 72.0, 58.10, -54.80),
    ("XTM6E3W", 7, 22, 2026, 12, 4, "PM", 7, 22, 2026, 5, 5, "PM", "SHORT", "LINK", 8.622, 491.5, 8.726, -54.53),
    ("XTW47WG", 7, 22, 2026, 11, 51, "AM", 7, 22, 2026, 5, 5, "PM", "LONG", "XRP", 1.1338, 3737.0, 1.1474, 47.41),
    ("XTHMMRS", 7, 21, 2026, 11, 36, "PM", 7, 22, 2026, 7, 20, "AM", "SHORT", "LINK", 8.630, 491.0, 8.734, -54.48),
    ("XTP4Q6Z", 7, 21, 2026, 10, 56, "PM", 7, 22, 2026, 1, 1, "AM", "LONG", "XRP", 1.1551, 3666.0, 1.1410, -54.94),
    ("XTVPBIC", 7, 21, 2026, 11, 55, "AM", 7, 21, 2026, 8, 46, "PM", "LONG", "LINK", 8.707, 486.6, 8.602, -54.47),
    ("XTDH3ZX", 7, 21, 2026, 1, 0, "AM", 7, 21, 2026, 7, 43, "AM", "LONG", "XRP", 1.1120, 3809.0, 1.1244, 43.82),
    ("XTL5L6Z", 7, 20, 2026, 4, 28, "PM", 7, 20, 2026, 6, 46, "PM", "SHORT", "DOGE", 0.07242, 58502.0, 0.07329, -54.31),
    ("XTFUTRY", 7, 20, 2026, 4, 25, "PM", 7, 20, 2026, 6, 43, "PM", "LONG", "HYPE", 60.94, 69.5, 61.67, 47.30),
    ("XTVNP7I", 7, 20, 2026, 1, 20, "PM", 7, 20, 2026, 2, 34, "PM", "SHORT", "HYPE", 60.78, 71.5, 61.10, -25.83),
]

# Breakout kapalı pozisyon SS — 2026-08-08 (Net P&L + fees)
SCREENSHOT = [
    ("XT258VR", 8, 8, 2026, 4, 8, "AM", 8, 8, 2026, 12, 27, "PM", "SHORT", "HYPE", 54.121, 109.6, 54.759, -74.75, 4.77),
    ("XT2NU77", 8, 7, 2026, 11, 23, "PM", 8, 8, 2026, 2, 30, "AM", "SHORT", "HYPE", 54.566, 108.7, 53.917, 65.80, 4.71),
    ("XTRNYUC", 8, 7, 2026, 3, 11, "PM", 8, 7, 2026, 4, 0, "PM", "SHORT", "FARTCOIN", 0.1296, 45773, 0.1280, 67.51, 4.71),
    ("XTVZPV6", 8, 7, 2026, 1, 31, "PM", 8, 7, 2026, 3, 39, "PM", "SHORT", "JTO", 0.49790, 11920.5, 0.49163, 70.01, 4.71),
    ("XTDES5K", 8, 7, 2026, 8, 1, "AM", 8, 7, 2026, 9, 40, "AM", "SHORT", "JTO", 0.48521, 12227.4, 0.49126, -78.75, 4.77),
    ("XT44XDE", 8, 6, 2026, 7, 19, "PM", 8, 6, 2026, 7, 59, "PM", "SHORT", "HYPE", 55.636, 106.6, 56.288, -74.31, 4.77),
    ("XTLSSPR", 8, 6, 2026, 3, 22, "PM", 8, 6, 2026, 6, 30, "PM", "SHORT", "FARTCOIN", 0.1304, 45492, 0.1319, -74.28, 4.77),
    ("XTD2RNT", 8, 6, 2026, 3, 1, "AM", 8, 6, 2026, 5, 24, "AM", "LONG", "HYPE", 56.941, 104.1, 56.261, -75.42, 4.71),
    ("XTJEGLL", 8, 5, 2026, 8, 25, "AM", 8, 6, 2026, 5, 19, "AM", "SHORT", "HBAR", 0.06929, 85603, 0.06850, 62.66, 4.71),
    ("XT52HKP", 8, 5, 2026, 2, 21, "AM", 8, 5, 2026, 2, 30, "AM", "LONG", "FARTCOIN", 0.1364, 16125, 0.1348, -27.55, 1.74),
    ("XTDK63K", 8, 4, 2026, 11, 17, "PM", 8, 5, 2026, 1, 37, "PM", "LONG", "APT", 0.5780, 10260.59, 0.5845, 62.60, 4.77),
    ("XTCCHI6", 8, 4, 2026, 6, 9, "PM", 8, 5, 2026, 3, 53, "AM", "LONG", "HYPE", 55.365, 107.1, 54.715, -74.36, 4.71),
    ("XIG2RVA", 8, 4, 2026, 5, 40, "PM", 8, 5, 2026, 6, 18, "AM", "SHORT", "NEAR", 1.736, 3415.7, 1.715, 66.94, 4.71),
]


def _row(r, fees=None):
    (ref, om, od, oy, oh, omn, oap, cm, cd, cy, ch, cmn, cap,
     side, ticker, entry, qty, exit_p, net) = r
    out = {
        "ref": ref,
        "opened_tr": tr_iso(om, od, oy, oh, omn, oap),
        "closed_tr": tr_iso(cm, cd, cy, ch, cmn, cap),
        "side": side,
        "ticker": ticker,
        "entry": entry,
        "qty": qty,
        "exit": exit_p,
        "net_pnl": net,
    }
    if fees is not None:
        out["fees"] = fees
    return out


def main() -> None:
    payload = {
        "version": 1,
        "updated_at": "2026-08-08",
        "note": "Breakout doğrulanmış işlem kaynağı. baseline donmuş; yeni kapalı işlemler screenshot bloğuna eklenir.",
        "sources": {
            "baseline": {
                "label": "Doğrulanmış geçmiş (20–25 Tem 2026)",
                "verified": True,
                "trades": [_row(r) for r in BASELINE],
            },
            "screenshot_20260808": {
                "label": "Breakout kapalı pozisyonlar (4–8 Ağu 2026 SS)",
                "verified": True,
                "trades": [_row(r[:-1], fees=r[-1]) for r in SCREENSHOT],
            },
        },
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"OK: {len(BASELINE) + len(SCREENSHOT)} trades -> {OUT}")


if __name__ == "__main__":
    main()
