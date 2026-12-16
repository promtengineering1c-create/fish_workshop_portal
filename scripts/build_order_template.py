"""
Генератор эталонного build-time шаблона assets/templates_xlsx/order_template.xlsx (ADR-006).
Запуск из корня проекта: uv run python scripts/build_order_template.py
"""

from __future__ import annotations

from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

BASE_DIR = Path(__file__).resolve().parent.parent
OUTPUT_PATH = BASE_DIR / "assets" / "templates_xlsx" / "order_template.xlsx"


def build_template(output_path: Path = OUTPUT_PATH) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Заявка"

    thin_side = Side(style="thin", color="D0D7DE")
    med_bottom = Side(style="medium", color="1F4E78")
    cell_border = Border(
        left=thin_side, right=thin_side, top=thin_side, bottom=thin_side
    )
    total_border = Border(top=med_bottom, bottom=med_bottom)

    label_font = Font(name="Calibri", size=11, bold=True, color="1F2937")
    value_font = Font(name="Calibri", size=11, color="111827")
    table_header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    total_font = Font(name="Calibri", size=11, bold=True, color="111827")

    header_fill = PatternFill(
        start_color="1F4E78", end_color="1F4E78", fill_type="solid"
    )
    editable_fill = PatternFill(
        start_color="FFFBEB", end_color="FFFBEB", fill_type="solid"
    )
    total_fill = PatternFill(
        start_color="F3F4F6", end_color="F3F4F6", fill_type="solid"
    )

    # Строка 1 (скрыта): карта технических колонок для OpenpyxlOrderFactParser
    ws["B1"] = "meta_value"
    ws["G1"] = "qty_fact"
    ws["H1"] = "price"
    ws["J1"] = "line_id"
    ws.row_dimensions[1].hidden = True

    # Строки 2-9: блок реквизитов заявки (без merge, чтобы read_only-парсер читал линейно)
    meta_rows = [
        (2, "Заявка №", "{{ORDER_ID}}", "meta:order_id", "0", False),
        (3, "Ревизия", "{{BASE_REVISION}}", "meta:base_revision", "0", False),
        (
            4,
            "Ожидаемая доставка",
            "{{DELIVERY_EXPECTED_AT}}",
            "meta:delivery_expected_at",
            "DD.MM.YYYY HH:MM",
            True,
        ),
        (5, "Статус", "{{STATUS}}", None, "@", False),
        (6, "Клиент (Email)", "{{CLIENT_EMAIL}}", None, "@", False),
        (7, "Телефон", "{{CLIENT_PHONE}}", None, "@", False),
        (8, "Оформлена", "{{SUBMITTED_AT}}", None, "DD.MM.YYYY HH:MM", False),
        (9, "Черновик", "{{DRAFT_NAME}}", None, "@", False),
    ]
    for row_idx, label, marker, tech_key, num_fmt, is_editable in meta_rows:
        label_cell = ws.cell(row=row_idx, column=1, value=label)
        label_cell.font = label_font
        label_cell.alignment = Alignment(horizontal="left", vertical="center")

        val_cell = ws.cell(row=row_idx, column=2, value=marker)
        val_cell.font = value_font
        val_cell.number_format = num_fmt
        val_cell.alignment = Alignment(horizontal="left", vertical="center")
        if is_editable:
            val_cell.fill = editable_fill
            val_cell.border = cell_border

        if tech_key is not None:
            ws.cell(row=row_idx, column=10, value=tech_key)

    # Строка 11: заголовки таблицы позиций
    headers = [
        (1, "№", "center"),
        (2, "Категория", "left"),
        (3, "Артикул", "left"),
        (4, "Наименование", "left"),
        (5, "Ед.", "center"),
        (6, "Запрошено", "right"),
        (7, "Факт", "right"),
        (8, "Цена, ₽", "right"),
        (9, "Сумма, ₽", "right"),
        (10, "meta:table_header", "left"),
    ]
    ws.row_dimensions[11].height = 24
    for col_idx, title, h_align in headers:
        cell = ws.cell(row=11, column=col_idx, value=title)
        cell.font = table_header_font
        cell.fill = header_fill
        cell.alignment = Alignment(
            horizontal=h_align, vertical="center", wrap_text=True
        )
        cell.border = cell_border

    # Строка 12: эталонная строка позиции
    item_cells = [
        (1, "{{ROW_NUM}}", "0", "center", False),
        (2, "{{CATEGORY}}", "@", "left", False),
        (3, "{{SKU}}", "@", "left", False),
        (4, "{{NAME}}", "@", "left", False),
        (5, "{{UNIT}}", "@", "center", False),
        (6, "{{QTY_REQUESTED}}", "0.###", "right", False),
        (7, "{{QTY_FACT}}", "0.###", "right", True),
        (8, "{{PRICE}}", "#,##0.00", "right", True),
        (9, "{{LINE_TOTAL}}", "#,##0.00", "right", False),
        (10, "{{LINE_ID}}", "@", "left", False),
    ]
    ws.row_dimensions[12].height = 20
    for col_idx, marker, num_fmt, h_align, is_editable in item_cells:
        cell = ws.cell(row=12, column=col_idx, value=marker)
        cell.font = value_font
        cell.number_format = num_fmt
        cell.alignment = Alignment(horizontal=h_align, vertical="center")
        cell.border = cell_border
        if is_editable:
            cell.fill = editable_fill

    # Строка 13: эталонная строка итога
    ws.row_dimensions[13].height = 22
    for col_idx in range(1, 10):
        cell = ws.cell(row=13, column=col_idx)
        cell.fill = total_fill
        cell.border = total_border
        cell.font = total_font

    total_label = ws.cell(row=13, column=8, value="Итого:")
    total_label.alignment = Alignment(horizontal="right", vertical="center")

    total_val = ws.cell(row=13, column=9, value="{{TOTAL_AMOUNT}}")
    total_val.number_format = "#,##0.00"
    total_val.alignment = Alignment(horizontal="right", vertical="center")

    ws.cell(row=13, column=10, value="meta:total")

    # Ширины колонок и скрытие служебной колонки J
    column_widths = {
        "A": 22,
        "B": 24,
        "C": 16,
        "D": 42,
        "E": 8,
        "F": 13,
        "G": 13,
        "H": 14,
        "I": 15,
        "J": 38,
    }
    for col_letter, width in column_widths.items():
        ws.column_dimensions[col_letter].width = width
    ws.column_dimensions["J"].hidden = True

    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_path)
    wb.close()
    return output_path


if __name__ == "__main__":
    path = build_template()
    print(f"Generated: {path}")