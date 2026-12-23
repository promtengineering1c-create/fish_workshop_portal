"""
Интеграционные тесты Этапа 8.1: OrderService, OrderAdmin (backoffice/orders.py)
и клиентский веб-контур B2C-заявок (web/views_orders.py).
"""

from __future__ import annotations

from datetime import date, datetime, timezone as dt_timezone
from decimal import Decimal
import uuid

from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone
import pytest

from config.container import get_order_service
from core.dto import OrderFactLineData, OrderFactUpdateData
from core.exceptions import (
    OrderAccessDeniedError,
    OrderEmptyError,
    OrderFactValidationError,
    OrderInvalidStateError,
    OrderNotFoundError,
    OrderRevisionConflictError,
)
from db.catalog.models import Product
from db.orders.models import Order, OrderItem, OrderStatus
from db.users.models import OrderAccessStatus, User
from web.views_orders import ACTIVE_ORDER_DRAFT_SESSION_KEY

PRICE_DATE = date(2026, 12, 1)
CLIENT_PASSWORD = "StrongPassword123!"
ADMIN_PASSWORD = "AdminPassword123!"


def _create_user(
    email: str,
    *,
    password: str = CLIENT_PASSWORD,
    is_email_verified: bool = True,
    order_access_status: OrderAccessStatus = OrderAccessStatus.APPROVED,
    is_staff: bool = False,
    is_superuser: bool = False,
) -> User:
    return User.objects.create_user(
        email=email,
        password=password,
        is_email_verified=is_email_verified,
        order_access_status=order_access_status,
        is_staff=is_staff,
        is_superuser=is_superuser,
    )


def _create_product(
    *,
    category: str = "Копчёная",
    sku: str = "SKU-001",
    name: str = "Скумбрия х/к",
    unit: str = "кг",
    price: Decimal = Decimal("450.50"),
    sort_order: int = 0,
) -> Product:
    return Product.objects.create(
        price_date=PRICE_DATE,
        category=category,
        sku=sku,
        name=name,
        unit=unit,
        price=price,
        sort_order=sort_order,
    )


# ----------------------------------------------------------------------
# OrderService: черновики, копирование, дублирование, права
# ----------------------------------------------------------------------


@pytest.mark.django_db
def test_multiple_drafts_and_copy_to_new_draft_with_fresh_prices() -> None:
    user = _create_user("multi@example.com")
    p1 = _create_product(sku="FISH-1", name="Горбуша", price=Decimal("300.00"), sort_order=0)
    p2 = _create_product(sku="FISH-2", name="Кета", price=Decimal("520.00"), sort_order=1)
    service = get_order_service()

    draft1, item1 = service.add_item_from_catalog(
        user.pk,
        category=p1.category,
        sku=p1.sku,
        qty_requested=Decimal("1.5"),
    )
    draft1, _ = service.add_item_from_catalog(
        user.pk,
        category=p2.category,
        sku=p2.sku,
        qty_requested=Decimal("2"),
        order_id=draft1.pk,
    )
    # Второй независимый черновик разрешен (нет Partial UniqueConstraint на DRAFT)
    draft2 = service.create_draft(user.pk)
    assert draft1.pk != draft2.pk
    assert len(service.list_user_orders(user.pk, status=OrderStatus.DRAFT)) == 2

    # Оформляем draft1 и применяем факт; затем обновляем прайс (p1 подорожал, p2 удален)
    submit_result = service.submit_order(user.pk, draft1.pk, expected_revision=draft1.revision)
    submitted = submit_result.order
    items = list(submitted.items.order_by("sort_order"))
    service.apply_facts(
        OrderFactUpdateData(
            order_id=submitted.pk,
            base_revision=submitted.revision,
            delivery_expected_at=datetime(2026, 12, 20, 10, 0, tzinfo=dt_timezone.utc),
            items=(
                OrderFactLineData(line_id=items[0].line_id, qty_fact=Decimal("1.2"), price=Decimal("310.00")),
                OrderFactLineData(line_id=items[1].line_id, qty_fact=Decimal("0"), price=Decimal("520.00")),
            ),
        ),
        source="admin",
    )

    p1.price = Decimal("350.00")
    p1.save(update_fields=["price"])
    p2.delete()

    copy_result = service.copy_order_to_draft(user.pk, submitted.pk)
    copied = copy_result.order
    copied_items = list(copied.items.order_by("sort_order"))

    assert copied.status == OrderStatus.DRAFT
    assert copied.pk not in {draft1.pk, draft2.pk}
    # Для p1 взята новая цена из каталога, удаленный p2 пропущен с уведомлением
    assert len(copied_items) == 1
    assert copied_items[0].line_id != item1.line_id
    assert copied_items[0].price == Decimal("350.00")
    assert copied_items[0].qty_fact is None
    assert copied_items[0].qty_requested == Decimal("1.500")
    assert copied.total_amount == Decimal("525.00")
    assert len(copy_result.skipped_items) == 1
    assert "Кета" in copy_result.skipped_items[0]


