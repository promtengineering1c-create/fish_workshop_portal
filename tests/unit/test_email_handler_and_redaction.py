"""Тесты обработчика send_email@v1 и затирания чувствительных payload фоновых задач."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
from typing import Any
from unittest.mock import MagicMock

from django.utils import timezone
import pytest

from backoffice.site import WorkshopAdminSite
from backoffice.tasks import BackgroundTaskAdmin
from cli.handlers import (
    SEND_EMAIL_SCHEMA_VERSION,
    SEND_EMAIL_TASK_TYPE,
    build_task_handlers,
)
from cli.worker_runner import WorkerRunner
from core.dto import EmailMessageData, TaskContext
from core.exceptions import PermanentTaskError, TransientTaskError
from db.tasks.models import BackgroundTask, TaskStatus
from db.tasks.repositories import (
    REDACT_ON_FINISH_KEY,
    REDACTED_PAYLOAD_KEY,
    TaskRepository,
)


class _StubMailer:
    def __init__(self) -> None:
        self.sent: list[EmailMessageData] = []

    def send(self, message: EmailMessageData) -> None:
        self.sent.append(message)


def _make_ctx(payload: dict[str, Any], *, task_id: int = 42) -> TaskContext:
    return TaskContext(
        task_id=task_id,
        task_type=SEND_EMAIL_TASK_TYPE,
        schema_version=SEND_EMAIL_SCHEMA_VERSION,
        payload=payload,
        attempts=1,
    )


def test_send_email_handler_sends_valid_message() -> None:
    now = datetime(2026, 10, 1, 12, 0, tzinfo=dt_timezone.utc)
    mailer = _StubMailer()
    handlers = build_task_handlers(mailer=mailer, now_fn=lambda: now)
    handler = handlers[(SEND_EMAIL_TASK_TYPE, SEND_EMAIL_SCHEMA_VERSION)]

    result = handler(
        _make_ctx(
            {
                "to_email": " client@example.com ",
                "subject": " Код подтверждения ",
                "body_text": "Ваш код: 123456",
                "body_html": None,
                "expires_at": (now + timedelta(minutes=5)).isoformat(),
                REDACT_ON_FINISH_KEY: True,
            }
        )
    )

    assert result == {"sent": True}
    assert len(mailer.sent) == 1
    assert mailer.sent[0] == EmailMessageData(
        task_id=42,
        to_email="client@example.com",
        subject="Код подтверждения",
        body_text="Ваш код: 123456",
        body_html=None,
    )


def test_send_email_handler_rejects_expired_message_without_smtp_call() -> None:
    now = datetime(2026, 10, 1, 12, 0, tzinfo=dt_timezone.utc)
    mailer = _StubMailer()
    handler = build_task_handlers(mailer=mailer, now_fn=lambda: now)[
        (SEND_EMAIL_TASK_TYPE, SEND_EMAIL_SCHEMA_VERSION)
    ]

    with pytest.raises(PermanentTaskError, match="expires_at"):
        handler(
            _make_ctx(
                {
                    "to_email": "client@example.com",
                    "subject": "Код",
                    "body_text": "123456",
                    "expires_at": (now - timedelta(seconds=1)).isoformat(),
                }
            )
        )

    assert mailer.sent == []


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"subject": "S", "body_text": "B"},
        {"to_email": "a@b.ru", "subject": "", "body_text": "B"},
        {"to_email": "a@b.ru", "subject": "S", "body_text": ""},
        {"to_email": "a@b.ru", "subject": "S", "body_text": "B", "body_html": 123},
        {
            "to_email": "a@b.ru",
            "subject": "S",
            "body_text": "B",
            "expires_at": "not-a-date",
        },
        {
            "to_email": "a@b.ru",
            "subject": "S",
            "body_text": "B",
            "expires_at": "2026-10-01T12:00:00",  # naive datetime без tz
        },
    ],
)
def test_send_email_handler_validates_payload(bad_payload: dict[str, Any]) -> None:
    mailer = _StubMailer()
    handler = build_task_handlers(mailer=mailer)[
        (SEND_EMAIL_TASK_TYPE, SEND_EMAIL_SCHEMA_VERSION)
    ]
    with pytest.raises(PermanentTaskError):
        handler(_make_ctx(bad_payload))
    assert mailer.sent == []


def test_worker_runner_passes_redact_flag_only_on_terminal_states() -> None:
    repo = MagicMock(spec=TaskRepository)
    repo.mark_done.return_value = True
    repo.mark_failed.return_value = True
    repo.mark_retry.return_value = True

    def _ok_handler(ctx: TaskContext) -> dict[str, Any]:
        return {"sent": True}

    def _transient_handler(ctx: TaskContext) -> dict[str, Any]:
        raise TransientTaskError("temporary smtp timeout")

    runner = WorkerRunner(
        repository=repo,
        handlers={
            ("ok_task", 1): _ok_handler,
            ("retry_task", 1): _transient_handler,
        },
    )

    # 1. DONE -> redact_payload=True
    done_task = BackgroundTask(
        id=1,
        task_type="ok_task",
        schema_version=1,
        payload={"secret": "123456", REDACT_ON_FINISH_KEY: True},
        attempts=1,
        max_attempts=3,
    )
    runner._execute_task(done_task)
    assert repo.mark_done.call_args.kwargs["redact_payload"] is True

    # 2. RETRY (попытки не исчерпаны) -> mark_retry без затирания, mark_failed не вызван
    retry_task = BackgroundTask(
        id=2,
        task_type="retry_task",
        schema_version=1,
        payload={"secret": "123456", REDACT_ON_FINISH_KEY: True},
        attempts=1,
        max_attempts=3,
    )
    runner._execute_task(retry_task)
    assert repo.mark_retry.called
    assert not repo.mark_failed.called

    # 3. FAILED (попытки исчерпаны) -> redact_payload=True
    exhausted_task = BackgroundTask(
        id=3,
        task_type="retry_task",
        schema_version=1,
        payload={"secret": "123456", REDACT_ON_FINISH_KEY: True},
        attempts=3,
        max_attempts=3,
    )
    runner._execute_task(exhausted_task)
    assert repo.mark_failed.call_args.kwargs["redact_payload"] is True


def test_worker_runner_redacts_payload_on_unexpected_exception_exhaustion() -> None:
    repo = MagicMock(spec=TaskRepository)
    repo.mark_failed.return_value = True
    repo.mark_retry.return_value = True

    def _crashing_handler(ctx: TaskContext) -> dict[str, Any]:
        raise RuntimeError("unexpected failure")

    runner = WorkerRunner(
        repository=repo,
        handlers={("crash_task", 1): _crashing_handler},
    )

    # Попытки не исчерпаны -> retry без затирания payload
    retry_task = BackgroundTask(
        id=10,
        task_type="crash_task",
        schema_version=1,
        payload={"secret": "otp-code", REDACT_ON_FINISH_KEY: True},
        attempts=1,
        max_attempts=3,
    )
    runner._execute_task(retry_task)
    assert repo.mark_retry.called
    assert not repo.mark_failed.called

    # Попытки исчерпаны -> terminal FAILED с redact_payload=True
    exhausted_task = BackgroundTask(
        id=11,
        task_type="crash_task",
        schema_version=1,
        payload={"secret": "otp-code", REDACT_ON_FINISH_KEY: True},
        attempts=3,
        max_attempts=3,
    )
    runner._execute_task(exhausted_task)
    assert repo.mark_failed.call_args.kwargs["redact_payload"] is True
    assert repo.mark_failed.call_args.kwargs["error_class"] == "RuntimeError"


@pytest.mark.django_db
def test_task_repository_redacts_payload_and_admin_masks_it() -> None:
    repo = TaskRepository()
    now = timezone.now()

    task_done = BackgroundTask.objects.create(
        task_type=SEND_EMAIL_TASK_TYPE,
        schema_version=1,
        status=TaskStatus.PROCESSING,
        payload={"body_text": "OTP 999888", REDACT_ON_FINISH_KEY: True},
        attempts=1,
        max_attempts=3,
    )
    # До завершения в админке payload уже замаскирован
    task_admin = BackgroundTaskAdmin(BackgroundTask, WorkshopAdminSite())
    assert "payload" not in task_admin.fields
    assert "safe_payload" in task_admin.fields
    assert task_admin.safe_payload(task_done) == "[REDACTED]"

    assert repo.mark_done(
        task_done.id,
        1,
        result={"sent": True},
        redact_payload=True,
        now=now,
    )
    task_done.refresh_from_db()
    assert task_done.status == TaskStatus.DONE
    assert task_done.payload == {REDACTED_PAYLOAD_KEY: True}
    assert task_admin.safe_payload(task_done) == "[REDACTED]"

    task_failed = BackgroundTask.objects.create(
        task_type=SEND_EMAIL_TASK_TYPE,
        schema_version=1,
        status=TaskStatus.PROCESSING,
        payload={"body_text": "reset link", REDACT_ON_FINISH_KEY: True},
        attempts=3,
        max_attempts=3,
    )
    assert repo.mark_failed(
        task_failed.id,
        3,
        error_class="PermanentTaskError",
        error_message="expired",
        redact_payload=True,
        now=now,
    )
    task_failed.refresh_from_db()
    assert task_failed.status == TaskStatus.FAILED
    assert task_failed.payload == {REDACTED_PAYLOAD_KEY: True}

    # Обычная задача без флага redaction видна в админке как есть
    plain_task = BackgroundTask.objects.create(
        task_type="ping",
        schema_version=1,
        status=TaskStatus.PENDING,
        payload={"msg": "hello"},
    )
    assert task_admin.safe_payload(plain_task) == {"msg": "hello"}