"""Корневой модуль Django Ninja API: конфигурация NinjaAPI, обработчики ошибок и роутеры."""

from __future__ import annotations

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from ninja import NinjaAPI

from api.exchange import exchange_router
from core.exceptions import (
    ExchangePacketConflictError,
    ExchangeUnsupportedEventError,
)

api = NinjaAPI(
    title="UralsFish Exchange API",
    version="1.0.0",
    urls_namespace="api_v1",
    docs_url="/docs" if settings.DEBUG else None,
    openapi_url="/openapi.json" if settings.DEBUG else None,
)


@api.exception_handler(ExchangePacketConflictError)
def handle_exchange_packet_conflict(
    request: HttpRequest,
    exc: ExchangePacketConflictError,
) -> HttpResponse:
    return api.create_response(request, {"detail": str(exc)}, status=409)


@api.exception_handler(ExchangeUnsupportedEventError)
def handle_exchange_unsupported_event(
    request: HttpRequest,
    exc: ExchangeUnsupportedEventError,
) -> HttpResponse:
    return api.create_response(request, {"detail": str(exc)}, status=422)


api.add_router("/exchange", exchange_router)