"""
Management-команда регламентной очистки просроченных неподтвержденных учетных записей.
Запускается по хостовому crontab через scripts/cc.sh exec -T worker.
"""

from __future__ import annotations

import logging
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from config.container import get_account_service

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Удаляет просроченные неподтвержденные учетные записи без активных токенов."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--ttl-seconds",
            type=int,
            default=None,
            help="Переопределяет SECURITY_UNVERIFIED_USER_TTL_SECONDS (в секундах).",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=500,
            help="Размер батча удаления на одну транзакцию (по умолчанию 500).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        ttl_seconds: int | None = options["ttl_seconds"]
        batch_size: int = options["batch_size"]
        try:
            deleted_count = get_account_service().purge_expired_unverified_users(
                ttl_seconds=ttl_seconds,
                batch_size=batch_size,
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

        logger.info("Purged %d expired unverified users.", deleted_count)
        self.stdout.write(f"Deleted expired unverified users: {deleted_count}")