"""
Periyodik spot bakiye özeti → Telegram (+ isteğe bağlı LLM).
Yalnızca ENABLE_BINANCE + Telegram yapılandırması ile başlar.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

from indicator_bot.application.settings import Settings
from indicator_bot.infrastructure.binance.account import fetch_spot_balances
from indicator_bot.infrastructure.commentary.post_signal import run_llm_commentary
from indicator_bot.infrastructure.telegram.notify import send_telegram_message

logger = logging.getLogger(__name__)

_DUST = 1e-10


def format_balances_lines(rows: list[tuple[str, float, float]]) -> str:
    lines: list[str] = []
    for asset, free, locked in sorted(rows, key=lambda x: x[0]):
        if abs(free) < _DUST and abs(locked) < _DUST:
            continue
        lines.append(f"{asset}: serbest {free:g}, kilitli {locked:g}")
    return "\n".join(lines) if lines else "(Önemli bakiye satırı yok — dust veya boş)"


def send_position_summary_once(settings: Settings) -> None:
    tok, cid = settings.telegram_bot_token, settings.telegram_chat_id
    if not tok or not cid:
        logger.warning("Pozisyon özeti: Telegram yapılandırması eksik.")
        return

    rows = fetch_spot_balances(settings)
    if rows is None:
        msg = "[pozisyon özeti] Hesap okunamadı (API)."
        send_telegram_message(bot_token=tok, chat_id=cid, text=msg)
        return

    utc_now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    body_lines = format_balances_lines(rows)
    header = f"[pozisyon özeti] {utc_now}\n\n"

    snapshot_payload = (
        f"Bakiye özeti (spot):\n{body_lines}\n\n"
        "Kısa Türkçe yorum: dağılım ve genel risk hissi (yatırım tavsiyesi değil); "
        "kesin al/sat emri verme."
    )

    commentary = ""
    if settings.position_summary_include_ai:
        commentary = run_llm_commentary(settings, snapshot_payload) or ""

    text = header + body_lines
    if commentary:
        text += "\n\n--- Yorum ---\n" + commentary

    if len(text) > 4000:
        text = text[:3997] + "..."

    if not send_telegram_message(bot_token=tok, chat_id=cid, text=text):
        logger.warning("Pozisyon özeti Telegram'a gönderilemedi.")


def start_position_summary_loop(settings: Settings) -> None:
    interval = settings.position_summary_interval_seconds
    if interval <= 0:
        return

    def run() -> None:
        logger.info(
            "Pozisyon özeti döngüsü başladı (her %s sn).",
            interval,
        )
        while True:
            try:
                send_position_summary_once(settings)
            except Exception:
                logger.exception("Pozisyon özeti döngüsü hatası")
            time.sleep(interval)

    threading.Thread(target=run, daemon=True, name="position-summary").start()
