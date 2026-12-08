"""
Адаптер рендеринга розничного прайс-листа .xlsx на базе openpyxl поверх
build-time мастер-шаблона price_master_template.xlsx (ADR-001, ADR-006).

Контракт шаблона (1-в-1 с web/templates/web/partials/price_table.html):
- маркер {{PRICE_DATE}} в шапке заменяется на DD.MM.YYYY;
- эталонная строка категории содержит {{CATEGORY}};
- эталонная строка товара содержит {{NAME}}, {{UNIT}}, {{PRICE}}.
"""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass
import io
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

from defusedxml import DefusedXmlException
import openpyxl
from openpyxl.cell.cell import Cell
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.worksheet import Worksheet

from core.dto import PriceDocument
from core.exceptions import PriceRenderError
from core.interfaces import IXlsxRenderer

_PRICE_DATE_MARKER = "{{PRICE_DATE}}"
_CATEGORY_MARKER = "{{CATEGORY}}"
_NAME_MARKER = "{{NAME}}"
_UNIT_MARKER = "{{UNIT}}"
_PRICE_MARKER = "{{PRICE}}"
_OTHER_CATEGORY_LABEL = "Прочее"


@dataclass(frozen=True, slots=True)
class _CellStyleSnapshot:
    font: Any
    fill: Any
    border: Any
    alignment: Any
    number_format: str


@dataclass(frozen=True, slots=True)
class _TemplateLayout:
    date_cells: tuple[tuple[int, int, str], ...]
    start_row: int
    cat_col: int
    cat_merge_span: tuple[int, int]
    cat_height: float | None
    cat_styles: dict[int, _CellStyleSnapshot]
    item_cols: dict[str, int]
    item_height: float | None
    item_styles: dict[int, _CellStyleSnapshot]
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


def _set_text_cell(cell: Cell, text: str) -> None:
    cell.value = text
    # Исключает интерпретацию строк, начинающихся с '=', как формул Excel
    cell.data_type = "s"