@pytest.mark.django_db
def test_duplicate_item_preserves_order_and_delete_draft_cascades() -> None:
    user = _create_user("dup@example.com")
    p1 = _create_product(sku="A-1", name="Позиция 1", price=Decimal("100.00"))
    p2 = _create_product(sku="A-2", name="Позиция 2", price=Decimal("200.00"))
    service = get_order_service()

    draft, item1 = service.add_item_from_catalog(
        user.pk, category=p1.category, sku=p1.sku, qty_requested=Decimal("1")
    )
    draft, item2 = service.add_item_from_catalog(
        user.pk, category=p2.category, sku=p2.sku, qty_requested=Decimal("1"), order_id=draft.pk
    )
    draft, duplicated = service.duplicate_item(
        user.pk, draft.pk, item1.line_id, expected_revision=draft.revision
    )

    ordered = list(draft.items.order_by("sort_order", "id"))
    assert [i.line_id for i in ordered] == [item1.line_id, duplicated.line_id, item2.line_id]
    assert [i.sort_order for i in ordered] == [0, 1, 2]
    assert draft.total_amount == Decimal("400.00")

    service.delete_draft(user.pk, draft.pk, expected_revision=draft.revision)
    assert not Order.objects.filter(pk=draft.pk).exists()
    assert not OrderItem.objects.filter(order_id=draft.pk).exists()


@pytest.mark.django_db
def test_access_enforcement_and_history_visible_after_revocation() -> None:
    user = _create_user("access@example.com", order_access_status=OrderAccessStatus.PENDING)
    product = _create_product()
    service = get_order_service()

    with pytest.raises(OrderAccessDeniedError):
        service.create_draft(user.pk)

    user.order_access_status = OrderAccessStatus.APPROVED
    user.save(update_fields=["order_access_status"])

    draft, _ = service.add_item_from_catalog(
        user.pk, category=product.category, sku=product.sku, qty_requested=Decimal("1")
    )
    submitted = service.submit_order(user.pk, draft.pk, expected_revision=draft.revision).order

    # Отзыв допуска блокирует создание новых заявок, но не скрывает историю
    user.order_access_status = OrderAccessStatus.REJECTED
    user.save(update_fields=["order_access_status"])

    with pytest.raises(OrderAccessDeniedError):
        service.create_draft(user.pk)

    fetched = service.get_user_order(user.pk, submitted.pk)
    assert fetched.pk == submitted.pk


# ----------------------------------------------------------------------
# OrderService: машина состояний, revision-гонки, отмена и apply_facts
# ----------------------------------------------------------------------


