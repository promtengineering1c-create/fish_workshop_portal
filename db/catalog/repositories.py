"""
Репозиторий каталога: атомарная замена/обновление регулярного ассортимента в транзакции и выборка активной матрицы для витрины и генератора .xlsx.
"""

from __future__ import annotations

from collections.abc import Sequence

from django.db import connection

from db.catalog.models import Product


class CatalogRepository:
    """Операции чтения и транзакционной перезаписи таблицы Product."""

    _REPLACE_LOCK_KEY: int = 842_001

    def replace_all(self, products: Sequence[Product]) -> int:
        """
        Полностью заменяет строки Product в рамках внешней транзакции.
        На PostgreSQL сериализует параллельные загрузки через pg_advisory_xact_lock.
        """
        if not connection.in_atomic_block:
            raise RuntimeError(
                "CatalogRepository.replace_all() должен вызываться внутри transaction.atomic()."
            )

        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_advisory_xact_lock(%s)",
                    [self._REPLACE_LOCK_KEY],
                )

        Product.objects.all().delete()
        created = Product.objects.bulk_create(products, batch_size=1000)
        return len(created)

    def list_all(self) -> list[Product]:
        """Возвращает все позиции прайса в исходном порядке загрузки."""
        return list(Product.objects.order_by("sort_order", "id"))

