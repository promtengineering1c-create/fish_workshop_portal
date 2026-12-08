"""
Прикладной сервис управления плоским каталогом Product:
- валидация и импорт из .xlsx (I/O и парсинг строго до transaction.atomic());
- транспортно-независимая транзакционная замена слепка и синхронная пересборка price.xlsx (Этапы 2, 4 и PRICE_SYNC Этапа 12);
- сборка сгруппированного среза витрины для web-слоя.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
import os
from typing import BinaryIO

from django.db import transaction

from core.dto import (
    CatalogGroup,
    CatalogItem,
    CatalogShowcase,
    CatalogSyncResult,
)
from core.exceptions import (
    CatalogFileTooLargeError,
    CatalogParseError,
    CatalogValidationError,
    EmptyCatalogError,
    RowError,
)
from core.interfaces import ICatalogXlsxParser
from db.catalog.models import Product
from db.catalog.repositories import CatalogRepository
from services.xlsx_generator import XlsxPriceGenerator

_MAX_SKU_LEN = 64
_MAX_NAME_LEN = 255
_MAX_UNIT_LEN = 32
_MAX_CATEGORY_LEN = 128
_MAX_PRICE = Decimal("9999999999.99")
_PRICE_QUANT = Decimal("0.01")


class CatalogService:
    """Use cases загрузки, синхронизации и отображения прайс-листа."""

    def __init__(
        self,
        *,
        repository: CatalogRepository,
        parser: ICatalogXlsxParser,
        price_generator: XlsxPriceGenerator,
        max_upload_bytes: int,
    ) -> None:
        if max_upload_bytes <= 0:
            raise ValueError("max_upload_bytes должен быть положительным.")
        self._repository = repository
        self._parser = parser
        self._price_generator = price_generator
        self._max_upload_bytes = max_upload_bytes

    def import_from_xlsx(self, stream: BinaryIO) -> CatalogSyncResult:
        """
        Проверяет байтовый лимит потока и разбирает .xlsx вне транзакции БД,
        после чего выполняет транзакционную замену каталога.
        """
        self._validate_stream_size(stream)
        items = self._parser.parse(stream)
        return self.sync_catalog(items)

    def sync_catalog(self, items: Sequence[CatalogItem]) -> CatalogSyncResult:
        """
        Валидирует слепок каталога, рендерит price.xlsx вне транзакции БД и
        атомарно заменяет таблицу Product вместе с публикацией кэша под единым
        pg_advisory_xact_lock (Этап 4 и PRICE_SYNC Этапа 12).
        """
        if not items:
            raise EmptyCatalogError("Слепок каталога не содержит товарных позиций.")

        warnings = self._validate_items(items)
        actual_date = max(item.price_date for item in items)

        # CPU-рендеринг .xlsx выполняется до открытия транзакции и захвата лока БД
        price_bytes = self._price_generator.render_items(items, actual_date)

        products = [
            Product(
                price_date=item.price_date,
                category=item.category,
                sku=item.sku,
                name=item.name,
                unit=item.unit,
                price=item.price.quantize(_PRICE_QUANT),
                sort_order=idx,
            )
            for idx, item in enumerate(items, start=1)
        ]

        with transaction.atomic():
            imported_count = self._repository.replace_all(products)
            self._price_generator.publish_bytes(price_bytes)

        return CatalogSyncResult(
            imported_count=imported_count,
            actual_date=actual_date,
            warnings=warnings,
        )

    def get_showcase(self, search: str | None = None) -> CatalogShowcase:
        """
        Возвращает витрину, сгруппированную в исходном порядке слепка.
        Опционально фильтрует позиции в памяти по подстроке в name (casefold);
        расширение поиска на sku тривиально — добавить проверку product.sku.casefold().
        """
        products = self._repository.list_all()
        unfiltered_count = len(products)
        if not products:
            return CatalogShowcase(
                actual_date=None,
                groups=(),
                total_count=0,
                unfiltered_count=0,
            )

        # Дата актуальности и полный счётчик считаются до фильтра, чтобы пустой
        # результат поиска не подменялся состоянием «прайс обновляется».
        actual_date = max(product.price_date for product in products)
        query = search.strip().casefold() if search else ""    

        grouped: dict[str | None, list[CatalogItem]] = {}
        matched_count = 0

        for product in products:
            if query and query not in product.name.casefold():
                continue
            matched_count += 1
            group_key: str | None = product.category or None
            grouped.setdefault(group_key, []).append(
                CatalogItem(
                    price_date=product.price_date,
                    category=product.category,
                    sku=product.sku,
                    name=product.name,
                    unit=product.unit,
                    price=product.price,
                )
            )

        groups = tuple(
            CatalogGroup(category=category, items=tuple(group_items))
            for category, group_items in grouped.items()
        )
        return CatalogShowcase(
            actual_date=actual_date,
            groups=groups,
            total_count=matched_count,
            unfiltered_count=unfiltered_count,
        )

    def _validate_stream_size(self, stream: BinaryIO) -> None:
        if not stream.seekable():
            raise CatalogParseError(
                [(None, "Поток файла не поддерживает позиционирование (seek).")]
            )

        stream.seek(0, os.SEEK_END)
        size_bytes = stream.tell()
        stream.seek(0)

        if size_bytes > self._max_upload_bytes:
            raise CatalogFileTooLargeError(
                f"Размер файла ({size_bytes} байт) превышает допустимый лимит "
                f"({self._max_upload_bytes} байт)."
            )

    def _validate_items(self, items: Sequence[CatalogItem]) -> tuple[RowError, ...]:
        errors: list[RowError] = []
        warnings: list[RowError] = []
        seen_pairs: dict[tuple[str, str], int] = {}
        first_sku_entry: dict[str, tuple[int, CatalogItem]] = {}

        # (category, first_row_num, is_duplicate_block)
        blocks: list[tuple[str, int, bool]] = []
        closed_categories: set[str] = set()
        current_category: str | None = None

        for idx, item in enumerate(items, start=1):
            row_num = item.source_row if item.source_row is not None else idx

            # Обязательность и длины строковых полей
            if not item.sku.strip():
                errors.append((row_num, "Пустое обязательное поле sku."))
            elif len(item.sku) > _MAX_SKU_LEN:
                errors.append(
                    (row_num, f"Длина sku превышает {_MAX_SKU_LEN} символов.")
                )
            else:
                pair_key = (item.category, item.sku)
                first_pair_row = seen_pairs.get(pair_key)
                if first_pair_row is not None:
                    cat_label = f"'{item.category}'" if item.category else "без категории"
                    errors.append(
                        (
                            row_num,
                            f"Дубликат sku '{item.sku}' в категории {cat_label}, "
                            f"первое вхождение — строка {first_pair_row}.",
                        )
                    )
                else:
                    seen_pairs[pair_key] = row_num
                    first_entry = first_sku_entry.get(item.sku)
                    if first_entry is None:
                        first_sku_entry[item.sku] = (row_num, item)
                    else:
                        first_row, first_item = first_entry
                        diffs: list[str] = []
                        if first_item.name != item.name:
                            diffs.append("name")
                        if first_item.unit != item.unit:
                            diffs.append("unit")
                        if first_item.price != item.price:
                            diffs.append("price")

                        if diffs:
                            detail = f"расхождение полей: {', '.join(diffs)}"
                        else:
                            detail = "наименование, ед. изм. и цена совпадают"
                        warnings.append(
                            (
                                row_num,
                                f"Артикул '{item.sku}' повторяется в другой категории "
                                f"(первое вхождение — строка {first_row}; {detail}).",
                            )
                        )

            if not item.name.strip():
                errors.append((row_num, "Пустое обязательное поле name."))
            elif len(item.name) > _MAX_NAME_LEN:
                errors.append(
                    (row_num, f"Длина name превышает {_MAX_NAME_LEN} символов.")
                )

            if not item.unit.strip():
                errors.append((row_num, "Пустое обязательное поле unit."))
            elif len(item.unit) > _MAX_UNIT_LEN:
                errors.append(
                    (row_num, f"Длина unit превышает {_MAX_UNIT_LEN} символов.")
                )

            if len(item.category) > _MAX_CATEGORY_LEN:
                errors.append(
                    (row_num, f"Длина category превышает {_MAX_CATEGORY_LEN} символов.")
                )

            # Валидация цены (границы numeric(12, 2) и неотрицательность)
            if not item.price.is_finite():
                errors.append((row_num, "Некорректное значение цены (NaN/Infinity)."))
            elif item.price < 0:
                errors.append((row_num, "Цена не может быть отрицательной."))
            elif item.price > _MAX_PRICE:
                errors.append((row_num, f"Цена превышает максимум ({_MAX_PRICE})."))
            else:
                norm_exp = item.price.normalize().as_tuple().exponent
                if isinstance(norm_exp, int) and norm_exp < -2:
                    errors.append(
                        (row_num, "Цена содержит более 2 знаков после запятой.")
                    )

            # Жёсткий контракт группировки: непрерывные блоки категорий
            cat = item.category
            if current_category is None:
                current_category = cat
                blocks.append((cat, row_num, False))
            elif cat != current_category:
                closed_categories.add(current_category)
                current_category = cat
                is_dup = cat in closed_categories
                blocks.append((cat, row_num, is_dup))
                if is_dup:
                    label = f"'{cat}'" if cat else "без категории"
                    errors.append(
                        (
                            row_num,
                            f"Нарушена группировка: категория {label} "
                            "встречается повторно после другой категории.",
                        )
                    )

        # Пустая категория допустима только в начале или в конце слепка
        last_block_idx = len(blocks) - 1
        for block_idx, (cat, block_row, is_dup) in enumerate(blocks):
            if cat == "" and not is_dup and 0 < block_idx < last_block_idx:
                errors.append(
                    (
                        block_row,
                        "Позиции без категории должны располагаться строго "
                        "в начале или в конце списка.",
                    )
                )

        if errors:
            raise CatalogValidationError(errors)

        return tuple(warnings)