@pytest.mark.django_db
def test_full_lifecycle_and_price_freeze_on_submit() -> None:
    user = _create_user("flow@example.com")
    product = _create_product(price=Decimal("333.33"))
    service = get_order_service()

    draft = service.create_draft(user.pk)
    with pytest.raises(OrderEmptyError):
        service.submit_order(user.pk, draft.pk, expected_revision=draft.revision)

    draft, item = service.add_item_from_catalog(
        user.pk,
        category=product.category,
        sku=product.sku,
        qty_requested=Decimal("1.5"),
        order_id=draft.pk,
    )
    # Изменение цены в каталоге не должно менять цену при submit
    product.price = Decimal("999.99")
    product.save(update_fields=["price"])

    order = service.submit_order(user.pk, draft.pk, expected_revision=draft.revision).order
    assert order.status == OrderStatus.SENT
    assert order.submitted_at is not None
    assert order.total_amount == Decimal("500.00")  # 1.5 * 333.33 = 499.995 -> 500.00 (ROUND_HALF_UP)
    rev_after_submit = order.revision

    # Факт и пересмотр факта (NEEDS_CONFIRMATION -> NEEDS_CONFIRMATION)
    delivery_at = timezone.now()
    order = service.apply_facts(
        OrderFactUpdateData(
            order_id=order.pk,
            base_revision=order.revision,
            delivery_expected_at=delivery_at,
            items=(
                OrderFactLineData(
                    line_id=item.line_id,
                    qty_fact=Decimal("1.255"),
                    price=Decimal("350.00"),
                ),
            ),
        ),
        source="admin",
    )
    assert order.status == OrderStatus.NEEDS_CONFIRMATION
    assert order.revision == rev_after_submit + 1
    assert order.total_amount == Decimal("439.25")  # 1.255 * 350.00 = 439.25

    # Клиент пытается подтвердить по устаревшей ревизии -> конфликт
    with pytest.raises(OrderRevisionConflictError) as exc_info:
        service.confirm_order(user.pk, order.pk, expected_revision=rev_after_submit)
    assert exc_info.value.expected_revision == rev_after_submit
    assert exc_info.value.actual_revision == order.revision

    order = service.confirm_order(user.pk, order.pk, expected_revision=order.revision)
    assert order.status == OrderStatus.IN_PROGRESS
    assert order.confirmed_at is not None

    # Финальный факт после сборки переводит IN_PROGRESS -> READY
    order = service.apply_facts(
        OrderFactUpdateData(
            order_id=order.pk,
            base_revision=order.revision,
            delivery_expected_at=delivery_at,
            items=(
                OrderFactLineData(
                    line_id=item.line_id,
                    qty_fact=Decimal("1.300"),
                    price=Decimal("350.00"),
                ),
            ),
        ),
        source="admin",
    )
    assert order.status == OrderStatus.READY
    assert order.total_amount == Decimal("455.00")

    # Корректировка факта до выдачи (READY -> READY)
    order = service.apply_facts(
        OrderFactUpdateData(
            order_id=order.pk,
            base_revision=order.revision,
            delivery_expected_at=delivery_at,
            items=(
                OrderFactLineData(
                    line_id=item.line_id,
                    qty_fact=Decimal("1.280"),
                    price=Decimal("350.00"),
                ),
            ),
        ),
        source="admin",
    )
    assert order.status == OrderStatus.READY
    assert order.total_amount == Decimal("448.00")


    order = service.mark_received(order.pk, base_revision=order.revision, source="1c")
    assert order.status == OrderStatus.RECEIVED

    # Из RECEIVED отмена запрещена для всех акторов
    with pytest.raises(OrderInvalidStateError):
        service.cancel_order(
            order.pk,
            base_revision=order.revision,
            source="client",
            user_id=user.pk,
        )
    with pytest.raises(OrderInvalidStateError):
        service.cancel_order(order.pk, base_revision=order.revision, source="1c")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "target_status",
    [
        OrderStatus.SENT,
        OrderStatus.NEEDS_CONFIRMATION,
        OrderStatus.IN_PROGRESS,
        OrderStatus.READY,
    ],
)
def test_client_can_cancel_from_any_active_stage_before_received(
    target_status: OrderStatus,
) -> None:
    user = _create_user(f"cancel-{target_status.lower()}@example.com")
    product = _create_product()
    service = get_order_service()

    draft, item = service.add_item_from_catalog(
        user.pk, category=product.category, sku=product.sku, qty_requested=Decimal("1")
    )
    order = service.submit_order(user.pk, draft.pk, expected_revision=draft.revision).order
    if target_status in {
        OrderStatus.NEEDS_CONFIRMATION,
        OrderStatus.IN_PROGRESS,
        OrderStatus.READY,
    }:
        order = service.apply_facts(
            OrderFactUpdateData(
                order_id=order.pk,
                base_revision=order.revision,
                delivery_expected_at=None,
                items=(
                    OrderFactLineData(
                        line_id=item.line_id,
                        qty_fact=Decimal("1"),
                        price=product.price,
                    ),
                ),
            ),
            source="admin",
        )
    if target_status in {OrderStatus.IN_PROGRESS, OrderStatus.READY}:
        order = service.confirm_order(user.pk, order.pk, expected_revision=order.revision)
    if target_status == OrderStatus.READY:
        order = service.apply_facts(
            OrderFactUpdateData(
                order_id=order.pk,
                base_revision=order.revision,
                delivery_expected_at=None,
                items=(
                    OrderFactLineData(
                        line_id=item.line_id,
                        qty_fact=Decimal("1"),
                        price=product.price,
                    ),
                ),
            ),
            source="admin",
        )

    prev_revision = order.revision
    cancelled = service.cancel_order(
        order.pk,
        base_revision=order.revision,
        source="client",
        user_id=user.pk,
    )
    assert cancelled.status == OrderStatus.CANCELLED
    assert cancelled.cancelled_at is not None
    assert cancelled.revision == prev_revision + 1

    # Гонка: пришедшее обновление с ревизией до отмены дает OrderRevisionConflictError (409 в 8.4)
    with pytest.raises(OrderRevisionConflictError):
        service.mark_received(order.pk, base_revision=prev_revision, source="1c")


