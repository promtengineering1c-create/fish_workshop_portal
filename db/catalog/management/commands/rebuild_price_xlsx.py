"""
Регламентная CLI-команда пересборки кэша price.xlsx из текущего слепка Product
без повторного импорта каталога (смена мастер-шаблона в релизе, пустой том /app/cache).
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from config.container import get_xlsx_price_generator
from core.exceptions import EmptyCatalogError, PriceRenderError


class Command(BaseCommand):
    help = "Пересобирает кэшированный файл прайс-листа (.xlsx) из текущей таблицы Product."

    def handle(self, *args: Any, **options: Any) -> None:
        generator = get_xlsx_price_generator()
        try:
            published = generator.rebuild_from_db()
        except (EmptyCatalogError, PriceRenderError, OSError) as exc:
            raise CommandError(str(exc)) from exc

        if published:
            self.stdout.write(
                self.style.SUCCESS("Файл прайс-листа (.xlsx) успешно пересобран.")
            )
        else:
            self.stdout.write(
                self.style.WARNING(
                    "Пересборка пропущена: каталог обновился параллельно во время генерации."
                )
            )