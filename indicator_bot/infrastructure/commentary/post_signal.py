"""
Webhook cevabını ve emir akışını beklemeden: işlem (veya dry-run) tamamlandıktan sonra
Binance'ten anlık 24s ticker alır; isteğe bağlı Claude (Anthropic) veya OpenAI ile Türkçe yorum;
isteğe bağlı Telegram sendMessage.

Ağır iş threading ile arka planda — schedule_after_signal anında döner.
"""

from __future__ import annotations

import json
import logging
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from indicator_bot.application.settings import Settings
from indicator_bot.domain.signal import Signal
from indicator_bot.infrastructure.binance.symbols import tradingview_to_binance_symbol
from indicator_bot.infrastructure.telegram.notify import send_telegram_message

logger = logging.getLogger(__name__)

_OPENAI_URL = "https://api.openai.com/v1/chat/completions"
_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
_ANTHROPIC_VERSION = "2023-06-01"

_SYSTEM_TR = (
    "Sen bir piyasa asistanısın. Kullanıcıya Türkçe, kısa ve net yaz. "
    "Verilen sinyal zaten işlenmiş; sen sistemi yönlendirme veya emir verme. "
    "Mevcut fiyat verisi ve sinyal bağlamına göre durumu özetle, "
    "olası riskleri ve izlenebilecek genel (genel geçer) noktaları anlat. "
    "Yatırım tavsiyesi vermediğini bir cümleyle hatırlat."
)


def _system_prompt_for_settings(settings: Settings) -> str:
    """Temel talimat + isteğe bağlı indikatör/strateji notu (dosyadan; her çağrıda aynı metin)."""
    base = _SYSTEM_TR
    extra = settings.commentary_indicator_context
    if extra and extra.strip():
        base += (
            "\n\n--- Kullanıcının indikatör / strateji özeti (sabit metin; buna göre yorumla) ---\n"
            + extra.strip()
        )
    return base


def _fetch_24h_ticker(base_url: str, symbol: str) -> dict[str, Any] | None:
    q = urllib.parse.urlencode({"symbol": symbol})
    url = f"{base_url.rstrip('/')}/api/v3/ticker/24hr?{q}"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        logger.warning("post_signal_commentary ticker alınamadı symbol=%s err=%s", symbol, exc)
        return None
    if not isinstance(raw, dict):
        return None
    if raw.get("code") is not None and raw.get("msg"):
        logger.warning(
            "post_signal_commentary Binance hata: %s %s", raw.get("code"), raw.get("msg")
        )
        return None
    keys = (
        "symbol",
        "lastPrice",
        "priceChangePercent",
        "highPrice",
        "lowPrice",
        "volume",
        "quoteVolume",
        "bidPrice",
        "askPrice",
        "count",
    )
    return {k: raw[k] for k in keys if k in raw}


def _anthropic_commentary(
    *,
    api_key: str,
    model: str,
    system: str,
    user_payload: str,
) -> str | None:
    body = json.dumps(
        {
            "model": model,
            "max_tokens": 512,
            "temperature": 0.35,
            "system": system,
            "messages": [{"role": "user", "content": user_payload}],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        _ANTHROPIC_URL,
        data=body,
        method="POST",
        headers={
            "x-api-key": api_key,
            "anthropic-version": _ANTHROPIC_VERSION,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=55) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:800]
        except Exception:
            pass
        logger.warning(
            "Anthropic API HTTP %s (model=%s): %s",
            exc.code,
            model,
            detail or exc.reason,
        )
        return None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("post_signal_commentary Anthropic isteği başarısız: %s", exc)
        return None
    except json.JSONDecodeError as exc:
        logger.warning("post_signal_commentary Anthropic JSON parse: %s", exc)
        return None
    blocks = data.get("content")
    if not isinstance(blocks, list):
        return None
    chunks: list[str] = []
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "text":
            t = block.get("text")
            if isinstance(t, str) and t.strip():
                chunks.append(t.strip())
    if not chunks:
        return None
    return "\n\n".join(chunks)


def _openai_commentary(
    *,
    api_key: str,
    model: str,
    system: str,
    user_payload: str,
) -> str | None:
    body = json.dumps(
        {
            "model": model,
            "temperature": 0.35,
            "max_tokens": 450,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user_payload},
            ],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        _OPENAI_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=50) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("post_signal_commentary OpenAI isteği başarısız: %s", exc)
        return None
    except json.JSONDecodeError as exc:
        logger.warning("post_signal_commentary OpenAI JSON parse: %s", exc)
        return None
    choices = data.get("choices")
    if not choices or not isinstance(choices[0], dict):
        return None
    msg = choices[0].get("message") or {}
    content = msg.get("content")
    if isinstance(content, str) and content.strip():
        return content.strip()
    return None