@pytest.mark.django_db
def test_cancel_draft_is_rejected_and_apply_facts_collects_all_errors() -> None:
    user = _create_user("facts-err@example.com")
    p1 = _create_product(sku="ERR-1", price=Decimal("100.00"))
    p2 = _create_product(sku="ERR-2", price=Decimal("200.00"))
    service = get_order_service()

    draft, item1 = service.add_item_from_catalog(
        user.pk, category=p1.category, sku=p1.sku, qty_requested=Decimal("1")
    )
    draft, _item2 = service.add_item_from_catalog(
        user.pk, category=p2.category, sku=p2.sku, qty_requested=Decimal("1"), order_id=draft.pk
    )

    with pytest.raises(OrderInvalidStateError):
        service.cancel_order(
            draft.pk,
            base_revision=draft.revision,
            source="client",
            user_id=user.pk,
        )

    order = service.submit_order(user.pk, draft.pk, expected_revision=draft.revision).order

    # Несовпадение expected_order_id (защита загрузки чужого .xlsx в 8.3)
    with pytest.raises(OrderFactValidationError):
        service.apply_facts(
            OrderFactUpdateData(
                order_id=order.pk,
                base_revision=order.revision,
                delivery_expected_at=None,
                items=(),
            ),
            source="admin",
            expected_order_id=order.pk + 999,
        )

    # All-errors проход: naive datetime + цена 0 при qty > 0 + неизвестный line_id + пропущенный item2
    with pytest.raises(OrderFactValidationError) as exc_info:
        service.apply_facts(
            OrderFactUpdateData(
                order_id=order.pk,
                base_revision=order.revision,
                delivery_expected_at=datetime(2026, 12, 20, 12, 0),
                items=(
                    OrderFactLineData(
                        line_id=item1.line_id,
                        qty_fact=Decimal("1"),
                        price=Decimal("0.00"),
                        source_row=2,
                    ),
                    OrderFactLineData(
                        line_id=uuid.uuid4(),
                        qty_fact=Decimal("1"),
                        price=Decimal("100.00"),
                        source_row=3,
                    ),
                ),
            ),
            source="admin",
        )
    assert len(exc_info.value.errors) == 4

    # Нулевой факт допускает нулевую цену
    updated = service.apply_facts(
        OrderFactUpdateData(
            order_id=order.pk,
            base_revision=order.revision,
            delivery_expected_at=None,
            items=(
                OrderFactLineData(line_id=item1.line_id, qty_fact=Decimal("0"), price=Decimal("0.00")),
                OrderFactLineData(line_id=_item2.line_id, qty_fact=Decimal("2"), price=Decimal("210.00")),
            ),
        ),
        source="admin",
    )
    assert updated.total_amount == Decimal("420.00")


