"""
Прикладной сервис управления учетными записями (ADR-003, Этап 6):
- регистрация с паролем и 6-значным OTP подтверждения Email;
- проверка учетных данных с защитой от timing-атаки;
- повторная отправка OTP с cooldown;
- запрос допуска к B2C-заявкам со строгой валидацией РФ-телефона;
- сброс пароля по одноразовой ссылке (magic link) без гашения на GET;
- смена статуса допуска (admin -> outbox CLIENT_SYNC; 1c -> без эхо-события).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import math
from typing import Literal

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.exceptions import (
    AccountError,
    ActionTokenAttemptsExceededError,
    ActionTokenExpiredError,
    ActionTokenInvalidError,
    EmailAlreadyExistsError,
    EmailNotVerifiedError,
    InvalidCredentialsError,
    OrderAccessAlreadyGrantedError,
    OrderAccessAlreadyRequestedError,
    PasswordValidationError,
    PhoneRequiredForOrderAccessError,
    ResendCooldownError,
)
from core.phones import normalize_ru_phone
from core.security import (
    generate_otp_code,
    generate_token,
    hash_otp_code,
    hash_token,
)
from db.exchange.repositories import ExchangeRepository
from db.tasks.repositories import REDACT_ON_FINISH_KEY, TaskRepository
from db.users.models import (
    _UNSET,
    OrderAccessStatus,
    TokenPurpose,
    User,
    UserManager,
    _UnsetType,
)
from db.users.repositories import (
    ActionTokenRepository,
    OtpConsumeStatus,
    UserRepository,
)

_SEND_EMAIL_TASK_TYPE = "send_email"
_SEND_EMAIL_SCHEMA_VERSION = 1
_OTP_EMAIL_MAX_ATTEMPTS = 3
_CLIENT_SYNC_EVENT_TYPE = "CLIENT_SYNC"
_CLIENT_SYNC_SCHEMA_VERSION = 1


class AccountService:
    """Сценарии регистрации, верификации, сброса пароля и модерации B2C-допуска."""

    def __init__(
        self,
        *,
        user_repository: UserRepository,
        token_repository: ActionTokenRepository,
        task_repository: TaskRepository,
        exchange_repository: ExchangeRepository,
        otp_secret: str,
        public_base_url: str,
        otp_ttl_seconds: int = 600,
        otp_max_attempts: int = 5,
        otp_resend_cooldown_seconds: int = 60,
        password_reset_ttl_seconds: int = 86400,
        unverified_user_ttl_seconds: int = 86400,
        now_fn: Callable[[], datetime] = timezone.now,
    ) -> None:
        if not otp_secret:
            raise ValueError("otp_secret must be non-empty")
        if not public_base_url:
            raise ValueError("public_base_url must be non-empty")
        if unverified_user_ttl_seconds <= otp_ttl_seconds:
            raise ValueError(
                "unverified_user_ttl_seconds must be > otp_ttl_seconds"
            )    
        self._user_repo = user_repository
        self._token_repo = token_repository
        self._task_repo = task_repository
        self._exchange_repo = exchange_repository
        self._otp_secret = otp_secret
        self._public_base_url = public_base_url.rstrip("/")
        self._otp_ttl_seconds = otp_ttl_seconds
        self._otp_max_attempts = otp_max_attempts
        self._otp_resend_cooldown_seconds = otp_resend_cooldown_seconds
        self._password_reset_ttl_seconds = password_reset_ttl_seconds
        self._unverified_user_ttl_seconds = unverified_user_ttl_seconds
        self._now_fn = now_fn

    def register(
        self,
        email: str,
        password: str,
        *,
        request_order_access: bool = False,
        phone: str = "",
    ) -> User:
        """
        Создает учетную запись, выпускает 6-значный OTP и ставит письмо в очередь.
        Событие CLIENT_SYNC в outbox НЕ создается до подтверждения Email.
        """
        normalized_email = UserManager.normalize_email(email)
        if not normalized_email:
            raise AccountError("Email обязателен.")

        raw_phone = (phone or "").strip()
        if request_order_access:
            if not raw_phone:
                raise PhoneRequiredForOrderAccessError(
                    "Для запроса допуска к заявкам необходимо указать номер телефона."
                )
            normalized_phone = normalize_ru_phone(raw_phone)
        elif raw_phone:
            normalized_phone = normalize_ru_phone(raw_phone)
        else:
            normalized_phone = ""

        self._validate_password(password, user=User(email=normalized_email))

        initial_order_status = (
            OrderAccessStatus.PENDING
            if request_order_access
            else OrderAccessStatus.NONE
        )
        now = self._now_fn()
        cutoff = now - timedelta(seconds=self._unverified_user_ttl_seconds)

        try:
            with transaction.atomic():
                existing = self._user_repo.get_by_email_for_update(normalized_email)
                if existing is not None:
                    deleted = self._user_repo.delete_if_expired_unverified(
                        existing,
                        cutoff=cutoff,
                        now=now,
                    )
                    if not deleted:
                        raise EmailAlreadyExistsError(
                            "Учетная запись с таким Email уже зарегистрирована."
                        )

                user = self._user_repo.create_user(
                    email=normalized_email,
                    password=password,
                    phone=normalized_phone,
                    order_access_status=initial_order_status,
                )
                self._issue_and_enqueue_email_otp(user, now=now)
                return user
        except IntegrityError as exc:
            if self._user_repo.get_by_email(normalized_email) is not None:
                raise EmailAlreadyExistsError(
                    "Учетная запись с таким Email уже зарегистрирована."
                ) from exc
            raise

    def get_pending_verification_user(self, user_id: int) -> User | None:
        """Возвращает активного неподтвержденного пользователя для шага OTP-верификации."""
        user = self._user_repo.get_by_id(user_id)
        if user is None or not user.is_active or user.is_email_verified:
            return None
        return user
    
    def authenticate_credentials(self, email: str, password: str) -> User:
        """Проверяет Email/пароль и активность аккаунта с выравниванием времени хеширования."""
        normalized_email = UserManager.normalize_email(email)
        user = (
            self._user_repo.get_by_email(normalized_email)
            if normalized_email
            else None
        )
        if user is None:
            # Сглаживаем timing-разницу между существующим и несуществующим Email.
            User().set_password(password)
            raise InvalidCredentialsError("Неверный Email или пароль.")

        if not user.check_password(password) or not user.is_active:
            raise InvalidCredentialsError("Неверный Email или пароль.")
        return user

    def verify_email_otp(self, user_id: int, code: str) -> User:
        """
        Подтверждает Email по 6-значному OTP.
        Повторный вызов для уже подтвержденного пользователя идемпотентен.
        """
        user = self._user_repo.get_by_id(user_id)
        if user is None or not user.is_active:
            raise InvalidCredentialsError("Учетная запись недоступна.")
        if user.is_email_verified:
            return user

        cleaned_code = (code or "").strip()
        if not cleaned_code:
            raise ActionTokenInvalidError("Введите код подтверждения.")

        now = self._now_fn()
        expected_hash = hash_otp_code(
            user.pk,
            TokenPurpose.EMAIL_VERIFY,
            cleaned_code,
            secret=self._otp_secret,
        )

        # Вызывается строго вне transaction.atomic(), чтобы инкремент попыток
        # и переходы EXPIRED/EXHAUSTED фиксировались даже при выбросе исключения ниже.
        consume_status = self._token_repo.consume_otp(
            user.pk,
            TokenPurpose.EMAIL_VERIFY,
            expected_hash,
            now=now,
        )
        if consume_status == OtpConsumeStatus.INVALID:
            raise ActionTokenInvalidError("Неверный код подтверждения.")
        if consume_status == OtpConsumeStatus.EXHAUSTED:
            raise ActionTokenAttemptsExceededError(
                "Превышено число попыток ввода кода. Запросите новый код."
            )
        if consume_status in (OtpConsumeStatus.EXPIRED, OtpConsumeStatus.NOT_FOUND):
            raise ActionTokenExpiredError(
                "Срок действия кода истек. Запросите новый код."
            )

        with transaction.atomic():
            locked_user = self._user_repo.get_by_id_for_update(user.pk)
            if locked_user is None or not locked_user.is_active:
                raise InvalidCredentialsError("Учетная запись недоступна.")
            if not locked_user.is_email_verified:
                self._user_repo.mark_email_verified(locked_user, now)
                if locked_user.order_access_status == OrderAccessStatus.PENDING:
                    self._enqueue_client_sync(locked_user)
            return locked_user

    def resend_email_otp(self, user_id: int) -> None:
        """Выпускает новый OTP-код для неподтвержденного аккаунта с соблюдением cooldown."""
        now = self._now_fn()
        with transaction.atomic():
            user = self._user_repo.get_by_id_for_update(user_id)
            if user is None or not user.is_active:
                raise InvalidCredentialsError("Учетная запись недоступна.")
            if user.is_email_verified:
                return

            active_token = self._token_repo.get_active_token(
                user.pk, TokenPurpose.EMAIL_VERIFY
            )
            if active_token is not None:
                elapsed = (now - active_token.issued_at).total_seconds()
                remaining = self._otp_resend_cooldown_seconds - elapsed
                if remaining > 0:
                    raise ResendCooldownError(math.ceil(remaining))

            self._issue_and_enqueue_email_otp(user, now=now)

    def request_order_access(self, user_id: int, phone: str) -> User:
        """Подача заявки на допуск к B2C-заказам из ЛК (требует подтвержденный Email и РФ-телефон)."""
        raw_phone = (phone or "").strip()
        if not raw_phone:
            raise PhoneRequiredForOrderAccessError(
                "Для запроса допуска к заявкам необходимо указать номер телефона."
            )
        normalized_phone = normalize_ru_phone(raw_phone)

        now = self._now_fn()
        with transaction.atomic():
            user = self._user_repo.get_by_id_for_update(user_id)
            if user is None or not user.is_active:
                raise InvalidCredentialsError("Учетная запись недоступна.")
            if not user.is_email_verified:
                raise EmailNotVerifiedError(
                    "Сначала подтвердите Email, затем подайте заявку на допуск."
                )
            if user.order_access_status == OrderAccessStatus.PENDING:
                raise OrderAccessAlreadyRequestedError(
                    "Заявка на допуск уже находится на рассмотрении."
                )
            if user.order_access_status == OrderAccessStatus.APPROVED:
                raise OrderAccessAlreadyGrantedError(
                    "Допуск к заявкам уже подтвержден."
                )

            self._user_repo.update_order_access(
                user,
                OrderAccessStatus.PENDING,
                phone=normalized_phone,
                changed_at=now,
            )
            self._enqueue_client_sync(user)
            return user

    def update_phone(self, user_id: int, phone: str) -> User:
        """
        Сохраняет телефон в ЛК без подачи заявки на допуск и без CLIENT_SYNC.
        Запрещено при активных статусах допуска (PENDING / APPROVED).
        """
        raw_phone = (phone or "").strip()
        normalized_phone = normalize_ru_phone(raw_phone) if raw_phone else ""

        with transaction.atomic():
            user = self._user_repo.get_by_id_for_update(user_id)
            if user is None or not user.is_active:
                raise InvalidCredentialsError("Учетная запись недоступна.")
            if not user.is_email_verified:
                raise EmailNotVerifiedError(
                    "Сначала подтвердите Email, затем редактируйте профиль."
                )
            if user.order_access_status == OrderAccessStatus.PENDING:
                raise OrderAccessAlreadyRequestedError(
                    "Изменение телефона недоступно, пока заявка на допуск находится на рассмотрении."
                )
            if user.order_access_status == OrderAccessStatus.APPROVED:
                raise OrderAccessAlreadyGrantedError(
                    "Изменение телефона недоступно для клиентов с активным допуском к заявкам."
                )

            self._user_repo.update_phone(user, normalized_phone)
            return user
    
    def request_password_reset(self, email: str) -> None:
        """
        Запускает сброс пароля по одноразовой ссылке.
        Всегда завершается без ошибки (anti-enumeration).
        """
        normalized_email = UserManager.normalize_email(email)
        if not normalized_email:
            return
        user = self._user_repo.get_by_email(normalized_email)
        if user is None or not user.is_active:
            return

        now = self._now_fn()
        raw_token = generate_token()
        token_hash = hash_token(raw_token)
        expires_at = now + timedelta(seconds=self._password_reset_ttl_seconds)
        reset_url = (
            f"{self._public_base_url}/auth/password-reset/confirm/?token={raw_token}"
        )

        with transaction.atomic():
            self._token_repo.issue_token(
                user.pk,
                TokenPurpose.PASSWORD_RESET,
                token_hash,
                expires_at=expires_at,
                max_attempts=1,
                now=now,
            )
            self._task_repo.enqueue(
                _SEND_EMAIL_TASK_TYPE,
                {
                    "to_email": user.email,
                    "subject": "Восстановление пароля",
                    "body_text": (
                        "Для установки нового пароля перейдите по ссылке:\n"
                        f"{reset_url}\n\n"
                        f"Ссылка одноразовая и действует {self._format_ttl(self._password_reset_ttl_seconds)}.\n"
                        "Если вы не запрашивали сброс пароля, просто проигнорируйте это письмо."
                    ),
                    "body_html": None,
                    "expires_at": expires_at.isoformat(),
                    REDACT_ON_FINISH_KEY: True,
                },
                schema_version=_SEND_EMAIL_SCHEMA_VERSION,
            )

    def validate_password_reset_token(self, raw_token: str) -> bool:
        """Read-only проверка ссылки сброса пароля на GET (не гасит токен)."""
        cleaned = (raw_token or "").strip()
        if not cleaned:
            return False
        token_hash = hash_token(cleaned)
        return (
            self._token_repo.get_valid_reset_token(token_hash, now=self._now_fn())
            is not None
        )

    def confirm_password_reset(self, raw_token: str, new_password: str) -> User:
        """
        Устанавливает новый пароль и гасит ссылку в одной транзакции.
        Слабый пароль откатывает транзакцию без сжигания валидного токена.
        """
        cleaned = (raw_token or "").strip()
        if not cleaned:
            raise ActionTokenExpiredError(
                "Ссылка для сброса пароля недействительна или истекла."
            )
        token_hash = hash_token(cleaned)
        now = self._now_fn()

        with transaction.atomic():
            token = self._token_repo.lock_active_reset_token(token_hash, now=now)
            if token is None:
                raise ActionTokenExpiredError(
                    "Ссылка для сброса пароля недействительна или истекла."
                )

            user = token.user
            self._validate_password(new_password, user=user)

            self._token_repo.mark_token_used(token, now=now)
            self._user_repo.update_password(user, new_password)

            if not user.is_email_verified:
                self._user_repo.mark_email_verified(user, now)
                if user.order_access_status == OrderAccessStatus.PENDING:
                    self._enqueue_client_sync(user)
            return user

    def set_order_access_status(
        self,
        user_id: int,
        new_status: OrderAccessStatus,
        *,
        source: Literal["admin", "1c"],
        changed_at: datetime | None | _UnsetType = _UNSET,
    ) -> bool:
        """
        Меняет статус допуска к заявкам и фиксирует order_status_changed_at.
        При source='admin' эмитит CLIENT_SYNC в outbox; при source='1c' — без эхо-события.
        Возвращает True, если статус фактически изменился.
        """
        now = self._now_fn()
        effective_changed_at = (
            now if isinstance(changed_at, _UnsetType) else changed_at
        )
        with transaction.atomic():
            user = self._user_repo.get_by_id_for_update(user_id)
            if user is None:
                raise AccountError(f"Пользователь #{user_id} не найден.")
            if user.order_access_status == new_status:
                return False

            self._user_repo.update_order_access(
                user,
                new_status,
                changed_at=effective_changed_at,
            )
            if source == "admin":
                self._enqueue_client_sync(user)
            return True

    def apply_order_access_from_1c(
        self,
        email: str,
        new_status: OrderAccessStatus,
    ) -> User | None:
        """
        Применяет решение модерации из входящего пакета CLIENT_SYNC от 1С.
        Возвращает None, если пользователь с таким Email не найден (уходит в warnings).
        """
        now = self._now_fn()
        with transaction.atomic():
            user = self._user_repo.get_by_email_for_update(email)
            if user is None:
                return None
            if user.order_access_status != new_status:
                self._user_repo.update_order_access(user, new_status)
                self._user_repo.update_order_access(
                    user,
                    new_status,
                    changed_at=now,
                )
            return user

    def purge_expired_unverified_users(
        self,
        *,
        ttl_seconds: int | None = None,
        batch_size: int = 500,
    ) -> int:
        """Удаляет неподтвержденные аккаунты старше TTL без живого токена."""
        effective_ttl = (
            self._unverified_user_ttl_seconds if ttl_seconds is None else ttl_seconds
        )
        if effective_ttl <= 0:
            raise ValueError("ttl_seconds must be > 0")
        now = self._now_fn()
        cutoff = now - timedelta(seconds=effective_ttl)
        return self._user_repo.purge_unverified_users(
            cutoff=cutoff,
            now=now,
            batch_size=batch_size,
        )
    
    def _issue_and_enqueue_email_otp(self, user: User, *, now: datetime) -> None:
        otp_code = generate_otp_code()
        otp_hash = hash_otp_code(
            user.pk,
            TokenPurpose.EMAIL_VERIFY,
            otp_code,
            secret=self._otp_secret,
        )
        expires_at = now + timedelta(seconds=self._otp_ttl_seconds)

        self._token_repo.issue_token(
            user.pk,
            TokenPurpose.EMAIL_VERIFY,
            otp_hash,
            expires_at=expires_at,
            max_attempts=self._otp_max_attempts,
            now=now,
        )
        self._task_repo.enqueue(
            _SEND_EMAIL_TASK_TYPE,
            {
                "to_email": user.email,
                "subject": "Код подтверждения Email",
                "body_text": (
                    f"Ваш код подтверждения Email: {otp_code}\n"
                    f"Код действует {self._format_ttl(self._otp_ttl_seconds)}."
                ),
                "body_html": None,
                "expires_at": expires_at.isoformat(),
                REDACT_ON_FINISH_KEY: True,
            },
            schema_version=_SEND_EMAIL_SCHEMA_VERSION,
            max_attempts=_OTP_EMAIL_MAX_ATTEMPTS,
        )

    def _enqueue_client_sync(self, user: User) -> None:
        self._exchange_repo.enqueue_outbox(
            _CLIENT_SYNC_EVENT_TYPE,
            {
                "user_id": user.pk,
                "email": user.email,
                "phone": user.phone,
                "is_email_verified": user.is_email_verified,
                "order_access_status": user.order_access_status,
            },
            schema_version=_CLIENT_SYNC_SCHEMA_VERSION,
        )

    @staticmethod
    def _validate_password(password: str, *, user: User) -> None:
        try:
            validate_password(password, user=user)
        except DjangoValidationError as exc:
            raise PasswordValidationError(exc.messages) from exc

    @staticmethod
    def _format_ttl(ttl_seconds: int) -> str:
        if ttl_seconds >= 3600 and ttl_seconds % 3600 == 0:
            return f"{ttl_seconds // 3600} ч."
        return f"{max(1, ttl_seconds // 60)} мин."