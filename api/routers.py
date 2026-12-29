"""Корневой модуль Django Ninja API: конфигурация NinjaAPI, обработчики ошибок и роутеры."""

from __future__ import annotations

import logging

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from ninja import NinjaAPI
from ninja.errors import AuthenticationError

from api.auth import API_AUTH_ATTEMPTED_ATTR
from api.exchange import exchange_router
from core.exceptions import (
    ExchangePacketConflictError,
    ExchangeUnsupportedEventError,
    InsufficientScopeError,
)
from core.http import get_client_ip

logger = logging.getLogger(__name__)

api = NinjaAPI(
    title="UralsFish Exchange API",
    version="1.0.0",
    urls_namespace="api_v1",
    docs_url="/docs" if settings.DEBUG else None,
    openapi_url="/openapi.json" if settings.DEBUG else None,
)


@api.exception_handler(AuthenticationError)
def handle_authentication_error(
    request: HttpRequest,
    exc: AuthenticationError,
) -> HttpResponse:
    if not getattr(request, API_AUTH_ATTEMPTED_ATTR, False):
        remote_ip = get_client_ip(request)
        logger.warning(
            "api.auth.failed username=<empty> remote_ip=%s reason=missing_or_malformed_header",
            remote_ip or "<unknown>",
            extra={
                "event": "api.auth.failed",
                "username": "",
                "remote_ip": remote_ip,
                "reason": "missing_or_malformed_header",
            },
        )
    response = api.create_response(request, {"detail": "Unauthorized"}, status=401)
    response["WWW-Authenticate"] = 'Basic realm="UralsFish API"'
    return response


@api.exception_handler(InsufficientScopeError)
def handle_insufficient_scope(
    request: HttpRequest,
    exc: InsufficientScopeError,
) -> HttpResponse:
    return api.create_response(
        request,
        {"detail": str(exc), "code": "insufficient_scope", "required": exc.required_scope},
        status=403,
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