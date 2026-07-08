"""
Pozisyon tracker — arka plan daemon thread.

Her N saniyede bir:
    1) Açık pozisyonları DB'den oku.
    2) Tüm sembollerin anlık fiyatını tek HTTP çağrıyla al.
    3) Her pozisyon için state machine'e sor: uyarı var mı?
    4) Uyarı varsa cooldown kontrolü → geçtiyse Telegram'a gönder + event olarak yaz.

Cooldown:
    - Settings.alert_cooldown_minutes (varsayılan 30) içinde aynı kind tekrarlanmaz.
    - Event tablosundan son atımı sorgulayıp karşılaştırırız.

Yaşam döngüsü:
    - app_factory.py içinde singleton kilit kontrolü sonrası start() çağrılır.
    - Thread daemon=True olduğu için bot kapanırsa o da kapanır.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from indicator_bot.application.ports import (
    OpenPositionRow,
    PositionRepositoryPort,
)
from indicator_bot.application.settings import Settings
from indicator_bot.infrastructure.binance.order_query import query_order
from indicator_bot.infrastructure.position_tracker.price_poller import fetch_batch_prices
from indicator_bot.infrastructure.position_tracker.state_machine import (
    Side,
    TrackedPosition,
    evaluate,
    signed_distance_pct,
)
from indicator_bot.infrastructure.telegram.notify import send_telegram_message

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Uyarı metinleri — Türkçe, emoji'li, tek satır
# ─────────────────────────────────────────────────────────────────────────────
def _format_alert_message(
    pos: TrackedPosition,
    kind: str,
    now_price: float,
    *,
    minutes_in_zone: int | None = None,
) -> str:
    """
    Uyarı mesajını üret. kind'e göre farklı format.

    Örnekler:
        🎯 BTCUSDT LONG: fiyat TP'ye yaklaştı (67800 → şu an 67780, %0.03 kala).
        ⚠️ ETHUSDT SHORT: fiyat stop bölgesine girdi (stop 3500, şu an 3490).
        ⏳ BTCUSDT LONG: 18 dakikadır stop bölgesinde bekliyor.
    """
    side = pos.side.value
    if kind == "approaching_tp" and pos.tp_price is not None:
        dist = abs(signed_distance_pct(now_price, pos.tp_price))
        return (
            f"🎯 {pos.symbol} {side}: fiyat TP'ye yaklaştı "
            f"(hedef {pos.tp_price:g}, şu an {now_price:g}, %{dist:.2f} kala)."
        )
    if kind == "approaching_sl" and pos.stop_price is not None:
        dist = abs(signed_distance_pct(now_price, pos.stop_price))
        return (
            f"⚠️ {pos.symbol} {side}: fiyat stop bölgesinde "
            f"(stop {pos.stop_price:g}, şu an {now_price:g}, %{dist:.2f})."
        )
    if kind == "stagnant_near_sl":
        m = minutes_in_zone or 0
        return (
            f"⏳ {pos.symbol} {side}: {m} dakikadır stop bölgesinde bekliyor "
            f"(şu an {now_price:g})."
        )
    # Bilinmeyen kind — yine de bir şey göster (debug için).
    return f"📌 {pos.symbol} {side}: {kind} (şu an {now_price:g})."


def _format_close_message(
    *,
    symbol: str,
    side: str,
    reason: str,
    close_price: float | None,
    pnl_quote: float | None,
    pnl_r: float | None,
) -> str:
    """
    Pozisyon kapanış bildirimi — Türkçe, emoji'li, tek satır.

    Örnekler:
        ✅ BTCUSDT LONG TP ile kapandı: fiyat 68000, PnL +12.34, +2.00R.
        🛑 ETHUSDT SHORT SL ile kapandı: fiyat 3550, PnL -5.10, -1.00R.
    """
    reason_u = reason.upper()
    if reason_u == "TP":
        head = f"✅ {symbol} {side} TP ile kapandı"
    elif reason_u == "SL":
        head = f"🛑 {symbol} {side} SL ile kapandı"
    else:
        head = f"📕 {symbol} {side} kapandı ({reason})"

    bits: list[str] = []
    if close_price is not None:
        bits.append(f"fiyat {close_price:g}")
    if pnl_quote is not None:
        bits.append(f"PnL {pnl_quote:+.2f}")
    if pnl_r is not None:
        bits.append(f"{pnl_r:+.2f}R")
    return head + (": " + ", ".join(bits) + "." if bits else ".")


def _parse_iso(value: str | None) -> datetime | None:
    """ISO-8601 string → timezone-aware datetime (TZ yoksa UTC varsay). Bozuksa None."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


