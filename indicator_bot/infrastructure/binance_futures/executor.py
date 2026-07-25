"""
Binance USDⓈ-M Futures executor — gerçek LONG **ve** SHORT.

Spot'tan farkları:
    - SHORT gerçek açığa satıştır (elinde coin olması gerekmez).
    - Kaldıraç (FUTURES_LEVERAGE) ve margin tipi (ISOLATED/CROSSED) ayarlanır.
    - TP/SL için OCO yok → ayrı TAKE_PROFIT_MARKET + STOP_MARKET (closePosition=true).
      Biri tetiklenip pozisyon kapanınca diğeri Binance tarafından otomatik iptal olur
      (closePosition emirleri pozisyon kapanınca otomatik iptal edilir).

Akış (risk modu):
    1) Kaldıraç + margin tipini ayarla.
    2) Anlık fiyatı al (giriş tahmini).
    3) Stop fiyatını çöz + doğrula.
    4) Cüzdanın risk_yuzde'si = 1R zarar → miktar = riskQuote / |giriş-stop|.
    5) Marja sığacak şekilde kırp; stepSize'a yuvarla; min kontrolleri.
    6) MARKET emri gönder.
    7) Dolum varsa: STOP_MARKET (SL) ve varsa TAKE_PROFIT_MARKET (TP) as.

Risk hesabı kaldıraçtan BAĞIMSIZDIR: stop'a değince hedeflenen zarar yine
cüzdanın risk_yuzde'si kadardır. Kaldıraç sadece pozisyonun marja sığmasını sağlar.
"""

from __future__ import annotations

import logging
import time

from indicator_bot.application.ports import OrderExecutionResult
from indicator_bot.application.settings import Settings
from indicator_bot.domain.signal import Signal
from indicator_bot.infrastructure.binance.quantize import quantize_down_to_step
from indicator_bot.infrastructure.binance.risk_sizing import (
    resolve_stop_price,
    resolve_take_profit_price,
    validate_stop_vs_entry,
)
from indicator_bot.infrastructure.binance.symbols import (
    pair_quote_and_base,
    tradingview_to_binance_symbol,
)
from indicator_bot.infrastructure.binance_futures.account import (
    get_futures_available_balance,
)
from indicator_bot.infrastructure.binance_futures.client import public_get, signed_request
from indicator_bot.infrastructure.binance_futures.exchange_info import (
    FuturesExchangeInfoCache,
)

logger = logging.getLogger(__name__)

_FALLBACK_MIN_NOTIONAL_USDT = 5.0
# exchangeInfo alınamadığında MARKET miktarını yuvarlamak için güvenli adım.
# Çoğu USDⓈ-M futures sembolü quantityPrecision<=3 (step 0.001).
_FALLBACK_STEP = 0.001


def _str_amount(x: float) -> str:
    """En fazla 8 ondalık; sondaki gereksiz sıfırları kırp (Binance 'Invalid quantity' demesin)."""
    s = f"{float(x):.8f}".rstrip("0").rstrip(".")
    return s if s else "0"


def _floor_to_decimals(value: float, decimals: int) -> str:
    """
    value'yu `decimals` ondalığa AŞAĞI yuvarla (floor — bakiyeyi/min'i aşmasın) ve
    string döndür. Precision-retry için: 3→2→1→0 ondalık denemeleri üretir.
    Örn: _floor_to_decimals(87.686, 1) → "87.6";  _floor_to_decimals(87.686, 0) → "87".
    """
    from decimal import Decimal, ROUND_DOWN

    if decimals <= 0:
        q = Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_DOWN)
    else:
        q = Decimal(str(value)).quantize(Decimal("1." + "0" * decimals), rounding=ROUND_DOWN)
    s = format(q, "f")
    # Sondaki gereksiz sıfırları kırp ("87.60" → "87.6", "87" → "87").
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s if s else "0"