class OpenpyxlPriceRenderer(IXlsxRenderer):
    """Формирует бинарный .xlsx розничного прайса по маркерному мастер-шаблону."""

    def __init__(self, *, template_path: str | Path) -> None:
        self._template_path = Path(template_path)

    def render(self, document: PriceDocument) -> bytes:
        if not self._template_path.is_file():
            raise PriceRenderError(
                f"Мастер-шаблон прайса не найден: {self._template_path}"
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
            raise PriceRenderError(
                f"Не удалось открыть мастер-шаблон прайса {self._template_path}: {exc}"
            ) from exc

        try:
            worksheet = workbook.active
            if worksheet is None:
                raise PriceRenderError(
                    "Мастер-шаблон прайса не содержит активного листа."
                )

            layout = self._inspect_template(worksheet)
            self._populate_worksheet(worksheet, layout, document)

            buffer = io.BytesIO()
            workbook.save(buffer)
            return buffer.getvalue()
        except PriceRenderError:
            raise
        except Exception as exc:
            raise PriceRenderError(
                f"Ошибка генерации .xlsx прайс-листа: {exc}"
            ) from exc
        finally:
            workbook.close()

    def _inspect_template(self, ws: Worksheet) -> _TemplateLayout:
        date_cells: list[tuple[int, int, str]] = []
        cat_pos: tuple[int, int] | None = None
        item_positions: dict[str, tuple[int, int]] = {}

        for row in ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=ws.max_column):
            for cell in row:
                if not isinstance(cell.value, str):
                    continue
                val = cell.value
                if _PRICE_DATE_MARKER in val:
                    date_cells.append((cell.row, cell.column, val))
                stripped = val.strip()
                if stripped == _CATEGORY_MARKER:
                    if cat_pos is not None:
                        raise PriceRenderError(
                            f"Дублируется маркер {_CATEGORY_MARKER} в шаблоне прайса."
                        )
                    cat_pos = (cell.row, cell.column)
                elif stripped in (_NAME_MARKER, _UNIT_MARKER, _PRICE_MARKER):
                    if stripped in item_positions:
                        raise PriceRenderError(
                            f"Дублируется маркер {stripped} в шаблоне прайса."
                        )
                    item_positions[stripped] = (cell.row, cell.column)

        if not date_cells:
            raise PriceRenderError(
                f"В шаблоне прайса отсутствует обязательный маркер {_PRICE_DATE_MARKER}."
            )
        if cat_pos is None:
            raise PriceRenderError(
                f"В шаблоне прайса отсутствует обязательный маркер {_CATEGORY_MARKER}."
            )

        missing_item = {_NAME_MARKER, _UNIT_MARKER, _PRICE_MARKER} - item_positions.keys()
        if missing_item:
            raise PriceRenderError(
                "В шаблоне прайса отсутствуют маркеры строки товара: "
                + ", ".join(sorted(missing_item))
            )

        item_rows = {pos[0] for pos in item_positions.values()}
        if len(item_rows) != 1:
            raise PriceRenderError(
                "Маркеры строки товара ({{NAME}}, {{UNIT}}, {{PRICE}}) "
                "должны находиться в одной строке шаблона."
            )

        cat_row, cat_col = cat_pos
        item_row = next(iter(item_rows))
        if cat_row == item_row:
            raise PriceRenderError(
                "Маркер категории и маркеры товара не могут располагаться в одной строке."
            )

        max_col = max(
            ws.max_column,
            cat_col,
            *(col for _, col in item_positions.values()),
        )
        cat_merge_span = (cat_col, max_col)
        for merged in ws.merged_cells.ranges:
            if merged.min_row == cat_row and merged.max_row == cat_row:
                cat_merge_span = (merged.min_col, merged.max_col)
                break

        cat_styles = {
            col: _snapshot_cell_style(ws.cell(row=cat_row, column=col))
            for col in range(1, max_col + 1)
        }
        item_styles = {
            col: _snapshot_cell_style(ws.cell(row=item_row, column=col))
            for col in range(1, max_col + 1)
        }

        return _TemplateLayout(
            date_cells=tuple(date_cells),
            start_row=min(cat_row, item_row),
            cat_col=cat_col,
            cat_merge_span=cat_merge_span,
            cat_height=ws.row_dimensions[cat_row].height,
            cat_styles=cat_styles,
            item_cols={marker: col for marker, (_, col) in item_positions.items()},
            item_height=ws.row_dimensions[item_row].height,
            item_styles=item_styles,
            max_col=max_col,
        )

    def _populate_worksheet(
        self,
        ws: Worksheet,
        layout: _TemplateLayout,
        document: PriceDocument,
    ) -> None:
        formatted_date = document.actual_date.strftime("%d.%m.%Y")
        for row_idx, col_idx, raw_text in layout.date_cells:
            _set_text_cell(
                ws.cell(row=row_idx, column=col_idx),
                raw_text.replace(_PRICE_DATE_MARKER, formatted_date),
            )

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

        current_row = layout.start_row
        groups_count = len(document.groups)

        for group_idx, group in enumerate(document.groups):
            # Паритет 1-в-1 с web/templates/web/partials/price_table.html
            header_label: str | None = None
            if group.category:
                header_label = group.category
            elif group_idx == groups_count - 1 and groups_count > 1:
                header_label = _OTHER_CATEGORY_LABEL

            if header_label is not None:
                if layout.cat_height is not None:
                    ws.row_dimensions[current_row].height = layout.cat_height
                for col_idx in range(1, layout.max_col + 1):
                    _apply_style(
                        ws.cell(row=current_row, column=col_idx),
                        layout.cat_styles[col_idx],
                    )
                _set_text_cell(
                    ws.cell(row=current_row, column=layout.cat_col),
                    header_label,
                )
                merge_start, merge_end = layout.cat_merge_span
                if merge_end > merge_start:
                    ws.merge_cells(
                        start_row=current_row,
                        start_column=merge_start,
                        end_row=current_row,
                        end_column=merge_end,
                    )
                current_row += 1

            for item in group.items:
                if layout.item_height is not None:
                    ws.row_dimensions[current_row].height = layout.item_height
                for col_idx in range(1, layout.max_col + 1):
                    _apply_style(
                        ws.cell(row=current_row, column=col_idx),
                        layout.item_styles[col_idx],
                    )
                _set_text_cell(
                    ws.cell(row=current_row, column=layout.item_cols[_NAME_MARKER]),
                    item.name,
                )
                _set_text_cell(
                    ws.cell(row=current_row, column=layout.item_cols[_UNIT_MARKER]),
                    item.unit,
                )
                price_cell = ws.cell(
                    row=current_row,
                    column=layout.item_cols[_PRICE_MARKER],
                )
                price_cell.value = item.price
                current_row += 1