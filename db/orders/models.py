"""
Модели B2C-заявок Order и OrderItem (снимок позиций каталога без FK на Product,
версионирование revision, поддержка нескольких черновиков DRAFT и дублей строк по line_id).
"""

from __future__ import annotations

from decimal import Decimal
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.models import TimeStampedModel

ZERO_MONEY = Decimal("0.00")


class OrderStatus(models.TextChoices):
    """Жизненный цикл B2C-заявки (Этап 8)."""

    DRAFT = "DRAFT", "Черновик"
    SENT = "SENT", "Отправлена"
    NEEDS_CONFIRMATION = "NEEDS_CONFIRMATION", "Требует подтверждения"
    IN_PROGRESS = "IN_PROGRESS", "В работе"
    READY = "READY", "Готова к выдаче"
    RECEIVED = "RECEIVED", "Получена"
    CANCELLED = "CANCELLED", "Отменена"


class Order(TimeStampedModel):
    """Заголовок B2C-заявки клиента."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="orders",
        verbose_name="Клиент",
    )
    status = models.CharField(
        "Статус",
        max_length=24,
        choices=OrderStatus.choices,
        default=OrderStatus.DRAFT,
        db_index=True,
    )
    revision = models.PositiveIntegerField("Ревизия", default=1)
    draft_name = models.CharField(
        "Название черновика",
        max_length=120,
        blank=True,
        default="",
    )
    delivery_expected_at = models.DateTimeField(
        "Ожидаемые дата и время доставки",
        null=True,
        blank=True,
    )
    total_amount = models.DecimalField(
        "Итоговая сумма",
        max_digits=14,
        decimal_places=2,
        default=ZERO_MONEY,
    )
    submitted_at = models.DateTimeField(
        "Дата оформления",
        null=True,
        blank=True,
    )
    confirmed_at = models.DateTimeField(
        "Дата подтверждения клиентом",
        null=True,
        blank=True,
    )
    cancelled_at = models.DateTimeField(
        "Дата отмены",
        null=True,
        blank=True,
    )

    class Meta:
        verbose_name = "Заявка B2C"
        verbose_name_plural = "Заявки B2C"
        ordering = ("-created_at", "-id")
        permissions = [
            (
                "manage_order_workflow",
                "Can manage B2C order transitions and apply facts",
            ),
        ]
        indexes = [
            models.Index(
                fields=["user", "-created_at"],
                name="idx_orders_user_created",
            ),
            models.Index(
                fields=["status", "-updated_at"],
                name="idx_orders_status_updated",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(revision__gte=1),
                name="orders_order_revision_gte_1",
            ),
            models.CheckConstraint(
                condition=Q(total_amount__gte=0),
                name="orders_order_total_amount_gte_0",
            ),
        ]

    @property
    def draft_title(self) -> str:
        base = f"«{self.draft_name}»" if self.draft_name else "Черновик"
        if self.updated_at is None:
            return base
        local_dt = timezone.localtime(self.updated_at)
        return f"{base} от {local_dt:%d.%m.%Y}"
    
    def __str__(self) -> str:
        return f"Заявка #{self.pk} ({self.get_status_display()}, r{self.revision})"


class OrderItem(TimeStampedModel):
    """Строка B2C-заявки со снимком атрибутов товара (без FK на Product, ADR-001)."""

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name="Заявка",
    )
    line_id = models.UUIDField(
        "Ключ строки",
        default=uuid.uuid4,
        editable=False,
    )
    sort_order = models.PositiveIntegerField("Порядок", default=0)

    # Снимок позиции каталога (длины выровнены с db.catalog.models.Product)
    category = models.CharField(
        "Категория",
        max_length=128,
        blank=True,
        default="",
    )
    sku = models.CharField("Артикул", max_length=64)
    name = models.CharField("Наименование", max_length=255)
    unit = models.CharField("Ед. изм.", max_length=32)

    qty_requested = models.DecimalField(
        "Запрошено",
        max_digits=12,
        decimal_places=3,
    )
    qty_fact = models.DecimalField(
        "Факт",
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
    )
    price = models.DecimalField(
        "Цена",
        max_digits=12,
        decimal_places=2,
    )
    line_total = models.DecimalField(
        "Сумма строки",
        max_digits=14,
        decimal_places=2,
        default=ZERO_MONEY,
    )

    class Meta:
        verbose_name = "Позиция заявки"
        verbose_name_plural = "Позиции заявки"
        ordering = ("sort_order", "id")
        constraints = [
            models.UniqueConstraint(
                fields=["order", "line_id"],
                name="orders_item_order_line_id_uniq",
            ),
            models.CheckConstraint(
                condition=Q(qty_requested__gte=0),
                name="orders_item_qty_requested_gte_0",
            ),
            models.CheckConstraint(
                condition=Q(qty_fact__isnull=True) | Q(qty_fact__gte=0),
                name="orders_item_qty_fact_gte_0",
            ),
            models.CheckConstraint(
                condition=Q(price__gte=0),
                name="orders_item_price_gte_0",
            ),
            models.CheckConstraint(
                condition=Q(line_total__gte=0),
                name="orders_item_line_total_gte_0",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.sku} — {self.name} ({self.qty_requested} {self.unit})"