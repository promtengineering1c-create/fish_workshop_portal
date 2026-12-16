"""
Адаптер рендеринга round-trip бланка B2C-заявки .xlsx на базе openpyxl поверх
build-time мастер-шаблона order_template.xlsx (ADR-006).

Контракт шаблона:
- скрытая строка 1: карта технических колонок (meta_value, qty_fact, price, line_id);
- скрытая колонка line_id: ключи шапки (meta:order_id, meta:base_revision,
  meta:delivery_expected_at), маркер заголовка (meta:table_header), UUID строк и meta:total;
- маркеры шапки: {{ORDER_ID}}, {{BASE_REVISION}}, {{DELIVERY_EXPECTED_AT}},
  {{STATUS}}, {{CLIENT_EMAIL}}, {{CLIENT_PHONE}}, {{SUBMITTED_AT}}, {{DRAFT_NAME}};
- эталонная строка позиции: {{ROW_NUM}}, {{CATEGORY}}, {{SKU}}, {{NAME}}, {{UNIT}},
  {{QTY_REQUESTED}}, {{QTY_FACT}}, {{PRICE}}, {{LINE_TOTAL}}, {{LINE_ID}};
- эталонная строка итога: {{TOTAL_AMOUNT}} и meta:total.
"""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import io
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

from defusedxml import DefusedXmlException
from django.utils import timezone
import openpyxl
from openpyxl.cell.cell import Cell
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.worksheet import Worksheet

from core.dto import OrderXlsxDocument
from core.exceptions import OrderRenderError
from core.interfaces import IOrderXlsxRenderer

_ORDER_ID_MARKER = "{{ORDER_ID}}"
_BASE_REVISION_MARKER = "{{BASE_REVISION}}"
_DELIVERY_EXPECTED_AT_MARKER = "{{DELIVERY_EXPECTED_AT}}"
_STATUS_MARKER = "{{STATUS}}"
_CLIENT_EMAIL_MARKER = "{{CLIENT_EMAIL}}"
_CLIENT_PHONE_MARKER = "{{CLIENT_PHONE}}"
_SUBMITTED_AT_MARKER = "{{SUBMITTED_AT}}"
_DRAFT_NAME_MARKER = "{{DRAFT_NAME}}"

_HEADER_MARKERS: frozenset[str] = frozenset(
    {
        _ORDER_ID_MARKER,
        _BASE_REVISION_MARKER,
        _DELIVERY_EXPECTED_AT_MARKER,
        _STATUS_MARKER,
        _CLIENT_EMAIL_MARKER,
        _CLIENT_PHONE_MARKER,
        _SUBMITTED_AT_MARKER,
        _DRAFT_NAME_MARKER,
    }
)

_ROW_NUM_MARKER = "{{ROW_NUM}}"
_CATEGORY_MARKER = "{{CATEGORY}}"
_SKU_MARKER = "{{SKU}}"
_NAME_MARKER = "{{NAME}}"
_UNIT_MARKER = "{{UNIT}}"
_QTY_REQUESTED_MARKER = "{{QTY_REQUESTED}}"
_QTY_FACT_MARKER = "{{QTY_FACT}}"
_PRICE_MARKER = "{{PRICE}}"
_LINE_TOTAL_MARKER = "{{LINE_TOTAL}}"
_LINE_ID_MARKER = "{{LINE_ID}}"

_ITEM_MARKERS: frozenset[str] = frozenset(
    {
        _ROW_NUM_MARKER,
        _CATEGORY_MARKER,
        _SKU_MARKER,
        _NAME_MARKER,
        _UNIT_MARKER,
        _QTY_REQUESTED_MARKER,
        _QTY_FACT_MARKER,
        _PRICE_MARKER,
        _LINE_TOTAL_MARKER,
        _LINE_ID_MARKER,
    }
)

_TOTAL_AMOUNT_MARKER = "{{TOTAL_AMOUNT}}"
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")
_ZERO_MONEY = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class _CellStyleSnapshot:
    font: Any
    fill: Any
    border: Any
    alignment: Any
    number_format: str


