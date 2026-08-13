"""
Fon (Breakout) işlem sembol allowlist.

Webhook / Binance: DOGEUSDT
Terminal:          DOGEUSDT.P  (aynı coin; .P soneki normalize edilir)

Panel coin havuzu — Breakout terminalde listelenen tüm adaylar.
Seçilen coinler fund_symbols olarak kaydedilir; eşzamanlı limit ayrı (fund_max_open_positions).
"""

from __future__ import annotations

# Breakout terminal MARKET listesi (55 coin — alfabetik).
FUND_SYMBOL_POOL: tuple[str, ...] = (
    "AAVEUSDT",
    "ADAUSDT",
    "AIXBTUSDT",
    "ALGOUSDT",
    "APTUSDT",
    "ARBUSDT",
    "ASTERUSDT",
    "ATOMUSDT",
    "AVAXUSDT",
    "BCHUSDT",
    "BNBUSDT",
    "BTCUSDT",
    "CRVUSDT",
    "DOGEUSDT",
    "DOTUSDT",
    "ETCUSDT",
    "ETHUSDT",
    "FARTCOINUSDT",
    "FILUSDT",
    "GRASSUSDT",
    "HBARUSDT",
    "HYPEUSDT",
    "INJUSDT",
    "JTOUSDT",
    "JUPUSDT",
    "KAITOUSDT",
    "LDOUSDT",
    "LINKUSDT",
    "LTCUSDT",
    "MOODENGUSDT",
    "NEARUSDT",
    "ONDOUSDT",
    "OPUSDT",
    "PENGUUSDT",
    "PNUTUSDT",
    "POLUSDT",
    "POPCATUSDT",
    "PUMPUSDT",
    "RENDERUSDT",
    "SUSDT",
    "SOLUSDT",
    "STXUSDT",
    "SUIUSDT",
    "TAOUSDT",
    "TIAUSDT",
    "TRUMPUSDT",
    "TRXUSDT",
    "UNIUSDT",
    "VIRTUALUSDT",
    "WIFUSDT",
    "WLDUSDT",
    "XPLUSDT",
    "XRPUSDT",
    "XYZ100USDT",
    "ZECUSDT",
)

# İlk kurulum varsayılanı.
DEFAULT_FUND_SYMBOLS: list[str] = ["DOGEUSDT", "XRPUSDT"]


def normalize_fund_symbol(symbol: str) -> str:
    """DOGEUSDT.P / DOGEUSDT.P:xxx → DOGEUSDT."""
    s = (symbol or "").strip().upper().replace(" ", "")
    if ":" in s:
        s = s.split(":")[-1]
    if s.endswith(".P"):
        s = s[:-2]
    return s


def coerce_fund_symbols(raw: object) -> list[str] | None:
    """
    Panel/API'den gelen listeyi doğrula.
    Havuz dışı reddedilir.
    Boş liste → None (güncelleme atlanır).
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]
    elif isinstance(raw, (list, tuple)):
        parts = [str(p).strip() for p in raw if str(p).strip()]
    else:
        return None
    out: list[str] = []
    pool = set(FUND_SYMBOL_POOL)
    for p in parts:
        n = normalize_fund_symbol(p)
        if n not in pool:
            continue
        if n not in out:
            out.append(n)
    return out if out else None


def symbol_allowed_for_fund(symbol: str, allowed: list[str] | None) -> bool:
    """Sembol fon allowlist'te mi?"""
    if not allowed:
        allowed = list(DEFAULT_FUND_SYMBOLS)
    n = normalize_fund_symbol(symbol)
    allowed_n = {normalize_fund_symbol(a) for a in allowed}
    return n in allowed_n


def coerce_stats_watch_symbols(raw: object) -> list[str] | None:
    """
    İstatistik-only izleme listesi — havuz dışı semboller de kabul edilir (yeni coinler).
    Boş liste geçerli (tüm semboller kapalı).
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.replace(";", ",").split(",")]
    elif isinstance(raw, (list, tuple)):
        parts = [str(p).strip() for p in raw]
    else:
        return None
    out: list[str] = []
    for p in parts:
        if not p:
            continue
        n = normalize_fund_symbol(p)
        if not n.endswith("USDT"):
            continue
        if n not in out:
            out.append(n)
    return out
