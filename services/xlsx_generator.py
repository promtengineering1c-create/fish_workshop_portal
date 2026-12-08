"""
Прикладной сервис генерации и публикации кэша розничного прайс-листа price.xlsx:
- группировка слепка в PriceDocument с сохранением исходного порядка (No-Sort);
- рендер .xlsx через IXlsxRenderer вне транзакций БД;
- публикация в IStorage (под общим advisory-локом каталога);
- регламентная пересборка rebuild_from_db() для CLI с защитой от устаревших сборок по MAX(Product.id).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from django.db import transaction

from core.dto import CatalogGroup, CatalogItem, PriceDocument
from core.exceptions import EmptyCatalogError
from core.interfaces import IStorage, IXlsxRenderer
from db.catalog.repositories import CatalogRepository


class XlsxPriceGenerator:
    """Сборка PriceDocument, рендер и атомарная публикация кэша price.xlsx."""

    def __init__(
        self,
        *,
        repository: CatalogRepository,
        renderer: IXlsxRenderer,
        storage: IStorage,
        price_filename: str,
    ) -> None:
        if not price_filename or not price_filename.strip():
            raise ValueError("price_filename не может быть пустым.")
        self._repository = repository
        self._renderer = renderer
        self._storage = storage
        self._price_filename = price_filename

    @staticmethod
    def build_document(
        items: Sequence[CatalogItem],
        actual_date: date,
    ) -> PriceDocument:
        """Группирует позиции по category в исходном порядке слепка (No-Sort)."""
        grouped: dict[str | None, list[CatalogItem]] = {}
        for item in items:
            group_key: str | None = item.category or None
            grouped.setdefault(group_key, []).append(item)

        groups = tuple(
            CatalogGroup(category=category, items=tuple(group_items))
            for category, group_items in grouped.items()
        )
        return PriceDocument(actual_date=actual_date, groups=groups)

    def render_items(
        self,
        items: Sequence[CatalogItem],
        actual_date: date,
    ) -> bytes:
        """Строит PriceDocument и рендерит .xlsx в память (вызывается до transaction.atomic())."""
        if not items:
            raise EmptyCatalogError("Невозможно сформировать прайс-лист из пустого каталога.")
        document = self.build_document(items, actual_date)
        return self._renderer.render(document)

    def publish_bytes(self, data: bytes) -> None:
        """Атомарно сохраняет готовые байты прайса в хранилище кэша."""
        self._storage.save(self._price_filename, data)

    def rebuild_from_db(self) -> bool:
        """
        Пересобирает price.xlsx из текущего слепка Product в PostgreSQL (для CLI).
        Возвращает True при публикации или False, если каталог обновился параллельно
        во время рендера (Stale Artifact Protection по MAX(Product.id)).
        """
        products = self._repository.list_all()
        if not products:
            raise EmptyCatalogError("Таблица Product пуста — прайс-лист не может быть собран.")

        snapshot_version = max(product.id for product in products)
        actual_date = max(product.price_date for product in products)
        items = [
            CatalogItem(
                price_date=product.price_date,
                category=product.category,
                sku=product.sku,
                name=product.name,
                unit=product.unit,
                price=product.price,
            )
            for product in products
        ]

        price_bytes = self.render_items(items, actual_date)

        with transaction.atomic():
            self._repository.acquire_catalog_lock()
            current_version = self._repository.get_max_id()
            if current_version != snapshot_version:
                return False
            self.publish_bytes(price_bytes)
            return True