@dataclass(frozen=True, slots=True)
class _OrderTemplateLayout:
    header_cells: dict[str, tuple[int, int]]
    start_row: int
    item_cols: dict[str, int]
    item_height: float | None
    item_styles: dict[int, _CellStyleSnapshot]
    total_col: int
    total_height: float | None
    total_styles: dict[int, _CellStyleSnapshot]
    total_static_values: dict[int, Any]
    max_col: int


def _snapshot_cell_style(cell: Cell) -> _CellStyleSnapshot:
    return _CellStyleSnapshot(
        font=copy(cell.font),
        fill=copy(cell.fill),
        border=copy(cell.border),
        alignment=copy(cell.alignment),
        number_format=cell.number_format,
    )


def _apply_style(cell: Cell, snap: _CellStyleSnapshot) -> None:
    cell.font = copy(snap.font)
    cell.fill = copy(snap.fill)
    cell.border = copy(snap.border)
    cell.alignment = copy(snap.alignment)
    cell.number_format = snap.number_format


def _set_safe_text_cell(cell: Cell, text: str) -> None:
    """Экранирует пользовательские строки от Formula Injection в Excel (ADR-006)."""
    safe_text = f"'{text}" if text.startswith(_FORMULA_PREFIXES) else text
    cell.value = safe_text
    cell.data_type = "s"


def _set_raw_text_cell(cell: Cell, text: str) -> None:
    cell.value = text
    cell.data_type = "s"


def _to_excel_naive_local(dt: datetime) -> datetime:
    if timezone.is_aware(dt):
        return timezone.localtime(dt).replace(tzinfo=None)
    return dt


