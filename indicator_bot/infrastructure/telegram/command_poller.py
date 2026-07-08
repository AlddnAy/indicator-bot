"""
Telegram komutları: /sat SEMBOL (market satış = spot için işlem kapatma),
/ozet — anlık pozisyon özeti.
Yalnızca TELEGRAM_CHAT_ID ile eşleşen sohbetten işlem yapılır.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from indicator_bot.application.settings import Settings
from indicator_bot.infrastructure.binance.account import fetch_spot_balances
from indicator_bot.infrastructure.binance.executor import BinanceOrderExecutor
from indicator_bot.infrastructure.binance.symbols import (
    pair_quote_and_base,
    tradingview_to_binance_symbol,
)
from indicator_bot.infrastructure.telegram.position_summary import send_position_summary_once
from indicator_bot.infrastructure.telegram.notify import send_telegram_message

logger = logging.getLogger(__name__)

_LAST_409_LOG_MONO = 0.0


def _normalize_chat_id(raw: str | None) -> str:
    if raw is None:
        return ""
    return str(raw).strip()


def _authorized_chat(incoming: int | str | None, expected: str | None) -> bool:
    if incoming is None or not expected:
        return False
    return str(incoming).strip() == str(expected).strip()


def start_telegram_command_poller(settings: Settings, executor: BinanceOrderExecutor) -> None:
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        return

    def loop() -> None:
        offset = 0
        logger.info("Telegram komut dinleyici başladı (/sat, /ozet).")
        while True:
            try:
                token = settings.telegram_bot_token
                cid_expected = _normalize_chat_id(settings.telegram_chat_id)
                params = urllib.parse.urlencode({"timeout": 25, "offset": offset})
                url = f"https://api.telegram.org/bot{token}/getUpdates?{params}"
                req = urllib.request.Request(url, method="GET")
                try:
                    with urllib.request.urlopen(req, timeout=35) as resp:
                        pack = json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    if exc.code == 409:
                        global _LAST_409_LOG_MONO
                        now_m = time.monotonic()
                        if now_m - _LAST_409_LOG_MONO > 120.0:
                            logger.warning(
                                "Telegram getUpdates 409 Conflict: aynı bot token ile başka "
                                "bir süreç getUpdates kullanıyor (ikinci app.py, başka makine veya "
                                "BotFather webhook ayarı). Birini durdurun veya .env içinde "
                                "TELEGRAM_POLL_COMMANDS=false yapın."
                            )
                            _LAST_409_LOG_MONO = now_m
                        else:
                            logger.debug("getUpdates 409 (yinelenen, log bastırıldı)")
                        time.sleep(35)
                    else:
                        detail = ""
                        try:
                            detail = exc.read().decode("utf-8", errors="replace")[:300]
                        except Exception:
                            pass
                        logger.warning("getUpdates HTTP %s: %s", exc.code, detail or exc.reason)
                    continue
                except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                    logger.warning("getUpdates: %s", exc)
                    continue

                if not isinstance(pack, dict) or not pack.get("ok"):
                    continue

                for upd in pack.get("result") or []:
                    if not isinstance(upd, dict):
                        continue
                    uid = upd.get("update_id")
                    try:
                        offset = int(uid) + 1
                    except (TypeError, ValueError):
                        offset += 1

                    msg = upd.get("message") or upd.get("edited_message")
                    if not isinstance(msg, dict):
                        continue
                    chat = msg.get("chat") or {}
                    chat_id = chat.get("id")
                    if not _authorized_chat(chat_id, cid_expected):
                        continue

                    text = msg.get("text")
                    if not isinstance(text, str) or not text.strip():
                        continue

                    parts = text.strip().split(maxsplit=2)
                    cmd_full = parts[0].strip()
                    cmd = cmd_full.split("@", 1)[0].lower()

                    if cmd == "/ozet":
                        send_position_summary_once(settings)
                        continue

                    if cmd == "/sat":
                        if len(parts) < 2:
                            send_telegram_message(
                                bot_token=token,
                                chat_id=cid_expected,
                                text="Kullanım: /sat BTCUSDT",
                            )
                            continue
                        sym_arg = parts[1].strip().upper()
                        try:
                            sym = tradingview_to_binance_symbol(sym_arg, settings)
                            _, base = pair_quote_and_base(sym)
                            bals = fetch_spot_balances(settings)
                            if bals is None:
                                send_telegram_message(
                                    bot_token=token,
                                    chat_id=cid_expected,
                                    text="Hesap okunamadı.",
                                )
                                continue
                            free_amt = 0.0
                            for a, f, _ in bals:
                                if a.upper() == base:
                                    free_amt = f
                                    break
                            if free_amt <= 1e-10:
                                send_telegram_message(
                                    bot_token=token,
                                    chat_id=cid_expected,
                                    text=f"{base} için satılabilir bakiye yok.",
                                )
                                continue
                            res = executor.market_sell_base(sym, free_amt)
                            if res.ok:
                                send_telegram_message(
                                    bot_token=token,
                                    chat_id=cid_expected,
                                    text=(
                                        f"Market satış gönderildi: {sym} miktar={free_amt:g} "
                                        f"orderId={res.order}"
                                    ),
                                )
                            else:
                                send_telegram_message(
                                    bot_token=token,
                                    chat_id=cid_expected,
                                    text=f"Satış başarısız: {res.error}",
                                )
                        except Exception as exc:
                            logger.exception("sat komutu")
                            send_telegram_message(
                                bot_token=token,
                                chat_id=cid_expected,
                                text=f"Hata: {exc}",
                            )
                        continue

            except Exception:
                logger.exception("Telegram komut döngüsü")

    threading.Thread(target=loop, daemon=True, name="telegram-commands").start()
