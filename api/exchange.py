"""REST-эндпоинт обмена 1С <-> Django (/api/v1/exchange/)."""

from __future__ import annotations

from django.http import HttpRequest
from ninja import Body, Router
from pydantic import BaseModel

from api.auth import ApiBasicAuth
from config.container import get_exchange_processor
from services.exchange.contracts import ExchangeRequest, ExchangeResponse


class ErrorResponse(BaseModel):
    detail: str


exchange_router = Router(tags=["exchange"])


@exchange_router.post(
    "/",
    auth=ApiBasicAuth(required_scope="exchange:sync"),
    response={
        200: ExchangeResponse,
        401: ErrorResponse,
        409: ErrorResponse,
        422: ErrorResponse,
    },
)
def handle_exchange_packet(
    request: HttpRequest,
    payload: Body[ExchangeRequest],
) -> ExchangeResponse:
    """Принимает PULL или data-пакет от 1С и возвращает статус обработки и батч outbox."""
    return get_exchange_processor().process(
        payload,
        actor=getattr(request, "auth", None),
    )