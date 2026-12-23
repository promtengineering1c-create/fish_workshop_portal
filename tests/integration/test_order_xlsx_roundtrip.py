from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import io
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
import openpyxl
import pytest

from config.container import clear_caches, get_order_service
from core.exceptions import (
    OrderFactFileTooLargeError,
    OrderFactValidationError,
    OrderRevisionConflictError,
)
from db.catalog.models import Product
from db.orders.models import Order, OrderStatus
from db.users.models import OrderAccessStatus
from scripts.build_order_template import build_template

User = get_user_model()
_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.fixture
def configured_order_template(tmp_path: Path, settings):
    template_path = build_template(tmp_path / "order_template.xlsx")
    settings.ORDER_TEMPLATE_PATH = template_path
    clear_caches()
    yield template_path
    clear_caches()


@pytest.fixture
def approved_buyer(db):
    user = User.objects.create_user(
        email="buyer@example.com",
        password="StrongPassword123!",
    )
    user.is_email_verified = True
    user.phone = "79991234567"
    user.order_access_status = OrderAccessStatus.APPROVED
    user.save(update_fields=["is_email_verified", "phone", "order_access_status"])
    return user


@pytest.fixture
def submitted_order(db, approved_buyer) -> Order:
    Product.objects.create(
        price_date="2026-12-16",
        category="Копченая",
        sku="SKU-A",
        name="Скумбрия",
        unit="кг",
        price=Decimal("400.00"),
        sort_order=0,
    )
    Product.objects.create(
        price_date="2026-12-16",
        category="Вяленая",
        sku="SKU-B",
        name="Вобла",
        unit="кг",
        price=Decimal("600.00"),
        sort_order=1,
    )
    service = get_order_service()
    order, _ = service.add_item_from_catalog(
        approved_buyer.pk,
        category="Копченая",
        sku="SKU-A",
        qty_requested=Decimal("1.500"),
    )
    order, _ = service.add_item_from_catalog(
        approved_buyer.pk,
        category="Вяленая",
        sku="SKU-B",
        qty_requested=Decimal("2.000"),
        order_id=order.pk,
        expected_revision=order.revision,
    )
    return service.submit_order(
        approved_buyer.pk,
        order.pk,
        expected_revision=order.revision,
    ).order


def _edit_xlsx(raw: bytes, fn) -> io.BytesIO:
    wb = openpyxl.load_workbook(io.BytesIO(raw))
    try:
        ws = wb.active
        assert ws is not None
        fn(ws)
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return buf
    finally:
        wb.close()


@pytest.mark.django_db
def test_full_roundtrip_export_edit_import_applies_facts(
    configured_order_template,
    submitted_order: Order,
) -> None:
    service = get_order_service()
    exported_order, raw = service.export_order_xlsx(
        submitted_order.pk,
        prefill_fact_if_sent=True,
    )
    assert exported_order.revision == submitted_order.revision

    def update_sheet(ws) -> None:
        ws["B4"].value = datetime(2026, 12, 18, 16, 0)
        # Позиция 1: изменился вес и цена
        ws["G12"].value = 1.75
        ws["H12"].value = 420.0
        # Позиция 2: нет в наличии -> qty_fact = 0
        ws["G13"].value = 0
        ws["H13"].value = 0

    edited = _edit_xlsx(raw, update_sheet)
    updated = service.import_facts_from_xlsx(
        edited,
        expected_order_id=submitted_order.pk,
        source="admin",
    )

    assert updated.status == OrderStatus.NEEDS_CONFIRMATION
    assert updated.revision == submitted_order.revision + 1
    assert updated.total_amount == Decimal("735.00")
    assert updated.delivery_expected_at is not None

    items = list(updated.items.all())
    assert items[0].qty_fact == Decimal("1.750")
    assert items[0].price == Decimal("420.00")
    assert items[0].line_total == Decimal("735.00")
    assert items[1].qty_fact == Decimal("0.000")
    assert items[1].line_total == Decimal("0.00")


