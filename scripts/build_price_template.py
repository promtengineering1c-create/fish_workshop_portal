"""
Генератор эталонного мастер-шаблона assets/templates_xlsx/price_master_template.xlsx
(1-в-1 с web/templates/web/partials/price_table.html, ADR-006).

Запуск: uv run python scripts/build_price_template.py
"""

from __future__ import annotations

from copy import copy
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

DEFAULT_OUTPUT = (
    Path(__file__).resolve().parent.parent
    / "assets"
    / "templates_xlsx"
    / "price_master_template.xlsx"
)


def build_price_master_template(output_path: Path = DEFAULT_OUTPUT) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Прайс-лист"

    ws.views.sheetView[0].showGridLines = True
    ws.page_setup.orientation = ws.ORIENTATION_PORTRAIT
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.page_margins.left = 0.5
    ws.page_margins.right = 0.5
    ws.page_margins.top = 0.6
    ws.page_margins.bottom = 0.6

    navy_dark = "1B365D"
    slate_sub = "334E68"
    cat_fill_hex = "E6EEF5"
    border_hex = "CBD5E1"
    muted_text = "475569"

    thin_side = Side(style="thin", color=border_hex)
    header_bottom = Side(style="medium", color=navy_dark)
    cell_border = Border(
        left=thin_side, right=thin_side, top=thin_side, bottom=thin_side
    )
    header_border = Border(
        left=thin_side, right=thin_side, top=thin_side, bottom=header_bottom
    )

    ws.column_dimensions["A"].width = 58
    ws.column_dimensions["B"].width = 12
    ws.column_dimensions["C"].width = 16

    ws.merge_cells("A1:C1")
    ws["A1"] = "УРАЛЬСКАЯ РЫБА (ИП Зайцев К.В.)"
    ws["A1"].font = Font(name="Calibri", size=15, bold=True, color="FFFFFF")
    ws["A1"].fill = PatternFill(fill_type="solid", fgColor=navy_dark)
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:C2")
    ws["A2"] = (
        "Цех рыбопереработки в Нижнем Тагиле — "
        "солёная и копчёная рыба напрямую от производителя"
    )
    ws["A2"].font = Font(name="Calibri", size=10, italic=True, color=slate_sub)
    ws["A2"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 20

    ws.merge_cells("A3:C3")
    ws["A3"] = (
        "Магазин: Нижний Тагил, ул. Газетная, д. 95 (рядом с «Монеткой») | "
        "https://uralsfish.ru"
    )
    ws["A3"].font = Font(name="Calibri", size=10, color=muted_text)
    ws["A3"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[3].height = 20

    ws.merge_cells("A4:C4")
    ws["A4"] = "Актуально на {{PRICE_DATE}}"
    ws["A4"].font = Font(name="Calibri", size=10, bold=True, color=navy_dark)
    ws["A4"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[4].height = 20

    ws.row_dimensions[5].height = 8

    ws.row_dimensions[6].height = 24
    for coord, title, horiz in (
        ("A6", "Наименование", "left"),
        ("B6", "Ед.", "center"),
        ("C6", "Цена, ₽", "right"),
    ):
        cell = ws[coord]
        cell.value = title
        cell.font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        cell.fill = PatternFill(fill_type="solid", fgColor=slate_sub)
        cell.alignment = Alignment(horizontal=horiz, vertical="center")
        cell.border = copy(header_border)

    ws.freeze_panes = "A7"
    ws.print_title_rows = "1:6"

    ws.merge_cells("A7:C7")
    ws.row_dimensions[7].height = 22
    cat_fill = PatternFill(fill_type="solid", fgColor=cat_fill_hex)
    cat_font = Font(name="Calibri", size=11, bold=True, color=navy_dark)
    for col_idx in range(1, 4):
        cell = ws.cell(row=7, column=col_idx)
        cell.fill = copy(cat_fill)
        cell.font = copy(cat_font)
        cell.border = copy(cell_border)
        cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws["A7"].value = "{{CATEGORY}}"

    ws.row_dimensions[8].height = 20
    item_font = Font(name="Calibri", size=10, color="0F172A")

    ws["A8"].value = "{{NAME}}"
    ws["A8"].font = copy(item_font)
    ws["A8"].alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    ws["A8"].border = copy(cell_border)

    ws["B8"].value = "{{UNIT}}"
    ws["B8"].font = copy(item_font)
    ws["B8"].alignment = Alignment(horizontal="center", vertical="center")
    ws["B8"].border = copy(cell_border)

    ws["C8"].value = "{{PRICE}}"
    ws["C8"].font = copy(item_font)
    ws["C8"].alignment = Alignment(horizontal="right", vertical="center")
    ws["C8"].number_format = "#,##0.00"
    ws["C8"].border = copy(cell_border)

    wb.save(output_path)
    wb.close()
    return output_path


if __name__ == "__main__":
    result = build_price_master_template()
    print(f"Template saved: {result}")