# ----------------------------------------------------------------------
# OrderAdmin (backoffice/orders.py)
# ----------------------------------------------------------------------


@pytest.mark.django_db
def test_order_admin_readonly_permissions_and_workflow_views(client) -> None:
    buyer = _create_user("buyer@example.com")
    product = _create_product(price=Decimal("250.00"))
    service = get_order_service()
    draft, item = service.add_item_from_catalog(
        buyer.pk, category=product.category, sku=product.sku, qty_requested=Decimal("2")
    )
    order = service.submit_order(buyer.pk, draft.pk, expected_revision=draft.revision).order

    staff = _create_user(
        "staff@example.com",
        password=ADMIN_PASSWORD,
        is_staff=True,
        is_superuser=False,
    )
    view_perm = Permission.objects.get(codename="view_order")
    staff.user_permissions.add(view_perm)
    client.force_login(staff)

    # Стандартное добавление/изменение/удаление запрещено даже для суперпользователя
    add_url = reverse("admin:orders_order_add")
    assert client.get(add_url).status_code == 403

    # Без manage_order_workflow кастомные маршруты отдают 403
    set_facts_url = reverse("admin:orders_order_set_facts", args=[order.pk])
    assert client.get(set_facts_url).status_code == 403

    workflow_perm = Permission.objects.get(codename="manage_order_workflow")
    staff.user_permissions.add(workflow_perm)
    # Обновляем права в сессии
    client.force_login(User.objects.get(pk=staff.pk))

    assert client.get(set_facts_url).status_code == 200
    response = client.post(
        set_facts_url,
        {
            "base_revision": order.revision,
            "delivery_expected_at": "2026-12-22T14:30",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "1",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-line_id": str(item.line_id),
            "lines-0-qty_fact": "1.500",
            "lines-0-price": "260.00",
        },
    )
    assert response.status_code == 302
    order.refresh_from_db()
    assert order.status == OrderStatus.NEEDS_CONFIRMATION
    assert order.total_amount == Decimal("390.00")

    # Клиент подтверждает, затем админ вводит итоговый факт (IN_PROGRESS -> READY) и выдает (RECEIVED)
    order = service.confirm_order(buyer.pk, order.pk, expected_revision=order.revision)
    ready_resp = client.post(
        set_facts_url,
        {
            "base_revision": order.revision,
            "delivery_expected_at": "2026-12-22T14:30",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "1",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-line_id": str(item.line_id),
            "lines-0-qty_fact": "1.600",
            "lines-0-price": "260.00",
        },
    )
    assert ready_resp.status_code == 302
    order.refresh_from_db()
    assert order.status == OrderStatus.READY
    assert order.total_amount == Decimal("416.00")

    received_url = reverse("admin:orders_order_mark_received", args=[order.pk])
    assert client.post(received_url, {"base_revision": order.revision}).status_code == 302
    order.refresh_from_db()
    assert order.status == OrderStatus.RECEIVED

    # Прямой перевод SENT -> IN_PROGRESS через кнопку «Принять в работу»
    draft2, _ = service.add_item_from_catalog(
        buyer.pk, category=product.category, sku=product.sku, qty_requested=Decimal("1")
    )
    order2 = service.submit_order(
        buyer.pk, draft2.pk, expected_revision=draft2.revision
    ).order
    in_progress_url = reverse("admin:orders_order_mark_in_progress", args=[order2.pk])
    assert client.get(in_progress_url).status_code == 405
    assert (
        client.post(in_progress_url, {"base_revision": order2.revision}).status_code
        == 302
    )
    order2.refresh_from_db()
    assert order2.status == OrderStatus.IN_PROGRESS

    with pytest.raises(OrderInvalidStateError):
        service.mark_in_progress(order2.pk, base_revision=order2.revision, source="admin")


# ----------------------------------------------------------------------
# Web views (web/views_orders.py, IndexView, dashboard)
# ----------------------------------------------------------------------


