"""
Репозиторий B2C-заявок: чтение, пессимистичные блокировки Order (select_for_update),
управление строками OrderItem (line_id, sort_order) и пакетное обновление факта.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.db import connection
from django.db.models import F, Max, QuerySet
from django.utils import timezone

from db.orders.models import Order, OrderItem, OrderStatus


class OrderRepository:
    """Операции персистентности для агрегата Order / OrderItem."""

    @staticmethod
    def _apply_order_options(
        queryset: QuerySet[Order],
        *,
        select_user: bool = False,
        prefetch_items: bool = False,
    ) -> QuerySet[Order]:
        if select_user:
            queryset = queryset.select_related("user")
        if prefetch_items:
            queryset = queryset.prefetch_related("items")
        return queryset

    @staticmethod
    def _require_atomic(method_name: str) -> None:
        if not connection.in_atomic_block:
            raise RuntimeError(
                f"OrderRepository.{method_name}() должен вызываться внутри transaction.atomic()."
            )

    @staticmethod
    def _lock_order_queryset(
        queryset: QuerySet[Order],
        *,
        select_user: bool,
    ) -> QuerySet[Order]:
        if select_user:
            queryset = queryset.select_related("user")
            if connection.vendor == "postgresql":
                return queryset.select_for_update(of=("self",))
        return queryset.select_for_update()

    def get_by_id(
        self,
        order_id: int,
        *,
        select_user: bool = False,
        prefetch_items: bool = False,
    ) -> Order | None:
        qs = self._apply_order_options(
            Order.objects.filter(pk=order_id),
            select_user=select_user,
            prefetch_items=prefetch_items,
        )
        return qs.first()

    def get_by_id_for_user(
        self,
        order_id: int,
        user_id: int,
        *,
        prefetch_items: bool = False,
    ) -> Order | None:
        qs = self._apply_order_options(
            Order.objects.filter(pk=order_id, user_id=user_id),
            prefetch_items=prefetch_items,
        )
        return qs.first()

    def get_by_id_for_update(
        self,
        order_id: int,
        *,
        select_user: bool = False,
    ) -> Order | None:
        """Блокирует строку Order на запись внутри внешней транзакции."""
        self._require_atomic("get_by_id_for_update")
        qs = self._lock_order_queryset(
            Order.objects.filter(pk=order_id),
            select_user=select_user,
        )
        return qs.first()

    def get_by_id_for_user_for_update(
        self,
        order_id: int,
        user_id: int,
    ) -> Order | None:
        """Блокирует строку Order конкретного пользователя внутри внешней транзакции."""
        self._require_atomic("get_by_id_for_user_for_update")
        return (
            Order.objects.select_for_update()
            .filter(pk=order_id, user_id=user_id)
            .first()
        )

    def list_for_user(
        self,
        user_id: int,
        *,
        status: OrderStatus | None = None,
        prefetch_items: bool = False,
    ) -> list[Order]:
        qs = Order.objects.filter(user_id=user_id)
        if status is not None:
            qs = qs.filter(status=status)
        qs = self._apply_order_options(
            qs.order_by("-created_at", "-id"),
            prefetch_items=prefetch_items,
        )
        return list(qs)

    def create_order(
        self,
        user_id: int,
        *,
        status: OrderStatus = OrderStatus.DRAFT,
        draft_name: str = "",
    ) -> Order:
        return Order.objects.create(
            user_id=user_id,
            status=status,
            draft_name=draft_name,
        )

    def save_order(
        self,
        order: Order,
        *,
        update_fields: Sequence[str],
    ) -> None:
        fields = list(dict.fromkeys([*update_fields, "updated_at"]))
        order.save(update_fields=fields)

    def delete_order(self, order: Order) -> None:
        """Физически удаляет заказ (используется строго для DRAFT; каскадом удаляет OrderItem)."""
        order.delete()

    def list_items(self, order_id: int) -> list[OrderItem]:
        return list(
            OrderItem.objects.filter(order_id=order_id).order_by("sort_order", "id")
        )

    def count_items(self, order_id: int) -> int:
        return OrderItem.objects.filter(order_id=order_id).count()

    def get_item_by_line_id(
        self,
        order_id: int,
        line_id: UUID,
    ) -> OrderItem | None:
        return OrderItem.objects.filter(
            order_id=order_id,
            line_id=line_id,
        ).first()

    def get_next_sort_order(self, order_id: int) -> int:
        max_order = OrderItem.objects.filter(order_id=order_id).aggregate(
            max_order=Max("sort_order")
        )["max_order"]
        return 0 if max_order is None else max_order + 1

    def shift_sort_orders_after(
        self,
        order_id: int,
        after_sort_order: int,
        *,
        now: datetime | None = None,
    ) -> None:
        """Сдвигает sort_order последующих строк на +1 для вставки дубликата сразу за оригиналом."""
        current_time = now if now is not None else timezone.now()
        OrderItem.objects.filter(
            order_id=order_id,
            sort_order__gt=after_sort_order,
        ).update(
            sort_order=F("sort_order") + 1,
            updated_at=current_time,
        )

    def create_item(
        self,
        order: Order,
        *,
        category: str,
        sku: str,
        name: str,
        unit: str,
        qty_requested: Decimal,
        price: Decimal,
        line_total: Decimal,
        sort_order: int,
        line_id: UUID | None = None,
    ) -> OrderItem:
        kwargs: dict[str, Any] = {
            "order": order,
            "sort_order": sort_order,
            "category": category,
            "sku": sku,
            "name": name,
            "unit": unit,
            "qty_requested": qty_requested,
            "price": price,
            "line_total": line_total,
        }
        if line_id is not None:
            kwargs["line_id"] = line_id
        return OrderItem.objects.create(**kwargs)

    def bulk_create_items(
        self,
        items: Sequence[OrderItem],
    ) -> list[OrderItem]:
        if not items:
            return []
        return list(OrderItem.objects.bulk_create(items, batch_size=500))

    def update_item_qty_and_total(
        self,
        item: OrderItem,
        *,
        qty_requested: Decimal,
        line_total: Decimal,
    ) -> None:
        item.qty_requested = qty_requested
        item.line_total = line_total
        item.save(update_fields=["qty_requested", "line_total", "updated_at"])

    def bulk_update_items_qty(
        self,
        items: Sequence[OrderItem],
        *,
        now: datetime | None = None,
    ) -> None:
        if not items:
            return
        current_time = now if now is not None else timezone.now()
        for item in items:
            item.updated_at = current_time
        OrderItem.objects.bulk_update(
            items,
            fields=["qty_requested", "line_total", "updated_at"],
            batch_size=500,
        )
    
    def bulk_update_items_facts(
        self,
        items: Sequence[OrderItem],
        *,
        now: datetime | None = None,
    ) -> None:
        if not items:
            return
        current_time = now if now is not None else timezone.now()
        for item in items:
            item.updated_at = current_time
        OrderItem.objects.bulk_update(
            items,
            fields=["qty_fact", "price", "line_total", "updated_at"],
            batch_size=500,
        )

    def delete_item(self, item: OrderItem) -> None:
        item.delete()

    def delete_zero_qty_items(self, order_id: int) -> int:
        """Удаляет строки черновика с qty_requested == 0 и возвращает число удаленных строк."""
        deleted, _ = OrderItem.objects.filter(
            order_id=order_id,
            qty_requested=Decimal("0"),
        ).delete()
        return deleted    