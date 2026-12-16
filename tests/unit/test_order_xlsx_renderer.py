from __future__ import annotations

from datetime import datetime, timezone as dt_timezone
from decimal import Decimal
import io
from pathlib import Path
from uuid import uuid4

import openpyxl
import openpyxl.xml
import pytest

from core.dto import OrderXlsxDocument, OrderXlsxLine
from core.exceptions import OrderRenderError
from integrations.xlsx.openpyxl_order_renderer import OpenpyxlOrderRenderer
from scripts.build_order_template import build_template


@pytest.fixture
def order_template_path(tmp_path: Path) -> Path:
    return build_template(tmp_path / "order_template.xlsx")


def _sample_document(
    *,
    items: tuple[OrderXlsxLine, ...] | None = None,
    prefill_fact_from_requested: bool = False,
    draft_name: str = "На выходные",
) -> OrderXlsxDocument:
    if items is None:
        items = (
            OrderXlsxLine(
                line_id=uuid4(),
                category="Копченая",
                sku="SMK-01",
                name="Скумбрия х/к",
                unit="кг",
                qty_requested=Decimal("1.500"),
                qty_fact=None,
                price=Decimal("450.00"),
            ),
            OrderXlsxLine(
                line_id=uuid4(),
                category="Вяленая",
                sku="DRY-02",
                name="Вобла",
                unit="кг",
                qty_requested=Decimal("0.750"),
                qty_fact=Decimal("0.820"),
                price=Decimal("620.50"),
            ),
        )
    return OrderXlsxDocument(
        order_id=42,
        base_revision=3,
        status_label="Отправлена",
        client_email="buyer@example.com",
        client_phone="79991234567",
        draft_name=draft_name,
        submitted_at=datetime(2026, 12, 16, 10, 30, tzinfo=dt_timezone.utc),
        delivery_expected_at=datetime(2026, 12, 17, 13, 0, tzinfo=dt_timezone.utc),
        items=items,
        prefill_fact_from_requested=prefill_fact_from_requested,
    )


def test_openpyxl_security_invariant() -> None:
    assert openpyxl.xml.DEFUSEDXML is True
    assert openpyxl.xml.LXML is False


def test_render_prefill_true_fills_fact_and_formulas(order_template_path: Path) -> None:
    doc = _sample_document(prefill_fact_from_requested=True)
    renderer = OpenpyxlOrderRenderer(template_path=order_template_path)

    raw = renderer.render(doc)
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)
    try:
        ws = wb.active
        assert ws is not None
        assert ws.row_dimensions[1].hidden is True
        assert ws.column_dimensions["J"].hidden is True

        assert ws["B2"].value == 42
        assert ws["B3"].value == 3
        # Asia/Yekaterinburg is UTC+5: 13:00 UTC -> 18:00 local naive
        assert ws["B4"].value == datetime(2026, 12, 17, 18, 0)

        # Строка 12: qty_fact is None, prefill=True -> предзаполнено из qty_requested
        assert Decimal(str(ws["G12"].value)) == Decimal("1.5")
        assert ws["I12"].value == "=ROUND(G12*H12,2)"
        assert ws["J12"].value == str(doc.items[0].line_id)

        # Строка 13: qty_fact задан явно -> сохранен
        assert Decimal(str(ws["G13"].value)) == Decimal("0.82")
        assert ws["I13"].value == "=ROUND(G13*H13,2)"

        # Строка 14: Итого
        assert ws["I14"].value == "=SUM(I12:I13)"
        assert ws["J14"].value == "meta:total"
    finally:
        wb.close()


def test_render_prefill_false_leaves_fact_empty_and_sums_requested(
    order_template_path: Path,
) -> None:
    doc = _sample_document(prefill_fact_from_requested=False)
    renderer = OpenpyxlOrderRenderer(template_path=order_template_path)

    raw = renderer.render(doc)
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)
    try:
        ws = wb.active
        assert ws is not None
        assert ws["G12"].value is None
        assert ws["I12"].value == "=ROUND(F12*H12,2)"
        assert Decimal(str(ws["G13"].value)) == Decimal("0.82")
        assert ws["I13"].value == "=ROUND(G13*H13,2)"
    finally:
        wb.close()


def test_render_empty_draft_puts_zero_without_broken_sum(
    order_template_path: Path,
) -> None:
    doc = _sample_document(items=())
    renderer = OpenpyxlOrderRenderer(template_path=order_template_path)

    raw = renderer.render(doc)
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)
    try:
        ws = wb.active
        assert ws is not None
        assert ws["I12"].value == 0
        assert ws["J12"].value == "meta:total"
    finally:
        wb.close()


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@", "\t", "\r"])
def test_render_escapes_formula_injection(
    order_template_path: Path,
    prefix: str,
) -> None:
    dangerous = f"{prefix}CMD|' /C calc'!A0"
    item = OrderXlsxLine(
        line_id=uuid4(),
        category=dangerous,
        sku="SKU-1",
        name=dangerous,
        unit="кг",
        qty_requested=Decimal("1.000"),
        qty_fact=Decimal("1.000"),
        price=Decimal("100.00"),
    )
    doc = _sample_document(items=(item,), draft_name=dangerous)
    renderer = OpenpyxlOrderRenderer(template_path=order_template_path)

    raw = renderer.render(doc)
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)
    try:
        ws = wb.active
        assert ws is not None
        # XML 1.0 (§2.11) нормализует одиночный \r в \n при чтении книги
        expected = f"'{dangerous}".replace("\r", "\n")
        for coord in ("B9", "B12", "D12"):
            cell = ws[coord]
            assert cell.value == expected
            assert cell.data_type == "s"
    finally:
        wb.close()


def test_render_missing_template_raises_error(tmp_path: Path) -> None:
    renderer = OpenpyxlOrderRenderer(template_path=tmp_path / "missing.xlsx")
    with pytest.raises(OrderRenderError, match="не найден"):
        renderer.render(_sample_document())


def test_render_broken_markers_raises_error(order_template_path: Path) -> None:
    wb = openpyxl.load_workbook(order_template_path)
    ws = wb.active
    assert ws is not None
    ws["B2"].value = "BROKEN"
    wb.save(order_template_path)
    wb.close()

    renderer = OpenpyxlOrderRenderer(template_path=order_template_path)
    with pytest.raises(OrderRenderError, match="ORDER_ID"):
        renderer.render(_sample_document())