@pytest.mark.django_db
def test_web_order_flow_isolation_and_stale_session_draft_cleanup(client) -> None:
    buyer = _create_user("web-buyer@example.com")
    other = _create_user("other-buyer@example.com")
    product = _create_product(sku="WEB-1", name="Форель с/с", price=Decimal("800.00"))

    # Аноним не видит колонку добавления в заявку
    anon_resp = client.get(reverse("web:index"))
    assert anon_resp.status_code == 200
    assert 'name="selected"' not in anon_resp.content.decode()

    client.force_login(buyer)
    auth_resp = client.get(reverse("web:index"))
    assert auth_resp.status_code == 200
    assert 'name="selected"' in auth_resp.content.decode()

    # Добавление с витрины автоматически создает черновик и кладет его в сессию
    add_resp = client.post(
        reverse("web:order_add_items"),
        {
            "selected": ["0_0"],
            "cat_0_0": product.category,
            "sku_0_0": product.sku,
            "next": "/#price",
        },
    )
    assert add_resp.status_code == 302
    order = Order.objects.get(user=buyer)
    assert add_resp["Location"] == reverse("web:order_detail", args=[order.pk])
    assert client.session[ACTIVE_ORDER_DRAFT_SESSION_KEY] == order.pk
    item = order.items.get()
    assert item.qty_requested == Decimal("0.000")

    # Сохранение черновика с неверной ревизией не меняет заказ
    save_url = reverse("web:order_save_draft", args=[order.pk])
    client.post(
        save_url,
        {
            "revision": order.revision + 10,
            "draft_name": "Не должно сохраниться",
            f"qty_{item.line_id}": "5",
        },
    )
    order.refresh_from_db()
    item.refresh_from_db()
    assert order.draft_name == ""
    assert item.qty_requested == Decimal("0.000")

    # Сохранение с актуальной ревизией обновляет название и количество (включая запятую)
    client.post(
        save_url,
        {
            "revision": order.revision,
            "draft_name": "Заказ на пятницу",
            f"qty_{item.line_id}": "2,0",
        },
    )

    order.refresh_from_db()
    item.refresh_from_db()
    assert order.draft_name == "Заказ на пятницу"
    assert item.qty_requested == Decimal("2.000")
    assert order.total_amount == Decimal("1600.00")

    # Оформление заявки очищает active_order_draft_id из сессии
    submit_url = reverse("web:order_submit", args=[order.pk])
    assert client.post(submit_url, {"revision": order.revision}).status_code == 302
    order.refresh_from_db()
    assert order.status == OrderStatus.SENT
    assert ACTIVE_ORDER_DRAFT_SESSION_KEY not in client.session

    # Устаревший ID в сессии очищается на IndexView
    session = client.session
    session[ACTIVE_ORDER_DRAFT_SESSION_KEY] = order.pk
    session.save()
    client.get(reverse("web:index"))
    assert ACTIVE_ORDER_DRAFT_SESSION_KEY not in client.session

    # Чужой пользователь получает 404 на просмотр и отмену
    client.force_login(other)
    assert client.get(reverse("web:order_detail", args=[order.pk])).status_code == 404
    assert (
        client.post(
            reverse("web:order_cancel", args=[order.pk]),
            {"revision": order.revision},
        ).status_code
        == 404
    )
    with pytest.raises(OrderNotFoundError):
        get_order_service().get_user_order(other.pk, order.pk)

