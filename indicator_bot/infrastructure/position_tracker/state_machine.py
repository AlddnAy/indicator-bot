"""
Pozisyon durum makinesi — anlık fiyat + pozisyon verisinden uyarı türü üretir.

Saf matematik / mantık burada. HTTP, DB veya Telegram yok → unit testi kolay.

Çıktı türleri (kind):
    'approaching_tp'        — fiyat TP'ye yaklaştı (eşiğin içinde)
    'approaching_sl'        — fiyat SL'ye yaklaştı
    'stagnant_near_sl'      — bölgede uzun süredir bekliyor (zaman bilgisi dışarıdan)
    None                    — uyarı yok

Eşik mantığı:
    LONG için:
        - tp_proximity = (tp_price - now) / tp_price            (now < tp → pozitif)
        - sl_proximity = (now - sl_price) / sl_price            (now > sl → pozitif)
        Hangisi yakınsa o uyarı (alt eşik altına düşerse).
    SHORT için:
        - tp_proximity = (now - tp_price) / tp_price            (now > tp → pozitif)
        - sl_proximity = (sl_price - now) / sl_price            (now < sl → pozitif)
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Side(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"


@dataclass(frozen=True)
class TrackedPosition:
    """
    State machine'in ihtiyaç duyduğu minimum bilgi.

    DB'den gelen OpenPositionRow → bu yapıya dönüştürülerek değerlendirilir.
    Dış bağımlılık yok (test'te kolay üretilebilir).
    """
    id: int
    symbol: str
    side: Side
    entry_price: float
    stop_price: float | None
    tp_price: float | None


def signed_distance_pct(now: float, target: float) -> float:
    """
    'now' fiyatının 'target'a göre yüzde uzaklığı.
    Pozitif: now hedeften yukarıda. Negatif: aşağıda.
    Hesap: 100 * (now - target) / target
    """
    if target == 0:
        return 0.0
    return 100.0 * (now - target) / target


def _is_within_threshold(now: float, target: float, threshold_pct: float) -> bool:
    """
    'now' fiyatının 'target'a en fazla `threshold_pct`% mesafede olup olmadığı.
    Yön bilgisi yok — mutlak yakınlık.
    """
    if target == 0:
        return False
    return abs(signed_distance_pct(now, target)) <= threshold_pct


def evaluate(
    pos: TrackedPosition,
    now_price: float,
    *,
    approach_threshold_pct: float,
) -> str | None:
    """
    Ana fonksiyon: pozisyon + anlık fiyat → uyarı kind'i veya None.

    'stagnant_near_sl' burada üretilmez (süre bilgisi gerekir); o, tracker'ın
    içinde event tablosundan kontrol edilir.

    Karar mantığı:
        1) TP ve SL'e olan yüzde uzaklığı hesapla.
        2) SL içinde mi? (TP, daha az risk taşır; SL uyarısı önceliklidir).
        3) TP içinde mi?
    """
    # SL yakınlığı önce kontrol — daha kritik.
    if pos.stop_price is not None and pos.stop_price > 0:
        # LONG: fiyat aşağı düştükçe SL yakınlaşır. SHORT: yukarı çıktıkça.
        if pos.side == Side.LONG and now_price <= pos.stop_price:
            # Stop'un altına geçildi — kapanmış olabilir veya çok yaklaştı.
            # Tracker bunu OCO sorgusuyla doğrulayacak.
            return "approaching_sl"
        if pos.side == Side.SHORT and now_price >= pos.stop_price:
            return "approaching_sl"

        if _is_within_threshold(now_price, pos.stop_price, approach_threshold_pct):
            return "approaching_sl"

    # TP yakınlığı — yalnızca hedefe DOĞRU yaklaşırken (geçmiş TP'de spam yok).
    if pos.tp_price is not None and pos.tp_price > 0:
        tp = float(pos.tp_price)
        if pos.side == Side.LONG:
            if now_price < tp and _is_within_threshold(
                now_price, tp, approach_threshold_pct
            ):
                return "approaching_tp"
        elif now_price > tp and _is_within_threshold(
            now_price, tp, approach_threshold_pct
        ):
            return "approaching_tp"

    return None