class BinanceFuturesOrderExecutor:
    """OrderExecutionPort uyumlu futures executor (place_market_order)."""

    # Koruma (TP/SL) "immediately trigger" (anlık spike) retry ayarları.
    _PROTECTION_RETRIES = 3       # toplam deneme sayısı
    _PROTECTION_RETRY_WAIT = 1.5  # denemeler arası bekleme (sn) — spike'ın dönmesi için

    def __init__(
        self,
        settings: Settings,
        exchange_info: FuturesExchangeInfoCache | None = None,
        runtime_config=None,
    ) -> None:
        self._settings = settings
        self._info = exchange_info or FuturesExchangeInfoCache(settings)
        # Canlı ayar deposu (panelden kaldıraç değişebilir). None ise Settings kullanılır.
        self._runtime = runtime_config
        # Sembol başına SON UYGULANAN kaldıraç. Panelden değişirse yeniden uygulanır.
        self._applied_leverage: dict[str, int] = {}

    def _effective_leverage(self) -> int:
        """Panel (runtime) varsa oradan, yoksa .env Settings'ten kaldıraç."""
        if self._runtime is not None:
            try:
                return int(self._runtime.get().get("futures_leverage", self._settings.futures_leverage))
            except Exception:  # noqa: BLE001
                pass
        return int(self._settings.futures_leverage)

    def _slip_cfg(self, key: str, default: float) -> float:
        """Slippage ayarını panel (runtime) varsa oradan, yoksa Settings'ten oku."""
        if self._runtime is not None:
            try:
                v = self._runtime.get().get(key)
                if v is not None:
                    return float(v)
            except Exception:  # noqa: BLE001
                pass
        return float(default)

    def _runtime_bool(self, key: str, default: bool) -> bool:
        """Panel (runtime) bool ayarını oku; yoksa default."""
        if self._runtime is not None:
            try:
                v = self._runtime.get().get(key)
                if v is not None:
                    return bool(v)
            except Exception:  # noqa: BLE001
                pass
        return default

    def _cancel_open_algo_orders(self, symbol: str) -> None:
        """Sembolün açık koşullu (TP/SL) algo emirlerini iptal et. Aynı yönde
        pozisyona ekleme yapılınca, eski stop/TP'yi kaldırıp yenisini kurmak için."""
        st, data = signed_request(
            self._settings, "GET", "/fapi/v1/openAlgoOrders", {"symbol": symbol}
        )
        orders = data.get("orders", []) if isinstance(data, dict) else []
        for o in orders:
            aid = o.get("algoId") if isinstance(o, dict) else None
            if aid:
                signed_request(
                    self._settings, "DELETE", "/fapi/v1/algoOrder",
                    {"symbol": symbol, "algoId": aid},
                )

    # ─────────────────────────────────────────────────────────────────────────
    # Filtre yardımcıları
    # ─────────────────────────────────────────────────────────────────────────
    def _filters(self, symbol: str):
        try:
            return self._info.get(symbol)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Futures exchangeInfo hata symbol=%s err=%s", symbol, exc)
            return None

    def _round_qty(self, symbol: str, qty: float) -> float:
        f = self._filters(symbol)
        if f is not None and f.step_size > 0:
            return quantize_down_to_step(qty, f.step_size)
        # FALLBACK: exchangeInfo alınamadı (anlık ağ/Binance gecikmesi). Ham qty
        # (örn 0.16548260869...) gönderirsek Binance "Precision is over the maximum"
        # ile reddeder. Çoğu USDⓈ-M sembolü quantityPrecision<=3 olduğundan güvenli
        # tarafta 3 ondalığa (0.001) floor'la. Yuvarlamadan göndermek YANLIŞ.
        logger.warning(
            "Futures filtre yok symbol=%s — qty %s fallback olarak 0.001'e yuvarlanıyor.",
            symbol, qty,
        )
        return quantize_down_to_step(qty, _FALLBACK_STEP)

    def _round_price(self, symbol: str, price: float) -> float:
        f = self._filters(symbol)
        if f is None or f.tick_size <= 0:
            return price
        return quantize_down_to_step(price, f.tick_size)

    def _min_notional_for(self, symbol: str) -> float:
        f = self._filters(symbol)
        if f is None or f.min_notional <= 0:
            return _FALLBACK_MIN_NOTIONAL_USDT
        return f.min_notional

    def _min_qty_for(self, symbol: str) -> float:
        f = self._filters(symbol)
        return f.min_qty if f is not None else 0.0

    # ─────────────────────────────────────────────────────────────────────────
    # Kaldıraç + margin tipi (emir öncesi bir kez)
    # ─────────────────────────────────────────────────────────────────────────
    def _ensure_leverage_and_margin(self, symbol: str) -> None:
        """
        Sembol için kaldıraç ve margin tipini ayarla. Best-effort: hata olursa
        loglar ama emir akışını durdurmaz (zaten doğru ayarlıysa Binance -4046 döner).
        Kaldıraç panelden değişmişse (önceki uygulanandan farklıysa) yeniden uygular.
        """
        leverage = self._effective_leverage()
        # Bu sembolde aynı kaldıraç zaten uygulandıysa tekrar etme (rate-limit dostu).
        if self._applied_leverage.get(symbol) == leverage:
            return

        # 1) Kaldıraç.
        lstatus, ldata = signed_request(
            self._settings, "POST", "/fapi/v1/leverage",
            {"symbol": symbol, "leverage": str(int(leverage))},
        )
        if lstatus != 200:
            logger.warning(
                "Kaldıraç ayarlanamadı symbol=%s lev=%s msg=%s",
                symbol, leverage,
                ldata.get("msg") if isinstance(ldata, dict) else ldata,
            )

        # 2) Margin tipi (ISOLATED/CROSSED). Zaten ayarlıysa -4046 → sorun değil.
        mstatus, mdata = signed_request(
            self._settings, "POST", "/fapi/v1/marginType",
            {"symbol": symbol, "marginType": self._settings.futures_margin_type},
        )
        if mstatus != 200:
            code = mdata.get("code") if isinstance(mdata, dict) else None
            if code != -4046:  # -4046 = "No need to change margin type."
                logger.warning(
                    "Margin tipi ayarlanamadı symbol=%s tip=%s msg=%s",
                    symbol, self._settings.futures_margin_type,
                    mdata.get("msg") if isinstance(mdata, dict) else mdata,
                )

        # Uygulanan kaldıracı not et (panelden değişene dek tekrar etmeyiz).
        self._applied_leverage[symbol] = leverage

    def _last_price(self, symbol: str) -> float | None:
        """Anlık fiyat — public /fapi/v1/ticker/price."""
        status, data = public_get(self._settings, "/fapi/v1/ticker/price", {"symbol": symbol})
        if status != 200 or not isinstance(data, dict):
            return None
        try:
            p = float(data.get("price") or 0.0)
            return p if p > 0 else None
        except (TypeError, ValueError):
            return None

    # ─────────────────────────────────────────────────────────────────────────
    # Giriş kararı: MARKET (≤%0.1 sapma) veya LIMIT (> %0.1 sapma) — Faz 31
    # ─────────────────────────────────────────────────────────────────────────
    @staticmethod
    def _accept_pct_for_timeframe(timeframe: str | None, default: float) -> float:
        """
        Faz 31: Kabul eşiği artık zaman dilimine göre YÜKSELMİYOR.
        Panel/runtime'daki slippage_accept_pct (varsayılan %0.1) her TF için geçerli.
        (Eski tablo kaldırıldı — büyük TF'de %0.4 market girişi R'yi bozuyordu.)
        """
        return float(default)

    def _entry_decision(
        self, symbol: str, indicator_entry: float | None, timeframe: str | None = None
    ) -> tuple[str, str]:
        """
        Giriş tipi seç: market | limit | skip.

        Kurallar (Faz 31):
            - entry yok → market (slippage kontrolü yapılamaz)
            - sapma ≤ accept_pct (%0.1) → market (mutlak stop sabit, qty ile R korunur)
            - sapma > accept_pct → webhook entry fiyatına LIMIT emir
            - sapma > max_pct ve limit mümkün değilse → skip (çok uç sapma)
        """
        if indicator_entry is None or indicator_entry <= 0:
            return "market", ""

        base_accept = self._slip_cfg("slippage_accept_pct", self._settings.slippage_accept_pct)
        max_setting = self._slip_cfg("slippage_max_pct", self._settings.slippage_max_pct)
        accept_pct = self._accept_pct_for_timeframe(timeframe, base_accept)
        accept = max(accept_pct, 0.0) / 100.0
        maxp = max(max_setting, accept_pct) / 100.0

        px = self._last_price(symbol)
        if px is None:
            return "skip", "anlık fiyat alınamadı"

        dev = abs(px - indicator_entry) / indicator_entry
        if dev <= accept:
            return "market", ""
        if dev > maxp:
            return "skip", (
                f"slippage %{dev*100:.2f} > max %{maxp*100:.1f} "
                f"(giriş {indicator_entry:g}, fiyat {px:g}) — atlandı"
            )
        # Sapma > %0.1 ama max altında → LIMIT emir (giriş çizgisine)
        return "limit", (
            f"slippage %{dev*100:.2f} > %{accept*100:.1f} → "
            f"limit emir @{indicator_entry:g}"
        )

    @staticmethod
    def _timeframe_wait_seconds(timeframe: str | None) -> int:
        """
        Limit emir GTD (Binance goodTillDate) bekleme süresi — kullanıcı tablosu.

        1m→15dk, 2m→20dk, 3m→25dk, 45m→45dk, 1h→60dk.
        Diğer TF: mum × %25, en az 600 sn (Binance alt sınırı).
        """
        tf = (timeframe or "15").strip().lower()
        # Açık tablo (saniye). Binance: GTD > now+600 zorunlu.
        explicit = {
            "1": 15 * 60, "1m": 15 * 60,
            "2": 20 * 60, "2m": 20 * 60,
            "3": 25 * 60, "3m": 25 * 60,
            "45": 45 * 60, "45m": 45 * 60,
            "60": 60 * 60, "1h": 60 * 60, "60m": 60 * 60,
        }
        if tf in explicit:
            return explicit[tf]
        minutes_map = {
            "5": 5, "5m": 5,
            "15": 15, "15m": 15,
            "30": 30, "30m": 30,
            "120": 120, "2h": 120,
            "240": 240, "4h": 240,
            "d": 1440, "1d": 1440, "day": 1440,
        }
        mins = minutes_map.get(tf, 15)
        # Binance: goodTillDate > now+600 (eşitlik reddedilir). En az 660 sn.
        return max(660, int(mins * 60 * 0.25))

    @staticmethod
    def _planned_r_value(
        entry: float | None, stop: float | None, tp: float | None
    ) -> float | None:
        """Hedef R = |TP-entry| / |entry-stop|."""
        if entry is None or stop is None or tp is None:
            return None
        r_dist = abs(entry - stop)
        if r_dist <= 0:
            return None
        return round(abs(tp - entry) / r_dist, 4)

    def _send_limit_order(
        self,
        symbol: str,
        side: str,
        qty: float,
        limit_price: float,
        good_till_ms: int,
    ) -> tuple[int, object]:
        """
        LIMIT emir + GTD (Good Till Date). Dolum olunca tracker TP/SL kurar.
        """
        price = self._round_price(symbol, limit_price)
        q = _str_amount(self._round_qty(symbol, qty))
        params = {
            "symbol": symbol,
            "side": side,
            "type": "LIMIT",
            "quantity": q,
            "price": _str_amount(price),
            "timeInForce": "GTD",
            "goodTillDate": str(int(good_till_ms)),
        }
        return signed_request(self._settings, "POST", "/fapi/v1/order", params)

    @staticmethod
    def _candle_swept_target(signal: Signal) -> tuple[bool, str]:
        """
        Sinyal mumu TP veya SL'yi SÜPÜRDÜ mü? (çok büyük mum → fiyat zaten o
        seviyeye değdi → likidite toplandı → işlemin amacı kalmadı → atla).
            - LONG : mum tepesi ≥ TP  veya  mum dibi ≤ SL → atla
            - SHORT: mum dibi ≤ TP  veya  mum tepesi ≥ SL → atla
        Mum yüksek/düşük veya TP/SL bilgisi yoksa kontrol atlanır (False).
        """
        ch = signal.candle_high
        cl = signal.candle_low
        tp = signal.take_profit
        sl = signal.stop_loss
        if not (ch and cl and tp and sl):
            return False, ""
        is_long = signal.side.value == "LONG"
        if is_long:
            if ch >= tp:
                return True, (f"sinyal mumu TP'yi ({tp:g}) süpürdü "
                              f"(mum tepe {ch:g}) — likidite toplandı, atlandı")
            if cl <= sl:
                return True, (f"sinyal mumu SL'yi ({sl:g}) süpürdü "
                              f"(mum dip {cl:g}) — atlandı")
        else:
            if cl <= tp:
                return True, (f"sinyal mumu TP'yi ({tp:g}) süpürdü "
                              f"(mum dip {cl:g}) — likidite toplandı, atlandı")
            if ch >= sl:
                return True, (f"sinyal mumu SL'yi ({sl:g}) süpürdü "
                              f"(mum tepe {ch:g}) — atlandı")
        return False, ""

    # ─────────────────────────────────────────────────────────────────────────
    # Reverse + tek pozisyon yardımcıları
    # ─────────────────────────────────────────────────────────────────────────
    def _current_position_amt(self, symbol: str) -> float:
        """Sembolün net açık pozisyon miktarı (+LONG, -SHORT, 0 yok). Hata → 0."""
        st, data = signed_request(
            self._settings, "GET", "/fapi/v2/positionRisk", {"symbol": symbol}
        )
        if st != 200 or not isinstance(data, list):
            return 0.0
        for p in data:
            if isinstance(p, dict) and str(p.get("symbol", "")).upper() == symbol.upper():
                try:
                    return float(p.get("positionAmt") or 0.0)
                except (TypeError, ValueError):
                    return 0.0
        return 0.0

    def _close_position(self, symbol: str, amt: float) -> bool:
        """
        Açık pozisyonu market reduceOnly ile kapat (reverse + güvenlik kapatma için).
        closePosition algo emirleri (TP/SL) pozisyon kapanınca Binance tarafından
        otomatik iptal edilir. True → kapatıldı.

        KRİTİK: _send_market_order üzerinden gider → precision-RETRY'lı. XRP gibi
        deklare edilenden az ondalık kabul eden sembollerde kapatma da çalışsın.
        (Eskiden düz signed_request kullanıyordu → "Precision over" alıp kapatamıyordu,
         pozisyon korumasız kalıyordu — gerçek zarara yol açtı.)
        """
        side = "SELL" if amt > 0 else "BUY"
        st, data = self._send_market_order(symbol, side, abs(amt), reduce_only=True)
        if st != 200:
            logger.warning(
                "Pozisyon kapatılamadı symbol=%s: %s",
                symbol, data.get("msg") if isinstance(data, dict) else data,
            )
        return st == 200

    def close_open_position(
        self, symbol: str, *, side: str, qty: float | None = None
    ) -> tuple[bool, float | None, str | None]:
        """
        Panel / manuel kapatma (Faz 32).

        Canlı positionAmt varsa onu kullanır; yoksa DB qty ile reduceOnly MARKET.
        Returns: (ok, close_price_or_None, error_or_None)
        """
        amt = self._current_position_amt(symbol)
        if abs(amt) < 1e-12:
            # Borsada pozisyon yok — DB qty ile dene (zaten kapanmış olabilir).
            if qty is None or qty <= 0:
                return False, None, "borsada açık pozisyon yok"
            amt = float(qty) if str(side).upper() == "LONG" else -float(qty)
        if not self._close_position(symbol, amt):
            return False, None, "market kapatma emri başarısız"
        # Algo TP/SL closePosition ile otomatik düşer; yine de temizle.
        try:
            self._cancel_open_algo_orders(symbol)
        except Exception:  # noqa: BLE001
            pass
        mark = self._last_price(symbol)
        return True, mark, None

    def cancel_limit_entry(
        self, symbol: str, order_id: int
    ) -> tuple[bool, str | None]:
        """
        PENDING limit giriş emrini iptal et (panel manuel iptal).
        Zaten dolmuş/iptal ise de True sayılır (idempotent).
        """
        st, data = signed_request(
            self._settings,
            "DELETE",
            "/fapi/v1/order",
            {"symbol": symbol, "orderId": int(order_id)},
        )
        if st == 200:
            return True, None
        msg = ""
        if isinstance(data, dict):
            msg = str(data.get("msg") or data.get("code") or data)
            # -2011 Unknown order → zaten yok / dolmuş.
            if data.get("code") in (-2011, -2013):
                return True, None
        else:
            msg = str(data)
        return False, msg or f"iptal başarısız status={st}"

    # ─────────────────────────────────────────────────────────────────────────
    # MARKET emri — precision-retry'lı
    # ─────────────────────────────────────────────────────────────────────────
    def _send_market_order(
        self, symbol: str, side: str, qty: float, reduce_only: bool = False
    ) -> tuple[int, object]:
        """
        MARKET emri gönder. Binance bazı sembollerde exchangeInfo'da bildirdiğinden
        DAHA AZ ondalık kabul eder (ör. XRPUSDT: quantityPrecision=3 der ama gerçekte
        1 ondalık). "Precision is over the maximum" hatası alırsak ondalığı azaltarak
        tekrar deneriz (3→2→1→0). Reddedilen emir açılmaz → para riski yok.

        reduce_only=True: pozisyon kapatma (reverse/güvenlik) — sadece azaltır, ters açmaz.

        Returns: (status, data) — son denemenin sonucu.
        """
        # Önce normal (step'e yuvarlanmış) miktarla dene; sonra azalan ondalıkla.
        candidates: list[str] = [_str_amount(qty)]
        for decimals in (3, 2, 1, 0):
            q = _floor_to_decimals(qty, decimals)
            if q not in candidates:
                candidates.append(q)

        status, data = 0, {"msg": "deneme yok"}
        for q in candidates:
            # Sıfır/boş miktarı atla (ör. küçük qty 0 ondalığa floor'lanınca "0").
            try:
                if float(q) <= 0:
                    continue
            except (TypeError, ValueError):
                continue
            params = {"symbol": symbol, "side": side, "type": "MARKET", "quantity": q}
            if reduce_only:
                params["reduceOnly"] = "true"
            status, data = signed_request(
                self._settings, "POST", "/fapi/v1/order", params,
            )
            if status == 200:
                return status, data
            msg = str(data.get("msg", "")) if isinstance(data, dict) else str(data)
            # Sadece precision hatasında tekrar dene; başka hata → hemen dön.
            if "recision" not in msg:
                return status, data
            logger.warning(
                "Futures MARKET precision reddi symbol=%s qty=%s — daha az ondalık denenecek.",
                symbol, q,
            )
        return status, data

    # ─────────────────────────────────────────────────────────────────────────
    # Koruma emri (TP veya SL) — closePosition market
    # ─────────────────────────────────────────────────────────────────────────
    def _place_protection(
        self,
        *,
        symbol: str,
        exit_side: str,     # SELL (LONG çıkışı) / BUY (SHORT çıkışı)
        order_type: str,    # "STOP_MARKET" veya "TAKE_PROFIT_MARKET"
        stop_price: float,
    ) -> tuple[int | None, str | None]:
        """
        Tüm pozisyonu kapatan tetik emri (closePosition=true → miktar gerekmez).
        Returns: (algo_order_id, None) veya (None, hata).

        NOT: Binance 2025-12-09'da koşullu emirleri (STOP_MARKET/TAKE_PROFIT_MARKET)
        eski /fapi/v1/order'dan yeni /fapi/v1/algoOrder endpoint'ine taşıdı. Eski
        endpoint -4120 "Order type not supported... use Algo Order API" verir.
        Farklar: algoType=CONDITIONAL zorunlu, stopPrice→triggerPrice, dönen id orderId→algoId.
        """
        # KRİTİK: triggerPrice tick_size'a yuvarlanmalı. Aksi halde düşük fiyatlı
        # sembollerde (DOGE gibi) 8 ondalıklı ham değer tick'i aşar ve Binance
        # "Stop price less than zero [-4006]" (aslında precision) hatası verir.
        trigger = self._round_price(symbol, stop_price)
        params = {
            "algoType": "CONDITIONAL",          # yeni: zorunlu
            "symbol": symbol,
            "side": exit_side,
            "type": order_type,                 # STOP_MARKET / TAKE_PROFIT_MARKET
            "triggerPrice": _str_amount(trigger),  # tick'e yuvarlanmış; eski 'stopPrice' yerine
            "closePosition": "true",
            "workingType": "MARK_PRICE",        # likidasyonla aynı referans — tutarlı tetik
        }
        # "Order would immediately trigger" — XRP gibi oynak sembollerde açılış anında
        # fiyat anlık spike yapıp tetik seviyesine değer → emir reddedilir. Spike geçici
        # olduğu için kısa bekleyip TEKRAR DENERİZ (fiyat normale dönünce kurulur).
        last_err: str | None = None
        for attempt in range(self._PROTECTION_RETRIES):
            status, data = signed_request(
                self._settings, "POST", "/fapi/v1/algoOrder", params
            )
            if status == 200 and isinstance(data, dict):
                try:
                    # Yeni endpoint id'yi 'algoId' alanında döndürür (eski 'orderId' değil).
                    oid = int(data.get("algoId") or data.get("orderId") or 0) or None
                except (TypeError, ValueError):
                    oid = None
                return oid, None
            msg = str(data.get("msg")) if isinstance(data, dict) else str(data)
            # Hata kodunu da err string'ine ekle: koruma nöbetçisi -4130 ('zaten var')
            # gibi kodları err metninden tespit edebilsin (msg alanı kodu içermeyebilir).
            code = data.get("code") if isinstance(data, dict) else None
            last_err = (
                f"{order_type} HTTP {status}: {msg}"
                + (f" [code {code}]" if code is not None else "")
            )
            # Sadece "immediately trigger" geçici hatasında bekle+retry; diğer hatalar kalıcı.
            if "immediately trigger" in msg.lower() and attempt < self._PROTECTION_RETRIES - 1:
                logger.info(
                    "Koruma '%s' immediately-trigger (spike) — %ss bekleyip tekrar denenecek symbol=%s.",
                    order_type, self._PROTECTION_RETRY_WAIT, symbol,
                )
                time.sleep(self._PROTECTION_RETRY_WAIT)
                continue
            break
        return None, last_err

    # ─────────────────────────────────────────────────────────────────────────
    # KORUMA NÖBETÇİSİ — açık pozisyonun EKSİK TP/SL emirlerini sonradan kur
    # ─────────────────────────────────────────────────────────────────────────
    @staticmethod
    def _protection_already_exists(err: str | None) -> bool:
        """
        Koruma emri hatası 'zaten var' anlamına mı geliyor? (-4130 veya 'existing').
        Bu durumda o yön zaten korumalı sayılır → tekrar kurmaya çalışmayız.
        """
        if not err:
            return False
        e = err.lower()
        return "-4130" in e or "existing" in e

    def ensure_protection(
        self,
        symbol: str,
        side: str,
        tp_price: float | None,
        stop_price: float | None,
        need_tp: bool,
        need_sl: bool,
    ) -> dict:
        """
        Açık pozisyon için EKSİK koruma emirlerini kur (koruma nöbetçisi).

        side: pozisyon yönü ("LONG"/"SHORT"). need_tp/need_sl: hangileri eksik.
        -4130 ('zaten var') → o yön zaten korumalı sayılır (done=True).
        immediately trigger / diğer hata → henüz kurulamadı (done=False, sonra denenir).

        Returns: {"tp_id": int|None, "sl_id": int|None, "tp_done": bool, "sl_done": bool}
          done=True: emir kuruldu (id döner) VEYA zaten vardı (-4130).
        """
        # LONG çıkışı SELL, SHORT çıkışı BUY (giriş yönünün tersi).
        exit_side = "SELL" if side == "LONG" else "BUY"

        # Başlangıç: eksik OLMAYAN bacak zaten "tamam" sayılır (dokunulmaz).
        res = {
            "tp_id": None,
            "sl_id": None,
            "tp_done": not need_tp,
            "sl_done": not need_sl,
        }

        # ── SL eksikse kur ────────────────────────────────────────────────
        if need_sl and stop_price is not None:
            sl_id, err = self._place_protection(
                symbol=symbol, exit_side=exit_side,
                order_type="STOP_MARKET",
                stop_price=self._round_price(symbol, stop_price),
            )
            if err is None:
                res["sl_id"] = sl_id
                res["sl_done"] = True
            elif self._protection_already_exists(err):
                # Binance'te zaten bir SL var → korumalı kabul et (id bilinmiyor).
                res["sl_done"] = True
            else:
                # Geçici hata (örn immediately-trigger) → sonraki tick'te tekrar dene.
                res["sl_done"] = False
                logger.info(
                    "Koruma nöbetçisi SL kurulamadı symbol=%s err=%s — sonra denenecek.",
                    symbol, err,
                )

        # ── TP eksikse kur ────────────────────────────────────────────────
        if need_tp and tp_price is not None:
            tp_id, err = self._place_protection(
                symbol=symbol, exit_side=exit_side,
                order_type="TAKE_PROFIT_MARKET",
                stop_price=self._round_price(symbol, tp_price),
            )
            if err is None:
                res["tp_id"] = tp_id
                res["tp_done"] = True
            elif self._protection_already_exists(err):
                res["tp_done"] = True
            else:
                res["tp_done"] = False
                logger.info(
                    "Koruma nöbetçisi TP kurulamadı symbol=%s err=%s — sonra denenecek.",
                    symbol, err,
                )

        return res

    # ─────────────────────────────────────────────────────────────────────────
    # ANA AKIŞ
    # ─────────────────────────────────────────────────────────────────────────
    def place_market_order(self, signal: Signal) -> OrderExecutionResult:
        s = self._settings
        if not s.binance_api_key or not s.binance_api_secret:
            return OrderExecutionResult(
                ok=False, error="Futures API key/secret eksik (BINANCE_API_KEY/SECRET)."
            )

        symbol = tradingview_to_binance_symbol(signal.symbol_tv, s)
        side = "BUY" if signal.side.value == "LONG" else "SELL"
        exit_side = "SELL" if signal.side.value == "LONG" else "BUY"

        # ── MUM-SÜPÜRME KORUMASI (reverse'den ÖNCE) ───────────────────────
        # Sinyal mumu çok büyükse ve TP/SL'yi süpürdüyse, fiyat zaten o seviyeye
        # değdi → likidite toplandı → işlem amaçsız → açma.
        swept, swreason = self._candle_swept_target(signal)
        if swept:
            logger.info("Mum-süpürme koruması: %s atlandı — %s", symbol, swreason)
            return OrderExecutionResult(
                ok=True, skipped=True, symbol_binance=symbol,
                error=f"Mum-süpürme: {swreason}",
            )

        # ── GİRİŞ KARARI (Faz 31): market ≤%0.1 sapma | limit >%0.1 ─────────
        entry_mode = "market"
        entry_reason = ""
        if signal.entry is not None:
            entry_mode, entry_reason = self._entry_decision(
                symbol, float(signal.entry), signal.timeframe
            )
            if entry_mode == "skip":
                logger.info("Giriş atlandı: %s — %s", symbol, entry_reason)
                return OrderExecutionResult(
                    ok=True, skipped=True, symbol_binance=symbol,
                    error=f"Slippage: {entry_reason}",
                )
            if entry_mode == "limit":
                logger.info("Limit emir yolu: %s — %s", symbol, entry_reason)

        # ── REVERSE + TEK POZİSYON ────────────────────────────────────────
        # Aynı sembolde açık pozisyon var mı? (tek kaynak doğruluk: Binance)
        #   - Aynı yön  → yeni emir AÇMA, eskiye dokunma (skipped).
        #   - Ters yön  → eski pozisyonu kapat (+ TP/SL otomatik iptal), sonra yeni aç.
        reversed_from: str | None = None
        added_to_existing = False
        current_amt = self._current_position_amt(symbol)
        if abs(current_amt) > 1e-12:
            current_is_long = current_amt > 0
            new_is_long = side == "BUY"
            if current_is_long == new_is_long:
                # Aynı yönde zaten pozisyon var.
                if not self._runtime_bool("ayni_yon_ekleme", False):
                    # Varsayılan: üst üste açma → atla.
                    return OrderExecutionResult(
                        ok=True, skipped=True, symbol_binance=symbol,
                        error=(f"Zaten {'LONG' if current_is_long else 'SHORT'} pozisyon "
                               f"açık; yeni {signal.side.value} atlandı."),
                    )
                # Ekleme modu açık: pozisyona EKLE. Eski stop/TP'yi iptal et
                # (yeni sinyalin stop/TP'si büyümüş pozisyonun tamamına kurulacak).
                added_to_existing = True
                self._cancel_open_algo_orders(symbol)
                logger.info(
                    "Aynı yön ekleme: mevcut %s pozisyona ekleniyor (symbol=%s).",
                    "LONG" if current_is_long else "SHORT", symbol,
                )
            # Ters yön → eski pozisyonu kapat, sonra yeni yönde aç.
            reversed_from = "LONG" if current_is_long else "SHORT"
            if not self._close_position(symbol, current_amt):
                return OrderExecutionResult(
                    ok=False,
                    error="Reverse: eski pozisyon kapatılamadı, yeni emir açılmadı.",
                )
            logger.info(
                "Reverse: %s pozisyon kapatıldı, %s açılacak (symbol=%s).",
                reversed_from, signal.side.value, symbol,
            )

        # Kaldıraç + margin tipini garanti et.
        self._ensure_leverage_and_margin(symbol)

        entry_px: float | None = None
        stop_px: float | None = None

        # ── RİSK MODU ─────────────────────────────────────────────────────
        if signal.uses_risk_sizing():
            # Limit yolunda planlama fiyatı = indikatör girişi; market = anlık fiyat.
            px = float(signal.entry) if entry_mode == "limit" else self._last_price(symbol)
            if px is None:
                return OrderExecutionResult(
                    ok=False, error="Futures: risk modu için fiyat alınamadı."
                )
            entry_px = px

            # Mutlak stop_loss varsa sabit kalır (Faz 31 — R için qty buna göre).
            stop = resolve_stop_price(px, signal.side, signal)
            if stop is None:
                return OrderExecutionResult(
                    ok=False, error="Futures: stop_loss veya stop_yuzde gerekli."
                )
            stop_px = stop

            vstop = validate_stop_vs_entry(px, stop, signal.side)
            if vstop:
                return OrderExecutionResult(ok=False, error=f"Futures: {vstop}")

            # ── MİN-STOP KORUMASI ──────────────────────────────────────────
            # Stop, girişe çok yakınsa (dar stop) açılış anındaki oynaklık/spike
            # stop'u anında geçer → SL "immediately trigger" alır, pozisyon
            # güvenlik için kapatılır (işlem boşa açılıp kapanır). Bunu baştan ele.
            min_stop_pct = self._slip_cfg("min_stop_mesafe_pct", 0.4)
            if min_stop_pct > 0:
                stop_mesafe_pct = abs(px - stop) / px * 100.0
                if stop_mesafe_pct < min_stop_pct:
                    logger.info(
                        "Min-stop koruması: %s atlandı — stop mesafesi %%%.2f < %%%.2f",
                        symbol, stop_mesafe_pct, min_stop_pct,
                    )
                    return OrderExecutionResult(
                        ok=True, skipped=True, symbol_binance=symbol,
                        error=(f"Min-stop koruması: stop çok dar "
                               f"(%{stop_mesafe_pct:.2f} < %{min_stop_pct:g}) — işlem atlandı"),
                    )

            quote_a, _ = pair_quote_and_base(symbol)
            balance = get_futures_available_balance(s, quote_a)
            if balance is None:
                return OrderExecutionResult(
                    ok=False, error="Futures: cüzdan bakiyesi okunamadı."
                )
            if balance <= 0:
                return OrderExecutionResult(
                    ok=False, error="Futures: kullanılabilir bakiye 0."
                )

            risk_quote = balance * (float(signal.risk_yuzde) / 100.0)
            dist = abs(px - stop)
            if dist <= 0:
                return OrderExecutionResult(
                    ok=False, error="Futures: giriş ile stop arasında mesafe yok."
                )

            # 1R hedefli miktar.
            qty = risk_quote / dist

            # Marja sığdır: gerekli marj = notional / kaldıraç ≤ bakiye*0.95.
            # Sığmıyorsa miktarı kıs (risk azalır, güvenli taraf).
            max_qty_by_margin = (balance * 0.95 * float(self._effective_leverage())) / px
            if qty > max_qty_by_margin:
                logger.info(
                    "Futures: miktar marja göre kırpıldı %.8f → %.8f (sembol=%s)",
                    qty, max_qty_by_margin, symbol,
                )
                qty = max_qty_by_margin

            qty = self._round_qty(symbol, qty)
            if qty <= 0:
                return OrderExecutionResult(
                    ok=False,
                    error="Futures: hesaplanan miktar 0 (bakiye/risk/kaldıraç yetersiz).",
                )
            min_qty = self._min_qty_for(symbol)
            if min_qty > 0 and qty + 1e-15 < min_qty:
                return OrderExecutionResult(
                    ok=False,
                    error=f"Futures: miktar ({qty:g}) minimum ({min_qty:g}) altında.",
                )
            min_notional = self._min_notional_for(symbol)
            if qty * px + 1e-9 < min_notional:
                return OrderExecutionResult(
                    ok=False,
                    error=(
                        f"Futures: notional (~{qty * px:.2f} {quote_a}) minimum "
                        f"(~{min_notional:g}) altında. risk_yuzde veya kaldıraç artır."
                    ),
                )

        # ── SABİT MİKTAR MODU (stop yok → korumasız; dikkat) ───────────────
        else:
            px = self._last_price(symbol)
            if px is None:
                return OrderExecutionResult(
                    ok=False, error="Futures: anlık fiyat alınamadı."
                )
            qty = self._round_qty(symbol, float(signal.volume))
            if qty <= 0:
                return OrderExecutionResult(ok=False, error="Futures: hacim > 0 olmalı.")
            min_qty = self._min_qty_for(symbol)
            if min_qty > 0 and qty + 1e-15 < min_qty:
                return OrderExecutionResult(
                    ok=False,
                    error=f"Futures: hacim ({qty:g}) minimum ({min_qty:g}) altında.",
                )
            logger.warning("Futures: sabit hacim modu — stop yok, pozisyon korumasız!")

        # ── LIMIT EMİR YOLU (Faz 31) ─────────────────────────────────────
        if entry_mode == "limit" and signal.uses_risk_sizing() and stop_px is not None:
            wait_secs = self._timeframe_wait_seconds(signal.timeframe)
            # Binance: GTD > now+600sn (eşitlik 400). +30sn pay.
            gtd_ms = int((time.time() + wait_secs + 30) * 1000)
            from datetime import datetime, timezone

            limit_expires_iso = datetime.fromtimestamp(
                gtd_ms / 1000.0, tz=timezone.utc
            ).isoformat()
            tp_plan = resolve_take_profit_price(entry_px, stop_px, signal.side, signal)
            planned_r = self._planned_r_value(entry_px, stop_px, tp_plan)

            logger.info(
                "Futures LIMIT GTD: symbol=%s timeframe=%r wait=%ss expires=%s",
                symbol, signal.timeframe, wait_secs + 30, limit_expires_iso,
            )
            status, data = self._send_limit_order(
                symbol, side, qty, float(signal.entry), gtd_ms
            )
            if status != 200 or not isinstance(data, dict):
                msg = data.get("msg") if isinstance(data, dict) else data
                return OrderExecutionResult(
                    ok=False,
                    error=f"Futures LIMIT HTTP {status}: {msg}",
                )
            try:
                order_id = int(data.get("orderId") or 0) or None
            except (TypeError, ValueError):
                order_id = None

            logger.info(
                "Futures LIMIT PENDING: symbol=%s orderId=%s price=%s qty=%s GTD=%ss",
                symbol, order_id, signal.entry, qty, wait_secs,
            )
            return OrderExecutionResult(
                ok=True,
                pending=True,
                order=order_id,
                volume=qty,
                symbol_binance=symbol,
                entry_price=float(signal.entry),
                stop_price=stop_px,
                tp_price=tp_plan,
                entry_mode="limit",
                planned_r=planned_r,
                limit_expires_at=limit_expires_iso,
                reversed_from=reversed_from,
                added_to_existing=added_to_existing,
            )

        # ── MARKET emri (precision-retry'lı) ───────────────────────────────
        status, data = self._send_market_order(symbol, side, qty)
        if status != 200 or not isinstance(data, dict):
            msg = data.get("msg") if isinstance(data, dict) else data
            return OrderExecutionResult(ok=False, error=f"Futures MARKET HTTP {status}: {msg}")

        try:
            order_id = int(data.get("orderId") or 0) or None
        except (TypeError, ValueError):
            order_id = None
        try:
            executed_qty = float(data.get("executedQty") or 0.0) or None
        except (TypeError, ValueError):
            executed_qty = None
        try:
            avg_price = float(data.get("avgPrice") or 0.0) or None
        except (TypeError, ValueError):
            avg_price = None
        try:
            cum_quote = float(data.get("cumQuote") or 0.0) or None
        except (TypeError, ValueError):
            cum_quote = None

        actual_vol = executed_qty if executed_qty and executed_qty > 0 else qty
        avg_entry = avg_price if avg_price and avg_price > 0 else entry_px

        logger.info(
            "Futures MARKET: symbol=%s side=%s orderId=%s execQty=%s avgPrice=%s mode=%s",
            symbol, side, order_id, executed_qty, avg_price, entry_mode,
        )

        # ── TP / SL (risk modu + dolum) ────────────────────────────────────
        tp_order: int | None = None
        tp_error: str | None = None
        sl_order: int | None = None
        sl_error: str | None = None
        tp_price_for_repo: float | None = None
        planned_r: float | None = None

        if signal.uses_risk_sizing() and stop_px is not None and actual_vol > 0:
            # MARKET dolum fiyatına göre TP; stop SABİT (mutlak stop_loss korunur).
            sizing_entry = avg_entry if avg_entry is not None else entry_px
            # SL — her zaman.
            sl_id, err = self._place_protection(
                symbol=symbol, exit_side=exit_side,
                order_type="STOP_MARKET",
                stop_price=self._round_price(symbol, stop_px),
            )
            if err:
                sl_error = err
                logger.warning("Futures SL başarısız symbol=%s err=%s", symbol, err)
            else:
                sl_order = sl_id

            # TP — indikatör mutlak hedef veya tp_r; giriş = gerçek dolum fiyatı.
            tp_raw = (
                resolve_take_profit_price(sizing_entry, stop_px, signal.side, signal)
                if sizing_entry is not None else None
            )
            if tp_raw is not None:
                tp_price_for_repo = tp_raw
                planned_r = self._planned_r_value(sizing_entry, stop_px, tp_raw)
                tp_id, terr = self._place_protection(
                    symbol=symbol, exit_side=exit_side,
                    order_type="TAKE_PROFIT_MARKET",
                    stop_price=self._round_price(symbol, tp_raw),
                )
                if terr:
                    tp_error = terr
                    logger.warning("Futures TP başarısız symbol=%s err=%s", symbol, terr)
                else:
                    tp_order = tp_id

            logger.info(
                "Futures koruma: symbol=%s sl=%s tp=%s stop=%s tp_price=%s",
                symbol, sl_order, tp_order, stop_px, tp_price_for_repo,
            )

            # ── KORUMA GARANTİSİ ──────────────────────────────────────────
            # SL kurulamadıysa (örn "Order would immediately trigger" — fiyat
            # açılış anında çok oynak) pozisyon KORUMASIZ kalır = sınırsız risk.
            # Bu kabul edilemez → pozisyonu güvenlik için HEMEN kapat.
            # (immediately-trigger zaten fiyatın stop/hedef seviyesinde olması
            #  demek; kapatmak doğru sonucu verir.)
            if sl_error is not None:
                logger.warning(
                    "SL kurulamadı (%s) → pozisyon güvenlik için kapatılıyor symbol=%s.",
                    sl_error, symbol,
                )
                signed_amt = actual_vol if side == "BUY" else -actual_vol
                self._close_position(symbol, signed_amt)
                return OrderExecutionResult(
                    ok=False,
                    error=(f"Koruma (SL) kurulamadı, pozisyon güvenlik için kapatıldı. "
                           f"Sebep: {sl_error}"),
                    symbol_binance=symbol,
                )

        return OrderExecutionResult(
            ok=True,
            order=order_id,
            volume=actual_vol,
            price=cum_quote,
            tp_order=tp_order,
            tp_error=tp_error,
            sl_order=sl_order,
            sl_error=sl_error,
            symbol_binance=symbol,
            entry_price=avg_entry,
            stop_price=stop_px,
            tp_price=tp_price_for_repo,
            reversed_from=reversed_from,
            added_to_existing=added_to_existing,
            entry_mode="market",
            planned_r=planned_r,
        )

    # ─────────────────────────────────────────────────────────────────────────
    # Telegram /sat uyumu: pozisyonu market ile kapat (reduceOnly)
    # ─────────────────────────────────────────────────────────────────────────
    def market_sell_base(self, symbol: str, quantity: float) -> OrderExecutionResult:
        """
        Açık LONG'u kapatmak için reduceOnly MARKET SELL.
        (Futures'ta tam kapatma için tracker'ın kapanış algılaması esas; bu komut yedeği.)
        """
        s = self._settings
        if not s.binance_api_key or not s.binance_api_secret:
            return OrderExecutionResult(ok=False, error="Futures API key/secret eksik.")
        sym = symbol.upper()
        qty = self._round_qty(sym, float(quantity))
        if qty <= 0:
            return OrderExecutionResult(ok=False, error="Miktar stepSize'a yuvarlanınca 0.")
        status, data = signed_request(
            s, "POST", "/fapi/v1/order",
            {"symbol": sym, "side": "SELL", "type": "MARKET",
             "quantity": _str_amount(qty), "reduceOnly": "true"},
        )
        if status != 200 or not isinstance(data, dict):
            msg = data.get("msg") if isinstance(data, dict) else data
            return OrderExecutionResult(ok=False, error=f"Futures satış HTTP {status}: {msg}")
        try:
            oid = int(data.get("orderId") or 0) or None
        except (TypeError, ValueError):
            oid = None
        return OrderExecutionResult(ok=True, order=oid, volume=qty)
