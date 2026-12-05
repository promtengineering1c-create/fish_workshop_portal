"""
Репозиторий для атомарных операций создания пользователей, обновления паролей, фиксации Double Opt-In и управления статусом подписки.
"""
from __future__ import annotations

from typing import Any

from django.db.models.functions import Lower

from db.users.models import User, UserManager


class UserRepository:
    """Операции чтения и создания записей User."""

    def get_by_id(self, user_id: int) -> User | None:
        return User.objects.filter(pk=user_id).first()

    def get_by_email(self, email: str) -> User | None:
        """
        Регистронезависимый поиск по функциональному индексу users_user_email_ci_uniq.
        email__iexact не используется: PostgreSQL разворачивает его в UPPER().
        """
        normalized = UserManager.normalize_email(email)
        if not normalized:
            return None
        return (
            User.objects.annotate(email_lower=Lower("email"))
            .filter(email_lower=normalized)
            .first()
        )

    def create_user(
        self,
        email: str,
        password: str | None = None,
        **extra_fields: Any,
    ) -> User:
        return User.objects.create_user(
            email=email,
            password=password,
            **extra_fields,
        )
