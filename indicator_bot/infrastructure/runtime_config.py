"""
Çalışma zamanı (runtime) ayarları — botu yeniden başlatmadan arayüzden değişir.

Neden ayrı? `.env` + Settings dondurulmuş (frozen) ve başlangıçta bir kez okunur;
sırlar (API key, token) orada kalmalı. Ama işlem PARAMETRELERİNİ (kaldıraç, risk%,
stop%, tp_r, long/short aç-kapa, ana şalter) kullanıcı uçuş anında değiştirmek istiyor.
Bunları küçük bir JSON dosyasında tutarız; her sinyal işlenirken TAZE okunur →
panelden kaydedince anında geçerli olur, yeniden başlatma gerekmez.

Dosya: data/runtime_config.json (yoksa varsayılanlar kullanılır; ilk update yazar).
Thread güvenli (webhook + tracker farklı thread'lerden okuyabilir).
"""

from __future__ import annotations

import json
import logging
import os
import threading

logger = logging.getLogger(__name__)

# Varsayılanlar — dosya yoksa / alan eksikse bunlar geçerli.
DEFAULTS: dict = {
    "trading_enabled": True,   # Ana şalter: kapalıyken hiçbir sinyal işlenmez.
    "allow_long": True,        # LONG sinyalleri işlensin mi?
    "allow_short": True,       # SHORT sinyalleri işlensin mi?
    "default_risk_yuzde": 10.0,  # Sinyalde risk_yuzde yoksa bu kullanılır.
    "default_stop_yuzde": 1.0,   # Sinyalde stop yoksa bu yüzde stop kurulur.
    "default_tp_r": 2.0,         # Sinyalde tp_r yoksa bu kullanılır.
    "futures_leverage": 5,       # Futures kaldıraç (x).
    # ── Slippage koruması (indikatör 'entry' verince) ──────────────────────
    "slippage_accept_pct": 0.1,   # Faz 31: %0.1'e kadar MARKET; üstü LIMIT emir.
    "slippage_max_pct": 1.0,      # Bu sapmanın üstündeyse işlemi ATLA.
    "slippage_wait_seconds": 5,   # accept-max arası: gir çizgisine dönmesi için bekleme (sn).
    # Stop entry'ye bu %'den yakınsa işlemi AÇMA (dar stop → açılış spike'ı stop'u geçer).
    "min_stop_mesafe_pct": 0.4,
    # ── Bildirimler ────────────────────────────────────────────────────────
    "alerts_enabled": True,       # Telegram işlem/uyarı bildirimleri açık mı?
    # Aynı sembolde aynı yönde ikinci sinyal gelince: True → pozisyona EKLE
    # (miktar artar, stop/TP yeni sinyalle güncellenir); False → atla (varsayılan).
    "ayni_yon_ekleme": False,
    # ── Çoklu broker şalterleri (Faz 31) ───────────────────────────────────
    "binance_enabled": True,   # Binance futures işlem açık mı?
    "fund_enabled": False,     # Fon broker (Breakout) açık mı?
    "fund_risk_r": 0.5,        # Fund risk %: 1.0=%1, 0.7=%0.7, 0.5=%0.5 (sinyal risk_yuzde yok)
    # Paper mod sanal bakiye (USDT) — risk boyutlandırma için.
    "fund_paper_balance_usdt": 10000.0,
    # Fon pozisyon notional tavanı (USDT). Risk hesabından sonra qty bu tavanla kırpılır.
    "fund_max_notional_usdt": 10000.0,
    # Fon'da işlem açılacak coinler. Havuz: DOGE/XRP/AVAX/HYPE/LINK/GRAM/TAO/ZEC.
    "fund_symbols": ["DOGEUSDT", "XRPUSDT"],
    # Yalnızca istatistik (henüz işlem yok): TV alarmı + stats_only veya bu liste.
    "stats_watch_symbols": [],
    # CANCELLED (dolmamış limit) geçmiş + PnL özetine dahil edilsin mi?
    "include_cancelled_in_pnl": False,
    # Panel kâr raporu: bu tarihten (YYYY-MM-DD) önce açılan işlemler gizlenir.
    "fund_panel_since": "2026-07-20",
    "binance_panel_since": "",
    # Fon: eşzamanlı max açık + bekleyen (PENDING limit) pozisyon sayısı.
    "fund_max_open_positions": 3,
    # Mesdicator: islem vs entry/stop/tp + alarm adı tutarlılık kontrolü.
    "signal_coherence_check": True,
    # off | strict (reddet) | repair (seviyelere güven, islem düzelt)
    "signal_coherence_mode": "repair",
}

