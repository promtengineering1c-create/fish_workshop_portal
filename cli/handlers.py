"""
Реестр обработчиков фоновых задач по парам (task_type, schema_version) (ADR-004).
Изолирует диспетчеризацию и прикладные вызовы от слоя db/tasks/.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any, TypeAlias

from core.dto import TaskContext
from django.utils import timezone

from core.dto import EmailMessageData, TaskContext
from core.exceptions import PermanentTaskError
from core.interfaces import IMailer

TaskHandler: TypeAlias = Callable[[TaskContext], dict[str, Any] | None]
TaskHandlerKey: TypeAlias = tuple[str, int]
TaskHandlerRegistry: TypeAlias = dict[TaskHandlerKey, TaskHandler]

SEND_EMAIL_TASK_TYPE = "send_email"
SEND_EMAIL_SCHEMA_VERSION = 1

def _handle_ping(ctx: TaskContext) -> dict[str, Any]:
    """Системный noop-обработчик для E2E-проверки очереди, lease и heartbeat."""
    return {
        "ok": True,
        "task_id": ctx.task_id,
        "attempt": ctx.attempts,
        "echo": ctx.payload,
    }


def _parse_send_email_payload(
    ctx: TaskContext,
    *,
    now: datetime,
) -> EmailMessageData:
    payload = ctx.payload
    to_email = payload.get("to_email")
    subject = payload.get("subject")
    body_text = payload.get("body_text")
    body_html = payload.get("body_html")
    expires_at_raw = payload.get("expires_at")

    if not isinstance(to_email, str) or not to_email.strip():
        raise PermanentTaskError("Поле payload.to_email должно быть непустой строкой.")
    if not isinstance(subject, str) or not subject.strip():
        raise PermanentTaskError("Поле payload.subject должно быть непустой строкой.")
    if not isinstance(body_text, str) or not body_text:
        raise PermanentTaskError("Поле payload.body_text должно быть непустой строкой.")
    if body_html is not None and not isinstance(body_html, str):
        raise PermanentTaskError("Поле payload.body_html должно быть строкой или None.")

    if expires_at_raw is not None:
        if not isinstance(expires_at_raw, str):
            raise PermanentTaskError("Поле payload.expires_at должно быть ISO-8601 строкой.")
        try:
            expires_at = datetime.fromisoformat(expires_at_raw)
        except ValueError as exc:
            raise PermanentTaskError(
                f"Некорректный формат payload.expires_at: {expires_at_raw!r}"
            ) from exc
        if expires_at.tzinfo is None:
            raise PermanentTaskError("Поле payload.expires_at должно содержать часовой пояс.")
        if expires_at <= now:
            raise PermanentTaskError("Срок актуальности письма (expires_at) истек.")

    return EmailMessageData(
        task_id=ctx.task_id,
        to_email=to_email.strip(),
        subject=subject.strip(),
        body_text=body_text,
        body_html=body_html,
    )


def _make_send_email_handler(
    *,
    mailer: IMailer,
    now_fn: Callable[[], datetime],
) -> TaskHandler:
    def _handle_send_email(ctx: TaskContext) -> dict[str, Any]:
        message = _parse_send_email_payload(ctx, now=now_fn())
        mailer.send(message)
        return {"sent": True}

    return _handle_send_email


def build_task_handlers(
    *,
    mailer: IMailer,
    now_fn: Callable[[], datetime] = timezone.now,
) -> TaskHandlerRegistry:
    """
    Собирает карту поддерживаемых текущей версией воркера обработчиков.
    """
    return {
        ("ping", 1): _handle_ping,
        (SEND_EMAIL_TASK_TYPE, SEND_EMAIL_SCHEMA_VERSION): _make_send_email_handler(
            mailer=mailer,
            now_fn=now_fn,
        ),
    }