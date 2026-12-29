"""HTTP Basic Auth для REST API (ADR-013) с проверкой scopes и передачей IP в аудит."""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest
from ninja.security import HttpBasicAuth

from config.container import get_api_client_service
from core.http import get_client_ip

API_AUTH_ATTEMPTED_ATTR = "_api_auth_attempted"


class ApiBasicAuth(HttpBasicAuth):
    """Проверяет HTTP Basic Auth через ApiClientService и опциональный scope."""

    def __init__(self, required_scope: str | None = None) -> None:
        super().__init__()
        self.required_scope = required_scope

    def authenticate(
        self,
        request: HttpRequest,
        username: str,
        password: str,
    ) -> Any:
        setattr(request, API_AUTH_ATTEMPTED_ATTR, True)
        return get_api_client_service().authenticate(
            username,
            password,
            required_scope=self.required_scope,
            remote_ip=get_client_ip(request),
        )
