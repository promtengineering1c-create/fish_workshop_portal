"""
Тесты адаптера OpenpyxlPriceRenderer и инварианта безопасности openpyxl (ADR-001, ADR-006).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import io
from pathlib import Path

from django.conf import settings
import openpyxl
import openpyxl.xml
import pytest

from core.dto import CatalogGroup, CatalogItem, PriceDocument
from core.exceptions import PriceRenderError
from integrations.xlsx.openpyxl_renderer import OpenpyxlPriceRenderer


def _item(
    name: str,
    *,
    category: str = "",
    sku: str = "SKU-1",
    unit: str = "кг",
    price: str = "100.00",
    price_date: date = date(2026, 12, 7),
) -> CatalogItem:
    return CatalogItem(
        price_date=price_date,
        category=category,
        sku=sku,
        name=name,
        unit=unit,
        price=Decimal(price),
    )


def test_openpyxl_security_invariant() -> None:
    assert openpyxl.xml.DEFUSEDXML is True
    assert openpyxl.xml.LXML is False


def test_render_categories_and_trailing_other_group() -> None:
    renderer = OpenpyxlPriceRenderer(template_path=settings.PRICE_TEMPLATE_PATH)
    document = PriceDocument(
        actual_date=date(2026, 12, 7),
        groups=(
            CatalogGroup(
                category="Холодного копчения",
                items=(
                    _item(
                        "Скумбрия х/к б/г",
                        category="Холодного копчения",
                        sku="SKU-1",
                        price="450.00",
                    ),
                ),
            ),
            CatalogGroup(
                category=None,
                items=(_item("Соус тартар", sku="SKU-2", unit="шт", price="85.50"),),
            ),
        ),
    )

    data = renderer.render(document)
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=False)
    try:
        ws = wb.active
        assert ws is not None
        assert ws["A4"].value == "Актуально на 07.12.2026"
        assert ws.max_column == 3
        assert ws["A7"].value == "Холодного копчения"
        assert "A7:C7" in {str(r) for r in ws.merged_cells.ranges}
        assert ws["A8"].value == "Скумбрия х/к б/г"
        assert ws["B8"].value == "кг"
        assert Decimal(str(ws["C8"].value)) == Decimal("450")
        assert ws["C8"].number_format == "#,##0.00"
        assert ws["A9"].value == "Прочее"
        assert "A9:C9" in {str(r) for r in ws.merged_cells.ranges}
        assert ws["A10"].value == "Соус тартар"
        assert Decimal(str(ws["C10"].value)) == Decimal("85.5")
    finally:
        wb.close()


def test_render_leading_or_single_uncategorized_has_no_header() -> None:
    renderer = OpenpyxlPriceRenderer(template_path=settings.PRICE_TEMPLATE_PATH)
    document = PriceDocument(
        actual_date=date(2026, 12, 7),
        groups=(
            CatalogGroup(
                category=None,
                items=(_item("Сельдь с/с", sku="SKU-1", price="310.00"),),
            ),
            CatalogGroup(
                category="Вяленая",
                items=(
                    _item("Корюшка", category="Вяленая", sku="SKU-2", price="990.00"),
                ),
            ),
        ),
    )

    data = renderer.render(document)
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=False)
    try:
        ws = wb.active
        assert ws is not None
        # Первая группа без категории идёт без строки «Прочее»
        assert ws["A7"].value == "Сельдь с/с"
        assert ws["A8"].value == "Вяленая"
        assert ws["A9"].value == "Корюшка"
    finally:
        wb.close()


def test_render_prevents_excel_formula_injection() -> None:
    renderer = OpenpyxlPriceRenderer(template_path=settings.PRICE_TEMPLATE_PATH)
    document = PriceDocument(
        actual_date=date(2026, 12, 7),
        groups=(
            CatalogGroup(
                category=None,
                items=(_item("=SUM(A1:A2)", sku="SKU-1", price="100.00"),),
            ),
        ),
    )

    data = renderer.render(document)
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=False)
    try:
        ws = wb.active
        assert ws is not None
        assert ws["A7"].value == "=SUM(A1:A2)"
        assert ws["A7"].data_type == "s"
    finally:
        wb.close()


def test_render_missing_template_raises_error(tmp_path: Path) -> None:
    renderer = OpenpyxlPriceRenderer(template_path=tmp_path / "missing.xlsx")
    document = PriceDocument(
        actual_date=date(2026, 12, 7),
        groups=(CatalogGroup(category=None, items=(_item("Товар"),)),),
    )

    with pytest.raises(PriceRenderError, match="не найден"):
        renderer.render(document)


def test_render_broken_markers_raises_error(tmp_path: Path) -> None:
    bad_template = tmp_path / "bad.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws["A1"] = "Без маркеров"
    wb.save(bad_template)
    wb.close()

    renderer = OpenpyxlPriceRenderer(template_path=bad_template)
    document = PriceDocument(
        actual_date=date(2026, 12, 7),
        groups=(CatalogGroup(category=None, items=(_item("Товар"),)),),
    )

    with pytest.raises(PriceRenderError, match="маркер"):
        renderer.render(document)