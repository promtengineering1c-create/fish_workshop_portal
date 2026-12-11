"""
Реестр и диспетчер обработчиков входящих data-пакетов обмена 1С -> Django.
Изолирует маршрутизацию событий от транспортного слоя (REST / будущий файловый шлюз).
"""

from __future__ import annotations

from collections.abc import Callable
import logging
from typing import Any, TypeAlias

from core.exceptions import ExchangeUnsupportedEventError
from db.users.models import OrderAccessStatus
from services.account_service import AccountService
from services.exchange.contracts import ClientSyncInboundPayload

logger = logging.getLogger(__name__)

ExchangeHandler: TypeAlias = Callable[[Any], list[str]]
ExchangeHandlerKey: TypeAlias = tuple[str, int]
ExchangeHandlerRegistry: TypeAlias = dict[ExchangeHandlerKey, ExchangeHandler]

CLIENT_SYNC_EVENT_TYPE = "CLIENT_SYNC"
CLIENT_SYNC_SCHEMA_VERSION = 1


def _make_client_sync_handler(account_service: AccountService) -> ExchangeHandler:
    def _handle_client_sync(raw_payload: Any) -> list[str]:
        payload = (
            raw_payload
            if isinstance(raw_payload, ClientSyncInboundPayload)
            else ClientSyncInboundPayload.model_validate(raw_payload)
        )
        warnings: list[str] = []
        for item in payload.items:
            updated_user = account_service.apply_order_access_from_1c(
                item.email,
                OrderAccessStatus(item.order_access_status),
            )
            if updated_user is None:
                warning = (
                    f"CLIENT_SYNC: пользователь с email '{item.email}' не найден."
                )
                warnings.append(warning)
                logger.warning(warning)
        return warnings

    return _handle_client_sync


def build_exchange_handlers(
    *,
    account_service: AccountService,
) -> ExchangeHandlerRegistry:
    """Собирает карту поддерживаемых входящих data-событий (кроме PULL)."""
    return {
        (CLIENT_SYNC_EVENT_TYPE, CLIENT_SYNC_SCHEMA_VERSION): _make_client_sync_handler(
            account_service
        ),
    }


def dispatch_exchange_event(
    handlers: ExchangeHandlerRegistry,
    *,
    event_type: str,
    schema_version: int,
    payload: Any,
) -> list[str]:
    """Выполняет диспетчеризацию входящего data-события по (event_type, schema_version)."""
    key = (event_type, schema_version)
    handler = handlers.get(key)
    if handler is None:
        raise ExchangeUnsupportedEventError(
            f"Неподдерживаемое событие обмена: {event_type}@v{schema_version}"
        )
    return handler(payload)