@pytest.mark.django_db
def test_import_rejects_wrong_order_id_stale_revision_and_oversized_file(
    configured_order_template,
    submitted_order: Order,
    settings,
) -> None:
    service = get_order_service()
    _, raw = service.export_order_xlsx(submitted_order.pk, prefill_fact_if_sent=True)

    # Чужой order_id
    with pytest.raises(OrderFactValidationError, match="относится к заявке"):
        service.import_facts_from_xlsx(
            io.BytesIO(raw),
            expected_order_id=submitted_order.pk + 999,
            source="admin",
        )

    # Устаревшая base_revision
    stale = _edit_xlsx(raw, lambda ws: setattr(ws["B3"], "value", submitted_order.revision + 5))
    with pytest.raises(OrderRevisionConflictError):
        service.import_facts_from_xlsx(
            stale,
            expected_order_id=submitted_order.pk,
            source="admin",
        )

    # Превышение CATALOG_XLSX_MAX_UPLOAD_BYTES
    settings.CATALOG_XLSX_MAX_UPLOAD_BYTES = 100
    clear_caches()
    with pytest.raises(OrderFactFileTooLargeError):
        get_order_service().import_facts_from_xlsx(
            io.BytesIO(raw),
            expected_order_id=submitted_order.pk,
            source="admin",
        )


@pytest.mark.django_db
def test_client_download_endpoint_owner_and_foreign_user(
    configured_order_template,
    approved_buyer,
    submitted_order: Order,
) -> None:
    url = reverse("web:order_download_xlsx", kwargs={"order_id": submitted_order.pk})

    client = Client()
    client.force_login(approved_buyer)
    resp = client.get(url)
    assert resp.status_code == 200
    assert resp["Content-Type"] == _XLSX_MIME
    assert f"order_{submitted_order.pk}_r{submitted_order.revision}.xlsx" in resp["Content-Disposition"]
    assert "no-store" in resp["Cache-Control"]

    # В ЛК клиента колонка Факт в статусе SENT не предзаполняется
    body = b"".join(resp.streaming_content)
    wb = openpyxl.load_workbook(io.BytesIO(body), data_only=False)
    try:
        ws = wb.active
        assert ws is not None
        assert ws["G12"].value is None
    finally:
        wb.close()

    # Чужой пользователь получает 404
    other = User.objects.create_user(
        email="other@example.com",
        password="StrongPassword123!",
    )
    other.is_email_verified = True
    other.save(update_fields=["is_email_verified"])
    other_client = Client()
    other_client.force_login(other)
    assert other_client.get(url).status_code == 404