# ─────────────────────────────────────────────────────────────────────────────
# Cooldown yardımcısı
# ─────────────────────────────────────────────────────────────────────────────
def _is_cooldown_active(
    last_at_iso: str | None,
    cooldown_minutes: int,
    now: datetime,
) -> bool:
    """
    Son uyarı `cooldown_minutes` dakikadan önceyse cooldown bitmiştir → False.
    Sınırın içindeyse True (uyarı atma).
    """
    if not last_at_iso:
        return False
    try:
        last_at = datetime.fromisoformat(last_at_iso)
    except ValueError:
        # Hatalı format → cooldown'u atlayıp uyarıyı gönder (güvenlik tarafı).
        return False
    # ISO-8601 string TZ'siz gelirse UTC varsay.
    if last_at.tzinfo is None:
        last_at = last_at.replace(tzinfo=timezone.utc)
    return (now - last_at) < timedelta(minutes=cooldown_minutes)


# ─────────────────────────────────────────────────────────────────────────────
# Ana tracker sınıfı
# ─────────────────────────────────────────────────────────────────────────────
class PositionTracker:
    """
    Daemon thread'i yöneten sınıf.

    Constructor parametre olarak repository ve settings alır → test'te fake
    repo + sahte fiyat fonksiyonu inject edilebilir.
    """

    def __init__(
        self,
        settings: Settings,
        position_repo: PositionRepositoryPort,
        # Test edilebilirlik için: fiyat çekiciyi inject edilebilir kıl.
        price_fetcher=fetch_batch_prices,
        notifier=send_telegram_message,
        # Emir durum sorgusu (SPOT kapanış algılama) — test'te fake ile değiştirilir.
        order_query=query_order,
        # FUTURES kapanış algılama: sembolün pozisyon miktarını döndürür.
        # None ise spot davranışı (order-bazlı). Futures'ta app_factory enjekte eder.
        # İmza: position_amt_fn(settings, symbol) -> float | None  (None=sorgu hatası).
        position_amt_fn=None,
        # KORUMA NÖBETÇİSİ: açık pozisyonun eksik TP/SL emirlerini kuran fonksiyon.
        # None ise özellik KAPALI (mevcut davranış aynen korunur — spot/dry-run).
        # İmza: ensure_protection_fn(row, need_tp, need_sl) -> dict | None.
        ensure_protection_fn=None,
    ) -> None:
        self._settings = settings
        self._repo = position_repo
        self._price_fetcher = price_fetcher
        self._notifier = notifier
        self._order_query = order_query
        self._position_amt_fn = position_amt_fn
        self._ensure_protection_fn = ensure_protection_fn
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    # ─────────────────────────────────────────────────────────────────────────
    # Yaşam döngüsü
    # ─────────────────────────────────────────────────────────────────────────
    def start(self) -> None:
        """Thread'i başlat — idempotent (iki kez çağrılırsa ikinci atlar)."""
        if self._thread is not None and self._thread.is_alive():
            logger.debug("PositionTracker zaten çalışıyor.")
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="position-tracker",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            "PositionTracker başladı: her %s sn (POSITION_TRACKER_INTERVAL_SECONDS).",
            self._settings.position_tracker_interval_seconds,
        )

    def stop(self) -> None:
        """Thread'e durma sinyali ver (test için)."""
        self._stop_event.set()

    # ─────────────────────────────────────────────────────────────────────────
    # Ana döngü
    # ─────────────────────────────────────────────────────────────────────────
    def _run(self) -> None:
        interval = max(1, int(self._settings.position_tracker_interval_seconds))
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception:  # noqa: BLE001 — bot çökmesin
                logger.exception("PositionTracker tick hatası")
            # Stop event ile uyanmayı destekle (test için): wait(interval)
            self._stop_event.wait(interval)

    def _tick(self) -> None:
        """
        Bir döngü adımı:
            1) Açık pozisyonları al
            2) Sembolleri batch fiyat çek
            3) Her pozisyon için state machine + cooldown + uyarı
        """
        rows = self._repo.list_open()
        if not rows:
            return

        symbols = {row.symbol_binance for row in rows if row.symbol_binance}
        # Fiyat alınamasa bile devam ET — futures KAPANIŞ algılaması pozisyon
        # sorgusuyla çalışır (fiyat gerekmez). Fiyat sadece yaklaşma uyarıları için.
        # Eskiden 'if not prices: return' tüm tick'i atlıyordu → kapanış bildirimi
        # hiç gitmiyordu (price_poller hatasında). Artık prices boşsa da işliyoruz.
        try:
            prices = self._price_fetcher(self._settings.binance_base_url, symbols)
        except Exception:  # noqa: BLE001 — fiyat hatası kapanış algılamayı engellemesin
            prices = {}

        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()

        for row in rows:
            self._process_row(row, prices or {}, now_dt, now_iso)

    def _process_row(
        self,
        row: OpenPositionRow,
        prices: dict[str, float],
        now_dt: datetime,
        now_iso: str,
    ) -> None:
        """
        Tek bir pozisyon için: önce KAPANIŞ kontrolü, sonra (hâlâ açıksa) uyarılar.
        """
        # Anlık fiyat — kapanış sebebi (futures) ve uyarılar için.
        now_price = prices.get(row.symbol_binance)

        # ── 0) KAPANIŞ ALGILAMA ───────────────────────────────────────────
        # Spot: TP/SL order FILLED mi. Futures: pozisyon miktarı 0 mı (sebep
        # anlık fiyattan çıkarılır). Kapandıysa kaydet + Telegram bildir.
        closure = self._detect_closure(row, now_price)
        if closure is not None:
            reason, fill_price = closure
            self._handle_closure(row, reason, fill_price, now_dt, now_iso)
            return  # Kapandı → uyarıya gerek yok.

        # ── KORUMA NÖBETÇİSİ ──────────────────────────────────────────────
        # Pozisyon hâlâ açık → eksik TP/SL emri varsa kurmayı dene. Fiyattan
        # bağımsız çalışır (koruma kurmak için anlık fiyat gerekmez), bu yüzden
        # aşağıdaki 'fiyat yoksa dön' kontrolünden ÖNCE çağrılır.
        self._ensure_protection_guard(row, now_iso)

        if now_price is None or now_price <= 0:
            # Fiyat yoksa uyarı üretemeyiz (kapanışı yukarıda zaten kontrol ettik).
            return

        # TrackedPosition'a dönüştür (state machine domain'ini izole tut).
        try:
            side = Side(row.side)
        except ValueError:
            # Veri bozuk — atla.
            return
        if row.entry_price is None:
            # entry yoksa anlamlı uyarı veremeyiz.
            return

        pos = TrackedPosition(
            id=row.id,
            symbol=row.symbol_binance,
            side=side,
            entry_price=row.entry_price,
            stop_price=row.stop_price,
            tp_price=row.tp_price,
        )

        kind = evaluate(
            pos,
            now_price,
            approach_threshold_pct=self._settings.approach_threshold_pct,
        )

        # ── SL bölgesi takibi (stagnant için) ─────────────────────────────
        # Fiyat SL'ye yakın bölgede mi? Giriş/çıkışı işaretleyip bölgede ne
        # kadar kaldığımızı ölçeriz.
        in_sl_zone = kind == "approaching_sl"
        self._track_sl_zone(row, in_sl_zone, now_dt, now_iso)

        if in_sl_zone:
            minutes = self._minutes_in_sl_zone(row, now_dt)
            if (
                minutes is not None
                and minutes >= self._settings.stagnant_near_sl_minutes
            ):
                # 'Uzun süredir stop bölgesinde' uyarısı — kendi cooldown'u ile.
                self._emit_alert(
                    pos, "stagnant_near_sl", now_price, now_dt, now_iso,
                    minutes_in_zone=minutes,
                )

        if kind is None:
            return  # Yaklaşma uyarısı yok.

        # ── Yaklaşma uyarısı (approaching_tp / approaching_sl) ─────────────
        self._emit_alert(pos, kind, now_price, now_dt, now_iso)

    # ─────────────────────────────────────────────────────────────────────────
    # Koruma nöbetçisi — açık pozisyonun eksik TP/SL emirlerini kur
    # ─────────────────────────────────────────────────────────────────────────
    def _ensure_protection_guard(self, row: OpenPositionRow, now_iso: str) -> None:
        """
        Açık pozisyonun eksik koruma emirlerini (TP/SL) kurmayı dene.

        NEDEN: XRP gibi oynak coinlerde açılış anında fiyat spike yapıp TP'yi
        'immediately trigger' ile reddettiriyor → pozisyon SL'li ama TP'siz kalıyor.
        Tracker her tick'te fiyat normale dönünce eksik korumayı kurar.

        Eksik bacak tespiti: ilgili emir id'si None VE hedef fiyat tanımlı.
        Kurulan emir id'si (veya 'zaten var' için -1 sentinel) DB'ye yazılır KI
        bir daha denenmesin. ensure_protection_fn None ise özellik kapalıdır.
        Hiçbir koşulda tracker'ı çökertmez (try/except ile sarılı).
        """
        if self._ensure_protection_fn is None:
            return  # Özellik kapalı (spot/dry-run) → mevcut davranış.

        # Hangi bacak eksik? (emir id'si yok + hedef fiyat var)
        need_tp = (row.tp_order_id is None) and bool(row.tp_price)
        need_sl = (row.sl_order_id is None) and bool(row.stop_price)
        if not need_tp and not need_sl:
            return  # Koruma tam → yapılacak bir şey yok.

        try:
            res = self._ensure_protection_fn(row, need_tp, need_sl)
        except Exception:  # noqa: BLE001 — koruma çağrısı tracker'ı öldürmesin
            logger.exception("Koruma nöbetçisi çağrı hatası position=%s", row.id)
            return
        if not res:
            return  # fn None/boş döndü → bu turu atla.

        # DB'ye yazılacak değerleri hesapla. done=True ama id None ise (zaten var,
        # -4130) tekrar denenmesin diye -1 sentinel yazarız ('zaten korumalı, id
        # bilinmiyor'). done=False ise dokunma → sonraki tick yeniden dener.
        tp_update: int | None = None
        if need_tp and res.get("tp_done"):
            tp_id = res.get("tp_id")
            tp_update = tp_id if tp_id is not None else -1
        sl_update: int | None = None
        if need_sl and res.get("sl_done"):
            sl_id = res.get("sl_id")
            sl_update = sl_id if sl_id is not None else -1

        if tp_update is None and sl_update is None:
            return  # Yeni kurulan bacak yok → DB'ye dokunma.

        try:
            self._repo.update_protection_ids(
                row.id, tp_order_id=tp_update, sl_order_id=sl_update
            )
        except Exception:  # noqa: BLE001
            logger.exception("Koruma id güncelleme hatası position=%s", row.id)

    # ─────────────────────────────────────────────────────────────────────────
    # Uyarı gönderimi (cooldown + Telegram + event) — tek yerde toplandı
    # ─────────────────────────────────────────────────────────────────────────
    def _emit_alert(
        self,
        pos: TrackedPosition,
        kind: str,
        now_price: float,
        now_dt: datetime,
        now_iso: str,
        *,
        minutes_in_zone: int | None = None,
    ) -> None:
        """Cooldown geçtiyse uyarıyı Telegram'a gönder + event olarak yaz."""
        last = self._repo.last_event_at(pos.id, kind)
        if _is_cooldown_active(last, self._settings.alert_cooldown_minutes, now_dt):
            return

        msg = _format_alert_message(pos, kind, now_price, minutes_in_zone=minutes_in_zone)

        sent = False
        if self._settings.telegram_bot_token and self._settings.telegram_chat_id:
            sent = self._notifier(
                bot_token=self._settings.telegram_bot_token,
                chat_id=self._settings.telegram_chat_id,
                text=msg,
            )
        else:
            # Telegram yapılandırılmamışsa sadece log'a yaz.
            logger.info("Pozisyon uyarısı (Telegram kapalı): %s", msg)

        try:
            self._repo.add_event(
                pos.id,
                at_iso=now_iso,
                kind=kind,
                detail={
                    "now_price": now_price,
                    "stop_price": pos.stop_price,
                    "tp_price": pos.tp_price,
                    "minutes_in_zone": minutes_in_zone,
                    "message": msg,
                },
                sent_to_telegram=sent,
            )
        except Exception:  # noqa: BLE001
            logger.exception("Event yazımı başarısız position=%s kind=%s", pos.id, kind)

    # ─────────────────────────────────────────────────────────────────────────
    # SL bölgesi giriş/çıkış takibi (stagnant_near_sl için süre ölçümü)
    # ─────────────────────────────────────────────────────────────────────────
    def _track_sl_zone(
        self,
        row: OpenPositionRow,
        in_zone: bool,
        now_dt: datetime,
        now_iso: str,
    ) -> None:
        """
        SL bölgesine giriş/çıkışı işaretle (Telegram'a GİTMEZ — iç sayaç).

        - Bölgeye yeni girdiyse: 'sl_zone_enter' event'i yaz (giriş zamanı).
        - Bölgeden çıktıysa: 'sl_zone_exit' event'i yaz (sayaç sıfırlanır).
        Böylece bölgede ne kadar süredir bekliyor sorusunu cevaplayabiliriz.
        """
        enter = self._repo.last_event_at(row.id, "sl_zone_enter")
        exit_ = self._repo.last_event_at(row.id, "sl_zone_exit")
        active = self._zone_active(enter, exit_)

        if in_zone and not active:
            self._repo.add_event(
                row.id, at_iso=now_iso, kind="sl_zone_enter",
                detail={"entered": True}, sent_to_telegram=False,
            )
        elif (not in_zone) and active:
            self._repo.add_event(
                row.id, at_iso=now_iso, kind="sl_zone_exit",
                detail=None, sent_to_telegram=False,
            )

    @staticmethod
    def _zone_active(enter_iso: str | None, exit_iso: str | None) -> bool:
        """Son giriş, son çıkıştan sonra mı? (yani şu an bölge içinde mi)."""
        if not enter_iso:
            return False
        if not exit_iso:
            return True
        e = _parse_iso(enter_iso)
        x = _parse_iso(exit_iso)
        if e is None:
            return False
        if x is None:
            return True
        return e > x

    def _minutes_in_sl_zone(
        self, row: OpenPositionRow, now_dt: datetime
    ) -> int | None:
        """Aktif SL bölgesi girişinden bu yana geçen dakika; bölge yoksa None."""
        enter = self._repo.last_event_at(row.id, "sl_zone_enter")
        exit_ = self._repo.last_event_at(row.id, "sl_zone_exit")
        if not self._zone_active(enter, exit_):
            return None
        e = _parse_iso(enter)
        if e is None:
            return None
        return int((now_dt - e).total_seconds() // 60)

    # ─────────────────────────────────────────────────────────────────────────
    # Kapanış algılama (TP/SL order durumu)
    # ─────────────────────────────────────────────────────────────────────────
    def _detect_closure(
        self, row: OpenPositionRow, now_price: float | None = None
    ) -> tuple[str, float | None] | None:
        """
        Pozisyon kapandı mı? (reason, fill_price) döndür; açıksa None.

        İki yöntem:
          - FUTURES (position_amt_fn verilmiş): pozisyon miktarı 0 ise kapanmış.
            Kapanış sebebi (TP/SL) anlık fiyatın hangi seviyeye yakın olduğundan çıkarılır.
            (Algo emirler eski order endpoint'inde görünmediği için pozisyon-bazlı şart.)
          - SPOT (varsayılan): TP/SL order'ları FILLED mi diye sorgula.
        Dry-run / anahtar yoksa None.
        """
        # Anahtar yoksa (dry-run) sorgu yapılamaz.
        if not (self._settings.binance_api_key and self._settings.binance_api_secret):
            return None

        # ── FUTURES: pozisyon-bazlı kapanış ───────────────────────────────
        if self._position_amt_fn is not None:
            return self._detect_closure_futures(row, now_price)

        # ── SPOT: order-bazlı kapanış ─────────────────────────────────────
        legs: list[tuple[str, int]] = []
        if row.tp_order_id:
            legs.append(("TP", row.tp_order_id))
        if row.sl_order_id:
            legs.append(("SL", row.sl_order_id))
        if not legs:
            return None  # Korumasız pozisyon — order'dan kapanış anlaşılamaz.

        for reason, oid in legs:
            try:
                data = self._order_query(self._settings, row.symbol_binance, oid)
            except Exception:  # noqa: BLE001 — sorgu hatası tracker'ı öldürmesin
                logger.exception(
                    "Order sorgu hatası position=%s orderId=%s", row.id, oid
                )
                data = None
            if not data:
                continue
            status = str(data.get("status", "")).upper()
            if status == "FILLED":
                return reason, self._fill_price(data)
        return None

    def _detect_closure_futures(
        self, row: OpenPositionRow, now_price: float | None
    ) -> tuple[str, float | None] | None:
        """
        Futures: pozisyon miktarı 0 ise kapanmış. Sebep, anlık fiyatın TP'ye mi
        SL'ye mi yakın olduğundan çıkarılır.
        """
        try:
            amt = self._position_amt_fn(self._settings, row.symbol_binance)
        except Exception:  # noqa: BLE001
            logger.exception("Futures pozisyon sorgu hatası position=%s", row.id)
            return None

        if amt is None:
            return None  # Sorgu hatası → bu turu atla, sonra dene.
        if abs(amt) > 1e-12:
            return None  # Pozisyon hâlâ açık.

        # Pozisyon kapanmış. Sebep: anlık fiyat hangi seviyeye daha yakın?
        reason = self._closure_reason(row, now_price)
        return reason, now_price

    @staticmethod
    def _closure_reason(row: OpenPositionRow, now_price: float | None) -> str:
        """
        Kapanış sebebini belirle: KÂR/ZARAR yönüne göre (fiyat-yakınlığına değil).

        Eski mantık "fiyat TP'ye mi SL'ye mi yakın" tahmin ediyordu ve slippage'li
        girişlerde YANLIŞ sonuç veriyordu (ör. zararla kapandı ama 'TP' dedi).
        Doğrusu: kapanış fiyatı giriş fiyatına göre kâr yönündeyse TP, zarar
        yönündeyse SL.
            - LONG : kapanış ≥ giriş → TP (kâr), değilse SL (zarar)
            - SHORT: kapanış ≤ giriş → TP (kâr), değilse SL (zarar)
        Giriş veya fiyat yoksa fiyat-yakınlığına düş; o da yoksa MANUAL.
        """
        entry = row.entry_price
        if now_price is not None and entry is not None and entry > 0:
            is_long = row.side == "LONG"
            if is_long:
                return "TP" if now_price >= entry else "SL"
            return "TP" if now_price <= entry else "SL"

        # Giriş/fiyat yoksa eski yöntem: hangi seviyeye yakınsa.
        tp = row.tp_price
        sl = row.stop_price
        if now_price is None or (tp is None and sl is None):
            return "MANUAL"
        if tp is None:
            return "SL"
        if sl is None:
            return "TP"
        return "TP" if abs(now_price - tp) <= abs(now_price - sl) else "SL"

    @staticmethod
    def _fill_price(data: dict) -> float | None:
        """
        Order yanıtından ortalama dolum fiyatı.
        Spot:    cummulativeQuoteQty / executedQty.
        Futures: avgPrice (doğrudan).
        Son çare: price alanı.
        """
        # Spot: ortalama = toplam quote / dolan miktar.
        try:
            eq = float(data.get("executedQty") or 0.0)
            cq = float(data.get("cummulativeQuoteQty") or 0.0)
            if eq > 0 and cq > 0:
                return cq / eq
        except (TypeError, ValueError):
            pass
        # Futures: avgPrice doğrudan ortalama dolum fiyatı.
        try:
            ap = float(data.get("avgPrice") or 0.0)
            if ap > 0:
                return ap
        except (TypeError, ValueError):
            pass
        # Son çare: limit fiyatı.
        try:
            p = float(data.get("price") or 0.0)
            if p > 0:
                return p
        except (TypeError, ValueError):
            pass
        return None

    def _handle_closure(
        self,
        row: OpenPositionRow,
        reason: str,
        fill_price: float | None,
        now_dt: datetime,
        now_iso: str,
    ) -> None:
        """Pozisyonu kapat (PnL hesapla), DB'ye yaz, Telegram'a bildir."""
        pnl_quote, pnl_r = self._compute_pnl(row, fill_price, reason)
        try:
            self._repo.close(
                row.id,
                closed_at_iso=now_iso,
                close_price=fill_price,
                close_reason=reason,
                pnl_quote=pnl_quote,
                pnl_r=pnl_r,
            )
        except Exception:  # noqa: BLE001
            logger.exception("Pozisyon kapatma yazımı başarısız position=%s", row.id)
            return

        msg = _format_close_message(
            symbol=row.symbol_binance,
            side=row.side,
            reason=reason,
            close_price=fill_price,
            pnl_quote=pnl_quote,
            pnl_r=pnl_r,
        )
        if self._settings.telegram_bot_token and self._settings.telegram_chat_id:
            self._notifier(
                bot_token=self._settings.telegram_bot_token,
                chat_id=self._settings.telegram_chat_id,
                text=msg,
            )
        else:
            logger.info("Pozisyon kapandı (Telegram kapalı): %s", msg)

    @staticmethod
    def _compute_pnl(
        row: OpenPositionRow, close_price: float | None, reason: str
    ) -> tuple[float | None, float | None]:
        """
        Kâr/zarar hesabı:
            pnl_quote = yön × (kapanış - giriş) × miktar   (quote birimi, ör. USDT)
            pnl_r     = yön × (kapanış - giriş) / |giriş - stop|   (R cinsinden)
        Eksik veri varsa ilgili değer None döner.
        """
        entry = row.entry_price
        stop = row.stop_price
        qty = row.executed_qty
        if close_price is None or entry is None:
            return None, None

        is_long = row.side == "LONG"
        diff = (close_price - entry) if is_long else (entry - close_price)

        pnl_quote = diff * qty if qty else None

        pnl_r: float | None = None
        if stop is not None:
            risk = (entry - stop) if is_long else (stop - entry)
            if risk and abs(risk) > 0:
                pnl_r = diff / risk
        return pnl_quote, pnl_r


def start_position_tracker(
    settings: Settings,
    position_repo: PositionRepositoryPort,
    *,
    order_query=query_order,
    position_amt_fn=None,
    price_fetcher=fetch_batch_prices,
    ensure_protection_fn=None,
) -> PositionTracker | None:
    """
    Kolay başlangıç fonksiyonu — koşullar uygunsa tracker'ı başlat ve döndür.
    interval <= 0 → tracker tamamen kapalı (None döner).

    order_query: SPOT kapanış algılaması için emir durum sorgusu (varsayılan query_order).
    position_amt_fn: FUTURES kapanış algılaması için pozisyon miktarı sorgusu.
        Verilirse tracker futures-modunda (pozisyon-bazlı) kapanış algılar.
    price_fetcher: fiyat çekme fonksiyonu (futures'ta futures endpoint'i bağlanır).
    ensure_protection_fn: KORUMA NÖBETÇİSİ — eksik TP/SL emirlerini kuran fonksiyon.
        None ise özellik kapalı (spot/dry-run); futures'ta app_factory enjekte eder.
    """
    if settings.position_tracker_interval_seconds <= 0:
        logger.info("PositionTracker kapalı (POSITION_TRACKER_INTERVAL_SECONDS=0).")
        return None
    tracker = PositionTracker(
        settings, position_repo,
        price_fetcher=price_fetcher,
        order_query=order_query,
        position_amt_fn=position_amt_fn,
        ensure_protection_fn=ensure_protection_fn,
    )
    tracker.start()
    return tracker
