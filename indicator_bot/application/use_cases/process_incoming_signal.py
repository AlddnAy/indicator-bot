"""
Gelen webhook sinyalini işleyen ana use case.

    Akış:
    1) Ham JSON → domain Signal (parse_signal_from_webhook_dict)
    2) Audit port ile kayıt (log / dosya)
    3) Ayar: Binance kapalıysa dry_run cevabı
    4) Ayar: Binance açıksa OrderExecutionPort ile emir
    5) İsteğe bağlı: PostSignalCommentaryPort arka planda (webhook'u beklemez)

Bu sınıf Flask bilmez; dict + HTTP status dönmesi sadece delivery ile köprü kolaylığı içindir.
İleride "presenter" ayrılırsa buradan sadece saf result nesneleri dönebilirsin.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    # Sadece tip ipucu için; çalışma zamanında infrastructure'a bağımlılık yok (katman temizliği).
    from indicator_bot.infrastructure.runtime_config import RuntimeConfig

from indicator_bot.application.ports import (
    OrderExecutionPort,
    OrderExecutionResult,
    PositionRepositoryPort,
    PostSignalCommentaryPort,
    SignalAuditPort,
    SignalRepositoryPort,
)
from indicator_bot.application.settings import Settings
from indicator_bot.domain.errors import DomainValidationError
from indicator_bot.domain.signal import Signal, parse_signal_from_webhook_dict


def _error_hint_tr(raw: str | None) -> str | None:
    """Broker ham hata metninden kısa Türkçe ipucu (UI için)."""
    if not raw:
        return None
    s = raw.lower()
    if "bakiye" in raw or "balance" in s or "insufficient" in s or "-2010" in s:
        return "Yetersiz bakiye veya kullanılabilir tutar; spot cüzdanını ve pariteyi kontrol edin."
    if "min_notional" in s or "notional" in s or "-1013" in s:
        return "Emir tutarı borsanın minimum işlem büyüklüğünün altında olabilir."
    if "lot_size" in s or "step size" in s or "precision" in s:
        return "Miktar adımı / hassasiyet filtresine uymuyor olabilir."
    if "-2015" in s or "invalid api-key" in s or "permissions" in s:
        return "API anahtarı, imza veya IP kısıtı; doğru key + spot işlem izni + IP whitelist kontrol edin."
    if "401" in s or "403" in s:
        return "Yetkilendirme veya erişim reddedildi."
    if "hesaplanan alım tutarı geçersiz" in raw:
        return "LONG risk modu: harcanacak quote tutarı sıfır veya geçersiz; serbest USDT bakiyesini ve stop/risk değerlerini kontrol edin."
    if "taban bakiye" in raw or "short için taban" in raw:
        return "SHORT spot için satılacak taban coin cüzdanında yok veya yetersiz."
    if "invalid symbol" in s or "-1121" in s:
        return "Sembol geçersiz veya borsada listelenmiyor; symbol_map ve TV sembolünü kontrol edin."
    if "quote bakiyesi okunamadı" in raw or "taban bakiye okunamadı" in raw:
        return "Spot bakiye API'si okunamadı; anahtar veya ağ hatası."
    if "fiyat alınamadı" in raw or "anlık fiyat" in raw:
        return "Public fiyat uç noktası yanıt vermedi; BINANCE_BASE_URL ve sembolü kontrol edin."
    return None


def _execution_block_for_live(result: OrderExecutionResult) -> dict[str, object]:
    """
    binance_live webhook JSON yanıtı için 'execution' bloğunu üretir.

    UI bu bloğa bakar; başlıca alanlar:
        state           — order_failed | order_ok | order_ok_tp_warn | order_ok_sl_warn | order_ok_protect_warn
        order_sent      — Binance'e gerçekten istek gitti mi?
        summary_tr      — Tek satırlık Türkçe özet.
        tp_order, sl_order  — Koruma emirlerinin id'leri (OCO veya tek SL).
        tp_error, sl_error  — Koruma emirleri başarısızsa hatalar.
        error_hint_tr   — Ham hata için kısa Türkçe ipucu.

    Önemli: ana emir başarılı, koruma (TP/SL) başarısız olabilir. Bu durumda
    state 'order_ok_*_warn' olur ve UI renkli bir uyarı gösterir.
    """
    hint = _error_hint_tr(result.error)

    # Ana emir başarısız → korumayı denemeye bile geçilmedi.
    if not result.ok:
        return {
            "state": "order_failed",
            "order_sent": False,
            "summary_tr": "Binance emri başarısız.",
            "error_raw": result.error,
            "error_hint_tr": hint,
        }

    # Ana emir başarılı; aşağıda TP/SL durumunu özetleyelim.
    parts = ["Market emri Binance tarafına iletildi."]

    # OCO veya tek SL durumlarını ayrı ayrı raporla.
    if result.tp_order is not None and result.sl_order is not None:
        parts.append(
            f"OCO kuruldu: TP order={result.tp_order}, SL order={result.sl_order}."
        )
    elif result.tp_order is not None:
        parts.append(f"Kâr al limit emri oluşturuldu (tp_order={result.tp_order}).")
    elif result.sl_order is not None:
        parts.append(f"Zarar durdur emri oluşturuldu (sl_order={result.sl_order}).")

    # Koruma emri hataları → uyarı satırları.
    if result.tp_error:
        parts.append(f"Uyarı: TP oluşturulamadı — {result.tp_error}")
    if result.sl_error and result.sl_error != result.tp_error:
        # OCO başarısızsa tp_error ile sl_error aynı olabilir; tekrarı engelle.
        parts.append(f"Uyarı: SL oluşturulamadı — {result.sl_error}")

    # State hesabı: hiçbir uyarı yoksa 'order_ok'; varsa türüne göre.
    has_tp_err = bool(result.tp_error)
    has_sl_err = bool(result.sl_error)
    if has_tp_err and has_sl_err and result.tp_error == result.sl_error:
        # OCO komple başarısız → her iki koruma da yok demektir.
        state = "order_ok_protect_warn"
    elif has_tp_err and has_sl_err:
        state = "order_ok_protect_warn"
    elif has_tp_err:
        state = "order_ok_tp_warn"
    elif has_sl_err:
        state = "order_ok_sl_warn"
    else:
        state = "order_ok"

    return {
        "state": state,
        "order_sent": True,
        "summary_tr": " ".join(parts),
        "order": result.order,
        "volume": result.volume,
        "tp_order": result.tp_order,
        "sl_order": result.sl_order,
        "error_raw": result.error,
        "tp_error_raw": result.tp_error,
        "sl_error_raw": result.sl_error,
        "error_hint_tr": hint,
    }


@dataclass
class ProcessIncomingSignalUseCase:
    """
    Dependency Injection: factory (create_app) bu alanları doldurur.

    Attributes:
        settings        : Ortam değişkenlerinden okunmuş konfigürasyon.
        audit           : Sinyal izi (logging + isteğe bağlı jsonl).
        order_executor  : Broker gerçek implementasyonu; dry-run'da use case bunu çağırmaz.
        signal_repo     : Sinyal kaydı için DB; None ise DB yazımı yapılmaz (geri uyumluluk).
        position_repo   : Pozisyon kaydı için DB; None ise pozisyon DB yazımı atlanır.
        commentary      : Doluysa sinyal işlendikten sonra arka planda anlık veri + yorum.

    Repo'lar opsiyonel — yokken eski davranış aynen sürer; varken ek olarak DB'ye yazar.
    Böylece testte sahte repo verilebilir veya kapatılabilir.
    """

    settings: Settings
    audit: SignalAuditPort
    order_executor: OrderExecutionPort
    signal_repo: SignalRepositoryPort | None = None
    position_repo: PositionRepositoryPort | None = None
    commentary: PostSignalCommentaryPort | None = None
    # Canlı ayar deposu (panelden değişen kaldıraç/risk/stop/long-short/aç-kapa).
    # None ise eski davranış aynen sürer (geri uyumluluk — testler için).
    runtime_config: "RuntimeConfig | None" = None
    # İşlem açılış/başarısızlık bildirimi (Telegram). Tek argümanlı: metin alır.
    # None ise bildirim gönderilmez. Kapanış (TP/SL) bildirimini tracker ayrı yapar.
    trade_notifier: Callable[[str], None] | None = None

    def execute(self, raw_json: Any) -> tuple[dict, int]:
        """
        Ham webhook gövdesini alır, (json_body, http_status) döner.

        Akış:
            1) Parse → DomainValidationError → 400 (reddedilen sinyal DB'ye de yazılır)
            2) Audit + signal_repo.save_received
            3) Dry-run veya canlı emir
            4) Canlı emir başarılıysa position_repo.save_opened + signal_repo.mark_order_attempt
            5) commentary opsiyonel
        """
        # ─────────────────────────────────────────────────────────────────────
        # 1) Parse
        # ─────────────────────────────────────────────────────────────────────
        received_at = datetime.now(timezone.utc).isoformat()

        # ─────────────────────────────────────────────────────────────────────
        # 0) Canlı ayarlar (panel): eksik risk parametrelerini doldur.
        # TradingView yalnızca {"islem","sembol"} gönderse bile panel varsayılanları
        # (stop%, risk%, tp_r) ile risk modunda işleme alınır. Sinyal bu alanları
        # açıkça verirse ona dokunulmaz; sabit hacim (hacim) gelirse de karışılmaz.
        # ─────────────────────────────────────────────────────────────────────
        raw_json = self._apply_runtime_defaults(raw_json)

        try:
            signal = parse_signal_from_webhook_dict(raw_json)
        except DomainValidationError as exc:
            # Geçersiz sinyali de izin verirsek DB'ye yazalım (backtest + analiz için faydalı).
            # raw_json dict değilse boş dict gönder; repo kabul etmek zorunda.
            self._save_received_safe(
                received_at=received_at,
                signal=None,
                raw_payload=raw_json if isinstance(raw_json, dict) else None,
                accepted=False,
                rejection_reason=str(exc),
                mode=None,
            )
            return {"ok": False, "error": str(exc)}, 400

        raw_keys = list(raw_json.keys()) if isinstance(raw_json, dict) else []

        # ─────────────────────────────────────────────────────────────────────
        # 1b) Canlı ayar kapıları (panel): ana şalter + long/short izni.
        # Kapalıysa sinyal reddedilir (DB'ye 'reddedildi' olarak yazılır, 200 ok:false).
        # ─────────────────────────────────────────────────────────────────────
        gate = self._runtime_gate(signal)
        if gate is not None:
            self._save_received_safe(
                received_at=received_at,
                signal=signal,
                raw_payload=raw_json if isinstance(raw_json, dict) else None,
                accepted=False,
                rejection_reason=gate,
                mode=None,
            )
            return {"ok": False, "blocked": True, "reason": gate,
                    "signal": _signal_to_public_dict(signal)}, 200

        # 2) Audit (logger + opsiyonel JSONL) — eski davranış.
        self.audit.record_received(
            received_at_iso=received_at,
            signal=signal,
            raw_payload_keys=raw_keys,
        )

        # ─────────────────────────────────────────────────────────────────────
        # DRY-RUN AKIŞI
        # ─────────────────────────────────────────────────────────────────────
        if not self.settings.enable_binance:
            mode = "dry_run"
            # Sinyali DB'ye yaz (mode=dry_run). Pozisyon kaydı yok — emir gerçekleşmedi.
            signal_id = self._save_received_safe(
                received_at=received_at,
                signal=signal,
                raw_payload=raw_json if isinstance(raw_json, dict) else None,
                accepted=True,
                rejection_reason=None,
                mode=mode,
            )
            body = {
                "ok": True,
                "mode": mode,
                "message": "Sinyal alındı; Binance canlı emir kapalı (ENABLE_BINANCE=true ile açılır)",
                "signal": _signal_to_public_dict(signal),
                "received_at": received_at,
                "execution": {
                    "state": "dry_run",
                    "order_sent": False,
                    "summary_tr": "Simülasyon: sinyal kaydedildi, borsaya emir gönderilmedi.",
                },
            }
            if signal_id is not None:
                body["signal_id"] = signal_id
            self._schedule_commentary(received_at, signal, mode, None)
            return body, 200

        # ─────────────────────────────────────────────────────────────────────
        # CANLI EMİR AKIŞI
        # ─────────────────────────────────────────────────────────────────────
        mode = "binance_live"

        # Sinyali önce DB'ye yaz (id'yi al) — emir başarısız olsa bile sinyal kaydı kalır.
        signal_id = self._save_received_safe(
            received_at=received_at,
            signal=signal,
            raw_payload=raw_json if isinstance(raw_json, dict) else None,
            accepted=True,
            rejection_reason=None,
            mode=mode,
        )

        # Broker'a emri gönder.
        result = self.order_executor.place_market_order(signal)

        # signal_repo'ya emir denemesi sonucunu işaretle.
        if self.signal_repo is not None and signal_id is not None:
            try:
                self.signal_repo.mark_order_attempt(
                    signal_id,
                    succeeded=bool(result.ok),
                    error=result.error if not result.ok else None,
                )
            except Exception:  # noqa: BLE001 — DB hatası emir akışını kesmemeli
                # Sessiz: emir akışı önemli, DB hatasını üst katmana taşımayız.
                pass

        # ── Reverse veya aynı-yön EKLEME: eski DB pozisyonunu kapat ki tracker
        # yeni (tek/birleşik) kaydı izlesin, çift OPEN kayıt olmasın.
        #   - reverse  → eski Binance'te kapandı (executor), DB'de REVERSED
        #   - ekleme   → eski Binance'te yeni emre birleşti, DB'de MERGED; aşağıda
        #                birleşmiş pozisyon güncel miktar/stop/TP ile yeniden yazılır
        _merge_close = getattr(result, "added_to_existing", False)
        if (
            result.ok
            and (getattr(result, "reversed_from", None) or _merge_close)
            and self.position_repo is not None
            and result.symbol_binance
        ):
            try:
                self.position_repo.close_open_by_symbol(
                    result.symbol_binance,
                    closed_at_iso=received_at,
                    close_reason="MERGED" if _merge_close else "REVERSED",
                )
            except Exception:  # noqa: BLE001
                pass

        # Emir başarılıysa pozisyonu DB'ye yaz.
        # skipped=True ise (aynı yönde zaten açık) yeni pozisyon AÇILMADI → kaydetme.
        position_id: int | None = None
        if (
            result.ok
            and not getattr(result, "skipped", False)
            and self.position_repo is not None
            and signal_id is not None
        ):
            position_id = self._save_position_safe(
                signal_id=signal_id,
                opened_at=received_at,
                signal=signal,
                result=result,
            )

        # Yanıt gövdesini hazırla.
        body = result.as_dict()
        body["mode"] = mode
        body["signal"] = _signal_to_public_dict(signal)
        body["received_at"] = received_at
        body["execution"] = _execution_block_for_live(result)
        if signal_id is not None:
            body["signal_id"] = signal_id
        if position_id is not None:
            body["position_id"] = position_id
        # İşlem açılış/başarısızlık bildirimi (Telegram). Kapanış bildirimini tracker yapar.
        self._notify_trade(signal, result)

        # 2xx: webhook teslimi başarılı sayılsın (ngrok/TV "Bad Gateway" göstermesin). Hata JSON'da ok: false.
        status = 200
        self._schedule_commentary(received_at, signal, mode, result.as_dict())
        return body, status

    def _notify_trade(self, signal: Signal, result: OrderExecutionResult) -> None:
        """İşlem açıldı/açılamadı bilgisini Telegram'a yolla (notifier varsa)."""
        if self.trade_notifier is None:
            return
        try:
            self.trade_notifier(_format_trade_open_message(signal, result))
        except Exception:  # noqa: BLE001 — bildirim hatası emir akışını etkilemesin
            pass

    # ─────────────────────────────────────────────────────────────────────────
    # Canlı ayar (runtime config) yardımcıları
    # ─────────────────────────────────────────────────────────────────────────
    def _apply_runtime_defaults(self, raw_json: Any) -> Any:
        """
        Sinyal minimal geldiyse ({islem, sembol}) panel varsayılanlarıyla risk
        parametrelerini doldur. Açık 'hacim' veya stop alanları varsa dokunma.
        """
        if self.runtime_config is None or not isinstance(raw_json, dict):
            return raw_json

        # Sabit hacim modu → risk modu değil; panel risk parametreleri anlamsız.
        has_volume = "hacim" in raw_json and raw_json.get("hacim") not in (None, "")
        if has_volume:
            return raw_json

        # İndikatör kendi stop'unu (stop_loss/stop_yuzde) verdiyse stop'a DOKUNMA.
        has_stop = any(
            k in raw_json and raw_json.get(k) not in (None, "")
            for k in ("stop_loss", "stop_yuzde")
        )

        cfg = self.runtime_config.get()
        merged = dict(raw_json)
        # Stop yoksa panel stop'unu ekle (varsa indikatörünki kalsın).
        if not has_stop:
            merged.setdefault("stop_yuzde", cfg["default_stop_yuzde"])
        # risk_yuzde ve tp_r HER ZAMAN panel'den gelsin (eksikse) — stop olsa bile.
        # Böylece alarm mesajından risk_yuzde silindiğinde panel %'si geçerli olur.
        merged.setdefault("risk_yuzde", cfg["default_risk_yuzde"])
        merged.setdefault("tp_r", cfg["default_tp_r"])
        return merged

    def _runtime_gate(self, signal: Signal) -> str | None:
        """
        Panel kapıları: ana şalter kapalı veya bu yön kapalıysa Türkçe red sebebi döner.
        Hepsi açıksa None (devam).
        """
        if self.runtime_config is None:
            return None
        cfg = self.runtime_config.get()
        if not cfg.get("trading_enabled", True):
            return "Bot duraklatıldı (panelden 'İşlem aktif' kapalı)."
        side = signal.side.value
        if side == "LONG" and not cfg.get("allow_long", True):
            return "LONG sinyalleri panelden kapalı."
        if side == "SHORT" and not cfg.get("allow_short", True):
            return "SHORT sinyalleri panelden kapalı."
        return None

    # ─────────────────────────────────────────────────────────────────────────
    # Yardımcılar — DB hatalarını izole etmek için
    # ─────────────────────────────────────────────────────────────────────────
    def _save_received_safe(
        self,
        *,
        received_at: str,
        signal: Signal | None,
        raw_payload: dict | None,
        accepted: bool,
        rejection_reason: str | None,
        mode: str | None,
    ) -> int | None:
        """
        signal_repo None'sa atlar; varsa save_received çağırır.
        DB hatası emir akışını öldürmemeli — bu yüzden geniş except.
        """
        if self.signal_repo is None:
            return None
        try:
            return self.signal_repo.save_received(
                received_at_iso=received_at,
                signal=signal,
                raw_payload=raw_payload,
                accepted=accepted,
                rejection_reason=rejection_reason,
                mode=mode,
            )
        except Exception:  # noqa: BLE001
            return None

    def _save_position_safe(
        self,
        *,
        signal_id: int,
        opened_at: str,
        signal: Signal,
        result: OrderExecutionResult,
    ) -> int | None:
        """position_repo varsa pozisyonu yaz; hata olursa None dön."""
        if self.position_repo is None:
            return None
        try:
            return self.position_repo.save_opened(
                signal_id=signal_id,
                opened_at_iso=opened_at,
                # symbol_binance executor'dan geliyor (Clean Arch — application konvert etmez).
                symbol_binance=result.symbol_binance or signal.symbol_tv,
                side=signal.side.value,
                timeframe=signal.timeframe,
                strategy=signal.strategy,
                entry_order_id=result.order,
                entry_price=result.entry_price,
                executed_qty=result.volume,
                stop_price=result.stop_price,
                tp_price=result.tp_price,
                tp_order_id=result.tp_order,
                sl_order_id=result.sl_order,
            )
        except Exception:  # noqa: BLE001
            return None

    def _schedule_commentary(
        self,
        received_at: str,
        signal: Signal,
        mode: str,
        execution_summary: dict | None,
    ) -> None:
        if self.commentary is None:
            return
        self.commentary.schedule_after_signal(
            received_at_iso=received_at,
            signal=signal,
            mode=mode,
            execution_summary=execution_summary,
        )


