"""
Global Binance — POST /api/v3/order (MARKET + LIMIT + STOP_LOSS_LIMIT)
ve POST /api/v3/order/oco (One-Cancels-Other).

İşleyiş özeti:
    1) Sinyal risk modunda mı? (stop_loss veya stop_yuzde var mı?)
    2) Risk modu yoksa: sadece MARKET emir (eski sade akış).
    3) Risk modu varsa:
        a) Anlık fiyatı çek (giriş tahmini).
        b) Stop fiyatını çöz; entry/stop mantığını doğrula.
        c) Quote (USDT vb.) bakiyesinin risk_yuzde'sini "1R" sayıp pozisyon boyutla.
        d) MARKET emri at; gerçek dolum miktarını executedQty'den al.
        e) Dolum >0 ise:
             - tp_r > 0 ise OCO (TP LIMIT + STOP_LOSS_LIMIT) — biri tetiklenirse
               diğeri otomatik iptal olur.
             - tp_r == 0 ise tek STOP_LOSS_LIMIT (sadece SL).

Bu sayede pozisyon hem kâr al hem zarar durdur ile korunmuş olur.
Borsa-tarafı koruma, kendi process'inden çok daha güvenli — bot çökse bile
emirler Binance'te asılı kalır.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

from indicator_bot.application.ports import OrderExecutionResult
from indicator_bot.application.settings import Settings
from indicator_bot.domain.signal import Signal, TradeSide
from indicator_bot.infrastructure.binance.account import get_spot_asset_free
from indicator_bot.infrastructure.binance.exchange_info import (
    ExchangeInfoCache,
    SymbolFilters,
)
from indicator_bot.infrastructure.binance.quantize import quantize_down_to_step
from indicator_bot.infrastructure.binance.risk_sizing import (
    resolve_stop_price,
    resolve_take_profit_price,
    stop_limit_price,
    take_profit_price,
    validate_stop_vs_entry,
)
from indicator_bot.infrastructure.binance.symbols import (
    pair_quote_and_base,
    tradingview_to_binance_symbol,
)

logger = logging.getLogger(__name__)

# Filtreler cache'ten okunamadığında kullanılacak yedek minimum notional.
# Tutucu (kabaca makul) değer; çoğu USDT çiftinde min notional ~10 USDT.
_FALLBACK_MIN_NOTIONAL_USDT = 10.0


def _str_amount(x: float) -> str:
    """
    Binance miktar/fiyat alanları için en fazla 8 ondalık;
    sondaki gereksiz 0'ları ve nokta'yı kırp ki API "Invalid quantity" demesin.

    Örnek:
        0.10000000 → "0.1"
        5.00000000 → "5"
        0.00000000 → "0"  (sıfır olduğunda anlamlı kalsın)
    """
    s = f"{float(x):.8f}".rstrip("0").rstrip(".")
    return s if s else "0"


class BinanceOrderExecutor:
    """
    Risk modu ve OCO destekli global Binance spot executor.

    OrderExecutionPort uyumlu: place_market_order(signal) çağrılabilir.
    Ek: market_sell_base(symbol, qty) — Telegram /sat komutu için.
    """

    def __init__(
        self,
        settings: Settings,
        exchange_info: ExchangeInfoCache | None = None,
    ) -> None:
        # Settings'i dışarıdan al; ortam değişkenleri burada okunmaz (Clean Arch).
        self._settings = settings
        # ExchangeInfo cache: sembol filtreleri için lazy + TTL'li.
        # Dışarıdan inject edilebilir (testte fake verilir); verilmezse otomatik üret.
        self._info = exchange_info or ExchangeInfoCache(settings)

    # ─────────────────────────────────────────────────────────────────────────
    # Filtre yardımcıları — borsa adım büyüklüklerine uygunluk
    # ─────────────────────────────────────────────────────────────────────────
    def _filters(self, symbol: str) -> SymbolFilters | None:
        """Cache wrapper — testte / mock için tek yere indirgenmiş erişim."""
        try:
            return self._info.get(symbol)
        except Exception as exc:
            # Cache içinde beklenmedik hata olsa bile emir akışını öldürme.
            logger.warning("ExchangeInfoCache hata symbol=%s err=%s", symbol, exc)
            return None

    def _round_qty(self, symbol: str, qty: float) -> float:
        """
        Miktarı LOT_SIZE.stepSize'a aşağı yuvarla. Filtre bilinmiyorsa olduğu gibi dön.
        """
        f = self._filters(symbol)
        if f is None or f.step_size <= 0:
            return qty
        return quantize_down_to_step(qty, f.step_size)

    def _round_price(self, symbol: str, price: float) -> float:
        """
        Fiyatı PRICE_FILTER.tickSize'a aşağı yuvarla.
        Not: TP fiyatları için 'aşağı yuvarlama' biraz daha kötü dolum demek ama
        kabul edilen bir kayıp. (Yukarı yuvarlamak filtreden geçmez.)
        """
        f = self._filters(symbol)
        if f is None or f.tick_size <= 0:
            return price
        return quantize_down_to_step(price, f.tick_size)

    def _min_notional_for(self, symbol: str) -> float:
        """Sembolün min notional değeri; cache başarısızsa fallback döner."""
        f = self._filters(symbol)
        if f is None or f.min_notional <= 0:
            return _FALLBACK_MIN_NOTIONAL_USDT
        return f.min_notional

    def _min_qty_for(self, symbol: str) -> float:
        """Sembolün minimum miktar değeri; bilinmiyorsa 0 (kontrol atla)."""
        f = self._filters(symbol)
        if f is None:
            return 0.0
        return f.min_qty

    # ─────────────────────────────────────────────────────────────────────────
    # HMAC imzalama + HTTP yardımcıları
    # ─────────────────────────────────────────────────────────────────────────
    def _build_signed_query(self, params: dict[str, str]) -> str:
        """
        Tüm parametreleri URL-encode edip HMAC-SHA256 imzasını ekle.
        Binance imzalı uçlar için zorunlu.
        """
        query = urllib.parse.urlencode(params)
        signature = hmac.new(
            self._settings.binance_api_secret.encode("utf-8"),
            query.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return f"{query}&signature={signature}"

    def _signed_post(self, path: str, params: dict[str, str]) -> tuple[int, dict]:
        """
        İmzalı POST. Body olarak x-www-form-urlencoded gönderir (Binance standardı).
        Header'da X-MBX-APIKEY zorunlu.

        Returns: (HTTP status code, decoded JSON dict)
        """
        url = f"{self._settings.binance_base_url.rstrip('/')}{path}"
        body = self._build_signed_query(params).encode("utf-8")
        req = urllib.request.Request(
            url=url,
            data=body,
            method="POST",
            headers={
                "X-MBX-APIKEY": self._settings.binance_api_key,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        # 20 sn timeout: OCO + ağ + Binance ölçü süresi için yeterli.
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = resp.read().decode("utf-8")
            return resp.status, json.loads(payload)

    def _last_price_public(self, symbol: str) -> float | None:
        """
        Anlık fiyat — risk modu için giriş tahmini.
        İmzasız uç (/api/v3/ticker/price); ağ/parse hatalarında None döner.
        """
        base = self._settings.binance_base_url.rstrip("/")
        q = urllib.parse.urlencode({"symbol": symbol})
        url = f"{base}/api/v3/ticker/price?{q}"
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            # Logla ama None dön — üst katman uygun hata mesajı verir.
            logger.warning("Binance fiyat okunamadı symbol=%s err=%s", symbol, exc)
            return None

        if not isinstance(data, dict) or "price" not in data:
            return None
        try:
            return float(data["price"])
        except (TypeError, ValueError):
            return None

    # ─────────────────────────────────────────────────────────────────────────
    # OCO (One-Cancels-Other): TP LIMIT + STOP_LOSS_LIMIT aynı anda
    # ─────────────────────────────────────────────────────────────────────────
    def _place_oco_exit(
        self,
        *,
        symbol: str,
        side: str,              # "SELL" (LONG çıkışı) veya "BUY" (SHORT çıkışı)
        quantity: float,
        tp_price: float,        # LIMIT_MAKER (kâr al) hedef fiyat
        stop_price: float,      # STOP_LOSS_LIMIT tetik fiyatı
        stop_limit_price: float # Tetiklenince gönderilecek LIMIT fiyatı
    ) -> tuple[int | None, int | None, str | None]:
        """
        OCO emir gönder. İki emir aynı anda asılır:
            - LIMIT_MAKER (TP)
            - STOP_LOSS_LIMIT (SL)
        Biri dolduğunda Binance diğerini otomatik iptal eder.

        Returns:
            (tp_order_id, sl_order_id, None)         başarılıysa
            (None, None, "kısa hata metni")          başarısızsa
        """
        ts = str(int(time.time() * 1000))
        rw = str(self._settings.binance_recv_window_ms)

        # OCO parametreleri — Binance docs: https://binance-docs.github.io/apidocs/spot/en/#new-oco-trade
        # Önemli kısıtlar:
        #   - LIMIT_MAKER fiyatı bugünkü piyasaya göre 'sat üstü / al altı' olmalı.
        #   - stopPrice / stopLimitPrice piyasa tarafında olmalı.
        # Bu koşulları üst katmanda (resolve_stop_price + take_profit_price) garantiledik.
        params: dict[str, str] = {
            "symbol": symbol,
            "side": side,
            "quantity": _str_amount(quantity),
            "price": _str_amount(tp_price),
            "stopPrice": _str_amount(stop_price),
            "stopLimitPrice": _str_amount(stop_limit_price),
            "stopLimitTimeInForce": "GTC",  # SL tetiklenince LIMIT iptal edilene dek bekler
            "recvWindow": rw,
            "timestamp": ts,
        }

        try:
            status, data = self._signed_post("/api/v3/order/oco", params)
        except urllib.error.HTTPError as exc:
            # Binance reddederse 4xx ile gövdesinde "msg" döner — yakala ve oku.
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            return None, None, f"OCO HTTP {exc.code}: {body or exc.reason}"
        except Exception as exc:
            return None, None, f"OCO: {exc}"

        if status != 200:
            return None, None, f"OCO HTTP {status}: {data}"

        # Binance OCO yanıtı: {"orderListId":..., "orders":[{"orderId":..., "symbol":..., ...}, ...], "orderReports": [...]}
        # "orderReports" daha zengin — her emrin "type" alanını içerir (LIMIT_MAKER vs STOP_LOSS_LIMIT).
        if not isinstance(data, dict):
            return None, None, f"OCO: beklenmeyen yanıt {data}"

        tp_id: int | None = None
        sl_id: int | None = None

        # Önce orderReports'a bak (type bilgisi daha güvenli).
        reports = data.get("orderReports")
        if isinstance(reports, list):
            for r in reports:
                if not isinstance(r, dict):
                    continue
                t = str(r.get("type", "")).upper()
                try:
                    oid = int(r.get("orderId") or 0) or None
                except (TypeError, ValueError):
                    oid = None
                if t == "LIMIT_MAKER":
                    tp_id = oid
                elif t == "STOP_LOSS_LIMIT":
                    sl_id = oid

        # Yedek: orderReports yoksa orders array'inden ilk iki id'yi al (sıra garanti değil ama elde ne varsa).
        if tp_id is None and sl_id is None:
            orders = data.get("orders")
            if isinstance(orders, list) and len(orders) >= 2:
                try:
                    tp_id = int(orders[0].get("orderId") or 0) or None
                    sl_id = int(orders[1].get("orderId") or 0) or None
                except (TypeError, ValueError, AttributeError):
                    pass

        return tp_id, sl_id, None

    # ─────────────────────────────────────────────────────────────────────────
    # Tek STOP_LOSS_LIMIT (sadece SL — tp_r == 0 ise)
    # ─────────────────────────────────────────────────────────────────────────
    def _place_stop_loss_limit(
        self,
        *,
        symbol: str,
        side: str,              # "SELL" (LONG çıkışı) veya "BUY" (SHORT çıkışı)
        quantity: float,
        stop_price: float,
        stop_limit_price: float,
    ) -> tuple[int | None, str | None]:
        """
        Sadece zarar durdur emri — kâr al istenmediğinde (tp_r == 0).
        Tip: STOP_LOSS_LIMIT (Binance'in tek-leg stop emri).
        """
        ts = str(int(time.time() * 1000))
        rw = str(self._settings.binance_recv_window_ms)
        params: dict[str, str] = {
            "symbol": symbol,
            "side": side,
            "type": "STOP_LOSS_LIMIT",
            "timeInForce": "GTC",
            "quantity": _str_amount(quantity),
            "stopPrice": _str_amount(stop_price),
            "price": _str_amount(stop_limit_price),
            "recvWindow": rw,
            "timestamp": ts,
        }
        try:
            status, data = self._signed_post("/api/v3/order", params)
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            return None, f"SL HTTP {exc.code}: {body or exc.reason}"
        except Exception as exc:
            return None, f"SL: {exc}"

        if status != 200:
            return None, f"SL HTTP {status}: {data}"
        if not isinstance(data, dict):
            return None, f"SL: beklenmeyen yanıt {data}"
        try:
            oid = int(data.get("orderId") or 0) or None
        except (TypeError, ValueError):
            oid = None
        return oid, None

    # ─────────────────────────────────────────────────────────────────────────
    # ANA AKIŞ: piyasa emri (+ varsa OCO veya tek SL)
    # ─────────────────────────────────────────────────────────────────────────
    def place_market_order(self, signal: Signal) -> OrderExecutionResult:
        """
        Tam emir akışı:
            1) Anahtar/secret kontrolü.
            2) Sembol normalize, side belirle.
            3) Risk modu varsa: fiyat + stop + bakiye → pozisyon boyutu.
               Yoksa: signal.volume kullan.
            4) MARKET emir at.
            5) Risk modu varsa: OCO veya tek SL ile pozisyonu koru.
        """
        # 1) Kimlik bilgileri olmadan API'ye gitmenin anlamı yok.
        if not self._settings.binance_api_key or not self._settings.binance_api_secret:
            return OrderExecutionResult(
                ok=False,
                error="Binance API key/secret eksik (BINANCE_API_KEY, BINANCE_API_SECRET).",
            )

        # 2) Sembol normalize (TV → Binance) + LONG=BUY / SHORT=SELL eşleme.
        symbol = tradingview_to_binance_symbol(signal.symbol_tv, self._settings)
        side = "BUY" if signal.side.value == "LONG" else "SELL"
        ts = str(int(time.time() * 1000))
        rw = str(self._settings.binance_recv_window_ms)

        # Risk modunda kullanılacak yardımcı değişkenler — TP/SL hesaplamasında lazım.
        entry_px: float | None = None
        stop_px: float | None = None

        # MARKET emrinin ortak parametreleri; aşağıda quantity / quoteOrderQty
        # eklenecek (risk modu, side ve quote birimine göre).
        params: dict[str, str] = {
            "symbol": symbol,
            "side": side,
            "type": "MARKET",
            "recvWindow": rw,
            "timestamp": ts,
        }

        # ─────────────────────────────────────────────────────────────────────
        # RİSK MODU: stop + bakiye → boyut
        # ─────────────────────────────────────────────────────────────────────
        if signal.uses_risk_sizing():
            # 3a) Anlık fiyat — giriş tahmini olarak kullanılacak.
            px = self._last_price_public(symbol)
            if px is None or px <= 0:
                return OrderExecutionResult(
                    ok=False, error="Binance: risk modu için anlık fiyat alınamadı."
                )
            entry_px = px

            # 3b) Stop fiyatını sinyalden çöz (mutlak veya yüzde).
            stop = resolve_stop_price(px, signal.side, signal)
            if stop is None:
                return OrderExecutionResult(
                    ok=False, error="Binance: stop_loss veya stop_yuzde gerekli."
                )
            stop_px = stop

            # 3c) Mantık doğrulaması (LONG'da stop entry altında mı vb.)
            vstop = validate_stop_vs_entry(px, stop, signal.side)
            if vstop:
                return OrderExecutionResult(ok=False, error=f"Binance: {vstop}")

            # 3d) Quote (USDT/ETH/BTC...) bakiyesini oku — risk yüzdesi buna uygulanır.
            quote_a, base_a = pair_quote_and_base(symbol)
            free_quote = get_spot_asset_free(self._settings, quote_a)
            if free_quote is None:
                return OrderExecutionResult(
                    ok=False, error="Binance: quote bakiyesi okunamadı."
                )

            # risk_quote = bakiyenin yüzde X'i; bu "1R zarar" olarak hedeflenir.
            risk_quote = free_quote * (float(signal.risk_yuzde) / 100.0)
            # giriş ile stop arasındaki mesafe = 1R'lik fiyat hareketi.
            dist = abs(px - stop)
            if dist <= 0:
                return OrderExecutionResult(
                    ok=False, error="Binance: giriş ile stop arasında mesafe yok."
                )

            # Sembolün minimum notional ve minimum quantity değerlerini (dinamik) al.
            # Cache başarısızsa _min_notional_for fallback (~10 USDT) döner; yine de
            # gerçek borsa rakamına yakın kalırız.
            min_notional = self._min_notional_for(symbol)
            min_qty_floor = self._min_qty_for(symbol)

            # 3e) Yön bazlı pozisyon boyutlama.
            if side == "BUY":
                # LONG → BUY MARKET. Quote (USDT) ile satın alacağımız taban coin.
                # quote_order = harcanacak USDT. Risk hesabı:
                #   zarar = miktar_base × dist  ;  miktar_base = quote_order / px
                #   risk_quote = quote_order × (dist / px) → quote_order = risk_quote × px / dist
                quote_order = risk_quote * px / dist

                # Asla bakiyenin tamamını harcatma; küçük tampon (0.1%) bırak.
                quote_order = min(quote_order, free_quote * 0.999)

                if quote_order <= 0:
                    return OrderExecutionResult(
                        ok=False, error="Binance: hesaplanan alım tutarı geçersiz."
                    )
                # Minimum notional kontrolü (dinamik — exchangeInfo'dan).
                if quote_a == "USDT" and quote_order + 1e-12 < min_notional:
                    return OrderExecutionResult(
                        ok=False,
                        error=(
                            f"Binance: LONG için hesaplanan alım tutarı (~{quote_order:.2f} USDT) "
                            f"minimum (~{min_notional:g} USDT) altında. "
                            "Serbest USDT veya risk_yuzde artırın."
                        ),
                    )
                # Binance MARKET BUY'da "ne kadar harcayacağımı söyleyeyim" formu.
                # NOT: quoteOrderQty quote birimi (USDT) cinsinden — adım yuvarlama gerekmez,
                # Binance kendisi taban miktarı stepSize'a göre fill eder.
                params["quoteOrderQty"] = _str_amount(quote_order)
                # Tahmini taban miktar (executedQty geldiğinde gerçekleşmiş ile değiştirilecek).
                vol = quote_order / px

            else:
                # SHORT → SELL MARKET (spot'ta zaten elimizde olan taban coini satarız).
                # Eldeki taban bakiyeyi oku.
                free_base = get_spot_asset_free(self._settings, base_a)
                if free_base is None:
                    return OrderExecutionResult(
                        ok=False, error="Binance: taban bakiye okunamadı."
                    )
                # Risk: qty_base × dist = risk_quote → qty_base = risk_quote / dist
                qty_base = risk_quote / dist
                # Bakiyeyi aşma + küçük tampon.
                qty_base = min(qty_base, free_base * 0.999)

                # MIKTAR'ı stepSize'a yuvarla — borsa "Quantity has too much precision" demesin.
                qty_base = self._round_qty(symbol, qty_base)

                if qty_base <= 0:
                    return OrderExecutionResult(
                        ok=False,
                        error="Binance: SHORT için taban coin bakiyesi veya risk yüzdesi yetersiz.",
                    )
                # min_qty kontrolü (LOT_SIZE.minQty).
                if min_qty_floor > 0 and qty_base + 1e-15 < min_qty_floor:
                    return OrderExecutionResult(
                        ok=False,
                        error=(
                            f"Binance: hesaplanan miktar ({qty_base:g}) sembolün minimum "
                            f"miktarının ({min_qty_floor:g}) altında."
                        ),
                    )
                # Notional eşiği.
                if quote_a == "USDT" and qty_base * px + 1e-12 < min_notional:
                    return OrderExecutionResult(
                        ok=False,
                        error=(
                            f"Binance: SHORT için hesaplanan satış tutarı (~{qty_base * px:.2f} USDT) "
                            f"minimum (~{min_notional:g} USDT) altında."
                        ),
                    )
                params["quantity"] = _str_amount(qty_base)
                vol = qty_base

        # ─────────────────────────────────────────────────────────────────────
        # SABİT HACİM MODU: signal.volume doğrudan kullanılır
        # ─────────────────────────────────────────────────────────────────────
        else:
            vol = float(signal.volume)
            quote_a, _ = pair_quote_and_base(symbol)

            # SHORT için stepSize yuvarlama; BUY'da quoteOrderQty kullanacağız (gerek yok).
            if side == "SELL":
                vol = self._round_qty(symbol, vol)
                min_qty_floor = self._min_qty_for(symbol)
                if min_qty_floor > 0 and vol + 1e-15 < min_qty_floor:
                    return OrderExecutionResult(
                        ok=False,
                        error=(
                            f"Binance: hacim ({vol:g}) sembolün minimum miktarının "
                            f"({min_qty_floor:g}) altında."
                        ),
                    )

            # Min notional kontrolü için anlık fiyatla notional hesapla.
            px = self._last_price_public(symbol)
            if px is None or px <= 0:
                return OrderExecutionResult(
                    ok=False, error="Binance: MARKET için anlık fiyat alınamadı."
                )
            notion = vol * px
            # Dinamik min notional (cache + fallback).
            min_notional = self._min_notional_for(symbol)
            if quote_a == "USDT" and notion + 1e-12 < min_notional:
                return OrderExecutionResult(
                    ok=False,
                    error=(
                        f"Binance: notional (~{notion:.2f} USDT) minimum "
                        f"(~{min_notional:g} USDT) altında."
                    ),
                )
            # LONG'da quote ile alış, SHORT'ta base miktarıyla satış formu kullan.
            if side == "BUY":
                params["quoteOrderQty"] = _str_amount(notion)
            else:
                params["quantity"] = _str_amount(vol)

        # ─────────────────────────────────────────────────────────────────────
        # 4) MARKET emrini gönder
        # ─────────────────────────────────────────────────────────────────────
        try:
            status, data = self._signed_post("/api/v3/order", params)
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            return OrderExecutionResult(
                ok=False, error=f"Binance HTTP {exc.code}: {body or exc.reason}"
            )
        except Exception as exc:
            return OrderExecutionResult(ok=False, error=f"Binance emir hatası: {exc}")

        # HTTP+JSON sanity kontrolleri.
        if status != 200:
            return OrderExecutionResult(ok=False, error=f"Binance HTTP {status}: {data}")
        if not isinstance(data, dict):
            return OrderExecutionResult(ok=False, error=f"Binance: beklenmeyen yanıt {data}")

        # Yanıttan ana alanları ayıkla — hepsi opsiyonel; type-safe parse.
        try:
            order_id = int(data.get("orderId") or 0) or None
        except (TypeError, ValueError):
            order_id = None
        try:
            executed_qty = float(data.get("executedQty") or 0.0) or None
        except (TypeError, ValueError):
            executed_qty = None
        try:
            cumm_quote = float(data.get("cummulativeQuoteQty") or 0.0) or None
        except (TypeError, ValueError):
            cumm_quote = None

        # Gerçek dolan miktar TP/SL emirlerinin temeli — slippage farkını kapatır.
        actual_vol = executed_qty if executed_qty and executed_qty > 0 else vol

        logger.info(
            "webhook Binance sonucu: symbol=%s orderId=%s executedQty=%s status=%s",
            data.get("symbol"),
            order_id,
            executed_qty,
            data.get("status"),
        )

        # ─────────────────────────────────────────────────────────────────────
        # 5) Risk modu + dolum varsa: pozisyonu koru (OCO veya tek SL)
        # ─────────────────────────────────────────────────────────────────────
        tp_order: int | None = None
        tp_error: str | None = None
        sl_order: int | None = None
        sl_error: str | None = None

        if (
            signal.uses_risk_sizing()
            and entry_px is not None
            and stop_px is not None
            and actual_vol > 0
        ):
            # Çıkış emrinin yönü, giriş yönünün tersi.
            exit_side = "SELL" if signal.side.value == "LONG" else "BUY"

            # Koruma emirleri SELL/BUY — bunlarda 'quantity' alanı stepSize'a
            # uygun olmak ZORUNDA. Borsa "Lot size too small / too precise" demesin.
            protect_qty = self._round_qty(symbol, actual_vol)

            # Stop tetiklendikten sonra LIMIT fiyatı (fill garantisi için 'kötü' tarafta).
            sl_limit_raw = stop_limit_price(
                stop_price=stop_px,
                entry_side=signal.side,
                offset_pct=self._settings.oco_stop_limit_offset_pct,
            )
            # Fiyatları tickSize'a yuvarla (aksi halde "Invalid price" hatası).
            stop_rounded = self._round_price(symbol, stop_px)
            sl_limit_rounded = self._round_price(symbol, sl_limit_raw)

            # TP fiyatı: indikatör mutlak hedef verdiyse (take_profit) onu, yoksa tp_r ile.
            tp_price_raw = resolve_take_profit_price(
                entry_px, stop_px, signal.side, signal
            )

            if tp_price_raw is not None:
                # OCO: TP + SL aynı anda. Biri tetiklenirse diğeri iptal.
                tp_price_rounded = self._round_price(symbol, tp_price_raw)

                tp_id, sl_id, err = self._place_oco_exit(
                    symbol=symbol,
                    side=exit_side,
                    quantity=protect_qty,
                    tp_price=tp_price_rounded,
                    stop_price=stop_rounded,
                    stop_limit_price=sl_limit_rounded,
                )
                if err:
                    # OCO komple başarısız; pozisyon korumasız kaldı. Üst katmana ipucu ver.
                    tp_error = err
                    sl_error = err
                    logger.warning(
                        "Binance OCO başarısız symbol=%s err=%s", symbol, err
                    )
                else:
                    tp_order, sl_order = tp_id, sl_id
                    logger.info(
                        "Binance OCO: symbol=%s tp=%s sl=%s tp_price=%s stop=%s sl_limit=%s qty=%s",
                        symbol,
                        tp_order,
                        sl_order,
                        tp_price_rounded,
                        stop_rounded,
                        sl_limit_rounded,
                        protect_qty,
                    )
            else:
                # Sadece SL — kullanıcı kâr al istemiyor.
                sl_id, err = self._place_stop_loss_limit(
                    symbol=symbol,
                    side=exit_side,
                    quantity=protect_qty,
                    stop_price=stop_rounded,
                    stop_limit_price=sl_limit_rounded,
                )
                if err:
                    sl_error = err
                    logger.warning(
                        "Binance SL başarısız symbol=%s err=%s", symbol, err
                    )
                else:
                    sl_order = sl_id
                    logger.info(
                        "Binance SL: symbol=%s sl=%s stop=%s sl_limit=%s qty=%s",
                        symbol,
                        sl_order,
                        stop_rounded,
                        sl_limit_rounded,
                        protect_qty,
                    )

        # Ortalama dolum fiyatı: cummulativeQuoteQty / executedQty.
        # Bu, pozisyon kaydında "gerçek entry" olarak saklanır; price polling burayı
        # baz alır (TP/SL'e ne kadar yakın hesabı).
        avg_entry: float | None = None
        if cumm_quote and actual_vol and actual_vol > 0:
            avg_entry = cumm_quote / actual_vol

        # Pozisyon repo'suna geçirilecek TP/SL fiyatları — risk modunda hesaplanmış değerler.
        # Risk modu yoksa stop_px ve TP yoktur → None kalır (pozisyon "korumasız" sayılır).
        tp_price_for_repo: float | None = None
        if signal.uses_risk_sizing() and entry_px and stop_px:
            tp_price_for_repo = resolve_take_profit_price(
                entry_px, stop_px, signal.side, signal
            )

        # Sonuç: ana emir başarılı (ok=True); koruma emirleri hatalı olsa bile
        # ana emir başarılı kabul edilir — UI bunu sl_error/tp_error'dan gösterir.
        return OrderExecutionResult(
            ok=True,
            order=order_id,
            volume=actual_vol,
            price=cumm_quote,
            tp_order=tp_order,
            tp_error=tp_error,
            sl_order=sl_order,
            sl_error=sl_error,
            # Faz A — pozisyon kaydı için ek alanlar:
            symbol_binance=symbol,
            entry_price=avg_entry,
            stop_price=stop_px,
            tp_price=tp_price_for_repo,
        )

    # ─────────────────────────────────────────────────────────────────────────
    # Telegram /sat komutu: market satış
    # ─────────────────────────────────────────────────────────────────────────
    def market_sell_base(self, symbol: str, quantity: float) -> OrderExecutionResult:
        """
        Eldeki taban coini market'ten sat — Telegram komutu için.
        Risk/TP/SL akışı yok; doğrudan tek MARKET SELL emri.
        """
        if not self._settings.binance_api_key or not self._settings.binance_api_secret:
            return OrderExecutionResult(ok=False, error="Binance API key/secret eksik.")
        if quantity <= 0:
            return OrderExecutionResult(ok=False, error="Satış miktarı > 0 olmalı.")

        # Miktarı stepSize'a yuvarla — Telegram'dan gelen serbest sayı borsa filtresine uymayabilir.
        sym_upper = symbol.upper()
        qty_rounded = self._round_qty(sym_upper, float(quantity))
        if qty_rounded <= 0:
            return OrderExecutionResult(
                ok=False,
                error="Satış miktarı stepSize'a yuvarlandığında 0 oluyor.",
            )

        ts = str(int(time.time() * 1000))
        rw = str(self._settings.binance_recv_window_ms)
        params: dict[str, str] = {
            "symbol": sym_upper,
            "side": "SELL",
            "type": "MARKET",
            "quantity": _str_amount(qty_rounded),
            "recvWindow": rw,
            "timestamp": ts,
        }
        try:
            status, data = self._signed_post("/api/v3/order", params)
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            return OrderExecutionResult(
                ok=False, error=f"Binance HTTP {exc.code}: {body or exc.reason}"
            )
        except Exception as exc:
            return OrderExecutionResult(ok=False, error=f"Binance satış emri: {exc}")

        if status != 200:
            return OrderExecutionResult(ok=False, error=f"Binance HTTP {status}: {data}")

        try:
            order_id = int(data.get("orderId") or 0) or None
        except (TypeError, ValueError):
            order_id = None
        try:
            executed_qty = float(data.get("executedQty") or 0.0) or None
        except (TypeError, ValueError):
            executed_qty = None

        logger.info(
            "Binance market satış: symbol=%s qty=%s orderId=%s",
            symbol,
            executed_qty or quantity,
            order_id,
        )
        return OrderExecutionResult(
            ok=True, order=order_id, volume=executed_qty or float(quantity)
        )
