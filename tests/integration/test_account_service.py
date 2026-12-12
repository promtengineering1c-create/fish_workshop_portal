"""Интеграционные тесты AccountService и модерации допуска в UserAdmin (Этап 6)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
import re

from django.test import RequestFactory
import pytest

from backoffice.site import WorkshopAdminSite
from backoffice.users import UserAdmin
from core.exceptions import (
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
from db.exchange.models import ExchangeOutboxEvent, OutboxStatus
from db.exchange.repositories import ExchangeRepository
from db.tasks.models import BackgroundTask
from db.tasks.repositories import REDACT_ON_FINISH_KEY, TaskRepository
from db.users.models import OrderAccessStatus, User
from db.users.repositories import ActionTokenRepository, UserRepository
from services.account_service import AccountService


class _FakeClock:
    def __init__(self, initial: datetime) -> None:
        self.current = initial

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs: int) -> None:
        self.current += timedelta(**kwargs)


def _make_service(
    clock: _FakeClock,
    *,
    otp_ttl_seconds: int = 600,
    otp_max_attempts: int = 3,
    otp_resend_cooldown_seconds: int = 60,
    password_reset_ttl_seconds: int = 3600,
) -> AccountService:
    return AccountService(
        user_repository=UserRepository(),
        token_repository=ActionTokenRepository(),
        task_repository=TaskRepository(),
        exchange_repository=ExchangeRepository(),
        otp_secret="test-otp-secret-key",
        public_base_url="https://uralsfish.ru",
        otp_ttl_seconds=otp_ttl_seconds,
        otp_max_attempts=otp_max_attempts,
        otp_resend_cooldown_seconds=otp_resend_cooldown_seconds,
        password_reset_ttl_seconds=password_reset_ttl_seconds,
        now_fn=clock,
    )


def _extract_last_otp() -> str:
    task = BackgroundTask.objects.filter(task_type="send_email").order_by("-id").first()
    assert task is not None
    assert task.payload.get(REDACT_ON_FINISH_KEY) is True
    match = re.search(r"\b(\d{6})\b", task.payload["body_text"])
    assert match is not None
    return match.group(1)


def _extract_last_reset_token() -> str:
    task = BackgroundTask.objects.filter(task_type="send_email").order_by("-id").first()
    assert task is not None
    assert task.payload.get(REDACT_ON_FINISH_KEY) is True
    match = re.search(r"\?token=([^\s]+)", task.payload["body_text"])
    assert match is not None
    return match.group(1)


@pytest.mark.django_db
def test_register_with_order_access_defers_client_sync_until_email_verified() -> None:
    clock = _FakeClock(datetime(2026, 10, 1, 10, 0, tzinfo=dt_timezone.utc))
    service = _make_service(clock)

    user = service.register(
        "Buyer@Example.com",
        "StrongPass123!",
        request_order_access=True,
        phone="8 (999) 123-45-67",
    )

    assert user.email == "buyer@example.com"
    assert user.phone == "+79991234567"
    assert user.is_email_verified is False
    assert user.order_access_status == OrderAccessStatus.PENDING
    # До подтверждения Email событие CLIENT_SYNC в outbox не попадает
    assert ExchangeOutboxEvent.objects.count() == 0
    assert BackgroundTask.objects.filter(task_type="send_email").count() == 1

    otp = _extract_last_otp()
    verified_user = service.verify_email_otp(user.pk, otp)
    assert verified_user.is_email_verified is True
    assert verified_user.email_verified_at == clock.current

    # После подтверждения Email создается ровно одно событие CLIENT_SYNC
    events = list(ExchangeOutboxEvent.objects.all())
    assert len(events) == 1
    assert events[0].event_type == "CLIENT_SYNC"
    assert events[0].status == OutboxStatus.PENDING
    assert events[0].payload == {
        "user_id": user.pk,
        "email": "buyer@example.com",
        "phone": "+79991234567",
        "is_email_verified": True,
        "order_access_status": "pending",
    }

    # Повторный вызов verify_email_otp идемпотентен и не плодит outbox
    service.verify_email_otp(user.pk, "000000")
    assert ExchangeOutboxEvent.objects.count() == 1


@pytest.mark.django_db
def test_register_validation_errors() -> None:
    clock = _FakeClock(datetime(2026, 10, 1, 10, 0, tzinfo=dt_timezone.utc))
    service = _make_service(clock)

    with pytest.raises(PhoneRequiredForOrderAccessError):
        service.register("a@example.com", "StrongPass123!", request_order_access=True)

    with pytest.raises(PasswordValidationError):
        service.register("a@example.com", "12345")

    service.register("dup@example.com", "StrongPass123!")
    with pytest.raises(EmailAlreadyExistsError):
        service.register("DUP@example.com", "AnotherStrong123!")


@pytest.mark.django_db
def test_otp_attempts_exhaustion_and_resend_cooldown() -> None:
    clock = _FakeClock(datetime(2026, 10, 1, 10, 0, tzinfo=dt_timezone.utc))
    service = _make_service(clock, otp_max_attempts=3, otp_resend_cooldown_seconds=60)
    user = service.register("otp@example.com", "StrongPass123!")
    valid_code = _extract_last_otp()
    wrong_code = "000000" if valid_code != "000000" else "999999"

    # Повторная отправка сразу запрещена по cooldown
    with pytest.raises(ResendCooldownError) as exc_info:
        service.resend_email_otp(user.pk)
    assert exc_info.value.retry_after_seconds == 60

    # 1-я и 2-я неверные попытки -> Invalid, 3-я -> Exhausted
    with pytest.raises(ActionTokenInvalidError):
        service.verify_email_otp(user.pk, wrong_code)
    with pytest.raises(ActionTokenInvalidError):
        service.verify_email_otp(user.pk, wrong_code)
    with pytest.raises(ActionTokenAttemptsExceededError):
        service.verify_email_otp(user.pk, wrong_code)

    # Даже правильный старый код после исчерпания попыток больше не принимается
    with pytest.raises(ActionTokenExpiredError):
        service.verify_email_otp(user.pk, valid_code)

    # После отзыва/исчерпания активного токена нет -> можно запросить новый код сразу
    service.resend_email_otp(user.pk)
    new_code = _extract_last_otp()
    assert service.verify_email_otp(user.pk, new_code).is_email_verified is True


@pytest.mark.django_db
def test_otp_expiration_and_resend_revokes_previous_code() -> None:
    clock = _FakeClock(datetime(2026, 10, 1, 10, 0, tzinfo=dt_timezone.utc))
    service = _make_service(clock, otp_ttl_seconds=300, otp_resend_cooldown_seconds=60)
    user = service.register("exp@example.com", "StrongPass123!")
    first_code = _extract_last_otp()

    clock.advance(seconds=61)
    service.resend_email_otp(user.pk)
    second_code = _extract_last_otp()

    # Старый код отозван (если случайно не совпал со вторым)
    if first_code != second_code:
        with pytest.raises(ActionTokenInvalidError):
            service.verify_email_otp(user.pk, first_code)

    # Истечение TTL
    clock.advance(seconds=301)
    with pytest.raises(ActionTokenExpiredError):
        service.verify_email_otp(user.pk, second_code)


@pytest.mark.django_db
def test_request_order_access_lifecycle_and_moderation_sources() -> None:
    clock = _FakeClock(datetime(2026, 10, 1, 10, 0, tzinfo=dt_timezone.utc))
    service = _make_service(clock)
    user = service.register("client@example.com", "StrongPass123!")

    # Без подтверждения Email заявка на допуск запрещена
    with pytest.raises(EmailNotVerifiedError):
        service.request_order_access(user.pk, "+79991112233")

    service.verify_email_otp(user.pk, _extract_last_otp())
    assert ExchangeOutboxEvent.objects.count() == 0

    # Подача заявки -> PENDING + CLIENT_SYNC в outbox
    updated = service.request_order_access(user.pk, "8 999 111 22 33")
    assert updated.phone == "+79991112233"
    assert updated.order_access_status == OrderAccessStatus.PENDING
    assert ExchangeOutboxEvent.objects.count() == 1

    # Повторная подача при PENDING -> ошибка
    with pytest.raises(OrderAccessAlreadyRequestedError):
        service.request_order_access(user.pk, "+79991112233")

    # Смена статуса из 1С НЕ создает эхо-событие в outbox
    changed_1c = service.set_order_access_status(
        user.pk,
        OrderAccessStatus.REJECTED,
        source="1c",
    )
    assert changed_1c is True
    assert ExchangeOutboxEvent.objects.count() == 1

    # После REJECTED пользователь может повторно запросить допуск
    service.request_order_access(user.pk, "+79994445566")
    assert ExchangeOutboxEvent.objects.count() == 2

    # Одобрение из admin создает CLIENT_SYNC; повторное одобрение -> False без события
    assert (
        service.set_order_access_status(
            user.pk,
            OrderAccessStatus.APPROVED,
            source="admin",
        )
        is True
    )
    assert ExchangeOutboxEvent.objects.count() == 3
    assert (
        service.set_order_access_status(
            user.pk,
            OrderAccessStatus.APPROVED,
            source="admin",
        )
        is False
    )
    assert ExchangeOutboxEvent.objects.count() == 3

    with pytest.raises(OrderAccessAlreadyGrantedError):
        service.request_order_access(user.pk, "+79994445566")


@pytest.mark.django_db
def test_password_reset_preserves_token_on_weak_password_and_verifies_email() -> None:
    clock = _FakeClock(datetime(2026, 10, 1, 10, 0, tzinfo=dt_timezone.utc))
    service = _make_service(clock)
    user = service.register(
        "reset@example.com",
        "InitialPass123!",
        request_order_access=True,
        phone="+79995556677",
    )

    # Несуществующий Email не раскрывается ошибкой и не ставит писем
    tasks_before = BackgroundTask.objects.count()
    service.request_password_reset("missing@example.com")
    assert BackgroundTask.objects.count() == tasks_before

    service.request_password_reset("reset@example.com")
    raw_token = _extract_last_reset_token()

    # GET-проверка не гасит токен
    assert service.validate_password_reset_token(raw_token) is True
    assert service.validate_password_reset_token(raw_token) is True

    # Слабый пароль откатывает транзакцию и НЕ сжигает токен
    with pytest.raises(PasswordValidationError):
        service.confirm_password_reset(raw_token, "123")
    assert service.validate_password_reset_token(raw_token) is True

    # Успешная смена пароля гасит токен, подтверждает Email и ставит CLIENT_SYNC
    service.confirm_password_reset(raw_token, "BrandNewPass456!")
    assert service.validate_password_reset_token(raw_token) is False

    user.refresh_from_db()
    assert user.is_email_verified is True
    assert ExchangeOutboxEvent.objects.filter(event_type="CLIENT_SYNC").count() == 1

    # Старый пароль не работает, новый работает
    with pytest.raises(InvalidCredentialsError):
        service.authenticate_credentials("reset@example.com", "InitialPass123!")
    assert (
        service.authenticate_credentials("reset@example.com", "BrandNewPass456!").pk
        == user.pk
    )

    # Повторное использование токена невозможно
    with pytest.raises(ActionTokenExpiredError):
        service.confirm_password_reset(raw_token, "AnotherNewPass789!")


@pytest.mark.django_db
def test_user_admin_save_model_emits_client_sync_only_on_status_change() -> None:
    clock = _FakeClock(datetime(2026, 10, 1, 10, 0, tzinfo=dt_timezone.utc))
    service = _make_service(clock)
    user = service.register("adminmod@example.com", "StrongPass123!")
    service.verify_email_otp(user.pk, _extract_last_otp())

    site = WorkshopAdminSite(account_service_factory=lambda: service)
    user_admin = UserAdmin(User, site)
    request = RequestFactory().post("/admin/users/user/")

    # Изменяем телефон и одновременно одобряем допуск -> в outbox уходит актуальный телефон
    user.phone = "+79990001122"
    user.order_access_status = OrderAccessStatus.APPROVED
    user_admin.save_model(request, user, form=None, change=True)

    events = list(ExchangeOutboxEvent.objects.filter(event_type="CLIENT_SYNC"))
    assert len(events) == 1
    assert events[0].payload["phone"] == "+79990001122"
    assert events[0].payload["order_access_status"] == "approved"

    # Повторное сохранение без изменения статуса не плодит outbox-событие
    user.first_name = "Иван"
    user_admin.save_model(request, user, form=None, change=True)
    assert ExchangeOutboxEvent.objects.filter(event_type="CLIENT_SYNC").count() == 1