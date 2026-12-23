"""
Прикладной сервис управления B2C-заявками: ведение нескольких черновиков DRAFT,
машина состояний (DRAFT -> SENT -> [NEEDS_CONFIRMATION ->] IN_PROGRESS -> READY -> RECEIVED
+ CANCELLED до RECEIVED), контроль revision под select_for_update() и локальный пересчет сумм.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import io
from typing import Any, BinaryIO, Literal
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from core.dto import (
    OrderActorSource,
    OrderFactLineData,
    OrderFactSource,
    OrderFactUpdateData,
    OrderNotificationConfig,
    OrderXlsxDocument,
    OrderXlsxLine,
)
from core.exceptions import (
    OrderAccessDeniedError,
    OrderEmptyError,
    OrderFactFileTooLargeError,
    OrderFactParseError,
    OrderFactValidationError,
    OrderInvalidStateError,
    OrderItemNotFoundError,
    OrderNotFoundError,
    OrderProductNotFoundError,
    OrderRevisionConflictError,
    OrderValidationError,
    RowError,
)
from core.interfaces import IOrderFactXlsxParser, IOrderXlsxRenderer
from db.catalog.repositories import CatalogRepository
from db.orders.models import Order, OrderItem, OrderStatus
from db.orders.repositories import OrderRepository
from db.tasks.repositories import TaskRepository
from db.users.models import OrderAccessStatus
from db.users.repositories import UserRepository

ZERO_DECIMAL = Decimal("0")
ZERO_MONEY = Decimal("0.00")
ZERO_QTY = Decimal("0.000")
MONEY_QUANT = Decimal("0.01")
QTY_QUANT = Decimal("0.001")
MAX_QTY = Decimal("999999999.999")
MAX_PRICE = Decimal("9999999999.99")
MAX_AMOUNT = Decimal("999999999999.99")
MAX_QTY_DECIMALS = 3
MAX_PRICE_DECIMALS = 2
MAX_DRAFT_NAME_LEN = 120
_SEND_ORDER_EMAIL_TASK_TYPE = "send_order_email"
_SEND_ORDER_EMAIL_SCHEMA_VERSION = 1

FACTS_ALLOWED_STATUSES: frozenset[OrderStatus] = frozenset(
    {
        OrderStatus.SENT,
        OrderStatus.NEEDS_CONFIRMATION,
        OrderStatus.IN_PROGRESS,
        OrderStatus.READY,
    }
)
CANCELLABLE_STATUSES: frozenset[OrderStatus] = frozenset(
    {
        OrderStatus.SENT,
        OrderStatus.NEEDS_CONFIRMATION,
        OrderStatus.IN_PROGRESS,
        OrderStatus.READY,
    }
)


@dataclass(frozen=True, slots=True)
class OrderCopyResult:
    """Результат копирования заявки в новый черновик с актуальными ценами."""

    order: Order
    skipped_items: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class OrderSubmitResult:
    """Результат оформления черновика (включая число удаленных строк с qty_requested=0)."""

    order: Order
    removed_zero_count: int = 0

def _has_excess_decimals(value: Decimal, max_decimals: int) -> bool:
    exponent = value.normalize().as_tuple().exponent
    return isinstance(exponent, int) and -exponent > max_decimals


def _normalize_qty(
    value: Decimal,
    *,
    allow_zero: bool,
    field_label: str,
) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise OrderValidationError(f"Поле «{field_label}» должно быть конечным числом.")
    if allow_zero:
        if value < ZERO_DECIMAL:
            raise OrderValidationError(
                f"Поле «{field_label}» не может быть отрицательным."
            )
    elif value <= ZERO_DECIMAL:
        raise OrderValidationError(
            f"Поле «{field_label}» должно быть больше нуля."
        )
    if value > MAX_QTY:
        raise OrderValidationError(
            f"Поле «{field_label}» превышает допустимый предел."
        )
    if _has_excess_decimals(value, MAX_QTY_DECIMALS):
        raise OrderValidationError(
            f"Поле «{field_label}» допускает не более {MAX_QTY_DECIMALS} знаков после запятой."
        )
    return value.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)


def _normalize_price(
    value: Decimal,
    *,
    allow_zero: bool,
) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise OrderValidationError("Цена должна быть конечным числом.")
    if allow_zero:
        if value < ZERO_DECIMAL:
            raise OrderValidationError("Цена не может быть отрицательной.")
    elif value <= ZERO_DECIMAL:
        raise OrderValidationError("Цена при ненулевом количестве должна быть больше нуля.")
    if value > MAX_PRICE:
        raise OrderValidationError("Цена превышает допустимый предел.")
    if _has_excess_decimals(value, MAX_PRICE_DECIMALS):
        raise OrderValidationError(
            f"Цена допускает не более {MAX_PRICE_DECIMALS} знаков после запятой."
        )
    return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _calc_line_total(qty: Decimal, price: Decimal) -> Decimal:
    total = (qty * price).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    if total > MAX_AMOUNT:
        raise OrderValidationError("Сумма строки превышает допустимый предел.")
    return total


def _calc_order_total(items: Sequence[OrderItem]) -> Decimal:
    total = sum((item.line_total for item in items), ZERO_MONEY).quantize(
        MONEY_QUANT,
        rounding=ROUND_HALF_UP,
    )
    if total > MAX_AMOUNT:
        raise OrderValidationError("Итоговая сумма заявки превышает допустимый предел.")
    return total


class OrderService:
    """Сценарии формирования, модерации и жизненного цикла B2C-заявок."""

    def __init__(
        self,
        *,
        order_repository: OrderRepository,
        catalog_repository: CatalogRepository,
        user_repository: UserRepository,
        xlsx_renderer: IOrderXlsxRenderer | None = None,
        fact_xlsx_parser: IOrderFactXlsxParser | None = None,
        max_upload_bytes: int = 5 * 1024 * 1024,
        task_repository: TaskRepository | None = None,
        notification_config_provider: Callable[[], OrderNotificationConfig]
        | None = None,
    ) -> None:
        if max_upload_bytes <= 0:
            raise ValueError("max_upload_bytes должен быть положительным.")
        self._order_repository = order_repository
        self._catalog_repository = catalog_repository
        self._user_repository = user_repository
        self._xlsx_renderer = xlsx_renderer
        self._fact_xlsx_parser = fact_xlsx_parser
        self._max_upload_bytes = max_upload_bytes
        self._task_repository = task_repository
        self._notification_config_provider = notification_config_provider

    def _get_notification_config(self) -> OrderNotificationConfig:
        if self._notification_config_provider is None:
            return OrderNotificationConfig()
        return self._notification_config_provider()

    def _enqueue_order_email(
        self,
        *,
        order_id: int,
        revision: int,
        trigger: Literal[
            "submitted",
            "needs_confirmation",
            "confirmed",
            "ready",
            "cancelled",
        ],
        recipient_kind: Literal["internal", "client"],
        actor_source: OrderActorSource | None = None,
    ) -> None:
        if self._task_repository is None:
            return
        cfg = self._get_notification_config()
        if recipient_kind == "internal":
            if not cfg.orders_notify_emails:
                return
        elif trigger == "needs_confirmation":
            if not cfg.notify_client_on_needs_confirmation:
                return
        elif trigger == "confirmed":
            if not cfg.notify_client_on_confirmed:
                return
        elif trigger == "ready":
            if not cfg.notify_client_on_ready:
                return
        else:
            return

        payload: dict[str, Any] = {
            "order_id": order_id,
            "revision": revision,
            "trigger": trigger,
            "recipient_kind": recipient_kind,
        }
        if actor_source is not None:
            payload["actor_source"] = actor_source

        self._task_repository.enqueue(
            _SEND_ORDER_EMAIL_TASK_TYPE,
            payload,
            schema_version=_SEND_ORDER_EMAIL_SCHEMA_VERSION,
        )

    def _require_order_access(self, user_id: int) -> None:
        user = self._user_repository.get_by_id(user_id)
        if (
            user is None
            or not user.is_active
            or user.order_access_status != OrderAccessStatus.APPROVED
        ):
            raise OrderAccessDeniedError(
                "Оформление и редактирование заявок доступно только после подтверждения допуска."
            )

    @staticmethod
    def _assert_revision(order: Order, expected_revision: int) -> None:
        if order.revision != expected_revision:
            raise OrderRevisionConflictError(
                expected_revision=expected_revision,
                actual_revision=order.revision,
            )

    def _lock_user_order(self, order_id: int, user_id: int) -> Order:
        order = self._order_repository.get_by_id_for_user_for_update(
            order_id, user_id
        )
        if order is None:
            raise OrderNotFoundError(f"Заявка #{order_id} не найдена.")
        return order

    def _lock_order(self, order_id: int) -> Order:
        order = self._order_repository.get_by_id_for_update(order_id)
        if order is None:
            raise OrderNotFoundError(f"Заявка #{order_id} не найдена.")
        return order

    def _recalculate_draft_total_and_bump_revision(self, order: Order) -> None:
        items = self._order_repository.list_items(order.pk)
        order.total_amount = _calc_order_total(items)
        order.revision += 1
        self._order_repository.save_order(
            order,
            update_fields=["total_amount", "revision"],
        )

    # ------------------------------------------------------------------
    # Чтение (просмотр истории доступен при любом order_access_status)
    # ------------------------------------------------------------------

    def list_user_orders(
        self,
        user_id: int,
        *,
        status: OrderStatus | None = None,
        prefetch_items: bool = False,
    ) -> list[Order]:
        return self._order_repository.list_for_user(
            user_id,
            status=status,
            prefetch_items=prefetch_items,
        )

    def get_user_order(
        self,
        user_id: int,
        order_id: int,
        *,
        prefetch_items: bool = True,
    ) -> Order:
        order = self._order_repository.get_by_id_for_user(
            order_id,
            user_id,
            prefetch_items=prefetch_items,
        )
        if order is None:
            raise OrderNotFoundError(f"Заявка #{order_id} не найдена.")
        return order

    def get_order(
        self,
        order_id: int,
        *,
        select_user: bool = True,
        prefetch_items: bool = True,
    ) -> Order:
        order = self._order_repository.get_by_id(
            order_id,
            select_user=select_user,
            prefetch_items=prefetch_items,
        )
        if order is None:
            raise OrderNotFoundError(f"Заявка #{order_id} не найдена.")
        return order

    # ------------------------------------------------------------------
    # Round-trip экспорт/импорт .xlsx (Этапы 8.2 и 8.3)
    # ------------------------------------------------------------------

    def render_order_xlsx(
        self,
        order: Order,
        *,
        prefill_fact_if_sent: bool = False,
    ) -> bytes:
        """
        Рендерит бланк заявки .xlsx строго в памяти из уже загруженного Order
        (без повторного запроса к БД и без записи в /app/cache).
        """
        if self._xlsx_renderer is None:
            raise RuntimeError("xlsx_renderer не настроен в OrderService.")

        items = tuple(
            OrderXlsxLine(
                line_id=item.line_id,
                category=item.category,
                sku=item.sku,
                name=item.name,
                unit=item.unit,
                qty_requested=item.qty_requested,
                qty_fact=item.qty_fact,
                price=item.price,
            )
            for item in order.items.all()
        )
        document = OrderXlsxDocument(
            order_id=order.pk,
            base_revision=order.revision,
            status_label=order.get_status_display(),
            client_email=order.user.email,
            client_phone=getattr(order.user, "phone", "") or "",
            draft_name=order.draft_name,
            submitted_at=order.submitted_at,
            delivery_expected_at=order.delivery_expected_at,
            items=items,
            prefill_fact_from_requested=(
                prefill_fact_if_sent
                and order.status in {OrderStatus.SENT, OrderStatus.IN_PROGRESS}
            ),
        )
        return self._xlsx_renderer.render(document)

    def export_order_xlsx(
        self,
        order_id: int,
        *,
        user_id: int | None = None,
        prefill_fact_if_sent: bool = False,
    ) -> tuple[Order, bytes]:
        """
        Рендерит бланк заявки .xlsx строго в памяти (без записи в /app/cache).
        При переданном user_id проверяет владельца заявки.
        """
        order = self._order_repository.get_by_id(
            order_id,
            select_user=True,
            prefetch_items=True,
        )
        if order is None or (user_id is not None and order.user_id != user_id):
            raise OrderNotFoundError(f"Заявка #{order_id} не найдена.")
        return order, self.render_order_xlsx(
            order, prefill_fact_if_sent=prefill_fact_if_sent
        )

    def import_facts_from_xlsx(
        self,
        stream: BinaryIO,
        *,
        expected_order_id: int,
        source: OrderFactSource = "admin",
        expected_revision: int | None = None,
    ) -> Order:
        """
        Проверяет лимит размера и разбирает .xlsx строго до открытия transaction.atomic(),
        затем применяет факт и цены через единый метод apply_facts().
        """
        if self._fact_xlsx_parser is None:
            raise RuntimeError("fact_xlsx_parser не настроен в OrderService.")

        if not stream.seekable():
            raise OrderFactParseError(
                [(None, "Поток файла .xlsx не поддерживает позиционирование (seek).")]
            )

        stream.seek(0, io.SEEK_END)
        raw_size = stream.tell()
        stream.seek(0)
        if raw_size > self._max_upload_bytes:
            raise OrderFactFileTooLargeError(
                "Размер файла факта по заявке превышает допустимый лимит "
                f"({self._max_upload_bytes} байт)."
            )

        parsed = self._fact_xlsx_parser.parse(stream)
        if expected_revision is not None:
            parsed = replace(parsed, base_revision=expected_revision)
        return self.apply_facts(
            parsed,
            source=source,
            expected_order_id=expected_order_id,
        )
    
    # ------------------------------------------------------------------
    # Работа с черновиками DRAFT (клиент)
    # ------------------------------------------------------------------

    def create_draft(self, user_id: int) -> Order:
        with transaction.atomic():
            self._require_order_access(user_id)
            return self._order_repository.create_order(
                user_id,
                status=OrderStatus.DRAFT,
            )

    def add_item_from_catalog(
        self,
        user_id: int,
        *,
        category: str,
        sku: str,
        qty_requested: Decimal = Decimal("1"),
        order_id: int | None = None,
        expected_revision: int | None = None,
    ) -> tuple[Order, OrderItem]:
        qty = _normalize_qty(
            qty_requested,
            allow_zero=False,
            field_label="Количество",
        )
        with transaction.atomic():
            self._require_order_access(user_id)
            product = self._catalog_repository.get_by_category_and_sku(
                category, sku
            )
            if product is None:
                raise OrderProductNotFoundError(
                    f"Позиция «{sku}» не найдена в актуальном прайс-листе."
                )

            price = product.price.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            line_total = _calc_line_total(qty, price)

            if order_id is None:
                order = self._order_repository.create_order(
                    user_id,
                    status=OrderStatus.DRAFT,
                )
                item = self._order_repository.create_item(
                    order,
                    category=product.category,
                    sku=product.sku,
                    name=product.name,
                    unit=product.unit,
                    qty_requested=qty,
                    price=price,
                    line_total=line_total,
                    sort_order=0,
                )
                order.total_amount = line_total
                self._order_repository.save_order(
                    order,
                    update_fields=["total_amount"],
                )
                return order, item

            order = self._lock_user_order(order_id, user_id)
            if expected_revision is not None:
                self._assert_revision(order, expected_revision)
            if order.status != OrderStatus.DRAFT:
                raise OrderInvalidStateError(
                    "Добавлять позиции можно только в черновик заявки."
                )

            next_sort = self._order_repository.get_next_sort_order(order.pk)
            item = self._order_repository.create_item(
                order,
                category=product.category,
                sku=product.sku,
                name=product.name,
                unit=product.unit,
                qty_requested=qty,
                price=price,
                line_total=line_total,
                sort_order=next_sort,
            )
            self._recalculate_draft_total_and_bump_revision(order)
            return order, item

    def add_items_from_catalog(
        self,
        user_id: int,
        keys: Sequence[tuple[str, str]],
        *,
        order_id: int | None = None,
        expected_revision: int | None = None,
    ) -> tuple[Order, int]:
        """
        Пакетно добавляет выбранные на витрине позиции в новый или существующий DRAFT
        с начальным количеством 0 и суммой 0.00 (одна транзакция, один revision++).
        """
        if not keys:
            raise OrderValidationError(
                "Выберите хотя бы одну позицию из прайс-листа."
            )

        with transaction.atomic():
            self._require_order_access(user_id)
            catalog_map = self._catalog_repository.get_map_by_keys(keys)
            products = []
            for category, sku in keys:
                product = catalog_map.get((category, sku))
                if product is None:
                    raise OrderProductNotFoundError(
                        f"Позиция «{sku}» не найдена в актуальном прайс-листе."
                    )
                products.append(product)

            is_new = order_id is None
            if is_new:
                order = self._order_repository.create_order(
                    user_id,
                    status=OrderStatus.DRAFT,
                )
                start_sort = 0
            else:
                assert order_id is not None
                order = self._lock_user_order(order_id, user_id)
                if expected_revision is not None:
                    self._assert_revision(order, expected_revision)
                if order.status != OrderStatus.DRAFT:
                    raise OrderInvalidStateError(
                        "Добавлять позиции можно только в черновик заявки."
                    )
                start_sort = self._order_repository.get_next_sort_order(order.pk)

            new_items = [
                OrderItem(
                    order=order,
                    sort_order=start_sort + idx,
                    category=product.category,
                    sku=product.sku,
                    name=product.name,
                    unit=product.unit,
                    qty_requested=ZERO_QTY,
                    qty_fact=None,
                    price=product.price.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
                    line_total=ZERO_MONEY,
                )
                for idx, product in enumerate(products)
            ]
            self._order_repository.bulk_create_items(new_items)
            if not is_new:
                self._recalculate_draft_total_and_bump_revision(order)
            return order, len(new_items)        

    def copy_order_to_draft(
        self,
        user_id: int,
        source_order_id: int,
    ) -> OrderCopyResult:
        """
        Создает новый DRAFT на основе существующей заявки пользователя.
        Переносит category/sku/name/unit/qty_requested без старых qty_fact;
        цены и атрибуты берет из актуального прайса; отсутствующие позиции пропускает.
        """
        with transaction.atomic():
            self._require_order_access(user_id)
            source_order = self._order_repository.get_by_id_for_user(
                source_order_id, user_id
            )
            if source_order is None:
                raise OrderNotFoundError(f"Заявка #{source_order_id} не найдена.")

            source_items = self._order_repository.list_items(source_order.pk)
            exact_map, unique_sku_map = self._catalog_repository.get_lookup_for_copy(
                [(item.category, item.sku) for item in source_items]
            )

            new_order = self._order_repository.create_order(
                user_id,
                status=OrderStatus.DRAFT,
                draft_name=source_order.draft_name,
            )
            new_items: list[OrderItem] = []
            skipped_items: list[str] = []
            for src in source_items:
                product = exact_map.get((src.category, src.sku)) or unique_sku_map.get(
                    src.sku
                )
                if product is None:
                    skipped_items.append(f"{src.name} ({src.sku})")
                    continue
                price = product.price.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
                qty = src.qty_requested.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
                line_total = _calc_line_total(qty, price)
                new_items.append(
                    OrderItem(
                        order=new_order,
                        sort_order=len(new_items),
                        category=product.category,
                        sku=product.sku,
                        name=product.name,
                        unit=product.unit,
                        qty_requested=qty,
                        qty_fact=None,
                        price=price,
                        line_total=line_total,
                    )
                )

            self._order_repository.bulk_create_items(new_items)
            new_order.total_amount = _calc_order_total(new_items)
            self._order_repository.save_order(
                new_order,
                update_fields=["total_amount"],
            )
            return OrderCopyResult(
                order=new_order,
                skipped_items=tuple(skipped_items),
            )

    def update_draft(
        self,
        user_id: int,
        order_id: int,
        *,
        draft_name: str,
        qty_by_line_id: Mapping[UUID, Decimal],
        expected_revision: int,
        delivery_expected_at: datetime | None = None,
    ) -> tuple[Order, bool]:
        """
        Пакетно сохраняет название черновика и количества строк за одну транзакцию
        и один revision++. При отсутствии фактических изменений revision не растет.
        """
        cleaned_name = draft_name.strip()
        if len(cleaned_name) > MAX_DRAFT_NAME_LEN:
            raise OrderValidationError(
                f"Название черновика не может быть длиннее {MAX_DRAFT_NAME_LEN} символов."
            )

        normalized_delivery = delivery_expected_at
        if normalized_delivery is not None and timezone.is_naive(normalized_delivery):
            normalized_delivery = timezone.make_aware(
                normalized_delivery,
                timezone.get_current_timezone(),
            )
        
        normalized_qtys: dict[UUID, Decimal] = {}
        for line_id, raw_qty in qty_by_line_id.items():
            normalized_qtys[line_id] = _normalize_qty(
                raw_qty,
                allow_zero=True,
                field_label="Количество",
            )

        with transaction.atomic():
            self._require_order_access(user_id)
            order = self._lock_user_order(order_id, user_id)
            self._assert_revision(order, expected_revision)
            if order.status != OrderStatus.DRAFT:
                raise OrderInvalidStateError(
                    "Редактировать можно только черновик заявки."
                )

            items = self._order_repository.list_items(order.pk)
            items_by_line_id = {item.line_id: item for item in items}
            changed_items: list[OrderItem] = []
            for line_id, qty in normalized_qtys.items():
                item = items_by_line_id.get(line_id)
                if item is None:
                    raise OrderItemNotFoundError("Строка заявки не найдена.")
                if item.qty_requested != qty:
                    item.qty_requested = qty
                    item.line_total = _calc_line_total(qty, item.price)
                    changed_items.append(item)

            name_changed = cleaned_name != order.draft_name
            delivery_changed = normalized_delivery != order.delivery_expected_at
            if not changed_items and not name_changed and not delivery_changed:
                return order, False

            if changed_items:
                self._order_repository.bulk_update_items_qty(
                    changed_items,
                    now=timezone.now(),
                )
            order.draft_name = cleaned_name
            order.delivery_expected_at = normalized_delivery
            order.total_amount = _calc_order_total(items)
            order.revision += 1
            self._order_repository.save_order(
                order,
                update_fields=[
                    "draft_name",
                    "delivery_expected_at",
                    "total_amount",
                    "revision",
                ],
            )
            return order, True

    def update_item_qty(
        self,
        user_id: int,
        order_id: int,
        line_id: UUID,
        *,
        qty_requested: Decimal,
        expected_revision: int,
    ) -> Order:
        qty = _normalize_qty(
            qty_requested,
            allow_zero=False,
            field_label="Количество",
        )
        with transaction.atomic():
            self._require_order_access(user_id)
            order = self._lock_user_order(order_id, user_id)
            self._assert_revision(order, expected_revision)
            if order.status != OrderStatus.DRAFT:
                raise OrderInvalidStateError(
                    "Редактировать количество можно только в черновике заявки."
                )

            item = self._order_repository.get_item_by_line_id(order.pk, line_id)
            if item is None:
                raise OrderItemNotFoundError("Строка заявки не найдена.")

            line_total = _calc_line_total(qty, item.price)
            self._order_repository.update_item_qty_and_total(
                item,
                qty_requested=qty,
                line_total=line_total,
            )
            self._recalculate_draft_total_and_bump_revision(order)
            return order

    def duplicate_item(
        self,
        user_id: int,
        order_id: int,
        line_id: UUID,
        *,
        expected_revision: int,
    ) -> tuple[Order, OrderItem]:
        with transaction.atomic():
            self._require_order_access(user_id)
            order = self._lock_user_order(order_id, user_id)
            self._assert_revision(order, expected_revision)
            if order.status != OrderStatus.DRAFT:
                raise OrderInvalidStateError(
                    "Дублировать строки можно только в черновике заявки."
                )

            source_item = self._order_repository.get_item_by_line_id(
                order.pk, line_id
            )
            if source_item is None:
                raise OrderItemNotFoundError("Строка заявки не найдена.")

            now = timezone.now()
            self._order_repository.shift_sort_orders_after(
                order.pk,
                source_item.sort_order,
                now=now,
            )
            duplicated = self._order_repository.create_item(
                order,
                category=source_item.category,
                sku=source_item.sku,
                name=source_item.name,
                unit=source_item.unit,
                qty_requested=source_item.qty_requested,
                price=source_item.price,
                line_total=source_item.line_total,
                sort_order=source_item.sort_order + 1,
            )
            self._recalculate_draft_total_and_bump_revision(order)
            return order, duplicated

    def remove_item(
        self,
        user_id: int,
        order_id: int,
        line_id: UUID,
        *,
        expected_revision: int,
    ) -> Order:
        with transaction.atomic():
            self._require_order_access(user_id)
            order = self._lock_user_order(order_id, user_id)
            self._assert_revision(order, expected_revision)
            if order.status != OrderStatus.DRAFT:
                raise OrderInvalidStateError(
                    "Удалять строки можно только из черновика заявки."
                )

            item = self._order_repository.get_item_by_line_id(order.pk, line_id)
            if item is None:
                raise OrderItemNotFoundError("Строка заявки не найдена.")

            self._order_repository.delete_item(item)
            self._recalculate_draft_total_and_bump_revision(order)
            return order

    def delete_draft(
        self,
        user_id: int,
        order_id: int,
        *,
        expected_revision: int,
    ) -> None:
        """Физически удаляет черновик (hard delete каскадом; без CANCELLED/outbox/email)."""
        with transaction.atomic():
            order = self._lock_user_order(order_id, user_id)
            self._assert_revision(order, expected_revision)
            if order.status != OrderStatus.DRAFT:
                raise OrderInvalidStateError(
                    "Удалить можно только черновик; оформленную заявку необходимо отменить."
                )
            self._order_repository.delete_order(order)

    # ------------------------------------------------------------------
    # Переходы жизненного цикла
    # ------------------------------------------------------------------

    def submit_order(
        self,
        user_id: int,
        order_id: int,
        *,
        expected_revision: int,
    ) -> OrderSubmitResult:
        """
        DRAFT -> SENT (строго клиент; удаляет строки с qty_requested == 0
        и замораживает оставшиеся строки без пересчета цен из каталога).
        """
        with transaction.atomic():
            self._require_order_access(user_id)
            order = self._lock_user_order(order_id, user_id)
            self._assert_revision(order, expected_revision)
            if order.status != OrderStatus.DRAFT:
                raise OrderInvalidStateError(
                    "Оформить можно только заявку в статусе «Черновик»."
                )

            removed_zero_count = self._order_repository.delete_zero_qty_items(
                order.pk
            )
            items = self._order_repository.list_items(order.pk)
            if not items:
                raise OrderEmptyError(
                    "Невозможно оформить заявку: укажите количество больше нуля хотя бы для одной позиции."
                )

            now = timezone.now()
            order.total_amount = _calc_order_total(items)
            order.status = OrderStatus.SENT
            order.submitted_at = now
            order.revision += 1
            self._order_repository.save_order(
                order,
                update_fields=["total_amount", "status", "submitted_at", "revision"],
            )
            self._enqueue_order_email(
                order_id=order.pk,
                revision=order.revision,
                trigger="submitted",
                recipient_kind="internal",
            )
            return OrderSubmitResult(
                order=order,
                removed_zero_count=removed_zero_count,
            )

    def mark_in_progress(
        self,
        order_id: int,
        *,
        base_revision: int,
        source: OrderFactSource,
    ) -> Order:
        """SENT -> IN_PROGRESS (admin / 1c), если согласование условий не требуется."""
        with transaction.atomic():
            order = self._lock_order(order_id)
            self._assert_revision(order, base_revision)
            if order.status != OrderStatus.SENT:
                raise OrderInvalidStateError(
                    "Принять в работу можно только заявку в статусе «Отправлена»."
                )

            order.status = OrderStatus.IN_PROGRESS
            order.revision += 1
            self._order_repository.save_order(
                order,
                update_fields=["status", "revision"],
            )
            return order
    
    def apply_facts(
        self,
        data: OrderFactUpdateData,
        *,
        source: OrderFactSource,
        expected_order_id: int | None = None,
    ) -> Order:
        """
        SENT | NEEDS_CONFIRMATION -> NEEDS_CONFIRMATION; IN_PROGRESS | READY -> READY (admin / 1c).
        Единый метод для формы /admin/ (8.1), обратной загрузки .xlsx (8.3) и ORDER_SYNC (8.4).
        Все нарушения по строкам собираются за один проход в OrderFactValidationError.
        """
        if expected_order_id is not None and data.order_id != expected_order_id:
            raise OrderFactValidationError(
                [
                    (
                        None,
                        f"Файл относится к заявке #{data.order_id}, "
                        f"ожидалась заявка #{expected_order_id}.",
                    )
                ]
            )

        with transaction.atomic():
            order = self._lock_order(data.order_id)
            self._assert_revision(order, data.base_revision)
            if order.status not in FACTS_ALLOWED_STATUSES:
                raise OrderInvalidStateError(
                    "Применить факт и цены можно только для заявки в статусе "
                    "«Отправлена», «Требует подтверждения», «В работе» "
                    "или «Готова к выдаче»."
                )

            existing_items = self._order_repository.list_items(order.pk)
            items_by_line_id: dict[UUID, OrderItem] = {
                item.line_id: item for item in existing_items
            }

            errors: list[RowError] = []
            if data.delivery_expected_at is not None and timezone.is_naive(
                data.delivery_expected_at
            ):
                errors.append(
                    (None, "Ожидаемая дата доставки должна содержать часовой пояс.")
                )
                
            seen_line_ids: set[UUID] = set()
            validated_updates: list[tuple[OrderItem, Decimal, Decimal, Decimal]] = []

            for line in data.items:
                if line.line_id in seen_line_ids:
                    errors.append(
                        (
                            line.source_row,
                            f"Дублирующийся идентификатор строки line_id={line.line_id}.",
                        )
                    )
                    continue
                seen_line_ids.add(line.line_id)

                item = items_by_line_id.get(line.line_id)
                if item is None:
                    errors.append(
                        (
                            line.source_row,
                            f"Неизвестный идентификатор строки line_id={line.line_id}.",
                        )
                    )
                    continue

                line_errors = self._validate_fact_line(line)
                if line_errors:
                    errors.extend(line_errors)
                    continue

                qty_fact = line.qty_fact.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
                price = line.price.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
                try:
                    line_total = _calc_line_total(qty_fact, price)
                except OrderValidationError as exc:
                    errors.append((line.source_row, str(exc)))
                    continue
                validated_updates.append((item, qty_fact, price, line_total))

            missing_line_ids = [
                item.line_id
                for item in existing_items
                if item.line_id not in seen_line_ids
            ]
            for missing_id in missing_line_ids:
                errors.append(
                    (
                        None,
                        f"Отсутствует строка заявки line_id={missing_id} "
                        "(для отсутствующей позиции укажите qty_fact=0).",
                    )
                )

            if errors:
                raise OrderFactValidationError(errors)

            updated_items: list[OrderItem] = []
            for item, qty_fact, price, line_total in validated_updates:
                item.qty_fact = qty_fact
                item.price = price
                item.line_total = line_total
                updated_items.append(item)

            try:
                order_total = _calc_order_total(updated_items)
            except OrderValidationError as exc:
                raise OrderFactValidationError([(None, str(exc))]) from exc

            if order.status in {
                OrderStatus.SENT,
                OrderStatus.NEEDS_CONFIRMATION,
            }:
                target_status = OrderStatus.NEEDS_CONFIRMATION
                email_trigger: Literal["needs_confirmation", "ready"] = (
                    "needs_confirmation"
                )
            else:
                target_status = OrderStatus.READY
                email_trigger = "ready"
            
            now = timezone.now()
            self._order_repository.bulk_update_items_facts(updated_items, now=now)
            order.delivery_expected_at = data.delivery_expected_at
            order.total_amount = order_total
            order.status = target_status
            order.revision += 1
            self._order_repository.save_order(
                order,
                update_fields=[
                    "delivery_expected_at",
                    "total_amount",
                    "status",
                    "revision",
                ],
            )
            self._enqueue_order_email(
                order_id=order.pk,
                revision=order.revision,
                trigger=email_trigger,
                recipient_kind="client",
            )
            return order

    @staticmethod
    def _validate_fact_line(line: OrderFactLineData) -> list[RowError]:
        row_errors: list[RowError] = []
        qty_valid = True
        try:
            qty_fact = _normalize_qty(
                line.qty_fact,
                allow_zero=True,
                field_label="Факт",
            )
        except OrderValidationError as exc:
            qty_valid = False
            qty_fact = ZERO_DECIMAL
            row_errors.append((line.source_row, str(exc)))

        allow_zero_price = qty_valid and qty_fact == ZERO_DECIMAL
        try:
            _normalize_price(line.price, allow_zero=allow_zero_price)
        except OrderValidationError as exc:
            row_errors.append((line.source_row, str(exc)))

        return row_errors

    def confirm_order(
        self,
        user_id: int,
        order_id: int,
        *,
        expected_revision: int,
    ) -> Order:
        """NEEDS_CONFIRMATION -> IN_PROGRESS (исключительно клиент)."""
        with transaction.atomic():
            order = self._lock_user_order(order_id, user_id)
            self._assert_revision(order, expected_revision)
            if order.status != OrderStatus.NEEDS_CONFIRMATION:
                raise OrderInvalidStateError(
                    "Подтвердить условия можно только для заявки в статусе «Требует подтверждения»."
                )

            order.status = OrderStatus.IN_PROGRESS
            order.confirmed_at = timezone.now()
            order.revision += 1
            self._order_repository.save_order(
                order,
                update_fields=["status", "confirmed_at", "revision"],
            )
            self._enqueue_order_email(
                order_id=order.pk,
                revision=order.revision,
                trigger="confirmed",
                recipient_kind="internal",
            )
            self._enqueue_order_email(
                order_id=order.pk,
                revision=order.revision,
                trigger="confirmed",
                recipient_kind="client",
            )
            return order

    def mark_received(
        self,
        order_id: int,
        *,
        base_revision: int,
        source: OrderFactSource,
    ) -> Order:
        """READY -> RECEIVED (admin / 1c)."""
        with transaction.atomic():
            order = self._lock_order(order_id)
            self._assert_revision(order, base_revision)
            if order.status != OrderStatus.READY:
                raise OrderInvalidStateError(
                    "Перевести в статус «Получена» можно только заявку «Готова к выдаче»."
                )

            order.status = OrderStatus.RECEIVED
            order.revision += 1
            self._order_repository.save_order(
                order,
                update_fields=["status", "revision"],
            )
            return order

    def set_delivery_expected_at(
        self,
        order_id: int,
        *,
        base_revision: int,
        delivery_expected_at: datetime | None,
        source: OrderFactSource,
    ) -> Order:
        """
        Обновляет ожидаемые дату/время доставки для активного заказа (вне DRAFT/RECEIVED/CANCELLED)
        с проверкой revision и пересчетом версии.
        """
        normalized_delivery = delivery_expected_at
        if normalized_delivery is not None and timezone.is_naive(normalized_delivery):
            normalized_delivery = timezone.make_aware(
                normalized_delivery,
                timezone.get_current_timezone(),
            )

        with transaction.atomic():
            order = self._lock_order(order_id)
            self._assert_revision(order, base_revision)
            if order.status in {
                OrderStatus.DRAFT,
                OrderStatus.RECEIVED,
                OrderStatus.CANCELLED,
            }:
                raise OrderInvalidStateError(
                    "Изменять дату доставки можно только для активной оформленной заявки."
                )

            order.delivery_expected_at = normalized_delivery
            order.revision += 1
            self._order_repository.save_order(
                order,
                update_fields=["delivery_expected_at", "revision"],
            )
            if order.status == OrderStatus.READY and source == "admin":
                self._enqueue_order_email(
                    order_id=order.pk,
                    revision=order.revision,
                    trigger="ready",
                    recipient_kind="client",
                )
            return order
    
    def cancel_order(
        self,
        order_id: int,
        *,
        base_revision: int,
        source: OrderActorSource,
        user_id: int | None = None,
    ) -> Order:
        """
        -> CANCELLED из любой активной стадии до получения (SENT, NEEDS_CONFIRMATION,
        IN_PROGRESS, READY) для клиента, admin и 1С. Из DRAFT и RECEIVED запрещено.
        """
        if source == "client" and user_id is None:
            raise ValueError("user_id обязателен при отмене заявки клиентом.")

        with transaction.atomic():
            if source == "client":
                assert user_id is not None
                order = self._lock_user_order(order_id, user_id)
            else:
                order = self._lock_order(order_id)

            self._assert_revision(order, base_revision)
            if order.status == OrderStatus.DRAFT:
                raise OrderInvalidStateError(
                    "Черновик не отменяется — используйте удаление черновика."
                )
            if order.status not in CANCELLABLE_STATUSES:
                raise OrderInvalidStateError(
                    f"Заявку в статусе «{order.get_status_display()}» невозможно отменить."
                )

            order.status = OrderStatus.CANCELLED
            order.cancelled_at = timezone.now()
            order.revision += 1
            self._order_repository.save_order(
                order,
                update_fields=["status", "cancelled_at", "revision"],
            )
            self._enqueue_order_email(
                order_id=order.pk,
                revision=order.revision,
                trigger="cancelled",
                recipient_kind="internal",
                actor_source=source,
            )
            return order