@pytest.mark.django_db
def test_batch_add_draft_save_and_zero_qty_cleanup_on_submit() -> None:
    user = _create_user("batch@example.com")
    p1 = _create_product(sku="B-1", name="Сельдь", price=Decimal("200.00"), sort_order=0)
    p2 = _create_product(sku="B-2", name="Скумбрия", price=Decimal("400.00"), sort_order=1)
    service = get_order_service()

    draft, added_count = service.add_items_from_catalog(
        user.pk,
        [(p1.category, p1.sku), (p2.category, p2.sku)],
    )
    assert added_count == 2
    items = list(draft.items.order_by("sort_order"))
    assert [i.qty_requested for i in items] == [Decimal("0.000"), Decimal("0.000")]

    # Оформление черновика из одних нулевых строк отклоняется без их удаления
    with pytest.raises(OrderEmptyError):
        service.submit_order(user.pk, draft.pk, expected_revision=draft.revision)
    assert draft.items.count() == 2

    # Повторное сохранение без изменений не инкрементирует ревизию
    rev_before = draft.revision
    draft, changed = service.update_draft(
        user.pk,
        draft.pk,
        draft_name="",
        qty_by_line_id={items[0].line_id: Decimal("0"), items[1].line_id: Decimal("0")},
        expected_revision=rev_before,
    )
    assert changed is False
    assert draft.revision == rev_before

    # Задаем название и количество только для первой строки, вторую оставляем 0
    draft, changed = service.update_draft(
        user.pk,
        draft.pk,
        draft_name="Опт вторник",
        qty_by_line_id={items[0].line_id: Decimal("1.5"), items[1].line_id: Decimal("0")},
        expected_revision=draft.revision,
    )
    assert changed is True
    assert draft.draft_name == "Опт вторник"
    assert draft.revision == rev_before + 1
    assert "Опт вторник" in draft.draft_title

    # При оформлении нулевая строка удаляется автоматически
    submit_result = service.submit_order(user.pk, draft.pk, expected_revision=draft.revision)
    assert submit_result.removed_zero_count == 1
    assert submit_result.order.status == OrderStatus.SENT
    assert submit_result.order.total_amount == Decimal("300.00")
    assert submit_result.order.items.count() == 1


@pytest.mark.django_db
def test_copy_order_sku_fallback_only_when_unique() -> None:
    user = _create_user("fallback@example.com")
    p_unique = _create_product(category="Старая", sku="UNIQ-1", name="Минтай", price=Decimal("180.00"))
    p_ambig = _create_product(category="Старая", sku="DUP-1", name="Треска", price=Decimal("250.00"))
    service = get_order_service()

    draft, _ = service.add_item_from_catalog(
        user.pk, category=p_unique.category, sku=p_unique.sku, qty_requested=Decimal("2")
    )
    draft, _ = service.add_item_from_catalog(
        user.pk, category=p_ambig.category, sku=p_ambig.sku, qty_requested=Decimal("1"), order_id=draft.pk
    )
    submitted = service.submit_order(user.pk, draft.pk, expected_revision=draft.revision).order

    # p_unique сменил категорию и остался с уникальным sku -> найдется по fallback
    p_unique.category = "Новая"
    p_unique.price = Decimal("210.00")
    p_unique.save(update_fields=["category", "price"])

    # p_ambig переехал в две новые категории с одинаковым sku -> неоднозначный fallback пропускается
    p_ambig.category = "Категория А"
    p_ambig.save(update_fields=["category"])
    _create_product(category="Категория Б", sku="DUP-1", name="Треска Б", price=Decimal("260.00"))

    copy_result = service.copy_order_to_draft(user.pk, submitted.pk)
    copied_items = list(copy_result.order.items.order_by("sort_order"))

    assert len(copied_items) == 1
    assert copied_items[0].sku == "UNIQ-1"
    assert copied_items[0].category == "Новая"
    assert copied_items[0].price == Decimal("210.00")
    assert len(copy_result.skipped_items) == 1   


