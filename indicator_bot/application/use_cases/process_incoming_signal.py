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
from indicator_bot.domain.broker import BROKER_BINANCE, BROKER_FUND
from indicator_bot.domain.errors import DomainValidationError
from indicator_bot.domain.signal import Signal, TradeSide, parse_signal_from_webhook_dict
from indicator_bot.domain.signal_coherence import (
    CoherenceMode,
    resolve_signal_coherence,
    side_hint_from_payload,
)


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
    if getattr(result, "pending", False):
        parts = [f"Limit emir bekliyor (giriş ~{result.entry_price:g})."]
    else:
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
    # Fon broker executor (Breakout stub / ileride gerçek API).
    fund_executor: OrderExecutionPort | None = None
    # Günlük risk sayacı (fon kuralları + ileride binance).
    daily_risk: Any | None = None
    # Canlı ayar deposu (panelden değişen kaldıraç/risk/stop/long-short/aç-kapa).
    # None ise eski davranış aynen sürer (geri uyumluluk — testler için).
    runtime_config: "RuntimeConfig | None" = None
    # İşlem açılış/başarısızlık bildirimi (Telegram). Tek argümanlı: metin alır.
    # None ise bildirim gönderilmez. Kapanış (TP/SL) bildirimini tracker ayrı yapar.
    trade_notifier: Callable[[str], None] | None = None

    def execute(
        self,
        raw_json: Any,
        *,
        alert_side_hint: TradeSide | None = None,
    ) -> tuple[dict, int]:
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

        coherence_repair: dict[str, object] | None = None

        payload_side_hint = None
        if isinstance(raw_json, dict):
            payload_side_hint = side_hint_from_payload(raw_json)

        coherence = self._coherence_gate(
            signal,
            alert_side_hint=alert_side_hint,
            payload_side_hint=payload_side_hint,
        )
        signal = coherence.signal
        if coherence.blocked:
            reason = coherence.reason or "Sinyal tutarsız."
            self._save_received_safe(
                received_at=received_at,
                signal=signal,
                raw_payload=raw_json if isinstance(raw_json, dict) else None,
                accepted=False,
                rejection_reason=reason,
                mode=None,
            )
            return {
                "ok": False,
                "blocked": True,
                "coherence": True,
                "reason": reason,
                "signal": _signal_to_public_dict(signal),
            }, 200

        if coherence.repaired:
            coherence_repair = {
                "repaired": True,
                "original_side": coherence.original_side,
                "corrected_side": signal.side.value,
                "note": coherence.repair_note,
            }
            if self.trade_notifier and self.settings.telegram_bot_token:
                cfg = self.runtime_config.get() if self.runtime_config else {}
                if cfg.get("alerts_enabled", True):
                    try:
                        self.trade_notifier(
                            f"🔧 [Sinyal düzeltildi] {signal.symbol_tv} "
                            f"{coherence.original_side} → {signal.side.value}\n"
                            f"{coherence.repair_note}"
                        )
                    except Exception:  # noqa: BLE001
                        pass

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

        mesdicator_block = self._mesdicator_gate(raw_json, signal)
        if mesdicator_block is not None:
            self._save_received_safe(
                received_at=received_at,
                signal=signal,
                raw_payload=raw_json if isinstance(raw_json, dict) else None,
                accepted=False,
                rejection_reason=mesdicator_block,
                mode=None,
            )
            return {
                "ok": False,
                "blocked": True,
                "reason": mesdicator_block,
                "signal": _signal_to_public_dict(signal),
            }, 200

        if self._is_stats_only_signal(raw_json, signal):
            signal_id = self._save_received_safe(
                received_at=received_at,
                signal=signal,
                raw_payload=raw_json if isinstance(raw_json, dict) else None,
                accepted=True,
                rejection_reason=None,
                mode="stats_only",
                broker=BROKER_BINANCE,
            )
            body = {
                "ok": True,
                "mode": "stats_only",
                "message": "Sinyal kaydedildi — emir açılmadı (istatistik izleme).",
                "signal": _signal_to_public_dict(signal),
                "received_at": received_at,
                "execution": {
                    "state": "stats_only",
                    "order_sent": False,
                    "summary_tr": "Stats-only: webhook kaydı; gerçek/paper kapanış izleme sonraki adım.",
                },
            }
            if signal_id is not None:
                body["signal_id"] = signal_id
            if coherence_repair:
                body["coherence_repair"] = coherence_repair
            return body, 200

        # 2) Audit (logger + opsiyonel JSONL) — eski davranış.
        self.audit.record_received(
            received_at_iso=received_at,
            signal=signal,
            raw_payload_keys=raw_keys,
        )

        # ─────────────────────────────────────────────────────────────────────
        # ÇOKLU BROKER AKIŞI (Faz 31)
        # ─────────────────────────────────────────────────────────────────────
        broker_results: dict[str, dict] = {}
        any_live = False

        for broker_id, executor, mode in self._active_brokers():
            any_live = True
            broker_results[broker_id] = self._execute_for_broker(
                broker_id=broker_id,
                executor=executor,
                mode=mode,
                signal=signal,
                raw_json=raw_json,
                raw_keys=raw_keys,
                received_at=received_at,
            )

        if not any_live:
            # Hiçbir broker aktif değil → dry-run benzeri kayıt
            mode = "dry_run"
            signal_id = self._save_received_safe(
                received_at=received_at,
                signal=signal,
                raw_payload=raw_json if isinstance(raw_json, dict) else None,
                accepted=True,
                rejection_reason=None,
                mode=mode,
                broker=BROKER_BINANCE,
            )
            body = {
                "ok": True,
                "mode": mode,
                "message": "Sinyal alındı; tüm broker şalterleri kapalı veya Binance devre dışı.",
                "signal": _signal_to_public_dict(signal),
                "received_at": received_at,
                "brokers": broker_results,
                "execution": {
                    "state": "dry_run",
                    "order_sent": False,
                    "summary_tr": "Broker şalterleri kapalı — emir gönderilmedi.",
                },
            }
            if signal_id is not None:
                body["signal_id"] = signal_id
            if coherence_repair:
                body["coherence_repair"] = coherence_repair
            self._schedule_commentary(received_at, signal, mode, None)
            return body, 200

        body = {
            "ok": True,
            "mode": "multi_broker",
            "signal": _signal_to_public_dict(signal),
            "received_at": received_at,
            "brokers": broker_results,
        }
        if coherence_repair:
            body["coherence_repair"] = coherence_repair
        self._schedule_commentary(received_at, signal, "multi_broker", broker_results)
        return body, 200

    def _active_brokers(self) -> list[tuple[str, OrderExecutionPort, str]]:
        """
        Panel şalterlerine göre çalışacak broker listesi.

        Returns: [(broker_id, executor, mode_str), ...]
        """
        cfg = self.runtime_config.get() if self.runtime_config else {}
        out: list[tuple[str, OrderExecutionPort, str]] = []

        if cfg.get("binance_enabled", True) and self.settings.enable_binance:
            out.append((BROKER_BINANCE, self.order_executor, "binance_live"))

        if cfg.get("fund_enabled", False) and self.fund_executor is not None:
            out.append((BROKER_FUND, self.fund_executor, "fund_live"))

        return out

    def _execute_for_broker(
        self,
        *,
        broker_id: str,
        executor: OrderExecutionPort,
        mode: str,
        signal: Signal,
        raw_json: Any,
        raw_keys: list[str],
        received_at: str,
    ) -> dict:
        """Tek broker için tam emir akışı; sonuç sözlüğü döner."""
        signal_id = self._save_received_safe(
            received_at=received_at,
            signal=signal,
            raw_payload=raw_json if isinstance(raw_json, dict) else None,
            accepted=True,
            rejection_reason=None,
            mode=mode,
            broker=broker_id,
        )

        result = executor.place_market_order(signal)

        if self.signal_repo is not None and signal_id is not None:
            try:
                self.signal_repo.mark_order_attempt(
                    signal_id,
                    succeeded=bool(result.ok),
                    error=result.error if not result.ok else None,
                )
            except Exception:  # noqa: BLE001
                pass

        _merge_close = getattr(result, "added_to_existing", False)
        if (
            result.ok
            and (getattr(result, "reversed_from", None) or _merge_close)
            and self.position_repo is not None
            and result.symbol_binance
        ):
            try:
                # Yalnızca bu broker'ın DB satırlarını kapat — Binance reverse
                # fon (fund) kaydını silmesin (Faz 32 broker-scoped).
                self.position_repo.close_open_by_symbol(
                    result.symbol_binance,
                    closed_at_iso=received_at,
                    close_reason="MERGED" if _merge_close else "REVERSED",
                    broker=broker_id,
                )
            except Exception:  # noqa: BLE001
                pass

        position_id: int | None = None
        pending = getattr(result, "pending", False)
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
                broker=broker_id,
                status="PENDING" if pending else "OPEN",
            )

        block = _execution_block_for_live(result)
        self._notify_trade(signal, result, broker_id=broker_id)

        out: dict = {
            "mode": mode,
            "execution": block,
            "result": result.as_dict(),
        }
        if signal_id is not None:
            out["signal_id"] = signal_id
        if position_id is not None:
            out["position_id"] = position_id
        return out

    def _notify_trade(
        self, signal: Signal, result: OrderExecutionResult, *, broker_id: str = "binance"
    ) -> None:
        """İşlem açıldı/açılamadı bilgisini Telegram'a yolla (notifier varsa)."""
        if self.trade_notifier is None:
            return
        try:
            self.trade_notifier(_format_trade_open_message(signal, result, broker_id=broker_id))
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
        has_mesdicator = any(
            k in raw_json and raw_json.get(k) not in (None, "")
            for k in ("entry", "stop_loss", "take_profit")
        )
        # Stop yoksa panel stop'unu ekle — Mesdicator entry gönderiyorsa stop_loss beklenir.
        if not has_stop and not has_mesdicator:
            merged.setdefault("stop_yuzde", cfg["default_stop_yuzde"])
        # risk_yuzde: alarmda yoksa her zaman panel (Mesdicator dahil). tp_r: sadece klasik mod.
        merged.setdefault("risk_yuzde", cfg["default_risk_yuzde"])
        if not has_mesdicator:
            merged.setdefault("tp_r", cfg["default_tp_r"])
        return merged

    def _is_stats_only_signal(self, raw_json: Any, signal: Signal) -> bool:
        """Pine kaynağı olmadan yeni coin denemesi: emir açmadan sinyal kaydı."""
        if isinstance(raw_json, dict):
            flag = raw_json.get("stats_only")
            if flag is True or str(flag).strip().lower() in ("1", "true", "yes"):
                return True
        if self.runtime_config is None:
            return False
        from indicator_bot.infrastructure.fund.symbol_allowlist import normalize_fund_symbol

        watch = self.runtime_config.get().get("stats_watch_symbols") or []
        if not watch:
            return False
        sym = normalize_fund_symbol(signal.symbol_binance or signal.symbol_tv or "")
        allowed = {normalize_fund_symbol(s) for s in watch}
        return sym in allowed

    def _mesdicator_gate(self, raw_json: Any, signal: Signal) -> str | None:
        """
        Mesdicator entry bölgesi gönderildiyse mutlak stop_loss zorunlu.

        Panel stop_yuzde bu modda enjekte edilmez; eksik stop emir gönderilmesini engeller.
        """
        if not isinstance(raw_json, dict):
            return None
        if raw_json.get("entry") in (None, ""):
            return None
        if signal.stop_loss is not None:
            return None
        return (
            "Mesdicator entry gönderildi ama stop_loss (Invalidation) yok — "
            "panel stop_yuzde kullanılmaz; webhook şablonunu kontrol edin."
        )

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

    def _coherence_gate(
        self,
        signal: Signal,
        *,
        alert_side_hint: TradeSide | None = None,
        payload_side_hint: TradeSide | None = None,
    ):
        """Mesdicator yön tutarlılığı — off / strict / repair."""
        from indicator_bot.domain.signal_coherence import resolve_signal_coherence

        mode: CoherenceMode = "repair"
        if self.runtime_config is not None:
            cfg = self.runtime_config.get()
            if not cfg.get("signal_coherence_check", True):
                mode = "off"
            else:
                raw_mode = str(cfg.get("signal_coherence_mode", "repair")).strip().lower()
                if raw_mode in ("off", "strict", "repair"):
                    mode = raw_mode  # type: ignore[assignment]
        return resolve_signal_coherence(
            signal,
            mode=mode,
            alert_side_hint=alert_side_hint,
            payload_side_hint=payload_side_hint,
        )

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
        broker: str = "binance",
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
                broker=broker,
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
        broker: str = "binance",
        status: str = "OPEN",
    ) -> int | None:
        """position_repo varsa pozisyonu yaz; hata olursa None dön."""
        if self.position_repo is None:
            return None
        try:
            return self.position_repo.save_opened(
                signal_id=signal_id,
                opened_at_iso=opened_at,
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
                broker=broker,
                status=status,
                planned_r=getattr(result, "planned_r", None),
                limit_expires_at=getattr(result, "limit_expires_at", None),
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


def _format_trade_open_message(
    signal: Signal, result: OrderExecutionResult, *, broker_id: str = "binance"
) -> str:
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
    broker_tag = f"[{broker_id.upper()}] "

    if not result.ok:
        return f"❌ {broker_tag}{side} {sym} açılamadı: {result.error or 'bilinmeyen hata'}"

    if getattr(result, "pending", False):
        pr = getattr(result, "planned_r", None)
        pr_txt = f" | hedef {pr:g}R" if pr is not None else ""
        return (
            f"⏳ {broker_tag}LIMIT bekliyor {side} {sym} "
            f"@ {result.entry_price:g}{pr_txt}"
        )

    # Aynı yönde zaten açık pozisyon vardı → yeni emir açılmadı (atlandı).
    if getattr(result, "skipped", False):
        return f"ℹ️ {broker_tag}{sym}: {result.error or 'zaten aynı yönde pozisyon açık, atlandı.'}"

    emoji = "🟢" if side == "LONG" else "🔴"
    lines = [f"{emoji} {broker_tag}{side} {sym} açıldı"]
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
    if getattr(result, "planned_r", None) is not None:
        detay.append(f"Hedef {result.planned_r:g}R")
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
