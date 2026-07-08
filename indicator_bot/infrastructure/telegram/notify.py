"""Telegram Bot API sendMessage — tek yerden kullanım."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)


def send_telegram_message(*, bot_token: str, chat_id: str, text: str) -> bool:
    """Metin 4096 karakter sınırına kısaltılır."""
    safe = text.strip()
    if len(safe) > 4090:
        safe = safe[:4087] + "..."
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    body = json.dumps(
        {"chat_id": chat_id, "text": safe, "disable_web_page_preview": True},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            pass
        logger.warning(
            "Telegram sendMessage HTTP %s: %s",
            exc.code,
            detail or exc.reason,
        )
        return False
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("Telegram sendMessage başarısız: %s", exc)
        return False
    except json.JSONDecodeError as exc:
        logger.warning("Telegram yanıtı JSON değil: %s", exc)
        return False
    if isinstance(raw, dict) and raw.get("ok") is True:
        return True
    logger.warning("Telegram API ok=false: %s", raw)
    return False
