"""
TradingView'dan gelen sinyalin domain modeli.

TradingView tarafındaki JSON alan adları (islem, sembol, hacim) burada
anlamlı bir nesneye (Signal) dönüştürülür; broker / MT5 ayrıntıları domain'de yok.

Risk modu: stop_loss veya stop_yuzde gönderilirse Binance TR executor
quote bakiyesinin risk_yuzde (varsayılan 1) kadarı ile pozisyon boyutlar;
tp_r (varsayılan 2) ile limit kar al emri dener.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from indicator_bot.domain.errors import DomainValidationError


def _normalize_tradingview_symbol(raw: str) -> str:
    """
    TradingView sık 'BINANCE:BTCUSDT' veya '...USDT.P' (perpet eki) gönderir; broker sembolüne yaklaştırır.
    """
    s = str(raw).strip().upper()
    if ":" in s:
        s = s.split(":", 1)[-1].strip()
    if s.endswith(".P"):
        s = s[:-2]
    return s


class TradeSide(str, Enum):
    """İşlem yönü — str enum: JSON ve log çıktılarında doğrudan kullanılabilir."""

    LONG = "LONG"
    SHORT = "SHORT"


@dataclass(frozen=True)
class Signal:
    """
    Normalize edilmiş işlem sinyali.

    Alanlar:
        side       — LONG / SHORT
        symbol_tv  — normalize edilmiş TV sembolü (BINANCE: ve .P temizlenmiş)
        volume     — Sabit hacim modunda > 0. Risk modunda (stop alanları dolu) yedek / 0 olabilir.
        stop_loss  — Mutlak stop fiyatı (stop_yuzde ile birlikte verilirse stop_loss kullanılır).
        stop_yuzde — Girişe göre mesafe yüzdesi (LONG: stop = entry * (1 - p/100)).
        risk_yuzde — Quote bakiyesinin bu yüzdesi "1R" zarar olarak hedeflenir (varsayılan 1).
        tp_r       — Kar al limiti R katı (varsayılan 2). 0 ise limit TP gönderilmez.
        take_profit — MUTLAK TP fiyatı (indikatör kendi hedefini verdiğinde). Verilirse
                     tp_r yok sayılır; TP tam bu fiyata kurulur. İndikatörün çizdiği
                     "Optimal Gain" / yeşil çizgi gibi hazır hedefler için.
        timeframe  — Sinyalin geldiği mum dilimi (1m, 5m, 15m, 1h, 4h, 1d). Opsiyonel ama
                     multi-timeframe takibi için ÇOK ÖNERİLİR — boşsa "?" olarak loglanır.
        strategy   — Strateji etiketi (RSI-divergence, EMA-cross vb.). Opsiyonel.
                     Aynı sembolde farklı stratejiler ayrı pozisyon olarak izlenebilsin diye var.
    """

    side: TradeSide
    symbol_tv: str
    volume: float
    stop_loss: float | None = None
    stop_yuzde: float | None = None
    risk_yuzde: float = 1.0
    tp_r: float = 2.0
    take_profit: float | None = None
    entry: float | None = None  # İndikatörün giriş fiyatı (slippage kontrolü için)
    candle_high: float | None = None  # Sinyal mumunun tepesi (mum-süpürme kontrolü)
    candle_low: float | None = None   # Sinyal mumunun dibi
    timeframe: str | None = None
    strategy: str | None = None

    def uses_risk_sizing(self) -> bool:
        return self.stop_loss is not None or self.stop_yuzde is not None


def _truthy_number(data: dict[str, Any], key: str) -> bool:
    v = data.get(key)
    if v is None:
        return False
    s = str(v).strip()
    return bool(s) and s.lower() not in ("null", "none")


def parse_signal_from_webhook_dict(data: Any) -> Signal:
    """
    TradingView alarm mesajındaki JSON sözlüğünü Signal'e çevirir.

    Başarısızlıkta DomainValidationError fırlatır (HTTP 400'e map edilir).
    """
    if not data or not isinstance(data, dict):
        raise DomainValidationError("Geçersiz JSON veya sözlük değil")

    islem = data.get("islem")
    sembol = data.get("sembol")
    if islem is None or sembol is None:
        raise DomainValidationError("islem ve sembol gerekli")

    if not str(islem).strip() or not str(sembol).strip():
        raise DomainValidationError("islem ve sembol boş olamaz")

    side_raw = str(islem).strip().upper()
    try:
        side = TradeSide(side_raw)
    except ValueError as exc:
        raise DomainValidationError("islem LONG veya SHORT olmalı") from exc

    stop_loss: float | None = None
    stop_yuzde: float | None = None
    if _truthy_number(data, "stop_loss"):
        try:
            sl = float(data["stop_loss"])
        except (TypeError, ValueError) as exc:
            raise DomainValidationError("stop_loss sayı olmalı") from exc
        if sl <= 0:
            raise DomainValidationError("stop_loss > 0 olmalı")
        stop_loss = sl
    if _truthy_number(data, "stop_yuzde"):
        try:
            sy = float(data["stop_yuzde"])
        except (TypeError, ValueError) as exc:
            raise DomainValidationError("stop_yuzde sayı olmalı") from exc
        if sy <= 0 or sy >= 100:
            raise DomainValidationError("stop_yuzde 0 ile 100 arasında olmalı")
        stop_yuzde = sy
    if stop_loss is not None and stop_yuzde is not None:
        stop_yuzde = None

    uses_risk = stop_loss is not None or stop_yuzde is not None

    hacim = data.get("hacim")
    if not uses_risk:
        if hacim is None:
            raise DomainValidationError("islem, sembol, hacim gerekli (veya risk için stop_loss/stop_yuzde ekleyin)")
        try:
            vol = float(hacim)
        except (TypeError, ValueError) as exc:
            raise DomainValidationError("hacim sayı olmalı") from exc
        if vol <= 0:
            raise DomainValidationError("hacim > 0 olmalı")
    else:
        if hacim is None:
            vol = 0.0
        else:
            try:
                vol = float(hacim)
            except (TypeError, ValueError) as exc:
                raise DomainValidationError("hacim sayı olmalı") from exc
            if vol < 0:
                raise DomainValidationError("hacim negatif olamaz")

    risk_yuzde = 1.0
    if _truthy_number(data, "risk_yuzde"):
        try:
            risk_yuzde = float(data["risk_yuzde"])
        except (TypeError, ValueError) as exc:
            raise DomainValidationError("risk_yuzde sayı olmalı") from exc
        if risk_yuzde <= 0 or risk_yuzde > 100:
            raise DomainValidationError("risk_yuzde 0 ile 100 arasında olmalı")

    tp_r = 2.0
    if _truthy_number(data, "tp_r"):
        try:
            tp_r = float(data["tp_r"])
        except (TypeError, ValueError) as exc:
            raise DomainValidationError("tp_r sayı olmalı") from exc
        if tp_r < 0:
            raise DomainValidationError("tp_r negatif olamaz")

    # Mutlak TP fiyatı — indikatör kendi hedefini ("Optimal Gain") verdiğinde.
    # Verilirse tp_r yerine bu fiyat kullanılır (executor'da). > 0 olmalı.
    take_profit: float | None = None
    if _truthy_number(data, "take_profit"):
        try:
            tp_abs = float(data["take_profit"])
        except (TypeError, ValueError) as exc:
            raise DomainValidationError("take_profit sayı olmalı") from exc
        if tp_abs <= 0:
            raise DomainValidationError("take_profit > 0 olmalı")
        take_profit = tp_abs

    # İndikatörün giriş fiyatı ("Optimal Simulation Entrance") — slippage kontrolü için.
    # Verilirse executor, gerçek piyasa fiyatı buradan çok saparsa işlemi atlar/bekler.
    entry: float | None = None
    if _truthy_number(data, "entry"):
        try:
            entry_abs = float(data["entry"])
        except (TypeError, ValueError) as exc:
            raise DomainValidationError("entry sayı olmalı") from exc
        if entry_abs > 0:
            entry = entry_abs

    # Sinyal mumunun tepe/dip değerleri ({{high}}/{{low}}) — mum-süpürme kontrolü.
    # Mum TP veya SL'ye uzandıysa (likidite topladı) executor işlemi atlar.
    candle_high: float | None = None
    candle_low: float | None = None
    if _truthy_number(data, "candle_high"):
        try:
            ch = float(data["candle_high"])
            candle_high = ch if ch > 0 else None
        except (TypeError, ValueError):
            candle_high = None
    if _truthy_number(data, "candle_low"):
        try:
            cl = float(data["candle_low"])
            candle_low = cl if cl > 0 else None
        except (TypeError, ValueError):
            candle_low = None

    # Faz B — multi-timeframe / multi-strategy etiketleri (opsiyonel).
    # Sebep: aynı sembolde farklı timeframe ve strateji ayrı pozisyon olarak izlenmeli.
    # Boş gelirse None; normalize edilmiş hâl saklanır (küçük harfe çevirme yapmıyoruz,
    # kullanıcının yazdığı şekilde bırakıyoruz; eşleştirme tam karşılaştırma).
    timeframe_raw = data.get("timeframe")
    timeframe: str | None = None
    if timeframe_raw is not None:
        s = str(timeframe_raw).strip()
        # "5m", "1h", "15m" gibi kısaltmaları küçük harfe normalize et — TV bazen "5M" yazıyor.
        if s:
            timeframe = s.lower()

    strategy_raw = data.get("strategy")
    strategy: str | None = None
    if strategy_raw is not None:
        s = str(strategy_raw).strip()
        if s:
            # Strateji etiketi serbest metin; case'i koruyalım (insanların okuyacağı şey).
            strategy = s

    symbol_tv = _normalize_tradingview_symbol(str(sembol))
    return Signal(
        side=side,
        symbol_tv=symbol_tv,
        volume=vol,
        stop_loss=stop_loss,
        stop_yuzde=stop_yuzde,
        risk_yuzde=risk_yuzde,
        tp_r=tp_r,
        take_profit=take_profit,
        entry=entry,
        candle_high=candle_high,
        candle_low=candle_low,
        timeframe=timeframe,
        strategy=strategy,
    )
