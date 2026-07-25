"""Breakout canlı snapshot önbelleği (worker → sunucu → panel)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_PATH = Path("data/fund_live_snapshot.json")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_snapshot(path: Path | str = DEFAULT_PATH) -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("fund live snapshot okunamadı: %s", exc)
        return {}


def write_snapshot(payload: dict[str, Any], path: Path | str = DEFAULT_PATH) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    body = dict(payload)
    body.setdefault("updated_at", _now_iso())
    p.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
