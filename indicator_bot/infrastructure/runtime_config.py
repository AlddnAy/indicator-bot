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
    "slippage_accept_pct": 0.4,   # Bu kadar sapmaya kadar HEMEN al (tanınmayan timeframe için taban).
    "slippage_max_pct": 1.0,      # Bu sapmanın üstündeyse işlemi ATLA.
    "slippage_wait_seconds": 5,   # accept-max arası: gir çizgisine dönmesi için bekleme (sn).
    # Stop entry'ye bu %'den yakınsa işlemi AÇMA (dar stop → açılış spike'ı stop'u geçer).
    "min_stop_mesafe_pct": 0.4,
    # ── Bildirimler ────────────────────────────────────────────────────────
    "alerts_enabled": True,       # Telegram işlem/uyarı bildirimleri açık mı?
    # Aynı sembolde aynı yönde ikinci sinyal gelince: True → pozisyona EKLE
    # (miktar artar, stop/TP yeni sinyalle güncellenir); False → atla (varsayılan).
    "ayni_yon_ekleme": False,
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
}
_BOOL_FIELDS = ("trading_enabled", "allow_long", "allow_short", "alerts_enabled", "ayni_yon_ekleme")
# Tam sayı tutulacak alanlar (diğer numerikler float).
_INT_FIELDS = ("futures_leverage", "slippage_wait_seconds")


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
            elif key in _NUMERIC_BOUNDS:
                lo, hi = _NUMERIC_BOUNDS[key]
                val = _coerce_number(raw)
                if val is None:
                    continue
                # Bazı alanlar tam sayı; diğerleri float.
                val = int(val) if key in _INT_FIELDS else float(val)
                clean[key] = max(lo, min(hi, val))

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
