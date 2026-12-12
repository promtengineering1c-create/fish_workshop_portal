"""
Репозиторий для атомарных операций создания пользователей, обновления паролей, фиксации Double Opt-In и управления статусом подписки.
"""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
import hmac
from typing import Any

from django.db import transaction
from django.db.models.functions import Lower
from django.utils import timezone

from db.users.models import (
    OrderAccessStatus,
    TokenPurpose,
    TokenStatus,
    User,
    UserActionToken,
    UserManager,
)


class OtpConsumeStatus(StrEnum):
    """Исход проверки OTP-кода в изолированной транзакции."""

    OK = "ok"
    NOT_FOUND = "not_found"
    EXPIRED = "expired"
    INVALID = "invalid"
    EXHAUSTED = "exhausted"


class UserRepository:
    """Операции чтения и создания записей User."""

    def get_by_id(self, user_id: int) -> User | None:
        return User.objects.filter(pk=user_id).first()        
        
    def get_by_id_for_update(self, user_id: int) -> User | None:
        return User.objects.select_for_update().filter(pk=user_id).first()    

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

    def get_by_email_for_update(self, email: str) -> User | None:
        normalized = UserManager.normalize_email(email)
        if not normalized:
            return None
        return (
            User.objects.select_for_update()
            .annotate(email_lower=Lower("email"))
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

    def mark_email_verified(self, user: User, verified_at: datetime) -> None:
        user.is_email_verified = True
        user.email_verified_at = verified_at
        user.save(update_fields=["is_email_verified", "email_verified_at", "updated_at"])


    def update_password(self, user: User, raw_password: str) -> None:
        user.set_password(raw_password)
        user.save(update_fields=["password", "updated_at"])


    def update_order_access(
        self,
        user: User,
        status: OrderAccessStatus,
        *,
        phone: str | None = None,
    ) -> None:
        update_fields = ["order_access_status", "updated_at"]
        user.order_access_status = status
        if phone is not None:
            user.phone = phone
            update_fields.append("phone")
        user.save(update_fields=update_fields)


class ActionTokenRepository:
    """Атомарный выпуск, проверка и гашение OTP-кодов и одноразовых ссылок."""

    def issue_token(
        self,
        user_id: int,
        purpose: TokenPurpose,
        token_hash: str,
        *,
        expires_at: datetime,
        max_attempts: int = 1,
        now: datetime | None = None,
    ) -> UserActionToken:
        """
        Переводит все активные токены пары (user_id, purpose) в SUPERSEDED под
        блокировкой строки User и создает новый ACTIVE-токен без риска IntegrityError.
        """
        current_time = now if now is not None else timezone.now()
        with transaction.atomic():
            User.objects.select_for_update().filter(pk=user_id).exists()
            UserActionToken.objects.filter(
                user_id=user_id,
                purpose=purpose,
                status=TokenStatus.ACTIVE,
            ).update(
                status=TokenStatus.SUPERSEDED,
                invalidated_at=current_time,
                updated_at=current_time,
            )
            return UserActionToken.objects.create(
                user_id=user_id,
                purpose=purpose,
                status=TokenStatus.ACTIVE,
                token_hash=token_hash,
                issued_at=current_time,
                expires_at=expires_at,
                max_attempts=max_attempts,
            )

    def get_active_token(
        self,
        user_id: int,
        purpose: TokenPurpose,
    ) -> UserActionToken | None:
        return (
            UserActionToken.objects.filter(
                user_id=user_id,
                purpose=purpose,
                status=TokenStatus.ACTIVE,
            )
            .first()
        )

    def consume_otp(
        self,
        user_id: int,
        purpose: TokenPurpose,
        expected_hash: str,
        *,
        now: datetime | None = None,
    ) -> OtpConsumeStatus:
        """
        Выполняет проверку OTP в собственной короткой транзакции.
        Вызывающий сервис обязан вызывать метод вне откатываемого atomic()-блока,
        чтобы инкремент attempts и переходы EXPIRED/EXHAUSTED гарантированно фиксировались.
        """
        current_time = now if now is not None else timezone.now()
        with transaction.atomic():
            token = (
                UserActionToken.objects.select_for_update()
                .filter(
                    user_id=user_id,
                    purpose=purpose,
                    status=TokenStatus.ACTIVE,
                )
                .first()
            )
            if token is None:
                return OtpConsumeStatus.NOT_FOUND

            if token.expires_at <= current_time:
                token.status = TokenStatus.EXPIRED
                token.invalidated_at = current_time
                token.save(update_fields=["status", "invalidated_at", "updated_at"])
                return OtpConsumeStatus.EXPIRED

            if hmac.compare_digest(token.token_hash, expected_hash):
                token.status = TokenStatus.USED
                token.invalidated_at = current_time
                token.save(update_fields=["status", "invalidated_at", "updated_at"])
                return OtpConsumeStatus.OK

            token.attempts += 1
            if token.attempts >= token.max_attempts:
                token.status = TokenStatus.EXHAUSTED
                token.invalidated_at = current_time
                token.save(
                    update_fields=["attempts", "status", "invalidated_at", "updated_at"]
                )
                return OtpConsumeStatus.EXHAUSTED

            token.save(update_fields=["attempts", "updated_at"])
            return OtpConsumeStatus.INVALID

    def get_valid_reset_token(
        self,
        token_hash: str,
        *,
        now: datetime | None = None,
    ) -> UserActionToken | None:
        """Read-only проверка ссылки сброса пароля на GET без гашения."""
        current_time = now if now is not None else timezone.now()
        return (
            UserActionToken.objects.select_related("user")
            .filter(
                purpose=TokenPurpose.PASSWORD_RESET,
                status=TokenStatus.ACTIVE,
                token_hash=token_hash,
                expires_at__gt=current_time,
                user__is_active=True,
            )
            .first()
        )

    def lock_active_reset_token(
        self,
        token_hash: str,
        *,
        now: datetime | None = None,
    ) -> UserActionToken | None:
        """Блокирует валидный reset-токен и строку User внутри внешней транзакции."""
        current_time = now if now is not None else timezone.now()
        return (
            UserActionToken.objects.select_for_update()
            .select_related("user")
            .filter(
                purpose=TokenPurpose.PASSWORD_RESET,
                status=TokenStatus.ACTIVE,
                token_hash=token_hash,
                expires_at__gt=current_time,
                user__is_active=True,
            )
            .first()
        )

    def mark_token_used(
        self,
        token: UserActionToken,
        *,
        now: datetime | None = None,
    ) -> None:
        current_time = now if now is not None else timezone.now()
        token.status = TokenStatus.USED
        token.invalidated_at = current_time
        token.save(update_fields=["status", "invalidated_at", "updated_at"])    
