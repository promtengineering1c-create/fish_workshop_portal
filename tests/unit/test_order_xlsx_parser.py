from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import io
from pathlib import Path
from uuid import uuid4
import zipfile

from django.utils import timezone
import openpyxl
import openpyxl.xml
import pytest

from core.dto import OrderXlsxDocument, OrderXlsxLine
from core.exceptions import OrderFactFileTooLargeError, OrderFactParseError
from integrations.xlsx.openpyxl_order_parser import OpenpyxlOrderFactParser
from integrations.xlsx.openpyxl_order_renderer import OpenpyxlOrderRenderer
from scripts.build_order_template import build_template


@pytest.fixture
def rendered_bytes(tmp_path: Path) -> tuple[bytes, OrderXlsxDocument]:
    template_path = build_template(tmp_path / "order_template.xlsx")
    doc = OrderXlsxDocument(
        order_id=15,
        base_revision=2,
        status_label="Отправлена",
        client_email="client@example.com",
        client_phone="79990001122",
        draft_name="",
        submitted_at=None,
        delivery_expected_at=None,
        items=(
            OrderXlsxLine(
                line_id=uuid4(),
                category="Кат 1",
                sku="SKU-1",
                name="Товар 1",
                unit="кг",
                qty_requested=Decimal("2.000"),
                qty_fact=None,
                price=Decimal("300.00"),
            ),
            OrderXlsxLine(
                line_id=uuid4(),
                category="Кат 2",
                sku="SKU-2",
                name="Товар 2",
                unit="шт",
                qty_requested=Decimal("1.000"),
                qty_fact=None,
                price=Decimal("150.00"),
            ),
        ),
        prefill_fact_from_requested=True,
    )
    renderer = OpenpyxlOrderRenderer(template_path=template_path)
    return renderer.render(doc), doc


def _mutate_xlsx(raw: bytes, mutator) -> io.BytesIO:
    wb = openpyxl.load_workbook(io.BytesIO(raw))
    try:
        ws = wb.active
        assert ws is not None
        mutator(ws)
        out = io.BytesIO()
        wb.save(out)
        out.seek(0)
        return out
    finally:
        wb.close()


def test_openpyxl_security_invariant() -> None:
    assert openpyxl.xml.DEFUSEDXML is True
    assert openpyxl.xml.LXML is False


def test_parse_valid_workbook_rounds_ieee_floats_and_ignores_name_sum(
    rendered_bytes: tuple[bytes, OrderXlsxDocument],
) -> None:
    raw, doc = rendered_bytes

    def edit(ws) -> None:
        ws["B4"].value = "20.12.2026 15:45"
        ws["D12"].value = "Переименовано менеджером"
        ws["F12"].value = 999
        ws["I12"].value = 999999
        ws["G12"].value = 1.3000000000000003
        ws["H12"].value = 105.005
        ws["G13"].value = " 0,5555 "
        ws["H13"].value = "1 200,50"

    stream = _mutate_xlsx(raw, edit)
    parser = OpenpyxlOrderFactParser(max_uncompressed_bytes=5 * 1024 * 1024)
    parsed = parser.parse(stream)

    assert parsed.order_id == 15
    assert parsed.base_revision == 2
    assert parsed.delivery_expected_at is not None
    assert timezone.is_aware(parsed.delivery_expected_at)
    local_dt = timezone.localtime(parsed.delivery_expected_at)
    assert (local_dt.year, local_dt.month, local_dt.day, local_dt.hour, local_dt.minute) == (
        2026,
        12,
        20,
        15,
        45,
    )

    assert len(parsed.items) == 2
    assert parsed.items[0].line_id == doc.items[0].line_id
    assert parsed.items[0].qty_fact == Decimal("1.300")
    assert parsed.items[0].price == Decimal("105.01")
    assert parsed.items[1].line_id == doc.items[1].line_id
    assert parsed.items[1].qty_fact == Decimal("0.556")
    assert parsed.items[1].price == Decimal("1200.50")


@pytest.mark.parametrize("raw_value", ["20.12.2026", "2026-12-20"])
def test_parse_rejects_naked_date_string_without_time(
    rendered_bytes: tuple[bytes, OrderXlsxDocument],
    raw_value: str, 
) -> None:
    raw, _ = rendered_bytes
    stream = _mutate_xlsx(raw, lambda ws: setattr(ws["B4"], "value", raw_value))

    parser = OpenpyxlOrderFactParser(max_uncompressed_bytes=5 * 1024 * 1024)
    with pytest.raises(OrderFactParseError) as exc_info:
        parser.parse(stream)

    assert any(row == 4 for row, _ in exc_info.value.errors)


def test_parse_accepts_excel_native_datetime(
    rendered_bytes: tuple[bytes, OrderXlsxDocument],
) -> None:
    raw, _ = rendered_bytes
    stream = _mutate_xlsx(
        raw, lambda ws: setattr(ws["B4"], "value", datetime(2026, 12, 21, 11, 15))
    )

    parser = OpenpyxlOrderFactParser(max_uncompressed_bytes=5 * 1024 * 1024)
    parsed = parser.parse(stream)
    assert parsed.delivery_expected_at is not None
    assert timezone.is_aware(parsed.delivery_expected_at)


def test_parse_collects_all_row_errors_in_single_pass(
    rendered_bytes: tuple[bytes, OrderXlsxDocument],
) -> None:
    raw, _ = rendered_bytes

    def break_rows(ws) -> None:
        ws["J12"].value = "not-a-uuid"
        ws["G12"].value = "abc"
        ws["H13"].value = None

    stream = _mutate_xlsx(raw, break_rows)
    parser = OpenpyxlOrderFactParser(max_uncompressed_bytes=5 * 1024 * 1024)

    with pytest.raises(OrderFactParseError) as exc_info:
        parser.parse(stream)

    rows = [row for row, _ in exc_info.value.errors]
    assert rows.count(12) == 2
    assert rows.count(13) == 1


def test_parse_rejects_invalid_zip_magic() -> None:
    parser = OpenpyxlOrderFactParser(max_uncompressed_bytes=1024 * 1024)
    with pytest.raises(OrderFactParseError, match="сигнатура"):
        parser.parse(io.BytesIO(b"not a zip file"))


def test_parse_enforces_max_uncompressed_bytes() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.xml", "A" * 2048)
    buf.seek(0)

    parser = OpenpyxlOrderFactParser(max_uncompressed_bytes=1024)
    with pytest.raises(OrderFactFileTooLargeError):
        parser.parse(buf)