@pytest.mark.django_db
def test_admin_download_and_upload_facts_endpoints(
    configured_order_template,
    submitted_order: Order,
) -> None:
    staff = User.objects.create_user(
        email="manager@example.com",
        password="StrongPassword123!",
    )
    staff.is_staff = True
    staff.save(update_fields=["is_staff"])

    view_perm = Permission.objects.get(codename="view_order")
    workflow_perm = Permission.objects.get(codename="manage_order_workflow")
    staff.user_permissions.add(view_perm)

    admin_client = Client()
    admin_client.force_login(staff)

    download_url = reverse("admin:orders_order_download_xlsx", args=[submitted_order.pk])
    upload_url = reverse("admin:orders_order_upload_facts", args=[submitted_order.pk])

    # Просмотр и скачивание доступны с view_order
    dl_resp = admin_client.get(download_url)
    assert dl_resp.status_code == 200
    assert "no-store" in dl_resp["Cache-Control"]
    raw_xlsx = b"".join(dl_resp.streaming_content)

    # Загрузка без manage_order_workflow -> 403
    assert admin_client.get(upload_url).status_code == 403

    # Выдаем manage_order_workflow и загружаем отредактированный файл
    staff.user_permissions.add(workflow_perm)
    edited = _edit_xlsx(raw_xlsx, lambda ws: setattr(ws["G12"], "value", 2.0))
    upload_file = SimpleUploadedFile(
        "order_fact.xlsx",
        edited.getvalue(),
        content_type=_XLSX_MIME,
    )
    post_resp = admin_client.post(
        upload_url,
        {"base_revision": submitted_order.revision, "file": upload_file},
    )
    assert post_resp.status_code == 302

    submitted_order.refresh_from_db()
    assert submitted_order.status == OrderStatus.NEEDS_CONFIRMATION
    assert submitted_order.total_amount == Decimal("2000.00")

    @pytest.mark.django_db
    def test_admin_in_progress_xlsx_prefill_and_upload_to_ready(
        configured_order_template,
        submitted_order: Order,
    ) -> None:
        staff = User.objects.create_user(
            email="manager-ready@example.com",
            password="StrongPassword123!",
        )
        staff.is_staff = True
        staff.save(update_fields=["is_staff"])
        staff.user_permissions.add(
            Permission.objects.get(codename="view_order"),
            Permission.objects.get(codename="manage_order_workflow"),
        )

        admin_client = Client()
        admin_client.force_login(staff)

        in_progress_url = reverse(
            "admin:orders_order_mark_in_progress", args=[submitted_order.pk]
        )
        download_url = reverse(
            "admin:orders_order_download_xlsx", args=[submitted_order.pk]
        )
        upload_url = reverse(
            "admin:orders_order_upload_facts", args=[submitted_order.pk]
        )

        # SENT -> IN_PROGRESS через кнопку «Принять в работу»
        resp = admin_client.post(
            in_progress_url, {"base_revision": submitted_order.revision}
        )
        assert resp.status_code == 302
        submitted_order.refresh_from_db()
        assert submitted_order.status == OrderStatus.IN_PROGRESS

        # Скачивание .xlsx в IN_PROGRESS предзаполняет Факт из Запрошено
        dl_resp = admin_client.get(download_url)
        assert dl_resp.status_code == 200
        raw_xlsx = b"".join(dl_resp.streaming_content)
        wb = openpyxl.load_workbook(io.BytesIO(raw_xlsx), data_only=False)
        try:
            ws = wb.active
            assert ws is not None
            assert Decimal(str(ws["G12"].value)) == Decimal("1.5")
            assert Decimal(str(ws["G13"].value)) == Decimal("2")
        finally:
            wb.close()

        # Загрузка факта в IN_PROGRESS переводит заявку в READY
        edited = _edit_xlsx(raw_xlsx, lambda ws: setattr(ws["G12"], "value", 1.75))
        upload_file = SimpleUploadedFile(
            "order_ready.xlsx",
            edited.getvalue(),
            content_type=_XLSX_MIME,
        )
        assert (
        admin_client.post(
            upload_url,
            {"base_revision": submitted_order.revision, "file": upload_file},
        ).status_code
        == 302
    )
        submitted_order.refresh_from_db()
        assert submitted_order.status == OrderStatus.READY
        assert submitted_order.total_amount == Decimal("1900.00")

        # Повторная загрузка старого бланка (с прошлой ревизией в B3) с актуальной base_revision формы
        edited_ready = _edit_xlsx(raw_xlsx, lambda ws: setattr(ws["G12"], "value", 1.6))
        upload_ready = SimpleUploadedFile(
            "order_ready_fix.xlsx",
            edited_ready.getvalue(),
            content_type=_XLSX_MIME,
        )
        assert (
        admin_client.post(
            upload_url,
            {"base_revision": submitted_order.revision, "file": upload_ready},
        ).status_code
        == 302
    )
        submitted_order.refresh_from_db()
        assert submitted_order.status == OrderStatus.READY
        assert submitted_order.total_amount == Decimal("1840.00")