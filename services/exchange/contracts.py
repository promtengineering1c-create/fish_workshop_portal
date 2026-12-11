"""
Транспортно-независимые контракты обмена 1С <-> Django (Pydantic v2, актуализированный ADR-002).
Используются напрямую в services/exchange/ и реэкспортируются в api/ без дублирования схем.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    StringConstraints,
    field_validator,
)

SUPPORTED_SCHEMA_VERSIONS: frozenset[int] = frozenset({1})
MAX_ACK_IDS = 500
MAX_CLIENT_SYNC_ITEMS = 500
DEFAULT_OUTGOING_LIMIT = 100

NonEmptyStr = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1),
]


class _BaseExchangeRequest(BaseModel):
    """Общий конверт входящего запроса от 1С (любой запрос может нести ack_ids)."""

    model_config = ConfigDict(extra="forbid")

    packet_id: UUID
    schema_version: PositiveInt = 1
    ack_ids: list[PositiveInt] = Field(default_factory=list, max_length=MAX_ACK_IDS)

    @field_validator("schema_version")
    @classmethod
    def validate_schema_version(cls, value: int) -> int:
        if value not in SUPPORTED_SCHEMA_VERSIONS:
            supported = sorted(SUPPORTED_SCHEMA_VERSIONS)
            raise ValueError(
                f"unsupported schema_version: {value}, supported: {supported}"
            )
        return value


class PullRequest(_BaseExchangeRequest):
    """Поллинг исходящей очереди и/или квитирование ack_ids без записи в ExchangeInboundPacket."""

    event_type: Literal["PULL"]
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("payload")
    @classmethod
    def validate_empty_payload(cls, value: dict[str, Any]) -> dict[str, Any]:
        if value:
            raise ValueError("PULL request must have an empty payload")
        return value


class ClientSyncInboundItem(BaseModel):
    """Решение модерации допуска к B2C-заявкам из 1С для одного клиента."""

    model_config = ConfigDict(extra="forbid")

    email: NonEmptyStr
    order_access_status: Literal["pending", "approved", "rejected"]


class ClientSyncInboundPayload(BaseModel):
    """Полезная нагрузка входящего пакета CLIENT_SYNC от 1С."""

    model_config = ConfigDict(extra="forbid")

    items: list[ClientSyncInboundItem] = Field(
        min_length=1,
        max_length=MAX_CLIENT_SYNC_ITEMS,
    )


class ClientSyncRequest(_BaseExchangeRequest):
    """Входящий пакет синхронизации статусов допуска клиентов от 1С."""

    event_type: Literal["CLIENT_SYNC"]
    payload: ClientSyncInboundPayload


ExchangeRequest = Annotated[
    PullRequest | ClientSyncRequest,
    Field(discriminator="event_type"),
]


class ClientSyncOutboundPayload(BaseModel):
    """Контракт полезной нагрузки исходящего события CLIENT_SYNC (WEB -> 1C)."""

    model_config = ConfigDict(extra="forbid")

    user_id: int
    email: str
    phone: str
    is_email_verified: bool
    order_access_status: Literal["none", "pending", "approved", "rejected"]


class ExchangeOutgoingItem(BaseModel):
    """Единица исходящей очереди outbox в ответе для 1С."""

    model_config = ConfigDict(extra="forbid")

    id: int
    event_type: str
    schema_version: int
    created_at: datetime
    payload: dict[str, Any]


class ExchangeResponse(BaseModel):
    """Единый ответ REST API обмена для 1С."""

    model_config = ConfigDict(extra="forbid")

    packet_id: UUID
    status: Literal["processed", "duplicate"]
    acked_count: int
    warnings: list[str]
    outgoing: list[ExchangeOutgoingItem]