class OpenpyxlOrderRenderer(IOrderXlsxRenderer):
    """Формирует бинарный .xlsx бланк B2C-заявки строго в памяти (BytesIO)."""

    def __init__(self, *, template_path: str | Path) -> None:
        self._template_path = Path(template_path)

    def render(self, document: OrderXlsxDocument) -> bytes:
        if not self._template_path.is_file():
            raise OrderRenderError(
                f"Мастер-шаблон заявки не найден: {self._template_path}"
            )

        try:
            workbook = openpyxl.load_workbook(self._template_path)
        except (
            InvalidFileException,
            zipfile.BadZipFile,
            DefusedXmlException,
            ET.ParseError,
            KeyError,
            ValueError,
            OSError,
        ) as exc:
            raise OrderRenderError(
                f"Не удалось открыть мастер-шаблон заявки {self._template_path}: {exc}"
            ) from exc

        try:
            worksheet = workbook.active
            if worksheet is None:
                raise OrderRenderError(
                    "Мастер-шаблон заявки не содержит активного листа."
                )

            layout = self._inspect_template(worksheet)
            self._populate_worksheet(worksheet, layout, document)

            buffer = io.BytesIO()
            workbook.save(buffer)
            return buffer.getvalue()
        except OrderRenderError:
            raise
        except Exception as exc:
            raise OrderRenderError(
                f"Ошибка генерации .xlsx бланка заявки: {exc}"
            ) from exc
        finally:
            workbook.close()

    def _inspect_template(self, ws: Worksheet) -> _OrderTemplateLayout:
        header_cells: dict[str, tuple[int, int]] = {}
        item_positions: dict[str, tuple[int, int]] = {}
        total_pos: tuple[int, int] | None = None

        for row in ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=ws.max_column):
            for cell in row:
                if not isinstance(cell.value, str):
                    continue
                stripped = cell.value.strip()
                if stripped in _HEADER_MARKERS:
                    if stripped in header_cells:
                        raise OrderRenderError(
                            f"Дублируется маркер шапки {stripped} в шаблоне заявки."
                        )
                    header_cells[stripped] = (cell.row, cell.column)
                elif stripped in _ITEM_MARKERS:
                    if stripped in item_positions:
                        raise OrderRenderError(
                            f"Дублируется маркер позиции {stripped} в шаблоне заявки."
                        )
                    item_positions[stripped] = (cell.row, cell.column)
                elif stripped == _TOTAL_AMOUNT_MARKER:
                    if total_pos is not None:
                        raise OrderRenderError(
                            f"Дублируется маркер {_TOTAL_AMOUNT_MARKER} в шаблоне заявки."
                        )
                    total_pos = (cell.row, cell.column)

        missing_header = _HEADER_MARKERS - header_cells.keys()
        if missing_header:
            raise OrderRenderError(
                "В шаблоне заявки отсутствуют маркеры шапки: "
                + ", ".join(sorted(missing_header))
            )

        missing_items = _ITEM_MARKERS - item_positions.keys()
        if missing_items:
            raise OrderRenderError(
                "В шаблоне заявки отсутствуют маркеры строки позиции: "
                + ", ".join(sorted(missing_items))
            )

        if total_pos is None:
            raise OrderRenderError(
                f"В шаблоне заявки отсутствует обязательный маркер {_TOTAL_AMOUNT_MARKER}."
            )

        item_rows = {pos[0] for pos in item_positions.values()}
        if len(item_rows) != 1:
            raise OrderRenderError(
                "Все маркеры строки позиции должны находиться в одной строке шаблона."
            )

        item_row = next(iter(item_rows))
        total_row, total_col = total_pos
        if total_row <= item_row:
            raise OrderRenderError(
                "Строка итога ({{TOTAL_AMOUNT}}) должна располагаться ниже эталонной строки позиции."
            )

        header_max_row = max(row_idx for row_idx, _ in header_cells.values())
        if header_max_row >= item_row:
            raise OrderRenderError(
                "Маркеры шапки должны располагаться выше эталонной строки позиции."
            )

        max_col = max(
            ws.max_column,
            total_col,
            *(col for _, col in header_cells.values()),
            *(col for _, col in item_positions.values()),
        )

        item_styles = {
            col: _snapshot_cell_style(ws.cell(row=item_row, column=col))
            for col in range(1, max_col + 1)
        }
        total_styles = {
            col: _snapshot_cell_style(ws.cell(row=total_row, column=col))
            for col in range(1, max_col + 1)
        }
        total_static_values: dict[int, Any] = {}
        for col in range(1, max_col + 1):
            if col == total_col:
                continue
            val = ws.cell(row=total_row, column=col).value
            if val is not None:
                total_static_values[col] = val

        return _OrderTemplateLayout(
            header_cells=header_cells,
            start_row=item_row,
            item_cols={marker: col for marker, (_, col) in item_positions.items()},
            item_height=ws.row_dimensions[item_row].height,
            item_styles=item_styles,
            total_col=total_col,
            total_height=ws.row_dimensions[total_row].height,
            total_styles=total_styles,
            total_static_values=total_static_values,
            max_col=max_col,
        )

    def _populate_worksheet(
        self,
        ws: Worksheet,
        layout: _OrderTemplateLayout,
        document: OrderXlsxDocument,
    ) -> None:
        self._populate_header(ws, layout, document)

        ranges_to_unmerge = [
            str(rng)
            for rng in ws.merged_cells.ranges
            if rng.max_row >= layout.start_row
        ]
        for ref in ranges_to_unmerge:
            ws.unmerge_cells(ref)

        if ws.max_row >= layout.start_row:
            ws.delete_rows(layout.start_row, ws.max_row - layout.start_row + 1)

        for stale_row in [r for r in ws.row_dimensions if r >= layout.start_row]:
            del ws.row_dimensions[stale_row]

        req_col_letter = get_column_letter(layout.item_cols[_QTY_REQUESTED_MARKER])
        fact_col_letter = get_column_letter(layout.item_cols[_QTY_FACT_MARKER])
        price_col_letter = get_column_letter(layout.item_cols[_PRICE_MARKER])
        line_total_col_letter = get_column_letter(layout.item_cols[_LINE_TOTAL_MARKER])

        current_row = layout.start_row
        for idx, item in enumerate(document.items, start=1):
            if layout.item_height is not None:
                ws.row_dimensions[current_row].height = layout.item_height
            for col_idx in range(1, layout.max_col + 1):
                _apply_style(
                    ws.cell(row=current_row, column=col_idx),
                    layout.item_styles[col_idx],
                )

            ws.cell(row=current_row, column=layout.item_cols[_ROW_NUM_MARKER]).value = idx
            _set_safe_text_cell(
                ws.cell(row=current_row, column=layout.item_cols[_CATEGORY_MARKER]),
                item.category,
            )
            _set_safe_text_cell(
                ws.cell(row=current_row, column=layout.item_cols[_SKU_MARKER]),
                item.sku,
            )
            _set_safe_text_cell(
                ws.cell(row=current_row, column=layout.item_cols[_NAME_MARKER]),
                item.name,
            )
            _set_safe_text_cell(
                ws.cell(row=current_row, column=layout.item_cols[_UNIT_MARKER]),
                item.unit,
            )
            ws.cell(
                row=current_row,
                column=layout.item_cols[_QTY_REQUESTED_MARKER],
            ).value = item.qty_requested

            fact_cell = ws.cell(
                row=current_row,
                column=layout.item_cols[_QTY_FACT_MARKER],
            )
            if item.qty_fact is not None:
                fact_cell.value = item.qty_fact
                qty_col_for_formula = fact_col_letter
            elif document.prefill_fact_from_requested:
                fact_cell.value = item.qty_requested
                qty_col_for_formula = fact_col_letter
            else:
                fact_cell.value = None
                qty_col_for_formula = req_col_letter

            ws.cell(
                row=current_row,
                column=layout.item_cols[_PRICE_MARKER],
            ).value = item.price
            ws.cell(
                row=current_row,
                column=layout.item_cols[_LINE_TOTAL_MARKER],
            ).value = (
                f"=ROUND({qty_col_for_formula}{current_row}"
                f"*{price_col_letter}{current_row},2)"
            )
            _set_raw_text_cell(
                ws.cell(row=current_row, column=layout.item_cols[_LINE_ID_MARKER]),
                str(item.line_id),
            )
            current_row += 1

        # Строка «Итого»
        if layout.total_height is not None:
            ws.row_dimensions[current_row].height = layout.total_height
        for col_idx in range(1, layout.max_col + 1):
            _apply_style(
                ws.cell(row=current_row, column=col_idx),
                layout.total_styles[col_idx],
            )
        for col_idx, static_val in layout.total_static_values.items():
            cell = ws.cell(row=current_row, column=col_idx)
            if isinstance(static_val, str):
                _set_raw_text_cell(cell, static_val)
            else:
                cell.value = static_val

        total_cell = ws.cell(row=current_row, column=layout.total_col)
        if document.items:
            first_item_row = layout.start_row
            last_item_row = current_row - 1
            total_cell.value = (
                f"=SUM({line_total_col_letter}{first_item_row}:"
                f"{line_total_col_letter}{last_item_row})"
            )
        else:
            total_cell.value = _ZERO_MONEY

        ws.row_dimensions[1].hidden = True
        line_id_col_letter = get_column_letter(layout.item_cols[_LINE_ID_MARKER])
        ws.column_dimensions[line_id_col_letter].hidden = True

    def _populate_header(
        self,
        ws: Worksheet,
        layout: _OrderTemplateLayout,
        document: OrderXlsxDocument,
    ) -> None:
        ws.cell(*layout.header_cells[_ORDER_ID_MARKER]).value = document.order_id
        ws.cell(*layout.header_cells[_BASE_REVISION_MARKER]).value = (
            document.base_revision
        )

        delivery_cell = ws.cell(*layout.header_cells[_DELIVERY_EXPECTED_AT_MARKER])
        delivery_cell.value = (
            _to_excel_naive_local(document.delivery_expected_at)
            if document.delivery_expected_at is not None
            else None
        )

        submitted_cell = ws.cell(*layout.header_cells[_SUBMITTED_AT_MARKER])
        submitted_cell.value = (
            _to_excel_naive_local(document.submitted_at)
            if document.submitted_at is not None
            else None
        )

        _set_safe_text_cell(
            ws.cell(*layout.header_cells[_STATUS_MARKER]),
            document.status_label,
        )
        _set_safe_text_cell(
            ws.cell(*layout.header_cells[_CLIENT_EMAIL_MARKER]),
            document.client_email,
        )
        _set_safe_text_cell(
            ws.cell(*layout.header_cells[_CLIENT_PHONE_MARKER]),
            document.client_phone,
        )
        _set_safe_text_cell(
            ws.cell(*layout.header_cells[_DRAFT_NAME_MARKER]),
            document.draft_name,
        )