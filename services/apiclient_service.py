"""
Прикладной сервис сервисных API-клиентов:
- аутентификация по HTTP Basic Auth с защитой от перебора имён (anti-enumeration)
  и проверкой разрешений (scopes);
- троттлинг обновления last_used_at (не чаще раза в 5 минут);
- создание клиентов, редактирование метаданных и перевыпуск криптостойких секретов.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
import logging
import re

from django.db import IntegrityError, transaction
from django.utils import timezone

from core.exceptions import (
    ApiClientNotFoundError,
    ApiClientUsernameExistsError,
    ApiClientValidationError,
    InsufficientScopeError,
)
from core.security import (
    generate_api_secret,
    hash_api_secret,
    verify_api_secret,
)
from db.apiclient.models import API_CLIENT_USERNAME_REGEX, ApiClient, ApiScope
from db.apiclient.repositories import ApiClientRepository

logger = logging.getLogger(__name__)

_USERNAME_RE = re.compile(API_CLIENT_USERNAME_REGEX)
_VALID_SCOPES: frozenset[str] = frozenset(ApiScope.values)
_MAX_USERNAME_LENGTH = 64
_MAX_NAME_LENGTH = 255


def _normalize_scope_value(scope: str | ApiScope) -> str:
    if isinstance(scope, ApiScope):
        return scope.value
    return str(scope).strip()


def _validate_username(username: str) -> str:
    cleaned = username.strip()
    if not cleaned:
        raise ApiClientValidationError("Логин API-клиента не может быть пустым.")
    if len(cleaned) > _MAX_USERNAME_LENGTH:
        raise ApiClientValidationError(
            f"Логин API-клиента не должен превышать {_MAX_USERNAME_LENGTH} символов."
        )
    if not _USERNAME_RE.fullmatch(cleaned):
        raise ApiClientValidationError(
            "Логин может содержать только латинские буквы, цифры и символы '.', '_', '-'."
        )
    return cleaned


def _validate_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise ApiClientValidationError("Наименование API-клиента не может быть пустым.")
    if len(cleaned) > _MAX_NAME_LENGTH:
        raise ApiClientValidationError(
            f"Наименование API-клиента не должно превышать {_MAX_NAME_LENGTH} символов."
        )
    return cleaned


def _normalize_scopes(scopes: Sequence[str | ApiScope]) -> list[str]:
    normalized = {_normalize_scope_value(item) for item in scopes}
    invalid = sorted(scope for scope in normalized if scope not in _VALID_SCOPES)
    if invalid:
        raise ApiClientValidationError(
            f"Неизвестные разрешения (scopes): {', '.join(invalid)}."
        )
    return sorted(normalized)


class ApiClientService:
    """Координирует аутентификацию, аудит активности и жизненный цикл API-клиентов."""

    def __init__(
        self,
        *,
        repository: ApiClientRepository,
        secret_pepper: str,
        secret_bytes: int,
        last_used_throttle_seconds: int,
        now_fn: Callable[[], datetime] = timezone.now,
    ) -> None:
        if not secret_pepper:
            raise ValueError("secret_pepper must be a non-empty string")
        if isinstance(secret_bytes, bool) or secret_bytes < 16:
            raise ValueError("secret_bytes must be >= 16")
        if isinstance(last_used_throttle_seconds, bool) or last_used_throttle_seconds < 0:
            raise ValueError("last_used_throttle_seconds must be >= 0")
        self._repo = repository
        self._pepper = secret_pepper
        self._secret_bytes = secret_bytes
        self._throttle_delta = timedelta(seconds=last_used_throttle_seconds)
        self._now_fn = now_fn

    def authenticate(
        self,
        username: str,
        raw_secret: str,
        *,
        required_scope: str | ApiScope,
        remote_ip: str = "",
    ) -> ApiClient | None:
        """
        Проверяет учётные данные и требуемый scope.
        Возвращает ApiClient при успехе, None при отказе 401 (unknown/bad_secret/inactive)
        и выбрасывает InsufficientScopeError при отказе 403.
        """
        scope_value = _normalize_scope_value(required_scope)
        client = self._repo.get_by_username(username) if username else None

        # Anti-enumeration: при client is None передаём None в verify_api_secret,
        # который внутри выполнит фиктивный HMAC + compare_digest за постоянное время.
        secret_ok = verify_api_secret(
            raw_secret,
            client.secret_hash if client is not None else None,
            pepper=self._pepper,
        )

        if client is None:
            self._log_auth_failed(
                username=username,
                remote_ip=remote_ip,
                reason="unknown_client",
                required_scope=scope_value,
            )
            return None

        if not secret_ok:
            self._log_auth_failed(
                username=username,
                remote_ip=remote_ip,
                reason="bad_secret",
                required_scope=scope_value,
            )
            return None

        if not client.is_active:
            self._log_auth_failed(
                username=username,
                remote_ip=remote_ip,
                reason="inactive",
                required_scope=scope_value,
            )
            return None

        if scope_value not in client.scopes:
            self._log_auth_failed(
                username=username,
                remote_ip=remote_ip,
                reason="insufficient_scope",
                required_scope=scope_value,
            )
            raise InsufficientScopeError(scope_value)

        now = self._now_fn()
        if (
            client.last_used_at is None
            or now - client.last_used_at >= self._throttle_delta
        ):
            self._repo.update_last_used_at(client.pk, now=now)
            client.last_used_at = now

        return client

    def create_client(
        self,
        *,
        username: str,
        name: str,
        scopes: Sequence[str | ApiScope],
        description: str = "",
        is_active: bool = True,
    ) -> tuple[ApiClient, str]:
        """Создаёт API-клиента и возвращает пару (экземпляр модели, одноразовый секрет)."""
        clean_username = _validate_username(username)
        clean_name = _validate_name(name)
        clean_scopes = _normalize_scopes(scopes)

        raw_secret = generate_api_secret(self._secret_bytes)
        secret_hash = hash_api_secret(raw_secret, pepper=self._pepper)

        try:
            with transaction.atomic():
                client = self._repo.create(
                    username=clean_username,
                    name=clean_name,
                    description=description.strip(),
                    secret_hash=secret_hash,
                    scopes=clean_scopes,
                    is_active=is_active,
                )
        except IntegrityError:
            raise ApiClientUsernameExistsError(
                f"API-клиент с логином '{clean_username}' уже существует."
            ) from None

        return client, raw_secret

    def update_client(
        self,
        client_id: int,
        *,
        name: str,
        scopes: Sequence[str | ApiScope],
        description: str = "",
        is_active: bool = True,
    ) -> ApiClient:
        """Обновляет метаданные и scopes существующего API-клиента."""
        clean_name = _validate_name(name)
        clean_scopes = _normalize_scopes(scopes)

        updated = self._repo.update_details(
            client_id,
            name=clean_name,
            description=description.strip(),
            scopes=clean_scopes,
            is_active=is_active,
            updated_at=self._now_fn(),
        )
        if updated is None:
            raise ApiClientNotFoundError(f"API-клиент с id={client_id} не найден.")
        return updated

    def regenerate_secret(self, client_id: int) -> tuple[ApiClient, str]:
        """Перевыпускает секрет клиента и возвращает пару (обновлённый клиент, новый секрет)."""
        raw_secret = generate_api_secret(self._secret_bytes)
        secret_hash = hash_api_secret(raw_secret, pepper=self._pepper)

        updated = self._repo.update_secret_hash(
            client_id,
            secret_hash,
            updated_at=self._now_fn(),
        )
        if updated is None:
            raise ApiClientNotFoundError(f"API-клиент с id={client_id} не найден.")
        return updated, raw_secret

    @staticmethod
    def _log_auth_failed(
        *,
        username: str,
        remote_ip: str,
        reason: str,
        required_scope: str,
    ) -> None:
        logger.warning(
            "api.auth.failed username=%s remote_ip=%s reason=%s required_scope=%s",
            username or "<empty>",
            remote_ip or "<unknown>",
            reason,
            required_scope,
            extra={
                "event": "api.auth.failed",
                "username": username,
                "remote_ip": remote_ip,
                "reason": reason,
                "required_scope": required_scope,
            },
        )
