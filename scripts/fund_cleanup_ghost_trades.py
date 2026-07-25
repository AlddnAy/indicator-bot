#!/usr/bin/env python3
"""Sunucu/PC: sahte fund kapanış kayıtlarını DB'den temizle."""

from __future__ import annotations

from indicator_bot.infrastructure.config import load_settings
from indicator_bot.infrastructure.persistence.connection import DbConnectionFactory
from indicator_bot.infrastructure.persistence.position_repo import SqlitePositionRepository


def main() -> None:
    settings = load_settings()
    repo = SqlitePositionRepository(DbConnectionFactory(settings.db_path))
    result = repo.cleanup_fund_ghost_closes()
    print(result)


if __name__ == "__main__":
    main()
