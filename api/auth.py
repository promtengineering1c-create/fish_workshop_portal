"""Аутентификация REST API обмена 1С <-> Django по Bearer-токену."""

from __future__ import annotations

import hmac

from django.conf import settings
from django.http import HttpRequest
from ninja.security import HttpBearer


class ExchangeBearerAuth(HttpBearer):
    """Проверяет Bearer-токен 1С за постоянное время."""

    def authenticate(self, request: HttpRequest, token: str) -> str | None:
        expected = getattr(settings, "SECURITY_API_TOKEN", "")
        if not token or not expected:
            return None
        if hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
            return "1c_exchange"
        return None