@pytest.mark.django_db
def test_draft_delivery_expected_at_service_and_web_view(client) -> None:
    user = _create_user("draft-delivery@example.com")
    product = _create_product(sku="DEL-1", price=Decimal("300.00"))
    service = get_order_service()
    tz = timezone.get_current_timezone()

    draft, item = service.add_item_from_catalog(
        user.pk,
        category=product.category,
        sku=product.sku,
        qty_requested=Decimal("1"),
    )
    rev0 = draft.revision

    # Наивный datetime приводится к aware в TIME_ZONE и увеличивает revision
    naive_dt = datetime(2026, 12, 25, 15, 30)
    expected_aware = timezone.make_aware(naive_dt, tz)
    draft, changed = service.update_draft(
        user.pk,
        draft.pk,
        draft_name="",
        qty_by_line_id={item.line_id: Decimal("1")},
        expected_revision=rev0,
        delivery_expected_at=naive_dt,
    )
    assert changed is True
    assert draft.revision == rev0 + 1
    assert draft.delivery_expected_at == expected_aware

    # Повторное сохранение с той же датой не увеличивает revision
    draft, changed = service.update_draft(
        user.pk,
        draft.pk,
        draft_name="",
        qty_by_line_id={item.line_id: Decimal("1")},
        expected_revision=draft.revision,
        delivery_expected_at=expected_aware,
    )
    assert changed is False
    assert draft.revision == rev0 + 1

    # Веб-форма сохраняет новую дату и позволяет очистить поле пустой строкой
    client.force_login(user)
    save_url = reverse("web:order_save_draft", args=[draft.pk])
    resp = client.post(
        save_url,
        {
            "revision": draft.revision,
            "draft_name": "На субботу",
            "delivery_expected_at": "2026-12-26T11:15",
            f"qty_{item.line_id}": "1",
        },
    )
    assert resp.status_code == 302
    draft.refresh_from_db()
    assert draft.delivery_expected_at == timezone.make_aware(
        datetime(2026, 12, 26, 11, 15), tz
    )

    resp_clear = client.post(
        save_url,
        {
            "revision": draft.revision,
            "draft_name": "На субботу",
            "delivery_expected_at": "",
            f"qty_{item.line_id}": "1",
        },
    )
    assert resp_clear.status_code == 302
    draft.refresh_from_db()
    assert draft.delivery_expected_at is None


@pytest.mark.django_db
def test_set_delivery_expected_at_service_and_admin_view(client) -> None:
    buyer = _create_user("admin-delivery-buyer@example.com")
    product = _create_product(sku="DEL-2", price=Decimal("400.00"))
    service = get_order_service()
    tz = timezone.get_current_timezone()

    draft, _ = service.add_item_from_catalog(
        buyer.pk,
        category=product.category,
        sku=product.sku,
        qty_requested=Decimal("1"),
    )

    # В статусе DRAFT метод set_delivery_expected_at запрещен
    with pytest.raises(OrderInvalidStateError):
        service.set_delivery_expected_at(
            draft.pk,
            base_revision=draft.revision,
            delivery_expected_at=datetime(2026, 12, 27, 10, 0, tzinfo=tz),
            source="admin",
        )

    order = service.submit_order(
        buyer.pk, draft.pk, expected_revision=draft.revision
    ).order

    # Устаревшая ревизия отклоняется
    with pytest.raises(OrderRevisionConflictError):
        service.set_delivery_expected_at(
            order.pk,
            base_revision=order.revision + 5,
            delivery_expected_at=datetime(2026, 12, 27, 10, 0, tzinfo=tz),
            source="admin",
        )

    staff = _create_user(
        "staff-delivery@example.com",
        password=ADMIN_PASSWORD,
        is_staff=True,
        is_superuser=False,
    )
    staff.user_permissions.add(Permission.objects.get(codename="view_order"))
    client.force_login(staff)

    set_delivery_url = reverse("admin:orders_order_set_delivery", args=[order.pk])
    assert client.get(set_delivery_url).status_code == 405
    assert (
        client.post(
            set_delivery_url,
            {"base_revision": order.revision, "delivery_expected_at": "2026-12-27T12:00"},
        ).status_code
        == 403
    )

    staff.user_permissions.add(
        Permission.objects.get(codename="manage_order_workflow")
    )
    client.force_login(User.objects.get(pk=staff.pk))

    rev_before = order.revision
    resp = client.post(
        set_delivery_url,
        {
            "base_revision": rev_before,
            "delivery_expected_at": "2026-12-27T12:00",
        },
    )
    assert resp.status_code == 302
    order.refresh_from_db()
    assert order.revision == rev_before + 1
    assert order.delivery_expected_at == timezone.make_aware(
        datetime(2026, 12, 27, 12, 0), tz
    )

    # В терминальном статусе CANCELLED менять дату запрещено
    cancelled = service.cancel_order(
        order.pk, base_revision=order.revision, source="admin"
    )
    with pytest.raises(OrderInvalidStateError):
        service.set_delivery_expected_at(
            cancelled.pk,
            base_revision=cancelled.revision,
            delivery_expected_at=None,
            source="admin",
        )
