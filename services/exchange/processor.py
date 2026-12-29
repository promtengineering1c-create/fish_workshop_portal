"""
Транзакционный процессор шины обмена 1С <-> Django (актуализированный ADR-002):
- PULL: квитирование ack_ids и выдача батча PENDING-событий без записи в ExchangeInboundPacket;
- data-пакеты: pg_advisory_xact_lock(packet_id) -> проверка идемпотентности по
  (event_type, schema_version, canonical payload_sha256) -> диспетчеризация обработчика
  -> фиксация ExchangeInboundPacket + ack_ids + выдача outgoing в одной транзакции.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import hashlib
import json
import logging
from typing import TYPE_CHECKING, Any, Literal

from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel

from core.exceptions import ExchangePacketConflictError
from db.exchange.models import ExchangeOutboxEvent
from db.exchange.repositories import ExchangeRepository
from services.exchange.contracts import (
    DEFAULT_OUTGOING_LIMIT,
    ExchangeOutgoingItem,
    ExchangeRequest,
    ExchangeResponse,
    PullRequest,
)
from services.exchange.handlers import (
    ExchangeHandlerRegistry,
    dispatch_exchange_event,
)

if TYPE_CHECKING:
    from db.apiclient.models import ApiClient


logger = logging.getLogger(__name__)


def compute_canonical_payload_sha256(payload: dict[str, Any]) -> str:
    """Возвращает SHA-256 hex-дайджест канонического JSON-представления payload."""
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ExchangeProcessor:
    """Единая точка транзакционной обработки пакетов обмена независимо от транспорта."""

    def __init__(
        self,
        *,
        exchange_repository: ExchangeRepository,
        handlers: ExchangeHandlerRegistry,
        outgoing_limit: int = DEFAULT_OUTGOING_LIMIT,
        now_fn: Callable[[], datetime] = timezone.now,
    ) -> None:
        if outgoing_limit < 1:
            raise ValueError("outgoing_limit must be >= 1")
        self._exchange_repo = exchange_repository
        self._handlers = handlers
        self._outgoing_limit = outgoing_limit
        self._now_fn = now_fn

    def process(
        self,
        request: ExchangeRequest,
        *,
        actor: ApiClient | None = None,
    ) -> ExchangeResponse:
        """Обрабатывает входящий конверт от 1С и возвращает ответ с исходящей очередью."""
        now = self._now_fn()
        if isinstance(request, PullRequest):
            return self._process_pull(request, now=now)
        return self._process_data_packet(request, now=now, actor=actor)

    def _process_pull(
        self,
        request: PullRequest,
        *,
        now: datetime,
    ) -> ExchangeResponse:
        with transaction.atomic():
            acked_count = self._exchange_repo.ack_outbox(request.ack_ids, now=now)
            outgoing_events = self._exchange_repo.list_pending_outbox(
                limit=self._outgoing_limit
            )
        return ExchangeResponse(
            packet_id=request.packet_id,
            status="processed",
            acked_count=acked_count,
            warnings=[],
            outgoing=self._serialize_outgoing(outgoing_events),
        )

    def _process_data_packet(
        self,
        request: ExchangeRequest,
        *,
        now: datetime,
        actor: ApiClient | None = None,
    ) -> ExchangeResponse:
        payload_dict = self._dump_payload(request.payload)
        payload_sha256 = compute_canonical_payload_sha256(payload_dict)

        status: Literal["processed", "duplicate"]
        warnings: list[str]

        with transaction.atomic():
            self._exchange_repo.acquire_packet_lock(request.packet_id)
            existing = self._exchange_repo.get_inbound_by_packet_id(request.packet_id)

            if existing is not None:
                if (
                    existing.event_type != request.event_type
                    or existing.schema_version != request.schema_version
                    or existing.payload_sha256 != payload_sha256
                ):
                    logger.warning(
                        "Exchange packet conflict (409): packet_id=%s actor=%s "
                        "stored=(%s@v%s, sha256=%s) incoming=(%s@v%s, sha256=%s)",
                        request.packet_id,
                        actor.username if actor is not None else "<none>",
                        existing.event_type,
                        existing.schema_version,
                        existing.payload_sha256,
                        request.event_type,
                        request.schema_version,
                        payload_sha256,
                    )
                    raise ExchangePacketConflictError(
                        f"Пакет {request.packet_id} уже был обработан с другим содержимым."
                    )

                status = "duplicate"
                warnings = list(existing.warnings)
            else:
                warnings = dispatch_exchange_event(
                    self._handlers,
                    event_type=request.event_type,
                    schema_version=request.schema_version,
                    payload=request.payload,
                )
                self._exchange_repo.create_inbound_packet(
                    packet_id=request.packet_id,
                    event_type=request.event_type,
                    schema_version=request.schema_version,
                    payload=payload_dict,
                    payload_sha256=payload_sha256,
                    warnings=warnings,
                    processed_at=now,
                    api_client_id=actor.pk if actor is not None else None,
                )
                status = "processed"

            acked_count = self._exchange_repo.ack_outbox(request.ack_ids, now=now)
            outgoing_events = self._exchange_repo.list_pending_outbox(
                limit=self._outgoing_limit
            )

        return ExchangeResponse(
            packet_id=request.packet_id,
            status=status,
            acked_count=acked_count,
            warnings=warnings,
            outgoing=self._serialize_outgoing(outgoing_events),
        )

    @staticmethod
    def _dump_payload(payload: Any) -> dict[str, Any]:
        if isinstance(payload, BaseModel):
            return payload.model_dump(mode="json")
        if isinstance(payload, dict):
            return dict(payload)
        raise TypeError(f"Unsupported exchange payload type: {type(payload).__name__}")

    @staticmethod
    def _serialize_outgoing(
        events: list[ExchangeOutboxEvent],
    ) -> list[ExchangeOutgoingItem]:
        return [
            ExchangeOutgoingItem(
                id=event.id,
                event_type=event.event_type,
                schema_version=event.schema_version,
                created_at=event.created_at,
                payload=event.payload,
            )
            for event in events
        ]