# Alan doğrulama kuralları: (tip, min, max). bool'lar ayrı ele alınır.
_NUMERIC_BOUNDS = {
    "default_risk_yuzde": (0.01, 100.0),
    "default_stop_yuzde": (0.01, 99.0),
    "default_tp_r": (0.0, 100.0),
    "futures_leverage": (1, 125),
    "slippage_accept_pct": (0.0, 5.0),
    "slippage_max_pct": (0.0, 10.0),
    "slippage_wait_seconds": (0, 60),
    "min_stop_mesafe_pct": (0.0, 10.0),
    "fund_risk_r": (0.5, 2.0),
    "fund_paper_balance_usdt": (100.0, 10_000_000.0),
    "fund_max_notional_usdt": (100.0, 10_000_000.0),
    "fund_max_open_positions": (1, 10),
}
_DATE_FIELDS = ("fund_panel_since", "binance_panel_since")
_BOOL_FIELDS = (
    "trading_enabled", "allow_long", "allow_short", "alerts_enabled",
    "ayni_yon_ekleme", "binance_enabled", "fund_enabled",
    "include_cancelled_in_pnl", "signal_coherence_check",
)
# Tam sayı tutulacak alanlar (diğer numerikler float).
_INT_FIELDS = ("futures_leverage", "slippage_wait_seconds")
# Liste alanları (ayrı doğrulama).
_LIST_FIELDS = ("fund_symbols", "stats_watch_symbols")
_COHERENCE_MODE_FIELD = "signal_coherence_mode"


class RuntimeConfig:
    """JSON dosyası destekli, thread-safe canlı ayar deposu."""

    def __init__(self, path: str = "./data/runtime_config.json", seed: dict | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        # seed: .env'den gelen başlangıç değerleri (ör. futures_leverage) — dosya yoksa kullanılır.
        self._seed = {k: v for k, v in (seed or {}).items() if k in DEFAULTS}

    # ─────────────────────────────────────────────────────────────────────────
    # Okuma
    # ─────────────────────────────────────────────────────────────────────────
    def get(self) -> dict:
        """
        Geçerli ayarları döndür (DEFAULTS ← seed ← dosya sırasıyla birleşik).
        Dosya yoksa OLUŞTURMAZ; sadece varsayılanları döner (test yan etkisi olmasın).
        """
        merged = dict(DEFAULTS)
        merged.update(self._seed)
        with self._lock:
            data = self._read_file_unlocked()
        if isinstance(data, dict):
            for k in DEFAULTS:
                if k in data:
                    merged[k] = data[k]
        return merged

    def _read_file_unlocked(self) -> dict | None:
        if not os.path.isfile(self._path):
            return None
        try:
            with open(self._path, encoding="utf-8") as fh:
                obj = json.load(fh)
            return obj if isinstance(obj, dict) else None
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("runtime_config okunamadı %s: %s", self._path, exc)
            return None

    # ─────────────────────────────────────────────────────────────────────────
    # Yazma (panelden POST /api/settings)
    # ─────────────────────────────────────────────────────────────────────────
    def update(self, partial: dict) -> dict:
        """
        Gelen kısmi sözlüğü doğrula + mevcut ayarla birleştir + dosyaya yaz.
        Returns: yeni tam ayar sözlüğü. Geçersiz değerler atlanır (sessizce yok sayılır).
        """
        current = self.get()
        clean = dict(current)

        for key, raw in (partial or {}).items():
            if key not in DEFAULTS:
                continue  # bilinmeyen alanı yok say
            if key in _BOOL_FIELDS:
                clean[key] = _coerce_bool(raw)
            elif key in _LIST_FIELDS:
                if key == "fund_symbols":
                    from indicator_bot.infrastructure.fund.symbol_allowlist import (
                        coerce_fund_symbols,
                    )
                    coerced = coerce_fund_symbols(raw)
                    if coerced is not None:
                        clean[key] = coerced
                elif key == "stats_watch_symbols":
                    from indicator_bot.infrastructure.fund.symbol_allowlist import (
                        coerce_stats_watch_symbols,
                    )
                    coerced = coerce_stats_watch_symbols(raw)
                    if coerced is not None:
                        clean[key] = coerced
            elif key == _COHERENCE_MODE_FIELD:
                v = str(raw).strip().lower()
                from indicator_bot.domain.signal_coherence import COHERENCE_MODES

                if v in COHERENCE_MODES:
                    clean[key] = v
            elif key in _NUMERIC_BOUNDS:
                lo, hi = _NUMERIC_BOUNDS[key]
                val = _coerce_number(raw)
                if val is None:
                    continue
                # Bazı alanlar tam sayı; diğerleri float.
                val = (
                    int(val)
                    if key in _INT_FIELDS or key == "fund_max_open_positions"
                    else float(val)
                )
                clean[key] = max(lo, min(hi, val))
            elif key in _DATE_FIELDS:
                clean[key] = _coerce_date(raw)

        with self._lock:
            self._write_file_unlocked(clean)
        logger.info("runtime_config güncellendi: %s", clean)
        return clean

    def _write_file_unlocked(self, data: dict) -> None:
        # Üst dizini garanti et (data/ yoksa oluştur).
        os.makedirs(os.path.dirname(os.path.abspath(self._path)) or ".", exist_ok=True)
        tmp = f"{self._path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self._path)  # atomik değiştirme


# ─────────────────────────────────────────────────────────────────────────────
# Tip dönüştürme yardımcıları
# ─────────────────────────────────────────────────────────────────────────────
def _coerce_bool(raw: object) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in ("1", "true", "yes", "on", "evet")


def _coerce_number(raw: object) -> float | None:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _coerce_date(raw: object) -> str:
    """YYYY-MM-DD veya boş (filtre kapalı)."""
    if raw is None:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    from datetime import datetime

    try:
        datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        return ""
    return s