def _telegram_order_status_line(mode: str, execution_summary: dict[str, Any] | None) -> str:
    """
    Telegram mesajının en üstündeki tek satırlık 'emir durumu' özeti.

    Format örnek:
        ✅ Emir: ... orderId=123 miktar≈0.01 OCO tp=456 sl=789

    Renkli emoji'lerle hızlı tarama: 🔵 dry-run, ✅ başarı, ⚠️ kısmi (koruma sorun), ❌ red.
    """
    if mode == "dry_run":
        return "🔵 Emir: Binance kapalı (dry-run) — borsaya istek gitmedi."
    if not execution_summary:
        return "⚪ Emir: özet yok."

    # Ana emir başarısız → kısa metin.
    if execution_summary.get("ok") is not True:
        err = execution_summary.get("error") or "bilinmeyen hata"
        return f"❌ Emir: Binance reddetti / başarısız — {str(err)[:400]}"

    # Ana emir başarılı. Detay parçalarını birleştir.
    parts: list[str] = [
        "✅ Emir: Binance market API kabulü (gerçek dolum borsa geçmişinde doğrulanır)."
    ]
    oid = execution_summary.get("order")
    vol = execution_summary.get("volume")
    if oid is not None:
        parts.append(f"orderId={oid}")
    if vol is not None:
        parts.append(f"miktar≈{vol}")

    # OCO başarılıysa tp + sl beraber; tek SL veya tek TP de olabilir.
    tp = execution_summary.get("tp_order")
    sl = execution_summary.get("sl_order")
    tpe = execution_summary.get("tp_error")
    sle = execution_summary.get("sl_error")

    if tp is not None and sl is not None:
        parts.append(f"OCO tp={tp} sl={sl}")
    elif tp is not None:
        parts.append(f"TP orderId={tp}")
    elif sl is not None:
        parts.append(f"SL orderId={sl}")

    # Koruma emri hataları → uyarı satırına ekle.
    if tpe and sle and tpe == sle:
        # OCO komple başarısız → tek mesaj yeter.
        parts.append(f"⚠️ Koruma yok: {str(tpe)[:200]}")
    else:
        if tpe:
            parts.append(f"⚠️ TP: {str(tpe)[:200]}")
        if sle:
            parts.append(f"⚠️ SL: {str(sle)[:200]}")

    return " ".join(parts)


def _offline_summary(
    *,
    side: str,
    symbol_tv: str,
    volume: float,
    mode: str,
    execution_summary: dict[str, Any] | None,
    ticker: dict[str, Any] | None,
) -> str:
    parts = [
        f"Sinyal işlendi: {side} {symbol_tv}, hacim {volume}. Çalışma modu: {mode}.",
    ]
    if execution_summary is not None:
        parts.append(f"Emir sonucu özeti: {json.dumps(execution_summary, ensure_ascii=False)}")
    if ticker:
        parts.append(
            f"Binance 24s: son {ticker.get('lastPrice')}, değişim %{ticker.get('priceChangePercent')}, "
            f"gün içi aralık {ticker.get('lowPrice')} – {ticker.get('highPrice')}, "
            f"alış/satış {ticker.get('bidPrice')} / {ticker.get('askPrice')}."
        )
    else:
        parts.append("Anlık ticker alınamadı (sembol veya erişim).")
    parts.append("Bu metin otomatik özet; yatırım tavsiyesi değildir.")
    return " ".join(parts)


