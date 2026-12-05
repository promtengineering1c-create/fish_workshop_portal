"""
Адаптер чтения плоского каталога из бинарного потока .xlsx на базе openpyxl.
Изолирует формат-специфичные проверки (ZIP-сигнатура, лимит распаковки,
ленивый парсинг XML в read_only-режиме) от прикладных сервисов (ADR-001).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import math
import re
from typing import Any, BinaryIO
import xml.etree.ElementTree as ET
import zipfile

from defusedxml import DefusedXmlException
import openpyxl
from openpyxl.utils.exceptions import InvalidFileException

from core.dto import CatalogItem
from core.exceptions import (
    CatalogFileTooLargeError,
    CatalogParseError,
    RowError,
)
from core.interfaces import ICatalogXlsxParser

_ZIP_MAGIC = b"PK\x03\x04"
_REQUIRED_COLUMNS: frozenset[str] = frozenset(
    {"date", "category", "sku", "name", "unit", "price"}
)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PRICE_QUANT = Decimal("0.01")


class OpenpyxlCatalogParser(ICatalogXlsxParser):
    """Читает плоскую таблицу (date, category, sku, name, unit, price) из .xlsx."""

    def __init__(self, *, max_uncompressed_bytes: int) -> None:
        if max_uncompressed_bytes <= 0:
            raise ValueError("max_uncompressed_bytes должен быть положительным.")
        self._max_uncompressed_bytes = max_uncompressed_bytes

    def parse(self, stream: BinaryIO) -> list[CatalogItem]:
        self._validate_zip_envelope(stream)

        try:
            workbook = openpyxl.load_workbook(
                stream,
                read_only=True,
                data_only=True,
            )
        except (
            InvalidFileException,
            zipfile.BadZipFile,
            DefusedXmlException,
            ET.ParseError,
            KeyError,
            ValueError,
            OSError,
        ) as exc:
            raise CatalogParseError(
                [(None, f"Не удалось открыть файл .xlsx: {exc}")]
            ) from exc

        try:
            worksheet = workbook.active
            if worksheet is None:
                raise CatalogParseError([(None, "Книга .xlsx не содержит листов.")])
            return self._parse_worksheet(worksheet)
        except (
            DefusedXmlException,
            ET.ParseError,
            zipfile.BadZipFile,
            KeyError,
            ValueError,
            OSError,
        ) as exc:
            raise CatalogParseError(
                [(None, f"Ошибка чтения содержимого листа .xlsx: {exc}")]
            ) from exc
        finally:
            workbook.close()

    def _validate_zip_envelope(self, stream: BinaryIO) -> None:
        if not stream.seekable():
            raise CatalogParseError(
                [(None, "Поток файла .xlsx не поддерживает позиционирование (seek).")]
            )

        stream.seek(0)
        magic = stream.read(len(_ZIP_MAGIC))
        if magic != _ZIP_MAGIC:
            raise CatalogParseError(
                [(None, "Файл не является корректным архивом .xlsx (неверная сигнатура).")]
            )

        stream.seek(0)
        try:
            with zipfile.ZipFile(stream, "r") as zf:
                total_uncompressed = sum(info.file_size for info in zf.infolist())
        except (zipfile.BadZipFile, OSError) as exc:
            raise CatalogParseError(
                [(None, f"Поврежденный ZIP-архив .xlsx: {exc}")]
            ) from exc

        if total_uncompressed > self._max_uncompressed_bytes:
            raise CatalogFileTooLargeError(
                "Суммарный распакованный размер архива .xlsx превышает допустимый лимит "
                f"({self._max_uncompressed_bytes} байт)."
            )

        stream.seek(0)

    def _parse_worksheet(self, worksheet: Any) -> list[CatalogItem]:
        rows_iter = enumerate(worksheet.iter_rows(values_only=True), start=1)

        header_row_idx: int | None = None
        col_map: dict[str, int] = {}
        for row_idx, row in rows_iter:
            if self._is_empty_row(row):
                continue
            header_row_idx = row_idx
            col_map = self._extract_header_map(row, row_idx)
            break

        if header_row_idx is None:
            raise CatalogParseError([(None, "Лист .xlsx не содержит строки заголовков.")])

        items: list[CatalogItem] = []
        errors: list[RowError] = []

        for row_idx, row in rows_iter:
            if self._is_empty_row(row):
                continue

            row_errors: list[RowError] = []

            raw_date = self._cell(row, col_map["date"])
            parsed_date = self._parse_date(raw_date)
            if parsed_date is None:
                row_errors.append(
                    (
                        row_idx,
                        "Некорректная дата в колонке date (ожидается YYYY-MM-DD).",
                    )
                )

            raw_price = self._cell(row, col_map["price"])
            parsed_price = self._parse_price(raw_price)
            if parsed_price is None:
                row_errors.append(
                    (row_idx, "Некорректное числовое значение в колонке price.")
                )

            if row_errors:
                errors.extend(row_errors)
                continue

            assert parsed_date is not None
            assert parsed_price is not None

            items.append(
                CatalogItem(
                    price_date=parsed_date,
                    category=self._parse_str(self._cell(row, col_map["category"])),
                    sku=self._parse_str(self._cell(row, col_map["sku"])),
                    name=self._parse_str(self._cell(row, col_map["name"])),
                    unit=self._parse_str(self._cell(row, col_map["unit"])),
                    price=parsed_price,
                    source_row=row_idx,
                )
            )

        if errors:
            raise CatalogParseError(errors)

        return items

    def _extract_header_map(
        self, row: tuple[Any, ...], row_idx: int
    ) -> dict[str, int]:
        col_map: dict[str, int] = {}
        duplicates: set[str] = set()

        for col_idx, cell in enumerate(row):
            if cell is None:
                continue
            key = str(cell).strip().lower()
            if key not in _REQUIRED_COLUMNS:
                continue
            if key in col_map:
                duplicates.add(key)
            else:
                col_map[key] = col_idx

        errors: list[RowError] = []
        if duplicates:
            dup_list = ", ".join(sorted(duplicates))
            errors.append((row_idx, f"Дублируются обязательные колонки: {dup_list}."))

        missing = _REQUIRED_COLUMNS - col_map.keys()
        if missing:
            missing_list = ", ".join(sorted(missing))
            errors.append((row_idx, f"Отсутствуют обязательные колонки: {missing_list}."))

        if errors:
            raise CatalogParseError(errors)

        return col_map

    @staticmethod
    def _is_empty_row(row: tuple[Any, ...]) -> bool:
        return all(
            cell is None or (isinstance(cell, str) and not cell.strip())
            for cell in row
        )

    @staticmethod
    def _cell(row: tuple[Any, ...], col_idx: int) -> Any:
        return row[col_idx] if col_idx < len(row) else None

    @staticmethod
    def _parse_date(raw: Any) -> date | None:
        if isinstance(raw, datetime):
            return raw.date()
        if isinstance(raw, date):
            return raw
        if isinstance(raw, str):
            text = raw.strip()
            if not _ISO_DATE_RE.match(text):
                return None
            try:
                return datetime.strptime(text, "%Y-%m-%d").date()
            except ValueError:
                return None
        return None

    @staticmethod
    def _parse_price(raw: Any) -> Decimal | None:
        if raw is None or isinstance(raw, bool):
            return None

        try:
            if isinstance(raw, Decimal):
                value = raw
            elif isinstance(raw, int):
                value = Decimal(raw)
            elif isinstance(raw, float):
                if not math.isfinite(raw):
                    return None
                value = Decimal(str(raw))
            elif isinstance(raw, str):
                cleaned = (
                    raw.strip()
                    .replace(" ", "")
                    .replace("\u00a0", "")
                    .replace("\u202f", "")
                    .replace(",", ".")
                )
                if not cleaned:
                    return None
                value = Decimal(cleaned)
            else:
                return None

            if not value.is_finite():
                return None
            return value.quantize(_PRICE_QUANT, rounding=ROUND_HALF_UP)
        except InvalidOperation:
            return None

    @staticmethod
    def _parse_str(raw: Any) -> str:
        if raw is None:
            return ""
        if isinstance(raw, float) and math.isfinite(raw) and raw.is_integer():
            return str(int(raw))
        return str(raw).strip()
