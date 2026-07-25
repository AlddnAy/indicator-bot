"""
Port'lar (Secondary / Driven ports — Clean Architecture'da "gateway" arayüzleri).

Use case'ler somut sınıflara değil, bu Protocol'lere bağlanır.
Gerçek implementasyonlar infrastructure/ altındadır.

Neyi nereye yazacaksın:
    - Yeni bir dış sistem (Telegram bildirimi, veritabanı vb.) eklemek için:
      1) Burada yeni bir Protocol tanımla (ör. NotificationPort).
      2) Use case constructor'ına enjekte et.
      3) infrastructure/ altında somut sınıf yaz.
      4) delivery/http/app_factory.py'de (composition root) bağla.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from indicator_bot.domain.signal import Signal


# ─────────────────────────────────────────────────────────────────────────────
# Sinyal sonrası yorum portu (LLM + ticker + Telegram — webhook'u beklemez)
# ─────────────────────────────────────────────────────────────────────────────
class PostSignalCommentaryPort(Protocol):
    """
    Sinyal işlendikten sonra HTTP cevabı dönmeden önce anında geri döner;
    ağır işi (ticker çekme + LLM çağrısı + Telegram) arka planda yapar.
    Bu sayede webhook gecikmesi ve emir akışı etkilenmez.

    execution_summary: OrderExecutionResult.as_dict() ile aynı yapı (ok, error, ...);
    dry-run modunda None gelir.
    """

    def schedule_after_signal(
        self,
        *,
        received_at_iso: str,
        signal: Signal,
        mode: str,
        execution_summary: dict | None,
    ) -> None:
        ...


# ─────────────────────────────────────────────────────────────────────────────
# Sinyal denetim (audit) portu — gelen sinyalin izini düşürmek için
# ─────────────────────────────────────────────────────────────────────────────
class SignalAuditPort(Protocol):
    """
    Gelen sinyalin izini düşürmek (log dosyası, DB, vs.).

    Use case: sinyal doğrulandıktan hemen sonra (emir gönderilmeden) çağrılır;
    Binance açık olsun olmasın çağrılır → dry-run'da bile iz tutulur.
    """

    def record_received(
        self,
        *,
        received_at_iso: str,
        signal: Signal,
        raw_payload_keys: list[str],
    ) -> None:
        """received_at_iso: UTC ISO-8601 formatında zaman damgası."""
        ...


# ─────────────────────────────────────────────────────────────────────────────
# Emir gönderim portu — broker'a piyasa emri açar
# ─────────────────────────────────────────────────────────────────────────────
class OrderExecutionPort(Protocol):
    """
    Broker üzerinden piyasa emri göndermek.

    Dry-run modunda use case bu portu hiç çağırmayabilir; veya bir NoOp
    implementasyonu (StubOrderExecutor) kullanılabilir. Şu anki tasarımda
    use case dallanmasıyla atlanıyor (settings.enable_binance==False).
    """

    def place_market_order(self, signal: Signal) -> "OrderExecutionResult":
        ...


# ─────────────────────────────────────────────────────────────────────────────
# Broker bağlantı sağlık kontrolü portu (/health için)
# ─────────────────────────────────────────────────────────────────────────────
class BrokerProbePort(Protocol):
    """
    Broker bağlantısının ve zorunlu kimlik bilgilerinin hazır olup olmadığını kontrol eder.
    """

    def probe(self) -> tuple[bool, str]:
        """
        Returns:
            (True, "ok") veya (False, insanın okuyacağı kısa hata metni).
        """
        ...


# ─────────────────────────────────────────────────────────────────────────────
# Emir sonucu DTO — broker katmanından use case'e geri dönen ham veri
# ─────────────────────────────────────────────────────────────────────────────
class OrderExecutionResult:
    """
    Emir sonucu — domain değil application DTO; broker detayını taşır.

    Alanlar:
        ok              : Ana piyasa emri başarılı mı?
        error           : Başarısızsa kısa hata metni (broker mesajı dahil).
        order           : Ana piyasa emrinin orderId'si.
        volume          : Gerçekten dolan miktar (executedQty).
        price           : Ortalama dolum tutarı (cummulativeQuoteQty); quote cinsinden.
        tp_order        : TP (kâr al) emrinin id'si — OCO ise OCO limit-maker leg'i.
        tp_error        : TP emri açılamadıysa hatası (ana emir yine de başarılı sayılır).
        sl_order        : SL (zarar durdur) emrinin id'si — OCO ise stop-loss-limit leg'i.
                          OCO kullanılıyorsa tp_order ve sl_order beraber döner.
        sl_error        : SL emri açılamadıysa hatası.
        symbol_binance  : Borsada kullanılan tam sembol (ör. BTCUSDT). Use case bunu
                          pozisyon kaydına yazar; aksi halde TV sembolünden çevirme
                          işini application katmanına taşımak gerekirdi (Clean Arch ihlali).
        entry_price     : Ortalama dolum fiyatı (price / volume). Hesaplaması executor'da yapılır.
        stop_price      : Pozisyona kurulan stop fiyatı (varsa).
        tp_price        : Pozisyona kurulan TP fiyatı (varsa).
    """

    def __init__(
        self,
        *,
        ok: bool,
        error: str | None = None,
        order: int | None = None,
        volume: float | None = None,
        price: float | None = None,
        tp_order: int | None = None,
        tp_error: str | None = None,
        sl_order: int | None = None,
        sl_error: str | None = None,
        symbol_binance: str | None = None,
        entry_price: float | None = None,
        stop_price: float | None = None,
        tp_price: float | None = None,
        skipped: bool = False,
        reversed_from: str | None = None,
        added_to_existing: bool = False,
        pending: bool = False,
        entry_mode: str | None = None,
        planned_r: float | None = None,
        limit_expires_at: str | None = None,
    ) -> None:
        self.ok = ok
        self.error = error
        self.order = order
        self.volume = volume
        self.price = price
        self.tp_order = tp_order
        self.tp_error = tp_error
        self.sl_order = sl_order
        self.sl_error = sl_error
        self.symbol_binance = symbol_binance
        self.entry_price = entry_price
        self.stop_price = stop_price
        self.tp_price = tp_price
        # skipped: aynı yönde zaten açık pozisyon var → yeni emir AÇILMADI (atlandı).
        #   ok=True ama order yok; use case pozisyon kaydetmez, "zaten açık" bildirir.
        self.skipped = skipped
        # reversed_from: ters sinyal geldi, eski pozisyon kapatıldı + yeni açıldı.
        #   Değer eski yön ("LONG"/"SHORT"); use case eski DB pozisyonunu kapatır.
        self.reversed_from = reversed_from
        # added_to_existing: aynı yönde açık pozisyon vardı, üstüne EKLENDİ (pyramiding).
        #   Miktar arttı, stop/TP yeni sinyalle güncellendi. Bildirim farklı ("➕ eklendi").
        self.added_to_existing = added_to_existing
        # pending: LIMIT emir borsada bekliyor; TP/SL henüz kurulmadı (Faz 31).
        self.pending = pending
        # entry_mode: "market" | "limit" — giriş tipi (panel/rapor için).
        self.entry_mode = entry_mode
        # planned_r: hedef R (TP mesafesi / 1R stop mesafesi).
        self.planned_r = planned_r
        # limit_expires_at: GTD limit emrin UTC bitiş zamanı (ISO-8601).
        self.limit_expires_at = limit_expires_at

    def as_dict(self) -> dict:
        """JSON yanıtına merge etmek için sözlüğe çevirir.
        None olan alanlar dahil edilmez — UI temiz kalsın."""
        d: dict = {"ok": self.ok}
        if self.error is not None:
            d["error"] = self.error
        if self.order is not None:
            d["order"] = self.order
        if self.volume is not None:
            d["volume"] = self.volume
        if self.price is not None:
            d["price"] = self.price
        if self.tp_order is not None:
            d["tp_order"] = self.tp_order
        if self.tp_error is not None:
            d["tp_error"] = self.tp_error
        if self.sl_order is not None:
            d["sl_order"] = self.sl_order
        if self.sl_error is not None:
            d["sl_error"] = self.sl_error
        return d


# ─────────────────────────────────────────────────────────────────────────────
# Kalıcı depolama portları (Faz A — SQLite)
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class OpenPositionRow:
    """
    Açık pozisyonun anlık görüntüsü — repository'den use case'e veri taşıyıcı.

    Faz C (pozisyon tracker) bu nesneyi okur ve fiyat polling sonucu uyarı üretir.
    """
    id: int
    symbol_binance: str
    side: str                       # LONG / SHORT
    timeframe: str | None
    strategy: str | None
    entry_price: float | None
    executed_qty: float | None
    stop_price: float | None
    tp_price: float | None
    tp_order_id: int | None
    sl_order_id: int | None
    opened_at: str                  # ISO-8601 UTC
    broker: str = "binance"
    status: str = "OPEN"
    planned_r: float | None = None
    limit_expires_at: str | None = None
    entry_order_id: int | None = None


class SignalRepositoryPort(Protocol):
    """
    Sinyal kayıtlarının kalıcı depolama portu.

    Use case:
        1) save_received(...) → her gelen sinyal (parse OK veya değil) için id döner
        2) mark_order_attempt(...) → bot emir denedikten sonra durumu günceller
    """

    def save_received(
        self,
        *,
        received_at_iso: str,
        signal: Signal | None,          # parse başarısızsa None
        raw_payload: dict | None,
        accepted: bool,
        rejection_reason: str | None,
        mode: str | None,
        broker: str = "binance",
    ) -> int:
        """Yeni sinyal kaydı; INSERT sonrası id döner."""
        ...

    def mark_order_attempt(
        self,
        signal_id: int,
        *,
        succeeded: bool,
        error: str | None,
    ) -> None:
        """Sinyale ait emir denemesi sonucunu işle."""
        ...


class PositionRepositoryPort(Protocol):
    """
    Pozisyon yaşam döngüsü için kalıcı depolama portu.
    """

    def save_opened(
        self,
        *,
        signal_id: int,
        opened_at_iso: str,
        symbol_binance: str,
        side: str,
        timeframe: str | None,
        strategy: str | None,
        entry_order_id: int | None,
        entry_price: float | None,
        executed_qty: float | None,
        stop_price: float | None,
        tp_price: float | None,
        tp_order_id: int | None,
        sl_order_id: int | None,
        broker: str = "binance",
        status: str = "OPEN",
        planned_r: float | None = None,
        limit_expires_at: str | None = None,
    ) -> int:
        """Yeni açılan pozisyon; id döner."""
        ...

    def list_open(self) -> list[OpenPositionRow]:
        """Status='OPEN' tüm pozisyonlar — tracker thread'i bunu periyodik okur."""
        ...

    def list_pending(self) -> list[OpenPositionRow]:
        """Status='PENDING' limit emir bekleyen pozisyonlar (Faz 31)."""
        ...

    def count_active_by_broker(self, broker: str) -> int:
        """OPEN + PENDING pozisyon sayısı (fon max-2 kontrolü için)."""
        ...

    def activate_pending(
        self,
        position_id: int,
        *,
        entry_price: float,
        executed_qty: float,
        tp_order_id: int | None = None,
        sl_order_id: int | None = None,
    ) -> None:
        """PENDING → OPEN; limit dolum sonrası tracker çağırır."""
        ...

    def get_active_by_id(self, position_id: int) -> OpenPositionRow | None:
        """OPEN veya PENDING pozisyon; yoksa None (panel manuel kapatma)."""
        ...

    def close_open_by_symbol(
        self,
        symbol_binance: str,
        *,
        closed_at_iso: str,
        close_reason: str,
        broker: str | None = None,
    ) -> int:
        """
        Sembolün açık/pending pozisyonlarını kapat (reverse için).

        broker verilirse yalnızca o broker'ın satırları kapanır (Faz 32 —
        Binance reverse fon kaydını silmesin).
        """
        ...

    def close(
        self,
        position_id: int,
        *,
        closed_at_iso: str,
        close_price: float | None,
        close_reason: str,
        pnl_quote: float | None,
        pnl_r: float | None,
    ) -> None:
        """Pozisyonu kapat — TP/SL/manuel."""
        ...

    def add_event(
        self,
        position_id: int,
        *,
        at_iso: str,
        kind: str,
        detail: dict[str, Any] | None,
        sent_to_telegram: bool = False,
    ) -> int:
        """Pozisyona bağlı yeni olay (uyarı, durum değişimi vb.) ekle."""
        ...

    def last_event_at(
        self,
        position_id: int,
        kind: str,
    ) -> str | None:
        """
        Belirli bir kind'in son ne zaman atıldığını döndürür — cooldown kontrolü için.
        Hiç yoksa None.
        """
        ...
