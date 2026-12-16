"""
Адаптер обратной загрузки факта, цен и ожидаемой доставки по B2C-заявке из .xlsx
на базе openpyxl в потоковом режиме read_only=True, data_only=True (ADR-006).

Изолирует формат-специфичные проверки (ZIP-сигнатура PK\\x03\\x04, лимит распаковки,
разбор скрытых технических ключей, парсинг дат и чисел с ROUND_HALF_UP) от OrderService.
Наименования, qty_requested и кэш формул Excel игнорируются.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import math
from typing import Any, BinaryIO
from uuid import UUID
import xml.etree.ElementTree as ET
import zipfile

from defusedxml import DefusedXmlException
from django.utils import timezone
import openpyxl
from openpyxl.utils.exceptions import InvalidFileException

from core.dto import OrderFactLineData, OrderFactUpdateData
from core.exceptions import (
    OrderFactFileTooLargeError,
    OrderFactParseError,
    RowError,
)
from core.interfaces import IOrderFactXlsxParser

_ZIP_MAGIC = b"PK\x03\x04"
_REQUIRED_COLUMN_KEYS: frozenset[str] = frozenset(
    {"meta_value", "qty_fact", "price", "line_id"}
)
_META_ORDER_ID = "meta:order_id"
_META_BASE_REVISION = "meta:base_revision"
_META_DELIVERY_EXPECTED_AT = "meta:delivery_expected_at"
_META_TABLE_HEADER = "meta:table_header"
_META_TOTAL = "meta:total"

_QTY_QUANT = Decimal("0.001")
_PRICE_QUANT = Decimal("0.01")
_DELIVERY_INPUT_FORMATS: tuple[str, ...] = (
    "%d.%m.%Y %H:%M",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%d %H:%M:%S",
)


class OpenpyxlOrderFactParser(IOrderFactXlsxParser):
    """Читает order_id, base_revision, delivery_expected_at и строки (line_id, qty_fact, price)."""

    def __init__(self, *, max_uncompressed_bytes: int) -> None:
        if max_uncompressed_bytes <= 0:
            raise ValueError("max_uncompressed_bytes должен быть положительным.")
        self._max_uncompressed_bytes = max_uncompressed_bytes

    def parse(self, stream: BinaryIO) -> OrderFactUpdateData:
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
            raise OrderFactParseError(
                [(None, f"Не удалось открыть файл .xlsx: {exc}")]
            ) from exc

        try:
            worksheet = workbook.active
            if worksheet is None:
                raise OrderFactParseError([(None, "Книга .xlsx не содержит листов.")])
            return self._parse_worksheet(worksheet)
        except (
            DefusedXmlException,
            ET.ParseError,
            zipfile.BadZipFile,
            KeyError,
            ValueError,
            OSError,
        ) as exc:
            raise OrderFactParseError(
                [(None, f"Ошибка чтения содержимого листа .xlsx: {exc}")]
            ) from exc
        finally:
            workbook.close()

    def _validate_zip_envelope(self, stream: BinaryIO) -> None:
        if not stream.seekable():
            raise OrderFactParseError(
                [(None, "Поток файла .xlsx не поддерживает позиционирование (seek).")]
            )

        stream.seek(0)
        magic = stream.read(len(_ZIP_MAGIC))
        if magic != _ZIP_MAGIC:
            raise OrderFactParseError(
                [(None, "Файл не является корректным архивом .xlsx (неверная сигнатура).")]
            )

        stream.seek(0)
        try:
            with zipfile.ZipFile(stream, "r") as zf:
                total_uncompressed = sum(info.file_size for info in zf.infolist())
        except (zipfile.BadZipFile, OSError) as exc:
            raise OrderFactParseError(
                [(None, f"Поврежденный ZIP-архив .xlsx: {exc}")]
            ) from exc

        if total_uncompressed > self._max_uncompressed_bytes:
            raise OrderFactFileTooLargeError(
                "Суммарный распакованный размер архива .xlsx превышает допустимый лимит "
                f"({self._max_uncompressed_bytes} байт)."
            )

        stream.seek(0)

    def _parse_worksheet(self, worksheet: Any) -> OrderFactUpdateData:
        rows_iter = enumerate(worksheet.iter_rows(values_only=True), start=1)

        try:
            first_row_idx, first_row = next(rows_iter)
        except StopIteration:
            raise OrderFactParseError([(None, "Лист .xlsx пуст.")]) from None

        col_map = self._extract_column_map(first_row, first_row_idx)

        order_id: int | None = None
        base_revision: int | None = None
        delivery_expected_at: datetime | None = None
        seen_meta_keys: set[str] = set()

        saw_table_header = False
        saw_total = False
        items: list[OrderFactLineData] = []
        errors: list[RowError] = []

        for row_idx, row in rows_iter:
            tech_raw = self._cell(row, col_map["line_id"])
            tech_key = tech_raw.strip() if isinstance(tech_raw, str) else ""

            if not saw_table_header:
                if tech_key == _META_TABLE_HEADER:
                    saw_table_header = True
                    continue

                if tech_key in (
                    _META_ORDER_ID,
                    _META_BASE_REVISION,
                    _META_DELIVERY_EXPECTED_AT,
                ):
                    if tech_key in seen_meta_keys:
                        errors.append(
                            (
                                row_idx,
                                f"Дублируется служебный ключ шапки {tech_key}.",
                            )
                        )
                        continue
                    seen_meta_keys.add(tech_key)
                    meta_val = self._cell(row, col_map["meta_value"])

                    if tech_key == _META_ORDER_ID:
                        parsed_id = self._parse_positive_int(meta_val)
                        if parsed_id is None:
                            errors.append(
                                (
                                    row_idx,
                                    "Некорректный ID заявки (order_id): ожидается целое число >= 1.",
                                )
                            )
                        else:
                            order_id = parsed_id
                    elif tech_key == _META_BASE_REVISION:
                        parsed_rev = self._parse_positive_int(meta_val)
                        if parsed_rev is None:
                            errors.append(
                                (
                                    row_idx,
                                    "Некорректная ревизия заявки (base_revision): ожидается целое число >= 1.",
                                )
                            )
                        else:
                            base_revision = parsed_rev
                    elif tech_key == _META_DELIVERY_EXPECTED_AT:
                        parsed_dt, ok = self._parse_delivery_datetime(meta_val)
                        if not ok:
                            errors.append(
                                (
                                    row_idx,
                                    "Некорректные дата и время доставки "
                                    "(ожидается ДД.ММ.ГГГГ ЧЧ:ММ или YYYY-MM-DD HH:MM).",
                                )
                            )
                        else:
                            delivery_expected_at = parsed_dt
                continue

            if not saw_total:
                if tech_key == _META_TOTAL:
                    saw_total = True
                    continue
                if self._is_empty_row(row):
                    continue

                row_errors: list[RowError] = []

                parsed_line_id = self._parse_uuid(tech_raw)
                if parsed_line_id is None:
                    row_errors.append(
                        (
                            row_idx,
                            "Отсутствует или некорректен идентификатор строки line_id.",
                        )
                    )

                parsed_qty = self._parse_decimal(
                    self._cell(row, col_map["qty_fact"]),
                    quant=_QTY_QUANT,
                )
                if parsed_qty is None:
                    row_errors.append(
                        (
                            row_idx,
                            "Некорректное числовое значение в колонке «Факт».",
                        )
                    )

                parsed_price = self._parse_decimal(
                    self._cell(row, col_map["price"]),
                    quant=_PRICE_QUANT,
                )
                if parsed_price is None:
                    row_errors.append(
                        (
                            row_idx,
                            "Некорректное числовое значение в колонке «Цена».",
                        )
                    )

                if row_errors:
                    errors.extend(row_errors)
                    continue

                assert parsed_line_id is not None
                assert parsed_qty is not None
                assert parsed_price is not None

                items.append(
                    OrderFactLineData(
                        line_id=parsed_line_id,
                        qty_fact=parsed_qty,
                        price=parsed_price,
                        source_row=row_idx,
                    )
                )
                continue

            # После строки «Итого» служебная колонка line_id должна быть пустой
            if tech_raw is not None and (not isinstance(tech_raw, str) or tech_raw.strip()):
                errors.append(
                    (
                        row_idx,
                        "Обнаружены лишние данные в служебной колонке ниже строки «Итого».",
                    )
                )

        if _META_ORDER_ID not in seen_meta_keys:
            errors.append(
                (None, "В шапке файла отсутствует обязательное поле order_id.")
            )
        if _META_BASE_REVISION not in seen_meta_keys:
            errors.append(
                (None, "В шапке файла отсутствует обязательное поле base_revision.")
            )
        if not saw_table_header:
            errors.append(
                (
                    None,
                    "В файле отсутствует маркер заголовка таблицы позиций (meta:table_header).",
                )
            )
        elif not saw_total:
            errors.append(
                (
                    None,
                    "В файле отсутствует маркер строки «Итого» (meta:total).",
                )
            )

        if errors:
            raise OrderFactParseError(errors)

        assert order_id is not None
        assert base_revision is not None
        return OrderFactUpdateData(
            order_id=order_id,
            base_revision=base_revision,
            delivery_expected_at=delivery_expected_at,
            items=tuple(items),
        )

    def _extract_column_map(
        self,
        row: tuple[Any, ...],
        row_idx: int,
    ) -> dict[str, int]:
        col_map: dict[str, int] = {}
        duplicates: set[str] = set()

        for col_idx, cell in enumerate(row):
            if not isinstance(cell, str):
                continue
            key = cell.strip()
            if key not in _REQUIRED_COLUMN_KEYS:
                continue
            if key in col_map:
                duplicates.add(key)
            else:
                col_map[key] = col_idx

        errors: list[RowError] = []
        if duplicates:
            errors.append(
                (
                    row_idx,
                    "Дублируются технические ключи колонок: "
                    + ", ".join(sorted(duplicates))
                    + ".",
                )
            )

        missing = _REQUIRED_COLUMN_KEYS - col_map.keys()
        if missing:
            errors.append(
                (
                    row_idx,
                    "Поврежден шаблон заявки — в служебной строке 1 отсутствуют ключи: "
                    + ", ".join(sorted(missing))
                    + ".",
                )
            )

        if errors:
            raise OrderFactParseError(errors)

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
    def _parse_positive_int(raw: Any) -> int | None:
        if raw is None or isinstance(raw, bool):
            return None
        if isinstance(raw, int):
            return raw if raw >= 1 else None
        if isinstance(raw, float):
            if math.isfinite(raw) and raw.is_integer():
                val = int(raw)
                return val if val >= 1 else None
            return None
        if isinstance(raw, str):
            text = raw.strip()
            if text.isdigit():
                val = int(text)
                return val if val >= 1 else None
        return None

    @staticmethod
    def _parse_uuid(raw: Any) -> UUID | None:
        if raw is None:
            return None
        text = str(raw).strip()
        if not text:
            return None
        try:
            return UUID(text)
        except ValueError:
            return None

    @staticmethod
    def _parse_delivery_datetime(raw: Any) -> tuple[datetime | None, bool]:
        if raw is None:
            return None, True
        if isinstance(raw, datetime):
            if timezone.is_naive(raw):
                return timezone.make_aware(raw, timezone.get_current_timezone()), True
            return raw, True
        if isinstance(raw, date):
            # Голая дата без времени отклоняется, чтобы не подставлять молча 00:00
            return None, False
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                return None, True
            for fmt in _DELIVERY_INPUT_FORMATS:
                try:
                    parsed = datetime.strptime(text, fmt)
                except ValueError:
                    continue
                return (
                    timezone.make_aware(parsed, timezone.get_current_timezone()),
                    True,
                )
            return None, False
        return None, False

    @staticmethod
    def _parse_decimal(raw: Any, *, quant: Decimal) -> Decimal | None:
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
            return value.quantize(quant, rounding=ROUND_HALF_UP)
        except InvalidOperation:
            return None