"""Репозиторий сервисных API-клиентов: изоляция ORM-запросов модели ApiClient."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from db.apiclient.models import ApiClient


class ApiClientRepository:
    """Инкапсулирует операции чтения и записи таблицы apiclient_apiclient."""

    def get_by_username(self, username: str) -> ApiClient | None:
        """Возвращает клиента по логину без фильтра is_active (проверка статуса — в сервисе)."""
        return ApiClient.objects.filter(username=username).first()

    def get_by_id(self, client_id: int) -> ApiClient | None:
        """Возвращает клиента по первичному ключу или None."""
        return ApiClient.objects.filter(pk=client_id).first()

    def create(
        self,
        *,
        username: str,
        name: str,
        secret_hash: str,
        scopes: Sequence[str],
        description: str = "",
        is_active: bool = True,
    ) -> ApiClient:
        """Создаёт и сохраняет новую запись ApiClient."""
        return ApiClient.objects.create(
            username=username,
            name=name,
            description=description,
            secret_hash=secret_hash,
            scopes=list(scopes),
            is_active=is_active,
        )

    def update_details(
        self,
        client_id: int,
        *,
        name: str,
        description: str,
        scopes: Sequence[str],
        is_active: bool,
        updated_at: datetime,
    ) -> ApiClient | None:
        """Обновляет метаданные и разрешения существующего клиента (без смены username/секрета)."""
        updated = ApiClient.objects.filter(pk=client_id).update(
            name=name,
            description=description,
            scopes=list(scopes),
            is_active=is_active,
            updated_at=updated_at,
        )
        if updated == 0:
            return None
        return self.get_by_id(client_id)

    def update_secret_hash(
        self,
        client_id: int,
        secret_hash: str,
        *,
        updated_at: datetime,
    ) -> ApiClient | None:
        """Заменяет хеш секрета клиента и возвращает обновлённую запись (или None, если не найден)."""
        updated = ApiClient.objects.filter(pk=client_id).update(
            secret_hash=secret_hash,
            updated_at=updated_at,
        )
        if updated == 0:
            return None
        return self.get_by_id(client_id)

    def update_last_used_at(self, client_id: int, *, now: datetime) -> int:
        """Фиксирует время последнего обращения без изменения updated_at."""
        return ApiClient.objects.filter(pk=client_id).update(last_used_at=now)