def _llm_commentary(settings: Settings, user_payload: str) -> str | None:
    llm_mode = settings.commentary_llm.strip().lower()
    if llm_mode not in ("auto", "anthropic", "openai", "none"):
        llm_mode = "auto"
    system = _system_prompt_for_settings(settings)
    if llm_mode == "none":
        return None
    if llm_mode == "anthropic":
        if not settings.anthropic_api_key:
            logger.warning("COMMENTARY_LLM=anthropic ama ANTHROPIC_API_KEY boş")
            return None
        return _anthropic_commentary(
            api_key=settings.anthropic_api_key,
            model=settings.anthropic_commentary_model,
            system=system,
            user_payload=user_payload,
        )
    if llm_mode == "openai":
        if not settings.openai_api_key:
            logger.warning("COMMENTARY_LLM=openai ama OPENAI_API_KEY boş")
            return None
        return _openai_commentary(
            api_key=settings.openai_api_key,
            model=settings.openai_commentary_model,
            system=system,
            user_payload=user_payload,
        )
    # auto
    if settings.anthropic_api_key:
        return _anthropic_commentary(
            api_key=settings.anthropic_api_key,
            model=settings.anthropic_commentary_model,
            system=system,
            user_payload=user_payload,
        )
    if settings.openai_api_key:
        return _openai_commentary(
            api_key=settings.openai_api_key,
            model=settings.openai_commentary_model,
            system=system,
            user_payload=user_payload,
        )
    return None


def run_llm_commentary(settings: Settings, user_payload: str) -> str | None:
    """Harici kullanım (pozisyon özeti vb.) — LLM yoksa None."""
    return _llm_commentary(settings, user_payload)


class BackgroundPostSignalCommentary:
    """PostSignalCommentaryPort — thread içinde ticker + isteğe bağlı LLM."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def schedule_after_signal(
        self,
        *,
        received_at_iso: str,
        signal: Signal,
        mode: str,
        execution_summary: dict | None,
    ) -> None:
        recv = received_at_iso
        side = signal.side.value
        symbol_tv = signal.symbol_tv
        volume = float(signal.volume)
        mode_copy = mode
        exec_copy = dict(execution_summary) if execution_summary else None

        def run() -> None:
            try:
                self._run_worker(
                    received_at_iso=recv,
                    side=side,
                    symbol_tv=symbol_tv,
                    volume=volume,
                    mode=mode_copy,
                    execution_summary=exec_copy,
                )
            except Exception:
                logger.exception("post_signal_commentary beklenmeyen hata")

        threading.Thread(target=run, name="post-signal-commentary", daemon=True).start()

    def _run_worker(
        self,
        *,
        received_at_iso: str,
        side: str,
        symbol_tv: str,
        volume: float,
        mode: str,
        execution_summary: dict[str, Any] | None,
    ) -> None:
        ticker_sym = tradingview_to_binance_symbol(symbol_tv, self._settings)
        ticker_root = self._settings.binance_base_url
        broker_display = ticker_sym

        ticker = _fetch_24h_ticker(ticker_root, ticker_sym)

        user_block = (
            f"Alınan UTC zaman: {received_at_iso}\n"
            f"Sinyal: {side} {symbol_tv} (broker sembol: {broker_display}), hacim: {volume}\n"
            f"Mod: {mode}\n"
            f"Emir özeti (JSON): {json.dumps(execution_summary, ensure_ascii=False)}\n"
            f"Binance 24s ticker (özet JSON): {json.dumps(ticker, ensure_ascii=False)}\n\n"
            "2–4 kısa paragrafta: mevcut fiyat yapısına göre durum, volatilite hissi, "
            "dikkat edilebilecek genel riskler ve izlenebilecek fikirler (kesin talimat değil)."
        )

        text = _llm_commentary(self._settings, user_block)
        if not text:
            text = _offline_summary(
                side=side,
                symbol_tv=symbol_tv,
                volume=volume,
                mode=mode,
                execution_summary=execution_summary,
                ticker=ticker,
            )

        logger.info(
            "post_signal_commentary sembol=%s mod=%s yorum=%s",
            symbol_tv,
            mode,
            text.replace("\n", " ").strip()[:2000],
        )

        tok, cid = self._settings.telegram_bot_token, self._settings.telegram_chat_id
        if tok and cid:
            status_line = _telegram_order_status_line(mode, execution_summary)
            header = f"[indicator-bot] {symbol_tv} {side} ({mode})\n{status_line}\n\n"
            if not send_telegram_message(bot_token=tok, chat_id=cid, text=header + text):
                logger.warning("Telegram'a yorum gönderilemedi sembol=%s", symbol_tv)
        elif tok or cid:
            logger.warning(
                "Telegram için TELEGRAM_BOT_TOKEN ve TELEGRAM_CHAT_ID birlikte dolu olmalı"
            )
