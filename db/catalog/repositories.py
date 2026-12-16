"""
Репозиторий каталога: атомарная замена/обновление регулярного ассортимента в транзакции и выборка активной матрицы для витрины и генератора .xlsx.
"""

from __future__ import annotations

from collections.abc import Sequence

from django.db import connection
from django.db.models import Max

from db.catalog.models import Product


class CatalogRepository:
    """Операции чтения и транзакционной перезаписи таблицы Product."""

    _REPLACE_LOCK_KEY: int = 842_001

    def acquire_catalog_lock(self) -> None:
        """
        Захватывает транзакционный advisory-лок каталога на PostgreSQL.
        Сериализует пары «перезапись Product  запись price.xlsx» между репликами web и CLI.
        """
        if not connection.in_atomic_block:
            raise RuntimeError(
                "CatalogRepository.acquire_catalog_lock() должен вызываться внутри transaction.atomic()."
            )

        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_advisory_xact_lock(%s)",
                    [self._REPLACE_LOCK_KEY],
                )

    def replace_all(self, products: Sequence[Product]) -> int:
        """
        Полностью заменяет строки Product в рамках внешней транзакции.
        На PostgreSQL сериализует параллельные загрузки через pg_advisory_xact_lock.
        """
        if not connection.in_atomic_block:
            raise RuntimeError(
                "CatalogRepository.replace_all() должен вызываться внутри transaction.atomic()."
            )

        self.acquire_catalog_lock()
        Product.objects.all().delete()
        created = Product.objects.bulk_create(products, batch_size=1000)
        return len(created)

    def list_all(self) -> list[Product]:
        """Возвращает все позиции прайса в исходном порядке загрузки."""
        return list(Product.objects.order_by("sort_order", "id"))

    def get_max_id(self) -> int | None:
        """Возвращает монотонный маркер версии текущего слепка MAX(Product.id)."""
        return Product.objects.aggregate(max_id=Max("id"))["max_id"]

    def get_by_category_and_sku(
        self,
        category: str,
        sku: str,
    ) -> Product | None:
        """Возвращает актуальную позицию каталога по составному ключу (category, sku)."""
        return Product.objects.filter(category=category, sku=sku).first()

    def get_map_by_keys(
        self,
        keys: Sequence[tuple[str, str]],
    ) -> dict[tuple[str, str], Product]:
        """
        Пакетная выборка позиций каталога по парам (category, sku) за один запрос
        (для подстановки актуальных цен при копировании прошлой заявки в новый черновик).
        """
        key_set = set(keys)
        if not key_set:
            return {}
        skus = {sku for _, sku in key_set}
        products = Product.objects.filter(sku__in=skus)
        return {
            (product.category, product.sku): product
            for product in products
            if (product.category, product.sku) in key_set
        }

    def get_lookup_for_copy(
        self,
        keys: Sequence[tuple[str, str]],
    ) -> tuple[dict[tuple[str, str], Product], dict[str, Product]]:
        """
        Пакетная выборка позиций каталога для копирования заявки за один запрос:
        возвращает (exact_map по (category, sku), unique_sku_map по sku,
        встречающимся в актуальном каталоге ровно один раз).
        """
        key_set = set(keys)
        if not key_set:
            return {}, {}
        skus = {sku for _, sku in key_set}
        products = list(Product.objects.filter(sku__in=skus))

        exact_map: dict[tuple[str, str], Product] = {}
        by_sku: dict[str, list[Product]] = {}
        for product in products:
            pair = (product.category, product.sku)
            if pair in key_set:
                exact_map[pair] = product
            by_sku.setdefault(product.sku, []).append(product)

        unique_sku_map = {
            sku: matched[0]
            for sku, matched in by_sku.items()
            if len(matched) == 1
        }
        return exact_map, unique_sku_map