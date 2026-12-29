"""
Репозиторий интеграционной шины 1С <-> Django:
- транзакционная сериализация параллельных ретраев по packet_id (pg_advisory_xact_lock);
- чтение/фиксация ExchangeInboundPacket;
- постановка, квитирование и выборка ExchangeOutboxEvent.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from django.db import connection
from django.utils import timezone

from db.exchange.models import (
    ExchangeInboundPacket,
    ExchangeOutboxEvent,
    OutboxStatus,
)

# Изолированное пространство имен (ASCII 'EXCH') для 2-аргументного pg_advisory_xact_lock,
# не пересекается с блокировками каталога.
_EXCHANGE_LOCK_NAMESPACE = 0x45584348


class ExchangeRepository:
    """Операции персистентности журнала входящих пакетов и outbox-очереди."""

    def acquire_packet_lock(self, packet_id: UUID) -> None:
        """
        Захватывает транзакционную advisory-блокировку по packet_id (вызывать внутри transaction.atomic()).
        Сериализует конкурентные ретраи одного пакета от 1С до запуска обработчиков.
        """
        obj_id = int.from_bytes(packet_id.bytes[:4], byteorder="big", signed=True)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(%s, %s)",
                [_EXCHANGE_LOCK_NAMESPACE, obj_id],
            )

    def get_inbound_by_packet_id(
        self, packet_id: UUID
    ) -> ExchangeInboundPacket | None:
        return ExchangeInboundPacket.objects.filter(packet_id=packet_id).first()

    def create_inbound_packet(
        self,
        *,
        packet_id: UUID,
        event_type: str,
        schema_version: int,
        payload: dict[str, Any],
        payload_sha256: str,
        warnings: Sequence[str] = (),
        processed_at: datetime | None = None,
        api_client_id: int | None = None,
    ) -> ExchangeInboundPacket:
        if schema_version < 1:
            raise ValueError("schema_version must be >= 1")
        current_time = processed_at if processed_at is not None else timezone.now()
        return ExchangeInboundPacket.objects.create(
            packet_id=packet_id,
            event_type=event_type,
            schema_version=schema_version,
            payload=payload,
            payload_sha256=payload_sha256,
            warnings=list(warnings),
            processed_at=current_time,
            api_client_id=api_client_id,
        )

    def enqueue_outbox(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        schema_version: int = 1,
    ) -> ExchangeOutboxEvent:
        """Создает исходящее событие в статусе PENDING (вызывается внутри бизнес-транзакции)."""
        if schema_version < 1:
            raise ValueError("schema_version must be >= 1")
        return ExchangeOutboxEvent.objects.create(
            event_type=event_type,
            schema_version=schema_version,
            payload=payload,
            status=OutboxStatus.PENDING,
        )

    def ack_outbox(
        self,
        event_ids: Sequence[int],
        *,
        now: datetime | None = None,
    ) -> int:
        """Идемпотентно переводит PENDING-события из event_ids в ACKED. Возвращает число обновленных."""
        unique_ids = list(dict.fromkeys(event_ids))
        if not unique_ids:
            return 0
        current_time = now if now is not None else timezone.now()
        return ExchangeOutboxEvent.objects.filter(
            id__in=unique_ids,
            status=OutboxStatus.PENDING,
        ).update(
            status=OutboxStatus.ACKED,
            acked_at=current_time,
            updated_at=current_time,
        )

    def list_pending_outbox(self, *, limit: int = 100) -> list[ExchangeOutboxEvent]:
        """Возвращает до limit неподтвержденных событий строго в порядке возрастания id."""
        if limit < 1:
            raise ValueError("limit must be >= 1")
        return list(
            ExchangeOutboxEvent.objects.filter(status=OutboxStatus.PENDING)
            .order_by("id")[:limit]
        )