def _format_trade_open_message(signal: Signal, result: OrderExecutionResult) -> str:
    """
    İşlem açılış bildirimi (Telegram) — Türkçe, tek/çok satır.

    Başarılı:
        🟢 LONG BTCUSDT açıldı
        Giriş ~62800 | Stop 62400 | TP 63500 | Miktar 0.0001
        (koruma uyarısı varsa eklenir)
    Başarısız:
        ❌ LONG BTCUSDT açılamadı: <hata>
    """
    side = signal.side.value
    sym = result.symbol_binance or signal.symbol_tv

    if not result.ok:
        return f"❌ {side} {sym} açılamadı: {result.error or 'bilinmeyen hata'}"

    # Aynı yönde zaten açık pozisyon vardı → yeni emir açılmadı (atlandı).
    if getattr(result, "skipped", False):
        return f"ℹ️ {sym}: {result.error or 'zaten aynı yönde pozisyon açık, atlandı.'}"

    emoji = "🟢" if side == "LONG" else "🔴"
    lines = [f"{emoji} {side} {sym} açıldı"]
    # Ters sinyal → eski pozisyon kapatıldı, yeni yönde açıldı.
    if getattr(result, "reversed_from", None):
        lines[0] = f"🔄 {sym}: {result.reversed_from} kapatıldı → {side} açıldı"
    # Aynı yönde pozisyona eklendi (pyramiding) → miktar arttı, stop/TP güncellendi.
    elif getattr(result, "added_to_existing", False):
        lines[0] = f"➕ {sym}: {side} pozisyona eklendi (miktar arttı, stop/TP güncellendi)"

    detay = []
    if result.entry_price is not None:
        detay.append(f"Giriş ~{result.entry_price:g}")
    if result.stop_price is not None:
        detay.append(f"Stop {result.stop_price:g}")
    if result.tp_price is not None:
        detay.append(f"TP {result.tp_price:g}")
    if result.volume is not None:
        detay.append(f"Miktar {result.volume:g}")
    if detay:
        lines.append(" | ".join(detay))

    # Koruma emri uyarıları (OCO/SL kurulamadıysa kullanıcı bilsin — kritik!).
    if result.sl_error:
        lines.append(f"⚠️ STOP kurulamadı: {result.sl_error}")
    if result.tp_error and result.tp_error != result.sl_error:
        lines.append(f"⚠️ TP kurulamadı: {result.tp_error}")

    return "\n".join(lines)


def _signal_to_public_dict(signal: Signal) -> dict:
    """API yanıtında kullanılan sade sözlük (domain'i doğrudan sızdırmadan)."""
    out: dict = {
        "islem": signal.side.value,
        "sembol": signal.symbol_tv,
        "hacim": signal.volume,
        "risk_modu": signal.uses_risk_sizing(),
        "risk_yuzde": signal.risk_yuzde,
        "tp_r": signal.tp_r,
    }
    if signal.stop_loss is not None:
        out["stop_loss"] = signal.stop_loss
    if signal.stop_yuzde is not None:
        out["stop_yuzde"] = signal.stop_yuzde
    # İndikatörün mutlak TP hedefi (varsa) — yanıtta görünsün ki doğru aldığımız belli olsun.
    if signal.take_profit is not None:
        out["take_profit"] = signal.take_profit
    # Faz B — sinyal kaynağı metadata.
    if signal.timeframe is not None:
        out["timeframe"] = signal.timeframe
    if signal.strategy is not None:
        out["strategy"] = signal.strategy
    return out
