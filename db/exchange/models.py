"""
Модели интеграционной шины 1С <-> Django (актуализированный ADR-002):
- ExchangeInboundPacket: журнал идемпотентности входящих пакетов по UUID packet_id;
- ExchangeOutboxEvent: персистентный outbox с монотонным BigAutoField id для ack_ids.
"""

from __future__ import annotations

from django.db import models
from django.db.models import Q

from core.models import TimeStampedModel


class OutboxStatus(models.TextChoices):
    """Статус доставки исходящего события в 1С."""

    PENDING = "PENDING", "Ожидает выгрузки"
    ACKED = "ACKED", "Подтвержден 1С"


class ExchangeInboundPacket(TimeStampedModel):
    """
    Журнал успешно примененных входящих data-пакетов от 1С.
    При сбое транзакция откатывается — незафиксированные сбои уходят в логи, не в БД.
    Запросы PULL не создают записей в этой таблице.
    """

    packet_id = models.UUIDField("ID пакета", unique=True)
    event_type = models.CharField("Тип события", max_length=32, db_index=True)
    schema_version = models.PositiveSmallIntegerField("Версия схемы", default=1)
    payload = models.JSONField("Полезная нагрузка", default=dict)
    payload_sha256 = models.CharField("SHA-256 канонического payload", max_length=64)
    warnings = models.JSONField("Предупреждения", default=list, blank=True)
    processed_at = models.DateTimeField("Время обработки")
    api_client = models.ForeignKey(
        "apiclient.ApiClient",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="inbound_packets",
        verbose_name="API-клиент",
    )

    class Meta:
        verbose_name = "Входящий пакет обмена"
        verbose_name_plural = "Входящие пакеты обмена"
        constraints = [
            models.CheckConstraint(
                condition=Q(schema_version__gte=1),
                name="chk_exch_inbound_schema_ver_gte_1",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.event_type}@v{self.schema_version} [{self.packet_id}]"


class ExchangeOutboxEvent(TimeStampedModel):
    """
    Исходящие события Django -> 1С.
    Монотонный BigAutoField id используется 1С для пакетного квитирования (ack_ids).
    """

    event_type = models.CharField("Тип события", max_length=32, db_index=True)
    schema_version = models.PositiveSmallIntegerField("Версия схемы", default=1)
    payload = models.JSONField("Полезная нагрузка", default=dict)
    status = models.CharField(
        "Статус",
        max_length=16,
        choices=OutboxStatus.choices,
        default=OutboxStatus.PENDING,
    )
    acked_at = models.DateTimeField("Время подтверждения 1С", null=True, blank=True)

    class Meta:
        verbose_name = "Исходящее событие обмена"
        verbose_name_plural = "Исходящие события обмена"
        indexes = [
            models.Index(
                fields=["id"],
                condition=Q(status=OutboxStatus.PENDING),
                name="idx_exchange_outbox_pending",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(schema_version__gte=1),
                name="chk_exch_outbox_schema_ver_gte_1",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=OutboxStatus.PENDING, acked_at__isnull=True)
                    | Q(status=OutboxStatus.ACKED, acked_at__isnull=False)
                ),
                name="chk_exch_outbox_acked_at_consistency",
            ),
        ]

    def __str__(self) -> str:
        return f"#{self.pk} {self.event_type}@v{self.schema_version} [{self.status}]"

